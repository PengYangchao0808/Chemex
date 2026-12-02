"""Molblock and ``Mol.depiction`` helpers shared by the depiction modules.

The single rule this module exists to enforce: **a document coordinate is data,
not a cache**. Parsing a molblock keeps RDKit's conformer bit-for-bit; nothing in
here calls ``Compute2DCoords`` on a molecule that already has usable 2D
coordinates. Coordinate generation is limited to ``prepare_depiction``'s
``basis="generated"`` branch, which is only reached when the document itself has
no usable 2D geometry.
"""

from __future__ import annotations

import math
from typing import Any

from rdkit import Chem, RDLogger
from rdkit.Chem import AllChem

RDLogger.DisableLog("rdApp.*")

__all__ = [
    "COORDINATE_ORIGINS",
    "DEFAULT_DEPICTION",
    "DepictionError",
    "conformer_positions",
    "has_native_2d_conformer",
    "heavy_atom_indices",
    "mol_from_molblock",
    "mol_from_smiles",
    "mol_to_v3k",
    "native_2d_check",
    "normalise_depiction",
    "prepare_depiction",
    "structure_smiles",
]

#: ``Mol.coordinate_origin`` — frozen by ``contracts/v2/model.ts``.
COORDINATE_ORIGINS = ("none", "document", "chemdraw", "ocsr", "editor", "generated")

#: ``Mol.depiction`` with all optional members defaulted (``model.ts`` permits
#: ``null`` for the template fields and requires the pose fields).
DEFAULT_DEPICTION: dict[str, Any] = {
    "basis": "native",
    "template_id": None,
    "template_revision": None,
    "aligned_molblock_v3000": None,
    "rotate_quarters": 0,
    "flip_x": False,
    "flip_y": False,
}

#: Maximum |z| still accepted as a 2D depiction (Angstrom).
NATIVE_Z_TOLERANCE = 1.0e-3
#: Smallest acceptable spread; below this the drawing is a dot (Angstrom).
NATIVE_MIN_SPREAD = 1.0e-3
#: Smallest acceptable distance from the best-fit line (Angstrom).
NATIVE_MIN_LINEAR_SPREAD = 1.0e-3


class DepictionError(ValueError):
    """A structure cannot be depicted (missing or unusable chemistry)."""


def normalise_depiction(depiction: Any) -> dict[str, Any]:
    """Copy ``Mol.depiction`` with defaults, validating the pose fields."""
    if depiction is None:
        depiction = {}
    if not isinstance(depiction, dict):
        raise DepictionError("structure.depiction must be an object")
    result = dict(DEFAULT_DEPICTION)
    for key in DEFAULT_DEPICTION:
        if key in depiction:
            result[key] = depiction[key]
    basis = result["basis"]
    if basis not in ("native", "template", "generated"):
        raise DepictionError(f"depiction.basis must be native|template|generated, got {basis!r}")
    quarters = result["rotate_quarters"]
    if isinstance(quarters, bool) or not isinstance(quarters, int) or quarters not in (0, 1, 2, 3):
        raise DepictionError(f"depiction.rotate_quarters must be 0..3, got {quarters!r}")
    for flag in ("flip_x", "flip_y"):
        if not isinstance(result[flag], bool):
            raise DepictionError(f"depiction.{flag} must be a boolean, got {result[flag]!r}")
    for key in ("template_id", "aligned_molblock_v3000"):
        if result[key] is not None and not isinstance(result[key], str):
            raise DepictionError(f"depiction.{key} must be a string or null")
    revision = result["template_revision"]
    if revision is not None and (isinstance(revision, bool) or not isinstance(revision, int)):
        raise DepictionError("depiction.template_revision must be an integer or null")
    return result


def mol_from_molblock(molblock: str) -> Chem.Mol | None:
    """Parse a V2000/V3000 molblock, preserving the conformer exactly."""
    if not isinstance(molblock, str) or not molblock.strip():
        return None
    try:
        mol = Chem.MolFromMolBlock(molblock, sanitize=True, removeHs=True, strictParsing=False)
    except Exception:  # noqa: BLE001 - RDKit raises several unrelated types
        return None
    if mol is None or mol.GetNumAtoms() == 0:
        return None
    return mol


def mol_from_smiles(smiles: str) -> Chem.Mol:
    if not isinstance(smiles, str) or not smiles.strip():
        raise DepictionError("canonical_smiles is empty")
    try:
        mol = Chem.MolFromSmiles(smiles.strip())
    except Exception as error:  # noqa: BLE001
        raise DepictionError(f"RDKit cannot parse canonical_smiles {smiles!r}: {error}") from None
    if mol is None or mol.GetNumAtoms() == 0:
        raise DepictionError(f"RDKit cannot parse canonical_smiles {smiles!r}")
    return mol


def conformer_positions(mol: Chem.Mol) -> list[tuple[float, float, float]]:
    """The first conformer's positions in atom order (empty when absent)."""
    if mol.GetNumConformers() == 0:
        return []
    conformer = mol.GetConformer()
    return [
        (
            float(conformer.GetAtomPosition(index).x),
            float(conformer.GetAtomPosition(index).y),
            float(conformer.GetAtomPosition(index).z),
        )
        for index in range(mol.GetNumAtoms())
    ]


def native_2d_check(mol: Chem.Mol) -> tuple[bool, str]:
    """Is this molecule's conformer usable *as drawn* in the document?

    Returns ``(ok, reason)``. Degenerate coordinates (all-zero, single point,
    collinear, or genuinely 3D) are rejected so the caller can fall back to
    generated coordinates instead of drawing an invisible structure.
    """
    positions = conformer_positions(mol)
    if not positions:
        return False, "no conformer"
    count = len(positions)
    for x, y, z in positions:
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
            return False, "non-finite coordinates"
    max_z = max(abs(z) for _, _, z in positions)
    if max_z > NATIVE_Z_TOLERANCE:
        return False, f"3D conformer (max |z|={max_z:.3f})"
    points = [(x, y) for x, y, _ in positions]
    mean_x = sum(x for x, _ in points) / count
    mean_y = sum(y for _, y in points) / count
    centred = [(x - mean_x, y - mean_y) for x, y in points]
    variance_x = sum(x * x for x, _ in centred) / count
    variance_y = sum(y * y for _, y in centred) / count
    covariance = sum(x * y for x, y in centred) / count
    if count == 1:
        return False, "single atom"
    if count == 2:
        (ax, ay), (bx, by) = centred
        return (
            (True, "two distinct atoms")
            if math.hypot(ax - bx, ay - by) > NATIVE_MIN_SPREAD
            else (False, "coincident atoms")
        )
    discriminant = math.sqrt(max(0.0, (variance_x - variance_y) ** 2 + 4.0 * covariance**2))
    major = (variance_x + variance_y + discriminant) / 2.0
    minor = (variance_x + variance_y - discriminant) / 2.0
    if math.sqrt(max(major, 0.0)) <= NATIVE_MIN_SPREAD:
        return False, "all atoms at one point"
    if math.sqrt(max(minor, 0.0)) <= NATIVE_MIN_LINEAR_SPREAD:
        return False, "all atoms collinear"
    return True, "native 2D conformer"


def has_native_2d_conformer(molblock: str | None) -> bool:
    """Convenience predicate used by callers that only have the wire string."""
    mol = mol_from_molblock(molblock or "")
    return bool(mol is not None and native_2d_check(mol)[0])


def heavy_atom_indices(mol: Chem.Mol) -> list[int]:
    return [atom.GetIdx() for atom in mol.GetAtoms() if atom.GetAtomicNum() > 1]


def mol_to_v3k(mol: Chem.Mol) -> str:
    """Serialise an *independent derived* V3000 block (never the original)."""
    return Chem.MolToV3KMolBlock(mol, includeStereo=True)


def structure_smiles(structure: dict[str, Any]) -> str | None:
    smiles = structure.get("canonical_smiles")
    return smiles.strip() if isinstance(smiles, str) and smiles.strip() else None


def prepare_depiction(structure: dict[str, Any]) -> dict[str, Any]:
    """Resolve the molecule to draw and the depiction metadata that goes with it.

    Returns ``{"mol", "depiction", "coordinate_origin", "source"}`` where
    ``source`` is ``"native"`` (document coordinates used verbatim) or
    ``"generated"`` (no usable 2D conformer existed).

    The input ``structure`` is never mutated: callers can deep-compare the
    request before and after a render.
    """
    if not isinstance(structure, dict):
        raise DepictionError("RenderRequest.structure must be an object")
    depiction = normalise_depiction(structure.get("depiction"))
    origin = structure.get("coordinate_origin")
    if origin not in COORDINATE_ORIGINS:
        origin = "none"
    block = structure.get("molblock_v3000")
    if isinstance(block, str) and block.strip():
        mol = mol_from_molblock(block)
        if mol is not None:
            ok, _reason = native_2d_check(mol)
            if ok:
                depiction["basis"] = "native"
                return {
                    "mol": mol,
                    "depiction": depiction,
                    "coordinate_origin": origin,
                    "source": "native",
                }
            generated = Chem.Mol(mol)
            if generated.GetNumConformers():
                generated.RemoveAllConformers()
            AllChem.Compute2DCoords(generated)
            depiction["basis"] = "generated"
            return {
                "mol": generated,
                "depiction": depiction,
                "coordinate_origin": "generated",
                "source": "generated",
            }
    smiles = structure_smiles(structure)
    if smiles is not None:
        mol = mol_from_smiles(smiles)
        AllChem.Compute2DCoords(mol)
        depiction["basis"] = "generated"
        return {
            "mol": mol,
            "depiction": depiction,
            "coordinate_origin": "generated",
            "source": "generated",
        }
    raise DepictionError("structure has neither a usable molblock_v3000 nor canonical_smiles")
