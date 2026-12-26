"""Versioned strict endpoint search. No DB, candidate selection or stereo verdicts."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
import json
from rdkit import Chem, rdBase
from rdkit.Chem import rdFMCS

POLICY = (
    "fmcs-1",
    "CompareElements",
    "CompareOrder",
    "maxBonds",
    "ringOnly:atoms+bonds",
    "complete:atoms+bonds",
    "firstSMARTS",
    rdBase.rdkitVersion,
    rdBase.rdkitBuild,
)


@dataclass(frozen=True)
class Request:
    left: str
    right: str
    timeout: int
    purpose: str = "stereo_lock"
    # Optional participant lengths distinguish salt SMILES from separate molecules.
    boundaries: tuple = ()

    def __post_init__(self):
        if type(self.timeout) is not int or not 0 < self.timeout <= 2**32 - 1:
            raise ValueError("MCS timeout must be a positive number of seconds")
        if self.purpose not in ("stereo_lock", "diff_endpoints"):
            raise ValueError("Unsupported MCS purpose")

    @property
    def key(self):
        # Never canonicalize or sort here. Atom indices refer to the ordered inputs.
        payload = json.dumps(
            [POLICY, self.purpose, self.left, self.right, self.timeout, self.boundaries],
            ensure_ascii=True,
            separators=(",", ":"),
        )
        return sha256(payload.encode("ascii")).hexdigest()


@dataclass(frozen=True)
class Result:
    status: str
    smarts: str = ""
    atoms: int = 0
    bonds: int = 0


@lru_cache(maxsize=2048)
def _parsed(smiles):
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        raise ValueError("Invalid MCS input")
    Chem.SanitizeMol(mol)
    return mol


def molecule(smiles):
    # CIP and graph operations may write computed properties on an RDKit Mol.
    return Chem.Mol(_parsed(smiles))


def matches(result, left, right):
    if result.status != "completed" or not result.smarts or result.atoms <= 0:
        return None, (), ()
    q = Chem.MolFromSmarts(result.smarts)
    if q is None or (q.GetNumAtoms(), q.GetNumBonds()) != (result.atoms, result.bonds):
        return None, (), ()
    a, b = left.GetSubstructMatch(q), right.GetSubstructMatch(q)
    if len(a) != result.atoms or len(b) != result.atoms:
        return None, (), ()
    return q, a, b


def valid(request, result):
    if result.status != "completed":
        return False
    return matches(result, molecule(request.left), molecule(request.right))[0] is not None


def search(left, right, timeout):
    if not left.GetNumAtoms() or not right.GetNumAtoms():
        return Result("no_match")
    p = rdFMCS.MCSParameters()
    p.AtomTyper = rdFMCS.AtomCompare.CompareElements
    p.BondTyper = rdFMCS.BondCompare.CompareOrder
    p.MaximizeBonds = True
    for settings in (p.AtomCompareParameters, p.BondCompareParameters):
        settings.RingMatchesRingOnly = True
        settings.CompleteRingsOnly = True
    p.Timeout = timeout
    r = rdFMCS.FindMCS([left, right], p)
    if r.canceled:
        # A partial result can look like a full mapping. Never expose it as one.
        return Result("canceled")
    if not r.numAtoms:
        return Result("no_match")
    candidate = Result("completed", r.smartsString, r.numAtoms, r.numBonds)
    if matches(candidate, left, right)[0] is None:
        return Result("invalid")
    return candidate


def solve(request):
    try:
        return search(molecule(request.left), molecule(request.right), request.timeout)
    except MemoryError:
        return Result("resource_exhausted")
    except (ValueError, OverflowError, RuntimeError):
        return Result("error")
