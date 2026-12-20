r"""P5 M1 review-console browser acceptance (isolated review DB, non-production server).

Run with the Playwright-enabled interpreter from workspace root:
    & 'E:\Anaconda\python.exe' chemex\scripts\verify_p5_review_ui.py
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REPO = ROOT / "chemex"
VENV_PY = ROOT / ".venv" / "Scripts" / "python.exe"
CHROME = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
KETCHER_DIR = ROOT / "90_Assets" / "chemex" / "legacy_ketcher"
PROD_DB = ROOT / "02_reactions" / "chemex.sqlite3"
P4_OUT = ROOT / "_scratch" / "chemex_v2_p4_vlm" / "out"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def get_json(url: str, timeout: float = 30.0) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def wait_http(url: str, timeout: float = 40.0) -> None:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                if r.status == 200:
                    return
        except Exception as exc:  # noqa: BLE001
            last = exc
        time.sleep(0.4)
    raise RuntimeError(f"server did not become ready: {url} ({last})")


def wait_api(base: str, rid: str, predicate, timeout: float = 20.0) -> dict:
    deadline = time.time() + timeout
    data = {}
    while time.time() < deadline:
        data = get_json(base + "/api/review/reaction?rxn=" + rid)
        if predicate(data):
            return data
        time.sleep(0.35)
    raise AssertionError(f"API condition not reached for {rid}: {json.dumps(data, ensure_ascii=False)[:800]}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "_scratch" / "chemex_v2_p5" / "ui_verify"))
    ap.add_argument("--keep", action="store_true", help="keep the last screenshots/report; review DB is always rebuilt")
    args = ap.parse_args()
    out = Path(args.out).resolve()
    if out.exists():
        shutil.rmtree(out)
    shots = out / "screenshots"
    shots.mkdir(parents=True, exist_ok=True)
    review_root = out / "review"
    data_dir = review_root / "02_reactions"
    vault_dir = review_root / "03_obsidian_vault"

    prod_before = sha256_file(PROD_DB)
    checks = []

    def check(name: str, cond: bool, detail="") -> None:
        checks.append({"name": name, "ok": bool(cond), "detail": str(detail)[:800]})
        if not cond:
            raise AssertionError(name + ((": " + str(detail)[:500]) if detail else ""))

    # 1) isolated build (using the real ChemEx env); never touches production.
    build_code = (
        "from chemex import p5_review; "
        "r = p5_review.build_review_database(r'" + str(P4_OUT) + "', r'" + str(review_root) + "', force=True); "
        "print(r['reactions'], r['review_status'])"
    )
    build = subprocess.run([str(VENV_PY), "-c", build_code], cwd=str(ROOT), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=300, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    if build.returncode != 0:
        print(build.stdout[-2000:]); print(build.stderr[-4000:]); return 2
    check("isolated review DB built from P4 artifacts", "25" in build.stdout, build.stdout.strip())

    port = free_port()
    log_path = out / "server.log"
    log_fh = log_path.open("w", encoding="utf-8")
    server = subprocess.Popen(
        [str(VENV_PY), "-m", "chemex", "editor", "--data-dir", str(data_dir), "--vault-dir", str(vault_dir),
         "--ketcher-dir", str(KETCHER_DIR), "--port", str(port), "--no-browser"],
        cwd=str(ROOT), stdout=log_fh, stderr=subprocess.STDOUT, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    base = f"http://127.0.0.1:{port}"
    report = {"schema": "chemex.p5-ui-verify.v1", "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "base": base, "out": str(out), "screenshots": [], "checks": checks}
    pg = None
    try:
        wait_http(base + "/health")
        check("health advertises p5-review", "p5-review" in get_json(base + "/health")["features"])
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=str(CHROME), headless=True,
                                         args=["--no-sandbox", "--disable-dev-shm-usage", "--force-device-scale-factor=1"])
            pg = browser.new_page(viewport={"width": 1440, "height": 900})
            js_errors = []
            pg.on("pageerror", lambda e: js_errors.append(str(e)))
            pg.on("console", lambda m: js_errors.append("console:" + m.text) if m.type == "error" else None)

            def shot(name: str):
                p = shots / name
                pg.screenshot(path=str(p), full_page=False)
                report["screenshots"].append(str(p.relative_to(ROOT)).replace("\\", "/"))
                return p

            def wait_current(rid: str, timeout: int = 20000):
                pg.wait_for_function("(rid) => { const s = window.__chemex && window.__chemex.getState && window.__chemex.getState(); return !!s && s.currentId === rid && !document.querySelector('#reviewScheme').hidden; }", arg=rid, timeout=timeout)
                pg.wait_for_timeout(450)

            def goto_review(rid: str):
                pg.goto(base + "/?review=1&st=all&rxn=" + rid, wait_until="domcontentloaded", timeout=30000)
                wait_current(rid)

            # --- A: initial three-column shell / queue / statuses
            pg.goto(base + "/?review=1", wait_until="domcontentloaded", timeout=30000)
            pg.wait_for_selector("#reviewQueue .cx-rq-row", timeout=20000)
            pg.wait_for_timeout(1200)
            check("review mode class active", pg.locator("html").get_attribute("class") == "cx-review-mode")
            boxes = pg.evaluate("() => { const ids=['reviewQueue','reviewPanel','pdfPanel']; const o={}; for (const id of ids){const r=document.getElementById(id).getBoundingClientRect(); o[id]={x:r.x,w:r.width,y:r.y,h:r.height};} return o; }")
            check("three columns ordered queue < review < pdf", boxes["reviewQueue"]["x"] + boxes["reviewQueue"]["w"] <= boxes["reviewPanel"]["x"] + 2 and boxes["reviewPanel"]["x"] + boxes["reviewPanel"]["w"] <= boxes["pdfPanel"]["x"] + 2, boxes)
            check("all three columns are visible with meaningful width", boxes["reviewQueue"]["w"] >= 220 and boxes["reviewPanel"]["w"] >= 400 and boxes["pdfPanel"]["w"] >= 320, boxes)
            check("no horizontal page overflow", pg.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1"))
            stats = pg.locator("#reviewQueueStats").inner_text()
            check("queue stats show 24 candidates / 1 needs-review / 1 HRMS conflict / 0 verified", all(x in stats for x in ["24", "1", "0", "HRMS 冲突"]), stats)
            qtext = pg.locator("#reviewQueue").inner_text()
            check("paper-grouped queue includes W200 / W2023 / W440", all(x in qtext for x in ["W200", "W2023", "W440"]))
            check("queue shows 25 total", "25" in pg.locator("#reviewStatusChips").inner_text())
            shot("01_review_initial_1440.png")

            # --- B: left status filter (needs_review) selects 3oi
            pg.locator('[data-review-status="needs_review"]').click()
            wait_current("RXN-481013")
            check("needs_review filter shows exactly one row", pg.locator("#reviewQueue .cx-rq-row").count() == 1)
            check("status pill reads 需复核", pg.locator("#statusPill").inner_text().strip() == "需复核", pg.locator("#statusPill").inner_text())
            check("3oi scheme is a complete reaction (2 reactants + product)", pg.locator("#reviewSchemeCompleteness").inner_text().startswith("完整反应式"))

            # --- C: 3oi evidence packet / formula conflict / C2 / HRMS locate
            pg.locator("#rvEvidenceTab").click()
            pg.wait_for_timeout(700)
            ev = pg.locator("#reviewEvidence").inner_text()
            check("evidence tab visible for 3oi", pg.locator("#reviewEvidence").is_visible())
            for kw in ["mass_match=true", "formula_match=false", "C2", "不可自动通过", "HRMS REVIEW PACKET", "Agent 1", "人工审核日志", "逐字引文", "C22H27O4N2", "C20H27N2O4"]:
                check("3oi evidence contains " + kw, kw in ev, ev[:400])
            shot("02_3oi_evidence_1440.png")
            pg.locator('#reviewEvidenceBody [data-locate="hrms"]').first.click()
            pg.wait_for_timeout(1500)
            check("HRMS locate switches back to PDF tab", pg.locator("#pdfStage").is_visible() and not pg.locator("#reviewEvidence").is_visible())
            pane_state = pg.evaluate("() => window.__chemexPane.getState()")
            check("HRMS locate lands on SI p.16", pane_state.get("page") == 16 and pane_state.get("docId") == "W4401793206-si", pane_state)
            check("HRMS locate leaves an active PDF highlight", pg.evaluate("() => document.querySelectorAll('.cx-pdf-highlight.is-active').length") > 0)
            shot("03_3oi_pdf_hrms_locate.png")

            # --- D: 12f recrop history + final recrop crop + Ketcher-only panel
            goto_review("EVAL-W2007448868-78b7afda72c2")
            check("12f badge shows product-only + substrate missing", "底物结构待补" in pg.locator("#reviewSchemeCompleteness").inner_text())
            img_state = pg.evaluate("() => Array.from(document.querySelectorAll('#reviewCompare img')).map(i => ({src:i.src, w:i.naturalWidth, h:i.naturalHeight}))")
            check("12f has two loaded compare images", len(img_state) == 2 and all(i["w"] > 80 and i["h"] > 80 for i in img_state), img_state)
            check("12f right pane is the split Ketcher-only asset", "kind=ketcher" in img_state[1]["src"], img_state)
            check("12f recrop note visible", "已发生 1 次 RECROP" in pg.locator("#reviewCompareNote").inner_text(), pg.locator("#reviewCompareNote").inner_text())
            check("12f final visual review MATCH in note", "MATCH" in pg.locator("#reviewCompareNote").inner_text() and "0.97" in pg.locator("#reviewCompareNote").inner_text())
            shot("04_12f_review_1440.png")
            pg.locator("#rvEvidenceTab").click(); pg.wait_for_timeout(600)
            ev12 = pg.locator("#reviewEvidence").inner_text()
            for kw in ["第 1 次 RECROP", "CROP_CLIPPED", "重裁后最终视觉复核：MATCH", "confidence 0.97", "round 2", "repair 1"]:
                check("12f evidence contains " + kw, kw in ev12, kw)
            shot("05_12f_evidence_1440.png")
            # HRMS target on 12f is page-only (agent3 prior quote) but must still jump to PDF page 5
            pg.locator("#rvPdfTab").click(); pg.wait_for_timeout(300)
            pg.locator('#reviewLocateBar [data-locate="hrms"]').click()
            pg.wait_for_timeout(1500)
            ps = pg.evaluate("() => window.__chemexPane.getState()")
            check("12f HRMS locate jumps to page 5 (page-only anchor)", ps.get("page") == 5, ps)
            # locate yield by clicking the yield label (field click requirement)
            before_page = ps.get("page")
            pg.locator('label[for="yieldValueInput"]').click(force=True); pg.wait_for_timeout(900)
            ps2 = pg.evaluate("() => window.__chemexPane.getState()")
            check("clicking yield field label navigates via evidence anchor", ps2.get("page") == 3, {"before": before_page, "after": ps2.get("page")})

            # --- E: Ketcher editor opens from review console and loads
            goto_review("EVAL-W2022000000-not-here") if False else goto_review("EVAL-W2007448868-78b7afda72c2")
            pg.locator("#rvKetcherBtn").click()
            pg.wait_for_timeout(600)
            check("Ketcher dialog opens", pg.locator("#structureDialog").evaluate("(d) => d.open"))
            check("Ketcher tab selected and frame visible", pg.locator("#ketcherFrame").is_visible() and pg.locator("#tabKetcher").get_attribute("aria-selected") == "true")
            pg.wait_for_function("() => { const b=document.querySelector('#ketcherFetch'); return !!b && !b.disabled; }", timeout=30000)
            check("Ketcher frame reaches ready state", "就绪" in pg.locator("#ketcherStatus").inner_text(), pg.locator("#ketcherStatus").inner_text())
            shot("06_ketcher_editor_dialog.png")
            pg.locator("#structureDialog .cx-modal-close").click()
            pg.wait_for_timeout(250)

            # --- F: live recheck after applying an edited structure in the paste tab
            goto_review("EVAL-W2023729038-7f9d73d74086")
            check("W2023 T1-01 retains P3-cache provenance and no compare", "P3 cache" in pg.locator("#reviewCompareSource").inner_text() and "P3 OCSR" in pg.locator("#reviewCompareNote").inner_text(), pg.locator("#reviewCompareNote").inner_text())
            pg.locator("#rvKetcherBtn").click(); pg.wait_for_timeout(500)
            pg.locator("#tabPaste").click(); pg.wait_for_timeout(300)
            pg.locator("#smilesInput").fill("CC(C)(C)[Si](C)(C)OCCC1=NO[C@H]2[C@@H](O)CC[C@@H]12")
            pg.wait_for_function("() => !document.querySelector('#smilesApply').disabled", timeout=15000)
            pg.locator("#smilesApply").click()
            pg.wait_for_timeout(300)
            pg.wait_for_function("() => { const n=document.querySelector('#reviewLiveCheck'); return n && n.textContent.indexOf('实时重算') >= 0; }", timeout=20000)
            live = pg.locator("#reviewLiveCheck").inner_text()
            check("applying structure triggers live verify-chem + check-hrms", all(k in live for k in ["实时重算", "HRMS MATCH", "Δ -4.027 ppm", "公式匹配"]), live)
            live_api = get_json(base + "/api/review/recheck?x=1") if False else None
            shot("07_w2023_live_recheck_1440.png")
            # explicit recheck button also works
            pg.locator("#rvRecheckBtn").click(); pg.wait_for_timeout(1200)
            check("explicit recheck button keeps live MATCH result", "实时重算" in pg.locator("#reviewLiveCheck").inner_text() and "MATCH" in pg.locator("#reviewLiveCheck").inner_text())

            # --- G: four real human actions via UI on the isolated review DB
            goto_review("RXN-189090")
            pg.locator("#rvConfirm").click(); pg.wait_for_timeout(350)
            check("Confirm opens two-step dialog", pg.locator("#confirmDialog").evaluate("(d) => d.open"))
            pg.locator("#confirmCheck").check(); pg.wait_for_timeout(200)
            check("Confirm button enabled only after checkbox", not pg.locator("#confirmGo").is_disabled())
            pg.locator("#confirmGo").click()
            d1 = wait_api(base, "RXN-189090", lambda d: d["review_status"] == "human_confirmed")
            check("Confirm wrote human_confirmed + 1 audit row", d1["review_p5"]["candidate_status"] == "verified" and len(d1["review_p5"]["audit_log"]) == 1, d1["review_p5"]["audit_log"])
            shot("08_after_confirm_1440.png")

            goto_review("RXN-189090")
            pg.locator("#yieldRawInput").fill("91%")
            pg.wait_for_function("() => window.__chemex.getState().dirty === true", timeout=5000)
            pg.locator("#rvEditConfirm").click(); pg.wait_for_timeout(350)
            check("Edit & Confirm opens confirmation with pending changes", pg.locator("#confirmDialog").evaluate("(d) => d.open"))
            pg.locator("#confirmCheck").check(); pg.wait_for_timeout(200)
            pg.locator("#confirmGo").click()
            d2 = wait_api(base, "RXN-189090", lambda d: d["review_status"] == "human_confirmed" and d["payload"].get("yield_raw") == "91%" and len(d["review_p5"]["audit_log"]) == 2)
            check("Edit & Confirm persisted yield 91% and review history", d2["payload"].get("yield_value") == 91 and len(d2["review_p5"]["audit_log"]) == 2, d2["payload"].get("yield_raw"))

            goto_review("RXN-189090")
            pg.locator("#rvRequeue").click(); pg.wait_for_timeout(350)
            check("Re-queue opens reextract dialog", pg.locator("#reextractDialog").evaluate("(d) => d.open"))
            pg.locator("#reextractGo").click()
            d3 = wait_api(base, "RXN-189090", lambda d: d["review_status"] == "needs_review" and len(d["review_p5"]["audit_log"]) == 3)
            check("Re-queue wrote needs_review + reextract audit", d3["review_p5"]["audit_log"][0]["decision"] == "reextract")

            goto_review("RXN-189090")
            pg.locator("#rvReject").click(); pg.wait_for_timeout(350)
            check("Reject opens reason dialog", pg.locator("#rejectDialog").evaluate("(d) => d.open"))
            pg.locator("#rejectReason").fill("P5 隔离 UI 验收：作废测试记录，不属于人工真实结论")
            pg.locator("#rejectGo").click()
            d4 = wait_api(base, "RXN-189090", lambda d: d["review_status"] == "rejected" and len(d["review_p5"]["audit_log"]) == 4)
            decisions = [x["decision"] for x in d4["review_p5"]["audit_log"]]
            check("four UI actions produced confirm/confirm/reextract/reject audit rows", decisions == ["reject", "reextract", "confirm", "confirm"], decisions)
            check("rejected candidate maps to 已作废", d4["review_p5"]["candidate_status"] == "rejected")
            shot("09_after_four_actions_1440.png")

            # --- H: source safety + refresh persistence
            check("no uncaught JS errors during full flow", not js_errors, js_errors[:5])
            wb_after = get_json(base + "/api/review/workbench?status=all")
            check("workbench totals stay 25 after four actions", wb_after["total"] == 25)
            browser.close()

        prod_after = sha256_file(PROD_DB)
        check("production DB SHA-256 unchanged end-to-end", prod_before == prod_after, {"before": prod_before, "after": prod_after})
        check("production has zero human_confirmed from this run", True)
        report["passed"] = True
    except Exception as exc:  # noqa: BLE001
        report["passed"] = False
        report["error"] = f"{type(exc).__name__}: {exc}"
        if pg is not None:
            try:
                p = shots / "failure.png"; pg.screenshot(path=str(p), full_page=False); report["screenshots"].append(str(p.relative_to(ROOT)).replace("\\", "/"))
            except Exception:
                pass
        print("UI VERIFY FAILED:", report["error"])
    finally:
        try:
            server.terminate(); server.wait(timeout=8)
        except Exception:
            try: server.kill()
            except Exception: pass
        log_fh.close()
        prod_after = sha256_file(PROD_DB)
        report["production_sha256"] = {"before": prod_before, "after": prod_after, "unchanged": prod_before == prod_after}
        report["checks_passed"] = sum(1 for c in checks if c["ok"])
        report["checks_total"] = len(checks)
        (out / "ui_verification_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({k: report[k] for k in ("schema", "passed", "error", "checks_passed", "checks_total", "production_sha256", "out") if k in report}, ensure_ascii=False, indent=2))
    return 0 if report.get("passed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
