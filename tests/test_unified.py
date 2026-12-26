import json
import sqlite3
from pathlib import Path
import pytest
from chemex.engine.unified import (
    graph as g,
    sources as src,
    verify,
    optical_pairs,
    pipeline,
    persist,
)
from chemex.engine.unified.visual import verified, nearby
from chemex.engine.unified.retrieve import validate
from chemex.engine.unified.identity import mass_check
from chemex.tools.util import write_json_atomic, sha256_json
from chemex.engine.reaction_center import map_reaction


def test_stable_cid_and_stereoprefixes():
    def k(l):
        return g.key_for("W", {"label": l}, "1", "reactants", 0)

    assert k("cis-3a.TFA") == ("W:cis-3a", "TFA")
    assert len({k(s + "3a") for s in ["cis-", "trans-", "ent-", "rac-", "(+)-", "(-)-", ""]}) == 7
    assert k("3a′") == k("3a'") != k("3a")
    assert k("Nitrone") != k("nitrone 3")
    assert g.key_for("W", {"label": "unlabelled"}, "2", "reactants", 0) != k("unlabelled")
    with pytest.raises(ValueError):
        g.key_for("W", {"cid": "other:1"}, "1", "products", 1)


def test_parent_key_required_before_restoring_slot():
    sm = "CCO"
    node = {"w:1": dict(display_label="1", parent_ik14=src.ik(sm)[:14])}
    a = src.match_slots({"0": sm}, ["w:1"], node)
    assert a[0]["smiles"] == sm
    with pytest.raises(ValueError):
        src.match_slots({"0": "CO"}, ["w:1"], node)
    with pytest.raises(ValueError):
        src.match_slots({"0": "CO"}, [], node)


def test_mass_accepts_measured_peak_without_supplied_formula():
    assert mass_check("CCO", dict(adduct="[M+H]+", observed_mz=47.0491))["status"] == "MATCH"
    assert mass_check("CCO", dict(adduct="[M+H]+"))["status"] == "UNBOUND"


def test_ambiguous_label_or_name_not_silently_collapsed():
    assert g.choose_number([[3, "5a", []], [5, "5b", []]]) is None
    assert g.choose_number([[3, "5a", []]]) == "5a"
    n = {}
    node = g.node_for(n, "W:5", "5")
    g.put(node, "CCO", "draft", "a")
    g.put(node, "CO", "draft", "b")
    g.annotate(n, [], [], {}, {})
    assert not node.get("default") and "RECONCILE_COMPOUND" in node["issues"]


def test_ocr_numeric_anchor_does_not_create_a_version_on_its_own():
    n = {}
    node = g.node_for(n, "W:5", "5")
    im = dict(label="5", smiles="CO", visual_id="D#1", assignment="ocr", confidence=0.99)
    g.annotate(n, [], [im], {}, {})
    assert "default" not in node
    assert len(node["images"]) == 1


def test_target_ambiguity_keeps_original_mention():
    old = dict(
        id="old",
        origin="text",
        products=[{"label": "3"}],
        outcome="formed",
        issues=[],
        yield_raw="82%",
    )
    entry = dict(id="A", reactants=[], products=["3"], issues=[], yield_raw="82%", outcome="formed")
    book = dict(sha256="aa", rows=[entry, dict(entry, id="B")], compounds={"3": {"smiles": "CCO"}})
    p = dict(docs=[dict(sha256="aa", doc_type="main")])
    links, rows = g.integrate_readings(p, [old], book)
    assert not links and len(rows) == 3 and "TABLE_ALIGNMENT_UNRESOLVED" in old["issues"]
    book["sha256"] = "bad"
    with pytest.raises(ValueError):
        g.integrate_readings(p, [old], book)


def test_optical_retrieval_needs_physical_input_evidence():
    def im(i, s):
        return dict(smiles=src.structure(s), visual_id=str(i), label=str(i), confidence=0.95)

    rows = [im(1, "C=[N+]([O-])C"), im(2, "C=C"), im(3, "CN1OCCC1")]
    assert not optical_pairs.pairs(rows[1:], [])
    pairs = optical_pairs.pairs(rows, [])
    assert len(pairs) == 1
    r = dict(
        reactants=[{"label": "1"}, {"label": "2"}],
        products=[{"label": "other"}],
        origin="text",
        outcome="formed",
        issues=[],
    )
    optical_pairs.associate([r], pairs)
    assert "optical_pair" not in r
    r["products"][0]["label"] = "3"
    optical_pairs.associate([r], pairs)
    assert r["optical_pair"] == 0


def test_cached_record_tampering(tmp_path):
    f = tmp_path / "v"
    write_json_atomic(f, dict(key="a", checksum=sha256_json(["a", [1]]), rows=[1]))
    assert verified(f, "a") == [1] and verified(f, "b") is None
    f.write_text('{"rows":[]}')
    assert verified(f, "a") is None


def test_lock_and_pointer(tmp_path):
    with pipeline.writer(tmp_path):
        with pytest.raises(FileExistsError):
            with pipeline.writer(tmp_path):
                pass
    write_json_atomic(tmp_path / "current.json", dict(snapshot="../unsafe", id="x" * 64))
    with pytest.raises(ValueError):
        pipeline.current(tmp_path)


def test_context_must_be_verbatim():
    t = "Phenylacetylene (3) treated with 4 gave 5 at 70% yield."
    obj = dict(
        names=[[0, "3", "Phenylacetylene"], [0, "3", "Benzene"]],
        key="x",
        steps=[
            [0, "3|4", "5", "89%", "", "target", "single"],
            [0, "3|4", "6", "70%", "", "target", "single"],
        ],
    )
    out = list(validate(obj, [("d", 1, 0, t)], {("d", 1): dict(body=t, digest="xx")}))
    assert len(out) == 2 and out[1]["yield_raw"] is None


def test_signed_graph_links_exclude_mapping_and_unresolved():
    c = sqlite3.connect(":memory:")
    c.executescript(persist.SCHEMA)
    c.execute("PRAGMA foreign_keys=OFF")
    for i, (r, role, v) in enumerate(
        [
            ("r1", "products", "v"),
            ("r2", "mapping", "v"),
            ("r3", "reactants", "different"),
            ("r4", "reactants", "v"),
            ("r5", "reactants", None),
        ]
    ):
        c.execute(
            "INSERT INTO participants(reaction,role,slot,cid,version) VALUES(?,?,?,?,?)",
            (r, role, i, "W:1", v),
        )
    assert c.execute("SELECT * FROM possible_links").fetchall() == [("r1", "r4", "W:1", "v")]
    c.close()


def test_consensus_witness_and_different_conserved_elements():
    r = map_reaction("C=[N+]([O-])C.C=C", "CN1OCCC1")
    assert r["status"] == "exact"
    verify.valence_witness(r)
    r["representative_smiles"] = "[C:1]>>[O:1]"
    with pytest.raises(ValueError):
        verify.valence_witness(r)


def test_rejoin_only_known_pdf_stems_preserve_window():
    from chemex.engine.unified.identity import name_candidates, tidy

    raw = "tert-butyl (S)-4-(2-benzyl-4-(2-oxooxazolidine-3-carbonyl)-5-phenyl-2,3-dihydroi soxazol-3-yl)piperidine-1-carboxylate"
    body = "S7 " + raw + " (3ao) Thick pale yellow liquid"
    (v,) = name_candidates(dict(mode="pdf", body=body, doc="SI", page=7, digest="d"))
    assert v["raw_name"] == raw and v["name"] == raw.replace("i soxazol", "isoxazol")
    assert v["label"] == "3ao" and v["name_start"] == 3
    assert tidy("compound A and phenyl (2)") == "compound A and phenyl (2)"


def test_legacy_combination_keeps_individual_historical_slots():
    units = {
        u: dict(reactants=["C"], products=[s], original_labels={}, yield_raw="72%", old_mass=None)
        for u, s in [("x", "CO"), ("y", "CN")]
    }
    row = dict(
        legacy_ids=["x", "y"],
        reactants=[],
        products=[],
        id="r",
        id_key="w:r",
        old_assets={},
        all_centers_exact=False,
        mass="UNBOUND",
        origin="p6c",
    )
    graph = dict(
        rows=[row],
        paper=dict(paper_id="w"),
        nodes={},
        previous={"r": {"legacy_originals": units}},
        aliases=[],
    )
    c = persist.compare(graph, {"items": []}, {})
    assert [(v["old_id"], v["original"]["products"]) for v in c] == [("x", ["CO"]), ("y", ["CN"])]
    assert all(v["reason"] == "combined" and v["reaction"] == "w:r" for v in c)


def test_navigation_is_paper_scoped_and_separate_from_evidence():
    from chemex.scripts.unified_queue import window

    meta = dict(doc_id="d", doc_type="main", sha256="aa", page=1, headings=["Scheme 1"])
    graph = dict(inventory=[meta], paper={"documents": [meta]})
    row = dict(
        reactants=[dict(label="1")],
        products=[dict(label="2a")],
        evidence=[dict(doc_id="d", page=1)],
    )
    v = dict(bbox=[40, 80, 90, 160], label="2a", confidence=0.95, visual_id="test")
    assert not window(graph, row, {("elsewhere", 1): [v]}, {})
    (item,) = window(graph, row, {("d", 1): [v]}, {("d", 1): (560, 740)})
    assert item["drawing"] == "test" and "产物编号候选 2a" in item["why"]
    assert row["evidence"] == [{"doc_id": "d", "page": 1}]


def test_read_only_lookup_checks_ambiguous_keys(tmp_path):
    from chemex.scripts.unified_lookup import lookup

    f = tmp_path / "copy.sql"
    conn = sqlite3.connect(f)
    conn.executescript(persist.SCHEMA)
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.executemany(
        "INSERT INTO comparison VALUES('w','old',?,?,?,?)",
        [("p6c", "w:a", "x", "{}"), ("candidate", "w:b", "x", "{}")],
    )
    conn.execute("INSERT INTO search VALUES('w','name','heading','1,2-diphenylethene')")
    conn.commit()
    conn.close()
    assert lookup(f, "w", terms="1,2-diphenylethene")[0]["entity"] == "name"
    with pytest.raises(LookupError):
        lookup(f, "w", reaction="old")
    with pytest.raises(ValueError):
        lookup(f, "w", limit=0)
    with pytest.raises(sqlite3.OperationalError):
        lookup(tmp_path / "missing.db", "w")
    assert not (tmp_path / "missing.db").exists()
