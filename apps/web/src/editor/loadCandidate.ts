/**
 * `loadCandidate` — the single door a structure walks through.
 *
 * Three very different producers hand the editor a structure: pasted text
 * (molfile/SMILES/CDX), the Windows native bridge (W2-C, `readNativeClipboard`)
 * and OCSR from a figure crop (W2-D, `recognize`). They all return the frozen
 * `StructureCandidate` shape, so the editor needs exactly one entry point: no
 * producer gets to bypass validation or to open a private code path that the
 * tests do not cover.
 *
 * The store is deliberately tiny and dependency-free: producers call
 * `loadCandidate`, the dialog renders whatever is pending for its target. It is
 * not React state so that non-React callers (a paste handler installed by the
 * host, a debug console) can use it too.
 */
import type { StructureCandidate } from '../../../../contracts/v2/model'
import { t } from '../i18n'
import { EditorError } from './errors'
import { molblockOf } from './structureEdit'
import type { CandidateSource } from './types'

export interface CandidateTarget {
  projectId: string
  paperId: string
  reactionId: string
  participantId: string | null
}

export interface LoadedCandidate {
  candidate: StructureCandidate
  /** V3000 molblock the editor starts from (empty when only SMILES is known). */
  block: string
  smiles: string | null
  source: CandidateSource
  target: CandidateTarget | null
  loadedAt: string
}

/**
 * Validates a candidate and normalises it for the editor.
 *
 * A candidate with neither a molblock nor a SMILES cannot open anything, so it
 * fails loudly here instead of producing a blank canvas that looks like a
 * rendering bug downstream.
 */
export function toLoadedCandidate(
  candidate: StructureCandidate,
  source: CandidateSource = 'paste',
  target: CandidateTarget | null = null,
): LoadedCandidate {
  if (!candidate || typeof candidate !== 'object' || !candidate.structure) {
    throw new EditorError('parse_failed', t('The structure service returned no structure.'))
  }
  const block = molblockOf(candidate.structure) ?? ''
  const smiles = candidate.structure.canonical_smiles
  if (block.trim() === '' && (smiles === null || smiles.trim() === '')) {
    throw new EditorError(
      'parse_failed',
      t('The structure service returned a candidate without a molblock or SMILES — nothing to edit.'),
    )
  }
  return {
    candidate,
    block,
    smiles: smiles ?? null,
    source,
    target,
    loadedAt: new Date().toISOString(),
  }
}

export interface CandidateStore {
  /** Unified entry point: paste, native bridge and OCSR all land here. */
  loadCandidate(candidate: StructureCandidate, source?: CandidateSource, target?: CandidateTarget | null): LoadedCandidate
  /** Latest pending candidate, or `null` once consumed. */
  peek(): LoadedCandidate | null
  /**
   * Takes the pending candidate when it belongs to `target` (or has no target).
   * A candidate aimed at another participant is left in place, so switching
   * cards cannot silently apply a structure to the wrong molecule.
   */
  take(target: CandidateTarget): LoadedCandidate | null
  /** Drops the pending candidate (explicit reviewer action only). */
  clear(): void
  subscribe(listener: () => void): () => void
}

export function createCandidateStore(): CandidateStore {
  let pending: LoadedCandidate | null = null
  const listeners = new Set<() => void>()

  const notify = (): void => {
    for (const listener of [...listeners]) listener()
  }

  return {
    loadCandidate(candidate, source = 'paste', target = null) {
      pending = toLoadedCandidate(candidate, source, target)
      notify()
      return pending
    },
    peek: () => pending,
    take(target) {
      if (!pending) return null
      const owned = pending.target === null
        || (pending.target.projectId === target.projectId
          && pending.target.paperId === target.paperId
          && pending.target.reactionId === target.reactionId
          && pending.target.participantId === target.participantId)
      if (!owned) return null
      const taken = pending
      pending = null
      notify()
      return taken
    },
    clear() {
      if (!pending) return
      pending = null
      notify()
    },
    subscribe(listener) {
      listeners.add(listener)
      return () => {
        listeners.delete(listener)
      }
    },
  }
}
