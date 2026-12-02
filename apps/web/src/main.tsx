/**
 * main.tsx — browser entry of the ChemEx v0.2.0 review workbench.
 *
 * Two consumers import this module:
 *  - the standalone page (index.html -> #root, auto-mounted at the bottom), and
 *  - apps/web/src/mount.tsx (host embedding through `renderChemex`).
 *
 * W1-B landed the real four-level shell (`ProjectCatalog -> PaperCatalog ->
 * ReactionCatalog -> AuditDeck`). This file no longer renders a placeholder: it
 * owns the two things the shell must NOT own — the session *contract* (fetch +
 * validate `GET /api/v2/session`, degrade to `offline` instead of throwing) and
 * the concrete `LocalAdapter` instance handed to the shell.
 *
 * The session hook and the wire-payload validator stay exported because the
 * workbench, the tests and host integrators all reuse them; the shell renders
 * its own header, so there is exactly one <h1> on the page.
 */
import { StrictMode, useEffect, useMemo, useState } from 'react'
import { flushSync } from 'react-dom'
import { createRoot, type Root } from 'react-dom/client'

import type { DataAdapter } from '../../../contracts/v2/api'
import { LocalAdapter } from './adapters/local/LocalAdapter'
import { CloudAdapter } from './adapters/cloud/CloudAdapter'
import { CloudWorkbench } from './collaboration/CloudWorkbench'
import { createStructureEditorSlot } from './editor/editorSlot'
import { ChemexWorkbench } from './shell/ChemexWorkbench'

/** Capability flags of the local/public session (D: `Session.capabilities`). */
export interface SessionCapabilities {
  workspace_write: boolean
  review: boolean
  native_clipboard: boolean
  ocsr: boolean
  export_patch: boolean
  publish: boolean
}

/** Reviewer identity injected by the local service or Cloudflare Access. */
export interface SessionActor {
  actor_id: string
  display_name: string
}

/** `GET /api/v2/session` value. */
export interface SessionInfo {
  actor: SessionActor
  mode: string
  capabilities: SessionCapabilities
}

/** Discriminated state of the Session line. */
export type SessionState =
  | { status: 'loading' }
  | { status: 'ready'; session: SessionInfo }
  | { status: 'offline'; reason: string }

/** Props accepted by the root component (and forwarded by `mountChemex`). */
export interface ChemexRootProps {
  /** Override the session endpoint, e.g. when embedded behind another origin. */
  sessionEndpoint?: string
}

export const DEFAULT_SESSION_ENDPOINT = '/api/v2/session'

const CAPABILITY_KEYS = [
  'workspace_write',
  'review',
  'native_clipboard',
  'ocsr',
  'export_patch',
  'publish',
] as const

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

/**
 * Validate the wire payload instead of trusting it: the shell must never crash
 * on a malformed or partially deployed service.
 */
export function parseSession(value: unknown): SessionInfo | null {
  if (!isRecord(value)) return null
  const actor = value['actor']
  if (!isRecord(actor)) return null
  const actorId = actor['actor_id']
  const displayName = actor['display_name']
  if (typeof actorId !== 'string' || typeof displayName !== 'string') return null
  const mode = value['mode']
  if (typeof mode !== 'string') return null
  const rawCapabilities = value['capabilities']
  const capabilities = isRecord(rawCapabilities) ? rawCapabilities : {}
  const flags = {} as SessionCapabilities
  for (const key of CAPABILITY_KEYS) flags[key] = capabilities[key] === true
  return { actor: { actor_id: actorId, display_name: displayName }, mode, capabilities: flags }
}

/** Fetch the session once per endpoint; `offline` on any failure. */
export function useSession(endpoint: string = DEFAULT_SESSION_ENDPOINT): SessionState {
  const [state, setState] = useState<SessionState>({ status: 'loading' })

  useEffect(() => {
    let cancelled = false
    const settle = (next: SessionState): void => {
      if (!cancelled) setState(next)
    }
    const fail = (reason: string): void => settle({ status: 'offline', reason })

    if (typeof fetch !== 'function') {
      fail('fetch is unavailable in this host')
      return () => {
        cancelled = true
      }
    }

    void (async () => {
      try {
        const response = await fetch(endpoint, { headers: { accept: 'application/json' } })
        if (!response.ok) {
          fail(`HTTP ${response.status}`)
          return
        }
        const body: unknown = await response.json()
        const envelope = isRecord(body) ? body : {}
        const session = envelope['ok'] === true ? parseSession(envelope['value']) : null
        if (!session) {
          fail('malformed /api/v2/session response')
          return
        }
        settle({ status: 'ready', session })
      } catch (error) {
        fail(error instanceof Error ? error.message : String(error))
      }
    })()

    return () => {
      cancelled = true
    }
  }, [endpoint])

  return state
}

/**
 * Build the adapter per mount rather than at module scope.
 *
 * `LocalAdapter` captures its `fetch` implementation at construction time, so a
 * module-level singleton would pin whatever `fetch` existed when the module was
 * first imported — wrong under tests that stub `fetch` per case, and wrong if a
 * host swaps in an instrumented fetch later. The adapter holds no state, so
 * constructing one per mount costs nothing.
 */
function createAdapter(mode: string): DataAdapter {
  return mode === 'cloud'
    ? new CloudAdapter({ baseUrl: '/api/v2' })
    : new LocalAdapter({ baseUrl: '/api/v2' })
}

/** Element wrapper keeps the stable `chemex-root` id used by hosts and e2e. */
export function ChemexRoot({ sessionEndpoint = DEFAULT_SESSION_ENDPOINT }: ChemexRootProps) {
  const session = useSession(sessionEndpoint)
  const mode = session.status === 'ready' && session.session.mode === 'cloud' ? 'cloud' : 'local'
  const adapter = useMemo(() => createAdapter(mode), [mode])
  // The local workbench gets the same real Ketcher slot the cloud one builds
  // internally: every structure edit goes through the deck's `edit` command
  // (claim + expected_version + client_op_id), never a private write path.
  const localEditor = useMemo(
    () => (mode === 'cloud' ? null : createStructureEditorSlot({
      adapter: adapter as LocalAdapter,
      draftStorage: typeof window === 'undefined' ? null : window.sessionStorage,
    })),
    [adapter, mode],
  )
  return (
    <div data-testid="chemex-root" data-chemex-version="0.2.0" data-chemex-mode={mode}>
      {mode === 'cloud' ? (
        <CloudWorkbench adapter={adapter as CloudAdapter} title="ChemEx v0.2.0 · public review" />
      ) : (
        <ChemexWorkbench adapter={adapter} editorSlot={localEditor?.editorSlot} title="ChemEx v0.2.0" />
      )}
    </div>
  )
}

/** One React root per container, so re-mounting never leaks a stale root. */
const roots = new WeakMap<HTMLElement, Root>()

/** Render the shell into `container` and return the React root (embedding API). */
export function renderChemex(container: HTMLElement, props: ChemexRootProps = {}): Root {
  const previous = roots.get(container)
  if (previous) {
    roots.delete(container)
    previous.unmount()
  }
  const root = createRoot(container)
  roots.set(container, root)
  // flushSync makes the mount contract honest: `await mountChemex(...)` resolving
  // means the panel is already in the DOM. A plain root.render() only *schedules*
  // work, so a host that mounts and immediately measures/focuses would race React.
  flushSync(() => {
    root.render(
      <StrictMode>
        <ChemexRoot {...props} />
      </StrictMode>,
    )
  })
  return root
}

/** Unmount the root owned by `container`, if any. */
export function unmountChemexFrom(container: HTMLElement): void {
  const root = roots.get(container)
  if (!root) return
  roots.delete(container)
  root.unmount()
}

// Standalone page entry: index.html provides exactly one #root element. Hosts
// that embed the shell render into their own container through mountChemex().
if (typeof document !== 'undefined') {
  const pageRoot = document.getElementById('root')
  if (pageRoot) renderChemex(pageRoot)
}

export default ChemexRoot
