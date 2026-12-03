#!/usr/bin/env python3
"""Run real V0.1.2 A4 benchmark arms sequentially and preserve process/runtime evidence."""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
AUDITS = {
    "B01": "runtime-audit-b01.json",
    "B02-S": "runtime-audit-b02s.json",
    "B02-T": "runtime-audit-b02t.json",
    "B02": "runtime-audit-b02.json",
    "B03": "runtime-audit-b03.json",
}


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def save_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", choices=["smoke", "ablation", "expanded"], required=True)
    parser.add_argument("--arms", nargs="+", default=None)
    parser.add_argument("--suffix", default="")
    args = parser.parse_args()
    process_key = args.stage + args.suffix
    if args.stage == "smoke":
        arms, max_tasks = ["B01", "B02", "B03"], 1
    elif args.stage == "ablation":
        arms, max_tasks = ["B02-S", "B02-T"], 1
    else:
        arms, max_tasks = ["B03"], 2
    if args.arms:
        arms = args.arms
    process_records = []
    for arm in arms:
        run_id = f"v012-autonomous-{arm.lower().replace('_', '')}-{process_key}"
        run_dir = REPO / "benchmark" / "runs" / run_id
        if (run_dir / "run.json").is_file():
            raise SystemExit(f"refusing to overwrite completed run: {run_dir}")
        config = REPO / "benchmark" / "configs" / "v012" / "autonomous" / f"{arm}.json"
        command = [
            sys.executable,
            "benchmark/run.py",
            "--config",
            config.relative_to(REPO).as_posix(),
            "--run-id",
            run_id,
            "--max-tasks",
            str(max_tasks),
        ]
        if arm in ("B02-S", "B02-T"):
            command.append("--skip-preflight")
        audit_src = REPO / "benchmark" / "v012" / "autonomous" / AUDITS[arm]
        if audit_src.exists():
            audit_src.unlink()
        started = time.perf_counter()
        started_at = utc_now()
        try:
            proc = subprocess.run(command, cwd=REPO, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=(max_tasks * 1300 + 180))
            returncode = proc.returncode
            stdout, stderr = proc.stdout, proc.stderr
            error = None
        except subprocess.TimeoutExpired as exc:
            returncode = 124
            stdout = exc.stdout if isinstance(exc.stdout, str) else ""
            stderr = exc.stderr if isinstance(exc.stderr, str) else ""
            error = f"orchestrator timeout after {max_tasks * 1300 + 180}s"
        wall = round(time.perf_counter() - started, 6)
        record = {
            "arm": arm,
            "stage": args.stage,
            "suffix": args.suffix,
            "runId": run_id,
            "command": command,
            "startedAt": started_at,
            "finishedAt": utc_now(),
            "wallTimeSeconds": wall,
            "returncode": returncode,
            "error": error,
            "runPath": f"benchmark/runs/{run_id}/run.json",
            "runtimeAuditPath": None,
        }
        log_dir = REPO / "tmp" / "v012-autonomous" / "live-process"
        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / f"{run_id}.stdout.txt").write_text(stdout or "", encoding="utf-8", newline="\n")
        (log_dir / f"{run_id}.stderr.txt").write_text(stderr or "", encoding="utf-8", newline="\n")
        record["stdoutPath"] = f"tmp/v012-autonomous/live-process/{run_id}.stdout.txt"
        record["stderrPath"] = f"tmp/v012-autonomous/live-process/{run_id}.stderr.txt"
        if audit_src.is_file():
            target = run_dir / "runtime-gating-audit.json"
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(audit_src, target)
            record["runtimeAuditPath"] = f"benchmark/runs/{run_id}/runtime-gating-audit.json"
        run_json = run_dir / "run.json"
        if run_json.is_file():
            run = json.loads(run_json.read_text(encoding="utf-8"))
            record["runStatus"] = run.get("status")
            record["taskCount"] = run.get("taskCount")
            record["tasksOk"] = run.get("tasksOk")
            record["tasksFailed"] = run.get("tasksFailed")
            record["tasksBlocked"] = run.get("tasksBlocked")
            record["totalTokens"] = sum((task.get("usage") or {}).get("totalTokens") or 0 for task in run.get("tasks") or [])
            record["tokenSource"] = sorted({(task.get("usage") or {}).get("source") for task in run.get("tasks") or []})
        process_records.append(record)
        save_json(REPO / "tmp" / "v012-autonomous" / f"live-{process_key}-process.json", {"stage": args.stage, "suffix": args.suffix, "runs": process_records})
        print(json.dumps(record, ensure_ascii=False), flush=True)
    return 0 if all(record["returncode"] == 0 for record in process_records) else 2


if __name__ == "__main__":
    raise SystemExit(main())
