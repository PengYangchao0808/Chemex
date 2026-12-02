"""Predicted Molfile -> frozen ``Mol`` payload (W2-D).

The model predicts a Molfile. The wire contract (``contracts/v2/model.ts``
``Mol``) requires V3000, and the task book requires that the *predicted*
coordinates survive: the OCSR result is shown next to the source picture and is
then handed to Ketcher, so a freshly re-laid-out depiction would silently move
every atom away from where the model drew it.

Therefore:

* ``molblock_v3000`` is ``MolToV3KMolBlock`` of the parsed prediction, untouched
  (no ``Compute2DCoords``, no re-scaling),
* ``coordinate_origin`` is ``"ocsr"``,
* a prediction without a conformer is a ``decode_error`` rather than a structure
  whose coordinates were invented by this module.
"""

from __future__ import annotations

from typing import Any

from .errors import OcsrError

__all__ = ["mol_from_molblock", "depiction_payload"]

#: A parsed prediction must carry at least one atom and a conformer.
_NO_COORDS = "the predicted Molfile carries no coordinates; OCSR coordinates are never regenerated here"


def depiction_payload() -> dict[str, Any]:
    """Native depiction: the predicted coordinates *are* the depiction basis."""
    return {
        "basis": "native",
        "template_id": None,
        "template_revision": None,
        "aligned_molblock_v3000": None,
        "rotate_quarters": 0,
        "flip_x": False,
        "flip_y": False,
    }


def _parse(molblock: str):
    """Parse a predicted Molfile, mapping every RDKit failure to a stable code."""
    from rdkit import Chem  # imported lazily: the provider protocol stays importable without RDKit

    if not isinstance(molblock, str) or "M  END" not in molblock:
        raise OcsrError(
            "decode_error",
            "the provider returned no Molfile block (missing 'M  END')",
            hint="the model output could not be decoded; retry the crop or report the image",
        )
    try:
        mol = Chem.MolFromMolBlock(molblock, sanitize=True, removeHs=False, strictParsing=True)
    except Exception as error:  # noqa: BLE001 - RDKit raises several unrelated types
        raise OcsrError("decode_error", f"the predicted Molfile is not parseable: {error}") from None
    if mol is None:
        raise OcsrError("decode_error", "the predicted Molfile is not parseable")
    if mol.GetNumAtoms() == 0:
        raise OcsrError("no_structure", "the prediction contains no atoms")
    if mol.GetNumConformers() == 0:
        raise OcsrError("decode_error", _NO_COORDS)
    return mol


def mol_from_molblock(
    molblock: str,
    *,
    source_crop_id: str | None = None,
    coordinate_origin: str = "ocsr",
) -> dict[str, Any]:
    """Return the frozen ``Mol`` payload for a predicted Molfile."""
    from rdkit import Chem

    mol = _parse(molblock)
    try:
        v3000 = Chem.MolToV3KMolBlock(mol)
    except Exception as error:  # noqa: BLE001 - conversion is total in practice
        raise OcsrError("decode_error", f"the predicted Molfile cannot be written as V3000: {error}") from None
    if "V3000" not in v3000 or "M  END" not in v3000:
        raise OcsrError("decode_error", "V3000 conversion produced an unusable block")
    return {
        "canonical_smiles": Chem.MolToSmiles(mol, isomericSmiles=True),
        "molblock_v3000": v3000,
        "coordinate_origin": coordinate_origin,
        "source_crop_id": source_crop_id,
        "depiction": depiction_payload(),
    }
