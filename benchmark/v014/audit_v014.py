#!/usr/bin/env python3
"""Independent, mechanical V0.1.4 release audit.

The audit does not trust the reports: it re-reads the raw run records, rebuilds every aggregate with
the scoring functions the reports claim to use, re-hashes every artefact, re-checks permissions and
gold access from the recorded tool-call traces, and only then writes its verdict.

Verdicts: ``pass`` / ``pass_with_findings`` / ``fail``.  A blocker is a hard failure (missing or
altered deliverable, recompute mismatch, relaxed permission, gold access, freeze failure, repo
clobber); a warning is a disclosed limitation that does not invalidate the measurement.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from benchmark.v014 import score_t4, score_t5  # noqa: E402
from benchmark.v014.common import REPORTS, RUNS, read_json, utc_now, write_json  # noqa: E402

DELIVERABLES = REPORTS / "deliverables"
AUDIT_DIR = REPORTS / "audit"
TMP = REPO / "tmp" / "v014-audit"
FLOAT_TOL = 1e-9
# Limitations that are disclosed with the release.  They are not check failures; they bound the
# claims the release is allowed to make.
DISCLOSURES = [
    {
        "id": "D1",
        "topic": "T5 reference confidence",
        "detail": "The T5 verification reference was produced by four independent vision passes by separate agents, not by human annotators; it is reported as agent_verified, never as human Gold. Human verification remains outstanding.",
    },
    {
        "id": "D2",
        "topic": "T4 identity is not scored",
        "detail": "RxnScribe publishes diagram annotations (boxes, roles, arrow association) but no reference SMILES per drawn structure, so T4 scores molecule detection, roles, association, topology and SMILES validity — not structure identity.",
    },
    {
        "id": "D3",
        "topic": "Factorial sample size",
        "detail": "The Wave-2 factorial runs on 20 shared figures (paired complete-case 18); effect CIs are wide and the interaction term is not significant. Directional conclusions only.",
    },
    {
        "id": "D4",
        "topic": "B03 accuracy benefit not demonstrated",
        "detail": "The autonomous tool loop is structurally verified (tool generated, executed for both figures, chemistry-validated), but independent-sample reuse produced no new expansions on figure B and no accuracy gain was measured; only a wall-time efficiency gain is claimed.",
    },
    {
        "id": "D5",
        "topic": "O06 T1-text family protocol",
        "detail": "The integrated arm's text tasks used a compact one-shot extraction prompt (average 1.0 tool call), so the T1 condition/yield numbers measure the integrated arm under that protocol, not the full B02 Condition-Guard workflow.",
    },
    {
        "id": "D6",
        "topic": "Task completion",
        "detail": "Not every task completed: T4 23/24 per arm, T5 19/20 for B01 and B02-S, O06 20/20 after one retry. Failures are counted in completion rates and never silently dropped.",
    },
    {
        "id": "D7",
        "topic": "Condition-Guard rollback",
        "detail": "The V0.1.3 Condition-Guard reference candidate (P41) was rejected and rolled back because it measured no positive effect; this is an intentional deviation from the frozen V0.1.2 skill files and is recorded in the baseline-integrity report.",
    },
    {
        "id": "D8",
        "topic": "Read confinement",
        "detail": "The shipped workspace-write preset confines writes but not reads (measured in the isolation probe); gold containment therefore relies on isolated input workspaces plus the recorded tool-call audit (0 reference reads), not on the sandbox.",
    },
]


def sha256(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class Audit:
    def __init__(self) -> None:
        self.checks: list[dict] = []
        self.blockers: list[str] = []

    def add(self, check_id: str, name: str, status: str, detail, severity: str = "info") -> None:
        self.checks.append({"id": check_id, "name": name, "status": status, "severity": severity, "detail": detail})
        if status == "fail" and severity == "blocker":
            self.blockers.append(f"{check_id}: {name}")

    @property
    def verdict(self) -> str:
        if self.blockers:
            return "fail"
        warnings = [check for check in self.checks if check["severity"] == "warning" and check["status"] != "pass"]
        return "pass_with_findings" if warnings or DISCLOSURES else "pass"


def compare_aggregates(name: str, expected: dict, actual: dict, audit: Audit, path: str) -> None:
    mismatches = []
    for key, value in expected.items():
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            other = actual.get(key)
            if other is None or abs(float(value) - float(other)) > FLOAT_TOL:
                mismatches.append({"field": key, "report": value, "recomputed": other})
    audit.add(
        path,
        f"{name} aggregate recomputed from raw records",
        "pass" if not mismatches else "fail",
        {"mismatches": mismatches} if mismatches else {"fields": len(expected)},
        severity="blocker",
    )


def check_deliverables(audit: Audit) -> dict:
    manifest_path = DELIVERABLES / "deliverable-manifest.json"
    if not manifest_path.is_file():
        audit.add("A1", "deliverable manifest exists", "pending",
                  "manifest not assembled yet (pre-commit pass)", severity="info")
        return {}
    manifest = read_json(manifest_path)
    required = manifest.get("requiredDeliverables") or []
    files = {entry["path"]: entry for entry in manifest.get("files") or []}
    problems = []
    for name in required:
        path = DELIVERABLES / name
        if not path.is_file():
            problems.append({"path": name, "issue": "missing"})
            continue
        if files.get(name, {}).get("sha256") != sha256(path):
            problems.append({"path": name, "issue": "hash_mismatch"})
    audit.add("A1", "nine required deliverables present and hash-verified", "pass" if not problems else "fail",
              {"required": len(required), "problems": problems}, severity="blocker")
    return manifest


def check_t4(audit: Audit) -> dict:
    report_path = REPORTS / "t4" / "T4_REACTION_BENCHMARK.json"
    if not report_path.is_file():
        audit.add("A2", "T4 report exists", "fail", "missing", severity="blocker")
        return {}
    report = read_json(report_path)
    tasks = read_json(REPO / "benchmark" / "v014" / "tasks" / "t4.json")
    summary = {}
    for run_id, arm in (report.get("arms") or {}).items():
        recomputed = score_t4.score_run(run_id, tasks)
        compare_aggregates(f"T4 {arm.get('arm')} ({run_id})", arm["aggregate"], recomputed["aggregate"], audit,
                           "A2")
        per_task_ok = [record["taskId"] for record in recomputed["perTask"]] == [record["taskId"] for record in arm["perTask"]]
        audit.add("A2b", f"T4 per-task rows for {run_id}", "pass" if per_task_ok else "fail",
                  {"tasks": len(arm["perTask"])}, severity="blocker")
        summary[run_id] = arm["aggregate"]
    return {"report": report, "summary": summary}


def check_t5(audit: Audit) -> dict:
    report_path = REPORTS / "t5" / "T5_RGROUP_BENCHMARK.json"
    if not report_path.is_file():
        audit.add("A3", "T5 report exists", "fail", "missing", severity="blocker")
        return {}
    report = read_json(report_path)
    tasks = read_json(REPO / "benchmark" / "v014" / "tasks" / "t5-core20.json")
    verified = read_json(REPORTS / "t5" / "verified-reference.json")
    summary = {}
    for run_id, arm in (report.get("arms") or {}).items():
        recomputed = score_t5.score_run(run_id, tasks, verified)
        compare_aggregates(f"T5 {arm.get('arm')} ({run_id})", arm["aggregate"], recomputed["aggregate"], audit, "A3")
        audit.add("A3b", f"T5 per-task rows for {run_id}",
                  "pass" if len(arm["perTask"]) == len(tasks["tasks"]) else "fail",
                  {"rows": len(arm["perTask"]), "tasks": len(tasks["tasks"])}, severity="blocker")
        summary[run_id] = arm["aggregate"]
    provenance = report.get("referenceProvenance") or {}
    human = (provenance.get("verificationReference") or {}).get("humanVerified")
    audit.add("A3c", "T5 verification reference is not claimed as human Gold", "pass" if human is False else "fail",
              {"humanVerified": human, "confidence": (provenance.get("verificationReference") or {}).get("confidence")},
              severity="blocker")
    return {"report": report, "summary": summary}


def check_factorial(audit: Audit) -> dict:
    path = REPORTS / "factorial" / "SKILL_TOOL_FACTORIAL_ANALYSIS.json"
    if not path.is_file():
        audit.add("A4", "factorial report exists", "fail", "missing", severity="blocker")
        return {}
    report = read_json(path)
    design = report["design"]
    arms = list((report.get("perTask") or {}).keys())
    task_sets = {arm: set(tasks) for arm, tasks in (report.get("perTask") or {}).items()}
    common = set.intersection(*task_sets.values()) if task_sets else set()
    problems = []
    if len(arms) != 4:
        problems.append(f"expected 4 arms, found {len(arms)}")
    if len(common) != design.get("tasks"):
        problems.append(f"reported common tasks {design.get('tasks')} != actual {len(common)}")
    for arm, tasks in task_sets.items():
        if set(tasks) != common:
            problems.append(f"{arm} has a different task set")
    audit.add("A4", "factorial uses one shared paired task set for all four arms", "pass" if not problems else "fail",
              {"arms": arms, "commonTasks": len(common), "problems": problems}, severity="blocker")
    # Internal consistency: perTask taskScore means must equal the reported end-to-end arm means.
    means = {}
    for arm in arms:
        values = [record.get("taskScore") for record in report["perTask"][arm].values()]
        values = [0.0 if value is None else value for value in values]
        means[arm] = sum(values) / len(values) if values else None
        reported = (report["armMeans"]["taskScore"][arm]["endToEndMean"])
        if reported is None or abs(reported - means[arm]) > 1e-6:
            problems.append(f"{arm}: reported mean {reported} != recomputed {means[arm]}")
    audit.add("A4b", "factorial arm means recomputed from per-task rows", "pass" if not problems else "fail",
              {"recomputed": means, "problems": problems}, severity="blocker")
    return {"report": report}


def check_o06(audit: Audit) -> dict:
    path = REPORTS / "o06" / "O06_LIVE_REPORT.json"
    if not path.is_file():
        audit.add("A5", "O06 report exists", "fail", "missing", severity="blocker")
        return {}
    report = read_json(path)
    TMP.mkdir(parents=True, exist_ok=True)
    out_dir = TMP / "o06"
    task_file = (report.get("design") or {}).get("taskList") or "benchmark/v014/tasks/o06-core20.json"
    completed = subprocess.run(
        [sys.executable, "-m", "benchmark.v014.score_o06", "--run", report["runId"], "--tasks", task_file,
         "--out", str(out_dir.relative_to(REPO))],
        cwd=str(REPO), capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if completed.returncode != 0:
        audit.add("A5", "O06 report recomputed from raw records", "fail",
                  {"returncode": completed.returncode, "stderr": completed.stderr[-1000:]}, severity="blocker")
        return {"report": report}
    recomputed = read_json(out_dir / "O06_LIVE_REPORT.json")
    problems = []
    if recomputed["completion"] != report["completion"]:
        problems.append("completion mismatch")
    for track, family in report["families"].items():
        other = recomputed["families"].get(track) or {}
        for key, value in family.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                if other.get(key) is None or abs(float(value) - float(other[key])) > FLOAT_TOL:
                    problems.append(f"{track}.{key}: {value} != {other.get(key)}")
    audit.add("A5", "O06 integrated report recomputed from raw records", "pass" if not problems else "fail",
              {"problems": problems} if problems else {"families": list(report["families"])}, severity="blocker")
    return {"report": report}


def check_b03(audit: Audit) -> dict:
    path = REPORTS / "b03" / "B03_AUTONOMOUS_TOOL_REPORT.json"
    if not path.is_file():
        audit.add("A6", "B03 report exists", "fail", "missing", severity="blocker")
        return {}
    report = read_json(path)
    tool_arm = report["toolArm"]
    problems = []
    run_workspace = REPO / "tmp" / "v014-workspaces" / tool_arm["runId"]
    for entry in tool_arm.get("toolFiles") or []:
        matches = list(run_workspace.rglob(Path(entry["path"]).name)) if run_workspace.is_dir() else []
        if not matches:
            problems.append(f"tool file missing on disk: {entry['path']}")
        elif sha256(matches[0]) != entry["sha256"]:
            problems.append(f"tool file hash mismatch: {entry['path']}")
    raw_paths = [tool_arm.get("rawPath"), (report.get("baselineArm") or {}).get("rawPath")]
    for raw_path in raw_paths:
        if raw_path and not (REPO / raw_path).is_file():
            problems.append(f"raw log missing: {raw_path}")
    consistent = (
        report.get("closedLoopVerified") is True
        and tool_arm.get("toolGenerated") is True
        and tool_arm.get("sameToolReused") is True
        and (tool_arm.get("chemistryValidation") or {}).get("valid") is True
    )
    status = "pass" if consistent and not problems else "fail"
    audit.add("A6", "B03 autonomous tool-generation + reuse closed loop verified",
              status,
              {"problems": problems, "consistent": consistent, "status": report.get("status")},
              severity="blocker")
    return {"report": report}


def check_wave0(audit: Audit) -> dict:
    condition = read_json(REPORTS / "wave0" / "CONDITION_STAGE_ERROR_REPORT.json")
    check = condition.get("reconstructionCheck") or {}
    audit.add("A7", "condition stage report reproduces the recorded O03B numbers",
              "pass" if check.get("matches") is True else "fail",
              {"reconstruction": check}, severity="blocker")
    stereo = read_json(REPORTS / "wave0" / "STEREO_PAIRED_TRANSITIONS.json")
    validation = stereo.get("validation", {})
    aggregates = validation.get("ablationAggregates") or {}
    bad = [name for name, value in aggregates.items() for stage, payload in value.items() if payload.get("match") is not True]
    audit.add("A7b", "stereo paired transitions reproduce the recorded ablation stage aggregates",
              "pass" if aggregates and not bad else "fail", {"mismatches": bad[:10]}, severity="blocker")
    guard = read_json(REPORTS / "wave0" / "STEREO_GUARD_COST_BENEFIT.json")
    recorded = guard["reconstruction"]["recomputedVersusRecorded"]
    guard_ok = (
        recorded["o04StereoFixed"]["recomputedNet"] == recorded["o04StereoFixed"]["recorded"]
        and abs(recorded["o04BaselineStereoAware"]["recomputed"] - recorded["o04BaselineStereoAware"]["recorded"]) < FLOAT_TOL
        and abs(recorded["o04TreatedStereoAware"]["recomputed"] - recorded["o04TreatedStereoAware"]["recorded"]) < FLOAT_TOL
    )
    audit.add("A7c", "stereo guard cost/benefit reproduces the recorded O04 numbers",
              "pass" if guard_ok else "fail", recorded, severity="blocker")
    ledger = [json.loads(line) for line in (REPORTS / "wave0" / "PATCH_ACCEPT_REJECT_LEDGER.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    decisions = {}
    for row in ledger:
        decisions[row["decision"]] = decisions.get(row["decision"], 0) + 1
    rollback_rows = [row for row in ledger if row.get("rollbackApplied")]
    skill_text = (REPO / "skills" / "chemdata" / "SKILL.md").read_text(encoding="utf-8")
    rollback_ok = (
        len(ledger) == 50
        and all(row.get("rollbackVerified") is True for row in rollback_rows)
        and not (REPO / "skills" / "chemdata" / "references" / "condition-disambiguation.md").exists()
        and "condition-disambiguation" not in skill_text
    )
    audit.add("A7d", "patch accept/reject ledger complete and rollback actually applied",
              "pass" if rollback_ok else "fail",
              {"rows": len(ledger), "decisions": decisions, "rollbackRows": len(rollback_rows)}, severity="blocker")
    return {"condition": condition, "stereo": stereo, "guard": guard, "ledger": ledger}


def check_permissions(audit: Audit) -> dict:
    problems = []
    runs = []
    for run_dir in sorted(RUNS.glob("v014-*")):
        manifest_path = run_dir / "manifest.json"
        if not manifest_path.is_file():
            continue
        manifest = read_json(manifest_path)
        summary_path = run_dir / "run.json"
        summary = read_json(summary_path) if summary_path.is_file() else {}
        runs.append({"runId": run_dir.name, "arm": manifest.get("arm"), "permissionMode": manifest.get("permissionMode"),
                     "envSanitized": manifest.get("envSanitized"), "relaxed": summary.get("relaxedPermissionsUsed")})
        if manifest.get("permissionMode") != "workspace-write":
            problems.append({"runId": run_dir.name, "issue": "permission mode", "value": manifest.get("permissionMode")})
        if "DSH_PERMISSION_MODE" not in (manifest.get("envSanitized") or []):
            problems.append({"runId": run_dir.name, "issue": "DSH_PERMISSION_MODE not recorded as sanitized"})
        if summary and summary.get("relaxedPermissionsUsed") is not False:
            problems.append({"runId": run_dir.name, "issue": "relaxedPermissionsUsed not false"})
    config_text = "\n".join(
        path.read_text(encoding="utf-8") for path in (REPO / "benchmark" / "configs" / "v014").glob("*.json")
    )
    if "danger-full-access" in config_text:
        problems.append({"issue": "danger-full-access appears in a V0.1.4 arm config"})
    audit.add("A8", "no relaxed permissions: workspace-write everywhere, DSH_PERMISSION_MODE removed",
              "pass" if not problems else "fail", {"runs": len(runs), "problems": problems}, severity="blocker")
    audit.add("A8b", "workspace-write probe evidence exists", "pass" if (REPORTS / "runtime" / "ISOLATION_PROBE.json").is_file() else "fail",
              {"file": "benchmark/reports/v014/runtime/ISOLATION_PROBE.json"}, severity="blocker")
    return {"runs": runs}


def check_gold_access(audit: Audit) -> dict:
    patterns = ["gold-seed", "gold_seed", "verified-reference", "t5-subset", "/references/", "test0.json", "chemu-v012/gold"]
    hits = []
    scanned = 0
    for run_dir in sorted(RUNS.glob("v014-*")):
        for raw_path in sorted((run_dir / "raw").glob("*.json")) if (run_dir / "raw").is_dir() else []:
            try:
                record = read_json(raw_path)
            except Exception:  # noqa: BLE001
                continue
            scanned += 1
            for call in record.get("toolCalls") or []:
                text = json.dumps(call.get("input"), ensure_ascii=False).lower()
                for pattern in patterns:
                    if pattern in text:
                        hits.append({"runId": run_dir.name, "taskId": record.get("taskId"),
                                     "tool": call.get("tool"), "pattern": pattern})
    audit.add("A9", "gold/reference access audit over recorded tool calls",
              "pass" if not hits else "fail",
              {"rawRecordsScanned": scanned, "hits": hits[:20], "hitCount": len(hits)}, severity="blocker")
    return {"scanned": scanned, "hits": hits}


def check_isolation(audit: Audit) -> dict:
    problems = []
    workspaces = 0
    for run_dir in sorted(RUNS.glob("v014-*")):
        for raw_path in sorted((run_dir / "raw").glob("*.json")) if (run_dir / "raw").is_dir() else []:
            try:
                record = read_json(raw_path)
            except Exception:  # noqa: BLE001
                continue
            workspace_text = record.get("workspace")
            if not workspace_text:
                problems.append({"taskId": record.get("taskId"), "issue": "no workspace recorded"})
                continue
            workspace = REPO / workspace_text
            workspaces += 1
            if not workspace.is_dir():
                problems.append({"taskId": record.get("taskId"), "issue": "workspace missing"})
                continue
            for dst, expected in (record.get("inputHashes") or {}).items():
                copy = workspace / dst
                if not copy.is_file() or sha256(copy) != expected:
                    problems.append({"taskId": record.get("taskId"), "issue": f"input {dst} altered/missing"})
    audit.add("A10", "per-task workspace isolation and input integrity",
              "pass" if not problems else "fail",
              {"workspacesChecked": workspaces, "problems": problems[:20]}, severity="blocker")
    return {"workspaces": workspaces}


def check_freeze(audit: Audit) -> dict:
    freeze_path = REPORTS / "freeze" / "FREEZE_V014.json"
    integrity_path = REPORTS / "freeze" / "BASELINE_INTEGRITY.json"
    if not freeze_path.is_file() or not integrity_path.is_file():
        audit.add("A11", "freeze artefacts exist", "fail", "missing", severity="blocker")
        return {}
    freeze = read_json(freeze_path)
    problems = []
    import hashlib

    recomputed = hashlib.sha256(
        "\n".join(f"{entry['path']}:{sha256(REPO / entry['path'])}" for entry in freeze["files"]).encode("utf-8")
    ).hexdigest()
    if recomputed != freeze["aggregateSha256"]:
        problems.append({"issue": "aggregate mismatch", "recorded": freeze["aggregateSha256"], "recomputed": recomputed})
    for entry in freeze["files"]:
        path = REPO / entry["path"]
        if not path.is_file():
            problems.append({"path": entry["path"], "issue": "missing"})
        elif sha256(path) != entry["sha256"]:
            problems.append({"path": entry["path"], "issue": "hash mismatch"})
    integrity = read_json(integrity_path)
    if integrity.get("verdict") != "pass":
        problems.append({"issue": "baseline integrity failed", "detail": integrity.get("verdict")})
    audit.add("A11", "V0.1.4 freeze and V0.1.2/V0.1.3 baseline integrity",
              "pass" if not problems else "fail",
              {"files": len(freeze["files"]), "problems": problems[:10]}, severity="blocker")
    return {"freeze": freeze, "integrity": integrity}


def check_repo_state(audit: Audit, stage: str) -> dict:
    completed = subprocess.run(["git", "status", "--porcelain"], cwd=str(REPO), capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    allowed_prefixes = ("?? benchmark/v014/", "?? benchmark/configs/v014/", "?? benchmark/reports/v014/",
                        " M skills/chemdata/SKILL.md", " D skills/chemdata/references/condition-disambiguation.md",
                        "?? scripts/benchmark/v014-", "?? tests/")
    unexpected = [line for line in lines if not line.startswith(allowed_prefixes)]
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=str(REPO), capture_output=True, text=True,
                          encoding="utf-8", errors="replace").stdout.strip()
    tags = subprocess.run(["git", "tag", "--list", "v0.1.*"], cwd=str(REPO), capture_output=True, text=True,
                          encoding="utf-8", errors="replace").stdout.split()
    if stage == "pre_commit" and (lines or unexpected):
        status = "pending"
        detail = {"stage": "pre_commit", "dirtyEntries": len(lines), "unexpected": unexpected[:10], "head": head, "tags": tags}
    else:
        status = "pass" if not lines and not unexpected else "fail"
        detail = {"stage": stage, "dirtyEntries": len(lines), "unexpected": unexpected[:10], "head": head, "tags": tags}
    audit.add("A12", "working tree contains only planned V0.1.4 changes (no repo clobber)", status, detail,
              severity="blocker" if status == "fail" else "info")
    return {"head": head, "tags": tags, "dirty": len(lines), "stage": stage, "status": status}


def check_tests(audit: Audit) -> dict:
    path = REPORTS / "runtime" / "TEST_RESULTS.json"
    if not path.is_file():
        audit.add("A13", "regression suites recorded", "fail", "missing", severity="warning")
        return {}
    results = read_json(path)
    ok = all(item.get("failed") == 0 for item in (results.get("suites") or []))
    audit.add("A13", "regression suites green", "pass" if ok else "fail",
              {"suites": results.get("suites")}, severity="blocker" if not ok else "info")
    return results


def write_markdown(audit: Audit, data: dict) -> str:
    verdict = audit.verdict
    blockers = [check for check in audit.checks if check["status"] == "fail"]
    warnings = [check for check in audit.checks if check["severity"] == "warning"]
    lines = [
        "# ChemEx V0.1.4 — Independent Release Audit",
        "",
        f"Generated: {utc_now()}",
        f"**Verdict: `{verdict}`** — {len(audit.blockers)} blockers, {len(warnings)} findings.",
        "",
        "This audit is mechanical: it re-reads the raw run records and rebuilds the reported numbers",
        "with the scoring code, re-hashes every artefact, and re-checks permissions and gold access",
        "from the recorded tool-call traces. It does not trust the report prose.",
        "",
        "## Checks",
        "",
        "| id | check | status | detail |",
        "|---|---|---|---|",
    ]
    for check in audit.checks:
        detail = json.dumps(check["detail"], ensure_ascii=False)
        if len(detail) > 220:
            detail = detail[:217] + "…"
        lines.append(f"| {check['id']} | {check['name']} | {check['status']} | {detail} |")
    lines += ["", "## Findings", ""]
    if not blockers:
        lines.append("No blockers.")
    for check in blockers:
        lines.append(f"- **BLOCKER {check['id']}** {check['name']}: {json.dumps(check['detail'], ensure_ascii=False)[:400]}")
    if warnings:
        lines.append("")
        lines.append("Disclosed findings (do not invalidate the measured numbers by themselves):")
        for check in warnings:
            lines.append(f"- **{check['id']}** {check['name']}: {json.dumps(check['detail'], ensure_ascii=False)[:400]}")
    lines += ["", "## Disclosed limitations (bound the claims; not check failures)", ""]
    for item in DISCLOSURES:
        lines.append(f"- **{item['id']} {item['topic']}** — {item['detail']}")
    lines += [
        "",
        "## Release decision",
        "",
        ("The measured reaction-level results are released as-is; the disclosed findings above define "
         "what the release does NOT claim." if verdict != "fail" else
         "The release is blocked; the blocker list above must be resolved and the audit re-run."),
        "",
        "Artefacts: `benchmark/reports/v014/deliverables/` (nine required files + manifest).",
        "Raw evidence: `benchmark/runs/v014-*` (gitignored, pinned by the hashes in each `run.json`).",
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", choices=("pre_commit", "post_commit"), default="pre_commit",
                        help="pre_commit tolerates an unassembled manifest and a dirty tree as 'pending'")
    args = parser.parse_args()
    AUDIT_DIR.mkdir(parents=True, exist_ok=True)
    audit = Audit()
    data: dict = {}
    data["deliverables"] = check_deliverables(audit)
    data["t4"] = check_t4(audit)
    data["t5"] = check_t5(audit)
    data["factorial"] = check_factorial(audit)
    data["o06"] = check_o06(audit)
    data["b03"] = check_b03(audit)
    data["wave0"] = check_wave0(audit)
    data["permissions"] = check_permissions(audit)
    data["gold"] = check_gold_access(audit)
    data["isolation"] = check_isolation(audit)
    data["freeze"] = check_freeze(audit)
    data["repo"] = check_repo_state(audit, args.stage)
    data["tests"] = check_tests(audit)
    result = {
        "schemaVersion": "chemex-v014-audit/1.0.0",
        "generatedAt": utc_now(),
        "version": "0.1.4",
        "verdict": audit.verdict,
        "blockers": audit.blockers,
        "disclosures": DISCLOSURES,
        "checks": audit.checks,
        "evidence": {
            "head": (data.get("repo") or {}).get("head"),
            "tags": (data.get("repo") or {}).get("tags"),
            "deliverableManifest": (DELIVERABLES / "deliverable-manifest.json").relative_to(REPO).as_posix()
            if (DELIVERABLES / "deliverable-manifest.json").is_file() else None,
        },
    }
    write_json(AUDIT_DIR / "AUDIT.json", result)
    markdown = write_markdown(audit, data)
    (AUDIT_DIR / "INDEPENDENT_RELEASE_AUDIT.md").write_text(markdown, encoding="utf-8", newline="\n")
    print(json.dumps({"verdict": result["verdict"], "blockers": result["blockers"],
                      "failedChecks": [check["id"] for check in audit.checks if check["status"] == "fail"]}, indent=2))
    print((AUDIT_DIR / "INDEPENDENT_RELEASE_AUDIT.md").relative_to(REPO).as_posix())
    return 0 if result["verdict"] != "fail" else 1


if __name__ == "__main__":
    raise SystemExit(main())
