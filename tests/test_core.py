from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

import pymupdf as fitz
import pytest

from chemex import cache, store, validate
from chemex.extract import documents_from_manifest, extraction_key, run_extract

YIELD_PRODUCT = "C=CC>>CCC"
VALID_STRUCTURE = {
    "reaction_smiles": YIELD_PRODUCT,
    "dipole_class": "test dipole", "dipolarophile_class": "test dipolarophile",
    "formed_bonds": [], "broken_bonds": [], "formed_ring_sizes": [],
    "target_carbocycle_sizes": [], "author_ring_description": "test only",
    "ring_assignment": "test only",
}


def make_pdf(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text((50, 72), text, fontsize=12)
    doc.save(str(path))
    doc.close()
    return path


def draft_for(paper_id: str, doc_id: str, quote: str, *, smiles: str = YIELD_PRODUCT) -> dict:
    structure = dict(VALID_STRUCTURE)
    structure["reaction_smiles"] = smiles
    return {
        "paper_id": paper_id, "entry_label": "test key step", "series_key": "series-test",
        "tier": 1, "reaction_role": "key_step", "reaction_title": "Test nitrone cycloaddition",
        "doc_id": doc_id, "yield_raw": "78%", "yield_type": "isolated", "yield_scope": "single_step",
        "conditions": {"solvent": "toluene", "temperature_c": 110, "time_h": 12, "reagents": []},
        "selectivity": {"dr": None, "ee": None, "er": None, "regioselectivity": None},
        "structure": structure, "flags": [], "notes": "synthetic test fixture",
        "series": {"substrate_general": None, "general_conditions": None,
                   "general_procedure_text": None, "source_locator": "test", "inheritance": []},
        "evidence": [{"doc_id": doc_id, "quote": quote, "evidence_type": "text", "field_path": "yield_raw"}],
    }


@pytest.mark.parametrize(("raw", "outcome", "value", "lower", "upper"), [
    ("85%", "product", 85, 85, 85), ("0%", "zero_yield", 0, 0, 0),
    ("NR", "no_reaction", None, None, None), ("Trace", "trace", None, None, None),
    ("<5%", "below_limit", None, None, 5), ("Decomposition", "decomposition", None, None, None),
    ("not reported", "not_reported", None, None, None), ("78–81%", "product", None, 78, 81),
])
def test_yield_ledger(raw, outcome, value, lower, upper):
    y = validate.standardize_yield(raw, "isolated", "single_step")
    assert (y["outcome"], y["yield_value"], y["yield_lower"], y["yield_upper"]) == (outcome, value, lower, upper)
    assert y["yield_raw"] == raw


def test_yield_never_turns_nr_or_trace_into_zero():
    for raw in ("NR", "Trace"):
        y = validate.standardize_yield(raw)
        assert y["outcome"] != "zero_yield"
        assert y["yield_value"] is None
    y = validate.standardize_yield("52% over 3 steps")
    assert y["yield_scope"] == "sequence" and y["yield_value"] == 52


def test_structure_validation_preserves_ring_fields_and_flags_invalid_smiles():
    good, flags, status = validate.validate_structure(VALID_STRUCTURE)
    assert status == "valid" and flags == []
    for key in ("dipole_class", "dipolarophile_class", "formed_bonds", "broken_bonds",
                "formed_ring_sizes", "target_carbocycle_sizes", "author_ring_description", "ring_assignment"):
        assert key in good
    bad, flags, status = validate.validate_structure({**VALID_STRUCTURE, "reaction_smiles": "not-a-smiles>>CC"})
    assert status == "invalid" and "STRUCTURE_INVALID" in flags
    partial, flags, status = validate.validate_structure({**VALID_STRUCTURE, "reaction_smiles": None,
                                                            "products": ["CC"]})
    assert status == "partial" and "STRUCTURE_PARTIAL_NO_REACTANTS" in flags and partial["structure_hash"]
    # P1-3: every unresolved structure carries the same canonical flag set.
    unresolved, flags, status = validate.validate_structure({"reaction_smiles": None})
    assert status == "unresolved"
    assert set(validate.UNRESOLVED_FLAGS) | {"STRUCTURE_NEEDS_REVIEW"} <= set(flags)
    assert "STRUCTURE_UNRESOLVED_NO_SMILES" in flags


def test_extract_persists_structure_validator_flags_alongside_draft_flags(tmp_path):
    """P1-3 regression: extract.py used to drop validate_structure()[1]; the stored
    reaction flags must be draft flags ∪ validator flags ∪ evidence flags, in both
    reactions.flags and machine_payload.flags."""
    pdf = make_pdf(tmp_path / "papers" / "W280" / "paper.pdf", "A name-only product gave 55% yield.")
    data = tmp_path / "02_reactions"
    unresolved = draft_for("W280", "W280-main", "A name-only product gave 55% yield.", smiles=None)
    unresolved["structure"] = {**VALID_STRUCTURE, "reaction_smiles": None, "reactants": [], "products": []}
    unresolved["flags"] = ["LEGACY_AUTO_MAIN_TEXT_BLOCK"]              # legacy-engine draft flag
    unresolved["entry_label"] = "unresolved entry"
    resolved = draft_for("W280", "W280-main", "A name-only product gave 55% yield.")
    resolved["flags"] = []; resolved["entry_label"] = "resolved entry"
    draft_file = tmp_path / "drafts.json"
    draft_file.write_text(json.dumps([unresolved, resolved]), encoding="utf-8")
    run_extract(data_dir=data, pdf_dir=pdf.parent, tier=1, draft_file=draft_file)
    conn = sqlite3.connect(data / "chemex.sqlite3")
    try:
        stored = [(json.loads(p)["entry_label"], json.loads(f), json.loads(p)["flags"]) for f, p in conn.execute(
            "SELECT flags, machine_payload FROM reactions")]
    finally:
        conn.close()
    rows = {label: (flags, payload_flags) for label, flags, payload_flags in stored}
    unresolved_flags, unresolved_payload_flags = rows["unresolved entry"]
    assert "LEGACY_AUTO_MAIN_TEXT_BLOCK" in unresolved_flags                 # draft flag kept
    assert {"STRUCTURE_INCOMPLETE", "STRUCTURE_UNRESOLVED_NO_SMILES", "STRUCTURE_NEEDS_REVIEW"} <= set(unresolved_flags)
    assert unresolved_flags == sorted(set(unresolved_flags))                  # canonical order
    assert unresolved_payload_flags == unresolved_flags                       # payload.flags == reactions.flags
    resolved_flags, _ = rows["resolved entry"]
    assert not any(f.startswith("STRUCTURE_") for f in resolved_flags)       # a valid structure adds no flag


def test_sqlite_backup_api_migration_and_public_view(tmp_path):
    data = tmp_path / "02_reactions"
    data.mkdir()
    dbfile = data / "chemex.sqlite3"
    conn = sqlite3.connect(dbfile)
    conn.execute("CREATE TABLE old_data(x TEXT)")
    conn.execute("INSERT INTO old_data VALUES('keep')")
    conn.commit()
    conn.close()
    c = store.connect(data)
    try:
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"documents", "series", "reactions", "evidence", "reviews"} <= tables
        assert c.execute("PRAGMA user_version").fetchone()[0] == 1
        assert str(c.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal"
        assert c.execute("PRAGMA busy_timeout").fetchone()[0] == 30000
        assert c.execute("SELECT name FROM sqlite_master WHERE type='view' AND name='v_reactions_v1'").fetchone()
    finally:
        c.close()
    backups = list((data / "backups").glob("*.sqlite3"))
    assert len(backups) == 1
    b = sqlite3.connect(backups[0])
    assert b.execute("SELECT x FROM old_data").fetchone()[0] == "keep"
    b.close()
    store.connect(data).close()
    assert len(list((data / "backups").glob("*.sqlite3"))) == 1


def test_parse_cache_reuse_corruption_recovery_and_key_formula(tmp_path):
    pdf = make_pdf(tmp_path / "paper.pdf", "Intramolecular nitrone cycloaddition gave product in 78% yield.")
    calls = []

    def parser(path: Path, out: Path):
        calls.append(time.time())
        cache._builtin_parse(path, out)

    first = cache.parse_document(pdf, tmp_path / "02_reactions", parser=parser)
    assert first["from_cache"] is False and calls
    sha = cache.sha256_file(pdf)
    assert first["parse_key"] == cache.parse_key(sha)
    assert first["parse_key"] == cache.sha256_text(sha + cache.PARSER_VERSION + cache.PARSER_CONFIG_HASH)
    assert (Path(first["parse_dir"]) / "content.md").is_file()
    assert (Path(first["parse_dir"]) / "layout.json").is_file()
    assert (Path(first["parse_dir"]) / "images").is_dir()
    assert (Path(first["parse_dir"]) / "complete.json").is_file()
    count = len(calls)
    second = cache.parse_document(pdf, tmp_path / "02_reactions", parser=parser)
    assert second["from_cache"] is True and len(calls) == count
    (Path(second["parse_dir"]) / "content.md").write_text("corrupted", encoding="utf-8")
    recovered = cache.parse_document(pdf, tmp_path / "02_reactions", parser=parser)
    assert recovered["from_cache"] is False and recovered["cache_recovered"] is True
    assert len(calls) == count + 1
    assert cache.parse_document(pdf, tmp_path / "02_reactions", parser=parser)["from_cache"] is True


def test_parse_cache_prefers_sqlite_document_state_and_rebuilds_pending(tmp_path):
    pdf = make_pdf(tmp_path / "paper.pdf", "Intramolecular nitrone cycloaddition gave product in 78% yield.")
    data = tmp_path / "02_reactions"
    calls = []

    def parser(path: Path, out: Path):
        calls.append(time.time())
        cache._builtin_parse(path, out)

    first = cache.parse_document(pdf, data, parser=parser)
    assert first["from_cache"] is False and len(calls) == 1
    conn = store.connect(data)
    conn.execute("""INSERT INTO documents(doc_id,paper_id,doc_type,source_path,document_sha256,parse_key,
                    parse_status,parser_version,created_at) VALUES(?,?,?,?,?,?,?,?,?)""",
                 ("d1", "p", "main", "a.pdf", first["document_sha256"], first["parse_key"], "pending",
                  first["parser_version"], "now"))
    conn.commit()
    conn.close()
    rebuilt = cache.parse_document(pdf, data, parser=parser)
    assert rebuilt["from_cache"] is False and len(calls) == 2
    assert rebuilt["cache_recovered"] is True and rebuilt["corrupt_reason"] == "sqlite documents.parse_status=pending"
    conn = store.connect(data)
    conn.execute("UPDATE documents SET parse_status='complete'")
    conn.commit()
    conn.close()
    reused = cache.parse_document(pdf, data, parser=parser)
    assert reused["from_cache"] is True and reused["cache_source"] == "sqlite" and len(calls) == 2


def test_shared_pdfdir_manifest_cache_extraction_key_and_si_incremental(tmp_path):
    papers = tmp_path / "papers"
    p = papers / "p1"
    make_pdf(p / "paper.pdf", "Intramolecular nitrone cycloaddition gave product in 78% yield.")
    data = tmp_path / "02_reactions"
    first = run_extract(data_dir=data, pdf_dir=papers, tier=1)
    assert first["parser_invocations"] == 1 and first["extraction_invocations"] == 1
    assert first["ingested"] == 1 and first["evidence_rows"] == 1
    again = run_extract(data_dir=data, pdf_dir=papers, tier=1)
    assert again["parser_invocations"] == 0 and again["parser_cache_hits"] == 1
    assert again["documents"][0]["cache_source"] == "sqlite"
    assert again["extraction_invocations"] == 0 and again["extraction_cache_hits"] == 1
    assert again["ingested"] == 1

    manifest = tmp_path / "document_manifest.jsonl"
    manifest.write_text(json.dumps({"doc_id": "p1-main", "paper_id": "p1", "doc_type": "main",
                                    "pdf": "papers/p1/paper.pdf"}) + "\n", encoding="utf-8")
    rows = documents_from_manifest(manifest)
    assert rows[0]["paper_id"] == "p1" and Path(rows[0]["pdf_path"]).is_file()
    via_manifest = run_extract(data_dir=tmp_path / "mdata", manifest=manifest, tier=1)
    assert via_manifest["ingested"] == 1 and via_manifest["parser_invocations"] == 1

    make_pdf(p / "si" / "si.pdf", "General procedure nitrone cycloaddition product in 80% yield.")
    after_si = run_extract(data_dir=data, pdf_dir=papers, tier=1)
    assert after_si["parser_invocations"] == 1 and after_si["parser_cache_hits"] == 1
    assert after_si["extraction_invocations"] == 1
    tier2 = run_extract(data_dir=data, pdf_dir=papers, tier=2)
    assert tier2["parser_invocations"] == 0 and tier2["parser_cache_hits"] == 2
    assert tier2["extraction_invocations"] == 1
    prompt = run_extract(data_dir=data, pdf_dir=papers, tier=2, prompt_version="different-prompt")
    assert prompt["parser_invocations"] == 0 and prompt["extraction_invocations"] == 1
    conn = sqlite3.connect(data / "chemex.sqlite3")
    assert conn.execute("SELECT COUNT(*) FROM reactions").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM v_reactions_v1").fetchone()[0] == 1
    conn.close()


def test_pdfdir_single_paper_folder_and_flat_si_suffix_grouping(tmp_path):
    single = tmp_path / "one_paper"
    make_pdf(single / "paper.pdf", "nitrone cycloaddition 70% yield")
    make_pdf(single / "si" / "paper_si.pdf", "supporting nitrone cycloaddition 71% yield")
    rows = run_extract(data_dir=tmp_path / "single_data", pdf_dir=single)
    assert {d["paper_id"] for d in rows["documents"]} == {"one_paper"}
    assert {d["doc_type"] for d in rows["documents"]} == {"main", "si"}
    flat = tmp_path / "flat"
    make_pdf(flat / "paper1.pdf", "nitrone cycloaddition 70% yield")
    make_pdf(flat / "paper1_si.pdf", "supporting nitrone cycloaddition 71% yield")
    flat_rows = run_extract(data_dir=tmp_path / "flat_data", pdf_dir=flat)
    assert {d["paper_id"] for d in flat_rows["documents"]} == {"paper1"}
    assert {d["doc_type"] for d in flat_rows["documents"]} == {"main", "si"}


def test_extraction_key_includes_parsed_hashes_scope_prompt_and_model():
    infos = [{"doc_id": "a", "content_sha256": "c", "layout_sha256": "l"}]
    base = extraction_key(infos, "tier-1", "p1", {"m": 1})
    assert base != extraction_key([{**infos[0], "content_sha256": "c2"}], "tier-1", "p1", {"m": 1})
    assert base != extraction_key(infos, "tier-2", "p1", {"m": 1})
    assert base != extraction_key(infos, "tier-1", "p2", {"m": 1})
    assert base != extraction_key(infos, "tier-1", "p1", {"m": 2})


def test_rdkit_render_structure_outputs_vector_svg(tmp_path):
    good, _, status = validate.validate_structure(VALID_STRUCTURE)
    assert status == "valid"
    out = tmp_path / "valid.svg"
    assert validate.render_structure(good, out) == str(out)
    svg = out.read_text(encoding="utf-8")
    assert "<svg" in svg and "</svg>" in svg and "<path" in svg
    assert out.read_bytes()[:8] != b"\x89PNG\r\n\x1a\n"
    partial, flags, status = validate.validate_structure({**VALID_STRUCTURE, "reaction_smiles": None,
                                                           "products": ["CC", "CCO"]})
    assert status == "partial" and "STRUCTURE_PARTIAL_NO_REACTANTS" in flags
    out2 = tmp_path / "partial.svg"
    assert validate.render_structure(partial, out2) == str(out2)
    assert "<svg" in out2.read_text(encoding="utf-8")
    unresolved, _, status = validate.validate_structure({"reaction_smiles": None})
    assert status == "unresolved" and validate.render_structure(unresolved, tmp_path / "none.svg") is None
