"""rgroup -- R-group expansion and honest retrosynthesis helpers (RDKit).

What this tool does, precisely:

* `expand` replaces dummy atoms (`[*:1]`, `[1*]`, `[*]`) in a template with the
  supplied group SMILES.  Substitution is done with explicit atom-index graph
  manipulation (`Chem.RWMol`), not `Chem.ReplaceSubstructs`, so the attachment
  point is unambiguous: the group is joined through its atom 0, unless the
  group itself contains a dummy atom, in which case that dummy is the marker.
* `reverse-assemble` only considers *acyclic single bonds* of the product that
  are not part of a ring.  Cutting such a bond (and capping the two ends with
  hydrogens) gives two candidate reactants.  There is no atom mapping, so
  ring-forming reactions - the [3+2] nitrone/alkene case - cannot be recovered:
  the tool returns no candidates and says so instead of guessing.
* `reverse-rgroup` matches the template core against the product and reports
  which R labels the product implies (including "H" for unsubstituted
  positions).
* `detect-dummies` lists the dummy atoms of a structure.

CLI:
    python rgroup.py detect-dummies --smiles "[*:1]C(=O)O[*:2]" --json
    python rgroup.py expand --template "[*:1]C(=O)N[*:2]" --rgroups '{"R1":"CC","R2":"OCC"}' --json
    python rgroup.py reverse-assemble --product "CCOC(C)=O" --core "CC(=O)O" --reagent "CCO" --json
"""

from __future__ import annotations

import json
from typing import Any

from rdkit import Chem, RDLogger

from _common import ChemDataError, main, parse_argv, sorted_unique

import attachment as _attachment

RDLogger.DisableLog("rdApp.*")

TOOL = "rgroup"

SUBCOMMANDS = (
    "expand",
    "reverse-assemble",
    "reverse-rgroup",
    "detect-dummies",
    "assemble-sites",
    "bind",
    "decompose",
    "transfer",
    "roundtrip",
    "attachment-graph",
)

METHOD_EXPAND = "explicit-graph-substitution"
METHOD_REVERSE = "acyclic-single-bond-cleavage"
METHOD_REVERSE_RGROUP = "template-core-substructure-match"

_REVERSE_LIMITATIONS = [
    "only acyclic single bonds are considered; ring bonds are never cut",
    "no atom mapping is available, so bond-order/oxidation changes are not modelled",
    "ring-forming reactions such as the [3+2] nitrone/alkene cycloaddition cannot be "
    "reverse-assembled; the formed bonds are ring bonds and are invisible to this method",
    "reagents such as catalysts, additives and solvents are not inferred",
]


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------
def _mol(smiles: str, *, what: str = "SMILES") -> Chem.Mol:
    text = (smiles or "").strip()
    if not text:
        raise ChemDataError("invalid_smiles", f"empty {what}", hint="pass a non-empty SMILES")
    try:
        mol = Chem.MolFromSmiles(text)
    except Exception as exc:  # noqa: BLE001
        raise ChemDataError(
            "invalid_smiles",
            f"RDKit raised while parsing {what} {text!r}: {exc}",
            hint="check valence, ring closures and element symbols",
        ) from exc
    if mol is None or mol.GetNumAtoms() == 0:
        raise ChemDataError(
            "invalid_smiles",
            f"RDKit cannot parse {what} {text!r}",
            hint="check valence, ring closures and element symbols",
        )
    return mol


def _canonical(mol: Chem.Mol) -> str:
    return Chem.MolToSmiles(Chem.Mol(mol))


def _dummy_label(atom: Chem.Atom) -> str:
    map_number = atom.GetAtomMapNum()
    if map_number > 0:
        return f"R{map_number}"
    isotope = atom.GetIsotope()
    if isotope > 0:
        return f"R{isotope}"
    return "R"


def _dummy_is_marker(atom: Chem.Atom) -> bool:
    return atom.GetAtomicNum() == 0


def _reaction(template: str) -> tuple[list[Chem.Mol], list[Chem.Mol], list[Chem.Mol], str]:
    text = (template or "").strip()
    if text.count(">") != 2:
        raise ChemDataError(
            "invalid_smiles",
            f"reaction template must contain exactly two '>' separators: {text!r}",
            hint="formats: 'reactants>>products' or 'reactants>agents>products'",
        )
    if ">" not in text:
        raise ChemDataError(
            "invalid_smiles",
            "not a reaction template",
            hint="expected 'reactants>agents>products'",
        )
    try:
        from rdkit.Chem import rdChemReactions  # noqa: PLC0415

        rxn = rdChemReactions.ReactionFromSmarts(text, useSmiles=True)
    except Exception as exc:  # noqa: BLE001
        raise ChemDataError(
            "invalid_smiles",
            f"RDKit cannot parse the reaction template {text!r}: {exc}",
            hint="each side is a dot-separated list of valid SMILES",
        ) from exc
    if rxn is None:
        raise ChemDataError(
            "invalid_smiles",
            f"RDKit cannot parse the reaction template {text!r}",
            hint="each side is a dot-separated list of valid SMILES",
        )
    reactants = [
        Chem.Mol(rxn.GetReactantTemplate(i)) for i in range(rxn.GetNumReactantTemplates())
    ]
    agents = [Chem.Mol(rxn.GetAgentTemplate(i)) for i in range(rxn.GetNumAgentTemplates())]
    products = [
        Chem.Mol(rxn.GetProductTemplate(i)) for i in range(rxn.GetNumProductTemplates())
    ]
    return reactants, agents, products, text


# ---------------------------------------------------------------------------
# Dummy detection
# ---------------------------------------------------------------------------
def detect_dummies(smiles: str) -> dict[str, Any]:
    mol = _mol(smiles)
    dummies: list[dict[str, Any]] = []
    for atom in mol.GetAtoms():
        if not _dummy_is_marker(atom):
            continue
        neighbors = list(atom.GetNeighbors())
        entry: dict[str, Any] = {
            "index": atom.GetIdx(),
            "label": _dummy_label(atom),
            "mapNumber": atom.GetAtomMapNum() or None,
            "isotope": atom.GetIsotope() or None,
            "neighborCount": len(neighbors),
            "neighborIndices": [neighbor.GetIdx() for neighbor in neighbors],
            "neighborSymbols": [neighbor.GetSymbol() for neighbor in neighbors],
        }
        if len(neighbors) > 0:
            bond = mol.GetBondBetweenAtoms(atom.GetIdx(), neighbors[0].GetIdx())
            entry["bondType"] = str(bond.GetBondType()) if bond is not None else None
        dummies.append(entry)
    warnings: list[str] = []
    labels = [entry["label"] for entry in dummies]
    duplicates = sorted({label for label in labels if labels.count(label) > 1})
    if duplicates:
        warnings.append("duplicate_rgroup_labels")
    if any(entry["neighborCount"] != 1 for entry in dummies):
        warnings.append("dummy_without_single_attachment")
    return {
        "input": smiles,
        "dummies": dummies,
        "dummyCount": len(dummies),
        "labels": sorted_unique(labels),
        "duplicateLabels": duplicates,
        "warnings": sorted_unique(warnings),
    }


# ---------------------------------------------------------------------------
# R-group expansion (explicit graph substitution)
# ---------------------------------------------------------------------------
def _group_attachment(group: Chem.Mol, label: str) -> tuple[int, bool]:
    """Return (attachment atom index, had_marker_dummy) for a group SMILES."""
    marker_atoms = [atom.GetIdx() for atom in group.GetAtoms() if _dummy_is_marker(atom)]
    if marker_atoms:
        if len(marker_atoms) != 1:
            raise ChemDataError(
                "cannot_map",
                f"R group {label} must contain at most one attachment dummy, found {len(marker_atoms)}",
                hint="write one of 'CC', '[*]CC' or '[*:1]CC'; the dummy marks the attachment atom",
            )
        marker = group.GetAtomWithIdx(marker_atoms[0])
        neighbors = list(marker.GetNeighbors())
        if len(neighbors) != 1:
            raise ChemDataError(
                "cannot_map",
                f"R group {label} dummy must have exactly one neighbour",
                hint="the attachment dummy must be terminal, e.g. '[*]CC'",
            )
        return neighbors[0].GetIdx(), True
    return 0, False


def _assign_group(
    mol: Chem.Mol,
    dummy_index: int,
    group_smiles: str,
    label: str,
) -> tuple[Chem.Mol, tuple[int, int], int]:
    """Combine mol with one group and return (combined mol, new bond, n dummies added)."""
    dummy_atom = mol.GetAtomWithIdx(dummy_index)
    neighbors = list(dummy_atom.GetNeighbors())
    if len(neighbors) != 1:
        raise ChemDataError(
            "cannot_map",
            f"dummy atom {dummy_index} ({label}) has {len(neighbors)} bonds; exactly one attachment "
            "bond is required",
            hint="linker dummies (R-R) and isolated dummies cannot be expanded by this tool",
        )
    group = _mol(group_smiles, what=f"R group {label}")
    attachment, _ = _group_attachment(group, label)
    offset = mol.GetNumAtoms()
    combined = Chem.CombineMols(mol, group)
    return combined, (neighbors[0].GetIdx(), offset + attachment), len(
        [atom for atom in group.GetAtoms() if _dummy_is_marker(atom)]
    )


def _expand_molecule(mol: Chem.Mol, groups: dict[str, str], *, side: str, index: int) -> dict[str, Any]:
    dummies = [atom for atom in mol.GetAtoms() if _dummy_is_marker(atom)]
    if not dummies:
        canonical = _canonical(mol)
        return {
            "side": side,
            "index": index,
            "input": canonical,
            "smiles": canonical,
            "canonicalSmiles": canonical,
            "valid": True,
            "atomCount": mol.GetNumAtoms(),
            "dummiesReplaced": 0,
            "problem": None,
        }
    combined = Chem.Mol(mol)
    bonds_to_add: list[tuple[int, int]] = []
    labels_used: list[str] = []
    marker_dummies = 0
    for dummy in dummies:
        label = _dummy_label(dummy)
        labels_used.append(label)
        group_smiles = groups.get(label)
        if group_smiles is None:
            raise ChemDataError(
                "cannot_map",
                f"missing R group for label {label} in the {side} template #{index}",
                hint="required labels: " + ", ".join(sorted(set(_dummy_label(a) for a in dummies))),
            )
        combined, bond, added_markers = _assign_group(combined, dummy.GetIdx(), group_smiles, label)
        bonds_to_add.append(bond)
        marker_dummies += added_markers
    rw = Chem.RWMol(combined)
    for begin, end in bonds_to_add:
        rw.AddBond(begin, end, Chem.BondType.SINGLE)
    removable = sorted(
        (atom.GetIdx() for atom in rw.GetAtoms() if _dummy_is_marker(atom)), reverse=True
    )
    for atom_index in removable:
        rw.RemoveAtom(atom_index)
    expanded = rw.GetMol()
    problem: str | None = None
    canonical: str | None = None
    atom_count: int | None = expanded.GetNumAtoms()
    try:
        Chem.SanitizeMol(expanded)
        canonical = _canonical(expanded)
    except Exception as exc:  # noqa: BLE001 - reported per product, never hidden
        problem = f"sanitization failed: {exc}"
        atom_count = expanded.GetNumAtoms()
    return {
        "side": side,
        "index": index,
        "input": _canonical(mol),
        "smiles": canonical,
        "canonicalSmiles": canonical,
        "valid": canonical is not None,
        "atomCount": atom_count,
        "dummiesReplaced": len(dummies),
        "markerDummiesRemoved": marker_dummies,
        "labelsUsed": sorted_unique(labels_used),
        "problem": problem,
    }


def _reaction_smiles_from_expanded(
    reactants: list[dict[str, Any]], agents: list[dict[str, Any]], products: list[dict[str, Any]]
) -> str | None:
    if not all(item["canonicalSmiles"] for item in reactants + agents + products):
        return None
    return ">".join(
        ".".join(item["canonicalSmiles"] for item in side)  # type: ignore[misc]
        for side in (reactants, agents, products)
    )


def expand(template: str, rgroups: dict[str, str]) -> dict[str, Any]:
    text = (template or "").strip()
    if not text:
        raise ChemDataError(
            "invalid_smiles",
            "empty template",
            hint="pass a product SMILES or a reaction SMILES with dummy atoms, e.g. '[*:1]C(=O)N[*:2]'",
        )
    if not isinstance(rgroups, dict):
        raise ChemDataError("missing_input", "rgroups must be a JSON object", hint='e.g. {"R1":"CC","R2":"OC"}')
    for label, group in rgroups.items():
        if not isinstance(label, str) or not isinstance(group, str):
            raise ChemDataError(
                "missing_input",
                "rgroups must map label strings to SMILES strings",
                hint='e.g. {"R1":"CC"}',
            )
    labels_available = set(rgroups)
    warnings: list[str] = []
    if ">" in text:
        reactants, agents, products, _ = _reaction(text)
        mode = "reaction"
    else:
        reactants, agents, products = [], [], [_mol(text, what="template SMILES")]
        mode = "product"
    expanded_reactants = [
        _expand_molecule(mol, rgroups, side="reactant", index=index)
        for index, mol in enumerate(reactants)
    ]
    expanded_agents = [
        _expand_molecule(mol, rgroups, side="agent", index=index) for index, mol in enumerate(agents)
    ]
    expanded_products = [
        _expand_molecule(mol, rgroups, side="product", index=index)
        for index, mol in enumerate(products)
    ]
    used_labels: set[str] = set()
    for side in (expanded_reactants, expanded_agents, expanded_products):
        for item in side:
            used_labels.update(item.get("labelsUsed", []))
    unused = sorted(labels_available - used_labels)
    if unused:
        warnings.append("unused_rgroups:" + ",".join(unused))
    if not used_labels and labels_available:
        warnings.append("template_has_no_dummies")
    # Legacy honesty: this label-keyed expand() attaches a bare fragment through atom 0,
    # which is a convention, not a chemical inference (~22% correct on the dev corpus).
    bare = []
    for label, group in sorted(rgroups.items()):
        try:
            group_mol = _mol(group)
        except ChemDataError:
            continue
        if not any(atom.GetAtomicNum() == 0 for atom in group_mol.GetAtoms()):
            bare.append(label)
    if bare:
        warnings.append(
            "legacy_bare_fragment_atom0:" + ",".join(bare)
            + " (pass a dummy-marked fragment such as '[*]CC' or use assemble-sites/bind "
              "for a chemically resolved attachment atom)"
        )
    problems = [
        {"side": item["side"], "index": item["index"], "message": item["problem"]}
        for side in (expanded_reactants, expanded_agents, expanded_products)
        for item in side
        if item["problem"]
    ]
    reaction_smiles = (
        _reaction_smiles_from_expanded(expanded_reactants, expanded_agents, expanded_products)
        if mode == "reaction"
        else None
    )
    data: dict[str, Any] = {
        "template": template,
        "mode": mode,
        "rgroups": dict(sorted(rgroups.items())),
        "method": METHOD_EXPAND,
        "reactants": expanded_reactants,
        "agents": expanded_agents,
        "products": expanded_products,
        "reactionSmiles": reaction_smiles,
        "productSmiles": (
            expanded_products[0]["canonicalSmiles"] if mode == "product" and expanded_products else None
        ),
        "valid": not problems,
        "problems": problems,
        "warnings": sorted_unique(warnings),
    }
    return data


# ---------------------------------------------------------------------------
# Reverse assembly by acyclic bond cleavage
# ---------------------------------------------------------------------------
def _needs_hydroxyl_cap(mol: Chem.Mol, atom_index: int) -> bool:
    """True when a cut carbonyl carbon must be capped with OH (acid), not H.

    Hydrolysis-style disconnection: an acyl carbon that kept no single-bonded
    oxygen gets an -OH cap, so an ester/amide yields a carboxylic acid plus the
    alcohol/amine instead of an aldehyde.  Other cut atoms are capped with H.
    """
    atom = mol.GetAtomWithIdx(atom_index)
    if atom.GetSymbol() != "C" or atom.GetIsAromatic():
        return False
    has_carbonyl = False
    single_oxygen = 0
    for bond in atom.GetBonds():
        other = bond.GetOtherAtom(atom)
        if other.GetSymbol() != "O":
            continue
        if bond.GetBondType() == Chem.BondType.DOUBLE:
            has_carbonyl = True
        elif bond.GetBondType() == Chem.BondType.SINGLE:
            single_oxygen += 1
    return has_carbonyl and single_oxygen == 0


def _cleave(mol: Chem.Mol, begin: int, end: int) -> dict[str, Any]:
    """Cut one acyclic single bond and cap both ends.

    Capping is chemistry-aware: a cut carbonyl carbon receives an -OH cap
    (hydrolysis-style disconnection, giving a carboxylic acid), every other cut
    atom receives an H cap.  Returns fragment SMILES, per-side capping labels
    and whether a hydroxyl was added.
    """
    rw = Chem.RWMol(mol)
    rw.RemoveBond(begin, end)
    capping: dict[str, str] = {}
    hydroxyl_added = False
    for atom_index in (begin, end):
        if _needs_hydroxyl_cap(rw, atom_index):
            oxygen_index = rw.AddAtom(Chem.Atom(8))
            rw.AddBond(atom_index, oxygen_index, Chem.BondType.SINGLE)
            capping["begin" if atom_index == begin else "end"] = "OH"
            hydroxyl_added = True
        else:
            hydrogen_index = rw.AddAtom(Chem.Atom(1))
            rw.AddBond(atom_index, hydrogen_index, Chem.BondType.SINGLE)
            capping["begin" if atom_index == begin else "end"] = "H"
    working = rw.GetMol()
    Chem.SanitizeMol(working)
    fragments = Chem.GetMolFrags(working, asMols=True, sanitizeFrags=False)
    if len(fragments) != 2:
        raise ChemDataError(
            "cannot_map",
            "bond cleavage did not yield exactly two fragments",
            hint="the bond still belongs to a ring; this tool does not cut ring bonds",
        )
    smiles = []
    for fragment in fragments:
        Chem.SanitizeMol(fragment)
        smiles.append(Chem.MolToSmiles(Chem.RemoveHs(fragment)))
    return {
        "fragments": tuple(sorted(smiles)),
        "capping": capping,
        "hydroxylAdded": hydroxyl_added,
    }


def _float(value: float) -> float:
    return round(float(value), 4)


def reverse_assemble(product: str, core: str | None = None, reagent: str | None = None) -> dict[str, Any]:
    product_mol = _mol(product, what="product SMILES")
    core_mol = _mol(core, what="core SMILES") if core else None
    reagent_mol = _mol(reagent, what="reagent SMILES") if reagent else None
    reagent_canonical = _canonical(reagent_mol) if reagent_mol is not None else None
    if core_mol is not None:
        core_matches = product_mol.GetSubstructMatches(core_mol, useChirality=False)
        if not core_matches:
            raise ChemDataError(
                "cannot_map",
                f"core {Chem.MolToSmiles(core_mol)!r} is not a substructure of the product",
                hint="pick a core that survives the reaction unchanged, or omit --core",
            )
    warnings: list[str] = []
    candidate_map: dict[tuple[str, str], dict[str, Any]] = {}
    considered = 0
    skipped = 0
    for bond in product_mol.GetBonds():
        if bond.IsInRing() or bond.GetBondType() != Chem.BondType.SINGLE:
            continue
        considered += 1
        begin, end = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        try:
            cleaved = _cleave(product_mol, begin, end)
        except Exception:  # noqa: BLE001 - unbreakable/aromatic fragments are skipped honestly
            skipped += 1
            continue
        frag_a, frag_b = cleaved["fragments"]
        order = (frag_a, frag_b)
        reagent_match = "none"
        reagent_fragment: str | None = None
        if reagent_mol is not None:
            if reagent_canonical in order:
                reagent_match = "exact"
                reagent_fragment = reagent_canonical
            else:
                for fragment in order:
                    try:
                        fragment_mol = Chem.MolFromSmiles(fragment)
                    except Exception:  # noqa: BLE001
                        fragment_mol = None
                    if fragment_mol is not None and fragment_mol.HasSubstructMatch(reagent_mol):
                        reagent_match = "substructure"
                        reagent_fragment = fragment
                        break
        core_retained: bool | None = None
        if core_mol is not None:
            retained = []
            for fragment in order:
                fragment_mol = Chem.MolFromSmiles(fragment)
                retained.append(
                    bool(fragment_mol is not None and fragment_mol.HasSubstructMatch(core_mol))
                )
            core_retained = any(retained)
        if reagent_mol is not None:
            if reagent_match == "exact":
                confidence = 0.9 if (core_retained is None or core_retained) else 0.6
            elif reagent_match == "substructure":
                confidence = 0.45
            else:
                continue
        else:
            warnings.append("no_reagent_supplied")
            if core_mol is None:
                confidence = 0.35
            elif core_retained:
                confidence = 0.4
            else:
                confidence = 0.2
        key = order
        entry = {
            "confidence": _float(confidence),
            "method": METHOD_REVERSE
            + ("+reagent-match" if reagent_match == "exact" else "")
            + ("+reagent-substructure" if reagent_match == "substructure" else "")
            + ("+core-retention" if core_retained else "")
            + ("+hydrolysis-capping" if cleaved["hydroxylAdded"] else ""),
            "bond": {
                "beginAtom": begin,
                "endAtom": end,
                "beginSymbol": product_mol.GetAtomWithIdx(begin).GetSymbol(),
                "endSymbol": product_mol.GetAtomWithIdx(end).GetSymbol(),
            },
            "reactants": list(order),
            "capping": dict(cleaved["capping"]),
            "reagentFragment": reagent_fragment,
            "reagentMatch": reagent_match,
            "coreRetained": core_retained,
            "warnings": [],
        }
        if reagent_match == "none" and reagent_mol is not None:  # pragma: no cover - defensive
            entry["warnings"].append("reagent_not_reproduced")
        previous = candidate_map.get(key)
        if previous is None or entry["confidence"] > previous["confidence"]:
            candidate_map[key] = entry
    if reagent_mol is not None:
        exact_candidates = [
            candidate
            for candidate in candidate_map.values()
            if candidate["reagentMatch"] == "exact"
        ]
        if exact_candidates:
            # Exact reagent reproduction outranks fragment-substructure guesses.
            candidate_map = {tuple(item["reactants"]): item for item in exact_candidates}
    candidates = sorted(
        candidate_map.values(),
        key=lambda item: (-item["confidence"], item["reactants"], item["bond"]["beginAtom"]),
    )
    for rank, candidate in enumerate(candidates, start=1):
        candidate["rank"] = rank
    resolved = bool(candidates) and (
        reagent_mol is None or any(candidate["reagentMatch"] == "exact" for candidate in candidates)
    )
    if reagent_mol is not None and not any(
        candidate["reagentMatch"] == "exact" for candidate in candidates
    ):
        warnings.extend(
            [
                "no_acyclic_disconnection_reproduces_reagent",
                "reaction_may_be_ring_forming_(e.g._1,3-dipolar_cycloaddition);_not_supported_without_atom_mapping",
            ]
        )
    if not candidates:
        warnings.append("no_candidates")
    return {
        "product": _canonical(product_mol),
        "core": Chem.MolToSmiles(core_mol) if core_mol is not None else None,
        "reagent": reagent_canonical,
        "method": METHOD_REVERSE,
        "candidates": candidates,
        "candidateCount": len(candidates),
        "resolved": resolved,
        "consideredDisconnections": considered,
        "skippedDisconnections": skipped,
        "limitations": _REVERSE_LIMITATIONS,
        "warnings": sorted_unique(warnings),
    }


# ---------------------------------------------------------------------------
# Reverse R-group assignment
# ---------------------------------------------------------------------------
def _subtree(mol: Chem.Mol, start: int, mapped: set[int]) -> set[int]:
    atoms: set[int] = set()
    stack = [start]
    while stack:
        index = stack.pop()
        if index in atoms or index in mapped:
            continue
        atoms.add(index)
        for neighbor in mol.GetAtomWithIdx(index).GetNeighbors():
            neighbor_index = neighbor.GetIdx()
            if neighbor_index not in atoms and neighbor_index not in mapped:
                stack.append(neighbor_index)
    return atoms


def _fragment_smiles(mol: Chem.Mol, atoms: set[int], root: int, *, with_dummy: bool) -> str:
    """Build a fragment SMILES.

    `with_dummy=True` writes an attachment dummy so the fragment can be used as
    a substituent description; otherwise the SMILES is rooted at the attachment
    atom, so `expand` (which attaches group atom 0) can consume it directly.
    """
    ordered = sorted(atoms)
    rw = Chem.RWMol()
    index_map: dict[int, int] = {}
    dummy_index: int | None = None
    if with_dummy:
        dummy_index = rw.AddAtom(Chem.Atom(0))
    for old_index in ordered:
        index_map[old_index] = rw.AddAtom(Chem.Atom(mol.GetAtomWithIdx(old_index)))
    if dummy_index is not None:
        rw.AddBond(dummy_index, index_map[root], Chem.BondType.SINGLE)
    for bond in mol.GetBonds():
        begin, end = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        if begin in index_map and end in index_map:
            rw.AddBond(index_map[begin], index_map[end], bond.GetBondType())
    fragment = rw.GetMol()
    Chem.SanitizeMol(fragment)
    if with_dummy:
        return Chem.MolToSmiles(fragment, rootedAtAtom=0)
    return Chem.MolToSmiles(fragment, rootedAtAtom=index_map[root])


def reverse_rgroup(product: str, template: str) -> dict[str, Any]:
    product_mol = _mol(product, what="product SMILES")
    template_mol = _mol(template, what="template SMILES")
    dummy_infos: list[tuple[int, Chem.Atom]] = [
        (atom.GetIdx(), atom) for atom in template_mol.GetAtoms() if _dummy_is_marker(atom)
    ]
    if not dummy_infos:
        raise ChemDataError(
            "cannot_map",
            "template contains no R-group dummy atoms",
            hint="use detect-dummies to inspect the template, or pass a template with '[*:1]' labels",
        )
    for index, atom in dummy_infos:
        neighbors = list(atom.GetNeighbors())
        if len(neighbors) != 1:
            raise ChemDataError(
                "cannot_map",
                f"template dummy atom {index} ({_dummy_label(atom)}) must have exactly one neighbour",
                hint="linker dummies (R-R) are not supported by reverse-rgroup",
            )
    dummy_indices = sorted(index for index, _ in dummy_infos)
    reduced = Chem.RWMol(template_mol)
    for index in reversed(dummy_indices):
        reduced.RemoveAtom(index)
    reduced_mol = reduced.GetMol()
    try:
        reduced_smiles = Chem.MolToSmiles(reduced_mol)
    except Exception as exc:  # noqa: BLE001
        raise ChemDataError(
            "cannot_map",
            f"template core cannot be canonicalised after removing dummies: {exc}",
            hint="the template may be invalid; inspect it with chemistry.py validate",
        ) from exc
    # Use the reduced molecule itself as the query: atom indices stay 1:1 with
    # the template (a SMILES round-trip would reorder them and misassign labels).
    if reduced_mol.GetNumAtoms() == 0:
        raise ChemDataError(
            "cannot_map",
            "template contains only dummy atoms",
            hint="the template must include at least one core atom",
        )
    matches = sorted(product_mol.GetSubstructMatches(reduced_mol, useChirality=False))
    if not matches:
        raise ChemDataError(
            "cannot_map",
            f"product does not contain the template core {reduced_smiles!r}",
            hint="verify that --template corresponds to --product",
        )
    translation: dict[int, int] = {}
    shift = 0
    dummy_set = set(dummy_indices)
    for original in range(template_mol.GetNumAtoms()):
        if original in dummy_set:
            shift += 1
        else:
            translation[original] = original - shift
    results: list[dict[str, Any]] = []
    for match in matches:
        mapped = set(match)
        rgroups: list[dict[str, Any]] = []
        for index, atom in dummy_infos:
            attachment = list(atom.GetNeighbors())[0].GetIdx()
            product_atom = match[translation[attachment]]
            extra = [
                neighbor.GetIdx()
                for neighbor in product_mol.GetAtomWithIdx(product_atom).GetNeighbors()
                if neighbor.GetIdx() not in mapped
            ]
            label = _dummy_label(atom)
            entry: dict[str, Any] = {
                "label": label,
                "templateAtom": index,
                "productAtom": product_atom,
                "isHydrogen": not extra,
                "substituentAtoms": [],
                "substituentSmiles": None,
                "groupSmiles": None,
            }
            if extra:
                atoms: set[int] = set()
                for start in extra:
                    atoms.update(_subtree(product_mol, start, mapped))
                root = min(extra)
                entry["substituentAtoms"] = sorted(atoms)
                entry["substituentSmiles"] = _fragment_smiles(
                    product_mol, atoms, root, with_dummy=True
                )
                entry["groupSmiles"] = _fragment_smiles(
                    product_mol, atoms, root, with_dummy=False
                )
            rgroups.append(entry)
        results.append({"matchAtoms": list(match), "rgroups": rgroups})
    warnings: list[str] = []
    if len(results) > 1:
        warnings.append("template_matches_product_multiple_times")
        warnings.append("rgroup_assignment_may_be_ambiguous")
    return {
        "product": _canonical(product_mol),
        "template": template,
        "method": METHOD_REVERSE_RGROUP,
        "matchCount": len(results),
        "matches": results,
        "rgroups": results[0]["rgroups"],
        "ambiguous": len(results) > 1,
        "warnings": sorted_unique(warnings),
    }


# ---------------------------------------------------------------------------
# V0.1.6 Attachment-Graph operators
#
# These four functions are the deterministic reconstruction core.  They are
# site-keyed (template dummy *atom index*), accept the three interchangeable
# group forms, and never guess: anything ambiguous comes back as ``ambiguous``
# with the candidates that were considered.
# ---------------------------------------------------------------------------
METHOD_ASSEMBLE_SITES = "attachment-graph-site-keyed-surgery"
METHOD_DECOMPOSE = "exhaustive-core-match-exact-reassembly"
METHOD_TRANSFER = "site-correspondence-transfer"
METHOD_BIND = "semantic-uniqueness-binding"
METHOD_ROUNDTRIP = "expand-then-exhaustive-redecompose"


def _site_group_key(index: int, site: dict[str, Any]) -> str:
    return f"site_{index}"


def _resolve_assemble_specs(info: dict[str, Any], site_groups: Any) -> dict[str, Any]:
    """Resolve site groups for ``assemble_sites``; bare fragments need binding, not atom 0."""
    problems: list[str] = []
    groups, normalise_problems = _attachment.normalise_site_groups(info, site_groups)
    problems.extend(normalise_problems)
    specs: dict[int, dict[str, Any]] = {}
    binding: dict[str, Any] = {}
    ambiguous = False
    for site in info.get("sites") or []:
        index = site["index"]
        key = _site_group_key(index, site)
        value = groups.get(index)
        if value is None:
            problems.append(f"missing group for site {index} ({site.get('label')})")
            continue
        whole = site.get("kind") == "whole-molecule"
        spec = _attachment.resolve_group(value, key=str(index))
        if spec["status"] != "ok":
            problems.extend(spec.get("problems") or [])
            continue
        if whole:
            spec = dict(spec)
            spec["wholeMolecule"] = True
        elif spec.get("form") == _attachment.FORM_BARE:
            # a bare fragment must be resolved by semantic uniqueness, never atom 0
            candidates = _attachment._candidate_attachment_atoms(spec)
            variants: dict[str, int] = {}
            trial_valid: list[int] = []
            for attach in candidates:
                trial_spec = dict(spec)
                trial_spec["attachAtom"] = attach
                trial = dict(specs)
                trial[index] = trial_spec
                for other_site in info.get("sites") or []:
                    other_index = other_site["index"]
                    if other_index == index or other_index in trial:
                        continue
                    other_value = groups.get(other_index)
                    if other_value is None:
                        continue
                    other_spec = _attachment.resolve_group(
                        other_value, key=str(other_index),
                        allow_bare=other_site.get("kind") == "whole-molecule",
                    )
                    if other_spec["status"] != "ok":
                        continue
                    if other_spec.get("form") == _attachment.FORM_BARE:
                        other_spec["attachAtom"] = 0
                    if other_site.get("kind") == "whole-molecule":
                        other_spec["wholeMolecule"] = True
                    trial[other_index] = other_spec
                probe = _attachment.assemble(info, trial)
                if probe["valid"] and probe.get("smiles"):
                    variants.setdefault(probe["smiles"], attach)
                    trial_valid.append(attach)
            binding[key] = {
                "smiles": spec["smiles"],
                "candidates": [
                    {"attachAtom": attach, "assembled": smiles}
                    for smiles, attach in sorted(variants.items(), key=lambda item: item[1])
                ],
                "unique": len(variants) <= 1,
                "candidateCount": len(candidates),
            }
            if len(variants) == 1:
                attach = next(iter(variants.values()))
                spec = dict(spec)
                spec["attachAtom"] = attach
            else:
                ambiguous = True
                problems.append(
                    f"site {index}: bare fragment {spec['smiles']!r} is not semantically "
                    "unique; pass a dummy-marked fragment or an explicit attachAtom"
                )
                continue
        specs[index] = spec
    return {"specs": specs, "problems": problems, "ambiguous": ambiguous,
            "binding": binding, "groups": groups}


def assemble_sites(template_smiles: str, site_groups: Any) -> dict[str, Any]:
    """Assemble a template using per-site (template dummy atom index) assignments.

    ``site_groups`` may be keyed by template dummy atom index (int or string), by
    ``site_<index>``, or be a full Attachment Graph (``{"sites": [...],
    "assignments": {...}}``).  A group is one of the three accepted forms:
    an Attachment-Graph assignment with ``attachAtom``, a dummy-marked fragment SMILES
    (``*CC`` / ``[*:1]CC``), or a bare fragment SMILES.  A bare fragment is resolved by
    semantic uniqueness; when that is impossible the result is ``ambiguous`` with the
    candidate expansions, never a silent atom-0 attachment.
    """
    info = _attachment.template_info(template_smiles)
    if info["status"] != "ok":
        return {"valid": False, "smiles": None,
                "problems": info.get("problems") or [info["status"]],
                "status": info["status"], "ambiguous": False}
    resolved = _resolve_assemble_specs(info, site_groups)
    if resolved["ambiguous"] or resolved["problems"]:
        return {
            "valid": False,
            "smiles": None,
            "status": "ambiguous" if resolved["ambiguous"] else "unusable_sites",
            "problems": resolved["problems"],
            "binding": resolved["binding"],
            "ambiguous": resolved["ambiguous"],
            "method": METHOD_ASSEMBLE_SITES,
        }
    assembled = _attachment.assemble(info, resolved["specs"])
    return {
        "valid": assembled["valid"],
        "smiles": assembled.get("smiles"),
        "status": "ok" if assembled["valid"] else "assembly_failed",
        "problems": assembled.get("problems") or [],
        "dummiesReplaced": assembled.get("dummiesReplaced", 0),
        "stereoCorrectedSites": assembled.get("stereoCorrectedSites") or [],
        "binding": resolved["binding"],
        "ambiguous": False,
        "method": METHOD_ASSEMBLE_SITES,
    }


def bind_sites(template_smiles: str, groups: dict[str, Any], *,
               site_hint: Any = None) -> dict[str, Any]:
    """Resolve bare fragment attachment atoms by semantic uniqueness.

    ``groups`` maps printed labels (``R1``/``1``/``R``) to groups.  ``site_hint`` may be a
    full Attachment Graph (whose assignments are trusted) or a mapping of site key to
    assignment.  Uniqueness is *semantic*: every candidate attachment atom is expanded and
    the answer is unique only when all candidates give the same canonical structure.
    """
    info = _attachment.template_info(template_smiles)
    if info["status"] != "ok":
        return {"status": "unmappable", "sites": {}, "ambiguous": False,
                "expansions": [], "problems": info.get("problems") or [info["status"]]}
    result = _attachment.bind_sites(info, groups, site_hint=site_hint)
    result["method"] = METHOD_BIND
    result["template"] = template_smiles
    return result


def decompose_molecule(template_smiles: str, concrete_smiles: str) -> dict[str, Any]:
    """Exhaustively decompose a concrete structure against a Markush template.

    Every core match is enumerated (two matching tiers); a decomposition is kept only when
    it reassembles the concrete molecule exactly.  This is the deterministic reverse
    operator: unlike ``reverse_rgroup`` it does not take the first substructure match and it
    does not pair template molecules greedily.
    """
    result = _attachment.decompose_molecule(template_smiles, concrete_smiles)
    result["method"] = METHOD_DECOMPOSE
    result.setdefault("ambiguous", bool(result.get("decompositions")
                                        and len(result["decompositions"]) > 1))
    return result


def roundtrip(template_smiles: str, site_groups: Any) -> dict[str, Any]:
    """Expand a template from site groups, then re-decompose the expansion and compare."""
    result = _attachment.roundtrip_check(template_smiles, site_groups)
    result["method"] = METHOD_ROUNDTRIP
    return result


def transfer_sites(reactant_template: str, product_template: str,
                   reactant_assignments: Any, *,
                   require_consistency: bool = True) -> dict[str, Any]:
    """Move reactant-derived substituents onto the product template.

    Sites correspond by (i) printed dummy labels, (ii) atom-map numbers, (iii) graph
    context (a label-independent Weisfeiler-Lehman signature of the attachment atom).
    When several correspondences give chemically plausible but different products the
    result is ``ambiguous`` with every candidate; the caller must read the figure.
    """
    result = _attachment.transfer_between(
        reactant_template, product_template, reactant_assignments,
        require_consistency=require_consistency,
    )
    result["method"] = METHOD_TRANSFER
    return result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
_VALUE_FLAGS = (
    "--template", "--rgroups", "--product", "--core", "--reagent", "--smiles",
    "--sites", "--concrete", "--reactant-template", "--product-template",
    "--assignments", "--site-hint",
)


def _option(options: dict[str, Any], flag: str, what: str, example: str) -> str:
    value = options.get(flag)
    if value is None or value == "":
        raise ChemDataError("missing_input", f"missing {what}", hint=f"example: {example}")
    return str(value)


def _handle_detect_dummies(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    smiles = options.get("--smiles") or (" ".join(positionals) if positionals else None)
    if not smiles:
        raise ChemDataError(
            "missing_input",
            "missing SMILES",
            hint='example: detect-dummies --smiles "[*:1]C(=O)O[*:2]"',
        )
    return detect_dummies(smiles)


def _handle_expand(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    template = _option(options, "--template", "template", 'expand --template "[*:1]C(=O)O[*:2]"')
    raw_groups = _option(
        options, "--rgroups", "rgroups JSON", 'expand --template "..." --rgroups \'{"R1":"CC"}\''
    )
    try:
        groups = json.loads(raw_groups)
    except json.JSONDecodeError as exc:
        raise ChemDataError(
            "missing_input",
            f"--rgroups is not valid JSON: {exc}",
            hint='example: --rgroups \'{"R1":"CC","R2":"OC"}\'',
        ) from exc
    if not isinstance(groups, dict):
        raise ChemDataError(
            "missing_input",
            "--rgroups must be a JSON object mapping labels to SMILES",
            hint='example: --rgroups \'{"R1":"CC","R2":"OC"}\'',
        )
    return expand(template, groups)


def _handle_reverse_assemble(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    product = _option(
        options, "--product", "product", 'reverse-assemble --product "CCOC(C)=O" --core "CC(=O)O"'
    )
    core = options.get("--core")
    reagent = options.get("--reagent")
    if not core and not reagent:
        raise ChemDataError(
            "missing_input",
            "reverse-assemble needs --core and/or --reagent",
            hint='example: reverse-assemble --product "CCOC(C)=O" --core "CC(=O)O" --reagent "CCO"',
        )
    return reverse_assemble(product, core, reagent)


def _handle_reverse_rgroup(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    product = _option(options, "--product", "product", 'reverse-rgroup --product "CC(=O)NCC"')
    template = _option(options, "--template", "template", 'reverse-rgroup --template "[*:1]C(=O)N[*:2]"')
    return reverse_rgroup(product, template)


def _json_option(options: dict[str, Any], flag: str, what: str, example: str) -> Any:
    raw = _option(options, flag, what, example)
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ChemDataError(
            "missing_input", f"{flag} is not valid JSON: {exc}", hint=f"example: {example}"
        ) from exc


def _handle_assemble_sites(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    template = _option(options, "--template", "template",
                       'assemble-sites --template "[*:1]c1ccccc1" --sites \'{"0": {"smiles": "CC", "attachAtom": 0}}\'')
    site_groups = _json_option(
        options, "--sites", "site groups JSON",
        '--sites \'{"0": {"smiles": "c1ccccc1", "attachAtom": 0}}\'',
    )
    return assemble_sites(template, site_groups)


def _handle_bind(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    template = _option(options, "--template", "template",
                       'bind --template "[*:1]c1ccccc1" --rgroups \'{"R1": "CC"}\'')
    groups = _json_option(options, "--rgroups", "groups JSON", '--rgroups \'{"R1": "CC"}\'')
    hint = None
    if options.get("--site-hint"):
        hint = _json_option(options, "--site-hint", "site hint JSON",
                            '--site-hint \'{"attachments": ...}\'')
    return bind_sites(template, groups, site_hint=hint)


def _handle_decompose(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    template = _option(options, "--template", "template",
                       'decompose --template "[*:1]c1ccccc1" --concrete "CCc1ccccc1"')
    concrete = options.get("--concrete") or options.get("--product")
    if not concrete:
        raise ChemDataError(
            "missing_input", "missing concrete structure",
            hint='example: decompose --template "[*:1]c1ccccc1" --concrete "CCc1ccccc1"',
        )
    return decompose_molecule(template, str(concrete))


def _handle_transfer(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    reactant = _option(options, "--reactant-template", "reactant template",
                       'transfer --reactant-template "[*:1]C(=O)O" --product-template "[*:1]C(=O)N" --assignments \'{"R1":"CC"}\'')
    product = _option(options, "--product-template", "product template",
                      'transfer --product-template "[*:1]C(=O)N" --assignments \'{"R1":"CC"}\'')
    assignments = _json_option(
        options, "--assignments", "reactant assignments",
        '--assignments \'{"labelGroups": {"R1": "*CC"}}\'',
    )
    return transfer_sites(reactant, product, assignments)


def _handle_roundtrip(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    template = _option(options, "--template", "template",
                       'roundtrip --template "[*:1]c1ccccc1" --sites \'{"0": {"smiles": "CC", "attachAtom": 0}}\'')
    site_groups = _json_option(options, "--sites", "site groups JSON",
                               '--sites \'{"0": {"smiles": "CC", "attachAtom": 0}}\'')
    return roundtrip(template, site_groups)


def _handle_attachment_graph(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    template = _option(options, "--template", "template",
                       'attachment-graph --template "[*:1]c1ccccc1"')
    return _attachment.attachment_graph(template)


_HANDLERS = {
    "expand": _handle_expand,
    "reverse-assemble": _handle_reverse_assemble,
    "reverse-rgroup": _handle_reverse_rgroup,
    "detect-dummies": _handle_detect_dummies,
    "assemble-sites": _handle_assemble_sites,
    "bind": _handle_bind,
    "decompose": _handle_decompose,
    "transfer": _handle_transfer,
    "roundtrip": _handle_roundtrip,
    "attachment-graph": _handle_attachment_graph,
}


def dispatch(argv: list[str]) -> tuple[str, dict[str, Any]]:
    positionals, options = parse_argv(argv, value_flags=_VALUE_FLAGS, bool_flags={"--json"})
    if not positionals:
        raise ChemDataError(
            "missing_input",
            "missing rgroup subcommand",
            hint="subcommands: " + ", ".join(SUBCOMMANDS),
        )
    command = positionals[0].lower()
    if command not in _HANDLERS:
        raise ChemDataError(
            "missing_input",
            f"unknown rgroup subcommand {command!r}",
            hint="subcommands: " + ", ".join(SUBCOMMANDS),
        )
    return command, _HANDLERS[command](positionals[1:], options)


def main_cli(argv: list[str] | None = None) -> int:
    return main(TOOL, dispatch, argv)


if __name__ == "__main__":
    raise SystemExit(main_cli())
