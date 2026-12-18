// Pure, browser-safe field semantics shared by the ChemEx review workbench.
// The Python implementation remains authoritative on save; these helpers keep
// drafts predictable and are deliberately small ports of chemex.validate.

export const OUTCOMES = [
  { value: 'product', label: '产物' },
  { value: 'zero_yield', label: '零产率' },
  { value: 'no_reaction', label: '未反应' },
  { value: 'trace', label: '痕量' },
  { value: 'below_limit', label: '低于检测限' },
  { value: 'decomposition', label: '分解' },
  { value: 'not_reported', label: '未报告' },
];
export const OUTCOME_LABELS = Object.fromEntries(OUTCOMES.map((x) => [x.value, x.label]));

export const YIELD_TYPE_OPTIONS = [
  { value: 'isolated', label: '分离' },
  { value: 'NMR', label: 'NMR' },
  { value: 'HPLC', label: 'HPLC' },
  { value: 'unspecified', label: '未注明' },
  { value: '', label: '—' },
];
export const YIELD_SCOPE_OPTIONS = [
  { value: 'single_step', label: '单步' },
  { value: 'sequence', label: '多步 / 序列' },
  { value: 'overall', label: '总收率' },
  { value: 'unknown', label: '未知' },
  { value: '', label: '—' },
];
const STATUS_LABELS = {
  draft: '草稿',
  needs_review: '待复核',
  needs_fix: '需修正',
  rejected: '已排除',
  human_confirmed: '已通过',
};
export const FIELD_KEYS = [
  'yield_raw', 'yield_value', 'yield_lower', 'yield_upper', 'yield_type', 'yield_scope',
  'outcome', 'solvent', 'temperature_c', 'time_h', 'dr', 'ee', 'notes',
];
export const ADVANCED_KEYS = ['yield_raw', 'yield_lower', 'yield_upper', 'yield_type', 'yield_scope'];

export function deepClone(value) {
  if (value === undefined) return undefined;
  return JSON.parse(JSON.stringify(value));
}

function compactWs(value) {
  return String(value).trim().replace(/\s+/g, ' ');
}

function numberValue(text) {
  const n = Number(text);
  return Number.isInteger(n) ? n : n;
}

function nonEmpty(value) {
  return value !== null && value !== undefined && value !== '';
}

export function normalizeYield(raw) {
  const base = {
    yield_raw: raw === null || raw === undefined ? null : String(raw),
    yield_value: null, yield_lower: null, yield_upper: null,
    outcome: 'not_reported', scope_hint: null, warnings: [],
  };
  if (raw === null || raw === undefined || !String(raw).trim()) return base;
  const text = compactWs(raw);
  const low = text.toLowerCase();
  if (/^(nr|no reaction|no rxn|no product)\.?$/.test(low)) { base.outcome = 'no_reaction'; return base; }
  if (low.includes('decompos')) { base.outcome = 'decomposition'; return base; }
  if (/\btrace\b/.test(low)) { base.outcome = 'trace'; return base; }
  if (/(not reported|not reported\.|n\.?r\.?|未报告|—|–|-)$/i.test(low)) return base;
  if (/(?:^|[^\w])(n\.?d\.?|not determined)(?![\w])/i.test(text)) {
    base.warnings.push('not_determined_not_zero'); return base;
  }
  // P1-6/P2-1 parity with the legacy engine: "quant." = conventional quantitative (~100%), flagged.
  if (/^(quant\.?|quantitative)$/.test(low)) {
    base.outcome = 'product'; base.yield_value = 100; base.yield_lower = 100; base.yield_upper = 100;
    base.warnings.push('convention_quantitative_as_100'); return base;
  }
  let m = text.match(/^\s*(?:~|ca\.?|approx\.?|about|≈)?\s*([<>≤≥])\s*(\d+(?:\.\d+)?)\s*%/i);
  if (m) {
    const limit = numberValue(m[2]);
    if (m[1] === '<' || m[1] === '≤') {
      base.outcome = 'below_limit'; base.yield_upper = limit; base.warnings.push('below_limit_upper_only'); return base;
    }
    base.outcome = 'product'; base.yield_lower = limit; base.warnings.push('open_lower_bound'); return base;
  }
  m = text.match(/(\d+(?:\.\d+)?)\s*%?\s*(?:[–—~-]|to)\s*(\d+(?:\.\d+)?)\s*%/);
  if (m) {
    const lo = numberValue(m[1]); const hi = numberValue(m[2]);
    if (lo > hi) { base.warnings.push('reversed_yield_range'); return base; }
    base.outcome = 'product'; base.yield_lower = lo; base.yield_upper = hi; return base;
  }
  m = text.match(/(\d+(?:\.\d+)?)\s*%/);
  if (m) {
    const value = numberValue(m[1]);
    if (value > 100) { base.warnings.push('yield_above_100'); return base; }
    base.outcome = value === 0 ? 'zero_yield' : 'product';
    base.yield_value = value; base.yield_lower = value; base.yield_upper = value;
    if (/^\s*(?:~|ca\.?|approx\.?|about|≈)/i.test(text)) base.warnings.push('approximate_value'); // legacy parity
    if (/(\d+(?:\.\d+)?)\s*(?:steps?|步)/i.test(text)) base.scope_hint = 'sequence';
    return base;
  }
  base.warnings.push('yield_unparsed');
  return base;
}

export function standardizeYield(raw, yieldType, yieldScope) {
  const out = normalizeYield(raw);
  out.yield_type = yieldType === undefined ? null : yieldType;
  out.yield_scope = yieldScope || out.scope_hint || (out.outcome === 'product' ? 'unknown' : null);
  delete out.scope_hint;
  return out;
}

export function formatNumber(value) {
  if (value === null || value === undefined || value === '') return '';
  const n = Number(value);
  if (!Number.isFinite(n)) return String(value);
  if (Number.isInteger(n)) return String(n);
  return String(Number(n.toFixed(6)));
}

export function displayYield(draft) {
  const d = draft || {};
  const raw = d.yield_raw;
  const rawText = raw === null || raw === undefined ? '' : String(raw).trim();
  const out = d.outcome || 'not_reported';
  const lowers = ['trace', 'no_reaction', 'decomposition', 'not_reported'];
  if (lowers.includes(out) && rawText) return rawText;
  if (out === 'below_limit' && !rawText && d.yield_upper != null) return `<${formatNumber(d.yield_upper)}%`;
  if (out === 'zero_yield' && d.yield_value === 0) return '0%';
  if (rawText && /^(?:~|ca\.?|approx\.?|about|≈)?\s*[<>≤≥]/i.test(rawText)) return rawText;
  if (nonEmpty(d.yield_lower) && nonEmpty(d.yield_upper)) {
    const lo = Number(d.yield_lower); const hi = Number(d.yield_upper);
    if (Number.isFinite(lo) && Number.isFinite(hi)) {
      return lo === hi ? `${formatNumber(lo)}%` : `${formatNumber(lo)}–${formatNumber(hi)}%`;
    }
  }
  if (nonEmpty(d.yield_value)) {
    const v = Number(d.yield_value);
    if (Number.isFinite(v)) return `${formatNumber(v)}%`;
    return String(d.yield_value);
  }
  if (nonEmpty(d.yield_upper) && out === 'below_limit') return `<${formatNumber(d.yield_upper)}%`;
  if (nonEmpty(d.yield_lower)) return `${formatNumber(d.yield_lower)}%`;
  if (rawText) return rawText;
  if (out === 'zero_yield') return '0%';
  if (out === 'trace') return '痕量';
  if (out === 'no_reaction') return '未反应';
  if (out === 'decomposition') return '分解';
  return '—';
}

export function yieldRawConflict(raw, draft) {
  if (raw === null || raw === undefined || !String(raw).trim()) return '';
  const parsed = normalizeYield(raw);
  if (parsed.warnings.includes('yield_unparsed')) return '';
  const same = (a, b) => {
    const an = a === null || a === undefined || a === '' ? null : a;
    const bn = b === null || b === undefined || b === '' ? null : b;
    if (an === bn) return true;
    return an !== null && bn !== null && Number.isFinite(Number(an)) && Number.isFinite(Number(bn)) && Number(an) === Number(bn);
  };
  const differs = parsed.outcome !== (draft.outcome || 'not_reported')
    || !same(parsed.yield_value, draft.yield_value)
    || !same(parsed.yield_lower, draft.yield_lower)
    || !same(parsed.yield_upper, draft.yield_upper);
  if (!differs) return '';
  return `产率原文「${String(raw).trim().slice(0, 48)}」与当前数值不一致，请核对；原文证据已保留。`;
}

export function validateValue(key, input, draft = {}) {
  const raw = input === undefined ? null : input;
  const text = raw === null ? '' : String(raw).trim();
  const numeric = (allowNegative = true) => {
    if (text === '') return { ok: true, value: null };
    if (!/^[+-]?(?:\d+\.?\d*|\.\d+)$/.test(text)) {
      return { ok: false, error: allowNegative ? '请输入数字或留空' : '请输入非负数字或留空' };
    }
    const n = Number(text);
    if (!Number.isFinite(n)) return { ok: false, error: '请输入有效数字' };
    if (!allowNegative && n < 0) return { ok: false, error: '时间不能为负数' };
    return { ok: true, value: n };
  };
  if (key === 'yield_raw') {
    if (raw === null) return { ok: true, value: null };
    if (String(raw).length > 500) return { ok: false, error: '产率原文过长（上限 500 字符）' };
    return { ok: true, value: raw === '' ? '' : String(raw) };
  }
  if (key === 'yield_value' || key === 'yield_lower' || key === 'yield_upper') {
    const res = numeric();
    if (!res.ok) return res;
    if (res.value !== null) {
      const lo = key === 'yield_lower' ? res.value : draft.yield_lower;
      const hi = key === 'yield_upper' ? res.value : draft.yield_upper;
      if (lo !== null && lo !== undefined && hi !== null && hi !== undefined && Number(lo) > Number(hi)) {
        return { ok: false, error: '产率下限不能大于上限' };
      }
    }
    return res;
  }
  if (key === 'temperature_c') return numeric(true);
  if (key === 'time_h') return numeric(false);
  if (key === 'outcome') {
    if (!OUTCOMES.some((x) => x.value === text)) return { ok: false, error: '未知的结果类型' };
    return { ok: true, value: text };
  }
  if (key === 'ee' || key === 'dr' || key === 'solvent' || key === 'yield_type' || key === 'yield_scope') {
    if (text === '') return { ok: true, value: null };
    if (text.length > 200) return { ok: false, error: '内容过长（上限 200 字符）' };
    if (/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/.test(text)) return { ok: false, error: '包含不可见控制字符' };
    return { ok: true, value: text };
  }
  if (key === 'notes') {
    if (raw === null) return { ok: true, value: null };
    if (String(raw).length > 100000) return { ok: false, error: '备注过长（上限 100000 字符）' };
    return { ok: true, value: String(raw) };
  }
  return { ok: true, value: raw };
}

export function draftFromPayload(payload) {
  const p = payload || {};
  const conditions = p.conditions || {};
  const selectivity = p.selectivity || {};
  const reagents = Array.isArray(conditions.reagents) ? conditions.reagents : (Array.isArray(p.reagents) ? p.reagents : []);
  const pick = (flat, nested, fallback = null) => {
    if (p[flat] !== undefined) return p[flat];
    if (nested !== undefined) return nested;
    return fallback;
  };
  return {
    yield_raw: p.yield_raw === undefined ? null : p.yield_raw,
    yield_value: p.yield_value === undefined ? null : p.yield_value,
    yield_lower: p.yield_lower === undefined ? null : p.yield_lower,
    yield_upper: p.yield_upper === undefined ? null : p.yield_upper,
    yield_type: p.yield_type === undefined ? null : p.yield_type,
    yield_scope: p.yield_scope === undefined ? null : p.yield_scope,
    outcome: p.outcome === undefined ? 'not_reported' : p.outcome,
    solvent: pick('solvent', p.solvent === undefined ? conditions.solvent : undefined, null),
    temperature_c: pick('temperature_c', p.temperature_c === undefined ? conditions.temperature_c : undefined, null),
    time_h: pick('time_h', p.time_h === undefined ? conditions.time_h : undefined, null),
    scale_mmol: p.scale_mmol === undefined || p.scale_mmol === null
      ? (conditions.scale_mmol === undefined ? null : conditions.scale_mmol)
      : p.scale_mmol,
    reagents: reagents.map((value) => (value === null || value === undefined ? '' : String(value).trim())).filter(Boolean),
    dr: pick('dr', p.dr === undefined ? selectivity.dr : undefined, null),
    ee: pick('ee', p.ee === undefined ? selectivity.ee : undefined, null),
    notes: p.notes === null || p.notes === undefined ? '' : String(p.notes),
  };
}

export function valuesEqual(key, a, b) {
  if (key === 'notes' && (a === null || a === undefined ? '' : String(a)) === (b === null || b === undefined ? '' : String(b))) return true;
  return Object.is(a, b);
}

export function diffDraft(draft, baseline) {
  const changes = {};
  for (const key of FIELD_KEYS) {
    if (!valuesEqual(key, draft[key], baseline[key])) {
      let value = draft[key];
      if (key === 'notes') value = String(value ?? '') === '' ? null : String(value);
      changes[key] = value;
    }
  }
  return changes;
}

export function hasDraftChanges(draft, baseline) {
  return Object.keys(diffDraft(draft, baseline)).length > 0;
}

export function statusLabel(status) {
  return STATUS_LABELS[status] || status || '未知';
}

export function parseEntryLabel(payload) {
  const p = payload || {};
  const label = String(p.entry_label || '').trim();
  const m = label.match(/^((?:SI|MAIN)\s*p\.\s*\d+)\s*·\s*([^\s·]+)/i);
  if (m) return `${m[1].replace(/\s+/g, ' ')} · ${m[2]}`;
  return label || p.paper_id || '';
}

const SUBSCRIPT = { '0': '₀', '1': '₁', '2': '₂', '3': '₃', '4': '₄', '5': '₅', '6': '₆', '7': '₇', '8': '₈', '9': '₉' };
export function formatSolvent(value) {
  if (value === null || value === undefined || String(value).trim() === '') return '';
  const s = String(value);
  // Only compact chemical formulae with explicit digits lose their ASCII
  // digits in reading mode. Locants such as "1,4-dioxane" stay untouched.
  if (/^(?:[A-Z][a-z]?\d*)+$/.test(s) && /\d/.test(s)) return s.replace(/\d/g, (d) => SUBSCRIPT[d] || d);
  return s;
}

export function formatTemperature(value) {
  if (value === null || value === undefined || value === '') return '';
  if (Number.isFinite(Number(value))) return `${formatNumber(value)} °C`;
  return String(value);
}

export function formatTime(value) {
  if (value === null || value === undefined || value === '') return '';
  if (Number.isFinite(Number(value))) return `${formatNumber(value)} h`;
  return String(value);
}

export function computeMissingHints(draft, flags = []) {
  const out = [];
  const tempMissing = draft.temperature_c === null || draft.temperature_c === undefined || draft.temperature_c === '';
  const timeMissing = draft.time_h === null || draft.time_h === undefined || draft.time_h === '';
  if (tempMissing || timeMissing) {
    const label = tempMissing && timeMissing ? '缺温度和时间' : tempMissing ? '缺温度' : '缺时间';
    out.push({ kind: 'missing', label, focus: tempMissing ? 'temperature_c' : 'time_h' });
  } else if ((flags || []).includes('ENTRY_TEMP_TIME_NOT_RESOLVED')) {
    out.push({ kind: 'verify', label: '条件待核验', focus: null });
  }
  return out;
}

const KNOWN_FLAG_LABELS = {
  CALCULATION_INPUT_INVALIDATED: '计算输入已失效',
  BOND_MAPPING_NOT_AVAILABLE: '键映射不可用',
  STRUCTURE_PRODUCT_ONLY_REACTANTS_UNRESOLVED: '反应物未解析',
  AWAITING_CHEMDRAW_PASTE: '等待 ChemDraw 结构',
  STRUCTURE_NEEDS_REVIEW: '结构待复核',
  STRUCTURE_INVALID: '结构无效',
  STRUCTURE_INCOMPLETE: '结构不完整',
  STRUCTURE_UNRESOLVED_NO_SMILES: '结构未解析（无 SMILES）',
  STRUCTURE_PARTIAL_NO_REACTANTS: '缺反应物结构',
  STRUCTURE_PARTIAL_NO_PRODUCTS: '缺产物结构',
  open_lower_bound: '产率开下界',
  below_limit_upper_only: '上限型低产率',
  not_determined_not_zero: '未测定，非零',
  yield_unparsed: '产率原文待解析',
  yield_above_100: '产率高于 100%',
  reversed_yield_range: '产率范围倒置',
  RING_ASSIGNMENT_AMBIGUOUS: '环系推断有歧义',
};

function hasExplicitRetro(payload) {
  const s = (payload && payload.structure) || {};
  const text = [payload?.notes, payload?.ring_assignment, s.ring_assignment, payload?.dipole_class, payload?.dipolarophile_class].filter(Boolean).join(' ');
  return /retro[-\s]*(?:\[)?3\s*\+\s*2(?:\])?/i.test(text) || /retro\s+template/i.test(text);
}

export function summarizeSources(payload, evidence = [], record = null) {
  const p = payload || {};
  const flags = Array.isArray(p.flags) ? p.flags : [];
  const out = [];
  const unknown = [];
  const handled = new Set();
  if (flags.includes('RING_ASSIGNMENT_AUTO_DERIVED')) {
    out.push({
      kind: 'template', label: hasExplicitRetro(p) ? '模板反推 · Retro-[3+2]' : '模板反推 · 环系自动推断',
      code: 'RING_ASSIGNMENT_AUTO_DERIVED',
    });
    handled.add('RING_ASSIGNMENT_AUTO_DERIVED');
  }
  if (flags.includes('PRODUCT_NAME_TO_SMILES_OPSIN')) {
    out.push({ kind: 'name', label: '产物由名称解析', code: 'PRODUCT_NAME_TO_SMILES_OPSIN' });
    handled.add('PRODUCT_NAME_TO_SMILES_OPSIN');
  }
  handled.add('ENTRY_TEMP_TIME_NOT_RESOLVED');
  const last = record && record.last_review;
  if (last && (last.source === 'loopback-editor' || /human|人工/i.test(String(last.reviewer || '')))) {
    out.push({ kind: 'human', label: '人工修改', code: last.decision || 'draft_edit' });
  }
  for (const flag of flags) {
    if (handled.has(flag)) continue;
    if (KNOWN_FLAG_LABELS[flag]) {
      out.push({ kind: 'flag', label: KNOWN_FLAG_LABELS[flag], code: flag });
    } else {
      unknown.push(flag);
    }
  }
  for (const w of (p._yield_warnings || [])) {
    if (KNOWN_FLAG_LABELS[w]) out.push({ kind: 'flag', label: KNOWN_FLAG_LABELS[w], code: w });
  }
  if (unknown.length) {
    out.unshift({ kind: 'unknown', label: '待核对', code: unknown.join(', '), unknown });
  }
  if (evidence && evidence.length) {
    out.push({ kind: 'literature', label: '文献报告', code: 'evidence', evidenceCount: evidence.length });
  }
  // A detailed, separate source summary must never be collapsed into a single
  // "verified" badge; each chip names its specific provenance above.
  return out;
}

export function splitDot(text) {
  return String(text || '').split('.').map((x) => x.trim()).filter(Boolean);
}

// Parse reaction roles from the exact arrow separators. A three-part reaction
// (with an agent slot) is explicitly unsupported by the two-part DB contract;
// callers must not collapse it into ">>". Dots are only component separators
// after the role has already been fixed by a field/arrow or explicit choice.
export function parseReactionRoles(smiles) {
  const raw = String(smiles || '').trim();
  if (!raw) return { kind: 'empty', raw, reactants: [], agents: [], products: [] };
  if (raw.includes('>>')) {
    const i = raw.indexOf('>>');
    if (i !== raw.lastIndexOf('>>')) return { kind: 'invalid', raw };
    const left = raw.slice(0, i); const right = raw.slice(i + 2);
    if (left.includes('>') || right.includes('>')) return { kind: 'three-part', raw };
    return {
      kind: 'reaction', raw, reactants: splitDot(left), agents: [], products: splitDot(right),
      threePart: false,
    };
  }
  if (raw.includes('>')) {
    const parts = raw.split('>');
    if (parts.length === 3) {
      return {
        kind: 'three-part', raw, reactants: splitDot(parts[0]), agents: splitDot(parts[1]),
        products: splitDot(parts[2]), threePart: true,
      };
    }
    return { kind: 'invalid', raw };
  }
  return { kind: 'molecule', raw, reactants: [], agents: [], products: [], components: splitDot(raw) };
}

export function joinReactionRoles(reactants, products) {
  return `${(reactants || []).join('.')}>>${(products || []).join('.')}`;
}

export function reactionFromSide(side, role, currentReactants = [], currentProducts = []) {
  const components = Array.isArray(side) ? side : splitDot(side);
  if (role === 'reactant') return joinReactionRoles(components, currentProducts);
  if (role === 'product') return joinReactionRoles(currentReactants, components);
  return joinReactionRoles(currentReactants, currentProducts);
}

export function reactionTextFromStructure(structure) {
  const s = structure || {};
  if (typeof s.reaction_smiles === 'string' && s.reaction_smiles.trim()) return s.reaction_smiles.trim();
  const left = (s.reactants || []).join('.');
  const right = (s.products || []).join('.');
  if (left || right) return `${left}>>${right}`;
  return '';
}

export function queueDisplay(items, currentId, total) {
  const list = items || [];
  const idx = list.findIndex((x) => x.reaction_id === currentId);
  const count = list.length;
  return {
    index: idx,
    count,
    total: total ?? count,
    inFilter: idx >= 0,
    positionText: idx >= 0 ? `${idx + 1} / ${count}` : (currentId ? '不在筛选' : '未选择'),
    prevDisabled: idx <= 0,
    nextDisabled: idx < 0 || idx >= count - 1,
  };
}
