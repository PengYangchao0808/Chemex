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
from chemex.tools import render, tool_cli as tool_impl
from chemex.parsers import docling_adapter as da
from chemex.util import sha256_file

W200_12B_RAW = "*C(*)C1=NOC(C)(C(=O)OC)C1"
W200_12B_EXPANDED = "COC(=O)C1(C)CC(C(n2nnc3ccccc32)n2nnc3ccccc32)=NO1"
W440_3OI = "CC1=C(C(=O)N2CCOC2=O)[C@@H](CC(C)(C)C)N(Cc2ccccc2)O1"
W2023_T1_01 = "CC(C)(C)[Si](C)(C)OCCC1=NO[C@H]2[C@@H](O)CC[C@@H]12"


def _run(capsys, *argv):
    rc = tool_cli.main([str(a) for a in argv])
    captured = capsys.readouterr()
    lines = [ln for ln in captured.out.splitlines() if ln.strip()]
    assert len(lines) == 1, f"stdout must be one JSON object, got: {captured.out!r}"
    return rc, json.loads(lines[0])


def _write_json(tmp_path, name, payload):
    path = tmp_path / name
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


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
    assert out["mass_match"] is True and abs(out["delta_ppm"] - (-0.372)) < 0.05
    assert out["charge"] == 1 and out["electron_correction"] is True
    assert abs(out["calc_mz"] - 359.196534) < 1e-5 and abs(out["delta_da"] - (-0.000134)) < 1e-6
    assert abs(out["calc_mz_uncorrected"] - 359.197082) < 1e-5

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


def test_check_hrms_w2023_electron_correction_and_legacy_switch(capsys):
    # W2023 T1-01: SI prints Na+ calcd 308.1652 / found 308.1640; subtracting one electron mass fixes the false -5.807 ppm.
    argv = ["check-hrms", "--smiles", W2023_T1_01, "--observed-mz", "308.1640", "--adduct", "[M+Na]+",
            "--observed-formula", "C14H27NO3SiNa"]
    rc, out = _run(capsys, *argv)
    assert rc == 0 and out["status"] == "MATCH" and out["formula_match"] is True and out["mass_match"] is True
    assert out["charge"] == 1 and out["electron_correction"] is True
    assert abs(out["calc_mz"] - 308.165241) < 1e-5
    assert abs(out["calc_mz_uncorrected"] - 308.16579) < 1e-5
    assert abs(out["delta_ppm"] - (-4.027)) < 0.05 and abs(out["delta_da"] - (-0.001241)) < 1e-6

    rc, legacy = _run(capsys, *argv, "--no-electron-correction")
    assert rc == 0 and legacy["status"] == "MARGINAL_MASS" and legacy["marginal_mass"] is True and legacy["mass_match"] is False and legacy["electron_correction"] is False
    assert legacy["charge"] == 1 and abs(legacy["calc_mz"] - 308.16579) < 1e-5
    assert abs(legacy["delta_ppm"] - (-5.807)) < 0.05 and abs(legacy["delta_da"] - (-0.00179)) < 1e-6
    assert legacy["calc_mz"] == legacy["calc_mz_uncorrected"]


def test_batch_verify_and_hrms_isolate_failures(capsys, tmp_path):
    verify_file = _write_json(tmp_path, "verify.json", {"items": [
        {"id": "bt", "smiles": W200_12B_RAW, "abbrev": ["Bt=*n1nnc2ccccc12"]},
        {"id": "bad", "smiles": "not_a_smiles"},
        {"id": "balanced", "smiles": "C1COC1", "reactants": ["C=C", "C=O"]},
        "not-an-object",
    ]})
    rc, out = _run(capsys, "verify-chem", "--batch", verify_file)
    assert rc == 0 and out["batch"] is True and (out["total"], out["succeeded"], out["failed"]) == (4, 2, 2)
    assert [r["index"] for r in out["results"]] == [0, 1, 2, 3]
    assert out["results"][0]["id"] == "bt" and out["results"][0]["ok"] is True
    assert out["results"][0]["data"]["canonical_smiles"] == W200_12B_EXPANDED and out["results"][0]["data"]["abbreviations_applied"] == 2
    assert out["results"][1]["ok"] is False and out["results"][1]["error_code"] == "INVALID_SMILES"
    assert out["results"][2]["ok"] is True and out["results"][2]["data"]["atoms_balanced"] is True
    assert out["results"][2]["data"]["reactant_check"]["reactant_smiles"] == ["C=C", "C=O"]
    assert out["results"][3]["ok"] is False and out["results"][3]["error_code"] == "INVALID_BATCH_ITEM"
    rc, missing = _run(capsys, "verify-chem", "--batch", tmp_path / "missing.json")
    assert rc == 1 and missing["error_code"] == "BATCH_NOT_FOUND"
    bad_json = tmp_path / "bad.json"; bad_json.write_text("{not json", encoding="utf-8")
    rc, malformed = _run(capsys, "verify-chem", "--batch", bad_json)
    assert rc == 1 and malformed["error_code"] == "INVALID_BATCH_JSON"

    hrms_file = _write_json(tmp_path, "hrms.json", [
        {"id": "t1-01", "smiles": W2023_T1_01, "observed_mz": 308.1640, "adduct": "[M+Na]+", "observed_formula": "C14H27NO3SiNa"},
        {"id": "w440", "smiles": W440_3OI, "observed_mz": 359.1964, "adduct": "[M+H]+", "observed_formula": "C22H27O4N2"},
        {"id": "bad_mz", "smiles": "CCO", "observed_mz": 0},
        {"id": "bad_smiles", "smiles": "not_a_smiles", "observed_mz": 46.0419},
        {"id": "blank_adduct", "smiles": "CCO", "observed_mz": 47.0491, "adduct": ""},
    ])
    rc, batch = _run(capsys, "check-hrms", "--batch", hrms_file)
    assert rc == 0 and batch["batch"] is True and (batch["total"], batch["succeeded"], batch["failed"]) == (5, 2, 3)
    t1, w440, bad_mz, bad_smiles, blank_adduct = batch["results"]
    assert t1["ok"] and t1["data"]["status"] == "MATCH" and t1["data"]["charge"] == 1 and t1["data"]["electron_correction"] is True
    assert abs(t1["data"]["calc_mz"] - 308.165241) < 1e-5 and abs(t1["data"]["delta_ppm"] - (-4.027)) < 0.05
    assert w440["ok"] and w440["data"]["status"] == "MISMATCH" and w440["data"]["formula_match"] is False
    assert bad_mz["ok"] is False and bad_mz["error_code"] == "BAD_MZ"
    assert bad_smiles["ok"] is False and bad_smiles["error_code"] == "INVALID_SMILES"
    assert blank_adduct["ok"] is False and blank_adduct["error_code"] == "INVALID_ADDUCT"

    rc, legacy = _run(capsys, "check-hrms", "--batch", hrms_file, "--no-electron-correction")
    assert rc == 0 and legacy["results"][0]["data"]["status"] == "MARGINAL_MASS" and legacy["results"][0]["data"]["marginal_mass"] is True and legacy["results"][0]["data"]["electron_correction"] is False
    assert abs(legacy["results"][0]["data"]["calc_mz"] - 308.16579) < 1e-5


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


def test_batch_render_crop_single_open_and_partial_failures(capsys, monkeypatch, tmp_path):
    import pymupdf

    pdf = tmp_path / "two-pages.pdf"
    doc = pymupdf.open()
    doc.new_page(width=200, height=100).draw_rect(pymupdf.Rect(20, 10, 80, 50), fill=(1, 0, 0))
    doc.new_page(width=200, height=100).draw_rect(pymupdf.Rect(10, 10, 90, 70), fill=(0, 1, 0))
    doc.save(str(pdf)); doc.close()
    opened = []
    real_open = pymupdf.open

    def counting_open(*args, **kwargs):
        opened.append(str(args[0] if args else kwargs.get("filename")))
        return real_open(*args, **kwargs)

    monkeypatch.setattr(pymupdf, "open", counting_open)
    batch = _write_json(tmp_path, "render.json", [
        {"id": "crop1", "pdf": str(pdf), "page": 1, "bbox": "20,10,80,50", "zoom": 2, "out": str(tmp_path / "c1.png")},
        {"id": "full", "pdf": str(pdf), "page": 2, "zoom": 1.5, "out": str(tmp_path / "full.png")},
        {"id": "bad_page", "pdf": str(pdf), "page": 3, "out": str(tmp_path / "bad-page.png")},
        {"id": "bad_bbox", "pdf": str(pdf), "page": 1, "bbox": [1, 2, 3], "out": str(tmp_path / "bad-bbox.png")},
        {"id": "missing", "pdf": str(tmp_path / "none.pdf"), "page": 1, "out": str(tmp_path / "none.png")},
    ])
    rc, out = _run(capsys, "render-crop", "--batch", batch)
    assert rc == 0 and out["batch"] is True and (out["total"], out["succeeded"], out["failed"]) == (5, 2, 3)
    assert len(opened) == 1 and opened[0] == str(pdf.resolve())
    crop1, full, bad_page, bad_bbox, missing = out["results"]
    assert crop1["ok"] and crop1["data"]["width"] == 140 and crop1["data"]["height"] == 100
    assert crop1["data"]["bbox"] == [20.0, 10.0, 80.0, 50.0] and Path(crop1["data"]["crop_path"]).is_file()
    assert full["ok"] and full["data"]["width"] == 300 and full["data"]["height"] == 150
    assert full["data"]["bbox"] == [0.0, 0.0, 200.0, 100.0] and Path(full["data"]["crop_path"]).is_file()
    assert bad_page["ok"] is False and bad_page["error_code"] == "BAD_PAGE"
    assert bad_bbox["ok"] is False and bad_bbox["error_code"] == "BAD_BBOX"
    assert missing["ok"] is False and missing["error_code"] == "PDF_NOT_FOUND"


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


def test_batch_ocsr_cache_reuse_and_failure_isolation(capsys, monkeypatch, tmp_path):
    cache_db = tmp_path / "ocsr_batch.sqlite3"
    images = []
    for i, color in enumerate([(255, 0, 0), (0, 255, 0), (0, 0, 255)]):
        img = tmp_path / f"img{i}.png"; Image.new("RGB", (20 + i, 15 + i), color).save(img); images.append(img)
    calls = []

    def fake_status():
        return {"available": True, "weights_digest": "weights-1", "model_version": "model-1"}

    def fake_scheme(scheme, page_meta=None):
        calls.append(scheme["image_path"])
        if scheme["image_path"].endswith("img1.png"):
            raise RuntimeError("inference boom")
        return {"objects": [{"smiles": "CCO", "esmiles": "CCO<sep>", "abbreviations": [], "bbox": [1, 2, 3, 4], "confidence": 0.9}],
                "warnings": []}

    monkeypatch.setattr(tool_cli.vm, "provider_status", fake_status)
    monkeypatch.setattr(tool_cli.vm, "recognize_scheme", fake_scheme)
    batch = _write_json(tmp_path, "ocsr.json", {"items": [
        {"id": "a", "image": str(images[0])},
        {"id": "b", "image": str(images[1])},
        {"id": "c", "image": str(images[2])},
        {"id": "missing", "image": str(tmp_path / "missing.png")},
    ]})
    rc, first = _run(capsys, "ocsr", "--batch", batch, "--cache-db", cache_db)
    assert rc == 0 and first["batch"] is True and (first["total"], first["succeeded"], first["failed"]) == (4, 2, 2)
    assert len(calls) == 3
    a, b, c, missing = first["results"]
    assert a["ok"] and a["data"]["cache_hit"] is False and a["data"]["objects"][0]["smiles"] == "CCO"
    assert b["ok"] is False and b["error_code"] == "OCSR_FAILED" and "inference boom" in b["message"]
    assert c["ok"] and c["data"]["cache_hit"] is False and c["data"]["crop_sha256"] == sha256_file(images[2])
    assert missing["ok"] is False and missing["error_code"] == "IMAGE_NOT_FOUND"

    rc, second = _run(capsys, "ocsr", "--batch", batch, "--cache-db", cache_db)
    assert rc == 0 and (second["total"], second["succeeded"], second["failed"]) == (4, 2, 2)
    assert len(calls) == 4 and calls[-1].endswith("img1.png")  # failed b retried; cached a/c untouched
    a2, b2, c2, _ = second["results"]
    assert a2["data"]["cache_hit"] is True and c2["data"]["cache_hit"] is True and b2["ok"] is False

    monkeypatch.setattr(tool_cli.vm, "provider_status", lambda: {"available": True, "weights_digest": "weights-2", "model_version": "model-1"})
    rc, third = _run(capsys, "ocsr", "--batch", batch, "--cache-db", cache_db)
    assert rc == 0 and third["results"][0]["data"]["cache_hit"] is False and third["results"][2]["data"]["cache_hit"] is False
    assert len(calls) == 7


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
    monkeypatch.setattr(tool_impl, "SCRATCH", tmp_path / "scratch")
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


def test_batch_save_candidate_isolates_bad_items_and_is_idempotent(capsys, tmp_path):
    db = tmp_path / "batch.sqlite3"
    ok_a = _unit(reaction_id="RXN-A", hrms_status="MATCH", status="accepted")
    ok_b = _unit(reaction_id="RXN-B", hrms_status="MISMATCH", status="accepted")
    bad_product = _unit(reaction_id="RXN-BAD", product_smiles="C1CC")
    bad_evidence = _unit(reaction_id="RXN-NOEV", evidence_refs=[{"doc_id": "W2007448868-main", "quote": "missing page"}])
    bad_confidence = _unit(reaction_id="RXN-CONF", confidence="not-a-number")
    batch = _write_json(tmp_path, "save-batch.json", [ok_a, bad_product, ok_b, bad_evidence, bad_confidence, 42])
    rc, out = _run(capsys, "save-candidate", "--db", db, "--batch", batch)
    assert rc == 0 and out["batch"] is True and (out["total"], out["succeeded"], out["failed"]) == (6, 2, 4)
    a, bad, b, evidence, confidence, scalar = out["results"]
    assert a["ok"] and a["id"] == "RXN-A" and a["data"]["created"] is True and a["data"]["status"] == "accepted"
    assert bad["ok"] is False and bad["error_code"] == "INVALID_SMILES"
    assert b["ok"] and b["data"]["created"] is True and b["data"]["status"] == "needs_review" and b["data"]["hrms_status"] == "MISMATCH"
    assert evidence["ok"] is False and evidence["error_code"] == "EVIDENCE_REQUIRED"
    assert confidence["ok"] is False and confidence["error_code"] == "INVALID_CANDIDATE"
    assert scalar["ok"] is False and scalar["error_code"] == "INVALID_INPUT_JSON"
    conn = sqlite3.connect(str(db)); conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("SELECT reaction_id,status,hrms_status,warnings_json FROM structure_candidates ORDER BY reaction_id").fetchall()
        assert [r["reaction_id"] for r in rows] == ["RXN-A", "RXN-B"]
        assert rows[0]["status"] == "accepted" and rows[1]["status"] == "needs_review"
        assert "HRMS_MISMATCH_LOCKED_NEEDS_REVIEW" in json.loads(rows[1]["warnings_json"])
    finally:
        conn.close()

    rc, again = _run(capsys, "save-candidate", "--db", db, "--batch", batch)
    assert rc == 0 and (again["total"], again["succeeded"], again["failed"]) == (6, 2, 4)
    assert again["results"][0]["data"]["created"] is False and again["results"][2]["data"]["created"] is False
    conn = sqlite3.connect(str(db))
    try:
        assert conn.execute("SELECT COUNT(*) FROM structure_candidates").fetchone()[0] == 2
    finally:
        conn.close()

    # A batch whose every item is invalid must never create the database file.
    all_bad_db = tmp_path / "all-bad.sqlite3"
    bad_batch = _write_json(tmp_path, "all-bad.json", {"items": [bad_product, bad_evidence, bad_confidence]})
    rc, bad_out = _run(capsys, "save-candidate", "--db", all_bad_db, "--batch", bad_batch)
    assert rc == 0 and bad_out["batch"] is True and (bad_out["total"], bad_out["succeeded"], bad_out["failed"]) == (3, 0, 3)
    assert not all_bad_db.exists()


def test_save_candidate_refuses_production_database(capsys, tmp_path):
    before = sha256_file(tool_cli.PROD_DB)
    src = _write_unit(tmp_path, "unit.json", _unit())
    rc, out = _run(capsys, "save-candidate", "--db", tool_cli.PROD_DB, "--input", src)
    assert rc == 1 and out["error_code"] == "PRODUCTION_DB_FORBIDDEN" and "production" in out["message"].lower()
    assert sha256_file(tool_cli.PROD_DB) == before
    # Same protection for a non-normalised alias path.
    alias = tool_cli.PROD_DB.parent / ".." / "reactions" / "chemex.sqlite3"
    rc, out2 = _run(capsys, "save-candidate", "--db", alias, "--input", src)
    assert rc == 1 and out2["error_code"] == "PRODUCTION_DB_FORBIDDEN" and sha256_file(tool_cli.PROD_DB) == before
    rc, backup = _run(capsys, "save-candidate", "--db", tool_cli.PROD_DB.parent / "backups" / "x.sqlite3", "--input", src)
    assert rc == 1 and backup["error_code"] == "PRODUCTION_DB_FORBIDDEN" and sha256_file(tool_cli.PROD_DB) == before
    rc, inspect_block = _run(capsys, "inspect-pdf", "--pdf", tmp_path / "x.pdf", "--cache-dir", tool_cli.PROD_DB.parent)
    assert rc == 1 and inspect_block["error_code"] == "PRODUCTION_DIR_FORBIDDEN"
    img = tmp_path / "guard.png"; Image.new("RGB", (10, 10)).save(img)
    rc, ocsr_block = _run(capsys, "ocsr", "--image", img, "--cache-db", tool_cli.PROD_DB)
    assert rc == 1 and ocsr_block["error_code"] == "PRODUCTION_DB_FORBIDDEN" and sha256_file(tool_cli.PROD_DB) == before
    rc, opsin_block = _run(capsys, "opsin", "--name", "ethanol", "--cache-db", tool_cli.PROD_DB)
    assert rc == 1 and opsin_block["error_code"] == "PRODUCTION_DB_FORBIDDEN" and sha256_file(tool_cli.PROD_DB) == before
    # Batch mode applies the same protection before opening the batch file or DB.
    batch = _write_json(tmp_path, "prod-batch.json", [{"reaction_id": "RXN-PROD", "product_smiles": "CCO",
                                                       "evidence_refs": [{"doc_id": "doc", "page": 1}], "status": "candidate"}])
    rc, prod_batch = _run(capsys, "save-candidate", "--db", tool_cli.PROD_DB, "--batch", batch)
    assert rc == 1 and prod_batch["error_code"] == "PRODUCTION_DB_FORBIDDEN" and sha256_file(tool_cli.PROD_DB) == before
    rc, alias_batch = _run(capsys, "save-candidate", "--db", alias, "--batch", tmp_path / "does-not-exist.json")
    assert rc == 1 and alias_batch["error_code"] == "PRODUCTION_DB_FORBIDDEN" and sha256_file(tool_cli.PROD_DB) == before


def test_opsin_wrapper_maps_statuses_cache_hit_and_timeout(capsys, monkeypatch, tmp_path):
    from chemex import tool_cache as agent_tools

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


def test_batch_opsin_single_jvm_cache_and_timeout_fallback(capsys, monkeypatch, tmp_path):
    from chemex import tool_cache as agent_tools

    calls = []

    def fake_runtime():
        return "java", Path("opsin-cli.jar"), "jar-sha"

    def fake_run(cmd, capture_output=True, timeout=None, creationflags=0, **kwargs):
        names = Path(cmd[-1]).read_text(encoding="utf-8").splitlines()
        calls.append(tuple(names))
        if len(names) > 1 and any(n.startswith("batch-timeout") for n in names):
            raise subprocess.TimeoutExpired(cmd, timeout or 1)
        if len(names) > 1 and any(n.startswith("batch-error") for n in names):
            return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=b"batch failed")
        if len(names) == 1:
            if names[0].endswith("unknown"):
                return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=(names[0] + " is unparsable\r\n").encode())
            return subprocess.CompletedProcess(cmd, 0, stdout=b"C(C)O\r\n", stderr=b"")
        out_lines, err_lines = [], []
        for name in names:
            if name == "(+)-Brefeldin A":
                out_lines.append(""); err_lines.append(name + " is unparsable")
            else:
                out_lines.append("C(C)O" if name == "ethanol" else "C1=CC=CC=C1")
        stdout = ("\r\n".join(out_lines) + "\r\n").encode()
        stderr = ("\r\n".join(err_lines)).encode()
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr=stderr)

    monkeypatch.setattr(agent_tools, "_opsin_runtime", fake_runtime)
    monkeypatch.setattr(tool_cli.subprocess, "run", fake_run)
    cache_db = tmp_path / "opsin-batch.sqlite3"
    batch = _write_json(tmp_path, "opsin.json", [
        {"id": "eth", "name": "ethanol"},
        {"id": "bref", "name": "(+)-Brefeldin A"},
        {"id": "benz", "name": "benzene"},
    ])
    rc, first = _run(capsys, "opsin", "--batch", batch, "--cache-db", cache_db)
    assert rc == 0 and first["batch"] is True and (first["total"], first["succeeded"], first["failed"]) == (3, 3, 0)
    assert calls == [("ethanol", "(+)-Brefeldin A", "benzene")]
    eth, bref, benz = first["results"]
    assert eth["data"]["status"] == "OK" and eth["data"]["smiles"] == "CCO" and eth["data"]["cache_hit"] is False
    assert bref["data"]["status"] == "NOT_FOUND" and bref["data"]["smiles"] is None and "unparsable" in bref["data"]["message"]
    assert benz["data"]["status"] == "OK" and benz["data"]["smiles"] == "c1ccccc1"

    rc, second = _run(capsys, "opsin", "--batch", batch, "--cache-db", cache_db)
    assert rc == 0 and len(calls) == 1 and second["succeeded"] == 3
    assert all(r["data"]["cache_hit"] is True for r in second["results"])
    assert second["results"][1]["data"]["status"] == "NOT_FOUND"

    # Whole-batch timeout falls back to per-name cached helper; NOT_FOUND stays a normal result.
    fallback_db = tmp_path / "opsin-fallback.sqlite3"
    fallback_batch = _write_json(tmp_path, "opsin-fallback.json", [
        {"id": "ok", "name": "batch-timeout-ok"},
        {"id": "unknown", "name": "batch-timeout-unknown"},
    ])
    rc, fallback = _run(capsys, "opsin", "--batch", fallback_batch, "--cache-db", fallback_db, "--timeout", "0.01")
    assert rc == 0 and fallback["batch"] is True and fallback["succeeded"] == 2 and fallback["failed"] == 0
    assert calls[-3:] == [("batch-timeout-ok", "batch-timeout-unknown"), ("batch-timeout-ok",), ("batch-timeout-unknown",)]
    assert fallback["results"][0]["data"]["status"] == "OK" and fallback["results"][0]["data"]["smiles"] == "CCO"
    assert fallback["results"][1]["data"]["status"] == "NOT_FOUND" and fallback["results"][1]["data"]["cache_hit"] is False

    # A non-zero whole-batch exit also falls back per name instead of failing the batch.
    error_db = tmp_path / "opsin-error.sqlite3"
    error_batch = _write_json(tmp_path, "opsin-error.json", [
        {"id": "err1", "name": "batch-error-ok"}, {"id": "err2", "name": "batch-error-unknown2"},
    ])
    rc, errored = _run(capsys, "opsin", "--batch", error_batch, "--cache-db", error_db)
    assert rc == 0 and errored["succeeded"] == 2 and all(r["data"]["status"] == "OK" for r in errored["results"])
    assert calls[-3:] == [("batch-error-ok", "batch-error-unknown2"), ("batch-error-ok",), ("batch-error-unknown2",)]

    # Cached rows remain readable even when Java is unavailable; no JVM is launched.
    before_java_missing = len(calls)
    monkeypatch.setattr(agent_tools, "_opsin_runtime", lambda: (_ for _ in ()).throw(FileNotFoundError("java missing")))
    monkeypatch.setattr(tool_impl, "_opsin_cache_identity", lambda: (Path("opsin-cli.jar"), "jar-sha"))
    rc, cached = _run(capsys, "opsin", "--batch", batch, "--cache-db", cache_db)
    assert rc == 0 and cached["succeeded"] == 3 and len(calls) == before_java_missing
    assert all(r["data"]["cache_hit"] is True for r in cached["results"])
    assert cached["results"][1]["data"]["status"] == "NOT_FOUND"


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


W200_CORE = "C(n2nnc3ccccc32)n2nnc3ccccc32"
W200_ISOXAZOLINE_TEMPLATE = "C1CC(C(n2nnc3ccccc32)n2nnc3ccccc32)=NO1"
W200_12E_GRAFT_TEMPLATE = "[*:1]C1([*:2])CC(C(n2nnc3ccccc32)n2nnc3ccccc32)=NO1"
W200_12F_GRAFT_TEMPLATE = "[*:1]C1([*:1])CC(C(n2nnc3ccccc32)n2nnc3ccccc32)=NO1"
W200_12A_EXPANDED = "CC(=O)OCC1CC(C(n2nnc3ccccc32)n2nnc3ccccc32)=NO1"
W200_12E_EXPANDED = "c1ccc(C2(c3ccccc3)CC(C(n3nnc4ccccc43)n3nnc4ccccc43)=NO2)cc1"
W200_12F_EXPANDED = "c1ccc2c(c1)nnn2C(C1=NOC2(CCCCC2)C1)n1nnc2ccccc21"
W200_12G_OPSIN_SMILES = "c1ccc(-c2cc(C(n3nnc4ccccc43)n3nnc4ccccc43)no2)cc1"


def _centered_xy(mol):
    conf = mol.GetConformer()
    xy = [(conf.GetAtomPosition(i).x, conf.GetAtomPosition(i).y) for i in range(mol.GetNumAtoms())]
    cx = sum(p[0] for p in xy) / len(xy); cy = sum(p[1] for p in xy) / len(xy)
    return [(x - cx, y - cy) for x, y in xy]


def test_w200_12e_numbered_template_graft_and_hrms_match(capsys):
    rc, out = _run(capsys, "verify-chem", "--smiles", W200_12E_GRAFT_TEMPLATE,
                   "--abbrev", "1=*c1ccccc1", "--abbrev", "2=*c1ccccc1")
    assert rc == 0 and out["valid"] is True and out["has_dummy"] is False
    assert out["abbreviations_applied"] == 2 and out["formula"] == "C28H21N7O"
    assert out["canonical_smiles"] == W200_12E_EXPANDED
    # A plain fragment SMILES (no explicit dummy) is also accepted for an exact numbered site.
    rc, plain = _run(capsys, "verify-chem", "--smiles", W200_12E_GRAFT_TEMPLATE,
                     "--abbrev", "1=c1ccccc1", "--abbrev", "2=c1ccccc1")
    assert rc == 0 and plain["canonical_smiles"] == out["canonical_smiles"]
    assert plain["formula"] == "C28H21N7O" and plain["abbreviations_applied"] == 2
    rc, hr = _run(capsys, "check-hrms", "--smiles", out["canonical_smiles"], "--observed-mz", "494.170",
                  "--adduct", "[M+Na]+", "--observed-formula", "C28H21N7O")
    assert rc == 0 and hr["status"] == "MATCH" and hr["calc_formula"] == "C28H21N7NaO"
    assert hr["mass_match"] is True and hr["formula_match"] is True and abs(hr["delta_ppm"]) < 0.5


def test_w200_12f_divalent_spiro_graft_and_hrms_match(capsys):
    rc, out = _run(capsys, "verify-chem", "--smiles", W200_12F_GRAFT_TEMPLATE, "--abbrev", "1=*CCCCC*")
    assert rc == 0 and out["valid"] is True and out["has_dummy"] is False
    assert out["formula"] == "C21H21N7O" and out["abbreviations_applied"] == 2
    assert out["canonical_smiles"] == W200_12F_EXPANDED
    assert "C1=NOC2(CCCCC2)C1" in out["canonical_smiles"]
    # The explicit paired-site spelling 1,2=... is the same deterministic spiro graft.
    rc, paired = _run(capsys, "verify-chem", "--smiles", W200_12E_GRAFT_TEMPLATE, "--abbrev", "1,2=*CCCCC*")
    assert rc == 0 and paired["formula"] == "C21H21N7O"
    assert paired["canonical_smiles"] == out["canonical_smiles"]
    rc, hr = _run(capsys, "check-hrms", "--smiles", out["canonical_smiles"], "--observed-mz", "410.170",
                  "--adduct", "[M+Na]+", "--observed-formula", "C21H21N7O")
    assert rc == 0 and hr["status"] == "MATCH" and hr["calc_formula"] == "C21H21N7NaO"
    assert hr["mass_match"] is True and hr["formula_match"] is True and abs(hr["delta_ppm"]) < 0.5


def test_w200_12g_opsin_name_verify_and_hrms_match(capsys, monkeypatch, tmp_path):
    from chemex import tool_cache as agent_tools

    name = "3-[Bis(benzotriazol-1-yl)methyl]-5-phenylisoxazole"

    def fake_opsin(raw_name, *, cache_path, timeout_s=5.0, **kwargs):
        assert raw_name == name
        return {"status": "OK", "smiles": W200_12G_OPSIN_SMILES, "canonical_smiles": W200_12G_OPSIN_SMILES,
                "formula": "C22H15N7O", "cached": False}

    monkeypatch.setattr(agent_tools, "opsin_single_cached", fake_opsin)
    rc, opsin = _run(capsys, "opsin", "--name", name, "--cache-db", tmp_path / "opsin.sqlite3")
    assert rc == 0 and opsin["status"] == "OK" and opsin["formula"] == "C22H15N7O"
    rc, out = _run(capsys, "verify-chem", "--smiles", opsin["smiles"])
    assert rc == 0 and out["valid"] is True and out["has_dummy"] is False
    assert out["formula"] == "C22H15N7O" and out["canonical_smiles"] == W200_12G_OPSIN_SMILES
    rc, hr = _run(capsys, "check-hrms", "--smiles", out["canonical_smiles"], "--observed-mz", "416.124",
                  "--adduct", "[M+Na]+", "--observed-formula", "C22H15N7O")
    assert rc == 0 and hr["status"] == "MATCH" and hr["calc_formula"] == "C22H15N7NaO"
    assert hr["mass_match"] is True and hr["formula_match"] is True and abs(hr["delta_ppm"]) < 2.5


def test_render_mol_coordinate_preprocessing_alignment_and_transforms(capsys, tmp_path):
    from rdkit.Chem import rdDepictor

    rdDepictor.SetPreferCoordGen(True)
    m0, mb0, can0, aligned0 = tool_cli._prepare_render_mol("CCO", None, 0, False, False)
    m90, mb90, _, _ = tool_cli._prepare_render_mol("CCO", None, 90, False, False)
    mfx, _, _, _ = tool_cli._prepare_render_mol("CCO", None, 0, True, False)
    a = _centered_xy(m0); b = _centered_xy(m90); f = _centered_xy(mfx)
    assert aligned0 is False and can0 == "CCO" and "V2000" in mb0 and mb0 != mb90
    for i in range(len(a)):
        assert abs(b[i][0] + a[i][1]) < 1e-5 and abs(b[i][1] - a[i][0]) < 1e-5
        assert abs(f[i][0] + a[i][0]) < 1e-5 and abs(f[i][1] - a[i][1]) < 1e-5

    tpl = tool_cli._load_align_template(W200_ISOXAZOLINE_TEMPLATE)
    assert len(tpl.GetConformer().GetPositions()) == 24
    shared = {}
    for name, smi in (("12a", W200_12A_EXPANDED), ("12e", W200_12E_EXPANDED), ("12f", W200_12F_EXPANDED)):
        mol, mb, can, aligned = tool_cli._prepare_render_mol(smi, W200_ISOXAZOLINE_TEMPLATE, 0, False, False)
        assert aligned is True and can == smi and "V2000" in mb
        match = mol.GetSubstructMatch(tpl)
        assert len(match) == 24
        conf = mol.GetConformer(); tconf = tpl.GetConformer()
        for ti, ci in enumerate(match):
            assert abs(conf.GetAtomPosition(ci).x - tconf.GetAtomPosition(ti).x) < 0.02
            assert abs(conf.GetAtomPosition(ci).y - tconf.GetAtomPosition(ti).y) < 0.02
        shared[name] = [(conf.GetAtomPosition(ci).x, conf.GetAtomPosition(ci).y) for ci in match]
    for name in ("12e", "12f"):
        assert max(abs(shared["12a"][i][k] - shared[name][i][k]) for i in range(24) for k in (0, 1)) < 0.02

    # --flip-x applies to the reference coordinates before matching; all three stay on one view.
    flipped = {}
    for name, smi in (("12a", W200_12A_EXPANDED), ("12e", W200_12E_EXPANDED), ("12f", W200_12F_EXPANDED)):
        mol, _, _, aligned = tool_cli._prepare_render_mol(smi, W200_ISOXAZOLINE_TEMPLATE, 0, True, False)
        assert aligned is True
        match = mol.GetSubstructMatch(tpl)
        flipped[name] = [(mol.GetConformer().GetAtomPosition(ci).x, mol.GetConformer().GetAtomPosition(ci).y) for ci in match]
    for name in ("12e", "12f"):
        assert max(abs(flipped["12a"][i][k] - flipped[name][i][k]) for i in range(24) for k in (0, 1)) < 0.02
    mol_rot, _, _, aligned_rot = tool_cli._prepare_render_mol(W200_12E_EXPANDED, W200_ISOXAZOLINE_TEMPLATE, 90, False, False)
    assert aligned_rot is True
    mrot = mol_rot.GetSubstructMatch(tpl)
    for ti, ci in enumerate(mrot):
        # The template was rotated about its centroid (add the template centroid back).
        tc = tpl.GetConformer(); cx = sum(tc.GetAtomPosition(i).x for i in range(24)) / 24; cy = sum(tc.GetAtomPosition(i).y for i in range(24)) / 24
        ox, oy = _centered_xy(tpl)[ti]
        assert abs(mol_rot.GetConformer().GetAtomPosition(ci).x - (cx - oy)) < 0.02
        assert abs(mol_rot.GetConformer().GetAtomPosition(ci).y - (cy + ox)) < 0.02

    # Template from a V2000 molfile path, plus the explicit RDKit renderer path.
    tpl_file = tmp_path / "isoxazoline_core.mol"
    tpl_file.write_text(Chem.MolToMolBlock(tpl), encoding="utf-8")
    out = tmp_path / "aligned.png"
    rc, res = _run(capsys, "render-mol", "--smiles", W200_12E_EXPANDED, "--out", out,
                   "--renderer", "rdkit", "--align-template", str(tpl_file))
    assert rc == 0 and res["renderer"] == "rdkit" and res["aligned"] is True and res["compared"] is False
    assert res["out_path"] == str(out.resolve()) and res["canonical_smiles"] == W200_12E_EXPANDED
    assert res["width"] == Image.open(out).width and res["height"] == Image.open(out).height
    assert res["sha256"] == sha256_file(out)

    rc, bad = _run(capsys, "render-mol", "--smiles", W200_12E_EXPANDED, "--out", tmp_path / "mismatch.png",
                   "--renderer", "rdkit", "--align-template", "c1ccc2ccccc2c1")
    assert rc == 1 and bad["error_code"] == "TEMPLATE_MISMATCH"
    rc, invalid = _run(capsys, "render-mol", "--smiles", "not_a_smiles", "--out", tmp_path / "invalid.png", "--renderer", "rdkit")
    assert rc == 1 and invalid["error_code"] == "INVALID_SMILES"


def test_render_mol_compare_crop_batch_and_rdkit_view(capsys, tmp_path):
    from PIL import ImageDraw

    orig = tmp_path / "orig.png"
    canvas = Image.new("RGB", (220, 140), "white"); draw = ImageDraw.Draw(canvas)
    draw.rectangle([30, 20, 150, 110], outline=(0, 0, 0), width=3); draw.text((40, 50), "Bt", fill=(0, 0, 0)); canvas.save(orig)

    out = tmp_path / "compare.png"
    rc, res = _run(capsys, "render-mol", "--smiles", W200_12A_EXPANDED, "--out", out, "--renderer", "rdkit",
                   "--compare-crop", orig, "--label", "W200 12a")
    assert rc == 0 and res["compared"] is True and res["aligned"] is False and res["renderer"] == "rdkit"
    assert res["out_path"] == str(out.resolve()) and res["sha256"] == sha256_file(out)
    with Image.open(out) as im:
        assert im.mode == "RGB" and im.size == (res["width"], res["height"])
        assert im.height > 140 and im.width > 220
        assert im.getpixel((0, 0)) == (255, 255, 255)
        assert im.crop((0, 0, im.width, 30)).convert("L").getextrema()[0] < 100  # header text was drawn

    batch = _write_json(tmp_path, "render_batch.json", {"items": [
        {"id": "a", "smiles": "CCO", "out": str(tmp_path / "a.png"), "label": "a"},
        {"id": "bad", "smiles": "not_a_smiles", "out": str(tmp_path / "bad.png")},
        {"id": "b", "smiles": "c1ccccc1", "out": str(tmp_path / "b.png"), "compare_crop": str(orig)},
    ]})
    rc, outb = _run(capsys, "render-mol", "--batch", batch, "--renderer", "rdkit")
    assert rc == 0 and outb["batch"] is True and (outb["total"], outb["succeeded"], outb["failed"]) == (3, 2, 1)
    assert outb["results"][0]["ok"] is True and outb["results"][0]["data"]["renderer"] == "rdkit"
    assert outb["results"][1]["ok"] is False and outb["results"][1]["error_code"] == "INVALID_SMILES"
    assert outb["results"][2]["ok"] is True and outb["results"][2]["data"]["compared"] is True
    assert Path(outb["results"][0]["data"]["out_path"]).is_file() and Path(outb["results"][2]["data"]["out_path"]).is_file()


def test_render_mol_batch_ketcher_uses_one_session_and_fails_loudly(capsys, monkeypatch, tmp_path):
    import io

    tiny = Image.new("RGB", (120, 90), "white")
    tiny.putpixel((10, 10), (0, 0, 0)); tiny.putpixel((60, 45), (0, 0, 0))
    buf = io.BytesIO(); tiny.save(buf, format="PNG"); png = buf.getvalue()

    calls = {"start": 0, "render": 0, "close": 0}

    class FakeSession:
        def __init__(self, ketcher_dir): self.ketcher_dir = ketcher_dir
        def start(self): calls["start"] += 1
        def render(self, molblock): calls["render"] += 1; return png
        def close(self): calls["close"] += 1

    original_session = tool_cli._KetcherSession
    monkeypatch.setattr(render, "_KetcherSession", FakeSession)
    batch = _write_json(tmp_path, "kbatch.json", {"items": [
        {"id": "a", "smiles": "CCO", "out": str(tmp_path / "a.png")},
        {"id": "b", "smiles": "c1ccccc1", "out": str(tmp_path / "b.png"), "label": "b"},
    ]})
    rc, out = _run(capsys, "render-mol", "--batch", batch)
    assert rc == 0 and out["succeeded"] == 2 and out["failed"] == 0
    assert calls == {"start": 1, "render": 2, "close": 1}
    assert all(r["data"]["renderer"] == "ketcher" for r in out["results"])

    monkeypatch.setattr(render, "_KetcherSession", original_session)
    original_rdkit_png = tool_cli._rdkit_png
    monkeypatch.setattr(render, "_find_browser", lambda: None)
    monkeypatch.setattr(render, "_rdkit_png", lambda mol: (_ for _ in ()).throw(AssertionError("RDKit fallback forbidden")))
    rc, strict = _run(capsys, "render-mol", "--smiles", "CCO", "--out", tmp_path / "no_fallback.png")
    assert rc == 1 and strict["error_code"] == "KETCHER_RENDER_UNAVAILABLE" and strict["message"]
    assert not (tmp_path / "no_fallback.png").exists()
    rc, missing = _run(capsys, "render-mol", "--smiles", "CCO", "--out", tmp_path / "no_assets.png",
                       "--ketcher-dir", tmp_path / "missing_ketcher")
    assert rc == 1 and missing["error_code"] == "KETCHER_RENDER_UNAVAILABLE"
    monkeypatch.setattr(render, "_rdkit_png", original_rdkit_png)
    rc, explicit = _run(capsys, "render-mol", "--smiles", "CCO", "--out", tmp_path / "explicit_rdkit.png", "--renderer", "rdkit")
    assert rc == 0 and explicit["renderer"] == "rdkit"


def test_render_mol_refuses_production_out(capsys, tmp_path):
    prod_out = tool_cli.PROD_DB.parent / "p3_2_render_should_not_exist.png"
    rc, out = _run(capsys, "render-mol", "--smiles", "CCO", "--out", prod_out, "--renderer", "rdkit")
    assert rc == 1 and out["error_code"] == "PRODUCTION_DIR_FORBIDDEN"
    assert not prod_out.exists()
    batch = _write_json(tmp_path, "prod_batch.json", [{"id": "p", "smiles": "CCO", "out": str(prod_out), "renderer": "rdkit"}])
    rc, bao = _run(capsys, "render-mol", "--batch", batch)
    assert rc == 0 and bao["failed"] == 1 and bao["results"][0]["error_code"] == "PRODUCTION_DIR_FORBIDDEN"
    assert not prod_out.exists()


def test_render_mol_real_ketcher_batch_uses_single_browser(capsys, monkeypatch, tmp_path):
    import socket
    with socket.socket() as listener, socket.socket() as client:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        if client.connect_ex(listener.getsockname()) == 10013:
            pytest.skip("Windows blocks loopback connections to Chrome (WSAEACCES 10013)")
    if not (tool_cli.DEFAULT_KETCHER_DIR / "assets").is_dir() or tool_cli._find_browser() is None:
        pytest.skip("local Ketcher assets or a headless Chrome/Edge browser are unavailable")
    starts = []
    original = tool_cli._KetcherSession.start
    def counted(self):
        starts.append(1); return original(self)
    monkeypatch.setattr(tool_cli._KetcherSession, "start", counted)
    batch = _write_json(tmp_path, "real_ketcher_batch.json", {"items": [
        {"id": "12e", "smiles": W200_12E_EXPANDED, "out": str(tmp_path / "12e.png"), "renderer": "ketcher",
         "align_template": W200_ISOXAZOLINE_TEMPLATE, "flip_x": True},
        {"id": "12f", "smiles": W200_12F_EXPANDED, "out": str(tmp_path / "12f.png"), "renderer": "ketcher",
         "align_template": W200_ISOXAZOLINE_TEMPLATE, "flip_x": True},
    ]})
    rc, out = _run(capsys, "render-mol", "--batch", batch)
    assert rc == 0 and out["succeeded"] == 2 and out["failed"] == 0
    assert len(starts) == 1
    for r in out["results"]:
        d = r["data"]; assert d["renderer"] == "ketcher" and d["aligned"] is True and d["compared"] is False
        assert d["width"] > 100 and d["height"] > 100 and Path(d["out_path"]).is_file()
        assert d["sha256"] == sha256_file(d["out_path"])


def test_all_batch_contracts(tmp_path, capsys, monkeypatch):
    import argparse
    from chemex.engine import commands

    dispatch = next(a for a in commands._build_parser()._actions if isinstance(a, argparse._SubParsersAction))
    assert len(dispatch.choices) == 15 and "analyze-reaction" in dispatch.choices
    for parser in dispatch.choices.values():
        assert "--batch" in parser._option_string_actions
    batch = _write_json(tmp_path, "batch.json", {"items": [{"query": "Boc"}]})
    rc, result = _run(capsys, "abbrev-library", "--batch", batch)
    assert rc == 0 and result["succeeded"] == 1
    monkeypatch.setattr(commands, "_cmd_inspect", lambda args: {"file": args.pdf})
    batch = _write_json(tmp_path, "pdfs.json", [{"pdf": "paper.pdf"}])
    rc, result = _run(capsys, "inspect-pdf", "--batch", batch)
    assert rc == 0 and result["results"][0]["data"]["file"] == "paper.pdf"

    batch = _write_json(tmp_path, "rxns.json", [
        {"reaction": "C=CC=C.C=C>>C1=CCCCC1"},
        {"reactants": ["CC"], "products": ["C=C"]},
        {"reaction": "invalid"},
    ])
    rc, result = _run(capsys, "analyze-reaction", "--batch", batch)
    assert rc == 0 and result["succeeded"] == 2 and result["failed"] == 1
    data = result["results"][0]["data"]
    assert data["mapping_source"] == "rdkit_mcs" and data["formed_ring_sizes"] == [6]
