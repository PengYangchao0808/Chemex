from __future__ import annotations
import hashlib
import json
import os
import re
import shutil
import sqlite3
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from chemex.state import graph_types as p6_graph
from chemex import paths


SCHEMA = "chemex.skill-state.v1"
PAPER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{2,40}$")
MAX_REPAIR = 2
MAX_MACRO_ROUNDS = 3
DEFAULT_LIMITS = {"max_repair": MAX_REPAIR, "max_macro_rounds": MAX_MACRO_ROUNDS}
P6_ENGINE = "p6"
P6_SCHEMA = "chemex.p6-skill-state.v1"
P6_M4_FROZEN_REASON = "M4 human review is frozen until all P6 hard gates pass (coverage>=95%, structure accuracy>=90%, complete slot rate>=90%, blind false-pass<=5% with n>=20)"
TERMINAL_STATUSES = ("converged", "needs_review")
PASS_VERDICTS = {"MATCH", "PASS", "OK", "APPROVE", "APPROVED", "YES", "VERIFIED"}
FAIL_VERDICTS = {"MISMATCH", "FAIL", "REPAIR", "REJECT", "WRONG", "NO", "NEEDS_REPAIR", "CONFLICT"}
PAGE_DPI_ZOOM = 1.25  # 90 DPI at 72 pt/inch

SUBAGENTS = {
    "agent3_text_prior": "chemex-text-reader",
    "agent2_table_read": "chemex-table-reader",
    "agent2_structure_plan": "chemex-structure-reader",
    "agent2_visual_review": "chemex-visual-reviewer",
    "recrop": "chemex-crop-reviewer",
    "audit": "chemex-auditor",
    "agent1_graph_survey": "chemex-reaction-graph-reader",
}
EXPECTED_PAYLOAD = {
    "agent3_text_prior": "agent3_text_prior",
    "agent2_table_read": "agent2_table_read",
    "agent2_structure_plan": "agent2_structure_result",
    "agent2_visual_review": "agent2_visual_review",
    "recrop": "recrop_result",
    "audit": "audit",
    "agent1_graph_survey": "reaction_graph",
}
COMMIT_TO_TASK = {
    "agent3_text_prior": "agent3_text_prior",
    "agent2_table_read": "agent2_table_read",
    "agent2_structure_result": "agent2_structure_plan",
    "agent2_visual_review": "agent2_visual_review",
    "recrop_result": "recrop",
    "audit": "audit",
    "reaction_graph": "agent1_graph_survey",
}
COMMIT_KIND_ALIASES = {
    "agent3_text_prior": "agent3_text_prior",
    "text_prior": "agent3_text_prior",
    "agent1_text_prior": "agent3_text_prior",
    "agent2_table_read": "agent2_table_read",
    "table_read": "agent2_table_read",
    "agent2_structure_result": "agent2_structure_result",
    "structure_result": "agent2_structure_result",
    "agent2_visual_review": "agent2_visual_review",
    "visual_review": "agent2_visual_review",
    "recrop_result": "recrop_result",
    "recrop": "recrop_result",
    "audit": "audit",
    "agent1_audit": "audit",
    "final_audit": "audit",
    "reaction_graph": "reaction_graph",
    "scheme_graph": "reaction_graph",
    "agent1_reaction_graph": "reaction_graph",
    "reaction_graph_survey": "reaction_graph",
}
TASK_KINDS = tuple(SUBAGENTS)


class SkillError(Exception):
    """Structured, user-facing error; CLI prints one JSON object and exits 1."""

    def __init__(self, code: str, message: str, detail: Mapping[str, Any] | None = None):
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)
        self.detail = dict(detail or {})


# ---------------------------------------------------------------------------
# Small deterministic helpers
# ---------------------------------------------------------------------------
def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha_text(value: str) -> str:
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()


def _jloads(raw: Any, default: Any = None) -> Any:
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return default


def _jdumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _write_json_atomic(path: Path, value: Any, *, pretty: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2 if pretty else None) + "\n"
    tmp = path.with_name(path.name + f".{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def _norm_quote(text: Any) -> str:
    s = unicodedata.normalize("NFKC", str(text or ""))
    s = re.sub(r"[\s\u200b\u200c\u200d\ufeff\u00ad]+", "", s)
    return s.casefold()


def _slug(text: Any, limit: int = 48) -> str:
    s = re.sub(r"[^A-Za-z0-9_-]+", "-", str(text or "")).strip("-")
    return (s or "item")[:limit]


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _workspace_root(workspace: str | Path | None = None) -> Path:
    if workspace is not None:
        return Path(workspace).resolve()
    env = os.environ.get("CHEMEX_SKILL_WORKSPACE")
    return Path(env).resolve() if env else _repo_root().parent.parent


def _in_prod_tree(path: str | Path, workspace: Path) -> bool:
    resolved = Path(path).resolve()
    if resolved == paths.prod_db(workspace):
        return True
    return (resolved.is_relative_to((workspace / "data" / "reactions").resolve())
            and not resolved.is_relative_to(paths.state_root(workspace)))


def _state_root(workspace: Path, state_root: str | Path | None = None) -> Path:
    if state_root is not None:
        root = Path(state_root).resolve()
    else:
        env = os.environ.get("CHEMEX_SKILL_STATE_ROOT")
        root = Path(env).resolve() if env else paths.state_root(workspace)
    if _in_prod_tree(root, workspace):
        raise SkillError("PRODUCTION_DIR_FORBIDDEN", "skill state must not live under the production data/reactions tree",
                         {"state_root": str(root)})
    return root


def _validate_paper(paper: Any) -> str:
    if not isinstance(paper, str) or not PAPER_RE.match(paper.strip()):
        raise SkillError("INVALID_PAPER_ID", f"invalid paper id: {paper!r} (expected [A-Za-z0-9][A-Za-z0-9_-]{{2,40}})")
    return paper.strip()


def _paper_paths(paper: str, workspace: Path, state_root: str | Path | None = None) -> tuple[Path, Path]:
    if state_root is None and (paths.state_root(workspace) / paper / "state.sqlite3").is_file():
        state_root = paths.state_root(workspace)
    sroot = _state_root(workspace, state_root)
    pdir = sroot / paper
    if pdir.resolve().parent != sroot or (pdir / "state.sqlite3").resolve() == paths.prod_db(workspace):
        raise SkillError("PRODUCTION_DIR_FORBIDDEN", "Invalid paper state directory")
    return pdir, pdir / "state.sqlite3"


def _resolve_asset(raw: Any, workspace: Path, state_dir: Path | None = None, *, must_exist: bool = True) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    p = Path(raw).expanduser()
    cands: list[Path] = [p] if p.is_absolute() else [Path.cwd() / p, workspace / p]
    if state_dir is not None:
        cands.append(state_dir / p)
    for c in cands:
        try:
            rc = c.resolve()
        except OSError:
            continue
        if rc.is_file():
            if _in_prod_tree(rc, workspace):
                raise SkillError("PRODUCTION_DIR_FORBIDDEN", f"refusing asset under production tree: {rc}",
                                 {"asset": str(rc)})
            return str(rc)
    if must_exist:
        return None
    return None


# ---------------------------------------------------------------------------
# Tool wrappers (deterministic chemex.tool_cli / RDKit / HRMS; never HTTP)
# ---------------------------------------------------------------------------
def _verify_chem(smiles: Any, abbrev_specs: Sequence[str] | None = None, reactants: Any = None) -> dict[str, Any]:
    from chemex.tools import tool_cli
    try:
        return tool_cli._verify_one(smiles, list(abbrev_specs or []), reactants)
    except tool_cli.CliError as exc:
        raise SkillError(exc.code or "INVALID_SMILES", str(exc), dict(exc.extra or {})) from exc


def _check_hrms(smiles: str, target: Mapping[str, Any]) -> dict[str, Any]:
    from chemex.tools import tool_cli
    adduct = str(target.get("adduct") or "").strip()
    if not adduct:
        raise SkillError("HRMS_ADDUCT_MISSING", "HRMS target has no adduct")
    try:
        return tool_cli._check_hrms_one(
            smiles, target.get("observed_mz"), adduct,
            target.get("observed_formula"), target.get("ppm_tol", 5.0), True,
            calcd_mz=target.get("calcd_mz"),
            match_isotopes=bool(target.get("match_isotopes", True)),
            include_isotope_extensions=bool(target.get("include_isotope_extensions", False)),
            marginal_ppm=target.get("marginal_ppm", 10.0),
        )
    except tool_cli.CliError as exc:
        raise SkillError(exc.code or "HRMS_CHECK_FAILED", str(exc), dict(exc.extra or {})) from exc


def _parse_formula_ok(formula: Any) -> bool:
    if formula in (None, ""):
        return True
    from chemex.tools import hrms as hrms_mod
    try:
        return hrms_mod.parse_formula(str(formula)) is not None
    except Exception:
        return False


def _abbrev_specs(raw: Any) -> list[str]:
    """Accept tool_cli-style specs or a name->fragment mapping and normalise."""
    specs: list[str] = []
    if raw in (None, "", [], {}):
        return specs
    if isinstance(raw, str):
        raw = [raw]
    if isinstance(raw, Mapping):
        items: list[Any] = []
        for name, val in raw.items():
            if isinstance(val, Mapping):
                val = val.get("fragment") or val.get("smiles") or val.get("definition")
            if not isinstance(val, str) or "=" in str(name):
                continue
            items.append(f"{name}={val}")
        raw = items
    if not isinstance(raw, (list, tuple)):
        raise SkillError("BAD_ABBREV", "abbrev must be a list of NAME=*FRAGMENT strings or a mapping")
    for item in raw:
        if isinstance(item, str) and "=" in item:
            specs.append(item.strip())
        elif isinstance(item, Mapping):
            name = item.get("name") or item.get("label")
            frag = item.get("fragment") or item.get("smiles") or item.get("definition")
            if name and isinstance(frag, str):
                specs.append(f"{name}={frag}")
            else:
                raise SkillError("BAD_ABBREV", f"invalid abbreviation item: {item!r}")
        else:
            raise SkillError("BAD_ABBREV", f"invalid abbreviation item: {item!r}")
    return specs


# ---------------------------------------------------------------------------
# SQLite ledger (authoritative) + JSON artifacts
# ---------------------------------------------------------------------------
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS papers (
  paper_id TEXT PRIMARY KEY,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  meta_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS units (
  unit_uid TEXT PRIMARY KEY,
  paper_id TEXT NOT NULL,
  label TEXT,
  status TEXT NOT NULL,
  page INTEGER,
  data_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_skill_units_paper ON units(paper_id, status);
CREATE TABLE IF NOT EXISTS tasks (
  task_id TEXT PRIMARY KEY,
  paper_id TEXT NOT NULL,
  seq INTEGER NOT NULL,
  kind TEXT NOT NULL,
  status TEXT NOT NULL,
  label TEXT,
  unit_uid TEXT,
  round_id INTEGER NOT NULL DEFAULT 1,
  data_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  committed_at TEXT,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_skill_tasks_paper ON tasks(paper_id, status);
CREATE TABLE IF NOT EXISTS commits (
  commit_id INTEGER PRIMARY KEY AUTOINCREMENT,
  paper_id TEXT NOT NULL,
  task_id TEXT,
  kind TEXT NOT NULL,
  accepted INTEGER NOT NULL,
  error_code TEXT,
  payload_sha256 TEXT,
  payload_json TEXT,
  result_json TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_skill_commits_paper ON commits(paper_id, commit_id);
CREATE TABLE IF NOT EXISTS reaction_graphs (
  paper_id TEXT NOT NULL,
  graph_id TEXT NOT NULL,
  topology TEXT NOT NULL,
  applicable INTEGER NOT NULL,
  doc_id TEXT,
  page INTEGER,
  data_json TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY(paper_id, graph_id)
);
CREATE TABLE IF NOT EXISTS graph_nodes (
  paper_id TEXT NOT NULL,
  graph_id TEXT NOT NULL,
  node_id TEXT NOT NULL,
  label TEXT,
  drawn INTEGER NOT NULL,
  roles_json TEXT NOT NULL,
  data_json TEXT NOT NULL,
  PRIMARY KEY(paper_id, graph_id, node_id)
);
CREATE TABLE IF NOT EXISTS graph_edges (
  paper_id TEXT NOT NULL,
  graph_id TEXT NOT NULL,
  arrow_id TEXT NOT NULL,
  step_index INTEGER NOT NULL,
  from_json TEXT NOT NULL,
  to_json TEXT NOT NULL,
  unit_uid TEXT,
  unit_label TEXT,
  data_json TEXT NOT NULL,
  PRIMARY KEY(paper_id, graph_id, arrow_id)
);
"""


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.executescript(SCHEMA_SQL)
    conn.commit()
    return conn


def _connect_ro(db_path: Path) -> sqlite3.Connection | None:
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn
    except Exception:
        return None


def _load_meta(conn: sqlite3.Connection, paper: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT meta_json FROM papers WHERE paper_id=?", (paper,)).fetchone()
    if row is None:
        return None
    meta = _jloads(row["meta_json"], None)
    return meta if isinstance(meta, dict) else None


def _save_meta(conn: sqlite3.Connection, meta: dict[str, Any]) -> None:
    meta["updated_at"] = _utc_now()
    conn.execute(
        "INSERT INTO papers(paper_id, created_at, updated_at, meta_json) VALUES(?,?,?,?) "
        "ON CONFLICT(paper_id) DO UPDATE SET updated_at=excluded.updated_at, meta_json=excluded.meta_json",
        (meta["paper_id"], meta.get("created_at") or meta["updated_at"], meta["updated_at"], _jdumps(meta)),
    )


def _load_units(conn: sqlite3.Connection, paper: str) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT data_json FROM units WHERE paper_id=?", (paper,)).fetchall()
    out = []
    for r in rows:
        u = _jloads(r["data_json"], None)
        if isinstance(u, dict):
            out.append(u)
    out.sort(key=lambda u: (int(u.get("page") or 0), str(u.get("label") or u.get("unit_uid") or "")))
    return out


def _save_unit(conn: sqlite3.Connection, paper: str, unit: dict[str, Any]) -> None:
    unit["updated_at"] = _utc_now()
    conn.execute(
        "INSERT INTO units(unit_uid, paper_id, label, status, page, data_json, updated_at) VALUES(?,?,?,?,?,?,?) "
        "ON CONFLICT(unit_uid) DO UPDATE SET label=excluded.label, status=excluded.status, page=excluded.page, "
        "data_json=excluded.data_json, updated_at=excluded.updated_at",
        (unit["unit_uid"], paper, unit.get("label"), unit.get("status") or "pending",
         int(unit["page"]) if unit.get("page") is not None else None, _jdumps(unit), unit["updated_at"]),
    )


def _save_graph(conn: sqlite3.Connection, paper: str, graph: dict[str, Any]) -> None:
    """Persist one reaction graph (graph + node/edge index rows)."""
    now = _utc_now()
    data = {k: v for k, v in graph.items() if k != "nodes_by_id"}
    conn.execute(
        "INSERT INTO reaction_graphs(paper_id, graph_id, topology, applicable, doc_id, page, data_json, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(paper_id, graph_id) DO UPDATE SET topology=excluded.topology, "
        "applicable=excluded.applicable, doc_id=excluded.doc_id, page=excluded.page, data_json=excluded.data_json, updated_at=excluded.updated_at",
        (paper, graph["graph_id"], graph.get("topology") or "", 1 if graph.get("applicable") else 0,
         graph.get("doc_id"), int(graph["page"]) if graph.get("page") is not None else None, _jdumps(data), now),
    )
    conn.execute("DELETE FROM graph_nodes WHERE paper_id=? AND graph_id=?", (paper, graph["graph_id"]))
    conn.execute("DELETE FROM graph_edges WHERE paper_id=? AND graph_id=?", (paper, graph["graph_id"]))
    for n in graph.get("nodes") or []:
        conn.execute(
            "INSERT INTO graph_nodes(paper_id, graph_id, node_id, label, drawn, roles_json, data_json) VALUES(?,?,?,?,?,?,?)",
            (paper, graph["graph_id"], n.get("node_id"), n.get("label"), 1 if n.get("drawn") else 0,
             _jdumps(n.get("roles") or []), _jdumps(n)),
        )
    for e in graph.get("edges") or []:
        conn.execute(
            "INSERT INTO graph_edges(paper_id, graph_id, arrow_id, step_index, from_json, to_json, unit_uid, unit_label, data_json) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (paper, graph["graph_id"], e.get("arrow_id"), int(e.get("step_index") or 1),
             _jdumps(e.get("from_node_ids") or []), _jdumps(e.get("to_node_ids") or []),
             e.get("unit_uid"), e.get("unit_label"), _jdumps(e)),
        )


def _load_graphs(conn: sqlite3.Connection, paper: str) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT data_json FROM reaction_graphs WHERE paper_id=? ORDER BY page, graph_id", (paper,)).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        g = _jloads(r["data_json"], None)
        if isinstance(g, dict):
            g["nodes_by_id"] = {n.get("node_id"): n for n in (g.get("nodes") or []) if isinstance(n, Mapping)}
            out.append(g)
    return out


def _load_tasks(conn: sqlite3.Connection, paper: str) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT data_json FROM tasks WHERE paper_id=? ORDER BY seq, task_id", (paper,)).fetchall()
    out = []
    for r in rows:
        t = _jloads(r["data_json"], None)
        if isinstance(t, dict):
            out.append(t)
    out.sort(key=lambda t: (int(t.get("seq") or 0), str(t.get("task_id") or "")))
    return out


def _save_task(conn: sqlite3.Connection, paper: str, task: dict[str, Any]) -> None:
    task["updated_at"] = _utc_now()
    conn.execute(
        "INSERT INTO tasks(task_id, paper_id, seq, kind, status, label, unit_uid, round_id, data_json, created_at, committed_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(task_id) DO UPDATE SET status=excluded.status, data_json=excluded.data_json, "
        "committed_at=excluded.committed_at, updated_at=excluded.updated_at",
        (task["task_id"], paper, int(task.get("seq") or 0), task["kind"], task["status"], task.get("label"),
         task.get("unit_uid"), int(task.get("round_id") or 1), _jdumps(task), task.get("created_at") or _utc_now(),
         task.get("committed_at"), task["updated_at"]),
    )


def _log_commit(conn: sqlite3.Connection, paper: str, *, task_id: str | None, kind: str, accepted: bool,
                error_code: str | None, payload_sha: str | None, payload: Any, result: Any) -> None:
    conn.execute(
        "INSERT INTO commits(paper_id, task_id, kind, accepted, error_code, payload_sha256, payload_json, result_json, created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (paper, task_id, kind, 1 if accepted else 0, error_code, payload_sha,
         _jdumps(payload) if payload is not None else None,
         _jdumps(result) if result is not None else None, _utc_now()),
    )


def _reset_state_dir(pdir: Path) -> None:
    """Remove generated state owned by this skill inside one paper dir (never outside)."""
    for name in ("state.sqlite3", "state.sqlite3-wal", "state.sqlite3-shm", "state.json", "next_batch.json",
                 "review_packets.json", "audit_summary.json", "audit_summary.md", "audit_history.jsonl"):
        try:
            (pdir / name).unlink(missing_ok=True)
        except OSError:
            pass
    for dname in ("payloads", "crops", "compare", "table_crops", "scheme_crops", "ref_pages"):
        d = pdir / dname
        if d.is_dir():
            shutil.rmtree(d, ignore_errors=True)
