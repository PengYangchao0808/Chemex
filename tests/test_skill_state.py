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


def _write_json(path: Path, obj) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _write_pdf(path: Path, lines: list[str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    y = 72
    for line in lines:
        page.insert_text((60, y), line, fontsize=9)
        y += 16
    doc.save(str(path))
    doc.close()
    return path


def _png(path: Path, size=(120, 60), color=(240, 240, 240)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return path


def _state_dir(ws: Path, paper: str) -> Path:
    return ws / "_scratch" / "chemex_v2_p5" / "skills" / paper


def _commit(ws: Path, paper: str, payload: dict, name: str | None = None) -> dict:
    name = name or f"{payload.get('task_id', 'payload')}.json"
    p = ws / "_tmp_payloads" / name
    _write_json(p, payload)
    return skill_state.skill_commit(paper, p, workspace=ws)


def _commit_error(ws: Path, paper: str, payload: dict, name: str | None = None) -> skill_state.SkillError:
    with pytest.raises(skill_state.SkillError) as ei:
        _commit(ws, paper, payload, name)
    return ei.value


def _connect(ws: Path, paper: str) -> sqlite3.Connection:
    conn = sqlite3.connect(str(_state_dir(ws, paper) / "state.sqlite3"))
    conn.row_factory = sqlite3.Row
    return conn


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
def _make_fresh_workspace(tmp_path: Path):
    ws = tmp_path / "ws"
    archive = ws / "30_literature" / "pipeline" / "archive" / f"2024_Test_{FRESH_PAPER}"
    _write_pdf(archive / "paper.pdf", [
        "Table 1. Substrate scope of the isoxazoline synthesis",
        f"{IUPAC_3AE} (3ae)",
        "entry 1: 3ae, 93% yield",
    ])
    _write_pdf(archive / "si" / "si.pdf", [HRMS_QUOTE_3AE])
    inspect = {
        "tables": [{"table_id": "table-001", "page": 1, "bbox": [50.0, 50.0, 520.0, 220.0],
                    "caption": "Table 1. Substrate scope of the isoxazoline synthesis", "num_rows": 1, "has_cells": True}],
        "schemes": [],
        "si_summary": {"provided": True, "doc_id": f"{FRESH_PAPER}-si", "page_count": 1, "text_block_count": 1, "image_only": False},
    }
    return ws, inspect


def _text_prior_payload(paper: str, task_id: str) -> dict:
    return {
        "kind": "agent3_text_prior", "paper_id": paper, "task_id": task_id,
        "abbreviations": {},
        "iupac": [{"label": "3ae", "name": IUPAC_3AE, "doc_id": f"{paper}-main", "page": 1,
                   "quote": f"{IUPAC_3AE} (3ae)"}],
        "hrms": [{"label": "3ae", "observed_mz": 421.2118, "adduct": "[M+H]+", "observed_formula": "C25H29O4N2",
                  "ppm_tol": 5.0, "doc_id": f"{paper}-si", "page": 1, "quote": HRMS_QUOTE_3AE}],
    }


def _table_read_payload(paper: str, task_id: str) -> dict:
    return {
        "kind": "agent2_table_read", "paper_id": paper, "task_id": task_id,
        "table_id": "table-001", "doc_id": f"{paper}-main", "page": 1,
        "rows": [{
            "entry": "1", "labels": ["3ae"], "product_label": "3ae",
            "yield_raw": "93%", "yield_percent": 93,
            "conditions": {"solvent": "CH2Cl2", "temperature": "rt"},
            "row_text": "entry 1: 3ae, 93% yield",
            "bbox_pdf_points": [60.0, 80.0, 500.0, 180.0],
            "evidence_refs": [{"doc_id": f"{paper}-main", "page": 1,
                               "quote": "entry 1: 3ae, 93% yield", "bbox": [60.0, 80.0, 500.0, 180.0]}],
        }],
        "evidence_refs": [{"doc_id": f"{paper}-main", "page": 1, "quote": "Table 1. Substrate scope of the isoxazoline synthesis"}],
    }


def _structure_payload(paper: str, task_id: str, label: str, round_id: int, compare_image: Path, **over) -> dict:
    d = {
        "kind": "agent2_structure_result", "paper_id": paper, "task_id": task_id, "label": label, "round_id": round_id,
        "product_smiles": PRODUCT_3AE, "reactant_smiles": list(REACTANTS_3AE),
        "route_used": "opsin", "compare_image": str(compare_image),
        "evidence_refs": [{"doc_id": f"{paper}-main", "page": 1, "quote": f"{IUPAC_3AE} (3ae)"}],
    }
    d.update(over)
    return d


def _make_seeded_workspace(tmp_path: Path):
    ws = tmp_path / "ws"
    paper = SEEDED_PAPER
    p4 = ws / "_scratch" / "chemex_v2_p4_vlm" / "out" / paper
    archive = ws / "30_literature" / "pipeline" / "archive" / f"2024_Test_{paper}"
    pdf = _write_pdf(archive / "paper.pdf", [
        "Table 1. Substrate scope of the isoxazoline synthesis",
        "entry 1: A1, 93% yield",
        "entry 2: B1, 96% yield",
    ])
    crop_a = _png(p4 / "agent2_crops" / "A1.png", size=(80, 40))
    crop_b = _png(p4 / "agent2_crops" / "B1.png", size=(80, 40))
    cmp_a = _png(p4 / "compare" / f"{paper}_A1_a1_ketcher.png", size=(160, 60))
    cmp_b = _png(p4 / "compare" / f"{paper}_B1_a1_ketcher.png", size=(160, 60))
    p3_units = ws / "_scratch" / "chemex_v2_p3_slim" / "e2e" / paper / "units"
    _write_json(p3_units / f"{paper}-A1.json", {"product_smiles": PRODUCT_3AE, "reactant_smiles": REACTANTS_3AE})
    _write_json(p3_units / f"{paper}-B1.json", {"product_smiles": PRODUCT_3OI, "reactant_smiles": REACTANTS_3OI})
    units = [
        {
            "labels": ["A1"], "family_uid": "fam-seed", "status": "converged", "repair_count": 0, "round_id": 1,
            "context": {"product_label": "A1", "page": 1, "doc_id": f"{paper}-main",
                        "structure_source": "opsin+verify-chem+hrms+ketcher-review"},
            "slots": {
                "product_structure": {"state": "verified", "value": [PRODUCT_3AE]},
                "hrms": {"state": "verified", "value": {"status": "MATCH", "observed_formula": "C25H29O4N2",
                                                       "calc_formula": "C25H29N2O4", "delta_ppm": -0.911}},
                "yield": {"value": {"value": 93, "raw": "93%"}},
            },
            "hypotheses": [{"smiles": PRODUCT_3AE, "role": "product", "origin": "p4_agent2_opsin",
                            "detail": {"compare_image": str(cmp_a), "visual_review": "MATCH",
                                       "structure_source": "opsin+verify-chem+hrms+ketcher-review"}}],
            "hrms_target": {**TARGET_3AE, "doc_id": f"{paper}-main", "page": 1, "quote": "entry 1: A1, 93% yield"},
            "evidence": [{"doc_id": f"{paper}-main", "page": 1, "quote": "entry 1: A1, 93% yield", "field_path": "table_conditions"}],
            "review_packet": None,
        },
        {
            "labels": ["B1"], "family_uid": "fam-seed", "status": "needs_review", "stop_reason": "HRMS_MISMATCH",
            "repair_count": 0, "round_id": 1,
            "context": {"product_label": "B1", "page": 1, "doc_id": f"{paper}-main", "structure_source": "p2_cached"},
            "slots": {
                "product_structure": {"state": "verified", "value": [PRODUCT_3OI]},
                "hrms": {"state": "conflict", "value": {"status": "MISMATCH", "observed_formula": "C22H27O4N2",
                                                       "calc_formula": "C20H27N2O4", "delta_ppm": -0.372}},
                "yield": {"value": {"value": 96, "raw": "96%"}},
            },
            "hypotheses": [{"smiles": PRODUCT_3OI, "role": "product", "origin": "p4_agent2_opsin",
                            "detail": {"compare_image": str(cmp_b), "visual_review": "MATCH"}}],
            "hrms_target": {**TARGET_3OI_BAD, "doc_id": f"{paper}-main", "page": 1, "quote": "entry 2: B1, 96% yield"},
            "evidence": [{"doc_id": f"{paper}-main", "page": 1, "quote": "entry 2: B1, 96% yield", "field_path": "table_conditions"}],
            "review_packet": {"schema": "chemex.agent.review-packet.v4", "reason": "HRMS_MISMATCH",
                              "candidate_smiles": PRODUCT_3OI, "hrms_status": "MISMATCH",
                              "hrms_result": {"status": "MISMATCH", "delta_ppm": -1.9},
                              "questions": ["formula conflict"]},
        },
    ]
    ledger = {
        "paper_id": paper, "schema": "chemex.agent.paper-ledger.v1",
        "documents": [{"doc_id": f"{paper}-main", "doc_type": "main", "page_count": 1, "source_pdf": str(pdf)}],
        "families": [{"family_uid": "fam-seed", "kind": "scope_table", "anchor": f"{paper}-main:table-001",
                      "page": 1, "caption": "Table 1. Substrate scope", "expected_units": 2}],
        "units": units,
        "metadata": {
            "agent3_prior": {"abbreviations": {}, "iupac": [], "hrms": [
                {"label": "A1", **TARGET_3AE, "doc_id": f"{paper}-main", "page": 1, "quote": "entry 1: A1, 93% yield"},
                {"label": "B1", **TARGET_3OI_BAD, "doc_id": f"{paper}-main", "page": 1, "quote": "entry 2: B1, 96% yield"},
            ]},
            "agent1_audit": {"findings": [{"label": "A1", "kind": "ok"}, {"label": "B1", "kind": "conflict"}],
                             "dispatch": [{"label": "B1", "action": "flag"}]},
            "structure_loop": {"max_macro_rounds": 3, "max_repair_steps": 2,
                               "units": [{"label": "A1", "review_verdict": "MATCH", "attempt": 1, "route_used": "opsin"}]},
        },
    }
    _write_json(p4 / "ledger_final.json", ledger)
    return ws, paper


# ---------------------------------------------------------------------------
# 1. Fresh paper: init -> next -> commit text prior/table -> structure -> visual -> audit
# ---------------------------------------------------------------------------
def test_fresh_paper_round_trip(tmp_path):
    ws, inspect = _make_fresh_workspace(tmp_path)
    paper = FRESH_PAPER
    init = skill_state.skill_init(paper, workspace=ws, inspect_result=inspect)
    assert init["ok"] and init["created"] and init["phase"] == "work"
    assert init["seed"]["source"] == "fresh"
    assert init["units"]["units_total"] == 0
    assert init["tasks"]["open_kinds"] == {"agent2_table_read": 1, "agent3_text_prior": 1}
    sdir = _state_dir(ws, paper)
    for rel in ("state.sqlite3", "state.json", "next_batch.json", "texts", "text_index.json", "si_index.json",
                "table_crops/table-001.png", "agent1_pages"):
        assert (sdir / rel).exists(), rel
    assert len(init["agent1_page_images"]) == 1 and init["agent1_page_images"][0].endswith(f"{paper}-main__p01.png")
    assert any(d["doc_id"] == f"{paper}-si" for d in init["documents"])
    si = json.loads((sdir / "si_index.json").read_text(encoding="utf-8"))
    assert any(abs(n["value"] - 421.2118) < 1e-6 for n in si["numbers"])
    # idempotent init does not mutate
    again = skill_state.skill_init(paper, workspace=ws)
    assert again["idempotent_hit"] is True and again["created"] is False
    assert again["units"]["units_total"] == 0

    nxt = skill_state.skill_next(paper, workspace=ws)
    assert nxt["phase"] == "work" and nxt["task_count"] == 2
    kinds = {t["kind"]: t for t in nxt["tasks"]}
    assert set(kinds) == {"agent3_text_prior", "agent2_table_read"}
    tp_task, tr_task = kinds["agent3_text_prior"], kinds["agent2_table_read"]
    assert tp_task["subagent"] == "chemex-text-reader" and tp_task["text_paths"]
    assert tr_task["subagent"] == "chemex-table-reader" and any(p.endswith("table-001.png") for p in tr_task["image_paths"])
    assert tp_task["payload_path"].endswith(f"{tp_task['task_id']}.json")
    assert "Do NOT call any HTTP VLM endpoint" in tp_task["dispatch"]
    # deterministic: second call identical
    nxt_again = skill_state.skill_next(paper, workspace=ws)
    assert nxt_again == nxt

    # text prior first (labels not yet read -> pending warnings, targets stored at paper level)
    c_tp = _commit(ws, paper, _text_prior_payload(paper, tp_task["task_id"]))
    assert c_tp["accepted"] and c_tp["result"]["hrms"] == 1 and c_tp["result"]["iupac"] == 1
    assert any(w.startswith("HRMS_LABEL_PENDING") for w in c_tp["warnings"])
    # idempotent resubmission
    c_tp2 = _commit(ws, paper, _text_prior_payload(paper, tp_task["task_id"]))
    assert c_tp2["idempotent"] is True

    c_tr = _commit(ws, paper, _table_read_payload(paper, tr_task["task_id"]))
    assert c_tr["accepted"] and c_tr["result"]["rows_read"] == 1 and c_tr["result"]["units_created"] == ["3ae"]
    assert c_tr["result"]["warnings"] == []
    # new unit is pending with HRMS target attached from paper-level text prior
    st = json.loads((sdir / "state.json").read_text(encoding="utf-8"))
    unit = st["units"][0]
    assert unit["label"] == "3ae" and unit["status"] == "pending"
    assert unit["hrms_target"]["observed_mz"] == 421.2118
    assert unit["yield_raw"] == "93%" and unit["conditions"]["solvent"] == "CH2Cl2"
    assert unit["crop_path"] and Path(unit["crop_path"]).is_file()
    assert unit["iupac_names"] == [IUPAC_3AE]

    nxt2 = skill_state.skill_next(paper, workspace=ws)
    assert nxt2["phase"] == "work" and nxt2["task_count"] == 1
    st_task = nxt2["tasks"][0]
    assert st_task["kind"] == "agent2_structure_plan" and st_task["subagent"] == "chemex-structure-reader"
    assert st_task["label"] == "3ae" and st_task["round_id"] == 1
    assert len(st_task["image_paths"]) == 2 and any(p.endswith("3ae.png") for p in st_task["image_paths"])

    compare = _png(sdir / "compare" / "3ae_r1_ketcher.png", size=(200, 80))
    c_st = _commit(ws, paper, _structure_payload(paper, st_task["task_id"], "3ae", 1, compare))
    assert c_st["accepted"] and c_st["result"]["hrms_status"] == "MATCH"
    assert c_st["result"]["canonical_smiles"] == PRODUCT_3AE
    assert c_st["result"]["reactant_smiles"] == REACTANTS_3AE
    assert c_st["next"]["phase"] == "work"
    assert [t["kind"] for t in c_st["next"]["tasks"]] == ["agent2_visual_review"]
    vis_task = c_st["next"]["tasks"][0]
    assert vis_task["compare_image"] == str(compare.resolve())
    assert vis_task["image_paths"] == [str(compare.resolve())]

    c_vis = _commit(ws, paper, {"kind": "agent2_visual_review", "paper_id": paper, "task_id": vis_task["task_id"],
                                "label": "3ae", "round_id": 1, "verdict": "MATCH", "issues": [], "notes": "ok"})
    assert c_vis["accepted"] and c_vis["result"]["status"] == "converged"
    assert c_vis["next"]["phase"] == "ready_for_human" and c_vis["next"]["audit_status"] == "pending"
    assert [t["kind"] for t in c_vis["next"]["tasks"]] == ["audit"]
    audit_task = c_vis["next"]["tasks"][0]

    c_audit = _commit(ws, paper, {"kind": "audit", "paper_id": paper, "task_id": audit_task["task_id"],
                                  "findings": [{"label": "3ae", "kind": "ok", "detail": "all gates passed"}],
                                  "dispatch": [{"label": "3ae", "action": "none", "reason": "converged"}],
                                  "notes": "ready for loopback human review"})
    assert c_audit["accepted"] and c_audit["next"]["audit_status"] == "committed"
    assert c_audit["next"]["tasks"] == [] and c_audit["next"]["phase"] == "ready_for_human"

    av = skill_state.skill_audit_view(paper, workspace=ws)
    assert av["ok"] and av["phase"] == "ready_for_human" and av["counts"]["passed"] == 1
    assert av["counts"]["missing_slots"] == [] and av["counts"]["missing_reactant_smiles"] == []
    assert av["counts"]["hrms_conflicts"] == 0 and av["counts"]["visual_conflicts"] == 0
    assert av["counts"]["review_packets"] == 0 and av["counts"]["pending_tasks"] == 0
    assert av["summary"]["audit_committed"] is True and av["audit"]["committed"] is True
    assert av["audit"]["findings"][0]["detail"] == "all gates passed"
    assert av["per_paper_counts"][paper]["passed"] == 1
    for rel in ("review_packets.json", "audit_summary.json", "audit_summary.md", "audit_history.jsonl"):
        assert (sdir / rel).is_file(), rel
    md = (sdir / "audit_summary.md").read_text(encoding="utf-8")
    assert "ChemEx P5 audit view" in md and "3ae" in md and "ready_for_human" in md
    # SQLite ledger has 4+ commits accepted and tasks recorded
    conn = _connect(ws, paper)
    try:
        assert conn.execute("SELECT COUNT(*) FROM commits WHERE accepted=1").fetchone()[0] >= 4
        assert conn.execute("SELECT COUNT(*) FROM tasks WHERE status='open'").fetchone()[0] == 0
        assert conn.execute("SELECT status FROM tasks WHERE kind='audit'").fetchone()[0] == "committed"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 2. Grounding: ungrounded / wrong-page quotes rejected without state mutation
# ---------------------------------------------------------------------------
def test_text_prior_ungrounded_quote_rejected(tmp_path):
    ws, inspect = _make_fresh_workspace(tmp_path)
    paper = FRESH_PAPER
    skill_state.skill_init(paper, workspace=ws, inspect_result=inspect)
    nxt = skill_state.skill_next(paper, workspace=ws)
    tp_task = next(t for t in nxt["tasks"] if t["kind"] == "agent3_text_prior")
    base = _text_prior_payload(paper, tp_task["task_id"])

    # fabricated number / quote not present anywhere
    bad = json.loads(json.dumps(base))
    bad["hrms"][0]["quote"] = HRMS_QUOTE_3AE.replace("421.2118", "421.9999")
    err = _commit_error(ws, paper, bad, "bad_quote.json")
    assert err.code == "QUOTE_NOT_GROUNDED" and "hrms 3ae" in err.message

    # verbatim quote but claimed on the wrong page -> page mismatch, not silently accepted
    wrong_page = json.loads(json.dumps(base))
    wrong_page["hrms"][0]["page"] = 2
    err = _commit_error(ws, paper, wrong_page, "wrong_page.json")
    assert err.code == "QUOTE_PAGE_MISMATCH" and "si" in err.message

    # abbreviation without a quote object is ungrounded
    plain_abbrev = json.loads(json.dumps(base))
    plain_abbrev["abbreviations"] = {"Bt": "Benzotriazol-1-yl"}
    err = _commit_error(ws, paper, plain_abbrev, "plain_abbrev.json")
    assert err.code == "ABBREVIATION_QUOTE_REQUIRED"

    # invalid HRMS target rejected
    bad_hrms = json.loads(json.dumps(base))
    bad_hrms["hrms"][0]["observed_mz"] = -1
    err = _commit_error(ws, paper, bad_hrms, "bad_hrms.json")
    assert err.code == "INVALID_HRMS_TARGET"

    # state unchanged: text prior not committed, task still open, no units, only rejected commit logs
    st = json.loads((_state_dir(ws, paper) / "state.json").read_text(encoding="utf-8"))
    assert st["meta"]["text_prior"]["committed"] is False
    assert st["units"] == []
    assert [t["task_id"] for t in st["open_tasks"]] == [t["task_id"] for t in nxt["tasks"]]
    conn = _connect(ws, paper)
    try:
        assert conn.execute("SELECT COUNT(*) FROM commits WHERE accepted=0").fetchone()[0] == 4
        assert conn.execute("SELECT COUNT(*) FROM commits WHERE accepted=1").fetchone()[0] == 0
    finally:
        conn.close()

    # the exact same open task accepts the grounded payload afterwards
    ok = _commit(ws, paper, base, "good_quote.json")
    assert ok["accepted"] and ok["result"]["hrms"] == 1


# ---------------------------------------------------------------------------
# 3. Seed / --no-legacy-structure-cache / audit view on P4-shaped fixture
# ---------------------------------------------------------------------------
def test_seed_and_no_legacy_structure_cache_reschedules(tmp_path):
    ws, paper = _make_seeded_workspace(tmp_path)
    init = skill_state.skill_init(paper, workspace=ws)
    assert init["ok"] and init["phase"] == "ready_for_human" and init["audit_status"] == "pending"
    assert init["seed"]["source"] == "p4_ledger_final"
    assert init["seed"]["refresh_policy"] == "seeded_converged"
    assert init["units"]["units_total"] == 2 and init["units"]["passed"] == 1 and init["units"]["needs_review"] == 1
    assert init["units"]["missing_slots"] == ["hrms"]
    assert init["units"]["missing_reactant_smiles"] == []
    assert init["units"]["review_packets"] == 1
    assert init["seed"]["legacy_audit_counts"] == {"findings": 2, "dispatch": 1}
    nxt = skill_state.skill_next(paper, workspace=ws)
    assert nxt["phase"] == "ready_for_human" and nxt["audit_status"] == "pending"
    assert [t["kind"] for t in nxt["tasks"]] == ["audit"]
    av = skill_state.skill_audit_view(paper, workspace=ws)
    assert av["counts"]["passed"] == 1 and av["counts"]["needs_review"] == 1
    assert av["counts"]["hrms_conflicts"] == 1 and av["counts"]["visual_conflicts"] == 0
    assert av["counts"]["review_packets"] == 1 and av["counts"]["missing_slots"] == ["hrms"]
    assert av["counts"]["pending_tasks"] == 1
    assert av["hrms_conflicts"][0]["label"] == "B1" and av["hrms_conflicts"][0]["hrms_status"] == "MISMATCH"
    assert av["review_packets"][0]["label"] == "B1"
    st = json.loads((_state_dir(ws, paper) / "state.json").read_text(encoding="utf-8"))
    a1 = next(u for u in st["units"] if u["label"] == "A1")
    assert a1["status"] == "converged" and a1["visual_state"] == "verified"
    assert a1["reactant_smiles"] == REACTANTS_3AE  # enriched from P3 unit cache
    assert a1["compare_image"].endswith("A1_a1_ketcher.png")
    assert a1["crop_path"].endswith("A1.png")
    assert a1["structure_state"] == "verified" and a1["hrms_state"] == "verified"

    # rebuild with --no-legacy-structure-cache: seeded structures are NOT converged
    fresh = skill_state.skill_init(paper, workspace=ws, no_legacy_structure_cache=True, force=True)
    assert fresh["created"] and fresh["seed"]["refresh_policy"] == "LEGACY_STRUCTURE_CACHE_INVALIDATED"
    assert fresh["no_legacy_structure_cache"] is True
    assert fresh["units"]["passed"] == 0 and fresh["units"]["pending"] == 2 and fresh["units"]["refresh_pending"] == 2
    assert fresh["units"]["review_packets"] == 0
    assert set(fresh["units"]["missing_slots"]) == {"product_structure", "hrms", "reactant_structure"}
    nxt2 = skill_state.skill_next(paper, workspace=ws)
    assert nxt2["phase"] == "work" and nxt2["task_count"] == 2
    assert {t["kind"] for t in nxt2["tasks"]} == {"agent2_structure_plan"}
    assert {t["label"] for t in nxt2["tasks"]} == {"A1", "B1"}
    assert all(t["round_id"] == 1 and len(t["image_paths"]) == 2 for t in nxt2["tasks"])
    st2 = json.loads((_state_dir(ws, paper) / "state.json").read_text(encoding="utf-8"))
    for u in st2["units"]:
        assert u["status"] == "pending" and u["refresh_required"] is True
        assert u["product_smiles"] is None and u["reactant_smiles"] == []
        assert u["structure_state"] == "missing" and u["hrms_state"] == "missing"
        stale = u["provenance"]["stale_structure"]
        assert stale["product_smiles"] in {PRODUCT_3AE, PRODUCT_3OI}
        assert u["provenance"]["structure_refresh_required"] is True
    av2 = skill_state.skill_audit_view(paper, workspace=ws)
    assert av2["counts"]["passed"] == 0 and av2["counts"]["pending_tasks"] == 2
    assert av2["counts"]["refresh_pending"] == 2

    # --force without the flag restores the seeded-converged state
    restored = skill_state.skill_init(paper, workspace=ws, force=True)
    assert restored["units"]["passed"] == 1 and restored["units"]["needs_review"] == 1
    assert restored["seed"]["refresh_policy"] == "seeded_converged"


# ---------------------------------------------------------------------------
# 4. Repair/macro limits, invalid rejection, visual mismatch -> recrop -> retry
# ---------------------------------------------------------------------------
def test_structure_rejections_and_repair_limit(tmp_path):
    ws, paper = _make_seeded_workspace(tmp_path)
    init = skill_state.skill_init(paper, workspace=ws, no_legacy_structure_cache=True, force=True)
    sdir = _state_dir(ws, paper)
    nxt = skill_state.skill_next(paper, workspace=ws)
    tasks = {t["label"]: t for t in nxt["tasks"]}
    b_task = tasks["B1"]
    compare = _png(sdir / "compare" / "B1_r1_ketcher.png", size=(200, 80))
    good = _structure_payload(paper, b_task["task_id"], "B1", 1, compare, product_smiles=PRODUCT_3OI,
                              reactant_smiles=list(REACTANTS_3OI))

    # hard-invalid payloads: rejected before any mutation; task stays open; no repair consumed
    bad_smiles = dict(good, product_smiles="not_a_smiles")
    err = _commit_error(ws, paper, bad_smiles, "bad_smiles.json")
    assert err.code == "INVALID_SMILES"
    missing_react = dict(good, reactant_smiles=[])
    err = _commit_error(ws, paper, missing_react, "missing_react.json")
    assert err.code == "REACTANT_SMILES_REQUIRED"
    missing_ev = dict(good, evidence_refs=[])
    err = _commit_error(ws, paper, missing_ev, "missing_ev.json")
    assert err.code == "EVIDENCE_REQUIRED"
    no_cmp = dict(good, compare_image=None)
    err = _commit_error(ws, paper, no_cmp, "no_cmp.json")
    assert err.code == "COMPARE_IMAGE_REQUIRED"
    bad_round = dict(good, round_id=4)
    err = _commit_error(ws, paper, bad_round, "bad_round.json")
    assert err.code == "ROUND_MISMATCH" or err.code == "ROUND_LIMIT_EXCEEDED"
    # human confirmation / production writes are never accepted
    for extra, code in (({"human_confirmed": True}, "HUMAN_CONFIRMATION_FORBIDDEN"),
                        ({"status": "human_confirmed"}, "HUMAN_CONFIRMATION_FORBIDDEN"),
                        ({"target_db": str(ws / "02_reactions" / "chemex.sqlite3")}, "PRODUCTION_WRITE_FORBIDDEN")):
        err = _commit_error(ws, paper, dict(good, **extra), f"guard_{code}.json")
        assert err.code == code
    unit = next(u for u in json.loads((sdir / "state.json").read_text(encoding="utf-8"))["units"] if u["label"] == "B1")
    assert unit["status"] == "pending" and unit["repair_count"] == 0 and unit["round_id"] == 1
    assert unit["product_smiles"] is None

    # B1 target is the 3oi formula conflict; feeding the 3ae structure yields a real HRMS MISMATCH
    def b_payload(round_id: int, task_id: str, cmp_path: Path) -> dict:
        return _structure_payload(paper, task_id, "B1", round_id, cmp_path,
                                  product_smiles=PRODUCT_3AE, reactant_smiles=list(REACTANTS_3AE))

    # round 1 -> mismatch, repair 1, round 2 task
    c1 = _commit(ws, paper, b_payload(1, b_task["task_id"], compare), "b_r1.json")
    assert c1["accepted"] and c1["result"]["hrms_status"] == "MISMATCH"
    assert c1["result"]["status"] == "repair_pending"
    assert c1["result"]["repair_count"] == 1 and c1["result"]["round_id"] == 2
    assert "HRMS_MISMATCH_RETAINED" in c1["warnings"]
    r2 = next(t for t in c1["next"]["tasks"] if t["label"] == "B1")
    assert r2["kind"] == "agent2_structure_plan" and r2["round_id"] == 2
    # stale round payload is rejected
    cmp2 = _png(sdir / "compare" / "B1_r2_ketcher.png", size=(200, 80))
    err = _commit_error(ws, paper, b_payload(1, r2["task_id"], cmp2), "b_stale_r1.json")
    assert err.code in {"ROUND_MISMATCH", "ROUND_LIMIT_EXCEEDED"}

    # round 2 -> mismatch, repair 2, round 3 task
    c2 = _commit(ws, paper, b_payload(2, r2["task_id"], cmp2), "b_r2.json")
    assert c2["accepted"] and c2["result"]["repair_count"] == 2 and c2["result"]["round_id"] == 3
    assert c2["result"]["status"] == "repair_pending"
    r3 = next(t for t in c2["next"]["tasks"] if t["label"] == "B1")
    assert r3["round_id"] == 3

    # round 3 -> budget exhausted: terminal needs_review + review packet; no fourth task
    cmp3 = _png(sdir / "compare" / "B1_r3_ketcher.png", size=(200, 80))
    # explicit round above the cap is rejected before mutation
    err = _commit_error(ws, paper, b_payload(4, r3["task_id"], cmp3), "b_r4.json")
    assert err.code == "ROUND_LIMIT_EXCEEDED"
    c3 = _commit(ws, paper, b_payload(3, r3["task_id"], cmp3), "b_r3.json")
    assert c3["accepted"] and c3["result"]["status"] == "needs_review"
    assert c3["result"]["repair_count"] == 2 and c3["result"]["round_id"] == 3
    assert c3["result"]["stop_reason"] == "repair_budget_exhausted:HRMS_MISMATCH"
    assert not any(t["label"] == "B1" for t in c3["next"]["tasks"])
    st = json.loads((sdir / "state.json").read_text(encoding="utf-8"))
    b_unit = next(u for u in st["units"] if u["label"] == "B1")
    assert b_unit["status"] == "needs_review" and b_unit["repair_count"] == 2 and b_unit["round_id"] == 3
    assert b_unit["review_packet"]["reason"] == "repair_budget_exhausted:HRMS_MISMATCH"
    assert b_unit["hrms_state"] == "conflict" and b_unit["hrms_status"] == "MISMATCH"
    # dual hypotheses retained (the round 3 structure is recorded; two earlier hypotheses kept too)
    assert len(b_unit["hypotheses"]) >= 3
    assert len(b_unit["repair_history"]) == 3
    assert all(h["candidate_smiles"] == PRODUCT_3AE for h in b_unit["hypotheses"])
    # limits persisted in SQLite ledger
    conn = _connect(ws, paper)
    try:
        meta = json.loads(conn.execute("SELECT meta_json FROM papers WHERE paper_id=?", (paper,)).fetchone()[0])
        assert meta["limits"] == {"max_repair": 2, "max_macro_rounds": 3}
        row = json.loads(conn.execute("SELECT data_json FROM units WHERE label='B1'").fetchone()[0])
        assert row["repair_count"] == 2 and row["round_id"] == 3
    finally:
        conn.close()
    av = skill_state.skill_audit_view(paper, workspace=ws)
    assert av["counts"]["passed"] == 0 and av["counts"]["needs_review"] == 1
    assert av["counts"]["hrms_conflicts"] == 1 and av["counts"]["review_packets"] == 1
    assert av["counts"]["pending_tasks"] == 1  # A1 still pending + audit not yet available
    assert av["review_packets"][0]["label"] == "B1"


def test_visual_mismatch_recrop_then_visual_pass(tmp_path):
    ws, paper = _make_seeded_workspace(tmp_path)
    skill_state.skill_init(paper, workspace=ws, no_legacy_structure_cache=True, force=True)
    sdir = _state_dir(ws, paper)
    nxt = skill_state.skill_next(paper, workspace=ws)
    a_task = next(t for t in nxt["tasks"] if t["label"] == "A1")
    compare1 = _png(sdir / "compare" / "A1_r1_ketcher.png", size=(200, 80))
    c1 = _commit(ws, paper, _structure_payload(paper, a_task["task_id"], "A1", 1, compare1), "a_r1.json")
    assert c1["accepted"] and c1["result"]["hrms_status"] == "MATCH"
    assert c1["result"]["status"] == "awaiting_visual_review"
    vis = next(t for t in c1["next"]["tasks"] if t["label"] == "A1" and t["kind"] == "agent2_visual_review")
    assert vis["round_id"] == 1 and vis["compare_image"] == str(compare1.resolve())
    assert vis["subagent"] == "chemex-visual-reviewer"

    # visual mismatch requesting a recrop: consumes repair 1, advances to round 2, emits recrop task
    cv = _commit(ws, paper, {"kind": "agent2_visual_review", "paper_id": paper, "task_id": vis["task_id"],
                             "label": "A1", "round_id": 1, "verdict": "MISMATCH",
                             "issues": ["crop cuts off the lower ring"], "suggested_action": "RECROP",
                             "recrop_bbox_pdf_points": [55.0, 55.0, 320.0, 170.0]}, "a_vis_mismatch.json")
    assert cv["accepted"] and cv["result"]["status"] == "repair_pending"
    assert cv["result"]["repair_count"] == 1 and cv["result"]["round_id"] == 2
    recrop_task = next(t for t in cv["next"]["tasks"] if t["kind"] == "recrop" and t["label"] == "A1")
    assert recrop_task["round_id"] == 2 and recrop_task["subagent"] == "chemex-crop-reviewer"
    assert recrop_task["recrop_bbox_pdf_points"] == [55.0, 55.0, 320.0, 170.0]
    av_mid = skill_state.skill_audit_view(paper, workspace=ws)
    assert av_mid["counts"]["visual_conflicts"] == 1
    assert av_mid["visual_conflicts"][0]["label"] == "A1"
    assert av_mid["counts"]["visual_conflicts"] == 1 and av_mid["counts"]["passed"] == 0

    # recrop_result renders the new crop deterministically from the PDF bbox
    cr = _commit(ws, paper, {"kind": "recrop_result", "paper_id": paper, "task_id": recrop_task["task_id"],
                             "label": "A1", "round_id": 2, "bbox_pdf_points": [55.0, 55.0, 320.0, 170.0],
                             "zoom": 4.5, "reason": "include full ring"}, "a_recrop.json")
    assert cr["accepted"] and cr["result"]["recrop_history_len"] == 1 and cr["result"]["repair_count"] == 1
    new_crop = Path(cr["result"]["crop_path"])
    assert new_crop.is_file() and new_crop.name == "A1_recrop_r2.png"
    # next task: structure re-read for the SAME round 2 (recrop does not consume a second repair)
    r2 = next(t for t in cr["next"]["tasks"] if t["kind"] == "agent2_structure_plan" and t["label"] == "A1")
    assert r2["round_id"] == 2
    assert str(new_crop.resolve()) in r2["image_paths"]
    unit_mid = next(u for u in json.loads((sdir / "state.json").read_text(encoding="utf-8"))["units"] if u["label"] == "A1")
    assert unit_mid["recrop_history"][0]["crop_path"] == str(new_crop.resolve())
    assert unit_mid["repair_count"] == 1 and unit_mid["round_id"] == 2

    # round 2: structure result ok -> visual review -> MATCH -> converged
    compare2 = _png(sdir / "compare" / "A1_r2_ketcher.png", size=(200, 80))
    c2 = _commit(ws, paper, _structure_payload(paper, r2["task_id"], "A1", 2, compare2), "a_r2.json")
    assert c2["accepted"] and c2["result"]["status"] == "awaiting_visual_review"
    vis2 = next(t for t in c2["next"]["tasks"] if t["kind"] == "agent2_visual_review" and t["label"] == "A1")
    assert vis2["round_id"] == 2
    cv2 = _commit(ws, paper, {"kind": "agent2_visual_review", "paper_id": paper, "task_id": vis2["task_id"],
                              "label": "A1", "round_id": 2, "verdict": "MATCH", "issues": []}, "a_vis_match.json")
    assert cv2["accepted"] and cv2["result"]["status"] == "converged"
    unit_end = next(u for u in json.loads((sdir / "state.json").read_text(encoding="utf-8"))["units"] if u["label"] == "A1")
    assert unit_end["status"] == "converged" and unit_end["visual_state"] == "verified"
    assert unit_end["repair_count"] == 1 and unit_end["round_id"] == 2
    assert len(unit_end["recrop_history"]) == 1 and len(unit_end["hypotheses"]) == 2
    assert unit_end["compare_image"] == str(compare2.resolve())
    assert unit_end["refresh_required"] is False
    # B1 untouched/pending -> phase remains work
    assert cv2["next"]["phase"] == "work"


# ---------------------------------------------------------------------------
# 5. sync_skills: idempotent, --check drift, does not touch other skills
# ---------------------------------------------------------------------------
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
    ws, paper = _make_seeded_workspace(tmp_path)
    state_root = ws / "_scratch" / "chemex_v2_p5" / "skills"
    monkeypatch.setenv("CHEMEX_SKILL_WORKSPACE", str(ws))
    monkeypatch.setenv("CHEMEX_SKILL_STATE_ROOT", str(state_root))

    rc = cli.main(["skill-init", "--paper", paper])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["ok"] and out["command"] == "skill-init"
    assert out["units"]["passed"] == 1 and out["units"]["needs_review"] == 1
    assert (state_root / paper / "state.sqlite3").is_file()

    rc = cli.main(["skill-next", "--paper", paper])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["ok"] and out["command"] == "skill-next"
    assert out["phase"] == "ready_for_human" and [t["kind"] for t in out["tasks"]] == ["audit"]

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


def test_cli_main_seeded_roundtrip_and_rejection_exit(tmp_path, monkeypatch, capsys):
    ws, paper = _make_seeded_workspace(tmp_path)
    state_root = ws / "_scratch" / "chemex_v2_p5" / "skills"
    monkeypatch.setenv("CHEMEX_SKILL_WORKSPACE", str(ws))
    monkeypatch.setenv("CHEMEX_SKILL_STATE_ROOT", str(state_root))

    rc = cli.main(["skill-init", "--paper", paper])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["ok"] and out["units"]["passed"] == 1 and out["units"]["needs_review"] == 1

    # audit payload with a human-confirm dispatch -> rejected with ok=false, rc=1
    payload_path = tmp_path / "bad_audit.json"
    _write_json(payload_path, {"kind": "audit", "paper_id": paper,
                               "findings": [], "dispatch": [{"label": "A1", "action": "confirm", "reason": "auto"}]})
    rc = cli.main(["skill-commit", "--paper", paper, "--payload", str(payload_path)])
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and out["ok"] is False and out["error_code"] == "HUMAN_CONFIRMATION_FORBIDDEN"

    # ok audit commits -> ready_for_human, tasks []
    nxt = skill_state.skill_next(paper, workspace=ws)
    audit_task = nxt["tasks"][0]
    good_path = tmp_path / "good_audit.json"
    _write_json(good_path, {"kind": "audit", "paper_id": paper, "task_id": audit_task["task_id"],
                            "findings": [{"label": "A1", "kind": "ok", "detail": "ok"},
                                         {"label": "B1", "kind": "conflict", "detail": "formula mismatch"}],
                            "dispatch": [{"label": "B1", "action": "flag", "reason": "human review"}]})
    rc = cli.main(["skill-commit", "--paper", paper, "--payload", str(good_path)])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["ok"] and out["accepted"] and out["next"]["phase"] == "ready_for_human"
    assert out["next"]["tasks"] == [] and out["next"]["audit_status"] == "committed"
    rc = cli.main(["skill-audit-view", "--paper", paper])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["counts"]["passed"] == 1 and out["counts"]["review_packets"] == 1
    assert out["counts"]["pending_tasks"] == 0 and out["audit"]["committed"] is True


def test_cli_subprocess_python_m_chemex(tmp_path):
    ws, paper = _make_seeded_workspace(tmp_path)
    # run --no-legacy-structure-cache so next emits tasks; pure seeded artifacts, no Docling needed
    env = os.environ.copy()
    env.update({
        "CHEMEX_SKILL_WORKSPACE": str(ws),
        "CHEMEX_SKILL_STATE_ROOT": str(ws / "_scratch" / "chemex_v2_p5" / "skills"),
        "PYTHONIOENCODING": "utf-8",
    })

    def run(*args):
        return subprocess.run([sys.executable, "-m", "chemex", *args], capture_output=True, text=True,
                              encoding="utf-8", env=env, cwd=str(ws), timeout=120)

    p = run("skill-init", "--paper", paper, "--no-legacy-structure-cache", "--force")
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert out["ok"] and out["seed"]["refresh_policy"] == "LEGACY_STRUCTURE_CACHE_INVALIDATED"
    assert out["units"]["pending"] == 2 and out["units"]["refresh_pending"] == 2

    p = run("skill-next", "--paper", paper)
    assert p.returncode == 0, p.stderr
    nxt = json.loads(p.stdout)
    assert nxt["phase"] == "work" and nxt["task_count"] == 2
    assert {t["kind"] for t in nxt["tasks"]} == {"agent2_structure_plan"}
    a_task = next(t for t in nxt["tasks"] if t["label"] == "A1")
    out_dir = ws / "_scratch" / "chemex_v2_p5" / "skills" / paper

    # commit an invalid structure via subprocess -> rc 1, one JSON error, state unchanged
    bad_payload = ws / "bad_struct.json"
    _write_json(bad_payload, {"kind": "agent2_structure_result", "paper_id": paper, "task_id": a_task["task_id"],
                              "label": "A1", "round_id": 1, "product_smiles": "not_a_smiles",
                              "reactant_smiles": REACTANTS_3AE, "compare_image": str(_png(out_dir / "compare" / "A1_r1.png")),
                              "evidence_refs": [{"doc_id": f"{paper}-main", "page": 1, "quote": "entry 1: A1, 93% yield"}]})
    p = run("skill-commit", "--paper", paper, "--payload", str(bad_payload))
    assert p.returncode == 1
    err = json.loads(p.stdout)
    assert err["ok"] is False and err["error_code"] == "INVALID_SMILES"

    # valid structure commit via subprocess -> rc 0, next is visual review
    good_payload = ws / "good_struct.json"
    _write_json(good_payload, _structure_payload(paper, a_task["task_id"], "A1", 1, _png(out_dir / "compare" / "A1_r1.png")))
    p = run("skill-commit", "--paper", paper, "--payload", str(good_payload))
    assert p.returncode == 0, p.stderr
    c = json.loads(p.stdout)
    assert c["ok"] and c["accepted"] and c["result"]["hrms_status"] == "MATCH"
    assert any(t["kind"] == "agent2_visual_review" and t["label"] == "A1" for t in c["next"]["tasks"])

    p = run("skill-audit-view", "--paper", paper)
    assert p.returncode == 0, p.stderr
    av = json.loads(p.stdout)
    assert av["ok"] and av["counts"]["passed"] == 0 and av["counts"]["pending_tasks"] >= 2
    assert av["per_paper_counts"][paper]["units_total"] == 2


def test_structure_gap_outcome_is_terminal_without_fabricated_structure(tmp_path):
    """A coarse/multi-product scheme can be closed as needs_review with gap codes.

    It must never manufacture a product/reactant, and closing all units should
    schedule the normal audit task instead of leaving the paper pending forever.
    """
    ws, paper = _make_seeded_workspace(tmp_path)
    skill_state.skill_init(paper, workspace=ws, no_legacy_structure_cache=True, force=True)
    sdir = _state_dir(ws, paper)
    nxt = skill_state.skill_next(paper, workspace=ws)
    tasks = [t for t in nxt["tasks"] if t["kind"] == "agent2_structure_plan"]
    assert {t["label"] for t in tasks} == {"A1", "B1"}
    for i, t in enumerate(tasks, 1):
        quote = f"entry {i}: {t['label']}, {93 if i == 1 else 96}% yield"
        payload = {
            "kind": "agent2_structure_result", "paper_id": paper, "task_id": t["task_id"],
            "label": t["label"], "round_id": 1, "product_smiles": "", "reactant_smiles": [],
            "suggested_action": "NEEDS_UNIT_SPLIT",
            "gap_codes": ["COARSE_SCHEME_UNIT", "MULTI_PRODUCT_PANEL_3"],
            "notes": "fixture: coarse scheme cannot be represented as one product + reactants",
            "evidence_refs": [{"doc_id": f"{paper}-main", "page": 1, "quote": quote}],
        }
        ppath = tmp_path / f"gap-{t['label']}.json"
        ppath.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        res = skill_state.skill_commit(paper, ppath, workspace=ws)
        assert res["accepted"] is True
        out = res["result"]
        assert out["status"] == "needs_review" and out["no_structure_committed"] is True
        assert out["gap_codes"] == ["COARSE_SCHEME_UNIT", "MULTI_PRODUCT_PANEL_3"]
    st = json.loads((sdir / "state.json").read_text(encoding="utf-8"))
    for u in st["units"]:
        assert u["status"] == "needs_review"
        assert u["structure_state"] == "missing"
        assert not u.get("product_smiles") and not u.get("reactant_smiles")
        assert u["review_packet"]["kind"] == "unit_gap"
        assert u["review_packet"]["can_be_auto_accepted"] is False
        assert "COARSE_SCHEME_UNIT" in u["gap_codes"]
    av = skill_state.skill_audit_view(paper, workspace=ws)
    assert av["counts"]["needs_review"] == 2 and av["counts"]["pending"] == 0
    assert av["counts"]["review_packets"] == 2
    nxt2 = skill_state.skill_next(paper, workspace=ws)
    assert any(t["kind"] == "audit" for t in nxt2["tasks"])
