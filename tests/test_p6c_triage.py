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
