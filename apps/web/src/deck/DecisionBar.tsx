/**
 * The persistent decision bar at the bottom of the deck.
 *
 * Every control here calls `dispatchCommand` with the same `DeckIntent` the
 * keyboard and the swipe produce. Nothing submits by itself: the bar only
 * renders state — `saving` while an ACK is outstanding, the failure reason when
 * one arrives, and the kept draft with an explicit retry.
 */
import type { Status } from '../../../../contracts/v2/model'
import type { DeckIntent } from './commands'
import type { DeckDraft } from './draft'
import { StatusChip } from '../shell/StatusChip'

function Hint({ children }: { children: string }) {
  return <kbd className="cx-kbd">{children}</kbd>
}

export function DecisionBar({
  status, version, entryLabel, pending, canUndo, draft, error, claimLost, claimReady, onIntent, onRetryDraft,
  onDiscardDraft, onReclaim,
}: {
  status: Status
  version: number
  entryLabel: string
  pending: boolean
  canUndo: boolean
  draft: DeckDraft | null
  error: string | null
  claimLost: boolean
  claimReady: boolean
  onIntent: (intent: DeckIntent) => void
  onRetryDraft: () => void
  onDiscardDraft: () => void
  onReclaim: () => void
}) {
  // A decision needs a lease: submitting while the claim is still in flight would
  // fail on the server round-trip instead of here.
  const blocked = pending || !claimReady
  return (
    <footer className="deck-decision-bar" data-testid="deck-decision-bar" aria-label="Decisions">
      <div className="deck-decisions">
        <button
          type="button" className="cx-btn cx-btn-primary" data-testid="deck-verify"
          aria-label="Verify this entry (D or right arrow)"
          disabled={blocked}
          onClick={() => onIntent({ kind: 'verify' })}
        >
          Verify <Hint>D</Hint>
        </button>
        <button
          type="button" className="cx-btn" data-testid="deck-open-flag-menu"
          aria-label="Open the abnormality menu (A or left arrow)"
          disabled={blocked}
          onClick={() => onIntent({ kind: 'open-flag-menu' })}
        >
          Abnormality <Hint>A</Hint>
        </button>
        <button
          type="button" className="cx-btn" data-testid="deck-skip"
          aria-label="Skip this entry without writing anything (W or up arrow)"
          disabled={pending}
          onClick={() => onIntent({ kind: 'skip' })}
        >
          Skip <Hint>W</Hint>
        </button>
        <span className="deck-divider" aria-hidden="true" />
        <button
          type="button" className="cx-btn" data-testid="deck-prev"
          aria-label="Previous entry (K)" disabled={pending}
          onClick={() => onIntent({ kind: 'browse', direction: -1 })}
        >
          ‹ Prev <Hint>K</Hint>
        </button>
        <button
          type="button" className="cx-btn" data-testid="deck-next"
          aria-label="Next entry (J)" disabled={pending}
          onClick={() => onIntent({ kind: 'browse', direction: 1 })}
        >
          Next › <Hint>J</Hint>
        </button>
        <button
          type="button" className="cx-btn" data-testid="deck-edit"
          aria-label="Open the focused molecule editor (E)" disabled={blocked}
          onClick={() => onIntent({ kind: 'open-editor' })}
        >
          Edit molecule <Hint>E</Hint>
        </button>
        <button
          type="button" className="cx-btn" data-testid="deck-undo"
          aria-label="Undo my last decision (Ctrl+Z)" disabled={blocked || !canUndo}
          onClick={() => onIntent({ kind: 'undo' })}
        >
          Undo <Hint>Ctrl+Z</Hint>
        </button>
      </div>

      <div className="deck-statusline">
        <StatusChip status={status} testId="deck-status" />
        <span className="cx-muted">entry {entryLabel} · v{version}</span>
        {pending ? (
          <span className="deck-saving" role="status" data-testid="deck-pending">saving… awaiting ACK</span>
        ) : null}
        {!claimReady && !claimLost ? (
          <span className="cx-muted" data-testid="deck-claiming">acquiring review lease…</span>
        ) : null}
        {claimLost ? (
          <span className="deck-failure" role="alert" data-testid="deck-claim-lost">
            review lease lost
            <button type="button" className="cx-btn" data-testid="deck-reclaim" onClick={onReclaim}>
              Re-claim paper
            </button>
          </span>
        ) : null}
        {error ? (
          <span className="deck-failure" role="alert" data-testid="deck-error">{error}</span>
        ) : null}
        {draft && !pending ? (
          <span className="deck-draft" data-testid="deck-draft">
            draft kept ({draft.intent.kind})
            <button type="button" className="cx-btn" data-testid="deck-retry-draft" onClick={onRetryDraft}>
              Retry
            </button>
            <button type="button" className="cx-btn" data-testid="deck-discard-draft" onClick={onDiscardDraft}>
              Discard
            </button>
          </span>
        ) : null}
      </div>
    </footer>
  )
}
