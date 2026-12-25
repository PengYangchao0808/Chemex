"""Tests for Stage 2A (A/B/C/D compilers), Stage 2B (visual review), Stage 3 (run_metrics)."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from PIL import Image

from chemex.benchmarks.mol_repr_benchmark import (
    canonicalize,
    compile_group_a,
    compile_group_b,
    compile_group_c,
    compile_group_d,
    evaluate_predictions,
    mol_to_moljson,
)
from chemex.engine.run_metrics import (
    ensure_run_metrics_table,
    list_run_metrics,
    record_run_metric,
)
from chemex.engine.visual_verify import (
    assert_scaffold_verified,
    build_stereo_checklist,
    expand_group_c_table,
    record_visual_review,
    stereo_matches,
)
from chemex.paths import prod_db


def test_group_a_b_c_d_compilers_roundtrip_and_stereo():
    # Group A: direct Isomeric SMILES
    smi = "C[C@H](O)/C=C/c1ccccc1"
    a_out = compile_group_a(smi)
    _, ik_gold, _ = canonicalize(smi)
    assert canonicalize(a_out)[1] == ik_gold

    # Group B: superatom pseudo-SMILES
    b_out = compile_group_b({"pseudo_smiles": "C[C@H](O)/C=C/[Ph]"})
    assert canonicalize(b_out)[1] == ik_gold

    # Group C: isotopic [1*] / [2*] scaffold + R-group table
    c_out = compile_group_c({
        "scaffold_smiles": "[1*]C1=NOC([2*])=C1",
        "r_groups": {"R1": "Ph", "R2": "Me"},
    })
    assert canonicalize(c_out)[1] == canonicalize("Cc1cc(-c2ccccc2)no1")[1]

    # Group D: MolJSON with semantic IDs, superatom node, CIP R/S, and E double bond
    mj = {
        "atoms": [
            {"id": "C1_me", "symbol": "C"},
            {"id": "C2_chiral", "symbol": "C", "chiral": "S"},
            {"id": "O_alc", "symbol": "O"},
            {"id": "C3_alk", "symbol": "C"},
            {"id": "C4_alk", "symbol": "C"},
            {"id": "Ph_ring", "symbol": "Ph"},
        ],
        "bonds": [
            {"from": "C1_me", "to": "C2_chiral", "order": 1},
            {"from": "C2_chiral", "to": "O_alc", "order": 1},
            {"from": "C2_chiral", "to": "C3_alk", "order": 1},
            {"from": "C3_alk", "to": "C4_alk", "order": 2, "stereo": "E"},
            {"from": "C4_alk", "to": "Ph_ring", "order": 1},
        ],
        "abbreviations": {},
    }
    d_out = compile_group_d(mj)
    # Verify exact stereochemistry (S center + E double bond) matches gold full InChIKey!
    assert canonicalize(d_out)[1] == ik_gold

    # Lossless round-trip encoder -> Group D compiler preserves exact full InChIKey
    rt = compile_group_d(mol_to_moljson(smi))
    assert canonicalize(rt)[1] == ik_gold


def test_evaluate_predictions_five_metrics():
    gold_smi = "Brc1ccc(C)cc1"
    s, ik, form = canonicalize(gold_smi)
    ds = [{
        "bench_id": "T-01",
        "stratum": "hard_cases",
        "smiles": s,
        "inchikey": ik,
        "formula": form,
        "hrms": {"observed_mz": 170.0, "adduct": "[M]+"},
    }]
    preds = [{"bench_id": "T-01", "output": gold_smi, "visual_repair_rounds": 1}]
    res = evaluate_predictions(ds, preds, "A")
    assert res["syntax_valid_rate"] == 1.0
    assert res["formula_match_rate"] == 1.0
    assert res["connectivity_2d_exact_rate"] == 1.0
    assert res["stereo_exact_rate"] == 1.0
    assert res["avg_visual_repair_rounds"] == 1.0


def test_visual_review_checklist_and_validation(tmp_path):
    crop = tmp_path / "crop.png"
    comp = tmp_path / "compare.png"
    Image.new("RGB", (40, 30), (255, 255, 255)).save(crop)
    Image.new("RGB", (90, 40), (255, 255, 255)).save(comp)

    cl = build_stereo_checklist(crop_path=crop, compare_image=comp, smiles="CCO")
    assert cl["visual_status"] == "PENDING"
    assert set(cl["required_checks"]) == {
        "scaffold_rings", "substituent_positions", "double_bond_ez", "wedge_dash_stereo"
    }

    checks_ok = {k: True for k in cl["required_checks"]}
    rv = record_visual_review(crop_path=crop, compare_image=comp, checks=checks_ok, status="PASS")
    assert rv["clears_check_stereo"] is True and rv["all_passed"] is True

    with pytest.raises(ValueError, match="repair_rounds"):
        record_visual_review(crop_path=crop, compare_image=comp, checks=checks_ok, status="REPAIRED", repair_rounds=0)
    with pytest.raises(ValueError, match="repair_rounds"):
        record_visual_review(crop_path=crop, compare_image=comp, checks=checks_ok, status="PASS", repair_rounds=3)
    bad = dict(checks_ok, wedge_dash_stereo=False)
    with pytest.raises(ValueError, match="all 4"):
        record_visual_review(crop_path=crop, compare_image=comp, checks=bad, status="PASS")
    rv_u = record_visual_review(
        crop_path=crop, compare_image=comp, checks=bad, status="UNRESOLVED",
        repair_rounds=2, unresolved_reason="blurry wedge bond on page 4",
    )
    assert rv_u["status"] == "UNRESOLVED" and rv_u["clears_check_stereo"] is True


def test_run_metrics_isolated_nullable_cost_and_prod_guard(tmp_path):
    db = tmp_path / "isolated_metrics.sqlite3"
    ensure_run_metrics_table(db)
    mid = record_run_metric(
        db,
        paper_id="W2968626954",
        representation_mode="C",
        llm_turns=4,
        tool_calls=9,
        visual_repair_rounds=1,
        wall_clock_sec=12.5,
    )
    rows = list_run_metrics(db, paper_id="W2968626954")
    assert len(rows) == 1 and rows[0]["metric_id"] == mid
    assert rows[0]["representation_mode"] == "C"
    assert rows[0]["llm_turns"] == 4 and rows[0]["tool_calls"] == 9
    assert rows[0]["visual_repair_rounds"] == 1
    assert rows[0]["input_tokens"] is None
    assert rows[0]["cached_input_tokens"] is None
    assert rows[0]["output_tokens"] is None
    assert rows[0]["cost_usd"] is None

    # Refuses production DB directory
    with pytest.raises(ValueError, match="Refusing"):
        ensure_run_metrics_table(prod_db())


def test_stereo_scope_scaffold_gate_and_chiral_anchor_parity(tmp_path):
    # Relative vs absolute stereochemistry matching
    en_a = "CN1O[C@@H](S(=O)(=O)c2ccccc2)[C@H](S(=O)(=O)c2ccccc2)[C@H]1c1ccccc1"
    en_b = "CN1O[C@H](S(=O)(=O)c2ccccc2)[C@@H](S(=O)(=O)c2ccccc2)[C@@H]1c1ccccc1"
    diast = "CN1O[C@H](S(=O)(=O)c2ccccc2)[C@@H](S(=O)(=O)c2ccccc2)[C@H]1c1ccccc1"
    assert stereo_matches(en_a, en_b, "relative")["matched"] is True
    assert stereo_matches(en_a, en_b, "relative")["relation"] == "enantiomer_allowed_relative"
    assert stereo_matches(en_a, en_b, "absolute")["matched"] is False
    assert stereo_matches(en_a, diast, "relative")["matched"] is False
    assert stereo_matches(en_a, diast, "relative")["relation"] == "diastereomer_mismatch"

    # Chiral-center-attached R-group substitution must preserve exact full InChIKey!
    scaf_3aa = "c1ccc2c(c1)[C@H]1O[C@@H]2[C@@H]2ON([1*])[C@@H]([2*])[C@@H]21"
    gold_3aa = "c1ccc([C@H]2[C@H]3[C@@H](ON2c2ccccc2)[C@H]2O[C@@H]3c3ccccc32)cc1"
    rebuilt = compile_group_c({"scaffold_smiles": scaf_3aa, "r_groups": {"1": "Ph", "2": "Ph"}})
    assert canonicalize(rebuilt)[1] == canonicalize(gold_3aa)[1]

    # Group C hard gate blocks unverified scaffolds
    crop = tmp_path / "c.png"; comp = tmp_path / "m.png"
    Image.new("RGB", (20, 20), (255, 255, 255)).save(crop)
    Image.new("RGB", (40, 20), (255, 255, 255)).save(comp)
    bad_rev = record_visual_review(
        crop_path=crop, compare_image=comp,
        checks={"scaffold_rings": True, "substituent_positions": True, "double_bond_ez": True, "wedge_dash_stereo": False},
        status="UNRESOLVED", stereo_scope="relative", repair_rounds=2, unresolved_reason="blurred",
    )
    with pytest.raises(ValueError, match="not verified"):
        expand_group_c_table(scaf_3aa, bad_rev, [{"id": "1", "label": "3aa", "r_groups": {"1": "Ph", "2": "Ph"}}])

    ok_rev = record_visual_review(
        crop_path=crop, compare_image=comp,
        checks={"scaffold_rings": True, "substituent_positions": True, "double_bond_ez": True, "wedge_dash_stereo": True},
        status="REPAIRED", stereo_scope="relative", repair_rounds=2,
    )
    assert_scaffold_verified(ok_rev)
    expanded = expand_group_c_table(scaf_3aa, ok_rev, [{"id": "1", "label": "3aa", "r_groups": {"1": "Ph", "2": "Ph"}}])
    assert len(expanded) == 1 and expanded[0]["inchikey"] == canonicalize(gold_3aa)[1]
