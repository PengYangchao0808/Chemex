"""Aggregate isolated v2.3 records into smart review cards (route chains & screening tables).

All mutations (batch confirm, undo) persist exclusively to
``<v23_dir>/v23_human_verdicts.json``.  Never touches ``chemex.sqlite3``.
"""
from __future__ import annotations

import copy
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from chemex.tools.util import now_iso
from chemex.workbench import condition_parser as cparse
from chemex.workbench import v23_adapter as va
from chemex.workbench import v23_review as v23
from chemex.workbench import workbench_api as wb


def _short_reagents(reagents: list[str] | None, limit: int = 3) -> str:
    items = [str(x).strip() for x in (reagents or []) if str(x).strip()]
    if not items:
        return "—"
    if len(items) <= limit:
        return ", ".join(items)
    return ", ".join(items[:limit]) + f" +{len(items) - limit}"


def _entry_flags(entry: dict[str, Any] | None) -> tuple[str, bool, list[str]]:
    r_status, _rev, _kind, _label = va._review_status_for_entry(entry)
    edited = list((entry or {}).get("edited_fields") or [])
    has_err = bool(
        edited
        or r_status in ("needs_fix", "rejected")
        or (isinstance(entry, dict) and entry.get("error_code") in (2, 3, 4, 5))
    )
    return r_status, has_err, edited


def _build_row_summary(rec: dict[str, Any], entry: dict[str, Any] | None, pilot_item: dict[str, Any]) -> dict[str, Any]:
    rk = str(rec.get("record_key") or "")
    cond_raw = str(rec.get("conditions_raw") or (pilot_item.get("conditions") or {}).get("conditions_raw") or "").strip()
    parsed = cparse.parse_reaction_steps(
        cond_raw,
        reaction_type=rec.get("reaction_type") or pilot_item.get("reaction_type"),
        notes=pilot_item.get("notes"),
        explicit_substeps=pilot_item.get("substeps"),
    )
    c = parsed["conditions"]
    sel = cparse.parse_selectivity(rec.get("selectivity_raw") or pilot_item.get("selectivity"))
    r_status, has_err, edited = _entry_flags(entry)
    rev_payload = entry.get("reviewed_payload") if isinstance(entry, dict) and isinstance(entry.get("reviewed_payload"), dict) else None
    y_raw = rev_payload.get("yield_raw") if rev_payload is not None else rec.get("yield_raw")
    return {
        "reaction_id": rk,
        "unit_id": rec.get("unit_id"),
        "label": rec.get("label") or rec.get("unit_id"),
        "group": rec.get("group"),
        "step": int(pilot_item.get("step") or 1),
        "reaction_type": rec.get("reaction_type") or "",
        "record_tier": rec.get("record_tier") or "scope",
        "conditions_raw": cond_raw,
        "solvent": (rev_payload.get("conditions") or {}).get("solvent") if rev_payload else c.get("solvent"),
        "temperature_c": (rev_payload.get("conditions") or {}).get("temperature_c") if rev_payload else c.get("temperature_c"),
        "time_h": (rev_payload.get("conditions") or {}).get("time_h") if rev_payload else c.get("time_h"),
        "reagents_short": _short_reagents((rev_payload.get("conditions") or {}).get("reagents") if rev_payload else c.get("reagents")),
        "yield_raw": y_raw or "—",
        "selectivity_short": sel.get("ez") or (f"{sel['ee']}% ee" if sel.get("ee") else (f"{sel['dr']} dr" if sel.get("dr") else "")),
        "outcome": rec.get("outcome") or "formed",
        "review_status": r_status,
        "has_error": has_err,
        "edited_fields": edited,
        "light": rec.get("light"),
        "hrms_status": rec.get("hrms_status"),
        "page": int(rec.get("page") or 1),
        "is_multistep": bool(parsed["is_multistep"]),
        "step_count": int(parsed["step_count"]),
    }


def _pack_group(
    group_id: str,
    kind: str,
    paper_id: str,
    title: str,
    recs: list[dict[str, Any]],
    verdicts: dict[str, Any],
    pilot_by_key: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    rows = [
        _build_row_summary(r, verdicts.get(str(r.get("record_key") or "")), pilot_by_key.get(str(r.get("record_key") or "")) or {})
        for r in recs
    ]
    if kind == "route_chain":
        rows.sort(key=lambda x: (x["step"], str(x["unit_id"] or "")))
    reviewed = sum(1 for r in rows if r["review_status"] != "draft")
    confirmed = sum(1 for r in rows if r["review_status"] == "human_confirmed")
    errors = sum(1 for r in rows if r["has_error"])
    grps = sorted({str(r.get("group") or "") for r in recs if r.get("group")})
    return {
        "group_id": group_id,
        "kind": kind,
        "paper_id": paper_id,
        "paper_short": wb.paper_short(paper_id),
        "groups": grps,
        "title": title,
        "count": len(rows),
        "reviewed_count": reviewed,
        "confirmed_count": confirmed,
        "error_count": errors,
        "all_confirmed": confirmed == len(rows) and len(rows) > 0,
        "member_ids": [r["reaction_id"] for r in rows],
        "lead_reaction_id": rows[0]["reaction_id"] if rows else "",
        "rows": rows,
    }


def build_v23_groups(
    v23_dir: str | Path,
    *,
    subset: str = "all",
    paper: str = "",
) -> dict[str, Any]:
    """Group v2.3 records into route chains, screening tables, and single cards."""
    base = v23.guard_v23_dir(v23_dir)
    records, blind_meta, verdicts = v23.load_v23_bundle(base)
    blind_set = set(blind_meta.get("record_keys") or [])
    req_subset = str(subset or "all").strip().lower()
    req_paper = str(paper or "").strip().casefold()

    pilot_by_key: dict[str, dict[str, Any]] = {}
    for pid in sorted({str(r.get("paper_id") or "") for r in records if r.get("paper_id")}):
        for uid, it in va._load_pilot_items(pid).items():
            pilot_by_key[f"{pid}:{uid}"] = it

    # Filter records by subset & paper
    scoped: list[dict[str, Any]] = []
    for rec in records:
        rk = str(rec.get("record_key") or "")
        pid = str(rec.get("paper_id") or "")
        if req_paper and pid.casefold() != req_paper and wb.paper_short(pid).casefold() != req_paper:
            continue
        entry = verdicts.get(rk) if isinstance(verdicts.get(rk), dict) else None
        if req_subset == "blind60" and rk not in blind_set:
            continue
        if req_subset == "primary" and rec.get("record_tier") != "primary_scope":
            continue
        if req_subset == "unresolved" and str((rec.get("visual_review") or {}).get("status") or "") != "UNRESOLVED":
            continue
        if req_subset == "error_set":
            _, has_err, _ = _entry_flags(entry)
            if not has_err:
                continue
        scoped.append(rec)

    # 1. Detect multi-step route chains: same (paper_id, group) with >= 2 distinct step numbers
    by_pg: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for rec in scoped:
        by_pg[(str(rec.get("paper_id") or ""), str(rec.get("group") or ""))].append(rec)

    claimed: set[str] = set()
    groups: list[dict[str, Any]] = []
    for (pid, grp), recs in sorted(by_pg.items()):
        if not grp:
            continue
        step_set = {int((pilot_by_key.get(str(r.get("record_key") or "")) or {}).get("step") or 1) for r in recs}
        if len(step_set) > 1:
            groups.append(
                _pack_group(
                    f"route:{pid}:{grp}",
                    "route_chain",
                    pid,
                    f"{grp}（{len(step_set)} 步 · {len(recs)} 条）",
                    recs,
                    verdicts,
                    pilot_by_key,
                )
            )
            for r in recs:
                claimed.add(str(r.get("record_key") or ""))

    # 2. Cluster remaining records by identical (paper_id, reactant_smiles, product_smiles)
    tx_buckets: dict[tuple[str, tuple[str, ...], str], list[dict[str, Any]]] = defaultdict(list)
    for rec in scoped:
        rk = str(rec.get("record_key") or "")
        if rk in claimed:
            continue
        it = pilot_by_key.get(rk) or {}
        lhs = tuple(sorted(str(x.get("smiles") or "").strip() for x in (it.get("reactants") or []) if x.get("smiles")))
        rhs = str(rec.get("product_smiles") or "").strip()
        if rhs:
            tx_buckets[(str(rec.get("paper_id") or ""), lhs, rhs)].append(rec)
        else:
            tx_buckets[(str(rec.get("paper_id") or ""), lhs, f"__empty__:{rk}")].append(rec)

    for (pid, _lhs, rhs), recs in tx_buckets.items():
        if len(recs) > 1 and not rhs.startswith("__empty__:"):
            grps_lbl = "/".join(sorted({str(r.get("group") or "") for r in recs if r.get("group")}))
            lead_id = str(recs[0].get("record_key") or "")
            groups.append(
                _pack_group(
                    f"screen:{pid}:{lead_id}",
                    "screening_group",
                    pid,
                    f"{grps_lbl}（{len(recs)} 条）",
                    recs,
                    verdicts,
                    pilot_by_key,
                )
            )
        else:
            rec = recs[0]
            rk = str(rec.get("record_key") or "")
            groups.append(
                _pack_group(
                    f"single:{rk}",
                    "single",
                    pid,
                    str(rec.get("label") or rec.get("unit_id") or rk),
                    recs,
                    verdicts,
                    pilot_by_key,
                )
            )

    # Sort deterministically: paper_id asc, route_chain/screening first then single, lead id
    kind_order = {"route_chain": 0, "screening_group": 1, "single": 2}
    groups.sort(key=lambda g: (g["paper_id"], kind_order.get(g["kind"], 9), g["lead_reaction_id"]))

    by_rxn: dict[str, str] = {}
    for g in groups:
        for mid in g["member_ids"]:
            by_rxn[mid] = g["group_id"]

    counts = Counter(g["kind"] for g in groups)
    return {
        "schema": "chemex.v23-groups.v1",
        "subset": req_subset,
        "total_records": len(scoped),
        "total_cards": len(groups),
        "saved_cards": len(scoped) - len(groups),
        "kind_counts": dict(counts),
        "groups": groups,
        "reaction_to_group": by_rxn,
    }


def batch_confirm_v23(
    v23_dir: str | Path,
    reaction_ids: list[str],
    *,
    reviewer: str = "local-human",
    skip_errors: bool = True,
) -> dict[str, Any]:
    """Confirm multiple v2.3 records atomically inside ``v23_human_verdicts.json``."""
    base = v23.guard_v23_dir(v23_dir)
    records, blind_meta, verdicts = v23.load_v23_bundle(base)
    rec_by_key = {str(r.get("record_key") or ""): r for r in records}
    blind_set = set(blind_meta.get("record_keys") or [])

    confirmed: list[str] = []
    skipped: list[str] = []
    for raw_id in reaction_ids:
        rid = str(raw_id or "").strip()
        if not rid or rid not in rec_by_key:
            skipped.append(rid)
            continue
        prev = verdicts.get(rid) if isinstance(verdicts.get(rid), dict) else None
        if skip_errors and prev and (prev.get("decision") in ("needs_fix", "reject") or prev.get("error_code") in (2, 3, 4, 5)):
            skipped.append(rid)
            continue
        cur_rev = int((prev or {}).get("revision") or 0)
        edited = list((prev or {}).get("edited_fields") or [])
        entry = copy.deepcopy(prev) if prev else {
            "record_key": rid,
            "reaction_id": rid,
            "in_blind_60": rid in blind_set,
            "edited_fields": edited,
            "error_tags": [],
            "note": "",
        }
        entry.update({
            "decision": "confirm",
            "reviewer": reviewer,
            "base_revision": cur_rev,
            "revision": cur_rev + 1,
            "error_code": (2 if "reaction_smiles" in edited else 5) if edited else 1,
            "label": "人工修正后确认" if edited else "全对",
            "verdict": "wrong" if edited else "correct",
            "structure_2d_correct": "reaction_smiles" not in edited,
            "stereo_correct": "reaction_smiles" not in edited,
            "ts": now_iso(),
        })
        verdicts[rid] = entry
        confirmed.append(rid)

    v23._atomic_write_json(base / v23.VERDICTS_FILENAME, verdicts)
    return {"ok": True, "confirmed_ids": confirmed, "skipped_ids": skipped, "count": len(confirmed)}


def undo_v23_verdict(v23_dir: str | Path, reaction_id: str, previous_entry: Any = None) -> dict[str, Any]:
    """Restore or remove a single verdict entry in ``v23_human_verdicts.json``."""
    base = v23.guard_v23_dir(v23_dir)
    records, _, verdicts = v23.load_v23_bundle(base)
    rid = str(reaction_id or "").strip()
    if not any(str(r.get("record_key") or "") == rid for r in records):
        raise v23.V23StoreError(f"Unknown reaction_id: {rid!r}", status=404)
    if isinstance(previous_entry, dict):
        verdicts[rid] = previous_entry
    else:
        verdicts.pop(rid, None)
    v23._atomic_write_json(base / v23.VERDICTS_FILENAME, verdicts)
    return {"ok": True, "reaction_id": rid, "restored": isinstance(previous_entry, dict)}
