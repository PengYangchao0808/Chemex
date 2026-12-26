"""Pure stdlib read-only snapshot lookup and integrity checks. No model, PDF or RDKit required."""

from __future__ import annotations

from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3


def check(ok, message):
    if not ok:
        raise ValueError(message)


def load(f):
    return json.loads(Path(f).read_text("utf-8"))


def verify_file(root, name, expected):
    f = (Path(root) / name).resolve()
    check(f.is_relative_to(Path(root).resolve()), "invalid path")
    check(hashlib.sha256(f.read_bytes()).hexdigest() == expected, "invalid SHA-256 " + name)


def verify(snapshot, assets=None, extras=()):
    snapshot = Path(snapshot)
    meta = load(snapshot / "manifest.json")
    check(
        meta["schema"] == "chemex-unified-v1" and meta["release"] == "review_only", "wrong format"
    )
    identity = json.dumps(
        [meta[k] for k in ("inputs", "versions", "files", "rdkit")],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    check(hashlib.sha256(identity.encode()).hexdigest() == meta["id"], "snapshot ID mismatch")
    for name, expected in meta["files"].items():
        verify_file(snapshot, name, expected)
    for f in extras:
        check(load(f)["snapshot"] == meta["id"], "wrong supplement " + str(f))
    data = load(snapshot / "summary.json")
    if assets:
        for rec in load(snapshot / "drawings.json").values():
            verify_file(assets, rec["path"], rec["sha256"])
    with closing(
        sqlite3.connect((snapshot / "unified.sqlite3").resolve().as_uri() + "?mode=ro", uri=True)
    ) as c:

        def one(sql, *args):
            return c.execute(sql, args).fetchone()[0]

        check(
            one("pragma integrity_check") == "ok"
            and not c.execute("pragma foreign_key_check").fetchall(),
            "bad database",
        )
        for k, expr in {
            "papers": "papers",
            "docs": "documents",
            "pages": "pages",
            "target": "target_experiments",
            "rows": "reactions",
            "exact": "target_experiments where exact",
            "match": "target_experiments where mass='MATCH'",
            "links": "possible_links",
            "cids": "compounds",
            "versions": "versions",
            "names": "name_mentions",
            "optical": "drawings",
            "pilot": "comparison where source='pilot'",
            "baseline": "comparison where source='candidate'",
            "p6c_units": "comparison where source='p6c'",
            "restored": "comparison where source='pilot' and json_extract(data,'$.restored_pair')=1",
        }.items():
            check(one("select count(*) from " + expr) == data["totals"][k], "mismatch " + k)
        check(
            not one(
                "select count(*) from reactions r where not exists (select 1 from evidence e where e.reaction=r.id)"
            ),
            "missing evidence",
        )
        check(
            not one(
                "select count(*) from comparison where source='candidate' and ((json_extract(data,'$.old_center')='exact' and not json_extract(data,'$.exact')) or (json_extract(data,'$.old_mass')='MATCH' and json_extract(data,'$.mass')!='MATCH'))"
            ),
            "baseline regression",
        )
        check(
            not one(
                "select count(*) from reactions r where exact=1 and (not exists(select 1 from checks where reaction=r.id) or exists (select 1 from checks where reaction=r.id and (job is null or status!='exact')))"
            ),
            "invalid exact flag",
        )
        check(
            not one(
                "select count(*) from participants p join reactions r on r.id=p.reaction join compounds n on n.cid=p.cid where r.paper<>n.paper"
            ),
            "cross-paper participant",
        )
        for key, val in data["papers"].items():
            check(
                one("select count(*) from reactions where paper=?", key) == val["rows"],
                "invalid paper " + key,
            )
    return dict(
        snapshot=meta["id"],
        status="ok",
        files=len(meta["files"]),
        drawings=len(load(snapshot / "drawings.json")) if assets else None,
    )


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
