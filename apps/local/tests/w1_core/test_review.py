"""Slice 3 gate B: claims, CAS, idempotency, checks reset, pose and undo.

Every assertion goes through ``apply_review_command`` — the same entry point the
HTTP layer uses — so these tests cover the real write path, not a shortcut.
"""

from __future__ import annotations

import copy
import json
import threading
from datetime import datetime, timedelta, timezone

import pytest

from chemex_local.review import ClaimStore, ReviewError, apply_review_command
from chemex_local.review.operations import CHECKS_KEYS
from chemex_local.workspace import open_workspace

ACTOR = {"actor_id": "local-dev", "display_name": "Local Reviewer"}
OTHER = {"actor_id": "reviewer-2", "display_name": "Second Reviewer"}


class FakeClock:
    """Deterministic server clock for claim TTL tests."""

    def __init__(self, start: datetime | None = None) -> None:
        self.now = start or datetime(2026, 12, 1, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture()
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture()
def claims(clock: FakeClock) -> ClaimStore:
    return ClaimStore(clock=clock)


@pytest.fixture()
def env(workspace, p05_package_path, claims):
    """Imported p05 + a claim held by the local reviewer."""
    from chemex_local.workspace import import_v1_package

    result = import_v1_package(workspace, p05_package_path, "proj_public_demo")
    ref = {"project_id": result["project_id"], "paper_id": result["paper_id"]}
    state = workspace.paper_state(ref)
    reaction_id = sorted(state.reactions)[0]
    claim = claims.acquire(ref, ACTOR["actor_id"])
    return {
        "workspace": workspace,
        "ref": ref,
        "state": state,
        "reaction_id": reaction_id,
        "claim": claim,
        "claims": claims,
    }


def _command(env, operation, *, expected_version=None, op_id="op_1", claim=None, actor=None):
    reaction = env["workspace"].paper_state(env["ref"]).reactions[env["reaction_id"]]
    return {
        "project_id": env["ref"]["project_id"],
        "paper_id": env["ref"]["paper_id"],
        "reaction_id": env["reaction_id"],
        "client_op_id": op_id,
        "claim_id": (claim or env["claim"])["claim_id"],
        "expected_version": expected_version if expected_version is not None else reaction["version"],
        "operation": operation,
    }


def _submit(env, operation, **kwargs):
    actor = kwargs.pop("actor", ACTOR)
    return apply_review_command(
        env["workspace"], _command(env, operation, **kwargs), claims=env["claims"], actor=actor
    )


def _complete_checks(evidence_id="ev_row13"):
    return {
        key: {"result": "matched", "evidence_ids": [evidence_id], "reason": None} for key in CHECKS_KEYS
    }


def _reaction(env):
    return env["workspace"].paper_state(env["ref"]).reactions[env["reaction_id"]]


# --------------------------------------------------------------------------- #
# Claims
# --------------------------------------------------------------------------- #


def test_claim_is_per_paper_and_exclusive(env, claims):
    with pytest.raises(ReviewError) as error:
        claims.acquire(env["ref"], OTHER["actor_id"])
    assert error.value.code == "claim_held"
    # Same subject resumes the same claim instead of creating a second one.
    resumed = claims.acquire(env["ref"], ACTOR["actor_id"])
    assert resumed["claim_id"] == env["claim"]["claim_id"]
    # A different paper is a different lease.
    other_paper = {"project_id": env["ref"]["project_id"], "paper_id": "p06"}
    other_claim = claims.acquire(other_paper, OTHER["actor_id"])
    assert other_claim["claim_id"] != env["claim"]["claim_id"]


def test_claim_held_by_other_is_423(env, claims):
    with pytest.raises(ReviewError) as error:
        claims.acquire(env["ref"], OTHER["actor_id"])
    assert error.value.code == "claim_held"
    assert error.value.status == 423
    assert error.value.claim_expires_at is not None


def test_claim_ttl_expiry_lets_another_actor_take_over(env, claims, clock):
    first = claims.peek(env["ref"])
    assert first["claim_id"] == env["claim"]["claim_id"]
    clock.advance(120)
    assert claims.peek(env["ref"]) is None
    taken = claims.acquire(env["ref"], OTHER["actor_id"])
    assert taken["actor_id"] == OTHER["actor_id"]
    assert taken["claim_id"] != env["claim"]["claim_id"]


def test_renew_extends_expiry_and_rejects_foreign_claim(env, claims, clock):
    clock.advance(30)
    renewed = claims.renew(env["ref"], env["claim"]["claim_id"], ACTOR["actor_id"])
    assert renewed["expires_at"] > env["claim"]["expires_at"]
    clock.advance(100)
    renewed_again = claims.renew(env["ref"], env["claim"]["claim_id"], ACTOR["actor_id"])
    assert renewed_again["expires_at"] > renewed["expires_at"]
    with pytest.raises(ReviewError) as error:
        claims.renew(env["ref"], env["claim"]["claim_id"], OTHER["actor_id"])
    assert error.value.code == "claim_held"


def test_release_removes_the_claim(env, claims):
    claims.release(env["ref"], env["claim"]["claim_id"], ACTOR["actor_id"])
    assert claims.peek(env["ref"]) is None
    claims.release(env["ref"], env["claim"]["claim_id"], ACTOR["actor_id"])  # idempotent no-op


def test_stale_release_from_a_refreshed_page_keeps_the_renewed_lease(env, claims, clock):
    """A refresh by the same subject resumes the claim id; the old page's late
    'release on leave' (carrying its last known expiry) must not drop it."""
    first = claims.peek(env["ref"])
    clock.advance(30)
    # The refreshed page acquires: same claim id, a later expiry.
    resumed = claims.acquire(env["ref"], ACTOR["actor_id"])
    assert resumed["claim_id"] == first["claim_id"]
    assert resumed["expires_at"] > first["expires_at"]
    claims.release(env["ref"], first["claim_id"], ACTOR["actor_id"], expected_expires_at=first["expires_at"])
    assert claims.peek(env["ref"]) is not None
    # The page that actually holds the lease can still release it.
    claims.release(env["ref"], resumed["claim_id"], ACTOR["actor_id"], expected_expires_at=resumed["expires_at"])
    assert claims.peek(env["ref"]) is None


def test_command_without_claim_is_rejected(env, claims):
    claims.release(env["ref"], env["claim"]["claim_id"], ACTOR["actor_id"])
    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "flag", "tag": "other", "note": "x"})
    assert error.value.code == "claim_required"


def test_command_with_expired_claim_is_rejected(env, clock):
    clock.advance(121)
    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "flag", "tag": "other", "note": "x"})
    assert error.value.code == "claim_expired"


# --------------------------------------------------------------------------- #
# verify
# --------------------------------------------------------------------------- #


def test_verify_requires_all_four_checks(env):
    partial = _complete_checks()
    partial["outcomes"] = {"result": "unchecked", "evidence_ids": [], "reason": None}
    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "verify", "checks": partial})
    assert error.value.code == "invalid_payload"

    without_proof = _complete_checks()
    without_proof["structures"] = {"result": "matched", "evidence_ids": [], "reason": None}
    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "verify", "checks": without_proof})
    assert error.value.code == "invalid_payload"


def test_verify_commits_event_and_bumps_version(env):
    ack = _submit(env, {"kind": "verify", "checks": _complete_checks()})
    event = ack["event"]
    assert ack["seq"] == 2  # seq 1 was the ingest
    assert event["base_version"] == 1
    assert event["next_version"] == 2
    assert event["actor"] == ACTOR
    assert event["baseline_sha256"] == _reaction(env)["legacy"]["baseline_sha256"]
    assert event["template_added"] is None
    reaction = _reaction(env)
    assert reaction["status"] == "verified"
    assert reaction["version"] == 2
    assert reaction["last_decision"]["event_id"] == event["event_id"]
    assert reaction["checks"]["structures"]["result"] == "matched"


def test_verify_allows_reason_instead_of_evidence(env):
    checks = {key: {"result": "not_reported", "evidence_ids": [], "reason": "cell is empty"} for key in CHECKS_KEYS}
    ack = _submit(env, {"kind": "verify", "checks": checks})
    assert ack["event"]["next_version"] == 2
    assert _reaction(env)["status"] == "verified"


def test_verify_blocks_needs_fix_even_with_evidence(env):
    checks = _complete_checks()
    checks["conditions"] = {"result": "needs_fix", "evidence_ids": ["ev_row13"], "reason": "wrong temperature"}
    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "verify", "checks": checks})
    assert error.value.code == "invalid_payload"
    assert "needs_fix" in str(error.value)
    assert _reaction(env)["status"] == "pending"


def test_verify_rejects_evidence_not_on_the_reaction(env):
    checks = _complete_checks()
    checks["provenance"]["evidence_ids"] = ["ev_from_another_reaction"]
    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "verify", "checks": checks})
    assert error.value.code == "invalid_payload"
    assert "not present" in str(error.value)
    assert _reaction(env)["version"] == 1


# --------------------------------------------------------------------------- #
# CAS and concurrency
# --------------------------------------------------------------------------- #


def test_version_conflict_returns_409_and_changes_nothing(env):
    _submit(env, {"kind": "verify", "checks": _complete_checks()}, op_id="op_1")
    before = copy.deepcopy(_reaction(env))
    journal = env["workspace"].journal_path(env["ref"]["project_id"], env["ref"]["paper_id"])
    lines_before = len(journal.read_bytes().splitlines())

    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "flag", "tag": "other", "note": "late"}, expected_version=1, op_id="op_2")
    assert error.value.code == "version_conflict"
    assert error.value.status == 409
    assert error.value.current_version == 2
    assert _reaction(env) == before, "a rejected command must not mutate the projection"
    assert len(journal.read_bytes().splitlines()) == lines_before, "a rejected command must not append"


def test_two_concurrent_submissions_have_exactly_one_winner(env):
    outcomes: list[dict] = []
    errors: list[ReviewError] = []
    lock = threading.Lock()

    def worker(op_id: str) -> None:
        try:
            ack = apply_review_command(
                env["workspace"],
                _command(env, {"kind": "flag", "tag": "other", "note": op_id}, expected_version=1, op_id=op_id),
                claims=env["claims"],
                actor=ACTOR,
            )
            with lock:
                outcomes.append(ack)
        except ReviewError as error:  # pragma: no cover - asserted below
            with lock:
                errors.append(error)

    threads = [threading.Thread(target=worker, args=(f"race_{index}",)) for index in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(outcomes) == 1, f"exactly one submission must win, got {len(outcomes)}"
    assert len(errors) == 1
    assert errors[0].code == "version_conflict"
    assert errors[0].current_version == 2
    reaction = _reaction(env)
    assert reaction["version"] == 2
    assert reaction["status"] == "flagged"
    journal = env["workspace"].journal_path(env["ref"]["project_id"], env["ref"]["paper_id"])
    assert len(journal.read_bytes().splitlines()) == 2  # ingest + one review


def test_two_actors_cannot_both_claim(env, claims):
    claims.release(env["ref"], env["claim"]["claim_id"], ACTOR["actor_id"])
    results: list[str] = []
    lock = threading.Lock()

    def worker(actor_id: str) -> None:
        try:
            claims.acquire(env["ref"], actor_id)
            with lock:
                results.append(actor_id)
        except ReviewError as error:
            with lock:
                results.append(f"rejected:{error.code}")

    threads = [threading.Thread(target=worker, args=(name,)) for name in ("a1", "a2", "a3")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len([item for item in results if not item.startswith("rejected:")]) == 1
    assert results.count("rejected:claim_held") == 2


# --------------------------------------------------------------------------- #
# Idempotency
# --------------------------------------------------------------------------- #


def test_same_client_op_returns_original_ack(env):
    operation = {"kind": "flag", "tag": "other", "note": "same"}
    first = _submit(env, operation, op_id="op_same")
    journal = env["workspace"].journal_path(env["ref"]["project_id"], env["ref"]["paper_id"])
    lines = len(journal.read_bytes().splitlines())

    # Retry with the same payload, even though the version moved on.
    second = _submit(env, copy.deepcopy(operation), expected_version=1, op_id="op_same")
    assert second["event"]["event_id"] == first["event"]["event_id"]
    assert second["seq"] == first["seq"]
    assert len(journal.read_bytes().splitlines()) == lines
    assert _reaction(env)["version"] == 2


def test_same_client_op_with_different_payload_conflicts(env):
    _submit(env, {"kind": "flag", "tag": "other", "note": "first"}, op_id="op_dup")
    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "flag", "tag": "other", "note": "different"}, expected_version=1, op_id="op_dup")
    assert error.value.code == "version_conflict"
    assert error.value.current_version == 2


def test_idempotency_survives_a_replay(env):
    first = _submit(env, {"kind": "flag", "tag": "other", "note": "durable"}, op_id="op_replay")
    reopened = open_workspace(env["workspace"].root)
    claims = ClaimStore()
    claim = claims.acquire(env["ref"], ACTOR["actor_id"])
    retry = apply_review_command(
        reopened,
        {
            **_command(env, {"kind": "flag", "tag": "other", "note": "durable"}, expected_version=1, op_id="op_replay"),
            "claim_id": claim["claim_id"],
        },
        claims=claims,
        actor=ACTOR,
    )
    assert retry["event"]["event_id"] == first["event"]["event_id"]
    assert retry["seq"] == first["seq"]


# --------------------------------------------------------------------------- #
# edit: checks reset and pose
# --------------------------------------------------------------------------- #


def _conditions_edit(env, temperature=200):
    conditions = copy.deepcopy(_reaction(env)["conditions"])
    conditions["temperature"]["value"]["value"] = temperature
    return {"kind": "edit", "changes": [{"kind": "conditions", "value": conditions}], "note": "re-measured"}


def test_substantive_edit_resets_related_check_and_status(env):
    _submit(env, {"kind": "verify", "checks": _complete_checks()}, op_id="op_verify")
    assert _reaction(env)["status"] == "verified"

    ack = _submit(env, _conditions_edit(env), op_id="op_edit")
    reaction = _reaction(env)
    assert ack["event"]["next_version"] == 3
    assert reaction["status"] == "pending", "a verified record goes back to pending"
    assert reaction["checks"]["conditions"] == {"result": "unchecked", "evidence_ids": [], "reason": None}
    # Unrelated checks keep their verified result.
    assert reaction["checks"]["structures"]["result"] == "matched"
    assert reaction["conditions"]["temperature"]["value"]["value"] == 200


def test_structure_edit_resets_structures_check(env):
    _submit(env, {"kind": "verify", "checks": _complete_checks()}, op_id="op_verify")
    reaction = _reaction(env)
    participant = reaction["reactants"][0]
    mol = {
        "canonical_smiles": None,
        "molblock_v3000": "M  V30 BEGIN CTAB\nM  V30 END CTAB\n",
        "coordinate_origin": "none",
        "source_crop_id": None,
        "depiction": {
            "basis": "generated",
            "template_id": None,
            "template_revision": None,
            "aligned_molblock_v3000": None,
            "rotate_quarters": 0,
            "flip_x": False,
            "flip_y": False,
        },
    }
    _submit(
        env,
        {
            "kind": "edit",
            "changes": [
                {
                    "kind": "structure",
                    "participant_id": participant["participant_id"],
                    "value": {"state": "reported", "value": mol, "evidence_ids": ["ev_row13"], "origin": "human"},
                }
            ],
            "note": "structure added",
        },
        op_id="op_structure",
    )
    reaction = _reaction(env)
    assert reaction["checks"]["structures"]["result"] == "unchecked"
    assert reaction["status"] == "pending"
    assert reaction["reactants"][0]["structure"]["state"] == "reported"


def test_pose_edit_keeps_status_and_checks(env):
    _submit(env, {"kind": "verify", "checks": _complete_checks()}, op_id="op_verify")
    # Give the substrate a reported structure first (pose needs one to derive from).
    reaction = _reaction(env)
    participant = reaction["reactants"][0]
    mol = {
        "canonical_smiles": None,
        "molblock_v3000": "M  V30 BEGIN CTAB\nM  V30 END CTAB\n",
        "coordinate_origin": "none",
        "source_crop_id": None,
        "depiction": {
            "basis": "generated",
            "template_id": None,
            "template_revision": None,
            "aligned_molblock_v3000": None,
            "rotate_quarters": 0,
            "flip_x": False,
            "flip_y": False,
        },
    }
    _submit(
        env,
        {
            "kind": "edit",
            "changes": [
                {
                    "kind": "structure",
                    "participant_id": participant["participant_id"],
                    "value": {"state": "reported", "value": mol, "evidence_ids": ["ev_row13"], "origin": "human"},
                }
            ],
            "note": "structure added",
        },
        op_id="op_structure",
    )
    _submit(env, {"kind": "verify", "checks": _complete_checks()}, op_id="op_verify2")
    assert _reaction(env)["status"] == "verified"
    version_before = _reaction(env)["version"]

    pose = {
        "basis": "generated",
        "template_id": None,
        "template_revision": None,
        "aligned_molblock_v3000": None,
        "rotate_quarters": 1,
        "flip_x": False,
        "flip_y": False,
    }
    _submit(
        env,
        {
            "kind": "edit",
            "changes": [{"kind": "pose", "participant_id": participant["participant_id"], "value": pose}],
            "note": "rotated",
        },
        op_id="op_pose",
    )
    reaction = _reaction(env)
    assert reaction["version"] == version_before + 1
    assert reaction["status"] == "verified", "a pose edit must not change the review status"
    assert reaction["checks"]["structures"]["result"] == "matched"
    assert reaction["reactants"][0]["structure"]["value"]["depiction"]["rotate_quarters"] == 1


def test_edit_requires_at_least_one_change(env):
    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "edit", "changes": [], "note": None})
    assert error.value.code == "invalid_payload"


# --------------------------------------------------------------------------- #
# undo
# --------------------------------------------------------------------------- #


def test_undo_cannot_retract_a_superseded_decision(env):
    verify_ack = _submit(env, {"kind": "verify", "checks": _complete_checks()}, op_id="op_verify")
    _submit(env, {"kind": "flag", "tag": "structure", "note": "smiles suspect"}, op_id="op_flag")
    assert _reaction(env)["status"] == "flagged"

    # The verify event is no longer the latest decision, so it cannot be undone.
    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "undo", "target_event_id": verify_ack["event"]["event_id"]}, op_id="op_undo")
    assert error.value.code == "version_conflict"
    assert error.value.current_version == 3
    assert _reaction(env)["status"] == "flagged"


def test_undo_only_latest_decision(env):
    first = _submit(env, {"kind": "flag", "tag": "other", "note": "one"}, op_id="op_1")
    _submit(env, {"kind": "flag", "tag": "other", "note": "two"}, op_id="op_2")
    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "undo", "target_event_id": first["event"]["event_id"]}, op_id="op_3")
    assert error.value.code == "version_conflict"
    assert error.value.current_version == 3


def test_undo_latest_flag_restores_verified(env):
    _submit(env, {"kind": "verify", "checks": _complete_checks()}, op_id="op_verify")
    flag_ack = _submit(env, {"kind": "flag", "tag": "outcome", "note": "yield doubt"}, op_id="op_flag")
    assert _reaction(env)["status"] == "flagged"
    checks_before = copy.deepcopy(_reaction(env)["checks"])

    _submit(env, {"kind": "undo", "target_event_id": flag_ack["event"]["event_id"]}, op_id="op_undo")
    reaction = _reaction(env)
    assert reaction["status"] == "verified"
    assert reaction["checks"] == checks_before
    assert reaction["last_decision"]["event_id"] != flag_ack["event"]["event_id"]
    assert reaction["version"] == 4


def test_undo_someone_elses_decision_is_refused(env, claims):
    ack = _submit(env, {"kind": "flag", "tag": "other", "note": "mine"}, op_id="op_mine")
    claims.release(env["ref"], env["claim"]["claim_id"], ACTOR["actor_id"])
    other_claim = claims.acquire(env["ref"], OTHER["actor_id"])
    with pytest.raises(ReviewError) as error:
        _submit(
            env,
            {"kind": "undo", "target_event_id": ack["event"]["event_id"]},
            claim=other_claim,
            actor=OTHER,
            op_id="op_undo_other",
        )
    assert error.value.code == "invalid_payload"


def test_undo_unknown_event_is_not_found(env):
    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "undo", "target_event_id": "evt_missing"}, op_id="op_undo_missing")
    assert error.value.code == "not_found"


# --------------------------------------------------------------------------- #
# reject / flag validation and replay
# --------------------------------------------------------------------------- #


def test_reject_requires_note_and_sets_status(env):
    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "reject", "tag": "out_of_scope", "note": ""})
    assert error.value.code == "invalid_payload"
    _submit(env, {"kind": "reject", "tag": "out_of_scope", "note": "not a reaction record"}, op_id="op_reject")
    reaction = _reaction(env)
    assert reaction["status"] == "rejected"
    assert reaction["last_decision"]["tag"] == "out_of_scope"


def test_events_replay_into_an_identical_projection(env):
    _submit(env, {"kind": "verify", "checks": _complete_checks()}, op_id="op_verify")
    _submit(env, {"kind": "flag", "tag": "other", "note": "later"}, op_id="op_flag")
    before = copy.deepcopy(env["workspace"].paper_state(env["ref"]).reactions)
    from chemex_local.workspace import replay_paper

    replayed = replay_paper(env["workspace"], env["ref"])
    assert {reaction["reaction_id"]: reaction for reaction in replayed["reactions"]} == before
    assert replayed["seq"] == 3


def test_review_event_validates_against_v2_schema(env, repo_root):
    import jsonschema

    ack = _submit(env, {"kind": "verify", "checks": _complete_checks()})
    schema = json.loads(
        (repo_root / "contracts" / "v2" / "schemas" / "model.review-event.schema.json").read_text(
            encoding="utf-8"
        )
    )
    jsonschema.Draft202012Validator(schema).validate(ack["event"])
