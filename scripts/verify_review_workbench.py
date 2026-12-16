#!/usr/bin/env python3
"""Run the review-workbench acceptance scenarios in a real Chrome against an
isolated copy of the data. Never writes to the production DB or vault.

Typical run (Playwright is available in the dp4plus env; ChemEx's RDKit lives in
the Anaconda env):

    dp4plus\\python.exe chemex\\scripts\\verify_review_workbench.py \\
        --server-python E:\\Anaconda\\python.exe

The script copies 02_reactions to _scratch/wb_verified_ws, starts a loopback
server on a free port, drives the real DOM (not a mock page), and writes
chemex/reports/workbench_ui_verification.json + screenshots.
"""
from __future__ import annotations

import argparse
import json
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from urllib.parse import urlsplit
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REPORTS = ROOT / "chemex" / "reports"
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"

try:
    from playwright.sync_api import sync_playwright  # type: ignore
except Exception as exc:  # pragma: no cover - environment helper
    raise SystemExit(
        "This script needs Playwright (e.g. run it with the dp4plus Python). "
        f"Import error: {exc}"
    )


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def http_json(url: str, *, data: dict | None = None, timeout: int = 5):
    request = urllib.request.Request(url)
    if data is not None:
        request.data = json.dumps(data).encode("utf-8")
        request.add_header("Content-Type", "application/json")
        parts = urlsplit(url)
        request.add_header("Origin", f"{parts.scheme}://{parts.netloc}")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


def wait_health(base: str, timeout: float = 12) -> dict:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            return http_json(base + "/health", timeout=2)
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(0.2)
    raise RuntimeError(f"server health timeout: {last}")


def prepare_workspace() -> Path:
    target = ROOT / "_scratch" / "wb_verified_ws"
    # The target is always this fixed scratch path, resolved before deleting.
    resolved = target.resolve()
    if resolved.parent != (ROOT / "_scratch").resolve() or resolved.name != "wb_verified_ws":
        raise RuntimeError(f"refusing to clean unexpected path: {resolved}")
    if resolved.exists():
        shutil.rmtree(resolved)
    (resolved / "03_obsidian_vault").mkdir(parents=True)
    shutil.copytree(
        ROOT / "02_reactions", resolved / "02_reactions",
        ignore=shutil.ignore_patterns("backups", "exports", "invalidations", "reextract_requests", "*.sqlite3-wal", "*.sqlite3-shm"),
    )
    return resolved


class Checks:
    def __init__(self):
        self.items: list[dict] = []

    def add(self, name: str, ok: bool, detail=None):
        self.items.append({"name": name, "ok": bool(ok), "detail": detail})
        print(("PASS " if ok else "FAIL ") + name + (f" :: {detail}" if detail is not None else ""), flush=True)

    def summary(self) -> dict:
        return {"passed": sum(1 for x in self.items if x["ok"]), "failed": sum(1 for x in self.items if not x["ok"]), "checks": self.items}


def desktop(playwright, base: str, checks: Checks):
    b = playwright.chromium.launch(executable_path=CHROME, headless=True, args=["--no-sandbox"])
    try:
        # ---------- 1. data view: load, typography, missing conditions, edit/save/confirm ----------
        pg = b.new_page(viewport={"width": 1280, "height": 800})
        errors: list[str] = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto(base + "/?rxn=RXN-933201", wait_until="domcontentloaded")
        pg.wait_for_function("()=>document.querySelector('#currentId').textContent==='RXN-933201'", timeout=15000)
        pg.wait_for_timeout(500)
        body = pg.locator("#panelData").inner_text()
        checks.add("sample fields visible", all(x in body for x in ["82%", "90%", "产物", "分离", "单步", "CH₂Cl₂", "缺温度和时间"]))
        checks.add("normal page hides provider/hash/raw flag codes", all(x not in body for x in ["provider", "structure_hash", "ENTRY_TEMP_TIME_NOT_RESOLVED"]))
        initial = pg.evaluate("()=>window.__chemuChemex.getState()")
        checks.add("editor lazy until draw tab", initial["ketcherInitStarted"] is False and initial["adapterReady"] is False)

        pg.click('[data-focus="temperature_c"]')
        pg.wait_for_selector('[data-inline-input="temperature_c"]')
        checks.add("missing hint focuses first missing input", pg.evaluate("()=>document.activeElement?.getAttribute('data-inline-input')") == "temperature_c")
        pg.fill('[data-inline-input="temperature_c"]', "-10")
        pg.press('[data-inline-input="temperature_c"]', "Enter")
        pg.wait_for_timeout(200)
        cur = pg.evaluate("()=>window.__chemuChemex.getCurrent().draft")
        checks.add("negative temperature local draft", cur["temperature_c"] == -10)
        checks.add("only time remains missing", "缺时间" in pg.locator("#missingHints").inner_text())
        pg.click("#timeTrigger")
        pg.fill('[data-inline-input="time_h"]', "2")
        pg.press('[data-inline-input="time_h"]', "Escape")
        pg.wait_for_timeout(150)
        checks.add("Esc restores value edited before commit", pg.evaluate("()=>window.__chemuChemex.getCurrent().draft.time_h") is None)
        pg.click("#timeTrigger")
        pg.fill('[data-inline-input="time_h"]', "2")
        pg.press('[data-inline-input="time_h"]', "Enter")
        pg.wait_for_timeout(200)
        checks.add("filling conditions keeps server verify hint", "条件待核验" in pg.locator("#missingHints").inner_text())
        raw_flags = http_json(base + "/api/reaction?rxn=RXN-933201")["payload"]["flags"]
        checks.add("raw flags untouched after local fill", "ENTRY_TEMP_TIME_NOT_RESOLVED" in raw_flags)
        pg.click("#eeTrigger")
        pg.fill('[data-inline-input="ee"]', ">99")
        pg.press('[data-inline-input="ee"]', "Enter")
        pg.wait_for_timeout(150)
        checks.add("ee comparison text preserved", pg.locator("#eeTrigger").inner_text() == ">99")
        # yield editor single/range/back to single
        pg.click("#yieldTrigger")
        pg.wait_for_selector("#yieldEditArea .cx-yield-edit")
        pg.click('#yieldEditArea .cx-mode-btn:has-text("区间")')
        pg.fill('[data-yield-temp="lower"]', "78")
        pg.fill('[data-yield-temp="upper"]', "82")
        pg.click('#yieldEditArea button:has-text("应用")')
        pg.wait_for_timeout(200)
        checks.add("yield range shows 78–82% with no midpoint", pg.locator("#yieldTrigger").inner_text() == "78–82%" and pg.evaluate("()=>window.__chemuChemex.getCurrent().draft.yield_value") is None)
        checks.add("raw 82% vs numeric 78–82 conflict is shown for checking", "请核对" in pg.locator("#yieldError").inner_text())
        pg.click("#yieldTrigger")
        pg.click('#yieldEditArea .cx-mode-btn:has-text("单值")')
        pg.fill('[data-yield-temp="value"]', "82")
        pg.click('#yieldEditArea button:has-text("应用")')
        pg.wait_for_timeout(200)
        pg.click("#notesToggle")
        pg.wait_for_selector("#notesEditor")
        pg.input_value("#notesEditor")   # ensure the editor is ready before typing
        pg.fill("#notesEditor", "第一行\n第二行：人工核对 SI p.3")
        pg.wait_for_timeout(150)
        checks.add("notes Enter preserves newline", "\n" in pg.evaluate("()=>window.__chemuChemex.getCurrent().draft.notes"))
        rev0 = pg.evaluate("()=>window.__chemuChemex.getCurrent().revision")
        pg.click("#btnConfirm")
        pg.wait_for_function("()=>!window.__chemuChemex.getState().writing && window.__chemuChemex.getState().primary==='确认通过'", timeout=20000)
        pg.wait_for_timeout(300)
        saved = pg.evaluate("()=>window.__chemuChemex.getCurrent()")
        api = http_json(base + "/api/reaction?rxn=RXN-933201")
        checks.add("save changes writes once and returns to confirm", saved["revision"] == rev0 + 1 and saved["status"] == "draft" and api["revision"] == rev0 + 1)
        checks.add("saved conditions/ee/notes authoritative", api["payload"]["temperature_c"] == -10 and api["payload"]["time_h"] == 2 and api["payload"]["ee"] == ">99" and "人工核对" in api["payload"]["notes"])
        pg.click("#btnConfirm")
        pg.wait_for_selector("dialog.cx-dialog[open]")
        pg.locator("dialog[open] button.cx-primary").click()
        pg.wait_for_function("()=>!window.__chemuChemex.getState().writing && window.__chemuChemex.getCurrent().status==='human_confirmed'", timeout=20000)
        pg.wait_for_timeout(300)
        recovered = pg.evaluate("()=>window.__chemuChemex.getState()")
        checks.add("confirm is human_confirmed and primary becomes 已通过", recovered["primary"] == "已通过" and pg.locator("#btnConfirm").is_disabled())
        toast_text = pg.locator("#cxToastRegion").inner_text()
        checks.add("after confirm stays on record and offers explicit next action", "下一条" in toast_text and recovered["currentId"] == "RXN-933201")
        checks.add("no uncaught page errors in data flow", not errors)
        pg.close()

        # ---------- 2. queue filtering does not replace current record ----------
        pg = b.new_page(viewport={"width": 1280, "height": 800})
        pg.goto(base + "/", wait_until="domcontentloaded")
        pg.wait_for_function("()=>document.querySelector('#currentId').textContent.startsWith('RXN-')", timeout=15000)
        original = pg.locator("#currentId").inner_text()
        pg.click("#queueTrigger")
        pg.wait_for_selector("#queuePopover:not([hidden])")
        checks.add("queue search autofocus", pg.evaluate("()=>document.activeElement.id") == "queueSearch")
        checks.add("queue count distinguishes filtered and total", "筛选" in pg.locator("#queueCount").inner_text() and "共 81 条" in pg.locator("#queueCount").inner_text())
        pg.fill("#queueSearch", "zzz-no-match")
        pg.wait_for_timeout(700)
        checks.add("empty search keeps current and says 不在筛选", pg.locator("#currentId").inner_text() == original and pg.locator("#queuePos").inner_text() == "不在筛选" and pg.locator("#queueEmpty").is_visible())
        pg.click("#queueEmptyClear")
        pg.wait_for_timeout(700)
        checks.add("clear filters restores queue and retains current", pg.input_value("#queueSearch") == "" and pg.locator("#currentId").inner_text() == original and "共 81 条" in pg.locator("#queueCount").inner_text())
        pg.fill("#queueSearch", "RXN-266420")
        pg.wait_for_timeout(700)
        before = pg.locator("#currentId").inner_text()
        pg.keyboard.press("ArrowDown")
        pg.keyboard.press("Enter")
        pg.wait_for_timeout(900)
        checks.add("search does not auto-switch; Enter opens selected", before == original and pg.locator("#currentId").inner_text() == "RXN-266420")
        pg.close()

        # ---------- 3. draw view: lazy load, resize no fit/content overwrite, text drawer save, snapshots ----------
        pg = b.new_page(viewport={"width": 1280, "height": 800})
        draw_errors: list[str] = []
        pg.on("pageerror", lambda e: draw_errors.append(str(e)))
        pg.goto(base + "/?rxn=RXN-234821", wait_until="domcontentloaded")
        pg.wait_for_function("()=>document.querySelector('#currentId').textContent==='RXN-234821'", timeout=15000)
        pg.click("#tabDraw")
        pg.wait_for_function("()=>window.__chemuChemex.getState().adapterReady===true", timeout=30000)
        pg.wait_for_function("()=>window.__chemuChemex.getState().adapterRecordId==='RXN-234821'", timeout=10000)
        pg.wait_for_timeout(900)
        frame = next(f for f in pg.frames if "/ketcher_frame" in f.url)
        expected_smiles = http_json(base + "/api/reaction?rxn=RXN-234821")["payload"]["structure"]["reaction_smiles"]
        loaded = frame.evaluate("async()=>await window.__chemexKetcherCore.getSmiles()")
        def canonical(smiles: str):
            result = http_json(base + "/api/structure/preview", data={"reaction_id": "RXN-234821", "reaction_smiles": smiles})
            return result["structure"]["reaction_smiles"]
        def connectivity(smiles: str):
            # Ketcher may explicitly annotate an otherwise unspecified imine E/Z
            # geometry on export; compare connectivity for the load check, and
            # use exact raw equality for the no-overwrite resize check below.
            return canonical(smiles).replace("/", "").replace("\\", "").replace("@", "")
        chem_equal = connectivity(loaded) == connectivity(expected_smiles)
        checks.add("Ketcher loads current record after ready without race (connectivity semantics)", chem_equal,
                   {"loaded": loaded, "expected": expected_smiles, "ketcher_stereo_note": "Ketcher may add explicit imine E/Z annotation on export"})
        dims1 = frame.evaluate("()=>{const e=window.__chemexKetcherCore.editor,r=e.render;return {zoom:r.options.zoom,sz:r.sz.x,content:window.__chemexKetcherCore.getSmiles()}}") if False else frame.evaluate("()=>{const e=window.__chemexKetcherCore.editor,r=e.render;return {zoom:r.options.zoom,sz:r.sz.x}}")
        pg.set_viewport_size({"width": 1000, "height": 700})
        pg.wait_for_timeout(500)
        dims2 = frame.evaluate("()=>{const e=window.__chemexKetcherCore.editor,r=e.render;return {zoom:r.options.zoom,sz:r.sz.x}}")
        after_resize = frame.evaluate("async()=>await window.__chemexKetcherCore.getSmiles()")
        checks.add("resizeViewBox resizes canvas without fit or content overwrite", dims2["sz"] < dims1["sz"] and dims2["zoom"] == dims1["zoom"] and after_resize == loaded, {"before": dims1, "after": dims2})
        pg.set_viewport_size({"width": 1280, "height": 800})
        pg.wait_for_timeout(400)
        host_ratio = pg.evaluate("()=>{const a=document.querySelector('#editorHost').getBoundingClientRect(),b=document.querySelector('#panelDraw').getBoundingClientRect();return a.height/b.height}")
        checks.add("draw editor frame >=80% of content height at 1280x800", host_ratio >= 0.8, round(host_ratio, 3))
        checks.add("Ketcher status overlay hidden after ready", frame.evaluate("()=>getComputedStyle(document.querySelector('#status')).display==='none'"))

        pg.click("#smilesDrawerBtn")
        pg.wait_for_selector("dialog[open]")
        pg.fill('textarea[data-drawer-text="reactants"]', "C=C")
        pg.fill('textarea[data-drawer-text="products"]', "CC")
        pg.wait_for_timeout(150)
        checks.add("drawer side edits explicitly rebuild reaction SMILES", pg.input_value('textarea[data-drawer-text="reaction"]') == "C=C>>CC")
        pg.click('dialog[open] button:has-text("文本 → 画布")')
        pg.wait_for_function("()=>window.__chemuChemex.getCurrent().structure.appliedSmiles==='C=C>>CC'", timeout=15000)
        pg.wait_for_timeout(700)
        checks.add("text → canvas applies to draft only (not yet submitted)", pg.evaluate("()=>window.__chemuChemex.getState().appliedStructureDirty") and pg.evaluate("()=>window.__chemuChemex.getCurrent().status") == "draft")
        pg.locator("dialog[open] .cx-dialog-foot button").click()
        pg.wait_for_timeout(150)
        pg.click("#btnConfirm")
        pg.wait_for_function("()=>window.__chemuChemex.getState().view==='data' && !window.__chemuChemex.getState().writing", timeout=30000)
        pg.wait_for_timeout(900)
        after_save = http_json(base + "/api/reaction?rxn=RXN-234821")
        checks.add("save-and-back persists structure only and returns to data", after_save["payload"]["structure"]["reaction_smiles"] == "C=C>>CC" and after_save["review_status"] == "draft" and after_save["revision"] >= 1)
        checks.add("saved structure has refreshed SVG preview", bool(after_save["structure_image"]) and pg.evaluate("()=>window.__chemuChemex.getState().appliedStructureDirty===false"))

        # overwrite target side with snapshot + recovery
        pg.click("#tabDraw")
        pg.wait_for_function("()=>window.__chemuChemex.getState().view==='draw' && !window.__chemuChemex.getState().ketcherLoadingId", timeout=15000)
        pg.wait_for_timeout(500)
        pg.click("#smilesDrawerBtn")
        pg.wait_for_selector("dialog[open]")
        raw = pg.locator('textarea[aria-label="ChemDraw 原始文本"]')
        raw.fill("CCO")
        pg.locator('dialog[open] button:has-text("解析文本")').click()
        pg.wait_for_function("()=>window.__chemuChemex.getCurrent().structure.appliedSmiles==='C=C>>CCO'", timeout=15000)
        pg.wait_for_timeout(500)
        raw.fill("C=CC")
        pg.locator('dialog[open] button:has-text("解析文本")').click()
        pg.wait_for_selector('dialog[open] .cx-dialog-title:has-text("替换产物结构")', timeout=10000)
        pg.locator("dialog[open]").last.locator('button:has-text("替换并保留快照")').click()
        pg.wait_for_function("()=>window.__chemuChemex.getCurrent().structure.appliedSmiles==='C=C>>C=CC'", timeout=15000)
        pg.wait_for_timeout(500)
        checks.add("overwrite target asks confirmation and keeps snapshot", pg.evaluate("()=>window.__chemuChemex.getState().snapshots") == 1)
        pg.locator('dialog[open] button:has-text("恢复快照")').last.click()
        pg.wait_for_timeout(1000)
        checks.add("snapshot recovery restores prior applied structure", pg.evaluate("()=>window.__chemuChemex.getCurrent().structure.appliedSmiles") == "C=C>>CCO")
        # Close the drawer before operating the main draw-view toolbar again.
        pg.locator("dialog[open] .cx-dialog-foot button").click()
        pg.wait_for_timeout(150)

        # single molecule on canvas requires explicit role; undo history is cleared on programmatic set
        frame = next(f for f in pg.frames if "/ketcher_frame" in f.url)
        frame.evaluate("async()=>{await window.__chemexKetcherCore.setMolecule('CCO')}")
        pg.wait_for_timeout(600)
        checks.add("user-like Ketcher change marks canvas dirty", pg.evaluate("()=>window.__chemuChemex.getState().pendingStructureWork") is True)
        pg.click("#applyDraftBtn")
        pg.wait_for_selector("dialog[open]", timeout=8000)
        checks.add("single molecule asks role", "单个分子" in pg.locator("dialog[open]").inner_text())
        pg.locator('dialog[open] button:has-text("作为产物")').click()
        pg.wait_for_function("()=>window.__chemuChemex.getCurrent().structure.appliedSmiles==='C=C>>CCO' && !window.__chemuChemex.getState().pendingStructureWork", timeout=15000)
        pg.wait_for_timeout(600)
        checks.add("chosen role updates draft and composed canvas", pg.evaluate("()=>window.__chemuChemex.getState().pendingStructureWork") is False and frame.evaluate("async()=>await window.__chemexKetcherCore.getSmiles()") == "C=C>>CCO")
        # reset restores last saved baseline and keeps a recoverable snapshot
        pg.click("#resetCanvasBtn")
        pg.wait_for_selector("dialog[open]", timeout=8000)
        pg.locator("dialog[open] button:has-text('还原画布')").click()
        pg.wait_for_timeout(1200)
        reset_state = pg.evaluate("()=>window.__chemuChemex.getCurrent().structure")
        checks.add("reset restores most-recent loaded/saved baseline, keeps canvas & draft consistent, protects unsaved draft",
                   reset_state["appliedSmiles"] == reset_state["loadedSmiles"] and reset_state["canvasDirty"] is False
                   and pg.evaluate("()=>window.__chemuChemex.getState().snapshots") >= 2, reset_state)
        # undo isolation after programmatic load
        undo = frame.evaluate("()=>{try{const e=window.__chemexKetcherCore.editor; e.undo(); return 'undone'}catch(err){return String(err.message||err)}}")
        checks.add("programmatic load clears undo stack (no previous record/content restore)", "empty" in undo.lower(), undo)

        # OCSR unavailable still explicit and non-destructive
        before_ocsr = http_json(base + "/api/reaction?rxn=RXN-234821")["revision"]
        pg.click("#ocsrBtn")
        pg.wait_for_selector("dialog[open]")
        crop = next((ROOT / "_scratch" / "wb_verified_ws" / "02_reactions" / "assets" / "crops").rglob("*.png"))
        pg.set_input_files("dialog[open] input[type=file]", str(crop))
        pg.wait_for_function("()=>document.querySelector('dialog[open]')?.innerText.includes('OCSR 当前不可用')", timeout=20000)
        checks.add("OCSR unavailable is explicit and writes nothing", http_json(base + "/api/reaction?rxn=RXN-234821")["revision"] == before_ocsr and "没有" not in pg.locator("dialog[open]").inner_text()[:10])
        pg.locator('dialog[open] .cx-dialog-foot button:has-text("取消")').click()
        checks.add("no uncaught page errors in structure flow", not draw_errors)
        pg.close()
        checks.add("no uncaught page errors overall", not errors and not draw_errors)
    finally:
        b.close()


def responsive(playwright, base: str, checks: Checks, take_shots: bool = True):
    b = playwright.chromium.launch(executable_path=CHROME, headless=True, args=["--no-sandbox"])
    try:
        pg = b.new_page(viewport={"width": 1280, "height": 800})
        pg.goto(base + "/?rxn=RXN-933201", wait_until="domcontentloaded")
        pg.wait_for_function("()=>document.querySelector('#currentId').textContent==='RXN-933201'", timeout=15000)
        audit = []
        for w, h in [(1280, 800), (900, 720), (760, 720), (759, 720), (560, 720), (480, 720), (360, 720), (1024, 720)]:
            pg.set_viewport_size({"width": w, "height": h})
            pg.wait_for_timeout(250)
            m = pg.evaluate("""() => {
              const vis=e=>{const r=e.getBoundingClientRect();return r.width>0&&r.height>0};
              const btns=[...document.querySelectorAll('.cx-topbar button')].filter(vis).map(e=>e.getBoundingClientRect());
              let overlap=false; for(let i=0;i<btns.length;i++)for(let j=i+1;j<btns.length;j++){const a=btns[i],b=btns[j];if(a.left<b.right-1&&b.left<a.right-1&&a.top<b.bottom-1&&b.top<a.bottom-1)overlap=true;}
              return {w:innerWidth,h:innerHeight,docW:document.documentElement.scrollWidth,bodyW:document.body.scrollWidth,overlap,topH:Math.round(document.querySelector('.cx-topbar').getBoundingClientRect().height),primaryVisible:vis(document.querySelector('#btnConfirm')),tabsVisible:vis(document.querySelector('.cx-tabs')),metrics:getComputedStyle(document.querySelector('.cx-metrics')).gridTemplateColumns.split(' ').length,conditionsH:Math.round(document.querySelector('.cx-conditions').getBoundingClientRect().height)};
            }""")
            audit.append(m)
            checks.add(f"no horizontal overflow at {w}x{h}", m["docW"] == w and m["bodyW"] == w and not m["overlap"], m)
        checks.add("760px starts single-row topbar (48/49px)", audit[2]["topH"] <= 49)
        checks.add("759px switches to wrapped two-row topbar", audit[3]["topH"] > 49)
        checks.add(">=760 four metric columns, 400-559 two, <400 one", audit[0]["metrics"] == 4 and audit[4]["metrics"] == 2 and audit[6]["metrics"] == 1)
        # capture final screenshots from a clean page
        if take_shots:
            REPORTS.mkdir(parents=True, exist_ok=True)
            pg.set_viewport_size({"width": 1280, "height": 800})
            for theme in ("light", "dark"):
                pg.evaluate("(t)=>localStorage.setItem('chemex-theme',t)", theme)
                pg.reload(wait_until="domcontentloaded")
                pg.wait_for_function("()=>document.querySelector('#currentId').textContent==='RXN-933201'", timeout=15000)
                pg.wait_for_timeout(650)
                pg.screenshot(path=str(REPORTS / f"wb_1280_{theme}.png"))
                pg.click("#tabDraw")
                pg.wait_for_function("()=>window.__chemuChemex.getState().adapterReady===true", timeout=30000)
                pg.wait_for_function("()=>!window.__chemuChemex.getState().ketcherLoadingId", timeout=10000)
                pg.wait_for_timeout(650)
                pg.screenshot(path=str(REPORTS / f"wb_1280_draw_{theme}.png"))
            pg.evaluate("()=>localStorage.setItem('chemex-theme','light')")
            pg.set_viewport_size({"width": 360, "height": 720})
            pg.reload(wait_until="domcontentloaded")
            pg.wait_for_function("()=>document.querySelector('#currentId').textContent==='RXN-933201'", timeout=15000)
            pg.wait_for_timeout(600)
            pg.screenshot(path=str(REPORTS / "wb_360x720_data_light.png"))
            pg.click("#tabDraw")
            pg.wait_for_function("()=>window.__chemuChemex.getState().adapterReady===true", timeout=30000)
            pg.wait_for_function("()=>!window.__chemuChemex.getState().ketcherLoadingId", timeout=10000)
            pg.wait_for_timeout(600)
            pg.screenshot(path=str(REPORTS / "wb_360x720_draw_light.png"))
            pg.set_viewport_size({"width": 759, "height": 720})
            pg.click("#tabData")
            pg.wait_for_timeout(500)
            pg.screenshot(path=str(REPORTS / "wb_759x720_data_light.png"))
            pg.set_viewport_size({"width": 900, "height": 720})
            pg.wait_for_timeout(500)
            pg.screenshot(path=str(REPORTS / "wb_900x720_data_light.png"))
            pg.evaluate("()=>localStorage.setItem('chemex-theme','auto')")
        return audit
    finally:
        b.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--server-python", default=sys.executable)
    parser.add_argument("--base-url", default=None, help="use an existing isolated test server instead of starting one")
    parser.add_argument("--no-screenshots", action="store_true")
    args = parser.parse_args()
    checks = Checks()
    proc = None
    base = args.base_url.rstrip("/") if args.base_url else None
    try:
        if not base:
            workspace = prepare_workspace()
            port = free_port()
            base = f"http://127.0.0.1:{port}"
            cmd = [
                args.server_python, "-m", "chemex", "editor", "--port", str(port),
                "--data-dir", str(workspace / "02_reactions"), "--vault-dir", str(workspace / "03_obsidian_vault"),
                "--ketcher-dir", str(ROOT / "90_Assets" / "chemex" / "legacy_ketcher"), "--no-browser",
            ]
            proc = subprocess.Popen(cmd, cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            wait_health(base)
        with sync_playwright() as playwright:
            desktop(playwright, base, checks)
            audit = responsive(playwright, base, checks, take_shots=not args.no_screenshots)
        report = {"base": base, "isolated_copy": not bool(args.base_url), "responsive": audit, **checks.summary()}
        REPORTS.mkdir(parents=True, exist_ok=True)
        (REPORTS / "workbench_ui_verification.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"passed": report["passed"], "failed": report["failed"]}, ensure_ascii=False))
        return 0 if report["failed"] == 0 else 1
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except Exception:  # noqa: BLE001
                proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
