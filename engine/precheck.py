from __future__ import annotations
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from chemex.engine.diagnostics import (
    CHECK_KEYS,
    COHORT_SCHEMA,
    LIGHTS,
    PRECHECK_SCHEMA,
    THRESHOLDS,
    _EPS,
    _as_int,
    _dedupe,
    _utc_now,
)
from chemex.engine.statistics import (
    _aggregate,
    _empty_totals,
    _flatten_metric_source,
    _parse_forward_override,
    cohort_summary,
)


def _looks_like_cohort(mapping: Mapping[str, Any]) -> bool:
    if mapping.get("schema") == COHORT_SCHEMA:
        return True
    papers = mapping.get("papers")
    if isinstance(papers, list) and isinstance(mapping.get("totals"), Mapping):
        return True
    if isinstance(papers, list) and papers and all(isinstance(p, Mapping) and "units" in p for p in papers):
        return True
    return False


def _looks_like_gate_summary(mapping: Mapping[str, Any]) -> bool:
    if mapping.get("schema") == "chemex.p6-state-summary.v1":
        return True
    papers = mapping.get("papers")
    if not isinstance(papers, list):
        return False
    if "state_available" in mapping or "coverage" in mapping or "slots" in mapping:
        return True
    return bool(papers and all(isinstance(p, Mapping) and "legacy" in p and "units" not in p for p in papers))


TIER_B_THRESHOLDS: dict[str, Any] = {
    "legacy_cache_reused": 0,
    "valence_invalid_units": 0,
    "conditions_anchored_rate": 1.0,
    "flagged_reviewed_rate": 1.0,
    "stratified_sample_rate": 0.20,
}
TIER_B_CHECK_KEYS = (
    "legacy_cache_reused",
    "valence_conservation",
    "conditions_anchored",
    "full_graph_expansion",
    "si_hrms_binding_rate",
    "review_sampling_coverage",
)


def _normalize_tier(tier: str | None) -> str:
    raw = str(tier or "tier_a").strip().casefold().replace("-", "_")
    if raw in ("tier_a", "a"):
        return "tier_a"
    if raw in ("tier_b", "b"):
        return "tier_b"
    raise ValueError(f"unsupported precheck tier: {tier!r} (expected 'tier_a' or 'tier_b')")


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


def _tier_b_precheck(
    cohort: Mapping[str, Any] | None,
    papers: Sequence[Mapping[str, Any]],
    totals: Mapping[str, Any],
    declared: Mapping[str, Any],
    explicit_keys: set[str],
    warnings: list[str],
) -> dict[str, Any]:
    units: list[Mapping[str, Any]] = []
    if cohort is not None:
        for p in papers:
            for u in (p.get("units") or ()):
                if isinstance(u, Mapping):
                    units.append(u)
    # Note: cohort_summary returns classified unit records, not always raw units.
    # Explicit counts in `metrics`/`counts` always take precedence when supplied.
    def _d_int(*keys: str) -> int | None:
        for k in keys:
            if k in declared and declared[k] is not None:
                v = _as_int(declared[k])
                if v is not None:
                    return v
        return None

    def _d_float(*keys: str) -> float | None:
        for k in keys:
            if k in declared and declared[k] is not None:
                try:
                    return float(declared[k])
                except (TypeError, ValueError):
                    return None
        return None

    units_total = _d_int("units_total")
    if units_total is None:
        units_total = int(totals.get("units_total") or len(units))

    legacy_decl = _d_int("legacy_cache_reused", "legacy_cache_units")
    legacy_inf = int(totals.get("legacy_cache_reused") or 0) if cohort else None
    if legacy_decl is not None and legacy_inf is not None:
        legacy_eff = max(legacy_decl, legacy_inf)
    else:
        legacy_eff = legacy_decl if legacy_decl is not None else legacy_inf

    val_invalid = _d_int("valence_invalid_units")
    if val_invalid is None and cohort is not None:
        if "valence_invalid_units" in totals:
            val_invalid = int(totals.get("valence_invalid_units") or 0)
        else:
            val_invalid = sum(
                1
                for u in units
                if _unit_has_valence_error(u)
                or "VALENCE_INVALID" in (u.get("step_verify_failures") or ())
                or any("step_verify_layer:valence" in str(r) for r in (u.get("reasons") or ()))
            )

    formed_units = [u for u in units if u.get("positive") is True or u.get("reaction_outcome") == "formed"]
    cond_eligible = _d_int("conditions_eligible_units", "forward_eligible_reactions")
    cond_anchored = _d_int("conditions_anchored_units")
    if cond_eligible is None and cohort is not None and "conditions_eligible_units" in totals:
        cond_eligible = int(totals.get("conditions_eligible_units") or 0)
    if cond_anchored is None and cohort is not None and "conditions_anchored_units" in totals:
        cond_anchored = int(totals.get("conditions_anchored_units") or 0)
    if cond_eligible is None and cohort is not None and formed_units and any("conditions" in u or "evidence" in u for u in formed_units):
        cond_eligible = len(formed_units)
        cond_anchored = sum(1 for u in formed_units if _unit_has_anchored_conditions(u))
    cond_rate = (cond_anchored / cond_eligible) if (cond_eligible and cond_anchored is not None and cond_eligible > 0) else None

    flagged_total = _d_int("flagged_units")
    if flagged_total is None and cohort is not None and "flagged_units" in totals:
        flagged_total = int(totals.get("flagged_units") or 0)
    flagged_reviewed = _d_int("flagged_reviewed_units")
    sample_eligible = _d_int("sample_eligible_units", "non_flagged_units")
    sample_reviewed = _d_int("stratified_sampled_units", "sampled_reviewed_units")
    sample_rate = _d_float("stratified_sample_rate")
    if sample_rate is None and sample_eligible and sample_reviewed is not None and sample_eligible > 0:
        sample_rate = sample_reviewed / sample_eligible
    flagged_rate = (
        1.0 if flagged_total == 0
        else (flagged_reviewed / flagged_total) if (flagged_total and flagged_reviewed is not None and flagged_total > 0)
        else None
    )

    checks: dict[str, dict[str, Any]] = {}
    failures: list[str] = []
    failure_details: dict[str, str] = {}

    def _fail(code: str, detail: str) -> None:
        if code not in failure_details:
            failures.append(code)
            failure_details[code] = detail

    c1 = legacy_eff is not None and legacy_eff == 0
    if not c1:
        _fail("legacy_cache_reused" if legacy_eff is not None else "legacy_cache_metrics_missing",
              f"legacy_cache_reused={legacy_eff}; must be 0")
    checks["legacy_cache_reused"] = {
        "passed": bool(c1), "value": legacy_eff, "threshold": 0, "operator": "==",
        "detail": f"legacy_cache_reused={legacy_eff}",
    }

    c2 = val_invalid is not None and val_invalid == 0
    if not c2:
        _fail("valence_invalid_units" if val_invalid is not None else "valence_metrics_missing",
              f"valence_invalid_units={val_invalid}; must be 0")
    checks["valence_conservation"] = {
        "passed": bool(c2), "value": val_invalid, "threshold": 0, "operator": "==",
        "detail": f"valence_invalid_units={val_invalid} (must be 0)",
    }

    c3 = cond_rate is not None and cond_rate + _EPS >= TIER_B_THRESHOLDS["conditions_anchored_rate"]
    if not c3:
        code = (
            "conditions_anchored_zero_denominator" if cond_eligible == 0
            else "conditions_anchored_metrics_missing" if cond_rate is None
            else "conditions_anchored_below_threshold"
        )
        _fail(code, f"conditions_anchored={cond_anchored}/{cond_eligible} (must be 100%)")
    checks["conditions_anchored"] = {
        "passed": bool(c3), "value": cond_rate, "threshold": TIER_B_THRESHOLDS["conditions_anchored_rate"],
        "operator": ">=",
        "detail": f"conditions_anchored={cond_anchored}/{cond_eligible} (raw conditions + doc/page/quote or bbox)",
    }

    checks["full_graph_expansion"] = {
        "passed": True, "waived": True, "status": "waived",
        "value": totals.get("via_shortcut_units") if cohort else declared.get("via_shortcut_units"),
        "threshold": None, "operator": "waived",
        "detail": "tier_b waives via/skipped full-scheme expansion gate",
    }
    checks["si_hrms_binding_rate"] = {
        "passed": True, "waived": True, "status": "waived",
        "value": (
            totals["si_hrms_bound_units"] / totals["si_hrms_eligible_units"]
            if cohort and totals.get("si_hrms_eligible_units") else None
        ),
        "threshold": None, "operator": "waived",
        "detail": "tier_b waives 90% SI HRMS gate; HRMS matches/mismatches still surface for review",
    }

    c6 = (
        flagged_rate is not None and flagged_rate + _EPS >= TIER_B_THRESHOLDS["flagged_reviewed_rate"]
        and sample_rate is not None and sample_rate + _EPS >= TIER_B_THRESHOLDS["stratified_sample_rate"]
    )
    if flagged_rate is None:
        _fail("tier_b_flagged_review_metrics_missing", "flagged_units / flagged_reviewed_units missing; fails closed")
    elif flagged_rate + _EPS < 1.0:
        _fail("tier_b_flagged_not_fully_reviewed", f"flagged reviewed {flagged_reviewed}/{flagged_total} < 1.0")
    if sample_rate is None:
        _fail("tier_b_stratified_sample_metrics_missing", "stratified_sample_rate missing; requires >= 0.20")
    elif sample_rate + _EPS < 0.20:
        _fail("tier_b_stratified_sample_below_threshold", f"stratified_sample_rate={sample_rate:.4f} < 0.20")
    checks["review_sampling_coverage"] = {
        "passed": bool(c6), "value": sample_rate, "threshold": TIER_B_THRESHOLDS["stratified_sample_rate"],
        "operator": ">=",
        "detail": f"flagged_reviewed_rate={flagged_rate} (must be 1.0), stratified_sample_rate={sample_rate} (>= 0.20)",
        "counts": {
            "flagged_units": flagged_total, "flagged_reviewed_units": flagged_reviewed,
            "sample_eligible_units": sample_eligible, "stratified_sampled_units": sample_reviewed,
        },
    }

    passed = all(bool(checks[k]["passed"]) for k in TIER_B_CHECK_KEYS)
    return {
        "schema": PRECHECK_SCHEMA,
        "tier": "tier_b",
        "generated_at": _utc_now(),
        "passed": bool(passed),
        "checks": checks,
        "failures": failures,
        "failure_details": failure_details,
        "counts": {
            "papers_total": int(totals.get("papers_total") or len(papers)),
            "units_total": units_total,
            "legacy_cache_reused": legacy_eff,
            "valence_invalid_units": val_invalid,
            "conditions_eligible_units": cond_eligible,
            "conditions_anchored_units": cond_anchored,
            "flagged_units": flagged_total,
            "flagged_reviewed_units": flagged_reviewed,
            "stratified_sample_rate": sample_rate,
            "explicit_metric_keys": sorted(explicit_keys),
        },
        "notes": [
            "Tier-B precheck waives full-graph expansion (via/skipped) and 90% SI HRMS gating only.",
            "Valence conservation, raw condition anchoring, negative-outcome retention, 100% flagged review, and >=20% stratified sampling remain mandatory.",
            "manual_review_unlocked=false, frozen=true, human_confirmed=false; human confirmation in :8765 is still required.",
        ],
        "warnings": _dedupe(warnings),
        "thresholds": dict(TIER_B_THRESHOLDS),
    }


def precheck(
    state: Any = None,
    metrics: Any = None,
    *,
    state_summary: Any = None,
    counts: Any = None,
    tier: str = "tier_a",
) -> dict[str, Any]:
    """Evaluate P6-C precheck gates (read-only, pure).

    Defaults to ``tier="tier_a"`` (the strict 5-gate P6-C gold-standard contract).
    ``tier="tier_b"`` waives full-scheme expansion and the 90% SI HRMS gate while
    enforcing legacy_cache_reused==0, valence conservation, raw condition anchoring,
    100% flagged review, and >=20% stratified sampling.

    state may be a state root / list of roots / state.json|state.sqlite3 path,
    a cohort_summary() mapping, a p6_gate state summary mapping, a metrics
    mapping, or a wrapper like {"state_dirs": [...], "metrics": {...}}.
    metrics / counts override declared aggregates (e.g. forward counts,
    si_hrms_bound_units, triage_lights).  For a passing check 2/4 with metrics
    only, supply via_shortcut_units and skipped_steps_remaining explicitly.
    """
    tier_norm = _normalize_tier(tier)
    src = state_summary if state_summary is not None else state
    cohort: Mapping[str, Any] | None = None
    gate_summary: Mapping[str, Any] | None = None
    inline: dict[str, Any] = {}
    warnings: list[str] = []

    if src is None:
        pass
    elif isinstance(src, Mapping):
        if _looks_like_cohort(src):
            cohort = src
        elif _looks_like_gate_summary(src):
            gate_summary = src
        elif any(k in src for k in ("state_summary", "cohort", "state_dirs", "state_roots", "state_root")):
            nested = src.get("state_summary") if src.get("state_summary") is not None else src.get("cohort")
            if isinstance(nested, Mapping):
                if _looks_like_cohort(nested):
                    cohort = nested
                elif _looks_like_gate_summary(nested):
                    gate_summary = nested
            else:
                dirs = src.get("state_dirs") or src.get("state_roots") or src.get("state_root")
                if dirs is not None:
                    cohort = cohort_summary(dirs)
            for key in ("metrics", "counts"):
                if isinstance(src.get(key), Mapping):
                    inline.update(_flatten_metric_source(src.get(key)))
        else:
            inline = _flatten_metric_source(src)
    elif isinstance(src, (str, Path)):
        cohort = cohort_summary(src)
    elif isinstance(src, (list, tuple, set)):
        cohort = cohort_summary(list(src))
    else:
        warnings.append("precheck_state_input_unrecognized")

    if isinstance(state_summary, Mapping) and state_summary is not src:
        for key in ("metrics", "counts"):
            if isinstance(state_summary.get(key), Mapping):
                inline.update(_flatten_metric_source(state_summary.get(key)))

    papers: list[Mapping[str, Any]] = []
    totals: dict[str, Any] = _empty_totals()
    declared: dict[str, Any] = {}
    units_available = False
    if cohort is not None:
        papers = list(cohort.get("papers") or [])
        totals = dict(cohort.get("totals") or _aggregate(papers))
        declared.update(cohort.get("declared_counts") or {})
        units_available = True
        warnings.extend(cohort.get("warnings") or [])
        if not cohort.get("state_available", True):
            warnings.append("state_unavailable")
    elif gate_summary is not None:
        papers = list(gate_summary.get("papers") or [])
        units_available = any(isinstance(p.get("units"), list) and p.get("units") for p in papers)
        # Reconstruct limited declared aggregates from a p6_gate state summary.
        legacy_declared = (gate_summary.get("legacy") or {}).get("legacy_cache_used")
        if isinstance(legacy_declared, int):
            declared["legacy_cache_units"] = legacy_declared
        for p in papers:
            for key, value in (p.get("reported_counts") or {}).items():
                if key == "legacy_cache_units" and isinstance(value, int):
                    declared["legacy_cache_units"] = int(declared.get("legacy_cache_units", 0)) + value
        warnings.append("gate_summary_without_units_falling_back_to_declared_counts")
        if not papers:
            warnings.append("state_unavailable")
    else:
        warnings.append("no_state_or_summary_supplied")

    # Merge explicit metrics / counts (highest precedence).
    metrics_flat = _flatten_metric_source(metrics)
    counts_flat = _flatten_metric_source(counts)
    for source in (inline, metrics_flat, counts_flat):
        if source:
            declared.update(source)
    explicit_keys = set(inline) | set(metrics_flat) | set(counts_flat)
    if explicit_keys:
        warnings.append("explicit_metrics_override_declared_counts:" + ",".join(sorted(explicit_keys)))

    if not cohort and not gate_summary and not declared:
        warnings.append("precheck_metrics_missing")

    if tier_norm == "tier_b":
        return _tier_b_precheck(cohort, papers, totals, declared, explicit_keys, warnings)

    # ---- resolve aggregates -------------------------------------------------
    inferred = {
        "legacy_cache_reused": int(totals.get("legacy_cache_reused") or 0) if cohort else None,
        "via_shortcut_units": int(totals.get("via_shortcut_units") or 0) if cohort else None,
        "skipped_steps_remaining": int(totals.get("skipped_steps_remaining") or 0) if cohort else None,
        "forward_eligible_reactions": int(totals.get("forward_eligible_reactions") or 0) if cohort else None,
        "forward_complete_reactions": int(totals.get("forward_complete_reactions") or 0) if cohort else None,
        "si_hrms_eligible_units": int(totals.get("si_hrms_eligible_units") or 0) if cohort else None,
        "si_hrms_bound_units": int(totals.get("si_hrms_bound_units") or 0) if cohort else None,
        "stereo_audit_done_units": int(totals.get("stereo_audit_done_units") or 0) if cohort else None,
        "stereo_flag_units": int(totals.get("stereo_flag_units") or 0) if cohort else None,
    }

    def _declared_int(*keys: str) -> int | None:
        for key in keys:
            if key in declared and declared.get(key) is not None:
                value = _as_int(declared.get(key))
                if value is not None:
                    return value
                if isinstance(declared.get(key), bool):
                    return 1 if declared.get(key) else 0
        return None

    units_total = _as_int(declared.get("units_total"))
    if units_total is None:
        units_total = int(totals.get("units_total") or 0)

    # 1) legacy cache reuse
    legacy_decl = _declared_int("legacy_cache_reused", "legacy_cache_units")
    legacy_inf = inferred["legacy_cache_reused"]
    if legacy_decl is not None and legacy_inf is not None:
        legacy_eff = max(legacy_decl, legacy_inf)
        if legacy_decl != legacy_inf:
            warnings.append(f"legacy_cache_reused_conservative:declared={legacy_decl},inferred={legacy_inf}")
    elif legacy_decl is not None:
        legacy_eff = legacy_decl
    else:
        legacy_eff = legacy_inf
    legacy_basis = "counts+units" if (legacy_decl is not None and legacy_inf is not None and units_available) else (
        "counts" if legacy_decl is not None and not units_available else
        "inferred_units" if legacy_inf is not None else "missing"
    )

    # 2) forward complete slot rate + shortcut checks
    fwd_override = _parse_forward_override(declared)
    if fwd_override[0] is not None and fwd_override[1] is not None and fwd_override[0] > 0:
        fwd_eligible, fwd_complete, fwd_rate = fwd_override
        fwd_basis = "explicit_metrics"
    elif fwd_override[2] is not None:
        fwd_eligible, fwd_complete, fwd_rate = fwd_override
        fwd_basis = "explicit_rate"
    elif cohort is not None:
        fwd_eligible = inferred["forward_eligible_reactions"]
        fwd_complete = inferred["forward_complete_reactions"]
        fwd_rate = (fwd_complete / fwd_eligible) if fwd_eligible and fwd_eligible > 0 else None
        fwd_basis = "inferred_units"
    else:
        fwd_eligible = fwd_complete = fwd_rate = None
        fwd_basis = "missing"
    if fwd_override[0] == 0 and fwd_override[1] is not None:
        fwd_eligible, fwd_complete, fwd_rate, fwd_basis = 0, fwd_override[1], None, "explicit_metrics"

    via_decl = _declared_int("via_shortcut_units")
    via_inf = inferred["via_shortcut_units"]
    if via_decl is not None and via_inf is not None:
        via_eff = max(via_decl, via_inf)
        via_basis = "counts+units" if units_available else "counts"
    else:
        via_eff = via_decl if via_decl is not None else via_inf
        via_basis = "counts" if via_decl is not None else ("inferred_units" if via_inf is not None else "missing")
    skipped_decl = _declared_int("skipped_steps_remaining")
    skipped_inf = inferred["skipped_steps_remaining"]
    if skipped_decl is not None and skipped_inf is not None:
        skipped_eff = max(skipped_decl, skipped_inf)
        skipped_basis = "counts+units" if units_available else "counts"
    else:
        skipped_eff = skipped_decl if skipped_decl is not None else skipped_inf
        skipped_basis = "counts" if skipped_decl is not None else ("inferred_units" if skipped_inf is not None else "missing")

    # 3) GREEN step-verify pass rate (+ inferred bridge closure rate)
    green_detail: list[Mapping[str, Any]] = list(totals.get("green_units_detail") or []) if cohort else []
    inferred_green_count = len(green_detail)
    declared_lights_raw = declared.get("triage_lights")
    declared_lights: dict[str, int] | None = None
    if isinstance(declared_lights_raw, Mapping):
        declared_lights = {k: int(_as_int(declared_lights_raw.get(k)) or 0) for k in LIGHTS}
    elif isinstance(declared_lights_raw, (list, tuple)) and len(declared_lights_raw) == 3:
        parts = [_as_int(x) for x in declared_lights_raw]
        if all(x is not None for x in parts):
            declared_lights = {k: int(v) for k, v in zip(LIGHTS, parts)}
    inferred_lights = dict(totals.get("lights") or {k: 0 for k in LIGHTS}) if cohort else None
    if declared_lights is not None:
        lights_eff = declared_lights
    elif inferred_lights is not None:
        lights_eff = inferred_lights
    else:
        lights_eff = {k: 0 for k in LIGHTS}
    if declared_lights is not None and inferred_lights is not None and declared_lights != inferred_lights:
        warnings.append(
            "triage_lights_declared_vs_inferred:declared=" + json.dumps(declared_lights, sort_keys=True)
            + ",inferred=" + json.dumps(inferred_lights, sort_keys=True)
        )
    green_units_total = declared_lights["GREEN"] if declared_lights is not None else inferred_green_count
    if declared_lights is None and "green_units" in declared:
        maybe = _as_int(declared.get("green_units"))
        if maybe is not None:
            green_units_total = maybe
    inferred_green_verified = sum(1 for g in green_detail if g.get("step_verify_passed") is True)
    inferred_green_missing_step = sum(
        1 for g in green_detail
        if g.get("step_verify_passed") is not True and not g.get("step_verify_present")
    )
    inferred_green_failed_step = sum(
        1 for g in green_detail
        if g.get("step_verify_passed") is not True and g.get("step_verify_present")
    )
    if units_available:
        green_verified = inferred_green_verified
        green_unbacked = max(0, green_units_total - inferred_green_count)
        green_step_missing_eff = inferred_green_missing_step + green_unbacked
        green_step_failed_eff = inferred_green_failed_step
        green_step_basis = "units" + ("+declared_lights" if declared_lights is not None else "")
    else:
        green_verified = _declared_int(
            "green_step_verify_passed_units", "green_unit_step_verify_passed",
            "green_step_verify_passed",
        )
        green_step_missing_eff = _declared_int("green_step_verify_missing_units", "green_step_verify_missing")
        green_step_failed_eff = _declared_int("green_step_verify_failed_units", "green_step_verify_failed")
        green_unbacked = 0
        green_step_basis = "declared" if green_verified is not None else "unverifiable"
    green_step_rate: float | None = None
    if green_units_total > 0 and green_verified is not None:
        green_step_rate = green_verified / green_units_total
    green_step_missing_or_failed = (
        max(0, green_units_total - green_verified) if green_verified is not None else None
    )

    bridged_total = int(totals.get("inferred_bridged_units") or 0) if cohort else _declared_int("inferred_bridged_units")
    bridged_closed = int(totals.get("inferred_bridge_closed_units") or 0) if cohort else _declared_int("inferred_bridge_closed_units")
    if bridged_total is None:
        bridged_total = 0
    if bridged_closed is None:
        bridged_closed = 0
    closure_rate = (bridged_closed / bridged_total) if bridged_total > 0 else None

    # 4) SI HRMS binding rate
    si_decl_eligible = _declared_int("si_hrms_eligible_units")
    si_decl_bound = _declared_int("si_hrms_bound_units")
    si_inf_eligible = inferred["si_hrms_eligible_units"]
    si_inf_bound = inferred["si_hrms_bound_units"]
    if cohort:
        si_eligible, si_bound = si_inf_eligible, si_inf_bound
        si_basis = "inferred_units"
    else:
        si_eligible, si_bound = si_decl_eligible, si_decl_bound
        si_basis = "counts" if None not in (si_eligible, si_bound) else "missing"
    if si_eligible is not None and si_bound is not None and not 0 <= si_bound <= si_eligible:
        warnings.append("invalid_si_hrms_counts")
        si_bound = None
    si_rate = (si_bound / si_eligible) if (si_eligible and si_bound is not None and si_eligible > 0) else None
    si_papers = int((totals.get("si_hrms") or {}).get("papers_with_si") or 0) if cohort else _declared_int("si_papers_total")
    if si_papers is None:
        si_papers = 0
    si_no_papers = int((totals.get("si_hrms") or {}).get("papers_without_si") or 0) if cohort else 0

    # 5) stereo audit completeness
    stereo_done_decl = _declared_int("stereo_audit_done_units")
    stereo_done_inf = inferred["stereo_audit_done_units"]
    if stereo_done_decl is not None and stereo_done_inf is not None and units_available:
        stereo_done_eff = min(stereo_done_decl, stereo_done_inf)
    else:
        stereo_done_eff = stereo_done_decl if stereo_done_decl is not None else stereo_done_inf
    stereo_flag_decl = _declared_int("stereo_flag_units")
    stereo_flag_inf = inferred["stereo_flag_units"]
    if stereo_flag_decl is not None and stereo_flag_inf is not None and units_available:
        stereo_flag_eff = max(stereo_flag_decl, stereo_flag_inf)
    else:
        stereo_flag_eff = stereo_flag_decl if stereo_flag_decl is not None else stereo_flag_inf
    stereo_done_rate = (stereo_done_eff / units_total) if (stereo_done_eff is not None and units_total > 0) else None
    ratio_100 = bool(units_total > 0 and stereo_done_eff is not None and stereo_done_eff >= units_total)

    inferred_leak_flag = sum(1 for g in green_detail if g.get("stereo_flag"))
    inferred_leak_missing_audit = sum(1 for g in green_detail if not g.get("stereo_audit_done"))
    inferred_leak_warning = sum(1 for g in green_detail if g.get("stereo_warning_entries"))
    explicit_leak_flag = _declared_int("green_with_stereo_flag_units", "green_stereo_flag_units")
    explicit_leak_missing = _declared_int("green_missing_stereo_audit_units", "green_missing_audit_units")
    explicit_leak_warning = _declared_int("green_stereo_warning_units", "green_with_stereo_warning_units")
    green_unbacked_leak = max(0, green_units_total - inferred_green_count) if units_available else 0
    if units_available:
        leak_flag = max(inferred_leak_flag, explicit_leak_flag or 0)
        leak_missing = max(inferred_leak_missing_audit + green_unbacked_leak, explicit_leak_missing or 0)
        leak_warning = max(inferred_leak_warning, explicit_leak_warning or 0)
        leak_known = True
    else:
        if explicit_leak_flag is None and explicit_leak_missing is None and explicit_leak_warning is None:
            leak_flag = leak_missing = leak_warning = 0
            leak_known = False
        else:
            leak_flag = explicit_leak_flag or 0
            leak_missing = explicit_leak_missing or 0
            leak_warning = explicit_leak_warning or 0
            leak_known = True
    if explicit_leak_flag or explicit_leak_missing or explicit_leak_warning:
        warnings.append("explicit_green_stereo_leak_counts_supplied")
    all_green_audited = bool(green_units_total > 0 and leak_missing == 0)

    # ---- checks -------------------------------------------------------------
    checks: dict[str, dict[str, Any]] = {}
    failures: list[str] = []
    failure_details: dict[str, str] = {}

    def _fail(code: str, detail: str) -> None:
        if code not in failure_details:
            failures.append(code)
            failure_details[code] = detail

    # check 1: legacy cache
    c1_pass = legacy_eff is not None and legacy_eff == 0
    if legacy_eff is None:
        _fail("legacy_cache_metrics_missing", "legacy_cache_reused is neither declared in counts nor inferable from units")
        c1_detail = "legacy_cache_reused unavailable (no state units and no declared count); fails closed"
    elif legacy_eff > 0:
        _fail("legacy_cache_reused", f"{legacy_eff} unit(s) reused a legacy structure cache; must be 0")
        c1_detail = f"legacy_cache_reused={legacy_eff} > 0"
    else:
        c1_detail = f"legacy_cache_reused=0 (basis={legacy_basis})"
    checks["legacy_cache_reused"] = {
        "passed": bool(c1_pass), "value": legacy_eff, "threshold": 0, "operator": "==",
        "detail": c1_detail, "basis": legacy_basis,
        "counts": {"legacy_cache_reused": legacy_eff, "declared": legacy_decl, "inferred": legacy_inf},
    }

    # check 2: forward complete slot rate + via/skipped
    c2_pass = True
    if fwd_rate is None:
        c2_pass = False
        _fail("forward_slot_zero_denominator" if fwd_eligible == 0 else "forward_slot_metrics_missing",
              "no eligible forward reactions / no forward slot counts; fails closed")
    elif fwd_rate + _EPS < THRESHOLDS["forward_complete_slot_rate"]:
        c2_pass = False
        _fail("forward_slot_rate_below_threshold",
              f"forward complete_slot_rate {fwd_complete}/{fwd_eligible} = {fwd_rate:.4f} < 0.95")
    if via_eff is None:
        c2_pass = False
        _fail("via_shortcut_units_missing", "via_shortcut_units not declared and not inferable from units")
    elif via_eff > 0:
        c2_pass = False
        _fail("via_shortcut_units", f"via_shortcut_units={via_eff} > 0 (shortcut arrows bypass drawn steps)")
    if skipped_eff is None:
        c2_pass = False
        _fail("skipped_steps_remaining_missing", "skipped_steps_remaining not declared and not inferable from units")
    elif skipped_eff > 0:
        c2_pass = False
        _fail("skipped_steps_remaining", f"skipped_steps_remaining={skipped_eff} > 0")
    rate_text = f"{fwd_complete}/{fwd_eligible} = {fwd_rate:.4f}" if fwd_rate is not None else "missing"
    c2_detail = (
        f"forward complete_slot_rate {rate_text} (threshold >= 0.95, basis={fwd_basis}); "
        f"via_shortcut_units={via_eff} (must be 0); skipped_steps_remaining={skipped_eff} (must be 0)"
    )
    checks["forward_complete_slot_rate"] = {
        "passed": bool(c2_pass), "value": fwd_rate, "threshold": THRESHOLDS["forward_complete_slot_rate"],
        "operator": ">=", "detail": c2_detail, "basis": fwd_basis,
        "counts": {
            "forward_eligible_reactions": fwd_eligible, "forward_complete_reactions": fwd_complete,
            "forward_complete_slot_rate": fwd_rate, "via_shortcut_units": via_eff,
            "skipped_steps_remaining": skipped_eff, "via_shortcut_units_basis": via_basis,
            "skipped_steps_remaining_basis": skipped_basis,
            "via_shortcut_units_declared": via_decl, "via_shortcut_units_inferred": via_inf,
            "skipped_steps_remaining_declared": skipped_decl, "skipped_steps_remaining_inferred": skipped_inf,
        },
    }

    # check 3: GREEN step-verify pass rate + inferred bridge closure report
    c3_pass = bool(green_units_total > 0 and green_verified is not None and green_verified == green_units_total)
    if green_units_total <= 0:
        _fail("no_green_units", "no GREEN units available for blind review (GREEN step-verify pass rate undefined; fails closed)")
    elif green_verified is None:
        _fail("green_step_verify_unverifiable",
              "GREEN units exist but step_verify status is not inferable from units or declared counts")
    elif green_verified != green_units_total:
        _fail("green_step_verify_below_100pct",
              f"GREEN step-verify pass rate {green_verified}/{green_units_total} < 1.0; GREEN must have step_verify.passed=True")
    closure_text = f"{bridged_closed}/{bridged_total} = {closure_rate:.4f}" if closure_rate is not None else "n/a (no INFERRED_BRIDGED units)"
    c3_detail = (
        f"GREEN step-verify pass {green_verified if green_verified is not None else 'missing'}/{green_units_total}"
        f" (must be 100%, basis={green_step_basis}); inferred_bridge closure rate {closure_text}"
    )
    checks["green_step_verify_pass_rate"] = {
        "passed": c3_pass, "value": green_step_rate, "threshold": 1.0, "operator": "==",
        "detail": c3_detail, "basis": green_step_basis,
        "counts": {
            "green_units": green_units_total, "green_step_verify_passed_units": green_verified,
            "green_step_verify_missing_units": green_step_missing_eff,
            "green_step_verify_failed_units": green_step_failed_eff,
            "green_step_verify_missing_or_failed_units": green_step_missing_or_failed,
            "green_step_verify_pass_rate": green_step_rate,
            "inferred_bridged_units": bridged_total, "inferred_bridge_closed_units": bridged_closed,
            "inferred_bridge_closure_rate": closure_rate,
            "inferred_green_units": inferred_green_count,
        },
    }

    # check 4: SI HRMS binding rate
    c4_pass = bool(si_eligible and si_eligible > 0 and si_rate is not None and si_rate + _EPS >= THRESHOLDS["si_hrms_binding_rate"])
    if si_eligible is None or si_bound is None:
        _fail("si_hrms_metrics_missing", "si_hrms_bound_units / si_hrms_eligible_units unavailable")
    elif si_eligible == 0:
        _fail("si_hrms_zero_eligible_units",
              "no eligible forward units in SI-bearing papers; SI HRMS binding rate denominator is zero (fails closed; W200/no-SI excluded)")
    elif si_rate is not None and si_rate + _EPS < THRESHOLDS["si_hrms_binding_rate"]:
        _fail("si_hrms_binding_rate_below_threshold",
              f"SI HRMS binding rate {si_bound}/{si_eligible} = {si_rate:.4f} < 0.90")
    si_rate_text = f"{si_bound}/{si_eligible} = {si_rate:.4f}" if si_rate is not None else "missing"
    c4_detail = (
        f"SI HRMS match/reported = {si_rate_text} (threshold >= 0.90, basis={si_basis}); "
        f"SI papers={si_papers}, non-SI papers excluded={si_no_papers}"
    )
    checks["si_hrms_binding_rate"] = {
        "passed": bool(c4_pass), "value": si_rate, "threshold": THRESHOLDS["si_hrms_binding_rate"],
        "operator": ">=", "detail": c4_detail, "basis": si_basis,
        "counts": {
            "si_hrms_bound_units": si_bound, "si_hrms_eligible_units": si_eligible,
            "si_hrms_binding_rate": si_rate, "si_hrms_bound_declared": si_decl_bound,
            "si_hrms_eligible_declared": si_decl_eligible, "si_hrms_bound_inferred": si_inf_bound,
            "si_hrms_eligible_inferred": si_inf_eligible, "si_papers_total": si_papers,
            "si_papers_without_si": si_no_papers,
            "si_hrms_match_units": (totals.get("si_hrms") or {}).get("match") if cohort else None,
            "si_hrms_mismatch_units": (totals.get("si_hrms") or {}).get("mismatch") if cohort else None,
        },
    }

    # check 5: stereo audit completeness / no stereo leak into GREEN
    c5_pass = True
    if not leak_known:
        c5_pass = False
        _fail("stereo_audit_unverifiable",
              "no units and no explicit green stereo-leak counts; cannot prove stereo_flag/warnings are excluded from GREEN")
    if leak_flag > 0:
        c5_pass = False
        _fail("stereo_flag_in_green", f"{leak_flag} GREEN unit(s) carry stereo_flag")
    if leak_missing > 0:
        c5_pass = False
        _fail("green_missing_stereo_audit", f"{leak_missing} GREEN unit(s) lack a completed stereo_audit")
    if leak_warning > 0:
        c5_pass = False
        _fail("green_stereo_warning", f"{leak_warning} GREEN unit(s) carry stereo warning entries")
    if green_unbacked_leak > 0:
        _fail("green_light_counts_inconsistent",
              f"declared/config GREEN total {green_units_total} exceeds classified GREEN units {inferred_green_count}")
    if leak_known and leak_flag == 0 and leak_missing == 0 and leak_warning == 0 and green_unbacked_leak == 0:
        if not ratio_100 and not all_green_audited:
            c5_pass = False
            _fail("stereo_audit_incomplete",
                  f"stereo_audit_done_units {stereo_done_eff}/{units_total} is not 100% and there are no GREEN units proving all GREEN audited")
    c5_detail = (
        f"stereo_audit_done {stereo_done_eff if stereo_done_eff is not None else 'missing'}/{units_total}"
        f" (ratio={stereo_done_rate if stereo_done_rate is not None else 'n/a'}; 100% or all GREEN audited); "
        f"stereo_flag_units={stereo_flag_eff if stereo_flag_eff is not None else 'missing'}; "
        f"GREEN leaks: stereo_flag={leak_flag}, missing_audit={leak_missing}, warnings={leak_warning}, unbacked={green_unbacked_leak}"
    )
    checks["stereo_audit_complete"] = {
        "passed": bool(c5_pass), "value": stereo_done_rate, "threshold": THRESHOLDS["stereo_audit_done_rate"],
        "operator": ">=", "detail": c5_detail,
        "basis": "units+counts" if units_available else ("declared" if leak_known else "unverifiable"),
        "counts": {
            "units_total": units_total, "stereo_audit_done_units": stereo_done_eff,
            "stereo_audit_done_rate": stereo_done_rate, "stereo_flag_units": stereo_flag_eff,
            "green_units": green_units_total,
            "green_with_stereo_flag_units": leak_flag,
            "green_missing_stereo_audit_units": leak_missing,
            "green_stereo_warning_units": leak_warning,
            "green_unbacked_units": green_unbacked_leak,
            "ratio_100": ratio_100, "all_green_audited": all_green_audited,
            "stereo_audit_done_inferred": stereo_done_inf, "stereo_audit_done_declared": stereo_done_decl,
            "stereo_flag_declared": stereo_flag_decl, "stereo_flag_inferred": stereo_flag_inf,
        },
    }

    passed = all(bool(checks[key]["passed"]) for key in CHECK_KEYS)
    flat_counts: dict[str, Any] = {
        "papers_total": int(totals.get("papers_total") or len(papers)),
        "units_total": units_total,
        "triage_lights": lights_eff,
        "green": lights_eff["GREEN"], "yellow": lights_eff["YELLOW"], "red": lights_eff["RED"],
        "green_units_inferred": inferred_green_count,
        "legacy_cache_reused": legacy_eff,
        "legacy_cache_reused_basis": legacy_basis,
        "forward_eligible_reactions": fwd_eligible,
        "forward_complete_reactions": fwd_complete,
        "forward_complete_slot_rate": fwd_rate,
        "forward_basis": fwd_basis,
        "via_shortcut_units": via_eff,
        "skipped_steps_remaining": skipped_eff,
        "green_step_verify_passed_units": green_verified,
        "green_step_verify_missing_units": green_step_missing_eff,
        "green_step_verify_failed_units": green_step_failed_eff,
        "green_step_verify_missing_or_failed_units": green_step_missing_or_failed,
        "green_step_verify_pass_rate": green_step_rate,
        "green_unbacked_units": green_unbacked_leak,
        "inferred_bridged_units": bridged_total,
        "inferred_bridge_closed_units": bridged_closed,
        "inferred_bridge_closure_rate": closure_rate,
        "si_hrms_bound_units": si_bound,
        "si_hrms_eligible_units": si_eligible,
        "si_hrms_binding_rate": si_rate,
        "si_hrms_basis": si_basis,
        "reported_hrms_bind_rate": si_rate,
        "global_hrms_coverage": totals.get("global_hrms_coverage") if cohort else None,
        "hrms_unbound_units": totals["si_hrms"]["unbound"] if cohort else None,
        "hrms_not_reported_units": totals["si_hrms"]["not_reported"] if cohort else None,
        "si_papers_total": si_papers,
        "si_papers_without_si": si_no_papers,
        "si_hrms_match_units": (totals.get("si_hrms") or {}).get("match") if cohort else None,
        "si_hrms_mismatch_units": (totals.get("si_hrms") or {}).get("mismatch") if cohort else None,
        "stereo_audit_done_units": stereo_done_eff,
        "stereo_audit_done_rate": stereo_done_rate,
        "stereo_flag_units": stereo_flag_eff,
        "green_with_stereo_flag_units": leak_flag,
        "green_missing_stereo_audit_units": leak_missing,
        "green_stereo_warning_units": leak_warning,
        "units_available": units_available,
        "declared_keys_used": sorted(str(k) for k in declared),
        "explicit_metric_keys": sorted(explicit_keys),
    }
    for key in ("outcome_counts", "tiers", "step_verify", "hrms"):
        if cohort is not None:
            flat_counts[key] = totals.get(key)

    notes = [
        "Precheck only: gold structure accuracy and blind false-pass rate are NOT evaluated here.",
        "Blind review is still pending; precheck.passed only means blind_review_ready, never manual_review_unlocked.",
        "manual_review_unlocked=false, frozen=true, human_confirmed=false; a human must confirm rows in the loopback workbench.",
        "Not_formed / trace / complex_mixture are negative outcomes: never positive, never GREEN, and excluded from forward slot-rate denominator.",
        "GREEN requires step_verify.passed=True plus a completed stereo_audit with no stereo_flag / stereo warning; missing step_verify is at best YELLOW.",
        "SI HRMS binding gate applies only to papers with an SI document; papers without SI (e.g. W200) are excluded from the denominator.",
        "Thresholds: legacy_cache_reused==0; forward complete_slot_rate>=0.95 with via_shortcut_units==0 and skipped_steps_remaining==0; GREEN step-verify pass rate==100%; SI HRMS binding>=0.90; stereo audit 100% or all GREEN audited.",
        "A zero denominator fails closed (forward slots, GREEN units, SI HRMS eligible units).",
        "State counts are preferred where present; missing values are inferred from units and flagged in warnings.",
    ]
    return {
        "schema": PRECHECK_SCHEMA,
        "generated_at": _utc_now(),
        "passed": bool(passed),
        "checks": checks,
        "failures": failures,
        "failure_details": failure_details,
        "counts": flat_counts,
        "notes": notes,
        "warnings": _dedupe(warnings),
        "thresholds": dict(THRESHOLDS),
    }


__all__ = [
    "SCHEMA", "UNITS_SCHEMA", "COHORT_SCHEMA", "PRECHECK_SCHEMA",
    "LIGHTS", "OUTCOMES", "NEGATIVE_OUTCOMES", "TIERS", "VERIFICATION_STRENGTHS",
    "THRESHOLDS", "CHECK_KEYS",
    "classify_unit", "classify_units", "cohort_summary", "precheck",
]
