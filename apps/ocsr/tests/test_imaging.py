"""Image intake: real-pixel bbox math, canonical hashing and structured failures."""

from __future__ import annotations

import hashlib

import pytest

from apps.ocsr.errors import OcsrError
from apps.ocsr.imaging import (
    canonical_png,
    crop_pixels,
    decode_image,
    is_blank,
    normalize_bbox,
)


def test_normalize_bbox_uses_real_pixels_and_rounds_half_up() -> None:
    # 0.25 * 10 = 2.5 -> 3 (half-up), not banker's rounding
    assert normalize_bbox([0.25, 0.25, 0.75, 0.75], 10, 10) == (3, 3, 8, 8)
    assert normalize_bbox([0.0, 0.0, 1.0, 1.0], 200, 100) == (0, 0, 200, 100)
    assert normalize_bbox([0.1, 0.2, 0.3, 0.4], 200, 100) == (20, 20, 60, 40)


def test_normalize_bbox_clamps_to_the_pixel_grid() -> None:
    assert normalize_bbox([-0.5, -0.5, 1.5, 1.5], 40, 30) == (0, 0, 40, 30)
    # clamping happens before rounding, so a sliver at the right edge collapses
    # to a zero-area box and is refused instead of being silently widened
    with pytest.raises(OcsrError) as error:
        normalize_bbox([0.999, 0.999, 1.001, 1.002], 100, 100)
    assert error.value.code == "invalid_bbox"
    with pytest.raises(OcsrError) as outside:
        normalize_bbox([1.0, 1.0, 2.0, 2.0], 100, 100)
    assert outside.value.code == "invalid_bbox"


@pytest.mark.parametrize(
    "bbox",
    [
        [0.2, 0.2, 0.2, 0.8],  # zero width
        [0.2, 0.8, 0.8, 0.2],  # reversed
        [0.1, 0.1, 0.2],  # too short
        [0.1, 0.1, 0.2, 0.3, 0.4],  # too long
        "0,0,1,1",  # string
        [0.1, 0.1, None, 0.9],
        [0.1, 0.1, True, 0.9],
        [0.1, 0.1, float("nan"), 0.9],
    ],
)
def test_normalize_bbox_rejects_invalid_boxes(bbox) -> None:
    with pytest.raises(OcsrError) as error:
        normalize_bbox(bbox, 100, 100)
    assert error.value.code == "invalid_bbox"
    assert error.value.status == 400


def test_crop_pixels_selects_the_real_region(quadrant_image) -> None:
    top_left, box = crop_pixels(quadrant_image, [0.0, 0.0, 0.5, 0.5])
    assert box == (0, 0, 100, 50)
    assert top_left.getpixel((10, 10)) == (255, 0, 0)

    bottom_right, box = crop_pixels(quadrant_image, [0.5, 0.5, 1.0, 1.0])
    assert box == (100, 50, 200, 100)
    assert bottom_right.getpixel((10, 10)) == (255, 255, 0)


def test_canonical_png_depends_only_on_pixels(scheme_image) -> None:
    import io

    rgb = scheme_image.convert("RGB")
    rgba = scheme_image.convert("RGBA")

    assert canonical_png(rgb) == canonical_png(rgba)
    assert canonical_png(rgb) == canonical_png(rgb.copy())

    # the same pixels written by a different encoder setting decode to the same
    # canonical bytes: compression level and metadata are not part of the digest
    tight, loose = io.BytesIO(), io.BytesIO()
    rgb.save(tight, format="PNG", compress_level=1)
    rgb.save(loose, format="PNG", compress_level=9, pnginfo=None)
    assert canonical_png(decode_image(tight.getvalue())) == canonical_png(
        decode_image(loose.getvalue())
    )


def test_decode_image_reports_corrupt_and_blank(blank_png, corrupt_bytes, scheme_png) -> None:
    assert decode_image(scheme_png).size == (160, 120)
    assert is_blank(decode_image(blank_png)) is True
    assert is_blank(decode_image(scheme_png)) is False

    with pytest.raises(OcsrError) as corrupt:
        decode_image(corrupt_bytes)
    assert corrupt.value.code == "corrupt_image"

    with pytest.raises(OcsrError) as empty:
        decode_image(b"")
    assert empty.value.code == "corrupt_image"


def test_input_digest_is_stable_across_encodings(scheme_image) -> None:
    """The digest is over canonical pixels, so re-encoding cannot change it."""
    import io

    original = io.BytesIO()
    scheme_image.save(original, format="PNG", compress_level=1)
    resaved = io.BytesIO()
    scheme_image.save(resaved, format="PNG", compress_level=9)

    first = hashlib.sha256(canonical_png(decode_image(original.getvalue()))).hexdigest()
    second = hashlib.sha256(canonical_png(decode_image(resaved.getvalue()))).hexdigest()
    assert first == second
    assert original.getvalue() != resaved.getvalue()
