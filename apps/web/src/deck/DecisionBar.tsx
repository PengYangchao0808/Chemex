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
import { t, useLang } from '../i18n'
import { StatusChip } from '../shell/StatusChip'

function Hint({ children }: { children: string }) {
  return <kbd className="cx-kbd">{children}</kbd>
}

export function DecisionBar({
  status, version, entryLabel, pending, canUndo, draft, error, claimLost, claimReady, onIntent, onRetryDraft,
  onDiscardDraft, onReclaim, onSaveRevision,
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
  onSaveRevision: () => void
}) {
  useLang() // re-render on language change
  // A decision needs a lease: submitting while the claim is still in flight would
  // fail on the server round-trip instead of here.
  const blocked = pending || !claimReady
  return (
    <footer className="deck-decision-bar" data-testid="deck-decision-bar" aria-label={t('Decisions')}>
      <div className="deck-decisions">
        <button
          type="button" className="cx-btn cx-btn-primary" data-testid="deck-verify"
          aria-label={t('Verify this entry (D or right arrow)')}
          disabled={blocked}
          onClick={() => onIntent({ kind: 'verify' })}
        >
          {t('Verify')} <Hint>D</Hint>
        </button>
        <button
          type="button" className="cx-btn" data-testid="deck-open-flag-menu"
          aria-label={t('Open the abnormality menu (A or left arrow)')}
          disabled={blocked}
          onClick={() => onIntent({ kind: 'open-flag-menu' })}
        >
          {t('Abnormality')} <Hint>A</Hint>
        </button>
        <button
          type="button" className="cx-btn" data-testid="deck-skip"
          aria-label={t('Skip this entry without writing anything (W or up arrow)')}
          disabled={pending}
          onClick={() => onIntent({ kind: 'skip' })}
        >
          {t('Skip')} <Hint>W</Hint>
        </button>
        <span className="deck-divider" aria-hidden="true" />
        <button
          type="button" className="cx-btn" data-testid="deck-prev"
          aria-label={t('Previous entry (K)')} disabled={pending}
          onClick={() => onIntent({ kind: 'browse', direction: -1 })}
        >
          ‹ {t('Prev')} <Hint>K</Hint>
        </button>
        <button
          type="button" className="cx-btn" data-testid="deck-next"
          aria-label={t('Next entry (J)')} disabled={pending}
          onClick={() => onIntent({ kind: 'browse', direction: 1 })}
        >
          {t('Next')} › <Hint>J</Hint>
        </button>
        <button
          type="button" className="cx-btn" data-testid="deck-edit"
          aria-label={t('Open the focused molecule editor (E)')} disabled={blocked}
          onClick={() => onIntent({ kind: 'open-editor' })}
        >
          {t('Edit molecule')} <Hint>E</Hint>
        </button>
        <button
          type="button" className="cx-btn" data-testid="deck-undo"
          aria-label={t('Undo my last decision (Ctrl+Z)')} disabled={blocked || !canUndo}
          onClick={() => onIntent({ kind: 'undo' })}
        >
          {t('Undo')} <Hint>Ctrl+Z</Hint>
        </button>
      </div>

      <div className="deck-statusline">
        <button type="button" className="cx-btn cx-btn-primary" data-testid="save-revision" disabled={blocked} onClick={onSaveRevision}>{t('Save revision')}</button>
        <StatusChip status={status} testId="deck-status" />
        <span className="cx-muted">{t('entry {label} · v{version}', { label: entryLabel, version })}</span>
        {pending ? (
          <span className="deck-saving" role="status" data-testid="deck-pending">{t('saving… awaiting ACK')}</span>
        ) : null}
        {!claimReady && !claimLost ? (
          <span className="cx-muted" data-testid="deck-claiming">{t('acquiring review lease…')}</span>
        ) : null}
        {claimLost ? (
          <span className="deck-failure" role="alert" data-testid="deck-claim-lost">
            {t('review lease lost')}
            <button type="button" className="cx-btn" data-testid="deck-reclaim" onClick={onReclaim}>
              {t('Re-claim paper')}
            </button>
          </span>
        ) : null}
        {error ? (
          <span className="deck-failure" role="alert" data-testid="deck-error">{error}</span>
        ) : null}
        {draft && !pending ? (
          <span className="deck-draft" data-testid="deck-draft">
            {t('draft kept ({kind})', { kind: draft.intent.kind })}
            <button type="button" className="cx-btn" data-testid="deck-retry-draft" onClick={onRetryDraft}>
              {t('Retry')}
            </button>
            <button type="button" className="cx-btn" data-testid="deck-discard-draft" onClick={onDiscardDraft}>
              {t('Discard')}
            </button>
          </span>
        ) : null}
      </div>
    </footer>
  )
}
