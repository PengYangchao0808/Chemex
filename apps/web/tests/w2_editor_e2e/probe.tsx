/**
 * Chunk-separation probe (not shipped, not a test by itself).
 *
 * It reproduces exactly what the real app does once `main.tsx` passes an
 * `editorSlot`: the entry statically imports React and a *thunk* that only
 * reaches Ketcher through `await import(...)`. Building this file with
 * `probe.vite.config.ts` therefore answers the Wave 2 question "is Indigo out of
 * the first-screen bundle?" before the app wiring lands (see the integration
 * request in `docs/chemex-v2/status/W2-B.md`).
 */
import { createRoot } from 'react-dom/client'

const root = document.getElementById('probe-root')
if (root) {
  createRoot(root).render(
    <button
      type="button"
      onClick={() => {
        void import('../../src/editor/ketcherCanvas').then((module) => module.mountKetcher(root, {
          block: '\n  ChemEx\n\n  0  0  0  0  0  0  0  0  0  0999 V3000\nM  V30 BEGIN CTAB\nM  V30 COUNTS 0 0 0 0 0\nM  V30 END CTAB\nM  END\n',
          staticResourcesUrl: '/ketcher/',
          onReady: () => undefined,
          onError: () => undefined,
        }))
      }}
    >
      open editor
    </button>,
  )
}
