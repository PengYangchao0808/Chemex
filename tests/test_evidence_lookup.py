"""Offline tests for the extraction design probe. No workspace documents needed."""

import json

import pytest

from chemex.benchmarks import evidence_lookup as probe
from chemex.benchmarks.evidence_replay import score


def test_preserves_labels_and_page_anchors():
    pages = [
        "acid (3a)\nFollowing the modified general procedure (48h),",
        "HRMS calculated 123.456, found: 123.457.\nester (3aa) HRMS found 202.010",
    ]
    data = {"pages": pages, "mass": list(probe.mass_candidates(pages))}
    indexes = [({"doc_id": "P-si-1"}, data)]
    (hit,) = probe.lookup(indexes, "3a")
    assert hit["heading"]["page"] == 1 and hit["page"] == 2
    assert hit["quote"].endswith("123.457")
    assert not list(probe.lookup(indexes, "48h"))
    assert not list(probe.lookup(indexes, "3a'"))


def test_ambiguous_isomers_share_a_candidate_with_warning():
    text = "isomers (3ea & 3ea'). HRMS m/z 123.456 found 123.457"
    indexes = [({"doc_id": "P-si-1"}, {"mass": list(probe.mass_candidates([text]))})]
    for key in ("3ea", "3ea'"):
        (hit,) = probe.lookup(indexes, key)
        assert hit["flags"] == ["SHARED_HEADING"]
        assert hit["heading"]["labels"] == ["3ea", "3ea'"]


def test_no_implied_mass_or_cross_record():
    pages = [
        "(3a) HRMS calcd for A 123.450. NMR 1.29\n(3b) HRMS found 124.555",
        "(3c)\nReferences\nHRMS found 155.222",
    ]
    (hit,) = probe.mass_candidates(pages)
    assert hit["heading"]["labels"] == ["3b"]
    assert hit["quote"] == "HRMS found 124.555"
    assert not list(probe.mass_candidates(["(3c)", "", "HRMS found 123.123"]))


def test_without_hrms_is_a_lead():
    (hit,) = probe.mass_candidates(["(3a) For C23H21 (M+) 222.5555, found 222.5551"])
    assert "NO_EXPLICIT_HRMS" in hit["flags"]


def test_line_boundaries_and_multi_si():
    text = "3a, N.R.\n3a', 89%\n3aa, 10%\ncis-3a, 50%"
    indexes = [({"doc_id": doc}, {"pages": [text]}) for doc in ("si-A", "si-B")]
    hits = list(probe.lookup(indexes, "3a", "line"))
    assert [(h["doc_id"], h["quote"]) for h in hits] == [("si-A", "3a, N.R."), ("si-B", "3a, N.R.")]


def test_grid_keeps_multivalue_and_continuation():
    table = dict(
        table_id="table-001",
        page=3,
        headers=["Entry", "Time"],
        caption="T1",
        grid=[["Entry", "Time"], ["1", "0.5 2"], ["", "3"]],
        cells=[dict(row=1, col=0, row_span=2, col_span=1)],
        bbox_pdf_points=[0, 0, 30, 60],
        footnotes=[{"text": "a. by NMR"}],
    )
    result = probe.table_rows(table, [1, 2])
    assert result["footnotes"] == table["footnotes"]
    assert result["rows"][0]["values"] == ["1", "0.5 2"]
    assert "POSSIBLE_PACKED_VALUES" in result["rows"][0]["flags"]
    assert "POSSIBLE_CONTINUATION" in result["rows"][1]["flags"]
    assert "SPANNING_CELL" in result["rows"][1]["flags"]
    with pytest.raises(ValueError, match="ROW_OUT_OF_RANGE"):
        probe.table_rows(table, [-1])


def test_cache_integrity_and_invalidation(tmp_path, monkeypatch):
    pdf = probe.recursive._pdf()
    source = tmp_path / "paper.pdf"
    with pdf.open() as doc:
        doc.new_page().insert_text((40, 40), "(3a) HRMS found 222.123")
        doc.save(source)
    meta = {"pdf_path": str(source), "sha256": probe.sha256_file(source), "page_count": 1}
    root = tmp_path / "index"
    first, origin = probe.load_index(meta, root)
    assert origin == "pdf" and first["mass"]
    assert probe.load_index(meta, root) == (first, "hit")
    (key,) = root.glob("*.json")
    data = json.loads(key.read_text("utf8"))
    data["payload"]["mass"] = []
    key.write_text(json.dumps(data), "utf8")
    assert probe.load_index(meta, root) == (first, "pdf")
    monkeypatch.setattr(probe, "PROFILE", "changed")
    assert probe.load_index(meta, root)[1] == "pdf"
    assert len(list(root.glob("*.json"))) == 2


def test_scoring_needs_doc_page_and_quote():
    target = {"doc_id": "si-B", "page": 5, "quote": "found 100.123"}
    wrong = [("si-A", 5, 5, target["quote"]), ("si-B", 3, 4, target["quote"])]
    assert not score(wrong, target)["top3"]
    result = score(wrong + [("si-B", 4, 6, "found\n100.123")], target)
    assert result["top1"] == 0 and result["top3"] == 1


def test_mass_lookup_keeps_isobaric_candidates_and_explicit_found_only():
    pages = ["HRMS calcd 47.0491", "HRMS found 47.0491", "HRMS found 47.0492"]
    data = {"found": list(probe.found_spans(pages))}
    hits = probe.by_structure([({"doc_id": "S"}, data)], "CCO")
    assert {h["page"] for h in hits} == {2, 3}
    assert all(h["flags"] == ["MASS_ONLY"] for h in hits)
    with pytest.raises(ValueError, match="neutral"):
        probe.by_structure([], "CCO.O")
