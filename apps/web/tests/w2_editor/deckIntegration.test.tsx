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
    submitEdit: async () => undefined,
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
    press('Escape')
    // The mounted canvas reports a block that differs from the (absent) stored
    // structure, so Escape must ask first instead of silently dropping a drawing.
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
