"""Conservative stereo comparisons on embeddings of the selected strict MCS."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from itertools import product

from rdkit import Chem

from chemex.tools import mcs_solver as solver

CAP = 64
NO_ATOM = 2**32 - 1
TETRA = "Atom_Tetrahedral"
DOUBLE = "Bond_Double"


@dataclass(frozen=True)
class Site:
    kind: str
    index: int
    specified: bool
    descriptor: str
    controls: tuple[int, ...]


@lru_cache(maxsize=2048)
def sites(smiles):
    mol = solver.molecule(smiles)
    records = []
    for f in Chem.FindPotentialStereo(mol):
        kind, idx = str(f.type), int(f.centeredOn)
        specified = str(f.specified) == "Specified"
        controls, descriptor = tuple(f.controllingAtoms), str(f.descriptor)
        if kind == TETRA:
            atom = mol.GetAtomWithIdx(idx)
            # GetChiralTag is defined in bond iteration order. FindPotentialStereo's
            # descriptor may use an internal ranking unrelated to input atom order.
            controls = tuple(n.GetIdx() for n in atom.GetNeighbors())
            descriptor = str(atom.GetChiralTag())
        elif kind == DOUBLE and specified:
            bond = mol.GetBondWithIdx(idx)
            refs = tuple(bond.GetStereoAtoms())
            if len(refs) == 2:
                sides = []
                for atom, ref in zip((bond.GetBeginAtom(), bond.GetEndAtom()), refs):
                    rest = [
                        n.GetIdx()
                        for n in atom.GetNeighbors()
                        if n.GetIdx() not in (bond.GetOtherAtomIdx(atom.GetIdx()), ref)
                    ]
                    sides.extend([ref, rest[0] if rest else NO_ATOM])
                controls = tuple(sides)
                descriptor = {
                    "STEREOE": "Bond_Trans",
                    "STEREOZ": "Bond_Cis",
                    "STEREOTRANS": "Bond_Trans",
                    "STEREOCIS": "Bond_Cis",
                }.get(str(bond.GetStereo()), "Unknown")
            else:
                descriptor = "Unknown"
        records.append(Site(kind, idx, specified, descriptor, controls))
    return tuple(records)


def _parity(source, target):
    if len(source) != len(target) or set(source) != set(target) or len(set(source)) != len(source):
        return None
    indices = [target.index(x) for x in source]
    return sum(i > j for k, i in enumerate(indices) for j in indices[k + 1 :]) % 2


def _controls(site, mapping):
    return tuple(NO_ATOM if i == NO_ATOM else mapping.get(i) for i in site.controls)


def _same_environment(a, b, mapping):
    # Every substituent must be mapped and retain its bond. No blanket exemption
    # for atoms just because they lie outside the MCS.
    if (a.GetFormalCharge(), a.GetIsotope(), a.GetTotalNumHs()) != (
        b.GetFormalCharge(),
        b.GetIsotope(),
        b.GetTotalNumHs(),
    ):
        return False
    old = {(mapping.get(x.GetOtherAtomIdx(a.GetIdx())), x.GetBondType()) for x in a.GetBonds()}
    new = {(x.GetOtherAtomIdx(b.GetIdx()), x.GetBondType()) for x in b.GetBonds()}
    return old == new


def _compare(site, left, right, other, mapping):
    # RDKit descriptors refer to an ordered list of controlling atoms.
    # Align that order before testing parity, independent of CIP priority.
    if site.kind == TETRA:
        a = site.index
        b = mapping.get(a)
        if b is None:
            return None
        target = other.get((TETRA, b))
        if not target or not _same_environment(left.GetAtomWithIdx(a), right.GetAtomWithIdx(b), mapping):
            return None
        parity = _parity(_controls(site, mapping), target.controls)
        change = dict(kind="tetrahedral", start_atom=a, end_atom=b)
        descriptors = {"CHI_TETRAHEDRAL_CW", "CHI_TETRAHEDRAL_CCW"}
    elif site.kind == DOUBLE:
        bond = left.GetBondWithIdx(site.index)
        a, c = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        if a not in mapping or c not in mapping:
            return None
        b, d = mapping[a], mapping[c]
        end = right.GetBondBetweenAtoms(b, d)
        if end is None or end.GetBondType() != Chem.BondType.DOUBLE:
            return None
        target = other.get((DOUBLE, end.GetIdx()))
        if not target or len(target.controls) != 4 or len(site.controls) != 4:
            return None
        for i, j in ((a, b), (c, d)):
            if not _same_environment(left.GetAtomWithIdx(i), right.GetAtomWithIdx(j), mapping):
                return None
        ctrl = _controls(site, mapping)
        if end.GetBeginAtomIdx() != b:
            ctrl = ctrl[2:] + ctrl[:2]
        x = _parity(ctrl[:2], target.controls[:2])
        y = _parity(ctrl[2:], target.controls[2:])
        if x is None or y is None:
            return None
        parity = x ^ y
        change = dict(kind="double_bond", start_bond=sorted((a, c)), end_bond=sorted((b, d)))
        descriptors = {"Bond_Cis", "Bond_Trans"}
    else:
        return None
    if (
        not target.specified
        or parity is None
        or site.descriptor not in descriptors
        or target.descriptor not in descriptors
    ):
        return None
    change.update(start=site.descriptor, end=target.descriptor)
    changed = (site.descriptor != target.descriptor) ^ bool(parity)
    return changed, change


def evaluate(left, right, before, after, result, query, center=None):
    protected = [s for s in before if s.specified]
    lock = dict(
        passed=None,
        status="pending",
        search_status=result.status,
        mcs_atoms=result.atoms if query else 0,
        protected_sites=len(protected),
        assigned_product_sites=sum(s.specified for s in after),
        checked_sites=0,
        locked_tetrahedral_centers=0,
        non_reaction_stereo_changed=[],
        changed_tetrahedral=[],
        changed_double_bonds=[],
        reason_codes=[],
        embedding_counts=[],
        mapping_status="unavailable",
    )
    direct = center is not None and center.status == "exact"
    if direct:
        changed = {(i, j) for i, j, old, new in center.reactant_changes if (old, new) == (2, 1)}

        def consumed(site):
            if site.kind != DOUBLE:
                return False
            bond = left.GetBondWithIdx(site.index)
            return tuple(sorted((bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()))) in changed

        lock.update(
            search_status="exact_edit",
            mapping_status="covered",
            consumed_stereo_bonds=[s.index for s in protected if consumed(s)],
        )
        protected = [s for s in protected if not consumed(s)]
        lock["protected_sites"] = len(protected)
        if not protected:
            lock.update(
                status="not_applicable",
                passed=True,
                note="Only assigned double bonds consumed by the exact graph edits are exempt. Product stereo requires separate audit.",
            )
            return lock
    if not protected:
        lock.update(
            status="not_applicable",
            passed=True,
            mapping_status="not_required",
            note="No assigned substrate stereo to preserve. Unassigned sites are audited separately.",
        )
        return lock
    if not direct and query is None:
        lock["reason_codes"] = ["MCS_" + result.status.upper()]
        return lock
    if direct:
        mappings = [dict(enumerate(m)) for m in center.maps]
        lock["embedding_counts"] = [len(mappings)]
    else:
        lhs, rhs = (
            m.GetSubstructMatches(query, uniquify=False, maxMatches=CAP + 1) for m in (left, right)
        )
        lock["embedding_counts"] = [len(lhs), len(rhs)]
        if max(len(lhs), len(rhs)) > CAP or len(lhs) * len(rhs) > 512:
            lock.update(mapping_status="truncated", reason_codes=["MCS_MAPPING_TRUNCATED"])
            return lock
        mappings = [dict(zip(a, b)) for a, b in product(lhs, rhs)]
    other = {(s.kind, s.index): s for s in after}
    unresolved, flips = set(), []
    for site in protected:
        choices = set()
        observations = []
        for mapping in mappings:
            compared = _compare(site, left, right, other, mapping)
            if compared is None:
                choices.add(None)
            else:
                flipped, record = compared
                # Distinct target sites or conflicting parities require review.
                choices.add((record.get("end_atom"), tuple(record.get("end_bond", ())), flipped))
                observations.append(compared)
        if len(choices) > 1:
            unresolved.add("MCS_AMBIGUOUS")
        elif not observations:
            unresolved.add("MCS_PROTECTED_SITE_UNCOVERED")
        else:
            lock["checked_sites"] += 1
            changed, record = observations[0]
            if changed:
                flips.append(record)
            elif site.kind == TETRA:
                lock["locked_tetrahedral_centers"] += 1
    lock.update(
        mapping_status="partial" if unresolved else "covered",
        reason_codes=sorted(unresolved),
        non_reaction_stereo_changed=flips,
        changed_tetrahedral=[x for x in flips if x["kind"] == "tetrahedral"],
        changed_double_bonds=[x for x in flips if x["kind"] == "double_bond"],
        note="Remote sites checked over every exact edit mapping."
        if direct
        else "Coverage and parity refer to embeddings of the selected MCS only.",
    )
    if flips:
        lock.update(status="fail", passed=False)
    elif not unresolved:
        lock.update(status="pass", passed=True)
    return lock
