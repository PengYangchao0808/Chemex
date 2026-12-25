from __future__ import annotations
from pathlib import Path
from typing import Any, Mapping, Sequence
from chemex.state.db import (
    DEFAULT_LIMITS,
    P6_ENGINE,
    P6_M4_FROZEN_REASON,
    SCHEMA,
    SkillError,
    _connect,
    _load_meta,
    _connect_ro,
    _load_tasks,
    _load_units,
    _log_commit,
    _paper_paths,
    _reset_state_dir,
    _save_meta,
    _save_task,
    _save_unit,
    _state_root,
    _utc_now,
    _validate_paper,
    _workspace_root,
    _write_json_atomic,
)
from chemex.state.graph import (
    _apply_prior_to_unit,
    _seed_from_inspect,
)
from chemex.state.documents import (
    _extract_documents,
    _prepare_assets,
)
from chemex.state.structure import (
    _handle_recrop_result,
    _handle_structure_result,
    _handle_visual_review,
)
from chemex.engine.planning import (
    _plan_tasks,
)
from chemex.engine.summary import (
    _compute_phase,
    _compute_summary,
    _next_payload,
    _save_state_json,
    _write_review_packets,
)
from chemex.state.payloads import (
    _guard_payload,
    _read_payload,
    _resolve_commit_task,
)
from chemex.state.text import (
    _handle_table_read,
    _handle_text_prior,
)
from chemex.engine.registration import (
    _handle_reaction_graph,
)
from chemex.state.audit import (
    _handle_audit,
)


# ---------------------------------------------------------------------------
# skill-init
# ---------------------------------------------------------------------------
def _inspect_fresh_pdf(pdf: str | Path, si_pdf: str | Path | None, cache_dir: Path) -> dict[str, Any]:
    """Call the shared tool_cli inspect-pdf implementation (Docling cache)."""
    from chemex.tools import tool_cli
    import argparse as _ap
    ns = _ap.Namespace(pdf=str(pdf), si_pdf=str(si_pdf) if si_pdf else None, cache_dir=str(cache_dir))
    return tool_cli._cmd_inspect(ns)


def skill_init(paper: str, *, workspace: str | Path | None = None, state_root: str | Path | None = None,
               no_legacy_structure_cache: bool = True, force: bool = False,
               inspect_result: Mapping[str, Any] | None = None, p6c: bool = True) -> dict[str, Any]:
    """Layer 0: locate PDFs, seed/resume the ledger, build thumbnails/text/SI indexes, plan first tasks."""
    paper = _validate_paper(paper)
    ws = _workspace_root(workspace)
    if not p6c:
        raise SkillError("P6C_REQUIRED", "Only P6-C state is supported")
    no_legacy_structure_cache = True

    state_root_path = _state_root(ws, state_root)


    pdir, db_path = _paper_paths(paper, ws, state_root_path)
    if db_path.exists() and force:
        probe = _connect_ro(db_path)
        if probe is None:
            raise SkillError("STATE_UNREADABLE", "Cannot verify mode")
        try:
            if (_load_meta(probe, paper) or {}).get("mode") == "recursive":
                raise SkillError("MODE_CONFLICT", "Use --mode recursive")
        finally:
            probe.close()
    if pdir.exists() and db_path.exists() and not force:
        conn = _connect(db_path)
        try:
            meta = _load_meta(conn, paper)
            if meta and meta.get("mode") == "recursive":
                raise SkillError("MODE_CONFLICT", "Use --mode recursive")
            if meta is not None:
                if not meta.get("p6c_mode"):
                    raise SkillError("P6C_REQUIRED", "Legacy ledger cannot be resumed")
                units = _load_units(conn, paper)
                tasks = _load_tasks(conn, paper)
                phase, ready, audit_status = _compute_phase(meta, units, tasks)
                summary = _compute_summary(meta, units, tasks)
                note = "existing state reused (idempotent); pass --force to rebuild"


                return {"ok": True, "schema": SCHEMA, "command": "skill-init", "paper": paper,
                        "state_dir": str(pdir), "state_db": str(db_path), "created": False, "rebuilt": False,
                        "idempotent_hit": True, "phase": phase, "ready_for_human": ready, "audit_status": audit_status,
                        "no_legacy_structure_cache": bool(meta.get("no_legacy_structure_cache")),
                        "engine_version": P6_ENGINE, "p6_gate": meta.get("p6_gate"), "m4_frozen": bool((meta.get("p6_gate") or {}).get("m4_frozen")),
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


    docs = _extract_documents(paper, ws)
    asset_info = _prepare_assets(paper, pdir, docs)
    meta: dict[str, Any] = {
        "schema": SCHEMA, "paper_id": paper, "created_at": now, "updated_at": now,
        "no_legacy_structure_cache": bool(no_legacy_structure_cache),
        "limits": dict(DEFAULT_LIMITS),
        "seed": {"source": "fresh",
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


    meta["engine_version"] = P6_ENGINE
    meta["p6c_mode"] = True
    meta["p6_policy"] = {"m4_frozen": True, "allow_visual_only_drawn": True, "allow_anchor_inference": True,
                         "require_bridge_canonical_match": True, "require_reactants": True,
                         "strict_provenance": True, "strict_step_verify": True,
                         "forbid_via_shortcuts": True, "require_reaction_outcome": True,
                         "thresholds": {"reaction_coverage": 0.95, "structure_accuracy": 0.90, "complete_slot_rate": 0.90, "false_pass_rate": 0.05, "min_blind_sample": 20},
                         "reason": P6_M4_FROZEN_REASON}
    meta["p5_seed_archive"] = {"units": len(units), "families": len(families),
                               "labels": [str(u.get("label")) for u in units if u.get("label")],
                               "note": "archived labels only; P6-C clears seeded units to rebuild from reaction graph"}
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
            "engine_version": P6_ENGINE, "p6_gate": meta.get("p6_gate"),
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
        if meta and meta.get("mode") == "recursive":
            raise SkillError("MODE_CONFLICT", "Use --mode recursive")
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


from functools import partial
from chemex.engine import si_index

HANDLERS = {
    "agent3_text_prior": _handle_text_prior,
    "agent2_table_read": _handle_table_read,
    "agent2_structure_result": partial(_handle_structure_result, p6c_si_index=si_index),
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
        if meta0 and meta0.get("mode") == "recursive":
            raise SkillError("MODE_CONFLICT", "Use --mode recursive")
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
