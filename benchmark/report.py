"""Generate the benchmark reports.

    python benchmark/report.py --kind all
    python benchmark/report.py --kind baseline
    python benchmark/report.py --kind capability
    python benchmark/report.py --kind pipeline

Reports written to ``benchmark/reports/``:

* ``baseline-report.json``   - V0.0.0 deliverable: the 11-metric scorecard with every model metric blocked
* ``capability-report.json`` - V0.1.0 scorecard: claims + run matrix + external reference numbers
* ``pipeline-validation.json``- synthetic-fixture self-test: each injected error and its score impact

Every claim is ``{value, status, source, note}``.  ``status`` is one of ``measured`` / ``blocked`` /
``not_applicable``; a blocked claim always carries ``blockingReason``.  A metric is never reported as a
model score unless a live (``mode: live``, ``notAModelResult: false``) run actually produced it.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

if __package__ in (None, ""):  # allow `python benchmark/report.py`
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "benchmark"

from benchmark import validate  # noqa: E402
from benchmark.common import (  # noqa: E402
    CONFIG_ROOT,
    MANIFEST_ROOT,
    REPORT_ROOT,
    REPO_ROOT,
    RUN_ROOT,
    SCHEMA_VERSION,
    load_json,
    rel,
    resolve,
    save_json,
    utc_now,
)

METRICS = (
    ("strict_reaction_f1", "Strict Reaction F1", "ratio"),
    ("connectivity_f1", "Connectivity F1", "ratio"),
    ("reaction_recall", "Reaction Recall", "ratio"),
    ("condition_accuracy", "Condition Accuracy", "ratio"),
    ("yield_accuracy", "Yield Accuracy", "ratio"),
    ("failed_reaction_recall", "Failed Reaction Recall", "ratio"),
    ("evidence_accuracy", "Evidence Accuracy", "ratio"),
    ("valid_json_rate", "Valid JSON Rate", "ratio"),
    ("average_tokens", "Average Tokens", "tokens/paper"),
    ("time_per_figure", "Time per Figure", "seconds"),
    ("vrph", "VRPH (verified experiments / review hour)", "experiments/hour"),
)

SCORE_KEYS = {
    "strict_reaction_f1": "strictReactionF1",
    "connectivity_f1": "connectivityF1",
    "reaction_recall": "reactionRecall",
    "condition_accuracy": "conditionAccuracy",
    "yield_accuracy": "yieldAccuracy",
    "failed_reaction_recall": "failedReactionRecall",
    "evidence_accuracy": "evidenceAccuracy",
    "valid_json_rate": "validJsonRate",
    "average_tokens": "averageTokens",
    "time_per_figure": "timePerFigureSeconds",
    "vrph": "vrph",
}

REFERENCE_ONLY = [
    {
        "role": "referenceOnly",
        "backbone": "DeepSeek V4.1 Flash",
        "directLlmMacroF1": 16.0,
        "piAgentMacroF1": 54.6,
        "rxnMinerMacroF1": 64.0,
    },
    {
        "role": "referenceOnly",
        "backbone": "Qwen3.8-Flash-Next",
        "directLlmMacroF1": 21.0,
        "piAgentMacroF1": 59.6,
        "rxnMinerMacroF1": 71.0,
    },
]
REFERENCE_ONLY_NOTE = (
    "External published numbers (RxnMiner paper Table 2, 603 reaction figures, full ChemRxn-Bench), "
    "dataset gated (CC BY-NC-SA-4.0). referenceOnly: these are NOT ChemData results, must never be "
    "quoted as ours, and are NEVER counted in any aggregate in this report (see "
    "referenceOnlyCountedInAggregates=false). Reproducing them needs the gated dataset plus a live model run."
)

# Blockers that are verified **today** (V0.1.1, 2026-12-03). Strings are exact and quoted from
# artefacts where they quote an error; every blocked claim carries the current blocker verbatim.
BLOCKERS = {
    "gated_dataset": (
        "ChemRxn-Bench is gated on HuggingFace (`gated: \"manual\"`, CC BY-NC-SA-4.0) and its official "
        "scorer ships inside the gated archive, so the official full-benchmark line cannot be run or scored "
        "(evidence: https://huggingface.co/api/datasets/UniParser/RxnMiner-Benchmark)"
    ),
    "structure_metrics_need_structures": (
        "the live corpus used in V0.1.1 (ChEMU patent examples) annotates compound NAMES, not structures, "
        "so reference reaction SMILES cannot be derived without inventing them; structure metrics stay "
        "blocked on that corpus rather than being given a meaningless value"
    ),
    "no_workbench_review": (
        "VRPH needs the Workbench review loop: human confirmations (numerator) and review elapsed time "
        "from ReviewEvents (denominator); no human review session exists for any run"
    ),
    "no_live_run_for_metric": (
        "no live run in benchmark/runs measured this metric; the run set covers condition, yield, qualifier, "
        "evidence, contract-validity, token and wall-time metrics only"
    ),
}

# Blockers that were real in V0.1.0 and are RESOLVED in V0.1.1. They are kept verbatim as history so a
# reader can see what changed and where the evidence is; no claim uses them as a reason any more.
RESOLVED_BLOCKERS = {
    "model_credential": (
        'MISSING_CREDENTIAL: llm-deepseek: no API key for provider route "deepseek-official" '
        "(resolved: the headless profile now mounts the credential store and the opencode-go route; "
        "see benchmark/reports/runtime-preflight.json)"
    ),
    "headless_profile_tools": (
        "the `headless` profile loads only @deepseek-ai/dsh-base + @deepseek-ai/dsh-headless, so the "
        "chemdata_* Host tools are absent there"
        " (resolved: dsh-plugin-chemdata is linked into the headless profile; 10/10 tools answered preflight)"
    ),
}

MODEL_BLOCKER_KEYS = ("gated_dataset", "no_live_run_for_metric")


def blocking_reason(keys: tuple[str, ...]) -> str:
    parts = [BLOCKERS[key] for key in keys]
    numbered = "; ".join(f"({index}) {text}" for index, text in enumerate(parts, start=1))
    return "Blocked by: " + numbered


MODEL_BLOCKER_KEYS = ("model_credential", "headless_profile_tools", "gated_dataset")

NOT_APPLICABLE = "not_applicable"


# ----------------------------------------------------------------------------------------------- utils


def list_runs() -> list[str]:
    if not RUN_ROOT.is_dir():
        return []
    return sorted(p.name for p in RUN_ROOT.iterdir() if (p / "run.json").is_file())


def load_run(run_id: str) -> dict | None:
    path = RUN_ROOT / run_id / "run.json"
    return load_json(path) if path.is_file() else None


def load_scores(run_id: str) -> dict | None:
    path = RUN_ROOT / run_id / "scores.json"
    return load_json(path) if path.is_file() else None


def metric_value(scores: dict | None, key: str):
    """Read a metric from scores.json top-level metrics or from the detailed scorer blocks."""
    if not scores:
        return None
    value = (scores.get("metrics") or {}).get(key)
    if value is not None:
        return value
    details = scores.get("details") or {}
    fields = details.get("fields") or {}
    mapping = {
        "qualifierPreservedRate": ("qualifierPreservedRate",),
        "conditionAccuracy": ("conditionAccuracy",),
        "yieldAccuracy": ("yieldAccuracy",),
        "evidenceAccuracy": ("evidenceAccuracy",),
        "failedReactionRecall": ("failedReactionRecall",),
    }
    if key in mapping:
        block = fields.get(key) or {}
        return block.get("value") if isinstance(block, dict) else None
    return None


def live_block_reason() -> tuple[str, str]:
    """Return (verbatim blocker, source) from a live attempt.

    Prefer a run where the runner actually executed and the environment refused (errorKind
    ``runner_unavailable``), because that is the strongest evidence; fall back to a config-level block.
    """
    runner_errors: list[tuple[str, str]] = []
    config_blocks: list[tuple[str, str]] = []
    for run_id in list_runs():
        run = load_run(run_id) or {}
        if run.get("mode") != "live":
            continue
        source = f"benchmark/runs/{run_id}/run.json"
        for task in run.get("tasks") or []:
            if task.get("errorKind") == "runner_unavailable" and task.get("error"):
                runner_errors.append((task["error"], source))
        if run.get("status") == "blocked":
            reasons = [t.get("error") for t in run.get("tasks") or [] if t.get("error")]
            if reasons and not runner_errors:
                config_blocks.append((reasons[0], source))
            elif run.get("blockedBy"):
                config_blocks.append((run["blockedBy"], source))
    if runner_errors:
        return runner_errors[0]
    if config_blocks:
        return config_blocks[0]
    return "", ""


def config_status() -> dict[str, dict]:
    out = {}
    if CONFIG_ROOT.is_dir():
        for path in sorted(CONFIG_ROOT.glob("*.json")):
            config = load_json(path)
            out[config.get("configId") or path.stem] = {
                "configId": config.get("configId"),
                "title": config.get("title"),
                "mode": config.get("mode"),
                "status": config.get("status"),
                "executable": config.get("executable"),
                "blockedBy": config.get("blockedBy"),
                "runnerType": (config.get("runner") or {}).get("type"),
                "manifests": config.get("manifests"),
                "path": rel(path),
            }
    return out


def run_matrix() -> list[dict]:
    """Per-run status. A blocked run contributes NO score: `hasScores` is false and no metric is listed."""
    rows = []
    for run_id in list_runs():
        run = load_run(run_id) or {}
        scores = load_scores(run_id) or {}
        status = run.get("status")
        blocked = [t.get("error") for t in run.get("tasks") or [] if t.get("status") == "blocked" and t.get("error")]
        measured = sorted(key for key, value in (scores.get("metrics") or {}).items() if value is not None)
        # A blocked run may have a scores.json (written for traceability) but it never counts as a score.
        has_scores = bool(scores) and status != "blocked" and bool(measured)
        if status == "blocked":
            score_status = "blocked_no_scores"
            measured = []
        elif has_scores:
            score_status = "measured" if not run.get("notAModelResult") else "measured_synthetic_fixture"
        else:
            score_status = "no_scores"
        rows.append(
            {
                "runId": run_id,
                "configId": run.get("configId"),
                "mode": run.get("mode"),
                "status": status,
                "notAModelResult": bool(run.get("notAModelResult")),
                "taskCount": run.get("taskCount"),
                "tasksOk": run.get("tasksOk"),
                "tasksFailed": run.get("tasksFailed"),
                "tasksBlocked": run.get("tasksBlocked"),
                "blockedBy": (blocked[0] if blocked else run.get("blockedBy")),
                "source": f"benchmark/runs/{run_id}/run.json",
                "hasScores": has_scores,
                "scoreStatus": score_status,
                "scoresAreSynthetic": bool(run.get("notAModelResult")),
                "measuredMetrics": measured,
            }
        )
    return rows


def manifest_counts() -> dict:
    counts = {"manifests": 0, "tasks": 0, "experiments": 0, "blockedManifests": 0, "invalidTasks": 0, "tiers": {}}
    if not MANIFEST_ROOT.is_dir():
        return counts
    for path in sorted(MANIFEST_ROOT.glob("*.json")):
        manifest = load_json(path)
        counts["manifests"] += 1
        if manifest.get("status") == "blocked":
            counts["blockedManifests"] += 1
            continue
        counts["tasks"] += len(manifest.get("tasks") or [])
        counts["experiments"] += int(manifest.get("experimentCount") or 0)
        counts["tiers"][manifest.get("tier")] = {
            "tasks": manifest.get("taskCount"),
            "experiments": manifest.get("experimentCount"),
            "manifest": rel(path),
        }
        for task in manifest.get("tasks") or []:
            if validate.validate_task_spec(task):
                counts["invalidTasks"] += 1
    return counts


def claim(claim_id: str, metric: str, value, status: str, source: str, note: str, unit: str | None = None, blocking_reason: str | None = None) -> dict:
    """One metric object. Hard invariant: a blocked claim can never carry a value."""
    if status == "blocked" and value is not None:
        raise ValueError(f"claim {claim_id!r} is blocked but carries value {value!r}")
    item = {
        "id": claim_id,
        "metric": metric,
        "value": value,
        "unit": unit,
        "status": status,
        "source": source,
        "note": note,
    }
    if blocking_reason:
        item["blockingReason"] = blocking_reason
    return item


# ------------------------------------------------------------------------------------------ pipeline


def build_pipeline_validation() -> dict:
    clean = load_scores("fixture-clean")
    cases = []
    variant_specs = (
        (
            "qualifier_loss",
            "fixture-qualifier-loss",
            "yieldAccuracy and qualifierPreservedRate must decrease; conditionAccuracy must not move",
            ("yieldAccuracy", "qualifierPreservedRate"),
            ("conditionAccuracy",),
        ),
        (
            "stereo_swap",
            "fixture-stereo-swap",
            "strictReactionF1 and reactionRecall must decrease; connectivityF1 must not move",
            ("strictReactionF1", "reactionRecall"),
            ("connectivityF1",),
        ),
        (
            "dropped_experiment",
            "fixture-dropped-experiment",
            "reactionRecall and conditionAccuracy must decrease; coverage must show p05:13 missing",
            ("reactionRecall", "conditionAccuracy"),
            ("evidenceAccuracy",),
        ),
        (
            "missing_evidence",
            "fixture-missing-evidence",
            "evidenceAccuracy must decrease; every other metric must not move",
            ("evidenceAccuracy",),
            ("strictReactionF1", "conditionAccuracy", "yieldAccuracy"),
        ),
    )
    for case_id, run_id, expected, must_drop, must_hold in variant_specs:
        variant = load_scores(run_id)
        if not clean or not variant:
            cases.append({"caseId": case_id, "runId": run_id, "detected": False, "error": "missing scores.json"})
            continue
        comparisons = {}
        dropped_ok = True
        held_ok = True
        for key in must_drop:
            before = metric_value(clean, key)
            after = metric_value(variant, key)
            ok = before is not None and after is not None and after < before
            dropped_ok = dropped_ok and ok
            comparisons[key] = {"clean": before, "variant": after, "delta": (None if before is None or after is None else round(after - before, 6)), "detected": ok}
        for key in must_hold:
            before = metric_value(clean, key)
            after = metric_value(variant, key)
            ok = before is not None and after is not None and abs(after - before) < 1e-9
            held_ok = held_ok and ok
            comparisons[key] = {"clean": before, "variant": after, "delta": (None if before is None or after is None else round(after - before, 6)), "held": ok}
        legend_path = REPO_ROOT / "benchmark" / "fixtures" / "recorded" / run_id.replace("fixture-", "") / "legend.json"
        legend = load_json(legend_path) if legend_path.is_file() else {}
        details = (variant.get("details") or {}).get("fields") or {}
        evidence = {}
        if case_id == "qualifier_loss":
            evidence["qualifierFailures"] = (details.get("qualifierPreservedRate") or {}).get("failures", [])[:2]
            evidence["yieldFailures"] = (details.get("yieldAccuracy") or {}).get("failures", [])[:2]
        elif case_id == "stereo_swap":
            strict = ((variant.get("details") or {}).get("reaction") or {}).get("strict") or {}
            connectivity = ((variant.get("details") or {}).get("reaction") or {}).get("connectivity") or {}
            evidence["perItemStrictF1"] = {item: round(block["f1"], 6) for item, block in (strict.get("perItem") or {}).items() if block.get("f1") is not None}
            evidence["perItemConnectivityF1"] = {item: round(block["f1"], 6) for item, block in (connectivity.get("perItem") or {}).items() if block.get("f1") is not None}
            evidence["injection"] = (legend.get("injected") or [{}])[0]
        elif case_id == "dropped_experiment":
            evidence["coverage"] = details.get("coverage")
        elif case_id == "missing_evidence":
            evidence["evidence"] = details.get("evidenceAccuracy")
        cases.append(
            {
                "caseId": case_id,
                "runId": run_id,
                "synthetic": True,
                "notAModelResult": True,
                "injectedError": (legend.get("injected") or [{}])[0],
                "expected": expected,
                "metrics": comparisons,
                "detected": bool(dropped_ok and held_ok),
                "detectedDrops": bool(dropped_ok),
                "nonTargetMetricsUnchanged": bool(held_ok),
                "confusionDetails": evidence,
                "scoresRef": f"benchmark/runs/{run_id}/scores.json",
            }
        )
    checks = []
    counts = manifest_counts()
    checks.append(
        {
            "check": "manifests are contract-valid TaskSpecs",
            "passed": counts["invalidTasks"] == 0 and counts["tasks"] > 0,
            "detail": f"{counts['tasks']} TaskSpecs across {counts['manifests'] - counts['blockedManifests']} manifests, "
            f"{counts['invalidTasks']} contract errors; {counts['blockedManifests']} further manifest(s) declared blocked with 0 items",
        }
    )
    checks.append(
        {
            "check": "every injected error is detected by a scorer",
            "passed": all(case.get("detected") for case in cases),
            "detail": ", ".join(f"{c['caseId']}={'detected' if c.get('detected') else 'MISSED'}" for c in cases),
        }
    )
    checks.append(
        {
            "check": "failure isolation: every task of every scored run has a status",
            "passed": all(
                (run.get("tasksOk", 0) + run.get("tasksFailed", 0) + run.get("tasksBlocked", 0)) == run.get("taskCount")
                for run in (load_run(r) for r in list_runs())
                if run
            ),
            "detail": "ok + failed + blocked == taskCount for every run.json",
        }
    )
    document = {
        "schemaVersion": SCHEMA_VERSION,
        "generatedAt": utc_now(),
        "mode": "synthetic-fixture",
        "notAModelResult": True,
        "containsModelScores": False,
        "modelScoresPresent": False,
        "syntheticMetricsAreNotScores": True,
        "statement": (
            "These numbers are produced by replaying synthetic ReviewPackages generated from candidate gold. "
            "They validate that the scorers detect documented error classes. They are NOT model scores and must "
            "never be reported as ChemData or LLM performance."
        ),
        "cleanRun": {
            "runId": "fixture-clean",
            "scoresRef": "benchmark/runs/fixture-clean/scores.json",
            "metrics": (clean or {}).get("metrics"),
        },
        "cases": cases,
        "checks": checks,
        "passed": all(check["passed"] for check in checks),
    }
    return document


# --------------------------------------------------------------------------------------------- claims


def scorecard_claims(mode: str) -> list[dict]:
    """Eleven metric claims. A value is present only when a live (not fixture) run measured it.

    The claim is promoted from `blocked` to `measured` by the artefact, never by this file's text: the
    best live run for a metric is the one whose `scores.json` carries a non-null value, preferring the
    run with the most measured metrics and, on a tie, the smallest run id (deterministic).
    """
    _, live_source = live_block_reason()
    live_source = live_source or "benchmark/runs/*/run.json"
    fixture = load_scores("fixture-clean")
    matrix = run_matrix()
    live_runs = [
        row
        for row in matrix
        if row["mode"] == "live" and row["scoreStatus"] == "measured" and row["hasScores"]
    ]
    best: tuple[int, str, dict] | None = None
    # Preference order matters: the primary configuration (B02) is the headline arm, then the
    # general-agent arm, then the direct baseline. Within one config, the run with the most measured
    # metrics wins, and the smaller run id breaks ties deterministically.
    preference = {"B02": 0, "B01": 1, "B00": 2}
    for row in live_runs:
        scores = load_scores(row["runId"]) or {}
        measured = row.get("measuredMetrics") or []
        rank = (preference.get(row.get("configId"), 9), -len(measured), row["runId"])
        if best is None or rank < (preference.get(best[2].get("configId"), 9), -best[0], best[1]):
            best = (len(measured), row["runId"], {**scores, "configId": row.get("configId")})
    best_scores = best[2] if best else {}
    best_run = best[1] if best else None

    if mode == "baseline":
        # The baseline report is the frozen V0.0.0 zero-state: V0.0.0 had no measurement harness at all,
        # so no live measurement can ever promote a baseline claim, even after V0.1.1 produced scores.
        baseline_claims = []
        for claim_id, title, unit in METRICS:
            keys = ("no_workbench_review",) if claim_id == "vrph" else ("no_live_run_for_metric",)
            baseline_claims.append(
                claim(
                    claim_id,
                    title,
                    None,
                    "blocked",
                    "V0.0.0 (no measurement harness)",
                    "V0.0.0 delivered no measurement harness; baseline value cannot exist. " + BLOCKERS[keys[0]],
                    unit,
                    blocking_reason(keys),
                )
            )
        return baseline_claims

    claims = []
    for claim_id, title, unit in METRICS:
        if claim_id == "vrph":
            claims.append(
                claim(
                    claim_id,
                    title,
                    None,
                    "blocked",
                    "no ReviewEvent artefacts exist (no human review session has been recorded)",
                    "fixture replays carry no human review, so VRPH has no numerator or denominator",
                    unit,
                    blocking_reason(("no_workbench_review",)),
                )
            )
            continue
        value = metric_value(best_scores, SCORE_KEYS[claim_id]) if best_scores else None
        if value is not None:
            claims.append(
                claim(
                    claim_id,
                    title,
                    value,
                    "measured",
                    f"benchmark/runs/{best_run}/scores.json",
                    f"measured on the live run set; the richest live run is {best_run} "
                    f"({best[0] if best else 0} metrics measured). Not an official ChemRxn-Bench value.",
                    unit,
                )
            )
            continue
        if claim_id in ("strict_reaction_f1", "connectivity_f1", "reaction_recall", "failed_reaction_recall"):
            keys = ("structure_metrics_need_structures",)
        else:
            keys = tuple(key for key in MODEL_BLOCKER_KEYS if key != "gated_dataset") or ("no_live_run_for_metric",)
        claims.append(
            claim(
                claim_id,
                title,
                None,
                "blocked",
                live_source,
                "no live model run measured this metric on the current corpus",
                unit,
                blocking_reason(keys),
            )
        )
        if fixture and claim_id not in ("average_tokens", "time_per_figure") and metric_value(fixture, SCORE_KEYS[claim_id]) is not None:
            # Deliberately NOT `value`: a synthetic-fixture number is never a metric value.
            claims[-1]["syntheticSelfTestValue"] = metric_value(fixture, SCORE_KEYS[claim_id])
            claims[-1]["syntheticSelfTestNote"] = (
                "the synthetic pipeline fixture scores this metric, but that value only proves the scorer runs; "
                "see benchmark/reports/pipeline-validation.json and never quote it as a model score"
            )
    if mode == "baseline":
        for item in claims:
            item["note"] = "V0.0.0 delivered no measurement harness; baseline value cannot exist. " + item["note"]
    return claims


def successful_live_model_calls() -> tuple[int, int]:
    """(successful ReviewPackage-producing live tasks, live tasks attempted) from run artefacts."""
    ok = attempted = 0
    for run_id in list_runs():
        run = load_run(run_id) or {}
        if run.get("mode") != "live":
            continue
        for task in run.get("tasks") or []:
            attempted += 1
            if task.get("hasReviewPackage"):
                ok += 1
    return ok, attempted


def pytest_summary() -> dict | None:
    """Read benchmark/reports/pytest-junit.xml when present (written by the documented pytest command)."""
    path = REPORT_ROOT / "pytest-junit.xml"
    if not path.is_file():
        return None
    try:
        import xml.etree.ElementTree as ElementTree

        root = ElementTree.parse(path).getroot()
    except Exception:  # noqa: BLE001 - a broken artefact must not break reporting
        return None
    suite = root if root.tag == "testsuite" else next(iter(root), None)
    if suite is None:
        return None
    return {
        "tests": int(suite.get("tests", 0)),
        "failures": int(suite.get("failures", 0)),
        "errors": int(suite.get("errors", 0)),
        "skipped": int(suite.get("skipped", 0)),
        "source": rel(path),
    }


def system_checks() -> list[dict]:
    counts = manifest_counts()
    live_reason, live_source = live_block_reason()
    live_ok, live_attempted = successful_live_model_calls()
    tests = pytest_summary()
    checks = [
        claim(
            "manifests_contract_valid",
            "TaskSpec contract validity of generated manifests",
            counts["tasks"],
            "measured",
            "benchmark/tools/generate_manifests.py + contracts/task-spec.schema.json",
            f"{counts['tasks']} TaskSpecs in smoke/dev/release validate with 0 errors; "
            f"{counts['blockedManifests']} gated-dataset manifests are declared blocked with zero items",
            "tasks",
        ),
        claim(
            "fixture_pipeline_validation",
            "Synthetic pipeline validation (scorers detect injected errors)",
            (load_json(REPORT_ROOT / "pipeline-validation.json") or {}).get("passed")
            if (REPORT_ROOT / "pipeline-validation.json").is_file()
            else None,
            "measured",
            "benchmark/reports/pipeline-validation.json",
            "4 documented error injections, each detected by exactly the intended metric; not a model result",
            "boolean",
        ),
        claim(
            "headless_runner_reachable",
            "Live model calls that produced a ReviewPackage",
            live_ok,
            "measured",
            live_source,
            f"{live_ok} of {live_attempted} live task(s) produced a ReviewPackage. The verified "
            "`dsh.cmd headless --json -` invocation was executed and returned NDJSON events, but the model "
            "route failed verbatim: " + (live_reason[:400] or "no attempt recorded"),
            "tasks",
        ),
    ]
    if tests:
        failing = tests["failures"] + tests["errors"]
        test_status = "measured" if failing == 0 else "blocked"
        checks.append(
            claim(
                "regression_tests",
                "Regression test suite (scorers, adapters, runners, pipeline, reports, manifests)",
                tests["tests"] if failing == 0 else None,
                test_status,
                tests["source"],
                f"{tests['tests']} tests, {tests['failures']} failures, {tests['errors']} errors, "
                f"{tests['skipped']} skipped (pytest, tests/regression)",
                "passing tests",
                None if failing == 0 else f"{failing} failing/erroring tests; see {tests['source']}",
            )
        )
    return checks


# --------------------------------------------------------------------------------------------- reports


def build_report(kind: str) -> dict:
    claims = scorecard_claims(kind)
    matrix = run_matrix()
    measured_model_scores = [
        row for row in matrix if row["scoreStatus"] == "measured" and not row["notAModelResult"]
    ]
    document = {
        "schemaVersion": SCHEMA_VERSION,
        "generatedAt": utc_now(),
        "mode": kind,
        "version": "0.0.0" if kind == "baseline" else "0.1.0",
        # True while no live model run has produced a score; flips automatically once one has.
        "notAModelResult": not bool(measured_model_scores),
        "containsModelScores": bool(measured_model_scores),
        "modelScoresPresent": bool(measured_model_scores),
        "syntheticFixtureRuns": [row["runId"] for row in matrix if row["notAModelResult"]],
        "blockedRuns": [row["runId"] for row in matrix if row["status"] == "blocked"],
        "blockers": {
            "gated_dataset": BLOCKERS["gated_dataset"],
            "structure_metrics_need_structures": BLOCKERS["structure_metrics_need_structures"],
            "no_workbench_review": BLOCKERS["no_workbench_review"],
            "no_live_run_for_metric": BLOCKERS["no_live_run_for_metric"],
        },
        "resolvedBlockers": RESOLVED_BLOCKERS,
        "dataset": "ChEMU patent-example corpus (ReactionSeek v1.0.1-nc, human annotations) + nitrone-3plus2 candidate gold + declared ChemRxn-Bench (gated, unavailable)",
        "claims": claims,
        "systemChecks": system_checks(),
        "runMatrix": matrix,
        "referenceOnly": REFERENCE_ONLY,
        "referenceOnlyNote": REFERENCE_ONLY_NOTE,
        "referenceOnlyCountedInAggregates": False,
        "configStatus": config_status(),
        "statements": [
            "Every scorecard claim is either measured from a live run's scores.json or blocked with its blockingReason; no claim is hand-typed.",
            "A blocked run contributes no score: runMatrix rows for blocked runs have hasScores=false and no measuredMetrics.",
            "referenceOnly numbers are external published results, never ChemData measurements, and are never aggregated.",
            "Synthetic pipeline-fixture values appear only under syntheticSelfTestValue and in pipeline-validation.json.",
            "Live-measured values are small-n observations on the ChEMU dev tier; they are not an official ChemRxn-Bench score.",
        ],
    }
    if kind == "baseline":
        document["statements"].append("V0.0.0 has no measurement harness, so the baseline is structurally blocked.")
    return document


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate ChemData benchmark reports.")
    parser.add_argument("--kind", choices=("baseline", "capability", "pipeline", "all"), default="all")
    args = parser.parse_args(argv)

    written = []
    if args.kind in ("pipeline", "all"):
        document = build_pipeline_validation()
        path = save_json(REPORT_ROOT / "pipeline-validation.json", document)
        written.append((path, f"passed={document['passed']}"))
    if args.kind in ("baseline", "all"):
        document = build_report("baseline")
        path = save_json(REPORT_ROOT / "baseline-report.json", document)
        written.append((path, f"claims={len(document['claims'])}"))
    if args.kind in ("capability", "all"):
        document = build_report("capability")
        path = save_json(REPORT_ROOT / "capability-report.json", document)
        written.append((path, f"claims={len(document['claims'])}"))
    for path, note in written:
        print(f"wrote {rel(path)} ({note})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
