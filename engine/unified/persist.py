"""Single-writer SQLite export and reproducible comparisons. No interaction with review databases."""

from collections import defaultdict, Counter
from contextlib import closing
from pathlib import Path
import sqlite3, json
from chemex.tools.util import canonical_json as js, write_json_atomic, sha256_file
from .graph import resolve
from .sources import SIDES, smiles, structure, plain, require

SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE papers(paper TEXT PRIMARY KEY, doi TEXT, title TEXT, family TEXT, source TEXT, data TEXT);
CREATE TABLE documents(doc TEXT PRIMARY KEY, paper TEXT REFERENCES papers, role TEXT, pages INTEGER, sha256 TEXT);
CREATE TABLE pages(doc TEXT REFERENCES documents, page INTEGER, data TEXT, PRIMARY KEY(doc,page));
CREATE TABLE compounds(cid TEXT PRIMARY KEY, paper TEXT REFERENCES papers, label TEXT, preferred TEXT, data TEXT);
CREATE TABLE versions(cid TEXT REFERENCES compounds, version TEXT, smiles TEXT, formula TEXT, inchikey TEXT, redraw TEXT, data TEXT, PRIMARY KEY(cid,version));
CREATE TABLE reactions(id TEXT PRIMARY KEY, paper TEXT REFERENCES papers, local_id TEXT, origin TEXT, target INTEGER, outcome TEXT, yield_raw TEXT, scope TEXT, review TEXT, exact INTEGER, mass TEXT, data TEXT, UNIQUE(paper,local_id));
CREATE TABLE participants(reaction TEXT REFERENCES reactions, role TEXT, slot INTEGER, cid TEXT REFERENCES compounds, version TEXT, label TEXT, mass TEXT, data TEXT, PRIMARY KEY(reaction,role,slot), FOREIGN KEY(cid,version) REFERENCES versions);
CREATE INDEX participants_by_cid ON participants(cid,version,role);
CREATE TABLE evidence(reaction TEXT REFERENCES reactions, ordinal INTEGER, doc TEXT,page INTEGER,anchor TEXT,excerpt TEXT,bbox TEXT, PRIMARY KEY(reaction,ordinal), FOREIGN KEY(doc,page) REFERENCES pages);
CREATE TABLE assays(reaction TEXT,role TEXT,slot INTEGER,doc TEXT,page INTEGER,observed REAL,adduct TEXT,status TEXT,ppm REAL,data TEXT,FOREIGN KEY(doc,page) REFERENCES pages,FOREIGN KEY(reaction,role,slot) REFERENCES participants);
CREATE TABLE drawings(id TEXT PRIMARY KEY,doc TEXT,page INTEGER,label TEXT,confidence REAL,smiles TEXT,data TEXT,FOREIGN KEY(doc,page) REFERENCES pages);
CREATE TABLE name_mentions(paper TEXT REFERENCES papers,idx INTEGER,doc TEXT,page INTEGER,label TEXT,name TEXT,opsin TEXT,data TEXT,PRIMARY KEY(paper,idx),FOREIGN KEY(doc,page) REFERENCES pages);
CREATE TABLE compound_names(cid TEXT REFERENCES compounds,paper TEXT,idx INTEGER,FOREIGN KEY(paper,idx) REFERENCES name_mentions);
CREATE TABLE compound_drawings(cid TEXT REFERENCES compounds,drawing TEXT REFERENCES drawings,association TEXT);
CREATE TABLE jobs(job TEXT PRIMARY KEY,status TEXT,passed INTEGER,atom_map TEXT,verification TEXT);
CREATE TABLE checks(reaction TEXT REFERENCES reactions, slot INTEGER,job TEXT REFERENCES jobs,status TEXT,PRIMARY KEY(reaction,slot));
CREATE TABLE comparison(paper TEXT REFERENCES papers,old_id TEXT,source TEXT,reaction TEXT REFERENCES reactions,reason TEXT,data TEXT,PRIMARY KEY(paper,old_id,source));
CREATE TABLE pending(paper TEXT REFERENCES papers,source TEXT,reference TEXT,data TEXT);
CREATE TABLE gaps(reaction TEXT REFERENCES reactions, code TEXT,PRIMARY KEY(reaction,code));
CREATE VIRTUAL TABLE search USING fts5(paper UNINDEXED,entity UNINDEXED,kind UNINDEXED,body);
CREATE VIEW target_experiments AS SELECT * FROM reactions WHERE target=1;
CREATE VIEW endpoint_structures AS SELECT p.reaction,p.role,p.slot,p.cid,p.version,p.label,v.smiles,v.formula,v.inchikey FROM participants p LEFT JOIN versions v USING(cid,version);
CREATE VIEW possible_links AS SELECT DISTINCT p.reaction AS producer,q.reaction AS consumer,p.cid,p.version FROM participants p JOIN participants q USING(cid,version)
 WHERE p.role='products' AND q.role='reactants' AND p.reaction<>q.reaction AND p.version IS NOT NULL;
"""


def tally(g):
    allrows = g["rows"]
    t = [r for r in allrows if r["target"]]
    ns = list(g["nodes"].values())
    return dict(
        papers=1,
        docs=len(g["paper"]["documents"]),
        pages=len(g["inventory"]),
        rows=len(allrows),
        baseline=len(g["crosswalk"]),
        target=len(t),
        context=len(allrows) - len(t),
        pilot=sum(i["origin"] == "pilot" for i in allrows),
        p6c_units=sum(len(i.get("legacy_ids", [])) for i in allrows),
        table=sum(i["origin"] == "table" for i in t),
        aliases=len(g["aliases"]),
        individual_mentions=sum(i["reason"] == "table_mention" for i in g["aliases"]),
        provisional_mentions=sum(i["reason"] == "label_only_provisional" for i in g["aliases"]),
        optical=len(g["images"]),
        optical_pairs=len(g["optical_pairs"]),
        optical_structures=sum(bool(x["smiles"]) for x in g["images"]),
        labelled=sum(bool(x["label"]) for x in g["images"]),
        cids=len(ns),
        versions=sum(len(n["versions"]) for n in ns),
        no_default=sum(not n.get("default") for n in ns),
        names=len(g["names"]),
        products_present=sum(
            bool(r["products"]) and all(p["version"] for p in r["products"]) for r in t
        ),
        exact=sum(i["all_centers_exact"] for i in t),
        has_exact=int(any(i["all_centers_exact"] for i in t)),
        exact_slots=sum(i["center_exact_slots"] for i in t),
        complete=sum(i["endpoints_complete"] for i in t),
        has_complete=int(any(i["endpoints_complete"] for i in t)),
        no_endpoint=sum(not i["endpoints_complete"] and i["outcome"] == "formed" for i in t),
        match=sum(i["mass"] == "MATCH" for i in t),
        mass_conflict=sum(i["mass"] == "MISMATCH" for i in t),
        pending_stereo=sum(bool(i["stereo_pass2"]) for i in t),
        conflicts=sum(i["review"] == "conflict" for i in t),
        held=sum(i["source"] == "held" for i in g["leads"]),
        supplement=sum(i["source"] == "context" for i in g["leads"]),
    )


def compare(g, plan, old):
    rid = {v["id"]: v for v in g["rows"]}
    pid = g["paper"]["paper_id"]
    why = {v["id"]: v["reason"] for v in g["aliases"]}
    out = []

    def view(row, uid, source, original, reason, more):
        sides = resolve(row, g["nodes"])
        return dict(
            paper=pid,
            old_id=uid,
            source=source,
            reaction=row["id_key"],
            reason=reason,
            current=sides,
            original=original,
            exact=row["all_centers_exact"],
            mass=row["mass"],
            **more,
        )

    for r in plan["items"]:
        uid = r["id"]
        x = rid[g["crosswalk"][uid]]
        prev = old.get((pid, uid), {})
        original = {s: [smiles(v) for v in r[s]] for s in SIDES}
        out.append(
            view(
                x,
                uid,
                "candidate",
                original,
                why.get(uid, "same_id"),
                dict(
                    old_center=prev.get("center"),
                    old_mass=prev.get("hrms_status"),
                    original_labels={
                        s: [v if isinstance(v, str) else v["label"] for v in r[s]] for s in SIDES
                    },
                    yield_raw=r.get("yield_raw"),
                    old_source=plan["source"],
                ),
            )
        )
    for x in g["rows"]:
        if x["origin"] == "pilot":
            original = {
                side: [p["smiles"] for p in g["previous"][x["id"]]["old_slots"][side]]
                for side in SIDES
            }
            now = resolve(x, g["nodes"])
            new = now["products"]
            base = original["products"]
            require(set(base) == set(new), "lost registry product " + x["id_key"])
            require(
                all(v in now["reactants"] for v in original["reactants"])
                or "NEW_STRUCTURE_PROPOSAL" in x["issues"],
                "lost registry input",
            )
            out.append(
                view(
                    x,
                    x["id"],
                    "pilot",
                    original,
                    "target" if x["target"] else "context",
                    dict(
                        prior_light=x["prior_light"],
                        tier=x["tier"],
                        assets=x["old_assets"],
                        old_cids={
                            s: [a["cid"] for a in g["previous"][x["id"]]["old_slots"][s]]
                            for s in SIDES
                        },
                    ),
                )
            )
        for key in x.get("legacy_ids", []):
            unit = g["previous"][x["id"]]["legacy_originals"][key]
            out.append(
                view(
                    x,
                    key,
                    "p6c",
                    {s: unit[s] for s in SIDES},
                    "combined" if len(x["legacy_ids"]) > 1 else "inherited",
                    dict(
                        assets=x["old_assets"],
                        original_labels=unit["original_labels"],
                        yield_raw=unit["yield_raw"],
                        old_mass=unit["old_mass"],
                    ),
                )
            )
    return out


def build_database(dest, graphs, results, comparison, drawings):
    database = dest / "unified.sqlite3"
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.executescript(SCHEMA)

        def add(table, *values):
            conn.execute(
                "INSERT INTO " + table + " VALUES(" + ",".join("?" for _ in values) + ")", values
            )

        for job, a in results.items():
            add(
                "jobs",
                job,
                a["center"]["status"],
                a["step"]["passed"],
                js(a["center"]),
                js(a["step"]),
            )
        for g in graphs:
            meta = g["paper"]
            pid = meta["paper_id"]
            add(
                "papers",
                pid,
                meta["doi"],
                meta["title"],
                meta["family"],
                meta["source_plan"],
                js(meta),
            )
            add("search", pid, pid, "paper", meta["doi"] + " " + meta["title"])
            for d in meta["documents"]:
                add("documents", d["doc_id"], pid, d["doc_type"], d["page_count"], d["sha256"])
            for q in g["inventory"]:
                add("pages", q["doc_id"], q["page"], js(q))
            for x in g["images"]:
                add(
                    "drawings",
                    x["visual_id"],
                    x["doc_id"],
                    x["page"],
                    x.get("label"),
                    x["confidence"],
                    x.get("smiles"),
                    js(x),
                )
            for j, n in enumerate(g["names"]):
                add(
                    "name_mentions",
                    pid,
                    j,
                    n["doc"],
                    n["page"],
                    n["label"],
                    n["name"],
                    n.get("opsin"),
                    js(n),
                )
                add(
                    "search",
                    pid,
                    str(j),
                    "heading",
                    n["label"] + " " + n["name"] + " " + str(n.get("mass_evidence", "")),
                )
            for cid, n in sorted(g["nodes"].items()):
                add(
                    "compounds",
                    cid,
                    pid,
                    next(iter(n["aliases"]), None),
                    n.get("default"),
                    js({k: v for k, v in n.items() if k != "versions"}),
                )
                for j in n["names"]:
                    add("compound_names", cid, pid, j)
                for visual_id, kind in n["images"]:
                    add("compound_drawings", cid, visual_id, kind)
                for ver, y in sorted(n["versions"].items()):
                    add(
                        "versions",
                        cid,
                        ver,
                        y["smiles"],
                        y["formula"],
                        y["inchikey"],
                        drawings.get(y["smiles"], {}).get("path"),
                        js(y),
                    )
                    for visual_id in y.get("matching_images", []):
                        add("compound_drawings", cid, visual_id, "same_structure")
                add(
                    "search",
                    pid,
                    cid,
                    "compound",
                    " ".join(
                        n["aliases"]
                        + [
                            y["formula"] + " " + y["inchikey"]
                            for _, y in sorted(n["versions"].items())
                        ]
                    ),
                )
            for r in g["rows"]:
                key = r["id_key"]
                add(
                    "reactions",
                    key,
                    pid,
                    r["id"],
                    r["origin"],
                    r["target"],
                    r.get("outcome"),
                    r.get("yield_raw"),
                    r.get("yield_scope"),
                    r["review"],
                    r["all_centers_exact"],
                    r["mass"],
                    js(r),
                )
                add(
                    "search",
                    pid,
                    key,
                    "reaction",
                    " ".join(
                        str(r.get(f) or "")
                        for f in (
                            "label",
                            "id",
                            "reaction_type",
                            "conditions",
                            "selectivity",
                            "notes",
                        )
                    ),
                )
                for s in (*SIDES, "mapping"):
                    for p in r[s]:
                        add(
                            "participants",
                            key,
                            s,
                            p["slot"],
                            p["cid"],
                            p["version"],
                            p["label"],
                            p.get("mass"),
                            js(p),
                        )
                        for a in p.get("assays", []):
                            e = a["evidence"]
                            add(
                                "assays",
                                key,
                                s,
                                p["slot"],
                                e["doc_id"],
                                e["page"],
                                a["observed_mz"],
                                a["adduct"],
                                a["status"],
                                a.get("delta_ppm"),
                                js(a),
                            )
                for j, e in enumerate(r["evidence"]):
                    add(
                        "evidence",
                        key,
                        j,
                        e["doc_id"],
                        e["page"],
                        e["anchor"],
                        e.get("quote"),
                        js(e.get("bbox")),
                    )
                    if e.get("quote"):
                        add("search", pid, key, "evidence", e["quote"])
                for c in r["checks"]:
                    add("checks", key, c["slot"], c.get("job"), c["status"])
                for code in r["issues"]:
                    add("gaps", key, code)
            for v in g["leads"]:
                add("pending", pid, v["source"], v["id"], js(v))
            for j, pair in enumerate(g["optical_pairs"]):
                add("pending", pid, "optical_pair", str(j), js(pair))
        for i in comparison:
            add(
                "comparison",
                i["paper"],
                i["old_id"],
                i["source"],
                i["reaction"],
                i["reason"],
                js(i),
            )
        require(not conn.execute("PRAGMA foreign_key_check").fetchall(), "dangling FK")
        require(conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "sqlite integrity")
        return conn.execute("select count(*) from possible_links").fetchone()[0]


def save(dest, graphs, results, plans, old, drawings):
    counts = Counter()
    comparison = []
    per = {}
    for g in graphs:
        pid = g["paper"]["paper_id"]
        per[pid] = tally(g)
        counts.update(per[pid])
        comparison.extend(compare(g, plans[pid], old))
        write_json_atomic(dest / "papers" / f"{pid}.json", g)
    selected = [r for r in comparison if r["source"] == "candidate"]
    prior = {(r["paper"], r["old_id"]): r for r in selected}
    if old:
        require(set(prior) == set(old), "previous snapshot does not match source plan")
    pilot = [r for r in comparison if r["source"] == "pilot"]
    collapsed = [
        i
        for i in pilot
        if i["reason"] == "target"
        and len(i["original"]["products"]) == 2
        and len(set(i["original"]["products"])) == 2
        and len(set(prior[i["paper"], i["old_id"]]["original"]["products"])) == 1
    ]
    counts.update(
        center_old=sum(i["old_center"] == "exact" for i in selected),
        center_new=sum(i["exact"] for i in selected),
        mass_old=sum(i["old_mass"] == "MATCH" for i in selected),
        mass_new=sum(i["mass"] == "MATCH" for i in selected),
        lost_center=sum(i["old_center"] == "exact" and not i["exact"] for i in selected),
        lost_mass=sum(i["old_mass"] == "MATCH" and i["mass"] != "MATCH" for i in selected),
        restored=sum(len(set(i["current"]["products"])) == 2 for i in collapsed),
        collapsed=len(collapsed),
        pilot_target=sum(r["reason"] == "target" for r in pilot),
        pilot_context=sum(r["reason"] == "context" for r in pilot),
    )
    for i in collapsed:
        i["restored_pair"] = True
    counts["links"] = build_database(dest, graphs, results, comparison, drawings)
    for file, records in [
        ("comparison", comparison),
        ("jobs", [dict(job=k, **v) for k, v in sorted(results.items())]),
    ]:
        with (dest / (file + ".jsonl")).open("w", encoding="utf-8") as f:
            for x in records:
                f.write(js(x) + "\n")
    write_json_atomic(dest / "drawings.json", drawings)
    write_json_atomic(dest / "summary.json", dict(totals=dict(counts), papers=per))
    return dict(counts)
