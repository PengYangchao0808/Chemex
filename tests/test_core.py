from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

import pymupdf as fitz
import pytest

from chemex import cache, store, validate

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
    # Isomeric fake-macrocycle ring-rewiring (W2622800981:S4-2 regression guard).
    s3e = "Cc1ccc(C2C(S(=O)(=O)c3ccccc3)C(S(=O)(=O)c3ccccc3)ON2C)c(C)c1"
    s4_bad = "Cc1ccc(C2C=CC=CC=C3N(C)OC(=C2)S3(=O)=O)c(C)c1"
    s4_true = "Cc1ccc(C2C=C(S(=O)(=O)c3ccccc3)ON2C)c(C)c1"
    _, bad_flags, bad_status = validate.validate_structure({**VALID_STRUCTURE, "reaction_smiles": f"{s3e}>>{s4_bad}"})
    assert bad_status == "needs_review"
    assert {"NONAROM_POLYENE_RING", "UNEXPECTED_MACROCYCLE", "AROMATIC_RING_LOST", "STRUCTURE_NEEDS_REVIEW"} <= set(bad_flags)
    _, ok_flags, ok_status = validate.validate_structure({**VALID_STRUCTURE, "reaction_smiles": f"{s3e}>>{s4_true}"})
    assert ok_status == "valid" and ok_flags == []
    # Global reactant fake 8-ring polyene + aromaticity jump (W2087617810:S5-1 regression guard).
    r12h_bad = "CC1(CO)ON=C2CC=CC=CC=C21"
    p13 = "C[C@@]1(C(=O)O)CC(c2ccccc2)=NO1"
    sf_12h = validate.structure_sanity_flags([r12h_bad], [p13])
    assert {"NONAROM_POLYENE_RING", "REACTANT_AROMATIC_MISMATCH"} <= set(sf_12h)
    assert validate.structure_sanity_flags(["C[C@@]1(CO)CC(c2ccccc2)=NO1"], [p13]) == []
    # Fused 6-membered N-O ring expansion (W2078036401:9/10) vs bridged azepane-isoxazolidine (W1963932473:19b).
    assert "SUSPICIOUS_6RING_NO" in validate.molecule_sanity_flags("CC(=O)OC1CC(C)C2=NOCC3CCC(C)(C)C1C23C")
    assert validate.molecule_sanity_flags("CCOC(=O)[C@@H]1[C@@H]2CCC[N@@](O2)[C@@H]1c1ccccc1") == []
    # Duplicate isomer products (W2968626954:T1-1..10 regression guard).
    s3aa = "c1ccc([C@H]2[C@H]3[C@@H](ON2c2ccccc2)[C@H]2O[C@@H]3c3ccccc32)cc1"
    s3aa_p = "c1ccc([C@@H]2[C@H]3[C@@H](ON2c2ccccc2)[C@H]2O[C@@H]3c3ccccc32)cc1"
    assert "DUPLICATE_PRODUCT_ISOMERS" in validate.structure_sanity_flags(["C=C"], [s3aa, s3aa])
    assert "DUPLICATE_PRODUCT_ISOMERS" not in validate.structure_sanity_flags(["C=C"], [s3aa, s3aa_p])




def test_sqlite_backup_api_migration_and_public_view(tmp_path):
    data = tmp_path / "data" / "reactions"
    data.mkdir(parents=True)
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

    first = cache.parse_document(pdf, tmp_path / "data" / "reactions", parser=parser)
    assert first["from_cache"] is False and calls
    sha = cache.sha256_file(pdf)
    assert first["parse_key"] == cache.parse_key(sha)
    assert first["parse_key"] == cache.sha256_text(sha + cache.PARSER_VERSION + cache.PARSER_CONFIG_HASH)
    assert (Path(first["parse_dir"]) / "content.md").is_file()
    assert (Path(first["parse_dir"]) / "layout.json").is_file()
    assert (Path(first["parse_dir"]) / "images").is_dir()
    assert (Path(first["parse_dir"]) / "complete.json").is_file()
    count = len(calls)
    second = cache.parse_document(pdf, tmp_path / "data" / "reactions", parser=parser)
    assert second["from_cache"] is True and len(calls) == count
    (Path(second["parse_dir"]) / "content.md").write_text("corrupted", encoding="utf-8")
    recovered = cache.parse_document(pdf, tmp_path / "data" / "reactions", parser=parser)
    assert recovered["from_cache"] is False and recovered["cache_recovered"] is True
    assert len(calls) == count + 1
    assert cache.parse_document(pdf, tmp_path / "data" / "reactions", parser=parser)["from_cache"] is True


def test_parse_cache_prefers_sqlite_document_state_and_rebuilds_pending(tmp_path):
    pdf = make_pdf(tmp_path / "paper.pdf", "Intramolecular nitrone cycloaddition gave product in 78% yield.")
    data = tmp_path / "data" / "reactions"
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
