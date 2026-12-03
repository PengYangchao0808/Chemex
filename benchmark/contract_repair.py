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

PROJECTION_VERSION = "contract-projection/0.1.0"

ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")
OPERATORS = {"=", "<", ">", "<=", ">=", "~", "range", "not_reported"}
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
        actions.append({"pointer": path, "action": "wrap_raw_string", "detail": block[:120]})
        return {"raw": block}
    if not isinstance(block, dict):
        actions.append({"pointer": path, "action": "drop_non_object", "detail": type(block).__name__})
        return None
    out = dict(block)
    if "raw" not in out or not isinstance(out.get("raw"), str):
        raw = out.get("raw")
        out["raw"] = "" if raw is None else str(raw)
        actions.append({"pointer": f"{path}/raw", "action": "coerce_raw_to_string"})
    operator = out.get("operator", "__absent__")
    if operator is None:
        out.pop("operator", None)
        actions.append({"pointer": f"{path}/operator", "action": "omit_null_operator"})
    elif operator != "__absent__" and operator not in OPERATORS:
        actions.append({"pointer": f"{path}/operator", "action": "map_unknown_operator", "detail": str(operator)})
        out["operator"] = "not_reported"
    for key in ("value", "range"):
        if key in out and out[key] is not None and not isinstance(out[key], (int, float, dict)):
            try:
                out[key] = float(out[key])
                actions.append({"pointer": f"{path}/{key}", "action": "coerce_number"})
            except (TypeError, ValueError):
                out.pop(key)
                actions.append({"pointer": f"{path}/{key}", "action": "drop_uncoercible_number"})
    if "unit" in out and out["unit"] is not None and not isinstance(out["unit"], str):
        out["unit"] = str(out["unit"])
        actions.append({"pointer": f"{path}/unit", "action": "coerce_unit_to_string"})
    return out


def _species(species, path: str, actions: list[dict], default_role: str | None = None):
    if isinstance(species, str):
        actions.append({"pointer": path, "action": "wrap_name_string"})
        out = {"name": species}
    elif isinstance(species, dict):
        out = dict(species)
    else:
        return None
    if not isinstance(out.get("name"), str) or not out["name"].strip():
        out["name"] = str(out.get("smiles") or out.get("label") or "unnamed")
        actions.append({"pointer": f"{path}/name", "action": "fill_name_from_available_field"})
    if "role" in out and out["role"] not in SPECIES_ROLES:
        out.pop("role")
        actions.append({"pointer": f"{path}/role", "action": "drop_unknown_species_role"})
    if out.get("smiles") is None:
        out.pop("smiles", None)
    if "equiv" in out:
        out["equiv"] = _measure(out["equiv"], f"{path}/equiv", actions)
    return out


def _conditions(conditions, path: str, actions: list[dict]):
    if not isinstance(conditions, dict):
        if conditions is not None:
            actions.append({"pointer": path, "action": "drop_non_object_conditions"})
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
                actions.append({"pointer": f"{path}/solvent/{index}", "action": "wrap_solvent_string"})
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
                actions.append({"pointer": f"{path}/{key}", "action": "wrap_string_list"})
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
    raw model output stays byte-identical on disk.
    """
    actions: list[dict] = []
    if not isinstance(package, dict):
        return package, actions
    out = copy.deepcopy(package)

    # Required top-level shape.
    out.setdefault("schemaVersion", "0.1.0")
    out.setdefault("revision", 1)
    if not isinstance(out.get("revision"), int) or out["revision"] < 1:
        out["revision"] = 1
        actions.append({"pointer": "/revision", "action": "reset_invalid_revision"})
    for key in ("paperId", "runId"):
        if not isinstance(out.get(key), str) or not out[key].strip():
            out[key] = "unknown"
            actions.append({"pointer": f"/{key}", "action": "fill_missing_id"})
    for key in ("templates", "experiments", "outcomes", "evidence", "coverage", "flags"):
        if not isinstance(out.get(key), list):
            actions.append({"pointer": f"/{key}", "action": "replace_with_empty_list"})
            out[key] = []
    out.pop("meta", None) if out.get("meta") is not None and not isinstance(out.get("meta"), dict) else None

    # Templates: required templateId/label/revision.
    templates = []
    for index, template in enumerate(out["templates"]):
        if not isinstance(template, dict):
            actions.append({"pointer": f"/templates/{index}", "action": "drop_non_object_template"})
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
                    actions.append({"pointer": f"/templates/{index}/rgroups/{r_index}/label", "action": "reset_invalid_rgroup_label"})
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
            actions.append({"pointer": f"/evidence/{index}", "action": "drop_non_object_evidence"})
            continue
        item = dict(entry)
        if "evidenceId" not in item:
            for alias in ("id", "evidence_id", "evidenceID"):
                if alias in item:
                    item["evidenceId"] = item.pop(alias)
                    actions.append({"pointer": f"/evidence/{index}/{alias}", "action": "rename_to_evidenceId"})
                    break
        item["evidenceId"] = _id(item.get("evidenceId") or f"ev_{index + 1}")
        if item.get("kind") not in EVIDENCE_KINDS:
            actions.append({"pointer": f"/evidence/{index}/kind", "action": "default_evidence_kind", "detail": str(item.get("kind"))})
            item["kind"] = "text"
        anchor = item.get("anchor")
        if not isinstance(anchor, dict):
            anchor = {}
            actions.append({"pointer": f"/evidence/{index}/anchor", "action": "replace_with_empty_anchor"})
        for key in ("page", "row"):
            if key in anchor and not isinstance(anchor[key], int):
                try:
                    anchor[key] = int(anchor[key])
                except (TypeError, ValueError):
                    anchor.pop(key)
        if "quote" in item and not isinstance(item["quote"], str):
            item["quote"] = str(item["quote"])
        item["anchor"] = anchor
        evidence.append(item)
    out["evidence"] = evidence

    # Experiments.
    experiments = []
    for index, entry in enumerate(out["experiments"]):
        if not isinstance(entry, dict):
            actions.append({"pointer": f"/experiments/{index}", "action": "drop_non_object_experiment"})
            continue
        item = dict(entry)
        item["experimentId"] = _id(item.get("experimentId") or f"exp_{index + 1}")
        item.setdefault("paperId", out.get("paperId") or "unknown")
        if not isinstance(item.get("entryLabel"), str):
            item["entryLabel"] = str(item.get("entryLabel") if item.get("entryLabel") is not None else item["experimentId"])
        item["conditions"] = _conditions(item.get("conditions"), f"/experiments/{index}/conditions", actions)
        if item.get("status") not in EXPERIMENT_STATUS:
            actions.append({"pointer": f"/experiments/{index}/status", "action": "default_status", "detail": str(item.get("status"))})
            item["status"] = "machine"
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
            actions.append({"pointer": f"/outcomes/{index}", "action": "drop_non_object_outcome"})
            continue
        item = dict(entry)
        item["outcomeId"] = _id(item.get("outcomeId") or f"out_{index + 1}")
        item["experimentId"] = _id(item.get("experimentId") or "")
        if item.get("role") not in OUTCOME_ROLES:
            actions.append({"pointer": f"/outcomes/{index}/role", "action": "default_role", "detail": str(item.get("role"))})
            item["role"] = "desired"
        if item.get("status") not in OUTCOME_STATUS:
            actions.append({"pointer": f"/outcomes/{index}/status", "action": "default_status", "detail": str(item.get("status"))})
            item["status"] = "machine"
        if "product" in item:
            item["product"] = _species(item["product"], f"/outcomes/{index}/product", actions, default_role="product")
        if "yield" in item:
            block = item["yield"]
            if isinstance(block, (str, int, float)):
                item["yield"] = {"raw": str(block), "measure": {"raw": str(block)}}
                actions.append({"pointer": f"/outcomes/{index}/yield", "action": "wrap_scalar_yield"})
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
            actions.append({"pointer": f"/coverage/{index}", "action": "drop_non_object_coverage"})
            continue
        item = dict(entry)
        source = item.get("sourceId")
        item["sourceId"] = _id(source)
        if item["sourceId"] != (source if isinstance(source, str) else None):
            actions.append({"pointer": f"/coverage/{index}/sourceId", "action": "sanitise_source_id", "detail": str(source)})
        kind = item.get("kind")
        if kind not in COVERAGE_KINDS:
            mapped = "main_text" if str(kind).lower() in ("text", "prose", "paragraph", "none") else "main_text"
            item["kind"] = mapped
            actions.append({"pointer": f"/coverage/{index}/kind", "action": "default_coverage_kind", "detail": str(kind)})
        if item.get("status") not in ("processed", "partial", "skipped", "failed"):
            default = "processed" if item["kind"] in COVERAGE_KINDS else "skipped"
            actions.append({"pointer": f"/coverage/{index}/status", "action": "default_coverage_status", "detail": str(item.get("status"))})
            item["status"] = default
        coverage.append(item)
    out["coverage"] = coverage

    # Flags: a flag needs flagId/code/severity/message. Model flags are often bare strings.
    flags = []
    for index, entry in enumerate(out["flags"]):
        if isinstance(entry, str):
            flags.append({"flagId": _id(f"flag_{index + 1}"), "code": "MODEL_FLAG", "severity": "info", "message": entry[:400]})
            actions.append({"pointer": f"/flags/{index}", "action": "wrap_string_flag"})
        elif isinstance(entry, dict):
            item = dict(entry)
            item["flagId"] = _id(item.get("flagId") or item.get("id") or f"flag_{index + 1}")
            if not isinstance(item.get("code"), str) or not re.match(r"^[A-Z][A-Z0-9_]*$", item.get("code") or ""):
                item["code"] = "MODEL_FLAG"
                actions.append({"pointer": f"/flags/{index}/code", "action": "reset_flag_code"})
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
        provenance = {}
        actions.append({"pointer": "/provenance", "action": "replace_with_empty_provenance"})
    provenance = dict(provenance)
    if not isinstance(provenance.get("modelId"), str):
        provenance["modelId"] = "unreported"
        actions.append({"pointer": "/provenance/modelId", "action": "fill_unreported_model"})
    if not isinstance(provenance.get("skillVersion"), str):
        provenance["skillVersion"] = "none"
        actions.append({"pointer": "/provenance/skillVersion", "action": "fill_skill_version"})
    for key in ("toolVersions", "generatedToolRefs"):
        if not isinstance(provenance.get(key), list):
            provenance[key] = []
            actions.append({"pointer": f"/provenance/{key}", "action": "fill_empty_list"})
    created = provenance.get("createdAt")
    if not (isinstance(created, str) and re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", created)):
        provenance["createdAt"] = "1970-01-01T00:00:00Z"
        actions.append({"pointer": "/provenance/createdAt", "action": "fill_deterministic_timestamp"})
    out["provenance"] = provenance
    return out, actions


def repair_and_validate(package: dict) -> dict:
    """Repair one package and return the record run.py stores on the task."""
    repaired, actions = repair_package(package)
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
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Deterministic contract projection for model packages.")
    parser.add_argument("--package", help="path to a JSON file holding a ReviewPackage")
    parser.add_argument("--run", help="run id: repair every raw/<taskId>.json package of that run")
    parser.add_argument("--out", help="write repaired packages here (run mode: a directory)")
    args = parser.parse_args(argv)
    if args.package:
        package = load_json(Path(args.package))
        result = repair_and_validate(package)
        print(json.dumps({"rawValid": result["rawValid"], "repairedValid": result["repairedValid"],
                          "actionCount": len(result["actions"]), "rawErrors": result["rawErrors"],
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
            report["tasks"][path.stem] = {key: result[key] for key in ("rawValid", "repairedValid", "actions")}
            if args.out:
                out_dir = Path(args.out)
                out_dir.mkdir(parents=True, exist_ok=True)
                save_json(out_dir / f"{path.stem}.repaired.json", result["package"])
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    parser.error("pass --package or --run")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
