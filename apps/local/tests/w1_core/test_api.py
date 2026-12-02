"""Slice 4 gate C: the whole local HTTP + WS surface.

Chain: session -> project -> import -> list -> get -> claim -> review -> conflict
-> undo -> export, plus the error envelope, media/source 404s, patch round-trip
and the WebSocket resume cursor.

``TestClient`` (Starlette, ASGI transport) is used because the WebSocket cursor
behaviour is part of the gate; the live fan-out is covered at the hub level to
keep the suite deterministic.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
import urllib.parse
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chemex_local.api.live import LiveHub
from chemex_local.app import create_app
from chemex_local.review.operations import CHECKS_KEYS

P05 = "benchmark/fixtures/nitrone-3plus2/paper-p05.review-package.json"
REPO_ROOT = Path(__file__).resolve().parents[4]
PROJECT = "proj_public_demo"
PAPER = "p05"


@pytest.fixture()
def app_env():
    root = Path(tempfile.mkdtemp(prefix="cxw1-api-"))
    try:
        app = create_app(root / "ws")
        client = TestClient(app)
        yield app, client
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.fixture()
def api(app_env):
    app, client = app_env
    return client


@pytest.fixture()
def imported(api):
    response = api.post(
        "/api/v2/projects",
        json={"project_id": PROJECT, "title": "Nitrone demo", "description": "public six-entry subset"},
    )
    assert response.status_code == 201
    package = (REPO_ROOT / P05).read_bytes()
    response = api.post(
        f"/api/v2/projects/{PROJECT}/imports",
        files={"package": ("paper-p05.review-package.json", package, "application/json")},
    )
    assert response.status_code == 200, response.text
    return response.json()["value"]


def _reactions(api):
    response = api.get(f"/api/v2/projects/{PROJECT}/papers/{PAPER}/reactions")
    assert response.status_code == 200, response.text
    return response.json()["value"]["items"]


def _reaction_path(reaction_id: str) -> str:
    base = f"/api/v2/projects/{PROJECT}/papers/{PAPER}/reactions"
    return f"{base}/{urllib.parse.quote(reaction_id, safe='')}"


def _claim(api) -> str:
    response = api.post(f"/api/v2/projects/{PROJECT}/papers/{PAPER}/claim")
    assert response.status_code == 200, response.text
    return response.json()["value"]["claim_id"]


def _checks():
    return {key: {"result": "matched", "evidence_ids": ["ev_row13"], "reason": None} for key in CHECKS_KEYS}


def _review(api, reaction_id: str, claim_id: str, operation: dict, *, expected_version: int, op_id: str):
    return api.post(
        _reaction_path(reaction_id) + "/review",
        json={
            "client_op_id": op_id,
            "claim_id": claim_id,
            "expected_version": expected_version,
            "operation": operation,
        },
    )


# --------------------------------------------------------------------------- #
# Envelope, session, catalog
# --------------------------------------------------------------------------- #


def test_session_uses_the_envelope(api):
    response = api.get("/api/v2/session")
    body = response.json()
    assert response.status_code == 200
    assert body["ok"] is True
    assert body["value"]["mode"] == "local"
    assert body["value"]["actor"]["actor_id"]


def test_unconfigured_workspace_still_answers_the_envelope():
    app = create_app(None)
    client = TestClient(app)
    assert app.state.features["workspace"] is False
    assert app.state.features["workspace_reason"]
    assert client.get("/api/v2/session").status_code == 200
    response = client.get("/api/v2/projects")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_unknown_route_uses_the_error_envelope(api):
    response = api.get("/api/v2/does-not-exist")
    assert response.status_code == 404
    error = response.json()["error"]
    assert set(error) == {"code", "message", "current_version", "claim_expires_at", "conflict_event_ids"}
    assert error["code"] == "not_found"
    assert error["conflict_event_ids"] == []


def test_import_then_catalog_reflects_the_paper(imported, api):
    assert imported["paper_id"] == PAPER
    assert imported["seq"] == 1
    assert imported["import_id"]

    projects = api.get("/api/v2/projects").json()["value"]["items"]
    assert len(projects) == 1
    assert projects[0]["counts"] == {
        "papers": 1,
        "reactions": 6,
        "pending": 6,
        "verified": 0,
        "flagged": 0,
        "rejected": 0,
    }

    papers = api.get(f"/api/v2/projects/{PROJECT}/papers").json()["value"]["items"]
    assert len(papers) == 1
    assert papers[0]["counts"]["reactions"] == 6

    reactions = _reactions(api)
    assert len(reactions) == 6
    assert [reaction["entry_label"] for reaction in reactions] == ["10", "11", "12", "13", "14", "15"]

    single = api.get(_reaction_path(reactions[0]["reaction_id"]))
    assert single.status_code == 200
    detail = single.json()["value"]
    assert detail["reaction"]["reaction_id"] == reactions[0]["reaction_id"]
    assert detail["seq"] == 1
    assert detail["proposals"] == []


def test_reaction_id_in_path_survives_percent_encoding(api, imported):
    reactions = _reactions(api)
    reaction_id = reactions[0]["reaction_id"]
    # Percent-encoded as a path segment (what a browser client sends).
    encoded = api.get(f"/api/v2/projects/{PROJECT}/papers/{PAPER}/reactions/{urllib.parse.quote(reaction_id, safe='.')}")
    assert encoded.status_code == 200, encoded.text
    # Already-decoded spelling must resolve to the same canonical id.
    decoded = api.get(f"/api/v2/projects/{PROJECT}/papers/{PAPER}/reactions/{reaction_id.replace('%2D', '-')}")
    assert decoded.status_code == 200, decoded.text
    assert decoded.json()["value"]["reaction"]["reaction_id"] == reaction_id


def test_import_requires_an_existing_project(api):
    package = (REPO_ROOT / P05).read_bytes()
    response = api.post(
        "/api/v2/projects/missing_project/imports",
        files={"package": ("p05.json", package, "application/json")},
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_import_rejects_an_invalid_package(api):
    api.post("/api/v2/projects", json={"project_id": PROJECT, "title": "t", "description": ""})
    response = api.post(
        f"/api/v2/projects/{PROJECT}/imports",
        files={"package": ("bad.json", b'{"schemaVersion":"9.9.9"}', "application/json")},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_payload"


def test_paging_cursor_is_stable(api, imported):
    first = api.get(f"/api/v2/projects/{PROJECT}/papers/{PAPER}/reactions?limit=2").json()["value"]
    assert len(first["items"]) == 2
    assert first["next_cursor"]
    second = api.get(
        f"/api/v2/projects/{PROJECT}/papers/{PAPER}/reactions?limit=2&cursor={first['next_cursor']}"
    ).json()["value"]
    assert len(second["items"]) == 2
    assert {item["reaction_id"] for item in first["items"]}.isdisjoint(
        {item["reaction_id"] for item in second["items"]}
    )
    # Re-requesting the same cursor yields the same page.
    again = api.get(
        f"/api/v2/projects/{PROJECT}/papers/{PAPER}/reactions?limit=2&cursor={first['next_cursor']}"
    ).json()["value"]
    assert again == second


def test_bad_cursor_and_unknown_query_are_rejected(api, imported):
    response = api.get(f"/api/v2/projects/{PROJECT}/papers/{PAPER}/reactions?cursor=zzzz")
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_payload"
    response = api.get(f"/api/v2/projects/{PROJECT}/papers/{PAPER}/reactions?bogus=1")
    assert response.status_code == 400


# --------------------------------------------------------------------------- #
# Claims, review, conflict, undo
# --------------------------------------------------------------------------- #


def test_claim_is_exclusive_across_subjects(api, app_env, imported):
    app, _client = app_env
    first = _claim(api)
    app.state.actor = {"actor_id": "reviewer-2", "display_name": "Second"}
    response = api.post(f"/api/v2/projects/{PROJECT}/papers/{PAPER}/claim")
    assert response.status_code == 423
    error = response.json()["error"]
    assert error["code"] == "claim_held"
    assert error["claim_expires_at"] is not None
    app.state.actor = {"actor_id": "local-dev", "display_name": "Local Reviewer"}
    renewed = api.patch(f"/api/v2/projects/{PROJECT}/papers/{PAPER}/claim/{first}")
    assert renewed.status_code == 200
    assert renewed.json()["value"]["claim_id"] == first
    released = api.delete(f"/api/v2/projects/{PROJECT}/papers/{PAPER}/claim/{first}")
    assert released.status_code == 204


def test_review_conflict_then_undo(api, imported):
    reaction_id = _reactions(api)[0]["reaction_id"]
    claim_id = _claim(api)

    ack = _review(
        api,
        reaction_id,
        claim_id,
        {"kind": "verify", "checks": _checks()},
        expected_version=1,
        op_id="op_verify",
    )
    assert ack.status_code == 200, ack.text
    event = ack.json()["value"]["event"]
    assert ack.json()["value"]["seq"] == 2
    assert event["next_version"] == 2

    # Stale expected_version -> 409 with current_version, no state change.
    conflict = _review(
        api,
        reaction_id,
        claim_id,
        {"kind": "flag", "tag": "other", "note": "late"},
        expected_version=1,
        op_id="op_late",
    )
    assert conflict.status_code == 409
    error = conflict.json()["error"]
    assert error["code"] == "version_conflict"
    assert error["current_version"] == 2
    detail = api.get(_reaction_path(reaction_id)).json()["value"]["reaction"]
    assert detail["status"] == "verified"
    assert detail["version"] == 2

    undo = _review(
        api,
        reaction_id,
        claim_id,
        {"kind": "undo", "target_event_id": event["event_id"]},
        expected_version=2,
        op_id="op_undo",
    )
    assert undo.status_code == 200, undo.text
    assert undo.json()["value"]["seq"] == 3
    restored = api.get(_reaction_path(reaction_id)).json()["value"]["reaction"]
    assert restored["status"] == "pending"
    assert restored["version"] == 3


def test_review_without_claim_is_409(api, imported):
    reaction_id = _reactions(api)[0]["reaction_id"]
    response = _review(
        api,
        reaction_id,
        "clm_missing",
        {"kind": "flag", "tag": "other", "note": "x"},
        expected_version=1,
        op_id="op_no_claim",
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "claim_required"


def test_review_idempotent_retry_returns_the_same_ack(api, imported):
    reaction_id = _reactions(api)[0]["reaction_id"]
    claim_id = _claim(api)
    operation = {"kind": "flag", "tag": "outcome", "note": "yield doubt"}
    first = _review(api, reaction_id, claim_id, operation, expected_version=1, op_id="op_same")
    second = _review(api, reaction_id, claim_id, operation, expected_version=1, op_id="op_same")
    assert first.status_code == second.status_code == 200
    assert first.json()["value"]["event"]["event_id"] == second.json()["value"]["event"]["event_id"]
    assert first.json()["value"]["seq"] == second.json()["value"]["seq"]


# --------------------------------------------------------------------------- #
# Media, sources, exports, patch
# --------------------------------------------------------------------------- #


def test_unknown_media_and_unattached_source_are_not_found(api, imported):
    media = api.get(f"/api/v2/projects/{PROJECT}/papers/{PAPER}/media/med_nope")
    assert media.status_code == 404
    assert media.json()["error"]["code"] == "not_found"
    page = api.get(f"/api/v2/projects/{PROJECT}/papers/{PAPER}/sources/src_workbook/pages/1")
    assert page.status_code == 404
    assert page.json()["error"]["code"] == "not_found"


def test_export_is_a_zip_with_a_sha256_manifest(api, imported):
    reaction_id = _reactions(api)[0]["reaction_id"]
    claim_id = _claim(api)
    _review(api, reaction_id, claim_id, {"kind": "verify", "checks": _checks()}, expected_version=1, op_id="op_export")
    response = api.get(f"/api/v2/projects/{PROJECT}/exports/review-package")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/zip"
    archive = zipfile.ZipFile(BytesIO(response.content))
    names = set(archive.namelist())
    assert "manifest.json" in names
    package_name = next(name for name in names if name.endswith(".review-package.json"))
    manifest = json.loads(archive.read("manifest.json"))
    assert manifest["format"] == "review-package"
    assert manifest["verified_only"] is True
    assert manifest["journal_archive"] == "excluded"
    assert manifest["files"]
    import hashlib

    for entry in manifest["files"]:
        payload = archive.read(entry["path"])
        assert hashlib.sha256(payload).hexdigest() == entry["sha256"]
        assert len(payload) == entry["bytes"]
    package = json.loads(archive.read(package_name))
    assert [item["experimentId"] for item in package["experiments"]] == ["exp_10"]
    assert all(item["status"] == "human_confirmed" for item in package["experiments"])
    assert not any(name.endswith("review_log.jsonl") for name in names)


def test_all_frozen_export_formats_use_real_implementations(api, imported):
    reaction_id = _reactions(api)[0]["reaction_id"]
    claim_id = _claim(api)
    _review(api, reaction_id, claim_id, {"kind": "verify", "checks": _checks()}, expected_version=1, op_id="op_sdf")
    response = api.get(f"/api/v2/projects/{PROJECT}/exports/verified-sdf")
    assert response.status_code == 200, response.text
    archive = zipfile.ZipFile(BytesIO(response.content))
    assert any(name.endswith(".verified-sdf") for name in archive.namelist())
    response = api.get(f"/api/v2/projects/{PROJECT}/exports/nonsense")
    assert response.status_code == 400


def _publish_baseline(app_env):
    from chemex_local.publication import StubCloud, publish

    app, _client = app_env
    return publish(app.state.chemex_workspace, PROJECT, client=StubCloud())


def test_patch_round_trip_is_idempotent(api, app_env, imported):
    _publish_baseline(app_env)
    reaction_id = _reactions(api)[0]["reaction_id"]
    claim_id = _claim(api)
    _review(api, reaction_id, claim_id, {"kind": "verify", "checks": _checks()}, expected_version=1, op_id="op_v")
    patch = api.get(f"/api/v2/projects/{PROJECT}/papers/{PAPER}/patch").json()["value"]
    assert patch["schema_version"] == "2.0.0"
    assert len(patch["events"]) == 1
    assert patch["paper_snapshot_sha256"]

    first = api.post(f"/api/v2/projects/{PROJECT}/papers/{PAPER}/patch/import", json=patch)
    assert first.status_code == 200, first.text
    assert first.json()["value"]["committed_event_ids"] == []
    assert first.json()["value"]["duplicate_event_ids"] == [patch["events"][0]["event_id"]]
    assert first.json()["value"]["seq"] == 2


def test_patch_conflict_lists_the_offending_events(api, app_env, imported):
    _publish_baseline(app_env)
    reaction_id = _reactions(api)[0]["reaction_id"]
    claim_id = _claim(api)
    _review(api, reaction_id, claim_id, {"kind": "verify", "checks": _checks()}, expected_version=1, op_id="op_v")
    patch = api.get(f"/api/v2/projects/{PROJECT}/papers/{PAPER}/patch").json()["value"]
    forged = json.loads(json.dumps(patch))
    forged["patch_id"] = "pat_forged"
    forged["events"][0]["event_id"] = "evt_forged"
    forged["events"][0]["base_version"] = 7
    response = api.post(f"/api/v2/projects/{PROJECT}/papers/{PAPER}/patch/import", json=forged)
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "patch_conflict"
    assert error["conflict_event_ids"] == ["evt_forged"]


# --------------------------------------------------------------------------- #
# Gate C: one test walks session -> import -> list -> claim -> review -> undo -> export
# --------------------------------------------------------------------------- #


def test_full_chain_session_import_list_claim_review_undo_export(api):
    # 1. session
    session = api.get("/api/v2/session")
    assert session.status_code == 200 and session.json()["ok"] is True

    # 2. project + import
    assert api.post(
        "/api/v2/projects",
        json={"project_id": PROJECT, "title": "Chain project", "description": ""},
    ).status_code == 201
    package = (REPO_ROOT / P05).read_bytes()
    imported = api.post(
        f"/api/v2/projects/{PROJECT}/imports",
        files={"package": ("p05.json", package, "application/json")},
    )
    assert imported.status_code == 200, imported.text
    assert imported.json()["value"]["seq"] == 1

    # 3. list papers and reactions
    papers = api.get(f"/api/v2/projects/{PROJECT}/papers").json()["value"]["items"]
    assert len(papers) == 1 and papers[0]["counts"]["reactions"] == 6
    reactions = _reactions(api)
    assert len(reactions) == 6
    reaction_id = reactions[0]["reaction_id"]

    # 4. claim
    claim = api.post(f"/api/v2/projects/{PROJECT}/papers/{PAPER}/claim")
    assert claim.status_code == 200
    claim_id = claim.json()["value"]["claim_id"]

    # 5. review (verify)
    verified = _review(
        api, reaction_id, claim_id, {"kind": "verify", "checks": _checks()}, expected_version=1, op_id="chain_v"
    )
    assert verified.status_code == 200, verified.text
    event_id = verified.json()["value"]["event"]["event_id"]

    # 6. undo
    undone = _review(
        api,
        reaction_id,
        claim_id,
        {"kind": "undo", "target_event_id": event_id},
        expected_version=2,
        op_id="chain_u",
    )
    assert undone.status_code == 200, undone.text
    assert undone.json()["value"]["seq"] == 3

    # 7. export: verify once more so the verified-only archive has content, then download.
    assert _review(
        api, reaction_id, claim_id, {"kind": "verify", "checks": _checks()}, expected_version=3, op_id="chain_v2"
    ).status_code == 200
    export = api.get(f"/api/v2/projects/{PROJECT}/exports/experiments?verified_only=true")
    assert export.status_code == 200, export.text
    archive = zipfile.ZipFile(BytesIO(export.content))
    jsonl_name = next(name for name in archive.namelist() if name.endswith(".experiments.jsonl"))
    rows = [json.loads(line) for line in archive.read(jsonl_name).decode("utf-8").splitlines()]
    assert [row["experimentId"] for row in rows] == ["exp_10"]
    assert rows[0]["status"] == "human_confirmed"
    manifest = json.loads(archive.read("manifest.json"))
    assert manifest["format"] == "experiments"
    assert manifest["verified_only"] is True


# --------------------------------------------------------------------------- #
# WebSocket cursor
# --------------------------------------------------------------------------- #


def test_live_replays_events_after_the_cursor(api, imported):
    reaction_id = _reactions(api)[0]["reaction_id"]
    claim_id = _claim(api)
    _review(api, reaction_id, claim_id, {"kind": "flag", "tag": "other", "note": "one"}, expected_version=1, op_id="op_1")
    _review(api, reaction_id, claim_id, {"kind": "flag", "tag": "other", "note": "two"}, expected_version=2, op_id="op_2")

    with api.websocket_connect(f"/api/v2/projects/{PROJECT}/papers/{PAPER}/live?after_seq=1") as socket:
        first = socket.receive_json()
        second = socket.receive_json()
    assert first["seq"] == 2 and first["kind"] == "review_committed"
    assert second["seq"] == 3 and second["kind"] == "review_committed"
    assert first["reaction_ids"] == [reaction_id]


def test_live_asks_for_resync_when_the_cursor_is_ahead(api, imported):
    with api.websocket_connect(f"/api/v2/projects/{PROJECT}/papers/{PAPER}/live?after_seq=99") as socket:
        event = socket.receive_json()
    assert event["kind"] == "resync"
    assert event["seq"] == 1


def test_live_rejects_an_unknown_paper(api, imported):
    with api.websocket_connect(f"/api/v2/projects/{PROJECT}/papers/nope/live?after_seq=0") as socket:
        event = socket.receive_json()
    assert event["ok"] is False
    assert event["error"]["code"] == "not_found"


async def test_hub_pushes_only_committed_changes(workspace, p05_package_path):
    from chemex_local.workspace import append_transaction, import_v1_package

    result = import_v1_package(workspace, p05_package_path, PROJECT)
    ref = {"project_id": result["project_id"], "paper_id": result["paper_id"]}
    hub = LiveHub(workspace)
    queue, unsubscribe = hub.subscribe(ref)
    try:
        assert hub.connection_count(ref) == 1
        await asyncio.to_thread(
            append_transaction,
            workspace,
            ref,
            {
                "kind": "ingest",
                "payload": {"import_id": "imp_extra", "package_sha256": "e" * 64, "paper": None, "candidates": []},
            },
        )
        event = await asyncio.wait_for(queue.get(), timeout=2)
    finally:
        unsubscribe()
    assert event["seq"] == 2
    assert event["kind"] == "ingested"
    assert hub.connection_count(ref) == 0
