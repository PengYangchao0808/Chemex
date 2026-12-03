"""Standalone, independent scoring of a finished run with the published RxnMiner protocol.

    python benchmark/score_official.py --run smoke-fixture
    python benchmark/score_official.py --run fixture-clean --json

This entry point is deliberately **independent of** ``benchmark/score.py`` and of the existing
``benchmark/runs/<runId>/scores.json``: it never reads or overwrites that file.  It

1. reads ``benchmark/runs/<runId>/{run.json,manifest.json}``;
2. rebuilds the prediction projection from ``raw/<taskId>.json`` through the V2 adapter
   (``benchmark/adapters/chemdata_to_official.py``, format ``rxnminer-v2-unified``);
3. takes reference reactions from the resolution-time manifest gold via
   ``benchmark/adapters/reviewpackage_to_gold.gold_seed_reaction_smiles``;
4. scores both sides with ``benchmark/scorers/official_protocol.py`` (our own implementation of the
   published protocol -- **not** the gated official ChemRxn-Bench scorer, which is unavailable);
5. writes ``benchmark/runs/<runId>/scores-official.json``::

       {
         "scorer": "independent-reimplementation-of-rxnminer-protocol",
         "official": false,
         "licenceNote": "...",
         "metrics": {...},
         "perFigure": [...],
         ...
       }

Every number that cannot be computed stays ``null`` and carries a reason under ``blocked``.  The
scoring unit is the paper (``review-package/0.1.0`` carries no reaction-figure id), and reference
reactions come from candidate gold, so the result is **not** comparable to published RxnMiner numbers;
that limitation is recorded in the output.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __package__ in (None, ""):  # allow `python benchmark/score_official.py`
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "benchmark"

from benchmark import chem  # noqa: E402
from benchmark.adapters import chemdata_to_official as c2o  # noqa: E402
from benchmark.adapters import reviewpackage_to_gold as r2g  # noqa: E402
from benchmark.common import RUN_ROOT, SCHEMA_VERSION, load_json, rel, resolve, save_json, utc_now  # noqa: E402
from benchmark.scorers import official_protocol  # noqa: E402

SCORER_ID = "independent-reimplementation-of-rxnminer-protocol"
LICENCE_NOTE = (
    "independent reimplementation of the published RxnMiner/ChemRxn-Bench protocol; NO RxnMiner code "
    "was copied or vendored (RxnMiner is unlicensed and its official scorer ships only inside the "
    "gated ChemRxn-Bench archive, which was not inspected); this is NOT an official score"
)

LIMITATIONS = [
    "scoring unit is the paper, not the ChemRxn-Bench reaction figure (review-package/0.1.0 has no figure id)",
    "reference reactions are derived from candidate gold substrate/product SMILES, not from the gated dataset",
    "the official gated ChemRxn-Bench scorer was not run; these numbers are an independent reimplementation",
    "candidate gold is unverified (gold-seed.json status=candidate_gold)",
]


def find_run(run_id: str, out_root: Path) -> Path:
    direct = Path(run_id)
    if direct.is_dir() and (direct / "run.json").is_file():
        return direct
    candidate = Path(out_root) / run_id
    if candidate.is_dir() and (candidate / "run.json").is_file():
        return candidate
    raise SystemExit(f"run directory not found for {run_id!r} (looked in {out_root} and as a path)")


def _gold_refs_for_tasks(manifest_doc: dict) -> dict[str, str]:
    """taskId -> gold reference path, most specific source first (never guessed)."""
    refs: dict[str, str] = {}
    fallback: list[str] = []
    for task in manifest_doc.get("tasks") or []:
        gold_ref = ((task.get("meta") or {}).get("goldRef"))
        if gold_ref:
            refs[task.get("taskId")] = gold_ref
    for entry in manifest_doc.get("manifests") or []:
        path = entry.get("path")
        if not path:
            continue
        try:
            manifest = load_json(resolve(path))
        except (OSError, json.JSONDecodeError):
            continue
        if manifest.get("goldRef"):
            fallback.append(manifest["goldRef"])
        for task_id, meta in (manifest.get("taskMeta") or {}).items():
            gold_ref = (meta or {}).get("goldRef") or manifest.get("goldRef")
            if gold_ref and task_id not in refs:
                refs[task_id] = gold_ref
    for task in manifest_doc.get("tasks") or []:
        task_id = task.get("taskId")
        if task_id in refs:
            continue
        if fallback:
            refs[task_id] = fallback[0]
    return refs


def _gold_cache(gold_refs: dict[str, str]) -> dict[str, dict]:
    cache: dict[str, dict] = {}
    for gold_ref in gold_refs.values():
        if gold_ref in cache:
            continue
        try:
            cache[gold_ref] = load_json(resolve(gold_ref))
        except (OSError, json.JSONDecodeError):
            continue
    return cache


def _collect(run_dir: Path, run_doc: dict, manifest_doc: dict) -> tuple[dict, dict, list[dict]]:
    """Rebuild per-paper predictions (V2 adapter) and references (manifest gold)."""
    gold_refs = _gold_refs_for_tasks(manifest_doc)
    gold_cache = _gold_cache(gold_refs)
    predictions: dict[str, list[dict]] = {}
    references: dict[str, list[str]] = {}
    task_rows: list[dict] = []
    for task in run_doc.get("tasks") or []:
        task_id = task.get("taskId")
        paper_id = task.get("paperId")
        raw_path = run_dir / "raw" / f"{task_id}.json"
        row = {"taskId": task_id, "paperId": paper_id, "scored": False}
        if not paper_id:
            row["skipReason"] = "task declares no paperId"
            task_rows.append(row)
            continue
        if not raw_path.is_file():
            row["skipReason"] = task.get("error") or "the task produced no raw ReviewPackage artefact"
            task_rows.append(row)
            continue
        try:
            package = load_json(raw_path).get("reviewPackage")
        except (OSError, json.JSONDecodeError) as exc:
            row["skipReason"] = f"raw artefact is unreadable: {exc.__class__.__name__}"
            task_rows.append(row)
            continue
        if not isinstance(package, dict):
            row["skipReason"] = "raw artefact carries no reviewPackage"
            task_rows.append(row)
            continue
        official = c2o.to_official(package)
        predictions.setdefault(paper_id, []).extend(c2o.prediction_records(official))
        gold_ref = gold_refs.get(task_id)
        gold = gold_cache.get(gold_ref) if gold_ref else None
        if gold is None:
            row["skipReason"] = "no manifest gold reference resolved for this task"
            task_rows.append(row)
            continue
        if paper_id not in references:
            references[paper_id] = r2g.gold_seed_reaction_smiles(gold, paper_id)
        row.update(
            {
                "scored": True,
                "goldRef": gold_ref,
                "experiments": len(package.get("experiments") or []),
                "selectedExamples": len(official.get("selected_examples") or []),
                "referenceReactions": len(references[paper_id]),
                "structureCoverage": official.get("structureCoverage"),
            }
        )
        task_rows.append(row)
    return predictions, references, task_rows


def score_official_run(run_id: str, out_root: Path = RUN_ROOT) -> dict:
    run_dir = find_run(run_id, out_root)
    run_doc = load_json(run_dir / "run.json")
    manifest_doc = load_json(run_dir / "manifest.json")
    predictions, references, task_rows = _collect(run_dir, run_doc, manifest_doc)
    result = official_protocol.score(predictions, references)
    summary = official_protocol.summarize(result)
    strict_reaction = result["strict"]["reaction"]
    connectivity_reaction = result["connectivity"]["reaction"]

    scores = {
        "schemaVersion": SCHEMA_VERSION,
        "runId": run_doc.get("runId"),
        "configId": run_doc.get("configId"),
        "mode": run_doc.get("mode"),
        "runStatus": run_doc.get("status"),
        "notAModelResult": bool(run_doc.get("notAModelResult")),
        "scoresRef": rel(run_dir / "scores-official.json"),
        "scorer": SCORER_ID,
        "protocol": result.get("protocol"),
        "official": False,
        "licenceNote": LICENCE_NOTE,
        "protocolSource": result.get("protocolSource"),
        "generatedAt": utc_now(),
        "rdkit": chem.RDKIT_VERSION,
        "input": {
            "predictions": "raw/<taskId>.json -> benchmark/adapters/chemdata_to_official.py (rxnminer-v2-unified)",
            "references": "manifest goldRef -> benchmark/adapters/reviewpackage_to_gold.gold_seed_reaction_smiles",
            "scoringUnit": "paper (review-package/0.1.0 carries no figure id)",
            "tasks": task_rows,
            "papers": sorted(predictions),
        },
        "metrics": {
            "strictReactionMacroPrecision": strict_reaction["macroPrecision"],
            "strictReactionMacroRecall": strict_reaction["macroRecall"],
            "strictReactionMacroF1": strict_reaction["macroF1"],
            "strictReactionMicroPrecision": strict_reaction["microPrecision"],
            "strictReactionMicroRecall": strict_reaction["microRecall"],
            "strictReactionMicroF1": strict_reaction["microF1"],
            "connectivityReactionMacroPrecision": connectivity_reaction["macroPrecision"],
            "connectivityReactionMacroRecall": connectivity_reaction["macroRecall"],
            "connectivityReactionMacroF1": connectivity_reaction["macroF1"],
            "connectivityReactionMicroPrecision": connectivity_reaction["microPrecision"],
            "connectivityReactionMicroRecall": connectivity_reaction["microRecall"],
            "connectivityReactionMicroF1": connectivity_reaction["microF1"],
            "strictMoleculeF1": summary["moleculeF1"]["strict"],
            "connectivityMoleculeF1": summary["moleculeF1"]["connectivity"],
            "unparseablePredictions": summary["unparseablePredictions"],
            "unparseableReferences": summary["unparseableReferences"],
        },
        "blocked": summary["blocked"],
        "figures": summary["figures"],
        "summary": summary,
        "perFigure": summary["perFigureStatus"],
        "diagnostics": result.get("diagnostics"),
        "limitations": LIMITATIONS,
    }
    scores["notOfficialNote"] = (
        "official=false: this file is an independent reimplementation of the published protocol, not "
        "the gated ChemRxn-Bench scorer, and must never be cited as a published-benchmark number"
    )
    save_json(run_dir / "scores-official.json", scores)
    return scores


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Independent RxnMiner-protocol scoring of a finished run (writes scores-official.json)."
    )
    parser.add_argument("--run", required=True, help="run id under benchmark/runs or a run directory path")
    parser.add_argument("--out", default=str(RUN_ROOT), help="run root")
    parser.add_argument("--json", action="store_true", help="print the scores-official JSON instead of a table")
    args = parser.parse_args(argv)
    scores = score_official_run(args.run, Path(args.out))
    if args.json:
        print(json.dumps(scores, ensure_ascii=False, indent=2))
        return 0
    print(f"run {scores['runId']} ({scores['mode']}, status={scores['runStatus']})")
    print("  independent reimplementation of the RxnMiner protocol - NOT an official score")
    blocked_by_metric = {
        "strictReactionMacroF1": "strict.reaction.macroF1",
        "strictReactionMicroF1": "strict.reaction.microF1",
        "connectivityReactionMacroF1": "connectivity.reaction.macroF1",
        "connectivityReactionMicroF1": "connectivity.reaction.microF1",
        "strictMoleculeF1": "strict.moleculeF1",
        "connectivityMoleculeF1": "connectivity.moleculeF1",
    }
    for name, value in scores["metrics"].items():
        if value is None:
            reason = scores["blocked"].get(blocked_by_metric.get(name, ""), "not measured")
            print(f"  {name:38s} BLOCKED  {reason[:72]}")
        elif isinstance(value, float):
            print(f"  {name:38s} {value:.4f}")
        else:
            print(f"  {name:38s} {value}")
    print(f"  -> {scores['scoresRef']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
