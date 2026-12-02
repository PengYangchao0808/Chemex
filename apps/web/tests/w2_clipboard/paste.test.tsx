/**
 * Gate: paste-a-structure hook (W2-C).
 *
 * The hook must consume a recognised structure paste (preventDefault + parse),
 * leave ordinary text pastes alone, and surface failures as structured errors
 * instead of throwing into React.
 */
import { act, renderHook } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import type { ClipboardPayload, StructureCandidate } from '../../../../contracts/v2/model'
import {
  buildClipboardPayload,
  readClipboardEventText,
  usePasteStructure,
} from '../../src/clipboard/usePasteStructure'

const V2000 = [
  'alanine',
  '  ChemEx',
  'comment',
  '  6  5  0  0  0  0  0  0  0  0999 V2000',
  '    1.5000    1.3000    0.0000 C   0  0  0  0  0  0  0  0  0  0  0  0',
  'M  END',
].join('\n')

const CANDIDATE = {
  structure: {
    canonical_smiles: 'C[C@H](N)C(=O)O',
    molblock_v3000: 'molblock',
    coordinate_origin: 'chemdraw',
    source_crop_id: null,
    depiction: {
      basis: 'native',
      template_id: null,
      template_revision: null,
      aligned_molblock_v3000: null,
      rotate_quarters: 0,
      flip_x: false,
      flip_y: false,
    },
  },
  provider: 'rdkit',
  input_sha256: 'a'.repeat(64),
  confidence: null,
  warnings: [],
} satisfies StructureCandidate

function pasteEvent(text: string | null) {
  const preventDefault = vi.fn()
  const event = {
    clipboardData:
      text === null ? null : { getData: (type: string) => (type === 'text/plain' ? text : '') },
    preventDefault,
  } as unknown as ClipboardEvent
  return { event, preventDefault }
}

describe('readClipboardEventText', () => {
  it('reads text/plain only', () => {
    const { event } = pasteEvent('CCO')
    expect(readClipboardEventText(event)).toBe('CCO')
    expect(readClipboardEventText({ clipboardData: null } as unknown as ClipboardEvent)).toBe('')
  })
})

describe('usePasteStructure', () => {
  it('parses a Molfile paste as format=molfile and consumes the event', async () => {
    const parse = vi.fn(async (_payload: ClipboardPayload) => CANDIDATE)
    const onCandidate = vi.fn()
    const { result } = renderHook(() => usePasteStructure({ parse, onCandidate }))
    const { event, preventDefault } = pasteEvent(V2000)

    let handled = false
    await act(async () => {
      handled = await result.current.onPaste(event)
    })

    expect(handled).toBe(true)
    expect(preventDefault).toHaveBeenCalledTimes(1)
    expect(parse).toHaveBeenCalledTimes(1)
    const payload = parse.mock.calls[0]?.[0]
    expect(payload?.format).toBe('molfile')
    expect(await payload?.content.text()).toBe(V2000)
    expect(onCandidate).toHaveBeenCalledWith(CANDIDATE, expect.objectContaining({ format: 'molfile' }))
  })

  it('parses a SMILES paste as format=smiles', async () => {
    const parse = vi.fn(async (_payload: ClipboardPayload) => CANDIDATE)
    const { result } = renderHook(() => usePasteStructure({ parse, onCandidate: vi.fn() }))
    const { event } = pasteEvent('CCO')

    await act(async () => {
      await result.current.onPaste(event)
    })

    expect(parse.mock.calls[0]?.[0]?.format).toBe('smiles')
  })

  it('does not intercept an ordinary text paste', async () => {
    const parse = vi.fn(async (_payload: ClipboardPayload) => CANDIDATE)
    const onUnrecognised = vi.fn()
    const { result } = renderHook(() => usePasteStructure({ parse, onCandidate: vi.fn(), onUnrecognised }))
    const { event, preventDefault } = pasteEvent('take two tablets daily')

    let handled = true
    await act(async () => {
      handled = await result.current.onPaste(event)
    })

    expect(handled).toBe(false)
    expect(preventDefault).not.toHaveBeenCalled()
    expect(parse).not.toHaveBeenCalled()
    expect(onUnrecognised).toHaveBeenCalledWith(expect.objectContaining({ format: null }))
  })

  it('reports a parse rejection as a structured parse_failed error', async () => {
    const parse = vi.fn(async (_payload: ClipboardPayload) => {
      throw new Error('invalid_payload: RDKit rejected the Molfile')
    })
    const onError = vi.fn()
    const { result } = renderHook(() => usePasteStructure({ parse, onCandidate: vi.fn(), onError }))
    const { event } = pasteEvent(V2000)

    await act(async () => {
      await result.current.onPaste(event)
    })

    expect(onError).toHaveBeenCalledWith(
      expect.objectContaining({ code: 'parse_failed', message: expect.stringContaining('invalid_payload') }),
    )
    expect(result.current.lastError?.code).toBe('parse_failed')
  })

  it('reports an empty clipboard payload without consuming the event', async () => {
    const parse = vi.fn(async (_payload: ClipboardPayload) => CANDIDATE)
    const onError = vi.fn()
    const { result } = renderHook(() => usePasteStructure({ parse, onCandidate: vi.fn(), onError }))
    const { event, preventDefault } = pasteEvent('   ')

    let handled = true
    await act(async () => {
      handled = await result.current.onPaste(event)
    })

    expect(handled).toBe(false)
    expect(preventDefault).not.toHaveBeenCalled()
    expect(onError).toHaveBeenCalledWith(expect.objectContaining({ code: 'empty_clipboard' }))
  })
})

describe('buildClipboardPayload', () => {
  it('wraps the text in a text/plain Blob for the contract payload', async () => {
    const payload = buildClipboardPayload('cdxml', '<CDXML/>')
    expect(payload.format).toBe('cdxml')
    expect(payload.content).toBeInstanceOf(Blob)
    expect(await payload.content.text()).toBe('<CDXML/>')
  })
})
