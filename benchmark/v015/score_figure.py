"""Score the V0.1.5 figure-level extraction runs with the ChemEAGLE-compatible rules.

Primary metrics are the published ChemEAGLE ``soft`` (structures only) and ``hard`` (structures +
drawn conditions) F1, computed with the dependency-free port in ``chemeagle_compat``.  Secondary
metrics are stereo-aware variants, condition-text agreement, invalid-structure counts and paired
bootstrap comparisons between two runs on the identical task set.

Usage::

    python -X utf8 -m benchmark.v015.score_figure \
        --run v015-fig-dev-B02-baseline:v014 --run v015-fig-dev-B02-opt:v015 \
        --tasks benchmark/datasets/v015/tasks_fig_dev.json \
        --out benchmark/reports/v015/FIGURE_DEV.json
"""
from __future__ import annotations

import argparse
import json
import random
from collections import Counter
from pathlib import Path

from benchmark.v015 import chemeagle_compat as ce
from benchmark.v015.common import REPO, REPORTS, canonical_smiles, read_json, utc_now, write_json

RUNS = REPO / "benchmark" / "runs"
SEED = 20261204
BOOTSTRAP_ROUNDS = 2000

ROLE_ALIASES = {
    "reagent": "reagent",
    "reagents": "reagent",
    "solvent": "solvent",
    "solvents": "solvent",
    "catalyst": "catalyst",
    "catalysts": "catalyst",
    "base": "base",
    "temperature": "temperature",
    "temp": "temperature",
    "time": "time",
    "yield": "yield",
    "dr": "dr",
    "ee": "ee",
    "other": "other",
}


def _structure(item) -> dict | None:
    """Normalise one predicted/GT structure entry to {'smiles','label'} or None."""
    if isinstance(item, str):
        if not item.strip():
            return None
        return {"smiles": item.strip(), "label": None}
    if not isinstance(item, dict):
        return None
    smiles = item.get("smiles")
    if not isinstance(smiles, str) or not smiles.strip():
        return None
    label = item.get("label")
    return {"smiles": smiles.strip(), "label": str(label) if label not in (None, "", "None") else None}


def _condition(item) -> dict | None:
    if not isinstance(item, dict):
        return None
    text = item.get("text")
    if not isinstance(text, str) or not text.strip():
        text = ""
    role = ROLE_ALIASES.get(str(item.get("role") or "other").strip().lower(), "other")
    smiles = item.get("smiles")
    label = item.get("label")
    return {
        "role": role,
        "text": text.strip(),
        "smiles": smiles.strip() if isinstance(smiles, str) and smiles.strip() else None,
        "label": str(label) if label not in (None, "", "None") else None,
    }


def prediction_to_sample(answer) -> dict:
    """Coerce one parsed answer into the ChemEAGLE sample shape (never repairs chemistry)."""
    reactions = []
    if isinstance(answer, dict):
        rows = answer.get("reactions")
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                entry = {"reactants": [], "products": [], "conditions": []}
                for key in ("reactants", "products"):
                    values = row.get(key)
                    if isinstance(values, list):
                        entry[key] = [item for item in (_structure(value) for value in values) if item]
                conditions = row.get("conditions")
                if isinstance(conditions, list):
                    entry["conditions"] = [
                        item for item in (_condition(value) for value in conditions) if item
                    ]
                if entry["reactants"] and entry["products"]:
                    reactions.append(entry)
        elif isinstance(answer.get("reaction"), list):
            return prediction_to_sample({"reactions": answer["reaction"]})
    return {"reactions": reactions}


def load_run(run_id: str, task_file: Path) -> dict:
    payload = read_json(task_file)
    tasks = payload["tasks"] if isinstance(payload, dict) else payload
    by_task = {task["taskId"]: task for task in tasks}
    raw_dir = RUNS / run_id / "raw"
    if not raw_dir.is_dir():
        raise SystemExit(f"run raw dir missing: {raw_dir}")
    samples = {}
    records = {}
    for path in sorted(raw_dir.glob("*.json")):
        record = read_json(path)
        task_id = record.get("taskId") or path.stem
        task = by_task.get(task_id)
        if task is None:
            continue
        figure = task["meta"]["figureName"]
        records[figure] = {
            "taskId": task_id,
            "status": record.get("status"),
            "wallTimeSeconds": record.get("wallTimeSeconds"),
            "toolCallCount": record.get("toolCallCount"),
            "answerParsed": record.get("answerParsed"),
            "errorKind": record.get("errorKind"),
            "sessionId": record.get("sessionId"),
        }
        if record.get("status") == "ok" and record.get("answer") is not None:
            samples[figure] = prediction_to_sample(record["answer"])
        else:
            samples[figure] = {"reactions": []}
    summary_path = RUNS / run_id / "run.json"
    summary = read_json(summary_path) if summary_path.is_file() else {}
    return {"runId": run_id, "samples": samples, "records": records, "summary": summary}


def load_gt() -> dict[str, dict]:
    payload = read_json(REPO / "_data" / "v015" / "derived" / "GT_FIGURE.json")
    return payload["figures"]


def _tokenise(text: str) -> list[str]:
    import re

    return [token for token in re.split(r"[^0-9A-Za-z%°]+", text.lower()) if token]


def condition_agreement(pred: dict, gt: dict) -> dict:
    """Condition-token F1 and yield exactness for one matched reaction pair."""
    pred_tokens = Counter()
    for cond in pred.get("conditions") or []:
        pred_tokens.update(_tokenise(f'{cond.get("role", "")} {cond.get("text", "")}'))
    gt_tokens = Counter()
    for cond in gt.get("conditions") or []:
        gt_tokens.update(_tokenise(f'{cond.get("role", "")} {cond.get("text", "")}'))
    intersection = sum((pred_tokens & gt_tokens).values())
    precision = intersection / sum(pred_tokens.values()) if pred_tokens else 0.0
    recall = intersection / sum(gt_tokens.values()) if gt_tokens else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    pred_yields = [c.get("text", "") for c in pred.get("conditions") or [] if c.get("role") == "yield"]
    gt_yields = [c.get("text", "") for c in gt.get("conditions") or [] if c.get("role") == "yield"]
    yield_match = None
    if gt_yields:
        import re

        def numbers(values):
            out = set()
            for value in values:
                out.update(re.findall(r"\d+(?:\.\d+)?", value))
            return out

        yield_match = bool(numbers(pred_yields) & numbers(gt_yields))
    return {"conditionTokenF1": f1, "predictedYield": bool(pred_yields), "yieldMatch": yield_match}


def score_one_run(run: dict, gt: dict, names: list[str], *, stereo: bool = False) -> dict:
    samples = run["samples"]
    soft_tp = hard_tp = n_pred = n_gt = 0
    invalid = 0
    per_sample = {}
    matched_pairs: list[tuple[dict, dict]] = []
    for name in names:
        gt_rxns = gt[name]["reactions"]
        pred_rxns = (samples.get(name) or {}).get("reactions") or []
        for rxn in pred_rxns:
            for item in rxn.get("reactants", []) + rxn.get("products", []):
                if canonical_smiles(item.get("smiles")) is None:
                    invalid += 1
        sample_soft_tp = ce.count_matches(pred_rxns, gt_rxns, use_conditions=False, stereo=stereo)
        sample_hard_tp = ce.count_matches(pred_rxns, gt_rxns, use_conditions=True, stereo=stereo)
        gt_hit, pred_hit = ce.per_reaction_matches(pred_rxns, gt_rxns, use_conditions=False, stereo=stereo)
        for pred_index, gt_index in zip(pred_hit, gt_hit):
            matched_pairs.append((pred_rxns[pred_index], gt_rxns[gt_index]))
        per_sample[name] = {
            "subset": gt[name]["subset"],
            "gtReactions": len(gt_rxns),
            "predReactions": len(pred_rxns),
            "softTp": sample_soft_tp,
            "hardTp": sample_hard_tp,
            "invalidStructures": invalid,
        }
        soft_tp += sample_soft_tp
        hard_tp += sample_hard_tp
        n_pred += len(pred_rxns)
        n_gt += len(gt_rxns)
    agreements = [condition_agreement(pred, gt_rxn) for pred, gt_rxn in matched_pairs]
    condition_f1 = sum(item["conditionTokenF1"] for item in agreements) / len(agreements) if agreements else 0.0
    yield_matches = [item["yieldMatch"] for item in agreements if item["yieldMatch"] is not None]
    record_status = run["records"]
    ok_count = sum(1 for name in names if record_status.get(name, {}).get("status") == "ok")
    session_tokens = run.get("tokens") or {}
    return {
        "runId": run["runId"],
        "stereoAware": stereo,
        "taskCount": len(names),
        "tasksOk": ok_count,
        "completionRate": ok_count / len(names) if names else None,
        "soft": ce.aggregate_prf(soft_tp, n_pred, n_gt),
        "hard": ce.aggregate_prf(hard_tp, n_pred, n_gt),
        "conditionTokenF1OnMatched": condition_f1,
        "yieldExactOnMatched": (sum(1 for value in yield_matches if value) / len(yield_matches)) if yield_matches else None,
        "invalidStructureCount": invalid,
        "perSample": per_sample,
        "sampleCount": len(names),
        "wallTimeSeconds": sum(float(record_status.get(name, {}).get("wallTimeSeconds") or 0) for name in names),
        "toolCallCount": sum(int(record_status.get(name, {}).get("toolCallCount") or 0) for name in names),
        "tokens": session_tokens,
    }


def paired_bootstrap(
    run_a: dict,
    run_b: dict,
    gt: dict,
    names: list[str],
    *,
    rounds: int = BOOTSTRAP_ROUNDS,
    seed: int = SEED,
    stereo: bool = False,
) -> dict:
    """Cluster bootstrap over figures of the corpus-level metric difference (B - A)."""
    rng = random.Random(seed)
    rows = []
    for name in names:
        gt_rxns = gt[name]["reactions"]
        row = {"name": name}
        for tag, run in (("a", run_a), ("b", run_b)):
            pred_rxns = (run["samples"].get(name) or {}).get("reactions") or []
            row[f"{tag}_tp"] = ce.count_matches(pred_rxns, gt_rxns, use_conditions=False, stereo=stereo)
            row[f"{tag}_n_pred"] = len(pred_rxns)
            row[f"{tag}_n_gt"] = len(gt_rxns)
        rows.append(row)

    def corpus_f1(tp: int, n_pred: int, n_gt: int) -> float:
        precision = tp / n_pred if n_pred else 0.0
        recall = tp / n_gt if n_gt else 0.0
        return 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0

    baseline = corpus_f1(
        sum(row["b_tp"] for row in rows), sum(row["b_n_pred"] for row in rows), sum(row["b_n_gt"] for row in rows)
    ) - corpus_f1(
        sum(row["a_tp"] for row in rows), sum(row["a_n_pred"] for row in rows), sum(row["a_n_gt"] for row in rows)
    )
    deltas = []
    for _ in range(rounds):
        sample = [rows[rng.randrange(len(rows))] for _ in rows]
        f1_a = corpus_f1(
            sum(row["a_tp"] for row in sample), sum(row["a_n_pred"] for row in sample), sum(row["a_n_gt"] for row in sample)
        )
        f1_b = corpus_f1(
            sum(row["b_tp"] for row in sample), sum(row["b_n_pred"] for row in sample), sum(row["b_n_gt"] for row in sample)
        )
        deltas.append(f1_b - f1_a)
    deltas.sort()
    return {
        "metric": "softF1" if not stereo else "stereoSoftF1",
        "contrast": "B-A",
        "n": len(rows),
        "pointDelta": baseline,
        "ci95": [deltas[int(0.025 * rounds)], deltas[int(0.975 * rounds) - 1]],
        "bootstrapMean": sum(deltas) / len(deltas),
        "pDeltaGt0": sum(1 for value in deltas if value > 0) / len(deltas),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", action="append", required=True, help="runId:label")
    parser.add_argument("--tasks", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--stereo", action="store_true", help="also report stereo-aware metrics")
    args = parser.parse_args(argv)

    gt = load_gt()
    task_file = Path(args.tasks)
    payload = read_json(task_file)
    tasks = payload["tasks"] if isinstance(payload, dict) else payload
    names = [task["meta"]["figureName"] for task in tasks]
    missing = [name for name in names if name not in gt]
    if missing:
        raise SystemExit(f"GT missing for {len(missing)} figures, e.g. {missing[:3]}")

    runs = []
    for spec in args.run:
        run_id, _, label = spec.partition(":")
        runs.append((label or run_id, load_run(run_id, task_file)))

    report = {"schema": "chemex.v015.figure-scores/1", "generatedAt": utc_now(), "taskFile": str(task_file), "figures": names, "runs": {}}
    for label, run in runs:
        report["runs"][label] = {
            "chemEagleCompatible": score_one_run(run, gt, names, stereo=False),
            "runManifest": {
                key: run["summary"].get(key)
                for key in ("arm", "phase", "toolsetFingerprint", "repoHead", "completionRate")
            },
        }
        if args.stereo:
            report["runs"][label]["stereoAware"] = score_one_run(run, gt, names, stereo=True)

    if len(runs) >= 2:
        comparisons = {}
        for index in range(len(runs)):
            for other in range(index + 1, len(runs)):
                label_a, run_a = runs[index]
                label_b, run_b = runs[other]
                comparisons[f"{label_b}-minus-{label_a}"] = {
                    "softF1": paired_bootstrap(run_a, run_b, gt, names),
                    "hardF1": _paired_hard(run_a, run_b, gt, names),
                }
        report["pairedComparisons"] = comparisons

    out = Path(args.out)
    write_json(out, report)
    for label, block in report["runs"].items():
        soft = block["chemEagleCompatible"]["soft"]
        hard = block["chemEagleCompatible"]["hard"]
        print(f"{label:16s} softF1={soft['f1']:.4f} (P={soft['precision']:.3f} R={soft['recall']:.3f}) "
              f"hardF1={hard['f1']:.4f} completion={block['chemEagleCompatible']['completionRate']}")
    for contrast, block in report.get("pairedComparisons", {}).items():
        ci = block["softF1"]
        print(f"{contrast}: delta={ci['pointDelta']:+.4f} CI95=[{ci['ci95'][0]:+.4f},{ci['ci95'][1]:+.4f}] "
              f"n={ci['n']} p(>0)={ci['pDeltaGt0']:.3f}")
    print(f"wrote {out}")
    return 0


def _paired_hard(run_a, run_b, gt, names) -> dict:
    """Same cluster bootstrap, hard (drawn-condition) metric."""
    rng = random.Random(SEED)
    rows = []
    for name in names:
        gt_rxns = gt[name]["reactions"]
        row = {"name": name}
        for tag, run in (("a", run_a), ("b", run_b)):
            pred_rxns = (run["samples"].get(name) or {}).get("reactions") or []
            row[f"{tag}_tp"] = ce.count_matches(pred_rxns, gt_rxns, use_conditions=True)
            row[f"{tag}_n_pred"] = len(pred_rxns)
            row[f"{tag}_n_gt"] = len(gt_rxns)
        rows.append(row)

    def corpus_f1(tp, n_pred, n_gt):
        precision = tp / n_pred if n_pred else 0.0
        recall = tp / n_gt if n_gt else 0.0
        return 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0

    point = corpus_f1(sum(r["b_tp"] for r in rows), sum(r["b_n_pred"] for r in rows), sum(r["b_n_gt"] for r in rows)) - corpus_f1(
        sum(r["a_tp"] for r in rows), sum(r["a_n_pred"] for r in rows), sum(r["a_n_gt"] for r in rows)
    )
    deltas = []
    for _ in range(BOOTSTRAP_ROUNDS):
        sample = [rows[rng.randrange(len(rows))] for _ in rows]
        deltas.append(
            corpus_f1(sum(r["b_tp"] for r in sample), sum(r["b_n_pred"] for r in sample), sum(r["b_n_gt"] for r in sample))
            - corpus_f1(sum(r["a_tp"] for r in sample), sum(r["a_n_pred"] for r in sample), sum(r["a_n_gt"] for r in sample))
        )
    deltas.sort()
    return {
        "metric": "hardF1",
        "contrast": "B-A",
        "n": len(rows),
        "pointDelta": point,
        "ci95": [deltas[int(0.025 * BOOTSTRAP_ROUNDS)], deltas[int(0.975 * BOOTSTRAP_ROUNDS) - 1]],
        "pDeltaGt0": sum(1 for value in deltas if value > 0) / len(deltas),
    }


if __name__ == "__main__":
    raise SystemExit(main())
