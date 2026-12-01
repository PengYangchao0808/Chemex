"""Tests for chemistry.py: RDKit canonicalisation, reactions, MCS and molblocks."""

from __future__ import annotations

import pytest

import chemistry
from _common import ChemDataError


def test_canonicalize_validate_and_invalid_failures() -> None:
    data = chemistry.canonicalize("OCC")
    assert data["canonicalSmiles"] == "CCO"
    assert data["formula"] == "C2H6O"
    assert data["atomCount"] == 3
    assert data["molecularWeight"] == pytest.approx(46.069, abs=1e-3)
    assert data["stereoPresent"] is False

    bad = chemistry.validate("c1ccccc")
    assert bad["valid"] is False
    assert bad["canonicalSmiles"] is None
    assert bad["problems"] and bad["problems"][0]["code"] == "invalid_smiles"

    good = chemistry.validate("CCO")
    assert good["valid"] is True and good["canonicalSmiles"] == "CCO"

    with pytest.raises(ChemDataError) as error:
        chemistry.canonicalize("nonsense(")
    assert error.value.code == "invalid_smiles"
    with pytest.raises(ChemDataError) as empty:
        chemistry.canonicalize("")
    assert empty.value.code == "invalid_smiles"


def test_stereo_aware_same_structure() -> None:
    assert chemistry.same_structure("CCO", "OCC")["same"] is True
    stereo = chemistry.same_structure("C[C@H](O)F", "CC(O)F")
    assert stereo["same"] is False
    assert stereo["sameIgnoringStereo"] is True
    assert stereo["canonicalSmilesA"] != stereo["canonicalSmilesB"]


def test_reaction_canonicalize_and_reaction_check() -> None:
    canon = chemistry.reaction_canonicalize("CC(=O)O.CCO>OS(=O)(=O)O>CC(=O)OCC")
    assert canon["canonicalReactionSmiles"] == "CC(=O)O.CCO>O=S(=O)(O)O>CCOC(C)=O"
    assert canon["counts"] == {"reactants": 2, "agents": 1, "reagents": 1, "products": 1}

    mapped = chemistry.reaction_check("[CH3:1][OH:2]>>[CH3:1][O:2]C")
    assert mapped["valid"] is True
    assert mapped["counts"]["reactants"] == 1
    assert mapped["counts"]["agents"] == 0
    assert mapped["unmappedAtoms"]["products"] == 1
    assert mapped["unmappedAtoms"]["total"] == 1
    assert mapped["atomMapping"]["sharedMapNumbers"] == [1, 2]
    assert mapped["stereoPresent"] is False

    unmapped = chemistry.reaction_check("CC(=O)O.OCC>>CC(=O)OCC")
    assert unmapped["unmappedAtoms"]["total"] > 0
    assert "reaction_is_unmapped" in unmapped["warnings"]

    stereo = chemistry.reaction_check("C[C@H](O)>>C[C@H](Cl)")
    assert stereo["stereoPresent"] is True

    with pytest.raises(ChemDataError) as error:
        chemistry.reaction_check("CCO")
    assert error.value.code == "invalid_smiles"


def test_substructure_and_mcs() -> None:
    hit = chemistry.substructure("c1ccccc1", "CC(=O)Oc1ccccc1C(=O)O")
    assert hit["matches"] is True
    assert hit["matchCount"] >= 1
    assert hit["matchAtoms"][0] == sorted(hit["matchAtoms"][0])

    miss = chemistry.substructure("c1ccc2ccccc2c1", "CCO")
    assert miss["matches"] is False and miss["matchCount"] == 0

    result = chemistry.mcs("CCOC(C)=O", "CCNC(C)=O")
    assert result["atomCount"] == 3
    assert result["mcsSmiles"] == "CC=O"
    assert result["similarity"] == pytest.approx(0.5)
    assert result["similarityDefinition"].startswith("2*|MCS atoms|")

    with pytest.raises(ChemDataError) as error:
        chemistry.substructure("not a pattern ((", "CCO")
    assert error.value.code == "invalid_smiles"


def test_molblock_roundtrip_and_determinism() -> None:
    first = chemistry.smiles_to_molblock("CCO")
    second = chemistry.smiles_to_molblock("CCO")
    assert first["molblock"] == second["molblock"]
    assert "V2000" in first["molblock"]
    back = chemistry.molblock_to_smiles(first["molblock"])
    assert back["canonicalSmiles"] == "CCO"
    assert back["atomCount"] == 3
    with pytest.raises(ChemDataError) as error:
        chemistry.molblock_to_smiles("this is not a molblock")
    assert error.value.code == "invalid_smiles"
