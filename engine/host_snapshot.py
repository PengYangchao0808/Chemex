"""Navigation and immutable, review-only checkpoints. Never materialize a human verdict."""
from __future__ import annotations
from collections import Counter, defaultdict
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3

from chemex import paths
from chemex.tools.util import read_json, sha256_json, sha256_file, write_json_atomic
from chemex.tools.snapshot_io import lookup, verify
from .unified.pipeline import current

CACHE = paths.ROOT / ".cache/chemex"


def _digest(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("bad snapshot id")
    return value


def source(args):
    base = Path(args.get("source", CACHE / "unified-104")).resolve()
    key = args.get("base_id")
    snap = base / "snapshots" / _digest(key) if key else current(base)
    info = read_json(snap / "manifest.json")
    if (info["id"] != snap.name or info["release"] != "review_only"
            or sha256_file(snap / "unified.sqlite3") != info["files"]["unified.sqlite3"]):
        raise ValueError("snapshot source drift")
    return snap


def readonly(path):
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("pragma query_only=on")
    return closing(conn)


def _tiers(db):
    return {p: "A" if origin in {"pilot22","legacy"} or re.search(
        r"\b(total synthes[ie]s|formal synthesis|mechanis(?:m|tic))\b", title or "", re.I)
        else "B" for p,origin,title in db.execute("select paper,source,title from papers")}


def _queue(snap, args):
    nav = snap.parents[1] / "reports" / snap.name / "windows.json"
    windows = read_json(nav) if nav.exists() else {}
    if windows and windows.get("snapshot") != snap.name:
        raise ValueError("wrong navigation snapshot")
    groups = {}
    counter = Counter()
    with readonly(snap / "unified.sqlite3") as c:
        tiers = _tiers(c)
        gaps = defaultdict(list)
        for rid,code in c.execute("select reaction,code from gaps order by reaction,code"):
            gaps[rid].append(code)
        evidence = defaultdict(list)
        for rid,i,doc,page,box in c.execute("select reaction,ordinal,doc,page,bbox from evidence order by reaction,ordinal"):
            evidence[rid].append(dict(doc_id=doc,page=page,bbox=json.loads(box) if box else None,
                                      evidence_id=f"{rid}#{i}"))
        filters = {"missing":"INCOMPLETE_STRUCTURE","multiple":"MULTI_PRODUCT_UNSPLIT",
                   "conflict":"RECONCILE_COMPOUND","stereo":"UNSPECIFIED_STEREO",
                   "unlocated":"NO_IMAGE_LOCATION"}
        need = args.get("filter")
        query = "select paper,id,local_id,origin,review,target from reactions order by paper,local_id"
        for paper,rid,local,origin,state,target in c.execute(query):
            if args.get("paper_id") and paper != args["paper_id"]:
                continue
            if args.get("paper_ids") and paper not in args["paper_ids"]:
                continue
            if args.get("tier") and tiers[paper] != args["tier"]:
                continue
            codes = gaps[rid]
            refs = evidence[rid]
            images = windows.get("rows",{}).get(rid,[])
            if not any(r["bbox"] for r in refs):
                codes.append("NO_IMAGE_LOCATION")
            if need and filters.get(need,need) not in codes:
                continue
            counter.update(set(codes))
            ref = next((r for r in refs if r["bbox"]),refs[0])
            slot = (paper,ref["doc_id"],ref["page"],origin)
            g = groups.setdefault(slot, dict(paper_id=paper,tier=tiers[paper],doc_id=slot[1],
                page=slot[2],origin=origin,entries=[],risks=set(),budget=dict(pass2_max=2,zoom=4)))
            g["entries"].append(dict(id=local,flags=codes,evidence=ref,windows=images[:2],target=bool(target)))
            g["risks"].update(codes)
    for g in groups.values():
        g["risks"] = sorted(g["risks"])
        g["candidate_count"] = len(g["entries"])
        g["handle"] = sha256_json([snap.name,g])
    return list(groups.values()), dict(counter), tiers


def _store(root, collection, data):
    key = sha256_json(data)
    path = root / collection / (key + ".json")
    if not path.exists():
        write_json_atomic(path,data)
    if sha256_json(read_json(path)) != key:
        raise ValueError("corrupt content-addressed object")
    return key


def _get(root, collection, key):
    data = read_json(root / collection / (_digest(key)+".json"))
    if sha256_json(data) != key:
        raise ValueError("checkpoint drift")
    return data


def frozen(root, args, snap, prepared=()):
    """Pin document/index summaries and logical draft data, excluding mutation history and verdicts."""
    targets = args.get("paper_ids") or ([args["paper_id"]] if args.get("paper_id") else [])
    drafts = {}
    for path in sorted((root / "skills").glob("*/state.sqlite3")):
        pid = path.parent.name
        if targets and pid not in targets:
            continue
        with readonly(path) as db:
            db.execute("begin")
            meta = json.loads(db.execute("select meta_json from papers where paper_id=?", (pid,)).fetchone()[0])
            if meta.get("mode") != "recursive":
                raise ValueError("not a draft ledger")
            rows = [json.loads(x[0]) for x in db.execute("select data_json from units order by unit_uid")]
            drafts[pid] = _store(root,"drafts",dict(paper_id=pid,revision=meta["revision"],
                compounds=meta.get("compounds",{}),documents=meta["documents"],units=rows))
    queue, counts, tiers = _queue(snap,args) if snap else ([],{}, {})
    packages = []
    for row in prepared:
        if not row.get("windows_path"):
            continue
        windows = read_json(Path(row["windows_path"]))
        key = _store(root,"navigation",windows)
        packages.append(dict(paper_id=row["paper_id"],documents=row["documents"],navigation=key,
                             coverage_gaps=row["coverage_gaps"]))
    review = dict(schema="chemex.host-review.v1",release="review_only",base=snap.name if snap else None,
                  papers=sorted(targets),tiers=tiers,drafts=drafts,prepared=packages,
                  queue=_store(root,"queues",queue),risks=counts)
    sid = _store(root,"snapshots",review)
    return dict(snapshot_id=sid,base_id=review["base"],drafts=len(drafts),queue_size=len(queue),
                tiers=dict(Counter(tiers.values())),release="review_only")


def run(command,args,root):
    sid = args.get("snapshot_id")
    if sid and (root/"snapshots"/(_digest(sid)+".json")).exists():
        checkpoint = _get(root,"snapshots",sid)
        for key in checkpoint["drafts"].values():
            _get(root,"drafts",key)
        for info in checkpoint["prepared"]:
            _get(root,"navigation",info["navigation"])
        queue = _get(root,"queues",checkpoint["queue"])
        if command == "lookup" and args.get("paper_id") in checkpoint["drafts"]:
            data = _get(root,"drafts",checkpoint["drafts"][args["paper_id"]])
            if args.get("cid"):
                return data["compounds"][args["cid"]]
            return {"items":[u for u in data["units"] if not args.get("reaction") or
                              u["unit_uid"] == args["reaction"]][:int(args.get("limit",20))]}
        if command == "validate" and not checkpoint["base"]:
            return dict(status="ok",snapshot_id=sid,release="review_only")
        args = dict(args,base_id=checkpoint["base"])
    else:
        checkpoint = None
        if sid:
            args = dict(args,base_id=sid)
    snap = source(args)
    if command == "snapshot":
        return frozen(root,args,snap)
    if command == "validate":
        result = verify(snap)
        stats = read_json(snap/"summary.json")["totals"]
        if stats["lost_center"] or stats["lost_mass"] or stats["collapsed"] != stats["restored"]:
            raise ValueError("regression detected")
        return dict(result, snapshot_id=sid or snap.name, regression={k:stats[k] for k in
                    ("lost_center","lost_mass","restored","pilot","p6c_units")})
    if command == "lookup":
        value = lookup(snap / "unified.sqlite3",args["paper_id"],**{k:args[k] for k in
                       ("reaction","cid","terms","limit") if k in args})
        return dict(result=value)
    if checkpoint and not any(k in args for k in ("paper_id","filter","tier","paper_ids")):
        counts = checkpoint["risks"]
    else:
        queue, counts, _ = _queue(snap,args)
    if args.get("handle"):
        queue = [g for g in queue if g["handle"] == args["handle"]]
    start = max(0,int(args.get("cursor",0)))
    stop = start + min(100,max(1,int(args.get("limit",10))))
    groups = queue[start:stop]
    if not args.get("handle") and not args.get("full"):
        groups = [dict(g,entries=g["entries"][:1]) for g in groups]
    return dict(snapshot=snap.name,total=len(queue),items=groups,
        candidates=sum(g["candidate_count"] for g in queue),risks=counts,
        next_cursor=stop if stop<len(queue) else None)

