"""Shared paths and helpers for the ChemEx V0.1.5 real-literature benchmark.

V0.1.4 helpers are reused unchanged; this module only adds the V0.1.5 data roots and
RDKit structure-key helpers used by the scorers.  No scoring rule lives here.
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from benchmark.v014.common import (  # noqa: E402,F401
    append_jsonl,
    bytes_sha256,
    extract_json_object,
    maybe_number,
    read_json,
    relative,
    sha256_file,
    sha256_text,
    slug,
    utc_now,
    write_json,
)

DATA = REPO / "_data" / "v015"
DATASETS = REPO / "benchmark" / "datasets" / "v015"
RUNS = REPO / "benchmark" / "runs"
WORKSPACES = REPO / "tmp" / "v015-workspaces"
REPORTS = REPO / "benchmark" / "reports" / "v015"

CHEMEAGLE = DATA / "chemeagle" / "extracted"
OPENCHMIE = DATA / "openchemie"
REACTIONSEEK = DATA / "reactionseek"

PDF_DIR = CHEMEAGLE / "PDF_groundtruth"
GT_DIR = CHEMEAGLE / "GT"
IMAGE_DIR = CHEMEAGLE / "images"


def ensure_dirs() -> None:
    for path in (DATASETS, RUNS, WORKSPACES, REPORTS):
        path.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------
# Structure keys (RDKit).  A structure key is the canonical, stereo-aware SMILES
# with explicit hydrogens left alone; None when the input does not parse.
# ---------------------------------------------------------------------------
def canonical_smiles(smiles: str | None) -> str | None:
    if not smiles or not isinstance(smiles, str):
        return None
    from rdkit import Chem, RDLogger  # noqa: PLC0415

    RDLogger.DisableLog("rdApp.*")
    try:
        mol = Chem.MolFromSmiles(smiles)
        if mol is None:
            return None
        return Chem.MolToSmiles(mol, isomericSmiles=True)
    except Exception:  # noqa: BLE001
        return None


def structure_key(smiles: str | None, *, stereo: bool = True) -> str | None:
    """Connectivity-aware key: canonical SMILES; stereo optional."""
    if not smiles or not isinstance(smiles, str):
        return None
    from rdkit import Chem, RDLogger  # noqa: PLC0415

    RDLogger.DisableLog("rdApp.*")
    try:
        mol = Chem.MolFromSmiles(smiles)
        if mol is None:
            return None
        if not stereo:
            Chem.RemoveStereochemistry(mol)
        return Chem.MolToSmiles(mol, isomericSmiles=stereo)
    except Exception:  # noqa: BLE001
        return None


def side_key(smiles_list) -> str | None:
    """Order-independent key for one reaction side (set of molecules)."""
    if not isinstance(smiles_list, (list, tuple)) or not smiles_list:
        return None
    keys = [structure_key(item) for item in smiles_list]
    if any(key is None for key in keys):
        return None
    return ".".join(sorted(keys))


def normalize_dummy_smiles(smiles: str | None) -> str | None:
    """Canonicalise a Markush SMILES, mapping every dummy to [*:1]-style labels.

    Gold templates use unlabelled ``*`` (OpenChemIE) or ``[1*]`` (ChemEAGLE); we compare
    templates after normalising all attachment dummies to a single label so the comparison
    is about the core + number of attachment points, not the vendor's dummy convention.
    """
    if not smiles or not isinstance(smiles, str):
        return None
    import re as _re

    text = smiles
    text = _re.sub(r"\[\d+\*\]", "[*:1]", text)
    text = _re.sub(r"\[\*\]", "[*:1]", text)
    # bare '*' inside SMILES (never inside brackets after the substitutions above)
    text = _re.sub(r"(?<!\[)\*(?!\])", "[*:1]", text)
    return structure_key(text)


def template_key(smiles: str | None) -> str | None:
    """Canonical Markush key that PRESERVES dummy labels.

    ``[1*]`` (isotope convention) and ``[*:1]`` (map-number convention) become the same atom;
    a single unlabelled ``*`` becomes label 1.  Multiple unlabelled dummies stay distinct
    ``[*]`` atoms so an intentionally ambiguous template does not collide with a labelled one.
    """
    if not smiles or not isinstance(smiles, str):
        return None
    from rdkit import Chem, RDLogger  # noqa: PLC0415

    RDLogger.DisableLog("rdApp.*")
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        return None
    dummies = [atom for atom in mol.GetAtoms() if atom.GetAtomicNum() == 0]
    for atom in dummies:
        isotope = atom.GetIsotope()
        map_num = atom.GetAtomMapNum()
        if map_num:
            atom.SetIsotope(0)
            continue
        if isotope:
            atom.SetAtomMapNum(isotope)
            atom.SetIsotope(0)
        elif len(dummies) == 1:
            atom.SetAtomMapNum(1)
    return Chem.MolToSmiles(mol, isomericSmiles=True)
