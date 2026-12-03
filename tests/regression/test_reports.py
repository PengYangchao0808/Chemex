"""Report schema and truthfulness invariants.

The reports must never contain a measured model score in this environment: no live model call has ever
produced a ReviewPackage, so every scorecard claim is blocked and carries its blockingReason.
"""

from __future__ import annotations

import json

import pytest

from benchmark import report
from benchmark.common import REPORT_ROOT, RUN_ROOT

CLAIM_STATUSES = {"measured", "blocked", "not_applicable"}
RUN_STATUSES = {"ok", "partial", "blocked"}

# benchmark/runs/* is gitignored on purpose (execution artefacts, not source). Tests that need the
# runs skip with an actionable message instead of failing on a fresh clone.
RUNS_AVAILABLE = (RUN_ROOT / "fixture-clean" / "scores.json").is_file()
needs_runs = pytest.mark.skipif(
    not RUNS_AVAILABLE,
    reason="run artefacts are local-only; run `python benchmark/run.py --config benchmark/configs/smoke-fixture.json` "
    "and (for the fixture variants) `python benchmark/run.py --config benchmark/configs/pipeline-<variant>.json`, "
    "then `python benchmark/score.py --run <runId>`",
)


@pytest.fixture(scope="module")
def capability():
    return report.build_report("capability")


@pytest.fixture(scope="module")
def baseline():
    return report.build_report("baseline")


def test_report_top_level_schema(capability, baseline):
    for document, mode in ((capability, "capability"), (baseline, "baseline")):
        assert document["schemaVersion"] == "0.1.0"
        assert document["mode"] == mode
        assert document["generatedAt"].endswith("Z")
        assert isinstance(document["claims"], list) and document["claims"]
        # V0.1.1: the report stops being "not a model result" exactly when a live run measured a metric.
        measured_live = [
            row for row in document["runMatrix"]
            if row["mode"] == "live" and row["scoreStatus"] == "measured"
        ]
        assert document["notAModelResult"] is (len(measured_live) == 0)
        assert document["containsModelScores"] is (len(measured_live) > 0)
        assert document["modelScoresPresent"] is document["containsModelScores"]
        assert document["referenceOnly"]
        assert document["referenceOnlyNote"]
        assert document["referenceOnlyCountedInAggregates"] is False
        # consistency: a measured claim must point at a live run, a blocked one must not carry a value
        for claim in document["claims"]:
            if claim["status"] == "measured":
                assert claim["source"].startswith("benchmark/runs/"), claim["id"]
                assert claim["value"] is not None
            else:
                assert claim.get("value") is None
                assert claim.get("blockingReason")


def test_report_embeds_the_current_blockers_and_keeps_the_resolved_history(capability):
    # Current blockers are embedded verbatim in the claims that still lack a measurement.
    for key, text in report.BLOCKERS.items():
        assert capability["blockers"][key] == text
    blocked = [claim for claim in capability["claims"] if claim["status"] == "blocked"]
    assert blocked, "at least the structure metrics and VRPH must stay blocked on this corpus"
    for claim in blocked:
        assert any(text[:80] in claim["blockingReason"] for text in report.BLOCKERS.values()), claim["id"]
    # The V0.1.0 blockers are kept as history, not as reasons.
    assert "MISSING_CREDENTIAL" in report.RESOLVED_BLOCKERS["model_credential"]
    assert "dsh-headless" in report.RESOLVED_BLOCKERS["headless_profile_tools"]
    assert "resolved" in report.RESOLVED_BLOCKERS["model_credential"].lower()
    # ...and the resolution is documented where a reader looks for it.
    benchmark_doc = (report.REPO_ROOT / "docs" / "BENCHMARK.md").read_text(encoding="utf-8")
    assert "resolved in V0.1.1" in benchmark_doc
    assert report.BLOCKERS["no_workbench_review"] in [c for c in capability["claims"] if c["id"] == "vrph"][0]["blockingReason"]


def test_a_blocked_claim_can_never_carry_a_value():
    with pytest.raises(ValueError):
        report.claim("x", "X", 1.0, "blocked", "s", "n", "ratio", "because")
    # and the generator never emits one
    for document in (report.build_report("capability"), report.build_report("baseline")):
        for claim in document["claims"]:
            if claim["status"] == "blocked":
                assert claim.get("value") is None, claim["id"]


def test_every_claim_is_a_metric_object(capability):
    for claim in capability["claims"]:
        assert set(("value", "status", "source", "note")) <= set(claim)
        assert claim["status"] in CLAIM_STATUSES
        assert claim["metric"]
        if claim["status"] == "blocked":
            assert claim.get("blockingReason"), f"blocked claim {claim['id']} has no blocking reason"
            assert claim.get("value") is None, f"blocked claim {claim['id']} carries a value"
        if claim["status"] == "measured":
            assert "benchmark/runs/" in claim["source"]


def test_scorecard_has_all_eleven_metrics(capability):
    ids = [claim["id"] for claim in capability["claims"]]
    assert ids == [metric[0] for metric in report.METRICS]
    assert len(ids) == 11
    for claim in capability["claims"]:
        if claim["status"] == "blocked":
            assert claim["value"] is None


def test_no_model_score_is_claimed_while_no_live_run_succeeded(capability):
    successful_live, _ = report.successful_live_model_calls()
    if successful_live == 0:
        assert [c for c in capability["claims"] if c["status"] == "measured"] == []
        for claim in capability["claims"]:
            assert claim["value"] is None
    else:  # pragma: no cover - would only happen after a live model run exists
        measured = [c for c in capability["claims"] if c["status"] == "measured"]
        assert all(c["source"].startswith("benchmark/runs/") for c in measured)


def test_synthetic_self_test_values_are_labelled(capability):
    for claim in capability["claims"]:
        if "syntheticSelfTestValue" in claim:
            assert "never quote it as a model score" in claim["syntheticSelfTestNote"]
            assert claim["status"] == "blocked"


@needs_runs
def test_run_matrix_is_internally_consistent(capability):
    assert capability["runMatrix"]
    for row in capability["runMatrix"]:
        assert row["status"] in RUN_STATUSES
        assert row["tasksOk"] + row["tasksFailed"] + row["tasksBlocked"] == row["taskCount"]
        assert (RUN_ROOT / row["runId"] / "run.json").is_file()
        if row["status"] == "blocked":
            assert row["tasksBlocked"] == row["taskCount"]
            assert row["blockedBy"]
            # a blocked run must never advertise a score
            assert row["hasScores"] is False
            assert row["measuredMetrics"] == []
            assert row["scoreStatus"] == "blocked_no_scores"
        if row["notAModelResult"]:
            assert row["scoresAreSynthetic"] is True
            assert row["scoreStatus"] in ("measured_synthetic_fixture", "blocked_no_scores")
        else:
            assert row["scoresAreSynthetic"] is False


def test_reference_only_numbers_are_separated(capability):
    reference_values = set()
    for entry in capability["referenceOnly"]:
        assert entry["role"] == "referenceOnly"
        reference_values.update({entry["directLlmMacroF1"], entry["piAgentMacroF1"], entry["rxnMinerMacroF1"]})
    assert reference_values  # non-empty external table
    for claim in capability["claims"]:
        assert claim.get("value") not in reference_values
        assert claim.get("syntheticSelfTestValue") not in reference_values
    # external numbers are not in any aggregate source
    assert all("reference" not in (claim.get("source") or "").lower() for claim in capability["claims"])


def test_baseline_report_marks_every_metric_blocked(baseline):
    assert all(claim["status"] == "blocked" for claim in baseline["claims"])
    assert all("V0.0.0" in claim["note"] for claim in baseline["claims"])


@needs_runs
def test_pipeline_validation_report_shape():
    document = report.build_pipeline_validation()
    assert document["mode"] == "synthetic-fixture"
    # rule: mode synthetic-fixture always carries notAModelResult true
    assert document["notAModelResult"] is True
    assert document["modelScoresPresent"] is False
    assert document["containsModelScores"] is False
    assert document["syntheticMetricsAreNotScores"] is True
    assert document["passed"] is True
    assert len(document["cases"]) == 4
    ids = {case["caseId"] for case in document["cases"]}
    assert ids == {"qualifier_loss", "stereo_swap", "dropped_experiment", "missing_evidence"}
    for case in document["cases"]:
        assert case["detected"] is True
        assert case["notAModelResult"] is True
        assert case["metrics"]
        assert case["injectedError"]


@needs_runs
def test_committed_reports_match_a_fresh_generation():
    """The committed report files must be what report.py produces now (no stale/hand-edited numbers).

    `generatedAt` and `systemChecks` are excluded from the comparison on purpose: they are environment
    observations (git state, Python/RDKit versions, the pytest run recorded in
    benchmark/reports/pytest-junit.xml), not benchmark numbers. The junit file is itself an artefact of
    running this suite, so comparing it would make the test depend on the order in which it is run. Every
    claim, run-matrix row, blocker and reference-only number is still compared field by field.
    """
    for name, builder in (
        ("capability-report.json", lambda: report.build_report("capability")),
        ("baseline-report.json", lambda: report.build_report("baseline")),
        ("pipeline-validation.json", report.build_pipeline_validation),
    ):
        path = REPORT_ROOT / name
        assert path.is_file(), f"{name} is missing; run `python benchmark/report.py --kind all`"
        committed = json.loads(path.read_text(encoding="utf-8"))
        fresh = builder()
        for document in (committed, fresh):
            document.pop("generatedAt", None)
            document.pop("systemChecks", None)
        assert committed == fresh, f"{name} is stale: regenerate it"
