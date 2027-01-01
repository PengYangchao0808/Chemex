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


def test_step_verify_boc_and_oxime_stoichiometry_fixes():
    # Boc protection / deprotection: +/- C5H8O2 (O: +/-2, not +/-1)
    prot_ok = p6c_tools.step_verify(
        {"prev_smiles": "NCC", "next_smiles": "CCNC(=O)OC(C)(C)C", "reaction_type": "protection_boc"},
        infer_rule=False,
    )
    assert prot_ok["passed"] is True
    assert prot_ok["layers"]["formula_rule"]["delta"] == {"C": 5, "H": 8, "O": 2}
    dep_ok = p6c_tools.step_verify(
        {"prev_smiles": "CCNC(=O)OC(C)(C)C", "next_smiles": "NCC", "reaction_type": "deprotection_boc"},
        infer_rule=False,
    )
    assert dep_ok["passed"] is True
    dep_gen = p6c_tools.step_verify(
        {"prev_smiles": "CCNC(=O)OC(C)(C)C", "next_smiles": "NCC", "reaction_type": "deprotection"},
        infer_rule=False,
    )
    assert dep_gen["passed"] is True
    # Wrong O=1 Boc delta must now fail
    boc_bad = p6c_tools.step_verify(
        {"prev_smiles": "NCC", "next_smiles": "CCNC(=O)C(C)(C)C", "reaction_type": "protection_boc"},
        infer_rule=False,
    )
    assert boc_bad["passed"] is False and "FORMULA_RULE_MISMATCH" in boc_bad["failures"]

    # Oxime formation: C=O + NH2OH -> C=N-OH + H2O (net +N +H, not +N +H +O)
    ox_ok = p6c_tools.step_verify(
        {"prev_smiles": "CC=O", "next_smiles": "CC=NO", "reaction_type": "oxime_formation"},
        infer_rule=False,
    )
    assert ox_ok["passed"] is True
    assert ox_ok["layers"]["formula_rule"]["delta"] == {"H": 1, "N": 1}
    # Erroneous +N +H +O must now fail
    ox_bad = p6c_tools.step_verify(
        {"prev_smiles": "CC=O", "next_smiles": "CC(O)=NO", "reaction_type": "oxime_formation"},
        infer_rule=False,
    )
    assert ox_bad["passed"] is False and "FORMULA_RULE_MISMATCH" in ox_bad["failures"]


def test_step_verify_hcl_cycloaddition_and_aliases():
    # Hydroximoyl chloride -> nitrile oxide [3+2] (-HCl)
    hcl = p6c_tools.step_verify(
        {"prev_smiles": "ON=C(Cl)C1CCCCC1.C=CC(=O)OC", "next_smiles": "COC(=O)C1CC(C2CCCCC2)=NO1",
         "reaction_type": "Nitrile oxide [3+2] cycloaddition"},
        infer_rule=False,
    )
    assert hcl["passed"] is True
    assert hcl["layers"]["formula_rule"]["matched_subtag"] == "-HCl"

    # Hydroxylamine HCl salt + aldehyde/alkene -> in situ nitrone [3+2] (-HCl -H2O)
    hcl_h2o = p6c_tools.step_verify(
        {"prev_smiles": "C=CCCC=O.C[NH2+]O.[Cl-]", "next_smiles": "CN1OCC2CCC12",
         "reaction_type": "intramolecular_nitrone_cycloaddition"},
        infer_rule=False,
    )
    assert hcl_h2o["passed"] is True
    assert hcl_h2o["layers"]["formula_rule"]["matched_subtag"] == "-HCl-H2O"

    # Unambiguous cycloaddition/oxidation/reductive N-O aliases under infer_rule=False
    alias_cases = [
        ("C[N+]([O-])=C.C=C", "CN1OCCC1", "strain-promoted alkyne-nitrone [3+2] cycloaddition", "[3+2]"),
        ("C[N+]([O-])=C.C=C", "CN1OCCC1", "intramolecular_nitrone_cycloaddition", "[3+2]"),
        ("C=CCCC=NO", "C1=NOC2CCC12", "intramolecular nitrile oxide-alkene cycloaddition (INOAC)", "inoc"),
        ("CC(O)C", "CC(=O)C", "Swern oxidation", "oxidation"),
        ("C1ONCC1", "NCCCO", "Reductive N-O cleavage", "n_o_reduction"),
    ]
    for prev, nxt, rt, expected_rule in alias_cases:
        res = p6c_tools.step_verify({"prev_smiles": prev, "next_smiles": nxt, "reaction_type": rt}, infer_rule=False)
        assert res["passed"] is True, (rt, res)
        assert res["reaction_type_recognized"] == expected_rule


def test_step_verify_contextual_sanity_warnings_preserve_flags():
    # Legitimate intramolecular nitrile oxide macrocyclization: warn, don't hard-fail
    macro = p6c_tools.step_verify(
        {"prev_smiles": "C=CCCCCCCCC[N+](=O)[O-]", "next_smiles": "C1CCCC2=NOCC2CCC1",
         "reaction_type": "intramolecular_nitrile_oxide_cycloaddition"},
        infer_rule=False,
    )
    assert macro["layers"]["structure_sanity"]["passed"] is True
    assert macro["layers"]["structure_sanity"]["status"] == "pass_with_warning"
    assert "UNEXPECTED_MACROCYCLE" in macro["layers"]["structure_sanity"]["flags"]
    assert "UNEXPECTED_MACROCYCLE" in macro["warnings"]
    assert "UNEXPECTED_MACROCYCLE" not in macro["failures"]

    # Wittig olefination losing Ph3P=O aromatic rings: warn, don't hard-fail
    wittig = p6c_tools.step_verify(
        {"prev_smiles": "O=C1CCCO1.CCOC(=O)C=P(c1ccccc1)(c1ccccc1)c1ccccc1",
         "next_smiles": "CCOC(=O)/C=C/CCCO",
         "reaction_type": "Wittig olefination"},
        infer_rule=False,
    )
    assert wittig["layers"]["structure_sanity"]["passed"] is True
    assert wittig["layers"]["structure_sanity"]["status"] == "pass_with_warning"
    assert "AROMATIC_RING_LOST" in wittig["layers"]["structure_sanity"]["flags"]
    assert "AROMATIC_RING_LOST" in wittig["warnings"]
    assert "AROMATIC_RING_LOST" not in wittig["failures"]

    # TBDPS cleavage loses 2 phenyl rings legitimately -> warn, don't hard-fail
    tbdps = p6c_tools.step_verify(
        {"prev_smiles": "CCO[Si](c1ccccc1)(c1ccccc1)C(C)(C)C", "next_smiles": "CCO",
         "reaction_type": "desilylation"},
        infer_rule=False,
    )
    assert tbdps["layers"]["structure_sanity"]["passed"] is True
    assert "AROMATIC_RING_LOST" in tbdps["warnings"]

    # 1,5-cyclooctadiene (isolated non-conjugated C=C) -> warn; conjugated broken aryl stays hard-fail
    cod = p6c_tools.step_verify(
        {"prev_smiles": "C1=CCCC=CCC1", "next_smiles": "O[C@@H]1/C=C\\CC/C=C\\C1",
         "reaction_type": "allylic_oxidation"},
        infer_rule=False,
    )
    assert cod["layers"]["structure_sanity"]["passed"] is True
    assert "NONAROM_POLYENE_RING" in cod["warnings"]

    bad_polyene = p6c_tools.step_verify(
        {"prev_smiles": "C=CC=O", "next_smiles": "CC1=CC=CC=CC1O",
         "reaction_type": "cyclization"},
        infer_rule=False,
    )
    assert bad_polyene["layers"]["structure_sanity"]["passed"] is False
    assert "NONAROM_POLYENE_RING" in bad_polyene["failures"]

    # E/Z isomer pair intramolecular macrocyclization (same IK14) -> warn, keep flag
    ez_macro = p6c_tools.step_verify(
        {"prev_smiles": "C=CCCC1(O)CCC=C(C/C=N/O)C1(C)C.C=CCCC1(O)CCC=C(C/C=N\\O)C1(C)C",
         "next_smiles": "CC1(C)C2=CCCC1(O)CCC1CC(=NO1)C2",
         "reaction_type": "Nitrile oxide [3+2] cycloaddition"},
        infer_rule=False,
    )
    assert ez_macro["layers"]["structure_sanity"]["passed"] is True
    assert "UNEXPECTED_MACROCYCLE" in ez_macro["warnings"]

    # Feed mixture (alkene + unreactive saturated impurity) in oxidative cleavage -> warn, keep flag
    ox_mix = p6c_tools.step_verify(
        {"prev_smiles": "C=CCC1CN(S(=O)(=O)c2ccc(C)cc2)c2ccccc21.CCCC1CN(S(=O)(=O)c2ccc(C)cc2)c2ccccc21",
         "next_smiles": "Cc1ccc(S(=O)(=O)N2CC(CC=O)c3ccccc32)cc1",
         "reaction_type": "Oxidative cleavage"},
        infer_rule=False,
    )
    assert ox_mix["layers"]["structure_sanity"]["passed"] is True
    assert "AROMATIC_RING_LOST" in ox_mix["warnings"]

