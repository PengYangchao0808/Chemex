"""Run every V0.1.5 scorer in the canonical order and write the consolidated reports.

Idempotent: each step overwrites its report from the raw run records.  The blind-test steps are
skipped with a printed note while their runs do not exist yet.

Usage::

    python -X utf8 -m benchmark.v015.finalize
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from benchmark.v015.common import REPO, REPORTS

RUNS = REPO / "benchmark" / "runs"
DATASETS = REPO / "benchmark" / "datasets" / "v015"


def run_module(module: str, *args: str) -> int:
    command = [sys.executable, "-X", "utf8", "-m", module, *args]
    print(f"\n$ {' '.join(command[3:])}", flush=True)
    result = subprocess.run(command, cwd=str(REPO), text=True, encoding="utf-8",
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    print((result.stdout or "")[-3000:])
    return result.returncode


def exists(run_id: str) -> bool:
    return (RUNS / run_id / "run.json").is_file()


def main() -> int:
    REPORTS.mkdir(parents=True, exist_ok=True)
    failures = 0

    # ---- dev: figure, reconstruction, document -------------------------------------------
    figs = [("v015-fig-dev-B02-baseline", "v014-baseline")]
    for run_id, label in (("v015-fig-dev-B02-opt", "v015-opt-pre-fix"), ("v015-fig-dev-B02-opt2", "v015-opt")):
        if exists(run_id):
            figs.append((run_id, label))
    failures += run_module(
        "benchmark.v015.score_figure",
        *sum((["--run", f"{run_id}:{label}"] for run_id, label in figs), []),
        "--tasks", str(DATASETS / "tasks_fig_dev.json"),
        "--out", str(REPORTS / "FIGURE_DEV.json"),
    )

    recon = [("v015-recon-dev-B02-baseline", "v014-baseline")]
    if exists("v015-recon-dev-B02-opt2"):
        recon.append(("v015-recon-dev-B02-opt2", "v015-opt"))
    elif exists("v015-recon-dev-B02-opt"):
        recon.append(("v015-recon-dev-B02-opt", "v015-opt"))
    failures += run_module(
        "benchmark.v015.score_recon",
        *sum((["--run", f"{run_id}:{label}"] for run_id, label in recon), []),
        "--tasks", str(DATASETS / "tasks_recon_dev.json"),
        "--out", str(REPORTS / "RECON_DEV.json"),
    )

    docs = [("v015-doc-dev-B02-baseline", "v014-baseline")]
    if exists("v015-doc-dev-B02-opt2"):
        docs.append(("v015-doc-dev-B02-opt2", "v015-opt"))
    failures += run_module(
        "benchmark.v015.score_document",
        *sum((["--run", f"{run_id}:{label}"] for run_id, label in docs), []),
        "--tasks", str(DATASETS / "tasks_doc_dev.json"),
        "--out", str(REPORTS / "DOCUMENT_DEV.json"),
    )

    # ---- blind test (only when the runs exist) -------------------------------------------
    test_figs = [("v015-fig-test-B02-baseline", "v014-baseline"), ("v015-fig-test-B02-opt", "v015-opt")]
    if all(exists(run_id) for run_id, _ in test_figs):
        failures += run_module(
            "benchmark.v015.score_figure",
            *sum((["--run", f"{run_id}:{label}"] for run_id, label in test_figs), []),
            "--tasks", str(DATASETS / "tasks_fig_test.json"),
            "--out", str(REPORTS / "FIGURE_TEST.json"),
        )
    else:
        print("\n[skip] figure blind test: runs not present yet")

    test_recon = [("v015-recon-test-B02-baseline", "v014-baseline"), ("v015-recon-test-B02-opt", "v015-opt")]
    if all(exists(run_id) for run_id, _ in test_recon):
        failures += run_module(
            "benchmark.v015.score_recon",
            *sum((["--run", f"{run_id}:{label}"] for run_id, label in test_recon), []),
            "--tasks", str(DATASETS / "tasks_recon_test.json"),
            "--out", str(REPORTS / "RECON_TEST.json"),
        )
    else:
        print("\n[skip] reconstruction blind test: runs not present yet")

    test_docs = [("v015-doc-test-B02-baseline", "v014-baseline"), ("v015-doc-test-B02-opt", "v015-opt")]
    if all(exists(run_id) for run_id, _ in test_docs):
        failures += run_module(
            "benchmark.v015.score_document",
            *sum((["--run", f"{run_id}:{label}"] for run_id, label in test_docs), []),
            "--tasks", str(DATASETS / "tasks_doc_test.json"),
            "--out", str(REPORTS / "DOCUMENT_TEST.json"),
        )
    else:
        print("\n[skip] document blind test: runs not present yet")

    # ---- context benefit: figure-only vs full paper ---------------------------------------
    for tag, fig_run, doc_run in (
        ("DEV", "v015-fig-dev-B02-baseline", "v015-doc-dev-B02-baseline"),
        ("DEV_OPT", "v015-fig-dev-B02-opt2", "v015-doc-dev-B02-opt2"),
    ):
        if exists(fig_run) and exists(doc_run):
            failures += run_module(
                "benchmark.v015.context_benefit",
                "--figure-run", fig_run,
                "--doc-run", doc_run,
                "--out", str(REPORTS / f"CONTEXT_BENEFIT_{tag}.json"),
            )

    # ---- cost, oracle, error analysis, aggregation ---------------------------------------
    failures += run_module("benchmark.v015.cost")
    failures += run_module("benchmark.v015.cost_vrph")
    failures += run_module("benchmark.v015.oracle_reconstruct")
    failures += run_module("benchmark.v015.analyze_dev_errors")
    failures += run_module("benchmark.v015.aggregate_v015")
    print("\nfinalize failures:", failures)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
