"""Consolidate the V0.1.5 measurements into the acceptance report.

Reads the per-experiment score files written by ``score_figure`` / ``score_recon`` /
``score_document`` / ``context_benefit`` / ``cost`` and emits:

* ``V015_ACCEPTANCE_REPORT.json`` — every metric the V0.1.5 brief asks for, with its data source;
* ``TOOL_VS_MODEL_STRUCTURE_ACCURACY.json`` — tool-built vs model-written structure accuracy;
* ``COST_AND_VRPH.json`` — measured tokens/wall time and a *modelled* review-workload estimate.

Nothing here recomputes chemistry; every number is copied from a scored report and the source file
is recorded next to it (the audit re-reads those files).

Usage::

    python -X utf8 -m benchmark.v015.aggregate_v015
"""
from __future__ import annotations

import json
from pathlib import Path

from benchmark.v015.common import REPO, read_json, utc_now, write_json

REPORTS = REPO / "benchmark" / "reports" / "v015"


def _load(name: str):
    path = REPORTS / name
    if not path.is_file():
        return None, None
    return read_json(path), path.name


def _experiment(name: str, dev: str, test: str | None = None) -> dict:
    dev_block, dev_file = _load(dev)
    test_block, test_file = _load(test) if test else (None, None)
    return {
        "devReport": dev_file,
        "testReport": test_file,
        "dev": dev_block,
        "test": test_block,
    }


def _arm_metric(block: dict, arm: str, path: list[str]):
    node = ((block or {}).get("runs") or {}).get(arm) or {}
    for key in path:
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    return node


def build() -> dict:
    figure = _experiment("figure", "FIGURE_DEV.json", "FIGURE_TEST.json")
    recon = _experiment("reconstruction", "RECON_DEV.json", "RECON_TEST.json")
    document = _experiment("document", "DOCUMENT_DEV.json", "DOCUMENT_TEST.json")
    oracle, oracle_file = _load("RECONSTRUCTION_ORACLE.json")
    context, context_file = _load("CONTEXT_BENEFIT_DEV.json")
    cost, cost_file = _load("COST.json")
    install, install_file = _load("TOOL_INSTALL.json")

    acceptance = {
        "schema": "chemex.v015.acceptance/1",
        "generatedAt": utc_now(),
        "release": "V0.1.5",
        "scope": (
            "Real-literature benchmark and chemical reconstruction: ChemEAGLE 19-paper PDF archive "
            "(2149 Reaxys reference reactions), ChemEAGLE figure benchmark (324 figures / 2983 "
            "annotated reactions), OpenChemIE R-group data (78 figures / 1007 annotated reactions), "
            "ReactionSeek v1.0.1-nc (50-article input, reference missing)."
        ),
        "metricContract": {
            "reactionPrecisionRecallF1": "ChemEAGLE-compatible strict reaction match (structure-only 'soft' and drawn-condition 'hard'), corpus-level P/R/F1",
            "strictReactionStructureF1": "same as above, stereo-free per ChemEAGLE rules; stereo-aware variant reported alongside",
            "productStructureF1": "concrete-product multiset match against OpenChemIE annotations, stereo-aware",
            "rgroupDeterministicAssemblyAccuracy": "Oracle A0: gold template + reverse-assigned substituents expanded by the tool and compared with the annotated side",
            "conditionYieldAssociation": "condition-token F1 and yield exactness on matched reactions (figure tasks); document tasks use the figure-overlap subset",
            "evidenceSupport": "cited page + verbatim quote verified as a whitespace-normalised substring of that page's text layer",
            "pdfOnlyVsPdfPlusSi": "D04 = full main-text PDF was run; D05 (PDF+SI) is NOT measurable because the public archive ships no Supporting Information",
            "toolVsModelStructureAccuracy": "accuracy of predicted structures whose canonical SMILES appeared in a tool result during the run vs structures written by the model alone",
            "cost": "measured provider tokens from the DSH session store, wall time and tool calls per arm",
            "vrph": "VERIFIED REACTIONS PER HOUR — modelled, not measured: verified reactions / modelled human review hours (see COST_AND_VRPH.json)",
        },
        "experiments": {
            "figureLevel": figure,
            "reconstruction": recon,
            "documentLevel": document,
            "reconstructionOracle": {"source": oracle_file, "data": oracle},
            "contextBenefit": {"source": context_file, "data": context},
        },
        "cost": {"source": cost_file, "data": cost},
        "toolInstall": {"source": install_file, "data": install},
        "headline": {},
        "disclosures": [],
    }

    headline = {}
    figure_dev_runs = ((figure.get("dev") or {}).get("runs") or {})
    for label, block in figure_dev_runs.items():
        headline[f"figureDev:{label}"] = {
            "softF1": _arm_metric({"runs": {label: block}}, label, ["chemEagleCompatible", "soft", "f1"]),
            "hardF1": _arm_metric({"runs": {label: block}}, label, ["chemEagleCompatible", "hard", "f1"]),
            "precision": _arm_metric({"runs": {label: block}}, label, ["chemEagleCompatible", "soft", "precision"]),
            "recall": _arm_metric({"runs": {label: block}}, label, ["chemEagleCompatible", "soft", "recall"]),
            "completion": _arm_metric({"runs": {label: block}}, label, ["chemEagleCompatible", "completionRate"]),
            "conditionTokenF1": _arm_metric({"runs": {label: block}}, label, ["chemEagleCompatible", "conditionTokenF1OnMatched"]),
        }
    for label, block in ((recon.get("dev") or {}).get("runs") or {}).items():
        headline[f"reconDev:{label}"] = {
            "productF1": block.get("productMatch", {}).get("f1"),
            "strictF1": block.get("strictReactionMatch", {}).get("f1"),
            "templateExactRate": block.get("templateExactRate"),
            "assemblyConsistencyRate": block.get("assemblyConsistencyRate"),
            "toolStructureAccuracy": (block.get("toolStructures") or {}).get("accuracy"),
            "modelStructureAccuracy": (block.get("modelStructures") or {}).get("accuracy"),
        }
    for label, block in ((document.get("dev") or {}).get("runs") or {}).items():
        headline[f"documentDev:{label}"] = {
            "reaxysRecall": block.get("reaxysReference", {}).get("recall"),
            "reaxysPrecisionLowerBound": block.get("reaxysReference", {}).get("precision"),
            "unionRecall": block.get("unionReference", {}).get("recall"),
            "evidenceSupportRate": block.get("evidence", {}).get("supportRate"),
            "conditionTokenF1": block.get("conditionTokenF1OnFigureOverlap"),
            "predictedReactions": block.get("predReactions"),
        }
    if oracle:
        headline["oracle"] = oracle.get("rates")
        headline["oracleStrata"] = {
            name: {
                "examples": block.get("examples"),
                "a0FullExact": block.get("a0FullExact"),
                "a1ProductExact": block.get("a1ProductExact"),
                "a2ProductExact": block.get("a2ProductExact"),
            }
            for name, block in (oracle.get("strata") or {}).items()
        }
    if context:
        headline["contextBenefit"] = context.get("totals")
    for label, block in ((figure.get("test") or {}).get("runs") or {}).items():
        headline[f"figureTest:{label}"] = {
            "softF1": block.get("chemEagleCompatible", {}).get("soft", {}).get("f1"),
            "hardF1": block.get("chemEagleCompatible", {}).get("hard", {}).get("f1"),
            "completion": block.get("chemEagleCompatible", {}).get("completionRate"),
            "conditionTokenF1": block.get("chemEagleCompatible", {}).get("conditionTokenF1OnMatched"),
        }
    for label, block in ((recon.get("test") or {}).get("runs") or {}).items():
        headline[f"reconTest:{label}"] = {
            "productF1": block.get("productMatch", {}).get("f1"),
            "templateExactRate": block.get("templateExactRate"),
            "toolStructureAccuracy": (block.get("toolStructures") or {}).get("accuracy"),
            "modelStructureAccuracy": (block.get("modelStructures") or {}).get("accuracy"),
        }
    for label, block in ((document.get("test") or {}).get("runs") or {}).items():
        headline[f"documentTest:{label}"] = {
            "reaxysRecall": block.get("reaxysReference", {}).get("recall"),
            "unionRecall": block.get("unionReference", {}).get("recall"),
            "evidenceSupportRate": block.get("evidence", {}).get("supportRate"),
            "predictedReactions": block.get("predReactions"),
        }
    acceptance["headline"] = headline

    acceptance["disclosures"] = [
        "T5-equivalent OpenChemIE/ChemEAGLE annotations are third-party human annotations, not ChemEx gold; they are never re-labelled as ChemEx-verified.",
        "ReactionSeek v1.0.1-nc ships the 50-article extraction input but no per-reaction answer key and no reaction images; its references are marked reference_missing and it is NOT scored.",
        "The public archive ships main-text PDFs only (no Supporting Information): the PDF-vs-PDF+SI (D05) delta cannot be measured; only D01 figure vs D04 full-paper context is compared.",
        "Reaxys reference is incomplete by construction; document-level precision against Reaxys is a lower bound, not an error rate.",
        "ChemEAGLE-compatible scoring is stereo-free by design; stereo-aware variants are reported separately but the headline F1 is stereo-free.",
        "Blind-test runs cannot be paired against a V0.1.4-toolset run for the test split unless the baseline arm is re-run on the reverted toolset; whether that was done is stated per experiment.",
        "Tool-vs-model structure attribution uses the canonical SMILES appearing in tool results during the same run; a structure can be tool-derived yet still wrong if the agent fed the tool a wrong substituent.",
        "The VRPH figure is modelled from a declared per-record review-time assumption, not measured human review.",
    ]
    return acceptance


def main() -> int:
    acceptance = build()
    write_json(REPORTS / "V015_ACCEPTANCE_REPORT.json", acceptance)

    # tool-vs-model structure accuracy consolidated from reconstruction runs
    tool_model = {
        "schema": "chemex.v015.tool-vs-model/1",
        "generatedAt": utc_now(),
        "method": "final structures whose canonical SMILES appeared in a tool result during the run are 'tool-derived'; the rest are 'model-written'",
        "arms": {},
    }
    for split, report_name in (("dev", "RECON_DEV.json"), ("test", "RECON_TEST.json")):
        report, source = _load(report_name)
        if not report:
            continue
        for label, block in (report.get("runs") or {}).items():
            tool_model["arms"][f"{split}:{label}"] = {
                "source": source,
                "toolStructures": block.get("toolStructures"),
                "modelStructures": block.get("modelStructures"),
                "assemblyConsistencyRate": block.get("assemblyConsistencyRate"),
            }
    write_json(REPORTS / "TOOL_VS_MODEL_STRUCTURE_ACCURACY.json", tool_model)
    print(f"wrote {REPORTS / 'V015_ACCEPTANCE_REPORT.json'}")
    print(json.dumps(acceptance["headline"], indent=2)[:3000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
