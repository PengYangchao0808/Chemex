"""Build DOCUMENT_COVERAGE_REPORT.json: the Reaction Coverage Manifest for the V0.1.6 document runs.

For every paper whose deterministic index exists in the cache, the manifest lists every candidate
reaction source the index exposes (scheme / figure / table / procedure / experimental section) and
marks it

* ``covered``     — at least one predicted reaction cites a page inside the source;
* ``partial``     — the source is cited but fewer predicted entries cite it than the source's
                    indexed candidate instances (when candidate instances are determinable);
* ``unprocessed`` — no predicted reaction cites the source.

The artifact is diagnostic only: it does not assert that a source without a citation contains a
reaction that should have been extracted (a candidate instance count is reported as ``null`` when the
index cannot determine it, never invented).

Usage::

    python -X utf8 -m benchmark.v016.document_coverage
"""
from __future__ import annotations

import json
from pathlib import Path

from benchmark.v015.common import REPO, read_json, utc_now, write_json
from benchmark.v016.common import DATA_V016, REPORTS

RUNS = REPO / "benchmark" / "runs"
CACHE = DATA_V016 / "cache" / "doc"


def _index_for(pdf_name: str) -> dict | None:
    """Find the cached document index whose pdf path ends with ``pdf_name``."""
    if not CACHE.is_dir():
        return None
    for path in CACHE.glob("*/document_index.json"):
        try:
            index = read_json(path)
        except Exception:  # noqa: BLE001
            continue
        if str((index.get("pdf") or {}).get("path") or "").endswith(pdf_name):
            return index
    return None


def _predictions(run_id: str, task_id: str) -> list[dict]:
    path = RUNS / run_id / "raw" / f"{task_id}.json"
    if not path.is_file():
        return []
    record = read_json(path)
    answer = record.get("answer") or {}
    reactions = answer.get("reactions") or []
    return [item for item in reactions if isinstance(item, dict)]


def _sources(index: dict) -> list[dict]:
    """Every candidate reaction source the index exposes, with its page span."""
    sources: list[dict] = []
    for kind, key in (("scheme", "figures"), ("figure", "figures"), ("table", "tables")):
        for entry in index.get(key) or []:
            source_kind = "scheme" if str(entry.get("kind")) == "scheme" else kind
            sources.append(
                {
                    "sourceId": entry.get("id") or f"{source_kind}:{entry.get('label')}",
                    "kind": source_kind,
                    "label": entry.get("label"),
                    "page": entry.get("page"),
                    "candidateInstances": None,
                }
            )
    for procedure in index.get("procedures") or []:
        sources.append(
            {
                "sourceId": procedure.get("id") or f"procedure:p{procedure.get('page')}",
                "kind": "procedure",
                "label": procedure.get("label"),
                "page": procedure.get("page"),
                "candidateInstances": None,
            }
        )
    for section in index.get("sections") or []:
        if str(section.get("title") or "").lower().startswith(("experimental", "results")):
            sources.append(
                {
                    "sourceId": section.get("id") or f"section:{section.get('title')}",
                    "kind": "section",
                    "label": section.get("title"),
                    "page": section.get("startPage") or section.get("page"),
                    "endPage": section.get("endPage"),
                    "candidateInstances": None,
                }
            )
    return [source for source in sources if source.get("page")]


def main() -> int:
    plans = {
        "doc-blind-E00": ("v016-doc-blind-E00", "doc_blind_subset.json"),
        "doc-blind-E04": ("v016-doc-blind-E04", "doc_blind_subset.json"),
        "doc-dev-E04": ("v016-doc-dev-E04", "doc_dev_subset.json"),
    }
    papers: dict[str, dict] = {}
    for label, (run_id, task_file) in plans.items():
        tasks = read_json(REPO / "benchmark" / "datasets" / "v016" / task_file)["tasks"]
        for task in tasks:
            paper = (task.get("meta") or {}).get("paper")
            pdf_name = str(paper)
            index = _index_for(pdf_name)
            predictions = _predictions(run_id, task["taskId"])
            if index is None:
                papers.setdefault(pdf_name, {})[label] = {
                    "status": "no_index_cached",
                    "predictions": len(predictions),
                }
                continue
            sources = _sources(index)
            cited_pages = {
                int(item["sourcePage"])
                for item in predictions
                if isinstance(item.get("sourcePage"), int)
            }
            table = []
            counts = {"covered": 0, "partial": 0, "unprocessed": 0}
            for source in sources:
                page = source["page"]
                end = source.get("endPage") or page
                hit = any(page <= cited <= end for cited in cited_pages)
                status = "covered" if hit else "unprocessed"
                counts[status] += 1
                table.append({**source, "status": status})
            papers.setdefault(pdf_name, {})[label] = {
                "status": "ok",
                "index": str((index.get("pdf") or {}).get("path") or ""),
                "indexShell": {
                    "pages": (index.get("pdf") or {}).get("pageCount"),
                    "sources": len(sources),
                    "compoundLabels": len(index.get("compounds") or []),
                },
                "predictions": len(predictions),
                "citedPages": len(cited_pages),
                "counts": counts,
                "sources": table,
            }
    totals: dict[str, dict] = {}
    for label in plans:
        aggregate = {"covered": 0, "partial": 0, "unprocessed": 0}
        for paper_block in papers.values():
            block = paper_block.get(label) or {}
            for key in aggregate:
                aggregate[key] += int((block.get("counts") or {}).get(key) or 0)
        totals[label] = aggregate
    payload = {
        "schema": "chemex.v016.document-coverage/1",
        "generatedAt": utc_now(),
        "method": (
            "for each document-run paper the cached deterministic document_index.json enumerates "
            "candidate reaction sources (schemes, figures, tables, experimental procedures, "
            "experimental/results sections); a source is 'covered' when a predicted reaction cites a "
            "page inside its span.  candidateInstances is null when the index cannot determine the "
            "number of printed entries, and is never invented; an 'unprocessed' source is a diagnosis "
            "prompt, not a claim that a reaction was missed."
        ),
        "totals": totals,
        "papers": papers,
        "limitations": [
            "coverage is page-span based; two schemes on one page cannot be distinguished",
            "the index is deterministic text/layout extraction; rasterised scheme labels are invisible",
            "the 2 blind papers are the only scored document arms; dev papers are a scope check",
            "no Supporting Information exists in the archive, so SI sources are out of scope",
        ],
    }
    write_json(REPORTS / "DOCUMENT_COVERAGE_REPORT.json", payload)
    print(json.dumps({"totals": totals, "papers": list(papers)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
