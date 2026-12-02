/**
 * Pure command layer of the audit deck.
 *
 * Every input path — keyboard, on-screen button, Motion swipe — resolves to one
 * `DeckIntent`, and `AuditDeck.dispatchCommand` is the single place that turns an
 * intent into (at most) one `ReviewCommand`. Keeping the resolution pure is what
 * lets the gate assert "keyboard, button and swipe produce the same command".
 */
import type { Checks, DecisionTag, Edit } from '../../../../contracts/v2/model'
import { t } from '../i18n'

export type DeckIntent =
  /** D / → / swipe right: approve the four explicitly reviewed checks. */
  | { kind: 'verify' }
  /** A / ← / swipe left: open the abnormality menu (needs_fix vs reject). */
  | { kind: 'open-flag-menu' }
  /** needs_fix branch of the menu. */
  | { kind: 'flag'; tag: DecisionTag }
  /** reject (排除) branch of the menu. */
  | { kind: 'reject'; tag: DecisionTag; note: string }
  /** W / ↑ / swipe up: browse away. Never writes. */
  | { kind: 'skip' }
  /** J / K: previous / next entry. Never writes. */
  | { kind: 'browse'; direction: -1 | 1 }
  /** E: open the injected focused-molecule editor. Never writes. */
  | { kind: 'open-editor' }
  /** Structure, pose, conditions, outcomes and checks share this write path. */
  | { kind: 'edit'; changes: [Edit, ...Edit[]]; note: string | null }
  /** Ctrl+Z: compensating `undo` event for the reviewer's last decision. */
  | { kind: 'undo' }
  /** Escape: close a menu / editor / zoom. Never writes. */
  | { kind: 'close-overlay' }

/** Intents that must reach the adapter as a `ReviewCommand`. */
export function isWriteIntent(intent: DeckIntent): boolean {
  return intent.kind === 'verify' || intent.kind === 'flag' || intent.kind === 'reject'
    || intent.kind === 'undo' || intent.kind === 'edit'
}

export type Overlay = 'none' | 'flag-menu' | 'editor' | 'conditions' | 'zoom'

export interface DeckKeyInput {
  key: string
  target: unknown
  overlay: Overlay
  ctrlKey?: boolean
  metaKey?: boolean
  altKey?: boolean
  shiftKey?: boolean
}

/** Same rule as the V1 baseline (`keymap.isTextInputTarget`). */
export function isTextInputTarget(target: unknown): boolean {
  if (!target || typeof target !== 'object') return false
  const element = target as { tagName?: unknown; type?: unknown; isContentEditable?: unknown }
  const tag = String(element.tagName ?? '').toUpperCase()
  if (tag === 'TEXTAREA' || tag === 'SELECT') return true
  if (tag === 'INPUT') {
    const type = String(element.type ?? 'text').toLowerCase()
    return !['button', 'checkbox', 'radio', 'submit', 'reset', 'file', 'range', 'color'].includes(type)
  }
  return element.isContentEditable === true
}

/**
 * Resolve one keydown to an intent.
 *
 * Rules:
 * - an open overlay (flag menu, editor, zoom) owns every key except Escape: a
 *   decision must never fire from behind a modal;
 * - a text field swallows deck shortcuts (but not Escape), so typing a note can
 *   never flag an entry by accident;
 * - modified chords are ignored except `Ctrl+Z` / `Cmd+Z`;
 * - the deck never `preventDefault`s on a key it does not use.
 */
export function resolveDeckKey(input: DeckKeyInput): DeckIntent | null {
  const key = typeof input.key === 'string' ? input.key : ''
  const lowered = key.length === 1 ? key.toLowerCase() : key

  if (input.overlay !== 'none') {
    return key === 'Escape' ? { kind: 'close-overlay' } : null
  }
  if (isTextInputTarget(input.target)) {
    return key === 'Escape' ? { kind: 'close-overlay' } : null
  }
  if (input.ctrlKey || input.metaKey) {
    return lowered === 'z' && !input.shiftKey ? { kind: 'undo' } : null
  }
  if (input.altKey) return null

  switch (lowered) {
    case 'd':
    case 'ArrowRight':
      return { kind: 'verify' }
    case 'a':
    case 'ArrowLeft':
      return { kind: 'open-flag-menu' }
    case 'w':
    case 'ArrowUp':
      return { kind: 'skip' }
    case 'j':
      return { kind: 'browse', direction: 1 }
    case 'k':
      return { kind: 'browse', direction: -1 }
    case 'e':
      return { kind: 'open-editor' }
    case 'Escape':
      return { kind: 'close-overlay' }
    default:
      return null
  }
}

export type SwipeGesture = 'verify' | 'flag-menu' | 'skip'

/** Minimum travel of the dominant axis, in CSS pixels. */
export const SWIPE_MIN_PX = 72
/** Minimum dominance of the main axis over the cross axis. */
export const SWIPE_MIN_RATIO = 1.25

/**
 * Classify a drag offset.
 * Both gates must pass: at least 72 px on the main axis **and** a main/cross
 * ratio of at least 1.25. A diagonal flick therefore does nothing, which is
 * what stops an accidental scroll from flagging an entry.
 */
export function classifySwipe(offset: { x: number; y: number }): SwipeGesture | null {
  const absX = Math.abs(offset.x)
  const absY = Math.abs(offset.y)
  const horizontal = absX >= absY
  const main = horizontal ? absX : absY
  const cross = horizontal ? absY : absX
  if (main < SWIPE_MIN_PX) return null
  if (main / Math.max(cross, 1) < SWIPE_MIN_RATIO) return null
  if (horizontal) return offset.x > 0 ? 'verify' : 'flag-menu'
  return offset.y < 0 ? 'skip' : null
}

let opCounter = 0

/** One user action = one `client_op_id`. Retries must reuse the same value. */
export function newClientOpId(prefix = 'op'): string {
  opCounter += 1
  return `${prefix}_${Date.now().toString(36)}_${opCounter.toString(36)}`
}

/** Test seam: reset the monotonic counter between cases. */
export function resetClientOpIds(): void {
  opCounter = 0
}

export const CHECK_KEYS = ['structures', 'conditions', 'outcomes', 'provenance'] as const

/**
 * Validate only what the reviewer explicitly selected. This function never
 * upgrades `unchecked`, invents `matched`, or writes a rationale on their behalf.
 */
export function validateVerifyChecks(checks: Checks, validEvidenceIds: ReadonlySet<string>): string | null {
  for (const key of CHECK_KEYS) {
    const check = checks[key]
    if (!check || check.result === 'unchecked') return t('Choose a result for {key} before verifying.', { key })
    if (check.result === 'needs_fix') return t('Resolve {key} (currently needs_fix) before verifying.', { key })
    const unknown = check.evidence_ids.filter((id) => !validEvidenceIds.has(id))
    if (unknown.length > 0) return t('{key} references evidence that is not on this card: {ids}.', { key, ids: unknown.join(', ') })
    if (check.evidence_ids.length === 0 && !check.reason?.trim()) {
      return t('{key} has no evidence selected; enter an explicit reason.', { key })
    }
  }
  return null
}
