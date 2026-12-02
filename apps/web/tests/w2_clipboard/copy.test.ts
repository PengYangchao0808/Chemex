/**
 * Gate: one-click copy through the standard text channel (W2-C).
 *
 * The copy path must work with nothing but `navigator.clipboard.writeText`; these
 * tests inject the clipboard explicitly so the assertion is exactly "what text
 * was handed to the browser", with no private format involved.
 */
import { describe, expect, it, vi } from 'vitest'

import type { Mol } from '../../../../contracts/v2/model'
import {
  buildCopyText,
  ClipboardTextError,
  copyStructureAsText,
} from '../../src/clipboard/copyStructureAsText'

const MOLBLOCK = [
  'chemex',
  '     RDKit          2D',
  '',
  '  0  0  0  0  0  0  0  0  0  0999 V3000',
  'M  V30 BEGIN CTAB',
  'M  V30 COUNTS 2 1 0 0 0',
  'M  V30 END CTAB',
  'M  END',
  '',
].join('\n')

function mol(overrides: Partial<Mol> = {}): Mol {
  return {
    canonical_smiles: 'CCO',
    molblock_v3000: MOLBLOCK,
    coordinate_origin: 'editor',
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
    ...overrides,
  }
}

describe('buildCopyText', () => {
  it('returns canonical SMILES for the smiles target', () => {
    expect(buildCopyText(mol({ canonical_smiles: '  CCO \n' }), 'smiles')).toBe('CCO')
  })

  it('returns the V3000 Molblock for the molfile target', () => {
    const text = buildCopyText(mol(), 'molfile')
    expect(text).toContain('V3000')
    expect(text.trimEnd().endsWith('M  END')).toBe(true)
  })

  it('refuses to copy an empty target with a stable code', () => {
    for (const target of ['smiles', 'molfile'] as const) {
      const empty = mol({ canonical_smiles: null, molblock_v3000: null })
      expect(() => buildCopyText(empty, target)).toThrowError(ClipboardTextError)
      try {
        buildCopyText(empty, target)
      } catch (error) {
        expect((error as ClipboardTextError).code).toBe('structure_has_no_text')
      }
    }
  })
})

describe('copyStructureAsText', () => {
  it('writes SMILES through navigator.clipboard.writeText', async () => {
    const writeText = vi.fn(async () => undefined)
    const result = await copyStructureAsText(mol(), 'smiles', { clipboard: { writeText } })
    expect(writeText).toHaveBeenCalledTimes(1)
    expect(writeText).toHaveBeenCalledWith('CCO')
    expect(result).toMatchObject({ text: 'CCO', target: 'smiles', bytes: 3 })
  })

  it('writes the Molblock through the same standard channel', async () => {
    const writeText = vi.fn(async () => undefined)
    const result = await copyStructureAsText(mol(), 'molfile', { clipboard: { writeText } })
    expect(writeText).toHaveBeenCalledWith(MOLBLOCK)
    expect(result.bytes).toBe(new TextEncoder().encode(MOLBLOCK).length)
  })

  it('reports a missing clipboard as clipboard_unavailable', async () => {
    await expect(copyStructureAsText(mol(), 'smiles', { clipboard: null })).rejects.toMatchObject({
      code: 'clipboard_unavailable',
    })
  })

  it('reports a rejected write as write_failed', async () => {
    const writeText = vi.fn(async () => {
      throw new Error('NotAllowedError')
    })
    await expect(copyStructureAsText(mol(), 'smiles', { clipboard: { writeText } })).rejects.toMatchObject({
      code: 'write_failed',
      message: expect.stringContaining('NotAllowedError'),
    })
  })

  it('does not throw a DOM exception type', async () => {
    try {
      await copyStructureAsText(mol(), 'smiles', { clipboard: null })
      throw new Error('expected a rejection')
    } catch (error) {
      expect(error).toBeInstanceOf(ClipboardTextError)
      expect(error).not.toBeInstanceOf(TypeError)
    }
  })
})
