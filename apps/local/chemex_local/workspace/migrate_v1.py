"""V1 ``ReviewPackage`` -> V2 ``Paper``/``Reaction`` migration.

Frozen rules (TASKBOOK 3.1, docs/chemex-v2/verification/p05-anchors.md):

* one V1 experiment becomes exactly one V2 reaction; several outcomes stay on
  that reaction;
* a V1 measure already *is* the V2 ``Qty`` shape (``raw``/``operator``/``value``/
  ``range``/``unit``), so it is copied — never recomputed — which is what keeps
  ``n.r.`` from turning into ``0``;
* only structures V1 already linked may become structure fields. V1 links none
  for p05, so participants are created as ``unresolved`` slots with the evidence
  that mentions them, and SMILES that appear only in evidence text stay in the
  evidence ``quote``;
* V1 templates carry a label but no molblock, so ``Paper.templates`` is ``[]``
  and ``Reaction.template_ref`` is ``null`` — a molblock is never synthesised;
* ``source_crops`` is ``[]`` (no PDF was imported);
* V1 anchors without pagination become ``{kind:"seed_row", sheet, row, cell}``
  with ``cell`` only when V1 supplied one; the row/sheet/entry are kept verbatim.

Nothing in this module invents a chemical fact: absent data is expressed as
``state: "not_reported"`` / ``"unresolved"`` plus the V1 flag that explains it.
"""

from __future__ import annotations

from typing import Any

from .hashing import encode_reaction_id, encode_component, utc_now
from .paths import is_safe_segment

__all__ = [
    "MIGRATION_RULE_VERSION",
    "migrate_package",
    "migrate_paper",
    "migrate_reaction",
    "portable_id",
]

SCHEMA_VERSION = "2.0.0"
MIGRATION_RULE_VERSION = "v1-migration/1.0.0"

_MEASURE_OPERATORS = frozenset(["=", "<", ">", "<=", ">=", "~", "range", "not_reported"])
_YIELD_BASES = frozenset(["isolated", "nmr", "crude", "lcms", "unknown", "not_reported"])
_YIELD_SCOPES = frozenset(["single_step", "sequence", "global", "not_reported"])
_SOURCE_KINDS = {"table": "workbook", "pdf": "main", "si": "si", "figure": "figure", "text": "other", "other": "other"}


def portable_id(raw: object, *, kind: str = "id") -> str:
    """Deterministically turn a V1 id into a portable path segment.

    A value that is already a portable segment is kept verbatim (so ``p05`` stays
    ``p05``); anything else is percent-encoded exactly like ``reaction_id``
    components, which makes the mapping collision-free for distinct inputs.
    """
    if not isinstance(raw, str) or not raw:
        raise ValueError(f"V1 {kind} must be a non-empty string, got {raw!r}")
    return raw if is_safe_segment(raw) else encode_component(raw)


def _field(state: str, value: Any, evidence_ids: list[str], origin: str = "experiment") -> dict[str, Any]:
    return {"state": state, "value": value, "evidence_ids": list(evidence_ids), "origin": origin}


def _not_reported(evidence_ids: list[str]) -> dict[str, Any]:
    return _field("not_reported", None, evidence_ids)


def _qty(measure: object) -> dict[str, Any] | None:
    """Copy a V1 ``measure`` into a V2 ``Qty`` without touching the numbers."""
    if not isinstance(measure, dict) or not isinstance(measure.get("raw"), str):
        return None
    operator = measure.get("operator")
    if operator not in _MEASURE_OPERATORS:
        operator = "=" if isinstance(measure.get("value"), (int, float)) else "not_reported"
    range_value = measure.get("range")
    normalized_range = None
    if isinstance(range_value, dict) and isinstance(range_value.get("min"), (int, float)):
        if isinstance(range_value.get("max"), (int, float)):
            normalized_range = {"min": range_value["min"], "max": range_value["max"]}
            operator = "range"
    return {
        "raw": measure["raw"],
        "operator": operator,
        "value": measure.get("value") if isinstance(measure.get("value"), (int, float)) else None,
        "range": normalized_range,
        "unit": measure.get("unit") if isinstance(measure.get("unit"), str) else None,
    }


def _qty_field(measure: object, evidence_ids: list[str]) -> dict[str, Any]:
    quantity = _qty(measure)
    if quantity is None:
        return _not_reported(evidence_ids)
    return _field("reported", quantity, evidence_ids)


def _source_kind(raw_kind: object, path: str) -> str:
    kind = _SOURCE_KINDS.get(str(raw_kind), "other")
    if kind == "main" and "si" in path.lower().rsplit("/", 1)[-1]:
        return "si"
    return kind


def _migrate_sources(package: dict[str, Any]) -> list[dict[str, Any]]:
    meta = package.get("meta") or {}
    coverage = {entry.get("sourceId"): entry for entry in package.get("coverage") or [] if isinstance(entry, dict)}
    sources: list[dict[str, Any]] = []
    used: set[str] = set()
    for index, source_file in enumerate(meta.get("sourceFiles") or []):
        if not isinstance(source_file, dict):
            continue
        path = source_file.get("path") if isinstance(source_file.get("path"), str) else f"source_{index}"
        kind = _source_kind(source_file.get("kind"), path)
        base = f"src_{kind}"
        source_id = base if base not in used else f"{base}_{index}"
        used.add(source_id)
        pages = source_file.get("pages")
        page_count = len(pages) if isinstance(pages, list) and pages else None
        cover = coverage.get(source_id)
        if page_count is None and isinstance(cover, dict):
            span = cover.get("pages") or {}
            if isinstance(span.get("from"), int) and isinstance(span.get("to"), int):
                page_count = span["to"] - span["from"] + 1
        sha256 = source_file.get("sha256")
        sources.append(
            {
                "source_id": source_id,
                "kind": kind,
                "label": path,
                "sha256": sha256 if isinstance(sha256, str) else None,
                "media_id": None,
                "page_count": page_count,
            }
        )
    return sources


def _evidence_index(package: dict[str, Any], sources: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Map V1 evidenceId -> V2 Evidence (all of them; reactions pick a subset)."""
    by_label = {source["label"]: source["source_id"] for source in sources}
    by_basename = {source["label"].rsplit("/", 1)[-1]: source["source_id"] for source in sources}
    index: dict[str, dict[str, Any]] = {}
    for entry in package.get("evidence") or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("evidenceId"), str):
            continue
        anchor = entry.get("anchor") or {}
        source_path = anchor.get("sourcePath") if isinstance(anchor.get("sourcePath"), str) else None
        source_id = None
        if source_path:
            source_id = by_label.get(source_path) or by_basename.get(source_path.rsplit("/", 1)[-1])
        if isinstance(anchor.get("sheet"), str) and isinstance(anchor.get("row"), int):
            v2_anchor: dict[str, Any] = {
                "kind": "seed_row",
                "sheet": anchor["sheet"],
                "row": anchor["row"],
                "cell": anchor.get("cell") if isinstance(anchor.get("cell"), str) else None,
            }
        elif isinstance(anchor.get("page"), int):
            bbox = anchor.get("bbox")
            v2_anchor = {
                "kind": "page",
                "page": anchor["page"],
                "bbox": bbox if isinstance(bbox, list) and len(bbox) == 4 else None,
            }
        else:
            v2_anchor = {
                "kind": "unresolved",
                "source_label": source_path or (entry.get("kind") if isinstance(entry.get("kind"), str) else "unknown"),
            }
        index[entry["evidenceId"]] = {
            "evidence_id": entry["evidenceId"],
            "source_id": source_id,
            "anchor": v2_anchor,
            "quote": entry.get("text") if isinstance(entry.get("text"), str) else None,
            "entry_label": anchor.get("entry") if isinstance(anchor.get("entry"), str) else None,
        }
    return index


def migrate_paper(
    package: dict[str, Any],
    *,
    project_id: str,
    paper_id: str,
) -> dict[str, Any]:
    """Build the V2 ``Paper`` for a V1 package."""
    meta = package.get("meta") or {}
    title = meta.get("title")
    if not isinstance(title, str) or not title.strip():
        # The V1 package has no title field; do not fabricate one from notes.
        title = f"Paper {paper_id}"
    return {
        "project_id": project_id,
        "paper_id": paper_id,
        "schema_version": SCHEMA_VERSION,
        "title": title,
        "doi": meta.get("doi") if isinstance(meta.get("doi"), str) else None,
        "journal": meta.get("journal") if isinstance(meta.get("journal"), str) else None,
        "year": meta.get("year") if isinstance(meta.get("year"), int) else None,
        "corresponding_authors": [
            author for author in meta.get("correspondingAuthors") or [] if isinstance(author, str)
        ],
        "sources": _migrate_sources(package),
        # V1 templates carry no molblock: keep the paper template-free (anchors doc #3).
        "templates": [],
    }


def _migrate_conditions(conditions: dict[str, Any], evidence_ids: list[str]) -> dict[str, Any]:
    migrated: dict[str, Any] = {
        "temperature": _qty_field(conditions.get("temperature"), evidence_ids),
        "time": _qty_field(conditions.get("time"), evidence_ids),
        "concentration": _qty_field(conditions.get("concentration"), evidence_ids),
    }
    atmosphere = conditions.get("atmosphere")
    migrated["atmosphere"] = (
        _field("reported", atmosphere, evidence_ids) if isinstance(atmosphere, str) else _not_reported(evidence_ids)
    )
    migrated["scale"] = _qty_field(conditions.get("scale"), evidence_ids)

    solvents = []
    for solvent in conditions.get("solvent") or []:
        if not isinstance(solvent, dict) or not isinstance(solvent.get("name"), str):
            continue
        solvents.append(
            {
                "name": solvent["name"],
                "ratio": solvent.get("ratio") if isinstance(solvent.get("ratio"), str) else None,
                "volume": _qty(solvent.get("volume")),
            }
        )
    migrated["solvents"] = _field("reported", solvents, evidence_ids) if solvents else _not_reported(evidence_ids)

    equivalents = []
    for equivalent in conditions.get("equivalents") or []:
        if not isinstance(equivalent, dict) or not isinstance(equivalent.get("species"), str):
            continue
        equivalents.append(
            {
                "participant_id": None,
                "label": equivalent["species"],
                "amount": _qty(equivalent.get("amount")),
            }
        )
    migrated["equivalents"] = (
        _field("reported", equivalents, evidence_ids) if equivalents else _not_reported(evidence_ids)
    )

    for key in ("catalysts", "additives"):
        values = conditions.get(key)
        if isinstance(values, list):
            cleaned = [value for value in values if isinstance(value, str)]
            migrated[key] = _field("reported", cleaned, evidence_ids) if cleaned else _not_reported(evidence_ids)
        else:
            migrated[key] = _not_reported(evidence_ids)

    other = conditions.get("other")
    others = []
    if isinstance(other, dict):
        others = [
            {"name": str(name), "reported_text": str(text)}
            for name, text in other.items()
            if isinstance(text, (str, int, float))
        ]
    migrated["other"] = _field("reported", others, evidence_ids) if others else _not_reported(evidence_ids)
    return migrated


def _migrate_outcomes(
    outcomes: list[dict[str, Any]],
    *,
    evidence_index: dict[str, dict[str, Any]],
    has_product: bool,
) -> list[dict[str, Any]]:
    migrated = []
    for outcome in outcomes:
        if not isinstance(outcome, dict) or not isinstance(outcome.get("outcomeId"), str):
            continue
        evidence_ids = [ref for ref in outcome.get("evidenceRefs") or [] if ref in evidence_index]
        yield_spec = outcome.get("yield") if isinstance(outcome.get("yield"), dict) else None
        if yield_spec is None:
            yield_field = _not_reported(evidence_ids)
        else:
            measure = _qty(yield_spec.get("measure") if isinstance(yield_spec.get("measure"), dict) else yield_spec)
            basis = yield_spec.get("basis") if yield_spec.get("basis") in _YIELD_BASES else "not_reported"
            scope = yield_spec.get("scope") if yield_spec.get("scope") in _YIELD_SCOPES else "not_reported"
            if measure is None:
                yield_field = _not_reported(evidence_ids)
            else:
                yield_field = _field("reported", {"measure": measure, "basis": basis, "scope": scope}, evidence_ids)
        migrated.append(
            {
                "outcome_id": outcome["outcomeId"],
                "product_id": "pt_product" if has_product else None,
                "role": outcome.get("role") if outcome.get("role") in ("desired", "competing", "side", "unassigned") else "unassigned",
                "yield": yield_field,
                "selectivity": _not_reported(evidence_ids),
            }
        )
    return migrated


def _migrate_flags(
    package: dict[str, Any],
    experiment: dict[str, Any],
    *,
    experiment_evidence_ids: list[str],
) -> list[dict[str, Any]]:
    """Package-level and experiment-level V1 flags, verbatim, on every reaction."""
    referenced = {flag for flag in experiment.get("flags") or [] if isinstance(flag, str)}
    experiment_id = experiment.get("experimentId")
    flags: list[dict[str, Any]] = []
    seen: set[str] = set()
    for flag in package.get("flags") or []:
        if not isinstance(flag, dict) or not isinstance(flag.get("flagId"), str):
            continue
        flag_id = flag["flagId"]
        target = flag.get("target") if isinstance(flag.get("target"), dict) else {}
        applies = (
            flag_id in referenced
            or target.get("kind") == "package"
            or (target.get("kind") == "experiment" and target.get("id") == experiment_id)
        )
        if not applies or flag_id in seen:
            continue
        seen.add(flag_id)
        flags.append(
            {
                "flag_id": flag_id,
                "code": flag.get("code") if isinstance(flag.get("code"), str) else "V1_FLAG",
                "severity": flag.get("severity") if flag.get("severity") in ("info", "warning", "error") else "warning",
                "message": flag.get("message") if isinstance(flag.get("message"), str) else "",
                "field_path": target.get("field") if isinstance(target.get("field"), str) else None,
                "evidence_ids": list(experiment_evidence_ids),
                "rule_version": MIGRATION_RULE_VERSION,
            }
        )
    return flags


def migrate_reaction(
    package: dict[str, Any],
    experiment: dict[str, Any],
    *,
    project_id: str,
    paper_id: str,
    package_sha256: str,
    evidence_index: dict[str, dict[str, Any]],
    outcomes_by_experiment: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    """Build one V2 ``Reaction`` from one V1 experiment (TASKBOOK 3.1)."""
    experiment_id = experiment["experimentId"]
    run_id = package["runId"]
    evidence_ids = [ref for ref in experiment.get("evidenceRefs") or [] if ref in evidence_index]
    outcomes = _migrate_outcomes(
        outcomes_by_experiment.get(experiment_id, []),
        evidence_index=evidence_index,
        has_product=True,
    )
    # A V1 experiment implies a substrate and a product, but links neither to a
    # structure. Create the slots as unresolved so the reviewer can fill them.
    participants = [
        {
            "participant_id": participant_id,
            "role": role,
            "label": None,
            "structure": _field("unresolved", None, evidence_ids, origin="unknown"),
            "equivalents": _not_reported(evidence_ids),
        }
        for participant_id, role in (("pt_substrate", "substrate"), ("pt_product", "product"))
    ]
    notes = experiment.get("notes")
    description = (
        _field("reported", notes, evidence_ids) if isinstance(notes, str) and notes else _not_reported(evidence_ids)
    )
    created_at = ((package.get("provenance") or {}).get("createdAt")) or utc_now()
    return {
        "project_id": project_id,
        "paper_id": paper_id,
        "reaction_id": encode_reaction_id(
            {
                "project_id": project_id,
                "paper_id": paper_id,
                "run_id": run_id,
                "experiment_id": experiment_id,
            }
        ),
        "schema_version": SCHEMA_VERSION,
        "version": 1,
        "entry_label": experiment.get("entryLabel") if isinstance(experiment.get("entryLabel"), str) else experiment_id,
        # V1 `section` is a source locator ("source workbook Sheet1 row 13"), not a
        # scheme label, so it is not promoted into `scheme_label`.
        "scheme_label": None,
        "template_ref": None,
        "legacy": {
            "paper_id": paper_id,
            "run_id": run_id,
            "experiment_id": experiment_id,
            "package_revision": package.get("revision") if isinstance(package.get("revision"), int) else 1,
            "baseline_sha256": package_sha256,
        },
        "description": description,
        "reactants": [participants[0]],
        "reagents": [],
        "products": [participants[1]],
        "conditions": _migrate_conditions(experiment.get("conditions") or {}, evidence_ids),
        "outcomes": outcomes,
        "evidence": [evidence_index[ref] for ref in evidence_ids],
        "source_crops": [],
        "auto_flags": _migrate_flags(package, experiment, experiment_evidence_ids=evidence_ids),
        "checks": {
            "structures": {"result": "unchecked", "evidence_ids": [], "reason": None},
            "conditions": {"result": "unchecked", "evidence_ids": [], "reason": None},
            "outcomes": {"result": "unchecked", "evidence_ids": [], "reason": None},
            "provenance": {"result": "unchecked", "evidence_ids": [], "reason": None},
        },
        "status": "pending",
        "last_decision": None,
        "updated_at": created_at,
    }


def migrate_package(
    package: dict[str, Any],
    *,
    project_id: str,
    package_sha256: str,
) -> dict[str, Any]:
    """Build the ``BaselineImport`` payload (paper + candidate reactions)."""
    paper_id = portable_id(package.get("paperId"), kind="paper_id")
    paper = migrate_paper(package, project_id=project_id, paper_id=paper_id)
    sources = paper["sources"]
    evidence_index = _evidence_index(package, sources)
    outcomes_by_experiment: dict[str, list[dict[str, Any]]] = {}
    for outcome in package.get("outcomes") or []:
        if isinstance(outcome, dict) and isinstance(outcome.get("experimentId"), str):
            outcomes_by_experiment.setdefault(outcome["experimentId"], []).append(outcome)
    candidates = [
        migrate_reaction(
            package,
            experiment,
            project_id=project_id,
            paper_id=paper_id,
            package_sha256=package_sha256,
            evidence_index=evidence_index,
            outcomes_by_experiment=outcomes_by_experiment,
        )
        for experiment in package.get("experiments") or []
        if isinstance(experiment, dict) and isinstance(experiment.get("experimentId"), str)
    ]
    return {
        "import_id": "",
        "package_sha256": package_sha256,
        "paper": paper,
        "candidates": candidates,
    }
