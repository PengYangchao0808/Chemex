"""V0.1.6 arm runner: plan (default) and execute the five-arm matrix.

The runner never re-implements the V0.1.5 execution path.  Each run is a subprocess call to
``benchmark.v015.run_agent_tasks`` with its *existing* flags:

    --arm B02 --tasks <frozen task file> --run-id <v016 run id> --phase <arm id>

``--arm B02`` is the "ChemData skill + ChemData tools" arm the V0.1.5 runner knows; the V0.1.6
arm identity is carried by ``--phase`` (free text the runner records in its manifest and summary)
and, more importantly, by the *plugin state materialised in the working tree before the call* and
recorded as ``toolsetFingerprint``.  E00 restores the byte-exact V0.1.5 toolset; E04 runs the
integrated worktree; E01-E03 need the lead-frozen ``benchmark/datasets/v016/ARM_LAYERS.json``
layer manifest and refuse to run without it.

Dry-run (the default) prints, without touching the model:
  * the exact subprocess command line and the underlying DSH headless command line,
  * every task id and the isolated workspace root for that task,
  * the toolset fingerprint that would be recorded for each arm,
  * the required V0.1.5-runner patch (a ``--workspaces`` flag) that is missing today,
  * the gold-isolation plan when ``--goldless`` is requested.

``--execute`` is the only mode that launches model runs.  It wraps every run in
``begin_arm_state``/``end_arm_state`` and, with ``--goldless``, in the ACL gold lock; both are
restored in a finally block and the toolset fingerprint after restore is verified against the
pre-run fingerprint.

Usage::

    python -X utf8 -m benchmark.v016.run_arms --dry-run
    python -X utf8 -m benchmark.v016.run_arms --dry-run --arm E00 --track fig --split blind
    python -X utf8 -m benchmark.v016.run_arms --execute --arm E04 --track doc --split blind --goldless
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from benchmark.v015.arms import DEFAULT_CONCURRENCY, DEFAULT_TIMEOUT_SECONDS, MODEL, PERMISSION_MODE, WRAPPER
from benchmark.v015.common import REPO, read_json, sha256_file, utc_now, write_json
from benchmark.v015.run_agent_tasks import build_command, child_env, dsh_cli
from benchmark.v016 import arms_v016 as arms

DATASETS = REPO / "benchmark" / "datasets" / "v016"
DATASETS_V015 = REPO / "benchmark" / "datasets" / "v015"
REPORTS = REPO / "benchmark" / "reports" / "v016"
RUNS = REPO / "benchmark" / "runs"
WORKSPACES_PLANNED = REPO / "tmp" / "v016-workspaces"
EXEC_LOCK = REPO / "tmp" / "v016-execute.lock"

TRACKS = {
    "fig": {
        "title": "figure-level extraction",
        "taskFiles": {
            "dev": DATASETS / "tasks_fig_dev.json",
            "blind": DATASETS / "tasks_fig_blind.json",
            "hist": DATASETS_V015 / "tasks_fig_test.json",
        },
    },
    "doc": {
        "title": "full-paper extraction",
        "taskFiles": {
            "dev": DATASETS / "tasks_doc_dev.json",
            "blind": DATASETS / "tasks_doc_blind.json",
            "hist": DATASETS_V015 / "tasks_doc_test.json",
        },
    },
    "recon": {
        "title": "R-group reconstruction",
        "taskFiles": {
            "dev": DATASETS / "tasks_recon_dev.json",
            "blind": DATASETS / "tasks_recon_blind.json",
            "hist": DATASETS_V015 / "tasks_recon_test.json",
        },
    },
}
SPLITS = ("dev", "blind", "hist")

REQUIRED_V015_RUNNER_PATCH = {
    "file": "benchmark/v015/run_agent_tasks.py",
    "change": "add --workspaces <dir> (default tmp/v015-workspaces) and use it for WORKSPACES",
    "why": (
        "V0.1.6 task workspaces must be isolated under tmp/v016-workspaces/<runId>/<taskId>; the "
        "V0.1.5 runner hardcodes tmp/v015-workspaces.  Everything else (permission mode, env "
        "sanitisation, fingerprint recording, raw records, manifests) is reused unchanged."
    ),
    "minimal_diff": [
        "parser.add_argument('--workspaces', default='tmp/v015-workspaces')",
        "workspaces = Path(args.workspaces)",
        "prepare_workspace(..., workspaces=workspaces)",
        "run_one(..., workspaces=workspaces)",
    ],
}


# ---------------------------------------------------------------------------
# planning
# ---------------------------------------------------------------------------
def arm_expected_fingerprint(arm_id: str) -> dict:
    return arms.expected_fingerprint_for_arm(arm_id)


def build_plan(*, selected_arms: list[str], selected_tracks: list[str], selected_splits: list[str],
               concurrency: int, timeout: int, limit: int, only: str, goldless: bool) -> dict:
    fingerprint_status = arms.fingerprint_status()
    entries = []
    for arm_id in selected_arms:
        arm = arms.ARMS[arm_id]
        expected = arm_expected_fingerprint(arm_id)
        for track in selected_tracks:
            for split in selected_splits:
                task_file = TRACKS[track]["taskFiles"][split]
                if not task_file.is_file():
                    entries.append({
                        "runId": f"v016-{track}-{split}-{arm_id}",
                        "arm": arm_id,
                        "track": track,
                        "split": split,
                        "status": "missing_task_file",
                        "taskFile": task_file.relative_to(REPO).as_posix(),
                    })
                    continue
                payload = read_json(task_file)
                tasks = payload["tasks"] if isinstance(payload, dict) else payload
                task_ids = [task["taskId"] for task in tasks]
                if only:
                    wanted = {item.strip() for item in only.split(",") if item.strip()}
                    task_ids = [task_id for task_id in task_ids if task_id in wanted]
                if limit:
                    task_ids = task_ids[:limit]
                run_id = f"v016-{track}-{split}-{arm_id}"
                runner_command = [
                    sys.executable,
                    "-X",
                    "utf8",
                    "-m",
                    "benchmark.v015.run_agent_tasks",
                    "--arm",
                    "B02",
                    "--tasks",
                    task_file.relative_to(REPO).as_posix(),
                    "--run-id",
                    run_id,
                    "--phase",
                    arm_id,
                    "--concurrency",
                    str(concurrency),
                    "--timeout",
                    str(timeout),
                ]
                if only:
                    runner_command.extend(["--only", only])
                if limit:
                    runner_command.extend(["--limit", str(limit)])
                agent_command = [str(part) for part in build_command({"patches": []})]
                entries.append({
                    "runId": run_id,
                    "arm": arm_id,
                    "armTitle": arm["title"],
                    "track": track,
                    "trackTitle": TRACKS[track]["title"],
                    "split": split,
                    "taskFile": task_file.relative_to(REPO).as_posix(),
                    "taskFileSha256": sha256_file(task_file),
                    "taskCount": len(task_ids),
                    "taskIds": task_ids,
                    "workspaceRoot": (WORKSPACES_PLANNED / run_id).relative_to(REPO).as_posix() + "/<taskId>",
                    "workspaceRootActualUntilPatch": f"tmp/v015-workspaces/{run_id}/<taskId>",
                    "workspaceFlagRequired": "--workspaces",
                    "runnerCommand": runner_command,
                    "agentCliCommand": agent_command,
                    "env": {**{k: v for k, v in arm.get("env", {}).items()}, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
                    "permissionMode": PERMISSION_MODE,
                    "relaxedPermissionsUsed": False,
                    "pluginState": arm["pluginState"],
                    "layers": arm["layers"],
                    "expectedToolsetFingerprint": expected.get("aggregateSha256"),
                    "expectedFingerprintSource": expected.get("source"),
                    "expectedFingerprintStatus": expected.get("status"),
                    "goldlessPlanned": goldless,
                    "goldLockPaths": [item["path"] for item in arms.gold_manifest()["entries"] if item.get("exists")] if goldless else [],
                    "stagedPlugin": (arms.ISOLATED_ROOT / "plugin").relative_to(REPO).as_posix() if goldless else None,
                })
    return {
        "schema": "chemex.v016.run-plan/1",
        "generatedAt": utc_now(),
        "mode": "dry-run",
        "model": MODEL,
        "permissionMode": PERMISSION_MODE,
        "relaxedPermissionsUsed": False,
        "repoHead": fingerprint_status["repoHead"],
        "worktreeDirty": fingerprint_status["worktreeDirty"],
        "fingerprint": fingerprint_status,
        "armFingerprints": {arm_id: arm_expected_fingerprint(arm_id) for arm_id in selected_arms},
        "armLayers": {
            "path": arms.ARM_LAYERS_FILE.relative_to(REPO).as_posix(),
            "present": arms.ARM_LAYERS_FILE.is_file(),
        },
        "requiredV015RunnerPatch": REQUIRED_V015_RUNNER_PATCH,
        "goldIsolation": {
            "requested": goldless,
            "method": "goldless staged plugin + Windows deny-read ACE on gold paths + negative control",
            "stagedPlugin": (arms.ISOLATED_ROOT / "plugin").relative_to(REPO).as_posix(),
            "profileLink": str(arms.profile_plugin_link()),
            "goldPaths": [item["path"] for item in arms.gold_manifest()["entries"] if item.get("exists")],
            "protocol": "benchmark/v016/eval_protocol.md",
        },
        "runs": entries,
        "totalRuns": len(entries),
        "totalTasks": sum(entry.get("taskCount") or 0 for entry in entries),
    }


def print_plan(plan: dict) -> None:
    print("=" * 100)
    print("ChemEx V0.1.6 run plan (dry-run; no model is called)")
    print("=" * 100)
    fp = plan["fingerprint"]
    print(f"repo HEAD: {plan['repoHead']}  worktree dirty: {plan['worktreeDirty']}")
    print(f"frozen V0.1.5 toolset:   {fp['frozenV015']['aggregateSha256']}  ({fp['frozenV015']['fileCount']} files)")
    print(f"current worktree toolset:{fp['currentWorktree']['aggregateSha256']}  ({fp['currentWorktree']['fileCount']} files)")
    print(f"worktree == frozen V0.1.5: {fp['matchesFrozenV015']}")
    if fp["driftedFiles"]:
        print(f"drifted toolset files ({len(fp['driftedFiles'])}): {fp['driftedFiles'][:8]}{' ...' if len(fp['driftedFiles']) > 8 else ''}")
    print()
    print("Arm fingerprints that would be recorded:")
    for arm_id, block in plan["armFingerprints"].items():
        print(f"  {arm_id}: {block.get('aggregateSha256') or 'not computable'}  [{block.get('status')}] {block.get('source', '')}")
    print()
    if not plan["armLayers"]["present"]:
        print("!! ARM_LAYERS.json is missing: E01-E03 are NOT runnable yet (the plan reports them, the")
        print("!! executor refuses them).  Exact runner patch needed is listed below.")
        print()
    print(f"runs planned: {plan['totalRuns']}  tasks: {plan['totalTasks']}")
    print("-" * 100)
    for entry in plan["runs"]:
        if entry.get("status") == "missing_task_file":
            print(f"[{entry['runId']}] MISSING task file {entry['taskFile']}")
            continue
        print(f"[{entry['runId']}] arm={entry['arm']} track={entry['track']} split={entry['split']} tasks={entry['taskCount']}")
        print(f"  task file : {entry['taskFile']} (sha256 {entry['taskFileSha256'][:16]}...)")
        print(f"  workspace : {entry['workspaceRoot']}   (needs --workspaces; today: {entry['workspaceRootActualUntilPatch']})")
        print(f"  expected toolset fingerprint: {entry['expectedToolsetFingerprint']} [{entry['expectedFingerprintStatus']}]")
        print(f"  runner    : {' '.join(entry['runnerCommand'][-10:])}")
        if entry.get("goldlessPlanned"):
            print(f"  goldless  : staged plugin {entry['stagedPlugin']}, lock {len(entry['goldLockPaths'])} gold paths")
        print(f"  tasks     : {', '.join(entry['taskIds'][:6])}{' ...' if len(entry['taskIds']) > 6 else ''}")
    print("-" * 100)
    print("Missing V0.1.5 runner flag (required before any execute):")
    print(f"  file: {REQUIRED_V015_RUNNER_PATCH['file']}")
    print(f"  change: {REQUIRED_V015_RUNNER_PATCH['change']}")
    print(f"  why: {REQUIRED_V015_RUNNER_PATCH['why']}")
    print("  minimal diff:")
    for line in REQUIRED_V015_RUNNER_PATCH["minimal_diff"]:
        print(f"    + {line}")
    print("=" * 100)


# ---------------------------------------------------------------------------
# execution
# ---------------------------------------------------------------------------
def _acquire_exec_lock() -> None:
    if EXEC_LOCK.is_file():
        try:
            existing = json.loads(EXEC_LOCK.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            existing = {}
        raise SystemExit(
            f"execution lock exists ({EXEC_LOCK.relative_to(REPO).as_posix()}, started {existing.get('startedAt')}); "
            "refusing to run concurrent arm executions. Remove it only if you are sure no run is active."
        )
    EXEC_LOCK.parent.mkdir(parents=True, exist_ok=True)
    write_json(EXEC_LOCK, {"pid": os.getpid(), "startedAt": utc_now()})


def _release_exec_lock() -> None:
    try:
        EXEC_LOCK.unlink()
    except FileNotFoundError:
        pass


def execute_plan(plan: dict, *, goldless: bool, retarget_profile: bool) -> dict:
    _acquire_exec_lock()
    REPORTS.mkdir(parents=True, exist_ok=True)
    execution = {
        "schema": "chemex.v016.run-execution/1",
        "startedAt": utc_now(),
        "mode": "execute",
        "goldless": goldless,
        "retargetProfile": retarget_profile,
        "runs": [],
    }
    staged = None
    profile_previous = None
    try:
        if goldless:
            staged = arms.stage_goldless_plugin(arms.ISOLATED_ROOT / "plugin")
            if not staged["goldless"] or not staged["fingerprintMatches"]:
                raise SystemExit(f"goldless staging failed: {staged}")
            if retarget_profile:
                profile_previous = arms.retarget_profile(arms.ISOLATED_ROOT / "plugin")
                execution["profileRetarget"] = profile_previous
        for entry in plan["runs"]:
            if entry.get("status") == "missing_task_file":
                execution["runs"].append({**entry, "executed": False, "reason": "missing task file"})
                continue
            arm_id = entry["arm"]
            record = {**entry, "executed": False, "startedAt": utc_now()}
            handle = None
            lock = None
            started = time.perf_counter()
            try:
                handle = arms.begin_arm_state(arm_id, run_id=entry["runId"])
                actual = arms.current_toolset_fingerprint()["aggregateSha256"]
                expected = entry.get("expectedToolsetFingerprint")
                record["materializedFingerprint"] = actual
                if expected and actual != expected:
                    raise arms.ArmStateError(
                        f"arm state fingerprint mismatch before run: {actual} != {expected}"
                    )
                if goldless:
                    lock = arms.lock_gold()
                    record["goldLock"] = {"locked": lock["locked"], "lockFile": lock["lockFile"],
                                          "negativeControl": read_json(REPO / lock["lockFile"]).get("negativeControl")}
                env = child_env()
                env.update(entry.get("env") or {})
                run_started = time.perf_counter()
                completed = subprocess.run(
                    entry["runnerCommand"],
                    cwd=str(REPO),
                    env=env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=None,
                )
                record["executed"] = True
                record["returncode"] = completed.returncode
                record["wallTimeSeconds"] = round(time.perf_counter() - run_started, 1)
                record["stdoutTail"] = (completed.stdout or "")[-8000:]
                record["stderrTail"] = (completed.stderr or "")[-8000:]
                record["summaryFile"] = f"benchmark/runs/{entry['runId']}/run.json"
                run_json = RUNS / entry["runId"] / "run.json"
                if run_json.is_file():
                    summary = read_json(run_json)
                    record["recordedToolsetFingerprint"] = summary.get("toolsetFingerprint")
                    record["tasksOk"] = summary.get("tasksOk")
                    record["tasksFailed"] = summary.get("tasksFailed")
                    record["completionRate"] = summary.get("completionRate")
            finally:
                if lock is not None:
                    record["goldUnlock"] = arms.unlock_gold()
                if handle is not None:
                    record["stateRestore"] = arms.end_arm_state(handle)
                record["finishedAt"] = utc_now()
                record["totalWallTimeSeconds"] = round(time.perf_counter() - started, 1)
                execution["runs"].append(record)
                write_json(REPORTS / "RUN_EXECUTION.json", execution)
                print(f"[{entry['runId']}] executed={record['executed']} rc={record.get('returncode')} "
                      f"tasksOk={record.get('tasksOk')} fingerprint={record.get('recordedToolsetFingerprint')} "
                      f"restore={record.get('stateRestore', {}).get('restored')}")
    finally:
        if profile_previous is not None:
            execution["profileRestore"] = arms.restore_profile(profile_previous["previousTarget"])
        _release_exec_lock()
        execution["finishedAt"] = utc_now()
        write_json(REPORTS / "RUN_EXECUTION.json", execution)
    return execution


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="print the plan only (default)")
    parser.add_argument("--execute", action="store_true", help="launch the runs (model cost!)")
    parser.add_argument("--arm", action="append", choices=sorted(arms.ARMS), help="arm filter (repeatable)")
    parser.add_argument("--track", action="append", choices=sorted(TRACKS), help="track filter (repeatable)")
    parser.add_argument("--split", action="append", choices=list(SPLITS), help="split filter (repeatable)")
    parser.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY)
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--limit", type=int, default=0, help="smoke: only the first N tasks of every run")
    parser.add_argument("--only", default="", help="smoke: only these task ids (comma separated)")
    parser.add_argument("--goldless", action="store_true", help="lock gold ACLs + stage the goldless plugin")
    parser.add_argument("--retarget-profile", action="store_true",
                        help="with --execute --goldless: retarget the headless profile symlink to the staged plugin")
    parser.add_argument("--json-out", default=str(REPORTS / "RUN_PLAN.json"))
    args = parser.parse_args(argv)

    if args.execute and args.dry_run:
        raise SystemExit("choose either --dry-run or --execute")
    selected_arms = args.arm or sorted(arms.ARMS)
    selected_tracks = args.track or sorted(TRACKS)
    selected_splits = args.split or list(SPLITS)

    plan = build_plan(
        selected_arms=selected_arms,
        selected_tracks=selected_tracks,
        selected_splits=selected_splits,
        concurrency=args.concurrency,
        timeout=args.timeout,
        limit=args.limit,
        only=args.only,
        goldless=args.goldless,
    )
    print_plan(plan)
    if args.json_out:
        write_json(Path(args.json_out), plan)
        print(f"wrote {args.json_out}")
    if not args.execute:
        return 0

    try:
        dsh_cli()
    except SystemExit as exc:
        raise SystemExit(f"cannot execute: {exc}")
    arm_layers_needed = [
        entry for entry in plan["runs"]
        if arms.ARMS[entry["arm"]]["pluginState"] == "layered-worktree"
    ]
    if arm_layers_needed and not arms.ARM_LAYERS_FILE.is_file():
        raise SystemExit(
            "refusing to execute E01-E03: benchmark/datasets/v016/ARM_LAYERS.json is missing. "
            f"Required patch to the V0.1.5 runner: {REQUIRED_V015_RUNNER_PATCH}"
        )
    required_runs = [entry for entry in plan["runs"] if entry.get("status") != "missing_task_file"]
    if any(entry["workspaceFlagRequired"] not in entry["runnerCommand"] for entry in required_runs):
        print("warning: the V0.1.5 runner has no --workspaces flag yet; task workspaces fall back to")
        print("         tmp/v015-workspaces until the patch is applied.")
    execution = execute_plan(plan, goldless=args.goldless, retarget_profile=args.retarget_profile)
    print(json.dumps({"runs": len(execution["runs"]),
                      "executed": sum(1 for row in execution["runs"] if row.get("executed"))},
                     indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
