/**
 * pdf_geometry.js — pure geometry helpers for overlaying PyMuPDF evidence boxes
 * on a PDF.js page canvas.
 *
 * Coordinate contract
 * --------------------
 * `bbox` is `[x0, y0, x1, y1]` exactly as PyMuPDF reports it:
 *   - origin at the TOP-LEFT of the UNROTATED page,
 *   - y grows DOWNWARD,
 *   - unit is PDF points (1/72 inch),
 *   - the page /Rotate value is NOT applied yet.
 *
 * `page` describes that unrotated page: `{ width, height, rotation }` where
 * `width`/`height` are the unrotated page dimensions (Pt). `unrotatedWidth` /
 * `unrotatedHeight` are accepted and take precedence over `width`/`height`.
 * `rotate` is accepted as an alias for `rotation`. A PDF.js page proxy
 * (`{ view: [x0, y0, x1, y1], rotate }`) is also accepted, as is a PDF.js
 * `PageViewport` (`{ viewBox, transform, rotation, scale }`), in which case the
 * viewport's `scale` is used when no explicit `scale` argument is given.
 *
 * `/Rotate` is clockwise. Mapping a PyMuPDF (top-left, y-down) point through
 * the unrotated page (W = width, H = height):
 *
 *   0°   -> (x, y)
 *   90°  -> (H - y, x)
 *   180° -> (W - x, H - y)
 *   270° -> (y, W - x)
 *
 * Those are the verified PyMuPDF rotation semantics (a 90° clockwise turn sends
 * the original top-left corner to the top-right corner of the rotated page).
 * The four mapped bbox corners are reduced to an axis-aligned rectangle and
 * multiplied by `scale` (CSS px per Pt of the PDF.js viewport). This is NOT
 * the same as feeding PyMuPDF coordinates into
 * `viewport.convertToViewportPoint(x, y)`: PDF.js user space has its origin at
 * the bottom-left and y pointing up.
 *
 * The module is plain ESM with no DOM and no PDF.js imports; it can run in a
 * browser module or in `node --test`.
 */

/**
 * Normalize any rotation value to one of 0, 90, 180, 270.
 *
 * Numeric strings are accepted; values are snapped to the nearest quarter turn
 * (ties round toward +infinity, e.g. 45 -> 90, 315 -> 0); non-finite / blank
 * input falls back to 0. Negative and >= 360 values wrap around.
 *
 * @param {number|string|null|undefined} value
 * @returns {0|90|180|270}
 */
export function normalizeRotation(value) {
  if (value === null || value === undefined || value === '') return 0;
  const degrees = typeof value === 'number' ? value : Number(String(value).trim());
  if (!Number.isFinite(degrees)) return 0;
  const quarterTurns = Math.round(degrees / 90);
  return (((quarterTurns % 4) + 4) % 4) * 90;
}

/** @typedef {{width: number, height: number, rotation: number, viewportScale: number|null}} PageGeometry */

/**
 * Read unrotated page dimensions, normalized rotation and (for PDF.js
 * PageViewport inputs) the viewport's own scale.
 *
 * @param {object} page
 * @returns {PageGeometry}
 */
function readPageGeometry(page) {
  if (page === null || page === undefined || typeof page !== 'object') {
    throw new TypeError('page must be an object with width/height (or unrotatedWidth/unrotatedHeight) and rotation');
  }

  // PDF.js PageViewport (duck-typed): its width/height are already rotated and
  // scaled, so recover the unrotated size from viewBox and the applied rotation.
  if (Array.isArray(page.viewBox) && page.viewBox.length === 4 && Array.isArray(page.transform) && page.transform.length === 6) {
    const vb = page.viewBox.map(Number);
    if (vb.every(Number.isFinite) && vb[2] > vb[0] && vb[3] > vb[1]) {
      const rotation = normalizeRotation(page.rotation ?? page.rotate ?? 0);
      const viewportScale = Number.isFinite(Number(page.scale)) && Number(page.scale) > 0 ? Number(page.scale) : null;
      return { width: vb[2] - vb[0], height: vb[3] - vb[1], rotation, viewportScale };
    }
  }

  const numeric = (value) => {
    if (value === null || value === undefined || value === '') return null;
    const n = Number(value);
    return Number.isFinite(n) ? n : null;
  };

  // `unrotated*` wins when both spellings are present.
  let width = numeric(page.unrotatedWidth);
  let height = numeric(page.unrotatedHeight);
  if (width === null) width = numeric(page.width);
  if (height === null) height = numeric(page.height);
  // PDF.js PDFPageProxy exposes `view` (MediaBox/CropBox) rather than width/height.
  if ((width === null || height === null) && Array.isArray(page.view) && page.view.length === 4) {
    const view = page.view.map(Number);
    if (view.every(Number.isFinite) && view[2] > view[0] && view[3] > view[1]) {
      if (width === null) width = view[2] - view[0];
      if (height === null) height = view[3] - view[1];
    }
  }
  if (width === null || height === null) {
    throw new TypeError('page must carry width/height or unrotatedWidth/unrotatedHeight (or a PDF.js view array)');
  }
  if (!(width > 0) || !(height > 0)) {
    throw new RangeError('page width and height must be positive numbers');
  }
  return { width, height, rotation: normalizeRotation(page.rotation ?? page.rotate ?? 0), viewportScale: null };
}

/**
 * Validate a positive, finite scale factor.
 *
 * @param {unknown} value
 * @returns {number}
 */
function readScale(value) {
  const scale = Number(value);
  if (!Number.isFinite(scale) || scale <= 0) {
    throw new RangeError('scale must be a positive finite number');
  }
  return scale;
}

/**
 * Read a bbox as four finite numbers. Accepts `[x0, y0, x1, y1]` (array or
 * typed array) or `{ x0, y0, x1, y1 }`.
 *
 * @param {unknown} bbox
 * @returns {[number, number, number, number]}
 */
function readBbox(bbox) {
  let values;
  if (Array.isArray(bbox) || ArrayBuffer.isView(bbox)) {
    values = Array.from(bbox);
  } else if (bbox && typeof bbox === 'object' && ['x0', 'y0', 'x1', 'y1'].every((key) => key in bbox)) {
    values = [bbox.x0, bbox.y0, bbox.x1, bbox.y1];
  } else {
    throw new TypeError('bbox must be [x0, y0, x1, y1]');
  }
  if (values.length !== 4) {
    throw new TypeError('bbox must contain exactly four numbers [x0, y0, x1, y1]');
  }
  if (!values.every((v) => typeof v === 'number' && Number.isFinite(v))) {
    throw new TypeError('bbox values must be finite numbers');
  }
  return /** @type {[number, number, number, number]} */ (values);
}

/**
 * Map one PyMuPDF (top-left origin, y down) point onto the rotated, unscaled
 * page. `rotation` is clockwise and normalized.
 *
 * @param {number} x
 * @param {number} y
 * @param {number} width unrotated page width (W)
 * @param {number} height unrotated page height (H)
 * @param {0|90|180|270} rotation
 * @returns {[number, number]}
 */
function mapCorner(x, y, width, height, rotation) {
  switch (rotation) {
    case 90:
      return [height - y, x];
    case 180:
      return [width - x, height - y];
    case 270:
      return [y, width - x];
    default:
      return [x, y];
  }
}

/**
 * Convert a PyMuPDF bbox into a CSS rectangle on the PDF.js viewport.
 *
 * The four bbox corners are mapped with the clockwise PyMuPDF rotation
 * semantics, min/max are taken per axis (so corner order does not matter and a
 * zero-width/zero-height bbox yields a zero `w`/`h` at the mapped location),
 * and the result is multiplied by `scale`.
 *
 * The result is not clamped to the page: a bbox that lies outside the page
 * keeps its affine (possibly negative / oversized) coordinates.
 *
 * @param {[number, number, number, number]|{x0:number,y0:number,x1:number,y1:number}} bbox
 *   PyMuPDF bbox [x0, y0, x1, y1], unrotated top-left-origin points.
 * @param {object} page unrotated page {width, height, rotation} (or unrotatedWidth/unrotatedHeight, or a PDF.js page/viewport).
 * @param {number} [scale=1] CSS px per Pt for the rotated page (PDF.js viewport.scale).
 * @returns {{x:number, y:number, w:number, h:number}} CSS left/top/width/height.
 */
export function bboxToViewportRect(bbox, page, scale) {
  const [x0, y0, x1, y1] = readBbox(bbox);
  const geometry = readPageGeometry(page);
  const s = readScale(scale === undefined || scale === null ? (geometry.viewportScale ?? 1) : scale);
  const { width, height, rotation } = geometry;

  const corners = [
    mapCorner(x0, y0, width, height, rotation),
    mapCorner(x1, y0, width, height, rotation),
    mapCorner(x1, y1, width, height, rotation),
    mapCorner(x0, y1, width, height, rotation),
  ];

  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (const [cx, cy] of corners) {
    if (cx < minX) minX = cx;
    if (cx > maxX) maxX = cx;
    if (cy < minY) minY = cy;
    if (cy > maxY) maxY = cy;
  }
  // `+ 0` normalizes a possible negative zero to +0 so deep equality is stable.
  return {
    x: minX * s + 0,
    y: minY * s + 0,
    w: (maxX - minX) * s + 0,
    h: (maxY - minY) * s + 0,
  };
}

/**
 * Dimensions (CSS px) of the rotated page at `scale`, matching what
 * `PDFPageProxy.getViewport({ scale, rotation })` returns for the same page.
 *
 * @param {object} page unrotated page {width, height, rotation} (or a PDF.js page/viewport).
 * @param {number} [rotation] clockwise rotation override; defaults to page.rotation.
 * @param {number} [scale=1] defaults to the PageViewport's scale when a viewport is supplied.
 * @returns {{width:number, height:number, rotation:0|90|180|270, scale:number}}
 */
export function viewportForRotation(page, rotation, scale) {
  const geometry = readPageGeometry(page);
  const turns = rotation === undefined || rotation === null ? geometry.rotation : normalizeRotation(rotation);
  const s = readScale(scale === undefined || scale === null ? (geometry.viewportScale ?? 1) : scale);
  const swap = turns === 90 || turns === 270;
  return {
    width: (swap ? geometry.height : geometry.width) * s,
    height: (swap ? geometry.width : geometry.height) * s,
    rotation: turns,
    scale: s,
  };
}

/**
 * Largest scale (CSS px per Pt) that fits the rotated page inside a box.
 *
 * @param {object} page unrotated page {width, height, rotation} (or a PDF.js page/viewport).
 * @param {number} maxWidth available width in CSS px.
 * @param {number} maxHeight available height in CSS px.
 * @param {number} [rotation] clockwise rotation override; defaults to page.rotation.
 * @returns {number} scale to pass to PDF.js getViewport and bboxToViewportRect.
 */
export function fitScale(page, maxWidth, maxHeight, rotation) {
  const viewport = viewportForRotation(page, rotation, 1);
  const mw = Number(maxWidth);
  const mh = Number(maxHeight);
  if (!Number.isFinite(mw) || mw <= 0 || !Number.isFinite(mh) || mh <= 0) {
    throw new RangeError('maxWidth and maxHeight must be positive finite numbers');
  }
  return Math.min(mw / viewport.width, mh / viewport.height);
}

export default { normalizeRotation, bboxToViewportRect, viewportForRotation, fitScale };
