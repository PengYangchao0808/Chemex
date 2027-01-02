function navigateReaction(delta) {
  if (state.writing || state.loading) return;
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
  if (REVIEW_MODE) {
    byId('p6Light').value = byId('p6Tier').value = '';
    const bEl = byId('p6Bucket'); if (bEl) bEl.value = '';
    const sEl = byId('p6Sort'); if (sEl) sEl.value = 'paper';
  }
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

  const v23Meta = d.v23_meta || null;
  if (v23Meta) {
    const metaSec = document.createElement('section'); metaSec.className = 'cx-trace-section';
    const metaTitle = document.createElement('h3'); metaTitle.className = 'cx-trace-section-title'; metaTitle.textContent = '记录元数据与机器诊断';
    const dl = document.createElement('dl'); dl.className = 'cx-trace-kv';
    const addKv = (k, v) => {
      if (v === null || v === undefined || v === '') return;
      const dt = document.createElement('dt'); dt.textContent = k;
      const dd = document.createElement('dd'); dd.textContent = String(v);
      dl.append(dt, dd);
    };
    addKv('分层', v23Meta.record_tier);
    addKv('构型口径', v23Meta.stereo_scope === 'absolute' ? '绝对构型 (absolute)' : '相对构型 (relative)');
    addKv('视觉状态', v23Meta.visual_status + (v23Meta.repair_rounds ? ' · 修复 ' + v23Meta.repair_rounds + ' 轮' : ''));
    addKv('待修原因', v23Meta.unresolved_reason);
    addKv('多步告警', v23Meta.collapsed_warning ? 'MULTISTEP_COLLAPSED（建议拆分为独立步骤或 substeps）' : '');
    addKv('SI 文档', v23Meta.si_available === false ? '缺失（待下载）' : '已挂载');
    if (v23Meta.hrms_status) {
      const ppm = typeof v23Meta.hrms_delta_ppm === 'number' ? ' (' + (v23Meta.hrms_delta_ppm >= 0 ? '+' : '') + v23Meta.hrms_delta_ppm.toFixed(2) + ' ppm)' : '';
      addKv('HRMS', v23Meta.hrms_status + (v23Meta.hrms_isotope_peak ? ' [' + v23Meta.hrms_isotope_peak + ']' : '') + ppm);
      addKv('HRMS 分子式', [v23Meta.hrms_observed_formula, v23Meta.hrms_calc_formula].filter(Boolean).join(' vs '));
    }
    if (v23Meta.formula_mismatch_attribution && v23Meta.formula_mismatch_attribution.category) {
      addKv('分子式归因', v23Meta.formula_mismatch_attribution.category);
    }
    if (v23Meta.unlisted_rule_attribution && v23Meta.unlisted_rule_attribution.category) {
      addKv('未命中规则', v23Meta.unlisted_rule_attribution.category);
    }
    if (Array.isArray(v23Meta.conflicts) && v23Meta.conflicts.length) {
      addKv('主文/SI 冲突', v23Meta.conflicts.length + ' 项');
    }
    metaSec.append(metaTitle, dl);
    body.appendChild(metaSec);
  }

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
  if (!reviewReady()) return;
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
  if (!reviewReady()) return;
  const current = String(state.form.notes ?? '');
  const machine = String((state.detail.machine_payload && state.detail.machine_payload.notes) || '');
  byId('rejectReason').value = current !== machine ? current : '';
  byId('rejectError').hidden = true;
  openDialog('rejectDialog');
  setTimeout(() => byId('rejectReason').focus(), 30);
}

async function onRejectGo() {
  if (!reviewReady()) return;
  const reason = byId('rejectReason').value.trim() || '有误 · 待 Agent 重查';
  const error = byId('rejectError');
  state.form.notes = reason; state.touched.add('notes'); byId('notesInput').value = reason;
  state.evalResult = evaluateForm(); renderFieldMarks(); renderNotesMeta();
  if (Object.keys(state.evalResult.errors).length) {
    error.textContent = '其他字段格式有误，请先修正：' + Object.values(state.evalResult.errors)[0]; error.hidden = false; return;
  }
  closeDialog('rejectDialog');
  await submitReview('reject');
}

// ------------------------------------------------------- write path
async function refreshReviewQueue() {
  const wb = await api(workbenchListPath(), { timeoutMs: 20000 });
  assignWorkbench(wb);
  recomputeFiltered();
  if (state.v23Active) await fetchV23Groups();
  renderFilters();
}

function reviewRefreshFailed(message, err) {
  invalidateDetailCache();
  state.loadError = err.message || String(err);
  showEmptyState({ title: message, detail: state.loadError + '。请刷新页面后核对状态。' });
  showToast(message + '，请刷新后核对，勿重复提交。', 'error', 6500);
}

function applyLocalVerdictToQueue(reactionId, decision, result) {
  const idx = state.list.findIndex((r) => r.reaction_id === reactionId);
  if (idx < 0) return false;
  const item = state.list[idx];
  const prevCs = item.candidate_status;
  const nextVerdict = (result && result.verdict) || (decision === 'reject' ? 'REJECTED' : (decision === 'confirm' ? 'CONFIRMED' : item.review_status));
  const nextCs = nextVerdict === 'REJECTED' ? 'rejected' : ((nextVerdict === 'CONFIRMED' || nextVerdict === 'EDITED_CONFIRMED') ? 'verified' : prevCs);
  item.review_status = nextVerdict;
  item.candidate_status = nextCs;
  item.state_kind = nextCs;
  if (result && Number.isInteger(result.revision)) item.revision = result.revision;
  const paper = state.papers.find((p) => p.paper_id === item.paper_id);
  if (paper && prevCs !== nextCs) {
    if (prevCs && typeof paper[prevCs] === 'number' && paper[prevCs] > 0) paper[prevCs] -= 1;
    if (nextCs) paper[nextCs] = Number(paper[nextCs] || 0) + 1;
  }
  if (typeof qhInvalidatePaper === 'function') qhInvalidatePaper(item.paper_id);
  return true;
}

async function refreshAfterWrite(previousIndex, advance = false, localUpdate = null) {
  if (REVIEW_MODE && !state.v23Active && localUpdate && applyLocalVerdictToQueue(localUpdate.reactionId, localUpdate.decision, localUpdate.result)) {
    recomputeFiltered();
    renderFilters();
    if (!state.filtered.some((r) => r.reaction_id === state.currentId)) {
      if (!state.filtered.length) {
        state.statusFilter = 'all'; recomputeFiltered(); renderFilters();
      }
      if (state.filtered.length) {
        const idx = Math.min(Math.max(previousIndex, 0), state.filtered.length - 1);
        const next = state.filtered[idx] || state.filtered[0];
        if (next && next.reaction_id !== state.currentId) return loadReaction(next.reaction_id, { force: true });
      }
    }
    if (advance) {
      const idx = state.filtered.findIndex(r => r.reaction_id === state.currentId);
      const next = idx >= 0 && state.filtered[idx + 1];
      if (next) return loadReaction(next.reaction_id, { force: true });
      if (state.paperFilter && typeof qhNotifyPaperDone === 'function') {
        const shown = await qhNotifyPaperDone(state.paperFilter);
        if (!shown) showToast('已确认 · 这是当前筛选的最后一条', 'info', 2000);
      } else {
        showToast('已确认 · 这是当前筛选的最后一条', 'info', 2000);
      }
    }
    await refreshCurrentDetail();
    syncUrl({ replace: true });
    return;
  }
  await refreshReviewQueue();
  if (!state.filtered.some((r) => r.reaction_id === state.currentId)) {
    if (!state.filtered.length) {
      if (state.v23Active && state.statusFilter === 'pending') {
        if (typeof showAllDoneState === 'function') showAllDoneState();
        else showEmptyState({ title: '当前筛选已全部审核通过 ✓', detail: '已通过条目在顶栏「已通过」列表查看。', allowClear: false });
        return;
      }
      state.statusFilter = 'all'; recomputeFiltered(); renderFilters();
    }
    if (state.filtered.length) {
      const idx = Math.min(Math.max(previousIndex, 0), state.filtered.length - 1);
      const next = state.filtered[idx] || state.filtered[0];
      if (next && next.reaction_id !== state.currentId) return loadReaction(next.reaction_id, { force: true });
    }
  }
  if (advance) {
    const idx = state.filtered.findIndex(r => r.reaction_id === state.currentId);
    const next = idx >= 0 && state.filtered[idx + 1];
    if (next) return loadReaction(next.reaction_id, { force: true });
    showToast('已确认 · 这是当前筛选的最后一条', 'info', 2400);
  }
  await refreshCurrentDetail();
  syncUrl({ replace: true });
}

async function submitReview(decision) {
  if (REVIEW_MODE && state.review?.m4_frozen) { showToast('M4 冻结，请先完成盲检','warn',3200); return false; }
  if (!reviewReady()) return false;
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
  const { reaction_id, revision } = state.detail;
  const wasConfirm = decision === 'confirm';
  let saved = false;
  const requestId = (globalThis.crypto && typeof globalThis.crypto.randomUUID === 'function')
    ? globalThis.crypto.randomUUID() : 'req-' + Date.now() + '-' + Math.random().toString(16).slice(2);
  setReviewWriting(true);
  try {
    const result = await api(REVIEW_MODE ? '/api/p6c/verdict' : '/api/apply-review-patch', {
      method: 'POST', timeoutMs: 30000,
      body: { reaction_id, expected_revision: revision, decision, changes, reviewer: 'local-human', request_id: requestId },
    });
    saved = true;
    if (result.auto_synced_count > 0) invalidateDetailCache();
    else invalidateDetailCache(reaction_id);
    state.touched = new Set(); state.dirty = false; if (state.structure) state.structure.dirty = false;
    const labels = { confirm: '已确认通过', draft_edit: '草稿已保存', needs_fix: '已标记需修', reject: '已排除', reextract: '已请求重跑提取' };
    const isV23Confirm = wasConfirm && (state.v23Active || !!(state.detail && state.detail.v23_meta));
    // Compound graph references now propagate automatically server-side; revert lives in 「已通过」.
    if (!isV23Confirm) {
      showToast((labels[decision] || '已提交') + ' · ' + state.currentId + ' · rev ' + (result.revision ?? '?'), 'ok', 3300);
    }
    await refreshAfterWrite(previousIndex, wasConfirm || decision === 'reject', { reactionId: reaction_id, decision, result });
    if (wasConfirm) { try { byId('currentId').focus({ preventScroll: true }); } catch { /* ignore */ } }
    return true;
  } catch (err) {
    if (saved) {
      reviewRefreshFailed('已保存，但刷新失败', err);
    } else if (err.status === 409 && (!state.v23Active || /revision conflict/i.test(err.message))) {
      invalidateDetailCache();
      try {
        await refreshReviewQueue();
        if (state.list.some(r => r.reaction_id === reaction_id)) {
          await refreshCurrentDetail();
          showToast('版本冲突，未提交。已载入最新版本，请重新核对。', 'error', 6500);
        } else {
          showEmptyState({ title: '版本冲突，未提交', detail: '原反应已不在当前队列中，请重新选择。' });
        }
      } catch (reloadErr) {
        reviewRefreshFailed('版本冲突，未提交且重新载入失败', reloadErr);
      }
    } else {
      showToast('提交失败：' + (err.message || err) + '（本地编辑未丢失）', 'error', 6000);
    }
    return false;
  } finally {
    setReviewWriting(false);
  }
}

function skipCurrentReaction() {
  if (!state.detail || state.loading || state.writing) return;
  const idx = state.filtered.findIndex((r) => r.reaction_id === state.currentId);
  if (idx < 0 || idx >= state.filtered.length - 1) { showToast('已是当前筛选的最后一条反应', 'info', 2000); return; }
  navigateReaction(1);
}

function openRawJsonDialog() {
  if (!reviewReady()) return;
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
  if (!reviewReady()) return;
  state.evalResult = evaluateForm();
  const intro = qs('#reextractDialog .cx-confirm-warning p');
  if (intro) intro.textContent = state.dirty
    ? '这条反应会转入「待复核」，并新增一条重跑请求记录；当前未保存的字段与结构修改会随请求一并提交。不会修改原文 PDF，也不会删除已有审核记录。'
    : '这条反应会转入「待复核」，并新增一条重跑请求记录；不会修改原文 PDF，也不会删除已有审核记录。当前没有未保存修改。';
  byId('reextractGo').disabled = false;
  openDialog('reextractDialog');
}

async function requestReextract() {
  if (!reviewReady()) return;
  byId('reextractGo').disabled = true;
  closeDialog('reextractDialog');
  const ok = await submitReview('reextract');
  if (!ok) byId('reextractGo').disabled = false;
}

function openResetDialog() {
  if (!reviewReady()) return;
  if (!state.dirty) { showToast('当前没有未保存的修改', 'info', 2000); return; }
  openDialog('resetDialog');
}

function resetLocalEdits() {
  if (!reviewReady()) return;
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
  if (!reviewReady() || !state.structure) return;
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
  // Non-blocking UX: never trap navigation behind a modal; header #dirtyIndicator marks unsaved edits.
  return Promise.resolve(true);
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

function triggerConfirmAction() {
  if (!reviewReady()) return;
  void submitReview('confirm');
}

function handleGlobalKeydown(event) {
  if (event.defaultPrevented) return;
  const mod = event.ctrlKey || event.metaKey;
  const key = event.key;
  const low = key.toLowerCase();
  if (event.repeat && ['a', 'f', 'enter'].includes(low) && (mod || !isEditableTarget(event.target))) {
    event.preventDefault();
    return;
  }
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
    if (low === 'enter') { event.preventDefault(); if (!dialogOpen && state.detail && !state.writing) triggerConfirmAction(); return; }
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
  if (low === 'a') { event.preventDefault(); triggerConfirmAction(); return; }
  if (low === 'f') { event.preventDefault(); if (!reviewReady()) return; void submitReview('needs_fix'); return; }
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
  byId('btnConfirm').addEventListener('click', () => triggerConfirmAction());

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
    if (state.writing || state.loading) return;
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
  window.addEventListener('popstate', () => { void onPopState(); });
  if (EMBED_PANEL) {
    byId('embedPrev').addEventListener('click', () => navigateReaction(-1));
    byId('embedNext').addEventListener('click', () => navigateReaction(1));
    window.addEventListener('message', (event) => { void onEmbedMessage(event); });
  }
  // Bind v2.3 controls in Figure-3 mode too (REVIEW_MODE is false under ?review=0&v23=1).
  const onEl = (id, ev, fn) => { const n = byId(id); if (n) n.addEventListener(ev, fn); };
  onEl('errorSetBtn', 'click', () => { void openErrorSetDialog(); });
  onEl('compoundLibBtn', 'click', () => { if (typeof openCompoundLibDialog === 'function') void openCompoundLibDialog(); });
  onEl('embedErrorSetBtn', 'click', () => { void openErrorSetDialog(); });
  onEl('errorSetCopyBtn', 'click', () => {
    if (!state.lastErrorSet) return;
    navigator.clipboard?.writeText(JSON.stringify(state.lastErrorSet, null, 2))
      .then(() => showToast('已复制错误集合 JSON', 'ok', 2000))
      .catch(() => showToast('复制失败', 'warn', 2000));
  });
  onEl('errorSetDownloadBtn', 'click', () => {
    if (!state.lastErrorSet) return;
    const blob = new Blob([JSON.stringify(state.lastErrorSet, null, 2)], { type: 'application/json;charset=utf-8' });
    const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = 'v23_error_set.json'; a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1500);
  });
  onEl('v23QueueTabs', 'click', (e) => {
    const btn = e.target.closest('[data-queue-tab]'); if (!btn) return;
    void changeStatusFilter(btn.dataset.queueTab);
  });
  onEl('v23SubsetRow', 'click', (e) => {
    const btn = e.target.closest('[data-v23-subset]'); if (!btn) return;
    void switchV23Subset(btn.dataset.v23Subset);
  });
  onEl('v23ViewModeRow', 'click', (e) => {
    const btn = e.target.closest('[data-view-mode]'); if (!btn) return;
    state.v23ViewMode = btn.dataset.viewMode === 'flat' ? 'flat' : 'aggregated';
    updateV23ViewModeLabels();
    renderQueueList();
  });
  if (REVIEW_MODE) bindReviewEvents();
}

