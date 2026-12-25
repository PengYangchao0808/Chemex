"""Tests for chemex.hrms -- real HRMS text parsing and candidate verification.

Covers:
  * real W440 SI wording, whitespace/newline normalisation, exact fields;
  * RDKit neutral formula/exact mass, adduct shifts, electron-ignored and
    electron-corrected conventions;
  * HRMS_MATCH / HRMS_MISMATCH / LOW_RES_MS_ONLY / MS_MISSING statuses;
  * tolerance modes and overrides; formula-vs-mass disagreements;
  * low-resolution ESI-MS is never promoted to HRMS;
  * paragraph/compound block extraction and layout.json page/bbox extraction;
  * optional integration checks against the real W440 / W217 parse caches.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from chemex import hrms
from chemex.hrms import (
    DEFAULT_TOLERANCE_DA,
    DEFAULT_TOLERANCE_PPM,
    ELEMENT_MASSES,
    STATUS_HRMS_MATCH,
    STATUS_HRMS_MISMATCH,
    STATUS_LOW_RES_MS_ONLY,
    STATUS_MS_MISSING,
    parse_adduct,
    parse_formula,
    parse_hrms_layout,
    parse_hrms_records,
    verify_hrms,
)

ROOT = Path(__file__).resolve().parents[3]
W440_KEY = "28ce9fcf90c452ba8814d500d21aa8552175748fa34b245960d5d6d0e808e92d"
W217_KEY = "706e3b289dd5bca08b107511de8930a88108e9b040710ba1ea03ffca3dea485c"
W440_SI = ROOT / "data" / "reactions" / "parsed_raw" / W440_KEY / "content.md"
W440_LAYOUT = ROOT / "data" / "reactions" / "parsed_raw" / W440_KEY / "layout.json"
W217_SI = ROOT / "data" / "reactions" / "parsed_raw" / W217_KEY / "content.md"

# The W440 SI example: note the newline between "calcd for" and the formula.
W440_TEXT = "HRMS (ESI) m/z: [M + H]+ calcd for\nC21H21O4N2 365.1496; found: 365.1488."
W440_SMILES = "C[C@H]1C(C(=O)N2CCOC2=O)=C(c2ccccc2)ON1Cc1ccccc1"

BENZENE = "c1ccccc1"       # C6H6, neutral exact mass 78.0469501934
TOLUENE = "Cc1ccccc1"      # C7H8, [M+H]+ 93.070425
BENZENE_MASS = 78.0469501934


def _toluene_mh() -> float:
    return 93.070425287


# ---------------------------------------------------------------------------
# W440 real-text parsing
# ---------------------------------------------------------------------------

def test_w440_parse_fields_and_evidence_anchors():
    page = 3
    bbox = [89.999, 199.134, 507.695, 225.608]
    recs = parse_hrms_records(
        W440_TEXT, page=page, bbox=bbox, doc_id="W4401793206-si",
        paper_id="W4401793206", source_locator="page 3 block(s) 9,10",
    )
    assert len(recs) == 1
    r = recs[0]
    assert r["record_type"] == "HRMS"
    assert r["kind"] == "HRMS"
    assert r["is_high_res"] is True
    assert r["status"] == STATUS_HRMS_MATCH  # provisional: reported calcd vs found
    assert r["status_basis"] == "reported_calcd_vs_found"
    assert r["ion_type"] == "[M+H]+"
    assert r["ion_type_raw"] == "[M + H]+"
    assert r["polarity"] == "positive"
    assert r["adduct_charge"] == 1
    assert r["adduct_formula_shift"] == {"H": 1}
    assert r["adduct_known"] is True
    assert r["formula"] == "C21H21O4N2"
    assert r["calcd"] == pytest.approx(365.1496)
    assert r["found"] == pytest.approx(365.1488)
    # provisional delta is found - reported calcd
    assert r["delta_da"] == pytest.approx(-0.0008, abs=1e-9)
    assert r["delta_ppm"] == pytest.approx(-0.0008 / 365.1496 * 1e6, abs=1e-6)
    # whitespace/newline normalisation for parsing, original text preserved
    assert "\n" not in r["raw_text"]
    assert r["raw_text"] == (
        "HRMS (ESI) m/z: [M + H]+ calcd for C21H21O4N2 365.1496; found: 365.1488."
    )
    assert r["source_text"] == W440_TEXT
    assert r["span"] == [0, len(W440_TEXT)]
    assert W440_TEXT[r["span"][0]:r["span"][1]] == r["source_text"]
    assert r["page"] == page
    assert r["bbox"] == bbox
    assert r["doc_id"] == "W4401793206-si"
    assert r["paper_id"] == "W4401793206"
    assert r["source_locator"] == "page 3 block(s) 9,10"
    ev = r["evidence"]
    assert ev["quote"] == r["raw_text"]
    assert ev["source_text"] == r["source_text"]
    assert ev["page"] == page and ev["bbox"] == bbox
    assert ev["span"] == r["span"]
    assert ev["evidence_type"] == "hrms"
    assert ev["doc_id"] == "W4401793206-si" and ev["paper_id"] == "W4401793206"
    assert r["record_id"].startswith("hrms-")
    assert r["record_index"] == 0
    # JSON-serialisable end to end
    assert json.loads(json.dumps(recs))[0]["formula"] == "C21H21O4N2"


def test_w440_verify_match_numbers():
    res = verify_hrms(W440_SMILES, W440_TEXT)
    assert res["status"] == STATUS_HRMS_MATCH
    assert res["status_reason"] == "exact_mass_calcd_and_found_match"
    assert res["smiles"] == W440_SMILES
    assert res["neutral_formula"] == "C21H20N2O4"
    assert res["neutral_exact_mass"] == pytest.approx(364.1423071317, abs=1e-7)
    assert res["expected_formula"] == "C21H21N2O4"
    # electron-ignored convention: neutral exact mass + neutral H atom
    assert res["expected_mz"] == pytest.approx(365.15013216, abs=1e-6)
    assert res["convention"] == "electron_ignored"
    assert res["electron_corrected"] is False
    assert res["formula"] == "C21H21O4N2"  # as printed in the text
    assert res["formula_relation"] == "ion"
    assert res["formula_matches"] is True
    assert res["ion_type"] == "[M+H]+"
    assert res["calcd"] == pytest.approx(365.1496)
    assert res["found"] == pytest.approx(365.1488)
    # found - computed expected m/z
    assert res["delta_da"] == pytest.approx(-0.00133216, abs=2e-6)
    assert res["delta_ppm"] == pytest.approx(-3.648264, abs=1e-3)
    # reported calcd - computed expected m/z
    assert res["calcd_delta_da"] == pytest.approx(-0.00053216, abs=2e-6)
    assert res["calcd_delta_ppm"] == pytest.approx(-1.457384, abs=1e-3)
    assert res["mass_within_tolerance"] is True
    assert res["within_tolerance"] is True
    assert res["flags"] == []
    assert res["tolerance_da"] == DEFAULT_TOLERANCE_DA
    assert res["tolerance_ppm"] == DEFAULT_TOLERANCE_PPM
    assert res["tolerance_mode"] == "any"
    assert res["n_records"] == 1 and res["n_hrms_records"] == 1
    assert res["n_low_res_records"] == 0
    assert res["selected_record_index"] == 0
    assert res["raw_text"].startswith("HRMS (ESI) m/z:")
    assert res["selected_record"]["status"] == STATUS_HRMS_MATCH


def test_w440_verify_accepts_records_and_previous_result():
    recs = parse_hrms_records(W440_TEXT)
    by_records = verify_hrms(W440_SMILES, recs)
    by_text = verify_hrms(W440_SMILES, W440_TEXT)
    assert by_records["status"] == by_text["status"] == STATUS_HRMS_MATCH
    assert by_records["delta_da"] == pytest.approx(by_text["delta_da"])
    assert by_records["expected_mz"] == pytest.approx(by_text["expected_mz"])
    # a verify result can be fed back in (it carries its records list)
    again = verify_hrms(W440_SMILES, by_text)
    assert again["status"] == STATUS_HRMS_MATCH
    # a single record mapping is accepted too
    one = verify_hrms(W440_SMILES, recs[0])
    assert one["status"] == STATUS_HRMS_MATCH
    assert one["found"] == pytest.approx(365.1488)


def test_w440_verify_with_evidence_arguments_from_text():
    page, bbox = 3, [90.0, 199.1, 507.7, 225.6]
    res = verify_hrms(W440_SMILES, W440_TEXT, page=page, bbox=bbox,
                      doc_id="W440-si", paper_id="W4401793206")
    assert res["status"] == STATUS_HRMS_MATCH
    assert res["page"] == page and res["bbox"] == bbox
    assert res["doc_id"] == "W440-si" and res["paper_id"] == "W4401793206"
    assert res["evidence"]["page"] == page and res["evidence"]["bbox"] == bbox
    assert res["evidence"]["quote"] == res["raw_text"]


def test_w440_electron_corrected_convention():
    res = verify_hrms(W440_SMILES, W440_TEXT, electron_corrected=True)
    assert res["status"] == STATUS_HRMS_MATCH
    assert res["convention"] == "electron_corrected"
    assert res["electron_corrected"] is True
    # physically exact ion m/z: M + proton (H atom minus one electron)
    assert res["expected_mz"] == pytest.approx(365.14958358, abs=1e-6)
    assert res["delta_da"] == pytest.approx(-0.00078358, abs=1e-6)
    # reported calcd 365.1496 now agrees essentially exactly (1.6e-5 Da)
    assert res["calcd_delta_da"] == pytest.approx(1.6416e-5, abs=2e-7)
    assert res["calcd_delta_ppm"] == pytest.approx(0.045, abs=0.02)
    assert res["status"] == STATUS_HRMS_MATCH


# ---------------------------------------------------------------------------
# Adducts and formulas
# ---------------------------------------------------------------------------

def test_parse_adduct_canonicalises_spacing_and_unicode():
    assert parse_adduct("[M + H]+")["ion_type"] == "[M+H]+"
    assert parse_adduct("[M+H+]")["ion_type"] == "[M+H]+"
    assert parse_adduct("[M+H]")["ion_type"] == "[M+H]+"
    assert parse_adduct("[M + Na]+")["ion_type"] == "[M+Na]+"
    assert parse_adduct("[M+K]+")["ion_type"] == "[M+K]+"
    assert parse_adduct("[M]+")["ion_type"] == "[M]+"
    assert parse_adduct("[M\u2212H]\u2212")["ion_type"] == "[M-H]-"
    assert parse_adduct("[M\u2013CH3]+")["ion_type"] == "[M-CH3]+"
    assert parse_adduct("[M-tBu]+")["ion_type"] == "[M-tBu]+"
    # numeric shorthand used in low-res papers: [M+23]+ == [M+Na]+
    a = parse_adduct("[M + 23]+")
    assert a["ion_type"] == "[M+Na]+"
    assert a["adduct_formula_shift"] == {"Na": 1}
    assert a["adduct_known"] is True
    # unsupported ligand: still readable, but not mass-computable
    u = parse_adduct("[M+XYZ]+")
    assert u["ion_type"] == "[M+XYZ]+"
    assert u["adduct_known"] is False
    assert u["adduct_formula_shift"] is None
    assert u["adduct_mass_shift"] is None
    assert parse_adduct("") is None
    assert parse_adduct(None) is None


def test_parse_formula_handles_non_hill_order_and_charge():
    assert parse_formula("C21H21O4N2") == {"C": 21, "H": 21, "O": 4, "N": 2}
    assert parse_formula("C25H28O4N2F") == {"C": 25, "H": 28, "O": 4, "N": 2, "F": 1}
    assert parse_formula("C31H41F3NaO5Si+") == {"C": 31, "H": 41, "F": 3, "Na": 1, "O": 5, "Si": 1}
    assert parse_formula("C17H25BrNO3S2") == {"C": 17, "H": 25, "Br": 1, "N": 1, "O": 3, "S": 2}
    assert parse_formula("C10H17O2BI") == {"C": 10, "H": 17, "O": 2, "B": 1, "I": 1}
    assert parse_formula("C14H18") == {"C": 14, "H": 18}
    assert parse_formula("HRMS") is None
    assert parse_formula("C99Xx") is None
    assert parse_formula("") is None


ADDUCT_CASES = [
    # (ion text as printed, canonical ion_type, ion formula)
    ("[M]+", "[M]+", "C6H6"),
    ("[M + H]+", "[M+H]+", "C6H7"),
    ("[M+Na]+", "[M+Na]+", "C6H6Na"),
    ("[M + K]+", "[M+K]+", "C6H6K"),
    ("[M+NH4]+", "[M+NH4]+", "C6H10N"),
    ("[M+H-H2O]+", "[M+H-H2O]+", "C6H5"),
    ("[M \u2212 H]\u2212", "[M-H]-", "C6H5"),
    ("[M+FA-H]-", "[M+FA-H]-", "C7H7O2"),
    ("[M+Cl]-", "[M+Cl]-", "C6H6Cl"),
    ("[M+2H]2+", "[M+2H]2+", "C6H8"),
]


@pytest.mark.parametrize("ion_text,ion_type,ion_formula", ADDUCT_CASES)
def test_adduct_mass_verification_matrix(ion_text, ion_type, ion_formula):
    adduct = parse_adduct(ion_type)
    counts = parse_formula(ion_formula)
    assert counts is not None
    ion_mass = sum(ELEMENT_MASSES[el] * n for el, n in counts.items())
    expected_mz = ion_mass / abs(adduct["adduct_charge"])
    text = (
        f"HRMS (ESI) m/z: {ion_text} calcd for {ion_formula} "
        f"{expected_mz:.4f}; found: {expected_mz + 0.0003:.4f}."
    )
    res = verify_hrms(BENZENE, text)
    assert res["status"] == STATUS_HRMS_MATCH, (ion_type, res["status_reason"], res["delta_da"])
    assert res["ion_type"] == ion_type
    assert res["expected_formula"] == ion_formula
    assert res["neutral_formula"] == "C6H6"
    assert res["expected_mz"] == pytest.approx(expected_mz, abs=1e-6)
    assert res["formula_matches"] is True
    assert res["formula_relation"] == "ion"
    assert res["mass_within_tolerance"] is True


def test_w440_text_reported_formula_equals_expected_ion_formula():
    """The printed formula is the protonated ion formula (C21H21... = M+H)."""
    recs = parse_hrms_records(W440_TEXT)
    assert parse_formula(recs[0]["formula"]) == {
        "C": 21, "H": 21, "O": 4, "N": 2,
    }
    res = verify_hrms(W440_SMILES, recs)
    assert res["formula_relation"] == "ion"
    assert res["expected_formula"] == "C21H21N2O4"
    assert res["neutral_formula"] == "C21H20N2O4"


# ---------------------------------------------------------------------------
# Statuses and tolerance
# ---------------------------------------------------------------------------

def test_reported_neutral_formula_is_accepted_but_flagged():
    text = "HRMS (ESI) m/z: [M + H]+ calcd for C6H6 79.0548; found: 79.0549."
    res = verify_hrms(BENZENE, text)
    assert res["status"] == STATUS_HRMS_MATCH
    assert res["formula_relation"] == "neutral"
    assert res["formula_matches"] is True
    assert "FORMULA_AS_NEUTRAL" in res["flags"]


def test_formula_mismatch_is_hrms_mismatch_even_when_mass_agrees():
    # C7H9 has the right mass for [M+H]+ of benzene (79.0548) but the wrong formula.
    text = "HRMS (ESI) m/z: [M + H]+ calcd for C7H9 79.0548; found: 79.0549."
    res = verify_hrms(BENZENE, text)
    assert res["status"] == STATUS_HRMS_MISMATCH
    assert res["status_reason"] == "formula_mismatch"
    assert res["mass_within_tolerance"] is True
    assert res["within_tolerance"] is False
    assert res["formula_matches"] is False
    assert res["formula_relation"] == "mismatch"
    assert "FORMULA_MISMATCH" in res["flags"]
    assert res["delta_ppm"] == pytest.approx(1.5, abs=0.5)


def test_wrong_candidate_smiles_is_hrms_mismatch():
    text = "HRMS (ESI) m/z: [M + H]+ calcd for C6H7 79.0548; found: 79.0549."
    res = verify_hrms(TOLUENE, text)
    assert res["status"] == STATUS_HRMS_MISMATCH
    assert res["status_reason"] == "found_mass_out_of_tolerance"
    assert res["expected_mz"] == pytest.approx(_toluene_mh(), abs=1e-6)
    assert res["delta_da"] == pytest.approx(79.0549 - _toluene_mh(), abs=1e-5)
    assert res["mass_within_tolerance"] is False
    assert res["formula_matches"] is False


def test_tolerance_any_vs_all_modes_and_overrides():
    # expected [M+H]+ benzene 79.054775; found is 0.0045 Da high (~57 ppm).
    text = "HRMS (ESI) m/z: [M + H]+ calcd for C6H7 79.0548; found: 79.0593."
    res = verify_hrms(BENZENE, text)
    assert res["status"] == STATUS_HRMS_MATCH  # passes via 0.005 Da (mode any)
    assert res["delta_da"] == pytest.approx(0.004525, abs=2e-5)
    assert abs(res["delta_ppm"]) > 50

    res_all = verify_hrms(BENZENE, text, tolerance_mode="all")
    assert res_all["status"] == STATUS_HRMS_MISMATCH
    assert res_all["status_reason"] == "found_mass_out_of_tolerance"

    # loosening ppm lets it pass with any-mode; tightening da blocks it when
    # both criteria are required
    res_ppm = verify_hrms(BENZENE, text, tolerance_da=0.001, tolerance_ppm=60)
    assert res_ppm["status"] == STATUS_HRMS_MATCH
    res_tight = verify_hrms(BENZENE, text, tolerance_da=0.001, tolerance_ppm=5)
    assert res_tight["status"] == STATUS_HRMS_MISMATCH

    # calcd can fail while found passes: expected 79.054775, found 79.0548,
    # calcd 79.0552 (0.00043 Da / 5.4 ppm off).
    text2 = "HRMS (ESI) m/z: [M + H]+ calcd for C6H7 79.0552; found: 79.0548."
    res2 = verify_hrms(BENZENE, text2, tolerance_da=1e-4, tolerance_ppm=1)
    assert res2["status"] == STATUS_HRMS_MISMATCH
    assert res2["status_reason"] == "calcd_mass_out_of_tolerance"
    assert res2["found_ok"] is True and res2["calcd_ok"] is False


def test_missing_found_or_calcd_still_verifies_from_the_other_value():
    found_only = "HRMS (ESI) m/z: [M + H]+ calcd for C6H7; found: 79.0549."
    rec = parse_hrms_records(found_only)[0]
    assert rec["found"] == pytest.approx(79.0549)
    assert rec["calcd"] is None
    # parse-only single value has no provisional status; verify decides
    assert rec["status"] is None
    assert verify_hrms(BENZENE, [rec])["status"] == STATUS_HRMS_MATCH

    calcd_only = "HRMS (ESI) m/z: [M + H]+ calcd for C6H7 79.0548."
    rec2 = parse_hrms_records(calcd_only)[0]
    assert rec2["calcd"] == pytest.approx(79.0548)
    assert rec2["found"] is None
    res2 = verify_hrms(BENZENE, [rec2])
    assert res2["status"] == STATUS_HRMS_MATCH
    assert res2["status_reason"] == "exact_mass_calcd_match"


# ---------------------------------------------------------------------------
# Low-resolution ESI-MS and MS_MISSING
# ---------------------------------------------------------------------------

W217_STYLE_LOWRES = (
    "ESI-MS (m/z): 79 [M + H]+; Anal. Calcd for C6H6: C, 92.26; H, 7.74. "
    "Found: C, 92.20; H, 7.80."
)


def test_low_res_only_never_promoted_to_hrms_match():
    recs = parse_hrms_records(W217_STYLE_LOWRES)
    assert len(recs) == 1
    r = recs[0]
    assert r["record_type"] == "LOW_RES_MS"
    assert r["is_high_res"] is False
    assert r["status"] == STATUS_LOW_RES_MS_ONLY
    assert r["status_basis"] == "nominal_mz_only"
    assert r["ion_type"] == "[M+H]+"
    assert r["found"] == 79.0 and r["mz"] == 79.0
    assert r["calcd"] is None
    assert r["formula"] is None
    assert r["delta_da"] is None and r["delta_ppm"] is None
    assert r["raw_text"] == "ESI-MS (m/z): 79 [M + H]+"
    assert r["evidence"]["evidence_type"] == "low_res_ms"
    # CHN "Anal. Calcd" percentages must not be parsed as mass values
    assert "Anal." not in r["raw_text"]

    res = verify_hrms(BENZENE, recs)
    assert res["status"] == STATUS_LOW_RES_MS_ONLY
    assert res["n_hrms_records"] == 0 and res["n_low_res_records"] == 1
    assert res["nominal_match"] is True
    assert res["expected_mz"] == pytest.approx(79.054775, abs=1e-6)
    assert res["delta_da"] == pytest.approx(79.0 - 79.054775, abs=1e-5)
    assert "LOW_RES_ONLY" in res["flags"]
    assert "LOW_RES_NOMINAL_CHECK_ONLY" in res["flags"]
    assert res["formula"] is None and res["calcd"] is None

    # even with a mismatching candidate the status stays LOW_RES_MS_ONLY
    wrong = verify_hrms(TOLUENE, recs)
    assert wrong["status"] == STATUS_LOW_RES_MS_ONLY
    assert wrong["nominal_match"] is False


def test_low_res_numeric_adduct_alias_and_missing_charge():
    recs = parse_hrms_records("ESI-MS (m/z): 101 [M + 23]+; Anal. Calcd for C6H6: C, 92.26.")
    assert len(recs) == 1
    r = recs[0]
    assert r["ion_type"] == "[M+Na]+"
    assert r["adduct_formula_shift"] == {"Na": 1}
    assert r["found"] == 101.0
    res = verify_hrms(BENZENE, recs)
    assert res["status"] == STATUS_LOW_RES_MS_ONLY
    assert res["nominal_match"] is True  # 101 vs [M+Na]+ 101.0367

    # "[M + H]" without a trailing sign: infer positive, still low-res only
    r2 = parse_hrms_records("ESI-MS (m/z): 79 [M + H]")[0]
    assert r2["ion_type"] == "[M+H]+"
    assert r2["polarity"] == "positive"
    assert r2["status"] == STATUS_LOW_RES_MS_ONLY


def test_hrms_takes_priority_when_both_hrms_and_low_res_are_present():
    text = (
        "HRMS (ESI) m/z: [M + H]+ calcd for C6H7 79.0548; found: 79.0549. "
        "ESI-MS (m/z): 79 [M + H]+."
    )
    recs = parse_hrms_records(text)
    kinds = [r["record_type"] for r in recs]
    assert kinds == ["HRMS", "LOW_RES_MS"]
    assert recs[0]["status"] == STATUS_HRMS_MATCH
    assert recs[1]["status"] == STATUS_LOW_RES_MS_ONLY

    res = verify_hrms(BENZENE, recs)
    assert res["status"] == STATUS_HRMS_MATCH
    assert res["n_hrms_records"] == 1 and res["n_low_res_records"] == 1
    assert res["selected_record_index"] == 0
    assert res["selected_record"]["record_type"] == "HRMS"
    assert res["raw_text"].startswith("HRMS (ESI)")


def test_ms_missing_and_generic_mentions_are_not_records():
    text = "1H NMR (400 MHz, CDCl3) delta 7.36 (s, 6H); 13C NMR delta 128.4; IR 3030 cm-1."
    assert parse_hrms_records(text) == []
    res = verify_hrms(BENZENE, text)
    assert res["status"] == STATUS_MS_MISSING
    assert res["status_reason"] == "no_ms_evidence"
    assert res["n_records"] == 0 and res["records"] == []
    assert res["raw_text"] is None and res["evidence"] is None
    assert res["selected_record"] is None
    assert "NO_MS_EVIDENCE" in res["flags"]

    generic = (
        "High-resolution mass spectra (HRMS) were recorded on a Thermo Scientific DFS "
        "mass spectrometer using electron impact ionization. HRMS analysis of the "
        "catalyst complex: 25.1234 mg was stirred for 1 h."
    )
    assert parse_hrms_records(generic) == []
    assert verify_hrms(BENZENE, generic)["status"] == STATUS_MS_MISSING


def test_include_missing_placeholder_record():
    recs = parse_hrms_records("no mass data here", include_missing=True, page=5,
                              bbox=[1, 2, 3, 4], doc_id="d", paper_id="p")
    assert len(recs) == 1
    r = recs[0]
    assert r["record_type"] == "MS_MISSING"
    assert r["status"] == STATUS_MS_MISSING
    assert r["raw_text"] is None
    assert r["page"] == 5 and r["bbox"] == [1, 2, 3, 4]
    assert r["flags"] == ["NO_MS_EVIDENCE"]
    assert r["record_id"].startswith("hrms-")


# ---------------------------------------------------------------------------
# Multiple records, status summary, API errors
# ---------------------------------------------------------------------------

def test_multiple_hrms_records_select_first_match():
    text = (
        "HRMS (ESI) m/z: [M + H]+ calcd for C6H7 79.0548; found: 79.0549. "
        "HRMS (ESI) m/z: [M + H]+ calcd for C7H9 93.0704; found: 93.0705."
    )
    recs = parse_hrms_records(text)
    assert len(recs) == 2
    assert recs[0]["formula"] == "C6H7" and recs[1]["formula"] == "C7H9"

    res = verify_hrms(BENZENE, recs)
    assert res["status"] == STATUS_HRMS_MATCH
    assert res["selected_record_index"] == 0
    assert res["n_hrms_records"] == 2
    assert "MULTIPLE_HRMS_RECORDS" in res["flags"]

    res2 = verify_hrms(TOLUENE, recs)
    assert res2["status"] == STATUS_HRMS_MATCH
    assert res2["selected_record_index"] == 1
    assert res2["formula"] == "C7H9"
    assert res2["found"] == pytest.approx(93.0705)


def test_all_hrms_records_mismatch_picks_closest():
    text = (
        "HRMS (ESI) m/z: [M + H]+ calcd for C6H7 79.0548; found: 79.0549. "
        "HRMS (ESI) m/z: [M + H]+ calcd for C7H9 93.0704; found: 93.0705."
    )
    res = verify_hrms("c1ccc2ccccc2c1", text)  # naphthalene C10H8 [M+H]+ ~129.0704
    assert res["status"] == STATUS_HRMS_MISMATCH
    assert res["selected_record_index"] in (0, 1)
    # closest delta wins: 93.0705 (36 Da away) is nearer than 79.0549 (50 Da away)
    assert res["selected_record_index"] == 1


def test_summarize_hrms_status():
    match = parse_hrms_records(W440_TEXT)
    assert hrms.summarize_hrms_status(match) == STATUS_HRMS_MATCH
    bad = parse_hrms_records("HRMS (ESI) m/z: [M + H]+ calcd for C6H7 79.0548; found: 79.0900.")
    assert hrms.summarize_hrms_status(bad) == STATUS_HRMS_MISMATCH
    low = parse_hrms_records(W217_STYLE_LOWRES)
    assert hrms.summarize_hrms_status(low) == STATUS_LOW_RES_MS_ONLY
    assert hrms.summarize_hrms_status([]) == STATUS_MS_MISSING


def test_parse_hrms_records_with_smiles_verifies_immediately():
    recs = parse_hrms_records(W440_TEXT, smiles=W440_SMILES)
    assert len(recs) == 1
    assert recs[0]["status"] == STATUS_HRMS_MATCH
    assert recs[0]["expected_mz"] == pytest.approx(365.15013216, abs=1e-6)
    assert recs[0]["delta_da"] == pytest.approx(-0.00133216, abs=2e-6)
    assert recs[0]["status_basis"] == "candidate_smiles_verification"

    low = parse_hrms_records(W217_STYLE_LOWRES, smiles=BENZENE)
    assert low[0]["status"] == STATUS_LOW_RES_MS_ONLY
    assert low[0]["nominal_match"] is True


def test_invalid_smiles_and_invalid_arguments():
    with pytest.raises(ValueError):
        verify_hrms("not a smiles", W440_TEXT)
    with pytest.raises(ValueError):
        verify_hrms("", W440_TEXT)
    with pytest.raises(ValueError):
        verify_hrms(BENZENE, W440_TEXT, tolerance_mode="bogus")
    with pytest.raises(ValueError):
        parse_hrms_records(W440_TEXT, tolerance_mode="bogus")
    # None text is treated as empty (no records), non-text raises TypeError
    assert parse_hrms_records(None) == []
    assert verify_hrms(BENZENE, None)["status"] == STATUS_MS_MISSING
    with pytest.raises(TypeError):
        parse_hrms_records(123)


def test_unknown_adduct_is_mismatch_not_match(monkeypatch):
    from chemex.tools import hrms_verify
    calls = []
    def counted(formula):
        calls.append(formula)
        return parse_formula(formula)

    monkeypatch.setattr(hrms_verify, "parse_formula", counted)
    text = "HRMS (ESI) m/z: [M+XYZ]+ calcd for C6H6 78.0469; found: 78.0470."
    recs = parse_hrms_records(text)
    assert recs[0]["ion_type"] == "[M+XYZ]+"
    assert recs[0]["adduct_known"] is False
    res = verify_hrms(BENZENE, recs)
    assert res["status"] == STATUS_HRMS_MISMATCH
    assert calls == ["C6H6"]
    assert res["status_reason"] == "adduct_unsupported"
    assert "ADDUCT_UNSUPPORTED" in res["flags"]


def test_no_adduct_annotation_infers_m_plus():
    text = "HRMS (EI): m/z: calculated for C6H6 78.0469, found 78.0470."
    recs = parse_hrms_records(text)
    assert recs[0]["ion_type"] is None
    assert recs[0]["formula"] == "C6H6"
    res = verify_hrms(BENZENE, recs)
    assert res["status"] == STATUS_HRMS_MATCH
    assert res["ion_type"] == "[M]+"
    assert "ADDUCT_INFERRED" in res["flags"]


# ---------------------------------------------------------------------------
# Paragraph / compound block extraction
# ---------------------------------------------------------------------------

BLOCK_TEXT = (
    "(S)-3-(2-benzyl-3-methyl-5-phenyl-2,3-dihydroisoxazole-4-carbonyl)oxazolidin-2-one (3aa)\n"
    "Thick pale yellow liquid, 99% isolated yield; HRMS (ESI) m/z: [M + H]+ calcd for "
    "C6H7 79.0548; found: 79.0549.\n"
    "\n"
    "3,3a,4,9b-Tetrahydro-1-phenyl-1H-chromeno[4,3-c]isoxazole (4h): White solid; "
    "ESI-MS (m/z): 79 [M + H]+; Anal. Calcd for C6H6: C, 92.26.\n"
    "\n"
    "General procedure: a mixture was stirred for 1 h; no mass data were recorded.\n"
)


def test_extract_hrms_blocks_per_paragraph():
    out = hrms.extract_hrms_blocks(BLOCK_TEXT, page=7, bbox=[1, 2, 3, 4],
                                   doc_id="doc", paper_id="paper")
    assert len(out) == 2
    b0, b1 = out
    assert b0["paragraph_index"] == 0 and b1["paragraph_index"] == 1
    assert b0["compound_label"] == "3aa"
    assert b0["compound_label_source"] == "local"
    assert b0["n_hrms"] == 1 and b0["n_low_res"] == 0
    assert b1["compound_label"] == "4h"
    assert b1["n_hrms"] == 0 and b1["n_low_res"] == 1
    assert b1["records"][0]["status"] == STATUS_LOW_RES_MS_ONLY
    assert b0["raw_text"].startswith("HRMS (ESI) m/z:")
    assert "ESI-MS (m/z): 79 [M + H]+" in b1["raw_text"]
    # spans are absolute in the original text
    for b in out:
        assert BLOCK_TEXT[b["span"][0]:b["span"][1]] == b["source_text"]
        for rec in b["records"]:
            assert rec["page"] == 7 and rec["bbox"] == [1, 2, 3, 4]
            assert BLOCK_TEXT[rec["span"][0]:rec["span"][1]] == rec["source_text"]
            assert rec["evidence"]["span"] == rec["span"]
    assert b0["records"][0]["compound_label"] == "3aa"
    # block 0 HRMS verifies against benzene
    assert verify_hrms(BENZENE, b0["records"])["status"] == STATUS_HRMS_MATCH


def test_extract_hrms_blocks_lookback_label_and_include_missing():
    # heading and HRMS-bodied paragraph separated by a page break (blank line)
    text = (
        "Compound heading ending with (3ab)\n"
        "\n"
        "Thick pale yellow liquid; HRMS (ESI) m/z: [M + H]+ calcd for C6H7 79.0548; "
        "found: 79.0549.\n"
    )
    out = hrms.extract_hrms_blocks(text)
    assert len(out) == 1
    b = out[0]
    assert b["paragraph_index"] == 1
    assert b["compound_label"] == "3ab"
    assert b["compound_label_source"] == "lookback"
    assert b["records"][0]["compound_label"] == "3ab"
    assert b["records"][0]["compound_label_source"] == "lookback"

    all_blocks = hrms.extract_hrms_blocks(BLOCK_TEXT, include_missing=True)
    assert len(all_blocks) == 3
    miss = all_blocks[2]
    assert miss["n_hrms"] == 0 and miss["n_low_res"] == 0
    assert miss["records"][0]["status"] == STATUS_MS_MISSING
    assert miss["compound_label"] is None


def test_extract_hrms_blocks_refines_labels_for_merged_compounds():
    # One paragraph covering two compounds (as after a page break in real SI).
    text = (
        "First compound name (3aa): colourless oil; "
        "HRMS (ESI) m/z: [M + H]+ calcd for C6H7 79.0548; found: 79.0549. "
        "Second compound name (3ab): pale oil; "
        "HRMS (ESI) m/z: [M + H]+ calcd for C7H9 93.0704; found: 93.0705."
    )
    out = hrms.extract_hrms_blocks(text)
    assert len(out) == 1
    b = out[0]
    assert len(b["records"]) == 2
    assert [r["compound_label"] for r in b["records"]] == ["3aa", "3ab"]
    assert b["compound_labels"] == ["3aa", "3ab"]
    assert verify_hrms(BENZENE, b["records"])["status"] == STATUS_HRMS_MATCH
    assert verify_hrms(TOLUENE, b["records"])["status"] == STATUS_HRMS_MATCH


def _sample_layout():
    return {
        "pages": [
            {
                "page": 2,
                "blocks": [
                    {"bbox": [0, 0, 100, 10],
                     "text": "tert-Butyl 3aa: IR 1700 cm-1; HRMS (ESI) m/z: [M + H]+ calcd for"},
                    {"bbox": [0, 12, 100, 22],
                     "text": "C6H7 79.0548; found: 79.0549."},
                    {"bbox": [0, 24, 100, 34],
                     "text": "HRMS (ESI) m/z: [M + Na]+ calcd for C6H6Na 101.0367; found: 101.0368."},
                    {"bbox": [0, 40, 100, 50],
                     "text": "no mass data in this block"},
                ],
            },
            {
                "page": 3,
                "blocks": [
                    {"bbox": [10, 10, 90, 20],
                     "text": "Compound 4h: ESI-MS (m/z): 79 [M + H]+; Anal. Calcd for C6H6: C, 92.26."},
                ],
            },
        ],
        "schema": 1,
    }


def test_parse_hrms_layout_joins_split_blocks_and_sets_bbox():
    recs = parse_hrms_layout(_sample_layout(), doc_id="doc", paper_id="paper")
    assert len(recs) == 3
    r0, r1, r2 = recs
    # clause split across two layout blocks is recovered with the union bbox
    assert r0["record_type"] == "HRMS"
    assert r0["raw_text"] == (
        "HRMS (ESI) m/z: [M + H]+ calcd for C6H7 79.0548; found: 79.0549."
    )
    assert r0["page"] == 2
    assert r0["bbox"] == [0.0, 0.0, 100.0, 22.0]
    assert r0["block_indices"] == [0, 1]
    assert r0["source_locator"] == "page 2 block(s) 0,1"
    assert r0["evidence"]["block_indices"] == [0, 1]
    assert r0["evidence"]["page"] == 2
    assert r0["doc_id"] == "doc" and r0["paper_id"] == "paper"
    assert r0["ion_type"] == "[M+H]+" and r0["formula"] == "C6H7"
    # single-block HRMS
    assert r1["page"] == 2 and r1["bbox"] == [0.0, 24.0, 100.0, 34.0]
    assert r1["block_indices"] == [2]
    assert r1["ion_type"] == "[M+Na]+"
    # low-res on next page
    assert r2["record_type"] == "LOW_RES_MS"
    assert r2["status"] == STATUS_LOW_RES_MS_ONLY
    assert r2["page"] == 3 and r2["bbox"] == [10.0, 10.0, 90.0, 20.0]
    assert r2["block_indices"] == [0]
    for r in recs:
        assert r["bbox"] is not None and r["page"] is not None


def test_parse_hrms_layout_path_pages_filter_and_smiles(tmp_path):
    path = tmp_path / "layout.json"
    path.write_text(json.dumps(_sample_layout()), encoding="utf-8")
    recs = parse_hrms_layout(path)
    assert len(recs) == 3 and recs[0]["bbox"] == [0.0, 0.0, 100.0, 22.0]

    only_p2 = parse_hrms_layout(_sample_layout(), pages=[2])
    assert len(only_p2) == 2 and all(r["page"] == 2 for r in only_p2)
    only_p3 = parse_hrms_layout(_sample_layout(), pages=[3])
    assert len(only_p3) == 1 and only_p3[0]["record_type"] == "LOW_RES_MS"

    verified = parse_hrms_layout(_sample_layout(), smiles=BENZENE)
    assert [r["status"] for r in verified] == [
        STATUS_HRMS_MATCH, STATUS_HRMS_MATCH, STATUS_LOW_RES_MS_ONLY,
    ]
    assert verified[0]["expected_mz"] == pytest.approx(79.054775, abs=1e-6)
    assert verified[1]["expected_mz"] == pytest.approx(101.036719, abs=1e-6)


# ---------------------------------------------------------------------------
# Optional real-cache integration checks (skipped when caches are absent)
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not W440_SI.is_file(), reason="real W440 SI parse cache not present")
def test_real_w440_si_extraction_and_verification():
    text = W440_SI.read_text(encoding="utf-8")
    recs = parse_hrms_records(text)
    high = [r for r in recs if r["is_high_res"]]
    assert len(recs) == 60 and len(high) == 60
    assert all(r["formula"] for r in high)
    # every high-res record has its evidence anchored into the source text
    assert all(text[r["span"][0]:r["span"][1]] == r["source_text"] for r in high)

    res = verify_hrms(W440_SMILES, text)
    assert res["status"] == STATUS_HRMS_MATCH
    assert res["raw_text"] == (
        "HRMS (ESI) m/z: [M + H]+ calcd for C21H21O4N2 365.1496; found: 365.1488."
    )
    assert res["delta_ppm"] == pytest.approx(-3.648264, abs=1e-3)

    blocks = hrms.extract_hrms_blocks(text)
    assert len(blocks) == 59
    assert all(b["compound_label"] for b in blocks)
    b3aa = [b for b in blocks if b["compound_label"] == "3aa"]
    assert len(b3aa) == 1
    assert verify_hrms(W440_SMILES, b3aa[0]["records"])["status"] == STATUS_HRMS_MATCH
    # 3am and 3an are merged in one paragraph; per-record labels separate them.
    merged = [b for b in blocks if "3an" in b["compound_labels"]]
    assert len(merged) == 1
    assert [r["compound_label"] for r in merged[0]["records"]] == ["3am", "3an"]


@pytest.mark.skipif(not W440_LAYOUT.is_file(), reason="real W440 layout cache not present")
def test_real_w440_layout_split_clause_bbox():
    recs = parse_hrms_layout(W440_LAYOUT)
    assert len(recs) == 60
    target = [r for r in recs if "365.1496" in (r.get("raw_text") or "")]
    assert len(target) == 1
    r = target[0]
    assert r["page"] == 3
    assert r["block_indices"] == [9, 10]
    assert r["bbox"] == pytest.approx([89.999, 199.134, 507.695, 225.608])
    assert r["raw_text"] == (
        "HRMS (ESI) m/z: [M + H]+ calcd for C21H21O4N2 365.1496; found: 365.1488."
    )
    assert r["source_locator"] == "page 3 block(s) 9,10"


@pytest.mark.skipif(not W217_SI.is_file(), reason="real W217 SI parse cache not present")
def test_real_w217_si_is_low_res_only():
    text = W217_SI.read_text(encoding="utf-8")
    recs = parse_hrms_records(text)
    assert len(recs) == 20
    assert all(r["record_type"] == "LOW_RES_MS" for r in recs)
    assert all(r["status"] == STATUS_LOW_RES_MS_ONLY for r in recs)
    assert all(r["is_high_res"] is False for r in recs)
    # nominal ESI-MS values are integers, not 4-decimal HRMS masses
    assert all(float(r["found"]).is_integer() for r in recs)


# ---------------------------------------------------------------------------
# Stage 1 upgrades: isotopes, dimers/desolvation, marginal, author SI typo
# ---------------------------------------------------------------------------

def test_isotope_peak_matching_br_cl_b_and_extensions():
    from chemex.tools.mass import candidate_isotope_peaks
    from chemex.tools.tool_cli import _check_hrms_one

    # 81Br (M+2): bromobenzene C6H5Br, [M]+
    br_smiles = "Brc1ccccc1"
    br_info = hrms.formula_and_exact_mass(br_smiles)
    br_mono = br_info["neutral_exact_mass"] - hrms.ELECTRON_MASS
    br_m2 = br_mono + (80.9162897 - 78.9183376)
    res_br = _check_hrms_one(br_smiles, round(br_m2, 4), "[M]+", None, 5.0, True)
    assert res_br["status"] == "MATCH"
    assert res_br["isotope_peak"] == "81Br_M+2"
    assert abs(res_br["delta_ppm"]) < 5.0

    # 37Cl (M+2) & M+4: 1,4-dichlorobenzene
    dcl_smiles = "Clc1ccc(Cl)cc1"
    dcl_info = hrms.formula_and_exact_mass(dcl_smiles)
    dcl_mono = dcl_info["neutral_exact_mass"] - hrms.ELECTRON_MASS
    dcl_m4 = dcl_mono + 2 * (36.965902602 - 34.968852682)
    res_cl4 = _check_hrms_one(dcl_smiles, round(dcl_m4, 4), "[M]+", None, 5.0, True)
    assert res_cl4["status"] == "MATCH"
    assert res_cl4["isotope_peak"] == "2x37Cl_M+4"

    # Mixed 81Br + 37Cl M+4
    brcl_smiles = "Brc1ccc(Cl)cc1"
    brcl_info = hrms.formula_and_exact_mass(brcl_smiles)
    brcl_mono = brcl_info["neutral_exact_mass"] - hrms.ELECTRON_MASS
    brcl_m4 = brcl_mono + (80.9162897 - 78.9183376) + (36.965902602 - 34.968852682)
    res_brcl = _check_hrms_one(brcl_smiles, round(brcl_m4, 4), "[M]+", None, 5.0, True)
    assert res_brcl["status"] == "MATCH"
    assert res_brcl["isotope_peak"] == "81Br_37Cl_M+4"

    # 10B (M-1): phenylboronic acid
    b_smiles = "OB(O)c1ccccc1"
    b_info = hrms.formula_and_exact_mass(b_smiles)
    b_mono = b_info["neutral_exact_mass"] - hrms.ELECTRON_MASS
    b_m1 = b_mono + (10.01293695 - 11.00930536)
    res_b = _check_hrms_one(b_smiles, round(b_m1, 4), "[M]+", None, 5.0, True)
    assert res_b["status"] == "MATCH"
    assert res_b["isotope_peak"] == "10B_M-1"

    # Reserved extension table exposes Si, Cu, Pd when opted in
    ext_peaks = candidate_isotope_peaks({"Si": 1, "Cu": 1, "Pd": 1}, 200.0, 1, include_extensions=False)
    assert ext_peaks == []
    ext_peaks_on = candidate_isotope_peaks({"Si": 1, "Cu": 1, "Pd": 1}, 200.0, 1, include_extensions=True)
    labels = {p["isotope_peak"] for p in ext_peaks_on}
    assert {"29Si_M+1", "30Si_M+2", "65Cu_M+2", "105Pd_M-1", "108Pd_M+2"} <= labels


def test_dimer_adducts_and_desolvation_peaks():
    from chemex.tools.tool_cli import _check_hrms_one

    a = parse_adduct("[2M+Na]+")
    assert a["ion_type"] == "[2M+Na]+" and a["adduct_mult"] == 2 and a["adduct_known"] is True
    # Benzene dimer [2M+Na]+: 2*78.046950 + 22.989769 - 0.000549 = 179.083121
    r = _check_hrms_one(BENZENE, 179.0831, "[2M+Na]+", "C12H12Na", 5.0, True)
    assert r["status"] == "MATCH" and r["adduct_mult"] == 2 and r["calc_formula"] == "C12H12Na"

    a2 = parse_adduct("[2M-H]-")
    assert a2["ion_type"] == "[2M-H]-" and a2["adduct_mult"] == 2 and a2["adduct_charge"] == -1
    a3 = parse_adduct("[M+HCOO]-")
    assert a3["ion_type"] == "[M+HCOO]-" and a3["adduct_known"] is True
    a4 = parse_adduct("[M+H-H2O]+")
    assert a4["ion_type"] == "[M+H-H2O]+" and a4["adduct_known"] is True


def test_marginal_mass_and_author_si_formula_typo():
    from chemex.tools.mass import STATUS_AUTHOR_SI_FORMULA_TYPO, STATUS_MARGINAL_MASS
    from chemex.tools.tool_cli import _check_hrms_one

    # 5-10 ppm -> MARGINAL_MASS (W2115112702 T1-7 style: -5.852 ppm)
    boron_smiles = "CC1(C)OB(c2ccccc2)OC1(C)C"
    info = hrms.formula_and_exact_mass(boron_smiles)
    mz_exact = info["neutral_exact_mass"] - hrms.ELECTRON_MASS
    mz_6ppm = mz_exact * (1.0 - 6.0e-6)
    res_m = _check_hrms_one(boron_smiles, mz_6ppm, "[M]+", None, 5.0, True)
    assert res_m["status"] == "MARGINAL_MASS" and res_m["marginal_mass"] is True

    # >10 ppm -> MISMATCH
    mz_15ppm = mz_exact * (1.0 - 15.0e-6)
    res_bad = _check_hrms_one(boron_smiles, mz_15ppm, "[M]+", None, 5.0, True)
    assert res_bad["status"] == "MISMATCH" and res_bad["marginal_mass"] is False

    # AUTHOR_SI_FORMULA_TYPO: candidate matches both calcd & found (<5 ppm), author formula contradicts calcd
    res_t = _check_hrms_one(
        W440_SMILES, 365.1495, "[M+H]+", "C20H21O4N2", 5.0, True, calcd_mz=365.1496
    )
    assert res_t["status"] == "AUTHOR_SI_FORMULA_TYPO"
    assert res_t["author_si_formula_typo"] is True and res_t["formula_match"] is False

    # Same cases via verify_hrms with detect_author_typo=True
    txt = "HRMS (ESI) m/z: [M+H]+ calcd for C20H21O4N2 365.1496; found: 365.1495."
    vres = verify_hrms(W440_SMILES, txt, electron_corrected=True, detect_author_typo=True)
    assert vres["status"] == STATUS_AUTHOR_SI_FORMULA_TYPO
    assert "AUTHOR_SI_FORMULA_TYPO" in vres["flags"]

    txt_marg = f"HRMS (EI) m/z: [M]+ calcd for {info['neutral_formula']} {mz_exact:.4f}; found: {mz_6ppm:.4f}."
    vmarg = verify_hrms(boron_smiles, txt_marg, tolerance_da=1e-4, tolerance_ppm=5.0, electron_corrected=True)
    assert vmarg["status"] == STATUS_MARGINAL_MASS and vmarg["marginal_mass"] is True
