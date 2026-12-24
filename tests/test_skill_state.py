"""P6-C CLI, storage guards and workflow synchronization."""
import json
from pathlib import Path
import pytest
from chemex import cli, skill_state
from chemex.scripts import sync_skills


def test_sync_skills_idempotent_and_check(tmp_path):
    repo_skills = Path(skill_state.__file__).resolve().parent / "skills"
    ws = tmp_path / "ws"
    other = ws / ".agents" / "skills" / "other-skill" / "SKILL.md"
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_text("---\nname: other-skill\n---\nkeep me\n", encoding="utf-8")

    r1 = sync_skills.sync_skills(workspace=ws, source=repo_skills)
    assert r1["ok"] is True and r1["summary"]["skills_changed"] == 3
    assert "chemex-extract-paper/SKILL.md" in r1["changed"]
    target = ws / ".agents" / "skills" / "chemex-extract-paper" / "SKILL.md"
    src = repo_skills / "chemex-extract-paper" / "SKILL.md"
    assert target.read_bytes() == src.read_bytes()
    assert other.read_text(encoding="utf-8").endswith("keep me\n")
    assert "other-skill" in r1["other_skills_untouched"]

    r2 = sync_skills.sync_skills(workspace=ws, source=repo_skills)
    assert r2["ok"] is True and r2["changed"] == [] and r2["summary"]["files_unchanged"] == 4
    assert target.read_bytes() == src.read_bytes()

    chk = sync_skills.sync_skills(workspace=ws, source=repo_skills, check=True)
    assert chk["ok"] is True and chk["drift"] == [] and chk["changed"] == []

    # drift detection does not rewrite
    target.write_text(target.read_text(encoding="utf-8") + "\nDRIFT\n", encoding="utf-8")
    drifted = sync_skills.sync_skills(workspace=ws, source=repo_skills, check=True)
    assert drifted["ok"] is False and drifted["drift"] == ["chemex-extract-paper/SKILL.md"]
    assert target.read_text(encoding="utf-8").endswith("DRIFT\n")
    # main() exits 1 on drift and prints one JSON object
    rc = sync_skills.main(["--workspace", str(ws), "--source", str(repo_skills), "--check"])
    assert rc == 1

    fixed = sync_skills.sync_skills(workspace=ws, source=repo_skills)
    assert fixed["ok"] is True and fixed["changed"] == ["chemex-extract-paper/SKILL.md"]
    assert target.read_bytes() == src.read_bytes()
    assert other.read_text(encoding="utf-8").endswith("keep me\n")

    # invalid skill names are rejected
    bad_src = tmp_path / "bad_skills"
    (bad_src / "Bad_Name").mkdir(parents=True)
    (bad_src / "Bad_Name" / "SKILL.md").write_text("---\nname: Bad_Name\n---\n", encoding="utf-8")
    with pytest.raises(sync_skills.SyncError) as ei:
        sync_skills.sync_skills(workspace=ws, source=bad_src)
    assert ei.value.code == "INVALID_SKILL_NAME"


# ---------------------------------------------------------------------------
# 6. CLI dispatch: main([...]) in-process and python -m subprocess; guards
# ---------------------------------------------------------------------------
def test_cli_main_dispatch_and_guards(tmp_path, monkeypatch, capsys):
    ws, paper = (tmp_path / "ws", "W1234567890")
    state_root = ws / "data" / "reactions" / "p6c_state" / "skills"
    monkeypatch.setenv("CHEMEX_SKILL_WORKSPACE", str(ws))
    monkeypatch.setenv("CHEMEX_SKILL_STATE_ROOT", str(state_root))

    rc = cli.main(["skill-init", "--paper", paper])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["ok"] and out["command"] == "skill-init"
    assert out["units"]["units_total"] == 0 and out["m4_frozen"]
    assert (state_root / paper / "state.sqlite3").is_file()

    rc = cli.main(["skill-next", "--paper", paper])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["ok"] and out["command"] == "skill-next"
    assert out["phase"] == "work" and out["tasks"][0]["kind"] == "agent1_graph_survey"

    rc = cli.main(["skill-audit-view", "--paper", paper])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["ok"] and out["command"] == "skill-audit-view"
    assert "counts" in out and "per_paper_counts" in out

    # production state root refused, no directory created
    rc = cli.main(["skill-init", "--paper", paper, "--state-root", str(ws / "data" / "reactions" / "skillstate")])
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and out["ok"] is False and out["error_code"] == "PRODUCTION_DIR_FORBIDDEN"
    assert not (ws / "data" / "reactions" / "skillstate").exists()

    # invalid paper id / uninitialized paper / missing payload -> JSON errors, non-zero
    rc = cli.main(["skill-next", "--paper", "../escape"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and out["error_code"] == "INVALID_PAPER_ID"
    rc = cli.main(["skill-audit-view", "--paper", "W9999999999"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and out["error_code"] == "PAPER_NOT_INITIALIZED"
    rc = cli.main(["skill-commit", "--paper", paper, "--payload", str(tmp_path / "missing.json")])
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and out["error_code"] == "PAYLOAD_NOT_FOUND"
