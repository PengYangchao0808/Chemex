from __future__ import annotations



from chemex.tools import table_conditions as tc


def _cell(row, col, text, header=False):
    return {"row": row, "col": col, "row_span": 1, "col_span": 1, "text": text, "column_header": header,
            "bbox_pdf_points": [40.0 + col * 55, 430.0 + row * 14, 40.0 + (col + 1) * 55, 442.0 + row * 14]}


def _scope_table():
    headers = ["Entry", "Salicylaldehyde derivatives", "R5", "Time a (min) nitrone", "Time b (h) product", "Product", "% Yield c", "Ref."]
    grid = [headers,
            ["1", "1a: R1 = R2 = R3 = R4 = H", "Ph", "15", "1.5", "4a", "86", "8b"],
            ["2", "1b: R1 = R2 = H, R3 = R4 = CH3", "Ph", "15", "3.0", "4b", "79", "7b"],
            ["3", "1a: R1 = R2 = R3 = R4 = H", "CH3", "20", "3.0", "4c", "71", "7c"]]
    cells = [_cell(r, c, str(v), header=(r == 0)) for r, row in enumerate(grid) for c, v in enumerate(row)]
    return {"table_id": "table-002", "page": 3, "caption": "Table 2. Scope of the reaction", "headers": ["garbled header"],
            "grid": grid, "cells": cells, "header_rows": [0], "num_rows": 4, "num_cols": 8, "footnotes": []}


def _scope_asset(temperature=60.0):
    text = f"Once nitrone formation was complete, the reaction mixture was heated on a sand bath at {temperature:g} °C for several hours to afford 4a-z."
    return {"paper_id": "P1", "doc_id": "P1-main", "blocks": [{"block_id": "p003-t0031", "page": 3, "label": "text",
            "section_type": "discussion", "text": text, "bbox_pdf_points": [303.0, 74.0, 553.0, 261.0],
            "bbox_norm": [0.5, 0.1, 0.9, 0.3]}], "tables": [_scope_table()]}


def test_scope_table_semantics_and_every_condition_has_evidence():
    plan = tc.extract_condition_plan(_scope_asset())
    assert plan["counts"]["scope_tables"] == 1 and plan["counts"]["scope_rows"] == 3
    rows = {r["label"]: r for r in plan["scope_rows"]}
    assert [rows[x]["time_h"] for x in ("4a", "4b", "4c")] == [1.5, 3.0, 3.0]
    assert [rows[x]["time_nitrone_min"] for x in ("4a", "4b", "4c")] == [15.0, 15.0, 20.0]
    assert all(r["temperature_c"] == 60.0 for r in rows.values())
    assert rows["4a"]["yield_raw"] == "86%" and rows["4a"]["yield_value"] == 86.0
    for r in rows.values():
        fields = {e["field_path"] for e in r["evidence"]}
        assert {"conditions.time_h", "conditions.time_nitrone_min", "conditions.temperature_c"} <= fields
        assert all(e.get("bbox_pdf_points") and e.get("page") and e.get("quote") for e in r["evidence"])
    assert rows["4a"]["conditions"]["temperature_source"] == "prose" and rows["4a"]["conditions"]["time_source"] == "table"
    # the temperature quote is a real substring of the source block, not a fabricated value
    assert "60 °C" in plan["selected_temperature"]["quote"] and "heated" in plan["selected_temperature"]["quote"]


def test_scope_temperature_selection_prefers_the_dominant_general_statement():
    a = _scope_asset(60.0)
    a["blocks"].append({"block_id": "p003-other", "page": 3, "label": "text", "section_type": "discussion",
                        "text": "A control experiment was heated at 80 °C for 1 h.", "bbox_pdf_points": [10.0, 10.0, 100.0, 20.0]})
    plan = tc.extract_condition_plan(a)
    assert plan["selected_temperature"]["temperature_c"] == 60.0 and all(r["temperature_c"] == 60.0 for r in plan["scope_rows"])


def _opt_table():
    grid = [["O O N Ph", "", "", "", "", "", "", ""],
            ["", "Entry", "Metal salt", "Ligand", "Solvent", "Time/h", "Yield/% [b]", "Ee/%[c]"],
            ["O O N", "1", "AgOTf", "L1", "CH2Cl2", "24", "44", "0"],
            ["", "2", "Fe(OTf)3", "L1", "CH2Cl2", "24", "82", "79"],
            ["", "3", "Fe(OTf)2", "L1", "CH2Cl2", "6", "89", "88"]]
    # W440 has a 20-row table; this 4-row miniature preserves its header-row-at-1 quirk.
    cells = [_cell(r, c, str(v), header=(r == 1)) for r, row in enumerate(grid) for c, v in enumerate(row)]
    foot = {"text": "[a] Unless otherwise noted, the reaction was carried out at 30 °C. [b] Isolated yields.", "page": 5,
            "bbox_pdf_points": [68.0, 462.0, 541.0, 497.0], "block_id": "p005-t0386"}
    return {"table_id": "table-001", "page": 5, "caption": "Table 1. Optimized conditions.", "grid": grid, "cells": cells,
            "header_rows": [], "num_rows": 5, "num_cols": 8, "footnotes": [foot]}


def test_w440_style_optimization_table_uses_detected_header_and_footnote():
    asset = {"paper_id": "W4401793206", "doc_id": "W440-main", "blocks": [], "tables": [_opt_table()]}
    plan = tc.extract_condition_plan(asset)
    assert plan["counts"]["optimization_tables"] == 1 and plan["counts"]["optimization_rows"] == 3
    out = {r["entry"]: r for r in plan["optimization_rows"]}
    assert out[2]["metal_salt"] == "Fe(OTf)3" and out[2]["time_h"] == 24.0 and out[2]["temperature_c"] == 30.0
    assert out[2]["yield_value"] == 82.0 and out[2]["ee"] == 79.0 and out[2]["solvent"] == "CH2Cl2"
    assert out[2]["conditions"]["temperature_source"] == "footnote_default"
    temp_ev = next(e for e in out[2]["evidence"] if e["field_path"] == "conditions.temperature_c")
    assert temp_ev["evidence_type"] == "table_footnote" and "30 °C" in temp_ev["quote"]
    assert out[3]["time_h"] == 6.0