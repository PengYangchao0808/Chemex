"""ChemEAGLE-compatible reaction scoring (dependency-free port).

Derived from ChemEagle ``evaluation.py`` (MIT License, Copyright (c) 2025 Yufan Chen,
https://github.com/CYF2000127/ChemEagle).  The scoring rules are kept byte-for-byte
semantically identical — same SMILES canonicalisation (stereo-free, largest fragment,
dummy neutralisation, InChI unification of ionic/metal species), same soft/hard
signatures, same reactant/condition role reconciliation, same corpus-level P/R/F1.

The single difference is the assignment step: ChemEagle uses
``scipy.optimize.linear_sum_assignment`` on a 0/1 cost matrix, while this port uses a
pure-Python Hopcroft-Karp maximum bipartite matching.  For 0/1 costs a maximum matching
selects the same maximum number of matched pairs, so the resulting TP count is identical;
the port only removes the SciPy/NumPy build dependency.

V0.1.5 also adds stereo-aware variants (``stereo=True``) because the ChemEx review
contract records stereochemistry explicitly.  The primary reported figure-level metric
remains the ChemEAGLE-compatible stereo-free ``soft``/``hard`` F1 so it is directly
comparable to the published 82.2% professional-agent number.
"""
from __future__ import annotations

import functools
import re
from collections import Counter, defaultdict
from typing import Any, Iterable

from rdkit import Chem, RDLogger

RDLogger.DisableLog("rdApp.*")

# Metals whose salts InChI disconnects, so covalent and ionic spellings unify.
_METAL_Z = frozenset(
    list(range(3, 5))
    + list(range(11, 14))
    + list(range(19, 32))
    + list(range(37, 51))
    + list(range(55, 85))
    + list(range(87, 104))
) - frozenset({5, 6, 7, 8, 9, 10, 14, 15, 16, 17, 18, 33, 34, 35, 36, 52, 53, 54, 85, 86})

_INVALID_TOKENS = {"", "none", "null", "n/a", "na", "?", "*"}


@functools.lru_cache(maxsize=1_000_000)
def canon_smiles(smiles: Any, stereo: bool = False) -> str | None:
    """ChemEAGLE canonical key. ``stereo=False`` reproduces their scoring exactly."""
    if smiles is None:
        return None
    if not isinstance(smiles, str):
        smiles = str(smiles)
    text = smiles.strip()
    if not text or text.lower() in _INVALID_TOKENS:
        return None
    mol = Chem.MolFromSmiles(text)
    if mol is None:
        return None
    try:
        frags = Chem.GetMolFrags(mol, asMols=True, sanitizeFrags=False)
        if len(frags) > 1:
            mol = max(frags, key=lambda item: item.GetNumHeavyAtoms())
        for atom in mol.GetAtoms():
            if atom.GetAtomicNum() == 0:
                atom.SetIsotope(0)
                atom.SetAtomMapNum(0)
        if stereo:
            Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
        else:
            Chem.RemoveStereochemistry(mol)
        if (
            not any(atom.GetAtomicNum() == 0 for atom in mol.GetAtoms())
            and any(atom.GetFormalCharge() or atom.GetAtomicNum() in _METAL_Z for atom in mol.GetAtoms())
        ):
            try:
                swapped = Chem.MolFromInchi(Chem.MolToInchi(mol))
                if swapped is not None:
                    mol = swapped
            except Exception:  # noqa: BLE001
                pass
        out = Chem.MolToSmiles(mol, canonical=True, isomericSmiles=stereo)
        reparsed = Chem.MolFromSmiles(out)
        if reparsed is not None:
            out = Chem.MolToSmiles(reparsed, canonical=True, isomericSmiles=stereo)
        return out
    except Exception:  # noqa: BLE001
        return None


def _iter_smiles(items: Any) -> Iterable[str]:
    if not isinstance(items, (list, tuple)):
        return
    for item in items:
        if isinstance(item, dict):
            value = item.get("smiles")
            if isinstance(value, str):
                yield value
        elif isinstance(item, str):
            yield item


def extract_reactant_smiles(rxn: dict, *, stereo: bool = False) -> list[str]:
    return [key for key in (canon_smiles(s, stereo) for s in _iter_smiles(rxn.get("reactants"))) if key]


def extract_product_smiles(rxn: dict, *, stereo: bool = False) -> list[str]:
    return [key for key in (canon_smiles(s, stereo) for s in _iter_smiles(rxn.get("products"))) if key]


_CONDITION_SMILES_ROLES = {"reagent", "reagents", "solvent", "solvents", "catalyst", "catalysts"}


def extract_condition_smiles(rxn: dict, *, stereo: bool = False) -> list[str]:
    out: list[str] = []
    conditions = rxn.get("conditions")
    if not isinstance(conditions, list):
        return out
    for cond in conditions:
        if not isinstance(cond, dict):
            continue
        role = str(cond.get("role", "")).strip().lower()
        if role and role not in _CONDITION_SMILES_ROLES:
            continue
        key = canon_smiles(cond.get("smiles"), stereo)
        if key:
            out.append(key)
    return out


def drawn_condition_smiles(rxn: dict, *, stereo: bool = False) -> list[str]:
    """Condition molecules the figure actually DRAWS as structures (hard-match set)."""
    out: list[str] = []
    for cond in rxn.get("conditions") or []:
        if not isinstance(cond, dict):
            continue
        role = str(cond.get("role", "")).strip().lower()
        label = str(cond.get("label") or "").strip()
        drawn = (label and label.lower() != "none") or role == "catalyst"
        if cond.get("drawn") is False:
            drawn = False
        if not drawn:
            continue
        key = canon_smiles(cond.get("smiles"), stereo)
        if key:
            out.append(key)
    return out


def _multiset(items: Iterable[str]) -> tuple[tuple[str, int], ...]:
    counts: Counter[str] = Counter()
    for item in items:
        counts[item] += 1
    return tuple(sorted(counts.items()))


def _reconcile_roles(pred_r, pred_c, gt_r, gt_c):
    pr, gr, pc, gc = Counter(pred_r), Counter(gt_r), Counter(pred_c), Counter(gt_c)
    forgiven_pred = (pr - gr) & gc
    forgiven_gt = (gr - pr) & pc
    return (
        list((pr - forgiven_pred).elements()),
        list((gr - forgiven_gt).elements()),
        list((pc + forgiven_pred).elements()),
    )


def _compatible(pred: dict, gt: dict, *, use_conditions: bool, stereo: bool) -> bool:
    pred_r = extract_reactant_smiles(pred, stereo=stereo)
    pred_p = extract_product_smiles(pred, stereo=stereo)
    pred_c = extract_condition_smiles(pred, stereo=stereo)
    gt_r = extract_reactant_smiles(gt, stereo=stereo)
    gt_p = extract_product_smiles(gt, stereo=stereo)
    gt_c = extract_condition_smiles(gt, stereo=stereo)
    pr, gr, pc = _reconcile_roles(pred_r, pred_c, gt_r, gt_c)
    if Counter(pr) != Counter(gr) or Counter(pred_p) != Counter(gt_p):
        return False
    if use_conditions:
        drawn = drawn_condition_smiles(gt, stereo=stereo)
        if drawn:
            predicted = Counter(pc)
            if not all(predicted.get(key, 0) >= count for key, count in Counter(drawn).items()):
                return False
    return True


def _max_bipartite_matching(adjacency: list[list[int]], right_size: int) -> int:
    """Hopcroft-Karp on a 0/1 compatibility graph; returns the maximum number of pairs."""
    left_size = len(adjacency)
    pair_left = [-1] * left_size
    pair_right = [-1] * right_size
    distance = [0] * left_size

    def bfs() -> bool:
        queue = []
        for node in range(left_size):
            if pair_left[node] == -1:
                distance[node] = 0
                queue.append(node)
            else:
                distance[node] = -1
        found = False
        head = 0
        while head < len(queue):
            node = queue[head]
            head += 1
            for target in adjacency[node]:
                partner = pair_right[target]
                if partner == -1:
                    found = True
                elif distance[partner] == -1:
                    distance[partner] = distance[node] + 1
                    queue.append(partner)
        return found

    def dfs(node: int) -> bool:
        for target in adjacency[node]:
            partner = pair_right[target]
            if partner == -1 or (distance[partner] == distance[node] + 1 and dfs(partner)):
                pair_left[node] = target
                pair_right[target] = node
                return True
        distance[node] = -1
        return False

    matched = 0
    while bfs():
        for node in range(left_size):
            if pair_left[node] == -1 and dfs(node):
                matched += 1
    return matched


def count_matches(
    pred_rxns: list[dict],
    gt_rxns: list[dict],
    *,
    use_conditions: bool = False,
    stereo: bool = False,
) -> int:
    """One-to-one matched reactions between a prediction list and a GT list."""
    if not pred_rxns or not gt_rxns:
        return 0
    adjacency: list[list[int]] = [[] for _ in pred_rxns]
    for index, pred in enumerate(pred_rxns):
        for target, gt in enumerate(gt_rxns):
            if _compatible(pred, gt, use_conditions=use_conditions, stereo=stereo):
                adjacency[index].append(target)
    return _max_bipartite_matching(adjacency, len(gt_rxns))


def aggregate_prf(tp: int, n_pred: int, n_gt: int) -> dict[str, float | int]:
    precision = tp / n_pred if n_pred else 0.0
    recall = tp / n_gt if n_gt else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    return {
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "tp": tp,
        "n_pred": n_pred,
        "n_gt": n_gt,
    }


def score_samples(
    preds: dict[str, Any],
    gts: dict[str, dict],
    *,
    names: Iterable[str] | None = None,
    use_conditions: bool = False,
    stereo: bool = False,
) -> dict[str, Any]:
    """Corpus score over ``names`` (default: every GT sample, missing predictions count as empty)."""
    selected = sorted(gts) if names is None else sorted(set(names))
    tp = n_pred = n_gt = missing = 0
    for name in selected:
        gt_rxns = (gts.get(name) or {}).get("reactions") or []
        pred_sample = preds.get(name)
        pred_rxns = (pred_sample or {}).get("reactions") or []
        if pred_sample is None:
            missing += 1
        tp += count_matches(pred_rxns, gt_rxns, use_conditions=use_conditions, stereo=stereo)
        n_pred += len(pred_rxns)
        n_gt += len(gt_rxns)
    result = aggregate_prf(tp, n_pred, n_gt)
    result.update({"n_graphics": len(selected), "n_missing_predictions": missing})
    return result


def per_reaction_matches(
    pred_rxns: list[dict],
    gt_rxns: list[dict],
    *,
    use_conditions: bool = False,
    stereo: bool = False,
) -> tuple[list[int], list[int]]:
    """Return (matched gt indices, matched pred indices) for one sample."""
    adjacency: list[list[int]] = [[] for _ in pred_rxns]
    for index, pred in enumerate(pred_rxns):
        for target, gt in enumerate(gt_rxns):
            if _compatible(pred, gt, use_conditions=use_conditions, stereo=stereo):
                adjacency[index].append(target)
    # Greedy-on-top-of-maximum: run HK, then reconstruct pairs from the final matching.
    left_size = len(pred_rxns)
    pair_left = [-1] * left_size
    pair_right = [-1] * len(gt_rxns)
    distance = [0] * left_size

    def bfs() -> bool:
        queue = []
        for node in range(left_size):
            if pair_left[node] == -1:
                distance[node] = 0
                queue.append(node)
            else:
                distance[node] = -1
        found = False
        head = 0
        while head < len(queue):
            node = queue[head]
            head += 1
            for target in adjacency[node]:
                partner = pair_right[target]
                if partner == -1:
                    found = True
                elif distance[partner] == -1:
                    distance[partner] = distance[node] + 1
                    queue.append(partner)
        return found

    def dfs(node: int) -> bool:
        for target in adjacency[node]:
            partner = pair_right[target]
            if partner == -1 or (distance[partner] == distance[node] + 1 and dfs(partner)):
                pair_left[node] = target
                pair_right[target] = node
                return True
        distance[node] = -1
        return False

    while bfs():
        for node in range(left_size):
            if pair_left[node] == -1 and dfs(node):
                pass
    gt_hit = sorted({target for target in pair_right if target != -1})
    pred_hit = sorted({node for node, target in enumerate(pair_left) if target != -1})
    return gt_hit, pred_hit


def reaction_to_text(rxn: dict) -> str:
    """Compact human-readable reaction key for error analysis."""
    def side(items):
        return ".".join(sorted(canon_smiles(item.get("smiles")) or "?" for item in items or [] if isinstance(item, dict)))

    return f"{side(rxn.get('reactants'))}>>{side(rxn.get('products'))}"


def normalize_reaction_smiles(text: str) -> tuple[str, str] | None:
    """Split a Reaxys ``reactants>>products`` string into canonical multiset keys."""
    if not isinstance(text, str) or ">>" not in text:
        return None
    left, _, right = text.partition(">>")
    reactants = tuple(sorted(key for key in (canon_smiles(part) for part in left.split(".")) if key))
    products = tuple(sorted(key for key in (canon_smiles(part) for part in right.split(".")) if key))
    if not reactants or not products:
        return None
    return ".".join(reactants), ".".join(products)


def reaxys_signature(rxn: dict) -> tuple[str, str] | None:
    reactants = extract_reactant_smiles(rxn)
    products = extract_product_smiles(rxn)
    if not reactants or not products:
        return None
    return ".".join(sorted(reactants)), ".".join(sorted(products))


def subset_name(name: str) -> str:
    """Infer the ChemEAGLE subset from a figure file name (used only for reporting)."""
    lowered = name.lower()
    if re.match(r"^(acs\.|ajoc|ejoc|anie)\.", lowered):
        return "openchemie"
    if re.search(r"_oc|_jacs|_acscat|_image_", lowered):
        return "research"
    return "review"
