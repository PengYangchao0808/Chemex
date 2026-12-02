import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { activeKeyboardScopes } from '../../src/editor/keyboardScope'
import { StructureEditorDialog, type StructureEditorDialogProps } from '../../src/editor/StructureEditorDialog'
import { ETHANOL_V3000, candidate, participant, reaction } from './fixtures'
import { createFakeKetcher, type FakeKetcher } from './fakeKetcher'
import { createFakeParse, type FakeParse } from './fakeParse'

/** sessionStorage-shaped double, isolated per test. */
function memoryStorage(): Storage {
  const map = new Map<string, string>()
  return {
    get length() {
      return map.size
    },
    clear: () => map.clear(),
    getItem: (key: string) => map.get(key) ?? null,
    key: (index: number) => [...map.keys()][index] ?? null,
    removeItem: (key: string) => {
      map.delete(key)
    },
    setItem: (key: string, value: string) => {
      map.set(key, value)
    },
  }
}

interface Harness {
  fake: FakeKetcher
  parse: FakeParse
  submit: ReturnType<typeof vi.fn>
  onClose: ReturnType<typeof vi.fn>
  storage: Storage
  props: StructureEditorDialogProps
}

function harness(overrides: Partial<StructureEditorDialogProps> = {}): Harness {
  const fake = createFakeKetcher({ block: ETHANOL_V3000 })
  const parse = createFakeParse()
  const submit = vi.fn(async () => undefined)
  const onClose = vi.fn()
  const storage = memoryStorage()
  const props: StructureEditorDialogProps = {
    reaction: reaction(),
    participant: participant(),
    onClose,
    parse: parse.parse,
    submitEdit: submit,
    loadKetcher: fake.load,
    draftStorage: storage,
    ...overrides,
  }
  return { fake, parse, submit, onClose, storage, props }
}

async function ready(): Promise<HTMLTextAreaElement> {
  await waitFor(() => {
    expect(screen.getByTestId('editor-ketcher-status')).toHaveTextContent('ready')
  })
  const canvas = screen.getByTestId('ketcher-host').querySelector('textarea')
  if (!canvas) throw new Error('fake Ketcher canvas is missing')
  return canvas as HTMLTextAreaElement
}

describe('StructureEditorDialog', () => {
  it('opens on the participant block and enables saving only once the canvas is ready', async () => {
    const { props, fake } = harness()
    render(<StructureEditorDialog {...props} />)
    expect(screen.getByTestId('editor-target')).toHaveTextContent('participant p-reactant-1')
    expect(screen.getByTestId('editor-version')).toHaveTextContent('card v7')
    const canvas = await ready()
    expect(canvas.value).toBe(ETHANOL_V3000)
    expect(fake.mounts).toBe(1)
    expect(screen.getByTestId('editor-save')).toBeEnabled()
  })

  it('saves through /chem/parse and hands a V3000 structure edit to the deck channel', async () => {
    const { props, parse, submit, onClose } = harness()
    render(<StructureEditorDialog {...props} />)
    await ready()
    fireEvent.click(screen.getByTestId('editor-save'))

    await waitFor(() => {
      expect(submit).toHaveBeenCalledTimes(1)
    })
    expect(parse.calls()).toBe(1)
    expect(parse.received[0]).toContain('M  V30 COUNTS 3 2')
    const submission = submit.mock.calls[0]?.[0] as {
      edit: { kind: string; participant_id: string; value: { value: { molblock_v3000: string } } }
      candidate: { provider: string }
      sourceBlock: string
      expectedVersion: number
    }
    expect(submission.edit.kind).toBe('structure')
    expect(submission.edit.participant_id).toBe('p-reactant-1')
    expect(submission.edit.value.value.molblock_v3000).toContain('V3000')
    expect(submission.sourceBlock).toContain('V3000')
    expect(submission.expectedVersion).toBe(7)
    expect(submission.candidate.provider).toBe('indigo')
    await waitFor(() => {
      expect(onClose).toHaveBeenCalledTimes(1)
    })
  })

  it('keeps the drawing as a draft when the deck rejects the write (version conflict)', async () => {
    const submit = vi.fn(async () => {
      throw new Error('version_conflict: expected 7, current 8')
    })
    const { props, storage, onClose } = harness({ submitEdit: submit })
    render(<StructureEditorDialog {...props} />)
    const canvas = await ready()
    fireEvent.input(canvas, { target: { value: `${ETHANOL_V3000}\n` } })
    fireEvent.click(screen.getByTestId('editor-save'))

    await waitFor(() => {
      expect(screen.getByTestId('editor-save-error')).toBeInTheDocument()
    })
    expect(screen.getByTestId('editor-save-error')).toHaveTextContent(/version_conflict/)
    expect(onClose).not.toHaveBeenCalled()
    const stored = storage.getItem('chemex.editor.draft.rxn-1.p-reactant-1')
    expect(stored).not.toBeNull()
    expect(JSON.parse(stored as string).block).toContain('V3000')
    // The card itself is untouched: the deck owns the write, the editor only drafts.
    expect(screen.getByTestId('editor-version')).toHaveTextContent('card v7')
  })

  it('warns about a stale card but still lets the reviewer keep the draft', async () => {
    const { props } = harness()
    const view = render(<StructureEditorDialog {...props} />)
    const canvas = await ready()
    fireEvent.input(canvas, { target: { value: `${ETHANOL_V3000}\n` } })
    // Another surface (a second reviewer, a live event) bumped the card.
    view.rerender(<StructureEditorDialog {...props} reaction={reaction({ version: 9 })} />)
    expect(screen.getByTestId('editor-stale')).toHaveTextContent(/moved to v9/)
    expect(screen.getByTestId('editor-version')).toHaveTextContent('card v9')
    // The stale warning is not a silent discard: closing still offers the draft.
    fireEvent.click(screen.getByTestId('editor-close'))
    await waitFor(() => {
      expect(screen.getByTestId('editor-discard-prompt')).toBeInTheDocument()
    })
  })

  it('prompts before closing with unsaved changes and keeps the draft on request', async () => {
    const { props, storage, submit, onClose } = harness()
    render(<StructureEditorDialog {...props} />)
    const canvas = await ready()
    fireEvent.input(canvas, { target: { value: `${ETHANOL_V3000}\n` } })
    fireEvent.click(screen.getByTestId('editor-close'))

    await waitFor(() => {
      expect(screen.getByTestId('editor-discard-prompt')).toBeInTheDocument()
    })
    expect(submit).not.toHaveBeenCalled()
    fireEvent.click(screen.getByTestId('editor-keep-draft'))
    await waitFor(() => {
      expect(onClose).toHaveBeenCalledTimes(1)
    })
    expect(storage.getItem('chemex.editor.draft.rxn-1.p-reactant-1')).not.toBeNull()
  })

  it('discards on request and clears the stored draft', async () => {
    const { props, storage, onClose } = harness()
    storage.setItem('chemex.editor.draft.rxn-1.p-reactant-1', JSON.stringify({
      block: `${ETHANOL_V3000}\n`, smiles: 'CCO', participantId: 'p-reactant-1',
      expectedVersion: 7, source: 'editor', savedAt: '2026-12-01T00:00:00Z',
    }))
    render(<StructureEditorDialog {...props} />)
    const canvas = await ready()
    fireEvent.input(canvas, { target: { value: `${ETHANOL_V3000}\n\n` } })
    fireEvent.click(screen.getByTestId('editor-close'))
    await waitFor(() => {
      expect(screen.getByTestId('editor-discard-prompt')).toBeInTheDocument()
    })
    fireEvent.click(screen.getByTestId('editor-discard'))
    await waitFor(() => {
      expect(onClose).toHaveBeenCalledTimes(1)
    })
    expect(storage.getItem('chemex.editor.draft.rxn-1.p-reactant-1')).toBeNull()
  })

  it('closes immediately when nothing changed', async () => {
    const { props, onClose } = harness()
    render(<StructureEditorDialog {...props} />)
    await ready()
    fireEvent.click(screen.getByTestId('editor-close'))
    await waitFor(() => {
      expect(onClose).toHaveBeenCalledTimes(1)
    })
    expect(screen.queryByTestId('editor-discard-prompt')).not.toBeInTheDocument()
  })

  it('Escape closes the dialog and never reaches the deck behind it', async () => {
    const deckIntents: string[] = []
    const deck = (event: KeyboardEvent): void => {
      deckIntents.push(event.key)
    }
    window.addEventListener('keydown', deck)
    try {
      const { props } = harness()
      render(<StructureEditorDialog {...props} />)
      const canvas = await ready()
      fireEvent.input(canvas, { target: { value: `${ETHANOL_V3000}\n` } })
      document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
      await waitFor(() => {
        expect(screen.getByTestId('editor-discard-prompt')).toBeInTheDocument()
      })
      expect(deckIntents).toEqual([])

      // Drawing shortcuts are not swallowed: the deck must still receive them and
      // rely on its own overlay rule to ignore them (asserted on the real deck in
      // deckIntegration.test.tsx).
      document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'v', bubbles: true, cancelable: true }))
      expect(deckIntents).toEqual(['v'])
    } finally {
      window.removeEventListener('keydown', deck)
    }
  })

  it('a failing server depiction shows an error with retry and does not block editing', async () => {
    const renderStructure = vi.fn()
      .mockRejectedValueOnce(new Error('chem/render is not available'))
      .mockResolvedValueOnce('<svg xmlns="http://www.w3.org/2000/svg"></svg>')
    const { props, submit } = harness({ renderStructure })
    render(<StructureEditorDialog {...props} />)
    await ready()
    await waitFor(() => {
      expect(screen.getByTestId('editor-preview-error')).toHaveTextContent('not available')
    })
    // Editing and saving still work while the depiction is broken.
    fireEvent.click(screen.getByTestId('editor-save'))
    await waitFor(() => {
      expect(submit).toHaveBeenCalledTimes(1)
    })
    fireEvent.click(screen.getByTestId('editor-preview-retry'))
    await waitFor(() => {
      expect(screen.getByTestId('editor-preview-img')).toBeInTheDocument()
    })
    expect(renderStructure).toHaveBeenCalledTimes(2)
  })

  it('loads a candidate from the unified loadCandidate flow', async () => {
    const loaded = {
      candidate: candidate(),
      block: ETHANOL_V3000,
      smiles: 'CCO',
      source: 'ocsr' as const,
      target: null,
      loadedAt: '2026-12-01T00:00:00Z',
    }
    const { props } = harness({ initialCandidate: loaded })
    render(<StructureEditorDialog {...props} />)
    await ready()
    expect(screen.getByTestId('editor-banner')).toHaveTextContent(/ocsr/)
    expect(screen.getByTestId('editor-ketcher-status')).toHaveTextContent('ready')
  })

  it('surfaces a Ketcher load failure with a retry that remounts the canvas', async () => {
    const { props, fake } = harness()
    fake.failNextMount('Indigo WASM could not be fetched')
    render(<StructureEditorDialog {...props} />)
    await waitFor(() => {
      expect(screen.getByTestId('editor-ketcher-error')).toHaveTextContent('Indigo WASM')
    })
    expect(screen.getByTestId('editor-save')).toBeDisabled()
    fireEvent.click(screen.getByTestId('editor-ketcher-retry'))
    await ready()
    expect(fake.mounts).toBe(2)
  })

  it('reports a parse failure and keeps the drawing', async () => {
    const { props, parse, storage, onClose } = harness()
    parse.failNext('chem/parse is not implemented yet')
    render(<StructureEditorDialog {...props} />)
    const canvas = await ready()
    fireEvent.input(canvas, { target: { value: `${ETHANOL_V3000}\n` } })
    fireEvent.click(screen.getByTestId('editor-save'))
    await waitFor(() => {
      expect(screen.getByTestId('editor-save-error')).toHaveTextContent('not implemented')
    })
    expect(onClose).not.toHaveBeenCalled()
    expect(storage.getItem('chemex.editor.draft.rxn-1.p-reactant-1')).not.toBeNull()
  })

  it('20 open/close cycles leave no keyboard scope and no canvas behind', async () => {
    const fake = createFakeKetcher({ block: ETHANOL_V3000 })
    const parse = createFakeParse()
    for (let index = 0; index < 20; index += 1) {
      const { unmount } = render(
        <StructureEditorDialog
          reaction={reaction()}
          participant={participant()}
          onClose={vi.fn()}
          parse={parse.parse}
          submitEdit={vi.fn(async () => undefined)}
          loadKetcher={fake.load}
          draftStorage={memoryStorage()}
        />,
      )
      await ready()
      unmount()
      expect(activeKeyboardScopes()).toBe(0)
    }
    expect(fake.mounts).toBe(20)
    // Ketcher's root is torn down right after React's commit (never inside it),
    // so the destroy count settles one macrotask after the last unmount.
    await waitFor(() => {
      expect(fake.destroys).toBe(20)
    })
    expect(document.querySelectorAll('textarea')).toHaveLength(0)
  })
})
