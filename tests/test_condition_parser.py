"""Tests for Unicode-safe condition parsing, substep splitting, and collapsed multi-step gate."""
from __future__ import annotations

import pytest

from chemex.engine import recursive, step_tools
from chemex.workbench import condition_parser as cp


def test_unicode_minus_temperature_sign_preserved():
    res = cp.parse_reaction_steps("CH2Cl2; (R,R)-7 5 mol%, \u221215 \u00b0C, 12 h")
    assert res["conditions"]["temperature_c"] == -15
    assert res["conditions"]["solvent"] == "CH2Cl2"
    assert res["conditions"]["time_h"] == 12
    assert "(R,R)-7 5 mol%" in res["conditions"]["reagents"]


def test_w196_s3_1_splits_into_two_steps_without_losing_reagents():
    raw = "DIBALH toluene \u221278 \u00b0C then (t-BuPhO)2P(O)CH2CO2Et, K3PO4, CH3CN 0 \u00b0C"
    res = cp.parse_reaction_steps(raw, reaction_type="olefination", notes="2 steps")
    assert res["is_multistep"] is True
    assert res["step_count"] == 2
    assert len(res["substeps"]) == 2

    s1 = res["substeps"][0]["conditions"]
    assert s1["reagents"] == ["DIBALH"]
    assert s1["solvent"] == "toluene"
    assert s1["temperature_c"] == -78

    s2 = res["substeps"][1]["conditions"]
    assert "(t-BuPhO)2P(O)CH2CO2Et" in s2["reagents"]
    assert "K3PO4" in s2["reagents"]
    assert s2["solvent"] == "CH3CN"
    assert s2["temperature_c"] == 0
    assert not any("CH3CN" in r for r in s2["reagents"])

    assert "[S1] DIBALH" in res["conditions"]["reagents"]
    assert "[S2] K3PO4" in res["conditions"]["reagents"]


def test_w208_t2_composite_reaction_type_splits_labels():
    raw = "(R,R)-7 5 mol%, CH2Cl2, add nitrile oxide over 10 h, then NaBH4 THF/H2O 0 \u00b0C; -5 \u00b0C, 25 h"
    res = cp.parse_reaction_steps(raw, reaction_type="cycloaddition then reduction")
    assert res["is_multistep"] is True
    assert res["step_count"] == 2
    assert res["substeps"][0]["reaction_type"] == "cycloaddition"
    assert res["substeps"][1]["reaction_type"] == "reduction"
    assert res["substeps"][1]["conditions"]["solvent"] == "THF/H2O"


def test_numbered_steps_split():
    res = cp.parse_reaction_steps("1) (COCl)2, DMSO, DCM, \u221278 \u00b0C; 2) NH2OH.HCl, pyridine, DCM, rt, 12 h")
    assert res["is_multistep"] is True
    assert len(res["substeps"]) == 2
    assert res["substeps"][0]["conditions"]["temperature_c"] == -78
    assert res["substeps"][1]["conditions"]["time_h"] == 12


def test_parse_selectivity_handles_ez_ee_dr():
    assert cp.parse_selectivity("6:94 E:Z")["ez"] == "6:94 E:Z"
    assert cp.parse_selectivity("89:11 Z:E")["ez"] == "89:11 Z:E"
    assert cp.parse_selectivity("97% ee")["ee"] == "97"
    assert cp.parse_selectivity(">20:1 dr")["dr"] == ">20:1"


def test_detect_collapsed_multistep_gate():
    assert step_tools.detect_collapsed_multistep(
        conditions_raw="DIBALH toluene -78 C then Ph3P=CHCO2Et",
    ) == ["MULTISTEP_COLLAPSED"]
    assert step_tools.detect_collapsed_multistep(notes="2 steps") == ["MULTISTEP_COLLAPSED"]
    assert step_tools.detect_collapsed_multistep(reaction_type="cycloaddition then reduction") == ["MULTISTEP_COLLAPSED"]
    assert step_tools.detect_collapsed_multistep(
        conditions_raw="DIBALH then Wittig",
        substeps=[{"step_index": 1}, {"step_index": 2}],
    ) == []
    assert step_tools.detect_collapsed_multistep(
        conditions_raw="DIBALH then Wittig",
        is_one_pot_tandem=True,
    ) == []


def test_recursive_fields_allow_substeps():
    assert "substeps" in recursive.FIELDS
    assert "is_one_pot_tandem" in recursive.FIELDS
    with pytest.raises(Exception):
        recursive._safe({"substeps": [{"human_confirmed": True}]})
