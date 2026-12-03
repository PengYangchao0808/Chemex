"""Regression: the contract projection's *semantic* audit.

The projection exists to fix JSON shape, never chemistry.  V0.1.3 adds a structured audit tuple to
every projection action and a hard invariant: a change that can alter the meaning of a reported fact
(``semantic_change``) is never silent — it appears as an audit entry *and* as a package flag.  A
semantically equivalent change (type conversion, enum alias, shape repair) must pass automatically,
without adding review flags.

These tests pin the contract of the audit itself:

1. every action carries field/before/after/changeType/ruleId/rawPreserved;
2. an approximation alias is semantically equivalent and must NOT be turned into ``not_reported``;
3. an unknown operator is dropped, never rewritten to ``not_reported``;
4. every ``semantic_change`` reaches both ``audit`` and ``flags``;
5. the pre-existing ``repair_and_validate`` return keys are unchanged (audit is additive only).
"""

from __future__ import annotations

import copy

import pytest

from benchmark import validate
from benchmark.contract_repair import (
    AUDIT_SCHEMA_VERSION,
    CHANGE_TYPES,
    PROJECTION_VERSION,
    repair_and_validate,
    repair_package,
)

AUDIT_KEYS = (
    "pointer",
    "action",
    "field",
    "ruleId",
    "changeType",
    "before",
    "after",
    "beforePresent",
    "afterPresent",
    "rawPreserved",
    "equivalent",
)


def package_with(**overrides) -> dict:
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
                    "scale": {"raw": "1 mmol", "value": 1, "operator": "=", "unit": "mmol"},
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


def projection_flags(package: dict) -> list[dict]:
    return [flag for flag in package.get("flags") or [] if flag.get("code") == "PROJECTION_SEMANTIC_CHANGE"]


# ---------------------------------------------------------------------------
# 1. Every action is auditable
# ---------------------------------------------------------------------------
def test_every_action_carries_the_structured_audit_tuple():
    broken = package_with()
    broken["evidence"][0]["id"] = broken["evidence"][0].pop("evidenceId")
    broken["coverage"][0].pop("kind")
    broken["experiments"][0]["conditions"]["time"]["operator"] = None
    broken["experiments"][0]["conditions"]["temperature"]["value"] = "20"
    _repaired, actions = repair_package(broken)
    assert actions, "the fixture must produce projection actions"
    for action in actions:
        for key in AUDIT_KEYS:
            assert key in action, f"action {action.get('action')} is missing audit field {key!r}"
        assert action["changeType"] in CHANGE_TYPES
        assert action["ruleId"], "every action needs a stable rule id"
        assert isinstance(action["rawPreserved"], bool)
        assert isinstance(action["equivalent"], bool)
        assert action["field"] == action["pointer"].lstrip("/").replace("/", ".")


def test_semantically_equivalent_changes_pass_automatically_without_review_flags():
    """about -> ~, "20" -> 20.0 and a null operator are equivalent projections, not semantic edits."""
    package = package_with()
    package["experiments"][0]["conditions"]["time"] = {"raw": "about 42 h", "value": 42, "operator": "about", "unit": "h"}
    package["experiments"][0]["conditions"]["temperature"] = {"raw": "20 C", "value": "20", "operator": None, "unit": "C"}
    package["outcomes"][0]["yield"]["measure"] = {"raw": "approx. 84.7%", "value": "84.7", "operator": "approx.", "unit": "%"}

    result = repair_and_validate(package)
    assert result["repairedValid"] is True, result["repairedErrors"]
    audit = result["audit"]
    assert audit["semanticChangeCount"] == 0
    assert audit["semanticChanges"] == []
    assert audit["flagsAdded"] == []
    assert projection_flags(result["package"]) == [], "equivalent changes must not be flagged for review"

    counts = audit["counts"]
    assert counts["enum_alias"] == 2, counts  # time + yield approximation aliases
    assert counts["type_conversion"] >= 2, counts  # "20" -> 20.0 and "84.7" -> 84.7
    assert audit["equivalentChangeCount"] == audit["entryCount"]
    # Semantics preserved: the approximation operator survived as "~", never as not_reported.
    assert result["package"]["experiments"][0]["conditions"]["time"]["operator"] == "~"
    assert result["package"]["outcomes"][0]["yield"]["measure"]["operator"] == "~"


def test_approximation_alias_is_equivalent_and_recorded_as_enum_alias():
    package = package_with()
    package["outcomes"][0]["yield"]["measure"] = {"raw": "about 84.7%", "value": 84.7, "operator": "about", "unit": "%"}
    _repaired, actions = repair_package(package)
    alias = [action for action in actions if action["action"] == "map_approximation_to_tilde"]
    assert len(alias) == 1
    entry = alias[0]
    assert entry["changeType"] == "enum_alias"
    assert entry["equivalent"] is True
    assert entry["rawPreserved"] is True
    assert entry["before"] == "about"
    assert entry["after"] == "~"


# ---------------------------------------------------------------------------
# 2. Unknown operators: dropped, audited, flagged — never rewritten to not_reported
# ---------------------------------------------------------------------------
def test_unknown_operator_is_dropped_not_not_reported_and_flagged():
    package = package_with()
    package["outcomes"][0]["yield"]["measure"] = {"raw": "73% (calcd)", "value": 73, "operator": "bogus", "unit": "%"}

    result = repair_and_validate(package)
    measure = result["package"]["outcomes"][0]["yield"]["measure"]
    assert "operator" not in measure
    assert measure.get("operator") != "not_reported"
    # The reported value and the verbatim raw text survive the drop.
    assert measure["value"] == 73
    assert measure["raw"] == "73% (calcd)"

    entry = [action for action in result["actions"] if action["action"] == "drop_unknown_operator"][0]
    assert entry["changeType"] == "semantic_change"
    assert entry["equivalent"] is False
    assert entry["rawPreserved"] is True
    assert entry["before"] == "bogus"
    assert entry["afterPresent"] is False
    assert result["audit"]["semanticChangeCount"] == 1
    assert result["audit"]["semanticChanges"] == [entry]


def test_unknown_operator_drop_never_survives_as_not_reported_even_with_value_none():
    package = package_with()
    package["experiments"][0]["conditions"]["time"] = {"raw": "overnight", "value": None, "operator": "overnight", "unit": None}
    result = repair_and_validate(package)
    time_block = result["package"]["experiments"][0]["conditions"]["time"]
    assert "operator" not in time_block
    assert time_block.get("operator") != "not_reported"
    assert time_block["raw"] == "overnight"


# ---------------------------------------------------------------------------
# 3. The invariant: every semantic change reaches flags *and* audit
# ---------------------------------------------------------------------------
def test_every_semantic_change_reaches_flags_and_audit():
    package = package_with()
    # Three independent semantic changes: unknown operator, uncoercible number, dropped record type.
    package["outcomes"][0]["yield"]["measure"] = {"raw": "73%", "value": 73, "operator": "bogus", "unit": "%"}
    package["outcomes"][0]["yield"]["measure"]["value"] = "seventy-three"
    package["experiments"].append("not an experiment object")
    result = repair_and_validate(package)

    audit = result["audit"]
    assert audit["semanticChangeCount"] >= 2
    flagged = projection_flags(result["package"])
    assert len(flagged) == audit["semanticChangeCount"], "one review flag per semantic change"
    assert len(audit["flagsAdded"]) == len(flagged)
    assert len({flag["flagId"] for flag in flagged}) == len(flagged), "flag ids must be unique"
    for flag in flagged:
        assert flag["severity"] in ("info", "warning", "error")
        assert flag["target"]["kind"] == "package"
        assert flag["message"]
    # The package still validates: audit flags are contract-valid flags, not schema damage.
    assert result["repairedValid"] is True, result["repairedErrors"]
    assert validate.validate_review_package(result["package"]) == []
    # And every semantic entry is queryable in the audit list.
    for entry in audit["semanticChanges"]:
        assert entry["changeType"] == "semantic_change"
        assert entry["rawPreserved"] in (True, False)


def test_repair_package_alone_has_the_semantic_audit_entries_even_before_flags():
    """flags are injected by repair_and_validate; the per-action audit exists in both."""
    package = package_with()
    package["outcomes"][0]["yield"]["measure"] = {"raw": "73%", "value": 73, "operator": "bogus", "unit": "%"}
    repaired, actions = repair_package(package)
    assert any(action["changeType"] == "semantic_change" for action in actions)
    assert projection_flags(repaired) == []
    result = repair_and_validate(package)
    assert len(projection_flags(result["package"])) == 1


def test_equivalent_only_projection_is_auto_accepted():
    broken = package_with()
    broken["evidence"][0]["id"] = broken["evidence"][0].pop("evidenceId")
    broken["coverage"][0].pop("kind")
    broken["experiments"][0]["conditions"]["time"]["value"] = "16"
    result = repair_and_validate(broken)
    assert result["repairedValid"] is True
    assert result["audit"]["semanticChangeCount"] == 0
    assert projection_flags(result["package"]) == []
    assert all(action["equivalent"] for action in result["actions"])


# ---------------------------------------------------------------------------
# 4. Backwards-compatible return shape
# ---------------------------------------------------------------------------
def test_repair_and_validate_keeps_its_existing_keys_and_only_adds_audit():
    result = repair_and_validate(package_with())
    for key in ("projectionVersion", "package", "actions", "rawValid", "repairedValid", "rawErrors", "repairedErrors"):
        assert key in result
    assert result["projectionVersion"] == PROJECTION_VERSION
    assert isinstance(result["audit"], dict)
    assert result["audit"]["schemaVersion"] == AUDIT_SCHEMA_VERSION
    assert result["audit"]["projectionVersion"] == PROJECTION_VERSION


def test_audit_counts_are_consistent_and_deterministic():
    broken = package_with()
    broken["evidence"][0]["id"] = broken["evidence"][0].pop("evidenceId")
    broken["outcomes"][0]["yield"]["measure"] = {"raw": "about 84.7%", "value": 84.7, "operator": "about", "unit": "%"}
    first = repair_and_validate(copy.deepcopy(broken))
    second = repair_and_validate(copy.deepcopy(broken))
    assert first["audit"] == second["audit"]
    counts = first["audit"]["counts"]
    assert set(counts) == set(CHANGE_TYPES)
    assert sum(counts.values()) == first["audit"]["entryCount"] == len(first["actions"])
    assert first["audit"]["semanticChangeCount"] == counts["semantic_change"]


def test_valid_package_records_no_semantic_change():
    result = repair_and_validate(package_with())
    assert result["rawValid"] is True
    assert result["actions"] == []
    assert result["audit"]["entryCount"] == 0
    assert result["audit"]["semanticChangeCount"] == 0
    assert result["audit"]["flagsAdded"] == []


@pytest.mark.parametrize("operator", ["about", "approx.", "ca.", "estimated", "~", "roughly"])
def test_all_approximation_spellings_are_equivalent_not_semantic(operator):
    package = package_with()
    package["outcomes"][0]["yield"]["measure"] = {"raw": "84.7%", "value": 84.7, "operator": operator, "unit": "%"}
    result = repair_and_validate(package)
    assert result["package"]["outcomes"][0]["yield"]["measure"]["operator"] == "~"
    assert result["audit"]["semanticChangeCount"] == 0
    assert projection_flags(result["package"]) == []
