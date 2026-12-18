# pdfjs-dist 3.11.174 — vendored provenance

Local, offline copy of the PDF.js display API used by the ChemEx workbench PDF
viewer. No CDN request is made at runtime; the browser loads these files from
`/static/vendor/pdfjs/`.

| Field | Value |
| --- | --- |
| Package | `pdfjs-dist` 3.11.174 (`package.json`: Apache-2.0) |
| Upstream | https://github.com/mozilla/pdf.js |
| Source tarball | https://registry.npmjs.org/pdfjs-dist/-/pdfjs-dist-3.11.174.tgz |
| Tarball SHA-256 | `11402926f38e7d5c71e63f4c3fdcfcb9172afd5bd202900994cecfa8ee7a98c4` |
| License | Apache-2.0 — see `LICENSE`; fonts also carry `standard_fonts/LICENSE_FOXIT` and `standard_fonts/LICENSE_LIBERATION` |
| Vendored at | 2026-12-18 |

## What is included

| Path | Files | Bytes | Notes |
| --- | ---: | ---: | --- |
| `build/pdf.min.js` | 1 | 320,004 | main PDF.js API (`pdfjsLib`, UMD) |
| `build/pdf.worker.min.js` | 1 | 1,087,212 | worker for `pdfjsLib.GlobalWorkerOptions.workerSrc` |
| `cmaps/` | 169 | 1,167,747 | CMap files for `cMapUrl` + `cMapPacked: true` |
| `standard_fonts/` | 16 | 780,306 | standard font data for `standardFontDataUrl` |
| `web/pdf_viewer.css` | 1 | 56,588 | standard `.textLayer` / annotation layer CSS |
| `web/images/` | 12 | 12,566 | images referenced by `pdf_viewer.css` |
| `LICENSE`, `package.json`, this file | 3 | — | version + license metadata |

Kept byte-for-byte from the npm tarball (SHA-256 below). Not vendored: source
maps, `pdf.sandbox*.js`, `legacy/`, `types/`, `web/pdf_viewer.js`.

## Integrity pins

| File | Bytes | SHA-256 |
| --- | ---: | --- |
| `build/pdf.min.js` | 320,004 | `5b5799e6f8c680663207ac5b42ee14eed2a406fa7af48f50c154f0c0b1566946` |
| `build/pdf.worker.min.js` | 1,087,212 | `feabdf309770ed24bba31a5467836cdc8cf639c705af27d52b585b041bb8527b` |
| `web/pdf_viewer.css` | 56,588 | `3aed41dbfb4957d82ff7fa6ffa5b92936a18322b152fb51dee2292c9b7ca8363` |
| `LICENSE` | 10,174 | `0d542e0c8804e39aa7f37eb00da5a762149dc682d7829451287e11b938e94594` |
| `package.json` | 738 | `824d52a1908fa5dcece5a0495146c5b2f19f64cd881f2728901fb5c62606b9ab` |

## Expected loader wiring (browser)

```js
pdfjsLib.GlobalWorkerOptions.workerSrc = '/static/vendor/pdfjs/build/pdf.worker.min.js';
const task = pdfjsLib.getDocument({
  url: `/documents/${encodeURIComponent(docId)}`,
  cMapUrl: '/static/vendor/pdfjs/cmaps/',
  cMapPacked: true,
  standardFontDataUrl: '/static/vendor/pdfjs/standard_fonts/',
});
```

`pdf_geometry.js` (same `static/js/` directory) converts PyMuPDF top-left-origin
bboxes into CSS rectangles for the page viewport; see its JSDoc for the exact
coordinate contract.
