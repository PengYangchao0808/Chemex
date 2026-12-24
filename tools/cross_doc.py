"""ReactionSeek-style cross-document label alignment for ChemEx V2 Phase 1.

Primary key is the compound label (``4a``, ``3ab`` ...).  The map joins the
main scope-table row, characterization run (full text, never 380-char truncation),
MS/HRMS records and any caption-linked scheme.  It reads Docling DocumentAssets
only; no database writes happen here.
"""
from __future__ import annotations
import re
from collections import Counter, defaultdict
from typing import Any, Mapping

from chemex.tools import hrms as hrms_mod
from chemex.tools import table_conditions as tc

# 3az + 3aza..3azg exist in the W440 SI (three-letter suffixes), and the
# follow-up compounds are plain numbers (4..8).  Both shapes must terminate a
# characterization run; otherwise one compound silently absorbs the HRMS of
# every following compound and of the later catalyst-complex analysis.
# Keep the organic label cases lower-case: NMR multiplicities use upper-case
# integral annotations such as ``128.4(2C)`` which must never split a run.
_LABEL_IN_TEXT_RE = re.compile(r"\(\s*(\d{1,2}[a-z]{0,3})\s*\)")
_TRANSITION_METAL_RE = re.compile(
    r"(?<![A-Za-z])(?:Fe|Ru|Rh|Ir|Pd|Pt|Cu|Ni|Co|Mn|Cr|Mo|W|Os|Zn|Ag|Au|Hg|Cd|Ti|Zr|Hf|V|Nb|Ta|Al|Ga|In|Tl|Sn|Pb|Bi)(?![a-z])"
)
_SECTION_BOUNDARY_RE = re.compile(
    r"^(?:"
    r"(?:\d+\.|[IVX]+\.)\s+"
    r"|(?:investigation|computational|crystallographic|x[- ]?ray|crystal data|references?|copies of|supporting information|table of contents|general (?:information|remarks|methods|experimental|procedure)|characterization data|experimental procedures?|selected spectral data|spectral data|nmr spectra?|hplc chromatograms?|comparison\b|esi[- ]?hrms analysis|catalyst complex|studies to\b|acknowledg|notes and references|table\s+s?\d)"
    r"|(?:synthesis|preparation|procedure) of\b"
    r"|\d+\s*[HC][- ]?NMR\b"
    r")", re.I,
)


def _norm_label(s: str) -> str:
    s = (s or "").strip().lower()
    m = re.fullmatch(r"\(?\s*(\d{1,2}[a-z]{0,3})\s*\)?", s)
    return m.group(1) if m else s


def _block_heading_label(block: dict[str, Any]) -> tuple[str, str] | None:
    """Return (label, name_text) when a block starts a characterization heading.

    W217 main: ``3,3a,...isoxazole (4o). Mp: ...`` (a text block);
    W217 SI: ``..., (4a): White solid ...`` (a section_header);
    W440 SI: name heading blocks are handled the same way.
    """
    text = block.get("text") or ""
    m = _LABEL_IN_TEXT_RE.search(text[:420])
    if not m: return None
    label = m.group(1).lower()
    # Pure-number labels (4..8 in W440) are real compound headings only when
    # Docling marks the block as a heading.  In running prose a parenthesised
    # number (e.g. 'intermediate nitrone (3)') is a citation/intermediate, not
    # a new characterization heading.
    if label.isdigit() and block.get("label") not in {"section_header", "title"}: return None
    prefix = text[:m.start()].strip()
    if not prefix: return None  # numbered headings such as '(1) Computational details'
    if ". " in prefix: return None
    if len(prefix) < 15 and block.get("label") not in {"section_header", "title"}: return None
    return label, prefix


def _is_hard_section_boundary(block: dict[str, Any]) -> bool:
    """True for a new experimental/top-level section heading, not a compound heading.

    Characterization runs must end at the next compound label *or* at a new
    experimental section.  In W440 the p20 ``ESI-HRMS analysis of catalyst
    complex`` follows compounds 4..8; allowing it into the last run attaches a
    Fe complex ion to an organic isoxazoline.  Some extracted SI sub-headers
    (for example ``Physical state:`` or ``TLC:``) belong to a running
    characterization and are intentionally not matched here.
    """
    if block.get("label") not in {"section_header", "title"}: return False
    if _block_heading_label(block) is not None: return False
    return bool(_SECTION_BOUNDARY_RE.search((block.get("text") or "").strip()))


def _is_unrelated_complex_record(rec: dict[str, Any]) -> bool:
    """Defence in depth: a metal-complex ion with a complex/ligand wording is not an organic product HRMS."""
    formula = str(rec.get("formula") or "")
    text = str(rec.get("source_text") or rec.get("raw_text") or "")
    return bool(_TRANSITION_METAL_RE.search(formula) and re.search(r"\bcomplex(?:es)?\b|\bligand\b|\bcatalyst\b", text, re.I))


def _join_run(block_list: list[dict[str, Any]]) -> tuple[str, list[tuple[int, int, dict[str, Any]]]]:
    parts: list[str] = []; spans: list[tuple[int, int, dict[str, Any]]] = []; pos = 0
    for b in block_list:
        t = b.get("text") or ""; parts.append(t); spans.append((pos, pos + len(t), b)); pos += len(t)
        parts.append("\n"); pos += 1
    return "".join(parts), spans


def _locate_record(rec: dict[str, Any], spans: list[tuple[int, int, dict[str, Any]]]) -> None:
    span = rec.get("span") or [0, 0]; s, e = int(span[0]), int(span[1])
    hits = [b for (a, z, b) in spans if a < e and z > s]
    if not hits: return
    rec["page"] = hits[0].get("page"); rec["page_end"] = hits[-1].get("page")
    rec["block_ids"] = [b.get("block_id") for b in hits]
    boxes = [b.get("bbox_pdf_points") for b in hits if b.get("bbox_pdf_points")]
    if boxes:
        rec["bbox_pdf_points"] = [min(x[0] for x in boxes), min(x[1] for x in boxes), max(x[2] for x in boxes), max(x[3] for x in boxes)]
        rec["bbox"] = rec["bbox_pdf_points"]
    if rec.get("evidence") is not None:
        rec["evidence"]["page"] = rec.get("page"); rec["evidence"]["bbox"] = rec.get("bbox_pdf_points")


def extract_characterization_runs(assets: dict[str, Any]) -> list[dict[str, Any]]:
    """Split Docling blocks into label-keyed characterization runs and attach MS records."""
    blocks = assets.get("blocks") or []; events: dict[int, tuple[str, str]] = {}
    for i, b in enumerate(blocks):
        hit = _block_heading_label(b)
        if hit: events[i] = hit
    runs: list[dict[str, Any]] = []; cur: dict[str, Any] | None = None; cur_section: str | None = None
    for i, b in enumerate(blocks):
        if i in events:
            label, name = events[i]
            cur = {"label": label, "name_text": name, "blocks": []}; runs.append(cur)
            cur_section = b.get("section_id")
        elif _is_hard_section_boundary(b) or (
            cur is not None and cur_section and b.get("section_id") and b.get("section_id") != cur_section
        ):
            # Do not append the boundary block itself, and never let a later
            # section (e.g. catalyst-complex ESI-HRMS) continue the prior run.
            cur = None
            cur_section = None
        if cur is not None: cur["blocks"].append(b)
    out: list[dict[str, Any]] = []
    for run in runs:
        text, spans = _join_run(run["blocks"]); first = run["blocks"][0]
        recs = hrms_mod.parse_hrms_records(text, doc_id=assets.get("doc_id"), paper_id=assets.get("paper_id"))
        excluded = [r for r in recs if _is_unrelated_complex_record(r)]
        if excluded: recs = [r for r in recs if r not in excluded]
        for rec in recs: _locate_record(rec, spans)
        high = [r for r in recs if r.get("is_high_res")]
        low = [r for r in recs if not r.get("is_high_res")]
        hl = "\n".join(b.get("text") or "" for b in run["blocks"])
        out.append({"label": run["label"], "name_text": run["name_text"], "doc_id": assets.get("doc_id"),
                    "doc_type": assets.get("doc_type"), "page": first.get("page"),
                    "bbox_pdf_points": first.get("bbox_pdf_points"), "bbox_norm": first.get("bbox_norm"),
                    "block_ids": [b.get("block_id") for b in run["blocks"]], "text": text,
                    "has_nmr": bool(re.search(r"\bNMR\b|n\.m\.r\.", hl, re.I)),
                    "has_hrms": bool(high), "has_low_res_ms": bool(low),
                    "hrms_records": high, "low_res_records": low,
                    "excluded_unrelated_complex_records": excluded})
    return out


def _scope_table_rows(assets_list: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    scope: list[dict[str, Any]] = []; opt: list[dict[str, Any]] = []
    for a in assets_list:
        plan = tc.extract_condition_plan(a)
        for r in plan.get("scope_rows") or []:
            rr = dict(r); rr["doc_id"] = a.get("doc_id"); scope.append(rr)
        for r in plan.get("optimization_rows") or []:
            rr = dict(r); rr["doc_id"] = a.get("doc_id"); opt.append(rr)
    return scope, opt


def _schemes_by_label(assets_list: list[dict[str, Any]], labels: list[str]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for a in assets_list:
        for s in a.get("schemes") or []:
            cap = s.get("caption") or ""
            for lab in labels:
                if re.search(r"(?<![A-Za-z0-9])" + re.escape(lab) + r"(?![A-Za-z0-9])", cap):
                    out[lab].append({"scheme_id": s.get("scheme_id"), "doc_id": a.get("doc_id"), "page": s.get("page"),
                                     "image_path": s.get("image_path"), "caption": cap})
    return out


def build_cross_doc_map(assets_list: list[dict[str, Any]], *, paper_id: str | None = None) -> dict[str, Any]:
    """Join main-table rows, characterization runs, MS records and scheme captions by label."""
    if not assets_list: return {"schema": "chemex.cross-doc-map.v1", "paper_id": paper_id, "labels": {}, "warnings": ["no_assets"]}
    paper_id = paper_id or assets_list[0].get("paper_id")
    labels: dict[str, dict[str, Any]] = {}
    def entry(label: str) -> dict[str, Any]:
        return labels.setdefault(label, {"label": label, "main_table_rows": [], "characterization_blocks": [], "hrms_records": [],
                                         "low_res_records": [], "scheme_refs": [], "documents": []})
    scope, opt = _scope_table_rows(assets_list)
    for r in scope:
        e = entry(r["label"]); e["main_table_rows"].append({k: r.get(k) for k in ("entry", "row_index", "row_text", "yield_raw", "yield_value",
            "time_h", "time_nitrone_min", "temperature_c", "solvent", "conditions", "evidence", "table_id", "table_page",
            "table_caption", "doc_id", "row_bbox_pdf_points")})
        e["documents"] = sorted(set(e["documents"]) | {r.get("doc_id")})
    # Characterization runs from every doc (SI and main "new entries").
    for a in assets_list:
        for run in extract_characterization_runs(a):
            if not (run.get("name_text") or "").strip(): continue
            e = entry(run["label"]); e["characterization_blocks"].append(run)
            e["hrms_records"].extend(run.get("hrms_records") or []); e["low_res_records"].extend(run.get("low_res_records") or [])
            e["documents"] = sorted(set(e["documents"]) | {a.get("doc_id")})
    # si_compounds are the curated block slices; add them as evidence only if not already present.
    for a in assets_list:
        for c in a.get("si_compounds") or []:
            lab = c.get("label")
            if not lab: continue
            e = entry(lab); e["documents"] = sorted(set(e["documents"]) | {a.get("doc_id")})
            already = any(x.get("block_id") == c.get("block_id") and x.get("doc_id") == a.get("doc_id") for x in e["characterization_blocks"])
            if not already:
                e["characterization_blocks"].append({"label": lab, "name_text": (c.get("name_text") or "")[:420], "doc_id": a.get("doc_id"),
                    "doc_type": a.get("doc_type"), "page": c.get("page"), "bbox_pdf_points": c.get("bbox_pdf_points"),
                    "bbox_norm": c.get("bbox_norm"), "block_ids": [c.get("block_id")], "text": c.get("text"), "has_nmr": False,
                    "has_hrms": bool(c.get("hrms_records")), "has_low_res_ms": False, "hrms_records": c.get("hrms_records") or [],
                    "low_res_records": c.get("low_res_records") or [], "source": "si_compounds"})
    # Optimization rows: link only when the table/context names exactly one product label.
    scheme_map = _schemes_by_label(assets_list, list(labels))
    for lab, refs in scheme_map.items(): entry(lab)["scheme_refs"] = refs
    for r in opt:
        lab = r.get("label") or r.get("product_label")
        if not lab:
            # try to infer the single product label from the source table text
            txt = " ".join(str(x) for x in (r.get("row_text") or "").split(" | "))
            candidates = Counter(re.findall(r"(?<![A-Za-z0-9])(\d{1,2}[a-z]{1,2})(?![A-Za-z0-9])", txt))
            lab = next(iter(candidates), None)
        if lab and lab in labels:
            e = entry(lab); e.setdefault("optimization_rows", []).append({k: r.get(k) for k in ("entry", "metal_salt", "ligand", "solvent", "time_h",
                "temperature_c", "yield_value", "ee", "conditions", "evidence", "table_id", "table_page", "doc_id")})
    # Order records by document/page then remove duplicate reference IDs.
    for e in labels.values():
        seen = set(); uniq = []
        for rec in e["hrms_records"] + e["low_res_records"]:
            rid = rec.get("record_id") or (rec.get("source_text"), rec.get("page"), rec.get("span"))
            if rid in seen: continue
            seen.add(rid); uniq.append(rec)
        e["hrms_records"] = [r for r in uniq if r.get("is_high_res")]; e["low_res_records"] = [r for r in uniq if not r.get("is_high_res")]
        if not e["scheme_refs"]: e["scheme_refs"] = []
    warnings = []
    if not scope and not opt: warnings.append("no_condition_table_rows_found")
    for e in labels.values():
        if not e["characterization_blocks"]: warnings.append(f"label_{e['label']}_no_characterization_block")
    return {"schema": "chemex.cross-doc-map.v1", "paper_id": paper_id,
            "sources": [{"doc_id": a.get("doc_id"), "doc_type": a.get("doc_type"), "page_count": a.get("page_count"),
                         "blocks": len(a.get("blocks") or []), "schemes": len(a.get("schemes") or []), "tables": len(a.get("tables") or [])} for a in assets_list],
            "labels": dict(sorted(labels.items())), "warnings": warnings,
            "counts": {"labels": len(labels), "char_runs": sum(len(e["characterization_blocks"]) for e in labels.values()),
                       "labels_with_hrms": sum(bool(e["hrms_records"]) for e in labels.values()),
                       "labels_with_low_res": sum(bool(e["low_res_records"]) for e in labels.values()),
                       "labels_with_table_rows": sum(bool(e["main_table_rows"]) for e in labels.values()),
                       "hrms_records": sum(len(e["hrms_records"]) for e in labels.values()),
                       "low_res_records": sum(len(e["low_res_records"]) for e in labels.values())}}


# ---------------------------------------------------------------------------
# P0/P1 read-only helpers: label-scoped HRMS and GP index
# ---------------------------------------------------------------------------
_GENERAL_PROCEDURE_RE = re.compile(r"^\s*general\s+procedure\b", re.I)
_GP_SPECIFIC_LABEL_RE = re.compile(
    r"\bsynthesis\s+of\s+(?:[^\n]{0,100}?)\(([0-9]{1,2}[a-z]{1,3}(?:'|′|’){0,2})\)", re.I)


def _as_asset_list(assets: Any) -> list[dict[str, Any]]:
    if isinstance(assets, Mapping):
        return [dict(assets)]
    if assets is None:
        return []
    return [a for a in assets if isinstance(a, Mapping)]


def _asset_map_signature(assets: list[dict[str, Any]]) -> tuple[Any, ...]:
    return tuple((a.get("doc_id"), a.get("doc_type"), a.get("pdf_sha256"), len(a.get("blocks") or []),
                  len(a.get("tables") or []), len(a.get("schemes") or [])) for a in assets)


_CROSS_DOC_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}


def _cached_cross_doc_map(assets: list[dict[str, Any]]) -> dict[str, Any]:
    sig = _asset_map_signature(assets)
    hit = _CROSS_DOC_CACHE.get(sig)
    if hit is None:
        if len(_CROSS_DOC_CACHE) >= 8:
            _CROSS_DOC_CACHE.clear()
        hit = build_cross_doc_map(assets, paper_id=assets[0].get("paper_id") if assets else None)
        _CROSS_DOC_CACHE[sig] = hit
    return hit


def _evidence_from_hrms_record(rec: Mapping[str, Any]) -> dict[str, Any]:
    return {"doc_id": rec.get("doc_id") or rec.get("evidence", {}).get("doc_id") if isinstance(rec.get("evidence"), Mapping) else rec.get("doc_id"),
            "page": rec.get("page") or (rec.get("evidence") or {}).get("page") if isinstance(rec.get("evidence"), Mapping) else rec.get("page"),
            "bbox": rec.get("bbox_pdf_points") or rec.get("bbox"),
            "quote": rec.get("source_text") or rec.get("raw_text"),
            "record_id": rec.get("record_id")}


def _mol_from_formula(formula: str) -> dict[str, Any] | None:
    counts = hrms_mod.parse_formula(str(formula or ""))
    if not counts:
        return None
    try:
        mass = hrms_mod._formula_mass(counts)
    except ValueError:
        return None
    return {"neutral_formula": str(formula).strip(), "neutral_exact_mass": round(float(mass), 10),
            "atom_counts": dict(counts), "formal_charge": 0}


def _subtract_adduct(counts: Mapping[str, int], rec: Mapping[str, Any]) -> dict[str, int] | None:
    adduct = hrms_mod._adduct_for_record(rec)
    shift = adduct.get("adduct_formula_shift")
    if not shift:
        return None
    out = dict(counts)
    for el, n in shift.items():
        out[el] = out.get(el, 0) - int(n)
        if out[el] < 0:
            return None
    return {k: v for k, v in out.items() if v > 0}


def align_label_hrms(si_assets: Any, canonical_label: str, formula: str | None = None, *,
                     smiles: str | None = None, tolerance_da: float = hrms_mod.DEFAULT_TOLERANCE_DA,
                     tolerance_ppm: float = hrms_mod.DEFAULT_TOLERANCE_PPM,
                     tolerance_mode: str = hrms_mod.DEFAULT_TOLERANCE_MODE,
                     electron_corrected: bool = False,
                     cross_doc_map: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Verify a **label-specific** HRMS record; never compare the whole paper.

    ``formula`` is normally the candidate neutral formula; an ion formula (e.g.
    ``C20H27N2O4`` for [M+H]+) is also accepted and resolved using the record's
    adduct.  When ``smiles`` is supplied, the existing deterministic
    :func:`chemex.hrms.verify_hrms` is used.  The five top-level statuses are
    ``MATCH / MISMATCH / LABEL_AMBIGUOUS / NO_LABEL_RECORD / NO_SI``.
    """
    assets = _as_asset_list(si_assets)
    label = _norm_label(str(canonical_label or ""))
    base: dict[str, Any] = {"canonical_label": label, "status": "NO_SI", "delta_da": None,
                            "delta_ppm": None, "evidence_ref": None, "records": [],
                            "label_assignment": {"label": label, "method": "characterization_run",
                                                  "confidence": 0.0}, "label": label}
    si_only = [a for a in assets if str(a.get("doc_type") or "").casefold() == "si"]
    if not si_only:
        base["reason"] = "no_si_asset"
        return base
    cmap = cross_doc_map if cross_doc_map is not None else _cached_cross_doc_map(assets)
    entry = (cmap.get("labels") or {}).get(label)
    high = list((entry or {}).get("hrms_records") or [])
    low = list((entry or {}).get("low_res_records") or [])
    base["records"] = [{"record_id": r.get("record_id"), "formula": r.get("formula"), "ion_type": r.get("ion_type"),
                         "raw_text": r.get("raw_text") or r.get("source_text")} for r in high]
    if not high:
        base["status"] = "NO_LABEL_RECORD"
        base["reason"] = "low_res_only" if low else "no_label_specific_hrms_record"
        if low:
            base["evidence_ref"] = _evidence_from_hrms_record(low[0])
        return base
    if len(high) > 1:
        base.update({"status": "LABEL_AMBIGUOUS", "reason": "multiple_hrms_records_for_label",
                     "records": [{"record_id": r.get("record_id"), "formula": r.get("formula"),
                                  "ion_type": r.get("ion_type"), "raw_text": r.get("raw_text") or r.get("source_text")}
                                 for r in high],
                     "label_assignment": {"label": label, "method": "characterization_run",
                                           "confidence": 0.0, "reason": "multiple_hrms_records"}})
        return base

    rec = high[0]
    base["label_assignment"] = {
        "label": label, "method": "characterization_run", "confidence": 1.0,
        "doc_id": rec.get("doc_id"), "page": rec.get("page"), "record_id": rec.get("record_id"),
        "basis": "exact parenthesised label in the same characterization run",
    }
    base["evidence_ref"] = _evidence_from_hrms_record(rec)

    if smiles:
        result = hrms_mod.verify_hrms(smiles, high, tolerance_da=tolerance_da,
                                      tolerance_ppm=tolerance_ppm, tolerance_mode=tolerance_mode,
                                      electron_corrected=electron_corrected)
        status = "MATCH" if result.get("status") == hrms_mod.STATUS_HRMS_MATCH else (
            "MISMATCH" if result.get("status") == hrms_mod.STATUS_HRMS_MISMATCH else "NO_LABEL_RECORD")
        base.update({"status": status, "reason": result.get("status_reason"), "verification": result,
                     "candidate_smiles": smiles, "candidate_formula": result.get("expected_formula"),
                     "candidate_neutral_formula": result.get("neutral_formula"),
                     "candidate_ion_formula": result.get("expected_formula"),
                     "observed_formula": result.get("formula"), "expected_formula": result.get("expected_formula"),
                     "calcd": result.get("calcd"), "found": result.get("found"),
                     "expected_mz": result.get("expected_mz"), "delta_da": result.get("delta_da"),
                     "delta_ppm": result.get("delta_ppm"), "ion_type": result.get("ion_type"),
                     "formal_charge": result.get("formal_charge")})
        return base

    if not formula:
        raise ValueError("align_label_hrms requires formula=... or smiles=...")
    mol = _mol_from_formula(formula)
    if mol is None:
        # Be forgiving if a caller passes an ion formula as the core formula;
        # candidates are normally neutral but an ion form is unambiguous here.
        raise ValueError(f"unparseable molecular formula: {formula!r}")

    def evaluate(mol_obj: Mapping[str, Any], rec_obj: Mapping[str, Any]) -> dict[str, Any]:
        return hrms_mod._evaluate_hrms_record(rec_obj, mol_obj, tolerance_da=tolerance_da,
                                             tolerance_ppm=tolerance_ppm, tolerance_mode=tolerance_mode,
                                             electron_corrected=electron_corrected)

    evals: list[tuple[dict[str, Any], str]] = [(evaluate(mol, rec), "neutral")]
    alt_counts = _subtract_adduct(mol["atom_counts"], rec)
    if alt_counts:
        alt_mol = {"neutral_formula": hrms_mod._hill_formula(alt_counts), "neutral_exact_mass": round(float(hrms_mod._formula_mass(alt_counts)), 10),
                   "atom_counts": dict(alt_counts), "formal_charge": 0}
        alt = evaluate(alt_mol, rec)
        alt["candidate_neutral_formula"] = alt_mol["neutral_formula"]
        evals.append((alt, "ion_minus_adduct"))
    matches = [(e, kind) for e, kind in evals if e.get("status") == hrms_mod.STATUS_HRMS_MATCH]
    chosen, kind = (matches[0] if matches else min(evals, key=lambda pair: abs(float(pair[0].get("delta_da") or 0))))
    status = "MATCH" if matches else "MISMATCH"
    neutral_formula = chosen.get("candidate_neutral_formula") or chosen.get("neutral_formula") or mol["neutral_formula"]
    base.update({"status": status, "reason": chosen.get("status_reason"), "interpretation": kind,
                 "candidate_formula_input": formula, "candidate_formula": chosen.get("expected_formula"),
                 "candidate_neutral_formula": neutral_formula,
                 "candidate_ion_formula": chosen.get("expected_formula"),
                 "observed_formula": chosen.get("formula"), "expected_formula": chosen.get("expected_formula"),
                 "calcd": chosen.get("calcd"), "found": chosen.get("found"),
                 "expected_mz": chosen.get("expected_mz"), "delta_da": chosen.get("delta_da"),
                 "delta_ppm": chosen.get("delta_ppm"), "ion_type": chosen.get("ion_type"),
                 "formal_charge": chosen.get("formal_charge"), "flags": chosen.get("flags") or [],
                 "verification": chosen})
    return base


def extract_general_procedures(si_assets: Any) -> dict[str, Any]:
    """Return a read-only index of SI ``General procedure ...`` sections.

    Each entry spans the heading block and following text until the next
    section header.  Page headers/footers are ignored and the text is joined in
    document order so it can be merged with a label-specific SI slice later.
    """
    assets = _as_asset_list(si_assets)
    procedures: list[dict[str, Any]] = []
    for a in assets:
        if str(a.get("doc_type") or "").casefold() != "si":
            continue
        blocks = a.get("blocks") or []
        for i, block in enumerate(blocks):
            if block.get("label") != "section_header":
                continue
            title = str(block.get("text") or "").strip()
            if not _GENERAL_PROCEDURE_RE.search(title):
                continue
            members = [block]
            for nxt in blocks[i + 1:]:
                if nxt.get("label") == "section_header":
                    break
                if nxt.get("label") in {"page_header", "page_footer", "page_number"}:
                    continue
                if nxt.get("label") in {"text", "list_item", "paragraph"} and str(nxt.get("text") or "").strip():
                    members.append(nxt)
            text = "\n".join(str(b.get("text") or "").strip() for b in members if str(b.get("text") or "").strip())
            boxes = [b.get("bbox_pdf_points") for b in members if b.get("bbox_pdf_points")]
            labels = []
            for m in _GP_SPECIFIC_LABEL_RE.finditer(title):
                labels.append(m.group(1).casefold())
            kind = "compound_specific" if labels else ("catalyst_complex" if re.search(r"\bcomplex\b", title, re.I) else "reaction_general")
            raw_sig = (a.get("doc_id"), block.get("block_id"), title)
            gp_id = "gp-" + __import__("hashlib").sha256("|".join(str(x) for x in raw_sig).encode("utf-8")).hexdigest()[:12]
            procedures.append({
                "gp_id": gp_id, "doc_id": a.get("doc_id"), "paper_id": a.get("paper_id"),
                "page": block.get("page"), "title": title, "kind": kind, "labels": labels,
                "block_ids": [m.get("block_id") for m in members],
                "text": text,
                "bbox_pdf_points": [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)] if boxes else None,
                "heading_block_id": block.get("block_id"),
            })
    return {"schema": "chemex.cross-doc-gp.v1", "procedures": procedures, "count": len(procedures)}


def cleaned_name_candidates(label_entry: dict[str, Any]) -> list[str]:
    """Return de-duplicated, prefix-cleaned names for OPSIN retry (e.g. W217 4o)."""
    out: list[str] = []
    for c in (label_entry.get("characterization_blocks") or []) + (label_entry.get("main_table_rows") or []):
        name = (c.get("name_text") or "").strip()
        name = re.sub(r"^\s*(?:Synthesis of|Preparation of)\s+", "", name, flags=re.I).strip(" ,;:")
        name = re.sub(r"\s+", " ", name)
        if 8 <= len(name) <= 420 and name not in out: out.append(name)
    # Longer IUPAC strings from the clean main/SI characterization block win over
    # truncated alternate-SI headings (e.g. 'chromeno[4,3-c]isoxazole (4o)').
    out.sort(key=lambda x: (-len(x), x))
    return out


def summarize_status(records: list[dict[str, Any]]) -> dict[str, int]:
    out = Counter(str(r.get("status") or "UNKNOWN") for r in records)
    return dict(sorted(out.items()))
