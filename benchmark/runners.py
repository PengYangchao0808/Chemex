"""AgentRunner protocol and the three backends required by the benchmark brief.

Every runner takes a contract-valid ``TaskSpec`` dict and returns a *run output* dict::

    {
      "taskId": "task_nitrone-3plus2-p05",
      "runner": "fixture" | "command" | "dsh",
      "reviewPackage": {...} | None,      # ReviewPackage/0.1.0 or None when the run produced nothing
      "raw": "..." | None,                # verbatim stdout / raw model text when available
      "usage": {"promptTokens": int|None, "completionTokens": int|None,
                "totalTokens": int|None, "source": "reported"|"unreported"|"fixture"},
      "trajectory": [ ... ],              # tool/agent trace when the backend can expose one
      "wallTimeSeconds": float,
      "attempts": int,
      "error": str|None,
      "errorKind": None|"timeout"|"command_failed"|"invalid_json"|"missing_fixture"|"exception",
      "notes": [str, ...]
    }

The same shape is what ``benchmark/runs/<runId>/raw/<taskId>.json`` stores, so ``FixtureRunner`` can
replay any past run byte-for-byte.  No runner ever invents a ReviewPackage.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import tempfile
import time
import pathlib
from typing import Protocol, runtime_checkable

from .common import load_json, tail


class RunnerUnavailable(RuntimeError):
    """Raised when a declared backend cannot execute in this environment (never silently skipped)."""


class RunnerError(RuntimeError):
    """Non-fatal runner failure for a single task; recorded on the task, batch continues."""


DSH_CLI_DEFAULTS = (
    r"<dsh-install>\resources\runtime\cli\bin\dsh.cmd",
)

# Verified CLI surface (2026-11-30, `dsh.cmd headless --help`):
#   Usage: dsh --profile headless [options] [task...]
#   -            read the task text from stdin
#   --json       newline-delimited run events on stdout instead of the final message
#   --approval-policy ask|never
#   --permission-mode, --session-id, --add-dir
# Emitted event types observed: session, status(turn_start/step_start/step_end/turn_end), final.
# A `final` event carries {"text": <final message>, "reason": {"kind": "error"|...}}.
DSH_UNAVAILABLE_REASON = (
    "dsh CLI not found: pass runner.cliPath / --dsh-cli (not on PATH). Verified default location: "
    + DSH_CLI_DEFAULTS[0]
)

DSH_PROMPT_TEMPLATE = """You are executing one ChemData benchmark task, headless, with no human in the loop.

Rules:
- Follow the TaskSpec below exactly. Read only the inputs it declares.
- If a declared input is absent or declares sourceAvailable=false, do NOT invent text or values: emit a
  ReviewPackage whose coverage marks the missing source as "skipped", with whatever fields the
  available input genuinely supports (an empty experiments array is a valid, honest answer).
- Preserve yield qualifiers verbatim ("<10%" is value 10 with operator "<"; "n.r." gets no value).
- Everything you were not given evidence for stays absent, never guessed.

Final answer: your last message must be exactly ONE JSON object, a ReviewPackage/0.1.0 that validates
against contracts/review-package.schema.json. No prose, no markdown fences, no commentary.

=== TASKSPEC ===
{task_spec}
=== END TASKSPEC ===
"""


def resolve_dsh_cli(cli: str | None = None) -> str | None:
    """Resolve the dsh launcher: explicit value, $DSH_CLI, PATH, then the verified install path."""
    import shutil

    for candidate in (cli, os.environ.get("DSH_CLI")):
        if candidate and pathlib.Path(candidate).is_file():
            return str(pathlib.Path(candidate))
    found = shutil.which("dsh")
    if found:
        return found
    for candidate in DSH_CLI_DEFAULTS:
        if pathlib.Path(candidate).is_file():
            return candidate
    return None


def _iter_json_events(text: str) -> list[dict]:
    events, unparsed = [], 0
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            unparsed += 1
            continue
        if isinstance(value, dict):
            events.append(value)
        else:
            unparsed += 1
    return events


def _usage_from_events(events: list[dict]) -> dict:
    """Best-effort token usage from run events; 'unreported' when the CLI does not report it."""
    prompt = completion = total = None

    def _dig(node) -> None:
        nonlocal prompt, completion, total
        if isinstance(node, dict):
            for key, value in node.items():
                lowered = key.lower()
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    if lowered in ("prompttokens", "prompt_tokens", "inputtokens", "input_tokens"):
                        prompt = int(value)
                    elif lowered in ("completiontokens", "completion_tokens", "outputtokens", "output_tokens"):
                        completion = int(value)
                    elif lowered in ("totaltokens", "total_tokens"):
                        total = int(value)
                elif isinstance(value, (dict, list)):
                    _dig(value)
        elif isinstance(node, list):
            for item in node:
                _dig(item)

    _dig(events)
    if total is None and (prompt is not None or completion is not None):
        total = (prompt or 0) + (completion or 0)
    return {
        "promptTokens": prompt,
        "completionTokens": completion,
        "totalTokens": total,
        "source": "reported" if total is not None else "unreported",
    }


def extract_json_object(text: str, required_keys: tuple[str, ...] = ("schemaVersion", "paperId")) -> dict | None:
    """Pull the last balanced JSON object out of a model message (handles stray prose / code fences)."""
    if not text:
        return None
    decoder = json.JSONDecoder()
    stripped = text.strip()
    for candidate in (stripped, stripped.strip("`").strip()):
        try:
            value = json.loads(candidate)
        except json.JSONDecodeError:
            value = None
        if isinstance(value, dict) and all(k in value for k in required_keys):
            return value
    best = None
    index = text.find("{")
    while index != -1:
        try:
            value, end = decoder.raw_decode(text, index)
        except json.JSONDecodeError:
            index = text.find("{", index + 1)
            continue
        if isinstance(value, dict) and all(k in value for k in required_keys):
            best = value
            index = text.find("{", end)
        else:
            index = text.find("{", index + 1)
    return best


class DshRunner:
    """Run one TaskSpec through the DeepSeek Harness headless CLI.

    Verified invocation (2026-11-30)::

        <cli> headless --json --approval-policy never -

    The TaskSpec is rendered into the prompt and written to stdin; the prompt requires the final
    message to be a single ReviewPackage JSON object, which is parsed out of the ``final`` event.
    Prose around the object is tolerated, but an honest no-answer (empty final text) is recorded as an
    error, never turned into a fabricated package.

    Timeout/retry are enforced here; every stderr byte and all NDJSON events are kept as artefacts.
    ``RunnerUnavailable`` is raised when the CLI itself is missing or the model route cannot be reached
    (for example MISSING_CREDENTIAL), because that is an environment failure, not a task failure.
    """

    name = "dsh"

    def __init__(
        self,
        cli: str | None = None,
        profile: str = "headless",
        timeout_seconds: int = 1800,
        retries: int = 0,
        approval_policy: str = "never",
        cwd: str | os.PathLike | None = None,
        env: dict | None = None,
        extra_args: list[str] | None = None,
        prompt_template: str | None = None,
    ):
        self.cli = cli
        self.profile = profile
        self.timeout_seconds = int(timeout_seconds)
        self.retries = max(0, int(retries))
        self.approval_policy = approval_policy
        self.cwd = cwd
        self.env = env or {}
        self.extra_args = list(extra_args or [])
        self.prompt_template = prompt_template or DSH_PROMPT_TEMPLATE
        # Verbatim evidence of the last environment failure, so run.py can keep it as an artefact.
        self.last_failure: dict | None = None

    def command(self) -> list[str]:
        cli = resolve_dsh_cli(self.cli)
        if cli is None:
            raise RunnerUnavailable(DSH_UNAVAILABLE_REASON)
        return [
            cli,
            "headless",
            "--json",
            "--approval-policy",
            self.approval_policy,
            *self.extra_args,
            "-",
        ]

    def build_prompt(self, task: dict) -> str:
        tools = (task.get("constraints") or {}).get("toolsAllowed") or []
        tool_line = (
            "Allowed tools for this task: " + ", ".join(tools) + ".\n" if tools else "No specialised tools are declared for this task.\n"
        )
        return self.prompt_template.format(task_spec=json.dumps(task, ensure_ascii=False, indent=2)) + "\n" + tool_line

    def run(self, task: dict) -> dict:
        out = empty_output(task["taskId"], self.name)
        command = self.command()  # may raise RunnerUnavailable
        prompt = self.build_prompt(task)
        out["command"] = command
        total = 0.0
        attempts = 0
        last = None
        for attempt in range(self.retries + 1):
            attempts += 1
            started = time.perf_counter()
            env = dict(os.environ)
            env.update(self.env)
            try:
                proc = subprocess.run(
                    command,
                    input=prompt,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=self.timeout_seconds,
                    cwd=str(self.cwd) if self.cwd else None,
                    env=env,
                )
            except subprocess.TimeoutExpired as exc:
                total += time.perf_counter() - started
                last = {
                    "errorKind": "timeout",
                    "error": f"dsh headless exceeded {self.timeout_seconds}s",
                    "raw": tail(exc.stdout if isinstance(exc.stdout, str) else None),
                    "stderr": tail(exc.stderr if isinstance(exc.stderr, str) else None),
                }
                continue
            except OSError as exc:
                total += time.perf_counter() - started
                raise RunnerUnavailable(f"could not start dsh CLI {command[0]!r}: {exc}") from exc
            total += time.perf_counter() - started
            stdout = proc.stdout or ""
            events = _iter_json_events(stdout)
            final = next((e for e in reversed(events) if e.get("type") == "final"), {})
            reason = (final.get("reason") or {}) if isinstance(final, dict) else {}
            error = reason.get("error") if isinstance(reason, dict) else None
            if isinstance(error, dict) and error.get("message"):
                code = error.get("code") or ""
                self.last_failure = {
                    "stderr": tail(proc.stderr),
                    "raw": tail(stdout, 8000),
                    "events": events,
                    "returncode": proc.returncode,
                    "code": code,
                }
                if code in ("MISSING_CREDENTIAL", "NO_MODEL", "PROVIDER_UNAVAILABLE"):
                    raise RunnerUnavailable(f"dsh headless cannot reach a model: {error.get('message')} (code {code})")
                last = {
                    "errorKind": "command_failed",
                    "error": f"dsh headless reported {code or reason.get('kind')}: {error.get('message')}",
                    "raw": tail(stdout, 4000),
                    "stderr": tail(proc.stderr),
                    "events": events,
                }
                continue
            if proc.returncode != 0 and not events:
                last = {
                    "errorKind": "command_failed",
                    "error": f"dsh headless exited {proc.returncode}",
                    "raw": tail(stdout, 4000),
                    "stderr": tail(proc.stderr),
                }
                continue
            text = final.get("text") if isinstance(final, dict) else None
            if not isinstance(text, str) or not text.strip():
                text = "\n".join(
                    e["text"] for e in events if isinstance(e.get("text"), str) and e.get("type") not in ("final",)
                )
            package = extract_json_object(text)
            last = {
                "reviewPackage": package,
                "raw": text or tail(stdout, 4000),
                "stderr": tail(proc.stderr),
                "events": events,
                "trajectory": events,
                "sessionId": final.get("sessionId") if isinstance(final, dict) else None,
                "returncode": proc.returncode,
            }
            if package is None:
                last["errorKind"] = "invalid_json"
                last["error"] = "the model's final message did not contain a ReviewPackage JSON object"
            break
        out.update(last or {})
        out["wallTimeSeconds"] = round(total, 6)
        out["attempts"] = attempts
        if out.get("reviewPackage") is not None:
            out["usage"] = _usage_from_events(out.get("events") or [])
            out["trajectory"] = [
                {k: v for k, v in event.items() if k in ("type", "phase", "turn", "step", "reason", "sessionId")}
                for event in (out.get("events") or [])
            ]
        return out



def empty_output(task_id: str, runner_name: str) -> dict:
    return {
        "taskId": task_id,
        "runner": runner_name,
        "reviewPackage": None,
        "raw": None,
        "usage": {"promptTokens": None, "completionTokens": None, "totalTokens": None, "source": "unreported"},
        "trajectory": [],
        "wallTimeSeconds": 0.0,
        "attempts": 0,
        "error": None,
        "errorKind": None,
        "notes": [],
    }


@runtime_checkable
class AgentRunner(Protocol):
    name: str

    def run(self, task: dict) -> dict:  # pragma: no cover - protocol
        ...


class FixtureRunner:
    """Replay recorded raw outputs from ``<replay_dir>/raw/<taskId>.json``.

    Replaying a finished run directory (``benchmark/runs/<runId>``) must produce scores identical to
    the original run; that is the reproducibility contract.  A file may be either a full run output
    (as written by ``run.py``) or a bare ReviewPackage (convenience for hand-made fixtures).
    """

    name = "fixture"

    def __init__(self, replay_dir, strict: bool = False):
        self.replay_dir = pathlib.Path(replay_dir)
        self.strict = strict

    def _candidates(self, task_id: str) -> list[pathlib.Path]:
        return [
            self.replay_dir / "raw" / f"{task_id}.json",
            self.replay_dir / f"{task_id}.json",
        ]

    def run(self, task: dict) -> dict:
        task_id = task["taskId"]
        out = empty_output(task_id, self.name)
        started = time.perf_counter()
        path = next((p for p in self._candidates(task_id) if p.is_file()), None)
        if path is None:
            out["errorKind"] = "missing_fixture"
            out["error"] = (
                f"no recorded output for {task_id!r} under {self.replay_dir} "
                f"(looked for raw/{task_id}.json and {task_id}.json)"
            )
            out["wallTimeSeconds"] = round(time.perf_counter() - started, 6)
            if self.strict:
                raise RunnerError(out["error"])
            return out
        try:
            payload = load_json(path)
        except (OSError, json.JSONDecodeError) as exc:
            out["errorKind"] = "invalid_json"
            out["error"] = f"recorded output {path} is not valid JSON: {exc}"
            out["wallTimeSeconds"] = round(time.perf_counter() - started, 6)
            return out

        out["notes"].append(f"replayed from {path.as_posix()}")
        if isinstance(payload, dict) and "reviewPackage" in payload:
            for key in ("reviewPackage", "raw", "usage", "trajectory", "wallTimeSeconds", "attempts", "notes"):
                if key in payload and payload[key] is not None:
                    out[key] = payload[key]
            out["notes"] = payload.get("notes") or out["notes"]
            out["recordedFrom"] = payload.get("runner")
        else:
            out["reviewPackage"] = payload
        out["attempts"] = 1
        out["wallTimeSeconds"] = float(out["wallTimeSeconds"] or 0.0)
        return out


class CommandRunner:
    """Run a user-supplied command per task.

    Contract: the TaskSpec JSON is written to the process stdin; a ReviewPackage JSON is expected on
    stdout.  Isolation is process-level only (fresh cwd per task, environment passed through, no
    OS sandbox): a command that opens the network is not prevented, so only trusted commands are
    accepted by ``benchmark/run.py`` (config runner.command, never a manifest).
    """

    name = "command"

    def __init__(
        self,
        command,
        timeout_seconds: int = 600,
        retries: int = 0,
        isolate: bool = True,
        cwd=None,
        env=None,
    ):
        if isinstance(command, str):
            command = shlex.split(command, posix=False)
        if not command:
            raise ValueError("CommandRunner requires a non-empty command")
        self.command = list(command)
        self.timeout_seconds = int(timeout_seconds)
        self.retries = max(0, int(retries))
        self.isolate = isolate
        self.cwd = cwd
        self.env = env

    def _run_once(self, task: dict, workdir) -> tuple[dict, float]:
        started = time.perf_counter()
        payload = json.dumps(task, ensure_ascii=False)
        env = dict(os.environ)
        if self.env:
            env.update(self.env)
        try:
            proc = subprocess.run(
                self.command,
                input=payload,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_seconds,
                cwd=str(workdir),
                env=env,
            )
        except subprocess.TimeoutExpired as exc:
            return (
                {
                    "errorKind": "timeout",
                    "error": f"command exceeded {self.timeout_seconds}s timeout",
                    "raw": tail(exc.stdout if isinstance(exc.stdout, str) else None),
                },
                time.perf_counter() - started,
            )
        except OSError as exc:
            return (
                {"errorKind": "exception", "error": f"could not start command: {exc}"},
                time.perf_counter() - started,
            )
        elapsed = time.perf_counter() - started
        if proc.returncode != 0:
            return (
                {
                    "errorKind": "command_failed",
                    "error": f"command exited {proc.returncode}",
                    "raw": tail(proc.stdout),
                    "stderr": tail(proc.stderr),
                },
                elapsed,
            )
        text = (proc.stdout or "").strip()
        try:
            package = json.loads(text)
        except json.JSONDecodeError as exc:
            return (
                {
                    "errorKind": "invalid_json",
                    "error": f"stdout is not JSON: {exc}",
                    "raw": tail(text),
                    "stderr": tail(proc.stderr),
                },
                elapsed,
            )
        return ({"reviewPackage": package, "raw": text, "stderr": tail(proc.stderr)}, elapsed)

    def run(self, task: dict) -> dict:
        out = empty_output(task["taskId"], self.name)
        total = 0.0
        attempts = 0
        last = None
        for attempt in range(self.retries + 1):
            attempts += 1
            workdir = tempfile.mkdtemp(prefix="chemdata-task-") if self.isolate else (self.cwd or os.getcwd())
            result, elapsed = self._run_once(task, workdir)
            total += elapsed
            last = result
            last["attempts"] = attempts
            if "errorKind" not in result:
                break
        out.update(last)
        out["wallTimeSeconds"] = round(total, 6)
        out["attempts"] = attempts
        if out.get("reviewPackage") is not None:
            out["usage"] = {
                "promptTokens": None,
                "completionTokens": None,
                "totalTokens": None,
                "source": "unreported",
            }
        return out


def build_runner(spec: dict, run_dir: pathlib.Path | None = None) -> AgentRunner:
    """Instantiate a runner from a config ``runner`` block."""
    kind = (spec or {}).get("type")
    if kind == "dsh":
        from .common import REPO_ROOT

        return DshRunner(
            cli=spec.get("cliPath"),
            profile=spec.get("profile", "headless"),
            timeout_seconds=spec.get("timeoutSeconds", 1800),
            retries=spec.get("retries", 0),
            approval_policy=spec.get("approvalPolicy", "never"),
            cwd=spec.get("cwd") or REPO_ROOT,
            env=spec.get("env"),
            extra_args=spec.get("extraArgs"),
        )
    if kind == "fixture":
        replay = spec.get("replayFrom")
        if not replay:
            raise ValueError("fixture runner requires runner.replayFrom")
        base = pathlib.Path(replay)
        if not base.is_absolute():
            from .common import REPO_ROOT

            base = REPO_ROOT / base
        return FixtureRunner(base, strict=bool(spec.get("strict", False)))
    if kind == "command":
        return CommandRunner(
            command=spec.get("command") or [],
            timeout_seconds=spec.get("timeoutSeconds", 600),
            retries=spec.get("retries", 0),
            isolate=spec.get("isolate", True),
        )
    raise ValueError(f"unknown runner type {kind!r} (expected dsh | fixture | command)")
