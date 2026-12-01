"""Tests for normalize.py: text -> frozen contract `measure`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import normalize
from _common import ChemDataError


def _expected(raw: str, value, operator: str, unit, *, range_=None, warnings=()):
    measure = {"raw": raw, "value": value, "operator": operator, "unit": unit}
    if range_ is not None:
        measure["range"] = {"min": range_[0], "max": range_[1]}
    return {"measure": measure, "warnings": sorted(set(warnings)), "parsed": True}


TEMPERATURE_CASES = [
    ("120 \u00b0C", _expected("120 \u00b0C", 120, "=", "\u00b0C")),
    ("0 \u00b0C", _expected("0 \u00b0C", 0, "=", "\u00b0C")),
    ("-78 \u00b0C", _expected("-78 \u00b0C", -78, "=", "\u00b0C")),
    (
        "rt",
        _expected("rt", 25, "~", "\u00b0C", warnings=["convention_room_temperature_25c"]),
    ),
    (
        "room temperature",
        _expected(
            "room temperature",
            25,
            "~",
            "\u00b0C",
            warnings=["convention_room_temperature_25c"],
        ),
    ),
    (
        "ambient",
        _expected("ambient", 25, "~", "\u00b0C", warnings=["convention_room_temperature_25c"]),
    ),
    (
        "298 K",
        _expected("298 K", 24.85, "=", "\u00b0C", warnings=["unit_converted_k_to_c"]),
    ),
    (
        "77 \u00b0F",
        _expected("77 \u00b0F", 25, "=", "\u00b0C", warnings=["unit_converted_f_to_c"]),
    ),
]

TIME_CASES = [
    ("12 h", _expected("12 h", 12, "=", "h")),
    ("30 min", _expected("30 min", 30, "=", "min")),
    ("1.5 h", _expected("1.5 h", 1.5, "=", "h")),
    (
        "overnight",
        _expected("overnight", 16, "~", "h", warnings=["convention_overnight_16h"]),
    ),
    ("2 days", _expected("2 days", 48, "=", "h", warnings=["unit_converted_d_to_h"])),
    ("90 min", _expected("90 min", 90, "=", "min")),
]

YIELD_CASES = [
    ("92%", _expected("92%", 92, "=", "%")),
    (">95%", _expected(">95%", 95, ">", "%")),
    ("<10%", _expected("<10%", 10, "<", "%")),
    (
        "78\u201381%",
        _expected("78\u201381%", None, "range", "%", range_=(78, 81)),
    ),
    ("78-81%", _expected("78-81%", None, "range", "%", range_=(78, 81))),
    (
        "quant.",
        _expected("quant.", 100, "~", "%", warnings=["convention_quantitative_as_100"]),
    ),
    ("trace", _expected("trace", None, "~", "%", warnings=["trace"])),
]


def test_temperature_exact() -> None:
    for text, expected in TEMPERATURE_CASES:
        assert normalize.parse_temperature(text) == expected, text


def test_reflux_is_solvent_dependent_and_has_no_number() -> None:
    data = normalize.parse_temperature("reflux")
    assert data["measure"] == {
        "raw": "reflux",
        "value": None,
        "operator": "~",
        "unit": "\u00b0C",
    }
    assert data["warnings"] == ["solvent_dependent_temperature"]
    assert "solvent" in data["hint"].lower()


def test_time_exact() -> None:
    for text, expected in TIME_CASES:
        assert normalize.parse_time(text) == expected, text


def test_yield_exact() -> None:
    for text, expected in YIELD_CASES:
        assert normalize.parse_yield(text) == expected, text


def test_not_reported_variants_are_distinct_from_missing() -> None:
    for text in ["NR", "n.r.", "not reported", "\u2014", "-"]:
        data = normalize.parse_yield(text)
        assert data["parsed"] is True, text
        assert data["measure"]["operator"] == "not_reported", text
        assert data["measure"]["value"] is None, text
        assert data["measure"]["unit"] is None, text
        assert data["measure"]["raw"] == text


def test_yield_scope_annotation_stays_out_of_value() -> None:
    data = normalize.parse_yield("10% (2 steps)")
    assert data["measure"]["value"] == 10
    assert data["measure"]["operator"] == "="
    assert data["scopeHint"] == {"text": "(2 steps)", "scope": "sequence", "steps": 2}
    assert "scope_annotation_ignored_in_value" in data["warnings"]


def test_other_commands_exact() -> None:
    cases = [
        (
            normalize.parse_concentration,
            "0.05 M",
            _expected("0.05 M", 0.05, "=", "mol/L"),
        ),
        (
            normalize.parse_equivalents,
            "1.2 equiv",
            _expected("1.2 equiv", 1.2, "=", "equiv"),
        ),
        (normalize.parse_pressure, "1 atm", _expected("1 atm", 1, "=", "atm")),
        (normalize.parse_amount, "3 mmol", _expected("3 mmol", 3, "=", "mmol")),
        (normalize.parse_amount, "1.0 g", _expected("1.0 g", 1, "=", "g")),
        (
            normalize.parse_amount,
            "3",
            _expected("3", 3, "=", None, warnings=["unit_missing"]),
        ),
        (
            normalize.parse_time,
            "12",
            _expected("12", 12, "=", None, warnings=["unit_missing"]),
        ),
    ]
    for function, text, expected in cases:
        assert function(text) == expected, text


def test_time_unit_conversion() -> None:
    assert normalize.parse_time("1.5 h", "min")["measure"] == {
        "raw": "1.5 h",
        "value": 90,
        "operator": "=",
        "unit": "min",
    }
    assert normalize.parse_time("90 min", "h")["measure"]["value"] == 1.5
    with pytest.raises(ChemDataError) as error:
        normalize.parse_time("1 h", "days")
    assert error.value.code == "unsupported_unit"


def test_unsupported_units_fail_with_closed_code() -> None:
    cases = [
        (normalize.parse_temperature, "120 fathoms", "temperature"),
        (normalize.parse_time, "3 fortnights", "time"),
        (normalize.parse_yield, "92 dollars", "yield"),
    ]
    for function, text, unit_hint in cases:
        with pytest.raises(ChemDataError) as error:
            function(text)
        assert error.value.code == "unsupported_unit", text
        assert "supported units" in (error.value.hint or "")
        assert unit_hint in error.value.message


def test_unparsed_text_is_kept_and_never_guessed() -> None:
    data = normalize.parse_temperature("warm bath")
    assert data["parsed"] is False
    assert data["measure"] == {"raw": "warm bath"}
    assert data["warnings"] == ["unparsed"]
    assert "hint" in data


def test_trailing_text_is_surfaced_not_dropped() -> None:
    data = normalize.parse_temperature("120 \u00b0C under N2")
    assert data["measure"]["value"] == 120
    assert data["unparsedText"] == "under N2"
    assert "trailing_text" in data["warnings"]

    basis = normalize.parse_yield("92% isolated")
    assert basis["measure"]["value"] == 92
    assert basis["basisHint"] == "isolated"
    assert "basis_annotation" in basis["warnings"]


def test_output_is_deterministic_and_json_safe() -> None:
    first = normalize.parse_yield("78-81%")
    second = normalize.parse_yield("78-81%")
    assert first == second
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)


CONTRACTS_DIR = Path(__file__).resolve().parents[2] / "contracts"


def test_measures_validate_against_frozen_contract() -> None:
    """Every emitted measure must satisfy contracts/review-package.schema.json."""
    import jsonschema

    schema = json.loads((CONTRACTS_DIR / "review-package.schema.json").read_text(encoding="utf-8"))
    measure_schema = schema["$defs"]["measure"]
    cases = [
        (normalize.parse_temperature, "120 \u00b0C"),
        (normalize.parse_temperature, "rt"),
        (normalize.parse_temperature, "reflux"),
        (normalize.parse_temperature, "-78 \u00b0C"),
        (normalize.parse_time, "overnight"),
        (normalize.parse_time, "30 min"),
        (normalize.parse_yield, "92%"),
        (normalize.parse_yield, "78-81%"),
        (normalize.parse_yield, "<10%"),
        (normalize.parse_yield, "10% (2 steps)"),
        (normalize.parse_yield, "trace"),
        (normalize.parse_yield, "NR"),
        (normalize.parse_concentration, "0.05 M"),
        (normalize.parse_equivalents, "1.2 equiv"),
        (normalize.parse_pressure, "1 atm"),
        (normalize.parse_amount, "3 mmol"),
        (normalize.parse_amount, "3"),
    ]
    for function, text in cases:
        data = function(text)
        jsonschema.validate(data["measure"], measure_schema)
        assert data["measure"]["raw"] == text
        for key in data["warnings"]:
            assert isinstance(key, str) and key


FULL_WIDTH_SCOPE_FORMS = [
    ("54\uff082 steps\uff09", 54, "(2 steps)", 2),
    ("54\uff08\u4e24\u6b65\uff09", 54, "(\u4e24\u6b65)", 2),
    ("54% (two steps)", 54, "(two steps)", 2),
    ("54% 2 steps", 54, "2 steps", 2),
    ("54\uff082\u6b65\uff09", 54, "(2\u6b65)", 2),
    ("\uff15\uff14\uff05\uff08\uff12 steps\uff09", 54, "(2 steps)", 2),
    ("54%\u00a0\uff082 steps\uff09", 54, "(2 steps)", 2),
]


def test_full_width_and_chinese_scope_annotations() -> None:
    """Regression: live corpus cell '54%（2 steps）' must not raise.

    Full-width parentheses/percent/digits, Chinese and English step words, and a
    bare '2 steps' suffix all keep the verbatim raw and yield a sequence scope.
    """
    for text, value, scope_text, steps in FULL_WIDTH_SCOPE_FORMS:
        data = normalize.parse_yield(text)
        assert data["parsed"] is True, text
        assert data["measure"] == {"raw": text, "value": value, "operator": "=", "unit": "%"}, text
        assert data["measure"]["raw"] == text, "raw must stay byte-identical"
        assert data["scopeHint"] == {
            "text": scope_text,
            "scope": "sequence",
            "steps": steps,
        }, text
        assert "scope_annotation_ignored_in_value" in data["warnings"], text


def test_corpus_string_classes_parse() -> None:
    """Every string class in the nitrone workbook corpus parses (or is an explicit token)."""
    yield_cases = [
        ("n.r.", None, "not_reported"),
        ("<10%", 10, "<"),
        ("54\uff082 steps\uff09", 54, "="),
        ("trace", None, "~"),
        ("quant.", 100, "~"),
        ("\u2014", None, "not_reported"),
        ("78-81%", None, "range"),
    ]
    for text, value, operator in yield_cases:
        data = normalize.parse_yield(text)
        assert data["parsed"] is True, text
        assert data["measure"]["operator"] == operator, text
        assert data["measure"]["value"] == value, text

    temperature_cases = [
        ("75", 75, "="),
        ("-15", -15, "="),
        ("0-25", None, "range"),
        ("reflux", None, "~"),
    ]
    for text, value, operator in temperature_cases:
        data = normalize.parse_temperature(text)
        assert data["parsed"] is True, text
        assert data["measure"]["operator"] == operator, text
        assert data["measure"]["value"] == value, text
        assert data["measure"]["unit"] == "\u00b0C", text

    microwave = normalize.parse_temperature("150 (microwave)")
    assert microwave["measure"]["value"] == 150
    assert microwave["unparsedText"] == "(microwave)"
    assert "trailing_text" in microwave["warnings"]

    for text, expected_hours in [("16.5 h", 16.5), ("3 d", 72), ("5 d", 120)]:
        data = normalize.parse_time(text)
        assert data["parsed"] is True, text
        assert data["measure"]["unit"] == "h", text
        assert data["measure"]["value"] == expected_hours, text

    for text, expected in [("0.0025M", 0.0025), ("0.1M", 0.1), ("0.2M", 0.2)]:
        data = normalize.parse_concentration(text)
        assert data["parsed"] is True, text
        assert data["measure"]["unit"] == "mol/L", text
        assert data["measure"]["value"] == expected, text

    species_cases = [
        ("Triethylamine 1.1 eq.", 1.1, "Triethylamine"),
        ("2N HCl 8eq.", 8, "2N HCl"),
        ("Na2WO4\u00b72H2O 0.12eq.", 0.12, "Na2WO4\u00b72H2O"),
        ("Aliquat 336 0.8eq.", 0.8, "Aliquat 336"),
        ("NaHCO3 2.7 eq.", 2.7, "NaHCO3"),
    ]
    for text, value, species in species_cases:
        data = normalize.parse_equivalents(text)
        assert data["parsed"] is True, text
        assert data["measure"] == {"raw": text, "value": value, "operator": "=", "unit": "equiv"}, text
        assert data["species"] == species, text


def test_not_determined_and_short_qualifiers_are_tokens_not_errors() -> None:
    """'n.d.' is unparsed by design; it must not raise and must not become 0."""
    data = normalize.parse_yield("n.d.")
    assert data["parsed"] is False
    assert data["measure"] == {"raw": "n.d."}
    assert "not_determined" in data["warnings"]
    assert "unparsed" in data["warnings"]
    assert "value" not in data["measure"]

    overnight_short = normalize.parse_time("o.n.")
    assert overnight_short["parsed"] is False
    assert overnight_short["measure"] == {"raw": "o.n."}
    assert overnight_short["warnings"] == ["unparsed"]
