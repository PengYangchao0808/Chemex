"""Independent RxnMiner/ChemRxn-Bench protocol scorer: hand-computed expectations.

Every expected number below is derived by hand in the comment above the assertion; if the scorer and
the comment disagree, the scorer is wrong.  No network, no corpus dependency, deterministic values.
"""

from __future__ import annotations

import pytest

from benchmark.scorers import official_protocol as op

SUB = "CC=O"
PROD_A = "CCO"
PROD_B = "CC(C)O"
PROD_C = "CCC"


def _rxn(product: str, substrate: str = SUB) -> dict:
    return {"reactants": [substrate], "products": [product]}


def _strict(result: dict) -> dict:
    return result["strict"]["reaction"]


def _connectivity(result: dict) -> dict:
    return result["connectivity"]["reaction"]


def test_identical_predictions_and_references_score_one():
    references = {"fig1": [_rxn(PROD_A), _rxn(PROD_B)]}
    result = op.score(references, references)
    assert _strict(result)["macroF1"] == 1.0
    assert _strict(result)["macroPrecision"] == 1.0
    assert _strict(result)["macroRecall"] == 1.0
    assert _strict(result)["microF1"] == 1.0
    assert _connectivity(result)["macroF1"] == 1.0
    assert result["moleculeF1"] == {"strict": 1.0, "connectivity": 1.0}
    assert result["official"] is False
    assert result["figures"]["scored"] == 1


def test_stereo_swap_is_strict_zero_but_connectivity_one():
    references = {"fig1": [{"reactants": [SUB], "products": ["C[C@H](O)CC"]}]}
    predictions = {"fig1": [{"reactants": [SUB], "products": ["C[C@@H](O)CC"]}]}
    result = op.score(predictions, references)
    assert _strict(result)["macroF1"] == 0.0
    assert _connectivity(result)["macroF1"] == 1.0
    assert result["stereoApplied"] == {"strict": True, "connectivity": False}


def test_stereo_false_makes_strict_connectivity_equivalent():
    references = {"fig1": [{"reactants": [SUB], "products": ["C[C@H](O)CC"]}]}
    predictions = {"fig1": [{"reactants": [SUB], "products": ["C[C@@H](O)CC"]}]}
    result = op.score(predictions, references, stereo=False)
    assert _strict(result)["macroF1"] == 1.0
    assert _strict(result)["macroF1"] == _connectivity(result)["macroF1"]
    assert result["stereo"] is False


def test_dropped_one_of_two_reactions_keeps_precision_one_and_halves_recall():
    # preds = [A], refs = [A, B] -> tp=1, fp=0, fn=1 -> precision 1, recall 1/2, f1 = 2/3
    predictions = {"fig1": [_rxn(PROD_A)]}
    references = {"fig1": [_rxn(PROD_A), _rxn(PROD_B)]}
    result = op.score(predictions, references)
    assert _strict(result)["macroPrecision"] == 1.0
    assert _strict(result)["macroRecall"] == pytest.approx(0.5)
    assert _strict(result)["macroF1"] == pytest.approx(2 / 3)
    assert _strict(result)["microFalseNegatives"] == 1


def test_empty_prediction_scores_zero_and_stays_in_the_denominator():
    references = {"fig1": [_rxn(PROD_A), _rxn(PROD_B)]}
    result = op.score({"fig1": []}, references)
    assert _strict(result)["macroF1"] == 0.0
    assert _strict(result)["macroRecall"] == 0.0
    assert result["figures"]["scored"] == 1
    assert result["figures"]["skippedNoReference"] == []
    # and an empty figure is not dropped from the macro average: fig2 perfect -> macro = (1 + 0) / 2
    mixed = op.score(
        {"fig1": [], "fig2": [_rxn(PROD_A)]},
        {"fig1": [_rxn(PROD_A)], "fig2": [_rxn(PROD_A)]},
    )
    assert _strict(mixed)["macroF1"] == pytest.approx(0.5)
    assert _strict(mixed)["figuresScored"] == 2


def test_unparseable_smiles_is_counted_and_never_matches():
    references = {"fig1": [_rxn(PROD_A)]}
    predictions = {"fig1": [{"reactants": [SUB], "products": ["not-a-smiles"]}]}
    result = op.score(predictions, references)
    assert _strict(result)["macroF1"] == 0.0
    assert result["diagnostics"]["unparseablePredictions"] == 1
    assert result["diagnostics"]["unparseableReferences"] == 0
    assert _strict(result)["unparseablePredictions"] == 1
    # an unparseable reference is counted too and can never be matched
    bad_ref = op.score({"fig1": [_rxn(PROD_A)]}, {"fig1": ["not-a-smiles>>CCO"]})
    assert bad_ref["diagnostics"]["unparseableReferences"] == 1
    assert _strict(bad_ref)["macroF1"] == 0.0


def test_one_to_one_matching_never_dedupes_by_product():
    # preds = [A, A], refs = [A] -> at most one prediction may match the single reference
    # tp=1, fp=1, fn=0 -> precision 1/2, recall 1/1, f1 = 2/3
    result = op.score({"fig1": [_rxn(PROD_A), _rxn(PROD_A)]}, {"fig1": [_rxn(PROD_A)]})
    assert _strict(result)["microTruePositives"] == 1
    assert _strict(result)["microFalsePositives"] == 1
    assert _strict(result)["macroPrecision"] == pytest.approx(0.5)
    assert _strict(result)["macroRecall"] == pytest.approx(1.0)
    assert _strict(result)["macroF1"] == pytest.approx(2 / 3)


def test_reactant_and_product_sets_are_order_independent():
    left = {"reactants": ["O", "CC=O"], "products": ["CCO"]}
    right = {"reactants": ["CC=O.O"], "products": ["OCC"]}
    result = op.score({"fig1": [left]}, {"fig1": [right]})
    assert _strict(result)["macroF1"] == 1.0


def test_reaction_smiles_string_and_dict_inputs_are_equivalent():
    references = {"fig1": [f"{SUB}>>{PROD_A}"]}
    result = op.score({"fig1": [{"reactants": [SUB], "products": [PROD_A]}]}, references)
    assert _strict(result)["macroF1"] == 1.0
    # a dict may carry a reactionSmiles string too
    result = op.score({"fig1": [{"reactionSmiles": f"{SUB}>>{PROD_A}"}]}, references)
    assert _strict(result)["macroF1"] == 1.0


def test_failed_prediction_is_counted_as_zero_not_skipped():
    references = {"fig1": [_rxn(PROD_A)]}
    failed = {
        "fig1": [{"reactants": [SUB], "products": [PROD_A], "_outcome": {"is_failed": True}}]
    }
    result = op.score(failed, references)
    assert _strict(result)["macroF1"] == 0.0
    assert result["figures"]["failedPredictions"] == 1
    assert result["figures"]["scored"] == 1


def test_figure_without_reference_is_skipped_with_a_reason_never_scored_one():
    result = op.score(
        {"fig1": [_rxn(PROD_A)], "fig2": [_rxn(PROD_A)]},
        {"fig1": [_rxn(PROD_A)]},
    )
    assert result["figures"]["skippedNoReference"] == ["fig2"]
    assert result["figures"]["scored"] == 1
    assert result["diagnostics"]["figureReasons"]["fig2"] == "no reference reaction set for this figure"
    assert _strict(result)["macroF1"] == 1.0


def test_molecule_f1_counts_individual_structures():
    # fig1: one reaction, reactants/substrate shared. refs = {SUB, A}; preds = {SUB, A} -> 1.0
    result = op.score({"fig1": [_rxn(PROD_A)]}, {"fig1": [_rxn(PROD_A)]})
    assert result["moleculeF1"]["strict"] == 1.0
    # wrong product: molecules are {SUB, B} vs {SUB, A} -> tp = 1 (SUB), precision = recall = 1/2,
    # F1 = 2 * 0.5 * 0.5 / 1 = 0.5
    wrong = op.score({"fig1": [_rxn(PROD_B)]}, {"fig1": [_rxn(PROD_A)]})
    assert wrong["moleculeF1"]["strict"] == pytest.approx(0.5)


def test_nothing_computable_returns_none_with_a_reason_map():
    result = op.score({}, {})
    assert result["figures"]["total"] == 0
    assert _strict(result)["macroF1"] is None
    assert "strict.reaction.macroF1" in result["blocked"]
    assert result["blocked"]["strict.reaction.macroF1"]
    assert result["moleculeF1"]["strict"] is None
    assert "strict.moleculeF1" in result["blocked"]


def test_summarize_is_json_safe_and_keeps_the_independent_label():
    result = op.score({"fig1": [_rxn(PROD_A)]}, {"fig1": [_rxn(PROD_A)]})
    summary = op.summarize(result)
    assert summary["scorer"] == "independent-reimplementation-of-rxnminer-protocol"
    assert summary["official"] is False
    assert "no RxnMiner code" in summary["licenceNote"]
    assert summary["strict"]["macroF1"] == 1.0
    assert summary["moleculeF1"] == {"strict": 1.0, "connectivity": 1.0}
    assert summary["perFigureStatus"][0]["figureId"] == "fig1"
    # the summary must round-trip through JSON (it lands in scores.json / scores-official.json)
    import json

    assert json.loads(json.dumps(summary))["strict"]["macroF1"] == 1.0
