"""Read RPH/ML/XLSX as downstream consumers and reject provenance leaks."""

from __future__ import annotations

import csv
import io
import json
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from chemex_local.api.content_routes import SUPPORTED_EXPORTS, export_archive
from chemex_local.app import create_app
from chemex_local.publication import apply_patch, export_reviewed, publish
from fixtures import review_verify

REF = {"project_id": "proj_public_demo", "paper_id": "p05"}
REVIEWER_A = {"actor_id": "actor_export_a", "display_name": "Export Reviewer A"}
REVIEWER_B = {"actor_id": "actor_export_b", "display_name": "Export Reviewer B"}
EXPECTED_SUFFIX = {
    "review-package": ".review-package.json",
    "experiments": ".experiments.csv",
    "ml-dataset": ".ml-dataset.csv",
    "rph": ".rph.jsonl",
    "xlsx": ".xlsx",
    "verified-sdf": ".verified-sdf",
}


def _reviewed_p05(workspace, cloud):
    published = publish(workspace, REF["project_id"], client=cloud)
    reaction_ids = sorted(workspace.paper_state(REF).reactions)
    review_verify(cloud, published["publication_id"], REF["paper_id"], actor=REVIEWER_A, reaction_id=reaction_ids[0])
    review_verify(cloud, published["publication_id"], REF["paper_id"], actor=REVIEWER_B, reaction_id=reaction_ids[1])
    patch = cloud.export_patch(published["publication_id"], REF["paper_id"])
    apply_patch(workspace, patch, **REF)
    return patch, set(reaction_ids[2:])


def _jsonl(payload: bytes) -> list[dict]:
    return [json.loads(line) for line in payload.decode("utf-8").splitlines() if line]


def test_rph_and_ml_are_real_tables_with_only_verified_rows_and_trace(p05_workspace, cloud):
    patch, unreviewed = _reviewed_p05(p05_workspace, cloud)
    reviewed = {event["reaction_id"] for event in patch["events"]}
    exported = export_reviewed(
        p05_workspace,
        REF["project_id"],
        REF["paper_id"],
        formats=("rph", "ml-dataset"),
        publication_id=patch["publication_id"],
    )
    root = Path(exported["out_dir"])
    rph_path = next(root.rglob("*.rph.jsonl"))
    ml_json_path = next(root.rglob("*.ml-dataset.jsonl"))
    ml_csv_path = next(root.rglob("*.ml-dataset.csv"))

    rph = _jsonl(rph_path.read_bytes())
    ml = _jsonl(ml_json_path.read_bytes())
    with ml_csv_path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        csv_rows = list(reader)
        header = reader.fieldnames
    assert len(rph) == len(ml) == len(csv_rows) == 2
    assert {row["experimentId"] for row in rph} == {row["experimentId"] for row in ml} == {"exp_10", "exp_11"}
    for row in rph:
        assert row["experimentStatus"] == "human_confirmed"
        assert isinstance(row["conditions"], dict) and isinstance(row["outcomes"], list)
        assert isinstance(row["evidence"], list) and row["evidence"]
        assert all(outcome["status"] == "human_confirmed" for outcome in row["outcomes"])
    assert {"paperId", "runId", "revision", "experimentId", "temperatureValue", "yieldValue", "verified"} <= set(header)
    assert all(row["verified"] is True for row in ml)
    assert all(row["verified"] == "true" for row in csv_rows)
    assert {row["experimentId"] for row in csv_rows} == {row["experimentId"] for row in ml}

    trace = exported["trace"]
    assert {entry["reaction_id"] for entry in trace["reactions"]} == reviewed
    assert trace["event_count"] == len(patch["events"])
    assert all(set(item["event_ids"]) <= {event["event_id"] for event in patch["events"]} for item in trace["patches"])
    serialized_trace = json.dumps(trace)
    assert all(reaction_id not in serialized_trace for reaction_id in unreviewed)
    for file in exported["files"]:
        assert {item["reaction_id"] for item in file["reaction_versions"]} == reviewed


def test_verified_zip_excludes_proposals_and_journal_unless_journal_is_explicit(p05_workspace, cloud):
    patch, unreviewed = _reviewed_p05(p05_workspace, cloud)
    payload = export_archive(p05_workspace, REF["project_id"], "rph", verified_only=True)
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        names = archive.namelist()
        assert not any(name.endswith("review_log.jsonl") for name in names)
        assert not any("proposal" in name.lower() for name in names)
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["journal_archive"] == "excluded"
        bridge_name = next(name for name in names if name.endswith("export-manifest.json"))
        bridge = json.loads(archive.read(bridge_name))
        assert bridge["verified_only"] is True
        assert all(reaction_id not in json.dumps(bridge["trace"]) for reaction_id in unreviewed)

    archived = export_archive(
        p05_workspace, REF["project_id"], "rph", verified_only=True, archive_journal=True
    )
    with zipfile.ZipFile(io.BytesIO(archived)) as archive:
        journal_name = f"papers/{REF['paper_id']}/review_log.jsonl"
        assert journal_name in archive.namelist()
        assert archive.read(journal_name) == p05_workspace.journal_path(**REF).read_bytes()
        assert json.loads(archive.read("manifest.json"))["journal_archive"] == "full"


def test_http_supports_every_frozen_format_with_real_files(p05_workspace, cloud):
    _patch, _unreviewed = _reviewed_p05(p05_workspace, cloud)
    client = TestClient(create_app(p05_workspace.root))
    for format in SUPPORTED_EXPORTS:
        response = client.get(f"/api/v2/projects/{REF['project_id']}/exports/{format}?verified_only=true")
        assert response.status_code == 200, (format, response.text)
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            assert any(name.endswith(EXPECTED_SUFFIX[format]) for name in archive.namelist()), format
            assert not any(name.endswith("review_log.jsonl") for name in archive.namelist())


def test_v2_native_paper_without_a_legacy_run_exports_under_a_deterministic_run(media_workspace):
    """A paper ingested as Paper/Reaction JSON has no V1 ``legacy.run_id``. The
    real closure hit this: the project-level HTTP export answered 409
    ``run_ambiguous`` for the whole project. The V1 exporter needs one stable run
    id, so a deterministic one is derived instead of refusing the export."""
    from chemex_local.workspace.hashing import decode_reaction_id

    from fixtures import ingest_synthetic

    bundle = ingest_synthetic(media_workspace, project_id="proj_v2_native")
    paper_id = bundle["paper_id"]
    exported = export_reviewed(
        media_workspace, "proj_v2_native", paper_id, formats=("rph",), verified_only=False
    )
    assert exported["run_id"] == f"v2-{paper_id}"
    rph_path = next(Path(exported["out_dir"]).rglob("*.rph.jsonl"))
    rows = _jsonl(rph_path.read_bytes())
    assert {row["experimentId"] for row in rows} == {
        decode_reaction_id(reaction["reaction_id"])["experiment_id"] for reaction in bundle["reactions"]
    }


def test_xlsx_is_a_real_workbook_with_filtered_ml_and_experiment_sheets(p05_workspace, cloud):
    _patch, _unreviewed = _reviewed_p05(p05_workspace, cloud)
    payload = export_archive(p05_workspace, REF["project_id"], "xlsx", verified_only=True)
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        name = next(name for name in archive.namelist() if name.endswith(".xlsx"))
        workbook = load_workbook(io.BytesIO(archive.read(name)), read_only=True, data_only=True)
        assert workbook.sheetnames == ["ml-dataset", "experiments"]
        ml_rows = list(workbook["ml-dataset"].iter_rows(values_only=True))
        experiment_rows = list(workbook["experiments"].iter_rows(values_only=True))
        assert len(ml_rows) == len(experiment_rows) == 3  # header + two reviewed experiments
        ml_header = ml_rows[0]
        experiment_id_column = ml_header.index("experimentId")
        verified_column = ml_header.index("verified")
        assert {row[experiment_id_column] for row in ml_rows[1:]} == {"exp_10", "exp_11"}
        assert all(row[verified_column] is True for row in ml_rows[1:])
        workbook.close()
