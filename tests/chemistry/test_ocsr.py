"""Tests for ocsr.py: provider gating, dry-run marshalling and crop helper."""

from __future__ import annotations

import hashlib

import pytest

import ocsr
from _common import ChemDataError


def test_dry_run_payload_and_provider_not_configured(png_image, monkeypatch) -> None:
    monkeypatch.delenv("CHEMDATA_OCSR_ENDPOINT", raising=False)
    monkeypatch.delenv("CHEMDATA_OCSR_KEY", raising=False)

    dry = ocsr.detect(str(png_image), dry_run=True)
    assert dry["dryRun"] is True
    assert dry["configured"] is False
    assert dry["molecules"] == []
    assert dry["response"] is None
    assert dry["provider"] == "uniparser"
    assert dry["missingEnv"] == ["CHEMDATA_OCSR_ENDPOINT", "CHEMDATA_OCSR_KEY"]
    assert "provider_not_configured" in dry["warnings"]

    request = dry["request"]
    assert request["provider"] == "uniparser"
    assert request["options"]["output"] == "smiles"
    assert request["image"]["sha256"] == hashlib.sha256(png_image.read_bytes()).hexdigest()
    assert "omitted in dry-run" in request["image"]["base64"]
    assert dry["image"]["size"] == [200, 100]

    with pytest.raises(ChemDataError) as error:
        ocsr.detect(str(png_image))
    assert error.value.code == "provider_not_configured"
    assert "CHEMDATA_OCSR_ENDPOINT" in (error.value.hint or "")
    assert "CHEMDATA_OCSR_KEY" in (error.value.hint or "")
    assert "No network call was made" in (error.value.hint or "")

    with pytest.raises(ChemDataError) as unknown:
        ocsr.get_provider("magic-ocsr")
    assert unknown.value.code == "provider_not_configured"


def test_configured_dry_run_makes_no_network_call(png_image, monkeypatch) -> None:
    monkeypatch.setenv("CHEMDATA_OCSR_ENDPOINT", "https://example.invalid/recognize")
    monkeypatch.setenv("CHEMDATA_OCSR_KEY", "test-key")

    dry = ocsr.detect(str(png_image), dry_run=True)
    assert dry["configured"] is True
    assert dry["missingEnv"] == []
    assert dry["endpoint"] == "https://example.invalid/recognize"
    assert dry["request"]["endpoint"] == "https://example.invalid/recognize"

    # A provider whose transport is guaranteed to fail proves the real call
    # would need credentials; dry-run above did not touch the network.
    config = ocsr.resolve_config(environ={})
    assert config.configured is False
    provider = ocsr.UniParserProvider(config)
    with pytest.raises(ChemDataError):
        provider.detect(
            {
                "path": str(png_image),
                "name": "scheme.png",
                "bytes": 1,
                "sha256": "x",
                "format": "PNG",
                "size": [200, 100],
            }
        )


def test_crop_region_and_batch_dry_run(png_image, image_dir, tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("CHEMDATA_OCSR_ENDPOINT", raising=False)
    monkeypatch.delenv("CHEMDATA_OCSR_KEY", raising=False)

    out = tmp_path / "ocsr_crop.png"
    crop = ocsr.crop_region(str(png_image), "10,10,60,40", str(out))
    assert crop["size"] == [50, 30]
    assert crop["purpose"] == "ocsr_provider_crop"
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

    batch = ocsr.detect_batch(str(image_dir), dry_run=True)
    assert batch["count"] == 2
    assert batch["dryRun"] is True
    assert [entry["imageName"] for entry in batch["results"]] == ["a_scheme.png", "b_scheme.png"]
    assert all(entry["molecules"] == [] for entry in batch["results"])

    with pytest.raises(ChemDataError) as missing_dir:
        ocsr.detect_batch(str(tmp_path / "missing"), dry_run=True)
    assert missing_dir.value.code == "missing_input"

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    (empty_dir / "notes.txt").write_text("no images here", encoding="utf-8")
    with pytest.raises(ChemDataError) as no_images:
        ocsr.detect_batch(str(empty_dir), dry_run=True)
    assert no_images.value.code == "missing_input"
    assert "no structure images" in no_images.value.message

    with pytest.raises(ChemDataError) as bad_suffix:
        ocsr.detect(str(empty_dir / "notes.txt"), dry_run=True)
    assert bad_suffix.value.code == "missing_input"
