"""Docling-table -> reaction condition semantics (ChemEx V2 Phase 1).

No regex over raw PDF text here: inputs are DocumentAssets tables (cells with
bboxes), captions, footnotes and section-labelled prose blocks.  Every emitted
condition value carries a pointer to the real table row/cell or the prose block
that states it; callers decide whether to persist it.
"""
from __future__ import annotations
import re
from typing import Any


def _text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _lower(value: Any) -> str:
    return _text(value).casefold().replace("−", "-").replace("–", "-")


def _number(value: Any) -> float | None:
    if value is None: return None
    m = re.search(r"-?\d+(?:\.\d+)?", _text(value))
    if not m: return None
    try: return float(m.group(0))
    except ValueError: return None


def _clean_label(value: Any) -> str:
    s = _text(value).replace(" ", "").replace("\u2212", "-")
    m = re.fullmatch(r"(\(?)(\d{1,2}[a-z]{1,2})(\)?)", s, re.I)
    return m.group(2) if m else ""


#: ordered matchers; more specific time columns must come before generic time.
_HEADER_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("time_product_h", (r"\btime\b.*\(h\).*\bproduct", r"\btime\b.*\bh\b.*\bproduct")),
    ("time_nitrone_min", (r"\btime\b.*\(min\).*nitrone", r"\btime\b.*\bmin\b.*nitrone")),
    ("time_h", (r"\btime\b.*\(h\)", r"\btime\b.*\b(?:hour|hr|hrs|h)\b")),
    ("time_min", (r"\btime\b.*\(min\)", r"\btime\b.*\b(?:minute|minutes|min|mins)\b")),
    ("temperature", (r"\btemp(?:erature)?\b",)),
    ("solvent", (r"\bsolvent\b", r"\bmedium\b")),
    ("yield", (r"\byield\b",)),
    ("ee", (r"\bee\b", r"\be\.?e\.?\b", r"enantiomeric\s+excess")),
    ("dr", (r"\bd\.?r\.?\b", r"diastereoselect")),
    ("metal_salt", (r"\bmetal\s*salt\b", r"\blewis\s+acid\b")),
    ("catalyst", (r"\bcatalyst\b", r"\bcatal\.?\s*$")),
    ("ligand", (r"\bligand\b",)),
    ("product", (r"^product\b", r"^compound\b", r"^product\s+(?:no|label|number)\b")),
    ("entry", (r"^entry\b", r"^entry\s+(?:no|number)\b", r"^no\.?$", r"^#$")),
    ("substrate", (r"substrate", r"salicylaldehyde", r"\balkyne\b", r"\bnitrone\b")),
    ("rgroup", (r"^r\s*\d*$", r"^r[- ]?group$")),
    ("ref", (r"^ref\.?$", r"^reference", r"^notes?$")),
)


def classify_columns(headers: list[Any]) -> dict[str, int]:
    """Map canonical column roles to zero-based indices using the asset header row."""
    cols: dict[str, int] = {}; norm = [_lower(h) for h in headers]
    for idx, header in enumerate(norm):
        for role, patterns in _HEADER_RULES:
            if role in cols: continue
            if any(re.search(p, header, re.I) for p in patterns):
                cols[role] = idx; break
    return cols


def detect_header_row(table: dict[str, Any]) -> int:
    """Choose the grid row that actually names the columns.

    Docling TableFormer sometimes flags a multi-row header whose first row is
    chemical structure text; W440 Table 1 has the true header at row 1.  Pick
    the row with the most recognised column names (tie -> earliest).
    """
    grid = table.get("grid") or []
    if not grid: return 0
    best_i, best_score = 0, -1
    for i, row in enumerate(grid[:8]):
        cols = classify_columns(list(row))
        meaningful = sum(1 for k in cols if k not in {"rgroup", "ref", "substrate"})
        score = meaningful * 10 + len(cols)
        if score > best_score: best_i, best_score = i, score
    return best_i if best_score >= 20 else int(table.get("header_row_index") or 0)


def classify_table(table: dict[str, Any]) -> dict[str, Any]:
    grid = table.get("grid") or []
    header_row = detect_header_row(table)
    headers = [_text(x) for x in grid[header_row]] if grid and header_row < len(grid) else list(table.get("headers") or [])
    cols = classify_columns(headers)
    has_time = any(k in cols for k in ("time_product_h", "time_nitrone_min", "time_h", "time_min"))
    is_scope = ("product" in cols and "yield" in cols and has_time)
    is_optimization = ("yield" in cols and ({"metal_salt", "catalyst", "ligand", "temperature", "solvent"} & set(cols))) and not is_scope
    role = "scope" if is_scope else "optimization" if is_optimization else "other"
    return {"table_id": table.get("table_id"), "page": table.get("page"), "caption": _text(table.get("caption")),
            "role": role, "headers": headers, "columns": cols, "header_row": header_row,
            "num_rows": table.get("num_rows"), "num_cols": table.get("num_cols")}


def _union(boxes: list[list[float]]) -> list[float] | None:
    boxes = [b for b in boxes if isinstance(b, (list, tuple)) and len(b) == 4]
    if not boxes: return None
    return [round(min(b[0] for b in boxes), 3), round(min(b[1] for b in boxes), 3),
            round(max(b[2] for b in boxes), 3), round(max(b[3] for b in boxes), 3)]


def _row_geometry(table: dict[str, Any], row_index: int, cols: list[int] | None = None) -> dict[str, Any]:
    wanted = set(cols) if cols is not None else None
    boxes = [c.get("bbox_pdf_points") for c in (table.get("cells") or [])
             if c.get("row") == row_index and (wanted is None or c.get("col") in wanted) and c.get("bbox_pdf_points")]
    return {"bbox_pdf_points": _union(boxes)}


def _evidence(page: int | None, bbox_points: list[float] | None, quote: str, field_path: str, evidence_type: str,
              *, table_id: str | None = None, block_id: str | None = None, cell_refs: list[dict[str, Any]] | None = None,
              evidence_id: str | None = None) -> dict[str, Any]:
    ev: dict[str, Any] = {"page": page, "bbox_pdf_points": bbox_points, "quote": quote, "field_path": field_path,
                          "evidence_type": evidence_type}
    if table_id: ev["table_id"] = table_id
    if block_id: ev["block_id"] = block_id
    if cell_refs: ev["cell_refs"] = cell_refs
    if evidence_id: ev["evidence_id"] = evidence_id
    return ev


def parse_scope_table(table: dict[str, Any]) -> dict[str, Any]:
    """Parse one scope table into label rows with condition values + evidence refs."""
    meta = classify_table(table); cols = meta["columns"]; grid = table.get("grid") or []
    if meta["role"] != "scope": return {**meta, "rows": []}
    header_rows = set(table.get("header_rows") or []) | {int(meta.get("header_row") or 0)}
    start_row = max(header_rows) + 1
    rows: list[dict[str, Any]] = []
    for ridx, row in enumerate(grid):
        if ridx < start_row or not row: continue
        def cell(role: str) -> str:
            i = cols.get(role); return _text(row[i]) if i is not None and i < len(row) else ""
        label = _clean_label(cell("product"))
        if not label: continue
        entry_raw = cell("entry"); entry = _number(entry_raw)
        entry_i = int(entry) if entry is not None and float(entry).is_integer() else entry
        time_h = _number(cell("time_product_h")) if "time_product_h" in cols else (_number(cell("time_h")) if "time_h" in cols else None)
        time_nit = _number(cell("time_nitrone_min")) if "time_nitrone_min" in cols else (_number(cell("time_min")) if "time_min" in cols else None)
        yraw = cell("yield"); ym = re.search(r"(?:[<>≤≥]\s*)?\d+(?:\.\d+)?\s*%", yraw)
        ytxt = ym.group(0) if ym else (yraw + ("%" if yraw and not yraw.endswith("%") else ""))
        yval = _number(ytxt)
        temp = _number(cell("temperature")) if "temperature" in cols else None
        solvent = cell("solvent") or None
        row_text = _text(" | ".join(x for x in row if _text(x)))
        row_indices = [cols[k] for k in ("entry", "product", "time_product_h", "time_nitrone_min", "yield") if k in cols]
        geom = _row_geometry(table, ridx, row_indices)
        geom_all = _row_geometry(table, ridx)
        cells_ref = [{"row": c.get("row"), "col": c.get("col"), "text": c.get("text"), "bbox_pdf_points": c.get("bbox_pdf_points")}
                     for c in (table.get("cells") or []) if c.get("row") == ridx]
        evidence: list[dict[str, Any]] = []
        if time_h is not None:
            evidence.append(_evidence(table.get("page"), geom.get("bbox_pdf_points") or geom_all["bbox_pdf_points"], row_text,
                                      "conditions.time_h", "table_conditions", table_id=table.get("table_id"), cell_refs=cells_ref))
        if time_nit is not None:
            t_box = _row_geometry(table, ridx, [cols["time_nitrone_min"]]).get("bbox_pdf_points") if "time_nitrone_min" in cols else None
            evidence.append(_evidence(table.get("page"), t_box or geom_all["bbox_pdf_points"], row_text,
                                      "conditions.time_nitrone_min", "table_conditions", table_id=table.get("table_id"), cell_refs=cells_ref))
        if temp is not None:
            evidence.append(_evidence(table.get("page"), geom.get("bbox_pdf_points") or geom_all["bbox_pdf_points"], row_text,
                                      "conditions.temperature_c", "table_conditions", table_id=table.get("table_id"), cell_refs=cells_ref))
        if solvent:
            sw = cols.get("solvent"); sbox = _row_geometry(table, ridx, [sw]).get("bbox_pdf_points") if sw is not None else None
            evidence.append(_evidence(table.get("page"), sbox or geom_all["bbox_pdf_points"], row_text,
                                      "conditions.solvent", "table_conditions", table_id=table.get("table_id"), cell_refs=cells_ref))
        rows.append({"label": label, "entry": entry_i, "row_index": ridx, "row_text": row_text,
                     "yield_raw": ytxt or None, "yield_value": yval, "ee": _number(cell("ee")) if "ee" in cols else None,
                     "dr": _number(cell("dr")) if "dr" in cols else None,
                     "time_h": time_h, "time_nitrone_min": time_nit, "temperature_c": temp, "solvent": solvent,
                     "row_bbox_pdf_points": geom_all.get("bbox_pdf_points"), "evidence": evidence})
    return {**meta, "rows": rows}


def _prose_temperature_candidates(assets: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    pats = [re.compile(r"(?:heat(?:ed|ing)?|stirred|reflux(?:ed|ing)?|warmed|cooled|maintained|reaction\s+mixture)[^.]{0,160}?\bat\s+(-?\d+(?:\.\d+)?)\s*°\s*C", re.I),
            re.compile(r"\bat\s+(-?\d+(?:\.\d+)?)\s*°\s*C[^.]{0,80}?(?:heated|stirred|refluxed|warmed)", re.I)]
    for b in assets.get("blocks") or []:
        if b.get("section_type") in {"characterization", "references", "front_matter"}: continue
        text = _text(b.get("text")); seen: set[tuple[int, int]] = set()
        for rx in pats:
            for m in rx.finditer(text):
                if (m.start(), m.end()) in seen: continue
                seen.add((m.start(), m.end()))
                # sentence around the match for an exact, traceable quote
                start = max(text.rfind(". ", 0, m.start()) + 2, text.rfind("; ", 0, m.start()) + 2, 0)
                end = text.find(". ", m.end()); end = len(text) if end < 0 else end + 1
                quote = text[start:end].strip()
                try: val = float(m.group(1))
                except ValueError: continue
                out.append({"temperature_c": val, "page": b.get("page"), "bbox_pdf_points": b.get("bbox_pdf_points"),
                            "bbox_norm": b.get("bbox_norm"), "block_id": b.get("block_id"), "section_type": b.get("section_type"),
                            "quote": quote, "raw_match": m.group(0)})
    return out


def choose_scope_temperature(candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not candidates: return None
    from collections import Counter
    counts = Counter(c["temperature_c"] for c in candidates)
    # Prefer the most frequently stated value; tie-break to a discussion/general-procedure statement.
    def rank(c: dict[str, Any]):
        sec = 2 if c.get("section_type") == "discussion" else 1 if c.get("section_type") == "general_procedure" else 0
        return (counts[c["temperature_c"]], sec, len(c.get("quote") or ""))
    return max(candidates, key=rank)


def _footnote_temperature_candidates(table: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for fn in table.get("footnotes") or []:
        text = _text(fn.get("text"));
        for m in re.finditer(r"\bat\s+(-?\d+(?:\.\d+)?)\s*°\s*C", text):
            out.append({"temperature_c": float(m.group(1)), "page": fn.get("page", table.get("page")),
                        "bbox_pdf_points": fn.get("bbox_pdf_points"), "block_id": fn.get("block_id"),
                        "quote": text, "section_type": "table_footnote", "raw_match": m.group(0)})
    return out


def parse_optimization_table(table: dict[str, Any]) -> dict[str, Any]:
    """Parse a catalyst/ligand optimization table (e.g. W440 Table 1)."""
    meta = classify_table(table); cols = meta["columns"]; grid = table.get("grid") or []
    if meta["role"] != "optimization": return {**meta, "rows": []}
    start_row = int(meta.get("header_row") or 0) + 1
    rows: list[dict[str, Any]] = []
    for ridx, row in enumerate(grid):
        if ridx < start_row or not row: continue
        def cell(role: str) -> str:
            i = cols.get(role); return _text(row[i]) if i is not None and i < len(row) else ""
        em = re.match(r"^\s*(\d+)(?:\[[a-z0-9]+\])?\s*$", cell("entry"), re.I)
        if not em: continue
        entry = int(em.group(1))
        # Skip the header-like control row when no conditions are numeric.
        time_h = _number(cell("time_h")); yield_raw_cell = cell("yield"); yield_val = _number(yield_raw_cell)
        if time_h is None and yield_val is None: continue
        row_text = _text(" | ".join(x for x in row if _text(x)))
        geom_all = _row_geometry(table, ridx); cells_ref = [{"row": c.get("row"), "col": c.get("col"), "text": c.get("text"),
                                                        "bbox_pdf_points": c.get("bbox_pdf_points")} for c in (table.get("cells") or []) if c.get("row") == ridx]
        evidence: list[dict[str, Any]] = []
        for fld, val, role in (("conditions.time_h", time_h, "time_h"), ("conditions.solvent", cell("solvent") or None, "solvent"),
                               ("conditions.temperature_c", _number(cell("temperature")), "temperature")):
            if val is None or val == "": continue
            ci = cols.get(role); box = _row_geometry(table, ridx, [ci]).get("bbox_pdf_points") if ci is not None else None
            evidence.append(_evidence(table.get("page"), box or geom_all.get("bbox_pdf_points"), row_text, fld, "table_conditions", table_id=table.get("table_id"), cell_refs=cells_ref))
        rows.append({"entry": entry, "row_index": ridx, "row_text": row_text, "metal_salt": cell("metal_salt") or cell("catalyst") or None,
                     "ligand": cell("ligand") or None, "solvent": cell("solvent") or None, "time_h": time_h,
                     "yield_raw": (yield_raw_cell + ("%" if yield_raw_cell and not yield_raw_cell.endswith("%") else "")) if yield_raw_cell else None,
                     "yield_value": yield_val, "ee": _number(cell("ee")) if "ee" in cols else None,
                     "temperature_c": _number(cell("temperature")) if "temperature" in cols else None,
                     "row_bbox_pdf_points": geom_all.get("bbox_pdf_points"), "evidence": evidence})
    return {**meta, "rows": rows, "footnote_temperature_candidates": _footnote_temperature_candidates(table)}


def extract_condition_plan(assets: dict[str, Any]) -> dict[str, Any]:
    """Return scope rows (one per compound label) with conditions and field evidence.

    W217: Table 2 becomes 26 rows; the general heating temperature comes from the
    main-text sentence.  Values are not written to any database by this module.
    """
    classified: list[dict[str, Any]] = []; scope_tables: list[dict[str, Any]] = []; optimization_tables: list[dict[str, Any]] = []
    for t in assets.get("tables") or []:
        info = classify_table(t); classified.append({k: info.get(k) for k in ("table_id", "page", "role", "columns", "headers", "header_row")})
        if info["role"] == "scope": scope_tables.append(parse_scope_table(t))
        elif info["role"] == "optimization": optimization_tables.append(parse_optimization_table(t))
    temp_candidates = _prose_temperature_candidates(assets)
    temp = choose_scope_temperature(temp_candidates)
    warnings: list[str] = []
    scope_rows: list[dict[str, Any]] = []
    for st in scope_tables:
        for r in st.get("rows") or []:
            rr = dict(r)
            if rr.get("temperature_c") is None and temp:
                rr["temperature_c"] = temp["temperature_c"]
                rr["evidence"] = list(rr.get("evidence") or []) + [_evidence(temp["page"], temp.get("bbox_pdf_points"), temp.get("quote", ""),
                    "conditions.temperature_c", "general_procedure_prose", block_id=temp.get("block_id"))]
            rr["table_id"] = st.get("table_id"); rr["table_page"] = st.get("page"); rr["table_caption"] = st.get("caption")
            condition = {"solvent": rr.get("solvent"), "temperature_c": rr.get("temperature_c"), "time_h": rr.get("time_h"),
                         "time_nitrone_min": rr.get("time_nitrone_min"), "time_product_h": rr.get("time_h"),
                         "temperature_source": "table" if (r.get("temperature_c") is not None) else ("prose" if temp else None),
                         "time_source": "table" if rr.get("time_h") is not None else None}
            rr["conditions"] = condition
            scope_rows.append(rr)
    # Optimization tables: conditions come from the table columns plus the table's
    # general footnote ("unless otherwise noted ... at 30 °C").
    optimization_rows: list[dict[str, Any]] = []
    for ot in optimization_tables:
        fcands = list(ot.get("footnote_temperature_candidates") or [])
        default_temp = next((c for c in fcands if "unless otherwise" in (c.get("quote") or "").casefold()), None)
        if default_temp is None and fcands: default_temp = fcands[0]
        for r in ot.get("rows") or []:
            rr = dict(r)
            if rr.get("temperature_c") is None and default_temp:
                rr["temperature_c"] = default_temp["temperature_c"]
                rr["temperature_source"] = "footnote_default"
                rr["evidence"] = list(rr.get("evidence") or []) + [_evidence(default_temp.get("page"), default_temp.get("bbox_pdf_points"),
                    default_temp.get("quote", ""), "conditions.temperature_c", "table_footnote", block_id=default_temp.get("block_id"))]
            rr["table_id"] = ot.get("table_id"); rr["table_page"] = ot.get("page"); rr["table_caption"] = ot.get("caption")
            rr.setdefault("temperature_source", "table" if r.get("temperature_c") is not None else ("footnote_default" if default_temp else None))
            rr["conditions"] = {"solvent": rr.get("solvent"), "temperature_c": rr.get("temperature_c"), "time_h": rr.get("time_h"),
                                 "metal_salt": rr.get("metal_salt"), "ligand": rr.get("ligand"), "temperature_source": rr.get("temperature_source"),
                                 "time_source": "table" if rr.get("time_h") is not None else None}
            optimization_rows.append(rr)
    if scope_tables and not temp and any(r.get("temperature_c") is None for r in scope_rows):
        warnings.append("no_numeric_temperature_sentence_found")
    if not scope_tables and not optimization_tables: warnings.append("no_condition_table_with_yield_and_time_or_solvent_found")
    return {"schema": "chemex.table-conditions.v1", "paper_id": assets.get("paper_id"), "doc_id": assets.get("doc_id"),
            "tables": classified, "scope_tables": [{k: st.get(k) for k in ("table_id", "page", "caption", "role", "columns", "headers", "header_row")} for st in scope_tables],
            "optimization_tables": [{k: ot.get(k) for k in ("table_id", "page", "caption", "role", "columns", "headers", "header_row")} for ot in optimization_tables],
            "scope_rows": scope_rows, "optimization_rows": optimization_rows, "temperature_candidates": temp_candidates, "selected_temperature": temp,
            "warnings": warnings,
            "counts": {"scope_tables": len(scope_tables), "scope_rows": len(scope_rows), "with_time_h": sum(r.get("time_h") is not None for r in scope_rows),
                       "with_temperature_c": sum(r.get("temperature_c") is not None for r in scope_rows), "optimization_tables": len(optimization_tables),
                       "optimization_rows": len(optimization_rows), "warnings": len(warnings)}}