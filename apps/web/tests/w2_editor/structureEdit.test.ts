import { describe, expect, it } from 'vitest'
import type { StructureCandidate } from '../../../../contracts/v2/model'
import { EditorError } from '../../src/editor/errors'
import {
  assertSaveableMolfile, buildStructureEdit, describeStructure, isV3000Molfile, molblockOf,
  participantSmiles, participantSourceBlock,
} from '../../src/editor/structureEdit'
import { ETHANOL_SMILES, ETHANOL_V2000, ETHANOL_V3000, candidate, mol, participant } from './fixtures'
import { createFakeParse, v2000ToV3000 } from './fakeParse'

describe('structureEdit', () => {
  it('prefers the primary V3000 block and falls back to the aligned depiction', () => {
    expect(molblockOf(mol())).toBe(ETHANOL_V3000)
    const alignedOnly = mol({
      molblock_v3000: null,
      depiction: { ...mol().depiction, aligned_molblock_v3000: ETHANOL_V3000 },
    })
    expect(molblockOf(alignedOnly)).toBe(ETHANOL_V3000)
    expect(molblockOf(mol({ molblock_v3000: null, depiction: { ...mol().depiction, aligned_molblock_v3000: null } }))).toBeNull()
    expect(molblockOf(null)).toBeNull()
  })

  it('reads the opened participant without inventing a structure', () => {
    expect(participantSourceBlock(participant())).toBe(ETHANOL_V3000)
    expect(participantSmiles(participant())).toBe(ETHANOL_SMILES)
    expect(participantSourceBlock(null)).toBeNull()
    const unresolved = participant({
      structure: { state: 'unresolved', value: null, evidence_ids: [], origin: 'unknown' },
    })
    expect(participantSourceBlock(unresolved)).toBeNull()
  })

  it('recognises V3000 and refuses to save anything else', () => {
    expect(isV3000Molfile(ETHANOL_V3000)).toBe(true)
    expect(isV3000Molfile(ETHANOL_V2000)).toBe(false)
    expect(() => assertSaveableMolfile(ETHANOL_V3000)).not.toThrow()
    expect(() => assertSaveableMolfile('   ')).toThrowError(/empty structure/i)
    try {
      assertSaveableMolfile(ETHANOL_V2000)
      throw new Error('expected a V2000 rejection')
    } catch (error) {
      expect(error).toBeInstanceOf(EditorError)
      expect((error as EditorError).code).toBe('not_v3000')
    }
  })

  it('builds the frozen `structure` edit and keeps provenance', () => {
    const edit = buildStructureEdit({ participantId: 'p-reactant-1', candidate: candidate(), evidenceIds: ['ev-1'] })
    expect(edit.kind).toBe('structure')
    expect(edit.participant_id).toBe('p-reactant-1')
    expect(edit.value.state).toBe('reported')
    expect(edit.value.origin).toBe('human')
    expect(edit.value.value?.canonical_smiles).toBe(ETHANOL_SMILES)
    expect(edit.value.evidence_ids).toEqual(['ev-1'])

    // A crop locator is not an evidence id: the real contract rejects it, so the
    // edit never substitutes one for the reviewer's citation.
    expect(() => buildStructureEdit({
      participantId: 'p-reactant-1',
      candidate: candidate({ structure: mol({ source_crop_id: 'crop-9' }) }),
      evidenceIds: [],
    })).toThrowError(/Cite at least one evidence/i)

    const explicit = buildStructureEdit({
      participantId: 'p-reactant-1',
      candidate: candidate(),
      evidenceIds: ['ev-1', 'ev-2', 'ev-1'],
    })
    expect(explicit.value.evidence_ids).toEqual(['ev-1', 'ev-2'])
  })

  it('rejects a missing participant and a structureless candidate', () => {
    expect(() => buildStructureEdit({ participantId: '  ', candidate: candidate(), evidenceIds: ['ev-1'] })).toThrowError(/No participant/i)
    const broken = { structure: null } as unknown as StructureCandidate
    expect(() => buildStructureEdit({ participantId: 'p1', candidate: broken, evidenceIds: ['ev-1'] })).toThrowError(/no structure/i)
  })

  it('describes what is about to be saved', () => {
    expect(describeStructure(candidate())).toBe(ETHANOL_SMILES)
    const blockOnly = candidate({ structure: mol({ canonical_smiles: null }) })
    expect(describeStructure(blockOnly)).toMatch(/V3000 molfile/)
  })

  it('round-trips a V2000 paste through V3000 without changing the canonical SMILES', async () => {
    const parse = createFakeParse()
    const candidateFromPaste = await parse.parse({
      format: 'molfile',
      content: new Blob([ETHANOL_V2000], { type: 'chemical/x-mdl-molfile' }),
    })
    const saved = v2000ToV3000(ETHANOL_V2000)
    expect(saved).toMatch(/V3000/)
    expect(saved).toMatch(/M {2}V30 COUNTS 3 2 0 0 0/)
    expect(saved).toMatch(/M {2}V30 3 O /)

    const edit = buildStructureEdit({ participantId: 'p-reactant-1', candidate: candidateFromPaste, evidenceIds: ['ev-1'] })
    expect(edit.value.value?.molblock_v3000).toBe(ETHANOL_V3000)
    // Same molecule in, same molecule out: the canonical SMILES the server derives
    // from the V3000 block equals the one from the original V2000 paste.
    expect(edit.value.value?.canonical_smiles).toBe(ETHANOL_SMILES)
    expect(parse.received).toEqual([ETHANOL_V2000])
  })
})
