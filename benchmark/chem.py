"""Thin RDKit wrapper used by the adapters and scorers.  Fails closed, never guesses.

RDKit is available in the project interpreter (2026.03.3).  If it is missing every function returns
"unparseable" instead of silently comparing raw strings, so a broken environment lowers the score
rather than inflating it.
"""

from __future__ import annotations

import functools
import re
from collections import Counter

try:  # pragma: no cover - import environment dependent
    from rdkit import Chem, RDLogger

    RDLogger.DisableLog("rdApp.*")
    RDKIT_AVAILABLE = True
    RDKIT_VERSION = Chem.rdBase.rdkitVersion if hasattr(Chem, "rdBase") else "unknown"
except Exception:  # pragma: no cover
    Chem = None  # type: ignore[assignment]
    RDKIT_AVAILABLE = False
    RDKIT_VERSION = "unavailable"

_ATOM_MAP = re.compile(r"\[([A-Za-z][A-Za-z0-9@+\-\[\]().=#%/\\$:]*?):(\d+)\]")


def strip_atom_maps(smiles: str) -> str:
    """Remove ``:n`` atom-map labels from bracket atoms without touching stereo."""
    if not smiles:
        return smiles

    def _sub(match: re.Match) -> str:
        return f"[{match.group(1)}]"

    return _ATOM_MAP.sub(_sub, smiles)


def has_atom_maps(smiles: str) -> bool:
    return bool(_ATOM_MAP.search(smiles or ""))


@functools.lru_cache(maxsize=100_000)
def canonical(smiles: str, isomeric: bool = True) -> str | None:
    """Canonical SMILES, or None when RDKit cannot parse the string (fail closed)."""
    if not smiles or not isinstance(smiles, str):
        return None
    if not RDKIT_AVAILABLE:
        return None
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        return None
    if not isomeric:
        Chem.RemoveStereochemistry(mol)
    return Chem.MolToSmiles(mol, isomericSmiles=isomeric, canonical=True)


def canonical_fragment_set(smiles: str, isomeric: bool = True) -> Counter | None:
    """Multiset of canonical components of a dot-separated SMILES (order independent)."""
    if not smiles:
        return None
    parts = [p for p in smiles.split(".") if p]
    canon = [canonical(p, isomeric=isomeric) for p in parts]
    if not parts or any(c is None for c in canon):
        return None
    return Counter(canon)


def split_reaction(reaction_smiles: str) -> tuple[str, str, str] | None:
    """Split ``reactants>agents>products``; ``reactants>>products`` is accepted too."""
    if not reaction_smiles or not isinstance(reaction_smiles, str):
        return None
    parts = reaction_smiles.split(">")
    if len(parts) == 3:
        return parts[0], parts[1], parts[2]
    if len(parts) == 2:
        return parts[0], "", parts[1]
    return None


def reaction_components(reaction_smiles: str, isomeric: bool = True, include_agents: bool = False):
    """(reactant Counter, product Counter, agent Counter|None) or None when unparseable."""
    split = split_reaction(reaction_smiles)
    if split is None:
        return None
    reactants, agents, products = split
    r = canonical_fragment_set(reactants, isomeric=isomeric)
    p = canonical_fragment_set(products, isomeric=isomeric)
    if r is None or p is None:
        return None
    a = None
    if include_agents and agents:
        a = canonical_fragment_set(agents, isomeric=isomeric)
        if a is None:
            return None
    return r, p, a


def reaction_signature(reaction_smiles: str, mode: str = "strict") -> tuple | None:
    """Comparable, order-independent reaction signature; None == unparseable (fail closed)."""
    if mode not in ("strict", "connectivity"):
        raise ValueError(f"unknown reaction comparison mode {mode!r}")
    isomeric = mode == "strict"
    components = reaction_components(reaction_smiles, isomeric=isomeric, include_agents=False)
    if components is None:
        return None
    r, p, _ = components
    return (tuple(sorted(r.elements())), tuple(sorted(p.elements())))


def reaction_smiles_from_parts(reactants: list[str], products: list[str], agents: list[str] | None = None) -> str | None:
    """Build a reaction SMILES from component SMILES, preserving stereo and existing atom maps."""
    r = [s for s in reactants if s]
    p = [s for s in products if s]
    if not r or not p:
        return None
    a = [s for s in (agents or []) if s]
    return f"{'.'.join(r)}>{'.'.join(a)}>{'.'.join(p)}"
