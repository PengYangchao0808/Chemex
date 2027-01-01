from __future__ import annotations
from typing import Any, Mapping, Sequence
from chemex.state.db import (
    SkillError,
    TERMINAL_STATUSES,
    _utc_now,
)


# ---- audit ----
def _handle_audit(conn, meta, payload, task, units, state_dir, ws) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    now = _utc_now()
    findings_raw = payload.get("findings") or []
    dispatch_raw = payload.get("dispatch") or []
    if not isinstance(findings_raw, list):
        raise SkillError("INVALID_PAYLOAD", "audit findings must be a list")
    if not isinstance(dispatch_raw, list):
        raise SkillError("INVALID_PAYLOAD", "audit dispatch must be a list")
    findings: list[dict[str, Any]] = []
    for i, f in enumerate(findings_raw):
        if not isinstance(f, Mapping):
            raise SkillError("INVALID_PAYLOAD", f"findings[{i}] must be an object")
        item = dict(f)
        item.setdefault("kind", "ok")
        findings.append(item)
    dispatch: list[dict[str, Any]] = []
    known = {a for u in units for a in (u.get("aliases") or [])} | {u.get("label") for u in units if u.get("label")}
    for i, d in enumerate(dispatch_raw):
        if not isinstance(d, Mapping):
            raise SkillError("INVALID_PAYLOAD", f"dispatch[{i}] must be an object")
        action = str(d.get("action") or "none").strip().lower()
        if "confirm" in action or action in {"approve", "freeze", "human_confirm"}:
            raise SkillError("HUMAN_CONFIRMATION_FORBIDDEN", "audit dispatch cannot confirm human review; human confirmation happens only in the loopback workbench")
        item = dict(d); item["action"] = action
        dispatch.append(item)
        if item.get("label") and str(item["label"]) not in known:
            warnings.append(f"AUDIT_DISPATCH_UNKNOWN_LABEL:{item['label']}")
    non_terminal = [u.get("label") for u in units if u.get("status") not in TERMINAL_STATUSES]
    if non_terminal:
        warnings.append("AUDIT_WITH_NON_TERMINAL_UNITS:" + ",".join(str(x) for x in non_terminal))
    meta["audit"] = {"committed": True, "task_id": task.get("task_id"), "committed_at": now,
                     "schema": "chemex.p5-audit.v1", "findings": findings, "dispatch": dispatch,
                     "notes": payload.get("notes") or payload.get("summary") or "",
                     "findings_count": len(findings), "dispatch_count": len(dispatch),
                     "non_terminal_units_at_audit": non_terminal, "warnings": warnings}
    result = {"findings": len(findings), "dispatch": len(dispatch), "warnings": warnings, "audit_status": "committed"}
    return result, warnings


import hashlib, json, re, sqlite3, uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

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


def connect(db, write=False, *, check_same_thread=True):
    conn = sqlite3.connect(db.resolve().as_uri() + ("?mode=rw" if write else "?mode=ro"), uri=True,
                          check_same_thread=check_same_thread)
    if not write:
        try:
            conn.execute("PRAGMA schema_version").fetchone()
        except sqlite3.OperationalError as exc:
            conn.close()
            if not check_same_thread or getattr(exc, "sqlite_errorname", "") != "SQLITE_IOERR_SHMOPEN":
                raise
            conn = _frozen_preview(db)
    conn.row_factory = sqlite3.Row
    return conn


def _frozen_preview(db):
    """Only for one-shot frozen previews when a mounted WAL cannot open shared memory."""
    def stamp():
        for suffix in ("-wal", "-journal"):
            sidecar = Path(str(db) + suffix)
            if sidecar.exists() and sidecar.stat().st_size:
                raise sqlite3.OperationalError("Cannot preview an uncheckpointed ledger")
        info = db.stat()
        return info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    before = stamp()
    preview = sqlite3.connect(":memory:")
    try:
        with closing(sqlite3.connect(db.resolve().as_uri()+"?mode=ro&immutable=1",uri=True)) as src:
            src.backup(preview)
        if stamp() != before or preview.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise sqlite3.OperationalError("Unstable ledger preview")
        meta = metadata(preview, db.parent.name)
        if unlocked(meta) or (meta.get("p6_gate") or {}).get("m4_frozen") is not True:
            raise sqlite3.OperationalError("Only frozen ledgers support snapshot preview")
        preview.execute("PRAGMA query_only=ON")
        return preview
    except Exception:
        preview.close()
        raise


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


def append_verdict(db, u, rv, body, action, reviewer, data, diagnostics, changes, staging):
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
