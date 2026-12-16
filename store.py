from __future__ import annotations
import json, sqlite3
from pathlib import Path
from typing import Any
from .util import now_iso
SCHEMA_VERSION = 1
DB_NAME = "chemex.sqlite3"
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS documents (doc_id TEXT PRIMARY KEY, paper_id TEXT NOT NULL, doi TEXT, title TEXT,
  doc_type TEXT NOT NULL CHECK (doc_type IN ('main','si')), source_path TEXT NOT NULL, document_sha256 TEXT NOT NULL,
  parse_key TEXT, parse_status TEXT NOT NULL DEFAULT 'pending', parser_version TEXT, error TEXT, parsed_at TEXT, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_documents_paper ON documents(paper_id);
CREATE TABLE IF NOT EXISTS series (series_id TEXT PRIMARY KEY, paper_id TEXT NOT NULL, doc_id TEXT REFERENCES documents(doc_id),
  substrate_general TEXT, general_conditions_json TEXT CHECK (general_conditions_json IS NULL OR json_valid(general_conditions_json)),
  general_procedure_text TEXT, source_locator TEXT, inheritance_json TEXT CHECK (inheritance_json IS NULL OR json_valid(inheritance_json)),
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reactions (reaction_id TEXT PRIMARY KEY, paper_id TEXT NOT NULL, series_id TEXT REFERENCES series(series_id),
  doc_id TEXT REFERENCES documents(doc_id), machine_payload TEXT NOT NULL CHECK (json_valid(machine_payload)),
  reviewed_payload TEXT CHECK (reviewed_payload IS NULL OR json_valid(reviewed_payload)),
  review_status TEXT NOT NULL DEFAULT 'draft' CHECK (review_status IN ('draft','needs_review','needs_fix','rejected','human_confirmed')),
  revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0),
  outcome TEXT NOT NULL DEFAULT 'not_reported' CHECK (outcome IN ('product','zero_yield','no_reaction','trace','below_limit','decomposition','not_reported')),
  yield_value REAL, flags TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(flags)), structure_hash TEXT, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_reactions_paper ON reactions(paper_id);
CREATE INDEX IF NOT EXISTS idx_reactions_series ON reactions(series_id);
CREATE TABLE IF NOT EXISTS evidence (evidence_id INTEGER PRIMARY KEY AUTOINCREMENT, reaction_id TEXT NOT NULL REFERENCES reactions(reaction_id),
  doc_id TEXT NOT NULL REFERENCES documents(doc_id), physical_page INTEGER, bbox TEXT CHECK (bbox IS NULL OR json_valid(bbox)),
  evidence_type TEXT NOT NULL, source_text TEXT NOT NULL, crop_path TEXT, field_path TEXT NOT NULL DEFAULT '', quote_hash TEXT NOT NULL,
  created_at TEXT NOT NULL, UNIQUE (reaction_id, doc_id, physical_page, quote_hash, evidence_type, field_path));
CREATE INDEX IF NOT EXISTS idx_evidence_reaction ON evidence(reaction_id);
CREATE TABLE IF NOT EXISTS reviews (review_id INTEGER PRIMARY KEY AUTOINCREMENT, reaction_id TEXT NOT NULL REFERENCES reactions(reaction_id),
  base_revision INTEGER NOT NULL, revision INTEGER NOT NULL, decision TEXT NOT NULL CHECK (decision IN ('confirm','needs_fix','reject','draft_edit','reextract')),
  changes TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(changes)), reviewer TEXT NOT NULL, reviewed_at TEXT NOT NULL, source TEXT NOT NULL,
  request_id TEXT NOT NULL UNIQUE);
CREATE INDEX IF NOT EXISTS idx_reviews_reaction ON reviews(reaction_id);
DROP VIEW IF EXISTS v_reactions_v1;
CREATE VIEW v_reactions_v1 AS
SELECT r.reaction_id, r.paper_id, r.series_id, r.review_status, r.revision, r.outcome, r.yield_value,
  json_extract(active.payload,'$.yield_raw') AS yield_raw, json_extract(active.payload,'$.yield_type') AS yield_type,
  json_extract(active.payload,'$.yield_scope') AS yield_scope, r.flags, active.payload AS payload,
  (SELECT COUNT(*) FROM evidence e WHERE e.reaction_id=r.reaction_id) AS evidence_count, r.updated_at
FROM reactions r JOIN (SELECT reaction_id, COALESCE(reviewed_payload,machine_payload) AS payload FROM reactions) active
  ON active.reaction_id=r.reaction_id;
PRAGMA user_version = 1;
"""
def backup_database(db_file: str | Path, data_dir: str | Path) -> Path:
    """Consistent SQLite Backup-API snapshot, never a raw copy of a live DB file."""
    db_file = Path(db_file).resolve(); backup_dir = Path(data_dir).resolve() / "backups"; backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = now_iso().replace(":", "").replace("-", ""); dest = backup_dir / f"{db_file.stem}-{stamp}.sqlite3"; counter = 1
    while dest.exists(): dest = backup_dir / f"{db_file.stem}-{stamp}-{counter}.sqlite3"; counter += 1
    source = sqlite3.connect(str(db_file)); target = sqlite3.connect(str(dest))
    try: source.backup(target); target.commit()
    finally: target.close(); source.close()
    return dest
def connect(data_dir: str | Path) -> sqlite3.Connection:
    data_dir = Path(data_dir).resolve(); data_dir.mkdir(parents=True, exist_ok=True); path = data_dir / DB_NAME
    existed = path.exists() and path.stat().st_size > 0; version = 0; has_tables = False
    if existed:
        probe = sqlite3.connect(str(path))
        try:
            version = int(probe.execute("PRAGMA user_version").fetchone()[0])
            has_tables = probe.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' LIMIT 1").fetchone() is not None
        finally: probe.close()
        if version > SCHEMA_VERSION: raise RuntimeError(f"database schema {version} is newer than ChemEx supports ({SCHEMA_VERSION})")
        if has_tables and version < SCHEMA_VERSION: backup_database(path, data_dir)
    conn = sqlite3.connect(str(path), timeout=30.0); conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL"); conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON"); conn.execute("PRAGMA busy_timeout=30000")
    if not existed or not has_tables or version < SCHEMA_VERSION:
        conn.executescript(SCHEMA_SQL)
        conn.execute("INSERT OR REPLACE INTO schema_meta(key,value) VALUES('schema_version',?)", (str(SCHEMA_VERSION),)); conn.commit()
    return conn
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
