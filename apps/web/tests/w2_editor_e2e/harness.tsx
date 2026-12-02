/**
 * Chromium harness for the W2-B gate: the *real* deck, the *real* Ketcher build
 * (Indigo WASM) and the real submit seam, in one page.
 *
 * jsdom cannot run the editor (no layout, no WASM worker), so `dialog.test.tsx`
 * uses a contract fake. This page is what proves the production path actually
 * boots: the chunk loads lazily, Indigo initialises, `setMolecule` accepts a
 * molblock and `getMolfile('v3000')`/`getSmiles()` answer.
 *
 * It is built by `build-e2e.mjs` into `.e2e-dist/` and served by the spec, so the
 * assertions run against real emitted chunks — worker and WASM included — rather
 * than a dev-server special case.
 */
import { createRoot } from 'react-dom/client'
import { AuditDeck } from '../../src/deck/AuditDeck'
import { createStructureEditorSlot } from '../../src/editor/editorSlot'
import { activeKeyboardScopes } from '../../src/editor/keyboardScope'
import type { KetcherApi, KetcherLoader } from '../../src/editor/types'
import { createFakeParse } from '../w2_editor/fakeParse'
import {
  DEMO_PROJECT_ID, FakeAdapter, restoreFakeState, serializeFakeState,
} from '../w1_ui/fakeAdapter'

export interface HarnessProbe {
  ready: boolean
  ketcherApi: KetcherApi | null
  submits: number
  lastSubmission: unknown
  /** Live count of modal keyboard scopes (0 once every dialog is closed). */
  keyboardScopes: () => number
  adapter: FakeAdapter
}

declare global {
  interface Window {
    __chemexHarness?: HarnessProbe
  }
}

const adapter = new FakeAdapter({
  state: restoreFakeState(window.sessionStorage.getItem('chemex.e2e.fake-state')),
})
const firstReaction = adapter.reactionsOf('p05')[0]
if (!firstReaction) throw new Error('harness: the W1-B fixture has no p05 reactions')

const probe: HarnessProbe = {
  ready: false,
  ketcherApi: null,
  submits: 0,
  lastSubmission: null,
  keyboardScopes: () => activeKeyboardScopes(),
  adapter,
}
window.__chemexHarness = probe

const submit = adapter.submit.bind(adapter)
adapter.submit = async (command) => {
  probe.submits += 1
  probe.lastSubmission = command
  const ack = await submit(command)
  window.sessionStorage.setItem('chemex.e2e.fake-state', serializeFakeState(adapter.state))
  return ack
}

/**
 * Injected loader: identical to the dialog's default (`import('./ketcherCanvas')`)
 * except that it records the Ketcher API on the probe so the spec can drive
 * `setMolecule`/`getMolfile`/`getSmiles` directly for the round-trip assertion.
 */
const loadKetcher: KetcherLoader = async (host, options) => {
  const module = await import('../../src/editor/ketcherCanvas')
  return module.mountKetcher(host, {
    ...options,
    onReady: (api) => {
      probe.ketcherApi = api
      probe.ready = true
      options.onReady(api)
    },
  })
}

const controller = createStructureEditorSlot({
  adapter: { parseStructure: createFakeParse().parse, render: adapter.render.bind(adapter) },
  // No host override: saving must traverse AuditDeck.dispatchCommand.
  loadKetcher,
  draftStorage: null,
})

const host = document.getElementById('harness')
if (!host) throw new Error('harness: missing #harness')
createRoot(host).render(
  <AuditDeck
    adapter={adapter}
    projectId={DEMO_PROJECT_ID}
    paperId="p05"
    reactionId={firstReaction.reaction_id}
    editorSlot={controller.editorSlot}
    claimHeartbeatMs={60_000}
    draftStorage={null}
    onExit={() => undefined}
  />,
)


