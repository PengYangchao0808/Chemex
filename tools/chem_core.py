from __future__ import annotations
from typing import Any
from rdkit import Chem
from rdkit.Chem import rdChemReactions, rdFMCS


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
# ---------------------------------------------------------------------------
# General reaction analysis: RDKit MCS seed + reaction-centre graph difference
# ---------------------------------------------------------------------------
#
# analyze_reaction_general complements the retro-[3+2] template helpers above.
# It accepts any reactant/product pair (or a full reaction SMILES), seeds an
# atom mapping with rdFMCS.FindMCS, extends that mapping over the remaining
# fragments with further MCS rounds (plus a conservative same-element pairing
# for residual atoms), and reports the graph difference as bond and ring
# changes.  Existing retro-[3+2] templates keep priority for isoxazoline /
# isoxazolidine / isoxazole products when the supplied reactants match the
# retro-disconnection (mapping_source='retro_template').

_GENERAL_STATUS_FLAGS = {
    "invalid_input": "MCS_INVALID_INPUT",
    "invalid_smiles": "MCS_INVALID_SMILES",
    "missing_reactants": "MCS_MISSING_REACTANTS",
    "missing_products": "MCS_MISSING_PRODUCTS",
    "no_common_scaffold": "MCS_NO_COMMON_SCAFFOLD",
    "mcs_failed": "MCS_FAILED",
    "mcs_timeout": "MCS_TIMEOUT",
}


def _general_base_result() -> dict[str, Any]:
    """Empty result carrying every key analyze_reaction_general may return."""
    return {
        "ok": False,
        "status": "error",
        "error": None,
        "warnings": [],
        "flags": [],
        "mapping_source": None,
        "method": None,
        "reactants": [],
        "products": [],
        "reaction_smiles": None,
        "agents": [],
        "formed_bonds": [],
        "broken_bonds": [],
        "bond_order_changes": [],
        "formed_ring_sizes": [],
        "target_carbocycle_sizes": [],
        "new_rings": [],
        "broken_rings": [],
        "broken_ring_sizes": [],
        "mcs_smarts": None,
        "mcs_atoms": [],
        "mcs_num_atoms": 0,
        "mcs_num_bonds": 0,
        "mcs_canceled": False,
        "mcs_coverage": {"reactants": 0.0, "products": 0.0},
        "mapping_coverage": {"reactants": 0.0, "products": 0.0},
        "mcs_match_counts": None,
        "mcs_extension_rounds": [],
        "ambiguous": None,
        "match_count": None,
        "dipole": None,
        "partner": None,
        "retro_template": None,
        "dipole_class": None,
        "dipolarophile_class": None,
        "author_ring_description": None,
        "ring_assignment": None,
        "atom_mapping": [],
        "unmatched_reactant_atoms": [],
        "unmatched_product_atoms": [],
        "atom_balance_ok": None,
        "atom_balance": None,
        "structure": None,
        "analysis": None,
        "notes": [],
    }


class _GeneralInputError(ValueError):
    def __init__(self, status: str, message: str) -> None:
        super().__init__(message)
        self.status = status


def _general_quiet_logs():
    """Best-effort RDKit log silencer for invalid-SMILES probes."""
    try:
        from rdkit.rdBase import BlockLogs
        return BlockLogs()
    except Exception:  # pragma: no cover - RDKit without BlockLogs
        from contextlib import nullcontext
        return nullcontext()


def _general_extract_tokens(value: Any, *, side: str) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, (str, Chem.Mol)):
        return [value]
    if isinstance(value, (list, tuple)):
        out: list[Any] = []
        for item in value:
            if isinstance(item, dict):
                item = item.get("smiles")
            if item is None:
                continue
            if isinstance(item, (str, Chem.Mol)):
                out.append(item)
            else:
                raise _GeneralInputError("invalid_input", f"{side} entries must be SMILES strings or RDKit Mol objects; got {type(item).__name__}")
        return out
    raise _GeneralInputError("invalid_input", f"{side} must be a SMILES string, an RDKit Mol, or a list/tuple of them; got {type(value).__name__}")


def _general_split_reaction(text: str) -> tuple[str, str, str]:
    if ">>" in text:
        if text.count(">>") != 1:
            raise _GeneralInputError("invalid_input", "reaction SMILES must contain exactly one '>>'")
        left, right = text.split(">>", 1)
        return left, "", right
    if text.count(">") == 2:
        left, middle, right = text.split(">")
        return left, middle, right
    raise _GeneralInputError("invalid_input", "reaction SMILES must contain '>>' (reactants>>products) or 'reactants>agents>products'")


def _general_flatten_tokens(tokens: list[Any]) -> list[Any]:
    out: list[Any] = []
    for token in tokens:
        if isinstance(token, str):
            out.extend(part.strip() for part in token.split(".") if part.strip())
        else:
            out.append(token)
    return out


def _general_canonicalise_tokens(tokens: list[Any], *, side: str) -> tuple[list[str], list[Chem.Mol]]:
    canonical: list[str] = []
    mols: list[Chem.Mol] = []
    for number, token in enumerate(tokens, start=1):
        if isinstance(token, Chem.Mol):
            try:
                smi = _canonical_smiles(Chem.Mol(token))
            except Exception as exc:
                raise _GeneralInputError("invalid_smiles", f"{side} molecule #{number} could not be canonicalised: {exc}") from exc
            label = f"{side} molecule #{number}"
        else:
            raw = str(token).strip()
            with _general_quiet_logs():
                parsed = Chem.MolFromSmiles(raw)
            if parsed is None:
                raise _GeneralInputError("invalid_smiles", f"{side} SMILES #{number} is not valid: {raw!r}")
            smi = _canonical_smiles(parsed)
            label = f"{side} SMILES #{number} ({raw!r})"
        with _general_quiet_logs():
            mol = Chem.MolFromSmiles(smi)
        if not smi or mol is None:
            raise _GeneralInputError("invalid_smiles", f"{label} could not be re-parsed after canonicalisation")
        canonical.append(smi)
        mols.append(mol)
    return canonical, mols


def _general_prepare_reaction(reactants_smiles: Any, products_smiles: Any) -> dict[str, Any]:
    warnings: list[str] = []
    agents: list[str] = []
    reaction_text: str | None = None

    if isinstance(reactants_smiles, str) and ">" in reactants_smiles:
        reaction_text = reactants_smiles
    elif (
        products_smiles is None
        and isinstance(reactants_smiles, (list, tuple))
        and len(reactants_smiles) == 1
        and isinstance(reactants_smiles[0], str)
        and ">" in reactants_smiles[0]
    ):
        reaction_text = reactants_smiles[0]

    if reaction_text is not None:
        left, middle, right = _general_split_reaction(reaction_text)
        agents = [part.strip() for part in middle.split(".") if part.strip()]
        if products_smiles is not None:
            warnings.append(
                "products_smiles was ignored because reactants_smiles is a complete reaction SMILES; "
                "pass either a reaction SMILES or separate reactants/products."
            )
        reactant_tokens = _general_extract_tokens(left, side="reactants_smiles")
        product_tokens = _general_extract_tokens(right, side="products_smiles")
    else:
        reactant_tokens = _general_extract_tokens(reactants_smiles, side="reactants_smiles")
        product_tokens = _general_extract_tokens(products_smiles, side="products_smiles")

    reactant_tokens = _general_flatten_tokens(reactant_tokens)
    product_tokens = _general_flatten_tokens(product_tokens)
    if not reactant_tokens:
        raise _GeneralInputError("missing_reactants", "No reactant components were supplied.")
    if not product_tokens:
        raise _GeneralInputError(
            "missing_products",
            "products_smiles is required unless reactants_smiles is a full reaction SMILES ('reactants>>products').",
        )

    reactants, reactant_mols = _general_canonicalise_tokens(reactant_tokens, side="reactants")
    products, product_mols = _general_canonicalise_tokens(product_tokens, side="products")
    return {
        "reactants": reactants,
        "products": products,
        "reactant_mols": reactant_mols,
        "product_mols": product_mols,
        "agents": agents,
        "warnings": warnings,
    }


def _general_combine(mols: list[Chem.Mol]) -> Chem.Mol:
    combined = Chem.Mol(mols[0])
    for mol in mols[1:]:
        combined = Chem.CombineMols(combined, mol)
    return combined


def _general_offsets(mols: list[Chem.Mol]) -> list[int]:
    offsets: list[int] = []
    cursor = 0
    for mol in mols:
        offsets.append(cursor)
        cursor += mol.GetNumAtoms()
    return offsets


def _general_bond_order(bond: Chem.Bond) -> float | int:
    order = _ORDER.get(bond.GetBondType())
    if order is not None:
        return order
    try:
        return float(bond.GetBondTypeAsDouble())
    except Exception:
        return 0.0


def _general_bond_map(mol: Chem.Mol) -> dict[tuple[int, int], float | int]:
    out: dict[tuple[int, int], float | int] = {}
    for bond in mol.GetBonds():
        i, j = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        out[(i, j) if i < j else (j, i)] = _general_bond_order(bond)
    return out


def _general_ring_sets(mols: list[Chem.Mol], offsets: list[int]) -> list[frozenset[int]]:
    rings: list[frozenset[int]] = []
    for mol, offset in zip(mols, offsets):
        for ring in mol.GetRingInfo().AtomRings():
            rings.append(frozenset(int(i) + offset for i in ring))
    return rings


def _general_subset_mol(mol: Chem.Mol, keep: list[int]) -> tuple[Chem.Mol, list[int]]:
    """Return a molecule containing only keep atoms and the local->flat atom map."""
    keep_sorted = sorted(keep)
    work = Chem.Mol(mol)
    try:
        Chem.Kekulize(work, clearAromaticFlags=True)
    except Exception:
        pass
    rw = Chem.RWMol(work)
    for idx in sorted(set(range(mol.GetNumAtoms())) - set(keep_sorted), reverse=True):
        rw.RemoveAtom(idx)
    subset = rw.GetMol()
    try:
        Chem.SanitizeMol(subset)
    except Exception:
        try:
            Chem.SanitizeMol(subset, catchErrors=True)
        except Exception:
            pass
    return subset, keep_sorted
