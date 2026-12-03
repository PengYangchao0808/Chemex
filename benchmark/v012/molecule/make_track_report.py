"""Emit the T3 track report from a finished vision-OCSR run (numbers read from scores.json)."""
from __future__ import annotations

import hashlib
import json
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parents[3]
RUN = REPO / "benchmark" / "runs" / "v012-molecule-vision-200"
OUT = REPO / "benchmark" / "reports" / "v012" / "molecule"


def main() -> int:
    scores = json.loads((RUN / "scores.json").read_text(encoding="utf-8"))
    overall = scores["overall"]
    by_config = scores["byConfig"]
    report = {
        "schemaVersion": "chemex-v012-track-report/1.0.0",
        "trackId": "T3",
        "status": "completed" if overall["samples"] >= 200 else "partial",
        "generatedAt": scores["generatedAt"],
        "generatedBy": "benchmark/v012/molecule/make_track_report.py",
        "target": {"requestedSamples": 200, "completedSamples": overall["samples"],
                   "scoredSamples": overall["matchableSamples"], "unit": "molecular images"},
        "datasets": [{
            "datasetId": "ocsr-benchmarks-keylab",
            "access": "available",
            "referenceConfidence": "human_annotated",
            "revision": scores["datasetRevision"],
            "sampleCount": overall["samples"],
            "configs": {config: row["samples"] for config, row in by_config.items()},
            "license": "mixed-see-sources (dataset card)",
            "note": "Public OCSR-Benchmarks; each image scored against its reference SMILES.",
        }],
        "runs": [{
            "runId": "v012-molecule-vision-200",
            "path": "benchmark/runs/v012-molecule-vision-200",
            "arm": f'vision-direct:{scores["model"]}',
            "datasetId": "ocsr-benchmarks-keylab",
            "tier": "test",
            "status": "completed",
            "tasksAttempted": overall["samples"],
            "tasksCompleted": overall["samples"] - overall["transportFailures"],
            "tasksScored": overall["matchableSamples"],
            "scoresRef": "benchmark/runs/v012-molecule-vision-200/scores.json",
            "metrics": {
                "connectivityExactMatch": overall["connectivityExactMatch"],
                "stereoAwareExactMatch": overall["stereoAwareExactMatch"],
                "invalidSmilesRate": overall["invalidSmilesRate"],
                "connectivityOnlyLoss": overall["connectivityOnlyLoss"],
                "averageWallTimeSeconds": overall["averageWallTimeSeconds"],
                "totalPromptTokens": overall["totalPromptTokens"],
                "totalCompletionTokens": overall["totalCompletionTokens"],
            },
        }],
        "capabilities": [
            {"capabilityId": "molecular_connectivity", "status": "measured",
             "metrics": {"connectivityExactMatch": overall["connectivityExactMatch"],
                         "matched": overall["connectivityMatched"], "matchable": overall["matchableSamples"],
                         "invalidSmilesRate": overall["invalidSmilesRate"]},
             "evidenceRefs": ["benchmark/runs/v012-molecule-vision-200/scores.json"],
             "note": "Non-isomeric canonical-SMILES exact match against the dataset reference."},
            {"capabilityId": "stereo", "status": "measured",
             "metrics": {"stereoAwareExactMatch": overall["stereoAwareExactMatch"],
                         "matched": overall["stereoMatched"], "matchable": overall["matchableSamples"],
                         "connectivityCorrectButStereoWrong": overall["connectivityOnlyLoss"]},
             "evidenceRefs": ["benchmark/runs/v012-molecule-vision-200/scores.json"],
             "note": "Isomeric canonical-SMILES exact match; the gap to connectivity is the stereo-attribution loss on this corpus."},
        ],
        "blockers": [],
        "perConfig": by_config,
        "summaryMetrics": {
            "invalidSmilesRate": overall["invalidSmilesRate"],
            "connectivityExactMatch": overall["connectivityExactMatch"],
            "stereoAwareExactMatch": overall["stereoAwareExactMatch"],
            "goldUnparseableReferences": overall["goldUnparseable"],
            "transportFailures": overall["transportFailures"],
        },
        "resourceUsage": {
            "images": overall["samples"],
            "averageAttempts": overall["averageAttempts"],
            "averageWallTimeSeconds": overall["averageWallTimeSeconds"],
            "promptTokens": overall["totalPromptTokens"],
            "completionTokens": overall["totalCompletionTokens"],
        },
        "notes": [
            "This is a single-call image-to-SMILES measurement with a vision model; it does not yet include the ChemData tool pipeline (RDKit self-check, R-group expansion or evidence anchoring), so it is a lower bound on a tool-equipped ChemEx agent.",
            f'{overall["goldUnparseable"]} references contain R-group/Markush labels that RDKit cannot parse and are excluded from the match denominators.',
            "No prediction was corrected toward the reference; RDKit canonicalisation is used only to compare two structures.",
        ],
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "TRACK_REPORT.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    lines = [f"# T3 — molecular structure recognition ({report['status']})", "",
             f"{overall['samples']} real molecule images from OCSR-Benchmarks ({scores['datasetRevision'][:12]}).", "",
             "| Config | Samples | Valid SMILES | Connectivity exact | Stereo-aware exact | Invalid rate |",
             "|---|---:|---:|---:|---:|---:|"]
    for config, row in by_config.items():
        lines.append(f"| {config} | {row['samples']} | {row['validPredictions']} | {fmt(row['connectivityExactMatch'])} ({row['connectivityMatched']}/{row['matchableSamples']}) | {fmt(row['stereoAwareExactMatch'])} ({row['stereoMatched']}/{row['matchableSamples']}) | {fmt(row['invalidSmilesRate'])} |")
    lines += ["", f"Overall: connectivity **{fmt(overall['connectivityExactMatch'])}**, stereo **{fmt(overall['stereoAwareExactMatch'])}**, "
              f"invalid SMILES **{fmt(overall['invalidSmilesRate'])}** on {overall['matchableSamples']} matchable images "
              f"({overall['goldUnparseable']} unparseable references excluded).", "",
              f"Stereo loss: {overall['connectivityOnlyLoss']} molecules are connectivity-correct but stereo-wrong.", ""]
    (OUT / "TRACK_REPORT.md").write_text("\n".join(lines), encoding="utf-8", newline="\n")
    print(json.dumps({"status": report["status"], "samples": overall["samples"],
                      "connectivity": overall["connectivityExactMatch"],
                      "stereo": overall["stereoAwareExactMatch"]}, indent=2))
    return 0


def fmt(value) -> str:
    return "—" if value is None else f"{value:.4f}"


if __name__ == "__main__":
    sys.exit(main())
