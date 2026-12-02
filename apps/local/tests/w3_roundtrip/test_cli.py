"""CLI gate: the release wrapper must run the real chain from a shell.

The CLI is executed as a subprocess (exactly how an operator runs it), on a
workspace prepared in-process, so argument parsing, the JSON contract and the
exit codes are covered for real.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from fixtures import PAPER_ID, PROJECT_ID, review_verify

CLI = Path(__file__).resolve().parents[4] / "scripts" / "chemex-release" / "publish.py"
REVIEWER = {"actor_id": "actor_cli_reviewer", "display_name": "CLI Reviewer"}


def _run(*args: str) -> tuple[int, dict]:
    completed = subprocess.run(
        [sys.executable, str(CLI), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    text = completed.stdout.strip()
    assert text, f"CLI produced no JSON (exit {completed.returncode}): {completed.stderr[-2000:]}"
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:  # pragma: no cover - diagnostics only
        raise AssertionError(f"CLI output is not JSON: {text[:2000]} / stderr {completed.stderr[-1000:]}")
    return completed.returncode, payload


def test_cli_publish_dry_run_reports_manifest(media_workspace):
    code, payload = _run(
        "publish",
        "--workspace",
        str(media_workspace.root),
        "--project",
        PROJECT_ID,
        "--dry-run",
    )
    assert code == 0, payload
    assert payload["ok"] is True and payload["mode"] == "dry-run"
    assert payload["committed"] is False
    assert payload["asset_count"] >= 2
    assert payload["manifest"]["papers"][0]["paper"]["paper_id"] == PAPER_ID
    assert not (media_workspace.root / "publications").exists()


def test_cli_publish_stub_reports_publication_id_and_assets(media_workspace):
    code, payload = _run(
        "publish", "--workspace", str(media_workspace.root), "--project", PROJECT_ID, "--stub"
    )
    assert code == 0, payload
    assert payload["mode"] == "stub"
    assert payload["committed"] is True
    assert payload["publication_id"].startswith("pub_")
    assert payload["asset_count"] >= 2
    assert payload["paper_count"] == 1
    assert (media_workspace.root / "publications" / payload["publication_id"]).is_dir()


def test_cli_apply_patch_and_export_from_the_patch_file(media_workspace, cloud, tmp_path):
    from chemex_local.publication import apply_patch, publish

    published = publish(media_workspace, PROJECT_ID, client=cloud)
    publication_id = published["publication_id"]
    state = media_workspace.paper_state({"project_id": PROJECT_ID, "paper_id": PAPER_ID})
    reaction_id = sorted(state.reactions)[0]
    review_verify(cloud, publication_id, PAPER_ID, actor=REVIEWER, reaction_id=reaction_id)
    patch = cloud.export_patch(publication_id, PAPER_ID)
    patch_path = tmp_path / "patch.json"
    patch_path.write_text(json.dumps(patch, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    code, preview = _run(
        "apply-patch", "--workspace", str(media_workspace.root), "--patch", str(patch_path), "--dry-run"
    )
    assert code == 0, preview
    assert preview["mode"] == "preview"
    assert preview["conflicts"] == []
    assert len(preview["would_commit"]) == 1

    code, applied = _run("apply-patch", "--workspace", str(media_workspace.root), "--patch", str(patch_path))
    assert code == 0, applied
    assert applied["committed_count"] == 1

    code, replayed = _run(
        "apply-patch", "--workspace", str(media_workspace.root), "--patch", str(patch_path)
    )
    assert code == 0, replayed
    assert replayed["committed_count"] == 0
    assert replayed["duplicate_count"] == 1

    code, exported = _run(
        "export",
        "--workspace",
        str(media_workspace.root),
        "--project",
        PROJECT_ID,
        "--paper",
        PAPER_ID,
        "--publication-id",
        publication_id,
        "--run-id",
        "SYN-run-01",
    )
    assert code == 0, exported
    assert exported["file_count"] >= 4
    assert exported["records"]["rph"]["rows"] == 1
    assert Path(exported["manifest_path"]).is_file()


def test_cli_conflict_exits_non_zero_with_the_conflict_list(tmp_path, p05_workspace, cloud):
    from chemex_local.publication import apply_patch, publish

    published = publish(p05_workspace, "proj_public_demo", client=cloud)
    reaction_id = sorted(p05_workspace.paper_state({"project_id": "proj_public_demo", "paper_id": "p05"}).reactions)[0]
    review_verify(cloud, published["publication_id"], "p05", actor=REVIEWER, reaction_id=reaction_id)
    patch = cloud.export_patch(published["publication_id"], "p05")
    apply_patch(p05_workspace, patch, project_id="proj_public_demo", paper_id="p05")
    patch["events"][0]["actor"]["display_name"] = "Tampered"
    patch_path = tmp_path / "tampered.json"
    patch_path.write_text(json.dumps(patch, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    code, payload = _run(
        "apply-patch", "--workspace", str(p05_workspace.root), "--patch", str(patch_path)
    )
    assert code == 1
    assert payload["ok"] is False
    assert payload["error"]["code"] == "patch_conflict"
    assert payload["error"]["conflict_event_ids"] == [patch["events"][0]["event_id"]]
