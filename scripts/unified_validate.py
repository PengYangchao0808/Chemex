"""Read-only offline consistency checks for a frozen ChemEx snapshot and optional drawings."""

from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
from contextlib import closing


def check(ok, message):
    if not ok:
        raise ValueError(message)


def load(f):
    return json.loads(f.read_text("utf-8"))


def verify_file(root, name, expected):
    f = (root / name).resolve()
    check(f.is_relative_to(root.resolve()), "invalid path")
    check(hashlib.sha256(f.read_bytes()).hexdigest() == expected, "invalid SHA-256 " + name)


def verify(snapshot, assets=None, extras=()):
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


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("snapshot", type=Path)
    p.add_argument("--assets", type=Path)
    p.add_argument("--extras", nargs="*", type=Path, default=[])
    print(json.dumps(verify(**vars(p.parse_args()))))
