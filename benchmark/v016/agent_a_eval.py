"""Agent A's dev-split measurement of the V0.1.6 deterministic reconstruction tool.

This script is self-contained and read-only with respect to the lead's audit
(``benchmark/v016/decompose.py``): it imports nothing from it, re-implements the audit
protocol on top of the *tool* operators in ``skills/chemdata/scripts/rgroup.py``, and
writes ``benchmark/reports/v016/RECON_TOOL_EVAL.json``.

Only the frozen **dev** figures of ``benchmark/datasets/v016/SPLITS_RECON_V016.json`` are
read.  The held-out figures are never scored or inspected here.

Metrics (per stratum and overall):
  R10  site-keyed assembly given the exact sites cut from the concrete structure
  R11  binding: Attachment-Graph sites, bare-fragment semantic uniqueness, atom-0 baseline
  R12  cross-arrow transfer of reactant-derived groups onto the product template
  R13  single-dummy full reconstruction (decompose -> assemble -> compare)
  plus the invalid-assembly rate, ambiguity rate and an impossibility taxonomy.

Usage::

    python -X utf8 -m benchmark.v016.agent_a_eval
"""
from __future__ import annotations

import itertools
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
SKILL_SCRIPTS = REPO / "skills" / "chemdata" / "scripts"
if str(SKILL_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SKILL_SCRIPTS))

from rdkit import Chem, RDLogger  # noqa: E402

RDLogger.DisableLog("rdApp.*")

import attachment  # noqa: E402
import rgroup  # noqa: E402

from benchmark.v016.common import DATA, DATASETS, REPORTS  # noqa: E402
from benchmark.v015.common import read_json, utc_now, write_json  # noqa: E402
from benchmark.v015.oracle_reconstruct import template_stratum  # noqa: E402

MAX_ARITY = 4
MAX_BIND_SITES = 3
MAX_BIND_ATOMS = 20


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def mols(items) -> list[str]:
    out = []
    for item in items or []:
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict) and isinstance(item.get("smiles"), str):
            out.append(item["smiles"])
    return out


def key_of(smiles: str) -> str | None:
    return attachment.smiles_key(smiles, stereo=True)


def conn_of(smiles: str) -> str | None:
    return attachment.smiles_key(smiles, stereo=False)


def multiset(values) -> tuple[str, ...]:
    return tuple(sorted(value for value in (key_of(str(v)) for v in values) if value))


def has_stereo(smiles: str) -> bool:
    mol = attachment.mol_of(smiles or "")
    if mol is None:
        return False
    if Chem.FindMolChiralCenters(mol, includeUnassigned=False, useLegacyImplementation=False):
        return True
    return any(bond.GetStereo() != Chem.BondStereo.STEREONONE for bond in mol.GetBonds())


def strict_smiles(smiles: str) -> str | None:
    """Canonical SMILES preserving stereo; used for multiset comparison."""
    return attachment.smiles_key(smiles or "", stereo=True)


# ---------------------------------------------------------------------------
# Per-side decomposition (template molecules <-> concrete molecules)
# ---------------------------------------------------------------------------
def decompose_side(template_list: list[str], concrete_list: list[str]) -> dict:
    """Find an exact, label-consistent assignment of template molecules to concrete ones."""
    templates = [s for s in template_list if s]
    concretes = [s for s in concrete_list if s]
    if not templates or not concretes:
        return {"status": "empty_side", "reason": "empty_side", "structureValid": False}
    if len(templates) != len(concretes):
        return {"status": "arity_mismatch", "reason": "arity_mismatch",
                "structureValid": False, "arity": [len(templates), len(concretes)]}
    if len(templates) > MAX_ARITY:
        return {"status": "arity_unsupported", "reason": "arity_unsupported",
                "structureValid": False}
    results: list[tuple[tuple[int, ...], list[dict], dict, bool]] = []
    reasons: Counter = Counter()
    failures: list[dict] = []
    for permutation in itertools.permutations(range(len(concretes)), len(templates)):
        pair_blocks: list[dict] = []
        labels: dict[str, str] = {}
        consistent = True
        ok = True
        for template_index, concrete_index in enumerate(permutation):
            block = rgroup.decompose_molecule(templates[template_index],
                                             concretes[concrete_index])
            if block["status"] == "fixed_ok":
                block = {"status": "ok", "decompositions": [
                    {"siteGroups": {}, "labelGroups": {}, "tier": "fixed", "exact": True}
                ]}
            if block["status"] != "ok":
                reasons[block.get("reason") or block["status"]] += 1
                if len(failures) < 4:
                    failures.append(block)
                ok = False
                break
            best = block["decompositions"][0]
            pair_blocks.append(best)
            for label, value in (best.get("labelGroups") or {}).items():
                if label in labels and key_of(labels[label]) != key_of(value):
                    consistent = False
                labels[label] = value
        if not ok:
            continue
        results.append((permutation, pair_blocks, labels, consistent))
        if len(results) >= 16:
            break
    if not results:
        reason = reasons.most_common(1)[0][0] if reasons else "no_candidate"
        return {"status": "unrepresentable", "reason": reason, "structureValid": False,
                "reasons": dict(reasons), "blockDetails": failures}
    preferred = next((item for item in results if item[3]), results[0])
    permutation, pair_blocks, labels, consistent = preferred
    site_groups: dict[str, str] = {}
    for template_index, block in enumerate(pair_blocks):
        for site, value in (block.get("siteGroups") or {}).items():
            site_groups[f"{template_index}:{site}"] = value
    tier = pair_blocks[0].get("tier") if pair_blocks else None
    return {
        "status": "ok",
        "reason": "ok",
        "structureValid": True,
        "assignment": list(permutation),
        "labelGroups": labels,
        "siteGroups": site_groups,
        "labelsConsistent": consistent,
        "tier": tier,
        "ambiguous": len({tuple(sorted(item[2])) for item in results}) > 1,
        "hasStereoOnlyFailure": False,
    }


# ---------------------------------------------------------------------------
# R10: site-keyed assembly from the exact decomposition
# ---------------------------------------------------------------------------
def r10_check(template_list: list[str], concrete_list: list[str],
              side_block: dict) -> dict | None:
    if not side_block.get("structureValid"):
        return None
    assignment = side_block.get("assignment") or []
    site_groups = side_block.get("siteGroups") or {}
    assembled: list[str] = []
    for template_index, template_smiles in enumerate(template_list):
        per_molecule = {
            int(str(key).split(":", 1)[1]): value
            for key, value in site_groups.items()
            if str(key).split(":", 1)[0] == str(template_index)
        }
        if attachment.template_info(template_smiles).get("status") != "ok":
            return {"exact": False, "assembled": None, "problems": ["template_unparseable"]}
        result = rgroup.assemble_sites(template_smiles, per_molecule)
        if not result.get("valid"):
            return {"exact": False, "assembled": None,
                    "problems": result.get("problems") or []}
        assembled.append(result["smiles"])
    target = multiset(concrete_list)
    got = multiset(assembled)
    return {"exact": got == target, "assembled": got, "target": target,
            "assignment": assignment}


# ---------------------------------------------------------------------------
# R11: binding.  (i) explicit Attachment-Graph sites, (ii) semantic uniqueness,
# (iii) the canonical-atom-0 baseline
# ---------------------------------------------------------------------------
def _bare_form(value: str) -> dict | None:
    """Turn a marked fragment into the bare {smiles, attachAtom} pair the agent would write."""
    spec = attachment.resolve_group(value, key="r11", allow_bare=False)
    if spec["status"] != "ok" or spec.get("attachAtom") is None:
        return None
    mol = spec["mol"]
    markers = list(spec.get("markerAtoms") or [])
    keep = [index for index in range(mol.GetNumAtoms()) if index not in markers]
    old_to_new = {old: position for position, old in enumerate(keep)}
    rw = Chem.RWMol()
    for old in keep:
        rw.AddAtom(attachment.copy_atom(mol.GetAtomWithIdx(old)))
    for bond in mol.GetBonds():
        begin, end = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        if begin in old_to_new and end in old_to_new:
            attachment.copy_bond(rw, old_to_new[begin], old_to_new[end], bond)
    bare = rw.GetMol()
    try:
        Chem.SanitizeMol(bare)
    except Exception:  # noqa: BLE001
        return None
    attach_new = old_to_new.get(spec["attachAtom"])
    try:
        canonical = Chem.MolToSmiles(bare)
        canonical_mol = Chem.MolFromSmiles(canonical)
    except Exception:  # noqa: BLE001
        return None
    if canonical_mol is None:  # pragma: no cover - defensive
        return None
    mapping = canonical_mol.GetSubstructMatch(bare, useChirality=False)
    if not mapping:
        return None
    canonical_atom = mapping[attach_new]
    return {"smiles": canonical, "attachAtom": int(canonical_atom),
            "bareKey": attachment.mol_key(bare)}


def r11_profile(template_smiles: str, site_groups: dict[str, str],
                concrete_smiles: str) -> dict | None:
    keys = sorted(int(str(key).split(":", 1)[1]) for key in site_groups)
    if len(keys) > MAX_BIND_SITES:
        return None
    marked = {key: value for key, value in site_groups.items()
              if key.startswith("0:")}
    marked = {int(str(key).split(":", 1)[1]): value for key, value in marked.items()}
    if not marked:
        return None
    bare: dict[int, dict] = {}
    for index, value in marked.items():
        converted = _bare_form(value)
        if converted is None:
            return None
        bare[index] = converted
    target = key_of(concrete_smiles)
    # (i) Attachment-Graph form: explicit attachAtom
    graph_groups = {index: {"smiles": item["bareKey"], "attachAtom": item["attachAtom"]}
                    for index, item in bare.items()}
    graph_result = rgroup.assemble_sites(template_smiles, graph_groups)
    graph_correct = bool(graph_result.get("valid")
                         and graph_result.get("smiles") == target)
    # (iii) the naive convention: attach at canonical atom 0
    naive_groups = {index: {"smiles": item["bareKey"], "attachAtom": 0}
                    for index, item in bare.items()}
    naive_result = rgroup.assemble_sites(template_smiles, naive_groups)
    naive_correct = bool(naive_result.get("valid")
                         and naive_result.get("smiles") == target)
    # (ii) semantic uniqueness through the bare-fragment API
    bare_values = {index: item["bareKey"] for index, item in bare.items()}
    unique = True
    variants: set[str] = set()
    per_site_variants: dict[int, int] = {}
    for index, item in bare.items():
        atom_count = attachment.mol_of(item["bareKey"]).GetNumAtoms()
        site_variants: set[str] = set()
        for attach in range(min(atom_count, MAX_BIND_ATOMS)):
            trial = {key: {"smiles": value, "attachAtom": 0}
                     for key, value in bare_values.items()}
            trial[index] = {"smiles": item["bareKey"], "attachAtom": attach}
            result = rgroup.assemble_sites(template_smiles, trial)
            if result.get("valid") and result.get("smiles"):
                site_variants.add(result["smiles"])
                variants.add(result["smiles"])
        per_site_variants[index] = len(site_variants)
        if len(site_variants) > 1:
            unique = False
    bind_ok = None
    bind_correct = None
    if unique:
        bind_result = rgroup.bind_sites(template_smiles,
                                        {"R": list(bare_values.values())[0]})
        if len(bare_values) == 1:
            bind_ok = bind_result.get("status")
            bind_correct = bool(bind_result.get("assembled") == target
                                or (bind_result.get("expansions") or [None])[0] == target)
    return {
        "status": "ok",
        "graphCorrect": graph_correct,
        "naiveCorrect": naive_correct,
        "unique": unique,
        "variantCount": len(variants),
        "perSiteVariantCounts": {str(k): v for k, v in per_site_variants.items()},
        "bindStatus": bind_ok,
        "bindCorrect": bind_correct,
    }


# ---------------------------------------------------------------------------
# R12: cross-arrow transfer
# ---------------------------------------------------------------------------
def r12_check(template: dict, gold: dict, reactant_block: dict,
              product_block: dict) -> dict | None:
    if not (reactant_block.get("structureValid") and product_block.get("structureValid")):
        return None
    template_reactants = mols(template.get("reactants"))
    template_products = mols(template.get("products"))
    # work on the one molecule on each side that actually carries attachment sites
    def dummy_molecules(smiles_list: list[str]) -> list[tuple[int, str]]:
        out = []
        for index, smiles in enumerate(smiles_list):
            info = attachment.template_info(smiles)
            if info.get("status") == "ok" and info.get("sites"):
                out.append((index, smiles))
        return out

    reactant_candidates = dummy_molecules(template_reactants)
    product_candidates = dummy_molecules(template_products)
    if len(reactant_candidates) != 1 or len(product_candidates) != 1:
        return {"status": "multi_molecule_unsupported"}
    reactant_index, reactant_smiles = reactant_candidates[0]
    product_index, product_smiles = product_candidates[0]
    reactant_sites = {
        key.split(":", 1)[1]: value
        for key, value in (reactant_block.get("siteGroups") or {}).items()
        if key.split(":", 1)[0] == str(reactant_index)
    }
    transfer = rgroup.transfer_sites(
        reactant_smiles, product_smiles,
        {"siteGroups": reactant_sites,
         "labelGroups": reactant_block.get("labelGroups") or {}},
    )
    status = transfer.get("status")
    if status not in ("ok", "ambiguous"):
        return {"status": status, "missing": transfer.get("missing") or []}
    assembled = [candidate["assembled"] for candidate in transfer.get("candidates") or []]
    gold_products = mols(gold.get("products"))
    target = {key for key in (key_of(smiles) for smiles in gold_products) if key}
    exact = len(assembled) == 1 and key_of(assembled[0]) in target
    return {
        "status": "ok",
        "exact": exact,
        "ambiguous": status == "ambiguous",
        "candidateCount": len(assembled),
        "transferStatus": status,
        "conservation": transfer.get("conservation") or {},
    }


# ---------------------------------------------------------------------------
# Taxonomy of the residual impossible cases
# ---------------------------------------------------------------------------
def classify_failure(side: str, template_list: list[str], gold_list: list[str],
                     block: dict) -> dict:
    reason = block.get("reason") or "unknown"
    entry = {"side": side, "reason": reason}
    if reason == "gold_unresolved":
        entry["class"] = "annotation_gold_unresolved"
        return entry
    if reason in ("fixed_mismatch",):
        entry["class"] = "reference_inconsistent"
        return entry
    if reason == "no_core_match":
        entry["class"] = "reference_inconsistent_or_unsupported_core"
        return entry
    if reason == "substituted_fixed_position":
        entry["class"] = "template_omits_fixed_substituent"
        return entry
    if reason in ("substituent_multi_attachment", "shared_attachment_atom",
                  "dummy_not_terminal", "dummy_only_arity_mismatch",
                  "multi_component_template", "concrete_multicomponent",
                  "arity_mismatch", "label_conflict", "empty_side",
                  "arity_unsupported"):
        entry["class"] = "representational_limit"
        return entry
    if reason in ("assembly_failed", "match_failed", "query_unavailable"):
        entry["class"] = "tool_bug"
        return entry
    if reason in ("fixed_ok",):
        return entry
    # dig into the per-molecule blocks to separate stereo-only failures from real ones
    details = block.get("blockDetails") or []
    detail = next((item for item in details if item.get("status") == "assembled_but_wrong"), None)
    if detail is None and block.get("status") == "assembled_but_wrong":
        detail = block
    if detail is not None:
        decomposition = (detail.get("decompositions") or [{}])[0]
        connectivity_exact = bool(decomposition.get("exactConnectivityOnly")
                                  or detail.get("stereoOnly"))
        concrete_has_stereo = any(has_stereo(smiles) for smiles in gold_list)
        assembled_has_stereo = has_stereo(decomposition.get("assembled") or "")
        if connectivity_exact:
            if not concrete_has_stereo:
                entry["class"] = "annotation_stereo_omitted"
            elif not assembled_has_stereo:
                entry["class"] = "template_under_specified_stereo"
            else:
                entry["class"] = "stereo_conflict"
        else:
            entry["class"] = "connectivity_mismatch"
            if concrete_has_stereo:
                entry["concreteHasStereo"] = True
        entry["connectivityExact"] = connectivity_exact
        return entry
    entry["class"] = "unclassified"
    return entry


# ---------------------------------------------------------------------------
# Baseline (V0.1.5 Oracle) numbers on the same dev split
# ---------------------------------------------------------------------------
def baseline_dev() -> dict:
    """Recompute the V0.1.5 Oracle A0/A1 on the dev figures (read-only import)."""
    from benchmark.v015.oracle_reconstruct import (  # noqa: PLC0415
        _expand_side,
        _side_key,
        derive_from,
    )

    path = REPO / "_data" / "v015" / "derived" / "GT_RECON.json"
    try:
        gt = read_json(path)["figures"]
    except Exception:  # noqa: BLE001
        return {}
    split = read_json(DATASETS / "SPLITS_RECON_V016.json")
    totals: Counter = Counter()
    strata: dict[str, Counter] = defaultdict(Counter)
    for figure in split["dev"]["figureKeys"]:
        entry = gt.get(figure)
        if entry is None:
            continue
        template = entry.get("reactionTemplate") or {}
        stratum = template_stratum(template)
        template_reactants = mols(template.get("reactants"))
        template_products = mols(template.get("products"))
        for label in sorted((entry.get("detailedReactions") or {}).keys()):
            reaction = entry["detailedReactions"][label]
            gold_reactants = mols(reaction.get("reactants"))
            gold_products = mols(reaction.get("products"))
            for counter in (totals, strata[stratum]):
                counter["examples"] += 1
            if any(
                attachment.mol_of(smiles) is not None
                and any(attachment.is_placeholder(atom)
                        for atom in attachment.mol_of(smiles).GetAtoms())
                for smiles in gold_reactants + gold_products
            ):
                continue
            # V0.1.5 denominator: a0_attempted counts REACTIONS (gold-unresolved excluded),
            # not sides; this reproduces the shipped path's 0.6946 all / 0.7063 dev exactly.
            for counter in (totals, strata[stratum]):
                counter["a0_attempted"] += 1
            for side, template_side, gold_side in (
                ("reactants", template_reactants, gold_reactants),
                ("products", template_products, gold_products),
            ):
                try:
                    groups, _notices = derive_from(template_side, gold_side)
                    expanded = _expand_side(template_side, groups)
                except Exception:  # noqa: BLE001
                    expanded = []
                ok = bool(expanded) and _side_key(expanded) == _side_key(gold_side)
                for counter in (totals, strata[stratum]):
                    counter[f"a0_{side}_ok"] += int(ok)
            for counter in (totals, strata[stratum]):
                counter["a1_attempted"] += 1
            try:
                reactant_groups, _notices = derive_from(template_reactants, gold_reactants)
                transferred = _expand_side(template_products, reactant_groups)
            except Exception:  # noqa: BLE001
                transferred = []
            transfer_ok = bool(transferred) and _side_key(transferred) == _side_key(gold_products)
            for counter in (totals, strata[stratum]):
                counter["a1_product_ok"] += int(transfer_ok)

    def rate(counter: Counter, numerator: str, denominator: str) -> float | None:
        total = counter[denominator]
        return round(counter[numerator] / total, 4) if total else None

    def block(counter: Counter) -> dict:
        return {
            "examples": counter["examples"],
            "a0ProductExact": rate(counter, "a0_products_ok", "a0_attempted"),
            "a0ReactantExact": rate(counter, "a0_reactants_ok", "a0_attempted"),
            "a1ProductExact": rate(counter, "a1_product_ok", "a1_attempted"),
        }

    replay_path = REPORTS / "V015_GREEDY_REPLAY.json"
    cross_check: dict = {"source": "benchmark/reports/v016/V015_GREEDY_REPLAY.json",
                         "note": "independent replay of the shipped V0.1.5 path on this split",
                         "matches": None}
    if replay_path.is_file():
        try:
            replay = read_json(replay_path)
        except Exception:  # noqa: BLE001
            replay = None
        if isinstance(replay, dict):
            dev_block = None
            for key in ("blocks", "dev", "splits"):
                candidate = replay.get(key)
                if isinstance(candidate, dict):
                    dev_block = candidate.get("dev") if "dev" in candidate else candidate
                    break
            if isinstance(dev_block, dict):
                lead_dev = {key: dev_block.get(key) for key in
                            ("a0ProductExact", "a0ReactantExact", "a1ProductExact")
                            if dev_block.get(key) is not None}
                cross_check["leadDev"] = lead_dev
                if lead_dev.get("a0ProductExact") is not None:
                    own = block(totals).get("a0ProductExact")
                    cross_check["matches"] = bool(
                        own is not None and abs(lead_dev["a0ProductExact"] - own) < 5e-3)
    return {
        "source": "benchmark/v015/oracle_reconstruct.py (recomputed live on the dev split)",
        "denominator": ("a0_attempted counts reactions, not sides, matching the V0.1.5 report "
                        "definition; gold-unresolved annotations are excluded"),
        "crossCheck": cross_check,
        "metric": ("V0.1.5 Oracle A0/A1 on the same dev figures; A0 = greedy reverse_rgroup "
                   "then expand per side (the number this revision replaces), A1 = reactant "
                   "label transfer to the product template"),
        "overall": block(totals),
        "strata": {name: block(counter) for name, counter in sorted(strata.items())},
    }


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------
def main() -> int:
    gt = read_json(DATA / "derived" / "GT_RECON.json")["figures"]
    split = read_json(DATASETS / "SPLITS_RECON_V016.json")
    dev_figures = split["dev"]["figureKeys"]
    total_counter: Counter = Counter()
    strata: dict[str, Counter] = defaultdict(Counter)
    taxonomy: Counter = Counter()
    taxonomy_examples: dict[str, list] = defaultdict(list)
    side_failures: Counter = Counter()
    r11_totals = Counter()
    r11_strata: dict[str, Counter] = defaultdict(Counter)
    examples: list[dict] = []
    figures_out: dict[str, dict] = {}
    r10_failures: list[dict] = []

    for figure in dev_figures:
        entry = gt.get(figure)
        if entry is None:
            total_counter["missingFigure"] += 1
            continue
        template = entry.get("reactionTemplate") or {}
        stratum = template_stratum(template)
        counts: Counter = Counter()
        for label in sorted((entry.get("detailedReactions") or {}).keys()):
            reaction = entry["detailedReactions"][label]
            counts["examples"] += 1
            total_counter["examples"] += 1
            strata[stratum]["examples"] += 1
            gold_reactants = mols(reaction.get("reactants"))
            gold_products = mols(reaction.get("products"))
            gold_all = gold_reactants + gold_products
            gold_dummy = any(
                attachment.mol_of(smiles) is not None
                and any(attachment.is_placeholder(atom)
                        for atom in attachment.mol_of(smiles).GetAtoms())
                for smiles in gold_all
            )
            if gold_dummy:
                total_counter["goldUnresolved"] += 1
                strata[stratum]["goldUnresolved"] += 1
                taxonomy["annotation_gold_unresolved"] += 1
                if len(taxonomy_examples["annotation_gold_unresolved"]) < 4:
                    taxonomy_examples["annotation_gold_unresolved"].append(
                        {"figure": figure, "example": label}
                    )
                continue
            template_reactants = mols(template.get("reactants"))
            template_products = mols(template.get("products"))
            blocks: dict[str, dict] = {}
            for side, template_list, gold_list in (
                ("reactants", template_reactants, gold_reactants),
                ("products", template_products, gold_products),
            ):
                block = decompose_side(template_list, gold_list)
                blocks[side] = block
                if block.get("structureValid"):
                    total_counter[f"{side}_representable"] += 1
                    strata[stratum][f"{side}_representable"] += 1
                    if block.get("ambiguous"):
                        total_counter[f"{side}_ambiguous"] += 1
                        strata[stratum][f"{side}_ambiguous"] += 1
                else:
                    failure = classify_failure(side, template_list, gold_list, block)
                    taxonomy[failure["class"]] += 1
                    side_failures[f"{side}:{failure['class']}"] += 1
                    if failure["class"] in ("annotation_stereo_omitted", "stereo_conflict",
                                            "template_under_specified_stereo"):
                        total_counter[f"{side}_connectivity_only"] += 1
                        strata[stratum][f"{side}_connectivity_only"] += 1
                    if len(taxonomy_examples[failure["class"]]) < 4:
                        taxonomy_examples[failure["class"]].append(
                            {"figure": figure, "example": label, "side": side,
                             "reason": failure["reason"],
                             "template": template_list, "concrete": gold_list}
                        )
            both = bool(blocks["reactants"].get("structureValid")
                        and blocks["products"].get("structureValid"))
            for side in ("reactants", "products"):
                for counter in (total_counter, strata[stratum]):
                    counter[f"{side}_representable_plus"] = (
                        counter[f"{side}_representable"]
                        + counter[f"{side}_connectivity_only"]
                    )
            total_counter["bothSidesRepresentable"] += int(both)
            strata[stratum]["bothSidesRepresentable"] += int(both)

            # ---- R10: assembly with the exact site groups --------------------------
            r10 = r10_check(template_products, gold_products, blocks["products"]) if template_products else None
            if r10 is not None:
                total_counter["r10_attempted"] += 1
                strata[stratum]["r10_attempted"] += 1
                if r10["exact"]:
                    total_counter["r10_exact"] += 1
                    strata[stratum]["r10_exact"] += 1
                else:
                    total_counter["r10_invalid"] += 1
                    strata[stratum]["r10_invalid"] += 1
                    if len(r10_failures) < 20:
                        r10_failures.append({"figure": figure, "example": label,
                                             "template": template_products,
                                             "concrete": gold_products,
                                             "problems": r10.get("problems")})

            # ---- R13: single-dummy full reconstruction ----------------------------
            if stratum == "single" and len(template_products) == 1:
                block = blocks["products"]
                total_counter["r13_attempted"] += 1
                strata[stratum]["r13_attempted"] += 1
                if block.get("structureValid"):
                    total_counter["r13_exact"] += 1
                    strata[stratum]["r13_exact"] += 1
                    total_counter["r13_connectivity_exact"] += 1
                    strata[stratum]["r13_connectivity_exact"] += 1
                else:
                    reason = block.get("reason") or "unknown"
                    total_counter[f"r13_miss_{reason}"] += 1
                    decomposition = (block.get("decompositions") or [{}])[0]
                    if decomposition.get("exactConnectivityOnly") or block.get("stereoOnly"):
                        total_counter["r13_connectivity_exact"] += 1
                        strata[stratum]["r13_connectivity_exact"] += 1

            # ---- R11: binding ------------------------------------------------------
            r11 = None
            if blocks["products"].get("structureValid") and len(template_products) == 1:
                r11 = r11_profile(template_products[0],
                                  blocks["products"].get("siteGroups") or {},
                                  gold_products[0] if gold_products else "")
            if r11 is not None:
                for counter in (total_counter, strata[stratum], r11_totals):
                    if counter is not r11_totals:
                        counter["r11_attempted"] += 1
                        counter["r11_graph_correct"] += int(r11["graphCorrect"])
                        counter["r11_naive_correct"] += int(r11["naiveCorrect"])
                        counter["r11_unique"] += int(r11["unique"])
                        counter["r11_correct_when_unique"] += int(
                            r11["unique"] and r11["graphCorrect"])
                r11_totals["r11_attempted"] += 1
                r11_totals["r11_graph_correct"] += int(r11["graphCorrect"])
                r11_totals["r11_naive_correct"] += int(r11["naiveCorrect"])
                r11_totals["r11_unique"] += int(r11["unique"])

            # ---- R12: cross-arrow transfer ----------------------------------------
            transfer = r12_check(template, reaction, blocks["reactants"], blocks["products"])
            if both and transfer is not None:
                total_counter["r12_attempted"] += 1
                strata[stratum]["r12_attempted"] += 1
                status = transfer.get("transferStatus") or transfer.get("status")
                total_counter[f"r12_status_{status}"] += 1
                strata[stratum][f"r12_status_{status}"] += 1
                if transfer.get("exact"):
                    total_counter["r12_exact"] += 1
                    strata[stratum]["r12_exact"] += 1
                elif status == "ok":
                    total_counter["r12_assembled_wrong"] += 1
                    strata[stratum]["r12_assembled_wrong"] += 1
                if transfer.get("ambiguous"):
                    total_counter["r12_ambiguous"] += 1
                    strata[stratum]["r12_ambiguous"] += 1
            if len(examples) < 2500:
                examples.append({
                    "figure": figure, "example": label, "stratum": stratum,
                    "reactants": blocks["reactants"].get("status"),
                    "products": blocks["products"].get("status"),
                    "reactantsReason": blocks["reactants"].get("reason"),
                    "productsReason": blocks["products"].get("reason"),
                    "r10": (r10 or {}).get("exact"),
                    "r13": (stratum == "single" and blocks["products"].get("structureValid")),
                    "r11": None if r11 is None else {
                        "graphCorrect": r11["graphCorrect"],
                        "naiveCorrect": r11["naiveCorrect"],
                        "unique": r11["unique"],
                    },
                    "r12": None if transfer is None else {
                        "status": transfer.get("transferStatus") or transfer.get("status"),
                        "exact": transfer.get("exact"),
                    },
                })
        figures_out[figure] = {"stratum": stratum, **dict(counts)}

    def rate(counter: Counter, numerator: str, denominator: str) -> float | None:
        total = counter[denominator]
        return round(counter[numerator] / total, 4) if total else None

    def block(counter: Counter) -> dict:
        return {
            "examples": counter["examples"],
            "goldUnresolved": counter["goldUnresolved"],
            "reactantsRepresentable": rate(counter, "reactants_representable", "examples"),
            "productsRepresentable": rate(counter, "products_representable", "examples"),
            "reactantsConnectivityRepresentable": rate(
                counter, "reactants_representable_plus", "examples"),
            "productsConnectivityRepresentable": rate(
                counter, "products_representable_plus", "examples"),
            "bothSidesRepresentable": rate(counter, "bothSidesRepresentable", "examples"),
            "reactantsAmbiguous": rate(counter, "reactants_ambiguous", "examples"),
            "productsAmbiguous": rate(counter, "products_ambiguous", "examples"),
            "R10_exact": rate(counter, "r10_exact", "r10_attempted"),
            "R10_invalidRate": rate(counter, "r10_invalid", "r10_attempted"),
            "R11_graphCorrect": rate(counter, "r11_graph_correct", "r11_attempted"),
            "R11_naiveCorrect": rate(counter, "r11_naive_correct", "r11_attempted"),
            "R11_unique": rate(counter, "r11_unique", "r11_attempted"),
            "R11_correctWhenUnique": rate(counter, "r11_correct_when_unique", "r11_unique"),
            "R11_ambiguityRate": (
                round(1 - counter["r11_unique"] / counter["r11_attempted"], 4)
                if counter["r11_attempted"] else None
            ),
            "R12_exactOfRepresentable": rate(counter, "r12_exact", "r12_attempted"),
            "R12_ambiguousRate": rate(counter, "r12_ambiguous", "r12_attempted"),
            "R13_exact": rate(counter, "r13_exact", "r13_attempted"),
        }

    report = {
        "schema": "chemex.v016.agent-a-recon-tool-eval/1",
        "generatedAt": utc_now(),
        "split": {
            "name": "dev",
            "figures": len(dev_figures),
            "reactions": total_counter["examples"],
            "source": "benchmark/datasets/v016/SPLITS_RECON_V016.json",
            "rule": "held-out figures were never inspected or scored by this script",
        },
        "tool": {
            "operators": ["rgroup.assemble_sites", "rgroup.bind_sites",
                          "rgroup.decompose_molecule", "rgroup.transfer_sites",
                          "rgroup.roundtrip"],
            "coreModule": "skills/chemdata/scripts/attachment.py",
            "assembly": "RWMol.ReplaceAtom surgery with explicit chirality parity transfer",
            "decompose": "exhaustive core-match enumeration, exact reassembly required, "
                         "core+smart query tiers, [Rf] placeholders supported",
        },
        "metricDefinitions": {
            "representable": "an exact, label-consistent decomposition of the annotated "
                             "concrete structures against the annotated template exists",
            "R10": "assembly from those exact site groups reproduces the concrete structures",
            "R11": "binding of the cut fragments: Attachment-Graph attachAtom, semantic "
                   "uniqueness, and the naive canonical-atom-0 convention",
            "R12": "reactant-derived label groups transferred to the product template",
            "R13": "single-dummy full reconstruction (decompose -> assemble -> compare)",
        },
        "blocks": {"overall": block(total_counter),
                   "dev": block(total_counter)},
        "strata": {name: block(counter) for name, counter in sorted(strata.items())},
        "r11": dict(r11_totals),
        "taxonomy": dict(taxonomy.most_common()),
        "taxonomyBySide": dict(side_failures.most_common()),
        "taxonomyExamples": {key: value for key, value in taxonomy_examples.items()},
        "r10Failures": r10_failures,
        "perFigure": figures_out,
        "examples": examples,
        "baselineV015": baseline_dev(),
    }
    REPORTS.mkdir(parents=True, exist_ok=True)
    out = REPORTS / "RECON_TOOL_EVAL.json"
    write_json(out, report)
    print(json.dumps({
        "examples": total_counter["examples"],
        "overall": report["blocks"]["overall"],
        "strata": {name: {
            "examples": row["examples"],
            "products": row["productsRepresentable"],
            "reactants": row["reactantsRepresentable"],
            "R10": row["R10_exact"],
            "R11graph": row["R11_graphCorrect"],
            "R11naive": row["R11_naiveCorrect"],
            "R11uniq": row["R11_unique"],
            "R12": row["R12_exactOfRepresentable"],
            "R13": row["R13_exact"],
        } for name, row in report["strata"].items()},
        "taxonomy": report["taxonomy"],
        "baseline": report["baselineV015"].get("overall"),
    }, indent=2))
    print("wrote", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
