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

