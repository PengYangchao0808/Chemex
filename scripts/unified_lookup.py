"""Read-only queries on portable ChemEx unified snapshots. No model, PDF or RDKit required."""

from __future__ import annotations
import argparse, json, re, sqlite3
from contextlib import closing
from pathlib import Path


def lookup(db, paper, *, reaction=None, cid=None, terms=None, limit=20):
    if not 1 <= limit <= 250:
        raise ValueError("limit outside 1..250")
    with closing(sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")

        def select(sql, *args):
            return [dict(r) for r in conn.execute(sql, args)]

        if reaction:
            rid = reaction if reaction.startswith(paper + ":") else paper + ":" + reaction
            rows = select("SELECT data FROM reactions WHERE paper=? AND id=?", paper, rid)
            if not rows:
                matches = select(
                    "SELECT DISTINCT reaction FROM comparison WHERE paper=? AND old_id=?",
                    paper,
                    reaction,
                )
                if len(matches) != 1:
                    raise LookupError("missing or ambiguous ID")
                rid = matches[0]["reaction"]
                rows = select("SELECT data FROM reactions WHERE paper=? AND id=?", paper, rid)
            return dict(
                reaction=json.loads(rows[0]["data"]),
                species=select(
                    "SELECT * FROM endpoint_structures WHERE reaction=? ORDER BY role,slot", rid
                ),
                checks=select(
                    "SELECT c.slot,c.status,c.job,j.passed FROM checks c LEFT JOIN jobs j USING(job) WHERE c.reaction=?",
                    rid,
                ),
                crosswalk=select("SELECT old_id,source,reason FROM comparison WHERE reaction=?", rid),
                links=select(
                    "SELECT * FROM possible_links WHERE producer=? OR consumer=? LIMIT ?",
                    rid,
                    rid,
                    limit,
                ),
            )
        if cid:
            key = cid if cid.startswith(paper + ":") else paper + ":" + cid
            node = select("SELECT * FROM compounds WHERE cid=? AND paper=?", key, paper)
            if not node:
                raise LookupError("unknown CID")
            return dict(
                node=json.loads(node[0]["data"]),
                versions=select(
                    "SELECT version,smiles,formula,inchikey,redraw FROM versions WHERE cid=?", key
                ),
                appearances=select(
                    "SELECT reaction,role,slot,version FROM participants WHERE cid=? LIMIT ?", key, limit
                ),
                names=select(
                    "SELECT n.doc,n.page,n.name,n.opsin FROM name_mentions n JOIN compound_names c USING(paper,idx) WHERE c.cid=?",
                    key,
                ),
                images=select(
                    "SELECT d.id,d.doc,d.page,d.label,c.association FROM compound_drawings c JOIN drawings d ON d.id=c.drawing WHERE c.cid=? LIMIT ?",
                    key,
                    limit,
                ),
            )
        if terms:
            words = re.findall(r"\w+", terms)
            if not words:
                return []
            return select(
                "SELECT entity,kind,snippet(search,3,'[',']','…',25) AS excerpt FROM search WHERE search MATCH ? AND paper=? ORDER BY rank LIMIT ?",
                " AND ".join('"' + w + '"' for w in words[:16]),
                paper,
                limit,
            )
        return select(
            "SELECT local_id,origin,target,outcome,yield_raw,scope,review,exact,mass FROM reactions WHERE paper=? ORDER BY target DESC,local_id LIMIT ?",
            paper,
            limit,
        )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("db", type=Path)
    p.add_argument("paper")
    q = p.add_mutually_exclusive_group()
    for name in ("terms", "cid", "reaction"):
        q.add_argument("--" + name)
    p.add_argument("--limit", type=int, default=20)
    print(json.dumps(lookup(**vars(p.parse_args())), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
