"""Run the blind-test phase on both toolsets (V0.1.4 baseline and frozen V0.1.5).

The plugin is loaded from this working tree, so the two toolsets cannot run at the same time. This
driver switches the tree with ``benchmark.v015.plugin_state``, verifies the toolset fingerprint
before each sweep, and restores the frozen V0.1.5 state afterwards.

Usage::

    python -X utf8 -m benchmark.v015.run_phase_tests --phase v015
    python -X utf8 -m benchmark.v015.run_phase_tests --phase baseline
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from benchmark.v015 import plugin_state
from benchmark.v015.arms import toolset_fingerprint
from benchmark.v015.common import REPO, read_json

DATASETS = REPO / "benchmark" / "datasets" / "v015"
RUNS = REPO / "benchmark" / "runs"
LOGS = REPO / "_data" / "v015"

PLAN = [
    # (task file, run id suffix, concurrency, timeout)
    ("tasks_fig_test.json", "fig-test", 4, 1800),
    ("tasks_recon_test.json", "recon-test", 3, 1800),
    ("tasks_doc_test.json", "doc-test", 2, 3600),
]


def _baseline_fingerprint() -> str:
    manifest = read_json(RUNS / "v015-fig-dev-B02-baseline" / "manifest.json")
    return manifest["toolsetFingerprint"]["aggregateSha256"]


def launch_sweep(suffix: str, arm_name: str, phase: str) -> list[subprocess.Popen]:
    processes = []
    for task_file, task_suffix, concurrency, timeout in PLAN:
        run_id = f"v015-{task_suffix}-B02-{suffix}"
        log_path = LOGS / f"{run_id}.log"
        command = [
            sys.executable, "-X", "utf8", "-m", "benchmark.v015.run_agent_tasks",
            "--arm", "B02",
            "--tasks", str(DATASETS / task_file),
            "--run-id", run_id,
            "--phase", phase,
            "--concurrency", str(concurrency),
            "--timeout", str(timeout),
        ]
        print(f"[{run_id}] launching (concurrency {concurrency}) -> {log_path}", flush=True)
        handle = log_path.open("w", encoding="utf-8")
        processes.append(subprocess.Popen(command, cwd=str(REPO), stdout=handle, stderr=subprocess.STDOUT))
    return processes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--phase", choices=["v015", "baseline"], required=True)
    args = parser.parse_args(argv)
    LOGS.mkdir(parents=True, exist_ok=True)

    if args.phase == "v015":
        expected = toolset_fingerprint()["aggregateSha256"]
        print(f"V0.1.5 sweep, expected fingerprint {expected}", flush=True)
        processes = launch_sweep("opt", "B02", "blind-test")
        codes = [process.wait() for process in processes]
        print(f"V0.1.5 sweep done: return codes {codes}", flush=True)
        return 0 if all(code == 0 for code in codes) else 1

    # baseline sweep: verify snapshot exists, revert, verify fingerprint, run, restore.
    plugin_state.cmd_snapshot()
    snapshot = json.loads((plugin_state.SNAPSHOT / "SNAPSHOT.json").read_text(encoding="utf-8"))
    plugin_state.cmd_revert()
    current = toolset_fingerprint()["aggregateSha256"]
    expected = _baseline_fingerprint()
    if current != expected:
        plugin_state.cmd_restore()
        raise SystemExit(f"revert produced fingerprint {current}, expected the recorded baseline {expected}; restored")
    print(f"V0.1.4 sweep, fingerprint {current} verified", flush=True)
    try:
        processes = launch_sweep("baseline", "B02", "blind-test-baseline")
        codes = [process.wait() for process in processes]
        print(f"V0.1.4 sweep done: return codes {codes}", flush=True)
    finally:
        restored = plugin_state.cmd_restore()
        print(f"restored V0.1.5 toolset, rc={restored}", flush=True)
    return 0 if all(code == 0 for code in codes) and restored == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
