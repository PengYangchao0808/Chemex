/**
 * Editor draft persistence (`sessionStorage`).
 *
 * The deck already persists review-command drafts (W1-B `deck/draft.ts`); this is
 * a different kind of draft: an *unsubmitted molblock*. It exists because the
 * gate "版本冲突只保留草稿" means the reviewer's drawing survives a rejected
 * write and a closed dialog — losing 30 minutes of structure editing to a 409 is
 * the failure mode this module prevents.
 *
 * Keys are per participant (not per reaction) so editing the product cannot
 * overwrite the substrate's draft.
 */
import type { CandidateSource } from './types'

export interface EditorDraft {
  block: string
  smiles: string | null
  participantId: string | null
  /** Version the reviewer was looking at when they started drawing. */
  expectedVersion: number
  source: CandidateSource | 'editor'
  savedAt: string
}

export function editorDraftKey(reactionId: string, participantId: string | null): string {
  return `chemex.editor.draft.${reactionId}.${participantId ?? 'unassigned'}`
}

export function defaultEditorDraftStorage(): Storage | null {
  try {
    return typeof window === 'undefined' ? null : window.sessionStorage
  } catch {
    // Private mode / blocked storage: the dialog still works, it just forgets.
    return null
  }
}

export function loadEditorDraft(
  storage: Storage | null,
  reactionId: string,
  participantId: string | null,
): EditorDraft | null {
  if (!storage) return null
  try {
    const raw = storage.getItem(editorDraftKey(reactionId, participantId))
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<EditorDraft>
    if (typeof parsed.block !== 'string' || parsed.block.trim() === '') return null
    if (typeof parsed.expectedVersion !== 'number') return null
    return {
      block: parsed.block,
      smiles: typeof parsed.smiles === 'string' ? parsed.smiles : null,
      participantId: typeof parsed.participantId === 'string' ? parsed.participantId : null,
      expectedVersion: parsed.expectedVersion,
      source: (parsed.source ?? 'editor') as EditorDraft['source'],
      savedAt: typeof parsed.savedAt === 'string' ? parsed.savedAt : new Date(0).toISOString(),
    }
  } catch {
    return null
  }
}

export function saveEditorDraft(
  storage: Storage | null,
  reactionId: string,
  draft: EditorDraft,
): void {
  if (!storage) return
  try {
    storage.setItem(editorDraftKey(reactionId, draft.participantId), JSON.stringify(draft))
  } catch {
    // Quota exceeded: never block the editor because a cache write failed.
  }
}

export function clearEditorDraft(
  storage: Storage | null,
  reactionId: string,
  participantId: string | null,
): void {
  if (!storage) return
  try {
    storage.removeItem(editorDraftKey(reactionId, participantId))
  } catch {
    // Ignored on purpose: see saveEditorDraft.
  }
}
