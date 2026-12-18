from __future__ import annotations


from chemex import store, v2_phase1
from chemex.extract import _resolve_parser


def test_reaction_label_handles_w217_w440_and_optimisation_entry_labels():
    assert v2_phase1.reaction_label({"entry_label": "SI p.2 · named-4a · 4a · 86%"}) == "4a"
    assert v2_phase1.reaction_label({"entry_label": "MAIN p.5 · named-4o · 4o · 82%"}) == "4o"
    assert v2_phase1.reaction_label({"entry_label": "SI p.3 · 3ab isolated product"}) == "3ab"
    assert v2_phase1.reaction_label({"entry_label": "Table 1 entry 7 · 3ab (Fe(OTf)2)"}) == "3ab"
    assert v2_phase1.reaction_label({"entry_label": "no label"}) is None


def test_docling_document_keys_update_only_matching_sha(tmp_path):
    data = tmp_path / "02_reactions"; conn = store.connect(data)
    try:
        conn.execute("INSERT INTO documents(doc_id,paper_id,doc_type,source_path,document_sha256,parse_key,parse_status,parser_version,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                     ("D1", "P1", "main", "a.pdf", "sha1", "old", "complete", "old-v1", "2026-01-01T00:00:00Z"))
        conn.commit()
        r = v2_phase1.apply_docling_document_keys(conn, {"documents": [
            {"ok": True, "doc_id": "D1", "document_sha256": "sha1", "parse_key": "new", "parser_version": "chemex-docling-2.159.1-assets-v1"},
            {"ok": True, "doc_id": "D1", "document_sha256": "wrong", "parse_key": "new2", "parser_version": "v2"},
            {"ok": False, "doc_id": "D1", "parse_key": "bad"}],}, now="2026-12-18T00:00:00Z")
        assert r["documents_updated"] == 1 and r["skipped"] == ["D1"]
        row = conn.execute("SELECT parse_key, parser_version, parsed_at FROM documents WHERE doc_id=?", ("D1",)).fetchone()
        assert tuple(row) == ("new", "chemex-docling-2.159.1-assets-v1", "2026-12-18T00:00:00Z")
    finally: conn.close()


def test_compact_ms_keeps_audit_fields_and_record_count():
    recs = [{"status": "HRMS_MATCH", "record_id": "hrms-1", "is_high_res": True}]
    v = v2_phase1._compact_ms({"status": "HRMS_MATCH", "ion_type": "[M+H]+", "calcd": 1.0, "found": 1.0}, recs)
    assert v["record_count"] == 1 and v["records"] == recs and v["status"] == "HRMS_MATCH"

def test_resolve_parser_exposes_docling_version_and_callback(tmp_path):
    data = tmp_path / "02_reactions"; conn = store.connect(data)
    try:
        fn, version, chash = _resolve_parser("docling", {"doc_id": "D", "paper_id": "P", "doc_type": "main"}, conn, data)
        assert callable(fn) and fn.__name__ == "docling_parser"
        assert version.startswith("chemex-docling-") and len(chash) == 64
        pfn, pversion, phash = _resolve_parser("pymupdf", {"doc_id": "D"}, conn, data)
        assert pfn is None and pversion == "chemex-pymupdf-block-2"
        try: _resolve_parser("unknown", {"doc_id": "D"}, conn, data)
        except ValueError: pass
        else: raise AssertionError("unknown parser accepted")
    finally: conn.close()
