"""ChemEx P5 DSH-native skill state machine.

Layer-0 orchestration state for the chemex-extract-paper DSH skill.
All reading / seeing / chemical decisions are done by DSH native agents
(main agent + multimodal/text subagents).  This module only:

* locates PDFs and seeds a resumable ledger from existing P4/P3 artifacts or
  from a fresh chemex.tool_cli inspect-pdf result;
* renders 90-DPI page thumbnails, builds page-text and SI number indexes;
* returns deterministic batches of concrete subagent tasks (skill-next);
* validates + applies structured child payloads with deterministic RDKit /
  HRMS tool gates (skill-commit);
* renders an incremental audit summary for the review workbench.

No HTTP VLM client is used here.  No production database or editor file is
written. P6-C uses 02_reactions/p6c_state/skills/<paper>/ by default.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import p6_graph, paths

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
    return Path(__file__).resolve().parent


def _workspace_root(workspace: str | Path | None = None) -> Path:
    if workspace is not None:
        return Path(workspace).resolve()
    env = os.environ.get("CHEMEX_SKILL_WORKSPACE")
    return Path(env).resolve() if env else _repo_root().parent


def _in_prod_tree(path: str | Path, workspace: Path) -> bool:
    resolved = Path(path).resolve()
    if resolved == paths.prod_db(workspace):
        return True
    return (resolved.is_relative_to((workspace / "02_reactions").resolve())
            and not resolved.is_relative_to(paths.state_root(workspace)))


def _state_root(workspace: Path, state_root: str | Path | None = None) -> Path:
    if state_root is not None:
        root = Path(state_root).resolve()
    else:
        env = os.environ.get("CHEMEX_SKILL_STATE_ROOT")
        root = Path(env).resolve() if env else workspace / "_scratch" / "chemex_v2_p5" / "skills"
    if _in_prod_tree(root, workspace):
        raise SkillError("PRODUCTION_DIR_FORBIDDEN", "skill state must not live under the production 02_reactions tree",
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
    from . import tool_cli
    try:
        return tool_cli._verify_one(smiles, list(abbrev_specs or []), reactants)
    except tool_cli.CliError as exc:
        raise SkillError(exc.code or "INVALID_SMILES", str(exc), dict(exc.extra or {})) from exc


def _check_hrms(smiles: str, target: Mapping[str, Any]) -> dict[str, Any]:
    from . import tool_cli
    adduct = str(target.get("adduct") or "").strip()
    if not adduct:
        raise SkillError("HRMS_ADDUCT_MISSING", "HRMS target has no adduct")
    try:
        return tool_cli._check_hrms_one(
            smiles, target.get("observed_mz"), adduct,
            target.get("observed_formula"), target.get("ppm_tol", 5.0), True,
        )
    except tool_cli.CliError as exc:
        raise SkillError(exc.code or "HRMS_CHECK_FAILED", str(exc), dict(exc.extra or {})) from exc


def _parse_formula_ok(formula: Any) -> bool:
    if formula in (None, ""):
        return True
    from . import hrms as hrms_mod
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


# ---------------------------------------------------------------------------
# Unit / task helpers
# ---------------------------------------------------------------------------
def _new_unit(*, unit_uid: str, label: str | None, labels: Sequence[str] | None = None, family_id: str | None = None,
              doc_id: str | None = None, page: int | None = None, kind: str = "unit",
              status: str = "pending", provenance: Mapping[str, Any] | None = None) -> dict[str, Any]:
    now = _utc_now()
    labs = [str(x) for x in (labels or []) if str(x).strip()]
    if label and label not in labs:
        labs = [label] + labs
    return {
        "unit_uid": unit_uid, "label": label, "labels": labs,
        "aliases": sorted({str(x) for x in labs + ([label] if label else []) if str(x).strip()}),
        "family_id": family_id, "doc_id": doc_id, "page": int(page) if page is not None else None, "kind": kind,
        "status": status, "stop_reason": None, "repair_count": 0, "round_id": 1,
        "structure_state": "missing", "hrms_state": "missing", "visual_state": "missing",
        "product_smiles": None, "reactant_smiles": [], "reactant_source": None,
        "formula": None, "exact_mass": None,
        "hrms_status": None, "hrms_target": {}, "hrms_result": {},
        "structure_source": None, "route_used": None,
        "compare_image": None, "crop_path": None, "crop_bbox_pdf_points": None, "page_image": None,
        "recrop_history": [], "repair_history": [], "hypotheses": [], "visual_review": {},
        "review_packet": None,
        "yield_raw": None, "yield_percent": None, "conditions": {}, "row_text": None,
        "evidence": [], "iupac_names": [], "abbreviations": {},
        "pending_action": None, "refresh_required": False,
        "provenance": dict(provenance or {}), "created_at": now, "updated_at": now,
        # ---- P6 reaction-graph / provenance fields (additive; P5 leaves defaults) ----
        "legacy_cache": False, "scheme_id": None, "graph_id": None, "scheme_topology": None,
        "arrow_id": None, "step_index": None, "route_id": None,
        "product_node_ids": [], "reactant_node_ids": [], "via_node_ids": [],
        "product_label": None, "reactant_labels": [],
        "drawn_product": True, "provenance_hint": None,
        "provenance_tier": p6_graph.TIER_UNRESOLVED,
        "derivation": {}, "bridge_check": {}, "anchor_labels": [],
        "gap_codes": [], "gap_history": [], "notes": None,
        # ---- P6-C strict fields: outcome, step-wise RDKit gates, triage, SI backing ----
        "reaction_outcome": None, "step_verify": {}, "stereo_audit": {}, "stereo_flag": False,
        "triage_light": None, "visual_gate": {}, "intermediate_hrms_backing": [], "si_hrms_match": {},
        "step_verify_required": False,
    }


def _find_unit(units: Sequence[dict[str, Any]], key: Any) -> dict[str, Any] | None:
    k = str(key or "").strip()
    if not k:
        return None
    for u in units:
        if k == u.get("unit_uid") or k == u.get("label") or k in (u.get("aliases") or []) or k in (u.get("labels") or []):
            return u
    kl = k.casefold()
    for u in units:
        if any(str(x).casefold() == kl for x in ([u.get("label"), u.get("unit_uid")] + list(u.get("aliases") or [])) if x):
            return u
    return None


def _unit_uid(paper: str, family_id: str | None, label: str) -> str:
    return hashlib.sha256(f"{paper}|{family_id or ''}|{label}".encode("utf-8")).hexdigest()[:16]


def _family_id(paper: str, anchor: str) -> str:
    return "fam-" + hashlib.sha256(f"{paper}|{anchor}".encode("utf-8")).hexdigest()[:12]


def _unit_missing_slots(u: Mapping[str, Any]) -> list[str]:
    out: list[str] = []
    if u.get("structure_state") != "verified":
        out.append("product_structure")
    if u.get("hrms_state") != "verified":
        out.append("hrms")
    if not u.get("reactant_smiles"):
        out.append("reactant_structure")
    if u.get("structure_state") == "verified" and u.get("visual_state") not in {"verified", "seeded"}:
        out.append("visual_review")
    return sorted(out)


def _review_packet(unit: Mapping[str, Any], reason: str) -> dict[str, Any]:
    return {
        "schema": "chemex.p5-review-packet.v1",
        "paper_id": unit.get("paper_id"),
        "unit_uid": unit.get("unit_uid"), "label": unit.get("label"), "labels": list(unit.get("labels") or []),
        "status": "needs_review", "reason": str(reason or unit.get("stop_reason") or "needs_review"),
        "candidate_smiles": unit.get("product_smiles"), "reactant_smiles": list(unit.get("reactant_smiles") or []),
        "formula": unit.get("formula"),
        "hrms_status": unit.get("hrms_status"), "hrms_target": dict(unit.get("hrms_target") or {}),
        "hrms_result": dict(unit.get("hrms_result") or {}),
        "visual_review": dict(unit.get("visual_review") or {}),
        "compare_image": unit.get("compare_image"), "crop_path": unit.get("crop_path"),
        "page": unit.get("page"), "doc_id": unit.get("doc_id"),
        "repair_count": int(unit.get("repair_count") or 0), "round_id": int(unit.get("round_id") or 1),
        "hypotheses": list(unit.get("hypotheses") or []),
        "recrop_history": list(unit.get("recrop_history") or []),
        "repair_history": list(unit.get("repair_history") or []),
        "evidence_refs": list(unit.get("evidence") or []),
        "provenance_tier": unit.get("provenance_tier"), "scheme_id": unit.get("scheme_id"),
        "arrow_id": unit.get("arrow_id"), "step_index": unit.get("step_index"),
        "scheme_topology": unit.get("scheme_topology"), "product_label": unit.get("product_label"),
        "reactant_labels": list(unit.get("reactant_labels") or []),
        "derivation": dict(unit.get("derivation") or {}), "bridge_check": dict(unit.get("bridge_check") or {}),
        "gap_codes": list(unit.get("gap_codes") or []), "legacy_cache": bool(unit.get("legacy_cache")),
        "questions": [
            "Is the original crop complete and correctly anchored to this label?",
            "Does the SI/HRMS formula and m/z belong to this label, or is the printed formula inconsistent?",
            "If a proposed structure is shown, should it be accepted, rejected, or corrected in the loopback workbench?",
        ],
    }


def _apply_prior_to_unit(unit: dict[str, Any], meta: Mapping[str, Any]) -> None:
    """Attach seeded paper-level abbreviations / IUPAC names / HRMS targets to a unit."""
    prior = meta.get("text_prior") or {}
    abbrevs = prior.get("abbreviations") or meta.get("abbreviations") or {}
    if isinstance(abbrevs, Mapping):
        for k, v in abbrevs.items():
            unit["abbreviations"].setdefault(str(k), str(v))
    for k in unit.get("aliases") or []:
        for name in (meta.get("iupac_by_label") or {}).get(k, []) or []:
            if name not in unit["iupac_names"]:
                unit["iupac_names"].append(name)
        target = (meta.get("hrms_targets") or {}).get(k)
        if isinstance(target, Mapping) and target.get("observed_mz") is not None and not unit.get("hrms_target"):
            unit["hrms_target"] = dict(target)


# ---------------------------------------------------------------------------
# PDF / image / text helpers
# ---------------------------------------------------------------------------
def _pdf_page_count(pdf: str | Path) -> int:
    try:
        import pymupdf
        doc = pymupdf.open(str(pdf))
        try:
            return int(doc.page_count)
        finally:
            doc.close()
    except Exception:
        return 0


def _render_page_png(pdf_path: str | Path, page_no: int, out_path: str | Path, zoom: float = PAGE_DPI_ZOOM) -> str | None:
    out = Path(out_path)
    if out.is_file() and out.stat().st_size > 0:
        return str(out.resolve())
    try:
        import pymupdf
        doc = pymupdf.open(str(pdf_path))
        try:
            page = doc[int(page_no) - 1]
            pix = page.get_pixmap(matrix=pymupdf.Matrix(float(zoom), float(zoom)), alpha=False)
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp = out.with_name(out.name + f".{uuid.uuid4().hex[:8]}.tmp.png")
            pix.save(str(tmp))
            os.replace(tmp, out)
        finally:
            doc.close()
        return str(out.resolve())
    except Exception:
        return None


def _render_crop_png(pdf_path: str | Path, page_no: int, bbox: Sequence[float], out_path: str | Path,
                     zoom: float = 2.5, padding: float = 5.0) -> str:
    import pymupdf
    out = Path(out_path)
    doc = pymupdf.open(str(pdf_path))
    try:
        page = doc[int(page_no) - 1]
        rect = pymupdf.Rect([float(x) for x in bbox])
        rect.x0 -= padding; rect.y0 -= padding; rect.x1 += padding; rect.y1 += padding
        rect &= page.rect
        if rect.is_empty or rect.width <= 0 or rect.height <= 0:
            raise ValueError(f"empty crop bbox on page {page_no}: {list(bbox)}")
        pix = page.get_pixmap(matrix=pymupdf.Matrix(float(zoom), float(zoom)), clip=rect, alpha=False)
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(out.name + f".{uuid.uuid4().hex[:8]}.tmp.png")
        pix.save(str(tmp))
        os.replace(tmp, out)
    finally:
        doc.close()
    return str(out.resolve())


def _extract_documents(paper: str, workspace: Path, p4_dir: Path, p4_docs: Sequence[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    prod_docs: list[tuple[str, str, Path]] = []
    prod_db = paths.prod_db(workspace)
    if prod_db.is_file():
        conn = _connect_ro(prod_db)
        if conn is not None:
            try:
                rows = conn.execute("SELECT doc_id, doc_type, source_path FROM documents WHERE paper_id=? ORDER BY doc_type DESC, doc_id", (paper,)).fetchall()
                for r in rows:
                    sp = Path(str(r["source_path"]))
                    if not sp.is_absolute():
                        sp = workspace / sp
                    if sp.is_file():
                        prod_docs.append((str(r["doc_id"]), str(r["doc_type"]), sp))
            except Exception:
                pass
            finally:
                conn.close()
    arch_main: Path | None = None
    arch_si: list[Path] = []
    archive = workspace / "30_literature" / "pipeline" / "archive"
    if archive.is_dir():
        for d in sorted(archive.iterdir()):
            if not d.is_dir():
                continue
            if not (d.name == paper or d.name.endswith("_" + paper) or ("_" + paper + "_") in d.name):
                continue
            pm = d / "paper.pdf"
            if pm.is_file() and arch_main is None:
                arch_main = pm
            sid = d / "si"
            if sid.is_dir():
                arch_si.extend(sorted(sid.glob("*.pdf")))
    docs: list[dict[str, Any]] = []
    used_paths: set[str] = set()
    used_ids: set[str] = set()

    def add(doc_id: str, doc_type: str, pdf_path: str | Path | None, *, page_count: int | None = None, source: str = "") -> dict[str, Any] | None:
        if pdf_path is None:
            return None
        try:
            pdf = Path(pdf_path).resolve()
        except OSError:
            return None
        if not pdf.is_file():
            return None
        key = str(pdf).casefold()
        if key in used_paths:
            return None
        dtype = "si" if str(doc_type).casefold() == "si" else "main"
        did = doc_id or f"{paper}-{dtype}"
        n = 2
        base = did
        while did in used_ids:
            did = f"{base}-{n}"
            n += 1
        used_paths.add(key)
        used_ids.add(did)
        pc = _pdf_page_count(pdf) or int(page_count or 0)
        entry = {"doc_id": did, "doc_type": dtype, "pdf_path": str(pdf), "page_count": int(pc), "source": source}
        docs.append(entry)
        return entry

    p4_list = list(p4_docs or [])
    p4_si = [d for d in p4_list if str(d.get("doc_type") or "").casefold() == "si"]
    for d in p4_list:
        did = str(d.get("doc_id") or f"{paper}-{'si' if str(d.get('doc_type')).casefold() == 'si' else 'main'}")
        dtype = "si" if str(d.get("doc_type") or "").casefold() == "si" or did.casefold().endswith("-si") else "main"
        sp = d.get("source_pdf") or d.get("pdf_path")
        path: Path | None = Path(sp) if sp and Path(sp).is_file() else None
        if path is None:
            if dtype == "main":
                path = arch_main or (prod_docs[0][2] if prod_docs else None)
            else:
                idx = p4_si.index(d)
                si_prod = [x for x in prod_docs if x[1] == "si"]
                if idx < len(arch_si):
                    path = arch_si[idx]
                elif idx < len(si_prod):
                    path = si_prod[idx][2]
                elif arch_si:
                    path = arch_si[min(idx, len(arch_si) - 1)]
        if path is not None:
            add(did, dtype, path, page_count=d.get("page_count"), source="p4_ledger")
    for did, dtype, sp in prod_docs:
        add(did, dtype, sp, source="production_documents")
    if arch_main is not None:
        add(f"{paper}-main", "main", arch_main, source="archive")
    for i, sp in enumerate(arch_si):
        add(f"{paper}-si" if i == 0 else f"{paper}-si-{i + 1}", "si", sp, source="archive")
    docs.sort(key=lambda d: (0 if d["doc_type"] == "main" else 1, d["doc_id"]))
    return docs


def _find_p4_dir(paper: str, workspace: Path) -> Path:
    return workspace / "_scratch" / "chemex_v2_p4_vlm" / "out" / paper


def _p4_seed_source(paper: str, workspace: Path) -> tuple[Path, str | None, dict[str, Any] | None]:
    p4_dir = _find_p4_dir(paper, workspace)
    for fname, kind in (("ledger_final.json", "p4_ledger_final"), ("final_summary.json", "p4_final_summary")):
        f = p4_dir / fname
        if f.is_file():
            try:
                data = json.loads(f.read_text(encoding="utf-8-sig"))
            except Exception:
                continue
            if isinstance(data, dict):
                return p4_dir, kind, data
    return p4_dir, None, None


def _prepare_assets(paper: str, state_dir: Path, docs: list[dict[str, Any]], p4_dir: Path) -> dict[str, Any]:
    """Render 90-DPI main-page thumbnails, export per-page text, build SI number index."""
    warnings: list[str] = []
    p4_pages = p4_dir / "agent1_pages"
    p4_texts = p4_dir / "texts"
    texts_dir = state_dir / "texts"
    texts_dir.mkdir(parents=True, exist_ok=True)
    p4_text_by_key: dict[str, str] = {}
    if p4_texts.is_dir():
        for f in p4_texts.glob("*.txt"):
            p4_text_by_key[f.stem] = f.name
    agent1_pages: list[str] = []
    text_index: list[dict[str, Any]] = []
    si_docs: list[dict[str, Any]] = []
    for doc in docs:
        did = doc["doc_id"]
        dtype = doc["doc_type"]
        pdf = doc.get("pdf_path")
        pc = int(doc.get("page_count") or 0)
        if not pc and pdf:
            pc = _pdf_page_count(pdf)
            doc["page_count"] = pc
        page_images: list[str] = []
        img_dir = state_dir / ("agent1_pages" if dtype == "main" else "si_pages")
        page_entries: list[dict[str, Any]] = []
        for pno in range(1, pc + 1):
            stem = f"{did}__p{pno:02d}"
            target = img_dir / f"{stem}.png"
            img_path: str | None = None
            if target.is_file() and target.stat().st_size > 0:
                img_path = str(target.resolve())
            elif dtype == "main" and (p4_pages / f"{stem}.png").is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(p4_pages / f"{stem}.png", target)
                img_path = str(target.resolve())
            elif pdf and dtype == "main":
                img_path = _render_page_png(pdf, pno, target, zoom=PAGE_DPI_ZOOM)
            if img_path:
                page_images.append(img_path)
                if dtype == "main":
                    agent1_pages.append(img_path)
            txt = ""
            if pdf:
                try:
                    import pymupdf
                    d = pymupdf.open(str(pdf))
                    try:
                        txt = d[pno - 1].get_text("text") or ""
                    finally:
                        d.close()
                except Exception:
                    txt = ""
            p4_name = p4_text_by_key.get(stem)
            if p4_name:
                try:
                    p4_txt = (p4_texts / p4_name).read_text(encoding="utf-8", errors="replace")
                except OSError:
                    p4_txt = ""
                if p4_txt.strip():
                    p4n = _norm_quote(p4_txt)
                    if p4n and p4n not in _norm_quote(txt):
                        txt = (txt.rstrip() + "\n\n[p4]\n" + p4_txt) if txt.strip() else p4_txt
            text_path = texts_dir / f"{stem}.txt"
            if txt or not text_path.exists():
                text_path.write_text(txt, encoding="utf-8", newline="\n")
            page_entries.append({"page": pno, "text_path": str(text_path.resolve()), "chars": len(txt),
                                 "image_path": img_path, "stem": stem})
            text_index.append({"doc_id": did, "doc_type": dtype, "page": pno, "text_path": str(text_path.resolve()),
                               "chars": len(txt), "image_path": img_path})
        doc["page_images"] = page_images
        doc["text_pages"] = [{"page": e["page"], "text_path": e["text_path"], "chars": e["chars"]} for e in page_entries]
        if dtype == "si":
            numbers: list[dict[str, Any]] = []
            mz_re = re.compile(r"(?<![\d.])(\d{2,4}\.\d{3,5})(?![\d])")
            for e in page_entries:
                try:
                    t = Path(e["text_path"]).read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                for m in mz_re.finditer(t):
                    numbers.append({"value": float(m.group(1)), "raw": m.group(1), "doc_id": did, "page": e["page"], "kind": "decimal"})
            si_docs.append({"doc_id": did, "pdf_path": pdf, "page_count": pc,
                            "pages": [{"page": e["page"], "text_path": e["text_path"], "chars": e["chars"]} for e in page_entries],
                            "numbers": numbers[:400]})
    si_index = {"schema": "chemex.p5-si-index.v1", "paper_id": paper, "docs": si_docs,
                "numbers": [n for d in si_docs for n in d["numbers"]][:800],
                "note": "SI page text index + m/z-like decimal numbers; SI page thumbnails render lazily via task image_paths."}
    _write_json_atomic(state_dir / "text_index.json", {"paper_id": paper, "pages": text_index})
    _write_json_atomic(state_dir / "si_index.json", si_index)
    return {"agent1_page_images": agent1_pages, "text_pages": text_index, "si_index": si_index,
            "warnings": warnings}


def _text_paths_from_meta(meta: Mapping[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for doc in meta.get("documents") or []:
        for tp in doc.get("text_pages") or []:
            if int(tp.get("chars") or 0) >= 20:
                out.append({"doc_id": doc["doc_id"], "doc_type": doc["doc_type"], "page": tp["page"],
                            "text_path": tp["text_path"], "chars": tp["chars"]})
    return out


def _ensure_page_image(meta: dict[str, Any], state_dir: Path, doc_id: str | None, page: int | None, *, zoom: float = 2.0) -> str | None:
    if not doc_id or page is None:
        return None
    doc = next((d for d in meta.get("documents") or [] if d.get("doc_id") == doc_id), None)
    if doc is None or not doc.get("pdf_path"):
        return None
    pno = int(page)
    if pno < 1 or (doc.get("page_count") and pno > int(doc["page_count"])):
        return None
    for img in doc.get("page_images") or []:
        if Path(img).name == f"{doc_id}__p{pno:02d}.png" and Path(img).is_file():
            return img
    out = state_dir / "ref_pages" / f"{doc_id}__p{pno:02d}_z{str(zoom).replace('.', '_')}.png"
    return _render_page_png(doc["pdf_path"], pno, out, zoom=zoom)


# ---------------------------------------------------------------------------
# Seeding
# ---------------------------------------------------------------------------
def _desc_from_p4_hypotheses(u: Mapping[str, Any]) -> tuple[dict[str, Any] | None, str]:
    for h in u.get("hypotheses") or []:
        if isinstance(h, Mapping) and h.get("smiles") and str(h.get("role") or "product") == "product":
            return dict(h), "p4"
    return None, ""


def _p4_crop_path(workspace: Path, paper: str, p4_dir: Path, label: str) -> str | None:
    cands: list[Path] = []
    crops_dir = p4_dir / "crops"
    if crops_dir.is_dir():
        cands.extend(sorted(crops_dir.glob(f"{paper}_{label}_recrop*.png"), reverse=True))
    cands.append(p4_dir / "agent2_crops" / f"{label}.png")
    p3 = workspace / "_scratch" / "chemex_v2_p3_slim" / "e2e" / paper
    cands.append(p3 / "crops" / f"cell_{label.casefold().replace('-', '_')}.png")
    cands.append(p3 / "crops" / f"{label}.png")
    for c in cands:
        try:
            if c.is_file() and not _in_prod_tree(c, workspace):
                return str(c.resolve())
        except OSError:
            continue
    return None


def _p4_compare_image(workspace: Path, paper: str, p4_dir: Path, label: str, u: Mapping[str, Any]) -> str | None:
    ctx = u.get("context") or {}
    cands: list[str] = []
    if ctx.get("compare_image"):
        cands.append(str(ctx["compare_image"]))
    for h in u.get("hypotheses") or []:
        if isinstance(h, Mapping):
            d = h.get("detail") or {}
            if isinstance(d, Mapping) and d.get("compare_image"):
                cands.append(str(d["compare_image"]))
    cdir = p4_dir / "compare"
    if cdir.is_dir():
        cands.extend(str(x) for x in sorted(cdir.glob(f"{paper}_{label}_a*_ketcher.png"), reverse=True))
        cands.extend(str(x) for x in sorted(cdir.glob(f"{paper}_{label}*ketcher*.png"), reverse=True))
    for c in cands:
        try:
            if c and Path(c).is_file() and not _in_prod_tree(Path(c), workspace):
                return str(Path(c).resolve())
        except OSError:
            continue
    return None


def _p3_unit(workspace: Path, paper: str, label: str) -> dict[str, Any] | None:
    for name in (f"{paper}-{label}.json", f"{paper}-{label.upper()}.json"):
        f = workspace / "_scratch" / "chemex_v2_p3_slim" / "e2e" / paper / "units" / name
        if f.is_file():
            try:
                d = json.loads(f.read_text(encoding="utf-8-sig"))
                if isinstance(d, dict):
                    return d
            except Exception:
                return None
    return None


def _normalise_reactants(raw: Any) -> list[str]:
    if raw in (None, ""):
        return []
    if isinstance(raw, str):
        return [s.strip() for s in raw.split(".") if s.strip()]
    if isinstance(raw, (list, tuple)):
        return [str(s).strip() for s in raw if isinstance(s, str) and s.strip()]
    return []


def _normalise_evidence(raw: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(raw, (list, tuple)):
        return out
    for e in raw:
        if not isinstance(e, Mapping):
            continue
        doc_id = str(e.get("doc_id") or "").strip()
        try:
            page = int(e.get("page"))
        except (TypeError, ValueError):
            page = None
        if not doc_id or page is None or page < 1:
            continue
        item: dict[str, Any] = {"doc_id": doc_id, "page": page,
                                "quote": str(e.get("quote") or ""),
                                "bbox": e.get("bbox") if e.get("bbox") is not None else e.get("bbox_pdf_points"),
                                "field_path": e.get("field_path") or e.get("field") or ""}
        for k in ("evidence_id", "source", "table_id", "record_id", "cell_refs", "bbox_norm"):
            if e.get(k) not in (None, ""):
                item[k] = e[k]
        out.append(item)
    return out


def _apply_structure_refresh(unit: dict[str, Any], *, reason: str = "LEGACY_STRUCTURE_CACHE_INVALIDATED") -> bool:
    """For --no-legacy-structure-cache: retain stale structure as provenance, reschedule fresh solve."""
    if not (unit.get("product_smiles") or unit.get("structure_state") in {"verified", "conflict", "tentative"}):
        return False
    stale = {
        "product_smiles": unit.get("product_smiles"),
        "reactant_smiles": list(unit.get("reactant_smiles") or []),
        "structure_source": unit.get("structure_source"),
        "hrms_status": unit.get("hrms_status"), "hrms_result": dict(unit.get("hrms_result") or {}),
        "compare_image": unit.get("compare_image"), "visual_state": unit.get("visual_state"),
        "visual_review": dict(unit.get("visual_review") or {}),
        "status": unit.get("status"), "stop_reason": unit.get("stop_reason"),
        "repair_count": unit.get("repair_count"), "round_id": unit.get("round_id"),
        "review_packet": unit.get("review_packet"),
        "evidence_count": len(unit.get("evidence") or []),
    }
    prov = unit.setdefault("provenance", {})
    prov["stale_structure"] = stale
    prov["structure_provenance"] = prov.get("structure_provenance") or (
        "p3_cache" if "cache" in str(unit.get("structure_source") or "").casefold() else "seeded_structure")
    prov["structure_refresh_required"] = True
    prov["structure_refresh_reason"] = reason
    unit.update({
        "status": "pending", "stop_reason": None, "repair_count": 0, "round_id": 1,
        "structure_state": "missing", "hrms_state": "missing", "visual_state": "missing",
        "product_smiles": None, "reactant_smiles": [], "reactant_source": None,
        "formula": None, "exact_mass": None, "hrms_status": None, "hrms_result": {},
        "structure_source": None, "route_used": None, "compare_image": None,
        "recrop_history": [], "repair_history": [], "hypotheses": [], "visual_review": {},
        "review_packet": None, "pending_action": None, "refresh_required": True,
    })
    return True


def _seed_from_ledger(paper: str, data: Mapping[str, Any], *, workspace: Path, p4_dir: Path, docs: list[dict[str, Any]],
                      meta: dict[str, Any], refresh: bool) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    warnings: list[str] = []
    families: list[dict[str, Any]] = []
    fam_by_uid: dict[str, dict[str, Any]] = {}
    for f in data.get("families") or []:
        if not isinstance(f, Mapping):
            continue
        fid = str(f.get("family_uid") or f.get("family_id") or _family_id(paper, str(f.get("anchor") or "")))
        fam = {"family_id": fid, "kind": str(f.get("kind") or "family"), "anchor": f.get("anchor"),
               "caption": str(f.get("caption") or ""), "doc_id": f.get("doc_id"), "page": f.get("page"),
               "bbox_pdf_points": f.get("bbox_pdf_points"), "expected_units": f.get("expected_units"),
               "count_confidence": f.get("count_confidence") or "unknown",
               "label_ranges": list(f.get("label_ranges") or []), "read_status": "seeded",
               "source": "p4_ledger_final"}
        families.append(fam)
        fam_by_uid[fid] = fam
    loop_units: dict[str, dict[str, Any]] = {}
    sloop = (data.get("metadata") or {}).get("structure_loop") or {}
    for item in sloop.get("units") or []:
        if isinstance(item, Mapping) and item.get("label"):
            loop_units[str(item["label"])] = dict(item)
    prior = (data.get("metadata") or {}).get("agent3_prior") if isinstance(data.get("metadata"), Mapping) else None
    prior_hrms = {str(h.get("label")): h for h in (prior or {}).get("hrms", []) if isinstance(h, Mapping) and h.get("label")} if isinstance(prior, Mapping) else {}
    units: list[dict[str, Any]] = []
    for i, u in enumerate(data.get("units") or []):
        if not isinstance(u, Mapping):
            continue
        ctx = u.get("context") or {}
        p4_labels = [str(x) for x in (u.get("labels") or []) if str(x).strip()]
        label = str(ctx.get("product_label") or ctx.get("entity_label") or (p4_labels[0] if p4_labels else "") or f"unit-{i + 1:02d}")
        fid = str(u.get("family_uid") or u.get("family_id") or "")
        fam = fam_by_uid.get(fid) or {}
        doc_id = str(ctx.get("doc_id") or fam.get("doc_id") or "")
        page = ctx.get("page") if ctx.get("page") is not None else fam.get("page")
        unit = _new_unit(unit_uid=_unit_uid(paper, fid, label),
                         label=label, labels=p4_labels or [label], family_id=fid or None, doc_id=doc_id or None, page=page,
                         kind=str(ctx.get("family_kind") or fam.get("kind") or "unit"))
        unit["provenance"] = {"paper_id": paper, "source": "p4_ledger_final", "p4_status": u.get("status"),
                              "p4_out": str(p4_dir)}
        hyp, _ = _desc_from_p4_hypotheses(u)
        ps_slot = (u.get("slots") or {}).get("product_structure") or {}
        prod_raw = None
        if isinstance(ps_slot.get("value"), list) and ps_slot["value"]:
            prod_raw = str(ps_slot["value"][0])
        if not prod_raw and hyp:
            prod_raw = str(hyp.get("smiles") or "")
        if prod_raw:
            try:
                ver = _verify_chem(prod_raw)
                if ver.get("valid") and not ver.get("has_dummy") and ver.get("canonical_smiles"):
                    unit["product_smiles"] = str(ver["canonical_smiles"])
                    unit["formula"] = ver.get("formula")
                    unit["exact_mass"] = ver.get("exact_mass")
                else:
                    warnings.append(f"SEED_INVALID_STRUCTURE:{label}")
            except SkillError as exc:
                warnings.append(f"SEED_VERIFY_FAILED:{label}:{exc.code}")
        reactants = _normalise_reactants(u.get("reactant_smiles") or ctx.get("reactant_smiles"))
        if not reactants:
            p3u = _p3_unit(workspace, paper, label)
            if p3u is not None:
                reactants = _normalise_reactants(p3u.get("reactant_smiles") or (p3u.get("mapping") or {}).get("reactant_smiles"))
        unit["reactant_smiles"] = reactants
        unit["reactant_source"] = "p3_unit" if reactants else None
        hs = (u.get("slots") or {}).get("hrms") or {}
        hv = hs.get("value") if isinstance(hs.get("value"), Mapping) else {}
        hrms_target = dict(u.get("hrms_target") or {})
        if not hrms_target and label in prior_hrms:
            ph = prior_hrms[label]
            hrms_target = {"observed_mz": ph.get("observed_mz"), "adduct": ph.get("adduct"),
                           "observed_formula": ph.get("observed_formula"), "ppm_tol": ph.get("ppm_tol", 5.0),
                           "doc_id": ph.get("doc_id"), "page": ph.get("page"), "quote": ph.get("quote")}
        if hrms_target.get("observed_mz") is not None:
            hrms_target.setdefault("ppm_tol", 5.0)
            unit["hrms_target"] = hrms_target
        hrms_status = hv.get("status") or ("MATCH" if hs.get("state") == "verified" else "MISMATCH" if hs.get("state") == "conflict" else None)
        if hrms_status:
            unit["hrms_status"] = str(hrms_status)
            unit["hrms_result"] = dict(hv) if hv else {"status": str(hrms_status)}
            unit["hrms_state"] = "verified" if str(hrms_status).upper() == "MATCH" else "conflict"
        lu = loop_units.get(label) or {}
        verdict = str(lu.get("review_verdict") or "").upper()
        s_hyp_detail = (hyp or {}).get("detail") or {}
        if not verdict and isinstance(s_hyp_detail.get("visual_review"), Mapping):
            verdict = str(s_hyp_detail["visual_review"].get("verdict") or "").upper()
        if verdict:
            unit["visual_review"] = {"verdict": verdict, "source": "p4_structure_loop", "attempt": lu.get("attempt", 1)}
            unit["visual_state"] = "verified" if verdict in PASS_VERDICTS else "conflict"
        elif u.get("status") in {"converged", "needs_review"}:
            unit["visual_state"] = "seeded"
        unit["structure_source"] = ctx.get("structure_source") or (s_hyp_detail.get("structure_source") if isinstance(s_hyp_detail, Mapping) else None) or (
            ("p4_agent2_" + str(lu.get("route_used"))) if lu.get("route_used") else None)
        unit["route_used"] = str(lu.get("route_used")) if lu.get("route_used") else None
        _src = str(unit.get("structure_source") or "")
        if unit["product_smiles"]:
            unit["provenance"]["structure_provenance"] = ("p3_cache" if ("cache" in _src.casefold() or ctx.get("p3_mapping") or ctx.get("p4_seed"))
                                                          else ("p4_vlm_loop" if "p4_agent2" in str((hyp or {}).get("origin") or "") else "seeded_ledger"))
        unit["compare_image"] = _p4_compare_image(workspace, paper, p4_dir, label, u)
        unit["crop_path"] = _p4_crop_path(workspace, paper, p4_dir, label)
        unit["evidence"] = _normalise_evidence(u.get("evidence"))
        cond = ((u.get("slots") or {}).get("conditions") or {}).get("value")
        if isinstance(cond, Mapping):
            unit["conditions"] = dict(cond)
        yslot = (u.get("slots") or {}).get("yield") or {}
        yval = yslot.get("value")
        if isinstance(yval, Mapping):
            unit["yield_raw"] = yval.get("raw") if yval.get("raw") is not None else (str(yval.get("value")) + "%" if yval.get("value") is not None else None)
            try:
                unit["yield_percent"] = float(yval.get("value")) if yval.get("value") is not None else None
            except (TypeError, ValueError):
                unit["yield_percent"] = None
        elif yval is not None:
            unit["yield_raw"] = str(yval)
        unit["row_text"] = ctx.get("row_text")
        unit["iupac_names"] = [str(x) for x in (ctx.get("iupac_names") or []) if str(x).strip()]
        if isinstance(u.get("abbreviations"), Mapping):
            unit["abbreviations"] = {str(k): str(v) for k, v in u["abbreviations"].items()}
        unit["repair_count"] = min(int(u.get("repair_count") or 0), MAX_REPAIR)
        unit["round_id"] = max(1, min(int(u.get("round_id") or 1), MAX_MACRO_ROUNDS))
        p4_status = str(u.get("status") or "").casefold()
        if unit["product_smiles"]:
            _ps_state = str(ps_slot.get("state") or "").casefold()
            unit["structure_state"] = (_ps_state if _ps_state in {"verified", "conflict", "tentative", "missing"}
                                        else ("verified" if p4_status == "converged" else ("conflict" if p4_status == "needs_review" else "tentative")))
        if p4_status == "converged":
            unit["status"] = "converged"; unit["stop_reason"] = "no_action"
        elif p4_status == "needs_review":
            unit["status"] = "needs_review"; unit["stop_reason"] = str(u.get("stop_reason") or "needs_review")
        else:
            unit["status"] = "pending" if not unit["product_smiles"] else "awaiting_visual_review"
        if unit["status"] == "needs_review":
            rp = u.get("review_packet")
            if isinstance(rp, Mapping) and rp:
                pk = dict(rp)
                pk.setdefault("schema", "chemex.p5-review-packet.v1")
                pk.setdefault("paper_id", paper)
                pk.setdefault("label", label)
                pk.setdefault("unit_uid", unit["unit_uid"])
                pk.setdefault("candidate_smiles", unit["product_smiles"])
                pk.setdefault("hrms_status", unit["hrms_status"])
                pk.setdefault("hrms_result", dict(unit["hrms_result"] or {}))
                pk.setdefault("hrms_target", dict(unit["hrms_target"] or {}))
                pk.setdefault("reason", unit["stop_reason"])
                unit["review_packet"] = pk
            else:
                unit["review_packet"] = _review_packet({**unit, "paper_id": paper}, unit["stop_reason"] or "needs_review")
        if refresh:
            _apply_structure_refresh(unit)
        units.append(unit)
    return units, families, warnings


def _p2_unit_map(workspace: Path, paper: str) -> dict[str, dict[str, Any]]:
    f = workspace / "_scratch" / "chemex_v2_agent_eval" / "p1_5_p2_verify" / "round2" / "ledgers" / f"{paper}.json"
    if not f.is_file():
        return {}
    try:
        d = json.loads(f.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}
    led = d.get("ledger") if isinstance(d, dict) else None
    out: dict[str, dict[str, Any]] = {}
    for u in (led or {}).get("units") or []:
        if isinstance(u, Mapping):
            for lab in u.get("labels") or []:
                out[str(lab)] = dict(u)
    return out


def _seed_from_summary(paper: str, data: Mapping[str, Any], *, workspace: Path, p4_dir: Path, docs: list[dict[str, Any]],
                       meta: dict[str, Any], refresh: bool) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    warnings: list[str] = []
    prior = data.get("agent3_prior") if isinstance(data.get("agent3_prior"), Mapping) else {}
    prior_hrms = {str(h.get("label")): h for h in (prior.get("hrms") or []) if isinstance(h, Mapping) and h.get("label")}
    prior_iupac: dict[str, list[dict[str, Any]]] = {}
    for it in prior.get("iupac") or []:
        if isinstance(it, Mapping) and it.get("label"):
            prior_iupac.setdefault(str(it["label"]), []).append(dict(it))
    p2_map = _p2_unit_map(workspace, paper)
    base = data.get("base") if isinstance(data.get("base"), Mapping) else {}
    units: list[dict[str, Any]] = []
    for i, u in enumerate(base.get("units") or []):
        if not isinstance(u, Mapping):
            continue
        labels = [str(x) for x in (u.get("labels") or []) if str(x).strip()]
        label = str(u.get("label") or (labels[0] if labels else "") or f"unit-{i + 1:02d}")
        p2 = p2_map.get(label) or {}
        p2slots = p2.get("slots") or {}
        p2ctx = p2.get("context") or {}
        unit = _new_unit(unit_uid=_unit_uid(paper, None, label), label=label, labels=labels or [label],
                         family_id=None, doc_id=str(p2ctx.get("doc_id") or ""), page=p2ctx.get("page"),
                         kind="focused_unit", status="pending")
        unit["provenance"] = {"paper_id": paper, "source": "p4_final_summary", "p4_out": str(p4_dir),
                              "p4_status": u.get("status"), "p2_ledger": bool(p2)}
        prod_raw = u.get("product_smiles") or ((p2slots.get("product_structure") or {}).get("value") or [None])[0]
        if prod_raw:
            try:
                ver = _verify_chem(str(prod_raw))
                if ver.get("valid") and not ver.get("has_dummy") and ver.get("canonical_smiles"):
                    unit["product_smiles"] = str(ver["canonical_smiles"])
                    unit["formula"] = ver.get("formula"); unit["exact_mass"] = ver.get("exact_mass")
                else:
                    warnings.append(f"SEED_INVALID_STRUCTURE:{label}")
            except SkillError as exc:
                warnings.append(f"SEED_VERIFY_FAILED:{label}:{exc.code}")
        reactants = _normalise_reactants((p2slots.get("reactant_structure") or {}).get("value")) or _normalise_reactants(p2.get("reactant_smiles"))
        unit["reactant_smiles"] = reactants
        unit["reactant_source"] = "p2_ledger_reactant_structure" if reactants else None
        ph = prior_hrms.get(label) or {}
        if ph.get("observed_mz") is not None:
            unit["hrms_target"] = {"observed_mz": ph.get("observed_mz"), "adduct": ph.get("adduct") or "[M+H]+",
                                   "observed_formula": ph.get("observed_formula"), "ppm_tol": ph.get("ppm_tol", 5.0),
                                   "doc_id": ph.get("doc_id"), "page": ph.get("page"), "quote": ph.get("quote")}
        unit["hrms_status"] = u.get("hrms_status")
        hv = dict(u.get("hrms_value") or {})
        gate = u.get("deterministic_hrms_gate")
        if isinstance(gate, Mapping):
            hv["deterministic_gate"] = dict(gate)
            for _k in ("calc_formula", "candidate_ion_formula", "delta_ppm", "delta_da", "mass_match", "formula_match",
                       "formula_relation", "calc_mz", "calc_mz_uncorrected", "electron_correction", "ppm_tol"):
                if gate.get(_k) is not None:
                    hv[_k] = gate.get(_k)
            if hv.get("candidate_ion_formula") is None and gate.get("calc_formula"):
                hv["candidate_ion_formula"] = gate.get("calc_formula")
        unit["hrms_result"] = hv
        if str(u.get("hrms_status") or "").upper() == "MATCH":
            unit["hrms_state"] = "verified"
        elif str(u.get("hrms_status") or "").upper() == "MISMATCH":
            unit["hrms_state"] = "conflict"
        if u.get("product_structure_state") == "verified" or unit["product_smiles"]:
            unit["structure_state"] = "verified"
        unit["visual_state"] = "seeded"
        unit["structure_source"] = "p2_cached_structure+verify-chem"
        if unit["product_smiles"]:
            unit["provenance"]["structure_provenance"] = "p2_cached_structure"
        unit["compare_image"] = _resolve_asset(u.get("compare_image"), workspace, None)
        unit["crop_path"] = _p4_crop_path(workspace, paper, p4_dir, label)
        cond = (p2slots.get("conditions") or {}).get("value")
        if isinstance(cond, Mapping):
            unit["conditions"] = dict(cond)
        yv = (p2slots.get("yield") or {}).get("value")
        if isinstance(yv, Mapping):
            unit["yield_raw"] = yv.get("raw"); unit["yield_percent"] = yv.get("value")
        unit["evidence"] = _normalise_evidence(p2.get("evidence"))
        for it in prior_iupac.get(label, []):
            if it.get("name") and it["name"] not in unit["iupac_names"]:
                unit["iupac_names"].append(str(it["name"]))
        unit["repair_count"] = min(int(u.get("repair_count") or 0), MAX_REPAIR)
        unit["round_id"] = max(1, min(int(u.get("round_id") or 1), MAX_MACRO_ROUNDS))
        status = str(u.get("status") or "").casefold()
        if status == "converged":
            unit["status"] = "converged"; unit["stop_reason"] = "no_action"
        elif status == "needs_review":
            unit["status"] = "needs_review"; unit["stop_reason"] = str(u.get("stop_reason") or "needs_review")
            rp = u.get("review_packet") or p2.get("review_packet")
            if isinstance(rp, Mapping) and rp:
                pk = dict(rp); pk.setdefault("schema", "chemex.p5-review-packet.v1"); pk.setdefault("paper_id", paper)
                pk.setdefault("label", label); pk.setdefault("unit_uid", unit["unit_uid"])
                pk.setdefault("candidate_smiles", unit["product_smiles"])
                pk.setdefault("hrms_status", unit["hrms_status"]); pk.setdefault("hrms_result", dict(unit["hrms_result"]))
                pk.setdefault("hrms_target", dict(unit["hrms_target"])); pk.setdefault("reason", unit["stop_reason"])
                unit["review_packet"] = pk
            else:
                unit["review_packet"] = _review_packet({**unit, "paper_id": paper}, unit["stop_reason"] or "needs_review")
        else:
            unit["status"] = "pending"
        if refresh:
            _apply_structure_refresh(unit)
        units.append(unit)
    return units, [], warnings


def _table_caption_is_waste(caption: str) -> bool:
    pat = re.compile(r"\b(DFT|computational|NMR|1H\s*NMR|13C\s*NMR|IR\b|HRMS|crystal|crystallograph\w*|CCDC|HPLC|chiral|optical purity|X-ray|optimization|conditions?\s+screen\w*)\b", re.I)
    return bool(pat.search(caption or ""))


def _seed_from_inspect(paper: str, inspect: Mapping[str, Any] | None, *, workspace: Path, state_dir: Path,
                       docs: list[dict[str, Any]], meta: dict[str, Any], refresh: bool) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str], dict[str, Any]]:
    """Build a pending ledger from a tool_cli inspect-pdf result (fresh paper)."""
    warnings: list[str] = []
    families: list[dict[str, Any]] = []
    units: list[dict[str, Any]] = []
    extra: dict[str, Any] = {"inspect_tables_total": 0, "tables_included": 0, "tables_skipped": 0, "schemes_kept": 0}
    if not isinstance(inspect, Mapping):
        return units, families, warnings, extra
    main_doc = next((d for d in docs if d.get("doc_type") == "main"), None)
    main_doc_id = main_doc["doc_id"] if main_doc else str(inspect.get("doc_id") or f"{paper}-main")
    main_pdf = main_doc.get("pdf_path") if main_doc else None
    si = inspect.get("si_summary") or {}
    extra["inspect_si_summary"] = dict(si) if isinstance(si, Mapping) else {}
    tables = inspect.get("tables") or []
    extra["inspect_tables_total"] = len(tables)
    for i, t in enumerate(tables):
        if not isinstance(t, Mapping):
            continue
        tid = str(t.get("table_id") or f"table-{i + 1:03d}")
        cap = str(t.get("caption") or "")
        if _table_caption_is_waste(cap):
            extra["tables_skipped"] += 1
            continue
        page = int(t.get("page") or 1)
        bbox = t.get("bbox") or t.get("bbox_pdf_points")
        doc_id = str(t.get("doc_id") or main_doc_id)
        crop = None
        if bbox and main_pdf and doc_id == main_doc_id:
            out = state_dir / "table_crops" / f"{tid}.png"
            try:
                crop = _render_crop_png(main_pdf, page, bbox, out, zoom=2.5, padding=5.0)
            except Exception as exc:
                warnings.append(f"TABLE_CROP_FAILED:{tid}:{type(exc).__name__}")
        page_img = _ensure_page_image({**meta, "documents": docs}, state_dir, doc_id, page, zoom=PAGE_DPI_ZOOM)
        images = [x for x in [crop, page_img] if x]
        fid = _family_id(paper, f"{doc_id}:{tid}")
        families.append({"family_id": fid, "kind": "scope_table", "table_id": tid, "anchor": f"{doc_id}:{tid}",
                         "caption": cap, "doc_id": doc_id, "page": page, "bbox_pdf_points": bbox,
                         "expected_units": int(t.get("num_rows") or 0), "count_confidence": "exact" if t.get("num_rows") else "unknown",
                         "label_ranges": [], "read_status": "pending", "source": "inspect_pdf",
                         "crop_path": crop, "image_paths": images})
        extra["tables_included"] += 1
    for i, s in enumerate(inspect.get("schemes") or []):
        if not isinstance(s, Mapping):
            continue
        if s.get("kept") is False:
            continue
        sid = str(s.get("scheme_id") or f"scheme-{i + 1:03d}")
        page = int(s.get("page") or 1)
        bbox = s.get("bbox") or s.get("bbox_pdf_points")
        doc_id = str(s.get("doc_id") or main_doc_id)
        crop = None
        if bbox and main_pdf and doc_id == main_doc_id:
            out = state_dir / "scheme_crops" / f"{sid}.png"
            try:
                crop = _render_crop_png(main_pdf, page, bbox, out, zoom=2.5, padding=5.0)
            except Exception:
                crop = None
        fid = _family_id(paper, f"{doc_id}:{sid}")
        page_img = _ensure_page_image({**meta, "documents": docs}, state_dir, doc_id, page, zoom=PAGE_DPI_ZOOM)
        families.append({"family_id": fid, "kind": "scheme", "scheme_id": sid, "anchor": f"{doc_id}:{sid}",
                         "caption": str(s.get("caption") or ""), "doc_id": doc_id, "page": page,
                         "bbox_pdf_points": bbox, "expected_units": 1, "count_confidence": "lower_bound",
                         "label_ranges": [], "read_status": "pending", "source": "inspect_pdf",
                         "crop_path": crop, "image_paths": [x for x in [crop, page_img] if x]})
        unit = _new_unit(unit_uid=_unit_uid(paper, fid, sid), label=sid, labels=[], family_id=fid, doc_id=doc_id,
                         page=page, kind="scheme", status="pending",
                         provenance={"paper_id": paper, "source": "inspect_pdf", "placeholder": True})
        unit["crop_path"] = crop
        units.append(unit)
        extra["schemes_kept"] += 1
    for u in units:
        if refresh:
            _apply_structure_refresh(u)
    return units, families, warnings, extra


def _seed_text_prior(prior: Mapping[str, Any] | None, *, source: str, meta: dict[str, Any], units: list[dict[str, Any]]) -> None:
    """Store a seeded P4 Agent-3 prior (already applied to unit targets); mark text prior done."""
    if not isinstance(prior, Mapping):
        return
    abbrevs: dict[str, str] = {}
    raw_abbr = prior.get("abbreviations") or {}
    if isinstance(raw_abbr, Mapping):
        for k, v in raw_abbr.items():
            if isinstance(v, str):
                abbrevs[str(k)] = v
            elif isinstance(v, Mapping):
                exp = str(v.get("expansion") or v.get("value") or "").strip()
                if exp:
                    abbrevs[str(k)] = exp
    iupac = [dict(x) for x in (prior.get("iupac") or []) if isinstance(x, Mapping)]
    hrms = [dict(x) for x in (prior.get("hrms") or []) if isinstance(x, Mapping)]
    meta["text_prior"] = {"committed": True, "source": source, "committed_at": None, "legacy_seed": True,
                          "abbreviations": abbrevs, "iupac": iupac, "hrms": hrms, "warnings": []}
    meta["abbreviations"] = dict(abbrevs)
    for k, v in abbrevs.items():
        for u in units:
            u["abbreviations"].setdefault(k, v)
    for it in iupac:
        lab = str(it.get("label") or "")
        if lab and it.get("name"):
            names = meta.setdefault("iupac_by_label", {}).setdefault(lab, [])
            if it["name"] not in names:
                names.append(str(it["name"]))
            for u in units:
                if lab in (u.get("aliases") or []) and it["name"] not in u["iupac_names"]:
                    u["iupac_names"].append(str(it["name"]))
    for it in hrms:
        lab = str(it.get("label") or "")
        if lab and it.get("observed_mz") is not None:
            target = {"observed_mz": it.get("observed_mz"), "adduct": it.get("adduct") or it.get("ion") or "[M+H]+",
                      "observed_formula": it.get("observed_formula"), "ppm_tol": it.get("ppm_tol", 5.0),
                      "doc_id": it.get("doc_id"), "page": it.get("page"), "quote": it.get("quote")}
            meta.setdefault("hrms_targets", {})[lab] = target
            for u in units:
                if lab in (u.get("aliases") or []) and not u.get("hrms_target"):
                    u["hrms_target"] = dict(target)


# ---------------------------------------------------------------------------
# Task prompts / planning
# ---------------------------------------------------------------------------
def _payload_template(kind: str, paper: str, task_id: str, label: str | None = None, round_id: int = 1,
                      table_id: str | None = None) -> dict[str, Any]:
    base: dict[str, Any] = {"kind": kind, "paper_id": paper, "task_id": task_id}
    if label is not None:
        base["label"] = label
    if kind in {"agent2_structure_result", "agent2_visual_review", "recrop_result"}:
        base["round_id"] = round_id
    if table_id is not None:
        base["table_id"] = table_id
    if kind == "agent3_text_prior":
        base.update({"abbreviations": {}, "iupac": [], "hrms": []})
    elif kind == "agent2_table_read":
        base.update({"rows": [{"entry": "", "labels": [], "yield_raw": "", "conditions": {},
                               "evidence_refs": [{"doc_id": "", "page": 1, "quote": "", "bbox": []}]}]})
    elif kind == "agent2_structure_result":
        base.update({"product_smiles": "", "reactant_smiles": [], "abbrev": [], "route_used": "",
                     "compare_image": "", "evidence_refs": [{"doc_id": "", "page": 1, "quote": "", "bbox": []}]})
    elif kind == "agent2_visual_review":
        base.update({"verdict": "MATCH", "issues": [], "suggested_action": "NONE"})
    elif kind == "recrop_result":
        base.update({"bbox_pdf_points": [], "reason": ""})
    elif kind == "audit":
        base.update({"findings": [{"label": "", "kind": "ok", "detail": ""}],
                     "dispatch": [{"label": "", "action": "none", "reason": ""}]})
    elif kind == "reaction_graph":
        base.update({"graphs": [{"graph_id": "scheme-001", "page": 1, "topology": "single_step",
                                  "applicable": True, "reason": "",
                                  "evidence_refs": [{"doc_id": "", "page": 1, "quote": ""}],
                                  "nodes": [{"node_id": "n1", "label": "1", "drawn": True, "roles": ["reactant"]},
                                             {"node_id": "n2", "label": "2", "drawn": True, "roles": ["product"]}],
                                  "edges": [{"arrow_id": "a1", "step_index": 1, "from": ["n1"], "to": ["n2"],
                                             "conditions": {}, "yield_raw": None}]}]})
    elif kind == "agent2_structure_result" and "p6" in base:
        base.update({"provenance_tier": "VERIFIED_DRAWN", "derivation": {}})
    return base


def _commit_tail(paper: str, payload_path: str) -> str:
    return (f"Write ONLY that JSON object to {payload_path} (UTF-8, no markdown fences), then the DSH main agent "
            f"commits it with: python -m chemex skill-commit --paper {paper} --payload {payload_path}")


def _prompt_text_prior(paper: str, text_paths: Sequence[Mapping[str, Any]], labels: Sequence[str], task_id: str,
                       payload_path: str, template: Mapping[str, Any]) -> str:
    lines = "\n".join(f"- {t['doc_id']} p{t['page']}: {t['text_path']}" for t in text_paths[:80])
    return (
        f"You are {SUBAGENTS['agent3_text_prior']}, a DSH native TEXT subagent for paper {paper}. Read the listed page text files "
        "(main text and SI) and extract ONLY verbatim-grounded evidence:\n"
        f"1) abbreviations: name -> {{expansion, doc_id, page, quote}} where quote contains the definition verbatim;\n"
        f"2) iupac: known systematic names for labels {list(labels)[:40]} -> {{label, name, doc_id, page, quote}} (quote contains the name verbatim);\n"
        "3) hrms: reported HRMS targets -> {label, observed_mz, adduct, observed_formula, ppm_tol, doc_id, page, quote} "
        "(copy m/z, adduct, formula exactly; expected ion formula or neutral formula as printed).\n"
        "Every quote MUST be a verbatim substring of the cited page text; whitespace is ignored, characters/numbers are not. "
        "Never invent names, numbers, pages or quotes; if a value is absent return an empty list. Do not output SMILES or structures.\n"
        "Text pages:\n" + lines + "\n"
        "Required JSON schema (fill values; remove placeholder items that are not found):\n" + json.dumps(template, ensure_ascii=False, indent=1) + "\n"
        + _commit_tail(paper, payload_path)
    )


def _prompt_table_read(paper: str, fam: Mapping[str, Any], task_id: str, payload_path: str, template: Mapping[str, Any]) -> str:
    imgs = "\n".join(f"- {p}" for p in (fam.get("image_paths") or []))
    return (
        f"You are {SUBAGENTS['agent2_table_read']}, a DSH native MULTIMODAL subagent for paper {paper}. Read the table image(s) "
        f"for {fam.get('table_id')} (page {fam.get('page')}, caption: {fam.get('caption')!r}) and transcribe rows faithfully.\n"
        "Images:\n" + imgs + "\n"
        "Rules: preserve printed labels and yield_raw exactly (keep %, ~, >, <, NR); record conditions (reagents, solvent, temperature, "
        "time, atmosphere) and footnotes per row; if a label is not printed say so in entry_note and use the row entry/order only; "
        "never guess chemical structures or SMILES. Each row needs evidence_refs with doc_id, positive page, quote (row transcription) "
        "and bbox in PDF points when available. Include molecule-cell bbox_pdf_points when a single product molecule is clearly boxed "
        "(optional; use crop_path only if the main agent rendered a crop).\n"
        "Required JSON schema:\n" + json.dumps(template, ensure_ascii=False, indent=1) + "\n"
        + _commit_tail(paper, payload_path)
    )


def _prompt_structure(paper: str, unit: Mapping[str, Any], images: Sequence[str], task_id: str, payload_path: str,
                      template: Mapping[str, Any], round_id: int) -> str:
    imgs = "\n".join(f"- {p}" for p in images) or "- (no image available; use the page text / names from the text prior)"
    names = unit.get("iupac_names") or []
    return (
        f"You are {SUBAGENTS['agent2_structure_plan']}, a DSH native MULTIMODAL subagent for paper {paper}, "
        f"label {unit.get('label')!r} (aliases {list(unit.get('aliases') or [])}), round_id={round_id}, page {unit.get('page')}.\n"
        "Images:\n" + imgs + "\n"
        f"Known systematic names: {names or 'none'}.\n"
        "Allowed deterministic routes (never hand-write or hand-edit SMILES):\n"
        "  a) OPSIN: chemex.tool_cli opsin --batch / --name, then verify-chem;\n"
        "  b) OCSR: ask the main agent / run chemex.tool_cli ocsr --batch on a clean single-molecule crop;\n"
        "  c) template graft with explicit abbrev (NAME=*FRAGMENT) only for simple readable fragments; always pass through verify-chem.\n"
        "Use the canonical_smiles returned by 'python -m chemex.tool_cli verify-chem' as product_smiles (has_dummy must be false). "
        "reactant_smiles is REQUIRED: list every reactant in the reaction (shared reactants + per-row substrate) as tool-verified canonical SMILES. "
        "If a reactant cannot be determined, do not invent one: set suggested_action='RECROP' or explain in notes and leave reactant_smiles empty "
        "(the commit will be rejected until reactants are grounded).\n"
        "Visual gate: render a Ketcher side-by-side compare image with the crop via "
        "'python -m chemex.tool_cli render-mol --batch ...' (compare_crop = original crop, renderer=ketcher) and set compare_image to that PNG path. "
        "Evidence: evidence_refs with doc_id, positive page, quote (verbatim text/caption substring, or 'figure crop: <description>') and bbox. "
        "If the crop is incomplete or mis-anchored, set suggested_action='RECROP' with recrop_bbox_pdf_points instead of guessing.\n"
        "Required JSON schema:\n" + json.dumps(template, ensure_ascii=False, indent=1) + "\n"
        + _commit_tail(paper, payload_path)
    )


def _prompt_graph_survey(paper: str, page_images: Sequence[str], archived_labels: Sequence[str], task_id: str,
                          payload_path: str, template: Mapping[str, Any]) -> str:
    imgs = "\n".join(f"- {p}" for p in page_images)
    return (
        f"You are {SUBAGENTS['agent1_graph_survey']}, a DSH native MULTIMODAL paper-graph reader for {paper}. "
        "Read ALL main-text page images and build a Reaction Graph survey, not one flat unit per Scheme.\n"
        "Images (90-DPI pages):\n" + imgs + "\n"
        f"Prior P5 seed labels (may help you name graphs; do not copy stale structures): {list(archived_labels)[:80]}\n"
        "For every Scheme/Figure/Table that depicts reactions, assign one graph_id (reuse scheme-001/table-001 etc. where possible) and topology:\n"
        "  * not_applicable: retrosynthetic open arrows (=>), mechanism/TS cycles, conceptual background, TOC cartoon. reason required; edges MUST be [].\n"
        "  * single_step: exactly ONE reaction arrow -> exactly one edge.\n"
        "  * multi_step_route: full synthesis/multi-step route -> one edge PER reaction arrow, ordered step_index; "
        "reagents/conditions/yield on each edge; an arrow that skips intermediates gets via=[undrawn node ids], skipped_steps>0.\n"
        "  * scope_or_divergent: one common arrow with multiple substrate/product rows or branches -> N independent edges sharing "
        "common reactant nodes + conditions; list every product. Non-reaction tables (e.g. DFT conformer rows) are not_applicable.\n"
        "Node rules: label = printed compound number (or unlabelled-* with uncertainty), drawn=true only if the structure is actually drawn; "
        "undrawn intermediates drawn=false and roles include intermediate; anchor_hint may quote an exact IUPAC/commercial name only; "
        "is_anchor=true for high-confidence starting materials / named compounds. NEVER output SMILES, InChI or formulas here.\n"
        "Edge rules: arrow_id unique within graph; from/to are node_id arrays; record conditions (reagents/solvent/temperature/time/atmosphere/"
        "conditions_raw) and yield_raw exactly as printed (null if absent), evidence_refs per graph and preferred per edge (doc_id,page,quote=caption/"
        "readable text). Do not invent page numbers or quotes. uncertain items go in uncertainty/notes.\n"
        "Required JSON schema (fill actual values; graphs may include all pages):\n" + json.dumps(template, ensure_ascii=False, indent=1) + "\n"
        + _commit_tail(paper, payload_path)
    )


def _p6_anchor_context(unit: Mapping[str, Any], units: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    out = []
    gid = unit.get("graph_id")
    for u in units:
        if u.get("unit_uid") == unit.get("unit_uid"):
            continue
        if not u.get("product_smiles") or u.get("structure_state") != "verified":
            continue
        if u.get("provenance_tier") not in (p6_graph.TIER_VERIFIED, p6_graph.TIER_BRIDGED):
            continue
        out.append({"label": u.get("label"), "product_label": u.get("product_label"), "smiles": u.get("product_smiles"),
                    "tier": u.get("provenance_tier"), "page": u.get("page"), "arrow_id": u.get("arrow_id"),
                    "graph_id": u.get("graph_id"), "same_graph": bool(gid and u.get("graph_id") == gid)})
    out.sort(key=lambda x: (not x["same_graph"], str(x.get("label") or "")))
    return out


def _prompt_structure_p6(paper: str, unit: Mapping[str, Any], images: Sequence[str], task_id: str, payload_path: str,
                         template: Mapping[str, Any], round_id: int, units: Sequence[Mapping[str, Any]]) -> str:
    imgs = "\n".join(f"- {p}" for p in images) or "- (no crop; page image unavailable)"
    names = unit.get("iupac_names") or []
    anchors = _p6_anchor_context(unit, units)
    ctx = {
        "label": unit.get("label"), "graph_id": unit.get("graph_id"), "arrow_id": unit.get("arrow_id"),
        "step_index": unit.get("step_index"), "scheme_topology": unit.get("scheme_topology"),
        "product_node_ids": unit.get("product_node_ids"), "reactant_node_ids": unit.get("reactant_node_ids"),
        "product_label": unit.get("product_label"), "reactant_labels": unit.get("reactant_labels"),
        "via_node_ids": unit.get("via_node_ids"), "provenance_hint": unit.get("provenance_hint"),
        "drawn_product": unit.get("drawn_product"), "conditions": unit.get("conditions"), "yield_raw": unit.get("yield_raw"),
        "anchor_hints": unit.get("anchor_hints") or [], "anchor_labels": unit.get("anchor_labels") or [],
    }
    return (
        f"You are {SUBAGENTS['agent2_structure_plan']}, a DSH native MULTIMODAL subagent for paper {paper}, label {unit.get('label')!r} "
        f"(product label {unit.get('product_label')!r}), round_id={round_id}, page {unit.get('page')}.\n"
        "P6 reaction-graph context:\n" + json.dumps(ctx, ensure_ascii=False, indent=1) + "\n"
        "Images (clean crop first, then page):\n" + imgs + "\n"
        f"Known systematic names: {names or 'none'}.\n"
        f"Already VERIFIED_DRAWN/INFERRED_BRIDGED anchors in this paper graph (use them for anchor propagation): {json.dumps(anchors, ensure_ascii=False)[:6000]}\n"
        "P6 rules (Anchored derivation + deterministic gates):\n"
        "  - You MAY (and for multi-step routes SHOULD) propose a chemically reasoned structure from anchors/conditions; prohibition is on unverified hand-written SMILES, not on chemical reasoning.\n"
        "  - Use verify-chem for every product and reactant; reactant_smiles is REQUIRED. First inherit shared reactants (reactant_labels) then infer missing substrates from the scheme/crop/product; never leave a drawn substrate out.\n"
        "  - For a drawn product submit provenance_tier='VERIFIED_DRAWN': render a Ketcher side-by-side compare image (render-mol --renderer ketcher with compare_crop); HRMS match (when available) + visual MATCH are deterministic gates.\n"
        "  - For a genuinely undrawn product/intermediate set provenance_tier='INFERRED_BRIDGED' only when you can close the loop: derivation must include anchor_labels (>=2 existing VERIFIED_DRAWN anchors), rationale, steps, and a bridge closure "
        "(bridge_terminal_smiles + bridge_target_smiles, or bridge_target_smiles/bridge_target_label). The commit re-runs bridge-check; canonical SMILES with stereochemistry must be 100% identical (a stereo mismatch is rejected). No compare image is required for an undrawn node.\n"
        "  - Use provenance_tier='INFERRED_SINGLE' when only one anchor supports the structure and no endpoint closure exists: include derivation.anchor_labels (>=1) + rationale; it stays yellow for sampling and never counts as correct.\n"
        "  - check-hrms MISMATCH now returns formula_delta exact element differences + chemistry hints; feed those into your repair instead of guessing. Use formula-delta and bridge-check tools on ambiguous cases. "
        "For common protecting-group abbreviations use 'python -m chemex.tool_cli abbrev-library' before asking verify-chem with abbrev specs (NAME=*FRAGMENT); never guess an abbreviation expansion.\n"
        "  - If the crop is incomplete or mis-anchored, set suggested_action='RECROP' with recrop_bbox_pdf_points. If the graph edge is truly not a reaction, use suggested_action='NOT_A_REACTION' and gap_codes so the topology is sent back rather than fabricating.\n"
        "Required JSON schema (add provenance_tier and derivation; remove placeholders):\n" + json.dumps(template, ensure_ascii=False, indent=1) + "\n"
        + _commit_tail(paper, payload_path)
    )

def _prompt_visual(paper: str, unit: Mapping[str, Any], compare_image: str, payload_path: str,
                   template: Mapping[str, Any], round_id: int) -> str:
    return (
        f"You are {SUBAGENTS['agent2_visual_review']}, a DSH native MULTIMODAL subagent for paper {paper}, label {unit.get('label')!r}, "
        f"round_id={round_id}. View this Ketcher side-by-side image (left = original crop, right = rendered candidate):\n- {compare_image}\n"
        f"Candidate canonical SMILES (tool-verified): {unit.get('product_smiles')}\n"
        "Check scaffold, substituents, bond orders, stereochemistry and crop completeness. Return verdict MATCH or MISMATCH; "
        "list issues; suggest_action NONE | RECROP | REPAIR_STRUCTURE; if the crop is incomplete give recrop_bbox_pdf_points (PDF points). "
        "Do not write or edit SMILES in this review; a MISMATCH is routed to the repair/recrop loop (max_repair=2).\n"
        "Required JSON schema:\n" + json.dumps(template, ensure_ascii=False, indent=1) + "\n"
        + _commit_tail(paper, payload_path)
    )


def _prompt_recrop(paper: str, unit: Mapping[str, Any], images: Sequence[str], payload_path: str,
                   template: Mapping[str, Any], round_id: int) -> str:
    imgs = "\n".join(f"- {p}" for p in images) or "- (page image unavailable)"
    return (
        f"You are {SUBAGENTS['recrop']}, a DSH native MULTIMODAL subagent for paper {paper}, label {unit.get('label')!r}, round_id={round_id}. "
        "The previous crop was judged incomplete or mis-anchored. View the images and identify a tighter single-molecule bounding box "
        "in PDF points (x0,y0,x1,y1, top-left origin) for the product structure:\n" + imgs + "\n"
        "Return bbox_pdf_points (and optional zoom) and a short reason. Alternatively, if the main agent already rendered a tighter crop, "
        "give its existing crop_path. Do not output SMILES; the next structure task will re-read the recropped image.\n"
        "Required JSON schema:\n" + json.dumps(template, ensure_ascii=False, indent=1) + "\n"
        + _commit_tail(paper, payload_path)
    )


def _prompt_audit(paper: str, summary: Mapping[str, Any], review_packets_path: str, payload_path: str,
                  template: Mapping[str, Any]) -> str:
    return (
        f"You are {SUBAGENTS['audit']}, a DSH native reasoning subagent for paper {paper}. Review the compact ledger summary and "
        "review packets; do not read whole PDFs unless needed. Produce findings[] (label, kind: ok|warn|conflict|gap, detail) and "
        "dispatch[] (label, action: none|reread_text|read_table|repair_structure|recrop|flag, reason). "
        "Never confirm human review, never mark human_confirmed, never write production DB; human confirmation happens only in the "
        "loopback review workbench. This audit only reports gaps/conflicts and whether anything needs to be sent back.\n"
        f"Review packets: {review_packets_path}\n"
        "Ledger summary:\n" + json.dumps(summary, ensure_ascii=False, indent=1)[:12000] + "\n"
        "Required JSON schema:\n" + json.dumps(template, ensure_ascii=False, indent=1) + "\n"
        + _commit_tail(paper, payload_path)
    )


def _next_seq(tasks: Sequence[Mapping[str, Any]]) -> int:
    return max([int(t.get("seq") or 0) for t in tasks] + [0]) + 1


def _task_id(paper: str, kind: str, key: str | None, round_id: int = 1) -> str:
    return f"{paper}.{kind}.{_slug(key or 'paper')}.r{int(round_id)}"


def _task_exists(tasks: Sequence[Mapping[str, Any]], kind: str, *, label: str | None = None, table_id: str | None = None,
                 unit_uid: str | None = None, round_id: int | None = None) -> bool:
    for t in tasks:
        if t.get("kind") != kind:
            continue
        if label is not None and t.get("label") != label:
            continue
        if table_id is not None and t.get("table_id") != table_id:
            continue
        if unit_uid is not None and t.get("unit_uid") != unit_uid:
            continue
        if round_id is not None and int(t.get("round_id") or 1) != int(round_id):
            continue
        return True
    return False


def _open_task(tasks: Sequence[Mapping[str, Any]], kind: str, *, label: str | None = None, table_id: str | None = None,
               unit_uid: str | None = None, round_id: int | None = None) -> dict[str, Any] | None:
    for t in tasks:
        if t.get("status") != "open" or t.get("kind") != kind:
            continue
        if label is not None and t.get("label") != label:
            continue
        if table_id is not None and t.get("table_id") != table_id:
            continue
        if unit_uid is not None and t.get("unit_uid") != unit_uid:
            continue
        if round_id is not None and int(t.get("round_id") or 1) != int(round_id):
            continue
        return t
    return None


def _create_task(conn: sqlite3.Connection, paper: str, tasks: list[dict[str, Any]], state_dir: Path, *,
                 kind: str, label: str | None = None, unit_uid: str | None = None, doc_id: str | None = None,
                 page: int | None = None, round_id: int = 1, table_id: str | None = None,
                 prompt: str = "", image_paths: Sequence[str] | None = None, target: Mapping[str, Any] | None = None,
                 task_id: str | None = None) -> dict[str, Any]:
    tid = task_id or _task_id(paper, kind, label or table_id or "paper", round_id)
    existing = next((t for t in tasks if t.get("task_id") == tid), None)
    if existing is not None:
        return existing
    payload_dir = state_dir / "payloads"
    payload_dir.mkdir(parents=True, exist_ok=True)
    payload_path = str((payload_dir / f"{tid}.json").resolve())
    now = _utc_now()
    task = {
        "task_id": tid, "paper": paper, "seq": _next_seq(tasks), "kind": kind, "status": "open",
        "label": label, "unit_uid": unit_uid, "doc_id": doc_id, "page": page, "round_id": int(round_id),
        "table_id": table_id, "expected_payload_kind": EXPECTED_PAYLOAD[kind], "prompt": prompt,
        "image_paths": [str(p) for p in (image_paths or []) if p], "payload_path": payload_path,
        "target": dict(target or {}), "result": None, "payload_sha256": None,
        "created_at": now, "committed_at": None, "updated_at": now,
    }
    tasks.append(task)
    _save_task(conn, paper, task)
    return task


def _task_public(task: Mapping[str, Any], unit: Mapping[str, Any] | None = None) -> dict[str, Any]:
    kind = str(task["kind"])
    out: dict[str, Any] = {
        "task_id": task["task_id"], "kind": kind, "paper": task["paper"],
        "subagent": SUBAGENTS.get(kind, "chemex-subagent"),
        "expected_payload_kind": task.get("expected_payload_kind") or EXPECTED_PAYLOAD.get(kind),
        "label": task.get("label"), "unit_uid": task.get("unit_uid"),
        "doc_id": task.get("doc_id"), "page": task.get("page"), "round_id": int(task.get("round_id") or 1),
        "image_paths": list(task.get("image_paths") or []),
        "payload_path": task.get("payload_path"), "prompt": task.get("prompt") or "",
        "dispatch": (
            f"Dispatch DSH native subagent role '{SUBAGENTS.get(kind, 'chemex-subagent')}' "
            + ("with the listed image_paths " if task.get("image_paths") else "")
            + f"and save its structured JSON answer to {task.get('payload_path')}; then commit via "
            f"chemex skill-commit --paper {task['paper']} --payload {task.get('payload_path')}. "
            "Do NOT call any HTTP VLM endpoint."
        ),
    }
    if unit is not None:
        out["labels"] = list(unit.get("labels") or [])
        out["aliases"] = list(unit.get("aliases") or [])
    if task.get("table_id"):
        out["table_id"] = task["table_id"]
    target = task.get("target") or {}
    if target.get("text_paths"):
        out["text_paths"] = list(target["text_paths"])
    if target.get("compare_image"):
        out["compare_image"] = target["compare_image"]
    if target.get("recrop_bbox_pdf_points"):
        out["recrop_bbox_pdf_points"] = target["recrop_bbox_pdf_points"]
    if target.get("expected_rows") is not None:
        out["expected_rows"] = target["expected_rows"]
    if target.get("caption"):
        out["caption"] = target["caption"]
    return out


def _register_failure(unit: dict[str, Any], meta: dict[str, Any], reason: str, *, suggested_action: str | None = None,
                      recrop_hint: Any = None, detail: Mapping[str, Any] | None = None) -> str:
    """Apply repair budget to a failed structure/HRMS/visual attempt. Returns 'retry' or 'terminal'."""
    limits = meta.get("limits") or DEFAULT_LIMITS
    max_repair = int(limits.get("max_repair", MAX_REPAIR))
    max_rounds = int(limits.get("max_macro_rounds", MAX_MACRO_ROUNDS))
    now = _utc_now()
    entry = {"round_id": int(unit.get("round_id") or 1), "repair_count": int(unit.get("repair_count") or 0),
             "reason": reason, "suggested_action": suggested_action, "detail": dict(detail or {}), "at": now,
             "candidate_smiles": unit.get("product_smiles"), "compare_image": unit.get("compare_image"),
             "hrms_status": unit.get("hrms_status"), "visual_state": unit.get("visual_state")}
    unit.setdefault("repair_history", []).append(entry)
    can_retry = int(unit.get("repair_count") or 0) < max_repair and int(unit.get("round_id") or 1) < max_rounds
    if not can_retry:
        unit["status"] = "needs_review"
        unit["stop_reason"] = f"repair_budget_exhausted:{reason}" if reason else "repair_budget_exhausted"
        unit["pending_action"] = None
        unit["review_packet"] = _review_packet({**unit, "paper_id": meta.get("paper_id")}, unit["stop_reason"])
        if reason == "HRMS_MISMATCH":
            unit["hrms_state"] = "conflict"; unit["hrms_status"] = unit["hrms_status"] or "MISMATCH"
        elif reason == "VISUAL_MISMATCH":
            unit["visual_state"] = "conflict"
        return "terminal"
    unit["repair_count"] = int(unit.get("repair_count") or 0) + 1
    unit["round_id"] = int(unit["repair_count"]) + 1
    unit["status"] = "repair_pending"
    unit["stop_reason"] = f"repair:{reason}"
    unit["review_packet"] = None
    if suggested_action == "RECROP":
        unit["pending_action"] = "recrop"
        if recrop_hint is not None:
            unit["repair_history"][-1]["recrop_hint"] = recrop_hint
    else:
        unit["pending_action"] = "structure"
    return "retry"


def _converge(unit: dict[str, Any]) -> None:
    unit["status"] = "converged"
    unit["stop_reason"] = "no_action"
    unit["pending_action"] = None
    unit["refresh_required"] = False
    unit["review_packet"] = None
    if unit.get("structure_state") == "verified" and unit.get("visual_state") not in {"verified", "seeded", "not_applicable"}:
        unit["visual_state"] = "verified"


def _check_unit_hrms(unit: dict[str, Any], meta: dict[str, Any]) -> str | None:
    """Run deterministic check-hrms when both target and canonical structure exist.

    Returns 'match' | 'mismatch' | None.  Mutates hrms fields only; caller handles
    finalisation / repair budget.
    """
    target = unit.get("hrms_target") or (meta.get("hrms_targets") or {}).get(unit.get("label") or "")
    if not isinstance(target, Mapping) or target.get("observed_mz") is None or not unit.get("product_smiles"):
        return None
    target = dict(target)
    target.setdefault("ppm_tol", 5.0)
    if target.get("adduct") in (None, ""):
        target["adduct"] = "[M+H]+"
    unit["hrms_target"] = target
    try:
        res = _check_hrms(str(unit["product_smiles"]), target)
    except SkillError as exc:
        unit["hrms_result"] = {"status": "ERROR", "error_code": exc.code, "message": exc.message}
        unit["hrms_status"] = "ERROR"
        unit["hrms_state"] = "conflict"
        return "mismatch"
    unit["hrms_result"] = dict(res)
    unit["hrms_status"] = str(res.get("status") or "MISMATCH")
    unit["hrms_state"] = "verified" if unit.get("hrms_status") == "MATCH" else "conflict"
    return "match" if unit.get("hrms_status") == "MATCH" else "mismatch"


def _finalize_unit(unit: dict[str, Any], meta: dict[str, Any]) -> None:
    """Decide next status for a unit after structure / visual / HRMS updates."""
    if unit.get("status") in TERMINAL_STATUSES:
        return
    if unit.get("structure_state") != "verified" or not unit.get("product_smiles"):
        return
    if meta.get("engine_version") == P6_ENGINE:
        tier = unit.get("provenance_tier")
        if tier == p6_graph.TIER_SINGLE:
            return  # yellow, terminal needs_review with review_packet already set
        if tier == p6_graph.TIER_BRIDGED:
            bridge = unit.get("bridge_check") or {}
            if not bridge.get("closed"):
                return
            if unit.get("hrms_state") == "conflict":
                _register_failure(unit, meta, "HRMS_MISMATCH", suggested_action="REPAIR_STRUCTURE")
                return
            if unit.get("reactant_smiles"):
                unit["verification_strength"] = "bridge_closed" + ("+hrms" if unit.get("hrms_state") == "verified" else "")
                _converge(unit)
            return
        if tier != p6_graph.TIER_VERIFIED:
            return
        if unit.get("legacy_cache"):
            return
        if unit.get("visual_state") == "conflict":
            return
        if unit.get("visual_state") not in {"verified"}:
            if unit.get("compare_image"):
                unit["status"] = "awaiting_visual_review"; unit["stop_reason"] = "awaiting_visual_review"
            return
        if unit.get("hrms_state") == "verified":
            if unit.get("reactant_smiles"):
                unit["verification_strength"] = "visual+hrms"
                _converge(unit)
            return
        if unit.get("hrms_state") == "conflict":
            if unit.get("hrms_status") in {"ERROR"}:
                _register_failure(unit, meta, "HRMS_CHECK_FAILED")
            else:
                _register_failure(unit, meta, "HRMS_MISMATCH", suggested_action="REPAIR_STRUCTURE")
            return
        target = unit.get("hrms_target") or (meta.get("hrms_targets") or {}).get(unit.get("label") or "")
        if isinstance(target, Mapping) and target.get("observed_mz") is not None:
            outcome = _check_unit_hrms(unit, meta)
            if outcome == "match":
                if unit.get("reactant_smiles"):
                    unit["verification_strength"] = "visual+hrms"
                    _converge(unit)
                return
            _register_failure(unit, meta, "HRMS_MISMATCH", suggested_action="REPAIR_STRUCTURE")
            return
        tp = meta.get("text_prior") or {}
        if not tp.get("committed") and _text_paths_from_meta(meta):
            unit["status"] = "awaiting_hrms"; unit["stop_reason"] = "awaiting_hrms_target"
            return
        if unit.get("visual_state") == "verified" and unit.get("reactant_smiles"):
            unit["verification_strength"] = "visual_only"
            _converge(unit)
            return
        _register_failure(unit, meta, "HRMS_TARGET_MISSING", suggested_action="REPAIR_STRUCTURE")
        return
    if unit.get("visual_state") == "conflict":
        return
    if unit.get("visual_state") not in {"verified"}:
        if unit.get("compare_image"):
            unit["status"] = "awaiting_visual_review"; unit["stop_reason"] = "awaiting_visual_review"
        return
    if unit.get("hrms_state") == "verified":
        if unit.get("reactant_smiles"):
            _converge(unit)
        return
    if unit.get("hrms_state") == "conflict":
        if unit.get("hrms_status") in {"ERROR"}:
            _register_failure(unit, meta, "HRMS_CHECK_FAILED")
        else:
            _register_failure(unit, meta, "HRMS_MISMATCH", suggested_action="REPAIR_STRUCTURE")
        return
    target = unit.get("hrms_target") or (meta.get("hrms_targets") or {}).get(unit.get("label") or "")
    if isinstance(target, Mapping) and target.get("observed_mz") is not None:
        outcome = _check_unit_hrms(unit, meta)
        if outcome == "match":
            if unit.get("reactant_smiles"):
                _converge(unit)
            return
        _register_failure(unit, meta, "HRMS_MISMATCH", suggested_action="REPAIR_STRUCTURE")
        return
    tp = meta.get("text_prior") or {}
    if not tp.get("committed") and _text_paths_from_meta(meta):
        unit["status"] = "awaiting_hrms"; unit["stop_reason"] = "awaiting_hrms_target"
        return
    _register_failure(unit, meta, "HRMS_TARGET_MISSING", suggested_action="REPAIR_STRUCTURE")


def _plan_tasks(conn: sqlite3.Connection, meta: dict[str, Any], units: list[dict[str, Any]], state_dir: Path,
                workspace: Path) -> dict[str, Any]:
    """Create any missing open tasks from current unit/family state (idempotent)."""
    paper = meta["paper_id"]
    tasks = _load_tasks(conn, paper)
    created: list[str] = []
    changed_units: set[str] = set()
    text_paths = _text_paths_from_meta(meta)
    tp = meta.get("text_prior") or {}
    engine = str(meta.get("engine_version") or "p5")
    unit_by_uid = {u["unit_uid"]: u for u in units}

    def _page_img(u: Mapping[str, Any], zoom: float = 2.0) -> str | None:
        return _ensure_page_image(meta, state_dir, u.get("doc_id"), u.get("page"), zoom=zoom)

    if engine == P6_ENGINE:
        # Refresh prompts of still-open P6 structure tasks so newly verified anchors
        # (VERIFIED_DRAWN / closed INFERRED_BRIDGED) become visible to the next worker.
        for t in tasks:
            if t.get("status") != "open" or t.get("kind") != "agent2_structure_plan" or not t.get("unit_uid"):
                continue
            u = unit_by_uid.get(t.get("unit_uid"))
            if u is None or u.get("status") not in {"pending", "repair_pending", "awaiting_visual_review"}:
                continue
            try:
                new_prompt = _prompt_structure_p6(paper, u, list(t.get("image_paths") or []), t.get("task_id") or "",
                                                  t.get("payload_path") or "", _payload_template("agent2_structure_result", paper, t.get("task_id") or "", u.get("label"), int(t.get("round_id") or 1)),
                                                  int(t.get("round_id") or 1), units)
            except Exception:
                continue
            if new_prompt != t.get("prompt"):
                t["prompt"] = new_prompt
                _save_task(conn, paper, t)
    for _pass in range(5):
        progressed = False
        if engine == P6_ENGINE and not meta.get("p6_graphs_committed") and not _task_exists(tasks, "agent1_graph_survey"):
            page_images = [p for p in (meta.get("agent1_page_images") or []) if Path(str(p)).is_file()]
            archived = list((meta.get("p5_seed_archive") or {}).get("labels") or [])
            tid = _task_id(paper, "agent1_graph_survey", "paper", 1)
            payload_path = str((state_dir / "payloads" / f"{tid}.json").resolve())
            template = _payload_template("reaction_graph", paper, tid)
            prompt = _prompt_graph_survey(paper, page_images, archived, tid, payload_path, template)
            t = _create_task(conn, paper, tasks, state_dir, kind="agent1_graph_survey", label=None, round_id=1,
                             prompt=prompt, image_paths=page_images,
                             target={"doc_id": next((d.get("doc_id") for d in meta.get("documents") or [] if d.get("doc_type") == "main"), None),
                                     "page": 1, "image_paths": page_images, "archived_labels": archived,
                                     "scheme_ids": archived}, task_id=tid)
            created.append(t["task_id"]); progressed = True
        has_nonterminal = any(u.get("status") not in TERMINAL_STATUSES for u in units)
        pending_table = any(f.get("kind") in {"scope_table", "table"} and f.get("read_status") == "pending" for f in (meta.get("families") or []))
        if not tp.get("committed") and text_paths and (has_nonterminal or pending_table) and not _task_exists(tasks, "agent3_text_prior"):
            tid = _task_id(paper, "agent3_text_prior", "paper", 1)
            payload_path = str((state_dir / "payloads" / f"{tid}.json").resolve())
            template = _payload_template("agent3_text_prior", paper, tid)
            labels = [u.get("label") for u in units if u.get("label")]
            prompt = _prompt_text_prior(paper, text_paths, labels, tid, payload_path, template)
            t = _create_task(conn, paper, tasks, state_dir, kind="agent3_text_prior", label=None, doc_id=None, page=None, round_id=1,
                             prompt=prompt, image_paths=[], target={"text_paths": [x["text_path"] for x in text_paths]}, task_id=tid)
            created.append(t["task_id"]); progressed = True
        for fam in meta.get("families") or []:
            if fam.get("kind") not in {"scope_table", "table"} or fam.get("read_status") in {"read", "seeded"}:
                continue
            tid_table = str(fam.get("table_id") or "")
            if not tid_table or _task_exists(tasks, "agent2_table_read", table_id=tid_table):
                continue
            if not fam.get("image_paths"):
                img = _ensure_page_image(meta, state_dir, fam.get("doc_id"), fam.get("page"), zoom=2.0)
                if img:
                    fam["image_paths"] = [img]
            tid = _task_id(paper, "agent2_table_read", tid_table, 1)
            payload_path = str((state_dir / "payloads" / f"{tid}.json").resolve())
            template = _payload_template("agent2_table_read", paper, tid, table_id=tid_table)
            prompt = _prompt_table_read(paper, fam, tid, payload_path, template)
            t = _create_task(conn, paper, tasks, state_dir, kind="agent2_table_read", label=None, doc_id=fam.get("doc_id"),
                             page=fam.get("page"), round_id=1, table_id=tid_table, prompt=prompt,
                             image_paths=fam.get("image_paths") or [], target={"table_id": tid_table, "caption": fam.get("caption"),
                                                                                "expected_rows": fam.get("expected_units")}, task_id=tid)
            created.append(t["task_id"]); progressed = True
        for u in sorted(units, key=lambda x: (int(x.get("page") or 0), str(x.get("label") or x["unit_uid"]))):
            uid = u["unit_uid"]
            status = u.get("status")
            if status in TERMINAL_STATUSES:
                continue
            label = u.get("label") or uid
            if status in {"pending", "repair_pending"}:
                if u.get("pending_action") == "recrop":
                    if not _open_task(tasks, "recrop", unit_uid=uid, round_id=u.get("round_id")):
                        images: list[str] = []
                        crop = _resolve_asset(u.get("crop_path"), workspace, state_dir)
                        if crop: images.append(crop)
                        page_img = _page_img(u, 1.25) or _page_img(u, 2.0)
                        if page_img and page_img not in images: images.append(page_img)
                        rnd = int(u.get("round_id") or 1)
                        tid = _task_id(paper, "recrop", label, rnd)
                        payload_path = str((state_dir / "payloads" / f"{tid}.json").resolve())
                        template = _payload_template("recrop_result", paper, tid, label, rnd)
                        hint = None
                        for h in reversed(u.get("repair_history") or []):
                            if isinstance(h, Mapping) and h.get("recrop_hint") is not None:
                                hint = h["recrop_hint"]; break
                        target = {"recrop_bbox_pdf_points": hint} if hint is not None else {}
                        t = _create_task(conn, paper, tasks, state_dir, kind="recrop", label=label, unit_uid=uid,
                                         doc_id=u.get("doc_id"), page=u.get("page"), round_id=rnd,
                                         prompt=_prompt_recrop(paper, u, images, payload_path, template, rnd),
                                         image_paths=images, target=target, task_id=tid)
                        created.append(t["task_id"]); progressed = True
                else:
                    if not _open_task(tasks, "agent2_structure_plan", unit_uid=uid, round_id=u.get("round_id")):
                        images = []
                        crop = _resolve_asset(u.get("crop_path"), workspace, state_dir)
                        if crop: images.append(crop)
                        page_img = _page_img(u, 2.0) or _page_img(u, 1.25)
                        if page_img and page_img not in images: images.append(page_img)
                        if not images:
                            meta.setdefault("warnings", []).append(f"NO_IMAGES_FOR_STRUCTURE:{label}")
                        rnd = int(u.get("round_id") or 1)
                        tid = _task_id(paper, "agent2_structure_plan", label, rnd)
                        payload_path = str((state_dir / "payloads" / f"{tid}.json").resolve())
                        template = _payload_template("agent2_structure_result", paper, tid, label, rnd)
                        prompt_s = (_prompt_structure_p6(paper, u, images, tid, payload_path, template, rnd, units)
                                    if engine == P6_ENGINE else _prompt_structure(paper, u, images, tid, payload_path, template, rnd))
                        t = _create_task(conn, paper, tasks, state_dir, kind="agent2_structure_plan", label=label, unit_uid=uid,
                                         doc_id=u.get("doc_id"), page=u.get("page"), round_id=rnd,
                                         prompt=prompt_s,
                                         image_paths=images, target={"unit_uid": uid, "labels": list(u.get("aliases") or []),
                                                                     "round_id": rnd, "crop_path": crop,
                                                                     "graph_id": u.get("graph_id"), "arrow_id": u.get("arrow_id"),
                                                                     "provenance_hint": u.get("provenance_hint")}, task_id=tid)
                        created.append(t["task_id"]); progressed = True
            elif status == "awaiting_visual_review":
                compare = _resolve_asset(u.get("compare_image"), workspace, state_dir)
                if not compare:
                    _register_failure(u, meta, "COMPARE_IMAGE_MISSING")
                    changed_units.add(uid); progressed = True
                    continue
                if not _open_task(tasks, "agent2_visual_review", unit_uid=uid, round_id=u.get("round_id")):
                    rnd = int(u.get("round_id") or 1)
                    tid = _task_id(paper, "agent2_visual_review", label, rnd)
                    payload_path = str((state_dir / "payloads" / f"{tid}.json").resolve())
                    template = _payload_template("agent2_visual_review", paper, tid, label, rnd)
                    t = _create_task(conn, paper, tasks, state_dir, kind="agent2_visual_review", label=label, unit_uid=uid,
                                     doc_id=u.get("doc_id"), page=u.get("page"), round_id=rnd,
                                     prompt=_prompt_visual(paper, u, compare, payload_path, template, rnd),
                                     image_paths=[compare], target={"compare_image": compare, "unit_uid": uid}, task_id=tid)
                    created.append(t["task_id"]); progressed = True
            elif status == "awaiting_hrms":
                open_tp = _open_task(tasks, "agent3_text_prior")
                tp_possible = bool(text_paths) and (open_tp is not None or not _task_exists(tasks, "agent3_text_prior"))
                if tp_possible:
                    continue
                before = (u.get("status"), u.get("hrms_status"), u.get("round_id"))
                _finalize_unit(u, meta)
                if (u.get("status"), u.get("hrms_status"), u.get("round_id")) != before:
                    changed_units.add(uid); progressed = True
            else:
                u["status"] = "needs_review"; u["stop_reason"] = f"unknown_status:{status}"
                u["review_packet"] = _review_packet({**u, "paper_id": paper}, u["stop_reason"])
                changed_units.add(uid); progressed = True
        if not progressed:
            break
    for uid in changed_units:
        u = unit_by_uid.get(uid)
        if u is not None:
            _save_unit(conn, paper, u)
    all_terminal = all(u.get("status") in TERMINAL_STATUSES for u in units)
    audit = meta.get("audit") or {}
    if units and all_terminal and not audit.get("committed"):
        if not _task_exists(tasks, "audit") and not _open_task(tasks, "audit"):
            summary = _compute_summary(meta, units, tasks)
            _write_review_packets(meta, units, state_dir)
            packets_path = str((state_dir / "review_packets.json").resolve())
            tid = _task_id(paper, "audit", "paper", 1)
            payload_path = str((state_dir / "payloads" / f"{tid}.json").resolve())
            template = _payload_template("audit", paper, tid)
            prompt = _prompt_audit(paper, summary, packets_path, payload_path, template)
            t = _create_task(conn, paper, tasks, state_dir, kind="audit", label=None, round_id=1, prompt=prompt,
                             image_paths=[], target={"review_packets_path": packets_path}, task_id=tid)
            created.append(t["task_id"])
    return {"created": created, "tasks": tasks}


# ---------------------------------------------------------------------------
# Summaries / phases / artifacts
# ---------------------------------------------------------------------------
def _compute_summary(meta: Mapping[str, Any], units: Sequence[Mapping[str, Any]], tasks: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    open_tasks = [t for t in tasks if t.get("status") == "open"]
    audit = meta.get("audit") or {}
    by_status: dict[str, int] = {}
    for u in units:
        s = str(u.get("status") or "pending")
        by_status[s] = by_status.get(s, 0) + 1
    missing_by_unit: dict[str, list[str]] = {}
    for u in units:
        ms = _unit_missing_slots(u)
        if ms:
            missing_by_unit[str(u.get("label") or u.get("unit_uid"))] = ms
    counts = {
        "units_total": len(units),
        "passed": by_status.get("converged", 0),
        "converged": by_status.get("converged", 0),
        "needs_review": by_status.get("needs_review", 0),
        "pending": by_status.get("pending", 0),
        "repair_pending": by_status.get("repair_pending", 0),
        "awaiting_visual_review": by_status.get("awaiting_visual_review", 0),
        "awaiting_hrms": by_status.get("awaiting_hrms", 0),
        "other": sum(v for k, v in by_status.items() if k not in {"converged", "needs_review", "pending", "repair_pending", "awaiting_visual_review", "awaiting_hrms"}),
        "missing_slots": sorted({s for ms in missing_by_unit.values() for s in ms}),
        "missing_slots_by_unit": missing_by_unit,
        "missing_reactant_smiles": sorted(str(u.get("label") or u.get("unit_uid")) for u in units if not u.get("reactant_smiles")),
        "hrms_conflicts": sum(1 for u in units if str(u.get("hrms_status") or "").upper() in {"MISMATCH", "ERROR"} or u.get("hrms_state") == "conflict"),
        "visual_conflicts": sum(1 for u in units if u.get("visual_state") == "conflict"),
        "review_packets": sum(1 for u in units if u.get("review_packet")),
        "pending_tasks": len(open_tasks),
        "open_tasks": len(open_tasks),
        "open_task_kinds": {k: sum(1 for t in open_tasks if t.get("kind") == k) for k in sorted({str(t.get("kind")) for t in open_tasks})},
        "refresh_pending": sum(1 for u in units if u.get("refresh_required") and u.get("status") not in TERMINAL_STATUSES),
        "audit_committed": bool(audit.get("committed")),
        "audit_findings": len(audit.get("findings") or []),
        "audit_dispatch": len(audit.get("dispatch") or []),
        "hrms_verified": sum(1 for u in units if u.get("hrms_state") == "verified"),
        "structures_verified": sum(1 for u in units if u.get("structure_state") == "verified"),
        "reactants_present": sum(1 for u in units if u.get("reactant_smiles")),
    }
    if meta.get("engine_version") == P6_ENGINE:
        tier_counts = {t: 0 for t in p6_graph.TIERS}
        topo_counts = {t: 0 for t in p6_graph.TOPOLOGIES}
        for u in units:
            tier_counts[str(u.get("provenance_tier") or p6_graph.TIER_UNRESOLVED)] = tier_counts.get(str(u.get("provenance_tier") or p6_graph.TIER_UNRESOLVED), 0) + 1
            topo_counts[str(u.get("scheme_topology") or "unknown")] = topo_counts.get(str(u.get("scheme_topology") or "unknown"), 0) + 1
        graphs = list(meta.get("reaction_graphs") or [])
        graph_topo_counts = {t: 0 for t in p6_graph.TOPOLOGIES}
        for g in graphs:
            tt = str(g.get("topology") or "unknown")
            graph_topo_counts[tt] = graph_topo_counts.get(tt, 0) + 1
        has_si = any(str(d.get("doc_type") or "") == "si" for d in (meta.get("documents") or []))
        outcome_counts = {o: 0 for o in p6_graph.OUTCOMES}
        for u in units:
            o = str(u.get("reaction_outcome") or "formed")
            outcome_counts[o] = outcome_counts.get(o, 0) + 1
        via_short_units = [u for u in units if u.get("via_node_ids") or int((u.get("derivation") or {}).get("skipped_steps") or 0) > 0]
        stereo_done = sum(1 for u in units if isinstance(u.get("stereo_audit"), Mapping) and bool(u.get("stereo_audit")))
        lights = {"GREEN": 0, "YELLOW": 0, "RED": 0}
        from . import p6c_triage as _tri
        from collections import Counter
        classified = [_tri.classify_unit(u, meta) for u in units]
        statuses = Counter(item["hrms_status"] for item in classified if has_si and item["forward"])
        for item in classified:
            lights[item["light"]] += 1
        matches = statuses[_tri.HRMS_MATCH]
        reported = matches + statuses[_tri.HRMS_MISMATCH] + statuses[_tri.HRMS_UNBOUND]
        counts.update({
            "engine_version": P6_ENGINE,
            "p6c_mode": bool(meta.get("p6c_mode")),
            "provenance_tiers": tier_counts,
            "scheme_topologies": graph_topo_counts,
            "unit_topologies": topo_counts,
            "legacy_cache_units": sum(1 for u in units if p6_graph.is_legacy_cache_unit(u)),
            "legacy_cache_reused": sum(1 for u in units if p6_graph.is_legacy_cache_unit(u)),
            "reaction_outcome_counts": outcome_counts,
            "step_verify_passed_units": sum(1 for u in units if (u.get("step_verify") or {}).get("passed") is True),
            "step_verify_failed_units": sum(1 for u in units if (u.get("step_verify") or {}).get("passed") is False),
            "stereo_flag_units": sum(1 for u in units if u.get("stereo_flag") or (u.get("stereo_audit") or {}).get("stereo_flag")),
            "stereo_audit_done_units": stereo_done,
            "si_hrms_eligible_units": reported,
            "si_hrms_bound_units": matches,
            "hrms_not_reported_units": statuses[_tri.HRMS_NOT_REPORTED],
            "hrms_unbound_units": statuses[_tri.HRMS_UNBOUND],
            "reported_hrms_bind_rate": matches / reported if reported else None,
            "global_hrms_coverage": sum(it["hrms_status"] == _tri.HRMS_MATCH for it in classified) / len(units) if units else None,
            "via_shortcut_units": len(via_short_units),
            "skipped_steps_remaining": sum(int((u.get("derivation") or {}).get("skipped_steps") or 0) for u in units),
            "triage_lights": lights,
            "reaction_graphs_total": len(graphs),
            "not_applicable_graphs": sum(1 for g in graphs if g.get("topology") == p6_graph.TOPOLOGY_NOT_APPLICABLE),
            "deduplicated_graphs": sum(1 for g in graphs if g.get("deduplicated")),
            "applicable_reaction_edges": sum(len(g.get("unit_uids") or []) for g in graphs if g.get("applicable") and not g.get("deduplicated")),
            "m4_frozen": not (meta.get("p6_gate") or {}).get("manual_review_unlocked", False),
            "manual_review_unlocked": bool((meta.get("p6_gate") or {}).get("manual_review_unlocked")),
        })
    return counts


def _compute_phase(meta: Mapping[str, Any], units: Sequence[Mapping[str, Any]], tasks: Sequence[Mapping[str, Any]]) -> tuple[str, bool, str]:
    """Return (phase, ready_for_human, audit_status)."""
    audit = meta.get("audit") or {}
    open_tasks = [t for t in tasks if t.get("status") == "open"]
    open_non_audit = [t for t in open_tasks if t.get("kind") != "audit"]
    non_terminal = [u for u in units if u.get("status") not in TERMINAL_STATUSES]
    if meta.get("engine_version") == P6_ENGINE:
        audit_state = "committed" if audit.get("committed") else "pending" if units else "not_required"
        if open_non_audit or non_terminal:
            return "work", False, audit_state
        if units and not audit.get("committed"):
            return "work", False, "pending"
        if not (meta.get("p6_gate") or {}).get("manual_review_unlocked"):
            return "frozen_m4", False, audit_state
        return "ready_for_human", True, audit_state
    if open_non_audit or non_terminal:
        return "work", False, ("committed" if audit.get("committed") else "pending" if units else "not_required")
    if units and not audit.get("committed"):
        return "ready_for_human", True, "pending"
    return "ready_for_human", True, ("committed" if audit.get("committed") else "not_required")


def _write_review_packets(meta: Mapping[str, Any], units: Sequence[Mapping[str, Any]], state_dir: Path) -> dict[str, Any]:
    packets = []
    for u in units:
        p = u.get("review_packet")
        if isinstance(p, Mapping) and p:
            pk = dict(p)
            pk.setdefault("label", u.get("label"))
            pk.setdefault("unit_uid", u.get("unit_uid"))
            pk.setdefault("paper_id", meta.get("paper_id"))
            pk.setdefault("status", "needs_review")
            packets.append(pk)
    payload = {"schema": "chemex.p5-review-packets.v1", "paper_id": meta.get("paper_id"),
               "generated_at": _utc_now(), "count": len(packets),
               "note": "Human confirmation happens only in the loopback review workbench; these packets are read-only review inputs.",
               "packets": packets}
    _write_json_atomic(state_dir / "review_packets.json", payload)
    return payload


def _save_state_json(conn: sqlite3.Connection, paper: str, meta: dict[str, Any], state_dir: Path) -> dict[str, Any]:
    units = _load_units(conn, paper)
    tasks = _load_tasks(conn, paper)
    phase, ready, audit_status = _compute_phase(meta, units, tasks)
    summary = _compute_summary(meta, units, tasks)
    meta["phase"] = phase
    meta["audit_status"] = audit_status
    _save_meta(conn, meta)
    conn.commit()
    state = {"schema": SCHEMA, "paper_id": paper, "generated_at": _utc_now(), "phase": phase,
             "ready_for_human": ready, "audit_status": audit_status,
             "engine_version": meta.get("engine_version") or "p5",
             "m4_frozen": bool(meta.get("engine_version") == P6_ENGINE and not (meta.get("p6_gate") or {}).get("manual_review_unlocked")),
             "m4_state": (meta.get("p6_gate") or {}).get("m4_state"),
             "p6_gate": meta.get("p6_gate"),
             "limits": meta.get("limits") or DEFAULT_LIMITS,
             "no_legacy_structure_cache": bool(meta.get("no_legacy_structure_cache")),
             "counts": summary, "units": units,
             "open_tasks": [t for t in tasks if t.get("status") == "open"],
             "tasks_total": len(tasks),
             "meta": {k: meta.get(k) for k in ("seed", "documents", "agent1_page_images", "si_index", "families",
                                               "text_prior", "abbreviations", "hrms_targets", "iupac_by_label",
                                               "audit", "warnings", "audit_status", "phase", "engine_version",
                                               "p6_policy", "p6_gate", "reaction_graphs", "p5_seed_archive")}}
    _write_json_atomic(state_dir / "state.json", state)
    return state


def _next_payload(conn: sqlite3.Connection, paper: str, meta: dict[str, Any], state_dir: Path) -> dict[str, Any]:
    units = _load_units(conn, paper)
    tasks = _load_tasks(conn, paper)
    phase, ready, audit_status = _compute_phase(meta, units, tasks)
    summary = _compute_summary(meta, units, tasks)
    open_tasks = [t for t in tasks if t.get("status") == "open"]
    units_by_uid = {u["unit_uid"]: u for u in units}
    public = [_task_public(t, units_by_uid.get(t.get("unit_uid") or "")) for t in open_tasks]
    batch_id = ("b-" + hashlib.sha256(",".join(t["task_id"] for t in open_tasks).encode("utf-8")).hexdigest()[:12]) if open_tasks else None
    if meta.get("engine_version") == P6_ENGINE and phase == "frozen_m4":
        next_hint = "M4 human review is FROZEN: run p6_acceptance and satisfy all hard gates (>90% structure accuracy, >=95% coverage, >=90% slots, <=5% blind false-pass with n>=20) before unlocking. Do not open loopback batch review or sign human_confirmed."
    elif ready and audit_status == "committed":
        next_hint = "All units are terminal and audit is committed. Human confirmation may happen only in the loopback review workbench; do not auto-confirm or write production."
    elif ready and audit_status == "pending":
        next_hint = "All units are terminal: dispatch the audit subagent, commit its JSON, then hand off to the loopback human review workbench."
    elif ready:
        next_hint = "Ledger is terminal/empty; nothing to dispatch. Human confirmation only in the loopback workbench."
    else:
        next_hint = "Dispatch the listed DSH native subagents (image_paths where present), save JSON to each payload_path, commit each via chemex skill-commit, then call chemex skill-next again."
    return {"ok": True, "schema": SCHEMA, "command": "skill-next", "paper": paper, "phase": phase,
            "ready_for_human": ready, "audit_status": audit_status, "batch_id": batch_id,
            "engine_version": meta.get("engine_version") or "p5",
            "m4_frozen": bool(meta.get("engine_version") == P6_ENGINE and not (meta.get("p6_gate") or {}).get("manual_review_unlocked")),
            "p6_gate": meta.get("p6_gate"),
            "tasks": public, "task_count": len(public), "progress": summary,
            "limits": meta.get("limits") or DEFAULT_LIMITS,
            "no_legacy_structure_cache": bool(meta.get("no_legacy_structure_cache")),
            "review_packets_path": str((state_dir / "review_packets.json").resolve()),
            "next": next_hint}


# ---------------------------------------------------------------------------
# skill-init
# ---------------------------------------------------------------------------
def _inspect_fresh_pdf(pdf: str | Path, si_pdf: str | Path | None, cache_dir: Path) -> dict[str, Any]:
    """Call the shared tool_cli inspect-pdf implementation (Docling cache)."""
    from . import tool_cli
    import argparse as _ap
    ns = _ap.Namespace(pdf=str(pdf), si_pdf=str(si_pdf) if si_pdf else None, cache_dir=str(cache_dir))
    return tool_cli._cmd_inspect(ns)


def skill_init(paper: str, *, workspace: str | Path | None = None, state_root: str | Path | None = None,
               no_legacy_structure_cache: bool = False, force: bool = False,
               inspect_result: Mapping[str, Any] | None = None, p6: bool = False, p6c: bool = False) -> dict[str, Any]:
    """Layer 0: locate PDFs, seed/resume the ledger, build thumbnails/text/SI indexes, plan first tasks."""
    paper = _validate_paper(paper)
    ws = _workspace_root(workspace)
    if p6c and state_root is None:
        state_root = paths.state_root(ws)
    state_root_path = _state_root(ws, state_root)
    if not p6c and state_root_path.is_relative_to(paths.state_root(ws)):
        raise SkillError("P6C_REQUIRED", "The P6-C ledger requires --p6c")
    pdir, db_path = _paper_paths(paper, ws, state_root_path)
    if pdir.exists() and db_path.exists() and not force:
        conn = _connect(db_path)
        try:
            meta = _load_meta(conn, paper)
            if meta is not None:
                units = _load_units(conn, paper)
                tasks = _load_tasks(conn, paper)
                phase, ready, audit_status = _compute_phase(meta, units, tasks)
                summary = _compute_summary(meta, units, tasks)
                note = "existing state reused (idempotent); pass --force to rebuild"
                if bool(meta.get("no_legacy_structure_cache")) != bool(no_legacy_structure_cache):
                    note += "; existing state has a different --no-legacy-structure-cache flag"
                return {"ok": True, "schema": SCHEMA, "command": "skill-init", "paper": paper,
                        "state_dir": str(pdir), "state_db": str(db_path), "created": False, "rebuilt": False,
                        "idempotent_hit": True, "phase": phase, "ready_for_human": ready, "audit_status": audit_status,
                        "no_legacy_structure_cache": bool(meta.get("no_legacy_structure_cache")),
                        "engine_version": meta.get("engine_version") or "p5", "p6_gate": meta.get("p6_gate"), "m4_frozen": bool((meta.get("p6_gate") or {}).get("m4_frozen")),
                        "seed": {k: v for k, v in (meta.get("seed") or {}).items() if k in {"source", "p4_out", "warnings", "p2_ledger", "inspect", "refresh_policy"}},
                        "documents": [{"doc_id": d.get("doc_id"), "doc_type": d.get("doc_type"), "page_count": d.get("page_count"),
                                       "pdf_path": d.get("pdf_path")} for d in (meta.get("documents") or [])],
                        "agent1_page_images": list(meta.get("agent1_page_images") or []),
                        "si_index": {"path": str((pdir / "si_index.json").resolve()),
                                     "docs": [{"doc_id": d.get("doc_id"), "page_count": d.get("page_count"),
                                               "numbers": len(d.get("numbers") or [])} for d in ((meta.get("si_index") or {}).get("docs") or [])],
                                     "numbers_count": len((meta.get("si_index") or {}).get("numbers") or [])},
                        "units": summary, "tasks": {"open": sum(1 for t in tasks if t.get("status") == "open"),
                                                    "open_kinds": summary["open_task_kinds"]},
                        "limits": meta.get("limits") or DEFAULT_LIMITS, "next": "run chemex skill-next --paper " + paper,
                        "note": note}
        finally:
            conn.close()
    if pdir.exists():
        _reset_state_dir(pdir)
    pdir.mkdir(parents=True, exist_ok=True)
    now = _utc_now()
    p4_dir, seed_kind, seed_data = _p4_seed_source(paper, ws)
    p4_docs = (seed_data or {}).get("documents") if (seed_kind == "p4_ledger_final" and isinstance(seed_data, Mapping)) else None
    docs = _extract_documents(paper, ws, p4_dir, p4_docs)
    asset_info = _prepare_assets(paper, pdir, docs, p4_dir)
    meta: dict[str, Any] = {
        "schema": SCHEMA, "paper_id": paper, "created_at": now, "updated_at": now,
        "no_legacy_structure_cache": bool(no_legacy_structure_cache),
        "limits": dict(DEFAULT_LIMITS),
        "seed": {"source": seed_kind or "fresh", "p4_out": str(p4_dir) if seed_kind else None,
                 "seeded_at": now, "warnings": []},
        "documents": docs, "agent1_page_images": asset_info["agent1_page_images"],
        "text_index_path": str((pdir / "text_index.json").resolve()),
        "si_index_path": str((pdir / "si_index.json").resolve()),
        "si_index": {"docs": asset_info["si_index"]["docs"], "numbers": asset_info["si_index"]["numbers"]},
        "families": [], "text_prior": {"committed": False, "source": None, "abbreviations": {}, "iupac": [], "hrms": [], "warnings": []},
        "abbreviations": {}, "hrms_targets": {}, "iupac_by_label": {}, "audit": None, "warnings": [],
    }
    units: list[dict[str, Any]] = []
    families: list[dict[str, Any]] = []
    seed_warnings: list[str] = []
    inspect_extra: dict[str, Any] = {}
    if seed_kind == "p4_ledger_final" and isinstance(seed_data, Mapping):
        units, families, seed_warnings = _seed_from_ledger(paper, seed_data, workspace=ws, p4_dir=p4_dir, docs=docs,
                                                           meta=meta, refresh=no_legacy_structure_cache)
        md = seed_data.get("metadata") or {}
        prior = md.get("agent3_prior")
        _seed_text_prior(prior if isinstance(prior, Mapping) else None, source="seed:p4_ledger_final", meta=meta, units=units)
        legacy_audit = md.get("agent1_audit") if isinstance(md.get("agent1_audit"), Mapping) else None
        if legacy_audit:
            meta["seed"]["legacy_audit_counts"] = {"findings": len(legacy_audit.get("findings") or []),
                                                  "dispatch": len(legacy_audit.get("dispatch") or [])}
        sloop = md.get("structure_loop") if isinstance(md.get("structure_loop"), Mapping) else None
        if sloop:
            meta["seed"]["legacy_structure_loop"] = {k: sloop.get(k) for k in ("max_macro_rounds", "max_repair_steps", "proposed", "verified", "needs_review", "pending") if k in sloop}
        meta["seed"]["legacy_structure_cache_present"] = bool(units)
        meta["seed"]["refresh_policy"] = "LEGACY_STRUCTURE_CACHE_INVALIDATED" if no_legacy_structure_cache else "seeded_converged"
    elif seed_kind == "p4_final_summary" and isinstance(seed_data, Mapping):
        units, families, seed_warnings = _seed_from_summary(paper, seed_data, workspace=ws, p4_dir=p4_dir, docs=docs,
                                                            meta=meta, refresh=no_legacy_structure_cache)
        prior = seed_data.get("agent3_prior")
        _seed_text_prior(prior if isinstance(prior, Mapping) else None, source="seed:p4_final_summary", meta=meta, units=units)
        legacy_audit = seed_data.get("agent1_audit") if isinstance(seed_data.get("agent1_audit"), Mapping) else None
        if legacy_audit:
            meta["seed"]["legacy_audit_counts"] = {"findings": len(legacy_audit.get("findings") or []),
                                                  "dispatch": len(legacy_audit.get("dispatch") or [])}
        meta["seed"]["p2_ledger"] = bool(_p2_unit_map(ws, paper))
        meta["seed"]["legacy_structure_cache_present"] = bool(units)
        meta["seed"]["refresh_policy"] = "LEGACY_STRUCTURE_CACHE_INVALIDATED" if no_legacy_structure_cache else "seeded_converged"
    else:
        inspect: Mapping[str, Any] | None = inspect_result
        main_doc = next((d for d in docs if d.get("doc_type") == "main"), None)
        si_doc = next((d for d in docs if d.get("doc_type") == "si"), None)
        if inspect is None:
            if main_doc and main_doc.get("pdf_path"):
                try:
                    inspect = _inspect_fresh_pdf(main_doc["pdf_path"], si_doc.get("pdf_path") if si_doc else None, pdir / "docling_cache")
                except Exception as exc:
                    meta["warnings"].append(f"INSPECT_FAILED:{type(exc).__name__}:{exc}")
                    inspect = None
            else:
                meta["warnings"].append("NO_MAIN_PDF: skipped inspect-pdf; pending ledger has text/task skeleton only")
        if isinstance(inspect, Mapping):
            units, families, seed_warnings, inspect_extra = _seed_from_inspect(
                paper, inspect, workspace=ws, state_dir=pdir, docs=docs, meta=meta, refresh=no_legacy_structure_cache)
            meta["seed"]["inspect"] = {"tables_total": inspect_extra.get("inspect_tables_total"),
                                       "tables_included": inspect_extra.get("tables_included"),
                                       "tables_skipped": inspect_extra.get("tables_skipped"),
                                       "schemes_kept": inspect_extra.get("schemes_kept"),
                                       "si_summary": inspect_extra.get("inspect_si_summary")}
    for u in units:
        _apply_prior_to_unit(u, meta)
        if not u.get("hrms_target"):
            for alias in u.get("aliases") or []:
                t = (meta.get("hrms_targets") or {}).get(alias)
                if isinstance(t, Mapping) and t.get("observed_mz") is not None:
                    u["hrms_target"] = dict(t); break
        if not u.get("iupac_names"):
            for alias in u.get("aliases") or []:
                for nm in (meta.get("iupac_by_label") or {}).get(alias, []) or []:
                    if nm not in u["iupac_names"]:
                        u["iupac_names"].append(nm)
    meta["families"] = families
    meta["warnings"] = list(meta.get("warnings") or []) + list(seed_warnings)
    meta["seed"]["warnings"] = list(seed_warnings)
    meta["seed"]["units"] = len(units)
    meta["seed"]["families"] = len(families)
    if p6c:
        p6 = True
    if p6:
        # P6 starts from a clean reaction graph.  P5 seed units are kept only as
        # archival labels (the original P5 state directory is never modified).
        meta["engine_version"] = P6_ENGINE
        meta["p6c_mode"] = bool(p6c)
        meta["p6_policy"] = {"m4_frozen": True, "allow_visual_only_drawn": True, "allow_anchor_inference": True,
                             "require_bridge_canonical_match": True, "require_reactants": True,
                             "strict_provenance": bool(p6c), "strict_step_verify": bool(p6c),
                             "forbid_via_shortcuts": bool(p6c), "require_reaction_outcome": bool(p6c),
                             "thresholds": {"reaction_coverage": 0.95, "structure_accuracy": 0.90, "complete_slot_rate": 0.90, "false_pass_rate": 0.05, "min_blind_sample": 20},
                             "reason": P6_M4_FROZEN_REASON}
        meta["p5_seed_archive"] = {"units": len(units), "families": len(families),
                                   "labels": [str(u.get("label")) for u in units if u.get("label")],
                                   "note": "archived labels only; P5 state root is the immutable baseline; P6 clears seeded units to rebuild from reaction graph"}
        meta["seed"]["p6_mode"] = True
        meta["seed"]["p6_archived_units"] = len(units)
        meta["seed"]["p6_archived_families"] = len(families)
        units = []
        families = []
        meta["families"] = []
        meta["text_prior"] = {"committed": False, "source": None, "abbreviations": {}, "iupac": [], "hrms": [], "warnings": []}
        meta["audit"] = None
        meta["p6_gate"] = {"m4_state": "frozen_pending_blind_review", "status": "not_evaluated", "manual_review_unlocked": False, "m4_frozen": True,
                           "evaluated_at": None, "reason": P6_M4_FROZEN_REASON}
        meta["p6_graphs_committed"] = False
        meta["reaction_graphs"] = []
    for u in units:
        u["page_image"] = _ensure_page_image(meta, pdir, u.get("doc_id"), u.get("page"), zoom=1.25)
    conn = _connect(db_path)
    try:
        conn.execute("BEGIN")
        for u in units:
            _save_unit(conn, paper, u)
        meta["phase"] = "work"
        _save_meta(conn, meta)
        conn.commit()
        plan = _plan_tasks(conn, meta, units, pdir, ws)
        conn.commit()
        _save_state_json(conn, paper, meta, pdir)
        _write_json_atomic(pdir / "next_batch.json", _next_payload(conn, paper, meta, pdir))
        tasks = _load_tasks(conn, paper)
        units_now = _load_units(conn, paper)
        phase, ready, audit_status = _compute_phase(meta, units_now, tasks)
        summary = _compute_summary(meta, units_now, tasks)
        open_tasks = [t for t in tasks if t.get("status") == "open"]
    finally:
        conn.close()
    return {"ok": True, "schema": SCHEMA, "command": "skill-init", "paper": paper,
            "state_dir": str(pdir), "state_db": str(db_path), "created": True, "rebuilt": bool(force),
            "idempotent_hit": False, "phase": phase, "ready_for_human": ready, "audit_status": audit_status,
            "engine_version": meta.get("engine_version") or "p5", "p6_gate": meta.get("p6_gate"),
            "m4_frozen": bool((meta.get("p6_gate") or {}).get("m4_frozen")),
            "no_legacy_structure_cache": bool(no_legacy_structure_cache),
            "seed": {k: v for k, v in (meta.get("seed") or {}).items()},
            "documents": [{"doc_id": d.get("doc_id"), "doc_type": d.get("doc_type"), "page_count": d.get("page_count"),
                           "pdf_path": d.get("pdf_path"), "source": d.get("source")} for d in docs],
            "agent1_page_images": list(asset_info["agent1_page_images"]),
            "si_index": {"path": str((pdir / "si_index.json").resolve()),
                         "docs": [{"doc_id": d.get("doc_id"), "page_count": d.get("page_count"),
                                   "numbers": len(d.get("numbers") or [])} for d in asset_info["si_index"]["docs"]],
                         "numbers_count": len(asset_info["si_index"]["numbers"])},
            "units": summary,
            "tasks": {"open": len(open_tasks), "created": plan.get("created") or [], "open_kinds": summary["open_task_kinds"]},
            "limits": meta.get("limits") or DEFAULT_LIMITS,
            "warnings": list(meta.get("warnings") or []),
            "next": "run chemex skill-next --paper " + paper}


# ---------------------------------------------------------------------------
# skill-next
# ---------------------------------------------------------------------------
def skill_next(paper: str, *, workspace: str | Path | None = None, state_root: str | Path | None = None) -> dict[str, Any]:
    """Return the deterministic next batch of concrete subagent tasks; no VLM calls."""
    paper = _validate_paper(paper)
    ws = _workspace_root(workspace)
    pdir, db_path = _paper_paths(paper, ws, state_root)
    if not db_path.is_file():
        raise SkillError("PAPER_NOT_INITIALIZED", f"no skill state for {paper}; run chemex skill-init --paper {paper} first",
                         {"state_dir": str(pdir)})
    conn = _connect(db_path)
    try:
        meta = _load_meta(conn, paper)
        if meta is None:
            raise SkillError("PAPER_NOT_INITIALIZED", f"state database has no ledger for {paper}")
        units = _load_units(conn, paper)
        _plan_tasks(conn, meta, units, pdir, ws)
        _write_review_packets(meta, _load_units(conn, paper), pdir)
        conn.commit()
        _save_state_json(conn, paper, meta, pdir)
        payload = _next_payload(conn, paper, meta, pdir)
        _write_json_atomic(pdir / "next_batch.json", payload)
        return payload
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# skill-commit: guards + handler implementations
# ---------------------------------------------------------------------------
def _read_payload(path: str | Path) -> tuple[dict[str, Any], Path, str]:
    p = Path(str(path)).expanduser()
    if not p.is_absolute():
        p = Path.cwd() / p
    if not p.is_file():
        raise SkillError("PAYLOAD_NOT_FOUND", f"payload file not found: {path}")
    try:
        raw = p.read_text(encoding="utf-8-sig")
    except Exception as exc:
        raise SkillError("INVALID_PAYLOAD_JSON", f"cannot read payload: {type(exc).__name__}: {exc}")
    try:
        data = json.loads(raw)
    except Exception as exc:
        raise SkillError("INVALID_PAYLOAD_JSON", f"{type(exc).__name__}: {exc}")
    if not isinstance(data, dict):
        raise SkillError("INVALID_PAYLOAD_JSON", "payload must be one JSON object")
    return data, p.resolve(), _sha_text(_jdumps(data))


def _guard_payload(payload: Mapping[str, Any], ws: Path) -> None:
    for k in ("human_confirmed", "human_approval", "confirmed", "confirm", "confirmation", "approve", "approved"):
        v = payload.get(k)
        if v not in (None, False, "", [], {}):
            raise SkillError("HUMAN_CONFIRMATION_FORBIDDEN",
                             "skill-commit never accepts human confirmation; human confirmation happens only in the loopback review workbench",
                             {"field": k})
    rs = payload.get("review_status") or payload.get("status")
    if isinstance(rs, str) and rs.strip().casefold() in {"human_confirmed", "confirmed", "approved", "frozen"}:
        raise SkillError("HUMAN_CONFIRMATION_FORBIDDEN", "skill-commit never accepts human_confirmed status")
    if payload.get("decision") in {"confirm", "confirmed", "approve", "approved"}:
        raise SkillError("HUMAN_CONFIRMATION_FORBIDDEN", "skill-commit never accepts confirm decisions")
    for k in ("write_production", "production_write", "write_prod"):
        if payload.get(k):
            raise SkillError("PRODUCTION_WRITE_FORBIDDEN", "skill-commit never writes the production database or 02_reactions tree")
    for k in ("target_db", "production_db", "db", "db_path", "output_db"):
        v = payload.get(k)
        if isinstance(v, str) and v.strip() and _in_prod_tree(v, ws):
            raise SkillError("PRODUCTION_WRITE_FORBIDDEN", f"refusing production database target: {v}", {"field": k})
    raw_kind = str(payload.get("kind") or payload.get("task_kind") or payload.get("type") or "")
    if raw_kind.strip().casefold() in {"confirm", "human_confirmation", "production_write", "freeze"}:
        raise SkillError("UNSUPPORTED_PAYLOAD_KIND", f"unsupported commit kind: {raw_kind}")


def _payload_kind(payload: Mapping[str, Any], default: str | None = None) -> str:
    raw = payload.get("kind") or payload.get("task_kind") or payload.get("type") or payload.get("payload_kind")
    if raw is None or str(raw).strip() == "":
        if default:
            return default
        raise SkillError("INVALID_PAYLOAD_KIND", "payload requires 'kind'")
    key = str(raw).strip().casefold()
    if key not in COMMIT_KIND_ALIASES:
        raise SkillError("INVALID_PAYLOAD_KIND", f"unsupported payload kind: {raw!r}; supported: {sorted(set(COMMIT_KIND_ALIASES.values()))}")
    return COMMIT_KIND_ALIASES[key]


def _resolve_commit_task(meta: Mapping[str, Any], tasks: Sequence[dict[str, Any]], payload: Mapping[str, Any],
                         paper: str) -> tuple[dict[str, Any], str]:
    """Resolve the open task this payload answers, or raise a structured error."""
    raw_kind = payload.get("kind") or payload.get("task_kind") or payload.get("type") or payload.get("payload_kind")
    task_id = payload.get("task_id") or payload.get("id")
    task: dict[str, Any] | None = None
    if task_id:
        task = next((t for t in tasks if t.get("task_id") == str(task_id)), None)
        if task is None:
            raise SkillError("TASK_NOT_FOUND", f"unknown task_id: {task_id}")
    else:
        if raw_kind is None or str(raw_kind).strip() == "":
            raise SkillError("INVALID_PAYLOAD_KIND", "payload requires 'kind' (or task_id)")
        kind = _payload_kind(payload)
        task_kind = COMMIT_TO_TASK[kind]
        candidates = [t for t in tasks if t.get("kind") == task_kind and t.get("status") == "open"]
        label = payload.get("label") or payload.get("unit") or payload.get("unit_id")
        table_id = payload.get("table_id")
        if label:
            candidates = [t for t in candidates if t.get("label") == str(label) or t.get("unit_uid") == str(label)]
        if table_id:
            candidates = [t for t in candidates if t.get("table_id") == str(table_id)]
        if not candidates:
            raise SkillError("NO_OPEN_TASK", f"no open {task_kind} task matches this payload; run chemex skill-next --paper {paper} first")
        if len(candidates) > 1:
            raise SkillError("AMBIGUOUS_TASK", f"multiple open {task_kind} tasks match; include task_id or label", {"task_ids": [t["task_id"] for t in candidates]})
        task = candidates[0]
    task_kind = str(task["kind"])
    expected_commit = next((k for k, v in COMMIT_TO_TASK.items() if v == task_kind), None)
    if raw_kind is not None and str(raw_kind).strip() != "":
        kind = _payload_kind(payload)
        if task_kind not in COMMIT_TO_TASK.values() or COMMIT_TO_TASK.get(kind) != task_kind:
            raise SkillError("TASK_KIND_MISMATCH", f"payload kind {kind!r} does not answer task kind {task_kind!r}", {"task_id": task["task_id"]})
    else:
        kind = str(expected_commit or "audit")
    return task, kind


def _idempotent_result(conn: sqlite3.Connection, task: Mapping[str, Any], sha: str, state_dir: Path, paper: str) -> dict[str, Any] | None:
    if task.get("status") != "committed":
        return None
    if str(task.get("payload_sha256") or "") == sha:
        stored = task.get("result") or {}
        meta = _load_meta(conn, paper) or {}
        return {"ok": True, "schema": SCHEMA, "command": "skill-commit", "paper": paper,
                "kind": stored.get("kind"), "task_id": task["task_id"], "accepted": True, "idempotent": True,
                "result": stored.get("result"), "warnings": stored.get("warnings") or [],
                "next": _next_payload(conn, paper, meta, state_dir)}
    raise SkillError("TASK_ALREADY_COMMITTED", f"task {task['task_id']} was already committed with a different payload",
                     {"task_id": task["task_id"]})


def _apply_hrms_targets_to_unit(unit: dict[str, Any], meta: Mapping[str, Any], target: Mapping[str, Any],
                                evidence: list[dict[str, Any]]) -> None:
    unit["hrms_target"] = dict(target)
    existing = {(e.get("doc_id"), e.get("page"), _norm_quote(e.get("quote"))) for e in unit.get("evidence") or []}
    for e in evidence:
        key = (e.get("doc_id"), e.get("page"), _norm_quote(e.get("quote")))
        if key not in existing:
            unit["evidence"].append(e); existing.add(key)
    for alias in unit.get("aliases") or []:
        meta.setdefault("hrms_targets", {})[alias] = dict(target)


def _load_text_index(state_dir: Path) -> dict[tuple[str, int], str]:
    idx: dict[tuple[str, int], str] = {}
    tdir = state_dir / "texts"
    if tdir.is_dir():
        for f in sorted(tdir.glob("*.txt")):
            m = re.match(r"^(?P<doc>.+)__p(?P<page>\d+)\.txt$", f.name)
            if not m:
                continue
            try:
                idx[(m.group("doc"), int(m.group("page")))] = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
    return idx


def _ground_quote(idx: Mapping[tuple[str, int], str], quote: Any, doc_id: Any = None, page: Any = None) -> tuple[bool, str | None, int | None, str | None]:
    q = _norm_quote(quote)
    if not q:
        return False, None, None, "EMPTY_QUOTE"
    pg: int | None = None
    try:
        pg = int(page) if page is not None else None
    except (TypeError, ValueError):
        pg = None
    did = str(doc_id).strip() if doc_id not in (None, "") else None

    def hit(d: str, p: int) -> bool:
        t = idx.get((d, int(p)))
        return t is not None and q in _norm_quote(t)

    if did and pg is not None:
        if hit(did, pg):
            return True, did, pg, None
        for d, p in sorted(idx):
            if hit(d, p):
                return False, d, p, f"QUOTE_PAGE_MISMATCH: quote found in {d} p{p}, not {did} p{pg}"
        return False, None, None, "QUOTE_NOT_GROUNDED"
    if did:
        for d, p in sorted(idx):
            if d == did and hit(d, p):
                return True, d, p, None
        for d, p in sorted(idx):
            if hit(d, p):
                return False, d, p, f"QUOTE_PAGE_MISMATCH: quote found in {d} p{p}, not {did}"
        return False, None, None, "QUOTE_NOT_GROUNDED"
    if pg is not None:
        for d, p in sorted(idx):
            if p == pg and hit(d, p):
                return True, d, p, None
    for d, p in sorted(idx):
        if hit(d, p):
            return True, d, p, None
    return False, None, None, "QUOTE_NOT_GROUNDED"


# ---- agent3_text_prior ----
def _handle_text_prior(conn, meta, payload, task, units, state_dir, ws) -> tuple[dict[str, Any], list[str]]:
    paper = meta["paper_id"]
    warnings: list[str] = []
    idx = _load_text_index(state_dir)
    if not idx:
        raise SkillError("TEXT_INDEX_EMPTY", "no page texts are indexed for this paper; cannot ground quotes")

    def ground(item: Mapping[str, Any], what: str) -> tuple[str, int, str]:
        quote = item.get("quote")
        if not isinstance(quote, str) or not quote.strip():
            raise SkillError("QUOTE_REQUIRED", f"{what}: a verbatim quote is required", {"item": dict(item)})
        ok, gdoc, gpage, why = _ground_quote(idx, quote, item.get("doc_id"), item.get("page"))
        if not ok:
            code = "QUOTE_PAGE_MISMATCH" if why and why.startswith("QUOTE_PAGE_MISMATCH") else "QUOTE_NOT_GROUNDED"
            raise SkillError(code, f"{what}: {why or 'quote not found verbatim in indexed page text'}", {"item": dict(item), "hint": why})
        return str(gdoc), int(gpage), quote

    abbrevs_raw = payload.get("abbreviations") or {}
    if not isinstance(abbrevs_raw, Mapping):
        raise SkillError("INVALID_PAYLOAD", "abbreviations must be an object mapping name -> {expansion, quote, doc_id, page}")
    abbrevs: dict[str, str] = {}
    abbrev_items: list[dict[str, Any]] = []
    for name, raw in abbrevs_raw.items():
        nm = str(name).strip()
        if not nm:
            raise SkillError("INVALID_PAYLOAD", "abbreviation name must be non-empty")
        if isinstance(raw, str):
            raise SkillError("ABBREVIATION_QUOTE_REQUIRED", f"abbreviation {nm!r}: provide {{expansion, quote, doc_id, page}} (plain string is ungrounded)")
        if not isinstance(raw, Mapping):
            raise SkillError("INVALID_PAYLOAD", f"abbreviation {nm!r} must be an object")
        exp = str(raw.get("expansion") or raw.get("value") or "").strip()
        if not exp:
            raise SkillError("INVALID_PAYLOAD", f"abbreviation {nm!r} needs a non-empty expansion")
        gdoc, gpage, quote = ground(raw, f"abbreviation {nm!r}")
        abbrevs[nm] = exp
        abbrev_items.append({"name": nm, "expansion": exp, "doc_id": gdoc, "page": gpage, "quote": quote})

    iupac_raw = payload.get("iupac") or []
    if not isinstance(iupac_raw, list):
        raise SkillError("INVALID_PAYLOAD", "iupac must be a list")
    iupac_items: list[dict[str, Any]] = []
    for i, raw in enumerate(iupac_raw):
        if not isinstance(raw, Mapping):
            raise SkillError("INVALID_PAYLOAD", f"iupac[{i}] must be an object")
        label = str(raw.get("label") or "").strip()
        name = str(raw.get("name") or "").strip()
        if not label or not name:
            raise SkillError("INVALID_PAYLOAD", f"iupac[{i}] requires label and name")
        gdoc, gpage, quote = ground(raw, f"iupac {label}")
        iupac_items.append({"label": label, "name": name, "doc_id": gdoc, "page": gpage, "quote": quote})

    hrms_raw = payload.get("hrms") or []
    if not isinstance(hrms_raw, list):
        raise SkillError("INVALID_PAYLOAD", "hrms must be a list")
    hrms_items: list[dict[str, Any]] = []
    for i, raw in enumerate(hrms_raw):
        if not isinstance(raw, Mapping):
            raise SkillError("INVALID_PAYLOAD", f"hrms[{i}] must be an object")
        label = str(raw.get("label") or "").strip()
        if not label:
            raise SkillError("INVALID_PAYLOAD", f"hrms[{i}] requires label")
        try:
            mz = float(raw.get("observed_mz"))
        except (TypeError, ValueError):
            raise SkillError("INVALID_HRMS_TARGET", f"hrms {label}: observed_mz must be a positive number")
        if not math.isfinite(mz) or mz <= 0:
            raise SkillError("INVALID_HRMS_TARGET", f"hrms {label}: observed_mz must be a positive number")
        adduct = str(raw.get("adduct") or raw.get("ion") or "").strip()
        if not adduct:
            raise SkillError("INVALID_HRMS_TARGET", f"hrms {label}: adduct is required (e.g. '[M+H]+')")
        formula = raw.get("observed_formula")
        formula = str(formula).strip() if formula not in (None, "") else None
        if formula and not _parse_formula_ok(formula):
            raise SkillError("INVALID_HRMS_TARGET", f"hrms {label}: cannot parse observed_formula {formula!r}")
        try:
            tol = float(raw.get("ppm_tol", 5.0))
        except (TypeError, ValueError):
            raise SkillError("INVALID_HRMS_TARGET", f"hrms {label}: ppm_tol must be > 0")
        if not math.isfinite(tol) or tol <= 0:
            raise SkillError("INVALID_HRMS_TARGET", f"hrms {label}: ppm_tol must be > 0")
        gdoc, gpage, quote = ground(raw, f"hrms {label}")
        hrms_items.append({"label": label, "observed_mz": mz, "adduct": adduct, "observed_formula": formula,
                           "ppm_tol": tol, "doc_id": gdoc, "page": gpage, "quote": quote})

    if not abbrev_items and not iupac_items and not hrms_items:
        warnings.append("TEXT_PRIOR_EMPTY")
    now = _utc_now()
    meta["abbreviations"] = dict(abbrevs)
    meta.setdefault("iupac_by_label", {})
    meta.setdefault("hrms_targets", {})
    for it in abbrev_items:
        for u in units:
            u["abbreviations"][it["name"]] = it["expansion"]
    for it in iupac_items:
        names = meta["iupac_by_label"].setdefault(it["label"], [])
        if it["name"] not in names:
            names.append(it["name"])
        ev = {"doc_id": it["doc_id"], "page": it["page"], "quote": it["quote"], "field_path": "agent3_prior", "source": "dsh_text_prior"}
        for u in units:
            if it["label"] in (u.get("aliases") or []):
                if it["name"] not in u["iupac_names"]:
                    u["iupac_names"].append(it["name"])
                if not any(e.get("doc_id") == ev["doc_id"] and e.get("page") == ev["page"] and _norm_quote(e.get("quote")) == _norm_quote(ev["quote"]) and e.get("field_path") == "agent3_prior" for e in u["evidence"]):
                    u["evidence"].append(ev)
        if not any(it["label"] in (u.get("aliases") or []) for u in units):
            warnings.append(f"IUPAC_LABEL_PENDING:{it['label']}")
    for it in hrms_items:
        target = {k: it[k] for k in ("observed_mz", "adduct", "observed_formula", "ppm_tol", "doc_id", "page", "quote")}
        meta["hrms_targets"][it["label"]] = dict(target)
        ev = {"doc_id": it["doc_id"], "page": it["page"], "quote": it["quote"], "field_path": "agent3_prior", "source": "dsh_text_prior"}
        matched = False
        for u in units:
            if it["label"] in (u.get("aliases") or []):
                matched = True
                _apply_hrms_targets_to_unit(u, meta, target, [ev])
                if u.get("product_smiles") and u.get("status") not in TERMINAL_STATUSES:
                    outcome = _check_unit_hrms(u, meta)
                    if outcome == "match":
                        _finalize_unit(u, meta)
                    elif outcome == "mismatch":
                        _register_failure(u, meta, "HRMS_MISMATCH", suggested_action="REPAIR_STRUCTURE")
                else:
                    _finalize_unit(u, meta)
        if not matched:
            warnings.append(f"HRMS_LABEL_PENDING:{it['label']}")
    meta["text_prior"] = {"committed": True, "source": "commit", "committed_at": now, "legacy_seed": False,
                          "abbreviations": abbrevs, "iupac": iupac_items, "hrms": hrms_items, "warnings": warnings}
    meta["text_prior_committed_at"] = now
    result = {"abbreviations": len(abbrev_items), "iupac": len(iupac_items), "hrms": len(hrms_items),
              "warnings": warnings}
    return result, warnings


# ---- agent2_table_read ----
def _handle_table_read(conn, meta, payload, task, units, state_dir, ws) -> tuple[dict[str, Any], list[str]]:
    paper = meta["paper_id"]
    warnings: list[str] = []
    task_table = task.get("table_id")
    table_id = str(payload.get("table_id") or task_table or "").strip()
    if not table_id:
        raise SkillError("INVALID_PAYLOAD", "table read payload requires table_id")
    if task_table and table_id != task_table:
        raise SkillError("TASK_MISMATCH", f"payload table_id {table_id!r} does not match task table {task_table!r}")
    rows_raw = payload.get("rows", payload.get("entries", payload.get("items")))
    if not isinstance(rows_raw, list) or not rows_raw:
        raise SkillError("INVALID_PAYLOAD", "table read payload requires a non-empty rows list")
    fam = next((f for f in (meta.get("families") or []) if str(f.get("table_id") or "") == table_id), None)
    fam_idx = next((i for i, f in enumerate(meta.get("families") or []) if str(f.get("table_id") or "") == table_id), None)
    doc_default = payload.get("doc_id") or (fam or {}).get("doc_id") or task.get("doc_id") or ""
    page_default = payload.get("page") if payload.get("page") is not None else ((fam or {}).get("page") or task.get("page"))
    new_family = False
    if fam is None:
        fam = {"family_id": _family_id(paper, f"{doc_default}:{table_id}"), "kind": "scope_table", "table_id": table_id,
               "anchor": f"{doc_default}:{table_id}", "caption": str(payload.get("caption") or ""), "doc_id": doc_default,
               "page": page_default, "expected_units": None, "count_confidence": "unknown", "read_status": "pending",
               "source": "table_read_commit", "crop_path": None, "image_paths": []}
        new_family = True
    top_ev = _normalise_evidence(payload.get("evidence_refs"))
    norm_rows: list[dict[str, Any]] = []
    seen_labels: set[str] = set()
    for i, r in enumerate(rows_raw):
        if not isinstance(r, Mapping):
            raise SkillError("INVALID_PAYLOAD", f"rows[{i}] must be an object")
        raw_labels = r.get("labels") or []
        labels = [str(x).strip() for x in raw_labels if str(x).strip()] if isinstance(raw_labels, (list, tuple)) else ([str(raw_labels).strip()] if str(raw_labels).strip() else [])
        product_label = str(r.get("product_label") or r.get("label") or "").strip()
        entry = str(r.get("entry") if r.get("entry") is not None else "").strip()
        primary = product_label or (labels[0] if labels else "") or (f"{table_id}-{entry}" if entry else "")
        if not primary:
            primary = f"row-{i + 1:02d}"
        if not product_label and labels:
            product_label = labels[0]
        if primary in seen_labels:
            raise SkillError("DUPLICATE_LABEL", f"duplicate row label {primary!r} in table read payload")
        if _find_unit(units, primary) is not None:
            raise SkillError("DUPLICATE_UNIT_LABEL", f"unit {primary!r} already exists; table read cannot overwrite it")
        seen_labels.add(primary)
        ev = _normalise_evidence(r.get("evidence_refs")) or top_ev
        if not ev:
            raise SkillError("EVIDENCE_REQUIRED", f"rows[{i}] ({primary}) requires evidence_refs with doc_id and positive page")
        norm_rows.append({"entry": entry or None, "labels": labels or [primary], "product_label": product_label or primary,
                          "substrate_label": str(r.get("substrate_label") or "").strip() or None,
                          "primary": primary, "yield_raw": r.get("yield_raw", r.get("yield")),
                          "yield_percent": r.get("yield_percent", r.get("yield_value")),
                          "conditions": r.get("conditions") if isinstance(r.get("conditions"), Mapping) else {},
                          "reagents": r.get("reagents"), "solvent": r.get("solvent"), "temperature": r.get("temperature"),
                          "time": r.get("time"), "atmosphere": r.get("atmosphere"),
                          "footnotes": r.get("footnotes") or r.get("footnote_refs") or [],
                          "row_text": r.get("row_text") or r.get("text"), "entry_note": r.get("entry_note"),
                          "crop_path": r.get("crop_path"), "bbox": r.get("bbox_pdf_points") or r.get("bbox"),
                          "evidence": ev})
    if new_family:
        meta.setdefault("families", []).append(fam)
        fam_idx = len(meta["families"]) - 1
    now = _utc_now()
    created_units: list[dict[str, Any]] = []
    main_pdf = next((d.get("pdf_path") for d in (meta.get("documents") or []) if d.get("doc_id") == doc_default and d.get("pdf_path")), None)
    if not main_pdf:
        main_pdf = next((d.get("pdf_path") for d in (meta.get("documents") or []) if d.get("doc_type") == "main" and d.get("pdf_path")), None)
    for row in norm_rows:
        label = row["primary"]
        u = _new_unit(unit_uid=_unit_uid(paper, fam["family_id"], label), label=label, labels=row["labels"],
                      family_id=fam["family_id"], doc_id=doc_default or None,
                      page=int(page_default) if page_default is not None else None, kind="table_row", status="pending")
        u["row_text"] = row["row_text"]
        u["yield_raw"] = None if row["yield_raw"] is None else str(row["yield_raw"])
        try:
            u["yield_percent"] = float(row["yield_percent"]) if row["yield_percent"] is not None else None
        except (TypeError, ValueError):
            u["yield_percent"] = None
        cond = dict(row["conditions"])
        for k in ("reagents", "solvent", "temperature", "time", "atmosphere"):
            if row.get(k) is not None and k not in cond:
                cond[k] = row[k]
        u["conditions"] = cond
        u["evidence"] = row["evidence"]
        u["provenance"] = {"paper_id": paper, "source": "table_read_commit", "table_id": table_id,
                           "entry": row["entry"], "substrate_label": row["substrate_label"],
                           "footnotes": row["footnotes"], "entry_note": row["entry_note"]}
        crop = _resolve_asset(row.get("crop_path"), ws, state_dir)
        if crop is None and row.get("bbox") and main_pdf:
            bbox = _norm_bbox(row["bbox"])
            if bbox and u.get("page"):
                out = state_dir / "crops" / f"{_slug(label)}.png"
                try:
                    crop = _render_crop_png(main_pdf, int(u["page"]), bbox, out, zoom=4.5, padding=2.0)
                    u["crop_bbox_pdf_points"] = bbox
                except Exception as exc:
                    warnings.append(f"CROP_RENDER_FAILED:{label}:{type(exc).__name__}")
        u["crop_path"] = crop
        _apply_prior_to_unit(u, meta)
        for alias in u.get("aliases") or []:
            tgt = (meta.get("hrms_targets") or {}).get(alias)
            if isinstance(tgt, Mapping) and tgt.get("observed_mz") is not None and not u.get("hrms_target"):
                u["hrms_target"] = dict(tgt)
            for nm in (meta.get("iupac_by_label") or {}).get(alias, []) or []:
                if nm not in u["iupac_names"]:
                    u["iupac_names"].append(nm)
        u["page_image"] = _ensure_page_image(meta, state_dir, u.get("doc_id"), u.get("page"), zoom=1.25)
        units.append(u); created_units.append(u)
    if fam_idx is not None and fam_idx < len(meta.get("families") or []):
        meta["families"][fam_idx]["read_status"] = "read"
        meta["families"][fam_idx]["rows_read"] = len(created_units)
        meta["families"][fam_idx]["read_at"] = now
    expected = (fam or {}).get("expected_units")
    if expected is not None:
        try:
            if int(expected) != len(created_units):
                warnings.append(f"ROW_COUNT_MISMATCH:expected={expected},read={len(created_units)}")
        except (TypeError, ValueError):
            pass
    result = {"table_id": table_id, "rows_read": len(created_units), "units_created": [u["label"] for u in created_units],
              "warnings": warnings}
    return result, warnings


def _norm_bbox(raw: Any) -> list[float] | None:
    if raw is None:
        return None
    vals: Any = raw
    if isinstance(raw, str):
        parts = [x.strip() for x in raw.split(",")]
        if len(parts) != 4:
            return None
        vals = parts
    if not isinstance(vals, (list, tuple)) or len(vals) != 4:
        return None
    try:
        out = [float(x) for x in vals]
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(x) for x in out) or out[2] <= out[0] or out[3] <= out[1]:
        return None
    return out


def _normalise_evidence_checked(raw: Any, *, require_quote: bool = True) -> list[dict[str, Any]]:
    if raw in (None, ""):
        raise SkillError("EVIDENCE_REQUIRED", "evidence_refs is required")
    if not isinstance(raw, (list, tuple)):
        raise SkillError("EVIDENCE_REQUIRED", "evidence_refs must be a list of objects")
    ev = _normalise_evidence(raw)
    if not ev:
        raise SkillError("EVIDENCE_REQUIRED", "at least one evidence_ref with doc_id and positive page is required")
    if require_quote and not any(str(e.get("quote") or "").strip() for e in ev):
        raise SkillError("EVIDENCE_REQUIRED", "at least one evidence_ref must include a non-empty verbatim quote")
    return ev


GAP_ACTIONS = frozenset({
    "NEEDS_REVIEW", "NEEDS_UNIT_SPLIT", "UNIT_SPLIT", "NEEDS_ARROW_LEVEL_SPLIT",
    "NEEDS_ARROW_SPLIT", "NO_SINGLE_PRODUCT", "MULTI_PRODUCT", "MULTI_STEP",
    "NOT_A_REACTION", "RETROSYNTHETIC_CARTOON", "GAP",
})


def _apply_structure_gap(unit: dict[str, Any], payload: Mapping[str, Any], rnd: int) -> dict[str, Any]:
    """Record an honest terminal gap (needs_review) when a scheme unit cannot be
    represented as one product + reactants without fabrication.

    This is deliberately terminal and never invents SMILES.  The reviewer sees
    the gap codes/review_packet; an audit task is planned once all units are
    terminal.  A later schema/unit-splitting pass can reopen the unit.
    """
    now = _utc_now()
    suggestion = str(payload.get("suggested_action") or payload.get("action") or "NEEDS_REVIEW").strip().upper()
    if suggestion not in GAP_ACTIONS:
        suggestion = "NEEDS_REVIEW"
    codes = sorted({str(x).strip() for x in (payload.get("gap_codes") or []) if str(x).strip()})
    if not codes:
        codes = [suggestion]
    ev_in = payload.get("evidence_refs")
    ev_out: list[dict[str, Any]] = []
    if ev_in not in (None, ""):
        ev_out = _normalise_evidence_checked(ev_in, require_quote=True)
        for e in ev_out:
            if not any(x.get("doc_id") == e["doc_id"] and x.get("page") == e["page"] and _norm_quote(x.get("quote")) == _norm_quote(e.get("quote")) for x in unit.get("evidence") or []):
                unit.setdefault("evidence", []).append(e)
    note = str(payload.get("notes") or payload.get("reason") or "").strip()
    unit["status"] = "needs_review"
    unit["pending_action"] = None
    unit["stop_reason"] = "needs_review:STRUCTURE_GAP"
    unit["structure_state"] = unit.get("structure_state") or "missing"
    codes_all = sorted(set(str(x) for x in (unit.get("gap_codes") or [])) | set(codes))
    unit["gap_codes"] = codes_all
    unit["notes"] = note
    unit.setdefault("gap_history", []).append({"round_id": rnd, "suggested_action": suggestion, "gap_codes": codes_all,
                                               "notes": note, "at": now, "no_structure_committed": True})
    unit["review_packet"] = {
        "schema": "chemex.agent.structure-gap.v1", "kind": "unit_gap", "label": unit.get("label"),
        "round_id": rnd, "suggested_action": suggestion, "gap_codes": codes_all,
        "notes": note, "summary": f"结构未能忠实压缩为单产物+反应物：{', '.join(codes_all)}",
        "evidence_refs": ev_out or list(unit.get("evidence") or []),
        "can_be_auto_accepted": False,
        "guard": "no structure/SMILES was committed; unit is terminal needs_review pending human split / re-extraction or reject",
        "at": now,
    }
    return {"label": unit.get("label"), "status": "needs_review", "suggested_action": suggestion,
            "gap_codes": codes_all, "notes": note, "round_id": rnd,
            "no_structure_committed": True, "review_packet": "unit_gap"}


def _p6_anchor_lookup(units: Sequence[Mapping[str, Any]], label: Any, current_uid: str) -> dict[str, Any] | None:
    key = str(label or "").strip()
    if not key:
        return None
    cands = [u for u in units if u.get("unit_uid") != current_uid
             and (key == u.get("label") or key == u.get("product_label") or key in (u.get("aliases") or []) or key in (u.get("labels") or []))]
    verified = [u for u in cands if u.get("structure_state") == "verified" and u.get("provenance_tier") == p6_graph.TIER_VERIFIED
                and not p6_graph.is_legacy_cache_unit(u)]
    return verified[0] if verified else (cands[0] if cands else None)
def _p6_bridge_check(candidate: str, target: str) -> dict[str, Any]:
    """Deterministic closed-loop check: full isomeric canonical match is required.

    Delegates to the shared chemex.p6_tools.bridge_check when available so the
    CLI and state machine agree on stereo-difference semantics; the compact
    fallback below keeps the state machine usable on its own.
    """
    try:
        from . import p6_tools as _p6_tools
        res = _p6_tools.bridge_check(candidate, target)
        if isinstance(res, dict):
            out = dict(res)
            out.setdefault("schema", "chemex.p6.bridge-check.v1")
            return out
    except Exception:
        pass
    from rdkit import Chem
    try:
        from rdkit.Chem import rdMolDescriptors
    except Exception:
        rdMolDescriptors = None
    out: dict[str, Any] = {"schema": "chemex.p6.bridge-check.v1", "closed": False}
    cm = Chem.MolFromSmiles(str(candidate or "")); tm = Chem.MolFromSmiles(str(target or ""))
    if cm is None or tm is None:
        out.update({"verdict": "INVALID", "canonical_match": False, "connectivity_match": False, "stereo_match": False,
                    "error": "candidate or target SMILES is invalid"})
        return out
    cc = Chem.MolToSmiles(cm, isomericSmiles=True, canonical=True)
    tc = Chem.MolToSmiles(tm, isomericSmiles=True, canonical=True)
    cn = Chem.MolToSmiles(Chem.MolFromSmiles(Chem.MolToSmiles(cm, isomericSmiles=False)), isomericSmiles=False, canonical=True)
    tn = Chem.MolToSmiles(Chem.MolFromSmiles(Chem.MolToSmiles(tm, isomericSmiles=False)), isomericSmiles=False, canonical=True)
    canonical_match = cc == tc
    connectivity_match = cn == tn
    stereo_centers_c = len(Chem.FindMolChiralCenters(cm, includeUnassigned=True, useLegacyImplementation=False))
    stereo_centers_t = len(Chem.FindMolChiralCenters(tm, includeUnassigned=True, useLegacyImplementation=False))
    stereo_bonds_c = sum(1 for b in cm.GetBonds() if str(b.GetStereo()) not in {"STEREONONE", "STEREOANY"})
    stereo_bonds_t = sum(1 for b in tm.GetBonds() if str(b.GetStereo()) not in {"STEREONONE", "STEREOANY"})
    stereo_match = canonical_match if connectivity_match else False
    verdict = "CLOSED" if canonical_match else ("STEREO_MISMATCH" if connectivity_match else "CONSTITUTION_MISMATCH")
    out.update({
        "closed": canonical_match, "verdict": verdict,
        "canonical_match": canonical_match, "connectivity_match": connectivity_match, "stereo_match": stereo_match,
        "candidate_canonical": cc, "target_canonical": tc,
        "candidate_connectivity": cn, "target_connectivity": tn,
        "candidate_formula": rdMolDescriptors.CalcMolFormula(cm) if rdMolDescriptors else None,
        "target_formula": rdMolDescriptors.CalcMolFormula(tm) if rdMolDescriptors else None,
        "stereo_differences": [] if stereo_match else [{
            "kind": "stereochemistry_mismatch" if connectivity_match else "constitution_mismatch",
            "candidate_chiral_centers": stereo_centers_c, "target_chiral_centers": stereo_centers_t,
            "candidate_stereo_bonds": stereo_bonds_c, "target_stereo_bonds": stereo_bonds_t,
            "hint": "canonical connectivity matches but isomeric SMILES differs; check R/S and E/Z assignments" if connectivity_match else "constitution differs before stereochemistry; check bond topology/substituents",
        }],
    })
    return out


def _p6_resolve_anchor_labels(units: Sequence[Mapping[str, Any]], labels: Sequence[Any], current_uid: str) -> tuple[list[dict[str, Any]], list[str]]:
    resolved: list[dict[str, Any]] = []
    problems: list[str] = []
    seen: set[str] = set()
    for lab in labels:
        u = _p6_anchor_lookup(units, lab, current_uid)
        if u is None:
            problems.append(f"ANCHOR_NOT_FOUND:{lab}")
            continue
        if u.get("structure_state") != "verified" or u.get("provenance_tier") != p6_graph.TIER_VERIFIED or p6_graph.is_legacy_cache_unit(u):
            problems.append(f"ANCHOR_NOT_VERIFIED_DRAWN:{lab}")
            continue
        if u["unit_uid"] in seen:
            continue
        seen.add(u["unit_uid"])
        resolved.append({"label": u.get("label"), "unit_uid": u["unit_uid"], "product_label": u.get("product_label"),
                         "smiles": u.get("product_smiles"), "tier": u.get("provenance_tier")})
    return resolved, problems


def _apply_structure_gap_p6(unit: dict[str, Any], payload: Mapping[str, Any], rnd: int) -> dict[str, Any]:
    res = _apply_structure_gap(unit, payload, rnd)
    unit["provenance_tier"] = p6_graph.TIER_UNRESOLVED
    recheck_actions = {"NOT_A_REACTION", "RETROSYNTHETIC_CARTOON", "MULTI_STEP", "NEEDS_UNIT_SPLIT", "NEEDS_ARROW_LEVEL_SPLIT", "UNIT_SPLIT", "NEEDS_ARROW_SPLIT", "MULTI_PRODUCT", "NO_SINGLE_PRODUCT"}
    if str(res.get("suggested_action") or "") in recheck_actions:
        unit["gap_codes"] = sorted(set(list(unit.get("gap_codes") or []) + ["NEEDS_TOPOLOGY_RECHECK"]))
    unit["derivation"] = dict(unit.get("derivation") or {})
    unit["derivation"].update({"status": "gap", "gap_suggested_action": res.get("suggested_action"), "gap_codes": unit.get("gap_codes") or [], "at": _utc_now()})
    return res


def _handle_structure_result_p6(conn, meta, payload, task, units, state_dir, ws) -> tuple[dict[str, Any], list[str]]:
    paper = meta["paper_id"]
    warnings: list[str] = []
    label = str(payload.get("label") or task.get("label") or "").strip()
    unit = _find_unit(units, label) if label else None
    if unit is None:
        raise SkillError("UNKNOWN_LABEL", f"structure result label does not match any ledger unit: {label!r}")
    if task.get("unit_uid") and task["unit_uid"] != unit["unit_uid"]:
        raise SkillError("TASK_UNIT_MISMATCH", f"task {task['task_id']} targets unit {task.get('label')!r}, payload label is {label!r}")
    if task.get("label") and task["label"] != unit.get("label"):
        raise SkillError("TASK_UNIT_MISMATCH", f"task label {task.get('label')!r} != payload unit label {unit.get('label')!r}")
    try:
        rnd = int(payload.get("round_id", task.get("round_id")))
    except (TypeError, ValueError):
        raise SkillError("INVALID_PAYLOAD", "round_id must be an integer")
    limits = meta.get("limits") or DEFAULT_LIMITS
    if rnd > int(limits.get("max_macro_rounds", MAX_MACRO_ROUNDS)):
        raise SkillError("ROUND_LIMIT_EXCEEDED", f"round_id {rnd} exceeds max_macro_rounds={limits.get('max_macro_rounds')}")
    if rnd != int(task.get("round_id") or 1) or rnd != int(unit.get("round_id") or 1):
        raise SkillError("ROUND_MISMATCH", f"payload round_id {rnd} != task/unit round_id {task.get('round_id')}/{unit.get('round_id')}; use the round_id from the current task")
    if int(unit.get("repair_count") or 0) > int(limits.get("max_repair", MAX_REPAIR)):
        raise SkillError("REPAIR_LIMIT_EXCEEDED", f"unit {unit.get('label')} repair_count exceeds max_repair={limits.get('max_repair')}")
    if unit.get("status") in TERMINAL_STATUSES:
        raise SkillError("UNIT_TERMINAL", f"unit {unit.get('label')} is already {unit.get('status')}; no further structure commits")
    if unit.get("status") not in {"pending", "repair_pending", "awaiting_visual_review"}:
        raise SkillError("UNIT_NOT_PENDING_STRUCTURE", f"unit {unit.get('label')} status {unit.get('status')!r} does not accept a structure result")

    suggestion = str(payload.get("suggested_action") or payload.get("action") or "").strip().upper()
    gap_codes = [str(x).strip() for x in (payload.get("gap_codes") or []) if str(x).strip()]
    no_product = not str(payload.get("product_smiles", payload.get("smiles")) or "").strip()
    if no_product and (suggestion in GAP_ACTIONS or bool(gap_codes) or str(payload.get("status") or "").lower() in {"needs_review", "gap"}):
        gap_result = _apply_structure_gap_p6(unit, payload, rnd)
        return gap_result, []

    product_raw = payload.get("product_smiles", payload.get("smiles"))
    if not isinstance(product_raw, str) or not product_raw.strip():
        raise SkillError("PRODUCT_SMILES_REQUIRED", "product_smiles is required (canonical_smiles returned by verify-chem)")
    react_raw = payload.get("reactant_smiles", payload.get("reactants"))
    react_list = _normalise_reactants(react_raw)
    if not react_list:
        raise SkillError("REACTANT_SMILES_REQUIRED",
                         "reactant_smiles is required and non-empty: list every reactant (shared + per-row substrate) as tool-verified SMILES",
                         {"label": unit.get("label")})
    abbrev_specs = _abbrev_specs(payload.get("abbrev", payload.get("abbreviations")))
    ev_raw = payload.get("evidence_refs")
    ev = _normalise_evidence_checked(ev_raw, require_quote=True) if ev_raw not in (None, "", []) else list(unit.get("evidence") or [])
    if not ev:
        raise SkillError("EVIDENCE_REQUIRED", "at least one evidence_ref with doc_id, positive page and quote is required")
    try:
        product_ver = _verify_chem(product_raw, abbrev_specs)
    except SkillError as exc:
        raise SkillError(exc.code if exc.code in {"INVALID_SMILES", "UNKNOWN_ABBREV", "AMBIGUOUS_ABBREV", "BAD_ABBREV", "SANITIZE_FAILED", "UNSUPPORTED_DUMMY"} else "INVALID_SMILES",
                         f"product_smiles rejected by verify-chem: {exc.message}", {"label": unit.get("label"), "product_smiles": product_raw, **exc.detail})
    if not product_ver.get("valid") or product_ver.get("has_dummy") or not product_ver.get("canonical_smiles"):
        raise SkillError("INVALID_SMILES", "product_smiles is invalid or still contains dummy atoms after abbreviation expansion", {"label": unit.get("label")})
    canonical = str(product_ver["canonical_smiles"])
    canonical_reactants: list[str] = []
    for r in react_list:
        try:
            rv = _verify_chem(r, abbrev_specs)
        except SkillError as exc:
            raise SkillError("INVALID_SMILES", f"reactant_smiles rejected by verify-chem: {exc.message}", {"reactant": r, "label": unit.get("label")})
        if not rv.get("valid") or rv.get("has_dummy") or not rv.get("canonical_smiles"):
            raise SkillError("INVALID_SMILES", f"reactant_smiles is invalid or still has dummy atoms: {r!r}", {"reactant": r, "label": unit.get("label")})
        cl = str(rv["canonical_smiles"])
        if cl not in canonical_reactants:
            canonical_reactants.append(cl)
    atom_balance: dict[str, Any] = {}
    try:
        diff = _verify_chem(canonical, [], canonical_reactants)
        atom_balance = {"atom_diff": diff.get("atom_diff"), "atoms_balanced": diff.get("atoms_balanced")}
    except SkillError:
        atom_balance = {}
    p6c = bool(meta.get("p6c_mode"))
    try:
        outcome = p6_graph.normalize_outcome(payload.get("reaction_outcome") or unit.get("reaction_outcome"))
    except p6_graph.GraphValidationError as exc:
        raise SkillError(exc.code, exc.message, exc.detail)
    if p6c and outcome is None:
        raise SkillError("REACTION_OUTCOME_REQUIRED", "P6-C requires reaction_outcome for every structure result: formed|not_formed|trace|complex_mixture", {"label": unit.get("label")})
    unit["reaction_outcome"] = outcome or (unit.get("reaction_outcome") or "formed")
    if p6c:
        sv_in = payload.get("step_verify")
        if not isinstance(sv_in, Mapping) or sv_in.get("passed") is not True:
            raise SkillError("STEP_VERIFY_REQUIRED",
                             "P6-C requires a successful step_verify result (all applicable layers passed) embedded in every structure payload",
                             {"label": unit.get("label")})
        layers_in = sv_in.get("layers") if isinstance(sv_in.get("layers"), Mapping) else {}
        if not layers_in:
            raise SkillError("STEP_VERIFY_LAYERS_REQUIRED", "step_verify must include non-empty layers", {"label": unit.get("label")})
        sv_bad = [k for k, v in layers_in.items() if isinstance(v, Mapping) and v.get("passed") is False]
        if sv_bad:
            raise SkillError("STEP_VERIFY_FAILED", f"step_verify reports failed layers: {sv_bad}", {"label": unit.get("label"), "failed_layers": sv_bad})

    tier_raw = payload.get("provenance_tier", payload.get("structure_tier"))
    if tier_raw in (None, ""):
        tier_raw = unit.get("provenance_hint") or (p6_graph.TIER_VERIFIED if unit.get("drawn_product", True) else p6_graph.TIER_SINGLE)
        warnings.append(f"PROVENANCE_TIER_DEFAULTED:{tier_raw}")
    try:
        tier = p6_graph.normalize_tier(tier_raw)
    except p6_graph.GraphValidationError as exc:
        raise SkillError(exc.code, exc.message, exc.detail)
    if tier == p6_graph.TIER_UNRESOLVED:
        raise SkillError("TIER_CONFLICT", "a structure payload with a product cannot be committed as UNRESOLVED_GAP; omit product_smiles and use suggested_action for a gap")
    deriv_in = payload.get("derivation") if isinstance(payload.get("derivation"), Mapping) else {}
    derivation = dict(unit.get("derivation") or {})
    derivation.update(dict(deriv_in))
    derivation.update({"tier": tier, "method": str(derivation.get("method") or ("drawn_visual_hrms" if tier == p6_graph.TIER_VERIFIED else "anchor_derivation")), "at": _utc_now()})
    anchor_labels = derivation.get("anchor_labels") or payload.get("anchor_labels") or []
    if isinstance(anchor_labels, (str, bytes)):
        anchor_labels = [anchor_labels]
    anchor_labels = [str(x).strip() for x in anchor_labels if str(x).strip()]
    anchors, anchor_problems = _p6_resolve_anchor_labels(units, anchor_labels, unit["unit_uid"])
    bridge_result: dict[str, Any] = {}
    compare_raw = payload.get("compare_image")
    compare = _resolve_asset(compare_raw, ws, state_dir)
    if compare_raw not in (None, "") and compare is None:
        raise SkillError("COMPARE_IMAGE_NOT_FOUND", f"compare_image not found: {compare_raw}")
    crop_raw = payload.get("crop_path") or unit.get("crop_path")
    crop = _resolve_asset(crop_raw, ws, state_dir) if crop_raw not in (None, "") else None
    if crop_raw not in (None, "") and crop is None:
        raise SkillError("CROP_IMAGE_NOT_FOUND", f"crop_path not found: {crop_raw}")
    inline_review = payload.get("visual_review") if isinstance(payload.get("visual_review"), Mapping) else None

    if tier == p6_graph.TIER_VERIFIED:
        if unit.get("drawn_product") is False:
            raise SkillError("TIER_REQUIRES_DRAWN_PRODUCT", "VERIFIED_DRAWN requires the product node to be drawn in the original scheme; use INFERRED_* for undrawn nodes")
        if not compare:
            raise SkillError("COMPARE_IMAGE_REQUIRED", "VERIFIED_DRAWN requires a Ketcher side-by-side compare_image (render-mol --renderer ketcher --compare-crop <crop>)")
        if p6c:
            if not crop:
                raise SkillError("CROP_PATH_REQUIRED", "P6-C VERIFIED_DRAWN requires crop_path pointing to the high-resolution original-molecule crop under the isolated state tree", {"label": unit.get("label")})
            renderer = str(payload.get("compare_renderer") or "").strip().lower()
            if renderer != "ketcher" and "ketcher" not in compare.casefold():
                raise SkillError("KETCHER_COMPARE_REQUIRED", "P6-C VERIFIED_DRAWN requires a Ketcher compare image (render-mol --renderer ketcher)", {"label": unit.get("label")})
            if not inline_review or str(inline_review.get("verdict") or "").strip().upper() not in PASS_VERDICTS:
                raise SkillError("VISUAL_PASS_REQUIRED", "P6-C VERIFIED_DRAWN requires a recorded passing visual review (inline visual_review verdict MATCH) in the same commit", {"label": unit.get("label")})
            unit["visual_gate"] = {"crop_path": crop, "compare_image": compare,
                                   "crop_sha256": hashlib.sha256(Path(crop).read_bytes()).hexdigest() if crop else None,
                                   "compare_sha256": hashlib.sha256(Path(compare).read_bytes()).hexdigest() if compare else None,
                                   "renderer": "ketcher", "visual_verdict": "MATCH", "review_source": "inline_structure_result"}
            unit["crop_path"] = crop
    elif tier == p6_graph.TIER_BRIDGED:
        if len(anchors) < 2:
            raise SkillError("BRIDGE_ANCHORS_REQUIRED", "INFERRED_BRIDGED requires >=2 distinct VERIFIED_DRAWN anchor labels resolving in this paper",
                             {"anchor_labels": anchor_labels, "anchor_problems": anchor_problems, "resolved": anchors})
        terminal = derivation.get("bridge_terminal_smiles") or payload.get("bridge_terminal_smiles")
        target_smiles = derivation.get("bridge_target_smiles") or payload.get("bridge_target_smiles")
        target_label = derivation.get("bridge_target_label")
        closure_ok = False
        closure_kind = None
        if terminal and target_smiles:
            bridge_result = _p6_bridge_check(str(terminal), str(target_smiles)); closure_kind = "terminal_vs_target"
            closure_ok = bool(bridge_result.get("closed"))
        if not closure_ok:
            if target_smiles:
                bridge_result = _p6_bridge_check(canonical, str(target_smiles)); closure_kind = "candidate_vs_target_smiles"
                closure_ok = bool(bridge_result.get("closed"))
            elif target_label:
                tu = _p6_anchor_lookup(units, target_label, unit["unit_uid"])
                if tu is None or tu.get("structure_state") != "verified" or tu.get("provenance_tier") != p6_graph.TIER_VERIFIED:
                    raise SkillError("BRIDGE_TARGET_NOT_VERIFIED", f"bridge_target_label {target_label!r} is not a VERIFIED_DRAWN anchor unit")
                target_smiles = tu.get("product_smiles")
                bridge_result = _p6_bridge_check(canonical, str(target_smiles)); closure_kind = "candidate_vs_target_label"
                closure_ok = bool(bridge_result.get("closed"))
            else:
                raise SkillError("BRIDGE_TARGET_REQUIRED", "INFERRED_BRIDGED requires bridge_target_smiles or bridge_target_label, or bridge_terminal_smiles + bridge_target_smiles")
        if not closure_ok:
            raise SkillError("BRIDGE_NOT_CLOSED", f"bridge-check failed ({bridge_result.get('verdict') or 'NOT_CLOSED'}): predicted structure does not match target anchor with full stereochemistry",
                             {"bridge_check": bridge_result, "closure_kind": closure_kind})
        bridge_result["closure_kind"] = closure_kind
        derivation["bridge_check"] = bridge_result
        derivation["bridge_target_smiles"] = target_smiles
    elif tier == p6_graph.TIER_SINGLE:
        if len(anchors) < 1:
            raise SkillError("ANCHOR_REQUIRED", "INFERRED_SINGLE requires >=1 VERIFIED_DRAWN anchor label resolving in this paper",
                             {"anchor_labels": anchor_labels, "anchor_problems": anchor_problems})
        if not str(derivation.get("rationale") or payload.get("rationale") or "").strip():
            raise SkillError("DERIVATION_RATIONALE_REQUIRED", "INFERRED_SINGLE requires derivation.rationale (chemical logic) for later sampling")
    derivation["anchor_labels"] = anchor_labels
    derivation["anchors"] = anchors
    derivation["anchor_problems"] = anchor_problems
    derivation["atom_balance"] = atom_balance
    if derivation.get("steps") in (None, "", []):
        derivation["steps"] = [{"step_index": int(unit.get("step_index") or 1), "conditions": unit.get("conditions") or {}}]
    if not str(derivation.get("rationale") or "").strip():
        derivation["rationale"] = str(payload.get("notes") or payload.get("rationale") or "")
    now = _utc_now()
    route = str(payload.get("route_used") or payload.get("route") or payload.get("structure_source") or "").strip().lower()
    if "opsin" in route:
        struct_source = "opsin+verify-chem"
    elif "anchor" in route or "bridge" in route or "infer" in route:
        struct_source = route if "+verify-chem" in route else route + "+verify-chem"
    elif "template" in route:
        struct_source = "template-graft+verify-chem"
    elif "ocsr" in route:
        struct_source = "ocsr+verify-chem"
    elif route:
        struct_source = route if "+verify-chem" in route else route + "+verify-chem"
    else:
        struct_source = "p6-native+verify-chem"
    unit["product_smiles"] = canonical
    unit["reactant_smiles"] = canonical_reactants
    unit["reactant_source"] = str(payload.get("reactant_source") or "dsh-subagent+verify-chem")
    unit["formula"] = product_ver.get("formula")
    unit["exact_mass"] = product_ver.get("exact_mass")
    unit["structure_state"] = "verified"
    unit["route_used"] = route or None
    unit["structure_source"] = struct_source
    unit["compare_image"] = compare
    unit["refresh_required"] = False
    unit["legacy_cache"] = False
    unit["provenance_tier"] = tier
    unit["derivation"] = derivation
    unit["bridge_check"] = bridge_result
    unit["anchor_labels"] = anchor_labels
    unit["structure_origin"] = "p6_fresh"
    sv_store = dict(payload.get("step_verify") or {}) if isinstance(payload.get("step_verify"), Mapping) else {}
    sa_store = dict(payload.get("stereo_audit") or {}) if isinstance(payload.get("stereo_audit"), Mapping) else {}
    if not sa_store and isinstance(sv_store.get("stereo_audit"), Mapping):
        sa_store = dict(sv_store.get("stereo_audit"))
    if not sa_store and isinstance((sv_store.get("layers") or {}).get("stereo_audit"), Mapping):
        sa_store = dict((sv_store.get("layers") or {}).get("stereo_audit"))
    unit["step_verify"] = sv_store
    unit["stereo_audit"] = sa_store
    unit["stereo_flag"] = bool(payload.get("stereo_flag") or sv_store.get("stereo_flag") or sa_store.get("stereo_flag"))
    unit["verification"] = {"verify_chem": {"valid": True, "canonical_smiles": canonical, "formula": product_ver.get("formula")},
                            "atom_balance": atom_balance,
                            "anchor_resolution": {"resolved": anchors, "problems": anchor_problems}}
    for e in ev:
        if not any(x.get("doc_id") == e["doc_id"] and x.get("page") == e["page"] and _norm_quote(x.get("quote")) == _norm_quote(e.get("quote")) for x in unit.get("evidence") or []):
            unit.setdefault("evidence", []).append(e)
    if meta.get("p6c_mode"):
        try:
            from . import p6c_si_index
            idx = p6c_si_index.load_hrms_index(state_dir) or p6c_si_index.save_hrms_index(meta, state_dir)
            lut = p6c_si_index.lookup_by_formula(idx, str(product_ver.get("formula") or ""))
            if lut.get("backing"):
                unit["intermediate_hrms_backing"] = [dict(r) for r in (lut.get("records") or [])[:5]]
                unit["si_formula_lookup"] = {"formula": product_ver.get("formula"), "count": lut.get("count"), "unique": lut.get("unique")}
            p6c_si_index.bind_hrms_targets_to_units(meta, [unit], state_dir, force=False)
        except Exception:
            pass
    hrms_outcome = _check_unit_hrms(unit, meta)
    if hrms_outcome is None:
        unit["hrms_state"] = "missing"; unit["hrms_status"] = None
    hyp = {"hypothesis_id": "hyp-" + _sha_text(f"{unit['unit_uid']}|{canonical}|{rnd}|{now}")[:16],
           "smiles": canonical, "candidate_smiles": canonical, "reactant_smiles": list(canonical_reactants), "role": "product",
           "origin": f"p6_{route or 'subagent'}_verify_chem", "round_id": rnd, "provenance_tier": tier,
           "repair_count": int(unit.get("repair_count") or 0), "structure_source": struct_source, "route_used": route or None,
           "formula": product_ver.get("formula"), "exact_mass": product_ver.get("exact_mass"),
           "hrms_status": unit.get("hrms_status"), "hrms_result": dict(unit.get("hrms_result") or {}),
           "compare_image": compare, "evidence_refs": ev, "atom_balance": atom_balance,
           "derivation": derivation, "created_at": now}
    inline_failed = False; inline_suggestion = "NONE"; inline_hint = None
    if inline_review is not None:
        verdict = str(inline_review.get("verdict") or "").strip().upper()
        if verdict in PASS_VERDICTS:
            unit["visual_state"] = "verified"
            unit["visual_review"] = {"verdict": "MATCH", "issues": list(inline_review.get("issues") or []),
                                     "notes": inline_review.get("notes"), "source": "inline_structure_result", "round_id": rnd}
        elif verdict in FAIL_VERDICTS:
            inline_failed = True
            unit["visual_state"] = "conflict"
            unit["visual_review"] = {"verdict": "MISMATCH", "issues": list(inline_review.get("issues") or []),
                                     "notes": inline_review.get("notes"), "source": "inline_structure_result", "round_id": rnd}
            inline_suggestion = str(inline_review.get("suggested_action") or "REPAIR_STRUCTURE").upper()
            inline_hint = inline_review.get("recrop_bbox_pdf_points") or inline_review.get("bbox")
        else:
            raise SkillError("INVALID_VERDICT", f"inline visual_review verdict must be MATCH or MISMATCH, got {verdict!r}")
    if inline_failed:
        hyp["status"] = "needs_review"; hyp["review_reason"] = "VISUAL_MISMATCH"
        unit["hypotheses"].append(hyp)
        unit["repair_history"].append({"round_id": rnd, "repair_count": int(unit.get("repair_count") or 0),
                                       "reason": "INLINE_VISUAL_MISMATCH", "issues": list((unit.get("visual_review") or {}).get("issues") or []),
                                       "candidate_smiles": canonical, "compare_image": compare,
                                       "hrms_status": unit.get("hrms_status"), "suggested_action": inline_suggestion, "at": now})
        _register_failure(unit, meta, "VISUAL_MISMATCH", suggested_action=inline_suggestion, recrop_hint=inline_hint)
        return {"label": unit.get("label"), "canonical_smiles": canonical, "provenance_tier": tier,
                "compare_image": compare, "visual_verdict": "MISMATCH", "status": unit.get("status"),
                "repair_count": unit.get("repair_count"), "round_id": unit.get("round_id"), "warnings": warnings}, warnings
    if hrms_outcome == "mismatch":
        hyp["status"] = "needs_review"; hyp["review_reason"] = "HRMS_MISMATCH"
        unit["hypotheses"].append(hyp)
        unit["hrms_state"] = "conflict"
        unit["visual_state"] = "missing" if tier == p6_graph.TIER_VERIFIED else "not_applicable"
        _register_failure(unit, meta, "HRMS_MISMATCH", suggested_action="REPAIR_STRUCTURE")
        warnings.append("HRMS_MISMATCH_RETAINED")
        return {"label": unit.get("label"), "canonical_smiles": canonical, "provenance_tier": tier,
                "hrms_status": unit.get("hrms_status"), "hrms_result": unit.get("hrms_result"),
                "hrms_formula_delta": (unit.get("hrms_result") or {}).get("formula_delta"),
                "compare_image": compare, "status": unit.get("status"), "repair_count": unit.get("repair_count"),
                "round_id": unit.get("round_id"), "stop_reason": unit.get("stop_reason"), "warnings": warnings}, warnings
    hyp["status"] = "verified" if hrms_outcome == "match" else "structure_verified"
    unit["hypotheses"].append(hyp)
    if tier == p6_graph.TIER_VERIFIED:
        if inline_review is not None and unit.get("visual_state") == "verified":
            _finalize_unit(unit, meta)
        else:
            unit["visual_state"] = "missing"; unit["visual_review"] = {}
            unit["status"] = "awaiting_visual_review"; unit["stop_reason"] = "awaiting_visual_review"
            unit["pending_action"] = None; unit["review_packet"] = None
    elif tier == p6_graph.TIER_BRIDGED:
        unit["visual_state"] = "not_applicable"
        unit["visual_review"] = {"verdict": "NOT_APPLICABLE", "reason": "undrawn structure closed by deterministic bridge-check",
                                 "bridge_check": bridge_result, "source": "p6_bridge"}
        _finalize_unit(unit, meta)
    else:
        unit["visual_state"] = "not_applicable"
        unit["visual_review"] = {"verdict": "NOT_APPLICABLE", "reason": "single-anchor inference pending blind sampling"}
        unit["status"] = "needs_review"; unit["stop_reason"] = "INFERRED_SINGLE_PENDING_SAMPLING"
        unit["pending_action"] = None; unit["refresh_required"] = False
        unit["review_packet"] = {
            "schema": "chemex.p6-inferred-single.v1", "kind": "inferred_single",
            "label": unit.get("label"), "status": "needs_review", "reason": "INFERRED_SINGLE_PENDING_SAMPLING",
            "provenance_tier": tier, "candidate_smiles": canonical, "reactant_smiles": list(canonical_reactants),
            "derivation": derivation, "bridge_check": {}, "anchor_labels": anchor_labels,
            "formula": unit.get("formula"), "hrms_status": unit.get("hrms_status"), "hrms_result": dict(unit.get("hrms_result") or {}),
            "compare_image": compare, "crop_path": unit.get("crop_path"), "page": unit.get("page"), "doc_id": unit.get("doc_id"),
            "evidence_refs": ev, "can_be_auto_accepted": False,
            "questions": ["Single-anchor inferred structure: confirm against the route/SI or reject before any downstream use.",
                          "Marked yellow and excluded from the P6 90% accuracy numerator."],
            "at": now,
        }
    warnings_out = list(warnings)
    return {"label": unit.get("label"), "canonical_smiles": canonical, "product_smiles": canonical,
            "reactant_smiles": canonical_reactants, "formula": product_ver.get("formula"),
            "provenance_tier": tier, "derivation": derivation, "bridge_check": bridge_result,
            "hrms_status": unit.get("hrms_status"), "hrms_result": unit.get("hrms_result"),
            "compare_image": compare, "status": unit.get("status"), "repair_count": unit.get("repair_count"),
            "round_id": unit.get("round_id"), "warnings": warnings_out}, warnings_out


# ---- agent2_structure_result ----
def _handle_structure_result(conn, meta, payload, task, units, state_dir, ws) -> tuple[dict[str, Any], list[str]]:
    if meta.get("engine_version") == P6_ENGINE:
        return _handle_structure_result_p6(conn, meta, payload, task, units, state_dir, ws)
    paper = meta["paper_id"]
    warnings: list[str] = []
    label = str(payload.get("label") or task.get("label") or "").strip()
    unit = _find_unit(units, label) if label else None
    if unit is None:
        raise SkillError("UNKNOWN_LABEL", f"structure result label does not match any ledger unit: {label!r}")
    if task.get("unit_uid") and task["unit_uid"] != unit["unit_uid"]:
        raise SkillError("TASK_UNIT_MISMATCH", f"task {task['task_id']} targets unit {task.get('label')!r}, payload label is {label!r}")
    if task.get("label") and task["label"] != unit.get("label"):
        raise SkillError("TASK_UNIT_MISMATCH", f"task label {task.get('label')!r} != payload unit label {unit.get('label')!r}")
    rnd_raw = payload.get("round_id", task.get("round_id"))
    try:
        rnd = int(rnd_raw)
    except (TypeError, ValueError):
        raise SkillError("INVALID_PAYLOAD", "round_id must be an integer")
    limits = meta.get("limits") or DEFAULT_LIMITS
    if rnd > int(limits.get("max_macro_rounds", MAX_MACRO_ROUNDS)):
        raise SkillError("ROUND_LIMIT_EXCEEDED", f"round_id {rnd} exceeds max_macro_rounds={limits.get('max_macro_rounds')}")
    if rnd != int(task.get("round_id") or 1) or rnd != int(unit.get("round_id") or 1):
        raise SkillError("ROUND_MISMATCH", f"payload round_id {rnd} != task/unit round_id {task.get('round_id')}/{unit.get('round_id')}; use the round_id from the current task")
    if int(unit.get("repair_count") or 0) > int(limits.get("max_repair", MAX_REPAIR)):
        raise SkillError("REPAIR_LIMIT_EXCEEDED", f"unit {unit.get('label')} repair_count exceeds max_repair={limits.get('max_repair')}")
    if unit.get("status") in TERMINAL_STATUSES:
        raise SkillError("UNIT_TERMINAL", f"unit {unit.get('label')} is already {unit.get('status')}; no further structure commits")
    if unit.get("status") not in {"pending", "repair_pending", "awaiting_visual_review"}:
        raise SkillError("UNIT_NOT_PENDING_STRUCTURE", f"unit {unit.get('label')} status {unit.get('status')!r} does not accept a structure result")

    # Gap-aware terminal outcome: an agent may explicitly report that a scheme
    # unit is not one product+reactant reaction (multi-product panel, multi-step
    # branch, cartoon).  Never accept this path when a product_smiles is given.
    suggestion = str(payload.get("suggested_action") or payload.get("action") or "").strip().upper()
    gap_codes = [str(x).strip() for x in (payload.get("gap_codes") or []) if str(x).strip()]
    no_product = not str(payload.get("product_smiles", payload.get("smiles")) or "").strip()
    if no_product and (suggestion in GAP_ACTIONS or bool(gap_codes) or str(payload.get("status") or "").lower() in {"needs_review", "gap"}):
        gap_result = _apply_structure_gap(unit, payload, rnd)
        return gap_result, []

    product_raw = payload.get("product_smiles", payload.get("smiles"))
    if not isinstance(product_raw, str) or not product_raw.strip():
        raise SkillError("PRODUCT_SMILES_REQUIRED", "product_smiles is required (canonical_smiles returned by verify-chem)")
    react_raw = payload.get("reactant_smiles", payload.get("reactants"))
    react_list = _normalise_reactants(react_raw)
    if not react_list:
        raise SkillError("REACTANT_SMILES_REQUIRED",
                         "reactant_smiles is required and non-empty: list every reactant (shared + per-row substrate) as tool-verified SMILES",
                         {"label": unit.get("label")})
    abbrev_specs = _abbrev_specs(payload.get("abbrev", payload.get("abbreviations")))
    ev = _normalise_evidence_checked(payload.get("evidence_refs"), require_quote=True)
    compare_raw = payload.get("compare_image")
    compare = _resolve_asset(compare_raw, ws, state_dir)
    if compare_raw not in (None, "") and compare is None:
        raise SkillError("COMPARE_IMAGE_NOT_FOUND", f"compare_image not found: {compare_raw}")
    inline_review = payload.get("visual_review") if isinstance(payload.get("visual_review"), Mapping) else None
    if compare is None:
        raise SkillError("COMPARE_IMAGE_REQUIRED",
                         "compare_image is required: render a Ketcher side-by-side image via tool_cli render-mol --compare-crop <crop> and include its path",
                         {"label": unit.get("label")})
    try:
        product_ver = _verify_chem(product_raw, abbrev_specs)
    except SkillError as exc:
        raise SkillError(exc.code if exc.code in {"INVALID_SMILES", "UNKNOWN_ABBREV", "AMBIGUOUS_ABBREV", "BAD_ABBREV", "SANITIZE_FAILED", "UNSUPPORTED_DUMMY"} else "INVALID_SMILES",
                         f"product_smiles rejected by verify-chem: {exc.message}", {"label": unit.get("label"), "product_smiles": product_raw, **exc.detail})
    if not product_ver.get("valid"):
        raise SkillError("INVALID_SMILES", "verify-chem rejected product_smiles", {"label": unit.get("label")})
    if product_ver.get("has_dummy"):
        raise SkillError("INVALID_SMILES", "product_smiles still contains dummy atoms after abbreviation expansion; provide complete structures or valid abbrev definitions",
                         {"label": unit.get("label"), "product_smiles": product_raw})
    canonical = str(product_ver.get("canonical_smiles") or "")
    if not canonical:
        raise SkillError("INVALID_SMILES", "verify-chem returned no canonical_smiles")
    canonical_reactants: list[str] = []
    for r in react_list:
        try:
            rv = _verify_chem(r, abbrev_specs)
        except SkillError as exc:
            raise SkillError("INVALID_SMILES", f"reactant_smiles rejected by verify-chem: {exc.message}", {"reactant": r, "label": unit.get("label")})
        if not rv.get("valid") or rv.get("has_dummy") or not rv.get("canonical_smiles"):
            raise SkillError("INVALID_SMILES", f"reactant_smiles is invalid or still has dummy atoms: {r!r}", {"reactant": r, "label": unit.get("label")})
        cl = str(rv["canonical_smiles"])
        if cl not in canonical_reactants:
            canonical_reactants.append(cl)
    atom_balance: dict[str, Any] = {}
    try:
        diff = _verify_chem(canonical, [], canonical_reactants)
        atom_balance = {"atom_diff": diff.get("atom_diff"), "atoms_balanced": diff.get("atoms_balanced")}
    except SkillError:
        atom_balance = {}
    now = _utc_now()
    route = str(payload.get("route_used") or payload.get("route") or payload.get("structure_source") or "").strip().lower()
    if "opsin" in route:
        struct_source = "opsin+verify-chem"
    elif "template" in route:
        struct_source = "template-graft+verify-chem"
    elif "ocsr" in route:
        struct_source = "ocsr+verify-chem"
    elif route:
        struct_source = route if "+verify-chem" in route else route + "+verify-chem"
    else:
        struct_source = "dsh-subagent+verify-chem"
    unit["product_smiles"] = canonical
    unit["reactant_smiles"] = canonical_reactants
    unit["reactant_source"] = "dsh-subagent+verify-chem"
    unit["formula"] = product_ver.get("formula")
    unit["exact_mass"] = product_ver.get("exact_mass")
    unit["structure_state"] = "verified"
    unit["route_used"] = route or None
    unit["structure_source"] = struct_source
    unit["compare_image"] = compare
    unit["refresh_required"] = False
    if (unit.get("provenance") or {}).get("structure_refresh_required"):
        unit["provenance"]["structure_refresh_required"] = False
        unit["provenance"]["structure_refresh_completed_at"] = now
    for e in ev:
        if not any(x.get("doc_id") == e["doc_id"] and x.get("page") == e["page"] and _norm_quote(x.get("quote")) == _norm_quote(e.get("quote")) for x in unit["evidence"]):
            unit["evidence"].append(e)
    hrms_outcome = _check_unit_hrms(unit, meta)
    if hrms_outcome is None:
        unit["hrms_state"] = "missing"; unit["hrms_status"] = None
    hyp = {"hypothesis_id": "hyp-" + _sha_text(f"{unit['unit_uid']}|{canonical}|{rnd}|{now}")[:16],
           "smiles": canonical, "candidate_smiles": canonical, "reactant_smiles": list(canonical_reactants), "role": "product",
           "origin": f"dsh_{route or 'subagent'}_verify_chem", "round_id": rnd,
           "repair_count": int(unit.get("repair_count") or 0),
           "structure_source": struct_source, "route_used": route or None,
           "formula": product_ver.get("formula"), "exact_mass": product_ver.get("exact_mass"),
           "hrms_status": unit.get("hrms_status"), "hrms_result": dict(unit.get("hrms_result") or {}),
           "compare_image": compare, "evidence_refs": ev, "atom_balance": atom_balance, "created_at": now}
    inline_failed = False
    inline_suggestion = "NONE"
    inline_hint = None
    if inline_review is not None:
        verdict = str(inline_review.get("verdict") or "").strip().upper()
        if verdict in PASS_VERDICTS:
            unit["visual_state"] = "verified"
            unit["visual_review"] = {"verdict": "MATCH", "issues": list(inline_review.get("issues") or []),
                                     "notes": inline_review.get("notes"), "source": "inline_structure_result", "round_id": rnd}
        elif verdict in FAIL_VERDICTS:
            inline_failed = True
            unit["visual_state"] = "conflict"
            unit["visual_review"] = {"verdict": "MISMATCH", "issues": list(inline_review.get("issues") or []),
                                     "notes": inline_review.get("notes"), "source": "inline_structure_result", "round_id": rnd}
            inline_suggestion = str(inline_review.get("suggested_action") or "REPAIR_STRUCTURE").upper()
            inline_hint = inline_review.get("recrop_bbox_pdf_points") or inline_review.get("bbox")
        else:
            raise SkillError("INVALID_VERDICT", f"inline visual_review verdict must be MATCH or MISMATCH, got {verdict!r}")
    if inline_failed:
        hyp["status"] = "needs_review"; hyp["review_reason"] = "VISUAL_MISMATCH"
        unit["hypotheses"].append(hyp)
        unit["repair_history"].append({"round_id": rnd, "repair_count": int(unit.get("repair_count") or 0),
                                       "reason": "INLINE_VISUAL_MISMATCH", "issues": list((unit.get("visual_review") or {}).get("issues") or []),
                                       "candidate_smiles": canonical, "compare_image": compare,
                                       "hrms_status": unit.get("hrms_status"), "suggested_action": inline_suggestion, "at": now})
        _register_failure(unit, meta, "VISUAL_MISMATCH", suggested_action=inline_suggestion, recrop_hint=inline_hint)
        result = {"label": unit.get("label"), "canonical_smiles": canonical, "product_smiles": canonical,
                  "reactant_smiles": canonical_reactants, "formula": product_ver.get("formula"),
                  "hrms_status": unit.get("hrms_status"), "hrms_result": unit.get("hrms_result"),
                  "compare_image": compare, "visual_verdict": "MISMATCH", "status": unit.get("status"),
                  "repair_count": unit.get("repair_count"), "round_id": unit.get("round_id"), "warnings": warnings}
        return result, warnings
    if hrms_outcome == "mismatch":
        hyp["status"] = "needs_review"; hyp["review_reason"] = "HRMS_MISMATCH"
        unit["hypotheses"].append(hyp)
        unit["hrms_state"] = "conflict"
        unit["visual_state"] = "missing"
        _register_failure(unit, meta, "HRMS_MISMATCH", suggested_action="REPAIR_STRUCTURE")
        warnings.append("HRMS_MISMATCH_RETAINED")
        result = {"label": unit.get("label"), "canonical_smiles": canonical, "product_smiles": canonical,
                  "reactant_smiles": canonical_reactants, "formula": product_ver.get("formula"),
                  "hrms_status": unit.get("hrms_status"), "hrms_result": unit.get("hrms_result"),
                  "compare_image": compare, "status": unit.get("status"),
                  "repair_count": unit.get("repair_count"), "round_id": unit.get("round_id"),
                  "stop_reason": unit.get("stop_reason"), "warnings": warnings}
        return result, warnings
    hyp["status"] = "verified" if hrms_outcome == "match" else "structure_verified"
    unit["hypotheses"].append(hyp)
    if inline_review is not None and unit.get("visual_state") == "verified":
        _finalize_unit(unit, meta)
    else:
        unit["visual_state"] = "missing"
        unit["visual_review"] = {}
        unit["status"] = "awaiting_visual_review"
        unit["stop_reason"] = "awaiting_visual_review"
        unit["pending_action"] = None
        unit["review_packet"] = None
    result = {"label": unit.get("label"), "canonical_smiles": canonical, "product_smiles": canonical,
              "reactant_smiles": canonical_reactants, "formula": product_ver.get("formula"),
              "hrms_status": unit.get("hrms_status"), "hrms_result": unit.get("hrms_result"),
              "compare_image": compare, "status": unit.get("status"),
              "repair_count": unit.get("repair_count"), "round_id": unit.get("round_id"),
              "warnings": warnings}
    return result, warnings


# ---- agent2_visual_review ----
def _handle_visual_review(conn, meta, payload, task, units, state_dir, ws) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    label = str(payload.get("label") or task.get("label") or "").strip()
    unit = _find_unit(units, label) if label else None
    if unit is None:
        raise SkillError("UNKNOWN_LABEL", f"visual review label does not match any unit: {label!r}")
    if task.get("unit_uid") and task["unit_uid"] != unit["unit_uid"]:
        raise SkillError("TASK_UNIT_MISMATCH", f"task targets {task.get('label')!r}, payload label is {label!r}")
    rnd_raw = payload.get("round_id", task.get("round_id"))
    try:
        rnd = int(rnd_raw)
    except (TypeError, ValueError):
        raise SkillError("INVALID_PAYLOAD", "round_id must be an integer")
    if rnd > int((meta.get("limits") or DEFAULT_LIMITS).get("max_macro_rounds", MAX_MACRO_ROUNDS)):
        raise SkillError("ROUND_LIMIT_EXCEEDED", f"round_id {rnd} exceeds max_macro_rounds")
    if rnd != int(task.get("round_id") or 1) or rnd != int(unit.get("round_id") or 1):
        raise SkillError("ROUND_MISMATCH", f"payload round_id {rnd} != task/unit round_id {task.get('round_id')}/{unit.get('round_id')}")
    verdict_raw = payload.get("verdict")
    if not isinstance(verdict_raw, str) or verdict_raw.strip().upper() not in (PASS_VERDICTS | FAIL_VERDICTS):
        raise SkillError("INVALID_VERDICT", "verdict must be MATCH or MISMATCH")
    verdict = "MATCH" if verdict_raw.strip().upper() in PASS_VERDICTS else "MISMATCH"
    issues = [str(x) for x in (payload.get("issues") or []) if str(x).strip()]
    suggested = str(payload.get("suggested_action") or "").strip().upper()
    if suggested in {"", "NONE", "NO_ACTION"}:
        suggested = "NONE"
    hint_raw = payload.get("recrop_bbox_pdf_points") or payload.get("bbox") or payload.get("recrop_bbox")
    hint = _norm_bbox(hint_raw) if hint_raw is not None else None
    if hint_raw is not None and hint is None:
        raise SkillError("BAD_BBOX", "recrop_bbox_pdf_points must be four PDF-point numbers [x0,y0,x1,y1]")
    if unit.get("status") != "awaiting_visual_review":
        raise SkillError("UNIT_NOT_AWAITING_VISUAL", f"unit {unit.get('label')} is {unit.get('status')!r}, not awaiting_visual_review")
    if not unit.get("compare_image"):
        raise SkillError("COMPARE_IMAGE_MISSING", "unit has no compare_image to review")
    now = _utc_now()
    review = {"verdict": verdict, "issues": issues, "notes": payload.get("notes"),
              "suggested_action": suggested, "recrop_bbox_pdf_points": hint,
              "compare_image": unit.get("compare_image"), "reviewer": SUBAGENTS["agent2_visual_review"],
              "round_id": rnd, "reviewed_at": now}
    unit["visual_review"] = review
    if verdict == "MATCH":
        unit["visual_state"] = "verified"
        _finalize_unit(unit, meta)
        result = {"label": unit.get("label"), "verdict": "MATCH", "status": unit.get("status"),
                  "repair_count": unit.get("repair_count"), "round_id": unit.get("round_id")}
        return result, warnings
    unit["visual_state"] = "conflict"
    if not issues:
        issues = ["visual_mismatch"]
    action = suggested if suggested in {"RECROP", "REPAIR_STRUCTURE"} else "REPAIR_STRUCTURE"
    _register_failure(unit, meta, "VISUAL_MISMATCH", suggested_action=action, recrop_hint=hint)
    result = {"label": unit.get("label"), "verdict": "MISMATCH", "issues": issues, "suggested_action": action,
              "status": unit.get("status"), "repair_count": unit.get("repair_count"), "round_id": unit.get("round_id"),
              "stop_reason": unit.get("stop_reason")}
    return result, warnings


# ---- recrop_result ----
def _handle_recrop_result(conn, meta, payload, task, units, state_dir, ws) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    label = str(payload.get("label") or task.get("label") or "").strip()
    unit = _find_unit(units, label) if label else None
    if unit is None:
        raise SkillError("UNKNOWN_LABEL", f"recrop label does not match any unit: {label!r}")
    if task.get("unit_uid") and task["unit_uid"] != unit["unit_uid"]:
        raise SkillError("TASK_UNIT_MISMATCH", f"task targets {task.get('label')!r}, payload label is {label!r}")
    rnd_raw = payload.get("round_id", task.get("round_id"))
    try:
        rnd = int(rnd_raw)
    except (TypeError, ValueError):
        raise SkillError("INVALID_PAYLOAD", "round_id must be an integer")
    if rnd > int((meta.get("limits") or DEFAULT_LIMITS).get("max_macro_rounds", MAX_MACRO_ROUNDS)):
        raise SkillError("ROUND_LIMIT_EXCEEDED", f"round_id {rnd} exceeds max_macro_rounds")
    if rnd != int(task.get("round_id") or 1) or rnd != int(unit.get("round_id") or 1):
        raise SkillError("ROUND_MISMATCH", f"payload round_id {rnd} != task/unit round_id {task.get('round_id')}/{unit.get('round_id')}")
    bbox_raw = payload.get("bbox_pdf_points") or payload.get("bbox") or payload.get("recrop_bbox_pdf_points")
    bbox = _norm_bbox(bbox_raw) if bbox_raw is not None else None
    if bbox_raw is not None and bbox is None:
        raise SkillError("BAD_BBOX", "bbox_pdf_points must be four PDF-point numbers [x0,y0,x1,y1]")
    crop_raw = payload.get("crop_path")
    crop_existing = _resolve_asset(crop_raw, ws, state_dir) if crop_raw not in (None, "") else None
    if crop_raw not in (None, "") and crop_existing is None:
        raise SkillError("CROP_NOT_FOUND", f"recrop crop_path not found: {crop_raw}")
    if bbox is None and crop_existing is None:
        raise SkillError("RECROP_BBOX_REQUIRED", "recrop_result requires bbox_pdf_points (or an existing crop_path)")
    try:
        zoom = float(payload.get("zoom") or 4.5)
    except (TypeError, ValueError):
        raise SkillError("INVALID_PAYLOAD", "zoom must be a number > 0")
    if not math.isfinite(zoom) or zoom <= 0 or zoom > 12:
        raise SkillError("INVALID_PAYLOAD", "zoom must be between 0 and 12")
    doc = next((d for d in (meta.get("documents") or []) if d.get("doc_id") == unit.get("doc_id")), None)
    pdf = (doc or {}).get("pdf_path")
    page = unit.get("page")
    new_crop: str | None = None
    if bbox is not None and pdf and page:
        out = state_dir / "crops" / f"{_slug(unit.get('label') or unit['unit_uid'])}_recrop_r{rnd}.png"
        try:
            new_crop = _render_crop_png(pdf, int(page), bbox, out, zoom=zoom, padding=2.0)
        except Exception as exc:
            raise SkillError("RECROP_RENDER_FAILED", f"render-crop failed for {unit.get('label')} page {page}: {type(exc).__name__}: {exc}")
    if new_crop is None and crop_existing is not None:
        new_crop = crop_existing
    if new_crop is None:
        raise SkillError("RECROP_RENDER_FAILED", "could not render recrop and no existing crop_path was supplied")
    now = _utc_now()
    previous = unit.get("crop_path")
    hist = list(unit.get("recrop_history") or [])
    hist.append({"round_id": rnd, "repair_count": int(unit.get("repair_count") or 0), "bbox_pdf_points": bbox,
                 "crop_path": new_crop, "previous_crop_path": previous, "page": page, "doc_id": unit.get("doc_id"),
                 "zoom": zoom, "reason": payload.get("reason") or "", "task_id": task.get("task_id"), "at": now})
    unit["recrop_history"] = hist
    unit["crop_path"] = new_crop
    if bbox is not None:
        unit["crop_bbox_pdf_points"] = bbox
    unit["pending_action"] = None
    if unit.get("status") in {"repair_pending", "pending"}:
        unit["status"] = "repair_pending"
        unit["stop_reason"] = "repair:recropped"
    result = {"label": unit.get("label"), "crop_path": new_crop, "previous_crop_path": previous,
              "bbox_pdf_points": bbox, "round_id": rnd, "repair_count": int(unit.get("repair_count") or 0),
              "status": unit.get("status"), "recrop_history_len": len(hist)}
    return result, warnings


# ---- P6: reaction graph survey ----
# ---- P6: reaction graph survey ----
def _p6_evidence_with_defaults(raw: Any, doc_id: str | None, page: int | None, fallback_quote: str | None = None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in raw if isinstance(raw, (list, tuple)) else []:
        if not isinstance(item, Mapping):
            continue
        e = dict(item)
        if not str(e.get("doc_id") or "").strip() and doc_id:
            e["doc_id"] = doc_id
        if (e.get("page") in (None, "")) and page is not None:
            e["page"] = int(page)
        if not str(e.get("quote") or "").strip() and fallback_quote:
            e["quote"] = fallback_quote
        out.append(e)
    return out


def _p6_pick_unit_label(graph: Mapping[str, Any], edge: Mapping[str, Any], units: Sequence[Mapping[str, Any]], used: set[str]) -> str:
    """Stable unit label: reuse the P5 label for a single-edge graph, else graph.arrow."""
    gid = str(graph.get("graph_id") or "graph")
    hint = str(edge.get("unit_label_hint") or "").strip()
    if not hint:
        p5 = list(edge.get("existing_p5_labels") or []) or list(graph.get("existing_p5_labels") or [])
        if len(graph.get("edges") or []) == 1 and p5:
            hint = str(p5[0])
        elif len(graph.get("edges") or []) == 1 and len(edge.get("product_labels") or []) == 1:
            hint = str(edge["product_labels"][0])
        elif len(graph.get("edges") or []) == 1:
            hint = gid
        else:
            hint = f"{gid}.{edge.get('arrow_id')}"
    hint = _slug(hint, 64) or _slug(gid, 48) or "unit"
    cand = hint
    n = 2
    while cand in used or _find_unit(units, cand) is not None or _find_unit(units, gid) is not None and cand == gid:
        cand = f"{hint}-{n}"
        n += 1
    return cand


def _handle_reaction_graph(conn, meta, payload, task, units, state_dir, ws) -> tuple[dict[str, Any], list[str]]:
    """Ingest an Agent-1 reaction graph survey: topology first, then one unit per arrow.

    * not_applicable graphs are recorded and excluded from reaction counts/gaps.
    * each applicable edge becomes exactly one reaction unit (arrow_id / step_index).
    * no SMILES are invented here; structure tasks do the chemistry later.
    """
    paper = meta["paper_id"]
    warnings: list[str] = []
    target = task.get("target") or {}
    graphs_raw = payload.get("graphs")
    if not isinstance(graphs_raw, list) or not graphs_raw:
        raise SkillError("GRAPHS_REQUIRED", "reaction_graph payload requires a non-empty 'graphs' list")
    # default doc/page/image hints from task
    default_doc = payload.get("doc_id") or target.get("doc_id")
    default_page = payload.get("page") if payload.get("page") is not None else target.get("page")
    default_images = list(target.get("image_paths") or task.get("image_paths") or [])
    prepared = []
    for i, raw in enumerate(graphs_raw):
        if isinstance(raw, Mapping):
            g = dict(raw)
            if not g.get("doc_id") and default_doc:
                g["doc_id"] = default_doc
            if g.get("page") is None and default_page is not None:
                g["page"] = default_page
            if not g.get("image_paths"):
                g["image_paths"] = default_images
            prepared.append(g)
        else:
            prepared.append(raw)
    try:
        graphs = p6_graph.normalize_graph_batch({"graphs": prepared}, paper, default_doc_id=default_doc,
                                                 default_page=int(default_page) if default_page is not None else None,
                                                 default_image_paths=default_images,
                                                 strict_via=bool(meta.get("p6c_mode")))
    except p6_graph.GraphValidationError as exc:
        raise SkillError(exc.code, exc.message, exc.detail) from exc
    existing = {g["graph_id"] for g in _load_graphs(conn, paper)}
    for g in graphs:
        if g["graph_id"] in existing:
            raise SkillError("GRAPH_ALREADY_EXISTS", f"reaction graph {g['graph_id']!r} already exists for {paper}; rebuild with --force for a new survey")
    payload_ev_default = _p6_evidence_with_defaults(payload.get("evidence_refs"), default_doc, default_page)
    task_quote = str(target.get("caption") or target.get("scheme_caption") or "").strip() or None
    created_labels: list[str] = []
    all_graph_summaries: list[dict[str, Any]] = []
    for g in graphs:
        gid = g["graph_id"]
        doc_id = g.get("doc_id") or default_doc
        page = g.get("page") or default_page
        caption = g.get("caption") or task_quote or f"{gid} ({g.get('topology')})"
        g_ev_raw = _p6_evidence_with_defaults(g.get("evidence_refs"), doc_id, page, caption)
        if not g_ev_raw:
            g_ev_raw = _p6_evidence_with_defaults(payload_ev_default, doc_id, page, caption)
        try:
            g_ev = _normalise_evidence_checked(g_ev_raw, require_quote=True)
        except SkillError as exc:
            raise SkillError("GRAPH_EVIDENCE_REQUIRED", f"graph {gid!r}: " + exc.message, {"graph_id": gid})
        g["evidence_refs"] = g_ev
        g["caption"] = caption
        g["doc_id"] = doc_id
        g["page"] = int(page) if page is not None else None
        g["unit_uids"] = []
        g["unit_labels"] = []
        if g["topology"] == p6_graph.TOPOLOGY_NOT_APPLICABLE:
            if not str(g.get("reason") or "").strip():
                raise SkillError("NOT_APPLICABLE_REASON_REQUIRED", f"graph {gid!r} not_applicable requires reason")
            g["excluded_from_gaps"] = True
            _save_graph(conn, paper, g)
            all_graph_summaries.append(p6_graph.graph_summary(g))
            continue
        if bool(meta.get("p6c_mode")) and g.get("topology") != p6_graph.TOPOLOGY_NOT_APPLICABLE:
            missing_outcome = [str(e.get("arrow_id")) for e in (g.get("edges") or []) if not e.get("reaction_outcome")]
            if missing_outcome:
                raise SkillError("REACTION_OUTCOME_REQUIRED",
                                 f"P6-C graph {gid!r}: every reaction edge requires reaction_outcome in {list(p6_graph.OUTCOMES)}; missing for arrows {missing_outcome}",
                                 {"graph_id": gid, "arrow_ids": missing_outcome})
        if g.get("deduplicated"):
            # A general scope arrow (e.g. Scheme 3) may duplicate a row-by-row
            # table (Table 1).  Keep the graph for provenance but do not create
            # duplicate units / double-count coverage.
            g["excluded_from_gaps"] = True
            g["deduplicated_edges"] = len(g.get("edges") or [])
            _save_graph(conn, paper, g)
            all_graph_summaries.append(p6_graph.graph_summary(g))
            continue
        for edge in g["edges"]:
            edge_ev_raw = _p6_evidence_with_defaults(edge.get("evidence_refs"), doc_id, g.get("page"), caption)
            if not edge_ev_raw:
                edge_ev_raw = list(g_ev_raw)
            try:
                edge_ev = _normalise_evidence_checked(edge_ev_raw, require_quote=True)
            except SkillError as exc:
                raise SkillError("GRAPH_EDGE_EVIDENCE_REQUIRED", f"graph {gid!r} edge {edge.get('arrow_id')!r}: " + exc.message,
                                 {"graph_id": gid, "arrow_id": edge.get("arrow_id")})
            # merge graph + edge evidence on the unit
            unit_ev: list[dict[str, Any]] = []
            seen_ev = set()
            for e in list(g_ev) + list(edge_ev):
                k = (e.get("doc_id"), e.get("page"), _norm_quote(e.get("quote")))
                if k not in seen_ev:
                    seen_ev.add(k); unit_ev.append(e)
            used = set(created_labels)
            label = _p6_pick_unit_label(g, edge, units, used)
            created_labels.append(label)
            product_labels = list(edge.get("product_labels") or [])
            product_labels = [x for x in product_labels if x]
            reactant_labels = list(edge.get("reactant_labels") or [])
            unit = _new_unit(
                unit_uid=_unit_uid(paper, _family_id(paper, gid), label), label=label,
                labels=[label] + product_labels, family_id=_family_id(paper, gid),
                doc_id=doc_id, page=int(g["page"]) if g.get("page") is not None else None,
                kind="reaction_edge", status="pending",
                provenance={"source": "p6_reaction_graph", "graph_id": gid, "arrow_id": edge.get("arrow_id"),
                            "topology": g["topology"], "fresh": True},
            )
            alias_set = set([label] + product_labels + list(edge.get("existing_p5_labels") or []))
            if len(g.get("edges") or []) == 1:
                alias_set.update(g.get("existing_p5_labels") or [])
            unit["aliases"] = sorted(a for a in alias_set if a)
            unit["labels"] = [label] + product_labels
            unit["scheme_id"] = gid
            unit["graph_id"] = gid
            unit["scheme_topology"] = g["topology"]
            unit["arrow_id"] = edge.get("arrow_id")
            unit["step_index"] = int(edge.get("step_index") or 1)
            unit["route_id"] = f"{gid}:{edge.get('arrow_id')}"
            unit["product_node_ids"] = list(edge.get("to_node_ids") or [])
            unit["reactant_node_ids"] = list(edge.get("from_node_ids") or [])
            unit["via_node_ids"] = list(edge.get("via_node_ids") or [])
            unit["product_label"] = product_labels[0] if product_labels else None
            unit["reactant_labels"] = reactant_labels
            unit["drawn_product"] = all(bool((g.get("nodes_by_id") or {}).get(t, {}).get("drawn", True)) for t in unit["product_node_ids"]) if unit["product_node_ids"] else True
            unit["provenance_hint"] = edge.get("provenance_hint") or (p6_graph.TIER_VERIFIED if unit["drawn_product"] else p6_graph.TIER_SINGLE)
            unit["provenance_tier"] = p6_graph.TIER_UNRESOLVED
            unit["reaction_outcome"] = edge.get("reaction_outcome")
            unit["step_verify_required"] = bool(meta.get("p6c_mode"))
            unit["legacy_cache"] = False
            unit["conditions"] = dict(edge.get("conditions") or {})
            unit["yield_raw"] = edge.get("yield_raw")
            unit["yield_percent"] = edge.get("yield_percent")
            unit["row_text"] = edge.get("notes") or None
            unit["notes"] = edge.get("notes") or edge.get("provenance_tier_requested")
            unit["evidence"] = unit_ev
            node_hints = []
            for nid in unit["reactant_node_ids"] + unit["product_node_ids"] + list(unit["via_node_ids"] or []):
                n = (g.get("nodes_by_id") or {}).get(nid) or {}
                if n.get("anchor_hint"):
                    node_hints.append({"node_id": nid, "label": n.get("label"), "anchor_hint": n.get("anchor_hint")})
            unit["anchor_labels"] = [nid for nid in unit["reactant_node_ids"] + unit["product_node_ids"] if bool(((g.get("nodes_by_id") or {}).get(nid) or {}).get("is_anchor"))]
            unit["anchor_hints"] = node_hints
            unit["derivation"] = {"topology": g["topology"], "arrow_id": edge.get("arrow_id"),
                                  "step_index": unit["step_index"], "conditions": dict(unit["conditions"]),
                                  "hint": unit["provenance_hint"],
                                  "reaction_outcome": unit["reaction_outcome"],
                                  "skipped_steps": edge.get("skipped_steps") or 0,
                                  "via_node_ids": list(unit["via_node_ids"] or []),
                                  "anchor_hints": node_hints, "status": "not_started"}
            unit["page_image"] = _ensure_page_image(meta, state_dir, doc_id, int(g["page"]) if g.get("page") is not None else None, zoom=1.25)
            units.append(unit)
            edge["unit_uid"] = unit["unit_uid"]
            edge["unit_label"] = label
            g["unit_uids"].append(unit["unit_uid"])
            g["unit_labels"].append(label)
        _save_graph(conn, paper, g)
        all_graph_summaries.append(p6_graph.graph_summary(g))
    meta["reaction_graphs"] = all_graph_summaries
    meta["p6_graphs_committed"] = True
    counts = {"graphs": len(graphs), "applicable_graphs": sum(1 for g in graphs if g.get("applicable")),
              "not_applicable_graphs": sum(1 for g in graphs if not g.get("applicable")),
              "edges": sum(len(g.get("edges") or []) for g in graphs),
              "units_created": len(created_labels), "excluded_graphs": sorted(g["graph_id"] for g in graphs if not g.get("applicable")),
              "deduplicated_graphs": sorted(g["graph_id"] for g in graphs if g.get("deduplicated")),
              "topologies": {t: sum(1 for g in graphs if g["topology"] == t) for t in p6_graph.TOPOLOGIES}}
    if meta.get("p6c_mode"):
        try:
            from . import p6c_si_index
            idx = p6c_si_index.load_hrms_index(state_dir) or p6c_si_index.save_hrms_index(meta, state_dir)
            bind = p6c_si_index.bind_hrms_targets_to_units(meta, units, state_dir, force=False)
            counts["si_hrms_binding"] = {k: bind.get(k) for k in ("bound", "ambiguous", "unbound")}
        except Exception as exc:
            warnings.append(f"SI_HRMS_BIND_WARNING:{type(exc).__name__}:{exc}")
    result = {"graphs": counts, "units_created": created_labels, "warnings": warnings}
    return result, warnings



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


HANDLERS = {
    "agent3_text_prior": _handle_text_prior,
    "agent2_table_read": _handle_table_read,
    "agent2_structure_result": _handle_structure_result,
    "agent2_visual_review": _handle_visual_review,
    "recrop_result": _handle_recrop_result,
    "audit": _handle_audit,
    "reaction_graph": _handle_reaction_graph,
}


def skill_commit(paper: str, payload_path: str | Path, *, workspace: str | Path | None = None,
                 state_root: str | Path | None = None) -> dict[str, Any]:
    """Validate and apply one structured child payload; print result + next batch."""
    paper = _validate_paper(paper)
    ws = _workspace_root(workspace)
    pdir, db_path = _paper_paths(paper, ws, state_root)
    if not db_path.is_file():
        raise SkillError("PAPER_NOT_INITIALIZED", f"no skill state for {paper}; run chemex skill-init --paper {paper} first")
    payload, payload_file, sha = _read_payload(payload_path)
    conn = _connect(db_path)
    task_id_for_log: str | None = None
    kind_for_log: str = "unknown"
    try:
        meta0 = _load_meta(conn, paper)
        if meta0 is None:
            raise SkillError("PAPER_NOT_INITIALIZED", f"state database has no ledger for {paper}")
        _guard_payload(payload, ws)
        for k in ("paper_id", "paper"):
            if payload.get(k) is not None and str(payload[k]).strip() not in ("", paper):
                raise SkillError("PAPER_MISMATCH", f"payload {k}={payload[k]!r} does not match --paper {paper}")
        units = _load_units(conn, paper)
        tasks = _load_tasks(conn, paper)
        raw_task_id = payload.get("task_id") or payload.get("id")
        if raw_task_id:
            existing = next((t for t in tasks if t.get("task_id") == str(raw_task_id)), None)
            task_id_for_log = str(raw_task_id)
            if existing is not None and existing.get("status") == "committed":
                res = _idempotent_result(conn, existing, sha, pdir, paper)
                if res is not None:
                    return res
        task, kind = _resolve_commit_task(meta0, tasks, payload, paper)
        task_id_for_log = task["task_id"]
        kind_for_log = kind
        if task.get("status") == "committed":
            res = _idempotent_result(conn, task, sha, pdir, paper)
            if res is not None:
                return res
        if task.get("status") != "open":
            raise SkillError("TASK_NOT_OPEN", f"task {task['task_id']} is {task.get('status')!r}, not open")
        conn.execute("SAVEPOINT commit_item")
        try:
            result, warnings = HANDLERS[kind](conn, meta0, payload, task, units, pdir, ws)
            now = _utc_now()
            task["status"] = "committed"
            task["committed_at"] = now
            task["payload_sha256"] = sha
            task["result"] = {"kind": kind, "result": result, "warnings": warnings, "payload_file": str(payload_file)}
            _save_task(conn, paper, task)
            for u in units:
                _save_unit(conn, paper, u)
            meta0["updated_at"] = now
            conn.execute("RELEASE SAVEPOINT commit_item")
            _log_commit(conn, paper, task_id=task["task_id"], kind=kind, accepted=True, error_code=None,
                        payload_sha=sha, payload=payload, result=result)
            conn.commit()
        except SkillError:
            conn.execute("ROLLBACK TO SAVEPOINT commit_item")
            conn.execute("RELEASE SAVEPOINT commit_item")
            raise
        except Exception:
            conn.execute("ROLLBACK TO SAVEPOINT commit_item")
            conn.execute("RELEASE SAVEPOINT commit_item")
            raise
        units_after = _load_units(conn, paper)
        _plan_tasks(conn, meta0, units_after, pdir, ws)
        _write_review_packets(meta0, _load_units(conn, paper), pdir)
        conn.commit()
        _save_state_json(conn, paper, meta0, pdir)
        next_payload = _next_payload(conn, paper, meta0, pdir)
        _write_json_atomic(pdir / "next_batch.json", next_payload)
        return {"ok": True, "schema": SCHEMA, "command": "skill-commit", "paper": paper, "kind": kind,
                "task_id": task["task_id"], "accepted": True, "idempotent": False,
                "result": result, "warnings": warnings, "next": next_payload}
    except SkillError as exc:
        try:
            _log_commit(conn, paper, task_id=task_id_for_log, kind=kind_for_log, accepted=False,
                        error_code=exc.code, payload_sha=sha, payload=payload,
                        result={"error_code": exc.code, "message": exc.message, "detail": exc.detail})
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
        raise
    finally:
        conn.close()


# ---------------------------------------------------------------------------
def record_p6_gate(gate: Mapping[str, Any], *, workspace: str | Path | None = None,
                   state_root: str | Path | None = None, papers: Sequence[str] | None = None) -> dict[str, Any]:
    """Record a read-only p6_acceptance result into P6 state(s).

    The state machine never certifies human review itself: only a gate report
    whose four checks all passed (and which includes an adequate blind sample)
    can set manual_review_unlocked=true.  A human_confirmed payload is always
    rejected.  This is the single supported barn door between p6_acceptance and
    the P6 phase/lock state.
    """
    ws = _workspace_root(workspace)
    sroot = _state_root(ws, state_root)
    if not isinstance(gate, Mapping):
        raise SkillError("INVALID_GATE_REPORT", "gate report must be a JSON object")
    if gate.get("human_confirmed") not in (None, False):
        raise SkillError("HUMAN_CONFIRMATION_FORBIDDEN", "p6 gate reports must never carry human_confirmed")
    checks = gate.get("checks") if isinstance(gate.get("checks"), Mapping) else {}
    required = ("extractable_reaction_coverage", "structure_accuracy", "complete_slot_rate", "false_pass_rate")
    all_checks_pass = all(isinstance(checks.get(k), Mapping) and checks[k].get("passed") is True for k in required)
    all_pass = bool(gate.get("all_gates_passed") or gate.get("eligible")) and all_checks_pass
    requested_unlock = bool(gate.get("manual_review_unlocked") or gate.get("unlocked"))
    try:
        sample_size = int(gate.get("sample_size") or 0)
    except (TypeError, ValueError):
        sample_size = 0
    unlocked = bool(all_pass and requested_unlock and sample_size >= 20)
    now = _utc_now()
    record: dict[str, Any] = {
        "schema": "chemex.p6-gate.v1", "status": "unlocked" if unlocked else "frozen",
        "all_gates_passed": all_pass, "manual_review_unlocked": unlocked, "m4_frozen": not unlocked,
        "evaluated_at": gate.get("evaluated_at") or now, "recorded_at": now,
        "failures": list(gate.get("failures") or []), "thresholds": dict(gate.get("thresholds") or {}),
        "checks": {k: {"passed": bool((checks.get(k) or {}).get("passed")), "value": (checks.get(k) or {}).get("value"),
                       "status": (checks.get(k) or {}).get("status")} for k in required},
        "sample_size": sample_size, "human_confirmed": False,
        "reason": gate.get("reason") or ("all four P6 gates passed" if unlocked else "P6 gate remains frozen; see failures"),
    }
    dirs: list[Path] = []
    raw_dirs = [Path(str(p)) for p in ((gate.get("inputs") or {}).get("state_dirs") or []) if str(p)]
    if raw_dirs:
        dirs = raw_dirs
    elif papers:
        dirs = [sroot / _validate_paper(p) for p in papers]
    else:
        dirs = sorted(p for p in sroot.iterdir() if p.is_dir()) if sroot.is_dir() else []
    if not dirs:
        raise SkillError("NO_P6_STATE_DIRS", "no P6 state directories supplied or found")
    updated: list[dict[str, Any]] = []
    for pdir in dirs:
        pdir = pdir.resolve()
        db_path = pdir / "state.sqlite3" if pdir.is_dir() else pdir
        if not db_path.is_file():
            continue
        conn = _connect(db_path)
        try:
            row = conn.execute("SELECT paper_id, meta_json FROM papers LIMIT 1").fetchone()
            if row is None:
                continue
            paper = str(row["paper_id"])
            meta = _load_meta(conn, paper)
            if meta is None or meta.get("engine_version") != P6_ENGINE:
                raise SkillError("NOT_P6_STATE", f"{pdir} is not a P6 state directory")
            if meta.get("p6c_mode") and unlocked:
                proof = gate.get("blind_review") or {}
                if (sample_size != 25 or proof.get("random") != 25 or proof.get("highrisk") != 12
                        or not proof.get("packet_id") or proof.get("precheck_passed") is not True):
                    raise SkillError("BLIND_REVIEW_REQUIRED", "Use p6c_finalize after the full 25+12 blind review")
            meta["m4_state"] = "ready_for_review" if unlocked else "frozen_pending_blind_review"
            meta["p6_gate"] = dict(record, m4_state=meta["m4_state"], blind_review=gate.get("blind_review"))
            meta.setdefault("p6_policy", {})["m4_frozen"] = not unlocked
            _save_meta(conn, meta)
            conn.commit()
            units = _load_units(conn, paper)
            tasks = _load_tasks(conn, paper)
            phase, ready, audit_status = _compute_phase(meta, units, tasks)
            meta["phase"] = phase
            meta["audit_status"] = audit_status
            _save_meta(conn, meta)
            conn.commit()
            _save_state_json(conn, paper, meta, pdir)
            _write_json_atomic(pdir / "next_batch.json", _next_payload(conn, paper, meta, pdir))
            updated.append({"paper": paper, "phase": phase, "ready_for_human": ready,
                            "audit_status": audit_status, "manual_review_unlocked": unlocked})
        finally:
            conn.close()
    return {"ok": True, "command": "record-p6-gate", "gate_status": record["status"],
            "manual_review_unlocked": unlocked, "all_gates_passed": all_pass, "updated": updated}


# skill-audit-view
# ---------------------------------------------------------------------------
def _quick_paper_counts(db_path: Path) -> dict[str, Any] | None:
    conn = _connect_ro(db_path)
    if conn is None:
        return None
    try:
        row = conn.execute("SELECT meta_json FROM papers LIMIT 1").fetchone()
        if row is None:
            return None
        meta = _jloads(row["meta_json"], {}) or {}
        units = []
        for r in conn.execute("SELECT data_json FROM units").fetchall():
            u = _jloads(r["data_json"], None)
            if isinstance(u, dict):
                units.append(u)
        tasks = []
        for r in conn.execute("SELECT data_json FROM tasks").fetchall():
            t = _jloads(r["data_json"], None)
            if isinstance(t, dict):
                tasks.append(t)
        phase, ready, audit_status = _compute_phase(meta, units, tasks)
        s = _compute_summary(meta, units, tasks)
        return {"phase": phase, "ready_for_human": ready, "audit_status": audit_status,
                "units_total": s["units_total"], "passed": s["passed"], "needs_review": s["needs_review"],
                "pending": s["pending"], "repair_pending": s["repair_pending"],
                "missing_slots": s["missing_slots"], "hrms_conflicts": s["hrms_conflicts"],
                "visual_conflicts": s["visual_conflicts"], "review_packets": s["review_packets"],
                "pending_tasks": s["pending_tasks"], "audit_committed": s["audit_committed"],
                "refresh_pending": s["refresh_pending"]}
    except Exception:
        return None
    finally:
        conn.close()


def _audit_markdown(paper: str, meta: Mapping[str, Any], units: Sequence[Mapping[str, Any]], summary: Mapping[str, Any],
                    phase: str, open_tasks: Sequence[Mapping[str, Any]], packets: Sequence[Mapping[str, Any]],
                    generated_at: str) -> str:
    lines: list[str] = []
    lines.append(f"# ChemEx P5 audit view - {paper}")
    lines.append("")
    lines.append(f"- generated_at: {generated_at}")
    lines.append(f"- phase: **{phase}**")
    limits = meta.get("limits") or DEFAULT_LIMITS
    lines.append(f"- limits: max_repair={limits.get('max_repair')}, max_macro_rounds={limits.get('max_macro_rounds')}, no_legacy_structure_cache={bool(meta.get('no_legacy_structure_cache'))}")
    lines.append(f"- seed: {(meta.get('seed') or {}).get('source')} / refresh_policy={(meta.get('seed') or {}).get('refresh_policy')}")
    lines.append("- human confirmation: ONLY in the loopback review workbench; this state machine never confirms and never writes production.")
    lines.append("")
    lines.append("## Counts")
    lines.append("")
    lines.append("| metric | value |")
    lines.append("| --- | --- |")
    for k in ("units_total", "passed", "converged", "needs_review", "pending", "repair_pending",
              "awaiting_visual_review", "awaiting_hrms", "missing_slots", "hrms_conflicts", "visual_conflicts",
              "review_packets", "pending_tasks", "audit_committed", "audit_findings", "audit_dispatch", "refresh_pending"):
        v = summary.get(k)
        if isinstance(v, (list, dict)):
            v = json.dumps(v, ensure_ascii=False)
        lines.append(f"| {k} | {v} |")
    lines.append("")
    lines.append("## Units")
    lines.append("")
    lines.append("| label | status | structure | hrms | visual | repair | round | reactant | missing slots | review packet |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for u in units:
        ms = _unit_missing_slots(u)
        lines.append("| {label} | {status} | {st} | {hs} | {vs} | {rc} | {rnd} | {rx} | {ms} | {rp} |".format(
            label=u.get("label") or u.get("unit_uid"), status=u.get("status"), st=u.get("structure_state"),
            hs=f"{u.get('hrms_state')}/{u.get('hrms_status')}", vs=u.get("visual_state"),
            rc=u.get("repair_count"), rnd=u.get("round_id"),
            rx="yes" if u.get("reactant_smiles") else "MISSING",
            ms=", ".join(ms) or "-", rp="yes" if u.get("review_packet") else "no"))
    lines.append("")
    lines.append("## HRMS conflicts")
    lines.append("")
    if not summary.get("hrms_conflicts"):
        lines.append("_none_")
    else:
        lines.append("| label | status | observed formula | candidate ion formula | delta ppm |")
        lines.append("| --- | --- | --- | --- | --- |")
        for u in units:
            if str(u.get("hrms_status") or "").upper() in {"MISMATCH", "ERROR"} or u.get("hrms_state") == "conflict":
                lines.append(f"| {u.get('label')} | {u.get('hrms_status')} | {(u.get('hrms_target') or {}).get('observed_formula')} | {(u.get('hrms_result') or {}).get('calc_formula')} | {(u.get('hrms_result') or {}).get('delta_ppm')} |")
    lines.append("")
    lines.append("## Visual conflicts")
    lines.append("")
    vis = [u for u in units if u.get("visual_state") == "conflict"]
    if not vis:
        lines.append("_none_")
    else:
        for u in vis:
            lines.append(f"- **{u.get('label')}**: {u.get('visual_review')}")
    lines.append("")
    lines.append("## Review packets")
    lines.append("")
    if not packets:
        lines.append("_none_")
    else:
        for pk in packets:
            lines.append(f"- **{pk.get('label')}** - reason: {pk.get('reason')}; hrms_status: {pk.get('hrms_status')}; candidate: {str(pk.get('candidate_smiles'))[:80]}")
    lines.append("")
    lines.append("## Pending tasks")
    lines.append("")
    if not open_tasks:
        lines.append("_none_")
    else:
        lines.append("| task_id | kind | label | round | subagent |")
        lines.append("| --- | --- | --- | --- | --- |")
        for t in open_tasks:
            lines.append(f"| {t.get('task_id')} | {t.get('kind')} | {t.get('label') or t.get('table_id') or '-'} | {t.get('round_id')} | {SUBAGENTS.get(t.get('kind'), '-')} |")
    lines.append("")
    audit = meta.get("audit") or {}
    lines.append("## Audit")
    lines.append("")
    if audit.get("committed"):
        lines.append(f"- committed_at: {audit.get('committed_at')}; findings: {len(audit.get('findings') or [])}; dispatch: {len(audit.get('dispatch') or [])}")
        if audit.get("notes"):
            lines.append(f"- notes: {audit.get('notes')}")
    else:
        lines.append("- P5 audit not committed yet (legacy P4 audit counts are provenance only).")
    lines.append("")
    lines.append("_Generated by chemex skill-audit-view; read-only input for the loopback review workbench._")
    lines.append("")
    return "\n".join(lines)


def skill_audit_view(paper: str, *, workspace: str | Path | None = None, state_root: str | Path | None = None) -> dict[str, Any]:
    """Concise incremental audit summary + artifacts for the review workbench."""
    paper = _validate_paper(paper)
    ws = _workspace_root(workspace)
    pdir, db_path = _paper_paths(paper, ws, state_root)
    sroot = pdir.parent
    if not db_path.is_file():
        raise SkillError("PAPER_NOT_INITIALIZED", f"no skill state for {paper}; run chemex skill-init --paper {paper} first")
    conn = _connect(db_path)
    try:
        meta = _load_meta(conn, paper)
        if meta is None:
            raise SkillError("PAPER_NOT_INITIALIZED", f"state database has no ledger for {paper}")
        units = _load_units(conn, paper)
        tasks = _load_tasks(conn, paper)
        phase, ready, audit_status = _compute_phase(meta, units, tasks)
        summary = _compute_summary(meta, units, tasks)
        open_tasks = [t for t in tasks if t.get("status") == "open"]
    finally:
        conn.close()
    generated_at = _utc_now()
    packets_doc = _write_review_packets(meta, units, pdir)
    packets = packets_doc["packets"]
    hrms_conflicts = [{"label": u.get("label"), "hrms_status": u.get("hrms_status"),
                       "observed_formula": (u.get("hrms_target") or {}).get("observed_formula"),
                       "candidate_ion_formula": (u.get("hrms_result") or {}).get("calc_formula") or (u.get("hrms_result") or {}).get("candidate_ion_formula"),
                       "delta_ppm": (u.get("hrms_result") or {}).get("delta_ppm"),
                       "formula_match": (u.get("hrms_result") or {}).get("formula_match"),
                       "mass_match": (u.get("hrms_result") or {}).get("mass_match")}
                      for u in units if str(u.get("hrms_status") or "").upper() in {"MISMATCH", "ERROR"} or u.get("hrms_state") == "conflict"]
    visual_conflicts = [{"label": u.get("label"), "verdict": (u.get("visual_review") or {}).get("verdict"),
                         "issues": list((u.get("visual_review") or {}).get("issues") or []),
                         "repair_count": u.get("repair_count"), "round_id": u.get("round_id")}
                        for u in units if u.get("visual_state") == "conflict"]
    unit_rows = []
    for u in units:
        unit_rows.append({"label": u.get("label"), "labels": list(u.get("labels") or []), "unit_uid": u.get("unit_uid"),
                          "status": u.get("status"), "stop_reason": u.get("stop_reason"),
                          "structure_state": u.get("structure_state"), "hrms_state": u.get("hrms_state"),
                          "hrms_status": u.get("hrms_status"), "visual_state": u.get("visual_state"),
                          "repair_count": u.get("repair_count"), "round_id": u.get("round_id"),
                          "reactant_smiles": list(u.get("reactant_smiles") or []),
                          "missing_slots": _unit_missing_slots(u),
                          "compare_image": u.get("compare_image"), "crop_path": u.get("crop_path"),
                          "review_packet": bool(u.get("review_packet")),
                          "refresh_required": bool(u.get("refresh_required")),
                          "structure_source": u.get("structure_source")})
    hist_path = pdir / "audit_history.jsonl"
    previous: dict[str, Any] | None = None
    if hist_path.is_file():
        try:
            lines = [ln for ln in hist_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            if lines:
                previous = json.loads(lines[-1])
        except Exception:
            previous = None
    if isinstance(previous, Mapping) and isinstance(previous.get("counts"), Mapping):
        delta = {}
        for k in ("passed", "needs_review", "pending", "pending_tasks", "hrms_conflicts", "visual_conflicts", "review_packets", "missing_reactant_smiles"):
            pv = previous["counts"].get(k)
            nv = summary.get(k)
            if isinstance(pv, (int, float)) and isinstance(nv, (int, float)):
                delta[k] = int(nv) - int(pv)
    else:
        delta = {k: int(summary.get(k) or 0) for k in ("passed", "needs_review", "pending", "pending_tasks", "hrms_conflicts", "visual_conflicts", "review_packets")}
    base_paper_counts = {"phase": phase, "ready_for_human": ready, "audit_status": audit_status,
                         "units_total": summary["units_total"], "passed": summary["passed"],
                         "needs_review": summary["needs_review"], "pending": summary["pending"],
                         "repair_pending": summary["repair_pending"], "missing_slots": summary["missing_slots"],
                         "hrms_conflicts": summary["hrms_conflicts"], "visual_conflicts": summary["visual_conflicts"],
                         "review_packets": summary["review_packets"], "pending_tasks": summary["pending_tasks"],
                         "audit_committed": summary["audit_committed"], "refresh_pending": summary["refresh_pending"]}
    papers: dict[str, Any] = {}
    if sroot.is_dir():
        for d in sorted(sroot.iterdir()):
            if not d.is_dir() or not PAPER_RE.match(d.name) or not (d / "state.sqlite3").is_file():
                continue
            if d.name == paper:
                papers[d.name] = dict(base_paper_counts)
            else:
                qc = _quick_paper_counts(d / "state.sqlite3")
                if qc is not None:
                    papers[d.name] = qc
    papers[paper] = dict(base_paper_counts)
    audit = meta.get("audit") or {"committed": False, "findings": [], "dispatch": []}
    summary_doc = {"schema": "chemex.p5-audit-summary.v1", "paper_id": paper, "generated_at": generated_at,
                   "phase": phase, "ready_for_human": ready, "audit_status": audit_status,
                   "limits": meta.get("limits") or DEFAULT_LIMITS,
                   "no_legacy_structure_cache": bool(meta.get("no_legacy_structure_cache")),
                   "seed": {k: v for k, v in (meta.get("seed") or {}).items() if k in {"source", "refresh_policy", "legacy_audit_counts", "p4_out", "inspect"}},
                   "counts": summary, "delta_from_previous": delta,
                   "per_paper_counts": papers,
                   "hrms_conflicts": hrms_conflicts, "visual_conflicts": visual_conflicts,
                   "review_packets": [{"label": pk.get("label"), "reason": pk.get("reason"), "hrms_status": pk.get("hrms_status"),
                                       "candidate_smiles": pk.get("candidate_smiles"), "compare_image": pk.get("compare_image")} for pk in packets],
                   "pending_tasks": [{"task_id": t.get("task_id"), "kind": t.get("kind"), "label": t.get("label"),
                                      "table_id": t.get("table_id"), "round_id": t.get("round_id"),
                                      "subagent": SUBAGENTS.get(t.get("kind"), "chemex-subagent")} for t in open_tasks],
                   "units": unit_rows,
                   "audit": {"committed": bool(audit.get("committed")), "committed_at": audit.get("committed_at"),
                             "findings": audit.get("findings") or [], "dispatch": audit.get("dispatch") or [],
                             "notes": audit.get("notes") or "",
                             "legacy_seed_audit_counts": (meta.get("seed") or {}).get("legacy_audit_counts")},
                   "artifacts": {"state_json": str((pdir / "state.json").resolve()),
                                 "review_packets_json": str((pdir / "review_packets.json").resolve()),
                                 "audit_summary_json": str((pdir / "audit_summary.json").resolve()),
                                 "audit_summary_md": str((pdir / "audit_summary.md").resolve()),
                                 "audit_history_jsonl": str(hist_path.resolve())},
                   "human_confirmation": "loopback review workbench only; never via skill-commit or production DB"}
    _write_json_atomic(pdir / "audit_summary.json", summary_doc)
    md = _audit_markdown(paper, meta, units, summary, phase, open_tasks, packets, generated_at)
    (pdir / "audit_summary.md").write_text(md, encoding="utf-8", newline="\n")
    try:
        snap = {"generated_at": generated_at, "phase": phase, "counts": {k: summary.get(k) for k in (
            "units_total", "passed", "needs_review", "pending", "repair_pending", "awaiting_visual_review",
            "awaiting_hrms", "missing_slots", "missing_reactant_smiles", "hrms_conflicts", "visual_conflicts",
            "review_packets", "pending_tasks", "audit_committed")}}
        with open(hist_path, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(snap, ensure_ascii=False, sort_keys=True) + "\n")
    except OSError:
        pass
    out = dict(summary_doc)
    out.update({"ok": True, "schema": SCHEMA, "command": "skill-audit-view", "paper": paper,
                "summary": {"phase": phase, "passed": summary["passed"], "needs_review": summary["needs_review"],
                            "pending_units": summary["pending"] + summary["repair_pending"] + summary["awaiting_visual_review"] + summary["awaiting_hrms"],
                            "missing_slots": summary["missing_slots"],
                            "missing_reactant_smiles": len(summary["missing_reactant_smiles"]),
                            "hrms_conflicts": summary["hrms_conflicts"], "visual_conflicts": summary["visual_conflicts"],
                            "review_packets": summary["review_packets"], "pending_tasks": summary["pending_tasks"],
                            "audit_committed": summary["audit_committed"]}})
    return out


__all__ = ["SCHEMA", "SkillError", "MAX_REPAIR", "MAX_MACRO_ROUNDS", "SUBAGENTS", "EXPECTED_PAYLOAD",
           "skill_init", "skill_next", "skill_commit", "skill_audit_view"]
