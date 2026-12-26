"""Regression for multi-isomer propagation and reversible v23 draft updates."""
import json

import pytest

from chemex.workbench import compound_registry as registry
from chemex.workbench import v23_adapter as adapter
from chemex.workbench import v23_groups as groups
from chemex.workbench import v23_review as store


A = "C[C@H](O)[C@H](C)F"
B = "C[C@H](O)[C@@H](C)F"
FLAT = "CC(O)C(C)F"


@pytest.fixture
def review(tmp_path, monkeypatch):
    pairs = [{"label": "3a", "smiles": A}, {"label": "3b", "smiles": B}]
    rows, pilot = [], {}
    for uid in ("source", "reversed", "next", "next2", "locked"):
        rec = {"record_key": "P:" + uid, "unit_id": uid, "paper_id": "P", "group": "T",
               "product_smiles": "CCC", "label": uid, "yield_raw": "70%",
               "visual_review": {"status": "PASS"}}
        if uid in ("source", "reversed"):
            products = pairs if uid == "source" else pairs[::-1]
            rec.update(isomer_split={"products": products}, product_smiles=products[0]["smiles"],
                       selectivity_raw="40:60 a:b", multi_product=True)
            reactants = [{"label": "1", "smiles": "CC=O"}]
        else:
            # Positions 1 and 2 belong to the same salt. Position 3 has the
            # same graph but a different label and must remain flat.
            reactants = [{"label": "3b", "smiles": FLAT}, {"label": "3a.HCl", "smiles": FLAT + ".Cl"},
                         {"label": "4", "smiles": FLAT}]
        pilot[uid] = {"id": uid, "reactants": reactants, "step": 1}
        rows.append(rec)
    for mod in (registry, adapter):
        monkeypatch.setattr(mod, "_load_pilot_items", lambda _: pilot)
    (tmp_path / store.RECORDS_FILENAME).write_text(json.dumps(rows), "utf8")
    (tmp_path / store.BLIND_FILENAME).write_text('{"record_keys": ["P:next"]}', "utf8")
    (tmp_path / store.VERDICTS_FILENAME).write_text('{"P:locked": {"error_code": 1}}', "utf8")
    return tmp_path


def confirm(review, rid="P:source", **changes):
    return adapter.apply_v23_patch(review, {"reaction_id": rid, "decision": "confirm", "changes": changes})


def test_ordered_pair_salts_and_single_revision_per_target(review):
    result = confirm(review)
    assert result["auto_synced_ids"] == ["P:next", "P:next2"]
    verdicts = store.load_v23_bundle(review)[2]
    assert verdicts["P:locked"] == {"error_code": 1}
    assert "P:reversed" not in verdicts
    draft = verdicts["P:next"]
    assert draft["revision"] == 1 and draft["in_blind_60"]
    assert draft["reviewed_payload"]["structure"]["reactants"] == [B, A, "Cl", FLAT]
    assert draft["sync_origin"]["positions"] == [
        {"canonical_cid": "P:3b", "role": "reactant", "component": 0},
        {"canonical_cid": "P:3a", "role": "reactant", "component": 1},
    ]
    reg = registry.build_paper_registry(review, "P", persist=False)
    assert reg["nodes"]["P:4"]["parent_ik14"] == registry.analyze_smiles(FLAT)["ik14"]
    assert not reg["nodes"]["P:4"]["superseded_candidates"]
    assert confirm(review, "P:reversed")["auto_synced_ids"] == []
    detail = adapter.build_v23_reaction_detail(review, "P:reversed")
    assert detail["payload"]["structure"]["products"] == [B, A]
    assert detail["v23_meta"]["selectivity_raw"] == "40:60 a:b"


def test_manual_sync_is_scoped_idempotent_and_protects_confirmed(review):
    body = {"source_reaction_id": "P:source", "canonical_cids": ["P:3a", "P:4"],
            "target_reaction_ids": ["P:next", "P:locked"], "skip_human_confirmed": False}
    assert adapter.sync_compound_v23(review, body)["updated_ids"] == ["P:next"]
    assert adapter.sync_compound_v23(review, body)["updated_ids"] == []
    v = store.load_v23_bundle(review)[2]
    assert v["P:next"]["reviewed_payload"]["structure"]["reactants"] == [FLAT, A, "Cl", FLAT]
    assert v["P:locked"] == {"error_code": 1} and "P:next2" not in v


def test_undo_keeps_later_edits_and_restores_prior_notes(review):
    adapter.apply_v23_patch(review, {"reaction_id": "P:next", "decision": "draft_edit",
                                     "changes": {"notes": "check SI"}})
    before = store.load_v23_bundle(review)[2]["P:next"]
    confirm(review)
    adapter.apply_v23_patch(review, {"reaction_id": "P:next2", "decision": "draft_edit",
                                     "changes": {"notes": "later review"}})
    later = store.load_v23_bundle(review)[2]["P:next2"]
    result = groups.undo_v23_verdict(review, "P:source")
    assert result["rolled_back_ids"] == ["P:next"]
    v = store.load_v23_bundle(review)[2]
    assert v["P:next"] == before and v["P:next2"] == later


def test_old_collapsed_pair_cannot_be_propagated_or_confirmed(review):
    bad = f"CC=O>>{B}.{B}"
    adapter.apply_v23_structure(review, {"reaction_id": "P:reversed", "reaction_smiles": bad})
    prior = (review / store.VERDICTS_FILENAME).read_bytes()
    detail = adapter.build_v23_reaction_detail(review, "P:reversed")
    assert detail["v23_meta"]["collapsed_isomers"]
    assert detail["payload"]["structure"]["products"] == [B, B]
    assert detail["machine_payload"]["structure"]["products"] == [B, A]
    with pytest.raises(store.V23StoreError) as err:
        confirm(review, "P:reversed")
    assert err.value.status == 409
    with pytest.raises(store.V23StoreError) as blind_err:
        store.save_v23_verdict(review, {"record_key": "P:reversed", "error_code": 1})
    assert blind_err.value.status == 409
    assert (review / store.VERDICTS_FILENAME).read_bytes() == prior
    assert groups.batch_confirm_v23(review, ["P:reversed"], skip_errors=False)["count"] == 0
    assert adapter.sync_compound_v23(review, {"source_reaction_id": "P:reversed",
                                              "canonical_cids": ["P:3a"]})["count"] == 0
    confirm(review, "P:reversed", reaction_smiles=f"CC=O>>{B}.{A}")
    assert not adapter.build_v23_reaction_detail(review, "P:reversed")["v23_meta"]["collapsed_isomers"]


def test_failed_propagation_cannot_partially_save_source(review, monkeypatch):
    before = (review / store.VERDICTS_FILENAME).read_bytes()
    apply = adapter.rev_mod._apply_changes

    def fail_on_target(payload, changes):
        if payload["reaction_id"] == "P:next2":
            raise ValueError("invalid target")
        return apply(payload, changes)

    monkeypatch.setattr(adapter.rev_mod, "_apply_changes", fail_on_target)
    with pytest.raises(ValueError, match="invalid target"):
        confirm(review)
    assert (review / store.VERDICTS_FILENAME).read_bytes() == before


def test_strict_stereo_extension():
    assert registry._is_stereo_superset(A, "C[C@H](O)C(C)F")
    assert not registry._is_stereo_superset(A, "C[C@@H](O)C(C)F")
    assert not registry._is_stereo_superset(A, B)
    assert not registry._is_stereo_superset(A, "[13CH3]C(O)C(C)F")
    assert registry._is_stereo_superset("C/C=C/[C@H](Cl)F", "C/C=C/C(Cl)F")
    assert not registry._is_stereo_superset("C/C=C/[C@H](Cl)F", "C/C=C\\C(Cl)F")


def test_reordered_review_keeps_labels_and_disconnected_salt():
    assert registry._reviewed_participants(f"{B}.{A}", [("3a", A), ("3b", B)]) == [
        ("3b", B), ("3a", A)
    ]
    original = [("1.TFA", "CCNO.O=C(O)C(F)(F)F"), ("formaldehyde", "C=O")]
    assert registry._reviewed_participants("CCNO.O=C(O)C(F)(F)F.C=O", original) == original
    assert all(not label for label, _ in registry._reviewed_participants("CCNO.C=O", original))


def test_source_conflict_and_rejected_structures_do_not_sync(review):
    rows, _, _ = store.load_v23_bundle(review)
    rows[0]["conflicts"] = ["SI_TEXT_E_VS_SCHEME_Z"]
    (review / store.RECORDS_FILENAME).write_text(json.dumps(rows), "utf8")
    assert confirm(review)["auto_synced_ids"] == []
    rejected = adapter.apply_v23_patch(review, {
        "reaction_id": "P:reversed", "decision": "reject",
        "changes": {"reaction_smiles": f"CC=O>>{B}.{A}", "notes": "wrong evidence"},
    })
    assert rejected["auto_synced_ids"] == []
    assert adapter.sync_compound_v23(review, {
        "source_reaction_id": "P:reversed", "canonical_cids": ["P:3b"]
    })["updated_ids"] == []


def test_existing_stereo_on_same_side_cannot_absorb_another_position(review):
    original = registry._load_pilot_items("P")
    original["next"]["reactants"] = [
        {"label": "3a", "smiles": FLAT}, {"label": "4", "smiles": A},
    ]
    assert confirm(review)["auto_synced_ids"] == ["P:next2"]
    detail = adapter.build_v23_reaction_detail(review, "P:next")
    assert detail["payload"]["structure"]["reactants"] == [FLAT, A]
    ref = next(r for r in detail["v23_meta"]["compound_refs"] if r["canonical_cid"] == "P:3a")
    assert ref["stereo_conflict"] == "DUPLICATE_COMPOUND"
