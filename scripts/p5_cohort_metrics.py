"""Compute the M3 10-paper cohort metrics from P5 skill-state ledgers (read-only, no model calls)."""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATE_ROOT = ROOT / "_scratch" / "chemex_v2_p5" / "skills"
COHORT_JSON = ROOT / "_scratch" / "chemex_v2_p5" / "cohort" / "cohort.json"
P4_METRICS = ROOT / "_scratch" / "chemex_v2_p4_vlm" / "out" / "p4_e2e_metrics.json"
PROD_DB = ROOT / "02_reactions" / "chemex.sqlite3"
COHORT_REVIEW = ROOT / "_scratch" / "chemex_v2_p5" / "cohort_review" / "cohort_import_manifest.json"


def _load(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def _route(unit: dict) -> str:
    src = str(unit.get("structure_source") or unit.get("route_used") or "")
    low = src.lower()
    if "p3 cache" in low:
        return "p3_ocsr_cache"
    if "p2" in low or "production snapshot" in low:
        return "p2_snapshot"
    if "template" in low:
        return "template_graft"
    if "opsin" in low:
        return "opsin"
    if unit.get("product_smiles"):
        return "other"
    return "pending_no_structure"


def compute() -> dict:
    cohort = _load(COHORT_JSON)
    papers = cohort.get("papers") or []
    rows = []
    units_all = []
    for entry in papers:
        pid = entry["paper_id"]
        state = _load(STATE_ROOT / pid / "state.json")
        units = state.get("units") or []
        for _u in units:
            _u = dict(_u); _u.setdefault("paper_id", pid); units_all.append(_u)
        counts = state.get("counts") or {}
        routes = Counter(_route(u) for u in units)
        full_slots = []
        for u in units:
            has = bool(u.get("product_smiles")) and bool(u.get("reactant_smiles")) and bool(u.get("conditions")) \
                and bool(u.get("yield_raw")) and bool(u.get("evidence"))
            if has:
                full_slots.append(u.get("label"))
        rows.append({
            "paper_id": pid, "short": entry.get("short"), "group": entry.get("group"),
            "expected_estimate": (entry.get("expected_reaction_count") or {}).get("estimate"),
            "expected_range": (entry.get("expected_reaction_count") or {}).get("range"),
            "units": len(units), "converged": counts.get("converged", 0),
            "needs_review": counts.get("needs_review", 0), "pending": counts.get("pending", 0),
            "phase": state.get("phase"), "open_tasks": counts.get("open_tasks", 0),
            "open_task_kinds": counts.get("open_task_kinds") or {},
            "missing_slots": counts.get("missing_slots") or [],
            "seed_source": (state.get("meta") or {}).get("seed", {}).get("source"),
            "routes": dict(routes), "full_slot_units": full_slots,
            "hrms_conflicts": counts.get("hrms_conflicts", 0),
            "missing_reactant_units": len(counts.get("missing_reactant_smiles") or []),
        })
    total_units = len(units_all)
    status = Counter(str(u.get("status") or "pending") for u in units_all)
    route_all = Counter(_route(u) for u in units_all)
    rounds = Counter(str(int(u.get("round_id") or 1)) for u in units_all)
    repairs = sum(1 for u in units_all if int(u.get("repair_count") or 0) > 0)
    p4 = _load(P4_METRICS)
    cohort_manifest = _load(COHORT_REVIEW)
    full_units = []
    full_candidate = 0
    full_needs = 0
    for u in units_all:
        ok = bool(u.get("product_smiles")) and bool(u.get("reactant_smiles")) and bool(u.get("conditions")) \
            and bool(u.get("yield_raw")) and bool(u.get("evidence"))
        if ok:
            full_units.append({"label": u.get("label"), "paper_id": u.get("paper_id"), "status": u.get("status")})
            if str(u.get("status")) == "converged" and u.get("hrms_status") == "MATCH":
                full_candidate += 1
            else:
                full_needs += 1
    totals = {
        "units": total_units, "converged": status.get("converged", 0), "needs_review": status.get("needs_review", 0),
        "pending": status.get("pending", 0), "expected_estimate_sum": sum(int(r.get("expected_estimate") or 0) for r in rows),
    }
    return {
        "schema": "chemex.p5.m3-cohort-metrics.v1",
        "papers": rows,
        "totals": totals,
        "structure_paths": {
            "opsin": route_all.get("opsin", 0), "template_graft": route_all.get("template_graft", 0),
            "p3_ocsr_cache": route_all.get("p3_ocsr_cache", 0), "p2_snapshot": route_all.get("p2_snapshot", 0),
            "fresh_visual_ocsr": 0, "other": route_all.get("other", 0),
            "pending_no_structure": route_all.get("pending_no_structure", 0),
        },
        "rounds": {"distribution": dict(sorted(rounds.items())), "units_with_repair": repairs,
                   "max_repair": 2, "max_macro_rounds": 3},
        "completion": {
            "full_slot_units": len(full_units), "full_slot_candidate": full_candidate,
            "full_slot_needs_review": full_needs, "full_slot_list": full_units,
            "missing_reactants_units": sum(1 for u in units_all if not u.get("reactant_smiles") and u.get("product_smiles")),
            "no_structure_units": sum(1 for u in units_all if not u.get("product_smiles")),
            "unit_has_evidence_ratio": round(sum(1 for u in units_all if u.get("evidence")) / total_units, 4) if total_units else 0,
        },
        "gates": {
            "hrms_conflict_units": [{"paper_id": r["paper_id"], "count": r["hrms_conflicts"]} for r in rows if r["hrms_conflicts"]],
            "repair_units": [{"paper_id": u.get("paper_id"), "label": u.get("label"), "round_id": u.get("round_id"), "repair_count": u.get("repair_count")}
                             for u in units_all if int(u.get("round_id") or 1) > 1 or int(u.get("repair_count") or 0) > 0],
            "recrop_history_available_in_state": sum(1 for u in units_all if u.get("recrop_history")),
            "p4_prior": {"tokens_estimated_total": sum(int((p.get("token_usage") or {}).get("total_tokens") or 0) for p in (p4.get("papers") or {}).values()),
                         "request_count": sum(int((p.get("token_usage") or {}).get("calls") or 0) for p in (p4.get("papers") or {}).values()),
                         "note": "includes W2023 one discarded audit call (6519 est tokens); see P4 report"},
            "m3_new_vlm_requests": 0,
            "note": "M3 only seeded state ledgers and ran deterministic tools; no new VLM/OCR calls were made.",
        },
        "cohort_review_import": cohort_manifest.get("totals") if cohort_manifest else None,
        "production_sha256": _sha(PROD_DB),
        "limitations": [
            "M3 is a cohort baseline/state bootstrap, not ten full extractions. Only the P4-closed 25 units are candidate/needs_review; 45 units remain pending tasks.",
            "W2023 16 structures are P3 OCSR cache provenance; P4/P5 did not re-solve them. W440 only has 2/49 focus units. W200/W2023 candidate units still lack reactant_smiles.",
            "Gate effectiveness / false-pass rate needs the human review to be meaningful; no production human_confirmed was signed by the agent.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "_scratch" / "chemex_v2_p5" / "m3" / "cohort_metrics.json"))
    args = ap.parse_args(argv)
    metrics = compute()
    out = Path(args.out); out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(metrics, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"out": str(out), "totals": metrics["totals"], "structure_paths": metrics["structure_paths"],
                      "full_slot_units": metrics["completion"]["full_slot_units"],
                      "rounds": metrics["rounds"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
