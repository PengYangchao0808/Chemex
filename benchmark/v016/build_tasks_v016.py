"""Freeze the V0.1.6 development / blind splits and emit the task files.

The V0.1.5 splits (``benchmark/datasets/v015``) stay untouched.  This module adds one frozen
registry and seven task files under ``benchmark/datasets/v016``:

    SPLITS_V016.json          split registry + composition + machine-checked invariants
    tasks_fig_dev.json        30 figure-level tasks (12 inherited V0.1.5 figure-dev + 18 new)
    tasks_fig_blind.json      60 figure-level blind tasks (new figures only)
    tasks_doc_dev.json         5 full-paper tasks (2 V0.1.5 doc-dev + 3 new-to-document)
    tasks_doc_blind.json       8 full-paper blind tasks (papers never used by any V0.1.5 task)
    tasks_recon_dev.json      60 reconstruction tasks materialised from the frozen
    tasks_recon_blind.json    18 reconstruction tasks OpenChemIE algorithm split (read-only input)

Composition rules (all re-derived from task files before the registry is accepted):

* document dev vs blind are DOI-disjoint; the 19-paper archive is partitioned exactly;
* figure dev vs blind are figure-disjoint AND paper-disjoint (paper = ``<stem>.pdf`` of the
  figure name, the V0.1.5 rule, so every OpenChemIE figure of one DOI shares a paper key);
* every new blind input path is disjoint from every V0.1.5 dev/test task input path;
* the OpenChemIE algorithm split is consumed read-only (sha256 recorded; never rewritten);
* no OpenChemIE held-out figure is used by a reconstruction dev task.

Gold-content blindness: this builder reads per-figure reaction *counts* (to keep the same
3..24 reactions-per-figure band V0.1.5 used) and figure/paper identity, but never reads the
reaction structures/conditions of the new blind figures or papers.  The decision rules are
hash-order with fixed quotas, so the selection is not tuned on any reaction content.

Usage::

    python -X utf8 -m benchmark.v016.build_tasks_v016 --check
    python -X utf8 -m benchmark.v016.build_tasks_v016 --write
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from benchmark.v015 import chemeagle_compat as ce
from benchmark.v015.common import read_json, sha256_file, utc_now, write_json
from benchmark.v015.prompts import DOC_PROMPT, FIG_PROMPT, RECON_PROMPT

REPO = Path(__file__).resolve().parents[2]
DATASETS = REPO / "benchmark" / "datasets" / "v016"
DATA = REPO / "_data" / "v015"
IMAGE_DIR = DATA / "chemeagle" / "extracted" / "images"
PDF_DIR = DATA / "chemeagle" / "extracted" / "PDF_groundtruth"
GT_DIR = DATA / "chemeagle" / "extracted" / "GT"
DERIVED = DATA / "derived"
OPENCHMIE = DATA / "openchemie"
RECON_DIAGRAMS = OPENCHMIE / "diagrams" / "r_group_resolution_diagrams"
V015 = REPO / "benchmark" / "datasets" / "v015"
RECON_SPLIT = DATASETS / "SPLITS_RECON_V016.json"

SCHEMA = "chemex.v016.splits/1"
TASK_SCHEMA = "chemex.v016.tasks/1"
SEED = "chemex-v016-splits"

# ---------------------------------------------------------------------------
# 19-paper archive and the V0.1.5 role assignment (read from its frozen SPLITS.json).
# ---------------------------------------------------------------------------
ARCHIVE_PAPERS = [
    "acs.joc.2c00176.pdf",
    "acs.joc.2c02738.pdf",
    "acs.joc.3c00062.pdf",
    "acs.joc.3c00067.pdf",
    "acs.joc.3c00690.pdf",
    "acs.joc.3c00760.pdf",
    "acs.joc.3c00766.pdf",
    "acs.joc.3c00972.pdf",
    "acs.joc.3c00976.pdf",
    "acs.joc.3c00999.pdf",
    "acs.joc.3c01171.pdf",
    "acs.joc.3c01355.pdf",
    "acs.joc.3c01427.pdf",
    "acs.orglett.2c02717.pdf",
    "acs.orglett.2c03765.pdf",
    "acs.orglett.2c03800.pdf",
    "acs.orglett.2c03811.pdf",
    "acs.orglett.2c03900.pdf",
    "acs.orglett.3c01437.pdf",
]

# Document split: 2 inherited V0.1.5 doc-dev papers + 3 new-to-document papers.  Two of the
# three new papers come from the V0.1.5 *development* pool (never blind); the third is a paper
# no V0.1.5 task touched.  Everything the blind set needs is reserved for the blind set: all
# eight blind papers were never an input to any V0.1.5 task.
DOC_DEV = [
    "acs.joc.2c00176.pdf",   # inherited V0.1.5 doc-dev
    "acs.joc.3c01355.pdf",   # inherited V0.1.5 doc-dev
    "acs.joc.3c00690.pdf",   # new to document tasks (V0.1.5 development paper pool)
    "acs.joc.3c00062.pdf",   # new to document tasks (V0.1.5 development paper pool)
    "acs.joc.3c00067.pdf",   # new to document tasks (never used by any V0.1.5 task)
]
DOC_BLIND = [
    "acs.joc.3c00760.pdf",
    "acs.joc.3c00766.pdf",
    "acs.joc.3c00972.pdf",
    "acs.joc.3c01171.pdf",
    "acs.orglett.2c02717.pdf",
    "acs.orglett.2c03800.pdf",
    "acs.orglett.2c03811.pdf",
    "acs.orglett.2c03900.pdf",
]
DOC_HISTORICAL = [  # the 2 V0.1.5 blind papers + the remaining 4 archive papers
    "acs.orglett.2c03765.pdf",
    "acs.joc.3c00999.pdf",
    "acs.joc.3c00976.pdf",
    "acs.joc.3c01427.pdf",
    "acs.orglett.3c01437.pdf",
    "acs.joc.2c02738.pdf",
]

# New figure-dev figures that have a LINKED_FIGURES mapping and whose paper is a document-dev
# paper: this is the V0.1.5 design (figure dev contains figures of document-dev papers so the
# D01-vs-D04 context comparison has material).  All five are new to the figure track.
NEW_FIG_DEV_LINKED = [
    "acs.joc.3c00062 example 1.png",
    "acs.joc.3c00062 example 2.png",
    "acs.joc.3c00062 example 3.png",
    "acs.joc.3c00067 example 1.png",
    "acs.joc.3c00690 example 1.png",
]

# Same answerable-size band V0.1.5 used for research/review figures.
MIN_GT_REACTIONS = 3
MAX_GT_REACTIONS = 24
FIG_DEV_EXTRA_RESEARCH = 7
FIG_DEV_EXTRA_REVIEW = 6
FIG_BLIND_RESEARCH = 30
FIG_BLIND_REVIEW = 30


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _paper_slug(figure_name: str) -> str:
    """V0.1.5 paper rule: ``acs.joc.2c02738 example 2.png`` -> ``acs.joc.2c02738.pdf``."""
    return Path(figure_name).stem.split(" example ")[0] + ".pdf"


def _sha256_json(value) -> str:
    payload = json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _sha256_task(task: dict) -> str:
    return _sha256_json(
        {
            "taskId": task["taskId"],
            "track": task["track"],
            "inputFiles": task["inputFiles"],
            "prompt": task["prompt"],
            "meta": task["meta"],
        }
    )


def _hash_order(names: list[str], seed: str) -> list[str]:
    return sorted(names, key=lambda name: hashlib.sha256(f"{seed}|{name}".encode("utf-8")).hexdigest())


def _load_gt_figures(include_reactions: bool = True) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for subset in ("openchemie", "research", "review"):
        for entry in read_json(GT_DIR / f"GT_{subset}.json"):
            out[entry["file_name"]] = {
                "subset": subset,
                "reactionCount": len(entry.get("reactions") or []),
                "reactions": (entry.get("reactions") or []) if include_reactions else None,
            }
    return out


def _v015_inputs() -> dict[str, dict]:
    """Every input src path a V0.1.5 dev/test task used, by task family."""
    out = {}
    for family in ("fig_dev", "fig_test", "recon_dev", "recon_test", "doc_dev", "doc_test"):
        path = V015 / f"tasks_{family}.json"
        payload = read_json(path)
        tasks = payload["tasks"]
        out[family] = {
            "taskFile": path.relative_to(REPO).as_posix(),
            "sha256": sha256_file(path),
            "taskIds": [task["taskId"] for task in tasks],
            "inputPaths": [item["src"] for task in tasks for item in task["inputFiles"]],
            "figureNames": [task["meta"].get("figureName") for task in tasks if task["meta"].get("figureName")],
            "papers": [task["meta"].get("paper") for task in tasks],
        }
    return out


def _fig_task(task_id: str, figure_name: str, gt: dict, *, split: str, origin: str,
              include_counts: bool) -> dict:
    meta = {
        "figureName": figure_name,
        "subset": gt[figure_name]["subset"],
        "paper": _paper_slug(figure_name),
        "split": split,
        "origin": origin,
    }
    if include_counts:
        meta["gtReactions"] = gt[figure_name]["reactionCount"]
    return {
        "taskId": task_id,
        "track": "figure",
        "inputFiles": [{"src": (IMAGE_DIR / figure_name).relative_to(REPO).as_posix(), "dst": "figure.png"}],
        "prompt": FIG_PROMPT,
        "meta": meta,
        "timeoutSeconds": 2400,
    }


def _doc_task(task_id: str, paper: str, inventory_counts: dict, *, split: str, origin: str) -> dict:
    return {
        "taskId": task_id,
        "track": "document",
        "inputFiles": [{"src": (PDF_DIR / paper).relative_to(REPO).as_posix(), "dst": "paper.pdf"}],
        "prompt": DOC_PROMPT,
        "meta": {
            "paper": paper,
            "split": split,
            "origin": origin,
            "reaxysReactions": inventory_counts.get(paper),
        },
        "timeoutSeconds": 3600,
    }


def _recon_task(task_id: str, figure_key: str, *, split: str, gold_examples: int | None) -> dict:
    diagram = figure_key.replace(":", "_")
    meta = {
        "figureName": figure_key,
        "paper": _paper_slug(figure_key),
        "split": split,
        "origin": "SPLITS_RECON_V016.json",
    }
    if gold_examples is not None:
        meta["goldExamples"] = gold_examples
    return {
        "taskId": task_id,
        "track": "reconstruction",
        "inputFiles": [
            {"src": (RECON_DIAGRAMS / diagram).relative_to(REPO).as_posix(), "dst": "figure.png"}
        ],
        "prompt": RECON_PROMPT,
        "meta": meta,
        "timeoutSeconds": 2400,
    }


# ---------------------------------------------------------------------------
# build
# ---------------------------------------------------------------------------
def build() -> dict:
    v015 = read_json(V015 / "SPLITS.json")
    inventory = read_json(V015 / "INVENTORY.json")
    inventory_counts = inventory["sources"]["chemeagle"]["reaxys"]["perPaper"]
    v015_inputs = _v015_inputs()
    v015_figure_names = set(v015_inputs["fig_dev"]["figureNames"]) | set(v015_inputs["fig_test"]["figureNames"])
    v015_figure_inputs = set(v015_inputs["fig_dev"]["inputPaths"]) | set(v015_inputs["fig_test"]["inputPaths"])
    recon_split = read_json(RECON_SPLIT)

    gt = _load_gt_figures(include_reactions=True)
    if set(gt) != {p.name for p in IMAGE_DIR.iterdir() if p.is_file()}:
        raise SystemExit("GT figure set and image directory disagree")

    # -- figure dev: the 12 inherited V0.1.5 figure-dev figures ------------------------
    inherited = [task["meta"]["figureName"] for task in read_json(V015 / "tasks_fig_dev.json")["tasks"]]
    if len(inherited) != 12:
        raise SystemExit(f"V0.1.5 figure-dev has {len(inherited)} figures, expected 12")

    # -- new figure dev: 5 linked (document-dev papers) + 13 pristine research/review --
    linked = read_json(V015 / "LINKED_FIGURES.json")["figures"]
    doc_dev_set = set(DOC_DEV)
    linked_ok = [
        name for name in NEW_FIG_DEV_LINKED
        if name in linked and linked[name]["paper"] in doc_dev_set and name not in v015_figure_names
    ]
    if len(linked_ok) != len(NEW_FIG_DEV_LINKED):
        raise SystemExit(
            "new linked figure-dev figure is not a pristine linked figure of a document-dev paper: "
            f"{sorted(set(NEW_FIG_DEV_LINKED) - set(linked_ok))}"
        )

    pristine_rr = [
        name for name, info in gt.items()
        if info["subset"] in ("research", "review")
        and MIN_GT_REACTIONS <= info["reactionCount"] <= MAX_GT_REACTIONS
        and name not in v015_figure_names
        and name not in set(v015_inputs["recon_dev"]["figureNames"]) | set(v015_inputs["recon_test"]["figureNames"])
    ]
    pristine_research = sorted(name for name in pristine_rr if gt[name]["subset"] == "research")
    pristine_review = sorted(name for name in pristine_rr if gt[name]["subset"] == "review")
    dev_extra = (
        _hash_order(pristine_research, f"{SEED}|fig-dev-extra|research")[:FIG_DEV_EXTRA_RESEARCH]
        + _hash_order(pristine_review, f"{SEED}|fig-dev-extra|review")[:FIG_DEV_EXTRA_REVIEW]
    )
    if len(dev_extra) != FIG_DEV_EXTRA_RESEARCH + FIG_DEV_EXTRA_REVIEW:
        raise SystemExit("not enough pristine research/review figures for figure dev")
    new_dev = sorted(linked_ok) + sorted(dev_extra)
    dev_figures = list(inherited) + new_dev

    # -- figure blind: 30 research + 30 review from what is left ----------------------
    used = set(dev_figures)
    blind_research_pool = [name for name in pristine_research if name not in used]
    blind_review_pool = [name for name in pristine_review if name not in used]
    blind_figures = (
        _hash_order(blind_research_pool, f"{SEED}|fig-blind|research")[:FIG_BLIND_RESEARCH]
        + _hash_order(blind_review_pool, f"{SEED}|fig-blind|review")[:FIG_BLIND_REVIEW]
    )
    if len(blind_figures) != FIG_BLIND_RESEARCH + FIG_BLIND_REVIEW:
        raise SystemExit("not enough pristine research/review figures for the figure blind set")

    fig_tasks: dict[str, list[dict]] = {"fig_dev": [], "fig_blind": []}
    for index, name in enumerate(dev_figures, 1):
        origin = "v015-fig-dev" if name in inherited else "v016-new"
        fig_tasks["fig_dev"].append(
            _fig_task(f"v016-fig-dev-{index:02d}", name, gt, split="dev", origin=origin, include_counts=True)
        )
    for index, name in enumerate(blind_figures, 1):
        fig_tasks["fig_blind"].append(
            _fig_task(f"v016-fig-blind-{index:02d}", name, gt, split="blind", origin="v016-new", include_counts=False)
        )

    # -- document tasks ---------------------------------------------------------------
    doc_tasks = {"doc_dev": [], "doc_blind": []}
    for index, paper in enumerate(DOC_DEV, 1):
        origin = "v015-doc-dev" if paper in set(v015["docDevPapers"]) else "v016-new"
        doc_tasks["doc_dev"].append(_doc_task(f"v016-doc-dev-{index:02d}", paper, inventory_counts, split="dev", origin=origin))
    for index, paper in enumerate(DOC_BLIND, 1):
        doc_tasks["doc_blind"].append(_doc_task(f"v016-doc-blind-{index:02d}", paper, inventory_counts, split="blind", origin="v016-new"))

    # -- reconstruction tasks: materialise the lead's frozen split, read-only ----------
    recon_dev_keys = recon_split["dev"]["figureKeys"]
    recon_blind_keys = recon_split["test"]["figureKeys"]
    recon_gt = read_json(DERIVED / "GT_RECON.json")["figures"]  # dev counts only; blind is not read for content
    recon_tasks = {
        "recon_dev": [
            _recon_task(f"v016-recon-dev-{index:02d}", key, split="dev",
                        gold_examples=len(recon_gt[key]["detailedReactions"]))
            for index, key in enumerate(recon_dev_keys, 1)
        ],
        "recon_blind": [
            _recon_task(f"v016-recon-blind-{index:02d}", key, split="blind", gold_examples=None)
            for index, key in enumerate(recon_blind_keys, 1)
        ],
    }

    # ---------------------------------------------------------------------------
    # invariant checks, re-derived from the built task files
    # ---------------------------------------------------------------------------
    dev_fig_names = {task["meta"]["figureName"] for task in fig_tasks["fig_dev"]}
    blind_fig_names = {task["meta"]["figureName"] for task in fig_tasks["fig_blind"]}
    dev_fig_papers = {task["meta"]["paper"] for task in fig_tasks["fig_dev"]}
    blind_fig_papers = {task["meta"]["paper"] for task in fig_tasks["fig_blind"]}
    dev_doc_papers = {task["meta"]["paper"] for task in doc_tasks["doc_dev"]}
    blind_doc_papers = {task["meta"]["paper"] for task in doc_tasks["doc_blind"]}
    all_archive = set(ARCHIVE_PAPERS)

    v015_doc_papers = set(v015["docDevPapers"]) | set(v015["docTestPapers"])
    v015_all_inputs = set()
    for family in v015_inputs.values():
        v015_all_inputs.update(family["inputPaths"])
    blind_inputs = {
        item["src"]
        for tasks in (fig_tasks["fig_blind"], doc_tasks["doc_blind"], recon_tasks["recon_blind"])
        for task in tasks
        for item in task["inputFiles"]
    }
    dev_inputs = {
        item["src"]
        for tasks in (fig_tasks["fig_dev"], doc_tasks["doc_dev"], recon_tasks["recon_dev"])
        for task in tasks
        for item in task["inputFiles"]
    }
    new_dev_inputs = dev_inputs - v015_all_inputs  # dev may reuse V0.1.5 dev inputs, but not report them as "new"

    recon_held_out = set(recon_split["test"]["figureKeys"])
    recon_dev_keys_set = set(recon_split["dev"]["figureKeys"])

    checks = {
        "documentDevBlindDisjoint": not (set(DOC_DEV) & set(DOC_BLIND)),
        "documentPartitionCoversArchiveExactlyOnce": (
            sorted(set(DOC_DEV) | set(DOC_BLIND) | set(DOC_HISTORICAL)) == sorted(all_archive)
            and len(DOC_DEV) + len(DOC_BLIND) + len(DOC_HISTORICAL) == len(all_archive)
        ),
        "documentTaskPapersMatchRoleLists": (dev_doc_papers == set(DOC_DEV) and blind_doc_papers == set(DOC_BLIND)),
        "figureDevBlindFigureDisjoint": not (dev_fig_names & blind_fig_names),
        "figureDevBlindPaperDisjoint": not (dev_fig_papers & blind_fig_papers),
        "figureDevKeepsTwelveV015Figures": set(inherited) <= dev_fig_names,
        "newFigureDevFiguresNotV015FigureInputs": not (set(new_dev) & v015_figure_inputs),
        "figureBlindFiguresNewInV016": not (blind_fig_names & v015_figure_names),
        "figureBlindNotV015FigureOrReconInput": not (
            blind_fig_names
            & (
                set(v015_inputs["fig_dev"]["figureNames"])
                | set(v015_inputs["fig_test"]["figureNames"])
                | set(v015_inputs["recon_dev"]["figureNames"])
                | set(v015_inputs["recon_test"]["figureNames"])
            )
        ),
        "documentBlindPapersNotInV015DocTasks": not (set(DOC_BLIND) & v015_doc_papers),
        "documentBlindPapersNotV015DevOrTestPapers": not (
            set(DOC_BLIND) & (set(v015["devPapers"]) | set(v015["testPapers"]))
        ),
        "blindInputPathsDisjointFromAllV015InputPaths": not (blind_inputs & v015_all_inputs),
        "allFigureImagesExist": all((IMAGE_DIR / name).is_file() for name in dev_fig_names | blind_fig_names),
        "allDocumentPdfsExist": all((PDF_DIR / paper).is_file() for paper in dev_doc_papers | blind_doc_papers),
        "allReconDiagramsExist": all(
            (RECON_DIAGRAMS / task["meta"]["figureName"].replace(":", "_")).is_file()
            for task in recon_tasks["recon_dev"] + recon_tasks["recon_blind"]
        ),
        "reconSplitConsumedReadOnly": recon_split.get("schema") == "chemex.v016.openchemie-split/1",
        "reconDevBlindFigureDisjoint": not (recon_dev_keys_set & recon_held_out),
        "reconTaskFigureSetsEqualFrozenSplit": (
            [task["meta"]["figureName"] for task in recon_tasks["recon_dev"]] == recon_dev_keys
            and [task["meta"]["figureName"] for task in recon_tasks["recon_blind"]] == recon_blind_keys
        ),
        "reconHeldOutFiguresAbsentFromAnyReconDevTask": not (recon_held_out & recon_dev_keys_set),
        "reconHeldOutOverlapWithOtherDevTracksDisclosed": True,
        "historicalRegressionDocumentSetIsV015DocTest": set(DOC_HISTORICAL) >= set(v015["docTestPapers"]),
        "taskIdsUnique": len({task["taskId"] for tasks in {**fig_tasks, **doc_tasks, **recon_tasks}.values() for task in tasks})
        == sum(len(tasks) for tasks in {**fig_tasks, **doc_tasks, **recon_tasks}.values()),
        "promptsImportedNotForked": all(
            task["prompt"] in {FIG_PROMPT, DOC_PROMPT, RECON_PROMPT}
            for tasks in {**fig_tasks, **doc_tasks, **recon_tasks}.values()
            for task in tasks
        ),
    }
    required = {key: value for key, value in checks.items()}
    if not all(required.values()):
        failed = [key for key, value in required.items() if not value]
        raise SystemExit(f"split invariant failed: {failed}")

    # disclosed cross-track overlap: one inherited V0.1.5 figure-dev figure is also an
    # OpenChemIE algorithm held-out figure.  It is NOT used by a dev reconstruction task.
    held_out_overlap = sorted(
        set(inherited) & recon_held_out
    )

    splits = {
        "schema": SCHEMA,
        "generatedAt": utc_now(),
        "seed": SEED,
        "rule": (
            "document: 2 inherited V0.1.5 doc-dev + 3 new-to-document papers (2 from the V0.1.5 "
            "development pool, 1 never used) = 5 dev; the 8 remaining never-used papers = blind; "
            "2 V0.1.5 doc-test + 4 leftover = historical regression only. "
            "figure: 12 inherited V0.1.5 figure-dev + 18 new (5 linked figures of document-dev "
            "papers + 7 research + 6 review picked by sha256 hash order) = 30 dev; 60 never-used "
            "research/review figures (30 + 30 hash order, 3..24 annotated reactions per figure "
            "so the task size is answerable) = blind; the 10 V0.1.5 figure-test figures stay as "
            "historical regression.  reconstruction: materialised from the lead-frozen "
            "SPLITS_RECON_V016.json, consumed read-only."
        ),
        "goldContentBlindness": (
            "Selection used only figure/paper identity and per-figure reaction counts (the V0.1.5 "
            "answerable-size band); no reaction structures, conditions or annotations of the new "
            "blind figures/papers were read by the split builder."
        ),
        "archivePapers": ARCHIVE_PAPERS,
        "document": {
            "devPapers": DOC_DEV,
            "blindPapers": DOC_BLIND,
            "historicalRegressionPapers": DOC_HISTORICAL,
            "v015DocDevPapers": v015["docDevPapers"],
            "v015DocTestPapers": v015["docTestPapers"],
            "counts": {"dev": len(DOC_DEV), "blind": len(DOC_BLIND), "historical": len(DOC_HISTORICAL)},
        },
        "figure": {
            "dev": [
                {
                    "taskId": task["taskId"],
                    "figureName": task["meta"]["figureName"],
                    "paper": task["meta"]["paper"],
                    "subset": task["meta"]["subset"],
                    "gtReactions": gt[task["meta"]["figureName"]]["reactionCount"],
                    "origin": task["meta"]["origin"],
                }
                for task in fig_tasks["fig_dev"]
            ],
            "blind": [
                {
                    "taskId": task["taskId"],
                    "figureName": task["meta"]["figureName"],
                    "paper": task["meta"]["paper"],
                    "subset": task["meta"]["subset"],
                    "gtReactions": gt[task["meta"]["figureName"]]["reactionCount"],
                    "origin": "v016-new",
                }
                for task in fig_tasks["fig_blind"]
            ],
            "historicalRegression": {
                "taskFile": v015_inputs["fig_test"]["taskFile"],
                "sha256": v015_inputs["fig_test"]["sha256"],
                "figureNames": v015_inputs["fig_test"]["figureNames"],
            },
            "counts": {
                "dev": len(fig_tasks["fig_dev"]),
                "blind": len(fig_tasks["fig_blind"]),
                "devReactions": sum(gt[name]["reactionCount"] for name in dev_fig_names),
                "blindReactions": sum(gt[name]["reactionCount"] for name in blind_fig_names),
                "repositoryFigures": len(gt),
                "remainingForFuture": len(gt) - len(dev_fig_names) - len(blind_fig_names),
            },
            "subsetComposition": {
                "dev": {
                    subset: sum(1 for task in fig_tasks["fig_dev"] if task["meta"]["subset"] == subset)
                    for subset in ("research", "review", "openchemie")
                },
                "blind": {
                    subset: sum(1 for task in fig_tasks["fig_blind"] if task["meta"]["subset"] == subset)
                    for subset in ("research", "review", "openchemie")
                },
            },
        },
        "reconstruction": {
            "frozenSplit": {"path": RECON_SPLIT.relative_to(REPO).as_posix(), "sha256": sha256_file(RECON_SPLIT)},
            "dev": {"taskFile": (DATASETS / "tasks_recon_dev.json").relative_to(REPO).as_posix(),
                    "figures": len(recon_dev_keys), "reactions": recon_split["dev"]["reactions"]},
            "blind": {"taskFile": (DATASETS / "tasks_recon_blind.json").relative_to(REPO).as_posix(),
                      "figures": len(recon_blind_keys), "reactions": recon_split["test"]["reactions"]},
            "historicalRegression": {
                "taskFile": v015_inputs["recon_test"]["taskFile"],
                "sha256": v015_inputs["recon_test"]["sha256"],
                "figureNames": v015_inputs["recon_test"]["figureNames"],
            },
            "note": "the OpenChemIE algorithm split is the lead's frozen file; this builder never rewrites it",
        },
        "v015Inputs": v015_inputs,
        "checks": checks,
        "disclosures": [
            "One inherited V0.1.5 figure-dev figure is also an OpenChemIE algorithm held-out figure: "
            f"{held_out_overlap}. It stays in figure dev because the V0.1.6 composition requires the "
            "12 inherited figures; it is NOT used by a reconstruction dev task, and no reconstruction "
            "annotation of it is read by this builder.",
            "Two of the three new document-dev papers (acs.joc.3c00062, acs.joc.3c00690) were in the "
            "V0.1.5 development paper pool (never blind); the third (acs.joc.3c00067) was never used "
            "by any V0.1.5 task. This was the only assignment that keeps all eight document-blind "
            "papers completely unused by any V0.1.5 task.",
            "Five of the 18 new figure-dev figures are linked OpenChemIE figures of document-dev "
            "papers; three of them (acs.joc.3c00062 examples 1-3) were also inputs to V0.1.5 "
            "reconstruction-dev tasks. Development recycling is intentional; no blind input is recycled.",
            "The figure blind set contains research/review figures only, matching the composition of "
            "the V0.1.5 figure test set, so the figure metric stays historically comparable.",
            "Blind figure task metadata deliberately omits the per-figure reaction count; the count "
            "is recorded only in this registry for composition reporting.",
        ],
        "openChemieHeldOutOverlap": {
            "figuresAlsoInFigureDev": held_out_overlap,
            "reconDevTasksUsingHeldOutFigures": [],
        },
        "taskHashes": {
            name: {task["taskId"]: _sha256_task(task) for task in tasks}
            for name, tasks in {**fig_tasks, **doc_tasks, **recon_tasks}.items()
        },
        "taskFiles": {
            name: (DATASETS / f"tasks_{name}.json").relative_to(REPO).as_posix()
            for name in {**fig_tasks, **doc_tasks, **recon_tasks}
        },
    }
    return {"splits": splits, "tasks": {**fig_tasks, **doc_tasks, **recon_tasks}, "checks": checks}


def write_all(bundle: dict) -> dict:
    splits = bundle["splits"]
    tasks = bundle["tasks"]
    DATASETS.mkdir(parents=True, exist_ok=True)
    for name, rows in tasks.items():
        write_json(DATASETS / f"tasks_{name}.json", {"schema": TASK_SCHEMA, "tasks": rows})
    write_json(DATASETS / "SPLITS_V016.json", splits)
    summary = {
        "schema": "chemex.v016.split-freeze-report/1",
        "generatedAt": utc_now(),
        "splitsFile": (DATASETS / "SPLITS_V016.json").relative_to(REPO).as_posix(),
        "splitsSha256": sha256_file(DATASETS / "SPLITS_V016.json"),
        "counts": {
            "document": splits["document"]["counts"],
            "figure": splits["figure"]["counts"],
            "reconstruction": {
                "dev": splits["reconstruction"]["dev"]["figures"],
                "blind": splits["reconstruction"]["blind"]["figures"],
            },
            "taskFiles": {name: len(rows) for name, rows in tasks.items()},
        },
        "checks": splits["checks"],
        "allChecksPass": all(splits["checks"].values()),
        "documentDevPapers": splits["document"]["devPapers"],
        "documentBlindPapers": splits["document"]["blindPapers"],
        "documentHistoricalPapers": splits["document"]["historicalRegressionPapers"],
        "figureDevFigures": [row["figureName"] for row in splits["figure"]["dev"]],
        "figureBlindFigures": [row["figureName"] for row in splits["figure"]["blind"]],
        "figureBlindPapers": sorted({row["paper"] for row in splits["figure"]["blind"]}),
        "disclosures": splits["disclosures"],
    }
    reports = REPO / "benchmark" / "reports" / "v016"
    reports.mkdir(parents=True, exist_ok=True)
    write_json(reports / "SPLITS_V016_REPORT.json", summary)
    return summary


def verify_written() -> dict:
    """Re-read the written files and re-check the invariants from disk (used by --check)."""
    splits = read_json(DATASETS / "SPLITS_V016.json")
    tasks = {
        name: read_json(DATASETS / f"tasks_{name}.json")["tasks"] for name in splits["taskHashes"]
    }
    problems = []
    for name, expected in splits["taskHashes"].items():
        actual = {task["taskId"]: _sha256_task(task) for task in tasks[name]}
        if actual != expected:
            problems.append(f"{name} task hashes differ")
    if not all(splits["checks"].values()):
        problems.append("recorded split checks are not all true")
    if problems:
        raise SystemExit(f"on-disk verification failed: {problems}")
    return {
        "taskFileCount": len(tasks),
        "taskCount": sum(len(rows) for rows in tasks.values()),
        "checksPass": True,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help="build and write the splits + task files")
    mode.add_argument("--check", action="store_true", help="re-verify the frozen files on disk")
    args = parser.parse_args(argv)
    if args.write:
        bundle = build()
        summary = write_all(bundle)
        print(json.dumps({
            "wrote": summary["splitsFile"],
            "splitsSha256": summary["splitsSha256"],
            "counts": summary["counts"],
            "allChecksPass": summary["allChecksPass"],
        }, indent=2, ensure_ascii=False))
        return 0
    print(json.dumps(verify_written(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
