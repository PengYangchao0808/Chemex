"""Freeze the deterministic evaluation subsets used for the V0.1.6 model runs.

The V0.1.6 split froze 30 dev / 60 blind figures, 5 dev / 8 blind papers and 60 / 18
reconstruction figures.  A full sweep is not affordable, so this module selects a *declared
subset* before any result is seen:

* selection order is ``sha256("chemex-v016-subsets|" + taskId)`` — outcome-blind;
* figure subsets are stratified by paper (at most one figure per paper);
* the figure-dev subset keeps two inherited V0.1.5 figures first, for continuity;
* the document-dev subset is the two papers that were also V0.1.5 document-dev papers;
* the reconstruction-dev subset maximises template-stratum diversity (one figure per stratum
  first, then hash order).

The selection and its rule string are written to ``benchmark/datasets/v016/SUBSETS_V016.json``
together with one task file per subset (``<track>_<split>_subset.json``), so every run can be
reproduced from a frozen artefact.

Usage::

    python -X utf8 -m benchmark.v016.select_subsets
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from benchmark.v015.common import read_json, utc_now, write_json
from benchmark.v016.common import DATASETS, DATA

SEED = "chemex-v016-subsets"
SIZES = {
    "fig_blind": 8,
    "fig_dev": 6,
    "doc_blind": 2,
    "doc_dev": 2,
    "recon_dev": 6,
}
TASK_FILES = {
    "fig_blind": "tasks_fig_blind.json",
    "fig_dev": "tasks_fig_dev.json",
    "doc_blind": "tasks_doc_blind.json",
    "doc_dev": "tasks_doc_dev.json",
    "recon_dev": "tasks_recon_dev.json",
}


def _order(tasks: list[dict]) -> list[dict]:
    return sorted(
        tasks, key=lambda task: hashlib.sha256(f"{SEED}|{task['taskId']}".encode()).hexdigest()
    )


def _stratum_of(figure: str) -> str:
    """Template stratum of an OpenChemIE figure (uses the frozen GT; dev annotation only)."""
    from benchmark.v016.decompose import template_stratum

    gt = read_json(DATA / "derived" / "GT_RECON.json")["figures"]
    entry = gt.get(figure)
    if not entry:
        return "unknown"
    return template_stratum(entry.get("reactionTemplate") or {})


def _pick_figures(tasks: list[dict], count: int, *, inherited_prefix: str = "") -> list[dict]:
    ordered = _order(tasks)
    if inherited_prefix:
        inherited = [task for task in ordered if str(task["taskId"]).startswith(inherited_prefix)]
        rest = [task for task in ordered if task not in inherited]
        inherited = sorted(
            inherited,
            key=lambda task: hashlib.sha256(f"{SEED}|inherit|{task['taskId']}".encode()).hexdigest(),
        )
    else:
        inherited, rest = [], ordered
    picked: list[dict] = []
    seen_papers: set[str] = set()
    for task in inherited + rest:
        if len(picked) >= count:
            break
        paper = (task.get("meta") or {}).get("paper") or ""
        if paper and paper in seen_papers:
            continue
        picked.append(task)
        if paper:
            seen_papers.add(paper)
    return picked


def _pick_docs(tasks: list[dict], count: int, *, prefer_papers: set[str]) -> list[dict]:
    ordered = _order(tasks)
    preferred = [
        task
        for task in ordered
        if ((task.get("meta") or {}).get("paper") or "") in prefer_papers
    ]
    rest = [task for task in ordered if task not in preferred]
    picked = preferred[:count]
    for task in rest:
        if len(picked) >= count:
            break
        picked.append(task)
    return picked


def _pick_recon(tasks: list[dict], count: int) -> list[dict]:
    ordered = _order(tasks)
    picked: list[dict] = []
    used_strata: set[str] = set()
    used_papers: set[str] = set()
    # pass 1: one figure per stratum, distinct papers
    for task in ordered:
        strata = _stratum_of((task.get("meta") or {}).get("figureName") or "")
        paper = (task.get("meta") or {}).get("paper") or ""
        if strata in used_strata or (paper and paper in used_papers):
            continue
        picked.append(task)
        used_strata.add(strata)
        used_papers.add(paper)
        if len(picked) >= count:
            return picked
    # pass 2: fill with distinct papers
    for task in ordered:
        if task in picked:
            continue
        paper = (task.get("meta") or {}).get("paper") or ""
        if paper and paper in used_papers:
            continue
        picked.append(task)
        if paper:
            used_papers.add(paper)
        if len(picked) >= count:
            break
    return picked


def main() -> int:
    pools: dict[str, list[dict]] = {}
    for key, filename in TASK_FILES.items():
        pools[key] = read_json(DATASETS / filename)["tasks"]
    v015_doc_dev_papers = set()
    v015_doc_dev = DATASETS.parent / "v015" / "tasks_doc_dev.json"
    if v015_doc_dev.exists():
        v015_doc_dev_papers = {
            (task.get("meta") or {}).get("paper") or ""
            for task in read_json(v015_doc_dev)["tasks"]
        }
    selections: dict[str, dict] = {}
    picked: dict[str, list[dict]] = {}
    picked["fig_blind"] = _pick_figures(pools["fig_blind"], SIZES["fig_blind"])
    picked["fig_dev"] = _pick_figures(
        pools["fig_dev"], SIZES["fig_dev"], inherited_prefix="v016-fig-dev"
    )
    picked["doc_blind"] = _pick_docs(pools["doc_blind"], SIZES["doc_blind"], prefer_papers=set())
    picked["doc_dev"] = _pick_docs(
        pools["doc_dev"], SIZES["doc_dev"], prefer_papers=v015_doc_dev_papers
    )
    picked["recon_dev"] = _pick_recon(pools["recon_dev"], SIZES["recon_dev"])
    for key, tasks in picked.items():
        selections[key] = {
            "size": len(tasks),
            "pool": len(pools[key]),
            "taskIds": [task["taskId"] for task in tasks],
            "papers": sorted({(task.get("meta") or {}).get("paper") or "" for task in tasks}),
            "rule": {
                "fig_blind": "hash order, at most one figure per paper",
                "fig_dev": "two inherited V0.1.5 dev figures first, then hash order, one per paper",
                "doc_blind": "hash order over the 8 blind papers",
                "doc_dev": "the two V0.1.5 document-dev papers (continuity), then hash order",
                "recon_dev": "one figure per template stratum first, then hash order, one per paper",
            }[key],
        }
        subset = {
            "schema": "chemex.v016.task-subset/1",
            "generatedAt": utc_now(),
            "subset": key,
            "rule": selections[key]["rule"],
            "sourceTaskFile": str(DATASETS / TASK_FILES[key]),
            "tasks": tasks,
        }
        write_json(DATASETS / f"{key}_subset.json", subset)
    payload = {
        "schema": "chemex.v016.subsets/1",
        "generatedAt": utc_now(),
        "seed": SEED,
        "declaredBeforeRuns": True,
        "selections": selections,
        "note": (
            "the subsets are a declared, outcome-blind sample of the frozen V0.1.6 split; the full "
            "split stays frozen for a future full sweep and is reported as the population"
        ),
    }
    write_json(DATASETS / "SUBSETS_V016.json", payload)
    print(json.dumps(selections, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
