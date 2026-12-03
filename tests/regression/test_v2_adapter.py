"""V2 adapter contract tests: ReviewPackage -> RxnMiner ``rxnminer-v2-unified`` prediction.

The hand-built package below covers the four cases the V0.1.1 Wave 2 projection must get right:

* a **multi-product** experiment (two desired outcomes) -> two ``selected_examples`` entries, never
  collapsed ("多产物记录");
* a **failed** experiment (``n.r.``) -> its own instance with ``_outcome.is_failed``;
* a **missing** product SMILES -> the instance is omitted and counted in ``structureCoverage`` with a
  reason, never invented;
* an **invalid** product SMILES -> omitted, counted, and never turned into a reaction.

No network, no corpus dependency, no timestamps inside compared values.
"""

from __future__ import annotations

import copy

import pytest

from benchmark import chem
from benchmark.adapters import chemdata_to_official as c2o
from benchmark.common import REPO_ROOT

P05_DEMO = REPO_ROOT / "benchmark" / "fixtures" / "nitrone-3plus2" / "paper-p05.review-package.json"


def handbuilt_package() -> dict:
    """A small contract-shaped ReviewPackage mixing multi-product, failed and broken structures."""
    return {
        "schemaVersion": "0.1.0",
        "paperId": "p99",
        "runId": "run-p99-r1",
        "revision": 1,
        "templates": [
            {
                "templateId": "tpl_markush",
                "label": "Markush amide coupling",
                "revision": 1,
                "reactants": [{"name": "acid", "smiles": "*C(=O)O", "role": "substrate"}],
                "products": [{"name": "amide", "smiles": "*C(=O)NC", "role": "product"}],
                "rgroups": [
                    {
                        "label": "R1",
                        "atSmiles": "*",
                        "values": [
                            {"name": "Ph", "smiles": "c1ccccc1"},
                            {"name": "Me", "smiles": "C"},
                        ],
                    }
                ],
            },
            {
                "templateId": "tpl_plain",
                "label": "plain aldol",
                "revision": 1,
                "reactants": [{"name": "aldehyde", "smiles": "CC=O", "role": "substrate"}],
            },
        ],
        "experiments": [
            {
                "experimentId": "exp_1",
                "paperId": "p99",
                "templateRef": "tpl_plain",
                "entryLabel": "1",
                "conditions": {
                    "temperature": {"raw": "80 °C", "value": 80, "operator": "=", "unit": "°C"},
                    "time": {"raw": "12 h", "value": 12, "operator": "=", "unit": "h"},
                    "solvent": [{"name": "EtOH"}],
                    "catalyst": ["Pd(OAc)2"],
                    "additive": ["K2CO3"],
                    "atmosphere": "N2",
                },
                "status": "machine",
                "evidenceRefs": ["ev_1"],
                "flags": [],
                "revision": 1,
            },
            {
                "experimentId": "exp_2",
                "paperId": "p99",
                "templateRef": "tpl_plain",
                "entryLabel": "2",
                "conditions": {"temperature": {"raw": "25 °C", "value": 25, "operator": "=", "unit": "°C"}},
                "status": "machine",
                "evidenceRefs": ["ev_2"],
                "flags": [],
                "revision": 1,
            },
            {
                "experimentId": "exp_3",
                "paperId": "p99",
                "templateRef": "tpl_plain",
                "entryLabel": "3",
                "conditions": {},
                "status": "machine",
                "evidenceRefs": ["ev_3"],
                "flags": [],
                "revision": 1,
            },
            {
                "experimentId": "exp_4",
                "paperId": "p99",
                "templateRef": "tpl_plain",
                "entryLabel": "4",
                "conditions": {},
                "status": "machine",
                "evidenceRefs": ["ev_4"],
                "flags": [],
                "revision": 1,
            },
        ],
        "outcomes": [
            {
                "outcomeId": "out_1a",
                "experimentId": "exp_1",
                "product": {"name": "ethanol", "smiles": "CCO", "role": "product"},
                "role": "desired",
                "yield": {
                    "raw": "82%",
                    "measure": {"raw": "82%", "value": 82, "operator": "=", "unit": "%"},
                    "basis": "isolated",
                    "scope": "single_step",
                },
                "status": "machine",
                "evidenceRefs": ["ev_1"],
            },
            {
                "outcomeId": "out_1b",
                "experimentId": "exp_1",
                "product": {"name": "isopropanol", "smiles": "CC(C)O", "role": "product"},
                "role": "desired",
                "yield": {
                    "raw": "10%",
                    "measure": {"raw": "10%", "value": 10, "operator": "=", "unit": "%"},
                    "basis": "isolated",
                    "scope": "single_step",
                },
                "status": "machine",
                "evidenceRefs": ["ev_1"],
            },
            {
                "outcomeId": "out_2",
                "experimentId": "exp_2",
                "product": {"name": "propane", "smiles": "CCC", "role": "product"},
                "role": "desired",
                "yield": {
                    "raw": "n.r.",
                    "measure": {"raw": "n.r.", "operator": "not_reported"},
                    "basis": "not_reported",
                    "scope": "not_reported",
                },
                "status": "machine",
                "evidenceRefs": ["ev_2"],
            },
            {
                "outcomeId": "out_3",
                "experimentId": "exp_3",
                "product": {"name": "unassigned product"},
                "role": "desired",
                "yield": {"raw": "50%", "measure": {"raw": "50%", "value": 50, "operator": "=", "unit": "%"}},
                "status": "machine",
                "evidenceRefs": ["ev_3"],
            },
            {
                "outcomeId": "out_4",
                "experimentId": "exp_4",
                "product": {"name": "broken", "smiles": "not-a-smiles", "role": "product"},
                "role": "desired",
                "status": "machine",
                "evidenceRefs": ["ev_4"],
            },
        ],
        "evidence": [
            {"evidenceId": f"ev_{index}", "kind": "table", "anchor": {"sheet": "S1", "row": index + 1}}
            for index in range(1, 5)
        ],
        "coverage": [{"sourceId": "src_s1", "kind": "table", "status": "processed"}],
        "flags": [],
        "provenance": {
            "modelId": "deepseek-v4.1-flash",
            "skillVersion": "chemdata/0.1.1",
            "toolVersions": [{"name": "rdkit", "version": "2026.03.3"}],
            "generatedToolRefs": [],
            "createdAt": "2026-12-03T00:00:00Z",
        },
    }


@pytest.fixture()
def official() -> dict:
    return c2o.to_official(handbuilt_package())


def test_v2_header_is_the_verified_unified_format(official):
    assert official["format"] == "rxnminer-v2-unified"
    assert official["formatVersion"] == "2.0"
    assert official["verifiedAgainst"] == c2o.VERIFIED_AGAINST
    assert "gated dataset + scorer not inspected" in official["verifiedAgainst"]
    assert official["unitId"] == "p99:paper"
    assert official["paperId"] == "p99"
    assert official["_extractor"].startswith("chemdata-review-package/")
    assert official["provenance"] == {
        "modelId": "deepseek-v4.1-flash",
        "skillVersion": "chemdata/0.1.1",
        "createdAt": "2026-12-03T00:00:00Z",
    }


def test_one_instance_per_concrete_product_and_multi_product_is_not_collapsed(official):
    examples = official["selected_examples"]
    assert [example["instance_id"] for example in examples] == ["1_1", "1_2", "2_1"]
    assert [example["label"] for example in examples] == ["1", "1", "2"]
    # the two products of entry 1 stay two concrete instances with one product each
    first, second = examples[0], examples[1]
    assert [molecule["E-SMILES"] for molecule in first["products"]] == ["CCO"]
    assert [molecule["E-SMILES"] for molecule in second["products"]] == ["CC(C)O"]
    assert first["_chemdata"]["entryLabel"] == second["_chemdata"]["entryLabel"] == "1"
    assert first["_chemdata"]["productIndex"] == 1
    assert second["_chemdata"]["productIndex"] == 2


def test_conditions_are_a_list_of_steps_with_verbatim_raw_text(official):
    conditions = official["selected_examples"][0]["conditions"]
    assert isinstance(conditions, list) and len(conditions) == 1  # outer list = reaction step
    entries = conditions[0]
    assert isinstance(entries, list) and entries
    roles = [entry["role"] for entry in entries]
    assert roles == ["temperature", "time", "solvent", "catalyst", "additive", "atmosphere"]
    assert [entry["text"] for entry in entries] == [
        "80 °C",
        "12 h",
        "EtOH",
        "Pd(OAc)2",
        "K2CO3",
        "N2",
    ]
    # a failed entry still carries the conditions that were actually reported
    failed_conditions = official["selected_examples"][2]["conditions"]
    assert failed_conditions == [[{"role": "temperature", "text": "25 °C"}]]


def test_metrics_are_per_product_and_verbatim(official):
    first, second, failed = official["selected_examples"]
    assert first["metrics"] == [{"for_product": "p0", "content": "82%"}]
    assert second["metrics"] == [{"for_product": "p0", "content": "10%"}]
    assert failed["metrics"] == [{"for_product": "p0", "content": "n.r."}]
    assert first["products"][0]["identifier"] == first["metrics"][0]["for_product"] == "p0"


def test_failed_outcome_is_flagged_only_where_the_package_marks_it_failed(official):
    first, second, failed = official["selected_examples"]
    assert "_outcome" not in first
    assert "_outcome" not in second
    assert failed["_outcome"] == {"is_failed": True}


def test_molecules_carry_provenance_and_are_canonical_never_invented(official):
    example = official["selected_examples"][0]
    reactants = example["reactants"]
    products = example["products"]
    assert reactants[0]["identifier"] == "r0"
    # the provenance path names the real template slot (tpl_plain is templates[1])
    assert reactants[0]["_source"] == {"type": "chemdata_review_package", "path": "templates[1].reactants"}
    assert products[0]["_source"] == {"type": "chemdata_review_package", "path": "outcomes[0].product"}
    # the second product of the same experiment points at its own outcome slot
    assert official["selected_examples"][1]["products"][0]["_source"]["path"] == "outcomes[1].product"
    for molecule in reactants + products:
        assert chem.canonical(molecule["E-SMILES"], isomeric=True) == molecule["E-SMILES"]
        # concrete instances never carry a Markush dummy
        assert "*" not in molecule["E-SMILES"]


def test_structure_coverage_counts_unrecoverable_structures_with_reasons(official):
    coverage = official["structureCoverage"]
    assert coverage["reactions"] == 5  # 3 projected instances + 2 unrecoverable slots
    assert coverage["withReactionSmiles"] == 3
    assert coverage["unrecoverable"] == 2
    assert coverage["unparseable"] == 1  # "not-a-smiles" is a parse failure, not an absent structure
    assert coverage["unrecoverableReasons"] == {
        "no product SMILES on the outcome": 1,
        "product SMILES is not RDKit-parseable": 1,
    }
    # the missing/broken products never leak into the scored content
    all_products = [
        molecule["E-SMILES"]
        for example in official["selected_examples"]
        for molecule in example["products"]
    ]
    assert all_products == ["CCO", "CC(C)O", "CCC"]
    assert "not-a-smiles" not in all_products


def test_reaction_templates_keep_markush_dummies_and_rgroup_values(official):
    templates = official["reaction_templates"]
    assert len(templates) == 1  # only the template that actually carries R-groups
    template = templates[0]
    assert template["template_id"] == "tpl_markush"
    assert template["reactants"][0]["E-SMILES"] == "*C(=O)O"
    assert template["products"][0]["E-SMILES"] == "*C(=O)NC"
    assert template["markush"][0]["label"] == "R1"
    assert [value["name"] for value in template["markush"][0]["values"]] == ["Ph", "Me"]


def test_reaction_graph_is_empty_and_not_invented(official):
    assert official["reaction_graph"] == []
    assert official["is_multistep"] is False


def test_predicted_reaction_smiles_still_returns_parseable_flat_smiles(official):
    predicted = c2o.predicted_reaction_smiles(official)
    assert len(predicted) == 3
    for reaction_smiles in predicted:
        assert reaction_smiles.count(">") == 2
        assert chem.reaction_signature(reaction_smiles, "strict") is not None
    # the failed instance is still a concrete predicted structure (the failed flag is out-of-band)
    assert predicted[2].startswith("CC=O>>CCC")
    back = c2o.from_official(official)
    assert [reaction["reactionSmiles"] for reaction in back["reactions"]] == predicted
    assert [reaction["entryLabel"] for reaction in back["reactions"]] == ["1", "1", "2"]
    assert [reaction["yieldRaw"] for reaction in back["reactions"]] == ["82%", "10%", "n.r."]


def test_records_for_the_independent_scorer_keep_structures_and_failed_flag(official):
    records = c2o.prediction_records(official)
    assert len(records) == 3
    assert records[0] == {
        "instanceId": "1_1",
        "reactants": ["CC=O"],
        "products": ["CCO"],
    }
    assert records[2]["_outcome"] == {"is_failed": True}


def test_projection_is_deterministic_and_does_not_mutate_the_package():
    package = handbuilt_package()
    before = copy.deepcopy(package)
    assert c2o.to_official(package) == c2o.to_official(package)
    assert package == before


def test_demo_package_without_structures_projects_nothing_and_says_so():
    import json

    package = json.loads(P05_DEMO.read_text(encoding="utf-8"))
    official = c2o.to_official(package)
    assert official["selected_examples"] == []
    assert c2o.predicted_reaction_smiles(official) == []
    coverage = official["structureCoverage"]
    assert coverage["reactions"] == 6  # every experiment stays in the denominator of coverage
    assert coverage["withReactionSmiles"] == 0
    assert coverage["unrecoverable"] == 6
    assert coverage["unrecoverableReasons"] == {"no product SMILES on the outcome": 6}
    # the legacy flat view still lists the six experiments with no invented reaction
    assert len(official["reactions"]) == 6
    assert all(reaction["reactionSmiles"] is None for reaction in official["reactions"])
