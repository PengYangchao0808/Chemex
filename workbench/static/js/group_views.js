// Smart-card aggregation views (multi-step route timeline & condition-screening table),
// split pending/confirmed Queue modal, differential updates, and compound reference chips.
// Bundled into /static/js/app.js via assets.py; shares module scope cleanly.

function v23GroupMap() {
  return (state.v23Groups && state.v23Groups.reaction_to_group) || {};
}

function activeV23Group() {
  if (!state.v23Active || !state.currentId || !state.v23Groups || !Array.isArray(state.v23Groups.groups)) return null;
  const gid = v23GroupMap()[state.currentId];
  if (!gid) return null;
  return state.v23Groups.groups.find((g) => g.group_id === gid) || null;
}

function groupKindLabel(kind) {
  if (kind === 'route_chain') return '路线序列';
  if (kind === 'screening_group') return '条件筛选';
  return '单步';
}

function isRowAnomalyOrLowYield(row) {
  if (!row) return false;
  if (row.has_error || row.light === 'RED' || row.outcome === 'no_reaction' || row.outcome === 'trace' || row.outcome === 'decomposition' || !row.has_product) return true;
  const m = /(\d+(?:\.\d+)?)\s*%/.exec(String(row.yield_raw || ''));
  return m ? Number(m[1]) < 40 : (String(row.yield_raw || '').trim() === '—' || String(row.yield_raw || '').trim() === 'NR' || String(row.yield_raw || '').trim() === 'nd');
}

function formatGroupScalar(val, unit) {
  if (val === null || val === undefined || val === '') return '—';
  const s = String(val).trim();
  if (!s) return '—';
  return /^[+-]?(?:\d+\.?\d*|\.\d+)$/.test(s) ? (s + unit) : s;
}

function updateV23GroupPanelPlacement(group) {
  const panel = byId('v23GroupPanel');
  const body = byId('reviewBody');
  const scheme = byId('schemeArea');
  const fields = byId('fieldsArea');
  if (!panel || !body || !scheme || !fields) return;
  if (!group || group.kind === 'single') return;
  if (group.kind === 'route_chain') {
    if (panel.nextElementSibling !== scheme) body.insertBefore(panel, scheme);
  } else {
    if (panel.nextElementSibling !== fields) body.insertBefore(panel, fields);
  }
}

async function fetchV23Groups() {
  if (!state.v23Active) return null;
  try {
    const qs = new URLSearchParams({ subset: state.v23Subset || 'all' });
    if (state.paperFilter) qs.set('paper', state.paperFilter);
    const data = await api('/api/v23/groups?' + qs.toString(), { timeoutMs: 20000 });
    state.v23Groups = data;
    updateV23ViewModeLabels();
    return data;
  } catch (err) {
    state.v23Groups = null;
    console.warn('[chemex] fetch /api/v23/groups failed', err);
    return null;
  }
}

function updateV23ViewModeLabels() {
  const row = byId('v23ViewModeRow');
  if (!row) return;
  row.hidden = !state.v23Active;
  const g = state.v23Groups;
  const aggBtn = row.querySelector('[data-view-mode="aggregated"]');
  const flatBtn = row.querySelector('[data-view-mode="flat"]');
  if (aggBtn) {
    aggBtn.textContent = g ? ('聚合视图（' + g.total_cards + ' 卡）') : '聚合视图';
    aggBtn.classList.toggle('is-active', state.v23ViewMode !== 'flat');
    aggBtn.setAttribute('aria-pressed', String(state.v23ViewMode !== 'flat'));
  }
  if (flatBtn) {
    flatBtn.textContent = g ? ('平铺视图（' + g.total_records + ' 条）') : '平铺视图';
    flatBtn.classList.toggle('is-active', state.v23ViewMode === 'flat');
    flatBtn.setAttribute('aria-pressed', String(state.v23ViewMode === 'flat'));
  }
}

async function batchConfirmGroup(group, ids) {
  if (!state.v23Active || !reviewReady()) return;
  const targets = Array.isArray(ids) ? ids.filter(Boolean) : [];
  if (!targets.length) { showToast('没有可确认的条目', 'info', 2200); return; }
  const prevIndex = state.filtered.findIndex((r) => r.reaction_id === state.currentId);
  let saved = false;
  setReviewWriting(true);
  try {
    const res = await api('/api/v23/batch-confirm', {
      method: 'POST',
      timeoutMs: 30000,
      body: { reaction_ids: targets, reviewer: 'local-human', skip_errors: true },
    });
    saved = true;
    invalidateDetailCache();
    const skipped = (res.skipped_ids || []).length;
    if (skipped) {
      showToast('已确认 ' + (res.count || 0) + ' 条（跳过 ' + skipped + ' 条需修/异常项）', 'ok', 2800);
    }
    await refreshAfterWrite(prevIndex);
  } catch (err) {
    if (saved) reviewRefreshFailed('批量确认已保存，但刷新失败', err);
    else showToast('批量确认失败：' + (err.message || err), 'error', 4500);
  } finally {
    setReviewWriting(false);
  }
}

function showAllDoneState() {
  const confCount = state.list.filter((r) => r.review_status === 'human_confirmed').length;
  showEmptyState({
    title: '当前筛选已全部审核通过 ✓',
    detail: '已通过 ' + confCount + ' 条已单独归入顶栏「已通过」列表，可随时切换查看或撤回。',
    allowClear: false,
  });
}

function updateGroupActiveOnly(panel, group) {
  if (group.kind === 'route_chain') {
    for (const btn of panel.querySelectorAll('.cx-route-step')) {
      btn.classList.toggle('is-active', btn.dataset.reactionId === state.currentId);
    }
    return;
  }
  for (const tr of panel.querySelectorAll('tbody tr[data-reaction-id]')) {
    tr.classList.toggle('is-current', tr.dataset.reactionId === state.currentId);
  }
}

function renderRouteTimelineCard(panel, group) {
  const head = document.createElement('div');
  head.className = 'cx-gp-head';
  const left = document.createElement('div');
  left.className = 'cx-gp-title-wrap';
  const badge = document.createElement('span');
  badge.className = 'cx-gp-badge is-route';
  badge.textContent = '路线序列';
  const title = document.createElement('strong');
  title.className = 'cx-gp-title';
  title.textContent = group.title || group.group_id;
  const prog = document.createElement('span');
  prog.className = 'cx-gp-progress';
  prog.textContent = '已确认 ' + group.confirmed_count + '/' + group.count;
  left.append(badge, title, prog);

  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'cx-gp-batch-btn';
  btn.disabled = group.all_confirmed || state.writing;
  btn.textContent = group.all_confirmed ? '整条已通过 ✓' : '整条路线已核对';
  btn.title = '一键确认本路线中无错误的全部步骤（写入 v23_human_verdicts.json）';
  btn.addEventListener('click', () => { void batchConfirmGroup(group, group.member_ids); });
  head.append(left, btn);

  const strip = document.createElement('div');
  strip.className = 'cx-route-timeline';
  const rows = group.rows || [];
  rows.forEach((row, idx) => {
    if (idx > 0) {
      const arr = document.createElement('span');
      arr.className = 'cx-route-arrow';
      arr.setAttribute('aria-hidden', 'true');
      arr.textContent = '→';
      strip.appendChild(arr);
    }
    const chip = document.createElement('button');
    chip.type = 'button';
    chip.className = 'cx-route-step'
      + (row.reaction_id === state.currentId ? ' is-active' : '')
      + (row.review_status === 'human_confirmed' ? ' is-confirmed' : '')
      + (row.has_error ? ' is-error' : '');
    chip.dataset.reactionId = row.reaction_id;
    chip.title = (row.label || row.unit_id) + (row.conditions_raw ? ' · ' + row.conditions_raw : '');

    const top = document.createElement('span');
    top.className = 'cx-route-step-top';
    const sTag = document.createElement('b');
    sTag.textContent = 'S' + row.step + (row.unit_id ? ' · ' + row.unit_id : '');
    top.appendChild(sTag);
    if (row.review_status === 'human_confirmed') {
      const ok = document.createElement('span');
      ok.className = 'cx-route-check';
      ok.textContent = '✓';
      top.appendChild(ok);
    }
    const sub = document.createElement('span');
    sub.className = 'cx-route-step-sub';
    const bits = [];
    if (row.yield_raw && row.yield_raw !== '—') bits.push(row.yield_raw);
    if (row.selectivity_short) bits.push(row.selectivity_short);
    else if (row.reaction_type) bits.push(row.reaction_type);
    sub.textContent = bits.join(' · ') || '点击核对';

    chip.append(top, sub);
    chip.addEventListener('click', () => {
      if (row.reaction_id && row.reaction_id !== state.currentId) {
        void selectReaction(row.reaction_id, { push: true });
      }
    });
    strip.appendChild(chip);
  });

  panel.replaceChildren(head, strip);
  panel.className = 'cx-group-card is-route';
  panel.hidden = false;
}

function renderScreeningTableCard(panel, group) {
  const prevWrap = panel.querySelector('.cx-screen-table-wrap');
  const prevScroll = prevWrap ? prevWrap.scrollTop : 0;

  const head = document.createElement('div');
  head.className = 'cx-gp-head';
  const left = document.createElement('div');
  left.className = 'cx-gp-title-wrap';
  const badge = document.createElement('span');
  badge.className = 'cx-gp-badge is-screen';
  badge.textContent = '条件筛选';
  const title = document.createElement('strong');
  title.className = 'cx-gp-title';
  title.textContent = group.title || group.group_id;
  const prog = document.createElement('span');
  prog.className = 'cx-gp-progress';
  prog.textContent = '已确认 ' + group.confirmed_count + '/' + group.count;
  left.append(badge, title, prog);

  const tools = document.createElement('div');
  tools.className = 'cx-gp-tools';

  const filterBar = document.createElement('div');
  filterBar.className = 'cx-screen-filters';
  const fMode = state.v23ScreenFilter || 'all';
  const allRows = group.rows || [];
  const counts = {
    pending: allRows.filter((r) => r.review_status !== 'human_confirmed').length,
    confirmed: allRows.filter((r) => r.review_status === 'human_confirmed').length,
    anomaly: allRows.filter(isRowAnomalyOrLowYield).length,
    all: allRows.length,
  };
  const tabs = [['pending', '未审'], ['anomaly', '异常·低产率'], ['all', '全部']];
  if (counts.confirmed > 0) tabs.splice(1, 0, ['confirmed', '已通过']);
  tabs.forEach(([key, label]) => {
    const fb = document.createElement('button');
    fb.type = 'button';
    fb.className = 'cx-screen-filter' + (fMode === key ? ' is-active' : '');
    fb.textContent = label + ' ' + counts[key];
    fb.addEventListener('click', () => {
      state.v23ScreenFilter = key;
      renderV23GroupCard({ forceRebuild: true });
    });
    filterBar.appendChild(fb);
  });

  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'cx-gp-batch-btn';
  btn.disabled = group.all_confirmed || state.writing;
  btn.textContent = group.all_confirmed ? '整组已通过 ✓' : '整组确认';
  btn.title = '一键确认本组无错误的全部条件条目（跳过异常/需修）';
  btn.addEventListener('click', () => { void batchConfirmGroup(group, group.member_ids); });
  tools.append(filterBar, btn);
  head.append(left, tools);

  const showSel = !!group.has_selectivity;
  const selHeader = group.selectivity_header || '比例 / 选择性';
  const colCount = showSel ? 9 : 8;

  const wrap = document.createElement('div');
  wrap.className = 'cx-screen-table-wrap';
  const table = document.createElement('table');
  table.className = 'cx-screen-table';
  const thead = document.createElement('thead');
  const hrow = document.createElement('tr');
  const headers = ['#', 'Entry', '试剂 / 催化', '溶剂', '温度', '时间'];
  if (showSel) headers.push(selHeader);
  headers.push('产率', '确认');
  headers.forEach((h) => {
    const th = document.createElement('th');
    th.textContent = h;
    hrow.appendChild(th);
  });
  thead.appendChild(hrow);
  table.appendChild(thead);

  const tbody = document.createElement('tbody');
  const filteredRows = allRows.filter((r) => {
    if (fMode === 'anomaly') return isRowAnomalyOrLowYield(r);
    if (fMode === 'pending') return r.review_status !== 'human_confirmed';
    if (fMode === 'confirmed') return r.review_status === 'human_confirmed';
    return true;
  });
  if (!filteredRows.length) {
    const tr = document.createElement('tr');
    const td = document.createElement('td');
    td.colSpan = colCount;
    td.className = 'cx-screen-empty';
    td.textContent = '当前筛选下无条件条目';
    tr.appendChild(td);
    tbody.appendChild(tr);
  } else {
    filteredRows.forEach((row, idx) => {
      const tr = document.createElement('tr');
      tr.className = (row.reaction_id === state.currentId ? 'is-current' : '')
        + (row.review_status === 'human_confirmed' ? ' is-confirmed' : '')
        + (row.has_error ? ' is-error' : '');
      tr.dataset.reactionId = row.reaction_id;

      const addTd = (text, cls = '') => {
        const td = document.createElement('td');
        if (cls) td.className = cls;
        td.textContent = text;
        tr.appendChild(td);
        return td;
      };
      addTd(String(idx + 1), 'is-num');
      const entryTd = document.createElement('td');
      entryTd.className = 'is-entry';
      entryTd.title = row.reaction_id + (row.attach_reason ? ' · 同表归并' : '');
      entryTd.textContent = String(row.unit_id || row.label || '—');
      if (row.has_product === false) {
        const neg = document.createElement('span');
        neg.className = 'cx-neg-tag';
        neg.textContent = '未检出';
        entryTd.appendChild(neg);
      }
      tr.appendChild(entryTd);

      const rTd = addTd(row.reagents_short || '—', 'is-reagent');
      rTd.title = row.conditions_raw || '';
      addTd(row.solvent || '—');
      addTd(formatGroupScalar(row.temperature_c, ' °C'), 'is-num');
      addTd(formatGroupScalar(row.time_h, ' h'), 'is-num');

      if (showSel) {
        const selTd = document.createElement('td');
        selTd.className = 'is-sel';
        selTd.title = row.selectivity_raw || '';
        selTd.textContent = row.selectivity_short || '—';
        if (row.is_ratio_inverted) {
          const inv = document.createElement('span');
          inv.className = 'cx-ratio-inv';
          inv.textContent = '反转';
          selTd.appendChild(inv);
        }
        tr.appendChild(selTd);
      }

      addTd(String(row.yield_raw || '—'), 'is-yield');

      const actTd = document.createElement('td');
      actTd.className = 'is-action';
      const ck = document.createElement('button');
      ck.type = 'button';
      ck.className = 'cx-row-confirm-btn' + (row.review_status === 'human_confirmed' ? ' is-done' : '');
      ck.textContent = row.review_status === 'human_confirmed' ? '撤回' : '核对';
      ck.title = row.review_status === 'human_confirmed' ? '撤回此行至待审' : '快速确认这一行';
      ck.addEventListener('click', (e) => {
        e.stopPropagation();
        if (row.review_status !== 'human_confirmed') {
          void batchConfirmGroup(group, [row.reaction_id]);
        } else {
          void undoLastV23Verdict(row.reaction_id, null);
        }
      });
      actTd.appendChild(ck);
      tr.appendChild(actTd);

      tr.addEventListener('click', () => {
        if (row.reaction_id && row.reaction_id !== state.currentId) {
          void selectReaction(row.reaction_id, { push: true });
        }
      });
      tbody.appendChild(tr);
    });
  }
  table.appendChild(tbody);
  wrap.appendChild(table);

  panel.replaceChildren(head, wrap);
  wrap.scrollTop = prevScroll;
  panel.className = 'cx-group-card is-screening';
  panel.hidden = false;
}

async function batchConfirmReviewTable(tg) {
  if (!tg || !Array.isArray(tg.pending_items) || !tg.pending_items.length || state.writing) return;
  const targets = tg.pending_items;
  setReviewWriting(true);
  let okCount = 0;
  let skipCount = 0;
  try {
    for (const it of targets) {
      try {
        const rid = (globalThis.crypto && typeof globalThis.crypto.randomUUID === 'function')
          ? globalThis.crypto.randomUUID() : 'req-' + Date.now() + '-' + Math.random().toString(16).slice(2);
        const res = await api('/api/p6c/verdict', {
          method: 'POST', timeoutMs: 15000,
          body: { reaction_id: it.reaction_id, expected_revision: it.revision, decision: 'confirm', changes: {}, reviewer: 'local-human', request_id: rid },
        });
        if (typeof applyLocalVerdictToQueue === 'function') applyLocalVerdictToQueue(it.reaction_id, 'confirm', res);
        okCount += 1;
      } catch {
        skipCount += 1;
      }
    }
    recomputeFiltered();
    renderFilters();
    showToast('已确认 ' + okCount + ' 条' + (skipCount ? '（跳过 ' + skipCount + ' 条冲突）' : ''), okCount ? 'ok' : 'warn', 2600);
    await refreshCurrentDetail();
  } finally {
    setReviewWriting(false);
  }
}

function renderReviewTableGroupCard(panel, tg) {
  const body = byId('reviewBody');
  const fields = byId('fieldsArea');
  if (body && fields && panel.nextElementSibling !== fields) body.insertBefore(panel, fields);
  const head = document.createElement('div'); head.className = 'cx-gp-head';
  const tw = document.createElement('div'); tw.className = 'cx-gp-title-wrap';
  const badge = document.createElement('span'); badge.className = 'cx-gp-badge is-screen';
  badge.textContent = tg.kind === 'screening' ? '条件筛选' : '同表汇总';
  const title = document.createElement('span'); title.className = 'cx-gp-title';
  title.textContent = tg.title;
  const prog = document.createElement('span'); prog.className = 'cx-gp-progress';
  prog.textContent = tg.confirmed_count + ' / ' + tg.count;
  tw.append(badge, title, prog);
  head.appendChild(tw);
  if (Array.isArray(tg.pending_items) && tg.pending_items.length > 0) {
    const tools = document.createElement('div'); tools.className = 'cx-gp-tools';
    const bbtn = document.createElement('button'); bbtn.type = 'button'; bbtn.className = 'cx-gp-batch-btn';
    bbtn.textContent = '全部通过 (' + tg.pending_items.length + ')';
    bbtn.addEventListener('click', () => { void batchConfirmReviewTable(tg); });
    tools.appendChild(bbtn);
    head.appendChild(tools);
  }
  const wrap = document.createElement('div'); wrap.className = 'cx-review-gtbl-wrap';
  const table = document.createElement('table'); table.className = 'cx-review-gtbl';
  const thead = document.createElement('thead'); const htr = document.createElement('tr');
  for (const h of ['#', '条目', '溶剂', '温度', '时间', '试剂', '产率', '状态']) {
    const th = document.createElement('th'); th.textContent = h; htr.appendChild(th);
  }
  thead.appendChild(htr); table.appendChild(thead);
  const tbody = document.createElement('tbody');
  tg.rows.forEach((row, idx) => {
    const tr = document.createElement('tr');
    tr.className = (row.is_current ? 'is-current ' : '') + (row.candidate_status === 'verified' ? 'is-done' : row.candidate_status === 'rejected' ? 'is-rejected' : '');
    const td = (txt, cls) => { const el = document.createElement('td'); if (cls) el.className = cls; el.textContent = txt; tr.appendChild(el); return el; };
    td(String(idx + 1), 'is-num');
    const shortLbl = String(row.entry_label || '').replace(/^Table\s*\d+\s*entry\s*/i, 'e').replace(/:\s.*$/, '');
    const eTd = td(shortLbl || String(row.entry_label || '—'), 'is-entry'); eTd.title = row.entry_label || '';
    td(row.solvent || '—');
    td(formatGroupScalar(row.temperature_c, ' °C'), 'is-num');
    td(formatGroupScalar(row.time_h, ' h'), 'is-num');
    const rTd = td(row.reagents_short || '—', 'is-reagent'); rTd.title = row.conditions_raw || '';
    const yShort = String(row.yield_raw || '').replace(/^([<>≤≥~]?\s*\d+(?:\.\d+)?\s*%).+$/, '$1').trim();
    const yTd = td(yShort || '—', 'is-yield'); yTd.title = row.yield_raw || '';
    const sTxt = row.candidate_status === 'verified' ? '✓' : row.candidate_status === 'rejected' ? '有误' : (row.hrms_mismatch ? 'HRMS' : '待审');
    td(sTxt, 'is-state');
    tr.addEventListener('click', () => {
      if (row.reaction_id && row.reaction_id !== state.currentId) void selectReaction(row.reaction_id, { push: true });
    });
    tbody.appendChild(tr);
  });
  table.appendChild(tbody); wrap.appendChild(table);
  panel.replaceChildren(head, wrap);
  panel.className = 'cx-group-card is-screening';
  panel.dataset.sig = 'rev:' + tg.key + ':' + tg.confirmed_count + ':' + currentIdSafe();
  panel.hidden = false;
  document.documentElement.classList.add('cx-has-screening-group');
}
function currentIdSafe() { return state.currentId || ''; }

function renderV23GroupCard({ forceRebuild = false } = {}) {
  const panel = byId('v23GroupPanel');
  if (!panel) return;
  if (!state.v23Active) {
    const tg = state.detail && state.detail.table_group ? state.detail.table_group : null;
    if (tg && Array.isArray(tg.rows) && tg.rows.length >= 2) {
      renderReviewTableGroupCard(panel, tg);
      return;
    }
    panel.hidden = true;
    panel.replaceChildren();
    panel.dataset.sig = '';
    document.documentElement.classList.remove('cx-has-screening-group', 'cx-has-route-group');
    return;
  }
  const group = activeV23Group();
  if (!group || group.kind === 'single') {
    panel.hidden = true;
    panel.replaceChildren();
    panel.dataset.groupId = '';
    panel.dataset.filterMode = '';
    panel.dataset.sig = '';
    document.documentElement.classList.remove('cx-has-screening-group', 'cx-has-route-group');
    return;
  }
  const fMode = group.kind === 'screening_group' ? (state.v23ScreenFilter || 'all') : 'route';
  const sig = group.group_id + '|' + fMode + '|' + group.confirmed_count + '|' + group.count + '|' + (state.writing ? 1 : 0);
  updateV23GroupPanelPlacement(group);
  document.documentElement.classList.toggle('cx-has-route-group', group.kind === 'route_chain');
  document.documentElement.classList.toggle('cx-has-screening-group', group.kind === 'screening_group');

  // Differential fast path: zero DOM teardown when switching rows inside the same group!
  if (!forceRebuild && panel.dataset.sig === sig && !panel.hidden && panel.firstElementChild) {
    updateGroupActiveOnly(panel, group);
    return;
  }
  panel.dataset.groupId = group.group_id;
  panel.dataset.filterMode = fMode;
  panel.dataset.sig = sig;
  if (group.kind === 'route_chain') renderRouteTimelineCard(panel, group);
  else renderScreeningTableCard(panel, group);
}

function renderV23CompoundRefs() {
  const bar = byId('v23CompoundRefs');
  if (!bar) return;
  const meta = state.detail && state.detail.v23_meta ? state.detail.v23_meta : null;
  const refs = meta && Array.isArray(meta.compound_refs) ? meta.compound_refs : [];
  const interesting = refs.filter((r) => r.upgrade_kind || r.inherited_from || r.stereo_conflict || r.si_ref_count > 0 || (r.occurrence_count >= 2 && r.other_reactions && r.other_reactions.length));
  if (!interesting.length) {
    bar.replaceChildren();
    bar.hidden = true;
    return;
  }
  bar.replaceChildren();
  const lbl = document.createElement('span');
  lbl.className = 'cx-cref-label';
  lbl.textContent = '化合物引用';
  bar.appendChild(lbl);
  for (const rf of interesting.slice(0, 6)) {
    const btn = document.createElement('button');
    btn.type = 'button';
    const cls = rf.stereo_conflict ? 'is-conflict' : (rf.upgrade_kind === 'superseded_graph' ? 'is-superseded' : (rf.inherited_from || rf.upgrade_kind ? 'is-inherited' : ''));
    btn.className = 'cx-cref-chip' + (cls ? ' ' + cls : '');
    const saltTxt = rf.salt_form ? '·' + rf.salt_form : '';
    const srcKey = rf.inherited_from || (rf.other_reactions && rf.other_reactions[0]) || '';
    const srcShort = srcKey ? srcKey.split(':').pop() : '';
    const stereoTag = (rf.resolved_centers && rf.resolved_centers !== '0/0')
      ? rf.resolved_centers
      : ((rf.resolved_db && rf.resolved_db !== '0/0') ? ('db ' + rf.resolved_db) : (rf.stereo_scope || ''));
    const sameSelf = !!(rf.inherited_from && rf.inherited_from === state.currentId);
    if (rf.stereo_conflict) {
      btn.textContent = '⚠ 冲突 ' + rf.label + saltTxt;
      btn.title = '同一标签/骨架存在同证据等级矛盾，点击打开化合物库或跳转核对：' + srcKey;
    } else if (rf.upgrade_kind === 'superseded_graph') {
      btn.textContent = '↑ ' + rf.label + saltTxt + ' 已升级' + (sameSelf ? ' · SSoT' : ' ← ' + srcShort) + (stereoTag ? ' (' + stereoTag + ')' : '');
      btn.title = '旧草稿骨架已被高证据权威节点覆盖（来源 ' + rf.inherited_from + '），点击跳转核对';
    } else if (rf.inherited_from) {
      btn.textContent = '✓ ' + rf.label + saltTxt + (sameSelf ? ' · SSoT' : ' ← ' + srcShort) + (stereoTag ? ' (' + stereoTag + ')' : '');
      btn.title = '原立体 ' + rf.original_centers + '，已从 SSoT 节点继承自 ' + rf.inherited_from + '（点击跳转）';
    } else if (rf.si_ref_count > 0) {
      btn.textContent = rf.label + saltTxt + ' · SI×' + rf.si_ref_count + (rf.occurrence_count >= 2 ? ' · 引用' + rf.occurrence_count : '');
      btn.title = '全文出现 ' + rf.occurrence_count + ' 次，SI 关联 ' + rf.si_ref_count + ' 处';
    } else {
      btn.textContent = rf.label + saltTxt + ' (' + rf.occurrence_count + ' 处)';
      btn.title = '本文献引用处：' + (rf.other_reactions || []).join(', ');
    }
    if (srcKey) {
      btn.addEventListener('click', () => {
        if (srcKey !== state.currentId) void selectReaction(srcKey, { push: true });
      });
    }
    bar.appendChild(btn);
  }
  bar.hidden = false;
}

let _clibFilter = 'missing';
let _clibPaper = '';

async function openCompoundLibDialog(filterMode = null) {
  const dlg = byId('compoundLibDialog');
  if (!dlg) return;
  if (filterMode) _clibFilter = filterMode;
  const pSel = byId('clibPaperSelect');
  if (pSel && pSel.options.length <= 1) {
    for (const p of (state.papers || [])) {
      const opt = document.createElement('option');
      opt.value = p.paper_id;
      opt.textContent = (p.short || p.paper_id) + ' (' + p.count + ')';
      pSel.appendChild(opt);
    }
    pSel.onchange = () => { _clibPaper = pSel.value || ''; void loadCompoundLibrary(); };
  }
  const fBar = byId('clibFilterBar');
  if (fBar && !fBar.dataset.bound) {
    fBar.dataset.bound = '1';
    fBar.addEventListener('click', (e) => {
      const btn = e.target.closest('[data-clib-filter]');
      if (!btn) return;
      _clibFilter = btn.dataset.clibFilter;
      void loadCompoundLibrary();
    });
  }
  if (!dlg.open) dlg.showModal();
  await loadCompoundLibrary();
}

async function loadCompoundLibrary() {
  const body = byId('compoundLibBody');
  const statsEl = byId('clibStatsText');
  const fBar = byId('clibFilterBar');
  if (!body) return;
  if (fBar) {
    for (const btn of fBar.querySelectorAll('[data-clib-filter]')) {
      btn.classList.toggle('is-active', btn.dataset.clibFilter === _clibFilter);
    }
  }
  body.textContent = '正在载入化合物图谱…';
  try {
    const qs = new URLSearchParams({ filter: _clibFilter });
    if (_clibPaper) qs.set('paper', _clibPaper);
    const data = await api('/api/v23/compounds?' + qs.toString(), { timeoutMs: 20000 });
    const s = data.stats || {};
    if (statsEl) {
      statsEl.textContent = '总计 ' + (s.total || 0) + ' · 缺手性 ' + (s.missing_stereo || 0) + ' · 冲突 ' + (s.conflicts || 0) + ' · 已升级 ' + (s.superseded || 0) + ' · 已核 ' + (s.verified || 0);
    }
    const items = data.items || [];
    if (!items.length) {
      body.replaceChildren();
      const p = document.createElement('p');
      p.className = 'cx-reset-copy';
      p.textContent = '当前筛选下无化合物节点。';
      body.appendChild(p);
      return;
    }
    const table = document.createElement('table');
    table.className = 'cx-errset-table';
    const thead = document.createElement('thead');
    const hr = document.createElement('tr');
    ['化合物 ID', '引用', '手性 / 双键', '口径 / 等级', '权威 SMILES', '操作'].forEach((h) => {
      const th = document.createElement('th'); th.textContent = h; hr.appendChild(th);
    });
    thead.appendChild(hr); table.appendChild(thead);
    const tbody = document.createElement('tbody');
    items.slice(0, 120).forEach((it) => {
      const tr = document.createElement('tr');
      const addTd = (txt, cls = '') => {
        const td = document.createElement('td');
        if (cls) td.className = cls;
        td.textContent = txt;
        tr.appendChild(td);
        return td;
      };
      const idTd = addTd(it.canonical_cid);
      idTd.title = (it.aliases || []).join(', ');
      addTd(it.occurrence_count + '×' + (it.superseded_count ? ' (↑' + it.superseded_count + ')' : ''));
      addTd(it.centers + ' · db ' + it.db);
      addTd(it.stereo_scope + ' / ' + (it.conflict_flag ? '⚠冲突' : it.evidence_tier));
      const sTd = addTd(it.canonical_smiles, 'cx-clib-mono');
      sTd.title = it.canonical_smiles;
      const actTd = document.createElement('td');
      const editBtn = document.createElement('button');
      editBtn.type = 'button';
      editBtn.className = 'cx-row-confirm-btn';
      editBtn.textContent = '编辑';
      editBtn.addEventListener('click', () => {
        const existingEd = tbody.querySelector('.cx-clib-edit-row');
        if (existingEd) existingEd.remove();
        const edTr = document.createElement('tr');
        edTr.className = 'cx-clib-edit-row';
        const edTd = document.createElement('td');
        edTd.colSpan = 6;
        const wrap = document.createElement('div');
        wrap.className = 'cx-clib-editor';
        const smiIn = document.createElement('input');
        smiIn.type = 'text'; smiIn.className = 'cx-clib-smi-input'; smiIn.value = it.canonical_smiles || '';
        const scSel = document.createElement('select');
        scSel.className = 'cx-select';
        [['relative', '相对构型'], ['absolute', '绝对构型'], ['racemic', '外消旋'], ['meso', '内消旋 meso'], ['epimeric_mixture', '差向异构混合']].forEach(([v, l]) => {
          const opt = document.createElement('option'); opt.value = v; opt.textContent = l;
          if (v === it.stereo_scope) opt.selected = true;
          scSel.appendChild(opt);
        });
        const gLbl = document.createElement('label');
        gLbl.className = 'cx-clib-global-lbl';
        const gChk = document.createElement('input'); gChk.type = 'checkbox';
        gLbl.append(gChk, document.createTextNode('同步至全局库'));
        const saveBtn = document.createElement('button');
        saveBtn.type = 'button'; saveBtn.className = 'cx-gp-batch-btn'; saveBtn.textContent = '保存并全局生效';
        saveBtn.addEventListener('click', async () => {
          if (state.writing || state.loading) return;
          saveBtn.disabled = true;
          let saved = false;
          setReviewWriting(true);
          try {
            const res = await api('/api/v23/compounds/override', {
              method: 'POST', timeoutMs: 20000,
              body: {
                canonical_cid: it.canonical_cid,
                smiles: smiIn.value.trim(),
                stereo_scope: scSel.value,
                promote_global: gChk.checked,
                note: 'Updated via Compound Library modal',
              },
            });
            saved = true;
            invalidateDetailCache();
            await fetchV23Groups();
            if (state.currentId) await refreshCurrentDetail();
            showToast('已更新 ' + it.canonical_cid + '，同步影响 ' + ((res.affected_reactions || []).length) + ' 条反应', 'ok', 3600);
            await loadCompoundLibrary();
          } catch (err) {
            saveBtn.disabled = false;
            if (saved) reviewRefreshFailed('化合物已保存，但刷新失败', err);
            else showToast('保存失败：' + (err.message || err), 'error', 4000);
          } finally {
            setReviewWriting(false);
          }
        });
        wrap.append(smiIn, scSel, gLbl, saveBtn);
        edTd.appendChild(wrap);
        edTr.appendChild(edTd);
        tr.after(edTr);
        smiIn.focus();
      });
      actTd.appendChild(editBtn);
      tr.appendChild(actTd);
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    body.replaceChildren(table);
  } catch (err) {
    body.textContent = '加载化合物库失败：' + (err.message || err);
  }
}

function maybeOfferCompoundSync() {
  // Deprecated: compound graph propagation now executes automatically on the server.
}

function renderAggregatedQueueList(box, meta) {
  const data = state.v23Groups;
  if (!data || !Array.isArray(data.groups)) return false;
  const allowedIds = new Set((state.filtered || []).map((r) => r.reaction_id));
  const isPendingTab = state.statusFilter === 'pending';
  const isConfirmedTab = state.statusFilter === 'confirmed';

  const groups = data.groups.filter((g) => {
    if (isPendingTab) return !g.all_confirmed && (g.member_ids || []).some((id) => allowedIds.has(id));
    if (isConfirmedTab) return g.confirmed_count > 0 && (g.member_ids || []).some((id) => allowedIds.has(id));
    return (g.member_ids || []).some((id) => allowedIds.has(id));
  });

  box.replaceChildren();
  if (meta) {
    const label = isPendingTab ? '待审卡' : (isConfirmedTab ? '已通过卡' : '聚合卡');
    meta.textContent = groups.length + ' 张' + label + ' · ' + state.filtered.length + ' 条记录'
      + (!isPendingTab && !isConfirmedTab && data.saved_cards ? '（已折叠 ' + data.saved_cards + ' 条重复）' : '');
  }
  if (!groups.length) {
    const empty = document.createElement('div');
    empty.className = 'cx-queue-empty';
    empty.textContent = isPendingTab
      ? '待审队列已清空！所有通过条目在「已通过」列表中。'
      : (isConfirmedTab ? '尚无已通过条目。' : '当前筛选下没有反应；试试重置筛选。');
    box.appendChild(empty);
    return true;
  }
  for (const g of groups) {
    const isCurrent = (g.member_ids || []).includes(state.currentId);
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'cx-queue-item cx-queue-group-item'
      + (isCurrent ? ' is-current' : '')
      + (g.kind !== 'single' ? ' is-kind-' + g.kind : '');
    const targetRow = (g.rows || []).find((r) => allowedIds.has(r.reaction_id) && (isConfirmedTab ? r.review_status === 'human_confirmed' : r.review_status !== 'human_confirmed'))
      || (g.rows || []).find((r) => allowedIds.has(r.reaction_id))
      || { reaction_id: g.lead_reaction_id };
    btn.dataset.reactionId = targetRow.reaction_id;
    if (isCurrent) btn.setAttribute('aria-current', 'true');

    const badge = document.createElement('span');
    badge.className = 'cx-queue-rxn';
    badge.textContent = g.kind === 'single' ? g.lead_reaction_id : (groupKindLabel(g.kind) + ' · ' + g.count);
    const paper = document.createElement('span');
    paper.className = 'cx-queue-paper-tag';
    paper.textContent = g.paper_short || shortPaper(g.paper_id);
    const title = document.createElement('span');
    title.className = 'cx-queue-title';
    title.textContent = g.title || g.lead_reaction_id;
    const tail = document.createElement('span');
    tail.className = 'cx-queue-tail';
    const stat = document.createElement('span');
    stat.className = 'cx-queue-state' + (g.all_confirmed ? ' is-confirmed' : (g.error_count ? ' is-fix' : ''));
    if (g.kind === 'single') {
      stat.textContent = g.all_confirmed ? (g.edited_confirmed_count ? '修正后通过' : '已通过') : (g.error_count ? '需修' : '待审');
    } else if (isConfirmedTab) {
      stat.textContent = (g.all_confirmed ? '整组 ' : '部分 ') + g.confirmed_count + '/' + g.count + (g.edited_confirmed_count ? ' · 含修正' : '');
    } else {
      stat.textContent = '待审 ' + g.pending_count + '/' + g.count + (g.error_count ? ' · 异常' + g.error_count : '');
    }
    tail.appendChild(stat);
    if (isConfirmedTab && g.kind === 'single') {
      const undoBtn = document.createElement('span');
      undoBtn.className = 'cx-queue-undo-btn';
      undoBtn.textContent = '撤回待审';
      undoBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        void undoLastV23Verdict(targetRow.reaction_id, null);
      });
      tail.appendChild(undoBtn);
    }
    btn.append(badge, paper, title, tail);
    box.appendChild(btn);
  }
  return true;
}

async function undoLastV23Verdict(reactionId, previousEntry) {
  if (!state.v23Active || !reactionId || state.writing || state.loading) return;
  let saved = false;
  setReviewWriting(true);
  try {
    const result = await api('/api/v23/undo', {
      method: 'POST',
      timeoutMs: 15000,
      body: { reaction_id: reactionId, previous_entry: previousEntry ?? null },
    });
    saved = true;
    invalidateDetailCache();
    await refreshReviewQueue();
    if (state.currentId === reactionId || (result.rolled_back_ids || []).includes(state.currentId)) {
      await loadReaction(state.currentId, { force: true, push: false });
    } else if (!state.filtered.length && state.statusFilter === 'confirmed') {
      state.statusFilter = 'pending';
      recomputeFiltered();
      renderFilters();
      if (state.filtered.length) await loadReaction(state.filtered[0].reaction_id, { force: true, push: false });
    } else {
      renderV23GroupCard({ forceRebuild: true });
    }
    showToast('已撤回 ' + reactionId + ' 至「待审」', 'ok', 2400);
  } catch (err) {
    if (saved) reviewRefreshFailed('已撤回，但刷新失败', err);
    else showToast('撤销失败：' + (err.message || err), 'error', 4000);
  } finally {
    setReviewWriting(false);
  }
}

function updateMissingAddBar() {
  const bar = byId('missingAddBar');
  if (!bar) return;
  const meta = state.detail && state.detail.v23_meta ? state.detail.v23_meta : null;
  if ((!meta && !(REVIEW_MODE && !EMBED_PANEL)) || !state.form) {
    bar.hidden = true;
    bar.replaceChildren();
    for (const sel of ['.cx-metric-selectivity', '[data-field="ee"]', '[data-field="dr"]', '[data-field="ez"]', '[data-field="temperature_c"]', '[data-field="time_h"]', '[data-field="scale_mmol"]']) {
      const el = qs(sel);
      if (el) el.hidden = false;
    }
    return;
  }
  const f = state.form;
  const rev = state.revealedFields || new Set();
  const hasVal = (k) => String(f[k] ?? '').trim() !== '';
  const isShown = (k) => hasVal(k) || rev.has(k);

  const selKeys = [['ee', 'ee'], ['dr', 'dr'], ['ez', 'E:Z']];
  let anySelShown = false;
  const missing = [];
  for (const [key, label] of selKeys) {
    const shown = isShown(key);
    const slot = qs('.cx-sel-field[data-field="' + key + '"]');
    if (slot) slot.hidden = !shown;
    if (shown) anySelShown = true;
    else missing.push([key, label]);
  }
  const selCard = qs('.cx-metric-selectivity');
  if (selCard) selCard.hidden = !anySelShown;

  const scalarKeys = [['temperature_c', '温度'], ['time_h', '时间'], ['scale_mmol', '规模']];
  for (const [key, label] of scalarKeys) {
    const shown = isShown(key);
    const card = qs('.cx-metric-scalar[data-field="' + key + '"]');
    if (card) card.hidden = !shown;
    if (!shown) missing.push([key, label]);
  }

  if (!missing.length) {
    bar.hidden = true;
    bar.replaceChildren();
    return;
  }
  bar.replaceChildren();
  const lbl = document.createElement('span');
  lbl.className = 'cx-missing-label';
  lbl.textContent = '补录缺失：';
  bar.appendChild(lbl);
  for (const [key, label] of missing) {
    const chip = document.createElement('button');
    chip.type = 'button';
    chip.className = 'cx-missing-chip';
    chip.dataset.revealField = key;
    chip.textContent = '+ ' + label;
    chip.addEventListener('click', () => {
      if (!state.revealedFields) state.revealedFields = new Set();
      state.revealedFields.add(key);
      updateMissingAddBar();
      const input = byId(FIELD_INPUT_ID[key]);
      if (input) {
        try { input.focus(); if (input.select) input.select(); } catch { /* ignore */ }
      }
    });
    bar.appendChild(chip);
  }
  bar.hidden = false;
}
