"""Gate: native coordinates are drawn verbatim; generated coordinates are labelled."""

from __future__ import annotations

import copy
import xml.etree.ElementTree as ET

import pytest
from rdkit import Chem

from chemex_local.depiction.molblocks import (
    DepictionError,
    has_native_2d_conformer,
    native_2d_check,
    prepare_depiction,
)
from chemex_local.depiction.render import render_native, render_reaction_card

NATIVE_SMILES = "C[C@H](N)C(=O)O"


def _request(structure, width=320, height=240):
    return {
        "project_id": "proj-1",
        "paper_id": "paper-1",
        "structure": structure,
        "alignment": None,
        "width": width,
        "height": height,
    }


def test_native_coordinates_are_not_recomputed(make_structure) -> None:
    structure = make_structure(NATIVE_SMILES)
    snapshot = copy.deepcopy(structure)
    reference = Chem.MolFromMolBlock(structure["molblock_v3000"])
    assert reference is not None
    expected = [
        (reference.GetConformer().GetAtomPosition(i).x,
         reference.GetConformer().GetAtomPosition(i).y,
         reference.GetConformer().GetAtomPosition(i).z)
        for i in range(reference.GetNumAtoms())
    ]

    prepared = prepare_depiction(structure)
    drawn = prepared["mol"]
    actual = [
        (drawn.GetConformer().GetAtomPosition(i).x,
         drawn.GetConformer().GetAtomPosition(i).y,
         drawn.GetConformer().GetAtomPosition(i).z)
        for i in range(drawn.GetNumAtoms())
    ]
    assert actual == expected, "prepare_depiction must not move a single atom"
    assert prepared["source"] == "native"
    assert prepared["depiction"]["basis"] == "native"
    assert prepared["coordinate_origin"] == "document"

    result = render_native(_request(structure))
    assert result["alignment"] == "native"
    assert result["depiction"]["basis"] == "native"
    assert result["coordinate_origin"] == "document"
    assert structure == snapshot, "the request must not be mutated by a render"
    assert "generated" not in result["svg"]


def test_native_svg_is_theme_neutral_and_sanitised(make_structure) -> None:
    result = render_native(_request(make_structure(NATIVE_SMILES)))
    svg = result["svg"]
    assert svg.startswith("<svg")
    assert svg.endswith("</svg>")
    assert "currentColor" in svg
    assert "#000000" not in svg
    assert "<script" not in svg.lower()
    ET.fromstring(svg)  # well-formed XML
    assert 'viewBox="0 0 320 240"' in svg


def test_only_smiles_generates_coordinates(make_structure) -> None:
    structure = make_structure(NATIVE_SMILES, molblock=None)
    assert structure["molblock_v3000"] is None
    result = render_native(_request(structure))
    assert result["alignment"] == "generated"
    assert result["depiction"]["basis"] == "generated"
    assert result["coordinate_origin"] == "generated"


def test_degenerate_coordinates_fall_back_to_generated(make_molblock, make_structure) -> None:
    drawn = Chem.MolFromSmiles(NATIVE_SMILES)
    from rdkit.Chem import AllChem

    AllChem.Compute2DCoords(drawn)
    conformer = drawn.GetConformer()
    for index in range(drawn.GetNumAtoms()):
        conformer.SetAtomPosition(index, Chem.rdGeometry.Point3D(0.0, 0.0, 0.0))
    zero_block = Chem.MolToV3KMolBlock(drawn, includeStereo=True)
    assert not has_native_2d_conformer(zero_block)
    assert native_2d_check(Chem.MolFromMolBlock(zero_block))[0] is False
    result = render_native(_request(make_structure(NATIVE_SMILES, molblock=zero_block)))
    assert result["alignment"] == "generated"
    assert result["coordinate_origin"] == "generated"


def test_collinear_coordinates_are_degenerate(make_molblock) -> None:
    drawn = Chem.MolFromSmiles("CCCCC")
    from rdkit.Chem import AllChem

    AllChem.Compute2DCoords(drawn)
    conformer = drawn.GetConformer()
    for index in range(drawn.GetNumAtoms()):
        conformer.SetAtomPosition(index, Chem.rdGeometry.Point3D(float(index), 0.0, 0.0))
    block = Chem.MolToV3KMolBlock(drawn, includeStereo=True)
    assert not has_native_2d_conformer(block)


def test_3d_conformer_is_not_native(make_structure, make_molblock) -> None:
    from rdkit.Chem import AllChem

    mol = Chem.AddHs(Chem.MolFromSmiles("CCO"))
    AllChem.EmbedMolecule(mol, randomSeed=7)
    mol = Chem.RemoveHs(mol)
    block = Chem.MolToV3KMolBlock(mol, includeStereo=True)
    assert not has_native_2d_conformer(block)
    result = render_native(_request(make_structure("CCO", molblock=block)))
    assert result["alignment"] == "generated"


@pytest.mark.parametrize("width,height", [(10, 240), (320, 0), (320, 5000)])
def test_dimensions_are_validated(make_structure, width, height) -> None:
    with pytest.raises(DepictionError):
        render_native(_request(make_structure("CCO"), width=width, height=height))


def test_empty_structure_raises() -> None:
    with pytest.raises(DepictionError):
        render_native(
            {"project_id": "p", "paper_id": "q", "structure": {"canonical_smiles": None,
             "molblock_v3000": None, "coordinate_origin": "none",
             "depiction": {"basis": "native", "template_id": None, "template_revision": None,
                           "aligned_molblock_v3000": None, "rotate_quarters": 0,
                           "flip_x": False, "flip_y": False}},
             "alignment": None, "width": 320, "height": 240}
        )


# ---------------------------------------------------------------------------
# Reaction cards
# ---------------------------------------------------------------------------
def _card(make_structure):
    participants = [
        {"role": "substrate", "structure": make_structure("CC(=O)O"), "label": "1a"},
        {"role": "reagent", "structure": make_structure("OCC"), "label": "2a"},
        {"role": "product", "structure": make_structure("CC(=O)OCC"), "label": "3a"},
    ]
    return render_reaction_card(
        participants,
        conditions=["80 °C, 12 h", "H2SO4 (cat.)"],
        width=900,
        height=320,
        entry_label="exp_10",
    )


def test_reaction_card_groups_conditions_separately(make_structure) -> None:
    card = _card(make_structure)
    svg = card["svg"]
    ET.fromstring(svg)
    assert card["kind"] == "reaction-card"
    assert card["substrates"] == 2 and card["products"] == 1
    structures = svg.split('data-part="structures"', 1)[1].split('data-part="arrow"', 1)[0]
    conditions = svg.split('data-part="conditions"', 1)[1].split("</g>", 1)[0]
    assert 'data-part="arrow"' in svg
    assert "<text" in conditions
    assert "80 °C, 12 h" in conditions
    assert "H2SO4 (cat.)" in conditions
    assert "80 °C" not in structures
    assert "H2SO4" not in structures
    assert svg.index('data-part="structures"') < svg.index('data-part="arrow"') < svg.index('data-part="conditions"')


def test_reaction_card_requires_both_sides(make_structure) -> None:
    with pytest.raises(DepictionError):
        render_reaction_card([{"role": "product", "structure": make_structure("CCO")}])


def test_reaction_card_shows_unresolved_participant(make_structure) -> None:
    unresolved = {
        "canonical_smiles": None,
        "molblock_v3000": None,
        "coordinate_origin": "none",
        "source_crop_id": None,
        "depiction": {"basis": "native", "template_id": None, "template_revision": None,
                      "aligned_molblock_v3000": None, "rotate_quarters": 0,
                      "flip_x": False, "flip_y": False},
    }
    card = render_reaction_card(
        [
            {"role": "substrate", "structure": unresolved, "label": "unresolved 1a"},
            {"role": "product", "structure": make_structure("CCO")},
        ],
        conditions=[],
    )
    assert "unresolved 1a" in card["svg"]
    assert card["conditions"] == []
