from __future__ import annotations

import subprocess
import sys
from collections import Counter
from pathlib import Path

from rdkit import Chem
from rdkit.Chem import rdChemReactions

from chemex import chem, legacy

WORKSPACE = Path(__file__).resolve().parents[3]

NITRONE_4_ISOXAZOLINE = "CC(C)(C)C[C@H]1C(C(=O)N2CCOC2=O)=C(c2ccccc2)ON1Cc1ccccc1"
NITRONE_ISOXAZOLIDINE = "CC1(C)CN(c2ccccc2)OC1c1ccccc1"
NITRILE_OXIDE_2_ISOXAZOLINE = "CC1=NOC(C1)c1ccccc1"
NITRILE_OXIDE_ISOXAZOLE = "c1ccc(-c2cc(-c3ccccc3)on2)cc1"

NITRILE_OXIDE_SMARTS = Chem.MolFromSmarts("[O-][N+]#[C]")
ALKENE_SMARTS = Chem.MolFromSmarts("[C]=[C]")
ALKYNE_SMARTS = Chem.MolFromSmarts("[C]#[C]")


def _canonical(smiles: str) -> str:
    mol = Chem.MolFromSmiles(smiles)
    assert mol is not None, smiles
    return Chem.MolToSmiles(mol, isomericSmiles=True)


def _atom_counts(smiles: str) -> Counter:
    mol = Chem.AddHs(Chem.MolFromSmiles(smiles))
    return Counter(atom.GetSymbol() for atom in mol.GetAtoms())


def _assert_reaction_smiles_parses(completed: dict) -> tuple:
    structure = completed["structure"]
    reaction_smiles = structure["reaction_smiles"]
    assert reaction_smiles.count(">>") == 1
    reaction = rdChemReactions.ReactionFromSmarts(reaction_smiles, useSmiles=True)
    assert reaction is not None
    assert reaction.GetNumReactantTemplates() == len(structure["reactants"]) == 2
    assert reaction.GetNumProductTemplates() == 1
    left, right = reaction_smiles.split(">>")
    assert left.split(".") == structure["reactants"]
    assert right == structure["products"][0]
    assert Chem.MolToSmiles(reaction.GetProductTemplate(0), isomericSmiles=True) == right
    return reaction, reaction_smiles


def test_complete_isoxazoline_keeps_nitrone_alkyne_behaviour():
    completed = chem.complete_isoxazoline(NITRONE_4_ISOXAZOLINE)
    assert completed and completed["partner"] == "alkyne" and completed["ambiguous"] is False
    assert completed["match_count"] == 1 and completed["dipole"] == "nitrone"
    structure = completed["structure"]
    assert structure["dipole_class"] == "nitrone (RDKit retro-[3+2] template)"
    assert structure["dipolarophile_class"] == "alkyne (RDKit retro-[3+2] template)"
    assert completed["analysis"]["formed_ring_sizes"] == [5]
    assert completed["analysis"]["target_carbocycle_sizes"] == []
    assert len(completed["analysis"]["formed_bonds"]) == 2
    assert len(completed["analysis"]["broken_bonds"]) == 2
    assert "RING_ASSIGNMENT_AUTO_DERIVED" in completed["flags"]
    _assert_reaction_smiles_parses(completed)
    assert _canonical(structure["products"][0]) == _canonical(NITRONE_4_ISOXAZOLINE)


def test_complete_isoxazoline_keeps_nitrone_alkene_behaviour():
    completed = chem.complete_isoxazoline(NITRONE_ISOXAZOLIDINE)
    assert completed and completed["partner"] == "alkene" and completed["ambiguous"] is False
    assert completed["structure"]["dipole_class"].startswith("nitrone")
    assert completed["dipole"] == "nitrone"
    assert completed["analysis"]["formed_ring_sizes"] == [5]
    assert len(completed["analysis"]["formed_bonds"]) == 2
    assert len(completed["analysis"]["broken_bonds"]) == 2
    _assert_reaction_smiles_parses(completed)


def test_complete_nitrile_oxide_2_isoxazoline_retro_to_nitrile_oxide_plus_alkene():
    completed = chem.complete_nitrile_oxide(NITRILE_OXIDE_2_ISOXAZOLINE)
    assert completed and completed["partner"] == "alkene" and completed["ambiguous"] is False
    assert completed["match_count"] == 1 and completed["dipole"] == "nitrile_oxide"
    structure = completed["structure"]
    assert structure["dipole_class"] == "nitrile_oxide (RDKit retro-[3+2] template)"
    assert structure["dipolarophile_class"] == "alkene (RDKit retro-[3+2] template)"
    assert structure["reaction_smiles"] == "CC#[N+][O-].C=Cc1ccccc1>>CC1=NOC(c2ccccc2)C1"
    reaction, _ = _assert_reaction_smiles_parses(completed)
    reactants = [Chem.MolFromSmiles(smiles) for smiles in structure["reactants"]]
    assert sum(mol.HasSubstructMatch(NITRILE_OXIDE_SMARTS) for mol in reactants) == 1
    assert sum(mol.HasSubstructMatch(ALKENE_SMARTS) for mol in reactants) == 1
    assert not any(mol.HasSubstructMatch(ALKYNE_SMARTS) for mol in reactants)
    # Retro [3+2]: the two new ring bonds appear as formed bonds; the C#N and C=C
    # dipolarophile bonds are order-reduced back to N=C and C-C in the product.
    assert len(structure["formed_bonds"]) == 2 and len(structure["broken_bonds"]) == 2
    assert all(bond["order"] == 1 for bond in structure["formed_bonds"])
    assert sorted((bond["from_order"], bond["to_order"]) for bond in structure["broken_bonds"]) == [(2, 1), (3, 2)]
    assert structure["formed_ring_sizes"] == [5] and structure["target_carbocycle_sizes"] == []
    assert completed["analysis"]["new_rings"] == [{"size": 5, "elements": ["C", "C", "C", "N", "O"]}]
    assert _canonical(structure["products"][0]) == _canonical(NITRILE_OXIDE_2_ISOXAZOLINE)
    assert reaction.GetNumProductTemplates() == 1
    assert chem.complete_nitrile_oxide(NITRILE_OXIDE_2_ISOXAZOLINE) == completed


def test_complete_nitrile_oxide_aromatic_isoxazole_retro_to_nitrile_oxide_plus_alkyne():
    completed = chem.complete_nitrile_oxide(NITRILE_OXIDE_ISOXAZOLE)
    assert completed and completed["partner"] == "alkyne" and completed["ambiguous"] is False
    assert completed["match_count"] == 1 and completed["dipole"] == "nitrile_oxide"
    structure = completed["structure"]
    assert structure["dipole_class"] == "nitrile_oxide (RDKit retro-[3+2] template)"
    assert structure["dipolarophile_class"] == "alkyne (RDKit retro-[3+2] template)"
    assert structure["reaction_smiles"] == ("[O-][N+]#Cc1ccccc1.C#Cc1ccccc1>>"
                                               "c1ccc(-c2cc(-c3ccccc3)on2)cc1")
    _assert_reaction_smiles_parses(completed)
    reactants = [Chem.MolFromSmiles(smiles) for smiles in structure["reactants"]]
    assert sum(mol.HasSubstructMatch(NITRILE_OXIDE_SMARTS) for mol in reactants) == 1
    assert sum(mol.HasSubstructMatch(ALKYNE_SMARTS) for mol in reactants) == 1
    assert not any(mol.HasSubstructMatch(ALKENE_SMARTS) for mol in reactants)
    assert len(structure["formed_bonds"]) == 2 and len(structure["broken_bonds"]) == 2
    # Both the nitrile-oxide C#N and the alkyne C#C are reduced to double bonds in
    # the aromatic isoxazole; the two new sigma bonds are the formed ring bonds.
    assert sorted((bond["from_order"], bond["to_order"]) for bond in structure["broken_bonds"]) == [(3, 2), (3, 2)]
    assert sorted(bond["symbols"] for bond in structure["formed_bonds"]) == [["C", "C"], ["C", "O"]]
    assert structure["formed_ring_sizes"] == [5] and structure["target_carbocycle_sizes"] == []
    assert _canonical(structure["products"][0]) == _canonical(NITRILE_OXIDE_ISOXAZOLE)
    # RDKit canonicalises the aromatic isoxazole back to its aromatic SMILES.
    assert _canonical(structure["products"][0]) == "c1ccc(-c2cc(-c3ccccc3)on2)cc1"


def test_nitrile_oxide_retro_reactions_conserve_formula_and_keep_rdkit_roundtrip():
    for product in (NITRILE_OXIDE_2_ISOXAZOLINE, NITRILE_OXIDE_ISOXAZOLE):
        completed = chem.complete_nitrile_oxide(product)
        assert completed
        structure = completed["structure"]
        assert _canonical(structure["products"][0]) == _canonical(product)
        assert Chem.MolToSmiles(Chem.MolFromSmiles(structure["products"][0])) == structure["products"][0]
        total = Counter()
        for smiles in structure["reactants"]:
            total += _atom_counts(smiles)
        assert total == _atom_counts(structure["products"][0])
        # A [3+2] cycloaddition is atom-conserving and forms exactly one five-membered ring.
        assert structure["formed_ring_sizes"] == [5]
        assert all(len(bond["atoms"]) == 2 for bond in structure["formed_bonds"] + structure["broken_bonds"])


def test_aromatic_isoxazole_input_forms_are_equivalent():
    # Aromatic SMILES written in either orientation, and the Kekule form, all
    # resolve to the same nitrile-oxide + alkyne retro disconnection.
    for smiles in ("c1ccno1", "c1ccon1", "O1N=C(c2ccccc2)C=C1"):
        completed = chem.complete_nitrile_oxide(smiles)
        assert completed and completed["partner"] == "alkyne"
        assert completed["structure"]["dipole_class"].startswith("nitrile_oxide")
        assert completed["analysis"]["formed_ring_sizes"] == [5]
        assert len(completed["analysis"]["broken_bonds"]) == 2
        assert all(bond["from_order"] == 3 and bond["to_order"] == 2
                   for bond in completed["analysis"]["broken_bonds"])
        _assert_reaction_smiles_parses(completed)


def test_complete_nitrile_oxide_tethered_cycloadduct_uses_single_reactant_branch():
    completed = chem.complete_nitrile_oxide("O1N=C2CCCC2C1")
    assert completed and completed["partner"] == "alkene"
    structure = completed["structure"]
    assert len(structure["reactants"]) == 1
    assert structure["reactants"][0] == "C=CCCCC#[N+][O-]"
    tethered = Chem.MolFromSmiles(structure["reactants"][0])
    assert tethered.HasSubstructMatch(NITRILE_OXIDE_SMARTS)
    assert tethered.HasSubstructMatch(ALKENE_SMARTS)
    reaction_smiles = structure["reaction_smiles"]
    assert reaction_smiles == "C=CCCCC#[N+][O-]>>C1CC2=NOCC2C1"
    reaction = rdChemReactions.ReactionFromSmarts(reaction_smiles, useSmiles=True)
    assert reaction is not None and reaction.GetNumReactantTemplates() == 1
    assert _canonical(structure["products"][0]) == _canonical("O1N=C2CCCC2C1")
    assert len(structure["formed_bonds"]) == 2 and len(structure["broken_bonds"]) == 2
    # Cutting the two ring bonds leaves the tether connected; both the isoxazoline
    # heterocycle and the tether-closed carbocycle are therefore new rings.
    assert structure["formed_ring_sizes"] == [5] and structure["target_carbocycle_sizes"] == [5]
    assert sorted((ring["size"], ring["elements"]) for ring in completed["analysis"]["new_rings"]) == [
        (5, ["C", "C", "C", "C", "C"]), (5, ["C", "C", "C", "N", "O"]),
    ]


def test_dipole_class_is_dynamic_and_the_two_retro_paths_are_exclusive():
    nitrone = chem.complete_isoxazoline(NITRONE_4_ISOXAZOLINE)
    no_alkene = chem.complete_nitrile_oxide(NITRILE_OXIDE_2_ISOXAZOLINE)
    no_alkyne = chem.complete_nitrile_oxide(NITRILE_OXIDE_ISOXAZOLE)
    assert nitrone["structure"]["dipole_class"] == "nitrone (RDKit retro-[3+2] template)"
    assert no_alkene["structure"]["dipole_class"] == "nitrile_oxide (RDKit retro-[3+2] template)"
    assert no_alkyne["structure"]["dipole_class"] == "nitrile_oxide (RDKit retro-[3+2] template)"
    # The nitrone template must not be silently reused for nitrile-oxide products.
    assert chem.complete_isoxazoline(NITRILE_OXIDE_2_ISOXAZOLINE) is None
    assert chem.complete_isoxazoline(NITRILE_OXIDE_ISOXAZOLE) is None
    assert chem.complete_nitrile_oxide(NITRONE_4_ISOXAZOLINE) is None
    assert chem.complete_nitrile_oxide(NITRONE_ISOXAZOLIDINE) is None
    assert chem.complete_nitrile_oxide("CCO") is None
    assert chem.complete_nitrile_oxide("") is None
    assert chem.complete_isoxazoline("CCO") is None


def test_analyse_reaction_supports_both_dipole_classes_without_breaking_nitrone():
    nitrone = chem.complete_isoxazoline(NITRONE_4_ISOXAZOLINE)
    nitrone_auto = chem.analyse_reaction(nitrone["structure"]["reaction_smiles"])
    assert nitrone_auto is not None
    assert nitrone_auto["method"] == "rdkit_graph_template_alkyne"
    assert nitrone_auto["dipole_class"] == "nitrone (RDKit retro-[3+2] template)"
    assert nitrone_auto["formed_ring_sizes"] == [5]
    assert nitrone_auto["flags"] == nitrone["flags"]
    for product in (NITRILE_OXIDE_2_ISOXAZOLINE, NITRILE_OXIDE_ISOXAZOLE):
        completed = chem.complete_nitrile_oxide(product)
        auto = chem.analyse_reaction(completed["structure"]["reaction_smiles"])
        assert auto is not None
        assert auto["method"] == "rdkit_graph_template_" + completed["partner"]
        assert auto["dipole_class"] == completed["structure"]["dipole_class"]
        assert auto["formed_ring_sizes"] == [5]
        assert len(auto["formed_bonds"]) == 2 and len(auto["broken_bonds"]) == 2
        assert auto["ring_assignment"].startswith("RDKit retro-[3+2] graph mapping (")
        assert "RING_ASSIGNMENT_AUTO_DERIVED" in auto["flags"]
    assert chem.analyse_reaction("CCO>>CC=O") is None
    assert chem.analyse_reaction("CC>>CCO>>CC=O") is None
    assert chem.analyse_reaction("CCO") is None
    assert chem.analyse_reaction(None) is None


def test_legacy_chemdata_modules_are_lazy_and_exposed():
    code = ("import sys\n"
            "import chemex.legacy as legacy\n"
            "assert 'rgroup' not in sys.modules and 'reconstruct' not in sys.modules and 'attachment' not in sys.modules\n"
            "assert callable(legacy.rgroup.expand) and callable(legacy.rgroup.assemble_sites) and callable(legacy.rgroup.roundtrip)\n"
            "assert 'rgroup' in sys.modules and 'attachment' in sys.modules\n"
            "assert legacy.scripts().rgroup is legacy.rgroup\n"
            "assert legacy.reconstruct is legacy.scripts().reconstruct\n")
    result = subprocess.run([sys.executable, "-c", code], cwd=str(WORKSPACE), capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    scripts = legacy.scripts()
    assert scripts.rgroup is legacy.rgroup and scripts.reconstruct is legacy.reconstruct and scripts.attachment is legacy.attachment
    assert callable(scripts.rgroup.expand) and callable(scripts.rgroup.assemble_sites) and callable(scripts.rgroup.roundtrip)
    assert callable(scripts.reconstruct.assemble) and callable(scripts.attachment.template_info)


def test_legacy_rgroup_expand_wrapper_and_bare_fragment_warning():
    marked = legacy.rgroup_expand("[*:1]c1ccccc1", {"R1": "[*]CC"})
    assert marked["valid"] is True and marked["productSmiles"] == "CCc1ccccc1"
    assert marked["warnings"] == []
    assert legacy.rgroup_expand("[*:1]c1ccccc1", {"R1": "[*]CC"}) == marked
    bare = legacy.rgroup_expand("[*:1]c1ccccc1", {"R1": "CC"})
    assert bare["valid"] is True and bare["productSmiles"] == "CCc1ccccc1"
    assert any(warning.startswith("legacy_bare_fragment_atom0") for warning in bare["warnings"])


def test_legacy_assemble_core_semantic_roundtrip_is_deterministic():
    first = legacy.assemble_core("[*:1]c1ccccc1", {"1": "CC"})
    second = legacy.assemble_core("[*:1]c1ccccc1", {"R1": "CC"})
    assert first["valid"] is True and first["status"] == "ok"
    assert first["product_smiles"] == second["product_smiles"] == "CCc1ccccc1"
    assert first["canonical_smiles"] == "CCc1ccccc1"
    assert first["rdkit_roundtrip"] is True and first["consistent"] is True
    assert first["ambiguous"] is False and first["problems"] == []
    assert first["site_groups"] == {0: {"smiles": "CC", "attachAtom": 0}}
    assert first["binding"]["status"] == "ok" and first["binding"]["assembled"] == "CCc1ccccc1"
    assert first["assembly"]["valid"] is True and first["assembly"]["smiles"] == "CCc1ccccc1"
    assert first["roundtrip"]["consistent"] is True and first["roundtrip"]["status"] == "ok"
    assert first["roundtrip"]["assembled"] == "CCc1ccccc1"
    assert Chem.MolToSmiles(Chem.MolFromSmiles(first["product_smiles"])) == first["canonical_smiles"]
    # Dummy-marked substituents and the unlabelled single-dummy shorthand work too.
    assert legacy.assemble_core("[*:1]c1ccccc1", {"R1": "[*]CC"})["product_smiles"] == "CCc1ccccc1"
    assert legacy.assemble_core("*c1ccccc1", {"R": "CC"})["product_smiles"] == "CCc1ccccc1"


def test_legacy_assemble_core_multisite_bare_substituents_and_key_forms():
    by_label = legacy.assemble_core("[*:1]C(=O)O[*:2]", {"1": "C", "2": "CC"})
    assert by_label["valid"] is True and by_label["product_smiles"] == "CCOC(C)=O"
    assert by_label["rdkit_roundtrip"] is True and by_label["consistent"] is True
    assert set(by_label["site_groups"]) == {0, 4}
    by_site = legacy.assemble_core("[*:1]C(=O)O[*:2]", {"site_0": "C", "site_4": "[*]CC"})
    assert by_site["valid"] is True and by_site["product_smiles"] == "CCOC(C)=O"
    assert by_site["rdkit_roundtrip"] is True and by_site["consistent"] is True
    explicit = legacy.assemble_core("[*:1]c1ccccc1", {"R1": {"smiles": "CCO", "attachAtom": 1}})
    assert explicit["valid"] is True and explicit["product_smiles"] == "CC(O)c1ccccc1"


def test_legacy_assemble_core_ambiguous_bare_fragment_is_not_guessed():
    result = legacy.assemble_core("[*:1]c1ccccc1", {"R1": "CCO"})
    assert result["valid"] is False and result["status"] == "ambiguous" and result["ambiguous"] is True
    assert result["product_smiles"] is None and result["canonical_smiles"] is None
    assert result["rdkit_roundtrip"] is False and result["consistent"] is False
    assert result["expansions"] == ["OCCc1ccccc1"]
    assert result["candidate_products"] == ["CC(O)c1ccccc1", "CCOc1ccccc1", "OCCc1ccccc1"]
    site = result["binding"]["sites"]["site_0"]
    assert site["unique"] is False and len(site["candidates"]) == 3
    assert any("not semantically unique" in problem for problem in result["problems"])


def test_legacy_assemble_core_reports_missing_and_unknown_substituent_keys():
    missing = legacy.assemble_core("[*:1]C(=O)O[*:2]", {"1": "C"})
    assert missing["valid"] is False and missing["status"] == "unusable_substituents"
    assert any("missing substituent" in problem for problem in missing["problems"])
    unknown = legacy.assemble_core("[*:1]c1ccccc1", {"R9": "CC"})
    assert unknown["valid"] is False and "R9" in " ".join(unknown["problems"])
    assert legacy.assemble_core("[*:1]c1ccccc1", {})["valid"] is False
    assert legacy.assemble_core("not-a-smiles", {"1": "CC"})["valid"] is False


def test_legacy_assemble_sites_roundtrip_and_bind_wrappers():
    sites = legacy.rgroup_assemble_sites("[*:1]c1ccccc1", {0: "[*]CC"})
    assert sites["valid"] is True and sites["smiles"] == "CCc1ccccc1"
    roundtrip = legacy.rgroup_roundtrip("[*:1]c1ccccc1", {0: "[*]CC"})
    assert roundtrip["consistent"] is True and roundtrip["status"] == "ok"
    assert roundtrip["assembled"] == "CCc1ccccc1"
    bound = legacy.rgroup_bind_sites("[*:1]C(=O)O[*:2]", {"R1": "C", "R2": "CC"})
    assert bound["status"] == "ok" and bound["ambiguous"] is False
    assert bound["assembled"] == "CCOC(C)=O"
    ambiguous = legacy.rgroup_bind_sites("[*:1]c1ccccc1", {"R1": "CCO"})
    assert ambiguous["status"] == "ambiguous" and ambiguous["ambiguous"] is True


def test_legacy_reconstruct_assemble_markush_reaction_template():
    template = {"reactants": ["[*:1]C(=O)O"], "products": ["[*:1]C(=O)OC"]}
    result = legacy.reconstruct_assemble(template, {"1": "c1ccccc1"})
    assert result["valid"] is True and result["problems"] == []
    assert result["reactants"] == ["O=C(O)c1ccccc1"]
    assert result["products"] == ["COC(=O)c1ccccc1"]
    assert result["reactionSmiles"] == "O=C(O)c1ccccc1>>COC(=O)c1ccccc1"
    assert legacy.reconstruct_assemble(template, {"1": "c1ccccc1"}) == result
