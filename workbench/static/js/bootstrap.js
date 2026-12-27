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
  diag.open = false;
  diag.appendChild(reviewText('summary','', (review.m4_frozen?'M4 冻结 · ':'') + review.light+' · '+review.hrms_status));
  const pre = reviewText('pre','',JSON.stringify({step_verify:review.step_verify,stereo_audit:review.stereo_audit,conditions:payload.conditions,yield:payload.yield_raw,notes:payload.notes},null,2));
  pre.style.cssText='white-space:pre-wrap;overflow-wrap:anywhere;max-height:240px;overflow:auto';
  diag.appendChild(pre);box.appendChild(diag);
  // 1. provenance / token ledger
  const cand = review.candidate_status || state.currentList?.candidate_status || 'candidate';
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
      ['质量匹配', hrms.mass_match == null ? '—' : (hrms.mass_match ? '是' : '否')],
      ['分子式匹配', hrms.formula_match == null ? '—' : (hrms.formula_match ? '是' : '否')],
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
  } else lc.appendChild(reviewText('p', 'cx-ev-empty', '尚无人工审核记录。裁决保存在该论文的独立审核表。'));
  box.appendChild(lc);

  const cnt = byId('reviewEvidenceCount'); if (cnt) cnt.textContent = String((detail.evidence || []).length);
}

// Layout never selects the data store. Only the review route does that.
function setReviewLayout(dual) {
  state.dualPane = dual;
  const root = document.documentElement;
  root.classList.toggle('cx-figure3', dual);
  root.classList.toggle('cx-v23-bento', dual);
  // Move the same filters with the queue, preserving the selection on layout changes.
  const before = dual ? qs('#queueDialog .cx-queue-subhead') : byId('reviewQueueStats');
  before.before(byId('p6Light').parentElement);
  const toggle = byId('layoutToggle');
  toggle.hidden = false;
  toggle.textContent = dual ? '三栏审核' : '双栏审核';
  toggle.title = dual ? '显示文献队列、反应与证据三栏' : '将原文与反应并排显示';
  byId('p6Blind').hidden = false;
  byId('p6Blind').title = 'P6-C 人工盲检 · 25 + 12';
  updateReviewSections();
  if (state.form) updateMissingAddBar();
}

function updateReviewSections() {
  const active = !!(state.detail && state.review);
  const expanded = !state.dualPane || state.showComparison;
  byId('p6ReviewTools').hidden = !active || !state.dualPane;
  byId('reviewScheme').hidden = byId('reviewCompare').hidden = !active || !expanded;
  const btn = byId('compareToggle');
  btn.setAttribute('aria-expanded', String(expanded));
  btn.textContent = expanded ? '收起核验' : '原图与核验';
  if (!active) return;
  const review = state.review;
  byId('p6Gate').textContent = review.m4_frozen ? 'M4 冻结 · 仅预览' : '人工复核';
  const summary = byId('p6CheckSummary');
  summary.textContent = [review.light, review.hrms_status].filter(Boolean).join(' · ');
  summary.title = summary.textContent;
}

function renderReviewPanels() {
  if (!REVIEW_MODE) return;
  const hasReview = !!(state.detail && state.review);
  updateReviewSections();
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
  if (ck) ck.textContent = '我已对照原文与审计证据，核对反应结构、底物、产率、条件与选择性，确认这是人工审核决定。';
}

function bindReviewEvents() {
  const on = (id, ev, fn) => { const n = byId(id); if (n) n.addEventListener(ev, fn); };
  on('layoutToggle', 'click', () => {
    setReviewLayout(!state.dualPane);
    syncUrl({ replace: true });
  });
  on('compareToggle', 'click', () => {
    state.showComparison = !state.showComparison;
    updateReviewSections();
  });
  for (const id of ['p6Light', 'p6Tier']) on(id, 'change', async () => {
    recomputeFiltered();
    renderFilters();
    renderReviewQueue();
    if (!state.filtered.length) {
      showEmptyState({ title: '没有符合筛选条件的反应', detail: '请调整灯色或结构来源。' });
    } else if (state.filtered.some(r => r.reaction_id === state.currentId)) {
      renderHeader();
    } else {
      await selectReaction(state.filtered[0].reaction_id, { push: true });
    }
  });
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

async function switchV23Subset(subset) {
  state.v23Subset = subset || 'all';
  for (const b of $$('#v23SubsetRow [data-v23-subset]')) {
    b.classList.toggle('is-active', b.dataset.v23Subset === state.v23Subset);
  }
  try {
    const wb = await api(workbenchListPath(), { timeoutMs: 20000 });
    state.paperFilter = ''; state.statusFilter = state.v23Active ? 'pending' : 'all';
    assignWorkbench(wb);
    if (state.v23Active && typeof fetchV23Groups === 'function') await fetchV23Groups();
    recomputeFiltered(); renderFilters(); renderQueueList();
    if (state.filtered.length) await selectReaction(state.filtered[0].reaction_id, { force: true, push: true });
    else showEmptyState({ title: '当前切片为空', detail: '该切片下暂无记录，请切换切片。', allowClear: true });
  } catch (err) {
    showToast('切换切片失败：' + (err.message || err), 'error', 4000);
  }
}

async function openErrorSetDialog() {
  const dlg = byId('errorSetDialog'); const body = byId('errorSetBody');
  if (!dlg || !body) return;
  body.textContent = '正在汇总人工修正与错误集合…';
  if (!dlg.open) dlg.showModal();
  try {
    const data = await api('/api/v23/error-set', { timeoutMs: 15000 });
    state.lastErrorSet = data;
    body.replaceChildren();
    const s = data.summary || {};
    const kpis = document.createElement('div'); kpis.className = 'cx-errset-kpis';
    const kpi = (k, v) => {
      const box = document.createElement('div'); box.className = 'cx-errset-kpi';
      const kk = document.createElement('span'); kk.textContent = k;
      const vv = document.createElement('strong'); vv.textContent = String(v);
      box.append(kk, vv); kpis.appendChild(box);
    };
    kpi('已审 / 总数', (s.reviewed || 0) + ' / ' + (s.total_records || 0));
    kpi('无修改直接确认', s.confirmed_clean || 0);
    kpi('人工修正后确认', s.edited_and_confirmed || 0);
    kpi('需修 / 排除', (s.needs_fix || 0) + ' / ' + (s.rejected || 0));
    body.appendChild(kpis);
    const tbl = (title, obj) => {
      const keys = Object.keys(obj || {});
      if (!keys.length) return;
      const h = document.createElement('h3'); h.className = 'cx-errset-h3'; h.textContent = title;
      body.appendChild(h);
      const t = document.createElement('table'); t.className = 'cx-errset-table';
      const head = document.createElement('tr');
      ['项目', '次数 / 详情'].forEach((x) => { const th = document.createElement('th'); th.textContent = x; head.appendChild(th); });
      t.appendChild(head);
      keys.forEach((k) => {
        const tr = document.createElement('tr');
        const td1 = document.createElement('td'); td1.textContent = k;
        const td2 = document.createElement('td'); td2.textContent = typeof obj[k] === 'object' ? JSON.stringify(obj[k]) : String(obj[k]);
        tr.append(td1, td2); t.appendChild(tr);
      });
      body.appendChild(t);
    };
    tbl('高频修正字段 (field_error_counts)', data.field_error_counts);
    tbl('错误标签分布 (error_tag_counts)', data.error_tag_counts);
    tbl('按论文统计 (by_paper)', data.by_paper);
    tbl('按分层统计 (by_tier)', data.by_tier);
    tbl('分子式差异归因 (by_formula_attr)', data.by_formula_attr);
    tbl('未命中规则归因 (by_unlisted_rule)', data.by_unlisted_rule);
    if (!(data.items || []).length) {
      const p = document.createElement('p'); p.className = 'cx-reset-copy';
      p.textContent = '暂无人工修正或标记错误。当你直接修改 SMILES / 产率 / 条件并保存，或点击「标记需修 / 排除」后，系统会自动计算机器与人工的字段差异并汇总到这里。';
      body.appendChild(p);
    } else {
      const h = document.createElement('h3'); h.className = 'cx-errset-h3'; h.textContent = '错误条目明细 (' + data.items.length + ')';
      body.appendChild(h);
      const list = document.createElement('div'); list.className = 'cx-errset-items';
      data.items.slice(0, 60).forEach((it) => {
        const row = document.createElement('div'); row.className = 'cx-errset-item';
        const top = document.createElement('strong'); top.textContent = it.record_key + ' · ' + (it.label || '') + ' [' + it.decision + ']';
        const sub = document.createElement('div'); sub.textContent = '字段: ' + ((it.edited_fields || []).join(', ') || '—') + ' | 标签: ' + ((it.error_tags || []).join(', ') || '—') + (it.note ? ' | 备注: ' + it.note : '');
        row.append(top, sub); list.appendChild(row);
      });
      body.appendChild(list);
    }
  } catch (err) {
    body.textContent = '加载错误集合失败：' + (err.message || err);
  }
}

// ------------------------------------------------------- boot
async function boot() {
  if (REVIEW_MODE) document.documentElement.classList.add('cx-review-mode');
  const source = REVIEW_MODE ? 'P6-C' : V23_MODE ? 'v2.3 独立库' : '旧版';
  const version = byId('workspaceVersion');
  version.textContent = source + ' · UI ' + document.documentElement.dataset.uiVersion;
  document.title = 'ChemEx · ' + version.textContent + ' · 反应审核工作台';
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
    if (state.v23Active && typeof fetchV23Groups === 'function') await fetchV23Groups();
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
