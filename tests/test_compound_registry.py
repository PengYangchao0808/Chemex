"""Tests for compound_registry, stereo-safe propagation, multi-product grouping, and parser fixes."""
from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path

import pytest

from chemex import paths
from chemex.workbench import (
    compound_registry as creg,
    condition_parser as cparse,
    editor,
    v23_adapter,
    v23_groups,
    v23_review,
)


def test_normalize_compound_label_strips_salts_preserves_stereo_prefixes():
    assert creg.normalize_compound_label("18b•HCl") == ("18b", "HCl")
    assert creg.normalize_compound_label("18b.HCl") == ("18b", "HCl")
    assert creg.normalize_compound_label("T3-3 → 18b") == ("18b", "")
    assert creg.normalize_compound_label("trans-3a.TFA") == ("trans-3a", "TFA")
    assert creg.normalize_compound_label("cis-3a.HCl") == ("cis-3a", "HCl")
    assert creg.normalize_compound_label("cis-3a")[0] != creg.normalize_compound_label("trans-3a")[0]
    assert creg.normalize_compound_label("(+)-4a")[0] != creg.normalize_compound_label("(-)-4a")[0]
    assert creg.normalize_compound_label("ent-5a")[0] != creg.normalize_compound_label("5a")[0]


def test_condition_parser_locant_commas_pyridine_and_series_range():
    c1 = cparse.parse_reaction_steps("TFA, paraformaldehyde; 2,6-lutidine 2 (eq), CH3CN, 80 °C")["conditions"]
    assert c1["solvent"] == "CH3CN"
    assert c1["temperature_c"] == 80
    assert "2,6-lutidine 2 (eq)" in c1["reagents"]
    assert "2" not in c1["reagents"]

    c2 = cparse.parse_reaction_steps("TFA, paraformaldehyde; pyridine (eq), pyridine, 80 °C")["conditions"]
    assert c2["solvent"] == "pyridine"
    assert "pyridine (eq)" in c2["reagents"]

    c3 = cparse.parse_reaction_steps("rt, 1 h–2 d (series); Pd/C H2 t-BuOH H2O")["conditions"]
    assert c3["solvent"] == "t-BuOH-H2O"
    assert c3["temperature_c"] == "r.t."
    assert c3["time_h"] == 1
    assert c3["atmosphere"] == "H2"
    assert c3["reagents"] == ["Pd/C"]


def test_stereo_propagation_salt_preservation_and_diastereomer_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    creg.invalidate_registry_cache()
    store = tmp_path / "v23_reg"
    store.mkdir()

    # Exact diastereomer/flat molecules: cis- vs trans- share parent_ik14!
    trans_smi = "C[C@H](O)[C@H](C)F"
    cis_smi = "C[C@H](O)[C@@H](C)F"
    flat_smi = "CC(O)C(C)F"
    flat_hcl = "CC(O)C(C)F.Cl"
    trans_hcl = "C[C@H](O)[C@H](C)F.Cl"

    records = [
        {
            "record_key": "P:T1-1", "paper_id": "P", "unit_id": "T1-1", "group": "T1",
            "label": "T1-1 → trans-3a", "record_tier": "primary_scope", "light": "GREEN",
            "product_smiles": trans_smi, "yield_raw": "90%", "outcome": "formed",
            "visual_review": {"status": "PASS", "stereo_scope": "relative"},
        },
        {
            "record_key": "P:T5-1", "paper_id": "P", "unit_id": "T5-1", "group": "T5",
            "label": "T5-1 → 20a", "record_tier": "primary_scope", "light": "GREEN",
            "product_smiles": "CCC", "yield_raw": "97%", "outcome": "formed",
            "visual_review": {"status": "PASS", "stereo_scope": "relative"},
        },
        {
            "record_key": "P:T5-2", "paper_id": "P", "unit_id": "T5-2", "group": "T5",
            "label": "T5-2 → 21a", "record_tier": "primary_scope", "light": "GREEN",
            "product_smiles": "CCCC", "yield_raw": "86%", "outcome": "formed",
            "visual_review": {"status": "PASS", "stereo_scope": "relative"},
        },
        # Empty-product negative entry + reversed multi-product pair
        {
            "record_key": "P:T2-1", "paper_id": "P", "unit_id": "T2-1", "group": "T2",
            "label": "T2-1 → 3b", "record_tier": "negative_outcome", "light": "GREEN",
            "product_smiles": "", "yield_raw": "<1%", "selectivity_raw": "nd cis:trans", "outcome": "not_formed",
            "visual_review": {"status": "PASS", "stereo_scope": "relative"},
        },
        {
            "record_key": "P:T2-2", "paper_id": "P", "unit_id": "T2-2", "group": "T2",
            "label": "T2-2 → 3b", "record_tier": "condition_screening", "light": "GREEN",
            "product_smiles": trans_smi, "yield_raw": "80%", "selectivity_raw": "90:10 cis:trans", "outcome": "formed",
            "isomer_split": {"products": [{"label": "cis-3b", "smiles": trans_smi}, {"label": "trans-3b", "smiles": cis_smi}]},
            "visual_review": {"status": "PASS", "stereo_scope": "relative"},
        },
        {
            "record_key": "P:T2-10", "paper_id": "P", "unit_id": "T2-10", "group": "T2",
            "label": "T2-10 → 3b", "record_tier": "condition_screening", "light": "GREEN",
            "product_smiles": cis_smi, "yield_raw": "60%", "selectivity_raw": "15:85 cis:trans", "outcome": "formed",
            "isomer_split": {"products": [{"label": "trans-3b", "smiles": cis_smi}, {"label": "cis-3b", "smiles": trans_smi}]},
            "visual_review": {"status": "PASS", "stereo_scope": "relative"},
        },
    ]
    (store / v23_review.RECORDS_FILENAME).write_text(json.dumps(records), encoding="utf-8")
    (store / v23_review.BLIND_FILENAME).write_text(json.dumps({"record_keys": []}), encoding="utf-8")
    (store / v23_review.VERDICTS_FILENAME).write_text("{}\n", encoding="utf-8")

    pilot_map = {
        "T1-1": {"id": "T1-1", "step": 1, "reactants": [{"label": "sub", "smiles": "CC=O"}]},
        "T5-1": {"id": "T5-1", "step": 1, "reactants": [{"label": "trans-3a.HCl", "smiles": flat_hcl}]},
        "T5-2": {"id": "T5-2", "step": 1, "reactants": [{"label": "cis-3a.HCl", "smiles": flat_hcl}]},
        "T2-1": {"id": "T2-1", "step": 1, "reactants": [{"label": "sub2", "smiles": "CCC=O"}]},
        "T2-2": {"id": "T2-2", "step": 1, "reactants": [{"label": "sub2", "smiles": "CCC=O"}]},
        "T2-10": {"id": "T2-10", "step": 1, "reactants": [{"label": "sub2", "smiles": "CCC=O"}]},
    }
    monkeypatch.setattr(creg, "_load_pilot_items", lambda _pid: pilot_map)
    monkeypatch.setattr(v23_adapter, "_load_pilot_items", lambda _pid: pilot_map)

    # trans-3a.HCl inherits stereo + preserves .Cl counterion!
    d_t51 = v23_adapter.build_v23_reaction_detail(store, "P:T5-1")
    rxn_51 = d_t51["payload"]["structure"]["reaction_smiles"]
    assert ".Cl>>" in rxn_51
    assert creg.analyze_smiles(rxn_51.split(">>")[0])["full_ik"] == creg.analyze_smiles(trans_hcl)["full_ik"]
    assert d_t51["v23_meta"]["compound_refs"][0]["inherited_from"] == "P:T1-1"

    # cis-3a.HCl MUST NOT inherit trans-3a!
    d_t52 = v23_adapter.build_v23_reaction_detail(store, "P:T5-2")
    r_smi_52 = d_t52["payload"]["structure"]["reactants"][0]
    assert creg.analyze_smiles(r_smi_52)["assigned_centers"] == 0

    # Grouping merges T2-1 (empty) + T2-2 (90:10) + T2-10 (15:85 reversed!) in natural order
    gdata = v23_groups.build_v23_groups(store, subset="all")
    t2 = next(g for g in gdata["groups"] if "T2" in g["groups"])
    assert [r["unit_id"] for r in t2["rows"]] == ["T2-1", "T2-2", "T2-10"]
    assert t2["has_selectivity"] is True
    assert t2["selectivity_header"] == "cis:trans"
    # T2-1 (nd) MUST NOT be marked inverted!
    row_by_u = {r["unit_id"]: r for r in t2["rows"]}
    assert row_by_u["T2-1"]["is_ratio_inverted"] is False
    # Empty-product T2-1 inherits full multi-product scheme from T2
    d_t21 = v23_adapter.build_v23_reaction_detail(store, "P:T2-1")
    assert d_t21["v23_meta"]["inherited_group_scheme"] is True
    assert len(d_t21["payload"]["structure"]["products"]) == 2

    # Sync compound API propagates updated trans-3a SMILES to T5-1 strictly inside verdicts JSON
    server, info = editor.make_server(paths.ROOT / "data" / "reactions", port=0, v23_dir=store)
    port = info["port"]
    t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        reg_json = json.loads(urllib.request.urlopen(f"{base}/api/v23/compound-registry?paper=P", timeout=5).read())
        assert reg_json["propagated_count"] >= 1
        # Edit T1-1 to cis_smi -> auto-propagates P:trans-3a to T5-1 on the server!
        p_req = urllib.request.Request(
            f"{base}/api/apply-review-patch",
            data=json.dumps({
                "reaction_id": "P:T1-1",
                "expected_revision": 0,
                "decision": "confirm",
                "changes": {"reaction_smiles": f"CC=O>>{cis_smi}"},
            }).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": base},
            method="POST",
        )
        p_res = json.loads(urllib.request.urlopen(p_req, timeout=5).read())
        assert p_res["ok"] is True
        assert p_res["auto_synced_ids"] == ["P:T5-1"]
        assert p_res["auto_synced_count"] == 1
        # Calling manual sync-compound afterwards is cleanly idempotent (0 redundant writes)
        s_req = urllib.request.Request(
            f"{base}/api/v23/sync-compound",
            data=json.dumps({
                "source_reaction_id": "P:T1-1",
                "canonical_cids": ["P:trans-3a"],
                "target_reaction_ids": ["P:T5-1"],
            }).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": base},
            method="POST",
        )
        s_res = json.loads(urllib.request.urlopen(s_req, timeout=5).read())
        assert s_res["ok"] is True and s_res["updated_ids"] == []
        persisted = json.loads((store / v23_review.VERDICTS_FILENAME).read_text(encoding="utf-8"))
        assert "Cl" in persisted["P:T5-1"]["reviewed_payload"]["structure"]["reactants"] or ".Cl" in persisted["P:T5-1"]["reviewed_payload"]["structure"]["reaction_smiles"]
    finally:
        server.shutdown()
        server.server_close()
        t.join(timeout=2)


def test_ssot_superseding_findpotentialstereo_and_override_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    creg.invalidate_registry_cache()
    store = tmp_path / "v23_ssot"
    store.mkdir()

    # Authoritative 5-ring product vs stale 6-ring reactant sharing label "4"
    ring5_stereo = "C[C@@H]1CC(=O)[C@@H]2C(C)(C)CC[C@@H]3ON=C1[C@@]32C"
    ring6_stale = "CC1CC(=O)C2C(C)(C)CCC3CON=C1C32C"
    # Oxime with flat C=NO (0/1 db) vs assigned (E)-oxime (1/1 db) -> NO fake STEREO_CONFLICT!
    oxime_flat = "CC=NO"
    oxime_e = "C/C=N/O"

    records = [
        {
            "record_key": "Q:r2", "paper_id": "Q", "unit_id": "r2", "group": "r",
            "label": "r2 → 4", "record_tier": "primary_scope", "light": "GREEN",
            "product_smiles": ring5_stereo, "yield_raw": "20%", "outcome": "formed",
            "visual_review": {"status": "PASS", "stereo_scope": "relative"},
        },
        {
            "record_key": "Q:r3", "paper_id": "Q", "unit_id": "r3", "group": "r",
            "label": "r3 → 5", "record_tier": "primary_scope", "light": "GREEN",
            "product_smiles": oxime_e, "yield_raw": "55%", "outcome": "formed",
            "visual_review": {"status": "PASS", "stereo_scope": "relative"},
        },
        {
            "record_key": "Q:r4", "paper_id": "Q", "unit_id": "r4", "group": "r",
            "label": "r4 → 6", "record_tier": "primary_scope", "light": "GREEN",
            "product_smiles": "CCC", "yield_raw": "90%", "outcome": "formed",
            "visual_review": {"status": "PASS", "stereo_scope": "relative"},
        },
    ]
    (store / v23_review.RECORDS_FILENAME).write_text(json.dumps(records), encoding="utf-8")
    (store / v23_review.BLIND_FILENAME).write_text(json.dumps({"record_keys": []}), encoding="utf-8")
    (store / v23_review.VERDICTS_FILENAME).write_text("{}\n", encoding="utf-8")

    pilot_map = {
        "r2": {"id": "r2", "step": 1, "reactants": [{"label": "sub", "smiles": "CC=O"}]},
        "r3": {"id": "r3", "step": 2, "reactants": [{"label": "4", "smiles": ring6_stale}]},
        "r4": {"id": "r4", "step": 3, "reactants": [{"label": "5", "smiles": oxime_flat}]},
    }
    monkeypatch.setattr(creg, "_load_pilot_items", lambda _pid: pilot_map)
    monkeypatch.setattr(v23_adapter, "_load_pilot_items", lambda _pid: pilot_map)

    reg = creg.build_paper_registry(store, "Q", persist=True)
    assert reg["conflict_count"] == 0
    assert reg["superseded_count"] == 1
    assert "Q:4" in reg["nodes"]
    assert reg["nodes"]["Q:4"]["superseded_candidates"]
    d_r3 = v23_adapter.build_v23_reaction_detail(store, "Q:r3")
    r4_smi = d_r3["payload"]["structure"]["reactants"][0]
    assert creg.analyze_smiles(r4_smi)["ik14"] == creg.analyze_smiles(ring5_stereo)["ik14"]
    assert creg.analyze_smiles(r4_smi)["assigned_centers"] == 4
    ref4 = next(x for x in d_r3["v23_meta"]["compound_refs"] if x["label"] == "4")
    assert ref4["upgrade_kind"] == "superseded_graph"

    # Oxime 5 flat inherits E-oxime cleanly with zero fake conflict
    d_r4 = v23_adapter.build_v23_reaction_detail(store, "Q:r4")
    ox_info = creg.analyze_smiles(d_r4["payload"]["structure"]["reactants"][0])
    assert ox_info["assigned_db"] == 1

    # Compound Library HTTP API: list & override globally
    server, info = editor.make_server(paths.ROOT / "data" / "reactions", port=0, v23_dir=store)
    port = info["port"]
    t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        listed = json.loads(urllib.request.urlopen(f"{base}/api/v23/compounds?filter=all", timeout=5).read())
        assert listed["stats"]["conflicts"] == 0
        assert listed["stats"]["superseded"] == 1
        ov_req = urllib.request.Request(
            f"{base}/api/v23/compounds/override",
            data=json.dumps({
                "canonical_cid": "Q:4",
                "smiles": ring5_stereo,
                "stereo_scope": "relative",
                "promote_global": True,
                "note": "Verified from scheme",
            }).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": base},
            method="POST",
        )
        ov_res = json.loads(urllib.request.urlopen(ov_req, timeout=5).read())
        assert ov_res["ok"] is True
        assert "Q:r3" in ov_res["affected_reactions"]
        assert (store / creg.GLOBAL_CATALOG_FILENAME).is_file()
    finally:
        server.shutdown()
        server.server_close()
        t.join(timeout=2)
