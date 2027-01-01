"""The 8765 projection is immutable; production and blind answers are never fixtures."""
from contextlib import closing
import http.client
import json
from pathlib import Path
import sqlite3
import threading

import pytest

from chemex import paths
from chemex.workbench import editor, snapshot
from chemex.workbench.review import ReviewConflict


@pytest.fixture
def mount(tmp_path, monkeypatch):
    batch = tmp_path / ".cache/chemex/fixture"
    sid = "f" * 64
    snap = batch / "snapshots" / sid
    snap.mkdir(parents=True)
    (batch / "current.json").write_text(json.dumps(dict(id=sid)))
    (snap / "manifest.json").write_text(json.dumps(dict(files={"unified.sqlite3":"test"},inputs={})))
    monkeypatch.setattr(snapshot,"verify",lambda _: dict(snapshot=sid))
    base = snap / "unified.sqlite3"
    with closing(sqlite3.connect(base)) as c, c:
        c.executescript("""
          CREATE TABLE papers(paper,title,doi,source,family);
          INSERT INTO papers VALUES ('X','test','doi','src','group');
          CREATE TABLE documents(doc,paper,role,pages,sha256);
          INSERT INTO documents VALUES ('D','X','main',2,'hash');
          CREATE TABLE reactions(id,paper,local_id,origin,outcome,yield_raw,review,exact,mass,target,data);
          INSERT INTO reactions VALUES ('X:r','X','r','src','formed','81%','x',1,'MATCH',1,
          '{"products":[{"cid":"c","version":"v2"}],"evidence":[{"doc_id":"D","page":1}]}');
          CREATE TABLE gaps(reaction,code);
          INSERT INTO gaps VALUES ('X:r','NEW_STRUCTURE_PROPOSAL');
          CREATE TABLE comparison(reaction,data);
          INSERT INTO comparison VALUES ('X:r','{"source":"pilot"}');
          CREATE TABLE versions(cid,version,smiles,formula,inchikey);
          INSERT INTO versions VALUES ('c','v1','CC','C2H6',NULL),('c','v2','CO','CH4O',NULL);
        """)
    reports = batch / "reports" / sid
    reports.mkdir(parents=True)
    (reports / "windows.json").write_text(json.dumps(dict(snapshot=sid,
        rows={"X:r":[dict(doc="D",page=2,sha256="hash",bbox=[10,20,30,40])]})))
    (batch / "review_windows.json").write_text(json.dumps(dict(snapshot="outdated")))
    saved = base.read_bytes()
    yield batch
    assert base.read_bytes() == saved
    assert not (tmp_path / "data").exists()


def ledger(tmp_path, locked):
    db = tmp_path / ".cache/chemex/host-agent/skills/X/state.sqlite3"
    db.parent.mkdir(parents=True)
    m4 = "frozen" if locked else "ready_for_review"
    meta = dict(p6c_mode=True,revision=8,m4_state=m4,p6_gate=dict(
        m4_state=m4,manual_review_unlocked=not locked,m4_frozen=locked))
    unit = dict(unit_uid="r",graph_id="g",arrow_id="a",reaction_outcome="formed",
                reactant_smiles=["CC"],product_smiles_list=["CO"],evidence=[dict(doc_id="D",page=1)],
                label="draft",yield_raw="90%")
    with closing(sqlite3.connect(db)) as c, c:
        c.executescript("create table papers(paper_id,meta_json); create table units(paper_id,unit_uid,data_json);")
        c.execute("insert into papers values ('X',?)",(json.dumps(meta),))
        c.execute("insert into units values ('X','r',?)",(json.dumps(unit),))
    return db


def test_preview_only_and_snapshot_binding(mount,tmp_path):
    with pytest.raises(ValueError,match="mismatch"):
        snapshot.Snapshot(mount,tmp_path,windows=mount/"review_windows.json")
    with pytest.raises(ValueError,match="isolated"):
        snapshot.Snapshot(mount,tmp_path,host_root=tmp_path/"data/reactions")
    db=ledger(tmp_path,True)
    before=db.read_bytes()
    view=snapshot.Snapshot(mount,tmp_path)
    rows=view.queue(dict(flag="NEW_STRUCTURE_PROPOSAL"))["items"]
    assert rows[0]["draft_yield"]=="90%" and rows[0]["yield_raw"]=="81%"
    d=view.detail("X:r")
    assert d["paper_revision"]==8 and d["m4_frozen"]
    assert d["history"][0]["source"]=="pilot" and len(d["versions"]["c"])==2
    assert d["views"][1]["kind"]=="navigation" and d["source"]["products"][0]["smiles"]=="CO"
    with pytest.raises(PermissionError,match="frozen"):
        view.verdict(dict(snapshot=view.id,id="X:r",reviewer="fixture"))
    assert db.read_bytes()==before


def test_revision_and_local_recheck_only(mount,tmp_path,monkeypatch):
    db=ledger(tmp_path,False)
    calls=[]
    def recheck(u,s):
        calls.append((u["unit_uid"],s))
        return {"ok":True,"hrms_status":"MATCH"}
    monkeypatch.setattr(snapshot.adapter,"recheck",recheck)
    view=snapshot.Snapshot(mount,tmp_path)
    d=view.detail("X:r")
    body=dict(id="X:r",reviewer="fixture",snapshot=view.id,expected_revision=0,
              unit_hash=d["unit_hash"],verdict="CONFIRMED")
    assert view.verdict(body)["revision"]==1
    with pytest.raises(ReviewConflict):
        view.verdict(body)
    assert calls==[("r","CC>>CO")]
    assert view.verdict(dict(body,expected_revision=1,verdict="REJECTED",reason="fixture"))["revision"]==2
    with closing(sqlite3.connect(db)) as c:
        assert c.execute("select count(*) from human_reviews").fetchone()[0]==2


def test_http_snapshot_and_blind_routes(mount,tmp_path):
    server,info=editor.make_server(tmp_path/"data/reactions",port=0,snapshot=mount)
    t=threading.Thread(target=server.serve_forever,daemon=True)
    t.start()
    try:
        def fetch(url,payload=None):
            with closing(http.client.HTTPConnection("127.0.0.1",info["port"],timeout=8)) as conn:
                conn.request("POST" if payload else "GET",url,
                             body=json.dumps(payload) if payload else None,headers={"Origin":info["url"].rstrip("/")})
                reply=conn.getresponse()
                return reply.status, reply.read()
        assert fetch("/blind")[0] == 302
        for url in ("/snapshot","/static/js/snapshot.js","/api/snapshot/queue?paper=X"):
            assert fetch(url)[0]==200
        obj=json.loads(fetch("/api/snapshot/detail?id=X:r")[1])
        assert fetch("/api/snapshot/verdict",dict(id="X:r",snapshot=obj["snapshot"],reviewer="fixture"))[0]==403
    finally:
        server.shutdown()
        server.server_close()
        t.join()


def test_verified_local_mount_when_present():
    path=paths.ROOT/".cache/chemex/unified-104"
    if not (path/"current.json").exists():
        return  # Exported-source installations do not include the private corpus.
    view=snapshot.Snapshot(path,paths.ROOT)
    assert len(view.queue(dict(origin="pilot"))["items"])==373
    assert len(view.queue(dict(flag="CHECK_MENTION"))["items"])>=31
    rows=view.queue(dict(flag="NEW_STRUCTURE_PROPOSAL"))["items"]
    assert len(rows)>=40 and view.detail(rows[0]["id"])["history"]
