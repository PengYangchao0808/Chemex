"""Generate a review triage/risk register for the P5 cohort review library."""
from __future__ import annotations
import argparse, csv, json, sqlite3
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB = ROOT / "_scratch" / "chemex_v2_p5" / "cohort_review_full" / "02_reactions" / "chemex.sqlite3"
DEFAULT_OUT = ROOT / "_scratch" / "chemex_v2_p5" / "m4"


def build(db: Path = DEFAULT_DB, out_dir: Path = DEFAULT_OUT) -> dict:
    con = sqlite3.connect("file:" + str(db) + "?mode=ro", uri=True); con.row_factory = sqlite3.Row
    rows = con.execute("SELECT reaction_id,paper_id,review_status,machine_payload FROM reactions ORDER BY paper_id,reaction_id").fetchall()
    ev_counts = {r[0]: int(r[1]) for r in con.execute("SELECT reaction_id, COUNT(*) FROM evidence GROUP BY reaction_id")}
    con.close()
    records = []
    for r in rows:
        p = json.loads(r["machine_payload"]); p5 = p.get("p5_review") or {}; st = p.get("structure") or {}
        gate = p5.get("hrms") or {}; status = gate.get("status")
        src = str(p5.get("structure_source") or "")
        reasons = []
        if status == "MISMATCH":
            if gate.get("formula_match") is False: reasons.append("HRMS_FORMULA_MISMATCH")
            if gate.get("mass_match") is False: reasons.append("HRMS_MASS_MISMATCH")
        elif not gate or status is None:
            reasons.append("NO_HRMS_GATE")
        if not st.get("products"): reasons.append("PRODUCT_STRUCTURE_MISSING")
        elif not st.get("reactants"): reasons.append("REACTANT_SMILES_MISSING")
        if "p3 cache" in src.lower(): reasons.append("P3_OCSR_CACHE")
        if "production snapshot" in src.lower() or "p3_e2e_snapshot" in src.lower(): reasons.append("SNAPSHOT_NOT_FRESH")
        full_slot = bool(st.get("products") and st.get("reactants") and gate and gate.get("status") == "MATCH"
                         and p.get("yield_raw") and p.get("conditions") and ev_counts.get(r["reaction_id"], 0) > 0)
        if r["review_status"] == "needs_review":
            tier = "P0_NEEDS_REVIEW"
        elif not st.get("products") or not st.get("reactants"):
            tier = "P1_STRUCTURAL_GAP"
        elif not gate or status != "MATCH":
            tier = "P2_UNVERIFIED_HRMS"
        elif full_slot:
            tier = "P3_FULL_SLOT_CANDIDATE"
        else:
            tier = "P2_PARTIAL_CANDIDATE"
            reasons.append("CONDITIONS_YIELD_OR_EVIDENCE_MISSING")
        records.append({"paper_id": r["paper_id"], "reaction_id": r["reaction_id"], "label": p.get("entry_label"),
                        "candidate_status": "candidate" if r["review_status"] == "draft" else r["review_status"],
                        "tier": tier, "reasons": reasons, "hrms_status": status,
                        "structure_source": src, "yield_raw": p.get("yield_raw")})
    summary = Counter(x["tier"] for x in records)
    reason_counts = Counter(y for x in records for y in x["reasons"])
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "review_risk_register.json").write_text(json.dumps({"schema": "chemex.p5-review-triage.v1", "total": len(records), "tiers": dict(summary), "reasons": dict(reason_counts), "rows": records}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with (out_dir / "review_risk_register.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["tier", "paper_id", "label", "reaction_id", "candidate_status", "hrms_status", "reasons", "structure_source", "yield_raw"])
        w.writeheader()
        for x in records:
            w.writerow({**x, "reasons": ";".join(x["reasons"])})
    return {"total": len(records), "tiers": dict(summary), "reasons": dict(reason_counts), "out_dir": str(out_dir)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--db", default=str(DEFAULT_DB)); ap.add_argument("--out-dir", default=str(DEFAULT_OUT)); a = ap.parse_args()
    print(json.dumps(build(Path(a.db), Path(a.out_dir)), ensure_ascii=False, indent=2))
