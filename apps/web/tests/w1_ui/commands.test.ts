/**
 * Deck command resolution: keyboard map, gesture gates, verify payload.
 *
 * These are the pure rules behind the gate "键盘/按钮/滑动提交同一命令" — the
 * integration test in `deck.test.tsx` proves the paths converge; this file
 * proves each path resolves to the intended intent in the first place.
 */
import { describe, expect, it } from 'vitest'
import type { Reaction } from '../../../../contracts/v2/model'
import {
  SWIPE_MIN_PX, SWIPE_MIN_RATIO, classifySwipe, isTextInputTarget,
  isWriteIntent, newClientOpId, resetClientOpIds, resolveDeckKey, validateVerifyChecks,
} from '../../src/deck/commands'
import { FakeAdapter } from './fakeAdapter'

const body = { tagName: 'BODY' }
const textInput = { tagName: 'INPUT', type: 'text' }
const textarea = { tagName: 'TEXTAREA' }
const noteInput = { tagName: 'INPUT', type: 'checkbox' }

function key(k: string, extra: Record<string, unknown> = {}) {
  return resolveDeckKey({ key: k, target: body, overlay: 'none', ...extra })
}

describe('deck keyboard map', () => {
  it('D / → verify, A / ← open the abnormality menu, W / ↑ skip', () => {
    expect(key('d')).toEqual({ kind: 'verify' })
    expect(key('D')).toEqual({ kind: 'verify' })
    expect(key('ArrowRight')).toEqual({ kind: 'verify' })
    expect(key('a')).toEqual({ kind: 'open-flag-menu' })
    expect(key('ArrowLeft')).toEqual({ kind: 'open-flag-menu' })
    expect(key('w')).toEqual({ kind: 'skip' })
    expect(key('ArrowUp')).toEqual({ kind: 'skip' })
  })

  it('J / K browse, E opens the editor, Ctrl+Z undoes', () => {
    expect(key('j')).toEqual({ kind: 'browse', direction: 1 })
    expect(key('K')).toEqual({ kind: 'browse', direction: -1 })
    expect(key('e')).toEqual({ kind: 'open-editor' })
    expect(key('z', { ctrlKey: true })).toEqual({ kind: 'undo' })
    expect(key('z', { metaKey: true })).toEqual({ kind: 'undo' })
    expect(key('Z', { ctrlKey: true, shiftKey: true })).toBeNull()
  })

  it('ignores modified chords apart from undo, and unknown keys', () => {
    expect(key('d', { ctrlKey: true })).toBeNull()
    expect(key('a', { altKey: true })).toBeNull()
    expect(key('q')).toBeNull()
    expect(key('1')).toBeNull()
  })

  it('never fires a decision from an open overlay, but Escape closes it', () => {
    for (const overlay of ['flag-menu', 'editor', 'zoom'] as const) {
      expect(resolveDeckKey({ key: 'd', target: body, overlay })).toBeNull()
      expect(resolveDeckKey({ key: 'a', target: body, overlay })).toBeNull()
      expect(resolveDeckKey({ key: 'Escape', target: body, overlay })).toEqual({ kind: 'close-overlay' })
    }
  })

  it('text fields swallow shortcuts so typing a note cannot decide an entry', () => {
    expect(isTextInputTarget(textInput)).toBe(true)
    expect(isTextInputTarget(textarea)).toBe(true)
    expect(isTextInputTarget(noteInput)).toBe(false)
    expect(resolveDeckKey({ key: 'd', target: textInput, overlay: 'none' })).toBeNull()
    expect(resolveDeckKey({ key: 'a', target: textarea, overlay: 'none' })).toBeNull()
    expect(resolveDeckKey({ key: 'Escape', target: textarea, overlay: 'none' })).toEqual({
      kind: 'close-overlay',
    })
  })
})

describe('deck swipe classifier', () => {
  it('needs 72 px of dominant-axis travel', () => {
    expect(SWIPE_MIN_PX).toBe(72)
    expect(classifySwipe({ x: 71, y: 0 })).toBeNull()
    expect(classifySwipe({ x: 72, y: 0 })).toBe('verify')
    expect(classifySwipe({ x: -72, y: 0 })).toBe('flag-menu')
    expect(classifySwipe({ x: 0, y: -72 })).toBe('skip')
    expect(classifySwipe({ x: 0, y: 72 })).toBeNull()
  })

  it('needs a 1.25 axis ratio, so a diagonal drag does nothing', () => {
    expect(SWIPE_MIN_RATIO).toBe(1.25)
    expect(classifySwipe({ x: 100, y: 80 })).toBe('verify') // ratio is exactly the floor
    expect(classifySwipe({ x: 100, y: 81 })).toBeNull()
    expect(classifySwipe({ x: 90, y: 80 })).toBeNull()
    expect(classifySwipe({ x: -100, y: 60 })).toBe('flag-menu')
    // Vertical dominance uses the same ratio: a shallow up-left drag is not a skip.
    expect(classifySwipe({ x: 70, y: -100 })).toBe('skip')
    expect(classifySwipe({ x: 90, y: -100 })).toBeNull()
  })

  it('only the three decision gestures exist; swipe down is a no-op', () => {
    for (const offset of [{ x: 0, y: 120 }, { x: 120, y: 0 }, { x: -120, y: 0 }, { x: 0, y: -120 }]) {
      const gesture = classifySwipe(offset)
      if (gesture !== null) expect(['verify', 'flag-menu', 'skip']).toContain(gesture)
    }
    expect(classifySwipe({ x: 0, y: 120 })).toBeNull()
  })
})

describe('deck write intents', () => {
  it('classifies which intents reach the adapter', () => {
    expect(isWriteIntent({ kind: 'verify' })).toBe(true)
    expect(isWriteIntent({ kind: 'flag', tag: 'structure' })).toBe(true)
    expect(isWriteIntent({ kind: 'reject', tag: 'out_of_scope', note: '' })).toBe(true)
    expect(isWriteIntent({ kind: 'undo' })).toBe(true)
    expect(isWriteIntent({ kind: 'skip' })).toBe(false)
    expect(isWriteIntent({ kind: 'browse', direction: 1 })).toBe(false)
    expect(isWriteIntent({ kind: 'open-editor' })).toBe(false)
    expect(isWriteIntent({ kind: 'edit', changes: [{ kind: 'checks', value: new FakeAdapter().reactionsOf('p05')[0]!.checks }], note: null })).toBe(true)
    expect(isWriteIntent({ kind: 'open-flag-menu' })).toBe(false)
  })

  it('mints unique client_op_ids for distinct actions', () => {
    resetClientOpIds()
    const first = newClientOpId()
    const second = newClientOpId()
    expect(first).not.toBe(second)
    expect(first).toMatch(/^op_/)
  })

  it('accepts only explicit, sourced human checks and never manufactures a decision', () => {
    const adapter = new FakeAdapter()
    const reaction = adapter.reactionsOf('p05')[0]! as Reaction
    const evidence = reaction.evidence[0]!.evidence_id
    const valid = Object.fromEntries(Object.keys(reaction.checks).map((key) => [key, {
      result: 'matched', evidence_ids: [evidence], reason: null,
    }])) as Reaction['checks']
    expect(validateVerifyChecks(valid, new Set([evidence]))).toBeNull()
    expect(valid.structures.result).toBe('matched')

    const unchecked = { ...valid, structures: { result: 'unchecked', evidence_ids: [], reason: null } } as Reaction['checks']
    expect(validateVerifyChecks(unchecked, new Set([evidence]))).toContain('Choose a result')
    const needsFix = { ...valid, outcomes: { result: 'needs_fix', evidence_ids: [evidence], reason: null } } as Reaction['checks']
    expect(validateVerifyChecks(needsFix, new Set([evidence]))).toContain('needs_fix')
    const unsourced = { ...valid, provenance: { result: 'matched', evidence_ids: [], reason: ' ' } } as Reaction['checks']
    expect(validateVerifyChecks(unsourced, new Set([evidence]))).toContain('explicit reason')
    const foreign = { ...valid, structures: { result: 'matched', evidence_ids: ['ev_missing'], reason: null } } as Reaction['checks']
    expect(validateVerifyChecks(foreign, new Set([evidence]))).toContain('not on this card')
  })
})
