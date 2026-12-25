from __future__ import annotations
import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
from chemex.tools.mass import (
    DEFAULT_MARGINAL_PPM,
    DEFAULT_TOLERANCE_DA,
    DEFAULT_TOLERANCE_MODE,
    DEFAULT_TOLERANCE_PPM,
    ELECTRON_MASS,
    STATUS_AUTHOR_SI_FORMULA_TYPO,
    STATUS_HRMS_MATCH,
    STATUS_HRMS_MISMATCH,
    STATUS_LOW_RES_MS_ONLY,
    STATUS_MARGINAL_MASS,
    STATUS_MS_MISSING,
    _formula_key,
    _formula_mass,
    _hill_formula,
    _normalise_with_origin,
    _parse_adduct_token,
    _adduct_for_record,
    _apply_shift,
    _ion_mz_from_counts,
    _check_formula_self_consistent,
    _match_isotope_peak,
    parse_formula,
)
from chemex.tools.spectra import (
    _decorate_record,
    _record_id,
    _scan_hrms,
    _scan_low_res,
    _tolerance_pass,
    formula_and_exact_mass,
)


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
# Candidate verification
# ---------------------------------------------------------------------------

def _evaluate_hrms_record(rec: Mapping[str, Any], mol: Mapping[str, Any], *,
                          tolerance_da: float, tolerance_ppm: float,
                          tolerance_mode: str, electron_corrected: bool,
                          match_isotopes: bool = True,
                          include_isotope_extensions: bool = False,
                          marginal_ppm: float | None = DEFAULT_MARGINAL_PPM,
                          detect_author_typo: bool = False) -> dict[str, Any]:
    out = dict(rec)
    flags: list[str] = list(out.get("flags") or [])
    neutral_counts = dict(mol["atom_counts"])
    neutral_formula = mol["neutral_formula"]
    adduct = _adduct_for_record(rec)
    ion_type = adduct.get("ion_type") or out.get("ion_type")
    charge = adduct.get("adduct_charge") or out.get("adduct_charge") or 1
    mult = int(adduct.get("adduct_mult") or out.get("adduct_mult") or 1)
    shift = adduct.get("adduct_formula_shift")
    if shift is None:
        shift = out.get("adduct_formula_shift")
    if not ion_type and out.get("ion_type") is None:
        # No adduct annotation: assume the neutral/radical ion [M]+ and flag it.
        ion_type = "[M]+"
        charge = 1
        mult = 1
        shift = {}
        flags.append("ADDUCT_INFERRED")
    expected_counts = _apply_shift(neutral_counts, shift, mult=mult)
    expected_formula: str | None = None
    expected_mz: float | None = None
    expected_source: str | None = "smiles+adduct"
    if expected_counts is not None:
        try:
            expected_mz = _ion_mz_from_counts(expected_counts, int(charge), electron_corrected)
            expected_formula = _hill_formula(expected_counts)
        except ValueError:
            expected_counts = None
    rep = out.get("formula")
    rep_counts = parse_formula(rep) if rep else None
    if expected_counts is None:
        # Unsupported adduct: can only test the reported formula's mass, not the
        # SMILES-to-ion relationship.  Never claim HRMS_MATCH this way.
        flags.append("ADDUCT_UNSUPPORTED")
        if rep_counts:
            expected_counts = rep_counts
            expected_formula = _hill_formula(rep_counts)
            expected_mz = _ion_mz_from_counts(rep_counts, int(charge), electron_corrected)
            expected_source = "reported_formula"
        else:
            expected_source = None

    found = out.get("found")
    calcd = out.get("calcd")
    delta_da = delta_ppm = calcd_delta_da = calcd_delta_ppm = None
    found_ok = calcd_ok = None
    isotope_peak: str | None = None
    isotope_shift_da: float | None = None
    isotope_expected_mz: float | None = None
    monoisotopic_expected_mz = expected_mz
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
        # If monoisotopic fails, check heavy/light isotope peaks (81Br/37Cl M+2/M+4, 10B M-1).
        if (
            match_isotopes
            and expected_source == "smiles+adduct"
            and expected_counts is not None
            and (found_ok is False or calcd_ok is False)
        ):
            iso_hit = _match_isotope_peak(
                expected_counts, expected_mz, int(charge),
                found=found, calcd=calcd,
                tolerance_da=tolerance_da, tolerance_ppm=tolerance_ppm,
                tolerance_mode=tolerance_mode,
                include_extensions=include_isotope_extensions,
            )
            if iso_hit is not None:
                peak, f_da, f_ppm, f_ok, c_da, c_ppm, c_ok = iso_hit
                isotope_peak = peak["isotope_peak"]
                isotope_shift_da = float(peak["mass_shift_da"])
                isotope_expected_mz = float(peak["mz"])
                expected_mz = isotope_expected_mz
                delta_da, delta_ppm, found_ok = f_da, f_ppm, f_ok
                calcd_delta_da, calcd_delta_ppm, calcd_ok = c_da, c_ppm, c_ok
                flags.append(f"ISOTOPE_PEAK_MATCH:{isotope_peak}")

    formula_relation = None
    formula_ok = None
    if rep:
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
                # The ion equality case was handled above.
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

    marginal_mass = False
    author_si_formula_typo = False
    obs_formula_expected_mz: float | None = None
    obs_formula_calcd_ppm: float | None = None

    if not has_number:
        status, reason = STATUS_HRMS_MISMATCH, "no_mass_value"
    elif expected_mz is None:
        status, reason = STATUS_HRMS_MISMATCH, "no_expected_mass"
    elif "ADDUCT_UNSUPPORTED" in flags:
        status, reason = STATUS_HRMS_MISMATCH, "adduct_unsupported"
    elif not mass_ok:
        use_marginal = (
            marginal_ppm is not None
            and float(marginal_ppm) > float(tolerance_ppm)
            and float(tolerance_ppm) >= 5.0
        )
        ppm_vals = [abs(v) for v in (delta_ppm, calcd_delta_ppm) if v is not None]
        if use_marginal and ppm_vals and max(ppm_vals) <= float(marginal_ppm) and formula_ok is not False:
            status, reason = STATUS_MARGINAL_MASS, "mass_in_marginal_5_to_10_ppm_window"
            marginal_mass = True
            flags.append("MARGINAL_MASS")
        elif found_ok is False:
            status, reason = STATUS_HRMS_MISMATCH, "found_mass_out_of_tolerance"
        elif calcd_ok is False:
            status, reason = STATUS_HRMS_MISMATCH, "calcd_mass_out_of_tolerance"
        else:
            status, reason = STATUS_HRMS_MISMATCH, "mass_mismatch"
    elif formula_ok is False:
        if (
            detect_author_typo
            and rep_counts is not None
            and calcd is not None
            and found is not None
            and found_ok is True
            and calcd_ok is True
        ):
            consistent, obs_formula_expected_mz, obs_formula_calcd_ppm = _check_formula_self_consistent(
                rep_counts, shift, int(charge), float(calcd), float(tolerance_ppm), electron_corrected
            )
            if not consistent:
                author_si_formula_typo = True
                status, reason = STATUS_AUTHOR_SI_FORMULA_TYPO, "author_reported_formula_inconsistent_with_calcd"
                flags.append("AUTHOR_SI_FORMULA_TYPO")
            else:
                status, reason = STATUS_HRMS_MISMATCH, "formula_mismatch"
        else:
            status, reason = STATUS_HRMS_MISMATCH, "formula_mismatch"
    else:
        status = STATUS_HRMS_MATCH
        if isotope_peak:
            reason = f"exact_mass_isotope_match:{isotope_peak}"
        elif found is not None and calcd is not None:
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
        "adduct_mult": mult,
        "expected_formula": expected_formula,
        "expected_mz": round(expected_mz, 8) if expected_mz is not None else None,
        "monoisotopic_expected_mz": round(monoisotopic_expected_mz, 8) if monoisotopic_expected_mz is not None else None,
        "expected_mz_source": expected_source,
        "expected_formula_matches_reported": formula_ok,
        "formula_relation": formula_relation,
        "isotope_peak": isotope_peak,
        "isotope_shift_da": round(isotope_shift_da, 8) if isotope_shift_da is not None else None,
        "isotope_expected_mz": round(isotope_expected_mz, 8) if isotope_expected_mz is not None else None,
        "marginal_mass": marginal_mass,
        "author_si_formula_typo": author_si_formula_typo,
        "observed_formula_expected_mz": round(obs_formula_expected_mz, 8) if obs_formula_expected_mz is not None else None,
        "observed_formula_calcd_delta_ppm": round(obs_formula_calcd_ppm, 3) if obs_formula_calcd_ppm is not None else None,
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
    """Aggregate the status class from already parsed/evaluated records."""
    recs = list(records or [])
    hrms = [r for r in recs if r.get("is_high_res") or r.get("record_type") == "HRMS"]
    if hrms:
        if any(r.get("status") == STATUS_HRMS_MATCH for r in hrms):
            return STATUS_HRMS_MATCH
        if any(r.get("status") == STATUS_AUTHOR_SI_FORMULA_TYPO for r in hrms):
            return STATUS_AUTHOR_SI_FORMULA_TYPO
        if any(r.get("status") == STATUS_MARGINAL_MASS for r in hrms):
            return STATUS_MARGINAL_MASS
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
                match_isotopes: bool = True,
                include_isotope_extensions: bool = False,
                marginal_ppm: float | None = DEFAULT_MARGINAL_PPM,
                detect_author_typo: bool = False,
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
                                       electron_corrected=electron_corrected,
                                       match_isotopes=match_isotopes,
                                       include_isotope_extensions=include_isotope_extensions,
                                       marginal_ppm=marginal_ppm,
                                       detect_author_typo=detect_author_typo)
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
        typos = [r for r in hrms_evals if r.get("status") == STATUS_AUTHOR_SI_FORMULA_TYPO]
        marginals = [r for r in hrms_evals if r.get("status") == STATUS_MARGINAL_MASS]
        if matches:
            status = STATUS_HRMS_MATCH
            selected = matches[0]
        elif typos:
            status = STATUS_AUTHOR_SI_FORMULA_TYPO
            selected = typos[0]
        elif marginals:
            status = STATUS_MARGINAL_MASS
            selected = marginals[0]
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
            "isotope_peak": selected.get("isotope_peak"),
            "isotope_shift_da": selected.get("isotope_shift_da"),
            "isotope_expected_mz": selected.get("isotope_expected_mz"),
            "marginal_mass": selected.get("marginal_mass"),
            "author_si_formula_typo": selected.get("author_si_formula_typo"),
            "observed_formula_expected_mz": selected.get("observed_formula_expected_mz"),
            "observed_formula_calcd_delta_ppm": selected.get("observed_formula_calcd_delta_ppm"),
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
