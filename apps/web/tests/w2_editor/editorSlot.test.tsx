import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { DataAdapter } from '../../../../contracts/v2/api'
import type { EditorSlotContext } from '../../src/deck/editorSlot'
import { createStructureEditorSlot, findParticipant } from '../../src/editor/editorSlot'
import { candidate, participant, reaction } from './fixtures'
import { createFakeKetcher } from './fakeKetcher'
import { createFakeParse } from './fakeParse'

/** The two endpoints the slot consumes; everything else belongs to the deck. */
function adapterStub(parse = createFakeParse()) {
  const adapter: Pick<DataAdapter, 'parseStructure' | 'render'> = {
    parseStructure: parse.parse,
    render: async () => ({
      svg: '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"></svg>',
      depiction: {
        basis: 'native', template_id: null, template_revision: null,
        aligned_molblock_v3000: null, rotate_quarters: 0, flip_x: false, flip_y: false,
      },
      alignment: 'native',
      matched_atoms: [],
    }),
  }
  return { adapter, parse }
}

function context(overrides: Partial<EditorSlotContext> = {}): EditorSlotContext {
  return {
    projectId: 'proj-1',
    paperId: 'paper-1',
    reactionId: 'rxn-1',
    participantId: 'p-reactant-1',
    reaction: reaction(),
    submitEdit: vi.fn(async () => undefined),
    close: vi.fn(),
    ...overrides,
  }
}

describe('findParticipant', () => {
  it('finds a participant in any role bucket', () => {
    const product = participant({
      participant_id: 'p-product-9',
      role: 'product',
      label: '2a',
    })
    const withProduct = reaction({ products: [product] })
    expect(findParticipant(withProduct, 'p-reactant-1')?.label).toBe('1a')
    expect(findParticipant(withProduct, 'p-product-9')?.role).toBe('product')
    expect(findParticipant(withProduct, null)).toBeNull()
    expect(findParticipant(withProduct, 'missing')).toBeNull()
    expect(findParticipant(null, 'p-reactant-1')).toBeNull()
  })
})

describe('createStructureEditorSlot', () => {
  it('renders the real dialog for the deck context', async () => {
    const { adapter } = adapterStub()
    const fake = createFakeKetcher({ block: 'V3000 placeholder\nM  V30 BEGIN CTAB\n' })
    const controller = createStructureEditorSlot({
      adapter,
      submitEdit: vi.fn(async () => undefined),
      loadKetcher: fake.load,
      draftStorage: null,
    })
    const node = controller.editorSlot
    if (typeof node !== 'function') throw new Error('editorSlot must be a render function')
    render(<>{node(context())}</>)
    expect(screen.getByTestId('structure-editor')).toBeInTheDocument()
    expect(screen.getByTestId('editor-target')).toHaveTextContent('p-reactant-1')
    await waitFor(() => {
      expect(screen.getByTestId('editor-ketcher-status')).toHaveTextContent('ready')
    })
  })

  it('routes a pasted / OCSR / native candidate through loadCandidate into the open dialog', async () => {
    const { adapter } = adapterStub()
    const fake = createFakeKetcher({ block: 'V3000 placeholder\nM  V30 BEGIN CTAB\n' })
    const controller = createStructureEditorSlot({
      adapter,
      submitEdit: vi.fn(async () => undefined),
      loadKetcher: fake.load,
      draftStorage: null,
    })
    const loaded = controller.loadCandidate(candidate(), {
      source: 'ocsr',
      target: { projectId: 'proj-1', paperId: 'paper-1', reactionId: 'rxn-1', participantId: 'p-reactant-1' },
    })
    expect(loaded.smiles).toBe('CCO')
    const node = controller.editorSlot
    if (typeof node !== 'function') throw new Error('editorSlot must be a render function')
    render(<>{node(context())}</>)
    await waitFor(() => {
      expect(screen.getByTestId('editor-banner')).toHaveTextContent(/ocsr/)
    })
    // The candidate was consumed, so reopening the dialog does not replay it.
    expect(controller.candidates.peek()).toBeNull()
  })

  it('runs OCSR against a real card crop and returns the candidate to the same editor', async () => {
    const { adapter } = adapterStub()
    const recognize = vi.fn(async () => candidate())
    const fake = createFakeKetcher({ block: 'V3000 placeholder\nM  V30 BEGIN CTAB\n' })
    const controller = createStructureEditorSlot({
      adapter: { ...adapter, recognize }, submitEdit: vi.fn(async () => undefined),
      loadKetcher: fake.load, draftStorage: null,
    })
    const crop = {
      crop_id: 'crop-1', evidence_id: 'ev-1', source_id: 'src-1', page: 2,
      bbox: [1, 2, 30, 40] as [number, number, number, number], media_id: 'media-1',
      sha256: 'a'.repeat(64), width_px: 30, height_px: 40,
    }
    const node = controller.editorSlot
    if (typeof node !== 'function') throw new Error('editorSlot must be a render function')
    render(<>{node(context({ reaction: reaction({ source_crops: [crop] }) }))}</>)
    fireEvent.click(screen.getByTestId('editor-ocsr-run'))
    await screen.findByTestId('ocsr-load')
    expect(recognize).toHaveBeenCalledWith(expect.objectContaining({ kind: 'crop', crop_id: 'crop-1' }))
    fireEvent.click(screen.getByTestId('ocsr-load'))
    await waitFor(() => expect(screen.getByTestId('editor-banner')).toHaveTextContent(/ocsr/))
  })

  it('leaves a candidate addressed to another participant untouched', async () => {
    const { adapter } = adapterStub()
    const fake = createFakeKetcher({ block: 'V3000 placeholder\nM  V30 BEGIN CATB\n' })
    const controller = createStructureEditorSlot({
      adapter,
      submitEdit: vi.fn(async () => undefined),
      loadKetcher: fake.load,
      draftStorage: null,
    })
    controller.loadCandidate(candidate(), {
      source: 'paste',
      target: { projectId: 'proj-1', paperId: 'paper-1', reactionId: 'rxn-1', participantId: 'p-product-9' },
    })
    const node = controller.editorSlot
    if (typeof node !== 'function') throw new Error('editorSlot must be a render function')
    render(<>{node(context())}</>)
    await waitFor(() => {
      expect(screen.getByTestId('editor-ketcher-status')).toHaveTextContent('ready')
    })
    expect(screen.queryByTestId('editor-banner')).not.toBeInTheDocument()
    expect(controller.candidates.peek()?.target?.participantId).toBe('p-product-9')
  })
})
