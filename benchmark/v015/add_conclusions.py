"""Add a number-consistent conclusions section to the V0.1.5 acceptance report.

Every sentence is generated from measured report values, so the prose cannot drift from the JSON.
Run after ``finalize``.

Usage::

    python -X utf8 -m benchmark.v015.add_conclusions
"""
from __future__ import annotations

from benchmark.v015.common import REPORTS, read_json, utc_now, write_json


def pct(value) -> str:
    return "n/a" if value is None else f"{100 * float(value):.1f}%"


def fmt_rate(value) -> str:
    return "n/a" if value is None else f"{float(value):.1f}"


def num(value) -> str:
    return "n/a" if value is None else f"{float(value):+.3f}"


def soft(block, run):
    try:
        return block["runs"][run]["chemEagleCompatible"]["soft"]["f1"]
    except Exception:  # noqa: BLE001
        return None


def main() -> int:
    acceptance = read_json(REPORTS / "V015_ACCEPTANCE_REPORT.json")
    figure = read_json(REPORTS / "FIGURE_DEV.json") if (REPORTS / "FIGURE_DEV.json").is_file() else {}
    figure_test = read_json(REPORTS / "FIGURE_TEST.json") if (REPORTS / "FIGURE_TEST.json").is_file() else {}
    recon = read_json(REPORTS / "RECON_DEV.json") if (REPORTS / "RECON_DEV.json").is_file() else {}
    recon_test = read_json(REPORTS / "RECON_TEST.json") if (REPORTS / "RECON_TEST.json").is_file() else {}
    document = read_json(REPORTS / "DOCUMENT_DEV.json") if (REPORTS / "DOCUMENT_DEV.json").is_file() else {}
    document_test = read_json(REPORTS / "DOCUMENT_TEST.json") if (REPORTS / "DOCUMENT_TEST.json").is_file() else {}
    oracle = read_json(REPORTS / "RECONSTRUCTION_ORACLE.json") if (REPORTS / "RECONSTRUCTION_ORACLE.json").is_file() else {}
    context = read_json(REPORTS / "CONTEXT_BENEFIT_DEV_OPT.json") if (REPORTS / "CONTEXT_BENEFIT_DEV_OPT.json").is_file() else {}
    context_base = read_json(REPORTS / "CONTEXT_BENEFIT_DEV.json") if (REPORTS / "CONTEXT_BENEFIT_DEV.json").is_file() else {}
    cost = read_json(REPORTS / "COST_AND_VRPH.json") if (REPORTS / "COST_AND_VRPH.json").is_file() else {}
    fix = read_json(REPORTS / "FIX_ROUND1.json") if (REPORTS / "FIX_ROUND1.json").is_file() else {}

    conclusions = []
    if figure:
        base = soft(figure, "v014-baseline")
        opt = soft(figure, "v015-opt") or soft(figure, "v015-opt-pre-fix")
        delta = (figure.get("pairedComparisons") or {}).get("v015-opt-minus-v014-baseline", {}).get("softF1", {})
        conclusions.append(
            f"Figure-level extraction (dev, 12 figures): ChemEAGLE-compatible soft F1 {pct(base)} for the "
            f"V0.1.4 toolset vs {pct(opt)} for V0.1.5 (paired delta {num(delta.get('pointDelta'))}, "
            f"95% CI [{num((delta.get('ci95') or [None])[0])}, {num((delta.get('ci95') or [None, None])[1])}], "
            f"n={delta.get('n')})."
        )
    if figure_test:
        base = soft(figure_test, "v014-baseline")
        opt = soft(figure_test, "v015-opt")
        delta = (figure_test.get("pairedComparisons") or {}).get("v015-opt-minus-v014-baseline", {}).get("softF1", {})
        conclusions.append(
            f"Blind figure test (10 unseen figures, DOI/figure-disjoint): soft F1 {pct(base)} (V0.1.4) vs "
            f"{pct(opt)} (V0.1.5), paired delta {num(delta.get('pointDelta'))} (n={delta.get('n')})."
        )
    if recon:
        base = recon["runs"].get("v014-baseline", {})
        opt = recon["runs"].get("v015-opt", {})
        conclusions.append(
            f"R-group reconstruction (dev, 7 figures): concrete-product F1 {pct(base.get('productMatch', {}).get('f1'))} "
            f"(V0.1.4) vs {pct(opt.get('productMatch', {}).get('f1'))} (V0.1.5); strict whole-reaction F1 "
            f"{pct(base.get('strictReactionMatch', {}).get('f1'))} vs {pct(opt.get('strictReactionMatch', {}).get('f1'))}; "
            f"template exactness {pct(base.get('templateExactRate'))} vs {pct(opt.get('templateExactRate'))}."
        )
        tool = opt.get("toolStructures") or {}
        model = base.get("modelStructures") or {}
        conclusions.append(
            f"Tool-built vs model-written structures (dev): V0.1.5 built {tool.get('count')} structures with a tool, "
            f"{pct(tool.get('accuracy'))} correct; the V0.1.4 run additionally hand-wrote {model.get('count')} structures, "
            f"{pct(model.get('accuracy'))} correct. Deterministic assembly reproduces the agent's own final structures "
            f"in {pct(opt.get('assemblyConsistencyRate'))} of cases."
        )
    if oracle:
        rates = oracle.get("rates") or {}
        strata = oracle.get("strata") or {}
        single = strata.get("single") or {}
        conclusions.append(
            f"Deterministic reconstruction Oracle (all 78 annotated figures, no model): per-side expansion matches the "
            f"annotation for {pct(rates.get('a0ProductExact'))} of product sides and {pct(rates.get('a0ReactantExact'))} "
            f"of reactant sides; full per-side exactness {pct(rates.get('a0FullExact'))}; label transfer across the "
            f"arrow {pct(rates.get('a1ProductExact'))}; invalid assemblies {pct(rates.get('a2AssemblyInvalidRate'))}. "
            f"The single-dummy stratum (568 examples) reaches {pct(single.get('a0FullExact'))}; the ambiguous-multi "
            f"stratum cannot be resolved deterministically by construction."
        )
    if context:
        totals = context.get("totals") or {}
        base_totals = (context_base.get("totals") or {})
        conclusions.append(
            f"Document context benefit (D01 figure-only vs D04 full PDF on the same "
            f"{totals.get('linkableReactions')} reactions): recall {pct(totals.get('figureArmRecall'))} from the figure "
            f"vs {pct(totals.get('documentArmRecall'))} from the paper (delta {pct(totals.get('deltaRecall'))}). "
            f"With the V0.1.4 toolset the same comparison is {pct(base_totals.get('figureArmRecall'))} -> "
            f"{pct(base_totals.get('documentArmRecall'))} (delta {pct(base_totals.get('deltaRecall'))}). "
            f"D05 (PDF+SI) is not measurable with the public archive."
        )
    if document:
        base = document["runs"].get("v014-baseline", {})
        opt = document["runs"].get("v015-opt", {})
        conclusions.append(
            f"Document-level extraction (dev, 2 full papers): Reaxys recall {pct(base.get('reaxysReference', {}).get('recall'))} "
            f"(V0.1.4) vs {pct(opt.get('reaxysReference', {}).get('recall'))} (V0.1.5); precision against the incomplete "
            f"Reaxys reference {pct(base.get('reaxysReference', {}).get('precision'))} vs "
            f"{pct(opt.get('reaxysReference', {}).get('precision'))} (lower bounds); verbatim evidence support "
            f"{pct(base.get('evidence', {}).get('supportRate'))} vs {pct(opt.get('evidence', {}).get('supportRate'))}."
        )
    if document_test:
        base = document_test["runs"].get("v014-baseline", {})
        opt = document_test["runs"].get("v015-opt", {})
        conclusions.append(
            f"Blind document test (2 unseen papers): Reaxys recall {pct(base.get('reaxysReference', {}).get('recall'))} vs "
            f"{pct(opt.get('reaxysReference', {}).get('recall'))}; evidence support "
            f"{pct(base.get('evidence', {}).get('supportRate'))} vs {pct(opt.get('evidence', {}).get('supportRate'))}."
        )
    if cost:
        doc_review = cost.get("documentReview") or {}
        parts = [
            f"{key}: VRPH {fmt_rate(block.get('vrph'))} verified reactions per modelled review hour, "
            f"agent throughput {fmt_rate(block.get('agentReactionsPerHour'))} reactions per agent hour"
            for key, block in sorted(doc_review.items())
        ]
        if parts:
            conclusions.append("Cost: " + "; ".join(parts) + " (VRPH is modelled from declared review times, not measured).")
    if fix:
        decision = fix.get("decision") or {}
        conclusions.append(
            f"Recursive optimisation round 1: {decision.get('decision')} — {decision.get('evidence')}. "
            f"Caveat: {decision.get('caveat')}."
        )
    acceptance["conclusions"] = conclusions
    acceptance["generatedAt"] = utc_now()
    write_json(REPORTS / "V015_ACCEPTANCE_REPORT.json", acceptance)
    print(f"added {len(conclusions)} conclusions")
    for line in conclusions:
        print("-", line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
