#!/usr/bin/env python3
"""Build the Wave 3 (B03) paired tool-generation task set.

One real complex extraction problem over two scope figures.  Two byte-identical task files differ
only in one prompt sentence:

* ``b03_tool.json``     — the arm is explicitly told to build a reusable ./tools/ helper and to
                          execute the SAME tool file on both figures;
* ``b03_baseline.json`` — the same inputs/schema, helper scripts optional, no reuse requirement.

That keeps the task, model, budget, input bytes and permission preset fixed for the paired
accuracy/efficiency comparison.
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from benchmark.v014.common import read_json, sha256_file, utc_now, write_json  # noqa: E402
from benchmark.v014.prompts_b03 import B03_BASELINE_PAIR_PROMPT, B03_PAIR_PROMPT  # noqa: E402

T5_SUBSET = REPO / "benchmark" / "fixtures" / "assoc-v013" / "t5-subset.json"
TASKS_DIR = REPO / "benchmark" / "v014" / "tasks"
# Two Markush scope figures with a moderate example count, chosen before any arm was run.
SELECTED_FIGURES = ("019d6770", "0043840e")


def main() -> int:
    subset = read_json(T5_SUBSET)
    samples = {sample["figureId"]: sample for sample in subset["samples"]}
    chosen = []
    for figure_id in SELECTED_FIGURES:
        if figure_id not in samples:
            raise SystemExit(f"figure {figure_id} not in the frozen T5 subset")
        chosen.append(samples[figure_id])
    inputs = []
    for letter, sample in zip(("a", "b"), chosen):
        inputs.append({"src": sample["imagePath"], "dst": f"figure_{letter}.png"})
    meta = {
        "figureA": {"figureId": chosen[0]["figureId"], "sampleId": chosen[0]["sampleId"],
                    "machineReference": chosen[0]["machineReference"],
                    "machineReferenceSha256": chosen[0]["machineReferenceSha256"]},
        "figureB": {"figureId": chosen[1]["figureId"], "sampleId": chosen[1]["sampleId"],
                    "machineReference": chosen[1]["machineReference"],
                    "machineReferenceSha256": chosen[1]["machineReferenceSha256"]},
        "imageHashes": {item["dst"]: sha256_file(REPO / item["src"]) for item in inputs},
    }
    base = {
        "schemaVersion": "chemex-v014-tasklist/1.0.0",
        "track": "B03",
        "generatedAt": utc_now(),
        "dataset": "RxnMiner-Dataset silver complex-scope subset (machine extracted; never human Gold)",
        "selection": {
            "rule": "pre-registered before any B03/B02 arm run: two Markush scope figures with moderate example counts",
            "figureIds": list(SELECTED_FIGURES),
        },
        "tasks": [
            {
                "taskId": "b03-pair-" + "+".join(SELECTED_FIGURES),
                "track": "B03",
                "prompt": B03_PAIR_PROMPT,
                "inputFiles": inputs,
                "meta": meta,
            }
        ],
    }
    baseline = {
        **base,
        "track": "B03-baseline",
        "tasks": [
            {
                "taskId": "b03-baseline-pair-" + "+".join(SELECTED_FIGURES),
                "track": "B03-baseline",
                "prompt": B03_BASELINE_PAIR_PROMPT,
                "inputFiles": inputs,
                "meta": meta,
            }
        ],
    }
    TASKS_DIR.mkdir(parents=True, exist_ok=True)
    write_json(TASKS_DIR / "b03_tool.json", base)
    write_json(TASKS_DIR / "b03_baseline.json", baseline)
    print(f"b03_tool.json / b03_baseline.json: figures {SELECTED_FIGURES}, task b03-pair")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
