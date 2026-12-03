"""Adapter round-trips: ReviewPackage -> declared official prediction format -> back, and gold flattening."""

from __future__ import annotations

import json

import pytest

from benchmark import adapters, validate
from benchmark.adapters import chemdata_to_official as c2o
from benchmark.adapters import reviewpackage_to_gold as r2g
from benchmark.common import REPO_ROOT
from tests.regression.corpus import needs_corpus

RECORDED = REPO_ROOT / "benchmark" / "fixtures" / "recorded"
P05_PACKAGE = REPO_ROOT / "benchmark" / "fixtures" / "nitrone-3plus2" / "paper-p05.review-package.json"
GOLD = REPO_ROOT / "benchmark" / "fixtures" / "nitrone-3plus2" / "gold-seed.json"


@pytest.fixture(scope="module")
def clean_package():
    return json.loads((RECORDED / "clean" / "raw" / "task_nitrone-3plus2-p05.json").read_text(encoding="utf-8"))["reviewPackage"]


@pytest.fixture(scope="module")
def gold():
    return json.loads(GOLD.read_text(encoding="utf-8"))


@needs_corpus
def test_adapter_registry_conforms_to_the_prediction_adapter_protocol(clean_package):
    assert len(adapters.ADAPTERS) == 2
    for adapter in adapters.ADAPTERS:
        assert isinstance(adapter, adapters.PredictionAdapter)
        assert adapter.name and adapter.output_kind
    official = adapters.get_adapter("chemdata_to_official")
    assert official.output_kind == c2o.OFFICIAL_FORMAT
    assert official.convert(clean_package) == c2o.to_official(clean_package)
    records = adapters.get_adapter("reviewpackage_to_gold").convert(clean_package)
    assert records == r2g.reviewpackage_to_gold_records(clean_package)
    with pytest.raises(KeyError):
        adapters.get_adapter("nope")


@needs_corpus
def test_fixture_packages_are_contract_valid():
    for path in sorted((RECORDED / "clean" / "raw").glob("*.json")):
        package = json.loads(path.read_text(encoding="utf-8"))["reviewPackage"]
        assert validate.validate_review_package(package) == []


@needs_corpus
def test_official_projection_round_trip(clean_package):
    official = c2o.to_official(clean_package)
    # V0.1.1 Wave 2: the adapter now emits the verified RxnMiner V2 unified format, not the old
    # declared-format guess (rxnminer-declared-1).  Same strength: the format identity, the per-paper
    # unit and the structure coverage are all still asserted.
    assert official["format"] == c2o.OFFICIAL_FORMAT == "rxnminer-v2-unified"
    assert official["formatVersion"] == "2.0"
    assert "RxnMiner SCHEMA.md (V2)" in official["verifiedAgainst"]
    assert official["unitId"] == "p05:paper"
    assert official["structureCoverage"]["reactions"] == len(clean_package["experiments"]) == 14
    assert official["structureCoverage"]["withReactionSmiles"] == 14
    assert len(official["selected_examples"]) == 14
    back = c2o.from_official(official)
    assert back["unitId"] == official["unitId"]
    assert [r["entryLabel"] for r in back["reactions"]] == [str(n) for n in range(10, 24)]
    assert c2o.predicted_reaction_smiles(official) == [r["reactionSmiles"] for r in back["reactions"]]
    # the projection is a projection: converting twice is idempotent
    assert c2o.to_official(clean_package) == official


@needs_corpus
def test_official_projection_preserves_stereo_and_never_invents_atom_maps(clean_package):
    official = c2o.to_official(clean_package)
    reactions = [r for r in official["reactions"] if r["parseable"]]
    assert reactions
    assert all(r["atomMapped"] is False for r in reactions)  # source SMILES carry no atom maps
    assert any(r["stereoPreserved"] for r in reactions)  # nitrone products are stereochemically defined
    # the stereo-bearing product SMILES still parses with its stereo intact
    assert all(r["invalidReason"] is None for r in reactions)


def test_package_without_structures_is_honest_about_missing_reactions():
    package = json.loads(P05_PACKAGE.read_text(encoding="utf-8"))
    # paper-p05.review-package.json carries no product SMILES and no template reactants
    official = c2o.to_official(package)
    assert official["structureCoverage"]["reactions"] == 6
    assert official["structureCoverage"]["withReactionSmiles"] == 0
    assert official["structureCoverage"]["unparseable"] == 0
    assert c2o.predicted_reaction_smiles(official) == []
    assert all(r["reactionSmiles"] is None for r in official["reactions"])


def test_public_demo_field_records_cover_every_published_experiment():
    package = json.loads(P05_PACKAGE.read_text(encoding="utf-8"))
    records = r2g.reviewpackage_to_gold_records(package)
    assert len(records) == 6
    assert [r["entry"] for r in records] == [str(n) for n in range(10, 16)]
    assert all(r["conditions"]["temperature"] for r in records)
    assert all(r["evidence"]["conditionEvidence"]["resolvableRefs"] == 1 for r in records)


@needs_corpus
def test_reviewpackage_field_records_cover_every_experiment(clean_package):
    records = r2g.reviewpackage_to_gold_records(clean_package)
    assert len(records) == 14
    assert [r["entry"] for r in records] == [str(n) for n in range(10, 24)]
    assert all(r["conditions"]["temperature"] for r in records)
    assert all(r["evidence"]["conditionEvidence"]["resolvableRefs"] == 1 for r in records)


@needs_corpus
def test_gold_seed_records_keep_every_product_row(gold):
    records = r2g.gold_seed_to_records(gold, "p02")
    # workbook entry 2 has two product rows, each with its own yield -> never collapse them
    assert len(records) == 1
    assert len(records[0]["yields"]) == 2
    assert {y["value"] for y in records[0]["yields"]} == {41, 28}


@needs_corpus
def test_gold_seed_reaction_smiles_are_pairwise_references(gold):
    refs = r2g.gold_seed_reaction_smiles(gold, "p05")
    assert len(refs) == 14
    assert all(">>" in ref and ref.count(">") == 2 for ref in refs)
    assert len(set(refs)) == 1  # the p05 screen shares one substrate/product scaffold


@needs_corpus
def test_normalisers_agree_on_a_round_trip(gold):
    """A clean package built from gold must flatten to the same fields the gold flattens to."""
    package = json.loads((RECORDED / "clean" / "raw" / "task_nitrone-3plus2-p04.json").read_text(encoding="utf-8"))["reviewPackage"]
    pred = r2g.reviewpackage_to_gold_records(package)
    ref = r2g.gold_seed_to_records(gold, "p04")
    assert [r["key"] for r in pred] == [r["key"] for r in ref]
    for left, right in zip(pred, ref):
        assert left["conditions"] == right["conditions"]
        assert [(y["value"], y["operator"]) for y in left["yields"]] == [(y["value"], y["operator"]) for y in right["yields"]]
