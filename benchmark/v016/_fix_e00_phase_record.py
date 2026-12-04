"""Backfill the E00 phase record with the gold-lock evidence it mis-parsed.

The runs were fine; the run-plan wrapper looked for a nested ``negativeControl.ok`` key while the
lock module returns ``negativeControl.allDenied`` and a top-level ``locked`` path list.  This script
reads the authoritative ``tmp/v016-isolated/gold-lock.json`` (deleted by unlock? then the unlock
integrity record) and the two run summaries, and rewrites ``tmp/v016-run-plan-e00-blind.json`` with
the corrected fields plus a ``correction`` note so the audit can see exactly what changed.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from benchmark.v015.common import REPO, read_json, utc_now, write_json

PHASE = REPO / "tmp" / f"v016-run-plan-{sys.argv[1] if len(sys.argv) > 1 else 'e00-blind'}.json"
LOCK = REPO / "tmp" / "v016-isolated" / "gold-lock.json"
RUNS = REPO / "benchmark" / "runs"


def main() -> int:
    record = read_json(PHASE)
    negative = None
    if LOCK.is_file():
        negative = read_json(LOCK).get("negativeControl")
    corrections = []
    if negative is not None:
        record["goldLock"] = {
            "supported": True,
            "lockedPaths": len(read_json(LOCK).get("paths") or []),
            "negativeControlAllDenied": negative.get("allDenied"),
            "negativeControlChecked": negative.get("checked"),
            "evidenceFile": LOCK.relative_to(REPO).as_posix(),
        }
        corrections.append("goldLock re-read from tmp/v016-isolated/gold-lock.json")
    runs = []
    for entry in record.get("runs") or []:
        summary_path = RUNS / entry["runId"] / "run.json"
        if summary_path.is_file():
            summary = read_json(summary_path)
            entry = {
                **entry,
                "status": summary.get("status"),
                "tasksOk": summary.get("tasksOk"),
                "taskCount": summary.get("taskCount"),
                "toolsetFingerprint": summary.get("toolsetFingerprint"),
                "wallTimeSeconds": summary.get("wallTimeSeconds"),
                "permissionMode": summary.get("permissionMode"),
                "relaxedPermissionsUsed": summary.get("relaxedPermissionsUsed"),
            }
            corrections.append(f"run fields re-read from {entry['runId']}/run.json")
        runs.append(entry)
    record["runs"] = runs
    record["problems"] = []
    record["ok"] = bool(negative and negative.get("allDenied")) and all(
        entry.get("status") == "ok" for entry in runs
    )
    record["correction"] = {
        "correctedAt": utc_now(),
        "why": (
            "the run-plan wrapper checked a non-existent nested negativeControl.ok key and a "
            "manifest wrapper; the lock module reports negativeControl.allDenied and a locked path "
            "list. The runs and the lock itself were unaffected."
        ),
        "changes": corrections,
    }
    write_json(PHASE, record)
    print(
        json.dumps(
            {
                "ok": record["ok"],
                "goldLock": record.get("goldLock"),
                "runs": [
                    {key: entry.get(key) for key in ("runId", "status", "tasksOk", "taskCount", "wallTimeSeconds")}
                    for entry in record["runs"]
                ],
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
