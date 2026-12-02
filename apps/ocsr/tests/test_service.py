"""The two entry paths converge: same pixel region -> same ``input_sha256``."""

from __future__ import annotations

import io
import hashlib

import pytest

from apps.ocsr import StubProvider, recognize_crop, recognize_image
from apps.ocsr.errors import OcsrError
from apps.ocsr.imaging import canonical_png, decode_image
from apps.ocsr.provider import STUB_WARNING


def _png(image, **options) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", **options)
    return buffer.getvalue()


def _validate(candidate: dict, schema: dict) -> None:
    import jsonschema

    jsonschema.validate(instance=candidate, schema=schema)


def test_paste_and_crop_of_the_same_pixels_share_the_digest(quadrant_image, candidate_schema) -> None:
    """The hard requirement: both entry paths hash the same real pixels."""
    # The crop path cuts (100,0)-(200,50) out of the stored crop.
    bbox = [0.5, 0.0, 1.0, 0.5]
    stored_crop_png = _png(quadrant_image)

    # The paste path is what a reviewer's screenshot contains: the very same
    # region, but re-encoded (RGBA here) by the clipboard/browser.
    pasted = quadrant_image.crop((100, 0, 200, 50)).convert("RGBA")
    pasted_png = _png(pasted, compress_level=9)

    from_crop = recognize_crop(
        stored_crop_png, bbox, provider=StubProvider(), source_crop_id="crop-1"
    )
    from_paste = recognize_image(pasted_png, provider=StubProvider())

    assert from_crop.input_sha256 == from_paste.input_sha256
    assert from_crop.structure["molblock_v3000"] == from_paste.structure["molblock_v3000"]
    assert from_crop.structure["canonical_smiles"] == from_paste.structure["canonical_smiles"]
    _validate(from_crop.to_dict(), candidate_schema)
    # the digest is the canonical encoding of exactly those pixels
    assert from_crop.input_sha256 == hashlib.sha256(canonical_png(pasted)).hexdigest()
    assert from_crop.input_sha256 == hashlib.sha256(
        canonical_png(decode_image(stored_crop_png).crop((100, 0, 200, 50)))
    ).hexdigest()


def test_crop_records_the_source_crop_id_and_the_input_kind(quadrant_image, candidate_schema) -> None:
    candidate = recognize_crop(
        _png(quadrant_image), [0.0, 0.0, 0.5, 0.5], provider=StubProvider(), source_crop_id="crop-9"
    )
    payload = candidate.to_dict()
    _validate(payload, candidate_schema)
    assert payload["structure"]["source_crop_id"] == "crop-9"
    assert payload["structure"]["coordinate_origin"] == "ocsr"
    assert "ocsr_input: crop" in payload["warnings"]
    assert payload["warnings"][0] == STUB_WARNING
    assert payload["confidence"] is None
    assert payload["provider"] == "rdkit"
    assert payload["input_sha256"] == candidate.input_sha256


def test_paste_marks_the_missing_crop_id(quadrant_image) -> None:
    candidate = recognize_image(_png(quadrant_image), provider=StubProvider())
    assert candidate.structure["source_crop_id"] is None
    assert any("source_crop_id: null" in warning for warning in candidate.warnings)
    assert "ocsr_input: image" in candidate.warnings


def test_different_regions_get_different_digests(quadrant_image) -> None:
    stored = _png(quadrant_image)
    left = recognize_crop(stored, [0.0, 0.0, 0.5, 0.5], provider=StubProvider())
    right = recognize_crop(stored, [0.5, 0.0, 1.0, 0.5], provider=StubProvider())
    assert left.input_sha256 != right.input_sha256


def test_blank_region_is_a_structured_error(quadrant_image, blank_png) -> None:
    with pytest.raises(OcsrError) as blank:
        recognize_image(blank_png, provider=StubProvider())
    assert blank.value.code == "blank_image"
    assert blank.value.status == 400

    # a box over the white margin of an otherwise drawn crop is blank too
    from PIL import Image, ImageDraw

    canvas = Image.new("RGB", (200, 100), "white")
    ImageDraw.Draw(canvas).rectangle([(0, 0), (99, 99)], fill="red")
    with pytest.raises(OcsrError) as margin:
        recognize_crop(_png(canvas), [0.6, 0.1, 0.95, 0.9], provider=StubProvider())
    assert margin.value.code == "blank_image"


def test_corrupt_image_is_a_structured_error(corrupt_bytes) -> None:
    with pytest.raises(OcsrError) as error:
        recognize_image(corrupt_bytes, provider=StubProvider())
    assert error.value.code == "corrupt_image"
    assert error.value.status == 400


def test_unrecognizable_output_is_not_fabricated(monkeypatch, scheme_png) -> None:
    """A provider that decodes nothing yields ``decode_error``, never a guess."""

    class BrokenProvider:
        name = "broken"

        def predict(self, image_bytes, *, return_confidence=True):
            raise OcsrError("decode_error", "the model produced an unparseable Molfile")

    with pytest.raises(OcsrError) as error:
        recognize_image(scheme_png, provider=BrokenProvider())
    assert error.value.code == "decode_error"
    assert error.value.status == 503


def test_default_provider_falls_back_to_the_stub_with_a_warning(monkeypatch, scheme_png) -> None:
    monkeypatch.delenv("CHEMEX_OCSR_CHECKPOINT", raising=False)
    monkeypatch.delenv("CHEMEX_OCSR_STRICT", raising=False)
    candidate = recognize_image(scheme_png)
    assert candidate.warnings[0] == STUB_WARNING
    assert any(warning.startswith("molscribe_unavailable:") for warning in candidate.warnings)


def test_strict_mode_refuses_to_guess(monkeypatch, scheme_png) -> None:
    monkeypatch.delenv("CHEMEX_OCSR_CHECKPOINT", raising=False)
    monkeypatch.setenv("CHEMEX_OCSR_STRICT", "1")
    with pytest.raises(OcsrError) as error:
        recognize_image(scheme_png)
    assert error.value.code == "model_unavailable"
