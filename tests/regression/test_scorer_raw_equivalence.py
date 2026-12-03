"""Regression: an unreported numeric value must be matchable by its own raw text.

V0.1.2 scored ``{"raw": "RT", "operator": "~", "value": null}`` as a guaranteed miss even when the
prediction said exactly the same thing, because equality demanded a numeric value once operators
agreed. That inflated the apparent condition error by an amount no agent could recover.
"""

from __future__ import annotations

from benchmark.scorers import fields


def test_room_temperature_raw_matches_when_neither_side_has_a_number():
    gold = {"raw": "RT", "operator": "~", "value": None, "unit": "°C"}
    pred = {"raw": "RT", "operator": "~", "value": None, "unit": None}
    equal, reason = fields.measure_equal(gold, pred, "temperature")
    assert equal is True, reason


def test_unreported_values_still_need_the_same_raw_text():
    gold = {"raw": "room temperature", "operator": "~", "value": None, "unit": "°C"}
    pred = {"raw": "ambient", "operator": "~", "value": None, "unit": "°C"}
    equal, reason = fields.measure_equal(gold, pred, "temperature")
    assert equal is False
    assert "raw" in reason


def test_inventing_a_number_for_an_unreported_gold_value_still_fails():
    gold = {"raw": "RT", "operator": "~", "value": None, "unit": "°C"}
    pred = {"raw": "RT", "operator": "~", "value": 25, "unit": "°C"}
    equal, _reason = fields.measure_equal(gold, pred, "temperature")
    assert equal is False


def test_numeric_comparison_is_unchanged():
    gold = {"raw": "80 °C", "operator": "=", "value": 80, "unit": "°C"}
    pred = {"raw": "80 degC", "operator": "=", "value": 80, "unit": "degC"}
    equal, reason = fields.measure_equal(gold, pred, "temperature")
    assert equal is True, reason


def test_qualifier_mismatch_is_still_a_mismatch():
    gold = {"raw": "<10%", "operator": "<", "value": 10, "unit": "%"}
    pred = {"raw": "10%", "operator": "=", "value": 10, "unit": "%"}
    equal, _reason = fields.measure_equal(gold, pred, "yield")
    assert equal is False
