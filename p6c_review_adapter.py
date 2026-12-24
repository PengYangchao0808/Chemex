"""Read paper ledgers directly. Only explicit decisions append to human_reviews."""
import base64
import hashlib
import json
import re
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from . import paths, p6c_tools, p6c_triage, validate
from .p6c_si_index import _binding_status


def databases(root):
    root = Path(root).resolve()
    folder = root / "skills"
    dbs = sorted(folder.glob("*/state.sqlite3"))
    if not dbs:
        raise ValueError("No P6-C ledgers under " + str(folder))
    for db in dbs:
        if db.resolve() != db or not re.fullmatch(r"[A-Za-z0-9_-]+", db.parent.name):
            raise ValueError("Invalid ledger path")
    return dbs


def connect(db, write=False):
    conn = sqlite3.connect(db.resolve().as_uri() + ("?mode=rw" if write else "?mode=ro"), uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def metadata(conn, paper):
    row = conn.execute("SELECT meta_json FROM papers WHERE paper_id=?", (paper,)).fetchone()
    if not row or not (meta := json.loads(row[0])).get("p6c_mode"):
        raise ValueError("Expected P6-C ledger")
    return meta


def unlocked(meta):
    gate = meta.get("p6_gate") or {}
    return (meta.get("m4_state") == gate.get("m4_state") == "ready_for_review"
            and gate.get("manual_review_unlocked") is True and gate.get("m4_frozen") is False)


def edge(u):
    return u["graph_id"] + ":" + u["arrow_id"]


def fingerprint(u):
    return hashlib.sha256(json.dumps(u, sort_keys=True).encode()).hexdigest()


def latest(conn):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='human_reviews'").fetchone():
        return {}
    return {r["graph_edge_id"]: dict(r) for r in conn.execute("SELECT * FROM human_reviews ORDER BY revision")}


def records(root, rid=None):
    for db in databases(root):
        paper = db.parent.name
        if rid and not rid.startswith(paper + ":"):
            continue
        with closing(connect(db)) as conn:
            meta = metadata(conn, paper)
            reviews = latest(conn)
            for row in conn.execute("SELECT data_json FROM units WHERE paper_id=?", (paper,)):
                u = json.loads(row[0])
                key = paper + ":" + edge(u)
                if rid and key != rid:
                    continue
                rv = reviews.get(edge(u), {})
                if rv and rv["unit_hash"] != fingerprint(u):
                    rv = {"revision":rv["revision"]}
                yield key, db, meta, u, rv


def get(root, rid):
    if not rid or not (rec := next(records(root, rid), None)):
        raise ValueError("Unknown graph edge")
    return rec


def queue(root, paper="", light="", tier="", status="all"):
    rows, papers = [], {}
    for rid, db, meta, u, rv in records(root):
        pid = db.parent.name
        info = p6c_triage.classify_unit(u, meta)
        color, provenance = info["light"], u["provenance_tier"]
        verdict = rv.get("verdict")
        cs = ("rejected" if verdict == "REJECTED" else "verified" if verdict else
              "candidate" if color == "GREEN" else "needs_review")
        papers[pid] = papers.get(pid, 0) + 1
        if ((paper and pid != paper) or (light and color != light) or (tier and provenance != tier)
                or status not in ("all", "", cs)):
            continue
        rows.append(dict(reaction_id=rid, paper_id=pid, paper_short=pid[:5], revision=rv.get("revision",0),
                         entry_label=u["label"], reaction_title=u.get("product_label"), yield_raw=u.get("yield_raw"),
                         review_status=verdict or "needs_review", candidate_status=cs, light=color,
                         provenance_tier=provenance, hrms_status=info["hrms_status"], hrms_conflict=info["hrms_mismatch"],
                         flags=info["reasons"], state_label=color, state_kind=cs, structure_missing=not u.get("product_smiles"),
                         m4_frozen=not unlocked(meta), evidence_count=len(u.get("evidence") or [])))
    rows.sort(key=lambda r: ("YELLOW","RED","GREEN").index(r["light"]))
    return dict(count=len(rows), total=len(rows), reactions=rows, papers=[
        dict(paper_id=p, count=n, short=p[:5]) for p,n in papers.items()])


def payload(u):
    rs = u.get("reactant_smiles") or []
    ps = [u["product_smiles"]] if u.get("product_smiles") else []
    return dict(entry_label=u["label"], reaction_title=u.get("product_label"),
                conditions=u.get("conditions") or {}, notes=u.get("notes") or "",
                yield_value=u.get("yield_percent"), yield_raw=u.get("yield_raw"),
                outcome={"formed":"product","not_formed":"no_reaction","trace":"trace"}.get(u.get("reaction_outcome"),"not_reported"),
                structure=dict(reactants=rs, products=ps, reaction_smiles=".".join(rs)+">>"+".".join(ps),
                               structure_status="valid" if ps else "unresolved"))


def image_paths(root, db, u):
    folder = db.parent
    sid = u.get("scheme_id") or ""
    orig = u.get("crop_path")
    if not orig and re.fullmatch(r"(scheme|table)-[0-9]+",sid):
        crop = folder / (sid.split("-")[0]+"_crops") / (sid+".png")
        if crop.is_file():
            orig = crop
    compare, renderer = u.get("compare_image"), "Ketcher"
    blind = Path(root)/"blind_review_all10"
    if not compare and (blind/"manifest.json").is_file():
        for card in json.loads((blind/"manifest.json").read_text(encoding="utf8"))["cards"]:
            if card["unit_uid"] == u["unit_uid"] and card["paper_id"] == folder.name and card.get("renderer") == "rdkit_product":
                compare, renderer = blind/card["compare_image"], "RDKit candidate"
    files = {}
    for key, raw in (("original",orig or u.get("page_image")),("compare",compare)):
        if raw:
            path = (folder / raw).resolve()
            if path.is_relative_to(Path(root).resolve()) and path.suffix.lower()==".png" and path.is_file():
                files[key] = path
    return files, renderer


def svg_url(st):
    svg = validate.render_structure_svg(st)
    return "data:image/svg+xml;base64,"+base64.b64encode(svg.encode()).decode() if svg else None


def detail(root, rid):
    _, db, meta, u, rv = get(root,rid)
    info = p6c_triage.classify_unit(u,meta)
    data = json.loads(rv["payload"]) if rv.get("payload") else payload(u)
    st = data["structure"]
    diagnostics = json.loads(rv["diagnostics"]) if rv.get("diagnostics") else {}
    verify = diagnostics.get("step_verify") or u.get("step_verify") or {}
    images, renderer = image_paths(root, db, u)
    def url(k):
        return "/api/review/asset?rxn="+quote(rid,safe="")+"&kind="+k if k in images else None
    graph = {k:u.get(k) for k in ("reactant_node_ids","product_node_ids","step_index","arrow_id","graph_id")}
    ev = [dict(x,evidence_id=i+1,physical_page=x.get("page"),source_text=x.get("quote")) for i,x in enumerate(u.get("evidence") or [])]
    docs = [dict(doc_id=d["doc_id"],doc_type=d["doc_type"],filename=Path(d["pdf_path"]).name,
                 source_url="/documents/"+quote(d["doc_id"],safe="")) for d in meta["documents"]]
    checks = [dict(key=k,label=k,ok=v.get("passed"),value=v.get("status"),detail=json.dumps(v,ensure_ascii=False))
              for k,v in (verify.get("layers") or {}).items() if isinstance(v,dict)]
    rvdata = dict(light=info["light"], provenance_tier=u["provenance_tier"], graph=graph, step_verify=verify,
                  stereo_audit=diagnostics.get("stereo_audit") or u.get("stereo_audit"),
                  hrms_status=diagnostics.get("hrms_status",info["hrms_status"]), hrms=u.get("hrms_result") or {},
                  hrms_target=u.get("hrms_target"), reporting=u.get("hrms_reporting_evidence"),
                  original_crop_url=url("original"),compare_url=url("compare"),compare_missing="compare" not in images,
                  structure_source=renderer if "compare" in images else "SMILES", edit_checks=checks,
                  full_scheme=dict(**st,conditions_text=(data.get("conditions") or {}).get("conditions_raw"),complete=bool(st["products"])),
                  verdict=rv.get("verdict"), m4_frozen=not unlocked(meta))
    return dict(reaction_id=rid,paper_id=db.parent.name,revision=rv.get("revision",0),review_p6c=rvdata,
                payload=data,documents=docs,evidence=ev,flags=info["reasons"],structure_image=svg_url(st),
                review_status=rv.get("verdict") or "needs_review")


def recheck(u, smiles):
    parts = str(smiles or "").split(">")
    lhs, rhs = (parts[0],parts[2]) if len(parts)==3 else (".".join(u.get("reactant_smiles") or []),parts[0])
    sv = p6c_tools.step_verify(dict(prev_smiles=lhs,next_smiles=rhs,reagents=(u.get("conditions") or {}).get("reagents"),
                                  reaction_type=(u.get("derivation") or {}).get("reaction_type")))
    valid = sv["layers"]["valence"]["passed"]
    hrms = (_binding_status({"product_smiles":rhs},u["hrms_target"]) if u.get("hrms_target")
            else u.get("si_hrms_status","HRMS_UNBOUND"))
    return dict(ok=valid, step_verify=sv, stereo_audit=p6c_tools.stereo_audit(rhs) if valid else {},
                hrms_status=hrms, error=None if valid else "Invalid SMILES")


def verdict(root, body, reviewer, *, staging=False):
    rid, db, meta, u, rv = get(root,body.get("reaction_id"))
    if not staging and not unlocked(meta):
        raise PermissionError("M4 frozen")
    if staging and (db.is_relative_to(paths.state_root()) or db.is_relative_to(paths.ROOT/"02_reactions")):
        raise ValueError("Staging requires a separate ledger copy")
    action = body.get("verdict") or {"confirm":"CONFIRMED","reject":"REJECTED"}.get(body.get("decision"))
    changes = dict(body.get("changes") or {})
    if body.get("smiles"):
        changes["reaction_smiles"] = body["smiles"]
    if action == "CONFIRMED" and changes:
        action = "EDITED_CONFIRMED"
    if action not in {"CONFIRMED","EDITED_CONFIRMED","REJECTED"}:
        raise ValueError("Choose Confirm, Edit & Confirm or Reject")
    data = json.loads(rv["payload"]) if rv.get("payload") else payload(u)
    diagnostics = json.loads(rv["diagnostics"]) if rv.get("diagnostics") else {}
    if changes and action!="REJECTED":
        from .review import _apply_changes
        data, _, _ = _apply_changes(data,changes)
        diagnostics = recheck(u,data["structure"]["reaction_smiles"])
        if not diagnostics["ok"]:
            raise ValueError("Invalid reaction SMILES")
    if action!="REJECTED" and diagnostics.get("hrms_status",u.get("si_hrms_status"))=="HRMS_MISMATCH":
        raise ValueError("HRMS mismatch")
    with closing(connect(db,True)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if not staging and not unlocked(metadata(conn,db.parent.name)):
            raise PermissionError("M4 frozen")
        if fingerprint(json.loads(conn.execute("SELECT data_json FROM units WHERE unit_uid=?",(u["unit_uid"],)).fetchone()[0])) != fingerprint(u):
            raise ValueError("Extraction changed")
        conn.execute("""CREATE TABLE IF NOT EXISTS human_reviews(
          graph_edge_id TEXT, revision INTEGER, verdict TEXT, reviewer TEXT, reviewed_at TEXT,
          request_id TEXT UNIQUE, payload TEXT, diagnostics TEXT, changes TEXT, unit_hash TEXT, staging INTEGER,
          PRIMARY KEY(graph_edge_id,revision))""")
        rev = latest(conn).get(edge(u),{}).get("revision",0)
        if rev!=int(body["expected_revision"]) or rev!=rv.get("revision",0):
            raise ValueError("Stale revision")
        conn.execute("INSERT INTO human_reviews VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                     (edge(u),rev+1,action,reviewer,datetime.now(timezone.utc).isoformat(),uuid.uuid4().hex,
                      json.dumps(data),json.dumps(diagnostics),json.dumps(changes),fingerprint(u),int(staging)))
    return dict(ok=True,revision=rev+1,verdict=action)
