"""Consolidate the V0.1.6 strict-score reports into the acceptance report.

Inputs are the per-track/split score files produced by ``benchmark.v016.score_strict``
(``benchmark/reports/v016/STRICT_<TRACK>_<SPLIT>.json``) plus the frozen split registry.  Nothing
here recomputes chemistry: every number is copied from a scored report, the source file and its
sha256 are recorded, and the audit re-reads those files.  Negative results are kept: every arm and
every contrast is reported, including deltas whose 95% CI crosses zero and arms worse than E00.

Every headline metric names its denominator (copied verbatim from the score report block).

If the runs/reports do not exist yet, the command writes ``AGGREGATE_STATUS.json`` with
``status: not_ready`` and the exact missing artefacts, and exits 2 — it never fabricates numbers.

Usage::

    python -X utf8 -m benchmark.v016.aggregate_v016
    python -X utf8 -m benchmark.v016.aggregate_v016 --require-runs
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from benchmark.v015.common import REPO, read_json, sha256_file, utc_now, write_json

DATASETS = REPO / "benchmark" / "datasets" / "v016"
REPORTS = REPO / "benchmark" / "reports" / "v016"
RUNS = REPO / "benchmark" / "runs"

SCHEMA = "chemex.v016.acceptance/1"
TRACKS = ("fig", "doc", "recon")
SPLITS = ("dev", "blind", "hist")
PRIMARY_STRICT = {
    "fig": "strictReaction",
    "doc": "strictReactionConnectivity",
    "recon": "strictReaction",
}
PRIMARY_REASON = {
    "fig": "ChemEAGLE figure annotations carry stereo, so the stereo-aware strict F1 is primary",
    "doc": "the Reaxys reference carries no stereo, so the connectivity-only strict F1 is primary for documents",
    "recon": "OpenChemIE concrete reactions carry stereo, so the stereo-aware strict F1 is primary",
}

HEADLINE_FIELDS = {
    "fig": [
        ("strictF1", ("overall", "strictReaction"), "f1"),
        ("strictF1Connectivity", ("overall", "strictReactionConnectivity"), "f1"),
        ("productExactF1", ("overall", "productExactMatch"), "f1"),
        ("reactantExactF1", ("overall", "reactantExactMatch"), "f1"),
        ("softF1", ("overall", "softF1"), "f1"),
        ("reactionRecall", ("overall", "strictReaction"), "recall"),
        ("reactionPrecision", ("overall", "strictReaction"), "precision"),
        ("conditionTokenF1", ("overall", "conditionTokenF1"), "value"),
        ("yieldExactOnMatched", ("overall", "yieldExactOnMatched"), "value"),
        ("tokensPerCorrectReaction", ("overall", "cost", "tokensPerCorrectReaction"), "value"),
        ("reactionsPerAgentHour", ("overall", "cost", "reactionsPerAgentHour"), "value"),
    ],
    "doc": [
        ("strictF1Connectivity", ("overall", "strictReactionConnectivity"), "f1"),
        ("strictF1StereoAware", ("overall", "strictReaction"), "f1"),
        ("productExactF1", ("overall", "productExactMatch"), "f1"),
        ("softF1", ("overall", "softF1"), "f1"),
        ("reaxysRecall", ("overall", "reactionPrecisionRecallAgainstReference", "reaxys"), "recall"),
        ("reaxysPrecision", ("overall", "reactionPrecisionRecallAgainstReference", "reaxys"), "precision"),
        ("unionRecall", ("overall", "reactionPrecisionRecallAgainstReference", "union"), "recall"),
        ("evidenceQuoteVerbatimRate", ("overall", "evidenceSupport", "quoteVerbatimRate"), "value"),
        ("evidencePageLocationRate", ("overall", "evidenceSupport", "pageLocationRate"), "value"),
        ("conditionTokenF1OnFigureOverlap", ("overall", "conditionTokenF1"), "value"),
        ("tokensPerCorrectReaction", ("overall", "cost", "tokensPerCorrectReaction"), "value"),
        ("reactionsPerAgentHour", ("overall", "cost", "reactionsPerAgentHour"), "value"),
    ],
    "recon": [
        ("strictF1", ("overall", "strictReaction"), "f1"),
        ("strictF1Connectivity", ("overall", "strictReactionConnectivity"), "f1"),
        ("productExactF1", ("overall", "productExactMatch"), "f1"),
        ("softF1", ("overall", "softF1"), "f1"),
        ("openChemieRecall", ("overall", "reactionPrecisionRecallAgainstReference", "openchemie"), "recall"),
        ("openChemiePrecision", ("overall", "reactionPrecisionRecallAgainstReference", "openchemie"), "precision"),
        ("tokensPerCorrectReaction", ("overall", "cost", "tokensPerCorrectReaction"), "value"),
        ("reactionsPerAgentHour", ("overall", "cost", "reactionsPerAgentHour"), "value"),
    ],
}

METRIC_CONTRACT = {
    "softF1": "ChemEAGLE-compatible structures-only F1 via the unchanged benchmark.v015.chemeagle_compat path",
    "strictReaction": "complete stereo-aware reactant multiset AND product multiset equality, one-to-one maximum matching",
    "strictReactionConnectivity": "same as strictReaction without stereochemistry",
    "productExactMatch": "complete stereo-aware product multiset equality, reactants ignored, one-to-one",
    "reactantExactMatch": "complete stereo-aware reactant multiset equality, products ignored, one-to-one",
    "reactionPrecisionRecallAgainstReference": "Reaxys for documents, OpenChemIE for reconstruction, ChemEAGLE annotation for figures; one-to-one maximum matching, reference = multiset",
    "conditionTokenF1": "V0.1.5 condition-token F1 on strict-matched pairs (documents: figure-annotation overlap), mean over matched pairs",
    "yieldExactOnMatched": "predicted yield number intersects the matched reference yield number, over matched pairs with a reference yield",
    "evidenceSupport": "document only: verbatim page-quote rate and page-location rate (V0.1.5 rule)",
    "tokensPerCorrectReaction": "measured tokens / strict matches; null when the token source is unavailable (never estimated)",
    "reactionsPerAgentHour": "predicted reaction entries / summed agent wall-clock hours",
    "pairedComparison": "paired cluster bootstrap (task clusters) of the corpus metric difference E0x - E00, 2000 resamples by default",
}

DISCLOSURES = [
    "The V0.1.5 blind set is no longer the only independent set: it is re-run as historical regression only.",
    "E00 is the frozen V0.1.5 toolset (byte-exact fingerprint), not the V0.1.5 *baseline* arm (which was the V0.1.4 toolset).",
    "Strict metrics are new; V0.1.5 scoring rules were not changed. Soft F1 keeps the V0.1.5 rule and, for documents, its chemically-valid-row denominator.",
    "Third-party annotations (Reaxys via ChemEAGLE, ChemEAGLE figure GT, OpenChemIE) remain third-party references, not ChemEx-verified gold.",
    "Reaxys is incomplete by construction: document precision against it is a lower bound.",
    "One inherited V0.1.5 figure-dev figure is also an OpenChemIE algorithm held-out figure; it is disclosed in SPLITS_V016.json and not used by a reconstruction dev task.",
    "Token metrics are null unless the run's DSH session store or a costs JSON is available; they are never estimated.",
    "Paired comparisons are only produced when E00 and the compared arm were scored in the same report; otherwise the report says so instead of approximating.",
]


def _dig(node, path):
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node


def _metric_source_block(report: dict, path: tuple) -> dict:
    block = _dig(report, path)
    return block if isinstance(block, dict) else {"value": block}


def _report_path(track: str, split: str) -> Path:
    return REPORTS / f"STRICT_{track.upper()}_{split.upper()}.json"


def _load_reports() -> tuple[dict, list[dict]]:
    loaded = {}
    sources = []
    for track in TRACKS:
        for split in SPLITS:
            path = _report_path(track, split)
            if not path.is_file():
                continue
            report = read_json(path)
            loaded[(track, split)] = report
            sources.append({"path": path.relative_to(REPO).as_posix(), "sha256": sha256_file(path), "kind": "strict-score-report"})
    return loaded, sources


def build(require_runs: bool = False) -> tuple[int, dict]:
    splits_path = DATASETS / "SPLITS_V016.json"
    splits = read_json(splits_path)
    split_report_path = REPORTS / "SPLITS_V016_REPORT.json"
    reports, sources = _load_reports()
    run_dirs = sorted(path.name for path in RUNS.glob("v016-*") if (path / "raw").is_dir())

    missing = []
    if not run_dirs:
        missing.append("no V0.1.6 run directories under benchmark/runs/ (v016-*)")
    if not reports:
        missing.append("no STRICT_<TRACK>_<SPLIT>.json score reports under benchmark/reports/v016/")
    expected_reports = [f"STRICT_{track.upper()}_{split.upper()}.json" for track in TRACKS for split in SPLITS]
    missing_reports = [name for name in expected_reports if not (REPORTS / name).is_file()]
    if missing_reports:
        missing.append(f"missing score reports: {missing_reports}")

    # A valid acceptance report needs at least the blind split of every track and the E00 baseline.
    blind_ready = all(_report_path(track, "blind").is_file() for track in TRACKS)
    baseline_ready = all(
        "E00" in (reports.get((track, split), {}).get("runs") or {})
        for track in TRACKS
        for split in SPLITS
        if (track, split) in reports
    ) if reports else False
    if not blind_ready:
        missing.append("blind score reports for fig/doc/recon are not all present")
    if not baseline_ready:
        missing.append("the frozen V0.1.5 baseline arm E00 is missing from at least one score report")

    status = "ready" if not missing else ("partial" if reports else "not_ready")
    if status == "not_ready":
        write_json(REPORTS / "AGGREGATE_STATUS.json", {
            "schema": "chemex.v016.aggregate-status/1",
            "generatedAt": utc_now(),
            "status": status,
            "missing": missing,
            "runDirectories": run_dirs,
            "scoreReports": [source["path"] for source in sources],
            "hint": "run the arms with benchmark.v016.run_arms --execute, score with benchmark.v016.score_strict, then re-run this command",
        })
        return (2 if require_runs else 0), {"status": status, "missing": missing}

    acceptance = {
        "schema": SCHEMA,
        "generatedAt": utc_now(),
        "release": "V0.1.6",
        "status": status,
        "splits": {
            "file": splits_path.relative_to(REPO).as_posix(),
            "sha256": sha256_file(splits_path),
            "checks": splits.get("checks"),
            "allChecksPass": all((splits.get("checks") or {}).values()),
            "counts": {
                "document": splits["document"]["counts"],
                "figure": splits["figure"]["counts"],
                "reconstruction": {
                    "dev": splits["reconstruction"]["dev"]["figures"],
                    "blind": splits["reconstruction"]["blind"]["figures"],
                },
            },
            "goldContentBlindness": splits.get("goldContentBlindness"),
            "disclosures": splits.get("disclosures"),
            "report": split_report_path.relative_to(REPO).as_posix() if split_report_path.is_file() else None,
            "reportSha256": sha256_file(split_report_path) if split_report_path.is_file() else None,
        },
        "metricContract": METRIC_CONTRACT,
        "primaryStrictMetric": {track: {"metric": PRIMARY_STRICT[track], "reason": PRIMARY_REASON[track]} for track in TRACKS},
        "protocol": (REPO / "benchmark" / "v016" / "eval_protocol.md").relative_to(REPO).as_posix(),
        "runsContained": run_dirs,
        "tracks": {},
        "cost": {},
        "pairedComparisonsVsE00": {},
        "disclosures": list(DISCLOSURES),
        "sources": sources,
    }

    for track in TRACKS:
        track_block = {}
        for split in SPLITS:
            report = reports.get((track, split))
            if report is None:
                track_block[split] = {"state": "missing_report", "expected": _report_path(track, split).relative_to(REPO).as_posix()}
                continue
            runs_block = {}
            for label, run in (report.get("runs") or {}).items():
                headline = {}
                for name, path, field_name in HEADLINE_FIELDS[track]:
                    block = _metric_source_block(run, path)
                    headline[name] = {
                        "value": block.get(field_name),
                        "numerator": block.get("numerator"),
                        "denominator": block.get("denominator"),
                        "precisionDenominator": block.get("precisionDenominator"),
                        "recallDenominator": block.get("recallDenominator"),
                        "predicted": block.get("predicted"),
                        "reference": block.get("reference"),
                    }
                run_manifest = run.get("runManifest") or {}
                runs_block[label] = {
                    "runId": run.get("runId"),
                    "arm": run_manifest.get("arm"),
                    "phase": run_manifest.get("phase"),
                    "toolsetFingerprint": run_manifest.get("toolsetFingerprint"),
                    "repoHead": run_manifest.get("repoHead"),
                    "permissionMode": run_manifest.get("permissionMode"),
                    "relaxedPermissionsUsed": run_manifest.get("relaxedPermissionsUsed"),
                    "completionRate": (run.get("overall") or {}).get("completionRate"),
                    "headline": headline,
                    "valuedBlocks": {
                        "strictReaction": (run.get("overall") or {}).get("strictReaction"),
                        "strictReactionConnectivity": (run.get("overall") or {}).get("strictReactionConnectivity"),
                        "stereoAwareness": (run.get("overall") or {}).get("stereoAwareness"),
                        "evidenceSupport": (run.get("overall") or {}).get("evidenceSupport"),
                        "cost": (run.get("overall") or {}).get("cost"),
                    },
                }
            task_info = {
                "taskFile": report.get("taskFile"),
                "taskFileSha256": report.get("taskFileSha256"),
                "taskCount": report.get("taskCount"),
                "track": report.get("track"),
            }
            baseline_present = "E00" in runs_block
            comparisons = {}
            for contrast, block in (report.get("pairedComparisons") or {}).items():
                if "E00" in contrast:
                    comparisons[contrast] = {
                        metric: {
                            "pointDelta": value.get("pointDelta"),
                            "ci95": value.get("ci95"),
                            "pDeltaGt0": value.get("pDeltaGt0"),
                            "n_clusters": value.get("n_clusters"),
                        }
                        for metric, value in block.items()
                    }
            track_block[split] = {
                "state": "scored",
                "task": task_info,
                "runs": runs_block,
                "baselineE00Present": baseline_present,
                "pairedComparisonsVsE00": comparisons,
                "pairedComparisonNote": (
                    "contrasts come from the score report (E00 and the arm scored in the same call)"
                    if comparisons
                    else "no E00 paired contrast in this report; re-score E00 and the arm together in one score_strict call"
                ),
            }
            if comparisons:
                acceptance["pairedComparisonsVsE00"][f"{track}/{split}"] = comparisons
            for label in runs_block:
                cost = (runs_block[label]["valuedBlocks"].get("cost") or {})
                acceptance["cost"][f"{track}/{split}/{label}"] = {
                    "tokensAvailable": cost.get("tokensAvailable"),
                    "totalTokens": cost.get("totalTokens"),
                    "tokensPerCorrectReaction": cost.get("tokensPerCorrectReaction"),
                    "reactionsPerAgentHour": cost.get("reactionsPerAgentHour"),
                }
        acceptance["tracks"][track] = track_block

    acceptance["negativeResultsKept"] = True
    acceptance["allArmsReported"] = sorted({
        label
        for split_block in acceptance["tracks"].values()
        for block in split_block.values()
        if block.get("state") == "scored"
        for label in (block.get("runs") or {})
    })
    write_json(REPORTS / "V016_ACCEPTANCE_REPORT.json", acceptance)
    return 0, {"status": status, "tracks": {track: sorted(acceptance["tracks"][track]) for track in TRACKS},
               "allArmsReported": acceptance["allArmsReported"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--require-runs", action="store_true",
                        help="exit 2 when the runs/score reports are not ready (CI gate)")
    args = parser.parse_args(argv)
    code, summary = build(require_runs=args.require_runs)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    if summary.get("status") == "not_ready":
        print("status: not_ready (no numbers were fabricated)")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
