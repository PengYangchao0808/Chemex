"""Tests for the P6 chemistry toolchain: formula_delta, bridge_check, abbreviation library and CLI wiring."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest
from rdkit import Chem
from rdkit.Chem import Descriptors

from chemex import hrms, p6_tools, tool_cli

ROOT = Path(__file__).resolve().parents[2]
W440_3OI = "CC1=C(C(=O)N2CCOC2=O)[C@@H](CC(C)(C)C)N(Cc2ccccc2)O1"


def _run(capsys, *argv):
    rc = tool_cli.main([str(a) for a in argv])
    captured = capsys.readouterr()
    lines = [ln for ln in captured.out.splitlines() if ln.strip()]
    assert len(lines) == 1, f"stdout must be one JSON object, got: {captured.out!r}"
    return rc, json.loads(lines[0])


def _write_json(tmp_path, name, payload):
    path = tmp_path / name
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _has_cjk(text):
    return bool(re.search(r"[\u4e00-\u9fff]", text))


# ---------------------------------------------------------------------------
# formula_delta: direction, mass, empty delta, HRMS fields, invalid inputs
# ---------------------------------------------------------------------------

def test_formula_delta_direction_mass_and_empty():
    out = p6_tools.formula_delta("C3H8O", "C2H6O")
    assert out["direction"] == "A-B"
    assert out["direction_label"] == "observed - candidate"
    assert out["a_label"] == "observed" and out["b_label"] == "candidate"
    assert out["observed_formula"] == "C3H8O" and out["candidate_formula"] == "C2H6O"
    assert out["delta"] == {"C": 1, "H": 2}
    assert out["delta_formula"] == "+C +H2"
    assert out["is_empty"] is False and out["formula_identical"] is False
    assert out["delta_abs_atoms"] == 3
    assert out["mass_delta_da"] == pytest.approx(14.01565, abs=1e-5)
    assert out["observed_exact_mass"] == pytest.approx(60.057515, abs=1e-5)
    assert out["candidate_exact_mass"] == pytest.approx(46.041865, abs=1e-5)
    assert out["a"] == {"label": "observed", "formula": "C3H8O", "counts": {"C": 3, "H": 8, "O": 1},
                        "exact_mass": out["observed_exact_mass"], "input": "C3H8O"}
    assert out["b"]["label"] == "candidate" and out["b"]["formula"] == "C2H6O"
    assert "METHYLENE_OR_METHYL" in out["hint_codes"]
    assert out["hints"] and "甲基" in "\n".join(out["hints"])
    assert out["caveat"]

    # Direction is explicit: reversing the arguments negates every delta.
    rev = p6_tools.formula_delta("C2H6O", "C3H8O")
    assert rev["delta"] == {"C": -1, "H": -2}
    assert rev["delta_formula"] == "-C -H2"
    assert rev["mass_delta_da"] == pytest.approx(-14.01565, abs=1e-5)
    assert rev["direction"] == "A-B"

    # +O mass delta and grouped delta formatting.
    ox = p6_tools.formula_delta("C10H20O3", "C10H20O2")
    assert ox["delta"] == {"O": 1} and ox["delta_formula"] == "+O"
    assert ox["mass_delta_da"] == pytest.approx(15.994915, abs=1e-5)

    # Empty delta: formula-identical inputs are handled explicitly.
    same = p6_tools.formula_delta("C2H6O", candidate_smiles="CCO")
    assert same["delta"] == {} and same["delta_formula"] == ""
    assert same["is_empty"] is True and same["formula_identical"] is True
    assert same["mass_delta_da"] == 0.0 and same["delta_abs_atoms"] == 0
    assert same["hint_codes"] == ["NO_ELEMENT_CHANGE"]
    assert "元素组成" in same["hints"][0]
    assert same["candidate_formula"] == "C2H6O"
    assert same["candidate_formula_source"] == "candidate_smiles"
    assert same["candidate_smiles_canonical"] == "CCO"
    assert same["a"]["input"] == "C2H6O"


def test_formula_delta_hrms_fields_and_invalid_inputs():
    out = p6_tools.formula_delta("C22H27O4N2", calc_formula="C20H27N2O4")
    assert out["observed_formula"] == "C22H27N2O4"
    assert out["candidate_formula"] == "C20H27N2O4"
    assert out["delta"] == {"C": 2} and out["delta_formula"] == "+C2"
    assert out["candidate_formula_source"] == "calc_formula"
    assert out["mass_delta_da"] == pytest.approx(24.0, abs=1e-6)

    # Direct HRMS result fields / positional result dict: observed_formula vs calc_formula.
    hrms_result = {
        "status": "MISMATCH", "formula_relation": "mismatch", "mass_match": True,
        "formula_match": False, "observed_formula": "C22H27O4N2",
        "calc_formula": "C20H27N2O4", "neutral_formula": "C20H26N2O4",
        "adduct": "[M+H]+", "delta_ppm": -0.372,
    }
    direct = p6_tools.formula_delta(hrms_result)
    assert direct["delta"] == {"C": 2}
    assert direct["candidate_formula_source"] == "hrms_result.calc_formula"
    assert direct["hrms_context"]["formula_relation"] == "mismatch"
    assert direct["hrms_context"]["neutral_formula"] == "C20H26N2O4"
    assert direct["hrms_context"]["adduct"] == "[M+H]+"
    assert "HRMS_FORMULA_MISMATCH" in direct["hint_codes"]
    assert any("HRMS 语境" in h for h in direct["hints"])

    # Charge annotations are ignored for element counts but surfaced as a warning.
    charged = p6_tools.formula_delta("C2H6O+", "C2H6O")
    assert charged["delta"] == {} and charged["is_empty"] is True
    assert any("电荷标注" in w for w in charged["warnings"])

    # Invalid formulas fail loudly with structured codes.
    with pytest.raises(p6_tools.P6ToolError) as exc:
        p6_tools.formula_delta("not_a_formula", "C2H6O")
    assert exc.value.code == "INVALID_FORMULA"
    with pytest.raises(p6_tools.P6ToolError) as exc:
        p6_tools.formula_delta("C2H6O", "Xx2")
    assert exc.value.code == "INVALID_FORMULA"
    with pytest.raises(p6_tools.P6ToolError) as exc:
        p6_tools.formula_delta("C2H6O", "C0H4")
    assert exc.value.code == "INVALID_FORMULA"
    with pytest.raises(p6_tools.P6ToolError) as exc:
        p6_tools.formula_delta(candidate_formula="C2H6O")
    assert exc.value.code == "BAD_ARGS"
    with pytest.raises(p6_tools.P6ToolError) as exc:
        p6_tools.formula_delta(observed_formula="C2H6O")
    assert exc.value.code == "BAD_ARGS"
    with pytest.raises(p6_tools.P6ToolError) as exc:
        p6_tools.formula_delta("C2H6O", candidate_smiles="not_a_smiles")
    assert exc.value.code == "INVALID_SMILES"
    with pytest.raises(p6_tools.P6ToolError) as exc:
        p6_tools.formula_delta("C2H6O", candidate_smiles="CCO[*]")
    assert exc.value.code == "INVALID_SMILES"


# ---------------------------------------------------------------------------
# formula_delta: chemistry hints
# ---------------------------------------------------------------------------

def test_formula_delta_hints_common_patterns():
    cases = [
        ("C10H20O3", "C10H20O2", "OXIDATION_OR_HYDROXYLATION", ["氧化", "羟基化"]),
        ("C10H18O2", "C10H20O2", "UNSATURATION", ["不饱和度", "成环", "双键"]),
        ("C10H22O2", "C10H20O2", "HYDROGENATION", ["加氢", "还原"]),
        ("C12H24O2", "C10H20O2", "ETHYL_OR_ETHYLENE", ["乙基"]),
        ("C11H22O2", "C10H20O2", "METHYLENE_OR_METHYL", ["甲基"]),
        ("C10H22O3", "C10H20O2", "HYDRATION", ["水合"]),
        ("C10H18O1", "C10H20O2", "DEHYDRATION", ["脱水"]),
        ("C11H20O4", "C10H20O2", "CARBOXYLATION", ["羧化"]),
        ("C10H20O2", "C11H20O4", "DECARBOXYLATION", ["脱羧"]),
        ("C11H20O2", "C10H20O2", "CARBON_INSERTION", ["碳插入"]),
        ("C10H18O3", "C10H20O2", "CARBONYL_OXIDATION", ["羰基", "醇"]),
    ]
    for observed, candidate, code, words in cases:
        out = p6_tools.formula_delta(observed_formula=observed, candidate_formula=candidate)
        assert code in out["hint_codes"], (observed, candidate, out["hint_codes"])
        text = "\n".join(out["hints"])
        for word in words:
            assert word in text, (code, word, text)
        assert out["hints"] and all(_has_cjk(h) for h in out["hints"])


def test_formula_delta_protecting_group_and_halogen_hints():
    boc_add = p6_tools.formula_delta("C15H28O4", "C10H20O2")
    text = "\n".join(boc_add["hints"])
    assert boc_add["delta"] == {"C": 5, "H": 8, "O": 2}
    assert "ABBREV_GROUP_ADDITION" in boc_add["hint_codes"]
    assert "Boc" in text and "保护基" in text and "C5H8O2" in text
    assert "OTHP" in text and "OPiv" in text  # same net formula; ambiguity is surfaced

    boc_loss = p6_tools.formula_delta("C10H20O2", "C15H28O4")
    text = "\n".join(boc_loss["hints"])
    assert "ABBREV_GROUP_LOSS" in boc_loss["hint_codes"]
    assert "Boc" in text and "脱保护" in text and "C5H8O2" in text

    tbs = p6_tools.formula_delta("C16H34O2Si", "C10H20O2")
    text = "\n".join(tbs["hints"])
    assert "ABBREV_GROUP_ADDITION" in tbs["hint_codes"]
    assert "TBS" in text and "TES" in text and "保护基" in text

    ac = p6_tools.formula_delta("C12H22O3", "C10H20O2")
    assert "Ac" in "\n".join(ac["hints"]) and "保护基" in "\n".join(ac["hints"])
    cbz = p6_tools.formula_delta("C18H26O4", "C10H20O2")
    assert "Cbz" in "\n".join(cbz["hints"]) and "保护基" in "\n".join(cbz["hints"])

    # Halogenation, hydrohalogenation, exchange and dihalogenation.
    cl = p6_tools.formula_delta("C10H19ClO2", "C10H20O2")
    assert cl["delta"] == {"H": -1, "Cl": 1}
    assert "HALOGENATION" in cl["hint_codes"]
    assert "氯代" in "\n".join(cl["hints"]) and "C–H→C–Cl" in "\n".join(cl["hints"])

    hcl = p6_tools.formula_delta("C10H21ClO2", "C10H20O2")
    assert "HYDROHALOGENATION" in hcl["hint_codes"]
    assert "HCl" in "\n".join(hcl["hints"]) and "氯化氢" in "\n".join(hcl["hints"])

    exchange = p6_tools.formula_delta("C10H19BrO2", "C10H19ClO2")
    assert exchange["delta"] == {"Cl": -1, "Br": 1}
    assert "HALOGEN_EXCHANGE" in exchange["hint_codes"]
    text = "\n".join(exchange["hints"])
    assert "卤素交换" in text and "Cl→Br" in text

    di = p6_tools.formula_delta("C10H18Cl2O2", "C10H20O2")
    assert di["delta"] == {"H": -2, "Cl": 2}
    assert "DIHALOGENATION" in di["hint_codes"]
    assert "二氯代" in "\n".join(di["hints"])

    # Unknown / metal-containing deltas still get a readable hint.
    weird = p6_tools.formula_delta("C10H20O2P", "C10H20O2")
    assert "PHOSPHORUS_CHANGE" in weird["hint_codes"]
    assert all(_has_cjk(h) for h in weird["hints"])


# ---------------------------------------------------------------------------
# bridge_check: closure, tetrahedral CIP, E/Z, unspecified stereo
# ---------------------------------------------------------------------------

def test_bridge_check_closed_and_tetrahedral_stereo():
    closed = p6_tools.bridge_check("C[C@H](O)Cl", "C[C@H](O)Cl")
    assert closed["verdict"] == "CLOSED"
    assert closed["closed"] is True
    assert closed["canonical_match"] is True and closed["connectivity_match"] is True and closed["stereo_match"] is True
    assert closed["stereo_differences"] == [] and closed["warnings"] == []
    for side_name in ("candidate", "target"):
        side = closed[side_name]
        assert side["valid"] is True
        assert side["canonical_smiles"] == "C[C@H](O)Cl"
        assert side["connectivity_smiles"] == "CC(O)Cl"
        assert side["formula"] == "C2H5ClO"
        assert side["exact_mass"] == pytest.approx(80.002892, abs=1e-6)
        assert side["formal_charge"] == 0
        center = side["tetrahedral_centers"][0]
        assert center["atom_index"] == 1 and center["cip"] == "R" and center["specified"] is True
    assert closed["stereo_summary"]["difference_count"] == 0

    # Different atom ordering, same absolute stereochemistry -> still CLOSED.
    alt = p6_tools.bridge_check("C[C@H](O)Cl", "O[C@@H](C)Cl")
    assert alt["verdict"] == "CLOSED" and alt["canonical_match"] is True

    # R vs S: same connectivity, inverted tetrahedral centre.
    bad = p6_tools.bridge_check("C[C@H](O)Cl", "C[C@@H](O)Cl")
    assert bad["verdict"] == "STEREO_MISMATCH"
    assert bad["closed"] is False
    assert bad["canonical_match"] is False
    assert bad["connectivity_match"] is True
    assert bad["stereo_match"] is False
    assert bad["candidate"]["canonical_smiles"] == "C[C@H](O)Cl"
    assert bad["target"]["canonical_smiles"] == "C[C@@H](O)Cl"
    assert bad["candidate"]["connectivity_smiles"] == bad["target"]["connectivity_smiles"] == "CC(O)Cl"
    assert len(bad["stereo_differences"]) == 1
    diff = bad["stereo_differences"][0]
    assert diff["type"] == "tetrahedral"
    assert diff["candidate_atom_index"] == diff["target_atom_index"] == 1
    assert diff["candidate_cip"] == "R" and diff["target_cip"] == "S"
    assert diff["candidate_specified"] is True and diff["target_specified"] is True
    assert diff["status"] == "both_specified_different"
    assert diff["change"] == "R -> S"
    assert "CIP" in diff["description"]
    assert bad["stereo_summary"]["tetrahedral_difference_count"] == 1
    assert bad["warnings"] == []

    # One side leaves the centre unspecified: must be reported, not ignored.
    unspecified = p6_tools.bridge_check("C[C@H](O)Cl", "CC(O)Cl")
    assert unspecified["verdict"] == "STEREO_MISMATCH"
    diff = unspecified["stereo_differences"][0]
    assert diff["type"] == "tetrahedral"
    assert diff["candidate_cip"] == "R" and diff["target_cip"] is None
    assert diff["candidate_specified"] is True and diff["target_specified"] is False
    assert diff["status"] == "candidate_specified_target_unspecified"
    assert diff["change"] == "R -> unspecified"
    assert "未指定手性" in diff["description"]
    assert unspecified["target"]["unspecified_tetrahedral_centers"] == [1]
    assert unspecified["target"]["tetrahedral_centers"][0]["cip"] is None
    assert unspecified["target"]["tetrahedral_centers"][0]["specified"] is False
    assert any("未指定手性" in w for w in unspecified["warnings"])

    # Both sides unspecified and identical: CLOSED but the unspecified centre is surfaced.
    both_unspecified = p6_tools.bridge_check("CC(O)Cl", "CC(O)Cl")
    assert both_unspecified["verdict"] == "CLOSED" and both_unspecified["closed"] is True
    assert both_unspecified["stereo_differences"] == []
    assert both_unspecified["unspecified_stereo"]["candidate_tetrahedral_centers"] == [1]
    assert both_unspecified["unspecified_stereo"]["target_tetrahedral_centers"] == [1]
    assert both_unspecified["candidate"]["tetrahedral_centers"][0]["cip"] is None
    assert any("未指定手性" in w for w in both_unspecified["warnings"])

    # Reverse direction: unspecified -> specified is also a reported difference.
    rev = p6_tools.bridge_check("CC(O)Cl", "C[C@H](O)Cl")
    assert rev["verdict"] == "STEREO_MISMATCH"
    diff = rev["stereo_differences"][0]
    assert diff["candidate_cip"] is None and diff["target_cip"] == "R"
    assert diff["candidate_specified"] is False and diff["target_specified"] is True
    assert diff["status"] == "candidate_unspecified_target_specified"
    assert "未指定手性" in diff["description"]

    # Two defined centres with one inversion: exactly one paired difference.
    multi = p6_tools.bridge_check("C[C@H](O)[C@@H](N)Cl", "C[C@H](O)[C@H](N)Cl")
    assert multi["verdict"] == "STEREO_MISMATCH" and multi["connectivity_match"] is True
    assert len(multi["stereo_differences"]) == 1
    diff = multi["stereo_differences"][0]
    assert diff["type"] == "tetrahedral"
    assert {diff["candidate_cip"], diff["target_cip"]} == {"R", "S"}
    assert diff["candidate_specified"] and diff["target_specified"]


def test_bridge_check_double_bond_and_constitution():
    # E vs Z.
    ez = p6_tools.bridge_check("F/C=C/F", "F/C=C\\F")
    assert ez["verdict"] == "STEREO_MISMATCH"
    assert ez["closed"] is False and ez["canonical_match"] is False
    assert ez["connectivity_match"] is True and ez["stereo_match"] is False
    assert ez["candidate"]["formula"] == "C2H2F2"
    assert ez["candidate"]["exact_mass"] == pytest.approx(64.012456, abs=1e-6)
    assert ez["candidate"]["double_bonds"][0]["cip"] == "E"
    assert ez["candidate"]["double_bonds"][0]["descriptor"] == "Bond_Trans"
    assert ez["target"]["double_bonds"][0]["cip"] == "Z"
    assert len(ez["stereo_differences"]) == 1
    diff = ez["stereo_differences"][0]
    assert diff["type"] == "double_bond"
    assert diff["candidate_cip"] == "E" and diff["target_cip"] == "Z"
    assert diff["candidate_specified"] is True and diff["target_specified"] is True
    assert diff["status"] == "both_specified_different"
    assert diff["change"] == "E -> Z"
    assert diff["candidate_atoms"] == diff["target_atoms"] == [1, 2]
    assert diff["candidate_bond_index"] == diff["target_bond_index"] == 1
    assert ez["stereo_summary"]["double_bond_difference_count"] == 1

    # E vs unspecified double bond.
    uns = p6_tools.bridge_check("F/C=C/F", "FC=CF")
    assert uns["verdict"] == "STEREO_MISMATCH"
    diff = uns["stereo_differences"][0]
    assert diff["type"] == "double_bond"
    assert diff["candidate_cip"] == "E" and diff["target_cip"] is None
    assert diff["candidate_specified"] is True and diff["target_specified"] is False
    assert diff["status"] == "candidate_specified_target_unspecified"
    assert "未指定 E/Z" in diff["description"]
    assert uns["target"]["unspecified_double_bonds"] == [1]
    assert uns["target"]["double_bonds"][0]["cip"] is None
    assert any("未指定手性" in w for w in uns["warnings"])

    # Both unspecified double bonds -> CLOSED with an explicit warning.
    same_uns = p6_tools.bridge_check("FC=CF", "FC=CF")
    assert same_uns["verdict"] == "CLOSED" and same_uns["closed"] is True
    assert same_uns["stereo_differences"] == []
    assert same_uns["unspecified_stereo"]["candidate_double_bonds"] == [1]
    assert same_uns["candidate"]["double_bonds"][0]["specified"] is False
    assert any("未指定手性" in w for w in same_uns["warnings"])

    # Same formula but different connectivity -> constitution mismatch.
    const = p6_tools.bridge_check("CCO", "COC")
    assert const["verdict"] == "CONSTITUTION_MISMATCH"
    assert const["closed"] is False and const["canonical_match"] is False
    assert const["connectivity_match"] is False and const["stereo_match"] is False
    assert const["stereo_differences"] == []
    assert const["candidate"]["formula"] == const["target"]["formula"] == "C2H6O"
    assert const["candidate"]["canonical_smiles"] == "CCO"
    assert const["target"]["canonical_smiles"] == "COC"
    assert any("connectivity differs" in w for w in const["warnings"])


def test_bridge_check_invalid_inputs_return_invalid_verdict():
    bad_target = p6_tools.bridge_check("CCO", "not_a_smiles")
    assert bad_target["verdict"] == "INVALID"
    assert bad_target["closed"] is False
    assert bad_target["canonical_match"] is False
    assert bad_target["connectivity_match"] is False
    assert bad_target["stereo_match"] is False
    assert bad_target["stereo_differences"] == []
    assert bad_target["candidate"]["valid"] is True
    assert bad_target["candidate"]["formula"] == "C2H6O"
    assert bad_target["target"]["valid"] is False
    assert bad_target["target"]["canonical_smiles"] is None
    assert bad_target["target"]["formula"] is None
    assert bad_target["errors"] and bad_target["errors"][0].startswith("target:")

    bad_candidate = p6_tools.bridge_check("not_a_smiles", "CCO")
    assert bad_candidate["verdict"] == "INVALID"
    assert bad_candidate["candidate"]["valid"] is False
    assert bad_candidate["target"]["valid"] is True
    assert bad_candidate["errors"][0].startswith("candidate:")
    assert bad_candidate["stereo_differences"] == []

    both_bad = p6_tools.bridge_check("", "bad[smiles")
    assert both_bad["verdict"] == "INVALID"
    assert len(both_bad["errors"]) == 2

    dummy = p6_tools.bridge_check("CCO", "CCO[*]")
    assert dummy["verdict"] == "INVALID"
    assert dummy["target"]["valid"] is False
    assert "dummy" in dummy["target"]["error"]

    missing = p6_tools.bridge_check(None, "CCO")
    assert missing["verdict"] == "INVALID"
    assert missing["candidate"]["valid"] is False


# ---------------------------------------------------------------------------
# abbreviation library
# ---------------------------------------------------------------------------

REQUIRED_ABBREVS = {
    "TBS", "TIPS", "TES", "TBDPS", "Boc", "Cbz", "Fmoc", "PMB", "PMP", "MOM",
    "SEM", "Tf", "Ts", "Ms", "Bpin", "Bt", "Ac", "Bn", "Alloc", "THP", "Troc",
}


def test_abbrev_library_structure_and_key_fragments():
    lib = p6_tools.ORGANIC_ABBREV_LIBRARY
    assert isinstance(lib, list) and len(lib) >= 25
    names = [e["name"] for e in lib]
    assert len(names) == len(set(names))
    assert REQUIRED_ABBREVS <= set(names)

    concrete = 0
    context_only = []
    for e in lib:
        for key in ("name", "expansion", "name_zh", "fragment", "category", "aliases", "notes",
                    "needs_context", "formula", "net_addition", "net_addition_formula",
                    "attachment_atom", "smiles", "abbrev"):
            assert key in e, (e["name"], key)
        assert isinstance(e["aliases"], list) and e["aliases"]
        assert e["notes"] and e["category"] and e["expansion"]
        assert isinstance(e["needs_context"], bool)
        if e["needs_context"]:
            context_only.append(e["name"])
            assert e["fragment"] is None and e["smiles"] is None
            assert e["formula"] is None and e["net_addition"] is None and e["abbrev"] is None
            assert e["attachment_atom"] is None
            continue
        concrete += 1
        assert e["fragment"] and e["smiles"] == e["fragment"]
        assert e["abbrev"] == f"{e['name']}={e['fragment']}"
        mol = Chem.MolFromSmiles(e["fragment"])
        assert mol is not None, e["name"]
        dummies = [a for a in mol.GetAtoms() if a.GetAtomicNum() == 0]
        assert len(dummies) == 1, e["name"]
        assert dummies[0].GetDegree() == 1, e["name"]
        attachment = dummies[0].GetNeighbors()[0]
        assert attachment.GetSymbol() == e["attachment_atom"], e["name"]
        counts = Counter(a.GetSymbol() for a in Chem.AddHs(Chem.Mol(mol)).GetAtoms() if a.GetAtomicNum() != 0)
        assert e["formula"] == hrms._hill_formula(counts), e["name"]
        net = dict(counts)
        net["H"] = net.get("H", 0) - 1
        net = {k: v for k, v in net.items() if v}
        assert e["net_addition"] == net, e["name"]
        assert e["net_addition_formula"]
    assert concrete >= 25
    assert "Ns" in context_only and "PG" in context_only
    ns_entry = p6_tools.lookup_abbrev("Ns")
    assert ns_entry["needs_context"] is True and ns_entry["fragment"] is None
    assert p6_tools.lookup_abbrev("o-Ns")["fragment"] != p6_tools.lookup_abbrev("p-Ns")["fragment"]

    # Key fragments requested by the task, with the correct attachment atom.
    tbs = p6_tools.lookup_abbrev("TBS")
    assert tbs["fragment"] == "*[Si](C)(C)C(C)(C)C"
    assert tbs["attachment_atom"] == "Si"
    assert tbs["formula"] == "C6H15Si" and tbs["net_addition_formula"] == "C6H14Si"
    assert "tert-butyldimethylsilyl" in tbs["expansion"]
    assert "TBDMS" in tbs["aliases"]
    tips = p6_tools.lookup_abbrev("TIPS")
    assert tips["fragment"] == "*[Si](C(C)C)(C(C)C)C(C)C"
    assert tips["attachment_atom"] == "Si" and tips["net_addition_formula"] == "C9H20Si"
    assert p6_tools.lookup_abbrev("TBS")["fragment"] != p6_tools.lookup_abbrev("TES")["fragment"]
    assert p6_tools.lookup_abbrev("TBDPS")["attachment_atom"] == "Si"

    assert p6_tools.lookup_abbrev("Boc")["fragment"] == "*C(=O)OC(C)(C)C"
    assert p6_tools.lookup_abbrev("Boc")["attachment_atom"] == "C"
    assert p6_tools.lookup_abbrev("Boc")["net_addition_formula"] == "C5H8O2"
    assert p6_tools.lookup_abbrev("Cbz")["net_addition_formula"] == "C8H6O2"
    assert p6_tools.lookup_abbrev("Fmoc")["net_addition_formula"] == "C15H10O2"
    assert p6_tools.lookup_abbrev("PMB")["net_addition_formula"] == "C8H8O"
    assert p6_tools.lookup_abbrev("PMP")["net_addition_formula"] == "C7H6O"
    assert p6_tools.lookup_abbrev("MOM")["net_addition_formula"] == "C2H4O"
    assert p6_tools.lookup_abbrev("SEM")["net_addition_formula"] == "C6H14OSi"
    assert p6_tools.lookup_abbrev("Tf")["net_addition_formula"] == "CF3O2S -H"
    assert p6_tools.lookup_abbrev("Tf")["attachment_atom"] == "S"
    assert p6_tools.lookup_abbrev("Ts")["net_addition_formula"] == "C7H6O2S"
    assert p6_tools.lookup_abbrev("Ms")["net_addition_formula"] == "CH2O2S"
    assert p6_tools.lookup_abbrev("Bpin")["attachment_atom"] == "B"
    assert p6_tools.lookup_abbrev("Bpin")["net_addition_formula"] == "C6H11BO2"
    assert p6_tools.lookup_abbrev("Bt")["attachment_atom"] == "N"
    assert p6_tools.lookup_abbrev("Bt")["fragment"] == "*n1nnc2ccccc12"
    assert p6_tools.lookup_abbrev("Bt")["net_addition_formula"] == "C6H3N3"
    assert p6_tools.lookup_abbrev("Ac")["net_addition_formula"] == "C2H2O"
    assert p6_tools.lookup_abbrev("Bn")["net_addition_formula"] == "C7H6"
    assert p6_tools.lookup_abbrev("Alloc")["net_addition_formula"] == "C4H4O2"
    assert p6_tools.lookup_abbrev("Troc")["net_addition_formula"] == "C3HCl3O2"
    assert p6_tools.lookup_abbrev("OAc")["attachment_atom"] == "O"
    assert p6_tools.lookup_abbrev("OTBS")["attachment_atom"] == "O"

    # THP must be the 2-tetrahydropyranyl ring: dummy -> C2, ring contains O.
    thp = p6_tools.lookup_abbrev("THP")
    assert thp["fragment"] == "*C1CCCCO1"
    assert thp["attachment_atom"] == "C" and thp["formula"] == "C5H9O"
    assert thp["net_addition_formula"] == "C5H8O" and thp["needs_context"] is False
    tmol = Chem.MolFromSmiles(thp["fragment"])
    tdummy = [a for a in tmol.GetAtoms() if a.GetAtomicNum() == 0][0]
    tcarbon = tdummy.GetNeighbors()[0]
    assert tcarbon.GetSymbol() == "C"
    assert tmol.GetRingInfo().IsAtomInRingOfSize(tcarbon.GetIdx(), 6)
    assert any(nb.GetSymbol() == "O" and tmol.GetBondBetweenAtoms(tcarbon.GetIdx(), nb.GetIdx()) is not None
               for nb in tcarbon.GetNeighbors())
    assert "2-四氢吡喃基" in thp["notes"] and "手性" in thp["notes"]


def test_abbrev_library_lookup_list_and_context():
    lib = p6_tools.ORGANIC_ABBREV_LIBRARY
    assert p6_tools.lookup_abbrev("tbs")["name"] == "TBS"
    assert p6_tools.lookup_abbrev("TBDMS")["name"] == "TBS"
    assert p6_tools.lookup_abbrev("TBSO")["name"] == "OTBS"
    assert p6_tools.lookup_abbrev("Z")["name"] == "Cbz"
    assert p6_tools.lookup_abbrev("Tos")["name"] == "Ts"
    assert p6_tools.lookup_abbrev("t-Bu")["name"] == "tBu"
    assert p6_tools.lookup_abbrev("nope") is None
    assert p6_tools.lookup_abbrev("") is None
    assert p6_tools.lookup_abbrev(None) is None

    assert p6_tools.abbrev_spec("TBS") == "TBS=*[Si](C)(C)C(C)(C)C"
    assert p6_tools.abbrev_spec("TBDMS") == "TBS=*[Si](C)(C)C(C)(C)C"
    assert p6_tools.abbrev_spec("Ns") is None
    assert p6_tools.abbrev_spec("PG") is None
    specs = p6_tools.abbrev_specs()
    assert len(specs) == sum(1 for e in lib if e["fragment"] and not e["needs_context"])
    assert all(s.split("=", 1)[1].startswith("*") for s in specs)
    assert p6_tools.abbrev_specs(["TBS", "Ns", "Boc"]) == [p6_tools.abbrev_spec("TBS"), p6_tools.abbrev_spec("Boc")]

    everything = p6_tools.list_abbrevs()
    assert len(everything) == len(lib)
    assert everything[0] is not lib[0] and everything[0] == lib[0]
    everything[0]["name"] = "MUTATED"
    assert lib[0]["name"] != "MUTATED"

    tbs_names = [e["name"] for e in p6_tools.list_abbrevs("TBS")]
    assert "TBS" in tbs_names and "OTBS" in tbs_names and "PG" not in tbs_names
    assert [e["name"] for e in p6_tools.list_abbrevs(category="boronate")] == ["Bpin"]
    assert len(p6_tools.list_abbrevs(include_context=False)) == sum(1 for e in lib if not e["needs_context"])
    assert p6_tools.list_abbrevs("no-such-abbrev-xyz") == []
    protecting = {e["name"] for e in p6_tools.list_abbrevs("保护基")}
    assert {"TBS", "Boc", "Ac", "THP", "PG"} <= protecting
    assert p6_tools.lookup_abbreviation is p6_tools.lookup_abbrev
    assert p6_tools.list_abbreviations is p6_tools.list_abbrevs


# ---------------------------------------------------------------------------
# CLI: formula-delta, bridge-check, abbrev-library
# ---------------------------------------------------------------------------

def test_cli_formula_delta_single_and_batch(capsys, tmp_path):
    rc, out = _run(capsys, "formula-delta", "--observed-formula", "C3H8O", "--candidate-formula", "C2H6O")
    assert rc == 0 and out["delta"] == {"C": 1, "H": 2} and out["delta_formula"] == "+C +H2"
    assert out["direction"] == "A-B"
    assert out["mass_delta_da"] == pytest.approx(14.01565, abs=1e-5)
    assert "METHYLENE_OR_METHYL" in out["hint_codes"]

    rc, out = _run(capsys, "formula-delta", "--observed-formula", "C2H6O", "--smiles", "CCO")
    assert rc == 0 and out["is_empty"] is True and out["delta"] == {}
    assert out["candidate_formula"] == "C2H6O" and out["candidate_formula_source"] == "smiles"
    assert out["candidate_smiles_canonical"] == "CCO"

    rc, out = _run(capsys, "formula-delta", "--observed-formula", "C22H27O4N2", "--calc-formula", "C20H27N2O4")
    assert rc == 0 and out["delta"] == {"C": 2} and out["delta_formula"] == "+C2"

    rc, err = _run(capsys, "formula-delta", "--observed-formula", "not_a_formula", "--candidate-formula", "C2H6O")
    assert rc == 1 and err["error_code"] == "INVALID_FORMULA"
    rc, err = _run(capsys, "formula-delta", "--observed-formula", "C2H6O")
    assert rc == 1 and err["error_code"] == "BAD_ARGS"
    rc, err = _run(capsys, "formula-delta", "--candidate-formula", "C2H6O")
    assert rc == 1 and err["error_code"] == "BAD_ARGS"
    rc, err = _run(capsys, "formula-delta", "--observed-formula", "C2H6O", "--smiles", "not_a_smiles")
    assert rc == 1 and err["error_code"] == "INVALID_SMILES"

    items = [
        {"id": "formula", "observed_formula": "C3H8O", "candidate_formula": "C2H6O"},
        {"id": "smiles", "observed_formula": "C2H6O", "smiles": "CCO"},
        {"id": "hrms", "observed_formula": "C22H27O4N2", "calc_formula": "C20H27N2O4",
         "status": "MISMATCH", "formula_relation": "mismatch", "mass_match": True},
        {"id": "nested", "hrms_result": {"observed_formula": "C3H8O", "calc_formula": "C2H6O"}},
        {"id": "bad_formula", "observed_formula": "C2H6O(", "candidate_formula": "C2H6O"},
        {"id": "bad_smiles", "observed_formula": "C2H6O", "smiles": "not_a_smiles"},
        {"id": "missing", "candidate_formula": "C2H6O"},
        "not-an-object",
    ]
    batch_file = _write_json(tmp_path, "formula_delta_batch.json", {"items": items})
    rc, batch = _run(capsys, "formula-delta", "--batch", batch_file)
    assert rc == 0 and batch["batch"] is True
    assert (batch["total"], batch["succeeded"], batch["failed"]) == (8, 4, 4)
    assert [r["index"] for r in batch["results"]] == list(range(8))
    r = batch["results"]
    assert r[0]["id"] == "formula" and r[0]["ok"] is True and r[0]["data"]["delta"] == {"C": 1, "H": 2}
    assert r[1]["ok"] is True and r[1]["data"]["is_empty"] is True and r[1]["data"]["candidate_formula_source"] == "smiles"
    assert r[2]["ok"] is True and r[2]["data"]["delta"] == {"C": 2}
    assert r[2]["data"]["hrms_context"]["formula_relation"] == "mismatch"
    assert "HRMS_FORMULA_MISMATCH" in r[2]["data"]["hint_codes"]
    assert r[3]["ok"] is True and r[3]["data"]["delta"] == {"C": 1, "H": 2}
    assert r[3]["data"]["candidate_formula_source"] == "hrms_result.calc_formula"
    assert r[4]["ok"] is False and r[4]["error_code"] == "INVALID_FORMULA"
    assert r[5]["ok"] is False and r[5]["error_code"] == "INVALID_SMILES"
    assert r[6]["ok"] is False and r[6]["error_code"] == "BAD_ARGS"
    assert r[7]["ok"] is False and r[7]["error_code"] == "INVALID_BATCH_ITEM"

    rc, missing = _run(capsys, "formula-delta", "--batch", tmp_path / "missing.json")
    assert rc == 1 and missing["error_code"] == "BATCH_NOT_FOUND"
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not json", encoding="utf-8")
    rc, malformed = _run(capsys, "formula-delta", "--batch", bad_json)
    assert rc == 1 and malformed["error_code"] == "INVALID_BATCH_JSON"


def test_cli_bridge_check_single_and_batch(capsys, tmp_path):
    rc, out = _run(capsys, "bridge-check", "--candidate", "C[C@H](O)Cl", "--target", "C[C@H](O)Cl")
    assert rc == 0 and out["verdict"] == "CLOSED" and out["closed"] is True

    rc, out = _run(capsys, "bridge-check", "--candidate", "C[C@H](O)Cl", "--target", "C[C@@H](O)Cl")
    assert rc == 0 and out["verdict"] == "STEREO_MISMATCH"
    assert out["stereo_differences"][0]["change"] == "R -> S"

    rc, out = _run(capsys, "bridge-check", "--candidate", "bad_smiles", "--target", "CCO")
    assert rc == 0 and out["verdict"] == "INVALID" and out["closed"] is False
    assert out["errors"]

    rc, err = _run(capsys, "bridge-check", "--candidate", "CCO")
    assert rc == 1 and err["error_code"] == "BAD_ARGS"

    items = [
        {"id": "closed", "candidate": "C[C@H](O)Cl", "target": "C[C@H](O)Cl"},
        {"id": "object_smiles", "candidate": {"smiles": "C[C@H](O)Cl"}, "target": {"smiles": "C[C@@H](O)Cl"}},
        {"id": "smiles_field", "smiles": "CCO", "target_smiles": "COC"},
        {"id": "invalid", "candidate": "bad_smiles", "target": "CCO"},
        {"id": "missing_target", "candidate": "CCO"},
        "not-an-object",
    ]
    batch_file = _write_json(tmp_path, "bridge_batch.json", items)
    rc, batch = _run(capsys, "bridge-check", "--batch", batch_file)
    assert rc == 0 and batch["batch"] is True
    assert (batch["total"], batch["succeeded"], batch["failed"]) == (6, 4, 2)
    assert [r["index"] for r in batch["results"]] == list(range(6))
    r = batch["results"]
    assert r[0]["ok"] is True and r[0]["id"] == "closed" and r[0]["data"]["verdict"] == "CLOSED"
    assert r[1]["ok"] is True and r[1]["id"] == "object_smiles"
    assert r[1]["data"]["verdict"] == "STEREO_MISMATCH"
    assert r[1]["data"]["stereo_differences"][0]["change"] == "R -> S"
    assert r[2]["ok"] is True and r[2]["id"] == "smiles_field"
    assert r[2]["data"]["verdict"] == "CONSTITUTION_MISMATCH"
    assert r[2]["data"]["candidate"]["formula"] == r[2]["data"]["target"]["formula"] == "C2H6O"
    assert r[3]["ok"] is True and r[3]["data"]["verdict"] == "INVALID"
    assert r[4]["ok"] is False and r[4]["error_code"] == "BAD_ARGS"
    assert r[5]["ok"] is False and r[5]["error_code"] == "INVALID_BATCH_ITEM"


def test_cli_abbrev_library_and_verify_chem_integration(capsys):
    lib = p6_tools.ORGANIC_ABBREV_LIBRARY
    rc, out = _run(capsys, "abbrev-library")
    assert rc == 0 and out["format"] == "json"
    assert out["count"] == out["total"] == len(lib) == len(out["entries"])
    assert out["concrete_total"] == sum(1 for e in lib if e["fragment"])
    assert out["context_only_total"] == 2
    tbs = next(e for e in out["entries"] if e["name"] == "TBS")
    assert tbs["fragment"] == "*[Si](C)(C)C(C)(C)C" and tbs["attachment_atom"] == "Si"
    assert tbs["abbrev"] == "TBS=*[Si](C)(C)C(C)(C)C"

    rc, q = _run(capsys, "abbrev-library", "--query", "TBS")
    assert rc == 0 and q["query"] == "TBS" and q["count"] == len(q["entries"]) < q["total"]
    q_names = [e["name"] for e in q["entries"]]
    assert "TBS" in q_names and "OTBS" in q_names and "PG" not in q_names

    rc, compact = _run(capsys, "abbrev-library", "--query", "TBS", "--format", "compact")
    assert rc == 0 and compact["format"] == "compact" and compact["entries"]
    assert all("notes" not in e and "formula" not in e for e in compact["entries"])
    assert all("name" in e and "fragment" in e for e in compact["entries"])

    rc, none = _run(capsys, "abbrev-library", "--query", "zzz_no_such_abbrev")
    assert rc == 0 and none["count"] == 0 and none["entries"] == []
    rc, bad = _run(capsys, "abbrev-library", "--format", "xml")
    assert rc == 1 and bad["error_code"] == "BAD_ARGS"

    # Library specs drive verify-chem abbreviation expansion (TBS ether).
    spec = p6_tools.abbrev_spec("TBS")
    rc, verified = _run(capsys, "verify-chem", "--smiles", "CCO[TBS]", "--abbrev", spec)
    assert rc == 0 and verified["valid"] is True and verified["has_dummy"] is False
    assert verified["abbreviations_applied"] == 1
    expected = Chem.MolFromSmiles("CCO[Si](C)(C)C(C)(C)C")
    assert verified["canonical_smiles"] == Chem.MolToSmiles(expected)
    assert verified["formula"] == "C8H20OSi"
    assert verified["exact_mass"] == pytest.approx(round(float(Descriptors.ExactMolWt(expected)), 6), abs=1e-5)

    # THP fragment attaches through the 2-position ring carbon and includes ring O.
    rc, thp = _run(capsys, "verify-chem", "--smiles", "CCO[THP]", "--abbrev", p6_tools.abbrev_spec("THP"))
    assert rc == 0 and thp["valid"] is True and thp["has_dummy"] is False
    assert thp["formula"] == "C7H14O2"
    assert thp["canonical_smiles"] == Chem.MolToSmiles(Chem.MolFromSmiles("CCOC1CCCCO1"))


# ---------------------------------------------------------------------------
# check-hrms: additive formula_delta field, cache compatibility, MATCH unchanged
# ---------------------------------------------------------------------------

def test_check_hrms_formula_delta_on_mismatch_and_cache(capsys, tmp_path):
    cache_db = tmp_path / "p6_hrms_cache.sqlite3"
    argv = ["check-hrms", "--smiles", W440_3OI, "--observed-mz", "359.1964",
            "--observed-formula", "C22H27O4N2", "--cache-db", str(cache_db)]
    rc, out = _run(capsys, *argv)
    assert rc == 0 and out["status"] == "MISMATCH"
    # Existing checks / numbers are unchanged.
    assert out["formula_match"] is False and out["formula_relation"] == "mismatch"
    assert out["mass_match"] is True and out["calc_formula"] == "C20H27N2O4"
    assert out["calc_mz"] == pytest.approx(359.196534, abs=1e-5)
    assert out["calc_mz_uncorrected"] == pytest.approx(359.197082, abs=1e-5)
    assert out["delta_da"] == pytest.approx(-0.000134, abs=1e-6)
    assert out["delta_ppm"] == pytest.approx(-0.372, abs=0.05)
    assert out["cache_hit"] is False
    assert out["cache_key"] == tool_cli.hrms_cache_key(W440_3OI, 359.1964, "[M+H]+", "C22H27O4N2", 5.0, True)

    fd = out["formula_delta"]
    assert fd["direction"] == "A-B" and fd["direction_label"] == "observed - candidate"
    assert fd["delta"] == {"C": 2} and fd["delta_formula"] == "+C2"
    assert fd["observed_formula"] == "C22H27N2O4" and fd["candidate_formula"] == "C20H27N2O4"
    assert fd["candidate_formula_source"] == "hrms_result.calc_formula"
    assert fd["mass_delta_da"] == pytest.approx(24.0, abs=1e-6)
    assert "HRMS_FORMULA_MISMATCH" in fd["hint_codes"]
    assert fd["hints"] and all(_has_cjk(h) for h in fd["hints"])
    assert fd["hrms_context"]["formula_relation"] == "mismatch"
    assert fd["hrms_context"]["mass_match"] is True
    assert fd["hrms_context"]["neutral_formula"] == "C20H26N2O4"
    assert "cache_hit" not in fd["hrms_context"]

    # Second call is a cache hit with the same status and derived delta.
    rc, hit = _run(capsys, *argv)
    assert rc == 0 and hit["cache_hit"] is True and hit["status"] == "MISMATCH"
    assert hit["formula_delta"] == out["formula_delta"]

    # Simulate an old cache payload without formula_delta: it must be re-attached on read.
    from chemex.agent.tools import ToolCache
    store = ToolCache(cache_db)
    legacy = {k: v for k, v in out.items() if k != "formula_delta"}
    store.put_json(tool_cli.HRMS_CACHE_NAMESPACE, out["cache_key"], legacy)
    store.close()
    rc, reloaded = _run(capsys, *argv)
    assert rc == 0 and reloaded["cache_hit"] is True and reloaded["status"] == "MISMATCH"
    assert reloaded["formula_relation"] == "mismatch" and reloaded["formula_match"] is False
    assert reloaded["formula_delta"]["delta"] == {"C": 2}
    assert reloaded["formula_delta"]["delta_formula"] == "+C2"
    assert "HRMS_FORMULA_MISMATCH" in reloaded["formula_delta"]["hint_codes"]

    # MATCH does not gain a formula_delta field.
    rc, match = _run(capsys, "check-hrms", "--smiles", W440_3OI, "--observed-mz", "359.1964",
                     "--observed-formula", "C20H27N2O4", "--cache-db", str(tmp_path / "match.sqlite3"))
    assert rc == 0 and match["status"] == "MATCH" and match["formula_match"] is True
    assert "formula_delta" not in match

    # Direct _check_hrms_one also carries the derived field.
    direct = tool_cli._check_hrms_one(W440_3OI, 359.1964, "[M+H]+", "C22H27O4N2", 5.0, True)
    assert direct["status"] == "MISMATCH" and direct["formula_delta"]["delta"] == {"C": 2}
    assert direct["cache_key"] == out["cache_key"]


def test_check_hrms_formula_delta_mass_only_cases_and_batch(capsys, tmp_path):
    # Mass mismatch, reported ion formula matches: empty delta + mass-mismatch hint.
    rc, ion = _run(capsys, "check-hrms", "--smiles", W440_3OI, "--observed-mz", "359.25",
                   "--observed-formula", "C20H27N2O4", "--cache-db", str(tmp_path / "ion.sqlite3"))
    assert rc == 0 and ion["status"] == "MISMATCH"
    assert ion["formula_match"] is True and ion["formula_relation"] == "ion" and ion["mass_match"] is False
    fd = ion["formula_delta"]
    assert fd["delta"] == {} and fd["delta_formula"] == "" and fd["is_empty"] is True
    assert "NO_ELEMENT_CHANGE" in fd["hint_codes"]
    assert "HRMS_FORMULA_MATCH_MASS_MISMATCH" in fd["hint_codes"]
    assert any("质量偏差" in h for h in fd["hints"])
    assert fd["hrms_context"]["formula_relation"] == "ion"

    # Reported neutral formula matches neutral_formula: delta reflects only the adduct H;
    # the added HRMS hint explains the neutral-vs-ion basis.
    rc, neutral = _run(capsys, "check-hrms", "--smiles", W440_3OI, "--observed-mz", "359.25",
                       "--observed-formula", "C20H26N2O4", "--cache-db", str(tmp_path / "neutral.sqlite3"))
    assert rc == 0 and neutral["status"] == "MISMATCH"
    assert neutral["formula_match"] is True and neutral["formula_relation"] == "neutral"
    assert neutral["mass_match"] is False
    fd = neutral["formula_delta"]
    assert fd["delta"] == {"H": -1} and fd["delta_formula"] == "-H"
    assert "PROTON_LOSS" in fd["hint_codes"] and "HRMS_NEUTRAL_FORMULA_BASIS" in fd["hint_codes"]
    assert any("neutral_formula" in h for h in fd["hints"])
    assert fd["hrms_context"]["neutral_formula"] == "C20H26N2O4" and fd["hrms_context"]["adduct"] == "[M+H]+"

    # Mass mismatch without a reported formula: nothing comparable, no formula_delta field.
    rc, mass_only = _run(capsys, "check-hrms", "--smiles", W440_3OI, "--observed-mz", "359.25",
                         "--cache-db", str(tmp_path / "mass_only.sqlite3"))
    assert rc == 0 and mass_only["status"] == "MISMATCH" and mass_only["mass_match"] is False
    assert mass_only["formula_match"] is None and "formula_delta" not in mass_only

    # Batch: formula_delta only on mismatching entries, existing batch shape preserved.
    batch_file = _write_json(tmp_path, "hrms_delta_batch.json", {"items": [
        {"id": "mis", "smiles": W440_3OI, "observed_mz": 359.1964, "observed_formula": "C22H27O4N2"},
        {"id": "ok", "smiles": W440_3OI, "observed_mz": 359.1964, "observed_formula": "C20H27N2O4"},
        {"id": "mass_only", "smiles": W440_3OI, "observed_mz": 359.25},
    ]})
    rc, batch = _run(capsys, "check-hrms", "--batch", batch_file, "--cache-db", str(tmp_path / "batch.sqlite3"))
    assert rc == 0 and batch["batch"] is True and batch["total"] == 3 and batch["succeeded"] == 3
    assert batch["results"][0]["data"]["formula_delta"]["delta"] == {"C": 2}
    assert "formula_delta" not in batch["results"][1]["data"]
    assert "formula_delta" not in batch["results"][2]["data"]
    assert batch["results"][1]["data"]["status"] == "MATCH"
    assert batch["results"][2]["data"]["status"] == "MISMATCH"


def test_cli_help_lists_p6_subcommands():
    proc = subprocess.run([sys.executable, "-m", "chemex.tool_cli", "--help"],
                          cwd=str(tool_cli.ROOT), capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0
    for command in ("formula-delta", "bridge-check", "abbrev-library", "check-hrms", "verify-chem"):
        assert command in proc.stdout
