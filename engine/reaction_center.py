"""Graph-exact inverse [3+2] search for common 1,3-dipole families.

Supports:
- ``inverse_32_v1``: nitrone, nitrile_oxide (O-N-C-C-C product ring)
- ``inverse_32_v2``: azide (N-N-N-C-C), azomethine_ylide (C-N-C-C-C),
  nitrile_imine (N-N-C-C-C), carbonyl_ylide (C-O-C-C-C)

A constitutional correspondence is evidence about the two supplied graphs only.
Never use it to complete missing precursors, infer a yield, or assign stereochemistry.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from rdkit import Chem
from chemex.tools import mcs_solver as solver

CAP = 256
S, D, T = Chem.BondType.SINGLE, Chem.BondType.DOUBLE, Chem.BondType.TRIPLE

# (family, method, dipole SMARTS, product 5-ring atomic nums, dipole charge edits (pos0, pos1),
#  single_bonds_required ((i,j),...), cut_bonds ((i,j),...), promote_bonds ((i,j),...))
# Indices refer to ordered 5-ring path (p0, p1, p2, p3, p4).
_V1_DIPOLE = Chem.MolFromSmarts("[O-]-[N+]=,#[#6]")
_V2_SPECS = (
    (
        "azide",
        Chem.MolFromSmarts("[#7]=[#7+]=[#7-]"),
        (7, 7, 7, 6, 6),
        # p0=N(-), p1=N(+), p2=N(R), p3=C, p4=C: cut (p0,p4) & (p2,p3); promote (p1,p2) 1->2 & (p3,p4) +1; keep (p0,p1)=2
        ((0, 4), (2, 3), (1, 2)),
        ((0, 4), (2, 3)),
        ((1, 2), (3, 4)),
        ((0, -1), (1, 1)),
    ),
    (
        "nitrile_imine",
        Chem.MolFromSmarts("[#7-]-[N+]#[#6]"),
        (7, 7, 6, 6, 6),
        # p0=N(-), p1=N(+), p2=C, p3=C, p4=C: cut (p0,p4) & (p2,p3); promote (p1,p2) 2->3 & (p3,p4) +1
        ((0, 1), (0, 4), (2, 3)),
        ((0, 4), (2, 3)),
        ((1, 2), (3, 4)),
        ((0, -1), (1, 1)),
    ),
    (
        "azomethine_ylide",
        Chem.MolFromSmarts("[#6-]-[#7+]=[#6]"),
        (6, 7, 6, 6, 6),
        # p0=C(-), p1=N(+), p2=C, p3=C, p4=C: cut (p0,p4) & (p2,p3); promote (p1,p2) 1->2 & (p3,p4) +1
        ((0, 1), (0, 4), (2, 3)),
        ((0, 4), (2, 3)),
        ((1, 2), (3, 4)),
        ((0, -1), (1, 1)),
    ),
    (
        "carbonyl_ylide",
        Chem.MolFromSmarts("[#6-]-[#8+]=[#6]"),
        (6, 8, 6, 6, 6),
        # p0=C(-), p1=O(+), p2=C, p3=C, p4=C: cut (p0,p4) & (p2,p3); promote (p1,p2) 1->2 & (p3,p4) +1
        ((0, 1), (0, 4), (2, 3)),
        ((0, 4), (2, 3)),
        ((1, 2), (3, 4)),
        ((0, -1), (1, 1)),
    ),
)


@dataclass(frozen=True)
class Center:
    status: str
    family: str = ""
    maps: tuple = ()
    reactant_changes: tuple = ()
    formed: tuple = ()
    charge_changes: tuple = ()
    product_ring: tuple = ()
    method: str = "inverse_32_v1"

    def report(self):
        common = []
        if self.maps:
            common = [(i, j) for i, j in enumerate(self.maps[0]) if all(m[i] == j for m in self.maps)]
        return dict(
            method=self.method,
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


def _rings(mol, pattern=(8, 7, 6, 6, 6)):
    for ring in mol.GetRingInfo().AtomRings():
        if len(ring) != 5:
            continue
        for direction in (ring, ring[::-1]):
            for i in range(5):
                path = direction[i:] + direction[:i]
                if tuple(mol.GetAtomWithIdx(x).GetAtomicNum() for x in path) == pattern:
                    yield path


def _reverse_spec(mol, path, singles, cuts, promotes, charges, *, require_double_01=False):
    if any(mol.GetAtomWithIdx(k).GetFormalCharge() for k in path):
        return None
    edit = Chem.RWMol(mol)
    Chem.RemoveStereochemistry(edit)
    Chem.Kekulize(edit, clearAromaticFlags=True)
    for i, j in singles:
        bond = edit.GetBondBetweenAtoms(path[i], path[j])
        if bond is None or bond.GetBondType() != S:
            return None
    if require_double_01:
        b01 = edit.GetBondBetweenAtoms(path[0], path[1])
        if b01 is None or b01.GetBondType() != D:
            return None
    for i, j in cuts:
        edit.RemoveBond(path[i], path[j])
    for i, j in promotes:
        bond = edit.GetBondBetweenAtoms(path[i], path[j])
        if bond is None or bond.GetBondType() not in (S, D):
            return None
        bond.SetBondType(D if bond.GetBondType() == S else T)
    for i, chg in charges:
        edit.GetAtomWithIdx(path[i]).SetFormalCharge(chg)
    result = edit.GetMol()
    if Chem.SanitizeMol(result, catchErrors=True) != Chem.SanitizeFlags.SANITIZE_NONE:
        return None
    return result


def _reverse(mol, path):
    return _reverse_spec(
        mol, path, ((0, 1), (0, 4), (2, 3)), ((0, 4), (2, 3)), ((1, 2), (3, 4)), ((0, -1), (1, 1))
    )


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


def _search_family(left, right, *, family, method, ring_atoms, singles, cuts, promotes, charges):
    is_azide = family == "azide"
    candidates = {}
    for path in _rings(right, ring_atoms):
        try:
            reopened = _reverse_spec(
                right, path, singles, cuts, promotes, charges, require_double_01=is_azide
            )
        except (RuntimeError, ValueError):
            return Center("invalid_edit", method=method)
        if reopened is None:
            continue
        maps = reopened.GetSubstructMatches(left, uniquify=False, maxMatches=CAP + 1, useChirality=False)
        if len(maps) > CAP:
            return Center("truncated", method=method)
        p0, p1, p2, p3, p4 = path
        for m in maps:
            if not _exact(left, reopened, m):
                continue
            inv = {v: k for k, v in enumerate(m)}
            changes = []
            for i, j in promotes:
                a, b = path[i], path[j]
                order = int(left.GetBondBetweenAtoms(inv[a], inv[b]).GetBondTypeAsDouble())
                changes.append((*sorted((inv[a], inv[b])), order, order - 1))
            charge = tuple((inv[path[i]], chg, 0) for i, chg in charges)
            # Symmetric dipoles (C-N-C / C-O-C ylides) can reopen the exact same
            # two formed bonds in two resonance directions (p0<->p2 swapped).
            # Merge only identical formed-bond sets while keeping all maps for
            # conservative consensus mapping.
            if family in ("azomethine_ylide", "carbonyl_ylide"):
                formed_key = tuple(sorted((tuple(sorted((path[i], path[j]))) for i, j in cuts)))
                key = (formed_key, tuple(sorted(changes[1:])))
            else:
                key = (path, tuple(changes), charge)
            if key in candidates:
                candidates[key][1].append(m)
            else:
                if len(candidates) >= 1:
                    return Center("ambiguous", method=method)
                candidates[key] = ((path, tuple(changes), charge), [m])
    if not candidates:
        return Center("no_exact_edit", method=method)
    (path, changes, charge), maps = next(iter(candidates.values()))
    resolved_family = family
    if family == "v1":
        resolved_family = "nitrone" if changes[0][2] == 2 else "nitrile_oxide"
    formed = tuple((path[i], path[j]) for i, j in cuts)
    return Center("exact", resolved_family, tuple(maps), changes, formed, charge, path, method=method)


@lru_cache(maxsize=2048)
def identify(start, end):
    left = solver.molecule(start)
    has_v1 = left.HasSubstructMatch(_V1_DIPOLE)
    v2_hits = [spec for spec in _V2_SPECS if spec[1] is not None and left.HasSubstructMatch(spec[1])]
    if not has_v1 and not v2_hits:
        return Center("not_applicable")
    right = solver.molecule(end)
    if len(Chem.GetMolFrags(right)) != 1 or len(Chem.GetMolFrags(left)) > 2:
        return Center("unsupported_components")
    if left.GetNumAtoms() != right.GetNumAtoms() or left.GetNumBonds() + 2 != right.GetNumBonds():
        return Center("unbalanced")
    if any(a.GetAtomicNum() == 0 or a.HasQuery() for m in (left, right) for a in m.GetAtoms()):
        return Center("unsupported_atoms")
    if has_v1:
        v1 = _search_family(
            left,
            right,
            family="v1",
            method="inverse_32_v1",
            ring_atoms=(8, 7, 6, 6, 6),
            singles=((0, 1), (0, 4), (2, 3)),
            cuts=((0, 4), (2, 3)),
            promotes=((1, 2), (3, 4)),
            charges=((0, -1), (1, 1)),
        )
        if v1.status == "exact" or not v2_hits:
            return v1
    exact_hits = []
    fallback = None
    for family, _patt, ring_atoms, singles, cuts, promotes, charges in v2_hits:
        res = _search_family(
            left,
            right,
            family=family,
            method="inverse_32_v2",
            ring_atoms=ring_atoms,
            singles=singles,
            cuts=cuts,
            promotes=promotes,
            charges=charges,
        )
        if res.status == "exact":
            exact_hits.append(res)
        elif res.status in ("ambiguous", "truncated", "invalid_edit"):
            return res
        elif fallback is None:
            fallback = res
    if len(exact_hits) == 1:
        return exact_hits[0]
    if len(exact_hits) > 1:
        return Center("ambiguous", method="inverse_32_v2")
    return fallback or Center("no_exact_edit", method="inverse_32_v2")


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
