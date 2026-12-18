"""Read-only real-data E2E verification for ChemEx Workbench v3.

Run against the loopback workbench (default http://127.0.0.1:8765):
    python chemex/scripts/verify_workbench_v2.py --out chemex/reports/workbench_v2_e2e.json

v3 contract checks: no #evidenceArea/#evidenceGrid/crop cards; evidence chips
live in #reviewDock > .cx-dock-evidence > #evidenceChips; #reviewDock is bottom
docked in #reviewPanel; resolved #schemeArea is clamp(230px, 32vh, 300px) and
unresolved is 64px; Bento metric values use 24-26px tabular numerals; semantic
condition pills carry no raw not_reported/unresolved text; #btnConfirm is the
only solid primary button in the right main screen. Everything here is
read-only: navigate, hover, click read-only chips/menus, open/close the
condition editor, and read DOM geometry. It never clicks a write action and
never edits a PDF.
"""
from __future__ import annotations
import argparse, hashlib, json, re, sqlite3, sys, time, traceback, urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright
import pymupdf

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
CASES = [
    {"reaction_id": "RXN-933201", "paper": "W4401793206", "short": "W440", "doc": "W4401793206-si", "page": 3, "total": 145, "active": "23", "overlay_count": 2, "progress": "77 / 81"},
    {"reaction_id": "RXN-507810", "paper": "W2176528826", "short": "W217", "doc": "W2176528826-si-3", "page": 5, "total": 9, "active": "124", "overlay_count": 1, "progress": "8 / 81"},
    {"reaction_id": "RXN-255982", "paper": "W4362736944", "short": "W436", "doc": "W4362736944-main", "page": 2, "total": 4, "active": "9", "overlay_count": 2, "progress": "32 / 81"},
]
TOTAL_EXPECTED = 81
RAW_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])(not_reported|unresolved)(?![A-Za-z0-9_])", re.IGNORECASE)
METRIC_SPECS = [
    {"id": "yieldValueInput", "min": 25.0, "max": 27.0, "target": "26px"},
    {"id": "eeInput", "min": 23.0, "max": 25.0, "target": "24px"},
    {"id": "drInput", "min": 23.0, "max": 25.0, "target": "24px"},
    {"id": "temperatureInput", "min": 25.0, "max": 27.0, "target": "26px"},
    {"id": "timeInput", "min": 25.0, "max": 27.0, "target": "26px"},
]
# v3 layout budgets at the 1440x900 verification viewport.
DOCK_BOTTOM_GAP_ALLOWED = (0.0, 16.0)        # CSS: margin-bottom 12px inside #reviewPanel
DOCK_BOTTOM_GAP_EXPECTED = 12.0
SCHEME_RESOLVED_ALLOWED = (230.0, 300.0)    # clamp(230px, 32vh, 300px) -> 288px at 900h
SCHEME_RESOLVED_AT_900 = 288.0
SCHEME_UNRESOLVED_ALLOWED = (60.0, 68.0)    # target 64px
PAGER_CENTER_TOLERANCE = 2.0

SNAPSHOT_JS = r"""
() => {
  const q = (s) => document.querySelector(s);
  const qa = (s) => [...document.querySelectorAll(s)];
  const rnd = (n) => Math.round(n * 100) / 100;
  const rect = (el) => {
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return {x: rnd(r.x), y: rnd(r.y), top: rnd(r.top), right: rnd(r.right), bottom: rnd(r.bottom), left: rnd(r.left), width: rnd(r.width), height: rnd(r.height)};
  };
  const css = (el) => {
    if (!el) return null;
    const s = getComputedStyle(el);
    return {fontSize: s.fontSize, fontWeight: s.fontWeight, fontVariantNumeric: s.fontVariantNumeric, fontFeatureSettings: s.fontFeatureSettings, color: s.color, backgroundColor: s.backgroundColor, backgroundImage: s.backgroundImage, borderColor: s.borderColor, opacity: s.opacity, visibility: s.visibility, display: s.display, position: s.position, pointerEvents: s.pointerEvents, boxShadow: s.boxShadow};
  };
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    const s = getComputedStyle(el);
    return s.display !== "none" && s.visibility !== "hidden" && parseFloat(s.opacity) > 0.05;
  };
  const chain = (el) => {
    const out = [];
    let cur = el;
    while (cur && cur !== document.body && out.length < 8) {
      out.push(cur.id ? "#" + cur.id : cur.tagName.toLowerCase());
      cur = cur.parentElement;
    }
    return out;
  };
  const panel = q("#reviewPanel");
  const dock = q("#reviewDock");
  const body = q("#reviewBody");
  const scheme = q("#schemeArea");
  const chipsHost = q("#evidenceChips");
  const grid = q("#metricsGrid");
  const progress = q("#progressText");
  const unresolved = q("#unresolvedCard");
  const gbar = q(".cx-globalbar");
  const pager = q(".cx-global-pager");
  const editor = q("#conditionEditor");
  const solventInput = q("#solventInput");
  const evidenceChips = qa(".cx-ev-chip[data-evidence-id]");
  const statusPill = q("#statusPill");
  const notesTa = q("#notesInput");
  const notesBtn = q("#notesToggle");
  const notesCard = q(".cx-notes-card");
  const listSummary = q("#listSummary");
  return {
    viewport: {w: innerWidth, h: innerHeight},
    url: location.href,
    title: document.title,
    state: window.__chemex ? window.__chemex.getState() : null,
    rects: {
      panel: rect(panel), body: rect(body), dock: rect(dock), scheme: rect(scheme), schemeCanvas: rect(q("#schemeCanvas")),
      unresolved: rect(unresolved), fields: rect(q("#fieldsArea")), metricsGrid: rect(grid), conditionPills: rect(q("#conditionPills")),
      conditionEditor: rect(editor), notes: rect(q(".cx-notes-card")), actionbar: rect(q("#reviewPanel .cx-actionbar")),
      globalbar: rect(gbar), pager: rect(pager), progress: rect(progress),
      evidenceChipsHost: rect(chipsHost), moreBtn: rect(q("#moreBtn")), btnSkip: rect(q("#btnSkip")), btnConfirm: rect(q("#btnConfirm")),
    },
    css: {
      panel: css(panel), body: css(body), dock: css(dock), scheme: css(scheme), unresolved: css(unresolved),
      conditionEditor: css(editor), solventInput: css(solventInput), progress: css(progress), pager: css(pager),
      moreBtn: css(q("#moreBtn")), btnSkip: css(q("#btnSkip")), btnConfirm: css(q("#btnConfirm")),
    },
    counts: {
      evidenceArea: qa("#evidenceArea").length,
      evidenceGrid: qa("#evidenceGrid").length,
      evidenceCards: qa(".cx-evidence-card").length,
      cropImgs: qa("#reviewPanel img").length,
      chips: qa("#evidenceChips .cx-ev-chip[data-evidence-id]").length,
      allChips: evidenceChips.length,
      schemeSvgs: qa("#schemeStage svg").length,
      reviewPanelButtons: panel ? qa("#reviewPanel button").length : 0,
      pills: qa("#conditionPills > *").length,
    },
    flags: {
      dockInPanel: !!(panel && dock && panel.contains(dock)),
      chipsHostInDock: !!(dock && chipsHost && dock.contains(chipsHost)),
      chipsHostChain: chain(chipsHost),
      chipsOutsideDock: evidenceChips.filter(c => !(dock && dock.contains(c))).length,
      unresolvedHidden: unresolved ? !!unresolved.hidden : null,
      unresolvedVisible: visible(unresolved),
      reviewBodyHidden: body ? !!body.hidden : null,
      editorHidden: editor ? !!editor.hidden : null,
      solventInputVisible: visible(solventInput),
      progressInPanel: !!(panel && progress && panel.contains(progress)),
      progressInGlobalbar: !!(gbar && progress && gbar.contains(progress)),
      schemeClasses: scheme ? scheme.className : null,
    },
    chips: evidenceChips.map(c => ({id: c.getAttribute("data-evidence-id"), text: (c.innerText || "").replace(/\s+/g, " ").trim(), inDock: !!(dock && dock.contains(c)), inHost: !!(chipsHost && chipsHost.contains(c)), active: c.classList.contains("is-active"), cat: c.dataset.cat || null, visible: visible(c), rect: rect(c)})),
    panelImgs: panel ? qa("#reviewPanel img").map(i => i.getAttribute("src") || "") : [],
    progress: {text: progress ? (progress.innerText || "").trim() : null, rect: rect(progress), inPanel: !!(panel && progress && panel.contains(progress)), inGlobalbar: !!(gbar && progress && gbar.contains(progress)), prevVisible: visible(q("#globalPrev")), nextVisible: visible(q("#globalNext")), pagerRect: rect(pager)},
    metrics: grid ? qa("#metricsGrid input, #metricsGrid select, #metricsGrid textarea").map(el => ({id: el.id || "", tag: el.tagName.toLowerCase(), value: el.value, visible: visible(el), insideGrid: grid.contains(el), rect: rect(el), ...css(el)})) : [],
    pills: qa("#conditionPills > *").map(el => ({id: el.id || "", field: el.dataset ? (el.dataset.pillField || null) : null, tag: el.tagName.toLowerCase(), cls: typeof el.className === "string" ? el.className : "", text: (el.innerText || "").replace(/\s+/g, " ").trim(), visible: visible(el), rect: rect(el), ...css(el)})),
    buttons: panel ? qa("#reviewPanel button").map(b => ({id: b.id || "", text: (b.innerText || "").replace(/\s+/g, " ").trim().slice(0, 80), cls: typeof b.className === "string" ? b.className : "", visible: visible(b), disabled: !!b.disabled, rect: rect(b), ...css(b)})) : [],
    panelText: panel ? (panel.innerText || "") : "",
    selectedOptions: panel ? qa("#reviewPanel select").filter(s => visible(s)).map(s => ({id: s.id || "", value: s.value, selectedText: s.options[s.selectedIndex] ? s.options[s.selectedIndex].textContent.trim() : ""})) : [],
    editor: {hidden: editor ? !!editor.hidden : null, visible: visible(editor), rect: rect(editor), solventValue: solventInput ? solventInput.value : null, solventVisible: visible(solventInput), solventRect: rect(solventInput), doneVisible: visible(q("#conditionDone")), addExpanded: q("#btnAddCondition") ? q("#btnAddCondition").getAttribute("aria-expanded") : null},
    dialogsOpen: qa("dialog[open]").map(d => d.id),
    activeElement: document.activeElement ? (document.activeElement.id || document.activeElement.tagName) : null,
    scheme: {classes: scheme ? scheme.className : null, rect: rect(scheme), svgs: qa("#schemeStage svg").length, unresolvedVisible: visible(unresolved), unresolvedHidden: unresolved ? !!unresolved.hidden : null},
    statusPill: {text: statusPill ? (statusPill.innerText || "").trim() : null, rect: rect(statusPill), visible: visible(statusPill), css: css(statusPill)},
    notes: {taRect: rect(notesTa), taHeight: notesTa ? Math.round(notesTa.getBoundingClientRect().height * 100) / 100 : null, scrollHeight: notesTa ? notesTa.scrollHeight : null, clientHeight: notesTa ? notesTa.clientHeight : null, valueLength: notesTa ? String(notesTa.value || "").length : null, toggleHidden: notesBtn ? !!notesBtn.hidden : null, toggleVisible: visible(notesBtn), toggleText: notesBtn ? (notesBtn.innerText || "").trim() : null, toggleExpanded: notesBtn ? notesBtn.getAttribute("aria-expanded") : null, cardExpanded: !!(notesCard && notesCard.classList.contains("is-expanded"))},
    listSummary: {text: listSummary ? (listSummary.innerText || "").trim() : null, visible: visible(listSummary), rect: rect(listSummary), css: css(listSummary)},
    aria: {moreBtn: q("#moreBtn") ? q("#moreBtn").getAttribute("aria-expanded") : null, queueBtn: q("#queueBtn") ? q("#queueBtn").getAttribute("aria-expanded") : null, notesToggle: notesBtn ? notesBtn.getAttribute("aria-expanded") : null},
    bodyScroll: body ? {top: body.scrollTop, scrollHeight: body.scrollHeight, clientHeight: body.clientHeight, overflowY: getComputedStyle(body).overflowY} : null,
    docMetrics: {scrollWidth: document.documentElement.scrollWidth, clientWidth: document.documentElement.clientWidth, scrollHeight: document.documentElement.scrollHeight, scrollY: window.scrollY, innerWidth: innerWidth, innerHeight: innerHeight},
  };
}
"""


def get_json(base: str, path: str) -> dict:
    with urllib.request.urlopen(base + path, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def file_digests(path: Path) -> dict:
    h256 = hashlib.sha256(); hmd5 = hashlib.md5()
    with path.open("rb") as fh:
        while True:
            block = fh.read(1024 * 1024)
            if not block:
                break
            h256.update(block); hmd5.update(block)
    return {"sha256": h256.hexdigest(), "md5": hmd5.hexdigest(), "size": path.stat().st_size}


def db_snapshot(db: Path) -> dict:
    conn = sqlite3.connect("file:" + str(db).replace("\\", "/") + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        return {
            "counts": {t: conn.execute("SELECT COUNT(*) FROM " + t).fetchone()[0] for t in ("documents", "reactions", "evidence", "reviews")},
            "statuses": {r[0]: r[1] for r in conn.execute("SELECT review_status, COUNT(*) FROM reactions GROUP BY review_status")},
            "target_revisions": {r["reaction_id"]: r["revision"] for r in conn.execute("SELECT reaction_id, revision FROM reactions WHERE reaction_id IN ('RXN-933201','RXN-507810','RXN-255982')")},
        }
    finally:
        conn.close()


def registered_docs(db: Path) -> list[dict]:
    conn = sqlite3.connect("file:" + str(db).replace("\\", "/") + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute("SELECT doc_id, paper_id, doc_type, source_path, document_sha256 FROM documents ORDER BY doc_id")]
    finally:
        conn.close()


def parse_rgba(value):
    if not value:
        return None
    m = re.match(r"rgba?\(([^)]+)\)", value.strip())
    if not m:
        return None
    parts = [p for p in re.split(r"[,\s/]+", m.group(1).strip()) if p]
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        return None
    if len(nums) < 3:
        return None
    return (nums[0], nums[1], nums[2], nums[3] if len(nums) > 3 else 1.0)


def is_solid_filled(button: dict, panel_bg) -> bool:
    """A visible button painted with an opaque, non-neutral fill (primary-like)."""
    bg = parse_rgba(button.get("backgroundColor"))
    if bg is None or bg[3] < 0.8:
        return False
    r, g, b, _a = bg
    if min(r, g, b) > 238:  # near-white or very light tint (pills, glass buttons)
        return False
    ref = parse_rgba(panel_bg) or (245.0, 245.0, 247.0, 1.0)
    dist = ((r - ref[0]) ** 2 + (g - ref[1]) ** 2 + (b - ref[2]) ** 2) ** 0.5
    return dist >= 45.0


def parse_px(value):
    try:
        return float(str(value).replace("px", "").strip())
    except (TypeError, ValueError):
        return None


def numeric_input_matches(actual: str, expected) -> bool:
    actual = str(actual or "").strip()
    if expected is None:
        return actual == ""
    if actual == "":
        return False
    try:
        return abs(float(actual) - float(expected)) < 1e-6
    except (TypeError, ValueError):
        return actual == str(expected)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8765")
    ap.add_argument("--data-dir", default="02_reactions")
    ap.add_argument("--out", default="chemex/reports/workbench_v2_e2e.json")
    ap.add_argument("--screenshots", default="chemex/reports/evidence")
    ap.add_argument("--chrome", default=CHROME)
    args = ap.parse_args()
    base = args.base.rstrip("/")
    root = Path(__file__).resolve().parents[2]
    data_dir = (root / args.data_dir).resolve()
    db = data_dir / "chemex.sqlite3"
    out = Path(args.out); out = out if out.is_absolute() else root / out
    shots = Path(args.screenshots); shots = shots if shots.is_absolute() else root / shots
    out.parent.mkdir(parents=True, exist_ok=True); shots.mkdir(parents=True, exist_ok=True)

    # 0. Read-only DB snapshot and before-hashes (all 15 registered PDFs).
    db_before = db_snapshot(db)
    docs = registered_docs(db)
    before = {d["doc_id"]: file_digests((root / d["source_path"]).resolve()) for d in docs}
    db_hash_ok = {d["doc_id"]: before[d["doc_id"]]["sha256"] == d["document_sha256"] for d in docs}
    report = {
        "schema": "chemex.workbench.v3.e2e/1",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "base": base, "data_dir": str(data_dir),
        "viewport": {"width": 1440, "height": 900},
        "cases": [], "checks": [], "fatal": None,
        "pdf_hashes": {"before": before, "db_sha256_matches_before": db_hash_ok},
        "db_before": db_before,
        "console_errors": [], "console_warnings": [], "failed_requests": [], "http_errors": [],
        "write_requests": [], "external_requests": [],
    }

    def check(name: str, ok: bool, detail=None) -> bool:
        report["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
        return bool(ok)

    opened_docs: set[str] = set()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=args.chrome, headless=True, args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
            page.on("pageerror", lambda e: report["console_errors"].append("pageerror: " + str(e)))
            page.on("console", lambda m: (report["console_errors"] if m.type == "error" else report["console_warnings"]).append("console." + m.type + ": " + m.text) if m.type in ("error", "warning") else None)
            page.on("requestfailed", lambda r: report["failed_requests"].append(r.method + " " + r.url + " " + str(r.failure)))
            page.on("response", lambda r: report["http_errors"].append({"status": r.status, "method": r.request.method, "url": r.url}) if r.status >= 400 else None)

            def on_request(r):
                if r.method not in ("GET", "HEAD"):
                    report["write_requests"].append({"method": r.method, "url": r.url})
                if not r.url.startswith(base) and not r.url.startswith(("data:", "blob:", "about:", "chrome:")):
                    report["external_requests"].append({"method": r.method, "url": r.url})

            page.on("request", on_request)

            def state():
                return page.evaluate("() => window.__chemex.getState()")

            def snapshot():
                return page.evaluate(SNAPSHOT_JS)

            def wait_current(rid: str):
                page.wait_for_function("""(rid) => {
                  const s = window.__chemex.getState();
                  return !!(s && !s.loading && !s.writing && s.currentId === rid && s.pane && s.pane.reactionId === rid);
                }""", arg=rid, timeout=45000)
                page.wait_for_timeout(420)

            def wait_loaded(case, active=None):
                active = active or case["active"]
                page.wait_for_function("""(c) => {
                  const s = window.__chemex.getState();
                  if (!s || !s.pane || s.loading || s.writing) return false;
                  if (s.currentId !== c.reaction_id || s.pane.reactionId !== c.reaction_id) return false;
                  if (s.pane.docId !== c.doc || s.pane.page !== c.page || s.evidenceActiveId !== c.active) return false;
                  const rendered = [...document.querySelectorAll(".cx-pdf-page.is-rendered")];
                  if (!rendered.some(e => e.dataset.page === String(c.page))) return false;
                  if (!document.querySelectorAll(".cx-text-layer span").length) return false;
                  return true;
                }""", arg={"reaction_id": case["reaction_id"], "doc": case["doc"], "page": case["page"], "active": active}, timeout=45000)
                # 0.22s scheme-height transition + breathing room for fonts/pills.
                page.wait_for_timeout(480)

            def geometry(case, evidence_id):
                info = page.evaluate("""(a) => {
                  const pageEl = document.querySelector('.cx-pdf-page[data-page="' + a.page + '"]');
                  const hl = pageEl ? pageEl.querySelector('.cx-pdf-highlight[data-evidence-id="' + a.ev + '"]') : null;
                  const shell = pageEl ? pageEl.getBoundingClientRect() : null;
                  const r = hl ? hl.getBoundingClientRect() : null;
                  return { pageFound: !!pageEl, highlightFound: !!hl,
                    shell: shell ? {w: shell.width, h: shell.height, x: shell.x, y: shell.y} : null,
                    highlight: r ? {x: r.x, y: r.y, w: r.width, h: r.height} : null,
                    style: hl ? {left: hl.style.left, top: hl.style.top, width: hl.style.width, height: hl.style.height} : null,
                    classes: hl ? hl.className : null, cat: hl ? hl.dataset.cat : null };
                }""", {"page": case["page"], "ev": evidence_id})
                detail = get_json(base, "/api/reaction?rxn=" + case["reaction_id"])
                ev = next(e for e in detail["evidence"] if str(e["evidence_id"]) == str(evidence_id))
                docrow = next(d for d in docs if d["doc_id"] == ev["doc_id"])
                pdf = pymupdf.open(str((root / docrow["source_path"]).resolve()))
                try:
                    pg = pdf[int(ev["physical_page"]) - 1]
                    W, H = pg.rect.width, pg.rect.height
                finally:
                    pdf.close()
                bbox = ev["bbox"]
                if isinstance(bbox, str):
                    bbox = json.loads(bbox)
                expected = {"x": bbox[0] / W, "y": bbox[1] / H, "w": (bbox[2] - bbox[0]) / W, "h": (bbox[3] - bbox[1]) / H}
                info["evidence_id"] = str(evidence_id); info["doc_id"] = ev["doc_id"]; info["page"] = ev["physical_page"]; info["bbox"] = bbox
                info["page_points"] = [W, H]; info["expected_norm"] = expected
                if info["shell"] and info["highlight"]:
                    s, h = info["shell"], info["highlight"]
                    actual = {"x": (h["x"] - s["x"]) / s["w"], "y": (h["y"] - s["y"]) / s["h"], "w": h["w"] / s["w"], "h": h["h"] / s["h"]}
                    info["actual_norm"] = actual
                    info["max_abs_error"] = max(abs(actual[k] - expected[k]) for k in expected)
                    info["aligned"] = info["max_abs_error"] <= 0.004
                else:
                    info["aligned"] = False
                return info

            def click_chip(expected):
                chip = page.locator('#reviewDock #evidenceChips .cx-ev-chip[data-evidence-id="' + str(expected["ev"]) + '"]')
                assert chip.count() == 1, "chip missing for evidence " + str(expected["ev"]) + ": count=" + str(chip.count())
                chip.click()
                page.wait_for_function("""(e) => {
                  const s = window.__chemex.getState();
                  if (!s || !s.pane || s.loading || s.writing) return false;
                  if (s.currentId !== e.rid || s.pane.docId !== e.doc || s.pane.page !== e.page || s.evidenceActiveId !== e.ev) return false;
                  return [...document.querySelectorAll(".cx-pdf-page.is-rendered")].some(x => x.dataset.page === String(e.page));
                }""", arg={"rid": expected["rid"], "doc": expected["doc"], "page": expected["page"], "ev": expected["ev"]}, timeout=45000)
                page.wait_for_timeout(120)
                flash = page.locator('.cx-pdf-highlight.is-flash[data-evidence-id="' + str(expected["ev"]) + '"]').count()
                page.wait_for_timeout(480)
                return flash

            # ---------------------------------------------------------- cases
            for ci, case in enumerate(CASES):
                rid = case["reaction_id"]
                if ci == 0:
                    page.goto(base + "/?rxn=" + rid, wait_until="domcontentloaded", timeout=45000)
                    page.evaluate("async () => { await window.__chemex.ready; }")
                else:
                    page.evaluate("async (rid) => { await window.__chemex.selectReaction(rid); }", rid)
                wait_loaded(case)
                page.evaluate("() => { const b = document.querySelector('#reviewBody'); if (b) b.scrollTop = 0; }")
                page.wait_for_timeout(140)
                st = state()
                snap = snapshot()
                detail = get_json(base, "/api/reaction?rxn=" + rid)
                ev_order = [str(e["evidence_id"]) for e in detail.get("evidence", [])]
                payload = detail.get("payload", {})
                opened_docs.add(st["pane"]["docId"])
                case_out = {
                    "reaction_id": rid, "paper": case["short"],
                    "initial": {
                        "state": {k: st[k] for k in ("currentId", "paperId", "revision", "reviewStatus", "stateKind", "stateLabel", "progress", "structureStatus", "structureSmiles", "evidenceActiveId", "evidenceCount", "flags", "filteredCount", "total", "dirty")},
                        "pane": st["pane"], "snapshot": snap,
                    },
                    "initial_geometry": geometry(case, case["active"]),
                    "expected_evidence_ids": ev_order,
                }
                case_out["initial"]["dom"] = {
                    "progressText": snap["progress"]["text"],
                    "statusLabel": st.get("stateLabel"),
                    "evidenceCards": snap["counts"]["evidenceCards"],
                    "evidenceChips": snap["counts"]["chips"],
                    "chipsHostChain": snap["flags"]["chipsHostChain"],
                    "chipsOutsideDock": snap["flags"]["chipsOutsideDock"],
                    "evidenceH": (snap["rects"].get("scheme") or {}).get("height"),
                }
                page.screenshot(path=str(shots / ("workbench_v3_" + rid + ".png")))

                # ---- v3 layout / contract checks per case
                no_old = (snap["counts"]["evidenceArea"] == 0 and snap["counts"]["evidenceGrid"] == 0 and snap["counts"]["evidenceCards"] == 0 and snap["counts"]["cropImgs"] == 0)
                check(rid + ".no_evidence_area_grid_cards", no_old, {"counts": snap["counts"], "panelImgs": snap["panelImgs"]})

                expected_pill = {"RXN-933201": "待审 · 机器补全", "RXN-507810": "待审 · 机器初稿", "RXN-255982": "待审 · 机器初稿"}[rid]
                sp = snap["statusPill"]
                check(rid + ".status_pill_visible_semantic", bool(sp["visible"] and sp["text"] == expected_pill), sp)

                nt = snap["notes"]
                if rid == "RXN-933201":
                    notes_base_ok = bool(abs((nt["taHeight"] or 0) - 82) <= 1 and (nt["scrollHeight"] or 0) > (nt["clientHeight"] or 0) + 2 and nt["toggleVisible"] and not nt["toggleHidden"] and nt["toggleText"] == "展开备注" and nt["toggleExpanded"] == "false")
                else:
                    notes_base_ok = bool(abs((nt["taHeight"] or 0) - 82) <= 1 and nt["toggleHidden"] and not nt["toggleVisible"] and (nt["scrollHeight"] or 0) <= (nt["clientHeight"] or 0) + 2)
                check(rid + ".notes_82px_toggle_only_when_overflow", notes_base_ok, nt)

                chip_ids = [c["id"] for c in snap["chips"]]
                chips_ok = (snap["counts"]["chips"] == len(ev_order) and snap["counts"]["chips"] > 0 and chip_ids == ev_order and snap["flags"]["chipsHostInDock"] and snap["flags"]["chipsOutsideDock"] == 0 and all(c["inDock"] and c["inHost"] for c in snap["chips"]) and snap["flags"]["dockInPanel"])
                check(rid + ".evidence_chips_in_dock", chips_ok, {"chipIds": chip_ids, "expected": ev_order, "hostChain": snap["flags"]["chipsHostChain"], "outsideDock": snap["flags"]["chipsOutsideDock"], "chips": [{"id": c["id"], "text": c["text"], "inDock": c["inDock"], "inHost": c["inHost"], "active": c["active"]} for c in snap["chips"]]})

                pr = snap["rects"]["panel"]; dr = snap["rects"]["dock"]
                gap = round(pr["bottom"] - dr["bottom"], 2) if pr and dr else None
                dock_ok = bool(pr and dr and snap["flags"]["dockInPanel"] and dr["width"] > 0 and dr["height"] > 0 and (DOCK_BOTTOM_GAP_ALLOWED[0] <= gap <= DOCK_BOTTOM_GAP_ALLOWED[1]) and dr["left"] >= pr["left"] - 1 and dr["right"] <= pr["right"] + 1 and dr["top"] >= pr["top"] and dr["bottom"] <= pr["bottom"] + 1)
                check(rid + ".review_dock_bottom_aligned", dock_ok, {"panelRect": pr, "dockRect": dr, "bottomGapPx": gap, "expectedGapApproxPx": DOCK_BOTTOM_GAP_EXPECTED, "dockCss": snap["css"]["dock"]})

                prog = snap["progress"]
                pager_ok = bool(prog["text"] == case["progress"] and not prog["inPanel"] and prog["inGlobalbar"] and prog["prevVisible"] and prog["nextVisible"] and prog["pagerRect"] and abs(((prog["pagerRect"]["left"] + prog["pagerRect"]["right"]) / 2.0) - (snap["viewport"]["w"] / 2.0)) <= PAGER_CENTER_TOLERANCE)
                pager_center_err = round(abs(((prog["pagerRect"]["left"] + prog["pagerRect"]["right"]) / 2.0) - (snap["viewport"]["w"] / 2.0)), 2) if prog["pagerRect"] else None
                check(rid + ".global_centered_pager", pager_ok, {"progressText": prog["text"], "expected": case["progress"], "inPanel": prog["inPanel"], "inGlobalbar": prog["inGlobalbar"], "pagerRect": prog["pagerRect"], "centerErrorPx": pager_center_err, "prevVisible": prog["prevVisible"], "nextVisible": prog["nextVisible"]})

                raw_hits = sorted(set(m.group(0) for m in RAW_TOKEN_RE.finditer(snap["panelText"] or "")))
                raw_opt_hits = sorted(set(m.group(0) for opt in snap["selectedOptions"] for m in RAW_TOKEN_RE.finditer(opt.get("selectedText") or "")))
                check(rid + ".no_raw_not_reported_unresolved", not raw_hits and not raw_opt_hits, {"panelTextHits": raw_hits, "selectedOptionHits": raw_opt_hits, "selectedOptions": snap["selectedOptions"], "panelTextLength": len(snap["panelText"] or "")})

                metrics_by_id = {m["id"]: m for m in snap["metrics"]}
                metric_rows = []; metric_ok = True
                for spec in METRIC_SPECS:
                    m = metrics_by_id.get(spec["id"])
                    if not m:
                        metric_ok = False; metric_rows.append({"id": spec["id"], "error": "missing"}); continue
                    fs = parse_px(m.get("fontSize"))
                    row = {"id": spec["id"], "value": m.get("value"), "fontSize": m.get("fontSize"), "fontWeight": m.get("fontWeight"), "fontVariantNumeric": m.get("fontVariantNumeric"), "fontFeatureSettings": m.get("fontFeatureSettings"), "visible": m.get("visible"), "insideGrid": m.get("insideGrid"), "rect": m.get("rect"), "target": spec["target"]}
                    row["ok"] = bool(m.get("visible") and m.get("insideGrid") and fs is not None and spec["min"] <= fs <= spec["max"] and "tabular-nums" in str(m.get("fontVariantNumeric") or ""))
                    metric_ok = metric_ok and row["ok"]
                    metric_rows.append(row)
                yv = metrics_by_id.get("yieldValueInput", {}).get("value")
                tv = metrics_by_id.get("temperatureInput", {}).get("value")
                hv = metrics_by_id.get("timeInput", {}).get("value")
                values_ok = (numeric_input_matches(yv, payload.get("yield_value")) and numeric_input_matches(tv, payload.get("temperature_c")) and numeric_input_matches(hv, payload.get("time_h")))
                check(rid + ".bento_metric_typography_24_26px_tabular", metric_ok, {"metrics": metric_rows})
                case_out["metric_values"] = {"yieldValueInput": yv, "temperatureInput": tv, "timeInput": hv, "expected": {"yield_value": payload.get("yield_value"), "temperature_c": payload.get("temperature_c"), "time_h": payload.get("time_h")}, "match": values_ok}
                check(rid + ".metric_values_match_payload", values_ok, case_out["metric_values"])

                pills = snap["pills"]
                pill_texts = [p["text"] for p in pills]
                pills_ok = bool(len(pills) >= 1 and all(p["visible"] and p["text"] for p in pills) and not any(RAW_TOKEN_RE.search(t or "") for t in pill_texts))
                if rid == "RXN-933201":
                    pills_ok = pills_ok and any("CH2Cl2" in t for t in pill_texts)
                if rid == "RXN-255982":
                    pills_ok = pills_ok and any("CH2Cl2" in t for t in pill_texts)
                check(rid + ".semantic_condition_pills", pills_ok, {"pills": [{"id": p["id"], "tag": p["tag"], "cls": p["cls"], "text": p["text"], "visible": p["visible"]} for p in pills]})

                sch = snap["scheme"]
                sh = sch["rect"]["height"] if sch["rect"] else None
                if rid in ("RXN-933201", "RXN-507810"):
                    scheme_ok = bool("is-unresolved" not in (sch["classes"] or "") and sh is not None and SCHEME_RESOLVED_ALLOWED[0] <= sh <= SCHEME_RESOLVED_ALLOWED[1] and abs(sh - SCHEME_RESOLVED_AT_900) <= 10 and sch["svgs"] >= 1 and not sch["unresolvedVisible"] and sch["unresolvedHidden"])
                    check(rid + ".resolved_scheme_area_approx_33vh", scheme_ok, {"schemeClasses": sch["classes"], "heightPx": sh, "expectedAt900Px": SCHEME_RESOLVED_AT_900, "allowed": SCHEME_RESOLVED_ALLOWED, "panelHeightPx": pr["height"] if pr else None, "panelShare": round(sh / pr["height"], 4) if (sh and pr and pr["height"]) else None, "schemeSvgs": sch["svgs"], "unresolvedVisible": sch["unresolvedVisible"], "unresolvedHidden": sch["unresolvedHidden"]})
                else:
                    scheme_ok = bool("is-unresolved" in (sch["classes"] or "") and sh is not None and SCHEME_UNRESOLVED_ALLOWED[0] <= sh <= SCHEME_UNRESOLVED_ALLOWED[1] and sch["unresolvedVisible"] and not sch["unresolvedHidden"] and sch["svgs"] == 0)
                    check(rid + ".unresolved_scheme_area_approx_64px", scheme_ok, {"schemeClasses": sch["classes"], "heightPx": sh, "allowed": SCHEME_UNRESOLVED_ALLOWED, "panelHeightPx": pr["height"] if pr else None, "panelShare": round(sh / pr["height"], 4) if (sh and pr and pr["height"]) else None, "schemeSvgs": sch["svgs"], "unresolvedVisible": sch["unresolvedVisible"], "unresolvedHidden": sch["unresolvedHidden"], "unresolvedText": (snap["panelText"] or "")[:0]})

                visible_buttons = [b for b in snap["buttons"] if b["visible"]]
                panel_bg = (snap["css"].get("panel") or {}).get("backgroundColor")
                solid_buttons = [b["id"] for b in visible_buttons if is_solid_filled(b, panel_bg)]
                primary_ok = bool(solid_buttons == ["btnConfirm"] and any(b["id"] == "btnConfirm" and not b["disabled"] for b in visible_buttons) and any(b["id"] == "btnSkip" and not b["disabled"] for b in visible_buttons))
                check(rid + ".single_solid_primary_btnConfirm", primary_ok, {"solidButtons": solid_buttons, "panelBg": panel_bg, "buttons": [{"id": b["id"], "text": b["text"], "visible": b["visible"], "disabled": b["disabled"], "backgroundColor": b["backgroundColor"], "color": b["color"], "opacity": b["opacity"], "cls": b["cls"]} for b in snap["buttons"]]})

                init_g = case_out["initial_geometry"]
                check(rid + ".initial_pane_state_and_geometry", bool(st["currentId"] == rid and st["pane"]["docId"] == case["doc"] and st["pane"]["page"] == case["page"] and st["evidenceActiveId"] == case["active"] and st["total"] == TOTAL_EXPECTED and len(st["filteredIds"]) == TOTAL_EXPECTED and init_g["aligned"]), {"pane": st["pane"], "evidenceActiveId": st["evidenceActiveId"], "geometry_max_abs_error": init_g.get("max_abs_error"), "aligned": init_g["aligned"]})

                # ---- notes "展开备注" toggle: only shown when the 82px textarea overflows
                if rid == "RXN-933201":
                    page.locator("#notesToggle").click()
                    page.wait_for_function("""() => { const b = document.querySelector("#notesToggle"); const t = document.querySelector("#notesInput"); return !!(b && b.getAttribute("aria-expanded") === "true" && t && t.getBoundingClientRect().height > 100); }""", timeout=3000)
                    page.wait_for_timeout(380)
                    snap_exp = snapshot()
                    page.screenshot(path=str(shots / "workbench_v3_notes_expanded.png"))
                    page.locator("#notesToggle").click()
                    page.wait_for_function("""() => { const b = document.querySelector("#notesToggle"); return !!(b && b.getAttribute("aria-expanded") === "false"); }""", timeout=3000)
                    page.wait_for_timeout(380)
                    snap_col = snapshot()
                    page.evaluate("() => { const b = document.querySelector('#reviewBody'); if (b) b.scrollTop = 0; }")
                    page.wait_for_timeout(140)
                    ne = snap_exp["notes"]; nc = snap_col["notes"]
                    notes_toggle_ok = bool(ne["toggleExpanded"] == "true" and ne["cardExpanded"] and ne["toggleText"] == "收起备注" and ne["toggleVisible"] and ne["taHeight"] is not None and ne["taHeight"] > 100 and nc["toggleExpanded"] == "false" and not nc["cardExpanded"] and nc["toggleText"] == "展开备注" and nc["toggleVisible"] and abs((nc["taHeight"] or 0) - 82) <= 1 and ne["valueLength"] == nt["valueLength"] and nc["valueLength"] == nt["valueLength"])
                    case_out["notes_toggle"] = {"before": nt, "expanded": ne, "collapsed": nc}
                    check(rid + ".notes_expand_collapse_toggle", notes_toggle_ok, case_out["notes_toggle"])

                # ---- evidence chips interactions
                if rid == "RXN-933201":
                    f = click_chip({"rid": rid, "doc": "W4401793206-si", "page": 2, "ev": "24"})
                    st2 = state(); opened_docs.add(st2["pane"]["docId"])
                    g = geometry({"reaction_id": rid, "page": 2}, "24")
                    case_out["evidence_click"] = {"chip": "SI p.2 · conditions", "ev": "24", "doc": st2["pane"]["docId"], "page": st2["pane"]["page"], "active": st2["evidenceActiveId"], "flash_count": f, "geometry": g}
                    check(rid + ".chip_click_scroll_flash_geometry", bool(f >= 1 and g["aligned"] and st2["evidenceActiveId"] == "24" and st2["pane"]["docId"] == "W4401793206-si" and st2["pane"]["page"] == 2), {"flash_count": f, "aligned": g["aligned"], "max_abs_error": g.get("max_abs_error"), "pane": st2["pane"], "active": st2["evidenceActiveId"]})
                elif rid == "RXN-507810":
                    f = click_chip({"rid": rid, "doc": "W2176528826-si-2", "page": 2, "ev": "123"})
                    st2 = state(); opened_docs.add(st2["pane"]["docId"])
                    g = geometry({"reaction_id": rid, "page": 2}, "123")
                    case_out["evidence_click"] = {"chip": "SI p.2 · structure", "ev": "123", "doc": st2["pane"]["docId"], "page": st2["pane"]["page"], "active": st2["evidenceActiveId"], "flash_count": f, "geometry": g}
                    check(rid + ".chip_click_scroll_flash_geometry", bool(f >= 1 and g["aligned"] and st2["evidenceActiveId"] == "123" and st2["pane"]["docId"] == "W2176528826-si-2" and st2["pane"]["page"] == 2), {"flash_count": f, "aligned": g["aligned"], "max_abs_error": g.get("max_abs_error"), "pane": st2["pane"], "active": st2["evidenceActiveId"]})
                else:
                    hover_chip = page.locator('#reviewDock #evidenceChips .cx-ev-chip[data-evidence-id="10"]')
                    assert hover_chip.count() == 1, "hover chip ev10 missing"
                    hover_chip.hover()
                    page.wait_for_function("""() => {
                      const s = window.__chemex.getState();
                      return !!(s.pane && s.pane.docId === "W4362736944-si" && s.pane.page === 15 && s.evidenceActiveId === "10");
                    }""", timeout=45000)
                    page.wait_for_function("""() => document.querySelectorAll('.cx-pdf-highlight.is-hover[data-evidence-id="10"]').length >= 1""", timeout=5000)
                    hover_hls = page.locator('.cx-pdf-highlight.is-hover[data-evidence-id="10"]').count()
                    hover_state = state(); opened_docs.add(hover_state["pane"]["docId"])
                    page.screenshot(path=str(shots / ("workbench_v3_" + rid + "_hover.png")))
                    page.mouse.move(520, 430)
                    page.wait_for_function("""() => document.querySelectorAll(".cx-pdf-highlight.is-hover").length === 0""", timeout=5000)
                    hover_after_leave = page.locator(".cx-pdf-highlight.is-hover").count()
                    f0 = click_chip({"rid": rid, "doc": "W4362736944-main", "page": 2, "ev": "9"})
                    f1 = click_chip({"rid": rid, "doc": "W4362736944-si", "page": 15, "ev": "10"})
                    st2 = state(); opened_docs.add(st2["pane"]["docId"])
                    g = geometry({"reaction_id": rid, "page": 15}, "10")
                    case_out["evidence_hover"] = {"chip": "SI p.15 · conditions", "ev": "10", "doc": "W4362736944-si", "page": 15, "active": "10", "hover_highlight_count": hover_hls, "hover_after_leave": hover_after_leave, "hover_state_pane": {"docId": hover_state["pane"]["docId"], "page": hover_state["pane"]["page"], "evidenceActiveId": hover_state["evidenceActiveId"]}}
                    case_out["evidence_click"] = {"chip": "SI p.15 · conditions", "ev": "10", "doc": st2["pane"]["docId"], "page": st2["pane"]["page"], "active": st2["evidenceActiveId"], "flash_count": f1, "geometry": g, "return_main_flash_count": f0}
                    check(rid + ".chip_hover_pulses_then_clears", bool(hover_hls == 1 and hover_after_leave == 0 and hover_state["pane"]["docId"] == "W4362736944-si" and hover_state["pane"]["page"] == 15 and hover_state["evidenceActiveId"] == "10"), case_out["evidence_hover"])
                    check(rid + ".chip_click_scroll_flash_geometry", bool(f0 >= 1 and f1 >= 1 and g["aligned"] and st2["evidenceActiveId"] == "10" and st2["pane"]["docId"] == "W4362736944-si" and st2["pane"]["page"] == 15), {"flash_count": f1, "return_main_flash_count": f0, "aligned": g["aligned"], "max_abs_error": g.get("max_abs_error"), "pane": st2["pane"], "active": st2["evidenceActiveId"]})

                # ---- condition editor: solvent pill / add-condition opens #conditionEditor with #solventInput, no write
                if rid == "RXN-933201":
                    solvent_pill = page.locator('#conditionPills [data-pill-field="solvent"]')
                    opened_via = None
                    if solvent_pill.count() and solvent_pill.first.is_visible():
                        solvent_pill.first.click(); opened_via = '#conditionPills [data-pill-field="solvent"]'
                    elif page.locator("#solventPill").count() and page.locator("#solventPill").first.is_visible():
                        page.locator("#solventPill").first.click(); opened_via = "#solventPill"
                    else:
                        page.locator("#btnAddCondition").click(); opened_via = "#btnAddCondition"
                    page.wait_for_function("""() => {
                      const e = document.querySelector("#conditionEditor"); const i = document.querySelector("#solventInput");
                      if (!e || !i) return false;
                      const r = i.getBoundingClientRect(); const es = getComputedStyle(e);
                      return !e.hidden && es.display !== "none" && es.visibility !== "hidden" && r.width > 0 && r.height > 0;
                    }""", timeout=5000)
                    page.wait_for_timeout(250)
                    snap_ed = snapshot()
                    page.screenshot(path=str(shots / "workbench_v3_condition_editor.png"))
                    solvent_value = snap_ed["editor"]["solventValue"]
                    focused = page.evaluate("() => document.activeElement ? (document.activeElement.id || document.activeElement.tagName) : null")
                    closed = False
                    if snap_ed["editor"]["doneVisible"]:
                        page.locator("#conditionDone").click(); page.wait_for_timeout(280); closed = True
                    if not closed:
                        page.keyboard.press("Escape"); page.wait_for_timeout(280)
                    snap_after_ed = snapshot()
                    editor_closed = bool(snap_after_ed["flags"]["editorHidden"] or not snap_after_ed["flags"]["solventInputVisible"])
                    ed_ok = bool(opened_via and snap_ed["editor"]["visible"] and snap_ed["editor"]["solventVisible"] and solvent_value == "CH2Cl2" and editor_closed and not state()["dirty"])
                    case_out["condition_editor"] = {"openedVia": opened_via, "editorVisible": snap_ed["editor"]["visible"], "solventInputVisible": snap_ed["editor"]["solventVisible"], "solventValue": solvent_value, "activeElementAfterOpen": focused, "closed": editor_closed, "dirtyAfter": state()["dirty"]}
                    check(rid + ".condition_editor_opens_with_solvent_and_closes_readonly", ed_ok, case_out["condition_editor"])

                report["cases"].append(case_out)

            # ------------------------------------------------------ pager nav (read-only)
            pre_pager = state()
            filtered = list(pre_pager["filteredIds"])
            cur_idx = filtered.index(pre_pager["currentId"])
            assert cur_idx + 1 < len(filtered) and cur_idx - 1 >= 0
            next_id = filtered[cur_idx + 1]; prev_id = filtered[cur_idx - 1]
            page.locator("#globalNext").click()
            wait_current(next_id)
            st_next = state()
            snap_next = snapshot()
            page.locator("#globalPrev").click()
            wait_current(pre_pager["currentId"])
            st_back = state()
            snap_back = snapshot()
            pager_check = {
                "fromId": pre_pager["currentId"], "fromProgress": f"{cur_idx + 1} / {len(filtered)}",
                "nextExpected": next_id, "nextActual": st_next["currentId"], "nextProgressText": snap_next["progress"]["text"], "nextProgressExpected": f"{cur_idx + 2} / {len(filtered)}",
                "prevExpected": prev_id, "backActual": st_back["currentId"], "backProgressText": snap_back["progress"]["text"], "backProgressExpected": f"{cur_idx + 1} / {len(filtered)}",
            }
            report["pager_check"] = pager_check
            check("pager.globalNext_globalPrev_navigation", bool(pager_check["nextActual"] == next_id and pager_check["nextProgressText"] == pager_check["nextProgressExpected"] and pager_check["backActual"] == pre_pager["currentId"] and pager_check["backProgressText"] == pager_check["backProgressExpected"]), pager_check)

            # ------------------------------------------------------ queue dialog (read-only)
            page.locator("#queueBtn").click()
            page.wait_for_function("""() => { const d = document.querySelector("#queueDialog"); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(450)
            queue = page.evaluate("""() => {
              const d = document.querySelector("#queueDialog");
              const list = d.querySelector("#queueList");
              const rows = list ? [...list.querySelectorAll(".cx-queue-item, button, [role=button], li, a")] : [];
              const meta = d.querySelector("#queueMeta"); const title = d.querySelector("#queueDialogTitle");
              const qbtn = document.querySelector("#queueBtn");
              return {open: d.open, title: title ? title.innerText.trim() : null, meta: meta ? meta.innerText.trim() : null, listChildren: list ? list.children.length : 0, rowLike: rows.length, ariaExpandedOpen: qbtn ? qbtn.getAttribute("aria-expanded") : null, text: list ? list.innerText.slice(0, 600) : ""};
            }""")
            page.screenshot(path=str(shots / "workbench_v3_queue_dialog.png"))
            page.keyboard.press("Escape")
            page.wait_for_function("""() => { const d = document.querySelector("#queueDialog"); return !!(d && !d.open); }""", timeout=5000)
            page.wait_for_function("""() => document.querySelector('#queueBtn').getAttribute('aria-expanded') === 'false'""", timeout=3000)
            queue["closedByEsc"] = True
            queue["ariaExpandedAfterClose"] = page.evaluate("""() => document.querySelector("#queueBtn").getAttribute("aria-expanded")""")
            report["queue_dialog"] = queue
            check("queue.dialog_opens_lists_rows_and_closes", bool(queue["open"] and queue["rowLike"] >= 1 and queue["listChildren"] >= 1 and queue["closedByEsc"] and queue["ariaExpandedOpen"] == "true" and queue["ariaExpandedAfterClose"] == "false"), queue)

            # ------------------------------------------------------ overflow menu (read-only; inspect only)
            page.locator("#moreBtn").click()
            page.wait_for_function("""() => { const d = document.querySelector("#moreDialog"); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(350)
            menu = page.evaluate(r"""() => {
              const d = document.querySelector("#moreDialog"); const out = {};
              for (const id of ["btnSave", "btnNeedsFix", "btnReject", "rawJsonBtn", "reextractBtn", "resetDraftBtn"]) {
                const el = d.querySelector("#" + id); if (!el) { out[id] = null; continue; }
                const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
                out[id] = {text: (el.innerText || "").replace(/\s+/g, " ").trim(), disabled: !!el.disabled, visible: r.width > 0 && r.height > 0 && s.display !== "none" && s.visibility !== "hidden"};
              }
              const mbtn = document.querySelector("#moreBtn");
              return {open: d.open, items: out, ariaExpandedOpen: mbtn ? mbtn.getAttribute("aria-expanded") : null};
            }""")
            page.screenshot(path=str(shots / "workbench_v3_more_menu.png"))
            page.keyboard.press("Escape")
            page.wait_for_function("""() => { const d = document.querySelector("#moreDialog"); return !!(d && !d.open); }""", timeout=5000)
            page.wait_for_function("""() => document.querySelector('#moreBtn').getAttribute('aria-expanded') === 'false'""", timeout=3000)
            menu["closedByEsc"] = True
            menu["ariaExpandedAfterClose"] = page.evaluate("""() => document.querySelector("#moreBtn").getAttribute("aria-expanded")""")
            report["more_menu"] = menu
            core_menu = ["btnSave", "btnNeedsFix", "btnReject", "rawJsonBtn", "reextractBtn", "resetDraftBtn"]
            menu_ok = bool(menu["open"] and menu["closedByEsc"] and menu.get("ariaExpandedOpen") == "true" and menu.get("ariaExpandedAfterClose") == "false" and all(menu["items"].get(i) and menu["items"][i]["visible"] for i in core_menu) and all(menu["items"].get(i) and menu["items"][i]["visible"] and not menu["items"][i]["disabled"] for i in ("btnNeedsFix", "btnReject", "rawJsonBtn", "reextractBtn")))
            check("more.menu_actions_present_and_readonly_close", menu_ok, menu)

            # ------------------------------------------------------ responsive / dock / notes checks (read-only)
            responsive = {}

            # 1280/1360: listSummary must be visible (legacy rule hid it below 1380).
            page.set_viewport_size({"width": 1360, "height": 900}); page.wait_for_timeout(480)
            s1360 = snapshot()
            page.set_viewport_size({"width": 1280, "height": 900}); page.wait_for_timeout(480)
            s1280 = snapshot()
            page.screenshot(path=str(shots / "workbench_v3_1280_list_summary.png"))
            responsive["listSummary"] = {"1360": s1360["listSummary"], "1280": s1280["listSummary"], "dock1280": s1280["rects"]["dock"], "docMetrics1280": s1280["docMetrics"]}
            check("responsive.listSummary_visible_at_1280_1360", bool(s1360["listSummary"]["visible"] and s1360["listSummary"]["text"] == "筛选 81 / 81 条" and s1280["listSummary"]["visible"] and s1280["listSummary"]["text"] == "筛选 81 / 81 条"), responsive["listSummary"])

            # 1024x768: RXN-255982 has 4 evidence chips -> wrap into 2 rows inside a 76px dock.
            page.set_viewport_size({"width": 1024, "height": 768}); page.wait_for_timeout(500)
            page.evaluate("async () => { await window.__chemex.selectReaction('RXN-933201'); }")
            wait_current("RXN-933201")
            page.evaluate("async () => { await window.__chemex.selectReaction('RXN-255982'); }")
            wait_loaded(CASES[2])
            s1024 = snapshot()
            dock1024 = s1024["rects"]["dock"]; panel1024 = s1024["rects"]["panel"]; chips1024 = s1024["chips"]
            tops = sorted(set(round(c["rect"]["top"], 1) for c in chips1024 if c["rect"]))
            row_counts = {str(t): sum(1 for c in chips1024 if c["rect"] and abs(c["rect"]["top"] - t) < 0.6) for t in tops}
            all_in_dock = all(c["rect"] and c["inDock"] and c["rect"]["left"] >= dock1024["left"] - 1 and c["rect"]["right"] <= dock1024["right"] + 1 and c["rect"]["top"] >= dock1024["top"] - 1 and c["rect"]["bottom"] <= dock1024["bottom"] + 1 for c in chips1024)
            gap1024 = round(panel1024["bottom"] - dock1024["bottom"], 2) if panel1024 and dock1024 else None
            wrap_ok = bool(len(chips1024) == 4 and len(tops) == 2 and all_in_dock and s1024["flags"]["dockInPanel"] and s1024["flags"]["chipsHostInDock"] and 70 <= dock1024["height"] <= 84 and s1024["flags"]["chipsOutsideDock"] == 0 and gap1024 is not None and 0 <= gap1024 <= 16)
            responsive["1024"] = {"viewport": s1024["docMetrics"], "panel": panel1024, "dock": dock1024, "dockCss": s1024["css"]["dock"], "chipsHost": s1024["rects"]["evidenceChipsHost"], "chips": chips1024, "chipRows": len(tops), "rowTops": tops, "rowCounts": row_counts, "allChipsInsideDock": all_in_dock, "dockGapPx": gap1024, "bodyScroll": s1024["bodyScroll"], "listSummary": s1024["listSummary"]}
            page.screenshot(path=str(shots / "workbench_v3_1024_4chips.png"))
            check("responsive.1024_4chips_wrap_two_rows_in_76px_dock", wrap_ok, responsive["1024"])

            # Dock behavior at 1024: #reviewBody scrolls; the dock must stay pinned to the panel bottom.
            before_scroll = s1024
            page.evaluate("() => { const b = document.querySelector('#reviewBody'); b.scrollTop = b.scrollHeight; }")
            page.wait_for_timeout(380)
            after_scroll = snapshot()
            dock_pinned = bool(after_scroll["bodyScroll"]["top"] > before_scroll["bodyScroll"]["top"] and after_scroll["bodyScroll"]["scrollHeight"] > after_scroll["bodyScroll"]["clientHeight"] and abs(after_scroll["rects"]["dock"]["top"] - before_scroll["rects"]["dock"]["top"]) <= 1 and abs(after_scroll["rects"]["dock"]["bottom"] - before_scroll["rects"]["dock"]["bottom"]) <= 1 and after_scroll["flags"]["dockInPanel"])
            responsive["dock_body_scroll_1024"] = {"bodyScrollBefore": before_scroll["bodyScroll"], "bodyScrollAfter": after_scroll["bodyScroll"], "dockBefore": before_scroll["rects"]["dock"], "dockAfter": after_scroll["rects"]["dock"], "dockPositionCss": before_scroll["css"]["dock"]["position"], "panel": panel1024}
            page.screenshot(path=str(shots / "workbench_v3_1024_dock_scrolled.png"))
            check("dock.stays_pinned_while_reviewBody_scrolls_1024", dock_pinned, responsive["dock_body_scroll_1024"])

            # 820x900 single column: dock is the last element of the panel (static, not sticky in frozen CSS); must be reachable.
            page.set_viewport_size({"width": 820, "height": 900}); page.wait_for_timeout(500)
            page.evaluate("async () => { await window.__chemex.selectReaction('RXN-933201'); }")
            wait_current("RXN-933201")
            page.evaluate("async () => { await window.__chemex.selectReaction('RXN-255982'); }")
            wait_loaded(CASES[2])
            s820 = snapshot()
            page.evaluate("() => window.scrollTo(0, document.documentElement.scrollHeight)")
            page.wait_for_timeout(380)
            s820_scrolled = snapshot()
            page.screenshot(path=str(shots / "workbench_v3_820_single_column.png"))
            dock820b = s820["rects"]["dock"]; dock820a = s820_scrolled["rects"]["dock"]
            in_view_820 = bool(dock820a and dock820a["top"] >= 0 and dock820a["bottom"] <= 900 + 1)
            single_col_ok = bool(s820["flags"]["dockInPanel"] and dock820b and dock820b["width"] > 0 and s820["docMetrics"]["scrollWidth"] <= 820 + 1 and in_view_820 and s820_scrolled["docMetrics"]["scrollY"] > 0)
            responsive["820_single_column"] = {"viewport": s820["docMetrics"], "panel": s820["rects"]["panel"], "dock": dock820b, "dockAfterWindowScroll": dock820a, "dockPositionCss": s820["css"]["dock"]["position"], "scrollYAfter": s820_scrolled["docMetrics"]["scrollY"], "inViewportAfterScroll": in_view_820, "chips": s820["chips"]}
            check("responsive.820_single_column_dock_reachable_no_horizontal_overflow", single_col_ok, responsive["820_single_column"])

            report["responsive"] = responsive
            page.set_viewport_size({"width": 1440, "height": 900}); page.wait_for_timeout(250)

            report["final_url"] = page.url
            report["final_state"] = {k: state()[k] for k in ("currentId", "revision", "reviewStatus", "stateKind", "stateLabel", "dirty", "progress")}
            browser.close()
    except Exception:
        report["fatal"] = traceback.format_exc()

    # After: hashes, DB snapshot equality (even when the browser flow failed).
    after = {d["doc_id"]: file_digests((root / d["source_path"]).resolve()) for d in docs}
    report["pdf_hashes"]["after"] = after
    report["pdf_hashes"]["unchanged_all_registered"] = all(before[k] == after[k] for k in before)
    report["pdf_hashes"]["opened_doc_ids"] = sorted(opened_docs)
    report["pdf_hashes"]["opened_unchanged"] = all(before[k] == after[k] for k in opened_docs)
    report["pdf_hashes"]["opened_details"] = {k: {"before": before[k], "after": after[k], "recorded_sha256": next(d["document_sha256"] for d in docs if d["doc_id"] == k), "unchanged": before[k] == after[k], "matches_recorded": before[k]["sha256"] == next(d["document_sha256"] for d in docs if d["doc_id"] == k)} for k in sorted(opened_docs)}
    db_after = db_snapshot(db)
    report["db_after"] = db_after
    report["db_unchanged"] = db_before == db_after

    check("readonly.all_registered_pdfs_unchanged", report["pdf_hashes"]["unchanged_all_registered"], {"opened_doc_ids": sorted(opened_docs)})
    check("readonly.opened_pdfs_unchanged", report["pdf_hashes"]["opened_unchanged"], {"opened_doc_ids": sorted(opened_docs)})
    check("readonly.registered_pdf_sha256_matches_db", all(db_hash_ok.values()), db_hash_ok)
    check("readonly.db_unchanged", report["db_unchanged"], {"before": db_before, "after": db_after})
    check("readonly.no_write_requests", not report["write_requests"], report["write_requests"])
    check("readonly.no_external_requests", not report["external_requests"], report["external_requests"])
    check("browser.no_console_errors", not report["console_errors"], report["console_errors"])
    check("browser.no_failed_requests", not report["failed_requests"], report["failed_requests"])
    check("browser.no_http_errors", not report["http_errors"], report["http_errors"])
    if report["fatal"]:
        check("browser.flow_completed", False, report["fatal"].splitlines()[-3:])
    failed = [c["name"] for c in report["checks"] if not c["ok"]]
    report["failed_checks"] = failed
    report["ok"] = (report["fatal"] is None and not failed)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "ok": report["ok"], "out": str(out), "fatal": bool(report["fatal"]),
        "failed_checks": failed,
        "opened_pdf_unchanged": report["pdf_hashes"]["opened_unchanged"],
        "all_pdf_unchanged": report["pdf_hashes"]["unchanged_all_registered"], "db_unchanged": report["db_unchanged"],
        "write_requests": report["write_requests"],
        "cases": [{"reaction": c["reaction_id"], "pane": c["initial"]["pane"], "geom_err": c["initial_geometry"].get("max_abs_error"), "click_flash": c.get("evidence_click", {}).get("flash_count"), "dock_gap": None} for c in report["cases"]],
    }, ensure_ascii=False, indent=2))
    if not report["ok"]:
        details = [c for c in report["checks"] if not c["ok"]]
        raise AssertionError("read-only v3 E2E failed: " + ", ".join(failed) + ("\n" + report["fatal"] if report["fatal"] else "") + "\n" + json.dumps(details, ensure_ascii=False)[:6000])
    return 0


if __name__ == "__main__":
    sys.exit(main())
