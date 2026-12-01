"""Shared pytest fixtures for the ChemData chemistry tool tests.

The scripts directory is inserted on sys.path so tests exercise the same Python
import API the Host tools use (`from chemistry import canonicalize`).
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "skills" / "chemdata" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _write_text_pdf(path: Path, pages: list[str]) -> None:
    """Build a real PDF with embedded text using pypdf only (no extra deps)."""
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    for text in pages:
        page = writer.add_blank_page(width=612, height=792)
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})}
        )
        stream = DecodedStreamObject()
        stream.set_data(("BT /F1 12 Tf 72 720 Td (%s) Tj ET" % text).encode("latin-1"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    writer.add_metadata({"/Title": "Nitrone paper fixture", "/Author": "ChemData tests"})
    with open(path, "wb") as handle:
        writer.write(handle)


@pytest.fixture
def text_pdf(tmp_path: Path) -> Path:
    path = tmp_path / "paper.pdf"
    _write_text_pdf(
        path,
        [
            "Yield 92% for the nitrone cycloaddition at room temperature.",
            "Second page: yield 78-81% after 12 h; temperature 25 C.",
        ],
    )
    return path


@pytest.fixture
def png_image(tmp_path: Path) -> Path:
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (200, 100), "white")
    drawer = ImageDraw.Draw(image)
    drawer.rectangle([10, 10, 60, 40], fill="red")
    drawer.rectangle([120, 50, 180, 90], fill="blue")
    path = tmp_path / "scheme.png"
    image.save(path)
    return path


@pytest.fixture
def image_dir(tmp_path: Path) -> Path:
    from PIL import Image

    directory = tmp_path / "figures"
    directory.mkdir()
    for name, colour in (("b_scheme.png", "red"), ("a_scheme.png", "blue")):
        Image.new("RGB", (40, 30), colour).save(directory / name)
    return directory
