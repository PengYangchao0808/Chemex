"""Tests for document.py: PDF text evidence, hashing, cropping, rasterizer honesty."""

from __future__ import annotations

import hashlib

import pytest

import document
from _common import ChemDataError


def test_pages_text_and_inspect_on_real_pdf(text_pdf) -> None:
    pages = document.pages(str(text_pdf))
    assert pages["pages"] == 2
    assert pages["provider"] == "pypdf"
    assert pages["encrypted"] is False
    assert pages["sha256"] == hashlib.sha256(text_pdf.read_bytes()).hexdigest()

    first = document.text(str(text_pdf), 1)
    assert "Yield 92%" in first["text"]
    assert first["charCount"] == len(first["text"])
    assert first["isBlank"] is False
    assert first["provider"] == "pypdf"

    report = document.inspect(str(text_pdf))
    assert report["pages"] == 2
    assert report["metadata"]["Title"] == "Nitrone paper fixture"
    assert report["pageCharCounts"][0] > 0
    assert report["hasEmbeddedText"] is True
    assert report["capabilities"]["pypdf"] is True
    assert any("OCR" in note for note in report["notes"])

    with pytest.raises(ChemDataError) as out_of_range:
        document.text(str(text_pdf), 9)
    assert out_of_range.value.code == "missing_input"
    assert "does not exist" in out_of_range.value.message


def test_search_returns_offsets_and_bbox_free_anchors(text_pdf) -> None:
    insensitive = document.search(str(text_pdf), "yield", case_sensitive=False)
    assert insensitive["matchCount"] == 2
    assert insensitive["truncated"] is False
    for match in insensitive["matches"]:
        assert match["start"] < match["end"]
        assert match["snippet"].lower().find("yield") >= 0
        assert match["anchor"] == {"page": match["page"], "sourcePath": str(text_pdf)}
        assert "bbox" not in match["anchor"]

    sensitive = document.search(str(text_pdf), "yield", case_sensitive=True)
    assert sensitive["matchCount"] == 1
    assert sensitive["matches"][0]["page"] == 2

    limited = document.search(str(text_pdf), "e", max_matches=3)
    assert limited["matchCount"] == 3 and limited["truncated"] is True
    assert "match_limit_reached" in limited["warnings"]

    with pytest.raises(ChemDataError) as empty:
        document.search(str(text_pdf), "  ")
    assert empty.value.code == "missing_input"


def test_render_page_reports_missing_rasterizer(text_pdf, tmp_path) -> None:
    status = document.rasterizer_available()
    if any(status.values()):  # pragma: no cover - only on a machine with pymupdf
        pytest.skip("a rasterizer is installed; the failure path cannot be exercised")
    with pytest.raises(ChemDataError) as error:
        document.render_page(str(text_pdf), 1, str(tmp_path / "page.png"))
    assert error.value.code == "provider_not_configured"
    assert "pymupdf" in (error.value.hint or "")
    assert "OCR" in (error.value.hint or "")
    assert not (tmp_path / "page.png").exists()


def test_crop_sha256_and_input_errors(png_image, tmp_path) -> None:
    out = tmp_path / "crop.png"
    crop = document.crop(str(png_image), "10,10,60,40", str(out))
    assert crop["size"] == [50, 30]
    assert crop["bbox"] == [10, 10, 60, 40]
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert crop["sha256"] == hashlib.sha256(out.read_bytes()).hexdigest()

    with pytest.raises(ChemDataError) as bounds:
        document.crop(str(png_image), "10,10,500,40", str(tmp_path / "bad.png"))
    assert bounds.value.code == "missing_input"
    assert "outside image bounds" in bounds.value.message

    digest = document.sha256(str(png_image))
    assert digest["sha256"] == hashlib.sha256(png_image.read_bytes()).hexdigest()
    assert digest["bytes"] == png_image.stat().st_size

    with pytest.raises(ChemDataError) as missing:
        document.sha256(str(tmp_path / "nope.bin"))
    assert missing.value.code == "missing_input"
