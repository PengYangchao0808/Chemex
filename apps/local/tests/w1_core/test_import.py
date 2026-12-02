"""Slice 2 gate A: V1 -> V2 import of the real public ``p05`` package.

Assertions are made against W0-A's golden fixtures and against the frozen V2
JSON Schema, not against hand-written expectations.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from chemex_local.workspace import compute_import_id, import_v1_package
from chemex_local.workspace.hashing import sha256_hex
from chemex_local.workspace.import_v1 import (
    ImportValidationError,
    import_v1_package_bytes,
    validate_v1_package,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
REACTION_SCHEMA = REPO_ROOT / "contracts" / "v2" / "schemas" / "model.reaction.schema.json"
PAPER_SCHEMA = REPO_ROOT / "contracts" / "v2" / "schemas" / "model.paper.schema.json"


def _validate(instance: dict, schema_path: Path) -> None:
    import jsonschema

    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(schema).validate(instance)


# --------------------------------------------------------------------------- #
# Gate A: six reactions, legacy tuple, seed-row anchors
# --------------------------------------------------------------------------- #


def test_p05_imports_exactly_six_reactions(p05_imported, p05_reactions_fixture):
    workspace, result = p05_imported
    assert result["paper_id"] == "p05"
    assert result["created"] is True
    assert result["reaction_count"] == 6
    assert result["new_reaction_count"] == 6
    assert result["seq"] == 1
    assert len(p05_reactions_fixture["reactions"]) == 6


def test_p05_reaction_ids_and_legacy_match_golden_fixture(p05_imported, p05_reactions_fixture):
    workspace, result = p05_imported
    ref = {"project_id": result["project_id"], "paper_id": result["paper_id"]}
    imported = workspace.paper_state(ref).reactions
    golden = {reaction["reaction_id"]: reaction for reaction in p05_reactions_fixture["reactions"]}

    assert set(imported) == set(golden), "reaction ids must be byte-identical to the golden fixture"
    for reaction_id, reaction in imported.items():
        assert reaction["legacy"] == golden[reaction_id]["legacy"]
        assert reaction["version"] == 1
        assert reaction["status"] == "pending"
        assert reaction["template_ref"] is None
        assert reaction["source_crops"] == []
        assert reaction["entry_label"] == golden[reaction_id]["entry_label"]
        # V1 does not link structures, so every slot stays unresolved.
        for participant in reaction["reactants"] + reaction["reagents"] + reaction["products"]:
            assert participant["structure"]["state"] == "unresolved"
            assert participant["structure"]["value"] is None
        assert all(check["result"] == "unchecked" for check in reaction["checks"].values())


def test_p05_seed_row_anchors_are_sheet1_rows_13_to_18(p05_imported, p05_reactions_fixture):
    workspace, result = p05_imported
    ref = {"project_id": result["project_id"], "paper_id": result["paper_id"]}
    reactions = workspace.paper_state(ref).reactions
    golden = {reaction["reaction_id"]: reaction for reaction in p05_reactions_fixture["reactions"]}

    observed = []
    for reaction_id in sorted(reactions, key=lambda rid: reactions[rid]["entry_label"]):
        reaction = reactions[reaction_id]
        evidence = reaction["evidence"]
        assert len(evidence) == 1
        anchor = evidence[0]["anchor"]
        assert anchor["kind"] == "seed_row"
        assert anchor["sheet"] == "Sheet1"
        assert anchor["row"] == 13 + int(reaction["entry_label"]) - 10
        # V1 supplies sheet/row/entry only; the importer does not invent a cell.
        assert anchor["cell"] is None
        assert evidence[0]["entry_label"] == reaction["entry_label"]
        assert evidence[0]["quote"] == golden[reaction_id]["evidence"][0]["quote"]
        assert evidence[0]["source_id"] == "src_workbook"
        observed.append((reaction["entry_label"], anchor["sheet"], anchor["row"]))
    assert observed == [
        ("10", "Sheet1", 13),
        ("11", "Sheet1", 14),
        ("12", "Sheet1", 15),
        ("13", "Sheet1", 16),
        ("14", "Sheet1", 17),
        ("15", "Sheet1", 18),
    ]


def test_p05_yields_are_preserved_verbatim(p05_imported, p05_reactions_fixture):
    workspace, result = p05_imported
    ref = {"project_id": result["project_id"], "paper_id": result["paper_id"]}
    imported = workspace.paper_state(ref).reactions
    golden = {reaction["reaction_id"]: reaction for reaction in p05_reactions_fixture["reactions"]}

    for reaction_id, reaction in imported.items():
        for index, outcome in enumerate(reaction["outcomes"]):
            assert outcome["yield"] == golden[reaction_id]["outcomes"][index]["yield"]
        # "n.r." must stay not_reported, never 0.
        if reaction["entry_label"] == "10":
            measure = reaction["outcomes"][0]["yield"]["value"]["measure"]
            assert measure["raw"] == "n.r."
            assert measure["operator"] == "not_reported"
            assert measure["value"] is None
        else:
            measure = reaction["outcomes"][0]["yield"]["value"]["measure"]
            assert measure["raw"].endswith("%")
            assert isinstance(measure["value"], int)


def test_p05_condition_mapping_matches_golden_fixture(p05_imported, p05_reactions_fixture):
    workspace, result = p05_imported
    ref = {"project_id": result["project_id"], "paper_id": result["paper_id"]}
    imported = workspace.paper_state(ref).reactions
    golden = {reaction["reaction_id"]: reaction for reaction in p05_reactions_fixture["reactions"]}

    for reaction_id, reaction in imported.items():
        for key in ("temperature", "time", "concentration", "solvents", "equivalents", "other"):
            assert reaction["conditions"][key] == golden[reaction_id]["conditions"][key], key
        assert reaction["description"] == golden[reaction_id]["description"]


def test_p05_paper_follows_migration_rules(p05_imported, p05_paper_fixture):
    workspace, result = p05_imported
    paper = workspace.paper_state(
        {"project_id": result["project_id"], "paper_id": result["paper_id"]}
    ).paper
    assert paper["paper_id"] == p05_paper_fixture["paper_id"]
    assert paper["templates"] == [], "a template without a molblock must not be migrated"
    assert paper["sources"] == p05_paper_fixture["sources"]
    assert paper["schema_version"] == "2.0.0"


def test_imported_documents_validate_against_v2_schema(p05_imported):
    workspace, result = p05_imported
    ref = {"project_id": result["project_id"], "paper_id": result["paper_id"]}
    state = workspace.paper_state(ref)
    _validate(state.paper, PAPER_SCHEMA)
    for reaction in state.reactions.values():
        _validate(reaction, REACTION_SCHEMA)


def test_imported_reaction_file_matches_replay(p05_imported):
    workspace, result = p05_imported
    from chemex_local.workspace import replay_paper

    ref = {"project_id": result["project_id"], "paper_id": result["paper_id"]}
    on_disk = json.loads(
        workspace.paper_file(ref["project_id"], ref["paper_id"], "reactions.json").read_text(
            encoding="utf-8"
        )
    )
    assert replay_paper(workspace, ref) == on_disk


# --------------------------------------------------------------------------- #
# Idempotency, baseline archive, inbox
# --------------------------------------------------------------------------- #


def test_second_delivery_adds_nothing(p05_imported, p05_package_path):
    workspace, first = p05_imported
    ref = {"project_id": first["project_id"], "paper_id": first["paper_id"]}
    journal = workspace.journal_path(ref["project_id"], ref["paper_id"])

    second = import_v1_package(workspace, p05_package_path, first["project_id"])
    assert second["created"] is False
    assert second["import_id"] == first["import_id"]
    assert second["seq"] == first["seq"]
    assert second["new_reaction_count"] == 0
    assert second["reaction_count"] == 6
    assert len(journal.read_bytes().splitlines()) == 1, "a replay must not append a journal line"

    # A third delivery through the byte API is idempotent too.
    third = import_v1_package_bytes(
        workspace, p05_package_path.read_bytes(), first["project_id"], filename=p05_package_path.name
    )
    assert third["import_id"] == first["import_id"]
    assert len(journal.read_bytes().splitlines()) == 1


def test_baseline_bytes_are_archived_verbatim(p05_imported, p05_package_path):
    workspace, result = p05_imported
    digest = sha256_hex(p05_package_path.read_bytes())
    assert digest == result["package_sha256"]
    archived = workspace.content_path(result["project_id"], result["paper_id"], "baseline", digest)
    assert archived.is_file()
    assert archived.name == f"{digest}.review-package.json"
    assert archived.read_bytes() == p05_package_path.read_bytes()


def test_inbox_record_is_written(p05_imported):
    workspace, result = p05_imported
    inbox_dir = workspace.inbox_dir(result["project_id"], result["paper_id"])
    record_path = inbox_dir / "imported" / f"{result['import_id']}.import.json"
    assert record_path.is_file()
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["import_id"] == result["import_id"]
    assert record["package_sha256"] == result["package_sha256"]
    assert len(record["reaction_ids"]) == 6
    assert record["created"] is True


def test_import_record_stays_out_of_the_inbound_inbox(p05_imported):
    """The provenance record must not look like a package awaiting import.

    Regression guard: the record used to be written to ``inbox/<import_id>.json``,
    which the watcher then picked up and failed to import on the next start.
    ``inbox/`` top level must hold only packages the extraction agent dropped in.
    """
    workspace, result = p05_imported
    inbox_dir = workspace.inbox_dir(result["project_id"], result["paper_id"])
    stray = [p.name for p in inbox_dir.iterdir() if p.is_file()]
    assert stray == [], f"inbox/ top level must stay empty after an import, found {stray}"


def test_import_id_is_deterministic():
    first = compute_import_id("proj_a", "p05", "B02-p05-r1", "f" * 64)
    assert first == compute_import_id("proj_a", "p05", "B02-p05-r1", "f" * 64)
    assert len(first) == 32
    assert first != compute_import_id("proj_b", "p05", "B02-p05-r1", "f" * 64)
    assert first != compute_import_id("proj_a", "p05", "B02-p05-r2", "f" * 64)


def test_same_package_into_two_projects_yields_two_papers(p05_package_path, tmp_path):
    from chemex_local.workspace import open_workspace

    workspace = open_workspace(tmp_path / "ws")
    first = import_v1_package(workspace, p05_package_path, "proj_a")
    second = import_v1_package(workspace, p05_package_path, "proj_b")
    assert first["import_id"] != second["import_id"]
    assert first["reaction_count"] == second["reaction_count"] == 6
    state_a = workspace.paper_state({"project_id": "proj_a", "paper_id": "p05"})
    state_b = workspace.paper_state({"project_id": "proj_b", "paper_id": "p05"})
    assert set(state_a.reactions).isdisjoint(state_b.reactions)


# --------------------------------------------------------------------------- #
# Validation and edge cases
# --------------------------------------------------------------------------- #


def test_invalid_package_is_rejected_before_any_write(workspace, p05_package, p05_package_path):
    broken = dict(p05_package)
    broken["schemaVersion"] = "9.9.9"
    with pytest.raises(ImportValidationError):
        import_v1_package_bytes(workspace, json.dumps(broken).encode("utf-8"), "proj_public_demo")
    assert not workspace.journal_path("proj_public_demo", "p05").exists()


def test_non_json_bytes_are_rejected(workspace):
    with pytest.raises(ImportValidationError):
        import_v1_package_bytes(workspace, b"\x00\x01not json", "proj_public_demo")


def test_v1_schema_validation_accepts_the_public_package(p05_package):
    validate_v1_package(p05_package)


def test_unsafe_v1_paper_id_is_encoded(workspace, p05_package):
    # The V1 id pattern allows ':', which is illegal in a Windows path segment.
    package = dict(p05_package)
    package["paperId"] = "p:05"
    result = import_v1_package_bytes(workspace, json.dumps(package).encode("utf-8"), "proj_public_demo")
    assert result["paper_id"] == "p%3A05"
    assert result["reaction_count"] == 6
    state = workspace.paper_state({"project_id": "proj_public_demo", "paper_id": "p%3A05"})
    # The reaction id encodes the *portable* paper id, so decoding must give it back.
    from chemex_local.workspace import decode_reaction_id

    for reaction_id in state.reactions:
        parts = decode_reaction_id(reaction_id)
        assert parts["paper_id"] == "p%3A05"
        assert parts["experiment_id"].startswith("exp_")


def test_v1_flags_are_carried_as_auto_flags(p05_imported, p05_package):
    workspace, result = p05_imported
    ref = {"project_id": result["project_id"], "paper_id": result["paper_id"]}
    reactions = workspace.paper_state(ref).reactions
    v1_flag_ids = {flag["flagId"] for flag in p05_package["flags"]}
    for reaction in reactions.values():
        codes = {flag["code"] for flag in reaction["auto_flags"]}
        assert "SEED_ROW_ANCHOR" in codes, "the package-level seed-row warning must reach every reaction"
        assert all(flag["rule_version"] == "v1-migration/1.0.0" for flag in reaction["auto_flags"])
        assert {flag["flag_id"] for flag in reaction["auto_flags"]} <= v1_flag_ids
    # exp_10 references the yield-n.r. experiment flag.
    exp10 = next(reaction for reaction in reactions.values() if reaction["entry_label"] == "10")
    assert any(flag["flag_id"] == "flag_yield_nr" for flag in exp10["auto_flags"])
