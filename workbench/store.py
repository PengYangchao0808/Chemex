from __future__ import annotations
import json, shutil, sqlite3, tempfile
from contextlib import closing
from pathlib import Path
from typing import Any
from chemex.engine import eligibility
from chemex.tools.util import now_iso
from chemex.tools.database import DB_NAME, SCHEMA_SQL, SCHEMA_VERSION, connect, backup_database
def _decode_reaction(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row); d["machine_payload"] = json.loads(d["machine_payload"])
    d["reviewed_payload"] = json.loads(d["reviewed_payload"]) if d.get("reviewed_payload") else None
    d["flags"] = json.loads(d["flags"] or "[]"); return d
def get_reaction(conn: sqlite3.Connection, reaction_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM reactions WHERE reaction_id=?", (reaction_id,)).fetchone()
    return _decode_reaction(row) if row is not None else None
def active_payload(row: dict[str, Any]) -> dict[str, Any]: return row.get("reviewed_payload") or row["machine_payload"]
def list_reactions(conn: sqlite3.Connection, paper_id: str | None = None) -> list[dict[str, Any]]:
    if paper_id: rows = conn.execute("SELECT * FROM reactions WHERE paper_id=? ORDER BY reaction_id", (paper_id,)).fetchall()
    else: rows = conn.execute("SELECT * FROM reactions ORDER BY paper_id, reaction_id").fetchall()
    return [_decode_reaction(row) for row in rows]
def get_evidence(conn: sqlite3.Connection, reaction_id: str) -> list[dict[str, Any]]:
    out = []
    for row in conn.execute("SELECT * FROM evidence WHERE reaction_id=? ORDER BY evidence_id", (reaction_id,)).fetchall():
        item = dict(row)
        if item.get("bbox"): item["bbox"] = json.loads(item["bbox"])
        out.append(item)
    return out
def get_documents(conn: sqlite3.Connection, paper_id: str | None = None) -> list[dict[str, Any]]:
    if paper_id: rows = conn.execute("SELECT * FROM documents WHERE paper_id=? ORDER BY doc_type DESC, doc_id", (paper_id,)).fetchall()
    else: rows = conn.execute("SELECT * FROM documents ORDER BY paper_id, doc_id").fetchall()
    return [dict(row) for row in rows]
def ensure_series(conn: sqlite3.Connection, series_id: str, paper_id: str, doc_id: str | None,
                  series: dict[str, Any] | None, timestamp: str) -> None:
    s = series or {}; conditions = s.get("general_conditions")
    conn.execute("""INSERT INTO series(series_id,paper_id,doc_id,substrate_general,general_conditions_json,general_procedure_text,
                       source_locator,inheritance_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(series_id) DO UPDATE SET substrate_general=excluded.substrate_general,
          general_conditions_json=excluded.general_conditions_json, general_procedure_text=excluded.general_procedure_text,
          source_locator=excluded.source_locator, inheritance_json=excluded.inheritance_json, updated_at=excluded.updated_at""",
        (series_id, paper_id, doc_id, s.get("substrate_general"),
         json.dumps(conditions, ensure_ascii=False, sort_keys=True) if conditions is not None else None,
         s.get("general_procedure_text"), s.get("source_locator"),
         json.dumps(s.get("inheritance") or [], ensure_ascii=False, sort_keys=True), timestamp, timestamp))


# ---------------------------------------------------------------------------
# Versioned read-only eligibility view (chemex-eligibility-view-v1)

ELIGIBILITY_VIEW_DIR = Path("data") / "reactions" / "eligibility_view"


def _readonly(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(str(path))
    con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only = ON")
    return con


def _has_object(con: sqlite3.Connection, kind: str, name: str) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type=? AND name=? LIMIT 1", (kind, name)).fetchone() is not None


def _eligibility_inputs(con: sqlite3.Connection) -> list[tuple[dict[str, Any], list[dict[str, Any]], Any, Any]]:
    """Read reactions, evidence, latest review and full reaction rows from one snapshot."""
    raw_rows: dict[str, dict[str, Any]] = {}
    if _has_object(con, "table", "reactions"):
        raw_rows = {str(row["reaction_id"]): dict(row) for row in con.execute("SELECT * FROM reactions") if "reaction_id" in row.keys()}
    if _has_object(con, "view", "v_reactions_v1"):
        recs = [dict(row) for row in con.execute("SELECT * FROM v_reactions_v1 ORDER BY reaction_id")]
    else:
        recs = [dict(row) for row in con.execute("""SELECT reaction_id,paper_id,series_id,review_status,revision,outcome,yield_value,flags,
            COALESCE(reviewed_payload,machine_payload) AS payload,updated_at FROM reactions ORDER BY reaction_id""")]
        for rec in recs:
            try:
                payload = json.loads(rec.get("payload") or "{}")
            except Exception:
                payload = {}
            for key in ("yield_raw", "yield_type", "yield_scope"):
                rec.setdefault(key, payload.get(key) if isinstance(payload, dict) else None)
    evidence_by: dict[str, list[dict[str, Any]]] = {}
    if _has_object(con, "table", "evidence"):
        columns = {str(row[1]).lower() for row in con.execute("PRAGMA table_info(evidence)")}
        if "reaction_id" in columns:
            order = "evidence_id" if "evidence_id" in columns else "rowid"
            for row in con.execute("SELECT * FROM evidence ORDER BY reaction_id, " + order):
                item = dict(row)
                evidence_by.setdefault(str(item.get("reaction_id")), []).append(item)
    latest: dict[str, Any] = {}
    if _has_object(con, "table", "reviews"):
        columns = {str(row[1]).lower() for row in con.execute("PRAGMA table_info(reviews)")}
        if "reaction_id" in columns:
            order = "review_id" if "review_id" in columns else "rowid"
            for row in con.execute("SELECT * FROM reviews ORDER BY " + order):
                item = dict(row)
                latest[str(item.get("reaction_id"))] = item
    return [(rec, evidence_by.get(str(rec.get("reaction_id")), []), latest.get(str(rec.get("reaction_id"))),
             raw_rows.get(str(rec.get("reaction_id")))) for rec in recs]


def export_eligibility_view(db_path: str | Path, target: str | Path | None = None, *, root: str | Path | None = None,
                            source_role: str = "production", generated_at: str | None = None) -> dict[str, Any]:
    """Atomically publish an immutable `chemex-eligibility-view-v1` directory.

    The source SQLite database is opened read-only and is never written.  The
    new directory holds `eligibility.jsonl` and `manifest.json`; an existing
    target is never overwritten.  `source_role` must be `production` or
    `rehearsal`; rehearsal records can never be human-confirmed/trusted.
    """
    if source_role not in ("production", "rehearsal"):
        raise ValueError("source_role must be 'production' or 'rehearsal'")
    root_path = Path(root).resolve() if root is not None else Path(__file__).resolve().parents[3]
    target = Path(target).resolve() if target is not None else root_path / ELIGIBILITY_VIEW_DIR
    if target.exists():
        raise FileExistsError("refusing to overwrite existing eligibility view: " + str(target))
    with closing(_readonly(db_path)) as con:
        con.execute("BEGIN")
        try:
            inputs = _eligibility_inputs(con)
        finally:
            con.rollback()
    records = [eligibility.eligibility_view_record(rec, evidence, latest_review=review, source_row=raw_row, source_role=source_role)
               for rec, evidence, review, raw_row in inputs]
    payload, manifest = eligibility.build_eligibility_view_package(
        records, source_role=source_role, generated_at=generated_at, generator="chemex",
        source={"kind": "chemex-sqlite", "role": source_role, "db_name": Path(db_path).name})
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="." + target.name + ".tmp-", dir=str(target.parent)))
    try:
        (tmp / eligibility.ELIGIBILITY_VIEW_FILE).write_bytes(payload)
        (tmp / eligibility.ELIGIBILITY_VIEW_MANIFEST).write_bytes(
            (json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"))
        if (tmp / eligibility.ELIGIBILITY_VIEW_FILE).read_bytes() != payload:
            raise RuntimeError("eligibility view read-back mismatch")
        if target.exists():
            raise FileExistsError("refusing to overwrite existing eligibility view: " + str(target))
        tmp.rename(target)
        return manifest
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
