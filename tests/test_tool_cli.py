from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image
from rdkit import Chem

from chemex import tool_cli
from chemex.parsers import docling_adapter as da
from chemex.util import sha256_file

W200_12B_RAW = "*C(*)C1=NOC(C)(C(=O)OC)C1"
W200_12B_EXPANDED = "COC(=O)C1(C)CC(C(n2nnc3ccccc32)n2nnc3ccccc32)=NO1"
W440_3OI = "CC1=C(C(=O)N2CCOC2=O)[C@@H](CC(C)(C)C)N(Cc2ccccc2)O1"


def _run(capsys, *argv):
    rc = tool_cli.main([str(a) for a in argv])
    captured = capsys.readouterr()
    lines = [ln for ln in captured.out.splitlines() if ln.strip()]
    assert len(lines) == 1, f"stdout must be one JSON object, got: {captured.out!r}"
    return rc, json.loads(lines[0])


def test_verify_chem_expands_w200_bt_dummies_and_rejects_bad_smiles(capsys):
    rc, out = _run(capsys, "verify-chem", "--smiles", W200_12B_RAW, "--abbrev", "Bt=*n1nnc2ccccc12")
    assert rc == 0 and out["valid"] is True and out["has_dummy"] is False
    assert out["abbreviations_applied"] == 2
    assert out["canonical_smiles"] == W200_12B_EXPANDED
    assert out["formula"] == "C19H17N7O3" and abs(out["exact_mass"] - 391.139287) < 1e-5
    mol = Chem.MolFromSmiles(out["canonical_smiles"])
    assert mol is not None and sum(1 for a in mol.GetAtoms() if a.GetSymbol() == "N") == 7

    # Named (non-dummy) abbreviation tokens are also resolved deterministically.
    rc, named = _run(capsys, "verify-chem", "--smiles", "CC(Bt)C1=NOC(C)(C(=O)OC)C1", "--abbrev", "Bt=*n1nnc2ccccc12")
    assert rc == 0 and named["abbreviations_applied"] == 1 and named["has_dummy"] is False
    assert named["formula"] == "C14H16N4O3" and "n2nnc3ccccc32" in named["canonical_smiles"]

    # Unresolved dummy atoms are surfaced, never silently dropped.
    rc, raw = _run(capsys, "verify-chem", "--smiles", W200_12B_RAW)
    assert rc == 0 and raw["valid"] is True and raw["has_dummy"] is True and raw["abbreviations_applied"] == 0
    assert raw["formula"] is None and raw["exact_mass"] is None

    # The same abbreviation definitions expand dummy-bearing reactants too, so atom balance works.
    rc, balanced = _run(capsys, "verify-chem", "--smiles", W200_12B_EXPANDED,
                        "--abbrev", "Bt=*n1nnc2ccccc12", "--reactants", W200_12B_RAW)
    assert rc == 0 and balanced["atoms_balanced"] is True and balanced["atom_diff"] == {}

    rc, bad = _run(capsys, "verify-chem", "--smiles", "not_a_smiles")
    assert rc == 1 and bad["error_code"] == "INVALID_SMILES" and bad["valid"] is False and bad["message"]


def test_verify_chem_reactants_atom_difference(capsys):
    rc, out = _run(capsys, "verify-chem", "--smiles", "C1COC1", "--reactants", "C=C.C=O")
    assert rc == 0 and out["atoms_balanced"] is True and out["atom_diff"] == {}
    assert out["reactant_check"] == {"provided": True, "balanced": True, "atom_diff": {}, "reactant_smiles": ["C=C", "C=O"]}

    rc, out = _run(capsys, "verify-chem", "--smiles", "CCO", "--reactants", "C=C")
    assert rc == 0 and out["atoms_balanced"] is False and out["atom_diff"] == {"H": 2, "O": 1}
    assert out["reactant_check"]["balanced"] is False
    rc, bad = _run(capsys, "verify-chem", "--smiles", "CCO", "--reactants", "C=C.bad[smiles")
    assert rc == 1 and bad["error_code"] == "INVALID_SMILES"


def test_check_hrms_w440_3oi_formula_conflict_and_tolerance(capsys):
    rc, out = _run(capsys, "check-hrms", "--smiles", W440_3OI, "--observed-mz", "359.1964",
                   "--observed-formula", "C22H27O4N2")
    assert rc == 0 and out["status"] == "MISMATCH"
    assert out["calc_formula"] == "C20H27N2O4" and out["formula_match"] is False and out["formula_relation"] == "mismatch"
    assert out["mass_match"] is True and abs(out["delta_ppm"] - (-1.900)) < 0.05
    assert abs(out["calc_mz"] - 359.197082) < 1e-5 and abs(out["delta_da"] - (-0.000682)) < 1e-6

    # Same candidate, correct reported formula => MATCH; omitting the formula is mass-only.
    rc, good = _run(capsys, "check-hrms", "--smiles", W440_3OI, "--observed-mz", "359.1964",
                    "--observed-formula", "C20H27N2O4")
    assert rc == 0 and good["status"] == "MATCH" and good["formula_match"] is True and good["mass_match"] is True
    rc, mass_only = _run(capsys, "check-hrms", "--smiles", W440_3OI, "--observed-mz", "359.1964")
    assert rc == 0 and mass_only["status"] == "MATCH" and mass_only["formula_match"] is None

    rc, far = _run(capsys, "check-hrms", "--smiles", W440_3OI, "--observed-mz", "359.21")
    assert rc == 0 and far["status"] == "MISMATCH" and far["mass_match"] is False and far["formula_match"] is None

    # A reported neutral formula (W200-style) is accepted alongside the ion formula, as in hrms.verify_hrms.
    rc, neutral = _run(capsys, "check-hrms", "--smiles", W200_12B_EXPANDED, "--observed-mz", "392.1471",
                       "--adduct", "[M+H]+", "--observed-formula", "C19H17N7O3")
    assert rc == 0 and neutral["status"] == "MATCH" and neutral["formula_match"] is True
    assert neutral["formula_relation"] == "neutral" and neutral["calc_formula"] == "C19H18N7O3"
    rc, ionic = _run(capsys, "check-hrms", "--smiles", W200_12B_EXPANDED, "--observed-mz", "392.1471",
                     "--adduct", "[M+H]+", "--observed-formula", "C19H18N7O3")
    assert rc == 0 and ionic["status"] == "MATCH" and ionic["formula_relation"] == "ion"


def test_render_crop_bbox_and_full_page(capsys, tmp_path):
    import pymupdf

    pdf = tmp_path / "toy.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=200, height=100)
    page.draw_rect(pymupdf.Rect(20, 10, 80, 50), color=(1, 0, 0), fill=(1, 0.8, 0.8))
    page.insert_text((25, 70), "crop-test", fontsize=10)
    doc.save(str(pdf)); doc.close()

    out_png = tmp_path / "crop.png"
    rc, out = _run(capsys, "render-crop", "--pdf", pdf, "--page", "1", "--bbox", "20,10,80,50", "--zoom", "2", "--out", out_png)
    assert rc == 0 and Path(out["crop_path"]).is_file() and out["crop_path"] == str(out_png.resolve())
    assert out["width"] == 140 and out["height"] == 100 and out["sha256"] == sha256_file(out_png)
    with Image.open(out_png) as img:
        assert img.size == (140, 100)

    full_png = tmp_path / "full.png"
    rc, full = _run(capsys, "render-crop", "--pdf", pdf, "--page", "1", "--zoom", "1.5", "--out", full_png)
    assert rc == 0 and full["width"] == 300 and full["height"] == 150 and full["sha256"] == sha256_file(full_png)
    assert full["bbox"] == [0.0, 0.0, 200.0, 100.0]

    # Reusing --out must overwrite the old image rather than return stale pixels with the new metadata.
    shared = tmp_path / "shared.png"
    rc, old = _run(capsys, "render-crop", "--pdf", pdf, "--page", "1", "--zoom", "1", "--out", shared)
    assert rc == 0 and old["width"] == 200 and old["height"] == 100
    rc, new = _run(capsys, "render-crop", "--pdf", pdf, "--page", "1", "--bbox", "20,10,80,50", "--zoom", "2", "--out", shared)
    assert rc == 0 and new["sha256"] != old["sha256"] and new["sha256"] == sha256_file(shared)
    assert new["width"] == 140 and new["height"] == 100

    rc, bad = _run(capsys, "render-crop", "--pdf", pdf, "--page", "1", "--bbox", "1,2,3", "--out", tmp_path / "bad.png")
    assert rc == 1 and bad["error_code"] == "BAD_BBOX"
    rc, badpage = _run(capsys, "render-crop", "--pdf", pdf, "--page", "2", "--bbox", "20,10,80,50", "--out", tmp_path / "badpage.png")
    assert rc == 1 and badpage["error_code"] == "BAD_PAGE"


def test_ocsr_contract_and_content_addressed_cache(capsys, monkeypatch, tmp_path):
    img = tmp_path / "crop.png"
    Image.new("RGB", (40, 30), (255, 255, 255)).save(img)
    cache_db = tmp_path / "cache.sqlite3"
    calls = []

    monkeypatch.setattr(tool_cli.vm, "provider_status",
                        lambda: {"available": True, "weights_digest": "weights-1", "model_version": "model-1"})

    def fake_scheme(scheme, page_meta=None):
        calls.append((dict(scheme), page_meta))
        return {"objects": [{"smiles": "CCO", "esmiles": "CCO<sep>", "abbreviations": "Et",
                             "bbox": [1.0, 2.0, 3.0, 4.0], "confidence": 0.9, "raw_extra": "ignored"}],
                "warnings": ["test-warning"]}

    monkeypatch.setattr(tool_cli.vm, "recognize_scheme", fake_scheme)
    argv = ["ocsr", "--image", img, "--cache-db", cache_db]
    rc, first = _run(capsys, *argv)
    assert rc == 0 and first["cache_hit"] is False and len(calls) == 1
    assert first["crop_sha256"] == sha256_file(img) and first["weights_digest"] == "weights-1"
    assert first["objects"] == [{"smiles": "CCO", "esmiles": "CCO<sep>", "abbreviations": ["Et"],
                                 "bbox": [1.0, 2.0, 3.0, 4.0], "confidence": 0.9}]
    assert first["warnings"] == ["test-warning"]

    rc, second = _run(capsys, *argv)
    assert rc == 0 and second["cache_hit"] is True and len(calls) == 1 and second["objects"] == first["objects"]

    # Changing the weights digest invalidates the content-addressed cache key.
    monkeypatch.setattr(tool_cli.vm, "provider_status",
                        lambda: {"available": True, "weights_digest": "weights-2", "model_version": "model-1"})
    rc, third = _run(capsys, *argv)
    assert rc == 0 and third["cache_hit"] is False and len(calls) == 2 and third["weights_digest"] == "weights-2"

    # Unavailable model is reported as a non-zero JSON error rather than a stub.
    monkeypatch.setattr(tool_cli.vm, "provider_status",
                        lambda: {"available": False, "weights_digest": None, "reason": "weights missing"})
    other = tmp_path / "other.png"; Image.new("RGB", (10, 10), (0, 0, 0)).save(other)
    rc, err = _run(capsys, "ocsr", "--image", other, "--cache-db", cache_db)
    assert rc == 1 and err["error_code"] == "OCSR_UNAVAILABLE" and "weights missing" in err["message"]


def _fake_pdf_assets():
    main = {
        "doc_id": "W1-main", "paper_id": "W1", "doc_type": "main", "page_count": 1,
        "pages": [{"page": 1, "width": 600.0, "height": 800.0, "text_chars": 20, "block_count": 1}],
        "blocks": [{"block_id": "b1", "page": 1, "bbox_pdf_points": [10.0, 10.0, 300.0, 30.0],
                    "bbox_norm": [0.0167, 0.0125, 0.5, 0.0375], "text": "Scheme 1. Cycloaddition scope",
                    "label": "text", "section_type": "other", "section_id": "sec-001"}],
        "sections": [{"section_id": "sec-001", "title": "Results", "page": 1, "type": "discussion", "level": 1, "text": ""}],
        "tables": [{"table_id": "table-001", "page": 1, "bbox_pdf_points": [10.0, 40.0, 200.0, 100.0],
                    "bbox_norm": [0.0167, 0.05, 0.3333, 0.125], "caption": "Table 1. Scope", "num_rows": 2, "cells": [{"text": "a"}],
                    "grid": [["Entry", "Yield"], ["a", "90"]]}],
        "schemes": [
            {"scheme_id": "scheme-001", "page": 1, "bbox_pdf_points": [10.0, 110.0, 150.0, 160.0],
             "bbox_norm": [0.0167, 0.1375, 0.25, 0.2], "caption": "Scheme 1. Reaction", "caption_kind": "scheme",
             "kind": "scheme", "label": "", "image_path": "schemes/s1.png", "width_px": 400, "height_px": 200,
             "source": "docling_picture", "section_id": "sec-001", "section_type": "other"},
            {"scheme_id": "scheme-002", "page": 1, "bbox_pdf_points": [10.0, 200.0, 150.0, 300.0],
             "bbox_norm": [0.0167, 0.25, 0.25, 0.375], "caption": "Figure 2. 1H NMR spectrum of product",
             "caption_kind": "figure", "kind": "figure", "label": "", "image_path": "schemes/s2.png",
             "width_px": 400, "height_px": 300, "source": "docling_picture",
             "section_id": "sec-001", "section_type": "other"},
        ],
        "si_compounds": [],
    }
    si = {
        "doc_id": "W1-si", "paper_id": "W1", "doc_type": "si", "page_count": 2,
        "pages": [{"page": 1, "width": 600.0, "height": 800.0}, {"page": 2, "width": 600.0, "height": 800.0}],
        "blocks": [
            {"block_id": "s1", "page": 1, "text": "SI figure label", "bbox_pdf_points": [10.0, 10.0, 100.0, 20.0], "bbox_norm": [0.01, 0.01, 0.2, 0.025]},
            {"block_id": "s2", "page": 2, "text": "General procedure for the synthesis of compound 3a: " + "characterization " * 6,
             "bbox_pdf_points": [10.0, 10.0, 500.0, 30.0], "bbox_norm": [0.01, 0.01, 0.8, 0.04]},
            {"block_id": "s3", "page": 2, "text": "Downloaded from publisher website " + "footer " * 20,
             "bbox_pdf_points": [10.0, 40.0, 500.0, 60.0], "bbox_norm": [0.01, 0.05, 0.8, 0.075]},
        ],
        "sections": [], "tables": [], "schemes": [], "si_compounds": [],
    }
    return main, si


def test_inspect_pdf_cache_scheme_filter_and_si_summary(capsys, monkeypatch, tmp_path):
    main, si = _fake_pdf_assets()
    calls = []

    def fake_make_docling_parser(**kwargs):
        doc_type = kwargs.get("doc_type")

        def parse(pdf_path, out_dir):
            calls.append((Path(pdf_path).name, doc_type))
            da.write_asset_files(main if doc_type == "main" else si, out_dir)

        return parse

    monkeypatch.setattr(da, "make_docling_parser", fake_make_docling_parser)
    monkeypatch.setattr(tool_cli, "SCRATCH", tmp_path / "scratch")
    main_pdf = tmp_path / "W1-main.pdf"; main_pdf.write_bytes(b"%PDF-1.4 main")
    si_pdf = tmp_path / "W1-si.pdf"; si_pdf.write_bytes(b"%PDF-1.4 si")
    cache_dir = tmp_path / "cache"

    argv = ["inspect-pdf", "--pdf", main_pdf, "--si-pdf", si_pdf, "--cache-dir", cache_dir]
    rc, out = _run(capsys, *argv)
    assert rc == 0, out
    assert out["cache_hit"] is False and len(calls) == 2
    assert out["pdf_sha256"] == sha256_file(main_pdf) and out["page_count"] == 1
    assert out["doc_id"] == "W1-main" and out["paper_id"] == "W1" and out["doc_type"] == "main"
    assert out["headings"] == [{"title": "Results", "page": 1, "type": "discussion", "level": 1}]
    assert out["tables"] == [{"table_id": "table-001", "page": 1, "bbox": [10.0, 40.0, 200.0, 100.0],
                              "caption": "Table 1. Scope", "num_rows": 2, "has_cells": True}]
    assert {s["scheme_id"]: s["kept"] for s in out["schemes"]} == {"scheme-001": True, "scheme-002": False}
    assert out["blocks_summary"]["block_count"] == 1
    page_text = Path(out["blocks_summary"]["pages"][0]["text_path"])
    assert page_text.is_file() and "Scheme 1. Cycloaddition scope" in page_text.read_text(encoding="utf-8")
    assert out["si_summary"] == {"provided": True, "doc_id": "W1-si", "page_count": 2, "block_count": 3,
                                 "text_block_count": 1, "image_only": False}

    rc, again = _run(capsys, *argv)
    assert rc == 0 and again["cache_hit"] is True and len(calls) == 2
    assert again["tables"] == out["tables"] and again["si_summary"] == out["si_summary"]
    parse_dir = Path(out["parse_dir"])
    assert (parse_dir / "complete.json").is_file() and (parse_dir / "document_assets.json").is_file()


def _unit(**overrides):
    data = {
        "reaction_id": "RXN-W200-12b", "paper_id": "W2007448868", "doc_id": "W2007448868-main",
        "page": 3, "bbox_norm": [0.1, 0.2, 0.3, 0.4], "crop_path": "crops/12b.png",
        "provider": "dsh-skill", "product_smiles": W200_12B_EXPANDED,
        "reactant_smiles": "CCO", "evidence_refs": [{"doc_id": "W2007448868-main", "page": 3,
                                                       "quote": "Table 1 entry b"}],
        "hrms_status": "MISMATCH", "status": "accepted", "confidence": 0.87,
    }
    data.update(overrides)
    return data


def _write_unit(tmp_path, name, data):
    path = tmp_path / name
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def test_save_candidate_hard_gates_idempotency_and_hrms_lock(capsys, tmp_path):
    db = tmp_path / "isolated.sqlite3"
    src = _write_unit(tmp_path, "unit.json", _unit())
    rc, out = _run(capsys, "save-candidate", "--db", db, "--input", src)
    assert rc == 0 and out["status"] == "needs_review" and out["hrms_status"] == "MISMATCH"
    assert out["created"] is True and out["evidence_count"] == 1 and out["candidate_id"].startswith("CAND-")
    cid = out["candidate_id"]
    conn = sqlite3.connect(str(db)); conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT * FROM structure_candidates").fetchone()
        mapping = json.loads(row["mapping_json"]); objects = json.loads(row["objects_json"])
        assert row["candidate_id"] == cid and row["status"] == "needs_review" and row["hrms_status"] == "MISMATCH"
        assert mapping["evidence_refs"] == [{"doc_id": "W2007448868-main", "page": 3, "quote": "Table 1 entry b"}]
        assert mapping["product_smiles"] == W200_12B_EXPANDED
        assert objects == [{"smiles": W200_12B_EXPANDED, "role": "product"}]
        assert row["reaction_smiles"] == "CCO>>" + W200_12B_EXPANDED
        assert "HRMS_MISMATCH_LOCKED_NEEDS_REVIEW" in json.loads(row["warnings_json"])
    finally:
        conn.close()

    rc, repeat = _run(capsys, "save-candidate", "--db", db, "--input", src)
    assert rc == 0 and repeat["created"] is False and repeat["candidate_id"] == cid
    conn = sqlite3.connect(str(db))
    try:
        assert conn.execute("SELECT COUNT(*) FROM structure_candidates").fetchone()[0] == 1
    finally:
        conn.close()

    # Non-mismatch candidates keep an explicit accepted status; same DB stays additive.
    ok_src = _write_unit(tmp_path, "ok.json", _unit(reaction_id="RXN-OK", hrms_status="MATCH", status="accepted",
                                                    product_smiles="CCO", reactant_smiles=""))
    rc, ok = _run(capsys, "save-candidate", "--db", db, "--input", ok_src)
    assert rc == 0 and ok["status"] == "accepted" and ok["created"] is True and ok["candidate_id"] != cid
    conn = sqlite3.connect(str(db))
    try:
        assert conn.execute("SELECT COUNT(*) FROM structure_candidates").fetchone()[0] == 2
    finally:
        conn.close()

    # Invalid product/reactant SMILES and missing page evidence never create a DB.
    cases = [
        ("bad_product.sqlite3", _unit(product_smiles="C1CC"), "INVALID_SMILES"),
        ("bad_reactant.sqlite3", _unit(reactant_smiles="not_a_smiles[)"), "INVALID_SMILES"),
        ("no_evidence.sqlite3", _unit(evidence_refs=[{"doc_id": "W2007448868-main", "quote": "missing page"}]), "EVIDENCE_REQUIRED"),
    ]
    for db_name, data, code in cases:
        bad_db = tmp_path / db_name
        bad_src = _write_unit(tmp_path, db_name + ".json", data)
        rc, err = _run(capsys, "save-candidate", "--db", bad_db, "--input", bad_src)
        assert rc == 1 and err["error_code"] == code and not bad_db.exists(), (db_name, err)


def test_save_candidate_refuses_production_database(capsys, tmp_path):
    before = sha256_file(tool_cli.PROD_DB)
    src = _write_unit(tmp_path, "unit.json", _unit())
    rc, out = _run(capsys, "save-candidate", "--db", tool_cli.PROD_DB, "--input", src)
    assert rc == 1 and out["error_code"] == "PRODUCTION_DB_FORBIDDEN" and "production" in out["message"].lower()
    assert sha256_file(tool_cli.PROD_DB) == before
    # Same protection for a non-normalised alias path.
    alias = tool_cli.PROD_DB.parent / ".." / "02_reactions" / "chemex.sqlite3"
    rc, out2 = _run(capsys, "save-candidate", "--db", alias, "--input", src)
    assert rc == 1 and out2["error_code"] == "PRODUCTION_DB_FORBIDDEN" and sha256_file(tool_cli.PROD_DB) == before
    rc, backup = _run(capsys, "save-candidate", "--db", tool_cli.PROD_DB.parent / "backups" / "x.sqlite3", "--input", src)
    assert rc == 1 and backup["error_code"] == "PRODUCTION_DB_FORBIDDEN" and sha256_file(tool_cli.PROD_DB) == before
    rc, inspect_block = _run(capsys, "inspect-pdf", "--pdf", tmp_path / "x.pdf", "--cache-dir", tool_cli.PROD_DB.parent)
    assert rc == 1 and inspect_block["error_code"] == "PRODUCTION_DIR_FORBIDDEN"


def test_opsin_wrapper_maps_statuses_cache_hit_and_timeout(capsys, monkeypatch, tmp_path):
    from chemex.agent import tools as agent_tools

    calls = []
    state = {"cached": False}

    def fake_opsin(name, *, cache_path, timeout_s=5.0, **kwargs):
        calls.append((name, str(cache_path), timeout_s))
        if name == "timeout":
            return {"status": "TIMEOUT", "smiles": None, "canonical_smiles": None, "formula": None,
                    "cached": False, "error": "OPSIN single-name timeout after 7.0s"}
        if name == "unknown":
            return {"status": "UNPARSED", "smiles": None, "canonical_smiles": None, "formula": None,
                    "cached": False, "error": "OPSIN produced no SMILES"}
        if name == "down":
            return {"status": "UNAVAILABLE", "smiles": None, "canonical_smiles": None, "formula": None,
                    "cached": False, "error": "java executable not found"}
        res = {"status": "OK", "smiles": "CCO", "canonical_smiles": "CCO", "formula": "C2H6O", "cached": state["cached"]}
        state["cached"] = True
        return res

    monkeypatch.setattr(agent_tools, "opsin_single_cached", fake_opsin)
    db = tmp_path / "opsin.sqlite3"
    argv = ["opsin", "--name", "ethanol", "--timeout", "7", "--cache-db", db]
    rc, first = _run(capsys, *argv)
    assert rc == 0 and first == {"status": "OK", "smiles": "CCO", "formula": "C2H6O", "cache_hit": False, "name": "ethanol"}
    assert calls[-1] == ("ethanol", str(db.resolve()), 7.0)
    rc, second = _run(capsys, *argv)
    assert rc == 0 and second["cache_hit"] is True and second["status"] == "OK" and len(calls) == 2

    rc, timed = _run(capsys, "opsin", "--name", "timeout", "--cache-db", db)
    assert rc == 0 and timed["status"] == "TIMEOUT" and timed["smiles"] is None and timed["cache_hit"] is False
    rc, missing = _run(capsys, "opsin", "--name", "unknown", "--cache-db", db)
    assert rc == 0 and missing["status"] == "NOT_FOUND" and missing["smiles"] is None
    rc, down = _run(capsys, "opsin", "--name", "down", "--cache-db", db)
    assert rc == 1 and down["error_code"] == "OPSIN_UNAVAILABLE" and "java" in down["message"]


def test_cli_argument_errors_are_json_and_module_entrypoint_works(tmp_path):
    proc = subprocess.run([sys.executable, "-m", "chemex.tool_cli", "verify-chem", "--smiles", "CCO"],
                          cwd=str(tool_cli.ROOT), capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0
    payload = json.loads(proc.stdout)
    assert payload["valid"] is True and "CCO" in payload["canonical_smiles"]

    bad = subprocess.run([sys.executable, "-m", "chemex.tool_cli", "verify-chem"],
                         cwd=str(tool_cli.ROOT), capture_output=True, text=True, encoding="utf-8")
    assert bad.returncode == 1
    error = json.loads(bad.stdout)
    assert error["error_code"] == "BAD_ARGS" and error["message"]
