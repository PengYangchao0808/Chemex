"""Local, generated fixtures. No workflow writes outside tmp_path."""

from pathlib import Path
import json
import sqlite3

import pytest

from chemex import paths
from chemex.engine import alignment, discovery, reading, recursive, host_cli
from chemex.tools import si_sections as si
from chemex.tools.util import sha256_file


def documents(root, pages):
    f = root / "test.pdf"
    with recursive._pdf().open() as pdf:
        for text in pages:
            pdf.new_page().insert_text((20, 40), text, fontsize=9)
        pdf.save(str(f))
    return [dict(pdf_path=str(f), doc_type="si", doc_id="fixture", sha256=sha256_file(f))]


@pytest.fixture
def source(tmp_path):
    docs = documents(
        tmp_path,
        [
            "General Procedure A:\nA solution was stirred for two hours. See main text for temperature and time.\n"
            "Example (cis-17)\nFollowing General Procedure A, the product was isolated in 52% yield.\n",
            "87% ee by HPLC. 1H NMR (400 MHz) 1.25, 1.26. HRMS [M+H]+ found: 33.03349.\n"
            "Example (trans-17)\nThe reaction mixture was heated and afforded a solid.\n"
            "Synthesis (Table 1,\nentry 9)\nThe product was obtained in 52% yield.\n"
            "Synthesis (Table 1, entry 9[a])\nThe product was obtained in 61% yield.\n",
        ],
    )
    return dict(paper_id="demo", documents=docs)


def test_round_trip_and_caching(source, tmp_path):
    handle, data, hit = reading.build(source, tmp_path)
    assert not hit and data["route"] == "si_first"
    assert reading.build(source, tmp_path)[2]
    assert len(data["indexes"]["experiments"]) == 4
    assert data["indexes"]["procedures"][0]["see_main"] == ["temperature", "time"]
    assert data["indexes"]["experiments"][0]["procedure_refs"] == ["GP001"]
    for i, text in enumerate(data["raw"]["fixture"], 1):
        assert "".join(reading.quote(data, b) for b in data["sections"] if b["page"] == i) == text
    query = dict(paper_id="demo", handle=handle)
    result = reading.run("si-digest", query, tmp_path)
    assert "1.25" not in str(result) and "87% ee" in str(result)
    assert reading.run("si-digest", dict(query, since=handle), tmp_path)["total"] == 0
    assert reading.run("si-index", dict(query, limit=1), tmp_path)["next_cursor"] == 1
    assert not list(reading.recall(data, dict(label="17")))
    assert not list(reading.recall(data, dict(label="trans-17", field="hrms")))
    (mass,) = reading.recall(data, dict(label="cis-17", field="hrms", smiles="CO"))
    assert mass["page"] == 2 and "MASS_ONLY" in mass["flags"]
    assert any("1.25" in r["quote"] for r in reading.recall(data, dict(kind="nmr")))
    anchors = list(reading.recall(data, dict(label="Table 1, entry 9[a]")))
    assert "61%" in str(anchors) and "52%" not in str(anchors)
    assert len(list(reading.recall(data, dict(label="T1-09")))) == 2
    with pytest.raises(ValueError):
        reading.get(tmp_path, handle, "si", "other")
    with pytest.raises(ValueError):
        reading.get(tmp_path, "../bad", "si", "demo")
    (tmp_path / "test.pdf").write_bytes(b"changed")
    with pytest.raises(ValueError, match="DOCUMENT_CHANGED"):
        reading.build(source, tmp_path)


def test_fallback(tmp_path):
    args = dict(paper_id="x", documents=[])
    assert reading.run("si-digest", args, tmp_path)["fallback"] == "NO_SI"
    args["documents"] = documents(tmp_path, ["S1\n", "    "])
    assert reading.run("si-digest", args, tmp_path)["fallback"] == "LOW_TEXT_QUALITY"


def test_partition_preserves_labels():
    assert si.heading("crystal C(1)") == []
    assert si.heading("0.28(3)") == []
    assert si.heading("Name (3aa): pale yellow liquid") == ["3aa"]
    assert si.heading("The pure product was obtained as colourless solid (3aa).") == []
    assert si.heading("Name (3aa and 3ab)") == ["3aa", "3ab"]
    assert si.heading("Name (exo-3a′)") == ["exo-3a'"]
    assert si.heading("Name (21j (R = TBS))") == ["21j (R = TBS)"]
    assert si.heading("Name (rac-5a.HCl)") == ["rac-5a.HCl"]
    assert si.heading("Name ((+)-5a)") == ["(+)-5a"]


def exp(key, **fields):
    return dict(id=key, products=["C1"], refs=[key], fields=fields)


def test_conditions_and_missing_experiments(tmp_path):
    args = dict(
        paper_id="p",
        si=[exp("s1", yield_raw="52%", equiv=3), exp("s2", yield_raw="61%", equiv=2.4)],
        main=[exp("m", yield_raw="61%", equiv=2.4), dict(id="neg", outcome="not_formed", products=[])],
    )
    result = alignment.run("reconcile", args, tmp_path)
    assert result["records"] == 3
    assert {x["state"] for x in result["items"] if "state" in x} == {"si_only", "main_only", "aligned"}
    assert result["gaps"] == 1
    assert alignment.run("reconcile", dict(args, since=result["handle"]), tmp_path)["items"] == []
    args.update(
        si=[exp("s", yield_raw=">99%", ee="87%")],
        main=[
            exp("cold", yield_raw=">99%", ee="87%", temperature=0),
            exp("hot", yield_raw="99%", ee="80%", temperature=30),
        ],
    )
    rows, _ = alignment.reconcile(args)
    assert len(rows) == 2 and rows[0]["main"] == "cold"
    args["main"].append(exp("repeat", yield_raw=">99%", ee="87%", temperature=0))
    rows, gaps = alignment.reconcile(args)
    assert len(rows) == 4 and any(g["reason"] == "AMBIGUOUS_ASSIGNMENT" for g in gaps)


def test_product_alone_never_merges_or_splits_yield():
    args = dict(
        paper_id="p",
        si=[exp("s")],
        main=[exp("m"), dict(id="dual", products=["C1", "C2"], yield_raw="65%")],
        compounds=[dict(label="1", smiles=s) for s in ["CCO", "COC"]],
    )
    rows, gaps = alignment.reconcile(args)
    assert len(rows) == 3 and len(rows[-1]["slots"]) == 2
    assert all("yield_raw" not in v for v in rows[-1]["slots"])
    assert "RECONCILE_COMPOUND" in {g["reason"] for g in gaps}


def test_visual_queue(tmp_path):
    row = dict(id="x", reactants=["CC(=O)CC"], products=["CC(O)CC"], product_cids=["C2"], pass2_round=2)
    args = dict(paper_id="p", workers=1, items=[row, dict(row, id="y")], render=False)
    data = alignment.run("stereo-review", args, tmp_path)
    assert data["records"] == 1
    (card,) = data["items"]
    assert "UNSPECIFIED_STEREO" in card["flags"]
    assert len(card["slots"]) == 2 and card["slots"][0]["state"] == "UNRESOLVED"
    assert alignment.run("stereo-review", dict(args, since=data["handle"]), tmp_path)["total"] == 0
    with pytest.raises(ValueError):
        alignment.run("stereo-review", dict(args, items=[dict(row, pass2_round=3)]), tmp_path)


def test_portable_paths():
    for p in (r"Z:\archive\Phobol\data\a.pdf", "/mnt/z/archive/phobol/data/a.pdf", "data/a.pdf"):
        assert paths.local_input(p) == paths.ROOT / "data/a.pdf"
    with pytest.raises(ValueError):
        paths.local_input("Z:/Phobol/../../test.pdf")
    with pytest.raises(ValueError):
        reading.cache_dir(paths.ROOT / "data/reactions")
    assert {"si-digest", "si-index", "si-recall", "reconcile", "stereo-review", "discover-local"} <= set(
        host_cli.ALL_COMMANDS
    )


def test_offline_discovery(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    file = tmp_path / "data/literature/pipeline/lit_graph.sqlite"
    file.parent.mkdir(parents=True)
    db = sqlite3.connect(file)
    db.executescript("""
        CREATE TABLE papers(id,title,doi,year,label,full_text);
        CREATE TABLE edges(src,dst);
        CREATE VIRTUAL TABLE paper_fts USING fts5(title,abstract);
        INSERT INTO papers VALUES('a','seed',NULL,1995,'DIRECT',1),('b','alpha',NULL,2001,NULL,1),('c','text',NULL,2005,NULL,0);
        INSERT INTO paper_fts(rowid,title,abstract) VALUES (2,'alpha','beta');
        INSERT INTO edges VALUES('a','b'),('c','a');
    """)
    db.close()
    before = sha256_file(file)
    result = discovery.run(dict(terms=["alpha"], seeds=["a"], unreviewed=True))
    assert [x["paper_id"] for x in result["items"]] == ["b", "c"]
    assert result["items"][0]["links"] == [("a", "outgoing")]
    manifest = tmp_path / "data/literature/export/document_manifest.jsonl"
    manifest.parent.mkdir()
    manifest.write_text(json.dumps(dict(paper_id="b", scope="experimental", v=1, si_status="available")))
    assert discovery.run(dict(seeds=["a"], has_si=True))["total"] == 1
    with manifest.open("a") as stream:
        stream.write('\n{"paper_id":"b"}')
    assert not discovery.run(dict(seeds=["a"], registered_only=True))["items"]
    assert sha256_file(file) == before


def test_conflicting_same_product_two_condition_rows_and_explicit_gp():
    si_row = dict(exp("e1", temperature="SEE_MAIN", yield_raw="82%"), procedure_id="GP01")
    data = dict(
        paper_id="demo",
        si=[si_row],
        main=[exp("m", temperature=0, yield_raw="82%")],
        procedures=[dict(id="GP01", fields={"temperature": "SEE_MAIN", "addition_order": "B then A"})],
    )
    rows, gaps = alignment.reconcile(data)
    assert not gaps and rows[0]["fields"]["temperature"] == [dict(source="main", value=0)]
    assert rows[0]["fields"]["addition_order"][0]["source"] == "procedure"
    data["procedures"][0]["fields"]["temperature"] = 30
    rows, gaps = alignment.reconcile(data)
    assert len(rows) == 2 and gaps[0]["fields"] == ["procedure.temperature"]


def test_paged_observations_do_not_rerun_tools(tmp_path):
    args = dict(paper_id="p", si=[exp("a"), exp("b")], compact=True, limit=1)
    page = alignment.run("reconcile", args, tmp_path)
    assert "sources" not in page["items"][0]
    query = dict(paper_id="p", handle=page["handle"], cursor=page["next_cursor"])
    second = alignment.run("reconcile", query, tmp_path)
    assert second["items"][0]["sources"][0]["id"] == "b"
    assert second["handle"] == page["handle"]
    with pytest.raises(ValueError):
        alignment.run("reconcile", dict(query, main=[exp("c")]), tmp_path)
    with pytest.raises(ValueError):
        alignment.run("stereo-review", dict(paper_id="p", items=[{"products": "CO"}]), tmp_path)


def test_frozen_preview_rejects_pending_writes_or_unlocked(tmp_path):
    from chemex.state.audit import _frozen_preview
    from contextlib import closing

    file = tmp_path / "state.sqlite3"
    with closing(sqlite3.connect(file)) as c:
        c.execute("CREATE TABLE papers(paper_id,meta_json)")
        c.execute(
            "INSERT INTO papers VALUES(?,?)",
            (tmp_path.name, json.dumps(dict(p6c_mode=True, p6_gate={"m4_frozen": True}))),
        )
        c.commit()
    with closing(_frozen_preview(file)) as c:
        with pytest.raises(sqlite3.OperationalError):
            c.execute("DELETE FROM papers")
    with closing(sqlite3.connect(file)) as c:
        c.execute(
            "UPDATE papers SET meta_json=?", (json.dumps(dict(p6c_mode=True, p6_gate={"m4_frozen": False})),)
        )
        c.commit()
    with pytest.raises(sqlite3.OperationalError, match="frozen"):
        _frozen_preview(file)
    Path(str(file) + "-wal").write_bytes(b"uncheckpointed")
    with pytest.raises(sqlite3.OperationalError, match="uncheckpointed"):
        _frozen_preview(file)


def test_same_page_boundaries_and_qualified_recall(source, tmp_path):
    _, data, _ = reading.build(source, tmp_path)
    row = data["indexes"]["experiments"][0]
    assert {v["field"] for v in row["candidates"]} == {"yield_raw", "ee"}
    assert all(b["ref"] in row["refs"] for b in row["candidates"])
    blocks, groups, _ = si.partition(
        "d", ["(3aa)\n1H NMR (400 MHz) 1.0 ppm. The reaction mixture was stirred overnight.\n"]
    )
    assert any(s["kind"] == "experiment" for s in blocks)
    assert groups[0]["labels"] == ["3aa"]


def test_batched_si_errors_are_local(monkeypatch, tmp_path):
    def fail(pid):
        raise ValueError("missing")

    monkeypatch.setattr(reading, "_documents", fail)
    answer = reading.run("si-digest", dict(paper_ids=["first", "first", "second"], workers=1), tmp_path)
    assert answer["errors"] == 2 and answer["total"] == 2


def test_reconcile_normalizes_harmless_units_and_solvents_without_mutating_raw():
    args = dict(
        paper_id="p",
        si=[exp("s1", temperature="80 ℃", time="12 hours", equiv="2.0 equiv", solvent="CH2Cl2", yield_raw="> 99 %")],
        main=[exp("m1", temperature="80 °C", time="12 h", equiv="2 eq.", solvent="DCM", yield_raw=">99%")],
    )
    rows, gaps = alignment.reconcile(args)
    assert not gaps and len(rows) == 1 and rows[0]["state"] == "aligned"
    # Raw literals remain untouched for provenance.
    assert rows[0]["fields"]["solvent"] == [
        {"source": "si", "value": "CH2Cl2"},
        {"source": "main", "value": "DCM"},
    ]
    assert rows[0]["fields"]["time"][0]["value"] == "12 hours"

    # Real scientific differences still split cleanly.
    conflict = dict(
        paper_id="p",
        si=[exp("s1", temperature="80 °C", time="12 h", equiv=2.4, solvent="PhMe", yield_raw=">99%")],
        main=[exp("m1", temperature="30 °C", time="12 h", equiv=3.0, solvent="toluene", yield_raw="99%")],
    )
    rows2, gaps2 = alignment.reconcile(conflict)
    assert len(rows2) == 2 and gaps2[0]["reason"] == "CHECK_SEPARATE_EXPERIMENTS"
    assert gaps2[0]["fields"] == ["equiv", "temperature", "yield_raw"]
