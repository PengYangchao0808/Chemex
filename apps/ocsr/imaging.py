"""Image intake, real-pixel cropping and canonical hashing (W2-D).

Two entry paths must agree: a pasted screenshot and a box selected on a stored
crop. The requirement is *same pixel region -> same ``input_sha256``*, and it
must hold without trusting the browser to re-encode anything.

The rule implemented here:

1. decode the PNG/JPEG/WebP bytes to pixels (a corrupt image is a structured
   ``corrupt_image`` failure, not a stack trace),
2. for the box path, map the normalized bbox onto the **real pixel size** of the
   decoded crop, round half-up and clamp, then cut those pixels,
3. hash the *canonical* PNG of the resulting pixels (``RGBA``, fixed encoder
   settings, no metadata).

Because step 3 depends only on pixels, the two paths converge: a screenshot
whose pixels equal the selected region hashes identically, and no encoder
difference (RGB vs RGBA, EXIF, compression level, palette) can change the
digest.
"""

from __future__ import annotations

import io
import math
from typing import Any, Sequence

from .errors import OcsrError
from .provider import sha256_hex

__all__ = [
    "canonical_png",
    "crop_pixels",
    "decode_image",
    "image_size",
    "is_blank",
    "normalize_bbox",
    "sha256_hex",
]

#: Encoder settings for the canonical PNG. Changing them changes every digest
#: the service has ever returned, so they are frozen here on purpose.
_PNG_OPTIONS = {"format": "PNG", "optimize": False, "compress_level": 6}


def decode_image(payload: bytes) -> Any:
    """Decode image bytes into a detached Pillow image."""
    from PIL import Image

    if not isinstance(payload, (bytes, bytearray)) or not payload:
        raise OcsrError(
            "corrupt_image",
            "the image payload is empty",
            hint="paste a screenshot or select a region that contains a structure",
        )
    try:
        with Image.open(io.BytesIO(bytes(payload))) as probe:
            probe.load()
            image = probe.copy()
    except Exception as error:  # noqa: BLE001 - Pillow raises several unrelated types
        raise OcsrError(
            "corrupt_image",
            f"the image could not be decoded: {error}",
            hint="re-export the crop as PNG and retry",
        ) from None
    if image.width < 1 or image.height < 1:
        raise OcsrError("corrupt_image", "the image has no pixels")
    return image


def image_size(image: Any) -> tuple[int, int]:
    return int(image.width), int(image.height)


def is_blank(image: Any) -> bool:
    """True when every pixel has the same value (an empty page / empty box)."""
    colors = image.convert("RGBA").getcolors(maxcolors=2)
    return colors is not None and len(colors) == 1


def _bbox_values(bbox: Any) -> tuple[float, float, float, float]:
    if not isinstance(bbox, (list, tuple, Sequence)) or isinstance(bbox, (str, bytes)):
        raise OcsrError("invalid_bbox", "bbox_in_crop must be a list of four numbers")
    if len(bbox) != 4:
        raise OcsrError("invalid_bbox", f"bbox_in_crop must have four values, got {len(bbox)}")
    values: list[float] = []
    for index, value in enumerate(bbox):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise OcsrError("invalid_bbox", f"bbox_in_crop[{index}] must be a number, got {value!r}")
        number = float(value)
        if not math.isfinite(number):
            raise OcsrError("invalid_bbox", f"bbox_in_crop[{index}] must be finite, got {value!r}")
        values.append(number)
    return values[0], values[1], values[2], values[3]


def _round_half_up(value: float) -> int:
    return int(math.floor(value + 0.5))


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def normalize_bbox(bbox: Any, width: int, height: int) -> tuple[int, int, int, int]:
    """Map a normalized bbox onto real pixels: round half-up, then clamp."""
    if width < 1 or height < 1:
        raise OcsrError("invalid_bbox", "the crop image has no pixels to select from")
    x0, y0, x1, y1 = _bbox_values(bbox)
    x0, x1 = min(max(x0, 0.0), 1.0), min(max(x1, 0.0), 1.0)
    y0, y1 = min(max(y0, 0.0), 1.0), min(max(y1, 0.0), 1.0)
    if x1 <= x0 or y1 <= y0:
        raise OcsrError(
            "invalid_bbox",
            f"bbox_in_crop has no area: {list(bbox)!r}",
            hint="select a box with x1 > x0 and y1 > y0, normalized to [0,1]",
        )
    px = (
        _clamp(_round_half_up(x0 * width), 0, width),
        _clamp(_round_half_up(y0 * height), 0, height),
        _clamp(_round_half_up(x1 * width), 0, width),
        _clamp(_round_half_up(y1 * height), 0, height),
    )
    if px[2] <= px[0] or px[3] <= px[1]:
        raise OcsrError(
            "invalid_bbox",
            f"bbox_in_crop is smaller than one pixel of a {width}x{height} crop: {px!r}",
            hint="select a larger region",
        )
    return px


def crop_pixels(image: Any, bbox: Any) -> tuple[Any, tuple[int, int, int, int]]:
    """Cut the real pixels selected by a normalized bbox."""
    width, height = image_size(image)
    box = normalize_bbox(bbox, width, height)
    return image.crop(box), box


def canonical_png(image: Any) -> bytes:
    """Deterministic PNG encoding used for hashing *and* for model input."""
    buffer = io.BytesIO()
    image.convert("RGBA").save(buffer, **_PNG_OPTIONS)
    return buffer.getvalue()
