"""Regression guards for ChemEx ?embed=panel pure reaction panel mode.

Contract: _scratch/redesign_contract.md section 3 (task-4).
Source/HTTP assertions only; the behavioural checks (hidden chrome, 800px
overflow, typography floor, postMessage bridge, evidence jumps and the
zero-reaction paper empty state) are exercised by the Playwright probe
_scratch/chemex_embed_probe.py against the guarded 8765 server.

Live HTTP tests skip cleanly when 127.0.0.1:8765 is not running. Counts are
read from the live /api/workbench response and never hard-coded.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "chemex" / "workbench" / "static"
BASE = "http://127.0.0.1:8765"
W440 = "W4401793206"
W217 = "W2176528826"
W291 = "W2916934470"


def _read(rel: str) -> str:
    from chemex.workbench.assets import asset_text
    return asset_text(rel)


def _http_get(path: str, timeout: float = 4.0) -> tuple[int, str, str]:
    req = urllib.request.Request(BASE + path, headers={"User-Agent": "chemex-embed-test/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("Content-Type", "") if exc.headers else "", exc.read().decode("utf-8", "replace")


def _server_available() -> bool:
    try:
        with urllib.request.urlopen(BASE + "/api/workbench", timeout=2.0) as resp:
            return resp.status == 200
    except Exception:
        return False


LIVE = _server_available()
needs_server = pytest.mark.skipif(not LIVE, reason="ChemEx server 127.0.0.1:8765 is not running")


# --------------------------------------------------------------------------- HTML
def test_embed_class_is_marked_inline_in_head_before_stylesheets():
    html = _read("workbench.html")
    head = html[: html.index("</head>")]
    marker = head.find("cx-embed-panel")
    assert marker > 0, "embed marker must be set inside <head> to avoid a first-paint flash"
    assert "classList.add('cx-embed-panel')" in head
    assert "new URLSearchParams(location.search).get('embed') === 'panel'" in head
    assert head.find("classList.add('cx-embed-panel')") < head.find("/static/workbench.css")
    # The marker lives in exactly one early inline script in the HTML (app.js reads the class too).
    assert html.count("cx-embed-panel") == 1


def test_embed_bar_markup_and_testids_live_inside_review_panel():
    html = _read("workbench.html")
    rp = html.index('id="reviewPanel"')
    bar = html.index('id="embedBar"')
    actionbar = html.index('class="cx-actionbar"', rp)
    assert rp < bar < actionbar, "embed bar must be the first child of #reviewPanel, before the actionbar"
    div_start = html.rfind("<div", rp, bar)
    assert div_start > 0
    block = html[div_start:actionbar]
    assert "cx-embed-bar" in block and 'data-testid="embed-bar"' in block
    for token in (
        'id="embedPaperLabel"', 'data-testid="embed-paper-label"',
        'id="embedProgress"', 'data-testid="embed-progress"',
        'id="embedPrev"', 'data-testid="embed-prev"',
        'id="embedNext"', 'data-testid="embed-next"',
    ):
        assert token in block, token
    assert "data-testid=\"embed-prev\"" in block and "‹" in block
    assert "data-testid=\"embed-next\"" in block and "›" in block
    # The bar is hidden by CSS in standalone mode (not via a hidden attribute that would also hide it in embed).
    tag = re.search(r"<div id=\"embedBar\"[^>]*>", block).group(0)
    assert " hidden" not in tag


# --------------------------------------------------------------------------- CSS
def _embed_css() -> str:
    css = _read("workbench.css")
    marker = "/* Embed panel mode (?embed=panel)"
    assert marker in css, "embed CSS section missing from unified workbench.css"
    end = css.find("/* ===== WORKBENCH v4 layer", css.index(marker))
    return css[css.index(marker): end if end != -1 else len(css)]


def test_embed_css_hides_chrome_and_forces_single_full_width_column():
    css = _embed_css()
    assert ".cx-embed-bar { display: none; }" in css
    for sel in ("html.cx-embed-panel .cx-globalbar", "html.cx-embed-panel #pdfPanel", "html.cx-embed-panel #splitHandle"):
        assert sel in css, sel
    hide_rule = css[css.index("html.cx-embed-panel .cx-globalbar,"):]
    hide_rule = hide_rule[: hide_rule.index("}") + 1]
    assert "display: none !important" in hide_rule
    assert "grid-template-columns: minmax(0, 1fr)" in css
    assert "html.cx-embed-panel #reviewPanel.cx-review-panel" in css
    rp_rule = css[css.index("html.cx-embed-panel #reviewPanel.cx-review-panel"):]
    rp_rule = rp_rule[: rp_rule.index("}") + 1]
    assert "width: 100%" in rp_rule and "height: 100%" in rp_rule
    bar_rule = css[css.index("html.cx-embed-panel .cx-embed-bar {"):]
    bar_rule = bar_rule[: bar_rule.index("}") + 1]
    assert "display: flex" in bar_rule and "height: 46px" in bar_rule
    # <=820px v3/v4 rules assume a scrolling standalone page; embed keeps a fixed panel.
    media = css[css.index("@media (max-width: 820px)"):]
    assert "html.cx-embed-panel .cx-app { height: 100dvh" in media
    assert "html.cx-embed-panel .cx-workspace { flex: 1 1 auto; display: grid; grid-template-columns: minmax(0, 1fr)" in media


def test_embed_css_typography_floor_pills_and_long_selectivity():
    css = _embed_css()
    assert "html.cx-embed-panel body { overflow: hidden;" in css
    assert re.search(r"\.cx-embed-paper-label \{ font-size: 13\.5px", css)
    assert re.search(r"\.cx-embed-progress \{ min-width: 58px; padding: 0 4px; text-align: center; font-size: 13px", css)
    assert re.search(r"\.cx-metric-label \{ font-size: 12\.5px", css)
    assert re.search(r"#conditionPills \.cx-pill \{ font-size: 14px", css)
    assert re.search(r"#conditionPills \.cx-pill-name \{ font-size: 14px", css)
    assert re.search(r"#conditionPills \.cx-pill-amount \{ font-size: 12px", css)
    assert re.search(r"#conditionPills \.cx-pill sub \{ font-size: 12px", css)
    evchip = css[css.index("html.cx-embed-panel #reviewPanel #evidenceChips .cx-ev-chip {"):]
    evchip = evchip[: evchip.index("}") + 1]
    assert "font-size: 13px" in evchip and "height: 32px" in evchip
    dockbtn = css[css.index("html.cx-embed-panel #reviewPanel .cx-dock-btn {"):]
    dockbtn = dockbtn[: dockbtn.index("}") + 1]
    assert "font-size: 13.5px" in dockbtn and "height: 38px" in dockbtn
    assert "html.cx-embed-panel #reviewPanel .cx-dock-btn kbd { font-size: 12px; }" in css
    assert "font-size: 12px !important" in css  # status pill beats v3's 11px !important
    # Long dr values (e.g. "single diastereomer (1H NMR)") wrap at body size instead of a clipped 24px run.
    assert re.search(r"\.cx-sel-display\.is-long \{[^}]*font-size: 13\.5px[^}]*white-space: normal", css)
    assert re.search(r"#fieldsForm \.cx-metric-selectivity\.has-long-dr \.cx-sel-field\[data-field=\"dr\"\] input \{ font-size: 13\.5px", css)
    # Every font-size declared in the embed section itself is >= 12px.
    sizes = [float(v) for v in re.findall(r"font-size:\s*([0-9.]+)px", css)]
    assert sizes, "no font-size declarations found in embed CSS"
    assert min(sizes) >= 12.0, f"embed CSS declares a font below 12px: {min(sizes)}"


def test_embed_css_dialog_overrides_and_stylesheet_validity():
    css = _embed_css()
    for rule in (
        "html.cx-embed-panel dialog .cx-modal-kicker { font-size: 12px",
        "html.cx-embed-panel dialog .cx-menu-head { font-size: 12.5px",
        "html.cx-embed-panel dialog .cx-menu-item { font-size: 13.5px",
        "html.cx-embed-panel dialog .cx-confirm-warning p { font-size: 13px",
        "html.cx-embed-panel dialog .cx-confirm-check { font-size: 13px",
        "html.cx-embed-panel dialog .cx-notes-hint { font-size: 12.5px",
        "html.cx-embed-panel dialog .cx-help-grid > div { font-size: 13px",
        "html.cx-embed-panel dialog .cx-structure-instructions { font-size: 12.5px",
        "html.cx-embed-panel dialog .cx-queue-rxn { font-size: 12px",
    ):
        assert rule in css, rule
    full = _read("workbench.css")
    assert not any(line.strip() == "+" for line in full.splitlines()), "stray patch '+' line in workbench-v3.css"
    assert full.count("{") == full.count("}"), "unbalanced braces in workbench-v3.css"
    # v4 loads after v3; embed selectors must carry html.cx-embed-panel so they win by specificity.
    assert full.count("html.cx-embed-panel") >= 80


# --------------------------------------------------------------------------- app.js
def test_app_embed_flag_routing_and_url_preservation():
    js = _read("js/app.js")
    assert "const EMBED_PANEL = (() => {" in js
    assert "document.documentElement.classList.contains('cx-embed-panel')" in js
    assert "new URLSearchParams(location.search).get('embed') === 'panel'" in js
    assert "const EMBED_DEFAULT_PAPER = 'W4401793206';" in js
    assert "if (EMBED_PANEL) params.set('embed', 'panel');" in js
    assert "Preserve unrelated host parameters" in js
    assert "const rawPaper = String(paperParam || pfRaw || '').trim();" in js
    # Embed accepts explicit zero-reaction paper ids and defaults bare ?embed=panel to W440.
    assert "if (!route.paperFilter && route.rawPaper) route.paperFilter = route.rawPaper;" in js
    assert "if (def) route.paperFilter = def;" in js
    # Standalone routing is still present.
    assert "params.set('pf', state.paperFilter)" in js and "params.set('rxn', state.currentId)" in js


def test_app_embed_state_load_paper_and_empty_state():
    js = _read("js/app.js")
    assert "embed: EMBED_PANEL," in js
    assert "embedPanel: EMBED_PANEL," in js
    assert "embedPaperId: EMBED_PANEL ? (state.embedPaperId || state.paperFilter || null) : null," in js
    assert "embedReady: EMBED_PANEL && state.ready," in js
    assert "lastJumpPdf: state.lastJumpPdf," in js
    assert "loadPaper: (paperId, options) => loadPaper(paperId, options)," in js
    assert "async function loadPaper(paperId, { paperTitle = '' } = {})" in js
    assert "title: '该文献暂无反应草稿'," in js
    assert "allowClear: false," in js
    assert "byId('clearFilters').hidden = !allowClear || EMBED_PANEL;" in js
    assert "Never widen the embed panel to the whole library" in js
    # load-paper always resets the status filter so the paper queue is complete.
    lp = js[js.index("async function loadPaper("):]
    lp = lp[: lp.index("async function onEmbedMessage(")]
    assert "state.statusFilter = 'all';" in lp
    assert "state.embedPaperId = pid;" in lp
    assert "if (!state.filtered.length) {" in lp and "return true;" in lp
    # Embed filters must not fall back to the full library.
    for guard in ("if (EMBED_PANEL) { renderFilters(); return; }", "nextVal === state.paperFilter", "if (EMBED_PANEL && state.paperFilter) state.embedPaperId = state.paperFilter;"):
        assert guard in js, guard


def test_app_embed_message_bridge_validates_source_and_ready():
    js = _read("js/app.js")
    assert "window.addEventListener('message', (event) => { void onEmbedMessage(event); });" in js
    assert "if (event.source !== window.parent) return;" in js
    for token in ("chemex:ready", "chemex:load-paper", "chemex:set-theme"):
        assert token in js, token
    assert "chemex:jump-pdf" in _read("js/pdf_viewer.js")
    assert "data.type === 'chemex:load-paper'" in js
    assert "data.type === 'chemex:set-theme'" in js
    assert "if (theme) applyTheme(theme, { persist: false });" in js
    assert "type: 'chemex:ready'," in js
    assert "window.parent.postMessage({" in js and "}, '*');" in js
    assert "notifyEmbedReady();" in js
    # Standalone never registers the bridge listener.
    bind = js[js.index("function bindEvents()"):]
    bind = bind[: bind.index("async function onPopState()")]
    assert "if (EMBED_PANEL) {\n    byId('embedPrev')" in bind
    assert "window.addEventListener('message'" in bind
    # Default embed paper is W440; ready is sent after initial route + pending paper.
    boot = js[js.index("async function boot()"): js.index("function getPublicState()")]
    assert "embed: EMBED_PANEL," in boot and "onJumpPdf:" in boot
    assert "await applyRouteFromUrl({ initial: true });" in boot
    assert "state.ready = true;" in boot
    assert "if (EMBED_PANEL && state.pendingEmbedPaper) {" in boot
    assert "notifyEmbedReady();" in boot
    # Standalone theme still persists; embed set-theme must not write localStorage.
    assert "if (persist) { try { localStorage.setItem('chemex.theme', state.theme); } catch { /* ignore */ } }" in js
    assert "applyTheme(theme, { persist: !EMBED_PANEL });" in js


# --------------------------------------------------------------------------- pdf_viewer.js
def test_pdf_viewer_embed_option_skips_pdfjs_and_builds_chips():
    js = _read("js/pdf_viewer.js")
    assert "embed = false, onJumpPdf = null" in js
    assert "this.embed = !!embed;" in js
    assert "this.onJumpPdf = typeof onJumpPdf === 'function' ? onJumpPdf : null;" in js
    assert "embed: this.embed," in js and "pdfLoaded: !!this._currentDoc," in js
    # setReaction builds evidence/chips then returns through the embed branch before any PDF.js call.
    setr = js[js.index("async setReaction("): js.index("async switchDocumentType(")]
    assert "if (this.embed) {" in setr
    assert setr.index("if (this.embed) {") < setr.index("await this._loadDocument(")
    assert "this._setSelectedEvidence(primary._id, { notify: false });" in setr
    assert "this._state.docId = String(primary.doc_id);" in setr
    assert "this._state.page = primary._page;" in setr
    assert "this._renderDocTabs();\n      this._updatePager();\n      return;" in setr
    # The embed guard in _loadDocument is the hard stop against PDF.js document requests.
    load = js[js.index("async _loadDocument("):]
    head = load[:1200]
    assert "if (this.embed) {" in head and "never fetch or render PDF pages" in head
    assert "this._getDocument(" in load  # standalone still uses PDF.js
    # Hover must be a no-op in embed: early return before any timer/evidence loading.
    hover = js[js.index("hoverEvidenceById(evidenceId, entering) {"):]
    hover = hover[: hover.index("scrollToPage(")]
    assert "if (this.embed) return;" in hover
    assert hover.index("if (this.embed) return;") < hover.index("const ev =")
    assert hover.index("if (this.embed) return;") < hover.index("_hoverTimer")
    # The standalone hover path is preserved (lazy-load on hover).
    assert "this._openEvidence(ev, { center: false, flash: true, hover: true })" in hover
    # Chip click routes to embed selection; standalone still calls local focus.
    assert "if (this.embed) { this._embedSelectEvidence(eid); return; }" in js
    assert "this.focusEvidenceById(eid, { center: true, flash: true });" in js
    assert "if (this.embed) { this._embedSelectEvidence(ev._id); return; }" in js
    assert "void this._openEvidence(ev, { center, flash });" in js
    for token in (
        "btn.dataset.docType = ev._docType === 'si' ? 'si' : 'main';",
        "btn.dataset.page = String(ev._page);",
        "btn.dataset.docId = String(ev.doc_id || '');",
        "btn.dataset.filename = String(doc.filename || doc.file_name || '');",
        "btn.dataset.reactionId = String(this._state.reactionId || '');",
        "btn.dataset.cat = ev._cat;",
    ):
        assert token in js, token


def test_pdf_viewer_embed_jump_payload_contract():
    js = _read("js/pdf_viewer.js")
    start = js.index("_embedJumpPayload(ev) {")
    body = js[start: js.index("_embedSelectEvidence(evidenceId) {")]
    assert "type: 'chemex:jump-pdf'," in body
    for field in ("paperId:", "docType,", "page: Number(ev._page) || 1,", "docId: String(ev.doc_id || ''),",
                  "filename: String(doc.filename || doc.file_name || ''),", "evidenceId: String(ev._id),", "reactionId:"):
        assert field in body, field
    assert "const doc = this._docsById.get(String(ev.doc_id)) || {};" in body
    assert "String(ev._docType || doc.doc_type || '').toLowerCase() === 'si' ? 'si' : 'main'" in body
    emit = js[js.index("_emitJumpPdf(ev) {"): js.index("_embedSelectEvidence(evidenceId) {")]
    assert "this.onJumpPdf?.(payload)" in emit
    assert "globalThis.parent || globalThis" in emit
    assert "target.postMessage(payload, '*')" in emit
    sel = js[js.index("_embedSelectEvidence(evidenceId) {"): js.index("_setSelectedEvidence(eid")]
    assert "this._setSelectedEvidence(ev._id, { notify: true });" in sel
    assert "this._state.docId = String(ev.doc_id || '');" in sel
    assert "this._state.docType = ev._docType;" in sel
    assert "this._state.page = ev._page;" in sel
    assert "this._emitJumpPdf(ev);" in sel
    # Embed-only title text; standalone keeps the pulse hint.
    assert "点击通知阅读器跳到" in js
    assert "悬停可在左栏脉冲定位" in js


# --------------------------------------------------------------------------- live HTTP
@needs_server
def test_http_serves_embed_markup_css_and_js():
    status, ctype, html = _http_get("/?embed=panel")
    assert status == 200 and "text/html" in ctype
    assert "cx-embed-panel" in html and 'id="embedBar"' in html and 'data-testid="embed-progress"' in html
    assert html.index("cx-embed-panel") < html.index("</head>")
    status, _, css = _http_get("/static/workbench.css")
    assert status == 200
    assert "html.cx-embed-panel .cx-globalbar" in css and "html.cx-embed-panel #reviewPanel.cx-review-panel" in css
    assert "html.cx-embed-panel #reviewPanel #evidenceChips .cx-ev-chip" in css
    assert not any(line.strip() == "+" for line in css.splitlines())
    # Legacy layer URLs are retired after the M1 single-stylesheet consolidation.
    assert _http_get("/static/workbench-v3.css")[0] == 404
    assert _http_get("/static/workbench-v4.css")[0] == 404
    status, _, app = _http_get("/static/js/app.js")
    assert status == 200 and "chemex:load-paper" in app and "embedPanel: EMBED_PANEL" in app and "loadPaper:" in app
    status, _, pdf = _http_get("/static/js/pdf_viewer.js")
    assert status == 200 and "chemex:jump-pdf" in pdf and "this.embed = !!embed" in pdf
    # A zero-reaction paper URL is still served the same embed shell (the app resolves the empty state).
    status, _, html291 = _http_get("/?embed=panel&paper=" + W291)
    assert status == 200 and "cx-embed-panel" in html291


@needs_server
def test_http_live_workbench_data_supports_embed_scenarios():
    status, _, body = _http_get("/api/workbench")
    assert status == 200
    wb = json.loads(body)
    reactions = wb.get("reactions") or []
    papers = {p["paper_id"]: p for p in wb.get("papers") or []}
    assert len(reactions) > 0, "live workbench queue is empty"
    assert W440 in papers, "live workbench must contain W440 for the default embed paper"
    counts = Counter(r["paper_id"] for r in reactions)
    assert papers[W440]["count"] == counts[W440]
    assert W217 in papers and papers[W217]["count"] == counts[W217]
    # Zero-reaction paper: absent from the reaction queue -> embed empty state is real.
    status, _, body291 = _http_get("/api/workbench?paper=" + W291)
    assert status == 200
    assert len((json.loads(body291).get("reactions") or [])) == 0, "W291 should still have no reactions for the empty-state test"
    # W440 evidence: SI p.6 yield + SI p.2 conditions (RXN-006458 in the current DB).
    w440_reactions = [r for r in reactions if r["paper_id"] == W440]
    assert w440_reactions, "W440 has no reactions"
    target = next((r for r in w440_reactions if r["reaction_id"] == "RXN-006458"), w440_reactions[0])
    status, _, body_rxn = _http_get("/api/reaction?rxn=" + target["reaction_id"])
    assert status == 200
    detail = json.loads(body_rxn)
    docs = {str(d["doc_id"]): d for d in detail.get("documents") or []}
    evs = detail.get("evidence") or []
    assert evs, "first W440 reaction has no evidence for chips/jump-pdf"
    for ev in evs:
        doc = docs[str(ev.get("doc_id"))]
        assert doc.get("filename"), "document needs a filename for chemex:jump-pdf"
        assert str(ev.get("doc_type") or doc.get("doc_type") or "").lower() in ("main", "si")
        assert int(ev.get("physical_page") or 0) >= 1
    if target["reaction_id"] == "RXN-006458":
        first_ev = evs[0]
        doc = docs[str(first_ev["doc_id"])]
        assert str(first_ev.get("doc_type") or doc.get("doc_type") or "").lower() == "si"
        assert int(first_ev.get("physical_page") or 0) == 6
        assert "yield" in str(first_ev.get("field_path") or "").lower()
        assert doc.get("filename", "").endswith(".pdf")
        si_docs = [d for d in docs.values() if d.get("doc_type") == "si"]
        assert any("cs4c03508_si_001.pdf" == d.get("filename") for d in si_docs), [
            d.get("filename") for d in si_docs
        ]
