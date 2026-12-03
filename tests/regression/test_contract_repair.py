"""Regression: the deterministic contract projection repairs shape, never chemistry.

The projection exists because real runs lost 8/8 tasks to JSON-shape defects while the extracted
values were present. These tests pin both halves of that bargain: the projection makes every observed
shape defect valid, and it leaves every value, record and evidence entry in place.
"""

from __future__ import annotations

import copy
import json

from benchmark import validate
from benchmark.contract_repair import PROJECTION_VERSION, repair_and_validate, repair_package


def minimal_package(**overrides):
    package = {
        "schemaVersion": "0.1.0",
        "paperId": "chemu-0000",
        "runId": "chemu-0000-r1",
        "revision": 1,
        "templates": [],
        "experiments": [
            {
                "experimentId": "exp_194",
                "paperId": "chemu-0000",
                "entryLabel": "194",
                "conditions": {
                    "temperature": {"raw": "RT", "value": None, "operator": "=", "unit": None},
                    "time": {"raw": "16 h", "value": 16, "operator": "=", "unit": "h"},
                    "solvent": [{"name": "dioxane"}],
                },
                "status": "machine",
                "evidenceRefs": ["ev_194"],
                "flags": [],
                "revision": 1,
            }
        ],
        "outcomes": [
            {
                "outcomeId": "out_194",
                "experimentId": "exp_194",
                "role": "desired",
                "status": "machine",
                "product": {"name": "title compound"},
                "yield": {
                    "raw": "42%",
                    "measure": {"raw": "42%", "value": 42, "operator": "=", "unit": "%"},
                    "basis": "unknown",
                    "scope": "single_step",
                },
                "evidenceRefs": ["ev_194"],
            }
        ],
        "evidence": [
            {
                "evidenceId": "ev_194",
                "kind": "text",
                "anchor": {"sourcePath": "benchmark/fixtures/chemu/source/chemu-0000.txt", "entry": "194"},
                "quote": "gave 383 mg (42% of theory)",
            }
        ],
        "coverage": [{"sourceId": "chemu-0000", "kind": "main_text", "status": "processed"}],
        "flags": [],
        "provenance": {
            "modelId": "deepseek-v4.1-flash",
            "skillVersion": "0.1.1",
            "toolVersions": [],
            "generatedToolRefs": [],
            "createdAt": "2026-12-03T00:00:00Z",
        },
    }
    package.update(overrides)
    return package


def test_minimal_package_is_already_valid():
    package = minimal_package()
    assert validate.validate_review_package(package) == []
    repaired, actions = repair_package(package)
    assert actions == []
    assert repaired == package


def test_every_observed_shape_defect_is_repaired():
    """The five classes measured in B00-chemu-dev: id spelling, path sourceId, null operator,
    missing coverage kind, ids containing spaces."""
    broken = minimal_package()
    broken["evidence"][0]["id"] = broken["evidence"][0].pop("evidenceId")
    broken["coverage"][0]["sourceId"] = "benchmark/fixtures/chemu/source/chemu-0000.txt"
    broken["coverage"][0].pop("kind")
    broken["experiments"][0]["conditions"]["temperature"]["operator"] = None
    broken["experiments"][0]["experimentId"] = "exp_Example 194"
    broken["outcomes"][0]["experimentId"] = "exp_Example 194"
    assert validate.validate_review_package(broken), "the fixture must be invalid before projection"

    result = repair_and_validate(broken)
    assert result["rawValid"] is False
    assert result["repairedValid"] is True, result["repairedErrors"]
    actions = [action["action"] for action in result["actions"]]
    assert "rename_to_evidenceId" in actions
    assert "omit_null_operator" in actions
    assert "default_coverage_kind" in actions
    assert "sanitise_source_id" in actions

    repaired = result["package"]
    assert repaired["evidence"][0]["evidenceId"] == "ev_194"
    assert repaired["coverage"][0]["kind"] == "main_text"
    assert repaired["coverage"][0]["sourceId"] == "chemu-0000"
    assert "operator" not in repaired["experiments"][0]["conditions"]["temperature"]
    assert repaired["experiments"][0]["experimentId"] == "exp_Example_194"
    assert repaired["outcomes"][0]["experimentId"] == repaired["experiments"][0]["experimentId"]


def test_projection_never_changes_chemistry_or_drops_records():
    """Values, yields, products, evidence quotes and record counts survive byte-for-byte."""
    broken = minimal_package()
    broken["evidence"][0]["id"] = broken["evidence"][0].pop("evidenceId")
    broken["coverage"][0].pop("kind")
    repaired, _actions = repair_package(broken)

    assert repaired["experiments"][0]["conditions"]["time"] == broken["experiments"][0]["conditions"]["time"]
    assert repaired["experiments"][0]["conditions"]["solvent"] == broken["experiments"][0]["conditions"]["solvent"]
    assert repaired["outcomes"][0]["yield"] == broken["outcomes"][0]["yield"]
    assert repaired["outcomes"][0]["product"] == broken["outcomes"][0]["product"]
    assert repaired["evidence"][0]["quote"] == broken["evidence"][0]["quote"]
    assert len(repaired["experiments"]) == len(broken["experiments"])
    assert len(repaired["outcomes"]) == len(broken["outcomes"])
    assert len(repaired["evidence"]) == len(broken["evidence"])


def test_approximation_operator_is_preserved_as_tilde_not_made_not_reported():
    """A named approximation is a qualifier: "about 84.7%" means ~84.7, never "not reported".

    Regression for a real V0.1.2 defect: the projection mapped every out-of-enum operator to
    ``not_reported``, which silently rewrote approximate values into unreported ones and changed the
    experimental semantics of the scored package.
    """
    broken = minimal_package()
    broken["experiments"][0]["conditions"]["time"] = {"raw": "about 42 h", "value": 42, "operator": "about", "unit": "h"}
    broken["outcomes"][0]["yield"]["measure"] = {"raw": "about 84.7%", "value": 84.7, "operator": "about", "unit": "%"}
    repaired, actions = repair_package(broken)
    assert repaired["experiments"][0]["conditions"]["time"]["operator"] == "~"
    assert repaired["experiments"][0]["conditions"]["time"]["value"] == 42
    assert repaired["outcomes"][0]["yield"]["measure"]["operator"] == "~"
    assert repaired["outcomes"][0]["yield"]["measure"]["value"] == 84.7
    mapped = [a for a in actions if a["action"] == "map_approximation_to_tilde"]
    assert len(mapped) == 2


def test_unrecognised_operator_is_dropped_not_rewritten_to_not_reported():
    """An operator outside the enum and outside the approximation set is absent, never guessed."""
    broken = minimal_package()
    broken["outcomes"][0]["yield"]["measure"] = {"raw": "73%", "value": 73, "operator": "bogus", "unit": "%"}
    repaired, actions = repair_package(broken)
    assert "operator" not in repaired["outcomes"][0]["yield"]["measure"]
    assert any(a["action"] == "drop_unknown_operator" for a in actions)


def test_projection_does_not_mutate_the_input():
    broken = minimal_package()
    broken["evidence"][0]["id"] = broken["evidence"][0].pop("evidenceId")
    snapshot = copy.deepcopy(broken)
    repair_package(broken)
    assert broken == snapshot


def test_projection_is_deterministic():
    broken = minimal_package()
    broken["experiments"][0]["experimentId"] = "exp with spaces"
    broken["evidence"][0]["id"] = broken["evidence"][0].pop("evidenceId")
    first, first_actions = repair_package(broken)
    second, second_actions = repair_package(broken)
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    assert first_actions == second_actions


def test_unrepairable_package_stays_invalid_and_is_reported():
    """A package with no experiments is still a *valid* package (honest no-answer); one whose
    top level is not an object is unrepairable and must be reported, never silently accepted."""
    result = repair_and_validate({"schemaVersion": "0.1.0"})
    assert result["rawValid"] is False
    assert result["repairedValid"] is True  # required keys are filled with explicit placeholders
    assert any(action["action"] in ("fill_missing_id", "replace_with_empty_list") for action in result["actions"])
    not_a_package = repair_and_validate(["not", "an", "object"])  # type: ignore[arg-type]
    assert not_a_package["repairedValid"] is False


def test_projection_version_is_recorded():
    result = repair_and_validate(minimal_package())
    assert result["projectionVersion"] == PROJECTION_VERSION
