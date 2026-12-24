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


def test_frozen_workbench():
    root = paths.p6c_state_dir()
    before = hashlib.sha256(paths.prod_db().read_bytes()).digest()
    with pytest.raises(PermissionError):
        promote.promote(root,paths.prod_db())
    server,_ = editor.make_server(paths.ROOT/"02_reactions",port=0)
    with server:
        def get(path):
            code,body,_ = _request(server,"GET",path)
            assert code==200,body[:300]
            return body
        assert b"p6Light" in get("/?review=1")
        assert b"__KETCHER_CHUNK__" not in get("/ketcher_frame")
        assert b"/api/packet" in get("/blind")
        assert len(json.loads(get("/api/packet"))["cards"])==37
        q=json.loads(get("/api/review/workbench"))
        assert len(q["papers"])==10 and len(q["reactions"])==268
        assert len(json.loads(get("/api/review/workbench?light=GREEN"))["reactions"])==99
        rid=q["reactions"][0]["reaction_id"]
        d=json.loads(get("/api/review/reaction?rxn="+rid))
        assert d["review_p6c"]["m4_frozen"] and d["structure_image"]
        assert get(d["review_p6c"]["original_crop_url"])
        assert get(d["documents"][0]["source_url"]).startswith(b"%PDF")
        code,_,_=_request(server,"POST","/api/p6c/verdict",dict(reaction_id=rid,expected_revision=0,verdict="CONFIRMED"),
                          headers={"Origin":f"http://127.0.0.1:{server.server_port}"})
        assert code==403
    assert hashlib.sha256(paths.prod_db().read_bytes()).digest()==before


def test_staging(tmp_path):
    root=tmp_path/"02_reactions"/"p6c_state"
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
    assert len(list((tmp_path/"03_obsidian_vault/30_Reactions").glob("*.md")))==2
    run("litrxn","freeze","--root",tmp_path,"--project","phorbol","--version","smoke")
    assert len(next((tmp_path/"04_exports/verified_only").rglob("verified_reactions.jsonl")).read_text(encoding="utf8").splitlines())==2
