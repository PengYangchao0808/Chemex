"""chemistry -- deterministic RDKit checks used by the ChemData agent tools.

All functions raise `_common.ChemDataError` with a closed-set code
(`invalid_smiles` for unparseable structures, `missing_input` for absent CLI
arguments).  Nothing is guessed: if RDKit cannot parse a structure the call
fails instead of returning a fabricated value.

CLI:
    python chemistry.py canonicalize --smiles "CCO" --json
    python chemistry.py reaction-check --reaction-smiles "CC(=O)O.OCC>>CC(=O)OCC" --json
"""

from __future__ import annotations

import re
from typing import Any, Callable

from rdkit import Chem, RDLogger
from rdkit.Chem import AllChem, Descriptors, rdChemReactions, rdFMCS, rdMolDescriptors

from _common import ChemDataError, main, number, parse_argv, sorted_unique

RDLogger.DisableLog("rdApp.*")

TOOL = "chemistry"

SUBCOMMANDS = (
    "canonicalize",
    "validate",
    "formula",
    "mass",
    "inchi",
    "reaction-canonicalize",
    "reaction-check",
    "same-structure",
    "substructure",
    "mcs",
    "molblock-to-smiles",
    "smiles-to-molblock",
    "stereo-audit",
    "stereo-diff",
)

_EMPTY_SMILES_HINT = (
    "SMILES must be non-empty ASCII; check ring-closure digits, bracket atoms and valences"
)


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------
def _mol(smiles: str, *, what: str = "SMILES") -> Chem.Mol:
    text = (smiles or "").strip()
    if not text:
        raise ChemDataError("invalid_smiles", f"empty {what}", hint=_EMPTY_SMILES_HINT)
    try:
        mol = Chem.MolFromSmiles(text)
    except Exception as exc:  # noqa: BLE001 - RDKit raises several exception types
        raise ChemDataError(
            "invalid_smiles",
            f"RDKit raised while parsing {what} {text!r}: {exc}",
            hint=_EMPTY_SMILES_HINT,
        ) from exc
    if mol is None or mol.GetNumAtoms() == 0:
        raise ChemDataError(
            "invalid_smiles",
            f"RDKit cannot parse {what} {text!r}",
            hint=_EMPTY_SMILES_HINT,
        )
    return mol


def _reaction(reaction_smiles: str) -> rdChemReactions.ChemicalReaction:
    text = (reaction_smiles or "").strip()
    if not text:
        raise ChemDataError(
            "invalid_smiles",
            "empty reaction SMILES",
            hint="expected 'reactants>>products' or 'reactants>agents>products'",
        )
    if text.count(">") != 2:
        raise ChemDataError(
            "invalid_smiles",
            f"reaction SMILES must contain exactly two '>' separators: {text!r}",
            hint="formats: 'reactants>>products' or 'reactants>agents>products'",
        )
    try:
        rxn = rdChemReactions.ReactionFromSmarts(text, useSmiles=True)
    except Exception as exc:  # noqa: BLE001
        raise ChemDataError(
            "invalid_smiles",
            f"RDKit cannot parse reaction SMILES {text!r}: {exc}",
            hint="each side is a dot-separated list of valid SMILES; agents go between '>'",
        ) from exc
    if rxn is None:
        raise ChemDataError(
            "invalid_smiles",
            f"RDKit cannot parse reaction SMILES {text!r}",
            hint="each side is a dot-separated list of valid SMILES",
        )
    return rxn


def _canonical_mol_smiles(mol: Chem.Mol) -> str:
    return Chem.MolToSmiles(Chem.Mol(mol))


def _sides(rxn: rdChemReactions.ChemicalReaction) -> dict[str, list[Chem.Mol]]:
    return {
        "reactants": [rxn.GetReactantTemplate(i) for i in range(rxn.GetNumReactantTemplates())],
        "agents": [rxn.GetAgentTemplate(i) for i in range(rxn.GetNumAgentTemplates())],
        "products": [rxn.GetProductTemplate(i) for i in range(rxn.GetNumProductTemplates())],
    }


def _canonical_reaction_smiles(rxn: rdChemReactions.ChemicalReaction) -> str:
    sides = _sides(rxn)
    parts = []
    for name in ("reactants", "agents", "products"):
        parts.append(".".join(sorted(_canonical_mol_smiles(mol) for mol in sides[name])))
    return ">".join(parts)


def _has_stereo(mol: Chem.Mol) -> bool:
    for atom in mol.GetAtoms():
        if atom.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED:
            return True
        if atom.HasProp("_CIPCode"):  # pragma: no cover - only when CIP labels assigned
            return True
    for bond in mol.GetBonds():
        if bond.GetStereo() != Chem.BondStereo.STEREONONE:
            return True
        if bond.GetBondDir() != Chem.BondDir.NONE:
            return True
    return False


def _charge(mol: Chem.Mol) -> int:
    return int(sum(atom.GetFormalCharge() for atom in mol.GetAtoms()))


# ---------------------------------------------------------------------------
# Python API
# ---------------------------------------------------------------------------
def canonicalize(smiles: str) -> dict[str, Any]:
    mol = _mol(smiles)
    return {
        "input": smiles,
        "canonicalSmiles": _canonical_mol_smiles(mol),
        "formula": rdMolDescriptors.CalcMolFormula(mol),
        "molecularWeight": number(round(Descriptors.MolWt(mol), 6)),
        "atomCount": mol.GetNumAtoms(),
        "charge": _charge(mol),
        "stereoPresent": _has_stereo(mol),
        "warnings": [],
    }


def validate(smiles: str) -> dict[str, Any]:
    """Validity check that reports problems instead of raising."""
    text = (smiles or "").strip()
    problems: list[dict[str, Any]] = []
    data: dict[str, Any] = {
        "input": smiles,
        "valid": False,
        "canonicalSmiles": None,
        "formula": None,
        "atomCount": None,
        "problems": problems,
        "warnings": [],
    }
    if not text:
        problems.append({"code": "invalid_smiles", "message": "empty SMILES"})
        return data
    try:
        mol = Chem.MolFromSmiles(text)
    except Exception as exc:  # noqa: BLE001
        problems.append({"code": "invalid_smiles", "message": f"RDKit raised: {exc}"})
        return data
    if mol is None or mol.GetNumAtoms() == 0:
        problems.append(
            {"code": "invalid_smiles", "message": "RDKit cannot parse this SMILES (valence or syntax)"}
        )
        return data
    data.update(
        {
            "valid": True,
            "canonicalSmiles": _canonical_mol_smiles(mol),
            "formula": rdMolDescriptors.CalcMolFormula(mol),
            "atomCount": mol.GetNumAtoms(),
        }
    )
    return data


def formula(smiles: str) -> dict[str, Any]:
    mol = _mol(smiles)
    return {
        "input": smiles,
        "formula": rdMolDescriptors.CalcMolFormula(mol),
        "atomCount": mol.GetNumAtoms(),
        "charge": _charge(mol),
        "warnings": [],
    }


def molecular_mass(smiles: str) -> dict[str, Any]:
    mol = _mol(smiles)
    return {
        "input": smiles,
        "formula": rdMolDescriptors.CalcMolFormula(mol),
        "molecularWeight": number(round(Descriptors.MolWt(mol), 6)),
        "exactMass": number(round(rdMolDescriptors.CalcExactMolWt(mol), 6)),
        "unit": "g/mol",
        "atomCount": mol.GetNumAtoms(),
        "warnings": [],
    }


def inchi(smiles: str) -> dict[str, Any]:
    mol = _mol(smiles)
    try:
        value = Chem.MolToInchi(mol)
    except Exception as exc:  # noqa: BLE001
        raise ChemDataError(
            "invalid_smiles",
            f"InChI generation failed for {smiles!r}: {exc}",
            hint="the structure parses but cannot be represented as InChI",
        ) from exc
    if not value:
        raise ChemDataError(
            "invalid_smiles",
            f"InChI generation returned no value for {smiles!r}",
            hint="some exotic structures have no standard InChI",
        )
    return {
        "input": smiles,
        "inchi": value,
        "inchiKey": Chem.MolToInchiKey(mol),
        "formula": rdMolDescriptors.CalcMolFormula(mol),
        "warnings": [],
    }


def reaction_canonicalize(reaction_smiles: str) -> dict[str, Any]:
    rxn = _reaction(reaction_smiles)
    sides = _sides(rxn)
    return {
        "input": reaction_smiles,
        "canonicalReactionSmiles": _canonical_reaction_smiles(rxn),
        "reactants": sorted(_canonical_mol_smiles(mol) for mol in sides["reactants"]),
        "agents": sorted(_canonical_mol_smiles(mol) for mol in sides["agents"]),
        "products": sorted(_canonical_mol_smiles(mol) for mol in sides["products"]),
        "counts": {
            "reactants": len(sides["reactants"]),
            "agents": len(sides["agents"]),
            "reagents": len(sides["agents"]),
            "products": len(sides["products"]),
        },
        "warnings": [],
    }


def reaction_check(reaction_smiles: str) -> dict[str, Any]:
    rxn = _reaction(reaction_smiles)
    sides = _sides(rxn)
    counts = {
        "reactants": len(sides["reactants"]),
        "agents": len(sides["agents"]),
        "reagents": len(sides["agents"]),
        "products": len(sides["products"]),
    }
    atom_counts: dict[str, int] = {}
    unmapped: dict[str, int] = {}
    stereo_by_side: dict[str, bool] = {}
    duplicate_maps: list[int] = []
    side_maps: dict[str, set[int]] = {"reactants": set(), "agents": set(), "products": set()}
    molecules: list[dict[str, Any]] = []
    for side_name in ("reactants", "agents", "products"):
        atom_total = 0
        unmapped_total = 0
        sees_stereo = False
        for index, template in enumerate(sides[side_name]):
            mol = Chem.Mol(template)
            maps = [atom.GetAtomMapNum() for atom in mol.GetAtoms()]
            mapped_here = [value for value in maps if value > 0]
            unmapped_here = len(maps) - len(mapped_here)
            duplicates_here = sorted(
                {value for value in mapped_here if mapped_here.count(value) > 1}
            )
            duplicate_maps.extend(duplicates_here)
            side_maps[side_name].update(mapped_here)
            atom_total += mol.GetNumAtoms()
            unmapped_total += unmapped_here
            sees_stereo = sees_stereo or _has_stereo(mol)
            molecules.append(
                {
                    "side": side_name.rstrip("s") if side_name != "agents" else "agent",
                    "index": index,
                    "smiles": _canonical_mol_smiles(mol),
                    "atomCount": mol.GetNumAtoms(),
                    "unmappedAtoms": unmapped_here,
                    "mapNumbers": sorted(mapped_here),
                    "stereoPresent": _has_stereo(mol),
                }
            )
        atom_counts[side_name] = atom_total
        unmapped[side_name] = unmapped_total
        stereo_by_side[side_name] = sees_stereo

    shared = sorted(side_maps["reactants"] & side_maps["products"])
    reactant_only = sorted(side_maps["reactants"] - side_maps["products"])
    product_only = sorted(side_maps["products"] - side_maps["reactants"])
    all_maps = side_maps["reactants"] | side_maps["agents"] | side_maps["products"]
    warnings: list[str] = []
    if duplicate_maps:
        warnings.append("duplicate_atom_map_numbers")
    if all_maps and (reactant_only or product_only):
        warnings.append("incomplete_atom_mapping")
    if not all_maps:
        warnings.append("reaction_is_unmapped")
    if counts["products"] == 0:
        warnings.append("no_products")
    if counts["reactants"] == 0:
        warnings.append("no_reactants")
    return {
        "reactionSmiles": reaction_smiles,
        "canonicalReactionSmiles": _canonical_reaction_smiles(rxn),
        "valid": True,
        "counts": counts,
        "atomCounts": atom_counts,
        "unmappedAtoms": {
            "reactants": unmapped["reactants"],
            "agents": unmapped["agents"],
            "products": unmapped["products"],
            "total": unmapped["reactants"] + unmapped["agents"] + unmapped["products"],
        },
        "atomMapping": {
            "mappedAtoms": sum(len(values) for values in side_maps.values()),
            "duplicateMapNumbers": sorted(set(duplicate_maps)),
            "sharedMapNumbers": shared,
            "reactantOnlyMapNumbers": reactant_only,
            "productOnlyMapNumbers": product_only,
        },
        "stereoPresent": any(stereo_by_side.values()),
        "stereoBySide": stereo_by_side,
        "molecules": molecules,
        "warnings": sorted_unique(warnings),
    }


def same_structure(a: str, b: str) -> dict[str, Any]:
    mol_a = _mol(a, what="SMILES a")
    mol_b = _mol(b, what="SMILES b")
    canonical_a = _canonical_mol_smiles(mol_a)
    canonical_b = _canonical_mol_smiles(mol_b)
    flat_a = Chem.MolToSmiles(mol_a, isomericSmiles=False)
    flat_b = Chem.MolToSmiles(mol_b, isomericSmiles=False)
    return {
        "a": a,
        "b": b,
        "same": canonical_a == canonical_b,
        "sameIgnoringStereo": flat_a == flat_b,
        "canonicalSmilesA": canonical_a,
        "canonicalSmilesB": canonical_b,
        "nonIsomericSmilesA": flat_a,
        "nonIsomericSmilesB": flat_b,
        "formulaA": rdMolDescriptors.CalcMolFormula(mol_a),
        "formulaB": rdMolDescriptors.CalcMolFormula(mol_b),
        "warnings": [],
    }


def substructure(pattern: str, target: str) -> dict[str, Any]:
    text = (pattern or "").strip()
    if not text:
        raise ChemDataError(
            "invalid_smiles",
            "empty substructure pattern",
            hint="pass a SMARTS or SMILES pattern, e.g. 'c1ccccc1'",
        )
    query = None
    pattern_kind = "smarts"
    try:
        query = Chem.MolFromSmarts(text)
    except Exception:  # noqa: BLE001
        query = None
    if query is None or query.GetNumAtoms() == 0:
        pattern_kind = "smiles"
        query = _mol(text, what="substructure pattern")
    target_mol = _mol(target, what="target SMILES")
    matches = sorted(target_mol.GetSubstructMatches(query, useChirality=False))
    listed = [list(match) for match in matches[:50]]
    warnings: list[str] = []
    if len(matches) > 50:
        warnings.append("matches_truncated_at_50")
    return {
        "pattern": pattern,
        "patternKind": pattern_kind,
        "target": target,
        "matches": bool(matches),
        "matchCount": len(matches),
        "matchAtoms": listed,
        "useChirality": False,
        "warnings": warnings,
    }


def mcs(a: str, b: str) -> dict[str, Any]:
    mol_a = _mol(a, what="SMILES a")
    mol_b = _mol(b, what="SMILES b")
    result = rdFMCS.FindMCS([mol_a, mol_b], timeout=10)
    warnings: list[str] = []
    if result.canceled:
        warnings.append("mcs_search_timed_out")
    mcs_smarts = result.smartsString or ""
    mcs_smiles = ""
    if result.numAtoms > 0 and mcs_smarts:
        try:
            query_mol = Chem.MolFromSmarts(mcs_smarts)
            if query_mol is not None and query_mol.GetNumAtoms() > 0:
                mcs_smiles = Chem.MolToSmiles(query_mol)
        except Exception:  # noqa: BLE001 - reporting only
            warnings.append("mcs_smarts_not_convertible_to_smiles")
    total = mol_a.GetNumAtoms() + mol_b.GetNumAtoms()
    similarity = (2.0 * result.numAtoms / total) if total else 0.0
    return {
        "a": a,
        "b": b,
        "mcsSmiles": mcs_smiles,
        "mcsSmarts": mcs_smarts,
        "atomCount": int(result.numAtoms),
        "bondCount": int(result.numBonds),
        "atomCounts": {"a": mol_a.GetNumAtoms(), "b": mol_b.GetNumAtoms()},
        "similarity": number(round(similarity, 6)),
        "similarityDefinition": "2*|MCS atoms| / (|a atoms| + |b atoms|)",
        "canceled": bool(result.canceled),
        "warnings": sorted_unique(warnings),
    }


def molblock_to_smiles(molblock: str) -> dict[str, Any]:
    text = molblock or ""
    if not text.strip():
        raise ChemDataError(
            "invalid_smiles",
            "empty molblock",
            hint="pass a V2000/V3000 molblock via --molblock or --file",
        )
    try:
        mol = Chem.MolFromMolBlock(text, sanitize=True)
    except Exception as exc:  # noqa: BLE001
        raise ChemDataError(
            "invalid_smiles",
            f"RDKit raised while parsing the molblock: {exc}",
            hint="check the counts line and the atom/bond block",
        ) from exc
    if mol is None or mol.GetNumAtoms() == 0:
        raise ChemDataError(
            "invalid_smiles",
            "RDKit cannot parse this molblock",
            hint="check the counts line and the atom/bond block; V2000 and V3000 are supported",
        )
    return {
        "input": text,
        "format": "v3000" if "V3000" in text else "v2000",
        "atomCount": mol.GetNumAtoms(),
        "smiles": Chem.MolToSmiles(mol),
        "canonicalSmiles": _canonical_mol_smiles(mol),
        "warnings": [],
    }


def smiles_to_molblock(smiles: str) -> dict[str, Any]:
    mol = _mol(smiles)
    working = Chem.Mol(mol)
    if working.GetNumConformers() == 0:
        AllChem.Compute2DCoords(working)
    block = Chem.MolToMolBlock(working)
    return {
        "input": smiles,
        "canonicalSmiles": _canonical_mol_smiles(mol),
        "format": "v2000",
        "atomCount": mol.GetNumAtoms(),
        "molblock": block,
        "warnings": [],
    }


# ---------------------------------------------------------------------------
# Stereo perception: audit and atom-mapped difference
# ---------------------------------------------------------------------------
# Stereo is compared on an atom mapping built from the stereo-stripped skeletons.
# The SMILES text is never compared (no '@'-counting): every difference is a CIP
# label or an E/Z label at one mapped atom / double bond.
STEREO_TETRAHEDRAL = "tetrahedral"
STEREO_DOUBLE_BOND = "doubleBond"

WARN_UNASSIGNED_TETRAHEDRAL = "UNASSIGNED_TETRAHEDRAL_CENTER"
WARN_UNASSIGNED_DOUBLE_BOND = "UNASSIGNED_DOUBLE_BOND_STEREO"
WARN_AMBIGUOUS_TETRAHEDRAL = "AMBIGUOUS_TETRAHEDRAL_CENTER"
WARN_AMBIGUOUS_DOUBLE_BOND = "AMBIGUOUS_DOUBLE_BOND_STEREO"
WARN_INVALID_CHIRAL_TAG = "CHIRAL_TAG_NOT_STEREOGENIC"
WARN_MULTIPLE_MAPPINGS = "MULTIPLE_MINIMAL_MAPPINGS"
WARN_MAPPING_TRUNCATED = "MAPPING_SEARCH_TRUNCATED"
WARN_CIP_UNAVAILABLE = "CIP_UNAVAILABLE"

# Enumeration cap for skeleton automorphisms; a highly symmetric molecule can have
# many equally valid atom mappings and the search is bounded, never open-ended.
_STEREO_MAPPING_LIMIT = 20000


def _bond_stereo_label(bond: Chem.Bond) -> str | None:
    """Return the E/Z label RDKit assigned, or a documented raw label."""
    stereo = bond.GetStereo()
    if stereo == Chem.BondStereo.STEREOE:
        return "E"
    if stereo == Chem.BondStereo.STEREOZ:
        return "Z"
    if stereo == Chem.BondStereo.STEREOCIS:
        return "CIS"
    if stereo == Chem.BondStereo.STEREOTRANS:
        return "TRANS"
    if stereo == Chem.BondStereo.STEREOANY:
        return "ANY"
    return None


def _cip_labels(mol: Chem.Mol) -> dict[int, str]:
    """Modern CIP labels for every potential tetrahedral centre (R/S/r/s or ?)."""
    labels: dict[int, str] = {}
    try:
        pairs = Chem.FindMolChiralCenters(mol, includeUnassigned=True, useLegacyImplementation=False)
    except TypeError:  # pragma: no cover - RDKit builds without the keyword
        pairs = Chem.FindMolChiralCenters(mol, includeUnassigned=True)
    for index, label in pairs:
        labels[int(index)] = str(label)
    return labels


def _stereo_state(smiles: str, *, what: str = "SMILES") -> dict[str, Any]:
    """Describe the stereo features of one structure without judging them.

    "Unspecified" is recorded as a fact, never as an error: a flat drawing and a
    flat SMILES agree with each other.  Only a *difference* between two structures
    is an error, and that is `stereo_diff`'s job.
    """
    parsed = _mol(smiles, what=what)
    raw = Chem.Mol(parsed)
    working = Chem.Mol(parsed)
    Chem.AssignStereochemistry(working, cleanIt=True, force=True)
    labels = _cip_labels(working)

    tetrahedral: dict[int, dict[str, Any]] = {}
    double_bonds: dict[int, dict[str, Any]] = {}
    unsupported: list[dict[str, Any]] = []
    for info in Chem.FindPotentialStereo(working, cleanIt=True, flagPossible=True):
        index = int(info.centeredOn)
        specified = info.specified == Chem.StereoSpecified.Specified
        ambiguous = info.specified == Chem.StereoSpecified.Unknown
        if info.type == Chem.StereoType.Atom_Tetrahedral:
            atom = working.GetAtomWithIdx(index)
            cip = labels.get(index)
            if cip in (None, "?"):
                cip = atom.GetProp("_CIPCode") if atom.HasProp("_CIPCode") else None
            tetrahedral[index] = {
                "atomIndex": index,
                "cip": cip,
                "specified": bool(specified),
                "ambiguous": bool(ambiguous),
                "chiralTag": str(atom.GetChiralTag()).split(".")[-1],
            }
        elif info.type == Chem.StereoType.Bond_Double:
            bond = working.GetBondWithIdx(index)
            double_bonds[index] = {
                "bondIndex": index,
                "beginAtomIndex": bond.GetBeginAtomIdx(),
                "endAtomIndex": bond.GetEndAtomIdx(),
                "stereo": _bond_stereo_label(bond),
                "specified": bool(specified),
                "ambiguous": bool(ambiguous),
            }
        else:  # atropisomers and other non-tetrahedral, non-alkene stereo
            unsupported.append(
                {"type": str(info.type).split(".")[-1], "centeredOn": index, "specified": bool(specified)}
            )

    raw_tags = sorted(
        atom.GetIdx() for atom in raw.GetAtoms() if atom.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED
    )
    invalid_tags = [index for index in raw_tags if index not in tetrahedral]

    tetra_assigned = [row for row in tetrahedral.values() if row["specified"]]
    tetra_unassigned = [row for row in tetrahedral.values() if not row["specified"] and not row["ambiguous"]]
    tetra_ambiguous = [row for row in tetrahedral.values() if row["ambiguous"]]
    bond_assigned = [row for row in double_bonds.values() if row["specified"]]
    bond_unassigned = [row for row in double_bonds.values() if not row["specified"] and not row["ambiguous"]]
    bond_ambiguous = [row for row in double_bonds.values() if row["ambiguous"]]

    warnings: list[str] = []
    if tetra_unassigned:
        warnings.append(WARN_UNASSIGNED_TETRAHEDRAL)
    if tetra_ambiguous:
        warnings.append(WARN_AMBIGUOUS_TETRAHEDRAL)
    if bond_unassigned:
        warnings.append(WARN_UNASSIGNED_DOUBLE_BOND)
    if bond_ambiguous:
        warnings.append(WARN_AMBIGUOUS_DOUBLE_BOND)
    if invalid_tags:
        warnings.append(WARN_INVALID_CHIRAL_TAG)
    if any(row["cip"] is None for row in tetra_assigned):
        warnings.append(WARN_CIP_UNAVAILABLE)

    return {
        "input": smiles,
        "mol": working,
        "canonicalSmiles": _canonical_mol_smiles(working),
        "connectivity": Chem.MolToSmiles(working, isomericSmiles=False),
        "stereoPresent": _has_stereo(working),
        "tetrahedral": {
            "potential": len(tetrahedral),
            "assigned": len(tetra_assigned),
            "unassigned": len(tetra_unassigned),
            "ambiguous": len(tetra_ambiguous),
            "centers": [tetrahedral[index] for index in sorted(tetrahedral)],
        },
        "doubleBonds": {
            "potential": len(double_bonds),
            "assigned": len(bond_assigned),
            "unassigned": len(bond_unassigned),
            "ambiguous": len(bond_ambiguous),
            "bonds": [double_bonds[index] for index in sorted(double_bonds)],
        },
        "invalidChiralTags": invalid_tags,
        "nonTetrahedralStereo": unsupported,
        "warnings": sorted_unique(warnings),
    }


def stereo_audit(smiles: str) -> dict[str, Any]:
    """Report potential/assigned/unassigned stereo features of one structure.

    `UNASSIGNED_TETRAHEDRAL_CENTER` is a flag that the structure leaves a centre
    open, not a failure: `unspecifiedIsError` is always false.  A reviewer decides
    from the source drawing whether the omission is correct.
    """
    state = _stereo_state(smiles)
    warnings = list(state["warnings"])
    tetrahedral = state["tetrahedral"]
    double_bonds = state["doubleBonds"]
    review_eligible = bool(
        tetrahedral["unassigned"]
        or tetrahedral["ambiguous"]
        or double_bonds["unassigned"]
        or double_bonds["ambiguous"]
        or state["invalidChiralTags"]
    )
    details: list[dict[str, Any]] = []
    for row in tetrahedral["centers"]:
        if not row["specified"]:
            details.append(
                {
                    "code": WARN_AMBIGUOUS_TETRAHEDRAL if row["ambiguous"] else WARN_UNASSIGNED_TETRAHEDRAL,
                    "type": STEREO_TETRAHEDRAL,
                    "atomIndex": row["atomIndex"],
                }
            )
    for row in double_bonds["bonds"]:
        if not row["specified"]:
            details.append(
                {
                    "code": WARN_AMBIGUOUS_DOUBLE_BOND if row["ambiguous"] else WARN_UNASSIGNED_DOUBLE_BOND,
                    "type": STEREO_DOUBLE_BOND,
                    "bondIndex": row["bondIndex"],
                }
            )
    for index in state["invalidChiralTags"]:
        details.append({"code": WARN_INVALID_CHIRAL_TAG, "type": STEREO_TETRAHEDRAL, "atomIndex": index})
    return {
        "input": smiles,
        "canonicalSmiles": state["canonicalSmiles"],
        "connectivity": state["connectivity"],
        "stereoPresent": state["stereoPresent"],
        "tetrahedral": tetrahedral,
        "doubleBonds": double_bonds,
        "invalidChiralTags": state["invalidChiralTags"],
        "nonTetrahedralStereo": state["nonTetrahedralStereo"],
        "warnings": warnings,
        "warningDetails": sorted(details, key=lambda row: (row["code"], row.get("atomIndex", -1), row.get("bondIndex", -1))),
        "unspecifiedIsError": False,
        "reviewEligible": review_eligible,
    }


def _flat_mol(mol: Chem.Mol) -> Chem.Mol:
    """Stereo-stripped copy used only to build the atom mapping."""
    flat = Chem.Mol(mol)
    Chem.RemoveStereochemistry(flat)
    return flat


def _skeleton_mappings(flat_a: Chem.Mol, flat_b: Chem.Mol) -> tuple[list[tuple[int, ...]], bool]:
    """Every atom mapping A->B consistent with the same skeleton.

    Multiple mappings are real (symmetry): a central atom can correspond to more
    than one atom of the other structure, so the comparison must be done for each
    mapping and the least-different one reported.
    """
    matches = flat_b.GetSubstructMatches(
        flat_a, uniquify=False, useChirality=False, maxMatches=_STEREO_MAPPING_LIMIT
    )
    mappings = [tuple(int(value) for value in match) for match in matches]
    truncated = len(mappings) >= _STEREO_MAPPING_LIMIT
    return mappings, truncated


def _differences_for_mapping(state_a: dict[str, Any], state_b: dict[str, Any], mapping: tuple[int, ...]) -> list[dict[str, Any]]:
    inverse = {target: source for source, target in enumerate(mapping)}
    differences: list[dict[str, Any]] = []

    tetra_a = {row["atomIndex"]: row for row in state_a["tetrahedral"]["centers"]}
    tetra_b = {row["atomIndex"]: row for row in state_b["tetrahedral"]["centers"]}
    for row_a in tetra_a.values():
        index_b = mapping[row_a["atomIndex"]] if row_a["atomIndex"] < len(mapping) else None
        row_b = tetra_b.get(index_b) if index_b is not None else None
        if not row_a["specified"]:
            continue
        if row_b is None or not row_b["specified"]:
            differences.append(
                {
                    "type": STEREO_TETRAHEDRAL,
                    "atomIndexA": row_a["atomIndex"],
                    "atomIndexB": index_b,
                    "assignmentA": row_a["cip"],
                    "assignmentB": None,
                    "status": "missing",
                }
            )
        elif row_a["cip"] != row_b["cip"]:
            differences.append(
                {
                    "type": STEREO_TETRAHEDRAL,
                    "atomIndexA": row_a["atomIndex"],
                    "atomIndexB": index_b,
                    "assignmentA": row_a["cip"],
                    "assignmentB": row_b["cip"],
                    "status": "inverted",
                }
            )
    for row_b in tetra_b.values():
        if not row_b["specified"]:
            continue
        source = inverse.get(row_b["atomIndex"])
        row_a = tetra_a.get(source) if source is not None else None
        if row_a is None or not row_a["specified"]:
            differences.append(
                {
                    "type": STEREO_TETRAHEDRAL,
                    "atomIndexA": source,
                    "atomIndexB": row_b["atomIndex"],
                    "assignmentA": None,
                    "assignmentB": row_b["cip"],
                    "status": "extra",
                }
            )

    bonds_b = {(row["beginAtomIndex"], row["endAtomIndex"]): row for row in state_b["doubleBonds"]["bonds"]}
    bonds_b.update({(row["endAtomIndex"], row["beginAtomIndex"]): row for row in state_b["doubleBonds"]["bonds"]})
    matched_b: set[int] = set()
    for row_a in state_a["doubleBonds"]["bonds"]:
        begin_b = mapping[row_a["beginAtomIndex"]] if row_a["beginAtomIndex"] < len(mapping) else None
        end_b = mapping[row_a["endAtomIndex"]] if row_a["endAtomIndex"] < len(mapping) else None
        row_b = bonds_b.get((begin_b, end_b)) if begin_b is not None and end_b is not None else None
        if row_b is not None:
            matched_b.add(row_b["bondIndex"])
        if not row_a["specified"]:
            continue
        if row_b is None or not row_b["specified"]:
            differences.append(
                {
                    "type": STEREO_DOUBLE_BOND,
                    "atomIndexA": row_a["beginAtomIndex"],
                    "atomIndexB": begin_b,
                    "bondIndexA": row_a["bondIndex"],
                    "bondIndexB": row_b["bondIndex"] if row_b is not None else None,
                    "assignmentA": row_a["stereo"],
                    "assignmentB": None,
                    "status": "missing",
                }
            )
        elif row_a["stereo"] != row_b["stereo"]:
            differences.append(
                {
                    "type": STEREO_DOUBLE_BOND,
                    "atomIndexA": row_a["beginAtomIndex"],
                    "atomIndexB": begin_b,
                    "bondIndexA": row_a["bondIndex"],
                    "bondIndexB": row_b["bondIndex"],
                    "assignmentA": row_a["stereo"],
                    "assignmentB": row_b["stereo"],
                    "status": "inverted",
                }
            )
    for row_b in state_b["doubleBonds"]["bonds"]:
        if not row_b["specified"] or row_b["bondIndex"] in matched_b:
            continue
        begin_a = inverse.get(row_b["beginAtomIndex"])
        end_a = inverse.get(row_b["endAtomIndex"])
        row_a = None
        if begin_a is not None and end_a is not None:
            for candidate in state_a["doubleBonds"]["bonds"]:
                if {candidate["beginAtomIndex"], candidate["endAtomIndex"]} == {begin_a, end_a}:
                    row_a = candidate
                    break
        if row_a is None or not row_a["specified"]:
            differences.append(
                {
                    "type": STEREO_DOUBLE_BOND,
                    "atomIndexA": begin_a,
                    "atomIndexB": row_b["beginAtomIndex"],
                    "bondIndexA": row_a["bondIndex"] if row_a is not None else None,
                    "bondIndexB": row_b["bondIndex"],
                    "assignmentA": None,
                    "assignmentB": row_b["stereo"],
                    "status": "extra",
                }
            )
    return differences


def stereo_diff(a: str, b: str) -> dict[str, Any]:
    """Atom-mapped stereo difference between two structures of the same connectivity.

    The skeletons are compared first (same connectivity is required, otherwise
    `cannot_map`); all symmetry-consistent atom mappings are enumerated and the
    mapping with the fewest stereo differences is reported.  A difference is a CIP
    label or E/Z label on one mapped atom/bond - never a count of '@' characters.
    """
    state_a = _stereo_state(a, what="SMILES a")
    state_b = _stereo_state(b, what="SMILES b")
    if state_a["connectivity"] != state_b["connectivity"]:
        raise ChemDataError(
            "cannot_map",
            "SMILES a and SMILES b do not share the same connectivity",
            hint="stereo-diff needs the same skeleton; compare connectivity with same-structure first",
        )
    mappings, truncated = _skeleton_mappings(_flat_mol(state_a["mol"]), _flat_mol(state_b["mol"]))
    if not mappings:
        raise ChemDataError(
            "cannot_map",
            "no atom mapping between SMILES a and SMILES b",
            hint="stereo-diff needs the same skeleton; compare connectivity with same-structure first",
        )

    best_key: tuple[int, tuple[int, ...]] | None = None
    best_mapping: tuple[int, ...] = mappings[0]
    best_differences: list[dict[str, Any]] = []
    minimal_count = 0
    for mapping in mappings:
        differences = _differences_for_mapping(state_a, state_b, mapping)
        key = (len(differences), mapping)
        if best_key is None or key < best_key:
            best_key = key
            best_mapping = mapping
            best_differences = differences
            minimal_count = 1
        elif key[0] == best_key[0]:
            minimal_count += 1

    warnings: list[str] = []
    if minimal_count > 1:
        warnings.append(WARN_MULTIPLE_MAPPINGS)
    if truncated:
        warnings.append(WARN_MAPPING_TRUNCATED)
    if any(row["status"] == "inverted" and None in (row["assignmentA"], row["assignmentB"]) for row in best_differences):
        warnings.append(WARN_CIP_UNAVAILABLE)

    ordered = sorted(
        best_differences,
        key=lambda row: (
            row["type"],
            row.get("atomIndexA") if row.get("atomIndexA") is not None else -1,
            row.get("atomIndexB") if row.get("atomIndexB") is not None else -1,
            row["status"],
        ),
    )
    return {
        "a": a,
        "b": b,
        "canonicalSmilesA": state_a["canonicalSmiles"],
        "canonicalSmilesB": state_b["canonicalSmiles"],
        "connectivityA": state_a["connectivity"],
        "connectivityB": state_b["connectivity"],
        "sameConnectivity": True,
        "sameIgnoringStereo": True,
        "sameStereo": not ordered,
        "differences": ordered,
        "differenceCount": len(ordered),
        "stereoPresentA": state_a["stereoPresent"],
        "stereoPresentB": state_b["stereoPresent"],
        "mapping": {
            "atomMapAToB": list(best_mapping),
            "isomorphismCount": len(mappings),
            "isomorphismCountTruncated": truncated,
            "minimalCost": best_key[0] if best_key is not None else 0,
            "minimalMappingCount": minimal_count,
            "searchLimit": _STEREO_MAPPING_LIMIT,
        },
        "warnings": sorted_unique(warnings),
        "unspecifiedIsError": False,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
_VALUE_FLAGS = ("--smiles", "--reaction-smiles", "--a", "--b", "--pattern", "--target", "--molblock", "--file")


def _text(positionals: list[str], options: dict[str, Any], flag: str, what: str, example: str) -> str:
    value = options.get(flag)
    if value is not None and value != "":
        return value
    if positionals:
        return " ".join(positionals)
    raise ChemDataError("missing_input", f"missing {what}", hint=f"example: {example}")


def _handle_canonicalize(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    return canonicalize(_text(positionals, options, "--smiles", "SMILES", 'canonicalize --smiles "CCO"'))


def _handle_validate(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    return validate(_text(positionals, options, "--smiles", "SMILES", 'validate --smiles "CCO"'))


def _handle_formula(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    return formula(_text(positionals, options, "--smiles", "SMILES", 'formula --smiles "CCO"'))


def _handle_mass(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    return molecular_mass(_text(positionals, options, "--smiles", "SMILES", 'mass --smiles "CCO"'))


def _handle_inchi(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    return inchi(_text(positionals, options, "--smiles", "SMILES", 'inchi --smiles "CCO"'))


def _reaction_text(positionals: list[str], options: dict[str, Any], example: str) -> str:
    return _text(positionals, options, "--reaction-smiles", "reaction SMILES", example)


def _handle_reaction_canonicalize(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    return reaction_canonicalize(
        _reaction_text(positionals, options, 'reaction-canonicalize --reaction-smiles "CC(=O)O.OCC>>CC(=O)OCC"')
    )


def _handle_reaction_check(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    return reaction_check(
        _reaction_text(positionals, options, 'reaction-check --reaction-smiles "CC(=O)O.OCC>>CC(=O)OCC"')
    )


def _pair(positionals: list[str], options: dict[str, Any], example: str) -> tuple[str, str]:
    a = options.get("--a")
    b = options.get("--b")
    if a and b:
        return a, b
    if len(positionals) >= 2 and not (a or b):
        return positionals[0], positionals[1]
    missing = "--a" if not a else "--b"
    raise ChemDataError("missing_input", f"missing {missing}", hint=f"example: {example}")


def _handle_same_structure(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    a, b = _pair(positionals, options, 'same-structure --a "CCO" --b "OCC"')
    return same_structure(a, b)


def _handle_substructure(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    pattern = options.get("--pattern")
    target = options.get("--target")
    if not pattern or not target:
        raise ChemDataError(
            "missing_input",
            f"missing {'--pattern' if not pattern else '--target'}",
            hint='example: substructure --pattern "c1ccccc1" --target "CC(=O)Oc1ccccc1C(=O)O"',
        )
    return substructure(pattern, target)


def _handle_mcs(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    a, b = _pair(positionals, options, 'mcs --a "CCOC(C)=O" --b "CCNC(C)=O"')
    return mcs(a, b)


def _handle_molblock_to_smiles(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    molblock = options.get("--molblock")
    if not molblock and options.get("--file"):
        from _common import read_text  # noqa: PLC0415

        molblock = read_text(options["--file"], what="molblock file")
    if not molblock:
        raise ChemDataError(
            "missing_input",
            "missing molblock",
            hint="pass --molblock '...' or --file path.mol",
        )
    return molblock_to_smiles(molblock)


def _handle_smiles_to_molblock(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    return smiles_to_molblock(
        _text(positionals, options, "--smiles", "SMILES", 'smiles-to-molblock --smiles "CCO"')
    )


def _handle_stereo_audit(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    return stereo_audit(_text(positionals, options, "--smiles", "SMILES", 'stereo-audit --smiles "C[C@H](O)F"'))


def _handle_stereo_diff(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    a, b = _pair(
        positionals, options, 'stereo-diff --a "C[C@H](O)F" --b "C[C@@H](O)F"'
    )
    return stereo_diff(a, b)


_HANDLERS: dict[str, Callable[[list[str], dict[str, Any]], dict[str, Any]]] = {
    "canonicalize": _handle_canonicalize,
    "validate": _handle_validate,
    "formula": _handle_formula,
    "mass": _handle_mass,
    "inchi": _handle_inchi,
    "reaction-canonicalize": _handle_reaction_canonicalize,
    "reaction-check": _handle_reaction_check,
    "same-structure": _handle_same_structure,
    "substructure": _handle_substructure,
    "mcs": _handle_mcs,
    "molblock-to-smiles": _handle_molblock_to_smiles,
    "smiles-to-molblock": _handle_smiles_to_molblock,
    "stereo-audit": _handle_stereo_audit,
    "stereo-diff": _handle_stereo_diff,
}


def dispatch(argv: list[str]) -> tuple[str, dict[str, Any]]:
    positionals, options = parse_argv(argv, value_flags=_VALUE_FLAGS, bool_flags={"--json"})
    if not positionals:
        raise ChemDataError(
            "missing_input",
            "missing chemistry subcommand",
            hint="subcommands: " + ", ".join(SUBCOMMANDS),
        )
    command = positionals[0].lower()
    if command not in _HANDLERS:
        raise ChemDataError(
            "missing_input",
            f"unknown chemistry subcommand {command!r}",
            hint="subcommands: " + ", ".join(SUBCOMMANDS),
        )
    return command, _HANDLERS[command](positionals[1:], options)


def main_cli(argv: list[str] | None = None) -> int:
    return main(TOOL, dispatch, argv)


if __name__ == "__main__":
    raise SystemExit(main_cli())
