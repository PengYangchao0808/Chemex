from __future__ import annotations
import re
from collections import Counter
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
    return element_counts(s, require_mass=True)


def element_counts(s: str, *, require_mass: bool) -> dict[str, int] | None:
    """Count atoms after the caller has stripped its own charge notation."""
    if not s or not re.fullmatch(r"(?:[A-Z][a-z]?\d*)+", s):
        return None
    counts: Counter[str] = Counter()
    for m in re.finditer(r"([A-Z][a-z]?)(\d*)", s):
        sym, num = m.group(1), m.group(2)
        if require_mass and sym not in ELEMENT_MASSES:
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
