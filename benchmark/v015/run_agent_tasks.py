#!/usr/bin/env python3
"""V0.1.5 agent-arm runner: real DSH headless tasks in isolated per-task workspaces.

Carried over from the V0.1.4 runner with four additions required by the document-level benchmark:

* the run manifest and every task record carry the frozen ``toolsetFingerprint`` and ``repoHead``,
  so a baseline and an optimized sweep can never be silently conflated;
* per-task timeouts (document tasks need much longer than figure tasks);
* ``workspaceFileAudit`` records every tool call whose argument lexically escapes the workspace,
  which the independent audit re-checks;
* a task that the provider rate-limits is retried, never replaced or dropped.

No relaxed permissions: every child runs the shipped ``workspace-write`` preset and
``DSH_PERMISSION_MODE`` is removed from the child environment.

Usage::

    python -X utf8 -m benchmark.v015.run_agent_tasks --arm B02 \
        --tasks benchmark/datasets/v015/tasks_fig_dev.json --run-id v015-fig-dev-B02-baseline \
        --concurrency 4
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from benchmark.v014.common import extract_json_object, read_json, sha256_file, sha256_text, utc_now, write_json  # noqa: E402
from benchmark.v015.arms import (  # noqa: E402
    ARMS,
    BACKOFF_SECONDS,
    DEFAULT_CONCURRENCY,
    DEFAULT_TIMEOUT_SECONDS,
    DOC_TIMEOUT_SECONDS,
    MODEL,
    PERMISSION_MODE,
    WRAPPER,
    repo_head,
    toolset_fingerprint,
    worktree_dirty,
)

RUNS = REPO / "benchmark" / "runs"
WORKSPACES = REPO / "tmp" / "v015-workspaces"

_ABS_PATH = re.compile(r"[A-Za-z]:[\\/][^\s\"']+|/(?:home|Users|mnt|tmp)/[^\s\"']+")


def dsh_cli() -> Path:
    explicit = os.environ.get("DSH_CLI") or os.environ.get("DSH_CLI_PATH")
    if explicit and Path(explicit).is_file():
        return Path(explicit)
    base = os.environ.get("LOCALAPPDATA")
    if base:
        candidate = Path(base) / "Programs" / "DeepSeek Harness" / "resources" / "runtime" / "cli" / "bin" / "dsh.cmd"
        if candidate.is_file():
            return candidate
    raise SystemExit("dsh CLI not found: set DSH_CLI")


def child_env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("DSH_PERMISSION_MODE", None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def build_command(arm: dict) -> list[str]:
    command = [
        str(WRAPPER),
        "headless",
        "--json",
        "--approval-policy",
        "never",
        "--permission-mode",
        PERMISSION_MODE,
    ]
    for patch in arm.get("patches", []):
        command.extend(["--patch", str(REPO / patch)])
    command.append("-")
    return command


def parse_events(stdout: str) -> dict:
    events: list[dict] = []
    malformed = 0
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except Exception:  # noqa: BLE001
            malformed += 1
            continue
        if isinstance(value, dict):
            events.append(value)
        else:
            malformed += 1
    final = None
    for event in reversed(events):
        if event.get("type") == "final":
            final = event
            break
    tool_calls = [
        {"tool": event.get("tool"), "input": event.get("input")}
        for event in events
        if event.get("type") == "tool_call"
    ]
    tool_results = [
        {"tool": event.get("tool"), "ok": event.get("ok"), "output": str(event.get("output"))[:2000]}
        for event in events
        if event.get("type") == "tool_result"
    ]
    session = next((event.get("sessionId") for event in events if event.get("type") == "session"), None)
    reason = (final or {}).get("reason") or {}
    return {
        "events": events,
        "final": final,
        "text": (final or {}).get("text") or "",
        "reason": reason,
        "toolCalls": tool_calls,
        "toolResults": tool_results,
        "sessionId": session,
        "malformedLines": malformed,
    }


def prepare_workspace(run_id: str, task: dict, workspaces: Path | None = None) -> tuple[Path, dict]:
    root = Path(workspaces) if workspaces is not None else WORKSPACES
    workspace = root / run_id / task["taskId"]
    if workspace.exists():
        shutil.rmtree(workspace)
    workspace.mkdir(parents=True, exist_ok=True)
    hashes = {}
    for item in task.get("inputFiles", []):
        source = REPO / item["src"]
        target = workspace / item["dst"]
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        hashes[item["dst"]] = sha256_file(source)
    return workspace, hashes


def _escape_audit(tool_calls: list[dict], workspace: Path) -> list[dict]:
    """Flag tool calls whose argument text mentions an absolute path outside the workspace."""
    flagged = []
    root = str(workspace.resolve()).lower()
    for call in tool_calls:
        text = json.dumps(call.get("input"), ensure_ascii=False)
        for match in _ABS_PATH.finditer(text):
            path = match.group(0).lower()
            if path.startswith(root) or root in path:
                continue
            if path.startswith(str(REPO).lower()):
                flagged.append({"tool": call.get("tool"), "argument": match.group(0)})
    return flagged


def invoke_once(
    arm: dict, task: dict, run_id: str, default_timeout: int, workspaces: Path | None = None
) -> dict:
    prompt = task["prompt"]
    timeout = int(task.get("timeoutSeconds") or (DOC_TIMEOUT_SECONDS if task.get("track") == "document" else default_timeout))
    started = time.perf_counter()
    workspace, input_hashes = prepare_workspace(run_id, task, workspaces)
    command = build_command(arm)
    completed = subprocess.run(
        command,
        input=prompt.encode("utf-8"),
        cwd=str(workspace),
        env=child_env(),
        capture_output=True,
        timeout=timeout,
    )
    stdout = completed.stdout.decode("utf-8", "replace")
    stderr = completed.stderr.decode("utf-8", "replace")
    parsed = parse_events(stdout)
    answer = extract_json_object(parsed["text"])
    error_code = ((parsed["reason"] or {}).get("error") or {}).get("code") if isinstance(parsed["reason"], dict) else None
    reason_kind = (parsed["reason"] or {}).get("kind") if isinstance(parsed["reason"], dict) else None
    error_text = str(((parsed["reason"] or {}).get("error") or {}).get("message") or "") if isinstance(parsed["reason"], dict) else ""
    rate_limited = bool(
        error_code == "RATE_LIMIT"
        or "rate_limit" in (stderr + error_text).lower()
        or "429" in str(error_code or "")
        or " 429" in (stderr + error_text)[:600]
    )
    record = {
        "returncode": completed.returncode,
        "timeoutSeconds": timeout,
        "wallTimeSeconds": round(time.perf_counter() - started, 3),
        "stderrTail": stderr[-4000:],
        "finalReason": parsed["reason"],
        "finalTextSha256": sha256_text(parsed["text"]) if parsed["text"] else None,
        "finalText": parsed["text"],
        "answer": answer,
        "answerParsed": answer is not None,
        "toolCalls": parsed["toolCalls"],
        "toolCallCount": len(parsed["toolCalls"]),
        "toolNames": sorted({str(call.get("tool")) for call in parsed["toolCalls"]}),
        "toolResults": parsed["toolResults"][-30:],
        "sessionId": parsed["sessionId"],
        "eventCount": len(parsed["events"]),
        "malformedEventLines": parsed["malformedLines"],
        "events": parsed["events"],
        "workspace": workspace.relative_to(REPO).as_posix(),
        "workspaceFileAudit": _escape_audit(parsed["toolCalls"], workspace),
        "inputHashes": input_hashes,
        "command": command,
        "rateLimited": rate_limited,
        "reasonKind": reason_kind,
    }
    if rate_limited:
        record.update(status="error", errorKind="rate_limited",
                      error=f"provider rate limit: {error_text[:200] or stderr[-200:]}")
    elif completed.returncode != 0 and not parsed["text"]:
        record.update(status="error", errorKind="command_failed",
                      error=f"dsh exited {completed.returncode} without a final message")
    elif parsed["text"] and answer is None:
        record.update(status="error", errorKind="unparseable_answer",
                      error="final message did not contain a JSON object")
    else:
        record["status"] = "ok"
    return record


def run_one(
    arm_id: str,
    arm: dict,
    task: dict,
    run_id: str,
    timeout: int,
    retries: int,
    fingerprint: dict,
    workspaces: Path | None = None,
) -> dict:
    run_dir = RUNS / run_id
    raw_dir = run_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw_path = raw_dir / f"{task['taskId']}.json"
    if raw_path.is_file():
        try:
            existing = read_json(raw_path)
            if existing.get("status") == "ok":
                existing["resumed"] = True
                return existing
        except Exception:  # noqa: BLE001
            pass

    prompt = task["prompt"]
    record: dict = {
        "schemaVersion": "chemex-v015-agent-task/1.0.0",
        "runId": run_id,
        "arm": arm_id,
        "armTitle": arm["title"],
        "taskId": task["taskId"],
        "track": task.get("track"),
        "taskMeta": task.get("meta", {}),
        "promptSha256": sha256_text(prompt),
        "permissionMode": PERMISSION_MODE,
        "model": MODEL,
        "toolsetFingerprint": fingerprint["aggregateSha256"],
        "status": "error",
        "errorKind": None,
        "error": None,
        "attempts": 0,
        "attemptLog": [],
    }
    total_started = time.perf_counter()
    for attempt in range(retries + 1):
        record["attempts"] = attempt + 1
        try:
            attempt_record = invoke_once(arm, task, run_id, timeout, workspaces)
        except subprocess.TimeoutExpired:
            attempt_record = {
                "status": "error",
                "errorKind": "timeout",
                "error": f"task exceeded its timeout",
                "wallTimeSeconds": int(task.get("timeoutSeconds") or (DOC_TIMEOUT_SECONDS if task.get("track") == "document" else timeout)),
            }
        except Exception as exc:  # noqa: BLE001
            attempt_record = {
                "status": "error",
                "errorKind": "exception",
                "error": f"{type(exc).__name__}: {exc}",
                "traceback": traceback.format_exc()[-3000:],
            }
        record["attemptLog"].append(
            {
                "attempt": attempt + 1,
                "status": attempt_record.get("status"),
                "errorKind": attempt_record.get("errorKind"),
                "wallTimeSeconds": attempt_record.get("wallTimeSeconds"),
            }
        )
        record.update({key: value for key, value in attempt_record.items() if key != "attempts"})
        if attempt_record.get("status") == "ok":
            break
        retryable = attempt_record.get("errorKind") in ("rate_limited", "timeout", "command_failed", "exception")
        if not retryable or attempt >= retries:
            break
        delay = BACKOFF_SECONDS[min(attempt, len(BACKOFF_SECONDS) - 1)]
        print(f"    retry {task['taskId']} after {attempt_record.get('errorKind')} in {delay}s", flush=True)
        time.sleep(delay)
        record["status"] = "error"
    record["totalWallTimeSeconds"] = round(time.perf_counter() - total_started, 3)
    write_json(raw_path, record)
    return record


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--arm", required=True, choices=sorted(ARMS))
    parser.add_argument("--tasks", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--phase", default="", help="baseline | optimized | optimized-v2 | test")
    parser.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY)
    parser.add_argument(
        "--workspaces",
        default=str(WORKSPACES),
        help="per-run workspace root (default: tmp/v015-workspaces; V0.1.6 uses tmp/v016-workspaces)",
    )
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--retries", type=int, default=2)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--only", default="")
    args = parser.parse_args()

    arm = ARMS[args.arm]
    task_file = Path(args.tasks)
    if not task_file.is_absolute():
        task_file = REPO / task_file
    payload = read_json(task_file)
    tasks = payload["tasks"] if isinstance(payload, dict) else payload
    if args.only:
        wanted = {item.strip() for item in args.only.split(",") if item.strip()}
        tasks = [task for task in tasks if task["taskId"] in wanted]
    if args.limit:
        tasks = tasks[: args.limit]
    if not tasks:
        raise SystemExit("no tasks selected")

    fingerprint = toolset_fingerprint()
    run_dir = RUNS / args.run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    write_json(
        run_dir / "manifest.json",
        {
            "schemaVersion": "chemex-v015-run-manifest/1.0.0",
            "runId": args.run_id,
            "phase": args.phase,
            "arm": args.arm,
            "armTitle": arm["title"],
            "patches": arm.get("patches", []),
            "permissionMode": PERMISSION_MODE,
            "envSanitized": ["DSH_PERMISSION_MODE"],
            "model": MODEL,
            "repoHead": repo_head(),
            "worktreeDirty": worktree_dirty(),
            "toolsetFingerprint": fingerprint,
            "taskFile": task_file.relative_to(REPO).as_posix() if task_file.is_relative_to(REPO) else str(task_file),
            "taskFileSha256": sha256_file(task_file),
            "taskIds": [task["taskId"] for task in tasks],
            "concurrency": args.concurrency,
            "timeoutSeconds": args.timeout,
            "retries": args.retries,
            "startedAt": utc_now(),
        },
    )
    print(f"[{args.run_id}] {args.arm} phase={args.phase or '-'}: {len(tasks)} tasks, "
          f"concurrency {args.concurrency}, fingerprint {fingerprint['aggregateSha256'][:12]}", flush=True)

    results: list[dict] = []
    started = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures = {
            pool.submit(
                run_one,
                args.arm,
                arm,
                task,
                args.run_id,
                args.timeout,
                args.retries,
                fingerprint,
                Path(args.workspaces),
            ): task
            for task in tasks
        }
        for index, future in enumerate(concurrent.futures.as_completed(futures), 1):
            task = futures[future]
            try:
                record = future.result()
            except Exception as exc:  # noqa: BLE001
                record = {
                    "taskId": task["taskId"],
                    "status": "error",
                    "errorKind": "exception",
                    "error": f"{type(exc).__name__}: {exc}",
                }
            results.append(record)
            print(
                f"  [{index}/{len(tasks)}] {record.get('taskId')} {record.get('status')} "
                f"{round(float(record.get('wallTimeSeconds') or 0), 1)}s "
                f"tools={record.get('toolCallCount')} parsed={record.get('answerParsed')}",
                flush=True,
            )

    ok = [item for item in results if item.get("status") == "ok"]
    summary = {
        "schemaVersion": "chemex-v015-run-summary/1.0.0",
        "runId": args.run_id,
        "phase": args.phase,
        "arm": args.arm,
        "armTitle": arm["title"],
        "status": "ok" if len(ok) == len(results) else "partial",
        "notAModelResult": False,
        "taskCount": len(results),
        "tasksOk": len(ok),
        "tasksFailed": len(results) - len(ok),
        "tasksBlocked": 0,
        "completionRate": len(ok) / len(results) if results else None,
        "wallTimeSeconds": round(time.perf_counter() - started, 3),
        "averageTaskSeconds": (
            sum(float(item.get("wallTimeSeconds") or 0) for item in results) / len(results) if results else None
        ),
        "totalAttempts": sum(int(item.get("attempts") or 0) for item in results),
        "failureClasses": _failure_classes(results),
        "toolUsage": _tool_usage(results),
        "permissionMode": PERMISSION_MODE,
        "relaxedPermissionsUsed": False,
        "toolsetFingerprint": fingerprint["aggregateSha256"],
        "repoHead": repo_head(),
        "retries": args.retries,
        "finishedAt": utc_now(),
        "tasks": [
            {
                key: item.get(key)
                for key in (
                    "taskId",
                    "track",
                    "status",
                    "errorKind",
                    "error",
                    "wallTimeSeconds",
                    "attempts",
                    "toolCallCount",
                    "toolNames",
                    "answerParsed",
                    "resumed",
                )
            }
            for item in sorted(results, key=lambda item: item.get("taskId") or "")
        ],
    }
    write_json(run_dir / "run.json", summary)
    print(json.dumps({key: summary[key] for key in ("runId", "tasksOk", "tasksFailed", "completionRate", "wallTimeSeconds")}, indent=2))
    return 0


def _failure_classes(results: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in results:
        if item.get("status") == "ok":
            continue
        key = str(item.get("errorKind") or "unknown")
        counts[key] = counts.get(key, 0) + 1
    return counts


def _tool_usage(results: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in results:
        for call in item.get("toolCalls") or []:
            name = str(call.get("tool"))
            counts[name] = counts.get(name, 0) + 1
    return dict(sorted(counts.items(), key=lambda pair: -pair[1]))


if __name__ == "__main__":
    raise SystemExit(main())
