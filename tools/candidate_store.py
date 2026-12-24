"""Persistent structure-candidate pool (ChemEx V2 Stage 2).

The candidate table is deliberately additive: it never alters ``reactions``,
``evidence`` or ``reviews``.  Schema creation is explicit/idempotent through
``ensure_candidate_schema`` (called by candidate writes), so read-only callers
of an un-migrated production database never change its bytes.  Workbench
candidate reads tolerate a missing table and return an empty list.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

CANDIDATE_SCHEMA_VERSION = "chemex.structure-candidates.v1"
CANDIDATE_STATUSES = ("candidate", "accepted", "rejected", "needs_review")

CANDIDATE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS structure_candidates (
  candidate_id TEXT PRIMARY KEY,
  reaction_id TEXT NOT NULL,
  paper_id TEXT,
  doc_id TEXT,
  page INTEGER,
  bbox_norm_json TEXT CHECK (bbox_norm_json IS NULL OR json_valid(bbox_norm_json)),
  bbox_points_json TEXT CHECK (bbox_points_json IS NULL OR json_valid(bbox_points_json)),
  crop_path TEXT,
  provider TEXT NOT NULL,
  model_version TEXT,
  input_sha256 TEXT,
  objects_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(objects_json)),
  reaction_smiles TEXT,
  mapping_json TEXT CHECK (mapping_json IS NULL OR json_valid(mapping_json)),
  hrms_status TEXT,
  confidence REAL,
  status TEXT NOT NULL DEFAULT 'candidate' CHECK (status IN ('candidate','accepted','rejected','needs_review')),
  warnings_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(warnings_json)),
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_structure_candidates_reaction ON structure_candidates(reaction_id);
CREATE INDEX IF NOT EXISTS idx_structure_candidates_paper ON structure_candidates(paper_id);
CREATE INDEX IF NOT EXISTS idx_structure_candidates_status ON structure_candidates(status);
"""

_JSON_FIELDS = {
    "bbox_norm_json": "bbox_norm",
    "bbox_points_json": "bbox_points",
    "objects_json": "objects",
    "mapping_json": "mapping",
    "warnings_json": "warnings",
}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _table_exists(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='structure_candidates'").fetchone() is not None


def ensure_candidate_schema(conn: sqlite3.Connection) -> bool:
    """Idempotently create only ``structure_candidates`` + indexes.

    Returns True when the table was newly created.  Existing reactions/reviews/
    evidence tables are never touched.  Callers that write candidates call this
    explicitly; read-only endpoints do not (so production bytes stay stable).
    """
    existed = _table_exists(conn)
    if not existed:
        conn.executescript(CANDIDATE_SCHEMA_SQL)
        conn.commit()
    return not existed


def migrate_database(db_path: str | Path) -> bool:
    """Idempotently add the candidate table to one SQLite file (dedicated entry point)."""
    path = Path(db_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    try:
        return ensure_candidate_schema(conn)
    finally:
        conn.close()


def make_candidate_id(
    reaction_id: str,
    *,
    doc_id: str | None = None,
    page: int | None = None,
    bbox_points: Any = None,
    input_sha256: str | None = None,
    provider: str = "molparser",
    model_version: str | None = None,
    objects: Any = None,
    reaction_smiles: str | None = None,
) -> str:
    """Stable content-addressed candidate id for a rerun of the same model/object."""
    seed = {"reaction_id": reaction_id, "doc_id": doc_id, "page": page, "bbox_points": bbox_points,
            "input_sha256": input_sha256, "provider": provider, "model_version": model_version,
            "objects": objects or [], "reaction_smiles": reaction_smiles}
    digest = hashlib.sha256(_canonical(seed).encode("utf-8")).hexdigest()
    return "CAND-" + digest[:16]


def _json_value(value: Any, default: Any) -> str:
    if value is None:
        value = default
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except Exception:
            parsed = value
        return _canonical(parsed)
    return _canonical(value)


def insert_candidate(conn: sqlite3.Connection, record: dict[str, Any], *, commit: bool = True) -> str:
    """Insert/update one candidate (idempotent on ``candidate_id``).

    Required: ``reaction_id`` and ``provider``.  JSON-shaped inputs may be given
    as Python objects (``bbox_norm``, ``bbox_points``, ``objects``, ``mapping``,
    ``warnings``) or under the SQL column names (``bbox_norm_json``, ...).
    """
    if not record.get("reaction_id"):
        raise ValueError("reaction_id is required")
    if not record.get("provider"):
        raise ValueError("provider is required")
    ensure_candidate_schema(conn)
    src = dict(record)
    for col, key in _JSON_FIELDS.items():
        default = [] if key in {"objects_json", "warnings_json"} else None
        src[col] = _json_value(src[col] if col in src else src.get(key), default)
    # Normalise status; unknown values are refused rather than silently written.
    status = str(src.get("status") or "candidate")
    if status not in CANDIDATE_STATUSES:
        raise ValueError(f"invalid candidate status: {status}")
    src["status"] = status
    src.setdefault("created_at", _now())
    if not src.get("candidate_id"):
        src["candidate_id"] = make_candidate_id(
            str(src["reaction_id"]), doc_id=src.get("doc_id"), page=src.get("page"),
            bbox_points=json.loads(src["bbox_points_json"]) if src.get("bbox_points_json") else None,
            input_sha256=src.get("input_sha256"), provider=str(src["provider"]),
            model_version=src.get("model_version"), objects=json.loads(src["objects_json"]),
            reaction_smiles=src.get("reaction_smiles"),
        )
    confidence = src.get("confidence")
    if confidence is not None:
        confidence = float(confidence)
    page = src.get("page")
    if page is not None:
        page = int(page)
    cols = ["candidate_id", "reaction_id", "paper_id", "doc_id", "page", "bbox_norm_json", "bbox_points_json",
            "crop_path", "provider", "model_version", "input_sha256", "objects_json", "reaction_smiles",
            "mapping_json", "hrms_status", "confidence", "status", "warnings_json", "created_at"]
    values = [src.get(c) for c in cols]
    values[cols.index("page")] = page
    values[cols.index("confidence")] = confidence
    conn.execute(
        "INSERT INTO structure_candidates(" + ",".join(cols) + ") VALUES(" + ",".join("?" for _ in cols) + ") "
        "ON CONFLICT(candidate_id) DO UPDATE SET paper_id=excluded.paper_id, doc_id=excluded.doc_id, "
        "page=excluded.page, bbox_norm_json=excluded.bbox_norm_json, bbox_points_json=excluded.bbox_points_json, "
        "crop_path=excluded.crop_path, provider=excluded.provider, model_version=excluded.model_version, "
        "input_sha256=excluded.input_sha256, objects_json=excluded.objects_json, reaction_smiles=excluded.reaction_smiles, "
        "mapping_json=excluded.mapping_json, hrms_status=excluded.hrms_status, confidence=excluded.confidence, "
        "status=excluded.status, warnings_json=excluded.warnings_json",
        values,
    )
    if commit:
        conn.commit()
    return str(src["candidate_id"])


def _row_to_candidate(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    for col, key in _JSON_FIELDS.items():
        raw = out.pop(col, None)
        try:
            out[key] = json.loads(raw) if raw is not None else ([] if col in {"objects_json", "warnings_json"} else None)
        except Exception:
            out[key] = raw
    out["provider"] = out.get("provider") or "unknown"
    return out


def list_candidates(conn: sqlite3.Connection, reaction_id: str | None = None) -> list[dict[str, Any]]:
    """Read candidates read-only; a missing table is treated as an empty list."""
    if not _table_exists(conn):
        return []
    if reaction_id is None:
        rows = conn.execute("SELECT * FROM structure_candidates ORDER BY reaction_id, candidate_id").fetchall()
    else:
        rows = conn.execute("SELECT * FROM structure_candidates WHERE reaction_id=? ORDER BY confidence DESC, candidate_id", (reaction_id,)).fetchall()
    return [_row_to_candidate(r) for r in rows]


def candidate_summary(conn: sqlite3.Connection, reaction_id: str | None = None) -> dict[str, Any]:
    """Small aggregate used by reports and workbench responses."""
    if not _table_exists(conn):
        return {"table": "structure_candidates", "migrated": False, "count": 0}
    where, args = ("", ()) if reaction_id is None else (" WHERE reaction_id=?", (reaction_id,))
    rows = conn.execute("SELECT status, hrms_status, COUNT(*) AS n FROM structure_candidates" + where + " GROUP BY status, hrms_status", args).fetchall()
    return {"table": "structure_candidates", "migrated": True, "count": sum(int(r[2]) for r in rows),
            "by_status": {str(r[0]): int(r[2]) for r in rows if r[0] is not None},
            "rows": [{"status": r[0], "hrms_status": r[1], "count": int(r[2])} for r in rows]}


def review_candidate(conn: sqlite3.Connection, candidate_id: str, *, status: str, note: str | None = None) -> bool:
    """Change only a candidate row's status (never reactions/reviews).  Returns False if absent."""
    if status not in CANDIDATE_STATUSES:
        raise ValueError(f"invalid candidate status: {status}")
    if not _table_exists(conn):
        return False
    row = conn.execute("SELECT warnings_json FROM structure_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
    if row is None:
        return False
    warnings = []
    try:
        warnings = json.loads(row[0] or "[]")
    except Exception:
        pass
    if note:
        warnings.append({"kind": "review_note", "note": str(note)})
    conn.execute("UPDATE structure_candidates SET status=?, warnings_json=? WHERE candidate_id=?", (status, _canonical(warnings), candidate_id))
    conn.commit()
    return True


def seed_from_objects(
    conn: sqlite3.Connection,
    *,
    reaction_id: str,
    objects: Iterable[dict[str, Any]],
    provider: str,
    model_version: str | None = None,
    paper_id: str | None = None,
    doc_id: str | None = None,
    page: int | None = None,
    bbox_norm: Any = None,
    bbox_points: Any = None,
    crop_path: str | None = None,
    input_sha256: str | None = None,
    reaction_smiles: str | None = None,
    mapping: Any = None,
    hrms_status: str | None = None,
    confidence: float | None = None,
    warnings: Any = None,
    status: str = "candidate",
) -> str:
    """Convenience builder used by scheme/vision/markush pipelines."""
    return insert_candidate(conn, {
        "reaction_id": reaction_id, "paper_id": paper_id, "doc_id": doc_id, "page": page,
        "bbox_norm": bbox_norm, "bbox_points": bbox_points, "crop_path": crop_path, "provider": provider,
        "model_version": model_version, "input_sha256": input_sha256, "objects": list(objects),
        "reaction_smiles": reaction_smiles, "mapping": mapping, "hrms_status": hrms_status,
        "confidence": confidence, "status": status, "warnings": warnings or [],
    })
