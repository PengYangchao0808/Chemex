#!/usr/bin/env python3
"""V0.1.3 A4 DSH launcher: place ``--patch`` overlays before ``--profile`` and survive non-UTF-8 stdout.

Two measured V0.1.2 defects are repaired here (the V0.1.2 launcher is left untouched):

1. The shipped CLI accepts ``--patch`` only as a *launcher* flag (``dsh --patch X --profile Y``).
   ``benchmark/runners.py`` appends ``runner.extraArgs`` after ``headless``, so the app layer rejected
   the same argv with ``unknown option '--patch'`` and killed the run before any model call.  This
   launcher strips every ``--patch <path>`` pair out of the argv it receives and re-emits the CLI call
   as ``dsh --patch <p1> [--patch <p2>] --profile <name> <app-args...>``.

2. The V0.1.2 launcher wrote the child stdout with the inherited GBK console codec:
   ``UnicodeEncodeError: 'gbk' codec can't encode character '\\xb5'`` killed 6 of 12 B01 tasks after
   the model had already answered (measured in ``v012-B01-dfa-dev20``).  This launcher reconfigures its
   own stdout/stderr to UTF-8 and writes through ``sys.stdout.buffer``, so no task is lost to the
   launcher's console encoding.

Usage (always through the wrapper, which benchmark/runners.py invokes as ``cliPath``)::

    v013-dsh-wrapper.cmd headless --json --approval-policy never --patch <file> -

Evidence: every invocation is appended to ``tmp/v013-integrity/launcher-invocations.jsonl`` with the
observed argv and the actual CLI command, so the ``--patch`` placement is auditable after the run.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
EVIDENCE = REPO / "tmp" / "v013-integrity" / "launcher-invocations.jsonl"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _utf8_streams() -> None:
    """Never let the console codec (GBK on this machine) abort a completed run."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):  # pragma: no cover - non-reconfigurable stream
            pass


def _write_stdout(text: str) -> None:
    data = text.encode("utf-8", errors="replace")
    try:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
    except (AttributeError, ValueError):  # pragma: no cover
        sys.stdout.write(text)


def _write_stderr(text: str) -> None:
    if not text:
        return
    data = text.encode("utf-8", errors="replace")
    try:
        sys.stderr.buffer.write(data)
        sys.stderr.buffer.flush()
    except (AttributeError, ValueError):  # pragma: no cover
        sys.stderr.write(text)


def _resolve_cli() -> Path:
    for candidate in (
        os.environ.get("DSH_CLI"),
        os.environ.get("DSH_CLI_PATH"),
    ):
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    base = os.environ.get("LOCALAPPDATA")
    if base:
        candidate = Path(base) / "Programs" / "DeepSeek Harness" / "resources" / "runtime" / "cli" / "bin" / "dsh.cmd"
        if candidate.is_file():
            return candidate
    raise SystemExit("dsh CLI not found: set DSH_CLI or DSH_CLI_PATH")


def main() -> int:
    _utf8_streams()
    argv = sys.argv[1:]
    patches: list[str] = []
    remaining: list[str] = []
    index = 0
    while index < len(argv):
        if argv[index] == "--patch":
            if index + 1 >= len(argv):
                raise SystemExit("--patch requires a path")
            patches.append(argv[index + 1])
            index += 2
            continue
        remaining.append(argv[index])
        index += 1
    if not remaining:
        raise SystemExit("missing profile")
    profile, app_args = remaining[0], remaining[1:]

    cli = _resolve_cli()
    command: list[str] = [str(cli)]
    for patch in patches:
        command.extend(["--patch", patch])
    command.extend(["--profile", profile, *app_args])

    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    with EVIDENCE.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(
            json.dumps(
                {
                    "observedAt": _utc_now(),
                    "pid": os.getpid(),
                    "profile": profile,
                    "patches": patches,
                    "actualCommand": command,
                    "stdoutEncoding": getattr(sys.stdout, "encoding", None),
                },
                ensure_ascii=False,
            )
            + "\n"
        )

    proc = subprocess.run(
        command,
        cwd=REPO,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    stdout = proc.stdout or ""
    if proc.returncode != 0:
        # A CLI argument/composition failure has no ``final`` event.  Preserve it as one, so the
        # runner records a command failure instead of an opaque "invalid JSON from the model".
        events = []
        for line in stdout.splitlines():
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                events.append(value)
        if events and not any(event.get("type") == "final" for event in events):
            messages = [
                str(event.get("message") or "headless command failed")
                for event in events
                if event.get("type") == "error"
            ]
            final = {
                "type": "final",
                "text": "",
                "reason": {
                    "kind": "error",
                    "error": {
                        "code": "COMMAND_FAILED",
                        "message": "; ".join(messages) or f"dsh exited {proc.returncode}",
                    },
                },
            }
            stdout = stdout.rstrip() + ("\n" if stdout.strip() else "") + json.dumps(final, ensure_ascii=False) + "\n"
    _write_stdout(stdout)
    _write_stderr(proc.stderr or "")
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
