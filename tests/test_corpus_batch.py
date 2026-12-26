import json
import pytest
from chemex.tools import corpus_index as idx, corpus_llm as ll
from chemex.tools.util import sha256_file


def test_fts_scope_and_warm_cache(tmp_path):
    f = idx._pdf()
    path = tmp_path / "x.pdf"
    with f.open() as doc:
        doc.new_page().insert_text(
            (20, 35), "Nitrone 1a with 2 gave 3b in 81% yield. MeOH at 0 C, 76% ee."
        )
        doc.save(path)

    def rec(p):
        return p, dict(
            doc_id=p + "-main-12",
            doc_type="main",
            pdf_path=str(path),
            sha256=sha256_file(path),
            page_count=1,
        )

    docs = [rec("W001"), rec("W002")]
    assert idx.build(tmp_path, docs, 1)["hits"] == 1
    assert idx.build(tmp_path, docs, 1)["hits"] == 2
    assert idx.lookup(tmp_path, "W003", "nitrone") == []
    hits = idx.lookup(tmp_path, "W001", "Nitrone")
    assert len(hits) == 1 and hits[0]["paper"] == "W001"
    assert ll.select(ll.fragments(hits))[0]["page"] == 1


def example():
    return [
        dict(
            doc="x-main",
            digest="12",
            page=2,
            offset=43,
            mode="pdf",
            text="1a and 2 afforded 3b in 81% yield with 76% ee. 3aa was absent.",
        )
    ]


def test_exact_evidence():
    item = ll.validate([0, "1a|2", "3b", "81%", "DMSO", "76% ee", "formed", "nitrone"], example())
    assert item["reactants"] == ["1a", "2"] and item["products"] == ["3b"] and item["conditions"] == {}
    assert item["evidence"][0]["page"] == 2 and item["yield_raw"] == "81%"
    with pytest.raises(ValueError):
        ll.validate([0, "1a", "3a", "81%", "", "", "formed", "nitrone"], example())


@pytest.mark.parametrize("value", ["1%", "76%", "98%", "81", "8%"])
def test_not_a_yield(value):
    assert (
        ll.validate([0, "1a", "3b", value, "", "", "formed", "nitrone"], example())["yield_raw"] is None
    )


def test_llm_cache_content_and_hash(tmp_path):
    paper = dict(title="Published", paper_id="W123")
    packet = example()

    def fake(payload):
        return dict(
            model=payload["model"],
            choices=[dict(finish_reason="stop", message=dict(content='{"rows":[]}'))],
        )

    assert not ll.infer(tmp_path, paper, packet, online=True, send=fake)[1]
    assert ll.infer(tmp_path, paper, packet)[1]
    for f in (tmp_path / "llm").glob("*.json"):
        d = json.loads(f.read_text())
        d["rows"] = [[23]]
        f.write_text(json.dumps(d))
    with pytest.raises(LookupError):
        ll.infer(tmp_path, paper, packet)
    ll.infer(tmp_path, paper, packet, online=True, send=fake)
    packet[0]["digest"] = "changed"
    with pytest.raises(LookupError):
        ll.infer(tmp_path, paper, packet)


def test_cache_rejects_changed_input_and_separates_si(tmp_path):
    f = idx._pdf()
    path = tmp_path / "test.pdf"
    with f.open() as d:
        d.new_page()
        d.save(path)
    doc = dict(doc_type="main", pdf_path=str(path), sha256=sha256_file(path), page_count=1)
    args = (tmp_path, doc, None, "profile")
    assert not idx._page_cache(args)[1]
    assert idx._page_cache(args)[1]
    assert not idx._page_cache((tmp_path, dict(doc, doc_type="si"), None, "profile"))[1]
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="DOCUMENT_CHANGED"):
        idx._page_cache(args)


def test_audit_duplicate_decisions_require_review(tmp_path):
    paper = dict(paper_id="W2", docs=[dict(sha256="12")], family="nitrone")
    row = ll.validate([0, "1a", "3b", "81%", "", "", "formed", "nitrone"], example())

    def fake(payload):
        return dict(
            usage=dict(total_tokens=100),
            choices=[
                dict(
                    finish_reason="stop",
                    message=dict(
                        content='{"audit":[[0,"keep",true,true,true],[0,"reject",false,false,false]]}'
                    ),
                )
            ],
        )

    result, _, hit = ll.audit(tmp_path, paper, [row], online=True, send=fake)
    assert result[0] == ["review", False, False, False] and not hit
    assert ll.audit(tmp_path, paper, [row])[2]
    paper["docs"][0]["sha256"] = "changed"
    with pytest.raises(LookupError):
        ll.audit(tmp_path, paper, [row])


def test_characterization_boundaries_and_missing_adduct(tmp_path):
    from chemex.tools import corpus_identity as ci

    page = dict(
        mode="pdf",
        body="2-Methyl-3-phenylisoxazolidine (3a). HRMS (ESI) calcd for C22H21NO5S2Na+ [M + Na]+ 466.0753, found 466.0750.",
        doc="D",
        digest="1",
        page=1,
    )
    found = list(ci.headings(page, {"3a"}))
    assert len(found) == 1 and found[0]["adduct"] == "[M+Na]+"
    assert not list(ci.headings(page, {"3"}))
    page["body"] = page["body"].replace(". HRMS", ". (3b) HRMS")
    assert not list(ci.headings(page, {"3a"}))[0].get("found")
    row = dict(mass_evidence="found 455.1234", opsin="CC(O)C")
    ci.compare(row, "CCCO")
    assert row["same_constitution"] is False and row["mass_check"] == "missing_adduct_or_formula"
    jar = tmp_path / "jar"
    jar.write_bytes(b"example")
    with pytest.raises(ValueError):
        ci.parse_names(tmp_path, ["A\nB"], jar)


def test_truncated_packet_replays_all_parts_offline(tmp_path, monkeypatch):
    from chemex.engine import cyclo_batch as b

    paper = dict(paper_id="W123", title="source", family="nitrone", docs=[])
    entries = example() * 7
    monkeypatch.setattr(b, "evidence", lambda *args: entries)

    def fake(root, paper, part, online):
        if len(part) > 6:
            raise LookupError
        return dict(
            rows=[[0, "1a", "3b", "81%", "", "", "formed", "nitrone"]],
            model="mock",
            usage=dict(total_tokens=10),
            key=str(len(part)),
        ), True

    monkeypatch.setattr(ll, "infer", fake)
    result = b.run_one(tmp_path, paper, 1, False)
    assert result["cache_hit"] and result["usage"]["total_tokens"] == 20
    assert result["rejected"] == dict(duplicate=1)


def test_plan_rejects_self_reaction_stale_audit_and_stale_inputs(tmp_path, monkeypatch):
    from chemex.engine import cyclo_batch as b

    paper = dict(paper_id="W123", title="source", family="nitrone", docs=[dict(doc_id="d", sha256="1")])
    monkeypatch.setattr(b, "evidence", lambda *args: example())
    monkeypatch.setattr(
        ll,
        "infer",
        lambda *a, **kw: (
            dict(
                rows=[[0, "3b", "3b", "81%", "", "", "formed", "nitrone"]],
                model="fake",
                key="k",
                usage={},
            ),
            True,
        ),
    )
    monkeypatch.setattr(ll, "audit", lambda *a, **kw: ({0: ["keep", True, True, True]}, {}, True))
    for pass_no in (1, 2):
        b.run_one(tmp_path, paper, pass_no, False)
    b.audit_paper(tmp_path, paper)
    plan, held = b.plan_paper(tmp_path, paper)
    assert not plan["items"] and held[0][1] == "reactant_equals_product"
    p = tmp_path / "proposals" / "W123.1.json"
    item = json.loads(p.read_text())
    item["rows"][0]["yield_raw"] = "93%"
    p.write_text(json.dumps(item))
    with pytest.raises(ValueError, match="stale audit"):
        b.plan_paper(tmp_path, paper)
    paper["docs"][0]["sha256"] = "2"
    with pytest.raises(ValueError, match="packet mismatch"):
        b.audit_paper(tmp_path, paper)


def test_source_corrections_bind_to_unchanged_plan():
    from chemex.engine.cyclo_batch import _apply_corrections

    plan = dict(items=[dict(id="r1", label="a")], sha256=["abc"])
    patch = dict(before=idx._digest(plan), items={"r1": {"label": "b"}})
    _apply_corrections(plan, patch)
    assert plan["items"][0]["label"] == "b"
    with pytest.raises(ValueError, match="stale correction"):
        _apply_corrections(plan, patch)
    with pytest.raises(ValueError, match="cannot change identity"):
        _apply_corrections(plan, dict(before=idx._digest(plan), items={"r1": {"id": "r2"}}))
