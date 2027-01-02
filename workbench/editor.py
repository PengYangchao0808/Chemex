from __future__ import annotations
import base64, getpass, json, mimetypes, os, socket, urllib.request, uuid, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit
from chemex.tools import legacy
from chemex import paths
from .assets import asset_text, BUNDLES
from threading import Lock
from chemex.workbench import p6c_review_adapter as adapter
from chemex.workbench import queue_hierarchy
from chemex.workbench import review
from chemex.workbench import store
from chemex.workbench import collab
from chemex.workbench import compound_registry
from chemex.workbench import v23_adapter
from chemex.workbench import v23_groups
from chemex.workbench import v23_review as v23
from chemex.workbench import workbench_api as wb
PACKAGE_DIR = Path(__file__).resolve().parent; STATIC_DIR = PACKAGE_DIR / "static"
SHARED_KETCHER = Path("data") / "assets" / "chemex" / "legacy_ketcher"
def resolve_legacy_dir(data_dir: str | Path, legacy_dir: str | Path | None = None) -> Path:
    if legacy_dir: return Path(legacy_dir).resolve()
    env = os.environ.get("CHEMEX_KETCHER_DIR")
    if env: return Path(env).resolve()
    d = Path(data_dir).resolve()
    ws = d.parent.parent if d.parts[-2:] == ("data", "reactions") else d.parent
    return (ws / SHARED_KETCHER).resolve()
def _frame_html(legacy_dir: Path) -> str:
    html = (STATIC_DIR / "ketcher_frame.html").read_text(encoding="utf-8"); assets = legacy_dir / "assets"
    chunk = next(iter(sorted(assets.glob("ketcherCanvas-*.js"))), None); kcss = next(iter(sorted(assets.glob("ketcherCanvas-*.css"))), None)
    css = sorted(assets.glob("index-*.css"), key=lambda p: p.stat().st_size)
    for key, value in {"__KETCHER_CHUNK__": chunk.name if chunk else "", "__KETCHER_CSS__": kcss.name if kcss else "",
                       "__BASE_CSS__": css[0].name if css else "", "__MAIN_CSS__": css[-1].name if css else ""}.items():
        html = html.replace(key, value)
    return html
class ReviewHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
def make_server(data_dir: str | Path, vault_dir: str | Path | None = None, *, port: int = 8765,
                legacy_dir: str | Path | None = None, v23_dir: str | Path | None = None,
                snapshot=None, catalog=None, windows=None, host_root=None,
                host: str = "127.0.0.1", collab_token: str | None = None,
                secure_cookies: bool = False) -> tuple[ReviewHTTPServer, dict[str, Any]]:
    data_dir = Path(data_dir).resolve()
    ws_root = data_dir.parent.parent if data_dir.parts[-2:] == ("data", "reactions") else data_dir.parent
    vault_dir = Path(vault_dir).resolve() if vault_dir else ws_root / "vault"
    legacy_dir = resolve_legacy_dir(data_dir, legacy_dir)
    root = paths.p6c_state_dir(ws_root) if data_dir.parts[-2:] == ("data", "reactions") else data_dir / "p6c_state"
    active = (root/"skills").is_dir()
    v23_root = v23.guard_v23_dir(v23_dir) if v23_dir else None
    v23_lock = Lock()
    tok = collab_token if collab_token is not None else os.environ.get("CHEMEX_COLLAB_TOKEN")
    bind_host = collab.validate_bind_host(host, tok)
    collab_state = collab.CollabState(
        token=tok,
        claims_path=(root / "collab_claims.json") if active else (data_dir / "collab_claims.json"),
    )
    corpus = None
    if snapshot:
        from .snapshot import Snapshot
        corpus = Snapshot(snapshot, ws_root, catalog=catalog, windows=windows, host_root=host_root)
    class Handler(BaseHTTPRequestHandler):
        server_version = "ChemExReview/2.0"
        def log_message(self, fmt: str, *args: Any) -> None: return
        @property
        def _port(self) -> int: return int(self.server.server_address[1])
        def _loopback_client(self) -> bool:
            if collab_state.enabled: return True
            return str(self.client_address[0]) in {"127.0.0.1", "::1"}
        def _host_ok(self) -> bool:
            if collab_state.enabled: return bool(self.headers.get("Host", "").strip())
            try:
                u = urlsplit("http://" + self.headers.get("Host", ""))
                return u.hostname in {"127.0.0.1", "localhost"} and u.port in {None, self._port}
            except Exception: return False
        def _origin_ok(self) -> bool:
            origin = self.headers.get("Origin", "")
            if not collab_state.enabled:
                return origin in {f"http://127.0.0.1:{self._port}", f"http://localhost:{self._port}"}
            if not origin: return True
            try:
                o = urlsplit(origin)
                h = urlsplit("http://" + self.headers.get("Host", ""))
                return o.scheme in {"http", "https"} and o.hostname == h.hostname and (o.port or None) == (h.port or None)
            except Exception: return False
        def _session(self) -> dict[str, Any] | None:
            return collab_state.authenticate(self.headers.get("Cookie"))
        def _require_collab(self, path: str, *, is_api: bool) -> dict[str, Any] | None:
            if not collab_state.enabled:
                return {"reviewer": getpass.getuser() or "local-human"}
            sess = self._session()
            if sess is not None:
                return sess
            if is_api:
                self._json(401, {"error": "login required", "login_url": "/collab-login"})
            else:
                self.send_response(302)
                self.send_header("Location", "/collab-login?next=" + quote(path or "/?review=1", safe=""))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
            return None
        def _paper_from_body(self, body: dict[str, Any]) -> str:
            pid = str(body.get("paper_id") or "").strip()
            if pid: return pid
            rid = str(body.get("reaction_id") or "").strip()
            if ":" in rid: return rid.split(":", 1)[0]
            ids = body.get("reaction_ids")
            if isinstance(ids, list) and ids and ":" in str(ids[0]):
                return str(ids[0]).split(":", 1)[0]
            return ""
        def _send(self, status: int, body: bytes, ctype: str = "application/json; charset=utf-8", extra: dict[str, str] | None = None, *, head: bool = False) -> None:
            self.send_response(status); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store"); self.send_header("X-Content-Type-Options", "nosniff"); self.send_header("Referrer-Policy", "no-referrer")
            for k, v in (extra or {}).items(): self.send_header(k, v)
            self.end_headers()
            if not head: self.wfile.write(body)
        def _json(self, status: int, obj: Any, extra: dict[str, str] | None = None) -> None:
            self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), extra=extra)
        def _read_json(self, limit: int) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0 or length > limit: raise ValueError("invalid body size")
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(data, dict): raise ValueError("JSON body must be an object")
            return data
        def _static(self, relative: str) -> None:
            try:
                path = (legacy_dir / unquote(relative)).resolve()
                if not path.is_relative_to(legacy_dir) or not path.is_file(): self._send(404, b"not found", "text/plain"); return
                ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                if path.suffix == ".js": ctype = "text/javascript"
                if path.suffix == ".wasm": ctype = "application/wasm"
                self._send(200, path.read_bytes(), ctype)
            except Exception: self._send(404, b"not found", "text/plain")
        def _static_workbench(self, relative: str) -> None:
            try:
                path = (STATIC_DIR / unquote(relative)).resolve()
                if not path.is_relative_to(STATIC_DIR) or not path.is_file(): self._send(404, b"not found", "text/plain"); return
                ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                if path.suffix == ".js": ctype = "text/javascript"
                if path.suffix == ".css": ctype = "text/css"
                key = path.relative_to(STATIC_DIR).as_posix()
                self._send(200, asset_text(key).encode() if key in BUNDLES else path.read_bytes(), ctype)
            except Exception: self._send(404, b"not found", "text/plain")
        def _legacy_error(self, exc: Exception) -> None:
            if hasattr(exc, "code") and hasattr(exc, "status"):
                self._json(int(getattr(exc, "status", 400)), {"error": str(getattr(exc, "message", exc)), "code": getattr(exc, "code"), "details": getattr(exc, "details", {})})
            else: self._json(400, {"error": f"{type(exc).__name__}: {exc}"})
        def _reaction_json(self, reaction_id: str, *, include_evidence_images: bool = True) -> dict[str, Any] | None:
            conn = store.connect(data_dir)
            try:
                row = store.get_reaction(conn, reaction_id)
                if row is None: return None
                evidence = store.get_evidence(conn, reaction_id)
                docs = {d["doc_id"]: d for d in store.get_documents(conn, row["paper_id"])}
                documents = wb.reaction_documents(conn, row["paper_id"])
                last = conn.execute("SELECT decision,reviewer,reviewed_at,source,base_revision,revision FROM reviews WHERE reaction_id=? ORDER BY review_id DESC LIMIT 1", (reaction_id,)).fetchone()
                review_count = int(conn.execute("SELECT COUNT(*) FROM reviews WHERE reaction_id=?", (reaction_id,)).fetchone()[0])
            finally: conn.close()
            last_review = dict(last) if last is not None else None
            payload = store.active_payload(row); structure_rel = review.ensure_structure_image(data_dir, row); structure_url = None
            if structure_rel and (data_dir / structure_rel).is_file():
                structure_url = "data:image/svg+xml;base64," + base64.b64encode((data_dir / structure_rel).read_bytes()).decode("ascii")
            crops = []
            for ev in evidence:
                item = dict(ev); item["quote_hash"] = str(item.get("quote_hash", ""))[:16]
                doc = docs.get(ev.get("doc_id")) or {}
                item["doc_type"] = doc.get("doc_type")
                item["source_url"] = f"/documents/{quote(str(ev.get('doc_id', '')), safe='')}?page={int(ev.get('physical_page') or 1)}"
                crop_abs = wb.resolve_inside(data_dir, ev.get("crop_path"), suffix=".png")
                if crop_abs is not None and crop_abs.is_file():
                    if include_evidence_images:
                        item["image"] = "data:image/png;base64," + base64.b64encode(crop_abs.read_bytes()).decode("ascii")
                    item["crop_url"] = f"/api/evidence/{int(ev['evidence_id'])}/crop"
                else:
                    item["crop_url"] = None
                crops.append(item)
            flags = [str(flag) for flag in (row.get("flags") or []) if str(flag)]
            structure_status, _reaction_smiles = wb.structure_info(row)
            state_kind, state_label = wb.reaction_state(row, last_review)
            return {"reaction_id": reaction_id, "paper_id": row["paper_id"], "revision": row["revision"], "review_status": row["review_status"],
                    "reviewed": row.get("reviewed_payload") is not None, "payload": payload,
                    "machine_payload": row["machine_payload"], "structure_image": structure_url, "evidence": crops,
                    "last_review": last_review, "review_count": review_count,
                    "flags": flags, "flag_count": len(flags), "structure_status": structure_status,
                    "paper_short": wb.paper_short(row["paper_id"]), "state_kind": state_kind, "state_label": state_label,
                    "documents": documents}
        def _reaction_list(self, query: dict[str, list[str]]) -> dict[str, Any]:
            status = (query.get("status") or [""])[0].strip(); q = (query.get("q") or [""])[0].strip().casefold(); conn = store.connect(data_dir)
            try: rows = store.list_reactions(conn)
            finally: conn.close()
            items = []
            for row in rows:
                payload = store.active_payload(row)
                if status == "pending" and row["review_status"] == "human_confirmed": continue
                if status and status not in {"all", "pending"} and row["review_status"] != status: continue
                hay = " ".join(str(x or "") for x in (row["reaction_id"], row["paper_id"], payload.get("entry_label"), payload.get("reaction_title"), payload.get("yield_raw"), payload.get("notes"))).casefold()
                if q and q not in hay: continue
                items.append({"reaction_id": row["reaction_id"], "paper_id": row["paper_id"], "revision": row["revision"], "review_status": row["review_status"], "tier": payload.get("tier"), "entry_label": payload.get("entry_label"), "reaction_title": payload.get("reaction_title"), "yield_raw": payload.get("yield_raw"), "outcome": payload.get("outcome"), "structure_status": (payload.get("structure") or {}).get("structure_status"), "updated_at": row["updated_at"]})
            return {"reactions": items, "count": len(items), "total": len(rows), "status": status or "all", "q": q}
        def _workbench(self, query: dict[str, list[str]]) -> dict[str, Any]:
            return wb.build_workbench(data_dir, (query.get("paper") or [""])[0], (query.get("status") or ["all"])[0])
        def _evidence_crop(self, evidence_id: int) -> None:
            conn = store.connect(data_dir)
            try: row = conn.execute("SELECT crop_path FROM evidence WHERE evidence_id=?", (evidence_id,)).fetchone()
            finally: conn.close()
            crop = wb.resolve_inside(data_dir, row["crop_path"], suffix=".png") if row is not None else None
            if crop is None or not crop.is_file(): self._send(404, b"crop not found", "text/plain"); return
            try: body = crop.read_bytes()
            except OSError: self._send(404, b"crop not found", "text/plain"); return
            self._send(200, body, "image/png")
        def _serve_document(self, raw_doc_id: str, *, head: bool = False, range_header: str | None = None) -> None:
            """Stream one registered PDF; optional single byte Range, never writes."""
            doc_id = unquote(raw_doc_id)
            if not doc_id or doc_id in {".", ".."} or any(ch in doc_id for ch in ("/", "\\", "\x00")):
                self._send(404, b"document not found", "text/plain", head=head); return
            if corpus and doc_id in corpus.documents:
                pdf_path = corpus.document(doc_id)
            elif active:
                from contextlib import closing
                doc = None
                for db in adapter.databases(root):
                    with closing(adapter.connect(db)) as conn:
                        m = adapter.metadata(conn, db.parent.name)
                    doc = next(({"source_path":d["pdf_path"]} for d in m["documents"] if d["doc_id"]==doc_id),None)
                    if doc: break
                # Resolve exact ledger IDs first, even when a legacy vault is mounted.
                pdf_path = wb.resolve_inside(ws_root, doc["source_path"], suffix=".pdf") if doc else None
                if doc is None and v23_root is not None:
                    pdf_path = v23_adapter.resolve_v23_document(doc_id)
            elif v23_root is not None:
                pdf_path = v23_adapter.resolve_v23_document(doc_id)
            else:
                conn = store.connect(data_dir)
                try: doc = conn.execute("SELECT source_path FROM documents WHERE doc_id=?", (doc_id,)).fetchone()
                finally: conn.close()
                pdf_path = wb.resolve_inside(data_dir.parent.parent if data_dir.parts[-2:] == ("data", "reactions") else data_dir.parent, doc["source_path"], suffix=".pdf") if doc is not None else None
            if pdf_path is None or not pdf_path.is_file(): self._send(404, b"document not found", "text/plain", head=head); return
            try: size = pdf_path.stat().st_size
            except OSError: self._send(404, b"document not found", "text/plain", head=head); return
            if range_header is not None:
                bounds = wb.parse_single_range(range_header, size); status = 206
                if bounds is None:
                    self._send(416, b"requested range not satisfiable", "text/plain; charset=utf-8",
                               extra={"Content-Range": f"bytes */{size}", "Accept-Ranges": "bytes"}, head=head); return
            else: bounds = (0, size - 1) if size else (0, -1); status = 200
            start, end = bounds; length = max(0, end - start + 1)
            self.send_response(status); self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Length", str(length)); self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Disposition", f'inline; filename="{pdf_path.name}"')
            self.send_header("Cache-Control", "no-store"); self.send_header("X-Content-Type-Options", "nosniff"); self.send_header("Referrer-Policy", "no-referrer")
            if status == 206: self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if head or length <= 0: return
            remaining = length
            try:
                with pdf_path.open("rb") as handle:
                    if start: handle.seek(start)
                    while remaining > 0:
                        chunk = handle.read(min(65536, remaining))
                        if not chunk: break
                        self.wfile.write(chunk); remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError): return
        def _chemdraw_paste(self, body: dict[str, Any]) -> dict[str, Any]:
            text = body.get("text")
            if isinstance(text, str) and text.strip(): return {"source": "text", "candidate": legacy.clipboard_text_candidate(text)}
            return {"source": "native-clipboard", "candidate": legacy.clipboard_native_candidate(), "probe": legacy.clipboard_probe()}
        def _ocsr(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            status = legacy.ocsr_status()
            if not status.get("molscribe"): return 503, {"error": "MolScribe/OCSR provider unavailable; no stub structure was returned", "provider": status}
            rid = str(body.get("reaction_id") or ""); index = int(body.get("evidence_index") or 0)
            conn = store.connect(data_dir)
            try: ev = store.get_evidence(conn, rid)
            finally: conn.close()
            if index < 0 or index >= len(ev) or not ev[index].get("crop_path"): return 404, {"error": "evidence crop not found"}
            path = data_dir / ev[index]["crop_path"]
            return (200, legacy.ocsr_recognize(path.read_bytes())) if path.is_file() else (404, {"error": "evidence crop file missing"})
        def do_GET(self) -> None:
            try:
                if not self._loopback_client() or not self._host_ok(): self._send(403, b"loopback host required", "text/plain"); return
                parsed = urlsplit(self.path); path = parsed.path
                if path in {"/health","/api/health"}: self._json(200, {"ok": True, "service": "chemex-editor", "version": "P6-C",
                    "auth": "collab-token" if collab_state.enabled else "loopback-only",
                    "collab": collab_state.enabled,
                    "snapshot": corpus.id if corpus else None, "v23": v23_root is not None,
                    "features": ["structure-preview", "structure-save", "generic-ocsr", "document-range", "workbench-v2", "evidence-crop", "smiles-validate", "structure-candidates", "p6c-review"]}); return
                if path == "/collab-login":
                    self._static_workbench("collab_login.html"); return
                if path == "/api/collab/me":
                    if not collab_state.enabled:
                        self._json(200, {"enabled": False}); return
                    sess = self._session()
                    if sess is None:
                        self._json(401, {"enabled": True, "authenticated": False}); return
                    self._json(200, {"enabled": True, "authenticated": True, **sess}); return
                if self._require_collab(self.path, is_api=path.startswith(("/api/", "/documents/"))) is None:
                    return
                if path == "/api/collab/claims":
                    self._json(200, {"claims": collab_state.list_claims()}); return
                if path == "/snapshot" or path.startswith("/api/snapshot/"):
                    if not corpus:
                        self._json(404, {"error":"Snapshot not mounted"}); return
                    q = {k:v[0] for k,v in parse_qs(parsed.query).items()}
                    try:
                        if path == "/snapshot":
                            self._static_workbench("snapshot.html")
                        elif path == "/api/snapshot/queue":
                            self._json(200, corpus.queue(q))
                        elif path == "/api/snapshot/detail":
                            self._json(200, corpus.detail(q["id"]))
                        elif path == "/api/snapshot/crop":
                            self._send(200, corpus.crop(q["id"],int(q["index"]),q.get("full")=="1"), "image/png")
                        else:
                            self._json(404, {"error":"Unknown snapshot action"})
                    except (ValueError, KeyError, TypeError) as exc:
                        self._json(400, {"error":str(exc)})
                    return
                if path in ("/blind", "/blind/"):
                    # Standalone blind-review page retired; keep old bookmarks working.
                    self.send_response(302)
                    self.send_header("Location", "/?review=1")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    return
                if path.startswith("/api/v23/"):
                    if v23_root is None:
                        self._json(404, {"error": "v2.3 isolated store not mounted; launch with --v23-store"}); return
                    q = {k: v[0] for k, v in parse_qs(parsed.query).items()}
                    if path == "/api/v23/data":
                        with v23_lock:
                            payload = v23.query_v23_data(
                                v23_root,
                                mode=q.get("mode", "blind60"),
                                paper=q.get("paper", ""),
                                tier=q.get("tier", ""),
                                light=q.get("light", ""),
                                status=q.get("status", ""),
                            )
                        self._json(200, payload); return
                    if path == "/api/v23/stats":
                        with v23_lock:
                            self._json(200, v23.compute_v23_stats(v23_root)); return
                    if path == "/api/v23/error-set":
                        with v23_lock:
                            self._json(200, v23_adapter.build_v23_error_set(v23_root)); return
                    if path == "/api/v23/groups":
                        with v23_lock:
                            self._json(200, v23_groups.build_v23_groups(
                                v23_root,
                                subset=q.get("subset", "all"),
                                paper=q.get("paper", ""),
                            )); return
                    if path == "/api/v23/compound-registry":
                        pid = q.get("paper", "").strip()
                        if not pid:
                            self._json(400, {"error": "paper query param required"}); return
                        with v23_lock:
                            reg = compound_registry.build_paper_registry(v23_root, pid, persist=True)
                        self._json(200, {
                            "paper_id": reg["paper_id"],
                            "node_count": reg["node_count"],
                            "edge_count": reg["edge_count"],
                            "propagated_count": reg["propagated_count"],
                            "superseded_count": reg.get("superseded_count", 0),
                            "conflict_count": reg["conflict_count"],
                            "nodes": reg["nodes"],
                            "edges": reg["edges"],
                        }); return
                    if path == "/api/v23/compounds":
                        with v23_lock:
                            self._json(200, compound_registry.list_all_compounds(
                                v23_root,
                                paper=q.get("paper", "").strip(),
                                filter_mode=q.get("filter", "missing").strip() or "missing",
                            )); return
                    if path == "/api/v23/image":
                        img = v23.resolve_v23_image(v23_root, q.get("key", ""), q.get("kind", "compare"))
                        if img is None:
                            self._send(404, b"missing", "text/plain"); return
                        self._send(200, img.read_bytes(), "image/png"); return
                    self._json(404, {"error": "not found"}); return
                if path in {"/", "/edit"}: self._send(200, (STATIC_DIR / "workbench.html").read_bytes(), "text/html; charset=utf-8"); return
                if path == "/ketcher_frame": self._send(200, _frame_html(legacy_dir).encode("utf-8"), "text/html; charset=utf-8"); return
                if path.startswith("/static/"):
                    self._static_workbench(path[len("/static/"):]); return
                if path.startswith("/documents/"):
                    values = self.headers.get_all("Range") or []
                    self._serve_document(path[len("/documents/"):], range_header=(values[0] if len(values) == 1 else ("bytes=0-1,2-3" if values else None))); return
                for prefix in ("/assets/", "/ketcher/", "/legacy/"):
                    if path.startswith(prefix):
                        self._static(path[len("/legacy/"):] if prefix == "/legacy/" else prefix[1:] + path[len(prefix):]); return
                if path.startswith("/api/review/"):
                    q = dict((k,v[0]) for k,v in parse_qs(parsed.query).items())
                    if path=="/api/review/workbench":
                        self._json(200,adapter.queue(root,q.get("paper"),q.get("light"),q.get("tier") or q.get("provenance_tier"),q.get("status","all"),q.get("bucket","")));return
                    if path=="/api/review/projects":
                        self._json(200,queue_hierarchy.projects_summary(root, project=q.get("project","")));return
                    if path=="/api/review/papers":
                        self._json(200,queue_hierarchy.papers_list(
                            root,
                            project=q.get("project",""),
                            bucket=q.get("bucket",""),
                            dipole=q.get("dipole",""),
                            slice_name=q.get("slice",""),
                            q=q.get("q",""),
                            sort=q.get("sort","pending_first"),
                            claims=collab_state.list_claims(),
                        ));return
                    if path=="/api/review/reactions":
                        gt = q.get("group_tables","1").strip().lower() not in {"0","false","no","off"}
                        inc_flat = q.get("flat","1").strip().lower() not in {"0","false","no","off"}
                        self._json(200,queue_hierarchy.reactions_for_paper(
                            root,
                            paper=q.get("paper",""),
                            status=q.get("status","all"),
                            light=q.get("light",""),
                            tier=q.get("tier") or q.get("provenance_tier",""),
                            bucket=q.get("bucket",""),
                            slice_name=q.get("slice",""),
                            group_tables=gt,
                            sort=q.get("sort","paper"),
                            include_flat=inc_flat,
                        ));return
                    if path=="/api/review/reaction":
                        self._json(200,adapter.detail(root,q.get("rxn")));return
                    if path=="/api/review/asset":
                        _,db,_,u,_=adapter.get(root,q.get("rxn"))
                        asset=adapter.image_paths(root,db,u)[0].get(q.get("kind"))
                        if not asset: self._send(404,b"missing");return
                        self._send(200,asset.read_bytes(),"image/png");return
                if v23_root is not None and path in {"/api/reaction", "/api/workbench"}:
                    query = parse_qs(parsed.query)
                    if path == "/api/workbench":
                        with v23_lock:
                            self._json(200, v23_adapter.build_v23_workbench(
                                v23_root,
                                paper=(query.get("paper") or [""])[0],
                                status=(query.get("status") or ["all"])[0],
                                subset=(query.get("subset") or ["all"])[0],
                            )); return
                    with v23_lock:
                        result = v23_adapter.build_v23_reaction_detail(v23_root, (query.get("rxn") or [""])[0])
                    if result is None: self._json(404, {"error": "reaction not found"}); return
                    self._json(200, result); return
                if active and path.endswith("/candidates"):
                    self._json(200,{"candidates":[]});return
                if active:
                    self._send(404,b"Use P6-C review");return
                if path in {"/api/reactions", "/api/reaction", "/api/workbench"}:
                    query = parse_qs(parsed.query)
                    if path == "/api/reactions": self._json(200, self._reaction_list(query)); return
                    if path == "/api/workbench": self._json(200, self._workbench(query)); return
                    result = self._reaction_json((query.get("rxn") or [""])[0])
                    if result is None: self._json(404, {"error": "reaction not found"}); return
                    self._json(200, result); return
                if path.startswith("/api/evidence/") and path.endswith("/crop"):
                    middle = path[len("/api/evidence/"):-len("/crop")]
                    if middle.isascii() and middle.isdigit() and len(middle) <= 18: self._evidence_crop(int(middle)); return
                if path.startswith("/api/reactions/") and path.endswith("/candidates"):
                    middle = path[len("/api/reactions/"):-len("/candidates")]
                    if middle and "/" not in middle and "\\" not in middle:
                        result = wb.candidate_listing(data_dir, unquote(middle))
                        if result is None: self._json(404, {"error": "reaction not found"}); return
                        self._json(200, result); return
                self._send(404, b"not found", "text/plain")
            except Exception as exc: self._json(500, {"error": f"{type(exc).__name__}: {exc}"})
        def do_HEAD(self) -> None:
            try:
                if not self._loopback_client() or not self._host_ok(): self._send(403, b"loopback host required", "text/plain", head=True); return
                path = urlsplit(self.path).path
                if path.startswith("/documents/"):
                    values = self.headers.get_all("Range") or []
                    self._serve_document(path[len("/documents/"):], head=True, range_header=(values[0] if len(values) == 1 else ("bytes=0-1,2-3" if values else None))); return
                self._send(404, b"not found", "text/plain", head=True)
            except Exception as exc: self._json(500, {"error": f"{type(exc).__name__}: {exc}"})
        def do_POST(self) -> None:
            try:
                if not self._loopback_client() or not self._host_ok(): self._json(403, {"error": "loopback host required"}); return
                if not self._origin_ok(): self._json(403, {"error": "same-origin required"}); return
                path = self.path.split("?", 1)[0]
                if path == "/api/collab/login":
                    body = self._read_json(16_000)
                    sid, info_s = collab_state.login(str(body.get("token") or ""), str(body.get("reviewer") or ""), str(self.client_address[0]))
                    self._json(200, {"ok": True, **info_s}, extra={"Set-Cookie": collab_state.make_cookie(sid, secure=secure_cookies)}); return
                if path == "/api/collab/logout":
                    collab_state.logout(self.headers.get("Cookie"))
                    self._json(200, {"ok": True}, extra={"Set-Cookie": collab_state.clear_cookie()}); return
                sess = self._require_collab(path, is_api=True)
                if sess is None: return
                authed_reviewer = sess["reviewer"]
                if path == "/api/collab/claim":
                    body = self._read_json(16_000)
                    self._json(200, {"ok": True, "claim": collab_state.claim(str(body.get("paper_id") or ""), authed_reviewer)}); return
                if path == "/api/collab/release":
                    body = self._read_json(16_000)
                    released = collab_state.release(str(body.get("paper_id") or ""), authed_reviewer)
                    self._json(200, {"ok": True, "released": released}); return
                if path == "/api/snapshot/verdict":
                    if not corpus:
                        self._json(404, {"error":"Snapshot not mounted"}); return
                    self._json(200, corpus.verdict(self._read_json(500_000))); return
                if path=="/api/v23/save":
                    if v23_root is None:
                        self._json(404, {"error": "v2.3 isolated store not mounted; launch with --v23-store"}); return
                    body = self._read_json(2_000_000)
                    pid = self._paper_from_body(body)
                    if collab_state.enabled:
                        collab_state.check_write_allowed(pid, authed_reviewer)
                        body = dict(body, reviewer=authed_reviewer)
                    with v23_lock:
                        result = v23.save_v23_verdict(v23_root, body)
                    self._json(200, result);return
                if path=="/api/v23/batch-confirm":
                    if v23_root is None:
                        self._json(404, {"error": "v2.3 isolated store not mounted; launch with --v23-store"}); return
                    body = self._read_json(2_000_000)
                    ids = body.get("reaction_ids")
                    if not isinstance(ids, list):
                        raise ValueError("reaction_ids must be a list")
                    if collab_state.enabled:
                        for rid_item in ids:
                            if ":" in str(rid_item):
                                collab_state.check_write_allowed(str(rid_item).split(":", 1)[0], authed_reviewer)
                    with v23_lock:
                        result = v23_groups.batch_confirm_v23(
                            v23_root,
                            [str(x) for x in ids],
                            reviewer=(authed_reviewer if collab_state.enabled else str(body.get("reviewer") or "local-human")),
                            skip_errors=bool(body.get("skip_errors", True)),
                        )
                    self._json(200, result);return
                if path=="/api/v23/undo":
                    if v23_root is None:
                        self._json(404, {"error": "v2.3 isolated store not mounted; launch with --v23-store"}); return
                    body = self._read_json(2_000_000)
                    with v23_lock:
                        result = v23_groups.undo_v23_verdict(
                            v23_root,
                            str(body.get("reaction_id") or ""),
                            body.get("previous_entry"),
                        )
                    self._json(200, result);return
                if path=="/api/v23/sync-compound":
                    if v23_root is None:
                        self._json(404, {"error": "v2.3 isolated store not mounted; launch with --v23-store"}); return
                    body = self._read_json(2_000_000)
                    with v23_lock:
                        result = v23_adapter.sync_compound_v23(v23_root, body)
                    self._json(200, result);return
                if path=="/api/v23/compounds/override":
                    if v23_root is None:
                        self._json(404, {"error": "v2.3 isolated store not mounted; launch with --v23-store"}); return
                    body = self._read_json(2_000_000)
                    with v23_lock:
                        result = compound_registry.update_compound_override(v23_root, body)
                    self._json(200, result);return
                if path=="/api/p6c/verdict":
                    body = self._read_json(2_000_000)
                    pid = self._paper_from_body(body)
                    if collab_state.enabled:
                        collab_state.check_write_allowed(pid, authed_reviewer)
                    with collab_state.paper_lock(pid or "_global"):
                        self._json(200,adapter.verdict(root,body,authed_reviewer));return
                if v23_root is None and active and path in {"/api/apply-review-patch","/api/reaction-structure","/api/ocsr"}:
                    self._json(403,{"error":"Use P6-C verdict"});return
                if path in {"/api/chemdraw/paste", "/api/ocsr", "/api/ocsr/image", "/api/apply-review-patch",
                            "/api/structure/preview", "/api/reaction-structure", "/api/smiles/validate", "/api/review/recheck"}:
                    body = self._read_json(8_000_000 if path in {"/api/ocsr/image", "/api/smiles/validate"} else 2_000_000)
                    if path == "/api/smiles/validate":
                        self._json(200, wb.validate_smiles_request(body)); return
                    if path == "/api/review/recheck":
                        result = adapter.recheck(adapter.get(root,body.get("reaction_id"))[3], body.get("smiles"))
                        self._json(200, result); return
                    if path == "/api/chemdraw/paste":
                        try: self._json(200, self._chemdraw_paste(body))
                        except Exception as exc: self._legacy_error(exc)
                        return
                    if path == "/api/ocsr":
                        status, payload = self._ocsr(body); self._json(status, payload); return
                    if path == "/api/ocsr/image":
                        legacy_status = legacy.ocsr_status()
                        raw = body.get("image_base64")
                        if not isinstance(raw, str) or not raw.strip(): raise ValueError("image_base64 is required")
                        if "," in raw[:80]: raw = raw.split(",", 1)[1]
                        try: image_bytes = base64.b64decode(raw, validate=True)
                        except Exception as exc: raise ValueError("image_base64 is not valid base64") from exc
                        if not image_bytes or len(image_bytes) > 6_000_000: raise ValueError("image must be between 1 byte and 6 MB")
                        if legacy_status.get("molscribe"):
                            result = legacy.ocsr_recognize(image_bytes)
                            self._json(200, {"ok": True, "provider": legacy_status.get("provider") or "molscribe", "provider_info": legacy_status,
                                             "result": result, "capabilities": {"single_molecule": True, "whole_reaction": False,
                                             "note": "当前 provider 的返回契约以单分子候选为主；整条反应请在预览后逐侧选择，不自动推断角色。"}}); return
                        # Stage 2: in-process MolParser single-molecule OCSR (no local HTTP
                        # microservice, no placeholder SMILES).  Weight/import/inference
                        # failures surface as 503 MODEL_UNAVAILABLE.
                        try:
                            from chemex.tools import vision_molparser as vision
                        except Exception as exc:
                            self._json(503, {"error": f"MolParser OCSR provider unavailable; no stub structure was returned: {type(exc).__name__}: {exc}",
                                             "code": "MODEL_UNAVAILABLE", "provider": {"molscribe": False, "molparser": {"available": False}}}); return
                        status = vision.provider_status()
                        try:
                            result = vision.recognize_molecule(image_bytes)
                        except vision.VisionUnavailable as exc:
                            self._json(503, {"error": str(exc), "code": "MODEL_UNAVAILABLE", "detail": exc.detail,
                                             "provider": {"molscribe": False, "molparser": status}}); return
                        self._json(200, {"ok": True, "provider": "molparser", "provider_info": status,
                                         "result": result, "capabilities": result.get("capabilities") or {"single_molecule": True, "whole_reaction": False,
                                         "note": "MolParser 进程内单分子 OCSR；Markush/E-SMILES 会原样返回，需人工确认后才能采用。"}}); return
                    if path == "/api/structure/preview":
                        rid = str(body.get("reaction_id") or "")
                        if v23_root is not None:
                            d = v23_adapter.build_v23_reaction_detail(v23_root, rid)
                            if d is None: self._json(404, {"error": "reaction not found"}); return
                            merged, st, changed = review._apply_changes(d["payload"], {"reaction_smiles": body.get("reaction_smiles")})
                            svg_url = v23_adapter._render_svg_b64(v23_root, st)
                            self._json(200, {"ok": True, "structure": st, "structure_changed": changed, "flags": merged.get("flags", []), "preview": svg_url, "reaction_id": rid}); return
                        if active:
                            p = adapter.detail(root,rid)["payload"]
                            merged,st,changed=review._apply_changes(p,{"reaction_smiles":body["reaction_smiles"]})
                            self._json(200,dict(ok=True,structure=st,structure_changed=changed,flags=merged.get("flags",[]),
                                                preview=adapter.svg_url(st),reaction_id=rid));return
                        try: result = review.preview_structure_patch(data_dir, rid, body.get("reaction_smiles"))
                        except KeyError: self._json(404, {"error": "reaction not found"}); return
                        svg = result.pop("preview_svg", None)
                        result["preview"] = ("data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")) if svg else None
                        self._json(200, result); return
                    if path == "/api/reaction-structure":
                        rid = str(body.get("reaction_id") or "")
                        pid = self._paper_from_body(body)
                        if collab_state.enabled:
                            collab_state.check_write_allowed(pid, authed_reviewer)
                        reviewer = authed_reviewer if collab_state.enabled else str(body.get("reviewer") or getpass.getuser() or "local-human")
                        if v23_root is not None:
                            with v23_lock:
                                result = v23_adapter.apply_v23_structure(v23_root, dict(body, reviewer=reviewer))
                                fresh = v23_adapter.build_v23_reaction_detail(v23_root, rid)
                            result["reaction"] = fresh
                            result["preview_failed"] = bool(fresh is not None and fresh.get("structure_status") in {"valid", "needs_review", "partial"} and not fresh.get("structure_image"))
                            self._json(200, result); return
                        result = review.apply_structure_patch(data_dir, rid, int(body.get("expected_revision")),
                            body.get("reaction_smiles"), reviewer=reviewer, request_id=str(body.get("request_id") or uuid.uuid4().hex),
                            vault_dir=vault_dir)
                        fresh = self._reaction_json(rid)
                        result["ok"] = True; result["reaction"] = fresh
                        status_after = ((fresh or {}).get("payload") or {}).get("structure", {}).get("structure_status")
                        result["preview_failed"] = bool(fresh is not None and status_after in {"valid", "needs_review", "partial"} and not fresh.get("structure_image"))
                        self._json(200, result); return
                    rid = str(body.get("reaction_id") or ""); decision = str(body.get("decision") or "")
                    pid = self._paper_from_body(body)
                    if collab_state.enabled:
                        collab_state.check_write_allowed(pid, authed_reviewer)
                    changes = body.get("changes") if isinstance(body.get("changes"), dict) else {}
                    reviewer = authed_reviewer if collab_state.enabled else str(body.get("reviewer") or getpass.getuser() or "local-human")
                    if decision == "reject" and not str(changes.get("notes") or "").strip(): self._json(400, {"error": "rejection reason is required in changes.notes"}); return
                    if v23_root is not None:
                        with v23_lock:
                            result = v23_adapter.apply_v23_patch(v23_root, dict(body, reviewer=reviewer))
                        self._json(200, result); return
                    result = review.apply_review_patch(data_dir, rid, int(body.get("expected_revision")), decision, changes=changes, reviewer=reviewer,
                        trusted=(decision == "confirm"), source="loopback-editor", request_id=str(body.get("request_id") or uuid.uuid4().hex), vault_dir=vault_dir)
                    self._json(200, result); return
                self._json(404, {"error": "not found"})
            except collab.ClaimConflict as exc: self._json(409, {"error": str(exc), "paper_id": exc.paper_id, "owner": exc.owner, "expires_at": exc.expires_at})
            except PermissionError as exc: self._json(403, {"error":str(exc)})
            except v23.V23StoreError as exc: self._json(exc.status, {"error":str(exc)})
            except review.ReviewConflict as exc: self._json(409, {"error": str(exc)})
            except (KeyError, ValueError, TypeError, json.JSONDecodeError) as exc: self._json(400, {"error": f"{type(exc).__name__}: {exc}"})
            except Exception as exc: self._json(500, {"error": f"{type(exc).__name__}: {exc}"})
    server = ReviewHTTPServer((bind_host, int(port)), Handler); actual_port = int(server.server_address[1])
    url_host = f"[{bind_host}]" if ":" in bind_host else ("127.0.0.1" if bind_host == "0.0.0.0" else bind_host)
    info = {"url": f"http://{url_host}:{actual_port}/", "port": actual_port, "host": bind_host,
            "auth": "collab-token" if collab_state.enabled else "loopback-only",
            "data_dir": str(data_dir), "vault_dir": str(vault_dir), "legacy_dir": str(legacy_dir)}
    return server, info
def _existing(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=0.4) as _probe: pass
    except OSError: return False
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{int(port)}/health", timeout=2) as response:
            health = json.load(response)
    except (OSError, ValueError):
        return False
    if health.get("service") != "chemex-editor":
        return False
    if health.get("version") != "P6-C":
        raise RuntimeError(f"Older ChemEx service on {port}. Close the old ChemEx editor and relaunch start_review.bat.")
    return True
def serve_editor(data_dir: str | Path, vault_dir: str | Path | None = None, *, rxn: str | None = None,
                 port: int = 8765, open_browser: bool = True, legacy_dir: str | Path | None = None,
                 snapshot=None, catalog=None, windows=None, host_root=None, v23_store=None) -> int:
    # Single workbench: default to the unified review library and mount the v2.3 gold store when present.
    if "CHEMEX_P6C_STATE_DIR" not in os.environ:
        unified = paths.ROOT / "data" / "unified_reactions"
        if (unified / "skills").is_dir():
            os.environ["CHEMEX_P6C_STATE_DIR"] = str(unified)
    if v23_store is None:
        default_v23 = paths.ROOT / ".cache" / "chemex" / "v23_review"
        if (default_v23 / "v23_records_373.json").is_file():
            v23_store = default_v23
    url = f"http://127.0.0.1:{int(port)}/"; query = "?review=1" + (f"&rxn={quote(rxn)}" if rxn else "")
    if int(port) and _existing(port):
        if open_browser: webbrowser.open(url + query)
        return 0  # duplicate launch (e.g. logon autostart while already serving): silently keep the first process
    server, info = make_server(
        data_dir, vault_dir, port=port, legacy_dir=legacy_dir,
        snapshot=snapshot, catalog=catalog, windows=windows, host_root=host_root, v23_dir=v23_store,
    )
    url = info["url"]
    print(f"ChemEx 审核工作台: {url}{query}", flush=True)
    if snapshot:
        print(f"草稿快照预览: {url}snapshot (104 篇 / 70 篇草稿只读挂载)", flush=True)
    print(f"Ketcher 共享资产: {info['legacy_dir']} · 仅回环 127.0.0.1 · 无口令（本机信任边界）", flush=True)
    if open_browser: webbrowser.open(url + query)
    try: server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt: print("ChemEx review workbench stopped.")
    finally: server.server_close()
    return 0
