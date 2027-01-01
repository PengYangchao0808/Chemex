"""Promote only current, reviewed graph edges. Staging explicitly requires copied ledgers."""
import argparse
import hashlib
import json
import os
from contextlib import closing
from pathlib import Path

from chemex import paths
from chemex.engine.eligibility import field_path_domains, valid_evidence_rows
from chemex.workbench import store
from chemex.workbench import p6c_review_adapter as adapter


def _documentary_rows(unit):
    """Only promote explicitly attributed quotes from this document."""
    for item in unit.get("evidence") or []:
        if not isinstance(item, dict) or item.get("doc_id") != unit["doc_id"]:
            continue
        page, quote = item.get("page"), item.get("quote")
        if type(page) is not int or page < 1 or not isinstance(quote, str) or not quote.strip():
            continue
        if not valid_evidence_rows([item]):
            continue
        for domain in sorted(field_path_domains(item.get("field_path") or "")):
            yield page, quote, domain, hashlib.sha256(quote.encode()).hexdigest()


def promote(root, target, *, staging=False, project="phorbol"):
    root, target = Path(root).resolve(), Path(target).resolve()
    live = paths.ROOT / "data/reactions"
    if target.name != "chemex.sqlite3" or target.is_relative_to(root):
        raise ValueError("Expected a separate .../chemex.sqlite3")
    if staging:
        if (target.is_relative_to(live) or root.is_relative_to(live) or root == paths.p6c_state_dir()
                or target == paths.prod_db() or (target.exists() and target.stat().st_nlink > 1)):
            raise PermissionError("Staging requires isolated copies")
    elif root != paths.p6c_state_dir():
        raise PermissionError("Use configured P6-C state for live promotion")
    for db in adapter.databases(root):
        with closing(adapter.connect(db)) as src:
            if not staging and not adapter.unlocked(adapter.metadata(src,db.parent.name)):
                raise PermissionError("M4 frozen: review is not unlocked for this state")
    rows = [rec for rec in adapter.records(root) if rec[-1].get("verdict") in ("CONFIRMED","EDITED_CONFIRMED")]
    if any(bool(r[-1]["staging"]) != staging for r in rows):
        raise PermissionError("Cannot mix rehearsal and real decisions")
    if not rows:
        return 0
    count = 0
    digests = {}
    with closing(store.connect(target.parent)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS p6c_edge ON reactions(
           paper_id,json_extract(machine_payload,'$.graph_edge_id'))
           WHERE json_extract(machine_payload,'$.graph_edge_id') IS NOT NULL""")
        for key,db,m,u,rv in rows:
            pid, eid = db.parent.name, adapter.edge(u)
            rid = "p6c-" + hashlib.sha256(key.encode()).hexdigest()[:32]
            if conn.execute("SELECT 1 FROM reviews WHERE request_id=?", (rv["request_id"],)).fetchone():
                continue
            ts, rev = rv["reviewed_at"], rv["revision"]
            doc = next(d for d in m["documents"] if d["doc_id"]==u["doc_id"])
            path = paths.local_input(doc["pdf_path"])
            if path not in digests:
                digests[path] = hashlib.sha256(path.read_bytes()).hexdigest()
            digest = digests[path]
            conn.execute("""INSERT OR IGNORE INTO documents(doc_id,paper_id,doc_type,source_path,document_sha256,created_at)
                            VALUES(?,?,?,?,?,?)""",(doc["doc_id"],pid,doc["doc_type"],str(path),digest,ts))
            data = json.loads(rv["payload"])
            diag = json.loads(rv["diagnostics"])
            data.update(graph_edge_id=eid, tags={"project":project}, human_confirmed=1, staging=staging)
            machine = dict(adapter.payload(u),graph_edge_id=eid)
            conn.execute("""INSERT INTO reactions(reaction_id,paper_id,doc_id,machine_payload,reviewed_payload,
                review_status,revision,outcome,yield_value,updated_at) VALUES(?,?,?,?,?,'human_confirmed',?,?,?,?)
                ON CONFLICT(reaction_id) DO UPDATE SET reviewed_payload=excluded.reviewed_payload,
                revision=excluded.revision,outcome=excluded.outcome,yield_value=excluded.yield_value,
                updated_at=excluded.updated_at,review_status='human_confirmed'""",
                (rid,pid,doc["doc_id"],json.dumps(machine),json.dumps(data),rev,data["outcome"],data.get("yield_value"),ts))
            img = adapter.image_paths(root,db,u)[0].get("original")
            ev = dict(provenance_tier=u["provenance_tier"], step_verify_summary=diag.get("step_verify",u.get("step_verify")),
                      hrms_status=diag.get("hrms_status",u.get("si_hrms_status")), hrms_target=u.get("hrms_target"),
                      reporting=u.get("hrms_reporting_evidence"), crop_path=str(img) if img else u.get("crop_path"),
                      evidence=u.get("evidence"),graph_edge_id=eid)
            source = json.dumps(ev,ensure_ascii=False)
            conn.execute("DELETE FROM evidence WHERE reaction_id=? AND evidence_type IN ('p6c','p6c_quote')",(rid,))
            conn.execute("""INSERT INTO evidence(reaction_id,doc_id,physical_page,evidence_type,source_text,crop_path,
                field_path,quote_hash,created_at) VALUES(?,?,?,'p6c',?,?,'structure',?,?)""",
                (rid,u["doc_id"],u.get("page"),source,ev["crop_path"],hashlib.sha256(source.encode()).hexdigest(),ts))
            conn.executemany("""INSERT OR IGNORE INTO evidence(reaction_id,doc_id,physical_page,evidence_type,
                source_text,field_path,quote_hash,created_at) VALUES(?,?,?,'p6c_quote',?,?,?,?)""",
                ((rid, u["doc_id"], page, quote, field, digest, ts)
                 for page, quote, field, digest in _documentary_rows(u)))
            conn.execute("""INSERT INTO reviews(reaction_id,base_revision,revision,decision,changes,reviewer,
                reviewed_at,source,request_id) VALUES(?,?,?,'confirm',?,?,?,'loopback-editor',?)""",
                (rid,rev-1,rev,rv["changes"],rv["reviewer"],ts,rv["request_id"]))
            count += 1
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir",default=paths.p6c_state_dir())
    parser.add_argument("--prod-db",default=paths.prod_db())
    parser.add_argument("--staging",action="store_true")
    parser.add_argument("--project",default="phorbol")
    args = parser.parse_args()
    try:
        print(json.dumps({"promoted":promote(args.state_dir,args.prod_db,staging=args.staging,project=args.project)}))
    except (PermissionError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
