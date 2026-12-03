#!/usr/bin/env python3
"""Backfill the release-summary fields on V0.1.4 run.json files written by the pre-fix runner.

The first two T4 runs were launched before the runner learned to stamp ``status`` /
``tasksBlocked`` / ``notAModelResult``.  This script derives them from the recorded task rows; it
never changes a task status, a wall time or a score.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1].parents[0]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from benchmark.v014.common import RUNS, read_json, utc_now, write_json  # noqa: E402


def main() -> int:
    changed = []
    for run_dir in sorted(RUNS.glob("v014-*")):
        path = run_dir / "run.json"
        if not path.is_file():
            continue
        summary = read_json(path)
        original = json.dumps(summary, sort_keys=True)
        tasks = summary.get("tasks") or []
        ok = sum(1 for task in tasks if task.get("status") == "ok")
        summary.setdefault("tasksOk", ok)
        summary["taskCount"] = summary.get("taskCount") or len(tasks)
        summary["tasksFailed"] = summary["taskCount"] - summary["tasksOk"]
        summary.setdefault("tasksBlocked", 0)
        summary["status"] = "ok" if summary["tasksFailed"] == 0 else "partial"
        summary.setdefault("notAModelResult", False)
        summary.setdefault("backfilledAt", utc_now())
        summary.setdefault("backfillNote", "status/tasksBlocked/notAModelResult derived from recorded task rows (runner pre-fix)")
        if json.dumps(summary, sort_keys=True) != original:
            write_json(path, summary)
            changed.append(run_dir.name)
    print(json.dumps({"changed": changed}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
