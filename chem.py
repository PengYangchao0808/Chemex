from __future__ import annotations
from typing import Any
from rdkit import Chem
from rdkit.Chem import rdChemReactions
# Cycloadduct rings from nitrone + alkyne (4-isoxazoline) or alkene (isoxazolidine).
ISOX_RE = Chem.MolFromSmarts("[O;R]1-[N;R]-[C;R]-[C;R]=[C;R]-1")
ISOX_SAT_RE = Chem.MolFromSmarts("[O;R]1[N;R][C;R][C;R][C;R]1")
_ORDER = {Chem.BondType.SINGLE: 1, Chem.BondType.DOUBLE: 2, Chem.BondType.TRIPLE: 3, Chem.BondType.AROMATIC: 1.5}
def _copy_submol(mol: Chem.Mol, atom_ids: set[int]) -> Chem.RWMol:
    rw = Chem.RWMol(mol)
    for idx in sorted(set(range(mol.GetNumAtoms())) - atom_ids, reverse=True): rw.RemoveAtom(idx)
    return rw
def _atom_by_map(mol: Chem.Mol, mapnum: int) -> Chem.Atom: return next(a for a in mol.GetAtoms() if a.GetAtomMapNum() == mapnum)
def _ring_sets(mol: Chem.Mol) -> set[frozenset[int]]: return {frozenset(mol.GetAtomWithIdx(int(i)).GetAtomMapNum() for i in ring) for ring in mol.GetRingInfo().AtomRings()}
def _bond_map(mol: Chem.Mol) -> dict[tuple[int, int], float]:
    out = {}
    for bond in mol.GetBonds():
        key = tuple(sorted((bond.GetBeginAtom().GetAtomMapNum(), bond.GetEndAtom().GetAtomMapNum())))
        out[key] = _ORDER.get(bond.GetBondType(), float(bond.GetBondTypeAsDouble()))
    return out
def _analyse(reactants: list[Chem.Mol], product: Chem.Mol) -> dict[str, Any]:
    symbols = {a.GetAtomMapNum(): a.GetSymbol() for a in product.GetAtoms()}
    rb, reactant_rings = {}, set()
    for mol in reactants: rb.update(_bond_map(mol)); reactant_rings |= _ring_sets(mol)
    pb = _bond_map(product); formed, broken = [], []
    for (i, j), order in sorted(pb.items()):
        if (i, j) not in rb: formed.append({"atoms": [i, j], "symbols": [symbols[i], symbols[j]], "order": order})
    for (i, j), order in sorted(rb.items()):
        after = pb.get((i, j))
        if after is None or after < order:
            broken.append({"atoms": [i, j], "symbols": [symbols[i], symbols[j]], "from_order": order, "to_order": after})
    new_rings = sorted((len(r), sorted(symbols[m] for m in r)) for r in _ring_sets(product) - reactant_rings)
    return {"formed_bonds": formed, "broken_bonds": broken, "formed_ring_sizes": sorted({n for n, _ in new_rings}), "target_carbocycle_sizes": sorted({n for n, syms in new_rings if all(s == "C" for s in syms)}), "new_rings": [{"size": n, "elements": syms} for n, syms in new_rings]}
def _complete(product_smiles: str, pattern: Chem.Mol, partner: str, partner_bond: Chem.BondType) -> dict[str, Any] | None:
    mol0 = Chem.MolFromSmiles(product_smiles)
    if mol0 is None: return None
    matches = mol0.GetSubstructMatches(pattern, uniquify=True)
    if not matches: return None
    for i, atom in enumerate(mol0.GetAtoms()): atom.SetAtomMapNum(i + 1)
    o, n, c3, c2, c1 = matches[0]
    cut = {mol0.GetBondBetweenAtoms(o, c1).GetIdx(), mol0.GetBondBetweenAtoms(c3, c2).GetIdx()}
    adj = {i: [] for i in range(mol0.GetNumAtoms())}
    for b in mol0.GetBonds():
        if b.GetIdx() in cut: continue
        i, j = b.GetBeginAtomIdx(), b.GetEndAtomIdx(); adj[i].append(j); adj[j].append(i)
    seen = {o}; stack = [o]
    while stack:
        i = stack.pop()
        for j in adj[i]:
            if j not in seen: seen.add(j); stack.append(j)
    try:
        if len(seen) == mol0.GetNumAtoms():
            # Intramolecular/tethered cycloaddition: cutting ring bonds leaves one connected nitrone-alkene/alkyne.
            rw = Chem.RWMol(mol0)
            for a, b in ((o, c1), (c3, c2)): rw.RemoveBond(a, b)
            an, ao, ac3 = rw.GetAtomWithIdx(n), rw.GetAtomWithIdx(o), rw.GetAtomWithIdx(c3)
            rw.GetBondBetweenAtoms(n, c3).SetBondType(Chem.BondType.DOUBLE); an.SetFormalCharge(1); ao.SetFormalCharge(-1)
            rw.GetBondBetweenAtoms(c1, c2).SetBondType(partner_bond)
            react = rw.GetMol(); Chem.SanitizeMol(react); prod = Chem.Mol(mol0); Chem.SanitizeMol(prod)
            ru = Chem.Mol(react); pu = Chem.Mol(prod)
            for m in (ru, pu):
                for a in m.GetAtoms(): a.SetAtomMapNum(0)
            rs, ps = Chem.MolToSmiles(ru, isomericSmiles=True), Chem.MolToSmiles(pu, isomericSmiles=True)
            rxn_smiles = f"{rs}>>{ps}"; reactant_smiles = [rs]; reactants = [react]
        else:
            nit_rw = _copy_submol(mol0, seen); alk_rw = _copy_submol(mol0, set(range(mol0.GetNumAtoms())) - seen)
            an, ao, ac3 = _atom_by_map(nit_rw, n + 1), _atom_by_map(nit_rw, o + 1), _atom_by_map(nit_rw, c3 + 1)
            nit_rw.GetBondBetweenAtoms(an.GetIdx(), ac3.GetIdx()).SetBondType(Chem.BondType.DOUBLE); an.SetFormalCharge(1); ao.SetFormalCharge(-1)
            a1, a2 = _atom_by_map(alk_rw, c1 + 1), _atom_by_map(alk_rw, c2 + 1)
            alk_rw.GetBondBetweenAtoms(a1.GetIdx(), a2.GetIdx()).SetBondType(partner_bond)
            nitrone, partner_mol = nit_rw.GetMol(), alk_rw.GetMol(); prod = Chem.Mol(mol0)
            Chem.SanitizeMol(nitrone); Chem.SanitizeMol(partner_mol); Chem.SanitizeMol(prod)
            nu, pu_m, pp = Chem.Mol(nitrone), Chem.Mol(partner_mol), Chem.Mol(prod)
            for m in (nu, pu_m, pp):
                for a in m.GetAtoms(): a.SetAtomMapNum(0)
            ns, alks, ps = (Chem.MolToSmiles(m, isomericSmiles=True) for m in (nu, pu_m, pp))
            rxn_smiles = f"{ns}.{alks}>>{ps}"; reactant_smiles = [ns, alks]; reactants = [nitrone, partner_mol]
        if rdChemReactions.ReactionFromSmarts(rxn_smiles, useSmiles=True) is None: return None
        analysis = _analyse(reactants, prod)
    except Exception: return None
    ambiguous = len(matches) > 1
    flags = ["RING_ASSIGNMENT_AUTO_DERIVED"] + (["RING_ASSIGNMENT_AMBIGUOUS"] if ambiguous else [])
    ring_text = (f"RDKit retro-[3+2] graph mapping ({'ambiguous: ' if ambiguous else ''}nitrone + {partner}): "
                 f"formed bonds={len(analysis['formed_bonds'])}, broken/order-changed bonds={len(analysis['broken_bonds'])}, "
                 f"formed rings={analysis['formed_ring_sizes']}, new carbocycles={analysis['target_carbocycle_sizes']}. Auto-derived; requires human review.")
    structure = {"reaction_smiles": rxn_smiles, "products": [ps], "reactants": reactant_smiles, "dipole_class": "nitrone (RDKit retro-[3+2] template)", "dipolarophile_class": f"{partner} (RDKit retro-[3+2] template)", "formed_bonds": analysis["formed_bonds"], "broken_bonds": analysis["broken_bonds"], "formed_ring_sizes": analysis["formed_ring_sizes"], "target_carbocycle_sizes": analysis["target_carbocycle_sizes"], "author_ring_description": "Not extracted; ring fields are computed by RDKit retro-template graph analysis.", "ring_assignment": ring_text}
    return {"structure": structure, "flags": flags, "match_count": len(matches), "ambiguous": ambiguous, "analysis": analysis, "partner": partner, "product_smiles": ps}
def complete_isoxazoline(product_smiles: str) -> dict[str, Any] | None:
    return _complete(product_smiles, ISOX_RE, "alkyne", Chem.BondType.TRIPLE) or _complete(product_smiles, ISOX_SAT_RE, "alkene", Chem.BondType.DOUBLE)
def analyse_reaction(reaction_smiles: str) -> dict[str, Any] | None:
    if not isinstance(reaction_smiles, str) or reaction_smiles.count(">>") != 1: return None
    products = [x for x in reaction_smiles.split(">>", 1)[1].split(".") if x]
    completed = complete_isoxazoline(products[0]) if products else None
    if not completed: return None
    out = {k: completed["structure"][k] for k in ("formed_bonds", "broken_bonds", "formed_ring_sizes", "target_carbocycle_sizes", "ring_assignment")}
    out["flags"] = completed["flags"]; out["method"] = "rdkit_graph_template_" + completed["partner"]
    return out
