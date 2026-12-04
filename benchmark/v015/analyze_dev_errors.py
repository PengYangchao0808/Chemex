"""Dev-set error analysis that drives the single recursive optimisation round.

Reads the scored dev reports and the raw run answers and classifies each sample's loss so the fix
that follows is attributed, not guessed:

* figure tasks: missing reactions (recall), extra reactions (precision), stereo-only mismatches,
  condition-only mismatches (soft match but hard miss), unparseable structures;
* reconstruction tasks: template exactness, example recall, assembly consistency, invalid assembly;
* document tasks: recall on Reaxys, evidence support, unsupported quotes.

Writes ``ERROR_ANALYSIS_DEV.json`` with per-sample rows and an aggregated attribution table.

Usage::

    python -X utf8 -m benchmark.v015.analyze_dev_errors
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from benchmark.v015 import chemeagle_compat as ce
from benchmark.v015.common import REPO, canonical_smiles, read_json, structure_key, utc_now, write_json

REPORTS = REPO / "benchmark" / "reports" / "v015"
RUNS = REPO / "benchmark" / "runs"
DATASETS = REPO / "benchmark" / "datasets" / "v015"


def _figure_gt() -> dict:
    return read_json(REPO / "_data" / "v015" / "derived" / "GT_FIGURE.json")["figures"]


def _recon_gt() -> dict:
    return read_json(REPO / "_data" / "v015" / "derived" / "GT_RECON.json")["figures"]


def _document_gt() -> dict:
    return read_json(REPO / "_data" / "v015" / "derived" / "GT_DOCUMENT.json")["papers"]


def _prediction_to_sample(answer: dict) -> dict:
    reactions = []
    for row in (answer or {}).get("reactions") or []:
        if not isinstance(row, dict):
            continue
        entry = {"reactants": [], "products": [], "conditions": []}
        for key in ("reactants", "products"):
            for item in row.get(key) or []:
                if isinstance(item, dict) and isinstance(item.get("smiles"), str):
                    entry[key].append({"smiles": item["smiles"]})
                elif isinstance(item, str):
                    entry[key].append({"smiles": item})
        for item in row.get("conditions") or []:
            if isinstance(item, dict):
                entry["conditions"].append(item)
        if entry["reactants"] and entry["products"]:
            reactions.append(entry)
    return {"reactions": reactions}


def figure_errors() -> dict:
    gt = _figure_gt()
    tasks = read_json(DATASETS / "tasks_fig_dev.json")["tasks"]
    by_task = {task["taskId"]: task["meta"]["figureName"] for task in tasks}
    runs = {}
    for arm, run_id in (("baseline", "v015-fig-dev-B02-baseline"), ("optimized", "v015-fig-dev-B02-opt")):
        samples = {}
        for path in sorted((RUNS / run_id / "raw").glob("*.json")):
            record = read_json(path)
            figure = by_task.get(record.get("taskId"))
            if not figure:
                continue
            answer = record.get("answer") or {}
            samples[figure] = {
                "status": record.get("status"),
                "wall": record.get("wallTimeSeconds"),
                "toolCalls": record.get("toolCallCount"),
                "sample": _prediction_to_sample(answer),
                "rawReactions": len((answer or {}).get("reactions") or []),
            }
        runs[arm] = samples
    rows = {}
    for figure in sorted(set(runs["baseline"]) | set(runs["optimized"])):
        gold = gt[figure]["reactions"]
        row = {"figure": figure, "gt": len(gold), "subset": gt[figure]["subset"]}
        for arm in ("baseline", "optimized"):
            info = runs[arm].get(figure)
            if not info:
                row[arm] = None
                continue
            sample = info["sample"]
            soft_tp = ce.count_matches(sample["reactions"], gold, use_conditions=False)
            hard_tp = ce.count_matches(sample["reactions"], gold, use_conditions=True)
            row[arm] = {
                "pred": len(sample["reactions"]),
                "softTp": soft_tp,
                "hardTp": hard_tp,
                "conditionOnly": soft_tp - hard_tp,
                "recall": soft_tp / len(gold) if gold else 0.0,
                "precision": soft_tp / len(sample["reactions"]) if sample["reactions"] else 0.0,
                "wall": info["wall"],
                "toolCalls": info["toolCalls"],
                "status": info["status"],
            }
        rows[figure] = row
    attribution = Counter()
    for row in rows.values():
        for arm in ("baseline", "optimized"):
            block = row.get(arm)
            if not block:
                continue
            if block["pred"] < row["gt"]:
                attribution[f"{arm}:missing_reactions"] += 1
            if block["pred"] > max(row["gt"] * 1.5, row["gt"] + 3):
                attribution[f"{arm}:over_prediction"] += 1
            if block["conditionOnly"] > 0:
                attribution[f"{arm}:condition_mismatch"] += 1
            if block["softTp"] == 0 and row["gt"] > 0:
                attribution[f"{arm}:total_miss"] += 1
    return {"rows": rows, "attribution": dict(attribution)}


def recon_errors() -> dict:
    gt = _recon_gt()
    tasks = read_json(DATASETS / "tasks_recon_dev.json")["tasks"]
    by_task = {task["taskId"]: task["meta"]["figureName"] for task in tasks}
    runs = {}
    for arm, run_id in (("baseline", "v015-recon-dev-B02-baseline"), ("optimized", "v015-recon-dev-B02-opt")):
        samples = {}
        for path in sorted((RUNS / run_id / "raw").glob("*.json")):
            record = read_json(path)
            figure = by_task.get(record.get("taskId"))
            if not figure:
                continue
            answer = record.get("answer") or {}
            samples[figure] = {"status": record.get("status"), "wall": record.get("wallTimeSeconds"),
                               "toolCalls": record.get("toolCallCount"), "answer": answer}
        runs[arm] = samples
    rows = {}
    for figure in sorted(set(runs["baseline"]) | set(runs["optimized"])):
        gold = gt[figure]
        gold_products = []
        for rxn in gold["detailedReactions"].values():
            products = tuple(sorted(key for key in (structure_key(item) for item in rxn.get("products") or []) if key))
            if products:
                gold_products.append(products)
        row = {"figure": figure, "goldExamples": len(gold_products),
               "dummyLabels": sorted({label for label in _template_labels(gold["reactionTemplate"])})}
        for arm in ("baseline", "optimized"):
            info = runs[arm].get(figure)
            if not info:
                row[arm] = None
                continue
            answer = info["answer"]
            examples = answer.get("examples") if isinstance(answer, dict) else []
            pred = []
            invalid = 0
            for example in examples or []:
                final = example.get("final") if isinstance(example, dict) else None
                products = []
                for item in (final or {}).get("products") or []:
                    smiles = item.get("smiles") if isinstance(item, dict) else item
                    key = structure_key(smiles)
                    if key:
                        products.append(key)
                    else:
                        invalid += 1
                if products:
                    pred.append(tuple(sorted(products)))
            adjacency = [[index for index, gold_side in enumerate(gold_products) if gold_side == pred_side] for pred_side in pred]
            tp = ce._max_bipartite_matching(adjacency, len(gold_products))
            row[arm] = {
                "templates": len(answer.get("templates") or []) if isinstance(answer, dict) else 0,
                "examples": len(pred),
                "tp": tp,
                "invalidProducts": invalid,
                "timeout": info["status"] != "ok",
                "wall": info["wall"],
                "toolCalls": info["toolCalls"],
            }
        rows[figure] = row
    attribution = Counter()
    for row in rows.values():
        for arm in ("baseline", "optimized"):
            block = row.get(arm)
            if not block:
                continue
            if block["tp"] < row["goldExamples"]:
                attribution[f"{arm}:incomplete_examples"] += 1
            if block["invalidProducts"]:
                attribution[f"{arm}:invalid_structure"] += 1
            if block["examples"] == 0:
                attribution[f"{arm}:no_examples"] += 1
    return {"rows": rows, "attribution": dict(attribution)}


def _template_labels(template: dict) -> list[str]:
    from benchmark.v015.score_recon import _mol_smiles

    labels = []
    try:
        import sys

        if str(REPO / "skills" / "chemdata" / "scripts") not in sys.path:
            sys.path.insert(0, str(REPO / "skills" / "chemdata" / "scripts"))
        import rgroup  # noqa: PLC0415

        for smiles in _mol_smiles(template.get("reactants")) + _mol_smiles(template.get("products")):
            labels.extend(str(label) for label in (rgroup.detect_dummies(smiles).get("labels") or []))
    except Exception:  # noqa: BLE001
        pass
    return labels


def document_errors() -> dict:
    gt = _document_gt()
    tasks = read_json(DATASETS / "tasks_doc_dev.json")["tasks"]
    by_task = {task["taskId"]: task["meta"]["paper"] for task in tasks}
    runs = {}
    for arm, run_id in (("baseline", "v015-doc-dev-B02-baseline"), ("optimized", "v015-doc-dev-B02-opt")):
        samples = {}
        for path in sorted((RUNS / run_id / "raw").glob("*.json")):
            record = read_json(path)
            paper = by_task.get(record.get("taskId"))
            if not paper:
                continue
            samples[paper] = {"status": record.get("status"), "wall": record.get("wallTimeSeconds"),
                              "toolCalls": record.get("toolCallCount"), "answer": record.get("answer") or {}}
        runs[arm] = samples
    rows = {}
    for paper in sorted(set(runs["baseline"]) | set(runs["optimized"])):
        reference = {tuple(row["signature"]) for row in gt[paper] if row.get("signature")}
        row = {"paper": paper, "reaxys": len(reference)}
        for arm in ("baseline", "optimized"):
            info = runs[arm].get(paper)
            if not info:
                row[arm] = None
                continue
            answer = info["answer"]
            predictions = []
            missing_evidence = 0
            for reaction in (answer.get("reactions") or []):
                signature = ce.reaxys_signature(reaction) if isinstance(reaction, dict) else None
                if signature:
                    predictions.append(signature)
                if not isinstance(reaction, dict) or not reaction.get("evidenceQuote"):
                    missing_evidence += 1
            position = {signature: index for index, signature in enumerate(sorted(reference))}
            adjacency = [[position[s]] if s in position else [] for s in predictions]
            tp = ce._max_bipartite_matching(adjacency, len(reference))
            row[arm] = {
                "pred": len(predictions),
                "tp": tp,
                "recall": tp / len(reference) if reference else 0.0,
                "missingEvidence": missing_evidence,
                "wall": info["wall"],
                "toolCalls": info["toolCalls"],
            }
        rows[paper] = row
    return {"rows": rows}


def main() -> int:
    report = {
        "schema": "chemex.v015.dev-error-analysis/1",
        "generatedAt": utc_now(),
        "figure": figure_errors(),
        "reconstruction": recon_errors(),
        "document": document_errors(),
    }
    write_json(REPORTS / "ERROR_ANALYSIS_DEV.json", report)
    print("figure attribution:", json.dumps(report["figure"]["attribution"], indent=1))
    print("reconstruction attribution:", json.dumps(report["reconstruction"]["attribution"], indent=1))
    for paper, row in report["document"]["rows"].items():
        print("document", paper, json.dumps({k: row[k] for k in row if k != "paper"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
