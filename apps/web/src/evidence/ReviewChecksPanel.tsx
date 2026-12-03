/** Human-controlled review checks. No result or rationale is auto-filled. */
import { useState } from 'react'
import type { Check, Checks, Reaction } from '../../../../contracts/v2/model'
import { CHECK_KEYS, validateVerifyChecks } from '../deck/commands'
import { t, useLang } from '../i18n'

const RESULTS: Check['result'][] = ['unchecked', 'matched', 'not_reported', 'needs_fix']

export function ReviewChecksPanel({ reaction, checks, onChange, onSave, disabled = false }: {
  reaction: Reaction
  checks: Checks
  onChange: (checks: Checks) => void
  onSave: (checks: Checks) => void
  disabled?: boolean
}) {
  useLang()
  const [notesOpen, setNotesOpen] = useState<Partial<Record<keyof Checks, boolean>>>({})
  const update = (key: keyof Checks, patch: Partial<Check>) => onChange({ ...checks, [key]: { ...checks[key], ...patch } })
  const validation = validateVerifyChecks(checks, new Set(reaction.evidence.map((item) => item.evidence_id)))
  return (
    <fieldset className="review-checks" data-testid="review-checks" disabled={disabled}>
      <legend>{t('Human checks')}</legend>
      {CHECK_KEYS.map((key) => {
        const check = checks[key]
        return (
          <div className="review-check" data-testid={`review-check-${key}`} key={key}>
            <div className="review-check-main">
              <span className="review-check-label">{t(key)}</span>
              {/* Kept as the form model and automation seam; visible controls are segmented buttons. */}
              <select id={`check-result-${key}`} className="cx-form-model" tabIndex={-1} aria-hidden="true"
                data-testid={`check-result-${key}`} value={check.result}
                onChange={(event) => update(key, { result: event.target.value as Check['result'] })}>
                <option value="unchecked">{t('unchecked — choose explicitly')}</option>
                <option value="matched">{t('matched')}</option>
                <option value="not_reported">{t('not_reported')}</option>
                <option value="needs_fix">{t('needs_fix')}</option>
              </select>
              <div className="review-segment" role="group" aria-label={t(key)}>
                {RESULTS.map((result) => <button key={result} type="button" aria-pressed={check.result === result}
                  className={`review-segment-option review-segment-${result}`} onClick={() => update(key, { result })}>
                  {t(result === 'unchecked' ? 'Unchecked' : result)}
                </button>)}
              </div>
              <button type="button" className="review-note-toggle" aria-expanded={Boolean(notesOpen[key] || check.reason)}
                onClick={() => setNotesOpen((current) => ({ ...current, [key]: !current[key] }))}>{t('Note')}</button>
            </div>
            <div className="review-evidence-chips">
              {reaction.evidence.map((item) => {
                const selected = check.evidence_ids.includes(item.evidence_id)
                return <button type="button" key={item.evidence_id} className="evidence-chip" aria-pressed={selected}
                  onClick={() => update(key, { evidence_ids: selected ? check.evidence_ids.filter((id) => id !== item.evidence_id) : [...check.evidence_ids, item.evidence_id] })}>{item.evidence_id}</button>
              })}
              <select multiple className="cx-form-model" tabIndex={-1} aria-hidden="true" aria-label={t('{key} evidence', { key })}
                data-testid={`check-evidence-${key}`} value={check.evidence_ids}
                onChange={(event) => update(key, { evidence_ids: Array.from(event.target.selectedOptions, (option) => option.value) })}>
                {reaction.evidence.map((item) => <option value={item.evidence_id} key={item.evidence_id}>{item.evidence_id}</option>)}
              </select>
            </div>
            {notesOpen[key] || check.reason ? <input type="text" className="review-reason" aria-label={t('{key} reason', { key })}
              data-testid={`check-reason-${key}`} placeholder={check.evidence_ids.length ? t('Optional reviewer note') : t('Required without evidence')}
              value={check.reason ?? ''} onChange={(event) => update(key, { reason: event.target.value })} /> : null}
          </div>
        )
      })}
      <div className="review-check-footer">
        <p className={validation ? 'deck-failure' : 'cx-muted'} data-testid="checks-validation" role={validation ? 'alert' : undefined}>
          {validation ?? t('All four checks are explicitly resolved and sourced.')}</p>
        <button type="button" className="cx-btn" data-testid="checks-save" onClick={() => onSave(checks)}>{t('Save checks')}</button>
      </div>
    </fieldset>
  )
}
