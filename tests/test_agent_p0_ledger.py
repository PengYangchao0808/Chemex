from __future__ import annotations

import json
from pathlib import Path

import pytest

from chemex import table_conditions as tc
from chemex.agent import anchors, page_bundle
from chemex.agent.ledger import build_paper_ledger
from chemex.agent.state import (
    CompoundIndex, EvidenceRef, ReactionUnit, SlotName, SlotState, make_unit_uid,
)


ROOT = Path(__file__).resolve().parents[2]
STAGE3_PARSE = ROOT / "_scratch" / "chemex_v2_phase2_eval" / "20261218T125100Z" / "02_reactions" / "parsed_raw"
PROD_PARSE = ROOT / "02_reactions" / "parsed_raw"


def _load_assets(pid: str) -> list[dict]:
    out: dict[str, dict] = {}
    for root in (STAGE3_PARSE, PROD_PARSE):
        if not root.is_dir():
            continue
        for p in root.glob("*/document_assets.json"):
            try:
                a = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            if a.get("paper_id") == pid and a.get("doc_id") not in out:
                a["_doc_dir"] = str(p.parent.resolve())
                out[a["doc_id"]] = a
    return sorted(out.values(), key=lambda a: (0 if a.get("doc_type") == "main" else 1, a.get("doc_id")))


def _cell(row, col, text, header=False):
    return {"row": row, "col": col, "row_span": 1, "col_span": 1, "text": str(text),
            "column_header": header,
            "bbox_pdf_points": [40.0 + col * 60, 100.0 + row * 14, 40.0 + (col + 1) * 60, 112.0 + row * 14]}


def test_label_normalization_range_expansion_and_mentions_preserve_occurrences():
    assert anchors.normalize_label("3ₐ") == "3a"
    assert anchors.normalize_label("3a′") == "3a'"
    assert anchors.normalize_label("3a''") == "3a''"
    assert anchors.normalize_label(" (3oi) ") == "3oi"
    assert anchors.normalize_label("11a–11g") is None  # ranges are expanded, not labels
    assert anchors.expand_range_text("Dipolarophile 11a–11g; cycloadduct 12a-12g") == [
        "11a", "11b", "11c", "11d", "11e", "11f", "11g",
        "12a", "12b", "12c", "12d", "12e", "12f", "12g",
    ]
    assert anchors.expand_range_text("3a–3l") == [f"3{x}" for x in "abcdefghijkl"]
    hits = anchors.extract_label_mentions("compounds 3a–3l; isolated 3oi; then 3oi again")
    assert [h["label"] for h in hits].count("3oi") == 2   # all occurrences retained
    labs = {h["label"] for h in hits}
    assert {"3a", "3l", "3oi"} <= labs
    assert anchors.extract_label_mentions("5min and 4 h", known_labels=None) == []


def test_state_six_slot_states_uid_and_normalized_digest():
    assert {s.value for s in SlotState} == {"missing", "tentative", "verified", "not_reported", "not_applicable", "conflict"}
    uid = make_unit_uid("P", "doc:scheme-1", "row:1", ["4b", "4a"])
    assert uid == make_unit_uid("P", "doc:scheme-1", "row:1", ["4a", "4b"])
    assert len(uid) == 16
    u1 = ReactionUnit(unit_uid=uid, paper_id="P", family_uid="f", labels=["4a"])
    u2 = ReactionUnit(unit_uid=uid, paper_id="P", family_uid="f", labels=["4a"])
    # Populate in opposite insertion order: the semantic digest must not depend on dict order.
    s1 = u1.set_slot(SlotName.PRODUCT_STRUCTURE, ["CCO"], state=SlotState.VERIFIED, required=True)
    s2 = u1.set_slot(SlotName.YIELD, {"value": 88.0}, state=SlotState.VERIFIED, required=True)
    u2.set_slot(SlotName.YIELD, {"value": 88.0}, state=SlotState.VERIFIED, required=True)
    u2.set_slot(SlotName.PRODUCT_STRUCTURE, ["CCO"], state=SlotState.VERIFIED, required=True)
    assert u1.state_digest() == u2.state_digest()
    before = u1.state_digest()
    u1.set_slot(SlotName.YIELD, {"value": 89.0}, state=SlotState.VERIFIED, required=True)
    assert u1.state_digest() != before
    assert u1.missing_slots() == []
    u1.set_slot(SlotName.HRMS, None, state=SlotState.CONFLICT, required=True)
    assert "hrms" in u1.missing_slots() and u1.has_conflict()
    u1.set_slot(SlotName.HRMS, None, state=SlotState.NOT_APPLICABLE, required=False)
    assert "hrms" not in u1.missing_slots()


def test_w200_scope_table_positive_rule_without_time_column():
    headers = ["Entry", "Dipolarophile 11a-11g", "Cycloadducts 12a-12g A", "Yield B [%]"]
    grid = [headers, ["a", "OCOCH3", "O N Bt", "77"], ["b", "CO2CH3 CH3", "O N Bt", "70"]]
    cells = [_cell(r, c, v, header=(r == 0)) for r, row in enumerate(grid) for c, v in enumerate(row)]
    table = {"table_id": "T1", "page": 3, "caption": "Table 1. Cycloaddition reactions",
             "grid": grid, "cells": cells, "headers": headers, "num_rows": 3, "num_cols": 4,
             "header_rows": [0], "footnotes": [{"text": "A Bt = Benzotriazol-1-yl. B Isolated and purified yield."}]}
    ci = tc.classify_table(table)
    assert ci["intent"] == "SCOPE_TABLE" and ci["read_status"] == "GRID_PARSED"
    rows = tc.parse_scope_table(table)["rows"]
    assert [r["label"] for r in rows] == ["12a", "12b"]
    assert [r["substrate_label"] for r in rows] == ["11a", "11b"]
    assert [r["yield_value"] for r in rows] == [77.0, 70.0]
    assert rows[0]["footnote_markers"] == {"product": "A", "yield": "B"}
    assert any(e["field_path"] == "yield_value" and e["bbox_pdf_points"] for e in rows[0]["evidence"])


def test_negative_table_exclusion_beats_numeric_scope_like_columns():
    nmr = {"table_id": "T-nmr", "page": 5, "caption": "Table 1. NMR comparison",
           "grid": [["Entry", "δ (ppm)", "J (Hz)"], ["1", "7.2", "8.1"]], "cells": [], "headers": []}
    dft = {"table_id": "T-dft", "page": 9, "caption": "Table S1. Calculated thermodynamic properties",
           "grid": [["conformer", "ΔG", "P"], ["4b-1", "0.00", "50.4"]], "cells": [], "headers": []}
    crystal = {"table_id": "T-xray", "page": 26, "caption": "Table S5. Atomic coordinates",
               "grid": [["C", "1.0", "2.0"], ["O", "1.1", "2.1"]], "cells": [], "headers": []}
    for table, intent in ((nmr, "NMR_SPECTRA"), (dft, "DFT_COMPUTATION"), (crystal, "CRYSTAL_DATA")):
        ci = tc.classify_table(table)
        assert ci["intent"] == intent and ci["read_status"] == "NOT_APPLICABLE"
        assert tc.parse_scope_table(table)["rows"] == []


def test_page_bundle_keeps_footnote_dictionary_with_table_page():
    assets = _load_assets("W2007448868")
    if not assets:
        pytest.skip("W200 Docling assets not present")
    bundles = page_bundle.build_page_context_bundles(assets[0])
    p3 = next(b for b in bundles if b.page == 3)
    assert p3.footnote_dict["A"].startswith("Bt = Benzotriazol")
    assert "Isolated and purified yield" in p3.footnote_dict["B"]
    assert any(t["intent"] == "SCOPE_TABLE" for t in p3.tables)


def test_w200_ledger_has_seven_exact_units_and_stable_uids():
    assets = _load_assets("W2007448868")
    if not assets:
        pytest.skip("W200 Docling assets not present")
    led = build_paper_ledger("W2007448868", assets)
    led2 = build_paper_ledger("W2007448868", assets)
    assert len(led.table_expectations) == 1
    exp = led.table_expectations[0]
    assert (exp.intent, exp.read_status, exp.expected_rows, exp.count_confidence) == ("SCOPE_TABLE", "GRID_PARSED", 7, "exact")
    assert led.coverage["units_total"] == 7 and led.coverage["families_total"] == 1
    assert led.coverage["silent_zero"] == 0
    assert [u.unit_uid for u in led.units] == [u.unit_uid for u in led2.units]
    assert {u.labels[0] for u in led.units} == {"12a", "12b", "12c", "12d", "12e", "12f", "12g"}
    assert sorted({u.context["substrate_label"] for u in led.units}) == [f"11{x}" for x in "abcdefg"]
    assert [u.slots["yield"].value["value"] for u in led.units] == [77.0, 70.0, 61.0, 42.0, 26.0, 51.0, 48.0]
    assert led.families[0].shared_context["conditions"]["solvent"] == "EtOAc"
    assert all(u.slots["product_structure"].state == SlotState.MISSING for u in led.units)


def test_w2023_present_no_cells_and_w228_39_negative_tables():
    a23 = _load_assets("W2023729038")
    if not a23:
        pytest.skip("W2023 Docling assets not present")
    l23 = build_paper_ledger("W2023729038", a23)
    assert [(e.intent, e.read_status) for e in l23.table_expectations] == [("SCOPE_TABLE", "PRESENT_NO_CELLS")] * 2
    assert l23.coverage["silent_zero"] == 0
    a28 = _load_assets("W2282820038")
    if not a28:
        pytest.skip("W228 Docling assets not present")
    l28 = build_paper_ledger("W2282820038", a28)
    assert len(l28.table_expectations) == 39
    assert all(e.read_status == "NOT_APPLICABLE" for e in l28.table_expectations)
    assert not any(e.intent in {"SCOPE_TABLE", "OPTIMIZATION_TABLE"} for e in l28.table_expectations)
    assert l28.coverage["silent_zero"] == 0
    assert l28.coverage["tables_by_intent"].get("DFT_COMPUTATION", 0) >= 20


def test_w2029_no_table_expected_and_w217_compound_index_keeps_multiple_anchors():
    a29 = _load_assets("W2029042971")
    if a29:
        l29 = build_paper_ledger("W2029042971", a29)
        assert l29.table_expectations == []
        assert l29.coverage["no_table_expected"] is True
        assert l29.coverage["table_presence"] == "NO_TABLE_EXPECTED"
    a17 = _load_assets("W2176528826")
    if not a17:
        pytest.skip("W217 Docling assets not present")
    l17 = build_paper_ledger("W2176528826", a17)
    rec = l17.compound_index.get("4a")
    assert rec is not None
    assert len(rec.anchors) >= 2 and len(rec.merged_from) >= 2
    assert len(set(rec.merged_from)) == len(rec.merged_from)
    assert "4a" in l17.compound_index.ambiguous_labels
    assert len(l17.units) == 26 and l17.coverage["expected_exact_units"] == 26
    assert all(len(u.labels) == 1 for u in l17.units)
