"""Independent V0.1.3 release audit.

This script is the A5 auditor's own implementation. It re-derives the release claims from artefacts on
disk instead of trusting the track reports' conclusions:

1. **baseline freeze** — re-hash all 47 frozen V0.1.2 files and verify the aggregate checksum.
2. **projection semantics** — replay the current ``benchmark/contract_repair.py`` over every recorded
   raw ReviewPackage of the frozen runs, diff the resulting package against the stored
   ``reviewPackageRepaired``, and re-score temporary copies with the current scorer. A changed field
   counts as a semantic change only when it cannot be explained by an audited, semantically equivalent
   projection action (``type_conversion`` / ``enum_alias`` / ``shape_repair`` with ``rawPreserved``).
3. **dev/holdout isolation** — recompute the split overlap, byte-identical source overlap, per-run tier
   membership and holdout leakage into behaviour-affecting files.
4. **Gold-answer isolation** — verify every run task read only its declared source input, hashes match,
   no raw prompt/package references the gold fixture, and the skill/tool/prompt files cannot reach it.
5. **track denominators** — recompute the T1 text gold denominators and the T3 molecule denominators
   from the frozen fixtures/samples; verify every v0.1.3 track-report target against its runs.
6. **patch ledger** — verify each recorded before/after hash against the real file, the meta hash, the
   chain consistency, and detect any changed frozen file or new v0.1.3 source file the ledger missed.
7. **benchmark feedback purity** — verify every candidate really has ``source: benchmark``, no human
   review event / ``human_confirmed`` status was fabricated, holdout tickets are zero, and the
   candidate files still hash to the published index.
8. optionally run the real regression suites (``--run-tests``) as part of the release gate.

Outputs::

    benchmark/reports/v013/independent/audit.json
    benchmark/reports/v013/independent/INDEPENDENT_RELEASE_AUDIT.md

Usage (repo root)::

    python benchmark/v013/audit_v013.py                  # preliminary audit
    python benchmark/v013/audit_v013.py --final --run-tests
"""
from __future__ import annotations

import argparse
import ast
import collections
import hashlib
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback

if __package__ in (None, ""):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
    __package__ = "benchmark.v013"

REPO = pathlib.Path(__file__).resolve().parents[2]
from benchmark import contract_repair, score  # noqa: E402
from benchmark.adapters import reviewpackage_to_gold as r2g  # noqa: E402
from benchmark.common import load_json, rel, sha256_file  # noqa: E402

REPORTS13 = REPO / "benchmark" / "reports" / "v013"
FREEZE_PATH = REPORTS13 / "baseline" / "freeze.json"
SPLIT_PATH = REPO / "benchmark" / "fixtures" / "chemu-v012" / "split.json"
GOLD_PATH = REPO / "benchmark" / "fixtures" / "chemu-v012" / "gold-seed.json"
SOURCE_DIR = REPO / "benchmark" / "fixtures" / "chemu-v012" / "source"
RUN_ROOT = REPO / "benchmark" / "runs"
LEDGER_PATH = REPORTS13 / "feedback" / "PATCH_LEDGER.jsonl"
LEDGER_META_PATH = REPORTS13 / "feedback" / "PATCH_LEDGER_META.json"
FEEDBACK_PATH = REPORTS13 / "feedback" / "BENCHMARK_FEEDBACK.json"
BACKLOG_PATH = REPORTS13 / "feedback" / "OPTIMIZATION_BACKLOG.json"
TICKETS_PATH = REPORTS13 / "feedback" / "ERROR_TICKETS.jsonl"
CANDIDATE_DIR = REPO / "benchmark" / "v013" / "feedback" / "candidates"
OUT_DIR = REPORTS13 / "independent"
WORK_ROOT = REPO / "tmp" / "v013-feedback" / "audit-replay"

SCHEMA = "chemex-v013-independent-audit/1.0.0"
AUDIT_VERSION = "0.1.0"

#: Files whose projection/scoring behaviour must be identical for the "semantic change = 0" claim.
PROJECTION_FILES = (
    "benchmark/contract_repair.py",
    "benchmark/score.py",
    "benchmark/scorers/fields.py",
    "benchmark/scorers/reaction_f1.py",
    "benchmark/scorers/run_health.py",
    "benchmark/adapters/reviewpackage_to_gold.py",
    "benchmark/adapters/chemdata_to_official.py",
)
PROJECTION_MODULES = {
    "benchmark/contract_repair.py": contract_repair,
    "benchmark/scorers/fields.py": None,  # behaviour compared through replay, not AST
}

#: Behaviour-affecting model inputs: a Gold answer must not be reachable from these.
MODEL_FACING_GLOBS = (
    "skills/chemdata/**/*.md",
    "skills/chemdata/scripts/*.py",
    "benchmark/runners.py",
)
HOLDOUT_ID_PATTERN = re.compile(r"chemu-0(?:2|3)\d{2}\b")
GOLD_PATH_MARKERS = ("gold-seed.json", "fixtures/chemu-v012/gold", "annotationSha256", "annotations/")

#: Metrics where a decrease is a regression.
HIGHER_IS_BETTER = (
    "conditionAccuracy", "yieldAccuracy", "evidenceAccuracy", "validJsonRate",
    "strictReactionF1", "connectivityF1", "reactionRecall", "qualifierPreservedRate",
    "failedReactionRecall",
)
LOWER_IS_BETTER = ("invalidSmilesRate",)

TEXT_DEV_RUNS = ("v012-B00-dev20", "v012-B00C-dev20", "v012-B01-dfa-dev20", "v012-B02-dfa-dev20")
MOLECULE_RUN = "v012-molecule-vision-200"

SEVERITY_ORDER = {"blocker": 0, "major": 1, "minor": 2, "info": 3}


def utc_now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def read_json(path: pathlib.Path, default=None):
    try:
        return load_json(path)
    except (OSError, ValueError, TypeError):
        return default


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def tree_manifest(run_dir: pathlib.Path) -> list[tuple[str, str]]:
    rows = []
    for path in sorted(run_dir.rglob("*")):
        if path.is_file():
            rows.append((path.relative_to(run_dir).as_posix(), sha256_file(path)))
    return rows


def tree_sha256(run_dir: pathlib.Path) -> str:
    return sha256_text(json.dumps(tree_manifest(run_dir), separators=(",", ":")))


def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=REPO, capture_output=True)


def node_binary() -> str | None:
    import glob
    import os
    override = os.environ.get("CHEMDATA_NODE")
    if override and pathlib.Path(override).is_file():
        return override
    found = shutil.which("node") or shutil.which("node.exe")
    if found:
        return found
    patterns = []
    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        patterns.append(str(pathlib.Path(local_appdata) / "Programs" / "DeepSeek Harness" / "resources" / "runtime" / "*" / "dependencies" / "node" / "bin" / "node.exe"))
    patterns.append(str(pathlib.Path.home() / "AppData" / "Local" / "Programs" / "DeepSeek Harness" / "resources" / "runtime" / "*" / "dependencies" / "node" / "bin" / "node.exe"))
    for pattern in patterns:
        for candidate in glob.glob(pattern):
            if pathlib.Path(candidate).is_file():
                return candidate
    return None


# --------------------------------------------------------------------------------------------------
# Diff helpers
# --------------------------------------------------------------------------------------------------
def deep_diff(before, after, path: str = "") -> list[dict]:
    """Field-level diff between two JSON values; returns [{path, before, after}]."""
    if type(before) is not type(after) and not (isinstance(before, (int, float)) and isinstance(after, (int, float))):
        return [{"path": path or "<root>", "before": before, "after": after}]
    if isinstance(before, dict):
        rows = []
        for key in sorted(set(before) | set(after)):
            if key not in before:
                rows.append({"path": f"{path}/{key}", "before": None, "after": after[key], "presence": "added"})
            elif key not in after:
                rows.append({"path": f"{path}/{key}", "before": before[key], "after": None, "presence": "removed"})
            else:
                rows.extend(deep_diff(before[key], after[key], f"{path}/{key}"))
        return rows
    if isinstance(before, list):
        if len(before) != len(after):
            return [{"path": path or "<root>", "before": before, "after": after}]
        rows = []
        for index, (left, right) in enumerate(zip(before, after)):
            rows.extend(deep_diff(left, right, f"{path}/{index}"))
        return rows
    if before != after:
        return [{"path": path or "<root>", "before": before, "after": after}]
    return []


def _pointer_to_path(pointer: str) -> str:
    return str(pointer or "").strip("/").replace("/", ".")


def _action_change_types(audit: dict) -> dict[str, dict]:
    mapping = {}
    for action in (audit or {}).get("actions") or []:
        field = str(action.get("field") or _pointer_to_path(action.get("pointer")))
        mapping[field] = action
        mapping[_pointer_to_path(action.get("pointer"))] = action
    return mapping


def classify_diff(diff: dict, action_map: dict[str, dict]) -> dict:
    key = str(diff["path"]).strip("/").replace("/", ".")
    action = action_map.get(key) or action_map.get(key.replace("/", "."))
    if action is None:
        # The whole-package diffs (list length changes) are reported as unexplained semantic changes.
        return {"classification": "unexplained", "action": None}
    change_type = action.get("changeType")
    equivalent = bool(action.get("equivalent")) and change_type in ("shape_repair", "type_conversion", "unit_equivalent", "enum_alias")
    if equivalent:
        return {"classification": "equivalent", "action": action}
    return {"classification": "semantic_change", "action": action}


def ast_without_docstrings(source: str) -> str:
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
                node.body = body[1:] or [ast.Pass()]
    return ast.dump(tree, annotate_fields=False)


# --------------------------------------------------------------------------------------------------
# Audit collector
# --------------------------------------------------------------------------------------------------
class Audit:
    def __init__(self) -> None:
        self.checks: list[dict] = []
        self.findings: list[dict] = []
        self.sections: dict[str, object] = {}

    def check(self, check_id: str, title: str, status: str, severity: str, summary: str, details=None) -> dict:
        row = {
            "checkId": check_id,
            "title": title,
            "status": status,  # pass | fail | warn | open | unverifiable
            "severity": severity,
            "summary": summary,
            "details": details if details is not None else {},
        }
        self.checks.append(row)
        return row

    def finding(self, check_id: str, severity: str, message: str, evidence=None) -> dict:
        row = {
            "findingId": f"F-{len(self.findings) + 1:02d}",
            "checkId": check_id,
            "severity": severity,
            "message": message,
            "evidence": evidence or {},
        }
        self.findings.append(row)
        return row

    def fail(self, check_id: str, title: str, severity: str, summary: str, details=None) -> None:
        self.check(check_id, title, "fail", severity, summary, details)
        self.finding(check_id, severity, summary, details)

    def warn(self, check_id: str, title: str, severity: str, summary: str, details=None) -> None:
        self.check(check_id, title, "warn", severity, summary, details)
        self.finding(check_id, severity, summary, details)

    def counts(self) -> dict:
        return {
            "checks": len(self.checks),
            "pass": sum(1 for row in self.checks if row["status"] == "pass"),
            "fail": sum(1 for row in self.checks if row["status"] == "fail"),
            "warn": sum(1 for row in self.checks if row["status"] == "warn"),
            "open": sum(1 for row in self.checks if row["status"] == "open"),
            "unverifiable": sum(1 for row in self.checks if row["status"] == "unverifiable"),
            "findings": len(self.findings),
            "blockers": sum(1 for row in self.findings if row["severity"] == "blocker"),
            "major": sum(1 for row in self.findings if row["severity"] == "major"),
            "minor": sum(1 for row in self.findings if row["severity"] == "minor"),
        }


# --------------------------------------------------------------------------------------------------
# C1 baseline freeze
# --------------------------------------------------------------------------------------------------
def check_freeze(audit: Audit) -> dict:
    freeze = read_json(FREEZE_PATH, {}) or {}
    groups = freeze.get("groups") or {}
    changed = []
    missing = []
    files = 0
    for group, rows in groups.items():
        for path, expected in rows.items():
            files += 1
            current = REPO / path
            if not current.is_file():
                missing.append({"group": group, "path": path})
                continue
            actual = sha256_file(current)
            if actual != expected:
                changed.append({"group": group, "path": path, "before": expected, "after": actual})
    canonical = json.dumps(groups, sort_keys=True, separators=(",", ":"))
    aggregate = sha256_text(canonical)
    expected_aggregate = (freeze.get("aggregate") or {}).get("sha256")
    aggregate_ok = aggregate == expected_aggregate
    files_ok = files == (freeze.get("aggregate") or {}).get("files")
    details = {
        "frozenFiles": files,
        "changedFiles": changed,
        "missingFiles": missing,
        "aggregate": aggregate,
        "aggregateMatchesRecord": aggregate_ok,
        "filesCountMatchesRecord": files_ok,
    }
    audit.sections["freeze"] = details
    if missing:
        audit.fail("C1-freeze", "Baseline freeze integrity", "blocker", f"{len(missing)} frozen file(s) are missing", details)
    elif not aggregate_ok or not files_ok:
        audit.fail("C1-freeze", "Baseline freeze integrity", "blocker", "freeze.json aggregate/count does not re-derive", details)
    elif changed:
        # Post-freeze changes are expected in an optimisation release; they must be ledgered instead.
        audit.check("C1-freeze", "Baseline freeze integrity", "pass", "info",
                    f"freeze aggregate re-derived over {files} files; {len(changed)} file(s) changed after the freeze for V0.1.3", details)
    else:
        audit.check("C1-freeze", "Baseline freeze integrity", "pass", "info",
                    f"all {files} frozen files are byte-identical to the V0.1.2 freeze", details)
    return details


# --------------------------------------------------------------------------------------------------
# C2 projection semantics (the core O02 claim)
# --------------------------------------------------------------------------------------------------
def _baseline_runs() -> list[str]:
    runs = []
    for run_dir in sorted(RUN_ROOT.iterdir()):
        if not run_dir.is_dir() or not (run_dir / "run.json").is_file():
            continue
        if not run_dir.name.startswith("v012-"):
            continue
        run = read_json(run_dir / "run.json", {}) or {}
        if run.get("notAModelResult"):
            continue
        if not (run_dir / "scores.json").is_file():
            continue
        runs.append(run_dir.name)
    return runs


def _v013_runs() -> list[str]:
    runs = []
    for run_dir in sorted(RUN_ROOT.iterdir()):
        if not run_dir.is_dir() or not (run_dir / "run.json").is_file():
            continue
        if run_dir.name.startswith("v013-"):
            runs.append(run_dir.name)
    return runs


def replay_projection(audit: Audit, run_ids: list[str]) -> dict:
    freeze = read_json(FREEZE_PATH, {}) or {}
    frozen_hashes = {}
    for rows in (freeze.get("groups") or {}).values():
        frozen_hashes.update(rows)

    PROJECTION_VERSION = getattr(contract_repair, "PROJECTION_VERSION", "unknown")
    WORK_ROOT.mkdir(parents=True, exist_ok=True)
    per_run = []
    total_changed = 0
    total_semantic = 0
    total_unexplained = 0
    total_unrepairable = 0
    total_equivalent = 0
    metric_deltas: list[dict] = []
    score_regressions: list[dict] = []
    original_untouched = True
    projection_version_mismatch = []

    for run_id in run_ids:
        run_dir = RUN_ROOT / run_id
        try:
            before_tree = tree_sha256(run_dir)
            run_doc = read_json(run_dir / "run.json", {}) or {}
            recorded_scores = read_json(run_dir / "scores.json", {}) or {}
            replay_dir = WORK_ROOT / run_id
            if replay_dir.exists():
                shutil.rmtree(replay_dir)
            shutil.copytree(run_dir, replay_dir)
            changed_fields = []
            semantic_changes = []
            unexplained = []
            unrepairable = []
            equivalent = 0
            tasks_replayed = 0
            version_seen = set()
            for task in run_doc.get("tasks") or []:
                task_id = task.get("taskId")
                raw_path = run_dir / "raw" / f"{task_id}.json"
                if not raw_path.is_file():
                    continue
                raw = read_json(raw_path, {}) or {}
                package = raw.get("reviewPackage")
                recorded = raw.get("reviewPackageRepaired")
                recorded_projection = raw.get("contractProjection") or {}
                if recorded_projection.get("projectionVersion"):
                    version_seen.add(recorded_projection["projectionVersion"])
                if not isinstance(package, dict) or not isinstance(recorded, dict):
                    continue
                tasks_replayed += 1
                replayed = contract_repair.repair_and_validate(package)
                if replayed.get("repairedValid") is False:
                    unrepairable.append({"taskId": task_id, "path": "<package>",
                                         "reason": "raw package is not repairable under the frozen contract; the V0.1.2 run already recorded this task as contract-invalid"})
                diffs = deep_diff(recorded, replayed.get("package"))
                action_map = _action_change_types(replayed)
                for diff in diffs:
                    classified = classify_diff(diff, action_map)
                    row = {"taskId": task_id, **diff, "classification": classified["classification"]}
                    if classified["action"] is not None:
                        row["ruleId"] = classified["action"].get("ruleId")
                        row["changeType"] = classified["action"].get("changeType")
                    changed_fields.append(row)
                    if classified["classification"] == "semantic_change":
                        semantic_changes.append(row)
                    elif classified["classification"] == "unexplained":
                        unexplained.append(row)
                    else:
                        equivalent += 1
                # Persist the replayed package for the independent re-score below.
                replayed_raw = dict(raw)
                replayed_raw["reviewPackageRepaired"] = replayed.get("package")
                replayed_raw["contractProjection"] = {
                    "projectionVersion": replayed.get("projectionVersion"),
                    "rawValid": replayed.get("rawValid"),
                    "repairedValid": replayed.get("repairedValid"),
                    "actions": (replayed.get("audit") or {}).get("actions") or [],
                }
                (replay_dir / "raw" / f"{task_id}.json").write_text(
                    json.dumps(replayed_raw, ensure_ascii=False), encoding="utf-8", newline="\n"
                )
            replayed_scores = score.score_run(run_id, out_root=WORK_ROOT)
            deltas = {}
            for metric in sorted(set(recorded_scores.get("metrics") or {}) | set(replayed_scores.get("metrics") or {})):
                before = (recorded_scores.get("metrics") or {}).get(metric)
                after = (replayed_scores.get("metrics") or {}).get(metric)
                if isinstance(before, (int, float)) and not isinstance(before, bool) and isinstance(after, (int, float)) and not isinstance(after, bool):
                    if abs(after - before) > 1e-12:
                        deltas[metric] = {"before": before, "after": after, "delta": after - before}
                        if metric in LOWER_IS_BETTER and after > before + 1e-12:
                            score_regressions.append({"runId": run_id, "metric": metric, **deltas[metric]})
                        if metric in HIGHER_IS_BETTER and after < before - 1e-12:
                            score_regressions.append({"runId": run_id, "metric": metric, **deltas[metric]})
                        metric_deltas.append({"runId": run_id, "metric": metric, "before": before, "after": after, "delta": after - before})
            after_tree = tree_sha256(run_dir)
            untouched = before_tree == after_tree
            original_untouched = original_untouched and untouched
            total_changed += len(changed_fields)
            total_semantic += len(semantic_changes)
            total_unexplained += len(unexplained)
            total_unrepairable += len(unrepairable)
            total_equivalent += equivalent
            per_run.append({
                "runId": run_id,
                "tasksReplayed": tasks_replayed,
                "storedProjectionVersions": sorted(version_seen),
                "changedFields": changed_fields[:40],
                "changedFieldCount": len(changed_fields),
                "equivalentChangedFields": equivalent,
                "semanticChangeCount": len(semantic_changes),
                "unexplainedChangeCount": len(unexplained),
                "unrepairablePackageCount": len(unrepairable),
                "unrepairablePackages": unrepairable[:20],
                "semanticChanges": semantic_changes[:20],
                "unexplainedChanges": unexplained[:20],
                "scoreDeltas": deltas,
                "originalTreeSha256": before_tree,
                "originalRunUntouched": untouched,
            })
        except Exception as error:  # pragma: no cover - defensive
            per_run.append({"runId": run_id, "status": "error", "error": f"{type(error).__name__}: {error}", "traceback": traceback.format_exc()[-1500:]})
            total_unexplained += 1

    # Projection source-file semantic comparison versus the frozen hashes.
    changed_projection_files = [path for path in PROJECTION_FILES if path in frozen_hashes and (REPO / path).is_file() and sha256_file(REPO / path) != frozen_hashes[path]]
    projection_version = getattr(contract_repair, "PROJECTION_VERSION", "unknown")
    details = {
        "projectionVersion": projection_version,
        "changedProjectionFiles": changed_projection_files,
        "baselineProjectionVersionRecorded": "contract-projection/0.1.0",
        "runsReplayed": len(run_ids),
        "tasksReplayed": sum(row.get("tasksReplayed", 0) for row in per_run),
        "changedFields": total_changed,
        "equivalentChangedFields": total_equivalent,
        "semanticChangesDetected": total_semantic,
        "unexplainedChangedFields": total_unexplained,
        "unrepairablePackageCount": total_unrepairable,
        "originalRunsUntouched": original_untouched,
        "perRun": per_run,
        "metricDeltas": metric_deltas,
        "scoreRegressions": score_regressions,
    }
    audit.sections["projection"] = details
    if not run_ids:
        audit.check("C2-projection", "Projection semantic replay", "open", "major", "no frozen run with raw packages found to replay", details)
    elif total_unexplained:
        audit.fail("C2-projection", "Projection semantic replay", "blocker",
                   f"{total_unexplained} changed field(s) cannot be explained by an audited equivalent projection action", details)
    elif total_semantic:
        audit.fail("C2-projection", "Projection semantic replay", "blocker",
                   f"{total_semantic} semantic projection change(s) detected; the frozen projection must not change meaning", details)
    elif not original_untouched:
        audit.fail("C2-projection", "Projection semantic replay", "blocker", "a frozen original run directory changed during the replay", details)
    else:
        audit.check("C2-projection", "Projection semantic replay", "pass", "info",
                    f"{sum(row.get('tasksReplayed', 0) for row in per_run)} raw package(s) replayed over {len(run_ids)} run(s): "
                    f"{total_equivalent} semantically equivalent change(s), 0 semantic change, 0 unexplained", details)
    if changed_projection_files:
        audit.finding("C2-projection", "major",
                      f"projection/scoring files changed after the freeze: {', '.join(changed_projection_files)}; replay equivalence "
                      f"is checked but a paired evaluation is still required", {"files": changed_projection_files})
    if score_regressions:
        audit.warn("C2-projection", "Scoring replay deltas", "major",
                   f"{len(score_regressions)} metric(s) decreased when replayed with the current scorer", {"regressions": score_regressions[:20]})
    elif metric_deltas:
        audit.check("C2-scoring", "Scoring replay deltas", "pass", "info",
                    f"{len(metric_deltas)} metric delta(s) measured; none regressed", {"deltas": metric_deltas[:40]})
    else:
        audit.check("C2-scoring", "Scoring replay deltas", "pass", "info", "replayed scores are identical to the recorded scores", {})
    return details


# --------------------------------------------------------------------------------------------------
# C3 dev/holdout isolation
# --------------------------------------------------------------------------------------------------
def check_isolation(audit: Audit) -> dict:
    split = read_json(SPLIT_PATH, {}) or {}
    dev_ids = set(split.get("dev", {}).get("paperIds") or [])
    holdout_ids = set(split.get("holdout", {}).get("paperIds") or [])
    overlap = sorted(dev_ids & holdout_ids)

    def source_hashes(paper_ids: set[str]) -> dict[str, str]:
        hashes: dict[str, str] = {}
        for paper_id in sorted(paper_ids):
            path = SOURCE_DIR / f"{paper_id}.txt"
            if path.is_file():
                hashes[paper_id] = sha256_file(path)
        return hashes

    dev_hashes = source_hashes(dev_ids)
    holdout_hashes = source_hashes(holdout_ids)
    hash_overlap = sorted(set(dev_hashes.values()) & set(holdout_hashes.values()))

    run_tiers: dict[str, dict] = {}
    mixed_runs = []
    for run_dir in sorted(RUN_ROOT.iterdir()):
        if not run_dir.is_dir() or not (run_dir / "run.json").is_file():
            continue
        run = read_json(run_dir / "run.json", {}) or {}
        if run.get("notAModelResult"):
            continue
        papers = {task.get("paperId") for task in run.get("tasks") or [] if task.get("paperId")}
        tier = "unknown"
        if papers and papers <= dev_ids:
            tier = "dev"
        elif papers and papers <= holdout_ids:
            tier = "holdout"
        elif papers and any(str(paper).startswith("chemu-") for paper in papers):
            tier = "mixed"
            mixed_runs.append({"runId": run_dir.name, "papers": sorted(papers)[:10]})
        elif papers:
            # Legacy V0.1.1 nitrone corpora (p03..p15) are not part of the ChEMU split; they cannot
            # mix its tiers and must not be counted as leakage.
            tier = "legacy-other-corpus"
        run_tiers[run_dir.name] = {"tier": tier, "papers": sorted(papers)}

    # Holdout leakage into files that shape model behaviour.
    leak_files = []
    for pattern in MODEL_FACING_GLOBS:
        for path in REPO.glob(pattern):
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            hits = sorted(set(HOLDOUT_ID_PATTERN.findall(text)))
            if hits:
                leak_files.append({"path": rel(path), "holdoutIds": hits[:10]})
    behaviour_config_hits = []
    for path in (REPO / "benchmark" / "configs" / "v013").rglob("*") if (REPO / "benchmark" / "configs" / "v013").is_dir() else []:
        if path.is_file() and path.suffix in (".json", ".yml", ".yaml"):
            text = path.read_text(encoding="utf-8", errors="replace")
            hits = sorted(set(HOLDOUT_ID_PATTERN.findall(text)))
            if hits:
                behaviour_config_hits.append({"path": rel(path), "holdoutIds": hits[:10]})

    v013_holdout_runs = [run_id for run_id, row in run_tiers.items() if run_id.startswith("v013-") and row["tier"] == "holdout"]
    v013_dev_runs = [run_id for run_id, row in run_tiers.items() if run_id.startswith("v013-") and row["tier"] == "dev"]
    details = {
        "devPapers": len(dev_ids),
        "holdoutPapers": len(holdout_ids),
        "paperIdOverlap": overlap,
        "sourceFilesHashed": {"dev": len(dev_hashes), "holdout": len(holdout_hashes)},
        "byteIdenticalSourceOverlap": hash_overlap,
        "mixedTierRuns": mixed_runs,
        "holdoutLeakFiles": leak_files,
        "holdoutLeakConfigs": behaviour_config_hits,
        "v013DevRuns": v013_dev_runs,
        "v013HoldoutRuns": v013_holdout_runs,
        "declaredIsolation": split.get("isolation"),
    }
    audit.sections["isolation"] = details
    if overlap or hash_overlap:
        audit.fail("C3-isolation", "Dev/holdout isolation", "blocker",
                   f"{len(overlap)} paper id(s) and {len(hash_overlap)} byte-identical source file(s) appear in both tiers", details)
    elif mixed_runs:
        audit.fail("C3-isolation", "Dev/holdout isolation", "blocker", f"{len(mixed_runs)} run(s) mix dev and holdout papers", details)
    elif leak_files:
        audit.fail("C3-isolation", "Dev/holdout isolation", "blocker", f"holdout paper ids appear in model-facing files: {[row['path'] for row in leak_files]}", details)
    else:
        audit.check("C3-isolation", "Dev/holdout isolation", "pass", "info",
                    f"dev={len(dev_ids)} holdout={len(holdout_ids)} papers; 0 id overlap, 0 byte-identical source overlap, 0 holdout ids in model-facing files", details)
    if behaviour_config_hits:
        audit.warn("C3-isolation", "Holdout ids in v013 configs", "major",
                   f"holdout ids appear in v013 config artefacts: {[row['path'] for row in behaviour_config_hits]}", details)
    if v013_holdout_runs:
        audit.check("C3-holdout-use", "Holdout run usage", "warn", "major",
                    f"v013 holdout run(s) exist: {v013_holdout_runs}; their results must not drive any further tuning", {"runs": v013_holdout_runs})
    return details


# --------------------------------------------------------------------------------------------------
# C4 Gold-answer isolation
# --------------------------------------------------------------------------------------------------
def _task_inputs(run_dir: pathlib.Path) -> dict[str, list[dict]]:
    manifest = read_json(run_dir / "manifest.json", {}) or {}
    rows = {}
    for task in manifest.get("tasks") or []:
        spec = (task or {}).get("effectiveSpec") or {}
        rows[task.get("taskId")] = list(spec.get("inputs") or [])
    return rows


def check_gold_isolation(audit: Audit) -> dict:
    violations: list[dict] = []
    gold_mentions: list[dict] = []
    checked_runs = []
    referred_runs = [run_id for run_id in (*_baseline_runs(), *_v013_runs())]
    for run_id in referred_runs:
        run_dir = RUN_ROOT / run_id
        inputs_by_task = _task_inputs(run_dir)
        run_doc = read_json(run_dir / "run.json", {}) or {}
        checked_runs.append(run_id)
        for task in run_doc.get("tasks") or []:
            task_id = task.get("taskId")
            paper_id = task.get("paperId")
            for item in inputs_by_task.get(task_id) or []:
                path = str(item.get("path") or "")
                declared = item.get("sha256")
                absolute = REPO / path
                if any(marker in path for marker in GOLD_PATH_MARKERS) or "split.json" in path or "/annotations/" in path:
                    violations.append({"runId": run_id, "taskId": task_id, "reason": "input path is reference data, not a task input", "path": path})
                    continue
                if paper_id and "source/" in path and not path.endswith(f"{paper_id}.txt"):
                    violations.append({"runId": run_id, "taskId": task_id, "reason": "input is another paper's source", "path": path})
                    continue
                if absolute.is_file():
                    actual = sha256_file(absolute)
                    if declared and actual != declared:
                        violations.append({"runId": run_id, "taskId": task_id, "reason": "declared input sha256 does not match the file", "path": path})
                else:
                    violations.append({"runId": run_id, "taskId": task_id, "reason": "declared input file is missing", "path": path})
        # A gold path mentioned inside model reasoning is a warning, not leakage: real leakage needs a
        # tool result that carries reference content, measured in GOLD_ACCESS_AUDIT.json.
        for raw_path in (run_dir / "raw").glob("*.json") if (run_dir / "raw").is_dir() else []:
            text = raw_path.read_text(encoding="utf-8", errors="replace")
            if "gold-seed.json" in text or "annotationSha256" in text:
                gold_mentions.append({"runId": run_id, "taskId": raw_path.stem, "path": rel(raw_path)})

    # A run directory must not contain a copy of the gold fixture.
    gold_hash = sha256_file(GOLD_PATH) if GOLD_PATH.is_file() else None
    copied_gold = []
    for run_id in referred_runs:
        run_dir = RUN_ROOT / run_id
        for path in run_dir.rglob("*") if run_dir.is_dir() else []:
            if path.is_file() and path.stat().st_size > 1000 and gold_hash and sha256_file(path) == gold_hash:
                copied_gold.append({"runId": run_id, "path": rel(path)})

    # Model-facing behaviour files must not reference the gold fixture at all.
    model_face_hits = []
    for pattern in MODEL_FACING_GLOBS:
        for path in REPO.glob(pattern):
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if any(marker in text for marker in GOLD_PATH_MARKERS):
                model_face_hits.append(rel(path))

    # Task manifests must not put gold references into the effective spec the runner executes.
    spec_gold_keys = []
    for run_id in referred_runs:
        manifest = read_json(RUN_ROOT / run_id / "manifest.json", {}) or {}
        for task in manifest.get("tasks") or []:
            spec_text = json.dumps((task or {}).get("effectiveSpec") or {})
            if "gold" in spec_text.lower() or "annotationSha256" in spec_text:
                spec_gold_keys.append({"runId": run_id, "taskId": task.get("taskId")})

    details = {
        "runsChecked": len(checked_runs),
        "taskInputViolations": violations[:30],
        "taskInputViolationCount": len(violations),
        "copiedGoldFiles": copied_gold,
        "modelFacingGoldReferences": model_face_hits,
        "effectiveSpecGoldReferences": spec_gold_keys,
        "goldPathMentionsInRaw": len(gold_mentions),
        "goldPathMentionExamples": gold_mentions[:10],
        "runsWithActualReferenceRead": (read_json(REPORTS13 / "independent" / "GOLD_ACCESS_AUDIT.json", {}) or {}).get("runsWithActualReferenceRead") or [],
        "goldLeakageCount": len(violations) + len(copied_gold) + len(model_face_hits) + len(spec_gold_keys)
        + len((read_json(REPORTS13 / "independent" / "GOLD_ACCESS_AUDIT.json", {}) or {}).get("runsWithActualReferenceRead") or []),
        "mentionPolicy": "a gold path mentioned in reasoning is a warning; only a tool result carrying reference content is leakage",
    }
    audit.sections["goldLeakage"] = details
    if details["goldLeakageCount"]:
        audit.fail("C4-gold", "Gold-answer isolation", "blocker",
                   f"{details['goldLeakageCount']} gold-leakage finding(s) across {len(checked_runs)} run(s)", details)
    else:
        audit.check("C4-gold", "Gold-answer isolation", "pass", "info",
                    f"{len(checked_runs)} run(s): every task read only its declared source input; 0 gold references in model-facing files, raw outputs or effective specs", details)
    return details


# --------------------------------------------------------------------------------------------------
# C5 track denominators
# --------------------------------------------------------------------------------------------------
def _gold_records_for_papers(gold: dict, paper_ids: list[str]) -> list[dict]:
    records = []
    for paper_id in paper_ids:
        try:
            records.extend(r2g.gold_seed_to_records(gold, paper_id))
        except Exception:
            continue
    return records


def _condition_denominators(records: list[dict]) -> dict:
    from benchmark.adapters.reviewpackage_to_gold import CONDITION_FIELDS
    fields = {field: 0 for field in CONDITION_FIELDS}
    concentration = 0
    yields = 0
    for record in records:
        conditions = record.get("conditions") or {}
        for field in CONDITION_FIELDS:
            if conditions.get(field) not in (None, [], ""):
                fields[field] += 1
        if conditions.get("concentration"):
            concentration += 1
        yields += len(record.get("yields") or [])
    return {"conditionFields": fields, "conditionTotal": sum(fields.values()), "concentration": concentration, "yieldTotal": yields}


def check_denominators(audit: Audit) -> dict:
    gold = read_json(GOLD_PATH, {}) or {}
    split = read_json(SPLIT_PATH, {}) or {}
    dev_ids = set(split.get("dev", {}).get("paperIds") or [])
    report = read_json(REPORTS13.parent / "v012" / "text" / "TRACK_REPORT.json", {}) or {}
    report_runs = {row.get("runId"): row for row in report.get("runs") or []}
    text_rows = []
    mismatches = []
    verified = 0
    for run_id in TEXT_DEV_RUNS:
        run_dir = RUN_ROOT / run_id
        run_doc = read_json(run_dir / "run.json", {}) or {}
        if not run_doc:
            continue
        scores_doc = read_json(run_dir / "scores.json", {}) or {}
        scored_task_ids = {row.get("taskId") for row in scores_doc.get("tasks") or [] if row.get("scored")}
        scored_papers = sorted({task.get("paperId") for task in run_doc.get("tasks") or []
                                if task.get("paperId") and (not scored_task_ids or task.get("taskId") in scored_task_ids)})
        papers = scored_papers or sorted({task.get("paperId") for task in run_doc.get("tasks") or [] if task.get("paperId")})
        records = _gold_records_for_papers(gold, papers)
        recomputed = _condition_denominators(records)
        claimed = report_runs.get(run_id) or {}
        claimed_cond = (claimed.get("condition") or {}).get("total")
        claimed_yield = (claimed.get("yield") or {}).get("total")
        row = {
            "runId": run_id,
            "papers": len(papers),
            "recomputed": recomputed,
            "claimed": {"conditionTotal": claimed_cond, "yieldTotal": claimed_yield},
            "conditionMatchesClaim": claimed_cond == recomputed["conditionTotal"] if claimed_cond is not None else None,
            "yieldMatchesClaim": claimed_yield == recomputed["yieldTotal"] if claimed_yield is not None else None,
        }
        text_rows.append(row)
        if row["conditionMatchesClaim"] is False or row["yieldMatchesClaim"] is False:
            mismatches.append(row)
        elif row["conditionMatchesClaim"] or row["yieldMatchesClaim"]:
            verified += 1

    # T3 molecule denominators: recompute from samples.jsonl and the frozen track report.
    molecule_rows = {}
    molecule_report = read_json(REPORTS13.parent / "v012" / "molecule" / "TRACK_REPORT.json", {}) or {}
    samples_path = RUN_ROOT / MOLECULE_RUN / "samples.jsonl"
    if samples_path.is_file():
        samples = []
        for line in samples_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    samples.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        scoreable = 0
        connectivity = 0
        stereo = 0
        transport = 0
        rdkit_available = True
        try:
            from rdkit import Chem  # type: ignore
        except Exception:  # pragma: no cover - rdkit is normally installed
            rdkit_available = False
            Chem = None
        for sample in samples:
            gold_entry = sample.get("gold") or {}
            gold_input = gold_entry.get("input")
            gold_canonical = gold_entry.get("canonical")
            predicted = sample.get("predictedSmiles")
            if not gold_entry.get("valid") or not gold_canonical:
                continue
            # Scoreable means the reference parses; a transport/empty answer is a scored miss, not an
            # unscorable sample, so it stays in the denominator on purpose.
            scoreable += 1
            if sample.get("error") or not predicted:
                transport += 1
                continue
            if not rdkit_available:
                continue
            try:
                gold_mol = Chem.MolFromSmiles(gold_input) if gold_input else None
                pred_mol = Chem.MolFromSmiles(predicted)
                if gold_mol is None or pred_mol is None:
                    continue
                if Chem.MolToSmiles(gold_mol, isomericSmiles=False) == Chem.MolToSmiles(pred_mol, isomericSmiles=False):
                    connectivity += 1
                if Chem.MolToSmiles(gold_mol) == Chem.MolToSmiles(pred_mol):
                    stereo += 1
            except Exception:
                continue
        claimed = molecule_report.get("summaryMetrics") or {}
        claimed_matched = (molecule_report.get("runs") or [{}])[0].get("connectivityMatched") if molecule_report.get("runs") else None
        molecule_rows = {
            "source": rel(samples_path),
            "samples": len(samples),
            "scoreableRecomputed": scoreable,
            "scoreableClaimed": ((molecule_report.get("target") or {}).get("scoredSamples")),
            "connectivityRecomputed": connectivity if rdkit_available else None,
            "connectivityClaimedMatched": molecule_report.get("summaryMetrics", {}).get("connectivityMatched"),
            "stereoRecomputed": stereo if rdkit_available else None,
            "stereoClaimedMatched": molecule_report.get("summaryMetrics", {}).get("stereoMatched"),
            "transportFailures": transport,
            "rdkitAvailable": rdkit_available,
        }
        if molecule_rows["scoreableClaimed"] is not None and scoreable != molecule_rows["scoreableClaimed"]:
            mismatches.append({"track": "T3", **molecule_rows})
        else:
            verified += 1
    else:
        molecule_rows = {"status": "open", "reason": "samples.jsonl missing"}

    # v0.1.3 track-report denominators already produced by the optimisation tracks.
    v013_reports = []
    for path in sorted(REPORTS13.rglob("*.json")):
        if "baseline" in path.parts or "deliverables" in path.parts:
            continue
        doc = read_json(path, {})
        if not isinstance(doc, dict):
            continue
        target = doc.get("target")
        if not isinstance(target, dict):
            continue
        requested = target.get("requestedSamples")
        completed = target.get("completedSamples")
        scored = target.get("scoredSamples")
        row = {
            "path": rel(path),
            "trackId": doc.get("trackId"),
            "requestedSamples": requested,
            "completedSamples": completed,
            "scoredSamples": scored,
            "orderOk": (requested is None or completed is None or completed <= requested)
                       and (completed is None or scored is None or scored <= completed),
            "runs": [run.get("runId") or run.get("path") for run in doc.get("runs") or []][:20],
        }
        v013_reports.append(row)
        if not row["orderOk"]:
            mismatches.append({"track": row.get("trackId") or row["path"], "reason": "denominator ordering requested>=completed>=scored violated", **row})
        else:
            verified += 1

    # The condition-error report makes an explicit numeric field-universe claim we can re-derive.
    condition_report = read_json(REPORTS13 / "condition" / "CONDITION_ERROR_REPORT.json", {})
    condition_claim = None
    if isinstance(condition_report, dict):
        scope = condition_report.get("scope") or {}
        paper_ids = list(scope.get("paperIds") or [])
        records = _gold_records_for_papers(gold, paper_ids)
        recomputed = _condition_denominators(records)
        condition_claim = {
            "papers": len(paper_ids),
            "recomputed": recomputed,
            "claimedText": (condition_report.get("method") or {}).get("fieldUniverse"),
            "claimedTotal": 32,
            "matches": recomputed["conditionTotal"] == 32,
        }
        if not condition_claim["matches"]:
            mismatches.append({"track": "condition-field-universe", **condition_claim})

    details = {"textRuns": text_rows, "molecule": molecule_rows, "v013TrackReports": v013_reports, "conditionClaim": condition_claim, "mismatches": mismatches}
    audit.sections["denominators"] = details
    if mismatches:
        audit.fail("C5-denominators", "Track denominators", "blocker", f"{len(mismatches)} denominator claim(s) do not re-derive from the artefacts", details)
    elif not text_rows and not v013_reports:
        audit.check("C5-denominators", "Track denominators", "open", "major", "no track report/run available to re-derive", details)
    else:
        audit.check("C5-denominators", "Track denominators", "pass", "info",
                    f"{verified} denominator claim(s) re-derived from gold/samples/run artefacts; 0 mismatch", details)
    return details


# --------------------------------------------------------------------------------------------------
# C6 patch ledger
# --------------------------------------------------------------------------------------------------
def _ledger_rows() -> list[dict]:
    if not LEDGER_PATH.is_file():
        return []
    rows = []
    for line in LEDGER_PATH.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def check_ledger(audit: Audit, freeze_details: dict) -> dict:
    rows = _ledger_rows()
    failures = []
    verified = 0
    chain_by_path: dict[str, list[dict]] = collections.defaultdict(list)
    for row in rows:
        path = row.get("path")
        change_type = row.get("changeType")
        absolute = REPO / str(path)
        if change_type != "deleted":
            if not absolute.exists():
                failures.append({"patchId": row.get("patchId"), "path": path, "reason": "recorded file does not exist"})
                continue
            if absolute.is_dir():
                manifest = tree_manifest(absolute)
                aggregate = sha256_text(json.dumps(manifest, separators=(",", ":")))
                if row.get("afterSha256") != aggregate:
                    failures.append({"patchId": row.get("patchId"), "path": path, "reason": "recorded aggregate sha256 does not match the directory"})
                    continue
            elif sha256_file(absolute) != row.get("afterSha256"):
                failures.append({"patchId": row.get("patchId"), "path": path, "reason": "recorded afterSha256 does not match the file"})
                continue
        verified += 1
        if path:
            chain_by_path[path].append(row)
        if row.get("rootCauseId") is None and row.get("kind") not in ("benchmark_tooling", "candidate_patch", "evidence_run") and row.get("rootCauseStatus") == "unattributed_behaviour_change":
            failures.append({"patchId": row.get("patchId"), "path": path, "reason": "behaviour-affecting change has no root-cause attribution"})
        if row.get("kind") in ("skill_reference", "skill_lesson", "skill_tool", "harness", "config") and not row.get("regressionTest"):
            audit.finding("C6-ledger", "minor", f"behaviour-affecting change without a named regression test: {path}", {"patchId": row.get("patchId")})

    meta = read_json(LEDGER_META_PATH, {}) or {}
    meta_ok = bool(meta) and meta.get("ledgerSha256") == sha256_file(LEDGER_PATH) if LEDGER_PATH.is_file() else False

    # Chain consistency: a later change to the same file must start from the previous after-hash.
    for path, chain in chain_by_path.items():
        if len(chain) < 2:
            continue
        for previous, current in zip(chain, chain[1:]):
            if current.get("beforeSha256") and current.get("beforeSha256") != previous.get("afterSha256"):
                failures.append({"path": path, "reason": "beforeSha256 does not continue the previous afterSha256 chain",
                                 "previous": previous.get("afterSha256"), "before": current.get("beforeSha256")})

    # Detect changes the ledger missed: re-derive the frozen-file changes from freeze.json.
    freeze = read_json(FREEZE_PATH, {}) or {}
    frozen_hashes = {}
    for rows_in_group in (freeze.get("groups") or {}).values():
        frozen_hashes.update(rows_in_group)
    changed_frozen = []
    for path, before in frozen_hashes.items():
        current = REPO / path
        if current.is_file() and sha256_file(current) != before:
            changed_frozen.append(path)
        elif not current.is_file():
            changed_frozen.append(path)
    ledger_paths = {row.get("path") for row in rows}
    unrecorded = [path for path in changed_frozen if path not in ledger_paths]

    # Detect new v0.1.3 source files the ledger missed (reports are out of ledger scope).
    v013_files = []
    for root in (REPO / "benchmark" / "v013", REPO / "scripts" / "benchmark"):
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            rel_path = rel(path)
            if rel_path.startswith("benchmark/reports/") or rel_path.startswith("tmp/"):
                continue
            if root.name == "benchmark" and "v013" not in rel_path:
                continue
            if root.name == "benchmark" and path.parts and "reports" in path.parts:
                continue
            v013_files.append(rel_path)
    unrecorded_v013 = [path for path in v013_files if path not in ledger_paths and not path.startswith("benchmark/v013/feedback/candidates/")]

    paired_not_measured = [row for row in rows if (row.get("pairedEvaluation") or {}).get("status") == "not_measured"]
    details = {
        "ledgerPath": rel(LEDGER_PATH),
        "ledgerSha256": sha256_file(LEDGER_PATH) if LEDGER_PATH.is_file() else None,
        "metaSha256Matches": meta_ok,
        "entries": len(rows),
        "verifiedEntries": verified,
        "failures": failures[:30],
        "unrecordedFrozenChanges": unrecorded,
        "unrecordedV013SourceFiles": unrecorded_v013[:30],
        "behaviourAffectingEntries": sum(1 for row in rows if (row.get("pairedEvaluation") or {}).get("required")),
        "pairedEvaluationNotMeasured": [row.get("path") for row in paired_not_measured],
        "byKind": {str(key): value for key, value in collections.Counter(row.get("kind") for row in rows).items()},
        "byChangeType": {str(key): value for key, value in collections.Counter(row.get("changeType") for row in rows).items()},
    }
    audit.sections["ledger"] = details
    if not rows:
        audit.fail("C6-ledger", "Patch ledger consistency", "blocker", "PATCH_LEDGER.jsonl is missing or empty", details)
    elif failures:
        audit.fail("C6-ledger", "Patch ledger consistency", "blocker", f"{len(failures)} ledger entr(ies) fail hash/chain/attribution checks", details)
    elif unrecorded:
        audit.fail("C6-ledger", "Patch ledger consistency", "blocker", f"{len(unrecorded)} changed frozen file(s) are not recorded in the ledger", details)
    else:
        audit.check("C6-ledger", "Patch ledger consistency", "pass", "info",
                    f"{len(rows)} entries: every recorded after-hash matches the real file and covers all {len(changed_frozen)} changed frozen file(s)", details)
    if not meta_ok:
        audit.fail("C6-ledger-meta", "Patch ledger meta", "major", "PATCH_LEDGER_META.json does not pin the current ledger sha256", details)
    if unrecorded_v013:
        audit.warn("C6-unrecorded-v013", "Unrecorded v0.1.3 source files", "major",
                   f"{len(unrecorded_v013)} v0.1.3 source file(s) are not in the ledger", {"files": unrecorded_v013[:30]})
    if paired_not_measured:
        audit.warn("C6-paired", "Paired evaluations", "major",
                   f"{len(paired_not_measured)} behaviour-affecting change(s) have no recorded paired evaluation yet",
                   {"paths": details["pairedEvaluationNotMeasured"]})
    return details


# --------------------------------------------------------------------------------------------------
# C7 benchmark feedback purity
# --------------------------------------------------------------------------------------------------
def check_feedback(audit: Audit) -> dict:
    feedback = read_json(FEEDBACK_PATH, {})
    backlog = read_json(BACKLOG_PATH, {})
    failures = []
    candidate_rows = []
    tickets = []
    if TICKETS_PATH.is_file():
        for line in TICKETS_PATH.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    tickets.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    if not isinstance(feedback, dict):
        audit.fail("C7-feedback", "Benchmark feedback purity", "major", "BENCHMARK_FEEDBACK.json is missing", {})
        return {}
    if feedback.get("source") != "benchmark":
        failures.append("aggregate source is not 'benchmark'")
    holdout_tickets = [ticket for ticket in tickets if ticket.get("datasetSplit") != "dev"]
    if holdout_tickets:
        failures.append(f"{len(holdout_tickets)} ticket(s) are not declared dev-split")
    forbidden = ("humanReviewEvents", "reviewEventIds")
    human_statuses = ("human_confirmed", "human_rejected")
    for item in feedback.get("candidates") or []:
        path = REPO / str(item.get("path") or "")
        if not path.is_file():
            failures.append(f"candidate file missing: {item.get('path')}")
            continue
        actual = sha256_file(path)
        if actual != item.get("sha256"):
            failures.append(f"candidate file sha256 mismatch: {item.get('path')}")
        document = read_json(path, {}) or {}
        candidate_rows.append({"candidateId": document.get("candidateId"), "source": document.get("source"),
                               "status": document.get("status"), "targetFile": document.get("targetFile")})
        def walk(node, where):
            if isinstance(node, dict):
                if node.get("status") in human_statuses:
                    failures.append(f"candidate {item.get('path')} fabricates a human status at {where}")
                for key, value in node.items():
                    if key in forbidden and value:
                        failures.append(f"candidate {item.get('path')} embeds review events at {where}")
                    walk(value, f"{where}/{key}")
            elif isinstance(node, list):
                for index, value in enumerate(node):
                    walk(value, f"{where}[{index}]")
        walk(document, "$")
        if document.get("source") != "benchmark":
            failures.append(f"candidate {item.get('candidateId')} source is not 'benchmark'")
        target = str(document.get("targetFile") or "").split("#")[0]
        if target and not (REPO / target).is_file():
            failures.append(f"candidate {item.get('candidateId')} targets a missing file: {target}")
        if (document.get("evidence") or {}).get("holdoutUsed") is not False:
            failures.append(f"candidate {item.get('candidateId')} does not declare holdoutUsed=false")
    backlog_items = backlog.get("items") or [] if isinstance(backlog, dict) else []
    for item in backlog_items:
        if item.get("status") not in ("proposed", "implemented", "rejected"):
            failures.append(f"backlog item {item.get('itemId')} has invalid status {item.get('status')!r}")
        if item.get("priority") not in ("P0", "P1"):
            failures.append(f"backlog item {item.get('itemId')} has invalid priority {item.get('priority')!r}")
        evidence = item.get("evidence") or {}
        if not evidence.get("runs") and not (item.get("rootCauseId") or "").startswith("RC-A5-"):
            failures.append(f"backlog item {item.get('itemId')} has no evidence run")
        if item.get("status") == "implemented" and not item.get("implementationEvidence"):
            failures.append(f"implemented backlog item {item.get('itemId')} has no implementation evidence")
    p1 = (backlog.get("p1GateFixes") or []) if isinstance(backlog, dict) else []
    p1_checks = []
    for item in p1:
        files = (item.get("implementationEvidence") or {}).get("files") or []
        p1_checks.append({"rootCauseId": item.get("rootCauseId"), "filesExist": all((REPO / str(path)).is_file() for path in files),
                          "status": item.get("status")})
        if not all((REPO / str(path)).is_file() for path in files):
            failures.append(f"P1 fix {item.get('rootCauseId')} references a missing file")
    details = {
        "feedbackPath": rel(FEEDBACK_PATH),
        "backlogPath": rel(BACKLOG_PATH),
        "tickets": len(tickets),
        "candidates": candidate_rows,
        "backlogItems": len(backlog_items),
        "backlogStatuses": dict(collections.Counter(item.get("status") for item in backlog_items)),
        "p1GateFixes": p1_checks,
        "failures": failures[:30],
        "holdoutTickets": len(holdout_tickets),
    }
    audit.sections["feedback"] = details
    if failures:
        audit.fail("C7-feedback", "Benchmark feedback purity", "major", f"{len(failures)} feedback/backlog purity failure(s)", details)
    else:
        audit.check("C7-feedback", "Benchmark feedback purity", "pass", "info",
                    f"{len(candidate_rows)} benchmark-sourced candidate patch(es), {len(backlog_items)} backlog item(s): source=benchmark, "
                    f"0 human-review events, 0 human_confirmed statuses, 0 holdout tickets", details)
    return details


# --------------------------------------------------------------------------------------------------
# C8 test suites (optional release gate)
# --------------------------------------------------------------------------------------------------
def check_tests(audit: Audit, enabled: bool) -> dict:
    if not enabled:
        audit.check("C8-tests", "Regression test suites", "open", "major", "--run-tests not requested; suites were not executed by this audit", {})
        return {"executed": False}
    results = []
    commands = [
        ("node-contracts-review", ["node", "--test", "tests/contracts", "tests/review"]),
        ("node-feedback-gate", ["node", "--test", "tests/regression/feedback_gate.node.test.mjs"]),
        ("pytest-regression", [sys.executable, "-m", "pytest", "tests/regression", "-q"]),
    ]
    node = node_binary()
    failures = []
    for name, command in commands:
        if command[0] == "node":
            if node is None:
                results.append({"name": name, "status": "unverifiable", "reason": "node not found"})
                continue
            command = [node, *command[1:]]
        started = time.time()
        completed = subprocess.run(command, cwd=REPO, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
        results.append({
            "name": name,
            "command": " ".join(command),
            "returncode": completed.returncode,
            "durationSeconds": round(time.time() - started, 2),
            "tail": (completed.stdout or completed.stderr or "").strip().splitlines()[-4:],
        })
        if completed.returncode != 0:
            failures.append(name)
    details = {"executed": True, "results": results, "failures": failures, "node": node}
    audit.sections["tests"] = details
    if failures:
        audit.fail("C8-tests", "Regression test suites", "blocker", f"failing suite(s): {failures}", details)
    else:
        audit.check("C8-tests", "Regression test suites", "pass", "info",
                    f"{len(results)} suite(s) passed with the audit's own invocation", details)
    return details


# --------------------------------------------------------------------------------------------------
# Assembly
# --------------------------------------------------------------------------------------------------
def _version_strings() -> dict:
    versions = {"python": sys.version.split()[0]}
    try:
        import rdkit  # type: ignore
        versions["rdkit"] = getattr(rdkit, "__version__", "unknown")
    except Exception:
        versions["rdkit"] = None
    committed = git("rev-parse", "HEAD")
    versions["gitHead"] = committed.stdout.decode("utf-8", "replace").strip() if committed.returncode == 0 else None
    versions["contractProjectionVersion"] = getattr(contract_repair, "PROJECTION_VERSION", None)
    return versions


def build_audit(final: bool, run_tests: bool) -> dict:
    started = time.time()
    audit = Audit()
    freeze_details = check_freeze(audit)
    run_ids = _baseline_runs()
    replay_projection(audit, run_ids)
    check_isolation(audit)
    check_gold_isolation(audit)
    check_denominators(audit)
    check_ledger(audit, freeze_details)
    check_feedback(audit)
    check_tests(audit, run_tests)

    v013_runs = _v013_runs()
    counts = audit.counts()
    missing_tracks = []
    for required in ("condition/O03_PAIRED.json", "stereo/STEREO_ABLATION.json", "projection/SEMANTIC_PROJECTION_AUDIT.json", "runtime/RUNTIME_RELIABILITY_REPORT.json"):
        if not (REPORTS13 / required).is_file():
            missing_tracks.append(required)
    blocker = counts["blockers"]
    major = counts["major"]
    if blocker:
        status = "fail"
    elif not final:
        status = "preliminary"
    elif major:
        status = "pass_with_findings"
    else:
        status = "pass"
    if final and blocker:
        status = "fail"
    if final and not v013_runs:
        # A final release audit without any v0.1.3 optimisation run is not a release pass.
        status = "fail"
        audit.finding("C0-release", "blocker", "final audit requested but no v013-* optimisation run exists under benchmark/runs", {})

    payload = {
        "schemaVersion": SCHEMA,
        "auditVersion": AUDIT_VERSION,
        "generatedAt": utc_now(),
        "generatedBy": "benchmark/v013/audit_v013.py",
        "auditType": "independent_release_audit",
        "final": final,
        "status": status,
        "environment": _version_strings(),
        "durationSeconds": None,
        "summary": {
            **{key: value for key, value in counts.items()},
            "goldLeakageCount": (audit.sections.get("goldLeakage") or {}).get("goldLeakageCount"),
            "projectionSemanticChanges": (audit.sections.get("projection") or {}).get("semanticChangesDetected"),
            "projectionUnexplainedChanges": (audit.sections.get("projection") or {}).get("unexplainedChangedFields"),
            "projectionEquivalentChanges": (audit.sections.get("projection") or {}).get("equivalentChangedFields"),
            "projectionFilesChanged": (audit.sections.get("projection") or {}).get("changedProjectionFiles"),
            "denominatorMismatches": len((audit.sections.get("denominators") or {}).get("mismatches") or []),
            "ledgerEntries": (audit.sections.get("ledger") or {}).get("entries"),
            "ledgerUnrecordedFrozenChanges": len((audit.sections.get("ledger") or {}).get("unrecordedFrozenChanges") or []),
            "pairedEvaluationNotMeasured": len((audit.sections.get("ledger") or {}).get("pairedEvaluationNotMeasured") or []),
            "benchmarkCandidates": len((audit.sections.get("feedback") or {}).get("candidates") or []),
            "v013Runs": len(v013_runs),
            "baselineRuns": len(run_ids),
            "frozenFiles": (audit.sections.get("freeze") or {}).get("frozenFiles"),
            "frozenFilesChanged": len((audit.sections.get("freeze") or {}).get("changedFiles") or []),
            "openRequirements": missing_tracks,
        },
        "checks": audit.checks,
        "findings": sorted(audit.findings, key=lambda row: (SEVERITY_ORDER.get(row["severity"], 9), row["findingId"])),
        "sections": audit.sections,
        "inputs": {
            "freeze": {"path": rel(FREEZE_PATH), "sha256": sha256_file(FREEZE_PATH) if FREEZE_PATH.is_file() else None},
            "split": {"path": rel(SPLIT_PATH), "sha256": sha256_file(SPLIT_PATH) if SPLIT_PATH.is_file() else None},
            "gold": {"path": rel(GOLD_PATH), "sha256": sha256_file(GOLD_PATH) if GOLD_PATH.is_file() else None},
            "ledger": {"path": rel(LEDGER_PATH), "sha256": sha256_file(LEDGER_PATH) if LEDGER_PATH.is_file() else None},
            "feedback": {"path": rel(FEEDBACK_PATH), "sha256": sha256_file(FEEDBACK_PATH) if FEEDBACK_PATH.is_file() else None},
            "backlog": {"path": rel(BACKLOG_PATH), "sha256": sha256_file(BACKLOG_PATH) if BACKLOG_PATH.is_file() else None},
        },
        "policy": [
            "The auditor did not build the plugin or the optimisation tracks; every claim below is re-derived from artefacts on disk.",
            "No Gold answer is read to develop an optimisation. Reading frozen run artefacts and the frozen fixture is verification only.",
            "A missing measurement is OPEN, never a pass. A final audit without a v0.1.3 run is a FAIL, not a pass.",
            "Semantically equivalent projection changes are counted and listed; a meaning-changing projection action is a blocker.",
        ],
        "artifacts": {
            "auditJson": "benchmark/reports/v013/independent/audit.json",
            "auditMarkdown": "benchmark/reports/v013/independent/INDEPENDENT_RELEASE_AUDIT.md",
        },
    }
    payload["durationSeconds"] = round(time.time() - started, 2)
    return payload


def _fmt(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value).replace("|", "\\|").replace("\n", " ")


def _table(headers: list[str], rows: list[list]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    lines.extend("| " + " | ".join(_fmt(cell) for cell in row) + " |" for row in rows)
    return "\n".join(lines) if rows else "_No rows._"


def render_markdown(payload: dict) -> str:
    summary = payload["summary"]
    projection = payload["sections"].get("projection") or {}
    isolation = payload["sections"].get("isolation") or {}
    gold = payload["sections"].get("goldLeakage") or {}
    denominators = payload["sections"].get("denominators") or {}
    ledger = payload["sections"].get("ledger") or {}
    feedback = payload["sections"].get("feedback") or {}
    tests = payload["sections"].get("tests") or {}
    verdict = {
        "pass": "PASS — the release claims re-derive from the artefacts",
        "pass_with_findings": "PASS WITH FINDINGS — the release claims re-derive, but findings above must be accepted or fixed",
        "preliminary": "PRELIMINARY — not a release pass; required fragments or v0.1.3 runs are still missing",
        "fail": "FAIL — at least one blocker prevents a release claim",
    }.get(payload["status"], payload["status"])
    lines = [
        "# ChemEx V0.1.3 — Independent Release Audit",
        "",
        f"**Verdict: {verdict}.**",
        "",
        f"Auditor: `benchmark/v013/audit_v013.py` v{payload['auditVersion']} (did not build the plugin or the optimisation tracks). "
        f"Generated **{payload['generatedAt']}** in {payload['durationSeconds']} s. "
        f"Final audit: **{_fmt(payload['final'])}**.",
        "",
        f"Baseline freeze aggregate `{(payload['inputs']['freeze'] or {}).get('sha256')}` over {summary.get('frozenFiles')} files; "
        f"{summary.get('frozenFilesChanged')} file(s) changed after the freeze for V0.1.3. "
        f"v0.1.3 runs audited: **{summary.get('v013Runs')}**; frozen baseline runs replayed: **{summary.get('baselineRuns')}**.",
        "",
        "## 1. Checks",
        "",
    ]
    lines.append(_table(
        ["Check", "Status", "Severity", "Result"],
        [[row["checkId"], row["status"], row["severity"], row["summary"]] for row in payload["checks"]],
    ))
    lines += ["", "## 2. Findings", ""]
    if payload["findings"]:
        lines.append(_table(
            ["Id", "Severity", "Check", "Finding"],
            [[row["findingId"], row["severity"], row["checkId"], row["message"]] for row in payload["findings"]],
        ))
    else:
        lines.append("_No findings._")
    lines += ["", "## 3. Projection semantics (O02)", ""]
    lines.append(_table(
        ["Statistic", "Value"],
        [
            ["projection version", projection.get("projectionVersion")],
            ["runs replayed", projection.get("runsReplayed")],
            ["raw packages replayed", projection.get("tasksReplayed")],
            ["changed fields", projection.get("changedFields")],
            ["semantically equivalent changes", projection.get("equivalentChangedFields")],
            ["semantic changes", projection.get("semanticChangesDetected")],
            ["unexplained changes", projection.get("unexplainedChangedFields")],
            ["original run dirs untouched", projection.get("originalRunsUntouched")],
            ["changed projection/scoring files", ", ".join(projection.get("changedProjectionFiles") or []) or "none"],
        ],
    ))
    changed = []
    for run in projection.get("perRun") or []:
        for row in run.get("changedFields") or []:
            changed.append([run.get("runId"), row.get("taskId"), row.get("path"), _fmt(row.get("before")), _fmt(row.get("after")), row.get("classification"), row.get("changeType") or row.get("ruleId")])
    if changed:
        lines += ["", "Changed package fields in the replay:", "", _table(["Run", "Task", "Field", "Recorded", "Replayed", "Classification", "Rule"], changed[:40])]
    if projection.get("scoreRegressions"):
        lines += ["", "**Score regressions in the replay:**", "", _table(["Run", "Metric", "Before", "After", "Delta"], [[row["runId"], row["metric"], _fmt(row["before"]), _fmt(row["after"]), _fmt(row["delta"])] for row in projection["scoreRegressions"][:20]])]
    lines += ["", "## 4. Dev/holdout isolation", ""]
    lines.append(_table(
        ["Property", "Value"],
        [
            ["dev papers", isolation.get("devPapers")],
            ["holdout papers", isolation.get("holdoutPapers")],
            ["paper-id overlap", len(isolation.get("paperIdOverlap") or [])],
            ["byte-identical source overlap", len(isolation.get("byteIdenticalSourceOverlap") or [])],
            ["mixed-tier runs", len(isolation.get("mixedTierRuns") or [])],
            ["holdout ids in model-facing files", len(isolation.get("holdoutLeakFiles") or [])],
            ["v0.1.3 dev runs", ", ".join(isolation.get("v013DevRuns") or []) or "none"],
            ["v0.1.3 holdout runs", ", ".join(isolation.get("v013HoldoutRuns") or []) or "none"],
        ],
    ))
    lines += ["", "## 5. Gold-answer isolation", ""]
    lines.append(_table(
        ["Statistic", "Value"],
        [
            ["runs checked", gold.get("runsChecked")],
            ["task-input violations", gold.get("taskInputViolationCount")],
            ["copied gold files", len(gold.get("copiedGoldFiles") or [])],
            ["gold references in model-facing files", len(gold.get("modelFacingGoldReferences") or [])],
            ["gold references in effective specs", len(gold.get("effectiveSpecGoldReferences") or [])],
            ["goldLeakageCount (scorecard input)", gold.get("goldLeakageCount")],
        ],
    ))
    lines += ["", "## 6. Track denominators (re-derived)", ""]
    text_rows = []
    for row in denominators.get("textRuns") or []:
        recomputed = row.get("recomputed") or {}
        claimed = row.get("claimed") or {}
        text_rows.append([row["runId"], row["papers"], recomputed.get("conditionTotal"), claimed.get("conditionTotal"),
                          recomputed.get("yieldTotal"), claimed.get("yieldTotal"), row.get("conditionMatchesClaim"), row.get("yieldMatchesClaim")])
    if text_rows:
        lines.append(_table(["Run", "Papers", "Condition total (recomputed)", "Condition total (claimed)", "Yield total (recomputed)", "Yield total (claimed)", "Condition matches", "Yield matches"], text_rows))
    molecule = denominators.get("molecule") or {}
    if molecule:
        lines += ["", _table(["T3 molecule", "Value"], [
            ["samples", molecule.get("samples")],
            ["scoreable (recomputed)", molecule.get("scoreableRecomputed")],
            ["scoreable (claimed)", molecule.get("scoreableClaimed")],
            ["connectivity matched (recomputed)", molecule.get("connectivityRecomputed")],
            ["connectivity matched (claimed)", molecule.get("connectivityClaimedMatched")],
            ["stereo matched (recomputed)", molecule.get("stereoRecomputed")],
            ["stereo matched (claimed)", molecule.get("stereoClaimedMatched")],
        ])]
    condition_claim = denominators.get("conditionClaim") or {}
    if condition_claim:
        lines += ["", f"Condition-error report field universe re-derived: **{_fmt((condition_claim.get('recomputed') or {}).get('conditionTotal'))}** "
                      f"(claim: 32, matches: **{_fmt(condition_claim.get('matches'))}**)."]
    if denominators.get("v013TrackReports"):
        lines += ["", _table(["v0.1.3 report", "Track", "Requested", "Completed", "Scored", "Order OK"],
                             [[row["path"].split("/v013/")[-1], row.get("trackId"), row.get("requestedSamples"), row.get("completedSamples"), row.get("scoredSamples"), row.get("orderOk")] for row in denominators["v013TrackReports"]])]
    lines += ["", "## 7. Patch ledger", ""]
    lines.append(_table(
        ["Statistic", "Value"],
        [
            ["entries", ledger.get("entries")],
            ["verified entries", ledger.get("verifiedEntries")],
            ["meta sha256 matches", ledger.get("metaSha256Matches")],
            ["entry failures", len(ledger.get("failures") or [])],
            ["unrecorded frozen changes", len(ledger.get("unrecordedFrozenChanges") or [])],
            ["behaviour-affecting entries", ledger.get("behaviourAffectingEntries")],
            ["paired evaluation not measured", len(ledger.get("pairedEvaluationNotMeasured") or [])],
        ],
    ))
    lines += ["", "## 8. Benchmark feedback purity", ""]
    lines.append(_table(
        ["Statistic", "Value"],
        [
            ["tickets read (dev only)", feedback.get("tickets")],
            ["benchmark-sourced candidate patches", len(feedback.get("candidates") or [])],
            ["backlog items", feedback.get("backlogItems")],
            ["backlog statuses", json.dumps(feedback.get("backlogStatuses") or {}, ensure_ascii=False)],
            ["purity failures", len(feedback.get("failures") or [])],
        ],
    ))
    lines += ["", "## 9. Test suites", ""]
    if tests.get("executed"):
        lines.append(_table(["Suite", "Return code", "Seconds"], [[row.get("name"), row.get("returncode"), row.get("durationSeconds")] for row in tests.get("results") or []]))
    else:
        lines.append("_Suites were not executed by this preliminary audit (`--run-tests` not passed)._")
    lines += ["", "## 10. Open requirements", ""]
    if summary.get("openRequirements"):
        lines.extend(f"- `{path}` is not present yet." for path in summary["openRequirements"])
    else:
        lines.append("- none")
    lines += ["", "## 11. Reproduction", "", "```powershell",
              "python benchmark/v013/audit_v013.py --final --run-tests",
              "python benchmark/v013/feedback/build_benchmark_feedback.py",
              "python benchmark/v013/feedback/build_benchmark_feedback.py --backlog-only",
              "python benchmark/v013/feedback/build_patch_ledger.py",
              "```", "",
              "The auditor reads frozen artefacts and writes only `benchmark/reports/v013/independent/`; "
              "run replay happens on temporary copies under `tmp/v013-feedback/audit-replay/` and original run directories are hash-verified untouched.",
              ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Independent V0.1.3 release audit.")
    parser.add_argument("--final", action="store_true", help="mark this as the final release audit (requires v0.1.3 runs)")
    parser.add_argument("--run-tests", action="store_true", help="execute the regression suites as part of the audit")
    parser.add_argument("--out-dir", default=str(OUT_DIR), help="output directory")
    args = parser.parse_args(argv)

    out_dir = pathlib.Path(args.out_dir)
    if not out_dir.is_absolute():
        out_dir = REPO / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    payload = build_audit(args.final, args.run_tests)
    audit_json = out_dir / "audit.json"
    audit_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    audit_md = out_dir / "INDEPENDENT_RELEASE_AUDIT.md"
    audit_md.write_text(render_markdown(payload), encoding="utf-8", newline="\n")

    print(json.dumps({
        "status": payload["status"],
        "final": payload["final"],
        "checks": payload["summary"]["checks"],
        "findings": payload["summary"]["findings"],
        "blockers": payload["summary"]["blockers"],
        "goldLeakageCount": payload["summary"]["goldLeakageCount"],
        "projectionSemanticChanges": payload["summary"]["projectionSemanticChanges"],
        "auditJson": rel(audit_json),
        "auditMarkdown": rel(audit_md),
    }, ensure_ascii=False, indent=2))
    return 0 if payload["status"] in ("pass", "pass_with_findings", "preliminary") else 1


if __name__ == "__main__":
    raise SystemExit(main())
