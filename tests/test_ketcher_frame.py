"""Tests for the reusable Ketcher iframe bridge (chemex/static/ketcher_frame.html).

The static tests always run.  A real-Chrome protocol smoke test is opt-in because
it needs Playwright, a local Chrome/Edge and the shared legacy Ketcher assets:

    $env:CHEMEX_KETCHER_BROWSER_SMOKE = '1'
    C:\\Users\\...\\envs\\dp4plus\\python.exe -m pytest chemex/tests/test_ketcher_frame.py -q

The smoke test starts an isolated in-process ChemEx server on an ephemeral
loopback port with temp data directories, drives a same-origin parent harness in
headless Chrome, and never touches review data, the live server, or any
save/confirm control.
"""
from __future__ import annotations

import itertools
import os
import re
import threading
import time
from pathlib import Path

import pytest

from chemex import editor

ROOT = Path(__file__).resolve().parents[3]
FRAME_HTML = ROOT / "code" / "chemex" / "workbench" / "static" / "ketcher_frame.html"
REAL_LEGACY = ROOT / "data" / "assets" / "chemex" / "legacy_ketcher"
CHROME_CANDIDATES = [
    os.environ.get("CHEMEX_CHROME", ""),
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


def _fake_legacy(tmp_path: Path) -> Path:
    legacy = tmp_path / "fake_legacy"
    assets = legacy / "assets"
    assets.mkdir(parents=True)
    (assets / "ketcherCanvas-test.js").write_text("/* legacy ketcher chunk */\n", encoding="utf-8")
    (assets / "ketcherCanvas-test.css").write_text("/* legacy ketcher css */\n", encoding="utf-8")
    (assets / "index-small.css").write_text("/* base */\n", encoding="utf-8")
    (assets / "index-large.css").write_text("/* main */\n" * 8, encoding="utf-8")
    (legacy / "ketcher").mkdir()
    return legacy


# ---------------------------------------------------------------------------
# Static template tests (fast, no browser)
# ---------------------------------------------------------------------------

def test_frame_template_keeps_legacy_surface_and_substitutes_placeholders(tmp_path):
    html = editor._frame_html(_fake_legacy(tmp_path))
    # Existing workbench/test compatibility: loader call + legacy message names.
    for legacy_token in ("mountKetcher", "set-smiles", "get-smiles", "__chemexKetcher",
                         "ketcher-ready", "ketcher-error", "set-done", "smiles",
                         "staticResourcesUrl", "block: initial", "window.parent"):
        assert legacy_token in html, legacy_token
    # The four template placeholders are still substituted by editor._frame_html.
    for placeholder in ("__KETCHER_CHUNK__", "__BASE_CSS__", "__MAIN_CSS__", "__KETCHER_CSS__"):
        assert placeholder not in html
    assert html.count("ketcherCanvas-test.js") == 1
    assert "index-small.css" in html and "index-large.css" in html
    # Extra bridge protocol.
    for token in ("'ping'", "'pong'", "'resize'", "'resize-done'", "'clear'", "cleared: true",
                  "'get-molfile'", "'set-molfile'", "'get-content'", "'content-change'",
                  "source: 'ketcher'", "'molfile'", "'content'", "cleared"):
        assert token in html, token


def test_frame_template_hardens_messaging_and_uses_real_ketcher_apis():
    html = FRAME_HTML.read_text(encoding="utf-8")
    # Replies are addressed to the frame's own origin, never a wildcard.
    assert "parent.postMessage(data, location.origin)" in html
    assert not re.search(r"postMessage\s*\([^()]*,\s*['\"]\*['\"]\s*\)", html)
    # Incoming events must be same-origin direct-parent messages with an object payload.
    assert "event.origin !== location.origin" in html
    assert "event.source !== window.parent" in html
    assert "Array.isArray(d)" in html
    assert "typeof d !== 'object'" in html
    assert "typeof d.type !== 'string'" in html
    # Installed Ketcher 3.21 real APIs (not guessed facade methods): the facade
    # only has setMolecule/getMolfile/getSmiles, so the registry lookup and the
    # editor.render.resizeViewBox/editor.clearHistory/changeEvent calls matter.
    assert "getKetcher" in html
    assert "render.resizeViewBox()" in html
    assert "clearHistory" in html and html.count("resetHistory();") >= 2
    assert "changeEvent.add" in html
    # Resize must not fit/recenter/reload, and the bridge must not reload itself.
    for banned in ("zoomAccordingContent", "centerStruct(", "setZoom(", "location.reload",
                   "window.location.href", "document.location.reload"):
        assert banned not in html, banned
    # The real size guard avoids calling resizeViewBox with a zero-sized hidden canvas.
    assert "width > 0 && height > 0" in html
    # The loading hint is hidden once ready so it does not cover Ketcher's toolbar.
    assert "status.hidden = true" in html
    # ketcher-ready is deferred until the mount wrapper's trailing initial set settles.
    assert "beginReadySettlement" in html and "await settled" in html
    # A silent same-content no-op must not be reported as a parse failure.
    assert "alreadyThere" in html and "looksLikeMolfile" in html
    # Lazy init stays with the parent: no iframe is created by this document.
    assert "<iframe" not in html


# ---------------------------------------------------------------------------
# Real-browser smoke (opt-in; requires Playwright + local Chrome + real assets)
# ---------------------------------------------------------------------------

PARENT_HTML = r"""<!doctype html>
<html><head><meta charset="utf-8"><title>ketcher bridge test parent</title></head>
<body style="margin:0;background:#eee">
<div id="frame-slot" style="width:900px;height:600px"></div>
<script>
window.__test = {
  messages: [],
  createFrame: function (src, w, h) {
    var slot = document.getElementById('frame-slot');
    slot.style.width = w + 'px'; slot.style.height = h + 'px';
    var old = document.getElementById('kf'); if (old) old.remove();
    var f = document.createElement('iframe'); f.id = 'kf'; f.src = src || '/ketcher_frame?block=';
    f.style.cssText = 'width:100%;height:100%;border:0;display:block';
    slot.appendChild(f); return true;
  }
};
window.addEventListener('message', function (event) {
  var f = document.getElementById('kf');
  if (!f || event.origin !== location.origin || event.source !== f.contentWindow) return;
  window.__test.messages.push(event.data);
});
</script></body></html>
"""


EARLY_PARENT_HTML = r"""<!doctype html>
<html><head><meta charset="utf-8"><title>ketcher bridge early-set parent</title></head>
<body style="margin:0">
<div id="frame-slot" style="width:900px;height:600px"></div>
<script>
// Emulates the real workbench: the record structure is pushed the instant
// ketcher-ready arrives (this used to race the mount wrapper's trailing setMolecule('')).
window.__test = {messages: [], earlySent: false, createFrame: function () {
  var f = document.createElement('iframe'); f.id = 'kf'; f.src = '/ketcher_frame?block=';
  f.style.cssText = 'width:100%;height:100%;border:0;display:block';
  document.getElementById('frame-slot').appendChild(f); return true;
}};
window.addEventListener('message', function (event) {
  var f = document.getElementById('kf');
  if (!f || event.origin !== location.origin || event.source !== f.contentWindow) return;
  window.__test.messages.push(event.data);
  if (event.data && event.data.type === 'ketcher-ready' && !window.__test.earlySent) {
    window.__test.earlySent = true;
    f.contentWindow.postMessage({type: 'set-smiles', id: 'early-1', smiles: 'C=C>>CC', reason: 'record'}, location.origin);
  }
});
</script></body></html>
"""


def _find_chrome() -> str | None:
    for candidate in CHROME_CANDIDATES:
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def _browser_smoke_skip_reason() -> str | None:
    if os.environ.get("CHEMEX_KETCHER_BROWSER_SMOKE", "").lower() not in {"1", "true", "yes", "on"}:
        return "set CHEMEX_KETCHER_BROWSER_SMOKE=1 to run the real Chrome Ketcher bridge smoke"
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
    except Exception as exc:  # pragma: no cover - depends on the local env
        return f"playwright is unavailable: {exc}"
    if _find_chrome() is None:
        return "no local Chrome/Edge executable found"
    legacy = Path(os.environ.get("CHEMEX_KETCHER_DIR") or REAL_LEGACY)
    if not list((legacy / "assets").glob("ketcherCanvas-*.js")):
        return f"real legacy Ketcher assets not found at {legacy}"
    return None


@pytest.mark.skipif(_browser_smoke_skip_reason() is not None, reason=str(_browser_smoke_skip_reason()))
def test_real_chrome_ketcher_bridge_protocol(tmp_path):
    from playwright.sync_api import sync_playwright

    chrome = _find_chrome()
    legacy = Path(os.environ.get("CHEMEX_KETCHER_DIR") or REAL_LEGACY).resolve()
    server, info = editor.make_server(tmp_path / "data" / "reactions", tmp_path / "vault",
                                      port=0, legacy_dir=legacy)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    browser = None
    page = None
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=chrome, headless=True,
                                         args=["--no-first-run", "--disable-extensions"])
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.route(re.compile(r".*/__ketcher_parent.*"),
                       lambda route: route.fulfill(status=200, content_type="text/html; charset=utf-8", body=PARENT_HTML))
            page.goto(info["url"] + "__ketcher_parent", wait_until="domcontentloaded")
            page.evaluate("() => window.__test.createFrame('/ketcher_frame?block=', 900, 600)")
            page.wait_for_function("() => window.__test.messages.some(m => m.type === 'ketcher-ready')", timeout=90000)
            frame = next(f for f in page.frames if "/ketcher_frame" in f.url)
            frame.wait_for_function("() => !!window.__chemexKetcher", timeout=30000)
            time.sleep(0.8)
            ids = itertools.count(1)

            def state():
                return frame.evaluate(r"""(() => {
                  const c = window.__chemexKetcher, core = window.__chemexKetcherCore, ed = core && core.editor;
                  const r = ed && ed.render;
                  const btn = Array.from(document.querySelectorAll('[data-testid="undo"]')).find(b => b.getBoundingClientRect().width > 0);
                  return {
                    facadeKeys: c ? Object.keys(c).sort() : null,
                    hasCore: !!core, coreIsFacade: core === c,
                    editorMethods: ed ? {resizeViewBox: typeof (r && r.resizeViewBox), clearHistory: typeof ed.clearHistory,
                      clear: typeof ed.clear, changeEventAdd: typeof (core.changeEvent && core.changeEvent.add),
                      historySize: typeof ed.historySize} : null,
                    history: ed && ed.historySize ? ed.historySize() : null,
                    undoDisabled: btn ? !!btn.disabled : null,
                    sz: r && r.sz ? {x: r.sz.x, y: r.sz.y} : null,
                    viewBox: r && r.viewBox ? {minX: r.viewBox.minX, minY: r.viewBox.minY, width: r.viewBox.width, height: r.viewBox.height} : null,
                    zoom: r && r.options ? r.options.zoom : null,
                    client: r && r.clientArea ? {w: r.clientArea.clientWidth, h: r.clientArea.clientHeight} : null,
                    status: (document.getElementById('status') || {}).textContent,
                    statusHidden: !!(document.getElementById('status') || {}).hidden,
                    statusDisplay: (() => { const s = document.getElementById('status'); return s ? getComputedStyle(s).display : null; })()
                  };
                })()""")

            def msgs_since(since):
                return page.evaluate("(since) => window.__test.messages.slice(since)", since)

            def request(mtype, extra=None, expect=None, timeout=30000):
                msg = {"type": mtype, "id": "q%d" % next(ids)}
                if extra:
                    msg.update(extra)
                since = page.evaluate("() => window.__test.messages.length")
                page.evaluate("(m) => document.getElementById('kf').contentWindow.postMessage(m, location.origin)", msg)
                if expect is None:
                    return msg, None, []
                page.wait_for_function(
                    "(spec) => window.__test.messages.some((m, i) => i >= spec.since && m.type === spec.type && m.id === spec.id)",
                    arg={"since": since, "type": expect, "id": msg["id"]}, timeout=timeout)
                msgs = msgs_since(since)
                reply = next(m for m in msgs if m.get("type") == expect and m.get("id") == msg["id"])
                return msg, reply, msgs

            # --- load: lazy iframe creation, legacy facade + real instance, no startup echo ---
            assert [m.get("type") for m in page.evaluate("() => window.__test.messages")] == ["ketcher-ready"]
            st = state()
            assert st["facadeKeys"] == ["getMolfile", "getSmiles", "setMolecule"]
            assert st["hasCore"] is True and st["coreIsFacade"] is False
            assert st["editorMethods"] == {"resizeViewBox": "function", "clearHistory": "function", "clear": "function",
                                           "changeEventAdd": "function", "historySize": "function"}
            # ketcher-ready is only announced after both mount initial actions settled.
            assert st["history"] == {"undo": 2, "redo": 0}
            assert "Ketcher 就绪" in st["status"]
            # The loading hint must be hidden once ready so it cannot cover Ketcher's toolbar.
            assert st["statusHidden"] is True and st["statusDisplay"] == "none"
            assert st["client"]["w"] > 0 and st["sz"] == {"x": st["client"]["w"], "y": st["client"]["h"]}

            # --- ping / get-smiles ---
            msg, reply, _ = request("ping", expect="pong")
            assert reply == {"type": "pong", "id": msg["id"], "ready": True, "state": "ready"}
            msg, reply, _ = request("get-smiles", expect="smiles")
            assert reply["id"] == msg["id"] and reply["smiles"] == ""

            # --- clear on an already-empty canvas is reliable/quiet (and idempotent) ---
            msg, reply, msgs = request("clear", expect="set-done")
            time.sleep(0.3)
            assert reply == {"type": "set-done", "id": msg["id"], "cleared": True}
            assert [m["type"] for m in msgs] == ["set-done"]
            msg, reply, msgs = request("clear", expect="set-done")
            time.sleep(0.3)
            assert reply["cleared"] is True and [m["type"] for m in msgs] == ["set-done"]
            st = state()
            assert st["history"] == {"undo": 0, "redo": 0} and st["undoDisabled"] is True
            msg, reply, _ = request("get-smiles", expect="smiles")
            assert reply["smiles"] == ""
            # old pushToKetcher('') flow: empty set-smiles on an empty canvas is a quiet success
            msg, reply, msgs = request("set-smiles", {"smiles": ""}, expect="set-done")
            time.sleep(0.3)
            assert [m["type"] for m in msgs] == ["set-done"]
            msg, reply, _ = request("get-smiles", expect="smiles")
            assert reply["smiles"] == "" and state()["history"] == {"undo": 0, "redo": 0}

            # --- set-smiles: set-done only (no content-change), clean history ---
            msg, reply, msgs = request("set-smiles", {"smiles": "CCO"}, expect="set-done")
            time.sleep(0.35)
            assert msgs == [{"type": "set-done", "id": msg["id"]}]
            msg, reply, _ = request("get-smiles", expect="smiles")
            assert reply["smiles"] == "CCO"
            st = state()
            assert st["history"] == {"undo": 0, "redo": 0}
            assert st["undoDisabled"] is True
            # applying identical content again must be accepted (never a false parse error)
            msg, reply, msgs = request("set-smiles", {"smiles": "CCO"}, expect="set-done")
            time.sleep(0.35)
            assert [m["type"] for m in msgs] == ["set-done"]
            assert state()["history"] == {"undo": 0, "redo": 0}

            # --- switching items cannot undo back into the previous item ---
            msg, reply, msgs = request("set-smiles", {"smiles": "CCC"}, expect="set-done")
            time.sleep(0.35)
            assert [m["type"] for m in msgs] == ["set-done"]
            st = state()
            assert st["history"] == {"undo": 0, "redo": 0} and st["undoDisabled"] is True
            since = page.evaluate("() => window.__test.messages.length")
            frame.evaluate(r"""(() => { const b = Array.from(document.querySelectorAll('[data-testid="undo"]')).find(x => x.getBoundingClientRect().width > 0); if (b) b.click(); })()""")
            time.sleep(0.5)
            msg, reply, _ = request("get-smiles", expect="smiles")
            assert reply["smiles"] == "CCC"  # undo button was disabled by clearHistory; nothing came back
            assert [m["type"] for m in msgs_since(since)] == ["smiles"]  # only the get-smiles reply; no content-change

            # --- get-molfile / set-molfile roundtrip ---
            msg, reply, _ = request("get-molfile", expect="molfile")
            molfile = reply["molfile"]
            assert reply["id"] == msg["id"] and reply["version"] == "auto"
            assert "V2000" in molfile and "M  END" in molfile
            msg, reply, _ = request("get-molfile", {"version": "v3000"}, expect="molfile")
            v3000 = reply["molfile"]
            assert reply["version"] == "v3000" and "V3000" in v3000
            msg, reply, msgs = request("clear", expect="set-done")
            time.sleep(0.3)
            assert reply == {"type": "set-done", "id": msg["id"], "cleared": True}
            assert [m["type"] for m in msgs] == ["set-done"]
            msg, reply, _ = request("get-smiles", expect="smiles")
            assert reply["smiles"] == ""
            msg, reply, msgs = request("set-molfile", {"molfile": molfile}, expect="set-done")
            time.sleep(0.35)
            assert [m["type"] for m in msgs] == ["set-done"]  # no content-change for programmatic set-molfile
            msg, reply, _ = request("get-smiles", expect="smiles")
            assert reply["smiles"] == "CCC"
            assert state()["history"] == {"undo": 0, "redo": 0}
            # identical molfile applied again: still accepted, quiet, history reset
            msg, reply, msgs = request("set-molfile", {"molfile": molfile}, expect="set-done")
            time.sleep(0.35)
            assert [m["type"] for m in msgs] == ["set-done"]
            assert state()["history"] == {"undo": 0, "redo": 0}

            # --- get-content: molecule snapshot ---
            msg, reply, _ = request("get-content", expect="content")
            assert reply["type"] == "content" and reply["id"] == msg["id"]
            assert reply["smiles"] == "CCC" and reply["isReaction"] is False and reply["empty"] is False
            assert "V2000" in reply["molfile"] and reply["rxn"] is None
            assert isinstance(reply["ket"], str) and "ket_version" in reply["ket"]
            assert reply["history"] == {"undo": 0, "redo": 0}

            # --- invalid input: error {type,id,message}; old content survives ---
            msg, reply, _ = request("set-smiles", {"smiles": "not-a-smiles-@@@"}, expect="error")
            assert reply["type"] == "error" and reply["id"] == msg["id"] and "SMILES" in reply["message"]
            msg, reply, _ = request("get-smiles", expect="smiles")
            assert reply["smiles"] == "CCC"
            msg, reply, _ = request("set-molfile", {"molfile": "this is not a molfile"}, expect="error")
            assert reply["type"] == "error" and reply["id"] == msg["id"] and "molfile" in reply["message"]
            msg, reply, _ = request("get-smiles", expect="smiles")
            assert reply["smiles"] == "CCC"

            # --- reaction: get-molfile rejects, get-content carries RXN; no content-change ---
            msg, reply, msgs = request("set-smiles", {"smiles": "CCO>>CC"}, expect="set-done")
            time.sleep(0.35)
            assert [m["type"] for m in msgs] == ["set-done"]
            msg, reply, _ = request("get-smiles", expect="smiles")
            assert reply["smiles"] == "CCO>>CC"
            msg, reply, _ = request("get-molfile", expect="error")
            assert reply["id"] == msg["id"] and "MOL" in reply["message"]
            msg, reply, _ = request("get-content", expect="content")
            assert reply["isReaction"] is True and reply["empty"] is False and reply["molfile"] is None
            assert reply["rxn"].startswith("$RXN") and "ket_version" in reply["ket"]
            assert reply["history"] == {"undo": 0, "redo": 0}

            # --- clear via protocol ---
            msg, reply, msgs = request("clear", expect="set-done")
            time.sleep(0.3)
            assert reply["cleared"] is True and [m["type"] for m in msgs] == ["set-done"]
            msg, reply, _ = request("get-content", expect="content")
            assert reply["smiles"] == "" and reply["empty"] is True and reply["history"] == {"undo": 0, "redo": 0}

            # --- forged/non-conforming messages dispatched inside the frame are ignored ---
            since = page.evaluate("() => window.__test.messages.length")
            frame.evaluate(r"""(() => {
              const cases = [
                {data: {type: 'ping', id: 'evil-origin'}, origin: 'http://evil.example', source: window.parent},
                {data: {type: 'ping', id: 'evil-source'}, origin: location.origin, source: window},
                {data: JSON.stringify({type: 'ping', id: 'evil-string'}), origin: location.origin, source: window.parent},
                {data: null, origin: location.origin, source: window.parent},
                {data: [{type: 'ping', id: 'evil-array'}], origin: location.origin, source: window.parent},
                {data: {type: 7, id: 'evil-type'}, origin: location.origin, source: window.parent}
              ];
              for (const init of cases) window.dispatchEvent(new MessageEvent('message', init));
            })()""")
            time.sleep(0.5)
            assert msgs_since(since) == []
            msg, reply, _ = request("ping", expect="pong")
            assert reply["ready"] is True and reply["id"] == msg["id"]

            # --- resize with content present: real resizeViewBox, content preserved, no fit/reload ---
            msg, reply, _ = request("set-smiles", {"smiles": "CCO"}, expect="set-done")
            time.sleep(0.35)
            before = state()
            page.evaluate("() => { const el = document.getElementById('frame-slot'); el.style.width = '700px'; el.style.height = '480px'; }")
            time.sleep(0.8)
            msg, reply, msgs = request("resize", expect="resize-done")
            time.sleep(0.3)
            after = state()
            assert reply["id"] == msg["id"]
            assert after["client"]["w"] < before["client"]["w"] and after["client"]["h"] < before["client"]["h"]
            assert reply["width"] == after["client"]["w"] == after["sz"]["x"]
            assert reply["height"] == after["client"]["h"] == after["sz"]["y"]
            assert after["viewBox"]["width"] == after["sz"]["x"] and after["viewBox"]["height"] == after["sz"]["y"]
            assert after["viewBox"]["minX"] == before["viewBox"]["minX"] and after["viewBox"]["minY"] == before["viewBox"]["minY"]
            assert after["zoom"] == before["zoom"] == reply["zoom"]
            assert [m["type"] for m in msgs] == ["resize-done"]  # no content-change / reload from resize
            msg, reply, _ = request("get-smiles", expect="smiles")
            assert reply["smiles"] == "CCO"  # resize never overwrites content

            # --- real user edit (keyboard '1' + mouse drag on the Ketcher canvas) -> content-change ---
            since = page.evaluate("() => window.__test.messages.length")
            box = frame.locator('[data-testid="ketcher-canvas"]:visible').first.bounding_box()
            assert box and box["width"] > 100 and box["height"] > 100
            x1 = box["x"] + box["width"] * 0.35
            y1 = box["y"] + box["height"] * 0.5
            page.mouse.click(x1, y1)
            time.sleep(0.2)
            page.keyboard.press("1")
            time.sleep(0.3)
            page.mouse.move(x1, y1)
            time.sleep(0.12)
            page.mouse.down()
            page.mouse.move(x1 + 30, y1, steps=5)
            page.mouse.move(x1 + 90, y1, steps=8)
            page.mouse.up()
            page.wait_for_function(
                "(since) => window.__test.messages.slice(since).some(m => m.type === 'content-change')",
                arg=since, timeout=15000)
            edit_msgs = msgs_since(since)
            changes = [m for m in edit_msgs if m.get("type") == "content-change"]
            assert len(changes) >= 1
            assert changes[0] == {"type": "content-change", "source": "ketcher"}
            msg, reply, _ = request("get-smiles", expect="smiles")
            edited_smiles = reply["smiles"]
            assert edited_smiles and edited_smiles != "CCO"
            assert state()["history"]["undo"] >= 1

            # --- a following parent set is quiet again, clears history, and stays the new baseline ---
            msg, reply, msgs = request("set-smiles", {"smiles": "CCN"}, expect="set-done")
            time.sleep(0.45)
            assert [m["type"] for m in msgs] == ["set-done"]
            msg, reply, _ = request("get-smiles", expect="smiles")
            assert reply["smiles"] == "CCN"
            st = state()
            assert st["history"] == {"undo": 0, "redo": 0} and st["undoDisabled"] is True

            # --- v3000 set-molfile roundtrip ---
            msg, reply, msgs = request("set-molfile", {"molfile": v3000}, expect="set-done")
            time.sleep(0.35)
            assert [m["type"] for m in msgs] == ["set-done"]
            msg, reply, _ = request("get-smiles", expect="smiles")
            assert reply["smiles"] == "CCC"
            assert state()["history"] == {"undo": 0, "redo": 0}

            assert page_errors == []
            page.screenshot(path=str(tmp_path / "ketcher_bridge_smoke.png"))
    finally:
        try:
            if browser is not None:
                browser.close()
        except Exception:
            pass
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.skipif(_browser_smoke_skip_reason() is not None, reason=str(_browser_smoke_skip_reason()))
def test_real_chrome_immediate_set_after_ready_survives_mount_settling(tmp_path):
    """ketcher-ready must only be sent once the mount's trailing initial set is done.

    Regression observed on Ketcher 3.21: onReady fired after the first initial
    history action while the mount wrapper's second initial setMolecule(block='')
    was still in flight. A parent that pushes the record SMILES immediately on
    ketcher-ready got set-done but the canvas ended up empty again.
    """
    from playwright.sync_api import sync_playwright

    chrome = _find_chrome()
    legacy = Path(os.environ.get("CHEMEX_KETCHER_DIR") or REAL_LEGACY).resolve()
    server, info = editor.make_server(tmp_path / "data" / "reactions", tmp_path / "vault",
                                      port=0, legacy_dir=legacy)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    browser = None
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=chrome, headless=True,
                                         args=["--no-first-run", "--disable-extensions"])
            page = browser.new_page(viewport={"width": 1200, "height": 850})
            page_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.route(re.compile(r".*/__ketcher_parent.*"),
                       lambda route: route.fulfill(status=200, content_type="text/html; charset=utf-8", body=EARLY_PARENT_HTML))
            page.goto(info["url"] + "__ketcher_parent", wait_until="domcontentloaded")
            page.evaluate("() => window.__test.createFrame()")
            page.wait_for_function("() => window.__test.messages.some(m => m.type === 'ketcher-ready')", timeout=90000)
            # EARLY_PARENT_HTML pushed set-smiles('C=C>>CC') while handling ketcher-ready.
            page.wait_for_function("() => window.__test.messages.some(m => m.type === 'set-done' && m.id === 'early-1')",
                                   timeout=30000)
            time.sleep(1.2)
            frame = next(f for f in page.frames if "/ketcher_frame" in f.url)
            # The reaction SMILES must still be on the canvas one second later (no trailing '' overwrite).
            assert frame.evaluate("async () => await window.__chemexKetcherCore.getSmiles()") == "C=C>>CC"

            def post_and_wait(msg, expect, timeout=30000):
                since = page.evaluate("() => window.__test.messages.length")
                page.evaluate("(m) => document.getElementById('kf').contentWindow.postMessage(m, location.origin)", msg)
                page.wait_for_function(
                    "(spec) => window.__test.messages.some((m, i) => i >= spec.since && m.type === spec.type && m.id === spec.id)",
                    arg={"since": since, "type": expect, "id": msg["id"]}, timeout=timeout)
                msgs = page.evaluate("(since) => window.__test.messages.slice(since)", since)
                return next(m for m in msgs if m.get("type") == expect and m.get("id") == msg["id"]), msgs

            reply, msgs = post_and_wait({"type": "get-smiles", "id": "check-1"}, "smiles")
            assert reply["smiles"] == "C=C>>CC"
            assert [m.get("type") for m in msgs] == ["smiles"]

            # An immediate follow-up switch also sticks, is quiet, and resets history.
            page.evaluate("(m) => document.getElementById('kf').contentWindow.postMessage(m, location.origin)",
                          {"type": "set-smiles", "id": "next-1", "smiles": "CCN"})
            page.wait_for_function("() => window.__test.messages.some(m => m.type === 'set-done' && m.id === 'next-1')",
                                   timeout=30000)
            time.sleep(1.2)
            reply, _ = post_and_wait({"type": "get-smiles", "id": "check-2"}, "smiles")
            assert reply["smiles"] == "CCN"
            st = frame.evaluate(r"""(() => {
              const ed = window.__chemexKetcherCore.editor;
              const btn = Array.from(document.querySelectorAll('[data-testid="undo"]')).find(x => x.getBoundingClientRect().width > 0);
              return {history: ed.historySize(), undoDisabled: btn ? !!btn.disabled : null};
            })()""")
            assert st["history"] == {"undo": 0, "redo": 0} and st["undoDisabled"] is True
            assert [m.get("type") for m in page.evaluate("() => window.__test.messages")] == \
                ["ketcher-ready", "set-done", "smiles", "set-done", "smiles"]
            assert page_errors == []
    finally:
        try:
            if browser is not None:
                browser.close()
        except Exception:
            pass
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
