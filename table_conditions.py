"""Docling-table -> reaction condition semantics (ChemEx V2 Phase 1).

No regex over raw PDF text here: inputs are DocumentAssets tables (cells with
bboxes), captions, footnotes and section-labelled prose blocks.  Every emitted
condition value carries a pointer to the real table row/cell or the prose block
that states it; callers decide whether to persist it.
"""
from __future__ import annotations
import re
from enum import Enum
from typing import Any


class TableIntent(str, Enum):
    """What a Docling table is *for*, before any chemistry is parsed.

    The intent is deliberately separate from ``role`` (the legacy
    condition-parser role).  A table can be a real reaction table whose grid
    is missing (``SCOPE_TABLE`` + ``PRESENT_NO_CELLS``), or a perfectly good
    NMR table that must never become a substrate-scope table.
    """

    SCOPE_TABLE = "SCOPE_TABLE"
    OPTIMIZATION_TABLE = "OPTIMIZATION_TABLE"
    NMR_SPECTRA = "NMR_SPECTRA"
    DFT_COMPUTATION = "DFT_COMPUTATION"
    CRYSTAL_DATA = "CRYSTAL_DATA"
    OTHER = "OTHER"
    UNKNOWN = "UNKNOWN"


class TableReadStatus(str, Enum):
    """Typed outcome of reading a table grid (never an ambiguous empty list)."""

    GRID_PARSED = "GRID_PARSED"
    VLM_PARSED = "VLM_PARSED"
    PRESENT_NO_CELLS = "PRESENT_NO_CELLS"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    NO_TABLE_EXPECTED = "NO_TABLE_EXPECTED"
    CLASSIFIER_REJECTED = "CLASSIFIER_REJECTED"
    NOT_ATTEMPTED = "NOT_ATTEMPTED"


# Strong negative signals are checked before any positive scope heuristic.  The
# W228 SI is mostly DFT/crystallographic tables; calling those scope tables just
# because they have rows and numeric columns was a real Stage-3 failure mode.
_NEGATIVE_TABLE_RULES: tuple[tuple[TableIntent, tuple[str, ...], tuple[str, ...]], ...] = (
    (TableIntent.NMR_SPECTRA, (r"\b1\s*H\s*NMR\b", r"\b13\s*C\s*NMR\b", r"\b19\s*F\s*NMR\b",
                               r"\b31\s*P\s*NMR\b", r"δ\s*\(?\s*ppm", r"delta\s*\(?\s*ppm",
                               r"\bJ\s*\(?\s*Hz", r"\bJ\s*=\s*\d", r"coupling\s+constant",
                               r"chemical\s+shift", r"\bTMS\b"), ("NMR_SIGNALS",)),
    (TableIntent.DFT_COMPUTATION, (r"\bHartree\b", r"kcal\s*/\s*mol", r"kJ\s*/\s*mol",
                                   r"\bB3LYP\b", r"\bM06\b", r"\bωB97", r"basis\s+set",
                                   r"thermodynamic\s+propert", r"torsion\s+angles?",
                                   r"absolute\s+energies", r"\bfree\s+energy\b", r"\bDFT\b",
                                   r"\bGibbs\b", r"\bimaginary\b", r"zero[- ]point",
                                   r"\bZPE\b", r"\bΔ[EeGH]\b", r"\bdelta\s*[EeGH]\b"),
                                 ("DFT_SIGNALS",)),
    (TableIntent.CRYSTAL_DATA, (r"crystal\s+data", r"structure\s+refinement", r"space\s+group",
                                 r"\bwR2\b", r"\bR1\s*/\s*wR2\b", r"\bCCDC\b", r"atomic\s+coordinates",
                                 r"anisotropic\s+displacement", r"hydrogen\s+coordinates",
                                 r"bond\s+lengths?", r"bond\s+angles?", r"torsion\s+angles?\s*\[",
                                 r"hydrogen\s+bonds?", r"U\s*\(\s*eq\s*\)",
                                 r"crystallographic", r"refinement"), ("CRYSTAL_SIGNALS",)),
)

_RANGE_IN_HEADER_RE = re.compile(
    r"(?<![A-Za-z0-9])(\d{1,2})([a-z]{1,3})['′’]?\s*[\-\u2010-\u2015\u2212]\s*(?:\1\s*)?([a-z]{1,3})(?![A-Za-z0-9])",
    re.I,
)
_ENTRY_SUFFIX_RE = re.compile(r"^[\(\[]?([A-Za-z]{1,3})[\)\]]?$")
_TOC_DOTS_RE = re.compile(r"(?:\.{4,}|…{2,}|·{4,})")


def _table_text(table: dict[str, Any], *, limit: int = 12000, include_footnotes: bool = True) -> str:
    """Compact text used only for table-intent detection."""
    parts: list[str] = [str(table.get("caption") or ""), str(table.get("html") or "")]
    parts.extend(str(x) for x in (table.get("headers") or []))
    for row in (table.get("grid") or [])[:80]:
        parts.extend(str(x) for x in row)
    for cell in (table.get("cells") or [])[:600]:
        if isinstance(cell, dict):
            parts.append(str(cell.get("text") or ""))
    if include_footnotes:
        for fn in table.get("footnotes") or []:
            if isinstance(fn, dict):
                parts.append(str(fn.get("text") or ""))
            else:
                parts.append(str(fn))
    return "\n".join(parts)[:limit]


def _is_toc_like(table: dict[str, Any], text: str) -> bool:
    cap = str(table.get("caption") or "").strip().casefold()
    if cap in {"table of contents", "contents", "index"}:
        return True
    headers = [str(x).strip().casefold() for x in ((table.get("grid") or [None])[0] or table.get("headers") or [])] if (table.get("grid") or table.get("headers")) else []
    if headers[:2] == ["index", "page no."] or headers[:2] == ["index", "page no"]:
        return True
    return len(_TOC_DOTS_RE.findall(text)) >= 2


def _looks_like_coordinate_table(table: dict[str, Any]) -> bool:
    """Detect xyz / fractional-coordinate grids whose first column is an element."""
    grid = table.get("grid") or []
    rows = grid[1:] if len(grid) > 1 else grid
    if len(rows) < 3:
        return False
    hits = 0
    for row in rows:
        if not row:
            continue
        # Docling sometimes merges the element and x coordinate into the first
        # cell ("C -1.1939550"); count numeric tokens across the whole row.
        first = str(row[0]).strip().strip("()")
        tokens = re.findall(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", " ".join(str(c) for c in row))
        head = first.split()[0] if first.split() else ""
        if re.fullmatch(r"[A-Z][a-z]?", head) and len(tokens) >= 3:
            hits += 1
    return hits >= 3 and hits >= max(3, int(0.6 * len(rows)))


def _expand_range_labels(text: str) -> list[str]:
    """Expand simple same-prefix alphabetic ranges (e.g. 11a-11g, 3a–3l)."""
    norm = str(text or "").translate(str.maketrans({"–": "-", "—": "-", "−": "-", "‐": "-", "‑": "-", "‒": "-", "―": "-"}))
    out: list[str] = []
    for m in _RANGE_IN_HEADER_RE.finditer(norm):
        prefix, start, end = m.group(1), m.group(2).lower(), m.group(3).lower()
        if len(start) != len(end):
            continue
        def alpha_index(s: str) -> int:
            n = 0
            for ch in s:
                n = n * 26 + (ord(ch) - 96)
            return n
        a, b = alpha_index(start), alpha_index(end)
        if b < a or b - a > 80:
            continue
        width = len(start)
        for n in range(a, b + 1):
            value = n; suffix = ""
            while value:
                value, rem = divmod(value - 1, 26)
                suffix = chr(97 + rem) + suffix
            suffix = suffix.zfill(width)
            out.append(prefix + suffix)
    return out


def _header_footnote_marker(text: Any) -> str | None:
    """Trailing superscript marker on a header cell (e.g. 'Yield B [%]')."""
    s = _text(text)
    m = re.search(r"(?:^|\s)([A-Za-z])\s*(?:\[[^\]]*\]|\([^)]*\))?\s*$", s)
    if m:
        return m.group(1)
    m = re.search(r"\[\s*([A-Za-z0-9]{1,2})\s*\]\s*$", s)
    return m.group(1) if m else None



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


_YIELD_PERCENT_RE = re.compile(r"\s*%\s*$")


def parse_yield_text(raw: Any) -> tuple[float | None, str | None]:
    """Parse a transcribed yield cell without requiring a percent sign.

    Qualifiers (``>``, ``~`` etc.) and a trailing percent sign are ignored;
    the original whitespace-normalised text is returned for audit.  Empty
    input is ``(None, None)`` and unparsable text keeps its raw string with a
    ``None`` value so callers can emit a warning instead of guessing.
    """
    text = _text(raw)
    if not text and isinstance(raw, (int, float)) and not isinstance(raw, bool):
        text = str(raw)  # _text() drops numeric 0 via `value or ""`
    if not text:
        return None, None
    return _number(_YIELD_PERCENT_RE.sub("", text)), text


def _clean_label(value: Any) -> str:
    s = _text(value).replace(" ", "").replace("\u2212", "-")
    s = s.replace("–", "-").replace("’", "'").replace("′", "'")
    m = re.fullmatch(r"(\(?)(\d{1,2}[a-z]{1,3}(?:'|\u2032|\u2019){0,2})(\)?)", s, re.I)
    return m.group(2) if m else ""


#: ordered matchers; more specific time columns must come before generic time.
_HEADER_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("time_product_h", (r"\btime\b.*\(h\).*\bproduct", r"\btime\b.*\bh\b.*\bproduct")),
    ("time_nitrone_min", (r"\btime\b.*\(min\).*nitrone", r"\btime\b.*\bmin\b.*nitrone")),
    ("time_h", (r"\btime\b.*\(h\)", r"\btime\b.*\b(?:hour|hr|hrs|h)\b")),
    ("time_min", (r"\btime\b.*\(min\)", r"\btime\b.*\b(?:minute|minutes|min|mins)\b")),
    ("temperature", (r"\btemp(?:erature)?\b",)),
    ("solvent", (r"\bsolvent\b", r"\bmedium\b")),
    ("yield", (r"\byield\b", r"\byield\s*\(%?\)", r"%\s*yield")),
    ("conversion", (r"\bconv(?:ersion)?\b",)),
    ("ee", (r"\bee\b", r"\be\.?e\.?\b", r"enantiomeric\s+excess")),
    ("dr", (r"\bd\.?r\.?\b", r"diastereoselect")),
    ("metal_salt", (r"\bmetal\s*salt\b", r"\blewis\s+acid\b")),
    ("catalyst", (r"\bcatalyst\b", r"\bcatal\.?\s*$")),
    ("ligand", (r"\bligand\b",)),
    ("product", (r"^product\b", r"^compounds?\b", r"^cycloadducts?\b", r"^adducts?\b",
                 r"^product\s+(?:no|label|number)\b")),
    ("entry", (r"^entry\b", r"^entry\s+(?:no|number)\b", r"^sl\.?\s*no\.?$", r"^no\.?$", r"^#$")),
    ("substrate", (r"substrate", r"salicyl?aldehyde", r"dipolarophile", r"\balkene\b",
                   r"\balkyne\b", r"\bnitrone\b", r"\baldehyde\b")),
    ("rgroup", (r"^r\s*\d*$", r"^r\s*\^?\s*[1-9]\b.*", r"^r[- ]?group$")),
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


def _negative_intent(text: str) -> tuple[TableIntent | None, list[str]]:
    for intent, patterns, reasons in _NEGATIVE_TABLE_RULES:
        if any(re.search(p, text, re.I) for p in patterns):
            return intent, list(reasons)
    return None, []


def _caption_intent(caption: str) -> TableIntent | None:
    c = _lower(caption)
    if re.search(r"\boptimi[sz](?:e|ed|ation|ing)\b", c):
        return TableIntent.OPTIMIZATION_TABLE
    if re.search(r"\bscope\b|substrate|cycloaddition|cycloadditions|reductive\s+opening|ring[- ]opening|"
                 r"reaction\s+conditions?|synthesis\s+of|screening|library|substrate\s+scope", c):
        return TableIntent.SCOPE_TABLE
    return None


def classify_table(table: dict[str, Any]) -> dict[str, Any]:
    """Classify one table without converting an unknown table into a scope table.

    Order matters: negative chemistry signals (NMR/DFT/crystal) are checked
    before any positive scope rule.  The returned ``intent`` is the semantic
    class and ``read_status`` is the typed reading outcome.  ``role`` remains
    the legacy parser role consumed by :func:`extract_condition_plan`.
    """
    grid = table.get("grid") or []
    cells = table.get("cells") or []
    # Footnotes often legitimately mention NMR/Å/MS reagents; use the table
    # body for negative classification and keep footnotes as separate context.
    text = _table_text(table, include_footnotes=False)
    caption = _text(table.get("caption"))
    reasons: list[str] = []

    if _is_toc_like(table, text):
        return {"table_id": table.get("table_id"), "page": table.get("page"), "caption": caption,
                "role": "other", "intent": TableIntent.OTHER.value,
                "read_status": TableReadStatus.NOT_APPLICABLE.value,
                "reason_codes": ["TOC_OR_INDEX"], "headers": [], "columns": {}, "header_row": 0,
                "num_rows": table.get("num_rows"), "num_cols": table.get("num_cols")}

    negative, reasons = _negative_intent(text)
    header_row = detect_header_row(table)
    headers = [_text(x) for x in grid[header_row]] if grid and header_row < len(grid) else list(table.get("headers") or [])
    cols = classify_columns(headers)

    if negative is None and _looks_like_coordinate_table(table):
        negative, reasons = TableIntent.DFT_COMPUTATION, ["COORDINATE_TABLE"]

    has_grid = bool(grid) and any(bool(r) for r in grid)
    has_cells = bool(cells) or has_grid
    cap_intent = _caption_intent(caption)
    entry = "entry" in cols
    scope_signal = any(k in cols for k in ("yield", "conversion", "ee", "dr", "product", "substrate", "rgroup"))
    cond_signal = bool({"metal_salt", "catalyst", "ligand", "temperature", "solvent"} & set(cols))
    is_optimization = (cap_intent == TableIntent.OPTIMIZATION_TABLE) or (
        entry and ({"yield", "conversion"} & set(cols)) and cond_signal and not ({"product", "substrate", "rgroup"} & set(cols)))
    is_scope = (not is_optimization) and entry and (
        ("product" in cols or "rgroup" in cols)
        or (cap_intent == TableIntent.SCOPE_TABLE and scope_signal)
    )

    if negative is not None:
        intent, status, role = negative, TableReadStatus.NOT_APPLICABLE, "other"
    elif is_scope:
        intent, role = TableIntent.SCOPE_TABLE, "scope"
        status = TableReadStatus.GRID_PARSED if has_grid else TableReadStatus.PRESENT_NO_CELLS
        if has_grid and not (entry and ("product" in cols or "substrate" in cols or "rgroup" in cols)):
            status = TableReadStatus.CLASSIFIER_REJECTED
            reasons = reasons + ["SCOPE_COLUMNS_UNRECOGNIZED"]
    elif is_optimization:
        intent, role = TableIntent.OPTIMIZATION_TABLE, "optimization"
        status = TableReadStatus.GRID_PARSED if has_grid else TableReadStatus.PRESENT_NO_CELLS
        if has_grid and not (entry and ({"yield", "conversion", "ee"} & set(cols) or cond_signal)):
            status = TableReadStatus.CLASSIFIER_REJECTED
            reasons = reasons + ["OPTIMIZATION_COLUMNS_UNRECOGNIZED"]
    elif cap_intent is not None:
        intent, role = cap_intent, ("scope" if cap_intent == TableIntent.SCOPE_TABLE else "optimization")
        status = TableReadStatus.CLASSIFIER_REJECTED if has_grid else TableReadStatus.PRESENT_NO_CELLS
        reasons = reasons + ["CAPTION_PROMISES_REACTION_TABLE"]
    else:
        intent, status, role = TableIntent.OTHER, TableReadStatus.NOT_APPLICABLE, "other"
        reasons = reasons + ["NO_REACTION_TABLE_SIGNAL"]

    return {"table_id": table.get("table_id"), "page": table.get("page"), "caption": caption,
            "role": role, "intent": intent.value, "read_status": status.value,
            "reason_codes": sorted(set(reasons)), "headers": headers, "columns": cols,
            "header_row": header_row, "num_rows": table.get("num_rows"), "num_cols": table.get("num_cols")}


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


def _header_range_lookup(header: str) -> dict[str, str]:
    """Map an entry suffix (``a``, ``b`` …) to a full label from a header range."""
    out: dict[str, str] = {}
    for full in _expand_range_labels(header):
        suffix = re.sub(r"^\d+", "", full)
        if suffix:
            out[suffix.casefold()] = full
            out[suffix.casefold()[-1]] = full
    return out


def parse_scope_table(table: dict[str, Any]) -> dict[str, Any]:
    """Parse one scope table into label rows with condition values + evidence refs."""
    meta = classify_table(table); cols = meta["columns"]; grid = table.get("grid") or []
    if meta["role"] != "scope": return {**meta, "rows": []}
    headers = meta.get("headers") or []
    product_range = _header_range_lookup(headers[cols["product"]]) if "product" in cols and cols["product"] < len(headers) else {}
    substrate_range = _header_range_lookup(headers[cols["substrate"]]) if "substrate" in cols and cols["substrate"] < len(headers) else {}
    header_markers = {role: _header_footnote_marker(headers[idx]) for role, idx in cols.items()
                      if idx is not None and idx < len(headers)}
    header_markers = {k: v for k, v in header_markers.items() if v}
    header_rows = set(table.get("header_rows") or []) | {int(meta.get("header_row") or 0)}
    start_row = max(header_rows) + 1
    rows: list[dict[str, Any]] = []
    for ridx, row in enumerate(grid):
        if ridx < start_row or not row: continue
        def cell(role: str) -> str:
            i = cols.get(role); return _text(row[i]) if i is not None and i < len(row) else ""
        entry_raw = cell("entry")
        entry_token = entry_raw.strip().strip("()[] ").casefold()
        label = _clean_label(cell("product"))
        derived = product_range.get(entry_token) or product_range.get(entry_token[-1:] if entry_token else "")
        if not derived and re.fullmatch(r"\d+", entry_token):
            ordered = list(dict.fromkeys(product_range.values()))
            idx = int(entry_token) - 1
            if 0 <= idx < len(ordered):
                derived = ordered[idx]
        if not label:
            label = derived or ""
        if not label: continue
        substrate_label = substrate_range.get(entry_token) or substrate_range.get(entry_token[-1:] if entry_token else "")
        entry = _number(entry_raw)
        entry_i = int(entry) if entry is not None and float(entry).is_integer() else entry
        if entry_i is None and entry_token:
            entry_i = entry_token
        time_h = _number(cell("time_product_h")) if "time_product_h" in cols else (_number(cell("time_h")) if "time_h" in cols else None)
        time_nit = _number(cell("time_nitrone_min")) if "time_nitrone_min" in cols else (_number(cell("time_min")) if "time_min" in cols else None)
        yraw = cell("yield"); ym = re.search(r"(?:[<>≤≥]\s*)?\d+(?:\.\d+)?\s*%", yraw)
        ytxt = ym.group(0) if ym else (yraw + ("%" if yraw and not yraw.endswith("%") else ""))
        yval = _number(ytxt)
        temp = _number(cell("temperature")) if "temperature" in cols else None
        solvent = cell("solvent") or None
        row_text = _text(" | ".join(x for x in row if _text(x)))
        row_indices = [cols[k] for k in ("entry", "product", "time_product_h", "time_nitrone_min", "yield", "conversion") if k in cols]
        geom = _row_geometry(table, ridx, row_indices)
        geom_all = _row_geometry(table, ridx)
        row_cells = [{"row": c.get("row"), "col": c.get("col"), "text": c.get("text"),
                      "bbox_pdf_points": c.get("bbox_pdf_points"), "row_span": c.get("row_span"),
                      "col_span": c.get("col_span")}
                     for c in (table.get("cells") or []) if c.get("row") == ridx]
        cells_ref = row_cells
        evidence: list[dict[str, Any]] = []
        label_box = _row_geometry(table, ridx, [cols["product"]]).get("bbox_pdf_points") if "product" in cols else None
        evidence.append(_evidence(table.get("page"), label_box or geom.get("bbox_pdf_points") or geom_all["bbox_pdf_points"],
                                  row_text, "product_label", "table_conditions", table_id=table.get("table_id"), cell_refs=cells_ref))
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
        if yval is not None:
            ybox = _row_geometry(table, ridx, [cols["yield"]]).get("bbox_pdf_points") if "yield" in cols else None
            evidence.append(_evidence(table.get("page"), ybox or geom_all["bbox_pdf_points"], yraw,
                                      "yield_value", "table_conditions", table_id=table.get("table_id"), cell_refs=cells_ref))
        labels = [label]
        if substrate_label and substrate_label not in labels:
            labels.append(substrate_label)
        rows.append({"label": label, "labels": labels, "substrate_label": substrate_label or None,
                     "product_label": label, "entry": entry_i, "entry_raw": entry_raw or None, "row_index": ridx, "row_text": row_text,
                     "yield_raw": ytxt or None, "yield_value": yval, "ee": _number(cell("ee")) if "ee" in cols else None,
                     "dr": _number(cell("dr")) if "dr" in cols else None,
                     "time_h": time_h, "time_nitrone_min": time_nit, "temperature_c": temp, "solvent": solvent,
                     "row_bbox_pdf_points": geom_all.get("bbox_pdf_points"), "cells": row_cells,
                     "footnote_markers": header_markers, "evidence": evidence})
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
        info = classify_table(t); classified.append({k: info.get(k) for k in (
            "table_id", "page", "role", "intent", "read_status", "reason_codes", "columns", "headers", "header_row")})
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
            "tables": classified, "scope_tables": [{k: st.get(k) for k in ("table_id", "page", "caption", "role", "intent", "read_status", "columns", "headers", "header_row")} for st in scope_tables],
            "optimization_tables": [{k: ot.get(k) for k in ("table_id", "page", "caption", "role", "intent", "read_status", "columns", "headers", "header_row")} for ot in optimization_tables],
            "scope_rows": scope_rows, "optimization_rows": optimization_rows, "temperature_candidates": temp_candidates, "selected_temperature": temp,
            "warnings": warnings,
            "counts": {"scope_tables": len(scope_tables), "scope_rows": len(scope_rows), "with_time_h": sum(r.get("time_h") is not None for r in scope_rows),
                       "with_temperature_c": sum(r.get("temperature_c") is not None for r in scope_rows), "optimization_tables": len(optimization_tables),
                       "optimization_rows": len(optimization_rows), "warnings": len(warnings)}}
