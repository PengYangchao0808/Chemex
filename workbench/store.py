from __future__ import annotations
import json, sqlite3
from pathlib import Path
from typing import Any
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
