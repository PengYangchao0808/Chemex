"""Read-only real-data E2E verification for ChemEx Workbench v4.

Run against the loopback workbench (default http://127.0.0.1:8765):
    python chemex/scripts/verify_workbench_v2.py --out chemex/reports/workbench_v4_e2e.json

v4 contract coverage (read-only):
  * topbar #currentId / #roleTag / #statusPill / #traceBtn (#traceDot amber) /
    #moreBtn; #tracePopover initially hidden, click + hover open, flag list and
    machine extraction log, Esc / outside click close, raw tokens stay off the
    main canvas while closed.
  * #metricsGrid 2-row 6-col bento: yield + selectivity row, then three
    always-visible scalar cards (temperature_c / time_h / scale_mmol) with
    placeholders for null; click-to-edit (.is-editing), focus + select, temp /
    time presets, Enter commit, Esc restore, Tab temperature -> time -> scale;
    click-to-edit ee / dr with visible .cx-sel-badge labels.
  * #conditionPills three role rows (catalyst / solvent / additive), 14px
    button pills with name + amount, inline row editor (no legacy
    #conditionEditor / #solventInput), + add button inline editor; Esc / cancel
    close without dirty state.
  * no notes card / notes toggle on the main canvas; #notesInput only in
    #notesDialog, opened via #moreBtn -> #notesMenuBtn, Esc closes.
  * #schemeArea flex-fills leftover height (>= 300px at 1440x900 for resolved
    cases, 64px for unresolved), last card sits next to the dock, no body or
    document scroll at 1440x900 and 1280x900, no horizontal overflow; 1024x768
    and 820x900 remain usable.
  * preserved checks: all three real reactions, centered global pager,
    evidence chip alignment + click/hover, DB byte hash + snapshot unchanged,
    all registered PDF hashes unchanged, zero console errors/warnings, zero
    non-GET requests, zero external requests, and the runtime-derived reaction count.

Everything here is read-only: navigate, hover, click read-only chips/menus,
open/close editors and dialogs, and read DOM geometry. It never clicks a write
action and never edits a PDF or the production database.
"""
from __future__ import annotations
import argparse, hashlib, json, re, sqlite3, sys, time, traceback, urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright
import pymupdf

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
CASES = [
    {"reaction_id": "RXN-933201", "paper": "W4401793206", "short": "W440", "doc": "W4401793206-si", "page": 3, "total": 145, "active": "23", "overlay_count": 2, "progress": None},
    {"reaction_id": "RXN-507810", "paper": "W2176528826", "short": "W217", "doc": "W2176528826-si-3", "page": 5, "total": 9, "active": "124", "overlay_count": 1, "progress": None},
    {"reaction_id": "RXN-255982", "paper": "W4362736944", "short": "W436", "doc": "W4362736944-main", "page": 2, "total": 4, "active": "9", "overlay_count": 2, "progress": None},
]
TOTAL_EXPECTED = None  # derived at runtime from /api/workbench (never hardcode the reaction count)
RAW_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])(not_reported|unresolved)(?![A-Za-z0-9_])", re.IGNORECASE)
STATUS_EXPECTED = {
    "RXN-933201": "待审 · 机器补全",
    "RXN-507810": "待审 · 机器初稿",
    "RXN-255982": "待审 · 机器初稿",
}
ROLE_LABELS = {
    "scope": "底物拓展", "scope_candidate": "候选底物", "candidate": "候选底物", "key_step": "关键步骤",
    "core_step": "核心步骤", "optimisation": "条件优化", "optimization": "条件优化",
}
SCALAR_SPECS = [
    {"field": "temperature_c", "input": "temperatureInput", "placeholder": "点击填写 °C", "unit": "°C", "presets": "tempPresets",
     "preset_values": ["r.t.", "0", "30", "reflux"], "preset_texts": ["r.t.", "0 °C", "30 °C", "reflux"]},
    {"field": "time_h", "input": "timeInput", "placeholder": "点击填写 h", "unit": "h", "presets": "timePresets",
     "preset_values": ["12", "24", "36", "overnight"], "preset_texts": ["12 h", "24 h", "36 h", "overnight"]},
    {"field": "scale_mmol", "input": "scaleInput", "placeholder": "点击填写 mmol", "unit": "mmol", "presets": None,
     "preset_values": [], "preset_texts": []},
]
ROW_GROUPS = ["catalyst", "solvent", "additive"]
ROW_LABELS = {"catalyst": "催化", "solvent": "溶剂", "additive": "添加/当量"}
ROW_CONTENT_933201 = {
    "catalyst": ["Fe(OTf)2", "(R,R)-DBFOX-Ph"],
    "solvent": ["CH2Cl2"],
    "additive": ["activated 4 Å MS", "nitrone 2"],
}
# Fragments of the app's flag descriptions. A trace popover can show the code
# token and/or the localized description; we accept either for each flag.
FLAG_HINT_FRAGMENTS = {
    "BOND_MAPPING_NOT_AVAILABLE": ["键映射", "BOND_MAPPING_NOT_AVAILABLE"],
    "ENTRY_TEMP_TIME_NOT_RESOLVED": ["温度 / 时间", "温度/时间", "ENTRY_TEMP_TIME_NOT_RESOLVED"],
    "PRODUCT_NAME_TO_SMILES_OPSIN": ["OPSIN", "PRODUCT_NAME_TO_SMILES_OPSIN"],
    "STRUCTURE_PRODUCT_ONLY_REACTANTS_UNRESOLVED": ["反应物未解析", "STRUCTURE_PRODUCT_ONLY_REACTANTS_UNRESOLVED"],
    "STRUCTURE_INCOMPLETE": ["不完整", "STRUCTURE_INCOMPLETE"],
    "STRUCTURE_NEEDS_REVIEW": ["结构需人工复核", "STRUCTURE_NEEDS_REVIEW"],
    "STRUCTURE_UNRESOLVED_NO_SMILES": ["Reaction SMILES", "STRUCTURE_UNRESOLVED_NO_SMILES"],
    "STRUCTURE_INVALID": ["RDKit", "STRUCTURE_INVALID"],
    "RING_ASSIGNMENT_AUTO_DERIVED": ["模板自动推导", "自动推导", "RING_ASSIGNMENT_AUTO_DERIVED"],
    "RING_ASSIGNMENT_NEEDS_REVIEW": ["环归属", "RING_ASSIGNMENT_NEEDS_REVIEW"],
    "RING_ASSIGNMENT_AMBIGUOUS": ["多个候选", "RING_ASSIGNMENT_AMBIGUOUS"],
    "REFLUX_TEMPERATURE_NOT_NUMERIC": ["回流温度", "REFLUX_TEMPERATURE_NOT_NUMERIC"],
    "CALCULATION_INPUT_INVALIDATED": ["下游计算", "CALCULATION_INPUT_INVALIDATED"],
    "EVIDENCE_UNVERIFIED": ["quote", "EVIDENCE_UNVERIFIED"],
    "EVIDENCE_PARTIAL_QUOTE": ["部分 quote", "EVIDENCE_PARTIAL_QUOTE"],
    "MISSING_TEMPERATURE": ["温度字段缺失", "MISSING_TEMPERATURE"],
    "MISSING_SOLVENT": ["溶剂字段缺失", "MISSING_SOLVENT"],
}
# v4 layout budgets at 1440x900.
DOCK_BOTTOM_GAP_ALLOWED = (0.0, 16.0)        # CSS: bottom gap requested ~12px
DOCK_BOTTOM_GAP_EXPECTED = 12.0
SCHEME_933201_ALLOWED = (300.0, 390.0)       # substantial canvas, clearly > v3 294px
SCHEME_RESOLVED_MIN = 300.0                  # flex-fill; 507810 has shorter content
SCHEME_RESOLVED_MAX = 460.0
SCHEME_UNRESOLVED_ALLOWED = (60.0, 68.0)     # target 64px
LAST_CARD_TO_DOCK_ALLOWED = (0.0, 16.0)      # "within about 12px of the dock"
PAGER_CENTER_TOLERANCE = 2.0
BENTO_NUMERIC_FONT_RANGE = (22.0, 28.0)      # recorded, checked for yield / ee / dr
SNAPSHOT_JS = r"""
() => {
  const q = (s) => document.querySelector(s);
  const qa = (s) => Array.from(document.querySelectorAll(s));
  const qall = (root, s) => root ? Array.from(root.querySelectorAll(s)) : [];
  const rnd = (n) => Math.round(n * 100) / 100;
  const rect = (el) => {
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return {x: rnd(r.x), y: rnd(r.y), top: rnd(r.top), right: rnd(r.right), bottom: rnd(r.bottom), left: rnd(r.left), width: rnd(r.width), height: rnd(r.height)};
  };
  const CSS_KEYS = ["fontSize", "fontWeight", "fontVariantNumeric", "fontFeatureSettings", "color", "backgroundColor", "backgroundImage", "borderColor", "borderTopColor", "borderBottomColor", "borderLeftColor", "borderWidth", "borderRadius", "opacity", "visibility", "display", "position", "pointerEvents", "boxShadow", "paddingTop", "paddingRight", "paddingBottom", "paddingLeft", "marginTop", "marginRight", "marginBottom", "marginLeft", "lineHeight", "letterSpacing", "flexGrow", "flexShrink", "flexBasis", "gridColumn", "gridRow", "gridTemplateColumns", "gridTemplateRows", "rowGap", "columnGap", "gap", "overflowX", "overflowY", "zIndex"];
  const css = (el) => {
    if (!el) return null;
    const s = getComputedStyle(el);
    const out = {};
    for (const k of CSS_KEYS) out[k] = s[k];
    out.width = s.width; out.height = s.height;
    return out;
  };
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    const s = getComputedStyle(el);
    return s.display !== "none" && s.visibility !== "hidden" && parseFloat(s.opacity || "1") > 0.05;
  };
  const rawText = (el) => el ? String(el.innerText !== undefined ? el.innerText : (el.textContent || "")) : "";
  const text = (el) => el ? rawText(el).replace(/\s+/g, " ").trim() : null;
  const cls = (el) => {
    if (!el) return "";
    if (typeof el.className === "string") return el.className;
    return (el.className && el.className.baseVal) || "";
  };
  const attrs = (el) => {
    const o = {};
    if (!el || !el.attributes) return o;
    for (const a of Array.from(el.attributes)) {
      if (a.name.startsWith("data-") || a.name.startsWith("aria-") || ["role", "tabindex", "type", "for", "hidden", "disabled", "name", "title"].includes(a.name)) o[a.name] = a.value;
    }
    return o;
  };
  const info = (el) => {
    if (!el) return null;
    return {tag: el.tagName.toLowerCase(), id: el.id || "", cls: cls(el), text: text(el), rect: rect(el), visible: visible(el), hiddenAttr: !!el.hidden, disabled: !!el.disabled, ariaExpanded: el.getAttribute("aria-expanded"), ariaHidden: el.getAttribute("aria-hidden")};
  };
  const visibleTextOf = (root) => {
    if (!root) return "";
    const out = [];
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
    let n; let guard = 0;
    while ((n = walker.nextNode()) && guard < 6000) {
      guard += 1;
      const v = (n.nodeValue || "").replace(/\s+/g, " ").trim();
      if (!v) continue;
      let el = n.parentElement; let hidden = false;
      while (el && el !== document.body) {
        if (el.hidden) { hidden = true; break; }
        const s = getComputedStyle(el);
        if (s.display === "none" || s.visibility === "hidden") { hidden = true; break; }
        el = el.parentElement;
      }
      if (!hidden) out.push(v);
    }
    return out.join(" ");
  };

  const activeEl = document.activeElement;
  const activeInfo = activeEl && activeEl !== document.body ? {
    id: activeEl.id || "", tag: activeEl.tagName.toLowerCase(), cls: cls(activeEl),
    value: activeEl.value !== undefined ? String(activeEl.value) : null,
    selectionStart: activeEl.selectionStart !== undefined && activeEl.selectionStart !== null ? activeEl.selectionStart : null,
    selectionEnd: activeEl.selectionEnd !== undefined && activeEl.selectionEnd !== null ? activeEl.selectionEnd : null,
  } : null;

  const panel = q("#reviewPanel");
  const actionbar = q("#reviewPanel .cx-actionbar");
  const gbar = q(".cx-globalbar");
  const pager = q(".cx-global-pager");
  const progress = q("#progressText");
  const body = q("#reviewBody");
  const dock = q("#reviewDock");
  const scheme = q("#schemeArea");
  const unresolved = q("#unresolvedCard");
  const fieldsArea = q("#fieldsArea");
  const grid = q("#metricsGrid");
  const conditionPills = q("#conditionPills");
  const chipsHost = q("#evidenceChips");
  const listSummary = q("#listSummary");
  const currentId = q("#currentId");
  const roleTag = q("#roleTag");
  const statusPill = q("#statusPill");
  const traceBtn = q("#traceBtn");
  const traceDot = q("#traceDot");
  const tracePopover = q("#tracePopover");
  const moreBtn = q("#moreBtn");

  const traceFlagsHost = q("#traceFlags");
  const traceFlagEls = traceFlagsHost ? qall(traceFlagsHost, ".cx-trace-flag") : qa("#tracePopover .cx-trace-flag");
  const traceCandidateEls = qa("#tracePopover .cx-trace-flag, #tracePopover [data-flag-code], #tracePopover li");
  const traceInfo = {
    btn: traceBtn ? Object.assign({}, info(traceBtn), {title: traceBtn.getAttribute("title"), ariaControls: traceBtn.getAttribute("aria-controls")}) : null,
    btnExpanded: traceBtn ? traceBtn.getAttribute("aria-expanded") : null,
    dot: traceDot ? Object.assign({}, info(traceDot), css(traceDot), {hiddenAttr: !!traceDot.hidden, parentIsTraceBtn: !!(traceBtn && traceBtn.contains(traceDot))}) : null,
    popover: tracePopover ? Object.assign({}, info(tracePopover), {
      textRaw: rawText(tracePopover), htmlLen: (tracePopover.innerHTML || "").length,
      hiddenAttr: !!tracePopover.hidden, ariaHidden: tracePopover.getAttribute("aria-hidden"),
      role: tracePopover.getAttribute("role"), ariaLabel: tracePopover.getAttribute("aria-label"),
      inPanel: !!(panel && panel.contains(tracePopover)),
      visibleText: visibleTextOf(tracePopover),
    }) : null,
    flagsHost: traceFlagsHost ? Object.assign({}, info(traceFlagsHost), {count: traceFlagEls.length}) : null,
    flagItems: traceFlagEls.map((e) => ({text: text(e), raw: rawText(e).replace(/\s+/g, " ").trim(), visible: visible(e), rect: rect(e), attrs: attrs(e), cls: cls(e)})),
    flagItemsOutsideHost: traceFlagEls.filter((e) => !(traceFlagsHost && traceFlagsHost.contains(e))).length,
    candidateItems: traceCandidateEls.slice(0, 40).map((e) => ({tag: e.tagName.toLowerCase(), text: text(e), attrs: attrs(e), visible: visible(e)})),
    machineNotes: (() => { const e = q("#traceMachineNotes"); return e ? Object.assign({}, info(e), {textRaw: rawText(e), htmlLen: (e.innerHTML || "").length}) : null; })(),
    conditionNotes: (() => { const e = q("#traceConditionNotes"); return e ? Object.assign({}, info(e), {textRaw: rawText(e), htmlLen: (e.innerHTML || "").length}) : null; })(),
    editNotesBtn: info(q("#traceEditNotesBtn")),
    closeBtn: info(q("#traceCloseBtn")),
  };

  const roleTagText = q("#roleTagText");
  const roleInfo = roleTag ? Object.assign({}, info(roleTag), {
    textRaw: text(roleTag), spanText: roleTagText ? text(roleTagText) : null,
    title: roleTag.getAttribute("title"), inActionbar: !!(actionbar && actionbar.contains(roleTag)),
    ariaControls: roleTag.getAttribute("aria-controls"),
  }) : null;

  const metricCards = qa("#metricsGrid .cx-metric").map((c) => ({
    cls: cls(c), dataField: c.dataset.field || null,
    isScalar: c.classList.contains("cx-metric-scalar"), isYield: c.classList.contains("cx-metric-yield"),
    isSelectivity: c.classList.contains("cx-metric-selectivity"),
    rect: rect(c), visible: visible(c), text: text(c), css: css(c), isEditing: c.classList.contains("is-editing"),
  }));
  const gridChildren = grid ? Array.from(grid.children).map((c) => ({tag: c.tagName.toLowerCase(), cls: cls(c), dataField: c.dataset.field || null, rect: rect(c), visible: visible(c)})) : [];
  const gridInfo = grid ? {rect: rect(grid), visible: visible(grid), css: css(grid), childCount: grid.children.length, children: gridChildren, text: text(grid)} : null;

  const metricInputs = qa("#metricsGrid input, #metricsGrid textarea, #metricsGrid select").map((el) => ({
    id: el.id || "", tag: el.tagName.toLowerCase(), type: el.getAttribute("type"), name: el.getAttribute("name"),
    value: el.value, placeholder: el.getAttribute("placeholder"), ariaLabel: el.getAttribute("aria-label"),
    visible: visible(el), rect: rect(el), disabled: !!el.disabled, readOnly: !!el.readOnly, tabIndex: el.tabIndex,
    focused: el === activeEl,
    selectionStart: el.selectionStart !== undefined && el.selectionStart !== null ? el.selectionStart : null,
    selectionEnd: el.selectionEnd !== undefined && el.selectionEnd !== null ? el.selectionEnd : null,
    card: (() => { const c = el.closest(".cx-metric"); return c ? {cls: cls(c), dataField: c.dataset.field || null, editing: c.classList.contains("is-editing")} : null; })(),
    selField: (() => { const c = el.closest(".cx-sel-field"); return c ? c.dataset.field : null; })(),
    css: css(el),
  }));
  const editingCards = qa("#metricsGrid .is-editing").map((c) => ({tag: c.tagName.toLowerCase(), cls: cls(c), dataField: c.dataset.field || null}));

  const presetHost = (id) => {
    const host = q("#" + id);
    if (!host) return null;
    return {id: id, rect: rect(host), visible: visible(host), text: text(host), css: css(host),
      buttons: qall(host, ".cx-preset-btn").map((b) => ({text: text(b), value: b.dataset.presetValue || null, field: b.dataset.presetField || null, tag: b.tagName.toLowerCase(), visible: visible(b), rect: rect(b), tabIndex: b.tabIndex, hidden: !!b.hidden, attrs: attrs(b)}))};
  };
  const presets = {tempPresets: presetHost("tempPresets"), timePresets: presetHost("timePresets")};

  const badges = qa(".cx-sel-badge").map((b) => ({
    tag: b.tagName.toLowerCase(), text: text(b), forAttr: b.getAttribute("for"), rect: rect(b), visible: visible(b), css: css(b),
    field: (() => { const f = b.closest(".cx-sel-field, [data-field]"); return f ? (f.dataset.field || null) : null; })(),
    inSelectivity: (() => { const f = b.closest(".cx-metric-selectivity"); return !!(f && f.contains(b)); })(),
  }));
  const selFields = qa("#metricsGrid .cx-sel-field").map((f) => ({field: f.dataset.field || null, cls: cls(f), rect: rect(f), visible: visible(f), editing: !!f.closest(".is-editing"), text: text(f)}));

  const condRows = qall(conditionPills, ".cx-cond-row").map((row) => {
    const labelEl = row.querySelector(".cx-cond-role, .cx-cond-label, .cx-cond-key, .cx-cond-name, [data-cond-label]") || row.firstElementChild;
    const rowPills = qall(row, ".cx-pill").map((pill) => {
      const nameEl = pill.querySelector(".cx-pill-name");
      const amountEl = pill.querySelector(".cx-pill-amount");
      return {
        tag: pill.tagName.toLowerCase(), type: pill.getAttribute("type"), cls: cls(pill), attrs: attrs(pill),
        text: text(pill), visible: visible(pill), rect: rect(pill), css: css(pill),
        name: nameEl ? {tag: nameEl.tagName.toLowerCase(), text: text(nameEl), rect: rect(nameEl), css: css(nameEl), visible: visible(nameEl)} : null,
        amount: amountEl ? {tag: amountEl.tagName.toLowerCase(), text: text(amountEl), rect: rect(amountEl), css: css(amountEl), visible: visible(amountEl)} : null,
        hasName: !!nameEl, hasAmount: !!amountEl,
      };
    });
    const addEl = row.querySelector(".cx-cond-add");
    return {
      group: row.dataset.condGroup || null, cls: cls(row), rect: rect(row), visible: visible(row), text: text(row), css: css(row),
      label: labelEl ? {tag: labelEl.tagName.toLowerCase(), cls: cls(labelEl), text: text(labelEl), rect: rect(labelEl), css: css(labelEl), visible: visible(labelEl)} : null,
      pills: rowPills,
      add: addEl ? Object.assign({}, info(addEl), {text: text(addEl), attrs: attrs(addEl), ariaLabel: addEl.getAttribute("aria-label")}) : null,
    };
  });
  const inlineInput = q("#condInlineInput");
  const rowOfInline = inlineInput ? inlineInput.closest(".cx-cond-row") : null;
  const inlineInfo = {
    editor: (() => { const e = q("#condInlineEditor"); return e ? Object.assign({}, info(e), {textRaw: rawText(e)}) : null; })(),
    input: inlineInput ? Object.assign({}, info(inlineInput), {value: inlineInput.value, placeholder: inlineInput.getAttribute("placeholder"), focused: inlineInput === activeEl, selectionStart: inlineInput.selectionStart === undefined ? null : inlineInput.selectionStart, selectionEnd: inlineInput.selectionEnd === undefined ? null : inlineInput.selectionEnd, rowGroup: rowOfInline ? (rowOfInline.dataset.condGroup || null) : null, inRow: !!(rowOfInline && rowOfInline.contains(inlineInput)), attrs: attrs(inlineInput)}) : null,
    save: info(q("#condInlineSave")), del: info(q("#condInlineDelete")), cancel: info(q("#condInlineCancel")), err: info(q("#condInlineError")),
    oldEditorExists: !!q("#conditionEditor"), oldEditorVisible: visible(q("#conditionEditor")),
    oldSolventExists: !!q("#solventInput"), oldSolventVisible: visible(q("#solventInput")),
    oldDoneExists: !!q("#conditionDone"),
    addBtn: (() => { const b = q("#btnAddCondition"); return b ? Object.assign({}, info(b), {text: text(b), attrs: attrs(b), ariaExpanded: b.getAttribute("aria-expanded"), disabled: !!b.disabled}) : null; })(),
    rowCount: qall(conditionPills, ".cx-cond-row").length,
    rowHasEditingClass: rowOfInline ? /is-editing|is-editing-row/.test(cls(rowOfInline)) : false,
    activeEl: activeInfo,
  };

  const notesInput = q("#notesInput");
  const notesDialog = q("#notesDialog");
  const moreDialog = q("#moreDialog");
  const notesMenuBtn = q("#notesMenuBtn");
  const notesInfo = {
    notesCardCount: qa(".cx-notes-card").length,
    notesToggleCount: qa("#notesToggle").length,
    flagsBtnCount: qa("#flagsBtn").length,
    flagsDialogCount: qa("#flagsDialog").length,
    notesInput: notesInput ? {
      tag: notesInput.tagName.toLowerCase(), visible: visible(notesInput), rect: rect(notesInput),
      value: notesInput.value, valueLength: String(notesInput.value || "").length,
      inReviewPanel: !!(panel && panel.contains(notesInput)), inReviewBody: !!(body && body.contains(notesInput)),
      inNotesDialog: !!(notesDialog && notesDialog.contains(notesInput)),
      closestDialog: (() => { const d = notesInput.closest("dialog"); return d ? d.id : null; })(),
      ariaLabel: notesInput.getAttribute("aria-label"), placeholder: notesInput.getAttribute("placeholder"),
    } : null,
    notesDialog: notesDialog ? {tag: notesDialog.tagName.toLowerCase(), open: !!notesDialog.open, rect: rect(notesDialog), visible: visible(notesDialog), containsNotes: notesDialog.contains(notesInput), text: text(notesDialog)} : null,
    notesMenuBtn: notesMenuBtn ? Object.assign({}, info(notesMenuBtn), {disabled: !!notesMenuBtn.disabled, inMoreDialog: !!(moreDialog && moreDialog.contains(notesMenuBtn))}) : null,
    moreDialog: moreDialog ? {open: !!moreDialog.open, rect: rect(moreDialog), visible: visible(moreDialog)} : null,
    notesSaveBtn: info(q("#notesSaveBtn")), notesSource: info(q("#notesSource")), notesCount: info(q("#notesCount")),
    bodyTextHasNotesHeading: /提取备注|EVIDENCE\s*SUMMARY/i.test(rawText(body || document.body)),
    reviewBodyHasNotesCard: !!(body && body.querySelector(".cx-notes-card, #notesToggle")),
  };
  const moreItems = moreDialog ? qall(moreDialog, "button").map((b) => ({id: b.id || "", text: text(b), cls: cls(b), visible: visible(b), disabled: !!b.disabled, rect: rect(b)})) : [];

  const fieldsChildren = qa("#fieldsArea > form > *, #fieldsArea > *").filter((el, idx, arr) => arr.indexOf(el) === idx).map((el) => ({tag: el.tagName.toLowerCase(), cls: cls(el), visible: visible(el), rect: rect(el)}));
  const visibleFieldKids = fieldsChildren.filter((c) => c.visible && c.rect);
  let lastField = null;
  for (const c of visibleFieldKids) {
    if (!lastField || c.rect.bottom > lastField.rect.bottom) lastField = c;
  }
  const bodyChildren = qa("#reviewBody > *").map((el) => ({tag: el.tagName.toLowerCase(), cls: cls(el), visible: visible(el), rect: rect(el)}));
  const reviewOverflow = [];
  if (panel) {
    for (const el of qall(panel, "*")) {
      if (!visible(el)) continue;
      const r = el.getBoundingClientRect();
      if (r.right > innerWidth + 1.5 || r.left < -1.5) {
        reviewOverflow.push({tag: el.tagName.toLowerCase(), id: el.id || "", cls: cls(el).slice(0, 90), rect: rect(el), position: getComputedStyle(el).position});
        if (reviewOverflow.length >= 20) break;
      }
    }
  }
  const docEl = document.documentElement;
  const bodyEl = document.body;
  const bodyScroll = body ? {top: body.scrollTop, scrollHeight: body.scrollHeight, clientHeight: body.clientHeight, scrollWidth: body.scrollWidth, clientWidth: body.clientWidth, overflowY: getComputedStyle(body).overflowY, overflowX: getComputedStyle(body).overflowX} : null;

  const evidenceChips = qa(".cx-ev-chip[data-evidence-id]");
  const panelButtons = panel ? qa("#reviewPanel button") : [];
  const statusCss = css(statusPill);
  const embedBar = q("#embedBar");
  const units = {
    temperature_c: (() => { const e = q("#tempUnit"); return e ? Object.assign({}, info(e), {hiddenAttr: !!e.hidden}) : null; })(),
    time_h: (() => { const e = q("#timeUnit"); return e ? Object.assign({}, info(e), {hiddenAttr: !!e.hidden}) : null; })(),
    scale_mmol: (() => { const e = q("#scaleUnit"); return e ? Object.assign({}, info(e), {hiddenAttr: !!e.hidden}) : null; })(),
  };

  return {
    viewport: {w: innerWidth, h: innerHeight},
    url: location.href,
    title: document.title,
    state: window.__chemex ? window.__chemex.getState() : null,
    rects: {
      panel: rect(panel), body: rect(body), dock: rect(dock), scheme: rect(scheme), schemeCanvas: rect(q("#schemeCanvas")), schemeStage: rect(q("#schemeStage")),
      unresolved: rect(unresolved), fields: rect(fieldsArea), metricsGrid: rect(grid), conditionPills: rect(conditionPills), conditionsCard: rect(q(".cx-conditions-card")),
      actionbar: rect(actionbar), globalbar: rect(gbar), pager: rect(pager), progress: rect(progress), evidenceChipsHost: rect(chipsHost),
      moreBtn: rect(moreBtn), traceBtn: rect(traceBtn), tracePopover: rect(tracePopover), roleTag: rect(roleTag), currentId: rect(currentId), statusPill: rect(statusPill),
      btnSkip: rect(q("#btnSkip")), btnConfirm: rect(q("#btnConfirm")), notesInput: rect(notesInput), notesDialog: rect(notesDialog),
      lastField: lastField ? lastField.rect : null, fieldsLastBottom: lastField ? lastField.rect.bottom : null,
    },
    fieldsChildren: fieldsChildren, bodyChildren: bodyChildren, lastField: lastField,
    css: {
      panel: css(panel), body: css(body), dock: css(dock), scheme: css(scheme), unresolved: css(unresolved),
      actionbar: css(actionbar), conditionsCard: css(q(".cx-conditions-card")), progress: css(progress), pager: css(pager),
      moreBtn: css(moreBtn), traceBtn: css(traceBtn), roleTag: css(roleTag), statusPill: statusCss,
      btnSkip: css(q("#btnSkip")), btnConfirm: css(q("#btnConfirm")),
    },
    grid: gridInfo,
    metricCards: metricCards,
    metricInputs: metricInputs,
    editingCards: editingCards,
    presets: presets,
    badges: badges,
    selFields: selFields,
    condRows: condRows,
    inline: inlineInfo,
    notes: notesInfo,
    moreItems: moreItems,
    trace: traceInfo,
    role: roleInfo,
    currentId: info(currentId),
    statusPill: {text: text(statusPill), rect: rect(statusPill), visible: visible(statusPill), css: statusCss},
    moreBtn: info(moreBtn),
    topbarContains: {currentId: !!(actionbar && currentId && actionbar.contains(currentId)), roleTag: !!(actionbar && roleTag && actionbar.contains(roleTag)), statusPill: !!(actionbar && statusPill && actionbar.contains(statusPill)), traceBtn: !!(actionbar && traceBtn && actionbar.contains(traceBtn)), moreBtn: !!(actionbar && moreBtn && actionbar.contains(moreBtn))},
    units: units,
    embedBar: embedBar ? Object.assign({}, info(embedBar), {display: getComputedStyle(embedBar).display}) : null,
    embedPanelClass: document.documentElement.classList.contains("cx-embed-panel"),
    counts: {
      evidenceArea: qa("#evidenceArea").length, evidenceGrid: qa("#evidenceGrid").length, evidenceCards: qa(".cx-evidence-card").length,
      cropImgs: qa("#reviewPanel img").length, chips: qa("#evidenceChips .cx-ev-chip[data-evidence-id]").length,
      allChips: evidenceChips.length, schemeSvgs: qa("#schemeStage svg").length,
      reviewPanelButtons: panelButtons.length, pills: qa("#conditionPills > *").length,
      condRows: condRows.length, condPills: qa("#conditionPills .cx-pill").length,
      metricCards: metricCards.length, notesCards: qa(".cx-notes-card").length, notesToggles: qa("#notesToggle").length,
      traceFlagItems: traceFlagEls.length,
    },
    flags: {
      dockInPanel: !!(panel && dock && panel.contains(dock)),
      chipsHostInDock: !!(dock && chipsHost && dock.contains(chipsHost)),
      chipsHostChain: (() => { const out = []; let cur = chipsHost; while (cur && cur !== document.body && out.length < 8) { out.push(cur.id ? "#" + cur.id : cur.tagName.toLowerCase()); cur = cur.parentElement; } return out; })(),
      chipsOutsideDock: evidenceChips.filter((c) => !(dock && dock.contains(c))).length,
      unresolvedHidden: unresolved ? !!unresolved.hidden : null,
      unresolvedVisible: visible(unresolved),
      reviewBodyHidden: body ? !!body.hidden : null,
      progressInPanel: !!(panel && progress && panel.contains(progress)),
      progressInGlobalbar: !!(gbar && progress && gbar.contains(progress)),
      schemeClasses: scheme ? scheme.className : null,
      tracePopoverVisible: tracePopover ? visible(tracePopover) : false,
      tracePopoverHiddenAttr: tracePopover ? !!tracePopover.hidden : null,
      tracePopoverAriaHidden: tracePopover ? tracePopover.getAttribute("aria-hidden") : null,
      traceBtnExpanded: traceBtn ? traceBtn.getAttribute("aria-expanded") : null,
      moreBtnExpanded: moreBtn ? moreBtn.getAttribute("aria-expanded") : null,
      notesDialogOpen: notesDialog ? !!notesDialog.open : false,
      moreDialogOpen: moreDialog ? !!moreDialog.open : false,
    },
    chips: evidenceChips.map((c) => ({id: c.getAttribute("data-evidence-id"), text: (c.innerText || "").replace(/\s+/g, " ").trim(), inDock: !!(dock && dock.contains(c)), inHost: !!(chipsHost && chipsHost.contains(c)), active: c.classList.contains("is-active"), cat: c.dataset.cat || null, visible: visible(c), rect: rect(c)})),
    panelImgs: panel ? qa("#reviewPanel img").map((i) => i.getAttribute("src") || "") : [],
    progress: {text: text(progress), rect: rect(progress), inPanel: !!(panel && progress && panel.contains(progress)), inGlobalbar: !!(gbar && progress && gbar.contains(progress)), prevVisible: visible(q("#globalPrev")), nextVisible: visible(q("#globalNext")), pagerRect: rect(pager)},
    buttons: panelButtons.map((b) => ({id: b.id || "", text: text(b).slice(0, 80), cls: cls(b), visible: visible(b), disabled: !!b.disabled, rect: rect(b), css: css(b)})),
    panelText: rawText(panel),
    mainVisibleText: visibleTextOf(panel),
    bodyVisibleText: visibleTextOf(body),
    actionbarText: rawText(actionbar),
    selectedOptions: panel ? qa("#reviewPanel select").filter((s) => visible(s)).map((s) => ({id: s.id || "", value: s.value, selectedText: s.options[s.selectedIndex] ? (s.options[s.selectedIndex].textContent || "").trim() : ""})) : [],
    dialogsOpen: qa("dialog[open]").map((d) => d.id),
    activeElement: activeInfo,
    scheme: {classes: scheme ? scheme.className : null, css: css(scheme), rect: rect(scheme), svgs: qa("#schemeStage svg").length, unresolvedVisible: visible(unresolved), unresolvedHidden: unresolved ? !!unresolved.hidden : null, text: text(scheme)},
    listSummary: {text: text(listSummary), visible: visible(listSummary), rect: rect(listSummary), css: css(listSummary)},
    role: roleInfo,
    bodyScroll: bodyScroll,
    docMetrics: {innerWidth: innerWidth, innerHeight: innerHeight, scrollX: window.scrollX, scrollY: window.scrollY, docScrollWidth: docEl.scrollWidth, docClientWidth: docEl.clientWidth, docScrollHeight: docEl.scrollHeight, docClientHeight: docEl.clientHeight, bodyScrollWidth: bodyEl.scrollWidth, bodyClientWidth: bodyEl.clientWidth, bodyScrollHeight: bodyEl.scrollHeight},
    reviewOverflow: reviewOverflow,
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


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            block = fh.read(1024 * 1024)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def db_file_hashes(db: Path) -> dict:
    """Byte hashes for the sqlite main file, WAL and (informational) SHM."""
    out = {}
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db) + suffix)
        if p.exists():
            out[p.name] = {"sha256": sha256_file(p), "size": p.stat().st_size}
        else:
            out[p.name] = None
    return out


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
    m = re.search(r"rgba?\(([^)]+)\)", str(value).strip())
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


def rgba_is_amber(rgba) -> bool:
    if not rgba:
        return False
    r, g, b, a = rgba
    # amber / orange family: warm, clearly saturated, not red or gray
    return a > 0.2 and r >= 140 and g >= 70 and b <= 150 and r - b >= 60 and r >= g and g >= b


def amber_colors_in_css(css_obj) -> list:
    hits = []
    if not css_obj:
        return hits
    for key, value in css_obj.items():
        if not isinstance(value, str):
            continue
        for m in re.finditer(r"rgba?\([^)]+\)", value):
            if rgba_is_amber(parse_rgba(m.group(0))):
                hits.append({"prop": key, "color": m.group(0)})
    return hits


def is_solid_filled(button: dict, panel_bg) -> bool:
    """A visible button painted with an opaque, non-neutral fill (primary-like)."""
    bg = parse_rgba((button.get("css") or {}).get("backgroundColor"))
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
    if expected is None or str(expected).strip() == "":
        return actual == ""
    if actual == "":
        return False
    try:
        return abs(float(actual) - float(expected)) < 1e-6
    except (TypeError, ValueError):
        return actual == str(expected)


def rel_luminance(rgba):
    if not rgba:
        return None
    rgb = [c / 255.0 for c in rgba[:3]]
    def lin(c):
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * lin(rgb[0]) + 0.7152 * lin(rgb[1]) + 0.0722 * lin(rgb[2])


_SUBSUP = str.maketrans("₀₁₂₃₄₅₆₇₈₉⁰¹²³⁴⁵⁶⁷⁸⁹", "01234567890123456789")
_DASHES = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-", "\u2015": "-", "\u2212": "-"})


def norm_name(value) -> str:
    s = str(value or "").translate(_SUBSUP).translate(_DASHES).lower()
    for ch in ("\u00a0", "\u202f", "\u2009", "\u200b", "\u2007", "\u200a"):
        s = s.replace(ch, " ")
    return re.sub(r"\s+", "", s)


def norm_label(value) -> str:
    return re.sub(r"\s+", "", str(value or "")).lower()


def compact_text(value) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def rect_distance(a, b):
    if not a or not b:
        return None
    dx = max(b["left"] - a["right"], a["left"] - b["right"], 0.0)
    dy = max(b["top"] - a["bottom"], a["top"] - b["bottom"], 0.0)
    return round((dx * dx + dy * dy) ** 0.5, 2)


def expected_scale(payload: dict):
    if payload.get("scale_mmol") is not None:
        return payload.get("scale_mmol")
    conditions = payload.get("conditions") or {}
    return conditions.get("scale_mmol")


def expected_scalar(payload: dict, field: str):
    if field == "scale_mmol":
        return expected_scale(payload)
    return payload.get(field)


def input_by_id(snap: dict, iid: str):
    return next((m for m in snap.get("metricInputs", []) if m.get("id") == iid), None)


def card_name(card: dict) -> str:
    if card.get("isYield"):
        return "yield"
    if card.get("isSelectivity"):
        return "selectivity"
    return str(card.get("dataField") or "?")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8765")
    ap.add_argument("--data-dir", default="02_reactions")
    ap.add_argument("--out", default="chemex/reports/workbench_v4_e2e.json")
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

    # 0. Read-only DB snapshot, byte hashes and before-hashes (all registered PDFs).
    db_files_before = db_file_hashes(db)
    db_before = db_snapshot(db)
    docs = registered_docs(db)
    before = {d["doc_id"]: file_digests((root / d["source_path"]).resolve()) for d in docs}
    db_hash_ok = {d["doc_id"]: before[d["doc_id"]]["sha256"] == d["document_sha256"] for d in docs}
    report = {
        "schema": "chemex.workbench.v4.e2e/1",
        "contract": "ChemEx Workbench v4 read-only E2E",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "base": base, "data_dir": str(data_dir), "report_path": str(out),
        "viewport": {"width": 1440, "height": 900},
        "cases": [], "checks": [], "fatal": None,
        "pdf_hashes": {"before": before, "db_sha256_matches_before": db_hash_ok},
        "db_before": db_before, "db_files_before": db_files_before,
        "console_errors": [], "console_warnings": [], "failed_requests": [], "http_errors": [],
        "write_requests": [], "non_get_requests": [], "external_requests": [], "request_methods": {},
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
                report["request_methods"][r.method] = report["request_methods"].get(r.method, 0) + 1
                if r.method not in ("GET", "HEAD"):
                    report["write_requests"].append({"method": r.method, "url": r.url})
                if r.method != "GET":
                    report["non_get_requests"].append({"method": r.method, "url": r.url})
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

            def reload_case(case):
                page.reload(wait_until="domcontentloaded", timeout=45000)
                page.evaluate("async () => { await window.__chemex.ready; }")
                wait_loaded(case)
                page.evaluate("() => { const b = document.querySelector('#reviewBody'); if (b) b.scrollTop = 0; }")
                page.wait_for_timeout(160)

            def trace_visible_now():
                return page.evaluate("""() => {
                  const p = document.querySelector('#tracePopover'); const b = document.querySelector('#traceBtn');
                  if (!p || !b) return {exists:false, visible:false};
                  const r = p.getBoundingClientRect(); const s = getComputedStyle(p);
                  return {exists:true, visible: !p.hidden && s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0,
                          hiddenAttr: !!p.hidden, display: s.display, ariaExpanded: b.getAttribute('aria-expanded')};
                }""")

            def wait_trace(want_open: bool, timeout: int = 3000):
                page.wait_for_function("""(want) => {
                  const p = document.querySelector('#tracePopover'); const b = document.querySelector('#traceBtn');
                  if (!p || !b) return false;
                  const r = p.getBoundingClientRect(); const s = getComputedStyle(p);
                  const vis = !p.hidden && s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0;
                  return vis === want && (b.getAttribute('aria-expanded') === 'true') === want;
                }""", arg=want_open, timeout=timeout)

            def input_value(iid: str):
                return page.evaluate("(id) => { const e = document.getElementById(id); return e ? e.value : null; }", iid)

            def is_dirty():
                return page.evaluate("() => { const s = window.__chemex.getState(); return !!(s && s.dirty); }")

            def wait_scalar_edit(field: str, timeout: int = 2000):
                page.wait_for_function("""(f) => {
                  const card = document.querySelector('.cx-metric-scalar[data-field="' + f + '"]');
                  if (!card || !card.classList.contains('is-editing')) return false;
                  const input = card.querySelector('input'); if (!input) return false;
                  return document.activeElement === input;
                }""", arg=field, timeout=timeout)

            def wait_scalar_closed(field: str, timeout: int = 2500):
                page.wait_for_function("""(f) => {
                  const card = document.querySelector('.cx-metric-scalar[data-field="' + f + '"]');
                  const s = window.__chemex.getState();
                  return !!card && !card.classList.contains('is-editing') && !!s && !s.dirty;
                }""", arg=field, timeout=timeout)

            def wait_inline_in_row(group: str, timeout: int = 3000):
                page.wait_for_function("""(g) => {
                  const i = document.querySelector('#condInlineInput');
                  if (!i) return false;
                  const row = i.closest('.cx-cond-row');
                  if (!row || row.dataset.condGroup !== g) return false;
                  const r = i.getBoundingClientRect(); const s = getComputedStyle(i);
                  return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
                }""", arg=group, timeout=timeout)

            def wait_inline_closed(timeout: int = 2500):
                page.wait_for_function("""() => {
                  const i = document.querySelector('#condInlineInput');
                  if (!i) return true;
                  const r = i.getBoundingClientRect(); const s = getComputedStyle(i);
                  return r.width === 0 || r.height === 0 || s.display === 'none' || s.visibility === 'hidden';
                }""", timeout=timeout)

            def active_details():
                return page.evaluate("""() => {
                  const a = document.activeElement;
                  if (!a) return null;
                  return {id: a.id || '', tag: a.tagName.toLowerCase(), value: a.value !== undefined ? String(a.value) : null,
                          selectionStart: a.selectionStart !== undefined && a.selectionStart !== null ? a.selectionStart : null,
                          selectionEnd: a.selectionEnd !== undefined && a.selectionEnd !== null ? a.selectionEnd : null};
                }""")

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

            # ---------------------------------------------------------- API facts (read-only)
            wb_api = get_json(base, "/api/workbench")
            wb_reactions = wb_api.get("reactions") or []
            wb_ids = [r.get("reaction_id") for r in wb_reactions]
            runtime_total = int(wb_api.get("total") or 0)
            case_progress = {}
            for _c in CASES:
                _rid = _c["reaction_id"]
                case_progress[_rid] = (str(wb_ids.index(_rid) + 1) + " / " + str(runtime_total)) if _rid in wb_ids else None
            report["workbench_api"] = {"total": wb_api.get("total"), "count": wb_api.get("count"), "reactions": len(wb_reactions), "status_counts": wb_api.get("status_counts"), "papers": len(wb_api.get("papers") or []), "derived_case_progress": case_progress}
            report["runtime_total"] = runtime_total
            check("api.workbench_counts_and_cases_consistent", bool(runtime_total > 0 and wb_api.get("total") == wb_api.get("count") == len(wb_reactions) == runtime_total and all(v is not None for v in case_progress.values())), report["workbench_api"])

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
                page.wait_for_timeout(160)
                st = state()
                snap = snapshot()
                detail = get_json(base, "/api/reaction?rxn=" + rid)
                payload = detail.get("payload", {})
                flags = st.get("flags") or []
                ev_order = [str(e["evidence_id"]) for e in detail.get("evidence", [])]
                expected_role = ROLE_LABELS.get(str(payload.get("reaction_role") or ""), "")
                opened_docs.add(st["pane"]["docId"])
                init_g = geometry(case, case["active"])
                case_out = {
                    "reaction_id": rid, "paper": case["short"],
                    "initial": {
                        "state": {k: st[k] for k in ("currentId", "paperId", "revision", "reviewStatus", "stateKind", "stateLabel", "progress", "structureStatus", "structureSmiles", "evidenceActiveId", "evidenceCount", "flags", "filteredCount", "total", "dirty")},
                        "pane": st["pane"], "snapshot": snap,
                    },
                    "initial_geometry": init_g,
                    "expected_evidence_ids": ev_order,
                    "payload_facts": {
                        "reaction_role": payload.get("reaction_role"), "expected_role_text": expected_role,
                        "yield_value": payload.get("yield_value"), "ee": payload.get("ee"), "dr": payload.get("dr"),
                        "temperature_c": payload.get("temperature_c"), "time_h": payload.get("time_h"),
                        "scale_mmol_effective": expected_scale(payload), "flags": flags,
                    },
                }
                case_out["initial"]["dom"] = {
                    "progressText": snap["progress"]["text"],
                    "statusLabel": st.get("stateLabel"),
                    "evidenceCards": snap["counts"]["evidenceCards"],
                    "evidenceChips": snap["counts"]["chips"],
                    "chipsHostChain": snap["flags"]["chipsHostChain"],
                    "chipsOutsideDock": snap["flags"]["chipsOutsideDock"],
                    "schemeH": (snap["rects"].get("scheme") or {}).get("height"),
                    "roleTag": (snap.get("role") or {}).get("text"),
                }
                page.screenshot(path=str(shots / ("workbench_v4_" + rid + ".png")))

                # ---- legacy evidence area / grid / crop cards must stay gone
                no_old = (snap["counts"]["evidenceArea"] == 0 and snap["counts"]["evidenceGrid"] == 0 and snap["counts"]["evidenceCards"] == 0 and snap["counts"]["cropImgs"] == 0)
                check(rid + ".no_evidence_area_grid_cards", no_old, {"counts": snap["counts"], "panelImgs": snap["panelImgs"]})

                # ---- topbar identity, role tag, status, trace dot
                sp = snap["statusPill"]
                check(rid + ".status_pill_visible_semantic", bool(sp["visible"] and sp["text"] == STATUS_EXPECTED[rid]), sp)

                top_contains = snap.get("topbarContains") or {}
                topbar_ok = bool(
                    snap["currentId"] and snap["currentId"]["visible"] and (snap["currentId"]["text"] or "").strip() == rid
                    and snap["role"] and snap["role"]["visible"] and (snap["role"]["text"] or "").strip() == expected_role and not snap["role"]["disabled"]
                    and snap["trace"]["btn"] and snap["trace"]["btn"]["visible"]
                    and snap["moreBtn"] and snap["moreBtn"]["visible"]
                    and top_contains and all(top_contains.get(k) for k in ("currentId", "roleTag", "statusPill", "traceBtn", "moreBtn"))
                )
                if rid == "RXN-933201":
                    topbar_ok = topbar_ok and (snap["role"]["text"] or "").strip() == "底物拓展"
                check(rid + ".topbar_identity_role_status", topbar_ok, {"currentId": snap["currentId"], "role": snap["role"], "statusPill": snap["statusPill"], "traceBtn": snap["trace"]["btn"], "moreBtn": snap["moreBtn"], "topbarContains": top_contains, "actionbarRect": snap["rects"]["actionbar"]})

                dot = snap["trace"]["dot"]
                amber_hits = amber_colors_in_css(dot) if dot else []
                dot_ok = bool(flags and dot and dot["visible"] and dot["parentIsTraceBtn"] and not dot["hiddenAttr"] and amber_hits)
                check(rid + ".topbar_trace_dot_amber_when_flags", dot_ok, {"flags": flags, "dot": dot, "amberHits": amber_hits})

                tr = snap["trace"]; pop0 = tr["popover"]
                initial_hidden = bool(pop0 and (not pop0["visible"]) and pop0["hiddenAttr"] and tr["btnExpanded"] == "false" and all(not f["visible"] for f in tr["flagItems"]))
                check(rid + ".trace_popover_initially_hidden", initial_hidden, {"popover": pop0, "btnExpanded": tr["btnExpanded"], "hiddenAttr": pop0.get("hiddenAttr") if pop0 else None, "visibleFlagItems": sum(1 for f in tr["flagItems"] if f["visible"])})

                # ---- trace popover: click opens with flag list + machine log; Esc closes
                trace_open_ok = False; trace_esc_ok = False; trace_open_detail = {}; trace_esc_detail = {}
                try:
                    page.locator("#traceBtn").click()
                    wait_trace(True, 3000)
                    page.wait_for_timeout(140)
                    snap_tr = snapshot()
                    t = snap_tr["trace"]
                    pop = t["popover"] or {}
                    pr_rect = pop.get("rect")
                    vp = snap_tr["viewport"]
                    within = bool(pr_rect and pr_rect["left"] >= -1 and pr_rect["top"] >= -1 and pr_rect["right"] <= vp["w"] + 1 and pr_rect["bottom"] <= vp["h"] + 1)
                    body_text = " ".join([pop.get("textRaw") or "", pop.get("visibleText") or "", " ".join(f.get("text") or "" for f in t["flagItems"]), (t["machineNotes"] or {}).get("textRaw") or "", (t["conditionNotes"] or {}).get("textRaw") or ""])
                    coverage = []
                    for code in flags:
                        frags = FLAG_HINT_FRAGMENTS.get(code, [code])
                        matched = [fr for fr in frags if fr.lower() in body_text.lower()]
                        coverage.append({"code": code, "ok": bool(matched), "matched": matched})
                    flag_items_ok = bool(t["flagItems"] and len(t["flagItems"]) >= len(flags) and all(f["visible"] and (f["text"] or "").strip() for f in t["flagItems"]) and all(c["ok"] for c in coverage))
                    mach = t["machineNotes"]
                    mach_text = (mach or {}).get("textRaw") or ""
                    machine_ok = bool(mach and mach["visible"] and len(mach_text.strip()) >= 8)
                    cond_notes = t["conditionNotes"]
                    trace_open_ok = bool(pop.get("visible") and t["btnExpanded"] == "true" and within and flag_items_ok and machine_ok)
                    trace_open_detail = {
                        "visible": pop.get("visible"), "ariaExpanded": t["btnExpanded"], "withinViewport": within, "popoverRect": pr_rect,
                        "flagCoverage": coverage, "flagItemCount": len(t["flagItems"]), "flagItems": t["flagItems"],
                        "flagsHost": t["flagsHost"], "machineNotes": {"visible": (mach or {}).get("visible"), "textLen": len(mach_text.strip()), "text": mach_text[:900], "htmlLen": (mach or {}).get("htmlLen")},
                        "conditionNotes": {"exists": bool(cond_notes), "visible": (cond_notes or {}).get("visible"), "textLen": len(((cond_notes or {}).get("textRaw") or "").strip())},
                        "editNotesBtn": t["editNotesBtn"], "closeBtn": t["closeBtn"],
                        "popoverTextSample": (pop.get("visibleText") or "")[:1200],
                    }
                    if rid == "RXN-933201":
                        page.screenshot(path=str(shots / "workbench_v4_trace_popover.png"))
                    page.mouse.move(420, 24)
                    page.wait_for_timeout(80)
                    page.keyboard.press("Escape")
                    wait_trace(False, 3000)
                    page.wait_for_timeout(140)
                    snap_closed_trace = snapshot()
                    t2 = snap_closed_trace["trace"]
                    trace_esc_ok = bool(t2["popover"] and not t2["popover"]["visible"] and t2["btnExpanded"] == "false" and all(not f["visible"] for f in t2["flagItems"]) and snap_closed_trace["flags"]["tracePopoverHiddenAttr"])
                    trace_esc_detail = {"visible": t2["popover"]["visible"] if t2["popover"] else None, "hiddenAttr": snap_closed_trace["flags"]["tracePopoverHiddenAttr"], "ariaExpanded": t2["btnExpanded"], "visibleFlagItems": sum(1 for f in t2["flagItems"] if f["visible"])}
                except Exception as exc:
                    trace_open_detail["error"] = repr(exc)
                    trace_esc_detail["error"] = repr(exc)
                    try:
                        page.mouse.move(420, 24); page.keyboard.press("Escape"); page.wait_for_timeout(150)
                    except Exception:
                        pass
                check(rid + ".trace_popover_click_open_flags_and_machine_log", trace_open_ok, trace_open_detail)
                check(rid + ".trace_popover_esc_closes_and_aria_resets", trace_esc_ok, trace_esc_detail)

                # ---- hover opens (and leaves/esc closes) + outside click closes: 933201
                if rid == "RXN-933201":
                    hover_ok = False; hover_detail = {}
                    try:
                        page.locator("#traceBtn").hover()
                        hover_opened = False
                        try:
                            wait_trace(True, 2500); hover_opened = True
                        except PlaywrightTimeoutError:
                            hover_opened = False
                        snap_h = snapshot() if hover_opened else None
                        page.mouse.move(420, 24)
                        page.wait_for_timeout(140)
                        left_closed = False
                        try:
                            page.wait_for_function("""() => {
                              const p = document.querySelector('#tracePopover'); const b = document.querySelector('#traceBtn');
                              if (!p || !b) return false;
                              const r = p.getBoundingClientRect(); const s = getComputedStyle(p);
                              const vis = !p.hidden && s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0;
                              return !vis && b.getAttribute('aria-expanded') === 'false';
                            }""", timeout=1600)
                            left_closed = True
                        except PlaywrightTimeoutError:
                            pass
                        if not left_closed:
                            page.keyboard.press("Escape")
                            try: wait_trace(False, 2000)
                            except PlaywrightTimeoutError: pass
                        page.wait_for_timeout(120)
                        s_after = snapshot()
                        hover_ok = bool(hover_opened and snap_h and snap_h["trace"]["popover"]["visible"] and snap_h["trace"]["btnExpanded"] == "true" and s_after["trace"]["btnExpanded"] == "false" and not s_after["trace"]["popover"]["visible"])
                        hover_detail = {"hoverOpened": hover_opened, "leftClosedOnLeave": left_closed, "afterAriaExpanded": s_after["trace"]["btnExpanded"], "afterVisible": s_after["trace"]["popover"]["visible"], "popoverRect": ((snap_h or {}).get("trace", {}).get("popover") or {}).get("rect"), "btn": (snap_h or {}).get("trace", {}).get("btn")}
                    except Exception as exc:
                        hover_detail["error"] = repr(exc)
                    check(rid + ".trace_popover_hover_opens", hover_ok, hover_detail)

                    outside_ok = False; outside_detail = {}
                    try:
                        page.locator("#traceBtn").click()
                        wait_trace(True, 3000)
                        page.mouse.move(420, 24); page.wait_for_timeout(70)
                        page.locator(".cx-brand").click()
                        outside_closed = False
                        try:
                            wait_trace(False, 3000); outside_closed = True
                        except PlaywrightTimeoutError:
                            pass
                        page.wait_for_timeout(120)
                        s_after_out = snapshot()
                        outside_ok = bool(outside_closed and s_after_out["trace"]["btnExpanded"] == "false" and not s_after_out["trace"]["popover"]["visible"])
                        outside_detail = {"closed": outside_closed, "afterAriaExpanded": s_after_out["trace"]["btnExpanded"], "afterVisible": s_after_out["trace"]["popover"]["visible"], "active": s_after_out["activeElement"]}
                    except Exception as exc:
                        outside_detail["error"] = repr(exc)
                        try:
                            page.mouse.move(420, 24); page.keyboard.press("Escape"); page.wait_for_timeout(150)
                        except Exception: pass
                    check(rid + ".trace_popover_outside_click_closes", outside_ok, outside_detail)

                # make sure the popover is closed before raw-token scan
                try:
                    page.mouse.move(420, 24); page.wait_for_timeout(70)
                    tv = trace_visible_now()
                    if tv.get("visible"):
                        page.keyboard.press("Escape"); page.wait_for_timeout(150)
                except Exception:
                    pass
                snap_main = snapshot()
                main_text = snap_main["mainVisibleText"] or ""
                raw_hits = sorted(set(m.group(0) for m in RAW_TOKEN_RE.finditer(main_text)))
                raw_opt_hits = sorted(set(m.group(0) for opt in snap_main["selectedOptions"] for m in RAW_TOKEN_RE.finditer(opt.get("selectedText") or "")))
                check(rid + ".no_raw_not_reported_unresolved", not raw_hits and not raw_opt_hits, {"panelTextHits": raw_hits, "selectedOptionHits": raw_opt_hits, "selectedOptions": snap_main["selectedOptions"], "mainVisibleTextLength": len(main_text), "popoverClosed": not snap_main["trace"]["popover"]["visible"], "popoverVisible": snap_main["trace"]["popover"]["visible"] if snap_main["trace"]["popover"] else None, "mainTextSample": main_text[:800]})

                # ---- Bento: 2-row 6-col structure
                cards = snap["metricCards"]
                g = snap["grid"] or {}
                gcss = g.get("css") or {}
                cols = [c for c in (gcss.get("gridTemplateColumns") or "").split() if c]
                grid_rows = [r for r in (gcss.get("gridTemplateRows") or "").split() if r]
                cy = next((c for c in cards if c["isYield"]), None)
                cs = next((c for c in cards if c["isSelectivity"]), None)
                scalars = {c["dataField"]: c for c in cards if c["isScalar"]}
                scalar_cards = [scalars.get(f) for f in ("temperature_c", "time_h", "scale_mmol")]
                row1_names = []; row2_names = []; row_tops = []
                overlap_pairs = []
                all_inside = False
                if cy and cs and all(scalar_cards) and cy.get("rect") and scalar_cards[0].get("rect"):
                    ytop = cy["rect"]["top"]; stop = scalar_cards[0]["rect"]["top"]
                    row1 = [c for c in cards if c.get("rect") and abs(c["rect"]["top"] - ytop) <= 3.0]
                    row2 = [c for c in cards if c.get("rect") and abs(c["rect"]["top"] - stop) <= 3.0]
                    row1_names = sorted(card_name(c) for c in row1)
                    row2_names = sorted(card_name(c) for c in row2)
                    row_tops = sorted(set(round(c["rect"]["top"], 1) for c in cards if c.get("rect")))
                    for i in range(len(cards)):
                        for j in range(i + 1, len(cards)):
                            a, b = cards[i].get("rect"), cards[j].get("rect")
                            if not a or not b: continue
                            if not (a["right"] <= b["left"] + 0.5 or b["right"] <= a["left"] + 0.5 or a["bottom"] <= b["top"] + 0.5 or b["bottom"] <= a["top"] + 0.5):
                                overlap_pairs.append([card_name(cards[i]), card_name(cards[j])])
                    all_inside = all(c.get("rect") and g.get("rect") and c["rect"]["left"] >= g["rect"]["left"] - 1.5 and c["rect"]["right"] <= g["rect"]["right"] + 1.5 and c["rect"]["top"] >= g["rect"]["top"] - 1.5 and c["rect"]["bottom"] <= g["rect"]["bottom"] + 1.5 for c in cards)
                grid_ok = bool(
                    g.get("visible") and gcss.get("display") == "grid" and len(cols) == 6 and len(grid_rows) == 2
                    and len(cards) == 5 and row1_names == ["selectivity", "yield"] and row2_names == ["scale_mmol", "temperature_c", "time_h"]
                    and len(row_tops) == 2 and not overlap_pairs and all_inside
                    and row1_names and row2_names and min(c["rect"]["top"] for c in cards if card_name(c) in row1_names) < min(c["rect"]["top"] for c in cards if card_name(c) in row2_names)
                )
                check(rid + ".bento_two_rows_six_columns", grid_ok, {"display": gcss.get("display"), "gridTemplateColumns": gcss.get("gridTemplateColumns"), "gridColumnCount": len(cols), "gridTemplateRows": gcss.get("gridTemplateRows"), "gridRowTokens": len(grid_rows), "rowTops": row_tops, "row1": row1_names, "row2": row2_names, "overlaps": overlap_pairs, "allInsideGrid": all_inside, "gap": gcss.get("gap"), "gridRect": g.get("rect"), "cards": [{"name": card_name(c), "rect": c.get("rect"), "gridColumn": (c.get("css") or {}).get("gridColumn"), "gridRow": (c.get("css") or {}).get("gridRow")} for c in cards]})

                expected_names = {"yield", "selectivity", "temperature_c", "time_h", "scale_mmol"}
                present_names = set(card_name(c) for c in cards)
                card_vis_ok = bool(len(cards) == 5 and present_names == expected_names and all(c["visible"] and c.get("rect") and c["rect"]["width"] > 20 and c["rect"]["height"] > 20 and (c.get("css") or {}).get("display") != "none" for c in cards))
                check(rid + ".bento_all_five_cards_visible", card_vis_ok, {"cards": [{"name": card_name(c), "visible": c["visible"], "rect": c.get("rect"), "display": (c.get("css") or {}).get("display"), "text": c.get("text")} for c in cards]})

                inp = {m["id"]: m for m in snap["metricInputs"]}
                val_checks = {}; vals_all_ok = True
                for iid, exp in [("yieldValueInput", payload.get("yield_value")), ("eeInput", payload.get("ee")), ("drInput", payload.get("dr")), ("temperatureInput", payload.get("temperature_c")), ("timeInput", payload.get("time_h")), ("scaleInput", expected_scale(payload))]:
                    m = inp.get(iid)
                    got = m["value"] if m else None
                    ok = bool(m is not None and numeric_input_matches(got, exp))
                    vals_all_ok = vals_all_ok and ok
                    val_checks[iid] = {"actual": got, "expected": exp, "ok": ok, "visible": m["visible"] if m else None, "placeholder": m.get("placeholder") if m else None}
                check(rid + ".metric_values_match_payload", vals_all_ok, val_checks)

                scalar_checks = []; scalar_ok = True
                units = snap.get("units") or {}
                for spec in SCALAR_SPECS:
                    m = inp.get(spec["input"])
                    exp = expected_scalar(payload, spec["field"])
                    unit_el = units.get(spec["field"]) or {}
                    row = {"field": spec["field"], "inputId": spec["input"], "expected": exp, "value": m["value"] if m else None, "placeholder": m["placeholder"] if m else None, "placeholderExpected": spec["placeholder"]}
                    row["isInput"] = bool(m and m["tag"] == "input")
                    row["visible"] = bool(m and m["visible"])
                    row["inScalarCard"] = bool(m and m["card"] and m["card"]["dataField"] == spec["field"])
                    row["editable"] = bool(m and not m["disabled"] and not m["readOnly"])
                    row["placeholderOk"] = bool(m and (m["placeholder"] or "") == spec["placeholder"])
                    row["nullShowsEmpty"] = (exp is not None) or bool(m and m["value"] == "")
                    row["valueOk"] = bool(m and numeric_input_matches(m["value"], exp))
                    # unit badge: visible when a value exists, hidden when the placeholder carries the unit
                    unit_text = compact_text(unit_el.get("text"))
                    if exp is not None:
                        row["unitOk"] = bool(unit_el.get("visible") and unit_text == spec["unit"])
                    else:
                        row["unitOk"] = bool(not unit_el.get("visible") or unit_el.get("hiddenAttr"))
                    row["unit"] = unit_el
                    row["ok"] = bool(row["isInput"] and row["visible"] and row["inScalarCard"] and row["editable"] and row["placeholderOk"] and row["nullShowsEmpty"] and row["valueOk"] and row["unitOk"])
                    scalar_ok = scalar_ok and row["ok"]; scalar_checks.append(row)
                check(rid + ".scalar_inputs_editable_with_placeholders", scalar_ok, {"scalars": scalar_checks})

                typo_rows = []; typo_ok = True
                for iid, lo, hi in (("yieldValueInput", 22.0, 28.0), ("eeInput", 22.0, 28.0), ("drInput", 22.0, 28.0), ("temperatureInput", 18.0, 28.0), ("timeInput", 18.0, 28.0), ("scaleInput", 18.0, 28.0)):
                    m = inp.get(iid)
                    fs = parse_px(((m or {}).get("css") or {}).get("fontSize"))
                    fvn = str(((m or {}).get("css") or {}).get("fontVariantNumeric") or "")
                    ok = bool(m and fs is not None and lo <= fs <= hi and "tabular-nums" in fvn)
                    typo_ok = typo_ok and ok
                    typo_rows.append({"id": iid, "fontSize": fs, "fontVariantNumeric": fvn, "fontWeight": ((m or {}).get("css") or {}).get("fontWeight"), "ok": ok})
                check(rid + ".bento_metric_typography_tabular", typo_ok, {"inputs": typo_rows})
                case_out["metric_values"] = val_checks

                # ---- conditions: 3 role rows, pills, labels, typography
                rows = snap["condRows"]
                row_by_group = {r["group"]: r for r in rows}
                groups = [r["group"] for r in rows]
                label_details = []; label_ok = True
                for r in rows:
                    lab = r.get("label") or {}
                    lt = norm_label(lab.get("text"))
                    exp_label = norm_label(ROW_LABELS.get(r["group"], ""))
                    ok = bool(lab.get("visible") and lt == exp_label)
                    label_ok = label_ok and ok
                    label_details.append({"group": r["group"], "labelText": lab.get("text"), "expected": ROW_LABELS.get(r["group"]), "ok": ok, "rect": lab.get("rect")})
                row_struct_ok = bool(len(rows) == 3 and groups == ROW_GROUPS and all(r["visible"] for r in rows) and all(r.get("label") and r["label"]["visible"] for r in rows))
                row_text_raw = " ".join(r["text"] or "" for r in rows)
                no_raw_rows = not RAW_TOKEN_RE.search(row_text_raw)
                content_details = []; content_ok = True
                if rid == "RXN-933201":
                    for group, names in ROW_CONTENT_933201.items():
                        rowtxt = (row_by_group.get(group) or {}).get("text") or ""
                        for nm in names:
                            ok = norm_name(nm) in norm_name(rowtxt)
                            content_ok = content_ok and ok
                            content_details.append({"group": group, "name": nm, "ok": ok})
                    content_ok = bool(content_ok and len((row_by_group.get("catalyst") or {}).get("pills", [])) == 2 and len((row_by_group.get("solvent") or {}).get("pills", [])) == 1 and len((row_by_group.get("additive") or {}).get("pills", [])) == 2)
                    content_details.append({"catalystPills": len((row_by_group.get("catalyst") or {}).get("pills", [])), "solventPills": len((row_by_group.get("solvent") or {}).get("pills", [])), "additivePills": len((row_by_group.get("additive") or {}).get("pills", []))})
                elif rid == "RXN-255982":
                    solvent_txt = (row_by_group.get("solvent") or {}).get("text") or ""
                    content_ok = bool(norm_name("CH2Cl2") in norm_name(solvent_txt))
                    content_details.append({"group": "solvent", "name": "CH2Cl2", "ok": content_ok})
                semantic_ok = bool(row_struct_ok and label_ok and content_ok and no_raw_rows and all(p["visible"] for r in rows for p in r["pills"]))
                check(rid + ".conditions_three_role_rows_semantic", semantic_ok, {"rowCount": len(rows), "groups": groups, "labels": label_details, "content": content_details, "rawTokens": bool(RAW_TOKEN_RE.search(row_text_raw)), "rows": [{"group": r["group"], "text": r["text"], "pills": [p["text"] for p in r["pills"]]} for r in rows]})

                pill_details = []; pill_ok = True
                for r in rows:
                    for p in r["pills"]:
                        pcss = p.get("css") or {}
                        fs = parse_px(pcss.get("fontSize"))
                        pt, pb, pl, prr = (parse_px(pcss.get(k)) for k in ("paddingTop", "paddingBottom", "paddingLeft", "paddingRight"))
                        name = p.get("name") or {}; amt = p.get("amount") or {}
                        namecss = name.get("css") or {}; amtcss = amt.get("css") or {}
                        name_weight = parse_px(namecss.get("fontWeight")) or 0
                        name_col = parse_rgba(namecss.get("color")); amt_col = parse_rgba(amtcss.get("color"))
                        name_lum = rel_luminance(name_col); amt_lum = rel_luminance(amt_col)
                        amt_text = (amt.get("text") or "").strip()
                        amount_secondary = None
                        if amt_col is not None and name_col is not None:
                            amount_secondary = bool((amt_lum is not None and name_lum is not None and amt_lum > name_lum + 0.02) or (amt_col[3] < name_col[3] - 0.05))
                        is_solvent_pill = str((p.get("attrs") or {}).get("data-pill-kind") or "") == "solvent"
                        base_ok = bool(p["tag"] == "button" and p["type"] == "button" and p["hasName"] and name.get("visible") and (name.get("text") or "").strip() and fs is not None and 13.4 <= fs <= 14.6 and pt is not None and 5.3 <= pt <= 6.7 and pb is not None and 5.3 <= pb <= 6.7 and pl is not None and 11.3 <= pl <= 12.7 and prr is not None and 11.3 <= prr <= 12.7 and name_weight >= 500)
                        amount_ok = (not amt_text) or bool(amt.get("visible") and amount_secondary)
                        row_ok = bool(base_ok and amount_ok)
                        pill_ok = pill_ok and row_ok
                        pill_details.append({"group": r["group"], "text": p["text"], "attrs": p.get("attrs"), "fontSize": fs, "padding": [pt, pb, pl, prr], "nameWeight": name_weight, "nameText": name.get("text"), "amountText": amt.get("text"), "amountVisible": amt.get("visible"), "nameColor": namecss.get("color"), "amountColor": amtcss.get("color"), "amountSecondary": amount_secondary, "hasName": p["hasName"], "hasAmount": p["hasAmount"], "solventHasNoAmount": is_solvent_pill, "ok": row_ok})
                check(rid + ".condition_pill_button_structure_typography", pill_ok, {"pills": pill_details, "pillCount": len(pill_details), "pillsWithAmount": sum(1 for x in pill_details if x.get("hasAmount")), "note": "amount child optional when the extracted reagent string carries no amount"})

                lab_typo = []; lab_typo_ok = bool(rows)
                for r in rows:
                    lab = r.get("label") or {}; lcss = lab.get("css") or {}
                    fs = parse_px(lcss.get("fontSize")); w = (lab.get("rect") or {}).get("width")
                    ok = bool(fs is not None and 10.4 <= fs <= 11.3 and w is not None and 43.5 <= w <= 48.5)
                    lab_typo_ok = lab_typo_ok and ok
                    lab_typo.append({"group": r["group"], "text": lab.get("text"), "fontSize": fs, "width": w, "fontWeight": lcss.get("fontWeight"), "color": lcss.get("color"), "ok": ok})
                check(rid + ".condition_row_label_typography_10_5_11px_44_48px", lab_typo_ok, {"labels": lab_typo})

                scale_hits = []
                for r in rows:
                    blob = (r.get("text") or "") + " " + json.dumps([p.get("attrs") or {} for p in r["pills"]], ensure_ascii=False)
                    if re.search(r"(规模|mmol|\bscale\b)", blob, re.IGNORECASE):
                        scale_hits.append({"group": r["group"], "text": (r.get("text") or "")[:200]})
                check(rid + ".scale_removed_from_condition_pills", bool(len(rows) == 3 and not scale_hits), {"rowCount": len(rows), "scaleHits": scale_hits, "rowsText": [r["text"] for r in rows]})

                # ---- ee / dr badges near values
                badges = snap["badges"]
                badge_details = []; badge_ok = len(badges) >= 2
                sel_metric = next((c for c in cards if c["isSelectivity"]), None)
                for fld, iid in (("ee", "eeInput"), ("dr", "drInput")):
                    b = next((x for x in badges if x.get("forAttr") == iid), None) or next((x for x in badges if x.get("field") == fld), None)
                    m = inp.get(iid)
                    dist = rect_distance((b or {}).get("rect"), (m or {}).get("rect")) if b and m else None
                    in_sel = bool(b and b.get("inSelectivity"))
                    near = dist is not None and dist <= 36.0
                    ok = bool(b and b["visible"] and (b["text"] or "").strip() == fld and in_sel and near)
                    badge_ok = badge_ok and ok
                    badge_details.append({"field": fld, "text": (b or {}).get("text"), "forAttr": (b or {}).get("forAttr"), "visible": (b or {}).get("visible"), "rect": (b or {}).get("rect"), "inputRect": (m or {}).get("rect"), "distancePx": dist, "inSelectivity": in_sel, "ok": ok})
                check(rid + ".ee_dr_badges_visible_near_values", badge_ok, {"badges": badge_details, "allBadgeCount": len(badges), "selFields": snap["selFields"]})

                # ---- notes card/toggle removed from main canvas; notes live in dialog
                nt = snap["notes"]
                notes_ok = bool(nt["notesCardCount"] == 0 and nt["notesToggleCount"] == 0 and nt["notesInput"] and (not nt["notesInput"]["visible"]) and (not nt["notesInput"]["inReviewPanel"]) and (not nt["notesInput"]["inReviewBody"]) and nt["notesInput"]["inNotesDialog"] and nt["notesInput"]["closestDialog"] == "notesDialog" and nt["notesDialog"] and not nt["notesDialog"]["open"] and not nt["bodyTextHasNotesHeading"] and not nt["reviewBodyHasNotesCard"])
                check(rid + ".notes_removed_from_main_canvas", notes_ok, {"notes": nt, "flagsBtnCount": nt["flagsBtnCount"], "flagsDialogCount": nt["flagsDialogCount"]})

                # ---- standalone mode must not show the embed-only bar
                eb = snap.get("embedBar") or {}
                check(rid + ".standalone_embedBar_hidden", bool(not eb.get("visible") and not snap.get("embedPanelClass")), {"exists": bool(eb), "visible": eb.get("visible"), "display": eb.get("display"), "hiddenAttr": eb.get("hiddenAttr"), "rect": eb.get("rect"), "embedPanelClass": snap.get("embedPanelClass")})

                # ---- scheme fill height + 1440 layout
                sch = snap["scheme"]; sh = (sch.get("rect") or {}).get("height")
                if rid == "RXN-933201":
                    scheme_ok = bool("is-unresolved" not in (sch["classes"] or "") and sh is not None and SCHEME_933201_ALLOWED[0] <= sh <= SCHEME_933201_ALLOWED[1] and sh > 294.0 + 4 and sch["svgs"] >= 1 and not sch["unresolvedVisible"] and sch["unresolvedHidden"])
                    scheme_extra = {"allowed": SCHEME_933201_ALLOWED, "v3BaselinePx": 294.0}
                elif rid == "RXN-507810":
                    scheme_ok = bool("is-unresolved" not in (sch["classes"] or "") and sh is not None and SCHEME_RESOLVED_MIN <= sh <= SCHEME_RESOLVED_MAX and sch["svgs"] >= 1 and not sch["unresolvedVisible"] and sch["unresolvedHidden"])
                    scheme_extra = {"allowed": [SCHEME_RESOLVED_MIN, SCHEME_RESOLVED_MAX]}
                else:
                    scheme_ok = bool("is-unresolved" in (sch["classes"] or "") and sh is not None and SCHEME_UNRESOLVED_ALLOWED[0] <= sh <= SCHEME_UNRESOLVED_ALLOWED[1] and sch["unresolvedVisible"] and not sch["unresolvedHidden"] and sch["svgs"] == 0)
                    scheme_extra = {"allowed": SCHEME_UNRESOLVED_ALLOWED}
                check(rid + ".scheme_area_flex_fill_height", scheme_ok, {"schemeClasses": sch["classes"], "heightPx": sh, "panelHeightPx": (snap["rects"]["panel"] or {}).get("height"), "flexGrow": (sch.get("css") or {}).get("flexGrow"), "flexBasis": (sch.get("css") or {}).get("flexBasis"), "svgs": sch["svgs"], "unresolvedVisible": sch["unresolvedVisible"], "unresolvedHidden": sch["unresolvedHidden"], **scheme_extra})

                pr = snap["rects"]["panel"]; dr = snap["rects"]["dock"]; br = snap["rects"]["body"]
                gap_dock = round(pr["bottom"] - dr["bottom"], 2) if pr and dr else None
                last_bottom = snap["rects"]["fieldsLastBottom"]
                gap_last = round(dr["top"] - last_bottom, 2) if dr and last_bottom is not None else None
                gap_body_last = round(br["bottom"] - last_bottom, 2) if br and last_bottom is not None else None
                bs = snap["bodyScroll"]; dm = snap["docMetrics"]
                fits = bool(bs and abs(bs["scrollHeight"] - bs["clientHeight"]) <= 1 and bs["top"] == 0)
                no_doc_vscroll = bool(dm["docScrollHeight"] <= dm["innerHeight"] + 1 and dm["scrollY"] == 0)
                no_hscroll = bool(dm["docScrollWidth"] <= dm["innerWidth"] + 1 and bs and bs["scrollWidth"] <= bs["clientWidth"] + 1 and len(snap["reviewOverflow"]) == 0)
                gap_ok = bool(gap_last is not None and LAST_CARD_TO_DOCK_ALLOWED[0] <= gap_last <= LAST_CARD_TO_DOCK_ALLOWED[1] and gap_body_last is not None and gap_body_last <= LAST_CARD_TO_DOCK_ALLOWED[1] + 4)
                layout_ok = bool(fits and no_doc_vscroll and no_hscroll and gap_ok)
                check(rid + ".layout_1440_fits_no_scroll_no_overflow_no_blank", layout_ok, {"bodyScroll": bs, "docMetrics": dm, "lastField": snap["lastField"], "fieldsChildren": snap["fieldsChildren"], "fieldsLastBottom": last_bottom, "dockTop": dr["top"] if dr else None, "lastCardToDockPx": gap_last, "bodyBottomToLastCardPx": gap_body_last, "reviewOverflow": snap["reviewOverflow"], "panelRect": pr, "bodyRect": br, "dockRect": dr, "fits": fits, "noDocVScroll": no_doc_vscroll, "noHScroll": no_hscroll, "gapOk": gap_ok, "schemeHeightPx": sh})

                dock_ok = bool(pr and dr and snap["flags"]["dockInPanel"] and dr["width"] > 0 and dr["height"] > 0 and (DOCK_BOTTOM_GAP_ALLOWED[0] <= gap_dock <= DOCK_BOTTOM_GAP_ALLOWED[1]) and dr["left"] >= pr["left"] - 1 and dr["right"] <= pr["right"] + 1 and dr["top"] >= pr["top"] and dr["bottom"] <= pr["bottom"] + 1)
                check(rid + ".review_dock_bottom_aligned", dock_ok, {"panelRect": pr, "dockRect": dr, "bottomGapPx": gap_dock, "expectedGapApproxPx": DOCK_BOTTOM_GAP_EXPECTED, "dockCss": snap["css"]["dock"]})

                prog = snap["progress"]
                exp_progress = case_progress.get(rid)
                pager_ok = bool(prog["text"] == exp_progress and not prog["inPanel"] and prog["inGlobalbar"] and prog["prevVisible"] and prog["nextVisible"] and prog["pagerRect"] and abs(((prog["pagerRect"]["left"] + prog["pagerRect"]["right"]) / 2.0) - (snap["viewport"]["w"] / 2.0)) <= PAGER_CENTER_TOLERANCE)
                pager_center_err = round(abs(((prog["pagerRect"]["left"] + prog["pagerRect"]["right"]) / 2.0) - (snap["viewport"]["w"] / 2.0)), 2) if prog["pagerRect"] else None
                check(rid + ".global_centered_pager", pager_ok, {"progressText": prog["text"], "expected": exp_progress, "inPanel": prog["inPanel"], "inGlobalbar": prog["inGlobalbar"], "pagerRect": prog["pagerRect"], "centerErrorPx": pager_center_err, "prevVisible": prog["prevVisible"], "nextVisible": prog["nextVisible"]})

                visible_buttons = [b for b in snap["buttons"] if b["visible"]]
                panel_bg = (snap["css"].get("panel") or {}).get("backgroundColor")
                solid_buttons = [b["id"] for b in visible_buttons if is_solid_filled(b, panel_bg)]
                primary_ok = bool(solid_buttons == ["btnConfirm"] and any(b["id"] == "btnConfirm" and not b["disabled"] for b in visible_buttons) and any(b["id"] == "btnSkip" and not b["disabled"] for b in visible_buttons))
                check(rid + ".single_solid_primary_btnConfirm", primary_ok, {"solidButtons": solid_buttons, "panelBg": panel_bg, "buttons": [{"id": b["id"], "text": b["text"], "visible": b["visible"], "disabled": b["disabled"], "backgroundColor": (b.get("css") or {}).get("backgroundColor"), "color": (b.get("css") or {}).get("color"), "opacity": (b.get("css") or {}).get("opacity"), "cls": b["cls"]} for b in snap["buttons"]]})

                chip_ids = [c["id"] for c in snap["chips"]]
                chips_ok = (snap["counts"]["chips"] == len(ev_order) and snap["counts"]["chips"] > 0 and chip_ids == ev_order and snap["flags"]["chipsHostInDock"] and snap["flags"]["chipsOutsideDock"] == 0 and all(c["inDock"] and c["inHost"] for c in snap["chips"]) and snap["flags"]["dockInPanel"])
                check(rid + ".evidence_chips_in_dock", chips_ok, {"chipIds": chip_ids, "expected": ev_order, "hostChain": snap["flags"]["chipsHostChain"], "outsideDock": snap["flags"]["chipsOutsideDock"], "chips": [{"id": c["id"], "text": c["text"], "inDock": c["inDock"], "inHost": c["inHost"], "active": c["active"]} for c in snap["chips"]]})

                check(rid + ".initial_pane_state_and_geometry", bool(st["currentId"] == rid and st["pane"]["docId"] == case["doc"] and st["pane"]["page"] == case["page"] and st["evidenceActiveId"] == case["active"] and st["total"] == runtime_total and len(st["filteredIds"]) == runtime_total and st["progress"] == case_progress.get(rid) and init_g["aligned"]), {"pane": st["pane"], "evidenceActiveId": st["evidenceActiveId"], "total": st["total"], "runtimeTotal": runtime_total, "filteredCount": len(st["filteredIds"]), "progress": st["progress"], "expectedProgress": case_progress.get(rid), "geometry_max_abs_error": init_g.get("max_abs_error"), "aligned": init_g["aligned"]})

                # ==================== read-only interactions (no save, no server write) ====================
                if rid == "RXN-933201":
                    base_vals = {spec["input"]: input_value(spec["input"]) for spec in SCALAR_SPECS}
                    ee_val0 = input_value("eeInput"); dr_val0 = input_value("drInput")

                    # --- temperature: card click -> editing + presets visible; preset fills + dirty; Esc restores
                    page.locator('.cx-metric-scalar[data-field="temperature_c"] .cx-metric-head').click()
                    wait_scalar_edit("temperature_c")
                    page.wait_for_timeout(160)
                    snap_t = snapshot()
                    tpres = snap_t["presets"]["tempPresets"] or {}
                    tpres_btns = tpres.get("buttons") or []
                    timepres = snap_t["presets"]["timePresets"] or {}
                    pres_vals = [b["value"] for b in tpres_btns]
                    pres_texts = [compact_text(b["text"]) for b in tpres_btns]
                    temp_presets_ok = bool(
                        tpres.get("visible") and not timepres.get("visible")
                        and pres_vals == ["r.t.", "0", "30", "reflux"]
                        and [norm_label(x) for x in pres_texts] == ["r.t.", "0°c", "30°c", "reflux"]
                        and all(b["visible"] for b in tpres_btns)
                        and snap_t["editingCards"] and any(c["dataField"] == "temperature_c" for c in snap_t["editingCards"])
                        and (snap_t["activeElement"] or {}).get("id") == "temperatureInput"
                    )
                    check(rid + ".scalar_click_edit_temperature_presets_visible", temp_presets_ok, {"tempPresetsVisible": tpres.get("visible"), "timePresetsVisible": timepres.get("visible"), "presetValues": pres_vals, "presetTexts": pres_texts, "presetButtons": tpres_btns, "activeElement": snap_t["activeElement"], "editingCards": snap_t["editingCards"], "tempPresetsRect": tpres.get("rect"), "tempPresetsDisplay": (tpres.get("css") or {}).get("display")})

                    page.locator('#tempPresets .cx-preset-btn[data-preset-value="30"]').click()
                    page.wait_for_timeout(150)
                    val30 = input_value("temperatureInput"); dirty30 = is_dirty()
                    snap_after_preset = snapshot()
                    page.keyboard.press("Escape")
                    wait_scalar_closed("temperature_c")
                    page.wait_for_timeout(120)
                    val_restored = input_value("temperatureInput"); dirty_restored = is_dirty()
                    snap_after_esc = snapshot()
                    temp_preset_ok = bool(numeric_input_matches(val30, 30) and dirty30 and numeric_input_matches(val_restored, base_vals["temperatureInput"]) and not dirty_restored and not any(c["dataField"] == "temperature_c" for c in snap_after_esc["editingCards"]))
                    check(rid + ".temperature_preset_fills_dirty_and_esc_restores", temp_preset_ok, {"baseline": base_vals["temperatureInput"], "afterPreset": val30, "dirtyAfterPreset": dirty30, "restoredValue": val_restored, "dirtyAfterEsc": dirty_restored, "editingAfterPreset": snap_after_preset["editingCards"], "editingAfterEsc": snap_after_esc["editingCards"], "activeAfterPreset": snap_after_preset["activeElement"], "activeAfterEsc": snap_after_esc["activeElement"]})

                    # --- time: presets visible; preset fills + dirty; Esc restores
                    page.locator('.cx-metric-scalar[data-field="time_h"] .cx-metric-head').click()
                    wait_scalar_edit("time_h")
                    page.wait_for_timeout(160)
                    snap_ti = snapshot()
                    timepres2 = snap_ti["presets"]["timePresets"] or {}
                    temppres2 = snap_ti["presets"]["tempPresets"] or {}
                    tvals = [b["value"] for b in timepres2.get("buttons") or []]
                    ttexts = [compact_text(b["text"]) for b in timepres2.get("buttons") or []]
                    time_presets_ok = bool(timepres2.get("visible") and not temppres2.get("visible") and tvals == ["12", "24", "36", "overnight"] and [norm_label(x) for x in ttexts] == ["12h", "24h", "36h", "overnight"] and all(b["visible"] for b in timepres2.get("buttons") or []) and (snap_ti["activeElement"] or {}).get("id") == "timeInput")
                    check(rid + ".scalar_click_edit_time_presets_visible", time_presets_ok, {"timePresetsVisible": timepres2.get("visible"), "tempPresetsVisible": temppres2.get("visible"), "presetValues": tvals, "presetTexts": ttexts, "presetButtons": timepres2.get("buttons"), "activeElement": snap_ti["activeElement"], "editingCards": snap_ti["editingCards"], "timePresetsRect": timepres2.get("rect")})

                    page.locator('#timePresets .cx-preset-btn[data-preset-value="24"]').click()
                    page.wait_for_timeout(150)
                    val24 = input_value("timeInput"); dirty24 = is_dirty()
                    page.keyboard.press("Escape")
                    wait_scalar_closed("time_h")
                    page.wait_for_timeout(120)
                    val_restored_t = input_value("timeInput"); dirty_restored_t = is_dirty()
                    time_preset_ok = bool(numeric_input_matches(val24, 24) and dirty24 and numeric_input_matches(val_restored_t, base_vals["timeInput"]) and not dirty_restored_t)
                    check(rid + ".time_preset_fills_dirty_and_esc_restores", time_preset_ok, {"baseline": base_vals["timeInput"], "afterPreset": val24, "dirtyAfterPreset": dirty24, "restoredValue": val_restored_t, "dirtyAfterEsc": dirty_restored_t})

                    # --- scale: clicking a non-empty scalar focuses + selects all; Esc restores
                    page.locator('.cx-metric-scalar[data-field="scale_mmol"] .cx-metric-head').click()
                    wait_scalar_edit("scale_mmol")
                    page.wait_for_timeout(140)
                    act_s = active_details(); snap_s = snapshot()
                    scale_sel_ok = bool(act_s and act_s["id"] == "scaleInput" and act_s["value"] == base_vals["scaleInput"] and act_s["selectionStart"] == 0 and act_s["selectionEnd"] == len(act_s["value"] or "") and len(act_s["value"] or "") > 0 and any(c["dataField"] == "scale_mmol" for c in snap_s["editingCards"]))
                    page.keyboard.press("Escape")
                    wait_scalar_closed("scale_mmol")
                    page.wait_for_timeout(120)
                    scale_val_after = input_value("scaleInput"); dirty_after_scale = is_dirty()
                    check(rid + ".scale_click_focus_select_all_and_esc_restores", bool(scale_sel_ok and numeric_input_matches(scale_val_after, base_vals["scaleInput"]) and not dirty_after_scale), {"baseline": base_vals["scaleInput"], "active": act_s, "editingCards": snap_s["editingCards"], "valueAfterEsc": scale_val_after, "dirtyAfterEsc": dirty_after_scale})

                    # --- Tab order temperature -> time -> scale (and Shift+Tab back)
                    page.locator('.cx-metric-scalar[data-field="temperature_c"] .cx-metric-head').click()
                    wait_scalar_edit("temperature_c")
                    page.wait_for_timeout(100)
                    page.keyboard.press("Tab")
                    tab1_ok = False
                    try:
                        page.wait_for_function("() => document.activeElement && document.activeElement.id === 'timeInput'", timeout=1800); tab1_ok = True
                    except PlaywrightTimeoutError:
                        pass
                    page.wait_for_timeout(120)
                    a1 = active_details(); snap_tab1 = snapshot()
                    page.keyboard.press("Tab")
                    tab2_ok = False
                    try:
                        page.wait_for_function("() => document.activeElement && document.activeElement.id === 'scaleInput'", timeout=1800); tab2_ok = True
                    except PlaywrightTimeoutError:
                        pass
                    page.wait_for_timeout(120)
                    a2 = active_details(); snap_tab2 = snapshot()
                    page.keyboard.press("Shift+Tab")
                    page.wait_for_timeout(180)
                    a_rev = active_details()
                    tab_rev_ok = bool(a_rev and a_rev["id"] == "timeInput")
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(240)
                    snap_tab_after = snapshot()
                    tab_dirty = bool(snap_tab_after.get("state", {}).get("dirty"))
                    tab_ok = bool(tab1_ok and tab2_ok and tab_rev_ok and not tab_dirty and (a1 or {}).get("id") == "timeInput" and (a2 or {}).get("id") == "scaleInput")
                    check(rid + ".tab_temperature_time_scale_order", tab_ok, {"afterTab1": a1, "afterTab2": a2, "afterShiftTab": a_rev, "tab1Ok": tab1_ok, "tab2Ok": tab2_ok, "shiftTabBackOk": tab_rev_ok, "editingAfterTab1": snap_tab1["editingCards"], "editingAfterTab2": snap_tab2["editingCards"], "dirtyAfterEsc": tab_dirty, "activeAfterEsc": snap_tab_after["activeElement"]})
                    if is_dirty():
                        reload_case(case)

                    # --- Enter commits + blurs locally, then a full page reload proves nothing was saved
                    page.locator('.cx-metric-scalar[data-field="temperature_c"] .cx-metric-head').click()
                    wait_scalar_edit("temperature_c")
                    page.keyboard.type("30")
                    page.wait_for_timeout(150)
                    typed_val = input_value("temperatureInput"); typed_dirty = is_dirty()
                    page.keyboard.press("Enter")
                    committed = False
                    try:
                        page.wait_for_function("""() => {
                          const card = document.querySelector('.cx-metric-scalar[data-field="temperature_c"]');
                          const a = document.activeElement;
                          return !!card && !card.classList.contains('is-editing') && !(a && a.id === 'temperatureInput');
                        }""", timeout=2000); committed = True
                    except PlaywrightTimeoutError:
                        pass
                    snap_commit = snapshot()
                    committed_val = input_value("temperatureInput"); committed_dirty = is_dirty()
                    commit_detail = {"typedValue": typed_val, "dirtyAfterTyping": typed_dirty, "committedAndBlurred": committed, "activeAfterEnter": snap_commit["activeElement"], "editingAfterEnter": snap_commit["editingCards"], "valueAfterEnter": committed_val, "dirtyAfterEnter": committed_dirty}
                    reload_case(case)
                    val_after_reload = input_value("temperatureInput"); dirty_after_reload = is_dirty()
                    commit_ok = bool(numeric_input_matches(typed_val, 30) and typed_dirty and committed and numeric_input_matches(committed_val, 30) and committed_dirty and numeric_input_matches(val_after_reload, base_vals["temperatureInput"]) and not dirty_after_reload)
                    check(rid + ".enter_commits_blurs_local_without_save", commit_ok, {**commit_detail, "valueAfterReload": val_after_reload, "dirtyAfterReload": dirty_after_reload, "writeRequestsSoFar": len(report["write_requests"])})

                    # --- ee / dr: badges already checked; clicking enters editing, Esc leaves values untouched
                    page.locator('.cx-sel-field[data-field="ee"] .cx-sel-badge').click()
                    page.wait_for_function("() => document.activeElement && document.activeElement.id === 'eeInput'", timeout=1800)
                    page.wait_for_timeout(140)
                    snap_ee = snapshot()
                    ee_edit = {"active": snap_ee["activeElement"], "editingCards": snap_ee["editingCards"], "badgeVisible": [b["visible"] for b in snap_ee["badges"]]}
                    ee_focus_ok = bool((snap_ee["activeElement"] or {}).get("id") == "eeInput" and any(c["isEditing"] and c["isSelectivity"] for c in snap_ee["metricCards"]))
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(240)
                    snap_ee_after = snapshot()
                    ee_after_val = input_value("eeInput"); ee_after_dirty = is_dirty()
                    ee_ok = bool(ee_focus_ok and numeric_input_matches(ee_after_val, ee_val0) and not ee_after_dirty and not any(c["isEditing"] for c in snap_ee_after["metricCards"]))

                    page.locator('.cx-sel-field[data-field="dr"] .cx-sel-badge').click()
                    page.wait_for_function("() => document.activeElement && document.activeElement.id === 'drInput'", timeout=1800)
                    page.wait_for_timeout(140)
                    snap_dr = snapshot()
                    dr_edit = {"active": snap_dr["activeElement"], "editingCards": snap_dr["editingCards"]}
                    dr_focus_ok = bool((snap_dr["activeElement"] or {}).get("id") == "drInput" and any(c["isEditing"] and c["isSelectivity"] for c in snap_dr["metricCards"]))
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(240)
                    snap_dr_after = snapshot()
                    dr_after_val = input_value("drInput"); dr_after_dirty = is_dirty()
                    dr_ok = bool(dr_focus_ok and numeric_input_matches(dr_after_val, dr_val0) and not dr_after_dirty and not any(c["isEditing"] for c in snap_dr_after["metricCards"]))
                    check(rid + ".ee_dr_click_to_edit_and_esc", bool(ee_ok and dr_ok), {"ee": ee_edit, "eeAfter": {"value": ee_after_val, "dirty": ee_after_dirty, "editing": snap_ee_after["editingCards"]}, "dr": dr_edit, "drAfter": {"value": dr_after_val, "dirty": dr_after_dirty, "editing": snap_dr_after["editingCards"]}, "eeOk": ee_ok, "drOk": dr_ok})

                    # --- evidence chip click (933201 -> SI p.2, ev 24)
                    f = click_chip({"rid": rid, "doc": "W4401793206-si", "page": 2, "ev": "24"})
                    st2 = state(); opened_docs.add(st2["pane"]["docId"])
                    g_ev = geometry({"reaction_id": rid, "page": 2}, "24")
                    case_out["evidence_click"] = {"chip": "SI p.2 · conditions", "ev": "24", "doc": st2["pane"]["docId"], "page": st2["pane"]["page"], "active": st2["evidenceActiveId"], "flash_count": f, "geometry": g_ev}
                    check(rid + ".chip_click_scroll_flash_geometry", bool(f >= 1 and g_ev["aligned"] and st2["evidenceActiveId"] == "24" and st2["pane"]["docId"] == "W4401793206-si" and st2["pane"]["page"] == 2), {"flash_count": f, "aligned": g_ev["aligned"], "max_abs_error": g_ev.get("max_abs_error"), "pane": st2["pane"], "active": st2["evidenceActiveId"]})

                    # --- condition pills: row inline editor (no legacy editor, no save)
                    snap_c0 = snapshot()
                    rows0 = snap_c0["condRows"]; row_count0 = len(rows0)
                    pill_texts0 = [p["text"] for r in rows0 for p in r["pills"]]
                    page.locator('#conditionPills .cx-cond-row[data-cond-group="catalyst"] .cx-pill[data-pill-kind="reagent"]').first.click()
                    wait_inline_in_row("catalyst", 3000)
                    page.wait_for_timeout(170)
                    snap_ci = snapshot(); ci = snap_ci["inline"]; ci_in = ci.get("input") or {}
                    inline_open_ok = bool(
                        ci.get("editor") and ci["editor"]["visible"] and ci_in.get("visible") and ci_in.get("rowGroup") == "catalyst" and ci_in.get("inRow")
                        and ci.get("save") and ci["save"]["visible"] and ci.get("del") and ci["del"]["visible"] and ci.get("cancel") and ci["cancel"]["visible"]
                        and not ci["oldEditorVisible"] and not ci["oldSolventVisible"]
                        and norm_name("Fe(OTf)2") in norm_name(ci_in.get("value") or "")
                    )
                    if (snap_ci["activeElement"] or {}).get("id") != "condInlineInput":
                        try: page.locator("#condInlineInput").click()
                        except Exception: pass
                        page.wait_for_timeout(80)
                    page.screenshot(path=str(shots / "workbench_v4_condition_inline_pill.png"))
                    check(rid + ".condition_pill_click_opens_row_inline_editor", inline_open_ok, {"editor": ci.get("editor"), "input": ci_in, "save": ci.get("save"), "delete": ci.get("del"), "cancel": ci.get("cancel"), "oldEditorExists": ci.get("oldEditorExists"), "oldEditorVisible": ci.get("oldEditorVisible"), "oldSolventExists": ci.get("oldSolventExists"), "oldSolventVisible": ci.get("oldSolventVisible"), "rowCount": ci.get("rowCount"), "activeElement": snap_ci["activeElement"], "rowText": (next((r["text"] for r in snap_ci["condRows"] if r["group"] == "catalyst"), ""))})
                    page.keyboard.press("Escape")
                    wait_inline_closed(2500)
                    page.wait_for_timeout(170)
                    snap_ci2 = snapshot()
                    inline_after_esc = {"input": snap_ci2["inline"].get("input"), "editor": snap_ci2["inline"].get("editor"), "rowCount": len(snap_ci2["condRows"]), "dirty": bool(snap_ci2.get("state", {}).get("dirty")), "pillTexts": [p["text"] for r in snap_ci2["condRows"] for p in r["pills"]], "oldEditorVisible": snap_ci2["inline"]["oldEditorVisible"], "oldSolventVisible": snap_ci2["inline"]["oldSolventVisible"]}
                    esc_ok = bool((inline_after_esc["input"] is None or not inline_after_esc["input"].get("visible")) and inline_after_esc["rowCount"] == row_count0 and not inline_after_esc["dirty"] and inline_after_esc["pillTexts"] == pill_texts0 and not inline_after_esc["oldEditorVisible"] and not inline_after_esc["oldSolventVisible"])
                    check(rid + ".condition_pill_esc_closes_readonly", esc_ok, {"before": {"rowCount": row_count0, "pillTexts": pill_texts0}, "after": inline_after_esc})

                    # --- solvent pill inline editor + Cancel button (no dirty, no save)
                    page.locator('#conditionPills .cx-pill[data-pill-kind="solvent"]').click()
                    wait_inline_in_row("solvent", 3000)
                    page.wait_for_timeout(160)
                    snap_cs = snapshot(); csi = snap_cs["inline"]; cs_in = csi.get("input") or {}
                    solvent_inline_ok = bool(cs_in.get("visible") and cs_in.get("rowGroup") == "solvent" and norm_name("CH2Cl2") in norm_name(cs_in.get("value") or "") and csi.get("save") and csi["save"]["visible"] and csi.get("cancel") and csi["cancel"]["visible"] and csi.get("del") and csi["del"]["visible"])
                    if (snap_cs["activeElement"] or {}).get("id") != "condInlineInput":
                        try: page.locator("#condInlineInput").click()
                        except Exception: pass
                        page.wait_for_timeout(80)
                    page.locator("#condInlineCancel").click()
                    wait_inline_closed(2500)
                    page.wait_for_timeout(170)
                    snap_cs2 = snapshot()
                    cs_after = {"rowCount": len(snap_cs2["condRows"]), "dirty": bool(snap_cs2.get("state", {}).get("dirty")), "inputVisible": bool((snap_cs2["inline"].get("input") or {}).get("visible")), "pillTexts": [p["text"] for r in snap_cs2["condRows"] for p in r["pills"]]}
                    check(rid + ".condition_pill_cancel_closes_readonly", bool(solvent_inline_ok and cs_after["rowCount"] == row_count0 and not cs_after["dirty"] and not cs_after["inputVisible"] and cs_after["pillTexts"] == pill_texts0), {"inlineOpen": {"input": cs_in, "row": csi.get("input", {}).get("rowGroup") if csi.get("input") else None, "save": csi.get("save"), "cancel": csi.get("cancel"), "delete": csi.get("del")}, "after": cs_after})

                    # --- header "+ 添加" button opens the additive inline editor; Esc closes
                    page.locator("#btnAddCondition").click()
                    wait_inline_in_row("additive", 3000)
                    page.wait_for_timeout(160)
                    snap_ca = snapshot(); cai = snap_ca["inline"]; ca_in = cai.get("input") or {}
                    add_open_ok = bool(ca_in.get("visible") and ca_in.get("rowGroup") == "additive" and cai.get("save") and cai["save"]["visible"] and cai.get("cancel") and cai["cancel"]["visible"] and (cai.get("del") is None or not cai["del"].get("visible") or cai["del"].get("disabled")) and not cai["oldEditorVisible"])
                    if (snap_ca["activeElement"] or {}).get("id") != "condInlineInput":
                        try: page.locator("#condInlineInput").click()
                        except Exception: pass
                        page.wait_for_timeout(80)
                    page.screenshot(path=str(shots / "workbench_v4_condition_inline_add.png"))
                    page.keyboard.press("Escape")
                    wait_inline_closed(2500)
                    page.wait_for_timeout(170)
                    snap_ca2 = snapshot()
                    ca_after = {"rowCount": len(snap_ca2["condRows"]), "dirty": bool(snap_ca2.get("state", {}).get("dirty")), "pillTexts": [p["text"] for r in snap_ca2["condRows"] for p in r["pills"]]}
                    check(rid + ".condition_add_opens_inline_editor_and_esc_closes", bool(add_open_ok and ca_after["rowCount"] == row_count0 and not ca_after["dirty"] and ca_after["pillTexts"] == pill_texts0), {"inlineOpen": {"input": ca_in, "save": cai.get("save"), "delete": cai.get("del"), "cancel": cai.get("cancel"), "addBtn": cai.get("addBtn")}, "after": ca_after, "addOpenOk": add_open_ok})

                    # --- row "+" button opens the inline editor for that row; Cancel closes
                    row_add = page.locator('.cx-cond-add[data-add-group="catalyst"]').first
                    row_add_ok = False; row_add_detail = {}
                    if row_add.count():
                        row_add.click()
                        try:
                            wait_inline_in_row("catalyst", 3000); row_add_ok = True
                        except PlaywrightTimeoutError:
                            row_add_ok = False
                        page.wait_for_timeout(150)
                        snap_ra = snapshot(); rai = snap_ra["inline"]; ra_in = rai.get("input") or {}
                        if (snap_ra["activeElement"] or {}).get("id") != "condInlineInput":
                            try: page.locator("#condInlineInput").click()
                            except Exception: pass
                            page.wait_for_timeout(80)
                        page.locator("#condInlineCancel").click()
                        wait_inline_closed(2500); page.wait_for_timeout(150)
                        snap_ra2 = snapshot()
                        ra_after = {"rowCount": len(snap_ra2["condRows"]), "dirty": bool(snap_ra2.get("state", {}).get("dirty")), "pillTexts": [p["text"] for r in snap_ra2["condRows"] for p in r["pills"]]}
                        row_add_detail = {"opened": row_add_ok, "rowGroup": ra_in.get("rowGroup"), "inputVisible": ra_in.get("visible"), "save": rai.get("save"), "cancel": rai.get("cancel"), "after": ra_after}
                        row_add_ok = bool(row_add_ok and ra_in.get("visible") and ra_in.get("rowGroup") == "catalyst" and ra_after["rowCount"] == row_count0 and not ra_after["dirty"] and ra_after["pillTexts"] == pill_texts0)
                    check(rid + ".condition_row_add_opens_inline_editor_and_cancel_closes", row_add_ok, row_add_detail)

                elif rid == "RXN-507810":
                    tv0 = input_value("temperatureInput")
                    page.locator('.cx-metric-scalar[data-field="temperature_c"] .cx-metric-head').click()
                    wait_scalar_edit("temperature_c")
                    page.wait_for_timeout(140)
                    act = active_details(); snap_ed = snapshot()
                    sel_all = bool(act and act["id"] == "temperatureInput" and len(act["value"] or "") > 0 and act["selectionStart"] == 0 and act["selectionEnd"] == len(act["value"] or "") and any(c["dataField"] == "temperature_c" for c in snap_ed["editingCards"]))
                    page.keyboard.press("Escape")
                    wait_scalar_closed("temperature_c")
                    page.wait_for_timeout(130)
                    after_val = input_value("temperatureInput"); after_dirty = is_dirty()
                    check(rid + ".existing_temperature_click_selects_all_and_esc_restores", bool(sel_all and numeric_input_matches(after_val, tv0) and not after_dirty), {"baseline": tv0, "active": act, "editingCards": snap_ed["editingCards"], "valueAfterEsc": after_val, "dirtyAfterEsc": after_dirty})

                    f = click_chip({"rid": rid, "doc": "W2176528826-si-2", "page": 2, "ev": "123"})
                    st2 = state(); opened_docs.add(st2["pane"]["docId"])
                    g_ev = geometry({"reaction_id": rid, "page": 2}, "123")
                    case_out["evidence_click"] = {"chip": "SI p.2 · structure", "ev": "123", "doc": st2["pane"]["docId"], "page": st2["pane"]["page"], "active": st2["evidenceActiveId"], "flash_count": f, "geometry": g_ev}
                    check(rid + ".chip_click_scroll_flash_geometry", bool(f >= 1 and g_ev["aligned"] and st2["evidenceActiveId"] == "123" and st2["pane"]["docId"] == "W2176528826-si-2" and st2["pane"]["page"] == 2), {"flash_count": f, "aligned": g_ev["aligned"], "max_abs_error": g_ev.get("max_abs_error"), "pane": st2["pane"], "active": st2["evidenceActiveId"]})

                else:  # RXN-255982
                    tv0 = input_value("timeInput")
                    page.locator('.cx-metric-scalar[data-field="time_h"] .cx-metric-head').click()
                    wait_scalar_edit("time_h")
                    page.wait_for_timeout(140)
                    act = active_details(); snap_ed = snapshot()
                    sel_all = bool(act and act["id"] == "timeInput" and len(act["value"] or "") > 0 and act["selectionStart"] == 0 and act["selectionEnd"] == len(act["value"] or "") and any(c["dataField"] == "time_h" for c in snap_ed["editingCards"]))
                    page.keyboard.press("Escape")
                    wait_scalar_closed("time_h")
                    page.wait_for_timeout(130)
                    after_val = input_value("timeInput"); after_dirty = is_dirty()
                    check(rid + ".existing_time_click_selects_all_and_esc_restores", bool(sel_all and numeric_input_matches(after_val, tv0) and not after_dirty), {"baseline": tv0, "active": act, "editingCards": snap_ed["editingCards"], "valueAfterEsc": after_val, "dirtyAfterEsc": after_dirty})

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
                    page.screenshot(path=str(shots / ("workbench_v4_" + rid + "_hover.png")))
                    page.mouse.move(520, 430)
                    page.wait_for_function("""() => document.querySelectorAll(".cx-pdf-highlight.is-hover").length === 0""", timeout=5000)
                    hover_after_leave = page.locator(".cx-pdf-highlight.is-hover").count()
                    f0 = click_chip({"rid": rid, "doc": "W4362736944-main", "page": 2, "ev": "9"})
                    f1 = click_chip({"rid": rid, "doc": "W4362736944-si", "page": 15, "ev": "10"})
                    st2 = state(); opened_docs.add(st2["pane"]["docId"])
                    g_ev = geometry({"reaction_id": rid, "page": 15}, "10")
                    case_out["evidence_hover"] = {"chip": "SI p.15 · conditions", "ev": "10", "doc": "W4362736944-si", "page": 15, "active": "10", "hover_highlight_count": hover_hls, "hover_after_leave": hover_after_leave, "hover_state_pane": {"docId": hover_state["pane"]["docId"], "page": hover_state["pane"]["page"], "evidenceActiveId": hover_state["evidenceActiveId"]}}
                    case_out["evidence_click"] = {"chip": "SI p.15 · conditions", "ev": "10", "doc": st2["pane"]["docId"], "page": st2["pane"]["page"], "active": st2["evidenceActiveId"], "flash_count": f1, "geometry": g_ev, "return_main_flash_count": f0}
                    check(rid + ".chip_hover_pulses_then_clears", bool(hover_hls == 1 and hover_after_leave == 0 and hover_state["pane"]["docId"] == "W4362736944-si" and hover_state["pane"]["page"] == 15 and hover_state["evidenceActiveId"] == "10"), case_out["evidence_hover"])
                    check(rid + ".chip_click_scroll_flash_geometry", bool(f0 >= 1 and f1 >= 1 and g_ev["aligned"] and st2["evidenceActiveId"] == "10" and st2["pane"]["docId"] == "W4362736944-si" and st2["pane"]["page"] == 15), {"flash_count": f1, "return_main_flash_count": f0, "aligned": g_ev["aligned"], "max_abs_error": g_ev.get("max_abs_error"), "pane": st2["pane"], "active": st2["evidenceActiveId"]})

                # Never carry local dirty state into the next case.
                if is_dirty():
                    try:
                        reload_case(case)
                    except Exception:
                        pass
                case_out["post_interactions"] = {"currentId": state().get("currentId"), "dirty": state().get("dirty"), "active": state().get("evidenceActiveId")}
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
              return {open: d.open, title: title ? title.innerText.trim() : null, meta: meta ? meta.innerText.trim() : null, listChildren: list ? list.children.length : 0, rowLike: rows.length, ariaExpandedOpen: qbtn ? qbtn.getAttribute("aria-expanded") : null, text: list ? list.innerText.slice(0, 300) : ""};
            }""")
            page.screenshot(path=str(shots / "workbench_v4_queue_dialog.png"))
            page.keyboard.press("Escape")
            page.wait_for_function("""() => { const d = document.querySelector("#queueDialog"); return !!(d && !d.open); }""", timeout=5000)
            page.wait_for_function("""() => document.querySelector('#queueBtn').getAttribute('aria-expanded') === 'false'""", timeout=3000)
            queue["closedByEsc"] = True
            queue["ariaExpandedAfterClose"] = page.evaluate("""() => document.querySelector("#queueBtn").getAttribute("aria-expanded")""")
            report["queue_dialog"] = queue
            check("queue.dialog_opens_lists_rows_and_closes", bool(queue["open"] and queue["rowLike"] >= 1 and queue["listChildren"] >= 1 and queue["closedByEsc"] and queue["ariaExpandedOpen"] == "true" and queue["ariaExpandedAfterClose"] == "false"), queue)

            # ------------------------------------------------------ more menu (read-only; inspect only)
            page.locator("#moreBtn").click()
            page.wait_for_function("""() => { const d = document.querySelector("#moreDialog"); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(350)
            menu = page.evaluate(r"""() => {
              const d = document.querySelector("#moreDialog"); const out = {};
              for (const id of ["btnSave", "notesMenuBtn", "btnNeedsFix", "btnReject", "rawJsonBtn", "reextractBtn", "resetDraftBtn"]) {
                const el = d.querySelector("#" + id); if (!el) { out[id] = null; continue; }
                const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
                out[id] = {text: (el.innerText || "").replace(/\s+/g, " ").trim(), disabled: !!el.disabled, visible: r.width > 0 && r.height > 0 && s.display !== "none" && s.visibility !== "hidden"};
              }
              const mbtn = document.querySelector("#moreBtn");
              const nd = document.querySelector("#notesDialog");
              return {open: d.open, items: out, ariaExpandedOpen: mbtn ? mbtn.getAttribute("aria-expanded") : null, notesDialogOpen: !!(nd && nd.open)};
            }""")
            page.screenshot(path=str(shots / "workbench_v4_more_menu.png"))
            page.keyboard.press("Escape")
            page.wait_for_function("""() => { const d = document.querySelector("#moreDialog"); return !!(d && !d.open); }""", timeout=5000)
            page.wait_for_function("""() => document.querySelector('#moreBtn').getAttribute('aria-expanded') === 'false'""", timeout=3000)
            menu["closedByEsc"] = True
            menu["ariaExpandedAfterClose"] = page.evaluate("""() => document.querySelector("#moreBtn").getAttribute("aria-expanded")""")
            report["more_menu"] = menu
            core_menu = ["btnSave", "notesMenuBtn", "btnNeedsFix", "btnReject", "rawJsonBtn", "reextractBtn", "resetDraftBtn"]
            menu_ok = bool(menu["open"] and menu["closedByEsc"] and menu.get("ariaExpandedOpen") == "true" and menu.get("ariaExpandedAfterClose") == "false" and all(menu["items"].get(i) and menu["items"][i]["visible"] for i in core_menu) and all(menu["items"].get(i) and menu["items"][i]["visible"] and not menu["items"][i]["disabled"] for i in ("notesMenuBtn", "btnNeedsFix", "btnReject", "rawJsonBtn", "reextractBtn")) and menu["items"]["btnSave"]["disabled"] and menu["items"]["resetDraftBtn"]["disabled"])
            check("more.menu_actions_present_and_readonly_close", menu_ok, menu)

            # ------------------------------------------------------ notes dialog: #moreBtn -> #notesMenuBtn -> #notesDialog
            page.evaluate("async () => { await window.__chemex.selectReaction('RXN-933201'); }")
            wait_current("RXN-933201")
            page.wait_for_timeout(650)
            detail_933 = get_json(base, "/api/reaction?rxn=RXN-933201")
            notes_expected = (detail_933.get("payload") or {}).get("notes") or ""
            page.locator("#moreBtn").click()
            page.wait_for_function("""() => { const d = document.querySelector("#moreDialog"); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(150)
            notes_menu_btn = page.locator("#notesMenuBtn")
            assert notes_menu_btn.count() == 1, "notesMenuBtn missing"
            notes_menu_btn.click()
            page.wait_for_function("""() => { const d = document.querySelector("#notesDialog"); return !!(d && d.open); }""", timeout=5000)
            page.wait_for_timeout(380)
            notes_open = page.evaluate("""() => {
              const d = document.querySelector('#notesDialog'); const t = d ? d.querySelector('#notesInput') : null;
              const r = t ? t.getBoundingClientRect() : null; const s = t ? getComputedStyle(t) : null;
              const title = d.querySelector('#notesDialogTitle'); const save = d.querySelector('#notesSaveBtn');
              const more = document.querySelector('#moreDialog');
              return {open: !!(d && d.open), textareaVisible: !!(r && r.width>0 && r.height>0 && s.display !== 'none' && s.visibility !== 'hidden'),
                      valueLength: t ? String(t.value||'').length : -1, value: t ? t.value : null,
                      title: title ? title.innerText.trim() : null, saveText: save ? save.innerText.trim() : null,
                      saveVisible: save ? (save.getBoundingClientRect().width>0) : false,
                      moreDialogOpen: !!(more && more.open), active: document.activeElement ? document.activeElement.id : ''};
            }""")
            page.screenshot(path=str(shots / "workbench_v4_notes_dialog.png"))
            notes_ok = bool(notes_open["open"] and notes_open["textareaVisible"] and notes_open["value"] == notes_expected and notes_open["saveVisible"] and not notes_open["moreDialogOpen"])
            check("notes.dialog_opens_via_more_notesMenuBtn_with_notesInput", notes_ok, {"open": notes_open["open"], "textareaVisible": notes_open["textareaVisible"], "valueLength": notes_open["valueLength"], "expectedLength": len(notes_expected), "valueMatchesPayload": notes_open["value"] == notes_expected, "title": notes_open["title"], "saveText": notes_open["saveText"], "saveVisible": notes_open["saveVisible"], "moreDialogOpen": notes_open["moreDialogOpen"], "moreBtnAriaExpanded": page.locator('#moreBtn').get_attribute('aria-expanded'), "active": notes_open["active"]})
            page.keyboard.press("Escape")
            page.wait_for_function("""() => { const d = document.querySelector("#notesDialog"); return !!(d && !d.open); }""", timeout=5000)
            page.wait_for_timeout(220)
            notes_closed = page.evaluate("""() => {
              const d = document.querySelector('#notesDialog'); const t = document.querySelector('#notesInput');
              const r = t ? t.getBoundingClientRect() : null; const s = t ? getComputedStyle(t) : null;
              const s0 = window.__chemex.getState();
              return {open: !!(d && d.open), textareaVisible: !!(r && r.width>0 && r.height>0 && s.display !== 'none' && s.visibility !== 'hidden'), dirty: !!s0.dirty};
            }""")
            report["notes_dialog"] = {"open": {k: v for k, v in notes_open.items() if k != "value"}, "closed": notes_closed, "expectedLength": len(notes_expected), "valueMatchesPayload": notes_open["value"] == notes_expected}
            check("notes.dialog_esc_closes_without_dirty_or_write", bool(not notes_closed["open"] and not notes_closed["textareaVisible"] and not notes_closed["dirty"]), notes_closed)

            # ------------------------------------------------------ optional trace -> notes edit link
            trace_link_detail = {"present": False}
            trace_link_ok = True
            try:
                page.locator("#traceBtn").click()
                wait_trace(True, 3000)
                page.wait_for_timeout(140)
                tb = page.locator("#traceEditNotesBtn")
                present = bool(tb.count() == 1 and tb.is_visible())
                trace_link_detail["present"] = present
                if present:
                    tb.click()
                    page.wait_for_function("""() => { const d = document.querySelector('#notesDialog'); return !!(d && d.open); }""", timeout=5000)
                    page.wait_for_timeout(260)
                    vis = page.evaluate("""() => { const t=document.querySelector('#notesInput'); if(!t) return false; const r=t.getBoundingClientRect(); const s=getComputedStyle(t); return r.width>0 && r.height>0 && s.display!=='none' && s.visibility!=='hidden'; }""")
                    trace_link_detail["notesDialogOpened"] = True
                    trace_link_detail["notesInputVisible"] = vis
                    page.keyboard.press("Escape")
                    page.wait_for_function("""() => { const d=document.querySelector('#notesDialog'); return !!(d && !d.open); }""", timeout=5000)
                    page.wait_for_timeout(200)
                    moved = page.evaluate("""() => { const a=document.activeElement; return !!(a && a.closest && a.closest('#tracePopover')); }""")
                    if trace_visible_now().get("visible"):
                        page.mouse.move(420, 24); page.wait_for_timeout(60)
                        page.keyboard.press("Escape"); page.wait_for_timeout(160)
                    trace_link_detail["closedAfter"] = not trace_visible_now().get("visible")
                    trace_link_ok = bool(vis and trace_link_detail["closedAfter"])
                else:
                    page.mouse.move(420, 24); page.wait_for_timeout(60)
                    page.keyboard.press("Escape"); page.wait_for_timeout(160)
            except Exception as exc:
                trace_link_detail["error"] = repr(exc)
                trace_link_ok = False
                try:
                    page.keyboard.press("Escape"); page.wait_for_timeout(150)
                    page.mouse.move(420, 24)
                except Exception:
                    pass
            if trace_visible_now().get("visible"):
                try:
                    page.keyboard.press("Escape"); page.wait_for_timeout(150)
                except Exception:
                    pass
            check("notes.trace_popover_edit_notes_link_optional", bool(trace_link_ok), trace_link_detail)

            # ------------------------------------------------------ responsive: 1360 / 1280x900
            responsive = {}
            page.set_viewport_size({"width": 1360, "height": 900}); page.wait_for_timeout(480)
            s1360 = snapshot()
            page.set_viewport_size({"width": 1280, "height": 900}); page.wait_for_timeout(480)
            s1280 = snapshot()
            page.screenshot(path=str(shots / "workbench_v4_1280_933201.png"))
            responsive["listSummary"] = {"1360": s1360["listSummary"], "1280": s1280["listSummary"], "dock1280": s1280["rects"]["dock"], "docMetrics1280": s1280["docMetrics"]}
            _ls_expected = "筛选 " + str(runtime_total) + " / " + str(runtime_total) + " 条"
            check("responsive.listSummary_visible_at_1280_1360", bool(s1360["listSummary"]["visible"] and s1360["listSummary"]["text"] == _ls_expected and s1280["listSummary"]["visible"] and s1280["listSummary"]["text"] == _ls_expected), {**responsive["listSummary"], "expected": _ls_expected})

            pr1280 = s1280["rects"]["panel"]; dr1280 = s1280["rects"]["dock"]; br1280 = s1280["rects"]["body"]
            bs1280 = s1280["bodyScroll"]; dm1280 = s1280["docMetrics"]
            last_bottom1280 = s1280["rects"]["fieldsLastBottom"]
            gap_last1280 = round(dr1280["top"] - last_bottom1280, 2) if dr1280 and last_bottom1280 is not None else None
            gap_dock1280 = round(pr1280["bottom"] - dr1280["bottom"], 2) if pr1280 and dr1280 else None
            fit1280 = bool(bs1280 and abs(bs1280["scrollHeight"] - bs1280["clientHeight"]) <= 1 and bs1280["top"] == 0)
            no_vscroll1280 = bool(dm1280["docScrollHeight"] <= dm1280["innerHeight"] + 1 and dm1280["scrollY"] == 0)
            no_hscroll1280 = bool(dm1280["docScrollWidth"] <= dm1280["innerWidth"] + 1 and bs1280 and bs1280["scrollWidth"] <= bs1280["clientWidth"] + 1 and len(s1280["reviewOverflow"]) == 0)
            gap1280_ok = bool(gap_last1280 is not None and 0 <= gap_last1280 <= LAST_CARD_TO_DOCK_ALLOWED[1] and gap_dock1280 is not None and 0 <= gap_dock1280 <= DOCK_BOTTOM_GAP_ALLOWED[1])
            layout1280_ok = bool(fit1280 and no_vscroll1280 and no_hscroll1280 and gap1280_ok)
            responsive["1280x900"] = {"bodyScroll": bs1280, "docMetrics": dm1280, "scheme": s1280["scheme"]["rect"], "schemeCss": {"flexGrow": s1280["scheme"]["css"].get("flexGrow")}, "fieldsLastBottom": last_bottom1280, "dockTop": dr1280["top"], "lastCardToDockPx": gap_last1280, "dockBottomGapPx": gap_dock1280, "reviewOverflow": s1280["reviewOverflow"], "panelRect": pr1280, "bodyRect": br1280, "dockRect": dr1280, "fits": fit1280, "noDocVScroll": no_vscroll1280, "noHScroll": no_hscroll1280, "gapOk": gap1280_ok}
            check("responsive.1280x900_no_scroll_no_overflow_no_blank", layout1280_ok, responsive["1280x900"])
            check("responsive.1280x900_scheme_still_substantial", bool(s1280["scheme"]["rect"] and s1280["scheme"]["rect"]["height"] >= 280 and "is-unresolved" not in (s1280["scheme"]["classes"] or "")), {"schemeRect": s1280["scheme"]["rect"], "classes": s1280["scheme"]["classes"]})

            # ------------------------------------------------------ responsive: 1024x768 (933201 usable, may scroll)
            page.set_viewport_size({"width": 1024, "height": 768}); page.wait_for_timeout(520)
            s1024 = snapshot()
            page.screenshot(path=str(shots / "workbench_v4_1024_933201.png"))
            dm1024 = s1024["docMetrics"]; bs1024 = s1024["bodyScroll"]
            cards_1024_ok = bool(len(s1024["metricCards"]) == 5 and all(c["visible"] and c["rect"] and c["rect"]["width"] > 20 and c["rect"]["height"] > 20 for c in s1024["metricCards"]))
            no_hscroll1024 = bool(dm1024["docScrollWidth"] <= dm1024["innerWidth"] + 1 and bs1024 and bs1024["scrollWidth"] <= bs1024["clientWidth"] + 1 and len(s1024["reviewOverflow"]) == 0)
            usable1024 = bool(cards_1024_ok and s1024["trace"]["btn"] and s1024["trace"]["btn"]["visible"] and s1024["rects"]["dock"] and s1024["rects"]["dock"]["width"] > 0 and s1024["rects"]["dock"]["height"] > 0 and s1024["flags"]["dockInPanel"] and (s1024["scheme"]["rect"] or {}).get("height", 0) > 100 and s1024["rects"]["actionbar"] and s1024["rects"]["actionbar"]["width"] > 0 and no_hscroll1024)
            responsive["1024x768_933201"] = {"viewport": dm1024, "bodyScroll": bs1024, "scheme": s1024["scheme"]["rect"], "panelRect": s1024["rects"]["panel"], "dockRect": s1024["rects"]["dock"], "cardsVisible": cards_1024_ok, "traceBtnVisible": s1024["trace"]["btn"]["visible"] if s1024["trace"]["btn"] else None, "noHScroll": no_hscroll1024, "reviewOverflow": s1024["reviewOverflow"]}
            check("responsive.1024x768_933201_usable_no_horizontal_overflow", usable1024, responsive["1024x768_933201"])

            # 1024x768 RXN-255982: 4 evidence chips wrap inside the dock; dock pins while body scrolls
            page.evaluate("async () => { await window.__chemex.selectReaction('RXN-255982'); }")
            wait_current("RXN-255982")
            page.wait_for_timeout(600)
            s1024b = snapshot()
            dock1024 = s1024b["rects"]["dock"]; panel1024 = s1024b["rects"]["panel"]; chips1024 = s1024b["chips"]
            tops = sorted(set(round(c["rect"]["top"], 1) for c in chips1024 if c["rect"]))
            row_counts = {str(t): sum(1 for c in chips1024 if c["rect"] and abs(c["rect"]["top"] - t) < 0.6) for t in tops}
            all_in_dock = all(c["rect"] and c["inDock"] and c["rect"]["left"] >= dock1024["left"] - 1 and c["rect"]["right"] <= dock1024["right"] + 1 and c["rect"]["top"] >= dock1024["top"] - 1 and c["rect"]["bottom"] <= dock1024["bottom"] + 1 for c in chips1024) if dock1024 else False
            gap1024 = round(panel1024["bottom"] - dock1024["bottom"], 2) if panel1024 and dock1024 else None
            dm1024b = s1024b["docMetrics"]; bs1024b = s1024b["bodyScroll"]
            no_hscroll1024b = bool(dm1024b["docScrollWidth"] <= dm1024b["innerWidth"] + 1 and bs1024b and bs1024b["scrollWidth"] <= bs1024b["clientWidth"] + 1 and len(s1024b["reviewOverflow"]) == 0)
            wrap_ok = bool(len(chips1024) == 4 and len(tops) == 2 and all_in_dock and s1024b["flags"]["dockInPanel"] and s1024b["flags"]["chipsHostInDock"] and 60 <= dock1024["height"] <= 115 and s1024b["flags"]["chipsOutsideDock"] == 0 and gap1024 is not None and 0 <= gap1024 <= 16 and no_hscroll1024b)
            responsive["1024x768_255982_4chips"] = {"viewport": dm1024b, "panel": panel1024, "dock": dock1024, "dockCss": s1024b["css"]["dock"], "chipsHost": s1024b["rects"]["evidenceChipsHost"], "chips": chips1024, "chipRows": len(tops), "rowTops": tops, "rowCounts": row_counts, "allChipsInsideDock": all_in_dock, "dockGapPx": gap1024, "bodyScroll": bs1024b, "noHScroll": no_hscroll1024b, "reviewOverflow": s1024b["reviewOverflow"]}
            page.screenshot(path=str(shots / "workbench_v4_1024_255982_chips.png"))
            check("responsive.1024x768_255982_4chips_wrap_two_rows_in_dock", wrap_ok, responsive["1024x768_255982_4chips"])

            before_scroll = s1024b
            page.evaluate("() => { const b = document.querySelector('#reviewBody'); b.scrollTop = b.scrollHeight; }")
            page.wait_for_timeout(380)
            after_scroll = snapshot()
            scrollable = bool(before_scroll["bodyScroll"]["scrollHeight"] > before_scroll["bodyScroll"]["clientHeight"] + 1)
            if scrollable:
                dock_pinned = bool(after_scroll["bodyScroll"]["top"] > before_scroll["bodyScroll"]["top"] and after_scroll["bodyScroll"]["scrollHeight"] > after_scroll["bodyScroll"]["clientHeight"] and abs(after_scroll["rects"]["dock"]["top"] - before_scroll["rects"]["dock"]["top"]) <= 1 and abs(after_scroll["rects"]["dock"]["bottom"] - before_scroll["rects"]["dock"]["bottom"]) <= 1 and after_scroll["flags"]["dockInPanel"])
            else:
                dock_pinned = bool(after_scroll["flags"]["dockInPanel"] and after_scroll["rects"]["dock"]["height"] > 0)
            responsive["dock_body_scroll_1024"] = {"scrollable": scrollable, "bodyScrollBefore": before_scroll["bodyScroll"], "bodyScrollAfter": after_scroll["bodyScroll"], "dockBefore": before_scroll["rects"]["dock"], "dockAfter": after_scroll["rects"]["dock"], "dockPositionCss": before_scroll["css"]["dock"]["position"], "panel": panel1024}
            page.screenshot(path=str(shots / "workbench_v4_1024_dock_scrolled.png"))
            check("dock.stays_pinned_while_reviewBody_scrolls_1024", dock_pinned, responsive["dock_body_scroll_1024"])

            # ------------------------------------------------------ responsive: 820x900 single column
            page.set_viewport_size({"width": 820, "height": 900}); page.wait_for_timeout(520)
            page.evaluate("async () => { await window.__chemex.selectReaction('RXN-933201'); }")
            wait_current("RXN-933201")
            page.evaluate("async () => { await window.__chemex.selectReaction('RXN-255982'); }")
            wait_current("RXN-255982")
            page.wait_for_timeout(720)
            s820 = snapshot()
            page.evaluate("() => window.scrollTo(0, document.documentElement.scrollHeight)")
            page.wait_for_timeout(380)
            s820_scrolled = snapshot()
            page.screenshot(path=str(shots / "workbench_v4_820_single_column.png"))
            dock820b = s820["rects"]["dock"]; dock820a = s820_scrolled["rects"]["dock"]
            in_view_820 = bool(dock820a and dock820a["top"] >= 0 and dock820a["bottom"] <= 900 + 1)
            single_col_ok = bool(s820["flags"]["dockInPanel"] and dock820b and dock820b["width"] > 0 and s820["docMetrics"]["docScrollWidth"] <= 820 + 1 and in_view_820 and s820_scrolled["docMetrics"]["scrollY"] > 0)
            responsive["820_single_column"] = {"viewport": s820["docMetrics"], "panel": s820["rects"]["panel"], "dock": dock820b, "dockAfterWindowScroll": dock820a, "dockPositionCss": s820["css"]["dock"]["position"], "scrollYAfter": s820_scrolled["docMetrics"]["scrollY"], "inViewportAfterScroll": in_view_820, "chips": s820["chips"], "docMetrics": s820["docMetrics"]}
            check("responsive.820_single_column_dock_reachable_no_horizontal_overflow", single_col_ok, responsive["820_single_column"])

            report["responsive"] = responsive
            page.set_viewport_size({"width": 1440, "height": 900}); page.wait_for_timeout(300)
            page.evaluate("() => window.scrollTo(0, 0)")
            report["final_url"] = page.url
            fs_now = state()
            report["final_state"] = {k: fs_now.get(k) for k in ("currentId", "revision", "reviewStatus", "stateKind", "stateLabel", "dirty", "progress")}
            check("final.state_not_dirty", bool(not fs_now.get("dirty")), report["final_state"])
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
    db_files_after = db_file_hashes(db)
    report["db_after"] = db_after
    report["db_files_after"] = db_files_after
    def _bytes_bundle(h):
        out = {}
        for k, v in h.items():
            if k.endswith("-shm"):
                continue
            if k.endswith("-wal"):
                out[k] = (v["sha256"] if v and v.get("size", 0) > 0 else "EMPTY")
            else:
                out[k] = v["sha256"] if v else None
        return out
    db_bytes_ok = _bytes_bundle(db_files_before) == _bytes_bundle(db_files_after)
    report["db_bytes_sha256_unchanged"] = db_bytes_ok
    report["db_hashes"] = {"before": _bytes_bundle(db_files_before), "after": _bytes_bundle(db_files_after), "shm_before": (db_files_before.get(db.name + "-shm") or {}).get("sha256"), "shm_after": (db_files_after.get(db.name + "-shm") or {}).get("sha256")}
    report["db_unchanged"] = db_before == db_after

    check("readonly.db_bytes_sha256_unchanged", db_bytes_ok, report["db_hashes"])
    check("readonly.all_registered_pdfs_unchanged", report["pdf_hashes"]["unchanged_all_registered"], {"opened_doc_ids": sorted(opened_docs)})
    check("readonly.opened_pdfs_unchanged", report["pdf_hashes"]["opened_unchanged"], {"opened_doc_ids": sorted(opened_docs)})
    check("readonly.registered_pdf_sha256_matches_db", all(db_hash_ok.values()), db_hash_ok)
    check("readonly.db_unchanged", report["db_unchanged"], {"before": db_before, "after": db_after})
    check("readonly.no_write_requests", not report["write_requests"], report["write_requests"])
    check("readonly.zero_non_get_requests", not report["non_get_requests"], {"non_get_requests": report["non_get_requests"], "request_methods": report["request_methods"]})
    check("readonly.no_external_requests", not report["external_requests"], report["external_requests"])
    check("browser.no_console_errors", not report["console_errors"], report["console_errors"])
    check("browser.no_console_warnings", not report["console_warnings"], report["console_warnings"])
    check("browser.no_failed_requests", not report["failed_requests"], report["failed_requests"])
    check("browser.no_http_errors", not report["http_errors"], report["http_errors"])
    if report["fatal"]:
        check("browser.flow_completed", False, report["fatal"].splitlines()[-4:])
        report["failed_stage"] = "fatal"

    failed = [c["name"] for c in report["checks"] if not c["ok"]]
    report["failed_checks"] = failed
    report["summary"] = {"total": len(report["checks"]), "passed": len(report["checks"]) - len(failed), "failed": len(failed)}
    report["ok"] = (report["fatal"] is None and not failed)
    report["report_path"] = str(out)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "ok": report["ok"], "out": str(out), "fatal": bool(report["fatal"]), "summary": report["summary"],
        "failed_checks": failed,
        "opened_pdf_unchanged": report["pdf_hashes"]["opened_unchanged"],
        "all_pdf_unchanged": report["pdf_hashes"]["unchanged_all_registered"], "db_unchanged": report["db_unchanged"], "db_bytes_unchanged": db_bytes_ok,
        "write_requests": report["write_requests"], "non_get_requests": report["non_get_requests"],
        "console_errors": report["console_errors"], "console_warnings": report["console_warnings"],
        "cases": [{"reaction": c["reaction_id"], "scheme_h": (c["initial"]["snapshot"]["rects"].get("scheme") or {}).get("height"), "tags": (c["initial"]["snapshot"].get("role") or {}).get("text"), "metric_values": c.get("metric_values"), "evidence_flash": c.get("evidence_click", {}).get("flash_count")} for c in report["cases"]],
    }, ensure_ascii=False, indent=2))
    if report["fatal"]:
        print(report["fatal"], file=sys.stderr)
    if not report["ok"]:
        details = [c for c in report["checks"] if not c["ok"]]
        print(json.dumps(details, ensure_ascii=False)[:8000], file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
