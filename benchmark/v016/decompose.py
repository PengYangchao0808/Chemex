"""Attachment-graph decomposition and the R10-R13 reconstruction audit (no model, no tokens).

Why this module exists
----------------------
The V0.1.5 Oracle reported ``a0ProductExact = 69.5%`` and that number was read as "the
deterministic assembler is only 69.5% accurate".  The implementation does not support that
reading: it reverse-derived substituents with ``rgroup.reverse_rgroup``, which takes the *first*
substructure match and greedily pairs template molecules to concrete molecules; every failure of
that greedy step was charged to the assembler.

This module measures the ceiling instead of one implementation of it.  For each annotated concrete
molecule it enumerates *all* core matches, keeps only decompositions that reassemble the molecule
exactly, and reports what a deterministic assembler can do when it is given correct attachment
sites.  It also separates what no assembler can do: reference inconsistencies in the annotation,
ring-closing substituents, and genuinely ambiguous figures.

Two matching tiers
------------------
1. ``core``  — the template with its dummies (and explicit hydrogens) removed.  Handles an
   unsubstituted (R = H) position directly.  Fails for templates whose dummy sits on an aromatic
   nitrogen, because removing that bond leaves an unkekulizable ring.
2. ``smart`` — the template text with every dummy rewritten to SMARTS ``*`` (match any atom).  This
   covers the aromatic-nitrogen case but needs a real atom at the attachment site, so it cannot
   represent R = H.

The two tiers are tried in order and the tier that produced each kept decomposition is recorded.

Metrics
-------
``R10``  assembly mechanics: the exact sites and fragments cut from the concrete structure are
         handed to the site-keyed assembler, which must reproduce that structure.  Pure tool check.
``R11``  binding: those fragments are canonicalised and re-attached through atom 0 — the way an
         agent writes ``{"R1": "CC"}``.  Reported together with the *semantic uniqueness* rate (all
         candidate attachment atoms give the same structure) and the rate at which binding is even
         needed, so "atom 0 is right" is never confused with "the tool bound it correctly".
``R12``  cross-arrow transfer: reactant-derived substituents assembled onto the product template.
``R13``  roundtrip: decompose -> assemble -> compare.

The audit is split-aware: the frozen OpenChemIE split (``benchmark/datasets/v016/
SPLITS_RECON_V016.json``) separates the algorithm-development figures from the held-out figures, and
every table is reported for ``dev`` / ``test`` / ``all`` separately.

Usage::

    python -X utf8 -m benchmark.v016.decompose                     # full audit, writes both reports
    python -X utf8 -m benchmark.v016.decompose --split dev --limit 50
"""
from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from rdkit import Chem, RDLogger

RDLogger.DisableLog("rdApp.*")

from benchmark.v016.common import DATA, DATASETS, REPORTS, mol_key, mol_of  # noqa: E402
from benchmark.v015.common import read_json, utc_now, write_json  # noqa: E402

MAX_MATCHES = 256
MAX_VALID = 8
MAX_BINDING_ATOMS = 40
MAX_TRANSFER_COMBOS = 8

_DUMMY_TOKEN = re.compile(r"\[\s*\d*\s*\*(?:\s*:\s*\d+)?\s*\]|\[\s*Rf\s*\]")
_DUMMY_BARE = re.compile(r"(?<!\[)\*(?!\])")

# OpenChemIE writes two different placeholders: ``*`` (atomic number 0) and ``[Rf]``
# (rutherfordium, atomic number 104, used purely as an R-group placeholder — it has no chemistry
# here).  V0.1.5 counted ``[Rf]`` templates as "fixed, no R group", which mis-classified them.
_DUMMY_ATOMIC_NUMBERS = frozenset({0, 104})


def is_dummy(atom: Chem.Atom) -> bool:
    return atom.GetAtomicNum() in _DUMMY_ATOMIC_NUMBERS


def dummy_label(atom: Chem.Atom) -> str:
    if atom.GetAtomMapNum() > 0:
        return f"R{atom.GetAtomMapNum()}"
    if atom.GetIsotope() > 0:
        return f"R{atom.GetIsotope()}"
    if atom.GetSymbol() == "Rf":
        return "Rf"
    return "R"


def template_stratum(template: dict) -> str:
    """V0.1.6 stratum: same intent as V0.1.5 but ``[Rf]`` counts as an R-group dummy."""
    counts: list[int] = []
    labels: list[str] = []
    duplicate = False
    for side in ("reactants", "products"):
        for smiles in template.get(side) or []:
            mol = mol_of(smiles) if isinstance(smiles, str) else None
            if mol is None:
                continue
            dummies = [atom for atom in mol.GetAtoms() if is_dummy(atom)]
            counts.append(len(dummies))
            current = [dummy_label(atom) for atom in dummies]
            if len(current) != len(set(current)):
                duplicate = True
            labels.extend(current)
    if not any(counts):
        return "fixed"
    if max(counts) <= 1:
        return "single"
    if len(set(labels)) == len(labels) and not duplicate:
        return "labeled_multi"
    return "ambiguous_multi"


# ---------------------------------------------------------------------------
# Vendored graph helpers (deliberately independent of skills/chemdata/scripts so
# the audit keeps measuring the same protocol while the tool is being rewritten)
# ---------------------------------------------------------------------------
def _fragment_smiles(mol: Chem.Mol, atoms: set[int], root: int, *, marker: bool) -> str | None:
    """SMILES of ``atoms``; ``marker`` writes a dummy bond to ``root`` (the attachment atom)."""
    ordered = sorted(atoms)
    rw = Chem.RWMol()
    index_map: dict[int, int] = {}
    dummy_index: int | None = None
    if marker:
        dummy_index = rw.AddAtom(Chem.Atom(0))
    for old in ordered:
        index_map[old] = rw.AddAtom(Chem.Atom(mol.GetAtomWithIdx(old)))
    if dummy_index is not None:
        rw.AddBond(dummy_index, index_map[root], Chem.BondType.SINGLE)
    for bond in mol.GetBonds():
        begin, end = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        if begin in index_map and end in index_map:
            rw.AddBond(index_map[begin], index_map[end], bond.GetBondType())
    fragment = rw.GetMol()
    try:
        Chem.SanitizeMol(fragment)
        return Chem.MolToSmiles(fragment, rootedAtAtom=0 if marker else index_map[root])
    except Exception:  # noqa: BLE001 - reported as fragment_smiles_failed by the caller
        return None


def _group_attachment(group: Chem.Mol) -> tuple[int, bool]:
    markers = [atom.GetIdx() for atom in group.GetAtoms() if is_dummy(atom)]
    if len(markers) > 1:
        raise ValueError("group carries more than one attachment dummy")
    if not markers:
        return 0, False
    neighbours = list(group.GetAtomWithIdx(markers[0]).GetNeighbors())
    if len(neighbours) != 1:
        raise ValueError("group attachment dummy must be terminal")
    return neighbours[0].GetIdx(), True


def assemble_sites(template_smiles: str, site_groups: dict[int, str | dict]) -> str | None:
    """Site-keyed assembly.  Each group is a SMILES (bare -> atom 0, or dummy-marked) or a dict
    ``{"smiles": ..., "attachAtom": k}`` from an Attachment Graph."""
    template = mol_of(template_smiles)
    if template is None:
        return None
    dummies = [atom.GetIdx() for atom in template.GetAtoms() if is_dummy(atom)]
    if not dummies:
        return mol_key(template)
    if template.GetNumAtoms() == 1 and len(dummies) == 1:
        # the whole template molecule is one R group: the group *is* the molecule
        value = site_groups.get(dummies[0])
        if value is None:
            return None
        payload = value.get("smiles") if isinstance(value, dict) else value
        return mol_key(mol_of(payload or ""))
    if any(index not in site_groups for index in dummies):
        return None
    combined = Chem.Mol(template)
    bonds: list[tuple[int, int]] = []
    try:
        for index in dummies:
            value = site_groups[index]
            if isinstance(value, dict):
                group_smiles = value.get("smiles") or ""
                attach = value.get("attachAtom")
                group = mol_of(group_smiles)
                if group is None:
                    return None
                attach_index = int(attach) if attach is not None else 0
                if attach_index >= group.GetNumAtoms():
                    return None
                offset = combined.GetNumAtoms()
                neighbours = list(combined.GetAtomWithIdx(index).GetNeighbors())
                if len(neighbours) != 1:
                    return None
                combined = Chem.CombineMols(combined, group)
                bonds.append((neighbours[0].GetIdx(), offset + attach_index))
            else:
                group = mol_of(value)
                if group is None:
                    return None
                attach_index, _ = _group_attachment(group)
                neighbours = list(combined.GetAtomWithIdx(index).GetNeighbors())
                if len(neighbours) != 1:
                    return None
                offset = combined.GetNumAtoms()
                combined = Chem.CombineMols(combined, group)
                bonds.append((neighbours[0].GetIdx(), offset + attach_index))
        rw = Chem.RWMol(combined)
        for begin, end in bonds:
            rw.AddBond(begin, end, Chem.BondType.SINGLE)
        for atom in sorted(
            (a.GetIdx() for a in rw.GetAtoms() if is_dummy(a)), reverse=True
        ):
            rw.RemoveAtom(atom)
        assembled = rw.GetMol()
        Chem.SanitizeMol(assembled)
    except Exception:  # noqa: BLE001
        return None
    return mol_key(assembled)


# ---------------------------------------------------------------------------
# Template -> matchable query
# ---------------------------------------------------------------------------
def template_sites(template_smiles: str) -> dict:
    mol = mol_of(template_smiles)
    if mol is None:
        return {"status": "template_unparseable", "smiles": template_smiles}
    sites = []
    for atom in mol.GetAtoms():
        if not is_dummy(atom):
            continue
        neighbours = list(atom.GetNeighbors())
        if len(neighbours) == 0:
            # a lone dummy: the whole template molecule is one R group
            if mol.GetNumAtoms() != 1:
                return {"status": "dummy_not_terminal", "smiles": template_smiles}
            continue
        if len(neighbours) != 1:
            return {"status": "dummy_not_terminal", "smiles": template_smiles}
        sites.append(
            {
                "index": atom.GetIdx(),
                "label": dummy_label(atom),
                "attach": neighbours[0].GetIdx() if neighbours else None,
            }
        )
    return {"status": "ok", "smiles": template_smiles, "mol": mol, "sites": sites}


def _core_query(info: dict) -> dict | None:
    """Tier 1: remove dummies and explicit hydrogens; repair the atoms that lost a bond."""
    mol = info["mol"]
    removed = {site["index"] for site in info["sites"]}
    cap: dict[int, int] = Counter()
    for site in info["sites"]:
        cap[site["attach"]] += 1
    keep = [
        atom.GetIdx()
        for atom in mol.GetAtoms()
        if not is_dummy(atom) and atom.GetAtomicNum() != 1
    ]
    rw = Chem.RWMol()
    trans: dict[int, int] = {}
    for old in keep:
        atom = Chem.Atom(mol.GetAtomWithIdx(old))
        rw.AddAtom(atom)
        trans[old] = len(trans)
    for bond in mol.GetBonds():
        begin, end = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        if begin in trans and end in trans:
            rw.AddBond(trans[begin], trans[end], bond.GetBondType())
    for old, count in cap.items():
        if old not in trans:
            continue
        atom = rw.GetAtomWithIdx(trans[old])
        atom.SetNoImplicit(False)
        atom.SetNumExplicitHs(atom.GetNumExplicitHs() + count)
    core = rw.GetMol()
    try:
        Chem.SanitizeMol(core)
    except Exception:  # noqa: BLE001 - tier 2 covers this case
        return None
    return {
        "tier": "core",
        "query": core,
        "siteAtom": {site["index"]: trans.get(site["attach"]) for site in info["sites"]},
        "mappedFromMatch": "core",
    }


def _smart_query(info: dict) -> dict | None:
    """Tier 2: rewrite dummies to SMARTS ``*``; the dummy query atom is the attachment position."""
    text = _DUMMY_TOKEN.sub("*", info["smiles"])
    text = _DUMMY_BARE.sub("*", text)
    try:
        query = Chem.MolFromSmarts(text)
    except Exception:  # noqa: BLE001
        query = None
    if query is None:
        return None
    dummy_atoms = [atom.GetIdx() for atom in query.GetAtoms() if is_dummy(atom)]
    if len(dummy_atoms) != len(info["sites"]):
        return None
    return {
        "tier": "smart",
        "query": query,
        "siteAtom": {
            site["index"]: dummy_atoms[order] for order, site in enumerate(info["sites"])
        },
        "mappedFromMatch": "dummy",
    }


def _components(mol: Chem.Mol, excluded: set[int]) -> list[set[int]]:
    seen: set[int] = set()
    comps: list[set[int]] = []
    for atom in mol.GetAtoms():
        start = atom.GetIdx()
        if start in excluded or start in seen:
            continue
        stack = [start]
        comp: set[int] = set()
        while stack:
            index = stack.pop()
            if index in seen or index in excluded:
                continue
            seen.add(index)
            comp.add(index)
            for neighbour in mol.GetAtomWithIdx(index).GetNeighbors():
                if neighbour.GetIdx() not in seen:
                    stack.append(neighbour.GetIdx())
        comps.append(comp)
    return comps


# ---------------------------------------------------------------------------
# Per-molecule decomposition
# ---------------------------------------------------------------------------
def _evaluate_match(
    concrete: Chem.Mol,
    concrete_smiles: str,
    match: tuple[int, ...],
    info: dict,
    query_info: dict,
) -> dict:
    """Turn one substructure match into either a decomposition or a reasoned rejection."""
    sites = info["sites"]
    tier = query_info["tier"]
    site_atom = query_info["siteAtom"]
    if any(value is None for value in site_atom.values()):
        return {"status": "substituted_fixed_position", "reason": "substituted_fixed_position"}
    attachment_positions = {site["index"]: match[value] for site, value in (
        (site, site_atom[site["index"]]) for site in sites
    )}
    if tier == "core":
        mapped_core = set(match)
        external_key = "core"
    else:
        dummy_positions = set(attachment_positions.values())
        mapped_core = set(match) - dummy_positions
        external_key = "position"
    comps = _components(concrete, mapped_core)
    comps_at: dict[int, list[tuple[set[int], int]]] = defaultdict(list)
    for comp in comps:
        external: list[tuple[int, int]] = []
        for atom_index in comp:
            for neighbour in concrete.GetAtomWithIdx(atom_index).GetNeighbors():
                if neighbour.GetIdx() in mapped_core:
                    external.append((neighbour.GetIdx(), atom_index))
        if len(external) != 1:
            return {"status": "substituent_multi_attachment", "reason": "substituent_multi_attachment"}
        core_atom, root_atom = external[0]
        if tier == "core":
            # the comp hangs off a core atom that must be a dummy attachment site
            if core_atom not in {match[value] for value in site_atom.values()}:
                return {"status": "substituted_fixed_position", "reason": "substituted_fixed_position"}
            comps_at[core_atom].append((comp, root_atom))
        else:
            # the comp contains the attachment position; the core atom it hangs off must be
            # bonded to one of the site positions
            if root_atom not in attachment_positions.values():
                return {"status": "substituted_fixed_position", "reason": "substituted_fixed_position"}
            comps_at[root_atom].append((comp, root_atom))
    # distribute comps over sites; two dummies on one atom make this a small permutation problem
    grouped: dict[int, list[dict]] = defaultdict(list)
    for site in sites:
        grouped[attachment_positions[site["index"]]].append(site)
    for position, position_sites in grouped.items():
        available = comps_at.get(position, [])
        if len(available) > len(position_sites) or (available and len(available) != len(position_sites)):
            if len(available) != len(position_sites):
                return {"status": "shared_attachment_atom", "reason": "shared_attachment_atom"}
        if len(available) <= 1:
            continue
    site_groups: dict[int, str] = {}
    labels: dict[str, str] = {}
    consistent = True
    for position, position_sites in grouped.items():
        available = comps_at.get(position, [])
        if not available:
            if len(position_sites) != 1:
                return {"status": "shared_attachment_atom", "reason": "shared_attachment_atom"}
            site_groups[position_sites[0]["index"]] = "[H]"
            labels[position_sites[0]["label"]] = "[H]"
            continue
        if len(position_sites) == 1:
            comp, root = available[0]
            value = _fragment_smiles(concrete, set(comp), root, marker=True)
            if value is None:
                return {"status": "fragment_smiles_failed", "reason": "fragment_smiles_failed"}
            site_groups[position_sites[0]["index"]] = value
            previous = labels.get(position_sites[0]["label"])
            if previous is not None and mol_key(mol_of(previous)) != mol_key(mol_of(value)):
                consistent = False
            labels[position_sites[0]["label"]] = value
            continue
        # several sites on one atom: enumerate which comp goes to which site
        best = None
        for order in itertools.permutations(range(len(available)), len(position_sites)):
            candidate: dict[int, str] = {}
            ok = True
            for slot, comp_index in enumerate(order):
                comp, root = available[comp_index]
                value = _fragment_smiles(concrete, set(comp), root, marker=True)
                if value is None:
                    ok = False
                    break
                candidate[position_sites[slot]["index"]] = value
            if not ok:
                continue
            assembled = assemble_sites(info["smiles"], candidate)
            if assembled is None:
                continue
            best = candidate
            break
        if best is None:
            return {"status": "shared_attachment_atom", "reason": "shared_attachment_atom"}
        site_groups.update(best)
        for slot in position_sites:
            value = best[slot["index"]]
            previous = labels.get(slot["label"])
            if previous is not None and mol_key(mol_of(previous)) != mol_key(mol_of(value)):
                consistent = False
            labels[slot["label"]] = value
    assembled = assemble_sites(info["smiles"], site_groups)
    concrete_key = mol_key(concrete)
    exact = assembled == concrete_key
    return {
        "status": "ok" if exact else "assembled_but_wrong",
        "siteGroups": {str(k): v for k, v in site_groups.items()},
        "labelGroups": labels,
        "labelsConsistent": consistent,
        "assembled": assembled,
        "exact": exact,
        "exactConnectivityOnly": (
            mol_key(mol_of(assembled), stereo=False) == mol_key(concrete, stereo=False)
            if assembled
            else False
        ),
        "tier": tier,
    }


def decompose_molecule(template_smiles: str, concrete_smiles: str) -> dict:
    info = template_sites(template_smiles)
    if info["status"] != "ok":
        return {"status": info["status"], "reason": info["status"]}
    concrete = mol_of(concrete_smiles)
    if concrete is None:
        return {"status": "concrete_unparseable", "reason": "concrete_unparseable"}
    concrete = Chem.RemoveHs(concrete)
    if not info["sites"]:
        ok = mol_key(concrete) == mol_key(info["mol"])
        return {
            "status": "fixed_ok" if ok else "fixed_mismatch",
            "reason": "fixed" if ok else "fixed_mismatch",
            "decompositions": [],
        }
    concrete_key = mol_key(concrete)
    concrete_conn = mol_key(concrete, stereo=False)
    decompositions: list[dict] = []
    wrong_diagnostics: list[dict] = []
    seen: set = set()
    reasons: Counter = Counter()
    matches_considered = 0
    for builder in (_core_query, _smart_query):
        query_info = builder(info)
        if query_info is None:
            reasons["query_unavailable"] += 1
            continue
        try:
            matches = concrete.GetSubstructMatches(
                query_info["query"], uniquify=False, useChirality=False, maxMatches=MAX_MATCHES
            )
        except Exception:  # noqa: BLE001
            reasons["match_failed"] += 1
            continue
        matches_considered += len(matches)
        if not matches:
            continue
        for match in matches:
            result = _evaluate_match(concrete, concrete_smiles, match, info, query_info)
            if result["status"] == "assembled_but_wrong":
                wrong_diagnostics.append(result)
                reasons["assembled_but_wrong"] += 1
                continue
            if result["status"] != "ok":
                reasons[result.get("reason") or result["status"]] += 1
                continue
            signature = tuple(
                sorted((key, mol_key(mol_of(value)) or value) for key, value in result["labelGroups"].items())
            )
            sites_signature = tuple(sorted(result["siteGroups"].items()))
            if (signature, sites_signature) in seen:
                continue
            seen.add((signature, sites_signature))
            decompositions.append(result)
            if len(decompositions) >= MAX_VALID:
                break
        if decompositions:
            break
    exact = [item for item in decompositions if item["exact"]]
    if exact:
        return {
            "status": "ok",
            "reason": "ok",
            "matches": matches_considered,
            "decompositions": exact,
            "validCount": len(exact),
            "ambiguous": len(exact) > 1,
            "tier": exact[0]["tier"],
            "reasons": dict(reasons),
        }
    if wrong_diagnostics:
        stereo_only = any(item.get("exactConnectivityOnly") for item in wrong_diagnostics)
        reason = "stereo_transfer" if stereo_only else "assembled_but_wrong"
        return {
            "status": reason,
            "reason": reason,
            "matches": matches_considered,
            "decompositions": wrong_diagnostics[:1],
            "reasons": dict(reasons),
            "stereoOnly": stereo_only,
        }
    reason = reasons.most_common(1)[0][0] if reasons else "no_core_match"
    if not matches_considered:
        reason = "no_core_match"
    return {
        "status": reason,
        "reason": reason,
        "matches": matches_considered,
        "reasons": dict(reasons),
    }


# ---------------------------------------------------------------------------
# Per-side decomposition
# ---------------------------------------------------------------------------
def decompose_side(template_list: list[str], concrete_list: list[str]) -> dict:
    concrete = [s for s in (concrete_list or []) if s]
    templates = [s for s in (template_list or []) if s]
    if not concrete or not templates:
        return {"status": "empty_side", "structureValid": False, "reason": "empty_side"}
    if len(concrete) != len(templates):
        return {
            "status": "arity_mismatch",
            "structureValid": False,
            "reason": "arity_mismatch",
            "arity": [len(templates), len(concrete)],
        }
    options: list[dict[int, list[dict]]] = []
    misses: list[dict] = []
    for concrete_smiles in concrete:
        row: dict[int, list[dict]] = {}
        row_misses: dict[int, dict] = {}
        for template_index, template_smiles in enumerate(templates):
            result = decompose_molecule(template_smiles, concrete_smiles)
            if result["status"] == "fixed_ok":
                row[template_index] = [
                    {"labelGroups": {}, "siteGroups": {}, "exact": True, "tier": "fixed"}
                ]
            elif result["status"] == "ok":
                row[template_index] = [item for item in result["decompositions"] if item["exact"]]
            else:
                row_misses[template_index] = result
        if not row:
            reason = Counter(item["reason"] for item in row_misses.values()).most_common(1)
            stereo_only = bool(row_misses) and all(
                item["reason"] == "stereo_transfer" for item in row_misses.values()
            )
            return {
                "status": "unrepresentable",
                "structureValid": False,
                "connectivityRepresentable": stereo_only,
                "reason": reason[0][0] if reason else "no_candidate",
                "perPair": {str(k): v["reason"] for k, v in row_misses.items()},
            }
        options.append(row)
        if row_misses:
            misses.append({"concrete": concrete_smiles, "reasons": {
                str(k): v["reason"] for k, v in row_misses.items()
            }})
    group_sets: list[dict[str, str]] = []
    site_sets: list[dict[str, str]] = []
    assignment_count = 0
    for permutation in itertools.permutations(range(len(templates)), len(concrete)):
        if any(index not in row for index, row in zip(permutation, options)):
            continue
        assignment_count += 1
        choices = [options[index][template_index] for index, template_index in enumerate(permutation)]
        for combo in itertools.product(*choices):
            labels: dict[str, str] = {}
            sites: dict[str, str] = {}
            consistent = True
            tier = set()
            for decomposition, template_index in zip(combo, permutation):
                tier.add(decomposition.get("tier"))
                for label, value in (decomposition.get("labelGroups") or {}).items():
                    previous = labels.get(label)
                    if previous is not None and mol_key(mol_of(previous)) != mol_key(mol_of(value)):
                        consistent = False
                    labels[label] = value
                for site, value in (decomposition.get("siteGroups") or {}).items():
                    sites[f"{template_index}:{site}"] = value
            if consistent:
                group_sets.append(labels)
                site_sets.append(sites)
            if len(group_sets) >= MAX_VALID:
                break
        if len(group_sets) >= MAX_VALID:
            break
    unique_sets = {
        tuple(sorted((label, mol_key(mol_of(value)) or value) for label, value in labels.items()))
        for labels in group_sets
    }
    return {
        "status": "ok",
        "structureValid": True,
        "timesConsistent": len(group_sets),
        "assignments": assignment_count,
        "uniqueGroupSets": len(unique_sets),
        "ambiguous": len(unique_sets) > 1,
        "tier": sorted(
            str(item)
            for item in {
                decomposition.get("tier")
                for row in options
                for decomposition_list in row.values()
                for decomposition in decomposition_list
            }
            if item
        ),
        "labelGroups": group_sets[0] if group_sets else None,
        "siteGroups": site_sets[0] if site_sets else None,
        "unmatchedPairs": misses,
    }


# ---------------------------------------------------------------------------
# Binding (R11): would an agent that writes a bare fragment get the right molecule?
# ---------------------------------------------------------------------------
def _binding_profile(template_smiles: str, site_groups: dict[str, str], concrete_key: str) -> dict:
    info = template_sites(template_smiles)
    if info["status"] != "ok":
        return {"status": "template_unusable"}
    sites = info["sites"]
    groups: dict[int, str] = {int(key): value for key, value in site_groups.items()}
    if sorted(groups) != sorted(site["index"] for site in sites) or any(
        value == "[H]" for value in groups.values()
    ):
        return {"status": "not_applicable"}
    bare: dict[int, dict] = {}
    for index, value in groups.items():
        fragment = mol_of(value)
        if fragment is None:
            return {"status": "fragment_unparseable"}
        markers = [atom for atom in fragment.GetAtoms() if is_dummy(atom)]
        if len(markers) == 1:
            fragment = Chem.RWMol(fragment)
            fragment.RemoveAtom(markers[0].GetIdx())
            fragment = fragment.GetMol()
        try:
            Chem.SanitizeMol(fragment, catchErrors=True)
        except Exception:  # noqa: BLE001
            pass
        bare[index] = {"smiles": Chem.MolToSmiles(fragment), "mol": fragment}
    if any(item["mol"] is None for item in bare.values()):
        return {"status": "fragment_unparseable"}
    # naive: attach at atom 0 of the canonical SMILES
    naive_groups = {index: {"smiles": item["smiles"], "attachAtom": 0} for index, item in bare.items()}
    naive = assemble_sites(template_smiles, naive_groups)
    # semantic uniqueness: does any single attachment atom change the assembled structure?
    variants: set[str] = set()
    per_site_variants: dict[int, set[str]] = {}
    for index, item in bare.items():
        atom_count = item["mol"].GetNumAtoms()
        site_variants: set[str] = set()
        for attach in range(min(atom_count, MAX_BINDING_ATOMS)):
            trial = dict(naive_groups)
            trial[index] = {"smiles": item["smiles"], "attachAtom": attach}
            assembled = assemble_sites(template_smiles, trial)
            if assembled:
                site_variants.add(assembled)
                variants.add(assembled)
        per_site_variants[index] = site_variants
    unique = len(variants) == 1
    return {
        "status": "ok",
        "naive": naive,
        "naiveCorrect": naive == concrete_key,
        "unique": unique,
        "variantCount": len(variants),
        "needsBinding": not unique,
        "perSiteVariantCounts": {str(k): len(v) for k, v in per_site_variants.items()},
    }


# ---------------------------------------------------------------------------
# Per-reaction audit
# ---------------------------------------------------------------------------
def audit_reaction(template: dict, reaction: dict, stratum: str) -> dict:
    template_reactants = [s for s in (template.get("reactants") or []) if isinstance(s, str)]
    template_products = [s for s in (template.get("products") or []) if isinstance(s, str)]
    gold_reactants = [s for s in (reaction.get("reactants") or []) if isinstance(s, str)]
    gold_products = [s for s in (reaction.get("products") or []) if isinstance(s, str)]
    out: dict = {"stratum": stratum}
    gold = gold_reactants + gold_products
    out["goldDummy"] = any(
        mol is not None and any(is_dummy(atom) for atom in mol.GetAtoms())
        for mol in (mol_of(smiles) for smiles in gold)
    )
    for side, template_list, gold_list in (
        ("reactants", template_reactants, gold_reactants),
        ("products", template_products, gold_products),
    ):
        block = decompose_side(template_list, gold_list)
        out[side] = {
            key: block.get(key)
            for key in (
                "status", "reason", "structureValid", "ambiguous", "uniqueGroupSets",
                "timesConsistent", "assignments", "tier", "unmatchedPairs",
                "connectivityRepresentable",
            )
            if key in block
        }
        out[f"{side}Groups"] = block.get("labelGroups")
        out[f"{side}Sites"] = block.get("siteGroups")
    out["bothSidesRepresentable"] = bool(
        out["reactants"].get("structureValid") and out["products"].get("structureValid")
    )
    # R10: re-assemble each side from the reported exact site groups and compare to the concrete
    # side (self-consistency of the reported decomposition; any failure is a bookkeeping bug).
    r10: dict = {"sides": {}}
    for side, template_list, gold_list in (
        ("reactants", template_reactants, gold_reactants),
        ("products", template_products, gold_products),
    ):
        sites = out[f"{side}Sites"] or {}
        if not out[side].get("structureValid") or not sites:
            continue
        rebuilt: list[str | None] = []
        for template_index, template_smiles in enumerate(template_list):
            group = {
                int(key.split(":")[1]): value
                for key, value in sites.items()
                if key.split(":")[0] == str(template_index)
            }
            template_mol = mol_of(template_smiles)
            if not group and template_mol is not None and not any(
                is_dummy(atom) for atom in template_mol.GetAtoms()
            ):
                rebuilt.append(mol_key(template_mol))
                continue
            rebuilt.append(assemble_sites(template_smiles, group))
        target = sorted(mol_key(mol_of(smiles)) or "" for smiles in gold_list)
        exact = all(item is not None for item in rebuilt) and sorted(rebuilt) == target
        r10["sides"][side] = {"exact": exact, "rebuilt": rebuilt, "target": target}
    if r10["sides"]:
        r10["exact"] = all(item["exact"] for item in r10["sides"].values())
        out["r10"] = r10
    # R11: bare-fragment binding profile on the product side
    if out["productsSites"] and out["products"].get("structureValid"):
        template_index, _ = next(iter(out["productsSites"])).split(":")
        if template_index == "0":
            concrete = gold_products[0]
            profile = _binding_profile(
                template_products[0],
                {
                    key.split(":")[1]: value
                    for key, value in out["productsSites"].items()
                    if key.split(":")[0] == "0"
                },
                mol_key(mol_of(concrete)),
            )
            out["r11"] = profile
    # R12: reactant-derived label groups assembled onto the product side
    transfer: dict = {"status": "skipped"}
    if out["bothSidesRepresentable"]:
        labels = out["reactantsGroups"] or {}
        needed: list[str] = []
        for smiles in template_products:
            info = template_sites(smiles)
            if info["status"] == "ok":
                needed.extend(site["label"] for site in info["sites"])
        missing = sorted({label for label in needed if label not in labels})
        if missing:
            transfer = {"status": "label_missing", "missing": missing}
        else:
            assembled = []
            usable = True
            for smiles in template_products:
                info = template_sites(smiles)
                if info["status"] != "ok":
                    usable = False
                    break
                site_groups = {}
                for site in info["sites"]:
                    value = labels.get(site["label"])
                    if value is None and site["label"].lower().startswith("r"):
                        value = labels.get(site["label"][1:])
                    if value is None:
                        usable = False
                        break
                    site_groups[site["index"]] = value
                if not usable:
                    break
                assembled.append(assemble_sites(smiles, site_groups))
            if not usable or any(item is None for item in assembled):
                transfer = {"status": "assembly_failed"}
            else:
                target = sorted(mol_key(mol_of(s)) or "" for s in gold_products)
                transfer = {
                    "status": "ok",
                    "exact": sorted(assembled) == target,
                }
    out["transfer"] = transfer
    return out


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------
def _load_split() -> dict[str, str]:
    path = DATASETS / "SPLITS_RECON_V016.json"
    if not path.exists():
        return {}
    payload = read_json(path)
    mapping: dict[str, str] = {}
    for split in ("dev", "test"):
        for figure in payload.get(split, {}).get("figureKeys") or []:
            mapping[figure] = split
    return mapping


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--split", default="all", choices=["all", "dev", "test"])
    parser.add_argument("--out", default="")
    args = parser.parse_args(argv)
    gts = read_json(DATA / "derived" / "GT_RECON.json")["figures"]

    split_of = _load_split()
    totals: dict[str, Counter] = defaultdict(Counter)
    strata: dict[tuple[str, str], Counter] = defaultdict(Counter)
    taxonomy: Counter = Counter()
    taxonomy_by_split: dict[str, Counter] = defaultdict(Counter)
    examples: list[dict] = []
    figures: dict[str, dict] = {}
    for figure, entry in sorted(gts.items()):
        split = split_of.get(figure, "unsplit")
        if args.split != "all" and split != args.split:
            continue
        template = entry.get("reactionTemplate") or {}
        stratum = template_stratum(template)
        counts = Counter()
        for label, reaction in sorted((entry.get("detailedReactions") or {}).items()):
            if args.limit and totals[split]["examples"] >= args.limit:
                break
            result = audit_reaction(template, reaction, stratum)
            totals[split]["examples"] += 1
            totals["all"]["examples"] += 1
            counts["examples"] += 1
            strata[(split, stratum)]["examples"] += 1
            if result["goldDummy"]:
                totals[split]["goldUnresolved"] += 1
                totals["all"]["goldUnresolved"] += 1
                strata[(split, stratum)]["goldUnresolved"] += 1
                taxonomy["gold_unresolved"] += 1
                taxonomy_by_split[split]["gold_unresolved"] += 1
                continue
            for side in ("reactants", "products"):
                block = result[side]
                if block.get("structureValid"):
                    totals[split][f"{side}_representable"] += 1
                    totals["all"][f"{side}_representable"] += 1
                    strata[(split, stratum)][f"{side}_representable"] += 1
                    totals[split][f"{side}_connectivity_representable"] += 1
                    totals["all"][f"{side}_connectivity_representable"] += 1
                    strata[(split, stratum)][f"{side}_connectivity_representable"] += 1
                    if block.get("ambiguous"):
                        totals[split][f"{side}_ambiguous"] += 1
                        strata[(split, stratum)][f"{side}_ambiguous"] += 1
                else:
                    if block.get("connectivityRepresentable"):
                        totals[split][f"{side}_connectivity_representable"] += 1
                        totals["all"][f"{side}_connectivity_representable"] += 1
                        strata[(split, stratum)][f"{side}_connectivity_representable"] += 1
                    reason = block.get("reason") or "unknown"
                    taxonomy[f"{side}:{reason}"] += 1
                    taxonomy_by_split[split][f"{side}:{reason}"] += 1
            if result["bothSidesRepresentable"]:
                totals[split]["bothSidesRepresentable"] += 1
                totals["all"]["bothSidesRepresentable"] += 1
                strata[(split, stratum)]["bothSidesRepresentable"] += 1
            r10 = result.get("r10") or {}
            if r10:
                totals[split]["r10_attempted"] += 1
                totals[split]["r10_exact"] += int(bool(r10.get("exact")))
                totals["all"]["r10_attempted"] += 1
                totals["all"]["r10_exact"] += int(bool(r10.get("exact")))
                strata[(split, stratum)]["r10_attempted"] += 1
                strata[(split, stratum)]["r10_exact"] += int(bool(r10.get("exact")))
            r11 = result.get("r11") or {}
            if r11.get("status") == "ok":
                totals[split]["r11_attempted"] += 1
                totals[split]["r11_naive_correct"] += int(bool(r11.get("naiveCorrect")))
                totals[split]["r11_unique"] += int(bool(r11.get("unique")))
                totals["all"]["r11_attempted"] += 1
                totals["all"]["r11_naive_correct"] += int(bool(r11.get("naiveCorrect")))
                totals["all"]["r11_unique"] += int(bool(r11.get("unique")))
                strata[(split, stratum)]["r11_attempted"] += 1
                strata[(split, stratum)]["r11_naive_correct"] += int(bool(r11.get("naiveCorrect")))
                strata[(split, stratum)]["r11_unique"] += int(bool(r11.get("unique")))
                if r11.get("unique") and not r11.get("naiveCorrect"):
                    taxonomy["r11_unique_but_naive_wrong"] += 1
            transfer = result["transfer"]
            totals[split][f"transfer_{transfer.get('status')}"] += 1
            totals["all"][f"transfer_{transfer.get('status')}"] += 1
            strata[(split, stratum)][f"transfer_{transfer.get('status')}"] += 1
            if transfer.get("status") == "ok":
                totals[split]["transfer_exact"] += int(bool(transfer.get("exact")))
                totals["all"]["transfer_exact"] += int(bool(transfer.get("exact")))
                strata[(split, stratum)]["transfer_exact"] += int(bool(transfer.get("exact")))
            if len(examples) < 4000:
                examples.append(
                    {
                        "figure": figure,
                        "split": split,
                        "example": label,
                        "stratum": stratum,
                        "reactants": result["reactants"].get("status"),
                        "products": result["products"].get("status"),
                        "reactantsReason": result["reactants"].get("reason"),
                        "productsReason": result["products"].get("reason"),
                        "tier": (result["products"].get("tier") or [None])[0],
                        "r10": (result.get("r10") or {}).get("exact"),
                        "r11": {
                            "status": (result.get("r11") or {}).get("status"),
                            "naiveCorrect": (result.get("r11") or {}).get("naiveCorrect"),
                            "unique": (result.get("r11") or {}).get("unique"),
                        },
                        "transfer": transfer.get("status"),
                        "transferExact": transfer.get("exact"),
                    }
                )
        figures[figure] = {"split": split, "stratum": stratum, **dict(counts)}
        if args.limit and totals[split]["examples"] >= args.limit:
            break

    def rate(counter: Counter, numerator: str, denominator: str) -> float | None:
        total = counter[denominator]
        return round(counter[numerator] / total, 4) if total else None

    def block(counter: Counter) -> dict:
        return {
            "examples": counter["examples"],
            "goldUnresolved": counter["goldUnresolved"],
            "goldUnresolvedRate": rate(counter, "goldUnresolved", "examples"),
            "reactantsRepresentable": rate(counter, "reactants_representable", "examples"),
            "productsRepresentable": rate(counter, "products_representable", "examples"),
            "productsConnectivityRepresentable": rate(
                counter, "products_connectivity_representable", "examples"
            ),
            "reactantsConnectivityRepresentable": rate(
                counter, "reactants_connectivity_representable", "examples"
            ),
            "bothSidesRepresentable": rate(counter, "bothSidesRepresentable", "examples"),
            "reactantsAmbiguous": rate(counter, "reactants_ambiguous", "examples"),
            "productsAmbiguous": rate(counter, "products_ambiguous", "examples"),
            "r10Exact": rate(counter, "r10_exact", "r10_attempted"),
            "r11NaiveCorrect": rate(counter, "r11_naive_correct", "r11_attempted"),
            "r11Unique": rate(counter, "r11_unique", "r11_attempted"),
            "r11NeedsBinding": (
                round(1 - counter["r11_unique"] / counter["r11_attempted"], 4)
                if counter["r11_attempted"]
                else None
            ),
            "transferExactOfRepresentable": rate(
                counter, "transfer_exact", "bothSidesRepresentable"
            ),
            "transferExactOfExamples": rate(counter, "transfer_exact", "examples"),
            "transferStatus": {
                key: value
                for key, value in counter.items()
                if key.startswith("transfer_") and not key.startswith("transfer_exact")
            },
        }

    strata_report: dict[str, dict] = {}
    for (split, stratum), counter in sorted(strata.items()):
        strata_report.setdefault(stratum, {})[split] = block(counter)
    report = {
        "schema": "chemex.v016.reconstruction-oracle/2",
        "generatedAt": utc_now(),
        "dataset": "OpenChemIE r_group_resolution_data: 78 figures / 1007 annotated reactions",
        "splitRule": (
            "benchmark/datasets/v016/SPLITS_RECON_V016.json: 60 dev figures (algorithm revision) / "
            "18 held-out figures; held-out instances were never inspected during revision"
        ),
        "method": (
            "exhaustive attachment-graph decomposition.  Every core match (two matching tiers) is "
            "enumerated; only a decomposition that reassembles the concrete molecule exactly is "
            "kept; the reported rates are therefore the deterministic ceiling given correct "
            "attachment sites, not the accuracy of one greedy implementation."
        ),
        "metricDefinitions": {
            "representable": "there exists a core match whose one-bond substituents reassemble the molecule exactly",
            "R10": "site-keyed assembly reproduces the cut concrete structure (pure tool check)",
            "R11": "bare-fragment binding: naive atom-0 accuracy, semantic uniqueness, and the share of instances where binding is genuinely needed",
            "R12": "reactant-derived label substituents assembled onto the product template",
            "R13": "roundtrip consistency (decompose -> assemble -> compare)",
        },
        "config": {"maxMatches": MAX_MATCHES, "maxValid": MAX_VALID},
        "totals": {split: dict(counter) for split, counter in totals.items()},
        "blocks": {"all": block(totals["all"]), "dev": block(totals["dev"]), "test": block(totals["test"])},
        "taxonomy": dict(taxonomy.most_common()),
        "taxonomyBySplit": {split: dict(counter.most_common()) for split, counter in taxonomy_by_split.items()},
        "strata": strata_report,
        "perFigure": figures,
        "examples": examples,
    }
    REPORTS.mkdir(parents=True, exist_ok=True)
    out = Path(args.out) if args.out else REPORTS / "RECONSTRUCTION_ORACLE_REPORT.json"
    write_json(out, report)
    taxonomy_path = REPORTS / "RECONSTRUCTION_ERROR_TAXONOMY.jsonl"
    with taxonomy_path.open("w", encoding="utf-8") as handle:
        for entry in examples:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    print(json.dumps({split: report["blocks"][split] for split in ("all", "dev", "test")}, indent=2))
    for stratum, splits in sorted(strata_report.items()):
        for split in ("dev", "test"):
            if split in splits:
                row = splits[split]
                print(
                    f"  {stratum:16s} {split:4s} n={row['examples']:4d} "
                    f"prod={row['productsRepresentable']} react={row['reactantsRepresentable']} "
                    f"both={row['bothSidesRepresentable']} R10={row['r10Exact']} "
                    f"R11naive={row['r11NaiveCorrect']} R11uniq={row['r11Unique']} "
                    f"R12={row['transferExactOfRepresentable']}"
                )
    print("taxonomy:", dict(taxonomy.most_common(14)))
    print("wrote", out, "and", taxonomy_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
