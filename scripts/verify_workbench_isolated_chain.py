"""Writable full-chain verification on an isolated copy of the production DB (Workbench v4).

Safety contract: this script ONLY runs against a throw-away copy under
_scratch/v4_isolated/ on a non-production port (default 8769). It refuses the
production port 8765 and the production data dir, records the production DB
SHA-256 before/after, and verifies the production DB never changes.

v4 chain exercised through the real UI:
  load -> 2-row Bento + 3 role-grouped condition rows -> trace/role popovers
  -> scalar Esc revert / Tab traversal / Enter local commit -> r.t. preset,
  time 12 preset then typed 2, scale 0.1 -> 0.25 -> yield raw 84%
  -> reagent inline edit to 12 mol%, cancel, add Na2SO4, add+delete K2CO3
  -> notes dialog via more -> notes menu, close without saving, menu #btnSave
  -> rev2 human draft (conditions.scale_mmol + payload.scale_mmol + reagents
     + temperature/time + notes all verified from GET and DB review row)
  -> structure CCO paste -> menu save rev3 -> notesSaveBtn immediate draft
  rev4 -> two-step confirm (A / Ctrl+Enter -> checkbox -> #confirmGo) -> rev5
  + auto-advance -> shortcut reaction RXN-255982: S clean/dirty skip, Ctrl+S,
  F, E, textarea shortcut masking, menu reset, raw JSON, reextract, R reject
  -> server-side stale-revision 409 probe (no overwrite).
"""
from __future__ import annotations
import argparse, hashlib, json, sqlite3, sys, time, traceback, urllib.error, urllib.request
from pathlib import Path
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
RID = "RXN-933201"
SHORTCUT_RID = "RXN-255982"
ROOT = Path(__file__).resolve().parents[2]
ISO_ROOT = (ROOT / "_scratch" / "v4_isolated").resolve()
PROD_DATA = (ROOT / "02_reactions").resolve()
PROD_DB = (PROD_DATA / "chemex.sqlite3").resolve()
NOTE_TEXT = "E2E 人工草稿：核对 SI p.3 与主文条件后修订；温度 r.t. 沿用原文语义，未换算为数字。"
NOTE_TEXT_2 = NOTE_TEXT + "\n补记：已核对条件行与新增 Na2SO4 条目。"
SKIP_NOTE = "快捷 S 草稿：隔离测试"
REJECT_REASON = "E2E 排除：隔离链验收，不作为产品条目。"
EXPECTED_REAGENTS = [
    "Fe(OTf)2 (12 mol%)",
    "(R,R)-DBFOX-Ph (11 mol%)",
    "activated 4 Å MS (25 mg)",
    "nitrone 2 (1.2 equiv)",
    "Na2SO4 (50 mg)",
]


def get_json(base, path):
    with urllib.request.urlopen(base + path, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def prod_state() -> dict:
    wal = PROD_DB.with_name(PROD_DB.name + "-wal")
    return {
        "sha256": sha256_file(PROD_DB),
        "size": PROD_DB.stat().st_size,
        "mtime_ns": PROD_DB.stat().st_mtime_ns,
        "wal_exists": wal.exists(),
        "wal_size": wal.stat().st_size if wal.exists() else None,
    }


def db_counts(db: Path):
    conn = sqlite3.connect("file:" + db.as_posix() + "?mode=ro", uri=True)
    try:
        statuses = {r[0]: r[1] for r in conn.execute("SELECT review_status, COUNT(*) FROM reactions GROUP BY review_status")}
        reviews = conn.execute("SELECT COUNT(*) FROM reviews").fetchone()[0]
        reactions = conn.execute("SELECT COUNT(*) FROM reactions").fetchone()[0]
        decisions = {r[0]: r[1] for r in conn.execute("SELECT decision, COUNT(*) FROM reviews GROUP BY decision")}
        max_review_rowid = conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM reviews").fetchone()[0]
        return {"reviews": reviews, "reactions": reactions, "statuses": statuses,
                "decisions": decisions, "max_review_rowid": max_review_rowid}
    finally:
        conn.close()


def compressed(text: str) -> str:
    return "".join(str(text or "").split())


JS_METRICS = r"""
() => {
  const grid = document.querySelector('#metricsGrid');
  if (!grid) return {found: false};
  const box = (el) => { if (!el) return null; const r = el.getBoundingClientRect(); return {top: Math.round(r.top), bottom: Math.round(r.bottom), left: Math.round(r.left), right: Math.round(r.right), width: Math.round(r.width), height: Math.round(r.height)}; };
  const cards = Array.from(grid.children).filter((el) => el.classList && el.classList.contains('cx-metric'));
  return {
    found: true, childCount: grid.children.length, cardCount: cards.length,
    yieldCard: box(grid.querySelector('.cx-metric-yield')),
    selectivityCard: box(grid.querySelector('.cx-metric-selectivity')),
    tempCard: box(grid.querySelector('.cx-metric[data-field="temperature_c"]')),
    timeCard: box(grid.querySelector('.cx-metric[data-field="time_h"]')),
    scaleCard: box(grid.querySelector('.cx-metric[data-field="scale_mmol"]')),
    tempInput: box(grid.querySelector('#temperatureInput')),
    timeInput: box(grid.querySelector('#timeInput')),
    scaleInput: box(grid.querySelector('#scaleInput')),
    inputIds: Array.from(grid.querySelectorAll('input[id]')).map((el) => el.id),
    grid: box(grid)
  };
}
"""

JS_COND = r"""
() => {
  const holder = document.querySelector('#conditionPills');
  if (!holder) return {found: false};
  const clean = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const rows = Array.from(holder.querySelectorAll('.cx-cond-row')).map((row) => ({
    group: row.dataset.condGroup || null,
    label: clean((row.querySelector('.cx-cond-role') || {}).textContent || ''),
    pills: Array.from(row.querySelectorAll('.cx-pill')).map((p) => ({
      kind: p.dataset.pillKind || '', field: p.dataset.pillField || null,
      group: p.dataset.pillGroup || null,
      index: p.dataset.reagentIndex != null ? Number(p.dataset.reagentIndex) : null,
      text: clean(p.innerText), tag: p.tagName, aria: p.getAttribute('aria-label') || ''
    })),
    adds: Array.from(row.querySelectorAll('.cx-cond-add')).map((a) => a.dataset.addGroup || '')
  }));
  return {found: true, rowCount: rows.length, groups: rows.map((r) => r.group), rows,
    addAll: Array.from(holder.querySelectorAll('.cx-cond-add')).map((a) => a.dataset.addGroup || ''),
    pillCount: holder.querySelectorAll('.cx-pill').length,
    hasInline: !!holder.querySelector('#condInlineInput'),
    holderText: clean(holder.innerText)
  };
}
"""

JS_LEGACY = r"""
() => {
  const ids = ['conditionEditor', 'notesToggle', 'flagsBtn', 'solventInput', 'flagsDialog', 'conditionDone', 'btnAddConditionOld'];
  const existing = {};
  for (const id of ids) existing[id] = document.querySelectorAll('#' + id).length;
  return {existing: existing, notesCard: document.querySelectorAll('.cx-notes-card').length,
    hasNotesDialog: !!document.querySelector('#notesDialog')};
}
"""

JS_VALUES = r"""
() => {
  const val = (id) => { const el = document.querySelector(id); return el ? el.value : null; };
  const ihidden = (id) => { const el = document.querySelector(id); return el ? !!el.hidden : null; };
  const di = document.querySelector('#dirtyIndicator');
  return {
    yieldRaw: val('#yieldRawInput'), yieldValue: val('#yieldValueInput'), temp: val('#temperatureInput'),
    time: val('#timeInput'), scale: val('#scaleInput'),
    tempUnitHidden: ihidden('#tempUnit'), timeUnitHidden: ihidden('#timeUnit'), scaleUnitHidden: ihidden('#scaleUnit'),
    dirtyShown: di ? !di.hidden : null, dirtyIndicatorHidden: di ? di.hidden : null,
    reviewBodyHidden: document.querySelector('#reviewBody') ? document.querySelector('#reviewBody').hidden : null,
    active: document.activeElement ? (document.activeElement.id || document.activeElement.tagName) : null
  };
}
"""

JS_TRACE = r"""
() => {
  const p = document.querySelector('#tracePopover');
  const body = document.querySelector('#traceBody');
  return {
    open: !!(p && !p.hidden),
    expanded: document.querySelector('#traceBtn') ? document.querySelector('#traceBtn').getAttribute('aria-expanded') : null,
    flagCodes: Array.from(document.querySelectorAll('#traceFlags .cx-trace-flag-code')).map((e) => e.textContent.trim()),
    flagCount: document.querySelectorAll('#traceFlags .cx-trace-flag').length,
    machineLen: ((document.querySelector('#traceMachineNotes') || {}).textContent || '').trim().length,
    conditionLen: ((document.querySelector('#traceConditionNotes') || {}).textContent || '').trim().length,
    hasEditNotes: !!document.querySelector('#traceEditNotesBtn'),
    bodyTextLen: body ? (body.innerText || '').trim().length : 0,
    activeDialogs: [...document.querySelectorAll('dialog[open]')].map((d) => d.id)
  };
}
"""

JS_ROLE = r"""
() => {
  const p = document.querySelector('#rolePopover');
  const s = document.querySelector('#roleInput');
  return {
    open: !!(p && !p.hidden),
    expanded: document.querySelector('#roleTag') ? document.querySelector('#roleTag').getAttribute('aria-expanded') : null,
    tagText: ((document.querySelector('#roleTag') || {}).innerText || '').trim(),
    value: s ? s.value : null,
    optionCount: s ? s.options.length : 0,
    focus: document.activeElement ? document.activeElement.id : null,
    activeDialogs: [...document.querySelectorAll('dialog[open]')].map((d) => d.id)
  };
}
"""

JS_INLINE = r"""
() => {
  const inp = document.querySelector('#condInlineInput');
  const wrap = document.querySelector('#condInlineEditor');
  if (!inp || !wrap) return {open: false};
  const row = wrap.closest('.cx-cond-row');
  return {open: true, value: inp.value, placeholder: inp.placeholder || '', row: row ? row.dataset.condGroup : null,
    hasSave: !!document.querySelector('#condInlineSave'), hasDelete: !!document.querySelector('#condInlineDelete'),
    hasCancel: !!document.querySelector('#condInlineCancel'), active: document.activeElement === inp,
    saveText: ((document.querySelector('#condInlineSave') || {}).textContent || '').trim(),
    deleteText: ((document.querySelector('#condInlineDelete') || {}).textContent || '').trim(),
    cancelText: ((document.querySelector('#condInlineCancel') || {}).textContent || '').trim()};
}
"""

JS_MENU = r"""
() => {
  const d = document.querySelector('#moreDialog'); const out = {};
  const ids = ['btnSave', 'notesMenuBtn', 'btnNeedsFix', 'btnReject', 'rawJsonBtn', 'reextractBtn', 'resetDraftBtn'];
  for (const id of ids) {
    const el = d ? d.querySelector('#' + id) : null;
    if (!el) { out[id] = null; continue; }
    const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    out[id] = {visible: r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden',
      disabled: !!el.disabled, text: (el.innerText || '').replace(/\s+/g, ' ').trim()};
  }
  return {open: !!(d && d.open), items: out, activeDialogs: [...document.querySelectorAll('dialog[open]')].map((x) => x.id)};
}
"""

JS_NOTES = r"""
() => {
  const d = document.querySelector('#notesDialog'); const ta = document.querySelector('#notesInput');
  return {open: !!(d && d.open), value: ta ? ta.value : null,
    dialogIds: [...document.querySelectorAll('dialog[open]')].map((x) => x.id),
    source: ((document.querySelector('#notesSource') || {}).textContent || '').trim(),
    count: ((document.querySelector('#notesCount') || {}).textContent || '').trim(),
    activeIsNotes: document.activeElement === ta,
    notesSaveDisabled: document.querySelector('#notesSaveBtn') ? document.querySelector('#notesSaveBtn').disabled : null};
}
"""

JS_ACTIVE = r"""
() => {
  const a = document.activeElement;
  if (!a) return null;
  return {tag: a.tagName, id: a.id || '', name: a.name || '',
    value: (a.value === undefined ? null : a.value),
    selection: (typeof a.selectionStart === 'number' ? [a.selectionStart, a.selectionEnd] : null)};
}
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8769")
    ap.add_argument("--data-dir", required=True)
    ap.add_argument("--vault-dir", required=True)
    ap.add_argument("--out", default="chemex/reports/workbench_v4_isolated_chain.json")
    ap.add_argument("--screenshots", default="chemex/reports/evidence")
    ap.add_argument("--chrome", default=CHROME)
    a = ap.parse_args()
    base = a.base.rstrip("/")
    port = urlsplit(base).port
    data_dir = Path(a.data_dir); data_dir = data_dir if data_dir.is_absolute() else ROOT / data_dir
    data_dir = data_dir.resolve()
    vault_dir = Path(a.vault_dir); vault_dir = vault_dir if vault_dir.is_absolute() else ROOT / vault_dir
    vault_dir = vault_dir.resolve()
    out = Path(a.out); out = out if out.is_absolute() else ROOT / out
    shots = Path(a.screenshots); shots = shots if shots.is_absolute() else ROOT / shots
    out.parent.mkdir(parents=True, exist_ok=True); shots.mkdir(parents=True, exist_ok=True)
    db = (data_dir / "chemex.sqlite3").resolve()

    # ------------------------------------------------ hard safety gates (before any write)
    safety_errors = []
    if port is None or port == 8765:
        safety_errors.append("base port must be an explicit non-production port (not 8765)")
    if not str(data_dir).startswith(str(ISO_ROOT) + "\\") and data_dir != ISO_ROOT:
        safety_errors.append(f"data_dir is not under {ISO_ROOT}: {data_dir}")
    if data_dir == PROD_DATA or db == PROD_DB:
        safety_errors.append("refusing the production data dir / database")
    if not db.is_file():
        safety_errors.append(f"isolated DB missing: {db}")
    if safety_errors:
        print(json.dumps({"error": "safety gate failed", "details": safety_errors}, ensure_ascii=False, indent=2))
        return 2

    prod_before = prod_state()
    db_before = db_counts(db)
    report = {
        "schema": "chemex.workbench.v4.isolated_chain/1",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "base": base, "isolated_port": port, "data_dir": str(data_dir), "vault_dir": str(vault_dir),
        "db": str(db), "prod_db": str(PROD_DB),
        "prod_db_sha256_before": prod_before["sha256"], "prod_db_state_before": prod_before,
        "db_before": db_before, "steps": [], "checks": [], "fatal": None,
        "console_errors": [], "console_warnings": [], "failed_requests": [], "http_errors": [],
        "post_requests": [], "screenshots": [], "filtered_order": None,
    }

    def check(name, ok, detail=None):
        report["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
        return bool(ok)

    def brief(s):
        s = s or {}
        return {k: s.get(k) for k in ("currentId", "revision", "reviewStatus", "stateKind", "stateLabel", "dirty", "progress", "structureDirty", "structureStatus")}

    check("safety.base_is_non_production_port", port not in (None, 8765), {"port": port, "base": base})
    check("safety.data_dir_is_isolated_copy", data_dir.is_relative_to(ISO_ROOT) and data_dir != PROD_DATA, str(data_dir))
    check("setup.baseline_db_49_reviews_all_draft", db_before["reviews"] == 49 and set(db_before["statuses"]) == {"draft"} and sum(db_before["statuses"].values()) == db_before["reactions"] and db_before["reactions"] >= 81, db_before)

    before = get_json(base, "/api/reaction?rxn=" + RID)
    before_skip = get_json(base, "/api/reaction?rxn=" + SHORTCUT_RID)
    wb = get_json(base, "/api/workbench")
    filtered = [r["reaction_id"] for r in wb["reactions"]]
    idx_933 = filtered.index(RID)
    idx_255 = filtered.index(SHORTCUT_RID)
    next_933 = filtered[idx_933 + 1]
    next_255 = filtered[idx_255 + 1]
    report["filtered_order"] = {"count": len(filtered), "index_RXN-933201": idx_933, "next_after_RXN-933201": next_933,
                                "index_RXN-255982": idx_255, "next_after_RXN-255982": next_255}
    check("setup.initial_933_rev1_draft_machine_edit",
          before["revision"] == 1 and before["review_status"] == "draft" and before["state_kind"] == "machine_edit",
          {k: before[k] for k in ("revision", "review_status", "state_kind", "state_label", "review_count")})
    check("setup.initial_255_rev0_draft_no_reviews",
          before_skip["revision"] == 0 and before_skip["review_status"] == "draft" and before_skip.get("review_count") == 0,
          {k: before_skip.get(k) for k in ("revision", "review_status", "state_kind", "review_count")})
    baseline_notes = before["payload"].get("notes") or ""
    baseline_machine_notes = before["machine_payload"].get("notes") or ""
    baseline_reagents = list((before["payload"].get("conditions") or {}).get("reagents") or [])
    report["steps"].append({"step": "baseline", "933": {"revision": before["revision"], "review_count": before["review_count"], "flags": before.get("flags"),
        "yield_raw": before["payload"].get("yield_raw"), "temperature_c": before["payload"].get("temperature_c"), "time_h": before["payload"].get("time_h"),
        "scale_mmol": before["payload"].get("scale_mmol"), "conditions": before["payload"].get("conditions"), "reaction_role": before["payload"].get("reaction_role")},
        "255": {"revision": before_skip["revision"], "review_count": before_skip.get("review_count"), "state_label": before_skip.get("state_label")}})

    screenshots = shots
    def shot(name):
        path = screenshots / name
        page.screenshot(path=str(path))
        report["screenshots"].append(str(path.relative_to(ROOT)).replace("\\", "/"))
        return str(path.relative_to(ROOT)).replace("\\", "/")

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

            def active():
                return page.evaluate(JS_ACTIVE) or {}

            def wait_current(rid):
                page.wait_for_function("""(rid) => {
                  const s = window.__chemex.getState();
                  return !!(s && !s.loading && !s.writing && s.currentId === rid && s.pane && s.pane.reactionId === rid);
                }""", arg=rid, timeout=45000)
                page.wait_for_timeout(600)

            def menu_state():
                return page.evaluate(JS_MENU)

            def save_via_menu(expected_rev, timeout=25000, screenshot=None):
                page.locator("#moreBtn").click()
                page.wait_for_function("""() => { const d = document.querySelector('#moreDialog'); return !!(d && d.open); }""", timeout=5000)
                page.wait_for_timeout(220)
                ms = menu_state()
                assert ms["open"], "more dialog did not open"
                assert ms["items"]["btnSave"] and ms["items"]["btnSave"]["visible"] and not ms["items"]["btnSave"]["disabled"], "btnSave not enabled in menu: " + json.dumps(ms, ensure_ascii=False)
                if screenshot:
                    shot(screenshot)
                page.locator("#btnSave").click()
                page.wait_for_function("""(rev) => { const s = window.__chemex.getState(); return s.revision === rev && !s.writing && !s.loading; }""", arg=expected_rev, timeout=timeout)
                page.wait_for_timeout(520)
                closed = page.evaluate("""() => !document.querySelector('#moreDialog').open""")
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
            layout = page.evaluate(JS_METRICS)
            cond0 = page.evaluate(JS_COND)
            legacy = page.evaluate(JS_LEGACY)
            vals0 = page.evaluate(JS_VALUES)
            load_info = {
                "state": brief(st0), "pane": st0.get("pane"),
                "progressText": (page.locator("#progressText").inner_text() or "").strip(),
                "evidenceAreaCount": page.locator("#evidenceArea").count(), "evidenceGridCount": page.locator("#evidenceGrid").count(),
                "evidenceChips": page.locator("#evidenceChips .cx-ev-chip").count(), "reviewDockVisible": page.locator("#reviewDock").is_visible(),
                "metricsLayout": layout, "conditionState": cond0, "legacy": legacy, "values": vals0,
                "yieldCardText": (page.locator(".cx-metric-yield").inner_text() or "").replace("\n", " | ")[:300],
                "statusPillText": (page.locator("#statusPill").inner_text() or "").strip(),
                "roleTagText": (page.locator("#roleTag").inner_text() or "").strip(),
                "traceDotVisible": not page.locator("#traceDot").is_hidden(),
            }
            embed_info = page.evaluate("""() => { const el = document.querySelector('#embedBar'); if (!el) return {found: false}; const r = el.getBoundingClientRect(); const s = getComputedStyle(el); return {found: true, display: s.display, visibility: s.visibility, width: r.width, height: r.height, hidden: !!el.hidden, htmlClass: document.documentElement.className, dataEmbed: document.documentElement.getAttribute('data-embed')}; }""")
            load_info["embedBar"] = embed_info
            report["steps"].append({"step": "load", **load_info})
            check("load.v4_layout_pdf_pane_and_dock",
                  load_info["evidenceAreaCount"] == 0 and load_info["evidenceGridCount"] == 0 and load_info["evidenceChips"] == 2
                  and load_info["reviewDockVisible"] and load_info["progressText"] == f"{idx_933 + 1} / {len(filtered)}"
                  and st0["currentId"] == RID and st0["revision"] == 1 and st0["dirty"] is False,
                  {k: load_info[k] for k in ("progressText", "evidenceAreaCount", "evidenceGridCount", "evidenceChips", "reviewDockVisible")})
            yc, sc, tc, mic, sac = (layout.get("yieldCard"), layout.get("selectivityCard"), layout.get("tempCard"), layout.get("timeCard"), layout.get("scaleCard"))
            row1_ok = bool(yc and sc and abs(yc["top"] - sc["top"]) <= 3 and abs(yc["bottom"] - sc["bottom"]) <= 4 and yc["left"] < sc["left"])
            row2_ok = bool(tc and mic and sac and abs(tc["top"] - mic["top"]) <= 3 and abs(tc["top"] - sac["top"]) <= 3
                           and abs(tc["bottom"] - mic["bottom"]) <= 4 and abs(tc["bottom"] - sac["bottom"]) <= 4
                           and tc["left"] < mic["left"] < sac["left"])
            below_ok = bool(yc and sc and tc and min(yc["bottom"], sc["bottom"]) <= min(tc["top"], mic["top"], sac["top"]) + 2)
            all_inputs = set(layout.get("inputIds") or [])
            inputs_ok = {"yieldValueInput", "yieldRawInput", "eeInput", "drInput", "temperatureInput", "timeInput", "scaleInput"}.issubset(all_inputs)
            check("load.metrics_grid_two_rows_yield_selectivity_then_three_scalars",
                  bool(layout.get("found") and layout.get("cardCount") == 5 and row1_ok and row2_ok and below_ok and inputs_ok),
                  {"cards": {k: layout.get(k) for k in ("yieldCard", "selectivityCard", "tempCard", "timeCard", "scaleCard")}, "row1_ok": row1_ok, "row2_ok": row2_ok, "below_ok": below_ok, "inputIds": layout.get("inputIds")})
            crows = cond0.get("rows") or []
            def row_texts(i):
                return [compressed(p["text"]) for p in crows[i]["pills"]] if i < len(crows) else []
            cond_layout_ok = (cond0.get("found") and cond0.get("rowCount") == 3 and cond0.get("groups") == ["catalyst", "solvent", "additive"]
                              and cond0.get("addAll") == ["catalyst", "solvent", "additive"] and bool(crows)
                              and all(all(a == g for a in crows[i]["adds"]) for i, g in enumerate(cond0["groups"]))
                              and all(p["tag"] == "BUTTON" for row in crows for p in row["pills"])
                              and sum(1 for row in crows for p in row["pills"]) == 5
                              and any("Fe(OTf)2" in t for t in row_texts(0)) and any("DBFOX" in t for t in row_texts(0))
                              and any("CH2Cl2" in t for t in row_texts(1))
                              and any("activated4" in t for t in row_texts(2)) and any("nitrone2" in t for t in row_texts(2))
                              and not cond0.get("hasInline"))
            check("load.condition_pills_three_role_grouped_rows", bool(cond_layout_ok), {"groups": cond0.get("groups"), "counts": [len(r["pills"]) for r in crows], "addAll": cond0.get("addAll"), "pillTexts": [[p["text"] for p in r["pills"]] for r in crows]})
            check("load.legacy_v3_controls_absent",
                  all(v == 0 for v in (legacy.get("existing") or {}).values()) and legacy.get("notesCard") == 0 and legacy.get("hasNotesDialog") is True,
                  legacy)
            check("load.initial_values_clean",
                  vals0.get("yieldRaw") == "82%" and vals0.get("yieldValue") == "82" and vals0.get("temp") == "" and vals0.get("time") == ""
                  and vals0.get("scale") == "0.1" and vals0.get("dirtyShown") is False and st0["stateKind"] == "machine_edit",
                  {"values": vals0, "state": brief(st0)})
            check("load.initial_trace_dot_and_role_tag",
                  load_info["traceDotVisible"] and "底物拓展" in load_info["roleTagText"] and before["payload"].get("reaction_role") == "scope",
                  {"traceDotVisible": load_info["traceDotVisible"], "roleTagText": load_info["roleTagText"]})
            check("load.standalone_embed_bar_hidden",
                  bool(embed_info.get("found") and embed_info.get("display") == "none" and embed_info.get("width", 0) == 0 and "cx-embed-panel" not in (embed_info.get("htmlClass") or "") and not embed_info.get("dataEmbed")),
                  embed_info)
            shot("workbench_v4_isolated_initial_bento.png")

            # ---------------------------------------------------------- popovers (read-only)
            page.locator("#traceBtn").click()
            page.wait_for_function("""() => { const p = document.querySelector('#tracePopover'); return !!(p && !p.hidden); }""", timeout=5000)
            page.wait_for_timeout(320)
            trace = page.evaluate(JS_TRACE)
            shot("workbench_v4_isolated_trace_popover.png")
            trace_ok = (trace["open"] and trace["expanded"] == "true" and set(trace["flagCodes"]) == set(before.get("flags") or [])
                        and trace["machineLen"] > 40 and trace["conditionLen"] > 40 and trace["hasEditNotes"] and trace["activeDialogs"] == [])
            check("trace.popover_shows_flags_machine_and_condition_notes", bool(trace_ok), trace)
            page.keyboard.press("Escape")
            page.wait_for_function("""() => { const p = document.querySelector('#tracePopover'); return !!(p && p.hidden); }""", timeout=5000)
            page.wait_for_timeout(200)
            st_after_trace = state(); d_after_trace = get_json(base, "/api/reaction?rxn=" + RID)
            check("trace.escape_closes_popover_readonly_no_write",
                  not st_after_trace["dirty"] and d_after_trace["revision"] == 1 and not report["post_requests"],
                  {"state": brief(st_after_trace), "revision": d_after_trace["revision"], "posts": len(report["post_requests"])})
            report["steps"].append({"step": "trace_popover", "trace": trace, "after": brief(st_after_trace)})

            page.locator("#roleTag").click()
            page.wait_for_function("""() => { const p = document.querySelector('#rolePopover'); return !!(p && !p.hidden); }""", timeout=5000)
            page.wait_for_timeout(220)
            role = page.evaluate(JS_ROLE)
            shot("workbench_v4_isolated_role_popover.png")
            check("role.tag_opens_popover_with_current_role",
                  role["open"] and role["expanded"] == "true" and role["value"] == "scope" and role["optionCount"] >= 5
                  and role["activeDialogs"] == [] and "底物拓展" in role["tagText"], role)
            page.keyboard.press("Escape")
            page.wait_for_function("""() => { const p = document.querySelector('#rolePopover'); return !!(p && p.hidden); }""", timeout=5000)
            page.wait_for_timeout(220)
            st_after_role = state(); d_after_role = get_json(base, "/api/reaction?rxn=" + RID)
            check("role.popover_closes_without_write",
                  not st_after_role["dirty"] and d_after_role["revision"] == 1 and not report["post_requests"],
                  {"state": brief(st_after_role), "posts": len(report["post_requests"])})
            report["steps"].append({"step": "role_popover", "role": role, "after": brief(st_after_role)})

            # ---------------------------------------------------------- scalar Esc -> snapshot revert
            page.locator("#temperatureInput").click()
            page.locator("#temperatureInput").fill("25")
            page.wait_for_timeout(220)
            esc_pre = {"value": page.locator("#temperatureInput").input_value(), "dirty": state()["dirty"], "active": active()}
            page.keyboard.press("Escape")
            page.wait_for_timeout(350)
            st_esc = state(); vals_esc = page.evaluate(JS_VALUES); d_esc = get_json(base, "/api/reaction?rxn=" + RID)
            esc_ok = (esc_pre["value"] == "25" and esc_pre["dirty"] is True and vals_esc["temp"] == "" and st_esc["dirty"] is False
                      and st_esc["revision"] == 1 and d_esc["revision"] == 1 and not report["post_requests"]
                      and vals_esc["dirtyShown"] is False and active().get("id") != "temperatureInput")
            check("scalar.esc_reverts_typing_to_snapshot_and_clears_dirty", bool(esc_ok),
                  {"before": esc_pre, "after": vals_esc, "state": brief(st_esc), "active": active(), "posts": len(report["post_requests"])})
            report["steps"].append({"step": "scalar_esc_revert", "before": esc_pre, "after_values": vals_esc, "state": brief(st_esc)})

            # ---------------------------------------------------------- scalar Tab traversal
            page.locator("#temperatureInput").click()
            page.wait_for_timeout(120)
            tab_sequence = []
            page.keyboard.press("Tab"); page.wait_for_timeout(130); tab_sequence.append(active().get("id"))
            page.keyboard.press("Tab"); page.wait_for_timeout(130); tab_sequence.append(active().get("id"))
            page.keyboard.press("Shift+Tab"); page.wait_for_timeout(130); tab_sequence.append(active().get("id"))
            page.keyboard.press("Shift+Tab"); page.wait_for_timeout(130); tab_sequence.append(active().get("id"))
            page.keyboard.press("Tab"); page.wait_for_timeout(130); tab_sequence.append(active().get("id"))
            page.keyboard.press("Tab"); page.wait_for_timeout(130); tab_sequence.append(active().get("id"))
            page.keyboard.press("Tab"); page.wait_for_timeout(200); native_tab_target = active().get("id")
            st_tab = state()
            tab_ok = (tab_sequence == ["timeInput", "scaleInput", "timeInput", "temperatureInput", "timeInput", "scaleInput"]
                      and native_tab_target not in ("temperatureInput", "timeInput", "scaleInput")
                      and st_tab["dirty"] is False and not report["post_requests"])
            check("scalar.tab_traverses_temp_time_scale_and_native_after_scale", bool(tab_ok),
                  {"sequence": tab_sequence, "native_tab_target": native_tab_target, "dirty": st_tab["dirty"], "posts": len(report["post_requests"])})
            report["steps"].append({"step": "scalar_tab_traversal", "sequence": tab_sequence, "native_tab_target": native_tab_target})

            # ---------------------------------------------------------- scalar Enter -> local commit + blur, no request
            page.locator("#temperatureInput").click()
            page.locator("#temperatureInput").fill("25")
            page.wait_for_timeout(180)
            enter_pre = {"value": page.locator("#temperatureInput").input_value(), "dirty": state()["dirty"], "active": active()}
            page.keyboard.press("Enter")
            page.wait_for_timeout(350)
            st_ent = state(); vals_ent = page.evaluate(JS_VALUES); d_ent = get_json(base, "/api/reaction?rxn=" + RID)
            enter_ok = (enter_pre["value"] == "25" and enter_pre["dirty"] is True and enter_pre["active"].get("id") == "temperatureInput"
                        and active().get("id") != "temperatureInput" and vals_ent["temp"] == "25" and st_ent["dirty"] is True
                        and st_ent["revision"] == 1 and d_ent["revision"] == 1 and not report["post_requests"]
                        and vals_ent["dirtyShown"] is True and vals_ent["tempUnitHidden"] is False)
            check("scalar.enter_commits_local_value_and_blurs_without_http_write", bool(enter_ok),
                  {"before": enter_pre, "after": vals_ent, "active": active(), "state": brief(st_ent), "revision": d_ent["revision"]})
            report["steps"].append({"step": "scalar_enter_commit", "before": enter_pre, "after_values": vals_ent, "state": brief(st_ent)})

            # ---------------------------------------------------------- temperature preset r.t.
            page.locator("#temperatureInput").click()
            page.wait_for_timeout(150)
            page.locator('#tempPresets .cx-preset-btn[data-preset-value="r.t."]').click()
            page.wait_for_timeout(260)
            rt_state = page.evaluate("""() => { const b = document.querySelector('#tempPresets .cx-preset-btn[data-preset-value="r.t."]'); return {pressed: b ? b.getAttribute('aria-pressed') : null, active: b ? b.classList.contains('is-active') : null, value: document.querySelector('#temperatureInput').value, unitHidden: document.querySelector('#tempUnit').hidden}; }""")
            check("scalar.temperature_quick_preset_rt_applies_literal_rt",
                  rt_state["value"] == "r.t." and rt_state["pressed"] == "true" and rt_state["active"] is True and rt_state["unitHidden"] is True and state()["dirty"] is True,
                  rt_state)
            shot("workbench_v4_isolated_scalar_presets.png")
            report["steps"].append({"step": "temperature_preset_rt", "preset": rt_state})

            # ---------------------------------------------------------- time preset 12, then typed 2 + Enter
            page.locator("#timeInput").click()
            page.wait_for_timeout(150)
            page.locator('#timePresets .cx-preset-btn[data-preset-value="12"]').click()
            page.wait_for_timeout(260)
            t12 = page.evaluate("""() => { const b = document.querySelector('#timePresets .cx-preset-btn[data-preset-value="12"]'); return {pressed: b ? b.getAttribute('aria-pressed') : null, value: document.querySelector('#timeInput').value}; }""")
            page.locator("#timeInput").fill("2")
            page.wait_for_timeout(120)
            page.keyboard.press("Enter")
            page.wait_for_timeout(320)
            vals_t2 = page.evaluate(JS_VALUES); t2_preset = page.evaluate("""() => { const b = document.querySelector('#timePresets .cx-preset-btn[data-preset-value="12"]'); return b ? b.getAttribute('aria-pressed') : null; }""")
            check("scalar.time_preset_12_then_typed_2_with_enter",
                  t12["value"] == "12" and t12["pressed"] == "true" and vals_t2["time"] == "2" and t2_preset == "false"
                  and active().get("id") != "timeInput" and vals_t2["timeUnitHidden"] is False,
                  {"after_12": t12, "after_2": vals_t2, "preset12_pressed_after_2": t2_preset, "active": active()})

            # ---------------------------------------------------------- scale 0.1 -> 0.25 via click/type/Enter
            page.locator("#scaleInput").click()
            page.locator("#scaleInput").fill("0.25")
            page.wait_for_timeout(120)
            page.keyboard.press("Enter")
            page.wait_for_timeout(320)
            vals_sc = page.evaluate(JS_VALUES); st_sc = state(); d_sc = get_json(base, "/api/reaction?rxn=" + RID)
            check("scalar.scale_0p1_to_0p25_via_click_type_enter",
                  vals_sc["scale"] == "0.25" and active().get("id") != "scaleInput" and st_sc["dirty"] is True and vals_sc["scaleUnitHidden"] is False,
                  {"values": vals_sc, "active": active(), "state": brief(st_sc)})
            page.evaluate("""() => { const p = document.querySelector('#reviewPanel'); if (p) p.scrollTop = 0; window.scrollTo(0, 0); }""")
            page.wait_for_timeout(220)
            shot("workbench_v4_isolated_scalar_editing.png")
            after_scalar_ok = (st_sc["dirty"] is True and d_sc["revision"] == 1 and d_sc.get("review_count") == 1
                               and not report["post_requests"] and db_counts(db) == db_before)
            check("scalar.edits_are_local_only_until_save_no_post_db_unchanged", bool(after_scalar_ok),
                  {"state": brief(st_sc), "revision": d_sc["revision"], "review_count": d_sc.get("review_count"), "posts": len(report["post_requests"]), "db_unchanged": db_counts(db) == db_before})
            report["steps"].append({"step": "scalar_edits_before_save", "values": vals_sc, "state": brief(st_sc), "temp_preset": rt_state, "time_12": t12})

            # ---------------------------------------------------------- yield raw 84% -> numeric sync
            page.locator("#yieldRawInput").fill("84%")
            page.wait_for_timeout(300)
            vals_y = page.evaluate(JS_VALUES); st_y = state()
            check("yield.raw_84_syncs_yield_value_84",
                  vals_y["yieldRaw"] == "84%" and vals_y["yieldValue"] == "84" and st_y["dirty"] is True,
                  {"values": vals_y, "state": brief(st_y)})
            report["steps"].append({"step": "yield_raw_edit", "values": vals_y})

            # ---------------------------------------------------------- reagent inline edit (Fe 10 -> 12 mol%)
            page.locator("#conditionPills .cx-pill").filter(has_text="Fe(OTf)2").first.click()
            page.wait_for_selector("#condInlineInput", state="visible", timeout=5000)
            page.wait_for_timeout(250)
            inline_fe = page.evaluate(JS_INLINE)
            page.locator("#condInlineInput").scroll_into_view_if_needed()
            page.wait_for_timeout(150)
            shot("workbench_v4_isolated_condition_inline_editor.png")
            check("condition.fe_pill_opens_inline_editor_in_catalyst_row",
                  inline_fe["open"] and inline_fe["row"] == "catalyst" and inline_fe["value"] == "Fe(OTf)2 (10 mol%)"
                  and inline_fe["hasSave"] and inline_fe["hasDelete"] and inline_fe["hasCancel"] and inline_fe["active"],
                  inline_fe)
            page.locator("#condInlineInput").fill("Fe(OTf)2 (12 mol%)")
            page.locator("#condInlineSave").click()
            page.wait_for_function("""() => !document.querySelector('#condInlineInput')""", timeout=5000)
            page.wait_for_timeout(250)
            cond1 = page.evaluate(JS_COND)
            fe12 = [p["text"] for p in cond1["rows"][0]["pills"]]
            check("condition.edit_fe_to_12mol_saved_locally_in_catalyst_row",
                  cond1["pillCount"] == 5 and not cond1["hasInline"] and any("12 mol%" in t for t in fe12) and not any("10 mol%" in t for t in fe12)
                  and state()["dirty"] is True and not report["post_requests"],
                  {"catalyst": fe12, "pillCount": cond1["pillCount"], "dirty": state()["dirty"]})

            # cancel leaves the DB-less local state untouched
            page.locator("#conditionPills .cx-pill").filter(has_text="DBFOX").first.click()
            page.wait_for_selector("#condInlineInput", state="visible", timeout=5000)
            page.wait_for_timeout(180)
            cancel_pre_value = page.locator("#condInlineInput").input_value()
            page.locator("#condInlineInput").fill("CANCEL SHOULD NOT SAVE")
            page.locator("#condInlineCancel").click()
            page.wait_for_function("""() => !document.querySelector('#condInlineInput')""", timeout=5000)
            page.wait_for_timeout(220)
            cond2 = page.evaluate(JS_COND)
            check("condition.inline_cancel_keeps_original_pill_text",
                  "CANCELSHOULDNOTSAVE" not in compressed(cond2["holderText"]) and any("DBFOX" in t for t in [p["text"] for p in cond2["rows"][0]["pills"]])
                  and cancel_pre_value.startswith("(R,R)-DBFOX-Ph") and state()["dirty"] is True,
                  {"cancel_pre_value": cancel_pre_value, "catalyst": [p["text"] for p in cond2["rows"][0]["pills"]]})

            # add an additive reagent via the row-end +
            page.locator('.cx-cond-add[data-add-group="additive"]').click()
            page.wait_for_selector("#condInlineInput", state="visible", timeout=5000)
            page.wait_for_timeout(220)
            inline_add = page.evaluate(JS_INLINE)
            page.locator("#condInlineInput").fill("Na2SO4 (50 mg)")
            page.locator("#condInlineSave").click()
            page.wait_for_function("""() => !document.querySelector('#condInlineInput')""", timeout=5000)
            page.wait_for_timeout(260)
            cond3 = page.evaluate(JS_COND)
            additive3 = [p["text"] for p in cond3["rows"][2]["pills"]]
            page.locator("#conditionPills").scroll_into_view_if_needed()
            page.wait_for_timeout(150)
            shot("workbench_v4_isolated_added_reagent.png")
            check("condition.add_additive_na2so4_via_row_plus",
                  inline_add["open"] and inline_add["row"] == "additive" and not inline_add["hasDelete"] and "Na2SO4" in inline_add["placeholder"]
                  and cond3["pillCount"] == 6 and any("Na2SO4" in t and "50 mg" in t for t in additive3) and state()["dirty"] is True,
                  {"inline": inline_add, "additive": additive3, "pillCount": cond3["pillCount"]})

            # add a disposable additive, then delete it through the inline editor
            page.locator('.cx-cond-add[data-add-group="additive"]').click()
            page.wait_for_selector("#condInlineInput", state="visible", timeout=5000)
            page.wait_for_timeout(180)
            page.locator("#condInlineInput").fill("K2CO3 (1 equiv)")
            page.locator("#condInlineSave").click()
            page.wait_for_function("""() => !document.querySelector('#condInlineInput')""", timeout=5000)
            page.wait_for_timeout(220)
            cond4 = page.evaluate(JS_COND)
            k_added = any("K2CO3" in p["text"] for p in cond4["rows"][2]["pills"]) and cond4["pillCount"] == 7
            page.locator("#conditionPills .cx-pill").filter(has_text="K2CO3").first.click()
            page.wait_for_selector("#condInlineInput", state="visible", timeout=5000)
            page.wait_for_timeout(200)
            inline_k = page.evaluate(JS_INLINE)
            page.locator("#condInlineDelete").click()
            page.wait_for_function("""() => !document.querySelector('#condInlineInput')""", timeout=5000)
            page.wait_for_timeout(260)
            cond5 = page.evaluate(JS_COND)
            additive5 = [p["text"] for p in cond5["rows"][2]["pills"]]
            check("condition.add_then_delete_k2co3_via_inline_delete",
                  k_added and inline_k["open"] and inline_k["value"] == "K2CO3 (1 equiv)" and inline_k["hasDelete"]
                  and cond5["pillCount"] == 6 and not any("K2CO3" in p["text"] for p in cond5["rows"][2]["pills"])
                  and any("Na2SO4" in t for t in additive5) and state()["dirty"] is True,
                  {"added": k_added, "inline": inline_k, "after_delete_additive": additive5, "pillCount": cond5["pillCount"]})
            d_cond = get_json(base, "/api/reaction?rxn=" + RID)
            check("condition.local_edits_do_not_write_before_save",
                  d_cond["revision"] == 1 and d_cond.get("review_count") == 1 and not report["post_requests"] and db_counts(db) == db_before
                  and cond5["rows"][0]["pills"] and cond5["groups"] == ["catalyst", "solvent", "additive"]
                  and len(cond5["rows"][0]["pills"]) == 2 and len(cond5["rows"][1]["pills"]) == 1 and len(cond5["rows"][2]["pills"]) == 3,
                  {"revision": d_cond["revision"], "review_count": d_cond.get("review_count"), "posts": len(report["post_requests"]),
                   "groups": cond5["groups"], "counts": [len(r["pills"]) for r in cond5["rows"]]})
            report["steps"].append({"step": "condition_local_edits", "after_edit": cond1, "after_cancel": cond2, "after_add": cond3, "after_delete": cond5})

            # ---------------------------------------------------------- notes dialog via more -> notesMenuBtn
            page.locator("#moreBtn").click()
            page.wait_for_function("""() => { const d = document.querySelector('#moreDialog'); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(250)
            ms_dirty = menu_state()
            shot("workbench_v4_isolated_menu.png")
            menu_dirty_ok = (ms_dirty["open"] and ms_dirty["items"]["btnSave"]["visible"] and not ms_dirty["items"]["btnSave"]["disabled"]
                             and ms_dirty["items"]["notesMenuBtn"]["visible"] and not ms_dirty["items"]["notesMenuBtn"]["disabled"]
                             and all(ms_dirty["items"][k] and ms_dirty["items"][k]["visible"] for k in ("btnNeedsFix", "btnReject", "rawJsonBtn", "reextractBtn", "resetDraftBtn")))
            check("menu.dirty_open_enables_save_and_all_v4_actions", bool(menu_dirty_ok), ms_dirty)
            page.locator("#notesMenuBtn").click()
            page.wait_for_function("""() => { const d = document.querySelector('#notesDialog'); return !!(d && d.open) && !document.querySelector('#moreDialog').open; }""", timeout=5000)
            page.wait_for_timeout(320)
            notes_open = page.evaluate(JS_NOTES)
            check("notes.more_notes_menu_opens_dialog_prefilled_with_saved_text",
                  notes_open["open"] and notes_open["value"] == baseline_notes and notes_open["dialogIds"] == ["notesDialog"]
                  and notes_open["activeIsNotes"], {k: notes_open[k] for k in ("open", "dialogIds", "activeIsNotes", "source", "count")} | {"value_len": len(notes_open["value"] or "")})
            page.locator("#notesInput").fill(NOTE_TEXT)
            page.wait_for_timeout(300)
            notes_filled = page.evaluate(JS_NOTES); st_notes = state()
            shot("workbench_v4_isolated_notes_dialog.png")
            check("notes.fill_live_updates_dirty_and_character_count",
                  notes_filled["value"] == NOTE_TEXT and st_notes["dirty"] is True and str(len(NOTE_TEXT)) in notes_filled["count"],
                  {"dirty": st_notes["dirty"], "count": notes_filled["count"], "len": len(NOTE_TEXT)})
            # Close the dialog without saving: local notes must survive and dirty must stay true.
            page.locator('#notesDialog .cx-notes-dialog-foot [data-close-dialog="notesDialog"]').click()
            page.wait_for_function("""() => { const d = document.querySelector('#notesDialog'); return !!(d && !d.open); }""", timeout=5000)
            page.wait_for_timeout(260)
            st_closed = state(); notes_closed_val = page.locator("#notesInput").input_value()
            check("notes.dialog_close_without_save_keeps_local_notes_and_dirty",
                  st_closed["dirty"] is True and notes_closed_val == NOTE_TEXT and st_closed["currentId"] == RID and not report["post_requests"],
                  {"dirty": st_closed["dirty"], "value_matches": notes_closed_val == NOTE_TEXT, "posts": len(report["post_requests"])})
            report["steps"].append({"step": "notes_dialog_before_save", "open": notes_open, "filled": notes_filled, "closed": {"value_matches": notes_closed_val == NOTE_TEXT, "dirty": st_closed["dirty"]}})

            # ---------------------------------------------------------- main save via more -> btnSave (rev 1 -> 2)
            menu_save_1 = save_via_menu(2, screenshot=None)
            st2 = state(); vals2 = page.evaluate(JS_VALUES); d2 = get_json(base, "/api/reaction?rxn=" + RID); cond_saved = page.evaluate(JS_COND)
            p2 = d2["payload"]; c2 = p2.get("conditions") or {}
            step2 = {
                "step": "save_draft_via_menu", "revision": d2["revision"], "review_status": d2["review_status"], "state_kind": d2["state_kind"], "state_label": d2["state_label"],
                "yield_raw": p2.get("yield_raw"), "yield_value": p2.get("yield_value"), "temperature_c": p2.get("temperature_c"), "time_h": p2.get("time_h"),
                "scale_mmol": p2.get("scale_mmol"), "conditions_scale_mmol": c2.get("scale_mmol"),
                "conditions_temperature_c": c2.get("temperature_c"), "conditions_time_h": c2.get("time_h"),
                "conditions_reagents": c2.get("reagents"), "conditions_solvent": c2.get("solvent"), "conditions_atmosphere": c2.get("atmosphere"),
                "notes": p2.get("notes"), "last_review": d2["last_review"], "review_count": d2.get("review_count"), "flags": d2.get("flags"),
                "menu": menu_save_1, "ui_state_after": brief(st2), "ui_values_after": vals2,
            }
            report["steps"].append(step2)
            check("save.menu_save_writes_rev2_human_draft",
                  bool(d2["revision"] == 2 and d2["review_status"] == "draft" and d2["state_kind"] == "human_draft"
                       and d2["state_label"] == "人工草稿 rev2 (未人审)" and d2.get("review_count") == 2
                       and d2["last_review"]["decision"] == "draft_edit" and d2["last_review"]["source"] == "loopback-editor"
                       and d2["last_review"]["base_revision"] == 1 and d2["last_review"]["revision"] == 2
                       and d2["last_review"]["reviewer"] == "local-human" and menu_save_1["dialogClosedAfterSave"]
                       and st2["dirty"] is False and st2["currentId"] == RID and st2["revision"] == 2),
                  {"revision": d2["revision"], "state": brief(st2), "last_review": d2["last_review"], "review_count": d2.get("review_count")})
            check("save.payload_yield_84_and_scale_0p25_both_paths",
                  bool(p2.get("yield_raw") == "84%" and p2.get("yield_value") == 84 and p2.get("yield_lower") == 84 and p2.get("yield_upper") == 84
                       and p2.get("scale_mmol") == 0.25 and c2.get("scale_mmol") == 0.25),
                  {"yield_raw": p2.get("yield_raw"), "yield_value": p2.get("yield_value"), "scale_mmol": p2.get("scale_mmol"), "conditions_scale_mmol": c2.get("scale_mmol")})
            check("save.payload_temperature_and_time_top_level_and_conditions",
                  bool(p2.get("temperature_c") == "r.t." and c2.get("temperature_c") == "r.t."
                       and p2.get("time_h") == 2 and c2.get("time_h") == 2),
                  {"top_temp": p2.get("temperature_c"), "cond_temp": c2.get("temperature_c"), "top_time": p2.get("time_h"), "cond_time": c2.get("time_h")})
            check("save.payload_reagents_exact_replacement_list",
                  c2.get("reagents") == EXPECTED_REAGENTS and p2.get("reagents") is None,
                  {"actual": c2.get("reagents"), "expected": EXPECTED_REAGENTS, "top_level_reagents": p2.get("reagents")})
            check("save.payload_notes_updated_and_machine_notes_preserved",
                  p2.get("notes") == NOTE_TEXT and (d2["machine_payload"].get("notes") or "") == baseline_machine_notes
                  and baseline_notes != NOTE_TEXT and "E2E 人工草稿" in (p2.get("notes") or ""),
                  {"notes": p2.get("notes"), "machine_notes_unchanged": (d2["machine_payload"].get("notes") or "") == baseline_machine_notes})
            check("save.payload_solvent_and_atmosphere_preserved",
                  c2.get("solvent") == "CH2Cl2" and c2.get("atmosphere") == "N2",
                  {"solvent": c2.get("solvent"), "atmosphere": c2.get("atmosphere")})
            saved_cat = [p["text"] for p in cond_saved["rows"][0]["pills"]]
            saved_add = [p["text"] for p in cond_saved["rows"][2]["pills"]]
            check("save.ui_clean_and_inputs_readback_after_save",
                  vals2["yieldRaw"] == "84%" and vals2["yieldValue"] == "84" and vals2["temp"] == "r.t." and vals2["time"] == "2" and vals2["scale"] == "0.25"
                  and vals2["dirtyShown"] is False and st2["dirty"] is False
                  and cond_saved["pillCount"] == 6 and any("12 mol%" in t for t in saved_cat)
                  and any("Na2SO4" in t for t in saved_add) and not any("K2CO3" in t for t in saved_add),
                  {"values": vals2, "state": brief(st2), "catalyst": saved_cat, "additive": saved_add})
            page.evaluate("""() => { const p = document.querySelector('#reviewPanel'); if (p) p.scrollTop = 0; window.scrollTo(0, 0); }""")
            page.wait_for_timeout(220)
            shot("workbench_v4_isolated_after_save.png")
            review_posts_1 = [p for p in report["post_requests"] if p["url"].endswith("/api/apply-review-patch")]
            check("save.review_count_increments_to_2_and_one_patch_post",
                  len(review_posts_1) == 1 and d2.get("review_count") == 2 and db_counts(db)["reviews"] == 50,
                  {"review_posts": review_posts_1, "review_count": d2.get("review_count"), "db_reviews": db_counts(db)["reviews"]})

            # ---------------------------------------------------------- structure edit: CCO paste -> save rev3
            page.mouse.move(120, 480)
            page.wait_for_timeout(350)
            def tools_probe():
                return page.evaluate("""() => { const t = document.querySelector('.cx-scheme-tools'); const b = document.querySelector('#btnPaste'); if (!t || !b) return {found:false}; const s = getComputedStyle(t); const r = b.getBoundingClientRect(); return {found:true, opacity: s.opacity, pointerEvents: s.pointerEvents, display: s.display, visibility: s.visibility, btnW: r.width, btnH: r.height}; }""")
            tools_before = tools_probe()
            page.locator("#schemeArea").hover()
            page.wait_for_timeout(420)
            tools_after = tools_probe()
            tools_visible_after = bool(tools_after.get("found") and float(tools_after.get("opacity", 0)) > 0.9 and tools_after.get("pointerEvents") != "none")
            check("structure.scheme_tools_visible_on_hover", tools_visible_after, {"before": tools_before, "after": tools_after})
            if float(tools_before.get("opacity", 1)) <= 0.05 or tools_before.get("pointerEvents") == "none":
                check("structure.tools_are_hover_only_before_reveal", True, {"opacity": tools_before.get("opacity"), "pointerEvents": tools_before.get("pointerEvents")})
            page.locator("#btnPaste").click()
            page.wait_for_function("""() => { const d = document.querySelector('#structureDialog'); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(350)
            page.locator("#smilesInput").fill("CCO")
            page.wait_for_function("""() => {
              const v = document.querySelector('#smilesValidation'); const b = document.querySelector('#smilesApply');
              return !!(v && /合法/.test(v.textContent || '') && (v.title || '').includes('CCO') && b && !b.disabled && document.querySelectorAll('#smilesPreview svg').length === 1);
            }""", timeout=15000)
            validation_text = (page.locator("#smilesValidation").inner_text() or "").strip()
            preview_svgs = page.locator("#smilesPreview svg").count()
            shot("workbench_v4_isolated_structure_preview.png")
            page.locator("#smilesApply").click()
            page.wait_for_function("""() => { const s = window.__chemex.getState(); return !!(s.dirty && s.structureDirty && String(s.structureSmiles || '').endsWith('>>CCO')); }""", timeout=5000)
            page.wait_for_timeout(300)
            applied = state()
            dialog_after_apply = page.evaluate("""() => !!document.querySelector('#structureDialog').open""")
            check("structure.paste_cco_validates_previews_and_applies_locally",
                  bool("合法" in validation_text and preview_svgs == 1 and applied["structureDirty"] and applied["structureSmiles"].endswith(">>CCO") and not dialog_after_apply),
                  {"validation_text": validation_text, "preview_svgs": preview_svgs, "structureSmiles": applied["structureSmiles"], "structureDirty": applied["structureDirty"], "dialog_closed": not dialog_after_apply})
            menu_save_2 = save_via_menu(3, timeout=25000)
            st3 = state(); d3 = get_json(base, "/api/reaction?rxn=" + RID); p3 = d3["payload"]
            step3 = {
                "step": "paste_and_save_structure", "validation_text": validation_text, "preview_svgs": preview_svgs,
                "applied_structure_smiles": applied["structureSmiles"], "menu": menu_save_2,
                "revision": d3["revision"], "review_status": d3["review_status"], "state_kind": d3["state_kind"], "state_label": d3["state_label"],
                "structure_smiles": p3["structure"]["reaction_smiles"], "structure_status": p3["structure"]["structure_status"],
                "last_review": d3["last_review"], "review_count": d3.get("review_count"), "flags": d3.get("flags"),
                "ui_state_after": brief(st3),
            }
            report["steps"].append(step3)
            check("structure.menu_save_writes_rev3_structure_draft",
                  bool(d3["revision"] == 3 and d3["review_status"] == "draft" and d3["state_kind"] == "human_draft"
                       and p3["structure"]["reaction_smiles"].endswith(">>CCO") and p3["structure"]["structure_status"] == "valid"
                       and "CALCULATION_INPUT_INVALIDATED" in (d3.get("flags") or [])
                       and d3["last_review"]["decision"] == "draft_edit" and d3["last_review"]["source"] == "loopback-editor"
                       and d3["last_review"]["base_revision"] == 2 and d3.get("review_count") == 3
                       and st3["dirty"] is False and st3["currentId"] == RID and st3["revision"] == 3),
                  {"revision": d3["revision"], "structure_smiles": p3["structure"]["reaction_smiles"], "structure_status": p3["structure"]["structure_status"],
                   "flags": d3.get("flags"), "last_review": d3["last_review"], "review_count": d3.get("review_count")})
            check("structure.saved_draft_keeps_v4_fields",
                  p3.get("temperature_c") == "r.t." and (p3.get("conditions") or {}).get("time_h") == 2
                  and p3.get("scale_mmol") == 0.25 and (p3.get("conditions") or {}).get("reagents") == EXPECTED_REAGENTS and p3.get("notes") == NOTE_TEXT,
                  {"temp": p3.get("temperature_c"), "time": p3.get("time_h"), "scale": p3.get("scale_mmol"), "notes_match": p3.get("notes") == NOTE_TEXT})
            shot("workbench_v4_isolated_structure_saved.png")

            # ---------------------------------------------------------- notesSaveBtn immediate draft save (rev 3 -> 4)
            page.locator("#moreBtn").click()
            page.wait_for_function("""() => { const d = document.querySelector('#moreDialog'); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(220)
            page.locator("#notesMenuBtn").click()
            page.wait_for_function("""() => { const d = document.querySelector('#notesDialog'); return !!(d && d.open) && !document.querySelector('#moreDialog').open; }""", timeout=5000)
            page.wait_for_timeout(320)
            notes_reopen = page.evaluate(JS_NOTES)
            check("notes.notesSaveBtn_entry_reopens_with_saved_text",
                  notes_reopen["open"] and notes_reopen["value"] == NOTE_TEXT and notes_reopen["dialogIds"] == ["notesDialog"],
                  {k: notes_reopen[k] for k in ("open", "dialogIds", "source", "count")} | {"value_matches": notes_reopen["value"] == NOTE_TEXT})
            page.locator("#notesInput").fill(NOTE_TEXT_2)
            page.wait_for_timeout(250)
            pre_ns = state()
            shot("workbench_v4_isolated_notes_dialog_second.png")
            check("notes.notesSaveBtn_fill_makes_dirty", pre_ns["dirty"] is True, {"dirty": pre_ns["dirty"]})
            page.locator("#notesSaveBtn").click()
            page.wait_for_function("""() => { const s = window.__chemex.getState(); return s.revision === 4 && !s.writing && !s.loading; }""", timeout=25000)
            page.wait_for_timeout(750)
            st4 = state(); d4 = get_json(base, "/api/reaction?rxn=" + RID); p4 = d4["payload"]
            notes_dialog_after = page.evaluate("""() => ({open: !!document.querySelector('#notesDialog').open, dialogs: [...document.querySelectorAll('dialog[open]')].map((d) => d.id), notesSaveDisabled: document.querySelector('#notesSaveBtn').disabled})""")
            step4 = {
                "step": "notesSaveBtn_draft_save", "revision": d4["revision"], "review_status": d4["review_status"], "state_kind": d4["state_kind"],
                "state_label": d4["state_label"], "last_review": d4["last_review"], "review_count": d4.get("review_count"),
                "notes": p4.get("notes"), "notes_dialog_after": notes_dialog_after, "ui_state_after": brief(st4),
            }
            report["steps"].append(step4)
            check("notes.notesSaveBtn_triggers_immediate_draft_save_rev4_and_closes_dialog",
                  bool(d4["revision"] == 4 and d4["review_status"] == "draft" and d4["state_kind"] == "human_draft"
                       and d4.get("review_count") == 4 and d4["last_review"]["decision"] == "draft_edit"
                       and d4["last_review"]["source"] == "loopback-editor" and d4["last_review"]["base_revision"] == 3
                       and p4.get("notes") == NOTE_TEXT_2 and "E2E 人工草稿" in (p4.get("notes") or "")
                       and notes_dialog_after["open"] is False and st4["dirty"] is False and st4["currentId"] == RID),
                  {"revision": d4["revision"], "state": brief(st4), "last_review": d4["last_review"], "review_count": d4.get("review_count"), "notes_match": p4.get("notes") == NOTE_TEXT_2, "dialog_after": notes_dialog_after})
            check("notes.notesSaveBtn_keeps_prior_v4_fields_and_structure",
                  p4.get("temperature_c") == "r.t." and p4.get("time_h") == 2 and p4.get("scale_mmol") == 0.25
                  and (p4.get("conditions") or {}).get("reagents") == EXPECTED_REAGENTS
                  and p4["structure"]["reaction_smiles"].endswith(">>CCO") and "CALCULATION_INPUT_INVALIDATED" in (d4.get("flags") or []),
                  {"temp": p4.get("temperature_c"), "time": p4.get("time_h"), "scale": p4.get("scale_mmol"), "structure": p4["structure"]["reaction_smiles"]})
            review_posts_2 = [p for p in report["post_requests"] if p["url"].endswith("/api/apply-review-patch")]
            check("notes.notesSaveBtn_adds_exactly_one_patch_post_and_review_row",
                  len(review_posts_2) == 3 and db_counts(db)["reviews"] == 52,
                  {"review_posts": len(review_posts_2), "db_reviews": db_counts(db)["reviews"]})
            shot("workbench_v4_isolated_after_notes_save.png")

            # ---------------------------------------------------------- two-step confirm: A / Ctrl+Enter -> checkbox -> #confirmGo
            filtered_now = state()["filteredIds"]
            check("confirm.filtered_list_unchanged_before_confirm", filtered_now == filtered and len(filtered_now) == len(filtered), {"count": len(filtered_now), "expected": len(filtered)})
            blur(); page.wait_for_timeout(150)
            page.keyboard.press("a")
            page.wait_for_function("""() => document.querySelector('#confirmDialog').open""", timeout=5000)
            page.wait_for_timeout(280)
            a_open = page.evaluate("""() => { const d = document.querySelector('#confirmDialog'); return {open: d.open, checkChecked: document.querySelector('#confirmCheck').checked, goDisabled: document.querySelector('#confirmGo').disabled, line: (document.querySelector('#confirmReactionLine').innerText || '').trim(), summary: (document.querySelector('#confirmSummary').innerText || '').trim(), activeDialogs: [...document.querySelectorAll('dialog[open]')].map((x) => x.id)}; }""")
            d_a = get_json(base, "/api/reaction?rxn=" + RID)
            check("confirm.a_opens_dialog_without_write_or_autocheck",
                  bool(a_open["open"] and not a_open["checkChecked"] and a_open["goDisabled"] and d_a["revision"] == 4 and d_a["review_status"] == "draft" and a_open["activeDialogs"] == ["confirmDialog"]),
                  a_open)
            page.keyboard.press("a"); page.wait_for_timeout(260)
            a_again = page.evaluate("""() => ({open: document.querySelector('#confirmDialog').open})""")
            d_a2 = get_json(base, "/api/reaction?rxn=" + RID)
            check("confirm.a_inside_open_dialog_does_not_bypass_checkbox",
                  bool(a_again["open"] and d_a2["revision"] == 4 and d_a2["review_status"] == "draft"),
                  {"dialogOpen": a_again["open"], "dbRevision": d_a2["revision"], "dbStatus": d_a2["review_status"]})
            page.keyboard.press("Escape")
            page.wait_for_function("""() => !document.querySelector('#confirmDialog').open""", timeout=5000)
            page.wait_for_timeout(250)
            blur()
            page.keyboard.press("Control+Enter")
            page.wait_for_function("""() => document.querySelector('#confirmDialog').open""", timeout=5000)
            page.wait_for_timeout(320)
            ctrl_open = page.evaluate("""() => { const d = document.querySelector('#confirmDialog'); return {open: d.open, checkChecked: document.querySelector('#confirmCheck').checked, goDisabled: document.querySelector('#confirmGo').disabled, line: (document.querySelector('#confirmReactionLine').innerText || '').trim(), activeDialogs: [...document.querySelectorAll('dialog[open]')].map((x) => x.id)}; }""")
            d_ctrl = get_json(base, "/api/reaction?rxn=" + RID)
            shot("workbench_v4_isolated_confirm_dialog.png")
            check("confirm.ctrl_enter_opens_dialog_without_write",
                  bool(ctrl_open["open"] and not ctrl_open["checkChecked"] and ctrl_open["goDisabled"] and d_ctrl["revision"] == 4 and d_ctrl["review_status"] == "draft"),
                  ctrl_open)
            page.keyboard.press("a"); page.wait_for_timeout(260)
            ctrl_after_a = page.evaluate("""() => ({open: document.querySelector('#confirmDialog').open})""")
            d_after_a = get_json(base, "/api/reaction?rxn=" + RID)
            check("confirm.a_inside_ctrl_enter_dialog_does_not_bypass_checkbox",
                  bool(ctrl_after_a["open"] and d_after_a["revision"] == 4 and d_after_a["review_status"] == "draft"),
                  {"dialogOpen": ctrl_after_a["open"], "dbRevision": d_after_a["revision"], "dbStatus": d_after_a["review_status"]})
            report["steps"].append({"step": "confirm_open", "a_dialog": a_open, "ctrl_enter_dialog": ctrl_open, "db_revision": d_ctrl["revision"], "db_status": d_ctrl["review_status"],
                                    "a_in_dialog_did_not_confirm": True, "screenshot": "workbench_v4_isolated_confirm_dialog.png"})
            check("confirm.checkbox_is_still_required_before_confirmGo_enables",
                  page.evaluate("""() => document.querySelector('#confirmGo').disabled && !document.querySelector('#confirmCheck').checked"""), {})
            page.locator("#confirmCheck").check()
            page.wait_for_function("""() => !document.querySelector('#confirmGo').disabled""", timeout=3000)
            page.locator("#confirmGo").click()
            page.wait_for_function("""(args) => {
              const s = window.__chemex.getState();
              return !!(s && !s.loading && !s.writing && s.currentId === args.next && s.pane && s.pane.reactionId === args.next);
            }""", arg={"next": next_933}, timeout=30000)
            page.wait_for_timeout(900)
            st_adv = state()
            adv_progress = (page.locator("#progressText").inner_text() or "").strip()
            adv_url = page.url
            shot("workbench_v4_isolated_auto_advanced.png")
            auto_advance = {
                "confirmedId": RID, "expectedNextId": next_933, "actualCurrentId": st_adv["currentId"],
                "paneReactionId": st_adv["pane"]["reactionId"] if st_adv.get("pane") else None,
                "currentRevision": st_adv["revision"], "currentReviewStatus": st_adv["reviewStatus"], "currentStateLabel": st_adv["stateLabel"],
                "progressText": adv_progress, "expectedProgressText": f"{idx_933 + 2} / {len(filtered)}", "url": adv_url,
            }
            report["steps"].append({"step": "confirm_auto_advance", **auto_advance})
            check("confirm.auto_advances_to_next_filtered_reaction",
                  bool(st_adv["currentId"] == next_933 and st_adv["currentId"] != RID and auto_advance["paneReactionId"] == next_933
                       and adv_progress == auto_advance["expectedProgressText"] and ("rxn=" + next_933) in adv_url),
                  auto_advance)
            d5 = get_json(base, "/api/reaction?rxn=" + RID)
            card = vault_dir / "30_Reactions" / (RID + ".md")
            card_text = card.read_text(encoding="utf-8") if card.is_file() else ""
            confirmed_step = {
                "step": "confirmed", "revision": d5["revision"], "review_status": d5["review_status"], "state_kind": d5["state_kind"], "state_label": d5["state_label"],
                "last_review": d5["last_review"], "review_count": d5.get("review_count"), "machine_yield_raw": d5["machine_payload"].get("yield_raw"),
                "human_yield_raw": d5["payload"].get("yield_raw"), "human_temperature_c": d5["payload"].get("temperature_c"), "human_time_h": d5["payload"].get("time_h"),
                "human_scale_mmol": d5["payload"].get("scale_mmol"), "human_reagents": (d5["payload"].get("conditions") or {}).get("reagents"),
                "human_notes": d5["payload"].get("notes"), "structure_smiles": d5["payload"]["structure"].get("reaction_smiles"),
                "card": str(card), "card_exists": card.is_file(), "card_has_human_confirmed": 'review_status: "human_confirmed"' in card_text,
                "card_has_base_revision_5": "base_revision: 5" in card_text, "card_has_cco": ">>CCO" in card_text,
            }
            report["steps"].append(confirmed_step)
            check("confirm.db_rev5_human_confirmed_with_human_payload",
                  bool(d5["revision"] == 5 and d5["review_status"] == "human_confirmed" and d5["state_kind"] == "human_confirmed"
                       and d5["state_label"] == "已人工确认" and d5["last_review"]["decision"] == "confirm"
                       and d5["last_review"]["source"] == "loopback-editor" and d5["last_review"]["base_revision"] == 4
                       and d5["last_review"]["reviewer"] == "local-human" and d5.get("review_count") == 5
                       and d5["machine_payload"].get("yield_raw") == "82%" and d5["payload"].get("yield_raw") == "84%"
                       and d5["payload"]["structure"]["reaction_smiles"].endswith(">>CCO")
                       and d5["payload"].get("temperature_c") == "r.t." and d5["payload"].get("time_h") == 2 and d5["payload"].get("scale_mmol") == 0.25
                       and (d5["payload"].get("conditions") or {}).get("reagents") == EXPECTED_REAGENTS
                       and d5["payload"].get("notes") == NOTE_TEXT_2 and "CALCULATION_INPUT_INVALIDATED" in (d5.get("flags") or [])),
                  confirmed_step)
            check("confirm.vault_card_written_human_confirmed_base_revision_5",
                  bool(confirmed_step["card_exists"] and confirmed_step["card_has_human_confirmed"] and confirmed_step["card_has_base_revision_5"] and confirmed_step["card_has_cco"]),
                  {"card": str(card), "exists": confirmed_step["card_exists"], "human_confirmed": confirmed_step["card_has_human_confirmed"], "base_revision_5": confirmed_step["card_has_base_revision_5"], "cco": confirmed_step["card_has_cco"]})
            review_posts_3 = [p for p in report["post_requests"] if p["url"].endswith("/api/apply-review-patch")]
            check("confirm.adds_exactly_one_patch_post_and_review_row",
                  len(review_posts_3) == 4 and db_counts(db)["reviews"] == 53,
                  {"review_posts": len(review_posts_3), "db_reviews": db_counts(db)["reviews"]})

            # Return to the confirmed reaction for screenshot/state evidence.
            page.evaluate("async (rid) => { await window.__chemex.selectReaction(rid); }", RID)
            page.wait_for_function("""() => { const s = window.__chemex.getState(); return !!(s && s.currentId === "RXN-933201" && !s.loading && s.revision === 5 && s.reviewStatus === "human_confirmed"); }""", timeout=30000)
            page.wait_for_timeout(700)
            st_conf = state()
            shot("workbench_v4_isolated_confirmed.png")
            pill_conf = (page.locator("#statusPill").inner_text() or "").strip()
            report["steps"].append({"step": "confirmed_reselected", "state": brief(st_conf), "statusPill": pill_conf})
            check("confirm.reselect_shows_human_confirmed",
                  bool(st_conf["currentId"] == RID and st_conf["revision"] == 5 and st_conf["reviewStatus"] == "human_confirmed"
                       and st_conf["stateLabel"] == "已人工确认" and pill_conf == "已确认" and st_conf["dirty"] is False),
                  {"state": brief(st_conf), "statusPill": pill_conf})

            # ---------------------------------------------------------- shortcut probe on RXN-255982
            page.evaluate("async (rid) => { await window.__chemex.selectReaction(rid); }", SHORTCUT_RID)
            wait_current(SHORTCUT_RID)
            page.wait_for_timeout(500)
            st_255 = state()
            before_skip2 = get_json(base, "/api/reaction?rxn=" + SHORTCUT_RID)
            assert st_255["currentId"] == SHORTCUT_RID and st_255["revision"] == 0 and not st_255["dirty"], "could not load clean shortcut reaction"
            assert before_skip2["revision"] == 0 and before_skip2["review_status"] == "draft"

            # S on a clean reaction skips to the next filtered reaction without any write.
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
                "step": "s_clean_skip", "from": SHORTCUT_RID, "to": st_skipped["currentId"], "expectedNext": next_255,
                "progressText": skip_progress, "expectedProgressText": f"{idx_255 + 2} / {len(filtered)}",
                "skipped_reaction_revision": d_skipped["revision"], "skipped_reaction_status": d_skipped["review_status"],
                "skipped_review_count": d_skipped.get("review_count"), "reviews_before": reviews_before_skip, "reviews_after": reviews_after_skip,
            }
            report["steps"].append(skip_clean)
            check("shortcut.s_clean_skips_to_next_without_write",
                  bool(st_skipped["currentId"] == next_255 and st_skipped["currentId"] != SHORTCUT_RID and skip_progress == skip_clean["expectedProgressText"]
                       and d_skipped["revision"] == before_skip2["revision"] and d_skipped["review_status"] == "draft"
                       and d_skipped.get("review_count") == before_skip2.get("review_count") and reviews_after_skip == reviews_before_skip),
                  skip_clean)

            # Back to RXN-255982 for dirty-skip / Ctrl+S / F / E / reset / raw / reextract / R probes.
            page.evaluate("async (rid) => { await window.__chemex.selectReaction(rid); }", SHORTCUT_RID)
            wait_current(SHORTCUT_RID)
            page.wait_for_timeout(600)
            assert state()["currentId"] == SHORTCUT_RID and state()["revision"] == 0

            # Edit notes via the v4 dialog and close WITHOUT saving -> dirty, no write.
            page.locator("#moreBtn").click()
            page.wait_for_function("""() => { const d = document.querySelector('#moreDialog'); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(220)
            page.locator("#notesMenuBtn").click()
            page.wait_for_function("""() => { const d = document.querySelector('#notesDialog'); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(300)
            page.locator("#notesInput").fill(SKIP_NOTE)
            page.wait_for_timeout(260)
            page.locator('#notesDialog .cx-notes-dialog-foot [data-close-dialog="notesDialog"]').click()
            page.wait_for_function("""() => { const d = document.querySelector('#notesDialog'); return !!(d && !d.open); }""", timeout=5000)
            page.wait_for_timeout(260)
            assert state()["dirty"], "notes edit via dialog did not make reaction dirty"
            blur(); page.wait_for_timeout(120)
            page.keyboard.press("s")
            page.wait_for_function("""() => { const d = document.querySelector('#leaveDialog'); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(280)
            leave_dialog = page.evaluate("""() => { const d = document.querySelector('#leaveDialog'); return {open: !!(d && d.open), title: (document.querySelector('#leaveDialogTitle').innerText || '').trim(), activeDialogs: [...document.querySelectorAll('dialog[open]')].map((x) => x.id)}; }""")
            st_dirty_prompt = state()
            d_prompt = get_json(base, "/api/reaction?rxn=" + SHORTCUT_RID)
            shot("workbench_v4_isolated_leave_dialog.png")
            prompt_step = {"step": "s_dirty_prompt", **leave_dialog, "currentId": st_dirty_prompt["currentId"], "dirty": st_dirty_prompt["dirty"],
                           "db_revision": d_prompt["revision"], "db_status": d_prompt["review_status"]}
            report["steps"].append(prompt_step)
            check("shortcut.s_dirty_prompts_leave_dialog_no_write",
                  bool(leave_dialog["open"] and leave_dialog["title"] == "离开当前反应？" and st_dirty_prompt["currentId"] == SHORTCUT_RID
                       and st_dirty_prompt["dirty"] and d_prompt["revision"] == 0 and d_prompt["review_status"] == "draft"
                       and leave_dialog["activeDialogs"] == ["leaveDialog"]),
                  prompt_step)
            page.locator("#leaveStay").click()
            page.wait_for_function("""() => !document.querySelector('#leaveDialog').open""", timeout=5000)
            page.wait_for_timeout(320)
            st_stay = state(); d_stay = get_json(base, "/api/reaction?rxn=" + SHORTCUT_RID)
            stay_notes = page.locator("#notesInput").input_value()
            stay_step = {"step": "s_dirty_stay", "currentId": st_stay["currentId"], "dirty": st_stay["dirty"], "db_revision": d_stay["revision"],
                         "db_status": d_stay["review_status"], "notes_value": stay_notes}
            report["steps"].append(stay_step)
            check("shortcut.s_dirty_stay_keeps_reaction_dirty_and_unwritten",
                  bool(st_stay["currentId"] == SHORTCUT_RID and st_stay["dirty"] and d_stay["revision"] == 0
                       and d_stay["review_status"] == "draft" and stay_notes == SKIP_NOTE),
                  stay_step)

            # Ctrl+S saves the pending draft (rev 0 -> rev 1) without leaving the reaction.
            blur(); page.wait_for_timeout(120)
            page.keyboard.press("Control+s")
            page.wait_for_function("""() => { const s = window.__chemex.getState(); return s.revision === 1 && !s.writing && !s.loading; }""", timeout=25000)
            page.wait_for_timeout(550)
            st_ctrl_s = state(); dk1 = get_json(base, "/api/reaction?rxn=" + SHORTCUT_RID)
            ctrl_s_step = {
                "step": "ctrl_s_save", "reaction": SHORTCUT_RID, "revision": dk1["revision"], "review_status": dk1["review_status"],
                "state_kind": dk1["state_kind"], "state_label": dk1["state_label"], "last_review": dk1["last_review"],
                "review_count": dk1.get("review_count"), "notes": dk1["payload"].get("notes"), "dirty_after": st_ctrl_s["dirty"],
                "currentId": st_ctrl_s["currentId"],
            }
            report["steps"].append(ctrl_s_step)
            check("shortcut.ctrl_s_saves_draft_rev1",
                  bool(dk1["revision"] == 1 and dk1["review_status"] == "draft" and dk1["last_review"]["decision"] == "draft_edit"
                       and dk1["last_review"]["source"] == "loopback-editor" and dk1["last_review"]["base_revision"] == 0
                       and (dk1["payload"].get("notes") or "") == SKIP_NOTE and dk1.get("review_count") == 1
                       and st_ctrl_s["dirty"] is False and st_ctrl_s["currentId"] == SHORTCUT_RID),
                  ctrl_s_step)

            # F marks needs_fix (rev 1 -> rev 2); all-filter keeps the current reaction selected.
            blur(); page.wait_for_timeout(120)
            page.keyboard.press("f")
            page.wait_for_function("""() => { const s = window.__chemex.getState(); return s.revision === 2 && s.reviewStatus === 'needs_fix' && !s.writing && !s.loading; }""", timeout=25000)
            page.wait_for_timeout(550)
            st_f = state(); dk2 = get_json(base, "/api/reaction?rxn=" + SHORTCUT_RID)
            f_step = {
                "step": "f_needs_fix", "reaction": SHORTCUT_RID, "revision": dk2["revision"], "review_status": dk2["review_status"],
                "state_kind": dk2["state_kind"], "state_label": dk2["state_label"], "last_review": dk2["last_review"],
                "review_count": dk2.get("review_count"), "ui_currentId": st_f["currentId"], "ui_reviewStatus": st_f["reviewStatus"],
                "ui_stateLabel": st_f["stateLabel"], "ui_status_pill": (page.locator("#statusPill").inner_text() or "").strip(),
            }
            report["steps"].append(f_step)
            check("shortcut.f_marks_needs_fix_rev2",
                  bool(dk2["revision"] == 2 and dk2["review_status"] == "needs_fix" and dk2["last_review"]["decision"] == "needs_fix"
                       and dk2["last_review"]["source"] == "loopback-editor" and dk2["last_review"]["base_revision"] == 1
                       and dk2.get("review_count") == 2 and st_f["currentId"] == SHORTCUT_RID and st_f["reviewStatus"] == "needs_fix"
                       and st_f["stateLabel"] == "需修正"),
                  f_step)

            # E opens structure edit on the paste tab; no write; Esc closes.
            blur(); page.wait_for_timeout(120)
            page.keyboard.press("e")
            page.wait_for_function("""() => { const d = document.querySelector('#structureDialog'); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(250)
            e_dialog = page.evaluate("""() => { const d = document.querySelector('#structureDialog'); return {open: !!(d && d.open), pasteSelected: document.querySelector('#tabPaste').getAttribute('aria-selected'), pasteVisible: !document.querySelector('#structurePastePane').hidden, ketcherHidden: document.querySelector('#structureKetcherPane').hidden}; }""")
            d_after_e = get_json(base, "/api/reaction?rxn=" + SHORTCUT_RID)
            report["steps"].append({"step": "e_structure_dialog", "dialog": e_dialog, "db_revision": d_after_e["revision"], "db_status": d_after_e["review_status"]})
            check("shortcut.e_opens_structure_edit_no_write",
                  bool(e_dialog["open"] and e_dialog["pasteSelected"] == "true" and e_dialog["pasteVisible"] and e_dialog["ketcherHidden"]
                       and d_after_e["revision"] == 2 and d_after_e["review_status"] == "needs_fix"),
                  {"dialog": e_dialog, "db_revision": d_after_e["revision"], "db_status": d_after_e["review_status"]})
            page.keyboard.press("Escape")
            page.wait_for_function("""() => !document.querySelector('#structureDialog').open""", timeout=5000)
            page.wait_for_timeout(250)

            # Typing letters (including a and s) in the focused notes textarea must not trigger shortcuts.
            page.locator("#moreBtn").click()
            page.wait_for_function("""() => { const d = document.querySelector('#moreDialog'); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(220)
            page.locator("#notesMenuBtn").click()
            page.wait_for_function("""() => { const d = document.querySelector('#notesDialog'); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(300)
            page.locator("#notesInput").focus()
            page.keyboard.type("as")
            page.wait_for_timeout(350)
            typing = page.evaluate("""() => ({confirmOpen: document.querySelector('#confirmDialog').open, openDialogs: [...document.querySelectorAll('dialog[open]')].map((d) => d.id), notes: document.querySelector('#notesInput').value})""")
            st_typing = state()
            report["steps"].append({"step": "shortcut_masking_in_textarea", "typing": typing, "currentId": st_typing["currentId"], "dirty": st_typing["dirty"]})
            check("shortcut.typing_a_and_s_in_notes_textarea_is_masked",
                  bool(not typing["confirmOpen"] and typing["openDialogs"] == ["notesDialog"] and st_typing["currentId"] == SHORTCUT_RID
                       and typing["notes"] == SKIP_NOTE + "as" and st_typing["dirty"] is True),
                  {"typing": typing, "currentId": st_typing["currentId"], "dirty": st_typing["dirty"]})
            page.locator('#notesDialog .cx-notes-dialog-foot [data-close-dialog="notesDialog"]').click()
            page.wait_for_function("""() => { const d = document.querySelector('#notesDialog'); return !!(d && !d.open); }""", timeout=5000)
            page.wait_for_timeout(250)

            # Menu -> #resetDraftBtn: discard the unsaved "as" edits locally, no server write.
            assert state()["dirty"], "expected dirty state after typing in notes"
            page.locator("#moreBtn").click()
            page.wait_for_function("""() => { const d = document.querySelector('#moreDialog'); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(260)
            reset_item = page.evaluate("""() => { const b = document.querySelector('#resetDraftBtn'); if (!b) return null; const r = b.getBoundingClientRect(); const s = getComputedStyle(b); return {disabled: !!b.disabled, visible: r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden'}; }""")
            page.locator("#resetDraftBtn").click()
            page.wait_for_function("""() => { const d = document.querySelector('#resetDialog'); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(280)
            reset_dialog = page.evaluate("""() => { const d = document.querySelector('#resetDialog'); const t = d.querySelector('#resetDialogTitle'); return {open: !!(d && d.open), title: t ? (t.innerText || '').trim() : null, activeDialogs: [...document.querySelectorAll('dialog[open]')].map((x) => x.id)}; }""")
            shot("workbench_v4_isolated_reset_dialog.png")
            page.locator("#resetGo").click()
            page.wait_for_function("""() => { const d = document.querySelector('#resetDialog'); return !!(d && !d.open); }""", timeout=5000)
            page.wait_for_timeout(480)
            st_reset = state(); d_after_reset = get_json(base, "/api/reaction?rxn=" + SHORTCUT_RID)
            notes_after_reset = page.locator("#notesInput").input_value()
            reset_step = {
                "step": "menu_reset_discard_local", "item": reset_item, "dialog": reset_dialog, "dirty_after": st_reset["dirty"],
                "currentId": st_reset["currentId"], "notes_after": notes_after_reset, "saved_notes": d_after_reset["payload"].get("notes"),
                "db_revision": d_after_reset["revision"], "db_status": d_after_reset["review_status"], "db_review_count": d_after_reset.get("review_count"),
            }
            report["steps"].append(reset_step)
            check("shortcut.menu_reset_discards_unsaved_local_edits_without_write",
                  bool(reset_item and not reset_item["disabled"] and reset_item["visible"] and reset_dialog["open"]
                       and reset_dialog["title"] == "丢弃未保存的修改？" and st_reset["dirty"] is False and st_reset["currentId"] == SHORTCUT_RID
                       and notes_after_reset == SKIP_NOTE and notes_after_reset == d_after_reset["payload"].get("notes")
                       and d_after_reset["revision"] == 2 and d_after_reset["review_status"] == "needs_fix" and d_after_reset.get("review_count") == 2),
                  reset_step)

            # Menu -> #rawJsonBtn: read-only diagnostic snapshot; no write.
            page.locator("#moreBtn").click()
            page.wait_for_function("""() => { const d = document.querySelector('#moreDialog'); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(220)
            page.locator("#rawJsonBtn").click()
            page.wait_for_function("""() => { const d = document.querySelector('#rawDialog'); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(320)
            raw = page.evaluate(r"""() => {
              const d = document.querySelector('#rawDialog'); const pre = d.querySelector('#rawJsonPre'); let parsed = null;
              try { parsed = JSON.parse(pre.textContent); } catch (e) { parsed = null; }
              return {open: !!(d && d.open), title: (d.querySelector('#rawDialogTitle') || {}).innerText || '', textLength: pre ? pre.textContent.length : 0, parsed: parsed ? {reaction_id: parsed.reaction_id, revision: parsed.revision, review_status: parsed.review_status, state_kind: parsed.state_kind, has_payload: !!(parsed.payload && parsed.payload.yield_raw), has_machine_payload: !!parsed.machine_payload, last_review_decision: parsed.last_review ? parsed.last_review.decision : null} : null};
            }""")
            shot("workbench_v4_isolated_raw_json.png")
            page.keyboard.press("Escape")
            page.wait_for_function("""() => { const d = document.querySelector('#rawDialog'); return !!(d && !d.open); }""", timeout=5000)
            page.wait_for_timeout(300)
            d_after_raw = get_json(base, "/api/reaction?rxn=" + SHORTCUT_RID)
            raw_step = {"step": "menu_raw_json_readonly", "dialog": raw, "db_revision": d_after_raw["revision"], "db_status": d_after_raw["review_status"], "db_review_count": d_after_raw.get("review_count")}
            report["steps"].append(raw_step)
            check("shortcut.raw_json_opens_readonly_snapshot_without_write",
                  bool(raw["open"] and raw["parsed"] and raw["parsed"]["reaction_id"] == SHORTCUT_RID and raw["parsed"]["revision"] == 2
                       and raw["parsed"]["review_status"] == "needs_fix" and raw["parsed"]["has_payload"] and raw["parsed"]["has_machine_payload"]
                       and raw["parsed"]["last_review_decision"] == "needs_fix" and raw["textLength"] > 200
                       and d_after_raw["revision"] == 2 and d_after_raw["review_status"] == "needs_fix" and d_after_raw.get("review_count") == 2),
                  raw_step)

            # Menu -> #reextractBtn -> #reextractDialog -> #reextractGo: writes needs_review + request JSON (rev 3).
            page.locator("#moreBtn").click()
            page.wait_for_function("""() => { const d = document.querySelector('#moreDialog'); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(220)
            page.locator("#reextractBtn").click()
            page.wait_for_function("""() => { const d = document.querySelector('#reextractDialog'); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(300)
            reextract_dialog = page.evaluate("""() => { const d = document.querySelector('#reextractDialog'); const go = d.querySelector('#reextractGo'); const p = d.querySelector('.cx-confirm-warning p'); return {open: !!(d && d.open), title: (d.querySelector('#reextractDialogTitle') || {}).innerText || '', intro: p ? (p.innerText || '').trim() : '', goDisabled: go ? !!go.disabled : null}; }""")
            shot("workbench_v4_isolated_reextract_dialog.png")
            page.locator("#reextractGo").click()
            page.wait_for_function("""() => { const s = window.__chemex.getState(); return s.revision === 3 && s.reviewStatus === 'needs_review' && !s.writing && !s.loading; }""", timeout=25000)
            page.wait_for_timeout(700)
            st_reext = state(); dk3 = get_json(base, "/api/reaction?rxn=" + SHORTCUT_RID)
            pill_reext = (page.locator("#statusPill").inner_text() or "").strip()
            reextract_file = data_dir / "reextract_requests" / (SHORTCUT_RID + "-rev3.json")
            reextract_file_data = json.loads(reextract_file.read_text(encoding="utf-8")) if reextract_file.is_file() else None
            card_255 = vault_dir / "30_Reactions" / (SHORTCUT_RID + ".md")
            card_255_text = card_255.read_text(encoding="utf-8") if card_255.is_file() else ""
            reextract_step = {
                "step": "menu_reextract_request", "dialog": reextract_dialog, "revision": dk3["revision"], "review_status": dk3["review_status"],
                "state_kind": dk3["state_kind"], "state_label": dk3["state_label"], "last_review": dk3["last_review"], "review_count": dk3.get("review_count"),
                "request_file": str(reextract_file), "request_file_exists": reextract_file.is_file(), "request_file_data": reextract_file_data,
                "card_exists": card_255.is_file(), "card_has_needs_review": 'review_status: "needs_review"' in card_255_text,
                "card_has_base_revision_3": "base_revision: 3" in card_255_text,
                "ui_currentId": st_reext["currentId"], "ui_reviewStatus": st_reext["reviewStatus"], "ui_stateLabel": st_reext["stateLabel"],
                "ui_status_pill": pill_reext, "ui_progress": st_reext["progress"],
            }
            report["steps"].append(reextract_step)
            check("shortcut.reextract_writes_request_and_needs_review_rev3",
                  bool(reextract_dialog["open"] and reextract_dialog["goDisabled"] is False and dk3["revision"] == 3
                       and dk3["review_status"] == "needs_review" and dk3["state_kind"] == "needs_review" and dk3["state_label"] == "待复核"
                       and dk3["last_review"]["decision"] == "reextract" and dk3["last_review"]["source"] == "loopback-editor"
                       and dk3["last_review"]["base_revision"] == 2 and dk3.get("review_count") == 3
                       and reextract_step["request_file_exists"] and reextract_file_data
                       and reextract_file_data.get("reaction_id") == SHORTCUT_RID and reextract_file_data.get("decision") == "reextract"
                       and reextract_step["card_has_needs_review"] and reextract_step["card_has_base_revision_3"]
                       and st_reext["currentId"] == SHORTCUT_RID and st_reext["reviewStatus"] == "needs_review"
                       and st_reext["stateLabel"] == "待复核" and pill_reext == "待复核"),
                  reextract_step)

            # R (reject shortcut): dialog opens; an empty reason is refused without write; valid reason writes rejected rev4.
            blur(); page.wait_for_timeout(140)
            page.keyboard.press("r")
            page.wait_for_function("""() => { const d = document.querySelector('#rejectDialog'); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(300)
            reject_open = page.evaluate("""() => { const d = document.querySelector('#rejectDialog'); const t = d.querySelector('#rejectReason'); return {open: !!(d && d.open), title: (d.querySelector('#rejectDialogTitle') || {}).innerText || '', reasonPrefill: t ? t.value : null, activeDialogs: [...document.querySelectorAll('dialog[open]')].map((x) => x.id)}; }""")
            shot("workbench_v4_isolated_reject_dialog.png")
            page.locator("#rejectReason").fill("")
            page.locator("#rejectGo").click()
            page.wait_for_timeout(380)
            reject_empty = page.evaluate("""() => { const d = document.querySelector('#rejectDialog'); const e = d.querySelector('#rejectError'); return {open: !!d.open, errorHidden: e ? !!e.hidden : null, errorText: e ? (e.innerText || '').trim() : null}; }""")
            d_reject_empty = get_json(base, "/api/reaction?rxn=" + SHORTCUT_RID)
            page.locator("#rejectReason").fill(REJECT_REASON)
            page.locator("#rejectGo").click()
            page.wait_for_function("""() => { const s = window.__chemex.getState(); return s.revision === 4 && s.reviewStatus === 'rejected' && !s.writing && !s.loading; }""", timeout=25000)
            page.wait_for_timeout(750)
            st_rej = state(); dk4 = get_json(base, "/api/reaction?rxn=" + SHORTCUT_RID)
            pill_rej = (page.locator("#statusPill").inner_text() or "").strip()
            card_255b = vault_dir / "30_Reactions" / (SHORTCUT_RID + ".md")
            card_255b_text = card_255b.read_text(encoding="utf-8") if card_255b.is_file() else ""
            reject_step = {
                "step": "shortcut_r_reject", "dialog": reject_open, "empty_reason": reject_empty,
                "db_revision_after_empty": d_reject_empty["revision"], "db_status_after_empty": d_reject_empty["review_status"],
                "db_review_count_after_empty": d_reject_empty.get("review_count"), "reason": REJECT_REASON,
                "revision": dk4["revision"], "review_status": dk4["review_status"], "state_kind": dk4["state_kind"], "state_label": dk4["state_label"],
                "last_review": dk4["last_review"], "review_count": dk4.get("review_count"), "payload_notes": dk4["payload"].get("notes"),
                "ui_currentId": st_rej["currentId"], "ui_reviewStatus": st_rej["reviewStatus"], "ui_stateLabel": st_rej["stateLabel"],
                "ui_status_pill": pill_rej, "ui_progress": st_rej["progress"], "ui_notes": page.locator("#notesInput").input_value(),
                "card_exists": card_255b.is_file(), "card_has_rejected": 'review_status: "rejected"' in card_255b_text,
                "card_has_base_revision_4": "base_revision: 4" in card_255b_text,
            }
            report["steps"].append(reject_step)
            check("shortcut.r_reject_requires_reason_then_writes_rev4",
                  bool(reject_open["open"] and reject_open["title"] == "排除并记录原因" and reject_open["activeDialogs"] == ["rejectDialog"]
                       and reject_empty["open"] and reject_empty["errorHidden"] is False and "排除原因必填" in (reject_empty["errorText"] or "")
                       and d_reject_empty["revision"] == 3 and d_reject_empty["review_status"] == "needs_review"
                       and d_reject_empty.get("review_count") == 3 and dk4["revision"] == 4 and dk4["review_status"] == "rejected"
                       and dk4["state_kind"] == "rejected" and dk4["state_label"] == "已排除"
                       and dk4["last_review"]["decision"] == "reject" and dk4["last_review"]["source"] == "loopback-editor"
                       and dk4["last_review"]["base_revision"] == 3 and dk4.get("review_count") == 4
                       and dk4["payload"].get("notes") == REJECT_REASON and st_rej["currentId"] == SHORTCUT_RID
                       and st_rej["reviewStatus"] == "rejected" and st_rej["stateLabel"] == "已排除" and pill_rej == "已排除"
                       and reject_step["ui_notes"] == REJECT_REASON and reject_step["card_has_rejected"]
                       and reject_step["card_has_base_revision_4"]),
                  reject_step)

            # ---------------------------------------------------------- stale-revision 409 probe (direct API, isolated base only)
            conflict_body_obj = {
                "reaction_id": SHORTCUT_RID, "expected_revision": 3, "decision": "draft_edit",
                "changes": {"notes": "STALE MUST NOT WRITE"}, "reviewer": "local-human",
                "request_id": "e2e-v4-conflict-probe-" + str(int(time.time() * 1000)),
            }
            conflict_req = urllib.request.Request(base + "/api/apply-review-patch", data=json.dumps(conflict_body_obj, ensure_ascii=False).encode("utf-8"),
                                                  headers={"Content-Type": "application/json", "Origin": base}, method="POST")
            conflict_status = None; conflict_body = ""
            try:
                with urllib.request.urlopen(conflict_req, timeout=30) as resp:
                    conflict_status = resp.status; conflict_body = resp.read().decode("utf-8", "replace")
            except urllib.error.HTTPError as exc:
                conflict_status = exc.code; conflict_body = exc.read().decode("utf-8", "replace")
            try:
                conflict_json = json.loads(conflict_body)
            except Exception:
                conflict_json = {"raw": conflict_body[:500]}
            d_conf_after = get_json(base, "/api/reaction?rxn=" + SHORTCUT_RID)
            db_after_conflict = db_counts(db)
            conflict_step = {"step": "stale_revision_409_probe", "status": conflict_status, "body": conflict_json,
                             "db_revision_after": d_conf_after["revision"], "db_status_after": d_conf_after["review_status"],
                             "db_review_count_after": d_conf_after.get("review_count"), "db_notes_same": d_conf_after["payload"].get("notes") == REJECT_REASON,
                             "db_reviews": db_after_conflict["reviews"]}
            report["steps"].append(conflict_step)
            check("conflict.stale_revision_409_refused_without_overwrite",
                  bool(conflict_status == 409 and "revision conflict" in json.dumps(conflict_json, ensure_ascii=False).lower()
                       and d_conf_after["revision"] == 4 and d_conf_after["review_status"] == "rejected"
                       and d_conf_after["payload"].get("notes") == REJECT_REASON and d_conf_after.get("review_count") == 4
                       and db_after_conflict["reviews"] == 57),
                  conflict_step)

            report["final_state"] = brief(state())
            browser.close()
    except Exception:
        report["fatal"] = traceback.format_exc()

    # ---------------------------------------------------------- final DB + safety + browser assertions
    db_after = db_counts(db)
    report["db_after"] = db_after
    prod_after = prod_state()
    report["prod_db_sha256_after"] = prod_after["sha256"]
    report["prod_db_state_after"] = prod_after
    report["prod_db_unchanged"] = prod_after["sha256"] == prod_before["sha256"] and prod_after["size"] == prod_before["size"]
    if report.get("iso_db_sha256_before"):
        report["iso_db_sha256_after"] = sha256_file(db)

    check("safety.production_db_unchanged",
          prod_after["sha256"] == prod_before["sha256"] and prod_after["size"] == prod_before["size"],
          {"before": {"sha256": prod_before["sha256"], "size": prod_before["size"]}, "after": {"sha256": prod_after["sha256"], "size": prod_after["size"]}})
    if report.get("iso_db_sha256_before"):
        check("safety.isolated_db_changed_by_chain", report["iso_db_sha256_after"] != report["iso_db_sha256_before"],
              {"before": report["iso_db_sha256_before"], "after": report["iso_db_sha256_after"]})
    check("db.reviews_increased_by_exactly_8",
          db_after["reviews"] == report["db_before"]["reviews"] + 8,
          {"before": report["db_before"], "after": db_after})
    n_total = report["filtered_order"]["count"]
    expected_statuses = {"draft": n_total - 2, "human_confirmed": 1, "rejected": 1}
    check("db.final_status_distribution",
          db_after["reactions"] == n_total and db_after["statuses"] == expected_statuses,
          {"expected": expected_statuses, "actual": db_after})
    dec_expected = dict(report["db_before"].get("decisions") or {})
    for _k, _n in {"draft_edit": 4, "confirm": 1, "needs_fix": 1, "reextract": 1, "reject": 1}.items():
        dec_expected[_k] = dec_expected.get(_k, 0) + _n
    check("db.decision_counts_match_expected_chain", db_after.get("decisions") == dec_expected,
          {"expected": dec_expected, "actual": db_after.get("decisions")})
    check("browser.no_console_errors", not report["console_errors"], report["console_errors"])
    check("browser.no_failed_requests", not report["failed_requests"], report["failed_requests"])
    check("browser.no_http_errors", not report["http_errors"], report["http_errors"])
    post_urls = [p["url"] for p in report["post_requests"]]
    review_posts = [u for u in post_urls if u.endswith("/api/apply-review-patch")]
    check("browser.all_posts_stayed_on_isolated_base", all(u.startswith(base + "/") for u in post_urls),
          {"base": base, "post_count": len(post_urls), "non_base": [u for u in post_urls if not u.startswith(base + "/")]})
    check("browser.exactly_8_review_patch_posts", len(review_posts) == 8,
          {"review_patch_posts": len(review_posts), "post_count": len(post_urls)})
    if report["fatal"]:
        check("browser.flow_completed", False, report["fatal"].splitlines()[-5:])

    failed = [c["name"] for c in report["checks"] if not c["ok"]]
    report["failed_checks"] = failed
    report["chain_ok"] = (report["fatal"] is None and not failed)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": report["chain_ok"], "out": str(out), "fatal": bool(report["fatal"]), "failed_checks": failed,
                      "db_before": report["db_before"], "db_after": report["db_after"],
                      "steps": [s["step"] for s in report["steps"]],
                      "screenshots": len(report["screenshots"])}, ensure_ascii=False, indent=2))
    if not report["chain_ok"]:
        details = [c for c in report["checks"] if not c["ok"]]
        raise AssertionError("isolated v4 chain failed: " + ", ".join(failed) + ("\n" + report["fatal"] if report["fatal"] else "") + "\n" + json.dumps(details, ensure_ascii=False)[:8000])
    return 0


if __name__ == "__main__":
    sys.exit(main())
