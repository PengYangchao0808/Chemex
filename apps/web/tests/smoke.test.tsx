import { afterEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { ChemexRoot, parseSession } from '../src/main'
import { mountChemex, unmountChemex } from '../src/mount'

/**
 * W0-B gate evidence: the placeholder shell must render without a running
 * local service, must show the reviewer identity when the service answers, and
 * must be embeddable through mountChemex()/unmountChemex().
 */
const SESSION_VALUE = {
  actor: { actor_id: 'local-dev', display_name: 'Local Reviewer' },
  mode: 'local',
  capabilities: {
    workspace_write: true,
    review: true,
    native_clipboard: false,
    ocsr: false,
    export_patch: true,
    publish: true,
  },
}

interface FakeResponse {
  ok: boolean
  status: number
  json: () => Promise<unknown>
}

function okSession(): Promise<FakeResponse> {
  return Promise.resolve({
    ok: true,
    status: 200,
    json: () => Promise.resolve({ ok: true, value: SESSION_VALUE }),
  })
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('ChemEx placeholder shell', () => {
  it('renders the skeleton and reports the session as offline when the service is down', async () => {
    const fetchMock = vi.fn(() => Promise.reject(new Error('connect ECONNREFUSED 127.0.0.1:8765')))
    vi.stubGlobal('fetch', fetchMock)

    render(<ChemexRoot />)

    expect(screen.getByTestId('chemex-root')).toBeInTheDocument()
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('ChemEx v0.2.0')
    expect(screen.getByTestId('chemex-placeholder')).toBeInTheDocument()
    expect(await screen.findByText('Session: offline')).toBeInTheDocument()
    expect(screen.getByTestId('chemex-session')).toHaveAttribute('data-session-status', 'offline')
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/v2/session',
      expect.objectContaining({ headers: { accept: 'application/json' } }),
    )
  })

  it('shows the reviewer identity once /api/v2/session answers', async () => {
    vi.stubGlobal('fetch', vi.fn(okSession))

    render(<ChemexRoot />)

    expect(await screen.findByText('Session: local · Local Reviewer (local-dev)')).toBeInTheDocument()
    expect(screen.getByTestId('chemex-session')).toHaveAttribute('data-session-status', 'ready')
  })

  it('mountChemex() renders into a host container and unmountChemex() tears it down', async () => {
    vi.stubGlobal('fetch', vi.fn(okSession))
    const host = document.createElement('div')
    document.body.append(host)

    const handle = await mountChemex(host)
    expect(handle.container).toBe(host)
    expect(host.querySelector('[data-testid="chemex-root"]')).not.toBeNull()
    await waitFor(() => {
      expect(host.textContent).toContain('Session: local · Local Reviewer')
    })

    unmountChemex()
    await waitFor(() => {
      expect(host.querySelector('[data-testid="chemex-root"]')).toBeNull()
    })
    host.remove()
  })

  it('rejects a malformed session payload instead of trusting the wire', () => {
    expect(parseSession(null)).toBeNull()
    expect(parseSession({ actor: { actor_id: 'x' }, mode: 'local', capabilities: {} })).toBeNull()
    expect(parseSession({ actor: { actor_id: 'x', display_name: 'X' }, mode: 'local' })).toEqual({
      actor: { actor_id: 'x', display_name: 'X' },
      mode: 'local',
      capabilities: {
        workspace_write: false,
        review: false,
        native_clipboard: false,
        ocsr: false,
        export_patch: false,
        publish: false,
      },
    })
  })
})
