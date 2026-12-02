"""Reviewed export gate: ``rph`` / ``ml-dataset`` / ``verified-sdf`` + traceability."""

from __future__ import annotations

import hashlib
import json

import pytest

from chemex_local.publication import PublicationError, apply_patch, export_reviewed, publish
from chemex_local.publication.export import verify_export_manifest
from fixtures import PAPER_ID, PROJECT_ID, RUN_ID, review_verify

REVIEWER_A = {"actor_id": "actor_reviewer_a", "display_name": "Reviewer A"}
REVIEWER_B = {"actor_id": "actor_reviewer_b", "display_name": "Reviewer B"}
REF = {"project_id": "proj_public_demo", "paper_id": "p05"}


def _patch_p05(workspace, cloud) -> dict:
    published = publish(workspace, REF["project_id"], client=cloud)
    publication_id = published["publication_id"]
    reaction_ids = sorted(workspace.paper_state(REF).reactions)
    review_verify(cloud, publication_id, REF["paper_id"], actor=REVIEWER_A, reaction_id=reaction_ids[0])
    review_verify(cloud, publication_id, REF["paper_id"], actor=REVIEWER_B, reaction_id=reaction_ids[1])
    patch = cloud.export_patch(publication_id, REF["paper_id"])
    apply_patch(workspace, patch, **REF)
    return patch


def test_rph_and_ml_dataset_come_from_the_v1_exporter(p05_workspace, cloud):
    patch = _patch_p05(p05_workspace, cloud)

    exported = export_reviewed(
        p05_workspace, REF["project_id"], REF["paper_id"], publication_id=patch["publication_id"]
    )

    paths = {file["path"] for file in exported["files"]}
    assert any(path.endswith(".rph.jsonl") for path in paths)
    assert any(path.endswith(".ml-dataset.jsonl") for path in paths)
    assert any(path.endswith(".ml-dataset.csv") for path in paths)
    assert "verified-sdf" in {file["format"] for file in exported["files"]}

    # the V1 exporter's own manifest proves the bridge was used, not re-implemented
    from pathlib import Path

    rph_manifest = json.loads((Path(exported["out_dir"]) / "rph" / "manifest.json").read_text(encoding="utf-8"))
    assert rph_manifest["paperId"] == "p05"
    assert rph_manifest["runId"] == "B02-p05-r1"
    assert rph_manifest["revision"] == 1
    assert rph_manifest["contract"] == "review-package/0.1.0"
    assert exported["records"]["rph"]["rows"] == 2
    assert exported["records"]["ml-dataset"]["rows"] == 4


def test_export_manifest_digests_match_the_bytes_on_disk(p05_workspace, cloud):
    from pathlib import Path

    patch = _patch_p05(p05_workspace, cloud)
    exported = export_reviewed(
        p05_workspace, REF["project_id"], REF["paper_id"], publication_id=patch["publication_id"]
    )

    root = Path(exported["out_dir"])
    manifest = json.loads((root / "export-manifest.json").read_text(encoding="utf-8"))
    assert manifest["publication_id"] == patch["publication_id"]
    assert {entry["path"] for entry in manifest["files"]} == {entry["path"] for entry in exported["files"]}
    for entry in manifest["files"]:
        payload = (root / entry["path"]).read_bytes()
        assert hashlib.sha256(payload).hexdigest() == entry["sha256"], entry["path"]
        assert len(payload) == entry["bytes"]

    # the verifier is a hard failure, never a warning
    tampered = json.loads(json.dumps(manifest))
    tampered["files"][0]["sha256"] = "0" * 64
    with pytest.raises(PublicationError) as caught:
        verify_export_manifest(tampered, root)
    assert caught.value.code == "checksum_mismatch"
    assert verify_export_manifest(manifest, root)


def test_exports_point_back_to_event_ids_and_next_version(p05_workspace, cloud):
    patch = _patch_p05(p05_workspace, cloud)
    exported = export_reviewed(
        p05_workspace, REF["project_id"], REF["paper_id"], publication_id=patch["publication_id"]
    )

    trace = exported["trace"]
    assert trace["publication_id"] == patch["publication_id"]
    assert len(trace["patches"]) == 1
    assert trace["patches"][0]["patch_id"] == patch["patch_id"]
    expected = {
        event["reaction_id"]: (event["event_id"], event["next_version"]) for event in patch["events"]
    }
    traced = {
        entry["reaction_id"]: (entry["event_id"], entry["next_version"]) for entry in trace["reactions"]
    }
    assert traced == expected
    for entry in exported["files"]:
        assert {
            (item["reaction_id"], item["event_id"], item["next_version"])
            for item in entry["reaction_versions"]
        } == {(rid, eid, nxt) for rid, (eid, nxt) in expected.items()}


def test_verified_only_refuses_to_export_unreviewed_papers(p05_workspace, cloud):
    publish(p05_workspace, REF["project_id"], client=cloud)
    with pytest.raises(PublicationError) as caught:
        export_reviewed(p05_workspace, REF["project_id"], REF["paper_id"])
    assert caught.value.code == "nothing_verified"


def test_verified_sdf_writes_real_structures_with_provenance(media_workspace, cloud):
    published = publish(media_workspace, PROJECT_ID, client=cloud)
    publication_id = published["publication_id"]
    reaction_ids = sorted(media_workspace.paper_state({"project_id": PROJECT_ID, "paper_id": PAPER_ID}).reactions)
    pending = [
        reaction_id
        for reaction_id in reaction_ids
        if media_workspace.paper_state({"project_id": PROJECT_ID, "paper_id": PAPER_ID}).reactions[reaction_id][
            "status"
        ]
        != "verified"
    ]
    assert pending, "the fixture must contain a pending reaction to review"
    review_verify(cloud, publication_id, PAPER_ID, actor=REVIEWER_A, reaction_id=pending[0])
    patch = cloud.export_patch(publication_id, PAPER_ID)
    apply_patch(media_workspace, patch, project_id=PROJECT_ID, paper_id=PAPER_ID)

    exported = export_reviewed(
        media_workspace,
        PROJECT_ID,
        PAPER_ID,
        publication_id=publication_id,
        run_id=RUN_ID,
        out_dir=f"publication/{publication_id}/{PAPER_ID}/{RUN_ID}",
    )

    sdf_file = next(file for file in exported["files"] if file["path"].endswith(".verified-sdf"))
    from pathlib import Path

    payload = (Path(exported["out_dir"]) / sdf_file["path"]).read_text(encoding="utf-8")
    records = [block for block in payload.split("$$$$") if block.strip()]
    assert len(records) == exported["records"]["verified-sdf"]["records"] >= 2
    assert "reaction_id" in payload and "event_id" in payload
    applied_event_ids = {event["event_id"] for event in patch["events"]}
    assert any(event_id and event_id in payload for event_id in applied_event_ids)
    assert "next_version" in payload
    assert "$$$$" in payload


def test_export_is_written_under_the_workspace_exports_root(p05_workspace, cloud):
    from pathlib import Path

    patch = _patch_p05(p05_workspace, cloud)
    exported = export_reviewed(
        p05_workspace, REF["project_id"], REF["paper_id"], publication_id=patch["publication_id"]
    )
    assert Path(exported["out_dir"]).resolve().is_relative_to((Path(p05_workspace.root) / "exports").resolve())
    assert Path(exported["manifest_path"]).is_file()
