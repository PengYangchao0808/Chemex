"""registry -- paper-level chemical entity registry for the ChemData tools.

One JSON document per paper records the compounds and reactions the agent has
already identified, so later pages can reuse a known structure and label
contradictions surface instead of silently overwriting.  Every command is
idempotent: adding the same compound twice returns status "duplicate" and only
appends new evidence; a label reused for a different structure returns status
"conflict" and keeps both entries.

CLI:
    python registry.py add-compound --path registry.json --label 3a \
        --smiles "COc1ccc(C=O)cc1" --page 4 --source figure --json
    python registry.py lookup --path registry.json --label 3a --json
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any

from _common import (
    ChemDataError,
    dumps,
    main,
    parse_argv,
    parse_bbox,
    read_text,
    require_option,
    write_bytes,
)
from chemistry import canonicalize

TOOL = "registry"
SCHEMA = "chemdata.registry/1"
SUBCOMMANDS = ("add-compound", "lookup", "add-reaction", "conflicts", "stats", "export")
_SOURCES = frozenset({"figure", "scheme", "text", "name"})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _empty_registry() -> dict[str, Any]:
    stamp = _now()
    return {
        "schema": SCHEMA,
        "createdAt": stamp,
        "updatedAt": stamp,
        "compounds": [],
        "reactions": [],
        "conflicts": [],
    }


def _fail(message: str, hint: str) -> ChemDataError:
    return ChemDataError("missing_input", message, hint=hint)


def _load(path: str) -> dict[str, Any]:
    if not os.path.isfile(path):
        return _empty_registry()
    try:
        document = json.loads(read_text(path, what="registry file"))
    except json.JSONDecodeError as exc:
        raise _fail(f"registry file {path} is not valid JSON: {exc}",
                    "fix the JSON or delete the file to start a fresh registry") from exc
    if not isinstance(document, dict):
        raise _fail(f"registry file {path} must contain a JSON object",
                    "delete the file to start a fresh registry")
    if document.get("schema") not in (None, SCHEMA):
        raise _fail(f"registry file {path} has schema {document.get('schema')!r}",
                    f"expected schema {SCHEMA!r}")
    for key in ("compounds", "reactions", "conflicts"):
        if not isinstance(document.get(key), list):
            raise _fail(f"registry section {key!r} is not a list",
                        "delete the file to start a fresh registry")
    template = _empty_registry()
    document.setdefault("schema", SCHEMA)
    document.setdefault("createdAt", template["createdAt"])
    document.setdefault("updatedAt", template["updatedAt"])
    return document


def _save(path: str, document: dict[str, Any]) -> None:
    document["updatedAt"] = _now()
    document["compounds"].sort(
        key=lambda e: (str(e.get("label")), str(e.get("compoundId"))))
    document["reactions"].sort(
        key=lambda e: (str(e.get("reactionSmiles") or ""), str(e.get("reactionId"))))
    document["conflicts"].sort(
        key=lambda e: (str(e.get("label")), str(e.get("existingStructureKey")),
                       str(e.get("newStructureKey"))))
    write_bytes(path, (dumps(document) + "\n").encode("utf-8"))


def _json_argument(options: dict[str, Any], flag: str, what: str) -> Any:
    raw = require_option(options, flag, what=what, example=f"{flag} '<JSON>'")
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise _fail(f"{flag} is not valid JSON: {exc}",
                    f"{flag} takes a JSON list or object, e.g. {flag} '[]'") from exc


def _int_option(options: dict[str, Any], flag: str) -> int | None:
    value = options.get(flag)
    if value is None or value == "":
        return None
    try:
        return int(str(value).strip())
    except ValueError as exc:
        raise _fail(f"{flag} must be an integer, got {value!r}",
                    "pass a 1-based page number, e.g. --page 4") from exc


def _path_option(options: dict[str, Any]) -> str:
    return str(
        require_option(options, "--path", what="registry path", example="--path registry.json")
    )


def _next_id(prefix: str, used: set[str]) -> str:
    index = len(used) + 1
    while f"{prefix}{index}" in used:
        index += 1
    return f"{prefix}{index}"


def _evidence_item(options: dict[str, Any]) -> dict[str, Any]:
    item: dict[str, Any] = {}
    page = _int_option(options, "--page")
    if page is not None:
        item["page"] = page
    source = options.get("--source")
    if source:
        if source not in _SOURCES:
            raise _fail(
                f"unknown source {source!r}",
                "source must be one of: " + ", ".join(sorted(_SOURCES)),
            )
        item["source"] = source
    if options.get("--evidence"):
        item["quote"] = str(options["--evidence"])
    if options.get("--bbox"):
        item["bbox"] = list(parse_bbox(str(options["--bbox"])))
    return item


def _merge_evidence(record: dict[str, Any], item: dict[str, Any]) -> None:
    """Append one evidence item once; keep pages/sources sorted and deduped."""
    if not item:
        return
    evidence = record.setdefault("evidence", [])
    for existing in evidence:
        if existing.get("page") == item.get("page") and existing.get("quote") == item.get("quote"):
            return
    evidence.append(item)
    evidence.sort(
        key=lambda entry: (
            entry.get("page") is None,
            entry.get("page") or 0,
            str(entry.get("quote") or ""),
        )
    )
    record["pages"] = sorted({entry["page"] for entry in evidence if "page" in entry})
    record["sources"] = sorted({entry["source"] for entry in evidence if "source" in entry})


def _add_compound(options: dict[str, Any]) -> dict[str, Any]:
    path = _path_option(options)
    label = str(require_option(options, "--label", what="compound label", example="--label 3a")).strip()
    if not label:
        raise _fail("compound label is empty", "example: --label 3a")
    smiles = str(
        require_option(
            options, "--smiles", what="compound SMILES", example='--smiles "COc1ccc(C=O)cc1"'
        )
    )
    structure_key = canonicalize(smiles)["canonicalSmiles"]
    name = options.get("--name")
    document = _load(path)
    item = _evidence_item(options)
    existing = [entry for entry in document["compounds"] if entry.get("label") == label]
    same = [entry for entry in existing if entry.get("structureKey") == structure_key]
    conflicts: list[dict[str, Any]] = []
    if same:
        record, status = same[0], "duplicate"
        _merge_evidence(record, item)
        if name and not record.get("name"):
            record["name"] = str(name)
    else:
        record = {
            "compoundId": _next_id(
                "C", {str(entry.get("compoundId")) for entry in document["compounds"]}
            ),
            "label": label,
            "structureKey": structure_key,
            "smiles": structure_key,
            "name": str(name) if name else None,
            "pages": [],
            "sources": [],
            "evidence": [],
        }
        _merge_evidence(record, item)
        document["compounds"].append(record)
        status = "conflict" if existing else "new"
        for other in existing:
            conflict = {
                "label": label,
                "existingStructureKey": other.get("structureKey"),
                "newStructureKey": structure_key,
                "pages": sorted(set(other.get("pages") or []) | set(record["pages"])),
            }
            document["conflicts"].append(conflict)
            conflicts.append(conflict)
    _save(path, document)
    return {
        "compoundId": record["compoundId"],
        "label": label,
        "structureKey": structure_key,
        "status": status,
        "conflicts": conflicts,
        "compoundCount": len(document["compounds"]),
    }


def _lookup(options: dict[str, Any]) -> dict[str, Any]:
    document = _load(_path_option(options))
    entries = list(document["compounds"])
    label = options.get("--label")
    if label:
        entries = [entry for entry in entries if entry.get("label") == str(label)]
    smiles = options.get("--smiles")
    if smiles:
        key = canonicalize(str(smiles))["canonicalSmiles"]
        entries = [entry for entry in entries if entry.get("structureKey") == key]
    conflicts = document["conflicts"]
    view: list[dict[str, Any]] = []
    for entry in entries:
        related = [
            conflict
            for conflict in conflicts
            if conflict.get("label") == entry.get("label")
            and entry.get("structureKey")
            in (conflict.get("existingStructureKey"), conflict.get("newStructureKey"))
        ]
        view.append(
            {
                "compoundId": entry.get("compoundId"),
                "label": entry.get("label"),
                "structureKey": entry.get("structureKey"),
                "smiles": entry.get("smiles"),
                "name": entry.get("name"),
                "pages": list(entry.get("pages") or []),
                "sources": list(entry.get("sources") or []),
                "evidenceCount": len(entry.get("evidence") or []),
                "conflictCount": len(related),
            }
        )
    view.sort(key=lambda item: (str(item["label"]), str(item["compoundId"])))
    return {"found": bool(view), "entries": view, "count": len(view)}


def _reaction_side(options: dict[str, Any], flag: str) -> list[dict[str, Any]]:
    raw = _json_argument(options, flag, f"{flag} JSON list")
    if not isinstance(raw, list) or not raw:
        raise _fail(f"{flag} must be a non-empty JSON list",
                    f'example: {flag} \'[{{"smiles":"CCO","label":"1a"}}]\'')
    side: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        if isinstance(item, str):
            smiles, label = item, None
        elif isinstance(item, dict):
            smiles, label = item.get("smiles"), item.get("label")
            if not isinstance(smiles, str) or not smiles.strip():
                raise _fail(
                    f"{flag}[{index}] needs a non-empty 'smiles' string",
                    f'example: {flag} \'[{{"smiles":"CCO","label":"1a"}}]\'',
                )
            if label is not None and not isinstance(label, str):
                label = str(label)
        else:
            raise _fail(
                f"{flag}[{index}] must be a SMILES string or an object with 'smiles'",
                f'example: {flag} \'[{{"smiles":"CCO","label":"1a"}}]\'',
            )
        side.append({"smiles": canonicalize(smiles)["canonicalSmiles"], "label": label})
    return side


def _reaction_key(
    reactants: list[dict[str, Any]], products: list[dict[str, Any]]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    return (
        tuple(sorted(str(item.get("smiles")) for item in reactants)),
        tuple(sorted(str(item.get("smiles")) for item in products)),
    )


def _add_reaction(options: dict[str, Any]) -> dict[str, Any]:
    path = _path_option(options)
    reactants = _reaction_side(options, "--reactants")
    products = _reaction_side(options, "--products")
    conditions: list[Any] = []
    if options.get("--conditions"):
        raw_conditions = _json_argument(options, "--conditions", "--conditions JSON")
        if not isinstance(raw_conditions, list):
            raise _fail("--conditions must be a JSON list", 'example: --conditions \'["EtOH", "reflux"]\'')
        conditions = raw_conditions
    document = _load(path)
    item = _evidence_item(options)
    key = _reaction_key(reactants, products)
    duplicate = next(
        (
            entry
            for entry in document["reactions"]
            if _reaction_key(entry.get("reactants") or [], entry.get("products") or []) == key
        ),
        None,
    )
    if duplicate is not None:
        reaction_id, status = duplicate["reactionId"], "duplicate"
        _merge_evidence(duplicate, item)
    else:
        existing_ids = {str(entry.get("reactionId")) for entry in document["reactions"]}
        reaction_id = options.get("--reaction-id")
        if reaction_id:
            reaction_id = str(reaction_id)
            if reaction_id in existing_ids:
                raise _fail(
                    f"reaction id {reaction_id!r} is already used by a different reaction",
                    "omit --reaction-id to auto-generate the next free id",
                )
        else:
            reaction_id = _next_id("R", existing_ids)
        record = {
            "reactionId": reaction_id,
            "reactants": reactants,
            "products": products,
            "conditions": conditions,
            "reactionSmiles": ".".join(sorted(str(entry["smiles"]) for entry in reactants))
            + ">>"
            + ".".join(sorted(str(entry["smiles"]) for entry in products)),
            "pages": [],
            "sources": [],
            "evidence": [],
        }
        _merge_evidence(record, item)
        document["reactions"].append(record)
        status = "new"
    _save(path, document)
    return {
        "reactionId": reaction_id,
        "status": status,
        "reactionCount": len(document["reactions"]),
    }


def _conflicts(options: dict[str, Any]) -> dict[str, Any]:
    document = _load(_path_option(options))
    conflicts = sorted(
        document["conflicts"],
        key=lambda entry: (
            str(entry.get("label")),
            str(entry.get("existingStructureKey")),
            str(entry.get("newStructureKey")),
        ),
    )
    by_structure: dict[str, list[dict[str, Any]]] = {}
    for entry in document["compounds"]:
        by_structure.setdefault(str(entry.get("structureKey")), []).append(
            {"label": entry.get("label"), "compoundId": entry.get("compoundId")}
        )
    structure_conflicts: list[dict[str, Any]] = []
    for structure_key, members in by_structure.items():
        labels = sorted({str(member["label"]) for member in members})
        if len(labels) > 1:
            structure_conflicts.append(
                {
                    "structureKey": structure_key,
                    "labels": labels,
                    "compoundIds": sorted(str(member["compoundId"]) for member in members),
                }
            )
    structure_conflicts.sort(key=lambda group: str(group["structureKey"]))
    return {
        "conflictCount": len(conflicts),
        "conflicts": conflicts,
        "labelConflicts": len(conflicts),
        "structureConflicts": structure_conflicts,
    }


def _stats(options: dict[str, Any]) -> dict[str, Any]:
    document = _load(_path_option(options))
    pages: set[int] = set()
    for entry in document["compounds"] + document["reactions"]:
        pages.update(int(page) for page in (entry.get("pages") or []))
    labels = {
        str(entry.get("label"))
        for entry in document["compounds"]
        if entry.get("label") is not None
    }
    return {
        "compoundCount": len(document["compounds"]),
        "reactionCount": len(document["reactions"]),
        "conflictCount": len(document["conflicts"]),
        "pages": sorted(pages),
        "labelCount": len(labels),
    }


_VALUE_FLAGS = (
    "--path", "--label", "--smiles", "--name", "--page", "--bbox", "--source",
    "--evidence", "--reactants", "--products", "--conditions", "--reaction-id",
)

_HANDLERS = {
    "add-compound": _add_compound,
    "lookup": _lookup,
    "add-reaction": _add_reaction,
    "conflicts": _conflicts,
    "stats": _stats,
    "export": lambda options: _load(_path_option(options)),
}


def dispatch(argv: list[str]) -> tuple[str, dict[str, Any]]:
    positionals, options = parse_argv(argv, value_flags=_VALUE_FLAGS)
    if not positionals:
        raise _fail("missing registry subcommand", "subcommands: " + ", ".join(SUBCOMMANDS))
    command = positionals[0].lower()
    if command not in _HANDLERS:
        raise _fail(
            f"unknown registry subcommand {command!r}",
            "subcommands: " + ", ".join(SUBCOMMANDS),
        )
    return command, _HANDLERS[command](options)


def main_cli(argv: list[str] | None = None) -> int:
    return main(TOOL, dispatch, argv)


if __name__ == "__main__":
    raise SystemExit(main_cli())
