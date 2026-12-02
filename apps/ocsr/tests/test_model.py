"""Real MolScribe gate (``pytest -m model``).

These tests are the *only* place a real checkpoint is exercised. When the
package or the checkpoint is not deployed they skip with the exact reason that
``MolScribeProvider.availability()`` reports — never a fake pass, never a
placeholder structure.

Deployment (recorded in ``docs/chemex-v2/status/W2-D.md``): install the pinned
``molscribe`` wheel, put the checkpoint file somewhere stable and set
``CHEMEX_OCSR_CHECKPOINT`` to it.
"""

from __future__ import annotations

import pytest

from apps.ocsr.imaging import canonical_png, decode_image
from apps.ocsr.provider import CHECKPOINT_ENV, MolScribeProvider, sha256_hex

pytestmark = pytest.mark.model


def _drawing_png(smiles: str = "CC(=O)Oc1ccccc1C(=O)O") -> bytes:
    """A real 2D structure drawing (RDKit), used as the frozen single-molecule image."""
    from rdkit import Chem
    from rdkit.Chem import AllChem
    from rdkit.Chem.Draw import rdMolDraw2D

    mol = Chem.MolFromSmiles(smiles)
    AllChem.Compute2DCoords(mol)
    drawer = rdMolDraw2D.MolDraw2DCairo(320, 240)
    rdMolDraw2D.PrepareAndDrawMolecule(drawer, mol)
    drawer.FinishDrawing()
    return drawer.GetDrawingText()


def _require_checkpoint() -> None:
    usable, reason = MolScribeProvider.availability()
    if usable:
        return
    reason = reason.strip()
    if reason.lower().startswith("molscribe checkpoint unavailable"):
        pytest.skip(reason)
    pytest.skip(f"molscribe checkpoint unavailable: {reason}")


def test_checkpoint_is_reported_precisely() -> None:
    _require_checkpoint()
    usable, reason = MolScribeProvider.availability()
    assert usable is True
    assert "checkpoint" in reason


def test_real_model_outputs_readable_v3000_with_predicted_coordinates() -> None:
    _require_checkpoint()
    from rdkit import Chem

    payload = _drawing_png()
    candidate = MolScribeProvider().predict(payload)

    assert candidate.provider == "molscribe"
    assert candidate.input_sha256 == sha256_hex(canonical_png(decode_image(payload)))
    assert candidate.structure["coordinate_origin"] == "ocsr"
    assert candidate.confidence is None or 0.0 <= candidate.confidence <= 1.0

    mol = Chem.MolFromMolBlock(candidate.structure["molblock_v3000"])
    assert mol is not None and mol.GetNumAtoms() > 0
    conformer = mol.GetConformer()
    positions = {
        (round(conformer.GetAtomPosition(index).x, 3), round(conformer.GetAtomPosition(index).y, 3))
        for index in range(mol.GetNumAtoms())
    }
    assert len(positions) > 1, "the model must return a non-empty 2D depiction"


def test_service_uses_the_real_provider_end_to_end() -> None:
    _require_checkpoint()
    from apps.ocsr import recognize_image

    payload = _drawing_png("c1ccccc1O")
    candidate = recognize_image(payload)
    assert candidate.provider == "molscribe"
    assert candidate.structure["canonical_smiles"]
    assert not any("stub_provider" in warning for warning in candidate.warnings)
    assert any("ocsr_input: image" in warning for warning in candidate.warnings)


def test_checkpoint_env_name_is_frozen() -> None:
    assert CHECKPOINT_ENV == "CHEMEX_OCSR_CHECKPOINT"
