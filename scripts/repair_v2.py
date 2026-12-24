#!/usr/bin/env python3
"""ChemEx V2 Phase 1 data repair for W440 stale flags, role taxonomy and sidecars.

Default mode is a read-only dry run.  --apply is accepted only for an explicitly
supplied isolated database and refuses the production data/reactions tree.

--apply performs three narrowly-scoped repairs:
  1. RXN-119191 and RXN-176529: when the active structure validates as valid,
     remove only PRODUCT_ONLY_STRUCTURE from reviewed_payload.flags and the
     mirrored reactions.flags column.  revision, review_status, updated_at,
     reviews rows and every other payload field are left untouched.
  2. reaction_role scope_candidate -> scope: only revision-0, unreviewed,
     non-human_confirmed rows (active payload == machine_payload).
  3. Move invalidation/*.json sidecars that are older than the final review
     cutoff (default 2026-12-16T13:33:55Z) and are demonstrably superseded by
     the later review into invalidations_archive/superseded_<stamp>/ with a
     manifest.json audit record (pre/post DB SHA-256 + per-file SHA-256).

human_confirmed rows are never modified.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from chemex import validate  # noqa: E402
from chemex.util import now_iso, sha256_file, sha256_json, write_json_atomic  # noqa: E402

SCHEMA = "chemex-repair-v2/v1"
ARCHIVE_SCHEMA = "chemex-invalidation-archive/v1"
STALE_FLAG = "PRODUCT_ONLY_STRUCTURE"
STALE_FLAG_TARGETS = ("RXN-119191", "RXN-176529")
ROLE_FROM = "scope_candidate"
ROLE_TO = "scope"
DEFAULT_FINAL_REVIEW_AT = "2026-12-16T13:33:55Z"
ARCHIVE_ROOT_NAME = "invalidations_archive"
INVALIDATION_FLAG = "CALCULATION_INPUT_INVALIDATED"
PRODUCTION_DATA_DIR = (ROOT / "data" / "reactions").resolve()
PRODUCTION_DB = (PRODUCTION_DATA_DIR / "chemex.sqlite3").resolve()
PROTECTED_ROW_FIELDS = (
    "revision", "review_status", "updated_at", "structure_hash",
    "outcome", "yield_value", "paper_id", "series_id", "doc_id",
)


class RepairError(RuntimeError):
    """Usage/state error that aborts the repair."""


class RepairRefusal(RepairError):
    """--apply was aimed at the default/production database."""


def _inside(path: Path, root: Path) -> bool:
    try:
        Path(os.path.normcase(str(path.resolve()))).relative_to(Path(os.path.normcase(str(root.resolve()))))
        return True
    except ValueError:
        return False


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        dt = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _dump_like(raw: str, obj: Any, reference: Any = None) -> str:
    """Serialize obj in the same style as reference's raw JSON (minimum textual diff)."""
    reference = obj if reference is None else reference
    for kwargs in (
        {"sort_keys": True},
        {"sort_keys": True, "separators": (",", ":")},
        {},
        {"separators": (",", ":")},
    ):
        if json.dumps(reference, ensure_ascii=False, **kwargs) == raw:
            return json.dumps(obj, ensure_ascii=False, **kwargs)
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def _connect_ro(db: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


def _connect_rw(db: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db.resolve()), timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def _snapshot(conn: sqlite3.Connection) -> dict[str, Any]:
    rows: dict[str, dict[str, Any]] = {}
    for row in conn.execute("SELECT * FROM reactions ORDER BY reaction_id"):
        item = dict(row)
        rows[item["reaction_id"]] = item
    reviews = [dict(row) for row in conn.execute(
        "SELECT review_id, reaction_id, base_revision, revision, decision, changes, reviewer, "
        "reviewed_at, source, request_id FROM reviews ORDER BY review_id")]
    return {"rows": rows, "reviews": reviews}


def _state_digest(state: dict[str, Any]) -> str:
    return sha256_json({"reactions": [state["rows"][k] for k in sorted(state["rows"])], "reviews": state["reviews"]})


def _plan_stale_flags(rows: dict[str, dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    actions: list[dict[str, Any]] = []
    updates: dict[str, dict[str, Any]] = {}
    for rid in STALE_FLAG_TARGETS:
        row = rows.get(rid)
        if row is None:
            actions.append({"reaction_id": rid, "action": "skip", "reason": "reaction_missing"})
            continue
        top_flags = json.loads(row["flags"] or "[]")
        rp_raw = row["reviewed_payload"]
        mp_raw = row["machine_payload"]
        source = "reviewed_payload" if rp_raw is not None else "machine_payload"
        raw = rp_raw if rp_raw is not None else mp_raw
        payload = json.loads(raw)
        payload_flags = list(payload.get("flags") or [])
        base = {"reaction_id": rid, "review_status": row["review_status"], "revision": row["revision"], "payload_source": source}
        if row["review_status"] == "human_confirmed":
            actions.append({**base, "action": "skip", "reason": "human_confirmed_protected"})
            continue
        if STALE_FLAG not in payload_flags and STALE_FLAG not in top_flags:
            actions.append({**base, "action": "already_clean", "reason": "stale_flag_absent"})
            continue
        structure = payload.get("structure") or {}
        stored_status = structure.get("structure_status")
        stored_hash = structure.get("structure_hash")
        if stored_status != "valid":
            actions.append({**base, "action": "skip", "reason": "structure_not_valid", "structure_status": stored_status})
            continue
        try:
            _canon, _sflags, validated_status = validate.validate_structure(structure)
        except Exception as exc:
            actions.append({**base, "action": "skip", "reason": "structure_validation_error", "detail": str(exc)})
            continue
        if validated_status != "valid":
            actions.append({**base, "action": "skip", "reason": "structure_not_valid", "structure_status": stored_status, "validated_status": validated_status})
            continue
        if not stored_hash or row.get("structure_hash") != stored_hash:
            actions.append({**base, "action": "skip", "reason": "structure_hash_mismatch",
                            "row_structure_hash": row.get("structure_hash"), "payload_structure_hash": stored_hash})
            continue
        new_payload = dict(payload)
        new_payload["flags"] = [flag for flag in payload_flags if flag != STALE_FLAG]
        new_raw = _dump_like(raw, new_payload, reference=payload)
        if json.loads(new_raw) != new_payload:
            raise RepairError(f"{rid}: serialized reviewed payload verification failed")
        new_top = [flag for flag in top_flags if flag != STALE_FLAG]
        new_flags_text = json.dumps(new_top, ensure_ascii=False)
        expected = dict(row)
        expected["flags"] = new_flags_text
        if source == "reviewed_payload":
            expected["reviewed_payload"] = new_raw
        else:
            expected["machine_payload"] = new_raw
        updates[rid] = {
            "reaction_id": rid, "source": source, "old_raw": raw, "new_raw": new_raw,
            "old_flags": row["flags"], "new_flags": new_flags_text, "expected": expected,
            "old_reviewed_payload": rp_raw, "old_machine_payload": mp_raw,
            "old_revision": row["revision"], "old_review_status": row["review_status"],
        }
        actions.append({
            **base,
            "action": "clear", "reason": "structure_valid", "structure_hash": stored_hash,
            "flags_before": top_flags, "flags_after": new_top,
            "payload_flags_before": payload_flags, "payload_flags_after": new_payload["flags"],
        })
    return actions, updates


def _plan_roles(rows: dict[str, dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    actions: list[dict[str, Any]] = []
    updates: dict[str, dict[str, Any]] = {}
    for rid in sorted(rows):
        row = rows[rid]
        rp_raw = row["reviewed_payload"]
        mp_raw = row["machine_payload"]
        mp = json.loads(mp_raw)
        rp = json.loads(rp_raw) if rp_raw is not None else None
        active = rp if rp is not None else mp
        active_role = active.get("reaction_role")
        machine_role = mp.get("reaction_role")
        if active_role != ROLE_FROM and machine_role != ROLE_FROM:
            continue
        base = {"reaction_id": rid, "review_status": row["review_status"], "revision": row["revision"],
                "reviewed_payload_present": rp_raw is not None, "active_role": active_role, "machine_role": machine_role}
        if row["review_status"] == "human_confirmed":
            actions.append({**base, "action": "skip", "reason": "human_confirmed_protected"})
            continue
        if rp_raw is not None or row["revision"] != 0:
            actions.append({**base, "action": "skip", "reason": "reviewed_payload_or_revision_protected"})
            continue
        if active_role != ROLE_FROM:
            actions.append({**base, "action": "skip", "reason": "historical_machine_payload_only"})
            continue
        new_mp = dict(mp)
        new_mp["reaction_role"] = ROLE_TO
        new_raw = _dump_like(mp_raw, new_mp, reference=mp)
        before_other = {k: v for k, v in mp.items() if k != "reaction_role"}
        after_other = {k: v for k, v in json.loads(new_raw).items() if k != "reaction_role"}
        if before_other != after_other or json.loads(new_raw).get("reaction_role") != ROLE_TO:
            raise RepairError(f"{rid}: role payload verification failed")
        expected = dict(row)
        expected["machine_payload"] = new_raw
        updates[rid] = {
            "reaction_id": rid, "old_raw": mp_raw, "new_raw": new_raw, "expected": expected,
            "old_revision": row["revision"], "old_review_status": row["review_status"],
            "old_reviewed_payload": rp_raw, "old_machine_payload": mp_raw, "old_flags": row["flags"],
        }
        actions.append({**base, "action": "normalize", "role_before": ROLE_FROM, "role_after": ROLE_TO})
    return actions, updates


def _plan_archive(rows: dict[str, dict[str, Any]], reviews: list[dict[str, Any]], source_dir: Path,
                  archive_dir: Path, cutoff: datetime, cutoff_text: str) -> dict[str, Any]:
    files = sorted(path for path in source_dir.iterdir() if path.is_file()) if source_dir.is_dir() else []
    latest_review: dict[str, dict[str, Any]] = {}
    for review in reviews:
        rid = review["reaction_id"]
        previous = latest_review.get(rid)
        if previous is None or review["review_id"] > previous["review_id"]:
            latest_review[rid] = review
    eligible: list[dict[str, Any]] = []
    left_in_place: list[dict[str, Any]] = []
    for path in files:
        name = path.name
        pre_sha = sha256_file(path)
        size = path.stat().st_size
        reasons: list[str] = []
        if path.suffix.lower() != ".json":
            reasons.append("not_json")
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            doc = None
            reasons.append("invalid_json")
        if not isinstance(doc, dict):
            doc = {}
            if "invalid_json" not in reasons:
                reasons.append("sidecar_not_object")
        rid = doc.get("reaction_id")
        at_raw = doc.get("at")
        old_hash = doc.get("previous_structure_hash")
        new_hash = doc.get("new_structure_hash")
        rev = doc.get("revision")
        at_dt = _parse_time(at_raw)
        rev_ok = isinstance(rev, int) and not isinstance(rev, bool)
        if not (isinstance(rid, str) and isinstance(new_hash, str) and name == f"{rid}-{new_hash[:12]}.json"):
            reasons.append("filename_or_hash_format_mismatch")
        if doc.get("action") != "invalidate_downstream_calculation_inputs":
            reasons.append("unexpected_action")
        if at_dt is None:
            reasons.append("invalid_at_timestamp")
        elif not at_dt < cutoff:
            reasons.append("not_older_than_final_review")
        if not rev_ok:
            reasons.append("invalid_revision")
        hash_shape_ok = (isinstance(new_hash, str) and len(new_hash) == 64
                         and isinstance(old_hash, str) and len(old_hash) == 64)
        if not hash_shape_ok:
            reasons.append("invalid_structure_hash")
        elif old_hash == new_hash:
            reasons.append("previous_equals_new_hash")
        row = rows.get(rid) if isinstance(rid, str) else None
        rv = latest_review.get(rid) if isinstance(rid, str) else None
        if row is None:
            reasons.append("reaction_missing")
        else:
            if row["review_status"] == "human_confirmed":
                reasons.append("human_confirmed_protected")
            if rev_ok and row["revision"] != rev:
                reasons.append("revision_mismatch")
            if row.get("structure_hash") != new_hash:
                reasons.append("structure_hash_mismatch")
            active = json.loads(row["reviewed_payload"] if row["reviewed_payload"] is not None else row["machine_payload"])
            active_structure = active.get("structure") or {}
            if active_structure.get("structure_hash") != new_hash:
                reasons.append("active_payload_structure_hash_mismatch")
            active_flags = set(active.get("flags") or [])
            top_flags = set(json.loads(row["flags"] or "[]"))
            if INVALIDATION_FLAG in active_flags or INVALIDATION_FLAG in top_flags:
                reasons.append("active_invalidation_flag_present")
            updated_dt = _parse_time(row.get("updated_at"))
            if updated_dt is None or updated_dt < cutoff:
                reasons.append("row_not_updated_at_or_after_final_review")
            if at_dt is not None and updated_dt is not None and not at_dt < updated_dt:
                reasons.append("sidecar_not_before_row_update")
            machine = json.loads(row["machine_payload"])
            machine_hash = (machine.get("structure") or {}).get("structure_hash")
            if machine_hash != old_hash:
                reasons.append("previous_hash_not_machine_payload_hash")
            if rv is None:
                reasons.append("no_review_evidence")
            else:
                review_dt = _parse_time(rv.get("reviewed_at"))
                if review_dt is None or review_dt < cutoff:
                    reasons.append("latest_review_before_cutoff")
                if rev_ok and rv.get("revision") != rev:
                    reasons.append("latest_review_revision_mismatch")
                if at_dt is not None and review_dt is not None and not at_dt < review_dt:
                    reasons.append("sidecar_not_before_latest_review")
        entry = {
            "file": name, "path": str(path), "sha256": pre_sha, "size": size,
            "reaction_id": rid, "at": at_raw, "revision": rev,
            "previous_structure_hash": old_hash, "new_structure_hash": new_hash,
        }
        if reasons:
            left_in_place.append({**entry, "reasons": sorted(set(reasons))})
        else:
            eligible.append(entry)
    return {"source_dir": str(source_dir), "archive_dir": str(archive_dir), "scanned": len(files),
            "eligible": eligible, "left_in_place": left_in_place}


def _apply_updates(conn: sqlite3.Connection, flag_updates: dict[str, dict[str, Any]],
                   role_updates: dict[str, dict[str, Any]]) -> None:
    for rid, update in flag_updates.items():
        if update["source"] == "reviewed_payload":
            cursor = conn.execute(
                "UPDATE reactions SET reviewed_payload=?, flags=? WHERE reaction_id=? AND revision=? "
                "AND review_status=? AND reviewed_payload=? AND flags=?",
                (update["new_raw"], update["new_flags"], rid, update["old_revision"],
                 update["old_review_status"], update["old_reviewed_payload"], update["old_flags"]))
        else:
            cursor = conn.execute(
                "UPDATE reactions SET machine_payload=?, flags=? WHERE reaction_id=? AND revision=? "
                "AND review_status=? AND reviewed_payload IS NULL AND machine_payload=? AND flags=?",
                (update["new_raw"], update["new_flags"], rid, update["old_revision"],
                 update["old_review_status"], update["old_machine_payload"], update["old_flags"]))
        if cursor.rowcount != 1:
            raise RepairError(f"{rid}: stale-flag update matched {cursor.rowcount} rows; aborting")
    for rid, update in role_updates.items():
        cursor = conn.execute(
            "UPDATE reactions SET machine_payload=? WHERE reaction_id=? AND revision=0 "
            "AND review_status=? AND reviewed_payload IS NULL AND machine_payload=?",
            (update["new_raw"], rid, update["old_review_status"], update["old_machine_payload"]))
        if cursor.rowcount != 1:
            raise RepairError(f"{rid}: role update matched {cursor.rowcount} rows; aborting")


def _verify_after(before: dict[str, Any], after: dict[str, Any],
                  flag_updates: dict[str, dict[str, Any]], role_updates: dict[str, dict[str, Any]]) -> dict[str, Any]:
    violations: list[dict[str, Any]] = []
    expected = {**{rid: u["expected"] for rid, u in flag_updates.items()},
                **{rid: u["expected"] for rid, u in role_updates.items()}}
    for rid, previous in before["rows"].items():
        current = after["rows"].get(rid)
        if current is None:
            violations.append({"reaction_id": rid, "kind": "reaction_missing_after_apply"})
            continue
        target = expected.get(rid, previous)
        if current != target:
            changed = sorted(key for key in target if current.get(key) != target.get(key))
            violations.append({"reaction_id": rid, "kind": "unexpected_row_change", "columns": changed})
    for rid in after["rows"]:
        if rid not in before["rows"]:
            violations.append({"reaction_id": rid, "kind": "unexpected_reaction_inserted"})
    if before["reviews"] != after["reviews"]:
        violations.append({"kind": "reviews_table_changed"})
    human_confirmed = [rid for rid, row in before["rows"].items() if row["review_status"] == "human_confirmed"]
    human_changed = [rid for rid in human_confirmed if before["rows"][rid] != after["rows"].get(rid)]
    if human_changed:
        violations.append({"kind": "human_confirmed_rows_changed", "reaction_ids": human_changed})
    def changed(column: str) -> list[str]:
        return [rid for rid, row in before["rows"].items()
                if after["rows"].get(rid, {}).get(column) != row[column]]
    reviews_unchanged = before["reviews"] == after["reviews"]
    revisions_unchanged = not changed("revision")
    review_status_unchanged = not changed("review_status")
    updated_at_unchanged = not changed("updated_at")
    if not revisions_unchanged:
        violations.append({"kind": "revision_changed", "reaction_ids": changed("revision")})
    if not review_status_unchanged:
        violations.append({"kind": "review_status_changed", "reaction_ids": changed("review_status")})
    if not updated_at_unchanged:
        violations.append({"kind": "updated_at_changed", "reaction_ids": changed("updated_at")})
    return {
        "violations": violations, "checked_after_apply": True,
        "human_confirmed_rows": len(human_confirmed), "human_confirmed_rows_changed": human_changed,
        "reviews_unchanged": reviews_unchanged, "revisions_unchanged": revisions_unchanged,
        "review_status_unchanged": review_status_unchanged, "updated_at_unchanged": updated_at_unchanged,
    }


def _execute_archive(eligible: list[dict[str, Any]], archive_dir: Path, manifest_base: dict[str, Any]) -> tuple[list[dict[str, Any]], Path, str]:
    archive_dir.mkdir(parents=True, exist_ok=False)
    archived: list[dict[str, Any]] = []
    for entry in eligible:
        source = Path(entry["path"])
        destination = archive_dir / entry["file"]
        pre_sha = sha256_file(source)
        if pre_sha != entry["sha256"]:
            raise RepairError(f"sidecar changed after planning: {entry['file']}")
        os.replace(source, destination)
        post_sha = sha256_file(destination)
        if post_sha != pre_sha:
            raise RepairError(f"sidecar checksum mismatch after move: {entry['file']}")
        archived.append({**entry, "sha256_before": pre_sha, "sha256_after": post_sha, "archived_path": str(destination)})
    manifest = {**manifest_base, "count": len(archived), "files": archived}
    manifest_path = archive_dir / "manifest.json"
    write_json_atomic(manifest_path, manifest)
    return archived, manifest_path, sha256_file(manifest_path)


def run_repair(data_dir: str | Path, db: str | Path, *, apply: bool = False,
               final_review_at: str = DEFAULT_FINAL_REVIEW_AT) -> dict[str, Any]:
    data_dir = Path(data_dir).resolve()
    db = Path(db).resolve()
    if not db.is_file():
        raise RepairError(f"database not found: {db}")
    cutoff = _parse_time(final_review_at)
    if cutoff is None:
        raise RepairError(f"invalid --final-review-at timestamp: {final_review_at!r}")
    cutoff_text = final_review_at
    db_sha_before = sha256_file(db)
    source_dir = data_dir / "invalidations"
    stamp = cutoff.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    archive_dir = data_dir / ARCHIVE_ROOT_NAME / f"superseded_{stamp}"
    if apply:
        conn = _connect_rw(db)
        conn.execute("BEGIN IMMEDIATE")
    else:
        conn = _connect_ro(db)
    try:
        before = _snapshot(conn)
        flag_actions, flag_updates = _plan_stale_flags(before["rows"])
        role_actions, role_updates = _plan_roles(before["rows"])
        if set(flag_updates) & set(role_updates):
            raise RepairError("internal error: stale-flag and role update sets overlap")
        archive_plan = _plan_archive(before["rows"], before["reviews"], source_dir, archive_dir, cutoff, cutoff_text)
        warnings: list[str] = []
        if apply and archive_plan["eligible"] and archive_dir.exists():
            raise RepairError(f"archive directory already exists; refusing to mix runs: {archive_dir}")
        if apply:
            _apply_updates(conn, flag_updates, role_updates)
            after = _snapshot(conn)
            invariants = _verify_after(before, after, flag_updates, role_updates)
            if invariants["violations"]:
                conn.rollback()
                raise RepairError(f"post-update invariant violation: {invariants['violations']}")
            conn.commit()
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
        else:
            after = None
            human_confirmed = [rid for rid, row in before["rows"].items() if row["review_status"] == "human_confirmed"]
            invariants = {
                "violations": [], "checked_after_apply": False,
                "human_confirmed_rows": len(human_confirmed), "human_confirmed_rows_changed": [],
                "reviews_unchanged": True, "revisions_unchanged": True,
                "review_status_unchanged": True, "updated_at_unchanged": True,
            }
    except Exception:
        if apply:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
        raise
    finally:
        conn.close()

    db_sha_after = sha256_file(db) if apply else None
    archived: list[dict[str, Any]] = []
    manifest_path: Path | None = None
    manifest_sha: str | None = None
    archive_warning: str | None = None
    if apply and archive_plan["eligible"]:
        assert after is not None
        manifest_base = {
            "schema": ARCHIVE_SCHEMA,
            "created_at": now_iso(),
            "reason": "W440 final structure-completion review superseded earlier invalidation sidecars",
            "final_review_at": cutoff_text,
            "source_dir": str(source_dir),
            "archive_dir": str(archive_dir),
            "db": str(db),
            "db_sha256_before": db_sha_before,
            "db_sha256_after": db_sha_after,
            "db_logical_sha256_before": _state_digest(before),
            "db_logical_sha256_after": _state_digest(after),
            "left_in_place": [{"file": item["file"], "reasons": item["reasons"]} for item in archive_plan["left_in_place"]],
        }
        archived, manifest_path, manifest_sha = _execute_archive(archive_plan["eligible"], archive_dir, manifest_base)
    elif archive_plan["eligible"]:
        archive_warning = "dry-run: eligible sidecars are still in invalidations/; --apply would archive them"
    existing_manifest = archive_dir / "manifest.json"
    if archive_dir.exists() and not existing_manifest.is_file():
        warnings.append(f"archive directory exists without manifest: {archive_dir}")
    if manifest_path is None and existing_manifest.is_file():
        manifest_path = existing_manifest
        manifest_sha = sha256_file(existing_manifest)

    flag_clear_ids = sorted(flag_updates)
    role_normalize_ids = sorted(role_updates)
    summary = {
        "stale_flag_targets": len(STALE_FLAG_TARGETS),
        "stale_flag_clear_planned": len(flag_updates),
        "stale_flag_cleared": len(flag_updates) if apply else 0,
        "stale_flag_skipped": sum(1 for action in flag_actions if action["action"] == "skip"),
        "stale_flag_already_clean": sum(1 for action in flag_actions if action["action"] == "already_clean"),
        "role_normalize_planned": len(role_updates),
        "role_normalized": len(role_updates) if apply else 0,
        "role_skipped": sum(1 for action in role_actions if action["action"] == "skip"),
        "sidecars_scanned": archive_plan["scanned"],
        "sidecars_eligible": len(archive_plan["eligible"]),
        "sidecars_archived": len(archived),
        "sidecars_left_in_place": len(archive_plan["left_in_place"]),
        "human_confirmed_rows": invariants.get("human_confirmed_rows", 0),
        "human_confirmed_rows_changed": len(invariants.get("human_confirmed_rows_changed", [])),
        "reviews_unchanged": bool(invariants.get("reviews_unchanged")),
        "revisions_unchanged": bool(invariants.get("revisions_unchanged")),
        "changed": bool(apply and (flag_updates or role_updates or archived)),
    }
    report: dict[str, Any] = {
        "schema": SCHEMA,
        "tool": "chemex/scripts/repair_v2.py",
        "mode": "apply" if apply else "dry-run",
        "generated_at": now_iso(),
        "data_dir": str(data_dir),
        "db": str(db),
        "final_review_at": cutoff_text,
        "db_sha256_before": db_sha_before,
        "db_sha256_after": db_sha_after,
        "db_logical_sha256_before": _state_digest(before),
        "db_logical_sha256_after": _state_digest(after) if apply and after is not None else _state_digest(before),
        "summary": summary,
        "stale_flags": {"targets": list(STALE_FLAG_TARGETS), "clear_ids": flag_clear_ids, "actions": flag_actions},
        "role_normalization": {"from": ROLE_FROM, "to": ROLE_TO, "normalize_ids": role_normalize_ids, "actions": role_actions},
        "invalidation_archive": {
            "source_dir": str(source_dir), "archive_dir": str(archive_dir),
            "final_review_at": cutoff_text, "scanned": archive_plan["scanned"],
            "eligible": archive_plan["eligible"], "archived": archived,
            "left_in_place": archive_plan["left_in_place"],
            "archive_exists": archive_dir.exists(),
            "manifest": str(manifest_path) if manifest_path else None,
            "manifest_sha256": manifest_sha,
        },
        "invariants": invariants,
        "warnings": warnings + ([archive_warning] if archive_warning else []),
    }
    return report


def _resolve_paths(args: argparse.Namespace) -> tuple[Path, Path]:
    if args.data_dir is not None:
        data_dir = args.data_dir.resolve()
    elif args.db is not None:
        data_dir = args.db.resolve().parent
    else:
        data_dir = PRODUCTION_DATA_DIR
    db = args.db.resolve() if args.db is not None else data_dir / "chemex.sqlite3"
    return data_dir, db


def _guard_apply(args: argparse.Namespace, data_dir: Path, db: Path) -> None:
    if not args.apply:
        return
    if args.db is None and args.data_dir is None:
        raise RepairRefusal("--apply requires an explicit --db or --data-dir pointing at an isolated copy; the default production database is never auto-applied")
    if _inside(db, PRODUCTION_DATA_DIR) or _inside(data_dir, PRODUCTION_DATA_DIR):
        raise RepairRefusal(f"refusing --apply inside the production data tree ({PRODUCTION_DATA_DIR}); copy the data dir to an isolated path first")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="ChemEx V2 repair (dry-run by default): stale W440 flags, reaction_role normalization, old invalidation sidecar archive.")
    parser.add_argument("--data-dir", type=Path, default=None, help="ChemEx data dir (contains chemex.sqlite3 and invalidations/). Defaults to the repo data/reactions (dry-run only).")
    parser.add_argument("--db", type=Path, default=None, help="Explicit sqlite DB path; defaults to <data-dir>/chemex.sqlite3.")
    parser.add_argument("--apply", action="store_true", help="Apply changes to an explicitly supplied ISOLATED database copy (production path is refused).")
    parser.add_argument("--report-json", type=Path, default=None, help="Write the full JSON audit report to this path.")
    parser.add_argument("--final-review-at", default=DEFAULT_FINAL_REVIEW_AT, help="ISO UTC cutoff for superseded sidecars (default: 2026-12-16T13:33:55Z).")
    return parser


def _print_summary(report: dict[str, Any], report_path: Path | None) -> None:
    s = report["summary"]
    print(f"chemex repair_v2 [{report['mode']}] db={report['db']}")
    print(f"  stale flags: planned={s['stale_flag_clear_planned']} cleared={s['stale_flag_cleared']} skipped={s['stale_flag_skipped']} already_clean={s['stale_flag_already_clean']}")
    print(f"  roles scope_candidate->scope: planned={s['role_normalize_planned']} normalized={s['role_normalized']} skipped={s['role_skipped']}")
    print(f"  sidecars: scanned={s['sidecars_scanned']} eligible={s['sidecars_eligible']} archived={s['sidecars_archived']} left_in_place={s['sidecars_left_in_place']}")
    print(f"  invariants: human_confirmed_changed={s['human_confirmed_rows_changed']} reviews_unchanged={s['reviews_unchanged']} revisions_unchanged={s['revisions_unchanged']}")
    if report["mode"] == "dry-run":
        print("  dry-run only: no database rows or sidecar files were modified; use --apply on an isolated copy.")
    if report_path is not None:
        print(f"  report: {report_path}")


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        data_dir, db = _resolve_paths(args)
        _guard_apply(args, data_dir, db)
        report = run_repair(data_dir, db, apply=args.apply, final_review_at=args.final_review_at)
    except RepairRefusal as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    except RepairError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    report_path: Path | None = None
    if args.report_json is not None:
        report_path = args.report_json.resolve()
        write_json_atomic(report_path, report)
    _print_summary(report, report_path)
    if report_path is None:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
