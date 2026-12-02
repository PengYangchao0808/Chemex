/**
 * Refresh-safe decision drafts.
 *
 * A submitted-but-unacknowledged decision is the only state the reviewer cannot
 * afford to lose: a version conflict or a dropped connection must not throw away
 * what they just decided. The draft is written to `sessionStorage` *before* the
 * request leaves, carries its own `client_op_id` (so a retry replays the same
 * operation instead of minting a second one), and is cleared only on ACK.
 */
import type { Checks, DecisionTag, Id } from '../../../../contracts/v2/model'

export type DraftIntent =
  | { kind: 'verify'; checks: Checks }
  | { kind: 'flag'; tag: DecisionTag; note: string | null }
  | { kind: 'reject'; tag: DecisionTag; note: string }
  | { kind: 'undo'; target_event_id: Id }

export interface DeckDraft {
  reaction_id: Id
  client_op_id: string
  expected_version: number
  intent: DraftIntent
  created_at: string
  /** Last failure that kept the draft alive; cleared on a successful ACK. */
  last_error: string | null
}

const PREFIX = 'chemex.deck.draft.'

export function draftKey(reactionId: Id): string {
  return `${PREFIX}${reactionId}`
}

/** `sessionStorage` when the host allows it; the deck then works in-memory only. */
export function defaultDraftStorage(): Storage | null {
  try {
    if (typeof window === 'undefined' || !window.sessionStorage) return null
    const probe = 'chemex.probe'
    window.sessionStorage.setItem(probe, '1')
    window.sessionStorage.removeItem(probe)
    return window.sessionStorage
  } catch {
    return null
  }
}

export function saveDraft(storage: Storage | null, draft: DeckDraft): void {
  if (!storage) return
  try {
    storage.setItem(draftKey(draft.reaction_id), JSON.stringify(draft))
  } catch {
    // Quota or a host that revoked storage: the in-memory draft still applies.
  }
}

export function loadDraft(storage: Storage | null, reactionId: Id): DeckDraft | null {
  if (!storage) return null
  try {
    const raw = storage.getItem(draftKey(reactionId))
    if (!raw) return null
    const parsed: unknown = JSON.parse(raw)
    if (typeof parsed !== 'object' || parsed === null) return null
    const draft = parsed as DeckDraft
    if (draft.reaction_id !== reactionId || typeof draft.client_op_id !== 'string') return null
    if (typeof draft.expected_version !== 'number' || typeof draft.intent !== 'object') return null
    return draft
  } catch {
    return null
  }
}

export function clearDraft(storage: Storage | null, reactionId: Id): void {
  if (!storage) return
  try {
    storage.removeItem(draftKey(reactionId))
  } catch {
    // ignore: a failed cleanup must never break the ACK path
  }
}
