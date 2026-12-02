"""The W3-C gate: publish → 两人审核 → 导出补丁 → 本地回流 → RPH/ML 导出.

One test walks the whole chain and asserts every hand-off product, because the
gate is the *chain*, not any single module: the publication digest, the two
review events produced by two distinct reviewers, the exported patch, the single
paper-level journal line, the zero-add replay, and the digest-verified exports.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from chemex_local.publication import apply_patch, export_reviewed, preview_patch, publish
from fixtures import review_verify

REF = {"project_id": "proj_public_demo", "paper_id": "p05"}
REVIEWER_A = {"actor_id": "actor_reviewer_a", "display_name": "Reviewer A"}
REVIEWER_B = {"actor_id": "actor_reviewer_b", "display_name": "Reviewer B"}


def test_publication_round_trip_chain(p05_workspace, cloud, tmp_path):
    workspace = p05_workspace

    # 1. publish: consistent snapshot → (no media for the p05 workbook) → commit
    published = publish(workspace, REF["project_id"], client=cloud)
    publication_id = published["publication_id"]
    assert published["committed"] is True
    assert cloud.list_publications()[0]["publication_id"] == publication_id

    # 2. two reviewers, each holding the claim for their own reaction
    reaction_ids = sorted(workspace.paper_state(REF).reactions)
    first = review_verify(
        cloud, publication_id, REF["paper_id"], actor=REVIEWER_A, reaction_id=reaction_ids[0]
    )
    second = review_verify(
        cloud, publication_id, REF["paper_id"], actor=REVIEWER_B, reaction_id=reaction_ids[1]
    )
    assert first["event"]["actor"]["actor_id"] != second["event"]["actor"]["actor_id"]
    assert first["event"]["reaction_id"] != second["event"]["reaction_id"]

    # 3. the cloud exports the paper-level patch bound to the published snapshot
    patch = cloud.export_patch(publication_id, REF["paper_id"])
    assert patch["paper_snapshot_sha256"] == published["snapshot_sha256"]["p05"]
    patch_path = tmp_path / "p05.patch.json"
    patch_path.write_text(json.dumps(patch, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 4. local dry run then a single transactional import
    plan = preview_patch(workspace, patch, **REF)
    assert plan["conflicts"] == [] and len(plan["would_commit"]) == 2
    journal = workspace.journal_path(REF["project_id"], REF["paper_id"])
    lines_before = len(journal.read_text(encoding="utf-8").splitlines())
    applied = apply_patch(workspace, patch, **REF)
    lines_after = journal.read_text(encoding="utf-8").splitlines()
    assert applied["committed_count"] == 2 and applied["duplicate_count"] == 0
    assert len(lines_after) == lines_before + 1
    assert json.loads(lines_after[-1])["body"]["kind"] == "apply_patch"

    # 5. replaying the same patch changes nothing
    versions = {
        rid: reaction["version"] for rid, reaction in workspace.paper_state(REF).reactions.items()
    }
    replay = apply_patch(workspace, patch, **REF)
    assert replay["committed_count"] == 0
    assert replay["duplicate_count"] == len(patch["events"]) == 2
    assert journal.read_text(encoding="utf-8").splitlines() == lines_after
    assert {
        rid: reaction["version"] for rid, reaction in workspace.paper_state(REF).reactions.items()
    } == versions

    # 6. reviewed exports of the post-patch snapshot
    exported = export_reviewed(
        workspace, REF["project_id"], REF["paper_id"], publication_id=publication_id
    )
    output = Path(exported["out_dir"])
    manifest = json.loads((output / "export-manifest.json").read_text(encoding="utf-8"))
    for entry in manifest["files"]:
        payload = (output / entry["path"]).read_bytes()
        assert hashlib.sha256(payload).hexdigest() == entry["sha256"], entry["path"]

    assert manifest["trace"]["publication_id"] == publication_id
    assert [item["patch_id"] for item in manifest["trace"]["patches"]] == [patch["patch_id"]]
    traced = {item["reaction_id"]: item["event_id"] for item in manifest["trace"]["reactions"]}
    for event in patch["events"]:
        assert traced[event["reaction_id"]] == event["event_id"]
    assert exported["records"]["rph"]["rows"] == 2
    assert exported["records"]["ml-dataset"]["rows"] == 4

    # every artifact location is derivable from the publication id
    assert str(output).replace("\\", "/").endswith(
        f"exports/publication/{publication_id}/p05/B02-p05-r1"
    )
    assert (output / "rph" / "manifest.json").is_file()
    assert (workspace.root / "publications" / publication_id / "publication.json").is_file()
    assert (tmp_path / "p05.patch.json").is_file()
