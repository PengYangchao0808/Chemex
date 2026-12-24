from __future__ import annotations
from collections.abc import Mapping, Sequence
from typing import Any
from chemex.engine.metrics import (
    CRITERIA,
    GATE_KEYS,
    NOTES,
    SCHEMA,
    THRESHOLDS,
    _as_int,
    _coerce_bool,
    _dedupe,
    _first_present,
    _normalize_coverage,
    _normalize_slot,
    _utc_now,
)
from chemex.engine.samples import (
    _normalize_false_pass_metric,
    _normalize_structure,
    normalize_sample,
)


def normalize_metrics(metrics: Any = None, sample: Any = None, *, gold: Any = None,
                      state_legacy_cache_used: Any = None) -> dict[str, dict[str, Any]]:
    """Normalise raw metrics/counts into canonical gate values (no thresholding).

    This function has no side effects and does not mutate its inputs.  It returns
    a mapping with the four gate keys; each value has value/numerator/denominator,
    basis, errors, warnings and gate-specific counts.  Missing inputs produce
    fail-closed 'missing' entries (e.g. missing_gold / missing_sample).
    """
    src: dict[str, Any] = {}
    if isinstance(metrics, Mapping):
        original = dict(metrics)
        nested = original.get("metrics")
        if isinstance(nested, Mapping):
            src.update(nested)
        src.update({k: original[k] for k in original if k not in ("metrics",)})
    else:
        original = {}

    embedded_legacy = src.get("state_legacy_cache_used")
    if embedded_legacy is not None:
        if state_legacy_cache_used is None:
            state_legacy_cache_used = embedded_legacy
        else:
            a = _as_int(state_legacy_cache_used)
            b = _as_int(embedded_legacy)
            if a is not None and b is not None:
                state_legacy_cache_used = max(a, b)

    if gold is None:
        for key in ("gold", "structure_gold", "gold_structures"):
            if key in src and src[key] is not None:
                gold = src[key]
                break

    if sample is None:
        for key in ("sample", "false_pass_sample", "samples"):
            if key in src and src[key] is not None:
                sample = src[key]
                break
        if sample is None and isinstance(src.get("false_pass_rate"), (list, tuple)):
            sample = src["false_pass_rate"]

    # Assemble flat count bundles when gate keys are absent.
    coverage_raw = src.get("extractable_reaction_coverage")
    if coverage_raw is None and any(k in src for k in ("applicable_reactions", "extracted_reactions")):
        coverage_raw = {
            k: src[k] for k in ("applicable_reactions", "extracted_reactions",
                                "not_applicable_reactions") if k in src
        }
    structure_raw = src.get("structure_accuracy")
    if structure_raw is None and any(k in src for k in ("structures_expected", "structures_correct")):
        structure_raw = {
            k: src[k] for k in ("structures_expected", "structures_correct",
                                "legacy_cache_used", "structures_legacy_cache_used") if k in src
        }
    slot_raw = src.get("complete_slot_rate")
    if slot_raw is None and any(k in src for k in ("eligible_reactions", "complete_reactions")):
        slot_raw = {k: src[k] for k in ("eligible_reactions", "complete_reactions") if k in src}
    false_raw = src.get("false_pass_rate")
    if false_raw is None and any(k in src for k in ("sample_size", "false_pass_count")):
        false_raw = {
            k: src[k] for k in ("sample_size", "false_pass_count", "unsure_count") if k in src
        }

    coverage = _normalize_coverage(coverage_raw)
    structure = _normalize_structure(
        structure_raw, gold=gold, state_legacy_cache_used=state_legacy_cache_used,
    )
    slot = _normalize_slot(slot_raw)

    if sample is not None:
        false_pass = normalize_sample(sample)
        if false_raw is not None:
            false_pass["warnings"] = _dedupe(list(false_pass.get("warnings") or []) + [
                "sample_overrides_false_pass_rate_metric"
            ])
    else:
        false_pass = _normalize_false_pass_metric(false_raw)

    return {
        "extractable_reaction_coverage": coverage,
        "structure_accuracy": structure,
        "complete_slot_rate": slot,
        "false_pass_rate": false_pass,
    }


# ---------------------------------------------------------------------------
# Gate evaluation
# ---------------------------------------------------------------------------


def _missing_code(key: str) -> str:
    return {
        "extractable_reaction_coverage": "missing_extractable_reaction_coverage",
        "structure_accuracy": "missing_gold",
        "complete_slot_rate": "missing_complete_slot_rate",
        "false_pass_rate": "missing_sample",
    }[key]


def _failure_code(key: str, error: str) -> str:
    if error == "missing_gold":
        return "missing_gold"
    if error == "missing_sample":
        return "missing_sample"
    if error in {"missing_extractable_reaction_coverage", "missing_complete_slot_rate"}:
        return error
    if error == "zero_denominator":
        return f"{key}_zero_denominator"
    if error in {
        "invalid_counts", "negative_counts", "numerator_exceeds_denominator",
        "legacy_cache_used_exceeds_expected", "invalid_state_legacy_cache_used",
    }:
        return f"{key}_invalid_counts"
    if error in {"invalid_rate", "rate_out_of_range"}:
        return f"{key}_invalid_rate"
    if error == "structure_counts_required":
        return "structure_accuracy_counts_required"
    if error == "legacy_cache_used":
        return "structure_accuracy_legacy_cache_used"
    if error in {"false_pass_sample_insufficient"}:
        return "false_pass_sample_insufficient"
    if error in {"false_pass_sample_invalid"}:
        return "false_pass_sample_invalid"
    if error in {"false_pass_sample_duplicate_conflict"}:
        return "false_pass_sample_duplicate_conflict"
    if error in {"false_pass_counts_required", "sample_size_required"}:
        return "false_pass_counts_required"
    if error.startswith("gold_") or error.startswith("gold_record_"):
        return "structure_accuracy_invalid_gold"
    if error.startswith(key):
        return error
    return f"{key}_{error}"


def _threshold_failed(key: str, value: float) -> bool:
    threshold = float(THRESHOLDS[key])
    if key == "false_pass_rate":
        return value > threshold + 1e-12
    return value + 1e-12 < threshold


def _check_detail(key: str, norm: Mapping[str, Any], reasons: Sequence[str]) -> str:
    counts = norm.get("counts") or {}
    value = norm.get("value")
    if key == "extractable_reaction_coverage":
        if norm.get("basis") == "counts":
            return (f"{counts.get('extracted_reactions')}/{counts.get('applicable_reactions')} = "
                    f"{value if value is None else round(value, 6)} >= {THRESHOLDS[key]}")
        if value is not None:
            return f"rate {round(value, 6)} >= {THRESHOLDS[key]} (basis: {norm.get('basis')})"
    if key == "structure_accuracy":
        if norm.get("basis") in {"counts", "gold_records"}:
            return (f"eligible correct {counts.get('structures_correct_eligible')}/"
                    f"{counts.get('structures_expected')} = {value if value is None else round(value, 6)} "
                    f">= {THRESHOLDS[key]} (legacy_cache_used={counts.get('legacy_cache_used')})")
        if value is not None:
            return f"rate {round(value, 6)} >= {THRESHOLDS[key]} (basis: {norm.get('basis')})"
    if key == "complete_slot_rate":
        if norm.get("basis") == "counts":
            return (f"{counts.get('complete_reactions')}/{counts.get('eligible_reactions')} = "
                    f"{value if value is None else round(value, 6)} >= {THRESHOLDS[key]}")
        if value is not None:
            return f"rate {round(value, 6)} >= {THRESHOLDS[key]} (basis: {norm.get('basis')})"
    if key == "false_pass_rate":
        if norm.get("basis") in {"sample", "counts"}:
            return (f"effective false passes {counts.get('effective_false_pass_count')}/"
                    f"{counts.get('sample_size')} = {value if value is None else round(value, 6)} "
                    f"<= {THRESHOLDS[key]} (sample_size={counts.get('sample_size')} >= "
                    f"{int(THRESHOLDS['min_false_pass_sample'])})")
        if value is not None:
            return f"rate {round(value, 6)} <= {THRESHOLDS[key]} (basis: {norm.get('basis')})"
    if reasons:
        return "; ".join(reasons)
    return "missing"


def _build_check(key: str, norm: Mapping[str, Any]) -> dict[str, Any]:
    errors = list(norm.get("errors") or [])
    warnings = list(norm.get("warnings") or [])
    present = bool(norm.get("present"))
    value = norm.get("value")
    if not present and not errors:
        errors = [_missing_code(key)]
    reasons = [_failure_code(key, e) for e in errors]
    if value is not None and _threshold_failed(key, float(value)):
        reasons.append(f"{key}_above_threshold" if key == "false_pass_rate" else f"{key}_below_threshold")
    reasons = _dedupe(reasons)
    passed = present and value is not None and not reasons
    status = "pass" if passed else ("unknown" if not present else "fail")
    counts = dict(norm.get("counts") or {})
    if key == "false_pass_rate":
        counts.setdefault("sample_size", 0)
        counts.setdefault("min_sample_size", int(THRESHOLDS["min_false_pass_sample"]))
    check = {
        "passed": passed,
        "status": status,
        "value": value,
        "threshold": THRESHOLDS[key],
        "operator": "<=" if key == "false_pass_rate" else ">=",
        "numerator": norm.get("numerator"),
        "denominator": norm.get("denominator"),
        "basis": norm.get("basis"),
        "reason": reasons[0] if reasons else "ok",
        "reasons": reasons,
        "detail": _check_detail(key, norm, reasons),
        "counts": counts,
        "warnings": warnings,
    }
    if key == "false_pass_rate":
        check["sample_size"] = counts.get("sample_size")
        check["min_sample_size"] = int(THRESHOLDS["min_false_pass_sample"])
    return check


def _metric_entry(norm: Mapping[str, Any]) -> dict[str, Any]:
    counts = dict(norm.get("counts") or {})
    entry = {
        "value": norm.get("value"),
        "numerator": norm.get("numerator"),
        "denominator": norm.get("denominator"),
        "basis": norm.get("basis"),
        "errors": list(norm.get("errors") or []),
        "warnings": list(norm.get("warnings") or []),
    }
    entry.update(counts)
    entry["counts"] = counts
    return entry


def evaluate_gates(metrics: Any = None, sample: Any = None, *, gold: Any = None,
                   state_legacy_cache_used: Any = None,
                   evaluated_at: str | None = None) -> dict[str, Any]:
    """Evaluate the four P6 hard gates.  Pure, read-only and JSON-serialisable.

    Parameters
    ----------
    metrics:
        Mapping with gate keys (see module docstring) or flat counts.  May also
        carry an embedded "gold"/"sample" payload.
    sample:
        False-pass sample list or aggregate counts; overrides any embedded
        false_pass_rate metric.
    gold:
        Explicit frozen gold records/counts for structure_accuracy; overrides
        any structure_accuracy metric.
    state_legacy_cache_used:
        Count of state units using legacy cache.  Any positive value fails the
        structure gate (conservative cross-check against explicit gold).
    evaluated_at:
        Optional fixed ISO timestamp (defaults to current UTC).

    Returns a dict with checks, failures, metrics, thresholds, frozen,
    manual_review_unlocked, eligible, unlocked and evaluated_at.  It never
    signs or modifies human_confirmed.
    """
    invalid_metrics = metrics is not None and not isinstance(metrics, Mapping)
    normalized = normalize_metrics(
        metrics, sample=sample, gold=gold,
        state_legacy_cache_used=state_legacy_cache_used,
    )

    checks = {key: _build_check(key, normalized[key]) for key in GATE_KEYS}
    failures: list[str] = []
    failure_details: dict[str, str] = {}
    for key in GATE_KEYS:
        for code in checks[key]["reasons"]:
            if code not in failures:
                failures.append(code)
            if code not in failure_details:
                failure_details[code] = f"{key}: {checks[key]['detail']}"
    if invalid_metrics:
        failures.insert(0, "invalid_metrics")
        failure_details["invalid_metrics"] = "metrics must be a mapping; got " + type(metrics).__name__

    all_passed = all(checks[key]["passed"] for key in GATE_KEYS) and not invalid_metrics
    sample_size = int((normalized["false_pass_rate"].get("counts") or {}).get("sample_size") or 0)
    unlocked = bool(all_passed and sample_size >= int(THRESHOLDS["min_false_pass_sample"]))
    missing_data: list[str] = []
    if normalized["extractable_reaction_coverage"].get("basis") == "missing":
        missing_data.append("coverage")
    if normalized["structure_accuracy"].get("basis") == "missing" or "missing_gold" in normalized["structure_accuracy"].get("errors", []):
        missing_data.append("gold")
    if normalized["complete_slot_rate"].get("basis") == "missing":
        missing_data.append("slots")
    if normalized["false_pass_rate"].get("basis") == "missing" or "missing_sample" in normalized["false_pass_rate"].get("errors", []):
        missing_data.append("sample")
    elif any(e in normalized["false_pass_rate"].get("errors", []) for e in ("false_pass_counts_required", "sample_size_required")):
        missing_data.append("sample")

    metrics_out = {key: _metric_entry(normalized[key]) for key in GATE_KEYS}
    warnings: list[str] = []
    for key in GATE_KEYS:
        warnings.extend(normalized[key].get("warnings") or [])
    warnings = _dedupe(warnings)

    result: dict[str, Any] = {
        "schema": SCHEMA,
        "evaluated_at": evaluated_at or _utc_now(),
        "thresholds": dict(THRESHOLDS),
        "criteria": dict(CRITERIA),
        "checks": checks,
        "failures": failures,
        "failure_details": failure_details,
        "metrics": metrics_out,
        "missing_data": missing_data,
        "warnings": warnings,
        "all_gates_passed": bool(all_passed),
        "gates_passed": bool(all_passed),
        "sample_size": sample_size,
        "eligible": unlocked,
        "unlocked": unlocked,
        "manual_review_unlocked": unlocked,
        "frozen": not unlocked,
        "m4_frozen": not unlocked,
        "m4_state": "UNLOCKED_FOR_MANUAL_REVIEW" if unlocked else "FROZEN",
        "status": "unlocked_for_manual_review" if unlocked else "frozen",
        "reason": failures[0] if failures else "all_hard_gates_passed",
        "human_confirmed": False,
        "requires_human_confirmation": True,
        "notes": list(NOTES),
    }
    result["state_legacy_cache_used"] = int(
        normalized["structure_accuracy"].get("counts", {}).get("state_legacy_cache_used", 0) or 0
    )
    return result


# ---------------------------------------------------------------------------
# P6 state summarisation (read-only)
# ---------------------------------------------------------------------------

_STATE_UNIT_TOPOLOGY_KEYS = ("scheme_topology", "topology", "graph_topology")
_STATE_GRAPH_LIST_KEYS = ("edges", "reaction_edges", "arrows")
_GRAPH_ID_KEYS = ("graph_id", "scheme_id", "id", "graph_uid", "family_id")


def _graph_edges(graph: Mapping[str, Any]) -> list[Any] | None:
    for key in _STATE_GRAPH_LIST_KEYS:
        value = graph.get(key)
        if isinstance(value, (list, tuple)):
            return list(value)
    return None


def _graph_edge_count(graph: Mapping[str, Any]) -> int | None:
    edges = _graph_edges(graph)
    if edges is not None:
        return len(edges)
    value, _ = _first_present(graph, (
        "edges_count", "edge_count", "n_edges", "reaction_edges_count", "arrows_count",
    ))
    return _as_int(value)


def _graph_topology(graph: Mapping[str, Any]) -> str:
    value, _ = _first_present(graph, ("topology", "scheme_topology", "kind"))
    return str(value).strip().lower() if value is not None else "unknown"


def _graph_deduplicated(graph: Mapping[str, Any]) -> bool:
    return _coerce_bool(graph.get("deduplicated")) is True


def _graph_applicable(graph: Mapping[str, Any]) -> bool:
    topology = _graph_topology(graph)
    # A deduplicated generic/duplicate graph is not a countable edge set
    # (e.g. a generic Scheme 3 arrow duplicating Table 1 rows).  The lead P6
    # state marks these with deduplicated=true and excludes them from
    # counts.applicable_reaction_edges.
    if _graph_deduplicated(graph):
        return False
    if topology == "not_applicable":
        return False
    if _coerce_bool(graph.get("not_applicable")) is True:
        return False
    if "applicable" in graph and graph.get("applicable") is not None:
        b = _coerce_bool(graph.get("applicable"))
        if b is not None:
            return b
    return True


def _graph_unit_refs(graph: Mapping[str, Any]) -> list[str]:
    raw = None
    for key in ("unit_uids", "units", "unit_ids", "unit_uids_list"):
        if key in graph and graph[key] is not None:
            raw = graph[key]
            break
    refs: list[str] = []
    if isinstance(raw, str):
        refs = [raw]
    elif isinstance(raw, (list, tuple)):
        for item in raw:
            if isinstance(item, str):
                refs.append(item)
            elif isinstance(item, Mapping):
                v = item.get("unit_uid") or item.get("label")
                if isinstance(v, str):
                    refs.append(v)
    return refs


def _graph_id(graph: Mapping[str, Any], index: int) -> str:
    for key in _GRAPH_ID_KEYS:
        value = graph.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return f"graph-{index + 1}"


def _extract_graphs(meta: Mapping[str, Any], state: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw = None
    for container in (meta, state):
        if isinstance(container, Mapping):
            for key in ("reaction_graphs", "graphs"):
                if key in container and container[key] is not None:
                    raw = container[key]
                    break
        if raw is not None:
            break
    graphs: list[dict[str, Any]] = []
    if isinstance(raw, Mapping):
        for gid, item in raw.items():
            if isinstance(item, Mapping):
                g = dict(item)
                g.setdefault("graph_id", g.get("scheme_id") or str(gid))
                graphs.append(g)
            else:
                graphs.append({"graph_id": str(gid)})
    elif isinstance(raw, (list, tuple)):
        for idx, item in enumerate(raw):
            if isinstance(item, Mapping):
                g = dict(item)
                if not any(g.get(k) for k in _GRAPH_ID_KEYS):
                    g["graph_id"] = f"graph-{idx + 1}"
                graphs.append(g)
            else:
                graphs.append({"graph_id": f"graph-{idx + 1}"})
    return graphs
