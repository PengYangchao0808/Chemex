from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import sqlite3
import sys
from pathlib import Path

import pytest

from chemex import review, store, validate

ROOT = Path(__file__).resolve().parents[3]
REPAIR_SCRIPT = ROOT / "code" / "chemex" / "scripts" / "repair_v2.py"
NOW = "2026-12-16T13:33:55Z"
SIDECAR_ATS = ("2026-12-16T13:19:58Z", "2026-12-16T13:19:59Z", "2026-12-16T13:20:00Z")


def _load_repair():
    name = "chemex_repair_v2_under_test"
    module = sys.modules.get(name)
    if module is not None:
        return module
    spec = importlib.util.spec_from_file_location(name, REPAIR_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


repair = _load_repair()


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _valid_structure() -> dict:
    structure, flags, status = validate.validate_structure({
        "reaction_smiles": "C=C>>CC",
        "dipole_class": "nitrone",
        "dipolarophile_class": "electron-deficient alkyne",
        "formed_bonds": [{"atoms": [0, 1], "order": 1, "symbols": ["C", "C"]}],
        "broken_bonds": [],
        "formed_ring_sizes": [5],
        "target_carbocycle_sizes": [],
        "author_ring_description": "fixture ring description",
        "ring_assignment": "fixture-assignment",
    })
    assert status == "valid" and flags == []
    return structure


def _old_hash(reaction_id: str) -> str:
    return hashlib.sha256(("old:" + reaction_id).encode("utf-8")).hexdigest()


def _payload(role: str, flags: list[str], structure: dict) -> dict:
    return {
        "reaction_role": role,
        "flags": list(flags),
        "outcome": "product",
        "yield_value": 80,
        "yield_raw": "80%",
        "structure": copy.deepcopy(structure),
    }


def _insert_reaction(conn, reaction_id: str, *, paper_id: str, role: str, machine_flags: list[str],
                     machine_structure: dict, reviewed_flags: list[str] | None = None,
                     reviewed_structure: dict | None = None, review_status: str = "draft",
                     revision: int = 0, updated_at: str = NOW) -> None:
    machine = _payload(role, machine_flags, machine_structure)
    reviewed = _payload(role, reviewed_flags, reviewed_structure) if reviewed_structure is not None else None
    flags = reviewed_flags if reviewed_flags is not None else machine_flags
    conn.execute(
        "INSERT INTO reactions(reaction_id,paper_id,machine_payload,reviewed_payload,review_status,revision,"
        "outcome,yield_value,flags,structure_hash,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (
            reaction_id, paper_id,
            json.dumps(machine, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
            json.dumps(reviewed, ensure_ascii=False, sort_keys=True) if reviewed is not None else None,
            review_status, revision, "product", 80,
            json.dumps(flags, ensure_ascii=False),
            (reviewed_structure or machine_structure).get("structure_hash"),
            updated_at,
        ),
    )


def _insert_review(conn, reaction_id: str, *, reviewed_at: str = NOW, decision: str = "draft_edit",
                   reviewer: str = "chemex-rdkit-retro-template",
                   source: str = "w440-structure-completion") -> None:
    conn.execute(
        "INSERT INTO reviews(reaction_id,base_revision,revision,decision,changes,reviewer,reviewed_at,source,request_id) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (reaction_id, 0, 1, decision, "{}", reviewer, reviewed_at, source, f"request-{reaction_id}"),
    )


def _write_sidecar(data_dir: Path, reaction_id: str, *, new_hash: str, old_hash: str, at: str,
                   filename: str | None = None, revision: int = 1) -> Path:
    path = data_dir / "invalidations" / (filename or f"{reaction_id}-{new_hash[:12]}.json")
    path.write_text(json.dumps({
        "action": "invalidate_downstream_calculation_inputs",
        "at": at,
        "new_structure_hash": new_hash,
        "previous_structure_hash": old_hash,
        "reaction_id": reaction_id,
        "revision": revision,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _seed(tmp_path: Path, *, n_w440: int = 49, n_roles: int = 25, write_sidecars: bool = True,
          include_protected: bool = True) -> Path:
    """Temporary ChemEx data dir shaped like the live W440/W217 repair targets."""
    data = tmp_path / "data" / "reactions"
    data.mkdir(parents=True, exist_ok=True)
    (data / "invalidations").mkdir(exist_ok=True)
    valid = _valid_structure()
    conn = store.connect(data)
    try:
        for i in range(n_w440):
            if i == 0:
                reaction_id, role, extra, stale = "RXN-119191", "optimisation", ["OPTIMISATION_CONTROL"], True
            elif i == 1:
                reaction_id, role, extra, stale = "RXN-176529", "optimisation", ["MAIN_SI_VALUE_DIFFERS_REVIEW_REQUIRED"], True
            else:
                reaction_id, role, extra, stale = f"RXN-9{i:05d}", "scope", ["ENTRY_TEMP_TIME_NOT_RESOLVED"], False
            old_hash = _old_hash(reaction_id)
            reviewed_at = "2026-12-16T13:33:56Z" if i % 3 == 0 else NOW
            if stale:
                reviewed_flags = sorted(extra + ["PRODUCT_ONLY_STRUCTURE", "RING_ASSIGNMENT_AUTO_DERIVED"])
                machine_flags = sorted(extra + ["PRODUCT_ONLY_STRUCTURE"])
            else:
                reviewed_flags = sorted(extra + ["PRODUCT_NAME_TO_SMILES_OPSIN", "RING_ASSIGNMENT_AUTO_DERIVED"])
                machine_flags = ["BOND_MAPPING_NOT_AVAILABLE", "ENTRY_TEMP_TIME_NOT_RESOLVED",
                                 "PRODUCT_NAME_TO_SMILES_OPSIN", "STRUCTURE_PRODUCT_ONLY_REACTANTS_UNRESOLVED"]
            machine_structure = {"structure_status": "partial", "structure_hash": old_hash, "reaction_smiles": None}
            _insert_reaction(
                conn, reaction_id, paper_id="W4401793206", role=role, machine_flags=machine_flags,
                machine_structure=machine_structure, reviewed_flags=reviewed_flags,
                reviewed_structure=valid, review_status="draft", revision=1, updated_at=reviewed_at,
            )
            _insert_review(conn, reaction_id, reviewed_at=reviewed_at)
            if write_sidecars:
                _write_sidecar(data, reaction_id, new_hash=valid["structure_hash"], old_hash=old_hash,
                               at=SIDECAR_ATS[i % len(SIDECAR_ATS)])
        for i in range(n_roles):
            reaction_id = f"RXN-7{i:05d}"
            _insert_reaction(
                conn, reaction_id, paper_id="W2176528826", role="scope_candidate",
                machine_flags=["PRODUCT_NAME_TO_SMILES_OPSIN", "RING_ASSIGNMENT_AUTO_DERIVED"],
                machine_structure=valid, reviewed_flags=None, reviewed_structure=None,
                review_status="draft", revision=0, updated_at=NOW,
            )
        if include_protected:
            hc_old = _old_hash("RXN-HC-1")
            _insert_reaction(
                conn, "RXN-HC-1", paper_id="W2176528826", role="scope_candidate",
                machine_flags=[],
                machine_structure={"structure_status": "partial", "structure_hash": hc_old, "reaction_smiles": None},
                reviewed_flags=[], reviewed_structure=valid, review_status="human_confirmed",
                revision=1, updated_at=NOW,
            )
            _insert_review(conn, "RXN-HC-1", reviewed_at=NOW, decision="confirm",
                           reviewer="human-fixture", source="loopback-editor")
            _insert_reaction(
                conn, "RXN-REV-SCOPE", paper_id="W2176528826", role="scope_candidate",
                machine_flags=["RING_ASSIGNMENT_AUTO_DERIVED"], machine_structure=valid,
                reviewed_flags=["RING_ASSIGNMENT_AUTO_DERIVED"], reviewed_structure=valid,
                review_status="draft", revision=1, updated_at=NOW,
            )
        conn.commit()
    finally:
        conn.close()
    return data


def _rows(data_dir: Path) -> dict[str, dict]:
    conn = sqlite3.connect(data_dir / "chemex.sqlite3")
    conn.row_factory = sqlite3.Row
    try:
        return {row["reaction_id"]: dict(row) for row in conn.execute("SELECT * FROM reactions ORDER BY reaction_id")}
    finally:
        conn.close()


def _reviews(data_dir: Path) -> list[dict]:
    conn = sqlite3.connect(data_dir / "chemex.sqlite3")
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in conn.execute(
            "SELECT review_id,reaction_id,base_revision,revision,decision,changes,reviewer,reviewed_at,source,request_id "
            "FROM reviews ORDER BY review_id")]
    finally:
        conn.close()


def _read_report(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _actions_by_id(report: dict, section: str) -> dict[str, dict]:
    return {action["reaction_id"]: action for action in report[section]["actions"]}


# ---------------------------------------------------------------------------
# review._apply_changes flag cleanup
# ---------------------------------------------------------------------------


def test_apply_changes_clears_stale_flags_only_on_valid_completion():
    valid = _valid_structure()
    partial = copy.deepcopy(valid)
    partial["reaction_smiles"] = None
    partial["reactants"] = []
    partial["structure_status"] = "partial"
    stale_flags = [
        "BOND_MAPPING_NOT_AVAILABLE", "MISSING_RING_ASSIGNMENT", "OPTIMISATION_CONTROL",
        "PRODUCT_ONLY_STRUCTURE", "STRUCTURE_PRODUCT_ONLY_REACTANTS_UNRESOLVED",
        "STRUCTURE_NEEDS_REVIEW",
    ]
    payload = {"reaction_role": "optimisation", "flags": list(stale_flags), "structure": partial,
               "outcome": "product", "yield_value": 80, "yield_raw": "80%"}
    merged, structure, changed = review._apply_changes(payload, {"reaction_smiles": "C=C>>CC"})
    assert changed is True and structure["structure_status"] == "valid"
    assert merged["flags"] == ["OPTIMISATION_CONTROL"]
    assert "PRODUCT_ONLY_STRUCTURE" not in merged["flags"]
    assert "STRUCTURE_PRODUCT_ONLY_REACTANTS_UNRESOLVED" not in merged["flags"]
    assert "PRODUCT_ONLY_STRUCTURE" in payload["flags"]  # input is not mutated

    partial_payload = {"reaction_role": "optimisation", "flags": list(stale_flags), "structure": partial,
                       "outcome": "product", "yield_value": 80, "yield_raw": "80%"}
    merged_partial, structure_partial, changed_partial = review._apply_changes(
        partial_payload, {"reaction_smiles": "C=C>>"})
    assert changed_partial is True and structure_partial["structure_status"] == "partial"
    assert "PRODUCT_ONLY_STRUCTURE" in merged_partial["flags"]
    assert "STRUCTURE_PARTIAL_NO_PRODUCTS" in merged_partial["flags"]

    # A no-op validation of an already-valid structure also retires a leftover stale marker.
    valid_payload = {"reaction_role": "optimisation",
                     "flags": ["OPTIMISATION_CONTROL", "PRODUCT_ONLY_STRUCTURE"],
                     "structure": copy.deepcopy(valid), "outcome": "product", "yield_value": 80}
    merged_valid, structure_valid, changed_valid = review._apply_changes(valid_payload, {"notes": "checked"})
    assert changed_valid is False and structure_valid["structure_status"] == "valid"
    assert merged_valid["flags"] == ["OPTIMISATION_CONTROL"] and merged_valid["notes"] == "checked"


# ---------------------------------------------------------------------------
# repair_v2 dry-run / apply
# ---------------------------------------------------------------------------


def test_dry_run_default_is_read_only_and_reports_the_plan(tmp_path):
    data = _seed(tmp_path)
    db = data / "chemex.sqlite3"
    before_hash = _sha(db)
    before_rows = _rows(data)
    sidecars = sorted(path.name for path in (data / "invalidations").glob("*.json"))
    assert len(sidecars) == 49
    report_path = tmp_path / "dry_run_report.json"
    # --db alone is supported; the data dir is inferred from its parent.
    assert repair.main(["--db", str(db), "--report-json", str(report_path)]) == 0
    report = _read_report(report_path)
    assert report["mode"] == "dry-run" and report["db_sha256_after"] is None
    assert report["db_sha256_before"] == before_hash
    summary = report["summary"]
    assert summary["stale_flag_clear_planned"] == 2 and summary["stale_flag_cleared"] == 0
    assert summary["role_normalize_planned"] == 25 and summary["role_normalized"] == 0
    assert summary["sidecars_scanned"] == 49 and summary["sidecars_eligible"] == 49
    assert summary["sidecars_archived"] == 0 and summary["changed"] is False
    assert _actions_by_id(report, "stale_flags")["RXN-119191"]["action"] == "clear"
    assert _actions_by_id(report, "stale_flags")["RXN-176529"]["action"] == "clear"
    assert _sha(db) == before_hash and _rows(data) == before_rows
    assert sorted(path.name for path in (data / "invalidations").glob("*.json")) == sidecars
    assert not (data / "invalidations_archive").exists()
    assert all(Path(entry["path"]).is_file() for entry in report["invalidation_archive"]["eligible"])


def test_apply_clears_flags_archives_49_sidecars_and_normalizes_roles(tmp_path):
    data = _seed(tmp_path)
    db = data / "chemex.sqlite3"
    before = _rows(data)
    before_reviews = _reviews(data)
    before_hash = _sha(db)
    sidecar_names = sorted(path.name for path in (data / "invalidations").glob("*.json"))
    assert len(sidecar_names) == 49
    report_path = tmp_path / "apply_report.json"
    assert repair.main(["--data-dir", str(data), "--apply", "--report-json", str(report_path)]) == 0
    report = _read_report(report_path)
    assert report["mode"] == "apply" and report["invariants"]["violations"] == []
    summary = report["summary"]
    assert summary["stale_flag_clear_planned"] == 2 and summary["stale_flag_cleared"] == 2
    assert summary["role_normalize_planned"] == 25 and summary["role_normalized"] == 25
    assert summary["sidecars_scanned"] == 49 and summary["sidecars_archived"] == 49
    assert summary["sidecars_left_in_place"] == 0
    assert summary["human_confirmed_rows_changed"] == 0
    assert summary["reviews_unchanged"] is True and summary["revisions_unchanged"] is True
    assert summary["changed"] is True
    after = _rows(data)

    target_expectations = {
        "RXN-119191": ["OPTIMISATION_CONTROL", "RING_ASSIGNMENT_AUTO_DERIVED"],
        "RXN-176529": ["MAIN_SI_VALUE_DIFFERS_REVIEW_REQUIRED", "RING_ASSIGNMENT_AUTO_DERIVED"],
    }
    for reaction_id, expected_flags in target_expectations.items():
        old_row, new_row = before[reaction_id], after[reaction_id]
        assert new_row["flags"] == json.dumps(expected_flags, ensure_ascii=False)
        old_payload = json.loads(old_row["reviewed_payload"])
        new_payload = json.loads(new_row["reviewed_payload"])
        assert new_payload["flags"] == expected_flags
        assert "PRODUCT_ONLY_STRUCTURE" in old_payload["flags"]
        expected_payload = copy.deepcopy(old_payload)
        expected_payload["flags"] = expected_flags
        assert new_payload == expected_payload  # every non-flags payload field is preserved
        assert new_row["reviewed_payload"] == old_row["reviewed_payload"].replace(
            '"PRODUCT_ONLY_STRUCTURE", ', "")  # the raw JSON diff is only the retired flag
        assert new_row["machine_payload"] == old_row["machine_payload"]  # historical partial draft untouched
        for column in ("revision", "review_status", "updated_at", "structure_hash", "outcome", "yield_value"):
            assert new_row[column] == old_row[column]
        assert new_row["revision"] == 1 and new_row["review_status"] == "draft"

    for i in range(25):
        reaction_id = f"RXN-7{i:05d}"
        old_row, new_row = before[reaction_id], after[reaction_id]
        old_payload = json.loads(old_row["machine_payload"])
        new_payload = json.loads(new_row["machine_payload"])
        assert old_payload["reaction_role"] == "scope_candidate"
        assert new_payload["reaction_role"] == "scope"
        expected_payload = copy.deepcopy(old_payload)
        expected_payload["reaction_role"] = "scope"
        assert new_payload == expected_payload
        assert new_row["machine_payload"] == old_row["machine_payload"].replace(
            '"reaction_role":"scope_candidate"', '"reaction_role":"scope"')
        assert new_row["reviewed_payload"] is None and new_row["revision"] == 0
        for column in old_row:
            if column != "machine_payload":
                assert new_row[column] == old_row[column]

    assert after["RXN-HC-1"] == before["RXN-HC-1"]  # human_confirmed row is untouchable
    assert after["RXN-REV-SCOPE"] == before["RXN-REV-SCOPE"]  # reviewed_payload/revision>0 role is not rewritten
    for reaction_id, old_row in before.items():
        if reaction_id in target_expectations:
            continue
        if reaction_id.startswith("RXN-7"):
            continue
        assert after[reaction_id] == old_row
    assert _reviews(data) == before_reviews
    for reaction_id, old_row in before.items():
        assert after[reaction_id]["revision"] == old_row["revision"]
        assert after[reaction_id]["review_status"] == old_row["review_status"]
        assert after[reaction_id]["updated_at"] == old_row["updated_at"]

    archive_dir = data / "invalidations_archive" / "superseded_20261216T133355Z"
    assert list((data / "invalidations").iterdir()) == []
    manifest_path = archive_dir / "manifest.json"
    assert manifest_path.is_file() and report["invalidation_archive"]["manifest"] == str(manifest_path)
    manifest = _read_report(manifest_path)
    assert manifest["count"] == 49 and len(manifest["files"]) == 49
    assert manifest["db_sha256_before"] == report["db_sha256_before"] == before_hash
    assert manifest["db_sha256_after"] == report["db_sha256_after"] == _sha(db)
    assert report["db_sha256_before"] != report["db_sha256_after"]
    assert report["invalidation_archive"]["manifest_sha256"] == _sha(manifest_path)
    assert {entry["file"] for entry in manifest["files"]} == set(sidecar_names)
    for entry in manifest["files"]:
        archived_file = archive_dir / entry["file"]
        assert archived_file.is_file() and _sha(archived_file) == entry["sha256_after"]
        assert entry["sha256_before"] == entry["sha256_after"]
        assert entry["at"] < report["final_review_at"]

    # Re-running --apply is a no-op and does not rewrite the manifest or DB.
    after_first = _rows(data)
    manifest_hash = _sha(manifest_path)
    rerun_report = tmp_path / "apply_report_rerun.json"
    assert repair.main(["--data-dir", str(data), "--apply", "--report-json", str(rerun_report)]) == 0
    second = _read_report(rerun_report)
    assert second["summary"]["changed"] is False
    assert second["summary"]["stale_flag_cleared"] == 0
    assert second["summary"]["stale_flag_already_clean"] == 2
    assert second["summary"]["role_normalized"] == 0 and second["summary"]["sidecars_archived"] == 0
    assert _rows(data) == after_first
    assert _sha(manifest_path) == manifest_hash == second["invalidation_archive"]["manifest_sha256"]


def test_apply_skips_invalid_structures_and_human_confirmed_rows(tmp_path):
    data = _seed(tmp_path, n_w440=3, n_roles=2)
    db = data / "chemex.sqlite3"
    conn = sqlite3.connect(db)
    try:
        payload = json.loads(conn.execute(
            "SELECT reviewed_payload FROM reactions WHERE reaction_id='RXN-119191'").fetchone()[0])
        payload["structure"]["structure_status"] = "partial"
        conn.execute("UPDATE reactions SET reviewed_payload=? WHERE reaction_id='RXN-119191'",
                     (json.dumps(payload, ensure_ascii=False, sort_keys=True),))
        conn.execute("UPDATE reactions SET review_status='human_confirmed' WHERE reaction_id='RXN-176529'")
        conn.commit()
    finally:
        conn.close()
    before = _rows(data)
    report_path = tmp_path / "skip_report.json"
    assert repair.main(["--data-dir", str(data), "--apply", "--report-json", str(report_path)]) == 0
    report = _read_report(report_path)
    actions = _actions_by_id(report, "stale_flags")
    assert actions["RXN-119191"]["action"] == "skip"
    assert actions["RXN-119191"]["reason"] == "structure_not_valid"
    assert actions["RXN-176529"]["action"] == "skip"
    assert actions["RXN-176529"]["reason"] == "human_confirmed_protected"
    assert report["summary"]["stale_flag_clear_planned"] == 0
    assert report["summary"]["stale_flag_skipped"] == 2
    assert report["summary"]["sidecars_archived"] == 2
    assert report["summary"]["sidecars_left_in_place"] == 1
    after = _rows(data)
    assert after["RXN-119191"]["flags"] == before["RXN-119191"]["flags"]
    assert after["RXN-176529"]["flags"] == before["RXN-176529"]["flags"]
    assert after["RXN-176529"] == before["RXN-176529"]
    left = {item["reaction_id"]: item["reasons"] for item in report["invalidation_archive"]["left_in_place"]}
    assert "human_confirmed_protected" in left["RXN-176529"]
    assert (data / "invalidations" / f"RXN-176529-{_valid_structure()['structure_hash'][:12]}.json").is_file()
    assert after["RXN-HC-1"] == before["RXN-HC-1"] and after["RXN-REV-SCOPE"] == before["RXN-REV-SCOPE"]
    assert [json.loads(after[f"RXN-7{i:05d}"]["machine_payload"])["reaction_role"] for i in range(2)] == ["scope", "scope"]
    assert report["invariants"]["violations"] == []


def test_archive_checks_leave_fresh_mismatched_malformed_and_human_confirmed_sidecars(tmp_path):
    data = _seed(tmp_path, n_w440=4, n_roles=0)
    valid_hash = _valid_structure()["structure_hash"]
    inv = data / "invalidations"
    # 1) sidecar exactly at the cutoff (not older than the final review)
    fresh = inv / f"RXN-176529-{valid_hash[:12]}.json"
    fresh_doc = json.loads(fresh.read_text(encoding="utf-8"))
    fresh_doc["at"] = NOW
    fresh.write_text(json.dumps(fresh_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    # 2) a later review turned its row human_confirmed: sidecar must be left alone
    conn = sqlite3.connect(data / "chemex.sqlite3")
    try:
        conn.execute("UPDATE reactions SET review_status='human_confirmed' WHERE reaction_id='RXN-900003'")
        conn.commit()
    finally:
        conn.close()
    # 3) a sidecar whose new hash does not match the current row structure hash
    bad_hash = "f" * 64
    mismatch_name = f"RXN-900003-{bad_hash[:12]}.json"
    _write_sidecar(data, "RXN-900003", new_hash=bad_hash, old_hash=_old_hash("RXN-900003"),
                   at="2026-12-16T13:19:59Z", filename=mismatch_name)
    # 4) malformed JSON
    (inv / "junk.json").write_text("{not json", encoding="utf-8")

    report_path = tmp_path / "archive_checks_report.json"
    assert repair.main(["--data-dir", str(data), "--apply", "--report-json", str(report_path)]) == 0
    report = _read_report(report_path)
    summary = report["summary"]
    assert summary["sidecars_scanned"] == 6
    assert summary["sidecars_eligible"] == 2 and summary["sidecars_archived"] == 2
    assert summary["sidecars_left_in_place"] == 4
    left = {item["file"]: item["reasons"] for item in report["invalidation_archive"]["left_in_place"]}
    assert "not_older_than_final_review" in left[fresh.name]
    assert "human_confirmed_protected" in left[f"RXN-900003-{valid_hash[:12]}.json"]
    assert "structure_hash_mismatch" in left[mismatch_name]
    assert "active_payload_structure_hash_mismatch" in left[mismatch_name]
    assert "invalid_json" in left["junk.json"]
    archive_dir = data / "invalidations_archive" / "superseded_20261216T133355Z"
    manifest = _read_report(archive_dir / "manifest.json")
    assert manifest["count"] == 2
    assert {entry["file"] for entry in manifest["files"]} == {
        f"RXN-119191-{valid_hash[:12]}.json", f"RXN-900002-{valid_hash[:12]}.json"}
    assert sorted(path.name for path in inv.iterdir()) == sorted([
        fresh.name, f"RXN-900003-{valid_hash[:12]}.json", mismatch_name, "junk.json"])
    assert report["invariants"]["violations"] == []


def test_apply_refuses_production_default_and_requires_explicit_isolated_path(tmp_path, capsys):
    if not repair.PRODUCTION_DB.is_file():
        pytest.skip("production database not present in this workspace")
    production_hash = _sha(repair.PRODUCTION_DB)
    inv_dir = repair.PRODUCTION_DATA_DIR / "invalidations"
    archive_dir = repair.PRODUCTION_DATA_DIR / "invalidations_archive"
    inv_before = sorted(p.name for p in inv_dir.glob("*.json"))
    archive_before = sorted(str(p.relative_to(archive_dir)) for p in archive_dir.rglob("*") if p.is_file()) if archive_dir.exists() else []
    assert repair.main(["--apply"]) == 2
    assert "isolated" in capsys.readouterr().err
    assert repair.main(["--apply", "--data-dir", str(repair.PRODUCTION_DATA_DIR)]) == 2
    assert repair.main(["--apply", "--db", str(repair.PRODUCTION_DB)]) == 2
    assert _sha(repair.PRODUCTION_DB) == production_hash
    # Production is already promoted in Stage 1 (invalidations archived).  The
    # guard test must hold for either pre- or post-promotion state: refuse and
    # leave both the DB bytes and the sidecar/archive inventory untouched.
    assert sorted(p.name for p in inv_dir.glob("*.json")) == inv_before
    archive_after = sorted(str(p.relative_to(archive_dir)) for p in archive_dir.rglob("*") if p.is_file()) if archive_dir.exists() else []
    assert archive_after == archive_before
