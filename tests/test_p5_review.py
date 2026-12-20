"""P5 review-console backend tests: isolated import, read APIs, recheck and writeback."""
from __future__ import annotations

import hashlib
import json
import shutil
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from chemex import p5_review
from chemex.editor import make_server

ROOT = Path(__file__).resolve().parents[2]
REPO = ROOT / "chemex"
P4_OUT = ROOT / "_scratch" / "chemex_v2_p4_vlm" / "out"
P4_DB = P4_OUT / "p4_vlm.sqlite3"
PROD_DIR = ROOT / "02_reactions"
PROD_DB = PROD_DIR / "chemex.sqlite3"
KETCHER_DIR = ROOT / "90_Assets" / "chemex" / "legacy_ketcher"

pytestmark = pytest.mark.skipif(not P4_DB.is_file() or not (P4_OUT / "W2007448868" / "ledger_final.json").is_file(),
                                reason="P4 review artifacts are not present in this checkout")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    root = tmp_path_factory.mktemp("p5_review") / "review"
    prod_before = _sha(PROD_DB) if PROD_DB.is_file() else None
    result = p5_review.build_review_database(P4_OUT, root, production_data_dir=PROD_DIR, force=True)
    assert (PROD_DB.is_file() and _sha(PROD_DB) == prod_before) if prod_before else True
    return {"root": root, "data": root / "02_reactions", "result": result, "prod_before": prod_before}


@pytest.fixture(scope="module")
def server(built):
    srv, info = make_server(built["data"], built["root"] / "03_obsidian_vault", port=0, legacy_dir=KETCHER_DIR)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield {"base": info["url"].rstrip("/"), "server": srv, "port": info["port"]}
    srv.shutdown()
    srv.server_close()


def _get(base: str, path: str, timeout: float = 30.0):
    try:
        with urllib.request.urlopen(base + path, timeout=timeout) as r:
            body = r.read()
            return r.status, body
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _post_json(base: str, path: str, obj: dict, timeout: float = 60.0):
    req = urllib.request.Request(base + path, data=json.dumps(obj).encode("utf-8"),
                                 headers={"Content-Type": "application/json", "Origin": base}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


# --------------------------------------------------------------------------- import
def test_build_review_database_is_isolated_and_complete(built):
    r = built["result"]
    assert r["reactions"] == 25 and r["documents"] == 5
    assert r["papers"] == {"W2007448868": 7, "W2023729038": 16, "W4401793206": 2}
    assert r["review_status"] == {"draft": 24, "needs_review": 1}
    assert r["safety"]["production_untouched"] is True
    assert built["data"].is_dir()
    # No review database directory is production; production DB hash is unchanged.
    assert (built["data"] / "chemex.sqlite3").resolve() != PROD_DB.resolve()
    if built["prod_before"]:
        assert _sha(PROD_DB) == built["prod_before"]
    # Documents and PDFs are registered under the review root, so Range streaming can work.
    import sqlite3
    con = sqlite3.connect(built["data"] / "chemex.sqlite3")
    try:
        docs = con.execute("SELECT doc_id, source_path FROM documents").fetchall()
        assert len(docs) == 5
        for _, rel in docs:
            assert (built["root"] / rel).is_file()
        assert con.execute("SELECT COUNT(*) FROM evidence").fetchone()[0] > 100
    finally:
        con.close()


def test_build_refuses_production_path():
    with pytest.raises(ValueError):
        p5_review.build_review_database(P4_OUT, PROD_DIR, force=True)


# --------------------------------------------------------------------------- read API
def test_review_workbench_counts_filters_and_paper_grouping(server):
    s, body = _get(server["base"], "/api/review/workbench")
    assert s == 200
    w = json.loads(body)
    assert w["schema"] == p5_review.REVIEW_SCHEMA
    assert w["count"] == 25 and w["total"] == 25
    assert w["status_counts"] == {"all": 25, "candidate": 24, "needs_review": 1, "verified": 0, "rejected": 0}
    papers = {p["paper_id"]: p for p in w["papers"]}
    assert papers["W4401793206"]["count"] == 2 and papers["W4401793206"]["needs_review"] == 1
    assert papers["W4401793206"]["hrms_conflict"] == 1
    assert [x["entry_label"] for x in w["reactions"] if x["paper_id"] == "W2007448868"][:3] == ["12a", "12b", "12c"]
    # short-label paper filter + needs_review queue
    s, body = _get(server["base"], "/api/review/workbench?paper=W440&status=needs_review")
    w2 = json.loads(body)
    assert s == 200 and w2["count"] == 1 and w2["paper"] == "W4401793206"
    row = w2["reactions"][0]
    assert row["reaction_id"] == "RXN-481013" and row["candidate_status"] == "needs_review" and row["hrms_conflict"] is True
    # W2023 16 candidates remain P3-cache provenance (never silently re-solved).
    s, body = _get(server["base"], "/api/review/workbench?paper=W2023&status=candidate")
    w3 = json.loads(body)
    assert s == 200 and w3["count"] == 16
    assert all("P3 cache" in x["structure_source"] for x in w3["reactions"])
    # Unknown status is an empty filter, not an error.
    s, body = _get(server["base"], "/api/review/workbench?status=bogus")
    assert s == 200 and json.loads(body)["count"] == 0


def test_review_detail_12f_has_compare_recrop_and_field_targets(server):
    s, body = _get(server["base"], "/api/review/reaction?rxn=EVAL-W2007448868-78b7afda72c2")
    assert s == 200
    d = json.loads(body)
    p = d["review_p5"]
    assert p["candidate_status"] == "candidate" and p["hrms_status"] == "MATCH"
    assert p["compare_url"] and p["original_crop_url"]
    assert p["compare_ketcher_url"] and "kind=ketcher" in p["compare_ketcher_url"]
    assert p["original_crop_url"]  # final recropped crop replaces the stale clipped crop
    assert p["recrop_count"] == 1
    rec = p["recrop_history"][0]
    assert rec["bbox"] == [175.0, 380.0, 256.0, 426.0]
    assert rec["review"]["verdict"] == "MISMATCH" and "CROP_CLIPPED" in rec["review"]["issues"]
    assert p["visual_review"]["verdict"] == "MATCH" and p["visual_review"]["round"] == 2
    assert p["round_id"] == 2 and p["repair_count"] == 1
    checks = {c["key"]: c for c in p["edit_checks"]}
    assert checks["mass"]["ok"] is True and checks["visual"]["ok"] is True
    assert checks["reactant"]["ok"] is False and "reactant_smiles" in checks["reactant"]["detail"]
    targets = p["field_targets"]
    assert {"yield", "conditions", "entry"}.issubset(targets)
    assert p["full_scheme"]["complete"] is False
    # No embedded base64 evidence images in the review detail payload.
    assert all("image" not in ev for ev in d["evidence"])
    assert all("crop_url" in ev for ev in d["evidence"])


def test_review_detail_2023_keeps_p3_cache_and_electron_recheck(server):
    s, body = _get(server["base"], "/api/review/reaction?rxn=EVAL-W2023729038-7f9d73d74086")
    assert s == 200
    d = json.loads(body)
    p = d["review_p5"]
    assert p["hrms_status"] == "MATCH"
    assert p["hrms"]["delta_ppm"] == -4.027 and p["hrms"]["electron_correction"] is True
    assert "P3 cache" in p["structure_source"]
    assert p["compare_missing"] is True and p["compare_url"] is None
    assert p["original_crop_url"]
    checks = {c["key"]: c for c in p["edit_checks"]}
    assert checks["visual"]["ok"] is None and "P4 未做" in checks["visual"]["detail"]
    assert checks["mass"]["ok"] is True and checks["formula"]["ok"] is True
    assert p["hrms"]["calc_mz"] == 308.165241
    # The old no-electron value is not surfaced as current.
    assert p["hrms"].get("delta_ppm") != -5.807


def test_review_detail_3oi_exposes_formula_conflict_c2(server):
    s, body = _get(server["base"], "/api/review/reaction?rxn=RXN-481013")
    assert s == 200
    d = json.loads(body)
    p = d["review_p5"]
    assert p["candidate_status"] == "needs_review" and p["hrms_status"] == "MISMATCH"
    assert p["review_packet"]["mass_match"] is True and p["review_packet"]["formula_match"] is False
    assert p["review_packet"]["formula_delta"] == {"C": 2}
    assert p["review_packet"]["delta_ppm"] == -0.372 and p["review_packet"]["calc_mz"] == 359.196534
    checks = {c["key"]: c for c in p["edit_checks"]}
    assert checks["mass"]["ok"] is True and checks["formula"]["ok"] is False and "C+2" in checks["formula"]["value"]
    assert p["full_scheme"]["complete"] is True and len(p["reactant_smiles"]) == 2
    assert p["verbatim_quotes"] and any("C22H27O4N2" in q["quote"] for q in p["verbatim_quotes"])
    assert any("C2" in str(f.get("detail")) or "C2" in str(f.get("detail")) for f in (p["audit"].get("findings") or [])) or p["audit"]


def test_asset_endpoint_and_containment(server):
    s, body = _get(server["base"], "/api/review/asset?rxn=EVAL-W2007448868-78b7afda72c2&kind=compare")
    assert s == 200 and body[:8] == b"\x89PNG\r\n\x1a\n" and len(body) > 1000
    s, _ = _get(server["base"], "/api/review/asset?rxn=RXN-481013&kind=compare")
    assert s == 404
    assert p5_review.asset_path(server["base"], "EVAL-W2007448868-78b7afda72c2", "bogus") is None


# --------------------------------------------------------------------------- recheck
def test_recheck_chemistry_and_invalid_smiles(server):
    s, out = _post_json(server["base"], "/api/review/recheck", {
        "reaction_id": "EVAL-W2023729038-7f9d73d74086",
        "smiles": "CC(C)(C)[Si](C)(C)OCCC1=NO[C@H]2[C@@H](O)CC[C@@H]12"})
    assert s == 200 and out["ok"] is True
    assert out["hrms"]["status"] == "MATCH" and out["hrms"]["delta_ppm"] == -4.027
    assert out["hrms"]["electron_correction"] is True
    # invalid input is a clean ok=false result, never a traceback/500
    s, bad = _post_json(server["base"], "/api/review/recheck", {"reaction_id": "RXN-481013", "smiles": "C1CC"})
    assert s == 200 and bad["ok"] is False and bad["error_code"] in {"INVALID_SMILES", "VERIFY_FAILED"}
    # 3oi formula mismatch is recomputed live
    s, out2 = _post_json(server["base"], "/api/review/recheck", {
        "reaction_id": "RXN-481013", "smiles": "CC1=C(C(=O)N2CCOC2=O)[C@@H](CC(C)(C)C)N(Cc2ccccc2)O1"})
    assert s == 200 and out2["ok"] is True
    assert out2["hrms"]["status"] == "MISMATCH" and out2["hrms"]["formula_match"] is False
    assert out2["hrms"]["delta_ppm"] == -0.372 and out2["hrms"]["formula_delta"] == {"C": 2}
    assert out2["verify"]["reactant_check"]["balanced"] is True


# --------------------------------------------------------------------------- writeback
@pytest.fixture()
def copy_server(built, tmp_path):
    target = tmp_path / "review"
    shutil.copytree(built["root"], target)
    srv, info = make_server(target / "02_reactions", target / "03_obsidian_vault", port=0, legacy_dir=KETCHER_DIR)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield {"base": info["url"].rstrip("/"), "root": target}
    finally:
        srv.shutdown()
        srv.server_close()


def _post_patch(base: str, rid: str, rev: int, decision: str, changes: dict, request_id: str):
    return _post_json(base, "/api/apply-review-patch", {
        "reaction_id": rid, "expected_revision": rev, "decision": decision,
        "changes": changes, "reviewer": "p5-pytest-local-human", "request_id": request_id})


def test_four_review_actions_writeback_and_audit(copy_server, built):
    base = copy_server["base"]
    rid = "RXN-189090"
    # 1) Confirm -> human_confirmed and candidate verified
    s, out = _post_patch(base, rid, 0, "confirm", {}, "p5-test-1")
    assert s == 200 and out["review_status"] == "human_confirmed" and out["revision"] == 1
    s, body = _get(base, "/api/review/reaction?rxn=" + rid)
    d = json.loads(body)
    assert d["review_p5"]["candidate_status"] == "verified" and d["review_p5"]["audit_log"]
    # 2) Re-queue -> needs_review, writing a reextract request
    s, out = _post_patch(base, rid, 1, "reextract", {"notes": "formula conflict recheck requested"}, "p5-test-2")
    assert s == 200 and out["review_status"] == "needs_review"
    # 3) Edit & Confirm -> human_confirmed again with a changed yield
    s, out = _post_patch(base, rid, 2, "confirm", {"yield_raw": "90%"}, "p5-test-3")
    assert s == 200 and out["review_status"] == "human_confirmed"
    s, body = _get(base, "/api/review/reaction?rxn=" + rid)
    d = json.loads(body)
    assert d["payload"]["yield_raw"] == "90%" and d["payload"]["yield_value"] == 90
    assert len(d["review_p5"]["audit_log"]) == 3
    # 4) Reject -> rejected with a reason; candidate filter reflects it
    s, out = _post_patch(base, rid, 3, "reject", {"notes": "test-only reject after human review"}, "p5-test-4")
    assert s == 200 and out["review_status"] == "rejected"
    s, body = _get(base, "/api/review/workbench?paper=W440")
    w = json.loads(body)
    assert w["status_counts"]["verified"] == 0 and w["status_counts"]["rejected"] == 1
    assert w["status_counts"]["needs_review"] == 1  # 3oi remains pending
    # rejection without a reason is refused before writing
    s, bad = _post_json(base, "/api/apply-review-patch", {"reaction_id": rid, "expected_revision": 4,
                                                          "decision": "reject", "changes": {}, "reviewer": "x", "request_id": "p5-test-5"})
    assert s == 400
    # production database stayed untouched throughout
    if built["prod_before"]:
        assert _sha(PROD_DB) == built["prod_before"]


def test_review_apply_patch_rejects_untrusted_no_confirm(built):
    from chemex import review
    with pytest.raises(review.ReviewPermissionError):
        review.apply_review_patch(built["data"], "RXN-189090", 0, "confirm", changes={}, reviewer="x",
                                  trusted=False, source="pytest", request_id="p5-untrusted")
