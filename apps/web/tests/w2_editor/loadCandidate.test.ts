import { describe, expect, it, vi } from 'vitest'
import { EditorError } from '../../src/editor/errors'
import {
  createCandidateStore, toLoadedCandidate, type CandidateTarget,
} from '../../src/editor/loadCandidate'
import { ETHANOL_SMILES, candidate } from './fixtures'

const TARGET: CandidateTarget = {
  projectId: 'proj-1',
  paperId: 'paper-1',
  reactionId: 'rxn-1',
  participantId: 'p-reactant-1',
}

describe('toLoadedCandidate', () => {
  it('normalises a candidate coming from any producer', () => {
    const loaded = toLoadedCandidate(candidate(), 'ocsr')
    expect(loaded.block).toContain('V3000')
    expect(loaded.smiles).toBe(ETHANOL_SMILES)
    expect(loaded.source).toBe('ocsr')
    expect(loaded.target).toBeNull()
    expect(Number.isNaN(Date.parse(loaded.loadedAt))).toBe(false)
  })

  it('rejects a candidate with neither molblock nor SMILES', () => {
    const empty = candidate()
    empty.structure.molblock_v3000 = null
    empty.structure.depiction.aligned_molblock_v3000 = null
    empty.structure.canonical_smiles = null
    try {
      toLoadedCandidate(empty, 'paste')
      throw new Error('expected a rejection')
    } catch (error) {
      expect(error).toBeInstanceOf(EditorError)
      expect((error as EditorError).code).toBe('parse_failed')
    }
  })
})

describe('candidate store (the unified loadCandidate entry)', () => {
  it('hands a pending candidate to the dialog that owns it', () => {
    const store = createCandidateStore()
    const listener = vi.fn()
    store.subscribe(listener)
    store.loadCandidate(candidate(), 'paste', TARGET)
    expect(listener).toHaveBeenCalledTimes(1)
    expect(store.peek()?.source).toBe('paste')

    const taken = store.take(TARGET)
    expect(taken?.smiles).toBe(ETHANOL_SMILES)
    expect(store.peek()).toBeNull()
    expect(listener).toHaveBeenCalledTimes(2)
  })

  it('never applies a candidate to the wrong participant', () => {
    const store = createCandidateStore()
    store.loadCandidate(candidate(), 'native', { ...TARGET, participantId: 'p-product-1' })
    expect(store.take(TARGET)).toBeNull()
    expect(store.peek()?.target?.participantId).toBe('p-product-1')
    expect(store.take({ ...TARGET, participantId: 'p-product-1' })?.source).toBe('native')
  })

  it('lets an untargeted candidate attach to whichever dialog opens next', () => {
    const store = createCandidateStore()
    store.loadCandidate(candidate(), 'manual')
    expect(store.take({ ...TARGET, reactionId: 'other' })).not.toBeNull()
  })

  it('can be cleared without opening an editor', () => {
    const store = createCandidateStore()
    store.loadCandidate(candidate())
    store.clear()
    expect(store.peek()).toBeNull()
    expect(store.take(TARGET)).toBeNull()
  })
})
