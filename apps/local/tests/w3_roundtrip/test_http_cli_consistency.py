"""HTTP and release-CLI patch replay must share validation and atomicity."""

from __future__ import annotations

import copy
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chemex_local.app import create_app
from chemex_local.publication import publish
from fixtures import review_verify

REF = {"project_id": "proj_public_demo", "paper_id": "p05"}
REVIEWER_A = {"actor_id": "actor_http_a", "display_name": "HTTP Reviewer A"}
REVIEWER_B = {"actor_id": "actor_http_b", "display_name": "HTTP Reviewer B"}
CLI = Path(__file__).resolve().parents[4] / "scripts" / "chemex-release" / "publish.py"


def _cli(workspace, patch_path: Path, *, dry_run: bool = False) -> tuple[int, dict]:
    args = [sys.executable, str(CLI), "apply-patch", "--workspace", str(workspace.root), "--patch", str(patch_path)]
    if dry_run:
        args.append("--dry-run")
    completed = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return completed.returncode, json.loads(completed.stdout)


def _two_event_patch(workspace, cloud) -> dict:
    published = publish(workspace, REF["project_id"], client=cloud)
    reaction_ids = sorted(workspace.paper_state(REF).reactions)
    review_verify(cloud, published["publication_id"], REF["paper_id"], actor=REVIEWER_A, reaction_id=reaction_ids[0])
    review_verify(cloud, published["publication_id"], REF["paper_id"], actor=REVIEWER_B, reaction_id=reaction_ids[1])
    return cloud.export_patch(published["publication_id"], REF["paper_id"])


def _journal(workspace) -> bytes:
    return workspace.journal_path(REF["project_id"], REF["paper_id"]).read_bytes()


@pytest.mark.parametrize("mutation", ["baseline", "before", "duplicate", "conflicting_batch"])
def test_http_and_cli_reject_the_same_patch_without_journal_changes(p05_workspace, cloud, tmp_path, mutation):
    patch = _two_event_patch(p05_workspace, cloud)
    if mutation == "baseline":
        patch["paper_snapshot_sha256"] = "0" * 64
        expected_code = "baseline_mismatch"
        expected_status = 409
    elif mutation == "before":
        patch["events"][0]["before"]["entry_label"] = "not the committed entry"
        expected_code = "patch_conflict"
        expected_status = 409
    elif mutation == "duplicate":
        patch["events"].append(copy.deepcopy(patch["events"][0]))
        expected_code = "invalid_payload"
        expected_status = 400
    else:
        # Event zero is applicable; event one is stale. No prefix may commit.
        second = patch["events"][1]
        second["base_version"] += 3
        second["next_version"] = second["base_version"] + 1
        second["after"]["version"] = second["next_version"]
        expected_code = "patch_conflict"
        expected_status = 409

    before = _journal(p05_workspace)
    client = TestClient(create_app(p05_workspace.root))
    response = client.post(
        f"/api/v2/projects/{REF['project_id']}/papers/{REF['paper_id']}/patch/import", json=patch
    )
    assert response.status_code == expected_status, response.text
    http_error = response.json()["error"]
    assert http_error["code"] == expected_code
    assert _journal(p05_workspace) == before

    patch_path = tmp_path / f"{mutation}.json"
    patch_path.write_text(json.dumps(patch), encoding="utf-8")
    exit_code, cli_payload = _cli(p05_workspace, patch_path)
    assert exit_code == 1
    assert cli_payload["ok"] is False
    assert cli_payload["error"]["code"] == http_error["code"]
    assert cli_payload["error"]["conflict_event_ids"] == http_error["conflict_event_ids"]
    assert _journal(p05_workspace) == before
    if mutation == "conflicting_batch":
        assert http_error["details"]["local_versions"] == cli_payload["error"]["details"]["local_versions"]
        assert all(reaction["version"] == 1 for reaction in p05_workspace.paper_state(REF).reactions.values())


def test_http_preview_and_cli_preview_match_then_multi_event_patch_commits_once(p05_workspace, cloud, tmp_path):
    published = publish(p05_workspace, REF["project_id"], client=cloud)
    reaction_id = sorted(p05_workspace.paper_state(REF).reactions)[0]
    review_verify(cloud, published["publication_id"], REF["paper_id"], actor=REVIEWER_A, reaction_id=reaction_id)
    claim = cloud.acquire_claim(published["publication_id"], REF["paper_id"], REVIEWER_B)
    current = cloud.reaction(published["publication_id"], REF["paper_id"], reaction_id)
    cloud.submit_review(
        published["publication_id"],
        REF["paper_id"],
        actor=REVIEWER_B,
        command={"reaction_id": reaction_id, "operation": {"kind": "flag", "tag": "outcome", "note": "recheck"}},
        expected_version=current["version"],
        client_op_id="op_http_second",
    )
    cloud.release_claim(published["publication_id"], REF["paper_id"], claim.claim_id)
    patch = cloud.export_patch(published["publication_id"], REF["paper_id"])
    assert [event["base_version"] for event in patch["events"]] == [1, 2]

    path = tmp_path / "chain.json"
    path.write_text(json.dumps(patch), encoding="utf-8")
    before = _journal(p05_workspace)
    client = TestClient(create_app(p05_workspace.root))
    route = f"/api/v2/projects/{REF['project_id']}/papers/{REF['paper_id']}/patch/import"
    http_preview = client.post(route + "?dry_run=true", json=patch)
    assert http_preview.status_code == 200, http_preview.text
    exit_code, cli_preview = _cli(p05_workspace, path, dry_run=True)
    assert exit_code == 0
    assert http_preview.json()["value"]["would_commit"] == cli_preview["would_commit"]
    assert http_preview.json()["value"]["conflicts"] == cli_preview["conflicts"] == []
    assert _journal(p05_workspace) == before

    applied = client.post(route, json=patch)
    assert applied.status_code == 200, applied.text
    assert applied.json()["value"]["committed_count"] == 2
    lines = _journal(p05_workspace).splitlines()
    assert len(lines) == len(before.splitlines()) + 1
    assert json.loads(lines[-1])["body"]["kind"] == "apply_patch"

    after = _journal(p05_workspace)
    exit_code, replay = _cli(p05_workspace, path)
    assert exit_code == 0
    assert replay["committed_count"] == 0
    assert replay["duplicate_count"] == 2
    assert _journal(p05_workspace) == after


def test_chemex_local_cli_preserves_structured_patch_conflicts(p05_workspace, cloud, tmp_path, capsys):
    from chemex_local.__main__ import main

    patch = _two_event_patch(p05_workspace, cloud)
    patch["events"][0]["before"]["entry_label"] = "stale before image"
    path = tmp_path / "local-cli-conflict.json"
    path.write_text(json.dumps(patch), encoding="utf-8")
    before = _journal(p05_workspace)
    exit_code = main(["apply-patch", "--workspace", str(p05_workspace.root), "--patch", str(path)])
    assert exit_code == 1
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "patch_conflict"
    assert payload["error"]["conflict_event_ids"] == [patch["events"][0]["event_id"]]
    assert payload["error"]["details"]["conflicts"][0]["code"] == "before_mismatch"
    assert _journal(p05_workspace) == before


def test_http_publication_client_uses_cloudflare_access_jwt_header(monkeypatch):
    spec = importlib.util.spec_from_file_location("chemex_release_publish", CLI)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    captured = []

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self):
            return b'{"ok":true}'

    def fake_urlopen(request, timeout):
        captured.append((request, timeout))
        return FakeResponse()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    client = module.HttpPublicationClient("https://worker.example", token="access-jwt", timeout=17)
    media_id = "page__/source main/3"
    assert client.put_asset("pub_1", media_id, "a" * 64, b"bytes") == {"ok": True}
    request, timeout = captured[0]
    headers = {name.lower(): value for name, value in request.header_items()}
    assert headers["cf-access-jwt-assertion"] == "access-jwt"
    assert "authorization" not in headers
    from urllib.parse import parse_qs, urlsplit

    assert parse_qs(urlsplit(request.full_url).query) == {"media_id": [media_id]}
    assert timeout == 17
