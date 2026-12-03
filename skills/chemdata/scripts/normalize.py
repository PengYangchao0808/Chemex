"""normalize -- turn reported chemistry text into the frozen contract `measure`.

The `measure` object always follows `contracts/review-package.schema.json`:

    {"raw": verbatim text, "value": number|null, "operator": ..., "unit": string|null,
     "range": {"min": number, "max": number}}

Never collapse qualifiers: "<10%" is value 10 with operator "<", and a range is
operator "range" with min/max - never a midpoint.  "not reported" is its own
operator with a null value; an unparsed string keeps only `raw` plus a warning.

CLI:
    python normalize.py temperature "120 \u00b0C" --json
    python normalize.py yield "78-81%" --json
    python normalize.py time "overnight" --json
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable

from _common import (
    UNIT_CONCENTRATION,
    UNIT_EQUIVALENTS,
    UNIT_TEMPERATURE_C,
    UNIT_TIME_H,
    UNIT_TIME_MIN,
    UNIT_YIELD_PERCENT,
    ChemDataError,
    main,
    number,
    parse_argv,
    read_text,
    sha256_bytes,
    sorted_unique,
)

TOOL = "normalize"

SUBCOMMANDS = (
    "temperature",
    "time",
    "yield",
    "pressure",
    "concentration",
    "equivalents",
    "amount",
    "scan-text",
    "batch",
)

# ---------------------------------------------------------------------------
# Text normalisation
# ---------------------------------------------------------------------------
_UNICODE_TRANSLATION = str.maketrans(
    {
        "\u2013": "-",  # en dash
        "\u2014": "-",  # em dash
        "\u2212": "-",  # minus sign
        "\u2010": "-",
        "\u2011": "-",
        "\u2212": "-",
        "\u2248": "~",  # almost equal
        "\u2264": "<=",
        "\u2265": ">=",
        "\u00b5": "u",  # micro sign
        "\u03bc": "u",  # greek mu
        "\uff05": "%",
        "\uff08": "(",
        "\uff09": ")",
        "\uff5e": "~",
        "\uff0d": "-",
        "\uff0e": ".",
        "\uff0c": ",",
        "\u00a0": " ",
    }
)
# Full-width digits (U+FF10..U+FF19) are common in workbook exports.
for _digit in range(10):
    _UNICODE_TRANSLATION[ord("\uff10") + _digit] = str(_digit)

_NOT_REPORTED = {
    "nr",
    "n.r.",
    "n.r",
    "not reported",
    "not-reported",
    "notreported",
    "n/a",
    "\u2014",
    "\u2013",
    "-",
}

# A "not reported" value was never a number, so it never carries a unit.
_NR_RAW_UNIT = None


def _clean(raw: str) -> str:
    return re.sub(r"\s+", " ", raw.translate(_UNICODE_TRANSLATION)).strip()


def _alias(text: str) -> str:
    return re.sub(r"[\s.,;:]+", "", text.lower())


def _special_key(text: str) -> str:
    return re.sub(r"[\s.\-]+", "", text.lower())


def _is_not_reported(text: str) -> bool:
    return re.sub(r"\s+", " ", text.strip().lower()) in _NOT_REPORTED


def _not_reported_data(raw: str) -> dict[str, Any]:
    return {
        "measure": {"raw": raw, "value": None, "operator": "not_reported", "unit": _NR_RAW_UNIT},
        "warnings": [],
        "parsed": True,
    }


# "n.d." (not determined) is a third state: not a number, not zero, and not the
# same as "not reported".  It is returned in the documented unparsed shape with
# an explicit warning so nothing is silently dropped or coerced.
_NOT_DETERMINED = {
    "n.d.",
    "n.d",
    "n.d.t.",
    "not determined",
    "not-determined",
    "notdetermined",
}


def _is_not_determined(text: str) -> bool:
    return re.sub(r"\s+", " ", text.strip().lower()) in _NOT_DETERMINED


def _not_determined_data(raw: str) -> dict[str, Any]:
    return {
        "measure": {"raw": raw},
        "warnings": ["not_determined", "unparsed"],
        "parsed": False,
        "hint": "n.d. means not determined: no value is assigned and it is neither 0 nor not_reported",
    }


# ---------------------------------------------------------------------------
# Quantity grammar (shared by all commands)
# ---------------------------------------------------------------------------
_SINGLE_RE = re.compile(
    r"^(?:(?P<approx>ca\.?|approx\.?|about|~)\s*)?"
    r"(?P<op><=|>=|<|>|~)?\s*"
    r"(?P<num>[-+]?\d+(?:\.\d+)?)\s*"
    r"(?P<unit>.*)$"
)
_RANGE_RE = re.compile(
    r"^(?P<a>[-+]?\d+(?:\.\d+)?)\s*"
    r"(?P<ua>[^\s\d+\-()][^\s()]*)?\s*-\s*"
    r"(?P<b>[-+]?\d+(?:\.\d+)?)\s*"
    r"(?P<ub>[^\s\d+\-()][^\s()]*)?$"
)

# Unit tables: alias -> {"unit": canonical unit, "factor": scale, "convert": callable,
# "warnings": [...]}.  The empty alias is the default unit when none is written.
_TEMP = {"unit": UNIT_TEMPERATURE_C, "convert": None, "warnings": []}
_TEMP_C = {"unit": UNIT_TEMPERATURE_C, "convert": None, "warnings": []}
_TEMP_K = {
    "unit": UNIT_TEMPERATURE_C,
    "convert": lambda v: v - 273.15,
    "warnings": ["unit_converted_k_to_c"],
}
_TEMP_F = {
    "unit": UNIT_TEMPERATURE_C,
    "convert": lambda v: (v - 32.0) * 5.0 / 9.0,
    "warnings": ["unit_converted_f_to_c"],
}
TEMPERATURE_UNITS: dict[str, dict[str, Any]] = {
    "": {"unit": UNIT_TEMPERATURE_C, "warnings": ["unit_assumed_celsius"]},
    "c": _TEMP_C,
    "\u00b0c": _TEMP_C,
    "degc": _TEMP_C,
    "degreec": _TEMP_C,
    "degreesc": _TEMP_C,
    "celsius": _TEMP_C,
    "k": _TEMP_K,
    "kelvin": _TEMP_K,
    "f": _TEMP_F,
    "\u00b0f": _TEMP_F,
    "degf": _TEMP_F,
    "degreef": _TEMP_F,
    "degreesf": _TEMP_F,
    "fahrenheit": _TEMP_F,
}

_TIME = {"unit": UNIT_TIME_H, "warnings": []}
_TIME_MIN = {"unit": UNIT_TIME_MIN, "warnings": []}
_TIME_D = {
    "unit": UNIT_TIME_H,
    "factor": 24.0,
    "warnings": ["unit_converted_d_to_h"],
}
_TIME_S = {
    "unit": UNIT_TIME_MIN,
    "factor": 1.0 / 60.0,
    "warnings": ["unit_converted_s_to_min"],
}
TIME_UNITS: dict[str, dict[str, Any]] = {
    "": {"unit": None, "warnings": ["unit_missing"]},
    "h": _TIME,
    "hr": _TIME,
    "hrs": _TIME,
    "hour": _TIME,
    "hours": _TIME,
    "min": _TIME_MIN,
    "mins": _TIME_MIN,
    "minute": _TIME_MIN,
    "minutes": _TIME_MIN,
    "d": _TIME_D,
    "day": _TIME_D,
    "days": _TIME_D,
    "s": _TIME_S,
    "sec": _TIME_S,
    "secs": _TIME_S,
    "second": _TIME_S,
    "seconds": _TIME_S,
}

_PERCENT = {"unit": UNIT_YIELD_PERCENT, "warnings": []}
YIELD_UNITS: dict[str, dict[str, Any]] = {
    "": {"unit": UNIT_YIELD_PERCENT, "warnings": ["unit_assumed_percent"]},
    "%": _PERCENT,
    "percent": _PERCENT,
    "pct": _PERCENT,
}

_PRESSURE_ATM = {"unit": "atm", "warnings": []}


def _pressure_unit(unit: str) -> dict[str, Any]:
    return {"unit": unit, "warnings": []}


PRESSURE_UNITS: dict[str, dict[str, Any]] = {
    "": {"unit": "atm", "warnings": ["unit_assumed_atm"]},
    "atm": _PRESSURE_ATM,
    "bar": _pressure_unit("bar"),
    "mbar": _pressure_unit("mbar"),
    "pa": _pressure_unit("Pa"),
    "kpa": _pressure_unit("kPa"),
    "mpa": _pressure_unit("MPa"),
    "hpa": _pressure_unit("hPa"),
    "psi": _pressure_unit("psi"),
    "torr": _pressure_unit("torr"),
    "mmhg": _pressure_unit("mmHg"),
}

_CONC_M = {"unit": UNIT_CONCENTRATION, "warnings": []}


def _conc(unit: str, factor: float = 1.0, warning: str | None = None) -> dict[str, Any]:
    spec: dict[str, Any] = {"unit": unit, "factor": factor, "warnings": []}
    if warning:
        spec["warnings"] = [warning]
    return spec


CONCENTRATION_UNITS: dict[str, dict[str, Any]] = {
    "": {"unit": UNIT_CONCENTRATION, "warnings": ["unit_assumed_mol_per_l"]},
    "m": _CONC_M,
    "mol/l": _CONC_M,
    "molar": _CONC_M,
    "mm": _conc(UNIT_CONCENTRATION, 1e-3, "unit_converted_mm_to_mol_per_l"),
    "um": _conc(UNIT_CONCENTRATION, 1e-6, "unit_converted_um_to_mol_per_l"),
    "nm": _conc(UNIT_CONCENTRATION, 1e-9, "unit_converted_nm_to_mol_per_l"),
}

_EQUIV = {"unit": UNIT_EQUIVALENTS, "warnings": []}
EQUIVALENTS_UNITS: dict[str, dict[str, Any]] = {
    "": {"unit": UNIT_EQUIVALENTS, "warnings": ["unit_assumed_equiv"]},
    "equiv": _EQUIV,
    "equivs": _EQUIV,
    "eq": _EQUIV,
    "equivalent": _EQUIV,
    "equivalents": _EQUIV,
}

AMOUNT_UNITS: dict[str, dict[str, Any]] = {
    "": {"unit": None, "warnings": ["unit_missing"]},
}


def _amount_unit(unit: str) -> dict[str, Any]:
    return {"unit": unit, "warnings": []}


for _unit in (
    "mol",
    "mmol",
    "umol",
    "nmol",
    "g",
    "mg",
    "ug",
    "kg",
    "l",
    "ml",
    "ul",
):
    AMOUNT_UNITS[_unit] = _amount_unit(_unit)


def _lookup_unit(unit_text: str, table: dict[str, dict[str, Any]]) -> tuple[dict[str, Any] | None, str]:
    """Find the longest known unit alias at the start of unit_text.

    Returns (unit_spec, trailing_text).  trailing_text keeps words that were not
    part of the unit so they are surfaced instead of silently dropped.
    """
    stripped_unit = unit_text.strip()
    if stripped_unit.startswith("("):
        # e.g. "150 (microwave)": peel the annotation, keep the default unit.
        return table.get(""), stripped_unit
    tokens = stripped_unit.replace("(", " ( ").split()
    if not tokens:
        return table.get(""), ""
    for count in range(min(4, len(tokens)), 0, -1):
        candidate = _alias("".join(tokens[:count]))
        if candidate in table:
            return table[candidate], " ".join(tokens[count:]).strip()
    return None, None


def _supported_units(table: dict[str, dict[str, Any]]) -> str:
    return ", ".join(sorted(alias for alias in table if alias))


def _unsupported_unit(command: str, unit_text: str, table: dict[str, dict[str, Any]]) -> ChemDataError:
    return ChemDataError(
        "unsupported_unit",
        f"unit {unit_text!r} is not supported for {command}",
        hint=f"supported units: {_supported_units(table)} (canonical forms only for "
        "'\u00b0C', 'h', 'min', 'mol/L', '%', 'equiv')",
    )


def _apply_spec(spec: dict[str, Any], value: float) -> float:
    converter: Callable[[float], float] | None = spec.get("convert")
    if converter is not None:
        return float(converter(value))
    return float(value) * float(spec.get("factor", 1.0))


def _quantity(
    raw: str,
    cleaned: str,
    command: str,
    table: dict[str, dict[str, Any]],
    *,
    allow_range: bool = True,
) -> dict[str, Any] | None:
    """Parse one quantity; returns the internal parsed dict or None if unparsed."""
    if allow_range:
        match = _RANGE_RE.match(cleaned)
        if match:
            unit_a = (match.group("ua") or "").strip()
            unit_b = (match.group("ub") or "").strip()
            if unit_a and unit_b and _alias(unit_a) != _alias(unit_b):
                raise ChemDataError(
                    "unsupported_unit",
                    f"range endpoints use different units: {unit_a!r} vs {unit_b!r}",
                    hint="report the range in a single unit, e.g. '78-81 %'",
                )
            unit_text = unit_b or unit_a
            spec, trailing = _lookup_unit(unit_text, table)
            if spec is None:
                raise _unsupported_unit(command, unit_text, table)
            low = _apply_spec(spec, float(match.group("a")))
            high = _apply_spec(spec, float(match.group("b")))
            if high < low:
                raise ChemDataError(
                    "missing_input",
                    f"range maximum {high} is below minimum {low}",
                    hint="swaps are not assumed; report the range low-high",
                )
            warnings = list(spec.get("warnings", []))
            if trailing:
                warnings.append("trailing_text")
            return {
                "value": None,
                "operator": "range",
                "unit": spec["unit"],
                "range": (low, high),
                "warnings": warnings,
                "trailing": trailing,
                "hint": None,
            }

    match = _SINGLE_RE.match(cleaned)
    if not match:
        return None
    spec, trailing = _lookup_unit(match.group("unit").strip(), table)
    if spec is None:
        raise _unsupported_unit(command, match.group("unit").strip(), table)
    warnings = list(spec.get("warnings", []))
    if trailing:
        warnings.append("trailing_text")
    operator = match.group("op") or "="
    if match.group("approx"):
        operator = "~"
        warnings.append("approximate_value")
    value = _apply_spec(spec, float(match.group("num")))
    return {
        "value": value,
        "operator": operator,
        "unit": spec["unit"],
        "range": None,
        "warnings": warnings,
        "trailing": trailing,
        "hint": None,
    }


def _as_text(raw: Any, command: str) -> str:
    """Reject non-string input with a precise missing_input error."""
    if not isinstance(raw, str):
        raise ChemDataError(
            "missing_input",
            f"missing {command} text",
            hint=f"pass the reported text as a string, e.g. normalize.py {command} \"92%\" --json",
        )
    return raw


# ---------------------------------------------------------------------------
# Result builders
# ---------------------------------------------------------------------------
def _build(
    raw: str,
    parsed: dict[str, Any] | None,
    *,
    unparsed_hint: str,
    extra_warnings: list[str] | None = None,
    scope_hint: dict[str, Any] | None = None,
    basis_hint: str | None = None,
) -> dict[str, Any]:
    warnings = list(extra_warnings or [])
    if parsed is None:
        warnings.append("unparsed")
        return {
            "measure": {"raw": raw},
            "warnings": sorted_unique(warnings),
            "parsed": False,
            "hint": unparsed_hint,
        }
    value = parsed["value"]
    measure: dict[str, Any] = {"raw": raw, "value": None if value is None else number(value)}
    measure["operator"] = parsed["operator"]
    measure["unit"] = parsed["unit"]
    if parsed.get("range"):
        measure["range"] = {
            "min": number(parsed["range"][0]),
            "max": number(parsed["range"][1]),
        }
    warnings.extend(parsed.get("warnings", []))
    data: dict[str, Any] = {
        "measure": measure,
        "warnings": sorted_unique(warnings),
        "parsed": True,
    }
    if parsed.get("trailing"):
        data["unparsedText"] = parsed["trailing"]
    if parsed.get("hint"):
        data["hint"] = parsed["hint"]
    if scope_hint is not None:
        data["scopeHint"] = scope_hint
    if basis_hint:
        data["basisHint"] = basis_hint
    return data


def _special_data(raw: str, spec: dict[str, Any], *, note: str | None = None) -> dict[str, Any]:
    measure: dict[str, Any] = {
        "raw": raw,
        "value": None if spec.get("value") is None else number(spec["value"]),
        "operator": spec["operator"],
        "unit": spec["unit"],
    }
    data: dict[str, Any] = {
        "measure": measure,
        "warnings": sorted_unique(spec.get("warnings", []) + ([note] if note else [])),
        "parsed": True,
    }
    if spec.get("hint"):
        data["hint"] = spec["hint"]
    return data


# ---------------------------------------------------------------------------
# temperature
# ---------------------------------------------------------------------------
_TEMPERATURE_SPECIALS: dict[str, dict[str, Any]] = {
    "rt": {
        "value": 25,
        "operator": "~",
        "unit": UNIT_TEMPERATURE_C,
        "warnings": ["convention_room_temperature_25c"],
    },
    "roomtemperature": {
        "value": 25,
        "operator": "~",
        "unit": UNIT_TEMPERATURE_C,
        "warnings": ["convention_room_temperature_25c"],
    },
    "ambient": {
        "value": 25,
        "operator": "~",
        "unit": UNIT_TEMPERATURE_C,
        "warnings": ["convention_room_temperature_25c"],
    },
    "ambienttemperature": {
        "value": 25,
        "operator": "~",
        "unit": UNIT_TEMPERATURE_C,
        "warnings": ["convention_room_temperature_25c"],
    },
    "icebath": {
        "value": 0,
        "operator": "~",
        "unit": UNIT_TEMPERATURE_C,
        "warnings": ["convention_ice_bath_0c"],
    },
    "reflux": {
        "value": None,
        "operator": "~",
        "unit": UNIT_TEMPERATURE_C,
        "warnings": ["solvent_dependent_temperature"],
        "hint": "reflux temperature depends on the solvent; supply the bath temperature "
        "or the solvent name to obtain a numeric value",
    },
}

_TEMPERATURE_UNPARSED_HINT = (
    "expected text like '120 \u00b0C', '-78 \u00b0C', 'rt', 'reflux' or a range; "
    "the raw text is kept and no value inferred"
)


def _match_special(cleaned: str, table: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], str | None, str | None]:
    """Match a special token, optionally ignoring a trailing parenthetical."""
    key = _special_key(cleaned)
    if key in table:
        return table[key], None, None
    without_paren = re.sub(r"\([^()]*\)", "", cleaned).strip()
    paren = re.search(r"\(([^()]*)\)", cleaned)
    if without_paren and _special_key(without_paren) in table:
        return table[_special_key(without_paren)], paren.group(1) if paren else None, "parenthetical_ignored"
    return None, None, None


def parse_temperature(raw: str) -> dict[str, Any]:

    raw = _as_text(raw, 'temperature')
    stripped = raw.strip()
    if not stripped:
        raise ChemDataError("missing_input", "empty temperature text", hint="pass text such as '120 \u00b0C'")
    if _is_not_reported(stripped):
        return _not_reported_data(raw)
    if _is_not_determined(stripped):
        return _not_determined_data(raw)
    cleaned = _clean(stripped)
    special, paren_text, note = _match_special(cleaned, _TEMPERATURE_SPECIALS)
    if special is not None:
        data = _special_data(raw, special, note=note)
        if paren_text:
            data["unparsedText"] = f"({paren_text})"
        return data
    parsed = _quantity(raw, cleaned, "temperature", TEMPERATURE_UNITS)
    return _build(raw, parsed, unparsed_hint=_TEMPERATURE_UNPARSED_HINT)


# ---------------------------------------------------------------------------
# time
# ---------------------------------------------------------------------------
_TIME_SPECIALS: dict[str, dict[str, Any]] = {
    "overnight": {
        "value": 16,
        "operator": "~",
        "unit": UNIT_TIME_H,
        "warnings": ["convention_overnight_16h"],
    },
}

_TIME_CONVERSIONS = {"h": 1.0, "min": 1.0 / 60.0}
_TIME_TARGETS = {"h", "min", "hour", "hours", "minute", "minutes"}


def _normalise_target_unit(to_unit: str | None) -> str | None:
    if to_unit is None:
        return None
    target = _alias(to_unit)
    if target in {"h", "hour", "hours", "hr", "hrs"}:
        return UNIT_TIME_H
    if target in {"min", "minute", "minutes", "mins"}:
        return UNIT_TIME_MIN
    raise ChemDataError(
        "unsupported_unit",
        f"unsupported target unit {to_unit!r} for time",
        hint="supported --to-unit values: h, min",
    )


def _convert_time_unit(parsed: dict[str, Any], target: str) -> None:
    current = parsed.get("unit")
    if not current:
        return
    if current == target:
        return
    to_minutes = _TIME_CONVERSIONS[current]
    scale = to_minutes / _TIME_CONVERSIONS[target]
    if parsed.get("value") is not None:
        parsed["value"] = parsed["value"] * scale
    if parsed.get("range"):
        parsed["range"] = (parsed["range"][0] * scale, parsed["range"][1] * scale)
    parsed["unit"] = target
    parsed.setdefault("warnings", []).append(f"unit_converted_{current}_to_{target}")


def parse_time(raw: str, to_unit: str | None = None) -> dict[str, Any]:

    raw = _as_text(raw, 'time')
    stripped = raw.strip()
    if not stripped:
        raise ChemDataError("missing_input", "empty time text", hint="pass text such as '12 h'")
    target = _normalise_target_unit(to_unit)
    if _is_not_reported(stripped):
        return _not_reported_data(raw)
    if _is_not_determined(stripped):
        return _not_determined_data(raw)
    cleaned = _clean(stripped)
    special, paren_text, note = _match_special(cleaned, _TIME_SPECIALS)
    if special is not None:
        data = _special_data(raw, special, note=note)
        if paren_text:
            data["unparsedText"] = f"({paren_text})"
        if target:
            # Rewrite the special through the internal quantity path for conversion.
            parsed = {
                "value": float(special["value"]),
                "operator": special["operator"],
                "unit": special["unit"],
                "range": None,
                "warnings": list(special.get("warnings", [])),
                "trailing": "",
                "hint": None,
            }
            _convert_time_unit(parsed, target)
            data = _build(raw, parsed, unparsed_hint="")
            if note:
                data["warnings"] = sorted_unique(data["warnings"] + [note])
        return data
    parsed = _quantity(raw, cleaned, "time", TIME_UNITS)
    if parsed is not None and target:
        _convert_time_unit(parsed, target)
    return _build(
        raw,
        parsed,
        unparsed_hint="expected text like '12 h', '30 min', '1.5 h' or 'overnight'",
    )


# ---------------------------------------------------------------------------
# yield
# ---------------------------------------------------------------------------
_YIELD_SPECIALS: dict[str, dict[str, Any]] = {
    "quant": {
        "value": 100,
        "operator": "~",
        "unit": UNIT_YIELD_PERCENT,
        "warnings": ["convention_quantitative_as_100"],
    },
    "quantitative": {
        "value": 100,
        "operator": "~",
        "unit": UNIT_YIELD_PERCENT,
        "warnings": ["convention_quantitative_as_100"],
    },
    "trace": {
        "value": None,
        "operator": "~",
        "unit": UNIT_YIELD_PERCENT,
        "warnings": ["trace"],
    },
}

_BASIS_TOKENS = (("isolated", "isolated"), ("nmr", "nmr"), ("crude", "crude"), ("lcms", "lcms"))
_PAREN_TAIL_RE = re.compile(r"^(?P<body>.*?)\((?P<paren>[^()]*)\)\s*$")
_ENGLISH_STEPS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
_CHINESE_STEPS = {
    "\u4e00": 1,
    "\u4e24": 2,
    "\u4e8c": 2,
    "\u4e09": 3,
    "\u56db": 4,
    "\u4e94": 5,
    "\u516d": 6,
    "\u4e03": 7,
    "\u516b": 8,
    "\u4e5d": 9,
    "\u5341": 10,
}
_DIGIT_STEPS_RE = re.compile(r"(?P<num>\d{1,2})\s*(?:steps?|\u6b65)", re.IGNORECASE)
_ENGLISH_STEPS_RE = re.compile(
    r"\b(?P<word>" + "|".join(_ENGLISH_STEPS) + r")\s+steps?\b", re.IGNORECASE
)
_CHINESE_STEPS_RE = re.compile(r"(?P<cn>[\u4e00\u4e24\u4e8c\u4e09\u56db\u4e94\u516d\u4e03\u516b\u4e5d\u5341])\s*\u6b65")


def _steps_from_text(text: str | None) -> int | None:
    """Extract a reported step count from ASCII/Chinese/word annotations."""
    if not text:
        return None
    match = _DIGIT_STEPS_RE.search(text)
    if match:
        return int(match.group("num"))
    match = _CHINESE_STEPS_RE.search(text)
    if match:
        return _CHINESE_STEPS[match.group("cn")]
    match = _ENGLISH_STEPS_RE.search(text)
    if match:
        return _ENGLISH_STEPS[match.group("word").lower()]
    return None


def _yield_scope_hint(text: str, steps: int | None) -> dict[str, Any]:
    if steps is None:
        scope = "not_reported"
    elif steps == 1:
        scope = "single_step"
    else:
        scope = "sequence"
    return {"text": text, "scope": scope, "steps": steps}


def _yield_basis_hint(trailing: str | None) -> str | None:
    if not trailing:
        return None
    lowered = trailing.lower()
    for token, basis in _BASIS_TOKENS:
        if token in lowered:
            return basis
    return None


def parse_yield(raw: str) -> dict[str, Any]:

    raw = _as_text(raw, 'yield')
    stripped = raw.strip()
    if not stripped:
        raise ChemDataError("missing_input", "empty yield text", hint="pass text such as '92%'")
    if _is_not_reported(stripped):
        return _not_reported_data(raw)
    if _is_not_determined(stripped):
        return _not_determined_data(raw)
    cleaned = _clean(stripped)
    special, paren_text, note = _match_special(cleaned, _YIELD_SPECIALS)
    if special is not None:
        data = _special_data(raw, special, note=note)
        steps = _steps_from_text(paren_text or cleaned)
        if steps is not None:
            data["scopeHint"] = _yield_scope_hint(
                f"({paren_text})" if paren_text else cleaned, steps
            )
        return data
    # Peel trailing parentheticals until the numeric body remains.  Full-width
    # "（2 steps）" is translated to ASCII before this loop runs.
    paren_texts: list[str] = []
    body = cleaned
    while True:
        paren_match = _PAREN_TAIL_RE.match(body)
        if paren_match is None:
            break
        paren_texts.append(paren_match.group("paren").strip())
        body = paren_match.group("body").strip()
    scope_hint: dict[str, Any] | None = None
    basis: str | None = None
    unclaimed: list[str] = []
    for text in paren_texts:
        steps = _steps_from_text(text)
        if scope_hint is None and steps is not None:
            scope_hint = _yield_scope_hint(f"({text})", steps)
            continue
        maybe_basis = _yield_basis_hint(text)
        if basis is None and maybe_basis is not None:
            basis = maybe_basis
            continue
        unclaimed.append(text)
    parsed = _quantity(raw, body, "yield", YIELD_UNITS)
    if parsed is None:
        return _build(
            raw,
            None,
            unparsed_hint="expected text like '92%', '78-81%', '<10%', 'quant.', 'trace' or 'NR'",
        )
    trailing = (parsed.get("trailing") or "").strip()
    if scope_hint is None and trailing:
        steps = _steps_from_text(trailing)
        if steps is not None:
            scope_hint = _yield_scope_hint(trailing, steps)
            parsed["trailing"] = ""
            parsed["warnings"] = [
                warning for warning in parsed.get("warnings", []) if warning != "trailing_text"
            ]
    if basis is None:
        basis = _yield_basis_hint(parsed.get("trailing"))
    extra_warnings: list[str] = []
    if scope_hint is not None:
        extra_warnings.append("scope_annotation_ignored_in_value")
    if basis:
        extra_warnings.append("basis_annotation")
    if scope_hint is None and paren_texts:
        extra_warnings.append("parenthetical_ignored")
    data = _build(
        raw,
        parsed,
        unparsed_hint="",
        extra_warnings=extra_warnings,
        scope_hint=scope_hint,
        basis_hint=basis,
    )
    if unclaimed and "unparsedText" not in data:
        data["unparsedText"] = "; ".join(f"({text})" for text in unclaimed)
    value = data["measure"].get("value")
    if isinstance(value, (int, float)) and data["measure"].get("operator") == "=" and value > 100:
        data["warnings"] = sorted_unique(data["warnings"] + ["value_above_100"])
    return data


# ---------------------------------------------------------------------------
# pressure / concentration / equivalents / amount
# ---------------------------------------------------------------------------
def parse_pressure(raw: str) -> dict[str, Any]:

    raw = _as_text(raw, 'pressure')
    stripped = raw.strip()
    if not stripped:
        raise ChemDataError("missing_input", "empty pressure text", hint="pass text such as '1 atm'")
    if _is_not_reported(stripped):
        return _not_reported_data(raw)
    if _is_not_determined(stripped):
        return _not_determined_data(raw)
    cleaned = _clean(stripped)
    parsed = _quantity(raw, cleaned, "pressure", PRESSURE_UNITS)
    return _build(
        raw,
        parsed,
        unparsed_hint="expected text like '1 atm', '2 bar' or '1.5 MPa'; units are kept as reported",
    )


def parse_concentration(raw: str) -> dict[str, Any]:

    raw = _as_text(raw, 'concentration')
    stripped = raw.strip()
    if not stripped:
        raise ChemDataError("missing_input", "empty concentration text", hint="pass text such as '0.05 M'")
    if _is_not_reported(stripped):
        return _not_reported_data(raw)
    if _is_not_determined(stripped):
        return _not_determined_data(raw)
    cleaned = _clean(stripped)
    parsed = _quantity(raw, cleaned, "concentration", CONCENTRATION_UNITS)
    return _build(
        raw,
        parsed,
        unparsed_hint="expected text like '0.05 M', '10 mM' or '0.1 mol/L'; parsed unit is canonical mol/L",
    )


_SPECIES_EQUIV_RE = re.compile(
    r"^(?P<species>.+?)\s+(?P<num>\d+(?:\.\d+)?)\s*"
    r"(?P<unit>(?:equivs?|eqs?|equivalents?)\.?)$",
    re.IGNORECASE,
)


def parse_equivalents(raw: str) -> dict[str, Any]:

    raw = _as_text(raw, 'equivalents')
    stripped = raw.strip()
    if not stripped:
        raise ChemDataError("missing_input", "empty equivalents text", hint="pass text such as '1.2 equiv'")
    if _is_not_reported(stripped):
        return _not_reported_data(raw)
    if _is_not_determined(stripped):
        return _not_determined_data(raw)
    cleaned = _clean(stripped)
    species_match = _SPECIES_EQUIV_RE.match(cleaned)
    if species_match:
        # Workbook cells often glue the species to the amount: "Triethylamine 1.1 eq."
        return {
            "measure": {
                "raw": raw,
                "value": number(float(species_match.group("num"))),
                "operator": "=",
                "unit": UNIT_EQUIVALENTS,
            },
            "warnings": [],
            "parsed": True,
            "species": species_match.group("species").strip(),
        }
    parsed = _quantity(raw, cleaned, "equivalents", EQUIVALENTS_UNITS)
    return _build(
        raw,
        parsed,
        unparsed_hint="expected text like '1.2 equiv' or '2 eq'",
    )


def parse_amount(raw: str) -> dict[str, Any]:

    raw = _as_text(raw, 'amount')
    stripped = raw.strip()
    if not stripped:
        raise ChemDataError("missing_input", "empty amount text", hint="pass text such as '3 mmol'")
    if _is_not_reported(stripped):
        return _not_reported_data(raw)
    if _is_not_determined(stripped):
        return _not_determined_data(raw)
    cleaned = _clean(stripped)
    parsed = _quantity(raw, cleaned, "amount", AMOUNT_UNITS)
    return _build(
        raw,
        parsed,
        unparsed_hint="expected text like '3 mmol', '1.0 g', '250 uL' or '0.5 mol'; mass/volume "
        "units are kept as reported",
    )


# ---------------------------------------------------------------------------
# scan-text: enumerate candidate condition expressions with source offsets
# ---------------------------------------------------------------------------
# Scanning is deliberately type-local: it finds quantity expressions and reports
# their character offsets, but never decides which experiment/entry owns them.
# The patterns accept the Unicode spellings that occur in real SI text (en/em
# dashes, the minus sign, full-width percent/parentheses) so the returned `raw`
# slices are byte-identical to the input.
_SCAN_NUM = r"[-\u2212+]?\d+(?:\.\d+)?"
_SCAN_RANGE_SEP = r"[-\u2013\u2014]"
_SCAN_QUALIFIER = r"(?:(?:about|approx\.?|approximately|ca\.?|~|\u2248)\s*)?"
_SCAN_OP = r"(?:<=|>=|<|>|~|\u2248)?\s*"
# A quantity may not start inside a chemical token ("dihydro-2H", "1H-imidazol",
# "eluent-100%"): a preceding letter/digit/hyphen disqualifies the match.
_SCAN_START = r"(?<![A-Za-z0-9\-])"
_SCAN_TEMP_UNIT = (
    r"(?:\u00b0\s*[CF]|\u2103|degrees?\s*(?:Celsius|Fahrenheit|[CF])\b"
    r"|deg\.?\s*[CF]\b|Celsius\b|Fahrenheit\b|kelvin\b|\bK\b)"
)
# Bare h/d/s are case-sensitive lowercase: "1H-imidazol", "-2H", "1S,3S" are
# chemical locants/stereo labels, never durations.
_SCAN_TIME_UNIT = (
    r"(?:(?i:hours?|hrs?|minutes?|mins?|days?|seconds?|secs?)|(?-i:h|d|s))\b"
)
_SCAN_YIELD_UNIT = r"(?:%|\uff05|percent\b|pct\b)"
# percentages that describe eluent/reagent composition rather than a yield
_SCAN_YIELD_NOT_COMPOSITION = (
    r"(?!\s+(?:to\s+\d|TFA\b|AcOH\b|EtOAc\b|DCM\b|MeOH\b|EtOH\b|THF\b|ACN\b"
    r"|H2O\b|HCl\b|NaOH\b|NH3\b))"
)
_SCAN_YIELD_SUFFIX = (
    r"(?:\s*(?:[（(][^()（）]{0,40}?(?:steps?|步)[^()（）]{0,20}?[)）]"
    r"|(?:over|in|throughout)\s+(?:\d+|one|two|three|four|five|six)\s+steps?))?"
)
_SCAN_YIELD_BASIS = r"(?:\s+(?:isolated|of\s+theory|crude|by\s+NMR|NMR|by\s+LC-?MS|LC-?MS))?"
_SCAN_PRESSURE_UNIT = r"(?:atm|mbar|mmHg|hPa|kPa|MPa|psi|torr|bar|Pa)\b"
_SCAN_CONC_UNIT = r"(?:mol/L|mol/l|M|mM|\u00b5M|\u03bcM|uM|nM)\b"
_SCAN_EQ_UNIT = r"(?:equivs?|equivalents?|eqs?|eq)(?![A-Za-z])\.?"
_SCAN_AMOUNT_UNIT = (
    r"(?:mmol|\u00b5mol|\u03bcmol|umol|nmol|mol|kg|mg|\u00b5g|\u03bcg|ug|g"
    r"|mL|ml|\u00b5L|\u03bcL|uL|L)\b"
)


def _scan_quantity(unit_pattern: str, flags: int = 0) -> re.Pattern[str]:
    """Quantity expression: optional qualifier/operator, point or range, unit."""
    return re.compile(
        _SCAN_START
        + _SCAN_QUALIFIER
        + _SCAN_OP
        + _SCAN_NUM
        + r"(?:\s*"
        + _SCAN_RANGE_SEP
        + r"\s*"
        + _SCAN_NUM
        + r")?"
        + r"\s*"
        + unit_pattern,
        flags,
    )


_SCAN_TEMP_SPECIAL = re.compile(
    r"(?:(?:heated\s+under|heated\s+at|under|at(?:\s+the)?)\s+)?"
    r"(?:\bRT\b|room\s+temperature|ambient(?:\s+temperature)?|\bice\s+bath|reflux\b)",
    re.IGNORECASE,
)
_SCAN_TIME_SPECIAL = re.compile(r"\bovernight\b|\bo\.n\.|\bo/n\b", re.IGNORECASE)
_SCAN_YIELD_SPECIAL = re.compile(
    r"\bquant(?:itative)?\.?"
    r"|\btrace\b"
    r"|\bn\.[rdp]\.?(?![A-Za-z])"
    r"|\bnot\s+reported\b",
    re.IGNORECASE,
)

# Order matters only for exact ties: longer matches win during overlap
# resolution, and numeric quantity patterns are listed before special tokens.
_SCAN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("yield", re.compile(
        _SCAN_START + _SCAN_QUALIFIER + _SCAN_OP + _SCAN_NUM
        + r"(?:\s*" + _SCAN_RANGE_SEP + r"\s*" + _SCAN_NUM + r")?"
        + r"\s*" + _SCAN_YIELD_UNIT + _SCAN_YIELD_NOT_COMPOSITION
        + _SCAN_YIELD_SUFFIX + _SCAN_YIELD_BASIS,
        re.IGNORECASE,
    )),
    ("temperature", _scan_quantity(_SCAN_TEMP_UNIT, re.IGNORECASE)),
    ("time", _scan_quantity(_SCAN_TIME_UNIT, re.IGNORECASE)),
    ("pressure", _scan_quantity(_SCAN_PRESSURE_UNIT, re.IGNORECASE)),
    ("concentration", re.compile(
        _SCAN_START + _SCAN_QUALIFIER + _SCAN_OP + _SCAN_NUM
        + r"(?:\s*" + _SCAN_RANGE_SEP + r"\s*" + _SCAN_NUM + r")?"
        + r"\s*" + _SCAN_CONC_UNIT,
    )),
    ("equivalents", _scan_quantity(_SCAN_EQ_UNIT, re.IGNORECASE)),
    ("amount", _scan_quantity(_SCAN_AMOUNT_UNIT)),
    ("temperature", _SCAN_TEMP_SPECIAL),
    ("time", _SCAN_TIME_SPECIAL),
    ("yield", _SCAN_YIELD_SPECIAL),
)

_SCAN_CONTEXT_CHARS = 60
_SCAN_TEMP_PREPOSITION = re.compile(
    r"^(?:heated\s+under|heated\s+at|under|at(?:\s+the)?)\s+", re.IGNORECASE
)


def _candidate_context(text: str, start: int, end: int) -> str:
    left = max(0, start - _SCAN_CONTEXT_CHARS)
    right = min(len(text), end + _SCAN_CONTEXT_CHARS)
    return text[left:right]


def scan_text(text: str) -> dict[str, Any]:
    """Enumerate every temperature/time/... candidate in ``text``.

    The result carries source character offsets into the exact input string and
    a context window for each candidate.  No experiment/entry attribution is
    inferred: the same expression may occur many times and every occurrence is
    returned.  Overlapping duplicates are resolved left-to-right, longest match
    first, so a range such as ``78-81%`` is one candidate, not two.
    """
    if not isinstance(text, str):
        raise ChemDataError(
            "missing_input",
            "scan-text expects a text string",
            hint='example: python normalize.py scan-text "stirred at 80 \\u00b0C for 5 h, 92%" --json',
        )
    if not text.strip():
        raise ChemDataError(
            "missing_input",
            "empty scan-text input",
            hint="pass the reported text (prose, table row or cell) to scan",
        )
    matches: list[tuple[int, int, str, str]] = []
    for candidate_type, pattern in _SCAN_PATTERNS:
        for match in pattern.finditer(text):
            raw = match.group(0)
            if not raw.strip():
                continue
            start, end = match.start(), match.end()
            leading = len(raw) - len(raw.lstrip())
            trailing = len(raw) - len(raw.rstrip())
            start += leading
            end -= trailing
            raw = raw.strip()
            if candidate_type == "temperature":
                preposition = _SCAN_TEMP_PREPOSITION.match(raw)
                if preposition is not None:
                    start += preposition.end()
                    raw = raw[preposition.end():]
            matches.append((start, end, candidate_type, raw))
    # Deterministic resolution: earlier start first, then longer match first.
    matches.sort(key=lambda item: (item[0], -(item[1] - item[0]), item[2]))
    candidates: list[dict[str, Any]] = []
    last_end = -1
    for start, end, candidate_type, raw in matches:
        if start < last_end:
            continue
        candidate = {
            "candidateId": f"c{len(candidates) + 1}",
            "type": candidate_type,
            "raw": raw,
            "start": start,
            "end": end,
            "context": _candidate_context(text, start, end),
        }
        if candidate_type == "yield" and pattern_is_status(raw):
            candidate["note"] = "status_token_is_yield_context_by_convention"
        candidates.append(candidate)
        last_end = end
    counts: dict[str, int] = {}
    for candidate in candidates:
        counts[candidate["type"]] = counts.get(candidate["type"], 0) + 1
    return {
        "textLength": len(text),
        "textSha256": sha256_bytes(text.encode("utf-8")),
        "total": len(candidates),
        "counts": dict(sorted(counts.items())),
        "candidates": candidates,
        "attribution": "none: scan-text never assigns a candidate to an experiment or field slot",
    }


def pattern_is_status(raw: str) -> bool:
    """True when a yield candidate is a status token (quant./trace/n.r./n.d.)."""
    return _SCAN_YIELD_SPECIAL.fullmatch(raw.strip()) is not None


# ---------------------------------------------------------------------------
# batch: normalize candidate objects without losing qualifiers or scope
# ---------------------------------------------------------------------------
_BATCH_PARSERS: dict[str, Callable[[str], dict[str, Any]]] = {
    "temperature": parse_temperature,
    "time": parse_time,
    "yield": parse_yield,
    "pressure": parse_pressure,
    "concentration": parse_concentration,
    "equivalents": parse_equivalents,
    "amount": parse_amount,
}

# The only peeling batch performs: a temperature token may be introduced by a
# preposition ("under reflux", "at room temperature").  Peeling is recorded in
# `peeledPrefix` and never changes or drops the reported words.
_BATCH_TEMPERATURE_PEEL = re.compile(
    r"^(?P<prefix>(?:heated\s+under|heated\s+at|under|at(?:\s+the)?)\s+)"
    r"(?P<rest>reflux|room\s+temperature|ambient(?:\s+temperature)?|ice\s+bath)$",
    re.IGNORECASE,
)


def _batch_parse_one(candidate_type: str, raw: str) -> dict[str, Any]:
    parser = _BATCH_PARSERS[candidate_type]
    data = parser(raw)
    if data.get("parsed") is False and candidate_type == "temperature":
        peeled = _BATCH_TEMPERATURE_PEEL.match(raw.strip())
        if peeled is not None:
            data = parser(peeled.group("rest"))
            data["warnings"] = sorted_unique(list(data.get("warnings") or []) + ["prefix_peeled"])
            data["peeledPrefix"] = peeled.group("prefix")
    return data


def batch_normalize(payload: str) -> dict[str, Any]:
    """Normalize a JSON batch of candidates (scan-text output or hand-written).

    Every candidate keeps its identity fields (`candidateId`, `type`, `raw`,
    `start`, `end`, `context`).  Parsing is the same strict grammar the single
    measures use, so qualifiers are preserved: ``<10%`` stays operator ``<``,
    ``78-81%`` stays ``range``, ``54% (2 steps)`` keeps ``scopeHint``,
    ``n.r.`` stays ``not_reported`` (never 0) and ``about 25 C`` keeps the
    approximate operator (never ``not_reported``).  Per-candidate failures use
    the closed error-code set and do not abort the batch.
    """
    try:
        document = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise ChemDataError(
            "missing_input",
            f"batch candidates are not valid JSON: {exc}",
            hint='pass a JSON list or {"candidates": [...]}; example: normalize.py batch --file candidates.json --json',
        ) from exc
    if isinstance(document, dict) and "candidates" in document:
        items = document["candidates"]
    elif isinstance(document, list):
        items = document
    elif isinstance(document, dict) and "type" in document and "raw" in document:
        items = [document]
    else:
        raise ChemDataError(
            "missing_input",
            "batch input must be a candidate list, a single candidate object or {candidates: [...]}",
            hint="scan-text returns {candidates: [...]}, which batch accepts unchanged",
        )
    if not isinstance(items, list) or not items:
        raise ChemDataError(
            "missing_input",
            "batch candidates list is empty",
            hint="scan text first (scan-text) or pass at least one candidate",
        )

    results: list[dict[str, Any]] = []
    summary: dict[str, Any] = {
        "total": len(items),
        "parsed": 0,
        "unparsed": 0,
        "errors": 0,
        "byType": {},
    }
    for index, item in enumerate(items, start=1):
        candidate_id = None
        if isinstance(item, dict):
            raw_id = item.get("candidateId")
            candidate_id = str(raw_id) if raw_id not in (None, "") else None
        candidate_id = candidate_id or f"c{index}"
        result: dict[str, Any] = {"candidateId": candidate_id}
        if isinstance(item, dict):
            for key in ("type", "raw", "start", "end", "context"):
                if key in item:
                    result[key] = item[key]
        if not isinstance(item, dict):
            result.update({"ok": False, "error": {"code": "missing_input",
                                                  "message": f"candidate {candidate_id} is not an object"}})
            results.append(result)
            summary["errors"] += 1
            continue
        candidate_type = str(item.get("type") or "").strip().lower()
        raw = item.get("raw")
        type_key = candidate_type or "unknown"
        type_summary = summary["byType"].setdefault(
            type_key, {"total": 0, "parsed": 0, "unparsed": 0, "errors": 0}
        )
        type_summary["total"] += 1
        if candidate_type not in _BATCH_PARSERS:
            error = ChemDataError(
                "missing_input",
                f"unknown candidate type {item.get('type')!r} for {candidate_id}",
                hint="supported types: " + ", ".join(sorted(_BATCH_PARSERS)),
            )
            result.update({"ok": False, "error": error.to_dict()})
            type_summary["errors"] += 1
            summary["errors"] += 1
            results.append(result)
            continue
        if not isinstance(raw, str) or not raw.strip():
            error = ChemDataError(
                "missing_input",
                f"candidate {candidate_id} has no 'raw' text",
                hint="candidates must carry the verbatim reported string in 'raw'",
            )
            result.update({"ok": False, "error": error.to_dict()})
            type_summary["errors"] += 1
            summary["errors"] += 1
            results.append(result)
            continue
        try:
            data = _batch_parse_one(candidate_type, raw)
        except ChemDataError as exc:
            result.update({"ok": False, "error": exc.to_dict()})
            type_summary["errors"] += 1
            summary["errors"] += 1
            results.append(result)
            continue
        result.update({"ok": True, **data})
        if data.get("parsed"):
            summary["parsed"] += 1
            type_summary["parsed"] += 1
        else:
            summary["unparsed"] += 1
            type_summary["unparsed"] += 1
        results.append(result)
    return {
        "candidates": results,
        "summary": summary,
        "invariants": [
            "measure.raw is byte-identical to candidate.raw",
            "operator/range/scope/qualifier fields come from the strict grammar, never re-derived",
            "not_reported keeps value null (never 0); approximate tokens keep operator '~'",
            "unparsed candidates keep only measure.raw plus warnings, never a guessed value",
        ],
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
_HANDLERS: dict[str, Callable[[str, dict[str, Any]], dict[str, Any]]] = {
    "temperature": lambda raw, opts: parse_temperature(raw),
    "time": lambda raw, opts: parse_time(raw, opts.get("--to-unit")),
    "yield": lambda raw, opts: parse_yield(raw),
    "pressure": lambda raw, opts: parse_pressure(raw),
    "concentration": lambda raw, opts: parse_concentration(raw),
    "equivalents": lambda raw, opts: parse_equivalents(raw),
    "amount": lambda raw, opts: parse_amount(raw),
}


def _read_scan_input(positionals: list[str], options: dict[str, Any], *, command: str) -> str:
    """Text input for scan-text/batch: --file wins, else the positional text."""
    path = options.get("--file")
    if path:
        return read_text(path, what=f"{command} input file")
    return " ".join(positionals[1:])


def dispatch(argv: list[str]) -> tuple[str, dict[str, Any]]:
    positionals, options = parse_argv(
        argv, value_flags={"--to-unit", "--file"}, bool_flags={"--json"}
    )
    if not positionals:
        raise ChemDataError(
            "missing_input",
            "missing normalize subcommand",
            hint="subcommands: "
            + ", ".join(SUBCOMMANDS)
            + "; example: python normalize.py yield \"92%\" --json",
        )
    command = positionals[0].lower()
    if command == "scan-text":
        text = _read_scan_input(positionals, options, command=command)
        if not text.strip():
            raise ChemDataError(
                "missing_input",
                "missing scan-text input",
                hint='example: python normalize.py scan-text "stirred at 80 \\u00b0C for 5 h" --json',
            )
        return command, scan_text(text)
    if command == "batch":
        payload = _read_scan_input(positionals, options, command=command)
        if not payload.strip():
            raise ChemDataError(
                "missing_input",
                "missing batch candidates",
                hint="example: python normalize.py batch --file candidates.json --json",
            )
        return command, batch_normalize(payload)
    if command not in _HANDLERS:
        raise ChemDataError(
            "missing_input",
            f"unknown normalize subcommand {command!r}",
            hint="subcommands: " + ", ".join(SUBCOMMANDS),
        )
    raw = " ".join(positionals[1:])
    if not raw.strip():
        raise ChemDataError(
            "missing_input",
            f"missing {command} text",
            hint="example: python normalize.py yield \"92%\" --json",
        )
    return command, _HANDLERS[command](raw, options)


def main_cli(argv: list[str] | None = None) -> int:
    return main(TOOL, dispatch, argv)


if __name__ == "__main__":
    raise SystemExit(main_cli())
