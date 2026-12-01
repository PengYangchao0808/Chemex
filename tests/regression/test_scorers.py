"""Scorer maths: hand-computed cases for the reaction/first-matching metric.

Every expected number here is derived by hand in the comment above the assertion; if the scorer and
the comment disagree, the scorer is wrong.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from benchmark.adapters import chemdata_to_official as c2o
from benchmark.adapters import reviewpackage_to_gold as r2g
from benchmark.common import REPO_ROOT
from benchmark.scorers import fields, reaction_f1
from tests.regression.corpus import needs_corpus

RECORDED = REPO_ROOT / "benchmark" / "fixtures" / "recorded"
GOLD = REPO_ROOT / "benchmark" / "fixtures" / "nitrone-3plus2" / "gold-seed.json"

SUB = "CC=O"
PROD_A = "CCO"
PROD_B = "CC(C)O"
PROD_C = "CCC"


def _rxn(product: str, substrate: str = SUB) -> str:
    return f"{substrate}>>{product}"


def test_perfect_match_scores_one():
    result = reaction_f1.score_item([_rxn(PROD_A)], [_rxn(PROD_A)])
    assert (result["precision"], result["recall"], result["f1"]) == (1.0, 1.0, 1.0)


def test_one_to_one_matching_never_dedupes_or_double_counts():
    # preds = [A, A], refs = [A]  -> at most one prediction may match the single reference
    # tp=1, fp=1, fn=0 -> precision 1/2, recall 1/1, f1 = 2*(.5*1)/(1.5) = 2/3
    result = reaction_f1.score_item([_rxn(PROD_A), _rxn(PROD_A)], [_rxn(PROD_A)])
    assert result["truePositives"] == 1
    assert result["falsePositives"] == 1
    assert result["precision"] == pytest.approx(0.5)
    assert result["recall"] == pytest.approx(1.0)
    assert result["f1"] == pytest.approx(2 / 3)


def test_missing_prediction_counts_as_zero_for_the_item():
    result = reaction_f1.score_item([], [_rxn(PROD_A), _rxn(PROD_B)])
    assert result["f1"] == 0.0
    assert result["status"] == "no_prediction"
    assert result["falseNegatives"] == 2


def test_stereo_is_strict_but_connectivity_is_not():
    strict_ref = _rxn("C[C@H](O)CC")
    inverted = _rxn("C[C@@H](O)CC")
    strict = reaction_f1.score_item([inverted], [strict_ref], mode="strict")
    connectivity = reaction_f1.score_item([inverted], [strict_ref], mode="connectivity")
    assert strict["f1"] == 0.0
    assert connectivity["f1"] == 1.0


def test_unparseable_smiles_fails_closed():
    result = reaction_f1.score_item(["not-a-smiles>>CCO"], [_rxn(PROD_A)])
    assert result["f1"] == 0.0
    assert result["unparseablePredictions"] == 1


def test_empty_reference_item_is_skipped_not_scored():
    result = reaction_f1.score_item([_rxn(PROD_A)], [])
    assert result["status"] == "skipped_no_reference"
    assert result["f1"] is None


def test_macro_average_over_items():
    # item1 F1 = 1.0, item2: preds [A], refs [B] -> tp=0 -> F1 0.0 ; macro = 0.5
    result = reaction_f1.score(
        {"fig1": [_rxn(PROD_A)], "fig2": [_rxn(PROD_A)]},
        {"fig1": [_rxn(PROD_A)], "fig2": [_rxn(PROD_B)]},
    )
    assert result["strict"]["macroF1"] == pytest.approx(0.5)
    assert result["strict"]["itemsScored"] == 2


def test_reaction_components_are_order_independent():
    left = "CC=O.O>>CCO"
    right = "O.CC=O>>CCO"
    assert reaction_f1.score_item([left], [right])["f1"] == 1.0


def _records(variant: str):
    gold = json.loads(GOLD.read_text(encoding="utf-8"))
    pred_records, gold_records = [], []
    for path in sorted((RECORDED / variant / "raw").glob("*.json")):
        package = json.loads(path.read_text(encoding="utf-8"))["reviewPackage"]
        pred_records.extend(r2g.reviewpackage_to_gold_records(package))
        gold_records.extend(r2g.gold_seed_to_records(gold, package["paperId"]))
    return pred_records, gold_records


def test_scorer_registry_conforms_to_the_benchmark_scorer_protocol():
    from benchmark import scorers

    assert {scorer.name for scorer in scorers.SCORERS} == {"reaction_f1", "fields", "run_health"}
    for scorer in scorers.SCORERS:
        assert isinstance(scorer, scorers.BenchmarkScorer)
    result = scorers.get_scorer("reaction_f1").score({"a": [_rxn(PROD_A)]}, {"a": [_rxn(PROD_A)]})
    assert result["strict"]["macroF1"] == 1.0
    with pytest.raises(KeyError):
        scorers.get_scorer("nope")


@needs_corpus
def test_clean_synthetic_replay_scores_perfectly():
    pred, gold = _records("clean")
    field_scores = fields.score_records(pred, gold)
    assert field_scores["conditionAccuracy"]["value"] == pytest.approx(1.0)
    assert field_scores["yieldAccuracy"]["value"] == pytest.approx(1.0)
    assert field_scores["qualifierPreservedRate"]["value"] == pytest.approx(1.0)
    assert field_scores["evidenceAccuracy"]["value"] == pytest.approx(1.0)


@needs_corpus
def test_qualifier_loss_run_scores_strictly_lower_than_clean():
    clean_pred, gold = _records("clean")
    loss_pred, _ = _records("qualifier-loss")
    clean = fields.score_records(clean_pred, gold)
    loss = fields.score_records(loss_pred, gold)
    # exactly one of 21 gold yield observations changes: <10% reported as 10%
    assert loss["yieldAccuracy"]["value"] < clean["yieldAccuracy"]["value"]
    assert loss["qualifierPreservedRate"]["value"] < clean["qualifierPreservedRate"]["value"]
    assert loss["yieldAccuracy"]["matched"] == 20
    assert loss["yieldAccuracy"]["total"] == 21
    assert loss["conditionAccuracy"]["value"] == clean["conditionAccuracy"]["value"]
    failure_raws = [item["goldRaw"] for item in loss["qualifierPreservedRate"]["failures"]]
    assert "<10%" in failure_raws


@needs_corpus
def test_dropped_experiment_is_reported_as_a_missing_prediction():
    pred, gold = _records("dropped-experiment")
    scores = fields.score_records(pred, gold)
    assert scores["coverage"]["missingPredictions"] == ["p05:13"]


@needs_corpus
def test_missing_evidence_lowers_evidence_accuracy_only():
    clean_pred, gold = _records("clean")
    missing_pred, _ = _records("missing-evidence")
    clean = fields.score_records(clean_pred, gold)
    missing = fields.score_records(missing_pred, gold)
    assert missing["evidenceAccuracy"]["value"] < clean["evidenceAccuracy"]["value"]
    # p05 entry 20 reports 5 key fields (temperature, time, solvent, concentration, yield)
    assert missing["evidenceAccuracy"]["anchored"] == clean["evidenceAccuracy"]["anchored"] - 5
    assert missing["conditionAccuracy"]["value"] == clean["conditionAccuracy"]["value"]


@needs_corpus
def test_stereo_swap_lowers_strict_f1_but_not_connectivity():
    gold = json.loads(GOLD.read_text(encoding="utf-8"))

    def predict(variant: str):
        predictions, references = {}, {}
        for path in sorted((RECORDED / variant / "raw").glob("*.json")):
            package = json.loads(path.read_text(encoding="utf-8"))["reviewPackage"]
            official = c2o.to_official(package)
            predictions[package["paperId"]] = c2o.predicted_reaction_smiles(official)
            references[package["paperId"]] = r2g.gold_seed_reaction_smiles(gold, package["paperId"])
        return reaction_f1.score(predictions, references)

    clean = predict("clean")
    swapped = predict("stereo-swap")
    assert swapped["strict"]["macroF1"] < clean["strict"]["macroF1"]
    assert swapped["connectivity"]["macroF1"] == pytest.approx(clean["connectivity"]["macroF1"])


@needs_corpus
def test_recorded_fixtures_are_explicitly_synthetic():
    for variant in ("clean", "qualifier-loss", "stereo-swap", "dropped-experiment", "missing-evidence"):
        legend = json.loads((RECORDED / variant / "legend.json").read_text(encoding="utf-8"))
        assert legend["synthetic"] is True
        assert legend["notAModelResult"] is True
        for path in (RECORDED / variant / "raw").glob("*.json"):
            payload = json.loads(path.read_text(encoding="utf-8"))
            assert payload["runner"] == "synthetic-fixture"
