"""Document layer (W1-A): PDF page rendering, evidence crops, SVG depiction.

``pdf`` owns the ``[x0,y0,x1,y1]`` top-left normalised bbox contract; ``render``
bridges the existing ``skills/chemdata/scripts/render.py`` for
``POST /api/v2/chem/render`` (W2-A owns the full depiction pipeline).
"""

from __future__ import annotations

from .pdf import crop_png, normalized_bbox, page_png, page_size_px, render_page_image
from .render import render_request, render_svg_for_smiles

__all__ = [
    "crop_png",
    "normalized_bbox",
    "page_png",
    "page_size_px",
    "render_page_image",
    "render_request",
    "render_svg_for_smiles",
]
