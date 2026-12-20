"""chemex.hrms -- standalone HRMS / low-resolution MS parsing and exact-mass verification.

Purpose
-------
Turn free-text HRMS / ESI-MS blocks from main or supporting-information PDF text
(e.g. "HRMS (ESI) m/z: [M + H]+ calcd for C21H21O4N2 365.1496; found: 365.1488.")
into structured, evidence-anchored records and verify those records against a
candidate product SMILES.

This module is deliberately standalone: it only imports the standard library and
RDKit, and it does not read or write the ChemEx database, caches or any other
module state.  All returned objects are plain JSON-serialisable dicts/lists.

Public API (stable)
-------------------
    parse_hrms_records(text, *, page=None, bbox=None, doc_id=None, paper_id=None,
                       source_locator=None, include_missing=False,
                       tolerance_da=0.005, tolerance_ppm=5.0,
                       tolerance_mode="any", smiles=None)
        -> list[dict]   one record per HRMS or low-resolution MS clause.

    verify_hrms(smiles, records_or_text, *, tolerance_da=0.005,
                tolerance_ppm=5.0, tolerance_mode="any",
                electron_corrected=False, page=None, bbox=None, doc_id=None,
                paper_id=None, source_locator=None)
        -> dict         candidate-level result with 'status', the matched /
                        best record fields copied to the top level, and the
                        per-record 'records' list.

    extract_hrms_blocks(text, *, page=None, bbox=None, doc_id=None,
                        paper_id=None, source_locator=None, ...)
        -> list[dict]   paragraph/compound-level blocks (each with its records,
                        paragraph span, context text and a heuristic label).

    parse_hrms_layout(layout, *, doc_id=None, paper_id=None, ...)
        -> list[dict]   the same records extracted from a ChemEx layout.json
                        (or path).  Joins blocks that split one HRMS clause
                        across lines and sets page + union bbox from the layout.

    formula_and_exact_mass(smiles)
        -> dict         neutral formula / monoisotopic mass from a SMILES.

    summarize_hrms_status(records)
        -> str          aggregate status class from already parsed records.

Status vocabulary (exactly four values)
---------------------------------------
    HRMS_MATCH          high-resolution evidence agrees with the SMILES-derived
                        ion m/z (and with the reported formula if one is given).
    HRMS_MISMATCH       high-resolution evidence exists but disagrees with the
                        candidate (wrong mass / formula / unusable adduct...).
    LOW_RES_MS_ONLY     only nominal, low-resolution MS evidence (e.g.
                        "ESI-MS (m/z): 282 [M+H]+"); never promoted to HRMS.
    MS_MISSING          no MS evidence was found at all.

Mass convention (documented, do not silently change)
----------------------------------------------------
'neutral_exact_mass' is the sum of neutral-atom monoisotopic masses
(CIAAW/NIST) for the neutral formula computed by RDKit from the SMILES.
Adduct shifts are atom-sum shifts (e.g. [M+H]+ adds one neutral H atom,
[M+Na]+ adds one Na atom, [M-H]- removes one H atom).  By default the electron
mass is IGNORED ('electron_corrected=False'): this is the usual organic-chemistry
neutral-atom-sum convention and differs from the physically exact ion m/z by
at most ~0.00055 Da for singly charged ions (well inside the default 5 ppm /
0.005 Da tolerance).  Pass 'electron_corrected=True' to subtract z*me for a
z-fold positive ion (add for negative ions); this reproduces the ion masses
printed by most modern HRMS instruments.

Tolerance
---------
A delta passes when abs(delta_da) <= tolerance_da OR abs(delta_ppm) <=
tolerance_ppm ('tolerance_mode="any"', default).  Use tolerance_mode="all" to
require both.  Both delta_da (found - expected) and calcd_delta_da (reported
calcd - expected) are returned.

Evidence fields
---------------
Every record carries 'raw_text' (whitespace-normalised HRMS clause),
'source_text' (exact original substring), 'span' (char offsets in the text
passed in), 'page', 'bbox', 'doc_id', 'paper_id', 'source_locator' and an
'evidence' dict with the same quote/location fields.  Values supplied by the
caller are propagated unchanged.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

__all__ = [
    "STATUS_HRMS_MATCH",
    "STATUS_HRMS_MISMATCH",
    "STATUS_LOW_RES_MS_ONLY",
    "STATUS_MS_MISSING",
    "STATUSES",
    "DEFAULT_TOLERANCE_DA",
    "DEFAULT_TOLERANCE_PPM",
    "DEFAULT_TOLERANCE_MODE",
    "ELECTRON_MASS",
    "ELEMENT_MASSES",
    "HRMS_ELECTRON_CORRECTION_VERSION",
    "HRMS_ADDUCT_RULE_VERSION",
    "parse_hrms_records",
    "parse_hrms_layout",
    "extract_hrms_blocks",
    "verify_hrms",
    "summarize_hrms_status",
    "formula_and_exact_mass",
    "parse_formula",
    "parse_adduct",
]

STATUS_HRMS_MATCH = "HRMS_MATCH"
STATUS_HRMS_MISMATCH = "HRMS_MISMATCH"
STATUS_LOW_RES_MS_ONLY = "LOW_RES_MS_ONLY"
STATUS_MS_MISSING = "MS_MISSING"
STATUSES = (STATUS_HRMS_MATCH, STATUS_HRMS_MISMATCH, STATUS_LOW_RES_MS_ONLY, STATUS_MS_MISSING)

DEFAULT_TOLERANCE_DA = 0.005
DEFAULT_TOLERANCE_PPM = 5.0
DEFAULT_TOLERANCE_MODE = "any"

#: Electron mass in Da (for the optional electron-corrected ion-mass convention).
ELECTRON_MASS = 0.000548579909065

#: Explicit algorithm versions for cached check-hrms results.  The cache key
#: hashes BOTH values so a result produced under an old convention / adduct
#: rule table can never be reused after the semantics change.  Bump these
#: constants whenever the corresponding behaviour changes:
#:   * HRMS_ELECTRON_CORRECTION_VERSION -- sign, magnitude, charge/z scope or
#:     rounding of the electron-mass correction applied to a calculated ion m/z
#:     (see ``electron_corrected`` / ``check-hrms --no-electron-correction``).
#:   * HRMS_ADDUCT_RULE_VERSION -- the ligand formula table, numeric aliases,
#:     charge rules and atom-shift semantics implemented by parse_adduct().
HRMS_ELECTRON_CORRECTION_VERSION = "electron-correction-v1"
HRMS_ADDUCT_RULE_VERSION = "adduct-rule-v1"

#: Neutral-atom monoisotopic masses (Da), CIAAW/NIST values.
ELEMENT_MASSES: dict[str, float] = {
    "H": 1.00782503223,
    "Li": 7.0160034366,
    "B": 11.00930536,
    "C": 12.0,
    "N": 14.00307400443,
    "O": 15.99491461957,
    "F": 18.99840316273,
    "Na": 22.9897692820,
    "Mg": 23.985041697,
    "Al": 26.98153853,
    "Si": 27.97692653465,
    "P": 30.97376199842,
    "S": 31.9720711744,
    "Cl": 34.968852682,
    "K": 38.9637064864,
    "Ca": 39.962590863,
    "Ti": 47.9479463,
    "Cr": 51.9405075,
    "Mn": 54.93804391,
    "Fe": 55.93493633,
    "Co": 58.93319429,
    "Ni": 57.93534241,
    "Cu": 62.92959772,
    "Zn": 63.92914201,
    "Ga": 68.9255735,
    "Ge": 73.921177761,
    "As": 74.92159457,
    "Se": 79.9165218,
    "Br": 78.9183376,
    "Rb": 84.911789738,
    "Sr": 87.9056125,
    "Ru": 101.904349312,
    "Rh": 102.905498,
    "Pd": 105.9034804,
    "Ag": 106.9050916,
    "Cd": 113.90336509,
    "In": 114.903878776,
    "Sn": 119.90220163,
    "Sb": 120.903812,
    "Te": 129.906222748,
    "I": 126.9044719,
    "Cs": 132.905451961,
    "Ba": 137.90524700,
    "La": 138.9063563,
    "Ce": 139.9054431,
    "W": 183.95093092,
    "Re": 186.9557501,
    "Os": 191.9614770,
    "Ir": 192.9629216,
    "Pt": 194.9647917,
    "Au": 196.96656879,
    "Hg": 201.970643,
    "Tl": 204.9744278,
    "Pb": 207.9766525,
    "Bi": 208.9803991,
}

# ---------------------------------------------------------------------------
# Small text-normalisation helpers
# ---------------------------------------------------------------------------

_CHAR_MAP = {
    "\u2212": "-",  # minus sign
    "\u2010": "-",
    "\u2011": "-",
    "\u2012": "-",
    "\u2013": "-",
    "\u2014": "-",
    "\u2015": "-",
    "\u2215": "/",
    "\u207a": "+",  # superscript plus
    "\u207b": "-",  # superscript minus
    "\u00a0": " ",
    "\u2009": " ",
    "\u200a": " ",
    "\u202f": " ",
    "\u200b": "",   # zero width space (PDF download stamps)
    "\u200c": "",
    "\u200d": "",
    "\u00ad": "",   # soft hyphen
    "\ufeff": "",
}


def _normalise_with_origin(text: str) -> tuple[str, list[int]]:
    """Collapse all whitespace runs to one space and normalise dash variants.

    Returns (normalised, origin) where origin[i] is the index in the original
    text of normalised character i (so spans can be mapped back).
    """
    out: list[str] = []
    origin: list[int] = []
    pending_space: int | None = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            if pending_space is None:
                pending_space = i
            i += 1
            continue
        mapped = _CHAR_MAP.get(ch, ch)
        if mapped == "":
            i += 1
            continue
        if pending_space is not None and out:
            out.append(" ")
            origin.append(pending_space)
        pending_space = None
        for c in mapped:
            out.append(c)
            origin.append(i)
        i += 1
    return "".join(out), origin


def _normalise_text(text: str) -> str:
    """Publicly useful whitespace/dash normalisation used for HRMS text."""
    return _normalise_with_origin(text)[0]


# ---------------------------------------------------------------------------
# Element / formula utilities
# ---------------------------------------------------------------------------

_FORMULA_TOKEN_RE = re.compile(r"(?<![A-Za-z])((?:[A-Z][a-z]?)(?:\d+)?(?:[A-Z][a-z]?(?:\d+)?)+)(?![a-z])")


def parse_formula(formula: str) -> dict[str, int] | None:
    """Parse a molecular formula into element counts, or return None.

    Accepts arbitrary cation/anion ordering (e.g. C21H21O4N2 and C25H28O4N2F),
    and strips a trailing charge annotation such as '+'.
    """
    if not isinstance(formula, str):
        return None
    s = formula.strip()
    if not s:
        return None
    s = _CHAR_MAP.get(s[-1], s[-1]) + s[:-1] if s[-1] in _CHAR_MAP else s
    # Strip charge annotations such as trailing '+', '-', '2+' or '[+]'.
    s = re.sub(r"\s*(?:\[\s*[+\-]\s*\]|[+\-]\s*$|\d*[+\-]\s*$)", "", s).strip()
    if not s or not re.fullmatch(r"(?:[A-Z][a-z]?\d*)+", s):
        return None
    counts: Counter[str] = Counter()
    for m in re.finditer(r"([A-Z][a-z]?)(\d*)", s):
        sym, num = m.group(1), m.group(2)
        if sym not in ELEMENT_MASSES:
            return None
        counts[sym] += int(num) if num else 1
    return dict(counts) or None


def _hill_formula(counts: Mapping[str, int]) -> str:
    """Hill-order formula: C, H, then all other elements alphabetically."""
    d = {el: int(n) for el, n in counts.items() if n}
    order: list[str] = []
    if "C" in d:
        order.append("C")
        if "H" in d:
            order.append("H")
    order.extend(sorted(el for el in d if el not in order))
    return "".join(el + (str(d[el]) if d[el] != 1 else "") for el in order)


def _formula_mass(counts: Mapping[str, int]) -> float:
    """Neutral-atom monoisotopic mass of an element-count mapping."""
    total = 0.0
    for el, n in counts.items():
        if el not in ELEMENT_MASSES:
            raise ValueError(f"no monoisotopic mass for element {el!r}")
        total += ELEMENT_MASSES[el] * int(n)
    return total


def _formula_key(counts: Mapping[str, int]) -> tuple[tuple[str, int], ...]:
    return tuple(sorted((el, int(n)) for el, n in counts.items() if n))


# ---------------------------------------------------------------------------
# Adduct parsing
# ---------------------------------------------------------------------------

# formula of each ligand / adduct component (as neutral atoms; added or removed)
_LIGAND_FORMULAS: dict[str, dict[str, int]] = {
    "h": {"H": 1},
    "na": {"Na": 1},
    "k": {"K": 1},
    "li": {"Li": 1},
    "nh4": {"N": 1, "H": 4},
    "cl": {"Cl": 1},
    "br": {"Br": 1},
    "i": {"I": 1},
    "fa": {"C": 1, "H": 2, "O": 2},             # formic acid (for [M+FA-H]-)
    "hcooh": {"C": 1, "H": 2, "O": 2},
    "hcoo": {"C": 1, "H": 1, "O": 2},            # formate
    "oac": {"C": 2, "H": 3, "O": 2},             # acetate
    "aco": {"C": 2, "H": 3, "O": 2},
    "ch3coo": {"C": 2, "H": 3, "O": 2},
    "tfa": {"C": 2, "H": 1, "F": 3, "O": 2},     # trifluoroacetic acid
    "cf3coo": {"C": 2, "F": 3, "O": 2},
    "hco3": {"C": 1, "H": 1, "O": 3},
    "no3": {"N": 1, "O": 3},
    "hso4": {"H": 1, "S": 1, "O": 4},
    "so4": {"S": 1, "O": 4},
    "h2o": {"H": 2, "O": 1},
    "meoh": {"C": 1, "H": 4, "O": 1},
    "ch3oh": {"C": 1, "H": 4, "O": 1},
    "acn": {"C": 2, "H": 3, "N": 1},
    "ch3cn": {"C": 2, "H": 3, "N": 1},
    "dmso": {"C": 2, "H": 6, "O": 1, "S": 1},
    "thf": {"C": 4, "H": 8, "O": 1},
    "tbu": {"C": 4, "H": 9},
    "tertbu": {"C": 4, "H": 9},
    "me": {"C": 1, "H": 3},
    "ch3": {"C": 1, "H": 3},
    "et": {"C": 2, "H": 5},
    "ph": {"C": 6, "H": 5},
    "bn": {"C": 7, "H": 7},
    "boc": {"C": 5, "H": 9, "O": 2},
    "tbs": {"C": 6, "H": 15, "Si": 1},
    "tms": {"C": 3, "H": 9, "Si": 1},
    "h2": {"H": 2},
    # common protecting-group / substituent losses reported in EI-HRMS (e.g. [M-BnOH]+, [M-MOM]+, [M-OMe]+)
    "bnoh": {"C": 7, "H": 8, "O": 1},
    "mom": {"C": 2, "H": 5, "O": 1},
    "ome": {"C": 1, "H": 3, "O": 1},
}

#: numeric shorthand used by some papers for nominal adducts: [M+23]+ == [M+Na]+
_NUMERIC_ADDUCT_ALIASES = {
    "1": "h", "23": "na", "39": "k", "18": "nh4",
    "35": "cl", "37": "cl", "79": "br", "81": "br", "127": "i",
}
_LIGAND_DISPLAY = {
    "h": "H", "na": "Na", "k": "K", "li": "Li", "nh4": "NH4", "cl": "Cl",
    "br": "Br", "i": "I", "fa": "FA", "hcooh": "HCOOH", "hcoo": "HCOO",
    "oac": "OAc", "aco": "AcO", "ch3coo": "CH3COO", "tfa": "TFA",
    "cf3coo": "CF3COO", "hco3": "HCO3", "no3": "NO3", "hso4": "HSO4",
    "so4": "SO4", "h2o": "H2O", "meoh": "MeOH", "ch3oh": "CH3OH",
    "acn": "ACN", "ch3cn": "CH3CN", "dmso": "DMSO", "thf": "THF",
    "tbu": "tBu", "tertbu": "tBu", "me": "Me", "ch3": "CH3", "et": "Et",
    "ph": "Ph", "bn": "Bn", "boc": "Boc", "tbs": "TBS", "tms": "TMS",
    "h2": "H2",
}

# Match a square-bracket adduct token; the optional trailing group carries the
# charge (e.g. "+", "-", "2+").
_ADDUCT_TOKEN_RE = re.compile(
    r"\[\s*M(?P<inner>[^\]]{0,40})\](?P<charge>\s*\d{0,2}\s*[+\-])?"
)


def _clean_adduct_inner(inner: str) -> str:
    s = inner.strip()
    s = s.replace("t-Bu", "tBu").replace("t-BU", "tBu").replace("tert-Bu", "tBu")
    s = s.replace("tertBu", "tBu").replace("tert-butyl", "tBu")
    s = re.sub(r"\s+", "", s)
    return s


def _adduct_terms(inner: str) -> list[tuple[str, int, str]] | None:
    """Parse '+H', '-H2O', '+2H', ... into (sign, coefficient, ligand_key)."""
    s = _clean_adduct_inner(inner)
    if not s:
        return []
    terms: list[tuple[str, int, str]] = []
    pos = 0
    while pos < len(s):
        if s[pos] not in "+-":
            return None
        sign = s[pos]
        pos += 1
        m = re.match(r"([A-Za-z0-9]+)", s[pos:])
        if not m:
            return None
        token = m.group(1)
        pos += len(token)
        coef = 1
        lig_key: str | None = None
        low = token.casefold()
        if low in _NUMERIC_ADDUCT_ALIASES:
            lig_key = _NUMERIC_ADDUCT_ALIASES[low]
        else:
            m2 = re.match(r"^(\d+)([A-Za-z].*)$", token)
            if m2:
                coef = int(m2.group(1))
                rest = m2.group(2)
            else:
                rest = token
            if rest.casefold() in _LIGAND_FORMULAS:
                lig_key = rest.casefold()
        if lig_key is None:
            return None
        terms.append((sign, coef, lig_key))
    return terms


def _charge_suffix(z: int) -> str:
    if z == 1:
        return "+"
    if z == -1:
        return "-"
    return f"{z}+" if z > 0 else f"{abs(z)}-"


def _adduct_from_parts(terms: list[tuple[str, int, str]], z: int, raw: str) -> dict[str, Any]:
    shift: Counter[str] = Counter()
    display: list[str] = []
    for sign, coef, lig in terms:
        mult = coef if sign == "+" else -coef
        for el, n in _LIGAND_FORMULAS[lig].items():
            shift[el] += n * mult
        display.append(sign + (str(coef) if coef > 1 else "") + _LIGAND_DISPLAY.get(lig, lig))
    shift_d = {el: n for el, n in shift.items() if n}
    shift_mass = sum(ELEMENT_MASSES[el] * n for el, n in shift_d.items())
    ion_type = "[" + "M" + "".join(display) + "]" + _charge_suffix(z)
    return {
        "ion_type": ion_type,
        "ion_type_raw": raw,
        "adduct_charge": z,
        "adduct_formula_shift": shift_d,
        "adduct_mass_shift": shift_mass,
        "adduct_known": True,
    }


def _parse_adduct_token(token: str) -> dict[str, Any] | None:
    """Parse one bracket adduct token such as [M + H]+ or [M-H]-."""
    m = _ADDUCT_TOKEN_RE.fullmatch(token.strip())
    if not m:
        return None
    inner = m.group("inner")
    charge_txt = re.sub(r"\s+", "", m.group("charge") or "")
    if charge_txt and not re.fullmatch(r"\d{0,2}[+\-]", charge_txt):
        charge_txt = ""
    s = inner.strip()
    s = s.replace("\u2212", "-").replace("\u2013", "-").replace("\u2014", "-")
    # A charge sign may sit inside the bracket: [M+H+], [M-H-].
    if not charge_txt and s and s[-1] in "+-":
        charge_txt = s[-1]
        s = s[:-1].strip()
    z: int | None = None
    if charge_txt:
        cm = re.match(r"^(\d*)([+\-])$", charge_txt)
        if not cm:
            return None
        magnitude = int(cm.group(1)) if cm.group(1) else 1
        z = magnitude if cm.group(2) == "+" else -magnitude
    terms = _adduct_terms(s)
    raw = token.strip()
    if terms is None:
        # Unsupported chemistry: keep the ion label readable so the parser still
        # reports the evidence, but mark it as not mass-computable.
        cleaned = re.sub(r"\s+", "", raw)
        if z is None:
            z = 1
        base = cleaned[:-1] if cleaned[-1:] in "+-" else cleaned
        ion_type = base + _charge_suffix(z)
        return {
            "ion_type": ion_type,
            "ion_type_raw": raw,
            "adduct_charge": z,
            "adduct_formula_shift": None,
            "adduct_mass_shift": None,
            "adduct_known": False,
        }
    if z is None:
        z = 1
        if terms and terms[-1][0] == "-":
            z = -1
    return _adduct_from_parts(terms, z, raw)


def parse_adduct(ion_type: str) -> dict[str, Any] | None:
    """Public helper: normalise one adduct string (e.g. [M + H]+).

    Returns a dict with ion_type (canonical no-space spelling), adduct_charge,
    adduct_formula_shift (dict or None), adduct_mass_shift (Da, electron-ignored
    atom sum) and adduct_known.
    """
    if not isinstance(ion_type, str) or not ion_type.strip():
        return None
    ion_type = _normalise_text(ion_type)
    if not ion_type.strip().startswith("["):
        ion_type = "[" + ion_type.strip() + "]"
    return _parse_adduct_token(ion_type)


# ---------------------------------------------------------------------------
# Clause scanning: HRMS
# ---------------------------------------------------------------------------

_HRMS_KEYWORD_RE = re.compile(
    r"(?i)(?<![A-Za-z])(?:HRMS|high[\s-]+resolution\s+mass(?:\s+(?:spectr(?:um|ometry|a|ic)|spec(?:trum|tra)))?"
    r"|accurate[\s-]+mass(?:\s+measurement)?)"
)
# "exact mass calculated for ... found ..." can occur without the HRMS acronym.
# It is scanned separately: the phrase appears inside nearly every HRMS clause,
# so treating it as a clause-start delimiter would truncate those clauses.
_EXACT_MASS_START_RE = re.compile(
    r"(?i)(?<![A-Za-z])exact\s+mass(?=\s*(?:calculated|calcd|calc\.?|for|of|measurement|m/z))"
)
_ANY_HRMS_START_RE = re.compile(
    r"(?i)(?<![A-Za-z])(?:HRMS|high[\s-]+resolution\s+mass(?:\s+(?:spectr(?:um|ometry|a|ic)|spec(?:trum|tra)))?"
    r"|accurate[\s-]+mass(?:\s+measurement)?|exact\s+mass)"
)
_CALCD_LABEL_RE = re.compile(r"(?i)\b(?:calcd|calculated|calc\.?|theoretical|theory|required)\b")
_FOUND_LABEL_RE = re.compile(r"(?i)\b(?:found|observed|measured|experimental)\b")
_MASS_TOKEN_RE = re.compile(r"(?<![\d.])(\d{2,4}\.\d{2,6})(?!\d)")

_HRMS_MAX_CLAUSE = 380


def _role_for_token(window: str, tok_start: int) -> str | None:
    """Classify a decimal mass token from the nearest preceding label."""
    prefix = window[:tok_start]
    c = None
    f = None
    for m in _CALCD_LABEL_RE.finditer(prefix):
        c = m.start()
    for m in _FOUND_LABEL_RE.finditer(prefix):
        f = m.start()
    if c is None and f is None:
        return None
    if f is not None and (c is None or f > c):
        return "found"
    return "calcd"


def _find_formula_in_clause(clause: str) -> str | None:
    """Pick the reported molecular formula from an HRMS clause."""
    candidates: list[tuple[int, str, dict[str, int]]] = []
    for m in _FORMULA_TOKEN_RE.finditer(clause):
        text = m.group(1)
        counts = parse_formula(text)
        if not counts or "C" not in counts:
            continue
        if sum(counts.values()) < 3:
            continue
        candidates.append((m.start(), text, counts))
    if not candidates:
        return None
    preferred = []
    for pos, text, counts in candidates:
        before = clause[max(0, pos - 32):pos].lower()
        if re.search(r"(?:for|calculated|calcd|calc\.?)\s*$", before) or "for " in before[-12:]:
            preferred.append((pos, text))
    if preferred:
        return preferred[0][1]
    with_h = [(pos, text, counts) for pos, text, counts in candidates if "H" in counts]
    pool = with_h or candidates
    pool.sort(key=lambda t: (-sum(t[2].values()), t[0]))
    return pool[0][1]


def _find_adduct_in_clause(clause: str, near: int | None = None) -> dict[str, Any] | None:
    """Find the most relevant bracket adduct in the clause."""
    found: list[tuple[int, int, dict[str, Any]]] = []
    for m in _ADDUCT_TOKEN_RE.finditer(clause):
        token = m.group(0)
        parsed = _parse_adduct_token(token)
        if parsed is None:
            continue
        found.append((m.start(), m.end(), parsed))
    if found:
        if near is None:
            return found[0][2]
        found.sort(key=lambda t: (0 if t[0] <= near <= t[1] else min(abs(t[0] - near), abs(t[1] - near)), t[0]))
        return found[0][2]
    # Unbracketed fallback: "M+H", "M + Na", "M-H"
    unb = re.search(r"(?<![A-Za-z])M\s*([+\-])\s*(H|Na|K|NH4|Cl|Br|I|HCOO|FA)\b\s*([+\-])?", clause)
    if unb:
        sign = unb.group(1)
        lig = unb.group(2)
        zsign = unb.group(3) or sign
        token = "[" + "M" + sign + lig + "]" + zsign
        parsed = _parse_adduct_token(token)
        if parsed is not None:
            return parsed
    return None


def _parse_hrms_window(window: str) -> dict[str, Any] | None:
    """Parse one HRMS clause that begins with an HRMS keyword at offset 0."""
    tokens = []
    for m in _MASS_TOKEN_RE.finditer(window):
        val = float(m.group(1))
        if val < 20.0:
            continue
        tokens.append({"start": m.start(), "end": m.end(), "value": val, "raw": m.group(1)})
    if not tokens:
        return None
    for t in tokens:
        t["role"] = _role_for_token(window, t["start"])

    unlabeled = [t for t in tokens if t["role"] is None]
    if unlabeled and len(tokens) == 2 and len(unlabeled) == 2:
        tokens[0]["role"] = "calcd"
        tokens[1]["role"] = "found"
    elif unlabeled and all(t["role"] is None for t in tokens):
        # Require formula (or adduct) present and high-precision numbers before
        # using an unlabeled fallback; protects against unrelated decimals.
        has_formula = _find_formula_in_clause(window) is not None
        has_adduct = _ADDUCT_TOKEN_RE.search(window) is not None
        high_precision = all(len(t["raw"].split(".")[1]) >= 3 for t in tokens)
        if (has_formula or has_adduct) and high_precision:
            if len(tokens) == 1:
                tokens[0]["role"] = "found"
            else:
                tokens[0]["role"] = "calcd"
                tokens[1]["role"] = "found"

    calcd_tokens = [t for t in tokens if t["role"] == "calcd"]
    found_tokens = [t for t in tokens if t["role"] == "found"]
    if not calcd_tokens and not found_tokens:
        return None

    end_tok = found_tokens[0] if found_tokens else calcd_tokens[0]
    end = end_tok["end"]
    while end < len(window) and window[end] in ".;":
        end += 1

    clause = window[:end].strip()
    formula = _find_formula_in_clause(clause)
    near = found_tokens[0]["start"] if found_tokens else calcd_tokens[0]["start"]
    adduct = _find_adduct_in_clause(clause, near=near)
    if formula is None and not adduct:
        return None
    calcd = calcd_tokens[0]["value"] if calcd_tokens else None
    found = found_tokens[0]["value"] if found_tokens else None

    rec: dict[str, Any] = {
        "record_type": "HRMS",
        "is_high_res": True,
        "status": None,
        "ion_type": adduct["ion_type"] if adduct else None,
        "ion_type_raw": adduct["ion_type_raw"] if adduct else None,
        "polarity": ("positive" if adduct and adduct["adduct_charge"] > 0
                     else "negative" if adduct and adduct["adduct_charge"] < 0 else None),
        "adduct_charge": adduct["adduct_charge"] if adduct else None,
        "adduct_formula_shift": adduct["adduct_formula_shift"] if adduct else None,
        "adduct_mass_shift": adduct["adduct_mass_shift"] if adduct else None,
        "adduct_known": adduct["adduct_known"] if adduct else None,
        "formula": formula,
        "calcd": calcd,
        "found": found,
        "raw_text": clause,
        "used": end,
    }
    return rec


def _finish_hrms_record(parsed: dict[str, Any], start: int, norm: str,
                        tolerance_da: float, tolerance_ppm: float,
                        tolerance_mode: str) -> dict[str, Any]:
    used = int(parsed.pop("used"))
    end = start + used
    rec = dict(parsed)
    rec["span"] = [start, end]
    rec["raw_text"] = norm[start:end].strip()
    if rec["calcd"] is not None and rec["found"] is not None:
        diff = rec["found"] - rec["calcd"]
        rec["delta_da"] = diff
        rec["delta_ppm"] = diff / rec["calcd"] * 1e6 if rec["calcd"] else None
        rec["reported_delta_da"] = diff
        rec["reported_delta_ppm"] = rec["delta_ppm"]
        rec["status"] = (STATUS_HRMS_MATCH
                         if _tolerance_pass(diff, rec["calcd"], tolerance_da,
                                            tolerance_ppm, tolerance_mode)
                         else STATUS_HRMS_MISMATCH)
        rec["status_reason"] = ("reported_calcd_found_consistent"
                                if rec["status"] == STATUS_HRMS_MATCH
                                else "reported_calcd_found_disagree")
        rec["status_basis"] = "reported_calcd_vs_found"
    else:
        rec["delta_da"] = None
        rec["delta_ppm"] = None
        rec["reported_delta_da"] = None
        rec["reported_delta_ppm"] = None
        rec["status"] = None  # needs candidate SMILES; verify_hrms decides
        rec["status_reason"] = "awaiting_candidate_verification"
        rec["status_basis"] = "unverified"
    return rec


def _scan_hrms(norm: str, tolerance_da: float, tolerance_ppm: float,
               tolerance_mode: str) -> list[dict[str, Any]]:
    """Find all HRMS clauses in normalised text; returns offsets in norm."""
    out: list[dict[str, Any]] = []

    def _try_scan(keyword_re: re.Pattern[str]) -> None:
        cursor = 0
        while True:
            m = keyword_re.search(norm, cursor)
            if not m:
                break
            start = m.start()
            limit = min(len(norm), start + _HRMS_MAX_CLAUSE)
            nxt = keyword_re.search(norm, m.end())
            if nxt and nxt.start() < limit:
                limit = nxt.start()
            parsed = _parse_hrms_window(norm[start:limit])
            if parsed is None:
                cursor = m.end()
                continue
            rec = _finish_hrms_record(parsed, start, norm, tolerance_da,
                                      tolerance_ppm, tolerance_mode)
            out.append(rec)
            cursor = max(rec["span"][1], m.end())

    # Primary pass: HRMS / high-resolution mass / accurate mass.
    _try_scan(_HRMS_KEYWORD_RE)
    # Supplemental pass: "exact mass calculated for ... found ..." without the
    # HRMS acronym (the phrase is separately guarded so it cannot cut a clause).
    covered = [tuple(r["span"]) for r in out]
    for m in _EXACT_MASS_START_RE.finditer(norm):
        if any(a <= m.start() < b for a, b in covered):
            continue
        start = m.start()
        limit = min(len(norm), start + _HRMS_MAX_CLAUSE)
        nxt = _ANY_HRMS_START_RE.search(norm, m.end())
        if nxt and nxt.start() < limit:
            limit = nxt.start()
        parsed = _parse_hrms_window(norm[start:limit])
        if parsed is None:
            continue
        out.append(_finish_hrms_record(parsed, start, norm, tolerance_da,
                                       tolerance_ppm, tolerance_mode))
    out.sort(key=lambda r: r["span"][0])
    return out


# ---------------------------------------------------------------------------
# Clause scanning: low-resolution MS
# ---------------------------------------------------------------------------

_LOW_RES_KEYWORD_RE = re.compile(
    r"(?i)(?<![A-Za-z])(?:ESI[\s-]?MS|LC[\s-]?MS|LRMS|APCI[\s-]?MS|DART[\s-]?MS"
    r"|MS\s*\(\s*(?:ESI|APCI|LC[\s-]?MS)\s*\)"
    r"|MS\s*\(\s*m/z\s*\)"
    r"|ESI\s+mass\s+spectr(?:um|ometry)|mass\s+spectr(?:um|ometry)\s*\(\s*ESI\s*\))"
)

_LOWRES_MAX_CLAUSE = 220


def _low_res_value(window: str) -> tuple[int, int, float] | None:
    """Locate the primary nominal m/z value in a low-resolution MS clause."""
    m = re.search(r"m\s*/\s*z\s*[:=]?\s*(\d{2,4}(?:\.\d{1,2})?)", window, re.I)
    if m:
        val = float(m.group(1))
        if 20 <= val <= 5000:
            return m.start(1), m.end(1), val
    m = re.search(r"(?<![\d.])(\d{2,4}(?:\.\d{1,2})?)\s*(\[\s*M[^\]]{0,30}\][+\-]?)", window)
    if m:
        val = float(m.group(1))
        if 20 <= val <= 5000:
            return m.start(1), m.end(1), val
    return None


def _scan_low_res(norm: str) -> list[dict[str, Any]]:
    """Find nominal (low-resolution) ESI-MS / LC-MS values in normalised text."""
    out: list[dict[str, Any]] = []
    cursor = 0
    while True:
        m = _LOW_RES_KEYWORD_RE.search(norm, cursor)
        if not m:
            break
        start = m.start()
        end_limit = min(len(norm), start + _LOWRES_MAX_CLAUSE)
        nxt = _LOW_RES_KEYWORD_RE.search(norm, m.end())
        if nxt and nxt.start() < end_limit:
            end_limit = nxt.start()
        hnext = _ANY_HRMS_START_RE.search(norm, m.end())
        if hnext and hnext.start() < end_limit:
            end_limit = hnext.start()
        window = norm[start:end_limit]
        vr = _low_res_value(window)
        if vr is None:
            cursor = m.end()
            continue
        vs, ve, val = vr
        tail = window[ve:ve + 60]
        bm = _ADDUCT_TOKEN_RE.search(tail)
        adduct = _parse_adduct_token(bm.group(0)) if (bm and bm.start() <= 12) else None
        end = ve + (bm.end() if adduct is not None and bm is not None else 0)
        if end > len(window):
            end = len(window)
        rec: dict[str, Any] = {
            "record_type": "LOW_RES_MS",
            "is_high_res": False,
            "status": STATUS_LOW_RES_MS_ONLY,
            "status_reason": "low_resolution_nominal_ms_only",
            "status_basis": "nominal_mz_only",
            "ion_type": adduct["ion_type"] if adduct else None,
            "ion_type_raw": adduct["ion_type_raw"] if adduct else None,
            "polarity": ("positive" if adduct and adduct["adduct_charge"] > 0
                         else "negative" if adduct and adduct["adduct_charge"] < 0 else None),
            "adduct_charge": adduct["adduct_charge"] if adduct else None,
            "adduct_formula_shift": adduct["adduct_formula_shift"] if adduct else None,
            "adduct_mass_shift": adduct["adduct_mass_shift"] if adduct else None,
            "adduct_known": adduct["adduct_known"] if adduct else None,
            "formula": None,
            "calcd": None,
            "found": val,
            "mz": val,
            "delta_da": None,
            "delta_ppm": None,
            "raw_text": norm[start:start + end].strip(),
            "span": [start, start + end],
        }
        out.append(rec)
        cursor = max(start + end, m.end())
    return out


# ---------------------------------------------------------------------------
# Tolerance and record decoration helpers
# ---------------------------------------------------------------------------

def _tolerance_pass(delta_da: float, reference: float,
                    tolerance_da: float, tolerance_ppm: float,
                    tolerance_mode: str) -> bool:
    ppm = (delta_da / reference * 1e6) if reference else float("inf")
    da_ok = abs(delta_da) <= tolerance_da
    ppm_ok = abs(ppm) <= tolerance_ppm
    if tolerance_mode == "all":
        return da_ok and ppm_ok
    return da_ok or ppm_ok


def _record_id(rec: Mapping[str, Any]) -> str:
    key = "|".join(str(rec.get(k)) for k in ("raw_text", "page", "bbox", "doc_id", "paper_id"))
    return "hrms-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


def _decorate_record(rec: dict[str, Any], *, start: int, end: int, text: str,
                     origin: list[int] | None, page: Any, bbox: Any,
                     doc_id: Any, paper_id: Any, source_locator: Any,
                     paragraph_index: Any = None,
                     compound_label: Any = None) -> dict[str, Any]:
    """Attach evidence/location fields and normalise the output record shape."""
    rec = dict(rec)
    rec["kind"] = rec.get("record_type")
    rec["raw_text"] = rec.get("raw_text") or _normalise_text(text[start:end]).strip()
    if origin is not None:
        os_, oe_ = origin[start], origin[end - 1] + 1
        source_text = text[os_:oe_]
    else:
        os_, oe_ = start, end
        source_text = rec["raw_text"]
    source_text = source_text.strip()
    rec["source_text"] = source_text
    rec["span"] = [int(os_), int(oe_)]
    rec["page"] = page
    rec["bbox"] = list(bbox) if bbox is not None else None
    rec["doc_id"] = doc_id
    rec["paper_id"] = paper_id
    rec["source_locator"] = source_locator
    if paragraph_index is not None:
        rec["paragraph_index"] = paragraph_index
    if compound_label is not None:
        rec["compound_label"] = compound_label
    rec.setdefault("delta_da", None)
    rec.setdefault("delta_ppm", None)
    rec.setdefault("status", None)
    rec.setdefault("status_reason", None)
    rec.setdefault("flags", [])
    rec["record_id"] = _record_id(rec)
    rec["evidence"] = {
        "doc_id": doc_id,
        "paper_id": paper_id,
        "page": page,
        "bbox": rec["bbox"],
        "quote": rec["raw_text"],
        "source_text": source_text,
        "span": rec["span"],
        "source_locator": source_locator,
        "evidence_type": "hrms" if rec.get("is_high_res") else "low_res_ms",
    }
    return rec


# ---------------------------------------------------------------------------
# Public parsing API
# ---------------------------------------------------------------------------

def parse_hrms_records(text: str, *, page: Any = None, bbox: Any = None,
                       doc_id: Any = None, paper_id: Any = None,
                       source_locator: Any = None,
                       include_missing: bool = False,
                       tolerance_da: float = DEFAULT_TOLERANCE_DA,
                       tolerance_ppm: float = DEFAULT_TOLERANCE_PPM,
                       tolerance_mode: str = DEFAULT_TOLERANCE_MODE,
                       smiles: str | None = None) -> list[dict[str, Any]]:
    """Parse all HRMS and low-resolution MS records from a block of text.

    Whitespace/newlines are normalised, so a clause may be split across lines or
    layout blocks.  Each returned record is JSON-serialisable and carries
    status, ion_type, formula, calcd, found, raw_text, page, bbox, delta_da,
    delta_ppm and evidence/location fields.

    'status' from this function alone is provisional:

    * HRMS record with both calcd and found: HRMS_MATCH / HRMS_MISMATCH from the
      self-consistency of the reported pair (does NOT validate the candidate);
    * HRMS record with only one number: status is None (pass a SMILES or call
      verify_hrms for a final status);
    * low-resolution MS record: LOW_RES_MS_ONLY;
    * no MS record: [] unless include_missing=True (then one MS_MISSING
      placeholder record).

    If smiles is supplied the records are verified against that candidate
    immediately (equivalent to calling verify_hrms and taking result["records"]).
    """
    if text is None:
        text = ""
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    if tolerance_mode not in {"any", "all"}:
        raise ValueError("tolerance_mode must be 'any' or 'all'")

    norm, origin = _normalise_with_origin(text)
    hrms = _scan_hrms(norm, tolerance_da, tolerance_ppm, tolerance_mode)
    low = _scan_low_res(norm)

    hrms_spans = [tuple(r["span"]) for r in hrms]
    def _overlaps_hrms(s: int, e: int) -> bool:
        return any(s < he and e > hs for hs, he in hrms_spans)
    low = [r for r in low if not _overlaps_hrms(*r["span"])]

    merged = sorted(hrms + low, key=lambda r: (r["span"][0], r["span"][1]))
    records: list[dict[str, Any]] = []
    for i, rec in enumerate(merged):
        s, e = rec["span"]
        dec = _decorate_record(rec, start=s, end=e, text=text, origin=origin,
                               page=page, bbox=bbox, doc_id=doc_id,
                               paper_id=paper_id, source_locator=source_locator)
        dec["index"] = i
        dec["record_index"] = i
        records.append(dec)

    if not records and include_missing:
        rec = {
            "record_type": "MS_MISSING",
            "kind": "MS_MISSING",
            "is_high_res": False,
            "status": STATUS_MS_MISSING,
            "status_reason": "no_ms_evidence",
            "status_basis": "no_ms_text_found",
            "ion_type": None,
            "ion_type_raw": None,
            "polarity": None,
            "adduct_charge": None,
            "adduct_formula_shift": None,
            "adduct_mass_shift": None,
            "adduct_known": None,
            "formula": None,
            "calcd": None,
            "found": None,
            "delta_da": None,
            "delta_ppm": None,
            "raw_text": None,
            "source_text": None,
            "span": None,
            "page": page,
            "bbox": list(bbox) if bbox is not None else None,
            "doc_id": doc_id,
            "paper_id": paper_id,
            "source_locator": source_locator,
            "flags": ["NO_MS_EVIDENCE"],
            "evidence": None,
            "record_index": 0,
            "index": 0,
        }
        rec["record_id"] = _record_id(rec)
        records.append(rec)

    if smiles is not None:
        result = verify_hrms(smiles, records, tolerance_da=tolerance_da,
                             tolerance_ppm=tolerance_ppm, tolerance_mode=tolerance_mode)
        by_index = {i: r for i, r in enumerate(result["records"])}
        return [by_index.get(i, r) for i, r in enumerate(records)]

    return records


# ---------------------------------------------------------------------------
# Paragraph / compound block extraction
# ---------------------------------------------------------------------------

_LABEL_RE = re.compile(r"\(([^()]{1,24})\)")


def _is_label_candidate(cand: str) -> bool:
    if not cand or len(cand) > 14 or " " in cand:
        return False
    if cand.casefold() in {"s", "r"}:
        return False
    # Compound labels are digits+lowercase (3aa, 3aza), S1-style, or plain
    # numbers.  Uppercase suffixes such as (2C) are 13C NMR multiplicity
    # annotations, not compound labels.
    return bool(re.fullmatch(
        r"(?:\d+[a-z]{0,3}['\u2032\u2019]?|[A-Za-z]{1,2}\d+[A-Za-z]?|[A-Za-z]?\d+[a-z]?-[a-z]?)",
        cand,
    ))


def _guess_compound_labels(text: str, *, limit: int = 260) -> list[str]:
    """Heuristically collect short compound labels such as 3aa / S1 / 13.

    Pure label hint for grouping HRMS evidence to a compound heading; never used
    for status decisions.
    """
    labels: list[str] = []
    for m in _LABEL_RE.finditer(text[:limit]):
        cand = m.group(1).strip()
        if _is_label_candidate(cand) and cand not in labels:
            labels.append(cand)
    return labels


def _lookback_compound_label(text: str, pos: int, *, window: int = 2500) -> str | None:
    """Last short compound-label-like parenthesis before pos (page-break recovery)."""
    back = text[max(0, pos - window):pos]
    labels = [m.group(1).strip() for m in _LABEL_RE.finditer(back)]
    labels = [c for c in labels if _is_label_candidate(c)]
    return labels[-1] if labels else None


def extract_hrms_blocks(text: str, *, page: Any = None, bbox: Any = None,
                        doc_id: Any = None, paper_id: Any = None,
                        source_locator: Any = None,
                        tolerance_da: float = DEFAULT_TOLERANCE_DA,
                        tolerance_ppm: float = DEFAULT_TOLERANCE_PPM,
                        tolerance_mode: str = DEFAULT_TOLERANCE_MODE,
                        include_missing: bool = False) -> list[dict[str, Any]]:
    """Split text into paragraphs and return MS-bearing blocks per paragraph.

    Each block dict has paragraph_index, raw_text (the MS clauses),
    paragraph_text (the whole paragraph, normalised), span (char offsets in the
    original text), page/bbox/doc_id..., records and a heuristic compound_label
    / compound_labels.  Paragraphs with no MS are omitted unless
    include_missing=True (then a MS_MISSING block).
    """
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    spans: list[tuple[int, int]] = []
    pos = 0
    for part in re.split(r"(\n\s*\n+)", text):
        if part == "":
            continue
        if re.fullmatch(r"\n\s*\n+", part):
            pos += len(part)
            continue
        s = pos
        e = pos + len(part)
        spans.append((s, e))
        pos = e
    if not spans and text.strip():
        spans = [(0, len(text))]

    blocks: list[dict[str, Any]] = []
    for pi, (s, e) in enumerate(spans):
        para = text[s:e]
        para_norm, _ = _normalise_with_origin(para)
        recs = parse_hrms_records(para, page=page, bbox=bbox, doc_id=doc_id,
                                  paper_id=paper_id, source_locator=source_locator,
                                  tolerance_da=tolerance_da, tolerance_ppm=tolerance_ppm,
                                  tolerance_mode=tolerance_mode)
        for rec in recs:
            if rec.get("span") is not None:
                a, b = rec["span"]
                rec["span"] = [s + a, s + b]
            rec["paragraph_index"] = pi
            if rec.get("evidence"):
                rec["evidence"]["span"] = rec.get("span")
                rec["evidence"]["paragraph_index"] = pi
        labels = _guess_compound_labels(para_norm)
        label_source = "local" if labels else None
        if not labels and recs and s > 0:
            # A PDF page break can split a compound heading from its HRMS
            # paragraph; fall back to the last label in the preceding text.
            # This is a heuristic hint only (never affects status).
            lb = _lookback_compound_label(text, s)
            if lb:
                labels = [lb]
                label_source = "lookback"
        label = labels[0] if labels else None
        # Per-record label refinement: a paragraph can merge two compound
        # entries across a page break (e.g. 3am + 3an).  For local-label blocks
        # use the nearest valid label before each record; otherwise keep the
        # paragraph-level label (local head or lookback).
        for rec in recs:
            rl = label
            sp = rec.get("span")
            if label_source == "local" and sp is not None and rec.get("is_high_res") is not None:
                rel = sp[0] - s
                if rel > 0:
                    preceding = [m.group(1).strip() for m in _LABEL_RE.finditer(para[:rel])]
                    preceding = [c for c in preceding if _is_label_candidate(c)]
                    if preceding:
                        rl = preceding[-1]
            rec["compound_label"] = rl
            rec["compound_labels"] = [rl] if rl else []
            rec["compound_label_source"] = label_source
        rec_labels: list[str] = []
        for rec in recs:
            rl = rec.get("compound_label")
            if rl and rl not in rec_labels:
                rec_labels.append(rl)
        if rec_labels:
            labels = rec_labels
            label = rec_labels[0]
        ms_text = " ... ".join(r["raw_text"] for r in recs if r.get("raw_text"))
        if not recs:
            if not include_missing:
                continue
            missing = parse_hrms_records(para, include_missing=True,
                                         page=page, bbox=bbox, doc_id=doc_id,
                                         paper_id=paper_id,
                                         source_locator=source_locator)[0]
            missing["paragraph_index"] = pi
            missing["compound_label"] = label
            missing["compound_labels"] = labels
            missing["compound_label_source"] = label_source
            recs = [missing]
        blocks.append({
            "block_id": "hrms-block-" + hashlib.sha1(f"{pi}|{para_norm[:80]}".encode("utf-8")).hexdigest()[:10],
            "paragraph_index": pi,
            "compound_label": label,
            "compound_labels": labels,
            "compound_label_source": label_source,
            "raw_text": ms_text or None,
            "paragraph_text": para_norm,
            "source_text": para,
            "span": [s, e],
            "page": page,
            "bbox": list(bbox) if bbox is not None else None,
            "doc_id": doc_id,
            "paper_id": paper_id,
            "source_locator": source_locator,
            "records": recs,
            "n_hrms": sum(1 for r in recs if r.get("is_high_res")),
            "n_low_res": sum(1 for r in recs if r.get("record_type") == "LOW_RES_MS"),
        })
    return blocks


# ---------------------------------------------------------------------------
# RDKit-derived neutral formula / exact mass
# ---------------------------------------------------------------------------

def formula_and_exact_mass(smiles: str) -> dict[str, Any]:
    """Compute neutral formula and monoisotopic exact mass from a SMILES.

    Uses RDKit to parse the SMILES.  Element counts come from the explicit-H
    molecule; the neutral exact mass is the sum of neutral-atom monoisotopic
    masses (electron mass ignored).  Raises ValueError for an invalid SMILES.
    """
    if not isinstance(smiles, str) or not smiles.strip():
        raise ValueError("SMILES must be a non-empty string")
    try:
        from rdkit import Chem
        from rdkit.Chem import Descriptors, rdMolDescriptors
    except Exception as exc:  # pragma: no cover - environment guard
        raise RuntimeError("RDKit is required for HRMS mass computation") from exc
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        raise ValueError(f"invalid SMILES: {smiles!r}")
    mol_h = Chem.AddHs(mol)
    counts = Counter(a.GetSymbol() for a in mol_h.GetAtoms())
    formula = _hill_formula(counts)
    try:
        exact_mass = _formula_mass(counts)
    except ValueError:
        exact_mass = float(Descriptors.ExactMolWt(mol))
    rd_formula = rdMolDescriptors.CalcMolFormula(mol)
    return {
        "smiles": smiles,
        "canonical_smiles": Chem.MolToSmiles(mol, isomericSmiles=True),
        "neutral_formula": formula,
        "neutral_exact_mass": round(exact_mass, 10),
        "formal_charge": int(Chem.GetFormalCharge(mol)),
        "rdkit_formula": rd_formula,
        "atom_counts": {el: int(n) for el, n in counts.items()},
    }


# ---------------------------------------------------------------------------
# Candidate verification
# ---------------------------------------------------------------------------

def _adduct_for_record(rec: Mapping[str, Any]) -> dict[str, Any]:
    """Resolve adduct metadata from a parsed record (recompute if absent)."""
    ion_type = rec.get("ion_type")
    shift = rec.get("adduct_formula_shift")
    charge = rec.get("adduct_charge")
    mass_shift = rec.get("adduct_mass_shift")
    known = rec.get("adduct_known")
    if shift is not None and charge:
        return {"ion_type": ion_type, "adduct_formula_shift": shift,
                "adduct_charge": int(charge),
                "adduct_mass_shift": mass_shift,
                "adduct_known": True if known is None else bool(known)}
    if ion_type:
        parsed = _parse_adduct_token(ion_type)
        if parsed is not None:
            return parsed
    return {"ion_type": None, "adduct_formula_shift": None,
            "adduct_charge": None, "adduct_mass_shift": None, "adduct_known": None}


def _apply_shift(neutral: Mapping[str, int], shift: Mapping[str, int] | None) -> dict[str, int] | None:
    if shift is None:
        return None
    out = Counter(neutral)
    for el, n in shift.items():
        out[el] += int(n)
    out = {el: n for el, n in out.items() if n > 0}
    if any(n < 0 for n in out.values()):
        return None
    return out


def _ion_mz_from_counts(counts: Mapping[str, int], charge: int, electron_corrected: bool) -> float:
    z = abs(int(charge)) or 1
    m = _formula_mass(counts)
    if electron_corrected:
        m -= int(charge) * ELECTRON_MASS
    return m / z


def _evaluate_hrms_record(rec: Mapping[str, Any], mol: Mapping[str, Any], *,
                          tolerance_da: float, tolerance_ppm: float,
                          tolerance_mode: str, electron_corrected: bool) -> dict[str, Any]:
    out = dict(rec)
    flags: list[str] = list(out.get("flags") or [])
    neutral_counts = dict(mol["atom_counts"])
    neutral_formula = mol["neutral_formula"]
    adduct = _adduct_for_record(rec)
    ion_type = adduct.get("ion_type") or out.get("ion_type")
    charge = adduct.get("adduct_charge") or out.get("adduct_charge") or 1
    shift = adduct.get("adduct_formula_shift")
    if shift is None:
        shift = out.get("adduct_formula_shift")
    if not ion_type and out.get("ion_type") is None:
        # No adduct annotation: assume the neutral/radical ion [M]+ and flag it.
        ion_type = "[M]+"
        charge = 1
        shift = {}
        flags.append("ADDUCT_INFERRED")
    expected_counts = _apply_shift(neutral_counts, shift) if shift is not None else None
    expected_formula: str | None = None
    expected_mz: float | None = None
    expected_source: str | None = "smiles+adduct"
    if expected_counts is not None:
        try:
            expected_formula = _hill_formula(expected_counts)
            expected_mz = _ion_mz_from_counts(expected_counts, int(charge), electron_corrected)
        except ValueError:
            expected_counts = None
    if expected_counts is None:
        # Unsupported adduct: can only test the reported formula's mass, not the
        # SMILES-to-ion relationship.  Never claim HRMS_MATCH this way.
        rep = out.get("formula")
        rep_counts = parse_formula(rep) if rep else None
        if rep_counts:
            expected_counts = rep_counts
            expected_formula = _hill_formula(rep_counts)
            expected_mz = _ion_mz_from_counts(rep_counts, int(charge), electron_corrected)
            expected_source = "reported_formula"
            flags.append("ADDUCT_UNSUPPORTED")
        else:
            expected_formula = None
            expected_mz = None
            expected_source = None
            flags.append("ADDUCT_UNSUPPORTED")

    found = out.get("found")
    calcd = out.get("calcd")
    delta_da = delta_ppm = calcd_delta_da = calcd_delta_ppm = None
    found_ok = calcd_ok = None
    if expected_mz is not None and expected_mz > 0:
        if found is not None:
            delta_da = float(found) - expected_mz
            delta_ppm = delta_da / expected_mz * 1e6
            found_ok = _tolerance_pass(delta_da, expected_mz, tolerance_da,
                                       tolerance_ppm, tolerance_mode)
        if calcd is not None:
            calcd_delta_da = float(calcd) - expected_mz
            calcd_delta_ppm = calcd_delta_da / expected_mz * 1e6
            calcd_ok = _tolerance_pass(calcd_delta_da, expected_mz, tolerance_da,
                                       tolerance_ppm, tolerance_mode)

    formula_relation = None
    formula_ok = None
    rep = out.get("formula")
    if rep:
        rep_counts = parse_formula(rep)
        if rep_counts is None:
            formula_ok = False
            formula_relation = "unparseable"
            flags.append("FORMULA_MISMATCH")
        elif expected_source == "reported_formula":
            formula_ok = True
            formula_relation = "reported"
        else:
            key_rep = _formula_key(rep_counts)
            if key_rep == _formula_key(expected_counts or {}):
                formula_ok = True
                formula_relation = "ion"
            elif key_rep == _formula_key(neutral_counts):
                formula_ok = True
                formula_relation = "neutral"
                if _formula_key(expected_counts or {}) != _formula_key(neutral_counts):
                    flags.append("FORMULA_AS_NEUTRAL")
            else:
                formula_ok = False
                formula_relation = "mismatch"
                flags.append("FORMULA_MISMATCH")

    has_number = found is not None or calcd is not None
    mass_ok = (found_ok is not False) and (calcd_ok is not False) and has_number
    if mass_ok and expected_source == "reported_formula":
        mass_ok = False

    if found is not None and calcd is not None and calcd:
        pair_delta = found - calcd
        if not _tolerance_pass(pair_delta, calcd, tolerance_da, tolerance_ppm, tolerance_mode):
            flags.append("CALCD_FOUND_DISAGREE")
        out["reported_delta_da"] = pair_delta
        out["reported_delta_ppm"] = pair_delta / calcd * 1e6
    else:
        out["reported_delta_da"] = None
        out["reported_delta_ppm"] = None

    if not has_number:
        status, reason = STATUS_HRMS_MISMATCH, "no_mass_value"
    elif expected_mz is None:
        status, reason = STATUS_HRMS_MISMATCH, "no_expected_mass"
    elif "ADDUCT_UNSUPPORTED" in flags:
        status, reason = STATUS_HRMS_MISMATCH, "adduct_unsupported"
    elif not mass_ok:
        if found_ok is False:
            status, reason = STATUS_HRMS_MISMATCH, "found_mass_out_of_tolerance"
        elif calcd_ok is False:
            status, reason = STATUS_HRMS_MISMATCH, "calcd_mass_out_of_tolerance"
        else:
            status, reason = STATUS_HRMS_MISMATCH, "mass_mismatch"
    elif formula_ok is False:
        status, reason = STATUS_HRMS_MISMATCH, "formula_mismatch"
    else:
        status = STATUS_HRMS_MATCH
        if found is not None and calcd is not None:
            reason = "exact_mass_calcd_and_found_match"
        elif found is not None:
            reason = "exact_mass_found_match"
        else:
            reason = "exact_mass_calcd_match"
        if formula_ok is None:
            flags.append("FORMULA_MISSING")

    out.update({
        "status": status,
        "status_reason": reason,
        "status_basis": "candidate_smiles_verification",
        "is_high_res": True,
        "ion_type": ion_type,
        "expected_formula": expected_formula,
        "expected_mz": round(expected_mz, 8) if expected_mz is not None else None,
        "expected_mz_source": expected_source,
        "expected_formula_matches_reported": formula_ok,
        "formula_relation": formula_relation,
        "delta_da": delta_da,
        "delta_ppm": delta_ppm,
        "calcd_delta_da": calcd_delta_da,
        "calcd_delta_ppm": calcd_delta_ppm,
        "found_ok": found_ok,
        "calcd_ok": calcd_ok,
        "mass_within_tolerance": bool(mass_ok),
        "within_tolerance": bool(mass_ok and formula_ok is not False),
        "flags": sorted(set(flags)),
        "neutral_formula": neutral_formula,
        "neutral_exact_mass": mol["neutral_exact_mass"],
    })
    return out


def _evaluate_low_res_record(rec: Mapping[str, Any], mol: Mapping[str, Any] | None, *,
                             electron_corrected: bool) -> dict[str, Any]:
    out = dict(rec)
    flags: list[str] = list(out.get("flags") or [])
    out["status"] = STATUS_LOW_RES_MS_ONLY
    out["status_reason"] = "low_resolution_nominal_ms_only"
    out["status_basis"] = "nominal_mz_only"
    out["is_high_res"] = False
    out["expected_mz"] = None
    out["expected_formula"] = None
    out["nominal_match"] = None
    out["expected_mz_source"] = None
    if mol is not None:
        out["neutral_formula"] = mol["neutral_formula"]
        out["neutral_exact_mass"] = mol["neutral_exact_mass"]
        adduct = _adduct_for_record(rec)
        shift = adduct.get("adduct_formula_shift")
        charge = adduct.get("adduct_charge") or out.get("adduct_charge")
        ion_type = adduct.get("ion_type") or out.get("ion_type")
        if shift is not None and charge and ion_type:
            ec = _apply_shift(dict(mol["atom_counts"]), shift)
            if ec is not None:
                try:
                    exp = _ion_mz_from_counts(ec, int(charge), electron_corrected)
                    out["expected_formula"] = _hill_formula(ec)
                    out["expected_mz"] = round(exp, 8)
                    out["expected_mz_source"] = "smiles+adduct"
                    found = out.get("found")
                    if found is not None:
                        dd = float(found) - exp
                        out["delta_da"] = dd
                        out["delta_ppm"] = dd / exp * 1e6
                        out["nominal_match"] = abs(dd) <= 0.5
                    flags.append("LOW_RES_NOMINAL_CHECK_ONLY")
                except ValueError:
                    pass
        elif not ion_type:
            flags.append("ADDUCT_MISSING")
    out["flags"] = sorted(set(flags))
    return out


def summarize_hrms_status(records: Iterable[Mapping[str, Any]]) -> str:
    """Aggregate the four-value status class from already parsed records."""
    recs = list(records or [])
    hrms = [r for r in recs if r.get("is_high_res") or r.get("record_type") == "HRMS"]
    if hrms:
        if any(r.get("status") == STATUS_HRMS_MATCH for r in hrms):
            return STATUS_HRMS_MATCH
        return STATUS_HRMS_MISMATCH
    if any(r.get("record_type") == "LOW_RES_MS" or r.get("status") == STATUS_LOW_RES_MS_ONLY for r in recs):
        return STATUS_LOW_RES_MS_ONLY
    return STATUS_MS_MISSING


def _coerce_records(records_or_text: Any, *, page: Any, bbox: Any, doc_id: Any,
                    paper_id: Any, source_locator: Any,
                    tolerance_da: float, tolerance_ppm: float,
                    tolerance_mode: str) -> list[dict[str, Any]]:
    if records_or_text is None:
        return []
    if isinstance(records_or_text, str):
        return parse_hrms_records(records_or_text, page=page, bbox=bbox, doc_id=doc_id,
                                  paper_id=paper_id, source_locator=source_locator,
                                  tolerance_da=tolerance_da, tolerance_ppm=tolerance_ppm,
                                  tolerance_mode=tolerance_mode)
    if isinstance(records_or_text, Mapping):
        if "records" in records_or_text and isinstance(records_or_text.get("records"), Sequence):
            return [dict(r) for r in records_or_text["records"] if isinstance(r, Mapping)]
        if "status" in records_or_text and "raw_text" in records_or_text:
            return [dict(records_or_text)]
        if "record_type" in records_or_text or "ion_type" in records_or_text or "found" in records_or_text:
            return [dict(records_or_text)]
        raise TypeError("mapping passed to verify_hrms is not a record or result with 'records'")
    if isinstance(records_or_text, Sequence):
        out = []
        for r in records_or_text:
            if not isinstance(r, Mapping):
                raise TypeError("each record must be a mapping")
            out.append(dict(r))
        return out
    raise TypeError("records_or_text must be text, a record list or a record/result mapping")


def verify_hrms(smiles: str, records_or_text: Any, *,
                tolerance_da: float = DEFAULT_TOLERANCE_DA,
                tolerance_ppm: float = DEFAULT_TOLERANCE_PPM,
                tolerance_mode: str = DEFAULT_TOLERANCE_MODE,
                electron_corrected: bool = False,
                page: Any = None, bbox: Any = None,
                doc_id: Any = None, paper_id: Any = None,
                source_locator: Any = None) -> dict[str, Any]:
    """Verify parsed HRMS/MS records (or raw text) against a candidate SMILES.

    Parameters
    ----------
    smiles:
        Candidate product SMILES; RDKit-derived neutral formula + exact mass.
        A value that RDKit cannot parse raises ValueError.
    records_or_text:
        Raw text to parse, a list of records from parse_hrms_records, a single
        record dict, or a previous verify result (its records list).
    tolerance_da, tolerance_ppm, tolerance_mode:
        Match tolerance; default 0.005 Da or 5 ppm (mode "any").
    electron_corrected:
        False (default) = neutral-atom-sum adduct convention (electron mass
        ignored).  True subtracts z*me for positive ions.

    Returns
    -------
    dict with status (HRMS_MATCH | HRMS_MISMATCH | LOW_RES_MS_ONLY | MS_MISSING),
    selected_record and per-record records (all evaluated), neutral_formula,
    neutral_exact_mass, expected_formula, expected_mz, ion_type, formula, calcd,
    found, delta_da, delta_ppm, raw_text, page, bbox, evidence and
    tolerance/convention metadata.

    Notes
    -----
    * If any high-resolution record exists it decides the status: MATCH if at
      least one HRMS record matches, otherwise MISMATCH.  Low-resolution-only
      evidence is always LOW_RES_MS_ONLY and is never promoted to HRMS_MATCH.
    * When multiple HRMS records exist, the first matching one is selected;
      otherwise the closest (smallest |delta_da|) HRMS record is reported.
    """
    if tolerance_mode not in {"any", "all"}:
        raise ValueError("tolerance_mode must be 'any' or 'all'")
    if not isinstance(smiles, str) or not smiles.strip():
        raise ValueError("smiles must be a non-empty string")

    mol = formula_and_exact_mass(smiles)
    raw_records = _coerce_records(records_or_text, page=page, bbox=bbox,
                                  doc_id=doc_id, paper_id=paper_id,
                                  source_locator=source_locator,
                                  tolerance_da=tolerance_da,
                                  tolerance_ppm=tolerance_ppm,
                                  tolerance_mode=tolerance_mode)

    evaluated: list[dict[str, Any]] = []
    for r in raw_records:
        if r.get("record_type") == "MS_MISSING":
            continue
        is_high = bool(r.get("is_high_res")) or r.get("record_type") == "HRMS" or (
            r.get("record_type") not in {"LOW_RES_MS", "MS_MISSING"}
            and (r.get("calcd") is not None or "." in str(r.get("found") or ""))
        )
        if is_high:
            ev = _evaluate_hrms_record(r, mol, tolerance_da=tolerance_da,
                                       tolerance_ppm=tolerance_ppm,
                                       tolerance_mode=tolerance_mode,
                                       electron_corrected=electron_corrected)
        else:
            ev = _evaluate_low_res_record(r, mol, electron_corrected=electron_corrected)
        evaluated.append(ev)

    hrms_evals = [r for r in evaluated if r.get("is_high_res")]
    low_evals = [r for r in evaluated if not r.get("is_high_res")]

    selected: dict[str, Any] | None = None
    selected_index: int | None = None
    flags: list[str] = []
    if hrms_evals:
        matches = [r for r in hrms_evals if r.get("status") == STATUS_HRMS_MATCH]
        if matches:
            status = STATUS_HRMS_MATCH
            selected = matches[0]
        else:
            status = STATUS_HRMS_MISMATCH
            def _score(r: Mapping[str, Any]) -> float:
                d = r.get("delta_da")
                if d is None:
                    d = r.get("calcd_delta_da")
                return abs(float(d)) if d is not None else float("inf")
            selected = min(hrms_evals, key=_score)
        selected_index = evaluated.index(selected)
        if len(hrms_evals) > 1:
            flags.append("MULTIPLE_HRMS_RECORDS")
            if len(matches) > 1:
                flags.append("MULTIPLE_HRMS_MATCHES")
    elif low_evals:
        status = STATUS_LOW_RES_MS_ONLY
        # Prefer the nominal-matching record when a SMILES was supplied; this
        # makes full-document low-res text useful without changing the status
        # (LOW_RES_MS_ONLY is never promoted to HRMS_MATCH).
        scored_low = [r for r in low_evals if r.get("delta_da") is not None]
        if scored_low:
            selected = min(scored_low, key=lambda r: abs(float(r["delta_da"])))
        else:
            selected = low_evals[0]
        selected_index = evaluated.index(selected)
        flags.append("LOW_RES_ONLY")
    else:
        status = STATUS_MS_MISSING
        flags.append("NO_MS_EVIDENCE")

    for r in evaluated:
        flags.extend(r.get("flags") or [])

    base = {
        "status": status,
        "smiles": smiles,
        "canonical_smiles": mol["canonical_smiles"],
        "neutral_formula": mol["neutral_formula"],
        "neutral_exact_mass": mol["neutral_exact_mass"],
        "formal_charge": mol["formal_charge"],
        "tolerance_da": tolerance_da,
        "tolerance_ppm": tolerance_ppm,
        "tolerance_mode": tolerance_mode,
        "convention": "electron_corrected" if electron_corrected else "electron_ignored",
        "electron_corrected": bool(electron_corrected),
        "n_records": len(evaluated),
        "n_hrms_records": len(hrms_evals),
        "n_low_res_records": len(low_evals),
        "records": evaluated,
        "hrms_records": hrms_evals,
        "low_res_records": low_evals,
        "selected_record_index": selected_index,
        "selected_record": selected,
        "flags": sorted(set(flags)),
    }
    if selected is not None:
        base.update({
            "status_reason": selected.get("status_reason"),
            "ion_type": selected.get("ion_type"),
            "formula": selected.get("formula"),
            "calcd": selected.get("calcd"),
            "found": selected.get("found"),
            "mz": selected.get("mz"),
            "delta_da": selected.get("delta_da"),
            "delta_ppm": selected.get("delta_ppm"),
            "calcd_delta_da": selected.get("calcd_delta_da"),
            "calcd_delta_ppm": selected.get("calcd_delta_ppm"),
            "found_ok": selected.get("found_ok"),
            "calcd_ok": selected.get("calcd_ok"),
            "expected_mz": selected.get("expected_mz"),
            "expected_formula": selected.get("expected_formula"),
            "formula_relation": selected.get("formula_relation"),
            "formula_matches": selected.get(
                "expected_formula_matches_reported",
                selected.get("formula_relation") in {"ion", "neutral"} if selected.get("formula") else None,
            ),
            "raw_text": selected.get("raw_text"),
            "source_text": selected.get("source_text"),
            "page": selected.get("page"),
            "bbox": selected.get("bbox"),
            "doc_id": selected.get("doc_id"),
            "paper_id": selected.get("paper_id"),
            "source_locator": selected.get("source_locator"),
            "evidence": selected.get("evidence"),
            "record_id": selected.get("record_id"),
            "compound_label": selected.get("compound_label"),
            "nominal_match": selected.get("nominal_match"),
            "mass_within_tolerance": selected.get("mass_within_tolerance"),
            "within_tolerance": selected.get("within_tolerance"),
        })
    else:
        base.update({
            "status_reason": "no_ms_evidence" if status == STATUS_MS_MISSING else None,
            "ion_type": None, "formula": None, "calcd": None, "found": None,
            "mz": None, "delta_da": None, "delta_ppm": None,
            "calcd_delta_da": None, "calcd_delta_ppm": None,
            "found_ok": None, "calcd_ok": None,
            "expected_mz": None, "expected_formula": None,
            "formula_relation": None, "formula_matches": None,
            "raw_text": None, "source_text": None, "page": page,
            "bbox": list(bbox) if bbox is not None else None,
            "doc_id": doc_id, "paper_id": paper_id,
            "source_locator": source_locator, "evidence": None,
            "record_id": None, "compound_label": None, "nominal_match": None,
            "mass_within_tolerance": None,
            "within_tolerance": False,
        })
    return base


# ---------------------------------------------------------------------------
# Layout.json extraction (page/bbox aware; joins blocks split mid-clause)
# ---------------------------------------------------------------------------

def _iter_layout_pages(layout: Any) -> list[dict[str, Any]]:
    if isinstance(layout, (str, Path)):
        obj = json.loads(Path(layout).read_text(encoding="utf-8"))
    elif isinstance(layout, Mapping):
        obj = layout
    else:
        raise TypeError("layout must be a layout dict or a path to layout.json")
    if isinstance(obj, Mapping):
        pages = obj.get("pages")
        if pages is None and isinstance(obj.get("layout"), Mapping):
            pages = obj["layout"].get("pages")
        if pages is not None:
            return list(pages)
    if isinstance(obj, Sequence) and not isinstance(obj, (str, bytes)):
        return list(obj)
    raise ValueError("no 'pages' found in layout")


def _bbox_union(boxes: Iterable[Sequence[float]]) -> list[float] | None:
    vals = [list(map(float, b[:4])) for b in boxes if b is not None and len(b) >= 4]
    if not vals:
        return None
    return [min(v[0] for v in vals), min(v[1] for v in vals),
            max(v[2] for v in vals), max(v[3] for v in vals)]


def parse_hrms_layout(layout: Any, *, doc_id: Any = None, paper_id: Any = None,
                      pages: Iterable[int] | None = None,
                      tolerance_da: float = DEFAULT_TOLERANCE_DA,
                      tolerance_ppm: float = DEFAULT_TOLERANCE_PPM,
                      tolerance_mode: str = DEFAULT_TOLERANCE_MODE,
                      electron_corrected: bool = False,
                      smiles: str | None = None) -> list[dict[str, Any]]:
    """Extract HRMS / low-res MS records from a ChemEx layout.json.

    layout may be a parsed mapping or a path.  Blocks on the same page are
    joined in reading order, so an HRMS clause split across layout blocks
    (common: "... calcd for" | "C21H21O4N2 365.1496; found: 365.1488.") is
    recovered.  Each record gets the page number and the union bbox of the
    blocks it spans, plus block_indices and a source_locator.
    """
    pages_list = _iter_layout_pages(layout)
    wanted = set(int(p) for p in pages) if pages is not None else None
    out: list[dict[str, Any]] = []
    for pg in pages_list:
        page_no = pg.get("page")
        if wanted is not None and int(page_no) not in wanted:
            continue
        blocks = pg.get("blocks") or []
        blocks = [b for b in blocks if str(b.get("text") or "").strip()]
        if not blocks:
            continue
        parts: list[str] = []
        ranges: list[tuple[int, int, int]] = []
        pos = 0
        for bi, b in enumerate(blocks):
            if parts:
                parts.append(" ")
                pos += 1
            bt = str(b.get("text") or "")
            s = pos
            parts.append(bt)
            pos += len(bt)
            ranges.append((s, pos, bi))
        page_text = "".join(parts)
        norm, origin = _normalise_with_origin(page_text)
        recs_n = _scan_hrms(norm, tolerance_da, tolerance_ppm, tolerance_mode)
        low_n = _scan_low_res(norm)
        hspans = [tuple(r["span"]) for r in recs_n]
        low_n = [r for r in low_n if not any(r["span"][0] < he and r["span"][1] > hs for hs, he in hspans)]
        merged = sorted(recs_n + low_n, key=lambda r: (r["span"][0], r["span"][1]))
        page_records: list[dict[str, Any]] = []
        for rec in merged:
            ns, ne = rec["span"]
            os_ = origin[ns]
            oe_ = origin[ne - 1] + 1
            hit = [bi for (bs, be, bi) in ranges if bs < oe_ and be > os_]
            hit_blocks = [blocks[bi] for bi in sorted(set(hit))]
            bbox = _bbox_union(b.get("bbox") for b in hit_blocks)
            loc = f"page {page_no} block(s) {','.join(str(bi) for bi in sorted(set(hit)))}"
            dec = _decorate_record(rec, start=ns, end=ne, text=page_text,
                                   origin=origin, page=page_no, bbox=bbox,
                                   doc_id=doc_id, paper_id=paper_id,
                                   source_locator=loc)
            dec["block_indices"] = sorted(set(hit))
            dec["layout_page"] = page_no
            dec["evidence"]["block_indices"] = dec["block_indices"]
            page_records.append(dec)
        for i, rec in enumerate(page_records):
            rec["index"] = len(out) + i
            rec["record_index"] = rec["index"]
            out.append(rec)

    if smiles is not None and out:
        result = verify_hrms(smiles, out, tolerance_da=tolerance_da,
                             tolerance_ppm=tolerance_ppm,
                             tolerance_mode=tolerance_mode,
                             electron_corrected=electron_corrected)
        return result["records"]
    return out


def _main(argv: list[str] | None = None) -> int:  # pragma: no cover - tiny CLI helper
    """Ad-hoc CLI: python -m chemex.hrms [--smiles SMILES] <text-file>."""
    import argparse
    import sys

    ap = argparse.ArgumentParser(description="Parse/verify HRMS text")
    ap.add_argument("text", nargs="?", help="text file (UTF-8) or '-' for stdin")
    ap.add_argument("--smiles", help="candidate product SMILES")
    ap.add_argument("--tolerance-da", type=float, default=DEFAULT_TOLERANCE_DA)
    ap.add_argument("--tolerance-ppm", type=float, default=DEFAULT_TOLERANCE_PPM)
    ap.add_argument("--electron-corrected", action="store_true")
    ap.add_argument("--json", action="store_true", help="dump JSON")
    args = ap.parse_args(argv)
    if args.text in (None, "-"):
        text = sys.stdin.read()
    else:
        text = Path(args.text).read_text(encoding="utf-8")
    if args.smiles:
        result = verify_hrms(args.smiles, text, tolerance_da=args.tolerance_da,
                             tolerance_ppm=args.tolerance_ppm,
                             electron_corrected=args.electron_corrected)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        else:
            print(result["status"], result.get("raw_text"))
        return 0 if result["status"] in (STATUS_HRMS_MATCH, STATUS_LOW_RES_MS_ONLY) else 1
    recs = parse_hrms_records(text, tolerance_da=args.tolerance_da,
                              tolerance_ppm=args.tolerance_ppm)
    if args.json:
        print(json.dumps(recs, ensure_ascii=False, indent=2, default=str))
    else:
        for r in recs:
            print(r.get("status"), r.get("ion_type"), r.get("formula"), r.get("calcd"), r.get("found"), r.get("raw_text"))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main())
