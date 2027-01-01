"""Offline replay of original P6-C sources and the separate unified pilot. No review actions."""

import argparse
from collections import Counter
import json
from pathlib import Path
from chemex import paths
from chemex.engine import host_snapshot, reading
from chemex.engine.unified.graph import resolve
from chemex.engine.unified.identity import mass_check
from chemex.engine.unified.verify import endpoint_jobs, run_jobs, finish
from chemex.tools.si_sections import MASS
from chemex.tools.util import canonical_json, read_json, sha256_file, write_json_atomic


def pilot(root, workers):
    snap = host_snapshot.source({})
    manifest = read_json(snap / "manifest.json")["files"]

    def checked(relative):
        file = snap / relative
        if not file.resolve().is_relative_to(snap) or sha256_file(file) != manifest[relative]:
            raise ValueError("snapshot drift")
        return file

    rows = [
        r
        for line in checked("comparison.jsonl").read_text("utf8").splitlines()
        if (r := json.loads(line))["source"] == "pilot"
    ]
    selected = {r["reaction"]: r for r in rows}
    if not rows or len(selected) != len(rows):
        raise ValueError("empty or ambiguous comparison")
    graphs = []
    for pid in sorted({r["paper"] for r in rows}):
        graph = read_json(checked(f"papers/{pid}.json"))
        graph["rows"] = [r for r in graph["rows"] if r["id_key"] in selected]
        graphs.append(graph)
    jobs = endpoint_jobs(graphs)
    results, costs = run_jobs(jobs, root / "pilot", workers, cache=False, isolate=True)
    finish(graphs, results)
    seen = set()
    counts = Counter(
        papers=len(graphs),
        rows=len(rows),
        pairs=len(jobs),
        restored=0,
        lost_center=0,
        lost_mass=0,
        collapsed=0,
    )
    for graph in graphs:
        for row in graph["rows"]:
            rid = row["id_key"]
            old = selected[rid]
            seen.add(rid)
            products = resolve(row, graph["nodes"])["products"]
            matched = bool(products)
            for sm, part in zip(products, row["products"], strict=True):
                statuses = {mass_check(sm, a)["status"] for a in part["assays"]}
                matched &= statuses == {"MATCH"}
            counts["lost_center"] += int(old["exact"] and not row["all_centers_exact"])
            counts["lost_mass"] += int(old["mass"] == "MATCH" and not matched)
            counts["exact"] += row["all_centers_exact"]
            counts["match"] += matched
            if old.get("restored_pair"):
                counts["collapsed"] += 1
                counts["restored"] += int(
                    len(set(products)) == 2 and all(products) and products == old["current"]["products"]
                )
    if seen != selected.keys():
        raise ValueError("missing pilot rows")
    return dict(snapshot=snap.name, **counts)


def mass_recall(old, data):
    """Compare retrieved page + exact printed mass. Never use the expected mass as a query."""
    sources = {
        d["doc_id"]: paths.local_input(d["pdf_path"])
        for d in old["meta"]["documents"]
        if d["doc_type"] == "si"
    }
    mapped = {}
    for key, file in sources.items():
        digest = sha256_file(file)
        mapped[key] = next(doc for doc, kind, sha in data["source"] if sha == digest and kind == "si")
    counts = Counter(si_targets=0, label_hits=0, with_mass_hits=0)
    review = []
    for unit in old["units"]:
        ref = unit.get("hrms_target")
        if not ref or ref["doc_id"] not in sources or not ref.get("observed_mz"):
            continue
        expected = (mapped[ref["doc_id"]], ref["page"], float(ref["observed_mz"]))
        counts["si_targets"] += 1
        terms = set()

        def collect(query):
            for part in reading.recall(data, dict(field="hrms", **query)):
                for match in MASS.finditer(part["quote"]):
                    terms.add((part["doc_id"], part["page"], float(match[1])))

        if unit.get("product_label"):
            collect(dict(label=unit["product_label"]))
        counts["label_hits"] += int(expected in terms)
        if expected not in terms and unit.get("product_smiles"):
            try:
                collect(dict(smiles=unit["product_smiles"]))
            except ValueError:
                pass  # A salt or a charged candidate cannot support a neutral ion hypothesis.
        counts["with_mass_hits"] += int(expected in terms)
        if expected not in terms:
            doc, page, observed = expected
            review.append(
                dict(
                    label=unit.get("product_label"),
                    doc_id=doc,
                    legacy_page=page,
                    legacy_observed=observed,
                    same_mass_other_pages=sorted(
                        {p for d, p, value in terms if d == doc and p != page and value == observed}
                    ),
                    found_on_page=sorted({value for d, p, value in terms if d == doc and p == page}),
                )
            )
    return dict(**counts, hrms_review=review)


def papers(root):
    for file in sorted(paths.state_root().glob("*/state.json")):
        old = read_json(file)
        pid = file.parent.name
        args = dict(paper_id=pid)
        handle, data, _ = reading.build(args, root)
        warm, _, hit = reading.build(args, root)
        if not hit or warm != handle:
            raise ValueError("cache reuse failed")
        labels = {u["product_label"] for u in old["units"] if u.get("product_label")}
        groups = data["indexes"]["experiments"]
        hits = sum(any(reading._match(label, row) for row in groups) for label in labels)
        emitted = 0
        request = dict(args, handle=handle, compact=True, limit=100)
        while True:
            result = reading.run("si-digest", request, root)
            emitted += len(canonical_json(result))
            if result["next_cursor"] is None:
                break
            request["cursor"] = result["next_cursor"]
        delta = reading.run("si-digest", dict(args, handle=handle, since=handle, compact=True), root)
        if delta["total"]:
            raise ValueError("repeated digest not empty")
        for doc, pages in data["raw"].items():
            for i, text in enumerate(pages, 1):
                parts = [
                    reading.quote(data, b) for b in data["sections"] if b["doc_id"] == doc and b["page"] == i
                ]
                if "".join(parts) != text:
                    raise ValueError("lossy SI partition")
        yield dict(
            paper_id=pid,
            route=data["route"],
            handle=handle,
            warm=hit,
            legacy_labels=len(labels),
            heading_hits=hits,
            wire_chars=emitted,
            repeat_chars=len(canonical_json(delta)),
            **mass_recall(old, data),
            **data["stats"],
        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    root = args.root.resolve()
    reading.cache_dir(root)
    if root.exists():
        raise ValueError("select an unused directory")
    root.mkdir(parents=True)
    stats = pilot(root, max(1, min(16, args.workers)))
    rows = list(papers(root))
    totals = {
        k: sum(row[k] for row in rows)
        for k in (
            "pages",
            "raw_chars",
            "core_chars",
            "wire_chars",
            "repeat_chars",
            "warm",
            "legacy_labels",
            "heading_hits",
            "si_targets",
            "label_hits",
            "with_mass_hits",
        )
    }
    report = dict(pilot=stats, papers=rows, totals=totals, proposal_only=True)
    write_json_atomic(root / "comparison.json", report)
    print(json.dumps(report))
    if (
        len(report["papers"]) != 10
        or stats["papers"] != 10
        or stats["rows"] != 373
        or stats["lost_center"]
        or stats["lost_mass"]
        or stats["restored"] != 41
        or stats["collapsed"] != 41
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
