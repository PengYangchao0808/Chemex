#!/usr/bin/env python3
"""Score the O06-Live integrated arm on one mixed task set.

O06-Live is a single real arm run (full ChemData composition) over four task families in one sweep:
T1 text (condition/yield extraction), T3 stereo OCSR, T4 reaction diagrams, T5 scope figures.  Each
family keeps its own frozen scoring rule; this file reports per-family results and a clearly
labelled descriptive macro average.  It never mixes different sample sets to claim one accuracy.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from benchmark.scorers.fields import score_records  # noqa: E402
from benchmark.v014.common import REPORTS, RUNS, read_json, utc_now, write_json  # noqa: E402
from benchmark.v014.score_t4 import gold_context, score_task as score_t4_task  # noqa: E402
from benchmark.v014.score_t5 import score_task as score_t5_task  # noqa: E402

GOLD_SEED = REPO / "benchmark" / "fixtures" / "chemu-v012" / "gold-seed.json"


def normalize_label(value) -> str:
    text = str(value or "").strip().lower()
    for prefix in ("example", "exp", "_"):
        text = text.replace(prefix + "_", "").replace(prefix + " ", "")
    return "".join(ch for ch in text if ch.isalnum())


def gold_text_records(paper_id: str) -> list[dict]:
    seed = read_json(GOLD_SEED)
    records = []
    for experiment in seed["experiments"]:
        if experiment.get("paperId") != paper_id:
            continue
        conditions = experiment.get("conditions") or {}
        yields = [
            row["yield"]
            for row in experiment.get("productRows") or []
            if isinstance(row.get("yield"), dict)
        ]
        records.append(
            {
                "key": normalize_label(experiment.get("entryLabel")),
                "conditions": conditions,
                "yields": yields,
                "failedOrExcluded": False,
                "evidence": {},
            }
        )
    return records


def pred_text_records(answer: dict | None) -> list[dict]:
    if not isinstance(answer, dict) or not isinstance(answer.get("experiments"), list):
        return []
    records = []
    for experiment in answer["experiments"]:
        if not isinstance(experiment, dict):
            continue
        solvent = experiment.get("solvent") or []
        if isinstance(solvent, str):
            solvent = [solvent]
        conditions = {
            "temperature": experiment.get("temperature"),
            "time": experiment.get("time"),
            "solvent": [{"name": str(name)} for name in solvent if name],
        }
        yield_value = experiment.get("yield")
        yields = [yield_value] if isinstance(yield_value, dict) else []
        records.append(
            {
                "key": normalize_label(experiment.get("label")),
                "conditions": conditions,
                "yields": yields,
                "evidence": {},
            }
        )
    return records


def score_t1(answer: dict | None, meta: dict) -> dict:
    gold_records = gold_text_records(meta.get("paperId"))
    pred_records = pred_text_records(answer)
    if not gold_records:
        return {"answerParsed": answer is not None, "conditionAccuracy": None, "yieldAccuracy": None,
                "goldRecords": 0, "predRecords": len(pred_records)}
    scored = score_records(pred_records, gold_records)
    return {
        "answerParsed": answer is not None,
        "goldRecords": len(gold_records),
        "predRecords": len(pred_records),
        "conditionAccuracy": scored["conditionAccuracy"]["value"],
        "conditionMatched": scored["conditionAccuracy"]["matched"],
        "conditionTotal": scored["conditionAccuracy"]["total"],
        "yieldAccuracy": scored["yieldAccuracy"]["value"],
        "yieldMatched": scored["yieldAccuracy"]["matched"],
        "yieldTotal": scored["yieldAccuracy"]["total"],
    }


def score_t3(answer: dict | None, meta: dict) -> dict:
    gold = meta.get("goldSmiles") or ""
    predicted = ""
    if isinstance(answer, dict):
        predicted = str(answer.get("smiles") or "").strip()
    try:
        from rdkit import Chem, RDLogger

        RDLogger.DisableLog("rdApp.*")
        gold_mol = Chem.MolFromSmiles(gold)
        pred_mol = Chem.MolFromSmiles(predicted) if predicted else None
    except Exception:  # noqa: BLE001
        gold_mol = pred_mol = None
    connectivity = stereo = False
    if gold_mol is not None and pred_mol is not None:
        connectivity = Chem.MolToSmiles(gold_mol, isomericSmiles=False) == Chem.MolToSmiles(pred_mol, isomericSmiles=False)
        stereo = Chem.MolToSmiles(gold_mol, isomericSmiles=True) == Chem.MolToSmiles(pred_mol, isomericSmiles=True)
    return {
        "answerParsed": answer is not None,
        "predictedSmiles": predicted,
        "goldSmiles": gold,
        "validPrediction": pred_mol is not None,
        "connectivityMatch": connectivity,
        "stereoMatch": stereo,
    }


def score_t5(answer: dict | None, meta: dict) -> dict:
    reference = read_json(REPO / meta["machineReference"])
    return score_t5_task(answer, reference, meta, None)


def score_task_dispatch(task: dict, answer: dict | None) -> dict:
    track = task.get("track")
    if track == "T1-text":
        return score_t1(answer, task.get("meta") or {})
    if track == "T3-stereo":
        return score_t3(answer, task.get("meta") or {})
    if track == "T4":
        meta = task.get("meta") or {}
        gold = gold_context(meta["annotationFile"], meta["annotationImageId"])
        return score_t4_task(answer, gold)
    if track == "T5":
        return score_t5(answer, task.get("meta") or {})
    return {"answerParsed": answer is not None}


def _mean(values):
    values = [value for value in values if isinstance(value, (int, float))]
    return sum(values) / len(values) if values else None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", required=True)
    parser.add_argument("--tasks", default="benchmark/v014/tasks/o06.json")
    parser.add_argument("--out", default="benchmark/reports/v014/o06")
    args = parser.parse_args()
    task_payload = read_json(REPO / args.tasks)
    run_id = args.run
    run_dir = RUNS / run_id
    run_summary = read_json(run_dir / "run.json") if (run_dir / "run.json").is_file() else {}
    records = []
    for task in task_payload["tasks"]:
        raw_path = run_dir / "raw" / f"{task['taskId']}.json"
        raw = read_json(raw_path) if raw_path.is_file() else {}
        scored = score_task_dispatch(task, raw.get("answer"))
        records.append(
            {
                "taskId": task["taskId"],
                "track": task.get("track"),
                "status": raw.get("status"),
                "errorKind": raw.get("errorKind"),
                "wallTimeSeconds": raw.get("wallTimeSeconds"),
                "toolCallCount": raw.get("toolCallCount"),
                "toolNames": raw.get("toolNames"),
                **scored,
            }
        )

    by_track: dict[str, list[dict]] = {}
    for record in records:
        by_track.setdefault(record["track"], []).append(record)

    families: dict[str, dict] = {}
    for track, rows in sorted(by_track.items()):
        parsed = [row for row in rows if row.get("answerParsed")]
        family = {
            "tasks": len(rows),
            "answered": len(parsed),
            "completionRate": len(parsed) / len(rows) if rows else None,
            "averageWallTimeSeconds": _mean([row.get("wallTimeSeconds") for row in rows]),
            "averageToolCalls": _mean([row.get("toolCallCount") for row in rows]),
        }
        if track == "T1-text":
            family["conditionAccuracy"] = _mean([row.get("conditionAccuracy") for row in parsed])
            family["yieldAccuracy"] = _mean([row.get("yieldAccuracy") for row in parsed])
            family["conditionTotal"] = sum(row.get("conditionTotal") or 0 for row in parsed)
            family["yieldTotal"] = sum(row.get("yieldTotal") or 0 for row in parsed)
        elif track == "T3-stereo":
            family["connectivityMatchRate"] = _mean([1.0 if row.get("connectivityMatch") else 0.0 for row in parsed])
            family["stereoMatchRate"] = _mean([1.0 if row.get("stereoMatch") else 0.0 for row in parsed])
        elif track == "T4":
            family["moleculeF1"] = _mean([(row.get("moleculeDetection") or {}).get("f1") for row in parsed])
            family["roleAccuracy"] = _mean([(row.get("role") or {}).get("accuracy") for row in parsed])
            family["associationScore"] = _mean([(row.get("association") or {}).get("associationScore") for row in parsed])
            family["diagramExactMatchRate"] = _mean(
                [1.0 if (row.get("topology") or {}).get("diagramExactMatch") else 0.0 for row in parsed]
            )
            family["validSmilesRate"] = _mean([(row.get("smiles") or {}).get("validRate") for row in parsed])
        elif track == "T5":
            family["conditionTokenF1"] = _mean(
                [((row.get("silver") or {}).get("conditionTokenF1") or {}).get("f1") for row in parsed]
            )
            family["productSmilesSetF1"] = _mean(
                [((row.get("silver") or {}).get("productSmilesSetF1") or {}).get("f1") for row in parsed]
            )
            family["markushAgreement"] = _mean(
                [1.0 if (row.get("silver") or {}).get("markushAgreement") else 0.0 for row in parsed]
            )
        families[track] = family

    report = {
        "schemaVersion": "chemex-v014-o06-live/1.0.0",
        "generatedAt": utc_now(),
        "track": "O06-Live",
        "runId": run_id,
        "arm": run_summary.get("arm"),
        "design": {
            "what": "one real integrated arm run over a mixed 24-task set (T1 text, T3 stereo, T4 diagrams, T5 scope figures) in a single sweep",
            "notAComposite": "every task is a real DSH headless agent task recorded under benchmark/runs/<runId>; nothing is copied from another run",
            "taskList": (REPO / args.tasks).relative_to(REPO).as_posix(),
            "composition": task_payload.get("composition"),
        },
        "completion": {
            "tasks": len(records),
            "answered": sum(1 for record in records if record.get("answerParsed")),
            "completionRate": sum(1 for record in records if record.get("answerParsed")) / len(records) if records else None,
            "toolsUsed": sorted({name for record in records for name in (record.get("toolNames") or [])}),
        },
        "families": families,
        "macroAverage": {
            "label": "descriptive only: mean of the four family headline metrics, not a scored target",
            "value": _mean(
                [
                    families.get("T1-text", {}).get("conditionAccuracy"),
                    families.get("T3-stereo", {}).get("connectivityMatchRate"),
                    families.get("T4", {}).get("associationScore"),
                    families.get("T5", {}).get("conditionTokenF1"),
                ]
            ),
        },
        "perTask": records,
    }
    out_path = REPO / args.out / "O06_LIVE_REPORT.json"
    write_json(out_path, report)
    print(json.dumps({key: report[key] for key in ("runId", "completion", "families", "macroAverage")}, ensure_ascii=False, indent=2)[:2500])
    print(f"wrote {out_path.relative_to(REPO).as_posix()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
