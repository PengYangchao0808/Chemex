"""Score a finished run.

    python benchmark/score.py --run smoke-fixture
    python benchmark/score.py --run B01 --json

Reads ``benchmark/runs/<runId>/{run.json, manifest.json, raw/*.json}`` and writes
``benchmark/runs/<runId>/scores.json``.  Every metric is ``null`` when it could not be measured; a
null is never turned into 0 or into a guess, and the reason is recorded under ``blocked``.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __package__ in (None, ""):  # allow `python benchmark/score.py`
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "benchmark"

from benchmark import chem, validate  # noqa: E402
from benchmark.adapters import chemdata_to_official as c2o  # noqa: E402
from benchmark.adapters import reviewpackage_to_gold as r2g  # noqa: E402
from benchmark.common import (  # noqa: E402
    REPO_ROOT,
    RUN_ROOT,
    SCHEMA_VERSION,
    load_json,
    rel,
    resolve,
    save_json,
    utc_now,
)
from benchmark.scorers import fields as field_scorer  # noqa: E402
from benchmark.scorers import evidence_quote, reaction_f1, run_health  # noqa: E402

SCORE_VERSION = "0.1.0"

OFFICIAL_PROTOCOL_SCORER = "benchmark/scorers/official_protocol.py"
OFFICIAL_PROTOCOL_LICENCE_NOTE = (
    "independent reimplementation of the published RxnMiner/ChemRxn-Bench protocol; official=false; "
    "no RxnMiner code copied or vendored (its licence forbids it)"
)

METRIC_ORDER = (
    "strictReactionF1",
    "connectivityF1",
    "reactionRecall",
    "conditionAccuracy",
    "yieldAccuracy",
    "failedReactionRecall",
    "evidenceAccuracy",
    "validJsonRate",
    "averageTokens",
    "timePerFigureSeconds",
    "vrph",
)


def find_run(run_id: str, out_root: Path) -> Path:
    direct = Path(run_id)
    if direct.is_dir() and (direct / "run.json").is_file():
        return direct
    candidate = out_root / run_id
    if candidate.is_dir() and (candidate / "run.json").is_file():
        return candidate
    raise SystemExit(f"run directory not found for {run_id!r} (looked in {out_root} and as a path)")


def load_gold_cache(manifest_doc: dict) -> dict[str, dict]:
    """Load each gold reference once, keyed by its repo-relative path."""
    cache: dict[str, dict] = {}
    for ref in manifest_doc.get("manifests") or []:
        path = resolve(ref["path"])
        manifest = load_json(path)
        gold_ref = manifest.get("goldRef")
        if gold_ref and gold_ref not in cache:
            cache[gold_ref] = load_json(resolve(gold_ref))
    return cache


def score_run(run_id: str, out_root: Path = RUN_ROOT) -> dict:
    run_dir = find_run(run_id, out_root)
    run_doc = load_json(run_dir / "run.json")
    manifest_doc = load_json(run_dir / "manifest.json")
    gold_cache = load_gold_cache(manifest_doc)
    spec_by_task = {task["taskId"]: task for task in manifest_doc.get("tasks") or []}
    gold_ref_by_task: dict[str, str] = {}
    fallback_gold_refs: list[str] = []
    for ref in manifest_doc.get("manifests") or []:
        manifest = load_json(resolve(ref["path"]))
        if manifest.get("goldRef"):
            fallback_gold_refs.append(manifest["goldRef"])
        for task_id, meta in (manifest.get("taskMeta") or {}).items():
            gold_ref = (meta or {}).get("goldRef") or manifest.get("goldRef")
            if gold_ref:
                gold_ref_by_task[task_id] = gold_ref

    predictions: dict[str, list[str]] = {}
    references: dict[str, list[str]] = {}
    official_predictions: dict[str, list[dict]] = {}
    pred_records: list[dict] = []
    gold_records: list[dict] = []
    contract_valid: dict[str, bool] = {}
    task_rows = []
    blocked_reasons: dict[str, str] = {}

    for task in run_doc.get("tasks") or []:
        task_id = task["taskId"]
        spec = spec_by_task.get(task_id) or {}
        paper_id = task.get("paperId") or (spec.get("meta") or {}).get("paperId")
        raw_path = run_dir / "raw" / f"{task_id}.json"
        package = None
        raw_package = None
        projection = None
        if raw_path.is_file():
            try:
                payload = load_json(raw_path)
            except json.JSONDecodeError:
                payload = {}
            raw_package = payload.get("reviewPackage")
            projection = payload.get("contractProjection")
            # Scoring consumes the deterministic contract projection when the run produced one, so a
            # JSON-shape defect does not masquerade as a chemistry error. The raw package stays on
            # disk and `contractValid` below still reports the RAW validity.
            package = payload.get("reviewPackageRepaired") or raw_package
        if raw_package is not None:
            contract_valid[task_id] = not validate.validate_review_package(raw_package)
        else:
            contract_valid[task_id] = False
        gold_ref = gold_ref_by_task.get(task_id) or (fallback_gold_refs[0] if fallback_gold_refs else None)
        gold = gold_cache.get(gold_ref) if gold_ref else None
        row = {
            "taskId": task_id,
            "paperId": paper_id,
            "status": task.get("status"),
            "scored": False,
            "contractValidRaw": contract_valid.get(task_id),
            "contractValidRepaired": (projection or {}).get("repairedValid") if projection else None,
            "contractProjectionActions": len((projection or {}).get("actions") or []) if projection else None,
        }
        if package is not None and gold is not None and paper_id:
            official = c2o.to_official(package)
            predictions[paper_id] = c2o.predicted_reaction_smiles(official)
            official_predictions[paper_id] = c2o.prediction_records(official)
            references[paper_id] = r2g.gold_seed_reaction_smiles(gold, paper_id)
            pred_records.extend(r2g.reviewpackage_to_gold_records(package))
            gold_records.extend(r2g.gold_seed_to_records(gold, paper_id))
            row.update(
                {
                    "scored": True,
                    "experiments": len(package.get("experiments") or []),
                    "goldExperiments": len(references[paper_id]),
                    "reactionStructureCoverage": official["structureCoverage"],
                }
            )
        elif package is not None:
            row["skipReason"] = "no gold reference resolved for this task"
        else:
            row["skipReason"] = task.get("error") or "the task produced no ReviewPackage"
        task_rows.append(row)

    reaction_result = reaction_f1.score(predictions, references) if predictions or references else None
    field_result = field_scorer.score_records(pred_records, gold_records) if gold_records else None
    health = run_health.compute(run_doc, contract_valid=contract_valid)

    metrics: dict[str, object] = {}
    if reaction_result:
        metrics["strictReactionF1"] = reaction_result["strict"]["macroF1"]
        metrics["connectivityF1"] = reaction_result["connectivity"]["macroF1"]
        metrics["reactionRecall"] = reaction_result["strict"]["microRecall"]
    if field_result:
        metrics["conditionAccuracy"] = field_result["conditionAccuracy"]["value"]
        metrics["yieldAccuracy"] = field_result["yieldAccuracy"]["value"]
        metrics["failedReactionRecall"] = field_result["failedReactionRecall"]["value"]
        metrics["evidenceAccuracy"] = field_result["evidenceAccuracy"]["value"]
    metrics["validJsonRate"] = health["validJsonRate"]
    metrics["averageTokens"] = health["averageTokens"]
    metrics["timePerFigureSeconds"] = health["timePerFigureSeconds"]
    metrics["vrph"] = health["vrph"]
    ordered_metrics = {name: metrics.get(name) for name in METRIC_ORDER}

    if reaction_result is None:
        blocked_reasons["strictReactionF1"] = "no task produced a ReviewPackage to match against gold"
        blocked_reasons["connectivityF1"] = blocked_reasons["strictReactionF1"]
        blocked_reasons["reactionRecall"] = blocked_reasons["strictReactionF1"]
    if field_result is None:
        for name in ("conditionAccuracy", "yieldAccuracy", "failedReactionRecall", "evidenceAccuracy"):
            blocked_reasons[name] = "no field records could be built (no ReviewPackage and/or no gold)"
    if health["validJsonRate"] is None:
        blocked_reasons["validJsonRate"] = "no task attempted"
    if health["averageTokens"] is None:
        blocked_reasons["averageTokens"] = "the runner reported no token usage"
    if health["timePerFigureSeconds"] is None:
        blocked_reasons["timePerFigureSeconds"] = "no figure count or no wall time recorded"
    if health["vrph"] is None:
        blocked_reasons["vrph"] = health["vrphNote"]

    outcome = {
        "schemaVersion": SCHEMA_VERSION,
        "runId": run_doc.get("runId"),
        "configId": run_doc.get("configId"),
        "mode": run_doc.get("mode"),
        "runStatus": run_doc.get("status"),
        "notAModelResult": bool(run_doc.get("notAModelResult")),
        "scoreVersion": SCORE_VERSION,
        "generatedAt": utc_now(),
        "scorer": {
            "reaction": "re-implemented from the RxnMiner paper protocol; no RxnMiner code copied",
            "rdkit": chem.RDKIT_VERSION,
            "rdkitAvailable": chem.RDKIT_AVAILABLE,
            "fieldDefinitions": "benchmark/scorers/fields.py",
            "officialProtocol": {
                "implementation": OFFICIAL_PROTOCOL_SCORER,
                "official": False,
                "licenceNote": OFFICIAL_PROTOCOL_LICENCE_NOTE,
                "reportedSeparatelyFrom": [
                    "strictReactionF1",
                    "connectivityF1",
                    "reactionRecall",
                ],
            },
        },
        "metrics": ordered_metrics,
        "blocked": blocked_reasons,
        "tasks": task_rows,
        "details": {
            "reaction": reaction_result,
            "fields": field_result,
            "health": health,
            "officialProtocol": _official_protocol_summary(official_predictions, references),
            "evidenceQuote": evidence_quote.score_run(run_id, out_root),
            "contractProjection": {
                "rawValidTasks": sum(1 for row in task_rows if row.get("contractValidRaw") is True),
                "repairedValidTasks": sum(1 for row in task_rows if row.get("contractValidRepaired") is True),
                "tasksWithProjectionActions": sum(1 for row in task_rows if (row.get("contractProjectionActions") or 0) > 0),
                "totalProjectionActions": sum(int(row.get("contractProjectionActions") or 0) for row in task_rows),
                "note": "Scores use the deterministic contract projection when a run produced one; "
                        "contractValidRaw is the agent's raw contract compliance and is reported separately.",
            },
        },
        "limitations": [
            "scoring unit is the paper, not the ChemRxn-Bench reaction figure (no figure id in the contract)",
            "reference reactions are derived from candidate gold substrate/product SMILES, not from the gated dataset",
            "candidate gold is unverified (gold-seed.json status=candidate_gold)",
            "details.officialProtocol is an independent reimplementation of the published protocol, not the "
            "gated official ChemRxn-Bench scorer; it is reported separately and is not official-compatible",
        ],
    }
    if outcome["notAModelResult"]:
        outcome["limitations"].insert(0, "SYNTHETIC FIXTURE RUN: these numbers validate the scorers and say nothing about any model")
    save_json(run_dir / "scores.json", outcome)
    return outcome


def _official_protocol_summary(
    predictions: dict[str, list], references: dict[str, list]
) -> dict:
    """Run the independent protocol scorer defensively; never fabricate a number.

    ``predictions`` carries the V2 adapter's per-instance records (``{reactants, products,
    _outcome}``) rather than the flat reaction-SMILES strings, so the protocol's failed-answer
    accounting is preserved.  The local strict metrics above are untouched: this is a *separate* line
    of evidence, computed by ``benchmark/scorers/official_protocol.py`` (our own implementation of the
    published protocol, not the gated official scorer).  A failure here is recorded as
    ``{"blocked": <reason>}`` and can never change the local scores.
    """
    if not predictions and not references:
        return {"blocked": "no task produced a ReviewPackage to match against gold"}
    try:
        from benchmark.scorers import official_protocol
    except Exception as exc:  # pragma: no cover - import environment dependent
        return {"blocked": f"official-protocol scorer unavailable: {exc.__class__.__name__}: {exc}"}
    try:
        result = official_protocol.score(predictions, references)
        summary = official_protocol.summarize(result)
    except Exception as exc:  # pragma: no cover - defensive: a scorer bug must not break local scores
        return {"blocked": f"official-protocol scorer failed: {exc.__class__.__name__}: {exc}"}
    return summary


def print_table(outcome: dict) -> None:
    print(f"run {outcome['runId']} ({outcome['mode']}, status={outcome['runStatus']})")
    if outcome["notAModelResult"]:
        print("  NOT A MODEL RESULT - synthetic pipeline fixture")
    for name in METRIC_ORDER:
        value = outcome["metrics"].get(name)
        if value is None:
            reason = outcome["blocked"].get(name, "not measured")
            print(f"  {name:26s} BLOCKED  {reason[:96]}")
        elif isinstance(value, float):
            print(f"  {name:26s} {value:.4f}")
        else:
            print(f"  {name:26s} {value}")
    print(f"  -> {rel(RUN_ROOT / outcome['runId'] / 'scores.json')}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Score a ChemData benchmark run.")
    parser.add_argument("--run", required=True, help="run id under benchmark/runs or a path")
    parser.add_argument("--out", default=str(RUN_ROOT), help="run root")
    parser.add_argument("--json", action="store_true", help="print the scores JSON instead of a table")
    args = parser.parse_args(argv)
    outcome = score_run(args.run, Path(args.out))
    if args.json:
        print(json.dumps(outcome, ensure_ascii=False, indent=2))
    else:
        print_table(outcome)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
