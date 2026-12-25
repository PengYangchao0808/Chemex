import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from contextlib import closing
import pytest

from chemex import editor, paths, p6c_promote as promote, p6c_review_adapter as adapter
from chemex.tests.test_p6c_blind_review import _request


def test_frozen_workbench(tmp_path):
    root = paths.p6c_state_dir()
    before = hashlib.sha256(paths.prod_db().read_bytes()).digest()
    # Never try an actual production promotion, even after the reviewer unlocks M4.
    for db in adapter.databases(root):
        with closing(adapter.connect(db)) as conn:
            if adapter.unlocked(adapter.metadata(conn,db.parent.name)):
                pytest.skip("Live ledgers have already been reviewed")
    with pytest.raises(PermissionError):
        promote.promote(root,tmp_path/"chemex.sqlite3")
    server,_ = editor.make_server(paths.ROOT/"data" / "reactions",port=0)
    with server:
        def get(path):
            code,body,_ = _request(server,"GET",path)
            assert code==200,body[:300]
            return body
        assert json.loads(get("/health"))["version"] == "P6-C"
        assert b"renderReviewPanels" in get("/static/js/app.js")
        assert b"PdfReviewPane" in get("/static/js/pdf_viewer.js")
        assert b"p6Light" in get("/?review=1")
        assert b"__KETCHER_CHUNK__" not in get("/ketcher_frame")
        assert b"/api/packet" in get("/blind")
        assert len(json.loads(get("/api/packet"))["cards"])==37
        q=json.loads(get("/api/review/workbench"))
        assert len(q["papers"])==10 and len(q["reactions"])==268
        assert len(json.loads(get("/api/review/workbench?light=GREEN"))["reactions"])==99
        assert sum(p["candidate"]+p["needs_review"] for p in q["papers"]) == 268
        assert sum(p["hrms_conflict"] for p in q["papers"]) == 11
        rid=q["reactions"][0]["reaction_id"]
        d=json.loads(get("/api/review/reaction?rxn="+rid))
        assert d["review_p6c"]["m4_frozen"] and d["structure_image"]
        assert get(d["review_p6c"]["original_crop_url"])
        assert get(d["documents"][0]["source_url"]).startswith(b"%PDF")
    with editor.make_server(tmp_path/"data" / "reactions", port=0)[0] as server:
        db = next(paths.state_root().glob(rid.split(":")[0]+"/state.sqlite3"))
        copy = tmp_path/"data" / "reactions"/"p6c_state"/"skills"/db.parent.name/db.name
        copy.parent.mkdir(parents=True)
        shutil.copyfile(db, copy)
        code,_,_=_request(server,"POST","/api/p6c/verdict",dict(reaction_id=rid,expected_revision=0,verdict="CONFIRMED"),
                          headers={"Origin":f"http://127.0.0.1:{server.server_port}"})
        assert code==403
    assert hashlib.sha256(paths.prod_db().read_bytes()).digest()==before


def test_staging(tmp_path):
    root=tmp_path/"data" / "reactions"/"p6c_state"
    db=next(paths.state_root().glob("W2023*/state.sqlite3"))
    copy=root/"skills"/db.parent.name/db.name
    copy.parent.mkdir(parents=True)
    shutil.copyfile(db,copy)
    target=root.parent/"chemex.sqlite3"
    def run(*args):
        out=subprocess.run([sys.executable,"-X","utf8","-m",*map(str,args)],capture_output=True,encoding="utf8")
        assert not out.returncode, out.stderr
        return json.loads(out.stdout)
    rows=adapter.queue(root,light="GREEN")["reactions"]
    for i,r in enumerate(rows[:3]):
        body=dict(reaction_id=r["reaction_id"],expected_revision=0,verdict="REJECTED" if i==2 else "CONFIRMED")
        if i==1:
            body["changes"]={"notes":"isolated test"}
        result=adapter.verdict(root,body,"staging-test",staging=True)
        assert adapter.detail(root, r["reaction_id"])["review_p6c"]["audit_log"][0]["decision"] == result["verdict"]
        if i==1:
            assert result["verdict"]=="EDITED_CONFIRMED"
        with pytest.raises(ValueError):
            adapter.verdict(root,body,"staging-test",staging=True)
    with pytest.raises(PermissionError):
        promote.promote(root, paths.prod_db(),staging=True)
    for n in (2,0):
        assert run("chemex.p6c_promote","--staging","--state-dir",root,"--prod-db",target)["promoted"]==n
    with closing(sqlite3.connect(target)) as conn:
        assert conn.execute("select count(*) from v_reactions_v1 where review_status='human_confirmed' and evidence_count=1").fetchone()==(2,)
        assert conn.execute("select count(*) from reviews").fetchone()==(2,)
    assert run("litrxn","stats","--root",tmp_path,"--json")["reactions_human_confirmed"]==2
    run("litrxn","vault","refresh","--root",tmp_path)
    assert len(list((tmp_path/"vault/30_Reactions").glob("*.md")))==2
    res = run("litrxn","freeze","--root",tmp_path,"--project","phorbol","--version","smoke")
    # B2/D1: staging/rehearsal rows stay out of the verified and computation-ready sets.
    assert res["counts"] == {"input": 2, "verified": 0, "computation_ready": 0, "excluded": 2}
    assert len(next((tmp_path/"data/exports/verified_only").rglob("verified_reactions.jsonl")).read_text(encoding="utf8").splitlines())==0
    excl = [json.loads(line) for line in next((tmp_path/"data/exports/verified_only").rglob("excluded.jsonl")).read_text(encoding="utf8").splitlines() if line.strip()]
    assert all("REHEARSAL_RECORD" in r["reasons"] for r in excl), excl


def test_progress_reads_both_sources():
    from chemex.workbench.progress import counts
    result = counts(paths.p6c_state_dir(),paths.prod_db())
    assert result["pending"] + result["reviewed"] == 268
    assert result["papers"] == 10
    assert result["human_confirmed"] >= 0


def test_existing_editor_rejects_stale_service(monkeypatch):
    from io import BytesIO
    monkeypatch.setattr(editor.socket, "create_connection", lambda *a, **kw: BytesIO())
    monkeypatch.setattr(editor.urllib.request, "urlopen",
                        lambda *a, **kw: BytesIO(b'{"service":"chemex-editor","version":"2.1"}'))
    with pytest.raises(RuntimeError, match="Older ChemEx"):
        editor._existing(8765)


def test_documentary_quotes_require_explicit_source_page_and_domain():
    from chemex.workbench.p6c_promote import _documentary_rows
    quote = dict(page=2, doc_id="doc", field_path="conditions.solvent", quote="in dry THF")
    unit = dict(doc_id="doc", evidence=[quote, dict(quote, field_path=""), dict(quote, page=0),
                                        dict(quote, doc_id="other"), dict(quote, synthetic=True)])
    rows = list(_documentary_rows(unit))
    assert len(rows) == 1
    assert rows[0][:3] == (2, "in dry THF", "conditions")
