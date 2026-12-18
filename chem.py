from __future__ import annotations
from collections import Counter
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


def _general_score_pair(
    rm: tuple[int, ...],
    pm: tuple[int, ...],
    *,
    rsym: list[str],
    psym: list[str],
    rnbr: list[set[int]],
    pnbr: list[set[int]],
    rbonds: dict[tuple[int, int], float | int],
    pbonds: dict[tuple[int, int], float | int],
) -> float:
    """Chemical plausibility score for one MCS match pair (higher is better)."""
    rset = set(rm)
    pset = set(pm)
    keep = changed = broken = formed = 0
    size = len(rm)
    for a in range(size):
        for b in range(a + 1, size):
            ra, rb_ = rm[a], rm[b]
            pa, pb_ = pm[a], pm[b]
            rkey = (ra, rb_) if ra < rb_ else (rb_, ra)
            pkey = (pa, pb_) if pa < pb_ else (pb_, pa)
            rorder = rbonds.get(rkey)
            porder = pbonds.get(pkey)
            if rorder is not None and porder is not None:
                if rorder == porder:
                    keep += 1
                else:
                    changed += 1
            elif rorder is not None:
                broken += 1
            elif porder is not None:
                formed += 1
    environment = 0.0
    for ri, pi in zip(rm, pm):
        rext = [rsym[n] for n in rnbr[ri] if n not in rset]
        pext = [psym[n] for n in pnbr[pi] if n not in pset]
        rcount = Counter(rext)
        pcount = Counter(pext)
        overlap = sum((rcount & pcount).values())
        environment += 0.75 * overlap - 0.5 * abs(len(rext) - len(pext))
        if rext and len(rext) == len(pext):
            environment += 0.25
    return 2.0 * keep - 0.5 * changed - 1.0 * broken - 1.0 * formed + environment


def _general_mapping(
    reactant_mols: list[Chem.Mol],
    product_mols: list[Chem.Mol],
    *,
    timeout: int = 10,
    max_matches: int = 128,
    max_pair_evaluations: int = 50000,
    extend_mapping: bool = True,
    residual_element_mapping: bool = True,
    min_mcs_atoms: int = 2,
    min_mcs_bonds: int = 1,
) -> dict[str, Any]:
    warnings: list[str] = []
    flags: list[str] = []
    rc = _general_combine(reactant_mols)
    pc = _general_combine(product_mols)
    nr, np_ = rc.GetNumAtoms(), pc.GetNumAtoms()
    r_offsets = _general_offsets(reactant_mols)
    p_offsets = _general_offsets(product_mols)
    rsym = [atom.GetSymbol() for atom in rc.GetAtoms()]
    psym = [atom.GetSymbol() for atom in pc.GetAtoms()]
    rnbr = [{nei.GetIdx() for nei in atom.GetNeighbors()} for atom in rc.GetAtoms()]
    pnbr = [{nei.GetIdx() for nei in atom.GetNeighbors()} for atom in pc.GetAtoms()]
    rbonds = _general_bond_map(rc)
    pbonds = _general_bond_map(pc)
    rrings = _general_ring_sets(reactant_mols, r_offsets)
    prings = _general_ring_sets(product_mols, p_offsets)
    r_comp: list[int] = []
    r_local: list[int] = []
    for ci, mol in enumerate(reactant_mols):
        for ai in range(mol.GetNumAtoms()):
            r_comp.append(ci)
            r_local.append(ai)
    p_comp: list[int] = []
    p_local: list[int] = []
    for ci, mol in enumerate(product_mols):
        for ai in range(mol.GetNumAtoms()):
            p_comp.append(ci)
            p_local.append(ai)

    r_counts = Counter(rsym)
    p_counts = Counter(psym)
    differences = {
        el: {"reactants": r_counts.get(el, 0), "products": p_counts.get(el, 0)}
        for el in sorted(set(r_counts) | set(p_counts))
        if r_counts.get(el, 0) != p_counts.get(el, 0)
    }
    atom_balance_ok = not differences
    atom_balance = {
        "ok": atom_balance_ok,
        "differences": differences,
        "reactants": dict(sorted(r_counts.items())),
        "products": dict(sorted(p_counts.items())),
    }
    if differences:
        detail = ", ".join(f"{el}: {v['reactants']}->{v['products']}" for el, v in differences.items())
        warnings.append(f"Heavy-atom balance differs between reactants and products ({detail}); mapping may be partial.")
        flags.append("ATOM_BALANCE_MISMATCH")

    base: dict[str, Any] = {
        "ok": False, "status": "error", "error": None,
        "mcs_smarts": None, "mcs_num_atoms": 0, "mcs_num_bonds": 0, "mcs_canceled": False,
        "mcs_coverage": {"reactants": 0.0, "products": 0.0},
        "mapping_coverage": {"reactants": 0.0, "products": 0.0},
        "mcs_atoms": [], "mcs_match_counts": None, "mcs_extension_rounds": [],
        "ambiguous": False,
        "formed_bonds": [], "broken_bonds": [], "bond_order_changes": [],
        "new_rings": [], "broken_rings": [], "formed_ring_sizes": [], "target_carbocycle_sizes": [],
        "broken_ring_sizes": [],
        "atom_mapping": [], "unmatched_reactant_atoms": [], "unmatched_product_atoms": [],
        "warnings": warnings, "flags": flags,
        "atom_balance_ok": atom_balance_ok, "atom_balance": atom_balance,
    }

    mapping: dict[int, int] = {}
    kinds: dict[int, str] = {}
    used_r: set[int] = set()
    used_p: set[int] = set()
    seed_order: list[tuple[int, int]] = []
    mcs_smarts: str | None = None
    mcs_num_atoms = 0
    mcs_num_bonds = 0
    mcs_canceled = False
    match_counts: dict[str, Any] | None = None
    extension_rounds: list[dict[str, Any]] = []
    ambiguous = False
    first = True

    while True:
        left_r = [i for i in range(nr) if i not in used_r]
        left_p = [j for j in range(np_) if j not in used_p]
        if not left_r or not left_p:
            break
        if first:
            rsub: Chem.Mol = rc
            rflat = list(range(nr))
            psub: Chem.Mol = pc
            pflat = list(range(np_))
        else:
            if not extend_mapping:
                break
            try:
                rsub, rflat = _general_subset_mol(rc, left_r)
                psub, pflat = _general_subset_mol(pc, left_p)
            except Exception as exc:
                warnings.append(f"MCS extension could not build leftover fragments: {exc}")
                break

        try:
            result = rdFMCS.FindMCS(
                [rsub, psub],
                maximizeBonds=True,
                timeout=int(timeout),
                matchValences=False,
                ringMatchesRingOnly=False,
                completeRingsOnly=False,
                matchChiralTag=False,
                atomCompare=rdFMCS.AtomCompare.CompareElements,
                bondCompare=rdFMCS.BondCompare.CompareAny,
                ringCompare=rdFMCS.RingCompare.IgnoreRingFusion,
            )
        except Exception as exc:
            if first:
                base.update(status="mcs_failed", error=f"rdFMCS.FindMCS failed: {exc}", warnings=warnings, flags=sorted(set(flags)))
                return base
            warnings.append(f"MCS extension round failed and was skipped: {exc}")
            break

        round_atoms = int(result.numAtoms)
        round_bonds = int(result.numBonds)
        canceled = bool(getattr(result, "canceled", False))
        smarts = result.smartsString or ""
        if first:
            mcs_smarts = smarts or None
            mcs_num_atoms = round_atoms
            mcs_num_bonds = round_bonds
            mcs_canceled = canceled
            if canceled:
                warnings.append("rdFMCS.FindMCS hit its timeout; the mapping uses the best MCS found before cancellation.")
                flags.append("MCS_TIMEOUT")
            if round_atoms < min_mcs_atoms or round_bonds < min_mcs_bonds:
                status = "mcs_timeout" if canceled else "no_common_scaffold"
                detail = (
                    f"No usable common scaffold: FindMCS returned {round_atoms} atom(s) and {round_bonds} bond(s) "
                    f"(minimum: {min_mcs_atoms} atoms, {min_mcs_bonds} bond(s); SMARTS={smarts or '<empty>'})."
                )
                base.update(
                    status=status,
                    error=detail,
                    mcs_smarts=mcs_smarts,
                    mcs_num_atoms=mcs_num_atoms,
                    mcs_num_bonds=mcs_num_bonds,
                    mcs_canceled=canceled,
                    mcs_coverage={
                        "reactants": round(mcs_num_atoms / nr, 4) if nr else 0.0,
                        "products": round(mcs_num_atoms / np_, 4) if np_ else 0.0,
                    },
                    warnings=warnings,
                    flags=sorted(set(flags) | {_GENERAL_STATUS_FLAGS.get(status, "MCS_ANALYSIS_FAILED")}),
                )
                return base
        if round_atoms == 0 or not smarts:
            break
        if round_atoms < 2 or round_bonds < 1:
            break

        query = Chem.MolFromSmarts(smarts)
        if query is None:
            if first:
                base.update(
                    status="mcs_failed",
                    error=f"RDKit could not parse the MCS SMARTS: {smarts!r}",
                    mcs_smarts=mcs_smarts, mcs_num_atoms=mcs_num_atoms, mcs_num_bonds=mcs_num_bonds,
                    warnings=warnings, flags=sorted(set(flags) | {"MCS_FAILED"}),
                )
                return base
            warnings.append("MCS extension SMARTS could not be parsed; extension stopped.")
            break

        try:
            rmatches = rsub.GetSubstructMatches(query, uniquify=True, maxMatches=max_matches)
            pmatches = psub.GetSubstructMatches(query, uniquify=True, maxMatches=max_matches)
        except Exception as exc:
            if first:
                base.update(
                    status="mcs_failed",
                    error=f"Could not match the MCS SMARTS back onto the molecules: {exc}",
                    mcs_smarts=mcs_smarts, mcs_num_atoms=mcs_num_atoms, mcs_num_bonds=mcs_num_bonds,
                    warnings=warnings, flags=sorted(set(flags) | {"MCS_FAILED"}),
                )
                return base
            warnings.append(f"MCS extension match step failed: {exc}")
            break
        if not rmatches or not pmatches:
            if first:
                base.update(
                    status="mcs_failed",
                    error="The MCS SMARTS could not be matched back onto the source molecules.",
                    mcs_smarts=mcs_smarts, mcs_num_atoms=mcs_num_atoms, mcs_num_bonds=mcs_num_bonds,
                    warnings=warnings, flags=sorted(set(flags) | {"MCS_FAILED"}),
                )
                return base
            warnings.append("MCS extension SMARTS did not match the leftover fragments; extension stopped.")
            break

        rmatches_flat = [tuple(rflat[i] for i in match) for match in rmatches]
        pmatches_flat = [tuple(pflat[i] for i in match) for match in pmatches]
        truncated = len(rmatches) >= max_matches or len(pmatches) >= max_matches
        scored: list[tuple[float, tuple[int, ...], tuple[int, ...]]] = []
        pairs_evaluated = 0
        stop = False
        for rm in rmatches_flat:
            for pm in pmatches_flat:
                if pairs_evaluated >= max_pair_evaluations:
                    truncated = True
                    stop = True
                    break
                score = _general_score_pair(
                    rm, pm, rsym=rsym, psym=psym, rnbr=rnbr, pnbr=pnbr, rbonds=rbonds, pbonds=pbonds
                )
                scored.append((score, rm, pm))
                pairs_evaluated += 1
            if stop:
                break
        if not scored:
            if first:
                base.update(status="mcs_failed", error="No MCS match pair could be scored.", warnings=warnings, flags=sorted(set(flags) | {"MCS_FAILED"}))
                return base
            break
        scored.sort(key=lambda item: (-item[0], item[1], item[2]))
        best_score = scored[0][0]
        optimal = [item for item in scored if abs(item[0] - best_score) < 1e-6]
        round_info = {
            "round": len(extension_rounds) + 1,
            "mcs_atoms": round_atoms,
            "mcs_bonds": round_bonds,
            "reactant_matches": len(rmatches),
            "product_matches": len(pmatches),
            "pairs_evaluated": pairs_evaluated,
            "optimal_pairs": len(optimal),
            "truncated": bool(truncated),
        }
        if first:
            match_counts = {
                key: round_info[key]
                for key in ("reactant_matches", "product_matches", "pairs_evaluated", "optimal_pairs", "truncated", "mcs_atoms", "mcs_bonds")
            }
        else:
            extension_rounds.append(round_info)
        if len(optimal) > 1:
            ambiguous = True
        if truncated:
            warnings.append(
                f"MCS match enumeration was capped (round {round_info['round']}: "
                f"{len(rmatches)} reactant x {len(pmatches)} product matches); the chosen mapping may not be globally optimal."
            )
            flags.append("MCS_MATCHES_TRUNCATED")

        best_rm, best_pm = scored[0][1], scored[0][2]
        added = 0
        for ri, pi in zip(best_rm, best_pm):
            if ri in used_r or pi in used_p:
                continue
            mapping[pi] = ri
            kinds[pi] = "mcs" if first else "extended"
            used_r.add(ri)
            used_p.add(pi)
            added += 1
        if first:
            seed_order = list(zip(best_pm, best_rm))
            first = False
        if added == 0:
            break

    if first:
        base.update(status="mcs_failed", error="MCS mapping could not be initialised.", warnings=warnings, flags=sorted(set(flags) | {"MCS_FAILED"}))
        return base

    if extend_mapping and residual_element_mapping:
        left_r = [i for i in range(nr) if i not in used_r]
        left_p = [j for j in range(np_) if j not in used_p]
        residual_used = False
        for symbol in sorted(set(rsym[i] for i in left_r) & set(psym[j] for j in left_p)):
            rr = [i for i in left_r if rsym[i] == symbol]
            pp = [j for j in left_p if psym[j] == symbol]
            if len(rr) != len(pp):
                continue
            rr.sort(key=lambda i: (len(rnbr[i]), tuple(sorted(rsym[x] for x in rnbr[i])), i))
            pp.sort(key=lambda j: (len(pnbr[j]), tuple(sorted(psym[x] for x in pnbr[j])), j))
            for ri, pi in zip(rr, pp):
                mapping[pi] = ri
                kinds[pi] = "residual"
                used_r.add(ri)
                used_p.add(pi)
                residual_used = True
        if residual_used:
            flags.append("MCS_RESIDUAL_ELEMENT_MAPPING")
            warnings.append(
                "Some residual atoms with no bond-bearing common substructure were paired one-to-one by element "
                "(atom_mapping source='residual'); treat those pairs as heuristic."
            )

    inverse = {ri: pi for pi, ri in mapping.items()}
    label_p = list(range(1, np_ + 1))
    label_r: list[int] = [0] * nr
    next_label = np_ + 1
    for i in range(nr):
        if i in inverse:
            label_r[i] = inverse[i] + 1
        else:
            label_r[i] = next_label
            next_label += 1
    label_symbols: dict[int, str] = {pi + 1: psym[pi] for pi in range(np_)}
    for i in range(nr):
        label_symbols.setdefault(label_r[i], rsym[i])
    r_label_to_index = {label_r[i]: i for i in range(nr)}

    rb_label: dict[tuple[int, int], float | int] = {}
    for (i, j), order in rbonds.items():
        a, b = label_r[i], label_r[j]
        rb_label[(a, b) if a < b else (b, a)] = order
    pb_label: dict[tuple[int, int], float | int] = {}
    for (i, j), order in pbonds.items():
        a, b = label_p[i], label_p[j]
        pb_label[(a, b) if a < b else (b, a)] = order

    formed_bonds: list[dict[str, Any]] = []
    broken_bonds: list[dict[str, Any]] = []
    order_changes: list[dict[str, Any]] = []
    for (a, b), order in sorted(pb_label.items()):
        previous = rb_label.get((a, b))
        if previous is None:
            formed_bonds.append({"atoms": [a, b], "symbols": [label_symbols[a], label_symbols[b]], "order": order})
        elif previous != order:
            order_changes.append({
                "atoms": [a, b], "symbols": [label_symbols[a], label_symbols[b]],
                "from_order": previous, "to_order": order,
                "direction": "increase" if order > previous else "decrease",
            })
            if order < previous:
                broken_bonds.append({
                    "atoms": [a, b], "symbols": [label_symbols[a], label_symbols[b]],
                    "from_order": previous, "to_order": order,
                })
    for (a, b), order in sorted(rb_label.items()):
        if (a, b) not in pb_label:
            broken_bonds.append({
                "atoms": [a, b], "symbols": [label_symbols[a], label_symbols[b]],
                "from_order": order, "to_order": None,
            })
    broken_bonds.sort(key=lambda item: (tuple(item["atoms"]), item["from_order"] if item["from_order"] is not None else 0, item["to_order"] if item["to_order"] is not None else -1))
    order_changes.sort(key=lambda item: tuple(item["atoms"]))

    reactant_ring_labels = {frozenset(label_r[i] for i in ring) for ring in rrings}
    product_ring_labels = {frozenset(label_p[i] for i in ring) for ring in prings}
    new_sets = sorted(
        product_ring_labels - reactant_ring_labels,
        key=lambda s: (len(s), sorted(label_symbols[x] for x in s), sorted(s)),
    )
    lost_sets = sorted(
        reactant_ring_labels - product_ring_labels,
        key=lambda s: (len(s), sorted(label_symbols[x] for x in s), sorted(s)),
    )
    new_rings = [{"size": len(s), "elements": sorted(label_symbols[x] for x in s)} for s in new_sets]
    broken_rings = [{"size": len(s), "elements": sorted(label_symbols[x] for x in s)} for s in lost_sets]
    formed_ring_sizes = sorted({ring["size"] for ring in new_rings})
    target_carbocycle_sizes = sorted({ring["size"] for ring in new_rings if all(el == "C" for el in ring["elements"])})
    broken_ring_sizes = sorted({ring["size"] for ring in broken_rings})

    atom_mapping: list[dict[str, Any]] = []
    for label in sorted(label_symbols):
        if label <= np_:
            pi = label - 1
            ri = mapping.get(pi)
            if ri is not None:
                atom_mapping.append({
                    "label": label, "symbol": label_symbols[label],
                    "reactant_atom": ri, "product_atom": pi,
                    "reactant_component": r_comp[ri], "reactant_component_atom": r_local[ri],
                    "product_component": p_comp[pi], "product_component_atom": p_local[pi],
                    "source": kinds.get(pi, "mcs"),
                })
            else:
                atom_mapping.append({
                    "label": label, "symbol": label_symbols[label],
                    "reactant_atom": None, "product_atom": pi,
                    "reactant_component": None, "reactant_component_atom": None,
                    "product_component": p_comp[pi], "product_component_atom": p_local[pi],
                    "source": "unmatched_product",
                })
        else:
            ri = r_label_to_index[label]
            atom_mapping.append({
                "label": label, "symbol": label_symbols[label],
                "reactant_atom": ri, "product_atom": None,
                "reactant_component": r_comp[ri], "reactant_component_atom": r_local[ri],
                "product_component": None, "product_component_atom": None,
                "source": "unmatched_reactant",
            })

    unmatched_reactant_atoms = [
        {"label": label_r[i], "reactant_atom": i, "reactant_component": r_comp[i],
         "reactant_component_atom": r_local[i], "symbol": rsym[i]}
        for i in range(nr) if i not in used_r
    ]
    unmatched_product_atoms = [
        {"label": label_p[j], "product_atom": j, "product_component": p_comp[j],
         "product_component_atom": p_local[j], "symbol": psym[j]}
        for j in range(np_) if j not in used_p
    ]

    mcs_atoms: list[dict[str, Any]] = []
    for mcs_index, (pflat, rflat) in enumerate(seed_order):
        mcs_atoms.append({
            "mcs_index": mcs_index,
            "label": pflat + 1,
            "reactant_atom": rflat,
            "product_atom": pflat,
            "symbol": psym[pflat],
            "reactant_component": r_comp[rflat],
            "reactant_component_atom": r_local[rflat],
            "product_component": p_comp[pflat],
            "product_component_atom": p_local[pflat],
        })

    mcs_coverage = {
        "reactants": round(len(seed_order) / nr, 4) if nr else 0.0,
        "products": round(len(seed_order) / np_, 4) if np_ else 0.0,
    }
    mapping_coverage = {
        "reactants": round(len(used_r) / nr, 4) if nr else 0.0,
        "products": round(len(used_p) / np_, 4) if np_ else 0.0,
    }

    if ambiguous:
        flags.append("RING_ASSIGNMENT_AMBIGUOUS")
        warnings.append(
            "The MCS mapping is ambiguous: multiple MCS match pairs tie on the plausibility score; "
            "one deterministic mapping was selected."
        )
    if unmatched_reactant_atoms or unmatched_product_atoms:
        flags.append("MCS_PARTIAL_MAPPING")
        warnings.append(
            f"Mapping is partial: {len(unmatched_reactant_atoms)} reactant atom(s) and "
            f"{len(unmatched_product_atoms)} product atom(s) remain unmatched; their bonds are reported with dedicated labels."
        )
    flags.extend(["RING_ASSIGNMENT_AUTO_DERIVED", "MCS_GENERAL_ANALYSIS"])
    flags = sorted(set(flags))

    base.update(
        ok=True,
        status="ok",
        error=None,
        mcs_smarts=mcs_smarts,
        mcs_num_atoms=mcs_num_atoms,
        mcs_num_bonds=mcs_num_bonds,
        mcs_canceled=mcs_canceled,
        mcs_coverage=mcs_coverage,
        mapping_coverage=mapping_coverage,
        mcs_atoms=mcs_atoms,
        mcs_match_counts=match_counts,
        mcs_extension_rounds=extension_rounds,
        ambiguous=ambiguous,
        formed_bonds=formed_bonds,
        broken_bonds=broken_bonds,
        bond_order_changes=order_changes,
        new_rings=new_rings,
        broken_rings=broken_rings,
        formed_ring_sizes=formed_ring_sizes,
        target_carbocycle_sizes=target_carbocycle_sizes,
        broken_ring_sizes=broken_ring_sizes,
        atom_mapping=atom_mapping,
        unmatched_reactant_atoms=unmatched_reactant_atoms,
        unmatched_product_atoms=unmatched_product_atoms,
        warnings=warnings,
        flags=flags,
    )
    return base


def _general_retro_candidate(
    reactant_smiles: list[str], product_smiles: list[str]
) -> tuple[dict[str, Any] | None, bool]:
    """Return (retro_result, product_template_seen_but_reactants_mismatch).

    The retro helpers are called with the canonical product SMILES so that the
    retro atom-map labels (product atom index + 1) line up with the canonical
    product atom order used by this module.
    """
    if len(product_smiles) != 1:
        return None, False
    ps = product_smiles[0]
    supplied = Counter(reactant_smiles)
    mismatch = False
    for completer in (complete_isoxazoline, complete_nitrile_oxide):
        try:
            completed = completer(ps)
        except Exception:
            completed = None
        if not completed:
            continue
        structure = completed.get("structure") or {}
        try:
            if (structure.get("products") or [None])[0] != ps:
                continue
            if Counter(structure.get("reactants") or []) == supplied:
                return completed, mismatch
            mismatch = True
        except Exception:
            continue
    return None, mismatch


def _general_mcs_ring_text(
    *,
    mcs_atoms: int,
    mcs_bonds: int,
    mapped_pairs: int,
    formed_bonds: int,
    broken_bonds: int,
    formed_ring_sizes: list[int],
    target_carbocycle_sizes: list[int],
    ambiguous: bool,
) -> str:
    ambiguity = "ambiguous mapping; " if ambiguous else ""
    return (
        f"RDKit MCS graph-difference mapping ({ambiguity}MCS {mcs_atoms} atoms/{mcs_bonds} bonds; "
        f"mapped atom pairs={mapped_pairs}; mapping_source=rdkit_mcs): "
        f"formed bonds={formed_bonds}, broken/order-changed bonds={broken_bonds}, "
        f"formed rings={formed_ring_sizes}, new carbocycles={target_carbocycle_sizes}. "
        "Auto-derived; requires human review."
    )


def _general_build_views(
    *,
    reactants: list[str],
    products: list[str],
    reaction_smiles: str,
    mapping_source: str,
    formed_bonds: list[dict[str, Any]],
    broken_bonds: list[dict[str, Any]],
    bond_order_changes: list[dict[str, Any]],
    formed_ring_sizes: list[int],
    target_carbocycle_sizes: list[int],
    new_rings: list[dict[str, Any]],
    broken_rings: list[dict[str, Any]],
    broken_ring_sizes: list[int],
    dipole_class: str | None,
    dipolarophile_class: str | None,
    author_ring_description: str | None,
    ring_assignment: str | None,
    mcs_smarts: str | None,
    mcs_atoms: list[dict[str, Any]],
    mcs_num_atoms: int,
    mcs_num_bonds: int,
    atom_mapping: list[dict[str, Any]],
    unmatched_reactant_atoms: list[dict[str, Any]],
    unmatched_product_atoms: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    structure: dict[str, Any] = {
        "reaction_smiles": reaction_smiles,
        "reactants": reactants,
        "products": products,
        "dipole_class": dipole_class,
        "dipolarophile_class": dipolarophile_class,
        "formed_bonds": formed_bonds,
        "broken_bonds": broken_bonds,
        "bond_order_changes": bond_order_changes,
        "formed_ring_sizes": formed_ring_sizes,
        "target_carbocycle_sizes": target_carbocycle_sizes,
        "new_rings": new_rings,
        "broken_rings": broken_rings,
        "broken_ring_sizes": broken_ring_sizes,
        "author_ring_description": author_ring_description,
        "ring_assignment": ring_assignment,
        "mapping_source": mapping_source,
        "mcs_smarts": mcs_smarts,
        "mcs_atoms": mcs_atoms,
        "mcs_num_atoms": mcs_num_atoms,
        "mcs_num_bonds": mcs_num_bonds,
        "atom_mapping": atom_mapping,
        "unmatched_reactant_atoms": unmatched_reactant_atoms,
        "unmatched_product_atoms": unmatched_product_atoms,
    }
    analysis: dict[str, Any] = {
        "formed_bonds": formed_bonds,
        "broken_bonds": broken_bonds,
        "bond_order_changes": bond_order_changes,
        "formed_ring_sizes": formed_ring_sizes,
        "target_carbocycle_sizes": target_carbocycle_sizes,
        "new_rings": new_rings,
        "broken_rings": broken_rings,
        "broken_ring_sizes": broken_ring_sizes,
        "mapping_source": mapping_source,
        "mcs_smarts": mcs_smarts,
        "mcs_atoms": mcs_atoms,
    }
    return structure, analysis


def _general_mcs_result(
    prepared: dict[str, Any], reaction_smiles: str, mapping: dict[str, Any], warnings: list[str]
) -> dict[str, Any]:
    out = _general_base_result()
    out["ok"] = True
    out["status"] = "ok"
    out["error"] = None
    out["mapping_source"] = "rdkit_mcs"
    out["method"] = "rdkit_mcs_graph_difference"
    out["reactants"] = list(prepared["reactants"])
    out["products"] = list(prepared["products"])
    out["reaction_smiles"] = reaction_smiles
    out["agents"] = list(prepared["agents"])
    out["warnings"] = list(warnings) + list(mapping.get("warnings") or [])
    out["flags"] = list(mapping.get("flags") or [])
    out["ambiguous"] = bool(mapping.get("ambiguous"))
    out["mcs_smarts"] = mapping.get("mcs_smarts")
    out["mcs_atoms"] = mapping.get("mcs_atoms") or []
    out["mcs_num_atoms"] = int(mapping.get("mcs_num_atoms") or 0)
    out["mcs_num_bonds"] = int(mapping.get("mcs_num_bonds") or 0)
    out["mcs_canceled"] = bool(mapping.get("mcs_canceled"))
    out["mcs_coverage"] = mapping.get("mcs_coverage") or {"reactants": 0.0, "products": 0.0}
    out["mapping_coverage"] = mapping.get("mapping_coverage") or {"reactants": 0.0, "products": 0.0}
    out["mcs_match_counts"] = mapping.get("mcs_match_counts")
    out["mcs_extension_rounds"] = list(mapping.get("mcs_extension_rounds") or [])
    out["atom_mapping"] = mapping.get("atom_mapping") or []
    out["unmatched_reactant_atoms"] = mapping.get("unmatched_reactant_atoms") or []
    out["unmatched_product_atoms"] = mapping.get("unmatched_product_atoms") or []
    out["atom_balance_ok"] = mapping.get("atom_balance_ok")
    out["atom_balance"] = mapping.get("atom_balance")

    formed = mapping["formed_bonds"]
    broken = mapping["broken_bonds"]
    order_changes = mapping["bond_order_changes"]
    new_rings = mapping["new_rings"]
    broken_rings = mapping["broken_rings"]
    formed_sizes = mapping["formed_ring_sizes"]
    carbocycle_sizes = mapping["target_carbocycle_sizes"]
    broken_sizes = mapping["broken_ring_sizes"]
    out["formed_bonds"] = formed
    out["broken_bonds"] = broken
    out["bond_order_changes"] = order_changes
    out["new_rings"] = new_rings
    out["broken_rings"] = broken_rings
    out["formed_ring_sizes"] = formed_sizes
    out["target_carbocycle_sizes"] = carbocycle_sizes
    out["broken_ring_sizes"] = broken_sizes

    mapped_pairs = sum(
        1 for item in out["atom_mapping"] if item.get("source") in {"mcs", "extended", "residual"}
    )
    out["dipole_class"] = None
    out["dipolarophile_class"] = None
    out["author_ring_description"] = "Not extracted; ring fields are computed by RDKit MCS graph-difference analysis."
    out["ring_assignment"] = _general_mcs_ring_text(
        mcs_atoms=out["mcs_num_atoms"],
        mcs_bonds=out["mcs_num_bonds"],
        mapped_pairs=mapped_pairs,
        formed_bonds=len(formed),
        broken_bonds=len(broken),
        formed_ring_sizes=formed_sizes,
        target_carbocycle_sizes=carbocycle_sizes,
        ambiguous=out["ambiguous"],
    )

    structure, analysis = _general_build_views(
        reactants=out["reactants"],
        products=out["products"],
        reaction_smiles=reaction_smiles,
        mapping_source="rdkit_mcs",
        formed_bonds=formed,
        broken_bonds=broken,
        bond_order_changes=order_changes,
        formed_ring_sizes=formed_sizes,
        target_carbocycle_sizes=carbocycle_sizes,
        new_rings=new_rings,
        broken_rings=broken_rings,
        broken_ring_sizes=broken_sizes,
        dipole_class=None,
        dipolarophile_class=None,
        author_ring_description=out["author_ring_description"],
        ring_assignment=out["ring_assignment"],
        mcs_smarts=out["mcs_smarts"],
        mcs_atoms=out["mcs_atoms"],
        mcs_num_atoms=out["mcs_num_atoms"],
        mcs_num_bonds=out["mcs_num_bonds"],
        atom_mapping=out["atom_mapping"],
        unmatched_reactant_atoms=out["unmatched_reactant_atoms"],
        unmatched_product_atoms=out["unmatched_product_atoms"],
    )
    out["structure"] = structure
    out["analysis"] = analysis
    return out


def _general_retro_result(
    prepared: dict[str, Any],
    reaction_smiles: str,
    retro: dict[str, Any],
    mapping: dict[str, Any],
    warnings: list[str],
) -> dict[str, Any]:
    out = _general_base_result()
    structure = retro["structure"]
    analysis = retro["analysis"]
    dipole = retro.get("dipole")
    partner = retro.get("partner")

    out["ok"] = True
    out["status"] = "ok"
    out["error"] = None
    out["mapping_source"] = "retro_template"
    out["method"] = f"rdkit_retro_template_{dipole}_{partner}"
    out["dipole"] = dipole
    out["partner"] = partner
    out["match_count"] = retro.get("match_count")
    out["ambiguous"] = retro.get("ambiguous")
    out["retro_template"] = {
        "dipole": dipole,
        "partner": partner,
        "match_count": retro.get("match_count"),
        "ambiguous": retro.get("ambiguous"),
        "dipole_class": structure.get("dipole_class"),
        "dipolarophile_class": structure.get("dipolarophile_class"),
    }
    out["reactants"] = list(prepared["reactants"])
    out["products"] = list(prepared["products"])
    out["reaction_smiles"] = reaction_smiles
    out["agents"] = list(prepared["agents"])
    out["warnings"] = list(warnings) + list(mapping.get("warnings") or [])

    extra_flags = {
        f for f in (mapping.get("flags") or [])
        if f in {"ATOM_BALANCE_MISMATCH", "MCS_TIMEOUT", "MCS_MATCHES_TRUNCATED"}
    }
    out["flags"] = sorted(set(retro.get("flags") or []) | {"RING_ASSIGNMENT_AUTO_DERIVED"} | extra_flags)

    out["mcs_smarts"] = mapping.get("mcs_smarts")
    out["mcs_atoms"] = mapping.get("mcs_atoms") or []
    out["mcs_num_atoms"] = int(mapping.get("mcs_num_atoms") or 0)
    out["mcs_num_bonds"] = int(mapping.get("mcs_num_bonds") or 0)
    out["mcs_canceled"] = bool(mapping.get("mcs_canceled"))
    out["mcs_coverage"] = mapping.get("mcs_coverage") or {"reactants": 0.0, "products": 0.0}
    out["mapping_coverage"] = mapping.get("mapping_coverage") or {"reactants": 0.0, "products": 0.0}
    out["mcs_match_counts"] = mapping.get("mcs_match_counts")
    out["mcs_extension_rounds"] = list(mapping.get("mcs_extension_rounds") or [])
    out["atom_mapping"] = mapping.get("atom_mapping") or []
    out["unmatched_reactant_atoms"] = mapping.get("unmatched_reactant_atoms") or []
    out["unmatched_product_atoms"] = mapping.get("unmatched_product_atoms") or []
    out["atom_balance_ok"] = mapping.get("atom_balance_ok")
    out["atom_balance"] = mapping.get("atom_balance")

    formed = structure.get("formed_bonds") or []
    broken = structure.get("broken_bonds") or []
    order_changes = []
    for bond in broken:
        if bond.get("to_order") is not None and bond.get("to_order") != bond.get("from_order"):
            order_changes.append({
                "atoms": list(bond["atoms"]),
                "symbols": list(bond["symbols"]),
                "from_order": bond["from_order"],
                "to_order": bond["to_order"],
                "direction": "decrease" if bond["to_order"] < bond["from_order"] else "increase",
            })
    out["formed_bonds"] = formed
    out["broken_bonds"] = broken
    out["bond_order_changes"] = order_changes
    out["new_rings"] = analysis.get("new_rings") or []
    out["broken_rings"] = mapping.get("broken_rings") or []
    out["formed_ring_sizes"] = structure.get("formed_ring_sizes") or []
    out["target_carbocycle_sizes"] = structure.get("target_carbocycle_sizes") or []
    out["broken_ring_sizes"] = mapping.get("broken_ring_sizes") or []

    out["dipole_class"] = structure.get("dipole_class")
    out["dipolarophile_class"] = structure.get("dipolarophile_class")
    out["author_ring_description"] = structure.get("author_ring_description")
    out["ring_assignment"] = structure.get("ring_assignment")

    structure_view, analysis_view = _general_build_views(
        reactants=out["reactants"],
        products=out["products"],
        reaction_smiles=reaction_smiles,
        mapping_source="retro_template",
        formed_bonds=formed,
        broken_bonds=broken,
        bond_order_changes=order_changes,
        formed_ring_sizes=out["formed_ring_sizes"],
        target_carbocycle_sizes=out["target_carbocycle_sizes"],
        new_rings=out["new_rings"],
        broken_rings=out["broken_rings"],
        broken_ring_sizes=out["broken_ring_sizes"],
        dipole_class=out["dipole_class"],
        dipolarophile_class=out["dipolarophile_class"],
        author_ring_description=out["author_ring_description"],
        ring_assignment=out["ring_assignment"],
        mcs_smarts=out["mcs_smarts"],
        mcs_atoms=out["mcs_atoms"],
        mcs_num_atoms=out["mcs_num_atoms"],
        mcs_num_bonds=out["mcs_num_bonds"],
        atom_mapping=out["atom_mapping"],
        unmatched_reactant_atoms=out["unmatched_reactant_atoms"],
        unmatched_product_atoms=out["unmatched_product_atoms"],
    )
    out["structure"] = structure_view
    out["analysis"] = analysis_view
    return out


def analyze_reaction_general(
    reactants_smiles: Any,
    products_smiles: Any = None,
    *,
    timeout: int = 10,
    allow_retro_template: bool = True,
    extend_mapping: bool = True,
    residual_element_mapping: bool = True,
    min_mcs_atoms: int = 2,
    min_mcs_bonds: int = 1,
    max_matches: int = 128,
    max_pair_evaluations: int = 50000,
) -> dict[str, Any]:
    """General reaction analysis with RDKit MCS + reaction-centre graph difference.

    Parameters
    ----------
    reactants_smiles:
        A SMILES string (dot-separated components allowed), a list/tuple of
        SMILES strings, RDKit Mol objects (never modified), or a complete
        reaction SMILES 'reactants>>products' / 'reactants>agents>products'
        (in which case products_smiles is optional and ignored if given).
    products_smiles:
        Same forms as reactants_smiles for the product side; required when
        the first argument is not a reaction SMILES.
    timeout:
        Seconds passed to rdFMCS.FindMCS per mapping round.
    allow_retro_template:
        Try the existing retro-[3+2] templates (nitrone / nitrile oxide) first.
        They are used only when the product is a matching isoxazoline /
        isoxazolidine / isoxazole and the supplied reactants canonically equal
        the retro-disconnection; mapping_source is then 'retro_template'.
    extend_mapping:
        Extend the seed MCS over leftover fragments with further MCS rounds.
    residual_element_mapping:
        After bond-bearing extension, pair equal-count leftover atoms of the
        same element by environment (atom_mapping source 'residual').
    min_mcs_atoms, min_mcs_bonds:
        Minimum size of the seed MCS for a usable common scaffold.
    max_matches, max_pair_evaluations:
        Caps on substructure-match enumeration / pair scoring to bound runtime.

    Returns
    -------
    dict
        Always a JSON-serialisable dict (no exception for bad chemistry).
        Successful results have ok=True, status='ok' and mapping_source either
        'retro_template' or 'rdkit_mcs'.  Keys include formed_bonds (list of
        {atoms, symbols, order}), broken_bonds ({atoms, symbols, from_order,
        to_order}; also contains bond-order-decreased bonds, mirroring the
        retro analyser), bond_order_changes (all order increases/decreases),
        ring fields (formed_ring_sizes, target_carbocycle_sizes, new_rings,
        broken_rings, broken_ring_sizes), MCS diagnostics (mcs_smarts, mcs_atoms,
        mcs_num_atoms, mcs_num_bonds, coverage), the complete atom_mapping
        (sources 'mcs' / 'extended' / 'residual' / 'unmatched_reactant' /
        'unmatched_product') and unmatched_reactant_atoms /
        unmatched_product_atoms.  Atoms are identified by a shared integer label:
        product atom i gets label i + 1; its mapped reactant atom shares that
        label; leftover reactant atoms get labels after the product atoms.
        'structure' and 'analysis' are nested duck-type views compatible with
        the existing retro structure payload (same formed_bonds / broken_bonds /
        ring fields / reaction_smiles etc.).  Failures (invalid SMILES/input,
        missing side, no usable common scaffold, MCS failure) are returned as
        ok=False with an explainable status / error and empty bond/ring fields;
        mapping_source is then None.
    """
    try:
        prepared = _general_prepare_reaction(reactants_smiles, products_smiles)
    except _GeneralInputError as exc:
        out = _general_base_result()
        out["status"] = exc.status
        out["error"] = str(exc)
        out["flags"] = sorted({_GENERAL_STATUS_FLAGS.get(exc.status, "MCS_ANALYSIS_FAILED")})
        out["warnings"] = [str(exc)]
        return out

    reactant_smiles = prepared["reactants"]
    product_smiles = prepared["products"]
    reaction_smiles = ".".join(reactant_smiles) + ">>" + ".".join(product_smiles)
    warnings: list[str] = list(prepared["warnings"])

    retro: dict[str, Any] | None = None
    retro_mismatch = False
    if allow_retro_template:
        retro, retro_mismatch = _general_retro_candidate(reactant_smiles, product_smiles)
        if retro is None and retro_mismatch:
            warnings.append(
                "A retro-[3+2] template matched the product but not the supplied reactants; "
                "the general MCS path was used instead."
            )

    mapping = _general_mapping(
        prepared["reactant_mols"],
        prepared["product_mols"],
        timeout=timeout,
        max_matches=max_matches,
        max_pair_evaluations=max_pair_evaluations,
        extend_mapping=extend_mapping,
        residual_element_mapping=residual_element_mapping,
        min_mcs_atoms=min_mcs_atoms,
        min_mcs_bonds=min_mcs_bonds,
    )

    if not mapping["ok"] and retro is None:
        out = _general_base_result()
        for key, value in mapping.items():
            if key in {"ok", "status", "error"}:
                continue
            out[key] = value
        out["status"] = mapping["status"]
        out["error"] = mapping["error"]
        out["warnings"] = warnings + list(mapping.get("warnings") or [])
        out["flags"] = sorted(
            set(mapping.get("flags") or []) | {_GENERAL_STATUS_FLAGS.get(mapping["status"], "MCS_ANALYSIS_FAILED")}
        )
        return out

    if retro is not None:
        return _general_retro_result(prepared, reaction_smiles, retro, mapping, warnings)
    return _general_mcs_result(prepared, reaction_smiles, mapping, warnings)


# British-spelling alias for consistency with the older analyse_reaction.
analyse_reaction_general = analyze_reaction_general
