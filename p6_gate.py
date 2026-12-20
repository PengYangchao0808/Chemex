"""ChemEx P6 acceptance hard gates and M4 freeze metrics.

This module is deliberately read-only and side-effect free.  It evaluates the
four P6 hard gates that must ALL pass before M4 manual review may be unlocked:

1. extractable_reaction_coverage >= 0.95
   Among applicable atomic reaction edges (NOT_APPLICABLE graphs/edges are
   excluded from the denominator), the fraction that have a terminal product
   structure (VERIFIED_DRAWN, INFERRED_BRIDGED or INFERRED_SINGLE, with a
   non-empty product_smiles).  A zero denominator fails closed.

2. structure_accuracy >= 0.90
   Covers ALL substrate and product structure slots.  Only explicitly supplied
   gold/expected-set counts or records are authoritative -- state provenance
   tiers are never guessed into a gold answer.  Only VERIFIED_DRAWN and
   INFERRED_BRIDGED may count as correct; INFERRED_SINGLE and UNRESOLVED_GAP
   never count.  Any legacy structure cache use (legacy_cache / p3_* / p2_*
   provenance) is excluded from correctness AND fails the gate.  Missing or
   insufficient gold -> fail closed (unknown, not unlocked).

3. complete_slot_rate >= 0.90
   Eligible applicable reaction rows that have reactant_smiles, product_smiles,
   conditions, and -- when the source reports a yield -- a usable yield field
   (yield_percent numeric or yield_raw non-empty / non-placeholder).  Zero
   denominator fails closed.

4. false_pass_rate <= 0.05
   Human blind-review of at least 20 machine-pass reactions.  Rate is
   (false_pass_count + unsure_count) / sample_size; "unsure" is counted as an
   error conservatively.  Fewer than 20 valid samples fails closed.

The result never writes a database and never signs human_confirmed.  Unlocking
manual review only makes rows eligible for the separate, human-driven loopback
review flow; human_confirmed stays false here.

Public API
----------
- THRESHOLDS
- normalize_metrics(metrics, sample=None, *, gold=None, state_legacy_cache_used=None)
- normalize_sample(sample)
- compute_structure_accuracy_from_gold(gold)
- evaluate_gates(metrics, sample=None, *, gold=None, state_legacy_cache_used=None,
                 evaluated_at=None) -> JSON-serialisable dict
- is_legacy_provenance(value)
- gate_from_state_dirs(state_dirs) -> P6 state summary dict
- metrics_from_state_summary(summary)
- extract_metrics_payload(payload)
- evaluate_state_dirs(state_dirs, metrics=None, sample=None, *, gold=None)

Metrics input shapes
--------------------
A metrics mapping may use any of these per-gate shapes::

    "extractable_reaction_coverage": {"applicable_reactions": 20, "extracted_reactions": 19}
    "extractable_reaction_coverage": 0.95          # fraction, or 95.0 / "95%" as percent
    "structure_accuracy": {"structures_expected": 100, "structures_correct": 90,
                           "legacy_cache_used": 0}
    "structure_accuracy": {"records": [{"structure_id": ..., "role": "product",
                                        "provenance_tier": "VERIFIED_DRAWN",
                                        "correct": true, "legacy_cache": false}, ...]}
    "complete_slot_rate": {"eligible_reactions": 20, "complete_reactions": 18}
    "false_pass_rate": {"sample_size": 20, "false_pass_count": 1, "unsure_count": 0}
    "false_pass_rate": [{"reaction_id": ..., "machine_pass": true,
                         "human_blind_result": "correct"}, ...]

A scalar 0..1 value is a fraction; a scalar >1 and <=100 (or a string ending in
"%") is treated as a percentage and divided by 100.  Structure accuracy and
false-pass rate require explicit counts/sample; a bare scalar is not enough to
prove the denominator/sample-size requirements and fails closed.

Gold JSON can be a list of structure records, a mapping with "records"/"items"/
"structures", or a mapping of counts.  Sample JSON can be a list of sample
records or an aggregate counts mapping.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = "chemex.p6-gate.v1"
STATE_SUMMARY_SCHEMA = "chemex.p6-state-summary.v1"

THRESHOLDS: dict[str, float] = {
    "extractable_reaction_coverage": 0.95,
    "structure_accuracy": 0.90,
    "complete_slot_rate": 0.90,
    "false_pass_rate": 0.05,
    "min_false_pass_sample": 20,
}

GATE_KEYS = (
    "extractable_reaction_coverage",
    "structure_accuracy",
    "complete_slot_rate",
    "false_pass_rate",
)
RATE_GATE_KEYS = (
    "extractable_reaction_coverage",
    "structure_accuracy",
    "complete_slot_rate",
)

PROVENANCE_TIERS = (
    "VERIFIED_DRAWN",
    "INFERRED_BRIDGED",
    "INFERRED_SINGLE",
    "UNRESOLVED_GAP",
)
TERMINAL_TIERS = frozenset({"VERIFIED_DRAWN", "INFERRED_BRIDGED", "INFERRED_SINGLE"})
ACCURACY_TIERS = frozenset({"VERIFIED_DRAWN", "INFERRED_BRIDGED"})
SCHEME_TOPOLOGIES = (
    "single_step",
    "multi_step_route",
    "scope_or_divergent",
    "not_applicable",
)

CRITERIA = {
    "extractable_reaction_coverage": (
        ">= 0.95: extracted terminal structures / applicable reactions "
        "(NOT_APPLICABLE excluded; zero denominator fails)"
    ),
    "structure_accuracy": (
        ">= 0.90: VERIFIED_DRAWN + INFERRED_BRIDGED correct / all substrate+product "
        "structure slots from explicit frozen gold; INFERRED_SINGLE never correct; "
        "legacy cache use fails"
    ),
    "complete_slot_rate": (
        ">= 0.90: complete applicable reaction rows (reactant_smiles + product_smiles "
        "+ conditions + usable yield when source has yield); zero denominator fails"
    ),
    "false_pass_rate": (
        "<= 0.05: (false_pass_count + unsure_count) / sample_size, sample_size >= 20; "
        "insufficient sample fails"
    ),
}

NOTES = [
    "manual_review_unlocked only opens M4 manual review; it never signs human_confirmed.",
    "human_confirmed is always false here; a human must confirm rows in the loopback workbench.",
    "Structure accuracy requires explicit gold counts or records; state provenance tiers are not gold.",
    "Any legacy cache use (legacy_cache / p3_* / p2_* provenance) fails the structure gate.",
    "INFERRED_SINGLE and UNRESOLVED_GAP never count as correct structures.",
    "unsure human blind-review results count as false passes (conservative).",
    "Scalar rates in (1, 100] or strings ending in '%' are treated as percentages.",
    "A zero denominator fails closed; fewer than 20 false-pass samples fails closed.",
]

# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _finite(value: Any) -> float | None:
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


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer():
            return int(value)
        return None
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        try:
            f = float(s)
        except ValueError:
            return None
        if math.isfinite(f) and f.is_integer():
            return int(f)
    return None


def _truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() not in {
            "", "0", "false", "no", "none", "null", "n/a", "na", "nan", "-",
        }
    return bool(value)


def _coerce_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return bool(value)
    if isinstance(value, str):
        s = value.strip().lower()
        if s in {"true", "yes", "y", "1", "present", "reported", "required", "correct",
                 "match", "matched", "pass", "passed", "ok", "extracted", "converged",
                 "verified"}:
            return True
        if s in {"false", "no", "n", "0", "absent", "none", "not_reported", "nr", "n/a",
                 "na", "incorrect", "mismatch", "fail", "failed", "wrong", "missing",
                 "not_applicable", "unknown"}:
            return False
    return None


def _first_present(mapping: Mapping[str, Any], keys: Sequence[str]) -> tuple[Any, str | None]:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key], key
    return None, None


def _parse_rate_value(value: Any) -> tuple[float | None, str | None]:
    """Return (0..1 rate, error).  0..1 is a fraction; (1,100] or '%' is percent."""
    if isinstance(value, bool):
        return None, "invalid_rate"
    is_percent = isinstance(value, str) and value.strip().endswith("%")
    f = _finite(value)
    if f is None:
        return None, "invalid_rate"
    if f < 0:
        return None, "rate_out_of_range"
    if is_percent:
        if f > 100:
            return None, "rate_out_of_range"
        return f / 100.0, None
    if f <= 1.0:
        return f, None
    if f <= 100.0:
        return f / 100.0, None
    return None, "rate_out_of_range"


def _rate_from_mapping(raw: Mapping[str, Any]) -> tuple[float | None, str | None]:
    for key in ("rate", "value", "ratio"):
        if key in raw and raw[key] is not None:
            return _parse_rate_value(raw[key])
    if "percent" in raw and raw["percent"] is not None:
        f = _finite(raw["percent"])
        if f is None or f < 0 or f > 100:
            return None, "rate_out_of_range"
        return f / 100.0, None
    return None, None


def load_json_file(path: str | Path) -> Any:
    """Read a UTF-8 (BOM-tolerant) JSON file.  Never writes."""
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


# ---------------------------------------------------------------------------
# Legacy provenance detection
# ---------------------------------------------------------------------------

_LEGACY_STR_RE = re.compile(
    r"(?<![a-z0-9])p[23](?:_|-|\s+(?:cache|cached|ledger|unit|units|snapshot|ocr|e2e))",
    re.IGNORECASE,
)
_LEGACY_BOOL_KEYS = (
    "legacy_cache",
    "used_legacy_cache",
    "legacy_cache_used",
    "from_legacy_cache",
    "is_legacy_cache",
    "legacy_cache_hit",
)


def _legacy_bool_key(key: Any) -> bool:
    k = str(key).strip().lower()
    return "legacy" in k and "cache" in k


def is_legacy_provenance(value: Any) -> bool:
    """Return True if a provenance value mentions a legacy cache.

    Matches explicit legacy_cache flags plus p2_* / p3_* / "p3 cache" style
    provenance strings.  P4 VLM loop provenance (p4_vlm_loop / p4_ledger_final)
    is not itself a legacy cache.
    """
    if value is None or value is False:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        s = value.strip().lower()
        if not s:
            return False
        if "legacy" in s and "cache" in s:
            return True
        return bool(_LEGACY_STR_RE.search(s))
    if isinstance(value, Mapping):
        for k, v in value.items():
            if _legacy_bool_key(k) and _truthy(v):
                return True
            if isinstance(k, str) and _LEGACY_STR_RE.search(k.lower()) and _truthy(v):
                return True
            if isinstance(v, (Mapping, list, tuple, set, str)) and is_legacy_provenance(v):
                return True
        return False
    if isinstance(value, (list, tuple, set)):
        return any(is_legacy_provenance(v) for v in value)
    return False


def _unit_legacy_fields(unit: Mapping[str, Any]) -> list[str]:
    hits: list[str] = []
    for key in _LEGACY_BOOL_KEYS:
        if key in unit and (_coerce_bool(unit.get(key)) is True or is_legacy_provenance(unit.get(key))):
            hits.append(key)
    for key in ("provenance", "provenance_detail", "structure_provenance", "structure_source",
                "reactant_source", "derivation", "route_used", "source"):
        if key in unit and is_legacy_provenance(unit.get(key)):
            if key not in hits:
                hits.append(key)
    return hits


# ---------------------------------------------------------------------------
# Gold / structure accuracy
# ---------------------------------------------------------------------------


def _norm_tier(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).strip().upper().replace("-", "_").replace(" ", "_")
    return s or None


def _norm_role(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).strip().lower().replace("-", "_").replace(" ", "_")
    if s in {"reactant", "reactants", "substrate", "substrates", "starting_material", "sm",
             "reactant_smiles", "substrate_smiles", "starting_materials"}:
        return "reactant"
    if s in {"product", "products", "intermediate", "intermediates", "adduct", "adducts",
             "product_smiles", "product_structure"}:
        return "product"
    return s or None


def _record_correct(record: Mapping[str, Any]) -> bool | None:
    for key in ("correct", "is_correct", "match", "matched", "passed", "passes", "verdict", "result"):
        if key in record:
            value = record[key]
            b = _coerce_bool(value)
            if b is not None:
                return b
            if isinstance(value, str):
                s = value.strip().lower()
                if s in {"correct", "match", "matched", "pass", "passed", "ok", "yes", "true"}:
                    return True
                if s in {"incorrect", "mismatch", "fail", "failed", "no", "false", "wrong"}:
                    return False
    exp = record.get("expected_smiles", record.get("expected"))
    obs = record.get("observed_smiles", record.get("actual_smiles", record.get("actual")))
    if isinstance(exp, str) and isinstance(obs, str):
        return exp.strip() == obs.strip()
    return None


def _record_legacy(record: Mapping[str, Any]) -> bool:
    for key in _LEGACY_BOOL_KEYS:
        if key in record and (_coerce_bool(record.get(key)) is True or is_legacy_provenance(record.get(key))):
            return True
    for key in ("provenance", "provenance_detail", "structure_provenance", "structure_source",
                "source", "derivation", "origin", "route_used"):
        if key in record and is_legacy_provenance(record.get(key)):
            return True
    return False


def _find_gold_records(obj: Any) -> list[Any] | None:
    if isinstance(obj, (list, tuple)):
        return list(obj)
    if isinstance(obj, Mapping):
        for key in ("records", "items", "structures", "entries", "rows", "structure_records",
                    "gold_structures", "gold"):
            value = obj.get(key)
            if isinstance(value, (list, tuple)):
                return list(value)
        nested = obj.get("structure_accuracy")
        if isinstance(nested, Mapping):
            return _find_gold_records(nested)
        nested_gold = obj.get("gold")
        if isinstance(nested_gold, Mapping):
            return _find_gold_records(nested_gold)
    return None


def _gold_counts_from_records(records: Sequence[Any]) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    expected = 0
    raw_correct = 0
    eligible_correct = 0
    legacy = 0
    by_tier: Counter[str] = Counter()
    by_role: Counter[str] = Counter()
    roles_seen: set[str] = set()
    if not records:
        errors.append("missing_gold")
    for i, record in enumerate(records):
        if not isinstance(record, Mapping):
            errors.append(f"gold_record_not_mapping:{i}")
            continue
        n = _as_int(record.get("count", record.get("multiplicity", 1)))
        if n is None or n < 1:
            errors.append(f"gold_record_invalid_count:{i}")
            n = 1
        expected += n
        tier = _norm_tier(record.get("provenance_tier", record.get("tier", record.get("structure_tier"))))
        if tier:
            by_tier[tier] += n
        else:
            by_tier["UNSET"] += n
            warnings.append(f"gold_record_missing_tier:{i}")
        role = _norm_role(record.get("role", record.get("kind", record.get("slot"))))
        if role:
            by_role[role] += n
            roles_seen.add(role)
        legacy_here = _record_legacy(record)
        if legacy_here:
            legacy += n
        correct = _record_correct(record)
        if correct is None:
            errors.append(f"gold_record_missing_correct_flag:{i}")
            correct = False
        if correct:
            raw_correct += n
            if tier in ACCURACY_TIERS and not legacy_here:
                eligible_correct += n
    if roles_seen:
        if not ({"reactant", "product"} <= roles_seen):
            errors.append("gold_roles_incomplete")
    else:
        warnings.append("gold_roles_unverified")
    return {
        "structures_expected": expected,
        "structures_correct": raw_correct,
        "structures_correct_eligible": eligible_correct,
        "legacy_cache_used": legacy,
        "by_tier": dict(by_tier),
        "by_role": dict(by_role),
        "records": len(records),
        "basis": "gold_records",
        "errors": _dedupe(errors),
        "warnings": _dedupe(warnings),
    }


def _gold_counts_from_mapping(mapping: Mapping[str, Any]) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    expected, _ = _first_present(mapping, (
        "structures_expected", "expected_structures", "structures_total", "total_structures",
        "expected", "n_structures",
    ))
    correct, _ = _first_present(mapping, (
        "structures_correct", "correct_structures", "n_correct", "correct", "matched",
    ))
    legacy, legacy_key = _first_present(mapping, (
        "legacy_cache_used", "structures_legacy_cache_used", "legacy_cache_count",
        "legacy_cache", "used_legacy_cache",
    ))
    if expected is None and correct is None and legacy is None:
        return {
            "structures_expected": 0, "structures_correct": 0,
            "structures_correct_eligible": 0, "legacy_cache_used": 0,
            "by_tier": {}, "by_role": {}, "records": None,
            "basis": "missing", "errors": ["missing_gold"], "warnings": [],
        }
    expected_i = _as_int(expected)
    correct_i = _as_int(correct)
    if isinstance(legacy, bool):
        legacy_i: int | None = 1 if legacy else 0
    else:
        legacy_i = _as_int(legacy) if legacy is not None else 0
    if legacy_key is None:
        warnings.append("legacy_cache_used_not_declared")
    if expected_i is None or correct_i is None or legacy_i is None:
        errors.append("invalid_counts")
        expected_i = expected_i if expected_i is not None else 0
        correct_i = correct_i if correct_i is not None else 0
        legacy_i = legacy_i if legacy_i is not None else 0
    if expected_i < 0 or correct_i < 0 or legacy_i < 0:
        errors.append("negative_counts")
    if expected_i == 0:
        errors.append("zero_denominator")
    if correct_i > expected_i:
        errors.append("numerator_exceeds_denominator")
    if legacy_i > expected_i:
        errors.append("legacy_cache_used_exceeds_expected")
    if legacy_i > 0:
        errors.append("legacy_cache_used")
    eligible = max(0, correct_i - legacy_i)
    by_tier = mapping.get("by_tier") or mapping.get("provenance_tiers") or {}
    by_role = mapping.get("by_role") or {}
    return {
        "structures_expected": expected_i,
        "structures_correct": correct_i,
        "structures_correct_eligible": eligible,
        "legacy_cache_used": legacy_i,
        "by_tier": dict(by_tier) if isinstance(by_tier, Mapping) else {},
        "by_role": dict(by_role) if isinstance(by_role, Mapping) else {},
        "records": None,
        "basis": "counts",
        "errors": _dedupe(errors),
        "warnings": _dedupe(warnings),
    }


def compute_structure_accuracy_from_gold(gold: Any) -> dict[str, Any]:
    """Normalise an explicit gold/expected-set payload into structure counts.

    One record represents one expected structure slot (or use "count" for a
    multiplicity).  A record is correct only when it is explicitly correct, its
    provenance tier is VERIFIED_DRAWN or INFERRED_BRIDGED, and it is not from a
    legacy cache.  If records carry roles, both reactant and product roles must
    be covered.  Counts-only payloads are accepted as an explicit frozen gold
    assertion but cannot be checked tier-by-tier here.
    """
    if gold is None:
        return {
            "structures_expected": 0, "structures_correct": 0,
            "structures_correct_eligible": 0, "legacy_cache_used": 0,
            "by_tier": {}, "by_role": {}, "records": None,
            "basis": "missing", "errors": ["missing_gold"], "warnings": [],
        }
    if isinstance(gold, (list, tuple)):
        return _gold_counts_from_records(list(gold))
    if isinstance(gold, Mapping):
        nested = gold.get("structure_accuracy")
        if isinstance(nested, Mapping):
            return compute_structure_accuracy_from_gold(nested)
        records = _find_gold_records(gold)
        if records is not None:
            result = _gold_counts_from_records(records)
            # If the mapping also has explicit counts, surface disagreement as a warning only.
            exp, _ = _first_present(gold, ("structures_expected", "expected_structures", "structures_total"))
            if exp is not None and _as_int(exp) is not None and _as_int(exp) != result["structures_expected"]:
                result["warnings"] = _dedupe(list(result["warnings"]) + ["gold_counts_disagree_with_records"])
            return result
        return _gold_counts_from_mapping(gold)
    return {
        "structures_expected": 0, "structures_correct": 0,
        "structures_correct_eligible": 0, "legacy_cache_used": 0,
        "by_tier": {}, "by_role": {}, "records": None,
        "basis": "invalid", "errors": ["missing_gold"], "warnings": [],
    }


def _empty_norm(key: str) -> dict[str, Any]:
    return {
        "key": key,
        "present": False,
        "basis": "missing",
        "value": None,
        "numerator": None,
        "denominator": None,
        "errors": [],
        "warnings": [],
        "counts": {},
    }


def _dedupe(values: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            out.append(value)
    return out


# ---------------------------------------------------------------------------
# Coverage / slot normalisation
# ---------------------------------------------------------------------------

_COVERAGE_APPLICABLE_KEYS = (
    "applicable_reactions", "reactions_applicable", "applicable_edges", "applicable",
    "reactions_total", "denominator",
)
_COVERAGE_EXTRACTED_KEYS = (
    "extracted_reactions", "reactions_extracted", "extracted_edges", "extracted",
    "terminal_structures", "numerator",
)
_COVERAGE_NOT_APPLICABLE_KEYS = (
    "not_applicable_reactions", "not_applicable_edges", "excluded_not_applicable",
)
_SLOT_ELIGIBLE_KEYS = (
    "eligible_reactions", "reactions_eligible", "eligible", "slots_expected",
    "reactions_expected", "denominator",
)
_SLOT_COMPLETE_KEYS = (
    "complete_reactions", "reactions_complete", "complete", "slots_complete", "numerator",
)


def _normalize_coverage(raw: Any) -> dict[str, Any]:
    out = _empty_norm("extractable_reaction_coverage")
    if raw is None:
        return out
    out["present"] = True
    if isinstance(raw, Mapping):
        app, _ = _first_present(raw, _COVERAGE_APPLICABLE_KEYS)
        ext, _ = _first_present(raw, _COVERAGE_EXTRACTED_KEYS)
        if app is None and ext is None:
            rate, err = _rate_from_mapping(raw)
            if rate is not None or err:
                out["basis"] = "rate"
                out["value"] = rate
                if err:
                    out["errors"] = [err]
                return out
            out["basis"] = "invalid"
            out["errors"] = ["invalid_counts"]
            return out
        app_i = _as_int(app)
        ext_i = _as_int(ext)
        if app_i is None or ext_i is None:
            out["basis"] = "invalid"
            out["errors"] = ["invalid_counts"]
            return out
        not_app_raw, _ = _first_present(raw, _COVERAGE_NOT_APPLICABLE_KEYS)
        not_app_i = _as_int(not_app_raw) if not_app_raw is not None else None
        out["numerator"] = ext_i
        out["denominator"] = app_i
        out["counts"] = {
            "applicable_reactions": app_i,
            "extracted_reactions": ext_i,
            "not_applicable_reactions": not_app_i,
        }
        errs: list[str] = []
        if app_i < 0 or ext_i < 0:
            errs.append("negative_counts")
        elif app_i == 0:
            errs.append("zero_denominator")
        elif ext_i > app_i:
            errs.append("numerator_exceeds_denominator")
        out["basis"] = "counts"
        if errs:
            out["errors"] = errs
            return out
        out["value"] = ext_i / app_i
        return out
    rate, err = _parse_rate_value(raw)
    out["basis"] = "rate"
    if err:
        out["errors"] = [err]
        return out
    out["value"] = rate
    return out


def _normalize_slot(raw: Any) -> dict[str, Any]:
    out = _empty_norm("complete_slot_rate")
    if raw is None:
        return out
    out["present"] = True
    if isinstance(raw, Mapping):
        eligible, _ = _first_present(raw, _SLOT_ELIGIBLE_KEYS)
        complete, _ = _first_present(raw, _SLOT_COMPLETE_KEYS)
        if eligible is None and complete is None:
            rate, err = _rate_from_mapping(raw)
            if rate is not None or err:
                out["basis"] = "rate"
                out["value"] = rate
                if err:
                    out["errors"] = [err]
                return out
            out["basis"] = "invalid"
            out["errors"] = ["invalid_counts"]
            return out
        el_i = _as_int(eligible)
        co_i = _as_int(complete)
        if el_i is None or co_i is None:
            out["basis"] = "invalid"
            out["errors"] = ["invalid_counts"]
            return out
        out["numerator"] = co_i
        out["denominator"] = el_i
        out["counts"] = {"eligible_reactions": el_i, "complete_reactions": co_i}
        errs: list[str] = []
        if el_i < 0 or co_i < 0:
            errs.append("negative_counts")
        elif el_i == 0:
            errs.append("zero_denominator")
        elif co_i > el_i:
            errs.append("numerator_exceeds_denominator")
        out["basis"] = "counts"
        if errs:
            out["errors"] = errs
            return out
        out["value"] = co_i / el_i
        return out
    rate, err = _parse_rate_value(raw)
    out["basis"] = "rate"
    if err:
        out["errors"] = [err]
        return out
    out["value"] = rate
    return out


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


def _unit_label(unit: Mapping[str, Any]) -> str:
    for key in ("label", "product_label", "unit_uid"):
        value = unit.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "?"


def _unit_lookup_keys(unit: Mapping[str, Any]) -> set[str]:
    keys: set[str] = set()
    for key in ("unit_uid", "label", "product_label"):
        value = unit.get(key)
        if isinstance(value, str) and value.strip():
            keys.add(value.strip())
    for key in ("aliases", "labels"):
        values = unit.get(key)
        if isinstance(values, (list, tuple)):
            for value in values:
                if isinstance(value, str) and value.strip():
                    keys.add(value.strip())
    return keys


def _map_units_to_graphs(units: Sequence[Mapping[str, Any]],
                         graphs: Sequence[Mapping[str, Any]]) -> tuple[list[int | None], list[str]]:
    warnings: list[str] = []
    lookup: dict[str, int] = {}
    for i, unit in enumerate(units):
        for key in _unit_lookup_keys(unit):
            lookup.setdefault(key, i)
    unit_graph: list[int | None] = [None] * len(units)
    for gi, graph in enumerate(graphs):
        for ref in _graph_unit_refs(graph):
            idx = lookup.get(ref.strip())
            if idx is not None and unit_graph[idx] is None:
                unit_graph[idx] = gi
    gid_map: dict[str, int] = {}
    for gi, graph in enumerate(graphs):
        for key in _GRAPH_ID_KEYS:
            value = graph.get(key)
            if isinstance(value, str) and value.strip():
                gid_map.setdefault(value.strip(), gi)
    for i, unit in enumerate(units):
        if unit_graph[i] is not None:
            continue
        for key in ("graph_id", "scheme_id", "graph_uid"):
            value = unit.get(key)
            if isinstance(value, str) and value.strip() in gid_map:
                unit_graph[i] = gid_map[value.strip()]
                break
    if graphs and units and all(gi is None for gi in unit_graph) and len(graphs) == 1:
        unit_graph = [0] * len(units)
        warnings.append("single_graph_unit_mapping_assumed")
    return unit_graph, warnings


def _unit_topology(unit: Mapping[str, Any]) -> str:
    for key in _STATE_UNIT_TOPOLOGY_KEYS:
        value = unit.get(key)
        if value is not None and str(value).strip():
            return str(value).strip().lower()
    return ""


def _unit_is_terminal(unit: Mapping[str, Any]) -> bool:
    ps = unit.get("product_smiles")
    has_product = False
    if isinstance(ps, str):
        has_product = bool(ps.strip())
    elif isinstance(ps, (list, tuple)):
        has_product = any(isinstance(x, str) and x.strip() for x in ps)
    elif ps is not None:
        has_product = bool(ps)
    if not has_product:
        return False
    tier = unit.get("provenance_tier", unit.get("tier"))
    if tier is not None and str(tier).strip():
        return _norm_tier(tier) in TERMINAL_TIERS
    return True


def _edge_is_applicable(edge: Any) -> bool:
    if not isinstance(edge, Mapping):
        return True
    if _coerce_bool(edge.get("applicable")) is False:
        return False
    if _coerce_bool(edge.get("not_applicable")) is True:
        return False
    topology = str(edge.get("topology") or edge.get("scheme_topology") or "").strip().lower()
    return topology != "not_applicable"


def _edge_extracted(edge: Any, graph_index: int, graphs: Sequence[Mapping[str, Any]],
                    units: Sequence[Mapping[str, Any]], unit_graph: Sequence[int | None],
                    lookup: Mapping[str, int]) -> bool:
    if not isinstance(edge, Mapping):
        return False
    for key in ("extracted", "has_terminal_structure", "terminal_structure", "has_structure"):
        if key in edge:
            b = _coerce_bool(edge.get(key))
            if b is not None:
                return b
    ps = edge.get("product_smiles")
    if isinstance(ps, str) and ps.strip():
        return True
    refs: list[str] = []
    for key in ("unit_uids", "unit_uid", "unit_ids", "units"):
        value = edge.get(key)
        if isinstance(value, str):
            refs.append(value)
        elif isinstance(value, (list, tuple)):
            for item in value:
                if isinstance(item, str):
                    refs.append(item)
                elif isinstance(item, Mapping):
                    uid = item.get("unit_uid") or item.get("label")
                    if isinstance(uid, str):
                        refs.append(uid)
    candidate_indices: list[int] = []
    if refs:
        for ref in refs:
            idx = lookup.get(ref.strip())
            if idx is not None and idx not in candidate_indices:
                candidate_indices.append(idx)
    if not candidate_indices:
        candidate_indices = [i for i, gi in enumerate(unit_graph) if gi == graph_index]
        if not candidate_indices and len(graphs) == 1:
            candidate_indices = list(range(len(units)))
    if candidate_indices:
        arrow = None
        for key in ("arrow_id", "arrow", "edge_id", "id"):
            if edge.get(key) is not None:
                arrow = str(edge.get(key)).strip()
                break
        product_label = None
        for key in ("product_label", "label", "product"):
            if edge.get(key) is not None:
                product_label = str(edge.get(key)).strip()
                break
        matched: list[int] = []
        if arrow is not None:
            for i in candidate_indices:
                ua = units[i].get("arrow_id")
                if ua is not None and str(ua).strip() == arrow:
                    matched.append(i)
        if not matched and product_label is not None:
            for i in candidate_indices:
                keys = _unit_lookup_keys(units[i])
                if product_label in keys:
                    matched.append(i)
        if matched:
            return any(_unit_is_terminal(units[i]) for i in matched)
    return False


def _derive_coverage(units: Sequence[Mapping[str, Any]],
                     graphs: Sequence[Mapping[str, Any]],
                     unit_graph: Sequence[int | None],
                     applicable_flags: Sequence[bool],
                     terminal_flags: Sequence[bool],
                     warnings: list[str]) -> dict[str, Any]:
    if not graphs:
        applicable_idx = [i for i, ok in enumerate(applicable_flags) if ok]
        return {
            "applicable_reactions": len(applicable_idx),
            "extracted_reactions": sum(1 for i in applicable_idx if terminal_flags[i]),
            "not_applicable_reactions": len(units) - len(applicable_idx),
            "applicable_units": len(applicable_idx),
            "basis": "units",
            "warnings": [],
        }

    applicable_graph_indices = [gi for gi, g in enumerate(graphs) if _graph_applicable(g)]
    deduplicated_graph_indices = [gi for gi, g in enumerate(graphs) if _graph_deduplicated(g)]
    not_applicable_graph_indices = [
        gi for gi, g in enumerate(graphs)
        if not _graph_applicable(g) and not _graph_deduplicated(g)
    ]
    all_edge_counts = [_graph_edge_count(g) for g in graphs]
    all_edges = [_graph_edges(g) for g in graphs]
    if any(_graph_applicable(g) and all_edge_counts[gi] is None for gi, g in enumerate(graphs)):
        warnings.append("graph_edges_count_missing_fallback_to_units")
        applicable_idx = [i for i, ok in enumerate(applicable_flags) if ok]
        return {
            "applicable_reactions": len(applicable_idx),
            "extracted_reactions": sum(1 for i in applicable_idx if terminal_flags[i]),
            "not_applicable_reactions": len(units) - len(applicable_idx),
            "applicable_units": len(applicable_idx),
            "basis": "units_fallback",
            "warnings": ["graph_edges_count_missing_fallback_to_units"],
        }

    # Exact edge-level mapping when every applicable graph carries an edges list.
    if all(all_edges[gi] is not None for gi in applicable_graph_indices):
        lookup: dict[str, int] = {}
        for i, unit in enumerate(units):
            for key in _unit_lookup_keys(unit):
                lookup.setdefault(key, i)
        applicable_edges = 0
        extracted_edges = 0
        not_applicable_edges = 0
        deduplicated_edges = 0
        for gi in range(len(graphs)):
            edges = all_edges[gi]
            if _graph_deduplicated(graphs[gi]):
                if edges is not None:
                    deduplicated_edges += len(edges)
                continue
            if not _graph_applicable(graphs[gi]):
                if edges is not None:
                    not_applicable_edges += len(edges)
                continue
            for edge in edges or []:
                if not _edge_is_applicable(edge):
                    continue
                applicable_edges += 1
                if _edge_extracted(edge, gi, graphs, units, unit_graph, lookup):
                    extracted_edges += 1
        if extracted_edges > applicable_edges:
            warnings.append("extracted_edges_exceeds_applicable_edges")
        return {
            "applicable_reactions": applicable_edges,
            "extracted_reactions": extracted_edges,
            "not_applicable_reactions": not_applicable_edges,
            "deduplicated_reactions": deduplicated_edges,
            "applicable_units": sum(1 for ok in applicable_flags if ok),
            "basis": "graph_edges",
            "warnings": [],
        }

    # Counts-only graphs: denominator = sum(edges_count) of applicable graphs.
    applicable_edges = sum(all_edge_counts[gi] or 0 for gi in applicable_graph_indices)
    not_applicable_edges = sum(all_edge_counts[gi] or 0 for gi in not_applicable_graph_indices)
    deduplicated_edges = sum(all_edge_counts[gi] or 0 for gi in deduplicated_graph_indices)
    mapped_any = any(gi is not None for gi in unit_graph)
    if not mapped_any and units:
        warnings.append("graph_unit_mapping_missing_fallback_to_units")
        applicable_idx = [i for i, ok in enumerate(applicable_flags) if ok]
        return {
            "applicable_reactions": len(applicable_idx),
            "extracted_reactions": sum(1 for i in applicable_idx if terminal_flags[i]),
            "not_applicable_reactions": len(units) - len(applicable_idx),
            "applicable_units": len(applicable_idx),
            "basis": "units_fallback",
            "warnings": ["graph_unit_mapping_missing_fallback_to_units"],
        }
    unmapped = sum(1 for i, gi in enumerate(unit_graph) if gi is None and applicable_flags[i])
    if unmapped:
        warnings.append(f"units_without_graph_mapping:{unmapped}")
    keys: set[tuple[str, str]] = set()
    for i, unit in enumerate(units):
        if not applicable_flags[i] or not terminal_flags[i]:
            continue
        gi = unit_graph[i]
        gid = _graph_id(graphs[gi], gi) if gi is not None else "unmapped"
        arrow = unit.get("arrow_id")
        if arrow is None or not str(arrow).strip():
            arrow = unit.get("step_index")
        if arrow is None or not str(arrow).strip():
            arrow = unit.get("unit_uid") or unit.get("label") or f"unit-{i}"
        keys.add((gid, str(arrow).strip()))
    extracted_edges = len(keys)
    if extracted_edges > applicable_edges:
        warnings.append("extracted_edges_exceeds_applicable_edges")
    return {
        "applicable_reactions": applicable_edges,
        "extracted_reactions": extracted_edges,
        "not_applicable_reactions": not_applicable_edges,
        "deduplicated_reactions": deduplicated_edges,
        "applicable_units": sum(1 for ok in applicable_flags if ok),
        "basis": "graph_counts",
        "warnings": [],
    }


# ---- slot completeness helpers --------------------------------------------

_YIELD_EXPECTED_KEYS = (
    "yield_expected", "source_has_yield", "has_source_yield", "yield_required",
    "yield_in_source", "source_yield_reported", "yield_reported", "has_yield",
)
_YIELD_PLACEHOLDERS = {
    "", "-", "--", "—", "–", "n/a", "na", "n.d.", "nd", "n.r.", "nr", "none",
    "null", "unknown", "?", "not reported", "not determined", "no yield",
    "not_reported", "not_determined",
}


def _yield_placeholder(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        s = value.strip().lower()
        if s in _YIELD_PLACEHOLDERS:
            return True
        if any(token in s for token in ("not reported", "not determined", "no yield")):
            return True
    return False


def _has_usable_yield(unit: Mapping[str, Any]) -> bool:
    yp = unit.get("yield_percent")
    if yp is not None:
        f = _finite(yp)
        if f is not None and f >= 0:
            return True
    for key in ("yield_raw", "yield_value", "yield"):
        value = unit.get(key)
        if value is None:
            continue
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if math.isfinite(float(value)):
                return True
            continue
        if isinstance(value, str):
            if _yield_placeholder(value):
                continue
            if value.strip():
                return True
    return False


def _unit_yield_expectation(unit: Mapping[str, Any]) -> tuple[bool, str]:
    for key in _YIELD_EXPECTED_KEYS:
        if key in unit and unit.get(key) is not None:
            b = _coerce_bool(unit.get(key))
            if b is not None:
                return b, f"explicit:{key}"
    for container_key in ("recon", "source", "derivation", "meta"):
        container = unit.get(container_key)
        if isinstance(container, Mapping):
            for key in _YIELD_EXPECTED_KEYS:
                if key in container and container.get(key) is not None:
                    b = _coerce_bool(container.get(key))
                    if b is not None:
                        return b, f"explicit:{container_key}.{key}"
    if _yield_placeholder(unit.get("yield_raw")):
        if isinstance(unit.get("yield_raw"), str):
            return False, "inferred:yield_not_reported"
    evidence_yield = False
    for ev in unit.get("evidence") or []:
        if not isinstance(ev, Mapping):
            continue
        fp = str(ev.get("field_path") or ev.get("field") or "").lower()
        if "yield" in fp and not _yield_placeholder(ev.get("quote")):
            evidence_yield = True
            break
    if evidence_yield:
        return True, "inferred:evidence_yield"
    if _has_usable_yield(unit):
        return True, "inferred:yield_present"
    return False, "inferred:absent"


def _has_reactant(unit: Mapping[str, Any]) -> bool:
    value = unit.get("reactant_smiles")
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple)):
        return any(isinstance(v, str) and v.strip() for v in value)
    return bool(value)


def _has_product(unit: Mapping[str, Any]) -> bool:
    value = unit.get("product_smiles")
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


def _unit_missing_slots(unit: Mapping[str, Any]) -> tuple[list[str], bool, str]:
    missing: list[str] = []
    if not _has_reactant(unit):
        missing.append("reactant_smiles")
    if not _has_product(unit):
        missing.append("product_smiles")
    if not _has_conditions(unit):
        missing.append("conditions")
    yield_expected, yield_source = _unit_yield_expectation(unit)
    if yield_expected and not _has_usable_yield(unit):
        missing.append("yield")
    return missing, yield_expected, yield_source


def _derive_slots(units: Sequence[Mapping[str, Any]],
                  applicable_indices: Sequence[int],
                  terminal_flags: Sequence[bool],
                  warnings: list[str]) -> dict[str, Any]:
    eligible = len(applicable_indices)
    complete = 0
    extracted_eligible = 0
    extracted_complete = 0
    missing_slot_counts = {"reactant_smiles": 0, "product_smiles": 0, "conditions": 0, "yield": 0}
    missing_units: dict[str, list[str]] = {}
    yield_expected_units = 0
    explicit_units = 0
    inferred_units = 0
    for i in applicable_indices:
        unit = units[i]
        if terminal_flags[i]:
            extracted_eligible += 1
        missing, yexp, ysrc = _unit_missing_slots(unit)
        if yexp:
            yield_expected_units += 1
        if ysrc.startswith("explicit"):
            explicit_units += 1
        else:
            inferred_units += 1
        if missing:
            for slot in missing:
                missing_slot_counts[slot] = missing_slot_counts.get(slot, 0) + 1
            missing_units[_unit_label(unit)] = missing
        else:
            complete += 1
            if terminal_flags[i]:
                extracted_complete += 1
    if inferred_units:
        warnings.append(f"yield_expectation_inferred_for_{inferred_units}_units")
    return {
        "eligible_reactions": eligible,
        "complete_reactions": complete,
        "complete_slot_rate": (complete / eligible) if eligible > 0 else None,
        "extracted_eligible_reactions": extracted_eligible,
        "extracted_complete_reactions": extracted_complete,
        "missing_slot_counts": missing_slot_counts,
        "missing_units": missing_units,
        "yield_expected_units": yield_expected_units,
        "yield_expectation_explicit_units": explicit_units,
        "yield_expectation_inferred_units": inferred_units,
    }


def _derive_legacy(units: Sequence[Mapping[str, Any]], meta: Mapping[str, Any],
                   state: Mapping[str, Any], warnings: list[str]) -> dict[str, Any]:
    flag_units = 0
    provenance_units = 0
    legacy_units = 0
    examples: list[dict[str, Any]] = []
    for unit in units:
        fields = _unit_legacy_fields(unit)
        if not fields:
            continue
        legacy_units += 1
        if any(f in _LEGACY_BOOL_KEYS for f in fields):
            flag_units += 1
        if any(f not in _LEGACY_BOOL_KEYS for f in fields):
            provenance_units += 1
        if len(examples) < 20:
            examples.append({
                "label": _unit_label(unit),
                "unit_uid": unit.get("unit_uid"),
                "fields": fields,
            })
    seed = meta.get("seed") if isinstance(meta.get("seed"), Mapping) else {}
    seed_legacy_present = None
    if "legacy_structure_cache_present" in seed:
        seed_legacy_present = bool(seed.get("legacy_structure_cache_present"))
    no_legacy = None
    for container in (state, meta):
        if isinstance(container, Mapping) and "no_legacy_structure_cache" in container:
            b = _coerce_bool(container.get("no_legacy_structure_cache"))
            if b is not None:
                no_legacy = b
                break
    if seed_legacy_present:
        warnings.append("seed_legacy_structure_cache_present")
    if no_legacy is False:
        warnings.append("state_no_legacy_structure_cache_false")
    return {
        "legacy_cache_used": legacy_units,
        "units_with_legacy_cache_flag": flag_units,
        "units_with_legacy_provenance": provenance_units,
        "no_legacy_structure_cache": no_legacy,
        "seed_legacy_structure_cache_present": seed_legacy_present,
        "examples": examples,
    }


def _analyze_paper(paper_id: str, units: list[dict[str, Any]], meta: Mapping[str, Any],
                   state: Mapping[str, Any], state_dir: Path, state_source: str) -> dict[str, Any]:
    warnings: list[str] = []
    graphs = _extract_graphs(meta, state)
    unit_graph, map_warnings = _map_units_to_graphs(units, graphs)
    warnings.extend(map_warnings)
    applicable_flags: list[bool] = []
    for i, unit in enumerate(units):
        topology = _unit_topology(unit)
        if topology == "not_applicable":
            applicable_flags.append(False)
            continue
        gi = unit_graph[i]
        if gi is not None:
            applicable_flags.append(_graph_applicable(graphs[gi]))
        else:
            applicable_flags.append(True)
    terminal_flags = [_unit_is_terminal(u) for u in units]

    tiers = {t: 0 for t in PROVENANCE_TIERS}
    topology_counts = {t: 0 for t in SCHEME_TOPOLOGIES}
    for unit in units:
        tier = _norm_tier(unit.get("provenance_tier", unit.get("tier")))
        if tier:
            tiers[tier] = tiers.get(tier, 0) + 1
        else:
            tiers["UNSET"] = tiers.get("UNSET", 0) + 1
        topo = _unit_topology(unit) or "unset"
        topology_counts[topo] = topology_counts.get(topo, 0) + 1

    coverage = _derive_coverage(units, graphs, unit_graph, applicable_flags, terminal_flags, warnings)
    applicable_indices = [i for i, ok in enumerate(applicable_flags) if ok]
    slots = _derive_slots(units, applicable_indices, terminal_flags, warnings)
    legacy = _derive_legacy(units, meta, state, warnings)

    graph_topology: Counter[str] = Counter()
    graph_details: list[dict[str, Any]] = []
    applicable_graphs = 0
    not_applicable_graphs = 0
    deduplicated_graphs = 0
    applicable_edges_sum = 0
    not_applicable_edges_sum = 0
    deduplicated_edges_sum = 0
    extracted_edges_sum = 0
    graph_edges_known = True
    for gi, graph in enumerate(graphs):
        topo = _graph_topology(graph)
        graph_topology[topo] += 1
        app = _graph_applicable(graph)
        dedup = _graph_deduplicated(graph)
        if dedup:
            deduplicated_graphs += 1
        elif app:
            applicable_graphs += 1
        else:
            not_applicable_graphs += 1
        ecount = _graph_edge_count(graph)
        if ecount is None:
            graph_edges_known = False
        if dedup:
            deduplicated_edges_sum += ecount or 0
        elif app:
            applicable_edges_sum += ecount or 0
        else:
            not_applicable_edges_sum += ecount or 0
        detail = {
            "graph_id": _graph_id(graph, gi),
            "topology": topo,
            "applicable": app,
            "deduplicated": dedup,
            "raw_applicable": _coerce_bool(graph.get("applicable")),
            "nodes_count": _as_int(graph.get("nodes_count", graph.get("node_count"))),
            "edges_count": ecount,
            "unit_uids": _graph_unit_refs(graph),
            "reason": graph.get("reason"),
        }
        graph_details.append(detail)
    if coverage.get("basis") in {"graph_edges", "graph_counts"}:
        extracted_edges_sum = int(coverage.get("extracted_reactions") or 0)
    else:
        extracted_edges_sum = None  # type: ignore[assignment]

    engine_version = None
    for container in (meta, state):
        if isinstance(container, Mapping) and container.get("engine_version") is not None:
            engine_version = str(container.get("engine_version"))
            break
    if engine_version != "p6":
        warnings.append(f"engine_version_not_p6:{engine_version!r}")

    state_counts = state.get("counts") if isinstance(state.get("counts"), Mapping) else {}
    reported_counts = {
        key: state_counts.get(key) for key in (
            "units_total", "applicable_reaction_edges", "reaction_graphs_total",
            "not_applicable_graphs", "deduplicated_graphs", "legacy_cache_units",
            "provenance_tiers", "scheme_topologies", "m4_frozen",
            "manual_review_unlocked",
        ) if key in state_counts
    }
    reported_app_edges = reported_counts.get("applicable_reaction_edges")
    if isinstance(reported_app_edges, int) and reported_app_edges != coverage.get("applicable_reactions"):
        warnings.append(
            f"reported_applicable_edges_mismatch:{reported_app_edges}!={coverage.get('applicable_reactions')}"
        )
    reported_legacy = reported_counts.get("legacy_cache_units")
    if isinstance(reported_legacy, int) and reported_legacy != legacy.get("legacy_cache_used"):
        warnings.append(
            f"reported_legacy_cache_units_mismatch:{reported_legacy}!={legacy.get('legacy_cache_used')}"
        )

    summary = {
        "paper_id": paper_id,
        "state_dir": str(state_dir),
        "state_source": state_source,
        "engine_version": engine_version,
        "phase": state.get("phase", meta.get("phase")),
        "units_total": len(units),
        "tiers": tiers,
        "topology": topology_counts,
        "graphs": {
            "total": len(graphs),
            "applicable": applicable_graphs,
            "not_applicable": not_applicable_graphs,
            "deduplicated": deduplicated_graphs,
            "topology": dict(graph_topology),
            "applicable_edges": applicable_edges_sum if graph_edges_known or graphs else None,
            "not_applicable_edges": not_applicable_edges_sum if graph_edges_known or graphs else None,
            "deduplicated_edges": deduplicated_edges_sum if graph_edges_known or graphs else None,
            "extracted_edges": extracted_edges_sum,
            "basis": coverage.get("basis"),
            "details": graph_details,
        },
        "coverage": coverage,
        "slots": slots,
        "legacy": legacy,
        "reported_counts": reported_counts,
        "warnings": _dedupe(warnings),
    }
    return summary


def _read_state_sqlite(db_path: Path) -> list[dict[str, Any]]:
    con = sqlite3.connect("file:" + str(db_path) + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA query_only=ON")
        tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "units" not in tables:
            return []
        metas: dict[str, dict[str, Any]] = {}
        if "papers" in tables:
            cols = {row[1] for row in con.execute("PRAGMA table_info(papers)")}
            for row in con.execute("SELECT * FROM papers"):
                paper_id = str(row["paper_id"]) if "paper_id" in cols else None
                if not paper_id:
                    continue
                meta: dict[str, Any] = {}
                if "meta_json" in cols and row["meta_json"]:
                    try:
                        parsed = json.loads(row["meta_json"])
                        if isinstance(parsed, Mapping):
                            meta = dict(parsed)
                    except Exception:
                        meta = {}
                metas[paper_id] = meta
        unit_cols = {row[1] for row in con.execute("PRAGMA table_info(units)")}
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in con.execute("SELECT * FROM units"):
            data: dict[str, Any] = {}
            if "data_json" in unit_cols and row["data_json"]:
                try:
                    parsed = json.loads(row["data_json"])
                    if isinstance(parsed, Mapping):
                        data = dict(parsed)
                except Exception:
                    data = {}
            for key in ("unit_uid", "paper_id", "label", "status", "page", "updated_at"):
                if key in unit_cols and row[key] is not None and not data.get(key):
                    data[key] = row[key]
            paper_id = str(row["paper_id"]) if "paper_id" in unit_cols and row["paper_id"] is not None else "unknown"
            grouped[paper_id].append(data)
        paper_ids = sorted(set(grouped) | set(metas))
        out: list[dict[str, Any]] = []
        for paper_id in paper_ids:
            meta = metas.get(paper_id, {})
            out.append({
                "paper_id": paper_id,
                "units": grouped.get(paper_id, []),
                "meta": meta,
                "phase": meta.get("phase"),
            })
        return out
    finally:
        con.close()


def _load_state_dir(state_dir: Path) -> tuple[list[dict[str, Any]], str, list[str]]:
    warnings: list[str] = []
    state_json = state_dir / "state.json"
    sqlite_path = state_dir / "state.sqlite3"
    if state_json.is_file():
        try:
            state = json.loads(state_json.read_text(encoding="utf-8-sig"))
            if isinstance(state, Mapping):
                units = state.get("units")
                units = list(units) if isinstance(units, list) else []
                meta = state.get("meta") if isinstance(state.get("meta"), Mapping) else {}
                state_copy = dict(state)
                state_copy["units"] = units
                state_copy["meta"] = meta
                return [state_copy], "state.json", warnings
            warnings.append(f"state_json_not_mapping:{state_dir}")
        except Exception as exc:  # pragma: no cover - defensive
            warnings.append(f"state_json_unreadable:{state_dir}:{type(exc).__name__}")
            if not sqlite_path.is_file():
                return [], "state.json", warnings
    if sqlite_path.is_file():
        try:
            papers = _read_state_sqlite(sqlite_path)
            return papers, "state.sqlite3", warnings
        except Exception as exc:  # pragma: no cover - defensive
            warnings.append(f"state_sqlite_unreadable:{state_dir}:{type(exc).__name__}")
            return [], "state.sqlite3", warnings
    warnings.append(f"state_files_missing:{state_dir}")
    return [], "missing", warnings


def discover_state_dirs(state_dirs: Any) -> tuple[list[Path], list[str], list[str]]:
    """Resolve one or more state roots / state dirs / state files to paper state dirs."""
    if state_dirs is None:
        raw_paths: list[Any] = []
    elif isinstance(state_dirs, (str, Path)):
        raw_paths = [state_dirs]
    else:
        raw_paths = list(state_dirs)
    dirs: list[Path] = []
    missing_roots: list[str] = []
    warnings: list[str] = []
    seen: set[str] = set()

    def add(path: Path) -> None:
        key = str(path.resolve()).lower()
        if key not in seen:
            seen.add(key)
            dirs.append(path.resolve())

    for raw in raw_paths:
        path = Path(raw).expanduser()
        try:
            path = path.resolve()
        except Exception:
            pass
        if not path.exists():
            missing_roots.append(str(path))
            warnings.append(f"state_root_missing:{path}")
            continue
        if path.is_file():
            if path.name in {"state.json", "state.sqlite3"}:
                add(path.parent)
            else:
                warnings.append(f"not_a_state_file:{path}")
            continue
        if path.is_dir():
            has_state = (path / "state.json").is_file() or (path / "state.sqlite3").is_file()
            if has_state:
                add(path)
                continue
            children = sorted([p for p in path.iterdir() if p.is_dir()], key=lambda p: p.name.lower())
            found = False
            for child in children:
                if (child / "state.json").is_file() or (child / "state.sqlite3").is_file():
                    add(child)
                    found = True
            if not found:
                warnings.append(f"state_dir_empty:{path}")
            continue
        warnings.append(f"state_path_unusable:{path}")
    return dirs, missing_roots, warnings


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
        return [str(state_dirs)]


def gate_from_state_dirs(state_dirs: Any) -> dict[str, Any]:
    """Read P6 state.json / state.sqlite3 read-only and summarise gate inputs.

    The summary includes units_total, tiers, topology, graphs, coverage, slots
    and legacy counts.  It never writes state, never computes a gold structure
    accuracy, and never reads the production database.  A state.sqlite3 is
    opened with SQLite mode=ro + PRAGMA query_only.
    """
    dirs, missing_roots, discovery_warnings = discover_state_dirs(state_dirs)
    papers: list[dict[str, Any]] = []
    warnings: list[str] = list(discovery_warnings)
    for state_dir in dirs:
        loaded, source, load_warnings = _load_state_dir(state_dir)
        warnings.extend(load_warnings)
        for state in loaded:
            units = state.get("units") if isinstance(state.get("units"), list) else []
            meta = state.get("meta") if isinstance(state.get("meta"), Mapping) else {}
            paper_id = state.get("paper_id") or meta.get("paper_id") or state_dir.name
            papers.append(_analyze_paper(str(paper_id), list(units), dict(meta), state,
                                         state_dir, source))

    tiers: Counter[str] = Counter({t: 0 for t in PROVENANCE_TIERS})
    topology: Counter[str] = Counter({t: 0 for t in SCHEME_TOPOLOGIES})
    graph_topology: Counter[str] = Counter()
    missing_slot_counts = {"reactant_smiles": 0, "product_smiles": 0, "conditions": 0, "yield": 0}
    legacy_examples: list[dict[str, Any]] = []
    legacy_total = 0
    flag_total = 0
    provenance_total = 0
    units_total = 0
    eligible_total = 0
    complete_total = 0
    extracted_eligible_total = 0
    extracted_complete_total = 0
    yield_expected_total = 0
    explicit_total = 0
    inferred_total = 0
    cov_app_total = 0
    cov_ext_total = 0
    cov_notapp_total = 0
    cov_app_known = True
    cov_ext_known = True
    cov_notapp_known = True
    applicable_units_total = 0
    graph_totals = {
        "total": 0, "applicable": 0, "not_applicable": 0,
        "applicable_edges": 0, "not_applicable_edges": 0, "extracted_edges": 0,
        "deduplicated": 0, "deduplicated_edges": 0,
    }
    graph_edges_known = True
    no_legacy_flags: list[bool | None] = []
    cov_dedup_total = 0
    cov_dedup_known = True
    reported_totals: Counter[str] = Counter()
    for paper in papers:
        units_total += int(paper.get("units_total") or 0)
        for key, value in (paper.get("tiers") or {}).items():
            tiers[key] += int(value or 0)
        for key, value in (paper.get("topology") or {}).items():
            topology[key] += int(value or 0)
        graphs = paper.get("graphs") or {}
        for key, value in (graphs.get("topology") or {}).items():
            graph_topology[key] += int(value or 0)
        for key in ("total", "applicable", "not_applicable", "deduplicated"):
            graph_totals[key] += int(graphs.get(key) or 0)
        for key in ("applicable_edges", "not_applicable_edges", "extracted_edges", "deduplicated_edges"):
            value = graphs.get(key)
            if value is None:
                graph_edges_known = False
            else:
                graph_totals[key] += int(value)
        cov = paper.get("coverage") or {}
        app = cov.get("applicable_reactions")
        ext = cov.get("extracted_reactions")
        notapp = cov.get("not_applicable_reactions")
        dedup = cov.get("deduplicated_reactions")
        if app is None:
            cov_app_known = False
        else:
            cov_app_total += int(app)
        if ext is None:
            cov_ext_known = False
        else:
            cov_ext_total += int(ext)
        if notapp is None:
            cov_notapp_known = False
        else:
            cov_notapp_total += int(notapp)
        if dedup is None:
            cov_dedup_known = False
        else:
            cov_dedup_total += int(dedup)
        applicable_units_total += int(cov.get("applicable_units") or 0)
        slots = paper.get("slots") or {}
        eligible_total += int(slots.get("eligible_reactions") or 0)
        complete_total += int(slots.get("complete_reactions") or 0)
        extracted_eligible_total += int(slots.get("extracted_eligible_reactions") or 0)
        extracted_complete_total += int(slots.get("extracted_complete_reactions") or 0)
        yield_expected_total += int(slots.get("yield_expected_units") or 0)
        explicit_total += int(slots.get("yield_expectation_explicit_units") or 0)
        inferred_total += int(slots.get("yield_expectation_inferred_units") or 0)
        for key, value in (slots.get("missing_slot_counts") or {}).items():
            missing_slot_counts[key] = missing_slot_counts.get(key, 0) + int(value or 0)
        legacy = paper.get("legacy") or {}
        legacy_total += int(legacy.get("legacy_cache_used") or 0)
        flag_total += int(legacy.get("units_with_legacy_cache_flag") or 0)
        provenance_total += int(legacy.get("units_with_legacy_provenance") or 0)
        legacy_examples.extend(list(legacy.get("examples") or []))
        no_legacy_flags.append(legacy.get("no_legacy_structure_cache"))
        warnings.extend(paper.get("warnings") or [])
        for key in ("applicable_reaction_edges", "legacy_cache_units", "reaction_graphs_total",
                    "not_applicable_graphs", "deduplicated_graphs"):
            value = (paper.get("reported_counts") or {}).get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                reported_totals[key] += value

    state_available = bool(papers)
    if state_available:
        coverage = {
            "applicable_reactions": cov_app_total if cov_app_known else None,
            "extracted_reactions": cov_ext_total if cov_ext_known else None,
            "not_applicable_reactions": cov_notapp_total if cov_notapp_known else None,
            "deduplicated_reactions": cov_dedup_total if cov_dedup_known else None,
            "applicable_units": applicable_units_total,
            "basis": "state_summary" if len(papers) > 1 else (papers[0].get("coverage") or {}).get("basis"),
            "rate": (cov_ext_total / cov_app_total) if (cov_app_known and cov_ext_known and cov_app_total > 0) else None,
        }
        slots_summary = {
            "eligible_reactions": eligible_total,
            "complete_reactions": complete_total,
            "complete_slot_rate": (complete_total / eligible_total) if eligible_total > 0 else None,
            "extracted_eligible_reactions": extracted_eligible_total,
            "extracted_complete_reactions": extracted_complete_total,
            "missing_slot_counts": missing_slot_counts,
            "yield_expected_units": yield_expected_total,
            "yield_expectation_explicit_units": explicit_total,
            "yield_expectation_inferred_units": inferred_total,
        }
    else:
        coverage = {
            "applicable_reactions": None,
            "extracted_reactions": None,
            "not_applicable_reactions": None,
            "deduplicated_reactions": None,
            "applicable_units": 0,
            "basis": "unavailable",
            "rate": None,
        }
        slots_summary = {
            "eligible_reactions": None,
            "complete_reactions": None,
            "complete_slot_rate": None,
            "extracted_eligible_reactions": None,
            "extracted_complete_reactions": None,
            "missing_slot_counts": missing_slot_counts,
            "yield_expected_units": 0,
            "yield_expectation_explicit_units": 0,
            "yield_expectation_inferred_units": 0,
        }

    no_legacy_agg: bool | None
    known_flags = [f for f in no_legacy_flags if f is not None]
    if not known_flags:
        no_legacy_agg = None
    else:
        no_legacy_agg = all(known_flags)

    summary = {
        "schema": STATE_SUMMARY_SCHEMA,
        "generated_at": _utc_now(),
        "state_roots": _state_root_strings(state_dirs),
        "state_dirs": [str(d) for d in dirs],
        "missing_state_roots": missing_roots,
        "state_available": state_available,
        "papers_total": len(papers),
        "units_total": units_total,
        "tiers": dict(tiers),
        "topology": dict(topology),
        "graph_topology": dict(graph_topology),
        "graphs": {
            "total": graph_totals["total"],
            "applicable": graph_totals["applicable"],
            "not_applicable": graph_totals["not_applicable"],
            "deduplicated": graph_totals["deduplicated"],
            "applicable_edges": graph_totals["applicable_edges"] if (state_available and graph_edges_known) else (0 if state_available else None),
            "not_applicable_edges": graph_totals["not_applicable_edges"] if (state_available and graph_edges_known) else (0 if state_available else None),
            "extracted_edges": graph_totals["extracted_edges"] if (state_available and graph_edges_known) else (0 if state_available else None),
            "deduplicated_edges": graph_totals["deduplicated_edges"] if (state_available and graph_edges_known) else (0 if state_available else None),
            "topology": dict(graph_topology),
        },
        "coverage": coverage,
        "slots": slots_summary,
        "legacy": {
            "legacy_cache_used": legacy_total,
            "units_with_legacy_cache_flag": flag_total,
            "units_with_legacy_provenance": provenance_total,
            "no_legacy_structure_cache": no_legacy_agg,
            "examples": legacy_examples[:40],
        },
        "papers": papers,
        "reported_counts": dict(reported_totals) if state_available else {},
        "warnings": _dedupe(warnings),
    }
    return summary


def metrics_from_state_summary(summary: Any) -> dict[str, Any]:
    """Build explicit coverage/slot counts from a state summary (never gold)."""
    if not isinstance(summary, Mapping):
        return {}
    metrics: dict[str, Any] = {}
    cov = summary.get("coverage") if isinstance(summary.get("coverage"), Mapping) else {}
    app = cov.get("applicable_reactions")
    ext = cov.get("extracted_reactions")
    if app is not None and ext is not None:
        item: dict[str, Any] = {
            "applicable_reactions": app,
            "extracted_reactions": ext,
        }
        if cov.get("not_applicable_reactions") is not None:
            item["not_applicable_reactions"] = cov["not_applicable_reactions"]
        metrics["extractable_reaction_coverage"] = item
    slots = summary.get("slots") if isinstance(summary.get("slots"), Mapping) else {}
    eligible = slots.get("eligible_reactions")
    complete = slots.get("complete_reactions")
    if eligible is not None and complete is not None:
        metrics["complete_slot_rate"] = {
            "eligible_reactions": eligible,
            "complete_reactions": complete,
        }
    return metrics


def evaluate_state_dirs(state_dirs: Any, metrics: Any = None, sample: Any = None, *,
                        gold: Any = None, evaluated_at: str | None = None) -> dict[str, Any]:
    """Convenience helper: state summary + explicit metrics/gold/sample -> gate result.

    Explicit metrics override state-derived coverage/slot counts.  The state
    legacy count is always cross-checked into the structure gate.
    """
    summary = gate_from_state_dirs(state_dirs)
    merged = metrics_from_state_summary(summary)
    if isinstance(metrics, Mapping):
        if gold is None:
            for key in ("gold", "structure_gold", "gold_structures"):
                if key in metrics and metrics[key] is not None:
                    gold = metrics[key]
                    break
        if sample is None:
            for key in ("sample", "false_pass_sample", "samples", "false_pass_samples"):
                if key in metrics and metrics[key] is not None:
                    sample = metrics[key]
                    break
        merged.update(extract_metrics_payload(metrics))
    elif metrics is not None:
        merged = metrics  # let evaluate_gates flag invalid_metrics
    result = evaluate_gates(
        merged, sample=sample, gold=gold,
        state_legacy_cache_used=(summary.get("legacy") or {}).get("legacy_cache_used"),
        evaluated_at=evaluated_at,
    )
    result["state_summary"] = summary
    return result


# Friendly aliases for integration callers.
summarize_state_dirs = gate_from_state_dirs
load_state_summary = gate_from_state_dirs

__all__ = [
    "SCHEMA",
    "STATE_SUMMARY_SCHEMA",
    "THRESHOLDS",
    "GATE_KEYS",
    "PROVENANCE_TIERS",
    "TERMINAL_TIERS",
    "ACCURACY_TIERS",
    "CRITERIA",
    "NOTES",
    "normalize_metrics",
    "normalize_sample",
    "compute_structure_accuracy_from_gold",
    "evaluate_gates",
    "is_legacy_provenance",
    "extract_metrics_payload",
    "gate_from_state_dirs",
    "summarize_state_dirs",
    "load_state_summary",
    "metrics_from_state_summary",
    "evaluate_state_dirs",
    "load_json_file",
]
