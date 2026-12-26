"""Compare source retrieval against prior pilot citations. No model, ledger or network access."""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from chemex import paths
from chemex.benchmarks.evidence_lookup import by_structure, load_index, lookup
from chemex.engine import recursive, si_index
from chemex.state.db import _norm_quote
from chemex.tools.util import read_json

ROOT = paths.ROOT
PILOT = ROOT / "docs/reports/chemex_pilot22"
LITERATURE = ROOT / "data/literature/pipeline"


def score(results, target):
    """Common metric: same source PDF, page in range, draft quote present after normalization."""
    wanted = _norm_quote(target["quote"])
    matches = [
        i
        for i, (doc, start, end, text) in enumerate(results, 1)
        if doc == target["doc_id"]
        and start <= target["page"] <= end
        and wanted
        and wanted in _norm_quote(text)
    ]
    return Counter(
        {
            "top1": int(1 in matches),
            "top3": int(any(i <= 3 for i in matches)),
            "any_hit": int(bool(matches)),
            "characters": sum(len(item[3]) for item in results),
        }
    )


def transfer(root):
    """Different papers, queries and scoring. No blind data, reviews or production DB."""
    counts = Counter()
    for path in sorted((ROOT / "data/reactions/p6c_state/skills").glob("W*/state.json")):
        mirror = read_json(path)
        rows = [x for x in mirror["units"] if x.get("hrms_target")]
        if not rows:
            continue
        docs = recursive._documents(ROOT, mirror["paper_id"])
        indexed = []
        for d in docs:
            data, origin = load_index(d, root)
            counts[origin] += 1
            indexed.append((d, data))
        old_ids = {}
        for old in mirror["meta"]["documents"]:
            matches = [
                d["doc_id"]
                for d in docs
                if d["doc_type"] == old["doc_type"]
                and old["pdf_path"]
                .replace("\\", "/")
                .endswith("/" + Path(d["pdf_path"]).relative_to(ROOT).as_posix())
            ]
            if len(matches) != 1:
                raise ValueError("Cannot uniquely map a historical document")
            old_ids[old["doc_id"]] = matches[0]
        for row in rows:
            counts["n"] += 1
            label = row["product_label"]
            by_label = list(lookup(indexed, label)) if label else []
            by_mz = by_structure(indexed, row["product_smiles"]) if row["product_smiles"] else []
            counts["multiple_mass_hits"] += int(len(by_mz) > 1)
            target = row["hrms_target"]
            for name, hits in [
                ("label", by_label),
                ("structure", by_mz),
                ("label_then_structure", by_label + by_mz),
            ]:
                candidates = {}
                for h in hits:
                    found = si_index._FOUND_RE.search(h["quote"])
                    value = h["found"] if "found" in h else found[1]
                    candidates[(h["doc_id"], h["page"], float(value))] = None
                expected = (old_ids[target["doc_id"]], target["page"], float(target["observed_mz"]))
                counts[name + "_top3"] += int(expected in list(candidates)[:3])
    return counts


def run(root):
    # Use the sibling project's actual read-only hybrid implementation as a baseline.
    sys.path.insert(0, str(ROOT / "code/litscout/scripts"))
    try:
        import rag_query
    finally:
        sys.path.pop(0)

    manifest = read_json(LITERATURE / "derived/rag/manifest.json")
    hashes = {
        (f["paper_id"], f["doc_type"], f["file_path"]): f["sha256"]
        for f in manifest["files"]
        if f["chunk_count"] > 0
    }

    def source_span(hit, doc_ids):
        kind = hit["doc_type"]
        sha = hashes.get((hit["paper_id"], kind, hit["file_path"]))
        return doc_ids.get((kind, sha)), hit["page_start"], hit["page_end"], hit["text"]

    totals, counters = Counter(), {"hybrid": Counter(), "label_hrms": Counter()}
    details, misses = {}, []
    for source in sorted(PILOT.glob("W*.json")):
        paper = source.stem
        docs = recursive._documents(ROOT, paper)
        indexed, doc_ids = [], {}
        for d in docs:
            payload, origin = load_index(d, root)
            totals[origin] += 1
            totals["pages"] += len(payload["pages"])
            indexed.append((d, payload))
            doc_ids[d["doc_type"], d["sha256"]] = d["doc_id"]
            totals["warm_hits"] += int(load_index(d, root)[1] == "hit")
        totals["rag_docs"] += len(
            {
                (kind, sha)
                for (pid, kind, _), sha in hashes.items()
                if pid == paper and (kind, sha) in doc_ids
            }
        )
        rows = read_json(source)["items"]
        refs = [e for row in rows for e in row["evidence"]]
        totals["quote_pages"] += len({(e["doc_id"], e["page"]) for e in refs if "quote" in e})
        totals["unique_boxes"] += len(
            {(e["doc_id"], e["page"], tuple(e["bbox"])) for e in refs if "bbox" in e}
        )
        totals["local_labels"] += len(
            {p["label"] for row in rows for p in row["reactants"] + row["products"]}
        )
        corpus = [
            source_span(hit, doc_ids)
            for hit in rag_query.iter_chunks(LITERATURE, filters={"paper_id": paper})
        ]
        counts = Counter()
        totals["records"] += len(rows)
        totals["groups"] += len({r["group"] for r in rows})
        for row in rows:
            totals["participant_refs"] += len(row["reactants"] + row["products"])
            totals["quote_refs"] += sum("quote" in e for e in row["evidence"])
            totals["bbox_refs"] += sum("bbox" in e for e in row["evidence"])
            if not row.get("hrms"):
                continue
            label = row["products"][0]["label"]
            # No answer, target page, doc type or mass enters either query.
            base = rag_query.rag_query(
                LITERATURE,
                f"{label} HRMS",
                top_k=3,
                filters={"paper_id": paper},
                mode="hybrid",
                expand_citations=False,
            )
            chunks = [source_span(hit, doc_ids) for hit in base["results"]]
            hits = list(lookup(indexed, label))
            segments = [(h["doc_id"], h["page"], h["page"], h["quote"]) for h in hits[:3]]
            target = row["evidence"][row["hrms"]["ref"]]
            counts["in_corpus"] += score(corpus, target)["any_hit"]
            counts["n"] += 1
            totals["flagged"] += int(any(h["flags"] for h in hits))
            totals["cross_page"] += int(any(h["heading"]["page"] != h["page"] for h in hits))
            totals["n"] += 1
            for method, results in (("hybrid", chunks), ("label_hrms", segments)):
                metrics = score(results, target)
                counters[method].update(metrics)
                counts[method] += metrics["top3"]
                if method == "label_hrms" and not metrics["top3"]:
                    misses.append([paper, row["id"], label])
            counters["label_hrms"]["characters"] += sum(len(h["heading"]["quote"]) for h in hits[:3])
            totals["ambiguous"] += int(len(hits) > 1)
        if counts:
            details[paper] = counts
    if not totals["n"]:
        raise RuntimeError("No historical HRMS references found")
    return {
        "legacy_transfer": transfer(root),
        "counts": totals,
        "top3_by_paper": details,
        "retrieval": counters,
        "label_hrms_misses": misses,
        "rag_built": manifest["built_at"],
    }


if __name__ == "__main__":
    with TemporaryDirectory(prefix="chemex-evidence-") as tmp:
        print(json.dumps(run(Path(tmp)), ensure_ascii=False, indent=2))
