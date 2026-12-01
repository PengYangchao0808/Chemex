"""Tests for render.py: deterministic, sanitized, themeable SVG."""

from __future__ import annotations

import hashlib
import xml.etree.ElementTree as ET

import pytest

import render
from _common import ChemDataError


def _parse_svg(path) -> ET.Element:
    return ET.parse(str(path)).getroot()


def test_molecule_svg_contract_and_determinism(tmp_path) -> None:
    first = tmp_path / "first.svg"
    second = tmp_path / "second.svg"
    data = render.render_molecule("CCO", str(first))
    render.render_molecule("CCO", str(second))

    assert first.read_bytes() == second.read_bytes()
    assert data["sha256"] == hashlib.sha256(first.read_bytes()).hexdigest()
    assert data["viewBox"] == "0 0 320 240"

    root = _parse_svg(first)
    assert root.tag.endswith("svg")
    assert root.get("viewBox") == "0 0 320 240"
    assert root.get("width") == "320px"
    assert root.get("data-kind") == "molecule"

    text = first.read_text(encoding="utf-8")
    assert "currentColor" in text
    assert "#000000" not in text
    for forbidden in ("<script", "<foreignObject", "onload=", "xlink:href"):
        assert forbidden not in text

    # Highlighting is addressable and validated.
    highlighted = render.render_molecule("CCO", str(tmp_path / "h.svg"), highlight=[0])
    assert highlighted["highlightAtoms"] == [0]
    with pytest.raises(ChemDataError) as error:
        render.render_molecule("CCO", str(tmp_path / "bad.svg"), highlight=[99])
    assert error.value.code == "missing_input"


def test_reaction_svg_shows_maps_flags_unmapped(tmp_path) -> None:
    path = tmp_path / "rxn.svg"
    data = render.render_reaction("[CH3:1][OH:2]>>[CH3:1][O:2]C", str(path))
    assert data["kind"] == "reaction"
    assert data["mappedAtoms"] == 4
    assert data["unmappedAtoms"] == 1
    assert data["counts"] == {"reactants": 1, "agents": 0, "products": 1}
    assert "unmapped_atoms_flagged_with_question_mark" in data["warnings"]

    root = _parse_svg(path)
    assert root.get("data-unmapped-atoms") == "1"
    text = path.read_text(encoding="utf-8")
    # RDKit draws text as glyph paths; atom map notes are emitted as class='note'.
    assert text.count("class='note'") >= 5
    assert "<polygon" in text and "<line" in text
    assert text.count(">+</text>") == 0  # single reactant/product: no plus glyphs
    assert "<script" not in text

    twice = tmp_path / "rxn2.svg"
    render.render_reaction("[CH3:1][OH:2]>>[CH3:1][O:2]C", str(twice))
    assert path.read_bytes() == twice.read_bytes()

    unmapped = render.render_reaction("CC(=O)O.OCC>>CC(=O)OCC", str(tmp_path / "u.svg"))
    assert unmapped["mappedAtoms"] == 0
    assert "reaction_has_no_atom_map_numbers" in unmapped["warnings"]
    assert (tmp_path / "u.svg").read_text(encoding="utf-8").count(">+</text>") == 1


def test_sanitizer_rejects_active_content() -> None:
    with pytest.raises(ChemDataError) as script:
        render.sanitize_svg("<svg><script>alert(1)</script></svg>")
    assert script.value.code == "internal_error"
    with pytest.raises(ChemDataError):
        render.sanitize_svg("<svg><foreignObject><div/></foreignObject></svg>")
    cleaned = render.sanitize_svg(
        '<svg xmlns="http://www.w3.org/2000/svg"><a onclick="evil()">x</a></svg>'
    )
    assert "onclick" not in cleaned
    ET.fromstring(cleaned)


def test_render_cli_errors_and_no_svg_to_png(tmp_path) -> None:
    with pytest.raises(ChemDataError) as invalid:
        render.render_molecule("nonsense(", str(tmp_path / "x.svg"))
    assert invalid.value.code == "invalid_smiles"

    with pytest.raises(ChemDataError) as missing:
        render.dispatch(["molecule", "--smiles", "CCO"])
    assert missing.value.code == "missing_input"

    with pytest.raises(ChemDataError) as no_png:
        render.dispatch(["svg-to-png"])
    assert no_png.value.code == "missing_input"
    assert "svg-to-png" in no_png.value.message

    with pytest.raises(ChemDataError) as size:
        render.render_molecule("CCO", str(tmp_path / "s.svg"), width=10)
    assert size.value.code == "missing_input"

    with pytest.raises(ChemDataError) as reaction:
        render.render_reaction("CCO", str(tmp_path / "r.svg"))
    assert reaction.value.code == "invalid_smiles"

    # The short -o / -w / -h flags are accepted by the CLI parser.
    data = render.dispatch(
        ["molecule", "--smiles", "CCO", "-o", str(tmp_path / "cli.svg"), "-w", "200", "-h", "150"]
    )[1]
    assert data["width"] == 200 and data["height"] == 150
