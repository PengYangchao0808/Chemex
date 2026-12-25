from __future__ import annotations


import json
from pathlib import Path

import pytest

from chemex.tools import cross_doc


ROOT = Path(__file__).resolve().parents[3]
W440_SI_ASSETS = ROOT / "data" / "reactions" / "parsed_raw" / "10b14d1057b12c0bfa7750d3dbb213f4ff6cfe7019543aa7a2993de8d2cc3e79" / "document_assets.json"
W440_MAIN_ASSETS = ROOT / "data" / "reactions" / "parsed_raw" / "b28a0b5f7a78617818e95c01384541b0322d72d9604bd0f31522b7da2d85f2b2" / "document_assets.json"


def _heading(block_id, page, text):
    return {"block_id": block_id, "page": page, "label": "section_header", "text": text,
            "bbox_pdf_points": [20.0, 100.0, 300.0, 140.0], "bbox_norm": [0.03, 0.1, 0.5, 0.2]}


def _text(block_id, page, text):
    return {"block_id": block_id, "page": page, "label": "text", "text": text,
            "bbox_pdf_points": [20.0, 150.0, 300.0, 180.0], "bbox_norm": [0.03, 0.15, 0.5, 0.2]}


def _cell(row, col, text, header=False):
    return {"row": row, "col": col, "row_span": 1, "col_span": 1, "text": text, "column_header": header,
            "bbox_pdf_points": [40.0 + col * 80, 450.0 + row * 14, 110.0 + col * 80, 462.0 + row * 14]}


def _main_asset():
    header = ["Entry", "Time (h) product", "Product", "% Yield"]
    grid = [header, ["1", "1.5", "4a", "86"], ["2", "3.0", "4b", "79"], ["3", "2.0", "4o", "82"]]
    cells = [_cell(r, c, v, header=(r == 0)) for r, row in enumerate(grid) for c, v in enumerate(row)]
    table = {"table_id": "T1", "page": 2, "caption": "Table 2. Scope", "grid": grid, "cells": cells,
             "header_rows": [0], "num_rows": 4, "num_cols": 4, "footnotes": []}
    blocks = [
        {"block_id": "p003-t1", "page": 3, "label": "text", "section_type": "discussion",
         "text": "The reaction mixture was heated on a sand bath at 60 °C for several hours.", "bbox_pdf_points": [10, 20, 500, 80], "bbox_norm": [0, 0, 1, 1]},
        {"block_id": "p005-t1", "page": 5, "label": "text", "section_type": "characterization",
         "text": "3,3a,4,9b-Tetrahydro-8-methyl-1-phenyl-1H-chromeno[4,3-c] isoxazole (4o): White solid, m.p.: 134-136 °C; 1H NMR (400 MHz, CDCl3): δ 2.33 (s, 3H).",
         "bbox_pdf_points": [20, 180, 300, 260], "bbox_norm": [0.03, 0.2, 0.5, 0.3]},
        {"block_id": "p005-t2", "page": 5, "label": "text", "section_type": "characterization",
         "text": "3,3a,4,9b-Tetrahydro-8-methoxy-1-phenyl-1H-chromeno[4,3-c]isoxazole (4h): Light brown solid; HRMS (ESI) m/z: [M + H]+ calcd for C17H18NO2 268.1332; found: 268.1335.",
         "bbox_pdf_points": [20, 300, 300, 330], "bbox_norm": [0.03, 0.3, 0.5, 0.4]},
    ]
    return {"doc_id": "P1-main", "paper_id": "P1", "doc_type": "main", "blocks": blocks, "tables": [table], "schemes": [], "si_compounds": []}


def _si_asset():
    blocks = [
        {"block_id": "si-p2-t1", "page": 2, "label": "section_header", "section_type": "characterization",
         "text": "3,3a,4,9b-Tetrahydro-1-phenyl-1H-chromeno[4,3-c]isoxazole (4a): White solid; HRMS (ESI) m/z: [M + H]+ calcd for C17H18NO2 268.1332",
         "bbox_pdf_points": [20, 100, 300, 140], "bbox_norm": [0.03, 0.1, 0.5, 0.2]},
        {"block_id": "si-p2-t2", "page": 2, "label": "text", "section_type": "characterization",
         "text": "; found: 268.1335.", "bbox_pdf_points": [20, 150, 200, 170], "bbox_norm": [0.03, 0.15, 0.3, 0.17]},
        {"block_id": "si-p3-t1", "page": 3, "label": "section_header", "section_type": "characterization",
         "text": "3,3a,4,9b-Tetrahydro-3,3-dimethyl-1-phenyl-1H-chromeno[4,3-c]isoxazole (4b): White solid; 1H NMR (300 MHz, CDCl3): δ 1.3.",
         "bbox_pdf_points": [20, 200, 300, 250], "bbox_norm": [0.03, 0.2, 0.5, 0.3]},
    ]
    return {"doc_id": "P1-si", "paper_id": "P1", "doc_type": "si", "blocks": blocks, "tables": [], "schemes": [], "si_compounds": []}


def test_cross_doc_map_joins_table_label_characterization_and_hrms():
    m = cross_doc.build_cross_doc_map([_main_asset(), _si_asset()], paper_id="P1")
    e = m["labels"]["4o"]
    assert len(e["main_table_rows"]) == 1 and e["main_table_rows"][0]["time_h"] == 2.0
    assert e["main_table_rows"][0]["conditions"]["temperature_c"] == 60.0
    assert e["characterization_blocks"] and "chromeno" in e["characterization_blocks"][0]["name_text"]
    assert "HRMS" in m["labels"]["4h"]["hrms_records"][0]["raw_text"] and m["labels"]["4h"]["hrms_records"][0]["is_high_res"] is True
    assert cross_doc.cleaned_name_candidates(e)[0].endswith("isoxazole")
    assert m["counts"]["labels_with_table_rows"] == 3


def test_cross_doc_recovers_split_hrms_across_blocks_and_unions_bbox():
    m = cross_doc.build_cross_doc_map([_main_asset(), _si_asset()], paper_id="P1")
    e = m["labels"]["4a"]; assert len(e["hrms_records"]) == 1
    rec = e["hrms_records"][0]
    assert rec["is_high_res"] and rec["calcd"] == 268.1332 and rec["found"] == 268.1335
    assert rec["page"] == 2 and rec["bbox_pdf_points"] == [20.0, 100.0, 300.0, 170.0]
    assert set(rec["block_ids"]) == {"si-p2-t1", "si-p2-t2"}
    assert "4h" in m["labels"] and len(m["labels"]["4h"]["hrms_records"]) == 1


def test_cross_doc_detects_missing_characterization_without_duplicating_labels():
    a = _main_asset()
    # 4b has a table row but no characterization block (as in a missed extraction).
    m = cross_doc.build_cross_doc_map([a], paper_id="P1")
    assert "4b" in m["labels"] and not m["labels"]["4b"]["characterization_blocks"]
    assert any("label_4b_no_characterization_block" == w for w in m["warnings"])


def test_cleaned_name_candidates_prefers_full_name_over_truncated_alt_si():
    e = {"characterization_blocks": [
        {"name_text": "chromeno[4,3-c]isoxazole"},
        {"name_text": "3,3a,4,9b-Tetrahydro-8-methyl-1-phenyl-1H-chromeno[4,3-c] isoxazole"},
    ]}
    out = cross_doc.cleaned_name_candidates(e)
    assert out[0].startswith("3,3a,4,9b-Tetrahydro-8-methyl")


def test_w440_hrms_runs_stop_at_3letter_suffix_numeric_headings_and_complex_section():
    """Regression for the W440 3az/3ol serial-HRMS overrun (p20 Fe complex)."""
    blocks = [
        _heading("b10-h-3az", 10, "(S)-3-(2-benzyl-3-(2-methyl-1-phenylpropan-2-yl)-5-phenyl-2,3-dihydroisoxazole-4-carbonyl)oxazolidin-2-one (3az)"),
        _text("b10-t-3az", 10, "Thick pale yellow liquid; HRMS (ESI) m/z: [M + H] + calcd for C30H31O4N2 483.2278; found: 483.2277."),
        _heading("b10-h-3aza", 10, "(S)-3-(2-benzyl-3-(2-methyl-1-(p-tolyl)propan-2-yl)-5-phenyl-2,3-dihydroisoxazole-4-carbonyl)oxazolidin-2-one (3aza)"),
        _text("b10-t-3aza", 10, "HRMS (ESI) m/z: [M + H] + calcd for C31H33O4N2 497.2435; found: 497.2432."),
        _heading("b18-h-3ol", 18, "(R)-3-(2-benzyl-3-cyclopentyl-5-methyl-2,3-dihydroisoxazole-4-carbonyl)oxazolidin-2-one (3ol)"),
        _text("b18-t-3ol", 18, "HRMS (ESI) m/z: [M + H] + calcd for C20H25O4N2 357.1809; found: 357.1804."),
        _heading("b19-h-4", 19, "(S)-2-benzyl-3-neopentyl-5-phenyl-2,3-dihydroisoxazole-4-carboxylic acid (4)"),
        _text("b19-t-4", 19, "HRMS (ESI) m/z: [M + H] + calcd for C22H26O3N 352.1907; found: 352.1906."),
        _heading("b20-h-section", 20, "Investigation of nonlinear effect"),
        _heading("b20-h-complex", 20, "ESI-HRMS analysis of catalyst complex"),
        _text("b20-t-complex", 20, "The mixture of Fe(OTf)2 and ligand was analysed. The 2:1 complex (L*.[Fe II].L*) ([M + Na] + calcd for C62H44F6FeN4NaO12S2 1293.1548)."),
    ]
    a = {"doc_id": "W4401793206-si", "paper_id": "W4401793206", "doc_type": "si", "blocks": blocks, "tables": [], "schemes": [], "si_compounds": []}
    runs = {r["label"]: r for r in cross_doc.extract_characterization_runs(a)}
    assert [r["formula"] for r in runs["3az"]["hrms_records"]] == ["C30H31O4N2"]
    assert [r["formula"] for r in runs["3aza"]["hrms_records"]] == ["C31H33O4N2"]
    assert [r["formula"] for r in runs["3ol"]["hrms_records"]] == ["C20H25O4N2"]
    assert [r["formula"] for r in runs["4"]["hrms_records"]] == ["C22H26O3N"]
    assert not any("Fe" in (r.get("formula") or "") for run in runs.values() for r in run["hrms_records"])
    assert "3aza" in runs and "4" in runs
    assert not any(run["label"] == "2c" for run in runs.values())


@pytest.mark.skipif(not (W440_SI_ASSETS.is_file() and W440_MAIN_ASSETS.is_file()), reason="W440 Docling parse cache not present")
def test_real_w440_3az_and_3ol_hrms_boundaries_and_p20_fe_exclusion():
    assets = [json.loads(p.read_text(encoding="utf-8")) for p in (W440_SI_ASSETS, W440_MAIN_ASSETS)]
    m = cross_doc.build_cross_doc_map(assets, paper_id="W4401793206")
    e3az = m["labels"]["3az"]
    e3ol = m["labels"]["3ol"]
    assert [r["formula"] for r in e3az["hrms_records"]] == ["C30H31O4N2"]
    assert [r["formula"] for r in e3ol["hrms_records"]] == ["C20H25O4N2"]
    assert [r["record_id"] for r in e3az["hrms_records"]] == ["hrms-8e3c5aa63a22"]
    assert [r["record_id"] for r in e3ol["hrms_records"]] == ["hrms-a3ad6496e12a"]
    assert len(e3az["hrms_records"]) == 1 and len(e3ol["hrms_records"]) == 1
    # The unrelated p20 Fe complex ESI-HRMS must not be attached to 3ol (or any other label).
    assert not any("Fe" in (r.get("formula") or "") for e in m["labels"].values() for r in e["hrms_records"])
    assert all(r.get("page") == 19 for r in e3ol["hrms_records"])
    assert all("p020-t0365" not in (c.get("block_ids") or []) for c in e3ol["characterization_blocks"])
    assert not any("1293.1548" in (r.get("raw_text") or "") for e in m["labels"].values() for r in e["hrms_records"])
    # 3az..3azg and numeric follow-up headings split into their own runs.
    for label in ("3aza", "3azb", "3azc", "3azd", "3aze", "3azf", "3azg", "4", "5", "6", "7", "8"):
        assert label in m["labels"]
    assert "2c" not in m["labels"]  # upper-case 13C integral '(2C)' is not a compound label
    assert m["counts"]["labels"] == 59 and m["counts"]["hrms_records"] == 59 and m["counts"]["char_runs"] == 107
    assert {k: [r["formula"] for r in m["labels"][k]["hrms_records"]] for k in ("3aza", "3azb", "3azc", "3azd", "3aze", "3azf", "3azg")} == {
        "3aza": ["C31H33O4N2"], "3azb": ["C31H30O4N2F3"], "3azc": ["C32H35O4N2"],
        "3azd": ["C32H29O4N2F6"], "3aze": ["C32H35O4N2"], "3azf": ["C34H33O4N2"], "3azg": ["C34H33O4N2"],
    }
