"""Smoke-test that the V0.1.5 tools are mounted and callable in a real headless DSH session."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WRAPPER = REPO / "scripts" / "benchmark" / "v014-dsh-wrapper.cmd"

PROMPT = (
    "Call the chemdata_reconstruct tool exactly once with command='stats' and "
    'template=\'{"reactants":["*C(=O)O"],"products":["*C(=O)N"]}\'. '
    "Then reply with one JSON object: {\"toolCalled\": true, \"result\": <the tool data>}. "
    "Do not call any other tool."
)


def main() -> int:
    env = dict(os.environ)
    env.pop("DSH_PERMISSION_MODE", None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    with tempfile.TemporaryDirectory(prefix="v015-smoke-") as workdir:
        completed = subprocess.run(
            [str(WRAPPER), "headless", "--json", "--approval-policy", "never", "--permission-mode", "workspace-write", "-"],
            input=PROMPT.encode("utf-8"),
            cwd=workdir,
            env=env,
            capture_output=True,
            timeout=420,
        )
    stdout = completed.stdout.decode("utf-8", "replace")
    stderr = completed.stderr.decode("utf-8", "replace")
    tools = []
    final_text = ""
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except Exception:  # noqa: BLE001
            continue
        if event.get("type") == "tool_call":
            tools.append(str(event.get("tool")))
        if event.get("type") == "tool_result":
            print("tool_result:", str(event.get("output"))[:300])
        if event.get("type") == "final":
            final_text = event.get("text") or ""
    print("returncode:", completed.returncode)
    print("tool calls:", tools)
    print("final:", final_text[:400])
    if stderr.strip():
        print("stderr tail:", stderr[-600:])
    return 0 if "chemdata_reconstruct" in tools else 1


if __name__ == "__main__":
    sys.exit(main())
