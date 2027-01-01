"""Cross-check host verification against the actual shared endpoint implementation."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from chemex.engine import host_verify, step_tools as st
from chemex.tools import mcs_solver as solver


def run(root, *items, **kw):
    return host_verify.run("verify-batch", dict(items=items and list(items) or [], workers=1, **kw), root)


def test_two_slots_and_shared_mapping(tmp_path):
    one = dict(reactants=["CC#[N+][O-]", "C=C"], products=["CC1=NOCC1", "CC1=NOCC1"],
               reaction_type="[3+2]")
    bad = dict(prev_smiles="not_smiles", next_smiles="CO")
    cold = run(tmp_path, one, bad, None)
    warm = run(tmp_path, one, bad, None)
    assert cold["handle"] == warm["handle"] and cold["failed"] == 2
    row = cold["results"][0]
    assert len(row["checks"]) == 2 and row["all_centers_exact"]
    assert "MULTI_PRODUCT_UNSPLIT" in row["pass2_triggers"]
    check = row["checks"][0]
    assert check["center"] == check["step"]["reaction_center"]
    assert check["center"]["representative_smiles"]
    assert check["step"] == st.step_verify(dict(prev="CC#[N+][O-].C=C", next="CC1=NOCC1", reaction_type="[3+2]"))
    assert cold["unique_pairs"] == 2 and warm["hits"] >= 1
    page = host_verify.run("verify-batch", dict(handle=warm["handle"], offset=1, limit=1), tmp_path)
    assert page["next_offset"] == 2 and len(page["results"]) == 1


def test_mass_and_pass2_and_negative(tmp_path):
    result = run(tmp_path,
                 dict(prev="CC=O", next="CCO", reaction_type="reduction",
                      conditions={"conditions_raw": "NaBH4 then acid"},
                      hrms={"observed_mz": 80, "adduct": "[M+H]+"}),
                 dict(reactants=["CC=O"], products=[], outcome="not_formed"),
                 dict(reactants=["CC=O"], products=[], outcome="formed"))
    a, b, c = result["results"]
    assert set(a["pass2_triggers"]) >= {"MULTISTEP_COLLAPSED", "HRMS_MISMATCH"}
    assert not b["checks"] and not b["passed"] and not b["pass2_triggers"]
    assert "INCOMPLETE_STRUCTURE" in c["pass2_triggers"]


@pytest.mark.parametrize("command", ["verify-batch", "diff-endpoints"])
def test_retry_isolated(tmp_path, monkeypatch, command):
    original = solver.solve
    monkeypatch.setattr(solver, "solve", lambda job: solver.Result("canceled"))
    payload = dict(items=[dict(prev="C[C@H](O)CC", next="C[C@H](O)CCC")], workers=1)
    a = host_verify.run(command, payload, tmp_path)
    key, = a["pending_keys"]
    monkeypatch.setattr(solver, "solve", original)
    deep = host_verify.run("mcs-retry", dict(pending_key=key, workers=1, timeout=5), tmp_path)
    assert deep["results"][0]["solver"] == "completed"
    b = host_verify.run(command, payload, tmp_path)
    assert b["pending_keys"] == [key] and b["handle"] == a["handle"]
    bad = host_verify.run("mcs-retry", dict(pending_key="../bogus"), tmp_path)
    assert bad["failed"] == 1


def test_retry_warns_above_30s_and_escalates_canceled(tmp_path, monkeypatch):
    monkeypatch.setattr(solver, "solve", lambda job: solver.Result("canceled"))
    payload = dict(items=[dict(prev="C[C@H](O)CC", next="C[C@H](O)CCC")], workers=1)
    a = host_verify.run("verify-batch", payload, tmp_path)
    key, = a["pending_keys"]
    deep = host_verify.run("mcs-retry", dict(pending_key=key, workers=1, timeout=45), tmp_path)
    assert "deep_mcs_timeout_exceeds_recommended_30s" in deep["warnings"]
    assert deep["results"][0]["recommended_action"] == "manual_review_queue"


def test_missing_ambiguous_and_valid_slots(tmp_path):
    a = run(tmp_path, dict(reactants=["C=O"], products=["CO", "CO"], hrms={"observed_mz":33}),
            dict(reactants=["C=O"], products=["CO"], hrms={"observed_mz":33.03349, "adduct":"[M+H]+"}))
    assert a["failed"] == 1 and a["results"][1]["hrms"][0]["status"] == "MATCH"


def test_parallel_batches_and_handles(tmp_path):
    def verify(_):
        return run(tmp_path, dict(prev="C[C@H](O)CC", next="C[C@@H](O)CC"))["handle"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert len(set(pool.map(verify, [1, 2]))) == 1
    with pytest.raises(ValueError):
        host_verify.run("verify-batch", {"handle": "../bad"}, tmp_path)

