/**
 * W1-B deck gate (jsdom).
 *
 * Covers the behaviours that do not need a layout engine:
 *  - the card renders entry / status / abnormalities / white scheme / fields /
 *    evidence with the three frozen anchor states;
 *  - keyboard and button reach the adapter through one `dispatchCommand`, one
 *    `client_op_id` per user action;
 *  - nothing advances before the ACK, failures keep the draft, retries reuse the
 *    `client_op_id`;
 *  - skip and J/K never write;
 *  - an open modal or a note input cannot decide an entry;
 *  - undo is a compensating event that survives a reload.
 * Real 600/768/900 px overflow and the drag gesture are asserted in
 * `tests/w1_e2e` (jsdom has no layout engine and no pointer pipeline).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { AuditDeck } from '../../src/deck/AuditDeck'
import {
  DEMO_PROJECT_ID, FakeAdapter, restoreFakeState, serializeFakeState,
} from './fakeAdapter'

const PAPER_ID = 'p05'

function p05EntryIds(adapter: FakeAdapter): string[] {
  return adapter.reactionsOf(PAPER_ID).map((reaction) => reaction.reaction_id)
}

function renderDeck(adapter = new FakeAdapter(), reactionId?: string) {
  const first = reactionId ?? p05EntryIds(adapter)[0]!
  const onExit = vi.fn()
  const submitSpy = vi.spyOn(adapter, 'submit')
  const view = render(
    <AuditDeck
      adapter={adapter}
      projectId={DEMO_PROJECT_ID}
      paperId={PAPER_ID}
      reactionId={first}
      onExit={onExit}
      claimHeartbeatMs={60_000}
      draftStorage={window.sessionStorage}
      actorId="local-dev"
    />,
  )
  return { adapter, onExit, submitSpy, first, ...view }
}

/** Wait until the lease is held (the decision bar stops saying "acquiring"). */
async function waitForLease(): Promise<void> {
  await waitFor(() => expect(screen.queryByTestId('deck-claiming')).toBeNull())
  const verify = screen.getByTestId('deck-verify')
  await waitFor(() => expect(verify).toBeEnabled())
}

async function resolveAllChecks(): Promise<void> {
  for (const key of ['structures', 'conditions', 'outcomes', 'provenance']) {
    await userEvent.selectOptions(screen.getByTestId(`check-result-${key}`), 'matched')
    await userEvent.selectOptions(screen.getByTestId(`check-evidence-${key}`), ['ev_row13'])
  }
  ;(document.activeElement as HTMLElement | null)?.blur()
}

beforeEach(() => {
  window.sessionStorage.clear()
  window.location.hash = ''
})
afterEach(() => {
  vi.restoreAllMocks()
})

describe('W1-B audit deck', () => {
  it('renders entry, status, abnormality count, white scheme surface, fields and evidence', async () => {
    const { adapter } = renderDeck()
    await waitForLease()

    expect(screen.getByTestId('deck-entry')).toHaveTextContent('Entry 10')
    expect(screen.getByTestId('deck-status-head')).toHaveAttribute('data-status', 'pending')
    expect(screen.getByTestId('deck-abnormal')).toHaveTextContent('5 abnormalities')
    expect(window.getComputedStyle(screen.getByTestId('deck-figure-white')).backgroundColor).toBe('rgb(255, 255, 255)')
    expect(screen.getByTestId('fields-panel')).toBeInTheDocument()
    expect(screen.getByTestId('evidence-panel')).toBeInTheDocument()
    expect(screen.getByTestId('field-temperature')).toHaveTextContent('145')
    expect(screen.getByTestId('field-time')).toHaveTextContent('10 h')
    expect(screen.getByTestId('field-outcome-out_10')).toHaveTextContent('n.r.')

    // p05 is a workbook migration: the anchor is a seed row and states so.
    const evidenceItems = screen.getAllByTestId('evidence-item')
    expect(evidenceItems).toHaveLength(1)
    expect(evidenceItems[0]).toHaveAttribute('data-evidence-state', 'seed_row')
    expect(screen.getByTestId('evidence-quote').textContent).toContain('B13=10')
    // No structure in the frozen p05 package: the card says so instead of drawing one.
    expect(screen.getByTestId('figure-unresolved')).toBeInTheDocument()
    expect(adapter.state.reactions[adapter.reactionsOf(PAPER_ID)[0]!.reaction_id]!.status).toBe('pending')
  })

  it('shows a white rendered scheme for a resolved fixture and a page anchor', async () => {
    const adapter = new FakeAdapter()
    const stereo = adapter.reactionsOf('paper_stereo_demo')[0]!
    render(
      <AuditDeck
        adapter={adapter}
        projectId={stereo.project_id}
        paperId="paper_stereo_demo"
        reactionId={stereo.reaction_id}
        onExit={vi.fn()}
        claimHeartbeatMs={60_000}
        draftStorage={window.sessionStorage}
      />,
    )
    await waitForLease()
    const image = await screen.findByTestId('depiction-svg')
    expect(image.getAttribute('src')).toMatch(/^data:image\/svg\+xml/)
    expect(screen.getByTestId('evidence-item')).toHaveAttribute('data-evidence-state', 'page')
    // Main/SI switch and in-card context page live inside the card.
    expect(screen.getByTestId('source-main')).toBeInTheDocument()
    await userEvent.click(screen.getByTestId('context-toggle'))
    expect(await screen.findByTestId('context-image')).toBeInTheDocument()
  })

  it('routes depiction pose changes through edit with expected_version', async () => {
    const adapter = new FakeAdapter()
    const stereo = adapter.reactionsOf('paper_stereo_demo')[0]!
    const submitSpy = vi.spyOn(adapter, 'submit')
    render(
      <AuditDeck
        adapter={adapter} projectId={stereo.project_id} paperId="paper_stereo_demo"
        reactionId={stereo.reaction_id} onExit={vi.fn()} claimHeartbeatMs={60_000}
        draftStorage={window.sessionStorage}
      />,
    )
    await waitForLease()
    await screen.findByTestId('depiction-svg')
    await userEvent.click(screen.getByTestId('pose-rotate'))
    await waitFor(() => expect(submitSpy).toHaveBeenCalledTimes(1))
    const command = submitSpy.mock.calls[0]![0]
    expect(command.expected_version).toBe(1)
    expect(command.operation).toMatchObject({ kind: 'edit', changes: [{ kind: 'pose' }] })
    await waitFor(() => expect(adapter.state.reactions[stereo.reaction_id]!.version).toBe(2))
    expect(adapter.state.reactions[stereo.reaction_id]!.status).toBe(stereo.status)
  })

  it('verifies from the keyboard with exactly one command', async () => {
    const { adapter, submitSpy, first } = renderDeck()
    await waitForLease()
    await resolveAllChecks()
    await userEvent.keyboard('d')
    await waitFor(() => expect(submitSpy).toHaveBeenCalledTimes(1))
    const command = submitSpy.mock.calls[0]![0]
    expect(command.reaction_id).toBe(first)
    expect(command.client_op_id).toMatch(/^op_/)
    expect(command.expected_version).toBe(1)
    expect(command.operation.kind).toBe('verify')
    // One user action, one command: pressing D again while the ACK is in flight
    // must not queue a second decision.
    await waitFor(() => expect(adapter.state.reactions[first]!.status).toBe('verified'))
    expect(new Set(submitSpy.mock.calls.map((call) => call[0].client_op_id)).size).toBe(1)
  })

  it('button and keyboard paths produce the same command shape', async () => {
    const first = renderDeck()
    await waitForLease()
    await resolveAllChecks()
    await userEvent.click(screen.getByTestId('deck-verify'))
    await waitFor(() => expect(first.submitSpy).toHaveBeenCalledTimes(1))
    const viaButton = first.submitSpy.mock.calls[0]![0]
    first.unmount()

    const second = renderDeck()
    await waitForLease()
    await resolveAllChecks()
    await userEvent.keyboard('d')
    await waitFor(() => expect(second.submitSpy).toHaveBeenCalledTimes(1))
    const viaKey = second.submitSpy.mock.calls[0]![0]

    expect(viaKey.operation).toEqual(viaButton.operation)
    expect(viaKey.expected_version).toBe(viaButton.expected_version)
    expect(viaKey.reaction_id).toBe(viaButton.reaction_id)
    expect(viaKey.client_op_id).toMatch(/^op_/) // one id per action, not per input path
  })

  it('does not advance before the ACK and ignores a second decision meanwhile', async () => {
    const adapter = new FakeAdapter()
    const original = adapter.submit.bind(adapter)
    const gateSignal = { release: (): void => undefined }
    const gate = new Promise<void>((resolve) => {
      gateSignal.release = () => resolve()
    })
    const submitSpy = vi.spyOn(adapter, 'submit').mockImplementation(async (command) => {
      await gate
      return original(command)
    })
    const onExit = vi.fn()
    const reactionId = adapter.reactionsOf(PAPER_ID)[0]!.reaction_id
    render(
      <AuditDeck
        adapter={adapter} projectId={DEMO_PROJECT_ID} paperId={PAPER_ID} reactionId={reactionId}
        onExit={onExit} claimHeartbeatMs={60_000} draftStorage={window.sessionStorage}
      />,
    )
    await waitForLease()
    await resolveAllChecks()
    await userEvent.keyboard('d')
    await waitFor(() => expect(screen.getByTestId('deck-pending')).toBeInTheDocument())
    expect(onExit).not.toHaveBeenCalled()
    await userEvent.keyboard('d')
    await userEvent.click(screen.getByTestId('deck-verify'))
    expect(submitSpy).toHaveBeenCalledTimes(1)
    gateSignal.release()
    await waitFor(() => expect(onExit).toHaveBeenCalledTimes(1))
  })

  it('keeps the draft on a version conflict, shows why, and retries with the same client_op_id', async () => {
    const { adapter, submitSpy, onExit, first } = renderDeck()
    await waitForLease()
    adapter.failNext('version_conflict')
    await resolveAllChecks()
    await userEvent.keyboard('d')

    await waitFor(() => expect(screen.getByTestId('deck-error')).toBeInTheDocument())
    expect(screen.getByTestId('deck-error').textContent).toContain('Another reviewer committed first')
    expect(onExit).not.toHaveBeenCalled()
    expect(screen.getByTestId('deck-draft')).toBeInTheDocument()
    expect(window.sessionStorage.getItem(`chemex.deck.draft.${first}`)).toContain(first)
    expect(adapter.state.reactions[first]!.status).toBe('pending')

    const firstOpId = submitSpy.mock.calls[0]![0].client_op_id
    await userEvent.click(screen.getByTestId('deck-retry-draft'))
    await waitFor(() => expect(submitSpy).toHaveBeenCalledTimes(2))
    expect(submitSpy.mock.calls[1]![0].client_op_id).toBe(firstOpId)
    await waitFor(() => expect(adapter.state.reactions[first]!.status).toBe('verified'))
  })

  it('keeps the draft when the transport drops (offline) and never invents an ACK', async () => {
    const { adapter, onExit, first } = renderDeck()
    await waitForLease()
    adapter.setOffline(true)
    await resolveAllChecks()
    await userEvent.keyboard('d')
    await waitFor(() => expect(screen.getByTestId('deck-error')).toBeInTheDocument())
    expect(screen.getByTestId('deck-error').textContent).toContain('Offline')
    expect(adapter.state.reactions[first]!.status).toBe('pending')
    expect(onExit).not.toHaveBeenCalled()
    expect(window.sessionStorage.getItem(`chemex.deck.draft.${first}`)).not.toBeNull()

    adapter.setOffline(false)
    await userEvent.click(screen.getByTestId('deck-retry-draft'))
    await waitFor(() => expect(adapter.state.reactions[first]!.status).toBe('verified'))
    expect(window.sessionStorage.getItem(`chemex.deck.draft.${first}`)).toBeNull()
  })

  it('never auto-matches or invents reasons when D is pressed', async () => {
    const { submitSpy, first, adapter } = renderDeck()
    await waitForLease()
    await userEvent.keyboard('d')
    expect(submitSpy).not.toHaveBeenCalled()
    expect(screen.getByTestId('deck-error')).toHaveTextContent('Choose a result')
    expect(adapter.state.reactions[first]!.checks.structures.result).toBe('unchecked')
    expect(adapter.state.reactions[first]!.checks.structures.reason).toBeNull()
  })

  it('blocks needs_fix and saves valid checks through claim/version', async () => {
    const { submitSpy, first, adapter, onExit } = renderDeck()
    await waitForLease()
    await resolveAllChecks()
    await userEvent.selectOptions(screen.getByTestId('check-result-conditions'), 'needs_fix')
    ;(document.activeElement as HTMLElement | null)?.blur()
    await userEvent.keyboard('d')
    expect(submitSpy).not.toHaveBeenCalled()
    expect(screen.getByTestId('deck-error')).toHaveTextContent('needs_fix')

    await userEvent.selectOptions(screen.getByTestId('check-result-conditions'), 'matched')
    await userEvent.click(screen.getByTestId('checks-save'))
    await waitFor(() => expect(submitSpy).toHaveBeenCalledTimes(1))
    const command = submitSpy.mock.calls[0]![0]
    expect(command.expected_version).toBe(1)
    expect(command.operation.kind).toBe('edit')
    if (command.operation.kind === 'edit') expect(command.operation.changes[0]!.kind).toBe('checks')
    await waitFor(() => expect(adapter.state.reactions[first]!.version).toBe(2))
    expect(adapter.state.reactions[first]!.status).toBe('pending')
    expect(onExit).not.toHaveBeenCalled()
  })

  it('saves condition edits through the same command channel', async () => {
    const { submitSpy, first, adapter } = renderDeck()
    await waitForLease()
    await userEvent.click(screen.getByTestId('field-conditions-edit'))
    const editor = screen.getByTestId('conditions-json')
    const value = JSON.parse((editor as HTMLTextAreaElement).value) as { atmosphere: { value: string } }
    value.atmosphere.value = 'argon'
    fireEvent.change(editor, { target: { value: JSON.stringify(value) } })
    await userEvent.click(screen.getByTestId('conditions-save'))
    await waitFor(() => expect(submitSpy).toHaveBeenCalledTimes(1))
    expect(submitSpy.mock.calls[0]![0].expected_version).toBe(1)
    await waitFor(() => expect(adapter.state.reactions[first]!.conditions.atmosphere.value).toBe('argon'))
    expect(adapter.state.reactions[first]!.checks.conditions.result).toBe('unchecked')
  })

  it('skip and J/K browse without writing anything', async () => {
    const { onExit, submitSpy, adapter } = renderDeck()
    await waitForLease()

    await userEvent.keyboard('w')
    await waitFor(() => expect(onExit).toHaveBeenCalledTimes(1))
    expect(onExit.mock.calls[0]![0]).toContain('/r/')
    expect(submitSpy).not.toHaveBeenCalled()

    const entries = adapter.reactionsOf(PAPER_ID)
    await userEvent.keyboard('j')
    await waitFor(() => expect(onExit).toHaveBeenCalledTimes(2))
    expect(decodeURIComponent(onExit.mock.calls[1]![0])).toContain(entries[1]!.reaction_id)

    // At the first entry K has nowhere to go: it says so and still writes nothing.
    await userEvent.keyboard('k')
    await waitFor(() => expect(screen.getByTestId('deck-notice')).toHaveTextContent('First entry'))
    expect(onExit).toHaveBeenCalledTimes(2)
    expect(submitSpy).not.toHaveBeenCalled()
    expect(window.sessionStorage.length).toBe(0)
  })

  it('opens the abnormality menu with A and separates needs_fix from reject', async () => {
    const { submitSpy } = renderDeck()
    await waitForLease()
    await userEvent.keyboard('a')

    const menu = await screen.findByTestId('flag-menu')
    expect(within(menu).getByTestId('flag-group-needs-fix')).toHaveTextContent('needs_fix')
    expect(within(menu).getByTestId('flag-group-reject')).toHaveTextContent('reject')

    // A decision cannot fire from behind the modal, and the note field is inert.
    await userEvent.keyboard('d')
    expect(submitSpy).not.toHaveBeenCalled()
    await userEvent.type(screen.getByTestId('flag-note'), 'drifted yield')
    expect(submitSpy).not.toHaveBeenCalled()

    await userEvent.click(screen.getByTestId('flag-needs-fix-outcome'))
    await waitFor(() => expect(submitSpy).toHaveBeenCalledTimes(1))
    expect(submitSpy.mock.calls[0]![0].operation).toEqual({ kind: 'flag', tag: 'outcome', note: null })
  })

  it('rejects (排除) as a distinct operation from needs_fix', async () => {
    const { submitSpy } = renderDeck()
    await waitForLease()
    await userEvent.click(screen.getByTestId('deck-open-flag-menu'))
    await userEvent.click(await screen.findByTestId('flag-reject-out_of_scope'))
    await waitFor(() => expect(submitSpy).toHaveBeenCalledTimes(1))
    expect(submitSpy.mock.calls[0]![0].operation).toEqual({
      kind: 'reject', tag: 'out_of_scope', note: '',
    })
  })

  it('opens the injected editor slot with E and closes it with Escape', async () => {
    const adapter = new FakeAdapter()
    const reactionId = adapter.reactionsOf(PAPER_ID)[0]!.reaction_id
    const editorSlot = vi.fn((context: { participantId: string | null }) => (
      <div data-testid="ketcher-stub">stub for {context.participantId ?? 'none'}</div>
    ))
    render(
      <AuditDeck
        adapter={adapter} projectId={DEMO_PROJECT_ID} paperId={PAPER_ID} reactionId={reactionId}
        onExit={vi.fn()} claimHeartbeatMs={60_000} draftStorage={window.sessionStorage}
        editorSlot={editorSlot}
      />,
    )
    await waitForLease()
    await userEvent.keyboard('e')
    expect(await screen.findByTestId('editor-slot')).toBeInTheDocument()
    expect(screen.getByTestId('ketcher-stub')).toBeInTheDocument()
    expect(editorSlot).toHaveBeenCalled()
    await userEvent.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByTestId('editor-slot')).toBeNull())
  })

  it('undoes its own decision with Ctrl+Z and the undo survives a reload', async () => {
    const { adapter, submitSpy, first } = renderDeck()
    await waitForLease()
    await resolveAllChecks()
    await userEvent.keyboard('d')
    await waitFor(() => expect(adapter.state.reactions[first]!.status).toBe('verified'))
    const verifyCommand = submitSpy.mock.calls[0]![0]

    await userEvent.keyboard('{Control>}z{/Control}')
    await waitFor(() => expect(submitSpy).toHaveBeenCalledTimes(2))
    const undoCommand = submitSpy.mock.calls[1]![0]
    expect(undoCommand.operation.kind).toBe('undo')
    if (undoCommand.operation.kind === 'undo') {
      expect(undoCommand.operation.target_event_id).toBe(adapter.state.events[0]!.event_id)
    }
    expect(undoCommand.client_op_id).not.toBe(verifyCommand.client_op_id)
    await waitFor(() => expect(adapter.state.reactions[first]!.status).toBe('pending'))

    // "Refresh": the projector state is what a reload reads.
    const reloadedAdapter = new FakeAdapter({ state: restoreFakeState(serializeFakeState(adapter.state)) })
    const detail = await reloadedAdapter.getReaction({
      project_id: DEMO_PROJECT_ID, paper_id: PAPER_ID, reaction_id: first,
    })
    expect(detail.reaction.status).toBe('pending')
    expect(reloadedAdapter.state.events.map((event) => event.operation.kind)).toEqual(['verify', 'undo'])
  })

  it('restores an unsubmitted draft on remount instead of dropping it', async () => {
    const adapter = new FakeAdapter()
    const reactionId = adapter.reactionsOf(PAPER_ID)[0]!.reaction_id
    window.sessionStorage.setItem(`chemex.deck.draft.${reactionId}`, JSON.stringify({
      reaction_id: reactionId,
      client_op_id: 'op_persisted',
      expected_version: 1,
      intent: { kind: 'verify', checks: {} },
      created_at: new Date().toISOString(),
      last_error: 'offline',
    }))
    render(
      <AuditDeck
        adapter={adapter} projectId={DEMO_PROJECT_ID} paperId={PAPER_ID} reactionId={reactionId}
        onExit={vi.fn()} claimHeartbeatMs={60_000} draftStorage={window.sessionStorage}
      />,
    )
    await waitForLease()
    expect(screen.getByTestId('deck-draft')).toHaveTextContent('draft kept')
  })

  it('has an accessible, keyboard reachable decision bar', async () => {
    renderDeck()
    await waitForLease()
    for (const id of ['deck-verify', 'deck-open-flag-menu', 'deck-skip', 'deck-prev', 'deck-next', 'deck-edit', 'deck-undo']) {
      const button = screen.getByTestId(id)
      expect(button.tagName).toBe('BUTTON')
      expect(button.getAttribute('aria-label')).toBeTruthy()
    }
    expect(screen.getByTestId('deck-grip').getAttribute('aria-label')).toContain('drag')
  })
})
