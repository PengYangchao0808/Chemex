/**
 * Ketcher's ESM build leaks one CommonJS call into the browser.
 *
 * `ketcher-core/dist/application/render/raphael-ext.modern.js` starts with
 *
 *     const raphaelModule = typeof window === 'undefined' ? undefined : require('raphael')
 *
 * which is fine for webpack (its runtime defines `require`) and fatal under Vite:
 * the browser has no `require`, the module throws `require is not defined` while
 * the lazy chunk is evaluated, and the editor never appears. Ketcher *does* need
 * the real Raphael (it is the SVG renderer behind `RaphaelRender`), so returning
 * `undefined` is not an option.
 *
 * We therefore install a one-entry CommonJS bridge on `globalThis` from a module
 * that is evaluated *before* `ketcher-react` (see the import order in
 * `ketcherCanvas.tsx`). Any other module id is a hard error rather than a silent
 * `undefined`, so a future Ketcher release that needs another dependency fails
 * loudly during the Wave gate instead of rendering a blank canvas.
 *
 * This file is only reachable through the lazy Ketcher chunk: it never affects
 * the first-screen bundle.
 */
import raphael from 'raphael'

type RequireFn = (id: string) => unknown

const bridge: RequireFn = (id: string): unknown => {
  if (id === 'raphael') return raphael
  throw new Error(`chemex structure editor: unexpected require("${id}") from the Ketcher bundle`)
}

// Narrow through `unknown`: once @types/node is in the program, `globalThis`
// already declares a Node `require` (with cache/extensions/main/resolve), and an
// intersection with our one-argument bridge would be unsatisfiable. The browser
// really has no Node `require`, so re-typing the slot is the honest move.
const globalWithRequire = globalThis as unknown as { require?: RequireFn }
if (typeof globalWithRequire.require !== 'function') {
  globalWithRequire.require = bridge
}

export { bridge as ketcherCommonJsBridge }
