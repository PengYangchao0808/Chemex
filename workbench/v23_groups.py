"""Aggregate isolated v2.3 records into smart review cards (route chains & screening tables).

All mutations (batch confirm, undo) persist exclusively to
``<v23_dir>/v23_human_verdicts.json``.  Never touches ``chemex.sqlite3``.
"""
from __future__ import annotations

import copy
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from chemex.tools.util import now_iso, sha256_json
from chemex.workbench import compound_registry as creg
from chemex.workbench import condition_parser as cparse
from chemex.workbench import v23_review as v23
from chemex.workbench import workbench_api as wb

_RATIO_RE = re.compile(r"([<>≤≥]?)\s*(\d+(?:\.\d+)?)\s*:\s*(\d+(?:\.\d+)?)(?:\s+([A-Za-z0-9:]+))?")
_NAT_SPLIT_RE = re.compile(r"(\d+)")


def _natural_key(text: Any) -> tuple[Any, ...]:
    parts = _NAT_SPLIT_RE.split(str(text or ""))
    return tuple((0, int(p)) if p.isdigit() else (1, p.lower()) for p in parts if p)


def _short_reagents(reagents: list[str] | None, limit: int = 3) -> str:
    items = [str(x).strip() for x in (reagents or []) if str(x).strip()]
    if not items:
        return "—"
    if len(items) <= limit:
        return ", ".join(items)
    return ", ".join(items[:limit]) + f" +{len(items) - limit}"


def _entry_flags(entry: dict[str, Any] | None) -> tuple[str, bool, list[str]]:
    r_status, _rev, _kind, _label = v23.review_status_for_entry(entry)
    edited = list((entry or {}).get("edited_fields") or [])
    has_err = bool(
        edited
        or r_status in ("needs_fix", "rejected")
        or (isinstance(entry, dict) and entry.get("error_code") in (2, 3, 4, 5))
    )
    return r_status, has_err, edited


def _canonical_product_list(rec: dict[str, Any], resolved_comp: dict[str, Any] | None = None) -> list[str]:
    """Return all distinct products (major + minor isomers) in original order."""
    p_ov = (resolved_comp or {}).get("products") or {}
    out: list[str] = []
    seen: set[str] = set()
    iso = rec.get("isomer_split")
    raw_list: list[str] = []
    if isinstance(iso, dict) and isinstance(iso.get("products"), list):
        for idx, p in enumerate(iso["products"]):
            if isinstance(p, dict) and str(p.get("smiles") or "").strip():
                raw_list.append(str(p_ov.get(str(idx)) or p["smiles"]).strip())
    main_smi = str(rec.get("product_smiles") or "").strip()
    if main_smi:
        parts = [x.strip() for x in main_smi.split(".") if x.strip()]
        if parts and "0" in p_ov and not (isinstance(iso, dict) and isinstance(iso.get("products"), list) and len(iso["products"]) > 1):
            parts[0] = str(p_ov["0"]).strip()
        raw_list.extend(parts)
    for s in raw_list:
        info = creg.analyze_smiles(s)
        key = info["parent_smiles"] if info else s
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    return out


def _canonical_reactant_list(pilot_item: dict[str, Any], resolved_comp: dict[str, Any]) -> list[str]:
    ov = resolved_comp.get("reactants") or {}
    out: list[str] = []
    for idx, r in enumerate(pilot_item.get("reactants") or []):
        if not isinstance(r, dict):
            continue
        smi = str(ov.get(str(idx)) or r.get("smiles") or "").strip()
        if not smi:
            continue
        info = creg.analyze_smiles(smi)
        out.append(info["parent_smiles"] if info else smi)
    return out


def _parse_ratio_info(sel_raw: Any) -> dict[str, Any]:
    text = cparse.normalize_dashes(sel_raw).strip()
    if not text:
        return {"display": "", "tag": "", "a": None, "b": None, "op": ""}
    low = text.lower()
    if low.startswith(("nd", "n.d.", "n.r.", "nr", "complex")):
        tag = re.sub(r"^(?:n\.?d\.?|n\.?r\.?|complex)\s*", "", text, flags=re.I).strip()
        disp = "complex" if low.startswith("complex") else "nd"
        return {"display": disp, "tag": tag, "a": None, "b": None, "op": ""}
    m = _RATIO_RE.search(text)
    if m:
        op = m.group(1) or ""
        a = float(m.group(2))
        b = float(m.group(3))
        tag = (m.group(4) or "").strip()
        disp = f"{op}{m.group(2)}:{m.group(3)}"
        return {"display": disp, "tag": tag, "a": a, "b": b, "op": op}
    return {"display": text[:16], "tag": "", "a": None, "b": None, "op": ""}


def _build_row_summary(
    rec: dict[str, Any],
    entry: dict[str, Any] | None,
    pilot_item: dict[str, Any],
    *,
    attach_reason: str = "",
) -> dict[str, Any]:
    rk = str(rec.get("record_key") or "")
    cond_raw = str(rec.get("conditions_raw") or (pilot_item.get("conditions") or {}).get("conditions_raw") or "").strip()
    parsed = cparse.parse_reaction_steps(
        cond_raw,
        reaction_type=rec.get("reaction_type") or pilot_item.get("reaction_type"),
        notes=pilot_item.get("notes"),
        explicit_substeps=pilot_item.get("substeps"),
    )
    c = parsed["conditions"]
    sel_raw = rec.get("selectivity_raw") or pilot_item.get("selectivity")
    sel = cparse.parse_selectivity(sel_raw)
    ratio_info = _parse_ratio_info(sel_raw)
    r_status, has_err, edited = _entry_flags(entry)
    rev_payload = entry.get("reviewed_payload") if isinstance(entry, dict) and isinstance(entry.get("reviewed_payload"), dict) else None
    if rev_payload and creg.collapsed_isomers(rec, rev_payload.get("structure") or {}):
        has_err = True
    y_raw = rev_payload.get("yield_raw") if rev_payload is not None else rec.get("yield_raw")
    sel_short = (
        ratio_info["display"]
        or sel.get("ez")
        or (f"{sel['ee']}% ee" if sel.get("ee") else (f"{sel['dr']} dr" if sel.get("dr") else ""))
    )
    has_product = bool(str(rec.get("product_smiles") or "").strip())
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
        "selectivity_raw": sel.get("raw") or "",
        "selectivity_short": sel_short,
        "selectivity_tag": ratio_info["tag"],
        "ratio_a": ratio_info["a"],
        "ratio_b": ratio_info["b"],
        "is_ratio_inverted": False,
        "has_product": has_product,
        "attach_reason": attach_reason,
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
    recs_with_reason: list[tuple[dict[str, Any], str]],
    verdicts: dict[str, Any],
    pilot_by_key: dict[str, dict[str, Any]],
    reg_by_rxn: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    rows = [
        _build_row_summary(
            r,
            verdicts.get(str(r.get("record_key") or "")),
            pilot_by_key.get(str(r.get("record_key") or "")) or {},
            attach_reason=reason,
        )
        for r, reason in recs_with_reason
    ]
    if kind == "route_chain":
        rows.sort(key=lambda x: (x["step"], _natural_key(x["unit_id"]), x["reaction_id"]))
    else:
        rows.sort(key=lambda x: (_natural_key(x["group"]), _natural_key(x["unit_id"]), x["reaction_id"]))

    # Detect selectivity column header and major/minor inversions across screening rows
    tags = Counter(r["selectivity_tag"] for r in rows if r["selectivity_tag"])
    has_selectivity = any(bool(r["selectivity_short"]) for r in rows)
    sel_header = tags.most_common(1)[0][0] if tags else ("比例 / 选择性" if has_selectivity else "")
    ge_count = sum(1 for r in rows if r["ratio_a"] is not None and r["ratio_b"] is not None and r["ratio_a"] >= r["ratio_b"])
    lt_count = sum(1 for r in rows if r["ratio_a"] is not None and r["ratio_b"] is not None and r["ratio_a"] < r["ratio_b"])
    if ge_count > 0 and lt_count > 0:
        majority_lt = lt_count > ge_count
        for r in rows:
            if r["ratio_a"] is not None and r["ratio_b"] is not None:
                r["is_ratio_inverted"] = (r["ratio_a"] >= r["ratio_b"]) if majority_lt else (r["ratio_a"] < r["ratio_b"])

    # Representative non-empty reaction scheme so empty-product entries (e.g. T2-1 <1%) inherit full diagram
    group_structure: dict[str, list[str]] | None = None
    for r, _ in recs_with_reason:
        rk = str(r.get("record_key") or "")
        rc = reg_by_rxn.get(rk) or {}
        prods = _canonical_product_list(r, rc)
        if prods:
            p_item = pilot_by_key.get(rk) or {}
            group_structure = {
                "reactants": _canonical_reactant_list(p_item, rc),
                "products": prods,
                "source_reaction_id": [rk],
            }
            break

    reviewed = sum(1 for r in rows if r["review_status"] != "draft")
    confirmed = sum(1 for r in rows if r["review_status"] == "human_confirmed")
    clean_confirmed = sum(1 for r in rows if r["review_status"] == "human_confirmed" and not r["edited_fields"])
    edited_confirmed = confirmed - clean_confirmed
    pending = sum(1 for r in rows if r["review_status"] in ("draft", "needs_review", "needs_fix"))
    errors = sum(1 for r in rows if r["has_error"])
    grps = sorted({str(r.get("group") or "") for r, _ in recs_with_reason if r.get("group")}, key=_natural_key)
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
        "clean_confirmed_count": clean_confirmed,
        "edited_confirmed_count": edited_confirmed,
        "pending_count": pending,
        "error_count": errors,
        "all_confirmed": confirmed == len(rows) and len(rows) > 0,
        "has_selectivity": has_selectivity,
        "selectivity_header": sel_header,
        "group_structure": group_structure,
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
    """Group v2.3 records into route chains, screening tables, and single cards.

    Key upgrades:
    - Unordered canonical product sets merge reversed major/minor multi-product pairs
      (e.g. ``18a+19a`` at ``91:9`` and ``19a+18a`` at ``3:97`` stay in one table).
    - Empty-product negative entries (``<1%``, ``nd``, ``0%``, ``N.R.``) attach back
      to their matching table instead of fracturing into orphan single cards.
    - Natural numeric row ordering (``T2-1, T2-2, ..., T2-16``).
    """
    base = v23.guard_v23_dir(v23_dir)
    records, blind_meta, verdicts = v23.load_v23_bundle(base)
    blind_set = set(blind_meta.get("record_keys") or [])
    req_subset = str(subset or "all").strip().lower()
    req_paper = str(paper or "").strip().casefold()

    paper_ids = sorted({str(r.get("paper_id") or "") for r in records if r.get("paper_id")})
    pilot_by_key: dict[str, dict[str, Any]] = {}
    reg_by_rxn: dict[str, dict[str, Any]] = {}
    for pid in paper_ids:
        if req_paper and pid.casefold() != req_paper and wb.paper_short(pid).casefold() != req_paper:
            continue
        for uid, it in creg._load_pilot_items(pid).items():
            pilot_by_key[f"{pid}:{uid}"] = it
        reg = creg.build_paper_registry(base, pid, records=records, verdicts=verdicts, persist=True)
        reg_by_rxn.update(reg["resolved_by_reaction"])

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
                    [(r, "") for r in recs],
                    verdicts,
                    pilot_by_key,
                    reg_by_rxn,
                )
            )
            for r in recs:
                claimed.add(str(r.get("record_key") or ""))

    # 2. Cluster non-empty records by (paper_id, sorted reactant_set, UNORDERED canonical product_set)
    tx_buckets: dict[tuple[str, tuple[str, ...], tuple[str, ...]], list[tuple[dict[str, Any], str]]] = defaultdict(list)
    empty_recs: list[tuple[dict[str, Any], tuple[str, ...]]] = []

    for rec in scoped:
        rk = str(rec.get("record_key") or "")
        if rk in claimed:
            continue
        pid = str(rec.get("paper_id") or "")
        it = pilot_by_key.get(rk) or {}
        rc = reg_by_rxn.get(rk) or {}
        lhs = tuple(sorted(_canonical_reactant_list(it, rc)))
        rhs_set = tuple(sorted(_canonical_product_list(rec, rc)))
        if rhs_set:
            tx_buckets[(pid, lhs, rhs_set)].append((rec, ""))
        else:
            empty_recs.append((rec, lhs))

    # Build lookup indexes for attaching empty-product negatives back to their owning table
    by_pgl: dict[tuple[str, str, tuple[str, ...]], list[tuple[str, tuple[str, ...], tuple[str, ...]]]] = defaultdict(list)
    by_pg_bucket: dict[tuple[str, str], list[tuple[str, tuple[str, ...], tuple[str, ...]]]] = defaultdict(list)
    for bkey, items in tx_buckets.items():
        pid, lhs, _rhs = bkey
        for r, _ in items:
            grp = str(r.get("group") or "")
            if grp:
                if bkey not in by_pgl[(pid, grp, lhs)]:
                    by_pgl[(pid, grp, lhs)].append(bkey)
                if bkey not in by_pg_bucket[(pid, grp)]:
                    by_pg_bucket[(pid, grp)].append(bkey)

    orphans: list[dict[str, Any]] = []
    for rec, lhs in empty_recs:
        pid = str(rec.get("paper_id") or "")
        grp = str(rec.get("group") or "")
        # Priority 1: exact (paper_id, group, lhs) maps to one unique reaction bucket
        cands = by_pgl.get((pid, grp, lhs), []) if grp else []
        if len(cands) == 1:
            tx_buckets[cands[0]].append((rec, "same_table_reactants"))
            continue
        # Priority 2: unique reaction bucket in same table (T\d+) with compatible reactants
        pg_cands = by_pg_bucket.get((pid, grp), []) if grp and grp.upper().startswith("T") else []
        if len(pg_cands) == 1:
            target_lhs = set(pg_cands[0][1])
            cur_lhs = set(lhs)
            if not cur_lhs or cur_lhs == target_lhs or cur_lhs.issubset(target_lhs) or target_lhs.issubset(cur_lhs):
                tx_buckets[pg_cands[0]].append((rec, "same_table_negative"))
                continue
        # Priority 3: also allow matching exact (paper_id, lhs) when unique across the paper & table-prefixed
        same_pl = [bk for bk in tx_buckets if bk[0] == pid and bk[1] == lhs]
        if lhs and len(same_pl) == 1:
            tx_buckets[same_pl[0]].append((rec, "same_reactants_negative"))
            continue
        orphans.append(rec)

    for (pid, _lhs, _rhs), recs_reason in tx_buckets.items():
        if len(recs_reason) > 1:
            ordered = sorted(recs_reason, key=lambda pair: (_natural_key(pair[0].get("group")), _natural_key(pair[0].get("unit_id")), str(pair[0].get("record_key") or "")))
            grps_lbl = "/".join(sorted({str(r.get("group") or "") for r, _ in ordered if r.get("group")}, key=_natural_key))
            lead_id = str(ordered[0][0].get("record_key") or "")
            groups.append(
                _pack_group(
                    f"screen:{pid}:{lead_id}",
                    "screening_group",
                    pid,
                    f"{grps_lbl}（{len(ordered)} 条）",
                    ordered,
                    verdicts,
                    pilot_by_key,
                    reg_by_rxn,
                )
            )
        else:
            rec, reason = recs_reason[0]
            rk = str(rec.get("record_key") or "")
            groups.append(
                _pack_group(
                    f"single:{rk}",
                    "single",
                    pid,
                    str(rec.get("label") or rec.get("unit_id") or rk),
                    [(rec, reason)],
                    verdicts,
                    pilot_by_key,
                    reg_by_rxn,
                )
            )

    for rec in orphans:
        rk = str(rec.get("record_key") or "")
        pid = str(rec.get("paper_id") or "")
        groups.append(
            _pack_group(
                f"single:{rk}",
                "single",
                pid,
                str(rec.get("label") or rec.get("unit_id") or rk),
                [(rec, "")],
                verdicts,
                pilot_by_key,
                reg_by_rxn,
            )
        )

    # Sort deterministically: paper_id asc, route_chain/screening first then single, natural lead id
    kind_order = {"route_chain": 0, "screening_group": 1, "single": 2}
    groups.sort(key=lambda g: (g["paper_id"], kind_order.get(g["kind"], 9), _natural_key(g["lead_reaction_id"])))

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
        structure = ((prev or {}).get("reviewed_payload") or {}).get("structure") or {}
        if creg.collapsed_isomers(rec_by_key[rid], structure):
            skipped.append(rid)
            continue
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
    creg.invalidate_registry_cache()
    return {"ok": True, "confirmed_ids": confirmed, "skipped_ids": skipped, "count": len(confirmed)}


def undo_v23_verdict(v23_dir: str | Path, reaction_id: str, previous_entry: Any = None) -> dict[str, Any]:
    """Undo the source and its still-untouched, attributable draft changes."""
    base = v23.guard_v23_dir(v23_dir)
    records, _, verdicts = v23.load_v23_bundle(base)
    rid = str(reaction_id or "").strip()
    if not any(str(r.get("record_key") or "") == rid for r in records):
        raise v23.V23StoreError(f"Unknown reaction_id: {rid!r}", status=404)
    rolled_back = []
    revision = int((verdicts.get(rid) or {}).get("revision") or 0)
    for target, entry in list(verdicts.items()):
        if not isinstance(entry, dict) or entry.get("decision") != "draft_edit":
            continue
        origin = entry.get("sync_origin") or {}
        if origin.get("source_id") != rid or origin.get("source_revision") != revision:
            continue
        if origin.get("after_hash") != sha256_json({k: v for k, v in entry.items() if k != "sync_origin"}):
            continue
        if origin.get("previous_entry") is None:
            del verdicts[target]
        else:
            verdicts[target] = origin["previous_entry"]
        rolled_back.append(target)
    if isinstance(previous_entry, dict):
        verdicts[rid] = previous_entry
    else:
        verdicts.pop(rid, None)
    v23._atomic_write_json(base / v23.VERDICTS_FILENAME, verdicts)
    creg.invalidate_registry_cache()
    return {"ok": True, "reaction_id": rid, "restored": isinstance(previous_entry, dict),
            "rolled_back_ids": rolled_back}
