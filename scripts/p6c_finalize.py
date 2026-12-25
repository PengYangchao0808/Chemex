"""Finalize the 25+12 review only against current, complete P6-C ledgers."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
import json
import sqlite3

from chemex import paths, skill_state
from chemex.p6_gate import evaluate_gates, gate_from_state_dirs, metrics_from_state_summary
from chemex.p6c_triage import precheck
from chemex.workbench import blind_review as blind


def checked_exports(manifest, answers, units):
    cards = manifest["cards"]
    by_id = {card["reaction_id"]: card for card in cards}
    if (Counter(card["layer"] for card in cards) != {"random": 25, "highrisk": 12}
            or len(by_id) != 37 or len({(x["paper_id"], x["unit_uid"]) for x in cards}) != 37):
        raise ValueError("Expected 25 random and 12 high-risk distinct samples")
    if Counter(a["reaction_id"] for a in answers) != Counter(by_id.keys()):
        raise ValueError(f"Blind review incomplete or duplicate answers ({len(answers)}/37)")
    for answer in answers:
        if answer.get("packet_id", manifest.get("packet_id")) != manifest.get("packet_id"):
            raise ValueError("Stale blind-review answer")
        blind.validate_answer_item(answer, by_id, answer.get("ts"))
        card = by_id[answer["reaction_id"]]
        unit = units.get((card["paper_id"], card["unit_uid"]))
        if unit is None or any(card.get(k) != unit.get(k) for k in
                               ("label", "product_smiles", "reactant_smiles", "provenance_tier")):
            raise ValueError(f"Stale blind-review card: {card['reaction_id']}")
    exports = blind.compute_exports(manifest, answers)
    if len(exports["sample"]) != 25 or len(exports["highrisk_sample"]) != 12:
        raise ValueError("Invalid or incomplete stratified sample")
    return exports


def finalize():
    root = paths.state_root()
    out = paths.p6c_state_dir() / "blind_review_all10"
    manifest = blind.load_manifest(out)
    answers = blind.load_answers_file(out)
    papers = sorted(root.glob("*/state.sqlite3"))
    if {str(p.parent.resolve()) for p in papers} != set(manifest["state_dirs"]):
        raise ValueError("Review and state directories differ")
    units = {}
    for db in papers:
        with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            meta = json.loads(conn.execute("SELECT meta_json FROM papers").fetchone()[0])
            if not meta.get("p6c_mode") or meta.get("paper_id") != db.parent.name:
                raise ValueError(f"Invalid P6-C state: {db}")
            for uid, data in conn.execute("SELECT unit_uid, data_json FROM units"):
                units[db.parent.name, uid] = json.loads(data)
    exports = checked_exports(manifest, answers, units)
    # Explicit DB files avoid silently reading stale state.json mirrors.
    checks = precheck(papers)
    if not checks["passed"]:
        raise ValueError(f"Precheck failed: {checks['failures']}")
    summary = gate_from_state_dirs(papers)
    if summary["units_total"] != len(units) or summary["papers_total"] != len(papers):
        raise ValueError("Incomplete database read")
    gate = evaluate_gates(metrics_from_state_summary(summary), sample=exports["sample"],
                          gold=exports["gold"], state_legacy_cache_used=summary["legacy"]["legacy_cache_used"])
    if not gate["manual_review_unlocked"] or gate["sample_size"] != 25:
        raise ValueError(f"Blind review did not pass: {gate['failures']}")
    if answers != blind.load_answers_file(out) or manifest != blind.load_manifest(out):
        raise ValueError("Review changed during evaluation")
    gate["blind_review"] = {"packet_id": manifest["packet_id"], "random": 25, "highrisk": 12,
                            "precheck_passed": True}
    return skill_state.record_p6_gate(gate, state_root=root, papers=[p.parent.name for p in papers])


if __name__ == "__main__":
    try:
        print(json.dumps(finalize(), ensure_ascii=False, indent=2))
    except (ValueError, OSError, KeyError, sqlite3.Error, blind.SaveError, skill_state.SkillError) as exc:
        raise SystemExit(str(exc)) from exc
