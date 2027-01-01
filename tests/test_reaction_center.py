from types import SimpleNamespace
import pytest
from rdkit import Chem
from chemex.engine import reaction_center as rc, step_tools as st, mcs_batch
from chemex.tools import mapping, mcs_solver


@pytest.mark.parametrize(
    "left,right,family",
    [
        ("C[N+]([O-])=C.C=C", "CN1OCCC1", "nitrone"),
        ("C[N+]([O-])=C.C#C", "CN1OC=CC1", "nitrone"),
        ("CC#[N+][O-].C=C", "CC1=NOCC1", "nitrile_oxide"),
        ("CC#[N+][O-].C#C", "Cc1nocc1", "nitrile_oxide"),
        ("C=CCC[N+]([O-])=C", "C12CON(CC1)C2", "nitrone"),
    ],
)
def test_exact_edits(left, right, family):
    c = rc.identify(left, right)
    assert c.status == "exact" and c.family == family
    assert len(c.formed) == len(c.reactant_changes) == 2
    for m in c.maps:
        assert sorted(m) == list(range(Chem.MolFromSmiles(left).GetNumAtoms()))
    assert (
        rc.identify(
            Chem.MolToSmiles(Chem.MolFromSmiles(left), doRandom=True, canonical=False), right
        ).status
        == "exact"
    )


@pytest.mark.parametrize(
    "right,status",
    [
        ("C[C@H](F)CN1O[C@H](C)[C@H](C)C1", "pass"),
        ("C[C@@H](F)CN1O[C@H](C)[C@H](C)C1", "fail"),
        ("CC(F)CN1O[C@H](C)[C@H](C)C1", "pending"),
    ],
)
def test_remote_center_survives_double_bond_consumption(right, status, monkeypatch):
    item = dict(prev="C[C@H](F)C[N+]([O-])=C.C/C=C/C", next=right, reaction_type="cycloaddition")
    monkeypatch.setattr(mcs_solver, "solve", lambda *_: pytest.fail("unexpected fallback"))
    assert st.step_request(item) is None
    sv = st.step_verify(item)
    layer = sv["layers"]["stereo_lock"]
    assert layer["status"] == status and len(layer["consumed_stereo_bonds"]) == 1
    assert layer["protected_sites"] == 1 and layer["mcs_atoms"] == 0
    assert sv["passed"] == (status == "pass")


def test_symmetry_only_consensus_atoms_and_product_review():
    left, r = "C[N+]([O-])=C.C/C=C/C", "CN1OC(C)C(C)C1"
    result = st.step_verify(dict(prev=left, next=r))
    c = result["reaction_center"]
    assert c["embeddings"] == 2 and c["mapped_atom_count"] < 8
    assert result["layers"]["stereo_lock"]["status"] == "not_applicable"
    assert st.evaluate_pass2_triggers(product_smiles_list=[r], step_verify_result=result)[
        "requires_stereo_pass2"
    ]


@pytest.mark.parametrize(
    "p", ["CN1OC[13CH2]C1", "CN1OCCC1.C", "CN1OCCC1.CN1OCCC1", "CN1COCC1", "C[N+]1([O-])CCC1"]
)
def test_no_spurious_exemption(p):
    assert rc.identify("C[N+]([O-])=C.C=C", p).status != "exact"


def test_generic_mcs_partial_rejected(monkeypatch):
    monkeypatch.setattr(
        mapping.rdFMCS,
        "FindMCS",
        lambda *a, **k: SimpleNamespace(canceled=True, numAtoms=3, numBonds=2, smartsString="CCC"),
    )
    result = mapping._general_mapping([Chem.MolFromSmiles("CCC")], [Chem.MolFromSmiles("CCCC")])
    assert not result["ok"] and result["status"] == "mcs_timeout" and result["mcs_canceled"]
    assert not result["atom_mapping"] and not result["formed_bonds"]


def test_limit_deep_head_of_line_blocking():
    deep = [mcs_solver.Request("CC", "C" * n, 20) for n in range(3, 15)]
    short = mcs_solver.Request("CO", "CO", 2)
    ordered = mcs_batch._ordered(deep + [short])
    assert ordered.index(short) == 2 and set(ordered) == set(deep + [short])


def test_mapped_export_conserves_pairs_without_fabricating_symmetry():
    result = rc.map_reaction("C[N+]([O-])=C.C=C", "CN1OCCC1")
    assert not result["complete_atom_map"]
    a, b = [Chem.MolFromSmiles(x) for x in result["mapped_reaction_smiles"].split(">>")]

    def labels(m):
        return sorted((a.GetAtomMapNum(), a.GetSymbol()) for a in m.GetAtoms() if a.GetAtomMapNum())

    assert labels(a) == labels(b)
    assert len(labels(a)) == result["mapped_atom_count"]
    assert rc.map_reaction("CCC", "CCCC")["mapped_reaction_smiles"] is None
    assert (
        rc.map_reaction("[CH3:6][N+]([O-])=C.C=C", "[CH3:6]N1OCCC1")["export_warning"]
        == "INPUT_ALREADY_NUMBERED"
    )


def test_remote_double_bond_preserved_or_inverted():
    prev = "C/C=C/C[N+]([O-])=C.C=C"
    for prefix, status in [("C/C=C/C", "pass"), ("C/C=C\\C", "fail"), ("CC=CC", "pending")]:
        checked = st.step_verify(dict(prev=prev, next=prefix + "N1OCCC1"))
        assert checked["layers"]["stereo_lock"]["status"] == status


def test_representative_is_one_whole_embedding():
    a, b = "C[N+]([O-])=C.C=C", "CN1OCCC1"
    report = rc.map_reaction(a, b)
    assert tuple(report["representative_indices"]) in rc.identify(a, b).maps
    assert len(report["alternative_targets"]) == 2
    for x in report["representative_smiles"].split(">>"):
        m = Chem.MolFromSmiles(x)
        assert sorted(a.GetAtomMapNum() for a in m.GetAtoms()) == list(range(1, m.GetNumAtoms() + 1))


@pytest.mark.parametrize("family", ["nitrone", "nitrile_oxide"])
def test_named_family_routes_to_exact_rule(family):
    item = dict(
        prev="CC#[N+][O-].C=C" if family == "nitrile_oxide" else "C[N+]([O-])=C.C=C",
        next="CC1=NOCC1" if family == "nitrile_oxide" else "CN1OCCC1",
        reaction_type=family + " [3+2] cycloaddition",
    )
    result = st.step_verify(item, infer_rule=False)
    assert result["reaction_type_recognized"] == "[3+2]"
    assert result["layers"]["formula_rule"]["passed"]
    assert "REACTION_TYPE_RULE_NOT_FOUND" not in result["warnings"]


@pytest.mark.parametrize(
    "left,right,family",
    [
        ("CN=[N+]=[N-].C=C", "CN1N=NCC1", "azide"),
        ("c1ccccc1N=[N+]=[N-].C#CC", "Cc1cn(c2ccccc2)nn1", "azide"),
        ("C[N-][N+]#CC.C=C", "CN1N=C(C)CC1", "nitrile_imine"),
        ("c1ccccc1[N-][N+]#CC.C#CC", "Cc1cc(C)n(-c2ccccc2)n1", "nitrile_imine"),
        ("[CH2-][N+](C)=C.C=CC", "CC1CCN(C)C1", "azomethine_ylide"),
        ("[CH2-][N+](C)=C.C#CC", "CC1=CCN(C)C1", "azomethine_ylide"),
        ("[CH2-][O+]=CC.C=C", "CC1OCCC1", "carbonyl_ylide"),
        ("[CH2-][O+]=CC.C#C", "CC1OCC=C1", "carbonyl_ylide"),
    ],
)
def test_v2_dipole_families_exact_and_order_invariant(left, right, family):
    c = rc.identify(left, right)
    assert c.status == "exact" and c.family == family and c.method == "inverse_32_v2"
    assert len(c.formed) == len(c.reactant_changes) == 2
    sv = st.step_verify(dict(prev=left, next=right, reaction_type="[3+2]"), infer_rule=False)
    assert sv["reaction_center"]["family"] == family
    assert sv["layers"]["formula_rule"]["passed"]
    rand_left = Chem.MolToSmiles(Chem.MolFromSmiles(left), doRandom=True, canonical=False)
    assert rc.identify(rand_left, right).status == "exact"


def test_v2_symmetric_ylide_merges_resonance_and_keeps_consensus_conservative():
    left, right = "[CH2-][N+](C)=C.C=C", "CN1CCCC1"
    c = rc.identify(left, right)
    assert c.status == "exact" and c.family == "azomethine_ylide"
    rep = c.report()
    assert rep["embeddings"] == 4 and rep["mapped_atom_count"] < Chem.MolFromSmiles(left).GetNumAtoms()


def test_v2_azide_preserves_remote_stereocenter():
    left = "C[C@H](F)CN=[N+]=[N-].C=C"
    assert st.step_verify(dict(prev=left, next="C[C@H](F)CN1N=NCC1"))["layers"]["stereo_lock"]["status"] == "pass"
    assert st.step_verify(dict(prev=left, next="C[C@@H](F)CN1N=NCC1"))["layers"]["stereo_lock"]["status"] == "fail"
    assert st.step_verify(dict(prev=left, next="CC(F)CN1N=NCC1"))["layers"]["stereo_lock"]["status"] == "pending"
