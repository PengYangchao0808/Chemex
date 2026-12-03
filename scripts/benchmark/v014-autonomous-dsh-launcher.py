#!/usr/bin/env python3
"""V0.1.4 DSH launcher: keeps the caller's working directory (task-workspace isolation).

The V0.1.3 launcher (``v013-autonomous-dsh-launcher.py``) is preserved unchanged, but it forces
``cwd=REPO`` on the child CLI.  That was invisible for the V0.1.3 text runs (they were meant to run
in the repository) and it silently defeated the V0.1.4 per-task workspaces: the agent resolved
``./diagram.png`` against the repository and then searched the repository for the figure.

This launcher keeps the two V0.1.3 repairs that are still needed —

1. ``--patch`` is a launcher flag of the shipped CLI, so any ``--patch <path>`` pair is moved ahead
   of ``--profile`` (the app layer rejects it after ``headless``);
2. the child stdout/stderr are re-encoded as UTF-8 through ``sys.stdout.buffer`` so the GBK console
   codec can never abort a task after the model has answered —

and changes exactly one thing: the child inherits the caller's working directory, so a run started
inside ``tmp/v014-workspaces/<runId>/<taskId>/`` stays inside that directory.

Set ``CHEMEX_V014_CWD`` to override the working directory explicitly (used by the runner's
preflight); otherwise the inherited cwd is used and recorded in the evidence file.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
EVIDENCE = REPO / "tmp" / "v014-integrity" / "launcher-invocations.jsonl"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _utf8_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):  # pragma: no cover - non-reconfigurable stream
            pass


def _write(stream, text: str) -> None:
    if not text:
        return
    data = text.encode("utf-8", errors="replace")
    try:
        stream.buffer.write(data)
        stream.buffer.flush()
    except (AttributeError, ValueError):  # pragma: no cover
        stream.write(text)


def _resolve_cli() -> Path:
    for candidate in (os.environ.get("DSH_CLI"), os.environ.get("DSH_CLI_PATH")):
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

    working_dir = os.environ.get("CHEMEX_V014_CWD") or os.getcwd()
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    with EVIDENCE.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(
            json.dumps(
                {
                    "observedAt": _utc_now(),
                    "pid": os.getpid(),
                    "profile": profile,
                    "patches": patches,
                    "cwd": working_dir,
                    "actualCommand": command,
                    "stdoutEncoding": getattr(sys.stdout, "encoding", None),
                },
                ensure_ascii=False,
            )
            + "\n"
        )

    proc = subprocess.run(
        command,
        cwd=working_dir,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    stdout = proc.stdout or ""
    if proc.returncode != 0 and "--json" in app_args:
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
    _write(sys.stdout, stdout)
    _write(sys.stderr, proc.stderr or "")
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
