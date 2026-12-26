"""Graph-exact inverse [3+2] search for nitrone / nitrile oxide dipoles.

A constitutional correspondence is evidence about the two supplied graphs only.
Never use it to complete missing precursors, infer a yield, or assign stereochemistry.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from rdkit import Chem
from chemex.tools import mcs_solver as solver

CAP = 256
DIPOLE = Chem.MolFromSmarts("[O-]-[N+]=,#[#6]")
S, D, T = Chem.BondType.SINGLE, Chem.BondType.DOUBLE, Chem.BondType.TRIPLE


@dataclass(frozen=True)
class Center:
    status: str
    family: str = ""
    maps: tuple = ()
    reactant_changes: tuple = ()
    formed: tuple = ()
    charge_changes: tuple = ()
    product_ring: tuple = ()

    def report(self):
        common = []
        if self.maps:
            common = [(i, j) for i, j in enumerate(self.maps[0]) if all(m[i] == j for m in self.maps)]
        return dict(
            method="inverse_32_v1",
            status=self.status,
            family=self.family or None,
            embeddings=len(self.maps),
            consensus_atom_map=[list(x) for x in common],
            index_basis="ordered_input_zero_based",
            mapped_atom_count=len(common),
            reactant_bond_order_changes=[list(x) for x in self.reactant_changes],
            product_formed_bonds=[list(x) for x in self.formed],
            reactant_charge_changes=[list(x) for x in self.charge_changes],
            product_ring=list(self.product_ring),
        )


def _rings(mol):
    for ring in mol.GetRingInfo().AtomRings():
        if len(ring) != 5:
            continue
        for direction in (ring, ring[::-1]):
            for i in range(5):
                path = direction[i:] + direction[:i]
                if tuple(mol.GetAtomWithIdx(x).GetAtomicNum() for x in path) == (8, 7, 6, 6, 6):
                    yield path


def _reverse(mol, path):
    o, n, c, a, b = path
    if any(mol.GetAtomWithIdx(k).GetFormalCharge() for k in path):
        return None
    edit = Chem.RWMol(mol)
    Chem.RemoveStereochemistry(edit)
    Chem.Kekulize(edit, clearAromaticFlags=True)
    if any(edit.GetBondBetweenAtoms(i, j).GetBondType() != S for i, j in ((o, n), (o, b), (c, a))):
        return None
    edit.RemoveBond(o, b)
    edit.RemoveBond(c, a)
    for i, j in ((n, c), (a, b)):
        bond = edit.GetBondBetweenAtoms(i, j)
        if bond.GetBondType() not in (S, D):
            return None
        bond.SetBondType(D if bond.GetBondType() == S else T)
    edit.GetAtomWithIdx(o).SetFormalCharge(-1)
    edit.GetAtomWithIdx(n).SetFormalCharge(1)
    result = edit.GetMol()
    if Chem.SanitizeMol(result, catchErrors=True) != Chem.SanitizeFlags.SANITIZE_NONE:
        return None
    return result


def _identity(atom):
    return (
        atom.GetAtomicNum(),
        atom.GetIsotope(),
        atom.GetFormalCharge(),
        atom.GetTotalNumHs(),
        atom.GetIsAromatic(),
        atom.GetNumRadicalElectrons(),
        atom.GetAtomMapNum(),
    )


def _exact(left, reopened, mapping):
    if any(
        _identity(a) != _identity(reopened.GetAtomWithIdx(mapping[a.GetIdx()])) for a in left.GetAtoms()
    ):
        return False
    for bond in left.GetBonds():
        other = reopened.GetBondBetweenAtoms(
            mapping[bond.GetBeginAtomIdx()], mapping[bond.GetEndAtomIdx()]
        )
        if not other or other.GetBondType() != bond.GetBondType():
            return False
    return True


@lru_cache(maxsize=2048)
def identify(start, end):
    left = solver.molecule(start)
    if not left.HasSubstructMatch(DIPOLE):
        return Center("not_applicable")
    right = solver.molecule(end)
    if len(Chem.GetMolFrags(right)) != 1 or len(Chem.GetMolFrags(left)) > 2:
        return Center("unsupported_components")
    if left.GetNumAtoms() != right.GetNumAtoms() or left.GetNumBonds() + 2 != right.GetNumBonds():
        return Center("unbalanced")
    if any(a.GetAtomicNum() == 0 or a.HasQuery() for m in (left, right) for a in m.GetAtoms()):
        return Center("unsupported_atoms")
    candidates = {}
    for path in _rings(right):
        try:
            reopened = _reverse(right, path)
        except (RuntimeError, ValueError):
            return Center("invalid_edit")
        if reopened is None:
            continue
        maps = reopened.GetSubstructMatches(left, uniquify=False, maxMatches=CAP + 1, useChirality=False)
        if len(maps) > CAP:
            return Center("truncated")
        o, n, c, a, b = path
        for m in maps:
            if not _exact(left, reopened, m):
                continue
            inv = {v: k for k, v in enumerate(m)}
            changes = []
            for i, j in ((n, c), (a, b)):
                order = int(left.GetBondBetweenAtoms(inv[i], inv[j]).GetBondTypeAsDouble())
                changes.append((*sorted((inv[i], inv[j])), order, order - 1))
            charge = ((inv[o], -1, 0), (inv[n], 1, 0))
            key = (path, tuple(changes), charge)
            candidates.setdefault(key, []).append(m)
            if len(candidates) > 1:
                return Center("ambiguous")
    if not candidates:
        return Center("no_exact_edit")
    (path, changes, charge), maps = next(iter(candidates.items()))
    o, n, c, a, b = path
    family = "nitrone" if changes[0][2] == 2 else "nitrile_oxide"
    return Center("exact", family, tuple(maps), changes, ((o, b), (c, a)), charge, path)


def map_reaction(start: str, end: str) -> dict:
    """Return a conservative consensus map and a separate complete constitutional witness."""
    center = identify(start, end)
    report = center.report()
    report.update(mapped_reaction_smiles=None, complete_atom_map=False)
    if center.status != "exact":
        return report
    left, right = solver.molecule(start), solver.molecule(end)
    if any(atom.GetAtomMapNum() for m in (left, right) for atom in m.GetAtoms()):
        # The raw inputs may already have non-unique or reserved IDs. Preserve them.
        report["export_warning"] = "INPUT_ALREADY_NUMBERED"
        return report
    for i, j in report["consensus_atom_map"]:
        left.GetAtomWithIdx(i).SetAtomMapNum(i + 1)
        right.GetAtomWithIdx(j).SetAtomMapNum(i + 1)
    report.update(
        mapped_reaction_smiles=">>".join(Chem.MolToSmiles(m, canonical=False) for m in (left, right)),
        complete_atom_map=report["mapped_atom_count"] == left.GetNumAtoms(),
    )
    # Take a single valid isomorphism. Selecting each ambiguous pair independently
    # can map two atoms to the same target or break connectivity. Never feed this
    # illustrative choice back into stereo protection or evidence validation.
    witness = min(center.maps)
    for i, j in enumerate(witness):
        left.GetAtomWithIdx(i).SetAtomMapNum(i + 1)
        right.GetAtomWithIdx(j).SetAtomMapNum(i + 1)
    report.update(
        representative_smiles=">>".join(Chem.MolToSmiles(m, canonical=False) for m in (left, right)),
        representative_indices=list(witness),
        alternative_targets={
            str(i): sorted({m[i] for m in center.maps})
            for i, j in enumerate(witness)
            if any(m[i] != j for m in center.maps)
        },
        representative_scope="one constitutional embedding in input order, not a stereo assignment",
    )
    return report


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reaction", help="ordered left>>right reaction SMILES")
    args = parser.parse_args()
    if args.reaction.count(">>") != 1:
        parser.error("expected left>>right")
    try:
        print(json.dumps(map_reaction(*args.reaction.split(">>")), indent=2))
    except (RuntimeError, ValueError):
        parser.error("invalid molecule")
