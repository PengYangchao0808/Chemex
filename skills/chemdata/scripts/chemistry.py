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
