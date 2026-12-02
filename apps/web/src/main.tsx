/**
 * main.tsx — browser entry of the ChemEx v0.2.0 review workbench.
 *
 * W0-B scope: this file only proves the shell boots. It renders a placeholder
 * skeleton (title, one Session line, a stable `data-testid="chemex-root"`).
 * The real ProjectCatalog -> PaperCatalog -> ReactionCatalog -> AuditDeck UI is
 * owned by W1-B and will replace <ChemexRoot>'s body.
 *
 * Two consumers import this module:
 *  - the standalone page (index.html -> #root, auto-mounted at the bottom), and
 *  - apps/web/src/mount.tsx (host embedding through `renderChemex`).
 *
 * The Session line reads `GET /api/v2/session` through the Vite same-origin
 * proxy (see vite.config.ts) and degrades to `offline` instead of throwing, so
 * the shell stays usable when the local FastAPI service is not running.
 */
import { StrictMode, useEffect, useState } from 'react'
import { flushSync } from 'react-dom'
import { createRoot, type Root } from 'react-dom/client'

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

function sessionLabel(state: SessionState): string {
  if (state.status === 'loading') return 'Session: connecting…'
  if (state.status === 'offline') return 'Session: offline'
  const { actor, mode } = state.session
  return `Session: ${mode} · ${actor.display_name} (${actor.actor_id})`
}

const pageStyle = {
  fontFamily: 'system-ui, -apple-system, "Segoe UI", Roboto, sans-serif',
  margin: 0,
  padding: '2rem',
  color: '#1f2328',
  background: '#f6f8fa',
  minHeight: '100vh',
  boxSizing: 'border-box',
} as const

const headerStyle = {
  display: 'flex',
  flexWrap: 'wrap',
  alignItems: 'baseline',
  gap: '0.75rem',
} as const

const titleStyle = { fontSize: '1.5rem', fontWeight: 600, margin: 0 } as const

const sessionStyle = { margin: 0, fontSize: '0.875rem', color: '#57606a' } as const

const panelStyle = {
  marginTop: '1.5rem',
  padding: '1.25rem',
  border: '1px solid #d0d7de',
  borderRadius: '8px',
  background: '#ffffff',
  fontSize: '0.9375rem',
  lineHeight: 1.5,
} as const

/**
 * Placeholder shell. W1-B replaces the panel body with the audit deck; the
 * outer element and its test id stay stable for host embedding and e2e.
 */
export function ChemexRoot({ sessionEndpoint = DEFAULT_SESSION_ENDPOINT }: ChemexRootProps) {
  const session = useSession(sessionEndpoint)
  return (
    <main data-testid="chemex-root" data-chemex-version="0.2.0" style={pageStyle}>
      <header style={headerStyle}>
        <h1 style={titleStyle}>ChemEx v0.2.0</h1>
        <p data-testid="chemex-session" data-session-status={session.status} style={sessionStyle}>
          {sessionLabel(session)}
        </p>
      </header>
      <section data-testid="chemex-placeholder" style={panelStyle}>
        <p style={{ margin: 0 }}>Audit workbench scaffold (wave 0). Project → paper → reaction decks land in W1-B.</p>
        <p style={{ margin: '0.5rem 0 0', color: '#57606a' }}>
          Local service: http://127.0.0.1:8765 — same-origin proxy at /api and /ws.
        </p>
      </section>
    </main>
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
