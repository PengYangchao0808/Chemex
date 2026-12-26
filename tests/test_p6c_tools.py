"""P6-C RDKit endpoint/step verification tests (pure RDKit; no network)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from chemex import p6c_tools


def test_diff_endpoints_mcs_core_and_tbs_delta():
    d = p6c_tools.diff_endpoints("CCO", "CCO[Si](C)(C)C(C)(C)C")
    assert d["mcs_num_atoms"] == 3
    assert d["start_locked_atoms"] == d["end_locked_atoms"] == [0, 1, 2]
    assert d["delta_formula"] == "+C6 +H14 +Si"
    assert "silyl_ether" in d["functional_groups_added"]
    assert d["formula_delta"] == {"C": 6, "H": 14, "Si": 1}


def test_stereo_audit_flags_unspecified_and_text_hint():
    assert p6c_tools.stereo_audit("C[C@H](O)CC")["stereo_flag"] is False
    sa = p6c_tools.stereo_audit("CC(O)CC", text="isolated as 95% ee")
    assert sa["stereo_flag"] is True and sa["text_stereo_hint"] is True
    assert sa["unspecified_centers"]


def test_step_verify_dmp_oxidation_pass_and_extra_carbon_fail():
    ok = p6c_tools.step_verify({"prev_smiles": "CC(O)C", "next_smiles": "CC(=O)C",
                                "reaction_type": "oxidation", "reagents": ["DMP"]})
    assert ok["passed"] is True and ok["layers"]["formula_rule"]["passed"] is True
    bad = p6c_tools.step_verify({"prev_smiles": "CC(O)C", "next_smiles": "CC(=O)CC",
                                 "reaction_type": "oxidation", "reagents": ["DMP"]})
    assert bad["passed"] is False and "FORMULA_RULE_MISMATCH" in bad["failures"]


def test_step_verify_non_reaction_stereo_flip_is_rejected():
    # far-away stereocentre flips while a different site is oxidized
    bad = p6c_tools.step_verify({"prev_smiles": "C[C@H](O)CC(=O)C", "next_smiles": "C[C@@H](O)CC(=O)O",
                                 "reaction_type": "oxidation"})
    assert bad["passed"] is False
    assert "STEREO_LOCK_FAILED" in bad["failures"]
    assert bad["layers"]["stereo_lock"]["passed"] is False


def test_step_verify_text_stereo_hint_blocks_green():
    res = p6c_tools.step_verify({"prev_smiles": "CC(=O)C", "next_smiles": "CC(O)CC",
                                 "reaction_type": "reduction", "text": "95% ee"})
    assert res["passed"] is False and "STEREO_FLAG" in res["failures"]
    assert res["stereo_flag"] is True


def test_step_verify_endpoint_closure():
    ok = p6c_tools.step_verify({"prev_smiles": "CC(=O)C", "next_smiles": "CC(=O)O",
                                "reaction_type": "oxidation", "target_smiles": "CC(=O)O"})
    assert ok["layers"]["closure"]["passed"] is True
    bad = p6c_tools.step_verify({"prev_smiles": "CC(=O)C", "next_smiles": "CC(=O)O",
                                 "reaction_type": "oxidation", "target_smiles": "CC(O)=O"})
    # canonical same (acetic acid) -> closed; use a genuinely different target
    assert bad["layers"]["closure"]["passed"] is True
    bad2 = p6c_tools.step_verify({"prev_smiles": "CC(=O)C", "next_smiles": "CC(=O)O",
                                  "reaction_type": "oxidation", "target_smiles": "CCC(=O)O"})
    assert bad2["passed"] is False and "BRIDGE_NOT_CLOSED" in bad2["failures"]


def test_cli_batch_diff_and_step(tmp_path):
    b = tmp_path / "batch.json"
    b.write_text(json.dumps({"items": [
        {"id": "d1", "start_smiles": "CCO", "end_smiles": "CC=O"},
        {"id": "d2", "start_smiles": "CCO", "end_smiles": "CCO[Si](C)(C)C(C)(C)C"}]}), encoding="utf-8")
    p = subprocess.run([sys.executable, "-m", "chemex.tool_cli", "diff-endpoints", "--batch", str(b)],
                       capture_output=True, text=True, encoding="utf-8")
    assert p.returncode == 0
    out = json.loads(p.stdout)
    assert out["batch"] is True and out["succeeded"] == 2 and out["results"][0]["data"]["delta_formula"] == "-H2"
    b2 = tmp_path / "steps.json"
    b2.write_text(json.dumps({"items": [{"id": "s1", "prev_smiles": "CC(O)C", "next_smiles": "CC(=O)C",
                                         "reaction_type": "oxidation"}]}), encoding="utf-8")
    p2 = subprocess.run([sys.executable, "-m", "chemex.tool_cli", "step-verify", "--batch", str(b2)],
                        capture_output=True, text=True, encoding="utf-8")
    assert p2.returncode == 0
    assert json.loads(p2.stdout)["results"][0]["data"]["passed"] is True

def test_step_verify_exact_tbs_protection_rule_is_not_misrouted():
    res = p6c_tools.step_verify({"prev_smiles": "CCO", "next_smiles": "CCO[Si](C)(C)C(C)(C)C",
                                 "reaction_type": "protection_tbs", "reagents": ["TBSCl"]})
    assert res["passed"] is True
    assert res["layers"]["formula_rule"]["reaction_type"] == "protection_tbs"


def test_step_verify_thf_solvent_is_not_hf_deprotection():
    res = p6c_tools.step_verify({"prev_smiles": "CC(O)C", "next_smiles": "CC(=O)C",
                                 "reaction_type": "custom_redox", "reagents": ["THF"]})
    assert res["passed"] is True
    assert res["layers"]["formula_rule"]["reaction_type"] == "custom_redox"
    assert res["layers"]["formula_rule"].get("allowed_unchecked") is True


def test_step_verify_new_stage1_reaction_rules():
    # [3+2] / cycloaddition main Δ=0
    c0 = p6c_tools.step_verify({"prev_smiles": "C=CC=C.C=C", "next_smiles": "C1=CCCCC1", "reaction_type": "[3+2]"}, infer_rule=False)
    assert c0["passed"] is True and c0["layers"]["formula_rule"]["matched_subtag"] == "addition"

    # cycloaddition with -H2 subtag
    ch2 = p6c_tools.step_verify({"prev_smiles": "CC=NO.C=C", "next_smiles": "CC1=NOCC1", "reaction_type": "cycloaddition"}, infer_rule=False)
    assert ch2["passed"] is True and ch2["layers"]["formula_rule"]["matched_subtag"] == "-H2"

    # cycloaddition with -N2 subtag (azide + alkyne + N2 extrusion dummy check)
    cn2 = p6c_tools.step_verify({"prev_smiles": "CC#CC.C=[N+]=[N-]", "next_smiles": "CC1=C(C)C1", "reaction_type": "cycloaddition"}, infer_rule=False)
    assert cn2["passed"] is True and cn2["layers"]["formula_rule"]["matched_subtag"] == "-N2"

    # INOC (-H2): C5H9NO -> C5H7NO
    inoc = p6c_tools.step_verify({"prev_smiles": "C=CCCC=NO", "next_smiles": "C1=NOC2CCC12", "reaction_type": "INOC"}, infer_rule=False)
    assert inoc["passed"] is True and inoc["layers"]["formula_rule"]["matched_subtag"] == "-H2"

    # N–O reduction with Unicode en-dash (+H2)
    nor = p6c_tools.step_verify({"prev_smiles": "C1=NOCC1", "next_smiles": "CC(N)CCO", "reaction_type": "N\u2013O reduction"}, infer_rule=False)
    assert nor["layers"]["formula_rule"]["reaction_type"] == "n_o_reduction"
    # Note: imine + N-O reduction is +H4; test clean +H2 N-O single bond cleavage:
    nor2 = p6c_tools.step_verify({"prev_smiles": "C1ONCC1", "next_smiles": "NCCCO", "reaction_type": "N\u2013O reduction"}, infer_rule=False)
    assert nor2["passed"] is True and nor2["layers"]["formula_rule"]["matched_subtag"] == "+H2"

    # Sonogashira coupling (-HI)
    sg = p6c_tools.step_verify({"prev_smiles": "Ic1ccccc1.C#CC", "next_smiles": "CC#Cc1ccccc1", "reaction_type": "Sonogashira coupling"}, infer_rule=False)
    assert sg["passed"] is True and sg["layers"]["formula_rule"]["matched_subtag"] == "-HI"

    # COMPOSITE_STEP ("A then B")
    comp = p6c_tools.step_verify({"prev_smiles": "CCO", "next_smiles": "CC=NO", "reaction_type": "Swern oxidation then oximation"}, infer_rule=False)
    assert comp["passed"] is True and comp["reaction_type_recognized"] == "composite_step"
    assert "COMPOSITE_STEP" in comp["warnings"]
    assert "REACTION_TYPE_RULE_NOT_FOUND" not in comp["warnings"]

    # multi_product isomer list checked individually instead of summed
    mp = p6c_tools.step_verify(
        {"prev_smiles": "C=CC=C.C=C", "next_smiles": "C1=CCCCC1.CC1=CCCC1", "reaction_type": "cycloaddition", "multi_product": True},
        infer_rule=False,
    )
    assert mp["passed"] is True and mp["layers"]["formula_rule"]["status"] == "pass"

    # Global FGI rules verified on W2078036401 (deprotection -C2H4O, saponification -C2H2O)
    s9 = "CC(=O)OC1C[C@@H](C)C2=NO[C@H]3CCC(C)(C)[C@@H]1[C@@]23C"
    s10 = "C[C@@H]1CC(O)[C@@H]2C(C)(C)CC[C@@H]3ON=C1[C@@]32C"
    sap = p6c_tools.step_verify({"prev_smiles": s9, "next_smiles": s10, "reaction_type": "saponification"}, infer_rule=False)
    assert sap["passed"] is True and sap["layers"]["formula_rule"]["matched_subtag"] == "-C2H2O"
    s5 = "C[C@@H]1CC2(OCCO2)[C@H]2C(C)(C)CC[C@@H]3ON=C1[C@@]32C"
    s6 = "C[C@@H]1CC(=O)[C@H]2C(C)(C)CC[C@@H]3ON=C1[C@@]32C"
    dep = p6c_tools.step_verify({"prev_smiles": s5, "next_smiles": s6, "reaction_type": "deprotection"}, infer_rule=False)
    assert dep["passed"] is True and dep["layers"]["formula_rule"]["matched_subtag"] == "-C2H4O"

    # elimination (-PhSO2H) + isomeric fake-macrocycle guard (W2622800981:S4-2 regression)
    s3e = "Cc1ccc(C2C(S(=O)(=O)c3ccccc3)C(S(=O)(=O)c3ccccc3)ON2C)c(C)c1"
    s4_true = "Cc1ccc(C2C=C(S(=O)(=O)c3ccccc3)ON2C)c(C)c1"
    s4_bad = "Cc1ccc(C2C=CC=CC=C3N(C)OC(=C2)S3(=O)=O)c(C)c1"
    elim_ok = p6c_tools.step_verify({"prev_smiles": s3e, "next_smiles": s4_true, "reaction_type": "elimination"}, infer_rule=False)
    assert elim_ok["passed"] is True
    assert elim_ok["layers"]["formula_rule"]["matched_subtag"] == "-PhSO2H"
    assert elim_ok["layers"]["structure_sanity"]["passed"] is True

    elim_bad = p6c_tools.step_verify({"prev_smiles": s3e, "next_smiles": s4_bad, "reaction_type": "elimination"}, infer_rule=False)
    assert elim_bad["passed"] is False
    assert elim_bad["layers"]["formula_rule"]["matched_subtag"] == "-PhSO2H"  # same formula slips past HRMS/delta!
    assert "UNEXPECTED_MACROCYCLE" in elim_bad["failures"]
    assert "AROMATIC_RING_LOST" in elim_bad["failures"]

