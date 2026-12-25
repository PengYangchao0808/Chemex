"""Lightweight observability ledger (``run_metrics`` table, Stage 3).

Records zero-cost process metrics in an isolated SQLite DB while reserving
nullable token/cost columns (``input_tokens``, ``cached_input_tokens``,
``output_tokens``, ``cost_usd``) for future DSH / billing API integration.
Never writes into the production database tree.
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from chemex.paths import prod_db

RUN_METRICS_SCHEMA = """
CREATE TABLE IF NOT EXISTS run_metrics (
    metric_id INTEGER PRIMARY KEY AUTOINCREMENT,
    paper_id TEXT NOT NULL,
    representation_mode TEXT,
    llm_turns INTEGER NOT NULL DEFAULT 0,
    tool_calls INTEGER NOT NULL DEFAULT 0,
    visual_repair_rounds INTEGER NOT NULL DEFAULT 0,
    wall_clock_sec REAL NOT NULL DEFAULT 0.0,
    input_tokens INTEGER,
    cached_input_tokens INTEGER,
    output_tokens INTEGER,
    cost_usd REAL,
    notes TEXT,
    created_at TEXT NOT NULL
);
"""


def _guard_isolated(db_path: Path) -> Path:
    resolved = db_path.resolve()
    prod_parent = prod_db().parent.resolve()
    try:
        resolved.relative_to(prod_parent)
        raise ValueError(f"Refusing to write run_metrics into production tree: {resolved}")
    except ValueError as exc:
        if "Refusing" in str(exc):
            raise
    return resolved


def ensure_run_metrics_table(db_path: str | Path) -> Path:
    """Ensure the ``run_metrics`` table exists in an isolated SQLite database."""
    target = _guard_isolated(Path(db_path))
    target.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(target), timeout=30)) as conn:
        conn.executescript(RUN_METRICS_SCHEMA)
        conn.commit()
    return target


def record_run_metric(
    db_path: str | Path,
    *,
    paper_id: str,
    representation_mode: str | None = None,
    llm_turns: int = 0,
    tool_calls: int = 0,
    visual_repair_rounds: int = 0,
    wall_clock_sec: float = 0.0,
    input_tokens: int | None = None,
    cached_input_tokens: int | None = None,
    output_tokens: int | None = None,
    cost_usd: float | None = None,
    notes: str | None = None,
) -> int:
    """Insert one run metric row and return its ``metric_id``."""
    target = ensure_run_metrics_table(db_path)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with closing(sqlite3.connect(str(target), timeout=30)) as conn:
        cur = conn.execute(
            """
            INSERT INTO run_metrics (
                paper_id, representation_mode, llm_turns, tool_calls,
                visual_repair_rounds, wall_clock_sec,
                input_tokens, cached_input_tokens, output_tokens, cost_usd,
                notes, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(paper_id),
                representation_mode,
                int(llm_turns),
                int(tool_calls),
                int(visual_repair_rounds),
                float(wall_clock_sec),
                input_tokens,
                cached_input_tokens,
                output_tokens,
                cost_usd,
                notes,
                now,
            ),
        )
        conn.commit()
        return int(cur.lastrowid)


def list_run_metrics(db_path: str | Path, *, paper_id: str | None = None) -> list[dict[str, Any]]:
    """Query recorded run metrics ordered by ``metric_id``."""
    target = _guard_isolated(Path(db_path))
    if not target.is_file():
        return []
    with closing(sqlite3.connect(str(target), timeout=30)) as conn:
        conn.row_factory = sqlite3.Row
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='run_metrics'").fetchone():
            return []
        if paper_id is not None:
            rows = conn.execute(
                "SELECT * FROM run_metrics WHERE paper_id=? ORDER BY metric_id", (str(paper_id),)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM run_metrics ORDER BY metric_id").fetchall()
        return [dict(r) for r in rows]
