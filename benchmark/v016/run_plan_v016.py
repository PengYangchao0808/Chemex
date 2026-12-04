"""Run plan for the V0.1.6 model arms: exact commands, verified plugin states, gold lock, restore.

The plan is small and declared before any result is seen.  Every model run is one
``benchmark.v015.run_agent_tasks`` invocation on a frozen subset task file
(``benchmark/datasets/v016/*_subset.json``), executed while the plugin working tree holds a
*verified* plugin state:

===========  =========================  ===========================================  =========
phase        plugin state               runs                                         purpose
===========  =========================  ===========================================  =========
e00-blind    frozen V0.1.5 (358b5fc1)   fig blind subset + doc blind subset          E00
e04-blind    integrated V0.1.6          fig blind subset + doc blind subset          E04
dev          integrated V0.1.6          recon dev + doc dev + fig dev subsets        E04 dev
===========  =========================  ===========================================  =========

Blind phases additionally **deny-read** every reference path for the current OS user
(``arms_v016.lock_gold``) and run a negative control that proves the deny is effective; the ACL is
removed and the gold sha256 re-verified before scoring.  This is stronger than trajectory auditing
but it is not OS-user isolation, and the residual risk is stated in the report.

The E00 state is materialised by ``arms_v016.begin_arm_state("E00")`` which reconstructs the frozen
V0.1.5 bytes per file and refuses to continue unless the recorded aggregate fingerprint reproduces;
``end_arm_state`` restores the previous bytes.  Both are wrapped in ``finally`` blocks.

Usage::

    python -X utf8 -m benchmark.v016.run_plan_v016 --list
    python -X utf8 -m benchmark.v016.run_plan_v016 --execute [--only e00-blind]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from benchmark.v015.common import REPO, utc_now, write_json
from benchmark.v016 import arms_v016
from benchmark.v016.common import DATASETS

PYTHON = sys.executable
RUNS = REPO / "benchmark" / "runs"
LOG_DIR = REPO / "tmp" / "v016-run-logs"
WORKSPACES = REPO / "tmp" / "v016-workspaces"

PLAN = {
    "e00-blind": {
        "arm": "E00",
        "seal": True,
        "runs": [
            {"runId": "v016-fig-blind-E00", "track": "fig", "split": "blind",
             "tasks": "fig_blind_subset.json", "concurrency": 6, "timeout": 2400},
            {"runId": "v016-doc-blind-E00", "track": "doc", "split": "blind",
             "tasks": "doc_blind_subset.json", "concurrency": 2, "timeout": 4200},
        ],
    },
    "e04-blind": {
        "arm": "E04",
        "seal": True,
        "runs": [
            {"runId": "v016-fig-blind-E04", "track": "fig", "split": "blind",
             "tasks": "fig_blind_subset.json", "concurrency": 6, "timeout": 2400},
            {"runId": "v016-doc-blind-E04", "track": "doc", "split": "blind",
             "tasks": "doc_blind_subset.json", "concurrency": 2, "timeout": 4200},
        ],
    },
    "dev": {
        "arm": "E04",
        "seal": False,
        "runs": [
            {"runId": "v016-recon-dev-E04", "track": "recon", "split": "dev",
             "tasks": "recon_dev_subset.json", "concurrency": 4, "timeout": 3000},
            {"runId": "v016-fig-dev-E04", "track": "fig", "split": "dev",
             "tasks": "fig_dev_subset.json", "concurrency": 4, "timeout": 2400},
            {"runId": "v016-doc-dev-E04", "track": "doc", "split": "dev",
             "tasks": "doc_dev_subset.json", "concurrency": 2, "timeout": 4200},
        ],
    },
}


def _command(run: dict, arm: str) -> list[str]:
    task_file = DATASETS / run["tasks"]
    return [
        PYTHON,
        "-X",
        "utf8",
        "-m",
        "benchmark.v015.run_agent_tasks",
        "--arm",
        "B02",
        "--tasks",
        str(task_file),
        "--run-id",
        run["runId"],
        "--phase",
        arm,
        "--concurrency",
        str(run["concurrency"]),
        "--timeout",
        str(run["timeout"]),
        "--workspaces",
        str(WORKSPACES),
    ]


def _execute_run(run: dict, arm: str) -> dict:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log = LOG_DIR / f"{run['runId']}.log"
    command = _command(run, arm)
    started = time.time()
    with log.open("w", encoding="utf-8") as handle:
        handle.write(" ".join(command) + "\n")
        handle.flush()
        result = subprocess.run(command, cwd=REPO, stdout=handle, stderr=subprocess.STDOUT, text=True)
    manifest_path = RUNS / run["runId"] / "manifest.json"
    summary_path = RUNS / run["runId"] / "run.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else {}
    return {
        "runId": run["runId"],
        "arm": arm,
        "track": run["track"],
        "split": run["split"],
        "command": command,
        "exitCode": result.returncode,
        "seconds": round(time.time() - started, 1),
        "log": str(log.relative_to(REPO)),
        "status": summary.get("status"),
        "tasksOk": summary.get("tasksOk"),
        "taskCount": summary.get("taskCount"),
        "toolsetFingerprint": summary.get("toolsetFingerprint") or manifest.get("toolsetFingerprint"),
        "permissionMode": summary.get("permissionMode"),
        "relaxedPermissionsUsed": summary.get("relaxedPermissionsUsed"),
        "repoHead": summary.get("repoHead"),
    }


def execute_phase(name: str) -> dict:
    phase = PLAN[name]
    arm = phase["arm"]
    record: dict = {
        "phase": name,
        "arm": arm,
        "startedAt": utc_now(),
        "declaredRuns": [run["runId"] for run in phase["runs"]],
        "goldLocked": phase["seal"],
    }
    problems: list[str] = []
    handle: dict | None = None
    lock_result: dict | None = None
    try:
        handle = arms_v016.begin_arm_state(arm, run_id=phase["runs"][0]["runId"])
        record["stateHandle"] = {
            "armId": handle.get("armId"),
            "mode": handle.get("mode"),
            "expectedFingerprint": handle.get("expectedFingerprint"),
            "backupFingerprint": (handle.get("backup") or {}).get("fingerprint"),
            "actions": len(handle.get("actions") or []),
        }
        record["fingerprintBefore"] = arms_v016.current_toolset_fingerprint()["aggregateSha256"]
        if phase["seal"]:
            lock_result = arms_v016.lock_gold(verify=True)
            negative = (lock_result.get("negativeControl") or {})
            record["goldLock"] = {
                "supported": lock_result.get("supported"),
                "lockedPaths": len(lock_result.get("locked") or []),
                "negativeControlAllDenied": negative.get("allDenied"),
                "negativeControlChecked": negative.get("checked"),
            }
            if not (lock_result.get("locked") and negative.get("allDenied")):
                problems.append("gold lock or negative control failed")
        with ThreadPoolExecutor(max_workers=len(phase["runs"])) as pool:
            record["runs"] = list(pool.map(lambda run: _execute_run(run, arm), phase["runs"]))
    finally:
        if phase["seal"]:
            unlock = arms_v016.unlock_gold(verify_hashes=True)
            record["goldUnlock"] = {
                "integrityOk": (unlock.get("integrity") or {}).get("ok"),
                "supported": unlock.get("supported"),
            }
            if not (unlock.get("integrity") or {}).get("ok"):
                problems.append("gold unlock integrity check failed")
        if handle is not None:
            end = arms_v016.end_arm_state(handle)
            record["stateRestore"] = end
            if not end.get("restored"):
                problems.append(f"plugin state restore failed: {end}")
        record["fingerprintAfter"] = arms_v016.current_toolset_fingerprint()["aggregateSha256"]
    record["finishedAt"] = utc_now()
    record["problems"] = problems
    record["ok"] = not problems and all(
        run["exitCode"] == 0 and run.get("status") == "ok" for run in record.get("runs", [])
    )
    write_json(REPO / "tmp" / f"v016-run-plan-{name}.json", record)
    return record


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--only", default="")
    args = parser.parse_args(argv)
    if args.list or not args.execute:
        payload = {}
        for name, phase in PLAN.items():
            payload[name] = {
                "arm": phase["arm"],
                "goldLocked": phase["seal"],
                "runs": [
                    {
                        "runId": run["runId"],
                        "track": run["track"],
                        "split": run["split"],
                        "tasks": str(DATASETS / run["tasks"]),
                        "taskCount": len(
                            json.loads((DATASETS / run["tasks"]).read_text(encoding="utf-8"))["tasks"]
                        ),
                        "concurrency": run["concurrency"],
                        "command": " ".join(_command(run, phase["arm"])),
                    }
                    for run in phase["runs"]
                ],
            }
        print(json.dumps(payload, indent=2))
        return 0
    names = [name for name in PLAN if not args.only or args.only in name]
    results = [execute_phase(name) for name in names]
    print(json.dumps([{key: value for key, value in result.items() if key != "runs"} for result in results], indent=2)[:4000])
    return 0 if all(result["ok"] for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
