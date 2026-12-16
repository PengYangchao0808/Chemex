import { $, h, clear, button, setText, setHidden } from './dom.js';
import { api, ApiError, probeHealth } from './api.js';
import { openDialog, openConfirm, openChoice, showToast } from './dialogs.js';
import { KetcherAdapter } from './editor.js';
import * as F from './fields.js';

const THEME_KEY = 'chemex-theme';
const REVIEWER_KEY = 'chemex-reviewer';
const TARGET_KEY = 'chemex-import-target';
const TARGET_LABELS = { product: '产物', reactant: '反应物', whole: '整条' };
const PRIMARY_META = {
  confirm: '确认通过', save_changes: '保存修改', reconfirm: '重新确认', passed: '已通过',
};

function readStored(key, fallback = '') {
  try { const v = localStorage.getItem(key); return v === null ? fallback : v; } catch { return fallback; }
}
function writeStored(key, value) {
  try { localStorage.setItem(key, value); } catch { /* storage can be unavailable in hardened hosts */ }
}

const initialTheme = ['auto', 'light', 'dark'].includes(readStored(THEME_KEY, 'auto')) ? readStored(THEME_KEY, 'auto') : 'auto';
const savedTarget = readStored(TARGET_KEY, 'product');
const state = {
  currentId: null,
  loadingId: null,
  records: new Map(),
  list: { items: [], count: 0, total: 0, status: 'pending', q: '' },
  filters: { status: 'pending', q: '' },
  listLoaded: false,
  view: 'data',
  themeSetting: initialTheme,
  theme: 'light',
  hostTheme: null,
  hostContext: { verified: false, leftRecordId: null },
  reviewer: readStored(REVIEWER_KEY, '') || 'local-human',
  connected: true,
  connectionKnown: false,
  booting: true,
  writing: false,
  extracting: false,
  errorBanner: null,
  seq: { list: 0, reaction: 0, health: 0 },
  queueOpen: false,
  queueActiveIndex: 0,
  queueSearchTimer: null,
  menus: { more: false, target: false, importMore: false },
  diagLog: [],
  lastProvider: null,
  adapter: null,
  adapterReady: false,
  adapterError: null,
  ketcherInitStarted: false,
  adapterRecordId: null,
  ketcherLoadingId: null,
  resizeTimer: null,
  imageSeq: 0,
  drawerRefresh: null,
  initialized: false,
};

const q = (selector, root = document) => root.querySelector(selector);
const qa = (selector, root = document) => Array.from(root.querySelectorAll(selector));
function appRoot() { return $('#cxApp'); }
function currentRecord() { return state.currentId ? state.records.get(state.currentId) : null; }

function logDiag(action, details = {}) {
  const rs = currentRecord();
  const entry = {
    at: new Date().toISOString().slice(11, 19), action, record: details.record || state.currentId || null,
    revision: details.revision ?? (rs ? rs.revision : null), outcome: details.outcome || 'ok',
    message: details.message ? String(details.message).slice(0, 400) : null,
  };
  state.diagLog.push(entry);
  if (state.diagLog.length > 40) state.diagLog.splice(0, state.diagLog.length - 40);
}

function themeFromSystem() {
  return window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
}
function detectHostTheme() {
  if (state.hostTheme === 'dark' || state.hostTheme === 'light') return state.hostTheme;
  try {
    const parent = window.parent;
    if (parent && parent !== window && parent.document) {
      const body = parent.document.body;
      if (body && body.classList.contains('theme-dark')) return 'dark';
      if (body && body.classList.contains('theme-light')) return 'light';
    }
  } catch { /* Cross-origin Obsidian parent: system fallback is the honest default. */ }
  return null;
}
function applyTheme() {
  let resolved;
  if (state.themeSetting === 'light' || state.themeSetting === 'dark') resolved = state.themeSetting;
  else resolved = detectHostTheme() || themeFromSystem();
  state.theme = resolved;
  const root = appRoot();
  root.dataset.theme = resolved;
  root.style.colorScheme = resolved;
  document.documentElement.style.colorScheme = resolved;
  document.documentElement.dataset.cxTheme = resolved;
  if (state.menus.more) buildMoreMenu();
}
function setTheme(setting) {
  if (!['auto', 'light', 'dark'].includes(setting)) return;
  state.themeSetting = setting;
  writeStored(THEME_KEY, setting);
  applyTheme();
  // Ketcher stays intentionally light: only the surrounding chrome changes.
  closeMenus();
  renderTopbar();
  showToast(`主题：${setting === 'auto' ? '自动' : setting === 'light' ? '浅色' : '深色'}`, { duration: 1800 });
}

function defaultTextForStructure(structure, reactionSmiles) {
  const s = structure || {};
  const parsed = F.parseReactionRoles(reactionSmiles || F.reactionTextFromStructure(s));
  let reactants = '';
  let products = '';
  if (parsed.kind === 'reaction' || parsed.kind === 'three-part') {
    reactants = parsed.reactants.join('.');
    products = parsed.products.join('.');
  } else {
    reactants = (s.reactants || []).join('.');
    products = (s.products || []).join('.');
  }
  const reaction = reactionSmiles || F.reactionTextFromStructure(s)
    || (reactants || products ? `${reactants}>>${products}` : '');
  return { reactants, products, reaction };
}

function buildRecordState(detail) {
  const structure = F.deepClone((detail.payload && detail.payload.structure) || {});
  const smiles = F.reactionTextFromStructure(structure);
  const draft = F.draftFromPayload(detail.payload);
  const text = defaultTextForStructure(structure, smiles);
  const imageSrc = detail.structure_image || null;
  return {
    id: detail.reaction_id,
    detail,
    revision: detail.revision,
    status: detail.review_status,
    draft,
    baseline: { ...draft },
    evidence: detail.evidence || [],
    last_review: detail.last_review || null,
    review_count: detail.review_count || 0,
    image: { src: imageSrc, status: imageSrc ? 'loading' : 'missing', token: 0 },
    previewFailed: false,
    errors: {},
    editing: null,
    notesExpanded: false,
    notesBefore: null,
    showAllSources: false,
    showAllHints: false,
    scroll: { data: 0, draw: 0 },
    advancedOpen: false,
    lastSaveError: null,
    structure: {
      serverSmiles: smiles,
      appliedSmiles: smiles,
      appliedStructure: structure,
      target: ['product', 'reactant', 'whole'].includes(savedTarget) ? savedTarget : 'product',
      canvasDirty: false, textDirty: false, loadedSmiles: null,
      text: { ...text }, syncedText: { ...text },
      preview: null, previewState: 'none', previewFailed: false,
      restoreSmiles: smiles || text.reaction,
      snapshots: [],
      importProvider: null, importWarnings: [],
      opSeq: 0,
    },
  };
}

function adoptDetail(rs, detail, options = {}) {
  const { resetFields = true, resetStructure = true, previewFailed = false } = options;
  const oldText = rs.structure.text;
  const oldSynced = rs.structure.syncedText;
  const oldTarget = rs.structure.target;
  const oldSnapshots = rs.structure.snapshots;
  const oldScroll = rs.scroll;
  rs.detail = detail;
  rs.revision = detail.revision;
  rs.status = detail.review_status;
  rs.evidence = detail.evidence || [];
  rs.last_review = detail.last_review || null;
  rs.review_count = detail.review_count || 0;
  const freshFields = F.draftFromPayload(detail.payload);
  rs.baseline = { ...freshFields };
  if (resetFields) {
    rs.draft = { ...freshFields };
    rs.errors = {};
    rs.editing = null;
  }
  const structure = F.deepClone((detail.payload && detail.payload.structure) || {});
  const smiles = F.reactionTextFromStructure(structure);
  rs.structure.serverSmiles = smiles;
  rs.structure.appliedStructure = structure;
  rs.structure.appliedSmiles = smiles;
  rs.previewFailed = Boolean(previewFailed);
  rs.image = { src: detail.structure_image || null, status: detail.structure_image ? 'loading' : 'missing', token: rs.image?.token || 0 };
  rs.scroll = oldScroll;
  rs.structure.target = oldTarget;
  rs.structure.snapshots = oldSnapshots;
  if (resetStructure) {
    const text = defaultTextForStructure(structure, smiles);
    rs.structure.canvasDirty = false;
    rs.structure.textDirty = false;
    rs.structure.loadedSmiles = rs.structure.loadedSmiles;
    rs.structure.text = { ...text };
    rs.structure.syncedText = { ...text };
    rs.structure.restoreSmiles = smiles || text.reaction;
    rs.structure.preview = null;
    rs.structure.previewState = 'none';
    rs.structure.previewFailed = false;
  } else {
    rs.structure.text = oldText;
    rs.structure.syncedText = oldSynced;
  }
}

function fieldDirty(rs) { return F.hasDraftChanges(rs.draft, rs.baseline); }
function appliedStructureDirty(rs) { return rs.structure.appliedSmiles !== rs.structure.serverSmiles; }
function pendingStructureWork(rs) { return Boolean(rs.structure.canvasDirty || rs.structure.textDirty); }
function anyUnsaved(rs) {
  return Boolean(rs && (fieldDirty(rs) || appliedStructureDirty(rs) || pendingStructureWork(rs)));
}
function hasAnyUnsaved() {
  for (const rs of state.records.values()) if (anyUnsaved(rs)) return true;
  return false;
}

function primaryActionFor(rs) {
  if (state.view === 'draw') return { kind: 'save_back', label: '保存并返回' };
  if (!rs) return { kind: 'none', label: '确认通过' };
  const dirty = fieldDirty(rs) || appliedStructureDirty(rs);
  if (rs.status === 'human_confirmed' && !dirty) return { kind: 'passed', label: PRIMARY_META.passed };
  if (dirty) {
    return rs.status === 'human_confirmed'
      ? { kind: 'reconfirm', label: PRIMARY_META.reconfirm }
      : { kind: 'save_changes', label: PRIMARY_META.save_changes };
  }
  return { kind: 'confirm', label: PRIMARY_META.confirm };
}

function renderTopbar() {
  const rs = currentRecord();
  const shownId = state.loadingId || (rs ? rs.id : null);
  setText($('#currentId'), shownId || '未选择');
  const dot = $('#queueStatusDot');
  dot.dataset.status = state.connected ? (rs ? rs.status : 'draft') : 'offline';
  dot.title = state.connected ? (rs ? F.statusLabel(rs.status) : '') : '连接已断开';
  const qd = F.queueDisplay(state.list.items, rs ? rs.id : null, state.list.total);
  setText($('#queuePos'), state.loadingId ? '载入中…' : qd.positionText);
  $('#prevBtn').disabled = !rs || Boolean(state.loadingId) || qd.prevDisabled || state.writing;
  $('#nextBtn').disabled = !rs || Boolean(state.loadingId) || qd.nextDisabled || state.writing;
  $('#queueTrigger').setAttribute('aria-label',
    rs ? `打开审核队列。当前 ${rs.id}，${qd.inFilter ? `筛选队列第 ${qd.index + 1} 条，共 ${qd.count} 条` : '当前条不在筛选队列内'}，全库 ${state.list.total} 条` : '打开审核队列');
  $('#tabData').setAttribute('aria-selected', state.view === 'data' ? 'true' : 'false');
  $('#tabDraw').setAttribute('aria-selected', state.view === 'draw' ? 'true' : 'false');
  $('#tabData').tabIndex = state.view === 'data' ? 0 : -1;
  $('#tabDraw').tabIndex = state.view === 'draw' ? 0 : -1;
  const pa = primaryActionFor(rs);
  const primary = $('#btnConfirm');
  primary.textContent = pa.label;
  primary.dataset.action = pa.kind;
  primary.classList.toggle('is-passed', pa.kind === 'passed');
  primary.disabled = pa.kind === 'passed' || pa.kind === 'none' || !rs || !state.connected || state.writing || Boolean(state.loadingId);
  primary.title = rs && pendingStructureWork(rs) && state.view === 'data'
    ? '结构有修改，请先返回结构重绘处理' : '';
  primary.setAttribute('aria-busy', state.writing ? 'true' : 'false');
  $('#moreBtn').disabled = !rs || state.writing || Boolean(state.loadingId);
  $('#queueTrigger').disabled = state.writing || Boolean(state.loadingId);
  const dirty = rs && anyUnsaved(rs);
  setHidden($('#dirtyIndicator'), !dirty);
  if (dirty) setText($('#dirtyIndicator'), '未保存');
  appRoot().setAttribute('aria-busy', state.writing ? 'true' : 'false');
  appRoot().classList.toggle('is-writing', state.writing);
}

function makeOption(value, label) { return h('option', { value, text: label }); }
function populateYieldSelects(rs) {
  const typeSel = $('#yieldTypeSelect');
  const scopeSel = $('#yieldScopeSelect');
  const fill = (sel, options, current) => {
    clear(sel);
    const opts = [...options];
    const val = current === null || current === undefined ? '' : String(current);
    if (!opts.some((o) => o.value === val)) opts.push({ value: val, label: val || '—' });
    for (const o of opts) sel.appendChild(makeOption(o.value, o.label));
    sel.value = val;
  };
  fill(typeSel, F.YIELD_TYPE_OPTIONS, rs.draft.yield_type);
  fill(scopeSel, F.YIELD_SCOPE_OPTIONS, rs.draft.yield_scope);
}

function metricMissing(value) { return value === null || value === undefined || value === ''; }
function displayMetric(key, value) {
  if (metricMissing(value)) return '—';
  if (key === 'ee') {
    if (typeof value === 'number') return `${F.formatNumber(value)}%`;
    const s = String(value).trim();
    if (s.endsWith('%')) return s;
    if (/^[+-]?(?:\d+\.?\d*|\.\d+)$/.test(s)) return `${s}%`;
    return s;
  }
  if (key === 'dr') return String(value);
  if (key === 'outcome') return F.OUTCOME_LABELS[value] || String(value);
  return String(value);
}
function setTriggerValue(trigger, text, missing = false, aria = '') {
  trigger.textContent = text;
  trigger.classList.toggle('is-missing', missing);
  trigger.title = missing ? '补充' : '';
  if (aria) trigger.setAttribute('aria-label', aria);
}
function conditionTrigger(key, label, value) {
  const trigger = $(`#${key === 'solvent' ? 'solvent' : key === 'temperature_c' ? 'temperature' : 'time'}Trigger`);
  const parent = trigger.closest('.cx-condition');
  const missing = metricMissing(value);
  parent.classList.toggle('is-missing', missing);
  trigger.classList.toggle('is-missing', missing);
  clear(trigger);
  if (missing) {
    trigger.appendChild(document.createTextNode('—'));
    trigger.appendChild(h('span', { class: 'cx-missing-text', text: '待补' }));
    trigger.setAttribute('aria-label', `${label}缺失，补充`);
    trigger.title = '补充';
  } else {
    const display = key === 'solvent' ? F.formatSolvent(value) : key === 'temperature_c' ? F.formatTemperature(value) : F.formatTime(value);
    trigger.textContent = display || '—';
    trigger.setAttribute('aria-label', `编辑${label}：${display || '缺失'}`);
    trigger.title = '';
  }
}

function sourceLabelForEvidence(rs, ev) {
  const label = F.parseEntryLabel(rs.detail.payload);
  if (label) return label;
  if (ev) {
    const dt = (ev.doc_type || '').toUpperCase() || ev.doc_id || '文献';
    return `${dt} p.${ev.physical_page || '?'}`;
  }
  return rs.detail.payload.paper_id || '来源';
}

function renderMissingHints(rs) {
  const host = $('#missingHints');
  clear(host);
  const hints = [];
  const errorKeys = Object.keys(rs.errors).filter((k) => rs.errors[k]);
  if (errorKeys.length) {
    const first = errorKeys[0];
    hints.push({ kind: 'error', label: `${errorKeys.length} 项待修正`, focus: first });
  }
  for (const hnt of F.computeMissingHints(rs.draft, rs.detail.payload.flags || [])) hints.push(hnt);
  const visible = rs.showAllHints ? hints : hints.slice(0, 2);
  const addHint = (hnt) => {
    if (hnt.kind === 'missing') {
      const b = h('button', { type: 'button', class: 'cx-hint-btn', dataset: { focus: hnt.focus }, title: '定位并补充' },
        h('span', { class: 'cx-hint-icon', 'aria-hidden': 'true', text: '!' }), hnt.label);
      b.addEventListener('click', () => focusField(rs, hnt.focus));
      host.appendChild(b);
    } else if (hnt.kind === 'verify') {
      host.appendChild(h('span', { class: 'cx-hint-btn is-verify', title: '原始 flags 仍保留入口，需按服务端规则核验' },
        h('span', { class: 'cx-hint-icon', 'aria-hidden': 'true', text: '?' }), hnt.label));
    } else if (hnt.kind === 'error') {
      const b = h('button', { type: 'button', class: 'cx-hint-btn is-danger', dataset: { focus: hnt.focus } },
        h('span', { class: 'cx-hint-icon', 'aria-hidden': 'true', text: '!' }), hnt.label);
      b.addEventListener('click', () => focusField(rs, hnt.focus));
      host.appendChild(b);
    }
  };
  visible.forEach(addHint);
  if (hints.length > 2) {
    const more = h('button', { type: 'button', class: 'cx-source-chip cx-source-more', text: rs.showAllHints ? '收起' : `另有 ${hints.length - 2} 项` });
    more.addEventListener('click', () => { rs.showAllHints = !rs.showAllHints; renderMissingHints(rs); });
    host.appendChild(more);
  }
}

function openEvidenceDrawer(rs) {
  const body = h('div');
  if (!rs.evidence.length) body.appendChild(h('p', { class: 'cx-dialog-text muted', text: '此记录没有可显示的原文证据。' }));
  for (const ev of rs.evidence) {
    const card = h('article', { class: 'cx-evidence-card' });
    const loc = sourceLabelForEvidence(rs, ev);
    const head = h('h3', {}, loc, ` · ${ev.evidence_type || '证据'}`, ev.field_path ? ` · ${ev.field_path}` : '');
    card.appendChild(head);
    if (ev.source_url) {
      const a = h('a', { href: `${ev.source_url}#page=${encodeURIComponent(ev.physical_page || 1)}`, target: '_blank', rel: 'noopener', text: '打开来源 PDF 定位 ↗' });
      a.style.color = 'var(--accent)';
      a.style.fontSize = '12px';
      card.appendChild(a);
    }
    if (ev.image) card.appendChild(h('img', { src: ev.image, alt: '原文证据裁图' }));
    if (ev.source_text) card.appendChild(h('blockquote', { class: 'cx-evidence-quote', text: ev.source_text }));
    body.appendChild(card);
  }
  const dlg = openDialog({ title: `证据 · ${rs.id}`, body, wide: true, footer: [button('关闭', 'cx-btn', () => dlg.close())] });
}

function renderSourceSummary(rs) {
  const host = $('#sourceSummary');
  clear(host);
  const sources = F.summarizeSources(rs.detail.payload, rs.evidence, { last_review: rs.last_review });
  const visible = rs.showAllSources ? sources : sources.slice(0, 2);
  const firstEv = rs.evidence[0];
  for (const src of visible) {
    if (src.kind === 'literature') {
      const loc = sourceLabelForEvidence(rs, firstEv);
      const label = `文献 · ${loc}`;
      if (firstEv && firstEv.source_url) {
        host.appendChild(h('a', { class: 'cx-source-chip is-literature', href: `${firstEv.source_url}#page=${encodeURIComponent(firstEv.physical_page || 1)}`, target: '_blank', rel: 'noopener', title: '打开来源 PDF 定位', text: `${label} ↗` }));
      } else {
        const b = h('button', { class: 'cx-source-chip is-literature', type: 'button', text: label });
        b.addEventListener('click', () => openEvidenceDrawer(rs));
        host.appendChild(b);
      }
    } else if (src.kind === 'unknown') {
      const b = h('button', { class: 'cx-source-chip is-unknown', type: 'button', title: `未知标记：${src.code}`, text: '待核对' });
      b.addEventListener('click', () => { const d = $('#advancedFields'); d.open = true; rs.advancedOpen = true; renderAdvanced(rs); d.scrollIntoView({ block: 'nearest' }); });
      host.appendChild(b);
    } else {
      host.appendChild(h('span', { class: `cx-source-chip is-${src.kind}`, title: src.code ? `依据 ${src.code}` : '', text: src.label }));
    }
  }
  if (sources.length > 2) {
    const more = h('button', { class: 'cx-link-btn cx-source-more', type: 'button', text: rs.showAllSources ? '收起' : `另有 ${sources.length - 2} 项` });
    more.addEventListener('click', () => { rs.showAllSources = !rs.showAllSources; renderSourceSummary(rs); });
    host.appendChild(more);
  }
  if (rs.evidence.length) {
    const ev = h('button', { class: 'cx-source-chip cx-source-more', type: 'button', title: '查看原文证据与引用', text: `证据 ${rs.evidence.length}` });
    ev.addEventListener('click', () => openEvidenceDrawer(rs));
    host.appendChild(ev);
  }
}

function schemeView(rs) {
  if (appliedStructureDirty(rs)) {
    const s = rs.structure;
    if (s.preview) return { src: s.preview, badge: '草稿预览 · 尚未提交', kind: 'draft' };
    if (s.previewFailed) return { placeholder: '已应用到草稿，但预览生成失败', kind: 'failed' };
    return { placeholder: '已应用到草稿 · 正在生成预览…', kind: 'loading' };
  }
  if (rs.previewFailed) return { placeholder: '结构已保存，预览刷新失败', kind: 'failed', retry: true };
  if (rs.image.status === 'failed') return { placeholder: '结构预览加载失败，点击重试', kind: 'failed', retry: true };
  if (rs.image.src) return { src: rs.image.src, badge: rs.image.status === 'loading' ? '预览载入中…' : '', kind: 'server' };
  const status = rs.structure.appliedStructure.structure_status || 'unresolved';
  if (status === 'invalid') return { placeholder: '结构校验未通过，暂无可显示结构', kind: 'missing' };
  return { placeholder: '结构尚未解析，不显示占位图', kind: 'missing' };
}
function renderScheme(rs) {
  const view = schemeView(rs);
  const img = $('#schemeImage');
  const ph = $('#schemePlaceholder');
  const badge = $('#schemeBadge');
  const seq = ++state.imageSeq;
  rs.image.token = seq;
  if (view.src) {
    setHidden(img, true);
    setHidden(ph, false);
    ph.classList.remove('is-error');
    setText(ph, '正在载入结构图…');
    if (badge) { setHidden(badge, !view.badge); if (view.badge) { setText(badge, view.badge); badge.classList.toggle('is-draft', view.kind === 'draft'); } }
    img.onload = () => {
      if (currentRecord() !== rs || rs.image.token !== seq) return;
      if (view.kind === 'server') rs.image.status = 'ready';
      setHidden(img, false);
      setHidden(ph, true);
      if (badge) {
        const loadedBadge = view.kind === 'server' ? '' : (view.badge || '');
        setHidden(badge, !loadedBadge);
        if (loadedBadge) { setText(badge, loadedBadge); badge.classList.toggle('is-draft', view.kind === 'draft'); }
      }
    };
    img.onerror = () => {
      if (currentRecord() !== rs || rs.image.token !== seq) return;
      if (view.kind === 'server') rs.image.status = 'failed';
      setHidden(img, true);
      setHidden(ph, false);
      ph.classList.add('is-error');
      setText(ph, '结构预览加载失败，点击重试');
      if (badge) setHidden(badge, true);
    };
    img.src = view.src;
    img.alt = `RDKit 反应结构图 · ${rs.id}`;
    return;
  }
  img.onload = null; img.onerror = null;
  img.removeAttribute('src');
  setHidden(img, true);
  setHidden(ph, false);
  ph.classList.toggle('is-error', view.kind === 'failed');
  setText(ph, view.placeholder || '暂无可显示结构');
  if (badge) setHidden(badge, true);
}

function renderAdvanced(rs) {
  const host = $('#advancedBody');
  clear(host);
  const p = rs.detail.payload;
  const s = p.structure || {};
  const group = (title, ...children) => {
    const g = h('section', { class: 'cx-adv-group' });
    g.appendChild(h('h3', { class: 'cx-adv-title', text: title }));
    children.forEach((c) => c && g.appendChild(c));
    return g;
  };
  const advField = (key, label) => {
    const missing = metricMissing(rs.draft[key]);
    const btn = h('button', { type: 'button', class: `cx-adv-edit-btn ${missing ? 'is-missing' : ''}`, dataset: { edit: key }, 'aria-label': `编辑${label}`, text: missing ? '—（补充）' : String(rs.draft[key]) });
    const slot = h('div', { id: `advEdit_${key}`, class: 'cx-edit-slot' });
    const err = h('div', { id: `advErr_${key}`, class: 'cx-inline-error', role: 'alert', text: rs.errors[key] || '' });
    if (rs.editing && rs.editing.key === key) renderGenericEditorIn(rs, key, slot);
    return h('div', { style: 'display:flex;flex-direction:column;gap:3px;align-items:flex-start' }, btn, slot, err);
  };
  const grid = h('dl', { class: 'cx-adv-grid' });
  const row = (label, node) => { const d = h('div', { class: 'cx-adv-row' }); d.appendChild(h('dt', { text: label })); const dd = h('dd'); dd.appendChild(node); d.appendChild(dd); grid.appendChild(d); };
  row('产率原文', advField('yield_raw', '产率原文'));
  row('产率下限', advField('yield_lower', '产率下限'));
  row('产率上限', advField('yield_upper', '产率上限'));
  row('产率类型', h('span', { class: 'cx-adv-value', text: rs.draft.yield_type === null || rs.draft.yield_type === '' ? '—' : (F.YIELD_TYPE_OPTIONS.find((o) => o.value === rs.draft.yield_type)?.label || rs.draft.yield_type) }));
  row('产率范围', h('span', { class: 'cx-adv-value', text: rs.draft.yield_scope === null || rs.draft.yield_scope === '' ? '—' : (F.YIELD_SCOPE_OPTIONS.find((o) => o.value === rs.draft.yield_scope)?.label || rs.draft.yield_scope) }));
  host.appendChild(group('产率账本', grid));
  const flags = Array.isArray(p.flags) ? p.flags : [];
  const ul = h('ul', { class: 'cx-adv-code' });
  if (!flags.length) ul.appendChild(h('li', { class: 'cx-subtle', text: '无 flags' }));
  flags.forEach((flag) => ul.appendChild(h('li', {}, h('code', { text: flag }))));
  host.appendChild(group('原始 flags', ul));
  const structText = s.reaction_smiles || F.reactionTextFromStructure(s) || '—';
  const pre = h('pre', { class: 'cx-structure-text', tabindex: '0', text: structText });
  const copy = button('复制结构文本', 'cx-btn cx-btn-small', async () => {
    const ok = await copyToClipboard(structText);
    showToast(ok ? '结构文本已复制' : '复制失败，请手动选择文本', { kind: ok ? 'ok' : 'warn', duration: 2200 });
  });
  const edit = button('编辑结构 →', 'cx-btn cx-btn-small', () => { switchView('draw'); setTimeout(() => openSmilesDrawer(rs), 60); });
  host.appendChild(group('结构文本', pre, h('div', { class: 'cx-copy-row' }, copy, edit)));
  const ids = h('dl', { class: 'cx-adv-ids' });
  const idRow = (k, v) => { ids.appendChild(h('dt', { text: k })); ids.appendChild(h('dd', { text: v === null || v === undefined || v === '' ? '—' : String(v) })); };
  idRow('reaction_id', rs.id);
  idRow('paper_id', p.paper_id || '—');
  idRow('entry_label', p.entry_label || '—');
  idRow('reaction_role', p.reaction_role || '—');
  idRow('tier', p.tier === null || p.tier === undefined ? '—' : String(p.tier));
  idRow('revision', rs.revision);
  idRow('review_status', `${rs.status} · ${F.statusLabel(rs.status)}`);
  idRow('reviewer / source', rs.last_review ? `${rs.last_review.reviewer || '—'} / ${rs.last_review.source || '—'}` : '尚无审核记录');
  idRow('extraction_key', p.extraction_key || '—');
  idRow('series_key', p.series_key || '—');
  idRow('structure_hash', s.structure_hash || '—');
  idRow('structure_status', s.structure_status || '—');
  host.appendChild(group('来源与标识', ids));
}

function genericEditorInput(key, rs) {
  const ed = rs.editing;
  const value = ed.value ?? '';
  if (key === 'outcome' || key === 'yield_type' || key === 'yield_scope') {
    const options = key === 'outcome' ? F.OUTCOMES : key === 'yield_type' ? F.YIELD_TYPE_OPTIONS : F.YIELD_SCOPE_OPTIONS;
    const sel = h('select', { class: 'cx-inline-select', 'data-inline-input': key, 'aria-label': '编辑值' });
    const val = value === null || value === undefined ? '' : String(value);
    const opts = [...options];
    if (!opts.some((o) => o.value === val)) opts.push({ value: val, label: val || '—' });
    for (const o of opts) sel.appendChild(makeOption(o.value, o.label));
    sel.value = val;
    sel.addEventListener('change', () => { rs.editing.value = sel.value; });
    sel.addEventListener('keydown', (e) => inlineEditorKeydown(rs, e, key));
    sel.addEventListener('blur', () => {
      if (!rs.editing || rs.editing.key !== key) return;
      if (rs.editing.cancelNext) { rs.editing = null; return; }
      commitEditing(rs, { blur: true });
    });
    return sel;
  }
  const input = h('input', {
    class: 'cx-inline-input', type: 'text', value: String(value), 'data-inline-input': key,
    autocomplete: 'off', spellcheck: 'false',
    inputmode: ['yield_value', 'yield_lower', 'yield_upper', 'temperature_c', 'time_h'].includes(key) ? 'decimal' : 'text',
    'aria-label': `编辑${fieldLabel(key)}`,
  });
  input.addEventListener('input', () => { rs.editing.value = input.value; });
  input.addEventListener('keydown', (e) => inlineEditorKeydown(rs, e, key));
  input.addEventListener('blur', () => {
    if (!rs.editing || rs.editing.key !== key) return;
    if (rs.editing.cancelNext) { rs.editing = null; return; }
    commitEditing(rs, { blur: true });
  });
  return input;
}
function fieldLabel(key) {
  return ({
    yield_raw: '产率原文', yield_value: '产率数值', yield_lower: '产率下限', yield_upper: '产率上限',
    yield_type: '产率类型', yield_scope: '产率范围', outcome: '结果类型', ee: 'ee', dr: 'dr',
    solvent: '溶剂', temperature_c: '温度', time_h: '时间', notes: '备注',
  })[key] || key;
}
function renderGenericEditorIn(rs, key, slot) {
  clear(slot);
  if (!rs.editing || rs.editing.key !== key) return;
  const wrap = h('div');
  wrap.appendChild(genericEditorInput(key, rs));
  const actions = h('div', { class: 'cx-inline-actions' });
  const ok = button('确定', 'cx-btn cx-btn-small cx-btn-primary', () => commitEditing(rs, { blur: false }));
  ok.className = 'cx-btn cx-btn-small cx-primary';
  const cancel = button('取消', 'cx-btn cx-btn-small cx-btn-quiet', () => { rs.editing = null; rs.errors[key] = ''; renderDataView(rs); afterRenderFocus(rs, key); });
  cancel.addEventListener('pointerdown', () => { if (rs.editing && rs.editing.key === key) rs.editing.cancelNext = true; });
  actions.appendChild(ok); actions.appendChild(cancel);
  wrap.appendChild(actions);
  const hint = h('div', { class: 'cx-edit-hint', text: key === 'ee' || key === 'dr' ? '保留原精度、符号和比较符；Enter 接受，Esc 恢复。' : key === 'temperature_c' || key === 'time_h' ? '仅接受数值；原文描述保留在证据位置。Enter 接受，Esc 恢复。' : 'Enter 接受，Esc 恢复本次编辑前值。' });
  wrap.appendChild(hint);
  slot.appendChild(wrap);
}

function inlineEditorKeydown(rs, e, key) {
  if (e.isComposing) return;
  if (e.key === 'Enter') { e.preventDefault(); commitEditing(rs, { blur: false }); }
  else if (e.key === 'Escape') {
    e.preventDefault(); e.stopPropagation();
    rs.editing = null; rs.errors[key] = '';
    renderDataView(rs); afterRenderFocus(rs, key);
  }
}

function yieldEditorMode(draft) {
  const raw = draft.yield_raw === null || draft.yield_raw === undefined ? '' : String(draft.yield_raw).trim();
  const hasRange = draft.yield_lower !== null && draft.yield_upper !== null && Number(draft.yield_lower) !== Number(draft.yield_upper);
  if (hasRange) return 'range';
  if (raw && (!raw.match(/^\d+(?:\.\d+)?\s*%$/) || /[a-zA-Z\u4e00-\u9fff]|[<>≤≥]/.test(raw))) return 'raw';
  if (draft.yield_value === null || draft.yield_value === undefined) return raw ? 'raw' : 'single';
  return 'single';
}
function renderYieldEditor(rs) {
  const host = $('#yieldEditArea');
  clear(host);
  if (!rs.editing || rs.editing.key !== 'yield') return;
  const ed = rs.editing;
  const wrap = h('div', { class: 'cx-yield-edit' });
  const modes = h('div', { class: 'cx-yield-edit-modes' });
  for (const [mode, label] of [['single', '单值'], ['range', '区间'], ['raw', '原文']]) {
    const b = h('button', { type: 'button', class: 'cx-mode-btn', 'aria-pressed': ed.mode === mode ? 'true' : 'false', text: label });
    b.addEventListener('click', () => { ed.mode = mode; renderYieldEditor(rs); });
    modes.appendChild(b);
  }
  wrap.appendChild(modes);
  const grid = h('div', { class: 'cx-yield-grid' });
  const field = (label, key, modeKind = 'input', options = null) => {
    const wrapField = h('div', { class: 'cx-yield-field' + (options ? ' is-wide' : '') });
    wrapField.appendChild(h('label', { text: label }));
    let input;
    if (modeKind === 'select') {
      input = h('select', { class: 'cx-inline-select', 'data-yield-temp': key });
      const current = ed.temp[key] === null || ed.temp[key] === undefined ? '' : String(ed.temp[key]);
      const opts = [...options]; if (!opts.some((o) => o.value === current)) opts.push({ value: current, label: current || '—' });
      for (const o of opts) input.appendChild(makeOption(o.value, o.label));
      input.value = current;
    } else {
      input = h('input', { class: 'cx-inline-input', type: 'text', autocomplete: 'off', 'data-yield-temp': key, value: ed.temp[key] === null || ed.temp[key] === undefined ? '' : String(ed.temp[key]), inputmode: ['value', 'lower', 'upper'].includes(key) ? 'decimal' : 'text' });
    }
    input.addEventListener('input', () => {
      ed.temp[key] = input.value;
      updateYieldPreview(rs);
    });
    input.addEventListener('change', () => { ed.temp[key] = input.value; updateYieldPreview(rs); });
    input.addEventListener('keydown', (e) => {
      if (e.isComposing) return;
      if (e.key === 'Enter' || (e.key === 'Escape')) {
        e.preventDefault();
        if (e.key === 'Enter') commitYieldEditor(rs);
        else { rs.editing = null; rs.errors.yield_error = ''; renderDataView(rs); afterRenderFocus(rs, 'yield'); }
      }
    });
    wrapField.appendChild(input);
    if (modeKind !== 'select') grid.appendChild(wrapField);
    else { wrapField.dataset.rawSelect = key; }
    return wrapField;
  };
  if (ed.mode === 'single') {
    grid.appendChild(field('数值', 'value'));
  } else if (ed.mode === 'range') {
    grid.appendChild(field('下限', 'lower'));
    grid.appendChild(field('上限', 'upper'));
  } else {
    const rawField = field('产率原文', 'raw');
    rawField.classList.remove('is-wide');
    grid.appendChild(rawField);
    const typeWrap = field('类型', 'yield_type', 'select', F.YIELD_TYPE_OPTIONS);
    const scopeWrap = field('范围', 'yield_scope', 'select', F.YIELD_SCOPE_OPTIONS);
    grid.appendChild(typeWrap); grid.appendChild(scopeWrap);
  }
  wrap.appendChild(grid);
  const preview = h('div', { class: 'cx-yield-preview', id: 'yieldEditorPreview' });
  wrap.appendChild(preview);
  const actions = h('div', { class: 'cx-yield-actions' });
  actions.appendChild(button('取消', 'cx-btn cx-btn-small cx-btn-quiet', () => { rs.editing = null; rs.errors.yield_error = ''; renderDataView(rs); afterRenderFocus(rs, 'yield'); }));
  actions.appendChild(button('应用', 'cx-btn cx-btn-small cx-primary', () => commitYieldEditor(rs)));
  wrap.appendChild(actions);
  host.appendChild(wrap);
  updateYieldPreview(rs);
}
function previewDraftFromYieldTemp(temp, mode) {
  const d = { ...temp };
  if (mode === 'single') {
    const v = temp.value === '' ? null : Number(temp.value);
    d.yield_value = v; d.yield_lower = v; d.yield_upper = v;
    if (v !== null && Number.isFinite(v)) d.outcome = v === 0 ? 'zero_yield' : 'product';
  } else if (mode === 'range') {
    const lo = temp.lower === '' ? null : Number(temp.lower);
    const hi = temp.upper === '' ? null : Number(temp.upper);
    d.yield_value = null; d.yield_lower = lo; d.yield_upper = hi;
    if (lo !== null && hi !== null && Number.isFinite(lo) && Number.isFinite(hi)) d.outcome = lo === 0 && hi === 0 ? 'zero_yield' : 'product';
  } else {
    const std = F.standardizeYield(temp.raw === '' ? '' : temp.raw, temp.yield_type, temp.yield_scope);
    Object.assign(d, { yield_value: std.yield_value, yield_lower: std.yield_lower, yield_upper: std.yield_upper, outcome: std.outcome, yield_type: std.yield_type, yield_scope: std.yield_scope });
  }
  return d;
}
function updateYieldPreview(rs) {
  const ed = rs.editing;
  if (!ed || ed.key !== 'yield') return;
  const el = $('#yieldEditorPreview');
  if (!el) return;
  const d = previewDraftFromYieldTemp(ed.temp, ed.mode);
  clear(el);
  el.appendChild(document.createTextNode('预览：'));
  el.appendChild(h('strong', { text: F.displayYield(d) }));
  el.appendChild(document.createTextNode(` · ${F.OUTCOME_LABELS[d.outcome] || d.outcome || '—'}`));
}

function renderDataView(rs) {
  if (!rs) return;
  const p = rs.detail.payload;
  const d = rs.draft;
  setTriggerValue($('#yieldTrigger'), F.displayYield(d), F.displayYield(d) === '—', '编辑产率');
  populateYieldSelects(rs);
  const yieldErrors = ['yield_value', 'yield_lower', 'yield_upper', 'yield_raw', 'yield_type', 'yield_scope', 'yield_error'].map((k) => rs.errors[k]).filter(Boolean);
  const rawConflict = F.yieldRawConflict(d.yield_raw, d);
  setText($('#yieldError'), yieldErrors[0] || rawConflict || '');
  $('#yieldError').classList.toggle('cx-conflict-hint', !yieldErrors.length && Boolean(rawConflict));
  for (const key of ['ee', 'dr', 'outcome']) {
    const trigger = $(`#${key}Trigger`);
    const v = d[key];
    setTriggerValue(trigger, displayMetric(key, v), metricMissing(v), `编辑${fieldLabel(key)}`);
    setText($(`#${key}Error`), rs.errors[key] || '');
  }
  const eeMethod = $('#eeMethodLabel');
  eeMethod.textContent = '';
  if (!metricMissing(d.ee)) {
    const text = [p.notes, ...rs.evidence.map((e) => e.source_text || '')].join(' ');
    if (/\bHPLC\b|高效液相/i.test(text)) eeMethod.appendChild(h('span', { text: 'HPLC 测定' }));
  }
  conditionTrigger('solvent', '溶剂', d.solvent);
  conditionTrigger('temperature_c', '温度', d.temperature_c);
  conditionTrigger('time_h', '时间', d.time_h);
  setText($('#solventError'), rs.errors.solvent || '');
  setText($('#temperatureError'), rs.errors.temperature_c || '');
  setText($('#timeError'), rs.errors.time_h || '');
  // Close or re-open inline generic editors.
  for (const slot of qa('[id^="metricEdit_"]')) {
    const key = slot.id.replace('metricEdit_', '');
    renderGenericEditorIn(rs, key, slot);
  }
  if (rs.editing && rs.editing.key === 'yield') renderYieldEditor(rs); else clear($('#yieldEditArea'));
  // Notes
  const notes = rs.draft.notes || '';
  const summary = $('#notesSummary');
  summary.textContent = notes || '（无备注）';
  summary.classList.toggle('is-empty', !notes);
  setHidden(summary, rs.notesExpanded);
  setHidden($('#notesEditWrap'), !rs.notesExpanded);
  const editor = $('#notesEditor');
  if (document.activeElement !== editor) editor.value = notes;
  setText($('#notesCount'), `${notes.length} 字`);
  const toggle = $('#notesToggle');
  toggle.textContent = rs.notesExpanded ? '收起' : '展开查看';
  toggle.setAttribute('aria-expanded', rs.notesExpanded ? 'true' : 'false');
  renderMissingHints(rs);
  renderSourceSummary(rs);
  renderAdvanced(rs);
  renderScheme(rs);
  const pending = pendingStructureWork(rs);
  setHidden($('#dirtyStructureBanner'), !pending);
  renderGlobalErrorBanner(rs);
  // preserve CSS details open state
  $('#advancedFields').open = Boolean(rs.advancedOpen);
}

function renderGlobalErrorBanner(rs) {
  const banner = $('#globalErrorBanner');
  const eb = state.errorBanner;
  if (!eb || (rs && eb.recordId !== rs.id)) { setHidden(banner, true); return; }
  setHidden(banner, false);
  setText($('#globalErrorText'), eb.text || '');
  const action = $('#globalErrorAction');
  if (eb.actionLabel && eb.action) {
    setHidden(action, false); action.textContent = eb.actionLabel;
    action.onclick = () => { const fn = eb.action; state.errorBanner = null; renderGlobalErrorBanner(rs); Promise.resolve(fn()).catch(() => {}); };
  } else { setHidden(action, true); action.onclick = null; }
  $('#globalErrorDismiss').onclick = () => { state.errorBanner = null; renderGlobalErrorBanner(rs); };
}

function renderDrawView(rs) {
  if (!rs) return;
  const target = rs.structure.target;
  setText($('#chemdrawTargetLabel'), `目标：${TARGET_LABELS[target] || target}`);
  const apply = $('#applyDraftBtn');
  const ketcherLoading = Boolean(state.ketcherLoadingId && state.ketcherLoadingId === rs.id);
  appRoot().classList.toggle('is-ketcher-loading', ketcherLoading);
  apply.disabled = state.writing || !state.connected || state.extracting || ketcherLoading;
  $('#ocsrBtn').disabled = state.writing || !state.connected;
  $('#smilesDrawerBtn').disabled = state.writing || !state.connected;
  $('#btnChemDrawNative').disabled = state.writing || !state.connected;
  $('#targetMenuBtn').disabled = state.writing || !state.connected;
  $('#resetCanvasBtn').disabled = state.writing || !state.connected || !state.adapterReady || ketcherLoading;
  const dirty = pendingStructureWork(rs);
  const appliedDirty = appliedStructureDirty(rs);
  let text = '未修改'; let stat = 'idle';
  if (state.extracting) { text = '提取中…'; stat = 'saving'; }
  else if (state.writing) { text = '保存中…'; stat = 'saving'; }
  else if (ketcherLoading) { text = '正在载入结构…'; stat = 'saving'; }
  else if (rs.lastSaveError) { text = '保存失败'; stat = 'error'; }
  else if (rs.structure.canvasDirty) { text = '已修改 · 画布待应用'; stat = 'dirty'; }
  else if (rs.structure.textDirty) { text = '已修改 · 文本待应用'; stat = 'dirty'; }
  else if (appliedDirty) { text = '已应用到草稿 · 尚未提交'; stat = 'dirty'; }
  else if (rs.structure.previewState === 'ready' && rs.structure.canvasDirty === false && rs.structure.textDirty === false) { text = '未修改'; stat = 'idle'; }
  setText($('#canvasStatusText'), text);
  $('#canvasStatusIcon').dataset.state = stat;
  const roles = F.parseReactionRoles(rs.structure.appliedSmiles || rs.structure.text.reaction || '');
  if (dirty && roles.kind !== 'reaction' && roles.kind !== 'three-part') setText($('#canvasCount'), '· 计数待解析');
  else if (roles.kind === 'reaction' || roles.kind === 'three-part') setText($('#canvasCount'), `· 反应物 ${roles.reactants.length} · 产物 ${roles.products.length}`);
  else setText($('#canvasCount'), '· 待解析');
  // Only touch editor visibility/placeholders when there is no live Ketcher.
  const placeholder = $('#editorPlaceholder');
  if (state.adapterReady) { setHidden(placeholder, true); setHidden($('#ketcherFrame'), false); }
  else {
    setHidden(placeholder, false);
    setHidden($('#ketcherFrame'), true);
    const title = placeholder.querySelector('.cx-editor-placeholder-title');
    if (state.adapterError) {
      setText(title, '结构编辑器加载失败');
      setText(placeholder.querySelector('.cx-subtle'), '可在 SMILES / CDXML 抽屉继续编辑；关闭重试将复用同一实例。');
    } else if (state.ketcherInitStarted) {
      setText(title, '正在载入结构编辑器…');
      setText(placeholder.querySelector('.cx-subtle'), '本地 Ketcher 就绪后会载入当前记录。');
    } else {
      setText(title, '结构编辑器');
      setText(placeholder.querySelector('.cx-subtle'), '首次进入结构重绘时加载本地 Ketcher；切换记录复用同一实例。');
    }
  }
  if (state.drawerRefresh) state.drawerRefresh();
}

function renderAll() {
  const rs = currentRecord();
  renderTopbar();
  if (rs) {
    if (state.view === 'data') renderDataView(rs); else renderDrawView(rs);
  }
  if (state.queueOpen) updateQueueDom();
  if (state.menus.more) buildMoreMenu();
}

function afterRenderFocus(rs, key) {
  requestAnimationFrame(() => {
    if (currentRecord() !== rs) return;
    if (rs.editing && rs.editing.key === key) {
      const input = q(`[data-inline-input="${key}"], [data-yield-temp]`, document);
      if (input) { if (input.select && input.tagName === 'INPUT') input.select(); else input.focus(); return; }
    }
    const trigger = q(`[data-edit="${key}"]`, document);
    if (trigger) trigger.focus({ preventScroll: true });
  });
}

function startEditing(rs, key) {
  if (!rs || state.writing || !state.connected) return;
  if (rs.editing) {
    if (!commitEditing(rs, { blur: false, restoreFocus: false })) return;
    rs = currentRecord();
  }
  if (F.ADVANCED_KEYS.includes(key)) {
    rs.advancedOpen = true;
    $('#advancedFields').open = true;
  }
  if (key === 'yield') {
    const d = rs.draft;
    rs.editing = {
      key: 'yield', mode: yieldEditorMode(d),
      temp: {
        value: d.yield_value === null || d.yield_value === undefined ? '' : String(d.yield_value),
        lower: d.yield_lower === null || d.yield_lower === undefined ? '' : String(d.yield_lower),
        upper: d.yield_upper === null || d.yield_upper === undefined ? '' : String(d.yield_upper),
        raw: d.yield_raw === null || d.yield_raw === undefined ? '' : String(d.yield_raw),
        yield_type: d.yield_type === null || d.yield_type === undefined ? '' : String(d.yield_type),
        yield_scope: d.yield_scope === null || d.yield_scope === undefined ? '' : String(d.yield_scope),
      },
    };
  } else {
    const before = rs.draft[key];
    rs.editing = { key, before, value: before === null || before === undefined ? '' : String(before) };
  }
  delete rs.errors[key];
  renderDataView(rs);
  requestAnimationFrame(() => {
    if (currentRecord() !== rs || !rs.editing || rs.editing.key !== key) return;
    const input = key === 'yield' ? q('[data-yield-temp]', $('#yieldEditArea')) : q(`[data-inline-input="${key}"]`, document);
    if (input) { input.focus(); if (input.select) input.select(); }
  });
}

function applyYieldStd(rs, std) {
  rs.draft.yield_value = std.yield_value;
  rs.draft.yield_lower = std.yield_lower;
  rs.draft.yield_upper = std.yield_upper;
  rs.draft.outcome = std.outcome;
  rs.draft.yield_scope = std.yield_scope;
  if (std.yield_type !== undefined) rs.draft.yield_type = std.yield_type;
}

function clearYieldErrors(rs) {
  for (const k of ['yield_error', 'yield_value', 'yield_lower', 'yield_upper', 'yield_raw', 'yield_type', 'yield_scope']) delete rs.errors[k];
}

function commitEditing(rs, options = {}) {
  if (!rs || !rs.editing) return true;
  if (rs.editing.key === 'yield') return commitYieldEditor(rs, options);
  const { blur = false, restoreFocus = !blur } = options;
  const key = rs.editing.key;
  const before = rs.editing.before;
  const rawValue = rs.editing.value;
  const beforeText = before === null || before === undefined ? '' : String(before);
  let res;
  if (rawValue === beforeText && !['outcome', 'yield_type', 'yield_scope'].includes(key)) res = { ok: true, value: before };
  else res = F.validateValue(key, rawValue, rs.draft);
  if (!res.ok) {
    rs.errors[key] = res.error;
    if (F.ADVANCED_KEYS.includes(key)) { rs.advancedOpen = true; $('#advancedFields').open = true; }
    renderDataView(rs);
    if (!blur && restoreFocus) afterRenderFocus(rs, key);
    return false;
  }
  if (key === 'yield_raw') {
    const nextRaw = res.value;
    const std = F.standardizeYield(nextRaw, rs.draft.yield_type, rs.draft.yield_scope);
    rs.draft.yield_raw = nextRaw;
    applyYieldStd(rs, std);
    clearYieldErrors(rs);
  } else if (key === 'outcome') {
    rs.draft.outcome = res.value;
    if (['no_reaction', 'trace', 'below_limit', 'decomposition', 'not_reported'].includes(res.value)
        && rs.draft.yield_value !== null && rs.draft.yield_value !== undefined && Number(rs.draft.yield_value) !== 0) {
      rs.draft.yield_value = null;
    }
    delete rs.errors[key];
  } else {
    rs.draft[key] = res.value;
    delete rs.errors[key];
    if (key === 'yield_lower' || key === 'yield_upper') {
      if (rs.errors.yield_lower || rs.errors.yield_upper) clearYieldErrors(rs);
    }
    if (key === 'temperature_c' || key === 'time_h') {
      // Filling the last condition removes the local actionable hint, while
      // the raw ENTRY_TEMP_TIME_NOT_RESOLVED flag stays untouched.
    }
  }
  rs.editing = null;
  rs.lastSaveError = null;
  renderDataView(rs);
  renderTopbar();
  if (restoreFocus) afterRenderFocus(rs, key);
  return true;
}

function commitYieldEditor(rs, options = {}) {
  if (!rs || !rs.editing || rs.editing.key !== 'yield') return true;
  const ed = rs.editing;
  const t = ed.temp;
  const asNum = (v) => {
    const r = F.validateValue('yield_lower', v, rs.draft);
    return r.ok ? r.value : null;
  };
  let error = '';
  let next = null;
  if (ed.mode === 'single') {
    const v = F.validateValue('yield_value', t.value, rs.draft);
    if (!v.ok) error = v.error;
    else {
      const n = v.value;
      next = { ...rs.draft, yield_value: n, yield_lower: n, yield_upper: n };
      if (n !== null) next.outcome = n === 0 ? 'zero_yield' : 'product';
    }
  } else if (ed.mode === 'range') {
    const upperDummy = t.upper === '' ? null : Number(t.upper);
    const lowerDummy = t.lower === '' ? null : Number(t.lower);
    const lo = F.validateValue('yield_lower', t.lower, { ...rs.draft, yield_upper: Number.isFinite(upperDummy) ? upperDummy : null });
    const hi = F.validateValue('yield_upper', t.upper, { ...rs.draft, yield_lower: Number.isFinite(lowerDummy) ? lowerDummy : null });
    if (!lo.ok) error = lo.error;
    else if (!hi.ok) error = hi.error;
    else if (lo.value === null || hi.value === null) error = '区间需同时填写下限和上限';
    else if (Number(lo.value) > Number(hi.value)) error = '产率下限不能大于上限';
    else next = { ...rs.draft, yield_value: null, yield_lower: lo.value, yield_upper: hi.value, outcome: (lo.value === 0 && hi.value === 0) ? 'zero_yield' : 'product' };
  } else {
    const raw = F.validateValue('yield_raw', t.raw);
    const yt = F.validateValue('yield_type', t.yield_type);
    const ys = F.validateValue('yield_scope', t.yield_scope);
    if (!raw.ok) error = raw.error;
    else if (!yt.ok) error = yt.error;
    else if (!ys.ok) error = ys.error;
    else {
      const std = F.standardizeYield(raw.value, yt.value, ys.value);
      next = { ...rs.draft, yield_raw: raw.value };
      Object.assign(next, { yield_value: std.yield_value, yield_lower: std.yield_lower, yield_upper: std.yield_upper, outcome: std.outcome, yield_type: std.yield_type, yield_scope: std.yield_scope });
    }
  }
  if (error || !next) {
    rs.errors.yield_error = error || '无法应用产率字段';
    renderDataView(rs);
    afterRenderFocus(rs, 'yield');
    return false;
  }
  Object.assign(rs.draft, next);
  clearYieldErrors(rs);
  rs.editing = null;
  rs.lastSaveError = null;
  renderDataView(rs);
  renderTopbar();
  afterRenderFocus(rs, 'yield');
  return true;
}

function commitActiveEditor(rs, options = {}) {
  if (!rs) return true;
  if (rs.editing) return commitEditing(rs, { blur: false, restoreFocus: false, ...options });
  const active = document.activeElement;
  if (active && active.id === 'notesEditor') {
    rs.draft.notes = active.value;
    setText($('#notesCount'), `${active.value.length} 字`);
  }
  return true;
}

function focusField(rs, key) {
  if (!rs || !key) return;
  if (F.ADVANCED_KEYS.includes(key)) {
    rs.advancedOpen = true;
    $('#advancedFields').open = true;
    renderDataView(rs);
    const target = q(`#advancedBody [data-edit="${key}"]`, document);
    if (target) target.scrollIntoView({ block: 'center', behavior: 'smooth' });
    startEditing(rs, key);
    return;
  }
  if (rs.errors[key] && rs.editing && rs.editing.key === key) {
    afterRenderFocus(rs, key);
    const input = q(`[data-inline-input="${key}"]`, document);
    if (input) input.scrollIntoView({ block: 'center', behavior: 'smooth' });
    return;
  }
  startEditing(rs, key);
  requestAnimationFrame(() => {
    const input = q(`[data-inline-input="${key}"]`, document);
    if (input) input.scrollIntoView({ block: 'center', behavior: 'smooth' });
  });
}

const YIELD_MODE_LABELS = {
  yield_value: '产率数值', yield_lower: '产率下限', yield_upper: '产率上限', outcome: '结果类型',
  yield_scope: '产率范围', yield_type: '产率类型',
};
function displayYieldValueForKey(key, value) {
  if (value === null || value === undefined || value === '') return '—';
  if (key === 'outcome') return F.OUTCOME_LABELS[value] || String(value);
  if (key === 'yield_scope') return F.YIELD_SCOPE_OPTIONS.find((o) => o.value === value)?.label || String(value);
  if (key === 'yield_type') return F.YIELD_TYPE_OPTIONS.find((o) => o.value === value)?.label || String(value);
  return F.formatNumber(value);
}
async function changeYieldMode(rs, key, newValue) {
  if (!rs || state.writing) { renderDataView(rs); return; }
  const val = newValue === '' || newValue === undefined ? null : newValue;
  const oldVal = rs.draft[key] === undefined ? null : rs.draft[key];
  if ((oldVal ?? null) === (val ?? null)) { renderDataView(rs); return; }
  const candidate = { ...rs.draft, [key]: val };
  const std = F.standardizeYield(candidate.yield_raw, candidate.yield_type, candidate.yield_scope);
  const next = {
    ...candidate, yield_value: std.yield_value, yield_lower: std.yield_lower, yield_upper: std.yield_upper,
    outcome: std.outcome, yield_type: std.yield_type, yield_scope: std.yield_scope,
  };
  const changedKeys = Object.keys(YIELD_MODE_LABELS).filter((k) => !Object.is(rs.draft[k] ?? null, next[k] ?? null));
  if (!changedKeys.length) {
    Object.assign(rs.draft, next);
    clearYieldErrors(rs);
    renderDataView(rs); renderTopbar();
    return;
  }
  const body = h('div');
  body.appendChild(h('p', { class: 'cx-dialog-text', text: `切换「${YIELD_MODE_LABELS[key]}」后，将按产率原文与现有契约重新推导以下字段：` }));
  const table = h('table', { class: 'cx-conflict-table' });
  table.appendChild(h('thead', {}, h('tr', {}, h('th', { text: '字段' }), h('th', { text: '当前草稿' }), h('th', { text: '切换后' }))));
  const tb = h('tbody');
  for (const k of changedKeys) {
    tb.appendChild(h('tr', {}, h('td', { text: YIELD_MODE_LABELS[k] || k }),
      h('td', { class: 'cx-conflict-local', text: displayYieldValueForKey(k, rs.draft[k]) }),
      h('td', { class: 'cx-conflict-server', text: displayYieldValueForKey(k, next[k]) })));
  }
  table.appendChild(tb); body.appendChild(table);
  body.appendChild(h('p', { class: 'cx-dialog-text muted', text: '产率原文保持不变；0、空值、上下限与结果类型按现有账本规则处理。取消将恢复切换前选择。' }));
  const ok = await new Promise((resolve) => {
    let accepted = false;
    const confirm = button('应用切换', 'cx-btn cx-primary', () => { accepted = true; dlg.close(true); });
    const cancel = button('取消', 'cx-btn', () => dlg.close(false));
    const dlg = openDialog({ title: `更改${YIELD_MODE_LABELS[key]}`, body, footer: [cancel, confirm], small: true, onClose: () => resolve(accepted) });
  });
  if (accepted) {
    Object.assign(rs.draft, next);
    clearYieldErrors(rs);
    rs.editing = null;
    rs.lastSaveError = null;
    renderDataView(rs); renderTopbar();
  } else {
    renderDataView(rs);
  }
}

// ---------- Queue and filters ----------
function hasActiveFilter() {
  return Boolean(state.filters.q) || (state.filters.status && state.filters.status !== 'all');
}

function queueItemLabel(item) {
  const loc = F.parseEntryLabel({ entry_label: item.entry_label, paper_id: item.paper_id });
  if (!loc) return item.paper_id || '来源未注明';
  return loc === item.paper_id ? loc : `${loc} · ${item.paper_id}`;
}

function setQueueActive(index, { scroll = true } = {}) {
  const items = state.list.items || [];
  if (!items.length) { state.queueActiveIndex = -1; return; }
  state.queueActiveIndex = Math.max(0, Math.min(items.length - 1, index));
  qa('.cx-queue-item', $('#queueList')).forEach((el, i) => {
    el.classList.toggle('is-kbd-active', i === state.queueActiveIndex);
  });
  const list = $('#queueList');
  list.setAttribute('aria-activedescendant', `cx-queue-opt-${state.queueActiveIndex}`);
  if (scroll) {
    const el = $(`#cx-queue-opt-${state.queueActiveIndex}`);
    if (el) el.scrollIntoView({ block: 'nearest' });
  }
}

function updateQueueDom() {
  const listEl = $('#queueList');
  const emptyEl = $('#queueEmpty');
  const total = state.list.total ?? 0;
  const count = state.list.count ?? state.list.items.length;
  const filtered = hasActiveFilter();
  setText($('#queueCount'), state.listLoaded
    ? (filtered ? `筛选 ${count} 条 · 共 ${total} 条` : `共 ${total} 条`)
    : '正在读取队列…');
  const clearBtn = $('#queueClear');
  clearBtn.hidden = !filtered;
  listEl.setAttribute('aria-label', `筛选后的审核队列，${count} 条`);
  clear(listEl);
  (state.list.items || []).forEach((item, i) => {
    const status = item.review_status || 'draft';
    const btn = h('button', {
      type: 'button', class: 'cx-queue-item', role: 'option', id: `cx-queue-opt-${i}`,
      'aria-selected': item.reaction_id === state.currentId ? 'true' : 'false', tabindex: '-1',
      dataset: { id: item.reaction_id },
    });
    const top = h('span', { class: 'cx-queue-item-top' },
      h('span', { class: 'cx-queue-rid', text: item.reaction_id }),
      h('span', { class: 'cx-queue-yield', text: item.yield_raw || '—' }));
    const sub = h('span', { class: 'cx-queue-sub', text: queueItemLabel(item) });
    const main = h('span', { class: 'cx-queue-item-main' }, top, sub);
    const st = h('span', { class: 'cx-queue-status' },
      h('span', { class: 'cx-status-dot', dataset: { status }, 'aria-hidden': 'true' }),
      h('span', { text: F.statusLabel(status) }));
    btn.append(main, st);
    btn.addEventListener('click', () => { void requestOpenRecord(item.reaction_id, { fromQueue: true }); });
    listEl.appendChild(btn);
  });
  const empty = (state.list.items || []).length === 0;
  listEl.hidden = empty;
  emptyEl.hidden = !empty || !state.listLoaded;
  setQueueActive(state.queueActiveIndex, { scroll: false });
}

function positionQueuePopover() {
  const pop = $('#queuePopover');
  if (window.innerWidth <= 560) {
    pop.style.left = ''; pop.style.top = ''; pop.style.width = ''; pop.style.maxHeight = '';
    return;
  }
  const trigger = $('#queueTrigger').getBoundingClientRect();
  const width = Math.max(220, Math.min(360, window.innerWidth - 24));
  const height = Math.max(220, Math.min(480, window.innerHeight * 0.65));
  let left = trigger.left;
  left = Math.max(12, Math.min(left, window.innerWidth - width - 12));
  let top = trigger.bottom + 6;
  if (top + height > window.innerHeight - 8) top = Math.max(8, window.innerHeight - height - 8);
  pop.style.left = `${Math.round(left)}px`;
  pop.style.top = `${Math.round(top)}px`;
  pop.style.width = `${Math.round(width)}px`;
  pop.style.maxHeight = `${Math.round(height)}px`;
}

function openQueue() {
  closeMenus();
  const pop = $('#queuePopover');
  state.queueOpen = true;
  pop.hidden = false;
  $('#queueTrigger').setAttribute('aria-expanded', 'true');
  $('#queueSearch').value = state.filters.q;
  $('#queueStatus').value = state.filters.status;
  const idx = (state.list.items || []).findIndex((x) => x.reaction_id === state.currentId);
  state.queueActiveIndex = idx >= 0 ? idx : 0;
  updateQueueDom();
  positionQueuePopover();
  requestAnimationFrame(() => {
    $('#queueSearch').focus();
    $('#queueSearch').select();
  });
  // Revalidate the queue once on open, without touching the current record.
  refreshList({ quiet: true }).catch((err) => handleListError(err, { quiet: true }));
}

function closeQueue({ returnFocus = true } = {}) {
  if (!state.queueOpen) return;
  state.queueOpen = false;
  $('#queuePopover').hidden = true;
  $('#queueTrigger').setAttribute('aria-expanded', 'false');
  if (returnFocus) {
    try { $('#queueTrigger').focus({ preventScroll: true }); } catch { /* ignore */ }
  }
}

function clearQueueFilters() {
  state.filters = { status: 'all', q: '' };
  $('#queueSearch').value = '';
  $('#queueStatus').value = 'all';
  refreshList({ quiet: true }).catch((err) => handleListError(err, { quiet: true }));
}

async function refreshList(options = {}) {
  const { quiet = false } = options;
  const seq = ++state.seq.list;
  const qs = new URLSearchParams();
  qs.set('status', state.filters.status || 'all');
  if (state.filters.q) qs.set('q', state.filters.q);
  let data;
  try {
    data = await api(`/api/reactions?${qs.toString()}`, { timeoutMs: 10000 });
  } catch (err) {
    if (seq !== state.seq.list) return null;
    throw err;
  }
  if (seq !== state.seq.list) return null;
  state.list = {
    items: data.reactions || [], count: data.count ?? (data.reactions || []).length,
    total: data.total ?? 0, status: data.status || state.filters.status, q: data.q || state.filters.q,
  };
  state.listLoaded = true;
  if (state.queueOpen) {
    const idx = state.list.items.findIndex((x) => x.reaction_id === state.currentId);
    state.queueActiveIndex = idx >= 0 ? idx : 0;
    updateQueueDom();
  }
  renderTopbar();
  return data;
}

function handleListError(err, options = {}) {
  logDiag('queue.read', { outcome: 'error', message: err.message });
  if (err instanceof ApiError && err.network) setConnected(false);
  if (!options.quiet) showToast(`队列读取失败：${err.message || err}`, { kind: 'error', duration: 0 });
}

// ---------- Theme / menus / queue keyboard ----------
function closeMenus({ returnFocus = false } = {}) {
  let any = false;
  for (const name of ['more', 'target', 'importMore']) {
    if (!state.menus[name]) continue;
    state.menus[name] = false; any = true;
    const map = { more: ['moreMenu', 'moreBtn'], target: ['targetMenu', 'targetMenuBtn'], importMore: ['importMoreMenu', 'importMoreBtn'] };
    const [id, btnId] = map[name];
    const pop = $(`#${id}`);
    if (pop) pop.hidden = true;
    const b = $(`#${btnId}`);
    if (b) b.setAttribute('aria-expanded', 'false');
    if (returnFocus) { try { b.focus({ preventScroll: true }); } catch { /* ignore */ } }
  }
  return any;
}
function positionMenu(pop, anchorId, { minWidth = 200 } = {}) {
  const a = $(`#${anchorId}`).getBoundingClientRect();
  pop.style.visibility = 'hidden';
  pop.hidden = false;
  const w = Math.min(Math.max(minWidth, pop.offsetWidth), window.innerWidth - 16);
  let left = a.right - w;
  left = Math.max(8, Math.min(left, window.innerWidth - w - 8));
  let top = a.bottom + 6;
  const hgt = pop.offsetHeight;
  if (top + hgt > window.innerHeight - 8) top = Math.max(8, a.top - hgt - 6);
  pop.style.left = `${Math.round(left)}px`;
  pop.style.top = `${Math.round(top)}px`;
  pop.style.width = `${Math.round(w)}px`;
  pop.style.visibility = '';
}
function menuItemsFocus(menu) {
  const items = qa('[role="menuitem"], button:not(:disabled)', menu);
  items.forEach((el) => { el.tabIndex = -1; });
  if (!items.length) return;
  let idx = 0;
  menu.onkeydown = (e) => {
    if (e.key === 'Escape') { e.preventDefault(); closeMenus({ returnFocus: true }); return; }
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return;
    e.preventDefault();
    if (e.key === 'ArrowDown') idx = (idx + 1) % items.length;
    else if (e.key === 'ArrowUp') idx = (idx - 1 + items.length) % items.length;
    else if (e.key === 'Home') idx = 0;
    else idx = items.length - 1;
    items[idx].focus();
  };
  requestAnimationFrame(() => { try { items[0].focus({ preventScroll: true }); } catch { /* ignore */ } });
}
function makeMenuItem(label, onClick, options = {}) {
  const b = h('button', { type: 'button', class: `cx-menu-item ${options.danger ? 'is-danger' : ''}`, role: 'menuitemradio', 'aria-checked': options.checked === undefined ? null : (options.checked ? 'true' : 'false') });
  b.appendChild(h('span', { text: label }));
  if (options.checked !== undefined) b.appendChild(h('span', { class: 'cx-menu-check', text: options.checked ? '✓' : '' }));
  b.addEventListener('click', () => { closeMenus(); onClick(); });
  return b;
}
function buildMoreMenu() {
  const menu = $('#moreMenu');
  clear(menu);
  const rs = currentRecord();
  menu.appendChild(h('div', { class: 'cx-menu-label', text: '审核动作' }));
  menu.appendChild(makeMenuItem('标记异常 / 需修', () => { void submitDecision('needs_fix', {}); }));
  menu.appendChild(makeMenuItem('排除及原因…', () => openRejectDialog(rs), { danger: true }));
  menu.appendChild(makeMenuItem('请求重提取', () => { void submitDecision('reextract', {}); }));
  menu.appendChild(h('div', { class: 'cx-menu-sep' }));
  menu.appendChild(h('div', { class: 'cx-menu-label', text: '审核员' }));
  menu.appendChild(makeMenuItem(`${state.reviewer} · 更改…`, () => openReviewerDialog()));
  menu.appendChild(h('div', { class: 'cx-menu-sep' }));
  menu.appendChild(h('div', { class: 'cx-menu-label', text: '主题' }));
  for (const [val, label] of [['auto', '自动（宿主/系统）'], ['light', '浅色'], ['dark', '深色']]) {
    menu.appendChild(makeMenuItem(label, () => setTheme(val), { checked: state.themeSetting === val }));
  }
  menu.appendChild(h('div', { class: 'cx-menu-sep' }));
  menu.appendChild(makeMenuItem('诊断与标识', () => openDiagnosticsDialog()));
  menu.appendChild(makeMenuItem('独立页打开 ↗', () => {
    const url = `${location.origin}/?rxn=${encodeURIComponent(state.currentId || '')}`;
    window.open(url, '_blank', 'noopener');
  }));
}
function openMoreMenu() {
  closeMenus();
  const menu = $('#moreMenu');
  buildMoreMenu();
  state.menus.more = true;
  menu.hidden = false;
  $('#moreBtn').setAttribute('aria-expanded', 'true');
  positionMenu(menu, 'moreBtn', { minWidth: 236 });
  menuItemsFocus(menu);
}
function openTargetMenu() {
  closeMenus();
  const rs = currentRecord(); if (!rs) return;
  const menu = $('#targetMenu'); clear(menu);
  menu.appendChild(h('div', { class: 'cx-menu-label', text: 'ChemDraw 剪贴板导入目标' }));
  for (const val of ['whole', 'product', 'reactant']) {
    menu.appendChild(makeMenuItem(val === 'whole' ? '整条反应' : val === 'product' ? '仅产物' : '仅反应物', () => setImportTarget(val), { checked: rs.structure.target === val }));
  }
  state.menus.target = true;
  menu.hidden = false;
  $('#targetMenuBtn').setAttribute('aria-expanded', 'true');
  positionMenu(menu, 'targetMenuBtn', { minWidth: 210 });
  menuItemsFocus(menu);
}
function openImportMoreMenu() {
  closeMenus();
  const menu = $('#importMoreMenu'); clear(menu);
  menu.appendChild(h('div', { class: 'cx-menu-label', text: '导入与文本' }));
  menu.appendChild(makeMenuItem('应用到草稿（读取当前画布 / 文本）', () => { const rs = currentRecord(); if (rs) void applyCanvasOrTextToDraft(rs); }));
  menu.appendChild(h('div', { class: 'cx-menu-sep' }));
  menu.appendChild(makeMenuItem('截图识别（OCSR）…', () => openOcsrDialog()));
  menu.appendChild(makeMenuItem('SMILES / CDXML 文本抽屉', () => openSmilesDrawer(currentRecord())));
  menu.appendChild(makeMenuItem('粘贴 CDXML / Molfile / SMILES 文本…', () => openChemdrawTextDialog()));
  menu.appendChild(h('div', { class: 'cx-menu-sep' }));
  menu.appendChild(makeMenuItem('ChemDraw 剪贴板 → 整条反应', () => { setImportTarget('whole'); runNativeClipboard(); }));
  menu.appendChild(makeMenuItem('ChemDraw 剪贴板 → 仅产物', () => { setImportTarget('product'); runNativeClipboard(); }));
  menu.appendChild(makeMenuItem('ChemDraw 剪贴板 → 仅反应物', () => { setImportTarget('reactant'); runNativeClipboard(); }));
  menu.appendChild(h('div', { class: 'cx-menu-sep' }));
  menu.appendChild(makeMenuItem('独立打开当前记录 ↗', () => {
    window.open(`${location.origin}/?rxn=${encodeURIComponent(state.currentId || '')}`, '_blank', 'noopener');
  }));
  state.menus.importMore = true;
  menu.hidden = false;
  $('#importMoreBtn').setAttribute('aria-expanded', 'true');
  positionMenu(menu, 'importMoreBtn', { minWidth: 250 });
  menuItemsFocus(menu);
}
function setImportTarget(val) {
  if (!['product', 'reactant', 'whole'].includes(val)) return;
  const rs = currentRecord(); if (!rs) return;
  rs.structure.target = val;
  writeStored(TARGET_KEY, val);
  closeMenus();
  renderDrawView(rs);
}

// ---------- Connection / overlay / record loading ----------
function showStateOverlay({ title, detail = '', spinner = false, actions = [] }) {
  setText($('#emptyTitle'), title);
  setText($('#emptyDetail'), detail);
  setHidden($('#stateSpinner'), !spinner);
  const host = $('#emptyActions'); clear(host);
  for (const action of actions) {
    const b = button(action.label, action.primary ? 'cx-btn cx-primary' : 'cx-btn', action.onClick || null);
    host.appendChild(b);
  }
  setHidden($('#emptyState'), false);
}
function hideStateOverlay() { setHidden($('#emptyState'), true); }

function setConnected(connected) {
  const changed = state.connected !== connected;
  state.connected = connected;
  state.connectionKnown = true;
  setHidden($('#offlineBanner'), connected);
  if (!connected) {
    setText($('#offlineText'), '连接已断开 · 草稿已保留，写入已禁用');
    closeMenus();
  }
  renderTopbar();
  const rs = currentRecord();
  if (rs && state.view === 'draw') renderDrawView(rs);
  if (changed && !connected) logDiag('connection.lost', { outcome: 'offline' });
}

function showFatalConnection(detail = '正在确认本机 ChemEx 审核服务。') {
  showStateOverlay({
    title: '尚未收到工作台响应',
    detail: `${detail} 请确认本机 ChemEx 审核服务（127.0.0.1）已启动，然后重试。`,
    spinner: false,
    actions: [
      { label: '重试', primary: true, onClick: () => { void retryInitialConnect(); } },
      { label: '独立打开', onClick: () => { window.open(`${location.origin}/?rxn=${encodeURIComponent(state.currentId || new URLSearchParams(location.search).get('rxn') || '')}`, '_blank', 'noopener'); } },
    ],
  });
}

async function retryInitialConnect() {
  showStateOverlay({ title: '正在重试连接…', detail: '等待本机 ChemEx 审核服务响应。', spinner: true });
  try {
    await probeHealth(2500);
    setConnected(true);
    await refreshList();
    const wanted = new URLSearchParams(location.search).get('rxn') || state.list.items[0]?.reaction_id;
    if (wanted) await loadRecord(wanted, { replace: true });
    else showFilteredEmpty();
  } catch (err) {
    setConnected(false);
    showFatalConnection(err && err.message ? `未收到健康响应（${err.message}）。` : '');
  }
}

async function reconnect() {
  const btn = $('#reconnectBtn'); btn.disabled = true; btn.textContent = '正在连接…';
  try {
    await probeHealth(2500);
    const rs = currentRecord();
    setConnected(true);
    await refreshList({ quiet: true });
    if (rs) {
      let fresh;
      try { fresh = await api(`/api/reaction?rxn=${encodeURIComponent(rs.id)}`, { timeoutMs: 10000 }); }
      catch (err) { if (err instanceof ApiError && err.status === 404) { showToast('当前记录已不存在，请重新选择队列', { kind: 'error', duration: 0 }); return; } throw err; }
      if (fresh.revision !== rs.revision) {
        openConflictDialog(rs, fresh);
        return;
      }
      // Same revision: authoritative content may still have refreshed image data.
      if (!anyUnsaved(rs)) { adoptDetail(rs, fresh, { resetFields: true, resetStructure: true }); renderAll(); }
    }
    showToast('已恢复连接', { duration: 2200 });
    logDiag('connection.restored', { outcome: 'ok' });
  } catch (err) {
    setConnected(false);
    showToast(`重连失败：${err.message || err}`, { kind: 'error', duration: 0 });
  } finally { btn.disabled = false; btn.textContent = '重新连接'; }
}

function showFilteredEmpty() {
  showStateOverlay({
    title: '当前筛选没有反应',
    detail: state.filters.q ? `未找到与「${state.filters.q}」匹配的记录。` : '当前队列为空，可切换状态筛选或清除筛选。',
    spinner: false,
    actions: [
      { label: '打开队列并清除筛选', primary: true, onClick: () => { clearQueueFilters(); openQueue(); } },
      { label: '清空筛选', onClick: () => { clearQueueFilters(); } },
    ],
  });
}

function onLoadRecordError(err, id, options = {}) {
  state.loadingId = null;
  if (state.currentId) hideStateOverlay();
  if (err instanceof ApiError && err.network) setConnected(false);
  renderTopbar();
  logDiag('record.read', { record: id, outcome: 'error', message: err.message });
  if (state.currentId) {
    showToast(`载入 ${id} 失败：${err.message || err}。当前记录与草稿未改动。`, { kind: 'error', duration: 0 });
  } else {
    showStateOverlay({
      title: err.status === 404 ? '未找到该反应' : '载入反应失败',
      detail: err.status === 404 ? `记录 ${id} 不存在或已被移除。` : `${err.message || err}。未收到记录数据，未显示占位结构。`,
      spinner: false,
      actions: [
        { label: '重试', primary: true, onClick: () => { void loadRecord(id); } },
        { label: '打开队列', onClick: () => { hideStateOverlay(); openQueue(); } },
      ],
    });
  }
}

async function loadRecord(id, options = {}) {
  if (!id) return false;
  const { replace = false } = options;
  const seq = ++state.seq.reaction;
  state.loadingId = id;
  renderTopbar();
  showStateOverlay({ title: `正在载入 ${id}…`, detail: '正在读取当前记录、证据与结构预览。', spinner: true });
  let detail;
  try {
    detail = await api(`/api/reaction?rxn=${encodeURIComponent(id)}`, { timeoutMs: 15000 });
  } catch (err) {
    if (seq !== state.seq.reaction) return false;
    onLoadRecordError(err, id, options);
    return false;
  }
  if (seq !== state.seq.reaction) return false;
  state.connected = true;
  state.connectionKnown = true;
  setHidden($('#offlineBanner'), true);
  let rs = state.records.get(id);
  if (!rs || replace) {
    rs = buildRecordState(detail);
    state.records.set(id, rs);
  } else {
    adoptDetail(rs, detail, { resetFields: true, resetStructure: true });
  }
  state.currentId = id;
  state.loadingId = null;
  hideStateOverlay();
  history.replaceState(null, '', `${location.pathname}?rxn=${encodeURIComponent(id)}`);
  renderAll();
  if (state.view === 'data') {
    requestAnimationFrame(() => { $('#panelData').scrollTop = rs.scroll.data || 0; });
  } else {
    kickKetcher();
  }
  logDiag('record.load', { record: id, revision: rs.revision, outcome: 'ok' });
  return true;
}

function discardLocalChanges(rs) {
  const adapterReady = state.adapterReady && state.currentId === rs.id;
  adoptDetail(rs, rs.detail, { resetFields: true, resetStructure: true });
  rs.structure.snapshots = [];
  rs.structure.previewFailed = false;
  rs.errors = {}; rs.editing = null; rs.lastSaveError = null;
  rs.advancedOpen = false; rs.showAllSources = false; rs.showAllHints = false;
  if (adapterReady) {
    const gen = state.adapter.newRecord();
    state.adapterRecordId = rs.id;
    state.adapter.setSmiles(rs.structure.appliedSmiles || '', { generation: gen, reason: 'discard' }).catch(() => {});
  }
  renderAll();
}

async function guardLeaveRecord(rs) {
  if (!rs || !anyUnsaved(rs)) return true;
  const pending = pendingStructureWork(rs);
  const canSaveDraft = state.connected && !pending && (fieldDirty(rs) || appliedStructureDirty(rs));
  const choice = await new Promise((resolve) => {
    let result = 'cancel';
    const body = h('div');
    body.appendChild(h('p', { class: 'cx-dialog-text', text: '当前记录有未保存修改。请选择如何处理，再切换到其他记录。' }));
    if (pending) body.appendChild(h('p', { class: 'cx-dialog-text muted', text: '画布或文本结构修改尚未应用到草稿，保存草稿无法包含它们。' }));
    const actions = [];
    if (canSaveDraft) actions.push(button('保存草稿并切换', 'cx-btn cx-primary', () => { result = 'save'; dlg.close('save'); }));
    actions.push(button('继续编辑', 'cx-btn', () => { result = 'cancel'; dlg.close('cancel'); }));
    const discard = button('放弃并切换', 'cx-btn', () => { result = 'discard'; dlg.close('discard'); });
    discard.style.color = 'var(--danger-ink)';
    actions.push(discard);
    const dlg = openDialog({ title: '尚有未保存修改', body, footer: actions, small: true, onClose: () => resolve(result) });
  });
  if (choice === 'cancel') return false;
  if (choice === 'discard') { discardLocalChanges(rs); return true; }
  if (choice === 'save') {
    const ok = await saveDraftForLeave(rs);
    return ok && !anyUnsaved(rs);
  }
  return false;
}

async function requestOpenRecord(id, options = {}) {
  if (!id) return;
  if (id === state.currentId && !state.loadingId) { closeQueue({ returnFocus: false }); return; }
  if (state.writing) { showToast('正在保存，请稍候再切换记录', { kind: 'warn', duration: 2200 }); return; }
  closeQueue({ returnFocus: false });
  closeMenus();
  const rs = currentRecord();
  if (rs && anyUnsaved(rs)) {
    const ok = await guardLeaveRecord(rs);
    if (!ok) return;
  }
  await loadRecord(id);
}

// ---------- View switching / lazy Ketcher ----------
function scheduleKetcherResize() {
  if (!state.adapterReady || state.view !== 'draw') return;
  if (state.resizeTimer) clearTimeout(state.resizeTimer);
  state.resizeTimer = setTimeout(() => {
    state.resizeTimer = null;
    if (state.adapterReady && state.view === 'draw' && !state.ketcherLoadingId) state.adapter.resize();
  }, 70);
}

function kickKetcher() {
  requestAnimationFrame(() => {
    const rs = currentRecord();
    if (!rs || state.view !== 'draw') return;
    const host = $('#editorHost').getBoundingClientRect();
    if (host.width <= 0 || host.height <= 0) return;
    if (!state.ketcherInitStarted) { initKetcher(); return; }
    if (state.adapterReady) {
      if (state.adapterRecordId !== rs.id && state.ketcherLoadingId !== rs.id) {
        void prepareKetcherForRecord(rs);
      } else {
        scheduleKetcherResize();
      }
    }
  });
}

function initKetcher() {
  if (state.ketcherInitStarted) return;
  state.ketcherInitStarted = true;
  state.adapterError = null;
  const iframe = $('#ketcherFrame');
  const adapter = new KetcherAdapter(iframe, {
    onReady: () => {
      state.adapterReady = true;
      state.adapterError = null;
      logDiag('ketcher.ready', { outcome: 'ok' });
      const rs = currentRecord();
      if (rs && state.view === 'draw') {
        renderDrawView(rs);
        void prepareKetcherForRecord(rs);
      }
    },
    onError: (err) => {
      state.adapterReady = false;
      state.adapterError = err;
      logDiag('ketcher.error', { outcome: 'error', message: err.message });
      const rs = currentRecord();
      if (rs && state.view === 'draw') renderDrawView(rs);
      showToast('结构编辑器加载失败；仍可使用 SMILES / CDXML 抽屉继续编辑。', { kind: 'error', duration: 0 });
    },
    onContentChange: () => {
      const rs = currentRecord();
      if (!rs || state.adapterRecordId !== rs.id) return;
      rs.structure.canvasDirty = true;
      rs.lastSaveError = null;
      renderTopbar();
      if (state.view === 'draw') renderDrawView(rs); else renderDataView(rs);
      if (state.drawerRefresh) state.drawerRefresh();
      logDiag('ketcher.change', { record: rs.id, outcome: 'dirty' });
    },
  });
  state.adapter = adapter;
  renderDrawView(currentRecord());
  adapter.init().catch((err) => {
    state.adapterReady = false;
    state.adapterError = err;
    logDiag('ketcher.error', { outcome: 'error', message: err.message });
    const rs = currentRecord();
    if (rs && state.view === 'draw') renderDrawView(rs);
  });
}

async function prepareKetcherForRecord(rs) {
  if (!rs || !state.adapterReady || !state.adapter) return;
  if (state.ketcherLoadingId === rs.id) return;
  const generation = state.adapter.newRecord();
  state.adapterRecordId = rs.id;
  state.ketcherLoadingId = rs.id;
  if (state.view === 'draw') renderDrawView(rs);
  const smiles = rs.structure.appliedSmiles || rs.structure.text.reaction || '';
  try {
    await state.adapter.setSmiles(smiles, { generation, reason: 'record' });
    if (state.ketcherLoadingId === rs.id) state.ketcherLoadingId = null;
    if (generation !== state.adapter.generation || currentRecord() !== rs) return;
    rs.structure.loadedSmiles = smiles;
    rs.structure.restoreSmiles = smiles;
    rs.structure.canvasDirty = false;
    if (!rs.structure.textDirty) {
      const text = defaultTextForStructure(rs.structure.appliedStructure, smiles);
      rs.structure.text = { ...text };
      rs.structure.syncedText = { ...text };
    }
    logDiag('ketcher.load', { record: rs.id, revision: rs.revision, outcome: 'ok' });
    if (state.view === 'draw') renderDrawView(rs);
    renderTopbar();
    if (state.drawerRefresh) state.drawerRefresh();
  } catch (err) {
    if (state.ketcherLoadingId === rs.id) state.ketcherLoadingId = null;
    if (err.code === 'ketcher_stale' || generation !== state.adapter.generation) return;
    if (currentRecord() === rs) {
      rs.lastSaveError = '结构编辑器载入失败';
      renderTopbar();
      if (state.view === 'draw') renderDrawView(rs);
      showToast(`结构编辑器载入失败：${err.message || err}`, { kind: 'error', duration: 0 });
      logDiag('ketcher.load', { record: rs.id, revision: rs.revision, outcome: 'error', message: err.message });
    }
  }
}

function switchView(view, options = {}) {
  if (!['data', 'draw'].includes(view) || state.writing) return;
  const rs = currentRecord();
  if (state.view === view) { if (options.focusTab && rs) $(view === 'data' ? '#tabData' : '#tabDraw').focus(); return; }
  closeMenus(); closeQueue({ returnFocus: false });
  if (rs) {
    if (state.view === 'data') rs.scroll.data = $('#panelData').scrollTop;
  }
  state.view = view;
  $('#panelData').hidden = view !== 'data';
  $('#panelDraw').hidden = view !== 'draw';
  renderAll();
  if (view === 'draw') {
    kickKetcher();
  } else {
    if (rs) {
      requestAnimationFrame(() => { $('#panelData').scrollTop = rs.scroll.data || 0; });
      if (pendingStructureWork(rs)) showToast('结构有修改，返回重绘', { kind: 'warn', duration: 3600 });
    }
  }
  if (options.focusTab) $(view === 'data' ? '#tabData' : '#tabDraw').focus();
}

// ---------- Structure preview / draft / save ----------
function randomId() {
  if (window.crypto && typeof window.crypto.randomUUID === 'function') return window.crypto.randomUUID();
  return `${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function snapshotStructure(rs, reason = '替换前') {
  const snap = {
    at: Date.now(), reason,
    appliedSmiles: rs.structure.appliedSmiles,
    appliedStructure: F.deepClone(rs.structure.appliedStructure),
    text: { ...rs.structure.text }, syncedText: { ...rs.structure.syncedText },
    preview: rs.structure.preview, previewState: rs.structure.previewState, previewFailed: rs.structure.previewFailed,
    canvasDirty: rs.structure.canvasDirty, textDirty: rs.structure.textDirty,
    loadedSmiles: rs.structure.loadedSmiles, restoreSmiles: rs.structure.restoreSmiles,
    target: rs.structure.target,
  };
  rs.structure.snapshots.push(snap);
  if (rs.structure.snapshots.length > 5) rs.structure.snapshots.shift();
  return snap;
}

async function restoreSnapshot(rs, snap) {
  if (!rs || !snap) return;
  rs.structure.appliedSmiles = snap.appliedSmiles;
  rs.structure.appliedStructure = F.deepClone(snap.appliedStructure);
  rs.structure.text = { ...snap.text };
  rs.structure.syncedText = { ...snap.syncedText };
  rs.structure.preview = snap.preview;
  rs.structure.previewState = snap.previewState;
  rs.structure.previewFailed = snap.previewFailed;
  rs.structure.restoreSmiles = snap.restoreSmiles;
  rs.structure.target = snap.target;
  rs.structure.canvasDirty = false;
  rs.structure.textDirty = false;
  rs.lastSaveError = null;
  if (state.adapterReady && state.adapter && state.adapterRecordId === rs.id) {
    const gen = state.adapter.newRecord();
    const smiles = rs.structure.appliedSmiles || rs.structure.text.reaction || '';
    try { await state.adapter.setSmiles(smiles, { generation: gen, reason: 'snapshot' }); rs.structure.loadedSmiles = smiles; }
    catch (err) { showToast(`快照已恢复到草稿，但画布载入失败：${err.message || err}`, { kind: 'error', duration: 0 }); }
  }
  renderAll();
  if (state.drawerRefresh) state.drawerRefresh();
  showToast('已恢复结构快照', { duration: 2400 });
}

async function setCanvasContent(rs, smiles, reason = 'program') {
  if (!rs) throw new Error('当前记录不存在');
  if (!state.adapterReady || !state.adapter) return false;
  const gen = state.adapter.newRecord();
  await state.adapter.setSmiles(smiles, { generation: gen, reason });
  if (gen !== state.adapter.generation || currentRecord() !== rs) return false;
  rs.structure.loadedSmiles = smiles;
  rs.structure.restoreSmiles = smiles;
  rs.structure.canvasDirty = false;
  return true;
}

async function getCanvasSmilesGuarded(rs) {
  if (!state.adapterReady || !state.adapter) throw new Error('Ketcher 尚未就绪');
  const op = ++rs.structure.opSeq;
  const smiles = await state.adapter.getSmiles();
  if (currentRecord() !== rs || op !== rs.structure.opSeq) {
    const err = new Error('画布读取已作废'); err.code = 'stale'; throw err;
  }
  return smiles;
}

async function chooseStructureDirection(rs) {
  return openChoice({
    title: '画布与文本都有修改',
    message: '两边都已改动；请选择以哪一边为准，或取消保留两份草稿。没有自动的最后写入覆盖。',
    choices: [
      { value: 'canvas_text', label: '以画布为准 · 画布 → 文本', description: '读取当前画布，覆盖文本区的三栏内容；不提交。' },
      { value: 'text_canvas', label: '以文本为准 · 文本 → 画布', description: '解析文本区，校验并载入画布与草稿；不提交。' },
    ],
  });
}

async function canvasCandidate(rs) {
  const raw = String(await getCanvasSmilesGuarded(rs) || '').trim();
  if (!raw) throw new Error('画布为空，未提取到结构');
  const parsed = F.parseReactionRoles(raw);
  if (parsed.kind === 'three-part') {
    const err = new Error('画布含试剂的三段反应（A>B>C）。当前 ChemEx 结构契约只支持 reactants>>products；不会把含试剂的三段反应压成双箭头。请移除试剂段后重试。');
    err.code = 'THREE_PART_REACTION'; throw err;
  }
  if (parsed.kind === 'invalid' || parsed.kind === 'empty') throw new Error('无法从画布解析出明确结构');
  if (parsed.kind === 'molecule') {
    const choice = await openChoice({
      title: '画布中只有单个分子',
      message: '单分子无法单凭点号判断反应角色。请明确选择目标侧，另一侧保持当前草稿。',
      choices: [
        { value: 'product', label: '作为产物', description: '只替换产物一侧，保留当前反应物。' },
        { value: 'reactant', label: '作为反应物', description: '只替换反应物一侧，保留当前产物。' },
      ],
    });
    if (!choice) { const err = new Error('已取消'); err.code = 'user_cancelled'; throw err; }
    const applied = F.parseReactionRoles(rs.structure.appliedSmiles || '');
    const curR = applied.kind === 'reaction' ? applied.reactants : [];
    const curP = applied.kind === 'reaction' ? applied.products : [];
    return { raw, smiles: F.reactionFromSide(parsed.components, choice, curR, curP), role: choice };
  }
  return { raw, smiles: raw, role: null };
}

function textCandidate(rs) {
  const t = rs.structure.text;
  const reactionText = String(t.reaction || '').trim();
  if (reactionText) {
    const parsed = F.parseReactionRoles(reactionText);
    if (parsed.kind === 'three-part') {
      const err = new Error('文本含试剂的三段反应（A>B>C）。当前 ChemEx 契约不支持 agent 段，不会压成双箭头；请改写为 reactants>>products 或关闭抽屉保留原文本。');
      err.code = 'THREE_PART_REACTION'; throw err;
    }
    if (parsed.kind === 'empty' || parsed.kind === 'invalid') throw new Error('完整反应 SMILES 无法解析');
    return { raw: reactionText, smiles: reactionText, role: null };
  }
  const left = F.splitDot(t.reactants || '');
  const right = F.splitDot(t.products || '');
  if (!left.length && !right.length) throw new Error('请输入反应物、产物或完整反应 SMILES');
  if (!left.length || !right.length) throw new Error('当前画布需要完整的反应物与产物；请补齐缺失一侧，或填写明确角色的完整反应 SMILES');
  return { raw: F.joinReactionRoles(left, right), smiles: F.joinReactionRoles(left, right), role: null };
}

async function validateStructureDraft(rs, smiles) {
  const res = await api('/api/structure/preview', {
    method: 'POST', body: { reaction_id: rs.id, reaction_smiles: smiles }, timeoutMs: 20000,
  });
  const status = res.structure_status;
  if (status === 'invalid') throw new Error('RDKit 结构校验未通过；原始草稿与画布保留。');
  if (status === 'unresolved') throw new Error('结构缺少可解析的分子；原始草稿与画布保留。');
  return res;
}

function applyValidatedStructure(rs, validated, options = {}) {
  const s = validated.structure;
  rs.structure.appliedSmiles = s.reaction_smiles || '';
  rs.structure.appliedStructure = s;
  rs.structure.preview = validated.preview || null;
  rs.structure.previewState = validated.preview ? 'ready' : 'failed';
  rs.structure.previewFailed = !validated.preview;
  const text = defaultTextForStructure(s, rs.structure.appliedSmiles);
  rs.structure.text = { ...text };
  rs.structure.syncedText = { ...text };
  rs.structure.textDirty = false;
  if (options.canvasClean !== false) rs.structure.canvasDirty = false;
  rs.lastSaveError = null;
  rs.previewFailed = false;
}

async function pullCanvasToText(rs, options = {}) {
  if (rs.structure.canvasDirty && rs.structure.textDirty && !options.skipConflict) {
    const choice = await chooseStructureDirection(rs);
    if (!choice) return false;
    if (choice === 'text_canvas') return pushTextToCanvas(rs, { skipConflict: true });
  }
  const raw = String(await getCanvasSmilesGuarded(rs) || '').trim();
  if (!raw) throw new Error('画布为空，无法提取到文本');
  const parsed = F.parseReactionRoles(raw);
  if (parsed.kind === 'three-part') {
    rs.structure.text = { reactants: parsed.reactants.join('.'), products: parsed.products.join('.'), reaction: raw };
    rs.structure.textDirty = true;
    renderDrawView(rs); if (state.drawerRefresh) state.drawerRefresh();
    const err = new Error('已把含试剂的三段 SMILES 原样放入文本区，但未压缩、未应用；当前契约不支持 agent 段。');
    err.code = 'THREE_PART_REACTION'; throw err;
  }
  if (parsed.kind === 'invalid' || parsed.kind === 'empty') throw new Error('无法从画布解析出明确结构');
  if (parsed.kind === 'molecule') {
    const choice = await openChoice({
      title: '画布中只有单个分子',
      message: '请选择它在文本中代表哪一侧；不会按点号推断角色。',
      choices: [
        { value: 'product', label: '作为产物' },
        { value: 'reactant', label: '作为反应物' },
      ],
    });
    if (!choice) return false;
    const applied = F.parseReactionRoles(rs.structure.appliedSmiles || '');
    const curR = applied.kind === 'reaction' ? applied.reactants : [];
    const curP = applied.kind === 'reaction' ? applied.products : [];
    const next = F.parseReactionRoles(F.reactionFromSide(parsed.components, choice, curR, curP));
    rs.structure.text = { reactants: next.reactants.join('.'), products: next.products.join('.'), reaction: next.raw };
    rs.structure.textDirty = true;
    // The canvas remains a single molecule; this text now includes an explicit
    // role decision and must be reviewed/applied via the text direction.
    rs.structure.canvasDirty = true;
    renderDrawView(rs); if (state.drawerRefresh) state.drawerRefresh();
    return true;
  }
  rs.structure.text = { reactants: parsed.reactants.join('.'), products: parsed.products.join('.'), reaction: raw };
  rs.structure.syncedText = { ...rs.structure.text };
  rs.structure.textDirty = false;
  renderDrawView(rs); if (state.drawerRefresh) state.drawerRefresh();
  showToast('画布 → 文本：已提取，尚未应用或提交', { duration: 2400 });
  return true;
}

async function pushTextToCanvas(rs, options = {}) {
  if (rs.structure.canvasDirty && rs.structure.textDirty && !options.skipConflict) {
    const choice = await chooseStructureDirection(rs);
    if (!choice) return false;
    if (choice === 'canvas_text') return pullCanvasToText(rs, { skipConflict: true });
  }
  const candidate = textCandidate(rs);
  const validated = await validateStructureDraft(rs, candidate.smiles);
  applyValidatedStructure(rs, validated, { canvasClean: false });
  if (state.adapterReady && state.adapter) await setCanvasContent(rs, validated.structure.reaction_smiles, 'text');
  rs.structure.canvasDirty = false;
  rs.structure.textDirty = false;
  renderAll(); if (state.drawerRefresh) state.drawerRefresh();
  showToast('文本 → 画布：已应用到草稿 · 尚未提交', { duration: 2600 });
  return true;
}

async function applyCanvasOrTextToDraft(rs, options = {}) {
  if (!rs || state.writing || state.extracting) return false;
  const canvasDirty = rs.structure.canvasDirty;
  const textDirty = rs.structure.textDirty;
  if (!canvasDirty && !textDirty) {
    if (!options.quiet) showToast('没有新的结构修改需要应用到草稿', { duration: 1800 });
    return false;
  }
  state.extracting = true;
  rs.lastSaveError = null;
  renderTopbar(); renderDrawView(rs);
  try {
    let direction = options.direction || null;
    if (canvasDirty && textDirty && !direction) {
      const choice = await chooseStructureDirection(rs);
      if (!choice) return false;
      direction = choice === 'canvas_text' ? 'canvas' : 'text';
    } else if (!direction) direction = canvasDirty ? 'canvas' : 'text';
    if (direction === 'text') {
      return await pushTextToCanvas(rs, { skipConflict: true });
    }
    // canvas -> draft; after explicit canvas precedence, text mirrors it.
    const candidate = await canvasCandidate(rs);
    const validated = await validateStructureDraft(rs, candidate.smiles);
    applyValidatedStructure(rs, validated, { canvasClean: candidate.role ? false : true });
    if (candidate.role && state.adapterReady && state.adapter) {
      // A single molecule needed an explicit role choice; only now is the
      // canvas itself the complete reaction represented by the draft.
      await setCanvasContent(rs, validated.structure.reaction_smiles, 'role-compose');
    }
    rs.structure.canvasDirty = false;
    rs.structure.textDirty = false;
    renderAll(); if (state.drawerRefresh) state.drawerRefresh();
    if (!options.quiet) {
      const warned = validated.structure_status === 'needs_review' || (validated.flags || []).some((f) => /STRUCTURE|MISSING/.test(f));
      showToast(warned ? '已应用到草稿 · 结构有校验警告，尚未提交' : '已应用到草稿 · 尚未提交',
        { kind: warned ? 'warn' : 'ok', duration: warned ? 5000 : 2400 });
    }
    return true;
  } catch (err) {
    if (err && err.code === 'user_cancelled') return false;
    rs.lastSaveError = err.message || String(err);
    renderTopbar(); renderDrawView(rs);
    logDiag('structure.extract', { record: rs.id, revision: rs.revision, outcome: 'error', message: err.message });
    showToast(`无法应用到草稿：${err.message || err}`, { kind: 'error', duration: 0 });
    return false;
  } finally {
    state.extracting = false;
    if (currentRecord() === rs) { renderTopbar(); if (state.view === 'draw') renderDrawView(rs); if (state.drawerRefresh) state.drawerRefresh(); }
  }
}

function applyStructureSaveResult(rs, fresh, previewFailed = false) {
  const oldStructure = rs.structure;
  const freshFields = F.draftFromPayload(fresh.payload);
  const newStructure = F.deepClone((fresh.payload && fresh.payload.structure) || {});
  const newSmiles = F.reactionTextFromStructure(newStructure);
  rs.detail = fresh;
  rs.revision = fresh.revision;
  rs.status = fresh.review_status;
  rs.evidence = fresh.evidence || [];
  rs.last_review = fresh.last_review || null;
  rs.review_count = fresh.review_count || 0;
  // Fields other than the structure are deliberately NOT adopted into the
  // draft here: this write saved only the structure. The server snapshot
  // becomes the new baseline so remaining field edits stay visible/dirty.
  rs.baseline = { ...freshFields };
  rs.structure.serverSmiles = newSmiles;
  rs.structure.appliedSmiles = newSmiles;
  rs.structure.appliedStructure = newStructure;
  rs.image = { src: fresh.structure_image || null, status: fresh.structure_image ? 'loading' : 'missing', token: rs.image?.token || 0 };
  rs.previewFailed = Boolean(previewFailed);
  oldStructure.preview = null;
  oldStructure.previewState = 'none';
  oldStructure.previewFailed = false;
  oldStructure.canvasDirty = false;
  oldStructure.textDirty = false;
  oldStructure.restoreSmiles = newSmiles;
  oldStructure.loadedSmiles = oldStructure.loadedSmiles || null;
  oldStructure.pendingRequestId = null;
  const text = defaultTextForStructure(newStructure, newSmiles);
  oldStructure.text = { ...text };
  oldStructure.syncedText = { ...text };
  rs.lastSaveError = null;
  rs.structure = oldStructure;
}

async function verifyStructureAfterUnknown(rs, beforeRevision, candidate, requestId) {
  try {
    const fresh = await api(`/api/reaction?rxn=${encodeURIComponent(rs.id)}`, { timeoutMs: 10000 });
    if (fresh.revision > beforeRevision
        && ((fresh.payload?.structure?.reaction_smiles || '') === candidate
             || (fresh.payload?.structure?.structure_hash && fresh.payload.structure.structure_hash === rs.structure.appliedStructure.structure_hash))) {
      applyStructureSaveResult(rs, fresh, false);
      rs.structure.pendingRequestId = null;
      state.errorBanner = null;
      logDiag('structure.save', { record: rs.id, revision: fresh.revision, outcome: 'confirmed_after_timeout' });
      showToast('超时后回读确认：结构已保存', { duration: 3800 });
      await refreshList({ quiet: true }).catch(() => {});
      renderAll();
      return true;
    }
    logDiag('structure.save', { record: rs.id, revision: rs.revision, outcome: 'unknown_not_committed' });
    rs.structure.pendingRequestId = requestId;
    rs.lastSaveError = '保存结果未确认';
    state.errorBanner = {
      recordId: rs.id, text: '保存结果未确认：已回读服务端，未发现本次结构写入。草稿已保留，可手动重试。',
      actionLabel: '重试保存', action: () => performStructureSave(rs),
    };
    showToast('保存结果未确认，草稿已保留', { kind: 'warn', duration: 0 });
    renderAll();
    return false;
  } catch (readErr) {
    logDiag('structure.save', { record: rs.id, revision: rs.revision, outcome: 'readback_failed', message: readErr.message });
    rs.structure.pendingRequestId = requestId;
    rs.lastSaveError = '保存超时，回读失败';
    if (readErr instanceof ApiError && readErr.network) setConnected(false);
    showToast('保存超时，回读也失败；草稿已保留，连接恢复后先核实再重试。', { kind: 'error', duration: 0 });
    renderAll();
    return false;
  }
}

async function performStructureSave(rs, options = {}) {
  if (!rs || state.writing) return false;
  if (!state.connected) { showToast('连接已断开，当前只保留草稿，未写入服务端', { kind: 'warn', duration: 3000 }); return false; }
  const candidate = rs.structure.appliedSmiles || '';
  if (!candidate) { showToast('当前结构为空，未写入', { kind: 'warn', duration: 2600 }); return false; }
  if (!appliedStructureDirty(rs)) return true;
  const beforeRevision = rs.revision;
  const requestId = rs.structure.pendingRequestId || randomId();
  rs.structure.pendingRequestId = requestId;
  state.writing = true;
  rs.lastSaveError = null;
  if (!options.silent) { state.errorBanner = null; }
  renderAll();
  try {
    const result = await api('/api/reaction-structure', {
      method: 'POST', timeoutMs: 15000,
      body: { reaction_id: rs.id, expected_revision: beforeRevision, reaction_smiles: candidate,
        reviewer: state.reviewer, request_id: requestId },
    });
    if (currentRecord() !== rs) return false;
    rs.structure.pendingRequestId = null;
    state.writing = false;
    applyStructureSaveResult(rs, result.reaction, Boolean(result.preview_failed));
    logDiag('structure.save', { record: rs.id, revision: rs.revision, outcome: 'ok' });
    await refreshList({ quiet: true }).catch(() => {});
    if (result.preview_failed) {
      state.errorBanner = {
        recordId: rs.id, text: '结构已保存，预览刷新失败', actionLabel: '重试预览',
        action: () => retryStructurePreview(rs),
      };
      showToast('结构已保存，预览刷新失败', {
        kind: 'warn', duration: 0, actions: [{ label: '重试预览', onClick: () => retryStructurePreview(rs), persist: true }],
      });
      logDiag('structure.preview', { record: rs.id, revision: rs.revision, outcome: 'failed' });
    } else if (!options.silent) {
      showToast(`结构已保存至草稿 · revision ${rs.revision}`, { duration: 3000 });
    }
    renderAll();
    return true;
  } catch (err) {
    if (currentRecord() !== rs) return false;
    if (err instanceof ApiError && (err.timedOut || err.network) && !err.status) {
      state.writing = false;
      return await verifyStructureAfterUnknown(rs, beforeRevision, candidate, requestId);
    }
    if (err instanceof ApiError && err.status === 409) {
      let fresh = null;
      try { fresh = await api(`/api/reaction?rxn=${encodeURIComponent(rs.id)}`, { timeoutMs: 10000 }); } catch { /* keep original conflict */ }
      if (/duplicate review request/i.test(err.message || '') && fresh
          && fresh.revision > beforeRevision && (fresh.payload?.structure?.reaction_smiles || '') === candidate) {
        state.writing = false;
        rs.structure.pendingRequestId = null;
        applyStructureSaveResult(rs, fresh, false);
        logDiag('structure.save', { record: rs.id, revision: fresh.revision, outcome: 'confirmed_duplicate' });
        showToast('同一保存请求已在服务端完成，已合并权威返回', { duration: 3200 });
        await refreshList({ quiet: true }).catch(() => {});
        renderAll();
        return true;
      }
      if (fresh) {
        rs.structure.pendingRequestId = null;
        state.writing = false;
        rs.lastSaveError = '版本冲突';
        logDiag('structure.save', { record: rs.id, revision: beforeRevision, outcome: 'conflict' });
        openConflictDialog(rs, fresh);
      } else {
        state.writing = false;
        rs.lastSaveError = '版本冲突';
        state.errorBanner = { recordId: rs.id, text: '版本冲突；草稿保留。请稍后查看对比或重载。', actionLabel: '查看对比', action: async () => {
          try { const fresh = await api(`/api/reaction?rxn=${encodeURIComponent(rs.id)}`); openConflictDialog(rs, fresh); } catch (e) { showToast(e.message, { kind: 'error', duration: 0 }); }
        } };
      }
    } else if (err instanceof ApiError && err.status === 403) {
      state.writing = false;
      rs.lastSaveError = '无权限';
      state.errorBanner = { recordId: rs.id, text: `无权限写入：${err.message || err}。权限或来源校验未通过，草稿保留。` };
      logDiag('structure.save', { record: rs.id, revision: beforeRevision, outcome: 'permission_denied' });
    } else if (err instanceof ApiError && err.status === 400) {
      state.writing = false;
      rs.lastSaveError = '结构校验失败';
      state.errorBanner = { recordId: rs.id, text: `结构校验失败：${err.message || err}。草稿保留；不会覆盖服务端结构。` };
      logDiag('structure.save', { record: rs.id, revision: beforeRevision, outcome: 'validation_failed' });
    } else {
      state.writing = false;
      rs.lastSaveError = '保存失败';
      if (err instanceof ApiError && err.network) setConnected(false);
      state.errorBanner = {
        recordId: rs.id, text: `保存失败：${err.message || err}。全部草稿已保留，可手动重试。`,
        actionLabel: '重试保存', action: () => performStructureSave(rs),
      };
      logDiag('structure.save', { record: rs.id, revision: beforeRevision, outcome: 'error', message: err.message });
    }
    if (currentRecord() === rs) renderAll();
    return false;
  } finally {
    if (state.writing) { state.writing = false; if (currentRecord() === rs) renderAll(); }
  }
}

async function retryStructurePreview(rs) {
  if (!rs || state.writing) return;
  try {
    const fresh = await api(`/api/reaction?rxn=${encodeURIComponent(rs.id)}`, { timeoutMs: 10000 });
    if (fresh.revision !== rs.revision) { openConflictDialog(rs, fresh); return; }
    if (fresh.structure_image) {
      rs.detail = fresh;
      rs.image = { src: fresh.structure_image, status: 'loading', token: rs.image?.token || 0 };
      rs.previewFailed = false;
      state.errorBanner = null;
      logDiag('structure.preview', { record: rs.id, revision: rs.revision, outcome: 'ok' });
      renderAll();
      showToast('结构预览已刷新', { duration: 2200 });
    } else {
      state.errorBanner = { recordId: rs.id, text: '结构已保存，预览仍未生成；未再次写入结构。', actionLabel: '再次重试预览', action: () => retryStructurePreview(rs) };
      showToast('预览仍未生成，未重复写入结构', { kind: 'warn', duration: 3000 });
      renderAll();
    }
  } catch (err) {
    showToast(`刷新预览失败：${err.message || err}`, { kind: 'error', duration: 0 });
  }
}

function compareDisplay(key, value) {
  if (value === null || value === undefined || value === '') return '—';
  if (key === 'outcome') return F.OUTCOME_LABELS[value] || String(value);
  if (key === 'yield_type') return F.YIELD_TYPE_OPTIONS.find((o) => o.value === value)?.label || String(value);
  if (key === 'yield_scope') return F.YIELD_SCOPE_OPTIONS.find((o) => o.value === value)?.label || String(value);
  let s = String(value);
  if (s.length > 180) s = `${s.slice(0, 180)}…`;
  return s;
}

function openConflictDialog(rs, fresh) {
  const serverDraft = F.draftFromPayload(fresh.payload);
  const body = h('div');
  body.appendChild(h('p', { class: 'cx-dialog-text', text: '服务端已有新版本，本地草稿尚未写入。请先对比；继续编辑不会自动覆盖任何一方。' }));
  body.appendChild(h('p', { class: 'cx-dialog-text muted', text: `本地基准 revision ${rs.revision} · 服务端 revision ${fresh.revision} · 服务端状态 ${F.statusLabel(fresh.review_status)}` }));
  const table = h('table', { class: 'cx-conflict-table' });
  table.appendChild(h('thead', {}, h('tr', {}, h('th', { text: '字段' }), h('th', { text: '本地草稿' }), h('th', { text: '服务端新版本' }))));
  const tb = h('tbody');
  let diffCount = 0;
  for (const key of F.FIELD_KEYS) {
    if (F.valuesEqual(key, rs.draft[key], serverDraft[key])) continue;
    diffCount++;
    tb.appendChild(h('tr', {}, h('td', { text: fieldLabel(key) }),
      h('td', { class: 'cx-conflict-local', text: compareDisplay(key, rs.draft[key]) }),
      h('td', { class: 'cx-conflict-server', text: compareDisplay(key, serverDraft[key]) })));
  }
  const serverSmiles = F.reactionTextFromStructure(fresh.payload.structure || {});
  if (rs.structure.appliedSmiles !== serverSmiles) {
    diffCount++;
    tb.appendChild(h('tr', {}, h('td', { text: '反应结构 SMILES' }),
      h('td', { class: 'cx-conflict-local', text: compareDisplay('structure', rs.structure.appliedSmiles) }),
      h('td', { class: 'cx-conflict-server', text: compareDisplay('structure', serverSmiles) })));
  }
  if (!diffCount) tb.appendChild(h('tr', {}, h('td', { colspan: '3', class: 'cx-subtle', text: '字段内容没有差异；可能只是元数据或版本基线已更新。' })));
  table.appendChild(tb); body.appendChild(table);
  body.appendChild(h('p', { class: 'cx-dialog-text muted', text: '重载服务端会放弃本地草稿与结构草稿；保留本地可稍后再对比或重载。' }));

  const reload = button('重载服务端（放弃本地）', 'cx-btn', () => {
    reloadRecordFromServer(rs, fresh);
    dlg.close('reload');
  });
  reload.style.color = 'var(--danger-ink)';
  const keep = button('保留草稿，继续编辑', 'cx-btn cx-primary', () => {
    state.errorBanner = {
      recordId: rs.id, text: `版本冲突：服务端 revision ${fresh.revision}，本地草稿已保留。`,
      actionLabel: '查看对比 / 重载', action: () => openConflictDialog(rs, fresh),
    };
    renderGlobalErrorBanner(rs);
    dlg.close('keep');
  });
  const dlg = openDialog({ title: '版本冲突对比', body, footer: [reload, keep], wide: true,
    onClose: (result) => {
      if (result !== 'reload' && currentRecord() === rs) renderAll();
    } });
}

function reloadRecordFromServer(rs, fresh) {
  const sameAdapter = state.adapterReady && state.adapter && state.adapterRecordId === rs.id;
  adoptDetail(rs, fresh, { resetFields: true, resetStructure: true });
  rs.structure.snapshots = [];
  rs.structure.pendingRequestId = null;
  rs.errors = {}; rs.editing = null; rs.lastSaveError = null; rs.advancedOpen = false;
  if (state.errorBanner && state.errorBanner.recordId === rs.id) state.errorBanner = null;
  if (sameAdapter) {
    const gen = state.adapter.newRecord();
    state.adapter.setSmiles(rs.structure.appliedSmiles || '', { generation: gen, reason: 'reload' }).catch(() => {});
  }
  renderAll();
  if (state.drawerRefresh) state.drawerRefresh();
  logDiag('conflict.reload', { record: rs.id, revision: rs.revision, outcome: 'ok' });
}

function reviewWriteMatches(fresh, beforeRevision, decision, changes) {
  if (!fresh || fresh.revision <= beforeRevision) return false;
  const st = fresh.review_status;
  if (decision === 'confirm') return st === 'human_confirmed';
  if (decision === 'needs_fix') return st === 'needs_fix';
  if (decision === 'reject') return st === 'rejected' && (changes.notes === undefined || String(fresh.payload?.notes ?? '') === String(changes.notes ?? ''));
  if (decision === 'reextract') return st === 'needs_review';
  if (decision === 'draft_edit') {
    const d = F.draftFromPayload(fresh.payload);
    return Object.keys(changes).every((key) => F.FIELD_KEYS.includes(key) ? F.valuesEqual(key, d[key], changes[key]) : true);
  }
  return false;
}

async function refreshCurrentAfterReviewWrite(rs, resetFields = true) {
  try {
    const fresh = await api(`/api/reaction?rxn=${encodeURIComponent(rs.id)}`, { timeoutMs: 10000 });
    adoptDetail(rs, fresh, { resetFields, resetStructure: resetFields });
    rs.structure.pendingRequestId = null;
    rs.lastSaveError = null;
    if (state.errorBanner && state.errorBanner.recordId === rs.id) state.errorBanner = null;
    await refreshList({ quiet: true }).catch(() => {});
    renderAll();
    showToast('记录已刷新', { duration: 2000 });
    logDiag('review.refresh', { record: rs.id, revision: rs.revision, outcome: 'ok' });
  } catch (err) {
    showToast(`刷新记录失败：${err.message || err}。未重复提交。`, { kind: 'error', duration: 0 });
  }
}

async function performReviewWrite(rs, decision, changes, options = {}) {
  if (!rs || state.writing) return false;
  if (!state.connected) { showToast('连接已断开，草稿已保留，写入已禁用', { kind: 'warn', duration: 2600 }); return false; }
  const beforeRevision = rs.revision;
  const requestId = options.requestId || randomId();
  const oldItems = (state.list.items || []).slice();
  const oldIdx = oldItems.findIndex((x) => x.reaction_id === rs.id);
  const nextCandidateId = oldIdx >= 0
    ? (oldItems[oldIdx + 1]?.reaction_id || oldItems[oldIdx - 1]?.reaction_id || null)
    : null;
  state.writing = true;
  rs.lastSaveError = null;
  state.errorBanner = null;
  renderAll();
  try {
    const result = await api('/api/apply-review-patch', {
      method: 'POST', timeoutMs: 15000,
      body: { reaction_id: rs.id, expected_revision: beforeRevision, decision, changes,
        reviewer: state.reviewer, request_id: requestId },
    });
    if (currentRecord() !== rs) return false;
    let fresh = null;
    try { fresh = await api(`/api/reaction?rxn=${encodeURIComponent(rs.id)}`, { timeoutMs: 10000 }); } catch { /* local reconcile below */ }
    state.writing = false;
    if (fresh) {
      adoptDetail(rs, fresh, { resetFields: true, resetStructure: true });
    } else {
      // The write itself succeeded. Keep the local draft as the new baseline and
      // present a refresh-only action; never re-submit the review on retry.
      rs.revision = result.revision;
      rs.status = result.review_status;
      rs.baseline = { ...rs.draft };
      rs.detail = { ...rs.detail, revision: rs.revision, review_status: rs.review_status };
      rs.structure.appliedSmiles = rs.structure.serverSmiles;
      rs.lastSaveError = '记录刷新失败';
      state.errorBanner = {
        recordId: rs.id, text: '已提交成功，但刷新记录失败。请刷新记录，不会重复提交。',
        actionLabel: '刷新记录', action: () => refreshCurrentAfterReviewWrite(rs, true),
      };
      showToast('已提交成功，但刷新记录失败；请点击刷新，不会重复提交。', { kind: 'warn', duration: 0 });
    }
    await refreshList({ quiet: true }).catch(() => {});
    const labels = { confirm: '已确认通过', draft_edit: '已保存修改', needs_fix: '已标记需修', reject: '已排除', reextract: '已请求重提取' };
    if (!options.silent && !fresh) {
      // persistent error already shown; do not add a misleading success toast.
    } else if (!options.silent) {
      const extra = result.invalidation ? ' · 结构已重绘' : '';
      const toastActions = [];
      if (decision === 'confirm' || decision === 'reject') {
        const candidate = nextCandidateId && state.list.items.some((x) => x.reaction_id === nextCandidateId)
          ? nextCandidateId : (state.list.items[0]?.reaction_id || null);
        if (candidate && candidate !== rs.id) {
          toastActions.push({ label: `下一条 · ${candidate}`, onClick: () => { void requestOpenRecord(candidate); } });
        }
      }
      showToast(`${labels[decision] || '已写入'} · revision ${rs.revision}${extra}`,
        { duration: toastActions.length ? 5200 : 3200, actions: toastActions });
    }
    logDiag('review.write', { record: rs.id, revision: rs.revision, outcome: 'ok', message: decision });
    renderAll();
    return true;
  } catch (err) {
    if (currentRecord() !== rs) return false;
    if (err instanceof ApiError && (err.timedOut || err.network) && !err.status) {
      try {
        const fresh = await api(`/api/reaction?rxn=${encodeURIComponent(rs.id)}`, { timeoutMs: 10000 });
        if (reviewWriteMatches(fresh, beforeRevision, decision, changes)) {
          state.writing = false;
          adoptDetail(rs, fresh, { resetFields: true, resetStructure: true });
          await refreshList({ quiet: true }).catch(() => {});
          showToast('超时后回读确认：本次审核写入已保存', { duration: 3400 });
          logDiag('review.write', { record: rs.id, revision: fresh.revision, outcome: 'confirmed_after_timeout' });
          renderAll();
          return true;
        }
        state.writing = false;
        rs.lastSaveError = '保存结果未确认';
        state.errorBanner = {
          recordId: rs.id, text: '保存结果未确认：已回读服务端，未发现可确认的写入。草稿已保留，可手动重试。',
          actionLabel: '重试保存', action: () => performReviewWrite(rs, decision, changes, { ...options, requestId }),
        };
        showToast('保存结果未确认，草稿已保留', { kind: 'warn', duration: 0 });
      } catch (readErr) {
        state.writing = false;
        if (readErr instanceof ApiError && readErr.network) setConnected(false);
        rs.lastSaveError = '保存超时，回读失败';
        state.errorBanner = {
          recordId: rs.id, text: '保存超时，回读也失败；草稿全部保留。连接恢复后先核实，再决定是否重试。',
          actionLabel: '回读核实', action: () => refreshCurrentAfterReviewWrite(rs, false),
        };
        showToast('保存超时，回读失败；草稿已保留', { kind: 'error', duration: 0 });
      }
      logDiag('review.write', { record: rs.id, revision: beforeRevision, outcome: 'unknown', message: err.message });
      if (currentRecord() === rs) renderAll();
      return false;
    }
    if (err instanceof ApiError && err.status === 409) {
      let fresh = null;
      try { fresh = await api(`/api/reaction?rxn=${encodeURIComponent(rs.id)}`, { timeoutMs: 10000 }); } catch { /* keep error */ }
      state.writing = false;
      rs.lastSaveError = '版本冲突';
      logDiag('review.write', { record: rs.id, revision: beforeRevision, outcome: 'conflict' });
      if (fresh) openConflictDialog(rs, fresh);
      else {
        state.errorBanner = { recordId: rs.id, text: '版本冲突；草稿已保留，请稍后对比或重载。' };
        showToast('版本冲突，草稿已保留', { kind: 'error', duration: 0 });
      }
    } else if (err instanceof ApiError && err.status === 403) {
      state.writing = false;
      rs.lastSaveError = '无权限';
      state.errorBanner = { recordId: rs.id, text: `无权限：${err.message || err}。来源或人工确认校验失败，写入未发生，草稿保留。` };
      showToast('无权限写入，草稿已保留', { kind: 'error', duration: 0 });
      logDiag('review.write', { record: rs.id, revision: beforeRevision, outcome: 'permission_denied' });
    } else if (err instanceof ApiError && err.status === 400) {
      state.writing = false;
      rs.lastSaveError = '校验失败';
      state.errorBanner = { recordId: rs.id, text: `校验失败：${err.message || err}。草稿保留，可修正后重试。` };
      showToast('提交前校验失败，草稿已保留', { kind: 'error', duration: 0 });
      logDiag('review.write', { record: rs.id, revision: beforeRevision, outcome: 'validation_failed', message: err.message });
    } else {
      state.writing = false;
      rs.lastSaveError = '保存失败';
      if (err instanceof ApiError && err.network) setConnected(false);
      state.errorBanner = {
        recordId: rs.id, text: `保存失败：${err.message || err}。草稿已全部保留，可重试。`,
        actionLabel: '重试保存', action: () => performReviewWrite(rs, decision, changes, { ...options, requestId }),
      };
      logDiag('review.write', { record: rs.id, revision: beforeRevision, outcome: 'error', message: err.message });
    }
    if (currentRecord() === rs) renderAll();
    return false;
  } finally {
    if (state.writing) { state.writing = false; if (currentRecord() === rs) renderAll(); }
  }
}

async function saveDraftForLeave(rs) {
  if (pendingStructureWork(rs)) return false;
  if (appliedStructureDirty(rs)) {
    const ok = await performStructureSave(rs, { silent: true });
    if (!ok) return false;
  }
  const changes = F.diffDraft(rs.draft, rs.baseline);
  if (!Object.keys(changes).length) return true;
  return await performReviewWrite(rs, 'draft_edit', changes, { silent: true });
}

async function saveModifiedRecord(rs, kind) {
  if (!rs || state.writing) return;
  if ((kind === 'save_changes' || kind === 'reconfirm') && appliedStructureDirty(rs)) {
    const ok = await performStructureSave(rs, { silent: true });
    if (!ok) return;
    rs = currentRecord();
  }
  const changes = F.diffDraft(rs.draft, rs.baseline);
  if (kind === 'save_changes' && !Object.keys(changes).length) {
    showToast('结构已保存；没有额外的字段修改', { duration: 2400 });
    return;
  }
  if (kind === 'reconfirm') await performReviewWrite(rs, 'confirm', changes, {});
  else await performReviewWrite(rs, 'draft_edit', changes, {});
}

async function submitDecision(decision, options = {}) {
  const rs = currentRecord();
  if (!rs || state.writing || !state.connected) return;
  if (!commitActiveEditor(rs)) return;
  if (pendingStructureWork(rs)) {
    const go = await openConfirm({
      title: '结构有修改', message: '画布或文本中的结构修改尚未应用到草稿，此审核动作前请先返回结构重绘处理。',
      confirmLabel: '返回重绘', cancelLabel: '取消',
    });
    if (go) switchView('draw');
    return;
  }
  if (appliedStructureDirty(rs)) {
    const ok = await performStructureSave(rs, { silent: true });
    if (!ok) return;
    rs = currentRecord();
  }
  let changes = F.diffDraft(rs.draft, rs.baseline);
  if (options.overrides) changes = { ...changes, ...options.overrides };
  if (decision === 'reject' && !String(changes.notes || '').trim()) {
    showToast('排除必须填写原因', { kind: 'warn', duration: 2600 });
    return;
  }
  if (decision === 'draft_edit' && !Object.keys(changes).length) {
    showToast('没有检测到字段修改，无需保存草稿', { duration: 2200 });
    return;
  }
  await performReviewWrite(rs, decision, changes, {});
}

function openRejectDialog(rs) {
  if (!rs || state.writing) return;
  if (!commitActiveEditor(rs)) return;
  const body = h('div');
  body.appendChild(h('p', { class: 'cx-dialog-text', text: '排除后当前记录状态变为“已排除”。原因写入现有 notes 字段，不自动拆分或覆盖人工备注。' }));
  const ta = h('textarea', { class: 'cx-inline-textarea', rows: '4', placeholder: '请填写排除原因（必填）', 'aria-label': '排除原因' });
  ta.value = rs.draft.notes || '';
  const err = h('div', { class: 'cx-inline-error', role: 'alert' });
  body.appendChild(ta); body.appendChild(err);
  const rejectBtn = button('排除记录', 'cx-btn', async () => {
    const reason = ta.value.trim();
    if (!reason) { setText(err, '排除原因不能为空'); ta.focus(); return; }
    rs.draft.notes = ta.value;
    dlg.close('reject');
    await submitDecision('reject', { overrides: { notes: reason } });
  });
  rejectBtn.style.color = 'var(--danger-ink)';
  const cancel = button('取消', 'cx-btn', () => dlg.close());
  const dlg = openDialog({ title: `排除 ${rs.id}`, body, footer: [cancel, rejectBtn], small: true, initialFocus: ta });
}

function openReviewerDialog() {
  const body = h('div');
  body.appendChild(h('p', { class: 'cx-dialog-text', text: '审核员会随下一次提交写入 reviews.reviewer；本机保存供后续使用。' }));
  const input = h('input', { class: 'cx-inline-input', type: 'text', value: state.reviewer, 'aria-label': '审核员', autocomplete: 'off' });
  body.appendChild(input);
  const save = button('保存审核员', 'cx-btn cx-primary', () => {
    const v = input.value.trim();
    if (!v) { input.focus(); return; }
    state.reviewer = v; writeStored(REVIEWER_KEY, v);
    dlg.close();
    renderTopbar();
    showToast(`审核员：${v}`, { duration: 2000 });
  });
  const cancel = button('取消', 'cx-btn', () => dlg.close());
  const dlg = openDialog({ title: '审核员', body, footer: [cancel, save], small: true, initialFocus: input });
}

async function handlePrimaryClick() {
  const rs = currentRecord();
  if (!rs || state.writing || !state.connected) {
    if (!state.connected) showToast('连接已断开，写入已禁用；草稿已保留', { kind: 'warn', duration: 2600 });
    return;
  }
  if (!commitActiveEditor(rs)) return;
  if (state.view === 'draw') {
    await saveDrawAndBack(rs);
    return;
  }
  const pa = primaryActionFor(rs);
  if (pa.kind === 'passed' || pa.kind === 'none') return;
  if (pendingStructureWork(rs)) {
    const go = await openConfirm({
      title: '结构有修改',
      message: '有尚未应用到草稿的画布/文本结构修改。确认通过前请先返回“结构重绘”处理，避免用旧结构通过。',
      confirmLabel: '返回重绘', cancelLabel: '取消',
    });
    if (go) switchView('draw');
    return;
  }
  if (pa.kind === 'save_changes' || pa.kind === 'reconfirm') {
    await saveModifiedRecord(rs, pa.kind);
    return;
  }
  if (pa.kind === 'confirm') {
    const ok = await openConfirm({
      title: '确认通过',
      message: `将以审核员「${state.reviewer}」提交 ${rs.id} 为人工确认，状态变为“已通过”。本次只提交一次，提交期间会锁定切换和重复点击。`,
      confirmLabel: '确认通过', cancelLabel: '取消',
    });
    if (ok) await performReviewWrite(rs, 'confirm', {}, {});
  }
}

async function saveDrawAndBack(rs) {
  if (!rs || state.writing || !state.connected) {
    if (!state.connected) showToast('连接已断开，写入已禁用；草稿与画布已保留', { kind: 'warn', duration: 2600 });
    return;
  }
  if (pendingStructureWork(rs)) {
    const ok = await applyCanvasOrTextToDraft(rs, { quiet: true });
    if (!ok) return;
    rs = currentRecord();
  }
  if (appliedStructureDirty(rs)) {
    const ok = await performStructureSave(rs, {});
    if (!ok) return;
  }
  switchView('data');
}

// ---------- Clipboard / text import / OCSR ----------
function candidateSmiles(candidate) {
  if (!candidate) return '';
  const s = candidate.structure || {};
  return String(s.canonical_smiles || s.reaction_smiles || candidate.canonical_smiles || candidate.smiles || '').trim();
}

function rememberProvider(provider, warnings = [], source = '') {
  state.lastProvider = { provider: provider || null, warnings: Array.isArray(warnings) ? warnings.slice(0, 20) : [], source, at: Date.now() };
  const rs = currentRecord();
  if (rs) { rs.structure.importProvider = provider || null; rs.structure.importWarnings = Array.isArray(warnings) ? warnings.slice(0, 20) : []; }
}

async function considerCandidate(rs, candidate, options = {}) {
  if (!rs || currentRecord() !== rs) return false;
  const smiles = candidateSmiles(candidate);
  if (!smiles) throw new Error('解析结果缺少结构 SMILES，未修改草稿');
  const parsed = F.parseReactionRoles(smiles);
  if (parsed.kind === 'three-part') throw new Error('解析结果是含试剂的三段反应；当前结构契约不支持 agent 段，未压平、未应用。请保留原始文本并使用明确的两段反应。');
  if (parsed.kind === 'invalid' || parsed.kind === 'empty') throw new Error('解析结果不是可识别的结构 SMILES');
  const target = rs.structure.target;
  let role = null;
  let newSmiles = '';
  if (parsed.kind === 'reaction') {
    if (target !== 'whole') {
      throw new Error(`解析结果是整条反应；当前导入目标是「${TARGET_LABELS[target]}」。请将目标切换为「整条」后重试，未自动改写任何一侧。`);
    }
    newSmiles = parsed.raw;
  } else {
    role = options.forcedRole || (target === 'whole' ? null : target);
    if (!role) {
      role = await openChoice({
        title: '单个分子需要明确目标',
        message: '解析结果只有一个分子，无法确定它是反应物还是产物。请选择目标侧；取消不会修改草稿。',
        choices: [
          { value: 'product', label: '作为产物', description: '只替换产物一侧，保留反应物与条件/试剂。' },
          { value: 'reactant', label: '作为反应物', description: '只替换反应物一侧，保留产物与条件/试剂。' },
        ],
      });
      if (!role) return false;
    }
    const applied = F.parseReactionRoles(rs.structure.appliedSmiles || '');
    const curR = applied.kind === 'reaction' ? applied.reactants : [];
    const curP = applied.kind === 'reaction' ? applied.products : [];
    newSmiles = F.reactionFromSide(parsed.components, role, curR, curP);
  }
  if (!newSmiles) throw new Error('未生成可校验的反应结构');

  // Preserve a recoverable snapshot before replacing a locally modified
  // structure. If the canvas has not been applied yet, try to capture its raw
  // current SMILES as part of the snapshot instead of losing it.
  const localMods = rs.structure.canvasDirty || rs.structure.textDirty || appliedStructureDirty(rs);
  let snap = null;
  if (localMods) {
    let rawCanvas = null;
    if (rs.structure.canvasDirty && state.adapterReady && state.adapter && state.adapterRecordId === rs.id) {
      try { rawCanvas = await getCanvasSmilesGuarded(rs); } catch { rawCanvas = null; }
      if (currentRecord() !== rs) return false;
    }
    snap = snapshotStructure(rs, '导入替换前');
    if (rawCanvas) snap.canvasRaw = rawCanvas;
    const scope = role === 'product' ? '只替换产物一侧；反应物、条件与试剂保持不变。'
      : role === 'reactant' ? '只替换反应物一侧；产物、条件与试剂保持不变。'
      : '将替换整条反应（反应物与产物）；条件与试剂保持不变。';
    const proceed = await openConfirm({
      title: `替换${role === 'product' ? '产物' : role === 'reactant' ? '反应物' : '整条反应'}结构？`,
      message: `${scope} 当前有本地修改；替换前会保留可恢复快照。识别/导入只修改草稿，不会自动通过。`,
      confirmLabel: '替换并保留快照', cancelLabel: '取消',
    });
    if (!proceed) {
      const i = rs.structure.snapshots.indexOf(snap);
      if (i >= 0) rs.structure.snapshots.splice(i, 1);
      return false;
    }
  }
  const previous = { target };
  state.extracting = true;
  rs.lastSaveError = null;
  renderTopbar(); renderDrawView(rs);
  try {
    if (options.forcedRole) { rs.structure.target = options.forcedRole; writeStored(TARGET_KEY, options.forcedRole); }
    const validated = await validateStructureDraft(rs, newSmiles);
    if (currentRecord() !== rs) return false;
    applyValidatedStructure(rs, validated, { canvasClean: false });
    if (state.adapterReady && state.adapter) await setCanvasContent(rs, validated.structure.reaction_smiles, 'import');
    rs.structure.canvasDirty = false;
    rs.structure.textDirty = false;
    rs.lastSaveError = null;
    const roleText = role === 'product' ? '产物' : role === 'reactant' ? '反应物' : '整条反应';
    showToast(`已载入${roleText} · 已应用到草稿 · 尚未提交`, {
      duration: snap ? 9000 : 3200,
      actions: snap ? [{ label: '恢复快照', onClick: () => restoreSnapshot(rs, snap) }] : [],
    });
    logDiag('structure.import', { record: rs.id, revision: rs.revision, outcome: 'applied', message: `${options.source || 'candidate'}:${role || 'whole'}` });
    renderAll(); if (state.drawerRefresh) state.drawerRefresh();
    return true;
  } catch (err) {
    if (currentRecord() === rs) {
      rs.structure.target = previous.target;
      rs.lastSaveError = err.message || String(err);
      renderTopbar(); renderDrawView(rs);
      logDiag('structure.import', { record: rs.id, revision: rs.revision, outcome: 'error', message: err.message });
      showToast(`无法载入结构：${err.message || err}`, { kind: 'error', duration: 0 });
    }
    return false;
  } finally {
    state.extracting = false;
    if (currentRecord() === rs) { renderTopbar(); if (state.view === 'draw') renderDrawView(rs); if (state.drawerRefresh) state.drawerRefresh(); }
  }
}

async function runNativeClipboard(rs = currentRecord()) {
  if (!rs || state.writing || state.extracting || !state.connected) return;
  state.extracting = true;
  rs.lastSaveError = null;
  renderTopbar(); renderDrawView(rs);
  let data;
  try {
    data = await api('/api/chemdraw/paste', { method: 'POST', body: {}, timeoutMs: 15000 });
  } catch (err) {
    state.extracting = false;
    if (err instanceof ApiError && err.network) setConnected(false);
    logDiag('chemdraw.clipboard', { record: rs.id, revision: rs.revision, outcome: 'error', message: err.message });
    renderTopbar(); renderDrawView(rs);
    showToast(`读取本机 ChemDraw 剪贴板失败：${err.message || err}`, {
      kind: 'error', duration: 0, actions: [{ label: '手动粘贴', persist: true, onClick: () => openChemdrawTextDialog(rs) }],
    });
    return;
  }
  state.extracting = false;
  const candidate = data && data.candidate;
  rememberProvider(candidate && candidate.provider, candidate && candidate.warnings, 'chemdraw');
  try {
    await considerCandidate(rs, candidate, { source: data.source || 'native-clipboard' });
  } catch (err) {
    showToast(`ChemDraw 解析失败：${err.message || err}`, {
      kind: 'error', duration: 0, actions: [{ label: '手动粘贴', persist: true, onClick: () => openChemdrawTextDialog(rs) }],
    });
    logDiag('chemdraw.clipboard', { record: rs.id, revision: rs.revision, outcome: 'parse_error', message: err.message });
  } finally {
    if (currentRecord() === rs) { renderTopbar(); if (state.view === 'draw') renderDrawView(rs); if (state.drawerRefresh) state.drawerRefresh(); }
  }
}

function openChemdrawTextDialog(rs = currentRecord()) {
  if (!rs || state.writing || !state.connected) return;
  const body = h('div');
  body.appendChild(h('p', { class: 'cx-dialog-text muted', text: '粘贴 ChemDraw CDXML、Molfile（V2000/V3000）或单分子 SMILES；沿用现有本机解析器，失败时不会写入或返回占位结构。' }));
  const ta = h('textarea', { class: 'cx-inline-textarea', rows: '7', spellcheck: 'false', placeholder: '在此粘贴 CDXML / Molfile / SMILES 文本', 'aria-label': '结构文本' });
  const err = h('div', { class: 'cx-inline-error', role: 'alert' });
  body.appendChild(ta); body.appendChild(err);
  const parseBtn = button('解析结构文本', 'cx-btn cx-primary', async () => {
    const text = ta.value.trim();
    if (!text) { setText(err, '请先粘贴结构文本'); ta.focus(); return; }
    parseBtn.disabled = true; setText(err, '正在解析…');
    try {
      const data = await api('/api/chemdraw/paste', { method: 'POST', body: { text }, timeoutMs: 20000 });
      const candidate = data.candidate;
      rememberProvider(candidate && candidate.provider, candidate && candidate.warnings, 'pasted-text');
      dlg.close('done');
      try { await considerCandidate(rs, candidate, { source: 'pasted-text' }); }
      catch (e) { showToast(`ChemDraw 解析失败：${e.message || e}`, { kind: 'error', duration: 0 }); }
    } catch (e) {
      setText(err, `解析失败：${e.message || e}。文本已保留，可修正后重试。`);
      logDiag('chemdraw.text', { record: rs.id, revision: rs.revision, outcome: 'error', message: e.message });
    } finally { parseBtn.disabled = false; }
  });
  const cancel = button('取消', 'cx-btn', () => dlg.close());
  const dlg = openDialog({ title: '手动粘贴结构文本', body, footer: [cancel, parseBtn], initialFocus: ta });
}

function fileToDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = () => reject(new Error('无法读取图像文件'));
    reader.readAsDataURL(file);
  });
}

function openOcsrDialog(rs = currentRecord()) {
  if (!rs || state.writing || !state.connected) return;
  const body = h('div');
  const dropzone = h('div', { class: 'cx-dropzone', tabindex: '0', role: 'button', 'aria-label': '选择、拖入或粘贴结构截图' },
    h('strong', { text: '选择文件、拖入，或聚焦后按 Ctrl+V 粘贴截图' }),
    h('span', { class: 'cx-subtle', text: 'PNG / JPEG / WebP · 识别只修改草稿，不自动通过' }));
  const input = h('input', { type: 'file', accept: 'image/png,image/jpeg,image/webp', hidden: true, 'aria-hidden': 'true' });
  const thumb = h('img', { class: 'cx-ocsr-thumb', alt: '待识别结构截图', hidden: true });
  const progress = h('div', { class: 'cx-progress is-indeterminate', hidden: true, role: 'progressbar', 'aria-label': '识别进行中' },
    h('div', { class: 'cx-progress-bar' }));
  const progressNote = h('div', { class: 'cx-progress-note' });
  const err = h('div', { class: 'cx-inline-error', role: 'alert' });
  const resultHost = h('div', { class: 'cx-drawer-section', hidden: true });
  body.append(dropzone, input, thumb, progress, progressNote, err, resultHost);
  body.appendChild(h('p', { class: 'cx-dialog-text muted', style: 'margin-top:10px', text: '沿用现有 MolScribe / OCSR 链路。当前 provider 主要提供单分子识别；若关键分子、方向或角色不明确，会先展示候选与角色选择，不自动压成整条反应。' }));
  let currentFile = null; let runSeq = 0; let controller = null; let busy = false;
  const retry = button('重试识别', 'cx-btn', () => { if (currentFile && !busy) void start(currentFile); });
  const cancel = button('取消', 'cx-btn', () => dlg.close());
  retry.disabled = true;
  const setBusy = (v) => {
    busy = v; retry.disabled = v || !currentFile; dropzone.style.pointerEvents = v ? 'none' : '';
    setHidden(progress, !v); setText(progressNote, v ? '正在上传并识别结构，请稍候…' : '');
  };
  const chooseFile = (file) => {
    if (!file) return;
    if (!/^image\/(png|jpeg|webp)$/i.test(file.type || '')) { setText(err, '请选择 PNG、JPEG 或 WebP 图片'); return; }
    if (file.size > 5_500_000) { setText(err, '图片过大（上限约 5.5 MB）'); return; }
    currentFile = file; setText(err, ''); resultHost.hidden = true; clear(resultHost);
    void start(file);
  };
  const start = async (file) => {
    if (busy) return;
    const seq = ++runSeq;
    if (controller) controller.abort();
    controller = new AbortController();
    setText(err, ''); setBusy(true); resultHost.hidden = true; clear(resultHost);
    try {
      const dataUrl = await fileToDataUrl(file);
      if (seq !== runSeq) return;
      thumb.src = dataUrl; thumb.hidden = false;
      setText(progressNote, '正在上传并识别结构，请稍候…');
      const data = await api('/api/ocsr/image', {
        method: 'POST', body: { image_base64: dataUrl, filename: file.name || 'screenshot.png' },
        timeoutMs: 90000, signal: controller.signal,
      });
      if (seq !== runSeq) return;
      setBusy(false);
      const result = data.result || data;
      const candidates = Array.isArray(result.candidates) && result.candidates.length ? result.candidates : [result];
      const valid = candidates.filter((c) => candidateSmiles(c));
      rememberProvider(data.provider || result.provider, result.warnings || data.warnings || [], 'ocsr');
      logDiag('ocsr.recognize', { record: rs.id, revision: rs.revision, outcome: 'ok' });
      if (!valid.length) throw new Error('识别完成但没有返回可用结构');
      const target = rs.structure.target;
      if (valid.length === 1 && (target === 'product' || target === 'reactant')) {
        const dlgResult = 'direct';
        dlg.close(dlgResult);
        try { await considerCandidate(rs, valid[0], { source: 'ocsr' }); }
        catch (e) { showToast(`无法载入识别结果：${e.message || e}`, { kind: 'error', duration: 0 }); }
        return;
      }
      // Multi-candidate or ambiguous whole target: preview and ask before load.
      clear(resultHost); resultHost.hidden = false;
      resultHost.appendChild(h('h3', { class: 'cx-drawer-section-title', text: '识别结果预览 · 请选择候选与目标' }));
      resultHost.appendChild(thumb.cloneNode(true));
      const candList = h('div', { class: 'cx-choice-list', role: 'radiogroup', 'aria-label': '识别候选' });
      valid.forEach((c, i) => {
        const b = h('button', { type: 'button', class: 'cx-choice-btn', 'aria-pressed': i === 0 ? 'true' : 'false' },
          h('strong', { class: 'cx-mono', text: candidateSmiles(c) }),
          h('span', { class: 'cx-subtle', text: `${c.provider || data.provider || 'OCSR'}${c.confidence ? ` · confidence ${c.confidence}` : ''}` }));
        b.addEventListener('click', () => {
          qa('.cx-choice-btn', candList).forEach((x) => x.setAttribute('aria-pressed', 'false'));
          b.setAttribute('aria-pressed', 'true'); selectedIdx = i;
        });
        candList.appendChild(b);
      });
      resultHost.appendChild(candList);
      const roleSel = h('select', { class: 'cx-select', 'aria-label': '识别结果的目标侧' });
      for (const [v, l] of [['product', '作为产物（保留反应物）'], ['reactant', '作为反应物（保留产物）']]) roleSel.appendChild(makeOption(v, l));
      roleSel.value = target === 'reactant' ? 'reactant' : 'product';
      resultHost.appendChild(h('label', { class: 'cx-drawer-field' }, h('span', { text: '目标侧（方向不明确时必须选择）' }), roleSel));
      const loadChoice = button('载入所选候选为草稿', 'cx-btn cx-primary', async () => {
        const cand = valid[selectedIdx] || valid[0];
        const role = roleSel.value;
        dlg.close('choice');
        try { await considerCandidate(rs, cand, { source: 'ocsr', forcedRole: role }); }
        catch (e) { showToast(`无法载入识别结果：${e.message || e}`, { kind: 'error', duration: 0 }); }
      });
      resultHost.appendChild(loadChoice);
    } catch (error) {
      if (seq !== runSeq) return;
      setBusy(false);
      if (error && error.aborted) { setText(progressNote, '已取消识别，可重试。'); return; }
      if (error instanceof ApiError && error.network && !error.timedOut) setConnected(false);
      const msg = error instanceof ApiError && error.status === 503
        ? `OCSR 当前不可用：${error.message}。未返回占位结构，可稍后重试或使用手动粘贴 / SMILES 抽屉。`
        : `识别失败：${error.message || error}。可重试或更换图片。`;
      setText(err, msg); setText(progressNote, '');
      logDiag('ocsr.recognize', { record: rs.id, revision: rs.revision, outcome: 'error', message: error.message });
    }
  };
  let selectedIdx = 0;
  dropzone.addEventListener('click', () => { if (!busy) input.click(); });
  dropzone.addEventListener('keydown', (e) => {
    if (e.isComposing) return;
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); if (!busy) input.click(); }
  });
  input.addEventListener('change', () => { const f = input.files && input.files[0]; input.value = ''; chooseFile(f); });
  dropzone.addEventListener('dragover', (e) => { e.preventDefault(); dropzone.classList.add('is-dragover'); });
  dropzone.addEventListener('dragleave', () => dropzone.classList.remove('is-dragover'));
  dropzone.addEventListener('drop', (e) => { e.preventDefault(); dropzone.classList.remove('is-dragover'); const f = e.dataTransfer?.files?.[0]; chooseFile(f); });
  const dlg = openDialog({
    title: `截图识别结构 · ${rs.id}`, body, footer: [cancel, retry], small: false,
    initialFocus: dropzone,
    onClose: () => { runSeq += 1; if (controller) controller.abort(); controller = null; },
  });
  dlg.dialog.addEventListener('paste', (e) => {
    const items = e.clipboardData?.items || [];
    for (const item of items) {
      if (item.kind === 'file' && /^image\//.test(item.type || '')) {
        const f = item.getAsFile(); if (f) { e.preventDefault(); chooseFile(f); break; }
      }
    }
  });
}

// ---------- SMILES / CDXML text drawer ----------
function textFieldsEqual(a, b) {
  return String(a?.reactants ?? '') === String(b?.reactants ?? '')
    && String(a?.products ?? '') === String(b?.products ?? '')
    && String(a?.reaction ?? '') === String(b?.reaction ?? '');
}
function recomputeTextDirty(rs) {
  rs.structure.textDirty = !textFieldsEqual(rs.structure.text, rs.structure.syncedText);
}

function openSmilesDrawer(rs = currentRecord()) {
  if (!rs || state.writing) return;
  if (state.drawerRefresh && state.openDrawerRecord === rs.id) return;
  const body = h('div', { class: 'cx-drawer-body' });
  const statusWrap = h('div', { class: 'cx-drawer-status', 'aria-live': 'polite' });
  const conflictBanner = h('div', { class: 'cx-inline-banner cx-inline-warn', hidden: true,
    text: '画布和文本都有改动；点击方向时先选择，不会让最后一次异步回调覆盖另一边。' });
  const directionRow = h('div', { class: 'cx-drawer-actions' });
  const pullBtn = button('画布 → 文本', 'cx-btn', () => { void doDirection('pull'); });
  const pushBtn = button('文本 → 画布', 'cx-btn cx-primary', () => { void doDirection('push'); });
  directionRow.append(pullBtn, pushBtn);
  const sections = h('div', { class: 'cx-drawer-body' });
  const field = (label, key, placeholder = '') => {
    const wrap = h('label', { class: 'cx-drawer-field' },
      h('span', { text: label }),
      h('textarea', { class: 'cx-inline-textarea', rows: key === 'reaction' ? '3' : '2', spellcheck: 'false', placeholder,
        'data-drawer-text': key, 'aria-label': label }));
    wrap.querySelector('textarea').value = rs.structure.text[key] || '';
    return wrap;
  };
  const reactantsWrap = field('反应物 SMILES（同侧多组分用 . 分隔）', 'reactants', '例如 C=C.O');
  const productsWrap = field('产物 SMILES（同侧多组分用 . 分隔）', 'products', '例如 CC');
  const reactionWrap = field('完整反应 SMILES（reactants>>products）', 'reaction', '例如 C=C>>CC');
  const hint = h('p', { class: 'cx-subtle', text: '完整反应 SMILES 是显式字段；编辑反应物/产物会自动重建完整式，不按点号推断角色。含试剂的三段 A>B>C 会原样保留但不会压成 >>，也不会应用。' });
  sections.append(reactantsWrap, productsWrap, reactionWrap, hint);
  const taR = reactantsWrap.querySelector('textarea');
  const taP = productsWrap.querySelector('textarea');
  const taReaction = reactionWrap.querySelector('textarea');
  let drawerBusy = false;
  const drawerError = h('div', { class: 'cx-inline-error', role: 'alert' });
  const rawSection = h('section', { class: 'cx-drawer-section' });
  rawSection.appendChild(h('h3', { class: 'cx-drawer-section-title', text: '原有文本导入 · CDXML / Molfile / SMILES' }));
  const rawTa = h('textarea', { class: 'cx-inline-textarea', rows: '4', spellcheck: 'false', placeholder: '粘贴 CDXML、V2000/V3000 Molfile 或单分子 SMILES', 'aria-label': 'ChemDraw 原始文本' });
  rawSection.appendChild(rawTa);
  const rawRow = h('div', { class: 'cx-drawer-actions', style: 'margin-top:6px' });
  const rawTarget = h('select', { class: 'cx-select', 'aria-label': '文本导入目标', style: 'max-width:120px' });
  rawTarget.appendChild(makeOption('product', '目标：产物'));
  rawTarget.appendChild(makeOption('reactant', '目标：反应物'));
  rawTarget.appendChild(makeOption('whole', '目标：整条'));
  rawTarget.value = rs.structure.target;
  const rawBtn = button('解析文本', 'cx-btn', () => { void parseRawText(); });
  rawRow.append(rawTarget, rawBtn);
  rawSection.appendChild(rawRow);
  rawSection.appendChild(h('div', { class: 'cx-inline-error', id: 'drawerRawError', role: 'alert' }));
  body.append(statusWrap, conflictBanner, directionRow, drawerError, sections, rawSection);

  const syncFields = () => {
    const t = rs.structure.text;
    if (document.activeElement !== taR) taR.value = t.reactants || '';
    if (document.activeElement !== taP) taP.value = t.products || '';
    if (document.activeElement !== taReaction) taReaction.value = t.reaction || '';
    rawTarget.value = rs.structure.target;
  };
  const refreshDrawer = () => {
    if (currentRecord() !== rs) return;
    clear(statusWrap);
    const addPill = (text, cls = '') => statusWrap.appendChild(h('span', { class: `cx-status-pill ${cls}`, text }));
    addPill(`记录 ${rs.id}`);
    addPill(`画布${rs.structure.canvasDirty ? '有改动' : '未修改'}`, rs.structure.canvasDirty ? 'is-dirty' : 'is-ok');
    addPill(`文本${rs.structure.textDirty ? '有改动' : '已同步'}`, rs.structure.textDirty ? 'is-dirty' : 'is-ok');
    if (appliedStructureDirty(rs)) addPill('草稿已改 · 尚未提交', 'is-dirty');
    else if (!rs.structure.canvasDirty && !rs.structure.textDirty) addPill('未修改', 'is-ok');
    conflictBanner.hidden = !(rs.structure.canvasDirty && rs.structure.textDirty);
    pullBtn.disabled = drawerBusy || !state.connected; pushBtn.disabled = drawerBusy || !state.connected;
  };
  const afterTextEdit = () => {
    const t = rs.structure.text;
    t.reactants = taR.value; t.products = taP.value; t.reaction = taReaction.value;
    recomputeTextDirty(rs);
    renderTopbar();
    if (currentRecord() === rs) renderDrawView(rs);
    refreshDrawer();
  };
  // Editing an explicit side rebuilds the full SMILES from the two explicit
  // role fields (not from dot-splitting a single molecule).
  const rebuildReactionFromSides = () => {
    rs.structure.text.reaction = F.joinReactionRoles(F.splitDot(taR.value), F.splitDot(taP.value));
    taReaction.value = rs.structure.text.reaction;
    recomputeTextDirty(rs);
    renderTopbar(); if (currentRecord() === rs) renderDrawView(rs); refreshDrawer();
  };
  const onSideInput = (e) => {
    const t = rs.structure.text;
    if (e.target === taR) t.reactants = taR.value; else t.products = taP.value;
    if (e.target === taReaction) t.reaction = taReaction.value;
    if (e.target !== taReaction) { rebuildReactionFromSides(); return; }
    recomputeTextDirty(rs); renderTopbar(); if (currentRecord() === rs) renderDrawView(rs); refreshDrawer();
  };
  // Replace the earlier generic handlers with side-aware handlers.
  taR.oninput = onSideInput; taP.oninput = onSideInput; taReaction.oninput = onSideInput;
  async function afterDirection() {
    syncFields(); recomputeTextDirty(rs);
    if (currentRecord() === rs) renderAll();
    refreshDrawer();
  }
  async function doDirection(kind) {
    if (drawerBusy) return;
    if (!state.connected) { setText(drawerError, '连接已断开；画布与文本草稿保留，方向操作暂不可用。'); return; }
    drawerBusy = true; refreshDrawer(); setText(drawerError, '');
    try {
      if (kind === 'pull') await pullCanvasToText(rs);
      else await pushTextToCanvas(rs);
      await afterDirection();
    } catch (err) {
      if (!(err && err.code === 'user_cancelled')) {
        setText(drawerError, `${kind === 'pull' ? '画布 → 文本' : '文本 → 画布'}失败：${err.message || err}`);
        logDiag('drawer.direction', { record: rs.id, revision: rs.revision, outcome: 'error', message: err.message });
      }
    } finally { drawerBusy = false; refreshDrawer(); if (currentRecord() === rs) renderDrawView(rs); }
  }
  async function parseRawText() {
    const text = rawTa.value.trim();
    const rawErr = $('#drawerRawError');
    if (rawErr) setText(rawErr, '');
    if (!text) { if (rawErr) setText(rawErr, '请粘贴 CDXML、Molfile 或 SMILES 文本'); rawTa.focus(); return; }
    rawBtn.disabled = true;
    try {
      const data = await api('/api/chemdraw/paste', { method: 'POST', body: { text }, timeoutMs: 20000 });
      const cand = data.candidate; rememberProvider(cand && cand.provider, cand && cand.warnings, 'drawer-text');
      const oldTarget = rs.structure.target;
      rs.structure.target = rawTarget.value;
      const ok = await considerCandidate(rs, cand, { source: 'drawer-text' });
      if (ok) { writeStored(TARGET_KEY, rs.structure.target); await afterDirection(); }
      else if (!rawTarget.value || oldTarget) {
        // Cancelled role/overwrite dialog: restore prior target selector.
        rs.structure.target = oldTarget; rawTarget.value = oldTarget; renderDrawView(rs);
      }
    } catch (err) {
      if (rawErr) setText(rawErr, `解析失败：${err.message || err}。原始文本已保留。`);
      logDiag('drawer.raw', { record: rs.id, revision: rs.revision, outcome: 'error', message: err.message });
    } finally { rawBtn.disabled = false; }
  }

  const footer = [button('关闭', 'cx-btn', () => dlg.close())];
  const dlg = openDialog({
    title: `SMILES / CDXML · ${rs.id}`, body, drawer: true, footer, initialFocus: taReaction,
    onClose: () => {
      if (state.drawerRefresh === refreshDrawer) state.drawerRefresh = null;
      if (state.openDrawerRecord === rs.id) state.openDrawerRecord = null;
      if (currentRecord() === rs) { renderTopbar(); renderDrawView(rs); }
    },
  });
  state.drawerRefresh = refreshDrawer;
  state.openDrawerRecord = rs.id;
  syncFields(); refreshDrawer();
}

// ---------- Zoom / retry preview / reset canvas ----------
function openZoomDialog(rs = currentRecord()) {
  if (!rs) return;
  const view = schemeView(rs);
  if (!view.src) { showToast('当前没有可放大的结构预览', { kind: 'warn', duration: 2400 }); return; }
  const body = h('div');
  const viewport = h('div', { class: 'cx-zoom-viewport', tabindex: '0', 'aria-label': '可滚动的结构放大视图' });
  const img = h('img', { src: view.src, alt: `结构放大图 · ${rs.id}`, draggable: 'false' });
  viewport.appendChild(img);
  const controls = h('div', { class: 'cx-zoom-controls' });
  const out = h('output', { text: '100%' });
  let zoom = 100; let dragging = false; let startX = 0; let startY = 0; let startScrollL = 0; let startScrollT = 0;
  const applyZoom = (value) => {
    zoom = Math.max(50, Math.min(400, Math.round(value)));
    img.style.width = `${zoom}%`;
    img.style.maxWidth = 'none';
    out.textContent = `${zoom}%`;
    viewport.setAttribute('aria-valuetext', `缩放 ${zoom}%`);
  };
  const minus = button('− 缩小', 'cx-btn cx-btn-small', () => applyZoom(zoom - 25));
  const plus = button('＋ 放大', 'cx-btn cx-btn-small', () => applyZoom(zoom + 25));
  const reset = button('复位', 'cx-btn cx-btn-small', () => { applyZoom(100); viewport.scrollTop = 0; viewport.scrollLeft = 0; });
  controls.append(minus, reset, plus, out);
  body.appendChild(h('p', { class: 'cx-dialog-text muted', text: '拖动画布或用滚动条平移；＋ / − 缩放，0 复位，Esc 关闭。图示为已保存或草稿校验生成的 SVG，不会加载外部资源。' }));
  body.append(viewport, controls);
  const dlg = openDialog({
    title: `放大查看 · ${rs.id}`, body, wide: true, footer: [button('关闭', 'cx-btn', () => dlg.close())],
    initialFocus: viewport,
  });
  applyZoom(100);
  const close = dlg.close;
  const ended = () => { dragging = false; viewport.style.cursor = 'grab'; };
  viewport.style.cursor = 'grab';
  viewport.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    dragging = true; startX = e.clientX; startY = e.clientY; startScrollL = viewport.scrollLeft; startScrollT = viewport.scrollTop;
    viewport.style.cursor = 'grabbing';
    try { viewport.setPointerCapture(e.pointerId); } catch { /* ignore */ }
  });
  viewport.addEventListener('pointermove', (e) => {
    if (!dragging) return;
    viewport.scrollLeft = startScrollL - (e.clientX - startX);
    viewport.scrollTop = startScrollT - (e.clientY - startY);
  });
  viewport.addEventListener('pointerup', ended);
  viewport.addEventListener('pointercancel', ended);
  dlg.dialog.addEventListener('keydown', (e) => {
    if (e.key === '+' || e.key === '=') { e.preventDefault(); applyZoom(zoom + 25); }
    else if (e.key === '-') { e.preventDefault(); applyZoom(zoom - 25); }
    else if (e.key === '0') { e.preventDefault(); reset.click(); }
  });
}

async function retrySchemePreview(rs = currentRecord()) {
  if (!rs) return;
  const view = schemeView(rs);
  if (view.kind !== 'failed') return;
  if (appliedStructureDirty(rs)) {
    if (!rs.structure.preview) {
      try {
        const validated = await validateStructureDraft(rs, rs.structure.appliedSmiles);
        applyValidatedStructure(rs, validated);
        renderAll(); if (state.drawerRefresh) state.drawerRefresh();
      } catch (err) { showToast(`草稿预览生成失败：${err.message || err}`, { kind: 'error', duration: 0 }); }
    }
    return;
  }
  if (rs.previewFailed) { await retryStructurePreview(rs); return; }
  if (rs.image.status === 'failed') {
    rs.image.status = 'loading';
    renderScheme(rs);
  }
}

function truncateText(text, n = 100) { const s = String(text || ''); return s.length > n ? `${s.slice(0, n)}…` : s; }

async function resetCanvasToLastLoaded(rs = currentRecord()) {
  if (!rs || state.writing) return;
  if (!state.adapterReady || !state.adapter || state.adapterRecordId !== rs.id) {
    showToast('结构编辑器尚未就绪，暂时无法还原画布', { kind: 'warn', duration: 2600 }); return;
  }
  const baseline = rs.structure.restoreSmiles || rs.structure.loadedSmiles || rs.structure.serverSmiles || rs.structure.appliedSmiles;
  if (!baseline) { showToast('当前记录没有可还原的已载入或已保存结构', { kind: 'warn', duration: 2600 }); return; }
  if (!rs.structure.canvasDirty && !appliedStructureDirty(rs) && String(rs.structure.loadedSmiles || '') === String(baseline)) {
    showToast('画布已是最近载入/保存的结构', { duration: 2200 }); return;
  }
  let snap = null;
  if (rs.structure.canvasDirty || appliedStructureDirty(rs) || String(rs.structure.loadedSmiles || '') !== String(baseline)) {
    let raw = null;
    if (rs.structure.canvasDirty) { try { raw = await getCanvasSmilesGuarded(rs); } catch { raw = null; } }
    snap = snapshotStructure(rs, '还原画布前');
    if (raw) snap.canvasRaw = raw;
    const ok = await openConfirm({
      title: '还原画布到最近载入 / 保存的结构？',
      message: `基准：最近载入或已保存的结构（${truncateText(baseline, 110)}）。仅还原当前画布；未应用的当前画布修改会先保存为可恢复快照，不会提交或通过。`,
      confirmLabel: '还原画布', cancelLabel: '取消',
    });
    if (!ok) { const i = rs.structure.snapshots.indexOf(snap); if (i >= 0) rs.structure.snapshots.splice(i, 1); return; }
  }
  try {
    const gen = state.adapter.newRecord();
    await state.adapter.setSmiles(baseline, { generation: gen, reason: 'reset' });
    if (gen !== state.adapter.generation || currentRecord() !== rs) return;
    rs.structure.loadedSmiles = baseline;
    rs.structure.restoreSmiles = baseline;
    // If the applied draft came from extracting a modified canvas (not from a
    // file/save), restoring the canvas to the last saved baseline must restore
    // that same draft baseline too; otherwise the view would claim clean while
    // the canvas and applied draft disagree. The pre-reset draft is retained
    // in `snap` and offered as a recoverable snapshot in the toast.
    if (appliedStructureDirty(rs) && baseline === rs.structure.serverSmiles) {
      rs.structure.appliedSmiles = baseline;
      rs.structure.appliedStructure = F.deepClone((rs.detail.payload && rs.detail.payload.structure) || {});
      rs.structure.preview = null;
      rs.structure.previewState = 'none';
      rs.structure.previewFailed = false;
      const restoredText = defaultTextForStructure(rs.structure.appliedStructure, baseline);
      rs.structure.text = { ...restoredText };
      rs.structure.syncedText = { ...restoredText };
      rs.structure.textDirty = false;
    }
    rs.structure.canvasDirty = false;
    rs.lastSaveError = null;
    renderAll(); if (state.drawerRefresh) state.drawerRefresh();
    showToast('已还原画布 · 基准为最近载入/保存的结构', {
      duration: snap ? 8000 : 2600,
      actions: snap ? [{ label: '恢复快照', onClick: () => restoreSnapshot(rs, snap) }] : [],
    });
    logDiag('structure.reset', { record: rs.id, revision: rs.revision, outcome: 'ok' });
  } catch (err) {
    showToast(`还原画布失败：${err.message || err}。当前草稿未清除。`, { kind: 'error', duration: 0 });
  }
}

// Re-apply snapshot semantics for optional raw canvas capture and dirty flags.
async function restoreSnapshotFull(rs, snap) {
  if (!rs || !snap) return;
  rs.structure.appliedSmiles = snap.appliedSmiles;
  rs.structure.appliedStructure = F.deepClone(snap.appliedStructure);
  rs.structure.text = { ...snap.text };
  rs.structure.syncedText = { ...snap.syncedText };
  rs.structure.preview = snap.preview;
  rs.structure.previewState = snap.previewState;
  rs.structure.previewFailed = snap.previewFailed;
  rs.structure.restoreSmiles = snap.restoreSmiles;
  rs.structure.target = snap.target;
  rs.structure.textDirty = Boolean(snap.textDirty);
  rs.lastSaveError = null;
  let warn = '';
  if (state.adapterReady && state.adapter && state.adapterRecordId === rs.id) {
    const gen = state.adapter.newRecord();
    const content = snap.canvasRaw || snap.appliedSmiles || snap.text.reaction || '';
    try {
      await state.adapter.setSmiles(content, { generation: gen, reason: 'snapshot' });
      if (gen === state.adapter.generation && currentRecord() === rs) {
        if (snap.canvasRaw) {
          rs.structure.loadedSmiles = snap.loadedSmiles;
          rs.structure.canvasDirty = true;
        } else {
          rs.structure.loadedSmiles = snap.loadedSmiles || content;
          rs.structure.canvasDirty = false;
          if (snap.canvasDirty) warn = '；原未应用画布未能捕获原始 SMILES，已恢复当时的草稿结构';
        }
      }
    } catch (err) { warn = `；画布载入失败：${err.message || err}`; }
  } else {
    rs.structure.canvasDirty = false;
  }
  renderAll(); if (state.drawerRefresh) state.drawerRefresh();
  showToast(`已恢复结构快照${warn}`, { duration: warn ? 5200 : 2400 });
}

async function copyToClipboard(text) {
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) { await navigator.clipboard.writeText(text); return true; }
  } catch { /* permission can be denied; fall back */ }
  try {
    const ta = document.createElement('textarea');
    ta.value = text; ta.style.position = 'fixed'; ta.style.left = '-9999px'; ta.style.top = '0';
    document.body.appendChild(ta); ta.focus(); ta.select();
    const ok = document.execCommand('copy');
    ta.remove();
    return ok;
  } catch { return false; }
}

function diagnosticsSnapshot(rs = currentRecord()) {
  const health = state.connected ? 'connected' : 'disconnected';
  return {
    at: new Date().toISOString(),
    record: rs ? {
      reaction_id: rs.id, revision: rs.revision, review_status: rs.status,
      structure_status: rs.structure.appliedStructure?.structure_status || null,
      structure_hash: rs.structure.appliedStructure?.structure_hash || null,
      flags: Array.isArray(rs.detail.payload?.flags) ? rs.detail.payload.flags : [],
      last_reviewer: rs.last_review?.reviewer || null,
      last_source: rs.last_review?.source || null,
      local_dirty: anyUnsaved(rs),
      last_save_error: rs.lastSaveError || null,
    } : null,
    connection: { state: health, endpoint: '/health' },
    last_provider: state.lastProvider,
    error_banner: state.errorBanner ? { record: state.errorBanner.recordId, text: state.errorBanner.text } : null,
    log: state.diagLog.slice(-40),
    privacy: 'no clipboard transcript, cookies, keys, or unrelated host content',
  };
}

function openDiagnosticsDialog() {
  const rs = currentRecord();
  const snap = diagnosticsSnapshot(rs);
  const body = h('div');
  const dl = h('dl', { class: 'cx-diag-meta' });
  const row = (k, v) => { dl.appendChild(h('dt', { text: k })); dl.appendChild(h('dd', { text: v === null || v === undefined || v === '' ? '—' : String(v) })); };
  row('当前记录', rs ? `${rs.id} · ${F.statusLabel(rs.status)}` : '—');
  row('版本 / 状态', rs ? `revision ${rs.revision} · ${rs.status}` : '—');
  row('连接', state.connected ? '已连接' : '已断开（写入禁用）');
  row('结构状态', rs ? (rs.structure.appliedStructure?.structure_status || '—') : '—');
  row('当前 provider', state.lastProvider ? state.lastProvider.provider : '本次会话尚未调用');
  row('provider 警告', state.lastProvider?.warnings?.length ? state.lastProvider.warnings.join('；') : '—');
  row('当前错误', rs?.lastSaveError || state.errorBanner?.text || '—');
  row('原始 flags', rs ? JSON.stringify(rs.detail.payload?.flags || []) : '—');
  row('structure_hash', rs?.structure?.appliedStructure?.structure_hash || '—');
  row('允许查看的标识', rs ? `reaction_id=${rs.id} · reviewer=${state.reviewer}` : '—');
  body.appendChild(dl);
  body.appendChild(h('h3', { class: 'cx-adv-title', text: '最近操作（内存中最多 40 条，无遥测）' }));
  const log = h('ul', { class: 'cx-diag-log' });
  if (!state.diagLog.length) log.appendChild(h('li', { class: 'cx-subtle', text: '尚无操作日志' }));
  for (const e of state.diagLog.slice(-40).reverse()) {
    log.appendChild(h('li', { text: `${e.at} · ${e.action} · ${e.record || '—'} · rev ${e.revision ?? '—'} · ${e.outcome}${e.message ? ` · ${e.message}` : ''}` }));
  }
  body.appendChild(log);
  body.appendChild(h('p', { class: 'cx-dialog-text muted', style: 'margin-top:10px', text: '诊断不含完整剪贴板、Cookie、密钥或无关敏感内容；不新增遥测或外部服务。原始错误若已含敏感内容，请人工核对后再分享。' }));
  const copy = button('复制诊断（安全标识）', 'cx-btn', async () => {
    const ok = await copyToClipboard(JSON.stringify(snap, null, 2));
    showToast(ok ? '诊断信息已复制' : '复制失败', { kind: ok ? 'ok' : 'warn', duration: 2200 });
  });
  const close = button('关闭', 'cx-btn cx-primary', () => dlg.close());
  const dlg = openDialog({ title: '诊断与标识', body, footer: [copy, close], wide: true });
}

// Wire the full snapshot restore implementation (kept as a separate function
// so the earlier lightweight callers remain readable).
restoreSnapshot = restoreSnapshotFull;

// ---------- Static event wiring ----------
function bindStaticEvents() {
  $('#prevBtn').addEventListener('click', () => {
    const rs = currentRecord(); if (!rs) return;
    const qd = F.queueDisplay(state.list.items, rs.id, state.list.total);
    if (!qd.prevDisabled) void requestOpenRecord(state.list.items[qd.index - 1].reaction_id);
  });
  $('#nextBtn').addEventListener('click', () => {
    const rs = currentRecord(); if (!rs) return;
    const qd = F.queueDisplay(state.list.items, rs.id, state.list.total);
    if (!qd.nextDisabled) void requestOpenRecord(state.list.items[qd.index + 1].reaction_id);
  });
  $('#queueTrigger').addEventListener('click', () => {
    if (state.writing) return;
    if (state.queueOpen) closeQueue(); else openQueue();
  });
  $('#tabData').addEventListener('click', () => switchView('data'));
  $('#tabDraw').addEventListener('click', () => switchView('draw'));
  $('.cx-tabs').addEventListener('keydown', (e) => {
    if (e.isComposing) return;
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) return;
    if (!e.target.closest('.cx-tab')) return;
    e.preventDefault();
    let target = state.view === 'data' ? 'draw' : 'data';
    if (e.key === 'Home') target = 'data';
    if (e.key === 'End') target = 'draw';
    if (target !== state.view) switchView(target, { focusTab: true });
    else $(target === 'data' ? '#tabData' : '#tabDraw').focus();
  });
  $('#btnConfirm').addEventListener('click', () => { void handlePrimaryClick(); });
  $('#moreBtn').addEventListener('click', () => {
    if (state.writing) return;
    if (state.menus.more) closeMenus({ returnFocus: true }); else openMoreMenu();
  });
  $('#reconnectBtn').addEventListener('click', () => { void reconnect(); });
  $('#offlineDiagBtn').addEventListener('click', openDiagnosticsDialog);
  $('#redrawBtn').addEventListener('click', () => switchView('draw'));
  $('#returnRedrawBtn').addEventListener('click', () => switchView('draw'));
  $('#zoomBtn').addEventListener('click', () => openZoomDialog(currentRecord()));
  $('#schemePlaceholder').addEventListener('click', () => { void retrySchemePreview(currentRecord()); });
  $('#schemePlaceholder').addEventListener('keydown', (e) => {
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); void retrySchemePreview(currentRecord()); }
  });

  // Data panel delegated editing triggers.
  $('#panelData').addEventListener('click', (e) => {
    const trigger = e.target.closest('[data-edit]');
    if (!trigger) return;
    const rs = currentRecord(); if (!rs || state.writing) return;
    const key = trigger.dataset.edit;
    if (rs.editing && rs.editing.key === key) {
      const input = key === 'yield' ? q('[data-yield-temp]', $('#yieldEditArea')) : q(`[data-inline-input="${key}"]`, document);
      if (input) input.focus();
      return;
    }
    startEditing(rs, key);
  });
  $('#yieldTypeSelect').addEventListener('change', (e) => { const rs = currentRecord(); if (rs) void changeYieldMode(rs, 'yield_type', e.target.value); });
  $('#yieldScopeSelect').addEventListener('change', (e) => { const rs = currentRecord(); if (rs) void changeYieldMode(rs, 'yield_scope', e.target.value); });
  $('#advancedFields').addEventListener('toggle', () => { const rs = currentRecord(); if (rs) rs.advancedOpen = $('#advancedFields').open; });

  // Notes editor: Enter is a newline; Esc restores the value before this edit.
  $('#notesToggle').addEventListener('click', () => {
    const rs = currentRecord(); if (!rs || state.writing) return;
    if (rs.editing && !commitEditing(rs, { blur: false, restoreFocus: false })) return;
    rs.notesExpanded = !rs.notesExpanded;
    if (rs.notesExpanded) rs.notesBefore = rs.draft.notes;
    renderDataView(rs);
    if (rs.notesExpanded) requestAnimationFrame(() => { const ta = $('#notesEditor'); ta.focus(); });
  });
  $('#notesEditor').addEventListener('focus', () => { const rs = currentRecord(); if (rs && !rs.editing) rs.notesBefore = rs.draft.notes; });
  $('#notesEditor').addEventListener('input', (e) => {
    const rs = currentRecord(); if (!rs || state.writing) return;
    rs.draft.notes = e.target.value;
    rs.lastSaveError = null;
    setText($('#notesCount'), `${e.target.value.length} 字`);
    renderTopbar();
  });
  $('#notesEditor').addEventListener('keydown', (e) => {
    if (e.isComposing) return;
    if (e.key === 'Escape') {
      e.preventDefault(); e.stopPropagation();
      const rs = currentRecord(); if (!rs) return;
      rs.draft.notes = rs.notesBefore === null || rs.notesBefore === undefined ? '' : rs.notesBefore;
      e.target.value = rs.draft.notes;
      setText($('#notesCount'), `${rs.draft.notes.length} 字`);
      renderTopbar();
    }
  });

  // Draw view controls.
  $('#btnChemDrawNative').addEventListener('click', () => { void runNativeClipboard(currentRecord()); });
  $('#targetMenuBtn').addEventListener('click', () => {
    if (state.writing) return;
    if (state.menus.target) closeMenus({ returnFocus: true }); else openTargetMenu();
  });
  $('#applyDraftBtn').addEventListener('click', () => { const rs = currentRecord(); if (rs) void applyCanvasOrTextToDraft(rs); });
  $('#ocsrBtn').addEventListener('click', () => openOcsrDialog(currentRecord()));
  $('#smilesDrawerBtn').addEventListener('click', () => openSmilesDrawer(currentRecord()));
  $('#importMoreBtn').addEventListener('click', () => {
    if (state.writing) return;
    if (state.menus.importMore) closeMenus({ returnFocus: true }); else openImportMoreMenu();
  });
  $('#resetCanvasBtn').addEventListener('click', () => { void resetCanvasToLastLoaded(currentRecord()); });
  $('#diagBtnDraw').addEventListener('click', openDiagnosticsDialog);

  // Queue popover interactions.
  $('#queueSearch').addEventListener('input', (e) => {
    state.filters.q = e.target.value.trim();
    if (state.queueSearchTimer) clearTimeout(state.queueSearchTimer);
    state.queueSearchTimer = setTimeout(() => {
      state.queueSearchTimer = null;
      refreshList({ quiet: true }).catch((err) => handleListError(err, { quiet: true }));
    }, 220);
  });
  $('#queueStatus').addEventListener('change', (e) => {
    state.filters.status = e.target.value;
    refreshList({ quiet: true }).catch((err) => handleListError(err, { quiet: true }));
  });
  $('#queueClear').addEventListener('click', () => { clearQueueFilters(); $('#queueSearch').focus(); });
  $('#queueEmptyClear').addEventListener('click', () => { clearQueueFilters(); $('#queueSearch').focus(); });
  $('#queuePopover').addEventListener('keydown', (e) => {
    if (e.isComposing) return;
    if (e.target.closest('select')) return;
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeQueue(); return; }
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End', 'Enter'].includes(e.key)) return;
    const items = state.list.items || [];
    if (!items.length) return;
    if (e.key === 'Enter') {
      e.preventDefault();
      const id = items[state.queueActiveIndex]?.reaction_id;
      if (id) void requestOpenRecord(id, { fromQueue: true });
      return;
    }
    e.preventDefault();
    let idx = state.queueActiveIndex;
    if (e.key === 'ArrowDown') idx = Math.min(items.length - 1, idx + 1);
    else if (e.key === 'ArrowUp') idx = Math.max(0, idx - 1);
    else if (e.key === 'Home') idx = 0;
    else idx = items.length - 1;
    setQueueActive(idx);
  });

  // Click-outside closes non-modal popovers without moving focus.
  document.addEventListener('pointerdown', (e) => {
    const t = e.target;
    if (state.queueOpen && !$('#queuePopover').contains(t) && !$('#queueTrigger').contains(t)) closeQueue({ returnFocus: false });
    let anyMenu = false;
    for (const [name, popId, btnId] of [['more', 'moreMenu', 'moreBtn'], ['target', 'targetMenu', 'targetMenuBtn'], ['importMore', 'importMoreMenu', 'importMoreBtn']]) {
      if (!state.menus[name]) continue;
      if (!$(`#${popId}`).contains(t) && !$(`#${btnId}`).contains(t)) { state.menus[name] = false; anyMenu = true; $(`#${popId}`).hidden = true; $(`#${btnId}`).setAttribute('aria-expanded', 'false'); }
    }
    if (anyMenu) { /* focus stays where the user clicked */ }
  }, true);

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !q('dialog[open]')) {
      if (state.queueOpen) { e.preventDefault(); closeQueue(); return; }
      if (Object.values(state.menus).some(Boolean)) { e.preventDefault(); closeMenus({ returnFocus: true }); return; }
    }
    // 1 / 2 shortcuts are intentionally restricted to workbench navigation
    // focus. Inputs, selects, textareas, contenteditable, Ketcher iframe and
    // host shortcuts are never intercepted.
    if (e.key !== '1' && e.key !== '2') return;
    if (e.isComposing || e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return;
    if (q('dialog[open]') || state.queueOpen || Object.values(state.menus).some(Boolean)) return;
    if (!state.connected || state.writing || !currentRecord()) return;
    const active = document.activeElement;
    if (!active) return;
    const isField = active.tagName === 'INPUT' || active.tagName === 'TEXTAREA' || active.tagName === 'SELECT' || active.isContentEditable;
    if (isField) return;
    if (active.closest('.cx-editor-host')) return;
    const allowed = active === document.body || active === appRoot() || active === $('#panelData') || active === $('#panelDraw')
      || Boolean(active.closest('.cx-topbar'));
    if (!allowed) return;
    e.preventDefault();
    switchView(e.key === '1' ? 'data' : 'draw');
  });

  window.addEventListener('resize', () => {
    if (state.queueOpen) positionQueuePopover();
    if (Object.values(state.menus).some(Boolean)) closeMenus();
    if (state.view === 'draw') scheduleKetcherResize();
  });
  window.addEventListener('beforeunload', (e) => {
    if (hasAnyUnsaved()) { e.preventDefault(); e.returnValue = ''; return ''; }
    return undefined;
  });

  // Optional same-origin host bridge. Obsidian's app:// parent is cross-origin,
  // so it cannot use this; no unverified sync claim is made.
  window.addEventListener('message', (event) => {
    if (event.origin !== location.origin || event.source !== window.parent) return;
    const d = event.data;
    if (!d || typeof d !== 'object' || d.channel !== 'chemex-review-host') return;
    if (d.type === 'host-theme' && (d.theme === 'light' || d.theme === 'dark')) { state.hostTheme = d.theme; applyTheme(); return; }
    if (d.type === 'host-context') {
      const left = typeof d.leftRecordId === 'string' && /^RXN-\d{6}$/.test(d.leftRecordId) ? d.leftRecordId : null;
      state.hostContext = { verified: true, leftRecordId: left };
      const rs = currentRecord();
      if (rs && left && left !== rs.id) {
        showToast(`左侧仍为 ${left} · 当前右侧为 ${rs.id} · 未同步`, {
          kind: 'warn', duration: 0, actions: [{ label: '打开当前证据', persist: true, onClick: () => openEvidenceDrawer(rs) }],
        });
      }
    }
  });
  if (window.matchMedia) {
    const mq = window.matchMedia('(prefers-color-scheme: dark)');
    const listener = () => { if (state.themeSetting === 'auto') applyTheme(); };
    if (mq.addEventListener) mq.addEventListener('change', listener); else if (mq.addListener) mq.addListener(listener);
  }
}

function setupObservers() {
  const host = $('#editorHost');
  if (window.ResizeObserver) {
    state.resizeObserver = new ResizeObserver(() => {
      if (state.view !== 'draw' || !currentRecord()) return;
      const r = host.getBoundingClientRect();
      if (r.width <= 0 || r.height <= 0) return;
      kickKetcher();
    });
    state.resizeObserver.observe(host);
  }
}

async function bootstrap() {
  if (state.initialized) return;
  state.initialized = true;
  bindStaticEvents();
  setupObservers();
  applyTheme();
  setConnected(true);
  renderTopbar();
  showStateOverlay({ title: '正在连接工作台…', detail: '正在确认本机 ChemEx 审核服务。', spinner: true });
  state.booting = true;
  try {
    await probeHealth(2500);
  } catch (err) {
    state.booting = false;
    setConnected(false);
    showFatalConnection(err && err.message ? `未收到健康响应（${err.message}）。` : '');
    return;
  }
  state.connected = true;
  try {
    await refreshList();
  } catch (err) {
    state.booting = false;
    if (err instanceof ApiError && err.network) setConnected(false);
    showFatalConnection(err && err.message ? `读取队列失败（${err.message}）。` : '');
    return;
  }
  state.booting = false;
  setConnected(true);
  const wanted = new URLSearchParams(location.search).get('rxn');
  const initial = wanted || state.list.items[0]?.reaction_id || '';
  if (initial) await loadRecord(initial, { replace: true });
  else showFilteredEmpty();
}

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => { void bootstrap(); });
else void bootstrap();

// Test hooks: pure helpers and a tiny read-only snapshot. No test API mutates
// review data; acceptance tests drive the real DOM for mutations.
window.__chemuChemex = { fields: F, getState: () => ({
  currentId: state.currentId, view: state.view, connected: state.connected, writing: state.writing,
  filters: { ...state.filters }, list: { count: state.list.count, total: state.list.total },
  dirty: Boolean(currentRecord() && anyUnsaved(currentRecord())),
  fieldDirty: Boolean(currentRecord() && fieldDirty(currentRecord())),
  appliedStructureDirty: Boolean(currentRecord() && appliedStructureDirty(currentRecord())),
  pendingStructureWork: Boolean(currentRecord() && pendingStructureWork(currentRecord())),
  theme: state.theme, reviewer: state.reviewer,
  primary: primaryActionFor(currentRecord()).label,
  recordCount: state.records.size,
  adapterReady: state.adapterReady, ketcherInitStarted: state.ketcherInitStarted,
  adapterRecordId: state.adapterRecordId,
  diagCount: state.diagLog.length,
  snapshots: currentRecord() ? currentRecord().structure.snapshots.length : 0,
}), getCurrent: () => {
  const rs = currentRecord(); if (!rs) return null;
  return { id: rs.id, revision: rs.revision, status: rs.status, draft: { ...rs.draft }, structure: {
    appliedSmiles: rs.structure.appliedSmiles, serverSmiles: rs.structure.serverSmiles,
    loadedSmiles: rs.structure.loadedSmiles, canvasDirty: rs.structure.canvasDirty,
    textDirty: rs.structure.textDirty, target: rs.structure.target,
    previewState: rs.structure.previewState, snapshots: rs.structure.snapshots.length,
  } };
} };
