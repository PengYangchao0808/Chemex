"""Tests for the ChemEx P5 DSH-native skill state machine (task-8).

All tests use tmp_path workspaces/fixtures; nothing here touches production
02_reactions data or the real _scratch skill state.  A tiny synthetic P4 seed
and a tiny synthetic fresh PDF/inspect fixture cover the round trips.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pymupdf
import pytest
from PIL import Image

from chemex import cli, skill_state
from chemex.scripts import sync_skills

PRODUCT_3AE = "CCCCC[C@H]1C(C(=O)N2CCOC2=O)=C(c2ccccc2)ON1Cc1ccccc1"
REACTANTS_3AE = ["CCCCCC=[N+]([O-])Cc1ccccc1", "O=C(C#Cc1ccccc1)N1CCOC1=O"]
PRODUCT_3OI = "CC1=C(C(=O)N2CCOC2=O)[C@@H](CC(C)(C)C)N(Cc2ccccc2)O1"
REACTANTS_3OI = ["CC(C)(C)CC=[N+]([O-])Cc1ccccc1", "CC#CC(=O)N1CCOC1=O"]

IUPAC_3AE = "(S)-3-(2-benzyl-3-pentyl-5-phenyl-2,3-dihydroisoxazole-4-carbonyl)oxazolidin-2-one"
HRMS_QUOTE_3AE = "HRMS (ESI) m/z: [M + H] + calcd for C25H29O4N2 421.2122; found: 421.2118."
TARGET_3AE = {"observed_mz": 421.2118, "adduct": "[M+H]+", "observed_formula": "C25H29O4N2", "ppm_tol": 5.0}
TARGET_3OI_BAD = {"observed_mz": 359.1964, "adduct": "[M+H]+", "observed_formula": "C22H27O4N2", "ppm_tol": 5.0}

FRESH_PAPER = "W9000000001"
SEEDED_PAPER = "W9000000002"


def test_sync_skills_idempotent_and_check(tmp_path):
    repo_skills = Path(skill_state.__file__).resolve().parent / "skills"
    ws = tmp_path / "ws"
    other = ws / ".agents" / "skills" / "other-skill" / "SKILL.md"
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_text("---\nname: other-skill\n---\nkeep me\n", encoding="utf-8")

    r1 = sync_skills.sync_skills(workspace=ws, source=repo_skills)
    assert r1["ok"] is True and r1["summary"]["skills_changed"] == 1
    assert "chemex-extract-paper/SKILL.md" in r1["changed"]
    target = ws / ".agents" / "skills" / "chemex-extract-paper" / "SKILL.md"
    src = repo_skills / "chemex-extract-paper" / "SKILL.md"
    assert target.read_bytes() == src.read_bytes()
    assert other.read_text(encoding="utf-8").endswith("keep me\n")
    assert "other-skill" in r1["other_skills_untouched"]

    r2 = sync_skills.sync_skills(workspace=ws, source=repo_skills)
    assert r2["ok"] is True and r2["changed"] == [] and r2["summary"]["files_unchanged"] == 1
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
    state_root = ws / "02_reactions" / "p6c_state" / "skills"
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
    rc = cli.main(["skill-init", "--paper", paper, "--state-root", str(ws / "02_reactions" / "skillstate")])
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and out["ok"] is False and out["error_code"] == "PRODUCTION_DIR_FORBIDDEN"
    assert not (ws / "02_reactions" / "skillstate").exists()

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
