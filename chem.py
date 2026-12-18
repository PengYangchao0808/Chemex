from __future__ import annotations
from typing import Any
from rdkit import Chem
from rdkit.Chem import rdChemReactions

# Cycloadduct rings from nitrone + alkyne (4-isoxazoline) or alkene (isoxazolidine).
ISOX_RE = Chem.MolFromSmarts("[O;R]1-[N;R]-[C;R]-[C;R]=[C;R]-1")
ISOX_SAT_RE = Chem.MolFromSmarts("[O;R]1[N;R][C;R][C;R][C;R]1")
# Nitrile oxide [3+2] cycloadducts: 2-isoxazoline (alkene) and aromatic isoxazole (alkyne).
ISOX_2_RE = Chem.MolFromSmarts("[O;R]1-[N;R]=[C;R]-[C;R]-[C;R]-1")
ISOX_AROMATIC_RE = Chem.MolFromSmarts("[o;r5]1[n;r5][c;r5][c;r5][c;r5]1")
_ORDER = {Chem.BondType.SINGLE: 1, Chem.BondType.DOUBLE: 2, Chem.BondType.TRIPLE: 3, Chem.BondType.AROMATIC: 1.5}
_DIPOLE_CLASSES = {
    "nitrone": "nitrone (RDKit retro-[3+2] template)",
    "nitrile_oxide": "nitrile_oxide (RDKit retro-[3+2] template)",
}


def _copy_submol(mol: Chem.Mol, atom_ids: set[int]) -> Chem.RWMol:
    rw = Chem.RWMol(mol)
    for idx in sorted(set(range(mol.GetNumAtoms())) - atom_ids, reverse=True):
        rw.RemoveAtom(idx)
    return rw


def _atom_by_map(mol: Chem.Mol, mapnum: int) -> Chem.Atom:
    return next(a for a in mol.GetAtoms() if a.GetAtomMapNum() == mapnum)


def _ring_sets(mol: Chem.Mol) -> set[frozenset[int]]:
    return {frozenset(mol.GetAtomWithIdx(int(i)).GetAtomMapNum() for i in ring) for ring in mol.GetRingInfo().AtomRings()}


def _bond_map(mol: Chem.Mol) -> dict[tuple[int, int], float]:
    out = {}
    for bond in mol.GetBonds():
        key = tuple(sorted((bond.GetBeginAtom().GetAtomMapNum(), bond.GetEndAtom().GetAtomMapNum())))
        out[key] = _ORDER.get(bond.GetBondType(), float(bond.GetBondTypeAsDouble()))
    return out


def _analyse(reactants: list[Chem.Mol], product: Chem.Mol) -> dict[str, Any]:
    symbols = {a.GetAtomMapNum(): a.GetSymbol() for a in product.GetAtoms()}
    rb, reactant_rings = {}, set()
    for mol in reactants:
        rb.update(_bond_map(mol))
        reactant_rings |= _ring_sets(mol)
    pb = _bond_map(product)
    formed, broken = [], []
    for (i, j), order in sorted(pb.items()):
        if (i, j) not in rb:
            formed.append({"atoms": [i, j], "symbols": [symbols[i], symbols[j]], "order": order})
    for (i, j), order in sorted(rb.items()):
        after = pb.get((i, j))
        if after is None or after < order:
            broken.append({"atoms": [i, j], "symbols": [symbols[i], symbols[j]], "from_order": order, "to_order": after})
    new_rings = sorted((len(r), sorted(symbols[m] for m in r)) for r in _ring_sets(product) - reactant_rings)
    return {
        "formed_bonds": formed,
        "broken_bonds": broken,
        "formed_ring_sizes": sorted({n for n, _ in new_rings}),
        "target_carbocycle_sizes": sorted({n for n, syms in new_rings if all(s == "C" for s in syms)}),
        "new_rings": [{"size": n, "elements": syms} for n, syms in new_rings],
    }


def _canonical_smiles(mol: Chem.Mol) -> str:
    """Canonical SMILES with all atom-map numbers cleared (maps are bookkeeping only)."""
    copy = Chem.Mol(mol)
    for atom in copy.GetAtoms():
        atom.SetAtomMapNum(0)
    return Chem.MolToSmiles(copy, isomericSmiles=True)


def _complete(
    product_smiles: str,
    pattern: Chem.Mol,
    partner: str,
    partner_bond: Chem.BondType,
    *,
    dipole: str = "nitrone",
    dipole_bond: Chem.BondType = Chem.BondType.DOUBLE,
    kekulize: bool = False,
) -> dict[str, Any] | None:
    """Retro-[3+2] graph mapping for a five-membered O/N cycloadduct.

    ``pattern`` must order the five ring atoms as (O, N, C3, C4, C5) where C3 is
    the dipole carbon (nitrone C=N or nitrile-oxide C#N) and (C4, C5) is the
    dipolarophile C=C/C#C.  Cutting O-C5 and C3-C4 regenerates the dipole and
    the dipolarophile: nitrone C=N (dipole_bond DOUBLE) or nitrile oxide C#N
    (TRIPLE); partner C#C (TRIPLE) or C=C (DOUBLE).

    ``kekulize=True`` is for aromatic isoxazoles: the aromatic pattern is matched
    before Kekulisation, the graph surgery + bond analysis use the Kekule copy,
    and the reported product SMILES stays in RDKit's canonical aromatic form.
    """
    mol0 = Chem.MolFromSmiles(product_smiles)
    if mol0 is None:
        return None
    work = Chem.Mol(mol0)
    if kekulize:
        try:
            Chem.Kekulize(work, clearAromaticFlags=True)
        except Exception:
            return None
        matches = mol0.GetSubstructMatches(pattern, uniquify=True)
    else:
        matches = work.GetSubstructMatches(pattern, uniquify=True)
    if not matches:
        return None
    for i, atom in enumerate(work.GetAtoms()):
        atom.SetAtomMapNum(i + 1)
    o, n, c3, c2, c1 = matches[0]
    cut = {work.GetBondBetweenAtoms(o, c1).GetIdx(), work.GetBondBetweenAtoms(c3, c2).GetIdx()}
    adj = {i: [] for i in range(work.GetNumAtoms())}
    for b in work.GetBonds():
        if b.GetIdx() in cut:
            continue
        i, j = b.GetBeginAtomIdx(), b.GetEndAtomIdx()
        adj[i].append(j)
        adj[j].append(i)
    seen = {o}
    stack = [o]
    while stack:
        i = stack.pop()
        for j in adj[i]:
            if j not in seen:
                seen.add(j)
                stack.append(j)
    try:
        if len(seen) == work.GetNumAtoms():
            # Intramolecular/tethered cycloaddition: cutting ring bonds leaves one
            # connected dipole-dipolarophile molecule.
            rw = Chem.RWMol(work)
            for a, b in ((o, c1), (c3, c2)):
                rw.RemoveBond(a, b)
            an, ao, ac3 = rw.GetAtomWithIdx(n), rw.GetAtomWithIdx(o), rw.GetAtomWithIdx(c3)
            rw.GetBondBetweenAtoms(n, c3).SetBondType(dipole_bond)
            an.SetFormalCharge(1)
            ao.SetFormalCharge(-1)
            rw.GetBondBetweenAtoms(c1, c2).SetBondType(partner_bond)
            react = rw.GetMol()
            prod = Chem.Mol(work)
            Chem.SanitizeMol(react)
            Chem.SanitizeMol(prod)
            rs = _canonical_smiles(react)
            ps = _canonical_smiles(mol0)
            rxn_smiles = f"{rs}>>{ps}"
            reactant_smiles = [rs]
            reactants = [react]
        else:
            nit_rw = _copy_submol(work, seen)
            alk_rw = _copy_submol(work, set(range(work.GetNumAtoms())) - seen)
            an, ao, ac3 = _atom_by_map(nit_rw, n + 1), _atom_by_map(nit_rw, o + 1), _atom_by_map(nit_rw, c3 + 1)
            nit_rw.GetBondBetweenAtoms(an.GetIdx(), ac3.GetIdx()).SetBondType(dipole_bond)
            an.SetFormalCharge(1)
            ao.SetFormalCharge(-1)
            a1, a2 = _atom_by_map(alk_rw, c1 + 1), _atom_by_map(alk_rw, c2 + 1)
            alk_rw.GetBondBetweenAtoms(a1.GetIdx(), a2.GetIdx()).SetBondType(partner_bond)
            nitrone, partner_mol = nit_rw.GetMol(), alk_rw.GetMol()
            prod = Chem.Mol(work)
            Chem.SanitizeMol(nitrone)
            Chem.SanitizeMol(partner_mol)
            Chem.SanitizeMol(prod)
            ns, alks, ps = _canonical_smiles(nitrone), _canonical_smiles(partner_mol), _canonical_smiles(mol0)
            rxn_smiles = f"{ns}.{alks}>>{ps}"
            reactant_smiles = [ns, alks]
            reactants = [nitrone, partner_mol]
        if rdChemReactions.ReactionFromSmarts(rxn_smiles, useSmiles=True) is None:
            return None
        # Re-sanitisation re-aromatises rings.  For the aromatic isoxazole branch the
        # reactants were built from the Kekule copy, so compare bonds on Kekule copies
        # of *both* sides (otherwise aromatic 1.5 vs Kekule 1/2 looks like bond changes
        # all over the phenyl substituents).
        if kekulize:
            kek = []
            for mol in reactants + [prod]:
                copy = Chem.Mol(mol)
                Chem.Kekulize(copy, clearAromaticFlags=True)
                kek.append(copy)
            analysis = _analyse(kek[:-1], kek[-1])
        else:
            analysis = _analyse(reactants, prod)
    except Exception:
        return None
    ambiguous = len(matches) > 1
    flags = ["RING_ASSIGNMENT_AUTO_DERIVED"] + (["RING_ASSIGNMENT_AMBIGUOUS"] if ambiguous else [])
    ring_text = (f"RDKit retro-[3+2] graph mapping ({'ambiguous: ' if ambiguous else ''}{dipole} + {partner}): "
                 f"formed bonds={len(analysis['formed_bonds'])}, broken/order-changed bonds={len(analysis['broken_bonds'])}, "
                 f"formed rings={analysis['formed_ring_sizes']}, new carbocycles={analysis['target_carbocycle_sizes']}. Auto-derived; requires human review.")
    structure = {
        "reaction_smiles": rxn_smiles,
        "products": [ps],
        "reactants": reactant_smiles,
        "dipole_class": _DIPOLE_CLASSES[dipole],
        "dipolarophile_class": f"{partner} (RDKit retro-[3+2] template)",
        "formed_bonds": analysis["formed_bonds"],
        "broken_bonds": analysis["broken_bonds"],
        "formed_ring_sizes": analysis["formed_ring_sizes"],
        "target_carbocycle_sizes": analysis["target_carbocycle_sizes"],
        "author_ring_description": "Not extracted; ring fields are computed by RDKit retro-template graph analysis.",
        "ring_assignment": ring_text,
    }
    return {"structure": structure, "flags": flags, "match_count": len(matches), "ambiguous": ambiguous,
            "analysis": analysis, "partner": partner, "dipole": dipole, "product_smiles": ps}


def complete_isoxazoline(product_smiles: str) -> dict[str, Any] | None:
    """Nitrone [3+2] retro: 4-isoxazoline (alkyne) or isoxazolidine (alkene)."""
    return _complete(product_smiles, ISOX_RE, "alkyne", Chem.BondType.TRIPLE) or _complete(product_smiles, ISOX_SAT_RE, "alkene", Chem.BondType.DOUBLE)


def complete_nitrile_oxide(product_smiles: str) -> dict[str, Any] | None:
    """Nitrile oxide [3+2] retro: 2-isoxazoline (alkene) or aromatic isoxazole (alkyne)."""
    return (
        _complete(product_smiles, ISOX_2_RE, "alkene", Chem.BondType.DOUBLE, dipole="nitrile_oxide", dipole_bond=Chem.BondType.TRIPLE)
        or _complete(product_smiles, ISOX_AROMATIC_RE, "alkyne", Chem.BondType.TRIPLE, dipole="nitrile_oxide", dipole_bond=Chem.BondType.TRIPLE, kekulize=True)
    )


def analyse_reaction(reaction_smiles: str) -> dict[str, Any] | None:
    if not isinstance(reaction_smiles, str) or reaction_smiles.count(">>") != 1:
        return None
    products = [x for x in reaction_smiles.split(">>", 1)[1].split(".") if x]
    if not products:
        return None
    completed = complete_isoxazoline(products[0]) or complete_nitrile_oxide(products[0])
    if not completed:
        return None
    out = {k: completed["structure"][k] for k in ("formed_bonds", "broken_bonds", "formed_ring_sizes", "target_carbocycle_sizes", "ring_assignment")}
    out["flags"] = completed["flags"]
    out["method"] = "rdkit_graph_template_" + completed["partner"]
    out["dipole_class"] = completed["structure"]["dipole_class"]
    out["dipolarophile_class"] = completed["structure"]["dipolarophile_class"]
    return out
