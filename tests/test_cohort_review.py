"""Isolation, occurrence-level navigation and paper binding for scaled replay."""

import json
import sqlite3

import pytest

from chemex.engine import cohort_review as cohort


def test_yield_occurrences_are_never_merged():
    rows = [dict(products=[dict(label="3aa")], yield_raw=y) for y in ("99%", ">99%")]
    exps = [
        dict(
            id=k,
            labels=[label],
            shared_heading=False,
            kind="experiment",
            candidates=[dict(field="yield_raw", raw=y)],
        )
        for k, label, y in (("E1", "3aa", ">99 %"), ("E2", "3aa", "99%"), ("E3", "3ab", "82%"))
    ]
    assert cohort.crosscheck(rows, exps) == ["E3"]
    assert [[m["id"] for m in r["si_candidates"]] for r in rows] == [["E1", "E2"]] * 2
    assert [r["yield_raw"] for r in rows] == ["99%", ">99%"]
    assert [bool(m["flags"]) for r in rows for m in r["si_candidates"]] == [True, False, False, True]
    assert cohort._yield("99% yield, 87% ee") is None


def test_table_entry_slots_and_preparation():
    row = dict(products=[{}, {}], label="Table 1, entry 9", yield_raw="61%")
    exp = dict(
        id="E1",
        labels=["T1-09[a]"],
        shared_heading=True,
        kind="preparation",
        candidates=[dict(field="yield_raw", raw="52%")],
    )
    assert not cohort.crosscheck([row], [exp])
    assert set(row["si_candidates"][0]["flags"]) == {
        "CHECK_PRODUCT_SLOTS",
        "CHECK_PREPARATION",
        "CHECK_SEPARATE_EXPERIMENTS",
    }


def test_graph_allows_append_only():
    main = dict(doc_type="main", doc_id="p", sha256="a")
    si = dict(doc_type="si", doc_id="s", sha256="b")
    graph = dict(paper=dict(paper_id="test", documents=[main]))
    cohort._validate_graph(graph, [main, si])
    for docs in ([main, main], [dict(main, sha256="changed")], [si]):
        with pytest.raises(ValueError):
            cohort._validate_graph(graph, docs)


def test_readonly_draft_binding(tmp_path):
    paper = tmp_path / "test"
    assert cohort.draft(tmp_path, "test", []) is None
    paper.mkdir()
    db = sqlite3.connect(paper / "state.sqlite3")
    docs = [dict(doc_id="p", sha256="a")]
    meta = dict(mode="recursive", revision=0, documents=docs)
    db.executescript("create table papers(paper_id,meta_json);create table units(unit_uid,data_json);")
    db.execute("insert into papers values(?,?)", ("test", json.dumps(meta)))
    db.commit()
    db.close()
    assert cohort.draft(tmp_path, "test", docs)["items"] == []
    with pytest.raises(ValueError, match="source drift"):
        cohort.draft(tmp_path, "test", [])


def test_registration_requires_experimental_scope_and_attachment_identity(tmp_path, monkeypatch):
    monkeypatch.setattr(cohort.paths, "ROOT", tmp_path)
    path = tmp_path / "data/literature/export/document_manifest.jsonl"
    path.parent.mkdir(parents=True)
    sample = dict(
        paper_id="x",
        scope="experimental",
        v=1,
        si_status="missing",
        documents=[dict(role="main", sha256="m")],
    )
    docs = {"x": [dict(doc_type="main", sha256="m")]}
    path.write_text(json.dumps(sample))
    assert cohort.discovery._registrations(docs)["x"] == "missing"
    docs["x"].append(dict(doc_type="si", sha256="s"))
    assert cohort.discovery._registrations(docs)["x"] is None
    path.write_text(json.dumps(dict(sample, scope="review")))
    assert cohort.discovery._registrations({"x": docs["x"][:1]})["x"] is None


def test_pdf_annotation_navigation(tmp_path):
    pdf = cohort.corpus_index._pdf()
    target = tmp_path / "main.pdf"
    with pdf.open() as doc:
        page = doc.new_page()
        for i, url in enumerate(
            ["https://example.org/data_si_01.pdf", "https://example.org/paper", "file:///supplement.pdf"]
        ):
            page.insert_link(
                dict(kind=pdf.LINK_URI, uri=url, **{"from": pdf.Rect(10, 10 * i, 50, 10 * i + 9)})
            )
        doc.save(target)
    assert cohort._supplement_links({"pdf_path": target}) == {1: ["https://example.org/data_si_01.pdf"]}
