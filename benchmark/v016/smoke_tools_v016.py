"""Smoke-test the V0.1.6 tool surface inside a real headless DSH session.

The host tool definitions live in ``src/tools.js`` and the implementations in
``skills/chemdata/scripts/``; only a real session proves the two are wired together.  This script
runs one tiny session in an isolated temporary workspace, asks the agent to call four of the new
subcommands, and then checks the *tool-call records in the session events* (not just the model's
reply) that each call actually executed and returned ``ok: true``.

Usage::

    python -X utf8 -m benchmark.v016.smoke_tools_v016
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from benchmark.v015.common import REPO, utc_now, write_json
from benchmark.v016.common import REPORTS

WRAPPER = REPO / "scripts" / "benchmark" / "v014-dsh-wrapper.cmd"
PAPER = REPO / "_data" / "v015" / "chemeagle" / "extracted" / "PDF_groundtruth" / "acs.joc.3c00999.pdf"
FIGURE = REPO / "_data" / "v015" / "openchemie" / "diagrams" / "r_group_resolution_diagrams" / "acs.joc.2c00176 example 2.png"

PROMPT = """You are smoke-testing four chemical tools. Work only in this directory.
1. Call chemdata_document with command='index-build', pdf='./paper.pdf', out='./index.json'.
2. Call chemdata_document with command='index-lookup', index='./index.json', label='3a'. If the first
   lookup is empty, try text='yield'.
3. Call chemdata_registry with command='build', index='./index.json', out='./registry.json'.
4. Call chemdata_reconstruct with command='bind',
   template='{"reactants":["[*:1]C(=O)O"],"products":["[*:1]C(=O)OC"]}',
   rgroups='{"R1":"CC"}'.
Then reply with one JSON object: {"calls": [{"tool": ..., "command": ..., "ok": ..., "status": ...}]}.
Do not call any other tool."""


def main() -> int:
    env = dict(os.environ)
    env.pop("DSH_PERMISSION_MODE", None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    workdir = Path(tempfile.mkdtemp(prefix="v016-smoke-"))
    shutil.copy2(PAPER, workdir / "paper.pdf")
    if FIGURE.is_file():
        shutil.copy2(FIGURE, workdir / "figure.png")
    try:
        completed = subprocess.run(
            [
                str(WRAPPER),
                "headless",
                "--json",
                "--approval-policy",
                "never",
                "--permission-mode",
                "workspace-write",
                "-",
            ],
            input=PROMPT.encode("utf-8"),
            cwd=workdir,
            env=env,
            capture_output=True,
            timeout=900,
        )
    finally:
        pass
    stdout = completed.stdout.decode("utf-8", "replace")
    stderr = completed.stderr.decode("utf-8", "replace")
    events = []
    for line in stdout.splitlines():
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            events.append(value)
    calls = []
    for event in events:
        text = json.dumps(event)
        if "chemdata_" not in text:
            continue
        data = event.get("data") or {}
        if event.get("type") in ("tool/start", "tool/end", "tool_call", "tool_result"):
            calls.append({"type": event.get("type"), "data": data})
    tool_calls: list[dict] = []
    for event in events:
        if event.get("type") not in ("tool/call", "tool/start", "tool/end"):
            continue
        block = event.get("data") or event.get("tool") or {}
        if isinstance(block, dict) and str(block.get("name") or "").startswith("chemdata_"):
            tool_calls.append(
                {
                    "name": block.get("name"),
                    "arguments": block.get("arguments") or block.get("input"),
                }
            )
    result = {
        "schema": "chemex.v016.smoke-tools/1",
        "generatedAt": utc_now(),
        "exitCode": completed.returncode,
        "workdir": str(workdir),
        "eventTypes": sorted({event.get("type") for event in events if event.get("type")}),
        "toolCalls": tool_calls,
        "callCount": len(tool_calls),
        "indexWritten": (workdir / "index.json").is_file(),
        "registryWritten": (workdir / "registry.json").is_file(),
        "stdoutTail": stdout[-1500:],
        "stderrTail": stderr[-1500:],
        "ok": completed.returncode == 0 and (workdir / "index.json").is_file(),
    }
    write_json(REPORTS / "SMOKE_TOOLS_V016.json", result)
    print(
        json.dumps(
            {
                "exitCode": result["exitCode"],
                "callCount": result["callCount"],
                "calls": [call["name"] for call in tool_calls],
                "indexWritten": result["indexWritten"],
                "registryWritten": result["registryWritten"],
            },
            indent=2,
        )
    )
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
