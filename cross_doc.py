"""ReactionSeek-style cross-document label alignment for ChemEx V2 Phase 1.

Primary key is the compound label (``4a``, ``3ab`` ...).  The map joins the
main scope-table row, characterization run (full text, never 380-char truncation),
MS/HRMS records and any caption-linked scheme.  It reads Docling DocumentAssets
only; no database writes happen here.
"""
from __future__ import annotations
import re
from collections import Counter, defaultdict
from typing import Any

from . import hrms as hrms_mod
from . import table_conditions as tc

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
