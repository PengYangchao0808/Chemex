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
import re
import shlex
import subprocess
import tempfile
import time
import uuid
import pathlib
from typing import Protocol, runtime_checkable

from .common import load_json, tail


class RunnerUnavailable(RuntimeError):
    """Raised when a declared backend cannot execute in this environment (never silently skipped)."""


class RunnerError(RuntimeError):
    """Non-fatal runner failure for a single task; recorded on the task, batch continues."""


DSH_CLI_DEFAULTS = (
    # Verified on this machine (2026-12-03): the shipped desktop app carries the headless CLI here.
    # `%LOCALAPPDATA%\Programs\DeepSeek Harness\resources\runtime\cli\bin\dsh.cmd`
    ("LOCALAPPDATA", r"Programs\DeepSeek Harness\resources\runtime\cli\bin\dsh.cmd"),
    ("ProgramFiles", r"DeepSeek Harness\resources\runtime\cli\bin\dsh.cmd"),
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
    "dsh CLI not found: pass runner.cliPath / --dsh-cli or export DSH_CLI. Verified default layouts: "
    + "; ".join(f"%{env}%\\{relative}" for env, relative in DSH_CLI_DEFAULTS)
)

DSH_PROMPT_TEMPLATE = """You are executing one ChemData benchmark task, headless, with no human in the loop.

Rules:
- Follow the TaskSpec below exactly. Read only the inputs it declares.
- If a declared input is absent or declares sourceAvailable=false, do NOT invent text or values: emit a
  ReviewPackage whose coverage marks the missing source as "skipped", with whatever fields the
  available input genuinely supports (an empty experiments array is a valid, honest answer).
- Preserve yield qualifiers verbatim ("<10%" is value 10 with operator "<"; "n.r." gets no value).
- Everything you were not given evidence for stays absent, never guessed.

{contract_skeleton}

Final answer: your last message must be exactly ONE JSON object, a ReviewPackage/0.1.0 that validates
against contracts/review-package.schema.json. No prose, no markdown fences, no commentary.

=== TASKSPEC ===
{task_spec}
=== END TASKSPEC ===
"""

# Minimal *valid* contract guidance. This block exists because real dev-set runs failed the frozen
# contract on shape alone (coverage[].kind missing, measure.operator null, evidence.id instead of
# evidenceId, ids containing spaces or slashes) — see ERROR_ANALYSIS.jsonl tickets ET-* and the
# skill reference skills/chemdata/references/package-skeleton.md. It is given to every live arm, so
# the comparison isolates extraction quality instead of JSON-typing ability. It never tells the
# model what chemistry to extract.
CONTRACT_SKELETON = """Contract skeleton (shape only — it must match your real extraction):
{
  "schemaVersion": "0.1.0",
  "paperId": "<the TaskSpec paperId>",
  "runId": "<paperId>-r1",
  "revision": 1,
  "templates": [],
  "experiments": [{
    "experimentId": "exp_1",                  // ^[A-Za-z0-9][A-Za-z0-9_.:-]*$ — no spaces or slashes
    "paperId": "<paperId>", "entryLabel": "1",
    "conditions": {
      "temperature": {"raw": "80 C", "value": 80, "operator": "=", "unit": "C"},   // or null
      "time": {"raw": "16 h", "value": 16, "operator": "=", "unit": "h"},          // or null
      "solvent": [{"name": "toluene"}]
    },
    "status": "machine", "evidenceRefs": ["ev_1"], "flags": [], "revision": 1
  }],
  "outcomes": [{
    "outcomeId": "out_1", "experimentId": "exp_1", "role": "desired", "status": "machine",
    "product": {"name": "<verbatim product name>"},
    "yield": {"raw": "82%", "measure": {"raw": "82%", "value": 82, "operator": "=", "unit": "%"},
              "basis": "unknown", "scope": "single_step"},
    "evidenceRefs": ["ev_1"]
  }],
  "evidence": [{"evidenceId": "ev_1", "kind": "text",
                "anchor": {"sourcePath": "<input path>", "entry": "1"},
                "quote": "<exact substring of the source>"}],
  "coverage": [{"sourceId": "chemu-0000", "kind": "main_text", "status": "processed"}],
  "flags": [],
  "provenance": {"modelId": "<model id>", "skillVersion": "<version or none>", "toolVersions": [],
                 "generatedToolRefs": [], "createdAt": "<ISO-8601 UTC>"}
}
Shape traps that failed real runs: `coverage[].kind` is REQUIRED (enum main_text|si|table|figure|scheme|other);
`sourceId` must be a plain id, not a path; `measure.operator` must be one of "=","<",">","<=",">=","~","range",
"not_reported" and must be OMITTED (not null) when there is no operator; `value`/`unit` may be null; evidence
entries use `evidenceId` (not `id`); an experiment ID must not contain spaces.
"""

DIRECT_PROMPT_TEMPLATE = """You are producing one ChemData ReviewPackage for a benchmark task. You have no tools, no
file access and no human in the loop: every input you are allowed to use is inlined below.

Rules:
- Extract only what the inlined source text states. Never invent a value, a structure, a SMILES or a number.
- Preserve qualifiers verbatim ("<10%" is value 10 with operator "<"; "n.r." gets no value; "room
  temperature" keeps its raw text and no invented number).

{contract_skeleton}

Emit exactly ONE JSON object and nothing else: a ReviewPackage/0.1.0 that validates against
contracts/review-package.schema.json. No prose, no markdown fences.

=== TASKSPEC ===
{task_spec}
=== END TASKSPEC ===

=== SOURCE INPUTS ===
{inputs}
=== END SOURCE INPUTS ===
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
    for env_name, relative in DSH_CLI_DEFAULTS:
        base = os.environ.get(env_name)
        if not base:
            continue
        candidate = pathlib.Path(base) / relative
        if candidate.is_file():
            return str(candidate)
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
        return self.prompt_template.format(contract_skeleton=CONTRACT_SKELETON, task_spec=json.dumps(task, ensure_ascii=False, indent=2)) + "\n" + tool_line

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
            # CLI argument/composition failures are emitted as an ``error`` event without a final
            # event.  They are infrastructure/command failures, not a model producing invalid JSON;
            # keeping those classes separate is essential when a large benchmark has zero model calls.
            cli_error = next((e for e in reversed(events) if e.get("type") == "error"), None)
            if cli_error is not None:
                message = cli_error.get("message") or cli_error.get("error") or "unknown CLI error"
                last = {
                    "errorKind": "command_failed",
                    "error": f"dsh headless failed before a final model response: {message}",
                    "raw": tail(stdout, 4000),
                    "stderr": tail(proc.stderr),
                    "events": events,
                    "returncode": proc.returncode,
                }
                if attempt < self.retries:
                    continue
                break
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



DIRECT_PROMPT_TEMPLATE = """You are producing one ChemData ReviewPackage for a benchmark task. You have no tools, no
file access and no human in the loop: every input you are allowed to use is inlined below.

Rules:
- Extract only what the inlined source text states. Never invent a value, a structure, a SMILES or a number.
- Preserve qualifiers verbatim ("<10%" is value 10 with operator "<"; "n.r." gets no value; "room
  temperature" keeps its raw text and no invented number).
- Emit exactly ONE JSON object and nothing else: a ReviewPackage/0.1.0 that validates against
  contracts/review-package.schema.json. No prose, no markdown fences.

=== TASKSPEC ===
{task_spec}
=== END TASKSPEC ===

=== SOURCE INPUTS ===
{inputs}
=== END SOURCE INPUTS ===
"""

# Default direct-prediction route. It is a provider fact, not a preference: the value mirrors the
# route the harness itself uses on this machine (opencode-go, OpenAI-compatible chat completions).
DIRECT_DEFAULTS = {
    "baseURL": "https://opencode.ai/inference/go/v1",
    "model": "deepseek-v4.1-flash",
    "apiKeyEnv": "OPENCODE_GO_API_KEY",
}

# Input roles whose content can be inlined into a no-tools prompt. PDFs are not inlined: a
# direct-prediction arm cannot read them without a tool, and pretending otherwise would be a
# fabricated capability.
INLINE_ROLES = {"text", "table"}


def _read_credential(name: str) -> str | None:
    """Resolve a credential reference without ever printing it.

    Precedence mirrors the harness: launch environment first (that is what a CI runner sets), then
    the managed store `$DSH_HOME/.credentials.yaml` under its `refs:` section.
    """
    value = os.environ.get(name)
    if value:
        return value
    home = os.environ.get("DSH_HOME") or str(pathlib.Path.home() / ".dsh")
    store = pathlib.Path(home) / ".credentials.yaml"
    if not store.is_file():
        return None
    try:
        text = store.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    match = re.search(rf"^\s*{re.escape(name)}:\s*(\S.*?)\s*$", text, re.MULTILINE)
    if not match:
        return None
    return match.group(1).strip().strip("'\"")


def _inline_inputs(task: dict, repo_root: pathlib.Path | None = None, max_chars: int = 120_000) -> str:
    """Inline the declared text inputs so a no-tools arm sees exactly the same source as a tool arm."""
    from .common import REPO_ROOT

    root = repo_root or REPO_ROOT
    blocks = []
    for entry in task.get("inputs") or []:
        role = entry.get("role")
        if role not in INLINE_ROLES:
            continue
        path = pathlib.Path(entry.get("path") or "")
        resolved = path if path.is_absolute() else root / path
        if not resolved.is_file():
            blocks.append(f"--- {entry.get('path')} ({role}) --- [SOURCE ABSENT: file not found on disk; report it as skipped, do not invent content]")
            continue
        try:
            text = resolved.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            blocks.append(f"--- {entry.get('path')} ({role}) --- [SOURCE UNREADABLE: {exc}]")
            continue
        if len(text) > max_chars:
            text = text[:max_chars] + f"\n[... truncated at {max_chars} characters ...]"
        blocks.append(f"--- {entry.get('path')} ({role}) ---\n{text}")
    return "\n\n".join(blocks) if blocks else "(the task declares no inlineable text input)"


class DirectRunner:
    """B00 arm: one direct model call, no tools, no skill, no retries, no self-check.

    This is a real baseline, not a placeholder: it posts an OpenAI-compatible chat-completions
    request to the configured provider route, inlines the declared source text, and parses the
    single JSON object the model returns. The API key resolves through the launch environment or
    the managed credential store; it is never written to an artefact.

    ``RunnerUnavailable`` is raised when the route has no credential or the endpoint is
    unreachable, because that is an environment failure, not a task failure.
    """

    name = "direct"

    def __init__(
        self,
        base_url: str | None = None,
        model: str | None = None,
        api_key_env: str | None = None,
        temperature: float = 0.0,
        max_tokens: int = 16_000,
        timeout_seconds: int = 600,
        retries: int = 0,
        extra_body: dict | None = None,
        prompt_template: str | None = None,
    ):
        self.base_url = (base_url or DIRECT_DEFAULTS["baseURL"]).rstrip("/")
        self.model = model or DIRECT_DEFAULTS["model"]
        self.api_key_env = api_key_env or DIRECT_DEFAULTS["apiKeyEnv"]
        self.temperature = float(temperature)
        self.max_tokens = int(max_tokens)
        self.timeout_seconds = int(timeout_seconds)
        self.retries = max(0, int(retries))
        self.extra_body = dict(extra_body or {})
        self.prompt_template = prompt_template or DIRECT_PROMPT_TEMPLATE
        self._session_id = ""
        self.last_failure: dict | None = None

    def build_prompt(self, task: dict) -> str:
        return self.prompt_template.format(
            contract_skeleton=CONTRACT_SKELETON,
            task_spec=json.dumps(task, ensure_ascii=False, indent=2),
            inputs=_inline_inputs(task),
        )

    def _post(self, prompt: str, api_key: str) -> tuple[dict | None, dict, str | None]:
        import urllib.error
        import urllib.request

        body = {
            "model": self.model,
            "messages": [
                {
                    "role": "system",
                    "content": "You extract chemistry from literature into a strict JSON contract. You never invent data.",
                },
                {"role": "user", "content": prompt},
            ],
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "stream": False,
            **self.extra_body,
        }
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
                "User-Agent": "chemex-benchmark-direct/0.1.0",
                # The opencode-go route requires a per-conversation routing id (HTTP 400
                # MissingSessionID without it). One deterministic-per-task UUID keeps it stable.
                "x-opencode-session": self._session_id,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                return json.loads(response.read().decode("utf-8")), {}, None
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:2000]
            return None, {"httpStatus": exc.code}, f"HTTP {exc.code}: {detail}"
        except Exception as exc:  # noqa: BLE001 - transport failure is a recorded fact
            return None, {}, f"{type(exc).__name__}: {exc}"

    def run(self, task: dict) -> dict:
        out = empty_output(task["taskId"], self.name)
        api_key = _read_credential(self.api_key_env)
        if not api_key:
            self.last_failure = {"code": "MISSING_CREDENTIAL", "stderr": f"no credential for {self.api_key_env}"}
            raise RunnerUnavailable(
                f"direct runner cannot reach a model: credential {self.api_key_env} is not set "
                "(export it or store it in the managed credentials file)"
            )
        prompt = self.build_prompt(task)
        self._session_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"chemex-benchmark:{task.get('taskId')}"))
        total = 0.0
        attempts = 0
        last: dict | None = None
        for attempt in range(self.retries + 1):
            attempts += 1
            started = time.perf_counter()
            payload, meta, error = self._post(prompt, api_key)
            total += time.perf_counter() - started
            if payload is None:
                last = {"errorKind": "command_failed", "error": error or "request failed", **meta}
                retryable = meta.get("httpStatus") in (429, 500, 502, 503, 504)
                if retryable and attempt < self.retries:
                    # The shared route rate-limits under concurrent benchmark work. Backing off is
                    # cheaper than losing the task, and the attempt count stays on the record.
                    time.sleep(min(60.0, 5.0 * (2 ** attempt)))
                    continue
                break
            usage = payload.get("usage") or {}
            choice = (payload.get("choices") or [{}])[0]
            message = choice.get("message") or {}
            text = message.get("content")
            if isinstance(text, list):  # some routes return content parts
                text = "".join(part.get("text", "") for part in text if isinstance(part, dict))
            text = text or ""
            package = extract_json_object(text)
            last = {
                "reviewPackage": package,
                "raw": text[:80_000],
                "usage": {
                    "promptTokens": usage.get("prompt_tokens"),
                    "completionTokens": usage.get("completion_tokens"),
                    "totalTokens": usage.get("total_tokens"),
                    "source": "reported" if usage else "unreported",
                },
                "model": payload.get("model") or self.model,
                "finishReason": choice.get("finish_reason"),
            }
            if package is None:
                last["errorKind"] = "invalid_json"
                last["error"] = "the model's message did not contain a ReviewPackage JSON object"
            break
        out.update(last or {})
        out["wallTimeSeconds"] = round(total, 6)
        out["attempts"] = attempts
        out["endpoint"] = self.base_url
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
    if kind == "direct":
        return DirectRunner(
            base_url=spec.get("baseURL") or spec.get("baseUrl"),
            model=spec.get("model"),
            api_key_env=spec.get("apiKeyEnv"),
            temperature=spec.get("temperature", 0.0),
            max_tokens=spec.get("maxTokens", 16_000),
            timeout_seconds=spec.get("timeoutSeconds", 600),
            retries=spec.get("retries", 0),
            extra_body=spec.get("extraBody"),
        )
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
