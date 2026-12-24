from __future__ import annotations
import json
import math
import re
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
