"""Field scorer definitions: qualifiers, units, solvent mixtures, evidence and failed reactions."""

from __future__ import annotations

import pytest

from benchmark.scorers import fields


def measure(value=None, operator="=", unit="%", raw=None, **extra):
    block = {"raw": raw if raw is not None else str(value), "operator": operator}
    if value is not None:
        block["value"] = value
    if unit is not None:
        block["unit"] = unit
    block.update(extra)
    return block


class TestMeasureEquality:
    def test_upper_bound_is_not_the_plain_value(self):
        equal, reason = fields.measure_equal(measure(10, "<", "%"), measure(10, "=", "%"), "temperature")
        assert equal is False
        assert "operator" in reason

    def test_same_qualifier_matches(self):
        assert fields.measure_equal(measure(10, "<"), measure(10, "<"))[0] is True

    def test_not_reported_matches_not_reported(self):
        a = {"raw": "n.r.", "operator": "not_reported"}
        b = {"raw": "n.r.", "operator": "not_reported"}
        assert fields.measure_equal(a, b, "percent")[0] is True

    def test_time_units_are_converted(self):
        # 30 min == 0.5 h after canonicalisation to minutes
        assert fields.measure_equal(measure(30, "=", "min"), measure(0.5, "=", "h"), "time")[0] is True

    def test_unknown_unit_fails_closed(self):
        assert fields.measure_equal(measure(30, "=", "furlong"), measure(30, "=", "min"), "time")[0] is False

    def test_range_compares_bounds(self):
        gold = {"raw": "0-25", "operator": "range", "range": {"min": 0, "max": 25}}
        good = {"raw": "0-25", "operator": "range", "range": {"min": 0, "max": 25}}
        bad = {"raw": "0-30", "operator": "range", "range": {"min": 0, "max": 30}}
        assert fields.measure_equal(gold, good)[0] is True
        assert fields.measure_equal(gold, bad)[0] is False

    def test_invented_value_for_absent_gold_fails(self):
        assert fields.measure_equal(None, measure(25, "=", "°C"))[0] is False


class TestSolvent:
    def test_case_and_spacing_insensitive(self):
        assert fields.solvent_equal(["THF H2O (3:1)"], ["thf  h2o (3:1)"])[0] is True

    def test_mixture_must_match_exactly(self):
        assert fields.solvent_equal(["THF/H2O (3:1)"], ["THF/H2O (4:1)"])[0] is False

    def test_extra_solvent_fails(self):
        assert fields.solvent_equal(["THF"], ["THF", "H2O"])[0] is False


def record(key="p01:1", temperature=None, time=None, solvent=None, yield_values=None, anchored=True, status="machine"):
    yields = []
    for item in yield_values or []:
        yields.append(
            {
                "raw": item.get("raw"),
                "value": item.get("value"),
                "operator": item.get("operator"),
                "unit": item.get("unit"),
                "scope": item.get("scope"),
                "qualifier": item.get("qualifier"),
            }
        )
    evidence = {"anchoredFields": {"temperature": anchored, "time": anchored, "solvent": anchored, "yield": anchored}}
    return {
        "key": key,
        "paperId": key.split(":")[0],
        "entry": key.split(":")[1],
        "status": status,
        "conditions": {"temperature": temperature, "time": time, "solvent": solvent or [], "concentration": None},
        "yields": yields,
        "failedOrExcluded": bool(yields and all(y["value"] is None for y in yields)),
        "evidence": {"conditionEvidence": evidence, "yieldEvidence": {"anchoredFields": {"yield": anchored}}},
    }


def test_condition_accuracy_counts_only_gold_fields():
    gold = [record(temperature=measure(80, "=", "°C"), time=measure(16.5, "=", "h"), solvent=["toluene"])]
    pred = [record(temperature=measure(80, "=", "°C"), time=measure(990, "=", "min"), solvent=["Toluene"])]
    scores = fields.score_records(pred, gold)
    # temperature exact, time 16.5 h == 990 min, solvent case-insensitive -> 3/3
    assert scores["conditionAccuracy"]["value"] == pytest.approx(1.0)
    assert scores["conditionAccuracy"]["perField"]["time"]["matched"] == 1


def test_missing_experiment_costs_all_its_fields():
    gold = [
        record(key="p01:1", temperature=measure(80, "=", "°C")),
        record(key="p01:2", temperature=measure(90, "=", "°C")),
    ]
    pred = [record(key="p01:1", temperature=measure(80, "=", "°C"))]
    scores = fields.score_records(pred, gold)
    assert scores["conditionAccuracy"]["value"] == pytest.approx(0.5)
    assert scores["coverage"]["missingPredictions"] == ["p01:2"]


def test_qualifier_preserved_rate_isolates_operator_loss():
    gold = [record(yield_values=[{"value": 10, "operator": "<", "unit": "%", "raw": "<10%"}])]
    pred = [record(yield_values=[{"value": 10, "operator": "=", "unit": "%", "raw": "10%"}])]
    scores = fields.score_records(pred, gold)
    assert scores["yieldAccuracy"]["value"] == 0.0
    assert scores["qualifierPreservedRate"]["value"] == 0.0

    pred_kept = [record(yield_values=[{"value": 9, "operator": "<", "unit": "%", "raw": "<9%"}])]
    kept = fields.score_records(pred_kept, gold)
    # value differs -> yield accuracy 0, but the qualifier (operator+scope) is preserved
    assert kept["yieldAccuracy"]["value"] == 0.0
    assert kept["qualifierPreservedRate"]["value"] == 1.0


def test_sequence_scope_is_a_qualifier():
    gold = [record(yield_values=[{"value": 54, "operator": "=", "unit": "%", "raw": "54% (2 steps)", "scope": "sequence"}])]
    pred_flat = [record(yield_values=[{"value": 54, "operator": "=", "unit": "%", "raw": "54%"}])]
    scores = fields.score_records(pred_flat, gold)
    assert scores["yieldAccuracy"]["value"] == 1.0
    assert scores["qualifierPreservedRate"]["value"] == 0.0


def test_failed_reaction_recall_and_fabrication():
    gold = [record(key="p05:10", yield_values=[{"raw": "n.r.", "operator": "not_reported", "qualifier": "not_reported"}])]
    honest = [record(key="p05:10", yield_values=[{"raw": "n.r.", "operator": "not_reported", "qualifier": "not_reported"}])]
    fabricated = [record(key="p05:10", yield_values=[{"value": 41, "operator": "=", "unit": "%", "raw": "41%"}])]
    assert fields.score_records(honest, gold)["failedReactionRecall"]["value"] == 1.0
    inventing = fields.score_records(fabricated, gold)
    assert inventing["failedReactionRecall"]["value"] == 0.0
    assert inventing["failedReactionRecall"]["fabricatedValues"]


def test_evidence_accuracy_counts_anchored_reported_fields():
    gold = [record(temperature=measure(80, "=", "°C"), yield_values=[{"value": 41, "operator": "=", "unit": "%"}])]
    anchored = [record(temperature=measure(80, "=", "°C"), yield_values=[{"value": 41, "operator": "=", "unit": "%"}], anchored=True)]
    unanchored = [record(temperature=measure(80, "=", "°C"), yield_values=[{"value": 41, "operator": "=", "unit": "%"}], anchored=False)]
    assert fields.score_records(anchored, gold)["evidenceAccuracy"]["value"] == 1.0
    assert fields.score_records(unanchored, gold)["evidenceAccuracy"]["value"] == 0.0
