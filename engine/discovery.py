"""Rank local literature leads only. The existing LitScout graph remains the sole label owner."""

from collections import defaultdict
from contextlib import closing
import json
import sqlite3
from chemex import paths
from chemex.engine.reading import page


def _registrations(expected=None):
    """Cheap routing hints only. SI loading still verifies cohort, hashes and PDFs."""
    manifest = paths.ROOT / "data/literature/export/document_manifest.jsonl"
    entries = {}
    if manifest.is_file():
        with manifest.open(encoding="utf-8-sig") as stream:
            for line in stream:
                if not line.strip():
                    continue
                row = json.loads(line)
                pid = row["paper_id"]
                eligible = (
                    row.get("v") == 1 and row.get("scope") == "experimental" and not row.get("test_data")
                )
                if eligible and expected is not None:
                    actual = sorted((d["role"], d["sha256"]) for d in row["documents"])
                    eligible = pid in expected and actual == sorted(
                        (d["doc_type"], d["sha256"]) for d in expected[pid]
                    )
                entries[pid] = row.get("si_status") if eligible and pid not in entries else None
    return entries


def run(args):
    terms = list(dict.fromkeys(t.strip() for t in args.get("terms", []) if t.strip()))
    seeds = set(args.get("seeds", []))
    if not terms and not seeds:
        raise ValueError("supply literal terms or local seed paper ids")
    if len(terms) > 24 or len(seeds) > 100:
        raise ValueError("split large searches")
    excluded = seeds | set(args.get("exclude", []))
    db = paths.ROOT / "data/literature/pipeline/lit_graph.sqlite"
    registered = _registrations()
    refs = defaultdict(set)
    lexical = {}
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as con:
        con.execute("PRAGMA query_only=ON")
        if terms:
            query = (" AND " if args.get("all_terms") else " OR ").join(
                '"' + s.replace('"', '""') + '"' for s in terms
            )
            for pid, rank in con.execute(
                """SELECT p.id,bm25(paper_fts,3,1)
                    FROM paper_fts JOIN papers p ON p.rowid=paper_fts.rowid
                    WHERE paper_fts MATCH ?""",
                (query,),
            ):
                lexical[pid] = -rank
        if seeds:
            marks = ",".join("?" for _ in seeds)
            for a, b in con.execute(
                f"SELECT src,dst FROM edges WHERE src IN ({marks}) OR dst IN ({marks})", [*seeds, *seeds]
            ):
                if a in seeds:
                    refs[b].add((a, "outgoing"))
                if b in seeds:
                    refs[a].add((b, "incoming"))
        ids = sorted((set(lexical) | set(refs)) - excluded)
        rows = []
        for start in range(0, len(ids), 450):
            sample = ids[start : start + 450]
            marks = ",".join("?" for _ in sample)
            for pid, title, doi, year, label, full in con.execute(
                f"SELECT id,title,doi,year,label,full_text FROM papers WHERE id IN ({marks})", sample
            ):
                if args.get("unreviewed") and label or args.get("local_only") and not full:
                    continue
                if args.get("year_min") and (year or 0) < args["year_min"]:
                    continue
                if args.get("year_max") and (not year or year > args["year_max"]):
                    continue
                si_status = registered.get(pid)
                if args.get("registered_only") and si_status not in ("available", "missing"):
                    continue
                if args.get("has_si") and si_status != "available":
                    continue
                rows.append(
                    dict(
                        paper_id=pid,
                        title=title,
                        doi=doi,
                        year=year,
                        label=label,
                        local=bool(full),
                        registered_si_status=si_status,
                        links=sorted(refs[pid]),
                        text_score=lexical.get(pid),
                    )
                )
    rows.sort(
        key=lambda r: (r["text_score"] is None, -len(r["links"]), -(r["text_score"] or 0), r["paper_id"])
    )
    return dict(proposal_only=True, **page(rows, args))
