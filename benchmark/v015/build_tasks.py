"""Build the V0.1.5 task files and the frozen split registry.

Two disjoint DOI pools are declared up front so that no paper (and therefore no figure from that
paper) can appear in both the development and the blind-test side:

* ``DEV_PAPERS``  — five articles with figures in the 78-figure OpenChemIE/ChemEAGLE linked set;
* ``TEST_PAPERS`` — five different articles from the same 19-PDF archive.

Figure-only tasks that cannot be tied to a paper (research/review figures whose names do not encode
a DOI and whose papers are not in the 19-PDF archive) are split by figure name instead and are
disjoint by construction.

Writes (all under ``benchmark/datasets/v015``)::

    SPLITS.json               frozen split registry (dev/test assignment + disjointness proof)
    LINKED_FIGURES.json       figure <-> paper mapping and figure-GT <-> Reaxys reaction overlap
    tasks_fig_dev.json        figure-level extraction, development
    tasks_fig_test.json       figure-level extraction, blind test
    tasks_recon_dev.json      R-group reconstruction, development
    tasks_recon_test.json     R-group reconstruction, blind test
    tasks_doc_dev.json        full-paper extraction, development
    tasks_doc_test.json       full-paper extraction, blind test
"""
from __future__ import annotations

import random
from pathlib import Path

from benchmark.v015 import chemeagle_compat as ce
from benchmark.v015.common import (
    DATA,
    DATASETS,
    GT_DIR,
    IMAGE_DIR,
    OPENCHMIE,
    PDF_DIR,
    REPO,
    read_json,
    sha256_file,
    utc_now,
    write_json,
)
from benchmark.v015.prompts import DOC_PROMPT, FIG_PROMPT, RECON_PROMPT

SEED = 20261204
REPO_REL = Path(".")

DEV_PAPERS = [
    "acs.joc.2c00176.pdf",
    "acs.joc.3c01355.pdf",
    "acs.joc.3c00690.pdf",
    "acs.joc.3c00062.pdf",
    "acs.joc.2c02738.pdf",
]
TEST_PAPERS = [
    "acs.orglett.2c03765.pdf",
    "acs.joc.3c00999.pdf",
    "acs.joc.3c00976.pdf",
    "acs.orglett.3c01437.pdf",
    "acs.joc.3c01427.pdf",
]
DOC_DEV_PAPERS = ["acs.joc.2c00176.pdf", "acs.joc.3c01355.pdf"]
DOC_TEST_PAPERS = ["acs.orglett.2c03765.pdf", "acs.joc.3c00999.pdf"]

# Figure counts kept inside this band so one task is answerable inside the tool budget.
MIN_GT_REACTIONS = 3
MAX_GT_REACTIONS = 24
MIN_RECON_EXAMPLES = 4
MAX_RECON_EXAMPLES = 18


def _paper_slug(name: str) -> str:
    """acs.joc.2c00176 example 1.png -> acs.joc.2c00176"""
    stem = Path(name).stem
    return stem.split(" example ")[0]


def _load_gt() -> dict[str, dict]:
    out = {}
    for subset in ("openchemie", "research", "review"):
        entries = read_json(GT_DIR / f"GT_{subset}.json")
        for entry in entries:
            out[entry["file_name"]] = {"subset": subset, "reactions": entry.get("reactions") or []}
    return out


def _load_openchemie() -> dict[str, dict]:
    entries = read_json(OPENCHMIE / "r_group_resolution_data.json")
    return {entry["file_name"]: entry for entry in entries}


def _load_reaxys() -> dict[str, set]:
    raw = read_json(PDF_DIR / "reaxys_data.json")
    return {
        paper: {sig for sig in (ce.normalize_reaction_smiles(item) for item in reactions) if sig}
        for paper, reactions in raw.items()
    }


def _fig_task(task_id: str, figure_name: str, prompt: str, meta: dict) -> dict:
    return {
        "taskId": task_id,
        "track": "figure",
        "inputFiles": [
            {"src": (IMAGE_DIR / figure_name).relative_to(REPO).as_posix(), "dst": "figure.png"}
        ],
        "prompt": prompt,
        "meta": meta,
    }


def _recon_task(task_id: str, figure_name: str, meta: dict) -> dict:
    src = (OPENCHMIE / "diagrams" / "r_group_resolution_diagrams" / figure_name).relative_to(REPO)
    return {
        "taskId": task_id,
        "track": "reconstruction",
        "inputFiles": [{"src": src.as_posix(), "dst": "figure.png"}],
        "prompt": RECON_PROMPT,
        "meta": meta,
    }


def _doc_task(task_id: str, paper: str, meta: dict) -> dict:
    src = (PDF_DIR / paper).relative_to(REPO)
    return {
        "taskId": task_id,
        "track": "document",
        "inputFiles": [{"src": src.as_posix(), "dst": "paper.pdf"}],
        "prompt": DOC_PROMPT,
        "meta": meta,
    }


def _eligible(gt: dict, names: list[str]) -> list[str]:
    return [
        name
        for name in names
        if MIN_GT_REACTIONS <= len(gt[name]["reactions"]) <= MAX_GT_REACTIONS
    ]


def build() -> dict:
    gt = _load_gt()
    recon = _load_openchemie()
    reaxys = _load_reaxys()
    rng = random.Random(SEED)

    figure_images = {p.name for p in IMAGE_DIR.iterdir() if p.is_file()}

    # --- figure-level split -------------------------------------------------------------
    research = sorted(name for name, entry in gt.items() if entry["subset"] == "research")
    review = sorted(name for name, entry in gt.items() if entry["subset"] == "review")
    linked_all = sorted(name for name in gt if _paper_slug(name) + ".pdf" in set(reaxys))
    dev_paper_set = set(DEV_PAPERS)
    test_paper_set = set(TEST_PAPERS)
    linked_dev = [n for n in linked_all if _paper_slug(n) + ".pdf" in dev_paper_set]
    linked_test = [n for n in linked_all if _paper_slug(n) + ".pdf" in test_paper_set]

    research_ok = _eligible(gt, research)
    review_ok = _eligible(gt, review)
    rng.shuffle(research_ok)
    rng.shuffle(review_ok)
    fig_dev_research = sorted(research_ok[:4])
    fig_dev_review = sorted(review_ok[:4])
    # Force-include linked figures from the document-dev papers so the D01-vs-D04 context
    # comparison has at least one figure per document task; fill the rest deterministically.
    doc_dev_set = set(DOC_DEV_PAPERS)
    forced = sorted(n for n in linked_dev if _paper_slug(n) + ".pdf" in doc_dev_set)
    rest = [n for n in linked_dev if n not in forced]
    fig_dev_linked = sorted(forced + sorted(rest)[: max(0, 4 - len(forced))])
    fig_dev = fig_dev_research + fig_dev_review + fig_dev_linked

    remaining_research = [n for n in research_ok if n not in fig_dev]
    remaining_review = [n for n in review_ok if n not in fig_dev]
    fig_test = sorted(remaining_research[:5]) + sorted(remaining_review[:5])

    # --- reconstruction split (OpenChemIE 78 figures) -----------------------------------
    recon_names = sorted(recon)
    recon_dev_pool = sorted(
        n for n in recon_names
        if _paper_slug(n) + ".pdf" in dev_paper_set and MIN_RECON_EXAMPLES <= len(recon[n]["detailed_reactions"]) <= MAX_RECON_EXAMPLES
    )
    recon_test_pool = sorted(
        n for n in recon_names
        if _paper_slug(n) + ".pdf" in test_paper_set and MIN_RECON_EXAMPLES <= len(recon[n]["detailed_reactions"]) <= MAX_RECON_EXAMPLES
    )
    recon_dev = recon_dev_pool[:10]
    recon_test = recon_test_pool[:8]

    # --- document split -----------------------------------------------------------------
    doc_dev = list(DOC_DEV_PAPERS)
    doc_test = list(DOC_TEST_PAPERS)

    tasks = {
        "fig_dev": [
            _fig_task(
                f"v015-fig-dev-{index:02d}",
                name,
                FIG_PROMPT,
                {"figureName": name, "subset": gt[name]["subset"], "split": "dev",
                 "gtReactions": len(gt[name]["reactions"]), "paper": _paper_slug(name) + ".pdf"},
            )
            for index, name in enumerate(fig_dev, 1)
        ],
        "fig_test": [
            _fig_task(
                f"v015-fig-test-{index:02d}",
                name,
                FIG_PROMPT,
                {"figureName": name, "subset": gt[name]["subset"], "split": "test",
                 "gtReactions": len(gt[name]["reactions"])},
            )
            for index, name in enumerate(fig_test, 1)
        ],
        "recon_dev": [
            _recon_task(
                f"v015-recon-dev-{index:02d}",
                name,
                {"figureName": name, "split": "dev",
                 "goldExamples": len(recon[name]["detailed_reactions"]),
                 "paper": _paper_slug(name) + ".pdf"},
            )
            for index, name in enumerate(recon_dev, 1)
        ],
        "recon_test": [
            _recon_task(
                f"v015-recon-test-{index:02d}",
                name,
                {"figureName": name, "split": "test",
                 "goldExamples": len(recon[name]["detailed_reactions"]),
                 "paper": _paper_slug(name) + ".pdf"},
            )
            for index, name in enumerate(recon_test, 1)
        ],
        "doc_dev": [
            _doc_task(f"v015-doc-dev-{index:02d}", paper,
                      {"paper": paper, "split": "dev",
                       "reaxysReactions": len(reaxys.get(paper, set()))})
            for index, paper in enumerate(doc_dev, 1)
        ],
        "doc_test": [
            _doc_task(f"v015-doc-test-{index:02d}", paper,
                      {"paper": paper, "split": "test",
                       "reaxysReactions": len(reaxys.get(paper, set()))})
            for index, paper in enumerate(doc_test, 1)
        ],
    }

    # --- linked figures: figure GT <-> Reaxys overlap -----------------------------------
    linked = {}
    for name in linked_all:
        paper = _paper_slug(name) + ".pdf"
        sigs = reaxys.get(paper, set())
        fig_sigs = [ce.reaxys_signature(rxn) for rxn in gt[name]["reactions"]]
        hit = [sig for sig in fig_sigs if sig in sigs]
        linked[name] = {
            "paper": paper,
            "split": "dev" if paper in dev_paper_set else ("test" if paper in test_paper_set else "unused"),
            "figureReactions": len(fig_sigs),
            "figureReactionsInReaxys": len(hit),
            "reaxysReactionsInPaper": len(sigs),
        }

    # --- disjointness proof --------------------------------------------------------------
    dev_fig_set = {task["meta"]["figureName"] for task in tasks["fig_dev"]}
    test_fig_set = {task["meta"]["figureName"] for task in tasks["fig_test"]}
    recon_dev_set = {task["meta"]["figureName"] for task in tasks["recon_dev"]}
    recon_test_set = {task["meta"]["figureName"] for task in tasks["recon_test"]}
    checks = {
        "figureSplitDisjoint": not (dev_fig_set & test_fig_set),
        "reconstructionSplitDisjoint": not (recon_dev_set & recon_test_set),
        "paperSplitDisjoint": not (set(DEV_PAPERS) & set(TEST_PAPERS)),
        "allPaperPdfsExist": all((PDF_DIR / paper).is_file() for paper in set(DEV_PAPERS) | set(TEST_PAPERS)),
        "allFigureImagesExist": all(name in figure_images for name in dev_fig_set | test_fig_set),
        "allReconImagesExist": all(
            (OPENCHMIE / "diagrams" / "r_group_resolution_diagrams" / name).is_file()
            for name in recon_dev_set | recon_test_set
        ),
        "docDevSubsetOfDevPapers": set(doc_dev) <= set(DEV_PAPERS),
        "docTestSubsetOfTestPapers": set(doc_test) <= set(TEST_PAPERS),
        "reconDevFiguresOnlyFromDevPapers": all(_paper_slug(n) + ".pdf" in dev_paper_set for n in recon_dev_set),
        "reconTestFiguresOnlyFromTestPapers": all(_paper_slug(n) + ".pdf" in test_paper_set for n in recon_test_set),
    }
    if not all(checks.values()):
        raise SystemExit(f"split invariant failed: {checks}")

    splits = {
        "schema": "chemex.v015.splits/1",
        "generatedAt": utc_now(),
        "seed": SEED,
        "devPapers": DEV_PAPERS,
        "testPapers": TEST_PAPERS,
        "unusedPapers": sorted(
            {Path(p).name for p in reaxys} - set(DEV_PAPERS) - set(TEST_PAPERS)
        ),
        "docDevPapers": doc_dev,
        "docTestPapers": doc_test,
        "figureDev": [task["meta"] for task in tasks["fig_dev"]],
        "figureTest": [task["meta"] for task in tasks["fig_test"]],
        "reconstructionDev": [task["meta"] for task in tasks["recon_dev"]],
        "reconstructionTest": [task["meta"] for task in tasks["recon_test"]],
        "checks": checks,
        "taskHashes": {
            name: {task["taskId"]: sha256_file_placeholder(task) for task in rows}
            for name, rows in tasks.items()
        },
    }

    for name, rows in {
        "tasks_fig_dev.json": tasks["fig_dev"],
        "tasks_fig_test.json": tasks["fig_test"],
        "tasks_recon_dev.json": tasks["recon_dev"],
        "tasks_recon_test.json": tasks["recon_test"],
        "tasks_doc_dev.json": tasks["doc_dev"],
        "tasks_doc_test.json": tasks["doc_test"],
    }.items():
        write_json(DATASETS / name, {"schema": "chemex.v015.tasks/1", "tasks": rows})
    write_json(DATASETS / "SPLITS.json", splits)
    write_json(DATASETS / "LINKED_FIGURES.json", {
        "schema": "chemex.v015.linked-figures/1",
        "generatedAt": utc_now(),
        "figures": linked,
    })
    return {
        "figDev": len(tasks["fig_dev"]),
        "figTest": len(tasks["fig_test"]),
        "reconDev": len(tasks["recon_dev"]),
        "reconTest": len(tasks["recon_test"]),
        "docDev": len(tasks["doc_dev"]),
        "docTest": len(tasks["doc_test"]),
        "linkedFigures": len(linked),
        "checks": checks,
        "figDevNames": sorted(dev_fig_set),
        "figTestNames": sorted(test_fig_set),
        "reconDevNames": sorted(recon_dev_set),
        "reconTestNames": sorted(recon_test_set),
    }


def sha256_file_placeholder(task: dict) -> str:
    """Hash the exact task payload minus volatile fields (prompt is hashed separately in runs)."""
    import hashlib
    import json

    payload = json.dumps(
        {"taskId": task["taskId"], "track": task["track"], "inputFiles": task["inputFiles"],
         "prompt": task["prompt"], "meta": task["meta"]},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def write_derived_gold() -> dict:
    """Write the normalised reference data the scorers read (local-only, gitignored).

    The third-party annotations are NOT redistributed: they are downloaded from the public
    archives by ``fetch_data.py`` and re-derived here, with every source hash recorded in
    ``INVENTORY.json``.  Only counts and hashes are committed.
    """
    derived = DATA / "derived"
    derived.mkdir(parents=True, exist_ok=True)
    gt_figure = {}
    for subset in ("openchemie", "research", "review"):
        for entry in read_json(GT_DIR / f"GT_{subset}.json"):
            gt_figure[entry["file_name"]] = {
                "subset": subset,
                "reactions": entry.get("reactions") or [],
            }
    write_json(derived / "GT_FIGURE.json", {
        "schema": "chemex.v015.gt-figure/1",
        "source": "ChemEAGLE Benchmark.zip GT/GT_{openchemie,research,review}.json (MIT)",
        "figures": gt_figure,
    })

    recon = {}
    for entry in read_json(OPENCHMIE / "r_group_resolution_data.json"):
        recon[entry["file_name"]] = {
            "reactionTemplate": entry.get("reaction_template") or {},
            "detailedReactions": entry.get("detailed_reactions") or {},
        }
    write_json(derived / "GT_RECON.json", {
        "schema": "chemex.v015.gt-recon/1",
        "source": "OpenChemIE r_group_resolution_data.json (78 figures, 1007 annotated reactions)",
        "figures": recon,
    })

    raw_reaxys = read_json(PDF_DIR / "reaxys_data.json")
    documents = {}
    for paper, reactions in raw_reaxys.items():
        rows = []
        for text in reactions:
            signature = ce.normalize_reaction_smiles(text)
            rows.append({"reactionSmiles": text, "signature": signature})
        documents[paper] = rows
    write_json(derived / "GT_DOCUMENT.json", {
        "schema": "chemex.v015.gt-document/1",
        "source": "ChemEAGLE PDF_groundtruth.zip reaxys_data.json (19 papers, 2149 Reaxys reactions)",
        "papers": documents,
    })
    return {
        "figureGt": len(gt_figure),
        "reconGt": len(recon),
        "documentGt": len(documents),
    }


if __name__ == "__main__":
    import json

    summary = build()
    summary["derived"] = write_derived_gold()
    print(json.dumps(summary, indent=2, ensure_ascii=False))
