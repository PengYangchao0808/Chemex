/**
 * W2-B · Modal keyboard ownership.
 *
 * Two things must hold while the structure editor is open:
 *
 * 1. `Escape` closes *the dialog*, not the deck behind it. The deck listens for
 *    `keydown` on `window` and maps Escape to `close-overlay`, so the dialog has
 *    to claim Escape in the capture phase — before that bubbled listener — or a
 *    half-edited molecule would be unmounted by a stray keypress.
 * 2. Drawing shortcuts (`v`, `b`, `r`, `c`, …) must never turn into a review
 *    decision. The deck already ignores every key except Escape while an overlay
 *    is open (`resolveDeckKey`), and this module keeps the other half of the
 *    contract testable: it is the single place that decides which *dialog* owns
 *    Escape, including the nested "keep draft / discard" prompt.
 *
 * The scope is a stack, not a boolean, because the discard prompt is a modal on
 * top of a modal: `Escape` must cancel the prompt and keep the editor open.
 */

export interface KeyboardScopeOptions {
  /** Runs when this scope is the top of the stack and Escape is pressed. */
  onEscape: () => void
}

interface ScopeEntry {
  readonly id: number
  readonly onEscape: () => void
}

const stack: ScopeEntry[] = []
let nextId = 1
let listening = false

function topScope(): ScopeEntry | undefined {
  return stack.length > 0 ? stack[stack.length - 1] : undefined
}

/**
 * Capture-phase handler. It runs before the deck's bubbled `keydown` listener,
 * so claiming Escape here is what stops the deck from closing the overlay and
 * losing an unsubmitted molecule.
 */
function onKeyDownCapture(event: KeyboardEvent): void {
  if (event.key !== 'Escape') return
  const scope = topScope()
  if (!scope) return
  event.preventDefault()
  event.stopPropagation()
  // A second listener on the same node would still fire; the deck's listener is
  // on `window` *bubble*, which the stop above already prevents.
  scope.onEscape()
}

function startListening(): void {
  if (listening || typeof window === 'undefined') return
  window.addEventListener('keydown', onKeyDownCapture, true)
  listening = true
}

function stopListening(): void {
  if (!listening || typeof window === 'undefined') return
  window.removeEventListener('keydown', onKeyDownCapture, true)
  listening = false
}

/**
 * Claims modal keyboard ownership until the returned function is called.
 * Release is idempotent and order-independent, so a crashed render path cannot
 * leave a stale listener behind (the gate asserts 20 open/close cycles end at
 * zero listeners).
 */
export function pushKeyboardScope(options: KeyboardScopeOptions): () => void {
  const entry: ScopeEntry = { id: nextId, onEscape: options.onEscape }
  nextId += 1
  stack.push(entry)
  startListening()
  let released = false
  return () => {
    if (released) return
    released = true
    const index = stack.findIndex((candidate) => candidate.id === entry.id)
    if (index !== -1) stack.splice(index, 1)
    if (stack.length === 0) stopListening()
  }
}

/** Number of scopes currently held — used by tests and by the deck's badge. */
export function activeKeyboardScopes(): number {
  return stack.length
}

/** True while any modal owns the keyboard (i.e. the deck must not decide). */
export function isKeyboardScopeHeld(): boolean {
  return stack.length > 0
}
