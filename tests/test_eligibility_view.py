"""Contract tests for the ChemEx versioned read-only eligibility view (D1)."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3

import pytest

from chemex.engine import eligibility
from chemex.tools.database import connect
from chemex.workbench import store


def _review(con, rid, revision, *, decision="confirm", source="loopback-editor", reviewer="human-a",
            request_id=None, reviewed_at="2026-01-02T00:00:00Z"):
    con.execute("INSERT INTO reviews(reaction_id,base_revision,revision,decision,changes,reviewer,reviewed_at,source,request_id) "
                "VALUES(?,?,?,?,?,?,?,?,?)", (rid, max(revision - 1, 0), revision, decision, "{}", reviewer,
                                                reviewed_at, source, request_id or ("req-" + rid + "-" + str(revision))))


def _evidence(con, rid, doc_id, evidence_type, field_path, text, page=1):
    quote_hash = eligibility.hashlib.sha256(text.encode("utf-8")).hexdigest()
    con.execute("INSERT INTO evidence(reaction_id,doc_id,physical_page,evidence_type,source_text,crop_path,field_path,quote_hash,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)", (rid, doc_id, page, evidence_type, text, "crops/" + rid + ".png", field_path, quote_hash, "2026-01-02T00:00:00Z"))


def _add(con, rid, *, status="draft", revision=1, outcome="product", yield_value=80.0,
         scope="single_step", structure="valid", flags=("[]",), payload_extra=None,
         review_revision=None, review_kw=None, evidence=True, staging=False):
    payload = {"structure": {"structure_status": structure, "reactants": ["CC"], "products": ["CCC"]},
               "yield_raw": "80%", "yield_type": "isolated", "yield_scope": scope,
               "reaction_role": "scope", "staging": staging}
    if payload_extra:
        payload.update(payload_extra)
    con.execute("INSERT INTO reactions(reaction_id,paper_id,doc_id,machine_payload,reviewed_payload,review_status,revision,outcome,yield_value,flags,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (rid, "P1", "D1", json.dumps(payload), None, status, revision, outcome, yield_value, flags[0], "2026-01-02T00:00:00Z"))
    if review_revision is not None:
        _review(con, rid, review_revision, **(review_kw or {}))
    if evidence:
        _evidence(con, rid, "D1", "legacy_docindex_named_block", "structure", "product name and characterization block")
        _evidence(con, rid, "D1", "general_procedure", "conditions", "stirred at 25 C for 2 h in CH2Cl2")


def _db(root):
    con = connect(root)
    con.execute("PRAGMA foreign_keys=OFF")
    _add(con, "R-ELIGIBLE", status="human_confirmed", revision=2, review_revision=2)
    _add(con, "R-BLOCKED", status="human_confirmed", revision=2, scope="sequence", review_revision=2)
    _add(con, "R-STALE", status="human_confirmed", revision=3, review_revision=2)
    _add(con, "R-NOEV", status="human_confirmed", revision=2, review_revision=2, evidence=False)
    _add(con, "R-REJECTED", status="rejected", revision=2, evidence=True)
    _add(con, "R-STAGING", status="human_confirmed", revision=2, review_revision=2, staging=True)
    _add(con, "R-CONFLICT", status="human_confirmed", revision=2, review_revision=2,
         flags=('["MIXTURE_YIELD_IS_TOTAL"]',))
    con.commit()
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.execute("PRAGMA journal_mode=DELETE")
    con.close()
    return root / "chemex.sqlite3"


def _read_view(manifest, directory):
    lines = (directory / "eligibility.jsonl").read_text(encoding="utf-8").splitlines()
    return {r["reaction_id"]: r for r in (json.loads(line) for line in lines if line.strip())}


def test_export_is_versioned_hashed_readonly_and_roundtrips(tmp_path):
    db = _db(tmp_path)
    before = db.read_bytes()
    manifest = store.export_eligibility_view(db, root=tmp_path, generated_at="2026-12-24T00:00:00Z")
    assert db.read_bytes() == before, "the exporter must never write the source database"
    out = tmp_path / "data" / "reactions" / "eligibility_view"
    assert sorted(p.name for p in out.iterdir()) == ["eligibility.jsonl", "manifest.json"]
    assert manifest == json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["contract"] == "chemex-eligibility-view-v1"
    assert manifest["schema_version"] == 1 and manifest["rule_version"] == "chemex-eligibility-v3"
    assert manifest["generated_at"] == "2026-12-24T00:00:00Z"
    assert manifest["generator"].startswith("chemex") and manifest["source"]["role"] == "production"
    assert manifest["source"]["db_name"] == "chemex.sqlite3"
    assert manifest["counts"] == {"records": 7, "eligible": 5, "blocked": 2, "unknown": 0,
                                  "human_confirmed": 4, "trusted": 3}
    entry = manifest["files"][0]
    data = (out / "eligibility.jsonl").read_bytes()
    assert entry["path"] == "eligibility.jsonl" and entry["bytes"] == len(data)
    assert entry["sha256"] == hashlib.sha256(data).hexdigest()
    assert [r["reaction_id"] for r in manifest["records"]] == sorted(r["reaction_id"] for r in manifest["records"])
    records = _read_view(manifest, out)
    for item in manifest["records"]:
        rec = records[item["reaction_id"]]
        line = json.dumps(rec, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        assert item["record_sha256"] == hashlib.sha256(line.encode("utf-8")).hexdigest()
        assert item["revision"] == rec["revision"] and item["eligibility_state"] == rec["eligibility_state"]
        assert item["human_confirmed"] == rec["human_confirmed"] and item["trusted"] == rec["trusted"]
        assert rec["contract"] == manifest["contract"] and rec["schema_version"] == 1
        assert rec["rule_version"] == manifest["rule_version"]
        assert rec["evaluated_revision"] == rec["revision"]
        assert rec["reaction_uid"] == "chemex:" + rec["reaction_id"]
        for key in ("eligibility_state", "computable", "structure_yield_ready", "evidence_verified_computable",
                    "derived_structure_yield_ready", "derived_evidence_verified_computable", "computable_override",
                    "override_used", "missing_criteria", "valid_evidence_rows", "blocking_reasons", "human_confirmed",
                    "trusted", "review", "evidence_refs", "reaction_content_sha256", "evidence_sha256"):
            assert key in rec
        assert item["reaction_content_sha256"] == rec["reaction_content_sha256"]
        assert item["evidence_sha256"] == rec["evidence_sha256"]

    ok = records["R-ELIGIBLE"]
    assert ok["eligibility_state"] == "eligible" and ok["computable"] is True
    assert ok["derived_structure_yield_ready"] is True and ok["evidence_verified_computable"] is True
    assert ok["human_confirmed"] is True and ok["trusted"] is True and ok["override_used"] is False
    assert ok["review"] == {"reviewer_kind": "human", "reviewer_id": "human-a", "decision": "confirm",
                            "reviewed_at": "2026-01-02T00:00:00Z", "review_event_id": "req-R-ELIGIBLE-2",
                            "revision": 2, "source": "loopback-editor"}
    assert len(ok["evidence_refs"]) == 2 and all(ref["quote_hash"] and ref["source_text_sha256"] for ref in ok["evidence_refs"])
    assert ok["blocking_reasons"] == [];

    blocked = records["R-BLOCKED"]
    assert blocked["eligibility_state"] == "blocked" and blocked["computable"] is False
    assert blocked["human_confirmed"] is True and blocked["trusted"] is True
    assert "YIELD_SCOPE_NOT_SINGLE_STEP" in blocked["blocking_reasons"]

    stale = records["R-STALE"]
    assert stale["eligibility_state"] == "eligible" and stale["human_confirmed"] is False
    assert stale["trusted"] is False and stale["review"] is None
    assert "REVIEW_REVISION_MISMATCH" in stale["review_reasons"]

    noev = records["R-NOEV"]
    assert noev["eligibility_state"] == "eligible" and noev["human_confirmed"] is True
    assert noev["trusted"] is False and "MISSING_EVIDENCE" in noev["trust_reasons"]

    rejected = records["R-REJECTED"]
    assert rejected["eligibility_state"] == "eligible" and rejected["human_confirmed"] is False and rejected["trusted"] is False
    assert "NOT_HUMAN_VERIFIED" in rejected["review_reasons"]

    staging = records["R-STAGING"]
    assert staging["eligibility_state"] == "eligible" and staging["human_confirmed"] is False
    assert staging["trusted"] is False and "REHEARSAL_RECORD" in staging["review_reasons"]

    conflict = records["R-CONFLICT"]
    assert conflict["eligibility_state"] == "blocked" and conflict["blocking_flags"] == ["MIXTURE_YIELD_IS_TOTAL"]
    assert "BLOCKING_FLAGS" in conflict["blocking_reasons"]

    # immutable target: refuse overwrite, leave old bytes and no temp directory behind
    snapshot = {p.name: p.read_bytes() for p in out.iterdir()}
    with pytest.raises(FileExistsError):
        store.export_eligibility_view(db, root=tmp_path)
    assert {p.name: p.read_bytes() for p in out.iterdir()} == snapshot
    assert not [p for p in out.parent.iterdir() if p.name.startswith(".")]


def test_rehearsal_source_role_never_produces_trusted_records(tmp_path):
    db = _db(tmp_path)
    manifest = store.export_eligibility_view(db, tmp_path / "rehearsal_view", source_role="rehearsal")
    records = _read_view(manifest, tmp_path / "rehearsal_view")
    assert manifest["counts"]["human_confirmed"] == 0 and manifest["counts"]["trusted"] == 0
    assert all(r["human_confirmed"] is False and r["trusted"] is False and r["review"] is None for r in records.values())
    assert all("SOURCE_NOT_PRODUCTION" in r["review_reasons"] for r in records.values())
    # eligibility itself is still recorded; only review/trust is rejected
    assert records["R-ELIGIBLE"]["eligibility_state"] == "eligible"
    with pytest.raises(ValueError):
        store.export_eligibility_view(db, tmp_path / "bad", source_role="anything")


def test_override_and_derived_are_separate_fields(tmp_path):
    ready = {"reaction_id": "R-OVERRIDE", "paper_id": "P1", "revision": 1, "outcome": "trace", "yield_value": 80.0,
             "yield_scope": "single_step", "structure_status": "invalid", "flags": ["STRUCTURE_INVALID"], "computable": True,
             "evidence": [{"evidence_type": "legacy_docindex_named_block", "field_path": "structure", "source_text": "block"},
                          {"evidence_type": "general_procedure", "field_path": "conditions", "source_text": "stirred 2 h"}]}
    rec = eligibility.eligibility_view_record(ready)
    assert rec["override_used"] is True and rec["computable_override"] is True
    assert rec["computable"] is True and rec["structure_yield_ready"] is True
    assert rec["derived_structure_yield_ready"] is False and rec["derived_evidence_verified_computable"] is False
    assert rec["evidence_verified_computable"] is True and rec["eligibility_state"] == "eligible"

    good = {"reaction_id": "R-FORCED-FALSE", "paper_id": "P1", "revision": 1, "outcome": "product",
            "yield_value": 80.0, "yield_scope": "single_step", "structure_status": "valid", "flags": [],
            "computable": False, "evidence": ready["evidence"]}
    rec = eligibility.eligibility_view_record(good)
    assert rec["override_used"] is True and rec["computable"] is False and rec["eligibility_state"] == "blocked"
    assert rec["derived_structure_yield_ready"] is True and rec["derived_evidence_verified_computable"] is True
    assert rec["evidence_verified_computable"] is False
    assert "COMPUTABLE_OVERRIDE_FALSE" in rec["blocking_reasons"]

    derived = {k: v for k, v in good.items() if k != "computable"}
    rec = eligibility.eligibility_view_record(derived)
    assert rec["override_used"] is False and rec["computable_override"] is None
    assert rec["derived_structure_yield_ready"] is True and rec["computable"] is True


def test_missing_criteria_is_unknown_and_never_computable():
    sparse = {"reaction_id": "R-SPARSE", "paper_id": "P1", "revision": 0, "review_status": "draft", "structure_status": "valid"}
    assert eligibility.missing_criteria(sparse) == ["outcome", "yield_value", "yield_scope"]
    rec = eligibility.eligibility_view_record(sparse)
    assert rec["eligibility_state"] == "unknown" and rec["computable"] is None
    assert rec["structure_yield_ready"] is None and rec["evidence_verified_computable"] is None
    assert rec["derived_structure_yield_ready"] is None and rec["derived_evidence_verified_computable"] is None
    assert rec["blocking_reasons"] == ["MISSING_OUTCOME", "MISSING_YIELD_VALUE", "MISSING_YIELD_SCOPE"]
    assert rec["human_confirmed"] is False and rec["trusted"] is False
    # An explicit V1 override remains an override even when the derived rule is unknown,
    # but the missing criteria are still exposed (never hidden by the override).
    rec = eligibility.eligibility_view_record(dict(sparse, computable=True))
    assert rec["eligibility_state"] == "eligible" and rec["override_used"] is True
    assert rec["derived_structure_yield_ready"] is None and rec["computable"] is True
    assert rec["missing_criteria"] == ["outcome", "yield_value", "yield_scope"]
    assert rec["blocking_reasons"] == ["MISSING_OUTCOME", "MISSING_YIELD_VALUE", "MISSING_YIELD_SCOPE"]


def test_builder_rejects_duplicate_ids_and_keeps_canonical_bytes():
    rec = eligibility.eligibility_view_record({"reaction_id": "R1", "revision": 0, "outcome": "product",
        "yield_value": 50.0, "yield_scope": "single_step", "structure_status": "valid", "flags": []})
    with pytest.raises(ValueError):
        eligibility.build_eligibility_view_package([rec, rec])
    payload, manifest = eligibility.build_eligibility_view_package([rec], generated_at="2026-12-24T00:00:00Z")
    assert payload.endswith(b"\n") and manifest["counts"]["records"] == 1
    assert manifest["records"][0]["record_sha256"] == hashlib.sha256(payload.rstrip(b"\n")).hexdigest()


def test_content_and_evidence_fingerprints_change_on_in_place_edits():
    base = {"reaction_id": "R-FP", "paper_id": "P1", "revision": 2, "review_status": "draft", "outcome": "product",
            "yield_value": 80.0, "yield_scope": "single_step", "structure_status": "valid", "flags": [],
            "payload": {"structure": {"structure_status": "valid", "reactants": ["CC"], "products": ["CCC"]},
                        "yield_raw": "80%", "yield_type": "isolated", "yield_scope": "single_step"}}
    a = eligibility.reaction_content_sha256(base)
    assert a == eligibility.reaction_content_sha256(dict(base))
    assert a != eligibility.reaction_content_sha256(dict(base, yield_value=81.0))
    assert a != eligibility.reaction_content_sha256(dict(base, payload={**base["payload"], "yield_raw": "81%"}))
    assert a != eligibility.reaction_content_sha256(dict(base, flags=["HRMS_MISMATCH"]))
    ev = [{"evidence_id": 1, "doc_id": "D1", "physical_page": 1, "evidence_type": "general_procedure",
           "field_path": "conditions", "source_text": "stirred 2 h", "quote_hash": "q1", "crop_path": "c1"}]
    e = eligibility.evidence_sha256(ev)
    assert e == eligibility.evidence_sha256([dict(ev[0])])
    assert e != eligibility.evidence_sha256([dict(ev[0], source_text="stirred 3 h")])
    assert e != eligibility.evidence_sha256([dict(ev[0], field_path="structure")])
    assert e != eligibility.evidence_sha256([dict(ev[0], quote_hash="q2")])
    assert e != eligibility.evidence_sha256([dict(ev[0], physical_page=2)])
    assert e != eligibility.evidence_sha256([dict(ev[0], evidence_id=2)])
    # order-independent set binding
    assert eligibility.evidence_sha256(ev + [dict(ev[0], evidence_id=9)]) == eligibility.evidence_sha256([dict(ev[0], evidence_id=9)] + ev)


def test_trusted_requires_usable_documentary_evidence_not_just_any_row():
    rec = {"reaction_id": "R-BADEV", "paper_id": "P1", "revision": 2, "review_status": "human_confirmed",
           "outcome": "product", "yield_value": 80.0, "yield_scope": "single_step", "structure_status": "valid", "flags": []}
    review = {"reviewer": "human-a", "decision": "confirm", "source": "loopback-editor", "revision": 2,
              "request_id": "evt-1", "reviewed_at": "2026-01-02T00:00:00Z"}
    fabricated = [{"evidence_type": "general_procedure", "field_path": "conditions", "source_text": "[synthetic] 2 h"}]
    rec_view = eligibility.eligibility_view_record(rec, evidence=fabricated, latest_review=review)
    assert rec_view["human_confirmed"] is True and rec_view["valid_evidence_rows"] == 0
    assert rec_view["trusted"] is False and "NO_VALID_EVIDENCE" in rec_view["trust_reasons"]
    off_domain = [{"evidence_type": "text", "field_path": "yield_raw", "source_text": "80%"}]
    rec_view = eligibility.eligibility_view_record(rec, evidence=off_domain, latest_review=review)
    assert rec_view["valid_evidence_rows"] == 0 and rec_view["trusted"] is False
    good = [{"evidence_type": "general_procedure", "field_path": "conditions", "source_text": "stirred 2 h"}]
    rec_view = eligibility.eligibility_view_record(rec, evidence=good, latest_review=review)
    assert rec_view["valid_evidence_rows"] == 1 and rec_view["trusted"] is True


def test_export_without_evidence_table_is_graceful(tmp_path):
    db = _db(tmp_path)
    con = sqlite3.connect(str(db))
    con.execute("DROP VIEW v_reactions_v1")
    con.execute("DROP TABLE evidence")
    con.commit(); con.close()
    manifest = store.export_eligibility_view(db, tmp_path / "noev_view")
    records = _read_view(manifest, tmp_path / "noev_view")
    assert manifest["counts"]["trusted"] == 0
    assert all(r["evidence"] == [] and r["evidence_refs"] == [] and r["trusted"] is False for r in records.values())
    assert all("MISSING_EVIDENCE" in r["trust_reasons"] for r in records.values())
    assert records["R-ELIGIBLE"]["eligibility_state"] == "eligible"
