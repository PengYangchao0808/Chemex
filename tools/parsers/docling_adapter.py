"""Docling -> ChemEx DocumentAssets adapter (ChemEx V2 Phase 1).

This module has two halves:

* a pure-data builder that turns a Docling ``DoclingDocument.export_to_dict()``
  mapping into the ChemEx asset contract (no Docling import needed);
* a worker entry point that runs ``DocumentConverter`` in an isolated Python
  environment and writes the cache-shaped layout/content plus the Docling JSON.

Coordinate contract -- never mix these up:
  Docling provenance tables/pictures/text generally arrive in BOTTOMLEFT PDF
  points.  Every such bbox is passed through ``bbox.to_top_left_origin(page_height)``
  before it is written.  CELL bboxes from Docling are already TOPLEFT in the
  current release; the same helper is a no-op for them and records the source
  origin.  Output keys are always ``bbox_pdf_points`` (TOPLEFT, y down, PDF pt)
  and ``bbox_norm`` ([0,1] on the unrotated page).
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import html as html_lib
import io
import json
import os
import re
import sys
import time
import unicodedata
from pathlib import Path
from typing import Any

ASSET_SCHEMA = "chemex.document-assets.v1"
DOCLING_VERSION = "2.159.1"
DOCLING_PARSER_VERSION = "chemex-docling-2.159.1-assets-v1"
DEFAULT_IMAGES_SCALE = 4.0
DEFAULT_TABLE_MODE = "accurate"
WORKSPACE = Path(__file__).resolve().parents[4]
DEFAULT_HF_HOME = WORKSPACE / "data" / "compute" / "cache" / "docling_hf"


def _config(images_scale: float = DEFAULT_IMAGES_SCALE) -> dict[str, Any]:
    return {
        "engine": "docling",
        "docling_version": DOCLING_VERSION,
        "images_scale": float(images_scale),
        "do_ocr": "auto",
        "do_table_structure": True,
        "table_structure_mode": DEFAULT_TABLE_MODE,
        "do_cell_matching": True,
        "generate_picture_images": True,
        "coordinate_output": "TOPLEFT_PDF_POINTS+normalized",
        "asset_schema": ASSET_SCHEMA,
    }


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


DOCLING_PARSER_CONFIG = _config()
DOCLING_PARSER_CONFIG_HASH = hashlib.sha256(_canonical(DOCLING_PARSER_CONFIG).encode("utf-8")).hexdigest()


def docling_parse_key(document_sha256: str, images_scale: float = DEFAULT_IMAGES_SCALE) -> str:
    cfg = DOCLING_PARSER_CONFIG if float(images_scale) == DEFAULT_IMAGES_SCALE else _config(images_scale)
    return hashlib.sha256((document_sha256 + DOCLING_PARSER_VERSION + hashlib.sha256(_canonical(cfg).encode("utf-8")).hexdigest()).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# text and geometry helpers (pure, unit-testable without docling)
# ---------------------------------------------------------------------------
_LIGATURES = {
    "\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl",
    "\ue09d": "ft", "\ue09e": "ff", "\ue09f": "ffi", "\ue0a0": "ffl",
    "\ue103": "fi", "\ue104": "fl",
}


def normalize_text(value: Any) -> str:
    """NFKC + ligature repair + Docling glyph ``\x0e`` degree repair + whitespace collapse.

    The returned string is what the assets layout uses; the original exported
    Docling JSON remains the lossless source for the unmodified glyphs.
    """
    if value is None: return ""
    s = str(value)
    s = s.replace("\x0e", "\u00b0").replace("\u00ad", "").replace("\u200b", "").replace("\ufeff", "")
    s = s.replace("\xa0", " ")
    for old, new in _LIGATURES.items(): s = s.replace(old, new)
    s = unicodedata.normalize("NFKC", s)
    s = re.sub(r"°\s+C\b", "°C", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def _origin_value(bbox: Any) -> str:
    origin = getattr(bbox, "coord_origin", None)
    if origin is None and isinstance(bbox, dict): origin = bbox.get("coord_origin", "TOPLEFT")
    origin = getattr(origin, "value", origin) or "TOPLEFT"
    return str(origin).upper()


def _to_top_left_tuple(bbox: Any, page_height: float) -> tuple[float, float, float, float, str]:
    """Return (x0,y0,x1,y1) TOPLEFT PDF points and the source origin.

    For real Docling BoundingBox objects we *always* call
    ``bbox.to_top_left_origin(page_height)`` (the documented conversion API).
    Dict inputs (exported JSON) are converted with the same math so the builder
    is testable without importing docling.
    """
    origin = _origin_value(bbox)
    if hasattr(bbox, "to_top_left_origin"):
        box = bbox.to_top_left_origin(page_height)
        vals = [float(box.l), float(box.t), float(box.r), float(box.b)]
    elif isinstance(bbox, dict):
        l, t, r, b = (float(bbox[k]) for k in ("l", "t", "r", "b"))
        if origin == "BOTTOMLEFT": vals = [l, page_height - t, r, page_height - b]
        else: vals = [l, t, r, b]
    elif isinstance(bbox, (list, tuple)) and len(bbox) == 4:
        vals = [float(x) for x in bbox]
    else:
        raise ValueError(f"unsupported bbox: {bbox!r}")
    x0, x1 = sorted((vals[0], vals[2])); y0, y1 = sorted((vals[1], vals[3]))
    return x0, y0, x1, y1, origin


def bbox_fields(bbox: Any, page_width: float, page_height: float) -> dict[str, Any]:
    """TOPLEFT PDF-points bbox plus normalised [0,1] bbox (clipped)."""
    x0, y0, x1, y1, origin = _to_top_left_tuple(bbox, page_height)
    x0 = min(max(0.0, x0), page_width); x1 = min(max(0.0, x1), page_width)
    y0 = min(max(0.0, y0), page_height); y1 = min(max(0.0, y1), page_height)
    return {
        "bbox_pdf_points": [round(x0, 3), round(y0, 3), round(x1, 3), round(y1, 3)],
        "bbox_norm": [round(x0 / page_width, 6), round(y0 / page_height, 6), round(x1 / page_width, 6), round(y1 / page_height, 6)],
        "bbox_source_origin": origin,
    }


def _area(box: list[float]) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def _intersection(a: list[float], b: list[float]) -> float:
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


def iou(a: list[float], b: list[float]) -> float:
    inter = _intersection(a, b); union = _area(a) + _area(b) - inter
    return inter / union if union > 0 else 0.0


def overlap_over_self(inner: list[float], outer: list[float]) -> float:
    area = _area(inner)
    return _intersection(inner, outer) / area if area > 0 else 0.0


# ---------------------------------------------------------------------------
# heading / caption classification
# ---------------------------------------------------------------------------
HEADING_LABELS = {"section_header", "title"}


def classify_heading(text: str) -> str:
    low = normalize_text(text).casefold()
    patterns: tuple[tuple[str, str], ...] = (
        ("general_procedure", r"\bgeneral\s+(?:procedure|method|methods|procedure for)"),
        ("characterization", r"characteri[sz]ation|selected spectral|spectral data|spectroscopic data|analytical data"),
        ("experimental", r"\bexperimental\b|\bgeneral information\b|materials and methods|\bgeneral methods\b"),
        ("discussion", r"\bresults? and discussion\b|\bdiscussion\b|\bconclusions?\b"),
        ("introduction", r"\bintroduction\b"),
        ("supporting_information", r"supporting information|supplementary"),
        ("abstract", r"\babstract\b|graphical abstract"),
        ("references", r"\breferences?\b|\bnotes and references\b|\bnotes\b"),
        ("acknowledgements", r"acknowledg"),
        ("author_info", r"author contributions|corresponding author|conflicts? of interest|data availability|associated content"),
        ("front_matter", r"rsc advances|^paper$|^communication$|^article$|^letter$|^report$"),
    )
    for label, pattern in patterns:
        if re.search(pattern, low): return label
    return "other"


def _caption_kind(text: str) -> str:
    s = normalize_text(text)
    if re.match(r"^\s*scheme\b", s, re.I): return "scheme"
    if re.match(r"^\s*(?:fig\.?|figure)\b", s, re.I): return "figure"
    if re.match(r"^\s*(?:table|chart)\b", s, re.I): return "table"
    return "picture"


# ---------------------------------------------------------------------------
# table / picture builders
# ---------------------------------------------------------------------------
def _cell_text(cell: Any) -> str:
    if isinstance(cell, dict): return normalize_text(cell.get("text", ""))
    return normalize_text(getattr(cell, "text", ""))


def _grid_from_cells(cells: list[dict[str, Any]], num_rows: int, num_cols: int) -> list[list[str]]:
    grid = [["" for _ in range(num_cols)] for _ in range(num_rows)]
    for c in cells:
        for r in range(c["row"], min(c["row"] + c.get("row_span", 1), num_rows)):
            for k in range(c["col"], min(c["col"] + c.get("col_span", 1), num_cols)):
                grid[r][k] = c["text"]
    return grid


def _table_html(cells: list[dict[str, Any]], grid: list[list[str]], caption: str = "") -> str:
    # Use the spanning source cells when available; fall back to the dense grid.
    if cells:
        by_row: dict[int, list[dict[str, Any]]] = {}
        for c in cells: by_row.setdefault(c["row"], []).append(c)
        ordered: list[str] = []
        for r in range(len(grid)):
            row_cells = sorted(by_row.get(r, []), key=lambda x: x["col"])
            if not row_cells: row_cells = [{"text": grid[r][j], "row_span": 1, "col_span": 1, "column_header": False} for j in range(len(grid[r]))]
            tags = []
            for c in row_cells:
                tag = "th" if c.get("column_header") else "td"
                attrs = ""
                if c.get("row_span", 1) > 1: attrs += f' rowspan="{c["row_span"]}"'
                if c.get("col_span", 1) > 1: attrs += f' colspan="{c["col_span"]}"'
                tags.append(f"<{tag}{attrs}>{html_lib.escape(c.get('text','')).replace(chr(10), '<br>')}</{tag}>")
            ordered.append("<tr>" + "".join(tags) + "</tr>")
        body = "\n".join(ordered)
    else:
        body = "\n".join("<tr>" + "".join(f"<td>{html_lib.escape(x)}</td>" for x in row) + "</tr>" for row in grid)
    cap = f"<caption>{html_lib.escape(caption)}</caption>" if caption else ""
    return f"<table>{cap}<tbody>\n{body}\n</tbody></table>"


def _build_tables(document: dict[str, Any], page_sizes: dict[int, tuple[float, float]],
                  caption_candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    tables: list[dict[str, Any]] = []
    used_captions: set[int] = set()
    for t_index, raw in enumerate(document.get("tables", []) or []):
        prov = raw.get("prov") or []
        if not prov: continue
        p0 = prov[0]; page = int(p0.get("page_no") or 1); page_w, page_h = page_sizes.get(page, (0.0, 0.0))
        if page_w <= 0 or page_h <= 0: continue
        box = bbox_fields(p0.get("bbox"), page_w, page_h)
        data = raw.get("data") or {}; raw_cells = data.get("table_cells") or []
        cells: list[dict[str, Any]] = []
        for c in raw_cells:
            rec: dict[str, Any] = {
                "row": int(c.get("start_row_offset_idx", 0)), "col": int(c.get("start_col_offset_idx", 0)),
                "row_span": int(c.get("row_span", 1) or 1), "col_span": int(c.get("col_span", 1) or 1),
                "text": normalize_text(c.get("text", "")),
                "column_header": bool(c.get("column_header", False)), "row_header": bool(c.get("row_header", False)),
            }
            if c.get("bbox") is not None: rec.update(bbox_fields(c["bbox"], page_w, page_h))
            cells.append(rec)
        num_rows = int(data.get("num_rows") or 0); num_cols = int(data.get("num_cols") or 0)
        if not num_rows and cells: num_rows = max(c["row"] + c["row_span"] for c in cells)
        if not num_cols and cells: num_cols = max(c["col"] + c["col_span"] for c in cells)
        grid = _grid_from_cells(cells, num_rows, num_cols)
        header_rows = sorted({c["row"] for c in cells if c.get("column_header")})
        headers: list[str] = []
        for col in range(num_cols):
            parts = [grid[r][col] for r in header_rows if r < num_rows and grid[r][col] and (col >= len(grid[r]) or True)]
            headers.append(" ".join(dict.fromkeys(p for p in parts if p)))
        if not any(headers): headers = [grid[0][j] if grid and j < len(grid[0]) else "" for j in range(num_cols)]
        # Caption: prefer a caption text item on the same page; use nearest y-gap.
        caption = ""; caption_source = None; caption_ref = None
        candidates = [(ci, c) for ci, c in enumerate(caption_candidates) if c["page"] == page and ci not in used_captions]
        if candidates:
            def _gap(c: dict[str, Any]) -> float:
                b = c["bbox_pdf_points"]
                return min(abs(b[1] - box["bbox_pdf_points"][3]), abs(box["bbox_pdf_points"][1] - b[3]), abs((b[1] + b[3]) / 2 - (box["bbox_pdf_points"][1] + box["bbox_pdf_points"][3]) / 2))
            ci, best = min(candidates, key=lambda pair: _gap(pair[1]))
            caption = best["text"]; caption_source = "docling_text_caption"; caption_ref = best.get("block_id"); used_captions.add(ci)
        # Footnotes immediately below the table on the same page.
        footnotes: list[dict[str, Any]] = []
        # (caller adds them because it has all blocks; see build_document_assets)
        table_id = f"table-{t_index + 1:03d}"
        tables.append({
            "table_id": table_id, "page": page, **box,
            "caption": caption, "caption_source": caption_source, "caption_ref": caption_ref,
            "num_rows": num_rows, "num_cols": num_cols, "header_rows": header_rows, "headers": headers,
            "grid": grid, "cells": cells, "footnotes": footnotes,
            "html": _table_html(cells, grid, caption),
            "docling_ref": raw.get("self_ref"), "orientation": data.get("orientation"),
        })
    return tables


def _attach_table_footnotes(tables: list[dict[str, Any]], blocks: list[dict[str, Any]]) -> None:
    for table in tables:
        tb = table["bbox_pdf_points"]; low = []
        for b in blocks:
            if b["page"] != table["page"]: continue
            is_note = bool(re.match(r"^\s*(?:\[[a-z]\]|\([a-z]\)|[a-z]\)|[a-z]\s)\s*", b["text"], re.I))
            if b.get("label") not in {"footnote", "list_item"} and not is_note: continue
            bb = b["bbox_pdf_points"]
            if bb[1] >= tb[3] - 8 and bb[1] <= tb[3] + 180 and min(bb[2], tb[2]) > max(bb[0], tb[0]):
                if b.get("label") == "footnote" or is_note:
                    low.append({"text": b["text"], "page": b["page"], "bbox_pdf_points": bb, "bbox_norm": b["bbox_norm"], "block_id": b.get("block_id")})
        low.sort(key=lambda x: x["bbox_pdf_points"][1])
        table["footnotes"] = low


def _decode_picture_image(raw: dict[str, Any]) -> tuple[bytes | None, str, int | None, int | None, float | None]:
    img = raw.get("image") or {}
    if not isinstance(img, dict): return None, "image/png", None, None, None
    mime = img.get("mimetype") or "image/png"
    uri = img.get("uri") or ""
    data = None
    if isinstance(uri, str) and uri.startswith("data:") and "," in uri:
        try: data = base64.b64decode(uri.split(",", 1)[1])
        except Exception: data = None
    if data is None: return None, mime, None, None, img.get("dpi")
    w = h = None
    try:
        from PIL import Image
        with Image.open(io.BytesIO(data)) as im: w, h = im.size
        if mime != "image/png":
            with Image.open(io.BytesIO(data)) as im:
                buf = io.BytesIO(); im.convert("RGB").save(buf, format="PNG"); data = buf.getvalue(); mime = "image/png"
    except Exception:
        pass
    size = img.get("size") or {}
    if w is None: w = int(float(size.get("width") or 0)) or None
    if h is None: h = int(float(size.get("height") or 0)) or None
    return data, mime, w, h, img.get("dpi")


def _build_pictures(document: dict[str, Any], page_sizes: dict[int, tuple[float, float]], tables: list[dict[str, Any]], out_dir: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    picture_records: list[dict[str, Any]] = []; schemes: list[dict[str, Any]] = []
    tables_by_page: dict[int, list[list[float]]] = {}
    for t in tables: tables_by_page.setdefault(t["page"], []).append(t["bbox_pdf_points"])
    schemes_dir = out_dir / "schemes"; pictures_dir = out_dir / "pictures"
    for i, raw in enumerate(document.get("pictures", []) or []):
        prov = raw.get("prov") or []
        if not prov: continue
        p0 = prov[0]; page = int(p0.get("page_no") or 1); pw, ph = page_sizes.get(page, (0.0, 0.0))
        if pw <= 0 or ph <= 0: continue
        box = bbox_fields(p0.get("bbox"), pw, ph); pts = box["bbox_pdf_points"]
        # exported Docling JSON stores caption refs, not flattened strings: caller attaches text map
        cap = normalize_text(raw.get("_chemex_caption", ""))
        kind = _caption_kind(cap)
        table_like = kind == "table" or any(overlap_over_self(pts, tb) > 0.35 or iou(pts, tb) > 0.3 for tb in tables_by_page.get(page, []))
        area = _area(pts)
        selected = (not table_like) and (kind in {"scheme", "figure"} or area >= 8000.0)
        if selected: role = kind if kind in {"scheme", "figure"} else "unlabelled_picture"
        elif table_like: role = "table_image"
        elif area < 3000.0: role = "icon"
        else: role = "supporting_picture"
        data, mime, w, h, dpi = _decode_picture_image(raw)
        rel_path = None; pid = f"picture-{i + 1:03d}"
        if data is not None:
            target_dir = schemes_dir if selected else pictures_dir
            target_dir.mkdir(parents=True, exist_ok=True)
            rel_path = f"{target_dir.name}/{pid}.png"
            (out_dir / rel_path).write_bytes(data)
        rec = {"picture_id": pid, "page": page, **box, "caption": cap,
               "caption_kind": kind, "role": role, "selected_as_scheme": bool(selected),
               "image_path": rel_path, "width_px": w, "height_px": h, "dpi": dpi,
               "docling_ref": raw.get("self_ref")}
        picture_records.append(rec)
        if selected:
            schemes.append({"scheme_id": f"scheme-{len(schemes) + 1:03d}", "picture_id": pid, "page": page,
                            **box, "caption": cap, "caption_kind": kind, "kind": role if role != "unlabelled_picture" else "picture",
                            "label": (re.match(r"^\s*((?:Scheme|Fig\.?|Figure)\s*[A-Za-z0-9.-]+)", cap, re.I).group(1) if re.match(r"^\s*((?:Scheme|Fig\.?|Figure)\s*[A-Za-z0-9.-]+)", cap, re.I) else ""),
                            "image_path": rel_path, "width_px": w, "height_px": h, "dpi": dpi,
                            "docling_ref": raw.get("self_ref"), "source": "docling_picture"})
    return picture_records, schemes


# ---------------------------------------------------------------------------
# main builder
# ---------------------------------------------------------------------------
def _page_sizes(document: dict[str, Any], pdf_meta: dict[int, dict[str, Any]] | None = None) -> dict[int, tuple[float, float]]:
    out: dict[int, tuple[float, float]] = {}
    for key, value in (document.get("pages") or {}).items():
        size = value.get("size") or {}; w = float(size.get("width") or 0); h = float(size.get("height") or 0)
        if w > 0 and h > 0: out[int(key)] = (w, h)
    for pno, meta in (pdf_meta or {}).items():
        if pno not in out or out[pno][0] <= 0: out[pno] = (float(meta.get("width") or 0), float(meta.get("height") or 0))
    return out


def _pdf_meta(pdf_path: Path) -> dict[int, dict[str, Any]]:
    try:
        import pymupdf  # type: ignore
        doc = pymupdf.open(str(pdf_path)); out: dict[int, dict[str, Any]] = {}
        try:
            for idx, page in enumerate(doc, 1):
                txt = page.get_text("text") or ""
                out[idx] = {"width": float(page.rect.width), "height": float(page.rect.height), "rotation": int(page.rotation), "text_chars": len(txt.strip())}
        finally: doc.close()
        return out
    except Exception: return {}


def _caption_text_from_document(document: dict[str, Any]) -> dict[str, str]:
    """Docling picture captions are references; resolve them from the exported dict."""
    out: dict[str, str] = {}
    texts = {t.get("self_ref"): t.get("text", "") for t in (document.get("texts") or [])}
    for raw in (document.get("pictures") or []) + (document.get("tables") or []):
        caps = []
        for cap in raw.get("captions") or []:
            ref = cap.get("$ref") if isinstance(cap, dict) else None
            if ref and ref in texts: caps.append(texts[ref])
        if caps: out[str(raw.get("self_ref"))] = " ".join(caps)
    return out


def _find_legacy_schemes(legacy_docindex: Any) -> list[dict[str, Any]]:
    if not legacy_docindex: return []
    if isinstance(legacy_docindex, dict) and "index" in legacy_docindex: legacy_docindex = legacy_docindex["index"]
    if not isinstance(legacy_docindex, dict): return []
    out = []
    for f in legacy_docindex.get("figures") or []:
        if isinstance(f, dict) and isinstance(f.get("bbox"), list) and f.get("page") is not None: out.append(f)
    return out


def _crop_legacy_pdf(pdf_path: Path, page: int, pts: list[float], out_path: Path, zoom: float = 4.0) -> bool:
    try:
        import pymupdf  # type: ignore
        doc = pymupdf.open(str(pdf_path))
        try:
            p = doc[page - 1]; rect = pymupdf.Rect(pts) & p.rect
            if rect.is_empty: return False
            pix = p.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=rect, alpha=False)
            out_path.parent.mkdir(parents=True, exist_ok=True); pix.save(str(out_path))
            return True
        finally: doc.close()
    except Exception: return False


def build_document_assets(document: dict[str, Any], out_dir: str | Path, *, pdf_path: str | Path | None = None,
                           doc_id: str | None = None, paper_id: str | None = None, doc_type: str | None = None,
                           legacy_docindex: Any = None, source_pdf: str | None = None,
                           created_at: str | None = None) -> dict[str, Any]:
    """Build the normalized asset contract from an exported DoclingDocument dict."""
    from datetime import datetime, timezone
    out_dir = Path(out_dir); out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter(); pdf = Path(pdf_path).resolve() if pdf_path else None
    meta = _pdf_meta(pdf) if pdf and pdf.is_file() else {}
    page_sizes = _page_sizes(document, meta); page_numbers = sorted(page_sizes) or list(range(1, len(document.get("pages") or {}) + 1))
    caption_texts = _caption_text_from_document(document)
    blocks: list[dict[str, Any]] = []; warnings: list[str] = []
    per_page_count: dict[int, int] = {}
    for idx, raw in enumerate(document.get("texts", []) or []):
        prov = raw.get("prov") or []
        if not prov: continue
        p0 = prov[0]; page = int(p0.get("page_no") or 1); pw, ph = page_sizes.get(page, (0.0, 0.0))
        if pw <= 0 or ph <= 0: continue
        text = normalize_text(raw.get("text", ""))
        if not text: continue
        per_page_count[page] = per_page_count.get(page, 0) + 1
        block_id = f"p{page:03d}-t{idx:04d}"
        rec = {"block_id": block_id, "page": page, **bbox_fields(p0.get("bbox"), pw, ph), "text": text,
               "label": str(raw.get("label") or "text"), "docling_ref": raw.get("self_ref"),
               "section_type": "front_matter", "section_id": None}
        if raw.get("level") is not None: rec["level"] = raw.get("level")
        blocks.append(rec)
    # Sections: a heading starts a section; block order follows Docling text order.
    sections: list[dict[str, Any]] = []; current: dict[str, Any] | None = None
    for b in blocks:
        if b["label"] in HEADING_LABELS:
            stype = classify_heading(b["text"]); current = {"section_id": f"sec-{len(sections) + 1:03d}", "type": stype,
                "title": b["text"], "page": b["page"], "level": b.get("level", 1), "heading_block_id": b["block_id"],
                "bbox_pdf_points": b["bbox_pdf_points"], "bbox_norm": b["bbox_norm"], "block_ids": [], "text": ""}
            sections.append(current)
        if current is None:
            current = {"section_id": "sec-000", "type": "front_matter", "title": "", "page": b["page"], "level": 0,
                       "heading_block_id": None, "bbox_pdf_points": None, "bbox_norm": None, "block_ids": [], "text": ""}
            sections.append(current)
        b["section_type"] = current["type"]; b["section_id"] = current["section_id"]; current["block_ids"].append(b["block_id"])
    for s in sections:
        its = [b["text"] for b in blocks if b["block_id"] in set(s["block_ids"])]
        s["text"] = "\n".join(its); s["block_count"] = len(s["block_ids"])
    # Table captions: Docling caption TextItems + resolved floating captions.
    caption_candidates: list[dict[str, Any]] = [b for b in blocks if re.match(r"^\s*table\b", b["text"], re.I) and b.get("label") not in {"page_header", "page_footer"}]
    tables = _build_tables(document, page_sizes, caption_candidates)
    # Some exports link captions via refs only; backfill from resolved caption map.
    for t in tables:
        if not t["caption"] and t.get("docling_ref") in caption_texts:
            t["caption"] = normalize_text(caption_texts[t["docling_ref"]]); t["caption_source"] = "docling_caption_ref"
    _attach_table_footnotes(tables, blocks)
    # Give tables a section from the closest preceding heading by page/top.
    heading_blocks = [b for b in blocks if b.get("label") in HEADING_LABELS]
    def _section_at(page: int, top: float) -> tuple[str, str | None]:
        same = [b for b in heading_blocks if b["page"] == page and b["bbox_pdf_points"][1] <= top + 2]
        if same:
            h = max(same, key=lambda x: x["bbox_pdf_points"][1]); return h["section_type"], h["section_id"]
        earlier = [b for b in heading_blocks if b["page"] < page]
        if earlier:
            h = max(earlier, key=lambda x: (x["page"], x["bbox_pdf_points"][1])); return h["section_type"], h["section_id"]
        return "front_matter", None
    for t in tables:
        st, sid = _section_at(t["page"], t["bbox_pdf_points"][1]); t["section_type"] = st; t["section_id"] = sid
    # Pictures need captions: resolve caption refs into raw copies before building.
    pics_raw = [dict(r, _chemex_caption=caption_texts.get(str(r.get("self_ref")), "")) for r in (document.get("pictures") or [])]
    picture_records, schemes = _build_pictures({**document, "pictures": pics_raw}, page_sizes, tables, out_dir)
    for p in picture_records:
        st, sid = _section_at(p["page"], p["bbox_pdf_points"][1]); p["section_type"] = st; p["section_id"] = sid
    for s in schemes:
        st, sid = _section_at(s["page"], s["bbox_pdf_points"][1]); s["section_type"] = st; s["section_id"] = sid
    # Legacy docindex comparison + fallback for schemes Docling did not picture.
    legacy_figs = _find_legacy_schemes(legacy_docindex)
    if legacy_figs:
        for s in schemes:
            best = max(legacy_figs, key=lambda f: iou(s["bbox_pdf_points"], f["bbox"]) if int(f.get("page", 0)) == s["page"] else 0.0)
            score = iou(s["bbox_pdf_points"], best["bbox"]) if int(best.get("page", 0)) == s["page"] else 0.0
            s["legacy_match"] = {"iou": round(score, 4), "legacy_id": best.get("id"), "label": best.get("label"), "matched": score >= 0.25} if score >= 0.0 else None
            if s["legacy_match"] and not s["legacy_match"]["matched"]: s["legacy_match"] = None
        for f in legacy_figs:
            if any((s.get("legacy_match") or {}).get("legacy_id") == f.get("id") and (s.get("legacy_match") or {}).get("matched") for s in schemes): continue
            page = int(f.get("page") or 1); pw, ph = page_sizes.get(page, (0.0, 0.0));
            if pw <= 0 or ph <= 0: continue
            fb = [float(x) for x in f["bbox"]]; fb = [max(0.0, fb[0]), max(0.0, fb[1]), min(pw, fb[2]), min(ph, fb[3])]
            if fb[2] <= fb[0] or fb[3] <= fb[1]: continue
            path = out_dir / "schemes" / f"legacy-{len(schemes) + 1:03d}.png"; ok = False
            if pdf and pdf.is_file(): ok = _crop_legacy_pdf(pdf, page, fb, path, zoom=4.0)
            if not ok: continue
            schemes.append({"scheme_id": f"legacy-scheme-{len(schemes) + 1:03d}", "page": page,
                            "bbox_pdf_points": [round(x, 3) for x in fb],
                            "bbox_norm": [round(fb[0] / pw, 6), round(fb[1] / ph, 6), round(fb[2] / pw, 6), round(fb[3] / ph, 6)],
                            "bbox_source_origin": "TOPLEFT", "caption": normalize_text(f.get("caption") or ""),
                            "caption_kind": f.get("kind") or "scheme", "kind": f.get("kind") or "scheme",
                            "label": f.get("label") or "", "image_path": path.relative_to(out_dir).as_posix(),
                            "width_px": None, "height_px": None, "dpi": 288, "docling_ref": None,
                            "source": "legacy_docindex_fallback", "legacy_match": {"iou": 0.0, "legacy_id": f.get("id"), "label": f.get("label"), "matched": False},
                            "section_type": _section_at(page, fb[1])[0], "section_id": _section_at(page, fb[1])[1]})
    # Compound blocks (SI characterization paragraphs keyed by compound label).
    si_compounds = extract_compound_blocks(blocks)  # SI characterization slices; main-doc "new entries" use the same shape
    # Coordinate sanity summary.
    checked = [(b, b["bbox_pdf_points"]) for b in blocks] + [(t, t["bbox_pdf_points"]) for t in tables] + [(p, p["bbox_pdf_points"]) for p in picture_records]
    total = len(checked); inb = 0
    for item, b in checked:
        pw, ph = page_sizes.get(item["page"], (0.0, 0.0))
        if b[0] >= -0.5 and b[1] >= -0.5 and b[2] <= pw + 0.5 and b[3] <= ph + 0.5: inb += 1
    pages_payload = []
    for pno in page_numbers:
        pw, ph = page_sizes.get(pno, (0.0, 0.0)); m = meta.get(pno, {})
        pages_payload.append({"page": pno, "width": pw, "height": ph, "rotation_deg": m.get("rotation", 0),
                              "text_chars": len(" ".join(b["text"] for b in blocks if b["page"] == pno)),
                              "block_count": sum(1 for b in blocks if b["page"] == pno)})
    assets: dict[str, Any] = {
        "schema": ASSET_SCHEMA, "parser_version": DOCLING_PARSER_VERSION,
        "config": DOCLING_PARSER_CONFIG, "config_hash": DOCLING_PARSER_CONFIG_HASH,
        "docling_version": DOCLING_VERSION, "docling_document_path": "docling_document.json",
        "created_at": created_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "doc_id": doc_id, "paper_id": paper_id, "doc_type": doc_type, "source_pdf": source_pdf,
        "pdf_sha256": (hashlib.sha256(pdf.read_bytes()).hexdigest() if pdf and pdf.is_file() else None),
        "document_name": document.get("name"), "page_count": len(pages_payload),
        "coordinate_system": {"origin": "TOPLEFT", "y_axis": "down", "units": "PDF points (1/72 inch)",
            "page": "unrotated page box as reported by Docling",
            "bbox_keys": ["bbox_pdf_points", "bbox_norm"], "normalised_range": [0, 1],
            "conversion": "Docling BOTTOMLEFT provenance passed through BoundingBox.to_top_left_origin(page_height); TOPLEFT cells are unchanged",
            "source_origins_seen": sorted({b.get("bbox_source_origin", "TOPLEFT") for b in blocks} | {t.get("bbox_source_origin", "TOPLEFT") for t in tables} | {p.get("bbox_source_origin", "TOPLEFT") for p in picture_records})},
        "pages": pages_payload, "blocks": blocks, "tables": tables, "pictures": picture_records,
        "schemes": schemes, "sections": sections, "si_compounds": si_compounds,
        "coordinate_checks": {"total_bboxes": total, "in_bounds": inb, "out_of_bounds": total - inb,
                              "in_bounds_ratio": round(inb / total, 6) if total else None},
        "legacy_comparison": {"legacy_figures": len(legacy_figs),
                              "docling_schemes": sum(1 for s in schemes if s.get("source") == "docling_picture"),
                              "matched": sum(1 for s in schemes if (s.get("legacy_match") or {}).get("matched")),
                              "fallback_added": sum(1 for s in schemes if s.get("source") == "legacy_docindex_fallback")},
        "extraction_stats": {"text_blocks": len(blocks), "tables": len(tables), "pictures": len(picture_records),
                             "schemes": sum(1 for s in schemes if s.get("source") == "docling_picture"),
                             "legacy_fallback_schemes": sum(1 for s in schemes if s.get("source") == "legacy_docindex_fallback"),
                             "sections": len(sections), "si_compounds": len(si_compounds), "warnings": warnings},
        "warnings": warnings, "build_seconds": round(time.perf_counter() - t0, 3),
    }
    write_asset_files(assets, out_dir)
    return assets


def extract_compound_blocks(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Conservative SI compound-block slicing keyed by parenthesised compound labels.

    Reads the *whole* Docling block (no 380-char truncation).  Occurrences in
    front matter, tables of contents, NMR chart pages etc. are scored and only
    plausible characterization blocks are kept; all candidates are retained in
    ``candidates`` for audit.
    """
    label_re = re.compile(r"\(\s*([0-9]{1,2}[a-z]{1,2})\s*\)")
    candidates: list[dict[str, Any]] = []
    for i, b in enumerate(blocks):
        txt = b["text"]
        matches = list(label_re.finditer(txt))
        if not matches: continue
        for m in matches:
            label = m.group(1)
            score = 0
            if re.search(r"\bNMR\b|HRMS|LRMS|ESI[- ]?MS|\bm/z\b|\bmp\b|m\.p\.|Anal\.", txt, re.I): score += 4
            if re.search(r"\d+(?:\.\d+)?\s*%", txt): score += 2
            if re.search(r"yield", txt, re.I): score += 2
            if re.search(r"\b(?:colourless|yellow|white|brown|solid|liquid|oil)\b", txt, re.I): score += 1
            if len(txt) > 180: score += 1
            prefix = normalize_text(txt[:m.start()])
            # A compound label in a characterization heading follows the IUPAC name in the
            # same block; labels mid-sentence in prose (e.g. "nitrone (3a)") have earlier
            # sentence boundaries and are rejected here.  Never truncate the block text.
            if len(prefix) > 420 or ". " in prefix: continue
            if len(prefix) > 15: score += 2
            if m.start() == 0 and len(txt) < 80: score -= 3
            if i > 0 and len(prefix) < 8:
                prev = blocks[i - 1]["text"]
                if blocks[i - 1]["page"] in (b["page"], b["page"] - 1) and len(prev) > 30: prefix = normalize_text(prev + " " + txt[:m.start()]); score += 2
            y = None; ee = None
            ym = re.search(r"(\d+(?:\.\d+)?)\s*%\s*(?:isolated\s+)?yield", txt, re.I) or re.search(r"\byield\s*(?:of|:)?\s*(\d+(?:\.\d+)?)\s*%", txt, re.I)
            if ym: y = float(ym.group(1))
            em = re.search(r"(\d+(?:\.\d+)?)\s*%\s*ee\b|\bee\b[^.;]{0,30}?(\d+(?:\.\d+)?)\s*%", txt, re.I)
            if em: ee = float(em.group(1) or em.group(2))
            # trim name prefix to the last sentence boundary before the label when obvious
            name = prefix[-600:].strip(" ;,")
            candidates.append({"label": label, "compound_id": f"{label}-{b['block_id']}", "page": b["page"],
                "bbox_pdf_points": b["bbox_pdf_points"], "bbox_norm": b["bbox_norm"], "block_id": b["block_id"],
                "name_text": name, "text": txt, "yield_raw": (ym.group(0) if ym else None), "yield_value": y, "ee": ee,
                "score": score})
    # best candidate per label, sorted by score then page then block
    best: dict[str, dict[str, Any]] = {}
    for c in candidates:
        old = best.get(c["label"])
        if old is None or (c["score"], -c["page"]) > (old["score"], -old["page"]): best[c["label"]] = c
    out = []
    for label in sorted(best, key=lambda x: (int(re.match(r"\d+", x).group(0)), x)):
        c = dict(best[label]); c.pop("score", None); c["kind"] = "si_characterization_candidate"; out.append(c)
    return out


def write_asset_files(assets: dict[str, Any], out_dir: str | Path) -> None:
    """Write document_assets.json and the legacy-compatible layout/content used by ChemEx."""
    out_dir = Path(out_dir); out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "document_assets.json").write_text(json.dumps(assets, ensure_ascii=False, indent=1, sort_keys=False), encoding="utf-8")
    pages: list[dict[str, Any]] = []; md = [f"# {assets.get('document_name') or assets.get('doc_id') or 'document'}", ""]
    for p in assets["pages"]:
        pno = p["page"]; bs = [dict(b) for b in assets["blocks"] if b["page"] == pno]  # Docling reading order, never y/x-sorted
        for t in assets["tables"]:
            if t["page"] == pno:
                gridtext = "\n".join(" | ".join(c for c in row) for row in t["grid"])
                bs.append({"block_id": t["table_id"], "page": pno, "bbox_pdf_points": t["bbox_pdf_points"],
                           "bbox_norm": t["bbox_norm"], "text": gridtext, "label": "table", "section_type": t.get("section_type", "other")})
        text = "\n".join(b["text"] for b in bs)
        pages.append({"page": pno, "width": p["width"], "height": p["height"], "text": text,
                      "blocks": [{"bbox": b["bbox_pdf_points"], "text": b["text"], "block_id": b.get("block_id"), "label": b.get("label", "text"),
                                  "section_type": b.get("section_type", "other")} for b in bs]})
        md.extend([f"<!-- page {pno} -->", "", text, ""])
    layout = {"schema": 1, "parser_version": DOCLING_PARSER_VERSION, "parser_config_hash": DOCLING_PARSER_CONFIG_HASH,
              "coordinate_system": "TOPLEFT_PDF_POINTS", "pages": pages}
    (out_dir / "layout.json").write_text(json.dumps(layout, ensure_ascii=False), encoding="utf-8")
    (out_dir / "content.md").write_text("\n".join(md).rstrip() + "\n", encoding="utf-8")
    (out_dir / "images").mkdir(exist_ok=True)


# ---------------------------------------------------------------------------
# Docling worker (runs in the isolated docling venv or any env that has docling)
# ---------------------------------------------------------------------------
def _set_docling_env(hf_home: str | None = None) -> Path:
    home = Path(hf_home) if hf_home else Path(os.environ.get("HF_HOME") or os.environ.get("CHEMEX_DOCLING_HF_HOME") or DEFAULT_HF_HOME)
    home.mkdir(parents=True, exist_ok=True); os.environ["HF_HOME"] = str(home); os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    return home


def run_docling(pdf_path: str | Path, out_dir: str | Path, *, doc_id: str | None = None, paper_id: str | None = None,
                doc_type: str | None = None, legacy_docindex_path: str | Path | None = None, images_scale: float = DEFAULT_IMAGES_SCALE,
                ocr: str = "auto", threads: int | None = None, hf_home: str | None = None,
                source_pdf: str | None = None) -> dict[str, Any]:
    """Run DocumentConverter and write all cache artifacts.  Requires docling installed."""
    _set_docling_env(hf_home)
    pdf = Path(pdf_path).resolve(); out = Path(out_dir); out.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter(); meta = _pdf_meta(pdf)
    empty_pages = [p for p, m in meta.items() if int(m.get("text_chars") or 0) < 20]
    if ocr == "auto": do_ocr = bool(empty_pages)
    else: do_ocr = str(ocr).lower() in {"1", "true", "on", "yes"}
    from docling.document_converter import DocumentConverter, PdfFormatOption
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.datamodel.accelerator_options import AcceleratorOptions, AcceleratorDevice
    opts = PdfPipelineOptions()
    opts.do_ocr = do_ocr; opts.do_table_structure = True; opts.generate_picture_images = True; opts.images_scale = float(images_scale)
    opts.table_structure_options.do_cell_matching = True
    if threads: opts.accelerator_options = AcceleratorOptions(device=AcceleratorDevice.CPU, num_threads=int(threads))
    conv = DocumentConverter(allowed_formats=[InputFormat.PDF], format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)}, show_progress=False)
    result = conv.convert(str(pdf))
    doc = result.document
    exported = doc.export_to_dict()
    (out / "docling_document.json").write_text(json.dumps(exported, ensure_ascii=False), encoding="utf-8")
    legacy = None
    if legacy_docindex_path and Path(legacy_docindex_path).is_file():
        try: legacy = json.loads(Path(legacy_docindex_path).read_text(encoding="utf-8"))
        except Exception: legacy = None
    assets = build_document_assets(exported, out, pdf_path=pdf, doc_id=doc_id, paper_id=paper_id, doc_type=doc_type,
                                   legacy_docindex=legacy, source_pdf=source_pdf or str(pdf))
    assets["docling_run"] = {"status": str(getattr(result.status, "value", result.status)), "ocr_requested": ocr, "ocr_enabled": do_ocr,
        "empty_text_layer_pages": empty_pages, "threads": threads, "hf_home": str(Path(os.environ.get("HF_HOME", ""))),
        "seconds": round(time.perf_counter() - t0, 3)}
    (out / "document_assets.json").write_text(json.dumps(assets, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"asset_path": str(out / "document_assets.json"), "pages": assets["page_count"], "text_blocks": len(assets["blocks"]),
            "tables": len(assets["tables"]), "schemes": len(assets["schemes"]), "pictures": len(assets["pictures"]),
            "si_compounds": len(assets["si_compounds"]), "seconds": round(time.perf_counter() - t0, 3), "ocr_enabled": do_ocr}


def docling_python() -> str | None:
    """Interpreter that can import docling inside the single unified ``.venv``."""
    explicit = os.environ.get("CHEMEX_DOCLING_PYTHON")
    if explicit and Path(explicit).is_file(): return explicit
    venv = WORKSPACE / ".venv" / "Scripts" / "python.exe"
    if venv.is_file(): return str(venv)
    try:
        import importlib.util
        if importlib.util.find_spec("docling") is not None: return sys.executable
    except Exception: pass
    return None


def docling_available() -> bool:
    return docling_python() is not None


def _docling_env(hf_home: str | None = None) -> dict[str, str]:
    env = os.environ.copy(); env["PYTHONIOENCODING"] = "utf-8"
    env.setdefault("HF_HOME", str(Path(hf_home) if hf_home else DEFAULT_HF_HOME))
    env.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    root = str(WORKSPACE)
    env["PYTHONPATH"] = root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env


def run_docling_parser(pdf_path: str | Path, out_dir: str | Path, *, doc_id: str | None = None,
                       paper_id: str | None = None, doc_type: str | None = None,
                       legacy_docindex_path: str | Path | None = None, images_scale: float = DEFAULT_IMAGES_SCALE,
                       ocr: str = "auto", threads: int | None = None, timeout: int = 7200) -> dict[str, Any]:
    """Call Docling in-process in the unified ``.venv`` (subprocess only when forced).

    Stage 2 uses one interpreter for ChemEx + Docling + MolParser; Docling runs
    in-process without a local HTTP service.  ``CHEMEX_DOCLING_FORCE_SUBPROCESS=1``
    keeps the optional subprocess path for debugging.  Explicit cache keys
    (parser version + config hash) live in this module and are passed by
    ``chemex.extract`` to ``cache.parse_document``.
    """
    try:
        import importlib.util
        in_process = importlib.util.find_spec("docling") is not None
    except Exception: in_process = False
    if in_process and not os.environ.get("CHEMEX_DOCLING_FORCE_SUBPROCESS"):
        return run_docling(pdf_path, out_dir, doc_id=doc_id, paper_id=paper_id, doc_type=doc_type,
                           legacy_docindex_path=legacy_docindex_path, images_scale=images_scale, ocr=ocr,
                           threads=threads, hf_home=os.environ.get("HF_HOME"))
    py = docling_python()
    if not py: raise RuntimeError("docling is not installed; run chemex/scripts/setup_unified_env.ps1 (single .venv) or set CHEMEX_DOCLING_PYTHON")
    import subprocess
    cmd = [py, "-X", "utf8", "-m", "chemex.parsers.docling_adapter", "--pdf", str(pdf_path), "--out-dir", str(out_dir),
           "--images-scale", str(images_scale), "--ocr", str(ocr)]
    if doc_id: cmd += ["--doc-id", str(doc_id)]
    if paper_id: cmd += ["--paper-id", str(paper_id)]
    if doc_type: cmd += ["--doc-type", str(doc_type)]
    if legacy_docindex_path: cmd += ["--legacy-docindex", str(legacy_docindex_path)]
    if threads: cmd += ["--threads", str(threads)]
    env = _docling_env()
    proc = subprocess.run(cmd, cwd=str(WORKSPACE), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if proc.returncode != 0:
        tail = (proc.stderr or "")[-2500:] + (proc.stdout or "")[-1000:]
        raise RuntimeError(f"docling worker failed (exit {proc.returncode}): {tail}")
    asset_file = Path(out_dir) / "document_assets.json"
    if not asset_file.is_file(): raise RuntimeError("docling worker did not write document_assets.json: " + (proc.stderr or "")[-1500:])
    lines = [x for x in (proc.stdout or "").splitlines() if x.strip().startswith("{")]
    return json.loads(lines[-1]) if lines else {"asset_path": str(asset_file)}


def make_docling_parser(*, doc_id: str | None = None, paper_id: str | None = None, doc_type: str | None = None,
                        legacy_docindex_path: str | Path | None = None, images_scale: float = DEFAULT_IMAGES_SCALE,
                        ocr: str = "auto", threads: int | None = None):
    """Return the 2-arg parser callback expected by cache.parse_document."""
    def _parse(pdf_path: str | Path, out_dir: str | Path) -> None:
        run_docling_parser(pdf_path, out_dir, doc_id=doc_id, paper_id=paper_id, doc_type=doc_type,
                           legacy_docindex_path=legacy_docindex_path, images_scale=images_scale, ocr=ocr, threads=threads)
    _parse.__name__ = "docling_parser"
    return _parse


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Docling -> ChemEx document_assets worker")
    ap.add_argument("--pdf", required=True); ap.add_argument("--out-dir", required=True)
    ap.add_argument("--doc-id"); ap.add_argument("--paper-id"); ap.add_argument("--doc-type")
    ap.add_argument("--legacy-docindex"); ap.add_argument("--source-pdf")
    ap.add_argument("--images-scale", type=float, default=DEFAULT_IMAGES_SCALE); ap.add_argument("--ocr", default="auto")
    ap.add_argument("--threads", type=int); ap.add_argument("--hf-home")
    a = ap.parse_args(argv)
    try:
        summary = run_docling(a.pdf, a.out_dir, doc_id=a.doc_id, paper_id=a.paper_id, doc_type=a.doc_type,
                              legacy_docindex_path=a.legacy_docindex, images_scale=a.images_scale, ocr=a.ocr,
                              threads=a.threads, hf_home=a.hf_home, source_pdf=a.source_pdf)
        print(json.dumps(summary, ensure_ascii=False)); return 0
    except Exception as exc:
        import traceback; traceback.print_exc(); print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}), file=sys.stderr); return 1


if __name__ == "__main__":
    raise SystemExit(main())
