"""Gate: pose transforms keep the chemical stereo identity, or raise."""

from __future__ import annotations

import copy

import numpy as np
import pytest
from rdkit import Chem

from chemex_local.depiction import pose as pose_module
from chemex_local.depiction.molblocks import DepictionError, mol_to_v3k, prepare_depiction
from chemex_local.depiction.pose import (
    PoseInvariantError,
    apply_pose,
    apply_pose_to_structure,
    stereo_signature,
)

#: Chiral centre + E/Z double bond + isotope + enhanced stereo group in one mol.
MIXED_STEREO = "[13CH3][C@H](N)/C=C/F |&1:1|"
CHIRAL = "C[C@H](N)C(=O)O"


def _positions(mol: Chem.Mol) -> np.ndarray:
    return np.array(mol.GetConformer().GetPositions(), dtype=float)


def test_four_quarter_turns_return_to_the_original(drawn) -> None:
    mol = drawn(MIXED_STEREO)
    original = _positions(mol)
    reference = stereo_signature(mol)
    rotated = mol
    for _ in range(4):
        rotated = apply_pose(rotated, rotate_quarters=1)
        assert stereo_signature(rotated) == reference
    assert float(np.abs(_positions(rotated) - original).max()) <= 1e-9


def test_mirror_keeps_chemical_identity_but_changes_the_drawing(drawn) -> None:
    mol = drawn(CHIRAL)
    original = _positions(mol)
    reference = stereo_signature(mol)
    for flip_x, flip_y in ((True, False), (False, True), (True, True)):
        mirrored = apply_pose(mol, flip_x=flip_x, flip_y=flip_y)
        assert stereo_signature(mirrored) == reference
        assert Chem.MolToSmiles(mirrored) == Chem.MolToSmiles(mol)
        if flip_x or flip_y:
            assert float(np.abs(_positions(mirrored) - original).max()) > 0.1


def test_full_stereo_signature_survives_every_pose(drawn) -> None:
    mol = drawn(MIXED_STEREO)
    signature = stereo_signature(mol)
    assert signature["chiral_centres"], "fixture must have a chiral centre"
    assert signature["double_bonds"], "fixture must have an E/Z double bond"
    assert signature["isotopes"], "fixture must have an isotope"
    assert signature["stereo_groups"], "fixture must have an enhanced stereo group"

    for quarters in (0, 1, 2, 3):
        for flip_x in (False, True):
            for flip_y in (False, True):
                posed = apply_pose(mol, rotate_quarters=quarters, flip_x=flip_x, flip_y=flip_y)
                assert stereo_signature(posed) == signature


def test_pose_guard_raises_instead_of_saving(monkeypatch, drawn) -> None:
    mol = drawn(CHIRAL)

    def inverted(mol_in, rotate_quarters, flip_x, flip_y):  # noqa: ARG001
        broken = Chem.Mol(mol_in)
        atom = broken.GetAtomWithIdx(1)
        atom.InvertChirality()
        return broken

    monkeypatch.setattr(pose_module, "_transform", inverted)
    with pytest.raises(PoseInvariantError):
        apply_pose(mol, rotate_quarters=1)


def test_pose_structure_returns_derived_block_and_updates_depiction(make_structure) -> None:
    structure = make_structure(CHIRAL)
    snapshot = copy.deepcopy(structure)
    prepared = prepare_depiction(structure)
    expected = stereo_signature(prepared["mol"])

    result = apply_pose_to_structure(structure, rotate_quarters=1, flip_x=True)

    assert structure == snapshot, "pose must never mutate the input Mol"
    assert result["changed"] is True
    assert result["depiction"]["rotate_quarters"] == 1
    assert result["depiction"]["flip_x"] is True
    assert result["depiction"]["flip_y"] is False
    assert "V3000" in result["molblock_v3000"]
    assert result["molblock_v3000"] != structure["molblock_v3000"]
    assert result["stereo"] == expected
    assert result["coordinate_origin"] == "document"


def test_pose_depiction_accumulates_and_wraps(make_structure) -> None:
    structure = make_structure(CHIRAL, overrides={"depiction": {
        "basis": "native", "template_id": None, "template_revision": None,
        "aligned_molblock_v3000": None, "rotate_quarters": 2, "flip_x": False, "flip_y": True,
    }})
    result = apply_pose_to_structure(structure, rotate_quarters=3, flip_x=False, flip_y=True)
    assert result["depiction"]["rotate_quarters"] == 1
    assert result["depiction"]["flip_y"] is False


@pytest.mark.parametrize("quarters", [4, -1, True, "1"])
def test_invalid_rotation_is_rejected(make_structure, quarters) -> None:
    with pytest.raises(DepictionError):
        apply_pose_to_structure(make_structure(CHIRAL), rotate_quarters=quarters)


@pytest.mark.parametrize("flag", [1, "yes", None])
def test_invalid_flip_is_rejected(make_structure, flag) -> None:
    with pytest.raises(DepictionError):
        apply_pose_to_structure(make_structure(CHIRAL), flip_x=flag)


def test_noop_pose_is_a_copy(drawn) -> None:
    mol = drawn(CHIRAL)
    copy_ = apply_pose(mol)
    assert copy_ is not mol
    assert Chem.MolToSmiles(copy_) == Chem.MolToSmiles(mol)
    assert np.allclose(_positions(copy_), _positions(mol))
