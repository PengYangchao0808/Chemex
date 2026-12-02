/**
 * The gate assertion W1-B could not make: with the real deck mounted and the real
 * `StructureEditorDialog` wired into its `editorSlot`, typing inside the editor
 * must not produce a single `ReviewCommand`.
 *
 * The deck is the shipped `AuditDeck` running against the W1-B contract fake, so
 * this covers the actual `window` keydown listener, its overlay rule and the
 * single-write-entry invariant — not a re-implementation of them.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { ClipboardPayload } from '../../../../contracts/v2/model'
import { AuditDeck } from '../../src/deck/AuditDeck'
import { createStructureEditorSlot } from '../../src/editor/editorSlot'
import { DEMO_PROJECT_ID, FakeAdapter } from '../w1_ui/fakeAdapter'
import { candidate } from './fixtures'
import { createFakeKetcher } from './fakeKetcher'
import { createFakeParse } from './fakeParse'

const PAPER_ID = 'p05'

function mountDeck() {
  const adapter = new FakeAdapter()
  const reactionId = adapter.reactionsOf(PAPER_ID)[0]!.reaction_id
  const submitSpy = vi.spyOn(adapter, 'submit')
  const fake = createFakeKetcher({ block: 'stored\n  0  0  0  0  0  0  0  0  0  0999 V3000\nM  V30 BEGIN CTAB\nM  V30 COUNTS 0 0 0 0 0\nM  V30 END CTAB\nM  END\n' })
  const parse = createFakeParse()
  const controller = createStructureEditorSlot({
    adapter: { parseStructure: parse.parse, render: adapter.render.bind(adapter) },
    loadKetcher: fake.load,
    draftStorage: null,
  })
  render(
    <AuditDeck
      adapter={adapter}
      projectId={DEMO_PROJECT_ID}
      paperId={PAPER_ID}
      reactionId={reactionId}
      editorSlot={controller.editorSlot}
      onExit={vi.fn()}
      claimHeartbeatMs={60_000}
      draftStorage={window.sessionStorage}
    />,
  )
  return { adapter, submitSpy, fake, parse, controller, reactionId }
}

function press(key: string, options: KeyboardEventInit = {}): void {
  document.body.dispatchEvent(new KeyboardEvent('keydown', {
    key, bubbles: true, cancelable: true, ...options,
  }))
}

async function openEditorFromDeck(): Promise<void> {
  await screen.findByTestId('deck-entry')
  await waitFor(() => expect(screen.getByTestId('deck-edit')).toBeEnabled())
  press('e')
  await screen.findByTestId('structure-editor')
}

describe('deck + structure editor integration', () => {
  it('E opens the Ketcher dialog and drawing keys decide nothing', async () => {
    const { submitSpy, fake } = mountDeck()
    await openEditorFromDeck()
    await waitFor(() => {
      expect(screen.getByTestId('editor-ketcher-status')).toHaveTextContent('ready')
    })
    const entryBefore = screen.getByTestId('deck-entry').textContent

    for (const key of ['v', 'b', 'r', 'c', 'd', 'a', 'w', 'j', 'k']) press(key)
    press('z', { ctrlKey: true })

    // Nothing was written and the card did not advance: the modal owns the keys,
    // and the deck's overlay rule drops every non-Escape key behind it.
    expect(submitSpy).not.toHaveBeenCalled()
    expect(screen.getByTestId('deck-entry').textContent).toBe(entryBefore)
    expect(screen.getByTestId('structure-editor')).toBeInTheDocument()
    expect(fake.mounts).toBe(1)
  })

  it('Escape closes the dialog without writing', async () => {
    const { submitSpy, adapter } = mountDeck()
    await openEditorFromDeck()
    const canvas = screen.getByTestId('ketcher-host').querySelector('textarea')
    if (!canvas) throw new Error('fake Ketcher canvas is missing')
    fireEvent.input(canvas, { target: { value: `${(canvas as HTMLTextAreaElement).value}\n` } })
    press('Escape')
    // A real canvas edit differs from the clean image, so Escape must ask first.
    await waitFor(() => {
      expect(screen.getByTestId('editor-discard-prompt')).toBeInTheDocument()
    })
    fireEvent.click(screen.getByTestId('editor-discard'))
    await waitFor(() => {
      expect(screen.queryByTestId('editor-slot')).not.toBeInTheDocument()
    })
    expect(submitSpy).not.toHaveBeenCalled()
    expect(adapter.state.events).toHaveLength(0)
  })

  it('saves a structure through the deck claim/version channel and refreshes the card', async () => {
    const { submitSpy, adapter, reactionId } = mountDeck()
    await screen.findByTestId('deck-entry')
    await waitFor(() => expect(screen.getByTestId('deck-edit')).toBeEnabled())
    fireEvent.click(screen.getByTestId('field-structure-edit'))
    await waitFor(() => expect(screen.getByTestId('editor-ketcher-status')).toHaveTextContent('ready'))
    fireEvent.click(screen.getByTestId('editor-save'))
    await waitFor(() => expect(submitSpy).toHaveBeenCalledTimes(1))
    const command = submitSpy.mock.calls[0]![0]
    expect(command.expected_version).toBe(1)
    expect(command.operation.kind).toBe('edit')
    if (command.operation.kind === 'edit') expect(command.operation.changes[0]!.kind).toBe('structure')
    await waitFor(() => expect(screen.queryByTestId('editor-slot')).not.toBeInTheDocument())
    expect(adapter.state.reactions[reactionId]!.version).toBe(2)
    expect(screen.getByTestId('deck-version')).toHaveTextContent('v2')
    expect(screen.getByTestId('deck-notice')).toHaveTextContent('edit committed at v2')
  })

  it('loads a real card-targeted structure paste into the open editor', async () => {
    const { parse } = mountDeck()
    await openEditorFromDeck()
    fireEvent.paste(screen.getByTestId('editor-host'), {
      clipboardData: { getData: (type: string) => type === 'text/plain' ? 'CCO' : '' },
    })
    await waitFor(() => expect(parse.calls()).toBe(1))
    await waitFor(() => expect(screen.getByTestId('editor-host')).toHaveAttribute('data-candidate-source', 'paste'))
    await waitFor(() => expect(screen.getByTestId('editor-banner')).toHaveTextContent(/paste/))
  })

  it('keeps the adapter bound: a class-style parseStructure that reads `this` works', async () => {
    // Regression for the real-production crash: both LocalAdapter and
    // CloudAdapter implement parseStructure as a method that reads `this`
    // (request context / chemistry gate). Handing the detached method to the
    // paste hook threw "Cannot read properties of undefined" on the first paste.
    const adapter = new FakeAdapter()
    const reactionId = adapter.reactionsOf(PAPER_ID)[0]!.reaction_id
    const backing = createFakeParse()
    let calls = 0
    const classStyle = {
      calls: 0,
      async parseStructure(input: ClipboardPayload) {
        this.calls += 1
        calls = this.calls
        return backing.parse(input)
      },
      render: adapter.render.bind(adapter),
    }
    const fake = createFakeKetcher({ block: 'stored\n  0  0  0  0  0  0  0  0  0  0999 V3000\nM  V30 BEGIN CTAB\nM  V30 END CTAB\nM  END\n' })
    const controller = createStructureEditorSlot({ adapter: classStyle, loadKetcher: fake.load, draftStorage: null })
    render(
      <AuditDeck
        adapter={adapter} projectId={DEMO_PROJECT_ID} paperId={PAPER_ID} reactionId={reactionId}
        editorSlot={controller.editorSlot} onExit={vi.fn()} claimHeartbeatMs={60_000} draftStorage={window.sessionStorage}
      />,
    )
    await screen.findByTestId('deck-entry')
    await waitFor(() => expect(screen.getByTestId('deck-edit')).toBeEnabled())
    press('e')
    await screen.findByTestId('structure-editor')
    fireEvent.paste(screen.getByTestId('editor-host'), {
      clipboardData: { getData: (type: string) => type === 'text/plain' ? 'CCO' : '' },
    })
    await waitFor(() => expect(calls).toBe(1))
    expect(screen.queryByTestId('editor-paste-error')).not.toBeInTheDocument()
    await waitFor(() => expect(screen.getByTestId('editor-banner')).toHaveTextContent(/paste/))
  })

  it('shows an OCSR candidate handed over before the editor opens', async () => {
    const { controller, reactionId } = mountDeck()
    controller.loadCandidate(candidate(), {
      source: 'ocsr',
      target: {
        projectId: DEMO_PROJECT_ID,
        paperId: PAPER_ID,
        reactionId,
        participantId: null,
      },
    })
    await openEditorFromDeck()
    await waitFor(() => {
      expect(screen.getByTestId('editor-banner')).toHaveTextContent(/ocsr/)
    })
  })
})
