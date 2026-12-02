"""Pose transforms (quarter turns / mirrors) with a hard stereo round-trip.

The review layer may re-orient a depiction (``Mol.depiction.rotate_quarters``,
``flip_x``, ``flip_y``). Re-orienting must never rewrite chemistry:

* transforms are applied around the molecule's **geometric centre**;
* wedges are rebuilt from the *original* stereo labels
  (``Chem.WedgeMolBonds`` + ``Chem.AssignStereochemistry(cleanIt=True, force=True)``);
* the result is compared with the input on canonical SMILES, every chiral centre,
  every E/Z double bond, every isotope and every enhanced stereo group. A single
  disagreement raises :class:`PoseInvariantError` instead of saving a structure
  whose drawing no longer means what the record says.
"""

from __future__ import annotations

import math
from typing import Any

from rdkit import Chem, RDLogger

from .molblocks import DepictionError, mol_to_v3k, prepare_depiction

RDLogger.DisableLog("rdApp.*")

__all__ = [
    "POSE_FIELDS",
    "PoseInvariantError",
    "apply_pose",
    "apply_pose_to_structure",
    "stereo_signature",
]

POSE_FIELDS = ("rotate_quarters", "flip_x", "flip_y")


class PoseInvariantError(ValueError):
    """The transformed depiction no longer represents the same stereo chemistry."""


def stereo_signature(mol: Chem.Mol) -> dict[str, Any]:
    """Everything that must survive a pose change, in a comparable form.

    Works on a copy: computing a signature must not clean the caller's molecule.
    """
    mol = Chem.Mol(mol)
    Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
    smiles = Chem.MolToSmiles(mol, isomericSmiles=True, canonical=True)
    chiral = tuple(
        sorted(
            (int(index), str(label))
            for index, label in Chem.FindMolChiralCenters(
                mol, includeUnassigned=True, useLegacyImplementation=False
            )
        )
    )
    double_bonds: list[tuple[int, int, str, tuple[int, ...]]] = []
    for bond in mol.GetBonds():
        if bond.GetBondType() != Chem.BondType.DOUBLE:
            continue
        double_bonds.append(
            (
                int(bond.GetBeginAtomIdx()),
                int(bond.GetEndAtomIdx()),
                str(bond.GetStereo()),
                tuple(int(index) for index in bond.GetStereoAtoms()),
            )
        )
    double_bonds.sort(key=lambda item: (item[0], item[1]))
    isotopes = tuple(
        sorted((int(atom.GetIdx()), int(atom.GetIsotope())) for atom in mol.GetAtoms() if atom.GetIsotope())
    )
    stereo_groups: list[tuple[str, tuple[int, ...]]] = []
    for group in mol.GetStereoGroups():
        stereo_groups.append(
            (str(group.GetGroupType()), tuple(sorted(int(atom.GetIdx()) for atom in group.GetAtoms())))
        )
    stereo_groups.sort()
    return {
        "canonical_smiles": smiles,
        "chiral_centres": chiral,
        "double_bonds": tuple(double_bonds),
        "isotopes": isotopes,
        "stereo_groups": tuple(stereo_groups),
    }


def _validate_pose(rotate_quarters: Any, flip_x: Any, flip_y: Any) -> tuple[int, bool, bool]:
    if isinstance(rotate_quarters, bool) or not isinstance(rotate_quarters, int) or rotate_quarters not in (0, 1, 2, 3):
        raise DepictionError(f"rotate_quarters must be 0..3, got {rotate_quarters!r}")
    for name, value in (("flip_x", flip_x), ("flip_y", flip_y)):
        if not isinstance(value, bool):
            raise DepictionError(f"{name} must be a boolean, got {value!r}")
    return int(rotate_quarters), bool(flip_x), bool(flip_y)


def _transform(mol: Chem.Mol, rotate_quarters: int, flip_x: bool, flip_y: bool) -> Chem.Mol:
    work = Chem.Mol(mol)
    if work.GetNumConformers() == 0:
        from rdkit.Chem import AllChem

        AllChem.Compute2DCoords(work)
    conformer = work.GetConformer()
    count = work.GetNumAtoms()
    centre_x = sum(conformer.GetAtomPosition(i).x for i in range(count)) / count
    centre_y = sum(conformer.GetAtomPosition(i).y for i in range(count)) / count
    angle = math.radians(90.0 * rotate_quarters)
    cosine, sine = math.cos(angle), math.sin(angle)
    for index in range(count):
        position = conformer.GetAtomPosition(index)
        x = position.x - centre_x
        y = position.y - centre_y
        if flip_x:
            x = -x
        if flip_y:
            y = -y
        moved_x = cosine * x - sine * y
        moved_y = sine * x + cosine * y
        conformer.SetAtomPosition(
            index,
            Chem.rdGeometry.Point3D(float(moved_x + centre_x), float(moved_y + centre_y), 0.0),
        )
    Chem.WedgeMolBonds(work, conformer)
    Chem.AssignStereochemistry(work, cleanIt=True, force=True)
    return work


def apply_pose(
    mol: Chem.Mol,
    *,
    rotate_quarters: int = 0,
    flip_x: bool = False,
    flip_y: bool = False,
) -> Chem.Mol:
    """Return a re-oriented copy of ``mol``; raise if stereo identity would drift."""
    rotate_quarters, flip_x, flip_y = _validate_pose(rotate_quarters, flip_x, flip_y)
    if not (rotate_quarters or flip_x or flip_y):
        return Chem.Mol(mol)
    if mol.GetNumAtoms() == 0:
        raise DepictionError("cannot pose an empty molecule")
    before = stereo_signature(mol)
    posed = _transform(mol, rotate_quarters, flip_x, flip_y)
    after = stereo_signature(posed)
    differences = [key for key in before if before[key] != after[key]]
    if differences:
        raise PoseInvariantError(
            "pose would change stereo identity (" + ", ".join(differences) + "): "
            f"{before.get('canonical_smiles')!r} -> {after.get('canonical_smiles')!r}"
        )
    return posed


def apply_pose_to_structure(
    structure: dict[str, Any],
    *,
    rotate_quarters: int = 0,
    flip_x: bool = False,
    flip_y: bool = False,
) -> dict[str, Any]:
    """Pose a wire ``Mol`` and return its *derived* molblock + depiction.

    The input mapping is not modified; persisting ``molblock_v3000`` and
    ``depiction`` is the review layer's decision (``status`` is never touched
    here, matching W1-A's ``pose`` operation semantics).
    """
    rotate_quarters, flip_x, flip_y = _validate_pose(rotate_quarters, flip_x, flip_y)
    if not isinstance(structure, dict):
        raise DepictionError("RenderRequest.structure must be an object")
    prepared = prepare_depiction(structure)
    mol: Chem.Mol = prepared["mol"]
    posed = apply_pose(
        mol, rotate_quarters=rotate_quarters, flip_x=flip_x, flip_y=flip_y
    )
    depiction = dict(prepared["depiction"])
    depiction["rotate_quarters"] = (int(depiction.get("rotate_quarters") or 0) + rotate_quarters) % 4
    depiction["flip_x"] = bool(depiction.get("flip_x")) ^ flip_x
    depiction["flip_y"] = bool(depiction.get("flip_y")) ^ flip_y
    return {
        "molblock_v3000": mol_to_v3k(posed),
        "depiction": depiction,
        "coordinate_origin": prepared["coordinate_origin"],
        "source": prepared["source"],
        "stereo": stereo_signature(posed),
        "changed": bool(rotate_quarters or flip_x or flip_y),
    }
