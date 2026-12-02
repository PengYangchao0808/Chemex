"""Fixtures for the W2-A depiction gate (``apps/local/tests/w2_depiction``).

Everything is generated from SMILES with RDKit so the gate is reproducible on a
machine with no fixture files, and every molblock used as "document data" is a
real V3000 block written by RDKit — never hand-edited text.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest
from rdkit import Chem
from rdkit.Chem import AllChem

from chemex_local.depiction.molblocks import DEFAULT_DEPICTION, mol_to_v3k

NATIVE_SMILES = "C[C@H](N)C(=O)O"

#: Sentinel so ``molblock=None`` can mean "no molblock at all" in fixtures.
AUTO = object()


def _drawn(smiles: str) -> Chem.Mol:
    """A molecule with 2D coordinates, wedge bonds and assigned stereo."""
    mol = Chem.MolFromSmiles(smiles)
    assert mol is not None, smiles
    AllChem.Compute2DCoords(mol)
    Chem.WedgeMolBonds(mol, mol.GetConformer())
    Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
    return mol


@pytest.fixture()
def drawn():
    return _drawn


@pytest.fixture()
def depiction() -> dict[str, Any]:
    return copy.deepcopy(DEFAULT_DEPICTION)


@pytest.fixture()
def make_molblock(drawn):
    def build(smiles: str) -> str:
        return mol_to_v3k(drawn(smiles))

    return build


@pytest.fixture()
def make_structure(make_molblock, depiction):
    def build(
        smiles: str | None = None,
        *,
        molblock: Any = AUTO,
        origin: str = "document",
        overrides: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if molblock is AUTO:
            molblock = make_molblock(smiles) if smiles else None
        structure: dict[str, Any] = {
            "canonical_smiles": Chem.MolToSmiles(Chem.MolFromSmiles(smiles)) if smiles else None,
            "molblock_v3000": molblock,
            "coordinate_origin": origin,
            "source_crop_id": None,
            "depiction": copy.deepcopy(depiction),
        }
        structure.update(overrides or {})
        return structure

    return build


@pytest.fixture()
def make_template(make_molblock):
    def build(
        smiles: str,
        *,
        template_id: str = "tpl-1",
        revision: int = 1,
        scope_label: str = "Scheme 1",
        role: str = "substrate",
        molblock: str | None = None,
    ) -> dict[str, Any]:
        return {
            "template_id": template_id,
            "revision": revision,
            "scope_label": scope_label,
            "role": role,
            "source_reaction_id": "rxn-source",
            "source_participant_id": "part-source",
            "source_crop_id": "crop-source",
            "molblock_v3000": molblock if molblock is not None else make_molblock(smiles),
            "created_by": "reviewer",
            "created_at": "2026-12-01T00:00:00Z",
        }

    return build


class PaperStateStub:
    """Duck-typed ``chemex_local.workspace.projection.PaperState``."""

    def __init__(self, paper: dict[str, Any] | None, reactions: dict[str, Any]) -> None:
        self.paper = paper
        self.reactions = reactions


class WorkspaceStub:
    """Duck-typed ``Workspace`` exposing only ``paper_state``."""

    def __init__(self, paper: dict[str, Any] | None, reactions: dict[str, Any]) -> None:
        self._state = PaperStateStub(paper, reactions)

    def paper_state(self, ref: dict[str, str]) -> PaperStateStub:  # noqa: ARG002
        return self._state


@pytest.fixture()
def workspace_stub():
    return WorkspaceStub


@pytest.fixture()
def make_client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from chemex_local.api.errors import install_error_handlers
    from chemex_local.depiction.routes import register_depiction_routes

    def build(workspace: Any = None) -> TestClient:
        app = FastAPI()
        install_error_handlers(app)
        register_depiction_routes(app, workspace)
        return TestClient(app)

    return build


@pytest.fixture()
def make_reaction_state(make_structure):
    """A reaction row shaped like the V2 projection (``Field<Mol>`` participants)."""

    def build(
        smiles: str,
        *,
        scope_label: str = "Scheme 1",
        role: str = "substrate",
        templates: list[dict[str, Any]] | None = None,
    ) -> WorkspaceStub:
        structure = make_structure(smiles)
        reaction = {
            "reaction_id": "rxn-1",
            "scope_label": scope_label,
            "reactants": [
                {
                    "participant_id": "part-1",
                    "role": role,
                    "label": "1a",
                    "structure": {"state": "reported", "value": structure, "origin": "experiment"},
                    "equivalents": {"state": "not_reported", "value": None, "origin": "unknown"},
                }
            ],
            "reagents": [],
            "products": [],
        }
        paper = {
            "project_id": "proj-1",
            "paper_id": "paper-1",
            "templates": templates or [],
        }
        return WorkspaceStub(paper, {"rxn-1": reaction})

    return build
