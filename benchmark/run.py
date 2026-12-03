"""Run a benchmark configuration against its manifests.

    python benchmark/run.py --config benchmark/configs/smoke-fixture.json
    python benchmark/run.py --config benchmark/configs/B02.json --resume
    python benchmark/run.py --config ... --run-id my-run --concurrency 4 --max-tasks 2

A run writes ``benchmark/runs/<runId>/``:

    manifest.json   resolved config + manifest hashes + the effective TaskSpec of every task
    run.json        per-task status, errors, token usage, wall time (deterministic order)
    raw/<taskId>.json        the recorded run output, replayable by FixtureRunner
    predictions/<taskId>.json  ReviewPackage -> declared official prediction format
    scores.json     written later by benchmark/score.py

Exit codes: 0 ok, 2 at least one task failed (others ran), 3 the run is blocked (no task could run),
1 configuration/validation error.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import sys
import time
import traceback
from pathlib import Path

if __package__ in (None, ""):  # allow `python benchmark/run.py`
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "benchmark"

from benchmark import chem, contract_repair, runners, validate  # noqa: E402
from benchmark.adapters import chemdata_to_official  # noqa: E402
from benchmark.common import (  # noqa: E402
    REPO_ROOT,
    RUN_ROOT,
    SCHEMA_VERSION,
    ensure_dir,
    load_json,
    rel,
    resolve,
    save_json,
    sha256_file,
    sha256_json,
    utc_now,
)

EXIT_OK, EXIT_CONFIG, EXIT_PARTIAL, EXIT_BLOCKED = 0, 1, 2, 3

CONFIG_REQUIRED = ("configId", "mode", "runner", "manifests", "execution")
CAPABILITY_FLAGS = ("directLlm", "skill", "fixedTools", "generatedTools", "validatedToolReuse", "humanFeedback")


class ConfigError(ValueError):
    pass


def validate_config(config: dict) -> list[str]:
    errors = []
    if not isinstance(config, dict):
        return ["config must be a JSON object"]
    for key in CONFIG_REQUIRED:
        if key not in config:
            errors.append(f"missing required key {key!r}")
    if errors:
        return errors
    if not isinstance(config["manifests"], list) or not config["manifests"]:
        errors.append("manifests must be a non-empty list of paths")
    if not isinstance(config.get("execution"), dict):
        errors.append("execution must be an object")
    else:
        execution = config["execution"]
        if not isinstance(execution.get("timeoutSeconds"), int) or execution["timeoutSeconds"] < 1:
            errors.append("execution.timeoutSeconds must be an integer >= 1")
        if not isinstance(execution.get("concurrency", 1), int) or execution.get("concurrency", 1) < 1:
            errors.append("execution.concurrency must be an integer >= 1")
    runner_spec = config.get("runner")
    if not isinstance(runner_spec, dict) or runner_spec.get("type") not in ("dsh", "fixture", "command", "direct"):
        errors.append("runner.type must be one of dsh | fixture | command | direct")
    if config.get("mode") not in ("live", "fixture"):
        errors.append("mode must be 'live' or 'fixture'")
    caps = config.get("capabilities") or {}
    for flag in CAPABILITY_FLAGS:
        if flag in caps and not isinstance(caps[flag], bool):
            errors.append(f"capabilities.{flag} must be a boolean")
    if "executable" in config and not isinstance(config["executable"], bool):
        errors.append("executable must be a boolean")
    return errors


def load_manifests(paths: list[str]) -> tuple[list[dict], list[dict]]:
    manifests, refs = [], []
    for path in paths:
        resolved = resolve(path)
        if not resolved.is_file():
            raise ConfigError(f"manifest not found: {path}")
        manifest = load_json(resolved)
        for key in ("manifestId", "status", "tasks"):
            if key not in manifest:
                raise ConfigError(f"manifest {path} is missing {key!r}")
        if manifest["status"] != "blocked":
            for task in manifest["tasks"]:
                errors = validate.validate_task_spec(task)
                if errors:
                    raise ConfigError(f"manifest {path}: TaskSpec {task.get('taskId')} is contract-invalid: {errors[:3]}")
        manifests.append(manifest)
        refs.append(
            {
                "path": rel(resolved),
                "sha256": sha256_file(resolved),
                "manifestId": manifest["manifestId"],
                "tier": manifest.get("tier"),
                "status": manifest["status"],
                "taskCount": manifest.get("taskCount", len(manifest["tasks"])),
                "blockedBy": manifest.get("blockedBy"),
            }
        )
    return manifests, refs


def effective_task(task: dict, config: dict) -> dict:
    """TaskSpec base from the manifest + execution profile from the config."""
    spec = dict(task)
    spec["constraints"] = dict(task.get("constraints") or {})
    execution = config["execution"]
    spec["constraints"]["budgetTokens"] = execution.get("budgetTokens", spec["constraints"].get("budgetTokens", 0))
    spec["constraints"]["timeoutSeconds"] = execution.get("timeoutSeconds", spec["constraints"].get("timeoutSeconds", 600))
    caps = config.get("capabilities") or {}
    if caps.get("toolsAllowed"):
        spec["constraints"]["toolsAllowed"] = list(caps["toolsAllowed"])
    spec["constraints"]["allowGeneratedTools"] = bool(caps.get("generatedTools", False))
    spec["constraints"]["allowNetwork"] = bool(caps.get("allowNetwork", False))
    return spec


def task_record(task_id: str, paper_id, status: str, output: dict | None = None, **extra) -> dict:
    output = output or {}
    record = {
        "taskId": task_id,
        "paperId": paper_id,
        "status": status,
        "errorKind": output.get("errorKind"),
        "error": output.get("error"),
        "attempts": output.get("attempts", 0),
        "wallTimeSeconds": output.get("wallTimeSeconds"),
        "usage": output.get("usage"),
        "hasReviewPackage": output.get("reviewPackage") is not None,
    }
    record.update(extra)
    return record


def write_blocked_run(config: dict, config_path: str, manifests: list[dict], manifest_refs: list[dict], run_dir: Path, reason: str, config_sha: str) -> int:
    timestamp = utc_now()
    tasks = []
    for manifest in manifests:
        for task in manifest.get("tasks", []):
            tasks.append(
                {
                    "taskId": task["taskId"],
                    "paperId": task.get("paperId"),
                    "status": "blocked",
                    "errorKind": "config_blocked",
                    "error": reason,
                    "attempts": 0,
                    "wallTimeSeconds": 0.0,
                    "usage": {"promptTokens": None, "completionTokens": None, "totalTokens": None, "source": "none"},
                    "hasReviewPackage": False,
                }
            )
    save_json(
        run_dir / "manifest.json",
        {
            "schemaVersion": SCHEMA_VERSION,
            "runId": run_dir.name,
            "configRef": rel(resolve(config_path)),
            "configSha256": config_sha,
            "config": config,
            "manifests": manifest_refs,
            "tasks": [{"taskId": t["taskId"], "effectiveSpec": None, "specSha256": None, "meta": {}} for t in tasks],
            "generatedAt": timestamp,
        },
    )
    save_json(
        run_dir / "run.json",
        {
            "schemaVersion": SCHEMA_VERSION,
            "runId": run_dir.name,
            "configId": config.get("configId"),
            "configRef": rel(resolve(config_path)),
            "mode": config.get("mode"),
            "status": "blocked",
            "blockedBy": reason,
            "notAModelResult": bool(config.get("notAModelResult", config.get("mode") == "fixture")),
            "runner": config.get("runner"),
            "model": config.get("model"),
            "capabilities": config.get("capabilities"),
            "execution": config.get("execution"),
            "manifestRefs": [ref["path"] for ref in manifest_refs],
            "manifestIds": [ref["manifestId"] for ref in manifest_refs],
            "taskCount": len(tasks),
            "tasksOk": 0,
            "tasksFailed": 0,
            "tasksBlocked": len(tasks),
            "tasks": tasks,
            "startedAt": timestamp,
            "finishedAt": utc_now(),
            "notes": ["run is blocked; no runner was invoked and no output exists"],
        },
    )
    print(f"run {run_dir.name}: BLOCKED - {reason}")
    print(f"artefacts: {rel(run_dir)}")
    return EXIT_BLOCKED


def execute_one(task: dict, spec: dict, runner, run_dir: Path, config: dict, timeout_seconds: int) -> dict:
    task_id = task["taskId"]
    raw_path = run_dir / "raw" / f"{task_id}.json"
    started = time.perf_counter()
    try:
        output = runner.run(spec)
    except runners.RunnerUnavailable as exc:
        output = runners.empty_output(task_id, getattr(runner, "name", "unknown"))
        output["errorKind"] = "runner_unavailable"
        output["error"] = str(exc)
        failure = getattr(runner, "last_failure", None) or {}
        for key in ("stderr", "raw", "events", "returncode", "code"):
            if failure.get(key) is not None:
                output[key] = failure[key]
    except Exception as exc:  # noqa: BLE001 - one task must never abort the batch
        output = runners.empty_output(task_id, getattr(runner, "name", "unknown"))
        output["errorKind"] = "exception"
        output["error"] = f"{type(exc).__name__}: {exc}"
        output.setdefault("notes", []).append(traceback.format_exc(limit=4)[-800:])
    elapsed = time.perf_counter() - started

    output["taskId"] = task_id
    contract_errors = []
    package = output.get("reviewPackage")
    projection = None
    if package is not None:
        contract_errors = validate.validate_review_package(package)
        # Deterministic, arm-agnostic contract projection: keeps the raw message untouched, records
        # every normalised pointer, and makes the *extraction* scoreable when the model's only fault
        # was JSON shape. Reported as a separate fact from raw contract validity.
        projection = contract_repair.repair_and_validate(package)
        output["reviewPackageRepaired"] = projection["package"]
        output["contractProjection"] = {
            "projectionVersion": projection["projectionVersion"],
            "rawValid": projection["rawValid"],
            "repairedValid": projection["repairedValid"],
            "actions": projection["actions"],
            "rawErrors": projection["rawErrors"],
            "repairedErrors": projection["repairedErrors"],
        }

    record = task_record(task_id, task.get("paperId"), "ok", output)
    record["contractValid"] = (not contract_errors) if package is not None else None
    record["contractValidRepaired"] = (projection["repairedValid"] if projection else None)
    record["contractProjectionActions"] = (len(projection["actions"]) if projection else None)
    record["contractErrors"] = contract_errors[:10]
    record["rawPath"] = rel(raw_path)
    if output.get("errorKind"):
        record["status"] = "blocked" if output["errorKind"] in ("runner_unavailable", "config_blocked") else "error"
    elif contract_errors and not (projection and projection["repairedValid"]):
        record["status"] = "error"
        record["errorKind"] = "invalid_contract"
        record["error"] = f"ReviewPackage failed contract validation ({len(contract_errors)} errors)"
        if config.get("outputs", {}).get("requireContractValid", True):
            record["contractEnforced"] = True
    elif contract_errors:
        # Raw shape failed but the projection recovered a valid package: keep the task scored and
        # record the projection as a run-health finding rather than a chemistry failure.
        record["contractEnforced"] = False
        record["projectionNotes"] = (
            f"raw package failed {len(contract_errors)} contract check(s); "
            f"{len(projection['actions']) if projection else 0} deterministic projection action(s) recovered validity"
        )

    save_json(raw_path, output)
    if output.get("stderr"):
        (run_dir / "raw" / f"{task_id}.stderr.txt").write_text(output["stderr"], encoding="utf-8", newline="\n")
        record["stderrPath"] = rel(run_dir / "raw" / f"{task_id}.stderr.txt")
    if output.get("events"):
        record["eventCount"] = len(output["events"])

    prediction_ref = None
    if package is not None and config.get("outputs", {}).get("writePredictions", True):
        official = chemdata_to_official.to_official(package)
        prediction_ref = run_dir / "predictions" / f"{task_id}.json"
        save_json(prediction_ref, official)
        record["predictionPath"] = rel(prediction_ref)
        record["reactionCount"] = official["structureCoverage"]["reactions"]
        record["reactionStructureCoverage"] = official["structureCoverage"]["withReactionSmiles"]
    record["figureCount"] = len((package or {}).get("experiments") or [])
    return record


def load_preflight_gate(path: Path, config: dict) -> dict:
    """Read the runtime preflight report and return the gate for this config.

    A live config may only run when preflight confirmed every capability it declares. The gate is
    deliberately strict: a missing report, a missing gate, or an unconfirmed tool all block the run
    instead of silently producing numbers for a capability the runtime does not have.
    """
    gate = {"checked": False, "path": rel(path), "sha256": None, "satisfied": False, "reason": None}
    if not path.is_file():
        gate["reason"] = (
            f"runtime preflight report not found at {rel(path)}; run `python benchmark/preflight.py` first "
            "or pass --skip-preflight (which records the run as capability-unverified)"
        )
        return gate
    gate["sha256"] = sha256_file(path)
    try:
        report = load_json(path)
    except Exception as exc:  # noqa: BLE001
        gate["reason"] = f"runtime preflight report is unreadable: {exc}"
        return gate
    gates = {entry.get("configId"): entry for entry in report.get("capabilityGates") or []}
    entry = gates.get(config.get("configId"))
    gate["checked"] = True
    if entry is None:
        gate["reason"] = f"runtime preflight has no capability gate for configId {config.get('configId')!r}"
        return gate
    gate.update(
        {
            "satisfied": bool(entry.get("satisfied")),
            "runnable": bool(entry.get("runnable")),
            "unconfirmedTools": entry.get("unconfirmedTools") or [],
            "requirements": entry.get("requirements") or [],
            "reason": None if entry.get("satisfied") else "one or more declared capabilities are unconfirmed",
        }
    )
    return gate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run a ChemData benchmark configuration.")
    parser.add_argument("--config", required=True, help="config JSON path (benchmark/configs/*.json)")
    parser.add_argument("--run-id", help="override the run id (must be unique unless --resume)")
    parser.add_argument("--resume", action="store_true", help="reuse finished task outputs of an existing run")
    parser.add_argument("--concurrency", type=int, help="override execution.concurrency")
    parser.add_argument("--max-tasks", type=int, help="limit the number of tasks (deterministic prefix)")
    parser.add_argument("--dsh-cli", help="override the dsh launcher path (config runner.cliPath)")
    parser.add_argument("--out", default=str(RUN_ROOT), help="run root (default benchmark/runs)")
    parser.add_argument("--manifests", nargs="*", default=None, help="override the config's manifest list (dev/release tiers)")
    parser.add_argument("--preflight", default="benchmark/reports/runtime-preflight.json", help="runtime preflight report path")
    parser.add_argument("--skip-preflight", action="store_true", help="run a live config without the capability gate (recorded as unverified)")
    args = parser.parse_args(argv)

    config_path = Path(args.config)
    if not config_path.is_absolute():
        config_path = REPO_ROOT / config_path
    if not config_path.is_file():
        print(f"config not found: {args.config}", file=sys.stderr)
        return EXIT_CONFIG
    config = load_json(config_path)
    errors = validate_config(config)
    if errors:
        print("invalid config:", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return EXIT_CONFIG
    config_sha = sha256_file(config_path)
    if args.dsh_cli:
        config.setdefault("runner", {})["cliPath"] = args.dsh_cli
    if args.manifests:
        config["manifests"] = list(args.manifests)

    try:
        manifests, manifest_refs = load_manifests(config["manifests"])
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return EXIT_CONFIG

    run_id = args.run_id or config.get("runId") or config["configId"]
    run_dir = Path(args.out) / run_id
    if run_dir.exists() and not args.resume:
        existing = run_dir / "run.json"
        if existing.is_file():
            print(f"run {run_id!r} already exists at {rel(run_dir)}; use --resume or --run-id", file=sys.stderr)
            return EXIT_CONFIG
    ensure_dir(run_dir)

    blocked_manifests = [ref for ref in manifest_refs if ref["status"] == "blocked"]
    if config.get("executable") is False or config.get("status") == "blocked":
        reason = config.get("blockedBy") or "config declares itself non-executable"
        return write_blocked_run(config, str(config_path), manifests, manifest_refs, run_dir, reason, config_sha)
    if blocked_manifests:
        print(
            "refusing to run: config references blocked manifest(s): "
            + ", ".join(f"{ref['manifestId']} ({ref.get('blockedBy')})" for ref in blocked_manifests),
            file=sys.stderr,
        )
        return EXIT_CONFIG

    # Capability gate: a live run may not claim a capability the runtime does not have.
    preflight_gate = {"checked": False, "satisfied": None, "reason": "fixture mode does not need the gate"}
    if config["mode"] == "live":
        preflight_path = Path(args.preflight)
        if not preflight_path.is_absolute():
            preflight_path = REPO_ROOT / preflight_path
        preflight_gate = load_preflight_gate(preflight_path, config)
        if not preflight_gate["satisfied"]:
            if args.skip_preflight:
                preflight_gate["overridden"] = True
                print(f"warning: preflight gate not satisfied ({preflight_gate.get('reason')}); --skip-preflight given", file=sys.stderr)
            else:
                print("refusing live run: the config's declared capabilities are not confirmed by the runtime:", file=sys.stderr)
                for requirement in preflight_gate.get("requirements") or []:
                    if not requirement.get("satisfied"):
                        print(f"  - {requirement.get('requirement')}: {requirement.get('detail')}", file=sys.stderr)
                if preflight_gate.get("unconfirmedTools"):
                    print(f"  - unconfirmed tools: {', '.join(preflight_gate['unconfirmedTools'])}", file=sys.stderr)
                print(f"  reason: {preflight_gate.get('reason')}", file=sys.stderr)
                return EXIT_CONFIG
        print(
            f"preflight gate: satisfied={preflight_gate['satisfied']} report={preflight_gate['path']} "
            f"(controller {preflight_gate.get('sha256', '')[:12]})"
        )

    timestamp = utc_now()
    ordered: list[tuple[dict, dict]] = []
    seen: set[str] = set()
    for manifest in manifests:
        meta = manifest.get("taskMeta") or {}
        for task in manifest.get("tasks", []):
            if task["taskId"] in seen:
                continue
            seen.add(task["taskId"])
            ordered.append((task, meta.get(task["taskId"], {})))
    if args.max_tasks is not None:
        ordered = ordered[: max(0, args.max_tasks)]

    specs = []
    for task, meta in ordered:
        spec = effective_task(task, config)
        specs.append(
            {
                "taskId": task["taskId"],
                "paperId": task.get("paperId"),
                "effectiveSpec": spec,
                "specSha256": sha256_json(spec),
                "meta": meta,
            }
        )
    save_json(
        run_dir / "manifest.json",
        {
            "schemaVersion": SCHEMA_VERSION,
            "runId": run_id,
            "configRef": rel(config_path),
            "configSha256": config_sha,
            "config": config,
            "manifests": manifest_refs,
            "tasks": specs,
            "preflight": preflight_gate,
            "generatedAt": timestamp,
        },
    )

    runner = runners.build_runner(config["runner"])
    execution = dict(config["execution"])
    if args.concurrency:
        execution["concurrency"] = args.concurrency
    concurrency = max(1, int(execution.get("concurrency", 1)))
    per_task_timeout = int(execution.get("timeoutSeconds", 600))
    records: dict[str, dict] = {}
    resumed: set[str] = set()

    pending = []
    for task, _meta in ordered:
        raw_path = run_dir / "raw" / f"{task['taskId']}.json"
        if args.resume and raw_path.is_file():
            try:
                previous = load_json(raw_path)
            except Exception:  # noqa: BLE001 - corrupt cache -> re-run
                previous = None
            if previous and not previous.get("errorKind"):
                record = task_record(task["taskId"], task.get("paperId"), "ok", previous)
                record["resumed"] = True
                record["rawPath"] = rel(raw_path)
                package = previous.get("reviewPackage")
                record["contractValid"] = (not validate.validate_review_package(package)) if package else None
                record["figureCount"] = len((package or {}).get("experiments") or [])
                pred = run_dir / "predictions" / f"{task['taskId']}.json"
                if pred.is_file():
                    record["predictionPath"] = rel(pred)
                records[task["taskId"]] = record
                resumed.add(task["taskId"])
                continue
        pending.append(task)

    print(f"run {run_id}: {len(ordered)} tasks ({len(resumed)} resumed), runner={runner.name}, concurrency={concurrency}")
    with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
        futures = {}
        for task in pending:
            spec = next(s for s in specs if s["taskId"] == task["taskId"])["effectiveSpec"]
            future = pool.submit(execute_one, task, spec, runner, run_dir, config, per_task_timeout)
            futures[future] = task
        for future in concurrent.futures.as_completed(futures):
            task = futures[future]
            try:
                record = future.result(timeout=per_task_timeout + 30)
            except concurrent.futures.TimeoutError:
                record = task_record(task["taskId"], task.get("paperId"), "error")
                record.update({"errorKind": "timeout", "error": f"task exceeded {per_task_timeout}s wall-clock guard"})
            except Exception as exc:  # noqa: BLE001 - isolation
                record = task_record(task["taskId"], task.get("paperId"), "error")
                record.update({"errorKind": "exception", "error": f"{type(exc).__name__}: {exc}"})
            records[task["taskId"]] = record

    ordered_records = [records[task["taskId"]] for task, _ in ordered if task["taskId"] in records]
    ok = sum(1 for r in ordered_records if r["status"] == "ok")
    failed = sum(1 for r in ordered_records if r["status"] == "error")
    blocked = sum(1 for r in ordered_records if r["status"] == "blocked")
    if blocked == len(ordered_records) and ordered_records:
        status = "blocked"
    elif failed or blocked:
        status = "partial"
    else:
        status = "ok"

    run_doc = {
        "schemaVersion": SCHEMA_VERSION,
        "runId": run_id,
        "configId": config["configId"],
        "configRef": rel(config_path),
        "mode": config["mode"],
        "status": status,
        "notAModelResult": bool(config.get("notAModelResult", config["mode"] == "fixture")),
        "runner": config["runner"],
        "model": config.get("model"),
        "capabilities": config.get("capabilities"),
        "execution": execution,
        "manifestRefs": [ref["path"] for ref in manifest_refs],
        "manifestIds": [ref["manifestId"] for ref in manifest_refs],
        "preflight": preflight_gate,
        "taskCount": len(ordered_records),
        "tasksOk": ok,
        "tasksFailed": failed,
        "tasksBlocked": blocked,
        "tasks": ordered_records,
        "startedAt": timestamp,
        "finishedAt": utc_now(),
        "environment": {"python": sys.version.split()[0], "rdkit": __import__("benchmark.chem", fromlist=["x"]).RDKIT_VERSION},
        "notes": [],
    }
    if resumed:
        run_doc["notes"].append(f"resumed {len(resumed)} task(s) from existing raw outputs")
    save_json(run_dir / "run.json", run_doc)

    print(f"run {run_id}: status={status} ok={ok} failed={failed} blocked={blocked}")
    print(f"artefacts: {rel(run_dir)}")
    for record in ordered_records:
        if record["status"] != "ok":
            print(f"  {record['taskId']}: {record['status']} ({record.get('errorKind')}) {record.get('error', '')[:160]}")
    if status == "blocked":
        return EXIT_BLOCKED
    if status == "partial":
        return EXIT_PARTIAL
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
