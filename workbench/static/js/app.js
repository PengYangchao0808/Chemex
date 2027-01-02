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

const FORM_KEYS = ['yield_raw', 'yield_value', 'yield_type', 'yield_scope', 'outcome', 'ee', 'dr', 'ez', 'solvent', 'temperature_c', 'time_h', 'scale_mmol', 'reaction_role', 'notes', 'reagents'];
const SCALAR_FIELDS = ['temperature_c', 'time_h', 'scale_mmol'];
const CLICK_EDIT_FIELDS = new Set(['yield_raw', 'yield_value', 'ee', 'dr', 'ez', 'temperature_c', 'time_h', 'scale_mmol']);
const FIELD_INPUT_ID = {
  yield_raw: 'yieldRawInput', yield_value: 'yieldValueInput', yield_type: 'yieldTypeSelect', yield_scope: 'yieldScopeSelect',
  outcome: 'outcomeSelect', ee: 'eeInput', dr: 'drInput', ez: 'ezInput', solvent: 'condInlineInput', temperature_c: 'temperatureInput',
  time_h: 'timeInput', scale_mmol: 'scaleInput', reaction_role: 'roleInput', notes: 'notesInput',
};
const V23_MODE = (() => {
  try {
    const params = new URLSearchParams(location.search);
    return params.get('v23') === '1' && params.get('review') !== '1';
  } catch { return false; }
})();
const REVIEW_MODE = (() => {
  try {
    const sp = new URLSearchParams(location.search);
    return !V23_MODE && sp.get('review') !== '0';
  } catch { return false; }
})();
const VALID_STATUS_FILTERS = new Set(['all', 'pending', 'flagged', 'missing', 'confirmed', 'candidate', 'needs_review', 'verified', 'rejected']);
const CANDIDATE_STATUS_LABELS = { candidate: '候选待审', needs_review: '需复核', verified: '已确认通过', rejected: '已作废' };
function workbenchListPath() {
  if (REVIEW_MODE) return '/api/review/workbench?status=all';
  if (V23_MODE) return '/api/workbench?subset=' + encodeURIComponent(state.v23Subset || 'all');
  return '/api/workbench';
}
function reactionDetailPath(id) {
  const encoded = encodeURIComponent(id);
  return (REVIEW_MODE ? '/api/review/reaction?rxn=' : '/api/reaction?rxn=') + encoded;
}
const ZOOM_MIN = 0.5;
const ZOOM_MAX = 5.0;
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
  list: [], papers: [], filtered: [], paperFilter: '', statusFilter: V23_MODE ? 'pending' : 'all',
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
  review: null, reviewLiveCheck: null, reviewLiveSeq: 0, reviewSourceTab: 'pdf',
  showComparison: false,
  v23Subset: (() => { try { return new URLSearchParams(location.search).get('mode') === 'blind60' ? 'blind60' : 'all'; } catch { return 'all'; } })(),
  v23Active: V23_MODE,
  v23Groups: null,
  v23ViewMode: 'aggregated',
  v23ScreenFilter: 'pending',
  revealedFields: new Set(),
  lastErrorSet: null,
  detailCache: new Map(), detailEpoch: 0,
  prefetchInFlight: new Set(),
  lastSchemeRawKey: null,
  lastGroupId: null,
  progressBarTimer: null,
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

function showToast(message, kind = 'ok', duration = 3600, action = null) {
  const region = byId('toastRegion');
  if (!region) return;
  const toast = document.createElement('div');
  toast.className = 'cx-toast' + (kind === 'error' ? ' is-error' : kind === 'warn' ? ' is-warn' : '');
  toast.setAttribute('role', kind === 'error' ? 'alert' : 'status');
  const text = document.createElement('span');
  text.textContent = String(message);
  toast.appendChild(text);
  if (action && action.label && typeof action.onClick === 'function') {
    const actBtn = document.createElement('button');
    actBtn.type = 'button';
    actBtn.className = 'cx-toast-undo';
    actBtn.textContent = String(action.label);
    actBtn.addEventListener('click', () => {
      toast.remove();
      void action.onClick();
    });
    toast.appendChild(actBtn);
  }
  const close = document.createElement('button');
  close.type = 'button'; close.className = 'cx-toast-close'; close.setAttribute('aria-label', '关闭通知'); close.textContent = '×';
  close.addEventListener('click', () => toast.remove());
  toast.appendChild(close);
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
  const rawEz = str((payload && payload.selectivity && payload.selectivity.ez) || (payload && payload._ez) || '');
  return {
    yield_raw: str(d.yield_raw), yield_value: str(d.yield_value), yield_type: str(d.yield_type), yield_scope: str(d.yield_scope),
    outcome: d.outcome || 'not_reported', ee: str(d.ee), dr: str(d.dr), ez: rawEz, solvent: str(d.solvent),
    temperature_c: str(d.temperature_c), time_h: str(d.time_h), scale_mmol: str(d.scale_mmol), reaction_role: str((payload || {}).reaction_role), notes: d.notes || '',
    reagents: Array.isArray(d.reagents) ? d.reagents.slice() : [],
  };
}

function typedBaseline(payload) {
  const d = draftFromPayload(payload || {});
  return {
    yield_raw: d.yield_raw ?? null, yield_value: d.yield_value ?? null, yield_type: d.yield_type ?? null, yield_scope: d.yield_scope ?? null,
    outcome: d.outcome || 'not_reported', ee: d.ee ?? null, dr: d.dr ?? null, ez: (payload && payload.selectivity && payload.selectivity.ez) ?? null, solvent: d.solvent ?? null,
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
    case 'ez':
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
      if (/^[+-]?\d+(?:\.\d+)?\s*(?:°\s*c|℃)?\s*(?:→|->|–|—|-|~|to)\s*(?:r\.?\s*t\.?|room temperature|reflux|[+-]?\d+(?:\.\d+)?\s*(?:°\s*c|℃)?)$/i.test(text)) {
        return { ok: true, value: text };
      }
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
  if (byId('ezInput')) byId('ezInput').value = form.ez || '';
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
  if (!reviewReady() || !state.form) return;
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
  if (!reviewReady() || !state.form) return;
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
  if (/microwave|\bmw\b|\b\d+(?:\.\d+)?\s*[wv]\b|watt|volt|ultrasound|sonicat|ball[\s-]*mill|grinding/i.test(s)) return 'additive';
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
  const v23Meta = state.detail && state.detail.v23_meta ? state.detail.v23_meta : null;
  const substeps = v23Meta && Array.isArray(v23Meta.substeps) ? v23Meta.substeps : [];
  const isMulti = !!(v23Meta && substeps.length > 1);
  const topAddBtn = byId('btnAddCondition');
  if (topAddBtn) topAddBtn.hidden = isMulti;
  holder.replaceChildren();
  holder.hidden = isMulti;
  if (!isMulti) {
    let renderedRows = 0;
    for (const group of CONDITION_GROUPS) {
      const hasItems = group.key === 'solvent' ? !!solvent : groups[group.key].length > 0;
      const editingHere = !!(ce && ((ce.kind === 'solvent' && group.key === 'solvent') || (ce.kind === 'reagent' && ce.group === group.key)));
      if (v23Meta && !hasItems && !editingHere) continue;
      renderedRows += 1;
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
    if (v23Meta && renderedRows === 0) {
      const emptyNote = document.createElement('span');
      emptyNote.className = 'cx-cond-empty';
      emptyNote.textContent = '未提取到结构化条件（点击右上角 + 添加）';
      holder.appendChild(emptyNote);
    }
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
  const subEl = byId('condSubsteps');
  if (subEl) {
    const meta = state.detail && state.detail.v23_meta ? state.detail.v23_meta : null;
    const subs = meta && Array.isArray(meta.substeps) ? meta.substeps : [];
    if (subs.length > 1) {
      subEl.replaceChildren();
      const hdr = document.createElement('div'); hdr.className = 'cx-substeps-head';
      hdr.textContent = '分步条件（检测到 ' + (meta.step_count || subs.length) + ' 步序列转化 · 总收率不可当单步）';
      subEl.appendChild(hdr);
      for (const st of subs) {
        const sc = st.conditions || {};
        const row = document.createElement('div'); row.className = 'cx-substep-row';
        const idx = document.createElement('span'); idx.className = 'cx-substep-idx';
        idx.textContent = 'Step ' + st.step_index + (st.reaction_type ? ' · ' + st.reaction_type : '');
        const chips = document.createElement('div'); chips.className = 'cx-substep-chips';
        const addChip = (label, cls = '') => {
          const ch = document.createElement('span');
          ch.className = 'cx-substep-chip' + (cls ? ' ' + cls : '');
          ch.textContent = label;
          chips.appendChild(ch);
        };
        for (const r of (sc.reagents || [])) addChip(r, 'is-reagent');
        if (sc.solvent) addChip(sc.solvent, 'is-solvent');
        if (sc.temperature_c !== null && sc.temperature_c !== undefined && sc.temperature_c !== '') {
          const tText = typeof sc.temperature_c === 'number' ? sc.temperature_c + ' °C' : String(sc.temperature_c);
          addChip(tText, 'is-temp');
        }
        if (sc.time_h !== null && sc.time_h !== undefined && sc.time_h !== '') {
          const hText = typeof sc.time_h === 'number' ? sc.time_h + ' h' : String(sc.time_h);
          addChip(hText, 'is-time');
        }
        if (!chips.children.length && sc.conditions_raw) addChip(sc.conditions_raw);
        if (st.yield_raw) addChip('收率 ' + st.yield_raw, 'is-yield');
        row.append(idx, chips);
        subEl.appendChild(row);
      }
      subEl.hidden = false;
    } else {
      subEl.replaceChildren();
      subEl.hidden = true;
    }
  }
  const rawLine = byId('condRawLine');
  if (rawLine) {
    const rawText = String(c.conditions_raw || '').trim();
    if (rawText) {
      rawLine.replaceChildren();
      const k = document.createElement('span'); k.className = 'cx-cond-raw-key'; k.textContent = '原文';
      const v = document.createElement('span'); v.className = 'cx-cond-raw-val'; v.textContent = rawText;
      rawLine.append(k, v); rawLine.hidden = false;
    } else {
      rawLine.hidden = true;
    }
  }
}
function focusCondInline(selectAll = true) {
  setTimeout(() => {
    const input = byId('condInlineInput'); if (!input) return;
    try { input.focus(); if (selectAll) input.select(); } catch { /* ignore */ }
  }, 0);
}
function beginReagentEdit(index) {
  if (!reviewReady() || !state.form) return;
  const list = Array.isArray(state.form.reagents) ? state.form.reagents : [];
  if (index < 0 || index >= list.length) return;
  const value = String(list[index] == null ? '' : list[index]);
  state.conditionEdit = { kind: 'reagent', mode: 'edit', index: index, group: classifyReagent(value), value: value };
  renderConditionPills(); focusCondInline(true);
}
function beginReagentAdd(group) {
  if (!reviewReady() || !state.form) return;
  if (!['catalyst', 'additive', 'solvent'].includes(group)) group = 'additive';
  if (group === 'solvent') { beginSolventEdit(); return; }
  state.conditionEdit = { kind: 'reagent', mode: 'add', index: null, group: group, value: '' };
  renderConditionPills(); focusCondInline(true);
}
function beginSolventEdit() {
  if (!reviewReady() || !state.form) return;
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
  const isV23 = !!(state.detail && state.detail.v23_meta);
  if (!errKey && !isV23) {
    if (key === 'solvent' && text('solvent') === '') marks.push({ text: '缺失', cls: 'amber', title: '条件字段“溶剂”为空：请核对原文，或记录为未报告。' });
    if (key === 'temperature_c') {
      if (text('temperature_c') === '') marks.push({ text: '缺失', cls: 'amber', title: '条件字段“温度”为空：请核对原文，或记录为未报告。' });
      else { const n = Number(text('temperature_c')); if (Number.isFinite(n) && n < 0) marks.push({ text: '负温', cls: 'amber', title: '负温度（' + n + ' °C）：请核对低温条件与原文。' }); }
    }
    if (key === 'time_h' && text('time_h') === '') marks.push({ text: '缺失', cls: 'amber', title: '条件字段“时间”为空：请核对原文，或记录为未报告。' });
  } else if (!errKey && key === 'temperature_c' && text('temperature_c') !== '') {
    const n = Number(text('temperature_c')); if (Number.isFinite(n) && n < 0) marks.push({ text: '负温', cls: 'amber', title: '负温度（' + n + ' °C）：请核对低温条件与原文。' });
  }
  let present = false; let anchored = true;
  if (key === 'yield_raw') { present = !!(text('yield_raw') || text('yield_value')); anchored = state.anchors.yield; }
  else if (key === 'ee' || key === 'dr' || key === 'ez') { present = !!text(key); anchored = state.anchors.selectivity; }
  else if (key === 'outcome') { present = state.form.outcome !== 'not_reported'; anchored = state.anchors.yield; }
  else if (key === 'solvent' || key === 'temperature_c' || key === 'time_h') { present = !!text(key); anchored = state.anchors.conditions; }
  else if (key === 'reaction_role') { present = !!text('reaction_role'); anchored = state.anchors.role; }
  if (!isV23 && present && !anchored) marks.push({ text: '无锚点', cls: 'amber', title: '该字段当前没有 evidence.field_path 原文锚点，请人工对照原文。' });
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

function reviewReady() {
  return !state.loading && !state.writing && !!state.currentId &&
    state.detail?.reaction_id === state.currentId &&
    Number.isInteger(state.revision) && state.revision === state.detail.revision;
}

function setReviewWriting(writing) {
  state.writing = writing;
  updateActionButtons();
  if (!writing && state.v23Active && state.detail) renderV23GroupCard();
}

function updateActionButtons() {
  const enabled = reviewReady();
  for (const id of ['btnSave', 'btnNeedsFix', 'btnReject', 'btnConfirm', 'btnSkip', 'rawJsonBtn', 'reextractBtn', 'resetDraftBtn', 'btnAddCondition', 'notesMenuBtn']) {
    const btn = byId(id); if (btn) btn.disabled = !enabled;
  }
  for (const id of ['rvConfirm', 'rvEditConfirm', 'rvRequeue', 'rvReject']) {
    const btn = byId(id);
    if (btn) {
      btn.disabled = !enabled || !!state.review?.m4_frozen;
      if (state.review?.m4_frozen) btn.title = 'M4 冻结，完成盲检并通过验收后开放';
    }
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
  if (more) more.disabled = !enabled;
  const gprev = byId('globalPrev'); const gnext = byId('globalNext');
  if (gprev) gprev.disabled = !enabled || idx <= 0;
  if (gnext) gnext.disabled = !enabled || idx < 0 || idx >= state.filtered.length - 1;
  byId('progressText').textContent = progressFor(state.currentId);
  const menuId = byId('menuReactionId'); if (menuId) menuId.textContent = state.currentId || '—';
  byId('reviewBody').inert = !enabled;
  byId('reviewPanel').classList.toggle('is-writing', state.loading || state.writing);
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
  const hasTouchedError = Object.keys(state.evalResult.errors).some((k) => state.touched && state.touched.has(k));
  state.dirty = !!(state.structure && state.structure.dirty) || Object.keys(state.evalResult.changes).length > 0 || hasTouchedError;
  renderFieldMarks();
  renderNotesMeta();
  updateMeters();
  updateMetricDisplays();
  updateYieldSummary();
  updateMissingAddBar();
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
  const leadPct = /^([<>≤≥~]?\s*\d+(?:\.\d+)?)\s*%/.exec(raw);
  if (leadPct && raw.length > 6) return { text: leadPct[1].replace(/\s+/g, ''), unit: true };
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
  yieldInput.classList.toggle('is-long-hero', String(hero.text || '').length > 6);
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
  const ez = selectivityDisplay(f.ez, '');
  byId('eeDisplay').textContent = ee.text; byId('eeUnit').hidden = !ee.unit; byId('eeInput').title = String(f.ee || '');
  const drEl = byId('drDisplay'); drEl.textContent = dr.text;
  drEl.classList.toggle('is-long', dr.text.length > 7); drEl.classList.toggle('is-missing', dr.text === '—');
  byId('drInput').title = dr.text === '—' ? '未报告 dr' : String(f.dr || '');
  byId('eeDisplay').title = ee.text === '—' ? '未报告 ee' : String(f.ee || '');
  const ezEl = byId('ezDisplay');
  if (ezEl) {
    ezEl.textContent = ez.text.replace(/\s*(?:E:Z|Z:E)$/i, '') || '—';
    ezEl.classList.toggle('is-missing', ez.text === '—');
    ezEl.classList.toggle('is-long', ezEl.textContent.length > 7);
    if (byId('ezInput')) byId('ezInput').title = ez.text === '—' ? '未报告 E:Z' : String(f.ez || '');
  }
  const selCard = drEl.closest('.cx-metric-selectivity');
  if (selCard) selCard.classList.toggle('has-long-dr', dr.text.length > 7);
}

