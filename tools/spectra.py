from __future__ import annotations
import hashlib
import re
from collections import Counter
from typing import Any, Iterable, Mapping, Sequence
from chemex.tools.mass import (
    STATUS_HRMS_MATCH,
    STATUS_HRMS_MISMATCH,
    STATUS_LOW_RES_MS_ONLY,
    _ADDUCT_TOKEN_RE,
    _ANY_HRMS_START_RE,
    _EXACT_MASS_START_RE,
    _HRMS_KEYWORD_RE,
    _HRMS_MAX_CLAUSE,
    _MASS_TOKEN_RE,
    _find_adduct_in_clause,
    _find_formula_in_clause,
    _formula_mass,
    _hill_formula,
    _normalise_text,
    _parse_adduct_token,
    _role_for_token,
)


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
