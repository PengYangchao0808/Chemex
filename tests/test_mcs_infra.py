"""Read-only performance probe invariants. Timings are intentionally not asserted."""

from types import SimpleNamespace

import pytest
from rdkit import Chem

from chemex.benchmarks import mcs_infra as bench


pinned = pytest.mark.skipif(
    bench.rdBase.rdkitVersion != bench.VERSION,
    reason="probe is specific to the pinned release",
)


def pair(a, b):
    return ("fixture", "test", "case", a, b)


def test_unknown_release_and_unsupported_inputs_are_not_pruned(monkeypatch):
    q, t = map(Chem.MolFromSmiles, ("C1=CCCCC1", "C1CCCCCC1"))
    monkeypatch.setattr(bench, "VERSION", bench.rdBase.rdkitVersion)
    for bad in ("*C1CCCCCC1", "[Og].C1CCCCCC1", "C1CCCCCC1~C"):
        assert bench.exclusion([q, Chem.MolFromSmiles(bad)]) == (None, set())
    monkeypatch.setattr(bench, "VERSION", "unsupported")
    assert bench.exclusion([q, t]) == (None, set())


@pinned
def test_candidate_selection_bond_order_and_no_mutation():
    a, b, c = map(Chem.MolFromSmiles, ("C1=CCCCC1", "C1CCCCCC1", "c1ccccc1"))
    before = [m.ToBinary() for m in (a, b, c)]
    assert bench.exclusion([a, b]) == (0, set(range(6)))
    assert bench.exclusion([b, a]) == (1, set(range(6)))
    assert bench.exclusion([c, b]) == (0, set())  # CompareOrder allows single/aromatic
    assert bench.exclusion([c, a])[0] == 0  # stable tie
    assert [m.ToBinary() for m in (a, b, c)] == before


@pinned
@pytest.mark.parametrize(
    "row,expected_fallback",
    [
        # W2078036401 route-2. FMCS's last-resort single-bond fallback differs from seed growth.
        (
            pair(
                "CC1=CCCC(C)(C)C1C(=O)CC(C)C[N+](=O)[O-]",
                "CC1CC(=O)C2C(C)(C)CCC3CON=C1C32C",
            ),
            True,
        ),
        (pair("CCCC1=CCCCC1", "CCCCC1CCCCCC1"), False),
        (pair("CCCOC1=CCCCC1", "CCCOC1CCCCCC1"), False),
    ],
)
def test_first_match_and_pattern_equal_to_finished_reference(row, expected_fallback):
    a, b = [bench.search((row, mode, 2)) for mode in ("strict", "screen")]
    assert b["excluded"] > 0 and b["fallback"] == expected_fallback
    assert a["state"] == b["state"] == "mapped"
    assert not bench.compare([a], [b])["differences"]


def test_canceled_result_does_not_produce_mapping(monkeypatch):
    partial = SimpleNamespace(canceled=True, numAtoms=2, numBonds=1, smartsString="CC")
    monkeypatch.setattr(bench.rdFMCS, "FindMCS", lambda *_: partial)
    row = pair("CC1=CCCCC1", "CCC1CCCCCC1")
    r = bench.search((row, "screen", 2))
    assert r["state"] == "canceled" and not r["fallback"]
    assert r["mapping"] is None and r["core"] is None
    assert bench.compare([r], [r])["counts"] == {"canceled_to_canceled": 1}


def test_compare_marks_mapping_difference_even_when_size_matches():
    a = bench.search((pair("CCC", "CCCC"), "strict", 1))
    b = dict(a, mapping=list(reversed(a["mapping"])))
    assert bench.compare([a], [b])["differences"][0]["fields"] == ["mapping"]
    with pytest.raises(ValueError):
        bench.compare([a], [dict(a, key="wrong")])
    with pytest.raises(ValueError):
        bench.params(0)


def test_inclusion_only_looks_at_specified_substrate_atoms():
    row = pair("C/C=C/[C@H](F)C", "CCC")
    assert bench.coverage(row, {"mapping": [(1, 0)]}) == dict(
        required_atoms=3, included_atoms=1
    )
    result = bench.search((pair("CCC", "N"), "strict", 2))
    assert result["state"] == "no_match" and result["mapping"] is None
