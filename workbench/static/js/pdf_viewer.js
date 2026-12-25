// Left-hand PDF.js reader: continuous page layout, lazy canvas/text-layer
// rendering, and temporary DOM highlight overlays. Never touches the PDF file.
import { bboxToViewportRect, normalizeRotation } from './pdf_geometry.js';

const PDFJS = globalThis.pdfjsLib;
if (PDFJS) {
  PDFJS.GlobalWorkerOptions.workerSrc = '/static/vendor/pdfjs/build/pdf.worker.min.js';
}

const MIN_ZOOM = 0.5;
const MAX_ZOOM = 5.0;
const ZOOM_STEP = 0.15;
const RENDER_DPI = Math.min(Math.max(globalThis.devicePixelRatio || 1, 1), 2.5);

export function fieldCategoryList(fieldPath = '') {
  const raw = String(fieldPath || '').toLowerCase();
  const cats = [];
  if (raw.includes('yield')) cats.push('yield');
  if (raw.includes('condition') || raw.includes('solvent') || raw.includes('temperature') || raw.includes('reagent') || raw.includes('time_h')) cats.push('conditions');
  if (raw.includes('selectivity') || raw.includes('ee') || raw.includes('dr')) cats.push('selectivity');
  if (raw.includes('structure') || raw.includes('reactant') || raw.includes('product') || raw.includes('ring') || raw.includes('dipole')) cats.push('structure');
  if (!cats.length) cats.push('other');
  return [...new Set(cats)];
}

export function primaryCategory(fieldPath = '', evidenceType = '') {
  const cats = fieldCategoryList(fieldPath);
  for (const preferred of ['yield', 'conditions', 'selectivity', 'structure']) {
    if (cats.includes(preferred)) return preferred;
  }
  const low = String(evidenceType || '').toLowerCase();
  if (low.includes('scheme')) return 'structure';
  return 'other';
}

const FIELD_LABELS = {
  yield: 'yield', conditions: 'conditions', selectivity: 'selectivity', structure: 'structure', other: 'text',
};
export function evidenceLabel(ev) {
  const type = String(ev.doc_type || '').toUpperCase() === 'SI' ? 'SI' : 'Main';
  const page = Number(ev.physical_page ?? ev._page ?? 1);
  let labels = String(ev.field_path || '').split(',').map((x) => x.trim()).filter(Boolean).map((part) => {
    const low = part.toLowerCase();
    if (low.includes('yield')) return 'yield';
    if (low === 'selectivity') return 'selectivity';
    if (low.endsWith('.ee') || low === 'ee' || /(?:^|[_,])ee$/.test(low)) return 'ee';
    if (low.endsWith('.dr') || low === 'dr' || /(?:^|[_,])dr$/.test(low)) return 'dr';
    if (low.includes('condition') || low.includes('solvent') || low.includes('temperature') || low.includes('time')) return 'conditions';
    if (low.includes('structure') || low.includes('ring') || low.includes('reactant') || low.includes('product')) return 'structure';
    if (low.includes('role')) return 'role';
    if (low.includes('notes')) return 'notes';
    return part;
  });
  labels = [...new Set(labels)];
  if (!labels.length) labels = ['evidence'];
  return type + ' p.' + page + ' · ' + labels.join(', ');
}

function clamp(value, lo, hi) { return Math.min(hi, Math.max(lo, value)); }
function parseBbox(value) {
  try {
    let box = value;
    if (typeof box === 'string') box = JSON.parse(box);
    if (!Array.isArray(box) || box.length !== 4) return null;
    const nums = box.map(Number);
    return nums.every(Number.isFinite) ? nums : null;
  } catch { return null; }
}
function attr(node, name) { return node && node.getAttribute(name); }

class PdfPaneBase {
  constructor(root, { onEvidenceFocus = null, onError = null, embed = false, onJumpPdf = null } = {}) {
    this.root = root;
    this.onEvidenceFocus = onEvidenceFocus;
    this.onError = onError;
    // Embed mode keeps the evidence/chip data model but never loads PDF.js
    // documents: the surrounding host owns the single real PDF leaf.
    this.embed = !!embed;
    this.onJumpPdf = typeof onJumpPdf === 'function' ? onJumpPdf : null;
    this.el = {
      stage: root.querySelector('#pdfStage'),
      viewer: root.querySelector('#pdfViewer'),
      placeholder: root.querySelector('#pdfPlaceholder'),
      placeholderText: root.querySelector('#pdfPlaceholderText'),
      mainTab: root.querySelector('#mainTab'),
      siTab: root.querySelector('#siTab'),
      siSelect: root.querySelector('#siSelect'),
      chips: root.querySelector('#evidenceChips'),
      pageInput: root.querySelector('#pdfPageInput'),
      pageTotal: root.querySelector('#pdfPageTotal'),
      prevPage: root.querySelector('#pdfPrevPage'),
      nextPage: root.querySelector('#pdfNextPage'),
      zoomIn: root.querySelector('#pdfZoomIn'),
      zoomOut: root.querySelector('#pdfZoomOut'),
      zoomLabel: root.querySelector('#pdfZoomLabel'),
      panToggle: root.querySelector('#pdfPanToggle'),
      docLabel: root.querySelector('#pdfDocumentLabel'),
    };

    this._seq = 0;
    this._docLoadSeq = 0;
    this._docCache = new Map();
    this._docCachePaper = null;
    this._paperId = null;
    this._detail = null;
    this._docs = [];
    this._docsById = new Map();
    this._evidence = [];
    this._evidenceById = new Map();
    this._selectedEvidenceId = null;
    this._preferredSiDocId = null;
    this._lastEvidenceByDoc = new Map();
    this._currentDoc = null;
    this._pageProxies = new Map();
    this._pageMeta = new Map();
    this._shells = new Map();
    this._maxBaseW = 1;
    this._fitScale = 1;
    this._zoomLevel = 1;
    this._scale = 1;
    this._renderGen = 0;
    this._rendered = new Map();
    this._renderQueue = [];
    this._pending = new Set();
    this._activeRenders = 0;
    this._renderTasks = new Map();
    this._io = null;
    this._stageWidth = 0;
    this._resizeTimer = null;
    this._hoverTimer = null;
    this._hoverEid = null;
    this._flashTimer = null;
    this._scrollRaf = 0;
    this._panMode = true;
    this._panning = false;
    this._spaceDown = false;
    this._panStart = null;
    this._state = {
      reactionId: null, docId: null, docType: null, page: 1, totalPages: 0,
      selectedEvidenceId: null,
    };

    this._bindEvents();
  }

  getState() {
    const rendered = [...this._rendered.keys()].sort((a, b) => a - b);
    let textLayerSpans = 0;
    for (const shell of this._shells.values()) textLayerSpans += shell.querySelectorAll('.cx-text-layer span').length;
    return {
      ...this._state,
      reactionId: this._state.reactionId,
      docId: this._state.docId,
      docType: this._state.docType,
      page: this._state.page,
      totalPages: this._state.totalPages,
      zoom: this._zoomLevel,
      zoomPercent: Math.round(this._zoomLevel * 100),
      scale: this._scale,
      fitScale: this._fitScale,
      evidenceCount: this._evidence.length,
      overlayCount: this.el.viewer.querySelectorAll('.cx-pdf-highlight').length,
      renderedPages: rendered,
      textLayerSpans,
      selectedEvidenceId: this._selectedEvidenceId,
      documentCount: this._docs.length,
      embed: this.embed,
      pdfLoaded: !!this._currentDoc,
    };
  }

}
