"""Read-only corpus projection onto the local review workbench.

Source snapshots and navigation windows are never rewritten. A verdict requires
an independently committed, unlocked paper ledger and the exact viewed unit.
"""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from threading import RLock

from chemex.tools.snapshot_io import verify
from chemex.state import audit
from chemex.workbench import p6c_review_adapter as adapter
from chemex.workbench.review import ReviewConflict


def read(path):
    return json.loads(path.read_text("utf-8"))


def identities(items):
    return [i.get("smiles") or "" for i in items]


class Snapshot:
    def __init__(self, path, workspace, *, catalog=None, windows=None, host_root=None):
        self.workspace = Path(workspace).resolve()
        base = Path(path).resolve()
        if (base / "current.json").is_file():
            sid = read(base / "current.json")["id"]
            if not re.fullmatch("[a-f0-9]{64}", sid):
                raise ValueError("Invalid snapshot ID")
            self.source = base / "snapshots" / sid
        else:
            self.source = base
            base = base.parent.parent
        self.id = verify(self.source)["snapshot"]
        self.db = self.source / "unified.sqlite3"
        meta = read(self.source / "manifest.json")
        if "unified.sqlite3" not in meta["files"]:
            raise ValueError("Unpinned snapshot database")
        self.stamp = self.db.stat()
        self.lock = RLock()
        cache = self.workspace / ".cache/chemex"
        self.host = Path(host_root or cache / "host-agent").resolve()
        if not self.host.is_relative_to(cache) or self.host in (cache, self.source) or any(
            self.host.is_relative_to(cache / name) for name in ("v23_review", "unified-104")
        ) or self.host.is_relative_to(self.source):
            raise ValueError("Use an isolated host-agent cache directory")
        options = (base / "reports" / self.id / "windows.json",
                   self.source / "windows.json", base / "review_windows.json")
        self.windows = {}
        for p in ([Path(windows)] if windows else options):
            if not windows and not p.is_file():
                continue
            obj = read(p)
            if obj.get("snapshot") != self.id:
                if windows:
                    raise ValueError("Navigation snapshot mismatch")
                continue
            self.windows = obj["rows"]
            break
        self.documents = {}
        with self.connection() as db:
            self.docs = {r["doc"]: dict(r) for r in db.execute("select * from documents")}
            self.papers = {r["paper"]: dict(r) for r in db.execute(
                "select paper,title,doi,source,family from papers order by paper")}
        indexes = [Path(catalog)] if catalog else [
            (self.workspace / k).with_name("catalog.json")
            for k in meta["inputs"] if k.endswith("/scope.json")
        ]
        for index in indexes:
            if not catalog and (not index.is_file() or not index.resolve().is_relative_to(cache)):
                continue
            for paper in read(index):
                for d in paper["docs"]:
                    name = d["doc_id"]
                    if name in self.docs and d["sha256"] == self.docs[name]["sha256"]:
                        path = (self.workspace / d["input"]).resolve()
                        if path.is_relative_to(self.workspace) and path.suffix.lower() == ".pdf":
                            self.documents[name] = path
        self.digests = {}

    def connection(self):
        st = self.db.stat()
        if (st.st_mtime_ns, st.st_size, st.st_ino) != (
            self.stamp.st_mtime_ns, self.stamp.st_size, self.stamp.st_ino
        ):
            raise ValueError("Snapshot changed; remount after validation")
        db = sqlite3.connect(self.db.as_uri()+"?mode=ro&immutable=1", uri=True)
        db.row_factory = sqlite3.Row
        return closing(db)

    def document(self, doc):
        path = self.documents.get(doc)
        if path is None or not path.is_file():
            raise ValueError("Missing registered document")
        st = path.stat()
        stamp = (st.st_ino, st.st_size, st.st_mtime_ns)
        if self.digests.get(doc) != stamp:
            if hashlib.sha256(path.read_bytes()).hexdigest() != self.docs[doc]["sha256"]:
                raise ValueError("PDF hash mismatch")
            self.digests[doc] = stamp
        return path

    def _drafts(self, paper, local=None):
        db = self.host / "skills" / paper / "state.sqlite3"
        if not db.is_file():
            return
        if db.resolve() != db or db.stat().st_nlink != 1:
            raise ValueError("Invalid ledger path")
        with closing(audit.connect(db)) as conn:
            meta = audit.metadata(conn, paper)
            history = audit.latest(conn)
            sql = "select data_json from units where paper_id=?"
            query = conn.execute(sql, (paper,)) if local is None else conn.execute(
                sql+" and unit_uid=?", (paper, local))
            for row in query:
                unit = json.loads(row[0])
                rv = history.get(audit.edge(unit), {})
                if rv and rv["unit_hash"] != audit.fingerprint(unit):
                    rv = {"revision": rv["revision"]}
                yield db, meta, unit, rv

    def queue(self, q):
        paper = q.get("paper")
        if paper and paper not in self.papers:
            raise ValueError("Unknown paper")
        with self.connection() as db:
            sql = ("select id, paper,local_id,origin,outcome,yield_raw,review,exact,mass,target,"
                   "(select group_concat(code) from gaps where reaction=r.id) flags from reactions r")
            rs = db.execute(sql+" where paper=?", (paper,)) if paper else db.execute(sql)
            rows = {r["id"]: dict(r) for r in rs}
        for pid in ([paper] if paper else self.papers):
            for _, _, u, rv in self._drafts(pid):
                uid = u["unit_uid"]
                rid = f"{pid}:{uid}"
                entry = rows.setdefault(rid, dict(id=rid, paper=pid, local_id=uid, origin="host"))
                entry.update(draft=True, verdict=rv.get("verdict"),
                             draft_flags=u.get("gap_codes") or [], draft_yield=u.get("yield_raw"))
        for r in rows.values():
            r["flags"] = sorted(set(filter(None, (r.get("flags") or "").split(","))) |
                                set(r.pop("draft_flags", [])))
            r["windows"] = len(self.windows.get(r["id"], []))
        data = [r for r in rows.values() if (not q.get("flag") or q["flag"] in r["flags"])
                and (not q.get("origin") or q["origin"] == r["origin"])]
        return dict(snapshot=self.id, papers=self.papers, items=data, windows=len(self.windows))

    def detail(self, rid):
        paper, _, local = rid.partition(":")
        if paper not in self.papers or not local:
            raise ValueError("Unknown reaction")
        rec = next(self._drafts(paper, local), None)
        with self.connection() as db:
            row = db.execute("select data from reactions where id=?", (rid,)).fetchone()
            if not row and not rec:
                raise ValueError("Unknown reaction")
            source = json.loads(row[0]) if row else {}
            versions = {}
            for role in ("reactants","products","mapping"):
                for x in source.get(role, []):
                    if x["cid"] not in versions:
                        versions[x["cid"]] = [dict(v) for v in db.execute(
                            "select version,smiles,formula,inchikey from versions where cid=?",
                            (x["cid"],))]
                    x["smiles"] = next((v["smiles"] for v in versions[x["cid"]]
                                       if v["version"] == x["version"]), None)
            history = [json.loads(r[0]) for r in db.execute(
                "select data from comparison where reaction=?", (rid,))]
        data = dict(id=rid, snapshot=self.id, source=source, versions=versions, history=history,
                    windows=self.windows.get(rid, []), m4_frozen=True, revision=0, paper_revision=0,
                    documents=[d for d in self.docs.values() if d["paper"] == paper])
        evidence = []
        if rec:
            _, meta, u, rv = rec
            data.update(draft=u, unit_hash=audit.fingerprint(u), m4_frozen=not audit.unlocked(meta),
                        revision=rv.get("revision", 0), paper_revision=meta.get("revision", 0),
                        verdict=rv.get("verdict"), reviewed=json.loads(rv.get("payload","null")))
            evidence.extend(u.get("evidence", []))
        elif (self.host / "skills" / paper / "state.sqlite3").is_file():
            db = self.host / "skills" / paper / "state.sqlite3"
            if db.resolve() != db:
                raise ValueError("Invalid ledger path")
            with closing(audit.connect(db)) as conn:
                data["paper_revision"] = audit.metadata(conn, paper).get("revision", 0)
        evidence.extend(source.get("evidence", []))
        data["views"] = []
        for kind, items in (("evidence", evidence), ("navigation", data["windows"])):
            for item in items:
                doc = item.get("doc_id") or item.get("doc")
                d = self.docs.get(doc)
                if not d or d["paper"] != paper or (item.get("sha256") or d["sha256"]) != d["sha256"]:
                    continue
                if type(item.get("page")) is not int or not 1 <= item["page"] <= d["pages"]:
                    continue
                view = dict(kind=kind,doc_id=doc,page=item["page"],bbox=item.get("bbox"),
                            quote=item.get("quote"),headings=item.get("headings",[]))
                if view not in data["views"]:
                    data["views"].append(view)
        return data

    def crop(self, rid, n, full=False):
        import pymupdf
        views = self.detail(rid)["views"]
        if not 0 <= n < len(views):
            raise ValueError("Unknown evidence")
        item = views[n]
        with self.lock, pymupdf.open(self.document(item["doc_id"])) as pdf:
            page = pdf[item["page"]-1]
            clip = page.rect if full or not item["bbox"] else page.rect & (
                pymupdf.Rect(item["bbox"]) * page.rotation_matrix)
            if not clip or clip.is_empty:
                raise ValueError("Invalid evidence bbox")
            scale = min(4, 4400 / max(clip.width, clip.height))
            return page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=clip).tobytes("png")

    def verdict(self, body):
        if body.get("snapshot") != self.id or not body.get("reviewer","").strip():
            raise ValueError("Snapshot ID and reviewer required")
        rid = body["id"]
        paper, _, local = rid.partition(":")
        with self.lock:
            if paper not in self.papers or not local:
                raise ValueError("Unknown reaction")
            rec = next(self._drafts(paper, local), None)
            if not rec or not audit.unlocked(rec[1]):
                raise PermissionError("M4 frozen or missing committed draft")
            db, meta, u, rv = rec
            if (body.get("expected_revision") != rv.get("revision", 0) or
                    body.get("unit_hash") != audit.fingerprint(u)):
                raise ReviewConflict("Draft or review changed")
            action = body["verdict"]
            if action not in ("CONFIRMED", "REJECTED"):
                raise ValueError("Unknown verdict")
            changes = {"snapshot":self.id, "reason":str(body.get("reason","")).strip()}
            diagnostics = {}
            payload = json.loads(rv["payload"]) if rv.get("payload") else adapter.payload(u)
            if action == "REJECTED":
                if not changes["reason"]:
                    raise ValueError("Rejection requires a reason")
            else:
                if not u.get("evidence"):
                    raise ValueError("Missing evidence")
                original = payload["structure"]["reaction_smiles"]
                smiles = body.get("reaction_smiles", original)
                if smiles != original:
                    from chemex.workbench.review import _apply_changes
                    changes["reaction_smiles"] = smiles
                    payload, _, _ = _apply_changes(payload, {"reaction_smiles":smiles})
                    action = "EDITED_CONFIRMED"
                if u["reaction_outcome"] == "formed" or smiles != original:
                    diagnostics = adapter.recheck(u, smiles)
                    if not diagnostics["ok"] or diagnostics["hrms_status"] == "HRMS_MISMATCH":
                        raise ValueError("Invalid structure or HRMS mismatch")
            result = audit.append_verdict(db,u,rv,body,action,body["reviewer"],payload,
                                          diagnostics,changes,False)
            adapter.clear_queue_cache(self.host)
            return result

