"""Generate the V0.1.2 deliverables from measured run/track artefacts.

No capability score is authored in this file. Track agents own their measurements; this script only
joins their immutable fragments with the shared Harness run directories. Missing evidence remains
OPEN/BLOCKED. Run raw data and external references stay local-only; ledgers contain paths and hashes.
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import math
import pathlib
import sys
from datetime import datetime, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "benchmark"

from benchmark.common import REPO_ROOT, RUN_ROOT, load_json, rel, resolve, save_json, sha256_file

SCHEMA = "chemex-v012-report/1.0.0"
TRACK_SCHEMA = "chemex-v012-track-report/1.0.0"
REPORT_ROOT = REPO_ROOT / "benchmark" / "reports" / "v012"
#: The V0.1.1 deliverable names at the repository root are pinned by a regression test, so V0.1.2
#: writes its own set here instead of overwriting the historical report.
DELIVERABLE_ROOT = REPORT_ROOT / "deliverables"
FREEZE_PATH = REPO_ROOT / "benchmark" / "v012" / "shared" / "freeze.json"
REQUIRED_ARMS = ("B00", "B00-C", "B01", "B02-S", "B02-T", "B02", "B03", "B04", "B05")
#: Runs kept on disk as failure evidence but superseded by a later run of the same arm/tier.
#: They are reported as infrastructure failures, never as capability zeros.
SUPERSEDED_RUNS = {
    "v012-B01-dev20": "native sandbox aborted part of the arm; control superseded by the danger-full-access evidence",
    "v012-B02-dev20": "all tasks exited 1 with no events (NTFS ACL sandbox grant failure)",
    "v012-B02-dev20r2": "same ACL failure, reproduced 20/20",
    "v012-B02-probe3": "exploratory probe",
    "v012-B02-dfa-probe3": "3-task smoke of the fixed configuration",
}
CORE_CAPABILITIES = (
    "text_conditions", "yield", "molecular_connectivity", "stereo", "reaction_topology",
    "multistep", "rgroup", "autonomous_tool_generation", "tool_reuse", "rph_ready", "human_feedback",
)


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def read_json(path: Path, default=None):
    try:
        return load_json(path)
    except (OSError, ValueError, TypeError):
        return default


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def fmt(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        if not math.isfinite(value):
            return str(value)
        return f"{value:.4f}"
    return str(value).replace("|", "\\|").replace("\n", " ")


def md_table(headers: list[str], rows: list[list]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    lines.extend("| " + " | ".join(fmt(cell) for cell in row) + " |" for row in rows)
    return "\n".join(lines) if rows else "_No measured rows._"


def track_reports() -> list[dict]:
    reports = []
    for path in sorted(REPORT_ROOT.glob("*/TRACK_REPORT*.json")):
        doc = read_json(path)
        if not isinstance(doc, dict) or not doc.get("trackId"):
            continue
        item = dict(doc)
        item["_path"] = rel(path)
        reports.append(item)
    return sorted(reports, key=lambda row: (str(row.get("trackId")), row["_path"]))


def run_directories(reports: list[dict]) -> list[Path]:
    paths = {path.parent for path in RUN_ROOT.glob("v012-*/run.json")}
    for report in reports:
        for run in report.get("runs") or []:
            value = run.get("path")
            if not value:
                continue
            path = resolve(value)
            if path.is_file() and path.name == "run.json":
                path = path.parent
            if (path / "run.json").is_file():
                paths.add(path)
    return sorted(paths, key=lambda path: rel(path))


def manifest_index(run_dir: Path) -> tuple[dict, dict, list[dict]]:
    manifest = read_json(run_dir / "manifest.json", {}) or {}
    specs = {row.get("taskId"): row for row in manifest.get("tasks") or [] if row.get("taskId")}
    meta = manifest.get("config") or {}
    refs = manifest.get("manifests") or []
    return specs, meta, refs


def reference_versions(refs: list[dict]) -> list[dict]:
    versions = []
    for ref in refs:
        item = {key: ref.get(key) for key in ("path", "sha256", "manifestId", "tier") if ref.get(key) is not None}
        manifest_path = resolve(ref.get("path") or "")
        source = read_json(manifest_path, {}) or {}
        gold_ref = source.get("goldRef")
        if gold_ref:
            item["goldRef"] = gold_ref
            gold_path = resolve(gold_ref)
            if gold_path.is_file():
                item["goldSha256"] = sha256_file(gold_path)
        if item:
            versions.append(item)
    return versions


def tool_trace_summary(raw: dict) -> dict:
    events = raw.get("events") or []
    trajectory = raw.get("trajectory") or []
    tool_events = 0
    generated = []

    def visit(node):
        nonlocal tool_events
        if isinstance(node, dict):
            kind = str(node.get("type") or node.get("kind") or "").lower()
            if "tool" in kind and kind not in ("tool_definitions",):
                tool_events += 1
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)

    # Only top-level event envelopes are counted; recursive nested duplicates would inflate usage.
    for event in events if isinstance(events, list) else []:
        if isinstance(event, dict):
            kind = str(event.get("type") or event.get("kind") or "").lower()
            if "tool" in kind:
                tool_events += 1
    package = raw.get("reviewPackage") or {}
    provenance = package.get("provenance") or {}
    refs = provenance.get("generatedToolRefs") or []
    if isinstance(refs, list):
        generated = refs
    return {
        "eventCount": len(events) if isinstance(events, list) else 0,
        "trajectoryEventCount": len(trajectory) if isinstance(trajectory, list) else 0,
        "toolEventCount": tool_events,
        "toolEventCountDefinition": "top-level recorded event envelopes whose type/kind contains 'tool'; null semantics are not inferred",
        "generatedToolRefs": generated,
    }


def harness_ledger(run_dirs: list[Path]) -> list[dict]:
    rows = []
    for run_dir in run_dirs:
        run = read_json(run_dir / "run.json", {}) or {}
        if run.get("notAModelResult"):
            continue
        specs, config, refs = manifest_index(run_dir)
        scores = read_json(run_dir / "scores.json", {}) or {}
        score_by_task = {row.get("taskId"): row for row in scores.get("tasks") or []}
        versions = reference_versions(refs)
        for task in run.get("tasks") or []:
            task_id = task.get("taskId")
            spec_row = specs.get(task_id) or {}
            spec = spec_row.get("effectiveSpec") or {}
            raw_path = run_dir / "raw" / f"{task_id}.json"
            raw = read_json(raw_path, {}) or {}
            package = raw.get("reviewPackage") or {}
            provenance = package.get("provenance") or {}
            row = {
                "schemaVersion": "chemex-v012-run-ledger/1.0.0",
                "runId": run.get("runId") or run_dir.name,
                "runPath": rel(run_dir),
                "configId": run.get("configId"),
                "configSha256": (read_json(run_dir / "manifest.json", {}) or {}).get("configSha256"),
                "taskId": task_id,
                "paperId": task.get("paperId"),
                "status": task.get("status"),
                "mode": run.get("mode"),
                "model": (run.get("model") or {}).get("modelId") or (run.get("model") or {}).get("model") or raw.get("model"),
                "provider": (run.get("model") or {}).get("provider"),
                "agentRunner": (run.get("runner") or {}).get("type"),
                "capabilities": run.get("capabilities"),
                "skillVersion": provenance.get("skillVersion"),
                "toolVersions": provenance.get("toolVersions"),
                "inputHashes": [
                    {"path": item.get("path"), "role": item.get("role"), "sha256": item.get("sha256")}
                    for item in spec.get("inputs") or []
                ],
                "effectiveSpecSha256": spec_row.get("specSha256"),
                "referenceDataVersions": versions,
                "rawOutputPath": rel(raw_path) if raw_path.is_file() else None,
                "rawOutputSha256": sha256_file(raw_path) if raw_path.is_file() else None,
                "rawModelTextPresent": isinstance(raw.get("raw"), str) and bool(raw.get("raw")),
                "rawReviewPackagePresent": raw.get("reviewPackage") is not None,
                "repairedReviewPackagePresent": raw.get("reviewPackageRepaired") is not None,
                "contractProjection": raw.get("contractProjection"),
                "trace": tool_trace_summary(raw),
                "attempts": task.get("attempts"),
                "wallTimeSeconds": task.get("wallTimeSeconds"),
                "usage": task.get("usage"),
                "failure": {"kind": task.get("errorKind"), "reason": task.get("error")} if task.get("errorKind") or task.get("error") else None,
                "contractValidRaw": task.get("contractValid"),
                "contractValidRepaired": task.get("contractValidRepaired"),
                "score": score_by_task.get(task_id),
                "scorer": scores.get("scorer"),
                "scoreVersion": scores.get("scoreVersion"),
                "runStartedAt": run.get("startedAt"),
                "runFinishedAt": run.get("finishedAt"),
            }
            rows.append(row)
    return sorted(rows, key=lambda row: (row["runId"], str(row["taskId"])))


def fragment_ledgers(reports: list[dict]) -> list[dict]:
    rows = []
    for report in reports:
        base = resolve(report["_path"]).parent
        candidates = [base / "RUN_LEDGER.jsonl"]
        for path in candidates:
            if not path.is_file():
                continue
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(row, dict):
                    row.setdefault("sourceTrack", report.get("trackId"))
                    row.setdefault("sourceLedger", rel(path))
                    rows.append(row)
        for row in report.get("runLedger") or []:
            if isinstance(row, dict):
                item = dict(row)
                item.setdefault("sourceTrack", report.get("trackId"))
                item.setdefault("sourceLedger", report["_path"])
                rows.append(item)
    return rows


def dataset_inventory(reports: list[dict]) -> dict:
    observations = []
    seen = set()
    for report in reports:
        for dataset in report.get("datasets") or []:
            dataset_id = dataset.get("datasetId") or dataset.get("id")
            if not dataset_id:
                continue
            item = dict(dataset)
            item["datasetId"] = dataset_id
            item["trackId"] = report.get("trackId")
            item["evidenceRef"] = report["_path"]
            key = (dataset_id, report.get("trackId"), json.dumps(item, sort_keys=True, default=str))
            if key not in seen:
                seen.add(key)
                observations.append(item)
    access_path = REPORT_ROOT / "access" / "chemrxn-bench.json"
    access = read_json(access_path)
    if access and not any(row["datasetId"] == "chemrxn-bench-rxnminer" for row in observations):
        observations.append({
            "datasetId": "chemrxn-bench-rxnminer", "trackId": "T7", "access": access.get("status"),
            "referenceConfidence": "human_annotated", "revision": access.get("sha"),
            "accessEvidence": access, "evidenceRef": rel(access_path),
        })
    baseline = read_json(REPO_ROOT / "DATASET_REGISTRY.json", {}) or {}
    return {
        "schemaVersion": SCHEMA, "generatedAt": utc_now(), "generatedBy": "benchmark/report_v012.py",
        "datasets": sorted(observations, key=lambda row: (row["datasetId"], str(row.get("trackId")))),
        "baselineRegistry": {"path": "DATASET_REGISTRY.json", "sha256": sha256_file(REPO_ROOT / "DATASET_REGISTRY.json"), "entries": len(baseline.get("datasets") or [])},
        "policy": "Silver/machine-extracted references are consistency/stress data only and are never promoted to human Gold.",
    }


def _scored_tasks(run_path) -> int | None:
    """Count tasks the scorer actually scored (a task with a package and a gold reference)."""
    scores = read_json(pathlib.Path(run_path) / "scores.json", {}) or {}
    rows = scores.get("tasks") or []
    if not rows:
        return None
    return sum(1 for row in rows if row.get("scored"))


def run_metric(report_run: dict) -> dict:
    if report_run.get("metrics"):
        return report_run["metrics"]
    path = resolve(report_run.get("path") or "")
    if path.is_file() and path.name == "run.json":
        path = path.parent
    scores = read_json(path / "scores.json", {}) or {}
    return scores.get("metrics") or {}


def ablation_report(reports: list[dict]) -> dict:
    cells = []
    runs_by_group = collections.defaultdict(list)
    for report in reports:
        for run in report.get("runs") or []:
            run_path = resolve(run.get("path") or "")
            if run_path.is_file() and run_path.name == "run.json":
                run_path = run_path.parent
            run_doc = read_json(run_path / "run.json", {}) or {}
            manifest = read_json(run_path / "manifest.json", {}) or {}
            superseded = run.get("runId") in SUPERSEDED_RUNS
            cell = {
                "trackId": report.get("trackId"), "arm": run.get("arm") or run_doc.get("configId"),
                "superseded": superseded,
                "supersededReason": SUPERSEDED_RUNS.get(run.get("runId")),
                "runId": run.get("runId"), "runPath": run.get("path"), "status": run.get("status"),
                "datasetId": run.get("datasetId"), "tier": run.get("tier"),
                "tasksAttempted": run.get("tasksAttempted", run_doc.get("taskCount")),
                "tasksCompleted": run.get("tasksCompleted", run_doc.get("tasksOk")),
                "tasksScored": run.get("tasksScored") if run.get("tasksScored") is not None else _scored_tasks(run_path),
                "metrics": run_metric(run), "model": run_doc.get("model"),
                "execution": run_doc.get("execution"), "capabilities": run_doc.get("capabilities"),
                "manifestRefs": run_doc.get("manifestRefs") or [row.get("path") for row in manifest.get("manifests") or []],
                "notAModelResult": bool(run_doc.get("notAModelResult", False)),
                "modelCallsObserved": bool((run.get("tasksCompleted", run_doc.get("tasksOk")) or 0) > 0),
                "failureKinds": sorted({(t.get("errorKind") or "none") for t in run_doc.get("tasks") or [] if t.get("status") not in ("ok", "completed")}),
            }
            cells.append(cell)
            if not cell["notAModelResult"] and cell["modelCallsObserved"] and not superseded:
                key = (report.get("trackId"), run.get("datasetId"), run.get("tier"), tuple(cell["manifestRefs"] or []))
                runs_by_group[key].append(cell)
    pairs = []
    pair_names = (("B00", "B00-C"), ("B00", "B01"), ("B00-C", "B01"), ("B01", "B02-S"), ("B01", "B02-T"), ("B01", "B02"), ("B02", "B03"), ("B03", "B04"))
    for key, runs in sorted(runs_by_group.items(), key=lambda item: str(item[0])):
        by_arm = {row["arm"]: row for row in runs}
        for left, right in pair_names:
            if left not in by_arm or right not in by_arm:
                continue
            a, b = by_arm[left], by_arm[right]
            deltas = {}
            for metric in sorted(set(a["metrics"]) & set(b["metrics"])):
                av, bv = a["metrics"].get(metric), b["metrics"].get(metric)
                if isinstance(av, (int, float)) and not isinstance(av, bool) and isinstance(bv, (int, float)) and not isinstance(bv, bool):
                    deltas[metric] = bv - av
            pairs.append({
                "trackId": key[0], "datasetId": key[1], "tier": key[2], "from": left, "to": right,
                "fromRunId": a["runId"], "toRunId": b["runId"], "sameManifestRefs": True,
                "sameModel": a.get("model") == b.get("model"), "executionA": a.get("execution"), "executionB": b.get("execution"),
                "deltas": deltas, "note": "Manifest identity does not alone prove equal effective budget or runtime permission isolation; inspect execution/capabilities.",
            })
    fragments = []
    for path in sorted(REPORT_ROOT.glob("*/ABLATION_FRAGMENT.json")):
        fragments.append({"path": rel(path), "content": read_json(path)})
    measured_arms = sorted({row["arm"] for row in cells if row["arm"] and not row["notAModelResult"]})
    return {
        "schemaVersion": SCHEMA, "generatedAt": utc_now(), "generatedBy": "benchmark/report_v012.py",
        "cells": cells, "pairedDeltas": pairs, "fragments": fragments,
        "requiredArms": list(REQUIRED_ARMS), "armsWithMeasuredRuns": measured_arms,
        "armsWithoutMeasuredRuns": [arm for arm in REQUIRED_ARMS if arm not in measured_arms],
        "policy": "Only real runs are measured. A config label or prompt-only claim is not runtime permission isolation.",
    }


def normalize_ticket(ticket: dict, origin: str) -> dict:
    item = dict(ticket)
    item["_origin"] = origin
    return item


def collect_tickets(reports: list[dict], run_dirs: list[Path]) -> list[dict]:
    tickets = []
    old_path = REPO_ROOT / "ERROR_ANALYSIS.jsonl"
    if old_path.is_file():
        for line in old_path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                tickets.append(normalize_ticket(row, "v011"))
    for report in reports:
        for ticket in report.get("errors") or []:
            if isinstance(ticket, dict):
                row = normalize_ticket(ticket, "v012")
                row.setdefault("runId", report.get("trackId"))
                tickets.append(row)
    compatible_dirs = []
    for run_dir in run_dirs:
        manifest = read_json(run_dir / "manifest.json", {}) or {}
        specs = manifest.get("tasks") or []
        if any(((row.get("effectiveSpec") or {}).get("output") or {}).get("contract") == "review-package/0.1.0" for row in specs):
            compatible_dirs.append(run_dir)
    if compatible_dirs:
        from benchmark import errors as error_extractor
        for run_dir in compatible_dirs:
            try:
                found = error_extractor.extract_run(str(run_dir))
            except Exception:
                continue
            for row in found:
                row["runId"] = (read_json(run_dir / "run.json", {}) or {}).get("runId") or run_dir.name
                tickets.append(normalize_ticket(row, "v012"))
    # Defensive exact-ticket deduplication; pattern grouping happens separately.
    unique = {}
    for index, ticket in enumerate(tickets):
        key = ticket.get("ticketId") or (ticket.get("_origin"), ticket.get("runId"), ticket.get("taskId"), ticket.get("subcategory"), json.dumps(ticket.get("evidence"), sort_keys=True, default=str), index)
        unique[str(key)] = ticket
    return list(unique.values())


def root_cause_rows(tickets: list[dict]) -> tuple[list[dict], dict]:
    groups = {}
    for ticket in tickets:
        target = (ticket.get("suggestedTarget") or {}).get("path")
        key = (ticket.get("_origin"), ticket.get("category"), ticket.get("subcategory"), target)
        group = groups.setdefault(key, {
            "schemaVersion": "chemex-v012-root-cause/1.0.0", "origin": ticket.get("_origin"),
            "category": ticket.get("category"), "uniqueErrorPattern": ticket.get("subcategory"),
            "suspectedRootCause": ticket.get("suspectedCause"), "suggestedTarget": ticket.get("suggestedTarget"),
            "rootCauseStatus": "suspected_not_independently_proven", "rawErrorTickets": 0,
            "affectedSamples": set(), "affectedRuns": set(), "ticketIds": [], "evidence": [],
            "fixedRootCause": False, "recoveredAccuracy": None, "generalizationGain": None, "regressionDamage": None,
        })
        group["rawErrorTickets"] += 1
        if ticket.get("taskId") or ticket.get("paperId"):
            group["affectedSamples"].add(ticket.get("taskId") or ticket.get("paperId"))
        if ticket.get("runId"):
            group["affectedRuns"].add(ticket.get("runId"))
        if ticket.get("ticketId"):
            group["ticketIds"].append(ticket["ticketId"])
        if len(group["evidence"]) < 8:
            group["evidence"].append({"runId": ticket.get("runId"), "taskId": ticket.get("taskId"), "summary": ticket.get("summary"), "evidence": ticket.get("evidence")})
    rows = []
    for key, group in groups.items():
        group["rootCauseId"] = "RC-" + hashlib.sha256("\x1f".join(str(v) for v in key).encode("utf-8")).hexdigest()[:12]
        group["affectedSamples"] = sorted(group["affectedSamples"])
        group["affectedRuns"] = sorted(group["affectedRuns"])
        group["affectedSampleCount"] = len(group["affectedSamples"])
        group["affectedRunCount"] = len(group["affectedRuns"])
        group["ticketIds"] = group["ticketIds"][:100]
        rows.append(group)
    rows.sort(key=lambda row: (row["origin"], -row["rawErrorTickets"], row["rootCauseId"]))
    summary = {
        "rawErrorTickets": len(tickets),
        "uniqueErrorPatterns": len({(row["origin"], row["category"], row["uniqueErrorPattern"]) for row in rows}),
        "suspectedRootCauseGroups": len(rows),
        "fixedRootCauses": sum(1 for row in rows if row["fixedRootCause"]),
        "affectedSamples": len({(t.get("_origin"), t.get("taskId") or t.get("paperId")) for t in tickets if t.get("taskId") or t.get("paperId")}),
        "note": "Root-cause groups are deterministic suspected-cause clusters, not claims of independently proven fixes; recovered/generalization/regression stay null without paired evidence.",
    }
    return rows, summary


def capability_matrix(reports: list[dict]) -> dict:
    rows = []
    for report in reports:
        for cap in report.get("capabilities") or []:
            rows.append({
                "trackId": report.get("trackId"), "capabilityId": cap.get("capabilityId"), "status": cap.get("status"),
                "metrics": cap.get("metrics") or {}, "evidenceRefs": cap.get("evidenceRefs") or [],
                "note": cap.get("note"), "source": report["_path"],
            })
    covered = {row["capabilityId"] for row in rows if row["status"] in ("measured", "partial")}
    return {
        "schemaVersion": SCHEMA, "generatedAt": utc_now(), "generatedBy": "benchmark/report_v012.py",
        "capabilities": rows,
        "coreCoverage": [{"capabilityId": name, "status": "reported" if name in covered else "open_no_track_measurement"} for name in CORE_CAPABILITIES],
        "warning": "Statuses are track-reported measurements with evidence refs; absence is OPEN, never zero accuracy.",
    }


def resource_report(ledger: list[dict], reports: list[dict]) -> dict:
    groups = {}
    for row in ledger:
        key = (row.get("runId"), row.get("configId"))
        group = groups.setdefault(key, {"runId": key[0], "configId": key[1], "tasks": 0, "modelCalls": 0, "cumulativeTaskSeconds": 0.0, "timedTasks": 0, "promptTokens": 0, "completionTokens": 0, "totalTokens": 0, "tokenReportingTasks": 0, "failedTasks": 0})
        group["tasks"] += 1
        attempts = row.get("attempts")
        if isinstance(attempts, (int, float)):
            group["modelCalls"] += int(attempts)
        seconds = row.get("wallTimeSeconds")
        if isinstance(seconds, (int, float)):
            group["cumulativeTaskSeconds"] += float(seconds)
            group["timedTasks"] += 1
        usage = row.get("usage") or {}
        if isinstance(usage.get("totalTokens"), (int, float)):
            group["tokenReportingTasks"] += 1
            for source, target in (("promptTokens", "promptTokens"), ("completionTokens", "completionTokens"), ("totalTokens", "totalTokens")):
                value = usage.get(source)
                if isinstance(value, (int, float)):
                    group[target] += int(value)
        if row.get("status") not in ("ok", "completed", "success"):
            group["failedTasks"] += 1
    run_rows = sorted(groups.values(), key=lambda row: str(row["runId"]))
    return {
        "schemaVersion": SCHEMA, "generatedAt": utc_now(), "generatedBy": "benchmark/report_v012.py",
        "scope": "Shared-Harness ledger rows plus unaggregated track-reported resource usage; custom local-model runs may appear only in trackReported.",
        "runs": run_rows,
        "totals": {
            "runs": len(run_rows), "tasks": sum(row["tasks"] for row in run_rows), "modelCalls": sum(row["modelCalls"] for row in run_rows),
            "cumulativeTaskSeconds": sum(row["cumulativeTaskSeconds"] for row in run_rows),
            "promptTokens": sum(row["promptTokens"] for row in run_rows), "completionTokens": sum(row["completionTokens"] for row in run_rows),
            "totalTokens": sum(row["totalTokens"] for row in run_rows), "tokenReportingTasks": sum(row["tokenReportingTasks"] for row in run_rows),
        },
        "trackReported": [{"trackId": report.get("trackId"), "resourceUsage": report.get("resourceUsage"), "source": report["_path"]} for report in reports if report.get("resourceUsage")],
        "pricing": None, "pricingNote": "No currency cost is inferred without provider input/output/cache prices.",
    }


def skill_evolution() -> dict:
    fragments = []
    for path in sorted(REPORT_ROOT.glob("*/SKILL_EVOLUTION_FRAGMENT.json")):
        fragments.append({"path": rel(path), "content": read_json(path)})
    baseline_path = REPO_ROOT / "REGRESSION_REPORT.json"
    return {
        "schemaVersion": SCHEMA, "generatedAt": utc_now(), "generatedBy": "benchmark/report_v012.py",
        "v011Baseline": {"path": rel(baseline_path), "sha256": sha256_file(baseline_path) if baseline_path.is_file() else None},
        "v012Fragments": fragments,
        "status": "measured" if fragments else "open_no_v012_skill_revision_or_paired_reevaluation",
        "policy": "A Skill edit or a generated script is not evolution until paired dev re-evaluation, independent generalization, regression, and reuse efficiency are measured.",
    }


def independent_audit() -> tuple[str, dict]:
    audit_dir = REPORT_ROOT / "independent-audit"
    candidates = [audit_dir / "FINAL_AUDIT.md", audit_dir / "INDEPENDENT_AUDIT.md", audit_dir / "INITIAL_AUDIT.md"]
    source = next((path for path in candidates if path.is_file()), None)
    if source is None:
        text = "# ChemEx V0.1.2 — Independent Audit\n\n**OPEN:** no independent audit artefact was available when this file was generated. This is not an audit pass.\n"
        return text, {"status": "open", "source": None}
    text = source.read_text(encoding="utf-8")
    header = f"<!-- Copied verbatim from {rel(source)}; sha256={sha256_file(source)}. -->\n"
    status = "preliminary" if source.name == "INITIAL_AUDIT.md" else "reported"
    return header + text, {"status": status, "source": rel(source), "sha256": sha256_file(source)}


def headline_lines(reports: list[dict]) -> list[str]:
    """Computed headline sentences; every number is read from a track report, none is authored."""
    lines: list[str] = []
    for report in reports:
        track = report.get("trackId")
        target = report.get("target") or {}
        if report.get("summaryMetrics"):
            metrics = ", ".join(f"{key}={fmt(value)}" for key, value in sorted(report["summaryMetrics"].items()))
            lines.append(f"- **{track}** ({report.get('status')}): {metrics} on {target.get('scoredSamples')} scored of "
                         f"{target.get('completedSamples')} completed ({target.get('unit')}).")
        elif track == "T1":
            for run in sorted(report.get("runs") or [], key=lambda row: (row.get("tier") or "", row.get("arm") or "")):
                cond = run.get("condition") or {}
                lines.append(f"- **T1 {run.get('arm')} / {run.get('tier')}**: condition accuracy {fmt(cond.get('value'))} "
                             f"({cond.get('matched')}/{cond.get('total')}), yield {fmt((run.get('yield') or {}).get('value'))}, "
                             f"raw contract {run.get('contractValidRaw')}/{run.get('taskCount')} on {run.get('scoredTasks')} scored docs.")
            for pair in report.get("pairedComparisons") or []:
                delta = pair.get("pairedConditionDelta") or {}
                ci = delta.get("ci95")
                if ci:
                    lines.append(f"  - paired {pair.get('from')}→{pair.get('to')} ({pair.get('tier')}): "
                                 f"Δcondition {fmt(delta.get('pointDelta'))} 95% CI [{fmt(ci[0])}, {fmt(ci[1])}] over {delta.get('samples')} docs.")
        else:
            lines.append(f"- **{track}** ({report.get('status')}): {target.get('completedSamples')} completed, "
                         f"{target.get('scoredSamples')} scored of target {target.get('requestedSamples')} ({target.get('unit')}).")
    return lines


def main_report(reports: list[dict], inventory: dict, capabilities: dict, ablation: dict, resources: dict, error_summary: dict, ledger_count: int, audit_meta: dict) -> str:
    freeze = read_json(FREEZE_PATH, {}) or {}
    lines = [
        "# ChemEx V0.1.2 — Full Capability Benchmark", "",
        f"Generated **{utc_now()}** by `benchmark/report_v012.py` from track fragments and run artefacts. Numbers are not hand-entered.", "",
        "> Synthetic fixtures are excluded. RxnMiner Silver is machine-extracted consistency/stress data, never human Gold. A missing measurement is OPEN/BLOCKED, not zero and not success.", "",
        "## 1. Track coverage", "",
    ]
    rows = []
    for track_id, target in (freeze.get("tracks") or {}).items():
        matching = [row for row in reports if row.get("trackId") == track_id]
        if not matching:
            rows.append([track_id, target.get("targetSamples"), 0, 0, "OPEN", "no track report", target.get("owner")])
            continue
        for report in matching:
            actual = report.get("target") or {}
            rows.append([track_id, actual.get("requestedSamples", target.get("targetSamples")), actual.get("completedSamples"), actual.get("scoredSamples"), report.get("status"), report["_path"], target.get("owner")])
    lines += [md_table(["Track", "Target", "Completed", "Scored", "Status", "Evidence", "Owner"], rows), "", "## 2. Headline measurements (computed from track reports)", ""]
    lines += headline_lines(reports)
    lines += ["", "## 3. Real model/configured baseline runs", ""]
    run_rows = []
    for cell in ablation["cells"]:
        metrics = cell.get("metrics") or {}
        preferred = [f"{key}={fmt(metrics[key])}" for key in ("conditionAccuracy", "yieldAccuracy", "connectivityAccuracy", "stereoAwareExactMatch", "strictReactionF1", "validJsonRate") if metrics.get(key) is not None]
        run_rows.append([cell.get("trackId"), cell.get("arm"), cell.get("runId"), cell.get("tasksAttempted"), cell.get("tasksCompleted"), cell.get("tasksScored"), cell.get("status"), "; ".join(preferred) or "see scores artefact", cell.get("runPath")])
    lines += [md_table(["Track", "Arm", "Run", "Attempted", "Completed", "Scored", "Status", "Metrics", "Artefacts"], run_rows), "", "## 4. Paired ablations", ""]
    pair_rows = [[row["trackId"], f"{row['from']}→{row['to']}", row["fromRunId"], row["toRunId"], row["sameModel"], json.dumps(row["deltas"], ensure_ascii=False)] for row in ablation["pairedDeltas"]]
    lines += [md_table(["Track", "Pair", "Run A", "Run B", "Same model metadata", "Metric deltas (B−A)"], pair_rows), "", f"Arms without measured V0.1.2 runs: **{', '.join(ablation['armsWithoutMeasuredRuns']) or 'none'}**. A config-only or prompt-only cell is not a completed ablation.", "", "## 5. Capability matrix", ""]
    cap_rows = [[row["trackId"], row["capabilityId"], row["status"], json.dumps(row["metrics"], ensure_ascii=False), ", ".join(row["evidenceRefs"])] for row in capabilities["capabilities"]]
    lines += [md_table(["Track", "Capability", "Status", "Metrics", "Evidence"], cap_rows), "", "## 6. Datasets and reference confidence", ""]
    dataset_rows = [[row["datasetId"], row.get("trackId"), row.get("access") if not isinstance(row.get("access"), dict) else row["access"].get("status"), row.get("referenceConfidence"), row.get("sampleCount", row.get("samples")), row.get("evidenceRef")] for row in inventory["datasets"]]
    lines += [md_table(["Dataset", "Track", "Access", "Reference", "Samples", "Evidence"], dataset_rows), "", "## 7. Error patterns and root causes", "", md_table(["Statistic", "Value"], [[key, value] for key, value in error_summary.items() if key != "note"]), "", error_summary["note"], "", "## 8. Resources", ""]
    totals = resources["totals"]
    lines += [md_table(["Runs", "Ledger tasks", "Model calls/attempts", "Cumulative task seconds", "Total reported tokens", "Tasks with token usage"], [[totals["runs"], totals["tasks"], totals["modelCalls"], totals["cumulativeTaskSeconds"], totals["totalTokens"], totals["tokenReportingTasks"]]]), "", f"RUN_LEDGER.jsonl contains **{ledger_count}** task rows. Currency cost is not inferred without provider prices; custom local-model resource facts remain in track reports.", "", "## 9. Independent audit and acceptance", "", f"Independent audit status: **{audit_meta['status']}**; source: `{audit_meta.get('source')}`. See `INDEPENDENT_AUDIT.md`.", "", "V0.1.2 is complete only for Track rows that meet the frozen target with auditable scores. Partial/low/negative results remain valid measurements; smoke tests, unit tests, configs and design documents never substitute for real capability runs.", "", "## 10. Reproduction", "", "```powershell", "python benchmark/report_v012.py", "python -m pytest tests/regression -q", "```", "", "The run directories and raw external datasets are local-only under `.gitignore`; paths and SHA-256 values in the ledger/inventory bind every aggregate to its evidence."]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    reports = track_reports()
    run_dirs = run_directories(reports)
    ledger = harness_ledger(run_dirs)
    existing_keys = {(row.get("runId"), row.get("taskId")) for row in ledger}
    for row in fragment_ledgers(reports):
        key = (row.get("runId"), row.get("taskId") or row.get("sampleId") or row.get("imageId"))
        if key not in existing_keys:
            ledger.append(row)
            existing_keys.add(key)
    DELIVERABLE_ROOT.mkdir(parents=True, exist_ok=True)
    write_jsonl(DELIVERABLE_ROOT / "RUN_LEDGER.jsonl", ledger)
    inventory = dataset_inventory(reports)
    save_json(DELIVERABLE_ROOT / "DATASET_INVENTORY.json", inventory)
    capabilities = capability_matrix(reports)
    save_json(DELIVERABLE_ROOT / "CAPABILITY_MATRIX.json", capabilities)
    ablation = ablation_report(reports)
    save_json(DELIVERABLE_ROOT / "ABLATION_REPORT.json", ablation)
    tickets = collect_tickets(reports, run_dirs)
    causes, error_summary = root_cause_rows(tickets)
    write_jsonl(DELIVERABLE_ROOT / "ERROR_ROOT_CAUSES.jsonl", causes)
    save_json(REPORT_ROOT / "shared" / "error-root-cause-summary.json", error_summary)
    save_json(DELIVERABLE_ROOT / "SKILL_EVOLUTION_REPORT.json", skill_evolution())
    resources = resource_report(ledger, reports)
    save_json(DELIVERABLE_ROOT / "RESOURCE_USAGE_REPORT.json", resources)
    audit_text, audit_meta = independent_audit()
    (DELIVERABLE_ROOT / "INDEPENDENT_AUDIT.md").write_text(audit_text, encoding="utf-8", newline="\n")
    report = main_report(reports, inventory, capabilities, ablation, resources, error_summary, len(ledger), audit_meta)
    (DELIVERABLE_ROOT / "BENCHMARK_V012_REPORT.md").write_text(report, encoding="utf-8", newline="\n")
    deliverables = ["BENCHMARK_V012_REPORT.md", "DATASET_INVENTORY.json", "RUN_LEDGER.jsonl", "CAPABILITY_MATRIX.json", "ABLATION_REPORT.json", "ERROR_ROOT_CAUSES.jsonl", "SKILL_EVOLUTION_REPORT.json", "RESOURCE_USAGE_REPORT.json", "INDEPENDENT_AUDIT.md"]
    manifest = {"schemaVersion": SCHEMA, "generatedAt": utc_now(), "files": [{"path": name, "sha256": sha256_file(DELIVERABLE_ROOT / name), "bytes": (DELIVERABLE_ROOT / name).stat().st_size} for name in deliverables], "trackReports": [{"trackId": row.get("trackId"), "path": row["_path"], "sha256": sha256_file(resolve(row["_path"]))} for row in reports]}
    save_json(REPORT_ROOT / "deliverable-manifest.json", manifest)
    print(json.dumps({"tracks": len(reports), "runDirectories": len(run_dirs), "ledgerRows": len(ledger), "datasets": len(inventory["datasets"]), "errorTickets": error_summary["rawErrorTickets"], "deliverables": deliverables}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
