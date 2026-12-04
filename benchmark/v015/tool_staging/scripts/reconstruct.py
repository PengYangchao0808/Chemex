"""reconstruct -- deterministic R-group reaction reconstruction (wraps rgroup.py).

Accepts a Markush reaction template as JSON (bare SMILES strings or
`{"smiles": ..., "label": ...}` objects), replaces every dummy atom with the
supplied substituent, and returns canonical concrete reactants/products.  The
chemistry is delegated to `rgroup.py`; this module only owns the JSON contract,
label normalisation and batch/validation bookkeeping.

Substituent keys are normalised: "1", "R1", "r1", "[*:1]" and "[1*]" all mean
label 1.  A molecule with exactly one unlabelled dummy (`*`) maps to key "1";
several unlabelled dummies in one molecule are ambiguous and raise `cannot_map`.

CLI:
    python reconstruct.py assemble --template '{"reactants":["*C(=O)O"],"products":["*C(=O)OC"]}' \
        --substituents '{"1":"c1ccccc1"}' --json
"""

from __future__ import annotations

import json
import re
from typing import Any

from rdkit import Chem

from _common import ChemDataError, main, parse_argv, require_option, sorted_unique
from rgroup import _canonical, _dummy_label, _mol, expand, reverse_rgroup

TOOL = "reconstruct"
SUBCOMMANDS = ("assemble", "assemble-batch", "check", "derive", "stats")
METHOD = "chemdata_reconstruct/1"
_SIDES = ("reactants", "products")
_ALL_SIDES = ("reactants", "agents", "products")
_MAP_KEY = re.compile(r"^\[\s*\*:\s*(\d+)\s*\]$")
_ISOTOPE_KEY = re.compile(r"^\[\s*(\d+)\s*\*\s*\]$")
_NUMBER_KEY = re.compile(r"^(?:[Rr])?(\d+)$")
_BARE_KEY = frozenset({"r", "*", "[*]"})
_OBJECT_HINT = '{"reactants":["..."],"products":["..."]}'


def _coerce_object(value: Any, what: str) -> dict[str, Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ChemDataError("missing_input", f"{what} is not valid JSON: {exc}",
                                hint=f"{what} must be a JSON object, e.g. {_OBJECT_HINT}") from exc
    if not isinstance(value, dict):
        raise ChemDataError("missing_input", f"{what} must be a JSON object",
                            hint=f"{what} must be a JSON object, e.g. {_OBJECT_HINT}")
    return value


def _json_object(options: dict[str, Any], flag: str, what: str) -> dict[str, Any]:
    raw = require_option(options, flag, what=what, example=f"{flag} '<JSON object>'")
    return _coerce_object(raw, what)


def _parse_side(items: Any, side: str) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        raise ChemDataError("missing_input", f"template '{side}' must be a JSON list",
                            hint=f'example: "{side}": [{{"smiles": "[*:1]C(=O)O", "label": "1"}}]')
    parsed: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        if isinstance(item, str):
            smiles, label = item, None
        elif isinstance(item, dict):
            smiles, label = item.get("smiles"), item.get("label")
            if not isinstance(smiles, str) or not smiles.strip():
                raise ChemDataError("missing_input",
                                    f"template {side}[{index}] needs a non-empty 'smiles' string",
                                    hint='example: {"smiles": "[*:1]C(=O)O", "label": "1"}')
            if label is not None and not isinstance(label, str):
                label = str(label)
        else:
            raise ChemDataError("missing_input",
                                f"template {side}[{index}] must be a SMILES string or an object",
                                hint='example: {"smiles": "[*:1]C(=O)O", "label": "1"}')
        parsed.append({"smiles": smiles, "label": label,
                       "mol": _mol(smiles, what=f"template {side}[{index}] SMILES")})
    return parsed


def _template(raw: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    parsed: dict[str, list[dict[str, Any]]] = {}
    for side in _ALL_SIDES:
        items = raw.get(side)
        if items is None:
            if side == "agents":
                parsed[side] = []
                continue
            raise ChemDataError("missing_input", f"template is missing '{side}'",
                                hint=f"template shape: {_OBJECT_HINT}")
        if side in _SIDES and (not isinstance(items, list) or not items):
            raise ChemDataError("missing_input", f"template '{side}' must be a non-empty JSON list",
                                hint=f"template shape: {_OBJECT_HINT}")
        parsed[side] = _parse_side(items, side)
    return parsed


def _reaction_text(template: dict[str, list[dict[str, Any]]]) -> str:
    reactants = ".".join(item["smiles"] for item in template["reactants"])
    products = ".".join(item["smiles"] for item in template["products"])
    if template["agents"]:
        agents = ".".join(item["smiles"] for item in template["agents"])
        return f"{reactants}>{agents}>{products}"
    return f"{reactants}>>{products}"


def _display_label(label: str) -> str:
    """'R1' -> '1', 'R' -> 'R', '1' -> '1' (the key the agent should pass)."""
    if label.isdigit():
        return label
    if label.startswith("R") and label[1:].isdigit():
        return label[1:]
    return label


def _label_sort_key(label: str) -> tuple[int, int, str]:
    text = str(label)
    return (0, int(text), text) if text.isdigit() else (1, 0, text)


def _effective_labels(mol: Chem.Mol) -> tuple[list[tuple[str, list[str]]], int, bool]:
    """Return [(raw_label, [candidate keys])], unlabelled count and ambiguity.

    `raw_label` is `rgroup._dummy_label` output ("R1", "R"); a molecule whose only
    dummy is unlabelled may be addressed as "1" (documented) or "R", so both are
    candidate keys and the first is preferred.
    """
    dummies = [atom for atom in mol.GetAtoms() if atom.GetAtomicNum() == 0]
    raw_labels = [_dummy_label(atom) for atom in dummies]
    unlabelled = sum(1 for label in raw_labels if label == "R")
    if len(dummies) == 1:
        raw_label = raw_labels[0]
        candidates = ["R1", "R"] if raw_label == "R" else [raw_label]
        return ([(raw_label, candidates)], unlabelled, False)
    if unlabelled:
        return ([(label, [label]) for label in raw_labels], unlabelled, True)
    return ([(label, [label]) for label in raw_labels], 0, False)


def _normalise_key(key: str) -> str:
    """Normalise one substituent key to the internal 'R<n>' / 'R' label form."""
    text = str(key).strip()
    if not text:
        raise ChemDataError("cannot_map", "empty substituent key",
                            hint='keys are R-group labels: "1", "R1", "[*:1]"')
    match = _MAP_KEY.match(text) or _ISOTOPE_KEY.match(text)
    if match:
        return f"R{match.group(1)}"
    if text.lower() in _BARE_KEY:
        return "R"
    match = _NUMBER_KEY.match(text)
    if match:
        return f"R{match.group(1)}"
    raise ChemDataError("cannot_map", f"cannot interpret substituent key {key!r}",
                        hint='use "1"/"R1"/"[*:1]" for label 1 and "R"/"[*]" for one dummy')


def _normalise_substituents(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise ChemDataError("missing_input", "substituents must be a JSON object mapping "
                            "labels to SMILES", hint='example: {"1":"c1ccccc1","2":"CC"}')
    normalised: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(value, str) or not value.strip():
            raise ChemDataError("missing_input", f"substituent {key!r} must be a non-empty "
                                "SMILES string", hint='example: {"1":"c1ccccc1"}')
        text = value.strip()
        if text == "H":  # a bare hydrogen atom is only valid as the SMILES "[H]"
            text = "[H]"
        internal = _normalise_key(key)
        if internal in normalised and normalised[internal] != text:
            raise ChemDataError("cannot_map", f"keys {key!r} and another key map to label "
                                f"{_display_label(internal)!r} with different SMILES",
                                hint="pass each R-group label exactly once")
        normalised[internal] = text
    return normalised


def _build_groups(
    template: dict[str, list[dict[str, Any]]], substituents: dict[str, str]
) -> dict[str, str]:
    """Map rgroup.py raw labels to substituent SMILES; raise on unmapped labels."""
    groups: dict[str, str] = {}
    missing: list[str] = []
    for side in _ALL_SIDES:
        for index, item in enumerate(template[side]):
            pairs, _unlabelled, ambiguous = _effective_labels(item["mol"])
            if not pairs:
                continue
            if ambiguous:
                raise ChemDataError(
                    "cannot_map", f"template {side}[{index}] has several unlabelled dummies, "
                    "so their substituents cannot be mapped unambiguously",
                    hint="rewrite the template with labelled attachment points: [*:1], [*:2], ...")
            for raw_label, candidates in pairs:
                value = next((substituents[c] for c in candidates if c in substituents), None)
                if value is None:
                    missing.append(candidates[0])
                elif raw_label in groups and groups[raw_label] != value:
                    raise ChemDataError("cannot_map", f"conflicting substituent values for "
                                        f"label {_display_label(candidates[0])!r}",
                                        hint="the same template label is used twice with "
                                        "two different SMILES")
                else:
                    groups[raw_label] = value
    if missing:
        labels = ", ".join(sorted(set(missing), key=_label_sort_key))
        raise ChemDataError(
            "cannot_map", f"missing substituent for label(s): {labels}",
            hint='pass --substituents \'{"1":"...","2":"..."}\' for every template label',
        )
    return groups


def _canonical_list(items: list[dict[str, Any]]) -> list[str]:
    canonical: list[str] = []
    for item in items:
        smiles = item.get("canonicalSmiles")
        if smiles:
            canonical.append(_canonical(_mol(smiles, what="assembled SMILES")))
    return canonical


def _dummy_count(template: dict[str, list[dict[str, Any]]]) -> int:
    return sum(
        len([atom for atom in item["mol"].GetAtoms() if atom.GetAtomicNum() == 0])
        for side in _ALL_SIDES
        for item in template[side]
    )


def assemble(template: dict[str, Any], substituents: Any) -> dict[str, Any]:
    parsed = _template(template)
    normalised = _normalise_substituents(substituents)
    expanded = expand(_reaction_text(parsed), _build_groups(parsed, normalised))
    reactants = _canonical_list(expanded["reactants"])
    products = _canonical_list(expanded["products"])
    problems = list(expanded["problems"])
    data: dict[str, Any] = {
        "template": template,
        "substituents": dict(sorted((str(k), str(v)) for k, v in substituents.items())),
        "reactants": reactants, "products": products, "reactionSmiles": None,
        "valid": not problems, "problems": problems,
        "dummiesReplaced": _dummy_count(parsed), "method": METHOD,
    }
    if parsed["agents"]:
        data["agents"] = _canonical_list(expanded["agents"])
    if not problems:
        if parsed["agents"]:
            data["reactionSmiles"] = ">".join(
                ".".join(side) for side in (reactants, data["agents"], products)
            )
        else:
            data["reactionSmiles"] = ".".join(reactants) + ">>" + ".".join(products)
    return data


def check(template: dict[str, Any], substituents: Any, concrete: dict[str, Any]) -> dict[str, Any]:
    assembled = assemble(template, substituents)
    parsed_concrete = _template(concrete)
    concrete_sides = {side: sorted(_canonical(item["mol"]) for item in parsed_concrete[side])
                      for side in _SIDES}
    assembled_sides = {side: sorted(assembled[side]) for side in _SIDES}
    differences = [
        {"side": side, "expected": concrete_sides[side], "actual": assembled_sides[side]}
        for side in _SIDES if assembled_sides[side] != concrete_sides[side]
    ]
    return {"consistent": bool(not differences and assembled["valid"]),
            "assembled": assembled_sides, "concrete": concrete_sides,
            "differences": differences}


def _remove_dummies(mol: Chem.Mol) -> Chem.Mol:
    editable = Chem.RWMol(mol)
    for index in sorted((atom.GetIdx() for atom in mol.GetAtoms() if atom.GetAtomicNum() == 0),
                        reverse=True):
        editable.RemoveAtom(index)
    return editable.GetMol()


def _core_candidates(
    parsed_concrete: dict[str, list[dict[str, Any]]], side: str, reduced: Chem.Mol
) -> list[tuple[int, dict[str, Any]]]:
    return [
        (index, item) for index, item in enumerate(parsed_concrete[side])
        if item["mol"].HasSubstructMatch(reduced)
    ]


def derive(template: dict[str, Any], concrete: dict[str, Any]) -> dict[str, Any]:
    parsed = _template(template)
    parsed_concrete = _template(concrete)
    substituents: dict[str, str] = {}
    matches: list[dict[str, Any]] = []
    warnings: list[str] = []
    found_dummy = False
    for side in _SIDES:
        for index, item in enumerate(parsed[side]):
            pairs, _unlabelled, ambiguous = _effective_labels(item["mol"])
            if not pairs:
                continue
            found_dummy = True
            if ambiguous:
                raise ChemDataError(
                    "cannot_map",
                    f"template {side}[{index}] has several unlabelled dummies, so the "
                    "concrete substituents cannot be assigned to them",
                    hint="rewrite the template with labelled attachment points: [*:1], [*:2], ...",
                )
            raw_to_effective = {raw: candidates[0] for raw, candidates in pairs}
            reduced = _remove_dummies(item["mol"])
            if reduced.GetNumAtoms() == 0:
                warnings.append(f"only_dummies:{side}[{index}]")
                continue
            candidates = _core_candidates(parsed_concrete, side, reduced)
            if not candidates:
                warnings.append(f"no_core_match:{side}[{index}]")
                continue
            if len(candidates) > 1:
                warnings.append(f"multiple_core_matches:{side}[{index}]")
            concrete_index, concrete_item = candidates[0]
            reversed_result = reverse_rgroup(_canonical(concrete_item["mol"]), item["smiles"])
            if reversed_result["matchCount"] > 1:
                warnings.append(f"ambiguous_rgroup_assignment:{side}[{index}]")
            for entry in reversed_result["rgroups"]:
                effective = raw_to_effective.get(str(entry["label"]), str(entry["label"]))
                display = _display_label(effective)
                value = "[H]" if entry["isHydrogen"] else entry["groupSmiles"]
                if value is None:
                    warnings.append(f"no_substituent:{side}[{index}]:{display}")
                    continue
                matches.append({"side": side, "label": display, "templateIndex": index,
                                "concreteIndex": concrete_index,
                                "isHydrogen": bool(entry["isHydrogen"]),
                                "substituentSmiles": value})
                if effective in substituents and substituents[effective] != value:
                    warnings.append(f"conflicting_substituent:{display}")
                else:
                    substituents.setdefault(effective, value)
    if not found_dummy:
        warnings.append("template_has_no_dummies")
    ordered = sorted(((_display_label(key), value) for key, value in substituents.items()),
                     key=lambda item: _label_sort_key(item[0]))
    return {"substituents": dict(ordered), "matches": matches,
            "warnings": sorted_unique(warnings)}


def stats(template: dict[str, Any]) -> dict[str, Any]:
    parsed = _template(template)
    dummy_count = unlabelled = 0
    ambiguous = False
    labels: list[str] = []
    for side in _ALL_SIDES:
        for item in parsed[side]:
            pairs, count, is_ambiguous = _effective_labels(item["mol"])
            dummy_count += len(pairs)
            unlabelled += count
            ambiguous = ambiguous or is_ambiguous
            labels.extend(_display_label(candidates[0]) for _, candidates in pairs)
    sorted_labels = sorted(set(labels), key=_label_sort_key)
    if ambiguous:
        hint = ("several unlabelled dummies: rewrite them as [*:1], [*:2], ... so each "
                "substituent key maps to exactly one attachment point")
    elif dummy_count == 0:
        hint = "template has no dummy atoms; assemble passes every molecule through unchanged"
    else:
        hint = "pass --substituents keyed by label, e.g. " + ", ".join(sorted_labels)
    return {"dummyCount": dummy_count, "labels": sorted_labels,
            "unlabeledDummyCount": unlabelled, "ambiguous": ambiguous, "hint": hint}


def _handle_assemble(options: dict[str, Any]) -> dict[str, Any]:
    return assemble(_json_object(options, "--template", "template"),
                    _json_object(options, "--substituents", "substituents"))


def _handle_assemble_batch(options: dict[str, Any]) -> dict[str, Any]:
    raw = require_option(options, "--cases", what="cases JSON",
                         example="--cases cases.json (JSON list of cases)")
    try:
        cases = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ChemDataError("missing_input", f"--cases is not valid JSON: {exc}",
                            hint="pass a JSON list of {id, template, substituents} objects") from exc
    if not isinstance(cases, list) or not cases:
        raise ChemDataError("missing_input", "--cases must be a non-empty JSON list",
                            hint="pass a JSON list of {id, template, substituents} objects")
    results: list[dict[str, Any]] = []
    ok_count = 0
    for index, case in enumerate(cases):
        case_id = case.get("id") if isinstance(case, dict) else None
        result: dict[str, Any] = {"id": case_id, "reactants": [], "products": [],
                                  "reactionSmiles": None, "valid": False, "problems": []}
        try:
            if not isinstance(case, dict):
                raise ChemDataError("missing_input", f"cases[{index}] must be a JSON object",
                                    hint="each case: {id, template, substituents}")
            assembled = assemble(_coerce_object(case.get("template"), f"cases[{index}].template"),
                                 _coerce_object(case.get("substituents"),
                                                f"cases[{index}].substituents"))
            result.update({"reactants": assembled["reactants"],
                           "products": assembled["products"],
                           "reactionSmiles": assembled["reactionSmiles"],
                           "valid": assembled["valid"], "problems": assembled["problems"]})
        except ChemDataError as exc:
            result["problems"] = [{"side": "case", "index": index, "message": exc.message}]
            result["error"] = exc.to_dict()
        except Exception as exc:  # noqa: BLE001 - one bad case never kills the batch
            message = f"{type(exc).__name__}: {exc}"
            result["problems"] = [{"side": "case", "index": index, "message": message}]
            result["error"] = {"code": "internal_error", "message": message}
        if result["valid"]:
            ok_count += 1
        results.append(result)
    return {"results": results, "okCount": ok_count, "failedCount": len(results) - ok_count}


def _handle_check(options: dict[str, Any]) -> dict[str, Any]:
    return check(_json_object(options, "--template", "template"),
                 _json_object(options, "--substituents", "substituents"),
                 _json_object(options, "--concrete", "concrete reaction"))


def _handle_derive(options: dict[str, Any]) -> dict[str, Any]:
    return derive(_json_object(options, "--template", "template"),
                  _json_object(options, "--concrete", "concrete reaction"))


_VALUE_FLAGS = ("--template", "--substituents", "--concrete", "--cases")

_HANDLERS = {
    "assemble": _handle_assemble,
    "assemble-batch": _handle_assemble_batch,
    "check": _handle_check,
    "derive": _handle_derive,
    "stats": lambda options: stats(_json_object(options, "--template", "template")),
}


def dispatch(argv: list[str]) -> tuple[str, dict[str, Any]]:
    positionals, options = parse_argv(argv, value_flags=_VALUE_FLAGS)
    if not positionals:
        raise ChemDataError("missing_input", "missing reconstruct subcommand",
                            hint="subcommands: " + ", ".join(SUBCOMMANDS))
    command = positionals[0].lower()
    if command not in _HANDLERS:
        raise ChemDataError("missing_input", f"unknown reconstruct subcommand {command!r}",
                            hint="subcommands: " + ", ".join(SUBCOMMANDS))
    return command, _HANDLERS[command](options)


def main_cli(argv: list[str] | None = None) -> int:
    return main(TOOL, dispatch, argv)


if __name__ == "__main__":
    raise SystemExit(main_cli())
