"""Tests for rgroup.py: dummy detection, expansion, retrosynthesis honesty."""

from __future__ import annotations

import pytest

import rgroup
from _common import ChemDataError

# 3,5-diphenyl-2-methylisoxazolidine: the [3+2] product of a nitrone and styrene.
ISOXAZOLIDINE = "CN1OC(c2ccccc2)CC1c1ccccc1"
ISOXAZOLIDINE_CORE = "CN1OCCC1"
STYRENE = "C=Cc1ccccc1"


def test_detect_dummies_labels_and_warnings() -> None:
    data = rgroup.detect_dummies("[*:1]C(=O)O[*:2]")
    assert data["dummyCount"] == 2
    assert [entry["label"] for entry in data["dummies"]] == ["R1", "R2"]
    assert data["labels"] == ["R1", "R2"]
    assert all(entry["neighborCount"] == 1 for entry in data["dummies"])

    isotope = rgroup.detect_dummies("[1*]C")
    assert isotope["dummies"][0]["label"] == "R1"
    assert isotope["dummies"][0]["mapNumber"] is None
    assert isotope["dummies"][0]["isotope"] == 1

    none = rgroup.detect_dummies("CCO")
    assert none["dummyCount"] == 0 and none["dummies"] == []


def test_expand_product_and_reaction_and_missing_group() -> None:
    product = rgroup.expand("[*:1]C(=O)N[*:2]", {"R1": "CC", "R2": "OCC"})
    assert product["mode"] == "product"
    assert product["valid"] is True
    assert product["productSmiles"] == "CCONC(=O)CC"
    assert product["products"][0]["dummiesReplaced"] == 2
    assert product["products"][0]["valid"] is True

    reaction = rgroup.expand(
        "[*:1]C(=O)O[*:2]>>[*:1]C(=O)N[*:2]", {"R1": "CC", "R2": "OCC"}
    )
    assert reaction["mode"] == "reaction"
    assert reaction["valid"] is True
    assert reaction["reactionSmiles"] is not None
    assert reaction["reactionSmiles"].count(">") == 2
    assert all(item["valid"] for item in reaction["products"])

    with pytest.raises(ChemDataError) as missing:
        rgroup.expand("[*:1]C(=O)O[*:2]", {"R1": "CC"})
    assert missing.value.code == "cannot_map"
    assert "R2" in missing.value.message


def test_reverse_assemble_ester_and_amide() -> None:
    ester = rgroup.reverse_assemble("CCOC(C)=O", "CC(=O)O", "CCO")
    assert ester["resolved"] is True
    top = ester["candidates"][0]
    assert top["rank"] == 1
    assert top["confidence"] >= 0.85
    assert set(top["reactants"]) == {"CC(=O)O", "CCO"}
    assert top["reagentMatch"] == "exact"
    assert top["coreRetained"] is True
    assert "reagent-match" in top["method"]
    assert "hydrolysis-capping" in top["method"]

    amide = rgroup.reverse_assemble("CCNC(C)=O", "CC=O", "CCN")
    assert amide["resolved"] is True
    best = amide["candidates"][0]
    assert set(best["reactants"]) == {"CC(=O)O", "CCN"}
    assert best["confidence"] >= 0.85

    with pytest.raises(ChemDataError) as error:
        rgroup.reverse_assemble("CCOC(C)=O", "c1ccccc1", "CCO")
    assert error.value.code == "cannot_map"
    assert "not a substructure" in error.value.message


def test_3plus2_nitrone_styrene_is_reported_as_unresolved() -> None:
    """Ring-forming [3+2] retrosynthesis must fail honestly, never guess."""
    data = rgroup.reverse_assemble(ISOXAZOLIDINE, ISOXAZOLIDINE_CORE, STYRENE)
    assert data["resolved"] is False
    assert data["candidates"] == []
    assert data["candidateCount"] == 0
    assert "no_acyclic_disconnection_reproduces_reagent" in data["warnings"]
    assert any("ring_forming" in warning for warning in data["warnings"])
    assert any("[3+2]" in limitation for limitation in data["limitations"])

    # Without a reagent we still must not claim a confident answer.
    weak = rgroup.reverse_assemble(ISOXAZOLIDINE, ISOXAZOLIDINE_CORE)
    assert weak["candidates"], "acyclic substituent disconnections are still listed"
    assert max(candidate["confidence"] for candidate in weak["candidates"]) <= 0.4
    assert "no_reagent_supplied" in weak["warnings"]


def test_reverse_rgroup_assignments_and_failure() -> None:
    data = rgroup.reverse_rgroup("CC(=O)NCC", "[*:1]C(=O)N[*:2]")
    assert data["matchCount"] == 1
    assert data["ambiguous"] is False
    by_label = {entry["label"]: entry for entry in data["rgroups"]}
    assert by_label["R1"]["isHydrogen"] is False
    assert by_label["R1"]["groupSmiles"] == "C"
    assert by_label["R2"]["groupSmiles"] == "CC"
    assert by_label["R2"]["substituentSmiles"].startswith("*")

    aromatic = rgroup.reverse_rgroup("Cc1ccc(C(=O)O)cc1", "[*:1]c1ccc([*:2])cc1")
    labels = {entry["label"]: entry["groupSmiles"] for entry in aromatic["rgroups"]}
    assert labels["R1"] == "C"
    assert labels["R2"] == "C(=O)O"

    with pytest.raises(ChemDataError) as error:
        rgroup.reverse_rgroup("CCCC", "[*:1]C(=O)N[*:2]")
    assert error.value.code == "cannot_map"
    assert "does not contain the template core" in error.value.message
