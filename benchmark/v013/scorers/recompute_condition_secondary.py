"""Measure the impact of the V0.1.3 scorer fix without touching frozen run artefacts.

The frozen numbers live in each run's ``scores.json`` (written under the V0.1.2 scorer). This script
recomputes the same runs with the corrected ``fields.measure_equal`` and reports both columns, so the
primary V0.1.2 baseline is never overwritten and the correction is an explicitly labelled secondary
metric. No model call is made.
"""
from __future__ import annotations

import json
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from benchmark.adapters.reviewpackage_to_gold import (  # noqa: E402
    gold_seed_to_records,
    reviewpackage_to_gold_records,
)
from benchmark.common import load_json, rel  # noqa: E402
from benchmark.scorers import fields as field_scorer  # noqa: E402

RUNS = [
    "v012-B00-dev20",
    "v012-B00C-dev20",
    "v012-B01-dfa-dev20",
    "v012-B02-dfa-dev20",
    "v012-B00-holdout100",
]
OUT = REPO / "benchmark" / "reports" / "v013" / "scorers" / "SCORER_FIX_IMPACT.json"


def gold_index(manifest_doc: dict) -> tuple[dict, list[str]]:
    per_task: dict[str, str] = {}
    fallback: list[str] = []
    for ref in manifest_doc.get("manifests") or []:
        manifest = load_json(REPO / ref["path"])
        if manifest.get("goldRef"):
            fallback.append(manifest["goldRef"])
        for task_id, meta in (manifest.get("taskMeta") or {}).items():
            gold_ref = (meta or {}).get("goldRef") or manifest.get("goldRef")
            if gold_ref:
                per_task[task_id] = gold_ref
    return per_task, fallback


def count_unmatchable(gold_records: list[dict]) -> dict:
    """Gold fields whose value is absent but whose operator asserts an approximate value."""
    unmatchable = []
    for record in gold_records:
        for field in ("temperature", "time", "concentration"):
            measure = (record.get("conditions") or {}).get(field)
            if isinstance(measure, dict) and measure.get("value") is None and measure.get("operator") in ("~", "="):
                unmatchable.append({"key": record.get("key"), "field": field, "raw": measure.get("raw"),
                                    "operator": measure.get("operator")})
    return {"count": len(unmatchable), "fields": unmatchable}


def recompute(run_id: str) -> dict:
    run_dir = REPO / "benchmark" / "runs" / run_id
    run_doc = load_json(run_dir / "run.json")
    manifest_doc = load_json(run_dir / "manifest.json") if (run_dir / "manifest.json").is_file() else {}
    frozen = load_json(run_dir / "scores.json") if (run_dir / "scores.json").is_file() else {}
    per_task, fallback = gold_index(manifest_doc)
    gold_cache: dict[str, dict] = {}
    pred_records: list[dict] = []
    gold_records: list[dict] = []
    for task in run_doc.get("tasks") or []:
        task_id = task["taskId"]
        raw_path = run_dir / "raw" / f"{task_id}.json"
        if not raw_path.is_file():
            continue
        raw = load_json(raw_path)
        package = raw.get("reviewPackageRepaired") or raw.get("reviewPackage")
        if package is None:
            continue
        gold_ref = per_task.get(task_id) or (fallback[0] if fallback else None)
        if not gold_ref:
            continue
        if gold_ref not in gold_cache:
            gold_cache[gold_ref] = load_json(REPO / gold_ref)
        paper_id = task.get("paperId") or package.get("paperId")
        if not paper_id:
            continue
        pred_records.extend(reviewpackage_to_gold_records(package))
        gold_records.extend(gold_seed_to_records(gold_cache[gold_ref], paper_id))
    corrected = field_scorer.score_records(pred_records, gold_records) if gold_records else None
    frozen_fields = ((frozen.get("details") or {}).get("fields")) or {}
    return {
        "runId": run_id,
        "runPath": rel(run_dir),
        "scoredTasks": len(run_doc.get("tasks") or []),
        "frozenScorer": {
            "conditionAccuracy": (frozen_fields.get("conditionAccuracy") or {}).get("value"),
            "conditionMatched": (frozen_fields.get("conditionAccuracy") or {}).get("matched"),
            "conditionTotal": (frozen_fields.get("conditionAccuracy") or {}).get("total"),
            "yieldAccuracy": (frozen_fields.get("yieldAccuracy") or {}).get("value"),
            "yieldMatched": (frozen_fields.get("yieldAccuracy") or {}).get("matched"),
            "yieldTotal": (frozen_fields.get("yieldAccuracy") or {}).get("total"),
            "qualifierPreservedRate": (frozen_fields.get("qualifierPreservedRate") or {}).get("value"),
        },
        "correctedScorer": {
            "conditionAccuracy": (corrected or {}).get("conditionAccuracy", {}).get("value"),
            "conditionMatched": (corrected or {}).get("conditionAccuracy", {}).get("matched"),
            "conditionTotal": (corrected or {}).get("conditionAccuracy", {}).get("total"),
            "yieldAccuracy": (corrected or {}).get("yieldAccuracy", {}).get("value"),
            "yieldMatched": (corrected or {}).get("yieldAccuracy", {}).get("matched"),
            "yieldTotal": (corrected or {}).get("yieldAccuracy", {}).get("total"),
            "qualifierPreservedRate": (corrected or {}).get("qualifierPreservedRate", {}).get("value"),
        },
        "goldUnmatchableFields": count_unmatchable(gold_records),
    }


def main() -> int:
    rows = [recompute(run_id) for run_id in RUNS if (REPO / "benchmark" / "runs" / run_id / "run.json").is_file()]
    for row in rows:
        frozen_c = row["frozenScorer"]["conditionAccuracy"]
        corrected_c = row["correctedScorer"]["conditionAccuracy"]
        row["conditionDelta"] = (corrected_c - frozen_c) if frozen_c is not None and corrected_c is not None else None
    document = {
        "schemaVersion": "chemex-v013-scorer-fix-impact/1.0.0",
        "generatedBy": "benchmark/v013/scorers/recompute_condition_secondary.py",
        "defect": "measure_equal required a numeric value on both sides once operators agreed, so gold fields with operator '~' and value null (room temperature) were unmatchable by any honest prediction.",
        "fix": "benchmark/scorers/fields.py compares whitespace/case-normalised raw text only when both values are absent and the operator is '~' or '='.",
        "regressionTest": "tests/regression/test_scorer_raw_equivalence.py",
        "policy": "The frozen V0.1.2 numbers stay the primary baseline; these corrected numbers are a labelled secondary metric and both arms are reported under both rules.",
        "runs": rows,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for row in rows:
        print(f'{row["runId"]:22s} frozen={row["frozenScorer"]["conditionAccuracy"]} '
              f'corrected={row["correctedScorer"]["conditionAccuracy"]} delta={row["conditionDelta"]} '
              f'unmatchable={row["goldUnmatchableFields"]["count"]}')
    return 0


if __name__ == "__main__":
    sys.exit(main())
