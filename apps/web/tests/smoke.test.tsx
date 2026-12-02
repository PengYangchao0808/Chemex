import { afterEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { ChemexRoot, parseSession } from '../src/main'
import { mountChemex, unmountChemex } from '../src/mount'

/**
 * Shell smoke gate.
 *
 * Originally W0-B evidence for the placeholder skeleton; after W1-B landed the
 * real four-level workbench this asserts the same contract at the new shape:
 * the shell renders without a running local service, shows the reviewer
 * identity when `/api/v2/session` answers, and stays embeddable through
 * mountChemex()/unmountChemex().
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

function envelope(value: unknown): Promise<FakeResponse> {
  return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ ok: true, value }) })
}

const EMPTY_PAGE = { items: [], next_cursor: null }

/** Routes by path so the workbench gets a valid Page where a Page is expected. */
function routedFetch(): ReturnType<typeof vi.fn> {
  return vi.fn((input: unknown) => {
    const url = typeof input === 'string' ? input : String(input)
    if (url.includes('/session')) return envelope(SESSION_VALUE)
    return envelope(EMPTY_PAGE)
  })
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('ChemEx shell', () => {
  it('renders the workbench and degrades to offline when the service is down', async () => {
    const fetchMock = vi.fn(() => Promise.reject(new Error('connect ECONNREFUSED 127.0.0.1:8765')))
    vi.stubGlobal('fetch', fetchMock)

    render(<ChemexRoot />)

    expect(screen.getByTestId('chemex-root')).toBeInTheDocument()
    expect(screen.getByTestId('chemex-workbench')).toBeInTheDocument()
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('ChemEx v0.2.0')
    await waitFor(() => {
      expect(screen.getByTestId('workbench-session')).toHaveAttribute('data-session-status', 'error')
    })
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/v2/session',
      expect.objectContaining({ headers: { accept: 'application/json' } }),
    )
  })

  it('shows the reviewer identity once /api/v2/session answers', async () => {
    vi.stubGlobal('fetch', routedFetch())

    render(<ChemexRoot />)

    expect(await screen.findByText('Session: local · Local Reviewer (local-dev)')).toBeInTheDocument()
    expect(screen.getByTestId('workbench-session')).toHaveAttribute('data-session-status', 'ready')
  })

  it('assembles the real CloudWorkbench only when the session declares cloud mode', async () => {
    vi.stubGlobal('fetch', vi.fn((input: unknown) => {
      const url = typeof input === 'string' ? input : String(input)
      if (url.includes('/session')) return envelope({ ...SESSION_VALUE, mode: 'cloud' })
      return envelope(EMPTY_PAGE)
    }))

    render(<ChemexRoot />)

    expect(await screen.findByTestId('cloud-workbench')).toBeInTheDocument()
    expect(screen.getByTestId('chemex-root')).toHaveAttribute('data-chemex-mode', 'cloud')
    expect(screen.getByTestId('chemex-workbench')).toBeInTheDocument()
  })

  it('mountChemex() renders into a host container and unmountChemex() tears it down', async () => {
    vi.stubGlobal('fetch', routedFetch())
    const host = document.createElement('div')
    document.body.append(host)

    const handle = await mountChemex(host)
    expect(handle.container).toBe(host)
    // flushSync in renderChemex means the panel is already mounted here.
    expect(host.querySelector('[data-testid="chemex-root"]')).not.toBeNull()
    expect(host.querySelector('[data-testid="chemex-workbench"]')).not.toBeNull()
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
