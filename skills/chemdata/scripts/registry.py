"""registry -- paper-level chemical entity registry for the ChemData tools.

One JSON document per paper records the compounds and reactions the agent has
already identified, so later pages can reuse a known structure and label
contradictions surface instead of silently overwriting.  Every command is
idempotent: adding the same compound twice returns status "duplicate" and only
appends new evidence; a label reused for a different structure returns status
"conflict" and keeps both entries.

V0.1.6 adds `build`: derive a whole-paper `compound_registry.json` from the
deterministic Chemical Document Index (`docindex.py`).  That command is zero
model calls; it collects candidate names from the indexed context, resolves them
with the existing OPSIN helper (`name2structure.py`, never re-implemented) and
reports where a printed label is NOT globally unique.

CLI:
    python registry.py add-compound --path registry.json --label 3a \
        --smiles "COc1ccc(C=O)cc1" --page 4 --source figure --json
    python registry.py lookup --path registry.json --label 3a --json
    python registry.py build --index document_index.json --out compound_registry.json --json
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any

from _common import (
    ChemDataError,
    dumps,
    main,
    parse_argv,
    parse_bbox,
    read_bytes,
    read_text,
    require_option,
    sha256_bytes,
    write_bytes,
)
from chemistry import canonicalize

TOOL = "registry"
SCHEMA = "chemdata.registry/1"
COMPOUND_REGISTRY_SCHEMA = "chemdata.compound-registry/1"
SUBCOMMANDS = ("add-compound", "lookup", "add-reaction", "conflicts", "stats", "export", "build")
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


# ---------------------------------------------------------------------------
# V0.1.6: whole-paper compound registry derived from the document index
# ---------------------------------------------------------------------------
_COLLAPSE_WS = re.compile(r"\s+")
_NAME_FORBIDDEN = re.compile(r"\b(?:Scheme|Figure|Table|Chart|Supporting)\b", re.IGNORECASE)
# Prose that can never appear inside a systematic chemical name.  This is the guard that stops
# a sentence ending in "(3a)" from being offered to OPSIN as a compound name.
_PROSE_WORDS = re.compile(
    r"\b(?:the|and|was|were|is|are|to|of|in|with|when|which|that|this|these|those|"
    r"reaction|reactions|results?|products?|compounds?|yields?|from|for|showed|show|"
    r"gave|give|gave|using|used|obtained|because|then|also|can|could|would|should|"
    r"highest|lowest|better|investigation|commence|test|idea|desired|afford|afforded|"
    r"treatment|addition|mixture|solution|according|reported|described|prepared|purified)\b",
    re.IGNORECASE,
)


def _collapse(text: str) -> str:
    return _COLLAPSE_WS.sub(" ", text or "").strip()


def _deterministic_stamp() -> str:
    raw = os.environ.get("SOURCE_DATE_EPOCH")
    if raw and str(raw).strip().isdigit():
        stamp = datetime.fromtimestamp(int(str(raw).strip()), timezone.utc)
        return stamp.isoformat(timespec="seconds").replace("+00:00", "Z")
    return "1970-01-01T00:00:00Z"


def _clean_name(raw: str) -> str | None:
    # PDF extraction keeps typographic ligatures ("triﬂuoromethyl"); OPSIN needs the expanded
    # spelling, so NFKC is applied to the name only (the index keeps the printed text verbatim).
    name = unicodedata.normalize("NFKC", raw or "")
    name = name.replace("\u2032", "'").replace("\u2019", "'")
    name = re.sub(r"[\u2010\u2011\u2012\u2013\u2014\u2212]", "-", name)
    name = _collapse(name).strip(" .,;:-[]")
    if _PROSE_WORDS.search(name):
        return None
    # Trim an unmatched leading fragment such as "phenyl)-methanone" -> "methanone".
    while name.count(")") > name.count("(") and ")" in name:
        name = name[name.find(")") + 1:].strip(" -")
    if len(name) < 4 or len(name) > 160:
        return None
    if not re.search(r"[A-Za-z]{3}", name):
        return None
    if _NAME_FORBIDDEN.search(name):
        return None
    letters = sum(1 for char in name if char.isalpha())
    if letters < 0.5 * len(name):
        return None
    return name


def _candidate_names(index: dict[str, Any], compound: dict[str, Any]) -> list[dict[str, Any]]:
    """Candidate name strings around the printed label, with the page they came from.

    The index's ``nameHints`` are full names recovered from a sentence boundary before a
    ``(3a)`` label; those are trusted first.  Only when a label has no such hint do we fall
    back to scanning the +/-160 character context snippets (which yields name fragments).
    """
    label = str(compound.get("label") or "")
    if not label:
        return []
    found: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(name: str | None, page: int | None) -> None:
        cleaned = _clean_name(name or "")
        if not cleaned or cleaned in seen:
            return
        seen.add(cleaned)
        found.append({"name": cleaned, "page": page})

    primary = compound.get("nameHints") or []
    for hint in primary:
        if isinstance(hint, dict):
            add(str(hint.get("name") or ""), hint.get("page"))
        else:
            add(str(hint), None)
    if found:
        return found[:8]
    pattern = re.compile(
        r"(?P<name>[A-Za-z][A-Za-z0-9\u2032'(),\[\]+\-\u2010-\u2011\u2012\u2013\u2014 ]{3,140}?)"
        r"\s*\(\s*" + re.escape(label) + r"\s*\)"
    )
    for snippet in compound.get("contextSnippets") or []:
        text = snippet.get("text") if isinstance(snippet, dict) else str(snippet)
        page = snippet.get("page") if isinstance(snippet, dict) else None
        for match in pattern.finditer(text or ""):
            add(match.group("name"), page)
    return found[:8]


def _label_pattern(label: str) -> re.Pattern[str]:
    return re.compile(
        r"(?<![A-Za-z0-9.])" + re.escape(label) + r"(?![A-Za-z0-9])"
    )


def _label_sources(index: dict[str, Any], label: str) -> list[dict[str, Any]]:
    pattern = _label_pattern(label)
    sources: list[dict[str, Any]] = []
    for figure in index.get("figures") or []:
        text = " ".join(
            part for part in (figure.get("caption"), figure.get("context")) if part
        )
        if pattern.search(text):
            sources.append(
                {
                    "kind": figure.get("kind"),
                    "id": figure.get("id"),
                    "label": figure.get("label"),
                    "page": figure.get("page"),
                }
            )
    for table in index.get("tables") or []:
        text = " ".join(part for part in (table.get("caption"), table.get("context")) if part)
        if pattern.search(text):
            sources.append(
                {
                    "kind": "table",
                    "id": table.get("id"),
                    "label": table.get("label"),
                    "page": table.get("page"),
                }
            )
    return sources


def _opsin_results(names: list[str]) -> tuple[bool, dict[str, Any], str | None]:
    """Resolve names through the existing OPSIN helper; never re-implement it."""
    if not names:
        return True, {}, None
    try:
        import name2structure  # noqa: PLC0415 - lazy sibling import
    except Exception as exc:  # noqa: BLE001
        return False, {}, "name2structure import failed: {}".format(exc)
    ensure = getattr(name2structure, "_ensure", None)
    if not callable(ensure):
        return False, {}, "name2structure does not expose the batch resolver"
    try:
        results = ensure(names)
    except ChemDataError as exc:
        return False, {}, "{}: {}".format(exc.code, exc.message)
    except Exception as exc:  # noqa: BLE001 - OPSIN/java missing is not a crash
        return False, {}, "{}: {}".format(type(exc).__name__, exc)
    if not isinstance(results, dict):
        return False, {}, "name2structure returned an unexpected payload"
    return True, results, None


def _compound_record(
    index: dict[str, Any],
    compound: dict[str, Any],
    *,
    opsin_available: bool,
    opsin_results: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    label = str(compound.get("label"))
    names = _candidate_names(index, compound)
    name_candidates: list[dict[str, Any]] = []
    structures: dict[str, dict[str, Any]] = {}
    for candidate in names:
        payload = opsin_results.get(candidate["name"]) if opsin_available else None
        if payload is None:
            status = "opsin_unavailable" if not opsin_available else "not_resolved"
        elif payload.get("status") == "ok":
            status = "resolved"
        else:
            status = "unparsed"
        entry: dict[str, Any] = {
            "name": candidate["name"],
            "page": candidate["page"],
            "status": status,
        }
        if payload and payload.get("status") == "ok":
            entry.update(
                {
                    "canonicalSmiles": payload.get("canonicalSmiles"),
                    "formula": payload.get("formula"),
                    "inchiKey": payload.get("inchiKey"),
                }
            )
            key = str(payload.get("canonicalSmiles"))
            group = structures.setdefault(
                key,
                {
                    "canonicalSmiles": key,
                    "formula": payload.get("formula"),
                    "inchiKey": payload.get("inchiKey"),
                    "names": [],
                    "pages": [],
                },
            )
            if candidate["name"] not in group["names"]:
                group["names"].append(candidate["name"])
            if candidate["page"] is not None and candidate["page"] not in group["pages"]:
                group["pages"].append(candidate["page"])
        name_candidates.append(entry)

    sources = _label_sources(index, label)
    pages = [int(page) for page in (compound.get("pages") or [])]
    resolved = len(structures) >= 1
    opsin_status = (
        "resolved"
        if resolved
        else ("opsin_unavailable" if not opsin_available else ("unparsed" if name_candidates else "no_name_candidates"))
    )
    distinct_names = {candidate["name"] for candidate in name_candidates}
    record = {
        "label": label,
        "firstPage": compound.get("firstPage"),
        "pages": pages,
        "occurrenceCount": compound.get("occurrenceCount"),
        "confidence": compound.get("confidence"),
        "nameCandidates": name_candidates,
        "smilesCandidates": [
            dict(structures[key], names=sorted(structures[key]["names"]),
                 pages=sorted(structures[key]["pages"]))
            for key in sorted(structures)
        ],
        "aliases": sorted(distinct_names) if len(distinct_names) >= 2 and len(structures) == 1 else [],
        "sources": sources,
        "opsinStatus": opsin_status,
    }

    conflicts: list[dict[str, Any]] = []
    if len(structures) >= 2:
        conflicts.append(
            {
                "label": label,
                "kind": "structure_conflict",
                "reason": "the same printed label resolved to more than one structure",
                "structures": [
                    {
                        "canonicalSmiles": structures[key]["canonicalSmiles"],
                        "formula": structures[key]["formula"],
                        "names": sorted(structures[key]["names"]),
                    }
                    for key in sorted(structures)
                ],
                "pages": pages,
            }
        )
    if len(distinct_names) >= 2 and len(structures) == 0:
        conflicts.append(
            {
                "label": label,
                "kind": "multiple_names_unverified" if opsin_available else "name_conflict_unverified",
                "reason": (
                    "several names occur next to this label but none resolved to a structure, "
                    "so the names were not compared as structures"
                    if opsin_available
                    else "several names occur next to this label and OPSIN was unavailable"
                ),
                "names": sorted(distinct_names),
            }
        )
    distinct_sources = {(source["kind"], source["id"]) for source in sources}
    if len(distinct_sources) >= 2:
        conflicts.append(
            {
                "label": label,
                "kind": "reused_across_sources",
                "reason": "compound numbers are not globally unique; this label is cited by more "
                          "than one scheme/figure/table",
                "sources": sorted(
                    [source for source in sources if (source["kind"], source["id"]) in distinct_sources],
                    key=lambda source: (source.get("page") or 0, str(source.get("id"))),
                ),
            }
        )
    return record, conflicts


def _build_from_index(options: dict[str, Any]) -> dict[str, Any]:
    index_path = str(
        require_option(
            options,
            "--index",
            what="document index path",
            example="--index document_index.json",
        )
    )
    if not os.path.isfile(index_path):
        raise _fail(
            "document index not found: {}".format(index_path),
            "build it first with: document.py index-build --pdf paper.pdf --out index.json",
        )
    try:
        import docindex  # noqa: PLC0415 - lazy sibling import
    except Exception as exc:  # noqa: BLE001
        raise _fail(
            "cannot import the document-index module: {}".format(exc),
            "run the tool from the skills/chemdata/scripts directory",
        ) from exc
    index = docindex.load_index(index_path)
    use_opsin = not bool(options.get("--no-opsin"))
    max_names = _int_option(options, "--max-names") or 400

    compounds = list(index.get("compounds") or [])
    names: list[str] = []
    for compound in compounds:
        for candidate in _candidate_names(index, compound):
            if candidate["name"] not in names:
                names.append(candidate["name"])
        if len(names) >= max_names:
            break
    names = sorted(names)[:max_names]
    opsin_available, opsin_results, opsin_error = (
        _opsin_results(names) if use_opsin else (False, {}, "OPSIN resolution disabled by --no-opsin")
    )

    records: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    for compound in compounds:
        record, record_conflicts = _compound_record(
            index,
            compound,
            opsin_available=opsin_available,
            opsin_results=opsin_results,
        )
        records.append(record)
        conflicts.extend(record_conflicts)
    records.sort(key=lambda record: (int(record.get("firstPage") or 0), str(record.get("label"))))
    conflicts.sort(key=lambda conflict: (str(conflict.get("label")), str(conflict.get("kind"))))

    payload = {
        "schema": COMPOUND_REGISTRY_SCHEMA,
        "producedAt": _deterministic_stamp(),
        "pdf": index.get("pdf"),
        "index": {
            "path": os.path.abspath(index_path),
            "sha256": sha256_bytes(read_bytes(index_path, what="document index")),
        },
        "opsin": {
            "requested": use_opsin,
            "available": opsin_available,
            "resolvedNames": sum(
                1 for result in opsin_results.values() if result.get("status") == "ok"
            ) if opsin_available else 0,
            "unresolvedNames": sum(
                1 for result in opsin_results.values() if result.get("status") != "ok"
            ) if opsin_available else 0,
            "error": opsin_error,
        },
        "compounds": records,
        "conflicts": conflicts,
        "totals": {
            "labels": len(records),
            "labelsWithResolvedStructure": sum(1 for record in records if record["smilesCandidates"]),
            "labelsWithNameCandidates": sum(1 for record in records if record["nameCandidates"]),
            "conflicts": len(conflicts),
            "structureConflicts": sum(1 for c in conflicts if c["kind"] == "structure_conflict"),
            "reusedAcrossSources": sum(1 for c in conflicts if c["kind"] == "reused_across_sources"),
        },
    }
    out = options.get("--out")
    destination = (
        str(out)
        if out
        else os.path.join(os.path.dirname(os.path.abspath(index_path)), "compound_registry.json")
    )
    body = (dumps(payload) + "\n").encode("utf-8")
    write_bytes(destination, body)
    return {
        "out": os.path.abspath(destination),
        "bytes": len(body),
        "sha256": sha256_bytes(body),
        "opsin": payload["opsin"],
        "totals": payload["totals"],
        "conflicts": conflicts[:20],
        "conflictCount": len(conflicts),
    }


_VALUE_FLAGS = (
    "--path", "--label", "--smiles", "--name", "--page", "--bbox", "--source",
    "--evidence", "--reactants", "--products", "--conditions", "--reaction-id",
    "--index", "--out", "--max-names",
)

_HANDLERS = {
    "add-compound": _add_compound,
    "lookup": _lookup,
    "add-reaction": _add_reaction,
    "conflicts": _conflicts,
    "stats": _stats,
    "export": lambda options: _load(_path_option(options)),
    "build": _build_from_index,
}


def dispatch(argv: list[str]) -> tuple[str, dict[str, Any]]:
    positionals, options = parse_argv(
        argv, value_flags=_VALUE_FLAGS, bool_flags={"--json", "--no-opsin"}
    )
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
