"""Tests for the shared envelope, error model and deterministic JSON helpers."""

from __future__ import annotations

import json

import pytest

from _common import ERROR_CODES, ChemDataError, dumps, error_envelope, number, ok_envelope


def test_dumps_is_deterministic_sorted_utf8_and_nan_safe() -> None:
    payload = {"b": 1, "a": {"d": 2, "c": 3}, "label": "\u00b0C"}
    text = dumps(payload)
    assert text == '{"a":{"c":3,"d":2},"b":1,"label":"\u00b0C"}'
    assert dumps(payload) == text
    assert json.loads(text) == payload
    with pytest.raises(ValueError):
        dumps({"nan": float("nan")})
    assert number(25.0) == 25
    assert number(0.1 + 0.2) == 0.3


def test_error_envelope_closed_codes_and_exit_codes() -> None:
    error = ChemDataError("unsupported_unit", "bad unit", hint="try \u00b0C")
    assert error.exit_code == 1
    envelope = error_envelope("normalize", "yield", error)
    assert envelope == {
        "ok": False,
        "tool": "normalize",
        "command": "yield",
        "error": {"code": "unsupported_unit", "message": "bad unit", "hint": "try \u00b0C"},
    }
    internal = ChemDataError("internal_error", "boom")
    assert internal.exit_code == 2
    assert internal.to_dict() == {"code": "internal_error", "message": "boom"}
    unknown = ChemDataError("not_a_real_code", "x")
    assert unknown.code == "internal_error"
    assert set(ERROR_CODES) == {
        "invalid_smiles",
        "cannot_map",
        "provider_not_configured",
        "unsupported_unit",
        "missing_input",
        "internal_error",
    }
    success = ok_envelope("chemistry", "canonicalize", {"canonicalSmiles": "CCO"})
    assert success["ok"] is True and success["data"]["canonicalSmiles"] == "CCO"
