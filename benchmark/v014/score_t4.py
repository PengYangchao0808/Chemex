#!/usr/bin/env python3
"""Score T4 reaction-diagram extraction against the RxnScribe annotations.

What is scored (and what is not)
--------------------------------
T4 reference annotations are RxnScribe COCO records: a bounding box per drawn object with a
category (structure / text / identifier / supplement) and, per reaction arrow, the sets of bbox ids
that are its reactants, conditions and products.  That reference supports four measured axes the
V0.1.4 brief asks for:

1. molecule recognition  — bbox detection precision/recall/F1 at IoU >= 0.5 plus SMILES validity;
2. reaction roles        — role accuracy on matched structures (reactant / product / condition);
3. arrow association     — per-arrow Jaccard of the reactant set and the product set;
4. reaction topology     — arrow count error, reactant/product side exactness, whole-diagram exact match.

The dataset does NOT carry a reference SMILES per drawn structure, so structure *identity* is not
scored here.  That limitation is reported, not papered over.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from benchmark.v014.common import REPORTS, RUNS, read_json, utc_now, write_json  # noqa: E402

IOU_THRESHOLD = 0.5
ROLES = ("reactant", "product", "condition", "other")


def box_iou(left: list[float], right: list[float]) -> float:
    lx, ly, lw, lh = left
    rx, ry, rw, rh = right
    intersection = max(0.0, min(lx + lw, rx + rw) - max(lx, rx)) * max(0.0, min(ly + lh, ry + rh) - max(ly, ry))
    union = lw * lh + rw * rh - intersection
    return intersection / union if union > 0 else 0.0


def sanitize_box(raw, width: float, height: float):
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return None
    try:
        values = [float(item) for item in raw]
    except (TypeError, ValueError):
        return None
    if any(value != value for value in values):
        return None
    # Some models answer with normalised coordinates; rescale them explicitly and record the mode.
    if values[0] <= 1.5 and values[1] <= 1.5 and values[2] <= 1.5 and values[3] <= 1.5:
        values = [values[0] * width, values[1] * height, values[2] * width, values[3] * height]
        mode = "normalised"
    else:
        mode = "pixels"
    if values[2] <= 0 or values[3] <= 0:
        return None
    return values, mode


def gold_context(annotation_file: str, image_id: int) -> dict:
    annotations = read_json(REPO / annotation_file)
    image = next(item for item in annotations["images"] if item["id"] == image_id)
    structure_boxes = [box for box in image["bboxes"] if box["category_id"] == 1]
    roles: dict[int, set[str]] = {}
    for reaction in image["reactions"]:
        for box_id in reaction.get("reactants") or []:
            roles.setdefault(box_id, set()).add("reactant")
        for box_id in reaction.get("products") or []:
            roles.setdefault(box_id, set()).add("product")
        for box_id in reaction.get("conditions") or []:
            roles.setdefault(box_id, set()).add("condition")
    return {
        "image": image,
        "width": float(image["width"]),
        "height": float(image["height"]),
        "structureBoxes": structure_boxes,
        "roles": roles,
        "reactions": image["reactions"],
        "diagramType": image.get("diagram_type"),
    }


def score_task(answer: dict | None, gold: dict) -> dict:
    width, height = gold["width"], gold["height"]
    result = {
        "answerParsed": answer is not None,
        "structuresGold": len(gold["structureBoxes"]),
        "moleculeDetection": None,
        "role": None,
        "association": None,
        "topology": None,
        "smiles": None,
        "diagramType": None,
    }
    if not answer:
        return result

    raw_molecules = answer.get("molecules") if isinstance(answer.get("molecules"), list) else []
    molecules = []
    normalised_boxes = 0
    for item in raw_molecules:
        if not isinstance(item, dict):
            continue
        boxed = sanitize_box(item.get("bbox"), width, height)
        if not boxed:
            continue
        if boxed[1] == "normalised":
            normalised_boxes += 1
        molecules.append(
            {
                "bbox": boxed[0],
                "smiles": (item.get("smiles") or "").strip(),
                "role": str(item.get("role") or "other").strip().lower(),
                "label": item.get("label"),
            }
        )

    # 1. molecule recognition: greedy IoU matching against annotated structure boxes.
    pairs = []
    for pred_index, molecule in enumerate(molecules):
        for gold_box in gold["structureBoxes"]:
            value = box_iou(molecule["bbox"], gold_box["bbox"])
            if value >= IOU_THRESHOLD:
                pairs.append((value, pred_index, gold_box["id"]))
    pairs.sort(reverse=True)
    matched_pred: dict[int, int] = {}
    matched_gold: set[int] = set()
    for value, pred_index, gold_id in pairs:
        if pred_index in matched_pred or gold_id in matched_gold:
            continue
        matched_pred[pred_index] = gold_id
        matched_gold.add(gold_id)
    gold_total = len(gold["structureBoxes"])
    matched = len(matched_pred)
    precision = matched / len(molecules) if molecules else 0.0
    recall = matched / gold_total if gold_total else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    result["moleculesPred"] = len(molecules)
    result["moleculeDetection"] = {
        "matched": matched,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "normalisedBoxesRescaled": normalised_boxes,
    }

    # 3. arrow association / 2. roles: build predicted reaction sets in gold-bbox-id space.
    raw_reactions = answer.get("reactions") if isinstance(answer.get("reactions"), list) else []
    expected_roles: dict[int, set[str]] = {index: set() for index in range(len(molecules))}
    predicted_reactions = []
    for reaction in raw_reactions:
        if not isinstance(reaction, dict):
            continue
        reactant_ids = {
            matched_pred[index]
            for index in _index_list(reaction.get("reactants"), len(molecules))
            if index in matched_pred
        }
        product_ids = {
            matched_pred[index]
            for index in _index_list(reaction.get("products"), len(molecules))
            if index in matched_pred
        }
        for index in _index_list(reaction.get("reactants"), len(molecules)):
            expected_roles.setdefault(index, set()).add("reactant")
        for index in _index_list(reaction.get("products"), len(molecules)):
            expected_roles.setdefault(index, set()).add("product")
        predicted_reactions.append(
            {
                "reactants": reactant_ids,
                "products": product_ids,
                "conditions": reaction.get("conditions") if isinstance(reaction.get("conditions"), list) else [],
                "yield": reaction.get("yield"),
            }
        )

    # role accuracy on matched structures. Explicit role field wins; otherwise infer from reactions.
    role_evaluated = role_correct = 0
    for pred_index, gold_id in matched_pred.items():
        gold_role_set = gold["roles"].get(gold_id, set())
        if not gold_role_set:
            continue
        role = molecules[pred_index]["role"]
        if role not in ROLES or role == "other":
            inferred = expected_roles.get(pred_index) or set()
            role = next(iter(inferred), "other") if inferred else "other"
        role_evaluated += 1
        if role in gold_role_set:
            role_correct += 1
    result["role"] = {
        "evaluated": role_evaluated,
        "correct": role_correct,
        "accuracy": (role_correct / role_evaluated) if role_evaluated else None,
    }

    # association: greedy one-to-one pairing of predicted arrows to annotated arrows.
    gold_reactions = gold["reactions"]
    scored_pairs = []
    for pred_index, reaction in enumerate(predicted_reactions):
        for gold_index, annotation in enumerate(gold_reactions):
            gold_reactants = set(annotation.get("reactants") or [])
            gold_products = set(annotation.get("products") or [])
            jr = _jaccard(reaction["reactants"], gold_reactants)
            jp = _jaccard(reaction["products"], gold_products)
            value = (jr + jp) / 2
            if value > 0:
                scored_pairs.append((value, pred_index, gold_index, jr, jp))
    scored_pairs.sort(reverse=True)
    used_pred: set[int] = set()
    used_gold: set[int] = set()
    matched_reactions = []
    for value, pred_index, gold_index, jr, jp in scored_pairs:
        if pred_index in used_pred or gold_index in used_gold:
            continue
        used_pred.add(pred_index)
        used_gold.add(gold_index)
        matched_reactions.append({"pred": pred_index, "gold": gold_index, "value": value, "reactants": jr, "products": jp})
    association_value = (
        sum(item["value"] for item in matched_reactions) / max(len(gold_reactions), len(predicted_reactions))
        if gold_reactions or predicted_reactions
        else 0.0
    )
    side_exact = sum(1 for item in matched_reactions if item["reactants"] == 1.0 and item["products"] == 1.0)
    result["association"] = {
        "goldReactions": len(gold_reactions),
        "predReactions": len(predicted_reactions),
        "matchedReactions": len(matched_reactions),
        "associationScore": association_value,
        "pairedDetail": matched_reactions[:12],
    }

    count_exact = len(predicted_reactions) == len(gold_reactions)
    diagram_exact = bool(
        count_exact and len(matched_reactions) == len(gold_reactions) and side_exact == len(gold_reactions)
    )
    result["topology"] = {
        "countGold": len(gold_reactions),
        "countPred": len(predicted_reactions),
        "countAbsError": abs(len(predicted_reactions) - len(gold_reactions)),
        "countExact": count_exact,
        "sideExact": side_exact,
        "sideExactRate": (side_exact / len(gold_reactions)) if gold_reactions else None,
        "diagramExactMatch": diagram_exact,
    }

    smiles = [molecule["smiles"] for molecule in molecules if molecule["smiles"]]
    valid, invalid_examples = _valid_smiles(smiles)
    result["smiles"] = {
        "reported": len(smiles),
        "valid": valid,
        "validRate": (valid / len(smiles)) if smiles else None,
        "invalidExamples": invalid_examples[:5],
    }
    predicted_type = str(answer.get("diagramType") or "").strip().lower() or None
    result["diagramType"] = {
        "gold": gold["diagramType"],
        "pred": predicted_type,
        "correct": predicted_type == str(gold["diagramType"] or "").strip().lower() if predicted_type else False,
    }
    return result


def _index_list(value, length: int) -> list[int]:
    if not isinstance(value, list):
        return []
    out = []
    for item in value:
        try:
            index = int(item)
        except (TypeError, ValueError):
            continue
        if 0 <= index < length:
            out.append(index)
    return out


def _jaccard(left: set[int], right: set[int]) -> float:
    if not left and not right:
        return 0.0
    return len(left & right) / len(left | right)


def _valid_smiles(values: list[str]) -> tuple[int, list[str]]:
    try:
        from rdkit import Chem, RDLogger

        RDLogger.DisableLog("rdApp.*")
    except Exception:  # noqa: BLE001
        return 0, ["rdkit-unavailable"]
    valid = 0
    invalid = []
    for value in values:
        try:
            if Chem.MolFromSmiles(value) is not None:
                valid += 1
            else:
                invalid.append(value[:80])
        except Exception:  # noqa: BLE001
            invalid.append(value[:80])
    return valid, invalid


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def aggregate(records: list[dict]) -> dict:
    scoreable = [record for record in records if record.get("answerParsed")]
    return {
        "tasks": len(records),
        "scoreable": len(scoreable),
        "completionRate": len(scoreable) / len(records) if records else None,
        "moleculePrecision": _mean([r["moleculeDetection"]["precision"] for r in scoreable if r.get("moleculeDetection")]),
        "moleculeRecall": _mean([r["moleculeDetection"]["recall"] for r in scoreable if r.get("moleculeDetection")]),
        "moleculeF1": _mean([r["moleculeDetection"]["f1"] for r in scoreable if r.get("moleculeDetection")]),
        "roleAccuracy": _mean([r["role"]["accuracy"] for r in scoreable if (r.get("role") or {}).get("accuracy") is not None]),
        "associationScore": _mean([r["association"]["associationScore"] for r in scoreable if r.get("association")]),
        "sideExactRate": _mean([r["topology"]["sideExactRate"] for r in scoreable if (r.get("topology") or {}).get("sideExactRate") is not None]),
        "reactionCountExactRate": _mean([1.0 if r["topology"]["countExact"] else 0.0 for r in scoreable if r.get("topology")]),
        "diagramExactMatchRate": _mean([1.0 if r["topology"]["diagramExactMatch"] else 0.0 for r in scoreable if r.get("topology")]),
        "validSmilesRate": _mean([r["smiles"]["validRate"] for r in scoreable if (r.get("smiles") or {}).get("validRate") is not None]),
        "diagramTypeAccuracy": _mean([1.0 if r["diagramType"]["correct"] else 0.0 for r in scoreable if r.get("diagramType")]),
        "moleculeCountAbsError": _mean(
            [abs(r.get("moleculesPred", 0) - r["structuresGold"]) for r in scoreable if r.get("moleculeDetection")]
        ),
    }


def score_run(run_id: str, task_payload: dict) -> dict:
    run_dir = RUNS / run_id
    run_summary = read_json(run_dir / "run.json") if (run_dir / "run.json").is_file() else {}
    records = []
    for task in task_payload["tasks"]:
        raw_path = run_dir / "raw" / f"{task['taskId']}.json"
        raw = read_json(raw_path) if raw_path.is_file() else {}
        gold = gold_context(task["meta"]["annotationFile"], task["meta"]["annotationImageId"])
        scored = score_task(raw.get("answer"), gold)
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
    return {
        "runId": run_id,
        "arm": run_summary.get("arm"),
        "aggregate": aggregate(records),
        "perTask": records,
    }


def _metric_value(record: dict, metric: str):
    if metric == "moleculeF1":
        return (record.get("moleculeDetection") or {}).get("f1")
    if metric == "roleAccuracy":
        return (record.get("role") or {}).get("accuracy")
    if metric == "associationScore":
        return (record.get("association") or {}).get("associationScore")
    if metric == "validSmilesRate":
        return (record.get("smiles") or {}).get("validRate")
    if metric == "reactionCountExact":
        return 1.0 if (record.get("topology") or {}).get("countExact") else 0.0
    if metric == "diagramExactMatch":
        return 1.0 if (record.get("topology") or {}).get("diagramExactMatch") else 0.0
    return None


def paired_comparison(arms: dict, baseline_run: str, treatment_run: str) -> dict:
    """Paired per-task bootstrap of treatment - baseline on the identical task ids."""
    import random

    baseline = {record["taskId"]: record for record in arms[baseline_run]["perTask"]}
    treatment = {record["taskId"]: record for record in arms[treatment_run]["perTask"]}
    common = sorted(set(baseline) & set(treatment))
    rng = random.Random(20261203)
    metrics = ("moleculeF1", "roleAccuracy", "associationScore", "validSmilesRate", "reactionCountExact", "diagramExactMatch")
    out = {"baselineRun": baseline_run, "treatmentRun": treatment_run, "pairedTasks": len(common), "metrics": {}}
    for metric in metrics:
        diffs = []
        for task_id in common:
            left = _metric_value(treatment[task_id], metric)
            right = _metric_value(baseline[task_id], metric)
            if left is None or right is None:
                continue
            diffs.append(float(left) - float(right))
        if not diffs:
            out["metrics"][metric] = {"mean": None, "n": 0, "ci95": None}
            continue
        draws = sorted(sum(diffs[rng.randrange(len(diffs))] for _ in diffs) / len(diffs) for _ in range(2000))
        out["metrics"][metric] = {
            "mean": sum(diffs) / len(diffs),
            "n": len(diffs),
            "ci95": {"low": draws[49], "high": draws[1949]},
            "baselineMean": None,
            "treatmentMean": None,
        }
        aggregate_key = {"reactionCountExact": "reactionCountExactRate", "diagramExactMatch": "diagramExactMatchRate"}.get(metric, metric)
        out["metrics"][metric]["baselineMean"] = arms[baseline_run]["aggregate"].get(aggregate_key)
        out["metrics"][metric]["treatmentMean"] = arms[treatment_run]["aggregate"].get(aggregate_key)
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", required=True, help="comma separated run ids")
    parser.add_argument("--tasks", default="benchmark/v014/tasks/t4.json")
    parser.add_argument("--out", default="benchmark/reports/v014/t4")
    args = parser.parse_args()
    task_payload = read_json(REPO / args.tasks)
    arms = {}
    for run_id in [item.strip() for item in args.runs.split(",") if item.strip()]:
        arms[run_id] = score_run(run_id, task_payload)
        print(f"{run_id}: {json.dumps(arms[run_id]['aggregate'], ensure_ascii=False)}")
    run_ids = list(arms)
    paired = paired_comparison(arms, run_ids[0], run_ids[1]) if len(run_ids) == 2 else None
    report = {
        "schemaVersion": "chemex-v014-t4-reaction-benchmark/1.0.0",
        "generatedAt": utc_now(),
        "track": "T4",
        "dataset": task_payload.get("dataset"),
        "referenceProvenance": {
            "confidence": "human_annotated_upstream (RxnScribe COCO annotations)",
            "annotationFile": (REPO / task_payload["tasks"][0]["meta"]["annotationFile"]).relative_to(REPO).as_posix(),
            "samples": len(task_payload["tasks"]),
            "identityLimited": "No reference SMILES per structure is published with these annotations; structure identity is not scored.",
        },
        "scoringRule": {
            "moleculeMatching": "greedy one-to-one bbox matching at IoU >= 0.5 against category_id=1 boxes",
            "role": "predicted role must be in the annotated role set of the matched bbox",
            "association": "greedy one-to-one arrow pairing; score = mean(reactant Jaccard, product Jaccard) over max(#gold,#pred) arrows",
            "topology": "arrow-count exactness, reactant/product side exactness, whole-diagram exact match",
            "smiles": "RDKit parse validity only (identity not scored)",
        },
        "arms": arms,
        "pairedComparison": paired,
        "out": (REPO / args.out).relative_to(REPO).as_posix(),
    }
    out_path = REPO / args.out / "T4_REACTION_BENCHMARK.json"
    write_json(out_path, report)
    print(f"wrote {out_path.relative_to(REPO).as_posix()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
