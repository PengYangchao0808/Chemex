/**
 * Playwright harness for the public workbench (W3-B e2e).
 *
 * The spec starts a contract-level `/api/v2` stub (same one the vitest suite uses)
 * and serves this page through a Vite dev server, so the browser gets the real
 * React tree, the real CSS and a real `CloudAdapter` talking HTTP to the stub.
 *
 * The one substitution is `/live`: the stub does not upgrade WebSockets, so the
 * harness injects a dormant socket (it opens nothing and never emits). That is
 * declared in `W3-B.md`; the reconnect/resume ladder is covered by the injected
 * socket tests in `tests/w3_cloud/live.test.ts` instead of being faked here.
 */
import { flushSync } from 'react-dom'
import { createRoot } from 'react-dom/client'

import { CloudAdapter } from '../../src/adapters/cloud/CloudAdapter'
import type { LiveSocketLike } from '../../src/adapters/cloud/live'
import { CloudWorkbench } from '../../src/collaboration/CloudWorkbench'

export interface CloudHarnessBridge {
  adapter: CloudAdapter
  actor: string
  /** Every `submit` this page sent, so the spec can count decisions per context. */
  submits: { reactionId: string; clientOpId: string; expectedVersion: number }[]
  setActor(actor: string): void
}

declare global {
  interface Window {
    __W3B__: CloudHarnessBridge
  }
}

const params = new URLSearchParams(window.location.search)
const baseUrl = params.get('api') ?? '/api/v2'

function dormantSocket(): LiveSocketLike {
  return {
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
    close: () => undefined,
  }
}

function makeAdapter(actor: string): CloudAdapter {
  const fetchImpl: typeof fetch = (input, init) => {
    const headers = new Headers(init?.headers)
    headers.set('x-chemex-actor', actor)
    return fetch(input as RequestInfo, { ...init, headers })
  }
  return new CloudAdapter({
    baseUrl,
    fetchImpl,
    webSocketFactory: dormantSocket,
    // A downloading anchor is unnecessary here; the spec asserts the summary text.
    downloadEnvironment: {
      createObjectURL: () => 'blob:e2e',
      revokeObjectURL: () => undefined,
      openAnchor: () => undefined,
    },
  })
}

const submits: CloudHarnessBridge['submits'] = []

/** Record every decision the page sends, then run the real submit. */
function instrument(target: CloudAdapter): CloudAdapter {
  const bound = target.submit.bind(target)
  target.submit = async (command) => {
    submits.push({
      reactionId: command.reaction_id,
      clientOpId: command.client_op_id,
      expectedVersion: command.expected_version,
    })
    return bound(command)
  }
  return target
}

let actor = params.get('actor') ?? 'cloud-reviewer-a'
let adapter = instrument(makeAdapter(actor))

const container = document.getElementById('root')
if (!container) throw new Error('harness.html is missing #root')
const root = createRoot(container)

function mount(): void {
  flushSync(() => {
    root.render(<CloudWorkbench key={actor} adapter={adapter} title={`ChemEx · ${actor}`} />)
  })
}

window.__W3B__ = {
  adapter,
  actor,
  submits,
  setActor(next: string) {
    actor = next
    adapter = instrument(makeAdapter(next))
    window.__W3B__.adapter = adapter
    window.__W3B__.actor = next
    mount()
  },
}

mount()
