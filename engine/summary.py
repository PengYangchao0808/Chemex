from __future__ import annotations
import hashlib
import sqlite3
from pathlib import Path
from typing import Any, Mapping, Sequence
from chemex.engine import graph_model as p6_graph
from chemex import paths
from chemex.state.db import (
    DEFAULT_LIMITS,
    P6_ENGINE,
    SCHEMA,
    TERMINAL_STATUSES,
    _load_tasks,
    _load_units,
    _save_meta,
    _utc_now,
    _write_json_atomic,
)
from chemex.state.graph import (
    _unit_missing_slots,
)
from chemex.state.tasks import (
    _task_public,
)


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
    from chemex.engine import triage as _tri
    from collections import Counter
    classified = [_tri.classify_unit(u, meta) for u in units]
    statuses = Counter(item["hrms_status"] for item in classified if has_si and item["forward"])
    for item in classified:
        lights[item["light"]] += 1
    matches = statuses[_tri.HRMS_MATCH]
    reported = matches + statuses[_tri.HRMS_MISMATCH] + statuses[_tri.HRMS_UNBOUND]
    counts.update({
        "engine_version": P6_ENGINE,
        "p6c_mode": True,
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

    audit_state = "committed" if audit.get("committed") else "pending" if units else "not_required"
    if open_non_audit or non_terminal:
        return "work", False, audit_state
    if units and not audit.get("committed"):
        return "work", False, "pending"
    if not (meta.get("p6_gate") or {}).get("manual_review_unlocked"):
        return "frozen_m4", False, audit_state
    return "ready_for_human", True, audit_state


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
             "engine_version": P6_ENGINE,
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
            "engine_version": P6_ENGINE,
            "m4_frozen": bool(meta.get("engine_version") == P6_ENGINE and not (meta.get("p6_gate") or {}).get("manual_review_unlocked")),
            "p6_gate": meta.get("p6_gate"),
            "tasks": public, "task_count": len(public), "progress": summary,
            "limits": meta.get("limits") or DEFAULT_LIMITS,
            "no_legacy_structure_cache": bool(meta.get("no_legacy_structure_cache")),
            "review_packets_path": str((state_dir / "review_packets.json").resolve()),
            "next": next_hint}
