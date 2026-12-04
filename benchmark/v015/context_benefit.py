"""Quantify the value of document context: D01 (single figure) vs D04 (full paper PDF).

The OpenChemIE/ChemEAGLE linked figures give a natural controlled comparison: for a figure that
belongs to one of the 19 archived papers, the *same* reaction can be extracted from

* **D01** — the figure image alone (figure-level task), and
* **D04** — the complete paper PDF (document-level task).

Only reactions that appear BOTH in the figure annotation and in the paper's Reaxys reference are
used, because those are the reactions both inputs can in principle provide.  Recall is counted per
reaction with the ChemEAGLE-compatible structure matching, so the comparison is paired by reaction.

Usage::

    python -X utf8 -m benchmark.v015.context_benefit \
        --figure-run v015-fig-dev-B02-opt --doc-run v015-doc-dev-B02-opt \
        --out benchmark/reports/v015/CONTEXT_BENEFIT.json
"""
from __future__ import annotations

import argparse
from pathlib import Path

from benchmark.v015 import chemeagle_compat as ce
from benchmark.v015.common import REPO, read_json, utc_now, write_json

RUNS = REPO / "benchmark" / "runs"
DATASETS = REPO / "benchmark" / "datasets" / "v015"


def _sample_reactions(record: dict) -> list[dict]:
    answer = record.get("answer")
    if not isinstance(answer, dict):
        return []
    rows = answer.get("reactions")
    return [row for row in rows or [] if isinstance(row, dict)]


def _signatures(reactions: list[dict]) -> list[tuple[str, str]]:
    out = []
    for reaction in reactions:
        signature = ce.reaxys_signature(reaction)
        if signature:
            out.append(signature)
    return out


def _matched(predictions: list[tuple[str, str]], reference: list[tuple[str, str]]) -> set[int]:
    """Indices of reference signatures recovered by the prediction list."""
    position = {signature: index for index, signature in enumerate(reference)}
    adjacency = [[position[signature]] if signature in position else [] for signature in predictions]
    from benchmark.v015 import chemeagle_compat  # noqa: PLC0415

    pair_right = [-1] * len(reference)

    def bfs(pair_left, pair_right):
        queue = []
        distance = [-1] * len(predictions)
        for node in range(len(predictions)):
            if pair_left[node] == -1:
                distance[node] = 0
                queue.append(node)
        found = False
        head = 0
        while head < len(queue):
            node = queue[head]
            head += 1
            for target in adjacency[node]:
                partner = pair_right[target]
                if partner == -1:
                    found = True
                elif distance[partner] == -1:
                    distance[partner] = distance[node] + 1
                    queue.append(partner)
        return found, distance

    pair_left = [-1] * len(predictions)

    def dfs(node, distance):
        for target in adjacency[node]:
            partner = pair_right[target]
            if partner == -1 or (distance[partner] == distance[node] + 1 and dfs(partner, distance)):
                pair_left[node] = target
                pair_right[target] = node
                return True
        distance[node] = -1
        return False

    distance = [-1] * len(predictions)
    while True:
        found, distance = bfs(pair_left, pair_right)
        if not found:
            break
        for node in range(len(predictions)):
            if pair_left[node] == -1:
                dfs(node, distance)
    return {index for index, node in enumerate(pair_right) if node != -1}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--figure-run", required=True)
    parser.add_argument("--doc-run", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--figure-tasks", default=str(DATASETS / "tasks_fig_dev.json"))
    parser.add_argument("--doc-tasks", default=str(DATASETS / "tasks_doc_dev.json"))
    args = parser.parse_args(argv)

    linked = read_json(DATASETS / "LINKED_FIGURES.json")["figures"]
    figure_gt = read_json(REPO / "_data" / "v015" / "derived" / "GT_FIGURE.json")["figures"]
    document_gt = read_json(REPO / "_data" / "v015" / "derived" / "GT_DOCUMENT.json")["papers"]

    figure_tasks = {task["taskId"]: task for task in read_json(Path(args.figure_tasks))["tasks"]}
    doc_tasks = {task["taskId"]: task for task in read_json(Path(args.doc_tasks))["tasks"]}
    figure_by_name = {task["meta"]["figureName"]: task["taskId"] for task in figure_tasks.values()}
    paper_by_task = {task["meta"]["paper"]: task["taskId"] for task in doc_tasks.values()}

    per_paper = {}
    rows = []
    for figure_name, info in sorted(linked.items()):
        paper = info["paper"]
        if figure_name not in figure_by_name or paper not in paper_by_task:
            continue
        figure_task = figure_by_name[figure_name]
        doc_task = paper_by_task[paper]
        figure_record = read_json(RUNS / args.figure_run / "raw" / f"{figure_task}.json")
        doc_record = read_json(RUNS / args.doc_run / "raw" / f"{doc_task}.json")
        if figure_record.get("status") != "ok" or doc_record.get("status") != "ok":
            continue
        reaxys = {
            signature
            for row in document_gt[paper]
            if (signature := (tuple(row["signature"]) if row.get("signature") else None))
        }
        linkable = []
        for reaction in figure_gt[figure_name]["reactions"]:
            signature = ce.reaxys_signature(reaction)
            if signature and signature in reaxys:
                linkable.append(signature)
        if not linkable:
            continue
        figure_predictions = _signatures(_sample_reactions(figure_record))
        doc_predictions = _signatures(_sample_reactions(doc_record))
        figure_hits = _matched(figure_predictions, linkable)
        doc_hits = _matched(doc_predictions, linkable)
        both = figure_hits & doc_hits
        only_figure = figure_hits - doc_hits
        only_doc = doc_hits - figure_hits
        per_paper.setdefault(paper, {"linkable": 0, "figureHits": 0, "docHits": 0, "both": 0,
                                     "onlyFigure": 0, "onlyDoc": 0, "figures": []})
        block = per_paper[paper]
        block["linkable"] += len(linkable)
        block["figureHits"] += len(figure_hits)
        block["docHits"] += len(doc_hits)
        block["both"] += len(both)
        block["onlyFigure"] += len(only_figure)
        block["onlyDoc"] += len(only_doc)
        block["figures"].append(
            {
                "figure": figure_name,
                "linkable": len(linkable),
                "figureHits": len(figure_hits),
                "docHits": len(doc_hits),
            }
        )
        rows.append({"paper": paper, "figure": figure_name, "linkable": len(linkable),
                     "figureHits": len(figure_hits), "docHits": len(doc_hits)})

    total_linkable = sum(row["linkable"] for row in rows)
    total_figure = sum(row["figureHits"] for row in rows)
    total_doc = sum(row["docHits"] for row in rows)
    total_both = sum(row["both"] for row in per_paper.values())
    total_only_figure = sum(row["onlyFigure"] for row in per_paper.values())
    total_only_doc = sum(row["onlyDoc"] for row in per_paper.values())
    report = {
        "schema": "chemex.v015.context-benefit/1",
        "generatedAt": utc_now(),
        "design": (
            "Paired D01 (figure image only) vs D04 (full paper PDF) recall on the reactions that "
            "are annotated in BOTH the figure gold and the paper's Reaxys reference."
        ),
        "figureRun": args.figure_run,
        "documentRun": args.doc_run,
        "papers": per_paper,
        "rows": rows,
        "totals": {
            "papers": len(per_paper),
            "figures": len(rows),
            "linkableReactions": total_linkable,
            "figureArmHits": total_figure,
            "documentArmHits": total_doc,
            "figureArmRecall": total_figure / total_linkable if total_linkable else None,
            "documentArmRecall": total_doc / total_linkable if total_linkable else None,
            "deltaRecall": (total_doc - total_figure) / total_linkable if total_linkable else None,
            "bothHits": total_both,
            "onlyFigureHits": total_only_figure,
            "onlyDocumentHits": total_only_doc,
            "bothMissed": total_linkable - total_figure - total_doc + total_both,
        },
        "interpretation": (
            "A positive deltaRecall means the full paper let the agent recover reactions that the "
            "figure alone did not; onlyDocumentHits vs onlyFigureHits shows whether the extra "
            "context added information or just added noise. Requires identical model/budget/prompt "
            "family and the frozen toolset fingerprint of the compared runs."
        ),
    }
    out = Path(args.out)
    write_json(out, report)
    totals = report["totals"]
    print(f"papers={totals['papers']} figures={totals['figures']} linkable={totals['linkableReactions']}")
    print(f"figureRecall={totals['figureArmRecall']} documentRecall={totals['documentArmRecall']} delta={totals['deltaRecall']}")
    print(f"both={totals['bothHits']} onlyFigure={totals['onlyFigureHits']} onlyDocument={totals['onlyDocumentHits']} missed={totals['bothMissed']}")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
