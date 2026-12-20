"""M3-B metrics for the expanded 10-paper review library (baseline + W440/W217 production snapshots)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FULL_ROOT = ROOT / "_scratch" / "chemex_v2_p5" / "cohort_review_full"
FULL_DB = FULL_ROOT / "02_reactions" / "chemex.sqlite3"
FULL_MANIFEST = FULL_ROOT / "cohort_import_manifest.json"
STATE_ROOT = ROOT / "_scratch" / "chemex_v2_p5" / "skills"
COHORT_JSON = ROOT / "_scratch" / "chemex_v2_p5" / "cohort" / "cohort.json"
P4_METRICS = ROOT / "_scratch" / "chemex_v2_p4_vlm" / "out" / "p4_e2e_metrics.json"
PROD_DB = ROOT / "02_reactions" / "chemex.sqlite3"


def _load(path: Path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def _route(paper_id: str, source: str, structure: dict) -> str:
    low = str(source or "").lower()
    if paper_id == "W2029042971":
        return "p3_e2e_snapshot"
    if "p3 cache" in low:
        return "p3_ocsr_cache"
    if paper_id == "W2176528826":
        return "production_w217_snapshot"
    if "opsin" in low:
        return "opsin"
    if "template" in low:
        return "template_graft"
    if "ocsr" in low:
        return "fresh_visual_ocsr"
    if "p2" in low or "production" in low:
        return "p2_snapshot"
    if not structure.get("products"):
        return "pending_no_structure"
    return "other"


def compute() -> dict:
    if not FULL_DB.is_file():
        raise SystemExit(f"expanded review DB missing: {FULL_DB}")
    manifest = _load(FULL_MANIFEST)
    cohort = _load(COHORT_JSON)
    papers = {p["paper_id"]: p for p in cohort.get("papers") or [] if isinstance(p, dict)}
    con = sqlite3.connect("file:" + str(FULL_DB) + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute("SELECT reaction_id,paper_id,review_status,machine_payload,flags FROM reactions ORDER BY paper_id,reaction_id").fetchall()
        ev_counts = {r[0]: int(r[1]) for r in con.execute("SELECT reaction_id, COUNT(*) FROM evidence GROUP BY reaction_id")}
    finally:
        con.close()
    routes = Counter()
    rounds = Counter()
    full_units = []
    recrop_units = []
    per_paper = {}
    no_structure = missing_react = 0
    for r in rows:
        pid = str(r["paper_id"])
        payload = json.loads(r["machine_payload"])
        p5 = payload.get("p5_review") or {}
        st = payload.get("structure") or {}
        src = str(p5.get("structure_source") or "")
        route = "structure_gap" if p5.get("unit_gap") else _route(pid, src, st)
        routes[route] += 1
        rounds[str(int(p5.get("round_id") or 1))] += 1
        if p5.get("recrop_history"):
            recrop_units.append(r["reaction_id"])
        if not st.get("products"):
            no_structure += 1
        if st.get("products") and not st.get("reactants"):
            missing_react += 1
        full = (bool(payload.get("yield_raw")) and bool(payload.get("conditions"))
                and bool(st.get("reaction_smiles")) and bool(st.get("reactants")) and bool(st.get("products"))
                and ev_counts.get(str(r["reaction_id"]), 0) > 0)
        if full:
            full_units.append({"reaction_id": r["reaction_id"], "paper_id": pid,
                               "label": payload.get("entry_label"), "review_status": r["review_status"]})
        rec = per_paper.setdefault(pid, {"paper_id": pid, "short": (papers.get(pid) or {}).get("short"), "group": (papers.get(pid) or {}).get("group"),
                                          "expected_estimate": ((papers.get(pid) or {}).get("expected_reaction_count") or {}).get("estimate"),
                                          "units": 0, "candidate": 0, "needs_review": 0,
                                          "full_slot_units": 0, "hrms_conflict": 0, "source": "state_ledger"})
        rec["units"] += 1
        if r["review_status"] == "draft":
            rec["candidate"] += 1
        elif r["review_status"] == "needs_review":
            rec["needs_review"] += 1
        if full:
            rec["full_slot_units"] += 1
        gate = p5.get("hrms") or {}
        if gate.get("status") == "MISMATCH":
            rec["hrms_conflict"] += 1
        if pid == "W2029042971":
            rec["source"] = "p3_e2e_snapshot"
        elif p5.get("cohort", {}).get("source") == "production_snapshot" or pid in {"W4401793206", "W2176528826"}:
            rec["source"] = "production_snapshot"
        rec["phase"] = (manifest.get("papers", {}).get(pid, {}) or {}).get("stage")
    totals = {"units": len(rows), "candidate": sum(1 for r in rows if r["review_status"] == "draft"),
              "needs_review": sum(1 for r in rows if r["review_status"] == "needs_review"),
              "expected_estimate_sum": sum(int(x.get("expected_estimate") or 0) for x in per_paper.values())}
    rounds_vals = {int(k): v for k, v in rounds.items()}
    return {
        "schema": "chemex.p5.m3b-cohort-metrics.v1",
        "scope": "10-paper cohort state baseline + W440 49/W217 26 production snapshot backfill",
        "totals": totals,
        "papers": list(per_paper.values()),
        "structure_paths": dict(routes),
        "completion": {
            "full_slot_units": len(full_units),
            "full_slot_candidate": sum(1 for x in full_units if x["review_status"] == "draft"),
            "full_slot_needs_review": sum(1 for x in full_units if x["review_status"] == "needs_review"),
            "by_paper": dict(Counter(x["paper_id"] for x in full_units)),
            "full_slot_list": full_units,
            "missing_reactants_units": missing_react,
            "no_structure_units": no_structure,
        },
        "rounds": {"distribution": rounds_vals, "units_with_repair": sum(1 for r in rows if int((json.loads(r["machine_payload"]).get("p5_review") or {}).get("repair_count") or 0) > 0),
                   "max_repair": 2, "max_macro_rounds": 3},
        "gates": {
            "hrms_conflicts": [dict(x) for x in per_paper.values() if x.get("hrms_conflict")],
            "recrop_units": recrop_units,
            "p4_prior_tokens_estimated": sum(int((p.get("token_usage") or {}).get("total_tokens") or 0) for p in (_load(P4_METRICS).get("papers") or {}).values()),
            "m3_new_vlm_requests": 0,
            "note": "W440 49 and W217 26 are existing production snapshots imported for review, not fresh P5 Skill extraction. W217 has no independent current HRMS gate in these artifacts; its HRMS checks remain unknown. W440 HRMS was recomputed electron-corrected: 46 MATCH / 3 MISMATCH (3am/3ao/3oi). W197 3, W1995 5, W436 7, W309 14 and W228 13 coarse scheme/figure/table units are gap-only needs_review (unit_gap, no SMILES) after native attempts; W228 scheme-008 is one real OCSR+verify-chem+visual+HRMS candidate (108th candidate), but lacks yield/conditions so not full-slot. All 10 papers are terminal ready_for_human; audits committed.",
        },
        "production_sha256": _sha(PROD_DB),
        "limitations": [
            "10/10 papers have terminal unit ledgers (all ready_for_human): 172 units / 108 candidate / 64 needs_review / 0 pending; 42 units are structure-gap needs_review (no SMILES) and 1 unit (W228 scheme-008) is a fresh native OCSR candidate.",
            "W200/W2023 candidates (23) still lack reactant_smiles; W2023 structures are P3 OCSR cache; W440/W217 are older production snapshots, W2029 is a P3 e2e snapshot; only W228 scheme-008 is a fresh P5 OCSR candidate (missing yield/conditions); the remaining 41 non-candidate units are gaps/not extracted.",
            "No human_confirmed, false-pass rate or review time measurement yet; production DB untouched.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "_scratch" / "chemex_v2_p5" / "m3" / "cohort_metrics_full.json"))
    args = ap.parse_args(argv)
    m = compute()
    out = Path(args.out); out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(m, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"out": str(out), "totals": m["totals"], "structure_paths": m["structure_paths"],
                      "completion": {k: v for k, v in m["completion"].items() if k != "full_slot_list"}}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
