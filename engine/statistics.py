from __future__ import annotations
import json
from chemex.engine.si_index import reporting_status, HRMS_MATCH, HRMS_MISMATCH, HRMS_UNBOUND, HRMS_NOT_REPORTED
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from chemex.engine.diagnostics import (
    COHORT_SCHEMA,
    LIGHTS,
    OUTCOMES,
    TIERS,
    _DECLARED_DICT_KEYS,
    _DECLARED_SCALAR_KEYS,
    _STRUCTURAL_KEYS,
    _as_float,
    _as_int,
    _dedupe,
    _missing_slots,
    _utc_now,
)
from chemex.engine.classification import (
    _load_state_docs,
    _paper_has_si,
    _unit_via_shortcut,
    classify_units,
)


def _unit_has_valence_error(unit: Mapping[str, Any]) -> bool:
    sv = unit.get("step_verify")
    if isinstance(sv, Mapping):
        layers = sv.get("layers")
        if isinstance(layers, Mapping):
            val = layers.get("valence")
            if isinstance(val, Mapping) and val.get("passed") is False:
                return True
        if "VALENCE_INVALID" in (sv.get("failures") or ()):
            return True
    codes = unit.get("gap_codes") or ()
    return any(str(c).upper() in ("VALENCE_INVALID", "INVALID_SMILES") for c in codes)


def _unit_has_anchored_conditions(unit: Mapping[str, Any]) -> bool:
    cond = unit.get("conditions")
    has_cond = False
    if isinstance(cond, Mapping):
        has_cond = any(str(v or "").strip() for v in cond.values())
    elif isinstance(cond, str):
        has_cond = bool(cond.strip())
    if not has_cond:
        has_cond = bool(str(unit.get("conditions_raw") or "").strip())
    ev = unit.get("evidence")
    has_anchor = isinstance(ev, Sequence) and not isinstance(ev, (str, bytes)) and any(
        isinstance(e, Mapping)
        and bool(e.get("doc_id"))
        and e.get("page") is not None
        and bool(e.get("quote") or e.get("bbox"))
        for e in ev
    )
    return has_cond and has_anchor


def _unit_skipped_steps(unit: Mapping[str, Any]) -> int:
    deriv = unit.get("derivation") if isinstance(unit.get("derivation"), Mapping) else {}
    for container in (deriv, unit):
        for key in ("skipped_steps", "skipped_steps_remaining"):
            value = _as_int(container.get(key))
            if value is not None and value > 0:
                return value
    return 0


def _summarise_paper(doc: Mapping[str, Any]) -> dict[str, Any]:
    paper_id = str(doc.get("paper_id") or "unknown")
    units: list[Mapping[str, Any]] = list(doc.get("units") or [])
    meta: Mapping[str, Any] = doc.get("meta") if isinstance(doc.get("meta"), Mapping) else {}
    state: Mapping[str, Any] = doc.get("state") if isinstance(doc.get("state"), Mapping) else {}
    counts: Mapping[str, Any] = doc.get("counts") if isinstance(doc.get("counts"), Mapping) else {}
    warnings: list[str] = list(doc.get("warnings") or [])
    triage = classify_units(units, meta)
    info_by_index = triage["units"]

    outcome_counts = {key: 0 for key in OUTCOMES}
    outcome_unknown: dict[str, int] = {}
    tier_counts = {key: 0 for key in TIERS}
    tier_unset = 0
    for item in info_by_index:
        outcome = item.get("reaction_outcome")
        if outcome in outcome_counts:
            outcome_counts[outcome] += 1
        else:
            outcome_unknown[str(outcome)] = outcome_unknown.get(str(outcome), 0) + 1
        tier = item.get("provenance_tier")
        if tier in tier_counts:
            tier_counts[tier] += 1
        else:
            tier_unset += 1

    missing_by_index: dict[int, list[str]] = {}
    for index, unit in enumerate(units):
        missing_by_index[index] = _missing_slots(unit)
    forward_indices = [i for i, it in enumerate(info_by_index) if it.get("forward")]
    complete_indices = [i for i in forward_indices if not missing_by_index.get(i)]
    forward_units = len(forward_indices)
    forward_complete = len(complete_indices)
    forward_rate = (forward_complete / forward_units) if forward_units > 0 else None
    for item in info_by_index:
        idx = item["index"]
        item["missing_slots"] = list(missing_by_index.get(idx) or [])
        item["forward_complete"] = bool(item.get("forward") and not missing_by_index.get(idx))

    green_items = [it for it in info_by_index if it.get("light") == "GREEN"]
    green_units = len(green_items)
    green_step_passed = sum(1 for it in green_items if it.get("step_verify_passed") is True)
    green_step_missing = sum(
        1 for it in green_items
        if it.get("step_verify_passed") is not True and not it.get("step_verify_present")
    )
    green_step_failed = sum(
        1 for it in green_items
        if it.get("step_verify_passed") is not True and it.get("step_verify_present")
    )
    all_step_present = sum(1 for it in info_by_index if it.get("step_verify_present"))
    all_step_passed = sum(1 for it in info_by_index if it.get("step_verify_passed") is True)
    all_step_failed = sum(1 for it in info_by_index if it.get("step_verify_present") and it.get("step_verify_passed") is False)
    all_step_unknown = sum(
        1 for it in info_by_index if it.get("step_verify_present") and it.get("step_verify_passed") is None
    )
    step_verify = {
        "units_with_step_verify": all_step_present,
        "present": all_step_present,
        "missing": len(units) - all_step_present,
        "passed": all_step_passed,
        "failed": all_step_failed,
        "unknown": all_step_unknown + (len(units) - all_step_present),
        "green_units": green_units,
        "green_passed": green_step_passed,
        "green_missing": green_step_missing,
        "green_failed": green_step_failed,
        "green_pass_rate": (green_step_passed / green_units) if green_units > 0 else None,
        "pass_rate": (all_step_passed / len(units)) if units else None,
    }

    bridged_indices = [i for i, it in enumerate(info_by_index) if it.get("provenance_tier") == "INFERRED_BRIDGED"]
    bridged_closed = sum(1 for i in bridged_indices if info_by_index[i].get("bridge_closed") is True)
    bridged_not_closed = len(bridged_indices) - bridged_closed
    bridged_resolved = sum(
        1 for i in bridged_indices
        if info_by_index[i].get("bridge_closed") is not True and info_by_index[i].get("bridge_resolved") is True
    )
    inferred_bridge = {
        "total": len(bridged_indices),
        "closed": bridged_closed,
        "not_closed": bridged_not_closed,
        "resolved_not_closed": bridged_resolved,
        "unresolved": bridged_not_closed - bridged_resolved,
        "closure_rate": (bridged_closed / len(bridged_indices)) if bridged_indices else None,
    }

    hrms = {"target": 0, "bound": 0, "match": 0, "mismatch": 0, "formula_mismatch": 0,
            "pending": 0, "none": 0}
    for item in info_by_index:
        verdict = item.get("hrms_verdict")
        target = bool(item.get("hrms_target_present"))
        if target:
            hrms["target"] += 1
        if verdict in {"match", "mismatch"}:
            hrms["bound"] += 1
        elif target:
            hrms["bound"] += 1
        if verdict == "match":
            hrms["match"] += 1
        elif verdict == "mismatch":
            hrms["mismatch"] += 1
            if item.get("hrms_formula_mismatch"):
                hrms["formula_mismatch"] += 1
        elif verdict == "pending":
            hrms["pending"] += 1
        else:
            hrms["none"] += 1

    has_si = _paper_has_si(meta, state)
    statuses = Counter(info_by_index[i].get("hrms_status", HRMS_UNBOUND)
                       for i in forward_indices if has_si)
    si_inferred_match = statuses[HRMS_MATCH]
    si_inferred_mismatch = statuses[HRMS_MISMATCH]
    si_inferred_pending = statuses[HRMS_UNBOUND]
    si_inferred_eligible = si_inferred_match + si_inferred_mismatch + si_inferred_pending
    si_inferred_bound = si_inferred_match
    declared_si_eligible = _as_int(counts.get("si_hrms_eligible_units"))
    declared_si_bound = _as_int(counts.get("si_hrms_bound_units"))
    si_eligible, si_bound = si_inferred_eligible, si_inferred_bound
    si_basis = "inferred_units" if has_si else "not_applicable"
    global_matches = sum(item.get("hrms_status") == HRMS_MATCH for item in info_by_index)
    si_hrms = {
        "paper_has_si": bool(has_si),
        "eligible": int(si_eligible or 0),
        "bound": int(si_bound or 0),
        "match": si_inferred_match,
        "mismatch": si_inferred_mismatch,
        "pending": si_inferred_pending,
        "unbound": si_inferred_pending,
        "not_reported": statuses[HRMS_NOT_REPORTED],
        "global_matches": global_matches,
        "global_hrms_coverage": global_matches / len(units) if units else None,
        "reported_hrms_bind_rate": si_bound / si_eligible if si_eligible else None,
        "binding_rate": (si_bound / si_eligible) if si_eligible else None,
        "eligible_inferred": si_inferred_eligible,
        "bound_inferred": si_inferred_bound,
        "basis": si_basis,
    }

    legacy_inferred = sum(1 for it in info_by_index if it.get("legacy_cache_reused"))
    declared_legacy = _as_int(counts.get("legacy_cache_reused"))
    if declared_legacy is None:
        declared_legacy = _as_int(counts.get("legacy_cache_units"))
    if declared_legacy is None:
        legacy_eff = legacy_inferred
    elif units:
        legacy_eff = max(declared_legacy, legacy_inferred)
    else:
        legacy_eff = declared_legacy

    via_inferred = sum(1 for unit in units if _unit_via_shortcut(unit))
    skipped_inferred = sum(_unit_skipped_steps(unit) for unit in units)
    declared_via = _as_int(counts.get("via_shortcut_units"))
    declared_skipped = _as_int(counts.get("skipped_steps_remaining"))
    if declared_via is None:
        via_eff = via_inferred
    else:
        via_eff = max(declared_via, via_inferred) if units else declared_via
    if declared_skipped is None:
        skipped_eff = skipped_inferred
    else:
        skipped_eff = max(declared_skipped, skipped_inferred) if units else declared_skipped

    stereo_done_inferred = sum(1 for it in info_by_index if it.get("stereo_audit_done"))
    stereo_flag_inferred = sum(1 for it in info_by_index if it.get("stereo_flag"))
    declared_stereo_done = _as_int(counts.get("stereo_audit_done_units"))
    declared_stereo_flag = _as_int(counts.get("stereo_flag_units"))
    if declared_stereo_done is None:
        stereo_done_eff = stereo_done_inferred
    else:
        stereo_done_eff = min(declared_stereo_done, stereo_done_inferred) if units else declared_stereo_done
    if declared_stereo_flag is None:
        stereo_flag_eff = stereo_flag_inferred
    else:
        stereo_flag_eff = max(declared_stereo_flag, stereo_flag_inferred) if units else declared_stereo_flag
    stereo = {
        "stereo_audit_done_units": int(stereo_done_eff),
        "stereo_audit_done_inferred": stereo_done_inferred,
        "stereo_audit_done_rate": (stereo_done_eff / len(units)) if units else None,
        "stereo_flag_units": int(stereo_flag_eff),
        "stereo_flag_inferred": stereo_flag_inferred,
        "stereo_audit_missing_units": max(0, len(units) - int(stereo_done_eff)),
    }

    if declared_legacy is not None and units and declared_legacy != legacy_inferred:
        warnings.append(f"counts_legacy_cache_reused_mismatch:declared={declared_legacy}!={legacy_inferred}")
    if declared_via is not None and units and declared_via != via_inferred:
        warnings.append(f"counts_via_shortcut_units_mismatch:declared={declared_via}!={via_inferred}")
    if declared_skipped is not None and units and declared_skipped != skipped_inferred:
        warnings.append(f"counts_skipped_steps_remaining_mismatch:declared={declared_skipped}!={skipped_inferred}")
    if declared_stereo_done is not None and units and declared_stereo_done != stereo_done_inferred:
        warnings.append(f"counts_stereo_audit_done_mismatch:declared={declared_stereo_done}!={stereo_done_inferred}")
    if declared_stereo_flag is not None and units and declared_stereo_flag != stereo_flag_inferred:
        warnings.append(f"counts_stereo_flag_mismatch:declared={declared_stereo_flag}!={stereo_flag_inferred}")
    if has_si and declared_si_eligible is not None and units and declared_si_eligible != si_inferred_eligible:
        warnings.append(f"counts_si_hrms_eligible_mismatch:declared={declared_si_eligible}!={si_inferred_eligible}")
    if has_si and declared_si_bound is not None and units and declared_si_bound != si_inferred_bound:
        warnings.append(f"counts_si_hrms_bound_mismatch:declared={declared_si_bound}!={si_inferred_bound}")

    lights = dict(triage["lights"])
    declared_lights = counts.get("triage_lights") if isinstance(counts.get("triage_lights"), Mapping) else None
    if declared_lights is not None:
        norm_declared = {k: _as_int(declared_lights.get(k)) or 0 for k in LIGHTS}
        if norm_declared != lights:
            warnings.append(
                "counts_triage_lights_mismatch:declared=" + json.dumps(norm_declared, sort_keys=True)
                + "!=inferred=" + json.dumps(lights, sort_keys=True)
            )

    declared_block: dict[str, Any] = {}
    for key in _DECLARED_SCALAR_KEYS:
        if key in counts and counts.get(key) is not None:
            value = _as_int(counts.get(key))
            if value is not None:
                declared_block[key] = value
    for key in _DECLARED_DICT_KEYS:
        if isinstance(counts.get(key), Mapping):
            declared_block[key] = dict(counts[key])

    valence_invalid_units = sum(
        1
        for unit, item in zip(units, info_by_index)
        if _unit_has_valence_error(unit)
        or "VALENCE_INVALID" in (item.get("step_verify_failures") or ())
        or any("step_verify_layer:valence" in str(r) for r in (item.get("reasons") or ()))
    )
    conditions_eligible_units = len(forward_indices)
    conditions_anchored_units = sum(
        1 for i in forward_indices if _unit_has_anchored_conditions(units[i])
    )
    flagged_units_inferred = sum(
        1 for item in info_by_index if item.get("light") in {"YELLOW", "RED"}
    )

    return {
        "paper_id": paper_id,
        "state_dir": doc.get("state_dir"),
        "state_source": doc.get("state_source"),
        "units_total": len(units),
        "forward_units": forward_units,
        "forward_eligible_reactions": forward_units,
        "forward_complete_reactions": forward_complete,
        "forward_complete_slot_rate": forward_rate,
        "forward_missing_slot_counts": dict(Counter(
            slot for i in forward_indices for slot in (missing_by_index.get(i) or [])
        )),
        "formed_units": outcome_counts["formed"],
        "outcome_counts": {**outcome_counts, **({"unknown": outcome_unknown} if outcome_unknown else {})},
        "outcome_unknown": outcome_unknown,
        "lights": lights,
        "green": lights["GREEN"],
        "yellow": lights["YELLOW"],
        "red": lights["RED"],
        "tiers": {**tier_counts, **({"UNSET": tier_unset} if tier_unset else {})},
        "step_verify": step_verify,
        "inferred_bridge": inferred_bridge,
        "inferred_bridged_units": len(bridged_indices),
        "inferred_bridge_closed_units": bridged_closed,
        "inferred_bridge_closure_rate": inferred_bridge["closure_rate"],
        "hrms": hrms,
        "si_hrms": si_hrms,
        "si_hrms_eligible_units": si_hrms["eligible"],
        "si_hrms_bound_units": si_hrms["bound"],
        "legacy_cache_reused": int(legacy_eff or 0),
        "legacy_cache_reused_inferred": legacy_inferred,
        "via_shortcut_units": int(via_eff or 0),
        "via_shortcut_units_inferred": via_inferred,
        "skipped_steps_remaining": int(skipped_eff or 0),
        "skipped_steps_remaining_inferred": skipped_inferred,
        "stereo_audit_done_units": stereo["stereo_audit_done_units"],
        "stereo_audit_done_rate": stereo["stereo_audit_done_rate"],
        "stereo_flag_units": stereo["stereo_flag_units"],
        "valence_invalid_units": valence_invalid_units,
        "conditions_eligible_units": conditions_eligible_units,
        "conditions_anchored_units": conditions_anchored_units,
        "flagged_units": flagged_units_inferred,
        "stereo": stereo,
        "declared": declared_block,
        "warnings": _dedupe(warnings),
        "units": info_by_index,
    }


def _empty_totals() -> dict[str, Any]:
    return {
        "papers_total": 0,
        "units_total": 0,
        "lights": {k: 0 for k in LIGHTS},
        "green": 0, "yellow": 0, "red": 0,
        "forward_units": 0,
        "forward_eligible_reactions": 0,
        "forward_complete_reactions": 0,
        "forward_complete_slot_rate": None,
        "formed_units": 0,
        "outcome_counts": {key: 0 for key in OUTCOMES},
        "tiers": {key: 0 for key in TIERS},
        "step_verify": {
            "units_with_step_verify": 0, "present": 0, "missing": 0, "passed": 0, "failed": 0,
            "unknown": 0, "green_units": 0, "green_passed": 0, "green_missing": 0,
            "green_failed": 0, "green_pass_rate": None, "pass_rate": None,
        },
        "inferred_bridge": {"total": 0, "closed": 0, "not_closed": 0, "resolved_not_closed": 0,
                            "unresolved": 0, "closure_rate": None},
        "inferred_bridged_units": 0, "inferred_bridge_closed_units": 0,
        "inferred_bridge_closure_rate": None,
        "hrms": {"target": 0, "bound": 0, "match": 0, "mismatch": 0, "formula_mismatch": 0,
                 "pending": 0, "none": 0},
        "si_hrms": {"papers_with_si": 0, "papers_without_si": 0, "eligible": 0, "bound": 0,
                    "match": 0, "mismatch": 0, "pending": 0, "unbound": 0, "not_reported": 0, "global_matches": 0, "binding_rate": None},
        "si_hrms_eligible_units": 0, "si_hrms_bound_units": 0, "si_hrms_binding_rate": None,
        "legacy_cache_reused": 0, "via_shortcut_units": 0, "skipped_steps_remaining": 0,
        "stereo_audit_done_units": 0, "stereo_audit_done_rate": None, "stereo_flag_units": 0,
        "valence_invalid_units": 0, "conditions_eligible_units": 0, "conditions_anchored_units": 0,
        "flagged_units": 0,
    }


def _aggregate(papers: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    totals = _empty_totals()
    if not papers:
        return totals
    totals["papers_total"] = len(papers)
    totals["units_total"] = sum(int(p.get("units_total") or 0) for p in papers)
    lights = {k: 0 for k in LIGHTS}
    for p in papers:
        for k in LIGHTS:
            lights[k] += int((p.get("lights") or {}).get(k) or 0)
        for k in OUTCOMES:
            totals["outcome_counts"][k] += int((p.get("outcome_counts") or {}).get(k) or 0)
        for k in TIERS:
            totals["tiers"][k] += int((p.get("tiers") or {}).get(k) or 0)
        if (p.get("tiers") or {}).get("UNSET"):
            totals["tiers"]["UNSET"] = totals["tiers"].get("UNSET", 0) + int(p["tiers"]["UNSET"])
        for k in ("forward_units", "forward_eligible_reactions", "forward_complete_reactions",
                  "formed_units", "inferred_bridged_units", "inferred_bridge_closed_units",
                  "si_hrms_eligible_units", "si_hrms_bound_units",
                  "legacy_cache_reused", "via_shortcut_units", "skipped_steps_remaining",
                  "stereo_audit_done_units", "stereo_flag_units",
                  "valence_invalid_units", "conditions_eligible_units", "conditions_anchored_units",
                  "flagged_units"):
            totals[k] = int(totals.get(k) or 0) + int(p.get(k) or 0)
        for k in ("units_with_step_verify", "present", "missing", "passed", "failed", "unknown",
                  "green_units", "green_passed", "green_missing", "green_failed"):
            totals["step_verify"][k] += int((p.get("step_verify") or {}).get(k) or 0)
        ib = p.get("inferred_bridge") or {}
        for k in ("total", "closed", "not_closed", "resolved_not_closed", "unresolved"):
            totals["inferred_bridge"][k] += int(ib.get(k) or 0)
        for k in ("target", "bound", "match", "mismatch", "formula_mismatch", "pending", "none"):
            totals["hrms"][k] += int((p.get("hrms") or {}).get(k) or 0)
        si = p.get("si_hrms") or {}
        if si.get("paper_has_si"):
            totals["si_hrms"]["papers_with_si"] += 1
        else:
            totals["si_hrms"]["papers_without_si"] += 1
        for k in ("match", "mismatch", "pending", "unbound", "not_reported", "global_matches"):
            totals["si_hrms"][k] += int(si.get(k) or 0)
    totals["lights"] = lights
    totals["green"], totals["yellow"], totals["red"] = lights["GREEN"], lights["YELLOW"], lights["RED"]
    fe = totals["forward_eligible_reactions"]
    fc = totals["forward_complete_reactions"]
    totals["forward_complete_slot_rate"] = (fc / fe) if fe > 0 else None
    totals["step_verify"]["green_pass_rate"] = (
        totals["step_verify"]["green_passed"] / totals["step_verify"]["green_units"]
        if totals["step_verify"]["green_units"] > 0 else None
    )
    totals["step_verify"]["pass_rate"] = (
        totals["step_verify"]["passed"] / totals["units_total"] if totals["units_total"] > 0 else None
    )
    total_bridged = totals["inferred_bridge"]["total"]
    totals["inferred_bridge"]["closure_rate"] = (
        totals["inferred_bridge"]["closed"] / total_bridged if total_bridged > 0 else None
    )
    totals["inferred_bridge_closure_rate"] = totals["inferred_bridge"]["closure_rate"]
    totals["si_hrms"]["eligible"] = totals["si_hrms_eligible_units"]
    totals["si_hrms"]["bound"] = totals["si_hrms_bound_units"]
    totals["si_hrms"]["binding_rate"] = (
        totals["si_hrms_bound_units"] / totals["si_hrms_eligible_units"]
        if totals["si_hrms_eligible_units"] > 0 else None
    )
    totals["si_hrms_binding_rate"] = totals["si_hrms"]["binding_rate"]
    totals["reported_hrms_bind_rate"] = totals["si_hrms_binding_rate"]
    totals["global_hrms_coverage"] = (totals["si_hrms"]["global_matches"] / totals["units_total"]
                                      if totals["units_total"] else None)
    totals["stereo_audit_done_rate"] = (
        totals["stereo_audit_done_units"] / totals["units_total"] if totals["units_total"] > 0 else None
    )
    return totals


def _state_root_strings(state_dirs: Any) -> list[str]:
    if state_dirs is None:
        return []
    if isinstance(state_dirs, (str, Path)):
        return [str(Path(state_dirs))]
    if isinstance(state_dirs, Mapping):
        return []
    try:
        return [str(Path(p)) for p in state_dirs if isinstance(p, (str, Path))]
    except TypeError:
        return []


def cohort_summary(state_dirs: Any) -> dict[str, Any]:
    """Read P6 state dirs (state.json / state.sqlite3, read-only) into a cohort view.

    Per paper: units_total, forward/formed, outcome counts, GREEN/YELLOW/RED,
    tiers, step_verify pass counts, inferred bridge closure, HRMS target/bound/
    match/mismatch, SI HRMS eligible/bound, legacy_cache_reused,
    via_shortcut_units, skipped_steps_remaining.  No gold is guessed.
    """
    docs, dirs, missing_roots, warnings = _load_state_docs(state_dirs)
    papers = [_summarise_paper(doc) for doc in docs]
    for paper in papers:
        warnings.extend(paper.get("warnings") or [])
    totals = _aggregate(papers)

    declared_scalars: dict[str, int] = {}
    declared_dicts: dict[str, dict[str, Any]] = {}
    declared_keys: set[str] = set()
    key_papers: dict[str, int] = {}
    for paper in papers:
        block = paper.get("declared") or {}
        for key, value in block.items():
            if isinstance(value, Mapping):
                target = declared_dicts.setdefault(key, {})
                for k, v in value.items():
                    iv = _as_int(v)
                    if iv is not None:
                        target[k] = int(target.get(k, 0)) + iv
                declared_keys.add(key)
                key_papers[key] = key_papers.get(key, 0) + 1
            else:
                iv = _as_int(value)
                if iv is not None:
                    declared_scalars[key] = int(declared_scalars.get(key, 0)) + iv
                    declared_keys.add(key)
                    key_papers[key] = key_papers.get(key, 0) + 1
    # Only trust a declared aggregate when every paper contributed it; a
    # partially migrated cohort falls back to per-paper effective values
    # (declared where present, unit-inferred otherwise) for that key.
    partial = sorted(k for k, n in key_papers.items() if n < len(papers))
    for key in partial:
        warnings.append(f"declared_counts_partial:{key}:{key_papers[key]}/{len(papers)}")
        declared_scalars.pop(key, None)
        declared_dicts.pop(key, None)
        declared_keys.discard(key)
    declared_counts = {**declared_scalars, **declared_dicts}

    # Green unit detail for precheck (from per-paper classified unit lists).
    green_units_detail: list[dict[str, Any]] = []
    for paper in papers:
        for item in paper.get("units") or []:
            if item.get("light") != "GREEN":
                continue
            green_units_detail.append({
                "paper_id": paper.get("paper_id"),
                "unit_uid": item.get("unit_uid"),
                "label": item.get("label"),
                "step_verify_present": item.get("step_verify_present"),
                "step_verify_passed": item.get("step_verify_passed"),
                "stereo_flag": item.get("stereo_flag"),
                "stereo_audit_done": item.get("stereo_audit_done"),
                "stereo_warning_entries": item.get("stereo_warning_entries") or [],
            })
    totals["green_units_detail"] = green_units_detail
    totals["inferred_green_units"] = len(green_units_detail)

    return {
        "schema": COHORT_SCHEMA,
        "generated_at": _utc_now(),
        "state_roots": _state_root_strings(state_dirs),
        "state_dirs": dirs,
        "missing_state_roots": missing_roots,
        "state_available": bool(papers),
        "papers_total": len(papers),
        "units_total": sum(int(p.get("units_total") or 0) for p in papers),
        "totals": totals,
        "counts": totals,
        "declared_counts": declared_counts,
        "declared_keys": sorted(declared_keys),
        "papers": papers,
        "warnings": _dedupe(warnings),
        "notes": [
            "Read-only: state.json / state.sqlite3 are opened for reading only; nothing is written.",
            "No gold structure accuracy or blind false-pass result is inferred here.",
            "Negative outcomes (not_formed / trace / complex_mixture) never count as forward/positive or GREEN.",
            "SI HRMS eligibility applies only to papers with an SI document; papers without SI are excluded.",
        ],
    }


# ---------------------------------------------------------------------------
# precheck
# ---------------------------------------------------------------------------


def _flatten_metric_source(mapping: Any) -> dict[str, Any]:
    """Flatten a user-supplied metrics/counts mapping (nested counts allowed)."""
    if not isinstance(mapping, Mapping):
        return {}
    out: dict[str, Any] = {}
    nested = mapping.get("counts")
    if isinstance(nested, Mapping):
        out.update(dict(nested))
    for key, value in mapping.items():
        if key in _STRUCTURAL_KEYS:
            continue
        out[key] = value
    return out


def _parse_rate_scalar(value: Any) -> float | None:
    """0..1 fraction, or (1,100] / trailing % as percentage."""
    is_percent = isinstance(value, str) and value.strip().endswith("%")
    f = _as_float(value)
    if f is None or f < 0:
        return None
    if is_percent:
        return f / 100.0 if f <= 100 else None
    if f <= 1.0:
        return f
    if f <= 100.0:
        return f / 100.0
    return None


def _parse_forward_override(declared: Mapping[str, Any]) -> tuple[int | None, int | None, float | None]:
    """Return explicit (eligible, complete, rate) forward-slot overrides if any."""
    eligible = _as_int(declared.get("forward_eligible_reactions", declared.get("forward_eligible")))
    complete = _as_int(declared.get("forward_complete_reactions", declared.get("forward_complete")))
    rate: float | None = None
    raw = declared.get("forward_complete_slot_rate")
    if isinstance(raw, Mapping):
        e2 = _as_int(raw.get("eligible_reactions", raw.get("eligible")))
        c2 = _as_int(raw.get("complete_reactions", raw.get("complete")))
        if e2 is not None:
            eligible = e2
        if c2 is not None:
            complete = c2
        for key in ("rate", "value", "ratio"):
            if raw.get(key) is not None:
                rate = _parse_rate_scalar(raw.get(key))
                break
        if rate is None and raw.get("percent") is not None:
            p = _as_float(raw.get("percent"))
            rate = p / 100.0 if p is not None and 0 <= p <= 100 else None
    elif raw is not None:
        rate = _parse_rate_scalar(raw)
    if eligible is not None and complete is not None and eligible > 0:
        rate = complete / eligible
    return eligible, complete, rate
