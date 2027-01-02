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
  if (!target || !target.name || !FORM_KEYS.includes(target.name) || !reviewReady() || !state.form) return;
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
  if (!reviewReady() || !state.form || !SCALAR_FIELDS.includes(field)) return;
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
  if (V23_MODE && resp?.mode !== 'v23') throw new Error('当前服务未挂载 v2.3 独立库');
  if (!V23_MODE && resp?.mode === 'v23') throw new Error('该服务返回了 v2.3 独立库，请使用对应入口');
  if (REVIEW_MODE && (!Array.isArray(resp?.reactions) || resp.reactions.some(r => typeof r.m4_frozen !== 'boolean'))) {
    throw new Error('队列与 P6-C 审核模式不匹配');
  }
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
  all.value = ''; all.textContent = '全部论文 · ' + state.papers.length + ' 篇 (' + state.list.length + ' 条)'; sel.appendChild(all);
  for (const p of state.papers) {
    const opt = document.createElement('option'); opt.value = p.paper_id;
    const vCount = Number(p.verified || 0);
    opt.textContent = p.paper_id + ' (' + p.count + (vCount ? ' · 已审' + vCount : '') + ')';
    opt.title = p.paper_id;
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

function queueScope() {
  const light = byId('p6Light').value, tier = byId('p6Tier').value;
  const bucketEl = byId('p6Bucket');
  const bucket = bucketEl ? bucketEl.value : '';
  return state.list.filter(item => (!state.paperFilter || item.paper_id === state.paperFilter)
    && (!light || item.light === light) && (!tier || item.provenance_tier === tier)
    && (!bucket || (bucket === 'KEEP' ? !item.audit_bucket : item.audit_bucket === bucket)));
}

const _LIGHT_SORT_RANK = { YELLOW: 0, RED: 1, GREEN: 2 };
function naturalCompare(a, b) {
  return String(a || '').localeCompare(String(b || ''), undefined, { numeric: true, sensitivity: 'base' });
}
function sortReviewItems(items) {
  if (!REVIEW_MODE) return items;
  const sortEl = byId('p6Sort');
  const mode = sortEl ? sortEl.value : 'paper';
  return items.slice().sort((a, b) => {
    if (mode === 'light') {
      const lr = (_LIGHT_SORT_RANK[a.light] ?? 9) - (_LIGHT_SORT_RANK[b.light] ?? 9);
      if (lr !== 0) return lr;
    }
    const pc = String(a.paper_id || '').localeCompare(String(b.paper_id || ''));
    if (pc !== 0) return pc;
    const pa = Number.isFinite(Number(a.page)) && Number(a.page) > 0 ? Number(a.page) : 999999;
    const pb = Number.isFinite(Number(b.page)) && Number(b.page) > 0 ? Number(b.page) : 999999;
    if (pa !== pb) return pa - pb;
    const lc = naturalCompare(a.entry_label, b.entry_label);
    if (lc !== 0) return lc;
    return String(a.reaction_id || '').localeCompare(String(b.reaction_id || ''));
  });
}
function recomputeFiltered() {
  state.filtered = sortReviewItems(queueScope().filter(item => statusMatch(item, state.statusFilter)));
}

function renderFilters() {
  const sel = byId('paperFilter');
  sel.value = state.paperFilter || '';
  for (const btn of $$('#statusFilters .cx-filter-chip')) {
    const active = btn.dataset.status === state.statusFilter;
    btn.classList.toggle('is-active', active);
    btn.setAttribute('aria-pressed', String(active));
  }
  const base = queueScope();
  const counts = {};
  for (const node of $$('#statusFilters [data-count]')) {
    const key = node.dataset.count;
    counts[key] = base.filter(item => statusMatch(item, key)).length;
    node.textContent = String(counts[key]);
  }
  const qTabs = byId('v23QueueTabs');
  if (qTabs && V23_MODE) {
    const pendEl = byId('tabPendingCount');
    const confEl = byId('tabConfirmedCount');
    if (pendEl) pendEl.textContent = String(counts.pending);
    if (confEl) confEl.textContent = String(counts.confirmed);
    for (const btn of qTabs.querySelectorAll('.cx-v23-tab')) {
      const active = btn.dataset.queueTab === state.statusFilter;
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-selected', String(active));
    }
  }
  byId('listSummary').textContent = state.v23Active
    ? ('当前 ' + state.filtered.length + ' 条')
    : ('筛选 ' + state.filtered.length + ' / ' + state.list.length + ' 条');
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
  if (state.writing || state.loading) return false;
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
  const meta = byId('queueMeta');
  if (state.v23Active && state.v23ViewMode !== 'flat' && typeof renderAggregatedQueueList === 'function') {
    if (renderAggregatedQueueList(box, meta)) {
      updateV23ViewModeLabels();
      return;
    }
  }
  box.replaceChildren();
  if (meta) meta.textContent = state.filtered.length + ' 条反应' + (state.filtered.length !== state.list.length ? ' · 共 ' + state.list.length + ' 条' : '');
  if (meta && REVIEW_MODE) {
    const conflicts = state.filtered.filter(item => item.hrms_conflict).length;
    if (conflicts) meta.textContent += ' · HRMS 冲突 ' + conflicts;
  }
  if (!state.filtered.length) {
    const empty = document.createElement('div'); empty.className = 'cx-queue-empty';
    empty.textContent = '当前筛选下没有反应；试试重置筛选。';
    box.appendChild(empty);
    return;
  }
  const LIGHT_LABELS = { GREEN: '绿灯', YELLOW: '黄灯', RED: '红灯' };
  const TIER_SHORT_LABELS = {
    VERIFIED_DRAWN: '原图',
    INFERRED_BRIDGED: '桥推',
    INFERRED_SINGLE: '单端',
    UNRESOLVED_GAP: '缺口',
  };
  const QUEUE_PAGE_SIZE = 200;
  const totalCount = state.filtered.length;
  const renderLimit = Math.max(QUEUE_PAGE_SIZE, Number(state.queueRenderLimit || QUEUE_PAGE_SIZE));
  const sliceItems = state.filtered.slice(0, renderLimit);
  // Ensure the active item is included even if deep in the 2,493-row queue.
  for (const item of sliceItems) {
    const row = document.createElement('button');
    row.type = 'button'; row.className = 'cx-queue-item' + (item.reaction_id === state.currentId ? ' is-current' : '');
    row.dataset.reactionId = item.reaction_id;
    if (item.reaction_id === state.currentId) row.setAttribute('aria-current', 'true');
    const rawId = String(item.reaction_id || '');
    const pidPrefix = item.paper_id ? String(item.paper_id) + ':' : '';
    const stepText = (pidPrefix && rawId.startsWith(pidPrefix)) ? rawId.slice(pidPrefix.length) : rawId;
    const displayStep = stepText.replace(/:([^:]+)$/, ' · $1');
    const rawTitle = String(item.reaction_title || item.entry_label || '').trim();
    const entryText = rawTitle ? (/^[A-Za-z0-9'()\-+.,\s]{1,8}$/.test(rawTitle) ? '产物 ' + rawTitle : rawTitle) : '未命名条目';
    row.title = rawId + (rawTitle ? ' · ' + rawTitle : '') + (item.flag_count ? ' · ' + item.flag_count + ' 项提取提示' : '');

    const idCol = document.createElement('span'); idCol.className = 'cx-queue-id-col';
    const rxn = document.createElement('span'); rxn.className = 'cx-queue-rxn'; rxn.textContent = displayStep || rawId;
    const paper = document.createElement('span'); paper.className = 'cx-queue-paper-tag';
    const pgTag = Number.isFinite(Number(item.page)) && Number(item.page) > 0 ? (' · p.' + Number(item.page)) : '';
    paper.textContent = (item.paper_id || item.paper_short || shortPaper(item.paper_id)) + pgTag;
    idCol.append(rxn, paper);

    const mainCol = document.createElement('span'); mainCol.className = 'cx-queue-main';
    const title = document.createElement('span'); title.className = 'cx-queue-title'; title.textContent = entryText;
    const badges = document.createElement('span'); badges.className = 'cx-queue-badges';
    if (item.light && LIGHT_LABELS[item.light]) {
      const lb = document.createElement('span');
      lb.className = 'cx-qbadge is-light-' + String(item.light).toLowerCase();
      lb.textContent = LIGHT_LABELS[item.light];
      badges.appendChild(lb);
    }
    if (item.hrms_conflict) {
      const hb = document.createElement('span'); hb.className = 'cx-qbadge is-hrms'; hb.textContent = 'HRMS 冲突';
      badges.appendChild(hb);
    }
    if (item.structure_missing) {
      const mb = document.createElement('span'); mb.className = 'cx-qbadge is-missing'; mb.textContent = '缺结构';
      badges.appendChild(mb);
    }
    if (item.audit_bucket) {
      const ab = document.createElement('span'); ab.className = 'cx-qbadge is-tier'; ab.textContent = '归档' + item.audit_bucket;
      ab.title = '来自核查归档桶 ' + item.audit_bucket;
      badges.appendChild(ab);
    }
    if (item.provenance_tier && TIER_SHORT_LABELS[item.provenance_tier]) {
      const tb = document.createElement('span'); tb.className = 'cx-qbadge is-tier'; tb.textContent = TIER_SHORT_LABELS[item.provenance_tier];
      badges.appendChild(tb);
    }
    mainCol.append(title);
    if (badges.childNodes.length) mainCol.appendChild(badges);

    const tail = document.createElement('span'); tail.className = 'cx-queue-tail';
    const yieldText = cleanYieldRawText(item.yield_raw);
    const amount = document.createElement('span'); amount.className = 'cx-queue-yield' + (yieldText ? '' : ' is-empty'); amount.textContent = yieldText || '—';
    const stateLabel = document.createElement('span');
    let stateClass = '';
    if (item.review_status === 'human_confirmed' || item.candidate_status === 'verified') stateClass = ' is-confirmed';
    else if (item.review_status === 'rejected' || item.candidate_status === 'rejected') stateClass = ' is-rejected';
    else if (item.review_status === 'needs_fix') stateClass = ' is-fix';
    else if (item.candidate_status === 'candidate') stateClass = ' is-candidate';
    else if (item.state_kind === 'machine_edit') stateClass = ' is-revised';
    else if (item.state_kind === 'human_draft') stateClass = ' is-human';
    stateLabel.className = 'cx-queue-state' + stateClass;
    stateLabel.textContent = (REVIEW_MODE && CANDIDATE_STATUS_LABELS[item.candidate_status])
      || STATE_VISIBLE_LABELS[item.state_kind]
      || CANDIDATE_STATUS_LABELS[item.candidate_status]
      || '待审';
    tail.append(amount, stateLabel);
    row.append(idCol, mainCol, tail);
    box.appendChild(row);
  }
  if (totalCount > sliceItems.length) {
    const more = document.createElement('button');
    more.type = 'button';
    more.className = 'cx-queue-more';
    more.textContent = '显示更多（已显示 ' + sliceItems.length + ' / ' + totalCount + ' 条）';
    more.addEventListener('click', (e) => {
      e.stopPropagation();
      state.queueRenderLimit = sliceItems.length + QUEUE_PAGE_SIZE;
      renderQueueList();
    });
    box.appendChild(more);
  }
}

function openQueueDialog() {
  if (state.loading || state.writing) return;
  if (typeof qhEnabled === 'function' && qhEnabled() && typeof qhOpen === 'function') {
    if (qhOpen()) return;
  }
  const dlg = byId('queueDialog');
  if (dlg) dlg.classList.remove('is-hier-mode');
  const hWrap = byId('qHierWrap'); if (hWrap) hWrap.hidden = true;
  const lWrap = byId('qLegacyWrap'); if (lWrap) lWrap.hidden = false;
  state.queueRenderLimit = 200;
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
  clearProgressBarTimer();
  state.revision = null; state.loading = false; state.currentId = null; state.detail = null; state.currentList = null; state.form = null; state.baseline = null; state.baselineForm = null;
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
  const meta = state.detail && state.detail.v23_meta ? state.detail.v23_meta : null;
  const isInheritedScheme = !!(meta && meta.inherited_group_scheme && !st.previewSvg);
  const raw = currentRawSvg();
  const detStruct = (state.detail && state.detail.payload && state.detail.payload.structure) || {};
  const hasProd = (Array.isArray(detStruct.products) && detStruct.products.filter(Boolean).length > 0)
    || (Array.isArray(st.products) && st.products.filter(Boolean).length > 0);
  const outNow = state.form ? state.form.outcome : '';
  const isDraftPreview = !st.previewSvg && st.status === 'unresolved';
  const badgeInfo = isInheritedScheme
    ? ['is-partial', '未检出产物 · 复用组图']
    : (!hasProd && outNow === 'no_reaction' && raw)
      ? ['is-partial', '未反应 · 仅展示底物']
      : (!hasProd && outNow === 'decomposition' && raw)
        ? ['is-partial', '复杂混合物/分解 · 仅展示底物']
        : (!hasProd && raw)
          ? ['is-partial', '无产物 · 仅展示底物']
          : (isDraftPreview && raw)
            ? ['is-partial', '草稿预览']
            : (STRUCTURE_BADGES[st.status] || STRUCTURE_BADGES.unresolved);
  const badgeCls = badgeInfo[0]; const badgeText = badgeInfo[1];
  badge.className = 'cx-structure-badge ' + badgeCls; badge.textContent = badgeText;
  flag.hidden = !st.dirty;
  const unresolved = byId('unresolvedCard'); const empty = byId('schemeEmpty'); const canvas = byId('schemeCanvas'); const stage = byId('schemeStage');
  const unresolvedHelper = byId('unresolvedHelper');
  if (!raw) {
    state.currentSchemeSvg = null;
    state.lastSchemeRawKey = null;
    const outcomeVal = state.form ? state.form.outcome : '';
    const isNoRxn = outcomeVal === 'no_reaction' || outcomeVal === 'decomposition';
    area.classList.toggle('is-unresolved', !isNoRxn);
    if (unresolvedHelper) unresolvedHelper.hidden = isNoRxn;
    badge.hidden = true; flag.hidden = true;
    stage.replaceChildren();
    unresolved.hidden = false;
    unresolved.classList.toggle('is-neutral', isNoRxn);
    unresolved.querySelector('strong').textContent = outcomeVal === 'no_reaction'
      ? '未反应（无产物）'
      : (outcomeVal === 'decomposition' ? '复杂混合物 / 分解（无单一产物）' : structureStatusText(st.status));
    const detail = unresolved.querySelector('.cx-unresolved-copy span');
    if (detail) {
      detail.textContent = isNoRxn
        ? (outcomeVal === 'decomposition'
          ? '文献报告分解或复杂混合物，无单一可分离产物属于正常情况；如需补充底物图可点击右侧编辑'
          : '文献报告为阴性结果，无生成产物属于正常情况；如需补充底物图可点击右侧编辑')
        : (st.status === 'invalid' ? '当前结构未通过校验，请重绘或补全' : st.status === 'partial' ? '反应物或产物尚未完整解析，请补充' : '尚未解析出可用的反应结构');
    }
    empty.hidden = true;
    byId('schemeZoomHint').hidden = true;
    canvas.style.cursor = 'default';
    return;
  }
  unresolved.classList.remove('is-neutral');
  area.classList.remove('is-unresolved');
  if (unresolvedHelper) unresolvedHelper.hidden = true;
  unresolved.hidden = true;
  empty.hidden = true;
  byId('schemeZoomHint').hidden = false;
  badge.hidden = !(isInheritedScheme || (st.status && st.status !== 'valid' && !st.previewSvg));
  // Fast path: identical SVG bytes (e.g. screening table rows sharing one reaction scheme)
  // -> skip expensive cropSvgElement getBBox reflow and DOM replacement!
  if (state.lastSchemeRawKey === raw && state.currentSchemeSvg && stage.firstElementChild) {
    canvas.style.cursor = 'zoom-in';
    applySchemeZoom();
    return;
  }
  let node = null;
  try { node = cropSvgElement(raw); } catch (err) { console.warn('[chemex] SVG crop failed', err); node = null; }
  if (!node) {
    state.currentSchemeSvg = null;
    state.lastSchemeRawKey = null;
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
  state.lastSchemeRawKey = raw;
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
  if (V23_MODE) {
    params.set('review', '0');
    params.set('v23', '1');
    if (state.v23Subset === 'blind60') params.set('mode', 'blind60');
  }
  if (EMBED_PANEL) {
    // Preserve unrelated host parameters (e.g. theme) while keeping embed=panel pinned.
    try {
      for (const [key, value] of new URLSearchParams(location.search)) {
        if (key !== 'embed' && !['rxn', 'paper', 'pf', 'paper_filter', 'st', 'status'].includes(key)) params.set(key, value);
      }
    } catch { /* ignore */ }
  }
  if (state.paperFilter) params.set('pf', state.paperFilter);
  const defaultSt = V23_MODE ? 'pending' : 'all';
  if (state.statusFilter && state.statusFilter !== defaultSt) params.set('st', state.statusFilter);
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
  const stExplicit = sp.get('st') || sp.get('status') || '';
  const stRaw = REVIEW_MODE && stExplicit === 'confirmed' ? 'verified' : stExplicit || (V23_MODE ? 'pending' : 'all');
  let paperFilter = pfRaw ? findPaperId(pfRaw) : '';
  if (!pfRaw && paperParam && !rxn) paperFilter = findPaperId(paperParam) || '';
  const rawPaper = String(paperParam || pfRaw || '').trim();
  return { rxn, paperFilter, statusFilter: VALID_STATUS_FILTERS.has(stRaw) ? stRaw : (V23_MODE ? 'pending' : 'all'), stExplicit: !!stExplicit, rawPaper };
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
  recomputeFiltered();
  if (V23_MODE && !route.rxn && !route.stExplicit && !state.filtered.length && state.list.length) {
    state.statusFilter = 'confirmed';
    recomputeFiltered();
  }
  renderFilters();
  let target = route.rxn && state.list.some((r) => r.reaction_id === route.rxn) ? route.rxn : '';
  if (target && !state.filtered.some((r) => r.reaction_id === target)) {
    const item = state.list.find((r) => r.reaction_id === target);
    if (EMBED_PANEL) {
      // Never widen the embed panel to the whole library: keep the target's own paper queue.
      if (item) { state.paperFilter = item.paper_id; state.embedPaperId = item.paper_id; }
      state.statusFilter = 'all'; recomputeFiltered(); renderFilters();
    } else if (V23_MODE && item && item.review_status === 'human_confirmed' && state.statusFilter === 'pending') {
      state.statusFilter = 'confirmed'; recomputeFiltered(); renderFilters();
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
    if (initial || EMBED_PANEL || REVIEW_MODE) syncUrl({ replace: true });
  } else if (EMBED_PANEL && state.paperFilter) {
    showEmptyState({ title: '该文献暂无反应草稿', detail: '当前文献 ' + shortPaper(state.paperFilter) + ' 尚无已抽取的反应草稿；可切换其他文献继续审核。', allowClear: false });
  } else {
    showEmptyState({ title: '没有符合条件的反应', detail: '当前论文 / 状态筛选下没有反应；请调整筛选。', allowClear: true });
  }
}

function verifyDetail(id, detail) {
  if (!id || detail?.reaction_id !== id || !Number.isInteger(detail.revision)) {
    throw new Error('反应编号或版本不匹配，请重新加载');
  }
}

async function refreshCurrentDetail() {
  const id = state.currentId;
  if (!id) return;
  const seq = state.loadSeq;
  const detail = await api(reactionDetailPath(id));
  if (seq !== state.loadSeq || state.currentId !== id) throw new Error('刷新期间反应已切换');
  verifyDetail(id, detail);
  hydrateDetail(detail, { preserveEvidenceId: state.evidenceActiveId });
  if (pane) await pane.setReaction(detail);
}

function hydrateDetail(detail, { preserveEvidenceId = null, sameGroup = false } = {}) {
  const prevForm = state.form ? { ...state.form } : null;
  state.detail = detail; state.currentId = detail.reaction_id; state.revision = detail.revision;
  state.review = REVIEW_MODE ? (detail.review_p6c || null) : null;
  state.reviewLiveCheck = null; state.reviewLiveSeq += 1;
  state.loadError = null;
  if (preserveEvidenceId === null) state.revealedFields = new Set();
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
  if (!sameGroup) {
    state.schemeZoom = 1;
    state.lightboxZoom = 1;
  }
  const evidence = detail.evidence || [];
  const keep = preserveEvidenceId !== null && evidence.some((ev) => String(ev.evidence_id) === String(preserveEvidenceId));
  state.evidenceActiveId = keep ? String(preserveEvidenceId) : primaryEvidenceId(detail);
  state.currentList = state.list.find((r) => r.reaction_id === detail.reaction_id) || null;
  state.dirty = false;
  closeTracePopover(); closeRolePopover(false);
  renderCurrent();
  if (typeof renderV23CompoundRefs === 'function') renderV23CompoundRefs();
  if (prevForm && typeof pulseChangedMetrics === 'function') pulseChangedMetrics(prevForm, state.form);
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

function renderV23Strip() {
  const strip = byId('v23MetaStrip');
  const meta = state.detail && state.detail.v23_meta ? state.detail.v23_meta : null;
  document.documentElement.classList.toggle('cx-v23-bento', !!meta || (REVIEW_MODE && !EMBED_PANEL));
  const errBtn = byId('errorSetBtn'); if (errBtn) errBtn.hidden = !meta && !state.v23Active;
  const clibBtn = byId('compoundLibBtn'); if (clibBtn) clibBtn.hidden = !meta && !state.v23Active;
  const embErr = byId('embedErrorSetBtn'); if (embErr) embErr.hidden = !meta && !state.v23Active;
  const subRow = byId('v23SubsetRow'); if (subRow) subRow.hidden = !meta && !state.v23Active;
  const vmRow = byId('v23ViewModeRow'); if (vmRow) vmRow.hidden = !meta && !state.v23Active;
  const qTabs = byId('v23QueueTabs'); if (qTabs) qTabs.hidden = !meta && !state.v23Active;
  const siTab = byId('siTab');
  if (siTab && meta) siTab.textContent = meta.si_available === false ? 'SI (缺)' : 'SI';
  const confirmBtn = byId('btnConfirm');
  if (confirmBtn) confirmBtn.title = (meta || state.v23Active) ? '一键确认通过并跳下一条（可撤销）' : '打开两步确认';
  if (!strip) return;
  if (!meta) { strip.replaceChildren(); strip.hidden = true; return; }
  strip.replaceChildren();
  const pills = [];
  if (meta.collapsed_isomers) {
    pills.push({ text: '异构体重复或缺失', cls: 'is-bad', title: '对照原文核查产物结构和比例顺序。修正前无法确认。' });
  }
  if (meta.is_multistep && !meta.inherited_group_scheme) {
    const title = (meta.yield_scope_label || '多步总收率') + (meta.collapsed_warning ? ' · 提取已合并多步，详见溯源' : '');
    pills.push({ text: (meta.step_count || 2) + ' 步序列', cls: 'is-warn', title });
  }
  if (meta.hrms_status) {
    const ppm = typeof meta.hrms_delta_ppm === 'number' ? ' ' + (meta.hrms_delta_ppm >= 0 ? '+' : '') + meta.hrms_delta_ppm.toFixed(2) : '';
    const icon = meta.hrms_status === 'MATCH' ? '✓' : (meta.hrms_status === 'MISMATCH' ? '✗' : '?');
    const cls = meta.hrms_status === 'MATCH' ? 'is-ok' : (meta.hrms_status === 'MISMATCH' ? 'is-bad' : 'is-warn');
    const iso = meta.hrms_isotope_peak ? ' [' + meta.hrms_isotope_peak + ']' : '';
    pills.push({ text: 'HRMS ' + icon + ppm, cls, title: 'HRMS ' + meta.hrms_status + iso + (ppm ? ppm + ' ppm' : '') });
  }
  if (meta.stereo_scope === 'absolute') {
    pills.push({ text: '绝对构型', cls: 'is-warn', title: '严查绝对构型（手性纯）' });
  } else if (Array.isArray(meta.conflicts) && meta.conflicts.length) {
    pills.push({ text: '冲突 ×' + meta.conflicts.length, cls: 'is-bad', title: '主文与 SI 存在差异，详见溯源' });
  } else if (meta.multi_product) {
    const r = meta.isomer_split && meta.isomer_split.ratio_raw ? ' ' + meta.isomer_split.ratio_raw : '';
    pills.push({ text: '多产物' + r, cls: 'is-warn', title: '包含多个产物/异构体' });
  } else if (Array.isArray(meta.edited_fields) && meta.edited_fields.length) {
    pills.push({ text: '已修 ' + meta.edited_fields.length + ' 项', cls: 'is-ok', title: meta.edited_fields.join(', ') });
  }
  for (const item of pills.slice(0, 3)) {
    const p = document.createElement('span');
    p.className = 'cx-v23-pill' + (item.cls ? ' ' + item.cls : '');
    p.textContent = item.text;
    if (item.title) p.title = item.title;
    strip.appendChild(p);
  }
  strip.hidden = !strip.children.length;
}

function renderCurrent() {
  renderHeader();
  renderScheme();
  renderFields();
  renderFlags();
  renderV23Strip();
  if (typeof renderV23GroupCard === 'function') renderV23GroupCard();
  if (typeof updateMissingAddBar === 'function') updateMissingAddBar();
  refreshFormState();
  if (REVIEW_MODE) renderReviewPanels();
}

const DETAIL_CACHE_MAX = 60;

function cacheDetail(id, detail) {
  if (!id || !detail) return;
  const cache = state.detailCache;
  if (!cache) return;
  if (cache.has(id)) cache.delete(id);
  cache.set(id, detail);
  while (cache.size > DETAIL_CACHE_MAX) {
    const oldest = cache.keys().next().value;
    cache.delete(oldest);
  }
}

function getCachedDetail(id) {
  const cache = state.detailCache;
  if (!cache || !cache.has(id)) return null;
  const val = cache.get(id);
  cache.delete(id);
  const row = state.list.find(r => r.reaction_id === id);
  if (val.reaction_id !== id || (row?.revision != null && row.revision !== val.revision)) return null;
  cache.set(id, val);
  return val;
}

function invalidateDetailCache(id = null) {
  // Do not let a pre-write prefetch repopulate an invalidated cache.
  state.detailEpoch++;
  if (!state.detailCache) return;
  if (id === null) state.detailCache.clear();
  else state.detailCache.delete(String(id));
}

function setProgressBar(visible) {
  const bar = byId('reviewProgressBar');
  if (bar) bar.hidden = !visible;
}

function clearProgressBarTimer() {
  if (state.progressBarTimer !== null) {
    clearTimeout(state.progressBarTimer);
    state.progressBarTimer = null;
  }
  setProgressBar(false);
}

function pulseChangedMetrics(prevForm, nextForm) {
  const pairs = [
    ['yield_raw', '.cx-metric-yield'],
    ['yield_value', '.cx-metric-yield'],
    ['ee', '.cx-metric-selectivity'],
    ['dr', '.cx-metric-selectivity'],
    ['ez', '.cx-metric-selectivity'],
    ['temperature_c', '[data-field="temperature_c"]'],
    ['time_h', '[data-field="time_h"]'],
    ['scale_mmol', '[data-field="scale_mmol"]'],
  ];
  const flashed = new Set();
  for (const [key, sel] of pairs) {
    if (String(prevForm[key] ?? '') !== String(nextForm[key] ?? '') && !flashed.has(sel)) {
      const el = qs(sel);
      if (!el) continue;
      flashed.add(sel);
      el.classList.remove('is-flash-update');
      void el.offsetWidth;
      el.classList.add('is-flash-update');
    }
  }
}

function scheduleNeighborPrefetch() {
  if (typeof api !== 'function' || !state.currentId) return;
  const targets = new Set();
  const idx = state.filtered.findIndex((r) => r.reaction_id === state.currentId);
  if (idx >= 0) {
    if (state.filtered[idx + 1]) targets.add(state.filtered[idx + 1].reaction_id);
    if (state.filtered[idx - 1]) targets.add(state.filtered[idx - 1].reaction_id);
  }
  const grp = typeof activeV23Group === 'function' ? activeV23Group() : null;
  if (grp && Array.isArray(grp.rows)) {
    const rIdx = grp.rows.findIndex((r) => r.reaction_id === state.currentId);
    for (let off = 1; off <= 3; off += 1) {
      if (rIdx >= 0 && grp.rows[rIdx + off]) targets.add(grp.rows[rIdx + off].reaction_id);
    }
  }
  const epoch = state.detailEpoch;
  const runner = () => {
    if (epoch !== state.detailEpoch) return;
    for (const rid of targets) {
      if (!rid || rid === state.currentId || state.detailCache.has(rid) || state.prefetchInFlight.has(rid)) continue;
      state.prefetchInFlight.add(rid);
      api(reactionDetailPath(rid), { timeoutMs: 12000 })
        .then((d) => { if (epoch === state.detailEpoch && d?.reaction_id === rid) cacheDetail(rid, d); })
        .catch(() => { /* ignore background prefetch failures */ })
        .finally(() => { state.prefetchInFlight.delete(rid); });
    }
  };
  if (typeof requestIdleCallback === 'function') requestIdleCallback(runner, { timeout: 600 });
  else setTimeout(runner, 120);
}

async function selectReaction(id, options) {
  if (state.writing) return false;
  return loadReaction(id, options);
}

// Only the owner of a write may advance the queue while the controls are locked.
async function loadReaction(id, { push = true, force = false, silentUrl = false } = {}) {
  const targetId = String(id || '');
  if (!targetId) return false;
  if (!state.list.some((r) => r.reaction_id === targetId)) { showToast('找不到反应编号：' + targetId, 'error'); return false; }
  if (!force && reviewReady() && state.currentId === targetId) return true;
  if (!force && state.dirty) { const ok = await askLeaveIfDirty(); if (!ok || state.writing) return false; }
  if (!state.filtered.some((r) => r.reaction_id === targetId)) {
    const item = state.list.find((r) => r.reaction_id === targetId);
    if (EMBED_PANEL) {
      // Never widen the embed panel to the whole library: keep the target's own paper queue.
      if (item) { state.paperFilter = item.paper_id; state.embedPaperId = item.paper_id; }
      state.statusFilter = 'all'; recomputeFiltered(); renderFilters();
    } else if (state.v23Active && item && item.review_status === 'human_confirmed' && state.statusFilter === 'pending') {
      state.statusFilter = 'confirmed'; recomputeFiltered(); renderFilters();
    } else if (state.v23Active && item && item.review_status !== 'human_confirmed' && state.statusFilter === 'confirmed') {
      state.statusFilter = 'pending'; recomputeFiltered(); renderFilters();
    } else {
      state.paperFilter = ''; state.statusFilter = 'all'; recomputeFiltered(); renderFilters();
    }
  }
  const prevId = state.currentId;
  const gMap = (state.v23Groups && state.v23Groups.reaction_to_group) || {};
  const prevGroupId = prevId ? (gMap[prevId] || null) : null;
  const nextGroupId = gMap[targetId] || null;
  const sameGroup = !!(prevGroupId && prevGroupId === nextGroupId);
  if (!sameGroup && nextGroupId && state.v23Groups && Array.isArray(state.v23Groups.groups)) {
    const nextGrp = state.v23Groups.groups.find((g) => g.group_id === nextGroupId);
    if (nextGrp && nextGrp.kind === 'screening_group') {
      state.v23ScreenFilter = (state.statusFilter === 'pending' && nextGrp.confirmed_count > 0 && nextGrp.pending_count > 0)
        ? 'pending'
        : 'all';
    }
  }
  const seq = ++state.loadSeq;
  // Keep the previous record intact and inert until the requested ID is verified.
  state.loading = true;
  clearProgressBarTimer();
  updateActionButtons();
  try {
    const cached = !force && getCachedDetail(targetId);
    if (!state.detail) {
      renderLoadingState(targetId);
      if (pane) pane.prepareReaction(targetId);
    } else if (!cached) {
      state.progressBarTimer = setTimeout(() => {
        if (seq === state.loadSeq) setProgressBar(true);
      }, 150);
    }
    const detail = cached || await api(reactionDetailPath(targetId));
    if (seq !== state.loadSeq) return false;
    verifyDetail(targetId, detail);
    if (!cached) cacheDetail(targetId, detail);
    state.lastGroupId = nextGroupId;
    hydrateDetail(detail, { sameGroup });
    if (pane) await pane.setReaction(detail);
    if (seq !== state.loadSeq) return false;
    if (!silentUrl) syncUrl(push ? { push: true } : { replace: true });
    scheduleNeighborPrefetch();
    return true;
  } catch (err) {
    if (seq !== state.loadSeq) return false;
    invalidateDetailCache(targetId);
    if (state.writing) throw err;
    state.loadError = err.message || String(err);
    showEmptyState({ title: '无法载入反应 ' + targetId, detail: state.loadError + '。请从列表重新选择。' });
    showToast('载入失败：' + state.loadError, 'error', 5000);
    return false;
  } finally {
    if (seq === state.loadSeq) {
      clearProgressBarTimer();
      state.loading = false;
      updateActionButtons();
    }
  }
}
