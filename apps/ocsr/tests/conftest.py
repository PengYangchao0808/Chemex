"""Fixtures for the OCSR gate (TASKBOOK W2-D).

Everything is built from real pixels with Pillow: no fixture is a mock of an
image. The schema used by the contract tests is the frozen W0-A artefact.
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

SCHEMA_PATH = REPO_ROOT / "contracts" / "v2" / "schemas" / "api.structure-candidate.schema.json"


def _png(image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _draw_scheme(width: int = 160, height: int = 120):
    """A small multi-colour "scheme" (white background, black bonds, red label)."""
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (width, height), "white")
    drawer = ImageDraw.Draw(image)
    drawer.line([(20, 90), (60, 30), (100, 90), (20, 90)], fill="black", width=3)
    drawer.rectangle([(104, 30), (140, 60)], fill="red")
    drawer.text((10, 8), "1a", fill="blue")
    return image


@pytest.fixture()
def scheme_png() -> bytes:
    return _png(_draw_scheme())


@pytest.fixture()
def scheme_image():
    return _draw_scheme()


@pytest.fixture()
def quadrant_image():
    """Four coloured quadrants, each with a black mark: proves which real pixels
    a bbox selected, and keeps every quadrant a *drawing* (not a uniform fill)."""
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (200, 100), "white")
    drawer = ImageDraw.Draw(image)
    drawer.rectangle([(0, 0), (99, 49)], fill="red")
    drawer.rectangle([(100, 0), (199, 49)], fill="green")
    drawer.rectangle([(0, 50), (99, 99)], fill="blue")
    drawer.rectangle([(100, 50), (199, 99)], fill="yellow")
    for x0, y0 in ((30, 20), (130, 20), (30, 70), (130, 70)):
        drawer.line([(x0, y0), (x0 + 40, y0 + 15), (x0 + 10, y0 + 25)], fill="black", width=2)
    return image


@pytest.fixture()
def blank_png() -> bytes:
    from PIL import Image

    return _png(Image.new("RGB", (120, 80), "white"))


@pytest.fixture()
def corrupt_bytes() -> bytes:
    return b"\x89PNG\r\n\x1a\nnot really a png payload"


@pytest.fixture(scope="session")
def candidate_schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
