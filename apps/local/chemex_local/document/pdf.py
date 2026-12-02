"""PDF rasterisation for evidence pages and crops (TASKBOOK 3.2 ``BBox``).

Contract pinned by the task book and re-asserted in the tests:

* ``bbox`` is ``[x0, y0, x1, y1]``, **normalised to [0,1]**, **top-left origin**,
  **PDF page rotation already applied**, and the four corners must enclose a
  strictly positive area;
* ``page`` is 1-based.

The implementation renders the page exactly as displayed (PDFium applies
``/Rotate``), then maps the normalised box onto the rendered bitmap, so the
coordinate system of the box and the coordinate system of the pixels are the same
by construction instead of by a second, hand-maintained convention.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any, Sequence

from ..review.errors import ReviewError

__all__ = [
    "DEFAULT_DPI",
    "MAX_DPI",
    "crop_png",
    "normalized_bbox",
    "page_png",
    "page_size_px",
    "render_page_image",
]

DEFAULT_DPI = 150
MAX_DPI = 400


def normalized_bbox(bbox: object) -> tuple[float, float, float, float]:
    """Validate a normalised top-left bbox; raise ``invalid_payload`` otherwise."""
    if not isinstance(bbox, Sequence) or isinstance(bbox, (str, bytes)) or len(bbox) != 4:
        raise ReviewError("invalid_payload", "bbox must be [x0,y0,x1,y1]")
    values: list[float] = []
    for value in bbox:
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ReviewError("invalid_payload", "bbox values must be numbers")
        if not (0.0 <= float(value) <= 1.0):
            raise ReviewError("invalid_payload", "bbox values must be within [0,1]")
        values.append(float(value))
    x0, y0, x1, y1 = values
    if not (x0 < x1 and y0 < y1):
        raise ReviewError("invalid_payload", "bbox must have a strictly positive area (x0<x1, y0<y1)")
    return x0, y0, x1, y1


def _dpi(dpi: int | None) -> int:
    value = DEFAULT_DPI if dpi is None else int(dpi)
    if value < 36 or value > MAX_DPI:
        raise ReviewError("invalid_payload", f"dpi must be between 36 and {MAX_DPI}")
    return value


def render_page_image(pdf_path: str | Path, page: int, *, dpi: int | None = None) -> Any:
    """Render one 1-based page to a PIL image (rotation applied)."""
    import pypdfium2 as pdfium

    if not isinstance(page, int) or isinstance(page, bool) or page < 1:
        raise ReviewError("invalid_payload", "page must be an integer >= 1")
    path = Path(pdf_path)
    if not path.is_file():
        raise ReviewError("not_found", f"source PDF is not attached: {path.name}")
    document = pdfium.PdfDocument(str(path))
    try:
        if page > len(document):
            raise ReviewError("not_found", f"page {page} is outside this {len(document)}-page PDF")
        pdf_page = document[page - 1]
        try:
            bitmap = pdf_page.render(scale=_dpi(dpi) / 72.0)
            return bitmap.to_pil()
        finally:
            pdf_page.close()
    finally:
        document.close()


def page_size_px(pdf_path: str | Path, page: int, *, dpi: int | None = None) -> tuple[int, int]:
    image = render_page_image(pdf_path, page, dpi=dpi)
    return image.size


def page_png(pdf_path: str | Path, page: int, *, dpi: int | None = None) -> tuple[bytes, int, int]:
    """Context page as PNG bytes plus its pixel size."""
    image = render_page_image(pdf_path, page, dpi=dpi)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue(), image.size[0], image.size[1]


def crop_png(
    pdf_path: str | Path,
    page: int,
    bbox: Sequence[float],
    *,
    dpi: int | None = None,
) -> dict[str, Any]:
    """Crop a normalised bbox out of a rendered page.

    Returns ``{"png": bytes, "width_px", "height_px", "px_box", "page_size_px"}``.
    Rounding is clamped so a valid normalised box can never collapse to zero
    pixels (the task book requires a strict area at every corner).
    """
    x0, y0, x1, y1 = normalized_bbox(bbox)
    image = render_page_image(pdf_path, page, dpi=dpi)
    width, height = image.size
    left = min(max(int(round(x0 * width)), 0), width - 1)
    upper = min(max(int(round(y0 * height)), 0), height - 1)
    right = min(max(int(round(x1 * width)), left + 1), width)
    lower = min(max(int(round(y1 * height)), upper + 1), height)
    cropped = image.crop((left, upper, right, lower))
    buffer = io.BytesIO()
    cropped.save(buffer, format="PNG")
    return {
        "png": buffer.getvalue(),
        "width_px": right - left,
        "height_px": lower - upper,
        "px_box": [left, upper, right, lower],
        "page_size_px": [width, height],
    }
