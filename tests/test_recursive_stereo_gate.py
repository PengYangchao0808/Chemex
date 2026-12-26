"""Tests for deterministic stereo completeness gate and Pass-2 recursive triggers."""
from __future__ import annotations

from chemex.engine.step_tools import evaluate_pass2_triggers, stereo_completeness_check


def test_stereo_completeness_distinguishes_flat_full_and_single_racemate():
    flat_bridged = "CCOC(=O)C1ON2CCCC1C2C1CCCCC1"
    r_flat = stereo_completeness_check(flat_bridged, stereo_scope="relative")
    assert r_flat["ok"] is True
    assert r_flat["n_chiral_total"] == 4
    assert r_flat["n_unassigned_chiral"] == 4
    assert r_flat["is_complete"] is False
    assert r_flat["needs_repair"] is True

    full_18a = "CCOC(=O)[C@@H]1O[N@]2CCC[C@H]1[C@@H]2C1CCCCC1"
    r_full = stereo_completeness_check(full_18a, stereo_scope="relative")
    assert r_full["is_complete"] is True
    assert r_full["needs_repair"] is False

    single_rac = "Cc1cc(C)c(C2=NOC(C)(C=O)C2)c(C)c1"
    r_rac_ok = stereo_completeness_check(single_rac, stereo_scope="racemic")
    assert r_rac_ok["is_complete"] is False
    assert r_rac_ok["needs_repair"] is False
    assert r_rac_ok["reason"] == "single_center_racemic_allowed"

    r_rac_abs = stereo_completeness_check(single_rac, stereo_scope="absolute")
    assert r_rac_abs["needs_repair"] is True


def test_evaluate_pass2_triggers_catches_all_risks():
    t1 = evaluate_pass2_triggers(
        product_smiles_list=["CCOC(=O)C1ON2CCCC1C2C1CCCCC1"],
        stereo_scope="relative",
        gap_codes=["MULTISTEP_COLLAPSED"],
        hrms_status="MISMATCH",
        outcome="formed",
    )
    assert t1["requires_stereo_pass2"] is True
    assert set(t1["pass2_triggers"]) == {"UNSPECIFIED_STEREO", "MULTISTEP_COLLAPSED", "HRMS_MISMATCH"}

    t_unsplit = evaluate_pass2_triggers(
        product_smiles_list=["CCO", "CCO"],
        stereo_scope="relative",
        outcome="formed",
    )
    assert "MULTI_PRODUCT_UNSPLIT" in t_unsplit["pass2_triggers"]

    t_clean = evaluate_pass2_triggers(
        product_smiles_list=["CCOC(=O)[C@@H]1O[N@]2CCC[C@H]1[C@@H]2C1CCCCC1"],
        stereo_scope="relative",
        step_verify_result={"layers": {"stereo_lock": {"status": "pass"}}, "failures": []},
        gap_codes=[],
        hrms_status="MATCH",
        outcome="formed",
    )
    assert t_clean["requires_stereo_pass2"] is False
    assert t_clean["pass2_triggers"] == []
