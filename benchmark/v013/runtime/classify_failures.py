"""V0.1.3 runtime reliability: classify every failed benchmark task and measure the O01 recovery.

Failure classes are derived from the recorded error text and exit events, in this order:
  ACL_PERMISSION_ERROR  NTFS ACL grant / windows-acl text, or an agent exit 1 with zero events
  PROVIDER_RATE_LIMIT   HTTP 429
  MODEL_TIMEOUT         request/model timeout
  INVALID_CONTRACT      package failed the frozen contract after projection
  RUNNER_UNAVAILABLE    CLI/model route missing
  EXCEPTION             anything else
The script also states, per run, the task completion rate so a benchmark can never report only the
successful subset as if it were the whole run.
"""
from __future__ import annotations

import json
import pathlib
import sys
from collections import Counter


REPO = pathlib.Path(__file__).resolve().parents[3]
OUT = REPO / "benchmark" / "reports" / "v013" / "runtime" / "RUNTIME_RELIABILITY_REPORT.json"

#: Runs that predate the danger-full-access fix, used as the O01 before/after evidence.
BEFORE_FIX = ["v012-B01-dev20", "v012-B02-dev20", "v012-B02-dev20r2", "v012-B01-dfa-dev20"]
AFTER_FIX = ["v013-O03b-B02-dev12", "v013-B02S-dev6r2", "v013-B02T-dev6r2"]


def classify(task: dict, raw: dict | None) -> str:
    error = str(task.get("error") or "")
    kind = str(task.get("errorKind") or "")
    events = (raw or {}).get("events") or []
    text = error.lower()
    if "windows-acl" in text or "setnamedsecurityinfo" in text or "grantwrite" in text or "sandbox" in text and "workspace" in text:
        return "ACL_PERMISSION_ERROR"
    if "http 429" in text or "rate limit" in text:
        return "PROVIDER_RATE_LIMIT"
    if "timed out" in text or "timeout" in kind.lower():
        return "MODEL_TIMEOUT"
    if kind == "invalid_contract" or "failed contract validation" in text:
        return "INVALID_CONTRACT"
    if kind == "runner_unavailable" or "missing_credential" in text or "no credential" in text:
        return "RUNNER_UNAVAILABLE"
    if kind == "command_failed" and not events:
        # The agent process died before emitting a single event. On this machine that is the ACL
        # grant failing before startup; the message is often only "exited 1".
        return "ACL_PERMISSION_ERROR"
    return "EXCEPTION"


def summarize(run_id: str) -> dict | None:
    run_dir = REPO / "benchmark" / "runs" / run_id
    if not (run_dir / "run.json").is_file():
        return None
    run = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    classes = Counter()
    per_task = []
    for task in run.get("tasks") or []:
        if task.get("status") == "ok":
            continue
        raw_path = run_dir / "raw" / f"{task['taskId']}.json"
        raw = json.loads(raw_path.read_text(encoding="utf-8")) if raw_path.is_file() else None
        label = classify(task, raw)
        classes[label] += 1
        per_task.append({"taskId": task["taskId"], "status": task.get("status"),
                         "errorKind": task.get("errorKind"), "failureClass": label,
                         "error": str(task.get("error") or "")[:200]})
    total = run.get("taskCount") or 0
    ok = run.get("tasksOk") or 0
    return {
        "runId": run_id,
        "configId": run.get("configId"),
        "taskCount": total,
        "tasksOk": ok,
        "tasksFailed": run.get("tasksFailed"),
        "taskCompletionRate": (ok / total) if total else None,
        "failureClasses": dict(sorted(classes.items())),
        "permissionMode": ((run.get("runner") or {}).get("env") or {}).get("DSH_PERMISSION_MODE"),
        "failedTasks": per_task,
    }


def main() -> int:
    run_dirs = sorted(p.name for p in (REPO / "benchmark" / "runs").glob("v0*") if (p / "run.json").is_file())
    rows = [row for row in (summarize(run_id) for run_id in run_dirs) if row]
    before = [row for row in rows if row["runId"] in BEFORE_FIX]
    after = [row for row in rows if row["runId"] in AFTER_FIX]
    aggregate = Counter()
    for row in rows:
        for label, count in row["failureClasses"].items():
            aggregate[label] += count
    document = {
        "schemaVersion": "chemex-v013-runtime-reliability/1.0.0",
        "generatedBy": "benchmark/v013/runtime/classify_failures.py",
        "failureTaxonomy": ["ACL_PERMISSION_ERROR", "PROVIDER_RATE_LIMIT", "MODEL_TIMEOUT",
                            "INVALID_CONTRACT", "RUNNER_UNAVAILABLE", "EXCEPTION"],
        "runs": rows,
        "failureClassTotals": dict(sorted(aggregate.items())),
        "O01": {
            "status": "measured",
            "beforeFix": {
                "runs": [row["runId"] for row in before],
                "taskCompletionRate": (sum(row["tasksOk"] for row in before) / sum(row["taskCount"] for row in before))
                if before else None,
                "aclFailures": sum(row["failureClasses"].get("ACL_PERMISSION_ERROR", 0) for row in before),
            },
            "afterFix": {
                "runs": [row["runId"] for row in after],
                "taskCompletionRate": (sum(row["tasksOk"] for row in after) / sum(row["taskCount"] for row in after))
                if after else None,
                "aclFailures": sum(row["failureClasses"].get("ACL_PERMISSION_ERROR", 0) for row in after),
            },
            "o01Metrics": {
                "taskCompletionRate": (sum(row["tasksOk"] for row in after) / sum(row["taskCount"] for row in after))
                if after else None,
                "aclFailuresAfterFix": sum(row["failureClasses"].get("ACL_PERMISSION_ERROR", 0) for row in after),
            },
            "note": "Completion rate is reported as a first-class metric; accuracy on the completed subset alone would overstate end-to-end capability.",
        },
        "rootCauses": [
            {"rootCauseId": "RC-ACL-WIN32-5",
             "title": "Default workspace-write sandbox fails its NTFS ACL grant on this machine, aborting agent starts before any model call",
             "failureClass": "ACL_PERMISSION_ERROR",
             "affectedTasks": aggregate.get("ACL_PERMISSION_ERROR", 0),
             "mitigation": "DSH_PERMISSION_MODE=danger-full-access for benchmark arms only, documented as an environment workaround; not proposed as the product default.",
             "evidence": "benchmark/runs/v012-B02-dev20/raw/*.json (exit 1, zero events)"},
            {"rootCauseId": "RC-PROVIDER-TIMEOUT",
             "title": "Model route request timeouts under concurrent load",
             "failureClass": "MODEL_TIMEOUT",
             "affectedTasks": aggregate.get("MODEL_TIMEOUT", 0),
             "mitigation": "bounded retry and lower concurrency; retries are counted, never hidden",
             "evidence": "benchmark/runs/v012-B01-dev20/raw/*.json"},
        ],
    }
    clobber_path = OUT.parent / "REPO_CLOBBER_EVENTS.json"
    clobber = json.loads(clobber_path.read_text(encoding="utf-8")) if clobber_path.is_file() else {"events": []}
    document["repositoryIsolation"] = {
        "agentWorkspace": "repository root (danger-full-access workaround)",
        "incident": clobber.get("events") or [],
        "finding": ("A live benchmark agent overwrote the tracked plugin manifest package.json with its own "
                    "ReviewPackage output. The file was restored from git and the guard now compares tracked "
                    "hashes after every run. This is why danger-full-access must not be the product default: "
                    "a task workspace must be writable while the repository and the gold store stay read-only."),
        "guard": "benchmark/v013/runtime/repo_clobber_guard.py",
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"runs": len(rows), "failureClassTotals": document["failureClassTotals"],
                      "O01": document["O01"]["afterFix"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
