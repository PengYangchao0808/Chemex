"""Manual reproduction of one DSH headless task in the current plugin state."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WRAPPER = REPO / "scripts" / "benchmark" / "v014-dsh-wrapper.cmd"
WORKSPACE = REPO / "tmp" / "v016-workspaces" / "v016-manual-test" / "v016-fig-blind-44"

PROMPT = 'Reply with exactly {"ok": true} and nothing else.'


def main() -> int:
    env = dict(os.environ)
    env.pop("DSH_PERMISSION_MODE", None)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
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
        cwd=WORKSPACE,
        env=env,
        capture_output=True,
        timeout=300,
    )
    print("exit", completed.returncode)
    print("STDOUT:")
    print(completed.stdout.decode("utf-8", "replace")[-3000:])
    print("STDERR:")
    print(completed.stderr.decode("utf-8", "replace")[-3000:])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
