/**
 * Turning a saved molblock into the frozen `structure` edit.
 *
 * Contract points that matter here (docs/chemex-v2/00-decisions.md, TASKBOOK
 * §3.2): the edit is `{kind:"structure", participant_id, value: Field<Mol>}` and
 * it always travels as a `ReviewCommand` built by the deck — this module only
 * assembles the `Edit`, it never mints an operation, a `client_op_id` or a
 * version. Keeping that boundary means W2-B cannot invent a second write path.
 */
import type { Mol, Participant, StructureCandidate } from '../../../../contracts/v2/model'
import { t } from '../i18n'
import { EditorError } from './errors'
import type { StructureEdit } from './types'

/** V3000 is the only format the server accepts for a saved structure. */
export const STRUCTURE_MOLFILE_VERSION = 'v3000' as const

export function molblockOf(mol: Mol | null | undefined): string | null {
  if (!mol) return null
  const block = mol.molblock_v3000
  if (typeof block === 'string' && block.trim() !== '') return block
  // The aligned depiction is still a V3000 molblock; use it only as a fallback so
  // the editor can open a participant whose primary block is missing.
  const aligned = mol.depiction?.aligned_molblock_v3000
  if (typeof aligned === 'string' && aligned.trim() !== '') return aligned
  return null
}

/**
 * The block the editor opens with: the participant's current V3000 molblock.
 * A participant without one is legitimate (unresolved structure) — the caller
 * renders the "start from scratch" state instead of failing.
 */
export function participantSourceBlock(participant: Participant | null): string | null {
  if (!participant) return null
  return molblockOf(participant.structure.value)
}

export function participantSmiles(participant: Participant | null): string | null {
  if (!participant) return null
  return participant.structure.value?.canonical_smiles ?? null
}

/** Structural check, not a parser: V3000 molfiles always carry a COUNTS line. */
export function isV3000Molfile(block: string): boolean {
  return /V3000/.test(block) && /M\s+V30/.test(block)
}

export function assertSaveableMolfile(block: string): void {
  if (typeof block !== 'string' || block.trim() === '') {
    throw new EditorError('empty_structure', t('The editor returned an empty structure — draw or paste a molecule first.'))
  }
  if (!isV3000Molfile(block)) {
    throw new EditorError(
      'not_v3000',
      t('The editor returned a V2000 molfile. Save again after reopening the structure editor.'),
    )
  }
}

/**
 * Assembles the frozen `structure` edit from a parsed candidate.
 *
 * `origin` is `human` because a reviewer confirmed the structure through the
 * dialog; the candidate's own provenance (`provider`) stays inside the payload
 * the deck may log. `evidence_ids` must be chosen by the reviewer: the contract
 * (`field_state_violation`) requires a reported field to cite at least one
 * evidence entry, and a `source_crop_id` is a crop locator, not an evidence id,
 * so it is never substituted here. Callers pass the dialog's selection (which
 * defaults to the participant's current evidence).
 */
export function buildStructureEdit(options: {
  participantId: string
  candidate: StructureCandidate
  evidenceIds: string[]
}): StructureEdit {
  const { participantId, candidate } = options
  if (participantId.trim() === '') {
    throw new EditorError('empty_structure', t('No participant is focused — choose a participant before editing its structure.'))
  }
  if (!candidate.structure) {
    throw new EditorError('parse_failed', t('The structure service returned no structure for this molfile.'))
  }
  const evidenceIds = [...new Set(options.evidenceIds.filter((id) => id.trim() !== ''))]
  if (evidenceIds.length === 0) {
    throw new EditorError(
      'evidence_required',
      t('Cite at least one evidence entry for the edited structure before saving.'),
    )
  }
  return {
    kind: 'structure',
    participant_id: participantId,
    value: {
      state: 'reported',
      value: candidate.structure,
      evidence_ids: evidenceIds,
      origin: 'human',
    },
  }
}

/** Short line for the dialog header: what the reviewer is about to save. */
export function describeStructure(candidate: StructureCandidate): string {
  const smiles = candidate.structure.canonical_smiles
  if (smiles && smiles.trim() !== '') return smiles
  const mol = candidate.structure.molblock_v3000
  if (mol) return t('{n} lines of V3000 molfile', { n: mol.split('\n').length })
  return t('unresolved structure')
}
