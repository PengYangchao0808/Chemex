// Smart-card aggregation views (multi-step route timeline & condition-screening table)
// and Queue modal aggregated/flat toggle for isolated v2.3 review mode.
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
  if (row.has_error || row.light === 'RED' || row.outcome === 'no_reaction' || row.outcome === 'trace' || row.outcome === 'decomposition') return true;
  const m = /(\d+(?:\.\d+)?)\s*%/.exec(String(row.yield_raw || ''));
  return m ? Number(m[1]) < 40 : (String(row.yield_raw || '').trim() === '—' || String(row.yield_raw || '').trim() === 'NR');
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
  if (!state.v23Active || state.writing) return;
  const targets = Array.isArray(ids) ? ids.filter(Boolean) : [];
  if (!targets.length) { showToast('没有可确认的条目', 'info', 2200); return; }
  state.writing = true;
  updateActionButtons();
  try {
    const res = await api('/api/v23/batch-confirm', {
      method: 'POST',
      timeoutMs: 30000,
      body: { reaction_ids: targets, reviewer: 'local-human', skip_errors: true },
    });
    state.writing = false;
    updateActionButtons();
    const skipped = (res.skipped_ids || []).length;
    const msg = '已批量确认 ' + (res.count || 0) + ' 条' + (skipped ? '（跳过 ' + skipped + ' 条需修/异常项）' : '');
    showToast(msg, 'ok', 3400);
    const wb = await api(workbenchListPath(), { timeoutMs: 20000 });
    assignWorkbench(wb);
    recomputeFiltered();
    await fetchV23Groups();
    renderFilters();
    await refreshCurrentDetail();
    renderV23GroupCard();
  } catch (err) {
    state.writing = false;
    updateActionButtons();
    showToast('批量确认失败：' + (err.message || err), 'error', 4500);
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
  btn.textContent = group.all_confirmed ? '整条已核对 ✓' : '整条路线已核对';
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
    all: allRows.length,
    anomaly: allRows.filter(isRowAnomalyOrLowYield).length,
    pending: allRows.filter((r) => r.review_status !== 'human_confirmed').length,
  };
  [['all', '全部'], ['anomaly', '异常·低产率'], ['pending', '未审']].forEach(([key, label]) => {
    const fb = document.createElement('button');
    fb.type = 'button';
    fb.className = 'cx-screen-filter' + (fMode === key ? ' is-active' : '');
    fb.textContent = label + ' ' + counts[key];
    fb.addEventListener('click', () => {
      state.v23ScreenFilter = key;
      renderV23GroupCard();
    });
    filterBar.appendChild(fb);
  });

  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'cx-gp-batch-btn';
  btn.disabled = group.all_confirmed || state.writing;
  btn.textContent = group.all_confirmed ? '整组已确认 ✓' : '整组确认';
  btn.title = '一键确认本组无错误的全部条件条目（跳过异常/需修）';
  btn.addEventListener('click', () => { void batchConfirmGroup(group, group.member_ids); });
  tools.append(filterBar, btn);
  head.append(left, tools);

  const wrap = document.createElement('div');
  wrap.className = 'cx-screen-table-wrap';
  const table = document.createElement('table');
  table.className = 'cx-screen-table';
  const thead = document.createElement('thead');
  const hrow = document.createElement('tr');
  ['#', 'Entry', '试剂 / 催化', '溶剂', '温度', '时间', '产率', '确认'].forEach((h) => {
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
    return true;
  });
  if (!filteredRows.length) {
    const tr = document.createElement('tr');
    const td = document.createElement('td');
    td.colSpan = 8;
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
      const entryTd = addTd(String(row.unit_id || row.label || '—'), 'is-entry');
      entryTd.title = row.reaction_id;
      const rTd = addTd(row.reagents_short || '—', 'is-reagent');
      rTd.title = row.conditions_raw || '';
      addTd(row.solvent || '—');
      addTd(formatGroupScalar(row.temperature_c, ' °C'), 'is-num');
      addTd(formatGroupScalar(row.time_h, ' h'), 'is-num');
      addTd(String(row.yield_raw || '—'), 'is-yield');

      const actTd = document.createElement('td');
      actTd.className = 'is-action';
      const ck = document.createElement('button');
      ck.type = 'button';
      ck.className = 'cx-row-confirm-btn' + (row.review_status === 'human_confirmed' ? ' is-done' : '');
      ck.textContent = row.review_status === 'human_confirmed' ? '✓' : '核对';
      ck.title = row.review_status === 'human_confirmed' ? '已确认（点击仍可查看）' : '快速确认这一行';
      ck.addEventListener('click', (e) => {
        e.stopPropagation();
        if (row.review_status !== 'human_confirmed') {
          void batchConfirmGroup(group, [row.reaction_id]);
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
  panel.className = 'cx-group-card is-screening';
  panel.hidden = false;
}

function renderV23GroupCard() {
  const panel = byId('v23GroupPanel');
  if (!panel) return;
  const group = activeV23Group();
  if (!group || group.kind === 'single') {
    panel.hidden = true;
    panel.replaceChildren();
    document.documentElement.classList.remove('cx-has-screening-group', 'cx-has-route-group');
    return;
  }
  updateV23GroupPanelPlacement(group);
  document.documentElement.classList.toggle('cx-has-route-group', group.kind === 'route_chain');
  document.documentElement.classList.toggle('cx-has-screening-group', group.kind === 'screening_group');
  if (group.kind === 'route_chain') renderRouteTimelineCard(panel, group);
  else renderScreeningTableCard(panel, group);
}

function renderAggregatedQueueList(box, meta) {
  const data = state.v23Groups;
  if (!data || !Array.isArray(data.groups)) return false;
  const allowedIds = new Set((state.filtered || []).map((r) => r.reaction_id));
  const groups = data.groups.filter((g) => (g.member_ids || []).some((id) => allowedIds.has(id)));
  box.replaceChildren();
  if (meta) {
    meta.textContent = groups.length + ' 张聚合卡 · ' + state.filtered.length + ' 条记录'
      + (data.saved_cards ? '（已折叠 ' + data.saved_cards + ' 条重复）' : '');
  }
  if (!groups.length) {
    const empty = document.createElement('div');
    empty.className = 'cx-queue-empty';
    empty.textContent = '当前筛选下没有反应；试试重置筛选。';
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
    const targetRow = (g.rows || []).find((r) => allowedIds.has(r.reaction_id) && r.review_status !== 'human_confirmed')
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
    stat.textContent = g.kind === 'single'
      ? (g.all_confirmed ? '已确认' : (g.error_count ? '需修' : '待审'))
      : (g.confirmed_count + '/' + g.count + (g.error_count ? ' · 异常' + g.error_count : ''));
    tail.appendChild(stat);
    btn.append(badge, paper, title, tail);
    box.appendChild(btn);
  }
  return true;
}

async function undoLastV23Verdict(reactionId, previousEntry) {
  if (!state.v23Active || !reactionId) return;
  try {
    await api('/api/v23/undo', {
      method: 'POST',
      timeoutMs: 15000,
      body: { reaction_id: reactionId, previous_entry: previousEntry ?? null },
    });
    const wb = await api(workbenchListPath(), { timeoutMs: 20000 });
    assignWorkbench(wb);
    recomputeFiltered();
    await fetchV23Groups();
    renderFilters();
    await selectReaction(reactionId, { force: true, push: false });
    showToast('已撤销 ' + reactionId + ' 的确认', 'ok', 2400);
  } catch (err) {
    showToast('撤销失败：' + (err.message || err), 'error', 4000);
  }
}

function updateMissingAddBar() {
  const bar = byId('missingAddBar');
  if (!bar) return;
  const meta = state.detail && state.detail.v23_meta ? state.detail.v23_meta : null;
  if (!meta || !state.form) {
    bar.hidden = true;
    bar.replaceChildren();
    // Ensure all cards remain visible outside v2.3 mode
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
