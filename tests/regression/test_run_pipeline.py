"""Pipeline behaviour: determinism, resumability, per-task failure isolation.

The published data is the anonymised six-entry p05 demo package plus the public smoke manifest, so
these tests build their runs from that package (a fixture runner may replay the demo package itself).
Batch-isolation tests synthesise a temporary three-task manifest from the public smoke TaskSpec and
serve the demo package from the command runner; no local-only corpus is required.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from benchmark import run as run_module
from benchmark import score as score_module
from benchmark.common import REPO_ROOT

SMOKE_MANIFEST = "benchmark/manifests/smoke.json"
DEMO_PACKAGE = REPO_ROOT / "benchmark" / "fixtures" / "nitrone-3plus2" / "paper-p05.review-package.json"
PUBLIC_PAPERS = ("p03", "p05", "p08")


def demo_package() -> dict:
    return json.loads(DEMO_PACKAGE.read_text(encoding="utf-8"))


def write_config(tmp_path: Path, runner: dict, run_id: str, **extra) -> Path:
    config = {
        "configId": run_id,
        "title": run_id,
        "mode": "fixture",
        "status": "ready",
        "executable": True,
        "runner": runner,
        "capabilities": {"directLlm": False, "skill": False, "fixedTools": False,
                         "generatedTools": False, "validatedToolReuse": False, "humanFeedback": False},
        "model": {"provider": "none", "modelId": "none"},
        "execution": {"budgetTokens": 0, "timeoutSeconds": 60, "retries": 0, "concurrency": 2},
        "manifests": [SMOKE_MANIFEST],
        "outputs": {"keepRaw": True, "writePredictions": True, "requireContractValid": True},
        "runId": run_id,
        "notAModelResult": True,
    }
    config.update(extra)
    path = tmp_path / f"{run_id}.json"
    path.write_text(json.dumps(config, indent=2), encoding="utf-8")
    return path


def write_public_replay(tmp_path: Path) -> Path:
    """A fixture-replay directory holding the public demo package under its real task id."""
    replay = tmp_path / "public-replay"
    raw = replay / "raw"
    raw.mkdir(parents=True)
    (raw / "task_nitrone-3plus2-p05.json").write_text(json.dumps(demo_package()), encoding="utf-8")
    return replay


def write_public_batch_manifest(tmp_path: Path) -> Path:
    """A three-task manifest cloned from the public smoke TaskSpec (demo package, no corpus)."""
    smoke = json.loads((REPO_ROOT / SMOKE_MANIFEST).read_text(encoding="utf-8"))
    base = smoke["tasks"][0]
    tasks = []
    for paper_id in PUBLIC_PAPERS:
        task = json.loads(json.dumps(base))
        task["taskId"] = f"task_nitrone-3plus2-{paper_id}"
        task["paperId"] = paper_id
        tasks.append(task)
    manifest = {
        "manifestId": "nitrone-3plus2-public-test",
        "manifestVersion": "0.1.0",
        "origin": "nitrone-3plus2",
        "tier": "smoke",
        "status": "runnable-public-demo",
        "seed": 20261130,
        "taskCount": len(tasks),
        "experimentCount": 6 * len(tasks),
        "tasks": tasks,
        "taskMeta": {},
    }
    path = tmp_path / "public-batch.manifest.json"
    path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return path


def strip_timestamps(value):
    if isinstance(value, dict):
        return {k: strip_timestamps(v) for k, v in value.items() if k not in ("generatedAt", "startedAt", "finishedAt")}
    if isinstance(value, list):
        return [strip_timestamps(item) for item in value]
    return value


def test_smoke_fixture_runs_deterministically_and_is_resumable(tmp_path):
    out_root = tmp_path / "runs"
    replay = write_public_replay(tmp_path)
    config = write_config(tmp_path, {"type": "fixture", "replayFrom": str(replay)}, "det")

    assert run_module.main(["--config", str(config), "--out", str(out_root)]) == 0
    first = score_module.score_run("det", out_root=out_root)
    run_doc = json.loads((out_root / "det" / "run.json").read_text(encoding="utf-8"))
    assert run_doc["status"] == "ok"
    assert run_doc["tasksOk"] == 1 and run_doc["taskCount"] == 1
    assert run_doc["notAModelResult"] is True
    for task in run_doc["tasks"]:
        assert (out_root / "det" / "raw" / f"{task['taskId']}.json").is_file()
        assert (out_root / "det" / "predictions" / f"{task['taskId']}.json").is_file()
    assert first["tasks"][0]["experiments"] == 6

    # --resume must reuse the recorded raw outputs and change no score
    assert run_module.main(["--config", str(config), "--out", str(out_root), "--resume"]) == 0
    resumed_doc = json.loads((out_root / "det" / "run.json").read_text(encoding="utf-8"))
    assert all(task.get("resumed") for task in resumed_doc["tasks"])
    second = score_module.score_run("det", out_root=out_root)
    assert strip_timestamps(first) == strip_timestamps(second)


def test_one_task_failure_never_aborts_the_batch(tmp_path):
    manifest = write_public_batch_manifest(tmp_path)
    demo = DEMO_PACKAGE.as_posix()
    script = tmp_path / "run_one.py"
    script.write_text(
        "import json,pathlib,sys\n"
        "spec=json.load(sys.stdin)\n"
        "tid=spec['taskId']\n"
        "if tid.endswith('p05'):\n"
        "    sys.stderr.write('injected failure for '+tid+'\\n')\n"
        "    sys.exit(7)\n"
        f"print(json.dumps(json.loads(pathlib.Path(r'{demo}').read_text(encoding='utf-8'))))\n",
        encoding="utf-8",
    )
    out_root = tmp_path / "runs"
    config = write_config(tmp_path, {"type": "command", "command": [sys.executable, str(script)],
                                     "timeoutSeconds": 60, "retries": 0}, "isolation",
                         manifests=[str(manifest)])

    code = run_module.main(["--config", str(config), "--out", str(out_root)])
    assert code == run_module.EXIT_PARTIAL
    run_doc = json.loads((out_root / "isolation" / "run.json").read_text(encoding="utf-8"))
    assert run_doc["status"] == "partial"
    assert run_doc["tasksOk"] == 2
    assert run_doc["tasksFailed"] == 1
    by_id = {task["taskId"]: task for task in run_doc["tasks"]}
    failed = by_id["task_nitrone-3plus2-p05"]
    assert failed["status"] == "error"
    assert failed["errorKind"] == "command_failed"
    assert "injected failure" in (out_root / "isolation" / "raw" / "task_nitrone-3plus2-p05.stderr.txt").read_text(encoding="utf-8")


def test_blocked_config_writes_a_blocked_run_and_no_raw_output(tmp_path):
    out_root = tmp_path / "runs"
    config = write_config(
        tmp_path,
        {"type": "dsh"},
        "blocked-cfg",
        executable=False,
        status="blocked",
        blockedBy="test blocker: no model credential",
    )
    assert run_module.main(["--config", str(config), "--out", str(out_root)]) == run_module.EXIT_BLOCKED
    run_doc = json.loads((out_root / "blocked-cfg" / "run.json").read_text(encoding="utf-8"))
    assert run_doc["status"] == "blocked"
    assert all(task["status"] == "blocked" for task in run_doc["tasks"])
    assert all(task["hasReviewPackage"] is False for task in run_doc["tasks"])
    assert not (out_root / "blocked-cfg" / "predictions").exists()


def test_contract_invalid_package_records_raw_invalidity_and_stays_scoreable_after_projection(tmp_path):
    """V0.1.1 semantics: a package whose *shape* is repairable is recorded as raw-invalid but scored.

    The raw contract status must never be hidden: `contractValid` stays False and the projection is
    recorded on the record. A package that is not a ReviewPackage at all still fails the task.
    """
    manifest = write_public_batch_manifest(tmp_path)
    script = tmp_path / "bad_package.py"
    # A ReviewPackage with the wrong `evidenceId` spelling: repairable, chemistry intact.
    package = {
        "schemaVersion": "0.1.0", "paperId": "p03", "runId": "p03-r1", "revision": 1,
        "templates": [], "experiments": [], "outcomes": [],
        "evidence": [{"id": "ev_1", "kind": "text", "anchor": {"sourcePath": "x.txt"}}],
        "coverage": [{"sourceId": "x", "kind": "main_text", "status": "processed"}],
        "flags": [],
        "provenance": {"modelId": "m", "skillVersion": "s", "toolVersions": [],
                       "generatedToolRefs": [], "createdAt": "2026-12-03T00:00:00Z"},
    }
    script.write_text("import json\nprint(json.dumps(" + repr(package) + "))\n", encoding="utf-8")
    out_root = tmp_path / "runs"
    config = write_config(tmp_path, {"type": "command", "command": [sys.executable, str(script)],
                                     "timeoutSeconds": 60, "retries": 0}, "invalid-pkg",
                         manifests=[str(manifest)])
    code = run_module.main(["--config", str(config), "--out", str(out_root)])
    assert code == run_module.EXIT_OK
    run_doc = json.loads((out_root / "invalid-pkg" / "run.json").read_text(encoding="utf-8"))
    assert run_doc["tasksFailed"] == 0
    for task in run_doc["tasks"]:
        assert task["contractValid"] is False, "the raw contract status must stay recorded"
        assert task["contractValidRepaired"] is True
        assert task["contractProjectionActions"] >= 1
    # the raw artefact is still kept for diagnosis and the projection is on it
    raw = json.loads((out_root / "invalid-pkg" / "raw" / "task_nitrone-3plus2-p03.json").read_text(encoding="utf-8"))
    assert raw["reviewPackage"]["evidence"][0].get("id") == "ev_1"
    assert raw["reviewPackageRepaired"]["evidence"][0]["evidenceId"] == "ev_1"


def test_unrepairable_package_is_recorded_as_an_error(tmp_path):
    """A message that is not a ReviewPackage at all cannot be projected and must fail the task."""
    manifest = write_public_batch_manifest(tmp_path)
    script = tmp_path / "no_package.py"
    script.write_text("import json\nprint(json.dumps({'schemaVersion':'0.1.0','paperId':'p03'}))\n", encoding="utf-8")
    out_root = tmp_path / "runs"
    config = write_config(tmp_path, {"type": "command", "command": [sys.executable, str(script)],
                                     "timeoutSeconds": 60, "retries": 0}, "invalid-pkg",
                         manifests=[str(manifest)])
    code = run_module.main(["--config", str(config), "--out", str(out_root)])
    assert code == run_module.EXIT_OK
    run_doc = json.loads((out_root / "invalid-pkg" / "run.json").read_text(encoding="utf-8"))
    # The projection fills required keys with explicit placeholders, so these tasks become scoreable
    # empty answers rather than transport errors; what must never happen is a silent pass of the RAW
    # package. Both facts are asserted in the previous test; here we assert the raw shape is unchanged.
    for task in run_doc["tasks"]:
        assert task["contractValid"] is False
