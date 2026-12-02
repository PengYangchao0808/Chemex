/**
 * Test double for the lazily loaded Ketcher canvas.
 *
 * jsdom has no layout engine, no canvas and no WebAssembly worker, so the real
 * editor cannot mount there — exactly the reason W1-B put the editor behind an
 * injected slot. The fake reproduces the *contract* the dialog depends on
 * (`getMolfile('v3000')`, `setMolecule`, `getSmiles`) using a plain textarea, so
 * the tests exercise the real dialog code path: read the block out of the
 * "canvas", post it to `/chem/parse`, build the edit, hand it to the submit
 * channel.
 *
 * It is deliberately dumb: it does not do chemistry. The genuine V2000→V3000
 * round-trip through Indigo is asserted in the Chromium e2e spec
 * (`tests/w2_editor_e2e/ketcher.spec.ts`), which runs the real WASM build.
 */
import type { KetcherApi, KetcherHandle, KetcherLoader } from '../../src/editor/types'

export interface FakeKetcher {
  load: KetcherLoader
  mounts: number
  destroys: number
  /** Molblock currently in the fake canvas (as the reviewer left it). */
  currentBlock(): string | null
  /** Simulates the reviewer drawing something. */
  setBlock(block: string): void
  /** Makes the next mount fail, for the "editor could not load" path. */
  failNextMount(message: string): void
  /** Forces `getMolfile` to reject, for the "save failed" path. */
  failNextGetMolfile(message: string): void
}

export function createFakeKetcher(initial: { block: string }): FakeKetcher {
  let block: string | null = initial.block
  let pendingMountError: string | null = null
  let pendingMolfileError: string | null = null
  const state = {
    mounts: 0,
    destroys: 0,
  }

  const fake: FakeKetcher = {
    get mounts() {
      return state.mounts
    },
    get destroys() {
      return state.destroys
    },
    load: async (host, options): Promise<KetcherHandle> => {
      state.mounts += 1
      if (pendingMountError !== null) {
        const message = pendingMountError
        pendingMountError = null
        throw new Error(message)
      }
      const canvas = host.ownerDocument.createElement('textarea')
      canvas.dataset['testid'] = 'fake-ketcher-canvas'
      canvas.setAttribute('aria-label', 'fake structure canvas')
      canvas.value = block ?? ''
      canvas.addEventListener('input', () => {
        block = canvas.value
      })
      host.append(canvas)

      const api: KetcherApi = {
        setMolecule: async (structure: string) => {
          block = structure
          canvas.value = structure
        },
        getMolfile: async (version) => {
          if (pendingMolfileError !== null) {
            const message = pendingMolfileError
            pendingMolfileError = null
            throw new Error(message)
          }
          expectVersion(version)
          return block ?? ''
        },
        getSmiles: async () => block ?? '',
      }
      const handle: KetcherHandle = {
        destroy: () => {
          state.destroys += 1
          canvas.remove()
        },
      }
      // Ketcher calls `onInit` asynchronously after the first render.
      queueMicrotask(() => options.onReady(api))
      return handle
    },
    currentBlock: () => block,
    setBlock: (next: string) => {
      block = next
    },
    failNextMount: (message: string) => {
      pendingMountError = message
    },
    failNextGetMolfile: (message: string) => {
      pendingMolfileError = message
    },
  }
  return fake
}

function expectVersion(version: string): void {
  if (version !== 'v3000') throw new Error(`fake Ketcher only saves V3000, got ${version}`)
}
