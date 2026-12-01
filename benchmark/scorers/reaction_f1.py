"""Reaction-level Macro-F1, re-implemented from RxnMiner's published protocol.

**No RxnMiner code was copied.** RxnMiner is unlicensed (no LICENSE file, ``/license`` 404,
``docs/LICENSING.md`` grants no code licence), so only the *protocol* from the paper is used:

* one score per item (a reaction figure in the real benchmark; here a paper, see limitations),
* strict reaction matching with stereochemistry (isomeric canonical SMILES),
* one-to-one prediction <-> reference matching -- a prediction may match at most one reference,
  so duplicate predictions do **not** inflate recall and prediction lists are never de-duplicated by
  product (the whole reaction is compared: reactants *and* products),
* a failure counts as 0 for that item (an item with a reference set and no valid prediction scores 0),
* macro average over scored items.

The ``connectivity`` variant is ours (not an official metric): same matching with stereo removed.  It is
reported separately so a stereo-only error is visible instead of being hidden inside one number.

Fail-closed rules: an unparseable SMILES/reaction is never equal to anything; an item whose reference
set is empty is *skipped* (no gold == not scoreable, never counted as a perfect score).
"""

from __future__ import annotations

from .. import chem

MODES = ("strict", "connectivity")


def maximum_matching(pred_index: list[int], ref_index: list[int], ref_count: int) -> int:
    """Maximum bipartite matching size (Kuhn's algorithm); adjacency given as parallel edge lists."""
    adjacency: dict[int, list[int]] = {}
    for p, r in zip(pred_index, ref_index):
        adjacency.setdefault(p, []).append(r)

    match_ref: dict[int, int] = {}

    def _try(pred: int, seen: set[int]) -> bool:
        for ref in adjacency.get(pred, ()):  # deterministic: edge order is caller-defined
            if ref in seen:
                continue
            seen.add(ref)
            if ref not in match_ref or _try(match_ref[ref], seen):
                match_ref[ref] = pred
                return True
        return False

    matched = 0
    for pred in sorted(adjacency):
        if _try(pred, set()):
            matched += 1
    return matched


def _signatures(reactions: list[str], mode: str) -> list[tuple | None]:
    return [chem.reaction_signature(r, mode=mode) for r in reactions or []]


def score_item(predictions: list[str], references: list[str], mode: str = "strict") -> dict:
    """Score one item (one figure/paper).  ``references`` empty -> skipped."""
    pred_sigs = _signatures(predictions, mode)
    ref_sigs = _signatures(references, mode)
    result = {
        "mode": mode,
        "predictions": len(pred_sigs),
        "references": len(ref_sigs),
        "truePositives": 0,
        "falsePositives": 0,
        "falseNegatives": 0,
        "precision": None,
        "recall": None,
        "f1": None,
        "status": "scored",
        "unparseablePredictions": sum(1 for s in pred_sigs if s is None),
        "unparseableReferences": sum(1 for s in ref_sigs if s is None),
    }
    if not ref_sigs:
        result["status"] = "skipped_no_reference"
        return result
    if not pred_sigs:
        # Failure counts as 0 for that item.
        result.update({"falseNegatives": len(ref_sigs), "precision": 0.0, "recall": 0.0, "f1": 0.0, "status": "no_prediction"})
        return result

    pred_index, ref_index = [], []
    for i, pred_sig in enumerate(pred_sigs):
        if pred_sig is None:
            continue
        for j, ref_sig in enumerate(ref_sigs):
            if ref_sig is not None and pred_sig == ref_sig:
                pred_index.append(i)
                ref_index.append(j)
    tp = maximum_matching(pred_index, ref_index, len(ref_sigs))
    fp = len(pred_sigs) - tp
    fn = len(ref_sigs) - tp
    precision = tp / len(pred_sigs) if pred_sigs else 0.0
    recall = tp / len(ref_sigs) if ref_sigs else 0.0
    f1 = 0.0 if (precision + recall) == 0 else 2 * precision * recall / (precision + recall)
    result.update(
        {
            "truePositives": tp,
            "falsePositives": fp,
            "falseNegatives": fn,
            "precision": precision,
            "recall": recall,
            "f1": f1,
        }
    )
    return result


def _macro(values: list[float]) -> float | None:
    return (sum(values) / len(values)) if values else None


def score(predictions: dict[str, list[str]], references: dict[str, list[str]], modes: tuple[str, ...] = MODES) -> dict:
    """Score a whole run.  ``predictions``/``references`` map itemId -> reaction SMILES list."""
    items = sorted(set(predictions) | set(references))
    output: dict = {"items": items, "diagnostics": {}}
    for mode in modes:
        per_item = {item: score_item(predictions.get(item, []), references.get(item, []), mode=mode) for item in items}
        scored = [r for r in per_item.values() if r["status"] != "skipped_no_reference"]
        tp = sum(r["truePositives"] for r in scored)
        fp = sum(r["falsePositives"] for r in scored)
        fn = sum(r["falseNegatives"] for r in scored)
        micro_p = tp / (tp + fp) if (tp + fp) else None
        micro_r = tp / (tp + fn) if (tp + fn) else None
        micro_f1 = (2 * micro_p * micro_r / (micro_p + micro_r)) if micro_p is not None and micro_r and micro_p + micro_r else 0.0
        output[mode] = {
            "macroF1": _macro([r["f1"] for r in scored]),
            "macroPrecision": _macro([r["precision"] for r in scored]),
            "macroRecall": _macro([r["recall"] for r in scored]),
            "microPrecision": micro_p,
            "microRecall": micro_r,
            "microF1": micro_f1,
            "microTruePositives": tp,
            "microFalsePositives": fp,
            "microFalseNegatives": fn,
            "itemsScored": len(scored),
            "itemsSkipped": len(items) - len(scored),
            "perItem": per_item,
        }
        output["diagnostics"].update(
            {
                f"{mode}_unparseablePredictions": sum(r["unparseablePredictions"] for r in per_item.values()),
                f"{mode}_unparseableReferences": sum(r["unparseableReferences"] for r in per_item.values()),
            }
        )
    output["diagnostics"]["unscoredPredictions"] = sum(
        len(predictions.get(item, [])) for item in items if not references.get(item)
    )
    return output


def summary_rows(result: dict) -> list[dict]:
    """Flat rows for reports: one row per mode."""
    rows = []
    for mode in MODES:
        block = result.get(mode)
        if not block:
            continue
        rows.append(
            {
                "metric": "Strict Reaction F1" if mode == "strict" else "Connectivity F1",
                "mode": mode,
                "value": block["macroF1"],
                "microF1": block["microF1"],
                "itemsScored": block["itemsScored"],
                "itemsSkipped": block["itemsSkipped"],
            }
        )
    return rows
