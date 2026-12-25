from __future__ import annotations
import json
from pathlib import Path
from typing import Any, Mapping, Sequence
from chemex.state.db import (
    DEFAULT_LIMITS,
    PAPER_RE,
    SCHEMA,
    SUBAGENTS,
    SkillError,
    _connect,
    _connect_ro,
    _jloads,
    _load_meta,
    _load_tasks,
    _load_units,
    _paper_paths,
    _utc_now,
    _validate_paper,
    _workspace_root,
    _write_json_atomic,
)
from chemex.state.graph import (
    _unit_missing_slots,
)
from chemex.engine.summary import (
    _compute_phase,
    _compute_summary,
    _write_review_packets,
)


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
    lines.append(f"# ChemEx P6-C audit view - {paper}")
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
        lines.append("- P6-C audit not committed yet.")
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
        if meta and meta.get("mode") == "recursive":
            raise SkillError("MODE_CONFLICT", "Use --mode recursive")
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
