import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  activeKeyboardScopes, isKeyboardScopeHeld, pushKeyboardScope,
} from '../../src/editor/keyboardScope'

function press(key: string, target: EventTarget = document.body): KeyboardEvent {
  const event = new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true })
  target.dispatchEvent(event)
  return event
}

/** Stands in for W1-B's `useDeckCommands` window listener. */
function deckLikeListener(seen: string[]): (event: KeyboardEvent) => void {
  return (event: KeyboardEvent) => {
    seen.push(event.key)
  }
}

afterEach(() => {
  // Release anything a failing assertion left behind so the next test starts clean.
  while (activeKeyboardScopes() > 0) {
    const release = pushKeyboardScope({ onEscape: () => undefined })
    release()
    break
  }
})

describe('keyboardScope', () => {
  it('claims Escape in the capture phase before the deck can react', () => {
    const released: string[] = []
    const deck = deckLikeListener(released)
    window.addEventListener('keydown', deck)
    const onEscape = vi.fn()
    const release = pushKeyboardScope({ onEscape })
    try {
      const event = press('Escape')
      expect(onEscape).toHaveBeenCalledTimes(1)
      expect(released).toEqual([])
      expect(event.defaultPrevented).toBe(true)
    } finally {
      release()
      window.removeEventListener('keydown', deck)
    }
  })

  it('lets drawing and decision keys through (the deck ignores them while an overlay is open)', () => {
    const released: string[] = []
    const deck = deckLikeListener(released)
    window.addEventListener('keydown', deck)
    const onEscape = vi.fn()
    const release = pushKeyboardScope({ onEscape })
    try {
      for (const key of ['v', 'b', 'r', 'c', 'd', 'a', 'w', 'j', 'k']) press(key)
      expect(onEscape).not.toHaveBeenCalled()
      // The keys still bubble: Ketcher needs them, and the deck's own overlay
      // rule (`resolveDeckKey` returns null unless Escape) is what prevents a
      // decision. This assertion pins that we do not swallow them.
      expect(released).toEqual(['v', 'b', 'r', 'c', 'd', 'a', 'w', 'j', 'k'])
    } finally {
      release()
      window.removeEventListener('keydown', deck)
    }
  })

  it('only the top of a nested stack handles Escape', () => {
    const requests: string[] = []
    const releaseOuter = pushKeyboardScope({ onEscape: () => requests.push('outer') })
    const releaseInner = pushKeyboardScope({ onEscape: () => requests.push('inner') })
    try {
      press('Escape')
      expect(requests).toEqual(['inner'])
      releaseInner()
      press('Escape')
      expect(requests).toEqual(['inner', 'outer'])
    } finally {
      releaseOuter()
      releaseInner()
    }
  })

  it('release is idempotent and restores the previous scope', () => {
    const requests: string[] = []
    const releaseOuter = pushKeyboardScope({ onEscape: () => requests.push('outer') })
    const releaseInner = pushKeyboardScope({ onEscape: () => requests.push('inner') })
    releaseInner()
    releaseInner()
    press('Escape')
    expect(requests).toEqual(['outer'])
    releaseOuter()
    expect(isKeyboardScopeHeld()).toBe(false)
  })

  it('20 open/close cycles leave no keydown listener behind', () => {
    const added: Array<{ type: string; capture: boolean }> = []
    const removed: Array<{ type: string; capture: boolean }> = []
    // jsdom's EventTarget prototype methods reject a detached `this`, so keep
    // bound originals before the spies replace them.
    const originalAdd = window.addEventListener.bind(window)
    const originalRemove = window.removeEventListener.bind(window)
    const addSpy = vi.spyOn(window, 'addEventListener').mockImplementation(((
      type: string, listener: EventListenerOrEventListenerObject, options?: boolean | AddEventListenerOptions,
    ) => {
      added.push({ type, capture: options === true || (typeof options === 'object' && options.capture === true) })
      originalAdd(type, listener, options)
    }) as typeof window.addEventListener)
    const removeSpy = vi.spyOn(window, 'removeEventListener').mockImplementation(((
      type: string, listener: EventListenerOrEventListenerObject, options?: boolean | EventListenerOptions,
    ) => {
      removed.push({ type, capture: options === true || (typeof options === 'object' && options.capture === true) })
      originalRemove(type, listener, options)
    }) as typeof window.removeEventListener)

    try {
      for (let index = 0; index < 20; index += 1) {
        const release = pushKeyboardScope({ onEscape: () => undefined })
        expect(isKeyboardScopeHeld()).toBe(true)
        release()
        expect(isKeyboardScopeHeld()).toBe(false)
      }
      expect(activeKeyboardScopes()).toBe(0)
      const addedKeydown = added.filter((entry) => entry.type === 'keydown')
      const removedKeydown = removed.filter((entry) => entry.type === 'keydown')
      // Every listener this module installs is removed again: no residue after
      // twenty open/close cycles.
      expect(addedKeydown.length).toBeGreaterThanOrEqual(1)
      expect(addedKeydown.length).toBe(removedKeydown.length)
      expect(addedKeydown.every((entry) => entry.capture)).toBe(true)
      // And a stray Escape after the last close reaches nobody.
      const late = vi.fn()
      const lateRelease = pushKeyboardScope({ onEscape: late })
      press('Escape')
      expect(late).toHaveBeenCalledTimes(1)
      lateRelease()
    } finally {
      addSpy.mockRestore()
      removeSpy.mockRestore()
    }
  })
})
