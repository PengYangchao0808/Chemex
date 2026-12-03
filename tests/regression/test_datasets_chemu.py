"""Regression tests for the ChEMU external benchmark line (dataset line #1 of ChemEx V0.1.1).

The corpus itself is local-only: the raw patent paragraphs and the human `.ann` reference answers are
never published, so on a clean clone the whole module skips cleanly.  The hash-only registry is
committed and is always checked.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from benchmark import validate
from benchmark.adapters.reviewpackage_to_gold import gold_seed_to_records

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE = REPO_ROOT / "benchmark" / "fixtures" / "chemu"
MANIFEST_DIR = REPO_ROOT / "benchmark" / "manifests"
REGISTRY_PATH = REPO_ROOT / "DATASET_REGISTRY.json"
BUILDER = REPO_ROOT / "benchmark" / "datasets" / "chemu.py"

CHEMU_SOURCE_CANDIDATES = [
    Path(
        r"E:\Calculations\AI4S_ML_Studys\Phobol\_data"
        r"\ReactionSeek-v1.0.1-nc-extracted\examples\ChEMU\test_data"
    ),
]

EXPECTED_DATASETS = {
    "reactionseek-chemu-chemU",
    "chemrxn-bench-rxnminer",
    "rxnminer-silver-dataset",
    "rph-3plus2-local",
}
REQUIRED_DATASET_FIELDS = {
    "datasetId",
    "title",
    "kind",
    "origin",
    "revision",
    "access",
    "licence",
    "localPath",
    "hashes",
    "referenceConfidence",
    "taskTiers",
    "notCommittedReason",
    "notes",
}

HAS_CORPUS = (FIXTURE / "gold-seed.json").is_file()
pytestmark = pytest.mark.skipif(
    not HAS_CORPUS, reason="ChEMU corpus is local-only and not published"
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def source_dir() -> Path:
    for candidate in CHEMU_SOURCE_CANDIDATES:
        if candidate.is_dir():
            return candidate
    pytest.skip("ChEMU extraction source directory is not on this machine")


def test_gold_seed_loads_through_the_existing_adapter():
    gold = load(FIXTURE / "gold-seed.json")
    records = gold_seed_to_records(gold)
    assert records, "gold-seed.json must yield at least one field record"
    assert len(records) == gold["counts"]["experiments"]
    for record in records:
        assert record["paperId"], record
        assert record["entry"], "adapter names the entryLabel field 'entry'"
        assert isinstance(record["conditions"], dict)
        assert set(record["conditions"]) == {"temperature", "time", "solvent", "concentration"}
        assert isinstance(record["yields"], list) and record["yields"]
        assert record["source"] == "gold-seed"
    # Every gold experiment carries the mandated keys, including the evidence spans kept out of the
    # model's view.
    for experiment in gold["experiments"]:
        for key in ("paperId", "entryLabel", "conditions", "productRows", "status", "flags", "evidenceSpans"):
            assert key in experiment, (experiment.get("paperId"), key)
        assert experiment["status"] == "annotated_reference"
        assert experiment["conditions"]["concentration"] is None
        assert experiment["productRows"][0]["yield"]["raw"]


def test_builder_is_idempotent(tmp_path):
    src = source_dir()
    out_a = tmp_path / "a" / "chemu"
    out_b = tmp_path / "b" / "chemu"
    manifest_a = tmp_path / "a" / "manifests"
    manifest_b = tmp_path / "b" / "manifests"
    for out_dir, manifest_dir in ((out_a, manifest_a), (out_b, manifest_b)):
        subprocess.run(
            [
                sys.executable,
                str(BUILDER),
                "--source",
                str(src),
                "--out",
                str(out_dir),
                "--manifests",
                str(manifest_dir),
            ],
            check=True,
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
    assert sha256_file(out_a / "gold-seed.json") == sha256_file(out_b / "gold-seed.json")
    assert sha256_file(out_a / "split.json") == sha256_file(out_b / "split.json")
    assert sha256_file(out_a / "legend.json") == sha256_file(out_b / "legend.json")
    # And the committed fixture is exactly what the builder produces.
    assert sha256_file(out_a / "gold-seed.json") == sha256_file(FIXTURE / "gold-seed.json")
    for tier in ("dev", "release"):
        assert sha256_file(manifest_a / f"chemu-{tier}.json") == sha256_file(
            MANIFEST_DIR / f"chemu-{tier}.json"
        )


def test_split_is_frozen_and_tiers_are_disjoint():
    split = load(FIXTURE / "split.json")
    assert split["seed"] == 20261203
    dev = {paper_id for paper_id in split["dev"]["paperIds"]}
    release = {paper_id for paper_id in split["release"]["paperIds"]}
    assert dev and release
    assert dev.isdisjoint(release)
    assert dev | release == {f"chemu-{source_id}" for source_id in split["dev"]["ids"] + split["release"]["ids"]}
    # ids 0-7 dev, 8-23 release, exactly as frozen.
    assert split["dev"]["ids"] == [f"{index:04d}" for index in range(8)]
    assert split["release"]["ids"] == [f"{index:04d}" for index in range(8, 24)]


def test_every_source_file_exists_and_matches_its_recorded_sha256():
    legend = load(FIXTURE / "legend.json")
    corpus_sha = legend["corpusSha256"]
    assert len(corpus_sha) == legend["counts"]["papersSelected"] == 24
    for paper_id, expected in corpus_sha.items():
        path = FIXTURE / "source" / f"{paper_id}.txt"
        assert path.is_file(), path
        assert sha256_file(path) == expected, paper_id


@pytest.mark.parametrize("tier", ["dev", "release"])
def test_manifest_tasks_are_contract_valid_and_meta_is_complete(tier):
    manifest = load(MANIFEST_DIR / f"chemu-{tier}.json")
    assert manifest["tier"] == tier
    assert manifest["status"] == "declared"
    assert manifest["seed"] == 20261203
    assert manifest["taskCount"] == len(manifest["tasks"])
    assert manifest["sourceAvailableSummary"]["tasksWithoutSource"] == 0
    assert len(manifest["taskMeta"]) == manifest["taskCount"]

    for task in manifest["tasks"]:
        assert validate.validate_task_spec(task) == [], task.get("taskId")
        assert task["kind"] == "extract_text"
        assert task["inputs"][0]["role"] == "text"
        assert task["constraints"]["requireEvidence"] is True
        assert task["constraints"]["allowNetwork"] is False
        task_id = task["taskId"]
        meta = manifest["taskMeta"][task_id]
        assert meta["goldRef"] == "benchmark/fixtures/chemu/gold-seed.json"
        assert meta["sourceSha256"] == task["inputs"][0]["sha256"]
        assert task["paperId"] in task["inputs"][0]["path"]
        assert task["goal"].startswith("Extract the reported experiment(s)")
        assert "never invent" in task["goal"].lower()

    # dev and release never overlap on tasks.
    dev_ids = {task["taskId"] for task in load(MANIFEST_DIR / "chemu-dev.json")["tasks"]}
    release_ids = {task["taskId"] for task in load(MANIFEST_DIR / "chemu-release.json")["tasks"]}
    assert dev_ids.isdisjoint(release_ids)


def test_registry_parses_with_required_fields_for_all_four_datasets():
    registry = load(REGISTRY_PATH)
    assert registry["schemaVersion"]
    assert registry["generatedAt"].endswith("Z")
    assert registry["generatedBy"]
    assert registry["policy"]["rawDatabasesCommitted"] is False
    assert registry["policy"]["referenceAnswersCommitted"] is False

    datasets = {entry["datasetId"]: entry for entry in registry["datasets"]}
    assert EXPECTED_DATASETS <= set(datasets), sorted(datasets)
    for dataset_id, entry in datasets.items():
        missing = REQUIRED_DATASET_FIELDS - set(entry)
        assert not missing, (dataset_id, sorted(missing))
        assert entry["kind"] in {"raw_inputs", "reference_answers", "machine_extraction"}
        assert entry["access"]["status"] in {"available", "blocked", "gated", "streaming"}
        assert entry["access"].get("detail")
        assert entry["licence"].get("id") is not None
        assert entry["referenceConfidence"] in {
            "human_annotated",
            "candidate_gold",
            "machine_extracted",
        }
        assert isinstance(entry["taskTiers"], list)

    # ChEMU: the registry hashes are the hashes actually on disk.
    chemu = datasets["reactionseek-chemu-chemU"]
    assert chemu["referenceConfidence"] == "human_annotated"
    assert chemu["access"]["status"] == "available"
    assert chemu["hashes"]["artifacts"]["benchmark/fixtures/chemu/gold-seed.json"] == sha256_file(
        FIXTURE / "gold-seed.json"
    )
    assert chemu["revision"]["corpusSha256"] == load(FIXTURE / "legend.json")["corpusSha256"]

    # ChemRxn-Bench: blocked with zero samples and explicit enable steps.
    chemrxn = datasets["chemrxn-bench-rxnminer"]
    assert chemrxn["access"]["status"] == "blocked"
    assert chemrxn["access"]["gated"] == "manual"
    assert chemrxn["access"]["samples"] == 0
    assert len(chemrxn["access"]["enableSteps"]) >= 5
    assert chemrxn["referenceOnly"]["countedInAggregates"] is False

    # RxnMiner silver: machine_extracted, never gold, and its access status must match the last
    # measured streaming check (scripts/benchmark/verify_silver_stream.py), whichever way it went.
    silver = datasets["rxnminer-silver-dataset"]
    assert silver["referenceConfidence"] == "machine_extracted"
    attempt = silver["access"]["streamingAttempt"]
    assert attempt["method"] == "python scripts/benchmark/verify_silver_stream.py"
    if silver["access"]["status"] == "streaming":
        assert attempt["result"] == "ok"
        assert attempt["rowsReturned"] >= 1
        assert "selected_examples" in attempt["extractionField"]["topLevelKeys"]
    else:
        assert silver["access"]["status"] == "blocked"
        assert attempt["result"] == "failed"
        assert attempt.get("error")
    # Streaming is metadata-only in both cases: no row content is ever committed.
    assert silver["hashes"]["samplesDownloaded"] == 0

    # Local nitrone corpus: candidate_gold, not source verified.
    rph = datasets["rph-3plus2-local"]
    assert rph["referenceConfidence"] == "candidate_gold"
    assert rph["sourceVerified"] is False
    assert rph["kind"] == "reference_answers"
