"""O05 ablation: B02 vs B02-S vs B02-T (and B00/B01 controls) on the same dev documents.

The four-cell question is whether ChemEx's advantage comes from the domain skill, from the fixed
deterministic tools, or from both. Every cell is rebuilt from its own raw ReviewPackages and scored by
the current field scorer, restricted to the documents the cell actually completed so the comparison is
explicit about task completion as well as accuracy.
"""
from __future__ import annotations

import json
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from benchmark.adapters.reviewpackage_to_gold import gold_seed_to_records, reviewpackage_to_gold_records  # noqa: E402
from benchmark.common import load_json  # noqa: E402
from benchmark.scorers import fields as field_scorer  # noqa: E402

GOLD = "benchmark/fixtures/chemu-v012/gold-seed.json"
ARMS = {
    "B00": "v012-B00-dev20",
    "B01": "v012-B01-dfa-dev20",
    "B02": "v012-B02-dfa-dev20",
    "B02-S": "v013-B02S-dev6r2",
    "B02-T": "v013-B02T-dev6r2",
}
OUT = REPO / "benchmark" / "reports" / "v013" / "condition" / "O05_ABLATION.json"


def collect(run_id: str) -> dict:
    run_dir = REPO / "benchmark" / "runs" / run_id
    if not (run_dir / "run.json").is_file():
        return {"runId": run_id, "status": "missing"}
    run = load_json(run_dir / "run.json")
    gold = load_json(REPO / GOLD)
    per_doc: dict[str, dict] = {}
    preds, golds = [], []
    raw_contract_valid = 0
    for task in run.get("tasks") or []:
        task_id = task["taskId"]
        raw_path = run_dir / "raw" / f"{task_id}.json"
        if not raw_path.is_file():
            per_doc[task_id] = {"scored": False}
            continue
        raw = load_json(raw_path)
        package = raw.get("reviewPackageRepaired") or raw.get("reviewPackage")
        paper_id = task.get("paperId")
        if package is None or not paper_id:
            per_doc[task_id] = {"scored": False, "errorKind": task.get("errorKind")}
            continue
        if (raw.get("contractProjection") or {}).get("rawValid"):
            raw_contract_valid += 1
        pred = reviewpackage_to_gold_records(package)
        gold_rec = gold_seed_to_records(gold, paper_id)
        preds.extend(pred)
        golds.extend(gold_rec)
        result = field_scorer.score_records(pred, gold_rec)
        per_doc[task_id] = {
            "scored": True,
            "paperId": paper_id,
            "conditionMatched": result["conditionAccuracy"]["matched"],
            "conditionTotal": result["conditionAccuracy"]["total"],
            "yieldMatched": result["yieldAccuracy"]["matched"],
            "yieldTotal": result["yieldAccuracy"]["total"],
        }
    overall = field_scorer.score_records(preds, golds) if golds else None
    total = len(run.get("tasks") or [])
    scored = sum(1 for row in per_doc.values() if row.get("scored"))
    tokens = [row["usage"]["totalTokens"] for row in run.get("tasks") or [] if (row.get("usage") or {}).get("totalTokens")]
    seconds = [row["wallTimeSeconds"] for row in run.get("tasks") or [] if isinstance(row.get("wallTimeSeconds"), (int, float))]
    return {
        "runId": run_id,
        "status": "measured",
        "tasksAttempted": total,
        "tasksScored": scored,
        "taskCompletionRate": (scored / total) if total else None,
        "conditionAccuracy": (overall or {}).get("conditionAccuracy", {}).get("value"),
        "conditionMatched": (overall or {}).get("conditionAccuracy", {}).get("matched"),
        "conditionTotal": (overall or {}).get("conditionAccuracy", {}).get("total"),
        "yieldAccuracy": (overall or {}).get("yieldAccuracy", {}).get("value"),
        "yieldMatched": (overall or {}).get("yieldAccuracy", {}).get("matched"),
        "yieldTotal": (overall or {}).get("yieldAccuracy", {}).get("total"),
        "rawContractValid": raw_contract_valid,
        "averageTokens": (sum(tokens) / len(tokens)) if tokens else None,
        "averageSeconds": (sum(seconds) / len(seconds)) if seconds else None,
        "perDoc": per_doc,
    }


def bootstrap_delta(base: dict, arm: dict, common: list[str], iterations: int = 4000, seed: int = 20261203) -> dict:
    """Paired document bootstrap over the common documents; returns the 95% interval of the delta."""
    import random
    rng = random.Random(seed)
    deltas = []
    for _ in range(iterations):
        sample = [common[rng.randrange(len(common))] for _ in range(len(common))]
        base_total = sum(base[task]["conditionTotal"] for task in sample)
        arm_total = sum(arm[task]["conditionTotal"] for task in sample)
        if not base_total or not arm_total:
            continue
        deltas.append((sum(arm[task]["conditionMatched"] for task in sample) / arm_total)
                      - (sum(base[task]["conditionMatched"] for task in sample) / base_total))
    deltas.sort()
    if not deltas:
        return {"ci95": None}
    return {"ci95": [deltas[int(0.025 * len(deltas))], deltas[int(0.975 * len(deltas)) - 1]],
            "iterations": iterations}


def pairwise(arms: dict[str, dict]) -> list[dict]:
    baseline = arms.get("B02") or {}
    rows = []
    base_docs = {task for task, row in (baseline.get("perDoc") or {}).items() if row.get("scored")}
    for name, arm in arms.items():
        if name == "B02" or arm.get("status") != "measured":
            continue
        common = sorted(base_docs & {task for task, row in (arm.get("perDoc") or {}).items() if row.get("scored")})
        if not common:
            continue
        base_rec = baseline["perDoc"]
        arm_rec = arm["perDoc"]
        base_total = sum(base_rec[task]["conditionTotal"] for task in common)
        arm_total = sum(arm_rec[task]["conditionTotal"] for task in common)
        rows.append({
            "from": "B02",
            "to": name,
            "pairedDocs": len(common),
            "B02ConditionAccuracyOnPaired": (sum(base_rec[task]["conditionMatched"] for task in common) / base_total) if base_total else None,
            "armConditionAccuracyOnPaired": (sum(arm_rec[task]["conditionMatched"] for task in common) / arm_total) if arm_total else None,
            "delta": ((sum(arm_rec[task]["conditionMatched"] for task in common) / arm_total)
                      - (sum(base_rec[task]["conditionMatched"] for task in common) / base_total)) if base_total and arm_total else None,
            "pairedTaskIds": common,
            "pairedBootstrap": bootstrap_delta(base_rec, arm_rec, common),
        })
    return rows


def main() -> int:
    arms = {name: collect(run_id) for name, run_id in ARMS.items()}
    document = {
        "schemaVersion": "chemex-v013-o05-ablation/1.0.0",
        "question": "Does the ChemEx advantage come from the domain skill (B02-S), the deterministic tools (B02-T), or both (B02)?",
        "design": {
            "arms": ARMS,
            "sameManifest": "benchmark/manifests/v012/text/chemu-dev.json (first 6 tasks for the new cells)",
            "sameModel": "deepseek-v4.1-flash via opencode-go",
            "isolationEvidence": "benchmark/reports/v013/runtime/B02S_B02T_ISOLATION.json",
            "scorer": "benchmark/scorers/fields.py as of V0.1.3",
        },
        "armsMeasured": {name: {key: arm.get(key) for key in
                                ("status", "tasksAttempted", "tasksScored", "taskCompletionRate", "conditionAccuracy",
                                 "conditionMatched", "conditionTotal", "yieldAccuracy", "rawContractValid",
                                 "averageTokens", "averageSeconds")}
                         for name, arm in arms.items()},
        "paired": pairwise(arms),
        "interpretationRule": "A cell with fewer scored tasks is not evidence either way until the completion rate is stated next to it; failure to run is not a capability result.",
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for name, row in document["armsMeasured"].items():
        print(name, row["status"], "scored", row["tasksScored"], "/", row["tasksAttempted"],
              "cond", round(row["conditionAccuracy"], 4) if row["conditionAccuracy"] is not None else None,
              "yield", round(row["yieldAccuracy"], 4) if row["yieldAccuracy"] is not None else None)
    for pair in document["paired"]:
        print("B02 ->", pair["to"], "delta", round(pair["delta"], 4) if pair["delta"] is not None else None,
              "on", pair["pairedDocs"], "docs")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
