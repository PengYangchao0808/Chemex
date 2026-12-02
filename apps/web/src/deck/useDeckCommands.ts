/**
 * Deck keyboard + gesture wiring.
 *
 * `useDeckCommands` is the *only* place the deck listens for input, and it never
 * decides anything itself: it resolves a key or a drag into a `DeckIntent` and
 * hands it to `AuditDeck.dispatchCommand`. Buttons call the same function, which
 * is how "keyboard, button and swipe submit one command" is structurally true
 * rather than a coincidence.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import type { DeckIntent, Overlay, SwipeGesture } from './commands'
import { classifySwipe, resolveDeckKey } from './commands'

export interface UseDeckCommandsOptions {
  /** False while the deck has nothing to act on (loading, error, no lease). */
  enabled: boolean
  overlay: Overlay
  onIntent: (intent: DeckIntent) => void
}

export interface DeckCommands {
  /** Motion drag end -> decision. Same thresholds as the keyboard path. */
  onSwipe: (offset: { x: number; y: number }) => void
  /** Last gesture classified, exposed for the deck's own hint line. */
  lastGesture: SwipeGesture | null
}

export function useDeckCommands({ enabled, overlay, onIntent }: UseDeckCommandsOptions): DeckCommands {
  const [lastGesture, setLastGesture] = useState<SwipeGesture | null>(null)
  const intentRef = useRef(onIntent)
  intentRef.current = onIntent
  const overlayRef = useRef(overlay)
  overlayRef.current = overlay

  useEffect(() => {
    if (!enabled || typeof window === 'undefined') return
    const onKeyDown = (event: KeyboardEvent): void => {
      if (event.repeat) return
      const intent = resolveDeckKey({
        key: event.key,
        target: event.target,
        overlay: overlayRef.current,
        ctrlKey: event.ctrlKey,
        metaKey: event.metaKey,
        altKey: event.altKey,
        shiftKey: event.shiftKey,
      })
      if (!intent) return
      // Only claim the key when the deck actually used it, so scrolling, tabbing
      // and text editing keep their native behaviour.
      event.preventDefault()
      intentRef.current(intent)
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [enabled])

  const onSwipe = useCallback((offset: { x: number; y: number }) => {
    const gesture = classifySwipe(offset)
    if (!gesture) {
      setLastGesture(null)
      return
    }
    setLastGesture(gesture)
    if (gesture === 'verify') intentRef.current({ kind: 'verify' })
    else if (gesture === 'flag-menu') intentRef.current({ kind: 'open-flag-menu' })
    else intentRef.current({ kind: 'skip' })
  }, [])

  return { onSwipe, lastGesture }
}
