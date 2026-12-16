"""P1-6 / P2-1 cross-platform parsing parity.

One yield ledger for three parsers (Python validate.normalize_yield, the frontend
fields.js normalizeYield, and the frozen legacy engine's parse_yield) and ONE
shared condition/solvent parser for both extractors.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from chemex import auto_extract, conditions, extract, legacy, validate

STATIC_JS = Path(__file__).resolve().parents[1] / "static" / "js"
_DSH_NODE = Path(os.path.expanduser("~")) / ".dsh" / "dsh-runtimes" / "dsh-primary-runtime" / "dependencies" / "node" / "bin" / "node.exe"


def _node() -> str | None:
    env = os.environ.get("CHEMEX_NODE")
    if env:
        return env
    found = shutil.which("node")
    if found:
        return found
    return str(_DSH_NODE) if _DSH_NODE.is_file() else None


def _frontend_yields(raws: list[str]) -> list[dict]:
    node = _node()
    if node is None:
        pytest.skip("node not available (set CHEMEX_NODE)")
    script = ("import {normalizeYield as n} from './fields.js';"
              "const raws = JSON.parse(process.argv[1]);"
              "console.log(JSON.stringify(raws.map(r => n(r))));")
    proc = subprocess.run([node, "--input-type=module", "-e", script, json.dumps(raws)],
                          cwd=str(STATIC_JS), capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _legacy_measure(raw: str) -> dict:
    try:
        data = legacy.scripts().normalize.parse_yield(raw)
    except Exception:                                      # legacy raises on some inputs
        return {"parsed": False}
    m = data.get("measure") or {}
    rng = m.get("range") or {}
    return {"parsed": bool(data.get("parsed")), "value": m.get("value"), "operator": m.get("operator"),
            "lower": rng.get("min"), "upper": rng.get("max"), "warnings": sorted(data.get("warnings") or [])}


# raw, outcome, value, lower, upper  — the unified V1.1 ledger
PARITY_TABLE = [
    ("85%", "product", 85, 85, 85),
    ("0%", "zero_yield", 0, 0, 0),
    ("78-81%", "product", None, 78, 81),
    ("<10%", "below_limit", None, None, 10),
    ("≤ 5%", "below_limit", None, None, 5),
    (">95%", "product", None, 95, None),
    ("quant.", "product", 100, 100, 100),          # legacy convention adopted on both new parsers
    ("quantitative", "product", 100, 100, 100),
    ("trace", "trace", None, None, None),
    ("NR", "no_reaction", None, None, None),
    ("no reaction", "no_reaction", None, None, None),   # V1.1 outcome; legacy has no such status
    ("not reported", "not_reported", None, None, None),
    ("n.d.", "not_reported", None, None, None),
    ("", "not_reported", None, None, None),
]


@pytest.mark.parametrize("raw,outcome,value,lower,upper", PARITY_TABLE)
def test_python_yield_ledger_matches_contract(raw, outcome, value, lower, upper):
    y = validate.normalize_yield(raw)
    assert (y["outcome"], y["yield_value"], y["yield_lower"], y["yield_upper"]) == (outcome, value, lower, upper)


def test_python_and_frontend_yield_parsers_are_identical():
    raws = [row[0] for row in PARITY_TABLE]
    front = _frontend_yields(raws)
    for (raw, outcome, value, lower, upper), f in zip(PARITY_TABLE, front):
        py = validate.normalize_yield(raw)
        assert (f["outcome"], f["yield_value"], f["yield_lower"], f["yield_upper"]) == (outcome, value, lower, upper), (raw, f)
        assert f["yield_raw"] == py["yield_raw"] and sorted(f["warnings"]) == sorted(py["warnings"]), raw


def test_python_matches_legacy_engine_where_legacy_has_a_measure():
    """Legacy parity: same numeric measure for every input the frozen engine parses;
    'quant.' carries the same convention warning; 'no reaction' is a V1.1 extension."""
    for raw, outcome, value, lower, upper in PARITY_TABLE:
        leg = _legacy_measure(raw)
        py = validate.normalize_yield(raw)
        if raw in ("no reaction", "NR", "", "not reported", "n.d.") or raw.startswith("≤"):
            continue                                     # legacy: not-reported/unparsed, and no ≤ operator
        if leg["parsed"]:
            if leg["operator"] == "range":
                assert (leg["lower"], leg["upper"]) == (lower, upper), raw
            elif leg["operator"] in ("<", "≤"):
                assert leg["value"] == upper, raw
            elif leg["operator"] == ">":
                assert leg["value"] == lower, raw
            else:
                assert leg["value"] == value, raw
        if raw in ("quant.", "quantitative"):
            assert "convention_quantitative_as_100" in leg["warnings"] and "convention_quantitative_as_100" in py["warnings"], raw
        if raw.startswith("ca."):
            assert "approximate_value" in leg["warnings"] and "approximate_value" in py["warnings"], raw


def test_approximate_prefix_is_flagged_like_legacy():
    assert "approximate_value" in validate.normalize_yield("ca. 90%")["warnings"]
    assert "approximate_value" in validate.normalize_yield("~75%")["warnings"]
    assert "approximate_value" not in validate.normalize_yield("75%")["warnings"]


def test_condition_parser_is_shared_and_canonicalises_solvents():
    prose = "The nitrone was stirred in DCM at 0 °C for 45 min, then warmed to reflux in dichloromethane."
    assert extract._condition_guess(prose) == auto_extract._conditions(prose)
    parsed = conditions.parse_conditions(prose)
    assert parsed["solvent"] == "CH2Cl2" and parsed["temperature_c"] == 0.0 and parsed["time_h"] == 0.75
    assert conditions.parse_conditions("in chloroform at 25 oC")["solvent"] == "CHCl3"
    assert conditions.parse_conditions("in acetonitrile")["solvent"] == "MeCN"
    assert conditions.parse_conditions("in unknown solvent")["solvent"] is None
    assert conditions.parse_conditions("reflux for 12 h")["time_h"] == 12 and conditions.parse_conditions("reflux for 12 h")["temperature_c"] is None
    # word-bounded: a solvent token inside a larger word must not match
    assert conditions.parse_conditions("the THF-containing")["solvent"] == "THF"   # hyphen is a boundary
    assert conditions.parse_conditions("method")["solvent"] is None                  # 'MeOH' never matches inside 'method'
