from __future__ import annotations
import math
from chemex.engine.si_index import reporting_status, HRMS_MATCH, HRMS_MISMATCH, HRMS_UNBOUND, HRMS_NOT_REPORTED
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any


try:  # p6_gate is stdlib-only; guard the import so triage stays usable alone.
    from chemex.engine import gates as _gate
except Exception:  # pragma: no cover - defensive
    _gate = None

try:  # p6_graph may pull optional dependencies; use only when available.
    from chemex.engine import graph_model as _graph
except Exception:  # pragma: no cover - defensive
    _graph = None

SCHEMA = "chemex.p6c.triage.v1"
UNITS_SCHEMA = "chemex.p6c.triage-units.v1"
COHORT_SCHEMA = "chemex.p6c-cohort.v1"
PRECHECK_SCHEMA = "chemex.p6c-precheck.v1"

LIGHTS = ("GREEN", "YELLOW", "RED")
OUTCOMES = ("formed", "not_formed", "trace", "complex_mixture")
NEGATIVE_OUTCOMES = ("not_formed", "trace", "complex_mixture")
TIERS = ("VERIFIED_DRAWN", "INFERRED_BRIDGED", "INFERRED_SINGLE", "UNRESOLVED_GAP")
VERIFICATION_STRENGTHS = ("visual+hrms", "visual_only", "bridge_closed", "bridge_closed+hrms")

THRESHOLDS: dict[str, Any] = {
    "legacy_cache_reused": 0,
    "forward_complete_slot_rate": 0.95,
    "green_step_verify_pass_rate": 1.0,
    "si_hrms_binding_rate": 0.90,
    "stereo_audit_done_rate": 1.0,
}
CHECK_KEYS = (
    "legacy_cache_reused",
    "forward_complete_slot_rate",
    "green_step_verify_pass_rate",
    "si_hrms_binding_rate",
    "stereo_audit_complete",
)

_EPS = 1e-12
_MISSING = object()

_PASS_VERDICTS = {
    "MATCH", "PASS", "PASSED", "OK", "APPROVE", "APPROVED", "YES", "VERIFIED",
    "ACCEPT", "ACCEPTED", "CLOSED",
}
_FAIL_VERDICTS = {
    "MISMATCH", "FAIL", "FAILED", "REPAIR", "REJECT", "REJECTED", "WRONG", "NO",
    "NEEDS_REPAIR", "CONFLICT", "ERROR", "INVALID",
}
_ILLEGAL_FAILURE_CODES = {
    "VALENCE_INVALID", "INVALID_SMILES", "INVALID_STRUCTURE", "ILLEGAL_STRUCTURE",
    "VERIFY_CHEM_FAILED", "SANITIZE_FAILED", "RDKIT_ERROR",
}

_OUTCOME_ALIASES = {
    "formed": "formed", "form": "formed", "product": "formed", "positive": "formed",
    "forward": "formed", "formed_product": "formed", "reaction_formed": "formed",
    "not_formed": "not_formed", "notformed": "not_formed", "no_reaction": "not_formed",
    "no_product": "not_formed", "negative": "not_formed", "none_formed": "not_formed",
    "trace": "trace", "trace_amount": "trace", "trace_product": "trace",
    "complex_mixture": "complex_mixture", "complex": "complex_mixture",
    "mixture": "complex_mixture", "mixture_complex": "complex_mixture",
}
_TIER_ALIASES = {
    "verified_drawn": "VERIFIED_DRAWN", "verified": "VERIFIED_DRAWN",
    "drawn": "VERIFIED_DRAWN", "drawn_verified": "VERIFIED_DRAWN",
    "verified_drawn_structure": "VERIFIED_DRAWN",
    "inferred_bridged": "INFERRED_BRIDGED", "bridged": "INFERRED_BRIDGED",
    "inferred_bridge": "INFERRED_BRIDGED", "bridge": "INFERRED_BRIDGED",
    "inferred_single": "INFERRED_SINGLE", "single": "INFERRED_SINGLE",
    "inferred": "INFERRED_SINGLE", "single_anchor": "INFERRED_SINGLE",
    "unresolved_gap": "UNRESOLVED_GAP", "unresolved": "UNRESOLVED_GAP",
    "gap": "UNRESOLVED_GAP", "unresolvedgap": "UNRESOLVED_GAP",
}

_DECLARED_SCALAR_KEYS = (
    "units_total", "legacy_cache_reused", "legacy_cache_units", "via_shortcut_units",
    "skipped_steps_remaining", "step_verify_passed_units", "step_verify_failed_units",
    "stereo_audit_done_units", "stereo_flag_units",
    "si_hrms_bound_units", "si_hrms_eligible_units",
)
_DECLARED_DICT_KEYS = ("triage_lights", "reaction_outcome_counts", "provenance_tiers")
_STRUCTURAL_KEYS = {
    "counts", "metrics", "state_summary", "cohort", "papers", "checks", "failures",
    "failure_details", "notes", "warnings", "schema", "generated_at", "inputs",
    "tiers", "topology", "graphs", "coverage", "slots", "legacy", "state",
    "precheck", "passed", "state_available", "state_dirs", "state_roots",
}


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _dedupe(values: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        text = str(value)
        if text not in seen:
            seen.add(text)
            out.append(text)
    return out


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) and value.is_integer() else None
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        try:
            f = float(s)
        except ValueError:
            return None
        return int(f) if math.isfinite(f) and f.is_integer() else None
    return None


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        f = float(value)
        return f if math.isfinite(f) else None
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        if s.endswith("%"):
            s = s[:-1].strip()
        try:
            f = float(s)
        except ValueError:
            return None
        return f if math.isfinite(f) else None
    return None


def _truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() not in {
            "", "0", "false", "no", "none", "null", "n/a", "na", "nan", "-", "unknown", "pending",
        }
    return bool(value)


def _norm_token(value: Any) -> str:
    return str(value or "").strip().lower().replace("-", "_").replace(" ", "_")


def _norm_tier(raw: Any) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, str) and not raw.strip():
        return None
    token = _norm_token(raw)
    if token in _TIER_ALIASES:
        return _TIER_ALIASES[token]
    return str(raw).strip().upper()


def _normalise_outcome(unit: Mapping[str, Any]) -> tuple[str, bool]:
    """Return (normalised outcome, defaulted).  Missing => formed (compat)."""
    raw = unit.get("reaction_outcome", _MISSING)
    if raw is _MISSING or raw is None:
        raw = unit.get("outcome", _MISSING)
    if raw is _MISSING or raw is None or (isinstance(raw, str) and not raw.strip()):
        return "formed", True
    token = _norm_token(raw)
    if token in _OUTCOME_ALIASES:
        return _OUTCOME_ALIASES[token], False
    return str(raw).strip(), False


def _has_product(unit: Mapping[str, Any]) -> bool:
    value = unit.get("product_smiles")
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple)):
        return any(isinstance(v, str) and v.strip() for v in value)
    return bool(value)


def _has_reactant(unit: Mapping[str, Any]) -> bool:
    value = unit.get("reactant_smiles")
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple)):
        return any(isinstance(v, str) and v.strip() for v in value)
    return bool(value)


def _has_conditions(unit: Mapping[str, Any]) -> bool:
    value = unit.get("conditions")
    if isinstance(value, Mapping):
        return any(_truthy(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(_truthy(v) for v in value)
    if isinstance(value, str):
        return bool(value.strip())
    return bool(value)


def _missing_slots(unit: Mapping[str, Any]) -> list[str]:
    """Slot completeness for a forward reaction (reactant/product/conditions/yield)."""
    if _gate is not None and hasattr(_gate, "_unit_missing_slots"):
        try:
            missing, _yexp, _ysrc = _gate._unit_missing_slots(unit)
            return list(missing)
        except Exception:  # pragma: no cover - defensive
            pass
    missing: list[str] = []
    if not _has_reactant(unit):
        missing.append("reactant_smiles")
    if not _has_product(unit):
        missing.append("product_smiles")
    if not _has_conditions(unit):
        missing.append("conditions")
    yield_raw = unit.get("yield_raw")
    yp = unit.get("yield_percent")
    has_yield = yp is not None or (isinstance(yield_raw, str) and _truthy(yield_raw))
    if not has_yield and unit.get("yield_expected") is True:
        missing.append("yield")
    return missing


# ---------------------------------------------------------------------------
# Field detectors
# ---------------------------------------------------------------------------


def _visual_info(unit: Mapping[str, Any]) -> dict[str, Any]:
    state = _norm_token(unit.get("visual_state"))
    review = unit.get("visual_review") if isinstance(unit.get("visual_review"), Mapping) else {}
    gate = unit.get("visual_gate") if isinstance(unit.get("visual_gate"), Mapping) else {}
    verdict = str(review.get("verdict") or "").strip().upper()
    gate_verdict = str(gate.get("visual_verdict") or "").strip().upper()
    conflict = (
        state in {"conflict", "mismatch", "failed", "fail", "error", "rejected"}
        or verdict in _FAIL_VERDICTS
    )
    ok = (
        state == "verified"
        or verdict in _PASS_VERDICTS
        or (gate_verdict in _PASS_VERDICTS and state not in {"missing", "conflict", "rejected"})
    )
    return {"ok": bool(ok and not conflict), "conflict": bool(conflict), "state": state, "verdict": verdict}


def _hrms_target_present(unit: Mapping[str, Any], meta: Mapping[str, Any]) -> bool:
    target = unit.get("hrms_target")
    if isinstance(target, Mapping) and any(
        target.get(k) is not None and str(target.get(k)).strip() != ""
        for k in ("observed_mz", "observed_formula", "mz")
    ):
        return True
    targets = meta.get("hrms_targets") if isinstance(meta, Mapping) else None
    if isinstance(targets, Mapping):
        labels: list[str] = []
        for key in ("label", "product_label", "unit_uid"):
            if isinstance(unit.get(key), str) and unit.get(key).strip():
                labels.append(unit[key].strip())
        for key in ("aliases", "labels"):
            vals = unit.get(key)
            if isinstance(vals, (list, tuple)):
                labels.extend(str(v) for v in vals if isinstance(v, str) and v.strip())
        for label in labels:
            tt = targets.get(label)
            if isinstance(tt, Mapping) and any(
                tt.get(k) is not None and str(tt.get(k)).strip() != ""
                for k in ("observed_mz", "observed_formula", "mz")
            ):
                return True
    return False


def _record_match_signals(record: Mapping[str, Any]) -> tuple[bool, bool]:
    """Return (mismatch, match) signals for one HRMS-like evidence record."""
    status = str(
        record.get("status") or record.get("verdict") or record.get("result") or ""
    ).strip().upper()
    bad = False
    good = False
    if any(tok in status for tok in ("MISMATCH", "CONFLICT", "FAIL", "ERROR", "INVALID", "REJECT")):
        bad = True
    if status in {"MATCH", "MATCHED", "PASS", "PASSED", "OK", "VERIFIED", "CLOSED"}:
        good = True
    for key in ("matched", "match", "passed"):
        if record.get(key) is False:
            bad = True
        elif record.get(key) is True:
            good = True
    for key in ("formula_match", "formula_consistent", "formula_ok", "formula_matches"):
        if record.get(key) is False:
            bad = True
        elif record.get(key) is True:
            good = True
    for key in ("mass_match", "mass_matches", "within_ppm", "ppm_match"):
        if record.get(key) is False:
            bad = True
        elif record.get(key) is True:
            good = True
    for key in ("formula_mismatch", "formula_inconsistent", "formula_error"):
        if _truthy(record.get(key)):
            bad = True
    if record.get("formula_relation") == "mismatch":
        bad = True
    return bad, good


def _evidence_records(raw: Any) -> list[Mapping[str, Any]]:
    if isinstance(raw, Mapping):
        return [raw] if raw else []
    if isinstance(raw, (list, tuple)):
        return [r for r in raw if isinstance(r, Mapping)]
    return []


def _evidence_verdict(raw: Any) -> dict[str, Any]:
    records = _evidence_records(raw)
    bad = False
    good = False
    for rec in records:
        b, g = _record_match_signals(rec)
        bad = bad or b
        good = good or g
    return {"present": bool(records), "mismatch": bool(bad), "match": bool(good and not bad),
            "records": len(records)}


def _hrms_info(unit: Mapping[str, Any], meta: Mapping[str, Any] | None = None) -> dict[str, Any]:
    meta = meta if isinstance(meta, Mapping) else {}
    state = _norm_token(unit.get("hrms_state"))
    status = str(unit.get("hrms_status") or "").strip().upper()
    result = unit.get("hrms_result") if isinstance(unit.get("hrms_result"), Mapping) else {}
    result_status = str(result.get("status") or "").strip().upper()
    indexed = unit.get("si_hrms_status") if not result_status and not status else None
    if indexed in (HRMS_MATCH, HRMS_MISMATCH) and unit.get("hrms_target"):
        status = indexed
    strength = str(unit.get("verification_strength") or "").strip().lower()
    reasons: list[str] = []

    mismatch = False
    formula_mismatch = False
    marginal_mass = status in {"MARGINAL_MASS", "HRMS_MARGINAL_MASS"} or result_status in {"MARGINAL_MASS", "HRMS_MARGINAL_MASS"}
    author_si_typo = status in {"AUTHOR_SI_FORMULA_TYPO", "HRMS_AUTHOR_SI_FORMULA_TYPO"} or result_status in {"AUTHOR_SI_FORMULA_TYPO", "HRMS_AUTHOR_SI_FORMULA_TYPO"}
    if state in {"conflict", "mismatch", "failed", "fail", "error", "invalid"}:
        mismatch = True
        reasons.append("hrms_state:" + state)
    if any(tok in status for tok in ("MISMATCH", "CONFLICT")) or status in {"FAIL", "FAILED", "ERROR", "REJECT", "INVALID"}:
        mismatch = True
        reasons.append("hrms_status:" + (status or "?"))
    if any(tok in result_status for tok in ("MISMATCH", "CONFLICT")) or result_status in {"FAIL", "FAILED", "ERROR", "REJECT", "INVALID"}:
        mismatch = True
        reasons.append("hrms_result_status:" + (result_status or "?"))
    for container, label in ((unit, "unit"), (result, "hrms_result")):
        for key in ("formula_mismatch", "formula_inconsistent", "formula_error", "formula_conflict"):
            if _truthy(container.get(key)):
                mismatch = True
                formula_mismatch = True
                reasons.append(f"{label}.{key}")
        for key in ("formula_match", "formula_consistent", "formula_ok"):
            if container.get(key) is False and not author_si_typo:
                mismatch = True
                formula_mismatch = True
                reasons.append(f"{label}.{key}=false")
        if container is result:
            for key in ("matched", "match"):
                if container.get(key) is False:
                    mismatch = True
                    reasons.append(f"hrms_result.{key}=false")
            if container.get("mass_match") is False and not marginal_mass:
                mismatch = True
                reasons.append("hrms_result.mass_match=false")
            if container.get("within_ppm") is False and not marginal_mass:
                mismatch = True
                reasons.append("hrms_result.within_ppm=false")
        if container.get("formula_relation") == "mismatch" and not author_si_typo:
            mismatch = True
            formula_mismatch = True
            reasons.append(f"{label}.formula_relation=mismatch")

    si_info = _evidence_verdict(unit.get("si_hrms_match"))
    if si_info["mismatch"]:
        mismatch = True
        reasons.append("si_hrms_match:mismatch")

    backing = _evidence_verdict(unit.get("intermediate_hrms_backing"))

    match = False
    if not mismatch and not marginal_mass and not author_si_typo:
        if state == "verified" or status in {"MATCH", "HRMS_MATCH", "MATCHED", "PASS", "PASSED", "OK", "VERIFIED"}:
            match = True
        elif result_status in {"MATCH", "HRMS_MATCH", "MATCHED", "PASS", "PASSED", "OK", "VERIFIED"}:
            match = True
        elif result.get("matched") is True or result.get("match") is True or result.get("passed") is True:
            match = True
        elif result.get("mass_match") is True and result.get("formula_match") is not False:
            match = True
        elif strength in {"visual+hrms", "bridge_closed+hrms"} or strength.endswith("+hrms"):
            match = True
        elif si_info["match"]:
            match = True

    target = _hrms_target_present(unit, meta)
    pending_state = state in {"pending", "awaiting", "awaiting_hrms", "queued", "running", "unverified"}
    pending_status = status in {"PENDING", "AWAITING", "AWAITING_HRMS", "QUEUED", "RUNNING", "UNVERIFIED"}
    if mismatch:
        verdict = "mismatch"
    elif author_si_typo:
        verdict = "author_si_formula_typo"
        reasons.append("hrms_author_si_formula_typo")
    elif marginal_mass:
        verdict = "marginal_mass"
        reasons.append("hrms_marginal_mass")
    elif match:
        verdict = "match"
    elif target or pending_state or pending_status or (result and not result_status):
        verdict = "pending"
    else:
        verdict = "none"
    return {
        "verdict": verdict,
        "match": bool(match),
        "mismatch": bool(mismatch),
        "marginal_mass": bool(marginal_mass),
        "author_si_formula_typo": bool(author_si_typo),
        "formula_mismatch": bool(formula_mismatch),
        "target": bool(target),
        "state": state,
        "status": status,
        "strength": strength,
        "reasons": _dedupe(reasons),
        "si": si_info,
        "backing": backing,
    }


def _step_verify_info(unit: Mapping[str, Any]) -> dict[str, Any]:
    raw = unit.get("step_verify")
    if not isinstance(raw, Mapping) or not raw:
        return {
            "present": False, "passed": None, "raw_passed": None, "failures": [],
            "layers": {}, "failed_layers": [], "inconsistent": False, "stereo_flag": False,
        }
    raw_passed = raw.get("passed")
    if isinstance(raw_passed, bool):
        passed_bool: bool | None = raw_passed
    elif isinstance(raw_passed, str):
        token = raw_passed.strip().lower()
        passed_bool = True if token in {"true", "yes", "pass", "passed", "ok", "1"} else (
            False if token in {"false", "no", "fail", "failed", "0"} else None
        )
    elif isinstance(raw_passed, (int, float)) and not isinstance(raw_passed, bool):
        passed_bool = bool(raw_passed)
    else:
        passed_bool = None
    layers = raw.get("layers") if isinstance(raw.get("layers"), Mapping) else {}
    failed_layers = [
        str(k) for k, v in layers.items()
        if isinstance(v, Mapping) and v.get("passed") is False
    ]
    failures_raw = raw.get("failures")
    failures = [str(f) for f in failures_raw] if isinstance(failures_raw, (list, tuple)) else (
        [str(failures_raw)] if failures_raw else []
    )
    if not failures:
        failures = list(failed_layers)
    stereo_flag = _truthy(raw.get("stereo_flag"))
    for layer in layers.values():
        if isinstance(layer, Mapping) and _truthy(layer.get("stereo_flag")):
            stereo_flag = True
    effective = passed_bool
    inconsistent = False
    lock = layers.get("stereo_lock")
    pending = isinstance(lock, Mapping) and (
        lock.get("status") == "pending" or bool(lock.get("reason_codes"))
        or lock.get("search_status") in {"canceled", "invalid", "no_match", "worker_error", "error"}
    )
    if passed_bool is True and (failed_layers or pending):
        effective = False
        inconsistent = True
    return {
        "present": True,
        "passed": effective,
        "raw_passed": passed_bool,
        "failures": failures,
        "layers": dict(layers),
        "failed_layers": failed_layers,
        "inconsistent": inconsistent,
        "stereo_flag": stereo_flag,
    }


def _stereo_info(unit: Mapping[str, Any], sv: Mapping[str, Any]) -> dict[str, Any]:
    audit = unit.get("stereo_audit") if isinstance(unit.get("stereo_audit"), Mapping) else {}
    layers = sv.get("layers") if isinstance(sv.get("layers"), Mapping) else {}
    layer = layers.get("stereo_audit") if isinstance(layers.get("stereo_audit"), Mapping) else {}
    flag = _truthy(unit.get("stereo_flag")) or _truthy(sv.get("stereo_flag"))
    warnings: list[str] = []
    for src, label in ((audit, "stereo_audit"), (layer, "step_verify.layers.stereo_audit")):
        if not isinstance(src, Mapping) or not src:
            continue
        if _truthy(src.get("stereo_flag")):
            flag = True
        if _truthy(src.get("text_stereo_hint")):
            flag = True
            warnings.append(f"{label}:text_stereo_hint")
        status = _norm_token(src.get("status"))
        if status in {"flag", "flagged", "warn", "warning", "fail", "failed"}:
            warnings.append(f"{label}:status={status}")
        w = src.get("warnings")
        if isinstance(w, (list, tuple)):
            for entry in w:
                text = str(entry)
                if text:
                    warnings.append(f"{label}.warnings:{text}")
        elif w:
            warnings.append(f"{label}.warnings:{w}")
        risks = src.get("risk_hints")
        if isinstance(risks, (list, tuple)) and risks:
            codes = [str(r.get("code")) if isinstance(r, Mapping) else str(r) for r in risks]
            warnings.append(f"{label}.risk_hints:{','.join(codes[:6])}")
        elif risks:
            warnings.append(f"{label}.risk_hints")
    for key in ("warnings", "gate_warnings", "triage_warnings", "stereo_warnings"):
        entries = unit.get(key)
        if isinstance(entries, (list, tuple)):
            for entry in entries:
                text = str(entry)
                if text and "stereo" in text.lower():
                    warnings.append(f"unit.{key}:{text}")
        elif isinstance(entries, str) and "stereo" in entries.lower():
            warnings.append(f"unit.{key}:{entries}")
    warning_entries = _dedupe(warnings)
    # An audit is "done" only when the persisted unit.stereo_audit mapping is
    # non-empty (this is what counts.stereo_audit_done_units measures).  A bare
    # step_verify.layers.stereo_audit mirror still contributes stereo_flag and
    # warning detection, but never substitutes for the persisted unit field.
    audit_done = bool(audit)
    return {
        "audit_done": bool(audit_done),
        "unit_stereo_audit_present": bool(audit),
        "stereo_flag": bool(flag),
        "warning_entries": warning_entries,
        "has_warning": bool(warning_entries),
    }


def _budget_exhausted(unit: Mapping[str, Any], meta: Mapping[str, Any], sv: Mapping[str, Any]) -> bool:
    limits = meta.get("limits") if isinstance(meta, Mapping) and isinstance(meta.get("limits"), Mapping) else {}
    max_repair = _as_int(limits.get("max_repair"))
    if max_repair is None:
        max_repair = 2
    raw_sv = unit.get("step_verify") if isinstance(unit.get("step_verify"), Mapping) else {}
    containers = [unit, raw_sv, sv]
    for key in ("budget", "budget_state", "repair_budget"):
        if isinstance(unit.get(key), Mapping):
            containers.append(unit[key])
    for container in containers:
        if not isinstance(container, Mapping):
            continue
        for key in ("budget_exhausted", "repair_budget_exhausted", "max_repair_reached", "exhausted", "repairs_exhausted"):
            if _truthy(container.get(key)):
                return True
        for key in ("repairs_remaining", "repair_budget_remaining", "remaining_repairs", "budget_remaining"):
            value = _as_int(container.get(key))
            if value is not None and value <= 0:
                return True
        if container.get("retryable") is False or container.get("can_retry") is False:
            return True
    stop = str(unit.get("stop_reason") or "").strip().lower()
    if any(tok in stop for tok in ("budget_exhausted", "budget exhausted", "max_repair", "max_rounds", "repairs_exhausted")):
        return True
    repair_count = _as_int(unit.get("repair_count"))
    if repair_count is not None and repair_count >= max_repair:
        return True
    status = _norm_token(unit.get("status"))
    sv_passed = sv.get("passed")
    if status in {"needs_review", "failed_terminal", "terminal", "exhausted"} and sv_passed is False:
        # _register_failure only moves a failed unit to needs_review when the
        # repair budget can no longer retry.
        return True
    history = unit.get("repair_history")
    if isinstance(history, (list, tuple)) and repair_count is None and sv_passed is False:
        if len(history) >= max_repair and status == "needs_review":
            return True
    return False


def _is_legacy_unit(unit: Mapping[str, Any]) -> bool:
    if _graph is not None and hasattr(_graph, "is_legacy_cache_unit"):
        try:
            if _graph.is_legacy_cache_unit(unit):
                return True
        except Exception:  # pragma: no cover - defensive
            pass
    for key in (
        "legacy_cache", "legacy_cache_used", "used_legacy_cache", "legacy_cache_hit",
        "from_legacy_cache", "is_legacy_cache",
    ):
        if _truthy(unit.get(key)):
            return True
    if _gate is not None and hasattr(_gate, "is_legacy_provenance"):
        for key in ("provenance", "provenance_detail", "structure_provenance",
                    "structure_source", "reactant_source", "source", "derivation_source",
                    "route_used", "origin"):
            if key in unit and _gate.is_legacy_provenance(unit.get(key)):
                return True
    return False


def _bridge_info(unit: Mapping[str, Any]) -> dict[str, Any]:
    raw = unit.get("bridge_check")
    bridge = raw if isinstance(raw, Mapping) else {}
    verdict = str(bridge.get("verdict") or "").strip().upper()
    invalid = verdict == "INVALID" or (bridge.get("valid") is False and not bridge.get("closed"))
    closed = bool(bridge.get("closed") is True or verdict == "CLOSED")
    if verdict in {"STEREO_MISMATCH", "CONSTITUTION_MISMATCH", "INVALID", "NOT_CLOSED"}:
        closed = False
    resolved = False
    for key in ("resolved", "is_resolved", "accepted", "waived", "closure_resolved"):
        if _truthy(bridge.get(key)) or _truthy(unit.get("bridge_" + key)):
            resolved = True
    for container in (bridge, unit):
        for key in ("resolution", "resolution_status", "bridge_resolution", "bridge_status"):
            val = _norm_token(container.get(key))
            if val in {"resolved", "waived", "accepted", "ok", "closed", "manually_resolved"}:
                resolved = True
            if val in {"unresolved", "open", "failed", "pending"}:
                resolved = False
    if bridge.get("unresolved") is True or bridge.get("resolved") is False:
        resolved = False
    return {"present": bool(bridge), "closed": bool(closed), "invalid": bool(invalid),
            "resolved": bool(resolved and not closed), "verdict": verdict}


def _illegal_reasons(unit: Mapping[str, Any], sv: Mapping[str, Any], tier: str | None) -> list[str]:
    reasons: list[str] = []
    for key in ("illegal_structure", "invalid_structure", "structure_illegal", "structure_invalid",
                "structure_corrupt", "rdkit_failed"):
        if _truthy(unit.get(key)):
            reasons.append(key)
    for key in ("structure_valid", "valid_structure"):
        if key in unit and unit.get(key) is False:
            reasons.append(key + "=false")
    state = _norm_token(unit.get("structure_state"))
    if state in {"invalid", "illegal", "error", "corrupt", "failed", "rejected"}:
        reasons.append("structure_state:" + state)
    verification = unit.get("verification")
    if isinstance(verification, Mapping):
        vc = verification.get("verify_chem")
        if isinstance(vc, Mapping) and vc.get("valid") is False:
            reasons.append("verify_chem.valid=false")
        if verification.get("valid") is False:
            reasons.append("verification.valid=false")
    verify_chem = unit.get("verify_chem")
    if isinstance(verify_chem, Mapping) and verify_chem.get("valid") is False:
        reasons.append("verify_chem.valid=false")
    for container in (unit, unit.get("derivation") if isinstance(unit.get("derivation"), Mapping) else {}):
        vc = container.get("verify_chem") if isinstance(container, Mapping) else None
        if isinstance(vc, Mapping) and vc.get("valid") is False:
            reasons.append("verify_chem.valid=false")
    for key in ("gap_codes", "failure_codes", "errors"):
        values = unit.get(key)
        if isinstance(values, (list, tuple)):
            for value in values:
                if str(value).strip().upper() in _ILLEGAL_FAILURE_CODES | {"INVALID_STRUCTURE", "ILLEGAL_STRUCTURE"}:
                    reasons.append(f"{key}:{value}")
    for failure in sv.get("failures") or []:
        if str(failure).strip().upper() in _ILLEGAL_FAILURE_CODES:
            reasons.append("step_verify:" + str(failure))
    for layer_name, layer in (sv.get("layers") or {}).items():
        if layer_name == "valence" and isinstance(layer, Mapping) and layer.get("passed") is False:
            reasons.append("step_verify_layer:valence")
    raw_bridge = unit.get("bridge_check")
    if isinstance(raw_bridge, Mapping) and str(raw_bridge.get("verdict") or "").strip().upper() == "INVALID":
        reasons.append("bridge_check:INVALID")
    if tier in {"VERIFIED_DRAWN", "INFERRED_BRIDGED"} and state == "verified" and not _has_product(unit):
        reasons.append("verified_structure_without_product_smiles")
    return _dedupe(reasons)


def _graph_exclusion(unit: Mapping[str, Any], meta: Mapping[str, Any]) -> str | None:
    topology = _norm_token(
        unit.get("scheme_topology") or unit.get("topology") or unit.get("graph_topology") or ""
    )
    if topology in {"not_applicable", "not_a_reaction", "na"}:
        return "not_applicable_topology"
    graphs_raw = meta.get("reaction_graphs") if isinstance(meta, Mapping) else None
    if graphs_raw is None and isinstance(meta, Mapping):
        graphs_raw = meta.get("graphs")
    if isinstance(graphs_raw, Mapping):
        items = [g for g in graphs_raw.values() if isinstance(g, Mapping)]
    elif isinstance(graphs_raw, (list, tuple)):
        items = [g for g in graphs_raw if isinstance(g, Mapping)]
    else:
        items = []
    if not items:
        return None
    uids = {str(unit.get(k)) for k in ("unit_uid", "label", "product_label") if unit.get(k)}
    for key in ("aliases", "labels"):
        vals = unit.get(key)
        if isinstance(vals, (list, tuple)):
            uids.update(str(v) for v in vals if isinstance(v, str))
    gid = unit.get("graph_id") or unit.get("scheme_id") or unit.get("family_id")
    matched: Mapping[str, Any] | None = None
    if gid:
        for graph in items:
            gids = {str(graph.get(k)) for k in ("graph_id", "scheme_id", "id", "graph_uid", "family_id") if graph.get(k)}
            if str(gid) in gids:
                matched = graph
                break
    if matched is None:
        for graph in items:
            refs: set[str] = set()
            for key in ("unit_uids", "units", "unit_ids"):
                val = graph.get(key)
                if isinstance(val, str):
                    refs.add(val)
                elif isinstance(val, (list, tuple)):
                    for item in val:
                        if isinstance(item, str):
                            refs.add(item)
                        elif isinstance(item, Mapping):
                            for kk in ("unit_uid", "label"):
                                if item.get(kk):
                                    refs.add(str(item[kk]))
            if uids & refs:
                matched = graph
                break
    if matched is None:
        return None
    if _truthy(matched.get("deduplicated")):
        return "deduplicated_graph"
    gtopo = _norm_token(matched.get("topology") or matched.get("scheme_topology") or "")
    if gtopo in {"not_applicable", "not_a_reaction", "na"} or _truthy(matched.get("not_applicable")):
        return "not_applicable_graph"
    if "applicable" in matched and matched.get("applicable") is not None and not _truthy(matched.get("applicable")):
        return "not_applicable_graph"
    return None


def _unit_gap_evidence(unit: Mapping[str, Any]) -> bool:
    for key in ("unresolved_gap", "is_unresolved_gap", "gap_unresolved"):
        if _truthy(unit.get(key)):
            return True
    for key in ("gap_codes", "gap_reasons"):
        values = unit.get(key)
        if isinstance(values, (list, tuple)) and any(str(v).strip() for v in values):
            state = _norm_token(unit.get("structure_state"))
            if state != "verified" or not _has_product(unit):
                return True
    return False


# ---------------------------------------------------------------------------
# classify_unit
# ---------------------------------------------------------------------------


def _result(
    unit: Any,
    light: str,
    reasons: Sequence[str],
    *,
    outcome: str,
    outcome_defaulted: bool,
    positive: bool,
    tier: str | None,
    exclusion: str | None,
    sv: Mapping[str, Any],
    stereo: Mapping[str, Any],
    hrms: Mapping[str, Any],
    visual: Mapping[str, Any],
    bridge: Mapping[str, Any],
    legacy: bool,
) -> dict[str, Any]:
    uid = unit.get("unit_uid") if isinstance(unit, Mapping) else None
    label = unit.get("label") if isinstance(unit, Mapping) else None
    persisted = unit.get("triage_light") if isinstance(unit, Mapping) else None
    return {
        "schema": SCHEMA,
        "light": light,
        "triage": light,
        "color": light,
        "reasons": _dedupe(reasons),
        "unit_uid": uid,
        "label": label if label is not None else uid,
        "positive": bool(positive),
        "forward": bool(positive),
        "reaction_outcome": outcome,
        "outcome_defaulted": bool(outcome_defaulted),
        "provenance_tier": tier,
        "verification_strength": (unit.get("verification_strength") if isinstance(unit, Mapping) else None),
        "step_verify_present": bool(sv.get("present")),
        "step_verify_passed": sv.get("passed"),
        "step_verify_failures": list(sv.get("failures") or []),
        "hrms_verdict": hrms.get("verdict"),
        "hrms_status": reporting_status(unit, verdict=hrms.get("verdict"), has_target=hrms.get("target")),
        "hrms_match": bool(hrms.get("match")),
        "hrms_mismatch": bool(hrms.get("mismatch")),
        "hrms_formula_mismatch": bool(hrms.get("formula_mismatch")),
        "hrms_target_present": bool(hrms.get("target")),
        "visual_ok": bool(visual.get("ok")),
        "visual_conflict": bool(visual.get("conflict")),
        "stereo_flag": bool(stereo.get("stereo_flag")),
        "stereo_audit_done": bool(stereo.get("audit_done")),
        "stereo_warning_entries": list(stereo.get("warning_entries") or []),
        "bridge_closed": bool(bridge.get("closed")) if bridge else None,
        "bridge_resolved": bool(bridge.get("resolved")) if bridge else None,
        "legacy_cache_reused": bool(legacy),
        "excluded": exclusion,
        "persisted_triage_light": persisted,
        "persisted_light_matches": (None if not persisted else str(persisted).strip().upper() == light),
    }
