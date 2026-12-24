"""Shared main-text condition parser (P2-1: one solvent table for every extractor).

Both ``extract._condition_guess`` (heuristic) and ``auto_extract._conditions``
(legacy-auto) used to carry their own regex + solvent list with different members
and no canonicalisation.  This module is the single implementation: aliases map
to one canonical solvent name so the ledger stores ``CH2Cl2`` whether the prose
said "DCM" or "dichloromethane".

P0 hardening (task-8)
---------------------
* Melting/boiling-point values ("m.p.: 85-87 °C", "b.p. 120 °C") are
  characterisation data, never reaction conditions.  They are masked before
  temperature extraction, and a range hyphen such as ``85-87`` can no longer be
  read as the sign of ``-87 °C``.
* Hydrogen locants from IUPAC names (``1H-chromeno``, ``3H-chromeno``,
  ``2H-pyran``) and NMR labels (``1H NMR``, ``13C{1H} NMR``) are not times.
  A bare hour unit only matches lower-case ``h`` (or ``hr(s)``/``hour(s)``), and
  a unit may not be glued to a following dash or letter.
* Numeric time/temperature values must be inside chemically plausible bounds.
  Values outside them are left ``None`` (never clamped or guessed).
* :func:`is_characterization_text` recognises m.p./b.p./NMR/HRMS/IR blocks so
  that ``auto_extract`` never hands such a snippet to :func:`parse_conditions`.

The parser stays deliberately conservative: if a value is not explicit and
well-formed, it is left ``None`` rather than guessed.
"""
from __future__ import annotations

import re
from typing import Any

#: token (case-insensitive, word-bounded) -> canonical solvent name.
SOLVENT_ALIASES: tuple[tuple[str, str], ...] = (
    ("CH2Cl2", "CH2Cl2"), ("dichloromethane", "CH2Cl2"), ("DCM", "CH2Cl2"),
    ("CHCl3", "CHCl3"), ("chloroform", "CHCl3"),
    ("toluene", "toluene"), ("THF", "THF"), ("tetrahydrofuran", "THF"),
    ("EtOAc", "EtOAc"), ("ethyl acetate", "EtOAc"), ("MeOAc", "MeOAc"),
    ("MeOH", "MeOH"), ("methanol", "MeOH"), ("EtOH", "EtOH"), ("ethanol", "EtOH"),
    ("DMF", "DMF"), ("DMSO", "DMSO"), ("MeCN", "MeCN"), ("CH3CN", "MeCN"), ("acetonitrile", "MeCN"),
    ("Et2O", "Et2O"), ("dioxane", "dioxane"), ("acetone", "acetone"),
)

#: Numeric sanity bounds: outside these ranges a value is treated as an OCR /
#: table artefact and left unset rather than clamped or guessed.
MIN_TEMPERATURE_C = -200.0
MAX_TEMPERATURE_C = 600.0
MIN_TIME_H = 1.0 / 60.0      # one minute
MAX_TIME_H = 24.0 * 7.0      # one week

# Unicode hyphens (U+2010..U+2015), the mathematical minus (U+2212), and ASCII "-".
_DASH = r"\-\u2010-\u2015\u2212"
_NUM = r"[-\u2010-\u2015\u2212]?\d+(?:\.\d+)?"
_TEMP_UNIT = r"(?:°\s*C|℃|oC)"
_TIME_UNIT = r"(?:h|hrs?|hours?|mins?|minutes?)"

#: Temperature token.  The lookbehind is what stops "85-87 °C" being read as
#: "-87 °C": a sign/number may only start at a real token boundary, never after
#: a digit or a dash.  A range with spaces around the dash is masked separately.
TEMP_RE = re.compile(rf"(?<![\w.{_DASH}])({_NUM})\s*{_TEMP_UNIT}", flags=re.IGNORECASE)

#: Hour/minute token.  Bare "h" is case-sensitive (lower-case only) so IUPAC
#: hydrogen locants (1H/3H/2H) and "1H NMR" cannot match; the trailing lookahead
#: rejects a unit glued to a dash/letter (e.g. "1H-chromeno") and an NMR label.
TIME_RE = re.compile(
    rf"(?<![\w.{_DASH}])(\d+(?:\.\d+)?)\s*(h|(?i:hrs?|hours?)|(?i:mins?|minutes?))"
    rf"(?![\w{_DASH}])"
    r"(?!(?i:\s*(?:NMR|n\.?\s?m\.?\s?r\.?|nuclear\s+magnetic)))"
)

# Ranges: masked before extraction so "85-87 °C" / "2-3 h" never leak an endpoint.
_TEMP_RANGE_RE = re.compile(
    rf"(?<![\w.]){_NUM}\s*(?:[{_DASH}]|to\b)\s*{_NUM}\s*{_TEMP_UNIT}", flags=re.IGNORECASE)
_TIME_RANGE_RE = re.compile(
    rf"(?<![\w.]){_NUM}\s*(?:[{_DASH}]|to\b)\s*{_NUM}\s*{_TIME_UNIT}\b", flags=re.IGNORECASE)

# m.p./b.p. values (single point or range) are physical data, not reaction temperature.
_PHYSICAL_POINT_RE = re.compile(
    r"\b(?:m\.?\s?p|b\.?\s?p|melting\s+point|boiling\s+point)\b\s*\.?\s*(?:[:=]\s*)?"
    rf"(?:[<>≤≥~≈]=?\s*)?(?:{_NUM}\s*(?:[{_DASH}]|to\b)\s*)?{_NUM}\s*{_TEMP_UNIT}", flags=re.IGNORECASE)

#: Characterisation data markers: m.p./b.p., NMR, HRMS/LRMS/m/z, elemental
#: analysis, IR and optical rotation.  A plain IUPAC name with hydrogen locants
#: (1H-chromeno) is NOT flagged here; TIME_RE rejects those locants directly.
CHARACTERIZATION_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:m\.?\s?p|b\.?\s?p|melting\s+point|boiling\s+point)\b"
    r"|\bNMR\b|\bn\.?\s?m\.?\s?r\.?\b|\bnuclear\s+magnetic\s+resonance\b"
    r"|\bHRMS\b|\bLRMS\b|\b(?:ESI|APCI|EI|FAB|MALDI|LC|GC)\s*[-–—]?\s*MS\b"
    r"|\bMS\s*\(\s*(?:ESI|APCI|EI|FAB|MALDI|LC|GC)\b"
    r"|\bm/z\b|\[M\s*[+-]?\s*H?\s*\]"
    r"|\bcalcd\b|\bcalc\.\s+for\b|\bAnal\.\s*(?:Calcd|Found)\b|\belemental\s+analysis\b"
    r"|\bFT\s*[-–—]?\s*IR\b|\bIR\s*\(|\bATR\s*[-–—]?\s*IR\b"
    r"|\[[α\u03b1]\]\s*[Dd]?\b|optical\s+rotation|specific\s+rotation"
    r"|\bRf\s*[=:.]\s*0?\.\d+"
    r"|\b(?:spectral|spectroscopic|characterization)\s+data\b"
    r")"
)


def empty_conditions() -> dict[str, Any]:
    """Canonical V1.1 condition scaffold with every field unset."""
    return {"solvent": None, "temperature_c": None, "time_h": None,
            "reagents": [], "atmosphere": None, "scale_mmol": None, "notes": None}


def is_characterization_text(text: str | None) -> bool:
    """Return True when *text* looks like a characterisation block.

    m.p./b.p./NMR/HRMS/IR data describe the product, not the reaction
    conditions.  ``auto_extract._conditions`` uses this as a hard guard and
    returns :func:`empty_conditions` without calling :func:`parse_conditions`.
    A plain IUPAC product name is not flagged here (hydrogen locants such as
    ``1H-chromeno`` are handled by ``TIME_RE`` itself).
    """
    if not text:
        return False
    return bool(CHARACTERIZATION_RE.search(str(text)))


def _mask(pattern: re.Pattern[str], text: str) -> str:
    """Replace every match with spaces, preserving string length/positions."""
    return pattern.sub(lambda m: " " * len(m.group(0)), text)


def _normalise_minus(raw: str) -> str:
    return (raw.replace("\u2212", "-").replace("\u2010", "-").replace("\u2011", "-")
            .replace("\u2012", "-").replace("\u2013", "-").replace("\u2014", "-"))


def _parse_temperature(scan: str) -> float | None:
    for match in TEMP_RE.finditer(scan):
        try:
            value = float(_normalise_minus(match.group(1)))
        except ValueError:
            continue
        if MIN_TEMPERATURE_C <= value <= MAX_TEMPERATURE_C:
            return value
    return None


def _parse_time(scan: str) -> int | float | None:
    for match in TIME_RE.finditer(scan):
        try:
            value = float(match.group(1))
        except ValueError:
            continue
        unit = match.group(2).casefold()
        time_h = value / 60.0 if unit.startswith("min") else value
        if not (MIN_TIME_H <= time_h <= MAX_TIME_H):
            continue
        return int(time_h) if float(time_h).is_integer() else time_h
    return None


def parse_conditions(text: str) -> dict[str, Any]:
    """Solvent (canonical), temperature_c, time_h and the empty V1.1 condition scaffold.

    Characterisation values are masked first (m.p./b.p. values, temperature
    ranges and time ranges), then only boundary-safe, in-range tokens are read.
    For a characterisation block with no surviving numeric temperature/time,
    the whole scaffold is returned so incidental solvent labels (e.g. DMSO-d6
    in an NMR line) cannot leak into reaction conditions.
    """
    low = text.casefold()
    solvent = next((name for token, name in SOLVENT_ALIASES if re.search(r"\b" + re.escape(token.casefold()) + r"\b", low)), None)
    scan = _mask(_PHYSICAL_POINT_RE, text)
    scan = _mask(_TEMP_RANGE_RE, scan)
    scan = _mask(_TIME_RANGE_RE, scan)
    temperature_c = _parse_temperature(scan)
    time_h = _parse_time(scan)
    if temperature_c is None and time_h is None and is_characterization_text(text):
        return empty_conditions()
    result = empty_conditions()
    result.update({"solvent": solvent, "temperature_c": temperature_c, "time_h": time_h})
    return result
