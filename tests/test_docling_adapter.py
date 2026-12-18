from __future__ import annotations

import base64
import io
import json
from types import SimpleNamespace

from PIL import Image
import pymupdf

from chemex import cache
from chemex.parsers import docling_adapter as da


def _png_uri(w=8, h=8):
    im = Image.new("RGB", (w, h), "white"); buf = io.BytesIO(); im.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _doc():
    """Minimal DoclingDocument-shaped data with BOTTOMLEFT provenance + TOPLEFT cells."""
    H = 800.0
    def prov(page, l, t, r, b, origin="BOTTOMLEFT"):
        return [{"page_no": page, "bbox": {"l": l, "t": t, "r": r, "b": b, "coord_origin": origin}}]
    def cell(row, col, text, l, t, r, b, header=False):
        return {"bbox": {"l": l, "t": t, "r": r, "b": b, "coord_origin": "TOPLEFT"}, "row_span": 1, "col_span": 1,
                "start_row_offset_idx": row, "end_row_offset_idx": row + 1, "start_col_offset_idx": col,
                "end_col_offset_idx": col + 1, "text": text, "column_header": header, "row_header": False}
    texts = [
        {"self_ref": "#/texts/0", "label": "section_header", "level": 1, "text": "Experimental", "prov": prov(1, 50, 760, 150, 745)},
        {"self_ref": "#/texts/1", "label": "text", "text": "3,3a,4,9b-Tetrahydro-1-phenyl-1H-chromeno[4,3-c]isoxazole (4a): White solid, m.p.: 85-87 °C; 1H NMR (300 MHz, CDCl3): δ 3.0; ESI-MS (m/z): 268 [M+H]+.", "prov": prov(1, 50, 700, 550, 650)},
        {"self_ref": "#/texts/2", "label": "caption", "text": "Scheme 1. Model cycloaddition.", "prov": prov(1, 90, 560, 300, 545)},
        {"self_ref": "#/texts/3", "label": "caption", "text": "Table 1. Optimization conditions.", "prov": prov(1, 40, 330, 300, 312)},
    ]
    cells = [
        cell(0, 0, "Entry", 40, 510, 100, 530, True), cell(0, 1, "Product", 110, 510, 220, 530, True),
        cell(1, 0, "1", 40, 535, 100, 555), cell(1, 1, "4a", 110, 535, 220, 555),
    ]
    table = {"self_ref": "#/tables/0", "label": "table", "prov": prov(1, 40, 300, 560, 200), "captions": [],
             "data": {"table_cells": cells, "num_rows": 2, "num_cols": 2}}
    pic = {"self_ref": "#/pictures/0", "label": "picture", "prov": prov(1, 100, 550, 300, 400),
           "captions": [{"$ref": "#/texts/2"}], "image": {"mimetype": "image/png", "uri": _png_uri(), "size": {"width": 8, "height": 8}, "dpi": 288}}
    nav = {"self_ref": "#/pictures/1", "label": "picture", "prov": prov(1, 10, 790, 30, 770),
           "captions": [], "image": {"mimetype": "image/png", "uri": _png_uri(), "size": {"width": 8, "height": 8}, "dpi": 288}}
    return {"name": "synthetic", "pages": {"1": {"size": {"width": 600, "height": H}, "page_no": 1}}, "texts": texts,
            "tables": [table], "pictures": [pic, nav]}


def test_bbox_fields_uses_to_top_left_origin_and_normalises():
    class B:
        coord_origin = "BOTTOMLEFT"
        l, t, r, b = 60.0, 760.0, 240.0, 700.0
        called = False
        def to_top_left_origin(self, page_height):
            B.called = True
            return SimpleNamespace(l=60.0, t=page_height - 760.0, r=240.0, b=page_height - 700.0)
    out = da.bbox_fields(B(), 600.0, 800.0)
    assert B.called and out["bbox_source_origin"] == "BOTTOMLEFT"
    assert out["bbox_pdf_points"] == [60.0, 40.0, 240.0, 100.0]
    assert out["bbox_norm"] == [0.1, 0.05, 0.4, 0.125]
    # dict-form BOTTOMLEFT follows the exact same math; TOPLEFT cells are untouched.
    assert da.bbox_fields({"l": 60, "t": 760, "r": 240, "b": 700, "coord_origin": "BOTTOMLEFT"}, 600, 800)["bbox_pdf_points"] == [60.0, 40.0, 240.0, 100.0]
    assert da.bbox_fields({"l": 40, "t": 510, "r": 100, "b": 530, "coord_origin": "TOPLEFT"}, 600, 800)["bbox_pdf_points"] == [40.0, 510.0, 100.0, 530.0]


def test_normalize_text_repairs_degree_and_ligature_glyphs():
    assert da.normalize_text("heated at 60 \x0e C for 1 h") == "heated at 60 °C for 1 h"
    assert da.normalize_text("\ue103rst a\ue09der") == "first after"
    assert da.normalize_text("  a\n b  ") == "a b"


def test_build_assets_contract_top_left_caption_scheme_and_compound(tmp_path):
    a = da.build_document_assets(_doc(), tmp_path, doc_type="si", doc_id="D1", paper_id="P1")
    assert a["schema"] == "chemex.document-assets.v1"
    assert a["coordinate_system"]["origin"] == "TOPLEFT" and a["coordinate_checks"]["out_of_bounds"] == 0
    body = next(b for b in a["blocks"] if b["text"].startswith("3,3a,4,9b"))
    assert body["bbox_pdf_points"] == [50.0, 100.0, 550.0, 150.0] and body["bbox_source_origin"] == "BOTTOMLEFT"
    assert body["section_type"] == "experimental"
    assert a["tables"][0]["caption"] == "Table 1. Optimization conditions."
    assert a["tables"][0]["bbox_pdf_points"] == [40.0, 500.0, 560.0, 600.0]
    cell = next(c for c in a["tables"][0]["cells"] if c["text"] == "Product")
    assert cell["bbox_source_origin"] == "TOPLEFT" and cell["bbox_pdf_points"] == [110.0, 510.0, 220.0, 530.0]
    assert [s["kind"] for s in a["schemes"]] == ["scheme"] and (tmp_path / a["schemes"][0]["image_path"]).is_file()
    assert len(a["pictures"]) == 2 and a["pictures"][0]["image_path"].startswith("schemes/")
    assert a["pictures"][1]["role"] == "icon" and not a["pictures"][1]["selected_as_scheme"]
    assert [c["label"] for c in a["si_compounds"]] == ["4a"]
    assert a["si_compounds"][0]["name_text"].startswith("3,3a,4,9b-Tetrahydro")
    layout = json.loads((tmp_path / "layout.json").read_text(encoding="utf-8"))
    assert layout["pages"][0]["blocks"][0]["text"] == "Experimental"
    assert layout["pages"][0]["blocks"][1]["text"].startswith("3,3a,4,9b")  # reading order kept
    assert (tmp_path / "document_assets.json").is_file() and (tmp_path / "content.md").is_file()


def test_docling_parse_key_uses_shared_cache_formula():
    sha = "a" * 64
    assert da.docling_parse_key(sha) == cache.parse_key(sha, da.DOCLING_PARSER_VERSION, da.DOCLING_PARSER_CONFIG_HASH)
    assert da.docling_parse_key(sha) != da.docling_parse_key(sha, images_scale=2.0)


def test_legacy_docindex_bbox_fallback_crops_a_scheme(tmp_path):
    pdf = tmp_path / "mini.pdf"
    doc = pymupdf.open(); page = doc.new_page(width=600, height=800)
    page.insert_text((30, 80), "legacy scheme region", fontsize=12); doc.save(str(pdf)); doc.close()
    d = {"name": "mini", "pages": {"1": {"size": {"width": 600, "height": 800}, "page_no": 1}}, "texts": [], "tables": [], "pictures": []}
    legacy = {"index": {"figures": [{"id": "figure-1", "page": 1, "bbox": [20, 20, 240, 160], "label": "Scheme 1", "caption": "Scheme 1. Legacy", "kind": "scheme"}]}}
    out = tmp_path / "out"
    a = da.build_document_assets(d, out, pdf_path=pdf, doc_type="main", legacy_docindex=legacy)
    assert a["legacy_comparison"]["fallback_added"] == 1
    s = a["schemes"][0]
    assert s["source"] == "legacy_docindex_fallback" and s["bbox_pdf_points"] == [20.0, 20.0, 240.0, 160.0]
    assert (out / s["image_path"]).is_file() and Image.open(out / s["image_path"]).size[0] > 50