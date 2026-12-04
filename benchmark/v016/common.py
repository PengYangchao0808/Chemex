"""Shared paths and helpers for the ChemEx V0.1.6 reconstruction / document-index work.

V0.1.5 already owns the datasets, the frozen splits and the scorers; V0.1.6 adds no new data
root.  This module only points at the V0.1.6 artefact roots and re-exports the V0.1.5 helpers so
new modules never re-implement a structure key.
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from benchmark.v015.common import (  # noqa: E402,F401
    CHEMEAGLE,
    DATA,
    DATASETS as DATASETS_V015,
    GT_DIR,
    IMAGE_DIR,
    OPENCHMIE,
    PDF_DIR,
    REACTIONSEEK,
    REPORTS as REPORTS_V015,
    RUNS,
    WORKSPACES as WORKSPACES_V015,
    canonical_smiles,
    side_key,
    structure_key,
    template_key,
)

DATA_V016 = REPO / "_data" / "v016"
DATASETS = REPO / "benchmark" / "datasets" / "v016"
REPORTS = REPO / "benchmark" / "reports" / "v016"
WORKSPACES = REPO / "tmp" / "v016-workspaces"
CACHE = DATA_V016 / "cache"

SKILL_SCRIPTS = REPO / "skills" / "chemdata" / "scripts"


def ensure_dirs() -> None:
    for path in (DATA_V016, DATASETS, REPORTS, WORKSPACES, CACHE):
        path.mkdir(parents=True, exist_ok=True)


def skill_imports():
    """Import the skill scripts package (rgroup/reconstruct) from the plugin tree."""
    if str(SKILL_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SKILL_SCRIPTS))
    import rgroup  # noqa: PLC0415
    import reconstruct  # noqa: PLC0415

    return rgroup, reconstruct


# ---------------------------------------------------------------------------
# Molecule helpers used by every V0.1.6 reconstruction module.  Explicit
# hydrogens are stripped for comparison so a template written as ``*N([H])``
# and a concrete structure written as ``NC`` compare equal.
# ---------------------------------------------------------------------------
def mol_of(smiles: str):
    from rdkit import Chem, RDLogger  # noqa: PLC0415

    RDLogger.DisableLog("rdApp.*")
    if not smiles or not isinstance(smiles, str):
        return None
    try:
        return Chem.MolFromSmiles(smiles)
    except Exception:  # noqa: BLE001
        return None


def mol_key(mol, *, stereo: bool = True) -> str | None:
    """Canonical key of an RDKit mol with explicit hydrogens removed."""
    from rdkit import Chem, RDLogger  # noqa: PLC0415

    RDLogger.DisableLog("rdApp.*")
    if mol is None:
        return None
    work = Chem.Mol(mol)
    try:
        work = Chem.RemoveHs(work)
    except Exception:  # noqa: BLE001 - a mol with no explicit H is already fine
        pass
    try:
        Chem.SanitizeMol(work)
    except Exception:  # noqa: BLE001
        pass
    if not stereo:
        Chem.RemoveStereochemistry(work)
    try:
        return Chem.MolToSmiles(work, isomericSmiles=stereo)
    except Exception:  # noqa: BLE001
        return None


def smiles_key(smiles: str | None, *, stereo: bool = True) -> str | None:
    return mol_key(mol_of(smiles or ""), stereo=stereo)
