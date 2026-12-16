#!/usr/bin/env python3
"""Run the six real pilots through the public ChemEx chain and project pilot6/."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from chemex import __version__, cache, review, store  # noqa: E402
from chemex.extract import PROMPT_VERSION, run_extract  # noqa: E402
from chemex.util import now_iso, write_json_atomic, write_text_atomic  # noqa: E402

PILOTS = [
    {"paper_id": "W2942533607", "label": "Himalensine A", "tier": 1},
    {"paper_id": "W3014483157", "label": "Thebainone A", "tier": 1},
    {"paper_id": "W4362736944", "label": "Kopsone", "tier": 1},
    {"paper_id": "W2951154017", "label": "Sundiversifolide", "tier": 1},
    {"paper_id": "W3091539140", "label": "Mitrephorone A", "tier": 1},
    {"paper_id": "W4401793206", "label": "Asymmetric Fe-catalyzed clicking (methodology)", "tier": 2},
]


def _pilot_output(data_dir: Path, vault_dir: Path, paper_id: str, run_report: dict, all_ids: list[str]) -> dict:
    conn = store.connect(data_dir)
    try:
        docs = store.get_documents(conn, paper_id)
        rows = store.list_reactions(conn, paper_id)
        main_doc = next((d for d in docs if d["doc_type"] == "main"), docs[0] if docs else {})
        si_docs = [d for d in docs if d["doc_type"] == "si"]
        evidence = {rid: store.get_evidence(conn, rid) for rid in all_ids}
    finally:
        conn.close()
    out_dir = data_dir / "pilot6" / paper_id
    if out_dir.exists():
        # Only derived projections are replaced; source PDFs and the DB are untouched.
        shutil.rmtree(out_dir)
    (out_dir / "structures").mkdir(parents=True, exist_ok=True)
    (out_dir / "crops").mkdir(parents=True, exist_ok=True)

    extraction_lines = []
    evidence_lines = []
    yields = []
    selectivity = []
    ring_rows = []
    structure_rows = []
    for row in rows:
        rid = row["reaction_id"]
        payload = store.active_payload(row)
        evidence_lines.extend(evidence[rid])
        extraction_lines.append({"reaction_id": rid, "paper_id": paper_id, "review_status": row["review_status"],
                                 "revision": row["revision"], "outcome": row["outcome"],
                                 "yield_value": row["yield_value"], "flags": row["flags"], "payload": payload})
        yields.append({"reaction_id": rid, "entry_label": payload.get("entry_label"),
                       "yield_raw": payload.get("yield_raw"), "yield_value": payload.get("yield_value"),
                       "yield_lower": payload.get("yield_lower"), "yield_upper": payload.get("yield_upper"),
                       "outcome": payload.get("outcome"), "yield_type": payload.get("yield_type"),
                       "yield_scope": payload.get("yield_scope")})
        selectivity.append({"reaction_id": rid, **dict(payload.get("selectivity") or {})})
        ring_rows.append({"reaction_id": rid, "entry_label": payload.get("entry_label"),
                          "formed_ring_sizes": payload.get("formed_ring_sizes"),
                          "target_carbocycle_sizes": payload.get("target_carbocycle_sizes"),
                          "author_ring_description": payload.get("author_ring_description"),
                          "ring_assignment": payload.get("ring_assignment"),
                          "ambiguity_flags": [f for f in payload.get("flags", []) if "RING" in f]})
        structure_rows.append({"reaction_id": rid, "status": (payload.get("structure") or {}).get("structure_status"),
                               "structure_hash": row.get("structure_hash"),
                               "product_count": len((payload.get("structure") or {}).get("products") or []),
                               "reactant_count": len((payload.get("structure") or {}).get("reactants") or []),
                               "reaction_smiles": (payload.get("structure") or {}).get("reaction_smiles")})
        image = review.ensure_structure_image(data_dir, row)
        if image:
            src = data_dir / image
            shutil.copyfile(src, out_dir / "structures" / (rid + src.suffix))
        for idx, ev in enumerate(evidence[rid], 1):
            crop = ev.get("crop_path")
            if crop and (data_dir / crop).is_file():
                target = out_dir / "crops" / rid / f"{idx:02d}-{Path(crop).name}"
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(data_dir / crop, target)

    write_text_atomic(out_dir / "extraction.jsonl",
                      "".join(json.dumps(x, ensure_ascii=False, sort_keys=True) + "\n" for x in extraction_lines))
    write_text_atomic(out_dir / "evidence.jsonl",
                      "".join(json.dumps(x, ensure_ascii=False, sort_keys=True) + "\n" for x in evidence_lines))
    write_json_atomic(out_dir / "structures" / "structure_status.json", structure_rows)

    statuses = Counter(x["status"] for x in structure_rows)
    total = len(rows)
    with_evidence = sum(1 for row in rows if evidence[row["reaction_id"]])
    unverified = sum(1 for row in rows if any("EVIDENCE_UNVERIFIED" in f or "EVIDENCE_PARTIAL_QUOTE" in f for f in row["flags"]))
    pending = [row["reaction_id"] for row in rows if row["review_status"] != "human_confirmed"]
    docs_perf = [{"doc_id": d["doc_id"], "doc_type": d["doc_type"], "page_count": d.get("page_count"),
                  "from_cache": d["from_cache"], "seconds": d["seconds"]} for d in run_report.get("documents", [])]
    report = {
        "paper_id": paper_id, "doi": main_doc.get("doi"), "title": main_doc.get("title"),
        "identity": {"paper_id": paper_id, "doi": main_doc.get("doi"), "title": main_doc.get("title")},
        "main_available": any(d["doc_type"] == "main" and d["parse_status"] == "complete" for d in docs),
        "si_available": bool(si_docs) and all(d["parse_status"] == "complete" for d in si_docs),
        "documents": [{"doc_id": d["doc_id"], "doc_type": d["doc_type"], "source_path": d["source_path"],
                       "document_sha256": d["document_sha256"], "parse_key": d["parse_key"],
                       "parse_status": d["parse_status"], "parser_version": d["parser_version"]} for d in docs],
        "si_note": "present and parsed" if si_docs else "not present in the received archive; main-text facts only",
        "core_reactions": {"count": total, "tier": PILOTS_BY_ID[paper_id]["tier"],
                           "locators": [{"reaction_id": r["reaction_id"], "entry_label": store.active_payload(r).get("entry_label"),
                                         "reaction_role": store.active_payload(r).get("reaction_role")} for r in rows]},
        "structure_extraction": {"status_counts": dict(statuses), "full_reactions_valid": statuses.get("valid", 0),
                                 "product_smiles_rows": sum(1 for x in structure_rows if x["product_count"] > 0),
                                 "total_rows": total, "failed_or_pending": total - statuses.get("valid", 0),
                                 "rows": structure_rows},
        "evidence_traceability": {"reactions_with_evidence": with_evidence, "total_reactions": total,
                                  "ratio": round(with_evidence / total, 6) if total else None,
                                  "evidence_rows": len(evidence_lines), "unverified_or_partial_rows": unverified},
        "ring_size": {"rows": ring_rows,
                      "ambiguity_rows": sum(1 for r in ring_rows if r["ambiguity_flags"])},
        "yield": {"rows": yields},
        "selectivity": {"rows": selectivity},
        "human_review": {"pending_count": len(pending), "pending_ids": pending,
                         "status_counts": dict(Counter(r["review_status"] for r in rows)), "human_confirmed": total - len(pending)},
        "performance": {"parse_seconds": round(sum(d["seconds"] for d in docs_perf), 4),
                        "extract_seconds": run_report.get("extract_seconds"),
                        "ingest_seconds": run_report.get("ingest_seconds"),
                        "paper_pipeline_seconds": run_report.get("seconds"),
                        "documents": docs_perf,
                        "extraction_cache_hit": run_report.get("extraction_cache_hit"),
                        "extraction_key": run_report.get("extraction_key")},
        "generated_at": now_iso(), "chemex_version": __version__, "prompt_version": PROMPT_VERSION,
        "parser_version": cache.PARSER_VERSION, "parser_config_hash": cache.PARSER_CONFIG_HASH,
        "known_limitations": LIMITATIONS[paper_id],
    }
    write_json_atomic(out_dir / "quality_report.json", report)
    return report


LIMITATIONS = {
    "W2942533607": ["Tier-1 selected model cycloadduct 16: 52% is over 3 steps (sequence), not a single-step yield.",
                    "No atom-mapped reaction SMILES: full reaction structure and bond-level ring assignment stay for manual review.",
                    "Main-text solvent/temperature/time for 14→16 were not extracted from SI; minor dr for substrate scope not enumerated."],
    "W3014483157": ["No SI file was present in the archive; only main-text facts were used.",
                    "The main text gives no numeric yield for the key cycloadduct 14: outcome is not_reported, never zero.",
                    "Conditions are qualitative (low temperature); no reaction SMILES/bond mapping is available."],
    "W4362736944": ["Structure is unresolved (no machine-readable structures in source); ring labels come from author text and need manual confirmation.",
                    "Reflux is retained as qualitative; it is not converted to a guessed numeric temperature.",
                    "Entry 12 has a main-text 76% yield and SI 76%/dr 13:1; 13:1 comes from SI and is not claimed for every related substrate."],
    "W2951154017": ["No SI file was present in the archive; 71% and 7:1 rely on main text plus Scheme 2 caption.",
                    "71% is combined yield of a separable 7:1 10/11 mixture, not a single-isomer yield.",
                    "No reaction SMILES/bond mapping. The seven-membered carbocycle pre-exists and is merely fused to the newly formed isoxazoline."],
    "W3091539140": ["Early-route nitrile oxide cycloaddition 24→25 (64%) is deliberately kept separate from optimised 38→26 (52%).",
                    "Ring sizes [5,6] and target carbocycle [6] come from author text, not an RDKit graph mapping.",
                    "No reaction SMILES/bond mapping; solvent/time/temperature for the early entry are not fully reported in the quoted prose."],
    "W4401793206": ["Tier-2 covers all 47 SI-characterized product IDs plus two main-text optimization controls (49 rows).",
                    "Product SMILES were resolved from systematic names with legacy OPSIN 2.10.0 and RDKit-canonicalized; reactants and atom-mapped reaction connectivity are NOT auto-assigned, so rows are partial not full reactions.",
                    "Per-entry temperature/time and some nitrone-scope conditions are inherited from the general procedure or left unresolved, not silently guessed.",
                    "3ab optimization entry 7 (89%, 88% ee) and SI isolated characterization (82%, 90% ee) are separate rows flagged for manual comparison."],
}
PILOTS_BY_ID = {p["paper_id"]: p for p in PILOTS}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", default=str(ROOT / "02_reactions"))
    parser.add_argument("--vault-dir", default=str(ROOT / "03_obsidian_vault"))
    args = parser.parse_args()
    data_dir = Path(args.data_dir).resolve()
    vault_dir = Path(args.vault_dir).resolve()
    runs = []
    for pilot in PILOTS:
        pid = pilot["paper_id"]
        # Pilot inputs live outside the code package, with the reaction data.
        pilots_dir = data_dir / "pilots"
        if not (pilots_dir / "manifests").is_dir():
            pilots_dir = ROOT / "02_reactions" / "pilots"
        manifest = pilots_dir / "manifests" / f"{pid}.jsonl"
        seed = pilots_dir / "seeds" / f"{pid}.json"
        rep = run_extract(data_dir=data_dir, manifest=manifest, tier=pilot["tier"], draft_file=seed)
        rep["label"] = pilot["label"]
        rep["data_dir"] = "02_reactions"
        runs.append(rep)
        print(f"extracted {pid} {pilot['label']}: drafts={sum(p['drafts'] for p in rep['papers'])} ingested={rep['ingested']} evidence={rep['evidence_rows']}", flush=True)
    cards = review.export_cards(data_dir, vault_dir)
    run_by_paper = {p["paper_id"]: p for r in runs for p in r["papers"]}
    # Attach document performance to the paper report for the quality projection.
    for r in runs:
        for i, p in enumerate(r["papers"]):
            ids = set(p["document_ids"])
            p["documents"] = [d for d in r["documents"] if d["doc_id"] in ids]
    reports_dir = data_dir / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    write_json_atomic(reports_dir / "pilot_extraction_runs.json",
                      {"generated_at": now_iso(), "chemex_version": __version__, "runs": runs,
                       "cards": [str(Path(c).resolve().relative_to(ROOT)).replace(os.sep, "/") for c in cards]})
    summaries = []
    for pilot in PILOTS:
        pid = pilot["paper_id"]
        conn = store.connect(data_dir)
        try:
            ids = [r["reaction_id"] for r in store.list_reactions(conn, pid)]
        finally:
            conn.close()
        # report document metadata for performance sits on the paper report as 'documents'
        report = _pilot_output(data_dir, vault_dir, pid, run_by_paper[pid], ids)
        report["paper_tier"] = pilot["tier"]
        write_json_atomic(data_dir / "pilot6" / pid / "quality_report.json", report)
        summaries.append({"paper_id": pid, "label": pilot["label"], "tier": pilot["tier"],
                          "reactions": report["core_reactions"]["count"],
                          "evidence_ratio": report["evidence_traceability"]["ratio"],
                          "structure_status": report["structure_extraction"]["status_counts"],
                          "pending_human_review": report["human_review"]["pending_count"]})
    write_json_atomic(reports_dir / "pilot_index.json", {"generated_at": now_iso(), "pilots": summaries})
    print(json.dumps(summaries, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
