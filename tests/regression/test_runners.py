"""Runner backends: fixture replay, command isolation/timeout/retry, dsh protocol parsing."""

from __future__ import annotations

import json
import sys

import pytest

from benchmark import runners
from benchmark.common import REPO_ROOT
from tests.regression.corpus import needs_corpus

RECORDED_CLEAN = REPO_ROOT / "benchmark" / "fixtures" / "recorded" / "clean"


def task(task_id: str = "task_nitrone-3plus2-p03") -> dict:
    return {"schemaVersion": "0.1.0", "taskId": task_id, "kind": "extract_paper", "goal": "g", "paperId": "p03",
            "inputs": [{"role": "manifest", "path": "x"}], "constraints": {}, "output": {"contract": "review-package/0.1.0"}}


class TestFixtureRunner:
    @needs_corpus
    def test_replays_a_recorded_output(self):
        runner = runners.FixtureRunner(RECORDED_CLEAN)
        output = runner.run(task())
        assert output["errorKind"] is None
        assert output["reviewPackage"]["paperId"] == "p03"
        assert output["runner"] == "fixture"

    def test_missing_recording_is_an_error_not_a_guess(self):
        runner = runners.FixtureRunner(RECORDED_CLEAN / "does-not-exist")
        output = runner.run(task())
        assert output["errorKind"] == "missing_fixture"
        assert output["reviewPackage"] is None


class TestCommandRunner:
    def test_success_path_round_trips_json(self, tmp_path):
        script = tmp_path / "echo.py"
        script.write_text(
            "import json,sys\n"
            "spec=json.load(sys.stdin)\n"
            "pkg={'schemaVersion':'0.1.0','paperId':spec['paperId'],'runId':'cmd','revision':1,"
            "'templates':[],'experiments':[],'outcomes':[],'evidence':[],'coverage':[],'flags':[],"
            "'provenance':{'modelId':'x','skillVersion':'x','toolVersions':[],'generatedToolRefs':[],"
            "'createdAt':'2026-11-30T00:00:00Z'}}\n"
            "print(json.dumps(pkg))\n",
            encoding="utf-8",
        )
        runner = runners.CommandRunner([sys.executable, str(script)], timeout_seconds=30, retries=0)
        output = runner.run(task())
        assert output["errorKind"] is None
        assert output["reviewPackage"]["paperId"] == "p03"
        assert output["attempts"] == 1

    def test_timeout_is_enforced(self, tmp_path):
        script = tmp_path / "slow.py"
        script.write_text("import time\ntime.sleep(5)\nprint('{}')\n", encoding="utf-8")
        runner = runners.CommandRunner([sys.executable, str(script)], timeout_seconds=1, retries=0)
        output = runner.run(task())
        assert output["errorKind"] == "timeout"

    def test_retries_are_counted(self, tmp_path):
        marker = tmp_path / "attempts.txt"
        script = tmp_path / "flaky.py"
        script.write_text(
            "import pathlib,sys\n"
            f"marker=pathlib.Path(r'{marker}')\n"
            "count=int(marker.read_text()) if marker.exists() else 0\n"
            "marker.write_text(str(count+1))\n"
            "print('{}')\n"
            "sys.exit(1 if count < 1 else 0)\n",
            encoding="utf-8",
        )
        runner = runners.CommandRunner([sys.executable, str(script)], timeout_seconds=30, retries=2)
        output = runner.run(task())
        # first attempt exits 1, second succeeds with '{}' (a contract-invalid package, but the retry worked)
        assert output["attempts"] == 2
        assert output["errorKind"] is None
        assert output["reviewPackage"] == {}


class TestDshRunner:
    def test_prompt_contains_the_taskspec_and_declared_tools(self):
        runner = runners.DshRunner(cli="x")
        spec = task()
        spec["constraints"] = {"toolsAllowed": ["chemdata_chem", "chemdata_task"]}
        prompt = runner.build_prompt(spec)
        assert "task_nitrone-3plus2-p03" in prompt
        assert "chemdata_chem, chemdata_task" in prompt
        assert "ReviewPackage/0.1.0" in prompt

    def test_command_uses_the_verified_cli_surface(self, tmp_path):
        fake = tmp_path / "dsh.cmd"
        fake.write_text("", encoding="utf-8")
        command = runners.DshRunner(cli=str(fake)).command()
        assert command[1:] == ["headless", "--json", "--approval-policy", "never", "-"]

    def test_missing_cli_raises_runner_unavailable(self, monkeypatch):
        import shutil as shutil_module

        monkeypatch.delenv("DSH_CLI", raising=False)
        monkeypatch.setattr(shutil_module, "which", lambda name: None)
        monkeypatch.setattr(runners, "DSH_CLI_DEFAULTS", ())
        runner = runners.DshRunner(cli=r"C:\definitely\not\here\dsh.cmd")
        with pytest.raises(runners.RunnerUnavailable):
            runner.run(task())

    def test_parses_ndjson_events_and_extracts_the_package(self):
        payload = {"schemaVersion": "0.1.0", "paperId": "p03"}
        text = "\n".join(
            json.dumps(event)
            for event in [
                {"type": "session", "sessionId": "s1"},
                {"type": "status", "phase": "turn_start", "turn": 1},
                {"type": "final", "sessionId": "s1", "reason": {"kind": "ok"}, "text": "here you go:\n" + json.dumps(payload) + "\nthanks"},
            ]
        )
        events = runners._iter_json_events(text)
        assert [e["type"] for e in events] == ["session", "status", "final"]
        assert runners.extract_json_object(events[-1]["text"]) == payload

    def test_usage_extraction_from_events(self):
        events = [{"type": "assistant", "usage": {"inputTokens": 12, "outputTokens": 34}}]
        usage = runners._usage_from_events(events)
        assert usage["totalTokens"] == 46
        assert usage["source"] == "reported"
        assert runners._usage_from_events([])["source"] == "unreported"

    def test_model_failure_text_is_not_turned_into_a_package(self):
        assert runners.extract_json_object("") is None
        assert runners.extract_json_object("I could not read the PDF.") is None

    def test_cli_error_event_is_not_mislabelled_as_model_invalid_json(self, tmp_path, monkeypatch):
        from types import SimpleNamespace

        fake = tmp_path / "dsh.cmd"
        fake.write_text("", encoding="utf-8")
        monkeypatch.setattr(
            runners.subprocess,
            "run",
            lambda *args, **kwargs: SimpleNamespace(
                stdout=json.dumps({"type": "error", "message": "unknown option '--patch'"}) + "\n",
                stderr="",
                returncode=1,
            ),
        )
        output = runners.DshRunner(cli=str(fake), retries=0).run(task())
        assert output["errorKind"] == "command_failed"
        assert "unknown option '--patch'" in output["error"]
        assert output["reviewPackage"] is None
