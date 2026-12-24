from __future__ import annotations
import json
import sqlite3
from pathlib import Path
from typing import Any, Mapping, Sequence
from chemex.state.db import (
    COMMIT_KIND_ALIASES,
    COMMIT_TO_TASK,
    SCHEMA,
    SkillError,
    _in_prod_tree,
    _jdumps,
    _load_meta,
    _sha_text,
)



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
            raise SkillError("PRODUCTION_WRITE_FORBIDDEN", "skill-commit never writes the production database or data/reactions tree")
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
