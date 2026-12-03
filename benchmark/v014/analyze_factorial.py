#!/usr/bin/env python3
"""Wave 2: real 2x2 Skill x Tool factorial analysis on the shared T5 complex-figure set.

Design (identical model, prompt, input bytes, budget, permission preset, task set):

             tools absent        tools present
  skill absent      B01             B02-T
  skill present     B02-S            B02

All four arms run the SAME task ids, so every contrast below is paired per figure.  Accuracy-shaped
numbers are reported twice:

* ``pairedCompleteCase`` — only figures answered by all four arms (never mix valid-sample sets);
* ``endToEnd`` — every task counts, an unanswered/malformed task scores 0 (capability as delivered).

The headline composite ``taskScore`` is the mean of the available normalised sub-scores for that
figure and is labelled descriptive; each component is also reported separately so the composite
cannot hide a regression in one axis.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from benchmark.v014.common import REPORTS, read_json, utc_now, write_json  # noqa: E402

BOOTSTRAP_RESAMPLES = 2000
BOOTSTRAP_SEED = 20261203
CI = (0.025, 0.975)


def dig(record: dict, path: str):
    node = record
    for key in path.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    return node


def value(record: dict, path: str):
    node = dig(record, path)
    if isinstance(node, bool):
        return 1.0 if node else 0.0
    if isinstance(node, (int, float)):
        return float(node)
    return None


OUTCOMES = {
    "taskScore": "__composite__",
    "conditionTokenF1": "silver.conditionTokenF1.f1",
    "productSmilesSetF1": "silver.productSmilesSetF1.f1",
    "templateCountExact": "silver.templateCount.exact",
    "markushAgreement": "silver.markushAgreement",
    "stereoAgreement": "silver.stereoAgreement",
    "exampleCountRecall": "silver.exampleCount.recall",
    "verifiedReactionCountExact": "verified.fields.reactionCount.exact",
    "verifiedHasMarkushExact": "verified.fields.hasMarkush.exact",
    "verifiedConditionKeywordRecall": "verified.fields.conditionKeywords.recall",
    "verifiedRGroupLabelRecall": "verified.fields.rGroupLabels.recall",
    "verifiedYieldRecall": "verified.fields.yieldValues.recall",
}

COMPOSITE_PARTS = [
    "silver.conditionTokenF1.f1",
    "silver.productSmilesSetF1.f1",
    "silver.templateCount.exact",
    "silver.markushAgreement",
    "verified.fields.reactionCount.exact",
    "verified.fields.conditionKeywords.recall",
]


def per_task_metrics(record: dict) -> dict:
    metrics = {}
    for name, path in OUTCOMES.items():
        if path == "__composite__":
            continue
        metrics[name] = value(record, path)
    parts = [value(record, path) for path in COMPOSITE_PARTS]
    parts = [part for part in parts if part is not None]
    metrics["taskScore"] = sum(parts) / len(parts) if parts else None
    metrics["completed"] = 1.0 if record.get("answerParsed") and record.get("silver") else 0.0
    return metrics


def bootstrap_ci(values: list[float], rng: random.Random):
    if not values:
        return None
    samples = sorted(
        sum(values[rng.randrange(len(values))] for _ in values) / len(values)
        for _ in range(BOOTSTRAP_RESAMPLES)
    )
    return {"low": samples[int(CI[0] * len(samples))], "high": samples[int(CI[1] * len(samples)) - 1]}


def summarize(values: dict[str, float | None]) -> dict:
    present = [value for value in values.values() if value is not None]
    return {
        "mean": (sum(present) / len(present)) if present else None,
        "n": len(present),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--t5-report", default="benchmark/reports/v014/t5/T5_RGROUP_BENCHMARK.json")
    parser.add_argument("--out", default="benchmark/reports/v014/factorial/SKILL_TOOL_FACTORIAL_ANALYSIS.json")
    args = parser.parse_args()
    report = read_json(REPO / args.t5_report)
    arms = report["arms"]
    arm_ids = {}
    for run_id, payload in arms.items():
        arm = payload.get("arm")
        if arm:
            arm_ids[arm] = run_id
    missing = [arm for arm in ("B01", "B02-S", "B02-T", "B02") if arm not in arm_ids]
    if missing:
        raise SystemExit(f"factorial needs all four arms in the T5 report; missing {missing}")

    per_arm_tasks = {
        arm: {record["taskId"]: record for record in arms[arm_ids[arm]]["perTask"]}
        for arm in ("B01", "B02-S", "B02-T", "B02")
    }
    common_tasks = sorted(set.intersection(*[set(tasks) for tasks in per_arm_tasks.values()]))
    answered = {
        arm: {task_id for task_id, record in per_arm_tasks[arm].items() if record.get("answerParsed") and record.get("silver")}
        for arm in per_arm_tasks
    }
    all_answered = sorted(set.intersection(*answered.values()))
    rng = random.Random(BOOTSTRAP_SEED)

    metric_matrix: dict[str, dict[str, dict[str, float | None]]] = {name: {} for name in OUTCOMES}
    for name in OUTCOMES:
        for arm in per_arm_tasks:
            metric_matrix[name][arm] = {
                task_id: per_task_metrics(per_arm_tasks[arm][task_id]).get(name) for task_id in common_tasks
            }

    arm_means: dict[str, dict] = {}
    for name in OUTCOMES:
        arm_means[name] = {}
        for arm in per_arm_tasks:
            full = [metric_matrix[name][arm][task_id] for task_id in common_tasks]
            complete = [metric_matrix[name][arm][task_id] for task_id in all_answered]
            e2e = [0.0 if item is None else item for item in full]
            arm_means[name][arm] = {
                "pairedCompleteCase": summarize(dict(enumerate(complete))),
                "endToEnd": summarize(dict(enumerate(e2e))),
                "endToEndMean": (sum(e2e) / len(e2e)) if e2e else None,
            }

    def contrast(arm_a: str, arm_b: str, metric: str, end_to_end: bool):
        """Mean of arm_a - arm_b over the same tasks, with by-task bootstrap CI."""
        differences = []
        for task_id in common_tasks:
            a = metric_matrix[metric][arm_a][task_id]
            b = metric_matrix[metric][arm_b][task_id]
            if end_to_end:
                differences.append((0.0 if a is None else a) - (0.0 if b is None else b))
            else:
                if a is None or b is None:
                    continue
                differences.append(a - b)
        if not differences:
            return {"mean": None, "n": 0, "ci95": None}
        return {
            "mean": sum(differences) / len(differences),
            "n": len(differences),
            "ci95": bootstrap_ci(differences, rng),
        }

    def skill_effect(metric: str, end_to_end: bool):
        # Skill main effect: average of (skill on) minus (skill off), holding tools fixed per cell.
        values = []
        for task_id in common_tasks:
            cell_on_top = metric_matrix[metric]["B02"][task_id]
            cell_on_bottom = metric_matrix[metric]["B02-S"][task_id]
            cell_off_top = metric_matrix[metric]["B02-T"][task_id]
            cell_off_bottom = metric_matrix[metric]["B01"][task_id]
            cells = [cell_on_top, cell_on_bottom, cell_off_top, cell_off_bottom]
            if end_to_end:
                cells = [0.0 if cell is None else cell for cell in cells]
            elif any(cell is None for cell in cells):
                continue
            values.append(((cells[0] + cells[1]) / 2) - ((cells[2] + cells[3]) / 2))
        return {"mean": sum(values) / len(values) if values else None, "n": len(values),
                "ci95": bootstrap_ci(values, rng)}

    def tool_effect(metric: str, end_to_end: bool):
        values = []
        for task_id in common_tasks:
            cell_on_top = metric_matrix[metric]["B02"][task_id]
            cell_on_bottom = metric_matrix[metric]["B02-T"][task_id]
            cell_off_top = metric_matrix[metric]["B02-S"][task_id]
            cell_off_bottom = metric_matrix[metric]["B01"][task_id]
            cells = [cell_on_top, cell_on_bottom, cell_off_top, cell_off_bottom]
            if end_to_end:
                cells = [0.0 if cell is None else cell for cell in cells]
            elif any(cell is None for cell in cells):
                continue
            values.append(((cells[0] + cells[1]) / 2) - ((cells[2] + cells[3]) / 2))
        return {"mean": sum(values) / len(values) if values else None, "n": len(values),
                "ci95": bootstrap_ci(values, rng)}

    def interaction(metric: str, end_to_end: bool):
        values = []
        for task_id in common_tasks:
            cells = [
                metric_matrix[metric]["B02"][task_id],
                metric_matrix[metric]["B02-S"][task_id],
                metric_matrix[metric]["B02-T"][task_id],
                metric_matrix[metric]["B01"][task_id],
            ]
            if end_to_end:
                cells = [0.0 if cell is None else cell for cell in cells]
            elif any(cell is None for cell in cells):
                continue
            values.append((cells[0] - cells[1]) - (cells[2] - cells[3]))
        return {"mean": sum(values) / len(values) if values else None, "n": len(values),
                "ci95": bootstrap_ci(values, rng)}

    effects = {}
    for name in OUTCOMES:
        effects[name] = {
            "skillMainEffect": {
                "pairedCompleteCase": skill_effect(name, False),
                "endToEnd": skill_effect(name, True),
            },
            "toolMainEffect": {
                "pairedCompleteCase": tool_effect(name, False),
                "endToEnd": tool_effect(name, True),
            },
            "interaction": {
                "pairedCompleteCase": interaction(name, False),
                "endToEnd": interaction(name, True),
            },
            "contrasts": {
                "B02_vs_B01": {"pairedCompleteCase": contrast("B02", "B01", name, False), "endToEnd": contrast("B02", "B01", name, True)},
                "B02_vs_B02-S": {"pairedCompleteCase": contrast("B02", "B02-S", name, False), "endToEnd": contrast("B02", "B02-S", name, True)},
                "B02_vs_B02-T": {"pairedCompleteCase": contrast("B02", "B02-T", name, False), "endToEnd": contrast("B02", "B02-T", name, True)},
                "B02-S_vs_B01": {"pairedCompleteCase": contrast("B02-S", "B01", name, False), "endToEnd": contrast("B02-S", "B01", name, True)},
                "B02-T_vs_B01": {"pairedCompleteCase": contrast("B02-T", "B01", name, False), "endToEnd": contrast("B02-T", "B01", name, True)},
            },
        }

    # Execution evidence: completion, wall time, tool usage per arm.
    execution = {}
    for arm in per_arm_tasks:
        records = [per_arm_tasks[arm][task_id] for task_id in common_tasks]
        tool_counts = [record.get("toolCallCount") or 0 for record in records]
        chemistry_calls = sum(
            1
            for record in records
            for name in (record.get("toolNames") or [])
            if str(name).startswith("chemdata_")
        )
        execution[arm] = {
            "runId": arm_ids[arm],
            "tasks": len(records),
            "answered": len(answered[arm] & set(common_tasks)),
            "completionRate": len(answered[arm] & set(common_tasks)) / len(common_tasks) if common_tasks else None,
            "averageToolCalls": (sum(tool_counts) / len(tool_counts)) if tool_counts else None,
            "tasksWithChemdataTool": sum(
                1 for record in records if any(str(name).startswith("chemdata_") for name in (record.get("toolNames") or []))
            ),
            "chemdataToolCalls": chemistry_calls,
            "averageWallTimeSeconds": (
                sum(float(record.get("wallTimeSeconds") or 0) for record in records) / len(records)
            ) if records else None,
            "errorKinds": _counts(record.get("errorKind") for record in records),
        }

    output = {
        "schemaVersion": "chemex-v014-factorial/1.0.0",
        "generatedAt": utc_now(),
        "design": {
            "factors": {"skill": ["absent", "present"], "tools": ["absent", "present"]},
            "cells": {"B01": {"skill": False, "tools": False}, "B02-S": {"skill": True, "tools": False},
                      "B02-T": {"skill": False, "tools": True}, "B02": {"skill": True, "tools": True}},
            "taskSet": "shared T5 complex-scope figures (all four arms, identical task ids)",
            "tasks": len(common_tasks),
            "answeredByAllFour": len(all_answered),
            "model": "deepseek-v4.1-flash via opencode-go (identical)",
            "permissionMode": "workspace-write (identical, no relaxed permissions)",
            "stats": {"bootstrapResamples": BOOTSTRAP_RESAMPLES, "seed": BOOTSTRAP_SEED, "ci": "95% percentile, resampled by figure"},
            "endToEndConvention": "unanswered or unparsed task scores 0 for that outcome",
            "compositeDefinition": "taskScore = mean of available parts: conditionTokenF1, productSmilesSetF1, templateCountExact, markushAgreement, verifiedReactionCountExact, verifiedConditionKeywordRecall",
        },
        "execution": execution,
        "armMeans": arm_means,
        "effects": effects,
        "perTask": {
            arm: {task_id: per_task_metrics(per_arm_tasks[arm][task_id]) for task_id in common_tasks}
            for arm in per_arm_tasks
        },
    }
    out_path = REPO / args.out
    write_json(out_path, output)
    print(json.dumps({"tasks": len(common_tasks), "answeredByAllFour": len(all_answered), "execution": execution},
                     ensure_ascii=False, indent=2)[:2500])
    for metric in ("taskScore", "conditionTokenF1", "productSmilesSetF1", "verifiedReactionCountExact"):
        pick = effects[metric]
        print(metric,
              "skill", pick["skillMainEffect"]["pairedCompleteCase"]["mean"],
              "tool", pick["toolMainEffect"]["pairedCompleteCase"]["mean"],
              "interaction", pick["interaction"]["pairedCompleteCase"]["mean"])
    print(f"wrote {out_path.relative_to(REPO).as_posix()}")
    return 0


def _counts(values) -> dict[str, int]:
    counts: dict[str, int] = {}
    for value in values:
        if value:
            counts[str(value)] = counts.get(str(value), 0) + 1
    return counts


if __name__ == "__main__":
    raise SystemExit(main())
