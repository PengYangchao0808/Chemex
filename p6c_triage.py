"""ChemEx P6-C three-light triage and precheck hard gates.

Read-only, side-effect free helpers used before the expensive human blind
review (M4).  Nothing here writes state, unlocks M4, or signs
human_confirmed.  A passing precheck only means blind review may be prepared;
manual review stays locked/frozen until the full P6 acceptance gates (explicit
gold + blind false-pass sample) pass.

Public API
----------
- LIGHTS, OUTCOMES, TIERS, THRESHOLDS, CHECK_KEYS, SCHEMA, COHORT_SCHEMA,
  PRECHECK_SCHEMA
- classify_unit(unit, meta=None) -> {"light": "GREEN|YELLOW|RED", "reasons": [...], ...}
- classify_units(units, meta=None) -> {"lights": {...}, "units": [...], ...}
- cohort_summary(state_dirs) -> per-paper + aggregate counts (state.json /
  state.sqlite3 read-only)
- precheck(state=None, metrics=None, *, state_summary=None, counts=None) ->
  {"passed", "checks": {key: {"passed", "value", "threshold", "detail", ...}},
   "failures", "failure_details", "counts", "notes", "warnings"}

Three-light rules (priority RED > YELLOW > GREEN)
--------------------------------------------------
GREEN (only for positive 'formed' reactions that are applicable forward units):
  * VERIFIED_DRAWN: visual_state=verified or visual_review.verdict MATCH,
    HRMS MATCH, step_verify.passed=True, stereo_audit done, no stereo_flag and
    no stereo warning entry.
  * INFERRED_BRIDGED: bridge_check.closed=True, step_verify.passed=True,
    stereo_audit done, no stereo_flag / stereo warning, and when HRMS evidence
    exists it must be MATCH.
YELLOW:
  * visual_only (no SI HRMS / no HRMS match), HRMS target pending,
    stereo_flag or stereo_audit missing/incomplete or stereo warnings,
    INFERRED_SINGLE, trace / complex_mixture / not_formed negative outcomes,
    step_verify unknown/missing or failed but still repairable, visual not yet
    verified, bridge not closed but explicitly resolved, missing/unknown tier.
RED:
  * legacy cache reuse, HRMS mismatch/conflict (including formula mismatch),
    INFERRED_BRIDGED with bridge not closed and unresolved, UNRESOLVED_GAP,
    illegal/invalid structure (verify_chem invalid, valence failure, verified
    structure without product SMILES), visual mismatch/conflict,
    step_verify.passed=False with repair budget exhausted.
Negative outcomes (not_formed / trace / complex_mixture) are never positive and
never GREEN; their missing product structure / UNRESOLVED_GAP tier is not
treated as a red gap.

Precheck hard gates (5)
-----------------------
1. legacy_cache_reused == 0
2. forward reactions complete_slot_rate >= 0.95 AND via_shortcut_units == 0
   AND skipped_steps_remaining == 0 (zero denominator fails closed)
3. GREEN step-verify pass rate == 100% (no GREEN missing/failed step_verify);
   inferred_bridge closure rate is reported
4. SI HRMS: matches / (matches + mismatches + unbound) >= 0.90.
   Exclude only documented non-reports from SI forward units. Unit records
   override historic target counts. Global coverage is observational only.
5. stereo audit complete: stereo_flag units never GREEN; all GREEN units carry
   a completed stereo_audit; no stereo warning entry on a GREEN unit; either
   stereo_audit_done_units ratio == 100% or all GREEN units are audited.

State 'counts' (when present) are preferred for scalar aggregates such as
legacy_cache_reused, via_shortcut_units, skipped_steps_remaining,
and stereo_audit_done_units; missing values are inferred from
units and documented with warnings.  Where a declared "bad" count is lower than
the unit-derived count the more conservative (larger) value wins, and where a
declared "done" count exceeds the unit-derived one the conservative (smaller)
value wins.
"""
from __future__ import annotations

import json
import math
from .p6c_si_index import (reporting_status, HRMS_MATCH, HRMS_MISMATCH,
                           HRMS_UNBOUND, HRMS_NOT_REPORTED)
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:  # p6_gate is stdlib-only; guard the import so triage stays usable alone.
    from chemex import p6_gate as _gate
except Exception:  # pragma: no cover - defensive
    _gate = None

try:  # p6_graph may pull optional dependencies; use only when available.
    from chemex import p6_graph as _graph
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
            if container.get(key) is False:
                mismatch = True
                formula_mismatch = True
                reasons.append(f"{label}.{key}=false")
        if container is result:
            for key in ("matched", "match"):
                if container.get(key) is False:
                    mismatch = True
                    reasons.append(f"hrms_result.{key}=false")
            if container.get("mass_match") is False:
                mismatch = True
                reasons.append("hrms_result.mass_match=false")
            if container.get("within_ppm") is False:
                mismatch = True
                reasons.append("hrms_result.within_ppm=false")
        if container.get("formula_relation") == "mismatch":
            mismatch = True
            formula_mismatch = True
            reasons.append(f"{label}.formula_relation=mismatch")

    si_info = _evidence_verdict(unit.get("si_hrms_match"))
    if si_info["mismatch"]:
        mismatch = True
        reasons.append("si_hrms_match:mismatch")

    backing = _evidence_verdict(unit.get("intermediate_hrms_backing"))

    match = False
    if not mismatch:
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
    if passed_bool is True and failed_layers:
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


def classify_unit(unit: Mapping[str, Any], meta: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Classify one P6 unit as GREEN / YELLOW / RED with machine-readable reasons.

    Pure function: the unit and meta mappings are never mutated.  Priority is
    RED > YELLOW > GREEN.  Negative reaction outcomes (not_formed / trace /
    complex_mixture) are never positive and never GREEN.  A live recomputation
    always wins over a stale persisted triage_light (which is only echoed in
    persisted_triage_light).
    """
    meta_map: Mapping[str, Any] = meta if isinstance(meta, Mapping) else {}
    if not isinstance(unit, Mapping):
        return {
            "schema": SCHEMA, "light": "RED", "triage": "RED", "color": "RED",
            "reasons": ["illegal_structure:unit_not_mapping"], "unit_uid": None, "label": None,
            "positive": False, "forward": False, "reaction_outcome": None,
            "outcome_defaulted": False, "provenance_tier": None, "verification_strength": None,
            "step_verify_present": False, "step_verify_passed": None, "step_verify_failures": [],
            "hrms_verdict": None, "hrms_match": False, "hrms_mismatch": False,
            "hrms_formula_mismatch": False, "hrms_target_present": False,
            "visual_ok": False, "visual_conflict": False, "stereo_flag": False,
            "stereo_audit_done": False, "stereo_warning_entries": [],
            "bridge_closed": None, "bridge_resolved": None, "legacy_cache_reused": False,
            "excluded": None, "persisted_triage_light": None, "persisted_light_matches": None,
        }

    outcome, outcome_defaulted = _normalise_outcome(unit)
    tier = _norm_tier(unit.get("provenance_tier", unit.get("tier", unit.get("structure_tier"))))
    sv = _step_verify_info(unit)
    stereo = _stereo_info(unit, sv)
    hrms = _hrms_info(unit, meta_map)
    visual = _visual_info(unit)
    bridge = _bridge_info(unit)
    illegal = _illegal_reasons(unit, sv, tier)
    legacy = _is_legacy_unit(unit)
    exclusion = _graph_exclusion(unit, meta_map)
    positive = bool(outcome == "formed" and exclusion is None)

    red: list[str] = []
    yellow: list[str] = []
    green: list[str] = []

    if illegal:
        red.extend("illegal_structure:" + reason for reason in illegal)
    if legacy:
        red.append("legacy_cache_reused")
    if visual["conflict"]:
        red.append("visual_mismatch")
    if hrms["mismatch"]:
        red.append("hrms_formula_mismatch" if hrms["formula_mismatch"] else "hrms_mismatch")
        red.extend("hrms:" + r for r in hrms["reasons"])

    if stereo["stereo_flag"]:
        yellow.append("stereo_flag")
    if not stereo["audit_done"]:
        yellow.append("stereo_audit_missing")
    if stereo["has_warning"]:
        yellow.append("stereo_warning")

    def _common_kwargs() -> dict[str, Any]:
        return {
            "outcome": outcome, "outcome_defaulted": outcome_defaulted, "positive": positive,
            "tier": tier, "exclusion": exclusion, "sv": sv, "stereo": stereo, "hrms": hrms,
            "visual": visual, "bridge": bridge, "legacy": legacy,
        }

    # Negative outcomes are non-positive examples: never GREEN, and their
    # missing product / UNRESOLVED_GAP tier is not a red gap.
    if outcome in NEGATIVE_OUTCOMES:
        yellow.insert(0, "negative_outcome:" + outcome)
        light = "RED" if red else "YELLOW"
        return _result(unit, light, red + yellow if red else yellow, **_common_kwargs())
    if outcome != "formed":
        yellow.insert(0, "outcome_unknown:" + str(outcome))
        if tier == "UNRESOLVED_GAP" or _unit_gap_evidence(unit):
            red.append("unresolved_gap")
        return _result(unit, "RED" if red else "YELLOW", red + yellow if red else yellow, **_common_kwargs())

    # Formed / positive-outcome units.
    if tier == "UNRESOLVED_GAP":
        red.append("unresolved_gap")
    elif tier is None:
        yellow.append("tier_missing")
    elif tier not in {"VERIFIED_DRAWN", "INFERRED_BRIDGED", "INFERRED_SINGLE"}:
        if _unit_gap_evidence(unit):
            red.append("unresolved_gap")
        else:
            yellow.append("tier_unknown:" + str(tier))
    if _unit_gap_evidence(unit) and not any(r.startswith("unresolved_gap") for r in red):
        red.append("unresolved_gap")

    if tier == "INFERRED_SINGLE":
        yellow.append("inferred_single")
    elif tier == "VERIFIED_DRAWN":
        if not visual["ok"] and not visual["conflict"]:
            yellow.append("visual_unverified")
        if not hrms["match"] and not hrms["mismatch"]:
            if hrms["verdict"] == "pending":
                yellow.append("hrms_pending")
            elif hrms["strength"] == "visual_only":
                yellow.append("visual_only")
                yellow.append("hrms_missing")
            else:
                yellow.append("hrms_missing")
    elif tier == "INFERRED_BRIDGED":
        if bridge["invalid"]:
            red.append("illegal_structure:bridge_check_invalid")
        elif not bridge["closed"]:
            if bridge["resolved"]:
                yellow.append("bridge_not_closed_resolved")
            else:
                red.append("bridge_not_closed")
        if hrms["mismatch"]:
            pass  # already RED from global mismatch detection
        elif hrms["match"]:
            pass
        elif hrms["target"] or hrms["verdict"] == "pending":
            yellow.append("hrms_pending")
        elif hrms["backing"]["present"]:
            if hrms["backing"]["mismatch"]:
                red.append("hrms_mismatch")
            elif hrms["backing"]["match"]:
                pass
            else:
                yellow.append("hrms_pending")

    # Step-wise verification (every drawn single step / inferred intermediate).
    if sv["passed"] is True:
        pass
    elif sv["passed"] is False:
        if _budget_exhausted(unit, meta_map, sv):
            red.append("step_verify_failed_budget_exhausted")
        else:
            yellow.append("step_verify_failed_repairable")
    else:
        yellow.append("step_verify_missing" if not sv["present"] else "step_verify_unknown")

    if exclusion is not None:
        yellow.append("graph_excluded:" + exclusion)

    if red:
        return _result(unit, "RED", red + yellow, **_common_kwargs())
    if yellow:
        return _result(unit, "YELLOW", yellow, **_common_kwargs())

    if tier == "VERIFIED_DRAWN":
        green.append("green_verified_drawn")
    elif tier == "INFERRED_BRIDGED":
        green.append("green_inferred_bridged")
    else:
        green.append("green")
    return _result(unit, "GREEN", green, **_common_kwargs())


def classify_units(units: Sequence[Any] | None, meta: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Classify a list of units and return per-light totals plus per-unit results."""
    warnings: list[str] = []
    if units is None:
        items_raw: list[Any] = []
    elif isinstance(units, Mapping):
        warnings.append("units_not_a_list")
        items_raw = list(units.values())
    elif isinstance(units, (list, tuple)):
        items_raw = list(units)
    else:
        warnings.append("units_not_a_list")
        items_raw = []
    lights = {light: 0 for light in LIGHTS}
    by_light: dict[str, list[Any]] = {light: [] for light in LIGHTS}
    items: list[dict[str, Any]] = []
    for index, unit in enumerate(items_raw):
        item = dict(classify_unit(unit, meta))
        item["index"] = index
        light = item["light"]
        lights[light] += 1
        by_light[light].append(item.get("unit_uid") or item.get("label") or f"#{index}")
        items.append(item)
    return {
        "schema": UNITS_SCHEMA,
        "total": len(items),
        "lights": lights,
        "by_light": by_light,
        "green": lights["GREEN"],
        "yellow": lights["YELLOW"],
        "red": lights["RED"],
        "positive_units": sum(1 for it in items if it.get("positive")),
        "forward_units": sum(1 for it in items if it.get("forward")),
        "units": items,
        "warnings": _dedupe(warnings),
    }


# ---------------------------------------------------------------------------
# State loading (read-only)
# ---------------------------------------------------------------------------


def _load_state_docs(state_dirs: Any) -> tuple[list[dict[str, Any]], list[str], list[str], list[str]]:
    """Return (papers, state_dirs, missing_roots, warnings); never writes."""
    warnings: list[str] = []
    if _gate is not None:
        dirs, missing_roots, discovery_warnings = _gate.discover_state_dirs(state_dirs)
        warnings.extend(discovery_warnings)
        papers: list[dict[str, Any]] = []
        for state_dir in dirs:
            loaded, source, load_warnings = _gate._load_state_dir(state_dir)
            warnings.extend(load_warnings)
            for state in loaded:
                if not isinstance(state, Mapping):
                    continue
                raw_units = state.get("units")
                units = [u for u in raw_units if isinstance(u, Mapping)] if isinstance(raw_units, list) else []
                meta = state.get("meta") if isinstance(state.get("meta"), Mapping) else {}
                counts = state.get("counts") if isinstance(state.get("counts"), Mapping) else {}
                paper_id = state.get("paper_id") or meta.get("paper_id") or Path(state_dir).name
                papers.append({
                    "paper_id": str(paper_id),
                    "state_dir": str(state_dir),
                    "state_source": source,
                    "state": dict(state),
                    "units": units,
                    "meta": dict(meta),
                    "counts": dict(counts),
                })
        return papers, [str(d) for d in dirs], list(missing_roots), _dedupe(warnings)
    # Minimal fallback loader if p6_gate cannot be imported.
    raw_paths = []
    if isinstance(state_dirs, (str, Path)):
        raw_paths = [Path(state_dirs)]
    elif isinstance(state_dirs, (list, tuple)):
        raw_paths = [Path(p) for p in state_dirs]
    dirs: list[Path] = []
    missing_roots: list[str] = []
    for path in raw_paths:
        if not path.exists():
            missing_roots.append(str(path))
            warnings.append(f"state_root_missing:{path}")
            continue
        if path.is_file():
            dirs.append(path.parent)
        elif (path / "state.json").is_file() or (path / "state.sqlite3").is_file():
            dirs.append(path)
        else:
            for child in sorted(path.iterdir(), key=lambda p: p.name.lower()):
                if child.is_dir() and ((child / "state.json").is_file() or (child / "state.sqlite3").is_file()):
                    dirs.append(child)
    papers = []
    for d in dirs:
        if (d / "state.json").is_file():
            try:
                state = json.loads((d / "state.json").read_text(encoding="utf-8-sig"))
            except Exception as exc:
                warnings.append(f"state_json_unreadable:{d}:{type(exc).__name__}")
                continue
            units = state.get("units") if isinstance(state.get("units"), list) else []
            meta = state.get("meta") if isinstance(state.get("meta"), Mapping) else {}
            papers.append({"paper_id": str(state.get("paper_id") or meta.get("paper_id") or d.name),
                           "state_dir": str(d), "state_source": "state.json", "state": state,
                           "units": [u for u in units if isinstance(u, Mapping)], "meta": dict(meta),
                           "counts": dict(state.get("counts") or {})})
        elif (d / "state.sqlite3").is_file():
            papers.append({"paper_id": d.name, "state_dir": str(d), "state_source": "state.sqlite3",
                           "state": {}, "units": [], "meta": {}, "counts": {},
                           "warnings": ["state_sqlite_fallback_requires_p6_gate"]})
    return papers, [str(d) for d in dirs], missing_roots, _dedupe(warnings)


def _paper_has_si(meta: Mapping[str, Any], state: Mapping[str, Any] | None = None) -> bool:
    state = state if isinstance(state, Mapping) else {}
    docs = meta.get("documents")
    if docs is None:
        docs = state.get("documents")
    if isinstance(docs, (list, tuple)):
        for doc in docs:
            if not isinstance(doc, Mapping):
                continue
            dtype = _norm_token(doc.get("doc_type") or doc.get("type") or doc.get("kind"))
            if dtype in {"si", "supporting_information", "supplementary", "supplement"}:
                return True
            if _truthy(doc.get("is_si")) or _truthy(doc.get("has_si")) or _truthy(doc.get("si")):
                return True
    if _truthy(meta.get("has_si")) or _truthy(state.get("has_si")):
        return True
    if docs is None:
        for key in ("si_index", "si_paths", "si_text_paths", "si_pdf", "si_documents", "si_files"):
            if _truthy(meta.get(key)):
                return True
    return False


def _unit_via_shortcut(unit: Mapping[str, Any]) -> bool:
    via = unit.get("via_node_ids")
    if isinstance(via, (list, tuple)) and any(str(v).strip() for v in via):
        return True
    if isinstance(via, str) and via.strip():
        return True
    deriv = unit.get("derivation") if isinstance(unit.get("derivation"), Mapping) else {}
    skipped = _as_int(deriv.get("skipped_steps"))
    if skipped is not None and skipped > 0:
        return True
    skipped_alt = _as_int(unit.get("skipped_steps"))
    if skipped_alt is not None and skipped_alt > 0:
        return True
    for key in ("via_shortcut", "uses_shortcut", "shortcut"):
        if _truthy(unit.get(key)):
            return True
    return False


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
                  "stereo_audit_done_units", "stereo_flag_units"):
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


def precheck(
    state: Any = None,
    metrics: Any = None,
    *,
    state_summary: Any = None,
    counts: Any = None,
) -> dict[str, Any]:
    """Evaluate the 5 P6-C precheck hard gates (read-only, pure).

    state may be a state root / list of roots / state.json|state.sqlite3 path,
    a cohort_summary() mapping, a p6_gate state summary mapping, a metrics
    mapping, or a wrapper like {"state_dirs": [...], "metrics": {...}}.
    metrics / counts override declared aggregates (e.g. forward counts,
    si_hrms_bound_units, triage_lights).  For a passing check 2/4 with metrics
    only, supply via_shortcut_units and skipped_steps_remaining explicitly.
    """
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
