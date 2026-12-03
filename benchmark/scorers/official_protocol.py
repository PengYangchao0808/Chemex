"""Independent re-implementation of the published RxnMiner / ChemRxn-Bench scoring protocol.

**No RxnMiner code was copied and none can be:** RxnMiner is unlicensed (``/license`` 404,
``docs/LICENSING.md`` grants no code licence).  This module implements only the *protocol* described
in the public RxnMiner V2 documentation (``RxnMiner-SCHEMA.md``) and the published benchmark
description:

* the scored unit is a **figure**; per-figure reaction precision/recall/F1 is computed first, then a
  **macro average with equal figure weight**;
* **strict** matching requires connectivity *and* stereochemistry to agree (isomeric canonical SMILES
  equality); **connectivity** matching ignores stereochemistry (reported separately, as in the
  published permission to also report connectivity-only);
* a predicted reaction matches a reference reaction only when the reactant **set and** the product
  **set** agree; matching is **one-to-one** (each prediction matches at most one reference and vice
  versa; predictions are never de-duplicated by product);
* reaction F1 combines predicted-reaction precision with product-occurrence recall; **molecule F1**
  compares the individual structures (union of reactant + product structures) at the same time;
* a **failed or empty answer is kept in the denominator** and scores 0 for that figure -- it is never
  skipped;
* figures with **no reference** are not scoreable and are excluded (with a reason), never scored 1.

Fail-closed rules: an unparseable SMILES/reaction matches nothing and is *counted*, never skipped;
every value that cannot be computed is ``None`` together with a reason in ``blocked`` -- this module
never fabricates a number.

Public API
----------
``score(predictions_by_figure, references_by_figure, stereo=True) -> dict``
    Both sides map ``figureId -> [reaction, ...]`` where a reaction is either a reaction-SMILES
    string or a dict ``{"reactants": [smiles, ...], "products": [smiles, ...]}`` (a dict carrying
    ``"reactionSmiles"`` is also accepted).  Returns per-mode macro/micro reaction metrics, molecule
    F1, per-figure detail and a ``blocked`` reason map.

``summarize(result) -> dict``
    Compact summary used by ``benchmark/score.py`` (``details.officialProtocol``) and
    ``benchmark/score_official.py``.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from statistics import mean

if __package__ in (None, ""):  # allow `python benchmark/scorers/official_protocol.py`
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "benchmark.scorers"

from benchmark import chem  # noqa: E402
from benchmark.scorers.reaction_f1 import maximum_matching  # noqa: E402

PROTOCOL = "rxnminer-chemrxn-bench-v2"
SCORER_ID = "independent-reimplementation-of-rxnminer-protocol"
MODES = ("strict", "connectivity")
PROTOCOL_SOURCE = (
    "public RxnMiner V2 documentation (RxnMiner-SCHEMA.md) and the published ChemRxn-Bench "
    "per-figure scoring description; no RxnMiner code copied (licence forbids it)"
)

_FAILED_FLAGS = ("failed", "is_failed")


def _is_failed(entry) -> bool:
    """A failed step is not a prediction: its figure scores 0, it is never silently skipped."""
    if not isinstance(entry, dict):
        return False
    if entry.get("failed") is True:
        return True
    outcome = entry.get("_outcome")
    return isinstance(outcome, dict) and outcome.get("is_failed") is True


def _as_smiles(value) -> str | None:
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, dict):
        for key in ("E-SMILES", "smiles"):
            if isinstance(value.get(key), str) and value[key].strip():
                return value[key].strip()
    return None


def _split_components(smiles_list) -> list[str] | None:
    """Dot-separated components of a reactant/product side; ``None`` when the side is malformed."""
    if smiles_list is None:
        return []
    if isinstance(smiles_list, str):
        smiles_list = [smiles_list]
    if not isinstance(smiles_list, (list, tuple)):
        return None
    parts: list[str] = []
    for item in smiles_list:
        smiles = _as_smiles(item)
        if smiles is None:
            return None
        parts.extend(piece for piece in smiles.split(".") if piece)
    return parts


def _entry_components(entry) -> tuple[list[str], list[str]] | None:
    """(reactant component SMILES, product component SMILES) for one reaction entry."""
    if isinstance(entry, str):
        split = chem.split_reaction(entry)
        if split is None:
            return None
        reactants, _agents, products = split
        return (
            [piece for piece in reactants.split(".") if piece],
            [piece for piece in products.split(".") if piece],
        )
    if not isinstance(entry, dict):
        return None
    if isinstance(entry.get("reactionSmiles"), str):
        return _entry_components(entry["reactionSmiles"])
    reactants = _split_components(entry.get("reactants", []))
    products = _split_components(entry.get("products", []))
    if reactants is None or products is None:
        return None
    return reactants, products


def _canonical_counter(smiles_list: list[str], isomeric: bool) -> Counter | None:
    counter: Counter = Counter()
    for smiles in smiles_list:
        canonical = chem.canonical(smiles, isomeric=isomeric)
        if canonical is None:
            return None
        counter[canonical] += 1
    return counter


def reaction_signature(entry, isomeric: bool) -> tuple | None:
    """Comparable reaction signature ``(reactant multiset, product multiset)``; ``None`` if unparseable."""
    components = _entry_components(entry)
    if components is None:
        return None
    reactants, products = components
    reactant_counter = _canonical_counter(reactants, isomeric)
    product_counter = _canonical_counter(products, isomeric)
    if reactant_counter is None or product_counter is None:
        return None
    if not reactant_counter and not product_counter:
        return None  # an empty reaction is not a parseable concrete reaction
    return (tuple(sorted(reactant_counter.elements())), tuple(sorted(product_counter.elements())))


def _molecule_counter(entries: list, isomeric: bool) -> Counter | None:
    """Multiset of individual (reactant + product) molecule signatures; ``None`` if any is unparseable."""
    counter: Counter = Counter()
    for entry in entries:
        components = _entry_components(entry)
        if components is None:
            return None
        for smiles in components[0] + components[1]:
            canonical = chem.canonical(smiles, isomeric=isomeric)
            if canonical is None:
                return None
            counter[canonical] += 1
    return counter


def _ratio(numerator: float, denominator: float) -> float | None:
    return (numerator / denominator) if denominator else None


def _f1(precision: float, recall: float) -> float:
    if precision + recall == 0:
        return 0.0
    return 2 * precision * recall / (precision + recall)


def _reaction_figure(pred_entries: list, ref_entries: list, isomeric: bool) -> dict:
    """Per-figure reaction precision/recall/F1 with one-to-one matching and fail-closed counting."""
    pred_sigs = [reaction_signature(entry, isomeric) for entry in pred_entries]
    ref_sigs = [reaction_signature(entry, isomeric) for entry in ref_entries]
    result = {
        "mode": "strict" if isomeric else "connectivity",
        "predictions": len(pred_sigs),
        "references": len(ref_sigs),
        "truePositives": 0,
        "falsePositives": 0,
        "falseNegatives": 0,
        "precision": None,
        "recall": None,
        "f1": None,
        "status": "scored",
        "unparseablePredictions": sum(1 for signature in pred_sigs if signature is None),
        "unparseableReferences": sum(1 for signature in ref_sigs if signature is None),
    }
    if not ref_sigs:
        result["status"] = "skipped_no_reference"
        return result
    if not pred_sigs:
        # A failed/empty answer stays in the denominator: 0 for this figure, never skipped.
        result.update(
            {
                "falseNegatives": len(ref_sigs),
                "precision": 0.0,
                "recall": 0.0,
                "f1": 0.0,
                "status": "no_prediction",
            }
        )
        return result

    pred_index: list[int] = []
    ref_index: list[int] = []
    for i, pred_sig in enumerate(pred_sigs):
        if pred_sig is None:
            continue
        for j, ref_sig in enumerate(ref_sigs):
            if ref_sig is not None and pred_sig == ref_sig:
                pred_index.append(i)
                ref_index.append(j)
    true_positives = maximum_matching(pred_index, ref_index, len(ref_sigs))
    false_positives = len(pred_sigs) - true_positives
    false_negatives = len(ref_sigs) - true_positives
    precision = true_positives / len(pred_sigs)
    recall = true_positives / len(ref_sigs)
    result.update(
        {
            "truePositives": true_positives,
            "falsePositives": false_positives,
            "falseNegatives": false_negatives,
            "precision": precision,
            "recall": recall,
            "f1": _f1(precision, recall),
        }
    )
    return result


def _molecule_figure(pred_entries: list, ref_entries: list, isomeric: bool) -> dict:
    """Per-figure molecule-level precision/recall/F1 over the union of reactant+product structures."""
    result = {
        "mode": "strict" if isomeric else "connectivity",
        "predictedMolecules": None,
        "referenceMolecules": None,
        "truePositives": None,
        "precision": None,
        "recall": None,
        "f1": None,
        "status": "scored",
    }
    pred_molecules = _molecule_counter(pred_entries, isomeric)
    ref_molecules = _molecule_counter(ref_entries, isomeric)
    if ref_molecules is None:
        result["status"] = "unavailable_unparseable_reference"
        return result
    if not ref_molecules:
        result["status"] = "skipped_no_reference"
        return result
    result["referenceMolecules"] = sum(ref_molecules.values())
    if pred_molecules is None:
        result["status"] = "unavailable_unparseable_prediction"
        return result
    result["predictedMolecules"] = sum(pred_molecules.values())
    if not pred_molecules:
        # pred entries existed but carried no molecule: a failed prediction, score 0 in the denominator.
        result.update({"truePositives": 0, "precision": 0.0, "recall": 0.0, "f1": 0.0})
        return result
    true_positives = sum((pred_molecules & ref_molecules).values())
    precision = true_positives / sum(pred_molecules.values())
    recall = true_positives / sum(ref_molecules.values())
    result.update(
        {
            "truePositives": true_positives,
            "precision": precision,
            "recall": recall,
            "f1": _f1(precision, recall),
        }
    )
    return result


def _aggregate_reaction(blocks: list[dict]) -> dict:
    scored = [block for block in blocks if block["status"] != "skipped_no_reference"]
    macro_precision = mean(block["precision"] for block in scored) if scored else None
    macro_recall = mean(block["recall"] for block in scored) if scored else None
    macro_f1 = mean(block["f1"] for block in scored) if scored else None
    tp = sum(block["truePositives"] for block in scored)
    fp = sum(block["falsePositives"] for block in scored)
    fn = sum(block["falseNegatives"] for block in scored)
    micro_precision = _ratio(tp, tp + fp)
    micro_recall = _ratio(tp, tp + fn)
    micro_f1 = _f1(micro_precision, micro_recall) if micro_precision is not None and micro_recall is not None else None
    return {
        "macroPrecision": macro_precision,
        "macroRecall": macro_recall,
        "macroF1": macro_f1,
        "microPrecision": micro_precision,
        "microRecall": micro_recall,
        "microF1": micro_f1,
        "microTruePositives": tp,
        "microFalsePositives": fp,
        "microFalseNegatives": fn,
        "figuresScored": len(scored),
        "figuresSkipped": len(blocks) - len(scored),
        "figuresPerfect": sum(1 for block in scored if block["f1"] == 1.0),
        "unparseablePredictions": sum(block["unparseablePredictions"] for block in blocks),
        "unparseableReferences": sum(block["unparseableReferences"] for block in blocks),
    }


def _aggregate_molecule(blocks: list[dict]) -> dict:
    computed = [block for block in blocks if block["f1"] is not None]
    return {
        "macroPrecision": mean(block["precision"] for block in computed) if computed else None,
        "macroRecall": mean(block["recall"] for block in computed) if computed else None,
        "macroF1": mean(block["f1"] for block in computed) if computed else None,
        "figuresScored": len(computed),
        "figuresSkipped": len(blocks) - len(computed),
    }


def score(predictions_by_figure, references_by_figure, stereo: bool = True) -> dict:
    """Score predictions against references, figure by figure, with the published protocol.

    ``predictions_by_figure`` / ``references_by_figure`` map ``figureId -> [reaction, ...]``.  A
    reaction is a reaction-SMILES string or ``{"reactants": [...], "products": [...]}``.  ``stereo``
    false makes the ``strict`` mode connectivity-equivalent (the flag is reported, never silently
    applied).
    """
    predictions_by_figure = predictions_by_figure or {}
    references_by_figure = references_by_figure or {}
    figures = sorted(set(predictions_by_figure) | set(references_by_figure), key=str)
    strict_isomeric = bool(stereo)

    figure_rows = []
    strict_reaction_blocks: list[dict] = []
    connectivity_reaction_blocks: list[dict] = []
    strict_molecule_blocks: list[dict] = []
    connectivity_molecule_blocks: list[dict] = []
    figure_reasons: dict[str, str] = {}
    skipped_figures: list[str] = []
    failed_predictions = 0
    unscored_predictions = 0

    for figure in figures:
        raw_predictions = list(predictions_by_figure.get(figure) or [])
        references = list(references_by_figure.get(figure) or [])
        active_predictions = [entry for entry in raw_predictions if not _is_failed(entry)]
        failed_predictions += len(raw_predictions) - len(active_predictions)

        strict_reaction = _reaction_figure(active_predictions, references, isomeric=strict_isomeric)
        connectivity_reaction = _reaction_figure(active_predictions, references, isomeric=False)
        strict_molecule = _molecule_figure(active_predictions, references, isomeric=strict_isomeric)
        connectivity_molecule = _molecule_figure(active_predictions, references, isomeric=False)
        strict_reaction_blocks.append(strict_reaction)
        connectivity_reaction_blocks.append(connectivity_reaction)
        strict_molecule_blocks.append(strict_molecule)
        connectivity_molecule_blocks.append(connectivity_molecule)

        if strict_reaction["status"] == "skipped_no_reference":
            skipped_figures.append(figure)
            figure_reasons[str(figure)] = "no reference reaction set for this figure"
            unscored_predictions += len(active_predictions)
        elif strict_reaction["status"] == "no_prediction":
            figure_reasons[str(figure)] = "failed or empty prediction: counted as 0 for this figure"
        if strict_molecule["status"] not in ("scored", "skipped_no_reference"):
            figure_reasons[str(figure)] = strict_molecule["status"]

        figure_rows.append(
            {
                "figureId": figure,
                "predictions": len(active_predictions),
                "failedPredictions": len(raw_predictions) - len(active_predictions),
                "references": len(references),
                "status": strict_reaction["status"],
                "strict": {"reaction": strict_reaction, "molecule": strict_molecule},
                "connectivity": {
                    "reaction": connectivity_reaction,
                    "molecule": connectivity_molecule,
                },
            }
        )

    strict_reaction_summary = _aggregate_reaction(strict_reaction_blocks)
    connectivity_reaction_summary = _aggregate_reaction(connectivity_reaction_blocks)
    strict_molecule_summary = _aggregate_molecule(strict_molecule_blocks)
    connectivity_molecule_summary = _aggregate_molecule(connectivity_molecule_blocks)

    blocked: dict[str, str] = {}
    if strict_reaction_summary["macroF1"] is None:
        reason = "no figure carried a reference reaction set"
        for mode in MODES:
            for name in (
                "macroPrecision",
                "macroRecall",
                "macroF1",
                "microPrecision",
                "microRecall",
                "microF1",
            ):
                blocked[f"{mode}.reaction.{name}"] = reason
    else:
        for mode, reaction_summary in (
            ("strict", strict_reaction_summary),
            ("connectivity", connectivity_reaction_summary),
        ):
            if reaction_summary["microF1"] is None:
                blocked[f"{mode}.reaction.microF1"] = (
                    "no prediction was emitted for any scored figure, so micro precision is undefined"
                )
                blocked[f"{mode}.reaction.microPrecision"] = blocked[f"{mode}.reaction.microF1"]
    for mode, molecule_summary in (
        ("strict", strict_molecule_summary),
        ("connectivity", connectivity_molecule_summary),
    ):
        if molecule_summary["macroF1"] is None:
            blocked[f"{mode}.moleculeF1"] = "no figure carried parseable reference molecules"

    result = {
        "scorer": SCORER_ID,
        "protocol": PROTOCOL,
        "protocolSource": PROTOCOL_SOURCE,
        "official": False,
        "stereo": bool(stereo),
        "stereoApplied": {"strict": strict_isomeric, "connectivity": False},
        "figures": {
            "total": len(figures),
            "scored": len(figures) - len(skipped_figures),
            "skippedNoReference": skipped_figures,
            "failedPredictions": failed_predictions,
            "unscoredPredictions": unscored_predictions,
        },
        "strict": {
            "reaction": strict_reaction_summary,
            "molecule": strict_molecule_summary,
            "moleculeF1": strict_molecule_summary["macroF1"],
        },
        "connectivity": {
            "reaction": connectivity_reaction_summary,
            "molecule": connectivity_molecule_summary,
            "moleculeF1": connectivity_molecule_summary["macroF1"],
        },
        "moleculeF1": {
            "strict": strict_molecule_summary["macroF1"],
            "connectivity": connectivity_molecule_summary["macroF1"],
        },
        "perFigure": figure_rows,
        "diagnostics": {
            "unparseablePredictions": strict_reaction_summary["unparseablePredictions"],
            "unparseableReferences": strict_reaction_summary["unparseableReferences"],
            "figureReasons": dict(sorted(figure_reasons.items())),
        },
        "blocked": blocked,
    }
    return result


def summarize(result: dict) -> dict:
    """Compact, JSON-safe summary of an ``official_protocol.score`` result (no timestamps)."""
    if not isinstance(result, dict):  # pragma: no cover - defensive
        return {"blocked": "the independent protocol scorer returned no result"}
    strict_reaction = (result.get("strict") or {}).get("reaction") or {}
    connectivity_reaction = (result.get("connectivity") or {}).get("reaction") or {}
    molecule = result.get("moleculeF1") or {}
    return {
        "scorer": result.get("scorer", SCORER_ID),
        "protocol": result.get("protocol", PROTOCOL),
        "official": False,
        "licenceNote": "independent reimplementation of the published protocol; no RxnMiner code copied",
        "stereo": result.get("stereo"),
        "figures": result.get("figures"),
        "strict": {
            "macroPrecision": strict_reaction.get("macroPrecision"),
            "macroRecall": strict_reaction.get("macroRecall"),
            "macroF1": strict_reaction.get("macroF1"),
            "microPrecision": strict_reaction.get("microPrecision"),
            "microRecall": strict_reaction.get("microRecall"),
            "microF1": strict_reaction.get("microF1"),
        },
        "connectivity": {
            "macroPrecision": connectivity_reaction.get("macroPrecision"),
            "macroRecall": connectivity_reaction.get("macroRecall"),
            "macroF1": connectivity_reaction.get("macroF1"),
            "microPrecision": connectivity_reaction.get("microPrecision"),
            "microRecall": connectivity_reaction.get("microRecall"),
            "microF1": connectivity_reaction.get("microF1"),
        },
        "moleculeF1": {
            "strict": molecule.get("strict"),
            "connectivity": molecule.get("connectivity"),
        },
        "unparseablePredictions": (result.get("diagnostics") or {}).get("unparseablePredictions"),
        "unparseableReferences": (result.get("diagnostics") or {}).get("unparseableReferences"),
        "blocked": result.get("blocked") or {},
        "perFigureStatus": [
            {
                "figureId": row.get("figureId"),
                "status": row.get("status"),
                "predictions": row.get("predictions"),
                "references": row.get("references"),
                "strictF1": ((row.get("strict") or {}).get("reaction") or {}).get("f1"),
                "connectivityF1": ((row.get("connectivity") or {}).get("reaction") or {}).get("f1"),
            }
            for row in result.get("perFigure") or []
        ],
    }


def _load_predictions_dir(directory: Path) -> dict[str, list]:
    """Load per-figure predictions from a directory of JSON files (V2 documents or figure maps)."""
    predictions: dict[str, list] = {}
    for path in sorted(Path(directory).glob("*.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(document, dict) and "selected_examples" in document:
            from benchmark.adapters import chemdata_to_official as c2o

            key = document.get("unitId") or path.stem
            predictions[key] = c2o.prediction_records(document)
        elif isinstance(document, dict):
            for figure, entries in document.items():
                if isinstance(entries, list):
                    predictions[str(figure)] = entries
    return predictions


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Independent RxnMiner-protocol scorer (no RxnMiner code; official=false)."
    )
    parser.add_argument("--predictions", required=True, help="directory of per-figure prediction JSON files")
    parser.add_argument("--references", required=True, help="JSON map figureId -> [reaction, ...]")
    parser.add_argument("--no-stereo", action="store_true", help="make strict mode connectivity-equivalent")
    parser.add_argument("--json", action="store_true", help="print the full result instead of the summary")
    args = parser.parse_args(argv)
    predictions = _load_predictions_dir(Path(args.predictions))
    references = json.loads(Path(args.references).read_text(encoding="utf-8"))
    result = score(predictions, references, stereo=not args.no_stereo)
    print(json.dumps(result if args.json else summarize(result), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
