"""Tests for chemex.tools.markush_pipeline (Stage 2 Markush assembly).

Covers:
  * Docling tables[] -> R1/R2 column extraction, inline R-label definitions,
    OCR '1⁄4' normalisation, cells-only fallback and ignoring non-R tables;
  * a real W217 Docling assets table (R5 column + inline R1-R4 definitions);
  * MolParser E-SMILES substitute_markush (real smoke object + monkeypatch),
    including multi-product ambiguity and invalid substituent SMILES;
  * the legacy assemble_core path for [*:1] templates;
  * RDKit canonicalisation / roundtrip / dummy-atom rejection;
  * HRMS_MATCH / HRMS_MISMATCH / MS_MISSING behavior in assemble_and_validate;
  * additive, idempotent structure_candidates-only persistence.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from chemex import candidate_store as candidates, store
from chemex.tools import markush_pipeline as mp
from chemex.hrms import (
    STATUS_HRMS_MATCH,
    STATUS_HRMS_MISMATCH,
    STATUS_MS_MISSING,
)

ROOT = Path(__file__).resolve().parents[3]
W217_ASSETS = (
    ROOT / "data" / "reactions" / "parsed_raw"
    / "4f01da07c9bb1feec63d090a0a624e60f253cf5c00ee7239acc5ed00497f191d"
    / "document_assets.json"
)

W440_ESMI = "*/C=C/*<sep><a>0:R</a><a>3:EWG</a>"
W440_SMI = "*/C=C/*"
W440_DEFS = {"R": "C", "EWG": "C(=O)OCC"}


def _cell(row: int, col: int, text: str, box=None):
    rec = {"row": row, "col": col, "row_span": 1, "col_span": 1, "text": text}
    if box:
        rec["bbox_norm"] = box
        rec["bbox_pdf_points"] = [round(x * 100, 3) for x in box]
    return rec


def _synthetic_assets() -> dict:
    cells_1 = [
        _cell(0, 0, "Compound"), _cell(0, 1, "Name"), _cell(0, 2, "R1"), _cell(0, 3, "R2"),
        _cell(1, 0, "1a", [0.10, 0.20, 0.12, 0.22]),
        _cell(1, 1, "substrate 1", [0.15, 0.20, 0.30, 0.22]),
        _cell(1, 2, "H", [0.40, 0.20, 0.45, 0.22]),
        _cell(1, 3, "CH3", [0.50, 0.20, 0.60, 0.22]),
        _cell(2, 0, "1b"), _cell(2, 1, "substrate 2"), _cell(2, 2, "Cl"), _cell(2, 3, "OCH3"),
    ]
    table_1 = {
        "table_id": "table-001", "page": 7,
        "headers": ["Compound", "Name", "R1", "R2"], "header_rows": [0],
        "grid": [["Compound", "Name", "R1", "R2"], ["1a", "substrate 1", "H", "CH3"],
                 ["1b", "substrate 2", "Cl", "OCH3"]],
        "cells": cells_1,
        "bbox_norm": [0.1, 0.1, 0.7, 0.4], "bbox_pdf_points": [10, 10, 70, 40],
        "caption": "Table 1. Substrate scope",
    }
    table_2 = {  # no R-group column -> must be ignored
        "table_id": "table-002", "page": 8,
        "headers": ["Entry", "Yield (%)", "Time (h)"], "header_rows": [0],
        "grid": [["Entry", "Yield (%)", "Time (h)"], ["1", "86", "1.5"], ["2", "79", "3.0"]],
        "cells": [], "caption": "Table 2. Yields",
    }
    table_3 = {  # superscript R^1 / R² headers + inline R definitions
        "table_id": "table-003", "page": 9,
        "headers": ["Compound", "R^1", "R²"], "header_rows": [0],
        "grid": [["Compound", "R^1", "R²"], ["3a: R^1 = R^2 = H", "", ""],
                 ["3b: R^1 = R^2 = CH3", "", ""]],
        "caption": "Table 3. Substituent definitions",
    }
    table_4 = {  # cells-only table (no grid) -> grid rebuilt from cells
        "table_id": "table-004", "page": 10,
        "headers": ["Entry", "R1", "R2"], "header_rows": [0],
        "cells": [
            _cell(0, 0, "Entry"), _cell(0, 1, "R1"), _cell(0, 2, "R2"),
            _cell(1, 0, "4a", [0.1, 0.5, 0.2, 0.52]), _cell(1, 1, "F", [0.3, 0.5, 0.35, 0.52]),
            _cell(1, 2, "Cl", [0.4, 0.5, 0.5, 0.52]),
        ],
        "caption": "Table 4. Cells-only scope table",
    }
    return {"doc_id": "doc-test-1", "paper_id": "P-TEST",
            "tables": [table_1, table_2, table_3, table_4]}


# ---------------------------------------------------------------------------
# Table extraction
# ---------------------------------------------------------------------------
def test_extract_r1_r2_table_rows_and_ignore_non_substituent_tables():
    rows = mp.extract_substituent_table_rows(_synthetic_assets())
    # table-002 (yield) is ignored; table-001 rows + table-003 rows + table-004 row
    assert [r["table_id"] for r in rows] == [
        "table-001", "table-001", "table-003", "table-003", "table-004",
    ]
    first = rows[0]
    assert first["label"] == "1a"
    assert first["row_label"] == "1a"
    assert first["substituents"] == {"R1": "H", "R2": "CH3"}
    assert first["page"] == 7
    assert first["table_id"] == "table-001"
    assert first["column_labels"] == ["R1", "R2"]
    assert first["doc_id"] == "doc-test-1" and first["paper_id"] == "P-TEST"
    assert first["row_bbox_norm"] == [0.10, 0.20, 0.60, 0.22]
    assert first["row_bbox_pdf_points"] == [10.0, 20.0, 60.0, 22.0]
    assert first["source_text"].startswith("1a | substrate 1 | H | CH3")
    assert first["warnings"] == []
    second = rows[1]
    assert second["label"] == "1b" and second["substituents"] == {"R1": "Cl", "R2": "OCH3"}

    # superscript headers normalise to R1/R2; inline chained R assignments parsed
    t3 = rows[2]
    assert t3["label"] == "3a"
    assert t3["row_label"] == "3a: R^1 = R^2 = H"
    assert t3["substituents"] == {"R1": "H", "R2": "H"}
    assert rows[3]["substituents"] == {"R1": "CH3", "R2": "CH3"}
    assert any(w.startswith("empty_substituent_column:R1") for w in t3["warnings"])

    # cells-only fallback
    t4 = rows[4]
    assert t4["label"] == "4a" and t4["substituents"] == {"R1": "F", "R2": "Cl"}
    assert t4["row_bbox_norm"] == [0.1, 0.5, 0.5, 0.52]


def test_extract_inline_chained_assignments_and_ocr_equality():
    # The real W217 table uses '1⁄4' (U+2044) as the OCR form of '='.
    text = "1a: R1 1⁄4 R2 1⁄4 H, R3 1⁄4 R4 1⁄4 CH3"
    parsed = mp._parse_inline_substituents(text)
    assert parsed == {"R1": "H", "R2": "H", "R3": "CH3", "R4": "CH3"}
    assert mp._parse_inline_substituents("R1 = OMe; R2 = R3 = F") == {"R1": "OMe", "R2": "F", "R3": "F"}
    assert mp._parse_inline_substituents("R1 = H and R2 = Cl") == {"R1": "H", "R2": "Cl"}
    assert mp._parse_inline_substituents("plain text, no groups") == {}


def test_extract_real_w217_docling_table():
    if not W217_ASSETS.is_file():
        pytest.skip("W217 Docling assets cache is not present")
    assets = json.loads(W217_ASSETS.read_text(encoding="utf-8"))
    rows = mp.extract_substituent_table_rows(assets)
    assert rows, "real W217 example table should yield substituent rows"
    assert {r["table_id"] for r in rows} == {"table-002"}
    assert all(r["page"] == 3 for r in rows)
    row_1a = next(r for r in rows if r["label"] == "1a")
    assert row_1a["substituents"] == {"R1": "H", "R2": "H", "R3": "H", "R4": "H", "R5": "Ph"}
    row_1b = next(r for r in rows if r["label"] == "1b")
    assert row_1b["substituents"] == {"R1": "H", "R2": "H", "R3": "CH3", "R4": "CH3", "R5": "Ph"}
    assert row_1a["row_bbox_norm"] is not None and len(row_1a["row_bbox_norm"]) == 4
    assert "R5" in row_1a["column_labels"]
    assert row_1a["doc_id"] == "W2176528826-main-1"
    # the remaining 25 rows also have an R5 column value -> all retained
    assert len(rows) == 26


# ---------------------------------------------------------------------------
# Substitution
# ---------------------------------------------------------------------------
def test_molparser_esmi_substitute_smoke_real_call():
    obj = {"smi": W440_SMI, "esmi": W440_ESMI, "markush": True, "confidence": 0.8}
    res = mp.substitute_markush_object(obj, W440_DEFS)
    assert res["mapping_source"] == "molparser_esmi"
    assert res["valid"] is True
    assert res["rdkit_roundtrip"] is True
    assert res["ambiguous"] is False
    assert res["products"] == ["C/C=C/C(=O)OCC"]
    assert res["status"] == "ok"


def test_molparser_esmi_call_arguments_and_multiproduct_ambiguity(monkeypatch):
    calls = []

    def fake(caption, definitions, *, max_outputs=1024, **kwargs):
        calls.append({"caption": caption, "definitions": dict(definitions), "max_outputs": max_outputs})
        return ["CCO", "CCCO"]

    monkeypatch.setattr(mp, "_molparser_substitute_markush", fake)
    obj = {"smi": W440_SMI, "esmi": W440_ESMI, "markush": True}
    res = mp.substitute_markush_object(obj, {"R": ["C", "CC"], "EWG": "O"})
    assert calls and calls[0]["caption"] == W440_ESMI
    assert calls[0]["definitions"] == {"R": ["C", "CC"], "EWG": "O"}
    assert calls[0]["max_outputs"] == mp.MAX_MOLPARSER_OUTPUTS
    assert res["mapping_source"] == "molparser_esmi"
    assert res["products"] == sorted(["CCO", "CCCO"])
    assert res["ambiguous"] is True
    assert res["valid"] is False
    assert res["status"] == "ambiguous"
    assert "multiple_products_ambiguous" in res["warnings"]


def test_molparser_invalid_substituent_smiles_is_rejected():
    obj = {"esmi": W440_ESMI}  # no smi template -> no legacy fallback
    res = mp.substitute_markush_object(obj, {"R": "C", "EWG": "C(=O)OEt"})
    assert res["products"] == []
    assert res["valid"] is False
    assert res["rdkit_roundtrip"] is False
    assert res["mapping_source"] == "molparser_esmi"
    assert any("molparser_substitute_failed" in w for w in res["warnings"])


def test_dummy_containing_product_is_rejected(monkeypatch):
    monkeypatch.setattr(mp, "_molparser_substitute_markush", lambda *a, **k: "*CC")
    res = mp.substitute_markush_object({"esmi": W440_ESMI}, {"R": "C"})
    assert res["valid"] is False
    assert res["products"] == []
    assert res["invalid_products"] and res["invalid_products"][0]["reason"] == "unsubstituted_dummy_atom"
    assert any("invalid_product:unsubstituted_dummy_atom" in w for w in res["warnings"])


def test_legacy_assemble_core_path_for_mapped_dummy_template():
    obj = {"smi": "[*:1]c1ccccc1"}
    res = mp.substitute_markush_object(obj, {"1": "CC"})
    assert res["mapping_source"] == "legacy_assemble_core"
    assert res["valid"] is True
    assert res["products"] == ["CCc1ccccc1"]
    assert res["rdkit_roundtrip"] is True
    assert res["ambiguous"] is False


def test_legacy_invalid_input_is_rejected_not_fabricated():
    res = mp.substitute_markush_object({"smi": "[*:1]c1ccccc1"}, {"1": "C1CC"})
    assert res["valid"] is False
    assert res["products"] == []
    assert res["mapping_source"] == "legacy_assemble_core"
    assert res["warnings"]
    # missing substituent for a mapped dummy site
    missing = mp.substitute_markush_object({"smi": "[*:1]c1ccccc1[*:2]"}, {"1": "C"})
    assert missing["valid"] is False and missing["products"] == []


# ---------------------------------------------------------------------------
# assemble_and_validate: HRMS + record shape
# ---------------------------------------------------------------------------
TOLUENE_OBJECT = {"smi": "[*:1]c1ccccc1", "confidence": 0.9}
TOLUENE_DEFS = {"1": "C"}  # -> Cc1ccccc1, C7H8, [M+H]+ C7H9 93.0704
HRMS_MATCH_TEXT = "HRMS (ESI) m/z: [M + H]+ calcd for C7H9 93.0704; found: 93.0705."
HRMS_MISMATCH_TEXT = "HRMS (ESI) m/z: [M + H]+ calcd for C7H9 93.0704; found: 93.1200."
NMR_ONLY_TEXT = "1H NMR (400 MHz, CDCl3) delta 7.20 (m, 5H); 13C NMR delta 128.4."


def test_assemble_and_validate_hrms_match():
    rec = mp.assemble_and_validate(TOLUENE_OBJECT, TOLUENE_DEFS,
                                   expected_mz_text=HRMS_MATCH_TEXT,
                                   reaction_id="RXN-MATCH", paper_id="P1", doc_id="D1", page=3,
                                   bbox_points=[1, 2, 3, 4])
    assert rec["valid"] is True and rec["status"] == "candidate"
    assert rec["hrms_status"] == STATUS_HRMS_MATCH
    assert rec["reaction_smiles"] == "Cc1ccccc1"
    assert rec["product_smiles"] == "Cc1ccccc1"
    assert rec["hrms"]["status"] == STATUS_HRMS_MATCH
    assert rec["hrms"]["expected_formula"] == "C7H9"
    assert rec["hrms"]["within_tolerance"] is True
    # record carries the fields requested by the pipeline contract
    for key in ("reaction_smiles", "mapping_json", "hrms_status", "status", "warnings", "confidence"):
        assert key in rec
    mapping = json.loads(rec["mapping_json"])
    assert mapping["mapping_source"] == "legacy_assemble_core"
    assert mapping["hrms_status"] == STATUS_HRMS_MATCH
    assert mapping["products"] == ["Cc1ccccc1"]
    assert 0.0 <= rec["confidence"] <= 1.0
    assert "hrms_mismatch" not in rec["warnings"]


def test_assemble_and_validate_hrms_mismatch_is_not_candidate():
    rec = mp.assemble_and_validate(TOLUENE_OBJECT, TOLUENE_DEFS,
                                   expected_mz_text=HRMS_MISMATCH_TEXT,
                                   reaction_id="RXN-MISMATCH")
    assert rec["hrms_status"] == STATUS_HRMS_MISMATCH
    assert rec["valid"] is False
    assert rec["status"] == "needs_review"
    assert rec["reaction_smiles"] is None
    assert "hrms_mismatch" in rec["warnings"]
    assert rec["structure_valid"] is True
    assert rec["confidence"] < 0.5


def test_assemble_and_validate_hrms_missing_never_fakes_match():
    rec = mp.assemble_and_validate(TOLUENE_OBJECT, TOLUENE_DEFS, reaction_id="RXN-MISSING")
    assert rec["hrms_status"] == STATUS_MS_MISSING
    assert rec["hrms"] is None
    assert rec["status"] == "candidate" and rec["valid"] is True
    assert "hrms_missing" in rec["warnings"]
    assert rec["reaction_smiles"] == "Cc1ccccc1"

    # Supplying text that has no MS evidence also stays MS_MISSING, not MATCH.
    rec2 = mp.assemble_and_validate(TOLUENE_OBJECT, TOLUENE_DEFS, expected_mz_text=NMR_ONLY_TEXT)
    assert rec2["hrms_status"] == STATUS_MS_MISSING
    assert rec2["hrms"]["status"] == STATUS_MS_MISSING
    assert "hrms_no_ms_evidence_in_supplied_text" in rec2["warnings"]
    assert "HRMS_MATCH" != rec2["hrms_status"]


def test_assemble_and_validate_invalid_structure_marks_not_evaluated():
    rec = mp.assemble_and_validate({"smi": "[*:1]c1ccccc1"}, {"1": "C1CC"},
                                   expected_mz_text=HRMS_MATCH_TEXT)
    assert rec["valid"] is False
    assert rec["status"] == "rejected"
    assert rec["structure_valid"] is False
    assert rec["hrms_status"] == mp.HRMS_NOT_EVALUATED
    assert rec["hrms"] is None
    assert rec["reaction_smiles"] is None
    assert rec["confidence"] == 0.0


# ---------------------------------------------------------------------------
# Candidate persistence
# ---------------------------------------------------------------------------
def _tables(conn):
    return {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}


def test_build_markush_candidates_is_additive_idempotent_and_skips_mismatch(tmp_path):
    conn = store.connect(tmp_path)
    before = _tables(conn)
    assert "structure_candidates" not in before
    reaction_sql_before = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='reactions'").fetchone()[0]
    counts_before = {t: conn.execute("SELECT COUNT(*) FROM " + t).fetchone()[0]
                     for t in ("reactions", "reviews", "evidence")}

    kwargs = dict(
        definitions=TOLUENE_DEFS, paper_id="P1", doc_id="D1", page=3,
        bbox_points=[1, 2, 3, 4], provider="molparser-test", model_version="test-1",
        input_sha256="a" * 64, hrms_records=HRMS_MATCH_TEXT,
    )
    first = mp.build_markush_candidates(conn, "RXN-BUILD", [TOLUENE_OBJECT], **kwargs)
    assert first["n_written"] == 1 and first["n_skipped"] == 0
    cid = first["written"][0]
    assert cid.startswith("CAND-")
    rows = candidates.list_candidates(conn, "RXN-BUILD")
    assert len(rows) == 1
    row = rows[0]
    assert row["candidate_id"] == cid and row["status"] == "candidate"
    assert row["reaction_smiles"] == "Cc1ccccc1"
    assert row["hrms_status"] == STATUS_HRMS_MATCH
    assert row["mapping"]["mapping_source"] == "legacy_assemble_core"
    assert row["objects"][0]["smi"] == "[*:1]c1ccccc1"
    assert row["warnings"] == []
    assert row["confidence"] == first["records"][0]["confidence"]

    # rerun identical inputs -> same candidate id, still one row
    second = mp.build_markush_candidates(conn, "RXN-BUILD", [TOLUENE_OBJECT], **kwargs)
    assert second["written"] == [cid]
    assert conn.execute("SELECT COUNT(*) FROM structure_candidates").fetchone()[0] == 1

    # HRMS mismatch is NOT written; it stays in skipped/records only
    mismatch = mp.build_markush_candidates(
        conn, "RXN-BUILD", [TOLUENE_OBJECT],
        **{**kwargs, "hrms_records": HRMS_MISMATCH_TEXT})
    assert mismatch["n_written"] == 0 and mismatch["n_skipped"] == 1
    assert mismatch["skipped"][0]["status"] == "needs_review"
    assert mismatch["records"][0]["hrms_status"] == STATUS_HRMS_MISMATCH
    assert conn.execute("SELECT COUNT(*) FROM structure_candidates").fetchone()[0] == 1
    assert candidates.list_candidates(conn, "RXN-BUILD")[0]["candidate_id"] == cid

    # Only structure_candidates was created; existing schema and main rows untouched.
    assert _tables(conn) == before | {"structure_candidates"}
    assert conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='reactions'").fetchone()[0] == reaction_sql_before
    assert {t: conn.execute("SELECT COUNT(*) FROM " + t).fetchone()[0]
            for t in ("reactions", "reviews", "evidence")} == counts_before
    conn.close()


def test_build_markush_candidates_with_substituent_rows(tmp_path):
    conn = store.connect(tmp_path)
    assets = _synthetic_assets()
    table_rows = [r for r in mp.extract_substituent_table_rows(assets) if r["table_id"] == "table-003"]
    assert [r["label"] for r in table_rows] == ["3a", "3b"]
    obj = {"smi": "[*:1]c1ccccc1", "confidence": 0.7}
    # use only rows whose definitions are chemically valid: map R1/R2 -> methyl/H etc.
    # assemble_core needs a substituent for every dummy site; here a single dummy
    # is addressed by numeric key "1" and the row's R1 value.
    defs_rows = [{"label": "3a", "substituents": {"1": "C"}},
                 {"label": "3b", "substituents": {"1": "CC"}}]
    res = mp.build_markush_candidates(conn, "RXN-ROWS", [obj], substituent_rows=defs_rows,
                                      provider="molparser-test", page=9)
    assert res["n_written"] == 2 and res["n_skipped"] == 0
    rows = candidates.list_candidates(conn, "RXN-ROWS")
    assert len(rows) == 2
    assert {r["reaction_smiles"] for r in rows} == {"Cc1ccccc1", "CCc1ccccc1"}
    assert all(r["page"] == 9 and r["status"] == "candidate" for r in rows)
    assert all(r["mapping"]["substituent_row"]["label"] in {"3a", "3b"} for r in rows)
    # rerun with the same table rows is idempotent
    res2 = mp.build_markush_candidates(conn, "RXN-ROWS", [obj], substituent_rows=defs_rows,
                                       provider="molparser-test", page=9)
    assert res2["n_written"] == 2
    assert conn.execute("SELECT COUNT(*) FROM structure_candidates").fetchone()[0] == 2
    conn.close()


def test_build_rejects_ambiguous_and_invalid_without_writing(tmp_path, monkeypatch):
    conn = store.connect(tmp_path)
    before = _tables(conn)
    monkeypatch.setattr(mp, "_molparser_substitute_markush", lambda *a, **k: ["CCO", "CCCO"])
    obj = {"esmi": W440_ESMI, "markush": True}
    amb = mp.build_markush_candidates(conn, "RXN-AMB", [obj], definitions={"R": "C", "EWG": "O"})
    assert amb["n_written"] == 0 and amb["n_skipped"] == 1
    assert amb["records"][0]["valid"] is False
    assert amb["records"][0]["status"] == "needs_review"
    assert amb["records"][0]["substitution"]["products"] == sorted(["CCO", "CCCO"])
    assert "multiple_products_ambiguous" in " ".join(amb["records"][0]["warnings"])
    assert _tables(conn) == before  # no candidate table, no writes at all

    bad = mp.build_markush_candidates(conn, "RXN-BAD", [{"smi": "[*:1]c1ccccc1"}],
                                      definitions={"1": "C1CC"})
    assert bad["n_written"] == 0
    assert bad["records"][0]["status"] == "rejected"
    assert _tables(conn) == before
    conn.close()


def test_build_rejects_missing_definitions(tmp_path):
    conn = store.connect(tmp_path)
    with pytest.raises(ValueError):
        mp.build_markush_candidates(conn, "RXN-X", [TOLUENE_OBJECT])
    with pytest.raises(ValueError):
        mp.build_markush_candidates(conn, "", [TOLUENE_OBJECT], definitions=TOLUENE_DEFS)
    conn.close()
