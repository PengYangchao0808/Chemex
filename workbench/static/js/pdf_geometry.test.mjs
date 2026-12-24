import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import {
  normalizeRotation,
  bboxToViewportRect,
  viewportForRotation,
  fitScale,
} from './pdf_geometry.js';

// Unrotated page used by the hand-computed table: W=200, H=100.
const PAGE = { width: 200, height: 100, rotation: 0 };
const PAGE_W = 200;
const PAGE_H = 100;
const BBOX = [10, 20, 60, 50];
const SCALES = [0.75, 1, 1.25, 1.5, 2];

// Hand-computed expectations for BBOX=[10,20,60,50] on a 200x100 unrotated page.
// Base rectangles (scale 1):
//   0deg   -> x 10..60,  y 20..50  => {x:10,  y:20,  w:50, h:30}
//   90deg  -> x 50..80,  y 10..60  => {x:50,  y:10,  w:30, h:50}
//   180deg -> x 140..190,y 50..80  => {x:140, y:50,  w:50, h:30}
//   270deg -> x 20..50,  y 140..190=> {x:20,  y:140, w:30, h:50}
// (90deg: (x,y)->(H-y,x); 180deg: (W-x,H-y); 270deg: (y,W-x).)
const HAND_TABLE = [
  { rotation: 0, scale: 0.75, expected: { x: 7.5, y: 15, w: 37.5, h: 22.5 } },
  { rotation: 0, scale: 1, expected: { x: 10, y: 20, w: 50, h: 30 } },
  { rotation: 0, scale: 1.25, expected: { x: 12.5, y: 25, w: 62.5, h: 37.5 } },
  { rotation: 0, scale: 1.5, expected: { x: 15, y: 30, w: 75, h: 45 } },
  { rotation: 0, scale: 2, expected: { x: 20, y: 40, w: 100, h: 60 } },
  { rotation: 90, scale: 0.75, expected: { x: 37.5, y: 7.5, w: 22.5, h: 37.5 } },
  { rotation: 90, scale: 1, expected: { x: 50, y: 10, w: 30, h: 50 } },
  { rotation: 90, scale: 1.25, expected: { x: 62.5, y: 12.5, w: 37.5, h: 62.5 } },
  { rotation: 90, scale: 1.5, expected: { x: 75, y: 15, w: 45, h: 75 } },
  { rotation: 90, scale: 2, expected: { x: 100, y: 20, w: 60, h: 100 } },
  { rotation: 180, scale: 0.75, expected: { x: 105, y: 37.5, w: 37.5, h: 22.5 } },
  { rotation: 180, scale: 1, expected: { x: 140, y: 50, w: 50, h: 30 } },
  { rotation: 180, scale: 1.25, expected: { x: 175, y: 62.5, w: 62.5, h: 37.5 } },
  { rotation: 180, scale: 1.5, expected: { x: 210, y: 75, w: 75, h: 45 } },
  { rotation: 180, scale: 2, expected: { x: 280, y: 100, w: 100, h: 60 } },
  { rotation: 270, scale: 0.75, expected: { x: 15, y: 105, w: 22.5, h: 37.5 } },
  { rotation: 270, scale: 1, expected: { x: 20, y: 140, w: 30, h: 50 } },
  { rotation: 270, scale: 1.25, expected: { x: 25, y: 175, w: 37.5, h: 62.5 } },
  { rotation: 270, scale: 1.5, expected: { x: 30, y: 210, w: 45, h: 75 } },
  { rotation: 270, scale: 2, expected: { x: 40, y: 280, w: 60, h: 100 } },
];

test('normalizeRotation maps every input to exactly 0 | 90 | 180 | 270', () => {
  const cases = [
    [0, 0], [90, 90], [180, 180], [270, 270], [360, 0], [450, 90], [540, 180], [630, 270], [720, 0], [1080, 0],
    [-90, 270], [-180, 180], [-270, 90], [-360, 0], [-450, 270], [-720, 0],
    ['90', 90], [' -90 ', 270], ['180', 180],
    [90.0, 90], [44, 0], [45, 90], [135, 180], [225, 270], [315, 0], [-45, 0],
    [null, 0], [undefined, 0], ['', 0], [NaN, 0], [Infinity, 0], [-Infinity, 0], ['abc', 0], [{}, 0],
  ];
  for (const [input, expected] of cases) {
    const got = normalizeRotation(input);
    assert.equal(got, expected, `normalizeRotation(${String(input)})`);
    assert.ok([0, 90, 180, 270].includes(got));
  }
  assert.ok(Object.is(normalizeRotation(-0), 0), 'negative zero normalizes to +0');
  assert.ok(Object.is(normalizeRotation(0), 0));
});

test('bboxToViewportRect matches the hand-computed table for 4 rotations x 5 scales', () => {
  for (const { rotation, scale, expected } of HAND_TABLE) {
    const got = bboxToViewportRect(BBOX, { ...PAGE, rotation }, scale);
    assert.deepEqual(got, expected, `rotation=${rotation} scale=${scale}`);
    assert.deepEqual(Object.keys(got).sort(), ['h', 'w', 'x', 'y']);
  }
});

test('bboxToViewportRect handles full-page and asymmetric letter-sized boxes', () => {
  const full = [0, 0, 200, 100];
  assert.deepEqual(bboxToViewportRect(full, { ...PAGE, rotation: 0 }, 1), { x: 0, y: 0, w: 200, h: 100 });
  assert.deepEqual(bboxToViewportRect(full, { ...PAGE, rotation: 90 }, 1), { x: 0, y: 0, w: 100, h: 200 });
  assert.deepEqual(bboxToViewportRect(full, { ...PAGE, rotation: 180 }, 1), { x: 0, y: 0, w: 200, h: 100 });
  assert.deepEqual(bboxToViewportRect(full, { ...PAGE, rotation: 270 }, 1), { x: 0, y: 0, w: 100, h: 200 });
  assert.deepEqual(bboxToViewportRect(full, { ...PAGE, rotation: 90 }, 2), { x: 0, y: 0, w: 200, h: 400 });
  assert.deepEqual(bboxToViewportRect(full, { ...PAGE, rotation: 0 }, 2), { x: 0, y: 0, w: 400, h: 200 });

  // US Letter portrait 612x792 pt, bbox [72,90,300,200] (w=228, h=110).
  const letter = { width: 612, height: 792, rotation: 0 };
  const box = [72, 90, 300, 200];
  assert.deepEqual(bboxToViewportRect(box, { ...letter, rotation: 0 }, 1), { x: 72, y: 90, w: 228, h: 110 });
  assert.deepEqual(bboxToViewportRect(box, { ...letter, rotation: 90 }, 1), { x: 592, y: 72, w: 110, h: 228 });
  assert.deepEqual(bboxToViewportRect(box, { ...letter, rotation: 180 }, 1), { x: 312, y: 592, w: 228, h: 110 });
  assert.deepEqual(bboxToViewportRect(box, { ...letter, rotation: 270 }, 1), { x: 90, y: 312, w: 110, h: 228 });
  assert.deepEqual(bboxToViewportRect(box, { ...letter, rotation: 90 }, 1.5), { x: 888, y: 108, w: 165, h: 342 });
  assert.deepEqual(bboxToViewportRect(box, { ...letter, rotation: 270 }, 0.75), { x: 67.5, y: 234, w: 82.5, h: 171 });
});

test('degenerate bboxes have deterministic zero-size / line rectangles', () => {
  const point = [10, 20, 10, 20];
  assert.deepEqual(bboxToViewportRect(point, { ...PAGE, rotation: 0 }, 1), { x: 10, y: 20, w: 0, h: 0 });
  assert.deepEqual(bboxToViewportRect(point, { ...PAGE, rotation: 90 }, 1), { x: 80, y: 10, w: 0, h: 0 });
  assert.deepEqual(bboxToViewportRect(point, { ...PAGE, rotation: 180 }, 1), { x: 190, y: 80, w: 0, h: 0 });
  assert.deepEqual(bboxToViewportRect(point, { ...PAGE, rotation: 270 }, 1), { x: 20, y: 190, w: 0, h: 0 });
  assert.deepEqual(bboxToViewportRect(point, { ...PAGE, rotation: 90 }, 2), { x: 160, y: 20, w: 0, h: 0 });

  const vertical = [10, 20, 10, 50]; // zero width, height 30
  assert.deepEqual(bboxToViewportRect(vertical, { ...PAGE, rotation: 0 }, 1), { x: 10, y: 20, w: 0, h: 30 });
  assert.deepEqual(bboxToViewportRect(vertical, { ...PAGE, rotation: 90 }, 1), { x: 50, y: 10, w: 30, h: 0 });
  assert.deepEqual(bboxToViewportRect(vertical, { ...PAGE, rotation: 180 }, 1), { x: 190, y: 50, w: 0, h: 30 });
  assert.deepEqual(bboxToViewportRect(vertical, { ...PAGE, rotation: 270 }, 1), { x: 20, y: 190, w: 30, h: 0 });

  const horizontal = [10, 20, 60, 20]; // width 50, zero height
  assert.deepEqual(bboxToViewportRect(horizontal, { ...PAGE, rotation: 0 }, 1), { x: 10, y: 20, w: 50, h: 0 });
  assert.deepEqual(bboxToViewportRect(horizontal, { ...PAGE, rotation: 90 }, 1), { x: 80, y: 10, w: 0, h: 50 });
  assert.deepEqual(bboxToViewportRect(horizontal, { ...PAGE, rotation: 180 }, 1), { x: 140, y: 80, w: 50, h: 0 });
  assert.deepEqual(bboxToViewportRect(horizontal, { ...PAGE, rotation: 270 }, 1), { x: 20, y: 140, w: 0, h: 50 });

  // A zero-size bbox at the unrotated origin follows the rotation mapping: (0,0) ->
  // (0,0) / (H,0) / (W,H) / (0,W), scaled by 1.5 here.
  assert.deepEqual(bboxToViewportRect([0, 0, 0, 0], { ...PAGE, rotation: 0 }, 1.5), { x: 0, y: 0, w: 0, h: 0 });
  assert.deepEqual(bboxToViewportRect([0, 0, 0, 0], { ...PAGE, rotation: 90 }, 1.5), { x: 150, y: 0, w: 0, h: 0 });
  assert.deepEqual(bboxToViewportRect([0, 0, 0, 0], { ...PAGE, rotation: 180 }, 1.5), { x: 300, y: 150, w: 0, h: 0 });
  assert.deepEqual(bboxToViewportRect([0, 0, 0, 0], { ...PAGE, rotation: 270 }, 1.5), { x: 0, y: 300, w: 0, h: 0 });
});

test('reversed bbox corner order yields the same normalized rectangle', () => {
  const reversed = [60, 50, 10, 20];
  for (const rotation of [0, 90, 180, 270]) {
    for (const scale of SCALES) {
      assert.deepEqual(
        bboxToViewportRect(reversed, { ...PAGE, rotation }, scale),
        bboxToViewportRect(BBOX, { ...PAGE, rotation }, scale),
        `rotation=${rotation} scale=${scale}`,
      );
    }
  }
  assert.deepEqual(bboxToViewportRect({ x0: 10, y0: 20, x1: 60, y1: 50 }, { ...PAGE, rotation: 90 }, 2),
    { x: 100, y: 20, w: 60, h: 100 });
});

test('out-of-page bboxes are mapped affinely, without clamping', () => {
  const outside = [-10, -5, 20, 30];
  assert.deepEqual(bboxToViewportRect(outside, { ...PAGE, rotation: 0 }, 1), { x: -10, y: -5, w: 30, h: 35 });
  assert.deepEqual(bboxToViewportRect(outside, { ...PAGE, rotation: 90 }, 1), { x: 70, y: -10, w: 35, h: 30 });
  assert.deepEqual(bboxToViewportRect(outside, { ...PAGE, rotation: 180 }, 1), { x: 180, y: 70, w: 30, h: 35 });
  assert.deepEqual(bboxToViewportRect(outside, { ...PAGE, rotation: 270 }, 1), { x: -5, y: 180, w: 35, h: 30 });
});

test('negative and >=360 rotations behave like their normalized equivalents', () => {
  const base90 = { x: 50, y: 10, w: 30, h: 50 };
  const base270 = { x: 20, y: 140, w: 30, h: 50 };
  const base180 = { x: 140, y: 50, w: 50, h: 30 };
  const base0 = { x: 10, y: 20, w: 50, h: 30 };
  assert.deepEqual(bboxToViewportRect(BBOX, { ...PAGE, rotation: -270 }, 1), base90);
  assert.deepEqual(bboxToViewportRect(BBOX, { ...PAGE, rotation: 450 }, 1), base90);
  assert.deepEqual(bboxToViewportRect(BBOX, { ...PAGE, rotation: -90 }, 1), base270);
  assert.deepEqual(bboxToViewportRect(BBOX, { ...PAGE, rotation: 630 }, 1), base270);
  assert.deepEqual(bboxToViewportRect(BBOX, { ...PAGE, rotation: -180 }, 1), base180);
  assert.deepEqual(bboxToViewportRect(BBOX, { ...PAGE, rotation: 540 }, 1), base180);
  assert.deepEqual(bboxToViewportRect(BBOX, { ...PAGE, rotation: -360 }, 1), base0);
  assert.deepEqual(bboxToViewportRect(BBOX, { ...PAGE, rotation: 720 }, 1), base0);
  // `rotate` is PDF.js's spelling and `string` values are tolerated.
  assert.deepEqual(bboxToViewportRect(BBOX, { width: 200, height: 100, rotate: -90 }, 1), base270);
  assert.deepEqual(bboxToViewportRect(BBOX, { width: 200, height: 100, rotation: '90' }, 1), base90);
  assert.deepEqual(
    bboxToViewportRect(BBOX, { width: 200, height: 100, rotation: 45 }, 1),
    bboxToViewportRect(BBOX, { width: 200, height: 100, rotation: 90 }, 1),
    '45deg snaps to 90deg by documented contract',
  );
});

test('page accepts width/height, unrotatedWidth/unrotatedHeight, view and PageViewport forms', () => {
  const expected90 = { x: 50, y: 10, w: 30, h: 50 };
  assert.deepEqual(bboxToViewportRect(BBOX, { width: 200, height: 100, rotation: 90 }, 1), expected90);
  assert.deepEqual(bboxToViewportRect(BBOX, { unrotatedWidth: 200, unrotatedHeight: 100, rotation: 90 }, 1), expected90);
  assert.deepEqual(bboxToViewportRect(BBOX, { unrotatedWidth: 200, unrotatedHeight: 100, rotate: 90 }, 1), expected90);
  // unrotated* takes precedence over width/height when both are present.
  assert.deepEqual(bboxToViewportRect(BBOX, { width: 50, height: 25, unrotatedWidth: 200, unrotatedHeight: 100, rotation: 90 }, 1), expected90);
  // PDF.js PDFPageProxy shape: `view` = [x0, y0, x1, y1] unrotated, `rotate` = intrinsic.
  assert.deepEqual(bboxToViewportRect(BBOX, { view: [0, 0, 200, 100], rotate: 90 }, 1), expected90);
  assert.deepEqual(bboxToViewportRect(BBOX, { view: [0, 0, 200, 100], rotate: 90 }, 2), { x: 100, y: 20, w: 60, h: 100 });

  // A PDF.js PageViewport (duck-typed) already carries rotation and scale.
  const viewport = {
    viewBox: [0, 0, 200, 100], rotation: 90, scale: 1.5,
    transform: [0, 1.5, 1.5, 0, 0, 0], width: 150, height: 300,
  };
  assert.deepEqual(bboxToViewportRect(BBOX, viewport), { x: 75, y: 15, w: 45, h: 75 });
  assert.deepEqual(bboxToViewportRect(BBOX, viewport, 1), expected90, 'explicit scale overrides viewport.scale');
  assert.deepEqual(viewportForRotation(viewport), { width: 150, height: 300, rotation: 90, scale: 1.5 });
  assert.deepEqual(viewportForRotation(viewport, 180), { width: 300, height: 150, rotation: 180, scale: 1.5 });
  assert.deepEqual(bboxToViewportRect(BBOX, { ...viewport, rotation: -90 }), { x: 30, y: 210, w: 45, h: 75 });
});

test('viewportForRotation returns the rotated page size in CSS px', () => {
  const page = { width: 200, height: 100, rotation: 90 };
  assert.deepEqual(viewportForRotation(page), { width: 100, height: 200, rotation: 90, scale: 1 });
  assert.deepEqual(viewportForRotation(page, 180, 1.5), { width: 300, height: 150, rotation: 180, scale: 1.5 });
  assert.deepEqual(viewportForRotation(page, 0), { width: 200, height: 100, rotation: 0, scale: 1 });
  assert.deepEqual(viewportForRotation(page, 270, 2), { width: 200, height: 400, rotation: 270, scale: 2 });
  assert.deepEqual(viewportForRotation(page, -90, 2), { width: 200, height: 400, rotation: 270, scale: 2 });
  assert.deepEqual(viewportForRotation(page, 90, '1.25'), { width: 125, height: 250, rotation: 90, scale: 1.25 });
  assert.deepEqual(viewportForRotation({ width: 200, height: 100, rotation: 0 }, undefined, 0.75),
    { width: 150, height: 75, rotation: 0, scale: 0.75 });
  assert.deepEqual(viewportForRotation({ unrotatedWidth: 200, unrotatedHeight: 100, rotation: 270 }),
    { width: 100, height: 200, rotation: 270, scale: 1 });
  assert.deepEqual(viewportForRotation({ view: [0, 0, 200, 100], rotate: 180 }, undefined, 1.5),
    { width: 300, height: 150, rotation: 180, scale: 1.5 });
});

test('fitScale fits the rotated page inside a box', () => {
  const page = { width: 200, height: 100, rotation: 0 };
  assert.equal(fitScale(page, 100, 100), 0.5);           // min(100/200, 100/100)
  assert.equal(fitScale(page, 300, 150), 1.5);           // min(300/200, 150/100)
  assert.equal(fitScale(page, 400, 100), 1);             // height-bound
  assert.equal(fitScale(page, 300, 150, 90), 0.75);      // rotated 100x200 -> min(3, 0.75)
  assert.equal(fitScale(page, 300, 150, 180), 1.5);
  assert.equal(fitScale(page, 300, 150, 270), 0.75);
  assert.equal(fitScale({ ...page, rotation: 90 }, 100, 100), 0.5);
  assert.equal(fitScale({ ...page, rotation: 90 }, 300, 150), 0.75);
  const scale = fitScale({ width: 612, height: 792, rotation: 90 }, 800, 600);
  assert.ok(Math.abs(scale - 600 / 612) < 1e-12, `letter rotated 90 in 800x600 -> ${scale}`);
});

test('invalid inputs fail deterministically instead of producing NaN boxes', () => {
  assert.throws(() => bboxToViewportRect(null, PAGE), TypeError);
  assert.throws(() => bboxToViewportRect([0, 0, 10], PAGE), TypeError);
  assert.throws(() => bboxToViewportRect([0, 0, 10, 10, 10], PAGE), TypeError);
  assert.throws(() => bboxToViewportRect([0, 0, '10', 10], PAGE), TypeError);
  assert.throws(() => bboxToViewportRect([0, 0, NaN, 10], PAGE), TypeError);
  assert.throws(() => bboxToViewportRect([0, 0, Infinity, 10], PAGE), TypeError);
  assert.throws(() => bboxToViewportRect([0, 0, 10, 10], null), TypeError);
  assert.throws(() => bboxToViewportRect([0, 0, 10, 10], {}), TypeError);
  assert.throws(() => bboxToViewportRect([0, 0, 10, 10], { width: NaN, height: 100 }), TypeError);
  assert.throws(() => bboxToViewportRect([0, 0, 10, 10], { width: 0, height: 100 }), RangeError);
  assert.throws(() => bboxToViewportRect([0, 0, 10, 10], { width: -1, height: 100 }), RangeError);
  assert.throws(() => bboxToViewportRect([0, 0, 10, 10], { width: 100, height: 0 }), RangeError);
  for (const badScale of [0, -1, NaN, Infinity, -Infinity]) {
    assert.throws(() => bboxToViewportRect([0, 0, 10, 10], PAGE, badScale), RangeError, `scale=${badScale}`);
    assert.throws(() => viewportForRotation(PAGE, 0, badScale), RangeError, `scale=${badScale}`);
  }
  assert.throws(() => viewportForRotation(null), TypeError);
  assert.throws(() => viewportForRotation({}), TypeError);
  assert.throws(() => fitScale(null, 100, 100), TypeError);
  assert.throws(() => fitScale(PAGE, 0, 100), RangeError);
  assert.throws(() => fitScale(PAGE, 100, -5), RangeError);
  assert.throws(() => fitScale(PAGE, NaN, 100), RangeError);
});

test('scale defaults to 1 and accepts numeric strings', () => {
  assert.deepEqual(bboxToViewportRect(BBOX, PAGE), bboxToViewportRect(BBOX, PAGE, 1));
  assert.deepEqual(bboxToViewportRect(BBOX, PAGE, undefined), bboxToViewportRect(BBOX, PAGE, 1));
  assert.deepEqual(bboxToViewportRect(BBOX, { ...PAGE, rotation: 90 }, '1.5'), { x: 75, y: 15, w: 45, h: 75 });
  assert.deepEqual(bboxToViewportRect(BBOX, { ...PAGE, rotation: 90 }, '0.75'), { x: 37.5, y: 7.5, w: 22.5, h: 37.5 });
});

// ---------------------------------------------------------------------------
// Independent cross-check against the real vendored PDF.js getViewport()
// transform. PDF.js user space is bottom-left-origin / y-up, so a PyMuPDF
// point (x, y) is (x, H - y) there; applying viewport.transform must reproduce
// bboxToViewportRect for every rotation. This is intentionally NOT the
// convertToViewportPoint(x, y) shortcut (which expects PDF user space).
// ---------------------------------------------------------------------------

function minimalPdf(width, height) {
  const objects = [
    '<< /Type /Catalog /Pages 2 0 R >>',
    '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
    `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ${width} ${height}] /Resources << >> /Contents 4 0 R >>`,
    '<< /Length 0 >>\nstream\n\nendstream',
  ];
  let out = '%PDF-1.4\n';
  const offsets = [0];
  objects.forEach((body, index) => {
    offsets.push(out.length);
    out += `${index + 1} 0 obj\n${body}\nendobj\n`;
  });
  const xref = out.length;
  out += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`;
  for (let i = 1; i <= objects.length; i += 1) {
    out += `${String(offsets[i]).padStart(10, '0')} 00000 n \n`;
  }
  out += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return new TextEncoder().encode(out);
}

function pdfRectFromViewport(transform, [x0, y0, x1, y1], pageHeight) {
  const corners = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]];
  const points = corners.map(([x, y]) => {
    const pdfX = x; // PyMuPDF x == PDF user-space x
    const pdfY = pageHeight - y; // PyMuPDF y-down -> PDF user-space y-up
    return [
      transform[0] * pdfX + transform[2] * pdfY + transform[4],
      transform[1] * pdfX + transform[3] * pdfY + transform[5],
    ];
  });
  const xs = points.map((p) => p[0]);
  const ys = points.map((p) => p[1]);
  const x = Math.min(...xs);
  const y = Math.min(...ys);
  return { x, y, w: Math.max(...xs) - x, h: Math.max(...ys) - y };
}

function assertRectClose(actual, expected, message) {
  assert.deepEqual(Object.keys(actual).sort(), ['h', 'w', 'x', 'y']);
  for (const key of ['x', 'y', 'w', 'h']) {
    assert.ok(Math.abs(actual[key] - expected[key]) < 1e-9,
      `${message}: ${key} expected ${expected[key]}, got ${actual[key]}`);
  }
}

test('PDF.js getViewport transform independently confirms the bbox mapping for 0/90/180/270', async () => {
  const require = createRequire(import.meta.url);
  const pdfjsRoot = fileURLToPath(new URL('../vendor/pdfjs/', import.meta.url));
  const pdfjs = require(path.join(pdfjsRoot, 'build', 'pdf.min.js'));
  assert.equal(pdfjs.version, '3.11.174');
  pdfjs.GlobalWorkerOptions.workerSrc = path.join(pdfjsRoot, 'build', 'pdf.worker.min.js');
  const loading = pdfjs.getDocument({
    data: minimalPdf(PAGE_W, PAGE_H),
    isEvalSupported: false,
    disableFontFace: true,
    useWorkerFetch: false,
    verbosity: 0,
  });
  const doc = await loading.promise;
  try {
    const pdfPage = await doc.getPage(1);
    assert.deepEqual(Array.from(pdfPage.view), [0, 0, PAGE_W, PAGE_H]);
    assert.equal(pdfPage.rotate, 0);
    const pageInfo = { width: PAGE_W, height: PAGE_H, rotation: 0 };
    const probes = [[10, 20, 60, 50], [0, 0, 200, 100], [150, 70, 190, 95], [33, 11, 33, 77]];
    for (const rotation of [0, 90, 180, 270, -90, 450]) {
      const normalized = normalizeRotation(rotation);
      for (const scale of SCALES) {
        const viewport = pdfPage.getViewport({ scale, rotation });
        assert.deepEqual(viewportForRotation(pageInfo, rotation, scale),
          { width: viewport.width, height: viewport.height, rotation: normalized, scale },
          `viewport size rotation=${rotation} scale=${scale}`);
        // For this origin-zero 200x100 page the PDF.js matrices are pinned explicitly.
        const expectedTransform = {
          0: [scale, 0, 0, -scale, 0, PAGE_H * scale],
          90: [0, scale, scale, 0, 0, 0],
          180: [-scale, 0, 0, scale, PAGE_W * scale, 0],
          270: [0, -scale, -scale, 0, PAGE_H * scale, PAGE_W * scale],
        }[normalized];
        assert.deepEqual(viewport.transform, expectedTransform,
          `PDF.js transform rotation=${rotation} scale=${scale}`);
        const rotatedPage = { ...pageInfo, rotation };
        for (const bbox of probes) {
          const expected = pdfRectFromViewport(viewport.transform, bbox, PAGE_H);
          const actual = bboxToViewportRect(bbox, rotatedPage, scale);
          assertRectClose(actual, expected, `rotation=${rotation} scale=${scale} bbox=${JSON.stringify(bbox)}`);
        }
        // Passing the PDF.js PageViewport object directly agrees with the explicit form.
        assertRectClose(bboxToViewportRect(probes[0], viewport),
          bboxToViewportRect(probes[0], rotatedPage, scale), `direct viewport rotation=${rotation} scale=${scale}`);
        assert.deepEqual(viewportForRotation(viewport),
          { width: viewport.width, height: viewport.height, rotation: normalized, scale });
      }
    }

    const apply = ([x, y], t) => [t[0] * x + t[2] * y + t[4], t[1] * x + t[3] * y + t[5]];
    const vp0 = pdfPage.getViewport({ scale: 1, rotation: 0 });
    // PDF user-space bottom-left maps to the viewport's bottom-left (top-left-origin y=H);
    // PDF user-space top-left (0, H) maps to viewport (0, 0).
    assert.deepEqual(apply([0, 0], vp0.transform), [0, PAGE_H]);
    assert.deepEqual(apply([0, PAGE_H], vp0.transform), [0, 0]);
    assert.deepEqual(bboxToViewportRect([10, 20, 60, 50], pageInfo, 1), { x: 10, y: 20, w: 50, h: 30 });
    // At 90deg clockwise the PDF top-left corner lands at viewport top-right (H, 0),
    // matching PyMuPDF's (0,0) -> (H-0, 0).
    const vp90 = pdfPage.getViewport({ scale: 1, rotation: 90 });
    assert.deepEqual(apply([0, PAGE_H], vp90.transform), [PAGE_H, 0]);
    assert.deepEqual(bboxToViewportRect([0, 0, 10, 20], pageInfo, 1), { x: 0, y: 0, w: 10, h: 20 });
    assert.deepEqual(bboxToViewportRect([0, 0, 10, 20], { ...pageInfo, rotation: 90 }, 1), { x: 80, y: 0, w: 20, h: 10 });
  } finally {
    await doc.destroy();
  }
});
