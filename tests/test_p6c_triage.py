"""P6-C three-light triage and precheck tests (synthetic, isolated, read-only).

Covers classification priority (RED > YELLOW > GREEN), negative outcomes,
visual_only / HRMS mismatch / formula mismatch / UNRESOLVED_GAP / bridge
closure / step-verify missing & budget exhaustion / stereo audit leakage,
the five precheck boundaries, cohort_summary over state.json + state.sqlite3,
and the p6_acceptance --precheck CLI (JSON/MD, --out guard, --strict).
"""
from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from chemex import p6c_triage
from chemex.p6c_triage import (
    CHECK_KEYS,
    classify_unit,
    classify_units,
    cohort_summary,
    precheck,
)
from chemex.scripts import p6_acceptance

ROOT = Path(__file__).resolve().parents[3]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _sv(**over):
    data = {
        "ok": True,
        "schema": "chemex.p6c.step-verify.v1",
        "passed": True,
        "layers": {
            "valence": {"passed": True, "status": "pass"},
            "stereo_lock": {"passed": True, "status": "pass"},
            "formula_rule": {"passed": True, "status": "pass"},
            "stereo_audit": {"passed": True, "status": "pass", "stereo_flag": False},
            "closure": {"passed": True, "status": "not_requested"},
        },
        "failures": [],
        "stereo_flag": False,
        "warnings": [],
    }
    data.update(over)
    return data


def _audit(**over):
    data = {
        "ok": True, "schema": "chemex.p6c.stereo-audit.v1", "status": "pass",
        "stereo_flag": False, "text_stereo_hint": False, "warnings": [],
        "risk_hints": [], "unspecified_centers": [], "unspecified_double_bonds": [],
    }
    data.update(over)
    return data


def _unit(uid="u1", label="A1", **over):
    data = {
        "unit_uid": uid, "label": label, "product_label": label,
        "reaction_outcome": "formed", "provenance_tier": "VERIFIED_DRAWN",
        "visual_state": "verified", "visual_review": {"verdict": "MATCH"},
        "hrms_state": "verified", "hrms_status": "MATCH",
        "hrms_target": {"observed_mz": 101.06, "adduct": "[M+H]+"},
        "hrms_result": {"status": "MATCH", "formula_match": True, "mass_match": True},
        "step_verify": _sv(), "stereo_audit": _audit(), "stereo_flag": False,
        "verification_strength": "visual+hrms",
        "product_smiles": "CCO", "reactant_smiles": ["CC=O"],
        "conditions": {"solvent": "EtOH"}, "yield_raw": "80%", "yield_percent": 80,
        "status": "converged", "stop_reason": "no_action", "repair_count": 0, "round_id": 1,
        "structure_state": "verified",
        "verification": {"verify_chem": {"valid": True}, "atom_balance": {"atoms_balanced": True}},
        "provenance": {"source": "p6_graph"}, "legacy_cache": False,
        "via_node_ids": [], "derivation": {"skipped_steps": 0}, "bridge_check": {},
        "triage_light": None,
    }
    data.update(over)
    return data


def _bridged(uid="b1", label="B1", **over):
    base = _unit(
        uid, label, provenance_tier="INFERRED_BRIDGED",
        visual_state="not_applicable", visual_review={"verdict": "NOT_APPLICABLE"},
        hrms_state="missing", hrms_status=None, hrms_target={}, hrms_result={},
        verification_strength="bridge_closed",
        bridge_check={"closed": True, "verdict": "CLOSED", "closure_kind": "terminal_vs_target"},
    )
    base.update(over)
    return base


def _negative(uid="n1", label="N1", outcome="not_formed", **over):
    base = _unit(
        uid, label, reaction_outcome=outcome, provenance_tier="UNRESOLVED_GAP",
        product_smiles=None, reactant_smiles=["CC=O"], conditions={"solvent": "EtOH"},
        yield_raw="0%", yield_percent=0, structure_state="missing",
        visual_state="not_applicable", visual_review={"verdict": "NOT_APPLICABLE"},
        hrms_state="missing", hrms_status=None, hrms_target={}, hrms_result={},
        verification_strength=None, step_verify={}, stereo_audit={}, stereo_flag=False,
        verification={"verify_chem": {}}, status="converged", stop_reason="no_action",
    )
    base.update(over)
    return base


def _si_docs(paper):
    return [{"doc_id": paper + "-main", "doc_type": "main"},
            {"doc_id": paper + "-si", "doc_type": "si"}]


def _main_docs(paper):
    return [{"doc_id": paper + "-main", "doc_type": "main"}]


def _write_state(root, paper, units, *, docs=None, counts=None, extra_meta=None,
                 limits=None, filename="state.json"):
    paper_dir = Path(root) / paper
    paper_dir.mkdir(parents=True, exist_ok=True)
    meta = {"engine_version": "p6", "paper_id": paper,
            "documents": docs if docs is not None else _si_docs(paper)}
    if extra_meta:
        meta.update(extra_meta)
    if limits:
        meta["limits"] = limits
    state = {
        "schema": "chemex.skill-state.v1", "paper_id": paper, "engine_version": "p6",
        "phase": "work", "counts": counts or {}, "meta": meta, "units": list(units),
    }
    (paper_dir / filename).write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    return paper_dir


def _snapshot(root):
    root = Path(root)
    return {
        str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
        for p in sorted(root.rglob("*")) if p.is_file()
    }


def _good_root(tmp_path, n=20, paper="P_SI", **kw):
    root = tmp_path / "skills"
    units = [_unit(f"u{i:02d}", f"A{i:02d}") for i in range(n)]
    _write_state(root, paper, units, **kw)
    return root


def _base_metrics():
    return {
        "legacy_cache_reused": 0,
        "forward_eligible_reactions": 100,
        "forward_complete_reactions": 100,
        "via_shortcut_units": 0,
        "skipped_steps_remaining": 0,
        "triage_lights": {"GREEN": 5, "YELLOW": 0, "RED": 0},
        "green_step_verify_passed_units": 5,
        "green_with_stereo_flag_units": 0,
        "green_missing_stereo_audit_units": 0,
        "green_stereo_warning_units": 0,
        "si_hrms_bound_units": 90,
        "si_hrms_eligible_units": 100,
        "stereo_audit_done_units": 10,
        "units_total": 10,
    }


# ---------------------------------------------------------------------------
# classify_unit: GREEN paths
# ---------------------------------------------------------------------------


def test_green_verified_drawn_and_visual_match_fallback():
    unit = _unit()
    res = classify_unit(unit)
    assert res["light"] == "GREEN"
    assert res["triage"] == "GREEN"
    assert res["reasons"] == ["green_verified_drawn"]
    assert res["positive"] is True and res["forward"] is True
    assert res["step_verify_passed"] is True

    # visual_state may be missing when visual_review.verdict is MATCH.
    fallback = _unit(visual_state="missing", visual_review={"verdict": "MATCH"})
    assert classify_unit(fallback)["light"] == "GREEN"

    # visual_review.verdict MISMATCH / visual_state conflict -> RED.
    assert classify_unit(_unit(visual_review={"verdict": "MISMATCH"}))["light"] == "RED"
    assert classify_unit(_unit(visual_state="conflict"))["light"] == "RED"
    assert classify_unit(_unit(visual_state="missing", visual_review={}))["light"] == "YELLOW"


def test_green_inferred_bridged_no_hrms_and_with_hrms():
    plain = _bridged()
    res = classify_unit(plain)
    assert res["light"] == "GREEN"
    assert "green_inferred_bridged" in res["reasons"]
    assert res["bridge_closed"] is True

    with_hrms = _bridged(
        hrms_state="verified", hrms_status="MATCH",
        hrms_target={"observed_mz": 200.1}, hrms_result={"status": "MATCH", "formula_match": True},
        verification_strength="bridge_closed+hrms",
    )
    assert classify_unit(with_hrms)["light"] == "GREEN"

    # bridge closed but HRMS evidence is a mismatch -> RED.
    bad = _bridged(hrms_state="conflict", hrms_status="MISMATCH",
                   hrms_result={"status": "MISMATCH", "formula_match": False})
    assert classify_unit(bad)["light"] == "RED"


def test_bridge_not_closed_red_and_resolved_not_closed_yellow():
    unresolved = _bridged(bridge_check={"closed": False, "verdict": "STEREO_MISMATCH"})
    res = classify_unit(unresolved)
    assert res["light"] == "RED"
    assert "bridge_not_closed" in res["reasons"]

    missing_check = _bridged(bridge_check={})
    assert classify_unit(missing_check)["light"] == "RED"

    resolved = _bridged(bridge_check={"closed": False, "verdict": "STEREO_MISMATCH", "resolved": True})
    res2 = classify_unit(resolved)
    assert res2["light"] == "YELLOW"
    assert "bridge_not_closed_resolved" in res2["reasons"]

    # closed=true with a stereo-mismatch verdict is contradictory -> not closed.
    contradictory = _bridged(bridge_check={"closed": True, "verdict": "STEREO_MISMATCH"})
    assert classify_unit(contradictory)["light"] == "RED"


# ---------------------------------------------------------------------------
# classify_unit: negative outcomes / YELLOW
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("outcome", ["not_formed", "trace", "complex_mixture"])
def test_negative_outcomes_are_yellow_never_positive_never_green(outcome):
    unit = _negative(outcome=outcome)
    res = classify_unit(unit)
    assert res["light"] == "YELLOW"
    assert res["positive"] is False and res["forward"] is False
    assert ("negative_outcome:" + outcome) in res["reasons"]

    # Even if every GREEN field is present, a negative outcome stays YELLOW.
    perfect_but_negative = _unit(reaction_outcome=outcome)
    res2 = classify_unit(perfect_but_negative)
    assert res2["light"] == "YELLOW"
    assert res2["positive"] is False
    assert res2["reasons"] == ["negative_outcome:" + outcome]


def test_missing_outcome_defaults_to_formed_for_compat():
    unit = _unit()
    unit.pop("reaction_outcome")
    res = classify_unit(unit)
    assert res["light"] == "GREEN"
    assert res["reaction_outcome"] == "formed"
    assert res["outcome_defaulted"] is True

    # Explicit not_formed is NOT treated as formed.
    assert classify_unit(_unit(reaction_outcome="not_formed"))["light"] == "YELLOW"


def test_visual_only_is_yellow():
    visual_only = _unit(
        hrms_state="missing", hrms_status=None, hrms_target={}, hrms_result={},
        verification_strength="visual_only",
    )
    res = classify_unit(visual_only)
    assert res["light"] == "YELLOW"
    assert "visual_only" in res["reasons"]
    assert res["positive"] is True  # still a forward reaction for slot-rate purposes

    # Target exists but HRMS not yet checked -> pending YELLOW.
    pending = _unit(hrms_state="missing", hrms_status=None, hrms_result={},
                    hrms_target={"observed_mz": 101.06}, verification_strength=None)
    res2 = classify_unit(pending)
    assert res2["light"] == "YELLOW"
    assert "hrms_pending" in res2["reasons"]


def test_inferred_single_yellow():
    single = _unit(
        provenance_tier="INFERRED_SINGLE", visual_state="not_applicable",
        visual_review={"verdict": "NOT_APPLICABLE"}, hrms_state="missing",
        hrms_status=None, hrms_target={}, hrms_result={}, verification_strength=None,
    )
    res = classify_unit(single)
    assert res["light"] == "YELLOW"
    assert "inferred_single" in res["reasons"]
    assert res["positive"] is True


# ---------------------------------------------------------------------------
# classify_unit: RED paths
# ---------------------------------------------------------------------------


def test_hrms_mismatch_and_formula_mismatch_are_red():
    status_mismatch = _unit(hrms_state="conflict", hrms_status="MISMATCH",
                            hrms_result={"status": "MISMATCH", "formula_match": True, "mass_match": False},
                            verification_strength=None)
    res = classify_unit(status_mismatch)
    assert res["light"] == "RED"
    assert "hrms_mismatch" in res["reasons"]
    assert res["hrms_mismatch"] is True

    # hrms_state not updated yet, but result carries a formula mismatch.
    formula = _unit(hrms_state="missing", hrms_status=None,
                    hrms_result={"status": "MISMATCH", "formula_match": False, "mass_match": True})
    res2 = classify_unit(formula)
    assert res2["light"] == "RED"
    assert "hrms_formula_mismatch" in res2["reasons"]

    # Explicit formula_match=False on hrms_result alone.
    formula_only = _unit(hrms_result={"formula_match": False})
    res3 = classify_unit(formula_only)
    assert res3["light"] == "RED"
    assert "hrms_formula_mismatch" in res3["reasons"]

    # Top-level formula_mismatch flag / conflict hrms_state without status.
    assert classify_unit(_unit(formula_mismatch=True))["light"] == "RED"
    assert classify_unit(_unit(hrms_state="conflict"))["light"] == "RED"


def test_unresolved_gap_red():
    gap = _unit(provenance_tier="UNRESOLVED_GAP", product_smiles=None,
                structure_state="missing", hrms_state="missing", hrms_status=None,
                hrms_target={}, hrms_result={}, verification_strength=None)
    res = classify_unit(gap)
    assert res["light"] == "RED"
    assert "unresolved_gap" in res["reasons"]
    # Positive outcome without product still counts forward (incomplete slot).
    assert res["forward"] is True

    # Explicit gap_codes on an unverified positive unit -> RED too.
    gap_codes = _unit(provenance_tier="VERIFIED_DRAWN", product_smiles=None,
                      structure_state="missing", gap_codes=["MULTI_PRODUCT"])
    res2 = classify_unit(gap_codes)
    assert res2["light"] == "RED"
    assert "unresolved_gap" in res2["reasons"]


def test_illegal_structure_red():
    invalid = _unit(verification={"verify_chem": {"valid": False}})
    res = classify_unit(invalid)
    assert res["light"] == "RED"
    assert any(r.startswith("illegal_structure:") for r in res["reasons"])

    valence = _unit(step_verify=_sv(
        passed=False, failures=["VALENCE_INVALID"],
        layers={"valence": {"passed": False, "status": "fail"}},
    ), repair_count=0, status="repair_pending", stop_reason="repair:STEP_VERIFY")
    res2 = classify_unit(valence)
    assert res2["light"] == "RED"
    assert any("VALENCE_INVALID" in r for r in res2["reasons"])

    no_product = _unit(product_smiles=None)
    res3 = classify_unit(no_product)
    assert res3["light"] == "RED"
    assert any("verified_structure_without_product_smiles" in r for r in res3["reasons"])

    assert classify_unit(_unit(illegal_structure=True))["light"] == "RED"
    assert classify_unit(_unit(structure_valid=False))["light"] == "RED"


# ---------------------------------------------------------------------------
# classify_unit: step_verify / stereo priority
# ---------------------------------------------------------------------------


def test_step_verify_missing_is_not_green_and_unknown_is_yellow():
    for missing in ({}, None):
        unit = _unit(step_verify=missing)
        res = classify_unit(unit)
        assert res["light"] == "YELLOW"
        assert res["reasons"] == ["step_verify_missing"]
        assert res["step_verify_passed"] is None
    unit = _unit()
    unit.pop("step_verify")
    assert classify_unit(unit)["light"] == "YELLOW"

    # step_verify present but passed is neither True nor False -> unknown YELLOW.
    unknown = _unit(step_verify=_sv(passed=None))
    res = classify_unit(unknown)
    assert res["light"] == "YELLOW"
    assert "step_verify_unknown" in res["reasons"]

    # passed=True but a layer explicitly failed -> inconsistent, not GREEN.
    inconsistent = _unit(step_verify=_sv(layers={"stereo_lock": {"passed": False}}))
    assert classify_unit(inconsistent)["light"] != "GREEN"


def test_step_verify_failed_red_only_when_budget_exhausted():
    repairable = _unit(
        step_verify=_sv(passed=False, failures=["FORMULA_RULE_MISMATCH"]),
        repair_count=0, status="repair_pending", stop_reason="repair:STEP_VERIFY",
    )
    res = classify_unit(repairable)
    assert res["light"] == "YELLOW"
    assert "step_verify_failed_repairable" in res["reasons"]

    # Repair count reaches max_repair (default 2) -> budget exhausted -> RED.
    exhausted_by_count = _unit(
        step_verify=_sv(passed=False, failures=["FORMULA_RULE_MISMATCH"]),
        repair_count=2, status="needs_review", stop_reason="repair_budget_exhausted:STEP_VERIFY",
    )
    res2 = classify_unit(exhausted_by_count)
    assert res2["light"] == "RED"
    assert "step_verify_failed_budget_exhausted" in res2["reasons"]

    # stop_reason starts with repair_budget_exhausted -> RED even with low count.
    exhausted_by_stop = _unit(
        step_verify=_sv(passed=False), repair_count=1, status="needs_review",
        stop_reason="repair_budget_exhausted:FORMULA_RULE_MISMATCH",
    )
    assert classify_unit(exhausted_by_stop)["light"] == "RED"

    # needs_review + failed step_verify is terminal -> RED.
    terminal = _unit(step_verify=_sv(passed=False), repair_count=1, status="needs_review",
                     stop_reason="needs_review")
    assert classify_unit(terminal)["light"] == "RED"

    # Explicit budget flags on the step_verify payload -> RED.
    flagged = _unit(step_verify=_sv(passed=False, budget_exhausted=True), repair_count=0,
                    status="repair_pending")
    assert classify_unit(flagged)["light"] == "RED"

    # Custom limits.max_repair is honoured.
    custom = _unit(step_verify=_sv(passed=False), repair_count=1, status="repair_pending",
                   stop_reason="repair:STEP_VERIFY")
    assert classify_unit(custom)["light"] == "YELLOW"
    assert classify_unit(custom, {"limits": {"max_repair": 1}})["light"] == "RED"


def test_stereo_flag_and_incomplete_audit_never_green():
    flagged = _unit(stereo_flag=True)
    res = classify_unit(flagged)
    assert res["light"] == "YELLOW"
    assert "stereo_flag" in res["reasons"]
    assert res["stereo_flag"] is True

    audit_flag = _unit(stereo_flag=False, stereo_audit=_audit(stereo_flag=True))
    res2 = classify_unit(audit_flag)
    assert res2["light"] == "YELLOW"
    assert "stereo_flag" in res2["reasons"]

    # stereo_flag only inside step_verify (top-level false) -> YELLOW.
    sv_flag = _unit(stereo_flag=False, stereo_audit=_audit(), step_verify=_sv(stereo_flag=True))
    assert classify_unit(sv_flag)["light"] == "YELLOW"

    # No stereo_audit -> incomplete audit -> YELLOW.
    for missing in ({}, None):
        unit = _unit(stereo_audit=missing, step_verify=_sv())
        res3 = classify_unit(unit)
        assert res3["light"] == "YELLOW"
        assert "stereo_audit_missing" in res3["reasons"]
    unit = _unit()
    unit.pop("stereo_audit")
    assert classify_unit(unit)["light"] == "YELLOW"

    # Stereo warning entries (audit warnings / flag status / unit warnings) -> YELLOW.
    warn1 = _unit(stereo_audit=_audit(warnings=["UNSPECIFIED_CENTER"]))
    assert classify_unit(warn1)["light"] == "YELLOW"
    assert "stereo_warning" in classify_unit(warn1)["reasons"]
    warn2 = _unit(stereo_audit=_audit(status="flag"))
    assert classify_unit(warn2)["light"] == "YELLOW"
    warn3 = _unit(stereo_audit=_audit(text_stereo_hint=True))
    res_w3 = classify_unit(warn3)
    assert res_w3["light"] == "YELLOW"
    assert res_w3["stereo_flag"] is True
    warn4 = _unit(warnings=["STEREO_FLAG: unspecified center"])
    assert classify_unit(warn4)["light"] == "YELLOW"
    assert classify_unit(warn4)["stereo_warning_entries"]


def test_priority_red_over_yellow_over_green():
    # GREEN fields + stereo_flag -> YELLOW (yellow beats green).
    assert classify_unit(_unit(stereo_flag=True))["light"] == "YELLOW"
    # YELLOW (stereo_flag + missing sv) + HRMS mismatch -> RED.
    both = _unit(stereo_flag=True, step_verify={}, hrms_state="conflict", hrms_status="MISMATCH")
    res = classify_unit(both)
    assert res["light"] == "RED"
    assert "hrms_mismatch" in res["reasons"]
    assert "stereo_flag" in res["reasons"]
    # RED reason comes before yellow reasons.
    assert res["reasons"][0].startswith("hrms") or res["reasons"][0].startswith("illegal")
    # bridged closed (would be GREEN) + step_verify missing -> YELLOW.
    assert classify_unit(_bridged(step_verify={}))["light"] == "YELLOW"
    # bridged closed + stereo_flag -> YELLOW.
    assert classify_unit(_bridged(stereo_flag=True))["light"] == "YELLOW"
    # bridged closed + missing stereo_audit -> YELLOW.
    assert classify_unit(_bridged(stereo_audit={}))["light"] == "YELLOW"


def test_legacy_cache_unit_is_red():
    for unit in (
        _unit(legacy_cache=True),
        _unit(provenance={"structure_provenance": "p3_cache"}),
    ):
        res = classify_unit(unit)
        assert res["light"] == "RED"
        assert "legacy_cache_reused" in res["reasons"]


def test_not_applicable_or_deduplicated_graph_unit_not_forward_not_green():
    meta = {"reaction_graphs": [
        {"graph_id": "g1", "topology": "not_applicable", "applicable": False, "unit_uids": ["u1"]},
        {"graph_id": "g2", "topology": "scope_or_divergent", "applicable": True,
         "deduplicated": True, "unit_uids": ["u2"]},
    ]}
    res = classify_unit(_unit("u1", "A1", graph_id="g1"), meta)
    assert res["light"] == "YELLOW"
    assert res["positive"] is False and res["forward"] is False
    assert "graph_excluded:not_applicable_graph" in res["reasons"]

    res2 = classify_unit(_unit("u2", "A2", graph_id="g2"), meta)
    assert res2["light"] == "YELLOW"
    assert "graph_excluded:deduplicated_graph" in res2["reasons"]

    # An applicable graph leaves the unit GREEN.
    meta_ok = {"reaction_graphs": [{"graph_id": "g9", "topology": "single_step",
                                    "applicable": True, "unit_uids": ["u9"]}]}
    assert classify_unit(_unit("u9", "A9", graph_id="g9"), meta_ok)["light"] == "GREEN"


def test_classify_units_summary_and_persisted_light_ignored():
    units = [
        _unit("g1", "G1"),
        _unit("g2", "G2"),
        _unit("y1", "Y1", stereo_flag=True),
        _unit("r1", "R1", provenance_tier="UNRESOLVED_GAP", product_smiles=None,
              structure_state="missing", hrms_state="missing", hrms_status=None,
              hrms_target={}, hrms_result={}),
        "not-a-mapping",
    ]
    summary = classify_units(units)
    assert summary["lights"] == {"GREEN": 2, "YELLOW": 1, "RED": 2}
    assert summary["green"] == 2 and summary["yellow"] == 1 and summary["red"] == 2
    assert summary["total"] == 5
    assert sorted(summary["by_light"]["GREEN"]) == ["g1", "g2"]
    assert summary["by_light"]["YELLOW"] == ["y1"]
    assert summary["by_light"]["RED"][0] == "r1"
    assert summary["positive_units"] == 4
    assert [it["index"] for it in summary["units"]] == [0, 1, 2, 3, 4]

    # A stale persisted GREEN cannot upgrade a unit missing step_verify.
    stale = _unit("s1", "S1", step_verify={}, triage_light="GREEN")
    res = classify_unit(stale)
    assert res["light"] == "YELLOW"
    assert res["persisted_triage_light"] == "GREEN"
    assert res["persisted_light_matches"] is False
    # Malformed / unknown persisted values never crash.
    assert classify_unit(_unit(triage_light="PURPLE"))["light"] == "GREEN"


# ---------------------------------------------------------------------------
# cohort_summary
# ---------------------------------------------------------------------------


def test_cohort_summary_per_paper_fields_and_readonly(tmp_path):
    root = tmp_path / "skills"
    units = [
        _unit("g1", "G1"), _unit("g2", "G2"),
        _bridged("b1", "B1"),
        _negative("n1", "N1", outcome="not_formed"),
        _unit("m1", "M1", hrms_state="conflict", hrms_status="MISMATCH",
              hrms_result={"status": "MISMATCH", "formula_match": False, "mass_match": True}),
        _unit("s1", "S1", provenance_tier="INFERRED_SINGLE", visual_state="not_applicable",
              visual_review={"verdict": "NOT_APPLICABLE"}, hrms_state="missing",
              hrms_status=None, hrms_target={}, hrms_result={}, verification_strength=None),
    ]
    _write_state(root, "P_SI", units)
    before = _snapshot(root)

    summary = cohort_summary(root)
    after = _snapshot(root)
    assert before == after  # read-only: no file changed and no sidecar written

    assert summary["schema"] == "chemex.p6c-cohort.v1"
    assert summary["state_available"] is True
    assert summary["papers_total"] == 1
    assert summary["units_total"] == 6
    assert summary["declared_counts"] == {}

    paper = summary["papers"][0]
    assert paper["paper_id"] == "P_SI"
    assert paper["state_source"] == "state.json"
    assert paper["units_total"] == 6
    assert paper["forward_units"] == 5  # all except not_formed n1
    assert paper["formed_units"] == 5
    assert paper["outcome_counts"]["formed"] == 5
    assert paper["outcome_counts"]["not_formed"] == 1
    assert paper["outcome_counts"]["trace"] == 0
    assert paper["outcome_counts"]["complex_mixture"] == 0
    assert paper["lights"] == {"GREEN": 3, "YELLOW": 2, "RED": 1}
    assert (paper["green"], paper["yellow"], paper["red"]) == (3, 2, 1)
    assert paper["tiers"] == {
        "VERIFIED_DRAWN": 3, "INFERRED_BRIDGED": 1, "INFERRED_SINGLE": 1, "UNRESOLVED_GAP": 1,
    }
    assert paper["forward_complete_reactions"] == 5  # formed units all have complete slots
    assert paper["forward_complete_slot_rate"] == pytest.approx(1.0)
    sv = paper["step_verify"]
    assert sv["units_with_step_verify"] == 5
    assert sv["missing"] == 1
    assert sv["passed"] == 5
    assert sv["failed"] == 0
    assert sv["green_units"] == 3 and sv["green_passed"] == 3 and sv["green_missing"] == 0
    assert sv["green_pass_rate"] == pytest.approx(1.0)
    ib = paper["inferred_bridge"]
    assert ib["total"] == 1 and ib["closed"] == 1 and ib["closure_rate"] == pytest.approx(1.0)
    assert paper["inferred_bridge_closed_units"] == 1
    hrms = paper["hrms"]
    assert hrms["target"] == 3          # g1, g2, m1
    assert hrms["bound"] == 3
    assert hrms["match"] == 2
    assert hrms["mismatch"] == 1
    assert hrms["formula_mismatch"] == 1
    assert hrms["pending"] == 0
    assert hrms["none"] == 3            # b1, n1, s1
    si = paper["si_hrms"]
    assert si["paper_has_si"] is True
    assert si["eligible"] == 5 and si["eligible_inferred"] == 5
    assert si["bound"] == 2 and si["bound_inferred"] == 2
    assert si["match"] == 2 and si["mismatch"] == 1
    assert si["binding_rate"] == pytest.approx(0.4)
    assert si["basis"] == "inferred_units"
    assert paper["legacy_cache_reused"] == 0
    assert paper["via_shortcut_units"] == 0
    assert paper["skipped_steps_remaining"] == 0
    assert paper["stereo_audit_done_units"] == 5  # the negative unit carries no stereo audit
    assert paper["stereo_flag_units"] == 0
    totals = summary["totals"]
    assert totals["green"] == 3 and totals["forward_units"] == 5
    assert totals["si_hrms_binding_rate"] == pytest.approx(0.4)
    assert totals["inferred_green_units"] == 3


def test_cohort_summary_reads_sqlite_readonly(tmp_path):
    root = tmp_path / "skills"
    paper_dir = root / "SQ"
    paper_dir.mkdir(parents=True, exist_ok=True)
    db = paper_dir / "state.sqlite3"
    con = sqlite3.connect(db)
    try:
        con.execute("CREATE TABLE papers (paper_id TEXT PRIMARY KEY, meta_json TEXT)")
        con.execute(
            "CREATE TABLE units (unit_uid TEXT PRIMARY KEY, paper_id TEXT, label TEXT, "
            "status TEXT, page INTEGER, data_json TEXT, updated_at TEXT)"
        )
        meta = {"engine_version": "p6", "paper_id": "SQ", "documents": _si_docs("SQ")}
        con.execute("INSERT INTO papers(paper_id, meta_json) VALUES (?, ?)",
                    ("SQ", json.dumps(meta)))
        for i in range(3):
            unit = _unit(f"q{i}", f"Q{i}")
            con.execute(
                "INSERT INTO units(unit_uid, paper_id, label, status, page, data_json, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (unit["unit_uid"], "SQ", unit["label"], "converged", 1,
                 json.dumps(unit, ensure_ascii=False), "2026-12-20T00:00:00Z"),
            )
        con.commit()
    finally:
        con.close()
    before = _snapshot(paper_dir)

    summary = cohort_summary(root)
    assert _snapshot(paper_dir) == before

    paper = summary["papers"][0]
    assert paper["paper_id"] == "SQ"
    assert paper["state_source"] == "state.sqlite3"
    assert paper["units_total"] == 3
    assert paper["lights"] == {"GREEN": 3, "YELLOW": 0, "RED": 0}
    assert paper["forward_units"] == 3
    assert paper["forward_complete_slot_rate"] == pytest.approx(1.0)
    assert paper["si_hrms"]["eligible"] == 3 and paper["si_hrms"]["bound"] == 3
    assert paper["legacy_cache_reused"] == 0

    result = precheck(root)
    assert result["passed"] is True, result["failures"]
    assert result["counts"]["triage_lights"] == {"GREEN": 3, "YELLOW": 0, "RED": 0}


# ---------------------------------------------------------------------------
# precheck: 5 hard gates & boundaries
# ---------------------------------------------------------------------------


def _metrics_precheck(**overrides):
    metrics = _base_metrics()
    metrics.update(overrides)
    return precheck(metrics)


def test_precheck_passes_with_good_state_and_metrics():
    result = _metrics_precheck()
    assert result["schema"] == "chemex.p6c-precheck.v1"
    assert result["passed"] is True
    assert result["failures"] == []
    assert list(result["checks"].keys()) == list(CHECK_KEYS)
    for key in CHECK_KEYS:
        check = result["checks"][key]
        assert check["passed"] is True
        assert {"passed", "value", "threshold", "detail"} <= set(check)
    assert result["checks"]["forward_complete_slot_rate"]["value"] == pytest.approx(1.0)
    assert result["checks"]["si_hrms_binding_rate"]["value"] == pytest.approx(0.9)
    assert result["checks"]["green_step_verify_pass_rate"]["value"] == pytest.approx(1.0)
    assert result["checks"]["stereo_audit_complete"]["passed"] is True
    assert result["counts"]["triage_lights"] == {"GREEN": 5, "YELLOW": 0, "RED": 0}
    assert result["counts"]["si_hrms_bound_units"] == 90
    assert result["counts"]["si_hrms_eligible_units"] == 100
    assert result["notes"]
    assert any("Blind review" in note for note in result["notes"])
    # Pure metrics: no missing_gold / missing_sample anywhere.
    assert "missing_gold" not in result["failures"]
    assert "missing_sample" not in result["failures"]

    # No state at all -> fails closed on every gate.
    empty = precheck()
    assert empty["passed"] is False
    assert set(empty["failures"]) >= {
        "legacy_cache_metrics_missing", "forward_slot_metrics_missing",
        "no_green_units", "si_hrms_metrics_missing", "stereo_audit_unverifiable",
    }


def test_precheck_forward_slot_boundary_0949_vs_095():
    below = _metrics_precheck(forward_eligible_reactions=1000, forward_complete_reactions=949)
    assert below["passed"] is False
    check = below["checks"]["forward_complete_slot_rate"]
    assert check["passed"] is False
    assert check["value"] == pytest.approx(0.949)
    assert "forward_slot_rate_below_threshold" in below["failures"]

    at = _metrics_precheck(forward_eligible_reactions=1000, forward_complete_reactions=950)
    assert at["checks"]["forward_complete_slot_rate"]["passed"] is True
    assert at["checks"]["forward_complete_slot_rate"]["value"] == pytest.approx(0.95)
    assert at["passed"] is True

    # 19/20 == 0.95 passes; 18/20 == 0.90 fails.
    assert _metrics_precheck(forward_eligible_reactions=20, forward_complete_reactions=19)["passed"] is True
    below2 = _metrics_precheck(forward_eligible_reactions=20, forward_complete_reactions=18)
    assert below2["checks"]["forward_complete_slot_rate"]["passed"] is False

    # Zero denominator fails closed even when all reported complete counts are 0.
    zero = _metrics_precheck(forward_eligible_reactions=0, forward_complete_reactions=0)
    assert zero["passed"] is False
    assert "forward_slot_zero_denominator" in zero["failures"]


def test_precheck_forward_slots_inferred_from_units(tmp_path):
    # 19/20 complete = 0.95 -> pass.
    root_ok = _good_root(tmp_path / "ok", n=20)
    paper = root_ok / "P_SI" / "state.json"
    state = json.loads(paper.read_text(encoding="utf-8"))
    state["units"][0]["conditions"] = {}
    paper.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    res_ok = precheck(root_ok)
    assert res_ok["passed"] is True, res_ok["failures"]
    c2 = res_ok["checks"]["forward_complete_slot_rate"]
    assert c2["value"] == pytest.approx(0.95)
    assert c2["counts"]["forward_complete_reactions"] == 19
    assert c2["counts"]["forward_eligible_reactions"] == 20
    assert res_ok["counts"]["forward_basis"] == "inferred_units"

    # 18/20 complete = 0.90 -> fail.
    state["units"][1]["conditions"] = {}
    paper.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    res_bad = precheck(root_ok)
    assert res_bad["passed"] is False
    assert "forward_slot_rate_below_threshold" in res_bad["failures"]
    assert res_bad["checks"]["forward_complete_slot_rate"]["value"] == pytest.approx(0.90)

    # Negative outcomes leave the forward denominator: 2 negative units without
    # conditions/product do not drag the rate below 0.95.
    root_neg = tmp_path / "neg" / "skills"
    units = [_unit(f"u{i:02d}", f"A{i:02d}") for i in range(20)]
    units += [_negative("n1", "N1", outcome="trace")]
    _write_state(root_neg, "P_SI", units)
    res_neg = precheck(root_neg)
    assert res_neg["passed"] is True, res_neg["failures"]
    assert res_neg["checks"]["forward_complete_slot_rate"]["counts"]["forward_eligible_reactions"] == 20
    assert res_neg["counts"]["triage_lights"]["YELLOW"] == 1


def test_precheck_hrms_binding_boundary_0899_vs_090():
    below = _metrics_precheck(si_hrms_bound_units=899, si_hrms_eligible_units=1000)
    assert below["passed"] is False
    check = below["checks"]["si_hrms_binding_rate"]
    assert check["passed"] is False
    assert check["value"] == pytest.approx(0.899)
    assert "si_hrms_binding_rate_below_threshold" in below["failures"]

    at = _metrics_precheck(si_hrms_bound_units=900, si_hrms_eligible_units=1000)
    assert at["checks"]["si_hrms_binding_rate"]["passed"] is True
    assert at["checks"]["si_hrms_binding_rate"]["value"] == pytest.approx(0.9)
    assert at["passed"] is True

    # 9/10 == 0.9 passes, 8/10 == 0.8 fails.
    assert _metrics_precheck(si_hrms_bound_units=9, si_hrms_eligible_units=10)["passed"] is True
    assert _metrics_precheck(si_hrms_bound_units=8, si_hrms_eligible_units=10)["passed"] is False

    # Zero eligible units fails closed (no SI papers / no forward units).
    zero = _metrics_precheck(si_hrms_bound_units=0, si_hrms_eligible_units=0)
    assert zero["passed"] is False
    assert "si_hrms_zero_eligible_units" in zero["failures"]


def test_precheck_hrms_inferred_from_units_and_no_si_papers_excluded(tmp_path):
    # SI paper: 10 forward units; 9 with HRMS target bound, 1 visual_only -> 0.9 pass.
    for n_bound, expected_pass in ((10, True), (9, True), (8, False)):
        root = tmp_path / f"b{n_bound}" / "skills"
        units = []
        for i in range(10):
            if i < n_bound:
                units.append(_unit(f"u{i:02d}", f"A{i:02d}"))
            else:
                units.append(_unit(
                    f"u{i:02d}", f"A{i:02d}", hrms_state="missing", hrms_status=None,
                    hrms_target={}, hrms_result={}, verification_strength="visual_only",
                ))
        # A paper without SI (like W200) must be excluded from the SI denominator.
        w200_units = [
            _unit(f"w{i:02d}", f"W{i:02d}", hrms_state="missing", hrms_status=None,
                  hrms_target={}, hrms_result={}, verification_strength="visual_only")
            for i in range(5)
        ]
        _write_state(root, "P_SI", units, docs=_si_docs("P_SI"))
        _write_state(root, "W200", w200_units, docs=_main_docs("W200"))
        res = precheck(root)
        c4 = res["checks"]["si_hrms_binding_rate"]
        assert c4["counts"]["si_hrms_eligible_units"] == 10
        assert c4["counts"]["si_hrms_bound_units"] == n_bound
        assert c4["value"] == pytest.approx(n_bound / 10)
        assert c4["passed"] is expected_pass
        assert res["passed"] is expected_pass
        assert c4["counts"]["si_papers_total"] == 1
        assert c4["counts"]["si_papers_without_si"] == 1
        assert c4["basis"] == "inferred_units"
        assert res["counts"]["green"] == n_bound
        if not expected_pass:
            assert "si_hrms_binding_rate_below_threshold" in res["failures"]
        # W200 units never count as GREEN (visual_only) and never enter SI denominator.
        assert res["counts"]["triage_lights"]["GREEN"] == n_bound
        assert res["counts"]["triage_lights"]["YELLOW"] == (10 - n_bound) + 5


def test_precheck_legacy_gt_zero_fails(tmp_path):
    root = _good_root(tmp_path, n=3)
    res = precheck(root)
    assert res["passed"] is True
    assert res["checks"]["legacy_cache_reused"]["value"] == 0

    # Metrics-declared legacy > 0 fails.
    bad = _metrics_precheck(legacy_cache_reused=1)
    assert bad["passed"] is False
    assert "legacy_cache_reused" in bad["failures"]
    assert bad["checks"]["legacy_cache_reused"]["passed"] is False
    assert bad["checks"]["legacy_cache_reused"]["value"] == 1

    # Unit-level legacy flag also fails (via cohort inference), and the unit is RED.
    root2 = tmp_path / "legacy" / "skills"
    units = [_unit("g1", "G1"), _unit("g2", "G2", legacy_cache=True)]
    _write_state(root2, "P_SI", units)
    res2 = precheck(root2)
    assert res2["passed"] is False
    assert "legacy_cache_reused" in res2["failures"]
    assert res2["checks"]["legacy_cache_reused"]["value"] == 1
    assert res2["counts"]["triage_lights"]["RED"] == 1

    # A lower declared count cannot hide unit-level legacy reuse (conservative max).
    root3 = _good_root(tmp_path / "decl", n=2)
    res3 = precheck(root3, metrics={"legacy_cache_reused": 2})
    assert res3["checks"]["legacy_cache_reused"]["value"] == 2
    assert res3["passed"] is False


def test_precheck_via_shortcut_and_skipped_steps_fail(tmp_path):
    # Metrics-only: slot rate 100% but via shortcut > 0 -> fail.
    via = _metrics_precheck(via_shortcut_units=1)
    assert via["passed"] is False
    assert "via_shortcut_units" in via["failures"]
    assert via["checks"]["forward_complete_slot_rate"]["passed"] is False

    # skipped steps > 0 -> fail.
    skipped = _metrics_precheck(skipped_steps_remaining=2)
    assert skipped["passed"] is False
    assert "skipped_steps_remaining" in skipped["failures"]

    # Unit-derived: via_node_ids and derivation.skipped_steps are detected.
    root = _good_root(tmp_path / "via", n=20)
    state_path = root / "P_SI" / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["units"][0]["via_node_ids"] = ["undrawn-node-1"]
    state["units"][0]["derivation"]["skipped_steps"] = 2
    state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    res = precheck(root)
    assert res["passed"] is False
    assert "via_shortcut_units" in res["failures"]
    assert "skipped_steps_remaining" in res["failures"]
    c2 = res["checks"]["forward_complete_slot_rate"]["counts"]
    assert c2["via_shortcut_units"] == 1
    assert c2["skipped_steps_remaining"] == 2
    assert c2["via_shortcut_units_inferred"] == 1
    assert c2["skipped_steps_remaining_inferred"] == 2
    # Slot rate itself is still 100%, so the failure is only about the shortcut.
    assert res["checks"]["forward_complete_slot_rate"]["value"] == pytest.approx(1.0)


def test_precheck_stereo_flag_not_green_and_stereo_leaks_fail(tmp_path):
    # 19 clean GREEN + 1 stereo_flag unit -> YELLOW, not GREEN; precheck still passes.
    root = tmp_path / "stereo" / "skills"
    units = [_unit(f"u{i:02d}", f"A{i:02d}") for i in range(19)]
    units.append(_unit("sf", "SF", stereo_flag=True, stereo_audit=_audit(stereo_flag=True)))
    _write_state(root, "P_SI", units)
    res = precheck(root)
    assert res["counts"]["triage_lights"] == {"GREEN": 19, "YELLOW": 1, "RED": 0}
    assert res["checks"]["green_step_verify_pass_rate"]["counts"]["green_units"] == 19
    assert res["checks"]["green_step_verify_pass_rate"]["passed"] is True
    assert res["checks"]["stereo_audit_complete"]["counts"]["green_with_stereo_flag_units"] == 0
    assert res["checks"]["stereo_audit_complete"]["counts"]["stereo_flag_units"] == 1
    assert res["passed"] is True, res["failures"]

    # Explicit leak counts (e.g. from an external sampler) fail check 5.
    for key, code in (
        ("green_with_stereo_flag_units", "stereo_flag_in_green"),
        ("green_missing_stereo_audit_units", "green_missing_stereo_audit"),
        ("green_stereo_warning_units", "green_stereo_warning"),
    ):
        leak = precheck(root, metrics={key: 1})
        assert leak["passed"] is False
        assert leak["checks"]["stereo_audit_complete"]["passed"] is False
        assert code in leak["failures"]

    # Declared GREEN total larger than classified GREEN units -> inconsistent -> fail.
    inflated = precheck(root, metrics={"triage_lights": {"GREEN": 20, "YELLOW": 0, "RED": 0}})
    assert inflated["passed"] is False
    assert "green_step_verify_below_100pct" in inflated["failures"]
    assert "green_missing_stereo_audit" in inflated["failures"]
    assert inflated["checks"]["green_step_verify_pass_rate"]["value"] == pytest.approx(19 / 20)


def test_precheck_missing_stereo_audit_yields_no_green(tmp_path):
    root = tmp_path / "noaudit" / "skills"
    units = [_unit(f"u{i:02d}", f"A{i:02d}", stereo_audit={}) for i in range(4)]
    _write_state(root, "P_SI", units)
    res = precheck(root)
    assert res["passed"] is False
    assert res["counts"]["triage_lights"]["GREEN"] == 0
    assert res["counts"]["stereo_audit_done_units"] == 0
    assert "no_green_units" in res["failures"]
    assert "stereo_audit_incomplete" in res["failures"]
    assert res["checks"]["stereo_audit_complete"]["passed"] is False

    # One unit missing step_verify is YELLOW, the other stays GREEN: precheck passes with green=1.
    root2 = tmp_path / "nostep" / "skills"
    _write_state(root2, "P_SI", [_unit("u1", "A1", step_verify={}), _unit("u2", "A2")])
    res2 = precheck(root2)
    assert res2["passed"] is True, res2["failures"]
    assert res2["counts"]["triage_lights"] == {"GREEN": 1, "YELLOW": 1, "RED": 0}
    assert res2["checks"]["green_step_verify_pass_rate"]["passed"] is True
    assert res2["checks"]["green_step_verify_pass_rate"]["counts"]["green_units"] == 1

    # Only a missing-step_verify unit -> no GREEN -> check 3 fails closed.
    root3 = tmp_path / "nostep_only" / "skills"
    _write_state(root3, "P_SI", [_unit("u1", "A1", step_verify={})])
    res3 = precheck(root3)
    assert res3["passed"] is False
    assert res3["counts"]["triage_lights"] == {"GREEN": 0, "YELLOW": 1, "RED": 0}
    assert "no_green_units" in res3["failures"]
    assert res3["checks"]["green_step_verify_pass_rate"]["passed"] is False


def test_precheck_counts_priority_and_state_summary(tmp_path):
    # counts.triage_lights / counts.legacy_cache_reused are read and flagged on mismatch.
    root = _good_root(tmp_path, n=3)
    state_path = root / "P_SI" / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["counts"] = {
        "triage_lights": {"GREEN": 3, "YELLOW": 0, "RED": 0},
        "reaction_outcome_counts": {"formed": 3, "not_formed": 0, "trace": 0, "complex_mixture": 0},
        "via_shortcut_units": 0, "skipped_steps_remaining": 0, "legacy_cache_reused": 0,
        "si_hrms_eligible_units": 3, "si_hrms_bound_units": 3,
        "stereo_audit_done_units": 3, "stereo_flag_units": 0,
        "step_verify_passed_units": 3, "step_verify_failed_units": 0,
    }
    state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")

    cohort = cohort_summary(root)
    assert cohort["declared_counts"]["si_hrms_bound_units"] == 3
    assert cohort["declared_counts"]["triage_lights"] == {"GREEN": 3, "YELLOW": 0, "RED": 0}
    res = precheck(cohort)
    assert res["passed"] is True, res["failures"]
    assert res["counts"]["si_hrms_basis"] == "inferred_units"
    assert res["checks"]["si_hrms_binding_rate"]["value"] == pytest.approx(1.0)
    assert res["warnings"] == [] or all("explicit_metrics" not in w for w in res["warnings"])

    # A declared bad count that conflicts with units is NOT hidden: conservative max.
    state["counts"]["via_shortcut_units"] = 1
    state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    res_bad = precheck(cohort_summary(root))
    assert res_bad["checks"]["forward_complete_slot_rate"]["counts"]["via_shortcut_units"] == 1
    assert "via_shortcuts" not in res_bad["failures"]
    assert "via_shortcut_units" in res_bad["failures"]
    assert res_bad["passed"] is False

    # A p6_gate state summary (no unit lists) is accepted but fails closed on unit-level gates.
    from chemex.p6_gate import gate_from_state_dirs
    gate_summary = gate_from_state_dirs(root)
    summary_res = precheck(gate_summary)
    assert summary_res["passed"] is False
    assert summary_res["counts"]["units_available"] is False
    assert "no_green_units" in summary_res["failures"]
    assert "stereo_audit_unverifiable" in summary_res["failures"]

    # Wrapper form {"state_dirs": [...], "metrics": {...}} is accepted.
    wrapped = precheck({"state_dirs": [str(root)]})
    assert wrapped["passed"] is False  # counts override above declares via=1
    assert "via_shortcut_units" in wrapped["failures"]


def test_precheck_empty_or_missing_state_fails_closed(tmp_path):
    missing = precheck(tmp_path / "does-not-exist")
    assert missing["passed"] is False
    assert "forward_slot_zero_denominator" in missing["failures"]
    assert "no_green_units" in missing["failures"]
    assert "si_hrms_zero_eligible_units" in missing["failures"]
    assert "stereo_audit_incomplete" in missing["failures"]
    assert missing["counts"]["units_available"] is True  # cohort exists but has no papers
    assert any("state_root_missing" in w for w in missing["warnings"])

    empty_paper = tmp_path / "empty" / "skills"
    _write_state(empty_paper, "P_EMPTY", [])
    res = precheck(empty_paper)
    assert res["passed"] is False
    assert res["counts"]["units_total"] == 0
    assert "no_green_units" in res["failures"]


# ---------------------------------------------------------------------------
# p6_acceptance --precheck CLI
# ---------------------------------------------------------------------------


def test_cli_precheck_json_report(tmp_path, capsys):
    root = _good_root(tmp_path, n=20)
    before = _snapshot(root)
    out = tmp_path / "reports" / "precheck.json"
    rc = p6_acceptance.main([
        "--precheck", "--state-root", str(root), "--out", str(out),
    ])
    captured = capsys.readouterr()
    assert rc == 0
    assert out.is_file()
    report = json.loads(captured.out)
    on_disk = json.loads(out.read_text(encoding="utf-8"))
    assert report == on_disk
    assert report["schema"] == "chemex.p6c-precheck-report.v1"
    assert report["mode"] == "precheck"
    assert report["passed"] is True
    assert report["blind_review_ready"] is True
    assert report["blind_review_pending"] is True
    assert report["manual_review_unlocked"] is False
    assert report["frozen"] is True
    assert report["human_confirmed"] is False
    assert report["failures"] == []
    assert "missing_gold" not in report["failures"]
    assert "missing_sample" not in report["failures"]
    assert "missing_gold" not in captured.out
    assert set(report["checks"]) == set(CHECK_KEYS)
    assert report["precheck"]["passed"] is True
    assert report["precheck"]["schema"] == "chemex.p6c-precheck.v1"
    assert report["inputs"]["mode"] == "precheck"
    assert report["inputs"]["read_only"] is True
    assert report["inputs"]["out"] == str(out.resolve())
    assert report["counts"]["triage_lights"] == {"GREEN": 20, "YELLOW": 0, "RED": 0}
    assert report["counts"]["units_total"] == 20
    assert report["cohort"]["papers_total"] == 1
    assert report["cohort"]["papers"][0]["paper_id"] == "P_SI"
    # Read-only: state directory untouched and no report written inside it.
    assert _snapshot(root) == before
    assert not (root / "P_SI" / "report.json").exists()
    assert any("Blind review is still pending" in note for note in report["notes"])

    # --strict passes (rc 0) when precheck passes.
    rc_strict = p6_acceptance.main(["--precheck", "--state-root", str(root), "--strict"])
    capsys.readouterr()
    assert rc_strict == 0


def test_cli_precheck_markdown_and_out_guard(tmp_path, capsys):
    root = _good_root(tmp_path, n=5)
    out = tmp_path / "reports" / "precheck.md"
    rc = p6_acceptance.main([
        "--precheck", "--state-root", str(root), "--format", "md", "--out", str(out),
    ])
    captured = capsys.readouterr().out
    assert rc == 0
    assert captured.startswith("# ChemEx P6-C precheck report")
    assert "**Precheck passed:** YES" in captured
    assert "**Blind review ready:** YES" in captured
    assert "**Manual review unlocked:** NO" in captured
    assert "**Blind review pending:** True" in captured
    assert "**Frozen:** True" in captured
    assert "**Human confirmed:** False" in captured
    assert "## Precheck hard gates" in captured
    assert "stereo_audit_complete" in captured
    assert "missing_gold" not in captured
    assert out.is_file()
    assert out.read_text(encoding="utf-8").startswith("# ChemEx P6-C precheck report")

    # .md --out without --format infers Markdown.
    out2 = tmp_path / "reports" / "inferred.md"
    rc2 = p6_acceptance.main(["--precheck", "--state-root", str(root), "--out", str(out2)])
    capsys.readouterr()
    assert rc2 == 0
    assert out2.read_text(encoding="utf-8").startswith("# ChemEx P6-C precheck report")

    # --out inside a state dir is refused (exit 2) and nothing is written.
    inside = root / "P_SI" / "report.json"
    rc3 = p6_acceptance.main(["--precheck", "--state-root", str(root), "--out", str(inside)])
    err = capsys.readouterr().err
    assert rc3 == 2
    assert "must not be inside" in err
    assert not inside.exists()

    # --out inside protected code dir is refused too.
    rc4 = p6_acceptance.main(["--precheck", "--state-root", str(root),
                              "--out", str(ROOT / "code" / "chemex" / "precheck_report.json")])
    err4 = capsys.readouterr().err
    assert rc4 == 2
    assert "must not be inside" in err4
    assert not (ROOT / "code" / "chemex" / "precheck_report.json").exists()


def test_cli_precheck_failure_strict_and_missing_inputs(tmp_path, capsys):
    # Failing precheck: one legacy-cache unit.
    root = tmp_path / "bad" / "skills"
    _write_state(root, "P_BAD", [_unit("u1", "A1"), _unit("u2", "A2", legacy_cache=True)])

    rc = p6_acceptance.main(["--precheck", "--state-root", str(root)])
    captured = capsys.readouterr().out
    assert rc == 0
    report = json.loads(captured)
    assert report["passed"] is False
    assert report["blind_review_ready"] is False
    assert report["manual_review_unlocked"] is False
    assert report["frozen"] is True
    assert report["human_confirmed"] is False
    assert "legacy_cache_reused" in report["failures"]
    assert "missing_gold" not in report["failures"]
    assert "missing_sample" not in report["failures"]

    # --strict exits 1 when precheck fails.
    rc_strict = p6_acceptance.main(["--precheck", "--state-root", str(root), "--strict"])
    capsys.readouterr()
    assert rc_strict == 1

    # Missing state root: report still generated (no missing_gold), rc 0 / strict rc 1.
    missing = tmp_path / "nope"
    rc_missing = p6_acceptance.main(["--precheck", "--state-root", str(missing)])
    out_missing = capsys.readouterr().out
    assert rc_missing == 0
    rep_missing = json.loads(out_missing)
    assert rep_missing["passed"] is False
    assert rep_missing["failures"]
    assert "missing_gold" not in rep_missing["failures"]
    assert "missing_sample" not in rep_missing["failures"]
    rc_missing_strict = p6_acceptance.main(["--precheck", "--state-root", str(missing), "--strict"])
    capsys.readouterr()
    assert rc_missing_strict == 1

    # --gold/--sample are ignored in precheck mode (even nonexistent paths) and noted.
    ok_root = _good_root(tmp_path / "ok", n=3)
    rc_ignored = p6_acceptance.main([
        "--precheck", "--state-root", str(ok_root),
        "--gold", str(tmp_path / "no_gold.json"), "--sample", str(tmp_path / "no_sample.json"),
    ])
    out_ignored = capsys.readouterr().out
    assert rc_ignored == 0
    rep_ok = json.loads(out_ignored)
    assert rep_ok["passed"] is True
    assert rep_ok["inputs"]["ignored_inputs"] == ["--gold", "--sample"]
    assert rep_ok["inputs"]["needs_gold"] is False and rep_ok["inputs"]["needs_sample"] is False
    assert any("precheck_ignores" in w for w in rep_ok["warnings"])


def test_cli_precheck_module_entrypoint(tmp_path):
    root = _good_root(tmp_path, n=4)
    proc = subprocess.run(
        [sys.executable, "-m", "chemex.scripts.p6_acceptance", "--precheck", "--state-root", str(root)],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=90,
    )
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert report["schema"] == "chemex.p6c-precheck-report.v1"
    assert report["passed"] is True
    assert report["blind_review_ready"] is True
    assert report["manual_review_unlocked"] is False
    assert report["frozen"] is True
    assert report["human_confirmed"] is False


def test_reported_denominator_requires_evidence_and_overrides_old_counts(tmp_path):
    absent = dict(hrms_state="missing", hrms_target={}, hrms_status=None, hrms_result={},
                  verification_strength="visual_only", product_label="B")
    proof = {"doc_id": "P-si", "pages": [4], "reason": "used crude", "product_label": "B",
             "status": "HRMS_NOT_REPORTED"}
    units = [_unit("a", "A"), _unit("b", "B", **absent, hrms_reporting_evidence=proof),
             _unit("c", "C", **absent), _unit("d", "D", hrms_status="MISMATCH"),
             _unit("e", "E", **absent, hrms_reporting_evidence=proof,
                   si_hrms_match={"status": "ambiguous"})]
    _write_state(tmp_path, "P", units, docs=_si_docs("P"))
    path = tmp_path / "P" / "state.json"
    doc = json.loads(path.read_text(encoding="utf8"))
    doc["counts"] = {"si_hrms_bound_units": 5, "si_hrms_eligible_units": 5}
    path.write_text(json.dumps(doc), encoding="utf8")
    summary = cohort_summary(tmp_path)
    paper = summary["papers"][0]
    assert paper["si_hrms"]["not_reported"] == 1
    assert paper["si_hrms"]["unbound"] == 2
    assert next(x for x in paper["units"] if x["label"] == "D")["light"] == "RED"
    result = precheck(summary)
    assert result["counts"]["reported_hrms_bind_rate"] == 1 / 4
    assert result["counts"]["global_hrms_coverage"] == 1 / 5
    assert not result["checks"]["si_hrms_binding_rate"]["passed"]
