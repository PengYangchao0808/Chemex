// ChemEx dual-pane review workbench front-end.
// Single state source: state.currentId -> /api/reaction -> both PDF pane and review panel.
import { api } from './api.js';
import { KetcherAdapter } from './editor.js';
import {
  OUTCOMES, YIELD_TYPE_OPTIONS, YIELD_SCOPE_OPTIONS,
  standardizeYield, formatNumber, draftFromPayload,
} from './fields.js';
import { PdfReviewPane } from './pdf_viewer.js';

const byId = (id) => document.getElementById(id);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
const qs = (selector, root = document) => root.querySelector(selector);

const FORM_KEYS = ['yield_raw', 'yield_value', 'yield_type', 'yield_scope', 'outcome', 'ee', 'dr', 'solvent', 'temperature_c', 'time_h', 'scale_mmol', 'reaction_role', 'notes', 'reagents'];
const SCALAR_FIELDS = ['temperature_c', 'time_h', 'scale_mmol'];
const CLICK_EDIT_FIELDS = new Set(['yield_raw', 'yield_value', 'ee', 'dr', 'temperature_c', 'time_h', 'scale_mmol']);
const FIELD_INPUT_ID = {
  yield_raw: 'yieldRawInput', yield_value: 'yieldValueInput', yield_type: 'yieldTypeSelect', yield_scope: 'yieldScopeSelect',
  outcome: 'outcomeSelect', ee: 'eeInput', dr: 'drInput', solvent: 'condInlineInput', temperature_c: 'temperatureInput',
  time_h: 'timeInput', scale_mmol: 'scaleInput', reaction_role: 'roleInput', notes: 'notesInput',
};
const REVIEW_MODE = (() => {
  try {
    const sp = new URLSearchParams(location.search);
    return sp.get('review') !== '0' || sp.get('view') === 'review';
  } catch { return false; }
})();
const VALID_STATUS_FILTERS = new Set(['all', 'pending', 'flagged', 'missing', 'confirmed', 'candidate', 'needs_review', 'verified', 'rejected']);
const CANDIDATE_STATUS_LABELS = { candidate: '候选待审', needs_review: '需复核', verified: '已确认通过', rejected: '已作废' };
function workbenchListPath() { return REVIEW_MODE ? '/api/review/workbench?status=all' : '/api/workbench'; }
function reactionDetailPath(id) {
  const encoded = encodeURIComponent(id);
  return (REVIEW_MODE ? '/api/review/reaction?rxn=' : '/api/reaction?rxn=') + encoded;
}
const ZOOM_MIN = 0.75;
const ZOOM_MAX = 2.0;
// ?embed=panel renders ChemEx as a pure reaction panel inside the host workbench.
// The html class is added by an inline head script before first paint.
const EMBED_PANEL = (() => {
  try {
    if (typeof document !== 'undefined' && document.documentElement.classList.contains('cx-embed-panel')) return true;
    return typeof location !== 'undefined' && new URLSearchParams(location.search).get('embed') === 'panel';
  } catch { return false; }
})();
const EMBED_DEFAULT_PAPER = 'W4401793206';

// Human-readable vocabulary. Machine tokens stay in the API / raw JSON dialog.
const ROLE_OPTIONS = [
  { value: '', label: '—' },
  { value: 'key_step', label: '关键步骤 · Key step' },
  { value: 'scope', label: '底物拓展 · Scope' },
  { value: 'scope_candidate', label: '候选底物 · Scope candidate' },
  { value: 'candidate', label: '候选底物 · Candidate' },
  { value: 'core_step', label: '核心步骤 · Core step' },
  { value: 'optimisation', label: '条件优化 · Optimisation' },
  { value: 'optimization', label: '条件优化 · Optimization' },
];
const ROLE_LABELS = {
  key_step: '关键步骤', scope: '底物拓展', scope_candidate: '候选底物', candidate: '候选底物', core_step: '核心步骤',
  optimisation: '条件优化', optimization: '条件优化',
};
const STATE_SHORT_LABELS = {
  machine_draft: '待审', machine_edit: '待审', human_draft: '草稿', human_confirmed: '已确认',
  needs_fix: '需修', rejected: '已排除', needs_review: '待核',
};
const STATE_VISIBLE_LABELS = {
  machine_draft: '待审 · 机器初稿', machine_edit: '待审 · 机器补全', human_draft: '草稿', human_confirmed: '已确认',
  needs_fix: '需修', rejected: '已排除', needs_review: '待复核',
};
const STRUCTURE_STATUS_TEXT = {
  valid: '结构完整', needs_review: '结构待复核', partial: '部分结构', invalid: '结构无效', unresolved: '结构待补充',
};

function roleText(value) { const v = String(value || '').trim(); return ROLE_LABELS[v] || v; }
function structureStatusText(status) { return STRUCTURE_STATUS_TEXT[status] || '结构待补充'; }

const state = {
  theme: 'light',
  list: [], papers: [], filtered: [], paperFilter: '', statusFilter: 'all',
  currentId: null, detail: null, revision: null, currentList: null,
  form: null, baselineForm: null, baseline: null, touched: new Set(),
  evalResult: { changes: {}, errors: {}, values: {} },
  flags: [], anchors: { yield: false, conditions: false, selectivity: false, role: false },
  structure: null, evidenceActiveId: null, schemeZoom: 1, currentSchemeSvg: null, lightboxZoom: 1,
  dirty: false, loading: false, writing: false, loadSeq: 0, loadError: null,
  modalCandidate: null, smilesSeq: 0, smilesTimer: null,
  ketcher: null, ketcherLoadedKey: null, ketcherReady: false,
  leavePromise: null, leaveResolve: null,
  fieldEditSnapshot: null, conditionEdit: null, tracePinned: false,
  initialized: false, ready: false,
  embed: EMBED_PANEL, embedPaperId: null, embedPaperTitle: '', pendingEmbedPaper: null, lastJumpPdf: null,
  review: null, reviewLiveCheck: null, reviewLiveSeq: 0, reviewRightTab: 'evidence',
};
let pane = null;
let traceOpenTimer = null;
let traceCloseTimer = null;

// ------------------------------------------------------------------ utils
function shortPaper(paperId) {
  const text = String(paperId || '').trim();
  const m = /^([A-Za-z]+\d{1,3})/.exec(text);
  return m ? m[1] : text.slice(0, 4);
}

function showToast(message, kind = 'ok', duration = 3600) {
  const region = byId('toastRegion');
  if (!region) return;
  const toast = document.createElement('div');
  toast.className = 'cx-toast' + (kind === 'error' ? ' is-error' : kind === 'warn' ? ' is-warn' : '');
  toast.setAttribute('role', kind === 'error' ? 'alert' : 'status');
  const text = document.createElement('span');
  text.textContent = String(message);
  const close = document.createElement('button');
  close.type = 'button'; close.className = 'cx-toast-close'; close.setAttribute('aria-label', '关闭通知'); close.textContent = '×';
  close.addEventListener('click', () => toast.remove());
  toast.append(text, close);
  region.appendChild(toast);
  if (duration > 0) setTimeout(() => toast.remove(), duration);
}

async function writeClipboard(text) {
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) { await navigator.clipboard.writeText(text); return true; }
  } catch { /* fall through */ }
  const ta = document.createElement('textarea');
  ta.value = text; ta.setAttribute('readonly', ''); ta.style.position = 'fixed'; ta.style.left = '-9999px'; ta.style.opacity = '0';
  document.body.appendChild(ta); ta.select();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch { ok = false; }
  ta.remove();
  return ok;
}

function openDialog(id) { const d = byId(id); if (d && !d.open) d.showModal(); }
function closeDialog(id) { const d = byId(id); if (d && d.open) d.close(); }

function applyTheme(theme, { persist = true } = {}) {
  state.theme = theme === 'dark' ? 'dark' : 'light';
  document.documentElement.setAttribute('data-theme', state.theme);
  byId('cxApp').setAttribute('data-theme', state.theme);
  byId('themeIcon').textContent = state.theme === 'dark' ? '☀' : '☾';
  byId('themeBtn').title = state.theme === 'dark' ? '切换亮色主题' : '切换暗色主题';
  byId('themeBtn').setAttribute('aria-label', state.theme === 'dark' ? '切换亮色主题' : '切换暗色主题');
  if (persist) { try { localStorage.setItem('chemex.theme', state.theme); } catch { /* ignore */ } }
}

function initTheme() {
  let theme = 'light';
  try { const saved = localStorage.getItem('chemex.theme'); if (saved === 'dark' || saved === 'light') theme = saved; } catch { /* ignore */ }
  applyTheme(theme, { persist: !EMBED_PANEL });
}

// ------------------------------------------------------- flag metadata
const FLAG_HINTS = {
  BOND_MAPPING_NOT_AVAILABLE: '缺少反应键映射；成键/断键与结构连通性尚未自动核对。',
  ENTRY_TEMP_TIME_NOT_RESOLVED: '该条温度 / 时间未从原文解析到条目级，需对照原文。',
  PRODUCT_NAME_TO_SMILES_OPSIN: '产物名称由 OPSIN 转成 SMILES；请核对结构与立体化学。',
  STRUCTURE_PRODUCT_ONLY_REACTANTS_UNRESOLVED: '仅有产物，反应物未解析，结构不完整。',
  STRUCTURE_INCOMPLETE: '结构信息不完整。',
  STRUCTURE_NEEDS_REVIEW: '结构需人工复核。',
  STRUCTURE_UNRESOLVED_NO_SMILES: '缺少可用的 Reaction SMILES。',
  STRUCTURE_INVALID: 'RDKit 无法解析当前结构。',
  RING_ASSIGNMENT_AUTO_DERIVED: '成环 / 断键归属由 RDKit 模板自动推导。',
  RING_ASSIGNMENT_NEEDS_REVIEW: '环归属需人工复核。',
  RING_ASSIGNMENT_AMBIGUOUS: '环归属存在多个候选，需人工判断。',
  REFLUX_TEMPERATURE_NOT_NUMERIC: '回流温度未转换为数值 °C，未猜测具体温度。',
  CALCULATION_INPUT_INVALIDATED: '结构变更已使下游计算输入失效。',
  EVIDENCE_UNVERIFIED: '证据 quote 未能在解析文本中定位。',
  EVIDENCE_PARTIAL_QUOTE: '只定位到部分 quote，证据锚点可能不完整。',
  MISSING_TEMPERATURE: '温度字段缺失。',
  MISSING_SOLVENT: '溶剂字段缺失。',
};
function flagDescription(code) { return FLAG_HINTS[code] || '机器抽取或化学校验提示；请结合原文核对。'; }
function flagSeverity(code) {
  return /STRUCTURE_INVALID|STRUCTURE_UNRESOLVED|STRUCTURE_INCOMPLETE|CONFLICT|INVALIDATED|UNVERIFIED/.test(String(code)) ? 'red' : 'amber';
}

// ------------------------------------------------------- field model
function formFromPayload(payload) {
  const d = draftFromPayload(payload || {});
  const str = (v) => (v === null || v === undefined ? '' : String(v));
  return {
    yield_raw: str(d.yield_raw), yield_value: str(d.yield_value), yield_type: str(d.yield_type), yield_scope: str(d.yield_scope),
    outcome: d.outcome || 'not_reported', ee: str(d.ee), dr: str(d.dr), solvent: str(d.solvent),
    temperature_c: str(d.temperature_c), time_h: str(d.time_h), scale_mmol: str(d.scale_mmol), reaction_role: str((payload || {}).reaction_role), notes: d.notes || '',
    reagents: Array.isArray(d.reagents) ? d.reagents.slice() : [],
  };
}

function typedBaseline(payload) {
  const d = draftFromPayload(payload || {});
  return {
    yield_raw: d.yield_raw ?? null, yield_value: d.yield_value ?? null, yield_type: d.yield_type ?? null, yield_scope: d.yield_scope ?? null,
    outcome: d.outcome || 'not_reported', ee: d.ee ?? null, dr: d.dr ?? null, solvent: d.solvent ?? null,
    temperature_c: d.temperature_c ?? null, time_h: d.time_h ?? null, scale_mmol: d.scale_mmol ?? null, reaction_role: (payload || {}).reaction_role ?? null,
    notes: d.notes ?? '', reagents: Array.isArray(d.reagents) ? d.reagents.slice() : [],
  };
}

function structureSmiles(structure) {
  const s = structure || {};
  if (typeof s.reaction_smiles === 'string' && s.reaction_smiles.trim()) return s.reaction_smiles.trim();
  const r = Array.isArray(s.reactants) ? s.reactants.filter(Boolean) : [];
  const p = Array.isArray(s.products) ? s.products.filter(Boolean) : [];
  if (r.length || p.length) return r.join('.') + '>>' + p.join('.');
  return '';
}

function readFieldValue(key, form) {
  const raw = form ? form[key] : '';
  if (key === 'notes') {
    const s = raw === null || raw === undefined ? '' : String(raw);
    if (s.length > 100000) return { ok: false, error: '备注过长（上限 100000 字符）' };
    return { ok: true, value: s };
  }
  const text = raw === null || raw === undefined ? '' : String(raw).trim();
  const numeric = (allowNegative, source = text, negativeMsg = '时间不能为负数') => {
    if (source === '') return { ok: true, value: null };
    if (!/^[+-]?(?:\d+\.?\d*|\.\d+)$/.test(source)) return { ok: false, error: allowNegative ? '请输入数字或留空' : '请输入非负数字或留空' };
    const n = Number(source);
    if (!Number.isFinite(n)) return { ok: false, error: '请输入有效数字' };
    if (!allowNegative && n < 0) return { ok: false, error: negativeMsg };
    return { ok: true, value: n };
  };
  switch (key) {
    case 'yield_raw':
      if (text.length > 500) return { ok: false, error: '产率原文过长（上限 500 字符）' };
      return { ok: true, value: text === '' ? null : text };
    case 'yield_value': {
      const r = numeric(true);
      if (!r.ok) return r;
      if (r.value !== null && (r.value < 0 || r.value > 100)) return { ok: false, error: '产率数值应在 0–100 之间' };
      return r;
    }
    case 'yield_type':
    case 'yield_scope':
    case 'dr':
    case 'solvent':
      if (text === '') return { ok: true, value: null };
      if (text.length > 200) return { ok: false, error: '内容过长（上限 200 字符）' };
      return { ok: true, value: text };
    case 'outcome':
      return OUTCOMES.some((o) => o.value === text) ? { ok: true, value: text } : { ok: false, error: '未知的结果类型' };
    case 'ee': {
      if (text === '') return { ok: true, value: null };
      if (text.length > 200) return { ok: false, error: '内容过长（上限 200 字符）' };
      if (/^[<>≤≥~]\s*\d+(?:\.\d+)?$/.test(text)) return { ok: true, value: text };
      const m = /^(\d+(?:\.\d+)?)%?$/.exec(text);
      if (!m) return { ok: false, error: '请输入 0–100 的数值、比较符（如 >99）或留空' };
      const n = Number(m[1]);
      if (n < 0 || n > 100) return { ok: false, error: 'ee 应在 0–100 之间' };
      return { ok: true, value: n };
    }
    case 'temperature_c': {
      if (text === '') return { ok: true, value: null };
      const qual = text.toLowerCase().replace(/\s+/g, ' ');
      if (/^(?:r\.?\s*t\.?|room temperature|reflux)$/.test(qual)) return { ok: true, value: qual === 'reflux' ? 'reflux' : 'r.t.' };
      const r = numeric(true, text.replace(/\s*(?:°\s*c|℃)$/i, '').trim());
      if (!r.ok) return r;
      if (r.value !== null && (r.value < -273.15 || r.value > 1000)) return { ok: false, error: '温度超出合理范围（-273.15–1000 °C）' };
      return r;
    }
    case 'time_h': {
      if (text === '') return { ok: true, value: null };
      const qual = text.toLowerCase().replace(/\s+/g, ' ');
      if (/^(?:overnight|over night)$/.test(qual)) return { ok: true, value: 'overnight' };
      const r = numeric(false, text.replace(/\s*(?:hours?|hrs?|h)$/i, '').trim());
      if (!r.ok) return r;
      if (r.value !== null && r.value > 100000) return { ok: false, error: '时间数值过大' };
      return r;
    }
    case 'scale_mmol': {
      const r = numeric(false, text.replace(/\s*mmol$/i, '').trim(), '规模不能为负数');
      if (!r.ok) return r;
      if (r.value !== null && r.value > 1_000_000) return { ok: false, error: '规模数值过大' };
      return r;
    }
    case 'reagents': {
      if (!Array.isArray(raw)) return { ok: false, error: '条件列表格式有误' };
      if (raw.length > 200) return { ok: false, error: '条件条目过多（上限 200 条）' };
      const cleaned = [];
      for (const item of raw) {
        if (typeof item !== 'string') return { ok: false, error: '条件条目必须为文本' };
        const value = item.trim();
        if (!value) return { ok: false, error: '条件条目不能为空' };
        if (value.length > 300) return { ok: false, error: '条件条目过长（上限 300 字符）' };
        if (/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/.test(value)) return { ok: false, error: '条件条目包含不可见控制字符' };
        cleaned.push(value);
      }
      return { ok: true, value: cleaned };
    }
    case 'reaction_role':
      if (text === '') return { ok: true, value: null };
      if (text.length > 100) return { ok: false, error: '反应角色过长（上限 100 字符）' };
      return { ok: true, value: text };
    default:
      return { ok: true, value: raw };
  }
}

function sameFieldValue(key, a, b) {
  if (key === 'notes') return String(a ?? '') === String(b ?? '');
  if (Array.isArray(a) || Array.isArray(b)) return JSON.stringify(a || []) === JSON.stringify(b || []);
  const norm = (v) => (v === null || v === undefined || v === '' ? null : v);
  const x = norm(a); const y = norm(b);
  if (x === null || y === null) return x === y;
  if (typeof x === 'number' || typeof y === 'number') return Number(x) === Number(y);
  return String(x) === String(y);
}

function evaluateForm() {
  const empty = { changes: {}, errors: {}, values: {} };
  if (!state.detail || !state.form || !state.baseline) return empty;
  const errors = {}; const values = {};
  for (const key of FORM_KEYS) {
    const r = readFieldValue(key, state.form);
    if (!r.ok) errors[key] = r.error; else values[key] = r.value;
  }
  const changes = {};
  if (!Object.keys(errors).length) {
    for (const key of state.touched) {
      if (!(key in values)) continue;
      if (!sameFieldValue(key, values[key], state.baseline[key])) changes[key] = values[key];
    }
    if (state.touched.has('yield_value')) {
      changes.yield_lower = values.yield_value;
      changes.yield_upper = values.yield_value;
    }
    if (state.structure && state.structure.dirty && state.structure.reactionSmiles) {
      changes.reaction_smiles = state.structure.reactionSmiles;
    }
  }
  return { changes, errors, values };
}

function focusFirstFieldError() {
  const order = ['yield_raw', 'yield_value', 'yield_type', 'yield_scope', 'outcome', 'ee', 'dr', 'temperature_c', 'time_h', 'scale_mmol', 'reaction_role', 'notes'];
  for (const key of order) {
    if (state.evalResult.errors && state.evalResult.errors[key]) {
      const node = byId(FIELD_INPUT_ID[key]);
      if (node) { node.focus(); if (node.select) node.select(); return; }
    }
  }
}

// ------------------------------------------------------- field UI
function setSelectOptions(select, pairs, current) {
  select.replaceChildren();
  const seen = new Set();
  for (const pair of pairs) {
    if (seen.has(pair.value)) continue; seen.add(pair.value);
    const opt = document.createElement('option'); opt.value = pair.value; opt.textContent = pair.label; select.appendChild(opt);
  }
  if (current !== null && current !== undefined && !seen.has(String(current))) {
    const opt = document.createElement('option'); opt.value = String(current); opt.textContent = String(current); select.appendChild(opt);
  }
  select.value = current === null || current === undefined ? '' : String(current);
}

function renderFields() {
  const form = state.form; if (!form) return;
  const yieldTypes = YIELD_TYPE_OPTIONS.map((o) => ({ value: o.value, label: o.value ? o.label : '—' }));
  const yieldScopes = YIELD_SCOPE_OPTIONS.map((o) => ({ value: o.value, label: o.value ? o.label : '—' }));
  const outcomes = OUTCOMES.map((o) => ({ value: o.value, label: o.label }));
  setSelectOptions(byId('yieldTypeSelect'), yieldTypes, form.yield_type);
  setSelectOptions(byId('yieldScopeSelect'), yieldScopes, form.yield_scope);
  setSelectOptions(byId('outcomeSelect'), outcomes, form.outcome);
  setSelectOptions(byId('roleInput'), ROLE_OPTIONS, form.reaction_role);
  byId('yieldRawInput').value = form.yield_raw;
  byId('yieldValueInput').value = form.yield_value;
  byId('eeInput').value = form.ee;
  byId('drInput').value = form.dr;
  byId('temperatureInput').value = form.temperature_c;
  byId('timeInput').value = form.time_h;
  byId('scaleInput').value = form.scale_mmol;
  byId('notesInput').value = form.notes;
  for (const editingCard of $$('.cx-metric.is-editing')) editingCard.classList.remove('is-editing');
  state.conditionEdit = null;
  state.fieldEditSnapshot = null;
  renderRoleTag();
  renderConditionPills();
  renderNotesMeta();
  refreshFormState();
}

// ------------------------------------------------------- notes dialog
function openNotesDialog() {
  if (!state.detail || !state.form || state.writing) return;
  closeTracePopover();
  byId('notesInput').value = String(state.form.notes == null ? '' : state.form.notes);
  renderNotesMeta();
  openDialog('notesDialog');
  setTimeout(() => {
    const ta = byId('notesInput'); if (!ta) return;
    try { ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length); ta.scrollTop = ta.scrollHeight; } catch { /* ignore */ }
  }, 30);
}

// ------------------------------------------------------- role tag / popover
function renderRoleTag() {
  const el = byId('roleTag'); if (!el) return;
  const role = String((state.form && state.form.reaction_role) || '').trim();
  const shows = !!(state.detail && role);
  el.hidden = !shows; el.disabled = !shows;
  const label = byId('roleTagText'); if (label) label.textContent = shows ? roleText(role) : '';
  el.title = shows ? '反应角色：' + roleText(role) + '（点击修改）' : '添加反应角色';
  el.setAttribute('aria-label', shows ? '反应角色：' + roleText(role) + '，点击修改' : '添加反应角色');
}
function openRolePopover() {
  if (!state.detail || !state.form || state.writing) return;
  closeTracePopover();
  const select = byId('roleInput'); if (!select) return;
  setSelectOptions(select, ROLE_OPTIONS, state.form.reaction_role);
  byId('rolePopover').hidden = false;
  byId('roleTag').setAttribute('aria-expanded', 'true');
  setTimeout(() => { try { select.focus(); } catch { /* ignore */ } }, 20);
}
function closeRolePopover(returnFocus = false) {
  const pop = byId('rolePopover'); if (!pop || pop.hidden) return;
  pop.hidden = true;
  byId('roleTag').setAttribute('aria-expanded', 'false');
  if (returnFocus) { const el = byId('roleTag'); if (el && !el.hidden) { try { el.focus(); } catch { /* ignore */ } } }
}
function applyRoleFromSelect() {
  if (!state.form) return;
  const input = byId('roleInput'); if (!input) return;
  const next = input.value || '';
  const prev = state.form.reaction_role || '';
  if (next !== prev) {
    state.form.reaction_role = next;
    state.touched.add('reaction_role');
    renderRoleTag();
    refreshFormState();
  }
  closeRolePopover(false);
  setTimeout(() => { const el = byId('roleTag'); if (el && !el.hidden) { try { el.focus(); } catch { /* ignore */ } } }, 0);
}

// ------------------------------------------------------- condition pills (role-grouped, inline edit)
const CONDITION_GROUPS = [
  { key: 'catalyst', label: '催化' },
  { key: 'solvent', label: '溶剂' },
  { key: 'additive', label: '添加/当量' },
];
function conditionData() {
  const payload = (state.detail && state.detail.payload) || {};
  return payload.conditions && typeof payload.conditions === 'object' ? payload.conditions : {};
}
function appendChemicalText(parent, raw) {
  const text = String(raw == null ? '' : raw);
  if (!text) return parent;
  const compact = /^[A-Za-z0-9()\[\].,+\-·]+$/.test(text) && /\d/.test(text) && !/^\d/.test(text);
  if (!compact) { parent.appendChild(document.createTextNode(text)); return parent; }
  const re = /(\d+(?:\.\d+)?)/g; let last = 0; let m; let found = false;
  while ((m = re.exec(text))) {
    found = true;
    if (m.index > last) parent.appendChild(document.createTextNode(text.slice(last, m.index)));
    const sub = document.createElement('sub'); sub.textContent = m[1]; parent.appendChild(sub);
    last = m.index + m[0].length;
  }
  if (last < text.length) parent.appendChild(document.createTextNode(text.slice(last)));
  if (!found) parent.appendChild(document.createTextNode(text));
  return parent;
}
function splitReagent(text) {
  const raw = String(text == null ? '' : text).trim();
  let m = raw.match(/^(.*?)\s*\(([^()]*(?:mol\s*%|equiv|mg|mmol|µmol|μmol|wt\s*%|M\b|h\b)[^()]*)\)\s*$/i);
  if (m && m[1].trim() && m[2].trim()) return { name: m[1].trim(), amount: m[2].trim() };
  m = raw.match(/^([<>~≤≥]?\d+(?:\.\d+)?\s*%)\s+(.+)$/);
  if (m) return { name: m[2].trim(), amount: m[1].trim() };
  return { name: raw, amount: '' };
}
function classifyReagent(text) {
  const s = String(text || '').trim();
  if (!s) return 'additive';
  if (/mol\s*%|catalyst|cat\.|ligand|DBFOX|BINAP|BIPHEP|PyBOX|salen|phosphine|phosphoramidite/i.test(s)) return 'catalyst';
  if (/\b(?:Fe|Cu|Pd|Ni|Co|Zn|Mn|Ru|Rh|Ir|Ag|Au|Ti|Zr|Sc|Yb|Sm|La|Hf|Cr|Mo|W|V)\b/.test(s)) return 'catalyst';
  return 'additive';
}
function conditionGroupText(group) {
  return group === 'catalyst' ? '催化' : group === 'additive' ? '添加/当量' : '溶剂';
}
function buildReagentPill(item) {
  const group = classifyReagent(item.text);
  const parts = splitReagent(item.text);
  const btn = document.createElement('button'); btn.type = 'button';
  btn.className = 'cx-pill cx-pill-' + group;
  btn.dataset.pillKind = 'reagent'; btn.dataset.reagentIndex = String(item.index); btn.dataset.pillGroup = group;
  btn.title = '点击编辑或删除：' + item.text;
  const name = document.createElement('span'); name.className = 'cx-pill-name'; appendChemicalText(name, parts.name); btn.appendChild(name);
  if (parts.amount) { const amount = document.createElement('span'); amount.className = 'cx-pill-amount'; amount.textContent = parts.amount; btn.appendChild(amount); }
  btn.setAttribute('aria-label', '编辑' + conditionGroupText(group) + '条件：' + item.text);
  return btn;
}
function buildSolventPill(text) {
  const btn = document.createElement('button'); btn.type = 'button';
  btn.className = 'cx-pill cx-pill-solvent';
  btn.dataset.pillKind = 'solvent'; btn.dataset.pillField = 'solvent'; btn.dataset.pillGroup = 'solvent';
  btn.title = '点击编辑或删除溶剂：' + text;
  const name = document.createElement('span'); name.className = 'cx-pill-name'; appendChemicalText(name, text); btn.appendChild(name);
  btn.setAttribute('aria-label', '编辑溶剂：' + text);
  return btn;
}
function buildCondInline() {
  const ce = state.conditionEdit; if (!ce) return document.createElement('span');
  const wrap = document.createElement('div'); wrap.className = 'cx-cond-inline'; wrap.id = 'condInlineEditor'; wrap.setAttribute('role', 'group');
  const inlineVerb = ce.mode === 'add' ? '新增' : '编辑';
  const inlineRowName = ce.group === 'additive' ? '添加/当量' : conditionGroupText(ce.group);
  wrap.setAttribute('aria-label', ce.kind === 'solvent' ? '编辑溶剂' : inlineVerb + '「' + inlineRowName + '」条目');
  const input = document.createElement('input'); input.type = 'text'; input.id = 'condInlineInput'; input.className = 'cx-cond-inline-input'; input.autocomplete = 'off'; input.spellcheck = false;
  input.value = String(ce.value == null ? '' : ce.value);
  input.maxLength = ce.kind === 'solvent' ? 200 : 300;
  input.placeholder = ce.kind === 'solvent' ? '例如：CH2Cl2' : (ce.group === 'catalyst' ? '例如：Cu(OTf)2 (5 mol%)' : '例如：Na2SO4 (50 mg)');
  input.setAttribute('aria-label', ce.kind === 'solvent' ? '溶剂' : conditionGroupText(ce.group) + '条目');
  const save = document.createElement('button'); save.type = 'button'; save.id = 'condInlineSave'; save.className = 'cx-inline-btn is-primary'; save.textContent = '保存'; save.title = '保存 (Enter)';
  const del = document.createElement('button'); del.type = 'button'; del.id = 'condInlineDelete'; del.className = 'cx-inline-btn is-danger'; del.textContent = '删除'; del.title = '删除此条';
  const cancel = document.createElement('button'); cancel.type = 'button'; cancel.id = 'condInlineCancel'; cancel.className = 'cx-inline-btn'; cancel.textContent = '取消'; cancel.title = '取消 (Esc)';
  wrap.append(input, save);
  if (!(ce.kind === 'reagent' && ce.mode === 'add')) wrap.appendChild(del);
  wrap.append(cancel);
  const err = document.createElement('span'); err.id = 'condInlineError'; err.className = 'cx-cond-inline-error'; err.hidden = true; err.setAttribute('role', 'alert'); wrap.appendChild(err);
  return wrap;
}
function renderConditionPills() {
  const holder = byId('conditionPills'); if (!holder || !state.form) return;
  const c = conditionData();
  const reagents = Array.isArray(state.form.reagents) ? state.form.reagents : [];
  const groups = { catalyst: [], additive: [] };
  reagents.forEach((text, i) => {
    const value = String(text == null ? '' : text).trim();
    if (value) groups[classifyReagent(value)].push({ index: i, text: value });
  });
  const ce = state.conditionEdit;
  const solvent = String(state.form.solvent || '').trim();
  holder.replaceChildren();
  for (const group of CONDITION_GROUPS) {
    const row = document.createElement('div'); row.className = 'cx-cond-row'; row.dataset.condGroup = group.key;
    const label = document.createElement('span'); label.className = 'cx-cond-role'; label.textContent = group.label;
    const pills = document.createElement('div'); pills.className = 'cx-cond-row-pills'; pills.dataset.condPills = group.key;
    if (group.key === 'solvent') {
      if (ce && ce.kind === 'solvent') pills.appendChild(buildCondInline());
      else if (solvent) pills.appendChild(buildSolventPill(solvent));
    } else {
      for (const item of groups[group.key]) {
        if (ce && ce.kind === 'reagent' && ce.mode === 'edit' && ce.index === item.index) pills.appendChild(buildCondInline());
        else pills.appendChild(buildReagentPill(item));
      }
    }
    if (ce && ce.kind === 'reagent' && ce.mode === 'add' && ce.group === group.key) pills.appendChild(buildCondInline());
    if (!pills.children.length) { const empty = document.createElement('span'); empty.className = 'cx-cond-empty'; empty.textContent = '未填写'; pills.appendChild(empty); }
    const add = document.createElement('button'); add.type = 'button'; add.className = 'cx-cond-add'; add.dataset.addGroup = group.key;
    add.textContent = '+';
    add.title = group.key === 'solvent' ? '编辑或添加溶剂' : (group.key === 'additive' ? '在「添加/当量」行新增条目' : '添加催化条件');
    add.setAttribute('aria-label', add.title);
    row.append(label, pills, add); holder.appendChild(row);
  }
  const meta = byId('atmosphereMeta');
  if (meta) {
    meta.replaceChildren();
    const atmo = String(c.atmosphere || '').trim();
    if (atmo) {
      const value = document.createElement('span'); value.className = 'cx-atmo-val'; appendChemicalText(value, atmo);
      const tag = document.createElement('span'); tag.className = 'cx-atmo-tag'; tag.textContent = '气氛';
      meta.append(value, tag); meta.hidden = false; meta.title = '原文条件：气氛 ' + atmo;
    } else meta.hidden = true;
  }
}
function focusCondInline(selectAll = true) {
  setTimeout(() => {
    const input = byId('condInlineInput'); if (!input) return;
    try { input.focus(); if (selectAll) input.select(); } catch { /* ignore */ }
  }, 0);
}
function beginReagentEdit(index) {
  if (!state.detail || !state.form || state.writing) return;
  const list = Array.isArray(state.form.reagents) ? state.form.reagents : [];
  if (index < 0 || index >= list.length) return;
  const value = String(list[index] == null ? '' : list[index]);
  state.conditionEdit = { kind: 'reagent', mode: 'edit', index: index, group: classifyReagent(value), value: value };
  renderConditionPills(); focusCondInline(true);
}
function beginReagentAdd(group) {
  if (!state.detail || !state.form || state.writing) return;
  if (!['catalyst', 'additive', 'solvent'].includes(group)) group = 'additive';
  if (group === 'solvent') { beginSolventEdit(); return; }
  state.conditionEdit = { kind: 'reagent', mode: 'add', index: null, group: group, value: '' };
  renderConditionPills(); focusCondInline(true);
}
function beginSolventEdit() {
  if (!state.detail || !state.form || state.writing) return;
  state.conditionEdit = { kind: 'solvent', mode: 'edit', index: null, group: 'solvent', value: String(state.form.solvent || '') };
  renderConditionPills(); focusCondInline(true);
}
function setCondInlineError(message) {
  const err = byId('condInlineError'); const input = byId('condInlineInput');
  if (err) { err.textContent = message; err.hidden = !message; }
  if (input) { if (message) input.setAttribute('aria-invalid', 'true'); else input.removeAttribute('aria-invalid'); }
  if (message && input) { try { input.focus(); } catch { /* ignore */ } }
}
function focusConditionTarget(ce, fallbackGroup) {
  setTimeout(() => {
    let target = null;
    if (ce && ce.kind === 'solvent') target = qs('#conditionPills [data-pill-field="solvent"]');
    else if (ce && ce.kind === 'reagent' && ce.mode === 'edit') target = qs('#conditionPills [data-reagent-index="' + ce.index + '"]');
    if (!target) {
      const group = (ce && ce.group) || fallbackGroup || 'additive';
      target = qs('#conditionPills .cx-cond-add[data-add-group="' + group + '"]');
    }
    if (target) { try { target.focus(); } catch { /* ignore */ } }
  }, 0);
}
function commitConditionInline() {
  const ce = state.conditionEdit; const input = byId('condInlineInput'); if (!ce || !input) return;
  const text = String(input.value || '').trim();
  if (!text) { setCondInlineError('请输入条件文本；要移除请点“删除”。'); return; }
  if (ce.kind === 'solvent') {
    if (text.length > 200) { setCondInlineError('溶剂内容过长（上限 200 字符）。'); return; }
    state.form.solvent = text; state.touched.add('solvent');
    state.conditionEdit = null; renderConditionPills(); refreshFormState(); focusConditionTarget(ce, 'solvent');
    return;
  }
  if (text.length > 300) { setCondInlineError('条件条目过长（上限 300 字符）。'); return; }
  const list = Array.isArray(state.form.reagents) ? state.form.reagents.slice() : [];
  let nextIndex = ce.index;
  if (ce.mode === 'add') { list.push(text); nextIndex = list.length - 1; }
  else list[ce.index] = text;
  state.form.reagents = list; state.touched.add('reagents');
  state.conditionEdit = null; renderConditionPills(); refreshFormState();
  focusConditionTarget({ kind: 'reagent', mode: 'edit', index: nextIndex, group: ce.group }, ce.group);
}
function cancelConditionInline() {
  const ce = state.conditionEdit; if (!ce) return;
  state.conditionEdit = null; renderConditionPills();
  focusConditionTarget(ce.kind === 'reagent' && ce.mode === 'add' ? { kind: 'reagent', mode: 'add', group: ce.group } : ce, ce.group);
}
function deleteConditionInline() {
  const ce = state.conditionEdit; if (!ce) return;
  if (ce.kind === 'solvent') {
    state.form.solvent = ''; state.touched.add('solvent');
    state.conditionEdit = null; renderConditionPills(); refreshFormState();
    focusConditionTarget(null, 'solvent');
    return;
  }
  const list = Array.isArray(state.form.reagents) ? state.form.reagents.slice() : [];
  if (ce.mode === 'edit' && ce.index >= 0 && ce.index < list.length) { list.splice(ce.index, 1); state.form.reagents = list; state.touched.add('reagents'); }
  state.conditionEdit = null; renderConditionPills(); refreshFormState();
  focusConditionTarget(null, ce.group);
}


function flagsTouchingField(code, key) {
  const up = String(code || '').toUpperCase();
  if (key === 'yield_raw') return up.includes('YIELD');
  if (key === 'ee' || key === 'dr') return /SELECTIV|STEREOCHEM|(?:^|_)EE(?:$|_)|(?:^|_)DR(?:$|_)/.test(up);
  if (key === 'temperature_c') return up.includes('TEMP') || up.includes('REFLUX') || up.includes('CONDITION');
  if (key === 'time_h') return up.includes('TIME') || up.includes('CONDITION');
  if (key === 'solvent') return up.includes('SOLVENT') || up.includes('CONDITION');
  if (key === 'reaction_role') return up.includes('ROLE');
  return false;
}

function buildFieldMarks(key) {
  const marks = [];
  const text = (k) => String(state.form ? state.form[k] ?? '' : '').trim();
  const errors = (state.evalResult && state.evalResult.errors) || {};
  const errKeys = key === 'yield_raw' ? ['yield_raw', 'yield_value', 'yield_type', 'yield_scope'] : [key];
  const errKey = errKeys.find((k) => errors[k]);
  if (errKey) marks.push({ text: '格式', cls: 'red', title: errors[errKey] });
  if (!errKey) {
    if (key === 'solvent' && text('solvent') === '') marks.push({ text: '缺失', cls: 'amber', title: '条件字段“溶剂”为空：请核对原文，或记录为未报告。' });
    if (key === 'temperature_c') {
      if (text('temperature_c') === '') marks.push({ text: '缺失', cls: 'amber', title: '条件字段“温度”为空：请核对原文，或记录为未报告。' });
      else { const n = Number(text('temperature_c')); if (Number.isFinite(n) && n < 0) marks.push({ text: '负温', cls: 'amber', title: '负温度（' + n + ' °C）：请核对低温条件与原文。' }); }
    }
    if (key === 'time_h' && text('time_h') === '') marks.push({ text: '缺失', cls: 'amber', title: '条件字段“时间”为空：请核对原文，或记录为未报告。' });
  }
  let present = false; let anchored = true;
  if (key === 'yield_raw') { present = !!(text('yield_raw') || text('yield_value')); anchored = state.anchors.yield; }
  else if (key === 'ee' || key === 'dr') { present = !!text(key); anchored = state.anchors.selectivity; }
  else if (key === 'outcome') { present = state.form.outcome !== 'not_reported'; anchored = state.anchors.yield; }
  else if (key === 'solvent' || key === 'temperature_c' || key === 'time_h') { present = !!text(key); anchored = state.anchors.conditions; }
  else if (key === 'reaction_role') { present = !!text('reaction_role'); anchored = state.anchors.role; }
  if (present && !anchored) marks.push({ text: '无锚点', cls: 'amber', title: '该字段当前没有 evidence.field_path 原文锚点，请人工对照原文。' });
  return marks;
}

function renderFieldMarks() {
  if (!state.form) return;
  for (const wrap of $$('.cx-field[data-field]')) {
    const key = wrap.dataset.field;
    const holder = wrap.querySelector('[data-marks]');
    const marks = buildFieldMarks(key);
    if (holder) {
      holder.replaceChildren();
      for (const mark of marks) {
        const span = document.createElement('span');
        span.className = 'cx-mark cx-mark-' + mark.cls;
        span.textContent = mark.text;
        span.title = mark.title || '';
        holder.appendChild(span);
      }
    }
    const errs = (state.evalResult && state.evalResult.errors) || {};
    const hasError = key === 'yield_raw'
      ? !!(errs.yield_raw || errs.yield_value || errs.yield_type || errs.yield_scope)
      : !!errs[key];
    wrap.classList.toggle('is-invalid', hasError);
    wrap.classList.toggle('is-warning', !hasError && marks.length > 0);
  }
}

function renderNotesMeta() {
  if (!state.detail || !state.form) return;
  const machine = String((state.detail.machine_payload && state.detail.machine_payload.notes) || '');
  const current = String(state.form.notes ?? '');
  const touchedChanged = state.touched.has('notes') && current !== String(state.baselineForm.notes ?? '');
  const lastSource = state.detail.last_review && state.detail.last_review.source ? String(state.detail.last_review.source) : '';
  let label = '机器初稿'; let human = false;
  if (touchedChanged) { label = '人工修改 · 未保存'; human = true; }
  else if (lastSource === 'loopback-editor' && current !== machine) { label = '已保存人工备注'; human = true; }
  else if (lastSource === 'loopback-editor') { label = '人工审核备注'; human = true; }
  else if (current !== machine) { label = '机器修订'; human = false; }
  const el = byId('notesSource');
  if (el) { el.textContent = label; el.classList.toggle('is-human', human); }
  const count = byId('notesCount');
  if (count) count.textContent = current ? current.length + ' 字符' : '当前为空';
}

function updateActionButtons() {
  const enabled = !!(state.detail && !state.loading && !state.writing);
  for (const id of ['btnSave', 'btnNeedsFix', 'btnReject', 'btnConfirm', 'btnSkip', 'rawJsonBtn', 'reextractBtn', 'resetDraftBtn', 'btnAddCondition', 'notesMenuBtn']) {
    const btn = byId(id); if (btn) btn.disabled = !enabled;
  }
  for (const id of ['rvConfirm', 'rvEditConfirm', 'rvRequeue', 'rvReject']) {
    const btn = byId(id); if (btn) btn.disabled = !enabled;
  }
  const save = byId('btnSave');
  if (save) save.disabled = !enabled || !state.dirty;
  const reset = byId('resetDraftBtn');
  if (reset) reset.disabled = !enabled || !state.dirty;
  const notesSave = byId('notesSaveBtn');
  if (notesSave) notesSave.disabled = !enabled || !state.dirty;
  const trace = byId('traceBtn');
  if (trace) trace.disabled = !state.detail;
  const idx = state.filtered.findIndex((r) => r.reaction_id === state.currentId);
  const skip = byId('btnSkip');
  if (skip) skip.disabled = !enabled || idx < 0 || idx >= state.filtered.length - 1;
  const more = byId('moreBtn');
  if (more) more.disabled = !(state.detail && !state.loading && !state.writing);
  const gprev = byId('globalPrev'); const gnext = byId('globalNext');
  if (gprev) gprev.disabled = !enabled || idx <= 0;
  if (gnext) gnext.disabled = !enabled || idx < 0 || idx >= state.filtered.length - 1;
  byId('progressText').textContent = progressFor(state.currentId);
  const menuId = byId('menuReactionId'); if (menuId) menuId.textContent = state.currentId || '—';
  byId('reviewPanel').classList.toggle('is-writing', !!state.writing);
  updateEmbedBar();
}

function updateDirtyUI() {
  byId('dirtyIndicator').hidden = !state.dirty;
  const save = byId('btnSave');
  save.classList.toggle('is-idle', !state.dirty);
  updateActionButtons();
}

function refreshFormState() {
  if (!state.detail || !state.form) return;
  state.evalResult = evaluateForm();
  state.dirty = !!(state.structure && state.structure.dirty) || Object.keys(state.evalResult.changes).length > 0 || Object.keys(state.evalResult.errors).length > 0;
  renderFieldMarks();
  renderNotesMeta();
  updateMeters();
  updateMetricDisplays();
  updateYieldSummary();
  updateDirtyUI();
}

function optionLabel(select, value) {
  if (!select) return '';
  const opt = Array.from(select.options).find((o) => o.value === String(value ?? ''));
  return opt ? opt.textContent : '';
}

function updateYieldSummary() {
  const summary = byId('yieldMetaSummary'); if (!summary || !state.form) return;
  const type = optionLabel(byId('yieldTypeSelect'), state.form.yield_type) || '未注明';
  const scope = optionLabel(byId('yieldScopeSelect'), state.form.yield_scope) || '未注明';
  const outcome = optionLabel(byId('outcomeSelect'), state.form.outcome) || '未报告';
  const parts = [];
  if (type !== '未注明' && type !== '—') parts.push(type);
  if (scope !== '未注明' && scope !== '—') parts.push(scope);
  if (outcome !== '未报告' && outcome !== '—') parts.push(outcome);
  summary.textContent = parts.length ? parts.join(' · ') : '未报告';
  summary.title = '产率类型：' + type + '；口径：' + scope + '；结果：' + outcome + '。点击展开编辑。';
}

function setMeter(fillId, meterId, value, valueText = '') {
  const fill = byId(fillId); const meter = byId(meterId); if (!fill || !meter) return;
  let n = null;
  const text = String(value ?? '').trim();
  if (/^\d+(?:\.\d+)?%?$/.test(text)) { const v = Number(text.replace('%', '')); if (Number.isFinite(v) && v >= 0 && v <= 100) n = v; }
  fill.style.width = (n === null ? 0 : n) + '%';
  if (n === null) {
    meter.removeAttribute('aria-valuenow');
    meter.setAttribute('aria-valuetext', valueText || '未报告');
    meter.style.opacity = '.45';
  } else {
    meter.setAttribute('aria-valuenow', String(Math.round(n)));
    meter.setAttribute('aria-valuetext', valueText || (text.endsWith('%') ? text : text + '%'));
    meter.style.opacity = '1';
  }
}

function updateMeters() {
  if (!state.form) return;
  const hero = yieldHeroInfo();
  const heroText = hero.text === '—' ? '未报告' : hero.text + (hero.unit ? '%' : '');
  const ee = selectivityDisplay(state.form.ee, '%');
  const eeText = ee.text === '—' ? '未报告' : ee.text + '%';
  setMeter('yieldMeterFill', 'yieldMeter', yieldMeterValue(), heroText);
  setMeter('eeMeterFill', 'eeMeter', state.form.ee, eeText);
}

function yieldMeterValue() {
  const f = state.form || {};
  const value = String(f.yield_value ?? '').trim();
  if (value !== '') return value;
  if ((f.outcome || 'not_reported') === 'not_reported') return '';
  const m = /^[<>≤≥~]?\s*(\d+(?:\.\d+)?)\s*%?$/.exec(String(f.yield_raw || '').trim());
  return m ? m[1] : '';
}

function cleanYieldRawText(raw) {
  const s = String(raw ?? '').trim();
  if (!s) return '—';
  if (/^(?:not[\s_-]*reported|not[\s_-]*determined|n\.?r\.?|n\.?d\.?|未报告|未测定)$/i.test(s)) return '—';
  return s;
}

function yieldHeroInfo() {
  const f = state.form || {};
  const value = String(f.yield_value ?? '').trim();
  if (value !== '') return { text: value, unit: true };
  const outcome = f.outcome || 'not_reported';
  const raw = String(f.yield_raw ?? '').trim();
  const word = { trace: '痕量', no_reaction: '未反应', decomposition: '分解', below_limit: '低于限值' }[outcome];
  if (outcome === 'not_reported') return { text: '—', unit: false };
  if (!raw) return { text: outcome === 'zero_yield' ? '0' : (word || '—'), unit: outcome === 'zero_yield' };
  const bare = raw.replace(/%\s*$/, '').trim();
  if (/^[<>≤≥]/.test(bare) || /[–—~-]|\bto\b/i.test(bare)) return { text: bare, unit: true };
  if (/^\d+(?:\.\d+)?$/.test(bare)) return { text: bare, unit: true };
  if (word) return { text: word, unit: false };
  return { text: raw.replace(/%\s*$/, ''), unit: /%\s*$/.test(raw) };
}

function selectivityDisplay(value, unit) {
  let s = String(value ?? '').trim();
  if (!s) return { text: '—', unit: false };
  if (unit === '%') s = s.replace(/%\s*$/, '').trim();
  return { text: s, unit: unit === '%' };
}

function updateMetricDisplays() {
  if (!state.form) return;
  const f = state.form;
  const hero = yieldHeroInfo();
  const yieldInput = byId('yieldValueInput');
  yieldInput.placeholder = hero.text;
  const yieldEmpty = String(f.yield_value ?? '').trim() === '';
  const hasFallback = yieldEmpty && hero.text !== '—';
  yieldInput.classList.toggle('has-fallback', hasFallback);
  yieldInput.setAttribute('aria-label', hasFallback ? '产率数值，当前显示原文 ' + hero.text + '；点击可填写数值' : '产率数值');
  yieldInput.title = hasFallback ? '原文产率为 ' + String(f.yield_raw || hero.text) + '；点击可填写 0–100 的数值' : '';
  byId('yieldUnit').hidden = !hero.unit;
  const rawDisplay = cleanYieldRawText(f.yield_raw);
  const rawEl = byId('yieldRawDisplay');
  rawEl.textContent = rawDisplay; rawEl.classList.toggle('is-missing', rawDisplay === '—');
  byId('yieldRawInput').title = rawDisplay === '—' ? '未报告产率原文' : String(f.yield_raw || '');
  const scalarValues = { temperature_c: String(f.temperature_c ?? '').trim(), time_h: String(f.time_h ?? '').trim(), scale_mmol: String(f.scale_mmol ?? '').trim() };
  byId('tempUnit').hidden = scalarValues.temperature_c === '' || !scalarNumericText(scalarValues.temperature_c);
  byId('timeUnit').hidden = scalarValues.time_h === '' || !scalarNumericText(scalarValues.time_h);
  byId('scaleUnit').hidden = scalarValues.scale_mmol === '';
  for (const key of SCALAR_FIELDS) {
    const input = byId(FIELD_INPUT_ID[key]); const card = input ? input.closest('.cx-metric-scalar') : null;
    if (card) card.classList.toggle('is-empty', scalarValues[key] === '');
  }
  updateScalarPresetState();
  const ee = selectivityDisplay(f.ee, '%'); const dr = selectivityDisplay(f.dr, '');
  byId('eeDisplay').textContent = ee.text; byId('eeUnit').hidden = !ee.unit; byId('eeInput').title = String(f.ee || '');
  const drEl = byId('drDisplay'); drEl.textContent = dr.text;
  drEl.classList.toggle('is-long', dr.text.length > 7); drEl.classList.toggle('is-missing', dr.text === '—');
  byId('drInput').title = dr.text === '—' ? '未报告 dr' : String(f.dr || '');
  byId('eeDisplay').title = ee.text === '—' ? '未报告 ee' : String(f.ee || '');
  const selCard = drEl.closest('.cx-metric-selectivity');
  if (selCard) selCard.classList.toggle('has-long-dr', dr.text.length > 7);
}

function syncYieldFromRaw() {
  const form = state.form;
  const std = standardizeYield(form.yield_raw || '', form.yield_type || null, form.yield_scope || null);
  form.yield_value = std.yield_value === null || std.yield_value === undefined ? '' : formatNumber(std.yield_value);
  form.outcome = std.outcome || 'not_reported';
  if (!form.yield_scope && std.yield_scope) form.yield_scope = std.yield_scope;
  byId('yieldValueInput').value = form.yield_value;
  byId('outcomeSelect').value = form.outcome;
  byId('yieldScopeSelect').value = form.yield_scope || '';
}

function onFieldInput(event) {
  const target = event.target;
  if (!target || !target.name || !FORM_KEYS.includes(target.name) || state.writing || !state.form) return;
  const name = target.name;
  state.form[name] = target.value;
  state.touched.add(name);
  if (name === 'yield_raw' || name === 'yield_type' || name === 'yield_scope') {
    syncYieldFromRaw();
  } else if (name === 'yield_value') {
    const r = readFieldValue('yield_value', state.form);
    if (r.ok && r.value !== null) {
      const next = r.value === 0 ? 'zero_yield' : 'product';
      if (state.form.outcome !== next) {
        state.form.outcome = next;
        state.touched.add('outcome');
        byId('outcomeSelect').value = next;
      }
    }
  }
  refreshFormState();
}

function scalarNumericText(value) {
  return /^[+-]?(?:\d+\.?\d*|\.\d+)$/.test(String(value ?? '').trim());
}
function formatTemperatureValue(value) {
  const s = String(value ?? '').trim();
  if (!s) return '';
  return scalarNumericText(s) ? s + ' °C' : s;
}
function formatTimeValue(value) {
  const s = String(value ?? '').trim();
  if (!s) return '';
  return scalarNumericText(s) ? s + ' h' : s;
}
function formatScaleValue(value) {
  const s = String(value ?? '').trim();
  if (!s) return '';
  return scalarNumericText(s) ? s + ' mmol' : s;
}
function updateScalarPresetState() {
  if (!state.form) return;
  for (const btn of $$('.cx-preset-btn')) {
    const field = btn.dataset.presetField; const preset = String(btn.dataset.presetValue ?? '');
    const current = String(state.form[field] ?? '').trim();
    let active = current === preset;
    if (!active && current !== '' && scalarNumericText(current) && scalarNumericText(preset)) active = Number(current) === Number(preset);
    btn.classList.toggle('is-active', active);
    btn.setAttribute('aria-pressed', String(active));
  }
}

// ------------------------------------------------------- click-to-edit behaviour
function cloneDraftForm(form) {
  if (!form) return null;
  return { ...form, reagents: Array.isArray(form.reagents) ? form.reagents.slice() : [] };
}
function snapshotFieldEdit(name) {
  if (!state.form) return;
  state.fieldEditSnapshot = { name: name, form: cloneDraftForm(state.form), touched: new Set(state.touched) };
}
function focusFieldInput(name) {
  const input = byId(FIELD_INPUT_ID[name]); if (!input) return;
  try { input.focus(); if (input.select) input.select(); } catch { /* ignore */ }
}
function onFieldFocusIn(event) {
  const target = event.target;
  if (!(target instanceof Element)) return;
  const card = target.closest('.cx-metric');
  if (card) card.classList.add('is-editing');
  if (target.matches('input, textarea') && target.closest('#fieldsForm') && CLICK_EDIT_FIELDS.has(target.name)) snapshotFieldEdit(target.name);
}
function onFieldFocusOut(event) {
  const target = event.target;
  if (!(target instanceof Element)) return;
  const card = target.closest('.cx-metric'); if (!card) return;
  setTimeout(() => { if (!card.contains(document.activeElement)) card.classList.remove('is-editing'); }, 0);
}
function onFieldPointerDown(event) {
  const target = event.target;
  if (!(target instanceof Element)) return;
  const preset = target.closest('.cx-preset-btn');
  if (preset) { event.preventDefault(); return; }
  const input = target.closest('input, textarea');
  if (input && input.closest('#fieldsForm') && CLICK_EDIT_FIELDS.has(input.name) && document.activeElement !== input) input.dataset.selectOnClick = '1';
}
function onFieldClick(event) {
  const target = event.target;
  if (!(target instanceof Element)) return;
  const preset = target.closest('.cx-preset-btn');
  if (preset) {
    const field = preset.dataset.presetField; const value = preset.dataset.presetValue;
    if (field && value !== undefined) applyScalarPreset(field, value);
    return;
  }
  const input = target.closest('input');
  if (input && input.closest('#fieldsForm') && CLICK_EDIT_FIELDS.has(input.name)) {
    if (input.dataset.selectOnClick === '1') { delete input.dataset.selectOnClick; try { input.select(); } catch { /* ignore */ } }
    return;
  }
  const forLabel = target.closest('label[for]');
  if (forLabel && forLabel.closest('#fieldsForm')) {
    const linked = byId(forLabel.getAttribute('for'));
    if (linked && CLICK_EDIT_FIELDS.has(linked.name)) { event.preventDefault(); focusFieldInput(linked.name); return; }
  }
  if (target.closest('button, select, textarea, summary, details, a, option')) return;
  const scalar = target.closest('.cx-metric-scalar');
  if (scalar) {
    const field = scalar.dataset.field;
    if (field && FIELD_INPUT_ID[field]) { event.preventDefault(); focusFieldInput(field); }
  }
}
function commitFieldEdit(target) {
  if (!target) return false;
  const name = target.name;
  state.evalResult = evaluateForm();
  const err = state.evalResult.errors && state.evalResult.errors[name];
  if (err) { showToast('字段格式有误：' + err, 'error', 3200); try { target.focus(); } catch { /* ignore */ } return false; }
  if (SCALAR_FIELDS.includes(name)) {
    const parsed = readFieldValue(name, state.form);
    if (parsed.ok) { state.form[name] = parsed.value === null || parsed.value === undefined ? '' : String(parsed.value); target.value = state.form[name]; refreshFormState(); }
  }
  const card = target.closest('.cx-metric'); if (card) card.classList.remove('is-editing');
  state.fieldEditSnapshot = null;
  try { target.blur(); } catch { /* ignore */ }
  return true;
}
function revertFieldEdit(target) {
  const snap = state.fieldEditSnapshot;
  if (!snap || !state.form || snap.name !== target.name) { try { target.blur(); } catch { /* ignore */ } return; }
  state.form = cloneDraftForm(snap.form);
  state.touched = new Set(snap.touched);
  state.fieldEditSnapshot = null;
  state.conditionEdit = null;
  for (const card of $$('.cx-metric.is-editing')) card.classList.remove('is-editing');
  renderFields();
  setTimeout(() => { try { byId('currentId').focus({ preventScroll: true }); } catch { /* ignore */ } }, 0);
}
function onFieldKeydown(event) {
  const target = event.target;
  if (!(target instanceof Element) || target.tagName !== 'INPUT') return;
  if (!CLICK_EDIT_FIELDS.has(target.name)) return;
  if (event.isComposing) return;
  if (event.key === 'Enter') { event.preventDefault(); commitFieldEdit(target); return; }
  if (event.key === 'Escape') { event.preventDefault(); revertFieldEdit(target); return; }
  if (event.key === 'Tab' && !event.altKey && !event.ctrlKey && !event.metaKey && SCALAR_FIELDS.includes(target.name)) {
    const idx = SCALAR_FIELDS.indexOf(target.name);
    const nextName = SCALAR_FIELDS[idx + (event.shiftKey ? -1 : 1)];
    if (!nextName) return;
    event.preventDefault();
    const err = state.evalResult && state.evalResult.errors && state.evalResult.errors[target.name];
    if (err) { showToast('字段格式有误：' + err, 'error', 3000); try { target.focus(); } catch { /* ignore */ } return; }
    const next = byId(FIELD_INPUT_ID[nextName]);
    if (next) { try { next.focus(); next.select(); } catch { /* ignore */ } }
  }
}
function applyScalarPreset(field, value) {
  if (!state.detail || !state.form || state.writing || !SCALAR_FIELDS.includes(field)) return;
  const raw = String(value == null ? '' : value);
  state.form[field] = raw; state.touched.add(field);
  const input = byId(FIELD_INPUT_ID[field]);
  if (input) {
    input.value = raw;
    const card = input.closest('.cx-metric-scalar'); if (card) card.classList.add('is-editing');
    try { input.focus(); input.select(); } catch { /* ignore */ }
  }
  refreshFormState();
}


// ------------------------------------------------------- workbench list / filters
function paperRecordsFromList() {
  const map = new Map();
  for (const item of state.list) {
    const pid = item.paper_id || '';
    let rec = map.get(pid);
    if (!rec) { rec = { paper_id: pid, short: item.paper_short || shortPaper(pid), count: 0 }; map.set(pid, rec); }
    rec.count += 1;
  }
  return [...map.values()].sort((a, b) => (b.count - a.count) || a.paper_id.localeCompare(b.paper_id));
}

function assignWorkbench(resp) {
  const incoming = Array.isArray(resp && resp.reactions) ? resp.reactions : [];
  state.list = incoming.map((item) => ({ ...item, paper_short: item.paper_short || shortPaper(item.paper_id) }));
  state.papers = (Array.isArray(resp && resp.papers) && resp.papers.length ? resp.papers : paperRecordsFromList())
    .map((p) => ({ ...p, short: p.short || shortPaper(p.paper_id) }))
    .sort((a, b) => (b.count - a.count) || String(a.paper_id).localeCompare(String(b.paper_id)));
  renderPaperOptions();
}

function renderPaperOptions() {
  const sel = byId('paperFilter');
  const prev = state.paperFilter;
  sel.replaceChildren();
  const all = document.createElement('option');
  all.value = ''; all.textContent = '全部论文 (' + state.list.length + ')'; sel.appendChild(all);
  for (const p of state.papers) {
    const opt = document.createElement('option'); opt.value = p.paper_id;
    opt.textContent = p.short + ' (' + p.count + ')'; opt.title = p.paper_id;
    sel.appendChild(opt);
  }
  if (prev && state.papers.some((p) => p.paper_id === prev)) { sel.value = prev; state.paperFilter = prev; }
  else { sel.value = ''; state.paperFilter = ''; }
}

function statusMatch(item, filter) {
  if (filter === 'all') return true;
  if (filter === 'candidate') return item.candidate_status === 'candidate';
  if (filter === 'needs_review') return item.candidate_status === 'needs_review';
  if (filter === 'verified') return item.candidate_status === 'verified';
  if (filter === 'rejected') return item.candidate_status === 'rejected';
  if (filter === 'pending') return ['draft', 'needs_review', 'needs_fix'].includes(item.review_status);
  if (filter === 'flagged') return !!(item.has_flag ?? (Array.isArray(item.flags) && item.flags.length > 0));
  if (filter === 'missing') return !!(item.structure_missing ?? (item.structure_status && !['valid', 'needs_review'].includes(item.structure_status)));
  if (filter === 'confirmed') return item.review_status === 'human_confirmed';
  return true;
}

function recomputeFiltered() {
  const light=byId('p6Light')?.value, tier=byId('p6Tier')?.value;
  state.filtered = state.list.filter((item) => (!light || item.light===light) && (!tier || item.provenance_tier===tier) && (!state.paperFilter || item.paper_id === state.paperFilter) && statusMatch(item, state.statusFilter));
}

function renderFilters() {
  const sel = byId('paperFilter');
  sel.value = state.paperFilter || '';
  for (const btn of $$('#statusFilters .cx-filter-chip')) {
    const active = btn.dataset.status === state.statusFilter;
    btn.classList.toggle('is-active', active);
    btn.setAttribute('aria-pressed', String(active));
  }
  const base = state.list.filter((item) => !state.paperFilter || item.paper_id === state.paperFilter);
  const counts = {
    all: base.length,
    pending: base.filter((r) => statusMatch(r, 'pending')).length,
    flagged: base.filter((r) => statusMatch(r, 'flagged')).length,
    missing: base.filter((r) => statusMatch(r, 'missing')).length,
    confirmed: base.filter((r) => statusMatch(r, 'confirmed')).length,
  };
  for (const key of Object.keys(counts)) {
    const node = qs('[data-count="' + key + '"]', byId('statusFilters'));
    if (node) node.textContent = String(counts[key]);
  }
  byId('listSummary').textContent = '筛选 ' + state.filtered.length + ' / ' + state.list.length + ' 条';
  renderQueueList();
  updateActionButtons();
}

function progressFor(id) {
  if (!id) return '0 / ' + state.filtered.length;
  const idx = state.filtered.findIndex((r) => r.reaction_id === id);
  return (idx >= 0 ? idx + 1 : '–') + ' / ' + state.filtered.length;
}

// ------------------------------------------------------- embed panel helpers
function resolvePaperId(value) {
  const raw = String(value || '').trim();
  if (!raw) return '';
  const known = findPaperId(raw);
  if (known) return known;
  const low = raw.toLowerCase();
  if (/^w\d+$/.test(low)) {
    const byShort = state.papers.find((p) => String(p.short || '').toLowerCase() === low);
    if (byShort) return byShort.paper_id;
  }
  // A paper with zero reactions (e.g. W291) is absent from /api/workbench papers,
  // so keep the explicit id to drive the dedicated embed empty state.
  return raw;
}

function updateEmbedBar() {
  if (!EMBED_PANEL) return;
  const label = byId('embedPaperLabel');
  const progress = byId('embedProgress');
  const prev = byId('embedPrev');
  const next = byId('embedNext');
  if (!label) return;
  const pid = state.embedPaperId || state.paperFilter || (state.detail && state.detail.paper_id) || '';
  const count = state.filtered.length;
  label.textContent = (pid ? shortPaper(pid) : '全部文献') + ' · ' + count + ' 条反应';
  const paper = state.papers.find((p) => p.paper_id === pid);
  label.title = state.embedPaperTitle || (paper && (paper.paper_title || paper.title)) || pid || '当前文献';
  label.dataset.paperId = pid;
  label.dataset.count = String(count);
  if (progress) progress.textContent = progressFor(state.currentId);
  const idx = state.filtered.findIndex((r) => r.reaction_id === state.currentId);
  const ready = !!state.currentId && !state.loading && !state.writing;
  if (prev) prev.disabled = !ready || idx <= 0;
  if (next) next.disabled = !ready || idx < 0 || idx >= count - 1;
}

function notifyEmbedReady() {
  if (!EMBED_PANEL) return;
  try {
    window.parent.postMessage({
      type: 'chemex:ready',
      embed: 'panel',
      paperId: state.embedPaperId || state.paperFilter || null,
      reactionId: state.currentId || null,
      count: state.filtered.length,
    }, '*');
  } catch { /* host may be unavailable (sandboxed frame) */ }
}

async function loadPaper(paperId, { paperTitle = '' } = {}) {
  const pid = resolvePaperId(paperId);
  if (!pid) return false;
  if (!state.ready) {
    state.pendingEmbedPaper = { paperId: pid, paperTitle: String(paperTitle || '') };
    return true;
  }
  if (state.dirty) { const ok = await askLeaveIfDirty(); if (!ok) return false; }
  state.embedPaperId = pid;
  state.embedPaperTitle = String(paperTitle || '');
  state.paperFilter = pid;
  state.statusFilter = 'all';
  state.pendingEmbedPaper = null;
  recomputeFiltered();
  renderFilters();
  syncUrl({ replace: true });
  if (!state.filtered.length) {
    showEmptyState({
      title: '该文献暂无反应草稿',
      detail: '当前文献 ' + shortPaper(pid) + ' 尚无已抽取的反应草稿；可切换其他文献继续审核。',
      allowClear: false,
    });
    updateEmbedBar();
    return true;
  }
  const ok = await selectReaction(state.filtered[0].reaction_id, { force: true, push: false });
  updateEmbedBar();
  return ok;
}

async function onEmbedMessage(event) {
  if (!EMBED_PANEL) return;
  // Only the hosting parent window may steer the embedded panel.
  if (event.source !== window.parent) return;
  const data = event.data;
  if (!data || typeof data !== 'object') return;
  if (data.type === 'chemex:load-paper') {
    const pid = data.paperId || data.paper_id || '';
    if (!pid) return;
    const title = data.paperTitle || data.paper_title || '';
    if (!state.ready) { state.pendingEmbedPaper = { paperId: String(pid), paperTitle: String(title) }; return; }
    await loadPaper(String(pid), { paperTitle: String(title) });
  } else if (data.type === 'chemex:set-theme') {
    const theme = data.theme === 'dark' ? 'dark' : data.theme === 'light' ? 'light' : '';
    if (theme) applyTheme(theme, { persist: false });
  }
}

function renderQueueList() {
  const box = byId('queueList'); if (!box) return;
  box.replaceChildren();
  const meta = byId('queueMeta');
  if (meta) meta.textContent = state.filtered.length + ' 条反应' + (state.filtered.length !== state.list.length ? ' · 共 ' + state.list.length + ' 条' : '');
  if (!state.filtered.length) {
    const empty = document.createElement('div'); empty.className = 'cx-queue-empty';
    empty.textContent = '当前筛选下没有反应；试试重置筛选。';
    box.appendChild(empty);
    return;
  }
  for (const item of state.filtered) {
    const row = document.createElement('button');
    row.type = 'button'; row.className = 'cx-queue-item' + (item.reaction_id === state.currentId ? ' is-current' : '');
    row.dataset.reactionId = item.reaction_id;
    if (item.reaction_id === state.currentId) row.setAttribute('aria-current', 'true');
    row.title = (item.reaction_title || item.entry_label || item.reaction_id) + (item.flag_count ? ' · ' + item.flag_count + ' 项提取提示' : '');
    const rxn = document.createElement('span'); rxn.className = 'cx-queue-rxn'; rxn.textContent = item.reaction_id;
    const paper = document.createElement('span'); paper.className = 'cx-queue-paper-tag'; paper.textContent = item.paper_short || shortPaper(item.paper_id);
    const title = document.createElement('span'); title.className = 'cx-queue-title'; title.textContent = item.reaction_title || item.entry_label || '—';
    const tail = document.createElement('span'); tail.className = 'cx-queue-tail';
    const amount = document.createElement('span'); amount.className = 'cx-queue-yield'; amount.textContent = cleanYieldRawText(item.yield_raw);
    const stateLabel = document.createElement('span');
    let stateClass = '';
    if (item.review_status === 'human_confirmed') stateClass = ' is-confirmed';
    else if (item.state_kind === 'machine_edit') stateClass = ' is-revised';
    else if (item.state_kind === 'human_draft') stateClass = ' is-human';
    else if (item.review_status === 'needs_fix') stateClass = ' is-fix';
    else if (item.review_status === 'rejected') stateClass = ' is-rejected';
    stateLabel.className = 'cx-queue-state' + stateClass;
    stateLabel.textContent = STATE_VISIBLE_LABELS[item.state_kind] || '待审';
    tail.append(amount, stateLabel);
    row.append(rxn, paper, title, tail);
    box.appendChild(row);
  }
}

function openQueueDialog() {
  if (state.loading) return;
  renderQueueList();
  if (!byId('queueDialog').open) { byId('queueBtn').setAttribute('aria-expanded', 'true'); byId('queueDialog').showModal(); }
  setTimeout(() => {
    const current = qs('#queueList .cx-queue-item.is-current');
    if (current) current.scrollIntoView({ block: 'nearest' });
  }, 30);
}

function openMoreDialog() {
  if (!state.detail || state.loading || state.writing) return;
  closeTracePopover(); closeRolePopover(false);
  updateActionButtons();
  const menuId = byId('menuReactionId'); if (menuId) menuId.textContent = state.currentId || '—';
  if (!byId('moreDialog').open) { byId('moreBtn').setAttribute('aria-expanded', 'true'); byId('moreDialog').showModal(); }
}

function currentPaperId() {
  if (state.detail && state.detail.paper_id) return state.detail.paper_id;
  const item = state.list.find((r) => r.reaction_id === state.currentId);
  return item ? item.paper_id : state.paperFilter;
}

function renderHeader() {
  const id = state.currentId;
  const d = state.detail;
  byId('currentId').textContent = id || '—';
  const item = d ? (state.list.find((r) => r.reaction_id === id) || state.currentList) : state.currentList;
  const pid = d ? d.paper_id : (item ? item.paper_id : state.paperFilter);
  const short = d ? (d.paper_short || shortPaper(d.paper_id)) : (item ? (item.paper_short || shortPaper(item.paper_id)) : (pid ? shortPaper(pid) : '—'));
  byId('paperShort').textContent = short;
  byId('paperShort').title = pid || '';
  byId('progressText').textContent = progressFor(id);
  const kind = d ? d.state_kind : (item ? item.state_kind : 'machine_draft');
  const label = d ? d.state_label : (item ? item.state_label : '');
  const pill = byId('statusPill');
  if (REVIEW_MODE) {
    const cand = (state.review && state.review.candidate_status) || (item && item.candidate_status) || 'candidate';
    const statusKind = cand === 'verified' ? 'human_confirmed' : cand;
    const candLabel = CANDIDATE_STATUS_LABELS[cand] || '候选待审';
    pill.className = 'cx-status-pill cx-status-' + statusKind;
    pill.textContent = candLabel;
    pill.title = '候选状态：' + candLabel + ' · revision ' + (state.revision ?? 0);
    pill.setAttribute('aria-label', '候选状态：' + candLabel);
  } else {
    pill.className = 'cx-status-pill' + (kind ? ' cx-status-' + kind : '');
    pill.textContent = STATE_VISIBLE_LABELS[kind] || '待审';
    pill.title = label || STATE_VISIBLE_LABELS[kind] || '';
    pill.setAttribute('aria-label', '审核状态：' + (label || STATE_VISIBLE_LABELS[kind] || '待审'));
  }
  renderFlags();
  renderRoleTag();
  updateActionButtons();
  renderQueueList();
  if (REVIEW_MODE) renderReviewQueue();
}

function renderLoadingState(id) {
  const item = state.list.find((r) => r.reaction_id === id);
  byId('currentId').textContent = id || '—';
  byId('paperShort').textContent = item ? item.paper_short || shortPaper(item.paper_id) : '—';
  byId('paperShort').title = item ? item.paper_id : '';
  byId('progressText').textContent = progressFor(id);
  const pill = byId('statusPill'); pill.className = 'cx-status-pill'; pill.textContent = '载入中'; pill.title = '正在载入…'; pill.setAttribute('aria-label', '审核状态：正在载入');
  closeTracePopover();
  byId('traceBtn').disabled = true; byId('traceDot').hidden = true;
  byId('roleTag').hidden = true; byId('roleTag').disabled = true;
  byId('dirtyIndicator').hidden = true;
  byId('reviewLoading').hidden = false;
  byId('reviewLoadingTitle').textContent = '正在载入 ' + (id || '反应') + '…';
  byId('emptyReview').hidden = true;
  byId('reviewBody').hidden = true;
  updateActionButtons();
  renderQueueList();
}

function showEmptyState({ title = '没有符合条件的反应', detail = '请调整论文或状态筛选。', allowClear = true } = {}) {
  state.loadSeq += 1;
  state.loading = false; state.currentId = null; state.detail = null; state.currentList = null; state.form = null; state.baseline = null; state.baselineForm = null;
  state.touched = new Set(); state.structure = null; state.flags = []; state.dirty = false; state.evidenceActiveId = null; state.evalResult = { changes: {}, errors: {}, values: {} };
  if (EMBED_PANEL && state.paperFilter) state.embedPaperId = state.paperFilter;
  if (pane) pane.clear(title);
  byId('reviewBody').hidden = true; byId('reviewLoading').hidden = true;
  byId('emptyReview').hidden = false; byId('emptyReviewTitle').textContent = title; byId('emptyReviewDetail').textContent = detail;
  // Embed panel never offers "clear filters back to the full library".
  byId('clearFilters').hidden = !allowClear || EMBED_PANEL;
  byId('currentId').textContent = '—'; byId('paperShort').textContent = state.paperFilter ? shortPaper(state.paperFilter) : '—';
  byId('statusPill').className = 'cx-status-pill'; byId('statusPill').textContent = '无匹配'; byId('statusPill').title = '当前筛选无匹配'; byId('statusPill').setAttribute('aria-label', '审核状态：当前筛选无匹配');
  closeTracePopover();
  byId('traceBtn').disabled = true; byId('traceDot').hidden = true;
  byId('roleTag').hidden = true; byId('roleTag').disabled = true;
  byId('dirtyIndicator').hidden = true;
  updateActionButtons();
  renderQueueList();
  syncUrl({ replace: true });
}

// ------------------------------------------------------- structure SVG
function decodeSvgDataUrl(src) {
  if (typeof src !== 'string') return null;
  const trimmed = src.trim();
  if (!trimmed) return null;
  if (trimmed.startsWith('<svg') || trimmed.startsWith('<?xml')) return trimmed;
  if (!trimmed.startsWith('data:')) return null;
  const comma = trimmed.indexOf(',');
  if (comma < 0) return null;
  const meta = trimmed.slice(0, comma); const data = trimmed.slice(comma + 1);
  try {
    if (meta.toLowerCase().includes(';base64')) {
      const bin = atob(data); const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i += 1) bytes[i] = bin.charCodeAt(i);
      return new TextDecoder('utf-8').decode(bytes);
    }
    return decodeURIComponent(data);
  } catch { return null; }
}

function cropSvgElement(raw) {
  if (!raw) return null;
  let text = String(raw).trim().replace(/^<\?xml[^>]*\?>\s*/i, '');
  if (!text) return null;
  let parsed;
  try { parsed = new DOMParser().parseFromString(text, 'image/svg+xml'); } catch { return null; }
  const root = parsed && parsed.documentElement;
  if (!root || root.localName !== 'svg' || parsed.querySelector('parsererror')) return null;
  const boxRaw = (root.getAttribute('viewBox') || '').trim().split(/[\s,]+/).map(Number);
  let vbW = boxRaw.length === 4 && boxRaw.every(Number.isFinite) ? boxRaw[2] : Number.parseFloat(root.getAttribute('width') || '0');
  let vbH = boxRaw.length === 4 && boxRaw.every(Number.isFinite) ? boxRaw[3] : Number.parseFloat(root.getAttribute('height') || '0');
  for (const node of [root, ...root.querySelectorAll('*')]) {
    if (node.localName === 'script' || node.localName === 'foreignObject') { node.remove(); continue; }
    for (const attr of Array.from(node.attributes || [])) {
      if (/^on/i.test(attr.name)) node.removeAttribute(attr.name);
      else if ((attr.name === 'href' || attr.name === 'xlink:href') && !String(attr.value).trim().startsWith('#')) node.removeAttribute(attr.name);
    }
  }
  for (const rect of Array.from(root.querySelectorAll('rect'))) {
    const w = Number.parseFloat(rect.getAttribute('width') || '0');
    const h = Number.parseFloat(rect.getAttribute('height') || '0');
    const style = String(rect.getAttribute('style') || '').toLowerCase();
    const fill = String(rect.getAttribute('fill') || '').toLowerCase();
    const white = style.includes('fill:#ffffff') || style.includes('fill:#fff') || fill === '#ffffff' || fill === '#fff' || fill === 'white';
    if (white && vbW > 0 && vbH > 0 && w >= vbW * 0.95 && h >= vbH * 0.95) rect.remove();
  }
  const host = document.createElement('div');
  host.setAttribute('aria-hidden', 'true');
  host.style.cssText = 'position:fixed;left:-10000px;top:0;width:1200px;height:800px;visibility:hidden;pointer-events:none;overflow:visible;';
  document.body.appendChild(host);
  let node;
  try { node = document.importNode(root, true); host.appendChild(node); } catch { host.remove(); return null; }
  if (!node.getAttribute('width')) node.setAttribute('width', String(vbW || 720));
  if (!node.getAttribute('height')) node.setAttribute('height', String(vbH || 240));
  let box = null;
  try { box = node.getBBox(); } catch { box = null; }
  node.remove(); host.remove();
  if (box && Number.isFinite(box.x) && Number.isFinite(box.y) && box.width > 0 && box.height > 0) {
    const pad = Math.max(2, Math.min(box.width, box.height) * 0.04);
    node.setAttribute('viewBox', (box.x - pad) + ' ' + (box.y - pad) + ' ' + (box.width + 2 * pad) + ' ' + (box.height + 2 * pad));
  }
  node.removeAttribute('width'); node.removeAttribute('height');
  node.setAttribute('preserveAspectRatio', 'xMidYMid meet');
  node.style.width = '100%'; node.style.height = '100%'; node.style.maxWidth = '100%'; node.style.maxHeight = '100%'; node.style.display = 'block';
  return node;
}

function currentRawSvg() {
  if (!state.structure) return null;
  if (state.structure.previewSvg) return state.structure.previewSvg;
  return decodeSvgDataUrl(state.structure.sourceSvg);
}

const STRUCTURE_BADGES = {
  valid: ['is-valid', '结构完整'],
  needs_review: ['is-partial', '结构待复核'],
  partial: ['is-partial', '部分结构'],
  invalid: ['is-invalid', '结构无效'],
  unresolved: ['is-unresolved', '结构待补充'],
};

function applySchemeZoom() {
  const z = state.schemeZoom || 1;
  const stage = byId('schemeStage');
  if (z > 1) { stage.style.width = (z * 100) + '%'; stage.style.height = (z * 100) + '%'; stage.style.flex = '0 0 auto'; }
  else { stage.style.width = '100%'; stage.style.height = '100%'; stage.style.flex = '0 0 auto'; }
  const wrap = stage.querySelector('.cx-scheme-svg-wrap');
  if (wrap) {
    const pct = z <= 1 ? z * 100 : 100;
    wrap.style.width = pct + '%'; wrap.style.height = pct + '%';
  }
  const hint = byId('schemeZoomHint');
  if (hint) hint.textContent = '缩放 ' + Math.round(z * 100) + '% · 滚轮缩放 · 点击放大';
}

function renderScheme() {
  const st = state.structure;
  if (!st) return;
  const area = byId('schemeArea');
  const badge = byId('structureBadge'); const flag = byId('schemePreviewFlag');
  const badgeInfo = STRUCTURE_BADGES[st.status] || STRUCTURE_BADGES.unresolved;
  const badgeCls = badgeInfo[0]; const badgeText = badgeInfo[1];
  badge.className = 'cx-structure-badge ' + badgeCls; badge.textContent = badgeText;
  flag.hidden = !st.dirty;
  const raw = currentRawSvg();
  const unresolved = byId('unresolvedCard'); const empty = byId('schemeEmpty'); const canvas = byId('schemeCanvas'); const stage = byId('schemeStage');
  const unresolvedHelper = byId('unresolvedHelper');
  state.currentSchemeSvg = null;
  if (!raw) {
    area.classList.add('is-unresolved');
    if (unresolvedHelper) unresolvedHelper.hidden = false;
    badge.hidden = true; flag.hidden = true;
    stage.replaceChildren();
    unresolved.hidden = false;
    unresolved.querySelector('strong').textContent = structureStatusText(st.status);
    const detail = unresolved.querySelector('.cx-unresolved-copy span');
    if (detail) detail.textContent = st.status === 'invalid' ? '当前结构未通过校验，请重绘或补全' : st.status === 'partial' ? '反应物或产物尚未完整解析，请补充' : '尚未解析出可用的反应结构';
    empty.hidden = true;
    byId('schemeZoomHint').hidden = true;
    canvas.style.cursor = 'default';
    return;
  }
  area.classList.remove('is-unresolved');
  if (unresolvedHelper) unresolvedHelper.hidden = true;
  unresolved.hidden = true;
  empty.hidden = true;
  byId('schemeZoomHint').hidden = false;
  badge.hidden = !(st.status && st.status !== 'valid' && !st.previewSvg);
  let node = null;
  try { node = cropSvgElement(raw); } catch (err) { console.warn('[chemex] SVG crop failed', err); node = null; }
  if (!node) {
    stage.replaceChildren();
    empty.hidden = false;
    empty.textContent = '当前结构 SVG 无法显示；请用 SMILES / Ketcher 重绘。';
    byId('schemeZoomHint').hidden = true;
    canvas.style.cursor = 'default';
    return;
  }
  const wrap = document.createElement('div'); wrap.className = 'cx-scheme-svg-wrap'; wrap.appendChild(node);
  stage.replaceChildren(wrap);
  state.currentSchemeSvg = node;
  canvas.style.cursor = 'zoom-in';
  applySchemeZoom();
}

function applyLightboxZoom() {
  const z = state.lightboxZoom || 1;
  const holder = byId('schemeLightboxSvg');
  const svg = holder.querySelector('svg');
  if (svg) {
    svg.style.width = (z * 100) + '%'; svg.style.height = (z * 100) + '%'; svg.style.maxWidth = 'none'; svg.style.maxHeight = 'none';
    holder.style.justifyContent = z > 1 ? 'flex-start' : 'center';
    holder.style.alignItems = z > 1 ? 'flex-start' : 'center';
  }
  byId('schemeLightboxZoomLabel').textContent = Math.round(z * 100) + '%';
}

function openSchemeLightbox() {
  if (!state.currentSchemeSvg) return;
  const holder = byId('schemeLightboxSvg');
  holder.replaceChildren(state.currentSchemeSvg.cloneNode(true));
  byId('schemeLightboxEmpty').hidden = true;
  state.lightboxZoom = 1; applyLightboxZoom();
  if (!byId('schemeDialog').open) byId('schemeDialog').showModal();
}

// ------------------------------------------------------- filters and routing
function syncUrl({ push = false, replace = false } = {}) {
  const params = new URLSearchParams();
  if (REVIEW_MODE) params.set('review', '1');
  if (EMBED_PANEL) {
    // Preserve unrelated host parameters (e.g. theme) while keeping embed=panel pinned.
    try {
      for (const [key, value] of new URLSearchParams(location.search)) {
        if (key !== 'embed' && !['rxn', 'paper', 'pf', 'paper_filter', 'st', 'status'].includes(key)) params.set(key, value);
      }
    } catch { /* ignore */ }
  }
  if (state.paperFilter) params.set('pf', state.paperFilter);
  if (state.statusFilter && state.statusFilter !== 'all') params.set('st', state.statusFilter);
  if (state.currentId) {
    const item = state.list.find((r) => r.reaction_id === state.currentId);
    const paper = (state.detail && state.detail.paper_id) || (item && item.paper_id) || state.paperFilter;
    if (paper) params.set('paper', paper);
    params.set('rxn', state.currentId);
  } else if (state.paperFilter) {
    params.set('paper', state.paperFilter);
  }
  if (EMBED_PANEL) params.set('embed', 'panel');
  const query = params.toString();
  const url = location.pathname + (query ? '?' + query : '') + location.hash;
  try { history[push ? 'pushState' : 'replaceState']({ chemex: true }, '', url); } catch { /* history can be unavailable in tests */ }
}

function findPaperId(value) {
  const target = String(value || '').trim().toLowerCase();
  if (!target) return '';
  const p = state.papers.find((paper) => String(paper.paper_id).toLowerCase() === target || String(paper.short).toLowerCase() === target);
  return p ? p.paper_id : '';
}

function parseRoute() {
  const sp = new URLSearchParams(location.search);
  const rxn = sp.get('rxn') || '';
  const paperParam = sp.get('paper') || '';
  const pfRaw = sp.get('pf') || sp.get('paper_filter') || '';
  const stRaw = sp.get('st') || sp.get('status') || 'all';
  let paperFilter = pfRaw ? findPaperId(pfRaw) : '';
  if (!pfRaw && paperParam && !rxn) paperFilter = findPaperId(paperParam) || '';
  const rawPaper = String(paperParam || pfRaw || '').trim();
  return { rxn, paperFilter, statusFilter: VALID_STATUS_FILTERS.has(stRaw) ? stRaw : 'all', rawPaper };
}

async function applyRouteFromUrl({ initial = false } = {}) {
  const route = parseRoute();
  if (EMBED_PANEL) {
    // Embed panel accepts an explicit paper id even when that paper has zero
    // reactions (e.g. W291) so it can show its dedicated empty state instead of
    // falling back to the full library. With no paper in the URL, default to
    // W440 so a bare ?embed=panel opens on the workspace's active paper.
    if (!route.paperFilter && route.rawPaper) route.paperFilter = route.rawPaper;
    if (!route.paperFilter && !route.rxn) {
      const def = state.embedPaperId || findPaperId(EMBED_DEFAULT_PAPER) || (state.papers[0] ? state.papers[0].paper_id : '');
      if (def) route.paperFilter = def;
    }
    if (route.paperFilter) state.embedPaperId = route.paperFilter;
  }
  state.paperFilter = route.paperFilter; state.statusFilter = route.statusFilter;
  recomputeFiltered(); renderFilters();
  let target = route.rxn && state.list.some((r) => r.reaction_id === route.rxn) ? route.rxn : '';
  if (target && !state.filtered.some((r) => r.reaction_id === target)) {
    if (EMBED_PANEL) {
      const item = state.list.find((r) => r.reaction_id === target);
      if (item) { state.paperFilter = item.paper_id; state.embedPaperId = item.paper_id; }
      state.statusFilter = 'all'; recomputeFiltered(); renderFilters();
    } else {
      state.paperFilter = ''; state.statusFilter = 'all'; recomputeFiltered(); renderFilters();
    }
  }
  if (EMBED_PANEL && target && !state.paperFilter) {
    const item = state.list.find((r) => r.reaction_id === target);
    if (item) { state.paperFilter = item.paper_id; state.embedPaperId = item.paper_id; state.statusFilter = 'all'; recomputeFiltered(); renderFilters(); }
  }
  if (!target) target = state.filtered[0] ? state.filtered[0].reaction_id : '';
  if (target) {
    await selectReaction(target, { force: true, push: false, initial, silentUrl: true });
    if (initial || EMBED_PANEL) syncUrl({ replace: true });
  } else if (EMBED_PANEL && state.paperFilter) {
    showEmptyState({ title: '该文献暂无反应草稿', detail: '当前文献 ' + shortPaper(state.paperFilter) + ' 尚无已抽取的反应草稿；可切换其他文献继续审核。', allowClear: false });
  } else {
    showEmptyState({ title: '没有符合条件的反应', detail: '当前论文 / 状态筛选下没有反应；请调整筛选。', allowClear: true });
  }
}

async function refreshCurrentDetail() {
  const id = state.currentId;
  if (!id) return;
  const active = state.evidenceActiveId;
  const detail = await api(reactionDetailPath(id));
  if (state.currentId !== id) return;
  hydrateDetail(detail, { preserveEvidenceId: active });
  syncUrl({ replace: true });
}

function hydrateDetail(detail, { preserveEvidenceId = null } = {}) {
  state.detail = detail; state.currentId = detail.reaction_id; state.revision = detail.revision;
  state.review = REVIEW_MODE ? (detail.review_p6c || null) : null;
  state.reviewLiveCheck = null; state.reviewLiveSeq += 1;
  state.loading = false; state.loadError = null;
  const payload = detail.payload || {};
  state.form = formFromPayload(payload); state.baselineForm = { ...state.form }; state.baseline = typedBaseline(payload);
  state.touched = new Set();
  state.fieldEditSnapshot = null; state.conditionEdit = null; state.tracePinned = false;
  state.evalResult = { changes: {}, errors: {}, values: {} };
  state.flags = Array.isArray(detail.flags) ? detail.flags.slice() : (Array.isArray(payload.flags) ? payload.flags.slice() : []);
  state.anchors = computeAnchors(detail.evidence || []);
  const st = payload.structure || {};
  const smiles = structureSmiles(st);
  state.structure = {
    reactionSmiles: smiles, baselineSmiles: smiles,
    status: detail.structure_status || st.structure_status || 'unresolved',
    sourceSvg: detail.structure_image || null, previewSvg: null, dirty: false,
  };
  state.schemeZoom = 1; state.currentSchemeSvg = null; state.lightboxZoom = 1;
  const evidence = detail.evidence || [];
  const keep = preserveEvidenceId !== null && evidence.some((ev) => String(ev.evidence_id) === String(preserveEvidenceId));
  state.evidenceActiveId = keep ? String(preserveEvidenceId) : primaryEvidenceId(detail);
  state.currentList = state.list.find((r) => r.reaction_id === detail.reaction_id) || null;
  state.dirty = false;
  closeTracePopover(); closeRolePopover(false);
  renderCurrent();
  byId('reviewLoading').hidden = true; byId('emptyReview').hidden = true; byId('reviewBody').hidden = false;
  updateActionButtons();
}

function primaryEvidenceId(detail) {
  const list = (detail && detail.evidence) || [];
  const ev = list.find((e) => /yield|conditions/i.test(String(e.field_path || ''))) || list[0] || null;
  return ev ? String(ev.evidence_id) : null;
}

function computeAnchors(evidence) {
  const a = { yield: false, conditions: false, selectivity: false, role: false };
  for (const ev of evidence || []) {
    const p = String(ev.field_path || '').toLowerCase();
    if (p.includes('yield')) a.yield = true;
    if (/condition|solvent|temperature|reagent|time_h/.test(p)) a.conditions = true;
    if (/selectivity|\bee\b|\.ee|\bdr\b|\.dr/.test(p)) a.selectivity = true;
    if (p.includes('role')) a.role = true;
  }
  return a;
}

function renderCurrent() {
  renderHeader();
  renderScheme();
  renderFields();
  renderFlags();
  refreshFormState();
  if (REVIEW_MODE) renderReviewPanels();
}

async function selectReaction(id, { push = true, force = false, initial = false, silentUrl = false } = {}) {
  if (state.writing) return false;
  const targetId = String(id || '');
  if (!targetId) return false;
  if (!state.list.some((r) => r.reaction_id === targetId)) { showToast('找不到反应编号：' + targetId, 'error'); return false; }
  if (!force && state.currentId === targetId && state.detail) return true;
  if (!force && state.dirty) { const ok = await askLeaveIfDirty(); if (!ok) return false; }
  if (!state.filtered.some((r) => r.reaction_id === targetId)) {
    if (EMBED_PANEL) {
      // Never widen the embed panel to the whole library: keep the target's own paper queue.
      const item = state.list.find((r) => r.reaction_id === targetId);
      if (item) { state.paperFilter = item.paper_id; state.embedPaperId = item.paper_id; }
      state.statusFilter = 'all'; recomputeFiltered(); renderFilters();
    } else {
      state.paperFilter = ''; state.statusFilter = 'all'; recomputeFiltered(); renderFilters();
    }
  }
  const seq = ++state.loadSeq;
  state.currentId = targetId; state.detail = null; state.currentList = state.list.find((r) => r.reaction_id === targetId) || null;
  state.form = null; state.baseline = null; state.baselineForm = null; state.touched = new Set(); state.structure = null; state.flags = []; state.evidenceActiveId = null;
  state.fieldEditSnapshot = null; state.conditionEdit = null; state.tracePinned = false;
  state.dirty = false; state.loading = true; state.loadError = null;
  renderLoadingState(targetId);
  if (pane) pane.prepareReaction(targetId);
  if (push && !silentUrl) syncUrl({ push: true });
  try {
    const detail = await api(reactionDetailPath(targetId));
    if (seq !== state.loadSeq) return false;
    hydrateDetail(detail);
    if (pane) await pane.setReaction(detail);
    if (seq !== state.loadSeq) return false;
    if (!silentUrl) syncUrl({ replace: true });
    return true;
  } catch (err) {
    if (seq !== state.loadSeq) return false;
    state.loading = false; state.lastError = err && err.message ? err.message : String(err);
    showEmptyState({ title: '无法载入反应 ' + targetId, detail: '读取 /api/reaction 失败：' + (err && err.message ? err.message : err) + ' 请检查本机服务。', allowClear: true });
    showToast('载入失败：' + (err && err.message ? err.message : err), 'error', 5000);
    return false;
  }
}

function navigateReaction(delta) {
  if (state.writing) return;
  if (!state.filtered.length) return;
  if (!state.currentId) { void selectReaction(state.filtered[0].reaction_id); return; }
  const idx = state.filtered.findIndex((r) => r.reaction_id === state.currentId);
  if (idx < 0) { void selectReaction(state.filtered[0].reaction_id); return; }
  const next = idx + delta;
  if (next < 0) { showToast('已是当前筛选的第一条反应', 'info', 1800); return; }
  if (next >= state.filtered.length) { showToast('已是当前筛选的最后一条反应', 'info', 1800); return; }
  void selectReaction(state.filtered[next].reaction_id, { push: true });
}

async function changePaperFilter(value) {
  if (state.writing || state.loading) { renderFilters(); return; }
  if (EMBED_PANEL) {
    const nextVal = value && state.papers.some((p) => p.paper_id === value) ? value : '';
    if (!nextVal || nextVal === state.paperFilter) { renderFilters(); return; }
    await loadPaper(nextVal);
    return;
  }
  const newVal = value && state.papers.some((p) => p.paper_id === value) ? value : '';
  if (newVal === state.paperFilter) return;
  const old = state.paperFilter;
  state.paperFilter = newVal; recomputeFiltered();
  const currentStill = !!(state.currentId && state.detail && state.filtered.some((r) => r.reaction_id === state.currentId));
  if (!currentStill && state.dirty) {
    const ok = await askLeaveIfDirty();
    if (!ok) { state.paperFilter = old; recomputeFiltered(); renderFilters(); return; }
  }
  renderFilters();
  if (!state.filtered.length) { showEmptyState({ title: '没有符合条件的反应', detail: '当前论文 / 状态筛选下没有反应；请调整筛选。' }); return; }
  if (currentStill) { renderHeader(); syncUrl({ push: true }); return; }
  await selectReaction(state.filtered[0].reaction_id, { force: true, push: true });
}

async function changeStatusFilter(status) {
  if (EMBED_PANEL) { renderFilters(); return; }
  if (!VALID_STATUS_FILTERS.has(status) || status === state.statusFilter || state.writing || state.loading) return;
  const old = state.statusFilter;
  state.statusFilter = status; recomputeFiltered();
  const currentStill = !!(state.currentId && state.detail && state.filtered.some((r) => r.reaction_id === state.currentId));
  if (!currentStill && state.dirty) {
    const ok = await askLeaveIfDirty();
    if (!ok) { state.statusFilter = old; recomputeFiltered(); renderFilters(); return; }
  }
  renderFilters();
  if (!state.filtered.length) { showEmptyState({ title: '没有符合条件的反应', detail: '当前论文 / 状态筛选下没有反应；请调整筛选。' }); return; }
  if (currentStill) { renderHeader(); syncUrl({ push: true }); return; }
  await selectReaction(state.filtered[0].reaction_id, { force: true, push: true });
}

async function clearAllFilters() {
  if (state.writing || state.loading) return;
  if (EMBED_PANEL) {
    state.statusFilter = 'all'; recomputeFiltered(); renderFilters();
    if (state.currentId && state.detail && state.filtered.some((r) => r.reaction_id === state.currentId)) { renderHeader(); syncUrl({ push: true }); return; }
    if (state.filtered.length) { await selectReaction(state.filtered[0].reaction_id, { force: true, push: true }); return; }
    showEmptyState({ title: '该文献暂无反应草稿', detail: '当前文献 ' + (state.paperFilter ? shortPaper(state.paperFilter) : '—') + ' 尚无已抽取的反应草稿；可切换其他文献继续审核。', allowClear: false });
    return;
  }
  state.paperFilter = ''; state.statusFilter = 'all'; recomputeFiltered(); renderFilters();
  if (state.currentId && state.detail && state.filtered.some((r) => r.reaction_id === state.currentId)) {
    renderHeader(); syncUrl({ push: true }); return;
  }
  if (state.filtered.length) await selectReaction(state.filtered[0].reaction_id, { force: true, push: true });
  else showEmptyState({ title: '没有可审核的反应', detail: '当前库中没有 reaction 记录。', allowClear: false });
}

// ------------------------------------------------------- provenance popover
function updateTraceButton() {
  const btn = byId('traceBtn'); if (!btn) return;
  const flags = state.flags || [];
  const has = !!(state.detail && state.form);
  btn.disabled = !has;
  btn.classList.toggle('has-flags', !!(has && flags.length));
  const dot = byId('traceDot'); if (dot) dot.hidden = !(has && flags.length);
  btn.setAttribute('aria-label', has ? (flags.length ? '提取溯源：' + flags.length + ' 项提示' : '提取溯源') : '提取溯源');
  btn.title = has ? '查看提取提示与机器备注' + (flags.length ? '（' + flags.length + ' 项提示）' : '') : '查看提取溯源';
}
function renderFlags() {
  updateTraceButton();
  const pop = byId('tracePopover');
  if (pop && !pop.hidden) renderTracePopover();
}
function renderTracePopover() {
  const body = byId('traceBody'); if (!body) return;
  const d = state.detail || {};
  const flags = state.flags || [];
  const machine = String((d.machine_payload && d.machine_payload.notes) || '').trim();
  const payload = d.payload || {};
  const condNotes = String((payload.conditions && payload.conditions.notes) || '').trim();
  body.replaceChildren();
  const head = document.createElement('div'); head.className = 'cx-pop-head';
  const headCopy = document.createElement('div'); headCopy.className = 'cx-pop-head-copy';
  const kicker = document.createElement('span'); kicker.className = 'cx-pop-kicker'; kicker.textContent = 'PROVENANCE';
  const title = document.createElement('strong'); title.className = 'cx-pop-title'; title.textContent = '提取溯源';
  headCopy.append(kicker, title);
  const close = document.createElement('button'); close.type = 'button'; close.id = 'traceCloseBtn'; close.className = 'cx-pop-close'; close.setAttribute('aria-label', '关闭提取溯源'); close.textContent = '×';
  head.append(headCopy, close);
  body.appendChild(head);

  const flagSec = document.createElement('section'); flagSec.className = 'cx-trace-section';
  const flagHead = document.createElement('div'); flagHead.className = 'cx-trace-section-head';
  const flagTitle = document.createElement('h3'); flagTitle.className = 'cx-trace-section-title'; flagTitle.textContent = '异常与校验提示';
  const flagCount = document.createElement('span'); flagCount.className = 'cx-trace-count'; flagCount.textContent = flags.length ? flags.length + ' 项' : '无';
  flagHead.append(flagTitle, flagCount); flagSec.appendChild(flagHead);
  const flagList = document.createElement('ul'); flagList.id = 'traceFlags'; flagList.className = 'cx-trace-flags';
  if (flags.length) {
    for (const code of flags) {
      const li = document.createElement('li'); li.className = 'cx-trace-flag';
      const c = document.createElement('code'); c.className = 'cx-trace-flag-code'; c.textContent = code;
      const p = document.createElement('p'); p.className = 'cx-trace-flag-desc'; p.textContent = flagDescription(code);
      li.append(c, p); flagList.appendChild(li);
    }
  } else {
    const li = document.createElement('li'); li.className = 'cx-trace-flag is-empty'; const p = document.createElement('p'); p.className = 'cx-trace-flag-desc'; p.textContent = '当前没有待核对的提取提示。'; li.appendChild(p); flagList.appendChild(li);
  }
  flagSec.appendChild(flagList); body.appendChild(flagSec);

  const machineSec = document.createElement('section'); machineSec.className = 'cx-trace-section';
  const machineTitle = document.createElement('h3'); machineTitle.className = 'cx-trace-section-title'; machineTitle.textContent = '机器提取备注';
  const machineP = document.createElement('p'); machineP.id = 'traceMachineNotes'; machineP.className = 'cx-trace-note' + (machine ? '' : ' is-empty');
  machineP.textContent = machine || '无机器提取备注。';
  machineSec.append(machineTitle, machineP); body.appendChild(machineSec);

  const condSec = document.createElement('section'); condSec.className = 'cx-trace-section';
  const condTitle = document.createElement('h3'); condTitle.className = 'cx-trace-section-title'; condTitle.textContent = '通用条件备注';
  const condP = document.createElement('p'); condP.id = 'traceConditionNotes'; condP.className = 'cx-trace-note' + (condNotes ? '' : ' is-empty');
  condP.textContent = condNotes || '无通用条件备注。';
  condSec.append(condTitle, condP); body.appendChild(condSec);

  const foot = document.createElement('div'); foot.className = 'cx-pop-foot';
  const edit = document.createElement('button'); edit.type = 'button'; edit.id = 'traceEditNotesBtn'; edit.className = 'cx-pop-link'; edit.textContent = '编辑审核备注…'; edit.title = '打开人工审核备注';
  const hint = document.createElement('span'); hint.className = 'cx-pop-foot-hint'; hint.textContent = '只读溯源 · 不修改数据';
  foot.append(edit, hint); body.appendChild(foot);
}
function clearTraceTimers() {
  if (traceOpenTimer !== null) { clearTimeout(traceOpenTimer); traceOpenTimer = null; }
  if (traceCloseTimer !== null) { clearTimeout(traceCloseTimer); traceCloseTimer = null; }
}
function openTracePopover(pinned = false) {
  if (!state.detail || !state.form) return;
  clearTraceTimers();
  closeRolePopover(false);
  renderTracePopover();
  const pop = byId('tracePopover'); if (!pop) return;
  pop.hidden = false;
  byId('traceBtn').setAttribute('aria-expanded', 'true');
  state.tracePinned = !!pinned;
  if (pinned) setTimeout(() => {
    const close = byId('traceCloseBtn');
    if (close && !pop.hidden && state.tracePinned) { try { close.focus({ preventScroll: true }); } catch { /* ignore */ } }
  }, 25);
}
function closeTracePopover({ restoreFocus = false } = {}) {
  clearTraceTimers();
  const pop = byId('tracePopover'); if (!pop) return;
  const wasOpen = !pop.hidden;
  pop.hidden = true;
  const btn = byId('traceBtn'); if (btn) btn.setAttribute('aria-expanded', 'false');
  state.tracePinned = false;
  if (restoreFocus && wasOpen && btn && !btn.disabled) { try { btn.focus(); } catch { /* ignore */ } }
}
function toggleTracePopover() {
  if (!state.detail || !state.form) return;
  clearTraceTimers();
  const pop = byId('tracePopover');
  if (pop && !pop.hidden && state.tracePinned) { closeTracePopover({ restoreFocus: true }); return; }
  openTracePopover(true);
}
function scheduleTraceHoverOpen() {
  if (!state.detail || !state.form) return;
  if (traceCloseTimer !== null) { clearTimeout(traceCloseTimer); traceCloseTimer = null; }
  if (traceOpenTimer !== null) return;
  traceOpenTimer = setTimeout(() => {
    traceOpenTimer = null;
    if (!state.detail || !state.form) return;
    const pop = byId('tracePopover'); if (pop && !pop.hidden) return;
    const btn = byId('traceBtn');
    if (btn && !btn.matches(':hover')) return;
    openTracePopover(false);
  }, 220);
}
function scheduleTraceHoverClose() {
  if (traceOpenTimer !== null) { clearTimeout(traceOpenTimer); traceOpenTimer = null; }
  if (state.tracePinned) return;
  if (traceCloseTimer !== null) clearTimeout(traceCloseTimer);
  traceCloseTimer = setTimeout(() => {
    traceCloseTimer = null;
    if (state.tracePinned) return;
    const btn = byId('traceBtn'); const pop = byId('tracePopover');
    if (btn && btn.matches(':hover')) return;
    if (pop && pop.matches(':hover')) return;
    closeTracePopover();
  }, 200);
}


// ------------------------------------------------------- dialogs: confirm / reject
function summaryRow(label, value, warn = false) {
  const div = document.createElement('div'); if (warn) div.className = 'is-warn';
  const b = document.createElement('b'); b.textContent = label + '：'; const s = document.createElement('span'); s.textContent = value;
  div.append(b, s); return div;
}

function openConfirmDialog() {
  if (!state.detail || state.writing) return;
  state.evalResult = evaluateForm();
  renderFieldMarks();
  if (Object.keys(state.evalResult.errors).length) { showToast('字段格式有误，请先修正：' + Object.values(state.evalResult.errors)[0], 'error', 5000); focusFirstFieldError(); return; }
  const d = state.detail; const f = state.form;
  const changes = state.evalResult.changes;
  const changeCount = Object.keys(changes).length;
  const pid = d.paper_id || ''; const short = d.paper_short || shortPaper(pid);
  byId('confirmReactionLine').textContent = d.reaction_id + ' · ' + short + ' · rev ' + d.revision;
  const summary = byId('confirmSummary'); summary.replaceChildren();
  summary.appendChild(summaryRow('反应', d.reaction_id + ' · ' + short));
  summary.appendChild(summaryRow('当前状态', REVIEW_MODE && state.review ? (CANDIDATE_STATUS_LABELS[state.review.candidate_status] || '候选待审') : (d.state_label || '—')));
  const hero = yieldHeroInfo();
  const scopeLabel = optionLabel(byId('yieldScopeSelect'), f.yield_scope);
  const outcomeLabel = optionLabel(byId('outcomeSelect'), f.outcome);
  const yieldParts = new Set([hero.text === '—' ? '—' : hero.text + (hero.unit ? '%' : '')]);
  if (hero.text !== '—') {
    if (scopeLabel && scopeLabel !== '—') yieldParts.add(scopeLabel);
    if (outcomeLabel && outcomeLabel !== '未报告') yieldParts.add(outcomeLabel);
  } else if (outcomeLabel && outcomeLabel !== '未报告') yieldParts.add(outcomeLabel);
  summary.appendChild(summaryRow('产率', Array.from(yieldParts).join(' · '), !f.yield_raw && !f.yield_value));
  const condParts = [];
  if (f.solvent) condParts.push(f.solvent);
  const tempText = formatTemperatureValue(f.temperature_c); if (tempText) condParts.push(tempText);
  const timeText = formatTimeValue(f.time_h); if (timeText) condParts.push(timeText);
  const scaleText = formatScaleValue(f.scale_mmol); if (scaleText) condParts.push(scaleText);
  summary.appendChild(summaryRow('条件', condParts.join(' · ') || '—', !f.solvent || !f.temperature_c || !f.time_h));
  summary.appendChild(summaryRow('选择性', 'ee ' + (f.ee || '—') + ' · dr ' + (f.dr || '—')));
  const structureText = structureStatusText(state.structure && state.structure.status) + (state.structure && state.structure.dirty ? ' · 本地已修改' : '');
  summary.appendChild(summaryRow('结构', structureText, !!(state.structure && (state.structure.status === 'unresolved' || state.structure.status === 'invalid' || state.structure.dirty))));
  summary.appendChild(summaryRow('本次待提交', changeCount ? changeCount + ' 项未保存修改（随确认一并提交）' : '无未保存字段修改'));
  summary.appendChild(summaryRow('提取提示', state.flags.length ? String(state.flags.length) + ' 项（建议逐一核对）' : '无', state.flags.length > 0));
  summary.appendChild(summaryRow('原文定位', ((d.evidence && d.evidence.length) || 0) + ' 条'));
  if (REVIEW_MODE && state.review) {
    const rv = state.review;
    if (rv.review_packet) {
      const pk = rv.review_packet;
      summary.appendChild(summaryRow('HRMS 复核包', 'mass_match=' + String(pk.mass_match) + ' · formula_match=' + String(pk.formula_match) + ' · 原子差 ' + (formatDeltaMap(pk.formula_delta) || '—') + ' · 不能自动通过', true));
    }
    if (rv.compare_missing || String(rv.structure_source || '').indexOf('P3 cache') >= 0 || String(rv.structure_source || '').indexOf('P2') >= 0) {
      summary.appendChild(summaryRow('结构来源限制', rv.source_note || rv.structure_source || 'P4 未做本轮 Ketcher 视觉复核', true));
    }
  }
  byId('confirmCheck').checked = false; byId('confirmGo').disabled = true;
  openDialog('confirmDialog');
  setTimeout(() => byId('confirmCheck').focus(), 30);
}

function openRejectDialog() {
  if (!state.detail || state.writing) return;
  const current = String(state.form.notes ?? '');
  const machine = String((state.detail.machine_payload && state.detail.machine_payload.notes) || '');
  byId('rejectReason').value = current !== machine ? current : '';
  byId('rejectError').hidden = true;
  openDialog('rejectDialog');
  setTimeout(() => byId('rejectReason').focus(), 30);
}

async function onRejectGo() {
  if (!state.detail || state.writing) return;
  const reason = byId('rejectReason').value.trim();
  const error = byId('rejectError');
  if (!reason) { error.textContent = '排除原因必填，请填写后再提交。'; error.hidden = false; byId('rejectReason').focus(); return; }
  state.form.notes = reason; state.touched.add('notes'); byId('notesInput').value = reason;
  state.evalResult = evaluateForm(); renderFieldMarks(); renderNotesMeta();
  if (Object.keys(state.evalResult.errors).length) {
    error.textContent = '其他字段格式有误，请先修正：' + Object.values(state.evalResult.errors)[0]; error.hidden = false; return;
  }
  closeDialog('rejectDialog');
  await submitReview('reject');
}

// ------------------------------------------------------- write path
async function refreshAfterWrite(previousIndex) {
  let wb = null;
  try { wb = await api(workbenchListPath(), { timeoutMs: 20000 }); } catch (err) { console.warn('[chemex] list refresh failed', err); }
  if (wb) { assignWorkbench(wb); recomputeFiltered(); renderFilters(); }
  if (!state.filtered.some((r) => r.reaction_id === state.currentId)) {
    if (!state.filtered.length) { state.statusFilter = 'all'; recomputeFiltered(); renderFilters(); }
    if (state.filtered.length) {
      const idx = Math.min(Math.max(previousIndex, 0), state.filtered.length - 1);
      const next = state.filtered[idx] || state.filtered[0];
      if (next && next.reaction_id !== state.currentId) { await selectReaction(next.reaction_id, { force: true, push: true }); return; }
    }
  }
  await refreshCurrentDetail();
  syncUrl({ replace: true });
}

async function submitReview(decision) {
  if (REVIEW_MODE && state.review?.m4_frozen) { showToast('M4 冻结，请先完成盲检','warn',3200); return false; }
  if (!state.detail || state.writing) return false;
  state.evalResult = evaluateForm();
  renderFieldMarks();
  if (Object.keys(state.evalResult.errors).length) {
    showToast('字段格式有误，未提交：' + Object.values(state.evalResult.errors)[0], 'error', 5000);
    focusFirstFieldError(); return false;
  }
  const changes = state.evalResult.changes;
  if (decision === 'draft_edit' && !Object.keys(changes).length) { showToast('没有待保存的修改', 'info', 2200); return false; }
  if (decision === 'reject' && !String(changes.notes || '').trim()) { showToast('排除原因必填', 'error', 3000); return false; }
  const previousIndex = state.filtered.findIndex((r) => r.reaction_id === state.currentId);
  const confirmedId = state.currentId;
  const wasConfirm = decision === 'confirm';
  state.writing = true; updateActionButtons();
  const requestId = (globalThis.crypto && typeof globalThis.crypto.randomUUID === 'function')
    ? globalThis.crypto.randomUUID() : 'req-' + Date.now() + '-' + Math.random().toString(16).slice(2);
  try {
    const result = await api(REVIEW_MODE ? '/api/p6c/verdict' : '/api/apply-review-patch', {
      method: 'POST', timeoutMs: 30000,
      body: { reaction_id: state.currentId, expected_revision: state.revision, decision, changes, reviewer: 'local-human', request_id: requestId },
    });
    state.writing = false; updateActionButtons();
    state.touched = new Set(); state.dirty = false; if (state.structure) state.structure.dirty = false;
    const labels = { confirm: '已确认通过', draft_edit: '草稿已保存', needs_fix: '已标记需修', reject: '已排除', reextract: '已请求重跑提取' };
    showToast((labels[decision] || '已提交') + ' · ' + state.currentId + ' · rev ' + (result.revision ?? '?'), 'ok', 3300);
    await refreshAfterWrite(previousIndex);
    if (wasConfirm && state.currentId === confirmedId) {
      const idx = state.filtered.findIndex((r) => r.reaction_id === confirmedId);
      const next = idx >= 0 ? state.filtered[idx + 1] : null;
      if (next) await selectReaction(next.reaction_id, { push: true });
      else showToast('已确认 · 这是当前筛选的最后一条', 'info', 2400);
    }
    if (wasConfirm) { try { byId('currentId').focus({ preventScroll: true }); } catch { /* ignore */ } }
    return true;
  } catch (err) {
    state.writing = false; updateActionButtons();
    if (err && err.status === 409) {
      showToast('提交被拒绝：' + (err.message || 'revision conflict') + '。已重新载入最新版本，未覆盖服务器数据。', 'error', 6500);
      state.touched = new Set(); state.dirty = false; if (state.structure) state.structure.dirty = false;
      try {
        const wb = await api(workbenchListPath());
        assignWorkbench(wb); recomputeFiltered(); renderFilters();
        if (state.currentId && state.list.some((r) => r.reaction_id === state.currentId)) await refreshCurrentDetail();
        else if (state.filtered.length) await selectReaction(state.filtered[0].reaction_id, { force: true, push: true });
        else showEmptyState({ title: '没有符合条件的反应', detail: '提交冲突后筛选结果为空，请调整筛选。' });
      } catch (reloadErr) { showToast('重新载入失败：' + (reloadErr.message || reloadErr), 'error', 6000); }
    } else {
      showToast('提交失败：' + (err && err.message ? err.message : err) + '（本地编辑未丢失）', 'error', 6000);
    }
    return false;
  }
}

function skipCurrentReaction() {
  if (!state.detail || state.loading || state.writing) return;
  const idx = state.filtered.findIndex((r) => r.reaction_id === state.currentId);
  if (idx < 0 || idx >= state.filtered.length - 1) { showToast('已是当前筛选的最后一条反应', 'info', 2000); return; }
  navigateReaction(1);
}

function openRawJsonDialog() {
  if (!state.detail || state.writing) return;
  const d = state.detail;
  const info = {
    reaction_id: d.reaction_id, paper_id: d.paper_id, revision: d.revision, review_status: d.review_status,
    state_kind: d.state_kind, state_label: d.state_label, structure_status: d.structure_status,
    flags: d.flags || [], payload: d.payload || {}, machine_payload: d.machine_payload || {},
    last_review: d.last_review || null, review_count: d.review_count ?? null,
  };
  byId('rawJsonPre').textContent = JSON.stringify(info, null, 2);
  openDialog('rawDialog');
}

function openReextractDialog() {
  if (!state.detail || state.writing) return;
  state.evalResult = evaluateForm();
  const intro = qs('#reextractDialog .cx-confirm-warning p');
  if (intro) intro.textContent = state.dirty
    ? '这条反应会转入「待复核」，并新增一条重跑请求记录；当前未保存的字段与结构修改会随请求一并提交。不会修改原文 PDF，也不会删除已有审核记录。'
    : '这条反应会转入「待复核」，并新增一条重跑请求记录；不会修改原文 PDF，也不会删除已有审核记录。当前没有未保存修改。';
  byId('reextractGo').disabled = false;
  openDialog('reextractDialog');
}

async function requestReextract() {
  if (!state.detail || state.writing) return;
  byId('reextractGo').disabled = true;
  closeDialog('reextractDialog');
  const ok = await submitReview('reextract');
  if (!ok) byId('reextractGo').disabled = false;
}

function openResetDialog() {
  if (!state.detail || state.writing) return;
  if (!state.dirty) { showToast('当前没有未保存的修改', 'info', 2000); return; }
  openDialog('resetDialog');
}

function resetLocalEdits() {
  if (!state.detail || state.writing) return;
  state.form = formFromPayload(state.detail.payload || {});
  state.baselineForm = { ...state.form };
  state.touched = new Set();
  state.evalResult = { changes: {}, errors: {}, values: {} };
  if (state.structure) {
    const baseStructure = (state.detail.payload || {}).structure || {};
    const baseSmiles = structureSmiles(baseStructure);
    state.structure.reactionSmiles = baseSmiles; state.structure.baselineSmiles = baseSmiles;
    state.structure.previewSvg = null; state.structure.dirty = false;
  }
  state.schemeZoom = 1; state.currentSchemeSvg = null;
  closeDialog('resetDialog');
  state.fieldEditSnapshot = null; state.conditionEdit = null;
  state.reviewLiveCheck = null; state.reviewLiveSeq += 1;
  renderScheme(); renderFields(); refreshFormState();
  if (REVIEW_MODE) renderReviewPanels();
  showToast('已还原到最近保存的版本', 'ok', 2600);
}

// ------------------------------------------------------- SMILES / Ketcher
function resetSmilesPreview(message) {
  state.modalCandidate = null;
  byId('smilesApply').disabled = true;
  byId('smilesError').hidden = true;
  byId('smilesPreview').replaceChildren();
  const p = document.createElement('span'); p.className = 'cx-preview-placeholder'; p.textContent = '合法 SMILES 的 RDKit 矢量预览会显示在这里'; byId('smilesPreview').appendChild(p);
  byId('smilesPreview').title = '';
  setSmilesValidation('', message || '输入后实时调用 RDKit 校验');
}

function setSmilesValidation(kind, text) {
  const el = byId('smilesValidation');
  el.className = 'cx-smiles-validation' + (kind ? ' is-' + kind : '');
  el.textContent = text;
}

function showSmilesError(message) {
  state.modalCandidate = null;
  byId('smilesApply').disabled = true;
  byId('smilesValidation').className = 'cx-smiles-validation is-invalid';
  byId('smilesValidation').textContent = '✕ SMILES 不合法';
  const err = byId('smilesError'); err.textContent = message || 'SMILES 校验失败'; err.hidden = false;
  const prev = byId('smilesPreview'); prev.replaceChildren();
  const p = document.createElement('span'); p.className = 'cx-preview-placeholder'; p.textContent = '修正 SMILES 后，合法结构的 RDKit 预览会显示在这里'; prev.appendChild(p);
}

function composeReactionForSide(single, side) {
  const payload = state.detail ? state.detail.payload || {} : {};
  const base = payload.structure || {};
  let sm = state.structure && state.structure.reactionSmiles ? state.structure.reactionSmiles : structureSmiles(base);
  let reactants = []; let products = [];
  if (sm.includes('>>')) {
    const parts = sm.split('>>'); reactants = parts[0] ? parts[0].split('.').filter(Boolean) : []; products = parts[1] ? parts[1].split('.').filter(Boolean) : [];
  } else {
    reactants = Array.isArray(base.reactants) ? base.reactants.slice() : [];
    products = Array.isArray(base.products) ? base.products.slice() : [];
  }
  if (side === 'product') products = [single];
  else if (side === 'reactant_replace') reactants = [single];
  else if (side === 'reactant_add') { if (!reactants.includes(single)) reactants = reactants.concat(single); }
  else return null;
  if (!reactants.length && !products.length) return null;
  return reactants.join('.') + '>>' + products.join('.');
}

function showSmilesCandidate(candidate) {
  state.modalCandidate = candidate;
  byId('smilesApply').disabled = false;
  byId('smilesError').hidden = true;
  setSmilesValidation('valid', '✓ 合法' + (candidate.partial ? ' · 部分结构' : '') + ' · RDKit 已规范化');
  byId('smilesValidation').title = candidate.canonical_smiles || '';
  const prev = byId('smilesPreview'); prev.replaceChildren(); prev.title = candidate.canonical_smiles || '';
  let node = null;
  try { node = cropSvgElement(candidate.svg); } catch (err) { console.warn('[chemex] smiles preview svg failed', err); }
  if (node) prev.appendChild(node);
  else { const p = document.createElement('span'); p.className = 'cx-preview-placeholder'; p.textContent = '预览 SVG 无法显示，但 SMILES 校验已通过。'; prev.appendChild(p); }
  // A full A>>B reaction is always used as-is. A single molecule follows the
  // side selector; keeping the selector stable lets a ChemLasso paste replace
  // a product even after a prefilled full reaction was validated.
}

async function validateSmilesNow() {
  const raw = byId('smilesInput').value.trim();
  const side = byId('smilesSide').value;
  const seq = ++state.smilesSeq;
  clearTimeout(state.smilesTimer); state.smilesTimer = null;
  if (!raw) { resetSmilesPreview(); return; }
  byId('smilesError').hidden = true;
  setSmilesValidation('checking', '正在调用 RDKit 校验…');
  try {
    const first = await api('/api/smiles/validate', { method: 'POST', body: { smiles: raw }, timeoutMs: 20000 });
    if (seq !== state.smilesSeq) return;
    if (!first || first.valid !== true) { showSmilesError((first && first.error) || 'RDKit 无法解析该 SMILES'); return; }
    let candidate = null;
    if (first.is_reaction) {
      candidate = first;
    } else {
      // If the selector is still on "整条反应" (its default) but the pasted
      // text is a ChemLasso single molecule, treat it as a product replacement.
      let effectiveSide = side;
      if (effectiveSide === 'whole') { effectiveSide = 'product'; byId('smilesSide').value = 'product'; }
      const composed = composeReactionForSide(first.canonical_smiles, effectiveSide);
      if (!composed) { showSmilesError('当前反应缺少另一侧结构，无法由单分子组装；请粘贴完整的 A>>B 反应，或用 Ketcher 补全另一侧。'); return; }
      const second = await api('/api/smiles/validate', { method: 'POST', body: { smiles: composed }, timeoutMs: 20000 });
      if (seq !== state.smilesSeq) return;
      if (!second || second.valid !== true) { showSmilesError('组装后的反应校验失败：' + ((second && second.error) || '未知错误')); return; }
      candidate = second;
    }
    if (!candidate.canonical_smiles || !candidate.svg) { showSmilesError('RDKit 未返回可用的规范化结构或 SVG'); return; }
    showSmilesCandidate(candidate);
  } catch (err) {
    if (seq !== state.smilesSeq) return;
    showSmilesError('校验请求失败：' + (err && err.message ? err.message : err));
  }
}

function onSmilesInput() {
  clearTimeout(state.smilesTimer);
  state.smilesSeq += 1;
  const seq = state.smilesSeq;
  const raw = byId('smilesInput').value.trim();
  if (!raw) { resetSmilesPreview(); return; }
  setSmilesValidation('checking', '等待输入完成…');
  state.smilesTimer = setTimeout(() => { if (seq === state.smilesSeq) void validateSmilesNow(); }, 260);
}

function applySmilesCandidate() {
  if (!state.modalCandidate || !state.structure) return;
  const c = state.modalCandidate;
  state.structure.reactionSmiles = c.canonical_smiles;
  state.structure.previewSvg = c.svg;
  state.structure.dirty = c.canonical_smiles !== state.structure.baselineSmiles;
  if (!state.structure.dirty) state.structure.previewSvg = null;
  state.schemeZoom = 1; state.currentSchemeSvg = null;
  closeDialog('structureDialog');
  renderScheme(); refreshFormState();
  if (REVIEW_MODE) void runLiveRecheck();
  showToast('结构已采用到本地预览 · 在 ··· 菜单保存草稿，或按 Ctrl/⌘+Enter 确认通过', 'ok', 4300);
}

function switchStructureTab(tab) {
  const isPaste = tab !== 'ketcher';
  byId('tabPaste').classList.toggle('is-active', isPaste); byId('tabKetcher').classList.toggle('is-active', !isPaste);
  byId('tabPaste').setAttribute('aria-selected', String(isPaste)); byId('tabKetcher').setAttribute('aria-selected', String(!isPaste));
  byId('structurePastePane').hidden = !isPaste; byId('structureKetcherPane').hidden = isPaste;
  if (!isPaste) { void ensureKetcherLoaded(); }
}

function openStructureDialog(tab = 'paste', { prefill = null } = {}) {
  if (!state.detail || !state.structure || state.writing) return;
  const current = state.structure.reactionSmiles || '';
  byId('smilesInput').value = prefill !== null ? prefill : current;
  byId('smilesSide').value = 'product';
  state.modalCandidate = null;
  if (byId('smilesInput').value.trim()) setSmilesValidation('checking', '准备校验…'); else resetSmilesPreview();
  if (!byId('structureDialog').open) byId('structureDialog').showModal();
  switchStructureTab(tab);
  if (tab !== 'ketcher') {
    setTimeout(() => { const input = byId('smilesInput'); try { input.focus(); input.select(); } catch { /* ignore */ } if (input.value.trim()) void validateSmilesNow(); }, 30);
  }
}

function setKetcherStatus(text, cls) {
  const el = byId('ketcherStatus'); el.textContent = text; el.className = 'cx-ketcher-status' + (cls ? ' ' + cls : '');
}

function onKetcherReady() {
  state.ketcherReady = true;
  byId('ketcherPlaceholder').hidden = true;
  setKetcherStatus('Ketcher 就绪', 'is-ready');
}

function onKetcherError(err) {
  state.ketcherReady = false;
  byId('ketcherFetch').disabled = true;
  byId('ketcherPlaceholder').hidden = false; byId('ketcherPlaceholder').textContent = 'Ketcher 载入失败：' + (err && err.message ? err.message : err);
  setKetcherStatus('Ketcher 载入失败', 'is-error');
}

function getKetcher() {
  if (!state.ketcher) {
    state.ketcher = new KetcherAdapter(byId('ketcherFrame'), {
      onReady: onKetcherReady,
      onError: onKetcherError,
      onContentChange: () => { if (byId('structureKetcherPane') && !byId('structureKetcherPane').hidden) setKetcherStatus('画布已修改 · 点击“取回 SMILES 并校验”', ''); },
    });
  }
  return state.ketcher;
}

async function ensureKetcherLoaded() {
  if (!state.detail || !state.structure) return;
  const key = state.currentId + '|' + (state.structure.reactionSmiles || '');
  const adapter = getKetcher();
  if (state.ketcherLoadedKey === key && state.ketcherReady) {
    byId('ketcherFrame').hidden = false; byId('ketcherPlaceholder').hidden = true; byId('ketcherFetch').disabled = false;
    return;
  }
  state.ketcherReady = false;
  byId('ketcherFetch').disabled = true;
  byId('ketcherPlaceholder').hidden = false; byId('ketcherPlaceholder').textContent = '正在加载 Ketcher 画板…';
  setKetcherStatus('正在加载本地 Ketcher 画板…', '');
  try {
    await adapter.init();
    if (!state.detail || !state.structure) return;
    setKetcherStatus('Ketcher 就绪，正在载入当前反应…', '');
    adapter.newRecord();
    await adapter.setSmiles(state.structure.reactionSmiles || '', { reason: 'reaction-load' });
    if (!state.detail) return;
    state.ketcherLoadedKey = key; state.ketcherReady = true;
    byId('ketcherFrame').hidden = false; byId('ketcherPlaceholder').hidden = true;
    byId('ketcherFetch').disabled = false;
    setKetcherStatus('Ketcher 就绪 · 编辑完成后取回 SMILES 校验', 'is-ready');
  } catch (err) {
    onKetcherError(err);
  }
}

async function fetchKetcherSmiles() {
  if (!state.ketcher || !state.ketcherReady) return;
  byId('ketcherFetch').disabled = true;
  setKetcherStatus('正在读取画布 SMILES…', '');
  try {
    const smiles = await state.ketcher.getSmiles();
    if (!smiles || !smiles.trim()) { setKetcherStatus('画布为空，请先绘制或粘贴结构', 'is-error'); return; }
    byId('smilesInput').value = smiles.trim();
    switchStructureTab('paste');
    setSmilesValidation('checking', '准备校验…');
    setTimeout(() => { byId('smilesInput').focus(); void validateSmilesNow(); }, 40);
  } catch (err) {
    setKetcherStatus('读取画布失败：' + (err && err.message ? err.message : err), 'is-error');
  } finally { if (state.ketcherReady) byId('ketcherFetch').disabled = false; }
}

async function importChemDrawClipboard() {
  if (!state.detail) return;
  let text = '';
  try { if (navigator.clipboard && navigator.clipboard.readText) text = await navigator.clipboard.readText(); } catch { text = ''; }
  try {
    const body = text && text.trim() ? { text } : {};
    const res = await api('/api/chemdraw/paste', { method: 'POST', body, timeoutMs: 30000 });
    const candidate = (res && res.candidate) || {};
    const smiles = (candidate.structure && (candidate.structure.canonical_smiles || candidate.structure.smiles)) || candidate.canonical_smiles || '';
    if (!smiles) { setKetcherStatus('剪贴板中未能解析出 SMILES 结构', 'is-error'); return; }
    byId('smilesInput').value = smiles;
    switchStructureTab('paste'); setSmilesValidation('checking', '准备校验…');
    setTimeout(() => { byId('smilesInput').focus(); void validateSmilesNow(); }, 40);
  } catch (err) { setKetcherStatus('ChemDraw 剪贴板读取失败：' + (err && err.message ? err.message : err), 'is-error'); }
}

// ------------------------------------------------------- leave dialog / keyboard
function askLeaveIfDirty() {
  if (!state.dirty) return Promise.resolve(true);
  if (state.leavePromise) return state.leavePromise;
  state.leavePromise = new Promise((resolve) => { state.leaveResolve = resolve; openDialog('leaveDialog'); });
  return state.leavePromise;
}

function finishLeave(ok) {
  const dialog = byId('leaveDialog'); const resolve = state.leaveResolve;
  state.leaveResolve = null; state.leavePromise = null;
  if (dialog.open) dialog.close();
  if (resolve) resolve(!!ok);
}

function isEditableTarget(target) {
  if (!(target instanceof Element)) return false;
  if (target.isContentEditable) return true;
  return ['INPUT', 'TEXTAREA', 'SELECT', 'OPTION'].includes(target.tagName);
}

function handleGlobalKeydown(event) {
  if (event.defaultPrevented) return;
  const mod = event.ctrlKey || event.metaKey;
  const key = event.key;
  const low = key.length === 1 ? key.toLowerCase() : key.toLowerCase();
  const dialogOpen = !!document.querySelector('dialog[open]');
  const popoverOpen = !byId('tracePopover').hidden || !byId('rolePopover').hidden;
  if (popoverOpen) {
    if (key === 'Escape') {
      event.preventDefault();
      if (!byId('rolePopover').hidden) closeRolePopover(true);
      if (!byId('tracePopover').hidden) closeTracePopover({ restoreFocus: true });
    }
    return;
  }
  if (mod) {
    if (low === 'enter') { event.preventDefault(); if (!dialogOpen && state.detail && !state.writing) openConfirmDialog(); return; }
    if (low === 's') { event.preventDefault(); if (!dialogOpen && state.detail && !state.writing) void submitReview('draft_edit'); return; }
    return;
  }
  if (dialogOpen) return;
  if (event.altKey) return;
  if (isEditableTarget(event.target)) return;
  if (key === '?') { event.preventDefault(); openDialog('helpDialog'); return; }
  if (low === 'j' || key === 'ArrowDown') { event.preventDefault(); navigateReaction(1); return; }
  if (low === 'k' || key === 'ArrowUp') { event.preventDefault(); navigateReaction(-1); return; }
  if (EMBED_PANEL && (low === 'm' || low === 'i')) { event.preventDefault(); return; }
  if (low === 'm') { event.preventDefault(); if (byId('mainTab').disabled) showToast('该论文没有登记的 Main PDF', 'warn', 2200); else void (pane && pane.switchDocumentType('main')); return; }
  if (low === 'i') { event.preventDefault(); if (byId('siTab').disabled) showToast('该论文没有登记的 SI PDF', 'warn', 2200); else void (pane && pane.switchDocumentType('si')); return; }
  if (low === 'b') { event.preventDefault(); openQueueDialog(); return; }
  if (low === 'a') { event.preventDefault(); openConfirmDialog(); return; }
  if (low === 'f') { event.preventDefault(); if (!state.detail || state.writing) return; void submitReview('needs_fix'); return; }
  if (low === 'r') { event.preventDefault(); openRejectDialog(); return; }
  if (low === 's') { event.preventDefault(); skipCurrentReaction(); return; }
  if (low === 'e') { event.preventDefault(); openStructureDialog('paste'); return; }
}

// ------------------------------------------------------- event binding
function bindEvents() {
  byId('themeBtn').addEventListener('click', () => applyTheme(state.theme === 'dark' ? 'light' : 'dark'));
  byId('helpBtn').addEventListener('click', () => openDialog('helpDialog'));
  byId('paperFilter').addEventListener('change', (e) => { void changePaperFilter(e.target.value); });
  byId('statusFilters').addEventListener('click', (e) => {
    const btn = e.target.closest('.cx-filter-chip'); if (!btn) return;
    void changeStatusFilter(btn.dataset.status);
  });
  byId('clearFilters').addEventListener('click', () => { void clearAllFilters(); });
  byId('fieldsForm').addEventListener('input', onFieldInput);
  byId('fieldsForm').addEventListener('submit', (e) => e.preventDefault());
  byId('fieldsForm').addEventListener('focusin', onFieldFocusIn);
  byId('fieldsForm').addEventListener('focusout', onFieldFocusOut);
  byId('fieldsForm').addEventListener('pointerdown', onFieldPointerDown);
  byId('fieldsForm').addEventListener('click', onFieldClick);
  byId('fieldsForm').addEventListener('keydown', onFieldKeydown);
  byId('queueBtn').addEventListener('click', openQueueDialog);
  byId('queueReset').addEventListener('click', () => { void clearAllFilters(); });
  byId('queueList').addEventListener('click', (e) => {
    const row = e.target.closest('.cx-queue-item'); if (!row) return;
    const id = row.dataset.reactionId; closeDialog('queueDialog');
    if (id && id !== state.currentId) void selectReaction(id, { push: true }).then((ok) => { if (ok) { try { byId('currentId').focus({ preventScroll: true }); } catch { /* ignore */ } } });
  });
  byId('globalPrev').addEventListener('click', () => navigateReaction(-1));
  byId('globalNext').addEventListener('click', () => navigateReaction(1));
  byId('moreBtn').addEventListener('click', openMoreDialog);
  byId('moreDialog').addEventListener('close', () => { byId('moreBtn').setAttribute('aria-expanded', 'false'); });
  byId('queueDialog').addEventListener('close', () => { byId('queueBtn').setAttribute('aria-expanded', 'false'); });

  byId('btnSave').addEventListener('click', () => { closeDialog('moreDialog'); void submitReview('draft_edit'); });
  byId('btnNeedsFix').addEventListener('click', () => { closeDialog('moreDialog'); void submitReview('needs_fix'); });
  byId('btnReject').addEventListener('click', () => { closeDialog('moreDialog'); openRejectDialog(); });
  byId('rawJsonBtn').addEventListener('click', () => { closeDialog('moreDialog'); openRawJsonDialog(); });
  byId('reextractBtn').addEventListener('click', () => { closeDialog('moreDialog'); openReextractDialog(); });
  byId('resetDraftBtn').addEventListener('click', () => { closeDialog('moreDialog'); openResetDialog(); });
  byId('reextractGo').addEventListener('click', () => { void requestReextract(); });
  byId('resetGo').addEventListener('click', resetLocalEdits);
  byId('btnSkip').addEventListener('click', skipCurrentReaction);
  byId('btnConfirm').addEventListener('click', () => openConfirmDialog());

  byId('confirmCheck').addEventListener('change', (e) => { byId('confirmGo').disabled = !e.target.checked || state.writing; });
  byId('confirmGo').addEventListener('click', () => {
    if (!byId('confirmCheck').checked || state.writing) return;
    byId('confirmGo').disabled = true;
    closeDialog('confirmDialog');
    void submitReview('confirm');
  });
  byId('rejectGo').addEventListener('click', () => { void onRejectGo(); });

  // Notes dialog: live local edit, explicit save, and rail-menu entry.
  byId('notesInput').addEventListener('input', onFieldInput);
  byId('notesMenuBtn').addEventListener('click', () => { closeDialog('moreDialog'); openNotesDialog(); });
  byId('notesSaveBtn').addEventListener('click', () => {
    if (state.writing) return;
    closeDialog('notesDialog');
    void submitReview('draft_edit');
  });

  // Role tag popover at the top bar.
  byId('roleTag').addEventListener('click', () => {
    if (byId('rolePopover').hidden) openRolePopover(); else closeRolePopover(true);
  });
  byId('roleInput').addEventListener('change', applyRoleFromSelect);

  // Provenance popover: click pins, hover peeks, Esc / outside click closes.
  byId('traceBtn').addEventListener('click', toggleTracePopover);
  byId('traceBtn').addEventListener('pointerenter', scheduleTraceHoverOpen);
  byId('traceBtn').addEventListener('pointerleave', scheduleTraceHoverClose);
  byId('tracePopover').addEventListener('pointerenter', () => { clearTraceTimers(); });
  byId('tracePopover').addEventListener('pointerleave', scheduleTraceHoverClose);
  byId('tracePopover').addEventListener('click', (e) => {
    const t = e.target; if (!(t instanceof Element)) return;
    if (t.closest('#traceCloseBtn')) { closeTracePopover({ restoreFocus: true }); return; }
    if (t.closest('#traceEditNotesBtn')) { closeTracePopover(); openNotesDialog(); return; }
  });

  // Role-grouped condition pills: click a pill to edit/delete inline; + adds.
  byId('btnAddCondition').addEventListener('click', () => beginReagentAdd('additive'));
  byId('conditionPills').addEventListener('click', (e) => {
    const t = e.target; if (!(t instanceof Element)) return;
    if (t.closest('#condInlineSave')) { commitConditionInline(); return; }
    if (t.closest('#condInlineDelete')) { deleteConditionInline(); return; }
    if (t.closest('#condInlineCancel')) { cancelConditionInline(); return; }
    const pill = t.closest('.cx-pill');
    if (pill) {
      if (pill.dataset.pillKind === 'solvent') beginSolventEdit();
      else if (pill.dataset.pillKind === 'reagent') beginReagentEdit(Number(pill.dataset.reagentIndex));
      return;
    }
    const add = t.closest('.cx-cond-add');
    if (add) { beginReagentAdd(add.dataset.addGroup || 'additive'); return; }
  });
  byId('conditionPills').addEventListener('input', (e) => {
    if (e.target && e.target.id === 'condInlineInput') {
      const err = byId('condInlineError'); if (err) err.hidden = true;
      e.target.removeAttribute('aria-invalid');
    }
  });
  byId('conditionPills').addEventListener('keydown', (e) => {
    if (e.target && e.target.id === 'condInlineInput') {
      if (e.key === 'Enter') { e.preventDefault(); commitConditionInline(); }
      else if (e.key === 'Escape') { e.preventDefault(); cancelConditionInline(); }
      return;
    }
    if (e.key === 'Escape' && e.target instanceof Element && e.target.closest('#condInlineEditor')) { e.preventDefault(); cancelConditionInline(); }
  });
  byId('evidenceChips').addEventListener('mouseover', (e) => {
    const chip = e.target.closest('.cx-ev-chip'); if (!chip) return;
    if (e.relatedTarget && chip.contains(e.relatedTarget)) return;
    if (pane) pane.hoverEvidenceById(chip.dataset.evidenceId, true);
  });
  byId('evidenceChips').addEventListener('mouseout', (e) => {
    const chip = e.target.closest('.cx-ev-chip'); if (!chip) return;
    if (e.relatedTarget && chip.contains(e.relatedTarget)) return;
    if (pane) pane.hoverEvidenceById(chip.dataset.evidenceId, false);
  });

  byId('btnPaste').addEventListener('click', () => openStructureDialog('paste'));
  byId('btnUnresolvedPaste').addEventListener('click', () => openStructureDialog('paste'));
  byId('unresolvedHelperBtn').addEventListener('click', () => openStructureDialog('paste'));
  byId('btnCopySmiles').addEventListener('click', async () => {
    const smiles = (state.structure && state.structure.reactionSmiles) || '';
    if (!smiles) { showToast('该反应结构缺失，暂无可复制的 Reaction SMILES', 'warn', 3000); return; }
    const ok = await writeClipboard(smiles);
    showToast(ok ? '已复制 Reaction SMILES' : '复制失败，请检查浏览器剪贴板权限', ok ? 'ok' : 'error', 2600);
  });

  byId('schemeCanvas').addEventListener('wheel', (e) => {
    if (!state.currentSchemeSvg) return;
    e.preventDefault();
    const delta = e.deltaY < 0 ? 0.12 : -0.12;
    state.schemeZoom = Math.min(3.5, Math.max(0.75, Math.round((state.schemeZoom + delta) * 100) / 100));
    applySchemeZoom();
  }, { passive: false });
  byId('schemeCanvas').addEventListener('click', (e) => {
    if (e.target.closest('button')) return;
    if (!state.currentSchemeSvg) return;
    openSchemeLightbox();
  });
  byId('schemeLightboxZoomIn').addEventListener('click', () => { state.lightboxZoom = Math.min(3, (state.lightboxZoom || 1) + 0.2); applyLightboxZoom(); });
  byId('schemeLightboxZoomOut').addEventListener('click', () => { state.lightboxZoom = Math.max(0.6, (state.lightboxZoom || 1) - 0.2); applyLightboxZoom(); });
  byId('schemeLightboxZoomLabel').addEventListener('click', () => { state.lightboxZoom = 1; applyLightboxZoom(); });

  byId('tabPaste').addEventListener('click', () => switchStructureTab('paste'));
  byId('tabKetcher').addEventListener('click', () => switchStructureTab('ketcher'));
  byId('smilesInput').addEventListener('input', onSmilesInput);
  byId('smilesSide').addEventListener('change', () => { if (byId('smilesInput').value.trim()) void validateSmilesNow(); });
  byId('smilesInput').addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); if (!byId('smilesApply').disabled) applySmilesCandidate(); }
  });
  byId('smilesClear').addEventListener('click', () => { byId('smilesInput').value = ''; byId('smilesSide').value = 'product'; state.smilesSeq += 1; resetSmilesPreview(); byId('smilesInput').focus(); });
  byId('smilesApply').addEventListener('click', () => applySmilesCandidate());
  byId('ketcherFetch').addEventListener('click', () => { void fetchKetcherSmiles(); });
  byId('btnChemDrawNative').addEventListener('click', () => { void importChemDrawClipboard(); });

  byId('leaveStay').addEventListener('click', () => finishLeave(false));
  byId('leaveDiscard').addEventListener('click', () => finishLeave(true));
  byId('leaveDialog').addEventListener('close', () => { if (state.leaveResolve) finishLeave(false); });

  document.addEventListener('click', (e) => {
    const closer = e.target.closest('[data-close-dialog]');
    if (closer) closeDialog(closer.getAttribute('data-close-dialog'));
    const target = e.target;
    if (target instanceof Element) {
      const trace = byId('tracePopover');
      if (trace && !trace.hidden && !target.closest('#tracePopover') && !target.closest('#traceBtn')) closeTracePopover();
      const role = byId('rolePopover');
      if (role && !role.hidden && !target.closest('#rolePopover') && !target.closest('#roleTag')) closeRolePopover(false);
    }
  });
  for (const dialog of $$('dialog')) {
    dialog.addEventListener('click', (e) => { if (e.target === dialog) dialog.close(); });
  }
  document.addEventListener('keydown', handleGlobalKeydown);
  window.addEventListener('beforeunload', (e) => { if (state.dirty) { e.preventDefault(); e.returnValue = ''; } });
  window.addEventListener('popstate', () => { void onPopState(); });
  if (EMBED_PANEL) {
    byId('embedPrev').addEventListener('click', () => navigateReaction(-1));
    byId('embedNext').addEventListener('click', () => navigateReaction(1));
    window.addEventListener('message', (event) => { void onEmbedMessage(event); });
  }
  if (REVIEW_MODE) bindReviewEvents();
}

async function onPopState() {
  if (state.writing || state.loading) return;
  if (state.dirty) {
    const ok = await askLeaveIfDirty();
    if (!ok) { syncUrl({ replace: true }); return; }
  }
  await applyRouteFromUrl();
}


function initSplit() {
  const ws = byId('workspace'); const handle = byId('splitHandle');
  function setSplit(pct, persist = true) {
    const p = Math.min(66, Math.max(32, pct));
    ws.style.setProperty('--left-pct', p.toFixed(1) + '%');
    handle.setAttribute('aria-valuenow', String(Math.round(p)));
    if (persist) { try { localStorage.setItem('chemex.split', String(Math.round(p * 10) / 10)); } catch { /* ignore */ } }
  }
  try {
    const saved = Number(localStorage.getItem('chemex.split'));
    if (Number.isFinite(saved) && saved >= 32 && saved <= 66) setSplit(saved, false);
  } catch { /* ignore */ }
  let dragging = false;
  handle.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    dragging = true; ws.classList.add('is-resizing'); handle.setAttribute('aria-grabbed', 'true');
    try { handle.setPointerCapture(e.pointerId); } catch { /* optional */ }
    e.preventDefault();
  });
  handle.addEventListener('pointermove', (e) => {
    if (!dragging) return;
    const rect = ws.getBoundingClientRect();
    setSplit(((e.clientX - rect.left - 4) / rect.width) * 100);
  });
  const endDrag = (e) => {
    if (!dragging) return;
    dragging = false; ws.classList.remove('is-resizing'); handle.removeAttribute('aria-grabbed');
    try { if (e.pointerId !== undefined) handle.releasePointerCapture(e.pointerId); } catch { /* optional */ }
  };
  handle.addEventListener('pointerup', endDrag);
  handle.addEventListener('pointercancel', endDrag);
  handle.addEventListener('lostpointercapture', endDrag);
  handle.addEventListener('dblclick', () => setSplit(48));
  handle.addEventListener('keydown', (e) => {
    const now = Number(handle.getAttribute('aria-valuenow')) || 48;
    if (e.key === 'ArrowLeft') { e.preventDefault(); setSplit(now - 2); }
    else if (e.key === 'ArrowRight') { e.preventDefault(); setSplit(now + 2); }
    else if (e.key === 'Home') { e.preventDefault(); setSplit(48); }
  });
}

// ------------------------------------------------------- P6-C review console
function reviewText(tag, className, text) {
  const node = document.createElement(tag || 'div');
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function candidateStatusOf(item) {
  if (item && item.candidate_status) return item.candidate_status;
  const s = item && item.review_status;
  if (s === 'human_confirmed') return 'verified';
  if (s === 'rejected') return 'rejected';
  if (s === 'needs_review' || s === 'needs_fix') return 'needs_review';
  return 'candidate';
}

function formatDeltaMap(delta) {
  if (!delta || typeof delta !== 'object') return '';
  return Object.entries(delta).map(([el, n]) => el + Math.abs(Number(n) || 0)).join(' · ');
}

function sourceShort(source) {
  const s = String(source || '');
  if (s.indexOf('P3 cache') >= 0) return 'P3 缓存';
  if (s.indexOf('P2') >= 0 || s.toLowerCase().indexOf('production') >= 0) return 'P2 快照';
  if (s.indexOf('opsin') >= 0) return 'OPSIN';
  if (s.indexOf('template') >= 0) return '模板嫁接';
  if (s.indexOf('ocsr') >= 0) return 'OCSR';
  return s || '—';
}

function reviewImageSlot(container, url, alt, emptyText) {
  if (!container) return;
  container.replaceChildren();
  if (url) {
    const img = document.createElement('img');
    img.src = url; img.alt = alt || ''; img.loading = 'lazy';
    img.addEventListener('error', () => { container.replaceChildren(reviewText('div', 'cx-rc-empty', '图片载入失败；请切换到右栏 PDF 原文。')); });
    container.appendChild(img);
  } else {
    container.appendChild(reviewText('div', 'cx-rc-empty', emptyText));
  }
}

function renderReviewQueue() {
  if (!REVIEW_MODE) return;
  const sidebar = byId('reviewQueue'); if (!sidebar) return;
  sidebar.hidden = false;
  const all = (state.list || []).filter(r=>(!byId("p6Light").value || r.light===byId("p6Light").value)&&(!byId("p6Tier").value || r.provenance_tier===byId("p6Tier").value));
  const counts = { all: all.length, candidate: 0, needs_review: 0, verified: 0, rejected: 0, conflicts: 0 };
  for (const item of all) {
    const cs = candidateStatusOf(item);
    counts[cs] = (counts[cs] || 0) + 1;
    if (item.hrms_conflict) counts.conflicts += 1;
  }
  const stats = byId('reviewQueueStats');
  if (stats) {
    stats.replaceChildren();
    const defs = [
      ['候选待审', counts.candidate, ''], ['需复核', counts.needs_review, 'is-alert'],
      ['已确认通过', counts.verified, ''], ['HRMS 冲突', counts.conflicts, counts.conflicts ? 'is-alert' : ''],
    ];
    for (const [label, value, cls] of defs) {
      const card = reviewText('div', 'cx-rq-stat' + (cls ? ' ' + cls : ''));
      card.appendChild(reviewText('span', '', label));
      card.appendChild(reviewText('b', '', value));
      stats.appendChild(card);
    }
  }
  const chips = byId('reviewStatusChips');
  if (chips) {
    chips.replaceChildren();
    const defs = [['all', '全部'], ['candidate', '候选'], ['needs_review', '需复核'], ['verified', '已确认'], ['rejected', '已作废']];
    for (const [key, label] of defs) {
      const btn = reviewText('button', 'cx-rq-chip' + (state.statusFilter === key ? ' is-active' : ''), label);
      btn.type = 'button'; btn.dataset.reviewStatus = key;
      btn.setAttribute('aria-pressed', String(state.statusFilter === key));
      btn.appendChild(reviewText('span', '', counts[key] || 0));
      chips.appendChild(btn);
    }
  }
  const meta = byId('reviewQueueMeta');
  if (meta) meta.textContent = '当前筛选 ' + state.filtered.length + ' / ' + all.length + ' 条 · 待审 ' + (counts.candidate + counts.needs_review) + ' 条' + (counts.conflicts ? ' · HRMS 冲突 ' + counts.conflicts : '');
  const box = byId('reviewQueuePapers'); if (!box) return;
  box.replaceChildren();
  const papers = state.papers && state.papers.length ? state.papers : [];
  const activePaper = state.paperFilter || (state.detail && state.detail.paper_id) || (state.currentId && ((all.find((r) => r.reaction_id === state.currentId) || {}).paper_id)) || (papers[0] && papers[0].paper_id) || '';
  for (const paper of papers) {
    const pid = paper.paper_id || '';
    const isActive = pid === activePaper;
    const wrap = reviewText('section', 'cx-rq-paper' + (isActive ? ' is-active' : ''));
    const head = reviewText('button', 'cx-rq-paper-head');
    head.type = 'button'; head.dataset.reviewPaper = pid;
    head.title = '查看 ' + (paper.short || pid) + ' 的反应队列';
    head.appendChild(reviewText('span', 'cx-rq-paper-short', paper.short || shortPaper(pid)));
    const main = reviewText('span', 'cx-rq-paper-main');
    const total = Number(paper.count || 0);
    const done = Number(paper.verified || 0);
    const pending = Number(paper.candidate || 0) + Number(paper.needs_review || 0);
    main.appendChild(reviewText('span', 'cx-rq-paper-count', total + ' 条 · 待审 ' + pending + ' · HRMS 冲突 ' + Number(paper.hrms_conflict || 0)));
    const bar = reviewText('span', 'cx-rq-bar'); const fill = document.createElement('i');
    fill.style.width = (total ? Math.round(100 * done / total) : 0) + '%'; bar.appendChild(fill); main.appendChild(bar);
    head.appendChild(main);
    head.appendChild(reviewText('span', 'cx-rq-paper-arrows', isActive ? '▾' : '▸'));
    wrap.appendChild(head);
    if (isActive) {
      const rows = reviewText('div', 'cx-rq-rows');
      const matched = all.filter((it) => it.paper_id === pid && statusMatch(it, state.statusFilter));
      if (!matched.length) rows.appendChild(reviewText('div', 'cx-rq-row-sub', '当前状态筛选下无匹配反应')); 
      for (const item of matched) {
        const cs = candidateStatusOf(item);
        const row = reviewText('button', 'cx-rq-row' + (item.reaction_id === state.currentId ? ' is-current' : ''));
        row.type = 'button'; row.dataset.reactionId = item.reaction_id;
        row.title = item.reaction_id + ' · ' + (item.reaction_title || item.entry_label || '');
        if (item.reaction_id === state.currentId) row.setAttribute('aria-current', 'true');
        const rid = String(item.reaction_id || '');
        row.appendChild(reviewText('span', 'cx-rq-row-id', rid.length > 12 ? rid.slice(-9) : rid));
        const mainCol = reviewText('span', '');
        mainCol.appendChild(reviewText('span', 'cx-rq-row-label', item.entry_label || item.reaction_title || '—'));
        mainCol.appendChild(reviewText('span', 'cx-rq-row-sub', (item.hrms_conflict ? 'HRMS 冲突 · ' : '') + sourceShort(item.structure_source)));
        row.appendChild(mainCol);
        row.appendChild(reviewText('span', 'cx-rq-dot is-' + cs));
        rows.appendChild(row);
      }
      wrap.appendChild(rows);
    }
    box.appendChild(wrap);
  }
}

function renderReviewScheme() {
  const review = state.review || {};
  const scheme = review.full_scheme || {};
  const schemeReactants = Array.isArray(scheme.reactants) ? scheme.reactants : [];
  const schemeProducts = Array.isArray(scheme.products) ? scheme.products : [];
  const hasProduct = schemeProducts.length > 0;
  const isUnitGap = !!(review.unit_gap && !hasProduct);
  const label = state.detail ? (state.detail.payload && state.detail.payload.entry_label) : '';
  const entry = byId('reviewEntryLabel'); if (entry) entry.textContent = label ? '· ' + label : '';
  if (entry && review.graph) {
    const g=review.graph;
    entry.textContent += ' · ' + review.light + ' · '+review.provenance_tier+' · '+(g.reactant_node_ids||[]).join('+')+' → '+(g.product_node_ids||[]).join('+');
  }
  const complete = !!scheme.complete;
  const hasConditions = !!(scheme.conditions_text && String(scheme.conditions_text).trim() && String(scheme.conditions_text).trim() !== '—');
  const payloadNow = (state.detail && state.detail.payload) || {};
  const hasYield = !!(payloadNow.yield_raw || payloadNow.yield_value != null);
  const fullySpecified = complete && hasConditions && hasYield;
  const badge = byId('reviewSchemeCompleteness');
  if (badge) {
    badge.className = 'cx-rs-badge ' + (fullySpecified ? 'is-complete' : 'is-partial');
    badge.textContent = fullySpecified ? '完整反应式 · 底物 + 条件 + 产物' : (complete ? '结构已核验 · 条件/产率待补' : (hasProduct ? '产物已核验 · 底物结构待补' : (isUnitGap ? '需拆单元 · 无单一产物结构' : '待提取 · 尚无可用结构')));
    badge.title = fullySpecified ? '包含 reactants >> products、条件文本与 yield' : (complete ? '产物与底物结构已核验，但 conditions/yield 尚缺；不能当完整槽位' : (hasProduct ? 'reactant_smiles 缺失；产物结构不等于完整反应式' : (isUnitGap ? '粗粒度 scheme 无法忠实压成单产物+反应物，见审计证据 gap packet' : '该单元尚无产物结构，需要先派发 Agent 2/Agent 3 提取任务')));
  }
  const canvas = byId('reviewSchemeCanvas');
  if (canvas) {
    canvas.replaceChildren();
    const svg = (scheme && scheme.structure_svg) || (state.detail && state.detail.structure_image) || null;
    if (svg) {
      const img = document.createElement('img'); img.src = svg; img.alt = '当前反应结构式'; img.title = '点击放大查看';
      canvas.appendChild(img);
    } else {
      canvas.appendChild(reviewText('div', 'cx-rs-empty', '尚无可用结构式；请打开 Ketcher 编辑或粘贴 Reaction SMILES。'));
    }
  }
  const path = byId('reviewSchemePath');
  if (path) {
    path.replaceChildren();
    const makePart = (title, smiles, missing) => {
      const part = reviewText('div', 'cx-rs-part' + (smiles.length ? '' : ' is-missing'));
      part.appendChild(reviewText('span', 'cx-rs-part-label', title));
      if (smiles.length) {
        for (const smi of smiles) part.appendChild(reviewText('code', 'cx-rs-smi', smi));
      } else {
        part.appendChild(reviewText('span', 'cx-rs-missing-copy', missing));
      }
      return part;
    };
    path.appendChild(makePart('底物 / 反应物 · SUBSTRATES', schemeReactants, hasProduct ? '待补：reactant_smiles 缺失；P4 尚未提取共享/逐行底物结构。' : '待提取：需要 Agent 3 / Agent 2 先读图与原文。'));
    const arrow = reviewText('div', 'cx-rs-arrow');
    arrow.appendChild(reviewText('b', '', '→'));
    arrow.appendChild(reviewText('span', '', complete ? (hasConditions ? '条件见下' : '条件待补') : (hasProduct ? '产物侧已核验' : (isUnitGap ? '待拆单元' : '待提取'))));
    path.appendChild(arrow);
    path.appendChild(makePart('产物 · PRODUCT', schemeProducts, '产物结构尚未解析'));
  }
  const cond = byId('reviewSchemeConditions');
  if (cond) {
    cond.replaceChildren();
    const head = reviewText('b', '', '反应条件：'); cond.appendChild(head);
    cond.appendChild(document.createTextNode(scheme.conditions_text || '—'));
    if (review.source_note) { cond.appendChild(document.createTextNode('  ·  来源说明：' + review.source_note)); }
  }
}

function renderReviewChecks() {
  const box = byId('reviewChecks'); if (!box) return;
  box.replaceChildren();
  const review = state.review || {};
  const checks = Array.isArray(review.edit_checks) ? review.edit_checks : [];
  const locateFor = { mass: 'hrms', formula: 'hrms' };
  for (const check of checks) {
    const ok = check.ok;
    const cls = ok === true ? 'is-ok' : ok === false ? 'is-bad' : 'is-unknown';
    const node = reviewText('button', 'cx-rc-check ' + cls);
    node.type = 'button';
    node.dataset.check = check.key || '';
    if (locateFor[check.key]) node.dataset.locate = locateFor[check.key];
    if (!locateFor[check.key]) node.dataset.openEvidence = '1';
    node.title = String(check.detail || '');
    node.appendChild(reviewText('b', '', check.label || check.key || '检查'));
    node.appendChild(reviewText('span', '', ' · ' + (check.value || '—')));
    box.appendChild(node);
  }
}

function renderReviewCompare() {
  const review = state.review || {};
  const source = byId('reviewCompareSource');
  if (source) source.textContent = (review.structure_source || '—') + ' · round ' + (review.round_id ?? '—') + ' · repair ' + (review.repair_count ?? 0);
  const origText = '无原图，请查看 PDF';
  const cmpText = '无 Ketcher 回画，请核查结构';
  reviewImageSlot(byId('reviewOriginalCrop'), review.original_crop_url || null, '原始 PDF 证据裁图', origText);
  reviewImageSlot(byId('reviewKetcherCompare'), review.compare_ketcher_url || review.compare_url || null, 'Ketcher 同视角回画图', cmpText);
  const note = byId('reviewCompareNote');
  if (note) {
    const text = review.hrms_status + ' · ' + (review.reporting?.reason || review.hrms_target?.quote || '');
    note.textContent = text; note.hidden = !text;
  }
  renderReviewChecks();
  renderReviewLiveCheck();
}

function renderReviewLiveCheck() {
  const node = byId('reviewLiveCheck'); if (!node) return;
  const out = state.reviewLiveCheck;
  if (out?.step_verify) {
    node.textContent = out.hrms_status + ' · ' + Object.entries(out.step_verify.layers).map(([k,v])=>k+' '+v.status).join(' · ');
    return;
  }
  if (!out) {
    node.className = 'cx-rc-live-text';
    const rv = state.review || {};
    const hasHrms = rv.hrms_status || (rv.hrms && rv.hrms.status) || (rv.hrms && rv.hrms.observed_mz != null);
    node.textContent = hasHrms
      ? '当前显示 P6-C 的 check-hrms；修改结构并采用后会实时重算，或点击“重算 verify-chem + check-hrms”。'
      : '尚无 HRMS 结果；先完成结构/证据提取，再对当前结构运行 verify-chem + check-hrms（不会写入数据库）。';
    return;
  }
  if (!out.ok) {
    node.className = 'cx-rc-live-text is-bad';
    node.textContent = '实时重算未通过：' + (out.error || out.error_code || '未知错误') + '（未写入数据库）';
    return;
  }
  const hrms = out.hrms || null;
  if (!hrms) {
    node.className = 'cx-rc-live-text is-ok';
    node.textContent = '实时校验：结构有效，但此条没有 HRMS 目标（未写入数据库）。';
    return;
  }
  const formula = hrms.formula_match === true ? '公式匹配' : (hrms.formula_match === false ? '公式不一致 · ' + (formatDeltaMap(hrms.formula_delta) || '原子组成不同') : '未报告公式');
  node.className = 'cx-rc-live-text ' + (hrms.status === 'MATCH' ? 'is-ok' : 'is-bad');
  node.textContent = '实时重算（未写入）· HRMS ' + hrms.status + ' · Δ ' + hrms.delta_ppm + ' ppm · ' + formula + ' · electron-corrected';
}

function reviewEvCard(kicker, title, tagText, tagCls, alert) {
  const card = reviewText('section', 'cx-ev-card' + (alert ? ' is-alert' : ''));
  const head = reviewText('div', 'cx-ev-head');
  const titles = reviewText('div', '');
  if (kicker) titles.appendChild(reviewText('span', 'cx-ev-kicker', kicker));
  titles.appendChild(reviewText('h3', 'cx-ev-title', title || ''));
  head.appendChild(titles);
  if (tagText) head.appendChild(reviewText('span', 'cx-ev-tag' + (tagCls ? ' ' + tagCls : ''), tagText));
  card.appendChild(head);
  return card;
}

function addEvKv(card, pairs) {
  const dl = reviewText('dl', 'cx-ev-kv');
  for (const [k, v] of pairs) { if (v === null || v === undefined || v === '') continue; dl.appendChild(reviewText('dt', '', k)); dl.appendChild(reviewText('dd', '', v)); }
  card.appendChild(dl); return dl;
}

function reviewDecisionLabel(decision) {
  return ({ confirm: '确认通过', reextract: '退回重提', reject: '作废', draft_edit: '保存草稿', needs_fix: '标记需修' })[decision] || decision || '—';
}

function renderReviewEvidence() {
  if (!REVIEW_MODE) return;
  const box = byId('reviewEvidenceBody'); if (!box) return;
  const review = state.review || {};
  const detail = state.detail || {};
  const payload = detail.payload || {};
  const packet = review.review_packet || null;
  const unitGap = review.unit_gap || null;
  const hrms = review.hrms || {};
  const checks = Array.isArray(review.edit_checks) ? review.edit_checks : [];
  box.replaceChildren();

  const diag = reviewText('details','cx-rc-live-text');
  diag.open = true;
  diag.appendChild(reviewText('summary','', (review.m4_frozen?'M4 冻结 · ':'') + review.light+' · '+review.hrms_status));
  const pre = reviewText('pre','',JSON.stringify({step_verify:review.step_verify,stereo_audit:review.stereo_audit,conditions:payload.conditions,yield:payload.yield_raw,notes:payload.notes},null,2));
  pre.style.cssText='white-space:pre-wrap;overflow-wrap:anywhere;max-height:240px;overflow:auto';
  diag.appendChild(pre);box.appendChild(diag);
  // 1. provenance / token ledger
  const cand = review.candidate_status || 'candidate';
  const c = reviewEvCard('AUDIT TRAIL', '审计总览', CANDIDATE_STATUS_LABELS[cand] || '候选待审',
    cand === 'needs_review' ? 'is-warn' : cand === 'verified' ? 'is-ok' : '');
  addEvKv(c, [
    ['文献', (detail.paper_short || '') + ' · ' + (detail.paper_id || '')],
    ['结构来源', review.structure_source || '—'],
    ['轮次', 'round ' + (review.round_id ?? '—') + ' · repair ' + (review.repair_count ?? 0)],
    ['原文证据', (review.evidence_count ?? (detail.evidence || []).length) + ' 条 · 审查日志 ' + ((review.audit_log || []).length) + ' 条'],
    ['Token 估算', ((review.token_usage || {}).total_tokens != null ? String(review.token_usage.total_tokens) + ' tokens（估算）' : '—')],
  ]);
  if (review.source_note) { const p = reviewText('p', 'cx-ev-copy', review.source_note); c.appendChild(p); }
  const rawRow = reviewText('div', 'cx-ev-btn-row');
  const rawBtn = reviewText('button', 'cx-ev-mini-btn', '查看原始 JSON'); rawBtn.type = 'button'; rawBtn.dataset.openRaw = '1'; rawRow.appendChild(rawBtn);
  c.appendChild(rawRow);
  box.appendChild(c);

  // 1b. structure-gap packet (coarse scheme / multi-product / cartoon)
  if (unitGap) {
    const gc2 = reviewEvCard('STRUCTURE GAP PACKET', '无法表示为单一反应 · 待拆单元', String(unitGap.suggested_action || 'NEEDS_REVIEW'), 'is-warn', true);
    gc2.appendChild(reviewText('p', 'cx-ev-copy', unitGap.summary || '该单元无法忠实压缩为单产物 + 反应物；未提交任何结构。'));
    addEvKv(gc2, [
      ['gap codes', (unitGap.gap_codes || []).join(' · ') || '—'],
      ['判据', unitGap.guard || 'no structure/SMILES committed; needs human split/re-extraction or reject'],
    ]);
    if (unitGap.notes) gc2.appendChild(reviewText('p', 'cx-ev-copy', unitGap.notes));
    for (const ev of (unitGap.evidence_refs || []).slice(0, 3)) {
      if (ev && ev.quote) gc2.appendChild(reviewText('blockquote', 'cx-ev-quote', ev.quote + '  — ' + (ev.doc_id || '') + ' p.' + (ev.page ?? '—')));
    }
    const row = reviewText('div', 'cx-ev-btn-row');
    const b = reviewText('button', 'cx-ev-mini-btn', '定位原文 / 页图'); b.type = 'button'; b.dataset.locate = 'entry'; row.appendChild(b); gc2.appendChild(row);
    box.appendChild(gc2);
  }

  // 2. HRMS gate / review packet
  if (packet) {
    const formulaBad = packet.formula_match === false;
    const c2 = reviewEvCard('HRMS REVIEW PACKET', formulaBad ? '分子式冲突 · 必须人工裁定' : 'HRMS 复核包', '不可自动通过', 'is-bad', true);
    const titleLine = reviewText('p', 'cx-ev-copy');
    titleLine.appendChild(reviewText('b', '', 'mass_match=' + String(packet.mass_match)));
    titleLine.appendChild(document.createTextNode(' · '));
    titleLine.appendChild(reviewText('b', '', 'formula_match=' + String(packet.formula_match)));
    titleLine.appendChild(document.createTextNode(' · Δ ' + (packet.delta_ppm ?? '—') + ' ppm'));
    c2.appendChild(titleLine);
    addEvKv(c2, [
      ['原文观测', (packet.observed_formula || '—') + ' · found ' + (packet.observed_mz ?? '—')],
      ['候选离子式', (packet.candidate_ion_formula || '—') + ' · calc ' + (packet.calc_mz ?? '—')],
      ['质量差', 'Δ ' + (packet.delta_da ?? '—') + ' Da · ' + (packet.delta_ppm ?? '—') + ' ppm'],
      ['原子差', formatDeltaMap(packet.formula_delta) || '—'],
      ['判据', packet.guard || 'can_be_auto_accepted=' + String(packet.can_be_auto_accepted)],
    ]);
    const pair = reviewText('p', 'cx-ev-quote', '原文 ' + (packet.observed_formula || '—') + ' → 候选离子式 ' + (packet.candidate_ion_formula || '—') + ' · 原子差 ' + (formatDeltaMap(packet.formula_delta) || '—'));
    c2.appendChild(pair);
    if (packet.evidence_ref && packet.evidence_ref.quote) {
      c2.appendChild(reviewText('p', 'cx-ev-copy', '“' + packet.evidence_ref.quote + '”'));
      const row = reviewText('div', 'cx-ev-btn-row');
      const b = reviewText('button', 'cx-ev-mini-btn', '定位 HRMS 原文（SI p.' + (packet.evidence_ref.page || '—') + '）');
      b.type = 'button'; b.dataset.locate = 'hrms'; row.appendChild(b); c2.appendChild(row);
    }
    if (packet.legacy_delta_ppm != null) {
      const d = document.createElement('details'); d.className = 'cx-ev-raw';
      d.appendChild(reviewText('summary', '', '旧口径溯源（不作为当前结论）'));
      d.appendChild(reviewText('p', 'cx-ev-detail', 'P2 包旧 Δ ' + packet.legacy_delta_ppm + ' ppm / ' + packet.legacy_delta_da + ' Da；当前 P4 电学修正 Δ ' + packet.delta_ppm + ' ppm · ' + packet.status + '。'));
      c2.appendChild(d);
    }
    box.appendChild(c2);
  } else if (!unitGap) {
    const hc = reviewEvCard('HRMS GATE', 'HRMS 门禁 · 当前无冲突复核包', (hrms.status || review.hrms_status || '—'), (hrms.status || '') === 'MATCH' ? 'is-ok' : 'is-warn');
    addEvKv(hc, [
      ['状态', (hrms.status || review.hrms_status || '—') + ' · ' + (hrms.adduct || packet?.adduct || '—')],
      ['观测 → 计算', (hrms.observed_mz ?? '—') + ' → ' + (hrms.calc_mz ?? '—') + ' · Δ ' + (hrms.delta_ppm ?? '—') + ' ppm'],
      ['公式', 'mass_match=' + String(hrms.mass_match) + ' · formula_match=' + String(hrms.formula_match) + ' · ' + (hrms.formula_relation || '—')],
    ]);
    box.appendChild(hc);
  }

  // 3. gate checklist
  const gc = reviewEvCard('GATE CHECKLIST', '门禁清单', checks.filter((x) => x.ok === false).length ? '存在未通过项' : '按当前记录', checks.some((x) => x.ok === false) ? 'is-warn' : 'is-ok');
  const gl = reviewText('ul', 'cx-ev-list');
  for (const chk of checks) {
    const li = reviewText('li', chk.ok === false ? 'is-bad' : chk.ok === null ? 'is-warn' : '');
    li.appendChild(reviewText('b', '', (chk.ok === true ? '✓ ' : chk.ok === false ? '✗ ' : '? ') + (chk.label || chk.key)));
    li.appendChild(document.createTextNode(' — ' + (chk.value || '—')));
    if (chk.detail) li.appendChild(reviewText('div', 'cx-ev-detail', chk.detail));
    gl.appendChild(li);
  }
  gc.appendChild(gl); box.appendChild(gc);

  // 4. verbatim quotes
  const vq = reviewEvCard('AGENT 3 · VERBATIM QUOTES', '原文逐字引文（quote grounding）', (review.verbatim_quotes || []).length + ' 条', '');
  if ((review.verbatim_quotes || []).length) {
    (review.verbatim_quotes || []).forEach((q, idx) => {
      const quote = reviewText('blockquote', 'cx-ev-quote', q.quote || '');
      const meta = reviewText('div', 'cx-ev-detail', (q.doc_id || '—') + ' · p.' + (q.page ?? '—') + ' · ' + (q.field_path || q.source || 'evidence'));
      const btn = reviewText('button', 'cx-ev-mini-btn', '定位这段原文'); btn.type = 'button'; btn.dataset.quoteIndex = String(idx);
      const row = reviewText('div', 'cx-ev-btn-row'); row.appendChild(btn);
      const wrap = reviewText('div', ''); wrap.append(meta, quote, row); vq.appendChild(wrap);
    });
  } else vq.appendChild(reviewText('p', 'cx-ev-empty', '暂无逐字引文记录。'));
  box.appendChild(vq);

  // 5. recrop history
  const rc = reviewEvCard('RECROP HISTORY', 'RECROP 重裁历史', (review.recrop_count || 0) + ' 次', (review.recrop_count || 0) ? 'is-warn' : '');
  if ((review.recrop_history || []).length) {
    review.recrop_history.forEach((rec, idx) => {
      const rv = (rec && rec.review) || {};
      const li = reviewText('div', '');
      const line = reviewText('p', 'cx-ev-copy');
      line.appendChild(reviewText('b', '', '第 ' + (idx + 1) + ' 次 RECROP'));
      line.appendChild(document.createTextNode(' · ' + (rv.verdict || '—') + ' · ' + ((rv.issues || []).join(', ') || '—')));
      li.appendChild(line);
      addEvKv(li, [['重裁 bbox', JSON.stringify(rec.bbox || [])], ['旧并排图', String(rec.previous_compare || '').split(/[\\/]/).pop() || '—'], ['新裁图', String(rec.path || '').split(/[\\/]/).pop() || '—']]);
      if (rv.notes) li.appendChild(reviewText('blockquote', 'cx-ev-quote', rv.notes));
      const row = reviewText('div', 'cx-ev-btn-row');
      const b = reviewText('button', 'cx-ev-mini-btn', '回到 PDF 定位重裁区域'); b.type = 'button'; b.dataset.locate = 'yield'; row.appendChild(b);
      li.appendChild(row); rc.appendChild(li);
      if (idx < review.recrop_history.length - 1) { const hr = document.createElement('hr'); rc.appendChild(hr); }
    });
    const vr = review.visual_review || {};
    if (vr.verdict) rc.appendChild(reviewText('p', 'cx-ev-copy', '重裁后最终视觉复核：' + vr.verdict + (vr.confidence != null ? '（confidence ' + vr.confidence + '）' : '') + ' · round ' + (vr.round ?? '—')));
  } else rc.appendChild(reviewText('p', 'cx-ev-empty', '无重裁历史：视觉复核未触发 CROP_CLIPPED / RECROP。'));
  box.appendChild(rc);

  // 6. Agent 1 audit
  const audit = review.audit || {};
  const findings = Array.isArray(audit.findings) ? audit.findings : [];
  const dispatch = Array.isArray(audit.dispatch) ? audit.dispatch : [];
  const ac = reviewEvCard('AGENT 1 · AUDIT', 'Agent 1 审计发现与 dispatch', findings.length + ' findings · ' + dispatch.length + ' dispatch', '');
  if (findings.length) {
    const ul = reviewText('ul', 'cx-ev-list');
    for (const f of findings) {
      const li = reviewText('li', f.kind === 'conflict' ? 'is-bad' : f.kind === 'gap' ? 'is-warn' : '');
      const d = document.createElement('details'); if (f.kind === 'conflict') d.open = true;
      d.appendChild(reviewText('summary', '', (f.kind || 'info') + ' · ' + (f.label || '—')));
      d.appendChild(reviewText('p', 'cx-ev-copy', f.detail || ''));
      li.appendChild(d); ul.appendChild(li);
    }
    ac.appendChild(ul);
  } else ac.appendChild(reviewText('p', 'cx-ev-empty', '无 Agent 1 finding。'));
  if (dispatch.length) {
    const ul = reviewText('ul', 'cx-ev-list');
    for (const d of dispatch) {
      const li = reviewText('li', d.action && d.action !== 'none' ? 'is-warn' : '');
      li.appendChild(reviewText('b', '', (d.label || '—') + ' · ' + (d.action || 'none')));
      if (d.reason) { const det = document.createElement('details'); det.appendChild(reviewText('summary', '', 'dispatch 理由')); det.appendChild(reviewText('p', 'cx-ev-copy', d.reason)); li.appendChild(det); }
      ul.appendChild(li);
    }
    ac.appendChild(ul);
  }
  if (audit.notes) { const det = document.createElement('details'); det.className = 'cx-ev-raw'; det.appendChild(reviewText('summary', '', '审计说明（notes）')); det.appendChild(reviewText('p', 'cx-ev-detail', audit.notes)); ac.appendChild(det); }
  box.appendChild(ac);

  // 7. human review log
  const logs = Array.isArray(review.audit_log) ? review.audit_log : [];
  const lc = reviewEvCard('HUMAN REVIEW LOG', '人工审核日志', logs.length + ' 条', logs.length ? 'is-ok' : '');
  if (logs.length) {
    const ul = reviewText('ul', 'cx-ev-list');
    for (const log of logs) {
      const li = reviewText('li', '');
      li.appendChild(reviewText('b', '', 'rev' + (log.revision ?? '?') + ' · ' + reviewDecisionLabel(log.decision) + ' · ' + (log.reviewer || '—')));
      li.appendChild(document.createTextNode(' · ' + (log.reviewed_at || '—')));
      li.appendChild(reviewText('div', 'cx-ev-detail', 'base rev ' + (log.base_revision ?? '?') + ' · source ' + (log.source || '—') + (log.changes && Object.keys(log.changes).length ? ' · changes ' + JSON.stringify(log.changes).slice(0, 300) : '')));
      ul.appendChild(li);
    }
    lc.appendChild(ul);
  } else lc.appendChild(reviewText('p', 'cx-ev-empty', '尚无人工审核记录。四个动作提交后会在此追加 review 行与审计时间。'));
  box.appendChild(lc);

  const cnt = byId('reviewEvidenceCount'); if (cnt) cnt.textContent = String((detail.evidence || []).length);
}

function renderReviewPanels() {
  if (!REVIEW_MODE) return;
  const hasReview = !!(state.detail && state.review);
  const scheme = byId('reviewScheme'); if (scheme) scheme.hidden = !hasReview;
  const compare = byId('reviewCompare'); if (compare) compare.hidden = !hasReview;
  const tabs = byId('reviewRightTabs'); if (tabs) tabs.hidden = !hasReview;
  const actions = byId('reviewActions'); if (actions) actions.hidden = !hasReview;
  if (!hasReview) { byId('reviewEvidence').hidden = true; return; }
  renderReviewScheme();
  renderReviewCompare();
  renderReviewEvidence();
  setReviewRightTab(state.reviewRightTab === 'evidence' ? 'evidence' : 'pdf');
}

function setReviewRightTab(tab) {
  if (!REVIEW_MODE) return;
  const isEvidence = tab === 'evidence';
  state.reviewRightTab = isEvidence ? 'evidence' : 'pdf';
  const pdfPanel = byId('pdfPanel'); if (!pdfPanel) return;
  const evidence = byId('reviewEvidence'); if (evidence) evidence.hidden = !isEvidence;
  for (const sel of ['.cx-pdf-toolbar', '#pdfStage', '.cx-pdf-footer']) {
    const node = qs(sel, pdfPanel); if (node) node.hidden = isEvidence;
  }
  const pdfTab = byId('rvPdfTab'), evTab = byId('rvEvidenceTab');
  if (pdfTab) { pdfTab.classList.toggle('is-active', !isEvidence); pdfTab.setAttribute('aria-selected', String(!isEvidence)); }
  if (evTab) { evTab.classList.toggle('is-active', isEvidence); evTab.setAttribute('aria-selected', String(isEvidence)); }
}

async function jumpToEvidenceTarget(target) {
  if (!pane || !target) return;
  try {
    if (target.doc_id) {
      const docs = (state.detail && state.detail.documents) || [];
      const st = pane.getState ? pane.getState() : null;
      if (docs.some((d) => d.doc_id === target.doc_id) && (!st || st.docId !== target.doc_id)) {
        await pane.switchToDoc(target.doc_id, { fromTab: true });
      }
    }
  } catch (err) { console.warn('[chemex] switch doc for evidence failed', err); }
  if (target.evidence_id !== undefined && target.evidence_id !== null) {
    pane.focusEvidenceById(String(target.evidence_id), { center: true, flash: true });
  } else if (target.page) {
    pane.scrollToPage(Number(target.page), { center: true });
  }
}

async function locateField(category) {
  if (!REVIEW_MODE) return;
  const targets = (state.review && state.review.field_targets) || {};
  let target = targets[category];
  if (!target && category === 'hrms' && state.review && state.review.review_packet && state.review.review_packet.evidence_ref) {
    const ref = state.review.review_packet.evidence_ref;
    target = { doc_id: ref.doc_id, page: ref.page, bbox: ref.bbox, quote: ref.quote };
  }
  if (!target && category === 'entry') target = targets.yield || targets.conditions || targets.hrms || null;
  if (!target) { showToast('该字段尚无原文定位锚点（可能缺少 bbox 或证据）', 'warn', 3000); return; }
  setReviewRightTab('pdf');
  await jumpToEvidenceTarget(target);
}

function reviewFindEvidenceForQuote(quote, docId, page) {
  const list = (state.detail && state.detail.evidence) || [];
  const norm = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const q = norm(quote);
  if (!q) return null;
  const sameDoc = (ev) => (!docId || String(ev.doc_id) === String(docId));
  let ev = list.find((x) => sameDoc(x) && (Number(x.physical_page) === Number(page) || !page) && (norm(x.source_text).includes(q) || q.includes(norm(x.source_text).slice(0, 80))));
  if (!ev) ev = list.find((x) => sameDoc(x) && norm(x.source_text).includes(q.slice(0, 60)));
  if (!ev) ev = list.find((x) => norm(x.source_text).includes(q.slice(0, 60)));
  return ev || null;
}

async function jumpToQuote(index) {
  const quotes = (state.review && state.review.verbatim_quotes) || [];
  const q = quotes[Number(index) || 0]; if (!q) return;
  setReviewRightTab('pdf');
  const ev = reviewFindEvidenceForQuote(q.quote, q.doc_id, q.page);
  if (ev) { await jumpToEvidenceTarget({ doc_id: ev.doc_id, page: ev.physical_page, evidence_id: ev.evidence_id }); return; }
  await jumpToEvidenceTarget({ doc_id: q.doc_id, page: q.page });
}

async function jumpToEvidenceId(evidenceId) {
  const ev = ((state.detail && state.detail.evidence) || []).find((x) => String(x.evidence_id) === String(evidenceId));
  if (!ev) return;
  setReviewRightTab('pdf');
  await jumpToEvidenceTarget({ doc_id: ev.doc_id, page: ev.physical_page, evidence_id: ev.evidence_id });
}

async function runLiveRecheck() {
  if (!REVIEW_MODE || !state.detail || !state.structure) return;
  const smiles = state.structure.reactionSmiles;
  if (!smiles) { showToast('当前没有可用结构 SMILES，无法重算', 'warn', 2600); return; }
  const rid = state.currentId; const seq = ++state.reviewLiveSeq;
  const node = byId('reviewLiveCheck');
  if (node) { node.className = 'cx-rc-live-text'; node.textContent = '正在实时调用 verify-chem + check-hrms…'; }
  const btn = byId('rvRecheckBtn'); if (btn) btn.disabled = true;
  try {
    const out = await api('/api/review/recheck', { method: 'POST', timeoutMs: 30000, body: { reaction_id: rid, smiles } });
    if (seq !== state.reviewLiveSeq || state.currentId !== rid) return;
    state.reviewLiveCheck = out; renderReviewLiveCheck();
  } catch (err) {
    if (seq !== state.reviewLiveSeq || state.currentId !== rid) return;
    state.reviewLiveCheck = { ok: false, error: (err && err.message) || String(err), error_code: 'RECHECK_REQUEST_FAILED' };
    renderReviewLiveCheck();
  } finally {
    if (btn) btn.disabled = false;
  }
}

function onReviewEditConfirm() {
  if (!REVIEW_MODE || !state.detail || state.writing) return;
  if (state.dirty) { openConfirmDialog(); return; }
  openStructureDialog('ketcher');
  showToast('已打开 Ketcher。修改并“采用此结构并预览”后，再点“修改后确认”提交入库。', 'info', 4500);
}

function applyReviewModeChrome() {
  if (!REVIEW_MODE) return;
  const set = (id, text) => { const n = byId(id); if (n) n.textContent = text; };
  set('rejectDialogTitle', '作废这条候选？');
  set('rejectGo', '作废');
  set('reextractDialogTitle', '退回重提？');
  set('reextractGo', '退回重提');
  set('confirmGo', '确认通过');
  const intro = qs('#rejectDialog .cx-reject-body p');
  if (intro) intro.textContent = '作废后这条候选会标记为「已作废」，必须填写原因。当前未保存的字段与结构修改会一并保存。';
  const confirmIntro = qs('#confirmDialog .cx-confirm-warning p');
  if (confirmIntro) confirmIntro.textContent = '确认将写入论文审核表，提升后才进入生产库，并记录审核人、版本、请求号与审计日志。Agent 不代签。';
  const ck = qs('#confirmDialog .cx-confirm-check span');
  if (ck) ck.textContent = '我已对照右侧原文定位与审计证据，核对反应结构、底物、产率、条件与选择性；确认这是人工审核决定。';
}

function bindReviewEvents() {
  const on = (id, ev, fn) => { const n = byId(id); if (n) n.addEventListener(ev, fn); };
  for(const id of ['p6Light','p6Tier']) on(id,'change',async()=>{recomputeFiltered();renderReviewQueue();if(state.filtered.length) await selectReaction(state.filtered[0].reaction_id,{push:true});});
  on('reviewSelectAll', 'click', () => { if (!state.loading && !state.writing) void changePaperFilter(''); });
  on('reviewStatusChips', 'click', (e) => {
    const b = e.target.closest('.cx-rq-chip'); if (b) void changeStatusFilter(b.dataset.reviewStatus);
  });
  on('reviewQueuePapers', 'click', (e) => {
    const head = e.target.closest('[data-review-paper]');
    if (head) {
      const pid = head.dataset.reviewPaper;
      if (state.paperFilter === pid) void changePaperFilter(''); else void changePaperFilter(pid);
      return;
    }
    const row = e.target.closest('.cx-rq-row');
    if (row) {
      const id = row.dataset.reactionId;
      if (id && id !== state.currentId) void selectReaction(id, { push: true }).then((ok) => { if (ok) { try { byId('currentId').focus({ preventScroll: true }); } catch { /* ignore */ } } });
    }
  });
  on('reviewSchemeCanvas', 'click', (e) => {
    if (e.target && e.target.tagName === 'IMG') { try { openSchemeLightbox(); } catch { /* ignore */ } }
  });
  on('reviewCompare', 'click', (e) => {
    const loc = e.target.closest('[data-locate]'); if (loc) { e.preventDefault(); void locateField(loc.dataset.locate); return; }
    if (e.target.closest('[data-open-evidence]')) setReviewRightTab('evidence');
  });
  on('reviewEvidenceBody', 'click', (e) => {
    const loc = e.target.closest('[data-locate]');
    if (loc) { e.preventDefault(); void locateField(loc.dataset.locate); return; }
    const q = e.target.closest('[data-quote-index]');
    if (q) { void jumpToQuote(q.dataset.quoteIndex); return; }
    const ev = e.target.closest('[data-locate-evidence]');
    if (ev) { void jumpToEvidenceId(ev.dataset.locateEvidence); return; }
    if (e.target.closest('[data-open-raw]')) openRawJsonDialog();
  });
  on('rvPdfTab', 'click', () => setReviewRightTab('pdf'));
  on('rvEvidenceTab', 'click', () => setReviewRightTab('evidence'));
  on('rvKetcherBtn', 'click', () => openStructureDialog('ketcher'));
  on('rvRecheckBtn', 'click', () => { void runLiveRecheck(); });
  on('rvConfirm', 'click', () => openConfirmDialog());
  on('rvEditConfirm', 'click', onReviewEditConfirm);
  on('rvRequeue', 'click', () => openReextractDialog());
  on('rvReject', 'click', () => openRejectDialog());
  on('currentId', 'click', () => { void locateField('entry'); });
  on('statusPill', 'click', () => { void locateField('entry'); });
  const form = byId('fieldsForm');
  if (form) form.addEventListener('click', (e) => {
    const t = e.target; if (!(t instanceof Element)) return;
    const label = t.closest('label.cx-metric-label, .cx-conditions-card .cx-card-title');
    if (!label) return;
    if (label.closest('.cx-metric-yield')) { e.preventDefault(); void locateField('yield'); }
    else if (label.closest('.cx-conditions-card')) { e.preventDefault(); void locateField('conditions'); }
  });
}

// ------------------------------------------------------- boot
async function boot() {
  if (REVIEW_MODE) document.documentElement.classList.add('cx-review-mode');
  initTheme();
  initSplit();
  const isMac = /Mac|iPhone|iPad|iPod/i.test((navigator.platform || '') + ' ' + (navigator.userAgent || ''));
  const confirmKbd = byId('confirmKbd'); if (confirmKbd) confirmKbd.textContent = isMac ? '⌘↵' : 'Ctrl↵';
  const saveKbd = byId('saveKbd'); if (saveKbd) saveKbd.textContent = isMac ? '⌘ S' : 'Ctrl S';
  pane = new PdfReviewPane(document, {
    onEvidenceFocus: (id) => { state.evidenceActiveId = id === null || id === undefined ? null : String(id); },
    onError: (message) => showToast(message, 'error', 5000),
    embed: EMBED_PANEL,
    onJumpPdf: (payload) => { state.lastJumpPdf = payload; },
  });
  applyReviewModeChrome();
  bindEvents();
  window.__chemexPane = pane;
  try {
    const wb = await api(workbenchListPath(), { timeoutMs: 20000 });
    assignWorkbench(wb);
    await applyRouteFromUrl({ initial: true });
    state.ready = true;
    if (EMBED_PANEL && state.pendingEmbedPaper) {
      const pending = state.pendingEmbedPaper;
      state.pendingEmbedPaper = null;
      await loadPaper(pending.paperId, { paperTitle: pending.paperTitle });
    }
    state.initialized = true;
  } catch (err) {
    state.initialized = true; state.ready = true; state.loading = false; state.loadError = err && err.message ? err.message : String(err);
    byId('reviewLoading').hidden = true; byId('reviewBody').hidden = true; byId('emptyReview').hidden = false;
    byId('emptyReviewTitle').textContent = '工作台连接失败';
    byId('emptyReviewDetail').textContent = '无法读取本机 ChemEx 审核服务：' + state.loadError + ' 请在项目根目录运行 start_review.bat 后刷新。';
    byId('clearFilters').hidden = true;
    if (pane) pane.clear('工作台连接失败');
    byId('statusPill').textContent = '离线';
    showToast('无法连接审核服务', 'error', 6000);
  }
  notifyEmbedReady();
}

function getPublicState() {
  const p = pane ? pane.getState() : null;
  const item = state.list.find((r) => r.reaction_id === state.currentId) || state.currentList || null;
  return {
    currentId: state.currentId,
    paperId: state.detail ? state.detail.paper_id : (item ? item.paper_id : null),
    paperShort: state.detail ? (state.detail.paper_short || shortPaper(state.detail.paper_id)) : (item ? item.paper_short : null),
    revision: state.detail ? state.detail.revision : null,
    reviewStatus: state.detail ? state.detail.review_status : (item ? item.review_status : null),
    stateKind: state.detail ? state.detail.state_kind : (item ? item.state_kind : null),
    stateLabel: state.detail ? state.detail.state_label : (item ? item.state_label : null),
    dirty: state.dirty, loading: state.loading, writing: state.writing,
    paperFilter: state.paperFilter, statusFilter: state.statusFilter,
    filteredIds: state.filtered.map((r) => r.reaction_id),
    filteredCount: state.filtered.length, total: state.list.length,
    progress: progressFor(state.currentId),
    flags: state.flags.slice(),
    structureStatus: state.structure ? state.structure.status : null,
    structureSmiles: state.structure ? state.structure.reactionSmiles : null,
    structureDirty: !!(state.structure && state.structure.dirty),
    evidenceActiveId: state.evidenceActiveId,
    evidenceCount: state.detail ? (state.detail.evidence || []).length : 0,
    schemeZoom: state.schemeZoom,
    embed: EMBED_PANEL,
    embedPanel: EMBED_PANEL,
    embedPaperId: EMBED_PANEL ? (state.embedPaperId || state.paperFilter || null) : null,
    embedPaperTitle: state.embedPaperTitle || '',
    embedReady: EMBED_PANEL && state.ready,
    lastJumpPdf: state.lastJumpPdf,
    pane: p,
    loadError: state.loadError,
  };
}

window.__chemex = {
  getState: getPublicState,
  selectReaction: (id, options) => selectReaction(id, options),
  changedPaperFilter: (value) => changePaperFilter(value),
  changedStatusFilter: (status) => changeStatusFilter(status),
  loadPaper: (paperId, options) => loadPaper(paperId, options),
  notifyReady: () => notifyEmbedReady(),
  get embed() { return EMBED_PANEL; },
  get pane() { return pane; },
};
window.__chemex.ready = boot();

export { getPublicState };
