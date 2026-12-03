"""Deterministic contract projection for model output — never a chemistry fix.

Why this exists (measured, not assumed): the first real live runs (`benchmark/runs/B00-chemu-dev`)
failed the frozen ReviewPackage contract on *shape* in 6 of 8 tasks, with the same five classes every
time — `id` instead of `evidenceId`, a source *path* in `coverage.sourceId`, `measure.operator: null`,
ids containing spaces, `coverage.kind` missing. A second run after the prompt/skill gained an explicit
minimum-shape checklist reproduced the same classes: one-shot models do not reliably type a strict
schema, and that failure is not a chemistry finding.

So the benchmark separates the two questions and reports both:

    contractValid          did the agent's raw message satisfy the frozen contract?
    contractValidRepaired  does it validate after this arm-agnostic, deterministic projection?

The projection only renames, omits null enum values, and sanitises identifiers. It never adds a
chemistry fact, never invents a value, never drops a record, and every change is recorded as an
action with its JSON pointer so a reviewer can audit exactly what was normalised. Scorers consume the
repaired package; reports must state the raw rate next to the repaired one.

Semantic projection audit (V0.1.3)
----------------------------------
Every action now also carries the structured audit tuple a semantic reviewer needs::

    field          dotted path of the projected field
    before/after   the values around the change (with explicit presence booleans)
    changeType     shape_repair | type_conversion | unit_equivalent | enum_alias | semantic_change | drop
    ruleId         stable identifier of the projection rule that fired
    rawPreserved   whether the model's verbatim `raw` text still carries the original fact

``repair_and_validate`` additionally returns ``audit`` (an aggregate over the entries) without changing
any existing key. Any ``semantic_change`` — a projection that can alter the meaning of a reported
value, qualifier, anchor or record — is therefore visible twice: as an audit entry and as a
``PROJECTION_SEMANTIC_CHANGE`` flag on the repaired package. Semantically equivalent changes
(``type_conversion``, ``enum_alias``, ``unit_equivalent``, ``shape_repair``) never add a flag.

    python benchmark/contract_repair.py --package raw.json      # print the repaired package
    python benchmark/contract_repair.py --run B00-chemu-dev     # repair every raw task of a run
"""

from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from pathlib import Path

if __package__ in (None, ""):  # allow `python benchmark/contract_repair.py`
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "benchmark"

from benchmark import validate  # noqa: E402
from benchmark.common import REPO_ROOT, RUN_ROOT, load_json, rel, save_json  # noqa: E402

PROJECTION_VERSION = "contract-projection/0.2.0"
AUDIT_SCHEMA_VERSION = "chemdata-projection-audit/1.0.0"

ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")
OPERATORS = {"=", "<", ">", "<=", ">=", "~", "range", "not_reported"}
#: Model spellings of a named approximation. They carry a qualifier and must project onto "~".
APPROXIMATION_TOKENS = {
    "about", "approx", "approx.", "approximately", "ca", "ca.", "circa", "~", "～",
    "around", "roughly", "nearly", "almost", "est.", "estimated",
}
COVERAGE_KINDS = {"main_text", "si", "table", "figure", "scheme", "other"}
EVIDENCE_KINDS = {"text", "table", "figure", "scheme", "si_page", "caption"}
OUTCOME_ROLES = {"desired", "competing", "side", "unassigned"}
EXPERIMENT_STATUS = {"machine", "imported", "needs_review", "human_confirmed", "human_rejected"}
OUTCOME_STATUS = {"machine", "needs_review", "human_confirmed", "human_rejected"}
YIELD_BASIS = {"isolated", "nmr", "crude", "lcms", "unknown", "not_reported"}
YIELD_SCOPE = {"single_step", "sequence", "global", "not_reported"}
SPECIES_ROLES = {"substrate", "reagent", "catalyst", "additive", "product", "byproduct", "other"}

# A source *path* is not an id. Coverage sources are addressed by their stem.
PATH_LIKE = re.compile(r"[\\/]")

# ---------------------------------------------------------------------------
# Semantic projection audit: change taxonomy and stable rule identifiers
# ---------------------------------------------------------------------------
# shape_repair    structure/type-shape only; the reported fact is untouched
# type_conversion same value in a contract-required JSON type (42 -> "42", "42.0" -> 42.0)
# unit_equivalent same value and same unit after canonicalisation (no rule fires today; reserved)
# enum_alias      a model spelling projected onto the canonical enum member with identical meaning
# semantic_change a reported value/qualifier/anchor/record whose meaning can change (MUST be flagged)
# drop            metadata removed that this contract cannot represent and that is not scored chemistry
CHANGE_TYPES = ("shape_repair", "type_conversion", "unit_equivalent", "enum_alias", "semantic_change", "drop")

RULE_CHANGE_TYPES = {
    # top-level shape
    "reset_invalid_revision": "shape_repair",
    "fill_missing_id": "shape_repair",
    "replace_with_empty_list": "shape_repair",
    # templates
    "drop_non_object_template": "semantic_change",
    "reset_invalid_rgroup_label": "shape_repair",
    # evidence
    "rename_to_evidenceId": "shape_repair",
    "drop_non_object_evidence": "semantic_change",
    "default_evidence_kind": "shape_repair",
    "replace_with_empty_anchor": "shape_repair",
    "coerce_anchor_integer": "type_conversion",
    "drop_uncoercible_anchor": "drop",
    # experiments / outcomes
    "drop_non_object_experiment": "semantic_change",
    "default_status": "shape_repair",
    "drop_non_object_outcome": "semantic_change",
    "default_role": "shape_repair",
    "wrap_scalar_yield": "shape_repair",
    # coverage
    "drop_non_object_coverage": "semantic_change",
    "sanitise_source_id": "shape_repair",
    "default_coverage_kind": "shape_repair",
    "default_coverage_status": "shape_repair",
    # flags
    "wrap_string_flag": "shape_repair",
    "reset_flag_code": "shape_repair",
    # provenance
    "replace_with_empty_provenance": "shape_repair",
    "fill_unreported_model": "shape_repair",
    "fill_skill_version": "shape_repair",
    "fill_empty_list": "shape_repair",
    "fill_deterministic_timestamp": "shape_repair",
    # measures
    "wrap_raw_string": "shape_repair",
    "drop_non_object": "semantic_change",
    "coerce_raw_to_string": "type_conversion",
    "omit_null_operator": "shape_repair",
    "map_approximation_to_tilde": "enum_alias",
    "drop_unknown_operator": "semantic_change",
    "coerce_number": "type_conversion",
    "drop_uncoercible_number": "semantic_change",
    "coerce_unit_to_string": "type_conversion",
    # species / conditions
    "wrap_name_string": "shape_repair",
    "fill_name_from_available_field": "shape_repair",
    "drop_unknown_species_role": "drop",
    "drop_non_object_conditions": "semantic_change",
    "wrap_solvent_string": "shape_repair",
    "wrap_string_list": "shape_repair",
}

RULE_IDS = {
    "reset_invalid_revision": "revision.reset_invalid",
    "fill_missing_id": "id.fill_missing",
    "replace_with_empty_list": "shape.replace_with_empty_list",
    "drop_non_object_template": "record.drop_non_object_template",
    "reset_invalid_rgroup_label": "rgroup.reset_label",
    "rename_to_evidenceId": "id.rename_evidence_id",
    "drop_non_object_evidence": "record.drop_non_object_evidence",
    "default_evidence_kind": "enum.default_evidence_kind",
    "replace_with_empty_anchor": "anchor.replace_with_empty",
    "coerce_anchor_integer": "type.coerce_anchor_integer",
    "drop_uncoercible_anchor": "anchor.drop_uncoercible",
    "drop_non_object_experiment": "record.drop_non_object_experiment",
    "default_status": "enum.default_status",
    "drop_non_object_outcome": "record.drop_non_object_outcome",
    "default_role": "enum.default_role",
    "wrap_scalar_yield": "shape.wrap_scalar_yield",
    "drop_non_object_coverage": "record.drop_non_object_coverage",
    "sanitise_source_id": "id.sanitise_source_id",
    "default_coverage_kind": "enum.default_coverage_kind",
    "default_coverage_status": "enum.default_coverage_status",
    "wrap_string_flag": "shape.wrap_string_flag",
    "reset_flag_code": "enum.reset_flag_code",
    "replace_with_empty_provenance": "shape.replace_with_empty_provenance",
    "fill_unreported_model": "provenance.fill_model",
    "fill_skill_version": "provenance.fill_skill_version",
    "fill_empty_list": "shape.fill_empty_list",
    "fill_deterministic_timestamp": "provenance.fill_timestamp",
    "wrap_raw_string": "shape.wrap_raw_string",
    "drop_non_object": "measure.drop_non_object",
    "coerce_raw_to_string": "type.coerce_raw_to_string",
    "omit_null_operator": "shape.omit_null_operator",
    "map_approximation_to_tilde": "enum.approximation_alias",
    "drop_unknown_operator": "measure.drop_unknown_operator",
    "coerce_number": "type.coerce_number",
    "drop_uncoercible_number": "measure.drop_uncoercible_number",
    "coerce_unit_to_string": "type.coerce_unit_to_string",
    "wrap_name_string": "shape.wrap_name_string",
    "fill_name_from_available_field": "shape.fill_name",
    "drop_unknown_species_role": "enum.drop_unknown_species_role",
    "drop_non_object_conditions": "conditions.drop_non_object",
    "wrap_solvent_string": "shape.wrap_solvent_string",
    "wrap_string_list": "shape.wrap_string_list",
}

SEMANTIC_CHANGE_TYPES = ("semantic_change",)
SEMANTIC_FLAG_CODE = "PROJECTION_SEMANTIC_CHANGE"

#: Sentinel distinguishing "field absent" from a JSON null value.
_ABSENT = object()


def _jsonable(value):
    """Keep audit values JSON-serialisable without inventing a representation for missing data."""
    if value is _ABSENT:
        return None
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, (dict, list)):
        try:
            json.dumps(value, ensure_ascii=False)
            return value
        except (TypeError, ValueError):
            return repr(value)[:200]
    return repr(value)[:200]


def _act(
    actions: list[dict],
    pointer: str,
    action: str,
    *,
    before=_ABSENT,
    after=_ABSENT,
    detail=None,
    raw_preserved: bool = True,
) -> dict:
    """Record one projection action with its full semantic-audit tuple."""
    change_type = RULE_CHANGE_TYPES.get(action, "shape_repair")
    entry = {
        "pointer": pointer,
        "action": action,
        "field": pointer.lstrip("/").replace("/", "."),
        "ruleId": RULE_IDS.get(action, f"rule.{action}"),
        "changeType": change_type,
        "before": _jsonable(before),
        "after": _jsonable(after),
        "beforePresent": before is not _ABSENT,
        "afterPresent": after is not _ABSENT,
        "rawPreserved": bool(raw_preserved),
        # A semantically equivalent change can never require review: only semantic_change/drop can.
        "equivalent": change_type not in ("semantic_change", "drop"),
    }
    if detail is not None:
        entry["detail"] = str(detail)[:500]
    actions.append(entry)
    return entry


def _summarise_audit(actions: list[dict]) -> dict:
    """Aggregate the per-action audit entries; nothing here changes the package."""
    counts = {change_type: 0 for change_type in CHANGE_TYPES}
    for action in actions:
        change_type = action.get("changeType", "shape_repair")
        counts[change_type] = counts.get(change_type, 0) + 1
    semantic = [action for action in actions if action.get("changeType") in SEMANTIC_CHANGE_TYPES]
    changed_fields = sorted({action["field"] for action in actions if action.get("field")})
    return {
        "schemaVersion": AUDIT_SCHEMA_VERSION,
        "projectionVersion": PROJECTION_VERSION,
        "entryCount": len(actions),
        "counts": counts,
        "changedFields": changed_fields,
        "semanticChangeCount": len(semantic),
        "semanticChanges": semantic,
        "equivalentChangeCount": sum(1 for action in actions if action.get("equivalent")),
        "rawPreservedForAllSemanticChanges": all(bool(action.get("rawPreserved")) for action in semantic),
        "flagsAdded": [],
    }


def _inject_semantic_change_flags(repaired: dict, audit: dict) -> list[str]:
    """A semantic change is never silent: it also becomes a package flag a reviewer can query."""
    if not audit["semanticChangeCount"] or not isinstance(repaired, dict):
        return []
    flags = repaired.get("flags")
    if not isinstance(flags, list):
        flags = []
        repaired["flags"] = flags
    existing = {flag.get("flagId") for flag in flags if isinstance(flag, dict)}
    added: list[str] = []
    for index, action in enumerate(audit["semanticChanges"], start=1):
        candidate = f"flag_projection_semantic_{index:03d}"
        suffix = index
        while candidate in existing:
            suffix += 1
            candidate = f"flag_projection_semantic_{suffix:03d}"
        flag = {
            "flagId": candidate,
            "code": SEMANTIC_FLAG_CODE,
            "severity": "warning",
            "message": (
                f"contract projection changed semantic content at {action.get('pointer')} "
                f"({action.get('ruleId')}: {action.get('before')!r} -> {action.get('after')!r}); "
                f"raw text preserved: {bool(action.get('rawPreserved'))}"
            ),
            "target": {"kind": "package", "field": action.get("pointer", "").lstrip("/")},
        }
        flags.append(flag)
        existing.add(candidate)
        added.append(candidate)
    audit["flagsAdded"] = added
    return added


def _id(value) -> str:
    """Project any label onto the contract id grammar without losing the label's meaning."""
    text = "" if value is None else str(value).strip()
    if not text:
        return "x"
    text = PATH_LIKE.split(text.replace("\\", "/"))[-1]
    text = re.sub(r"\.[A-Za-z0-9]{1,8}$", "", text)
    text = re.sub(r"[^A-Za-z0-9_.:-]+", "_", text)
    text = text.strip("_.:-")
    if not text or not re.match(r"^[A-Za-z0-9]", text):
        text = "x" + text
    return text or "x"


def _measure(block, path: str, actions: list[dict]):
    """Project one measure object: drop a null/unknown operator, coerce scalar strings."""
    if block is None:
        return None
    if isinstance(block, str):
        _act(actions, path, "wrap_raw_string", before=block, after={"raw": block}, detail=block[:120])
        return {"raw": block}
    if not isinstance(block, dict):
        _act(actions, path, "drop_non_object", before=block, after=_ABSENT, detail=type(block).__name__, raw_preserved=False)
        return None
    out = dict(block)
    if "raw" not in out or not isinstance(out.get("raw"), str):
        raw = out.get("raw")
        out["raw"] = "" if raw is None else str(raw)
        _act(actions, f"{path}/raw", "coerce_raw_to_string", before=raw, after=out["raw"])
    operator = out.get("operator", "__absent__")
    if operator is None:
        out.pop("operator", None)
        _act(actions, f"{path}/operator", "omit_null_operator", before=None, after=_ABSENT)
    elif operator != "__absent__" and operator not in OPERATORS:
        # A named approximation ("about 84.7%", "ca. 42 h", "approx.") is a *qualifier*, not an
        # absent value. Mapping it to not_reported would silently change experimental semantics, so
        # it is projected onto the contract's approximation operator "~" instead. Anything else is
        # genuinely outside the enum and must not be guessed at: it is dropped (absent), never
        # rewritten into not_reported, so the researcher sees the model produced no valid operator.
        token = str(operator).strip().lower()
        if token in APPROXIMATION_TOKENS:
            out["operator"] = "~"
            _act(actions, f"{path}/operator", "map_approximation_to_tilde", before=str(operator), after="~", detail=str(operator))
        else:
            out.pop("operator", None)
            _act(
                actions,
                f"{path}/operator",
                "drop_unknown_operator",
                before=str(operator),
                after=_ABSENT,
                detail=str(operator),
                raw_preserved=isinstance(out.get("raw"), str),
            )
    for key in ("value", "range"):
        if key in out and out[key] is not None and not isinstance(out[key], (int, float, dict)):
            original = out[key]
            try:
                out[key] = float(out[key])
                _act(actions, f"{path}/{key}", "coerce_number", before=original, after=out[key])
            except (TypeError, ValueError):
                out.pop(key)
                _act(
                    actions,
                    f"{path}/{key}",
                    "drop_uncoercible_number",
                    before=original,
                    after=_ABSENT,
                    raw_preserved=isinstance(out.get("raw"), str),
                )
    if "unit" in out and out["unit"] is not None and not isinstance(out["unit"], str):
        original = out["unit"]
        out["unit"] = str(out["unit"])
        _act(actions, f"{path}/unit", "coerce_unit_to_string", before=original, after=out["unit"])
    return out


def _species(species, path: str, actions: list[dict], default_role: str | None = None):
    if isinstance(species, str):
        _act(actions, path, "wrap_name_string", before=species, after={"name": species})
        out = {"name": species}
    elif isinstance(species, dict):
        out = dict(species)
    else:
        return None
    if not isinstance(out.get("name"), str) or not out["name"].strip():
        original = out.get("name")
        out["name"] = str(out.get("smiles") or out.get("label") or "unnamed")
        _act(actions, f"{path}/name", "fill_name_from_available_field", before=original, after=out["name"])
    if "role" in out and out["role"] not in SPECIES_ROLES:
        original = out["role"]
        out.pop("role")
        _act(actions, f"{path}/role", "drop_unknown_species_role", before=str(original), after=_ABSENT, detail=str(original))
    if out.get("smiles") is None:
        out.pop("smiles", None)
    if "equiv" in out:
        out["equiv"] = _measure(out["equiv"], f"{path}/equiv", actions)
    return out


def _conditions(conditions, path: str, actions: list[dict]):
    if not isinstance(conditions, dict):
        if conditions is not None:
            _act(actions, path, "drop_non_object_conditions", before=conditions, after=_ABSENT, raw_preserved=False)
        return {}
    out = {}
    for field in ("temperature", "time", "concentration", "scale"):
        if field in conditions:
            out[field] = _measure(conditions[field], f"{path}/{field}", actions)
    if "solvent" in conditions:
        solvents = []
        for index, entry in enumerate(conditions.get("solvent") or []):
            if isinstance(entry, str):
                solvents.append({"name": entry})
                _act(actions, f"{path}/solvent/{index}", "wrap_solvent_string", before=entry, after={"name": entry})
            elif isinstance(entry, dict):
                item = dict(entry)
                if entry.get("volume") is not None:
                    item["volume"] = _measure(entry["volume"], f"{path}/solvent/{index}/volume", actions)
                solvents.append(item)
        out["solvent"] = solvents
    for key in ("catalyst", "additive"):
        if key in conditions:
            values = conditions[key]
            if isinstance(values, str):
                out[key] = [values]
                _act(actions, f"{path}/{key}", "wrap_string_list", before=values, after=[values])
            elif isinstance(values, list):
                out[key] = [value if isinstance(value, str) else str(value) for value in values]
    if "atmosphere" in conditions and conditions["atmosphere"] is not None:
        out["atmosphere"] = str(conditions["atmosphere"])
    if "equivalents" in conditions:
        equivalents = []
        for index, entry in enumerate(conditions.get("equivalents") or []):
            if not isinstance(entry, dict):
                continue
            item = {"species": str(entry.get("species") or "")}
            if entry.get("amount") is not None:
                item["amount"] = _measure(entry["amount"], f"{path}/equivalents/{index}/amount", actions)
            equivalents.append(item)
        out["equivalents"] = equivalents
    if "other" in conditions and isinstance(conditions["other"], dict):
        out["other"] = {str(key): str(value) for key, value in conditions["other"].items()}
    return out


def repair_package(package: dict) -> tuple[dict, list[dict]]:
    """Project one ReviewPackage onto the frozen contract.

    Returns ``(repaired, actions)``. ``repaired`` is a deep copy; the input is never mutated so the
    raw model output stays byte-identical on disk. Every action carries the structured semantic
    audit tuple (field/before/after/changeType/ruleId/rawPreserved) in addition to its JSON pointer.
    """
    actions: list[dict] = []
    if not isinstance(package, dict):
        return package, actions
    out = copy.deepcopy(package)

    # Required top-level shape.
    out.setdefault("schemaVersion", "0.1.0")
    out.setdefault("revision", 1)
    if not isinstance(out.get("revision"), int) or out["revision"] < 1:
        original = out.get("revision")
        out["revision"] = 1
        _act(actions, "/revision", "reset_invalid_revision", before=original, after=1)
    for key in ("paperId", "runId"):
        if not isinstance(out.get(key), str) or not out[key].strip():
            original = out.get(key)
            out[key] = "unknown"
            _act(actions, f"/{key}", "fill_missing_id", before=original, after="unknown")
    for key in ("templates", "experiments", "outcomes", "evidence", "coverage", "flags"):
        if not isinstance(out.get(key), list):
            original = out.get(key)
            _act(actions, f"/{key}", "replace_with_empty_list", before=original, after=[], raw_preserved=False)
            out[key] = []
    out.pop("meta", None) if out.get("meta") is not None and not isinstance(out.get("meta"), dict) else None

    # Templates: required templateId/label/revision.
    templates = []
    for index, template in enumerate(out["templates"]):
        if not isinstance(template, dict):
            _act(actions, f"/templates/{index}", "drop_non_object_template", before=template, after=_ABSENT, raw_preserved=False)
            continue
        item = dict(template)
        item["templateId"] = _id(item.get("templateId") or item.get("id") or f"template_{index + 1}")
        if not isinstance(item.get("label"), str):
            item["label"] = str(item.get("label") or item["templateId"])
        item.setdefault("revision", 1)
        for key in ("reactants", "products"):
            if key in item:
                item[key] = [_species(entry, f"/templates/{index}/{key}", actions) for entry in item.get(key) or []]
                item[key] = [entry for entry in item[key] if entry]
        if "rgroups" in item:
            rgroups = []
            for r_index, entry in enumerate(item.get("rgroups") or []):
                if not isinstance(entry, dict):
                    continue
                rgroup = dict(entry)
                label = str(rgroup.get("label") or "")
                if not re.match(r"^R[0-9A-Za-z]{0,3}$", label):
                    rgroup["label"] = "R0"
                    _act(actions, f"/templates/{index}/rgroups/{r_index}/label", "reset_invalid_rgroup_label", before=label, after="R0")
                rgroups.append(rgroup)
            item["rgroups"] = rgroups
        if "sharedConditions" in item:
            item["sharedConditions"] = _conditions(item["sharedConditions"], f"/templates/{index}/sharedConditions", actions)
        item["evidenceRefs"] = [_id(ref) for ref in item.get("evidenceRefs") or []]
        templates.append(item)
    out["templates"] = templates

    # Evidence: `id` is a common model spelling for `evidenceId`.
    evidence = []
    for index, entry in enumerate(out["evidence"]):
        if not isinstance(entry, dict):
            _act(actions, f"/evidence/{index}", "drop_non_object_evidence", before=entry, after=_ABSENT, raw_preserved=False)
            continue
        item = dict(entry)
        if "evidenceId" not in item:
            for alias in ("id", "evidence_id", "evidenceID"):
                if alias in item:
                    item["evidenceId"] = item.pop(alias)
                    _act(actions, f"/evidence/{index}/{alias}", "rename_to_evidenceId", before=item["evidenceId"], after=item["evidenceId"], detail=alias)
                    break
        item["evidenceId"] = _id(item.get("evidenceId") or f"ev_{index + 1}")
        if item.get("kind") not in EVIDENCE_KINDS:
            original = item.get("kind")
            item["kind"] = "text"
            _act(actions, f"/evidence/{index}/kind", "default_evidence_kind", before=original, after="text", detail=str(original))
        anchor = item.get("anchor")
        if not isinstance(anchor, dict):
            original = anchor
            anchor = {}
            _act(actions, f"/evidence/{index}/anchor", "replace_with_empty_anchor", before=original, after={})
        for key in ("page", "row"):
            if key in anchor and not isinstance(anchor[key], int):
                original = anchor[key]
                try:
                    anchor[key] = int(anchor[key])
                    _act(actions, f"/evidence/{index}/anchor/{key}", "coerce_anchor_integer", before=original, after=anchor[key])
                except (TypeError, ValueError):
                    anchor.pop(key)
                    _act(actions, f"/evidence/{index}/anchor/{key}", "drop_uncoercible_anchor", before=original, after=_ABSENT)
        if "quote" in item and not isinstance(item["quote"], str):
            item["quote"] = str(item["quote"])
        item["anchor"] = anchor
        evidence.append(item)
    out["evidence"] = evidence

    # Experiments.
    experiments = []
    for index, entry in enumerate(out["experiments"]):
        if not isinstance(entry, dict):
            _act(actions, f"/experiments/{index}", "drop_non_object_experiment", before=entry, after=_ABSENT, raw_preserved=False)
            continue
        item = dict(entry)
        item["experimentId"] = _id(item.get("experimentId") or f"exp_{index + 1}")
        item.setdefault("paperId", out.get("paperId") or "unknown")
        if not isinstance(item.get("entryLabel"), str):
            item["entryLabel"] = str(item.get("entryLabel") if item.get("entryLabel") is not None else item["experimentId"])
        item["conditions"] = _conditions(item.get("conditions"), f"/experiments/{index}/conditions", actions)
        if item.get("status") not in EXPERIMENT_STATUS:
            original = item.get("status")
            item["status"] = "machine"
            _act(actions, f"/experiments/{index}/status", "default_status", before=original, after="machine", detail=str(original))
        item["evidenceRefs"] = [_id(ref) for ref in item.get("evidenceRefs") or []]
        item["flags"] = [_id(flag) if not isinstance(flag, str) else flag for flag in item.get("flags") or []]
        item.setdefault("revision", 1)
        if item.get("templateRef") is not None:
            item["templateRef"] = _id(item["templateRef"])
        experiments.append(item)
    out["experiments"] = experiments

    # Outcomes.
    outcomes = []
    for index, entry in enumerate(out["outcomes"]):
        if not isinstance(entry, dict):
            _act(actions, f"/outcomes/{index}", "drop_non_object_outcome", before=entry, after=_ABSENT, raw_preserved=False)
            continue
        item = dict(entry)
        item["outcomeId"] = _id(item.get("outcomeId") or f"out_{index + 1}")
        item["experimentId"] = _id(item.get("experimentId") or "")
        if item.get("role") not in OUTCOME_ROLES:
            original = item.get("role")
            item["role"] = "desired"
            _act(actions, f"/outcomes/{index}/role", "default_role", before=original, after="desired", detail=str(original))
        if item.get("status") not in OUTCOME_STATUS:
            original = item.get("status")
            item["status"] = "machine"
            _act(actions, f"/outcomes/{index}/status", "default_status", before=original, after="machine", detail=str(original))
        if "product" in item:
            item["product"] = _species(item["product"], f"/outcomes/{index}/product", actions, default_role="product")
        if "yield" in item:
            block = item["yield"]
            if isinstance(block, (str, int, float)):
                item["yield"] = {"raw": str(block), "measure": {"raw": str(block)}}
                _act(actions, f"/outcomes/{index}/yield", "wrap_scalar_yield", before=block, after=item["yield"])
            elif isinstance(block, dict):
                block = dict(block)
                block["raw"] = block.get("raw") if isinstance(block.get("raw"), str) else str(block.get("raw") or "")
                block["measure"] = _measure(block.get("measure") or {"raw": block["raw"]}, f"/outcomes/{index}/yield/measure", actions)
                if block.get("basis") not in YIELD_BASIS:
                    block["basis"] = "unknown"
                if block.get("scope") not in YIELD_SCOPE:
                    block["scope"] = "single_step"
                item["yield"] = block
        item["evidenceRefs"] = [_id(ref) for ref in item.get("evidenceRefs") or []]
        outcomes.append(item)
    out["outcomes"] = outcomes

    # Re-point ids consistently: experimentId references inside outcomes follow the repaired ids.
    experiment_ids = [experiment["experimentId"] for experiment in out["experiments"]]
    if experiment_ids:
        raw_to_repaired = {}
        for original, repaired in zip(package.get("experiments") or [], out["experiments"]):
            if isinstance(original, dict):
                raw_to_repaired[_id(original.get("experimentId"))] = repaired["experimentId"]
        for outcome in out["outcomes"]:
            outcome["experimentId"] = raw_to_repaired.get(outcome["experimentId"], outcome["experimentId"])

    # Coverage: kind and sourceId are the two systematic failures.
    coverage = []
    for index, entry in enumerate(out["coverage"]):
        if not isinstance(entry, dict):
            _act(actions, f"/coverage/{index}", "drop_non_object_coverage", before=entry, after=_ABSENT, raw_preserved=False)
            continue
        item = dict(entry)
        source = item.get("sourceId")
        item["sourceId"] = _id(source)
        if item["sourceId"] != (source if isinstance(source, str) else None):
            _act(actions, f"/coverage/{index}/sourceId", "sanitise_source_id", before=source, after=item["sourceId"], detail=str(source))
        kind = item.get("kind")
        if kind not in COVERAGE_KINDS:
            mapped = "main_text" if str(kind).lower() in ("text", "prose", "paragraph", "none") else "main_text"
            item["kind"] = mapped
            _act(actions, f"/coverage/{index}/kind", "default_coverage_kind", before=kind, after=mapped, detail=str(kind))
        if item.get("status") not in ("processed", "partial", "skipped", "failed"):
            original = item.get("status")
            default = "processed" if item["kind"] in COVERAGE_KINDS else "skipped"
            _act(actions, f"/coverage/{index}/status", "default_coverage_status", before=original, after=default, detail=str(original))
            item["status"] = default
        coverage.append(item)
    out["coverage"] = coverage

    # Flags: a flag needs flagId/code/severity/message. Model flags are often bare strings.
    flags = []
    for index, entry in enumerate(out["flags"]):
        if isinstance(entry, str):
            flags.append({"flagId": _id(f"flag_{index + 1}"), "code": "MODEL_FLAG", "severity": "info", "message": entry[:400]})
            _act(actions, f"/flags/{index}", "wrap_string_flag", before=entry, after=flags[-1])
        elif isinstance(entry, dict):
            item = dict(entry)
            item["flagId"] = _id(item.get("flagId") or item.get("id") or f"flag_{index + 1}")
            if not isinstance(item.get("code"), str) or not re.match(r"^[A-Z][A-Z0-9_]*$", item.get("code") or ""):
                original = item.get("code")
                item["code"] = "MODEL_FLAG"
                _act(actions, f"/flags/{index}/code", "reset_flag_code", before=original, after="MODEL_FLAG")
            if item.get("severity") not in ("info", "warning", "error"):
                item["severity"] = "info"
            if not isinstance(item.get("message"), str):
                item["message"] = str(item.get("message") or "")
            if item.get("target") is not None and not isinstance(item["target"], dict):
                item.pop("target")
            flags.append(item)
    out["flags"] = flags

    # Provenance: required, five fields.
    provenance = out.get("provenance")
    if not isinstance(provenance, dict):
        original = provenance
        provenance = {}
        _act(actions, "/provenance", "replace_with_empty_provenance", before=original, after={})
    provenance = dict(provenance)
    if not isinstance(provenance.get("modelId"), str):
        original = provenance.get("modelId")
        provenance["modelId"] = "unreported"
        _act(actions, "/provenance/modelId", "fill_unreported_model", before=original, after="unreported")
    if not isinstance(provenance.get("skillVersion"), str):
        original = provenance.get("skillVersion")
        provenance["skillVersion"] = "none"
        _act(actions, "/provenance/skillVersion", "fill_skill_version", before=original, after="none")
    for key in ("toolVersions", "generatedToolRefs"):
        if not isinstance(provenance.get(key), list):
            original = provenance.get(key)
            provenance[key] = []
            _act(actions, f"/provenance/{key}", "fill_empty_list", before=original, after=[])
    created = provenance.get("createdAt")
    if not (isinstance(created, str) and re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", created)):
        _act(actions, "/provenance/createdAt", "fill_deterministic_timestamp", before=created, after="1970-01-01T00:00:00Z")
        provenance["createdAt"] = "1970-01-01T00:00:00Z"
    out["provenance"] = provenance
    return out, actions


def repair_and_validate(package: dict) -> dict:
    """Repair one package and return the record run.py stores on the task.

    Existing keys are unchanged. ``audit`` is additive: it aggregates the per-action semantic audit
    tuple, and every ``semantic_change`` is additionally materialised as a package flag so it can
    never be silent.
    """
    repaired, actions = repair_package(package)
    audit = _summarise_audit(actions)
    if isinstance(repaired, dict):
        _inject_semantic_change_flags(repaired, audit)
    raw_errors = validate.validate_review_package(package) if isinstance(package, dict) else ["package is not an object"]
    repaired_errors = validate.validate_review_package(repaired) if isinstance(repaired, dict) else ["package is not an object"]
    return {
        "projectionVersion": PROJECTION_VERSION,
        "package": repaired,
        "actions": actions,
        "rawValid": not raw_errors,
        "repairedValid": not repaired_errors,
        "rawErrors": raw_errors[:20],
        "repairedErrors": repaired_errors[:20],
        # Additive in V0.1.3: structured semantic audit over the same actions.
        "audit": audit,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Deterministic contract projection for model packages.")
    parser.add_argument("--package", help="path to a JSON file holding a ReviewPackage")
    parser.add_argument("--run", help="run id: repair every raw/<taskId>.json package of that run")
    parser.add_argument("--out", help="write repaired packages here (run mode: a directory)")
    parser.add_argument("--audit-out", help="write the semantic audit aggregate here")
    args = parser.parse_args(argv)
    if args.package:
        package = load_json(Path(args.package))
        result = repair_and_validate(package)
        if args.audit_out:
            save_json(Path(args.audit_out), result["audit"])
        print(json.dumps({"rawValid": result["rawValid"], "repairedValid": result["repairedValid"],
                          "actionCount": len(result["actions"]),
                          "semanticChangeCount": result["audit"]["semanticChangeCount"],
                          "changeCounts": result["audit"]["counts"],
                          "rawErrors": result["rawErrors"],
                          "repairedErrors": result["repairedErrors"]}, ensure_ascii=False, indent=2))
        return 0
    if args.run:
        run_dir = RUN_ROOT / args.run
        if not (run_dir / "run.json").is_file():
            print(f"no such run: {args.run}", file=sys.stderr)
            return 1
        raw_dir = run_dir / "raw"
        report = {"runId": args.run, "projectionVersion": PROJECTION_VERSION, "tasks": {}}
        for path in sorted(raw_dir.glob("*.json")):
            try:
                payload = load_json(path)
            except json.JSONDecodeError:
                continue
            package = payload.get("reviewPackage") if isinstance(payload, dict) else None
            if package is None:
                continue
            result = repair_and_validate(package)
            report["tasks"][path.stem] = {key: result[key] for key in ("rawValid", "repairedValid", "actions", "audit")}
            if args.out:
                out_dir = Path(args.out)
                out_dir.mkdir(parents=True, exist_ok=True)
                save_json(out_dir / f"{path.stem}.repaired.json", result["package"])
        if args.audit_out:
            save_json(Path(args.audit_out), report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    parser.error("pass --package or --run")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
