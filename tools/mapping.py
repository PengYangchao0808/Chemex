from __future__ import annotations
from collections import Counter
from typing import Any
from rdkit import Chem
from rdkit.Chem import rdChemReactions, rdFMCS
from chemex.tools.chem_core import (
    _GENERAL_STATUS_FLAGS,
    _general_bond_map,
    _general_combine,
    _general_offsets,
    _general_ring_sets,
    _general_subset_mol,
    complete_isoxazoline,
    complete_nitrile_oxide,
)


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
        if canceled:
            # Never seed bond changes or residual mapping with a partially searched graph.
            base.update(status="mcs_timeout", mcs_canceled=True,
                        error="Graph mapping canceled before completion.",
                        warnings=warnings, flags=sorted(set(flags+["MCS_TIMEOUT"])))
            return base
        smarts = result.smartsString or ""
        if first:
            mcs_smarts = smarts or None
            mcs_num_atoms = round_atoms
            mcs_num_bonds = round_bonds
            mcs_canceled = canceled
            if round_atoms < min_mcs_atoms or round_bonds < min_mcs_bonds:
                status = "no_common_scaffold"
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
