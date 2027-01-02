
export class PdfReviewPane extends PdfPaneBase {
  _bindEvents() {
    this.el.mainTab.addEventListener('click', () => { void this.switchDocumentType('main'); });
    this.el.siTab.addEventListener('click', () => { void this.switchDocumentType('si'); });
    this.el.siSelect.addEventListener('change', () => { void this.switchToDoc(this.el.siSelect.value); });
    this.el.prevPage.addEventListener('click', () => { this.scrollToPage(this._state.page - 1, { center: false }); });
    this.el.nextPage.addEventListener('click', () => { this.scrollToPage(this._state.page + 1, { center: false }); });
    this.el.zoomIn.addEventListener('click', () => this.setZoom(this._zoomLevel + (this._zoomLevel >= 2 ? 0.35 : ZOOM_STEP)));
    this.el.zoomOut.addEventListener('click', () => this.setZoom(this._zoomLevel - (this._zoomLevel >= 2 ? 0.35 : ZOOM_STEP)));
    this.el.zoomLabel.addEventListener('click', () => this.setZoom(1));
    if (this.el.panToggle) {
      this.el.panToggle.addEventListener('click', () => this._setPanMode(!this._panMode));
    }
    this._syncPanCursor();
    // Cursor-anchored zoom (Ctrl/Meta/Alt + wheel, and laptop trackpad pinch)
    this.el.stage.addEventListener('wheel', (event) => {
      if (!this._currentDoc) return;
      if (!(event.ctrlKey || event.metaKey || event.altKey)) return;
      event.preventDefault();
      const factor = event.deltaY < 0 ? 1.18 : (1 / 1.18);
      this.setZoom(this._zoomLevel * factor, { x: event.clientX, y: event.clientY });
    }, { passive: false });
    // Double-click toggles 100% <-> 250% anchored right at the clicked spot
    this.el.stage.addEventListener('dblclick', (event) => {
      if (!this._currentDoc) return;
      if (event.target.closest('button, input, select, a')) return;
      const targetZoom = this._zoomLevel < 1.8 ? 2.5 : 1.0;
      this.setZoom(targetZoom, { x: event.clientX, y: event.clientY });
    });
    // Hand drag-to-pan (left drag when pan mode is ON, middle drag always, or Space + drag)
    this.el.stage.addEventListener('pointerdown', (event) => {
      if (!this._currentDoc) return;
      const allow = (event.button === 1) || (event.button === 0 && (this._panMode || this._spaceDown));
      if (!allow) return;
      if (event.target.closest('button, input, select, a, .cx-pdf-placeholder')) return;
      this._panning = true;
      this._panStart = {
        id: event.pointerId,
        x: event.clientX,
        y: event.clientY,
        scrollLeft: this.el.stage.scrollLeft,
        scrollTop: this.el.stage.scrollTop,
      };
      this.el.stage.classList.add('is-panning');
      try { this.el.stage.setPointerCapture(event.pointerId); } catch { /* ignore */ }
      event.preventDefault();
    });
    this.el.stage.addEventListener('pointermove', (event) => {
      if (!this._panning || !this._panStart) return;
      const dx = event.clientX - this._panStart.x;
      const dy = event.clientY - this._panStart.y;
      this.el.stage.scrollLeft = this._panStart.scrollLeft - dx;
      this.el.stage.scrollTop = this._panStart.scrollTop - dy;
    });
    const endPan = (event) => {
      if (!this._panning) return;
      this._panning = false;
      this._panStart = null;
      this.el.stage.classList.remove('is-panning');
      try { if (event && event.pointerId !== undefined) this.el.stage.releasePointerCapture(event.pointerId); } catch { /* ignore */ }
    };
    this.el.stage.addEventListener('pointerup', endPan);
    this.el.stage.addEventListener('pointercancel', endPan);
    this.el.stage.addEventListener('lostpointercapture', endPan);
    this.el.stage.addEventListener('keydown', (event) => {
      if (event.code === 'Space' && !event.repeat && document.activeElement === this.el.stage) {
        this._spaceDown = true;
        this._syncPanCursor();
      }
    });
    this.el.stage.addEventListener('keyup', (event) => {
      if (event.code === 'Space') {
        this._spaceDown = false;
        this._syncPanCursor();
      }
    });
    this.el.pageInput.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') { event.preventDefault(); this.goToPageInput(); }
      if (event.key === 'Escape') { this.el.pageInput.value = String(this._state.page); this.el.pageInput.blur(); }
    });
    this.el.pageInput.addEventListener('change', () => this.goToPageInput());
    this.el.chips.addEventListener('click', (event) => {
      const btn = event.target.closest('.cx-ev-chip');
      if (!btn) return;
      const eid = btn.getAttribute('data-evidence-id');
      if (!eid) return;
      if (this.embed) { this._embedSelectEvidence(eid); return; }
      this.focusEvidenceById(eid, { center: true, flash: true });
    });
    this.el.stage.addEventListener('scroll', () => {
      if (this._scrollRaf) return;
      this._scrollRaf = requestAnimationFrame(() => {
        this._scrollRaf = 0;
        this._updatePageFromScroll();
      });
    }, { passive: true });
    if (typeof ResizeObserver !== 'undefined') {
      this._resizeObserver = new ResizeObserver(() => {
        const width = this.el.stage.clientWidth;
        if (!this._currentDoc || !width || Math.abs(width - this._stageWidth) <= 1) return;
        clearTimeout(this._resizeTimer);
        this._resizeTimer = setTimeout(() => {
          if (!this._currentDoc) return;
          const anchor = this._captureAnchor();
          this._stageWidth = this.el.stage.clientWidth;
          this._rebuildLayout(anchor);
        }, 120);
      });
      this._resizeObserver.observe(this.el.stage);
    }
  }

  // ---------------------------------------------------------------- public
  prepareReaction(reactionId) {
    this._seq += 1;
    this._docLoadSeq += 1;
    this._detail = null;
    this._state.reactionId = reactionId || null;
    this._state.docId = null;
    this._state.docType = null;
    this._state.page = 1;
    this._state.totalPages = 0;
    this._state.selectedEvidenceId = null;
    this._evidence = [];
    this._evidenceById.clear();
    this._docs = [];
    this._docsById.clear();
    this._selectedEvidenceId = null;
    this._preferredSiDocId = null;
    this._lastEvidenceByDoc.clear();
    this._currentDoc = null;
    this._pageProxies.clear();
    this._pageMeta.clear();
    this._maxBaseW = 1;
    this._totalPages = 0;
    this._cancelRenders();
    this._disconnectObserver();
    this._clearViewer();
    this._renderDocTabs();
    this._renderChips();
    this._resetToolbar();
    this._setPlaceholder('正在同步当前反应的原文位置…', { spinner: true });
    this.el.docLabel.textContent = '正在载入文档…';
  }

  clear(message = '当前筛选条件下没有反应') {
    this._seq += 1;
    this._docLoadSeq += 1;
    this._detail = null;
    this._evidence = [];
    this._evidenceById.clear();
    this._docs = [];
    this._docsById.clear();
    this._currentDoc = null;
    this._pageProxies.clear();
    this._pageMeta.clear();
    this._state = { reactionId: null, docId: null, docType: null, page: 1, totalPages: 0, selectedEvidenceId: null };
    this._selectedEvidenceId = null;
    this._cancelRenders();
    this._disconnectObserver();
    this._clearViewer();
    this._renderDocTabs();
    this._renderChips();
    this._resetToolbar();
    this._setPlaceholder(message, { spinner: false });
    this.el.docLabel.textContent = '尚未载入文档';
  }

  async setReaction(detail) {
    if (!detail || !detail.reaction_id) return;
    const seq = ++this._seq;
    this._detail = detail;
    this._state.reactionId = detail.reaction_id;
    this._docs = Array.isArray(detail.documents) ? detail.documents.slice() : [];
    this._docsById = new Map(this._docs.map((d) => [String(d.doc_id), d]));
    const docsById = this._docsById;
    this._evidence = (Array.isArray(detail.evidence) ? detail.evidence : []).map((ev, index) => {
      const id = String(ev.evidence_id ?? index);
      const page = Math.max(1, Number(ev.physical_page) || 1);
      const doc = docsById.get(String(ev.doc_id)) || {};
      const fieldPath = String(ev.field_path || '');
      const normalized = {
        ...ev,
        _id: id,
        _index: index,
        _page: page,
        _bbox: parseBbox(ev.bbox),
        _labels: evidenceLabel({ ...ev, physical_page: page, doc_type: ev.doc_type || doc.doc_type }),
        _cat: primaryCategory(fieldPath, ev.evidence_type),
        _cats: fieldCategoryList(fieldPath),
        _docType: String(ev.doc_type || doc.doc_type || '').toLowerCase(),
      };
      return normalized;
    });
    this._evidenceById = new Map(this._evidence.map((ev) => [ev._id, ev]));

    const prevDocId = this._state.docId;
    const hadLoadedDoc = !!(this._currentDoc && prevDocId);
    const prevPaperId = this._paperId;
    const paperId = detail.paper_id || this._docs[0]?.paper_id || null;
    if (paperId !== this._docCachePaper) {
      this._clearDocCache();
      this._docCachePaper = paperId;
    }
    this._paperId = paperId;
    this._selectedEvidenceId = null;
    this._state.selectedEvidenceId = null;
    this._zoomLevel = clamp(this._zoomLevel || 1, MIN_ZOOM, MAX_ZOOM);
    this._updateZoomLabel();

    if (!this._docs.length) {
      this._lastEvidenceByDoc.clear();
      this._preferredSiDocId = null;
      this._state.docId = null;
      this._state.docType = null;
      this._state.page = 1;
      this._state.totalPages = 0;
      this._renderDocTabs();
      this._renderChips();
      this._resetToolbar();
      this._clearViewer();
      if (this.embed) return;
      this._setPlaceholder('该反应没有已登记的原文 PDF（Main / SI 均缺失）', { spinner: false, error: true });
      this.el.docLabel.textContent = '原文缺失';
      return;
    }

    const primary = this._primaryEvidence();
    let doc = null;
    if (primary) doc = this._docsById.get(String(primary.doc_id)) || null;
    if (!doc) doc = this._docs.find((d) => d.doc_type === 'main') || this._docs[0];
    const siDocs = this._docs.filter((d) => d.doc_type === 'si');
    if (doc?.doc_type === 'si') this._preferredSiDocId = String(doc.doc_id);
    else if (primary && primary._docType === 'si' && siDocs.some((d) => String(d.doc_id) === String(primary.doc_id))) this._preferredSiDocId = String(primary.doc_id);
    else if (siDocs.length) this._preferredSiDocId = String(siDocs[0].doc_id);

    const targetDoc = (primary && this._docsById.get(String(primary.doc_id))) || doc;
    const targetDocId = targetDoc ? String(targetDoc.doc_id) : '';
    const targetPage = primary ? primary._page : 1;

    if (this.embed) {
      this._lastEvidenceByDoc.clear();
      if (primary && targetDoc) {
        this._lastEvidenceByDoc.set(String(primary.doc_id), primary._id);
        this._setSelectedEvidence(primary._id, { notify: false });
        this._state.docId = String(primary.doc_id);
        this._state.docType = String(primary._docType || targetDoc.doc_type || '').toLowerCase();
        this._state.page = primary._page;
      } else if (targetDoc) {
        this._setSelectedEvidence(null, { notify: false });
        this._state.docId = targetDocId;
        this._state.docType = String(targetDoc.doc_type || '').toLowerCase();
        this._state.page = 1;
      }
      this._state.totalPages = 0;
      this._renderChips();
      this._renderDocTabs();
      this._updatePager();
      return;
    }

    // Fast path: staying in the exact same PDF doc -> NEVER tear down canvases or flash spinner!
    if (hadLoadedDoc && paperId === prevPaperId && targetDocId && targetDocId === String(prevDocId) && this._currentDoc) {
      this._lastEvidenceByDoc.clear();
      if (primary) {
        this._lastEvidenceByDoc.set(targetDocId, primary._id);
        this._selectedEvidenceId = primary._id;
        this._state.selectedEvidenceId = primary._id;
      }
      this._renderDocTabs();
      this._renderChips();
      this._clearHighlights();
      this._applyAllHighlights();
      if (!this._pageVisible(targetPage)) {
        this._scrollToPage(targetPage, { center: false, smooth: false });
      } else {
        this._state.page = targetPage;
        this._updatePager();
      }
      if (primary) this._flashHighlight(primary._id);
      return;
    }

    this._lastEvidenceByDoc.clear();
    this._state.docId = null;
    this._state.docType = null;
    this._state.page = 1;
    this._state.totalPages = 0;
    this._renderDocTabs();
    this._renderChips();
    this._resetToolbar();
    if (primary && this._docsById.has(String(primary.doc_id))) {
      this._lastEvidenceByDoc.set(String(primary.doc_id), primary._id);
      this._setSelectedEvidence(primary._id, { notify: false });
      await this._loadDocument(String(primary.doc_id), targetPage, { center: false, flashEid: primary._id });
    } else {
      await this._loadDocument(String(doc.doc_id), 1, { center: false, flashEid: null });
    }
    if (seq !== this._seq) return;
  }

  async switchDocumentType(kind) {
    if (!this._detail) return;
    if (kind === 'si') {
      const siDocs = this._docs.filter((d) => d.doc_type === 'si');
      if (!siDocs.length) return;
      let docId = this._preferredSiDocId;
      if (!docId || !siDocs.some((d) => String(d.doc_id) === String(docId))) docId = String(siDocs[0].doc_id);
      await this.switchToDoc(docId, { fromTab: true });
    } else {
      const doc = this._docs.find((d) => d.doc_type === 'main');
      if (!doc) return;
      await this.switchToDoc(String(doc.doc_id), { fromTab: true });
    }
  }

  async switchToDoc(docId, { fromTab = false } = {}) {
    docId = String(docId || '');
    if (!docId || !this._detail) return;
    const doc = this._docsById.get(docId);
    if (!doc) return;
    if (doc.doc_type === 'si') { this._preferredSiDocId = docId; this._updateSiSelect(); }
    const remembered = this._lastEvidenceByDoc.get(docId);
    let ev = remembered ? this._evidenceById.get(remembered) : null;
    if (!ev || ev.doc_id !== docId) ev = this._evidence.find((item) => String(item.doc_id) === docId) || null;
    if (ev) {
      await this._openEvidence(ev, { center: false, flash: false });
    } else {
      this._setSelectedEvidence(null, { notify: true });
      await this._loadDocument(docId, 1, { center: false, flashEid: null });
    }
  }

  focusEvidenceById(evidenceId, { center = true, flash = true } = {}) {
    const ev = this._evidenceById.get(String(evidenceId));
    if (!ev) return;
    if (this.embed) { this._embedSelectEvidence(ev._id); return; }
    void this._openEvidence(ev, { center, flash });
  }

  hoverEvidenceById(evidenceId, entering) {
    // Embed mode has no local PDF viewer; hovering a chip must never trigger
    // hidden document loading or a jump message.
    if (this.embed) return;
    const ev = this._evidenceById.get(String(evidenceId));
    if (!ev) return;
    if (!entering) {
      clearTimeout(this._hoverTimer);
      this._hoverTimer = null;
      if (this._hoverEid === ev._id) { this._setHoverHighlight(null); this._hoverEid = null; }
      return;
    }
    clearTimeout(this._hoverTimer);
    this._hoverTimer = null;
    const sameDoc = this._state.docId === ev.doc_id && this._currentDoc;
    const visible = sameDoc ? this._pageVisible(ev._page) : false;
    if (visible) {
      this._hoverEid = ev._id;
      this._setHoverHighlight(ev._id);
      return;
    }
    const seq = this._seq;
    this._hoverTimer = setTimeout(() => {
      this._hoverTimer = null;
      if (seq !== this._seq) return;
      this._hoverEid = ev._id;
      void this._openEvidence(ev, { center: false, flash: true, hover: true }).then(() => {
        if (this._hoverEid === ev._id) this._setHoverHighlight(ev._id);
      });
    }, 240);
  }

  scrollToPage(page, { center = false } = {}) {
    if (!this._currentDoc) return;
    const n = clamp(Math.round(Number(page) || 1), 1, this._totalPages || 1);
    this._state.page = n;
    this._updatePager();
    const shell = this._shells.get(n);
    if (!shell) return;
    const stage = this.el.stage;
    const stageRect = stage.getBoundingClientRect();
    const shellRect = shell.getBoundingClientRect();
    const pageTop = shellRect.top - stageRect.top + stage.scrollTop;
    let target = pageTop - 10;
    if (center) target = pageTop - Math.max(10, (stage.clientHeight - shell.offsetHeight) / 2);
    stage.scrollTop = Math.max(0, target);
    this._queueAround(n);
    this._trimRendered(n);
    this._updatePageFromScroll();
  }

  goToPageInput() {
    if (!this._currentDoc) { this.el.pageInput.value = '1'; return; }
    const n = Math.round(Number(this.el.pageInput.value));
    if (!Number.isFinite(n)) { this.el.pageInput.value = String(this._state.page); return; }
    this.scrollToPage(clamp(n, 1, this._totalPages || 1), { center: false });
  }

  _setPanMode(enabled) {
    this._panMode = !!enabled;
    if (this.el.panToggle) {
      this.el.panToggle.classList.toggle('is-active', this._panMode);
      this.el.panToggle.setAttribute('aria-pressed', String(this._panMode));
      this.el.panToggle.textContent = this._panMode ? '抓手' : '选词';
    }
    this._syncPanCursor();
  }

  _syncPanCursor() {
    this.el.stage?.classList.toggle('is-pan-mode', !!(this._panMode || this._spaceDown));
  }

  setZoom(value, anchorClient = null) {
    const z = clamp(Math.round(Number(value) * 100) / 100, MIN_ZOOM, MAX_ZOOM);
    if (!Number.isFinite(z) || Math.abs(z - this._zoomLevel) < 0.0001) return;
    const prevAnchor = this._captureCursorAnchor(anchorClient);
    this._zoomLevel = z;
    this._updateZoomLabel();
    if (!this._currentDoc || !this._pageProxies.size) return;
    this._rebuildLayout(prevAnchor);
  }

  _captureCursorAnchor(anchorClient = null) {
    const stage = this.el.stage;
    const sr = stage.getBoundingClientRect();
    const cx = anchorClient && Number.isFinite(anchorClient.x) ? anchorClient.x : (sr.left + sr.width / 2);
    const cy = anchorClient && Number.isFinite(anchorClient.y) ? anchorClient.y : (sr.top + sr.height / 2);
    const relX = cx - sr.left;
    const relY = cy - sr.top;
    // Pick the page shell currently containing or nearest to cy
    let bestPage = this._state.page || 1;
    let bestDist = Infinity;
    for (const [n, sh] of this._shells.entries()) {
      const r = sh.getBoundingClientRect();
      const d = cy < r.top ? r.top - cy : (cy > r.bottom ? cy - r.bottom : 0);
      if (d < bestDist) { bestDist = d; bestPage = n; }
    }
    const shell = this._shells.get(bestPage);
    if (!shell) return { page: bestPage, ratio: 0, leftRatio: 0 };
    const r = shell.getBoundingClientRect();
    return {
      page: bestPage,
      cursor: true,
      fx: (cx - r.left) / Math.max(1, r.width),
      fy: (cy - r.top) / Math.max(1, r.height),
      relX,
      relY,
      ratio: clamp((stage.scrollTop - (r.top - sr.top + stage.scrollTop)) / Math.max(1, r.height), 0, 1),
      leftRatio: clamp(stage.scrollLeft / Math.max(1, stage.scrollWidth - stage.clientWidth), 0, 1),
    };
  }

  setTheme() { /* PDF pages are always white; nothing theme-specific to redraw. */ }

  // ----------------------------------------------------------- evidence chips
  _primaryEvidence() {
    return this._evidence.find((ev) => /yield|conditions/i.test(String(ev.field_path || ''))) || this._evidence[0] || null;
  }

  _embedJumpPayload(ev) {
    const doc = this._docsById.get(String(ev.doc_id)) || {};
    const docType = String(ev._docType || doc.doc_type || '').toLowerCase() === 'si' ? 'si' : 'main';
    return {
      type: 'chemex:jump-pdf',
      paperId: this._paperId || (this._detail && this._detail.paper_id) || null,
      docType,
      page: Number(ev._page) || 1,
      docId: String(ev.doc_id || ''),
      filename: String(doc.filename || doc.file_name || ''),
      evidenceId: String(ev._id),
      reactionId: this._state.reactionId || (this._detail && this._detail.reaction_id) || null,
    };
  }

  _emitJumpPdf(ev) {
    if (!ev) return;
    const payload = this._embedJumpPayload(ev);
    try { this.onJumpPdf?.(payload); } catch (err) { /* listener errors must not break the click */ }
    try {
      const target = globalThis.parent || globalThis;
      if (target && typeof target.postMessage === 'function') target.postMessage(payload, '*');
    } catch (err) { /* top-level or sandboxed hosts may reject postMessage; keep local state */ }
  }

  _embedSelectEvidence(evidenceId) {
    const ev = this._evidenceById.get(String(evidenceId));
    if (!ev) return;
    this._setSelectedEvidence(ev._id, { notify: true });
    this._lastEvidenceByDoc.set(String(ev.doc_id), ev._id);
    if (ev._docType === 'si') this._preferredSiDocId = String(ev.doc_id);
    this._state.docId = String(ev.doc_id || '');
    this._state.docType = ev._docType;
    this._state.page = ev._page;
    this._updatePager();
    this._emitJumpPdf(ev);
  }

  _setSelectedEvidence(eid, { notify = true } = {}) {
    const next = eid === null || eid === undefined ? null : String(eid);
    if (next === this._selectedEvidenceId) { if (notify && next) this.onEvidenceFocus?.(next); return; }
    this._selectedEvidenceId = next;
    this._state.selectedEvidenceId = next;
    for (const btn of this.el.chips.querySelectorAll('.cx-ev-chip')) {
      const active = next !== null && btn.getAttribute('data-evidence-id') === next;
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-pressed', String(active));
    }
    this._setActiveHighlight(next);
    if (notify) this.onEvidenceFocus?.(next);
  }

  _renderChips() {
    const box = this.el.chips;
    if (!this._evidence.length) {
      box.replaceChildren();
      box.classList.add('is-empty');
      return;
    }
    box.classList.remove('is-empty');
    const frag = document.createDocumentFragment();
    const catNames = { yield: '产率', conditions: '条件', selectivity: '选择性', structure: '结构', other: '原文' };
    const grouped = [];
    const byKey = new Map();
    for (const ev of this._evidence) {
      const dt = ev._docType === 'si' ? 'si' : 'main';
      const gk = (ev._cat || 'other') + '|' + dt + '|' + ev._page;
      const hit = byKey.get(gk);
      if (hit) { hit.count += 1; if (this._selectedEvidenceId === ev._id) hit.active = true; hit.quotes.push(ev.source_text || ''); }
      else {
        const entry = { ev, dt, count: 1, active: this._selectedEvidenceId === ev._id, quotes: [ev.source_text || ''] };
        byKey.set(gk, entry);
        grouped.push(entry);
      }
    }
    for (const g of grouped) {
      const ev = g.ev;
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'cx-ev-chip';
      btn.dataset.cat = ev._cat;
      btn.setAttribute('data-evidence-id', ev._id);
      btn.setAttribute('aria-label', '定位原文证据：' + ev._labels);
      btn.setAttribute('aria-pressed', String(g.active));
      const doc = this._docsById.get(String(ev.doc_id)) || {};
      btn.dataset.docType = ev._docType === 'si' ? 'si' : 'main';
      btn.dataset.page = String(ev._page);
      btn.dataset.docId = String(ev.doc_id || '');
      btn.dataset.filename = String(doc.filename || doc.file_name || '');
      btn.dataset.reactionId = String(this._state.reactionId || '');
      btn.title = g.quotes.filter(Boolean).slice(0, 3).join('\n') + (this.embed ? '\n点击通知阅读器跳到 ' : '\n点击跳到 ') + ev._labels + (this.embed ? '' : '；悬停可在左栏脉冲定位');
      btn.textContent = (catNames[ev._cat] || '原文') + ' · ' + (g.dt === 'si' ? 'SI' : 'Main') + ' p.' + ev._page + (g.count > 1 ? ' ×' + g.count : '');
      if (g.active) btn.classList.add('is-active');
      frag.appendChild(btn);
    }
    box.replaceChildren(frag);
  }

  _renderDocTabs() {
    const docs = this._docs;
    const main = docs.find((d) => d.doc_type === 'main');
    const siDocs = docs.filter((d) => d.doc_type === 'si');
    const activeId = this._state.docId;
    const activeType = this._state.docType;
    this.el.mainTab.disabled = !main;
    this.el.siTab.disabled = !siDocs.length;
    this.el.mainTab.classList.toggle('is-active', activeType === 'main');
    this.el.siTab.classList.toggle('is-active', activeType === 'si');
    this.el.mainTab.setAttribute('aria-selected', String(activeType === 'main'));
    this.el.siTab.setAttribute('aria-selected', String(activeType === 'si'));
    this.el.siTab.title = siDocs.length ? '支持信息 SI (I)' : '该论文没有登记 SI PDF';
    this.el.mainTab.title = main ? '正文 Main (M)' : '该论文没有登记 Main PDF';
    this.el.siSelect.replaceChildren();
    for (const doc of siDocs) {
      const opt = document.createElement('option');
      opt.value = String(doc.doc_id);
      opt.textContent = doc.filename || doc.doc_id;
      this.el.siSelect.appendChild(opt);
    }
    this.el.siSelect.hidden = siDocs.length <= 1;
    if (siDocs.length) this.el.siSelect.disabled = false;
    const preferred = this._preferredSiDocId && siDocs.some((d) => String(d.doc_id) === String(this._preferredSiDocId)) ? this._preferredSiDocId : String(siDocs[0]?.doc_id || '');
    if (preferred) this.el.siSelect.value = preferred;
    else this.el.siSelect.value = '';
  }

  _updateSiSelect() {
    if (this._preferredSiDocId) this.el.siSelect.value = this._preferredSiDocId;
  }

  _resetToolbar() {
    this.el.pageInput.value = this._state.page || 1;
    this.el.pageInput.disabled = true;
    this.el.pageInput.max = 1;
    this.el.pageTotal.textContent = '–';
    this.el.prevPage.disabled = true;
    this.el.nextPage.disabled = true;
    this.el.zoomIn.disabled = true;
    this.el.zoomOut.disabled = true;
    this.el.zoomLabel.disabled = true;
    this._updateZoomLabel();
  }

  _updatePager() {
    const hasDoc = !!this._currentDoc;
    const page = this._state.page || 1;
    const total = this._totalPages || 0;
    this.el.pageInput.disabled = !hasDoc;
    this.el.pageInput.max = String(Math.max(1, total));
    if (document.activeElement !== this.el.pageInput) this.el.pageInput.value = String(page);
    this.el.pageTotal.textContent = total ? String(total) : '–';
    this.el.prevPage.disabled = !hasDoc || page <= 1;
    this.el.nextPage.disabled = !hasDoc || page >= total;
    this.el.zoomIn.disabled = !hasDoc || this._zoomLevel >= MAX_ZOOM - 0.0001;
    this.el.zoomOut.disabled = !hasDoc || this._zoomLevel <= MIN_ZOOM + 0.0001;
    this.el.zoomLabel.disabled = !hasDoc;
  }

  _updateZoomLabel() {
    this.el.zoomLabel.textContent = Math.round(this._zoomLevel * 100) + '%';
    this.el.zoomLabel.title = '自适应宽度为 100%；点击恢复自适应宽度';
  }

  _updatePageFromScroll() {
    if (!this._currentDoc || !this._shells.size) return;
    const stageRect = this.el.stage.getBoundingClientRect();
    const probe = stageRect.top + Math.min(stageRect.height * 0.36, 260);
    let best = this._state.page || 1;
    let bestDist = Infinity;
    for (const [n, shell] of this._shells) {
      const rect = shell.getBoundingClientRect();
      if (rect.top <= probe && rect.bottom >= probe) { best = n; bestDist = 0; break; }
      const dist = Math.abs(rect.top - probe);
      if (dist < bestDist) { bestDist = dist; best = n; }
    }
    if (best !== this._state.page) {
      this._state.page = best;
      if (document.activeElement !== this.el.pageInput) this.el.pageInput.value = String(best);
      this._updatePager();
      this._trimRendered(best);
    }
  }

  _pageVisible(page) {
    const shell = this._shells.get(page);
    if (!shell) return false;
    const stageRect = this.el.stage.getBoundingClientRect();
    const rect = shell.getBoundingClientRect();
    return rect.bottom > stageRect.top + 8 && rect.top < stageRect.bottom - 8;
  }

  // -------------------------------------------------------------- doc load
  _clearDocCache() {
    for (const entry of this._docCache.values()) {
      try { entry.task?.destroy(); } catch { /* already gone */ }
    }
    this._docCache.clear();
    this._currentDoc = null;
  }

  _getDocument(docId) {
    const cached = this._docCache.get(docId);
    if (cached) return cached.promise;
    if (!PDFJS) return Promise.reject(new Error('PDF.js 未加载'));
    const doc = this._docsById.get(docId);
    const paper = this._paperId;
    const review = !!this._detail?.review_p6c;
    const options = {
      cMapUrl: '/static/vendor/pdfjs/cmaps/',
      cMapPacked: true,
      standardFontDataUrl: '/static/vendor/pdfjs/standard_fonts/',
      rangeChunkSize: 65536,
    };
    const task = PDFJS.getDocument({ ...options, url: '/documents/' + encodeURIComponent(docId) });
    const entry = { task };
    // A running pre-migration server may only understand the vault's compound ID.
    // A local, opt-in index binds the exact bytes to the registered ledger ID.
    entry.promise = task.promise.catch(async (err) => {
      if (!review || err.name !== 'MissingPDFException' || !doc || !paper) throw err;
      const index = await fetch('/static/ledger-digests.local.json', { cache: 'no-store' });
      if (!index.ok) throw err;
      const expected = (await index.json())[docId];
      if (!/^[0-9a-f]{64}$/.test(expected)) throw err;
      const key = [paper, doc.doc_type, doc.filename].join('__');
      const response = await fetch('/documents/' + encodeURIComponent(key), { cache: 'no-store' });
      if (!response.ok) throw err;
      const data = new Uint8Array(await response.arrayBuffer());
      const bytes = new Uint8Array(await crypto.subtle.digest('SHA-256', data));
      const digest = Array.from(bytes, n => n.toString(16).padStart(2, '0')).join('');
      if (digest !== expected) throw new Error('本地副本与登记的原文不符，已停止加载');
      if (this._docCache.get(docId) !== entry) throw err;
      entry.task = PDFJS.getDocument({ ...options, data });
      return entry.task.promise;
    });
    this._docCache.set(docId, entry);
    entry.promise.catch(() => { if (this._docCache.get(docId) === entry) this._docCache.delete(docId); });
    return entry.promise;
  }

  async _loadDocument(docId, page, { center = false, flashEid = null } = {}) {
    if (this.embed) {
      // Embed mode is a pure reaction panel: never fetch or render PDF pages.
      const doc = this._docsById.get(String(docId));
      if (!doc) return;
      this._state.docId = String(docId);
      this._state.docType = String(doc.doc_type || '').toLowerCase();
      this._state.page = Math.max(1, Number(page) || 1);
      this._renderDocTabs();
      this._updatePager();
      return;
    }
    const seq = ++this._docLoadSeq;
    const reactionSeq = this._seq;
    const doc = this._docsById.get(String(docId));
    if (!doc) { this._setPlaceholder('未找到该反应关联的 PDF 文档', { spinner: false, error: true }); return; }
    // Same-document guard inside _loadDocument as well
    if (this._currentDoc && String(this._state.docId) === String(docId) && this._shells.size > 0) {
      const targetP = clamp(Math.max(1, Number(page) || 1), 1, this._totalPages || 1);
      this._renderDocTabs();
      this._clearHighlights();
      this._applyAllHighlights();
      if (!this._pageVisible(targetP)) {
        this._scrollToPage(targetP, { center });
      } else {
        this._state.page = targetP;
        this._updatePager();
      }
      if (flashEid) this._flashHighlight(flashEid);
      return;
    }
    this._cancelRenders();
    this._disconnectObserver();
    this._clearViewer();
    this._currentDoc = null;
    this._pageProxies.clear();
    this._pageMeta.clear();
    this._shells.clear();
    this._state.docId = String(docId);
    this._state.docType = String(doc.doc_type || '').toLowerCase();
    this._state.page = Math.max(1, Number(page) || 1);
    this._state.totalPages = 0;
    this._totalPages = 0;
    this._renderDocTabs();
    this._updatePager();
    this._setPlaceholder('正在载入 ' + (this._state.docType === 'si' ? 'SI' : 'Main') + ' · ' + (doc.filename || docId) + '…', { spinner: true });
    this.el.docLabel.textContent = (this._state.docType === 'si' ? 'SI' : 'Main') + ' · ' + (doc.filename || docId);

    let pdf;
    try {
      pdf = await this._getDocument(String(docId));
      if (seq !== this._docLoadSeq || reactionSeq !== this._seq) return;
      const total = pdf.numPages;
      const proxies = new Map();
      let cursor = 0;
      const worker = async () => {
        while (cursor < total) {
          const n = cursor + 1;
          cursor += 1;
          const p = await pdf.getPage(n);
          proxies.set(n, p);
        }
      };
      await Promise.all(Array.from({ length: Math.min(6, total) }, () => worker()));
      if (seq !== this._docLoadSeq || reactionSeq !== this._seq) return;
      this._currentDoc = pdf;
      this._pageProxies = proxies;
      this._pageMeta.clear();
      let maxW = 1;
      for (let n = 1; n <= total; n += 1) {
        const proxy = proxies.get(n);
        const vp = proxy.getViewport({ scale: 1 });
        const vp0 = proxy.getViewport({ scale: 1, rotation: 0 });
        const rotation = normalizeRotation(proxy.rotate ?? vp.rotation ?? 0);
        const meta = {
          baseW: vp.width, baseH: vp.height,
          unrotW: vp0.width, unrotH: vp0.height,
          rotation, page: n,
        };
        this._pageMeta.set(n, meta);
        if (vp.width > maxW) maxW = vp.width;
      }
      this._maxBaseW = maxW;
      this._totalPages = total;
      this._state.totalPages = total;
      this._state.page = clamp(this._state.page, 1, total);
      this._stageWidth = this.el.stage.clientWidth;
      this._fitScale = Math.max(0.2, Math.max(180, this._stageWidth - 18) / this._maxBaseW);
      this._scale = this._fitScale * this._zoomLevel;
      this.el.placeholder.hidden = true;
      this._buildPageShells();
      this._observePages();
      this._updatePager();
      this._scrollToPage(this._state.page, { center });
      if (flashEid) this._flashHighlight(flashEid);
      this._queueAround(this._state.page);
      this._updatePageFromScroll();
    } catch (err) {
      if (seq !== this._docLoadSeq || reactionSeq !== this._seq) return;
      const msg = '无法载入原文 PDF：' + (err?.message || String(err));
      this._setPlaceholder(msg, { spinner: false, error: true });
      this.onError?.(msg);
    }
  }

  _setPlaceholder(text, { spinner = true, error = false } = {}) {
    this.el.placeholder.classList.toggle('is-error', !!error);
    this.el.placeholder.hidden = false;
    const sp = this.el.placeholder.querySelector('.cx-spinner');
    if (sp) sp.hidden = !spinner;
    this.el.placeholderText.textContent = text;
  }

  _clearViewer() {
    this.el.viewer.replaceChildren();
    this._shells.clear();
  }

  _disconnectObserver() {
    if (this._io) { this._io.disconnect(); this._io = null; }
  }

  // -------------------------------------------------------------- page layout
  _buildPageShells() {
    const frag = document.createDocumentFragment();
    const shells = new Map();
    for (let n = 1; n <= this._totalPages; n += 1) {
      const meta = this._pageMeta.get(n);
      const shell = document.createElement('article');
      shell.className = 'cx-pdf-page';
      shell.dataset.page = String(n);
      shell.setAttribute('aria-label', 'PDF 第 ' + n + ' 页');
      shell.style.width = (meta.baseW * this._scale) + 'px';
      shell.style.height = (meta.baseH * this._scale) + 'px';
      const canvas = document.createElement('canvas');
      canvas.className = 'cx-pdf-canvas';
      canvas.width = Math.max(1, Math.floor(meta.baseW * this._scale * RENDER_DPI));
      canvas.height = Math.max(1, Math.floor(meta.baseH * this._scale * RENDER_DPI));
      const text = document.createElement('div');
      text.className = 'cx-text-layer';
      const hls = document.createElement('div');
      hls.className = 'cx-pdf-hl-layer';
      shell.append(canvas, text, hls);
      frag.appendChild(shell);
      shells.set(n, shell);
    }
    this.el.viewer.replaceChildren(frag);
    this._shells = shells;
    this._applyAllHighlights();
  }

  _clearHighlights() {
    for (const layer of this.el.viewer.querySelectorAll('.cx-pdf-hl-layer')) {
      layer.replaceChildren();
    }
  }

  _applyAllHighlights() {
    const docId = this._state.docId;
    if (!docId) return;
    for (const ev of this._evidence) {
      if (String(ev.doc_id) !== docId) continue;
      const shell = this._shells.get(ev._page);
      if (!shell || !ev._bbox) continue;
      const meta = this._pageMeta.get(ev._page);
      if (!meta) continue;
      let rect;
      try {
        rect = bboxToViewportRect(ev._bbox, { width: meta.unrotW, height: meta.unrotH, rotation: meta.rotation }, this._scale);
      } catch (err) { console.warn('[chemex] invalid evidence bbox', ev.evidence_id, err); continue; }
      const marker = document.createElement('div');
      marker.className = 'cx-pdf-highlight';
      marker.dataset.cat = ev._cat;
      marker.dataset.evidenceId = ev._id;
      marker.style.left = rect.x + 'px';
      marker.style.top = rect.y + 'px';
      marker.style.width = Math.max(0, rect.w) + 'px';
      marker.style.height = Math.max(0, rect.h) + 'px';
      marker.setAttribute('aria-hidden', 'true');
      if (this._selectedEvidenceId === ev._id) marker.classList.add('is-active');
      shell.querySelector('.cx-pdf-hl-layer').appendChild(marker);
    }
  }

  _setActiveHighlight(eid) {
    for (const el of this.el.viewer.querySelectorAll('.cx-pdf-highlight')) {
      el.classList.toggle('is-active', eid !== null && el.dataset.evidenceId === String(eid));
    }
  }

  _setHoverHighlight(eid) {
    for (const el of this.el.viewer.querySelectorAll('.cx-pdf-highlight')) {
      el.classList.toggle('is-hover', eid !== null && el.dataset.evidenceId === String(eid));
    }
  }

  _flashHighlight(eid) {
    if (eid === null || eid === undefined) return;
    clearTimeout(this._flashTimer);
    let matched = [];
    for (const el of this.el.viewer.querySelectorAll('.cx-pdf-highlight')) {
      if (el.dataset.evidenceId === String(eid)) matched.push(el);
    }
    for (const el of matched) {
      el.classList.remove('is-flash');
      void el.offsetWidth;
      el.classList.add('is-flash');
    }
    this._flashTimer = setTimeout(() => {
      for (const el of matched) el.classList.remove('is-flash');
    }, 1700);
  }

  _observePages() {
    this._disconnectObserver();
    if (typeof IntersectionObserver === 'undefined') return;
    this._io = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (entry.isIntersecting) this._enqueueRender(Number(entry.target.dataset.page));
      }
    }, { root: this.el.stage, rootMargin: '850px 0px', threshold: 0.01 });
    for (const shell of this._shells.values()) this._io.observe(shell);
  }

  _queueAround(page) {
    for (const n of [page - 1, page, page + 1]) if (n >= 1 && n <= this._totalPages) this._enqueueRender(n);
  }

  _enqueueRender(n) {
    n = Number(n);
    if (!this._currentDoc || !this._pageProxies.has(n)) return;
    const done = this._rendered.get(n);
    if (done && done.gen === this._renderGen) return;
    if (this._pending.has(n)) return;
    this._pending.add(n);
    this._renderQueue.push(n);
    this._drainQueue();
  }

  _drainQueue() {
    while (this._activeRenders < 2 && this._renderQueue.length) {
      const n = this._renderQueue.shift();
      const gen = this._renderGen;
      this._activeRenders += 1;
      this._renderPage(n, gen).catch((err) => {
        if (err?.name !== 'RenderingCancelledException') console.warn('[chemex] page render failed', n, err);
      }).finally(() => {
        this._activeRenders -= 1;
        this._pending.delete(n);
        this._drainQueue();
      });
    }
  }

  async _renderPage(n, gen) {
    const proxy = this._pageProxies.get(n);
    const shell = this._shells.get(n);
    if (!proxy || !shell) { this._pending.delete(n); return; }
    const canvas = shell.querySelector('canvas');
    const textLayer = shell.querySelector('.cx-text-layer');
    const viewport = proxy.getViewport({ scale: this._scale });
    shell.classList.add('is-rendering');
    const ctx = canvas.getContext('2d', { alpha: false });
    const dpr = Math.min(RENDER_DPI, 4096 / Math.max(1, viewport.width, viewport.height));
    canvas.width = Math.max(1, Math.floor(viewport.width * dpr));
    canvas.height = Math.max(1, Math.floor(viewport.height * dpr));
    if (ctx) ctx.fillStyle = '#ffffff';
    const task = proxy.render({
      canvasContext: ctx,
      viewport,
      transform: dpr !== 1 ? [dpr, 0, 0, dpr, 0, 0] : null,
      background: '#ffffff',
    });
    this._renderTasks.set(n, { task, gen });
    try {
      await task.promise;
    } catch (err) {
      shell.classList.remove('is-rendering');
      if (gen === this._renderGen) { this._renderTasks.delete(n); }
      throw err;
    }
    if (gen !== this._renderGen || this._state.docId == null) return;
    this._renderTasks.delete(n);
    // Standard PDF.js TextLayer (selection / ChemLasso text accessibility).
    try {
      const textContent = await proxy.getTextContent();
      if (gen !== this._renderGen) return;
      textLayer.replaceChildren();
      textLayer.style.setProperty('--scale-factor', String(viewport.scale));
      textLayer.style.width = viewport.width + 'px';
      textLayer.style.height = viewport.height + 'px';
      const layerTask = PDFJS.renderTextLayer({
        textContentSource: textContent,
        container: textLayer,
        viewport,
        textDivs: [],
      });
      await layerTask.promise;
    } catch (err) {
      if (err?.name !== 'RenderingCancelledException') console.warn('[chemex] text layer failed', n, err);
    }
    if (gen !== this._renderGen) return;
    shell.classList.remove('is-rendering');
    shell.classList.add('is-rendered');
    this._rendered.set(n, { gen, width: viewport.width, height: viewport.height });
  }

  _releasePage(n) {
    const shell = this._shells.get(n);
    if (!shell) return;
    const canvas = shell.querySelector('canvas');
    const text = shell.querySelector('.cx-text-layer');
    canvas.width = 1; canvas.height = 1;
    text.replaceChildren();
    shell.classList.remove('is-rendered', 'is-rendering');
    this._rendered.delete(n);
  }

  _trimRendered(currentPage) {
    if (this._rendered.size <= 7) return;
    for (const n of [...this._rendered.keys()]) {
      if (Math.abs(n - currentPage) > 3) this._releasePage(n);
    }
  }

  _cancelRenders() {
    this._renderGen += 1;
    this._renderQueue = [];
    this._pending.clear();
    for (const entry of this._renderTasks.values()) {
      try { entry.task.cancel(); } catch { /* ignore */ }
    }
    this._renderTasks.clear();
    this._rendered.clear();
  }

  _scrollToPage(n, { center = false } = {}) {
    const shell = this._shells.get(n);
    if (!shell) return;
    const stage = this.el.stage;
    const stageRect = stage.getBoundingClientRect();
    const shellRect = shell.getBoundingClientRect();
    const pageTop = shellRect.top - stageRect.top + stage.scrollTop;
    let target = pageTop - 10;
    if (center) target = pageTop - Math.max(10, (stage.clientHeight - shell.offsetHeight) / 2);
    stage.scrollTop = Math.max(0, target);
    this._state.page = n;
    this._queueAround(n);
    this._updatePageFromScroll();
  }

  _captureAnchor() {
    const page = this._state.page || 1;
    const shell = this._shells.get(page);
    if (!shell) return { page, ratio: 0, leftRatio: 0 };
    const stage = this.el.stage;
    const stageRect = stage.getBoundingClientRect();
    const shellRect = shell.getBoundingClientRect();
    const pageTop = shellRect.top - stageRect.top + stage.scrollTop;
    const ratio = clamp((stage.scrollTop - pageTop) / Math.max(1, shell.offsetHeight), 0, 1);
    const maxLeft = Math.max(1, stage.scrollWidth - stage.clientWidth);
    const leftRatio = clamp(stage.scrollLeft / maxLeft, 0, 1);
    return { page, ratio, leftRatio };
  }

  _rebuildLayout(anchor = null) {
    if (!this._currentDoc || !this._pageMeta.size) return;
    this._cancelRenders();
    this._disconnectObserver();
    this._maxBaseW = Math.max(1, ...[...this._pageMeta.values()].map((m) => m.baseW));
    this._stageWidth = this.el.stage.clientWidth;
    this._fitScale = Math.max(0.2, Math.max(180, this._stageWidth - 18) / this._maxBaseW);
    this._scale = this._fitScale * this._zoomLevel;
    this._buildPageShells();
    this._observePages();
    const target = anchor || { page: 1, ratio: 0, leftRatio: 0 };
    // Build under the scroll container while its top remains zero after replaceChildren.
    const stage = this.el.stage;
    stage.scrollTop = 0;
    stage.scrollLeft = 0;
    const shell = this._shells.get(target.page) || this._shells.get(1);
    const stageRect = stage.getBoundingClientRect();
    const shellRect = shell.getBoundingClientRect();
    if (target.cursor) {
      const pageLeft = shellRect.left - stageRect.left;
      const pageTop = shellRect.top - stageRect.top;
      const nextLeft = pageLeft + target.fx * shell.offsetWidth - target.relX;
      const nextTop = pageTop + target.fy * shell.offsetHeight - target.relY;
      stage.scrollLeft = Math.max(0, nextLeft);
      stage.scrollTop = Math.max(0, nextTop);
    } else {
      const pageTop = shellRect.top - stageRect.top + stage.scrollTop;
      stage.scrollTop = Math.max(0, pageTop + target.ratio * shell.offsetHeight - 10 * target.ratio);
      const maxLeft = Math.max(0, stage.scrollWidth - stage.clientWidth);
      if (maxLeft > 0) stage.scrollLeft = target.leftRatio * maxLeft;
    }
    this._state.page = target.page;
    this._updatePager();
    this._queueAround(target.page);
    this._updatePageFromScroll();
  }

  async _openEvidence(ev, { center = true, flash = true, hover = false } = {}) {
    if (!ev) return;
    if (this.embed) {
      if (hover) return;
      this._embedSelectEvidence(ev._id);
      return;
    }
    this._setSelectedEvidence(ev._id, { notify: true });
    this._lastEvidenceByDoc.set(String(ev.doc_id), ev._id);
    if (String(ev.doc_id) === String(this._state.docId) && this._currentDoc) {
      this.scrollToPage(ev._page, { center });
      this._setActiveHighlight(ev._id);
      if (flash) this._flashHighlight(ev._id);
      this._queueAround(ev._page);
      return;
    }
    if (ev._docType === 'si') this._preferredSiDocId = String(ev.doc_id);
    await this._loadDocument(String(ev.doc_id), ev._page, { center, flashEid: ev._id });
  }

  destroy() {
    this._seq += 1;
    this._docLoadSeq += 1;
    this._cancelRenders();
    this._disconnectObserver();
    if (this._resizeObserver) this._resizeObserver.disconnect();
    clearTimeout(this._resizeTimer);
    clearTimeout(this._hoverTimer);
    clearTimeout(this._flashTimer);
    this._clearDocCache();
  }
}
