/**
 * Abnormality menu — the `A` / left-arrow / swipe-left branch.
 *
 * Two distinct outcomes, never one "reject" button:
 *  - `needs_fix` (待修): the entry is `flagged`; the machine extraction can be
 *    repaired and re-reviewed. It stays in the queue.
 *  - `reject` (排除): the entry is `rejected`; the reviewer rules it out of
 *    scope (or out of the paper) and it stops counting as work.
 * Each branch carries the frozen `DecisionTag` so the audit trail says *what*
 * was wrong, not just "flagged".
 */
import { useState } from 'react'
import type { DecisionTag } from '../../../../contracts/v2/model'
import { DECISION_TAGS } from '../../../../contracts/v2/model'
import type { DeckIntent } from './commands'
import { t, useLang } from '../i18n'

const NEEDS_FIX_TAGS: DecisionTag[] = ['structure', 'conditions', 'outcome', 'evidence']
const REJECT_TAGS: DecisionTag[] = [...DECISION_TAGS]

export type FlagMenuChoice =
  | Extract<DeckIntent, { kind: 'flag' }>
  | Extract<DeckIntent, { kind: 'reject' }>

export function FlagMenu({
  entryLabel, onChoose, onClose,
}: {
  entryLabel: string
  onChoose: (choice: FlagMenuChoice) => void
  onClose: () => void
}) {
  useLang() // re-render on language change
  const [note, setNote] = useState('')
  const trimmed = note.trim()

  return (
    <div className="deck-overlay" data-testid="flag-menu-overlay" role="presentation">
      <div
        className="deck-dialog"
        role="dialog"
        aria-modal="true"
        aria-label={t('Abnormality menu for entry {label}', { label: entryLabel })}
        data-testid="flag-menu"
      >
        <header className="deck-dialog-head">
          <h3 className="deck-h3">{t('Entry {label} — what is wrong?', { label: entryLabel })}</h3>
          <button type="button" className="cx-btn" data-testid="flag-menu-close" onClick={onClose}>
            {t('Close (Esc)')}
          </button>
        </header>

        <label className="cx-field">
          <span className="cx-label">{t('Note (optional)')}</span>
          <input
            className="cx-input"
            data-testid="flag-note"
            value={note}
            placeholder={t('What exactly needs fixing?')}
            onChange={(event) => setNote(event.target.value)}
          />
        </label>

        <section className="flag-group" data-testid="flag-group-needs-fix">
          <h4 className="deck-h4">{t('needs_fix (待修) — stays in the queue')}</h4>
          <p className="cx-muted">{t('Marks the entry `flagged` so the extraction can be repaired and re-reviewed.')}</p>
          <div className="flag-buttons">
            {NEEDS_FIX_TAGS.map((tag) => (
              <button
                key={tag}
                type="button"
                className="cx-btn"
                data-testid={`flag-needs-fix-${tag}`}
                onClick={() => onChoose({ kind: 'flag', tag })}
              >
                {tag}
              </button>
            ))}
          </div>
        </section>

        <section className="flag-group" data-testid="flag-group-reject">
          <h4 className="deck-h4">{t('reject (排除) — out of scope')}</h4>
          <p className="cx-muted">{t('Marks the entry `rejected`; it no longer counts as pending work.')}</p>
          <div className="flag-buttons">
            {REJECT_TAGS.map((tag) => (
              <button
                key={tag}
                type="button"
                className="cx-btn"
                data-testid={`flag-reject-${tag}`}
                onClick={() => onChoose({ kind: 'reject', tag, note: trimmed })}
              >
                {tag}
              </button>
            ))}
          </div>
        </section>
      </div>
    </div>
  )
}
