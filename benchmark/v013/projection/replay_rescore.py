#!/usr/bin/env python3
"""Offline semantic-projection replay for the frozen V0.1.2 runs (O02).

No model is called.  For each frozen run this script:

1. hashes the original run directory, so "the replay did not touch the baseline" is a measured fact;
2. copies the run into ``tmp/v013-integrity/replay/<runId>`` (the original stays byte-identical);
3. re-projects every recorded raw ReviewPackage with the **current** ``benchmark/contract_repair.py``
   (projection ``contract-projection/0.2.0``), replaces only ``reviewPackageRepaired`` and
   ``contractProjection`` in the copy, and re-runs the *unchanged* ``benchmark/score.py`` on it;
4. compares the original scores.json ("before", produced with the pre-fix ``0.1.0`` projector that
   rewrote an out-of-enum operator into ``not_reported``) with the replayed scores ("after");
5. lists every changed field, and classifies each change through the new audit tuple.  A change that
   cannot be explained by a semantically *equivalent* audited action is reported as unexplained.

Outputs (all under the V0.1.3 projection report directory):

    benchmark/reports/v013/projection/SEMANTIC_PROJECTION_AUDIT.json
    benchmark/reports/v013/projection/SEMANTIC_PROJECTION_DIFFS.jsonl

Usage::

    python benchmark/v013/projection/replay_rescore.py
    python benchmark/v013/projection/replay_rescore.py --runs v012-B00-holdout100
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

if __package__ in (None, ""):  # allow `python benchmark/v013/projection/replay_rescore.py`
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    __package__ = "benchmark.v013.projection"

from benchmark import contract_repair, validate  # noqa: E402
from benchmark.common import REPO_ROOT, RUN_ROOT, load_json, rel, save_json  # noqa: E402
from benchmark.score import score_run  # noqa: E402

REPORTS = REPO_ROOT / "benchmark" / "reports" / "v013" / "projection"
WORK_ROOT = REPO_ROOT / "tmp" / "v013-integrity" / "replay"
FREEZE = REPO_ROOT / "benchmark" / "reports" / "v013" / "baseline" / "freeze.json"

SCHEMA = "chemex-v013-projection-audit/1.0.0"

#: The V0.1.2 runs named by the O02 replay brief (the molecule/vision run is a different track).
DEFAULT_RUNS = (
    "v012-B00-holdout100",
    "v012-B00-dev20",
    "v012-B00C-dev20",
    "v012-B01-dfa-dev20",
    "v012-B02-dfa-dev20",
)

METRIC_KEYS = (
    "conditionAccuracy",
    "yieldAccuracy",
    "failedReactionRecall",
    "evidenceAccuracy",
    "validJsonRate",
    "strictReactionF1",
    "connectivityF1",
    "reactionRecall",
)

FIELD_KEYS = ("conditionAccuracy", "yieldAccuracy", "qualifierPreservedRate", "failedReactionRecall", "evidenceAccuracy")


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def tree_hash(root: Path) -> dict:
    """Hash every file of a run directory (path -> sha256) plus one aggregate digest."""
    rows = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            rows[path.relative_to(root).as_posix()] = sha256_bytes(path.read_bytes())
    aggregate = sha256_bytes(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    return {"fileCount": len(rows), "aggregateSha256": aggregate, "files": rows}


def scalar(value):
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)[:200]


def deep_diff(before, after, path: str = "") -> list[dict]:
    """JSON-pointer diff with explicit presence, so a removed null is distinguishable from absent."""
    diffs: list[dict] = []
    if isinstance(before, dict) and isinstance(after, dict):
        for key in sorted(set(before) | set(after)):
            pointer = f"{path}/{key}"
            if key not in before:
                diffs.append({"pointer": pointer, "before": None, "after": scalar(after[key]), "beforePresent": False, "afterPresent": True})
            elif key not in after:
                diffs.append({"pointer": pointer, "before": scalar(before[key]), "after": None, "beforePresent": True, "afterPresent": False})
            else:
                diffs.extend(deep_diff(before[key], after[key], pointer))
    elif isinstance(before, list) and isinstance(after, list):
        for index in range(max(len(before), len(after))):
            pointer = f"{path}/{index}"
            if index >= len(before):
                diffs.append({"pointer": pointer, "before": None, "after": scalar(after[index]), "beforePresent": False, "afterPresent": True})
            elif index >= len(after):
                diffs.append({"pointer": pointer, "before": scalar(before[index]), "after": None, "beforePresent": True, "afterPresent": False})
            else:
                diffs.extend(deep_diff(before[index], after[index], pointer))
    else:
        if before != after:
            diffs.append({"pointer": path, "before": scalar(before), "after": scalar(after), "beforePresent": True, "afterPresent": True})
    return diffs


def extract_scores(scores: dict) -> dict:
    details = scores.get("details") or {}
    fields = details.get("fields") or {}
    metrics = scores.get("metrics") or {}
    tasks = scores.get("tasks") or []
    outcome = {
        "runStatus": scores.get("runStatus"),
        "metrics": {key: metrics.get(key) for key in METRIC_KEYS},
        "taskCompletion": {
            "attempted": len(tasks),
            "scored": sum(1 for row in tasks if row.get("scored")),
            "withContractValidRaw": sum(1 for row in tasks if row.get("contractValidRaw") is True),
            "withContractValidRepaired": sum(1 for row in tasks if row.get("contractValidRepaired") is True),
        },
        "contractProjection": details.get("contractProjection"),
        "fields": {},
    }
    for key in FIELD_KEYS:
        block = fields.get(key) or {}
        # evidenceAccuracy counts anchored/reported; the other field metrics count matched/total.
        numerator, denominator = ("anchored", "reported") if key == "evidenceAccuracy" else ("matched", "total")
        outcome["fields"][key] = {
            "value": block.get("value"),
            "numeratorKey": numerator,
            "denominatorKey": denominator,
            "numerator": block.get(numerator),
            "denominator": block.get(denominator),
        }
    return outcome


def delta(before, after) -> float | None:
    if isinstance(before, (int, float)) and isinstance(after, (int, float)):
        return round(float(after) - float(before), 12)
    return None


def compare_metrics(before: dict, after: dict) -> dict:
    out = {}
    for key in METRIC_KEYS:
        out[key] = {"before": before.get(key), "after": after.get(key), "delta": delta(before.get(key), after.get(key))}
    return out


def replay_run(run_id: str, work_root: Path) -> dict:
    run_dir = RUN_ROOT / run_id
    if not (run_dir / "run.json").is_file():
        return {"runId": run_id, "status": "blocked", "reason": "run directory not found", "runPath": rel(run_dir)}
    stored_scores_path = run_dir / "scores.json"
    stored_scores = load_json(stored_scores_path) if stored_scores_path.is_file() else {}
    before_tree = tree_hash(run_dir)

    temp_dir = work_root / run_id
    if temp_dir.exists():
        shutil.rmtree(temp_dir)
    shutil.copytree(run_dir, temp_dir)

    # Control: the *unmodified* raw state re-scored by the unchanged scorer.  Comparing control with
    # the replayed copy isolates the projection effect from any drift between a stored scores.json and
    # the raw files it claims to score (measured: v012-B02-dfa-dev20's stored scores.json is stale).
    control_dir = work_root.parent / f"{work_root.name}-control" / run_id
    if control_dir.exists():
        shutil.rmtree(control_dir)
    shutil.copytree(run_dir, control_dir)
    control_scores = score_run(str(control_dir), RUN_ROOT)
    control = extract_scores(control_scores)

    task_diffs = []
    projection_rows = []
    semantic_changes = []
    changed_field_count = 0
    equivalent_changes = 0
    unexplained_changes = []
    tasks_replayed = 0
    raw_valid_after = repaired_valid_after = 0
    raw_invalid_after = repaired_invalid_after = 0
    flag_checks = []
    stored_action_total = 0
    replayed_action_total = 0

    raw_dir = temp_dir / "raw"
    for raw_path in sorted(raw_dir.glob("*.json")):
        try:
            payload = json.loads(raw_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        raw_package = payload.get("reviewPackage")
        if raw_package is None:
            continue
        tasks_replayed += 1
        stored_record = payload.get("contractProjection") or {}
        stored_actions = stored_record.get("actions") or []
        stored_action_total += len(stored_actions)
        stored_package = payload.get("reviewPackageRepaired")

        result = contract_repair.repair_and_validate(raw_package)
        audit = result["audit"]
        new_package = result["package"]
        replayed_action_total += len(result["actions"])
        if result["rawValid"]:
            raw_valid_after += 1
        else:
            raw_invalid_after += 1
        if result["repairedValid"]:
            repaired_valid_after += 1
        else:
            repaired_invalid_after += 1
        semantic_changes.extend(
            {"taskId": raw_path.stem, **entry} for entry in audit["semanticChanges"]
        )
        flags = [
            flag
            for flag in (new_package.get("flags") or [])
            if isinstance(flag, dict) and flag.get("code") == contract_repair.SEMANTIC_FLAG_CODE
        ]
        flag_checks.append(
            {
                "taskId": raw_path.stem,
                "semanticChangeCount": audit["semanticChangeCount"],
                "semanticFlags": len(flags),
                "consistent": audit["semanticChangeCount"] == len(flags),
            }
        )

        diffs = deep_diff(stored_package, new_package) if stored_package is not None else []
        for diff in diffs:
            changed_field_count += 1
            matching = [action for action in result["actions"] if action.get("pointer") == diff["pointer"]]
            action = matching[0] if matching else None
            explained = bool(action and action.get("equivalent"))
            if explained:
                equivalent_changes += 1
            else:
                unexplained_changes.append(
                    {
                        "taskId": raw_path.stem,
                        "pointer": diff["pointer"],
                        "before": diff["before"],
                        "after": diff["after"],
                        "action": (action or {}).get("action"),
                        "ruleId": (action or {}).get("ruleId"),
                        "changeType": (action or {}).get("changeType"),
                    }
                )
            task_diffs.append(
                {
                    "taskId": raw_path.stem,
                    "pointer": diff["pointer"],
                    "field": diff["pointer"].lstrip("/").replace("/", "."),
                    "before": diff["before"],
                    "after": diff["after"],
                    "beforePresent": diff["beforePresent"],
                    "afterPresent": diff["afterPresent"],
                    "action": (action or {}).get("action"),
                    "ruleId": (action or {}).get("ruleId"),
                    "changeType": (action or {}).get("changeType"),
                    "equivalent": explained,
                    "rawPreserved": (action or {}).get("rawPreserved"),
                }
            )

        payload["reviewPackageRepaired"] = new_package
        payload["contractProjection"] = {
            "projectionVersion": result["projectionVersion"],
            "rawValid": result["rawValid"],
            "repairedValid": result["repairedValid"],
            "actions": result["actions"],
            "rawErrors": result["rawErrors"],
            "repairedErrors": result["repairedErrors"],
            "audit": audit,
        }
        raw_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        projection_rows.append(
            {
                "taskId": raw_path.stem,
                "rawValidBefore": bool(stored_record.get("rawValid")),
                "repairedValidBefore": bool(stored_record.get("repairedValid")),
                "rawValidAfter": result["rawValid"],
                "repairedValidAfter": result["repairedValid"],
                "storedActionCount": len(stored_actions),
                "replayedActionCount": len(result["actions"]),
                "changedFieldCount": len(diffs),
                "semanticChangeCount": audit["semanticChangeCount"],
            }
        )

    # Re-score the replayed copy with the unchanged scorer; never the original directory.
    after_scores = score_run(str(temp_dir), RUN_ROOT)
    after = extract_scores(after_scores)
    before = extract_scores(stored_scores)

    after_tree = tree_hash(run_dir)
    untouched = before_tree == after_tree

    return {
        "runId": run_id,
        "runPath": rel(run_dir),
        "status": "measured",
        "mode": (load_json(run_dir / "run.json") or {}).get("mode"),
        "tasksInRun": (load_json(run_dir / "run.json") or {}).get("taskCount"),
        "tasksReplayed": tasks_replayed,
        "projection": {
            "beforeVersion": sorted({(row.get("projectionVersion") or "none") for row in _stored_projection_versions(run_dir)}),
            "afterVersion": contract_repair.PROJECTION_VERSION,
            "storedActionTotal": stored_action_total,
            "replayedActionTotal": replayed_action_total,
            "changedFieldCount": changed_field_count,
            "equivalentChangedFields": equivalent_changes,
            "unexplainedChangedFields": len(unexplained_changes),
            "semanticChangeCount": len(semantic_changes),
            "sampleChanges": task_diffs[:50],
            "allChanges": task_diffs,
            "unexplainedChanges": unexplained_changes,
            "flagConsistency": all(row["consistent"] for row in flag_checks),
            "tasks": projection_rows,
        },
        "before": before,
        "after": after,
        "control": control,
        "metricComparison": compare_metrics(before["metrics"], after["metrics"]),
        "causalComparison": compare_metrics(control["metrics"], after["metrics"]),
        "fieldComparison": {
            key: {
                "storedBefore": before["fields"].get(key),
                "control": control["fields"].get(key),
                "replayed": after["fields"].get(key),
                "valueDeltaStoredToReplayed": delta((before["fields"].get(key) or {}).get("value"), (after["fields"].get(key) or {}).get("value")),
                "valueDeltaControlToReplayed": delta((control["fields"].get(key) or {}).get("value"), (after["fields"].get(key) or {}).get("value")),
                "numeratorDeltaControlToReplayed": delta((control["fields"].get(key) or {}).get("numerator"), (after["fields"].get(key) or {}).get("numerator")),
            }
            for key in FIELD_KEYS
        },
        "scoringReproducibility": {
            "storedScoresMatchControl": before["metrics"] == control["metrics"],
            "storedMetricDifferences": {
                key: {"stored": before["metrics"].get(key), "control": control["metrics"].get(key)}
                for key in METRIC_KEYS
                if before["metrics"].get(key) != control["metrics"].get(key)
            },
        },
        "contractCompliance": {
            "before": before["contractProjection"],
            "after": {
                "rawValidTasks": raw_valid_after,
                "repairedValidTasks": repaired_valid_after,
                "rawInvalidTasks": raw_invalid_after,
                "repairedInvalidTasks": repaired_invalid_after,
            },
        },
        "semanticChanges": semantic_changes,
        "originalRunUntouched": untouched,
        "originalTreeBefore": before_tree,
        "originalTreeAfter": after_tree,
    }


def _stored_projection_versions(run_dir: Path) -> list[dict]:
    rows = []
    for raw_path in sorted((run_dir / "raw").glob("*.json")):
        try:
            payload = json.loads(raw_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict):
            rows.append(payload.get("contractProjection") or {})
    return rows


def aggregate_metric(runs: list[dict], path: tuple[str, ...], numerator_key: str = "matched", denominator_key: str = "total") -> dict:
    """Sum/count aggregate over runs: matched/total and the ratio (None when no denominator)."""
    numerator = denominator = 0
    for run in runs:
        block = run
        for key in path:
            block = (block or {}).get(key) if isinstance(block, dict) else None
        if not isinstance(block, dict):
            continue
        numerator += int(block.get(numerator_key) or 0)
        denominator += int(block.get(denominator_key) or 0)
    return {"numerator": numerator, "denominator": denominator, "value": (numerator / denominator) if denominator else None}


def build_report(runs: list[dict], requested: list[str], freeze: dict) -> dict:
    measured = [run for run in runs if run.get("status") == "measured"]
    semantic_total = sum(run["projection"]["semanticChangeCount"] for run in measured)
    unexplained_total = sum(run["projection"]["unexplainedChangedFields"] for run in measured)
    changed_total = sum(run["projection"]["changedFieldCount"] for run in measured)
    equivalent_total = sum(run["projection"]["equivalentChangedFields"] for run in measured)
    tasks_total = sum(run["tasksReplayed"] for run in measured)
    untouched = all(run.get("originalRunUntouched") for run in measured)
    flags_consistent = all(run["projection"]["flagConsistency"] for run in measured)

    condition_stored = aggregate_metric(measured, ("before", "fields", "conditionAccuracy"), "numerator", "denominator")
    condition_control = aggregate_metric(measured, ("control", "fields", "conditionAccuracy"), "numerator", "denominator")
    condition_after = aggregate_metric(measured, ("after", "fields", "conditionAccuracy"), "numerator", "denominator")
    yield_stored = aggregate_metric(measured, ("before", "fields", "yieldAccuracy"), "numerator", "denominator")
    yield_control = aggregate_metric(measured, ("control", "fields", "yieldAccuracy"), "numerator", "denominator")
    yield_after = aggregate_metric(measured, ("after", "fields", "yieldAccuracy"), "numerator", "denominator")
    qualifier_stored = aggregate_metric(measured, ("before", "fields", "qualifierPreservedRate"), "numerator", "denominator")
    qualifier_control = aggregate_metric(measured, ("control", "fields", "qualifierPreservedRate"), "numerator", "denominator")
    qualifier_after = aggregate_metric(measured, ("after", "fields", "qualifierPreservedRate"), "numerator", "denominator")
    evidence_stored = aggregate_metric(measured, ("before", "fields", "evidenceAccuracy"), "numerator", "denominator")
    evidence_control = aggregate_metric(measured, ("control", "fields", "evidenceAccuracy"), "numerator", "denominator")
    evidence_after = aggregate_metric(measured, ("after", "fields", "evidenceAccuracy"), "numerator", "denominator")

    # The O02 regression is the pre-fix operator rewrite.  Identify it from the *stored* actions.
    o02_affected = []
    for run in measured:
        for row in run["projection"]["allChanges"]:
            if row["pointer"].endswith("/operator"):
                o02_affected.append(
                    {
                        "runId": run["runId"],
                        "taskId": row["taskId"],
                        "pointer": row["pointer"],
                        "before": row["before"],
                        "after": row["after"],
                        "ruleId": row["ruleId"],
                        "changeType": row["changeType"],
                        "equivalent": row["equivalent"],
                        "rawPreserved": row["rawPreserved"],
                    }
                )

    metric_comparison = {}
    for key in METRIC_KEYS:
        metric_comparison[key] = {
            "storedScoresPerRun": [run["metricComparison"][key]["before"] for run in measured],
            "controlPerRun": [run["causalComparison"][key]["before"] for run in measured],
            "replayedPerRun": [run["causalComparison"][key]["after"] for run in measured],
        }

    # A stored scores.json that no longer reproduces from its own raw files is a scoring-reproducibility
    # finding, NOT a projection effect; it is reported separately.
    stale_scores = [
        {"runId": run["runId"], **run["scoringReproducibility"]["storedMetricDifferences"]}
        for run in measured
        if not run["scoringReproducibility"]["storedScoresMatchControl"]
    ]

    raw_valid_before = sum(int((run["contractCompliance"]["before"] or {}).get("rawValidTasks") or 0) for run in measured)
    repaired_valid_before = sum(int((run["contractCompliance"]["before"] or {}).get("repairedValidTasks") or 0) for run in measured)
    raw_valid_after = sum(int((run["contractCompliance"]["after"] or {}).get("rawValidTasks") or 0) for run in measured)
    repaired_valid_after = sum(int((run["contractCompliance"]["after"] or {}).get("repairedValidTasks") or 0) for run in measured)

    status = "measured" if untouched and flags_consistent else "measured_with_integrity_warning"
    semantic_defects = semantic_total + unexplained_total

    o02_metrics = {
        "runsReplayed": len(measured),
        "runsRequested": len(requested),
        "tasksReplayed": tasks_total,
        "semanticChangesDetected": semantic_total,
        "unexplainedChangedFields": unexplained_total,
        "changedFields": changed_total,
        "equivalentChangedFields": equivalent_total,
        "projectionSemanticRegressions": semantic_defects,
        # Stored V0.1.2 scores (what the previous release published) vs the replayed scores.
        "conditionAccuracyStoredBefore": condition_stored["value"],
        "conditionAccuracyReplayed": condition_after["value"],
        "conditionMatchedStoredBefore": condition_stored["numerator"],
        "conditionMatchedReplayed": condition_after["numerator"],
        "conditionTotal": condition_after["denominator"],
        # Control (raw state, current scorer) vs replay: the causal projection effect.
        "conditionAccuracyControl": condition_control["value"],
        "conditionMatchedControl": condition_control["numerator"],
        "conditionAccuracyProjectionDelta": delta(condition_control["value"], condition_after["value"]),
        "conditionMatchedProjectionDelta": delta(condition_control["numerator"], condition_after["numerator"]),
        "yieldAccuracyStoredBefore": yield_stored["value"],
        "yieldAccuracyReplayed": yield_after["value"],
        "yieldMatchedStoredBefore": yield_stored["numerator"],
        "yieldMatchedReplayed": yield_after["numerator"],
        "yieldTotal": yield_after["denominator"],
        "yieldAccuracyControl": yield_control["value"],
        "yieldAccuracyProjectionDelta": delta(yield_control["value"], yield_after["value"]),
        "yieldMatchedProjectionDelta": delta(yield_control["numerator"], yield_after["numerator"]),
        "qualifierPreservedRateStoredBefore": qualifier_stored["value"],
        "qualifierPreservedRateReplayed": qualifier_after["value"],
        "qualifierMatchedStoredBefore": qualifier_stored["numerator"],
        "qualifierMatchedReplayed": qualifier_after["numerator"],
        "qualifierTotal": qualifier_after["denominator"],
        "qualifierPreservedRateControl": qualifier_control["value"],
        "qualifierPreservedRateProjectionDelta": delta(qualifier_control["value"], qualifier_after["value"]),
        "qualifierMatchedProjectionDelta": delta(qualifier_control["numerator"], qualifier_after["numerator"]),
        "evidenceAccuracyStoredBefore": evidence_stored["value"],
        "evidenceAccuracyReplayed": evidence_after["value"],
        "evidenceAnchoredStoredBefore": evidence_stored["numerator"],
        "evidenceAnchoredReplayed": evidence_after["numerator"],
        "evidenceReportedTotal": evidence_after["denominator"],
        "evidenceAccuracyProjectionDelta": delta(evidence_control["value"], evidence_after["value"]),
        "contractRawValidTasksBefore": raw_valid_before,
        "contractRawValidTasksAfter": raw_valid_after,
        "contractRepairedValidTasksBefore": repaired_valid_before,
        "contractRepairedValidTasksAfter": repaired_valid_after,
        "originalRunsUntouched": untouched,
        "semanticFlagConsistency": flags_consistent,
        "storedScoresReproducible": not stale_scores,
        "staleStoredScores": stale_scores,
    }

    conclusion = {
        "o02Status": "closed_offline" if semantic_defects == 0 and untouched else "open",
        "headline": (
            "Offline replay of the current projector over "
            f"{tasks_total} recorded raw packages in {len(measured)} frozen runs introduced "
            f"{changed_total} changed field(s): {equivalent_total} semantically equivalent, "
            f"{semantic_total} semantic change(s), {unexplained_total} unexplained. "
            "The pre-fix operator rewrite (unknown/approximation operator -> not_reported) no longer occurs."
        ),
        "preFixDefect": {
            "code": "O02_OPERATOR_REWRITE",
            "description": "contract-projection/0.1.0 mapped every out-of-enum measure operator onto "
            "'not_reported', silently converting an approximation qualifier into an unreported value.",
            "measuredCases": len(o02_affected),
            "affected": o02_affected,
        },
        "postFixBehaviour": {
            "approximationAlias": "about/approx/ca./~ -> '~' (enum_alias, semantically equivalent, no flag)",
            "unknownOperator": "dropped (absent), never 'not_reported'; recorded as semantic_change and flagged",
            "notReportedOnlyWhenReported": True,
        },
        "metricEffect": {
            "isolatedHow": "control = raw state re-scored by the unchanged scorer; replay = same run with "
                           "only reviewPackageRepaired/contractProjection re-projected. control->replay is "
                           "the causal projection effect.",
            "conditionAccuracyControl": condition_control["value"],
            "conditionAccuracyReplayed": condition_after["value"],
            "conditionMatchedProjectionDelta": delta(condition_control["numerator"], condition_after["numerator"]),
            "conditionMatchedTotal": condition_after["denominator"],
            "yieldAccuracyProjectionDelta": delta(yield_control["value"], yield_after["value"]),
            "qualifierPreservedRateProjectionDelta": delta(qualifier_control["value"], qualifier_after["value"]),
            "evidenceAccuracyProjectionDelta": delta(evidence_control["value"], evidence_after["value"]),
            "noMetricRegressed": all(
                (delta(control_value, replay_value) or 0) >= 0
                for control_value, replay_value in (
                    (condition_control["value"], condition_after["value"]),
                    (yield_control["value"], yield_after["value"]),
                    (qualifier_control["value"], qualifier_after["value"]),
                    (evidence_control["value"], evidence_after["value"]),
                )
            ),
            "storedScoresVsControl": "reported separately in scoringReproducibility; a stale stored "
                                     "scores.json is never counted as a projection effect",
        },
        "noModelCalls": True,
    }

    root_causes = [
        {
            "id": "O02_OPERATOR_REWRITE",
            "title": "Out-of-enum measure operator was rewritten to not_reported",
            "severity": "high",
            "status": "fixed" if not o02_affected else "open",
            "detectedBy": "offline replay of recorded raw packages with the current projector",
            "measuredCases": len(o02_affected),
            "fix": "benchmark/contract_repair.py projects approximation spellings onto '~' and drops a "
                   "genuinely unknown operator (absent) instead of inventing not_reported; every change "
                   "carries field/before/after/changeType/ruleId/rawPreserved in the semantic audit.",
            "regressionTest": "tests/regression/test_projection_audit.py",
            "evidence": [f"{run['runId']}: {len(run['projection']['allChanges'])} changed field(s)" for run in measured],
        }
    ]

    return {
        "schemaVersion": SCHEMA,
        "generatedAt": utc_now(),
        "generatedBy": "benchmark/v013/projection/replay_rescore.py",
        "status": status,
        "o02Status": conclusion["o02Status"],
        "semanticChangesDetected": semantic_total,
        "o02Metrics": o02_metrics,
        "metricComparison": metric_comparison,
        "scoringReproducibility": {
            "storedScoresMatchControl": not stale_scores,
            "staleStoredScores": stale_scores,
            "note": "Control re-scores the unmodified raw state with the unchanged scorer. A stored "
                    "scores.json that does not reproduce is a scoring-reproducibility finding and is "
                    "never attributed to the projection fix.",
        },
        "freeze": {
            "path": rel(FREEZE),
            "aggregateSha256": ((freeze.get("aggregate") or {}).get("sha256")),
            "files": ((freeze.get("aggregate") or {}).get("files")),
            "projectionVersionReplayed": contract_repair.PROJECTION_VERSION,
            "contractRepairSha256": hashlib.sha256((REPO_ROOT / "benchmark" / "contract_repair.py").read_bytes()).hexdigest(),
        },
        "runs": [
            {
                key: run.get(key)
                for key in (
                    "runId",
                    "runPath",
                    "status",
                    "tasksInRun",
                    "tasksReplayed",
                    "metricComparison",
                    "causalComparison",
                    "scoringReproducibility",
                    "fieldComparison",
                    "contractCompliance",
                    "semanticChanges",
                    "originalRunUntouched",
                )
            }
            | {
                "projection": {
                    key: run["projection"][key]
                    for key in (
                        "beforeVersion",
                        "afterVersion",
                        "storedActionTotal",
                        "replayedActionTotal",
                        "changedFieldCount",
                        "equivalentChangedFields",
                        "unexplainedChangedFields",
                        "semanticChangeCount",
                        "flagConsistency",
                    )
                },
                "changedFields": run["projection"]["allChanges"],
                "originalTreeSha256": run["originalTreeAfter"]["aggregateSha256"],
            }
            for run in runs
        ],
        "conclusion": conclusion,
        "rootCauses": root_causes,
        "evidence": [
            "benchmark/reports/v013/projection/SEMANTIC_PROJECTION_AUDIT.json",
            "benchmark/reports/v013/projection/SEMANTIC_PROJECTION_DIFFS.jsonl",
            "benchmark/runs/v012-*/scores.json (baseline, untouched)",
            "tmp/v013-integrity/replay/<runId>/ (replayed copies; original run dirs hash-verified unchanged)",
            "benchmark/contract_repair.py (contract-projection/0.2.0)",
        ],
        "policy": "No model was called. The original run directories are hash-verified unchanged; scoring "
                  "ran on temporary copies only. A semantic change is never silent: it is flagged and audited.",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offline re-projection and re-scoring of frozen raw packages.")
    parser.add_argument("--runs", nargs="*", default=None, help="run ids (default: the five frozen V0.1.2 runs)")
    parser.add_argument("--out", default=str(REPORTS / "SEMANTIC_PROJECTION_AUDIT.json"))
    parser.add_argument("--diffs-out", default=str(REPORTS / "SEMANTIC_PROJECTION_DIFFS.jsonl"))
    parser.add_argument("--work-root", default=str(WORK_ROOT))
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    requested = list(args.runs) if args.runs else list(DEFAULT_RUNS)
    freeze = load_json(FREEZE) if FREEZE.is_file() else {}
    work_root = Path(args.work_root)
    work_root.mkdir(parents=True, exist_ok=True)

    runs = []
    for run_id in requested:
        if not args.quiet:
            print(f"replaying {run_id} ...", flush=True)
        runs.append(replay_run(run_id, work_root))

    report = build_report(runs, requested, freeze)
    save_json(Path(args.out), report)

    diff_rows = []
    for run in runs:
        for row in (run.get("projection") or {}).get("allChanges") or []:
            diff_rows.append({"runId": run["runId"], **row})
    diffs_path = Path(args.diffs_out)
    diffs_path.parent.mkdir(parents=True, exist_ok=True)
    with diffs_path.open("w", encoding="utf-8", newline="\n") as handle:
        for row in diff_rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")

    if not args.quiet:
        print(json.dumps(
            {
                "status": report["status"],
                "runsReplayed": report["o02Metrics"]["runsReplayed"],
                "tasksReplayed": report["o02Metrics"]["tasksReplayed"],
                "changedFields": report["o02Metrics"]["changedFields"],
                "semanticChangesDetected": report["o02Metrics"]["semanticChangesDetected"],
                "unexplainedChangedFields": report["o02Metrics"]["unexplainedChangedFields"],
                "conditionAccuracy": [report["o02Metrics"]["conditionAccuracyControl"], report["o02Metrics"]["conditionAccuracyReplayed"]],
                "yieldAccuracy": [report["o02Metrics"]["yieldAccuracyControl"], report["o02Metrics"]["yieldAccuracyReplayed"]],
                "qualifierPreservedRate": [report["o02Metrics"]["qualifierPreservedRateControl"], report["o02Metrics"]["qualifierPreservedRateReplayed"]],
                "projectionMetricDeltas": {
                    "condition": report["o02Metrics"]["conditionAccuracyProjectionDelta"],
                    "yield": report["o02Metrics"]["yieldAccuracyProjectionDelta"],
                    "qualifier": report["o02Metrics"]["qualifierPreservedRateProjectionDelta"],
                },
                "storedScoresReproducible": report["o02Metrics"]["storedScoresReproducible"],
                "originalRunsUntouched": report["o02Metrics"]["originalRunsUntouched"],
                "report": rel(Path(args.out)),
                "diffs": rel(diffs_path),
            },
            ensure_ascii=False,
            indent=2,
        ))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
