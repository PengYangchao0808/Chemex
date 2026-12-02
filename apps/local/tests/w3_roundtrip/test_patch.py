"""``apply-patch`` gate: preview + commit, dedupe, and whole-patch conflict safety."""

from __future__ import annotations

import copy
import json

import pytest

from chemex_local.publication import PublicationError, StubCloudError, apply_patch, preview_patch, publish
from chemex_local.workspace.store import subscribe
from fixtures import review_verify

REVIEWER_A = {"actor_id": "actor_reviewer_a", "display_name": "Reviewer A"}
REVIEWER_B = {"actor_id": "actor_reviewer_b", "display_name": "Reviewer B"}
REF = {"project_id": "proj_public_demo", "paper_id": "p05"}


def _journal_lines(workspace) -> list[dict]:
    path = workspace.journal_path(REF["project_id"], REF["paper_id"])
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _reaction_versions(workspace) -> dict[str, int]:
    state = workspace.paper_state(REF)
    return {reaction_id: reaction["version"] for reaction_id, reaction in state.reactions.items()}


def _two_reviewer_patch(workspace, cloud):
    published = publish(workspace, REF["project_id"], client=cloud)
    publication_id = published["publication_id"]
    reaction_ids = sorted(workspace.paper_state(REF).reactions)
    review_verify(cloud, publication_id, REF["paper_id"], actor=REVIEWER_A, reaction_id=reaction_ids[0])
    review_verify(cloud, publication_id, REF["paper_id"], actor=REVIEWER_B, reaction_id=reaction_ids[1])
    patch = cloud.export_patch(publication_id, REF["paper_id"])
    return publication_id, patch


def test_preview_commits_nothing(p05_workspace, cloud):
    _, patch = _two_reviewer_patch(p05_workspace, cloud)
    before_lines = len(_journal_lines(p05_workspace))

    plan = preview_patch(p05_workspace, patch, **REF)

    assert plan["conflicts"] == []
    assert plan["duplicates"] == []
    assert len(plan["would_commit"]) == 2
    assert plan["baseline"]["match"] is True
    assert plan["committed"] is False
    assert len(_journal_lines(p05_workspace)) == before_lines


def test_apply_commits_one_paper_level_line_and_broadcasts(p05_workspace, cloud):
    publication_id, patch = _two_reviewer_patch(p05_workspace, cloud)
    before_lines = len(_journal_lines(p05_workspace))
    events: list[dict] = []
    unsubscribe = subscribe(p05_workspace, REF, events.append)
    try:
        result = apply_patch(p05_workspace, patch, **REF)
    finally:
        unsubscribe()

    assert result["committed_count"] == 2
    assert result["duplicate_count"] == 0
    assert result["publication_id"] == publication_id
    lines = _journal_lines(p05_workspace)
    assert len(lines) == before_lines + 1
    body = lines[-1]["body"]
    assert body["kind"] == "apply_patch"
    assert body["patch_id"] == patch["patch_id"]
    assert [event["event_id"] for event in body["events"]] == result["committed_event_ids"]
    assert result["paper_snapshot_sha256"] == patch["paper_snapshot_sha256"]

    assert [event["kind"] for event in events] == ["patch_applied"]
    assert events[0]["seq"] == lines[-1]["seq"]
    assert sorted(events[0]["event_ids"]) == sorted(result["committed_event_ids"])

    verified = {
        reaction_id: reaction
        for reaction_id, reaction in p05_workspace.paper_state(REF).reactions.items()
        if reaction["status"] == "verified"
    }
    assert set(verified) == {event["reaction_id"] for event in patch["events"]}
    assert all(reaction["version"] == 2 for reaction in verified.values())


def test_replaying_the_same_patch_adds_nothing(p05_workspace, cloud):
    _, patch = _two_reviewer_patch(p05_workspace, cloud)
    apply_patch(p05_workspace, patch, **REF)
    lines_after_first = _journal_lines(p05_workspace)
    versions_after_first = _reaction_versions(p05_workspace)
    events: list[dict] = []
    unsubscribe = subscribe(p05_workspace, REF, events.append)
    try:
        replayed = apply_patch(p05_workspace, patch, **REF)
    finally:
        unsubscribe()

    assert replayed["committed_count"] == 0
    assert replayed["duplicate_count"] == 2
    assert sorted(replayed["duplicate_event_ids"]) == sorted(event["event_id"] for event in patch["events"])
    assert replayed["seq"] == lines_after_first[-1]["seq"]
    assert len(_journal_lines(p05_workspace)) == len(lines_after_first)
    assert _reaction_versions(p05_workspace) == versions_after_first
    assert events == [], "an all-duplicate import must not broadcast a live event"


def test_event_with_same_id_but_different_content_is_a_conflict(p05_workspace, cloud):
    _, patch = _two_reviewer_patch(p05_workspace, cloud)
    apply_patch(p05_workspace, patch, **REF)
    versions = _reaction_versions(p05_workspace)
    lines = _journal_lines(p05_workspace)

    tampered = copy.deepcopy(patch)
    tampered["events"][0]["actor"]["display_name"] = "Somebody Else"
    with pytest.raises(PublicationError) as caught:
        apply_patch(p05_workspace, tampered, **REF)

    error = caught.value
    assert error.code == "patch_conflict"
    assert error.details["conflicts"][0]["code"] == "event_content_conflict"
    assert error.details["conflicts"][0]["event_id"] == patch["events"][0]["event_id"]
    assert _reaction_versions(p05_workspace) == versions
    assert len(_journal_lines(p05_workspace)) == len(lines)


def test_stale_version_conflict_preserves_local_versions(p05_workspace, cloud):
    _, patch = _two_reviewer_patch(p05_workspace, cloud)
    versions = _reaction_versions(p05_workspace)
    lines = _journal_lines(p05_workspace)

    tampered = copy.deepcopy(patch)
    second = tampered["events"][1]
    second["base_version"] = second["base_version"] + 4
    second["next_version"] = second["base_version"] + 1
    second["after"]["version"] = second["next_version"]

    with pytest.raises(PublicationError) as caught:
        apply_patch(p05_workspace, tampered, **REF)

    conflicts = caught.value.details["conflicts"]
    assert conflicts and conflicts[0]["code"] == "version_conflict"
    assert conflicts[0]["local_version"] == versions[conflicts[0]["reaction_id"]]
    assert _reaction_versions(p05_workspace) == versions
    assert len(_journal_lines(p05_workspace)) == len(lines)


def test_wrong_baseline_digest_is_rejected_before_any_commit(p05_workspace, cloud):
    _, patch = _two_reviewer_patch(p05_workspace, cloud)
    versions = _reaction_versions(p05_workspace)
    lines = _journal_lines(p05_workspace)

    tampered = copy.deepcopy(patch)
    tampered["paper_snapshot_sha256"] = "0" * 64

    with pytest.raises(PublicationError) as caught:
        apply_patch(p05_workspace, tampered, **REF)

    assert caught.value.code == "baseline_mismatch"
    assert caught.value.details["baseline"]["match"] is False
    assert {item["code"] for item in caught.value.details["conflicts"]} == {"paper_snapshot_mismatch"}
    assert _reaction_versions(p05_workspace) == versions
    assert len(_journal_lines(p05_workspace)) == len(lines)


def test_missing_publication_snapshot_is_a_baseline_conflict(p05_workspace, cloud):
    published = publish(p05_workspace, REF["project_id"], client=cloud)
    reaction_id = sorted(p05_workspace.paper_state(REF).reactions)[0]
    review_verify(cloud, published["publication_id"], REF["paper_id"], actor=REVIEWER_A, reaction_id=reaction_id)
    patch = cloud.export_patch(published["publication_id"], REF["paper_id"])
    snapshot = (
        p05_workspace.root
        / "publications"
        / published["publication_id"]
        / "snapshots"
        / "p05.paper.json"
    )
    snapshot.rename(snapshot.with_suffix(".missing"))
    before = p05_workspace.journal_path(**REF).read_bytes()
    with pytest.raises(PublicationError) as caught:
        apply_patch(p05_workspace, patch, **REF)
    assert caught.value.code == "baseline_mismatch"
    assert caught.value.details["baseline"]["local_snapshot_missing"] is True
    assert p05_workspace.journal_path(**REF).read_bytes() == before


def test_unknown_publication_is_rejected(p05_workspace, cloud):
    _, patch = _two_reviewer_patch(p05_workspace, cloud)
    versions = _reaction_versions(p05_workspace)

    tampered = copy.deepcopy(patch)
    tampered["publication_id"] = "pub_never_published"
    with pytest.raises(PublicationError) as caught:
        apply_patch(p05_workspace, tampered, **REF)

    assert caught.value.code == "baseline_mismatch"
    assert _reaction_versions(p05_workspace) == versions


def test_frozen_conflict_fixture_is_rejected_wholesale(p05_workspace, cloud):
    """W0-A's frozen ``patch-conflict.json`` must fail without partial coverage."""
    from fixtures import CONTRACTS_FIXTURES

    publish(p05_workspace, REF["project_id"], client=cloud)
    patch = json.loads((CONTRACTS_FIXTURES / "patch-conflict.json").read_text(encoding="utf-8"))
    versions = _reaction_versions(p05_workspace)
    lines = _journal_lines(p05_workspace)

    with pytest.raises(PublicationError) as caught:
        apply_patch(p05_workspace, patch, **REF)

    error = caught.value
    assert error.code in ("baseline_mismatch", "patch_conflict")
    assert len(error.details["conflicts"]) == len(patch["events"])
    assert _reaction_versions(p05_workspace) == versions
    assert len(_journal_lines(p05_workspace)) == len(lines)


def test_foreign_paper_patch_is_rejected_by_the_route(p05_workspace, cloud):
    _, patch = _two_reviewer_patch(p05_workspace, cloud)
    with pytest.raises(PublicationError) as caught:
        apply_patch(p05_workspace, patch, project_id="proj_public_demo", paper_id="p06")
    assert caught.value.code == "invalid_payload"


def test_two_events_on_one_reaction_chain_inside_the_patch(p05_workspace, cloud):
    """A patch may carry an event per intervening decision (base == previous.next)."""
    published = publish(p05_workspace, REF["project_id"], client=cloud)
    publication_id = published["publication_id"]
    reaction_id = sorted(p05_workspace.paper_state(REF).reactions)[0]

    review_verify(cloud, publication_id, REF["paper_id"], actor=REVIEWER_A, reaction_id=reaction_id)
    claim = cloud.acquire_claim(publication_id, REF["paper_id"], REVIEWER_B)
    current = cloud.reaction(publication_id, REF["paper_id"], reaction_id)
    cloud.submit_review(
        publication_id,
        REF["paper_id"],
        actor=REVIEWER_B,
        command={
            "reaction_id": reaction_id,
            "operation": {"kind": "flag", "tag": "outcome", "note": "yield basis unclear"},
        },
        expected_version=current["version"],
        client_op_id="op_b_flag",
    )
    cloud.release_claim(publication_id, REF["paper_id"], claim.claim_id)
    patch = cloud.export_patch(publication_id, REF["paper_id"])
    assert [event["base_version"] for event in patch["events"]] == [1, 2]
    assert [event["next_version"] for event in patch["events"]] == [2, 3]

    result = apply_patch(p05_workspace, patch, **REF)

    assert result["committed_count"] == 2
    reaction = p05_workspace.paper_state(REF).reactions[reaction_id]
    assert reaction["version"] == 3
    assert reaction["status"] == "flagged"


def test_cloud_rejects_a_forged_asset_digest(cloud):
    with pytest.raises(StubCloudError) as caught:
        cloud.put_asset("pub_x", "med_x", "f" * 64, b"not the declared bytes")
    assert caught.value.code == "checksum_mismatch"
