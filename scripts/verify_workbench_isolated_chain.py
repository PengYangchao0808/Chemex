"""Writable full-chain test on an isolated copy of the production DB (Workbench v3).

This script is intentionally run only against a throw-away copy of the DB on a
non-production port (e.g. 8767). It exercises the UI path a human uses and the
v3 shortcut contract: edit fields -> save draft via overflow menu (#moreBtn ->
#btnSave) -> hover-only structure tools -> paste a ChemLasso SMILES -> save
structure preview -> two-step human confirmation (A / Ctrl+Enter -> checkbox ->
#confirmGo) which auto-advances to the next reaction in the filtered list. It
then probes S = skip (no write; dirty prompts #leaveDialog), Ctrl/Cmd+S = save
draft, F = needs_fix, E = structure edit, and verifies letter shortcuts are
masked while a textarea is focused.
"""
from __future__ import annotations
import argparse, json, sqlite3, sys, time, traceback, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
RID = "RXN-933201"
SHORTCUT_RID = "RXN-255982"


def get_json(base, path):
    with urllib.request.urlopen(base + path, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def db_counts(db: Path):
    conn = sqlite3.connect("file:" + str(db).replace("\\", "/") + "?mode=ro", uri=True)
    try:
        return {
            "reviews": conn.execute("SELECT COUNT(*) FROM reviews").fetchone()[0],
            "reactions": conn.execute("SELECT COUNT(*) FROM reactions").fetchone()[0],
            "statuses": {r[0]: r[1] for r in conn.execute("SELECT review_status, COUNT(*) FROM reactions GROUP BY review_status")},
        }
    finally:
        conn.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8767")
    ap.add_argument("--data-dir", required=True)
    ap.add_argument("--vault-dir", required=True)
    ap.add_argument("--out", default="chemex/reports/workbench_v2_isolated_chain.json")
    ap.add_argument("--screenshots", default="chemex/reports/evidence")
    ap.add_argument("--chrome", default=CHROME)
    a = ap.parse_args()
    base = a.base.rstrip("/"); root = Path(__file__).resolve().parents[2]
    data_dir = Path(a.data_dir); data_dir = data_dir if data_dir.is_absolute() else root / data_dir
    vault_dir = Path(a.vault_dir); vault_dir = vault_dir if vault_dir.is_absolute() else root / vault_dir
    out = Path(a.out); out = out if out.is_absolute() else root / out
    shots = Path(a.screenshots); shots = shots if shots.is_absolute() else root / shots
    out.parent.mkdir(parents=True, exist_ok=True); shots.mkdir(parents=True, exist_ok=True)
    db = data_dir / "chemex.sqlite3"

    report = {
        "schema": "chemex.workbench.v3.isolated_chain/1",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "base": base, "data_dir": str(data_dir), "vault_dir": str(vault_dir),
        "db_before": db_counts(db), "steps": [], "checks": [], "fatal": None,
        "console_errors": [], "console_warnings": [], "failed_requests": [], "http_errors": [], "post_requests": [],
    }

    def check(name, ok, detail=None):
        report["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
        return bool(ok)

    before = get_json(base, "/api/reaction?rxn=" + RID)
    wb = get_json(base, "/api/workbench")
    filtered = [r["reaction_id"] for r in wb["reactions"]]
    idx_933 = filtered.index(RID)
    idx_255 = filtered.index(SHORTCUT_RID)
    next_933 = filtered[idx_933 + 1]
    next_255 = filtered[idx_255 + 1]
    report["filtered_order"] = {"count": len(filtered), "index_RXN-933201": idx_933, "next_after_RXN-933201": next_933, "index_RXN-255982": idx_255, "next_after_RXN-255982": next_255}
    check("setup.initial_RXN-933201_rev1_draft_machine_edit", before["revision"] == 1 and before["review_status"] == "draft" and before["state_kind"] == "machine_edit", {k: before[k] for k in ("revision", "review_status", "state_kind", "state_label")})
    before_skip = get_json(base, "/api/reaction?rxn=" + SHORTCUT_RID)
    check("setup.initial_RXN-255982_rev0_draft_no_reviews", before_skip["revision"] == 0 and before_skip["review_status"] == "draft" and before_skip.get("review_count") == 0, {k: before_skip.get(k) for k in ("revision", "review_status", "state_kind", "review_count")})

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=a.chrome, headless=True, args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
            page.on("pageerror", lambda e: report["console_errors"].append("pageerror: " + str(e)))
            page.on("console", lambda m: (report["console_errors"] if m.type == "error" else report["console_warnings"]).append("console." + m.type + ": " + m.text) if m.type in ("error", "warning") else None)
            page.on("requestfailed", lambda r: report["failed_requests"].append(r.method + " " + r.url + " " + str(r.failure)))
            page.on("response", lambda r: report["http_errors"].append({"status": r.status, "method": r.request.method, "url": r.url}) if r.status >= 400 else None)
            page.on("request", lambda r: report["post_requests"].append({"method": r.method, "url": r.url}) if r.method not in ("GET", "HEAD") else None)

            def state():
                return page.evaluate("() => window.__chemex.getState()")

            def blur():
                page.evaluate("() => { const el = document.activeElement; if (el && el.blur) el.blur(); }")

            def wait_current(rid):
                page.wait_for_function("""(rid) => {
                  const s = window.__chemex.getState();
                  return !!(s && !s.loading && !s.writing && s.currentId === rid && s.pane && s.pane.reactionId === rid);
                }""", arg=rid, timeout=45000)
                page.wait_for_timeout(600)

            def menu_state():
                return page.evaluate(r"""() => {
                  const d = document.querySelector("#moreDialog"); const out = {};
                  for (const id of ["btnSave", "btnNeedsFix", "btnReject", "rawJsonBtn", "reextractBtn", "resetDraftBtn"]) {
                    const el = d.querySelector("#" + id); if (!el) { out[id] = null; continue; }
                    const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
                    out[id] = {visible: r.width > 0 && r.height > 0 && s.display !== "none" && s.visibility !== "hidden", disabled: !!el.disabled, text: (el.innerText || "").replace(/\s+/g, " ").trim()};
                  }
                  return {open: d.open, items: out};
                }""")

            def save_via_menu(expected_rev, timeout=25000, screenshot=None):
                page.locator("#moreBtn").click()
                page.wait_for_function("""() => { const d = document.querySelector("#moreDialog"); return !!(d && d.open); }""", timeout=5000)
                page.wait_for_timeout(220)
                ms = menu_state()
                if screenshot:
                    page.screenshot(path=str(shots / screenshot))
                assert ms["open"], "more dialog did not open"
                assert ms["items"]["btnSave"] and ms["items"]["btnSave"]["visible"] and not ms["items"]["btnSave"]["disabled"], "btnSave not enabled in menu: " + json.dumps(ms, ensure_ascii=False)
                page.locator("#btnSave").click()
                page.wait_for_function("""(rev) => { const s = window.__chemex.getState(); return s.revision === rev && !s.writing && !s.loading; }""", arg=expected_rev, timeout=timeout)
                page.wait_for_timeout(520)
                closed = page.evaluate("""() => !document.querySelector("#moreDialog").open""")
                return {"opened": True, "btnSaveEnabled": True, "menu": ms, "dialogClosedAfterSave": closed}

            # ---------------------------------------------------------- load
            page.goto(base + "/?rxn=" + RID, wait_until="domcontentloaded", timeout=45000)
            page.evaluate("async () => { await window.__chemex.ready; }")
            page.wait_for_function("""() => {
              const s = window.__chemex.getState();
              return !!(s && s.currentId === "RXN-933201" && !s.loading && s.pane && s.pane.reactionId === "RXN-933201" && s.pane.docId === "W4401793206-si" && s.pane.page === 3 && s.revision === 1);
            }""", timeout=45000)
            page.wait_for_timeout(950)
            st0 = state()
            load_info = {
                "state": {k: st0[k] for k in ("currentId", "revision", "reviewStatus", "stateKind", "stateLabel", "dirty", "progress")},
                "pane": st0["pane"],
                "progressText": (page.locator("#progressText").inner_text() or "").strip(),
                "evidenceAreaCount": page.locator("#evidenceArea").count(), "evidenceGridCount": page.locator("#evidenceGrid").count(),
                "evidenceChips": page.locator("#evidenceChips .cx-ev-chip").count(), "reviewDockVisible": page.locator("#reviewDock").is_visible(),
            }
            report["steps"].append({"step": "load", **load_info})
            check("load.v3_layout_no_evidence_grid_and_dock_visible", load_info["evidenceAreaCount"] == 0 and load_info["evidenceGridCount"] == 0 and load_info["evidenceChips"] == 2 and load_info["reviewDockVisible"] and load_info["progressText"] == f"{idx_933 + 1} / {len(filtered)}", load_info)

            # ---------------------------------------------------------- 1. edit + menu save draft
            page.locator("#yieldRawInput").fill("84%")
            page.locator("#timeInput").fill("2")
            page.locator("#temperatureInput").fill("25")
            page.locator("#notesInput").fill("E2E 人工草稿：核对 SI p.3 后修订。")
            page.wait_for_timeout(300)
            st_edit = state()
            assert st_edit["dirty"], "form did not become dirty after edits"
            assert page.locator("#yieldValueInput").input_value() == "84", "yield_value was not auto-computed from yield_raw 84%"
            menu_save_1 = save_via_menu(2, screenshot="workbench_v3_isolated_menu.png")
            d2 = get_json(base, "/api/reaction?rxn=" + RID)
            st2 = state()
            step2 = {
                "step": "save_draft_via_menu", "revision": d2["revision"], "review_status": d2["review_status"], "state_kind": d2["state_kind"], "state_label": d2["state_label"],
                "yield_raw": d2["payload"].get("yield_raw"), "yield_value": d2["payload"].get("yield_value"), "time_h": d2["payload"].get("time_h"), "temperature_c": d2["payload"].get("temperature_c"),
                "last_review": d2["last_review"], "menu": menu_save_1, "ui_state_after": {k: st2[k] for k in ("revision", "reviewStatus", "stateKind", "stateLabel", "dirty", "currentId")},
            }
            report["steps"].append(step2)
            check("save_draft.menu_save_writes_rev2_human_draft", bool(d2["revision"] == 2 and d2["review_status"] == "draft" and d2["state_kind"] == "human_draft" and d2["state_label"] == "人工草稿 rev2 (未人审)" and d2["payload"].get("yield_raw") == "84%" and d2["payload"].get("yield_value") == 84 and d2["payload"].get("temperature_c") == 25 and d2["payload"].get("time_h") == 2 and "E2E 人工草稿" in d2["payload"].get("notes", "") and d2["last_review"]["decision"] == "draft_edit" and d2["last_review"]["source"] == "loopback-editor" and st2["dirty"] is False and st2["currentId"] == RID and menu_save_1["dialogClosedAfterSave"]), step2)

            # ---------------------------------------------------------- 2. hover-only structure tools + SMILES paste + menu save
            # Park the pointer on the PDF pane so the resting state is truly un-hovered
            # after the menu closed (the prior click position was over the scheme card).
            page.mouse.move(120, 480)
            page.wait_for_timeout(350)
            tools_before = page.evaluate("""() => {
              const t = document.querySelector(".cx-scheme-tools"); const b = document.querySelector("#btnPaste"); const s = getComputedStyle(t); const r = b.getBoundingClientRect();
              return {toolOpacity: s.opacity, toolPointerEvents: s.pointerEvents, toolDisplay: s.display, toolVisibility: s.visibility, btnRect: {w: r.width, h: r.height}};
            }""")
            check("structure.tools_hidden_until_hover", float(tools_before["toolOpacity"]) <= 0.05 and tools_before["toolPointerEvents"] == "none", tools_before)
            page.locator("#schemeArea").hover()
            page.wait_for_function("""() => { const t = document.querySelector(".cx-scheme-tools"); if (!t) return false; const s = getComputedStyle(t); return parseFloat(s.opacity) > 0.9 && s.pointerEvents !== "none"; }""", timeout=5000)
            page.wait_for_timeout(150)
            tools_after = page.evaluate("""() => { const t = document.querySelector(".cx-scheme-tools"); const s = getComputedStyle(t); return {toolOpacity: s.opacity, toolPointerEvents: s.pointerEvents}; }""")
            check("structure.tools_revealed_on_hover", float(tools_after["toolOpacity"]) > 0.9, tools_after)
            page.locator("#btnPaste").click()
            page.wait_for_function("""() => { const d = document.querySelector("#structureDialog"); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(350)
            page.locator("#smilesInput").fill("CCO")
            page.wait_for_function("""() => {
              const v = document.querySelector("#smilesValidation"); const b = document.querySelector("#smilesApply");
              return !!(v && /合法/.test(v.textContent || "") && (v.title || "").includes("CCO") && b && !b.disabled && document.querySelectorAll("#smilesPreview svg").length === 1);
            }""", timeout=15000)
            validation_text = (page.locator("#smilesValidation").inner_text() or "").strip()
            preview_svgs = page.locator("#smilesPreview svg").count()
            page.locator("#smilesApply").click()
            page.wait_for_function("""() => { const s = window.__chemex.getState(); return !!(s.dirty && s.structureDirty && String(s.structureSmiles || "").endsWith(">>CCO")); }""", timeout=5000)
            page.wait_for_timeout(300)
            applied = state()
            dialog_after_apply = page.evaluate("""() => !!document.querySelector("#structureDialog").open""")
            assert applied["dirty"] and applied["structureDirty"] and applied["structureSmiles"].endswith(">>CCO") and not dialog_after_apply
            menu_save_2 = save_via_menu(3)
            d3 = get_json(base, "/api/reaction?rxn=" + RID)
            step3 = {
                "step": "paste_and_save_structure", "tools_before_hover": tools_before, "tools_after_hover": tools_after, "validation_text": validation_text, "preview_svgs": preview_svgs,
                "applied_structure_smiles": applied["structureSmiles"], "menu": menu_save_2,
                "revision": d3["revision"], "review_status": d3["review_status"], "structure_smiles": d3["payload"]["structure"]["reaction_smiles"],
                "structure_status": d3["payload"]["structure"]["structure_status"], "last_review": d3["last_review"], "flags": d3.get("flags"),
            }
            report["steps"].append(step3)
            check("structure.hover_only_tools_paste_validate_preview", bool(float(tools_after["toolOpacity"]) > 0.9 and "合法" in validation_text and preview_svgs == 1 and applied["structureSmiles"].endswith(">>CCO")), {"tools_before": tools_before, "tools_after": tools_after, "validation_text": validation_text, "preview_svgs": preview_svgs})
            check("structure.menu_save_writes_rev3_structure", bool(d3["revision"] == 3 and d3["review_status"] == "draft" and d3["payload"]["structure"]["reaction_smiles"].endswith(">>CCO") and d3["payload"]["structure"]["structure_status"] == "valid" and d3["last_review"]["decision"] == "draft_edit" and "CALCULATION_INPUT_INVALIDATED" in (d3.get("flags") or [])), {"revision": d3["revision"], "structure_smiles": d3["payload"]["structure"]["reaction_smiles"], "structure_status": d3["payload"]["structure"]["structure_status"], "last_review": d3["last_review"], "flags": d3.get("flags")})

            # ---------------------------------------------------------- 3. two-step confirm, Ctrl+Enter, auto-advance
            filtered_now = state()["filteredIds"]
            assert filtered_now == filtered, "filtered list changed before confirm (isolated server data not fresh?)"
            blur(); page.wait_for_timeout(150)
            # 3a. A opens the dialog as an alternate trigger and must not bypass the checkbox.
            page.keyboard.press("a")
            page.wait_for_function("""() => document.querySelector("#confirmDialog").open""", timeout=5000)
            page.wait_for_timeout(280)
            a_open = page.evaluate("""() => ({open: document.querySelector("#confirmDialog").open, checkChecked: document.querySelector("#confirmCheck").checked, goDisabled: document.querySelector("#confirmGo").disabled, line: (document.querySelector("#confirmReactionLine").innerText || "").trim()})""")
            d_a = get_json(base, "/api/reaction?rxn=" + RID)
            check("confirm.a_opens_dialog_without_write_or_autocheck", bool(a_open["open"] and not a_open["checkChecked"] and a_open["goDisabled"] and d_a["revision"] == 3 and d_a["review_status"] == "draft"), a_open)
            page.keyboard.press("a"); page.wait_for_timeout(240)
            a_again = page.evaluate("""() => ({open: document.querySelector("#confirmDialog").open})""")
            d_a2 = get_json(base, "/api/reaction?rxn=" + RID)
            check("confirm.a_inside_open_dialog_does_not_bypass_checkbox", bool(a_again["open"] and d_a2["revision"] == 3 and d_a2["review_status"] == "draft"), {"dialogOpen": a_again["open"], "dbRevision": d_a2["revision"], "dbStatus": d_a2["review_status"]})
            page.keyboard.press("Escape")
            page.wait_for_function("""() => !document.querySelector("#confirmDialog").open""", timeout=5000)
            page.wait_for_timeout(250)
            blur()

            # 3b. Ctrl+Enter opens the same two-step dialog; screenshot evidence.
            page.keyboard.press("Control+Enter")
            page.wait_for_function("""() => document.querySelector("#confirmDialog").open""", timeout=5000)
            page.wait_for_timeout(320)
            ctrl_open = page.evaluate("""() => ({open: document.querySelector("#confirmDialog").open, checkChecked: document.querySelector("#confirmCheck").checked, goDisabled: document.querySelector("#confirmGo").disabled, line: (document.querySelector("#confirmReactionLine").innerText || "").trim()})""")
            d_ctrl = get_json(base, "/api/reaction?rxn=" + RID)
            page.screenshot(path=str(shots / "workbench_v3_confirm_dialog.png"))
            check("confirm.ctrl_enter_opens_dialog_without_write", bool(ctrl_open["open"] and not ctrl_open["checkChecked"] and ctrl_open["goDisabled"] and d_ctrl["revision"] == 3 and d_ctrl["review_status"] == "draft"), ctrl_open)
            # Pressing A while the modal is open must not bypass the checkbox.
            page.keyboard.press("a"); page.wait_for_timeout(240)
            ctrl_after_a = page.evaluate("""() => ({open: document.querySelector("#confirmDialog").open})""")
            d_after_a = get_json(base, "/api/reaction?rxn=" + RID)
            check("confirm.a_inside_ctrl_enter_dialog_does_not_bypass_checkbox", bool(ctrl_after_a["open"] and d_after_a["revision"] == 3 and d_after_a["review_status"] == "draft"), {"dialogOpen": ctrl_after_a["open"], "dbRevision": d_after_a["revision"], "dbStatus": d_after_a["review_status"]})
            report["steps"].append({"step": "confirm_open", "a_dialog": a_open, "ctrl_enter_dialog": ctrl_open, "db_revision": d_ctrl["revision"], "db_status": d_ctrl["review_status"], "a_in_dialog_did_not_confirm": True, "screenshot": "workbench_v3_confirm_dialog.png"})
            page.locator("#confirmCheck").check()
            page.wait_for_function("""() => !document.querySelector("#confirmGo").disabled""", timeout=3000)
            page.locator("#confirmGo").click()
            # Confirm success in the All filter must auto-advance to the next filtered reaction.
            page.wait_for_function("""(args) => {
              const s = window.__chemex.getState();
              return !!(s && !s.loading && !s.writing && s.currentId === args.next && s.pane && s.pane.reactionId === args.next);
            }""", arg={"next": next_933}, timeout=30000)
            page.wait_for_timeout(900)
            st_adv = state()
            adv_progress = (page.locator("#progressText").inner_text() or "").strip()
            adv_url = page.url
            page.screenshot(path=str(shots / "workbench_v3_isolated_auto_advanced.png"))
            auto_advance = {
                "confirmedId": RID, "expectedNextId": next_933, "actualCurrentId": st_adv["currentId"], "paneReactionId": st_adv["pane"]["reactionId"] if st_adv.get("pane") else None,
                "currentRevision": st_adv["revision"], "currentReviewStatus": st_adv["reviewStatus"], "currentStateLabel": st_adv["stateLabel"],
                "progressText": adv_progress, "expectedProgressText": f"{idx_933 + 2} / {len(filtered)}", "url": adv_url,
            }
            report["steps"].append({"step": "confirm_auto_advance", **auto_advance})
            check("confirm.auto_advances_to_next_filtered_reaction", bool(st_adv["currentId"] == next_933 and st_adv["currentId"] != RID and auto_advance["paneReactionId"] == next_933 and adv_progress == auto_advance["expectedProgressText"] and ("rxn=" + next_933) in adv_url), auto_advance)

            d4 = get_json(base, "/api/reaction?rxn=" + RID)
            card = vault_dir / "30_Reactions" / (RID + ".md")
            card_text = card.read_text(encoding="utf-8") if card.is_file() else ""
            confirmed_step = {
                "step": "confirmed", "revision": d4["revision"], "review_status": d4["review_status"], "state_kind": d4["state_kind"], "state_label": d4["state_label"],
                "last_review": d4["last_review"], "review_count": d4.get("review_count"), "machine_yield_raw": d4["machine_payload"].get("yield_raw"), "human_yield_raw": d4["payload"].get("yield_raw"),
                "structure_smiles": d4["payload"]["structure"].get("reaction_smiles"), "card": str(card), "card_exists": card.is_file(), "card_has_human_confirmed": 'review_status: "human_confirmed"' in card_text, "card_has_base_revision_4": "base_revision: 4" in card_text,
            }
            report["steps"].append(confirmed_step)
            check("confirm.db_rev4_human_confirmed_with_human_payload", bool(d4["revision"] == 4 and d4["review_status"] == "human_confirmed" and d4["state_kind"] == "human_confirmed" and d4["state_label"] == "已人工确认" and d4["last_review"]["decision"] == "confirm" and d4["last_review"]["source"] == "loopback-editor" and d4["last_review"]["base_revision"] == 3 and d4.get("review_count") == 4 and d4["machine_payload"].get("yield_raw") == "82%" and d4["payload"].get("yield_raw") == "84%" and d4["payload"]["structure"]["reaction_smiles"].endswith(">>CCO")), confirmed_step)
            check("confirm.vault_card_written_human_confirmed_base_revision_4", bool(confirmed_step["card_exists"] and confirmed_step["card_has_human_confirmed"] and confirmed_step["card_has_base_revision_4"]), {"card": str(card), "exists": confirmed_step["card_exists"], "human_confirmed": confirmed_step["card_has_human_confirmed"], "base_revision_4": confirmed_step["card_has_base_revision_4"]})

            # Return to the confirmed reaction for a screenshot of the confirmed state (auto-advance already recorded above).
            page.evaluate("async (rid) => { await window.__chemex.selectReaction(rid); }", RID)
            page.wait_for_function("""() => { const s = window.__chemex.getState(); return !!(s && s.currentId === "RXN-933201" && !s.loading && s.revision === 4 && s.reviewStatus === "human_confirmed"); }""", timeout=30000)
            page.wait_for_timeout(700)
            st_conf = state()
            page.screenshot(path=str(shots / "workbench_v3_isolated_confirmed.png"))
            report["steps"].append({"step": "confirmed_reselected", "state": {k: st_conf[k] for k in ("currentId", "revision", "reviewStatus", "stateKind", "stateLabel", "dirty", "progress")}})
            check("confirm.reselect_shows_human_confirmed", bool(st_conf["currentId"] == RID and st_conf["revision"] == 4 and st_conf["reviewStatus"] == "human_confirmed" and st_conf["stateLabel"] == "已人工确认"), {k: st_conf[k] for k in ("currentId", "revision", "reviewStatus", "stateLabel")})

            # ---------------------------------------------------------- 4. shortcut probe on RXN-255982
            page.evaluate("async (rid) => { await window.__chemex.selectReaction(rid); }", SHORTCUT_RID)
            wait_current(SHORTCUT_RID)
            page.wait_for_timeout(500)
            st_255 = state()
            before_skip2 = get_json(base, "/api/reaction?rxn=" + SHORTCUT_RID)
            assert st_255["currentId"] == SHORTCUT_RID and st_255["revision"] == 0 and not st_255["dirty"]
            assert before_skip2["revision"] == 0 and before_skip2["review_status"] == "draft"

            # 4a. S on a clean reaction skips to the next filtered reaction with no write.
            reviews_before_skip = db_counts(db)["reviews"]
            blur(); page.wait_for_timeout(120)
            assert not state()["dirty"]
            page.keyboard.press("s")
            wait_current(next_255)
            page.wait_for_timeout(600)
            st_skipped = state()
            skip_progress = (page.locator("#progressText").inner_text() or "").strip()
            d_skipped = get_json(base, "/api/reaction?rxn=" + SHORTCUT_RID)
            reviews_after_skip = db_counts(db)["reviews"]
            skip_clean = {
                "step": "s_clean_skip", "from": SHORTCUT_RID, "to": st_skipped["currentId"], "expectedNext": next_255, "progressText": skip_progress, "expectedProgressText": f"{idx_255 + 2} / {len(filtered)}",
                "skipped_reaction_revision": d_skipped["revision"], "skipped_reaction_status": d_skipped["review_status"], "skipped_review_count": d_skipped.get("review_count"),
                "reviews_before": reviews_before_skip, "reviews_after": reviews_after_skip,
            }
            report["steps"].append(skip_clean)
            check("shortcut.s_clean_skips_to_next_without_write", bool(st_skipped["currentId"] == next_255 and st_skipped["currentId"] != SHORTCUT_RID and skip_progress == skip_clean["expectedProgressText"] and d_skipped["revision"] == before_skip2["revision"] and d_skipped["review_status"] == "draft" and d_skipped.get("review_count") == before_skip2.get("review_count") and reviews_after_skip == reviews_before_skip), skip_clean)

            # Back to RXN-255982 for dirty-skip / Ctrl+S / F / E probes.
            page.evaluate("async (rid) => { await window.__chemex.selectReaction(rid); }", SHORTCUT_RID)
            wait_current(SHORTCUT_RID)
            page.wait_for_timeout(600)
            assert state()["currentId"] == SHORTCUT_RID and state()["revision"] == 0

            # 4b. Edit notes -> dirty. Plain S must prompt (#leaveDialog), not save, not leave.
            page.locator("#notesInput").fill("快捷 S 草稿：隔离测试")
            page.wait_for_timeout(280)
            assert state()["dirty"], "notes edit did not make reaction dirty"
            blur(); page.wait_for_timeout(120)
            page.keyboard.press("s")
            page.wait_for_function("""() => { const d = document.querySelector("#leaveDialog"); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(280)
            leave_dialog = page.evaluate("""() => { const d = document.querySelector("#leaveDialog"); return {open: !!(d && d.open), title: (document.querySelector("#leaveDialogTitle").innerText || "").trim(), activeDialogs: [...document.querySelectorAll("dialog[open]")].map(x => x.id)}; }""")
            st_dirty_prompt = state()
            d_prompt = get_json(base, "/api/reaction?rxn=" + SHORTCUT_RID)
            prompt_step = {"step": "s_dirty_prompt", **leave_dialog, "currentId": st_dirty_prompt["currentId"], "dirty": st_dirty_prompt["dirty"], "db_revision": d_prompt["revision"], "db_status": d_prompt["review_status"]}
            report["steps"].append(prompt_step)
            check("shortcut.s_dirty_prompts_leave_dialog_no_write", bool(leave_dialog["open"] and leave_dialog["title"] == "离开当前反应？" and st_dirty_prompt["currentId"] == SHORTCUT_RID and st_dirty_prompt["dirty"] and d_prompt["revision"] == 0 and d_prompt["review_status"] == "draft"), prompt_step)
            page.locator("#leaveStay").click()
            page.wait_for_function("""() => !document.querySelector("#leaveDialog").open""", timeout=5000)
            page.wait_for_timeout(320)
            st_stay = state(); d_stay = get_json(base, "/api/reaction?rxn=" + SHORTCUT_RID)
            stay_step = {"step": "s_dirty_stay", "currentId": st_stay["currentId"], "dirty": st_stay["dirty"], "db_revision": d_stay["revision"], "db_status": d_stay["review_status"], "notes_value": page.locator("#notesInput").input_value()}
            report["steps"].append(stay_step)
            check("shortcut.s_dirty_stay_keeps_reaction_dirty_and_unwritten", bool(st_stay["currentId"] == SHORTCUT_RID and st_stay["dirty"] and d_stay["revision"] == 0 and d_stay["review_status"] == "draft" and "快捷 S 草稿" in stay_step["notes_value"]), stay_step)

            # 4c. Ctrl+S saves the pending draft (rev 0 -> rev 1), without leaving the reaction.
            blur(); page.wait_for_timeout(120)
            page.keyboard.press("Control+s")
            page.wait_for_function("""() => { const s = window.__chemex.getState(); return s.revision === 1 && !s.writing && !s.loading; }""", timeout=25000)
            page.wait_for_timeout(550)
            st_ctrl_s = state(); dk1 = get_json(base, "/api/reaction?rxn=" + SHORTCUT_RID)
            ctrl_s_step = {
                "step": "ctrl_s_save", "reaction": SHORTCUT_RID, "revision": dk1["revision"], "review_status": dk1["review_status"], "state_kind": dk1["state_kind"], "state_label": dk1["state_label"],
                "last_review": dk1["last_review"], "review_count": dk1.get("review_count"), "notes": dk1["payload"].get("notes"), "dirty_after": st_ctrl_s["dirty"], "currentId": st_ctrl_s["currentId"],
            }
            report["steps"].append(ctrl_s_step)
            check("shortcut.ctrl_s_saves_draft_rev1", bool(dk1["revision"] == 1 and dk1["review_status"] == "draft" and dk1["last_review"]["decision"] == "draft_edit" and dk1["last_review"]["source"] == "loopback-editor" and "快捷 S 草稿" in (dk1["payload"].get("notes") or "") and dk1.get("review_count") == 1 and st_ctrl_s["dirty"] is False and st_ctrl_s["currentId"] == SHORTCUT_RID), ctrl_s_step)

            # 4d. F marks needs_fix (rev 1 -> rev 2); all-filter keeps the current reaction selected.
            blur(); page.wait_for_timeout(120)
            page.keyboard.press("f")
            page.wait_for_function("""() => { const s = window.__chemex.getState(); return s.revision === 2 && s.reviewStatus === "needs_fix" && !s.writing && !s.loading; }""", timeout=25000)
            page.wait_for_timeout(550)
            st_f = state(); dk2 = get_json(base, "/api/reaction?rxn=" + SHORTCUT_RID)
            f_step = {
                "step": "f_needs_fix", "reaction": SHORTCUT_RID, "revision": dk2["revision"], "review_status": dk2["review_status"], "state_kind": dk2["state_kind"], "state_label": dk2["state_label"],
                "last_review": dk2["last_review"], "review_count": dk2.get("review_count"), "ui_currentId": st_f["currentId"], "ui_reviewStatus": st_f["reviewStatus"], "ui_stateLabel": st_f["stateLabel"], "ui_status_pill": (page.locator("#statusPill").inner_text() or "").strip(),
            }
            report["steps"].append(f_step)
            check("shortcut.f_marks_needs_fix_rev2", bool(dk2["revision"] == 2 and dk2["review_status"] == "needs_fix" and dk2["last_review"]["decision"] == "needs_fix" and dk2["last_review"]["source"] == "loopback-editor" and dk2.get("review_count") == 2 and st_f["currentId"] == SHORTCUT_RID and st_f["reviewStatus"] == "needs_fix" and st_f["stateLabel"] == "需修正"), f_step)

            # 4e. E opens structure edit on the paste tab; no write; Esc closes.
            blur(); page.wait_for_timeout(120)
            page.keyboard.press("e")
            page.wait_for_function("""() => { const d = document.querySelector("#structureDialog"); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(250)
            e_dialog = page.evaluate("""() => { const d = document.querySelector("#structureDialog"); return {open: !!(d && d.open), pasteSelected: document.querySelector("#tabPaste").getAttribute("aria-selected"), pasteVisible: !document.querySelector("#structurePastePane").hidden, ketcherHidden: document.querySelector("#structureKetcherPane").hidden}; }""")
            d_after_e = get_json(base, "/api/reaction?rxn=" + SHORTCUT_RID)
            report["steps"].append({"step": "e_structure_dialog", "dialog": e_dialog, "db_revision": d_after_e["revision"], "db_status": d_after_e["review_status"]})
            check("shortcut.e_opens_structure_edit_no_write", bool(e_dialog["open"] and e_dialog["pasteSelected"] == "true" and e_dialog["pasteVisible"] and e_dialog["ketcherHidden"] and d_after_e["revision"] == 2 and d_after_e["review_status"] == "needs_fix"), {"dialog": e_dialog, "db_revision": d_after_e["revision"], "db_status": d_after_e["review_status"]})
            page.keyboard.press("Escape")
            page.wait_for_function("""() => !document.querySelector("#structureDialog").open""", timeout=5000)
            page.wait_for_timeout(250)

            # 4f. Typing letters (including a and s) in a focused textarea must not trigger shortcuts.
            page.locator("#notesInput").focus()
            page.keyboard.type("as")
            page.wait_for_timeout(350)
            typing = page.evaluate("""() => ({confirmOpen: document.querySelector("#confirmDialog").open, openDialogs: [...document.querySelectorAll("dialog[open]")].map(d => d.id), notes: document.querySelector("#notesInput").value})""")
            st_typing = state()
            report["steps"].append({"step": "shortcut_masking_in_textarea", "typing": typing, "currentId": st_typing["currentId"], "dirty": st_typing["dirty"]})
            check("shortcut.typing_a_and_s_in_textarea_is_masked", bool(not typing["confirmOpen"] and typing["openDialogs"] == [] and st_typing["currentId"] == SHORTCUT_RID and typing["notes"].endswith("as")), {"typing": typing, "currentId": st_typing["currentId"]})

            # 4g. Menu -> #resetDraftBtn: discard the unsaved "as" edits locally, no server write.
            assert state()["dirty"], "expected dirty state after typing in notes"
            page.locator("#moreBtn").click()
            page.wait_for_function("""() => { const d = document.querySelector("#moreDialog"); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(260)
            reset_item = page.evaluate("""() => { const b = document.querySelector("#resetDraftBtn"); if (!b) return null; const r = b.getBoundingClientRect(); const s = getComputedStyle(b); return {disabled: !!b.disabled, visible: r.width > 0 && r.height > 0 && s.display !== "none" && s.visibility !== "hidden"}; }""")
            page.locator("#resetDraftBtn").click()
            page.wait_for_function("""() => { const d = document.querySelector("#resetDialog"); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(280)
            reset_dialog = page.evaluate("""() => { const d = document.querySelector("#resetDialog"); const t = d.querySelector("#resetDialogTitle"); return {open: !!(d && d.open), title: t ? (t.innerText || "").trim() : null, activeDialogs: [...document.querySelectorAll("dialog[open]")].map(x => x.id)}; }""")
            page.screenshot(path=str(shots / "workbench_v3_isolated_reset_dialog.png"))
            page.locator("#resetGo").click()
            page.wait_for_function("""() => { const d = document.querySelector("#resetDialog"); return !!(d && !d.open); }""", timeout=5000)
            page.wait_for_timeout(480)
            st_reset = state()
            d_after_reset = get_json(base, "/api/reaction?rxn=" + SHORTCUT_RID)
            notes_after_reset = page.locator("#notesInput").input_value()
            reset_step = {
                "step": "menu_reset_discard_local", "item": reset_item, "dialog": reset_dialog,
                "dirty_after": st_reset["dirty"], "currentId": st_reset["currentId"], "notes_after": notes_after_reset,
                "saved_notes": d_after_reset["payload"].get("notes"), "db_revision": d_after_reset["revision"], "db_status": d_after_reset["review_status"], "db_review_count": d_after_reset.get("review_count"),
            }
            report["steps"].append(reset_step)
            check("menu.reset_discards_unsaved_local_edits_without_write", bool(reset_item and not reset_item["disabled"] and reset_item["visible"] and reset_dialog["open"] and reset_dialog["title"] == "丢弃未保存的修改？" and st_reset["dirty"] is False and st_reset["currentId"] == SHORTCUT_RID and notes_after_reset == d_after_reset["payload"].get("notes") and not str(notes_after_reset).endswith("as") and d_after_reset["revision"] == 2 and d_after_reset["review_status"] == "needs_fix" and d_after_reset.get("review_count") == 2), reset_step)

            # 4h. Menu -> #rawJsonBtn: read-only diagnostic snapshot; no write.
            page.locator("#moreBtn").click()
            page.wait_for_function("""() => { const d = document.querySelector("#moreDialog"); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(220)
            page.locator("#rawJsonBtn").click()
            page.wait_for_function("""() => { const d = document.querySelector("#rawDialog"); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(320)
            raw = page.evaluate(r"""() => {
              const d = document.querySelector("#rawDialog"); const pre = d.querySelector("#rawJsonPre"); let parsed = null;
              try { parsed = JSON.parse(pre.textContent); } catch (e) { parsed = null; }
              return {open: !!(d && d.open), title: (d.querySelector("#rawDialogTitle") || {}).innerText || "", textLength: pre ? pre.textContent.length : 0, parsed: parsed ? {reaction_id: parsed.reaction_id, revision: parsed.revision, review_status: parsed.review_status, state_kind: parsed.state_kind, has_payload: !!(parsed.payload && parsed.payload.yield_raw), has_machine_payload: !!parsed.machine_payload, last_review_decision: parsed.last_review ? parsed.last_review.decision : null} : null};
            }""")
            page.screenshot(path=str(shots / "workbench_v3_isolated_raw_json.png"))
            page.keyboard.press("Escape")
            page.wait_for_function("""() => { const d = document.querySelector("#rawDialog"); return !!(d && !d.open); }""", timeout=5000)
            page.wait_for_timeout(300)
            d_after_raw = get_json(base, "/api/reaction?rxn=" + SHORTCUT_RID)
            raw_step = {"step": "menu_raw_json_readonly", "dialog": raw, "db_revision": d_after_raw["revision"], "db_status": d_after_raw["review_status"], "db_review_count": d_after_raw.get("review_count")}
            report["steps"].append(raw_step)
            check("menu.raw_json_opens_readonly_snapshot_without_write", bool(raw["open"] and raw["parsed"] and raw["parsed"]["reaction_id"] == SHORTCUT_RID and raw["parsed"]["revision"] == 2 and raw["parsed"]["review_status"] == "needs_fix" and raw["parsed"]["has_payload"] and raw["parsed"]["has_machine_payload"] and raw["parsed"]["last_review_decision"] == "needs_fix" and raw["textLength"] > 200 and d_after_raw["revision"] == 2 and d_after_raw["review_status"] == "needs_fix" and d_after_raw.get("review_count") == 2), raw_step)

            # 4i. Menu -> #reextractBtn -> #reextractDialog -> #reextractGo: writes needs_review + request JSON (rev 3).
            page.locator("#moreBtn").click()
            page.wait_for_function("""() => { const d = document.querySelector("#moreDialog"); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(220)
            page.locator("#reextractBtn").click()
            page.wait_for_function("""() => { const d = document.querySelector("#reextractDialog"); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(300)
            reextract_dialog = page.evaluate("""() => { const d = document.querySelector("#reextractDialog"); const go = d.querySelector("#reextractGo"); const p = d.querySelector(".cx-confirm-warning p"); return {open: !!(d && d.open), title: (d.querySelector("#reextractDialogTitle") || {}).innerText || "", intro: p ? (p.innerText || "").trim() : "", goDisabled: go ? !!go.disabled : null}; }""")
            page.screenshot(path=str(shots / "workbench_v3_isolated_reextract_dialog.png"))
            page.locator("#reextractGo").click()
            page.wait_for_function("""() => { const s = window.__chemex.getState(); return s.revision === 3 && s.reviewStatus === "needs_review" && !s.writing && !s.loading; }""", timeout=25000)
            page.wait_for_timeout(700)
            st_reext = state(); dk3 = get_json(base, "/api/reaction?rxn=" + SHORTCUT_RID)
            pill_reext = (page.locator("#statusPill").inner_text() or "").strip()
            reextract_file = data_dir / "reextract_requests" / (SHORTCUT_RID + "-rev3.json")
            reextract_file_data = json.loads(reextract_file.read_text(encoding="utf-8")) if reextract_file.is_file() else None
            card_255 = vault_dir / "30_Reactions" / (SHORTCUT_RID + ".md")
            card_255_text = card_255.read_text(encoding="utf-8") if card_255.is_file() else ""
            reextract_step = {
                "step": "menu_reextract_request", "dialog": reextract_dialog, "revision": dk3["revision"], "review_status": dk3["review_status"], "state_kind": dk3["state_kind"], "state_label": dk3["state_label"], "last_review": dk3["last_review"], "review_count": dk3.get("review_count"),
                "request_file": str(reextract_file), "request_file_exists": reextract_file.is_file(), "request_file_data": reextract_file_data,
                "card_exists": card_255.is_file(), "card_has_needs_review": 'review_status: "needs_review"' in card_255_text, "card_has_base_revision_3": "base_revision: 3" in card_255_text,
                "ui_currentId": st_reext["currentId"], "ui_reviewStatus": st_reext["reviewStatus"], "ui_stateLabel": st_reext["stateLabel"], "ui_status_pill": pill_reext, "ui_progress": st_reext["progress"],
            }
            report["steps"].append(reextract_step)
            check("menu.reextract_writes_request_and_needs_review_rev3", bool(reextract_dialog["open"] and reextract_dialog["goDisabled"] is False and dk3["revision"] == 3 and dk3["review_status"] == "needs_review" and dk3["state_kind"] == "needs_review" and dk3["state_label"] == "待复核" and dk3["last_review"]["decision"] == "reextract" and dk3["last_review"]["source"] == "loopback-editor" and dk3["last_review"]["base_revision"] == 2 and dk3.get("review_count") == 3 and reextract_step["request_file_exists"] and reextract_file_data and reextract_file_data.get("reaction_id") == SHORTCUT_RID and reextract_file_data.get("decision") == "reextract" and reextract_step["card_has_needs_review"] and reextract_step["card_has_base_revision_3"] and st_reext["currentId"] == SHORTCUT_RID and st_reext["reviewStatus"] == "needs_review" and st_reext["stateLabel"] == "待复核" and pill_reext == "待复核"), reextract_step)

            # 4j. R (reject shortcut): dialog opens; empty reason is refused without write; valid reason writes rejected rev 4.
            blur(); page.wait_for_timeout(140)
            page.keyboard.press("r")
            page.wait_for_function("""() => { const d = document.querySelector("#rejectDialog"); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(300)
            reject_open = page.evaluate("""() => { const d = document.querySelector("#rejectDialog"); const t = d.querySelector("#rejectReason"); return {open: !!(d && d.open), title: (d.querySelector("#rejectDialogTitle") || {}).innerText || "", reasonPrefill: t ? t.value : null, activeDialogs: [...document.querySelectorAll("dialog[open]")].map(x => x.id)}; }""")
            page.screenshot(path=str(shots / "workbench_v3_isolated_reject_dialog.png"))
            page.locator("#rejectReason").fill("")
            page.locator("#rejectGo").click()
            page.wait_for_timeout(380)
            reject_empty = page.evaluate("""() => { const d = document.querySelector("#rejectDialog"); const e = d.querySelector("#rejectError"); return {open: !!d.open, errorHidden: e ? !!e.hidden : null, errorText: e ? (e.innerText || "").trim() : null}; }""")
            d_reject_empty = get_json(base, "/api/reaction?rxn=" + SHORTCUT_RID)
            reject_reason = "E2E 排除：隔离链验收，不作为产品条目。"
            page.locator("#rejectReason").fill(reject_reason)
            page.locator("#rejectGo").click()
            page.wait_for_function("""() => { const s = window.__chemex.getState(); return s.revision === 4 && s.reviewStatus === "rejected" && !s.writing && !s.loading; }""", timeout=25000)
            page.wait_for_timeout(750)
            st_rej = state(); dk4 = get_json(base, "/api/reaction?rxn=" + SHORTCUT_RID)
            pill_rej = (page.locator("#statusPill").inner_text() or "").strip()
            card_255b = vault_dir / "30_Reactions" / (SHORTCUT_RID + ".md")
            card_255b_text = card_255b.read_text(encoding="utf-8") if card_255b.is_file() else ""
            reject_step = {
                "step": "shortcut_r_reject", "dialog": reject_open, "empty_reason": reject_empty,
                "db_revision_after_empty": d_reject_empty["revision"], "db_status_after_empty": d_reject_empty["review_status"], "db_review_count_after_empty": d_reject_empty.get("review_count"),
                "reason": reject_reason, "revision": dk4["revision"], "review_status": dk4["review_status"], "state_kind": dk4["state_kind"], "state_label": dk4["state_label"], "last_review": dk4["last_review"], "review_count": dk4.get("review_count"),
                "payload_notes": dk4["payload"].get("notes"), "ui_currentId": st_rej["currentId"], "ui_reviewStatus": st_rej["reviewStatus"], "ui_stateLabel": st_rej["stateLabel"], "ui_status_pill": pill_rej, "ui_progress": st_rej["progress"], "ui_notes": page.locator("#notesInput").input_value(),
                "card_exists": card_255b.is_file(), "card_has_rejected": 'review_status: "rejected"' in card_255b_text, "card_has_base_revision_4": "base_revision: 4" in card_255b_text,
            }
            report["steps"].append(reject_step)
            check("shortcut.r_reject_requires_reason_then_writes_rev4", bool(reject_open["open"] and reject_open["title"] == "排除并记录原因" and reject_open["activeDialogs"] == ["rejectDialog"] and reject_empty["open"] and reject_empty["errorHidden"] is False and "排除原因必填" in (reject_empty["errorText"] or "") and d_reject_empty["revision"] == 3 and d_reject_empty["review_status"] == "needs_review" and d_reject_empty.get("review_count") == 3 and dk4["revision"] == 4 and dk4["review_status"] == "rejected" and dk4["state_kind"] == "rejected" and dk4["state_label"] == "已排除" and dk4["last_review"]["decision"] == "reject" and dk4["last_review"]["source"] == "loopback-editor" and dk4["last_review"]["base_revision"] == 3 and dk4.get("review_count") == 4 and dk4["payload"].get("notes") == reject_reason and st_rej["currentId"] == SHORTCUT_RID and st_rej["reviewStatus"] == "rejected" and st_rej["stateLabel"] == "已排除" and pill_rej == "已排除" and reject_step["ui_notes"] == reject_reason and reject_step["card_has_rejected"] and reject_step["card_has_base_revision_4"]), reject_step)

            report["final_state"] = {k: state()[k] for k in ("currentId", "revision", "reviewStatus", "stateKind", "stateLabel", "dirty", "progress")}
            browser.close()
    except Exception:
        report["fatal"] = traceback.format_exc()

    report["db_after"] = db_counts(db)
    check("db.reviews_increased_by_exactly_7", report["db_after"]["reviews"] == report["db_before"]["reviews"] + 7, {"before": report["db_before"], "after": report["db_after"]})
    check("db.final_status_distribution", bool(report["db_after"]["reactions"] == 81 and report["db_after"]["statuses"] == {"draft": 79, "human_confirmed": 1, "rejected": 1}), report["db_after"])
    check("browser.no_console_errors", not report["console_errors"], report["console_errors"])
    check("browser.no_failed_requests", not report["failed_requests"], report["failed_requests"])
    check("browser.no_http_errors", not report["http_errors"], report["http_errors"])
    if report["fatal"]:
        check("browser.flow_completed", False, report["fatal"].splitlines()[-4:])
    failed = [c["name"] for c in report["checks"] if not c["ok"]]
    report["failed_checks"] = failed
    report["chain_ok"] = (report["fatal"] is None and not failed)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": report["chain_ok"], "out": str(out), "fatal": bool(report["fatal"]), "failed_checks": failed, "db_before": report["db_before"], "db_after": report["db_after"], "steps": [s["step"] for s in report["steps"]]}, ensure_ascii=False, indent=2))
    if not report["chain_ok"]:
        details = [c for c in report["checks"] if not c["ok"]]
        raise AssertionError("isolated v3 chain failed: " + ", ".join(failed) + ("\n" + report["fatal"] if report["fatal"] else "") + "\n" + json.dumps(details, ensure_ascii=False)[:6000])
    return 0


if __name__ == "__main__":
    sys.exit(main())
