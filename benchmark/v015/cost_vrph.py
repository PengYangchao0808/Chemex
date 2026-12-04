"""Measured cost + modelled review workload (VRPH) for the V0.1.5 document experiments.

Two different quantities are reported and never mixed:

* **measured agent cost** — provider tokens, wall-clock seconds and tool calls per task, taken from
  the DSH session store (``COST.json``);
* **modelled human review workload / VRPH** — verified reactions per human-review hour, computed from
  a *declared* per-record review-time model.  It is an estimate for planning, not a measured human
  study, and the report says so.

Review-time model (seconds per predicted reaction record):

* evidence-supported and structurally parsed: ``25`` s — open the cited page, re-read the quote,
  compare the drawn structure with the SMILES;
* evidence quoted but not verified on the page: ``150`` s — the reviewer must locate the real source;
* missing or out-of-range page citation: ``180`` s — the record must be re-extracted.

Usage::

    python -X utf8 -m benchmark.v015.cost_vrph
"""
from __future__ import annotations

from pathlib import Path

from benchmark.v015.common import REPO, read_json, utc_now, write_json

REPORTS = REPO / "benchmark" / "reports" / "v015"
SECONDS_SUPPORTED = 25
SECONDS_PARTIAL = 150
SECONDS_MISSING = 180


def _document_block(source: str) -> dict:
    path = REPORTS / source
    if not path.is_file():
        return {}
    return read_json(path)


def main() -> int:
    cost = read_json(REPORTS / "COST.json") if (REPORTS / "COST.json").is_file() else {"runs": {}}
    report = {
        "schema": "chemex.v015.cost-vrph/1",
        "generatedAt": utc_now(),
        "measured": {"source": "COST.json (DSH session-store usage objects)", "runs": {}},
        "vrphModel": {
            "definition": "verified reactions per human-review hour, modelled from per-record review times",
            "assumptionsSeconds": {
                "evidenceSupported": SECONDS_SUPPORTED,
                "evidencePartial": SECONDS_PARTIAL,
                "evidenceMissing": SECONDS_MISSING,
            },
            "disclaimer": "modelled planning estimate, not a measured human review study",
        },
        "documentReview": {},
        "throughput": {},
    }
    for run_id, block in (cost.get("runs") or {}).items():
        if not block.get("available"):
            continue
        report["measured"]["runs"][run_id] = {
            "arm": block.get("arm"),
            "phase": block.get("phase"),
            "tasks": block.get("tasks"),
            "totalTokens": block.get("totalTokens"),
            "meanTokensPerTask": block.get("meanTokensPerTask"),
            "totalWallTimeSeconds": block.get("totalWallTimeSeconds"),
            "totalToolCalls": block.get("totalToolCalls"),
            "toolsetFingerprint": block.get("toolsetFingerprint"),
        }

    for source, split in (
        ("DOCUMENT_DEV.json", "dev"),
        ("DOCUMENT_TEST.json", "test"),
    ):
        block = _document_block(source)
        for label, arm in (block.get("runs") or {}).items():
            evidence = arm.get("evidence") or {}
            supported = int(evidence.get("supported") or 0)
            partial = int(evidence.get("partial") or 0)
            missing = int(evidence.get("missing") or 0)
            records = int(arm.get("predReactions") or 0)
            reviewed = max(0, min(records, supported + partial + missing))
            seconds = supported * SECONDS_SUPPORTED + partial * SECONDS_PARTIAL + missing * SECONDS_MISSING
            hours = seconds / 3600 if seconds else None
            report["documentReview"][f"{split}:{label}"] = {
                "source": source,
                "predictedReactions": records,
                "evidenceSupported": supported,
                "evidencePartial": partial,
                "evidenceMissing": missing,
                "modelledReviewSeconds": seconds,
                "modelledReviewHours": hours,
                "vrph": (supported / hours) if hours else None,
                "vrphAllRecords": (reviewed / hours) if hours else None,
                "agentWallHours": (arm.get("wallTimeSeconds") or 0) / 3600,
                "agentReactionsPerHour": (
                    records / ((arm.get("wallTimeSeconds") or 0) / 3600)
                    if (arm.get("wallTimeSeconds") or 0) > 0
                    else None
                ),
            }

    # measured extraction throughput of every run (reactions per agent wall hour)
    for source, split in (
        ("FIGURE_DEV.json", "figure-dev"),
        ("FIGURE_TEST.json", "figure-test"),
        ("RECON_DEV.json", "recon-dev"),
        ("RECON_TEST.json", "recon-test"),
        ("DOCUMENT_DEV.json", "document-dev"),
        ("DOCUMENT_TEST.json", "document-test"),
    ):
        block = _document_block(source)
        for label, arm in (block.get("runs") or {}).items():
            if "perSample" in arm:
                records = sum(row.get("predReactions") or 0 for row in arm["perSample"].values())
            elif "perFigure" in arm:
                records = sum(row.get("predExamples") or 0 for row in arm["perFigure"].values())
            else:
                records = arm.get("predReactions")
            wall = arm.get("wallTimeSeconds")
            report["throughput"][f"{split}:{label}"] = {
                "records": records,
                "wallHours": (wall or 0) / 3600,
                "recordsPerHour": (records / (wall / 3600)) if wall else None,
            }

    out = REPORTS / "COST_AND_VRPH.json"
    write_json(out, report)
    print(f"wrote {out}")
    for key, block in report["documentReview"].items():
        print(key, "records", block["predictedReactions"], "supported", block["evidenceSupported"],
              "VRPH", block["vrph"], "agentReactionsPerHour", block["agentReactionsPerHour"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
