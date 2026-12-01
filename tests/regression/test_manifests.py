"""Manifest invariants.

The published ``smoke.json`` (a runnable six-entry public demo) is always validated.  The dev/release
tiers belong to the local-only research corpus and are validated only when that corpus is on disk; on
a clean clone the public smoke manifest must state that honestly and the tier files must be absent.
The declared-but-blocked ChemRxn-Bench manifests are public and are always checked.
"""

from __future__ import annotations

import json

import pytest

from benchmark import validate
from benchmark.common import MANIFEST_ROOT, REPO_ROOT, load_json
from tests.regression.corpus import HAS_CORPUS, needs_corpus

PUBLIC_DEMO = REPO_ROOT / "benchmark" / "fixtures" / "nitrone-3plus2" / "paper-p05.review-package.json"


def manifest(name: str) -> dict:
    path = MANIFEST_ROOT / name
    assert path.is_file(), (
        f"missing manifest {name}; the public manifests are tracked, and the dev/release tiers require "
        "the local-only corpus plus `python benchmark/tools/generate_manifests.py`"
    )
    return load_json(path)


def test_public_smoke_manifest_is_contract_valid():
    document = manifest("smoke.json")
    assert document["origin"] == "nitrone-3plus2"
    assert document["tier"] == "smoke"
    assert document["status"] == "runnable-public-demo"
    assert document["seed"] == 20261130
    assert (document["taskCount"], document["experimentCount"]) == (1, 6)
    assert document["goldRef"] == "benchmark/fixtures/nitrone-3plus2/paper-p05.review-package.json"
    assert PUBLIC_DEMO.is_file(), "the public smoke manifest points at the published demo package"
    assert len(document["tasks"]) == 1
    for task in document["tasks"]:
        assert validate.validate_task_spec(task) == [], task.get("taskId")
        assert task["taskId"] == "task_nitrone-3plus2-p05"
        meta = document["taskMeta"][task["taskId"]]
        assert meta["publicDemo"] is True
        assert meta["experiments"] == 6
        assert meta["sourceAvailable"] is False


def test_public_smoke_task_spec_does_not_leak_the_gold_count():
    for task in manifest("smoke.json")["tasks"]:
        assert "acceptance" not in task  # counts stay in taskMeta, not in the model-facing spec
        assert "mustCover" not in json.dumps(task)


def test_public_smoke_source_availability_is_honest():
    document = manifest("smoke.json")
    assert document["sourceAvailableSummary"] == {"available": 0, "missing": 1}
    assert all(meta["sourceAvailable"] is False for meta in document["taskMeta"].values())


def test_public_smoke_declares_the_local_only_tiers():
    """smoke.json must be honest about what a clean clone does and does not contain."""
    notes = manifest("smoke.json")["notes"].lower()
    assert "local-only" in notes
    assert "not published" in notes
    for name in ("dev.json", "release.json"):
        assert (MANIFEST_ROOT / name).is_file() is HAS_CORPUS, (
            f"{name} exists only with the local-only corpus"
        )


@needs_corpus
@pytest.mark.parametrize("name", ["dev.json", "release.json"])
def test_local_tier_manifests_are_contract_valid(name):
    document = manifest(name)
    assert document["origin"] == "nitrone-3plus2"
    assert document["status"] == "declared"
    assert document["seed"] == 20261130
    assert document["tasks"]
    for task in document["tasks"]:
        assert validate.validate_task_spec(task) == [], task.get("taskId")
        assert task["taskId"].startswith("task_nitrone-3plus2-")
        assert f"task_nitrone-3plus2-{task['paperId']}" in document["taskMeta"]


@needs_corpus
def test_local_tier_counts_are_exact_and_disjoint_on_tasks():
    dev, release = manifest("dev.json"), manifest("release.json")
    assert (dev["taskCount"], dev["experimentCount"]) == (5, 18)
    assert (release["taskCount"], release["experimentCount"]) == (10, 29)
    dev_papers = {t["paperId"] for t in dev["tasks"]}
    release_papers = {t["paperId"] for t in release["tasks"]}
    assert dev_papers == {"p03", "p05", "p08", "p10", "p15"}
    assert dev_papers.isdisjoint(release_papers)
    assert len(dev_papers | release_papers) == 15
    assert dev["experimentCount"] + release["experimentCount"] == 47


@needs_corpus
def test_local_tier_task_specs_do_not_leak_the_gold_count():
    for name in ("dev.json", "release.json"):
        for task in manifest(name)["tasks"]:
            assert "acceptance" not in task
            assert "mustCover" not in json.dumps(task)


@needs_corpus
def test_local_tier_source_availability_is_propagated_honestly():
    for name in ("dev.json", "release.json"):
        document = manifest(name)
        assert document["sourceAvailableSummary"]["tasksWithSource"] == 0
        assert document["sourceAvailableSummary"]["tasksWithoutSource"] == document["taskCount"]
        for meta in document["taskMeta"].values():
            assert meta["sourceAvailable"] is False
            assert meta["goldRef"].endswith("gold-seed.json")


@needs_corpus
def test_release_split_is_never_in_dev_and_smoke_declares_its_p04_exception():
    dev = manifest("dev.json")
    release = manifest("release.json")
    smoke = manifest("smoke.json")
    # p04 belongs to release; the public demo uses p05 only, and never touches release papers
    assert "p04" in {t["paperId"] for t in release["tasks"]}
    assert "p04" not in {t["paperId"] for t in dev["tasks"]}
    assert "p04" not in {t["paperId"] for t in smoke["tasks"]}
    assert "p05" in {t["paperId"] for t in dev["tasks"]}


@pytest.mark.parametrize("name", ["chemrxn-bench.smoke.json", "chemrxn-bench._dev.json"])
def test_chemrxn_bench_manifests_are_declared_blocked_with_zero_items(name):
    document = manifest(name)
    assert document["status"] == "blocked"
    assert document["blockedBy"] == "gated HuggingFace access"
    assert document["tasks"] == []
    assert document["taskCount"] == 0
    assert document["notShipped"] is True
    steps = document["enableSteps"]
    assert len(steps) >= 5
    assert any("sha256" in step["detail"].lower() or "verify" in step["action"] for step in steps)
    assert document["dataset"]["gated"] == "manual"
    assert document["dataset"]["licence"] == "CC BY-NC-SA-4.0"
