from __future__ import annotations

from collections import Counter

import pytest
from rdkit import Chem

from chemex import chem, validate

# Real nitrone [3+2] cycloadduct already used by the retro-[3+2] tests.
NITRONE_ISOXAZOLINE = "CC(C)(C)C[C@H]1C(C(=O)N2CCOC2=O)=C(c2ccccc2)ON1Cc1ccccc1"
NITRILE_OXIDE_2_ISOXAZOLINE = "CC1=NOC(c2ccccc2)C1"


def _symbol_sets(bonds):
    return {tuple(sorted(bond["symbols"])) for bond in bonds}


def _assert_failure_shape(result, status):
    assert result["ok"] is False
    assert result["status"] == status
    assert result["error"]
    assert result["mapping_source"] is None
    assert result["formed_bonds"] == [] and result["broken_bonds"] == []
    assert result["formed_ring_sizes"] == [] and result["target_carbocycle_sizes"] == []
    assert isinstance(result["mcs_atoms"], list)
    assert result["structure"] is None


# ---------------------------------------------------------------------------
# [3+2] retro-template priority
# ---------------------------------------------------------------------------

def test_nitrone_alkyne_3_2_uses_retro_template_and_is_duck_type_compatible():
    completed = chem.complete_isoxazoline(NITRONE_ISOXAZOLINE)
    assert completed is not None
    reactants = completed["structure"]["reactants"]
    products = completed["structure"]["products"]

    result = chem.analyze_reaction_general(reactants, products)
    assert result["ok"] is True and result["status"] == "ok"
    assert result["mapping_source"] == "retro_template"
    assert result["method"].startswith("rdkit_retro_template_")
    # The retro template's bond/ring content wins for a canonical [3+2].
    assert result["formed_bonds"] == completed["structure"]["formed_bonds"]
    assert result["broken_bonds"] == completed["structure"]["broken_bonds"]
    assert result["formed_ring_sizes"] == [5]
    assert result["target_carbocycle_sizes"] == []
    assert result["new_rings"] == completed["analysis"]["new_rings"]
    assert result["dipole_class"].startswith("nitrone")
    assert result["dipolarophile_class"].startswith("alkyne")
    assert "RING_ASSIGNMENT_AUTO_DERIVED" in result["flags"]

    # MCS bookkeeping is still populated and consistent with the product order.
    assert result["mcs_smarts"] and result["mcs_num_atoms"] >= 2
    assert len(result["mcs_atoms"]) == result["mcs_num_atoms"]
    assert all({"reactant_atom", "product_atom", "symbol", "mcs_index"} <= set(a) for a in result["mcs_atoms"])
    assert result["unmatched_reactant_atoms"] == [] and result["unmatched_product_atoms"] == []
    assert result["atom_balance_ok"] is True
    assert all(b["to_order"] is not None for b in result["bond_order_changes"])

    # Duck-typed structure/analysis views mirror the existing retro payload.
    structure = result["structure"]
    for key in ("reaction_smiles", "reactants", "products", "dipole_class", "dipolarophile_class",
                "formed_bonds", "broken_bonds", "formed_ring_sizes", "target_carbocycle_sizes",
                "author_ring_description", "ring_assignment"):
        assert key in structure
    for key in ("formed_bonds", "broken_bonds", "formed_ring_sizes", "target_carbocycle_sizes", "new_rings"):
        assert structure[key] == result[key]
    assert all({"atoms", "symbols", "order"} <= set(b) for b in result["formed_bonds"])
    assert all({"atoms", "symbols", "from_order", "to_order"} <= set(b) for b in result["broken_bonds"])
    validated, flags, status = validate.validate_structure(structure)
    assert status == "valid" and flags == []
    assert validated["structure_hash"]


def test_retro_template_accepts_reaction_smiles_and_reversed_reactant_order():
    completed = chem.complete_isoxazoline(NITRONE_ISOXAZOLINE)
    reaction_smiles = completed["structure"]["reaction_smiles"]
    via_rxn = chem.analyze_reaction_general(reaction_smiles)
    assert via_rxn["ok"] is True and via_rxn["mapping_source"] == "retro_template"
    assert via_rxn["formed_bonds"] == completed["structure"]["formed_bonds"]

    reversed_result = chem.analyze_reaction_general(
        list(reversed(completed["structure"]["reactants"])), completed["structure"]["products"]
    )
    assert reversed_result["mapping_source"] == "retro_template"
    assert reversed_result["formed_bonds"] == via_rxn["formed_bonds"]
    # The reaction SMILES keeps the caller's component order, while the chemistry is identical.
    assert Counter(reversed_result["reactants"]) == Counter(via_rxn["reactants"])
    assert reversed_result["products"] == via_rxn["products"]
    # Reversed input order must not scramble the product-index-based labels.
    assert reversed_result["mcs_atoms"]
    assert reversed_result["atom_mapping"]


def test_nitrile_oxide_retro_template_uses_canonical_product_atom_order():
    completed = chem.complete_nitrile_oxide(NITRILE_OXIDE_2_ISOXAZOLINE)
    assert completed is not None
    result = chem.analyze_reaction_general(completed["structure"]["reactants"], completed["structure"]["products"])
    assert result["mapping_source"] == "retro_template"
    assert result["dipole_class"].startswith("nitrile_oxide")
    assert result["formed_ring_sizes"] == [5]
    # Labels follow the canonical product atom order: the same as complete_* called on that canonical SMILES.
    assert result["formed_bonds"] == completed["structure"]["formed_bonds"]
    assert result["broken_bonds"] == completed["structure"]["broken_bonds"]
    assert result["new_rings"] == [{"size": 5, "elements": ["C", "C", "C", "N", "O"]}]

    tethered = chem.analyze_reaction_general("C=CCCCC#[N+][O-]", "C1CC2=NOCC2C1")
    assert tethered["mapping_source"] == "retro_template"
    assert tethered["formed_ring_sizes"] == [5]
    assert tethered["target_carbocycle_sizes"] == [5]
    assert len(tethered["new_rings"]) == 2


# ---------------------------------------------------------------------------
# General non-retro reactions -> rdkit_mcs
# ---------------------------------------------------------------------------

def test_simple_substitution_uses_rdkit_mcs_and_reports_formed_and_broken_bonds():
    result = chem.analyze_reaction_general("c1ccccc1Br", "c1ccccc1O")
    assert result["ok"] is True
    assert result["mapping_source"] == "rdkit_mcs"
    assert result["method"] == "rdkit_mcs_graph_difference"
    assert result["mcs_smarts"] and result["mcs_num_atoms"] == 6
    assert len(result["formed_bonds"]) == 1
    assert _symbol_sets(result["formed_bonds"]) == {("C", "O")}
    assert result["formed_bonds"][0]["order"] == 1
    assert len(result["broken_bonds"]) == 1
    assert _symbol_sets(result["broken_bonds"]) == {("Br", "C")}
    assert result["broken_bonds"][0]["to_order"] is None
    # Br and O are different elements, so they are reported as unmatched, not force-paired.
    assert [a["symbol"] for a in result["unmatched_reactant_atoms"]] == ["Br"]
    assert [a["symbol"] for a in result["unmatched_product_atoms"]] == ["O"]
    assert "MCS_PARTIAL_MAPPING" in result["flags"]
    assert "ATOM_BALANCE_MISMATCH" in result["flags"]
    sources = {item["source"] for item in result["atom_mapping"]}
    assert "mcs" in sources and {"unmatched_reactant", "unmatched_product"} <= sources
    assert "RING_ASSIGNMENT_AUTO_DERIVED" in result["flags"]
    assert result["formed_ring_sizes"] == [] and result["target_carbocycle_sizes"] == []
    assert result["ring_assignment"].startswith("RDKit MCS graph-difference mapping")


def test_halide_substitution_with_byproduct_maps_residual_atoms_by_element():
    result = chem.analyze_reaction_general("CCBr.[OH-]", "CCO.[Br-]")
    assert result["mapping_source"] == "rdkit_mcs"
    assert _symbol_sets(result["formed_bonds"]) == {("C", "O")}
    assert _symbol_sets(result["broken_bonds"]) == {("Br", "C")}
    assert result["unmatched_reactant_atoms"] == [] and result["unmatched_product_atoms"] == []
    assert result["atom_balance_ok"] is True
    assert "MCS_RESIDUAL_ELEMENT_MAPPING" in result["flags"]
    assert {item["source"] for item in result["atom_mapping"]} == {"mcs", "residual"}
    # One atom_mapping entry per shared label; 2 carbons + O + Br for this reaction.
    assert len(result["atom_mapping"]) == 4
    assert all(item["reactant_atom"] is not None and item["product_atom"] is not None for item in result["atom_mapping"])


def test_amide_coupling_uses_rdkit_mcs_not_retro():
    result = chem.analyze_reaction_general("CC(=O)O.CN", "CC(=O)NC")
    assert result["mapping_source"] == "rdkit_mcs"
    assert _symbol_sets(result["formed_bonds"]) == {("C", "N")}
    assert _symbol_sets(result["broken_bonds"]) == {("C", "O")}
    assert result["formed_ring_sizes"] == [] and result["target_carbocycle_sizes"] == []
    # The acid OH is present only on the reactant side.
    assert [a["symbol"] for a in result["unmatched_reactant_atoms"]] == ["O"]
    assert result["mcs_num_atoms"] == 3 and result["mcs_extension_rounds"]


def test_suzuki_coupling_uses_rdkit_mcs_and_keeps_rings_unchanged():
    result = chem.analyze_reaction_general("c1ccccc1B(O)O.Ic1ccccc1", "c1ccc(-c2ccccc2)cc1")
    assert result["mapping_source"] == "rdkit_mcs"
    assert len(result["formed_bonds"]) == 1
    assert _symbol_sets(result["formed_bonds"]) == {("C", "C")}
    assert result["formed_ring_sizes"] == [] and result["target_carbocycle_sizes"] == []
    broken = _symbol_sets(result["broken_bonds"])
    assert ("C", "I") in broken and ("B", "C") in broken and ("B", "O") in broken
    assert len(result["broken_bonds"]) == 4
    assert result["mapping_coverage"]["products"] == 1.0
    assert "MCS_PARTIAL_MAPPING" in result["flags"]


def test_diels_alder_reports_new_six_ring_and_bond_order_changes():
    result = chem.analyze_reaction_general("C=CC=C.C=C", "C1=CCCCC1")
    assert result["mapping_source"] == "rdkit_mcs"
    assert result["formed_ring_sizes"] == [6]
    assert result["target_carbocycle_sizes"] == [6]
    assert result["new_rings"] == [{"size": 6, "elements": ["C"] * 6}]
    assert len(result["formed_bonds"]) == 2
    assert _symbol_sets(result["formed_bonds"]) == {("C", "C")}
    assert len(result["bond_order_changes"]) == 2
    assert {change["direction"] for change in result["bond_order_changes"]} == {"decrease"}
    assert sorted((c["from_order"], c["to_order"]) for c in result["bond_order_changes"]) == [(2, 1), (2, 1)]
    assert result["unmatched_reactant_atoms"] == [] and result["unmatched_product_atoms"] == []
    assert result["mapping_coverage"] == {"reactants": 1.0, "products": 1.0}


def test_oxidation_reports_bond_order_increase_without_connectivity_change():
    result = chem.analyze_reaction_general("CCO", "CC=O")
    assert result["mapping_source"] == "rdkit_mcs"
    assert result["formed_bonds"] == [] and result["broken_bonds"] == []
    assert len(result["bond_order_changes"]) == 1
    change = result["bond_order_changes"][0]
    assert change["symbols"] == ["C", "O"]
    assert (change["from_order"], change["to_order"], change["direction"]) == (1, 2, "increase")


def test_ring_expansion_and_ring_opening_are_reported_from_graph_difference():
    expanded = chem.analyze_reaction_general("C1CC1", "C1CCC1")
    assert expanded["mapping_source"] == "rdkit_mcs"
    assert expanded["formed_ring_sizes"] == [4]
    assert expanded["target_carbocycle_sizes"] == [4]
    assert len(expanded["formed_bonds"]) == 2 and len(expanded["broken_bonds"]) == 1
    assert expanded["broken_ring_sizes"] == [3]

    opened = chem.analyze_reaction_general("C1CO1", "CCO")
    assert opened["mapping_source"] == "rdkit_mcs"
    assert opened["formed_ring_sizes"] == [] and opened["target_carbocycle_sizes"] == []
    assert opened["broken_ring_sizes"] == [3]
    assert opened["broken_rings"] == [{"size": 3, "elements": ["C", "C", "O"]}]
    assert _symbol_sets(opened["broken_bonds"]) == {("C", "O")}


def test_heteroatom_substitution_reports_unmatched_oxygen_and_nitrogen():
    result = chem.analyze_reaction_general("CCO", "CCN")
    assert result["mapping_source"] == "rdkit_mcs"
    assert _symbol_sets(result["formed_bonds"]) == {("C", "N")}
    assert _symbol_sets(result["broken_bonds"]) == {("C", "O")}
    assert [a["symbol"] for a in result["unmatched_reactant_atoms"]] == ["O"]
    assert [a["symbol"] for a in result["unmatched_product_atoms"]] == ["N"]


# ---------------------------------------------------------------------------
# Inputs, duck-typing, determinism
# ---------------------------------------------------------------------------

def test_string_list_and_reaction_smiles_inputs_are_equivalent():
    a = chem.analyze_reaction_general("CCBr.[OH-]", "CCO.[Br-]")
    b = chem.analyze_reaction_general(["CCBr", "[OH-]"], ["CCO", "[Br-]"])
    c = chem.analyze_reaction_general("CCBr.[OH-]>>CCO.[Br-]")
    d = chem.analyze_reaction_general(["CCBr.[OH-]"], "CCO.[Br-]")
    for other in (b, c, d):
        assert other["mapping_source"] == a["mapping_source"] == "rdkit_mcs"
        assert other["formed_bonds"] == a["formed_bonds"]
        assert other["broken_bonds"] == a["broken_bonds"]
        assert other["reaction_smiles"] == a["reaction_smiles"]
        assert other["mcs_smarts"] == a["mcs_smarts"]
        assert other["atom_mapping"] == a["atom_mapping"]


def test_reaction_smiles_with_agents_is_accepted_and_agents_are_recorded():
    result = chem.analyze_reaction_general("CCBr.[OH-]>[Na+]>CCO.[Br-]")
    assert result["ok"] is True and result["mapping_source"] == "rdkit_mcs"
    assert result["agents"] == ["[Na+]"]
    assert result["reaction_smiles"] == "CCBr.[OH-]>>CCO.[Br-]"
    assert result["formed_bonds"] == chem.analyze_reaction_general("CCBr.[OH-]", "CCO.[Br-]")["formed_bonds"]


def test_multiple_products_are_supported_without_retro_template():
    result = chem.analyze_reaction_general("CC(=O)O.CN", ["CC(=O)NC", "O"])
    assert result["ok"] is True and result["mapping_source"] == "rdkit_mcs"
    assert len(result["products"]) == 2
    assert _symbol_sets(result["formed_bonds"]) == {("C", "N")}
    assert _symbol_sets(result["broken_bonds"]) == {("C", "O")}
    assert result["atom_balance_ok"] is True


def test_result_is_deterministic_and_json_friendly():
    import json

    first = chem.analyze_reaction_general("C=CC=C.C=C", "C1=CCCCC1")
    second = chem.analyze_reaction_general("C=CC=C.C=C", "C1=CCCCC1")
    assert first == second
    encoded = json.dumps(first)
    assert json.loads(encoded) == first
    assert set(first) == set(second) and "structure" in first and "analysis" in first
    assert first["structure"]["mapping_source"] == first["mapping_source"]
    assert first["analysis"]["new_rings"] == first["new_rings"]


def test_non_retro_reactants_with_retro_product_fall_back_to_rdkit_mcs():
    completed = chem.complete_isoxazoline(NITRONE_ISOXAZOLINE)
    # Same product but reactants that do not match the retro disconnection.
    result = chem.analyze_reaction_general(["CCO"], completed["structure"]["products"])
    assert result["ok"] is True
    assert result["mapping_source"] == "rdkit_mcs"
    assert any("retro-[3+2]" in warning for warning in result["warnings"])


# ---------------------------------------------------------------------------
# Graceful failures
# ---------------------------------------------------------------------------

def test_no_common_scaffold_is_an_explainable_failure():
    result = chem.analyze_reaction_general("CCO", "N#N")
    _assert_failure_shape(result, "no_common_scaffold")
    assert "common scaffold" in result["error"].lower()
    assert "MCS_NO_COMMON_SCAFFOLD" in result["flags"]
    assert result["mcs_num_atoms"] == 0
    assert result["atom_balance_ok"] is False


def test_invalid_smiles_and_missing_inputs_are_explainable():
    bad_reactant = chem.analyze_reaction_general("C1CC", "CCO")
    _assert_failure_shape(bad_reactant, "invalid_smiles")
    assert "reactants" in bad_reactant["error"]
    assert "C1CC" in bad_reactant["error"]

    bad_product = chem.analyze_reaction_general("CCO", "not_a_smiles")
    _assert_failure_shape(bad_product, "invalid_smiles")
    assert "products" in bad_product["error"]

    bad_rxn = chem.analyze_reaction_general("CCO>>C1CC")
    _assert_failure_shape(bad_rxn, "invalid_smiles")

    missing = chem.analyze_reaction_general("CCO", None)
    _assert_failure_shape(missing, "missing_products")
    missing_reactants = chem.analyze_reaction_general("", "CCO")
    _assert_failure_shape(missing_reactants, "missing_reactants")
    bad_type = chem.analyze_reaction_general(123, "CCO")
    _assert_failure_shape(bad_type, "invalid_input")
    bad_arrow = chem.analyze_reaction_general("CCO>>CC=O>>CCN")
    _assert_failure_shape(bad_arrow, "invalid_input")


# ---------------------------------------------------------------------------
# No mutation of caller-owned RDKit molecules
# ---------------------------------------------------------------------------

def test_original_rdkit_molecules_are_not_modified_by_analysis():
    reactant = Chem.MolFromSmiles("c1ccccc1Br")
    product = Chem.MolFromSmiles("c1ccccc1O")
    reactant.GetAtomWithIdx(0).SetAtomMapNum(7)
    product.GetAtomWithIdx(0).SetAtomMapNum(9)
    reactant.SetProp("caller_tag", "keep-me")
    reactant_smiles = Chem.MolToSmiles(reactant)
    product_smiles = Chem.MolToSmiles(product)
    reactant_atom_count = reactant.GetNumAtoms()
    product_atom_count = product.GetNumAtoms()

    result = chem.analyze_reaction_general([reactant], [product])
    assert result["ok"] is True and result["mapping_source"] == "rdkit_mcs"
    assert _symbol_sets(result["formed_bonds"]) == {("C", "O")}
    assert _symbol_sets(result["broken_bonds"]) == {("Br", "C")}
    # The caller's molecules keep their atom maps, properties and graph.
    assert Chem.MolToSmiles(reactant) == reactant_smiles
    assert Chem.MolToSmiles(product) == product_smiles
    assert reactant.GetAtomWithIdx(0).GetAtomMapNum() == 7
    assert product.GetAtomWithIdx(0).GetAtomMapNum() == 9
    assert reactant.GetProp("caller_tag") == "keep-me"
    assert reactant.GetNumAtoms() == reactant_atom_count
    assert product.GetNumAtoms() == product_atom_count
    # Output SMILES are canonical, map-free copies (never the caller's object).
    assert ":" not in result["reaction_smiles"]
    assert result["reactants"] == [Chem.MolToSmiles(Chem.MolFromSmiles("c1ccccc1Br"))]


def test_retro_analysis_does_not_modify_mol_inputs():
    completed = chem.complete_isoxazoline(NITRONE_ISOXAZOLINE)
    reactant_mols = [Chem.MolFromSmiles(smi) for smi in completed["structure"]["reactants"]]
    product_mol = Chem.MolFromSmiles(completed["structure"]["products"][0])
    product_mol.SetProp("keep", "yes")
    before = [Chem.MolToSmiles(mol) for mol in reactant_mols] + [Chem.MolToSmiles(product_mol)]

    result = chem.analyze_reaction_general(reactant_mols, product_mol)
    assert result["mapping_source"] == "retro_template"
    after = [Chem.MolToSmiles(mol) for mol in reactant_mols] + [Chem.MolToSmiles(product_mol)]
    assert before == after
    assert product_mol.GetProp("keep") == "yes"
