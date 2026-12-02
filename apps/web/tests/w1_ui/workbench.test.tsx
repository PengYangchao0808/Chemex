/**
 * W1-B navigation gate: L1 -> L2 -> L3 -> L4, URL addressability, filter and
 * view retention, and the scroll position a reviewer returns to.
 *
 * Everything renders against the contract fake, so this file also pins the
 * workbench's dependency injection: the same tree must work with `LocalAdapter`.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { ChemexWorkbench } from '../../src/shell/ChemexWorkbench'
import { resetScrollMemory, resetViewMemory, recallView } from '../../src/shell/scrollMemory'
import { DEMO_PROJECT_ID, FakeAdapter } from './fakeAdapter'

function renderWorkbench(adapter = new FakeAdapter(), hash = '') {
  window.location.hash = hash
  const view = render(<ChemexWorkbench adapter={adapter} />)
  return { adapter, ...view }
}

beforeEach(() => {
  window.location.hash = ''
  window.sessionStorage.clear()
  resetScrollMemory()
  resetViewMemory()
})
afterEach(() => {
  vi.restoreAllMocks()
})

describe('W1-B four-level navigation', () => {
  it('L1 shows projects with counts and links into the paper catalogue', async () => {
    const { adapter } = renderWorkbench()
    expect(screen.getByTestId('chemex-workbench')).toHaveAttribute('data-route', '/')
    const items = await screen.findAllByTestId('project-item')
    expect(items).toHaveLength(2)
    expect(items[0]!.textContent).toContain('6 entries')
    expect(adapter.state.events).toHaveLength(0)

    await userEvent.click(items[0]!)
    await waitFor(() => expect(window.location.hash).toBe(`#/p/${DEMO_PROJECT_ID}`))
    expect(await screen.findByTestId('paper-catalog')).toBeInTheDocument()
  })

  it('L2 filters by journal, year, corresponding author, DOI text and status', async () => {
    renderWorkbench(new FakeAdapter(), `#/p/${DEMO_PROJECT_ID}`)
    await screen.findByTestId('paper-catalog')
    await waitFor(() => expect(screen.getAllByTestId('paper-item')).toHaveLength(3))

    await userEvent.type(screen.getByTestId('filter-journal'), 'organic')
    await waitFor(() => expect(screen.getAllByTestId('paper-item')).toHaveLength(1))
    expect(screen.getByTestId('paper-item')).toHaveAttribute('data-paper-id', 'p07')
    await userEvent.clear(screen.getByTestId('filter-journal'))

    await userEvent.type(screen.getByTestId('filter-year'), '2024')
    await waitFor(() => expect(screen.getAllByTestId('paper-item')).toHaveLength(1))
    expect(screen.getByTestId('paper-item')).toHaveAttribute('data-paper-id', 'p06')
    await userEvent.clear(screen.getByTestId('filter-year'))

    await userEvent.type(screen.getByTestId('filter-author'), 'lovelace')
    await waitFor(() => expect(screen.getAllByTestId('paper-item')).toHaveLength(2))

    await userEvent.clear(screen.getByTestId('filter-author'))
    await userEvent.type(screen.getByTestId('filter-doi'), 'demo.0006')
    await waitFor(() => expect(screen.getAllByTestId('paper-item')).toHaveLength(1))

    await userEvent.clear(screen.getByTestId('filter-doi'))
    await userEvent.selectOptions(screen.getByTestId('filter-status'), 'verified')
    await waitFor(() => expect(screen.getByTestId('paper-empty')).toBeInTheDocument())
    await userEvent.selectOptions(screen.getByTestId('filter-status'), 'pending')
    await waitFor(() => expect(screen.getAllByTestId('paper-item')).toHaveLength(1))
    expect(screen.getByTestId('paper-item')).toHaveAttribute('data-paper-id', 'p05')
  })

  it('L3 toggles thumbnails and compact table while keeping the filtered set', async () => {
    renderWorkbench(new FakeAdapter(), `#/p/${DEMO_PROJECT_ID}/paper/p05`)
    await screen.findByTestId('reaction-catalog')
    await waitFor(() => expect(screen.getAllByTestId('reaction-item')).toHaveLength(6))
    expect(screen.getAllByTestId('reaction-group')).toHaveLength(1) // every p05 entry is ungrouped
    expect(screen.getAllByTestId('thumb-unresolved')).toHaveLength(6) // honest: no molblock

    await userEvent.click(screen.getByTestId('view-table'))
    await waitFor(() => expect(screen.getByTestId('reaction-table')).toBeInTheDocument())
    expect(screen.getAllByTestId('reaction-row')).toHaveLength(6)
    expect(recallView(`reactions:${DEMO_PROJECT_ID}:p05`).mode).toBe('table')

    await userEvent.selectOptions(screen.getByTestId('filter-reaction-status'), 'flagged')
    await waitFor(() => expect(screen.getByTestId('reaction-empty')).toBeInTheDocument())
    await userEvent.selectOptions(screen.getByTestId('filter-reaction-status'), '')
    await waitFor(() => expect(screen.getAllByTestId('reaction-row')).toHaveLength(6))
  })

  it('L4 is URL addressable and a reload restores the same card', async () => {
    const adapter = new FakeAdapter()
    const reactionId = adapter.reactionsOf('p05')[2]!.reaction_id
    const { unmount } = renderWorkbench(
      adapter, `#/p/${DEMO_PROJECT_ID}/paper/p05/r/${encodeURIComponent(reactionId)}`,
    )
    await waitFor(() => expect(screen.getByTestId('deck-entry')).toHaveTextContent('Entry 12'))
    expect(screen.getByTestId('audit-deck')).toHaveAttribute('data-reaction-id', reactionId)
    unmount()

    // Hard refresh: only the URL survives, yet the same card comes back.
    render(<ChemexWorkbench adapter={new FakeAdapter()} />)
    await waitFor(() => expect(screen.getByTestId('deck-entry')).toHaveTextContent('Entry 12'))
  })

  it('keeps grouping, filters and the scroll position when coming back from the deck', async () => {
    const { unmount } = renderWorkbench(new FakeAdapter(), `#/p/${DEMO_PROJECT_ID}/paper/p05`)
    await screen.findByTestId('reaction-catalog')
    await waitFor(() => expect(screen.getAllByTestId('reaction-item')).toHaveLength(6))

    await userEvent.selectOptions(screen.getByTestId('filter-reaction-status'), 'pending')
    const scroll = screen.getByTestId('reaction-scroll')
    scroll.scrollTop = 180

    const firstEntry = screen.getAllByTestId('reaction-item')[0]!
    const href = firstEntry.getAttribute('href')!
    await userEvent.click(firstEntry)
    await waitFor(() => expect(screen.getByTestId('audit-deck')).toBeInTheDocument())

    // Back to L3 (the breadcrumb link is a real anchor with the L3 href).
    act(() => {
      window.location.hash = `#/p/${DEMO_PROJECT_ID}/paper/p05`
    })
    await waitFor(() => expect(screen.getByTestId('reaction-catalog')).toBeInTheDocument())
    await waitFor(() => expect(screen.getByTestId('filter-reaction-status')).toHaveValue('pending'))
    await waitFor(() => expect(screen.getByTestId('reaction-scroll').scrollTop).toBe(180))
    expect(href).toContain('/r/')
    unmount()
  })

  it('breadcrumbs walk back up one level at a time', async () => {
    const adapter = new FakeAdapter()
    const reactionId = adapter.reactionsOf('p05')[0]!.reaction_id
    renderWorkbench(adapter, `#/p/${DEMO_PROJECT_ID}/paper/p05/r/${encodeURIComponent(reactionId)}`)
    await waitFor(() => expect(screen.getByTestId('audit-deck')).toBeInTheDocument())

    const crumbs = screen.getByTestId('cx-breadcrumbs')
    const links = within(crumbs).getAllByRole('link')
    expect(links.map((link) => link.getAttribute('href'))).toEqual([
      '#/',
      `#/p/${DEMO_PROJECT_ID}`,
      `#/p/${DEMO_PROJECT_ID}/paper/p05`,
    ])

    await userEvent.click(links[2]!)
    await waitFor(() => expect(screen.getByTestId('reaction-catalog')).toBeInTheDocument())
  })

  it('renders a stable session line from the injected adapter', async () => {
    renderWorkbench()
    const session = await screen.findByTestId('workbench-session')
    await waitFor(() => expect(session).toHaveAttribute('data-session-status', 'ready'))
    expect(session.textContent).toContain('local · Local Reviewer')
  })
})
