#!/usr/bin/env python3
"""A4-local DSH launcher: move app-rejected --patch args to the launcher layer."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def main() -> int:
    # The model's answer can contain non-ASCII characters (for example a Unicode arrow). This
    # launcher forwards captured stdout, so it must write UTF-8 regardless of the console code page,
    # otherwise Windows raises UnicodeEncodeError('gbk') and the task is lost after a successful call.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):  # pragma: no cover - non-reconfigurable stream
            pass
    args = sys.argv[1:]
    patches: list[str] = []
    remaining: list[str] = []
    index = 0
    while index < len(args):
        if args[index] == "--patch":
            if index + 1 >= len(args):
                raise SystemExit("--patch requires a path")
            patches.append(args[index + 1])
            index += 2
            continue
        remaining.append(args[index])
        index += 1
    if not remaining:
        raise SystemExit("missing profile")
    profile, app_args = remaining[0], remaining[1:]
    cli = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "DeepSeek Harness" / "resources" / "runtime" / "cli" / "bin" / "dsh.cmd"
    command = [str(cli)]
    for patch in patches:
        command.extend(["--patch", patch])
    command.extend(["--profile", profile, *app_args])
    log = REPO / "tmp" / "v012-autonomous" / "launcher-invocations.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps({"observedAt": datetime.now(timezone.utc).isoformat(), "pid": os.getpid(), "profile": profile, "patches": patches, "actualCommand": command}, ensure_ascii=False) + "\n")
    proc = subprocess.run(command, cwd=REPO, capture_output=True, text=True, encoding="utf-8", errors="replace")
    stdout = proc.stdout or ""
    if proc.returncode != 0:
        events = []
        for line in stdout.splitlines():
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                events.append(value)
        if events and not any(event.get("type") == "final" for event in events):
            messages = [str(event.get("message") or "headless command failed") for event in events if event.get("type") == "error"]
            final = {
                "type": "final",
                "text": "",
                "reason": {"kind": "error", "error": {"code": "COMMAND_FAILED", "message": "; ".join(messages) or f"dsh exited {proc.returncode}"}},
            }
            stdout = stdout.rstrip() + ("\n" if stdout.strip() else "") + json.dumps(final, ensure_ascii=False) + "\n"
    sys.stdout.write(stdout)
    sys.stderr.write(proc.stderr or "")
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
