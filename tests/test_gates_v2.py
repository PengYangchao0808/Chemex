"""Regression tests for the canonical shared computability gate (chemex/gates.py)."""
from __future__ import annotations

import pytest

from chemex import gates

OLD_STRUCTURE_FLAGS = {
    "STRUCTURE_INVALID", "STRUCTURE_NEEDS_REVIEW", "STRUCTURE_INCOMPLETE",
    "STRUCTURE_PARTIAL_NO_REACTANTS", "STRUCTURE_PARTIAL_NO_PRODUCTS",
    "CALCULATION_INPUT_INVALIDATED",
}
NEW_CONFLICT_FLAGS = {
    "MAIN_SI_VALUE_DIFFERS_REVIEW_REQUIRED", "MIXTURE_YIELD_IS_TOTAL", "HRMS_MISMATCH",
}


def _rec(**over):
    rec = {"outcome": "product", "yield_value": 80.0, "yield_scope": "single_step",
           "structure_status": "valid", "flags": []}
    rec.update(over)
    return rec


def _ev(**over):
    ev = {"evidence_type": "general_procedure", "field_path": "conditions",
          "source_text": "stirred at 25 C for 2 h in CH2Cl2"}
    ev.update(over)
    return ev


def _structure_ev(**over):
    return _ev(evidence_type="legacy_docindex_named_block", field_path="structure",
               source_text="product name and characterization block")


# ---------------------------------------------------------------------------
# blocking flags

def test_blocking_flags_are_old_structure_flags_plus_conflicts():
    assert gates.STRUCTURE_BLOCKING_FLAGS == frozenset(OLD_STRUCTURE_FLAGS)
    assert gates.CONFLICT_BLOCKING_FLAGS == frozenset(NEW_CONFLICT_FLAGS)
    assert gates.BLOCKING_FLAGS == gates.STRUCTURE_BLOCKING_FLAGS | gates.CONFLICT_BLOCKING_FLAGS
    assert len(gates.BLOCKING_FLAGS) == 9


@pytest.mark.parametrize("flag", sorted(OLD_STRUCTURE_FLAGS | NEW_CONFLICT_FLAGS))
def test_every_blocking_flag_blocks_both_metrics(flag):
    rec = _rec(flags=[flag])
    assert gates.structure_yield_ready(rec) is False
    assert gates.evidence_verified_computable(rec, [_structure_ev(), _ev()]) is False
    details = gates.gate_details(rec)
    assert details["blocking_flags"] == [flag]
    assert "BLOCKING_FLAGS" in details["failures"]


@pytest.mark.parametrize("flag", ["MAIN_SI_VALUE_DIFFERS_REVIEW_REQUIRED", "MIXTURE_YIELD_IS_TOTAL", "HRMS_MISMATCH"])
def test_conflict_flags_are_specifically_reported(flag):
    assert flag in gates.blocking_flags(_rec(flags=[flag]))
    assert gates.blocking_flags(_rec(flags=["SOME_UNRELATED_FLAG"])) == frozenset()


def test_flags_may_be_a_json_string():
    assert gates.structure_yield_ready(_rec(flags='["HRMS_MISMATCH"]')) is False
    assert gates.blocking_flags(_rec(flags='["HRMS_MISMATCH", "other"]')) == frozenset({"HRMS_MISMATCH"})


# ---------------------------------------------------------------------------
# structure_yield_ready

def test_derived_structure_yield_ready_positive_and_aliases():
    rec = _rec()
    assert gates.structure_yield_ready(rec) is True
    assert gates.derived_structure_yield_ready(rec) is True
    assert gates.computable is gates.structure_yield_ready
    assert gates.gate_details(rec)["failures"] == []
    assert gates.gate_details(rec)["blocking_flags"] == []


@pytest.mark.parametrize("patch", [
    {"outcome": "trace"}, {"outcome": "zero_yield"}, {"outcome": "not_reported"},
    {"yield_value": None}, {"yield_value": "80%"}, {"yield_value": True},
    {"yield_scope": "sequence"}, {"yield_scope": None},
    {"structure_status": "invalid"}, {"structure_status": "unresolved"},
    {"structure_status": "partial"}, {"structure_status": "needs_review"},
])
def test_derived_structure_yield_ready_rejects_each_bad_field(patch):
    rec = _rec(**patch)
    assert gates.structure_yield_ready(rec) is False
    assert gates.derived_structure_yield_ready(rec) is False
    assert gates.gate_details(rec)["failures"]


def test_structure_status_falls_back_to_payload_structure():
    rec = {"outcome": "product", "yield_value": 70, "yield_scope": "single_step", "flags": [],
           "payload": {"structure": {"structure_status": "valid"}}}
    assert gates.structure_yield_ready(rec) is True
    dead = dict(rec, payload={"structure": {"structure_status": "unresolved"}})
    assert gates.structure_yield_ready(dead) is False


def test_explicit_computable_override_is_preserved_and_auditable():
    weak = {"computable": True, "outcome": "trace", "yield_value": None,
            "yield_scope": None, "structure_status": "invalid", "flags": ["STRUCTURE_INVALID"]}
    assert gates.structure_yield_ready(weak) is True
    details = gates.gate_details(weak)
    assert details["structure_yield_ready"] is True
    assert details["derived_structure_yield_ready"] is False
    assert details["override_used"] is True and details["computable_override"] is True
    assert details["blocking_flags"] == ["STRUCTURE_INVALID"]

    forced_false = _rec(computable=False)
    assert gates.structure_yield_ready(forced_false) is False
    assert gates.gate_details(forced_false)["derived_structure_yield_ready"] is True
    # Existing LitRxn semantics: only the boolean True is an override.
    assert gates.structure_yield_ready(_rec(computable=1)) is False


# ---------------------------------------------------------------------------
# role taxonomy

def test_role_normalization_folds_scope_candidate_only():
    assert gates.normalize_role("scope_candidate") == "scope"
    assert gates.normalize_role(" Scope_Candidate ") == "scope"
    assert gates.normalize_role("scope") == "scope"
    assert gates.normalize_role("key_step") == "key_step"
    assert gates.normalize_role("cycloaddition_candidate") == "cycloaddition_candidate"
    assert gates.normalize_role(None) is None and gates.normalize_role("  ") is None
    assert gates.reaction_role({"payload": {"reaction_role": "scope_candidate"}}) == "scope"
    assert gates.reaction_role({"reaction_role": "optimisation"}) == "optimisation"
    assert gates.reaction_role({}) is None


# ---------------------------------------------------------------------------
# evidence_verified_computable

def test_evidence_verified_requires_readiness_and_both_evidence_domains():
    rec = _rec()
    s, c = _structure_ev(), _ev()
    assert gates.evidence_verified_computable(dict(rec, evidence=[s, c])) is True
    assert gates.evidence_verified_computable(dict(rec, evidence=[s])) is False
    assert gates.evidence_verified_computable(dict(rec, evidence=[c])) is False
    assert gates.evidence_verified_computable(dict(rec, evidence=[])) is False
    assert gates.evidence_verified_computable(rec) is False
    # Explicit evidence argument overrides the record list.
    assert gates.evidence_verified_computable(dict(rec, evidence=[s, c]), [s]) is False
    assert gates.evidence_verified_computable(dict(rec, evidence=[]), [s, c]) is True
    # Not ready: evidence cannot make it computable.
    assert gates.evidence_verified_computable(dict(_rec(outcome="trace"), evidence=[s, c])) is False


def test_evidence_verified_details_are_exposed():
    details = gates.gate_details(dict(_rec(), evidence=[_structure_ev(), _ev()]))
    assert details["structure_evidence"] is True and details["conditions_evidence"] is True
    assert details["structure_evidence_rows"] == 1 and details["conditions_evidence_rows"] == 1
    assert details["evidence_verified_computable"] is True
    assert details["derived_evidence_verified_computable"] is True
    assert details["evidence_rows"] == 2


@pytest.mark.parametrize("field_path", [
    "conditions", "conditions.temperature_c", "conditions.time_h", "temperature_c",
    "time_h", "solvent", "yield_raw,selectivity.dr,conditions", "conditions.reagents",
])
def test_conditions_field_path_tokens_and_aliases(field_path):
    rec = _rec(evidence=[_structure_ev(), _ev(field_path=field_path)])
    assert gates.evidence_verified_computable(rec) is True


@pytest.mark.parametrize("field_path", [
    "structure", "structure.dipole_class", "reactants", "products", "ring_assignment",
    "author_ring_description", "author_ring_description,reactants",
    "formed_ring_sizes,target_carbocycle_sizes", "dipole_class", "dipolarophile_class",
])
def test_structure_field_path_tokens_and_aliases(field_path):
    rec = _rec(evidence=[_structure_ev(field_path=field_path), _ev()])
    assert gates.evidence_verified_computable(rec) is True


def test_domain_must_match_field_path_not_evidence_type():
    rec = _rec(evidence=[_structure_ev(field_path="yield_raw"),
                         _ev(evidence_type="general_procedure", field_path="yield_raw")])
    assert gates.evidence_verified_computable(rec) is False
    assert gates.field_path_domains("yield_raw") == frozenset()
    assert gates.field_path_domains("yield_raw,selectivity.dr,conditions") == frozenset({"conditions"})


def test_named_block_and_si_characterization_count_for_explicit_conditions_path():
    for etype in ("legacy_docindex_named_block", "si_characterization", "legacy_docindex_table_row"):
        rec = _rec(evidence=[_structure_ev(), _ev(evidence_type=etype, field_path="conditions.temperature_c")])
        assert gates.evidence_verified_computable(rec) is True, etype


def test_non_documentary_evidence_type_is_not_relevant():
    assert gates.is_relevant_evidence_type("bogus") is False
    rec = _rec(evidence=[_structure_ev(), _ev(evidence_type="bogus")])
    assert gates.evidence_verified_computable(rec) is False
    assert gates.is_relevant_evidence_type("general_procedure") is True
    assert gates.is_relevant_evidence_type("si_characterization") is True


@pytest.mark.parametrize("bad", [
    _ev(evidence_type="synthetic_evidence"),
    _ev(evidence_type="forged_text"),
    _ev(evidence_type="placeholder_quote"),
    _ev(evidence_type="text", source_text="[synthetic] 25 C for 2 h"),
    _ev(evidence_type="text", source_text="placeholder: 25 C for 2 h"),
    _ev(evidence_type="text", source_text="25 C for 2 h", synthetic=True),
    _ev(evidence_type="text", source_text="25 C for 2 h", is_fabricated="true"),
    _ev(evidence_type="text", source_text="   "),
])
def test_explicitly_fabricated_or_empty_evidence_does_not_verify(bad):
    rec = _rec(evidence=[_structure_ev(), bad])
    assert gates.evidence_verified_computable(rec) is False
    assert gates.is_fabricated_evidence(bad) or not (bad.get("source_text") or "").strip()


def test_normal_scientific_word_synthetic_is_not_a_marker():
    good = _ev(source_text="The synthetic route gave the product in CH2Cl2 at 25 C for 2 h.")
    assert gates.is_fabricated_evidence(good) is False
    assert gates.evidence_verified_computable(_rec(evidence=[_structure_ev(), good])) is True


def test_absent_or_empty_evidence_is_graceful():
    assert gates.evidence_details(None) == {
        "evidence_rows": 0, "structure_evidence": False, "conditions_evidence": False,
        "structure_evidence_rows": 0, "conditions_evidence_rows": 0,
    }
    assert gates.evidence_details([])["evidence_rows"] == 0
    assert gates.evidence_verified_computable(_rec()) is False
    assert gates.evidence_verified_computable(_rec(), None) is False
    assert gates.gate_details(_rec())["evidence_rows"] == 0
    assert gates.gate_details(_rec(), "[]")["evidence_rows"] == 0
