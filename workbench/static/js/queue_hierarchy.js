// Hierarchical review queue: Project / Reaction Dashboard -> Paper -> Reaction.
// Active only in P6-C unified review mode (outside v2.3 & embed panel).

const QH_NAV_KEY = 'chemex.queue.nav.v2';
const QH_BUCKET_LABELS = { KEEP: '主队列', A: '归档 A', B: '归档 B', C: '归档 C', D: '归档 D' };
const QH_DIPOLE_LABELS = {
  nitrone: '硝酮 [3+2]',
  nitrile_oxide: '氧化腈 [3+2]',
  azomethine_ylide: '甲亚胺叶立德',
  carbonyl_ylide: '羰基叶立德',
  azide: '叠氮环加成',
  nitrile_imine: '腈亚胺',
  diazo: '重氮',
  other: '其他 / 混合',
};
const QH_SLICE_LABELS = {
  rejected: '有误待查',
  hrms: 'HRMS 冲突',
  missing: '缺结构',
  no_si: '无 SI',
  cards: '阅读卡',
  total_synth: '全合成',
  pending: '待审',
  verified: '已确认',
};
const QH_LIGHT_LABELS = { GREEN: '绿灯', YELLOW: '黄灯', RED: '红灯' };
const QH_STATE_LABELS = { candidate: '待审', needs_review: '待审', verified: '已通过', rejected: '有误' };

const qh = {
  bound: false,
  level: 'projects',
  projectId: '',
  projectName: '',
  dipole: '',
  bucket: '',
  slice: '',
  paperId: '',
  paperInfo: null,
  q: '',
  paperSort: 'pending_first',
  rxnStatus: 'all',
  rxnLight: '',
  rxnSort: 'paper',
  groupTables: true,
  expandedGroups: new Set(),
  autoExpandedPaper: '',
  projectsData: null,
  papersData: null,
  papersOrder: [],
  reactionsCache: new Map(),
  reqSeq: 0,
  searchTimer: null,
};

function qhEnabled() {
  return REVIEW_MODE && !V23_MODE && !EMBED_PANEL;
}

function qhFmt(n) {
  return Number(n || 0).toLocaleString('en-US');
}

function qhSaveNav() {
  try {
    localStorage.setItem(QH_NAV_KEY, JSON.stringify({
      projectId: qh.projectId,
      projectName: qh.projectName,
      dipole: qh.dipole,
      bucket: qh.bucket,
      slice: qh.slice,
      paperSort: qh.paperSort,
      groupTables: qh.groupTables,
    }));
  } catch { /* ignore */ }
}

function qhLoadNav() {
  try {
    const raw = JSON.parse(localStorage.getItem(QH_NAV_KEY) || 'null');
    if (!raw || typeof raw !== 'object') return;
    if (typeof raw.projectId === 'string') qh.projectId = raw.projectId;
    if (typeof raw.projectName === 'string') qh.projectName = raw.projectName;
    if (typeof raw.dipole === 'string') qh.dipole = raw.dipole;
    if (typeof raw.bucket === 'string') qh.bucket = raw.bucket;
    if (typeof raw.slice === 'string') qh.slice = raw.slice;
    if (typeof raw.paperSort === 'string') qh.paperSort = raw.paperSort;
    if (typeof raw.groupTables === 'boolean') qh.groupTables = raw.groupTables;
  } catch { /* ignore */ }
}

function qhInvalidatePaper(paperId) {
  if (!paperId) {
    qh.reactionsCache.clear();
  } else {
    for (const k of Array.from(qh.reactionsCache.keys())) {
      if (k.startsWith(paperId + '|')) qh.reactionsCache.delete(k);
    }
  }
  qh.projectsData = null;
  qh.papersData = null;
}

function qhEl(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function qhProgressBar(done, total, cls = '') {
  const wrap = qhEl('div', 'cx-qh-progress' + (cls ? ' ' + cls : ''));
  const pct = total > 0 ? Math.min(100, Math.round((done / total) * 1000) / 10) : 0;
  const fill = qhEl('div', 'cx-qh-progress-fill' + (pct >= 100 ? ' is-done' : ''));
  fill.style.width = pct + '%';
  wrap.appendChild(fill);
  return wrap;
}

function qhBucketTag(code) {
  const label = QH_BUCKET_LABELS[code] || '';
  if (!label) return null;
  return qhEl('span', 'cx-qh-tag is-bk-' + String(code || 'KEEP').toLowerCase(), label);
}

function qhSetLevelView() {
  const dlg = byId('queueDialog');
  if (dlg) dlg.dataset.qhLevel = qh.level;
  const p = byId('qhLevelProjects');
  const pa = byId('qhLevelPapers');
  const rx = byId('qhLevelReactions');
  if (p) p.hidden = qh.level !== 'projects';
  if (pa) pa.hidden = qh.level !== 'papers';
  if (rx) rx.hidden = qh.level !== 'reactions';
  qhRenderBreadcrumbs();
}

function qhRenderBreadcrumbs() {
  const nav = byId('qhBreadcrumbs');
  if (!nav) return;
  nav.replaceChildren();

  if (qh.level !== 'projects') {
    const back = qhEl('button', 'cx-qh-back', '←');
    back.type = 'button';
    back.title = '返回上一级';
    back.setAttribute('aria-label', '返回上一级');
    back.addEventListener('click', () => {
      if (qh.level === 'reactions') void qhGoPapers();
      else void qhGoProjects();
    });
    nav.appendChild(back);
  }

  const rootLabel = qh.projectName || '反应看板';
  const rootBtn = qhEl('button', 'cx-qh-crumb' + (qh.level === 'projects' ? ' is-current' : ''), rootLabel);
  rootBtn.type = 'button';
  rootBtn.addEventListener('click', () => { void qhGoProjects(); });
  nav.appendChild(rootBtn);

  const projects = (qh.projectsData && Array.isArray(qh.projectsData.projects)) ? qh.projectsData.projects : [];
  if (qh.level === 'projects' && projects.length > 1) {
    const sw = qhEl('select', 'cx-qh-proj-switch');
    sw.setAttribute('aria-label', '切换项目');
    for (const pr of projects) {
      const opt = qhEl('option', '', pr.name);
      opt.value = pr.id;
      if (pr.id === qh.projectId) opt.selected = true;
      sw.appendChild(opt);
    }
    sw.addEventListener('change', () => {
      const chosen = projects.find((x) => x.id === sw.value);
      if (!chosen) return;
      qh.projectId = chosen.id;
      qh.projectName = chosen.name;
      qh.projectsData = null;
      qhSaveNav();
      void qhGoProjects();
    });
    nav.appendChild(sw);
  }

  if (qh.level === 'papers' || qh.level === 'reactions') {
    nav.appendChild(qhEl('span', 'cx-qh-crumb-sep', '›'));
    const pLabel = QH_DIPOLE_LABELS[qh.dipole]
      || QH_SLICE_LABELS[qh.slice]
      || QH_BUCKET_LABELS[qh.bucket]
      || '全部文献';
    const pBtn = qhEl('button', 'cx-qh-crumb' + (qh.level === 'papers' ? ' is-current' : ''), pLabel);
    pBtn.type = 'button';
    pBtn.addEventListener('click', () => { void qhGoPapers(); });
    nav.appendChild(pBtn);
  }

  if (qh.level === 'reactions' && qh.paperId) {
    nav.appendChild(qhEl('span', 'cx-qh-crumb-sep', '›'));
    nav.appendChild(qhEl('span', 'cx-qh-crumb is-current is-mono', qh.paperId));
  }
}

async function qhEnsureProjects(force = false) {
  if (!force && qh.projectsData) return qh.projectsData;
  const qs = qh.projectId ? ('?project=' + encodeURIComponent(qh.projectId)) : '';
  const data = await api('/api/review/projects' + qs, { timeoutMs: 20000 });
  qh.projectsData = data;
  if (data && Array.isArray(data.projects) && data.projects.length) {
    const match = data.projects.find((x) => x.id === (data.selected_project || qh.projectId)) || data.projects[0];
    if (match) {
      qh.projectId = match.id;
      qh.projectName = match.name;
    }
  }
  return data;
}

async function qhGoProjects() {
  qh.level = 'projects';
  qhSetLevelView();
  const box = byId('qhLevelProjects');
  if (!box) return;
  const seq = ++qh.reqSeq;
  if (!qh.projectsData) box.replaceChildren(qhEl('div', 'cx-qh-loading', '载入看板…'));
  try {
    const data = await qhEnsureProjects(false);
    if (seq !== qh.reqSeq) return;
    qhRenderBreadcrumbs();
    qhRenderProjects(data);
  } catch (err) {
    if (seq !== qh.reqSeq) return;
    box.replaceChildren(qhEl('div', 'cx-qh-empty', '载入失败：' + (err.message || err)));
  }
}

function qhOpenPapersWith(patch = {}) {
  qh.dipole = patch.dipole || '';
  qh.bucket = patch.bucket || '';
  qh.slice = patch.slice || '';
  qh.q = '';
  qhSaveNav();
  void qhGoPapers();
}

function qhRenderProjects(data) {
  const box = byId('qhLevelProjects');
  if (!box) return;
  box.replaceChildren();

  const totals = (data && data.totals) || {};
  const slices = (data && data.slices) || {};
  const families = Array.isArray(data && data.families) ? data.families : [];
  const funnel = Array.isArray(data && data.funnel) ? data.funnel : [];
  const totalRxns = Number(totals.reactions || 0);
  const doneRxns = Number(totals.verified || 0) + Number(totals.rejected || 0);
  const donePct = totalRxns > 0 ? Math.round((doneRxns / totalRxns) * 1000) / 10 : 0;

  // 1. Five-column clickable KPI strip (LitScout-style)
  const kpiGrid = qhEl('div', 'cx-qh-kpis');
  const kpiDefs = [
    { val: qhFmt(totals.papers), label: '文献', sub: '', cls: '', onClick: () => qhOpenPapersWith() },
    { val: qhFmt(totalRxns), label: '总反应', sub: '', cls: '', onClick: () => qhOpenPapersWith() },
    { val: qhFmt(totals.verified), label: '已确认', sub: donePct + '%', cls: 'is-ok', onClick: () => qhOpenPapersWith({ slice: 'verified' }) },
    { val: qhFmt(totals.pending), label: '待审', sub: '', cls: 'is-accent', onClick: () => qhOpenPapersWith({ slice: 'pending' }) },
    { val: qhFmt(totals.hrms_conflict), label: 'HRMS 冲突', sub: (slices.hrms_papers || 0) + ' 篇', cls: totals.hrms_conflict ? 'is-amber' : '', onClick: () => qhOpenPapersWith({ slice: 'hrms' }) },
  ];
  for (const k of kpiDefs) {
    const btn = qhEl('button', 'cx-qh-kpi ' + k.cls);
    btn.type = 'button';
    const top = qhEl('div', 'cx-qh-kpi-top');
    top.appendChild(qhEl('strong', 'cx-qh-kpi-val', k.val));
    if (k.sub) top.appendChild(qhEl('span', 'cx-qh-kpi-sub', k.sub));
    btn.append(top, qhEl('span', 'cx-qh-kpi-label', k.label));
    btn.addEventListener('click', k.onClick);
    kpiGrid.appendChild(btn);
  }
  box.appendChild(kpiGrid);

  // 2. Core reaction family cards (semantic color strip)
  const famSec = qhEl('div', 'cx-qh-section');
  famSec.appendChild(qhEl('h3', 'cx-qh-sec-title', '核心反应分类'));
  const famGrid = qhEl('div', 'cx-qh-fam-grid');
  for (const f of families) {
    const done = Number(f.verified || 0) + Number(f.rejected || 0);
    const total = Number(f.reaction_count || 0);
    const card = qhEl('button', 'cx-qh-fam-card is-tone-' + (f.tone || 'other'));
    card.type = 'button';

    const head = qhEl('div', 'cx-qh-fam-head');
    const nameWrap = qhEl('span', 'cx-qh-fam-namewrap');
    nameWrap.appendChild(qhEl('span', 'cx-qh-fam-dot'));
    nameWrap.appendChild(qhEl('strong', 'cx-qh-fam-name', f.label || f.short));
    nameWrap.appendChild(qhEl('span', 'cx-qh-fam-pcnt', f.paper_count + ' 篇'));
    head.append(nameWrap, qhEl('span', 'cx-qh-fam-pct', (f.progress_pct ?? 0) + '%'));
    card.appendChild(head);

    card.appendChild(qhProgressBar(done, total, 'is-tone-' + (f.tone || 'other')));

    const foot = qhEl('div', 'cx-qh-fam-foot');
    foot.appendChild(qhEl('span', 'cx-qh-stat is-strong', qhFmt(done) + ' / ' + qhFmt(total)));
    foot.appendChild(qhEl('span', 'cx-qh-stat', '待审 ' + qhFmt(f.pending)));
    if (f.hrms_conflict > 0) foot.appendChild(qhEl('span', 'cx-qh-stat is-amber', '冲突 ' + f.hrms_conflict));
    if (f.fallback_count > 0) foot.appendChild(qhEl('span', 'cx-qh-tag is-muted', '补归 ' + f.fallback_count));
    card.appendChild(foot);

    card.addEventListener('click', () => qhOpenPapersWith({ dipole: f.code }));
    famGrid.appendChild(card);
  }
  famSec.appendChild(famGrid);
  box.appendChild(famSec);

  // 3. LitScout -> ChemEx pool funnel (read-only)
  if (funnel.length) {
    const fSec = qhEl('div', 'cx-qh-section');
    const fHead = qhEl('div', 'cx-qh-sec-head');
    fHead.appendChild(qhEl('h3', 'cx-qh-sec-title', 'LitScout 候选池 → ChemEx 入审'));
    fSec.appendChild(fHead);

    const fBox = qhEl('div', 'cx-qh-funnel');
    const maxPool = Math.max(1, ...funnel.map((x) => Number(x.pool_count || x.extracted_papers || 0)));
    for (const row of funnel) {
      const clickable = Number(row.extracted_papers || 0) > 0;
      const el = qhEl(clickable ? 'button' : 'div', 'cx-qh-frow is-tone-' + (row.tone || 'other') + (clickable ? ' is-clickable' : ' is-empty'));
      if (clickable) {
        el.type = 'button';
        el.addEventListener('click', () => qhOpenPapersWith({ dipole: row.code }));
      }
      if (row.lg_direct_count > 0) {
        el.title = 'lit_graph DIRECT: ' + row.lg_direct_count + ' 篇';
      }
      const lbl = qhEl('span', 'cx-qh-flabel');
      lbl.appendChild(qhEl('span', 'cx-qh-fam-dot'));
      lbl.appendChild(qhEl('span', '', row.label));

      const track = qhEl('span', 'cx-qh-ftrack');
      const poolW = Math.max(3, Math.round((Number(row.pool_count || 0) / maxPool) * 100));
      const poolFill = qhEl('span', 'cx-qh-fpool');
      poolFill.style.width = poolW + '%';
      track.appendChild(poolFill);
      if (row.extracted_papers > 0 && row.pool_count > 0) {
        const extW = Math.max(2, Math.min(poolW, Math.round((Number(row.extracted_papers) / maxPool) * 1000) / 10));
        const extFill = qhEl('span', 'cx-qh-fext');
        extFill.style.width = extW + '%';
        track.appendChild(extFill);
      }

      const valText = row.extracted_papers > 0
        ? (row.extracted_papers + ' / ' + qhFmt(row.pool_count) + ' · ' + row.pool_pct + '%')
        : ('0 / ' + qhFmt(row.pool_count) + ' · 待抽');
      el.append(lbl, track, qhEl('span', 'cx-qh-fval', valText));
      fBox.appendChild(el);
    }
    fSec.appendChild(fBox);
    box.appendChild(fSec);
  }

  // 4. Structured 2-row slices
  const sBox = qhEl('div', 'cx-qh-slice-grid');
  const buildRow = (title, defs) => {
    const r = qhEl('div', 'cx-qh-slice-line');
    r.appendChild(qhEl('span', 'cx-qh-slice-key', title));
    const chips = qhEl('div', 'cx-qh-slices');
    for (const s of defs) {
      const btn = qhEl('button', 'cx-qh-slice-btn ' + (s.cls || ''));
      btn.type = 'button';
      btn.appendChild(qhEl('span', '', s.label));
      btn.appendChild(qhEl('b', 'cx-qh-slice-cnt', s.count));
      btn.addEventListener('click', s.onClick);
      chips.appendChild(btn);
    }
    r.appendChild(chips);
    return r;
  };
  sBox.appendChild(buildRow('质量分桶', [
    { label: '主队列', count: slices.KEEP || 0, cls: 'is-keep', onClick: () => qhOpenPapersWith({ bucket: 'KEEP' }) },
    { label: '归档 A', count: slices.A || 0, onClick: () => qhOpenPapersWith({ bucket: 'A' }) },
    { label: '归档 B', count: slices.B || 0, onClick: () => qhOpenPapersWith({ bucket: 'B' }) },
    { label: '归档 C', count: slices.C || 0, onClick: () => qhOpenPapersWith({ bucket: 'C' }) },
    { label: '归档 D', count: slices.D || 0, onClick: () => qhOpenPapersWith({ bucket: 'D' }) },
  ]));
  sBox.appendChild(buildRow('快捷视图', [
    { label: '有误待查', count: slices.rejected_rxns || 0, cls: slices.rejected_rxns ? 'is-red' : '', onClick: () => qhOpenPapersWith({ slice: 'rejected' }) },
    { label: 'HRMS 冲突', count: slices.hrms_papers || 0, cls: slices.hrms_papers ? 'is-amber' : '', onClick: () => qhOpenPapersWith({ slice: 'hrms' }) },
    { label: '缺结构', count: slices.missing_papers || 0, onClick: () => qhOpenPapersWith({ slice: 'missing' }) },
    { label: '无 SI', count: slices.no_si_papers || 0, onClick: () => qhOpenPapersWith({ slice: 'no_si' }) },
    { label: '阅读卡', count: slices.cards_papers || 0, onClick: () => qhOpenPapersWith({ slice: 'cards' }) },
    { label: '全合成', count: slices.total_synth_papers || 0, onClick: () => qhOpenPapersWith({ slice: 'total_synth' }) },
  ]));
  box.appendChild(sBox);
}

async function qhGoPapers() {
  qh.level = 'papers';
  const dpEl = byId('qhDipoleSelect');
  const bkEl = byId('qhBucketSelect');
  const srEl = byId('qhPaperSearch');
  const soEl = byId('qhPaperSort');
  if (dpEl) dpEl.value = qh.dipole;
  if (bkEl) bkEl.value = qh.bucket;
  if (srEl) srEl.value = qh.q;
  if (soEl) soEl.value = qh.paperSort;
  qhSetLevelView();
  await qhFetchAndRenderPapers();
}

async function qhFetchAndRenderPapers() {
  const list = byId('qhPaperList');
  const meta = byId('qhPaperMeta');
  if (!list) return;
  const seq = ++qh.reqSeq;
  const qs = new URLSearchParams();
  if (qh.projectId) qs.set('project', qh.projectId);
  if (qh.dipole) qs.set('dipole', qh.dipole);
  if (qh.bucket) qs.set('bucket', qh.bucket);
  if (qh.slice) qs.set('slice', qh.slice);
  if (qh.q.trim()) qs.set('q', qh.q.trim());
  qs.set('sort', qh.paperSort || 'pending_first');
  list.replaceChildren(qhEl('div', 'cx-qh-loading', '载入文献…'));
  try {
    const data = await api('/api/review/papers?' + qs.toString(), { timeoutMs: 20000 });
    if (seq !== qh.reqSeq) return;
    qh.papersData = data;
    qh.papersOrder = Array.isArray(data && data.papers) ? data.papers : [];
    qhRenderPapers(data);
  } catch (err) {
    if (seq !== qh.reqSeq) return;
    if (meta) meta.textContent = '';
    list.replaceChildren(qhEl('div', 'cx-qh-empty', '载入失败：' + (err.message || err)));
  }
}

function qhRenderPapers(data) {
  const list = byId('qhPaperList');
  const meta = byId('qhPaperMeta');
  if (!list) return;
  list.replaceChildren();
  const papers = Array.isArray(data && data.papers) ? data.papers : [];
  if (meta) {
    const parts = [papers.length + ' 篇文献'];
    if (data.total && papers.length !== data.total) parts[0] += ' / 共 ' + data.total;
    if (QH_DIPOLE_LABELS[qh.dipole]) parts.push(QH_DIPOLE_LABELS[qh.dipole]);
    if (QH_SLICE_LABELS[qh.slice]) parts.push(QH_SLICE_LABELS[qh.slice]);
    meta.textContent = parts.join(' · ');
  }
  if (!papers.length) {
    list.appendChild(qhEl('div', 'cx-qh-empty', '没有匹配的文献'));
    return;
  }

  for (const p of papers) {
    const card = qhEl('div', 'cx-qh-paper-row' + (p.paper_id === state.paperFilter || p.paper_id === currentPaperId() ? ' is-current' : ''));
    card.setAttribute('role', 'button');
    card.tabIndex = 0;

    const main = qhEl('div', 'cx-qh-paper-main');
    const titleLine = qhEl('div', 'cx-qh-paper-titleline');
    titleLine.appendChild(qhEl('span', 'cx-qh-paper-title', p.title || p.paper_id));
    if (p.dipole_label) {
      titleLine.appendChild(qhEl('span', 'cx-qh-tag is-dipole-' + (p.dipole_tone || 'other'), p.dipole_label));
    }
    if (p.dipole_source === 'title') {
      titleLine.appendChild(qhEl('span', 'cx-qh-tag is-muted', '标题补归'));
    }
    const bkTag = qhBucketTag(p.bucket_code);
    if (bkTag) titleLine.appendChild(bkTag);
    if (p.is_total_synthesis) titleLine.appendChild(qhEl('span', 'cx-qh-tag is-ts', '全合成'));
    if (p.n_cards > 0) titleLine.appendChild(qhEl('span', 'cx-qh-tag is-card', '阅读卡 ' + p.n_cards));
    if (!p.has_si) titleLine.appendChild(qhEl('span', 'cx-qh-tag is-muted', '无 SI'));
    if (p.claim && p.claim.owner) titleLine.appendChild(qhEl('span', 'cx-qh-tag is-claim', p.claim.owner));
    main.appendChild(titleLine);

    const sub = qhEl('div', 'cx-qh-paper-sub');
    const parts = [];
    if (p.year) parts.push(String(p.year));
    if (p.author) parts.push(p.author);
    if (p.journal) parts.push(p.journal);
    parts.push(p.paper_id);
    if (p.table_group_count > 0) parts.push(p.table_group_count + ' 张表');
    sub.appendChild(qhEl('span', 'cx-qh-paper-meta', parts.join(' · ')));
    main.appendChild(sub);

    const right = qhEl('div', 'cx-qh-paper-right');
    const done = Number(p.verified || 0) + Number(p.rejected || 0);
    const progWrap = qhEl('div', 'cx-qh-paper-prog');
    const progTop = qhEl('div', 'cx-qh-paper-prog-top');
    progTop.appendChild(qhEl('span', 'cx-qh-prog-num', done + ' / ' + p.count));
    if (p.rejected > 0) progTop.appendChild(qhEl('span', 'cx-qh-tag is-red', '有误 ' + p.rejected));
    if (p.hrms_conflict > 0) progTop.appendChild(qhEl('span', 'cx-qh-tag is-amber', '冲突 ' + p.hrms_conflict));
    progWrap.append(progTop, qhProgressBar(done, p.count));

    const goBtn = qhEl('button', 'cx-qh-btn-go', p.pending > 0 ? '继续' : '查看');
    goBtn.type = 'button';
    goBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      void qhJumpToPaper(p.paper_id, { preferPending: p.pending > 0 });
    });
    right.append(progWrap, goBtn);

    card.append(main, right);
    const openPaper = () => {
      qh.paperId = p.paper_id;
      qh.paperInfo = p;
      qh.rxnStatus = 'all';
      qh.rxnLight = '';
      qh.rxnSort = 'paper';
      qhSaveNav();
      void qhGoReactions(p.paper_id);
    };
    card.addEventListener('click', openPaper);
    card.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openPaper(); }
    });
    list.appendChild(card);
  }
}

async function qhGoReactions(paperId) {
  qh.level = 'reactions';
  qh.paperId = paperId;
  const lightEl = byId('qhLightSelect');
  const sortEl = byId('qhRxnSort');
  const foldBtn = byId('qhFoldToggle');
  if (lightEl) lightEl.value = qh.rxnLight;
  if (sortEl) sortEl.value = qh.rxnSort;
  if (foldBtn) {
    foldBtn.classList.toggle('is-active', qh.groupTables);
    foldBtn.setAttribute('aria-pressed', String(qh.groupTables));
  }
  for (const b of $$('#qhRxnStatus [data-qh-status]')) {
    b.classList.toggle('is-active', b.dataset.qhStatus === qh.rxnStatus);
  }
  qhSetLevelView();
  await qhFetchAndRenderReactions();
}

async function qhFetchAndRenderReactions() {
  const list = byId('qhRxnList');
  const meta = byId('qhRxnMeta');
  if (!list || !qh.paperId) return;
  const foldActive = qh.groupTables && qh.rxnSort !== 'light';
  const cacheKey = [qh.paperId, qh.rxnStatus, qh.rxnLight, qh.rxnSort, foldActive ? '1' : '0'].join('|');
  const cached = qh.reactionsCache.get(cacheKey);
  if (cached) {
    qhRenderReactions(cached);
    return;
  }
  const seq = ++qh.reqSeq;
  list.replaceChildren(qhEl('div', 'cx-qh-loading', '载入反应…'));
  const qs = new URLSearchParams({
    paper: qh.paperId,
    status: qh.rxnStatus || 'all',
    sort: qh.rxnSort || 'paper',
    group_tables: foldActive ? '1' : '0',
    flat: '0',
  });
  if (qh.rxnLight) qs.set('light', qh.rxnLight);
  try {
    const data = await api('/api/review/reactions?' + qs.toString(), { timeoutMs: 20000 });
    if (seq !== qh.reqSeq) return;
    qh.reactionsCache.set(cacheKey, data);
    qhRenderReactions(data);
  } catch (err) {
    if (seq !== qh.reqSeq) return;
    if (meta) meta.textContent = '';
    list.replaceChildren(qhEl('div', 'cx-qh-empty', '载入失败：' + (err.message || err)));
  }
}

function qhRenderPaperBanner(paperInfo) {
  const banner = byId('qhPaperBanner');
  if (!banner) return;
  banner.replaceChildren();
  if (!paperInfo) return;
  const left = qhEl('div', 'cx-qh-banner-left');
  left.appendChild(qhEl('strong', 'cx-qh-banner-title', paperInfo.title || paperInfo.paper_id));
  const parts = [];
  if (paperInfo.dipole_label) parts.push(paperInfo.dipole_label);
  if (paperInfo.year) parts.push(String(paperInfo.year));
  if (paperInfo.author) parts.push(paperInfo.author);
  if (paperInfo.journal) parts.push(paperInfo.journal);
  parts.push(paperInfo.paper_id);
  left.appendChild(qhEl('span', 'cx-qh-banner-sub', parts.join(' · ')));

  const right = qhEl('div', 'cx-qh-banner-right');
  const done = Number(paperInfo.verified || 0) + Number(paperInfo.rejected || 0);
  right.appendChild(qhEl('span', 'cx-qh-prog-num', done + ' / ' + paperInfo.count));
  right.appendChild(qhProgressBar(done, paperInfo.count));
  const goBtn = qhEl('button', 'cx-qh-btn-go is-sm', paperInfo.pending > 0 ? '继续' : '首条');
  goBtn.type = 'button';
  goBtn.addEventListener('click', () => {
    void qhJumpToPaper(paperInfo.paper_id, { preferPending: paperInfo.pending > 0 });
  });
  right.appendChild(goBtn);
  banner.append(left, right);
}

function qhMakeRxnRow(item, { nested = false } = {}) {
  const row = qhEl('button', 'cx-qh-rxn-row' + (nested ? ' is-nested' : '') + (item.reaction_id === state.currentId ? ' is-current' : ''));
  row.type = 'button';
  row.dataset.reactionId = item.reaction_id;

  const idCol = qhEl('div', 'cx-qh-rxn-id');
  const rawId = String(item.reaction_id || '');
  const prefix = item.paper_id ? item.paper_id + ':' : '';
  const step = (prefix && rawId.startsWith(prefix)) ? rawId.slice(prefix.length) : rawId;
  idCol.appendChild(qhEl('span', 'cx-qh-rxn-code', step.replace(/:([^:]+)$/, ' · $1')));
  if (Number.isFinite(Number(item.page)) && Number(item.page) > 0) {
    idCol.appendChild(qhEl('span', 'cx-qh-rxn-page', 'p.' + Number(item.page)));
  }

  const mid = qhEl('div', 'cx-qh-rxn-mid');
  const rawTitle = String(item.reaction_title || item.entry_label || '').trim();
  const titleText = rawTitle ? (/^[A-Za-z0-9'()\-+.,\s]{1,8}$/.test(rawTitle) ? '产物 ' + rawTitle : rawTitle) : '未命名';
  mid.appendChild(qhEl('span', 'cx-qh-rxn-title', titleText));
  const badges = qhEl('span', 'cx-qh-badges');
  if (item.light && QH_LIGHT_LABELS[item.light]) {
    badges.appendChild(qhEl('span', 'cx-qbadge is-light-' + String(item.light).toLowerCase(), QH_LIGHT_LABELS[item.light]));
  }
  if (item.hrms_conflict) badges.appendChild(qhEl('span', 'cx-qbadge is-hrms', 'HRMS 冲突'));
  if (item.structure_missing) badges.appendChild(qhEl('span', 'cx-qbadge is-missing', '缺结构'));
  if (badges.childNodes.length) mid.appendChild(badges);

  const tail = qhEl('div', 'cx-qh-rxn-tail');
  const yText = cleanYieldRawText(item.yield_raw);
  tail.appendChild(qhEl('span', 'cx-qh-rxn-yield' + (yText ? '' : ' is-empty'), yText || '—'));
  const st = item.candidate_status || 'needs_review';
  const stCls = st === 'verified' ? ' is-confirmed' : st === 'rejected' ? ' is-rejected' : '';
  tail.appendChild(qhEl('span', 'cx-queue-state' + stCls, QH_STATE_LABELS[st] || '待审'));

  row.append(idCol, mid, tail);
  row.addEventListener('click', () => {
    void qhOpenReaction(item.paper_id, item.reaction_id);
  });
  return row;
}

function qhRenderReactions(data) {
  const list = byId('qhRxnList');
  const meta = byId('qhRxnMeta');
  if (!list) return;
  const pInfo = (data && data.paper) || qh.paperInfo;
  if (pInfo) qh.paperInfo = pInfo;
  qhRenderPaperBanner(pInfo);

  const groups = Array.isArray(data && data.groups) ? data.groups : [];
  const totalCount = Number((data && data.count) || 0);
  const gCount = Number((data && data.group_count) || 0);
  if (meta) {
    meta.textContent = totalCount + ' 条反应' + (gCount > 0 ? ' · 已折叠 ' + gCount + ' 组同表' : '');
  }
  list.replaceChildren();
  if (!groups.length) {
    list.appendChild(qhEl('div', 'cx-qh-empty', '当前筛选下没有反应'));
    return;
  }

  if (qh.autoExpandedPaper !== qh.paperId && state.currentId) {
    for (const g of groups) {
      if (g.kind === 'group' && Array.isArray(g.items) && g.items.some((x) => x.reaction_id === state.currentId)) {
        qh.expandedGroups.add(g.key);
        qh.autoExpandedPaper = qh.paperId;
        break;
      }
    }
  }

  for (const entry of groups) {
    if (entry.kind === 'group') {
      const expanded = qh.expandedGroups.has(entry.key);
      const wrap = qhEl('div', 'cx-qh-group' + (expanded ? ' is-open' : ''));
      const head = qhEl('div', 'cx-qh-group-head');
      head.setAttribute('role', 'button');
      head.tabIndex = 0;
      head.setAttribute('aria-expanded', String(expanded));

      const left = qhEl('div', 'cx-qh-group-left');
      left.appendChild(qhEl('span', 'cx-qh-chevron', expanded ? '▾' : '▸'));
      left.appendChild(qhEl('strong', 'cx-qh-group-title', entry.title));
      left.appendChild(qhEl('span', 'cx-qh-tag is-muted', entry.group_type === 'screening' ? '条件筛选' : '同表'));
      left.appendChild(qhEl('span', 'cx-qh-group-cnt', entry.count + ' 条'));
      if (Number.isFinite(Number(entry.page)) && Number(entry.page) > 0) {
        left.appendChild(qhEl('span', 'cx-qh-rxn-page', 'p.' + Number(entry.page)));
      }
      if (entry.hrms_conflict > 0) left.appendChild(qhEl('span', 'cx-qbadge is-hrms', '冲突 ' + entry.hrms_conflict));

      const right = qhEl('div', 'cx-qh-group-right');
      const gDone = Number(entry.verified || 0) + Number(entry.rejected || 0);
      right.appendChild(qhEl('span', 'cx-qh-prog-num', gDone + '/' + entry.count));
      right.appendChild(qhProgressBar(gDone, entry.count));
      const openBtn = qhEl('button', 'cx-qh-btn-go is-sm', '直接审');
      openBtn.type = 'button';
      openBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        const items = Array.isArray(entry.items) ? entry.items : [];
        const target = items.find((x) => x.candidate_status !== 'verified' && x.candidate_status !== 'rejected') || items[0];
        if (target) void qhOpenReaction(qh.paperId, target.reaction_id);
      });
      right.appendChild(openBtn);
      head.append(left, right);

      const toggle = () => {
        if (qh.expandedGroups.has(entry.key)) qh.expandedGroups.delete(entry.key);
        else qh.expandedGroups.add(entry.key);
        qhRenderReactions(data);
      };
      head.addEventListener('click', toggle);
      head.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(); }
      });
      wrap.appendChild(head);

      if (expanded && Array.isArray(entry.items)) {
        const children = qhEl('div', 'cx-qh-group-body');
        for (const it of entry.items) children.appendChild(qhMakeRxnRow(it, { nested: true }));
        wrap.appendChild(children);
      }
      list.appendChild(wrap);
    } else if (entry.item) {
      list.appendChild(qhMakeRxnRow(entry.item, { nested: false }));
    }
  }
}

async function qhOpenReaction(paperId, reactionId) {
  closeDialog('queueDialog');
  if (!reactionId) return;
  if (paperId && state.paperFilter !== paperId) {
    state.paperFilter = paperId;
    state.statusFilter = 'all';
    const lightEl = byId('p6Light'); if (lightEl) lightEl.value = '';
    const tierEl = byId('p6Tier'); if (tierEl) tierEl.value = '';
    const bkEl = byId('p6Bucket'); if (bkEl) bkEl.value = '';
    const sEl = byId('p6Sort'); if (sEl) sEl.value = 'paper';
    recomputeFiltered();
    renderFilters();
  }
  if (reactionId !== state.currentId) {
    const ok = await selectReaction(reactionId, { push: true });
    if (ok) { try { byId('currentId').focus({ preventScroll: true }); } catch { /* ignore */ } }
  }
}

async function qhJumpToPaper(paperId, { preferPending = true } = {}) {
  if (!paperId) return;
  const scoped = sortReviewItems(state.list.filter((r) => r.paper_id === paperId));
  let target = null;
  if (preferPending) {
    target = scoped.find((r) => r.candidate_status !== 'verified' && r.candidate_status !== 'rejected');
  }
  target = target || scoped[0];
  if (target) {
    await qhOpenReaction(paperId, target.reaction_id);
    return;
  }
  try {
    const data = await api('/api/review/reactions?paper=' + encodeURIComponent(paperId) + '&group_tables=0&flat=1', { timeoutMs: 20000 });
    const rows = Array.isArray(data && data.reactions) ? data.reactions : [];
    const pick = (preferPending ? rows.find((r) => r.candidate_status !== 'verified' && r.candidate_status !== 'rejected') : null) || rows[0];
    if (pick) await qhOpenReaction(paperId, pick.reaction_id);
  } catch (err) {
    showToast('跳转失败：' + (err.message || err), 'error', 3000);
  }
}

async function qhNotifyPaperDone(paperId) {
  if (!qhEnabled()) return false;
  if (!qh.papersOrder.length) {
    try {
      const qs = new URLSearchParams({ sort: qh.paperSort || 'pending_first' });
      if (qh.projectId) qs.set('project', qh.projectId);
      const data = await api('/api/review/papers?' + qs.toString(), { timeoutMs: 15000 });
      qh.papersOrder = Array.isArray(data && data.papers) ? data.papers : [];
    } catch { return false; }
  }
  const idx = qh.papersOrder.findIndex((p) => p.paper_id === paperId);
  const rest = idx >= 0 ? qh.papersOrder.slice(idx + 1).concat(qh.papersOrder.slice(0, idx)) : qh.papersOrder;
  const next = rest.find((p) => p.paper_id !== paperId && Number(p.pending || 0) > 0);
  if (!next) return false;
  showToast('本篇已审完', 'ok', 6000, {
    label: '下一篇 ' + next.paper_id + ' →',
    onClick: () => qhJumpToPaper(next.paper_id, { preferPending: true }),
  });
  return true;
}

function qhBindEvents() {
  if (qh.bound) return;
  qh.bound = true;
  qhLoadNav();

  const search = byId('qhPaperSearch');
  if (search) {
    search.addEventListener('input', () => {
      qh.q = search.value || '';
      if (qh.searchTimer) clearTimeout(qh.searchTimer);
      qh.searchTimer = setTimeout(() => { void qhFetchAndRenderPapers(); }, 180);
    });
  }
  const dp = byId('qhDipoleSelect');
  if (dp) dp.addEventListener('change', () => {
    qh.dipole = dp.value || '';
    qhSaveNav();
    qhRenderBreadcrumbs();
    void qhFetchAndRenderPapers();
  });
  const bk = byId('qhBucketSelect');
  if (bk) bk.addEventListener('change', () => {
    qh.bucket = bk.value || '';
    qh.slice = '';
    qhSaveNav();
    qhRenderBreadcrumbs();
    void qhFetchAndRenderPapers();
  });
  const pSort = byId('qhPaperSort');
  if (pSort) pSort.addEventListener('change', () => {
    qh.paperSort = pSort.value || 'pending_first';
    qhSaveNav();
    void qhFetchAndRenderPapers();
  });
  const pReset = byId('qhPaperReset');
  if (pReset) pReset.addEventListener('click', () => {
    qh.q = ''; qh.dipole = ''; qh.bucket = ''; qh.slice = ''; qh.paperSort = 'pending_first';
    if (search) search.value = '';
    if (dp) dp.value = '';
    if (bk) bk.value = '';
    if (pSort) pSort.value = 'pending_first';
    qhSaveNav();
    qhRenderBreadcrumbs();
    void qhFetchAndRenderPapers();
  });

  const stGroup = byId('qhRxnStatus');
  if (stGroup) stGroup.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-qh-status]');
    if (!btn) return;
    qh.rxnStatus = btn.dataset.qhStatus || 'all';
    for (const b of $$('#qhRxnStatus [data-qh-status]')) {
      b.classList.toggle('is-active', b.dataset.qhStatus === qh.rxnStatus);
    }
    void qhFetchAndRenderReactions();
  });
  const foldBtn = byId('qhFoldToggle');
  if (foldBtn) foldBtn.addEventListener('click', () => {
    qh.groupTables = !qh.groupTables;
    foldBtn.classList.toggle('is-active', qh.groupTables);
    foldBtn.setAttribute('aria-pressed', String(qh.groupTables));
    qhSaveNav();
    void qhFetchAndRenderReactions();
  });
  const lSel = byId('qhLightSelect');
  if (lSel) lSel.addEventListener('change', () => {
    qh.rxnLight = lSel.value || '';
    void qhFetchAndRenderReactions();
  });
  const rSort = byId('qhRxnSort');
  if (rSort) rSort.addEventListener('change', () => {
    qh.rxnSort = rSort.value || 'paper';
    void qhFetchAndRenderReactions();
  });
}

function qhOpen() {
  if (!qhEnabled()) return false;
  qhBindEvents();
  const dlg = byId('queueDialog');
  const hWrap = byId('qHierWrap');
  const lWrap = byId('qLegacyWrap');
  if (!dlg || !hWrap || !lWrap) return false;
  dlg.classList.add('is-hier-mode');
  hWrap.hidden = false;
  lWrap.hidden = true;
  if (!dlg.open) {
    byId('queueBtn').setAttribute('aria-expanded', 'true');
    dlg.showModal();
  }
  const activePaper = currentPaperId();
  if (activePaper) {
    qh.autoExpandedPaper = '';
    void qhEnsureProjects(false).then(() => qhRenderBreadcrumbs()).catch(() => {});
    void qhGoReactions(activePaper);
  } else {
    void qhGoProjects();
  }
  return true;
}
