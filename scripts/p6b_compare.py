"""P6-B pilot comparison report: P5 baseline vs P6 reaction graph pilot.

Read-only over P5/P6 state.json + recon JSON.  This is a pilot report, not an
acceptance gate: structure accuracy needs explicit gold/blind review and is
reported only after the P6 acceptance gate is run separately.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Mapping

DEFAULT_PAPERS = ["W2007448868", "W2023729038", "W2282820038", "W3091539140"]


def _load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _old_gap(u: Mapping[str, Any]) -> bool:
    return u.get("status") == "needs_review" and not u.get("product_smiles")


def _paper_row(p5_root: Path, p6_root: Path, recon_root: Path, paper: str) -> dict[str, Any]:
    p5 = _load(p5_root / paper / "state.json")
    p6 = _load(p6_root / paper / "state.json")
    rec_path = recon_root / f"{paper}.json"
    rec = _load(rec_path) if rec_path.is_file() else {"graphs": []}
    old_units = p5.get("units") or []
    gaps = [u for u in old_units if _old_gap(u)]
    gap_labels = [str(u.get("label")) for u in gaps]
    graphs = rec.get("graphs") or []
    graph_by_id = {g["graph_id"]: g for g in graphs}
    mapped_gap_graphs: dict[str, set[str]] = {}
    for g in graphs:
        for lab in g.get("existing_p5_labels") or []:
            if lab in gap_labels:
                mapped_gap_graphs.setdefault(str(lab), set()).add(g["graph_id"])
    touched = sorted({gid for s in mapped_gap_graphs.values() for gid in s})
    notapp_gap_graphs = sorted(g for g in touched if graph_by_id[g].get("topology") == "not_applicable")
    applicable_gap_graphs = sorted(g for g in touched if graph_by_id[g].get("topology") != "not_applicable" and not graph_by_id[g].get("duplicate_of"))
    old_gap_to_notapp = sum(1 for lab in gap_labels if any(graph_by_id[g].get("topology") == "not_applicable" for g in mapped_gap_graphs.get(lab, set())))
    old_gap_to_edges = sum(1 for lab in gap_labels if any(graph_by_id[g].get("topology") != "not_applicable" for g in mapped_gap_graphs.get(lab, set())))
    p6_graphs = list((p6.get("meta") or {}).get("reaction_graphs") or [])
    topologies = {"single_step": 0, "multi_step_route": 0, "scope_or_divergent": 0, "not_applicable": 0}
    for g in p6_graphs:
        topologies[str(g.get("topology") or "unknown")] = topologies.get(str(g.get("topology") or "unknown"), 0) + 1
    counts = p6.get("counts") or {}
    tiers = counts.get("provenance_tiers") or {}
    old_missing_reactants = sum(1 for u in old_units if not u.get("reactant_smiles"))
    p6_missing_reactants = sum(1 for u in p6.get("units") or [] if not u.get("reactant_smiles"))
    return {
        "paper_id": paper,
        "p5": {"units": len(old_units), "converged": sum(1 for u in old_units if u.get("status") == "converged"),
               "needs_review": sum(1 for u in old_units if u.get("status") == "needs_review"),
               "gap_units": len(gaps), "missing_reactants": old_missing_reactants,
               "gap_labels": gap_labels,
               "gap_resolved_to_not_applicable": old_gap_to_notapp,
               "gap_resolved_to_applicable_edges": old_gap_to_edges,
               "gap_touched_applicable_graphs": applicable_gap_graphs,
               "gap_touched_not_applicable_graphs": notapp_gap_graphs,
               "gap_applicable_edges": sum(len(graph_by_id[g].get("edges") or []) for g in applicable_gap_graphs)},
        "p6": {"units": counts.get("units_total", 0), "graphs": len(p6_graphs), "topologies": topologies,
               "not_applicable_graphs": sum(1 for g in p6_graphs if g.get("topology") == "not_applicable"),
               "deduplicated_graphs": sum(1 for g in p6_graphs if g.get("deduplicated")),
               "applicable_edges": counts.get("applicable_reaction_edges", 0),
               "converged": counts.get("converged", 0), "needs_review": counts.get("needs_review", 0),
               "pending": counts.get("pending", 0), "repair_pending": counts.get("repair_pending", 0),
               "awaiting_visual_review": counts.get("awaiting_visual_review", 0),
               "provenance_tiers": tiers, "missing_reactants": p6_missing_reactants,
               "open_task_kinds": counts.get("open_task_kinds") or {}, "phase": p6.get("phase")},
    }


def build_report(p5_root: Path, p6_root: Path, recon_root: Path, papers: list[str]) -> dict[str, Any]:
    rows = [_paper_row(p5_root, p6_root, recon_root, p) for p in papers]
    total = {
        "p5_units": sum(r["p5"]["units"] for r in rows),
        "p5_converged": sum(r["p5"]["converged"] for r in rows),
        "p5_gap_units": sum(r["p5"]["gap_units"] for r in rows),
        "p5_missing_reactants": sum(r["p5"]["missing_reactants"] for r in rows),
        "p6_units": sum(r["p6"]["units"] for r in rows),
        "p6_graphs": sum(r["p6"]["graphs"] for r in rows),
        "p6_not_applicable_graphs": sum(r["p6"]["not_applicable_graphs"] for r in rows),
        "p6_deduplicated_graphs": sum(r["p6"]["deduplicated_graphs"] for r in rows),
        "p6_applicable_edges": sum(r["p6"]["applicable_edges"] for r in rows),
        "p6_converged": sum(r["p6"]["converged"] for r in rows),
        "p6_needs_review": sum(r["p6"]["needs_review"] for r in rows),
        "p6_pending": sum(r["p6"]["pending"] for r in rows),
        "gap_to_not_applicable_graphs": sum(len(r["p5"]["gap_touched_not_applicable_graphs"]) for r in rows),
        "gap_labels_to_not_applicable": sum(r["p5"]["gap_resolved_to_not_applicable"] for r in rows),
        "gap_labels_to_applicable": sum(r["p5"]["gap_resolved_to_applicable_edges"] for r in rows),
        "gap_applicable_edges_created": sum(r["p5"]["gap_applicable_edges"] for r in rows),
        "p6_missing_reactants": sum(r["p6"]["missing_reactants"] for r in rows),
    }
    total["p6_new_edges_vs_p5"] = total["p6_applicable_edges"] - (total["p5_units"] - total["p5_gap_units"])
    return {"schema": "chemex.p6b-compare.v1", "papers": papers, "totals": total, "rows": rows,
            "note": "Reaction-graph coverage only; structure accuracy remains locked until explicit gold and blind sample are supplied to p6_acceptance."}


def render_markdown(rep: Mapping[str, Any]) -> str:
    t = rep["totals"]
    lines = ["# ChemEx P6-B 四篇 pilot 对比（P5 基线 → P6 反应图）", "",
             f"范围：{', '.join(rep['papers'])}；P6 state-only 对比，**结构正确率门禁保持冻结**。", "",
             "## 汇总", "",
             "| 指标 | P5 基线 | P6 pilot |", "| --- | ---: | ---: |",
             f"| units | {t['p5_units']} | {t['p6_units']} |",
             f"| 可提取反应 edges | — | {t['p6_applicable_edges']} |",
             f"| NOT_APPLICABLE 图 | — | {t['p6_not_applicable_graphs']} |",
             f"| 去重的一般箭头图 | — | {t['p6_deduplicated_graphs']} |",
             f"| 旧 unit_gap | {t['p5_gap_units']} | 0（重建为图/边） |",
             f"| 旧 gap → NOT_APPLICABLE 图（去重后） | — | {t['gap_to_not_applicable_graphs']} |",
             f"| 旧 gap 标签 → NOT_APPLICABLE（含 DFT 多行合 1 图） | — | {t['gap_labels_to_not_applicable']} |",
             f"| 旧 gap → 适用反应 edges | — | {t['gap_labels_to_applicable']} 个 old gap → {t['gap_applicable_edges_created']} 条 edges |",
             f"| 旧缺 reactant 的 units | {t['p5_missing_reactants']} | {t['p6_missing_reactants']} |",
             f"| P6 converged / needs_review / pending | — | {t['p6_converged']} / {t['p6_needs_review']} / {t['p6_pending']} |", "",
             "## 分篇", "",
             "| 论文 | P5 units (gap) | P6 units | graphs (notapp / dedup) | P6 edges | 旧 gap→notapp / edges | P6 conv / nr / pending | tiers |",
             "| --- | --- | ---: | --- | ---: | --- | --- | --- |"]
    for r in rep["rows"]:
        p5 = r["p5"]; p6 = r["p6"]
        lines.append(f"| {r['paper_id']} | {p5['units']} ({p5['gap_units']}) | {p6['units']} | {p6['graphs']} ({p6['not_applicable_graphs']} / {p6['deduplicated_graphs']}) | {p6['applicable_edges']} | {p5['gap_resolved_to_not_applicable']} / {p5['gap_resolved_to_applicable_edges']} | {p6['converged']} / {p6['needs_review']} / {p6['pending']} | {json.dumps(p6['provenance_tiers'], ensure_ascii=False)} |")
    lines += ["", "## 说明", "",
              "- 旧 42 个 gap 中，本四篇占 27 个（W228 13 + W309 14）；其余 15 个在 W197/W1995/W436，未在本轮 P6-B 范围。",
              "- 27 个旧 gap 经 graph recon 变为 11 个 NOT_APPLICABLE 图 + 11 个适用图（53 条 arrow/row edges）；这 53 条不是 53 个独立旧 unit，而是对旧粗粒度图的原子化重拆。",
              "- W200 的 P6 图还新拆出 5 条旧 P5 没有的反应（前体链 4 条 + 12g→13 1 条）；W2023 16 条 = 旧 16 行。",
              "- not_applicable（逆合成/机理/概念/TOC/DFT 表）不再算 gap；仍保留在 reaction_graphs 表与 state 中可审计。",
              "- 结构正确率不在本表计算：必须由 p6_acceptance 的显式 gold + blind sample 决定；没有 gold 时保持 frozen_m4。"]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="P6-B P5-vs-P6 reaction-graph pilot comparison (read-only)")
    ap.add_argument("--p5-root", default="_scratch/chemex_v2_p5/skills")
    ap.add_argument("--p6-root", default="_scratch/chemex_v2_p6/skills")
    ap.add_argument("--recon-root", default="_scratch/chemex_v2_p6/recon")
    ap.add_argument("--papers", nargs="*", default=DEFAULT_PAPERS)
    ap.add_argument("--out", default=None)
    ap.add_argument("--format", choices=["json", "md"], default="md")
    args = ap.parse_args(argv)
    rep = build_report(Path(args.p5_root), Path(args.p6_root), Path(args.recon_root), list(args.papers))
    text = render_markdown(rep) if args.format == "md" else json.dumps(rep, ensure_ascii=False, indent=2)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(json.dumps({"ok": True, "out": str(out), "format": args.format, "totals": rep["totals"]}, ensure_ascii=False))
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
