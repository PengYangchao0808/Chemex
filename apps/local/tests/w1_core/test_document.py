"""Slice 5 gate: PDF page/crop geometry and the SVG render bridge.

The crop tests build a PDF whose four quadrants are four different colours, so a
wrong origin (bottom-left instead of top-left) or an unapplied ``/Rotate`` fails
loudly instead of looking plausible.
"""

from __future__ import annotations

import re
import shutil
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chemex_local.app import create_app
from chemex_local.document.pdf import (
    crop_png,
    normalized_bbox,
    page_png,
    page_size_px,
    render_page_image,
)
from chemex_local.review.errors import ReviewError

RED = (220, 30, 30)
GREEN = (30, 200, 30)
BLUE = (30, 30, 220)
WHITE = (250, 250, 250)


def _quadrant_pdf(path: Path, *, width: int = 600, height: int = 300, rotate: int | None = None) -> Path:
    from PIL import Image

    image = Image.new("RGB", (width, height), WHITE)
    pixels = image.load()
    for y in range(height):
        for x in range(width):
            if x < width // 2 and y < height // 2:
                pixels[x, y] = RED
            elif x >= width // 2 and y < height // 2:
                pixels[x, y] = GREEN
            elif x < width // 2:
                pixels[x, y] = BLUE
            else:
                pixels[x, y] = WHITE
    image.save(path, "PDF", resolution=72.0)
    if rotate is not None:
        raw = path.read_bytes()
        raw = re.sub(
            rb"/MediaBox\s*\[[^\]]*\]",
            lambda match: match.group(0) + f" /Rotate {rotate}".encode(),
            raw,
            count=1,
        )
        path.write_bytes(raw)
    return path


@pytest.fixture()
def pdf_path():
    root = Path(tempfile.mkdtemp(prefix="cxw1-pdf-"))
    try:
        yield _quadrant_pdf(root / "quadrants.pdf")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _center_colour(png: bytes) -> tuple[int, int, int]:
    from io import BytesIO

    from PIL import Image

    image = Image.open(BytesIO(png)).convert("RGB")
    width, height = image.size
    return image.getpixel((width // 2, height // 2))


def _close(actual, expected, tolerance=30):
    return all(abs(a - b) <= tolerance for a, b in zip(actual, expected))


def test_page_renders_at_the_requested_size(pdf_path):
    png, width, height = page_png(pdf_path, 1, dpi=72)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert (width, height) == (600, 300)
    assert page_size_px(pdf_path, 1, dpi=72) == (600, 300)


def test_crop_uses_top_left_origin(pdf_path):
    # Top-left quadrant must be red, not blue: that is what proves the origin.
    top_left = crop_png(pdf_path, 1, [0.0, 0.0, 0.5, 0.5], dpi=72)
    assert _close(_center_colour(top_left["png"]), RED)
    assert top_left["px_box"] == [0, 0, 300, 150]

    top_right = crop_png(pdf_path, 1, [0.5, 0.0, 1.0, 0.5], dpi=72)
    assert _close(_center_colour(top_right["png"]), GREEN)

    bottom_left = crop_png(pdf_path, 1, [0.0, 0.5, 0.5, 1.0], dpi=72)
    assert _close(_center_colour(bottom_left["png"]), BLUE)
    assert bottom_left["px_box"] == [0, 150, 300, 300]

    bottom_right = crop_png(pdf_path, 1, [0.5, 0.5, 1.0, 1.0], dpi=72)
    assert _close(_center_colour(bottom_right["png"]), WHITE)


def test_crop_size_is_proportional(pdf_path):
    crop = crop_png(pdf_path, 1, [0.25, 0.25, 0.75, 0.75], dpi=72)
    assert (crop["width_px"], crop["height_px"]) == (300, 150)
    assert crop["page_size_px"] == [600, 300]
    assert crop["png"].startswith(b"\x89PNG\r\n\x1a\n")


def test_crop_clamps_a_rounding_edge_to_at_least_one_pixel(pdf_path):
    crop = crop_png(pdf_path, 1, [0.0, 0.0, 0.0005, 0.0005], dpi=72)
    assert crop["width_px"] >= 1
    assert crop["height_px"] >= 1


def test_rotation_is_applied_before_the_bbox():
    root = Path(tempfile.mkdtemp(prefix="cxw1-rot-"))
    try:
        rotated = _quadrant_pdf(root / "rotated.pdf", width=600, height=300, rotate=90)
        assert page_size_px(rotated, 1, dpi=72) == (300, 600)
        crop = crop_png(rotated, 1, [0.0, 0.0, 0.5, 0.5], dpi=72)
        assert crop["page_size_px"] == [300, 600]
        assert crop["px_box"] == [0, 0, 150, 300]
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.mark.parametrize(
    "bbox",
    [
        [0.5, 0.0, 0.5, 0.5],  # zero width
        [0.0, 0.5, 0.5, 0.5],  # zero height
        [0.6, 0.1, 0.4, 0.9],  # reversed x
        [0.1, 0.9, 0.9, 0.1],  # reversed y
        [-0.1, 0.0, 0.5, 0.5],  # outside [0,1]
        [0.0, 0.0, 1.2, 0.5],
        [0.0, 0.0, 1.0],  # wrong arity
        "0,0,1,1",
        [0.0, "0", 1.0, 1.0],
    ],
)
def test_invalid_bbox_is_rejected(bbox):
    with pytest.raises(ReviewError) as error:
        normalized_bbox(bbox)
    assert error.value.code == "invalid_payload"


def test_page_out_of_range_is_not_found(pdf_path):
    with pytest.raises(ReviewError) as error:
        render_page_image(pdf_path, 2)
    assert error.value.code == "not_found"


def test_missing_pdf_is_not_found(tmp_path):
    with pytest.raises(ReviewError) as error:
        render_page_image(tmp_path / "missing.pdf", 1)
    assert error.value.code == "not_found"


# --------------------------------------------------------------------------- #
# POST /api/v2/chem/render
# --------------------------------------------------------------------------- #

STRUCTURE = {
    "canonical_smiles": "CCO",
    "molblock_v3000": None,
    "coordinate_origin": "none",
    "source_crop_id": None,
    "depiction": {
        "basis": "generated",
        "template_id": None,
        "template_revision": None,
        "aligned_molblock_v3000": None,
        "rotate_quarters": 0,
        "flip_x": False,
        "flip_y": False,
    },
}


@pytest.fixture()
def client():
    root = Path(tempfile.mkdtemp(prefix="cxw1-render-"))
    try:
        yield TestClient(create_app(root / "ws"))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_render_returns_theme_neutral_svg(client):
    response = client.post(
        "/api/v2/chem/render",
        json={
            "project_id": "p",
            "paper_id": "p05",
            "structure": STRUCTURE,
            "alignment": None,
            "width": 320,
            "height": 240,
        },
    )
    assert response.status_code == 200, response.text
    value = response.json()["value"]
    assert value["svg"].startswith("<svg")
    assert 'width="320px"' in value["svg"]
    # This structure has no molblock, only a SMILES: the honest alignment answer
    # is "generated" (coordinates had to be invented), not "native". The W1-A stub
    # claimed "native"; W2-A's real renderer reports what actually happened.
    assert value["alignment"] == "generated"
    assert value["matched_atoms"] == []
    assert value["depiction"] == STRUCTURE["depiction"]


def test_render_alignment_reports_no_match_for_an_unknown_template(client):
    """Alignment is implemented now (W2-A); an unresolvable template is a result, not an error."""
    response = client.post(
        "/api/v2/chem/render",
        json={
            "project_id": "p",
            "paper_id": "p05",
            "structure": STRUCTURE,
            "alignment": {"template_id": "tpl_1", "template_revision": 1},
            "width": 320,
            "height": 240,
        },
    )
    assert response.status_code == 200, response.text
    value = response.json()["value"]
    # The template does not exist on this paper, so the renderer must say so
    # instead of inventing an alignment or failing the whole render.
    assert value["alignment"] == "no_match"
    assert value["matched_atoms"] == []
    assert value["svg"].startswith("<svg")


def test_render_without_a_structure_is_rejected(client):
    empty = dict(STRUCTURE, canonical_smiles=None, molblock_v3000=None)
    response = client.post(
        "/api/v2/chem/render",
        json={
            "project_id": "p",
            "paper_id": "p05",
            "structure": empty,
            "alignment": None,
            "width": 320,
            "height": 240,
        },
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_payload"


def test_render_rejects_a_bad_smiles(client):
    broken = dict(STRUCTURE, canonical_smiles="not-a-smiles(((")
    response = client.post(
        "/api/v2/chem/render",
        json={
            "project_id": "p",
            "paper_id": "p05",
            "structure": broken,
            "alignment": None,
            "width": 320,
            "height": 240,
        },
    )
    assert response.status_code == 400


# --------------------------------------------------------------------------- #
# GET R/sources/{id}/pages/{n} and GET R/media/{id} against a real attached PDF
# --------------------------------------------------------------------------- #


def test_source_page_and_media_routes_serve_the_attached_pdf(pdf_path):
    import hashlib

    root = Path(tempfile.mkdtemp(prefix="cxw1-source-"))
    try:
        app = create_app(root / "ws")
        client = TestClient(app)
        workspace = app.state.chemex_workspace
        client.post("/api/v2/projects", json={"project_id": "p", "title": "t", "description": ""})
        package = Path("benchmark/fixtures/nitrone-3plus2/paper-p05.review-package.json").read_bytes()
        client.post(
            "/api/v2/projects/p/imports",
            files={"package": ("p05.json", package, "application/json")},
        )
        digest = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
        target = workspace.content_path("p", "p05", "source", digest)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(pdf_path, target)
        # Register the genuinely attached PDF on the live projection.
        state = workspace.paper_state({"project_id": "p", "paper_id": "p05"})
        state.paper["sources"].append(
            {
                "source_id": "src_test_pdf",
                "kind": "main",
                "label": "test.pdf",
                "sha256": digest,
                "media_id": "med_test_pdf",
                "page_count": 1,
            }
        )

        page = client.get("/api/v2/projects/p/papers/p05/sources/src_test_pdf/pages/1")
        assert page.status_code == 200, page.text
        assert page.headers["content-type"] == "image/png"
        assert page.content.startswith(b"\x89PNG\r\n\x1a\n")

        media = client.get("/api/v2/projects/p/papers/p05/media/med_test_pdf")
        assert media.status_code == 200
        assert media.headers["content-type"] == "application/pdf"
        assert media.content == pdf_path.read_bytes()

        missing_page = client.get("/api/v2/projects/p/papers/p05/sources/src_test_pdf/pages/9")
        assert missing_page.status_code == 404
    finally:
        shutil.rmtree(root, ignore_errors=True)
