"""Field-level scorers: conditions, yields, failed-reaction recall and evidence coverage.

Definitions (also in docs/BENCHMARK.md):

* **Condition Accuracy** — over gold experiments, the fraction of the three required key fields
  (temperature, time, solvent) that the prediction gets right.  Qualifier-aware: ``<10`` != ``10``,
  ``0-25`` (range) != a point value, ``reflux`` (raw only) != an invented number.  Units are compared
  after canonicalisation (30 min == 0.5 h), unknown units fail closed.  Concentration is reported as
  an extra field, not part of the headline number.
* **Yield Accuracy** — value **and** operator exactness against candidate gold, one-to-one over the
  gold yield observations (multi-product entries keep every product row).
* **Qualifier Preserved Rate** — of all gold yield observations, the fraction for which the prediction
  reports the same ``(operator, scope)`` at all, regardless of the number.  This isolates qualifier
  loss (``<10%`` -> ``10%``, ``54% (2 steps)`` -> ``54%``) from numeric error.
* **Failed / Excluded Reaction Recall** — of gold experiments classified failed/excluded (no numeric
  yield: ``n.r.``, ``n.d.``, missing cell, rejected), the fraction the prediction also reports as
  failed/excluded.  Reporting a made-up number for a failed reaction counts as a miss and is logged.
* **Evidence Accuracy** — of the key fields the prediction reports, the fraction whose owning
  experiment/outcome evidence ref resolves to an anchor (page, or a SEED_ROW_ANCHOR locator:
  sourcePath/sheet/row/entry/cell).

Nothing here ever reads gold values into a prediction; every function is pure.
"""

from __future__ import annotations

from ..adapters.reviewpackage_to_gold import CONDITION_FIELDS, KEY_FIELDS

UNIT_BASE = {
    "temperature": {"°c": ("°C", 1.0), "c": ("°C", 1.0), "degc": ("°C", 1.0), "℃": ("°C", 1.0)},
    "time": {
        "h": ("min", 60.0), "hr": ("min", 60.0), "hrs": ("min", 60.0), "hour": ("min", 60.0),
        "hours": ("min", 60.0), "min": ("min", 1.0), "mins": ("min", 1.0), "minute": ("min", 1.0),
        "minutes": ("min", 1.0), "s": ("min", 1 / 60.0), "sec": ("min", 1 / 60.0),
        "d": ("min", 1440.0), "day": ("min", 1440.0), "days": ("min", 1440.0),
    },
    "concentration": {
        "mol/l": ("mol/L", 1.0), "m": ("mol/L", 1.0), "mm": ("mol/L", 1e-3), "µm": ("mol/L", 1e-6),
        "um": ("mol/L", 1e-6), "nm": ("mol/L", 1e-9),
    },
    "percent": {"%": ("%", 1.0), "percent": ("%", 1.0), "pct": ("%", 1.0)},
}

TOL = 1e-6


def _raw_equivalent(left, right) -> bool:
    """Whitespace/case-normalised raw-text equality, used only for unreported numeric values.

    V0.1.2 defect: a gold temperature of ``{"raw": "RT", "operator": "~", "value": null}`` was
    unmatchable by *any* prediction, because the equality check demanded a numeric value once the
    operators agreed. A prediction that honestly reports ``raw="RT", operator="~", value=null`` was
    scored as ``value missing``. Comparing the raw text in exactly that both-values-absent case
    restores the intended semantic without inventing a number.
    """
    def norm(value) -> str:
        return " ".join(str(value or "").split()).casefold()

    left_text, right_text = norm(left), norm(right)
    return bool(left_text) and left_text == right_text



def _op(measure: dict) -> str:
    operator = measure.get("operator")
    if operator:
        return operator
    return "=" if measure.get("value") is not None else "not_reported"


def _unit(measure: dict, field: str) -> tuple[str, float] | None:
    unit = measure.get("unit")
    if unit is None:
        return None
    key = str(unit).strip().casefold()
    family = UNIT_BASE.get(field, {})
    if key in family:
        return family[key]
    return (str(unit).strip(), 1.0)


def _num(value) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def measure_equal(gold: dict | None, pred: dict | None, field: str = "") -> tuple[bool, str]:
    """Qualifier-aware equality of two measures; returns (equal, reason)."""
    if gold is None and pred is None:
        return True, "both_absent"
    if gold is None or pred is None:
        return False, "missing_prediction" if gold is not None else "spurious_value"
    g_op, p_op = _op(gold), _op(pred)
    if g_op != p_op:
        return False, f"operator {p_op!r} != gold {g_op!r}"
    if g_op == "not_reported":
        return True, "both not_reported"
    if g_op == "range":
        g_range, p_range = gold.get("range") or {}, pred.get("range") or {}
        if not g_range or not p_range:
            return (gold.get("raw") == pred.get("raw")), "range_unparsed"
        for bound in ("min", "max"):
            if _num(g_range.get(bound)) is None or _num(p_range.get(bound)) is None:
                return False, f"range {bound} missing"
            if abs(float(g_range[bound]) - float(p_range[bound])) > TOL:
                return False, f"range {bound} differs"
        return True, "range equal"
    g_val, p_val = _num(gold.get("value")), _num(pred.get("value"))
    if g_val is None and p_val is None and g_op in ("~", "="):
        if _raw_equivalent(gold.get("raw"), pred.get("raw")):
            return True, "equal (raw only, no numeric value on either side)"
        return False, f"raw {pred.get('raw')!r} != gold {gold.get('raw')!r} (no numeric value)"
    if g_val is None or p_val is None:
        return False, "value missing"
    g_unit, p_unit = _unit(gold, field), _unit(pred, field)
    if (g_unit is None) != (p_unit is None):
        return False, "unit presence differs"
    if g_unit is not None:
        if g_unit[0] != p_unit[0]:
            return False, f"unit {p_unit[0]!r} != gold {g_unit[0]!r}"
        g_base = g_val * g_unit[1]
        p_base = p_val * p_unit[1]
        if abs(g_base - p_base) > max(TOL, abs(g_base) * 1e-9):
            return False, f"value {p_val} {p_unit[0]} != gold {g_val} {g_unit[0]}"
    elif abs(g_val - p_val) > max(TOL, abs(g_val) * 1e-9):
        return False, "value differs"
    return True, "equal"


def _norm_solvent(name: str) -> str:
    text = " ".join(str(name).split()).casefold()
    for dash in ("−", "–", "—"):
        text = text.replace(dash, "-")
    return text


def solvent_equal(gold_names: list[str], pred_names: list[str]) -> tuple[bool, str]:
    gold_set = sorted(_norm_solvent(n) for n in gold_names or [])
    pred_set = sorted(_norm_solvent(n) for n in pred_names or [])
    if not gold_set and not pred_set:
        return True, "both_absent"
    if not gold_set or not pred_set:
        return False, "missing_prediction" if gold_set else "spurious_value"
    if gold_set == pred_set:
        return True, "equal"
    return False, f"{pred_set} != gold {gold_set}"


def condition_equal(field: str, gold: dict, pred: dict) -> tuple[bool, str]:
    if field == "solvent":
        return solvent_equal(gold.get("solvent") or [], pred.get("solvent") or [])
    return measure_equal(gold.get(field), pred.get(field), field)


def _scope(y: dict) -> str:
    """Scope identity for the qualifier-preserved rate.

    An unstated scope is treated as ``single_step`` (the paper's table is a one-step screen); only an
    explicitly stated ``sequence`` / ``global`` scope is a distinguishing qualifier.  Without this rule
    ``scope: null`` versus ``scope: "not_reported"`` would count as a qualifier loss, which it is not.
    """
    scope = y.get("scope")
    if scope in ("sequence", "global"):
        return scope
    return "single_step"


def _yield_xor(gold_y: dict) -> tuple:
    """(operator, scope) — the qualifier identity used by the qualifier-preserved rate."""
    return (_op(gold_y), _scope(gold_y))


def _yield_key(y: dict) -> tuple:
    return (_op(y), _num(y.get("value")))


def yield_matches(gold_y: dict, pred_y: dict) -> tuple[bool, str]:
    ok, reason = measure_equal(gold_y, pred_y, "percent")
    if not ok:
        return ok, reason
    return True, "equal"


def _one_to_one_counts(gold_yields: list[dict], pred_yields: list[dict]) -> tuple[int, list[dict]]:
    matched_pred: set[int] = set()
    matched = 0
    failures = []
    for gold_y in gold_yields:
        hit = None
        for idx, pred_y in enumerate(pred_yields):
            if idx in matched_pred:
                continue
            ok, _reason = yield_matches(gold_y, pred_y)
            if ok:
                hit = idx
                break
        if hit is None:
            failures.append({"gold": gold_y})
        else:
            matched_pred.add(hit)
            matched += 1
    return matched, failures


def score_records(pred_records: list[dict], gold_records: list[dict]) -> dict:
    pred_by_key = {r["key"]: r for r in pred_records}
    gold_by_key = {r["key"]: r for r in gold_records}
    keys = sorted(gold_by_key)

    field_counts = {field: {"matched": 0, "total": 0, "failures": []} for field in CONDITION_FIELDS}
    concentration = {"matched": 0, "total": 0}
    yield_total = yield_matched = 0
    yield_failures = []
    qualifier_total = qualifier_matched = 0
    qualifier_failures = []
    failed_total = failed_matched = 0
    fabricated = []
    evidence_reported = evidence_anchored = 0
    evidence_per_field = {field: {"anchored": 0, "reported": 0} for field in KEY_FIELDS}
    missing_predictions = []
    per_record = []

    for key in keys:
        gold = gold_by_key[key]
        pred = pred_by_key.get(key)
        if pred is None:
            missing_predictions.append(key)
            pred = {"conditions": {}, "yields": [], "evidence": {}}
        row = {"key": key, "fields": {}, "yield": None, "qualifier": None, "failed": None}
        for field in CONDITION_FIELDS:
            gold_present = gold["conditions"].get(field) not in (None, [], "")
            if not gold_present:
                continue
            field_counts[field]["total"] += 1
            ok, reason = condition_equal(field, gold["conditions"], pred.get("conditions") or {})
            if ok:
                field_counts[field]["matched"] += 1
            else:
                field_counts[field]["failures"].append({"key": key, "reason": reason})
            row["fields"][field] = ok
        gold_conc = gold["conditions"].get("concentration")
        if gold_conc:
            concentration["total"] += 1
            ok, _ = measure_equal(gold_conc, (pred.get("conditions") or {}).get("concentration"), "concentration")
            concentration["matched"] += int(ok)

        prior_matched, prior_failures = _one_to_one_counts(gold["yields"], pred.get("yields") or [])
        yield_total += len(gold["yields"])
        yield_matched += prior_matched
        for failure in prior_failures:
            yield_failures.append({"key": key, "goldRaw": failure["gold"].get("raw"), "predYields": [y.get("raw") for y in pred.get("yields") or []]})
        row["yield"] = (prior_matched == len(gold["yields"])) if gold["yields"] else None

        for gold_y in gold["yields"]:
            qualifier_total += 1
            identity = _yield_xor(gold_y)
            if any(_yield_xor(p) == identity for p in pred.get("yields") or []):
                qualifier_matched += 1
            else:
                qualifier_failures.append(
                    {"key": key, "goldRaw": gold_y.get("raw"), "goldOperator": identity[0],
                     "predYields": [y.get("raw") for y in pred.get("yields") or []]}
                )

        if gold.get("failedOrExcluded"):
            failed_total += 1
            if pred.get("failedOrExcluded"):
                failed_matched += 1
            else:
                fabricated.append({"key": key, "goldRaw": [y.get("raw") for y in gold["yields"]],
                                   "predYields": [y.get("raw") for y in pred.get("yields") or []]})
            row["failed"] = bool(pred.get("failedOrExcluded"))

        # Evidence accuracy on the prediction side: reported key fields that carry an anchor.
        cond_ev = ((pred.get("evidence") or {}).get("conditionEvidence") or {}).get("anchoredFields") or {}
        yield_ev = ((pred.get("evidence") or {}).get("yieldEvidence") or {}).get("anchoredFields") or {}
        reported_fields = []
        conditions_pred = pred.get("conditions") or {}
        for field in ("temperature", "time", "solvent", "concentration"):
            if conditions_pred.get(field) not in (None, [], ""):
                reported_fields.append((field, bool(cond_ev.get(field))))
        if pred.get("yields"):
            reported_fields.append(("yield", bool(yield_ev.get("yield"))))
        for field, anchored in reported_fields:
            evidence_reported += 1
            evidence_per_field[field]["reported"] += 1
            if anchored:
                evidence_anchored += 1
                evidence_per_field[field]["anchored"] += 1
        per_record.append(row)

    condition_total = sum(c["total"] for c in field_counts.values())
    condition_matched = sum(c["matched"] for c in field_counts.values())
    spurious = sorted(set(pred_by_key) - set(gold_by_key))

    def ratio(num: int, den: int) -> float | None:
        return (num / den) if den else None

    return {
        "conditionAccuracy": {
            "value": ratio(condition_matched, condition_total),
            "matched": condition_matched,
            "total": condition_total,
            "perField": {
                field: {
                    "value": ratio(counts["matched"], counts["total"]),
                    "matched": counts["matched"],
                    "total": counts["total"],
                    "failures": counts["failures"][:20],
                }
                for field, counts in field_counts.items()
            },
            "concentration": {"value": ratio(concentration["matched"], concentration["total"]), **concentration},
        },
        "yieldAccuracy": {
            "value": ratio(yield_matched, yield_total),
            "matched": yield_matched,
            "total": yield_total,
            "failures": yield_failures[:20],
        },
        "qualifierPreservedRate": {
            "value": ratio(qualifier_matched, qualifier_total),
            "matched": qualifier_matched,
            "total": qualifier_total,
            "failures": qualifier_failures[:20],
        },
        "failedReactionRecall": {
            "value": ratio(failed_matched, failed_total),
            "matched": failed_matched,
            "total": failed_total,
            "fabricatedValues": fabricated[:20],
        },
        "evidenceAccuracy": {
            "value": ratio(evidence_anchored, evidence_reported),
            "anchored": evidence_anchored,
            "reported": evidence_reported,
            "perField": evidence_per_field,
        },
        "coverage": {
            "goldRecords": len(gold_by_key),
            "predictionRecords": len(pred_by_key),
            "missingPredictions": missing_predictions,
            "spuriousPredictions": spurious,
        },
        "perRecord": per_record,
    }
