"""O03 paired evaluation: V0.1.2 ChemEx arm vs the Condition-Guard arm on the same 12 dev documents.

Both arms are rebuilt from their own raw ReviewPackages and scored by the *current* field scorer
(which includes the V0.1.3 raw-equivalence fix), so the comparison uses one rule for both sides. The
frozen V0.1.2 numbers are shown alongside, not replaced.
"""
from __future__ import annotations

import json
import pathlib
import random
import sys

REPO = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from benchmark.adapters.reviewpackage_to_gold import gold_seed_to_records, reviewpackage_to_gold_records  # noqa: E402
from benchmark.common import load_json  # noqa: E402
from benchmark.scorers import fields as field_scorer  # noqa: E402

BASELINE = "v012-B02-dfa-dev20"
TREATMENT = "v013-O03b-B02-dev12"
GOLD = "benchmark/fixtures/chemu-v012/gold-seed.json"
OUT = REPO / "benchmark" / "reports" / "v013" / "condition" / "O03B_PAIRED.json"


def collect(run_id: str) -> dict:
    run_dir = REPO / "benchmark" / "runs" / run_id
    run = load_json(run_dir / "run.json")
    manifest = load_json(run_dir / "manifest.json") if (run_dir / "manifest.json").is_file() else {}
    gold = load_json(REPO / GOLD)
    per_doc: dict[str, dict] = {}
    pred_records: list[dict] = []
    gold_records: list[dict] = []
    for task in run.get("tasks") or []:
        task_id = task["taskId"]
        raw_path = run_dir / "raw" / f"{task_id}.json"
        if not raw_path.is_file():
            continue
        raw = load_json(raw_path)
        package = raw.get("reviewPackageRepaired") or raw.get("reviewPackage")
        if package is None:
            per_doc[task_id] = {"scored": False, "reason": task.get("errorKind") or "no package"}
            continue
        paper_id = task.get("paperId") or package.get("paperId")
        preds = reviewpackage_to_gold_records(package)
        golds = gold_seed_to_records(gold, paper_id)
        pred_records.extend(preds)
        gold_records.extend(golds)
        result = field_scorer.score_records(preds, golds)
        per_doc[task_id] = {
            "scored": True,
            "paperId": paper_id,
            "conditionMatched": result["conditionAccuracy"]["matched"],
            "conditionTotal": result["conditionAccuracy"]["total"],
            "yieldMatched": result["yieldAccuracy"]["matched"],
            "yieldTotal": result["yieldAccuracy"]["total"],
            "qualifierMatched": result["qualifierPreservedRate"]["matched"],
            "qualifierTotal": result["qualifierPreservedRate"]["total"],
            "contractValidRaw": raw.get("contractProjection", {}).get("rawValid"),
        }
    overall = field_scorer.score_records(pred_records, gold_records) if gold_records else None
    scores_path = run_dir / "scores.json"
    frozen = load_json(scores_path) if scores_path.is_file() else {}
    return {
        "runId": run_id,
        "tasks": len(run.get("tasks") or []),
        "perDoc": per_doc,
        "overall": {
            "conditionMatched": (overall or {}).get("conditionAccuracy", {}).get("matched"),
            "conditionTotal": (overall or {}).get("conditionAccuracy", {}).get("total"),
            "conditionAccuracy": (overall or {}).get("conditionAccuracy", {}).get("value"),
            "yieldMatched": (overall or {}).get("yieldAccuracy", {}).get("matched"),
            "yieldTotal": (overall or {}).get("yieldAccuracy", {}).get("total"),
            "yieldAccuracy": (overall or {}).get("yieldAccuracy", {}).get("value"),
            "qualifierPreservedRate": (overall or {}).get("qualifierPreservedRate", {}).get("value"),
            "rawContractValid": sum(1 for doc in per_doc.values() if doc.get("contractValidRaw")),
        },
        "frozenScores": (frozen.get("metrics") or {}),
    }


def paired(a: dict, b: dict, iterations: int = 4000, seed: int = 20261203) -> dict:
    common = sorted(set(a["perDoc"]) & set(b["perDoc"]))
    common = [task for task in common if a["perDoc"][task].get("scored") and b["perDoc"][task].get("scored")]
    if len(common) < 5:
        return {"pairedDocs": len(common), "ci95": None, "note": "fewer than 5 paired documents"}
    point_a = sum(a["perDoc"][t]["conditionMatched"] for t in common) / sum(a["perDoc"][t]["conditionTotal"] for t in common)
    point_b = sum(b["perDoc"][t]["conditionMatched"] for t in common) / sum(b["perDoc"][t]["conditionTotal"] for t in common)
    rng = random.Random(seed)
    deltas = []
    for _ in range(iterations):
        sample = [common[rng.randrange(len(common))] for _ in range(len(common))]
        total = sum(a["perDoc"][t]["conditionTotal"] for t in sample)
        if not total:
            continue
        da = sum(a["perDoc"][t]["conditionMatched"] for t in sample) / total
        db = sum(b["perDoc"][t]["conditionMatched"] for t in sample) / total
        deltas.append(db - da)
    deltas.sort()
    return {
        "pairedDocs": len(common),
        "pairedTaskIds": common,
        "baselineConditionAccuracyOnPaired": point_a,
        "treatmentConditionAccuracyOnPaired": point_b,
        "delta": point_b - point_a,
        "ci95": [deltas[int(0.025 * len(deltas))], deltas[int(0.975 * len(deltas)) - 1]] if deltas else None,
        "iterations": iterations,
    }


def main() -> int:
    baseline = collect(BASELINE)
    treatment = collect(TREATMENT)
    comparison = paired(baseline, treatment)
    document = {
        "schemaVersion": "chemex-v013-paired/1.0.0",
        "experiment": "O03B",
        "question": "Does the Condition Guard (scan-text/batch registered as Host tool commands + condition-disambiguation reference) beat the frozen V0.1.2 ChemEx arm on the same documents?",
        "design": {"baselineRun": BASELINE, "treatmentRun": TREATMENT, "sameManifest": "benchmark/manifests/v012/text/chemu-dev.json (first 12 tasks)",
                   "sameModel": "deepseek-v4.1-flash via opencode-go", "scoredBy": "benchmark/scorers/fields.py as of V0.1.3 (raw-equivalence fix in both arms)"},
        "scorerRule": "raw_equivalence_v013",
        "baseline": baseline,
        "treatment": treatment,
        "paired": comparison,
        "o03Metrics": {
            "conditionAccuracy": (treatment["overall"] or {}).get("conditionAccuracy"),
            "yieldAccuracy": (treatment["overall"] or {}).get("yieldAccuracy"),
            "conditionBaseline": (baseline["overall"] or {}).get("conditionAccuracy"),
            "pairedDelta": comparison.get("delta"),
            "pairedCi95": comparison.get("ci95"),
            "pairedDocs": comparison.get("pairedDocs"),
        },
        "taskCompletion": {"baseline": f'{baseline["tasks"]} tasks', "treatment": f'{treatment["tasks"]} tasks'},
        "status": "measured" if treatment["overall"] and treatment["overall"].get("conditionTotal") else "open",
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"baseline": (baseline["overall"] or {}).get("conditionAccuracy"),
                      "treatment": (treatment["overall"] or {}).get("conditionAccuracy"),
                      "delta": comparison.get("delta"), "ci95": comparison.get("ci95"),
                      "pairedDocs": comparison.get("pairedDocs")}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
