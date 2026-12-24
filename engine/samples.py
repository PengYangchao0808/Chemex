from __future__ import annotations
from collections.abc import Mapping, Sequence
from typing import Any
from chemex.engine.metrics import (
    GATE_KEYS,
    THRESHOLDS,
    _as_int,
    _coerce_bool,
    _dedupe,
    _empty_norm,
    _find_gold_records,
    _first_present,
    _gold_counts_from_mapping,
    _gold_counts_from_records,
    _parse_rate_value,
    compute_structure_accuracy_from_gold,
)


# ---------------------------------------------------------------------------
# False-pass sample normalisation
# ---------------------------------------------------------------------------

SAMPLE_CORRECT = {"correct", "pass", "passed", "ok", "true", "yes", "right"}
SAMPLE_INCORRECT = {"incorrect", "fail", "failed", "false", "no", "wrong", "error"}
SAMPLE_UNSURE = {"unsure", "uncertain", "unknown", "maybe", "unclear", "not_sure"}


def _coerce_human_result(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "correct" if value else "incorrect"
    s = str(value).strip().lower().replace("-", "_").replace(" ", "_")
    if s in SAMPLE_CORRECT:
        return "correct"
    if s in SAMPLE_INCORRECT:
        return "incorrect"
    if s in SAMPLE_UNSURE:
        return "unsure"
    return None


def _empty_false_pass(present: bool, basis: str) -> dict[str, Any]:
    out = _empty_norm("false_pass_rate")
    out["present"] = present
    out["basis"] = basis
    out["counts"] = {
        "sample_size": 0,
        "false_pass_count": 0,
        "unsure_count": 0,
        "effective_false_pass_count": 0,
        "excluded_non_machine_pass": 0,
    }
    return out


def _finish_false_pass(out: dict[str, Any]) -> dict[str, Any]:
    counts = out["counts"]
    sample_size = int(counts.get("sample_size") or 0)
    false_pass = int(counts.get("false_pass_count") or 0)
    unsure = int(counts.get("unsure_count") or 0)
    effective = false_pass + unsure
    counts["effective_false_pass_count"] = effective
    out["numerator"] = effective
    out["denominator"] = sample_size
    errs = list(out.get("errors") or [])
    if sample_size <= 0:
        out["value"] = None
        if "false_pass_sample_insufficient" not in errs:
            errs.append("false_pass_sample_insufficient")
    else:
        if effective > sample_size:
            errs.append("false_pass_sample_invalid")
            out["value"] = None
        else:
            out["value"] = effective / sample_size
        if sample_size < int(THRESHOLDS["min_false_pass_sample"]):
            errs.append("false_pass_sample_insufficient")
    out["errors"] = _dedupe(errs)
    return out


def _normalize_sample_list(sample: Sequence[Any]) -> dict[str, Any]:
    out = _empty_false_pass(True, "sample")
    warnings: list[str] = []
    errors: list[str] = []
    seen: dict[str, str] = {}
    valid_rows: list[dict[str, str]] = []
    invalid_entries: list[str] = []
    excluded = 0
    duplicates: list[str] = []
    for i, entry in enumerate(sample):
        if not isinstance(entry, Mapping):
            invalid_entries.append(f"entry[{i}]:not_mapping")
            continue
        rid = entry.get("reaction_id", entry.get("id", entry.get("reaction")))
        rid_s = str(rid).strip() if rid is not None else ""
        if not rid_s:
            invalid_entries.append(f"entry[{i}]:missing_reaction_id")
            continue
        if "machine_pass" in entry and entry.get("machine_pass") is not None:
            mp = _coerce_bool(entry.get("machine_pass"))
            if mp is None:
                invalid_entries.append(f"entry[{i}]:invalid_machine_pass")
                continue
            if not mp:
                excluded += 1
                continue
        else:
            warnings.append(f"sample_entry_missing_machine_pass:{rid_s}")
        result = _coerce_human_result(
            entry.get("human_blind_result", entry.get("human_result", entry.get("blind_result", entry.get("result"))))
        )
        if result is None:
            invalid_entries.append(f"entry[{i}]:invalid_human_blind_result")
            continue
        if rid_s in seen:
            if seen[rid_s] != result:
                errors.append("false_pass_sample_duplicate_conflict")
                invalid_entries.append(f"entry[{i}]:duplicate_conflict:{rid_s}")
            else:
                duplicates.append(rid_s)
            continue
        seen[rid_s] = result
        valid_rows.append({"reaction_id": rid_s, "result": result})
    if invalid_entries:
        errors.append("false_pass_sample_invalid")
    out["warnings"] = _dedupe(warnings)
    out["errors"] = _dedupe(errors)
    out["counts"].update({
        "sample_size": len(valid_rows),
        "false_pass_count": sum(1 for r in valid_rows if r["result"] == "incorrect"),
        "unsure_count": sum(1 for r in valid_rows if r["result"] == "unsure"),
        "excluded_non_machine_pass": excluded,
        "duplicate_reaction_ids": _dedupe(duplicates),
        "invalid_entries": invalid_entries,
        "entry_count": len(sample),
    })
    return _finish_false_pass(out)


def _normalize_sample_counts(raw: Mapping[str, Any]) -> dict[str, Any]:
    out = _empty_false_pass(True, "counts")
    errors: list[str] = []
    warnings: list[str] = []
    sample_size_raw, _ = _first_present(raw, (
        "sample_size", "n", "sample_n", "n_samples", "total", "size", "reviewed",
    ))
    false_raw, _ = _first_present(raw, (
        "false_pass_count", "false_passes", "incorrect_count", "incorrect", "n_false_pass",
    ))
    unsure_raw, _ = _first_present(raw, (
        "unsure_count", "unsure", "uncertain_count", "uncertain", "n_unsure",
    ))
    if sample_size_raw is None:
        if any(k in raw for k in ("rate", "value", "ratio", "percent", "false_pass_rate")):
            errors.append("false_pass_counts_required")
        else:
            errors.append("sample_size_required")
        out["errors"] = errors
        return _finish_false_pass(out)
    sample_size = _as_int(sample_size_raw)
    false_pass = _as_int(false_raw) if false_raw is not None else 0
    unsure = _as_int(unsure_raw) if unsure_raw is not None else 0
    if sample_size is None or false_pass is None or unsure is None:
        errors.append("false_pass_sample_invalid")
        out["errors"] = errors
        return _finish_false_pass(out)
    if sample_size < 0 or false_pass < 0 or unsure < 0:
        errors.append("false_pass_sample_invalid")
    if false_pass + unsure > sample_size:
        errors.append("false_pass_sample_invalid")
    if false_raw is None and unsure_raw is None:
        errors.append("false_pass_counts_required")
    if sample_size == 0:
        errors.append("false_pass_sample_insufficient")
    out["counts"].update({
        "sample_size": sample_size,
        "false_pass_count": false_pass,
        "unsure_count": unsure,
    })
    out["errors"] = _dedupe(errors)
    return _finish_false_pass(out)


def normalize_sample(sample: Any) -> dict[str, Any]:
    """Normalise a false-pass sample list or aggregate counts mapping."""
    if sample is None:
        out = _empty_false_pass(False, "missing")
        out["errors"] = ["missing_sample"]
        return out
    if isinstance(sample, Mapping):
        for key in ("samples", "items", "records", "entries", "sample", "rows"):
            value = sample.get(key)
            if isinstance(value, (list, tuple)):
                return _normalize_sample_list(value)
        nested = sample.get("false_pass_rate")
        if nested is not None and not isinstance(nested, (int, float, str)):
            return normalize_sample(nested)
        if any(k in sample for k in (
            "sample_size", "n", "sample_n", "n_samples", "total", "size",
            "false_pass_count", "false_passes", "incorrect_count", "unsure_count",
            "unsure", "false_pass_rate", "rate", "value",
        )):
            return _normalize_sample_counts(sample)
        out = _empty_false_pass(True, "invalid")
        out["errors"] = ["false_pass_sample_invalid"]
        return out
    if isinstance(sample, (list, tuple)):
        return _normalize_sample_list(sample)
    out = _empty_false_pass(True, "invalid")
    out["errors"] = ["false_pass_counts_required"]
    return out


def _normalize_false_pass_metric(raw: Any) -> dict[str, Any]:
    if raw is None:
        return normalize_sample(None)
    if isinstance(raw, (list, tuple, Mapping)):
        return normalize_sample(raw)
    # A bare scalar rate cannot prove sample_size >= 20.
    out = _empty_false_pass(True, "invalid")
    rate, err = _parse_rate_value(raw)
    if err:
        out["errors"] = [err]
    out["errors"] = _dedupe(list(out["errors"]) + ["false_pass_counts_required"])
    out["value"] = rate
    return out


# ---------------------------------------------------------------------------
# Structure normalisation
# ---------------------------------------------------------------------------


def _normalize_structure(raw: Any, *, gold: Any = None,
                         state_legacy_cache_used: Any = None) -> dict[str, Any]:
    out = _empty_norm("structure_accuracy")
    out["counts"] = {
        "structures_expected": 0,
        "structures_correct": 0,
        "structures_correct_eligible": 0,
        "legacy_cache_used": 0,
        "raw_value": None,
    }
    warnings: list[str] = []
    counts: dict[str, Any] | None = None
    state_legacy: int | None = None
    state_legacy_error: str | None = None
    if state_legacy_cache_used is not None:
        state_legacy = _as_int(state_legacy_cache_used)
        if state_legacy is None or state_legacy < 0:
            state_legacy_error = "invalid_state_legacy_cache_used"
            state_legacy = 0
    if gold is not None:
        counts = compute_structure_accuracy_from_gold(gold)
        if raw is not None:
            warnings.append("gold_overrides_structure_accuracy_metric")
    elif raw is None:
        out["errors"] = ["missing_gold"]
        if state_legacy:
            out["errors"].append("legacy_cache_used")
            out["counts"]["legacy_cache_used"] = state_legacy
            out["counts"]["state_legacy_cache_used"] = state_legacy
        if state_legacy_error:
            out["errors"].append(state_legacy_error)
        return out
    elif isinstance(raw, Mapping):
        records = _find_gold_records(raw)
        if records is not None:
            counts = _gold_counts_from_records(records)
        else:
            exp, _ = _first_present(raw, (
                "structures_expected", "expected_structures", "structures_total",
                "total_structures", "expected", "n_structures",
            ))
            cor, _ = _first_present(raw, (
                "structures_correct", "correct_structures", "n_correct", "correct", "matched",
            ))
            if exp is None and cor is None:
                out["basis"] = "invalid"
                out["errors"] = ["missing_gold", "structure_counts_required"]
                if state_legacy:
                    out["errors"].append("legacy_cache_used")
                    out["counts"]["legacy_cache_used"] = state_legacy
                    out["counts"]["state_legacy_cache_used"] = state_legacy
                if state_legacy_error:
                    out["errors"].append(state_legacy_error)
                return out
            counts = _gold_counts_from_mapping(raw)
    else:
        out["basis"] = "invalid"
        out["errors"] = ["missing_gold", "structure_counts_required"]
        if state_legacy:
            out["errors"].append("legacy_cache_used")
            out["counts"]["legacy_cache_used"] = state_legacy
            out["counts"]["state_legacy_cache_used"] = state_legacy
        if state_legacy_error:
            out["errors"].append(state_legacy_error)
        return out

    out["present"] = True
    errors = list(counts.get("errors") or [])
    warnings.extend(counts.get("warnings") or [])
    expected = _as_int(counts.get("structures_expected")) or 0
    correct = _as_int(counts.get("structures_correct")) or 0
    explicit_legacy = _as_int(counts.get("legacy_cache_used")) or 0
    eligible_base = counts.get("structures_correct_eligible")
    eligible_base_i = _as_int(eligible_base)
    if eligible_base_i is None:
        eligible_base_i = max(0, correct - explicit_legacy)

    if state_legacy_error:
        errors.append(state_legacy_error)
    total_legacy = max(explicit_legacy, state_legacy or 0)
    eligible = max(0, min(eligible_base_i, correct - total_legacy))

    if state_legacy is not None and state_legacy > 0:
        errors.append("legacy_cache_used")
    if total_legacy > 0 and "legacy_cache_used" not in errors:
        errors.append("legacy_cache_used")

    out["basis"] = "gold_records" if counts.get("basis") == "gold_records" else "counts"
    out["errors"] = _dedupe(errors)
    out["warnings"] = _dedupe(warnings)
    out["numerator"] = eligible
    out["denominator"] = expected
    out["counts"].update({
        "structures_expected": expected,
        "structures_correct": correct,
        "structures_correct_eligible": eligible,
        "legacy_cache_used": total_legacy,
        "explicit_legacy_cache_used": explicit_legacy,
        "state_legacy_cache_used": state_legacy if state_legacy is not None else 0,
        "by_tier": counts.get("by_tier") or {},
        "by_role": counts.get("by_role") or {},
        "records": counts.get("records"),
        "gold_basis": counts.get("basis"),
    })
    if expected > 0 and 0 <= correct <= expected and eligible <= expected:
        out["counts"]["raw_value"] = correct / expected
        if not any(e in out["errors"] for e in (
            "invalid_counts", "negative_counts", "numerator_exceeds_denominator",
            "zero_denominator", "legacy_cache_used_exceeds_expected",
        )):
            out["value"] = eligible / expected
    if "legacy_cache_used" in out["errors"]:
        out["counts"]["legacy_cache_used"] = total_legacy
    return out


# ---------------------------------------------------------------------------
# Normalise all metrics
# ---------------------------------------------------------------------------

_FLAT_COUNT_KEYS = (
    "applicable_reactions", "extracted_reactions", "not_applicable_reactions",
    "structures_expected", "structures_correct", "structures_legacy_cache_used",
    "legacy_cache_used", "eligible_reactions", "complete_reactions",
    "sample_size", "false_pass_count", "unsure_count",
    "state_legacy_cache_used",
)


def extract_metrics_payload(payload: Any) -> dict[str, Any]:
    """Extract gate metrics from a cohort-metrics mapping (tolerant of a 'metrics' wrapper)."""
    if not isinstance(payload, Mapping):
        return {}
    out: dict[str, Any] = {}
    nested = payload.get("metrics")
    if isinstance(nested, Mapping):
        for key in GATE_KEYS:
            if key in nested:
                out[key] = nested[key]
        for key in _FLAT_COUNT_KEYS:
            if key in nested and key not in out:
                out[key] = nested[key]
    for key in GATE_KEYS:
        if key in payload:
            out[key] = payload[key]
    for key in _FLAT_COUNT_KEYS:
        if key in payload and key not in out:
            out[key] = payload[key]
    return out
