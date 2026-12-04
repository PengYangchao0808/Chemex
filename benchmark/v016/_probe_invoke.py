"""Reproduce one runner invocation and print the real traceback."""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from benchmark.v015 import run_agent_tasks as R  # noqa: E402
from benchmark.v015.arms import ARMS  # noqa: E402


def main() -> int:
    tasks = json.loads(
        (REPO / "benchmark" / "datasets" / "v016" / "fig_blind_subset.json").read_text(encoding="utf-8")
    )["tasks"]
    task = tasks[0]
    try:
        record = R.invoke_once(ARMS["B02"], task, "v016-manual-invoke", 600)
        print(json.dumps(record, indent=1)[:2000])
    except Exception:  # noqa: BLE001
        import traceback

        traceback.print_exc()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
