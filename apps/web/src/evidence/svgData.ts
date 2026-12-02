/**
 * Inline SVG transport helper.
 *
 * RDKit (W2-A) and the frozen `/chem/render` contract both hand back an SVG
 * *string*. Inserting that string with `dangerouslySetInnerHTML` would let a
 * compromised service inject markup into the workbench, so the figure is carried
 * as an `<img src="data:image/svg+xml;…">` instead: an image document cannot
 * script the host page, and it keeps the figure on its own white background.
 */
export function svgDataUri(svg: string): string {
  return `data:image/svg+xml;utf8,${encodeURIComponent(svg)}`
}
