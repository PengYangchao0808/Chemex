/** Human-controlled review checks. No result or rationale is auto-filled. */
import type { Check, Checks, Reaction } from '../../../../contracts/v2/model'
import { CHECK_KEYS, validateVerifyChecks } from '../deck/commands'
import { t, useLang } from '../i18n'

export function ReviewChecksPanel({
  reaction,
  checks,
  onChange,
  onSave,
  disabled = false,
}: {
  reaction: Reaction
  checks: Checks
  onChange: (checks: Checks) => void
  onSave: (checks: Checks) => void
  disabled?: boolean
}) {
  useLang() // re-render on language change
  const update = (key: keyof Checks, patch: Partial<Check>) => {
    onChange({ ...checks, [key]: { ...checks[key], ...patch } })
  }
  const validation = validateVerifyChecks(checks, new Set(reaction.evidence.map((item) => item.evidence_id)))
  return (
    <fieldset className="review-checks" data-testid="review-checks" disabled={disabled}>
      <legend>{t('Human checks')}</legend>
      {CHECK_KEYS.map((key) => {
        const check = checks[key]
        return (
          <div className="review-check" data-testid={`review-check-${key}`} key={key}>
            <label htmlFor={`check-result-${key}`}>{t(key)}</label>
            <select
              id={`check-result-${key}`}
              data-testid={`check-result-${key}`}
              value={check.result}
              onChange={(event) => update(key, { result: event.target.value as Check['result'] })}
            >
              <option value="unchecked">{t('unchecked — choose explicitly')}</option>
              <option value="matched">{t('matched')}</option>
              <option value="not_reported">{t('not_reported')}</option>
              <option value="needs_fix">{t('needs_fix')}</option>
            </select>
            <select
              multiple
              aria-label={t('{key} evidence', { key })}
              data-testid={`check-evidence-${key}`}
              value={check.evidence_ids}
              onChange={(event) => update(key, {
                evidence_ids: Array.from(event.target.selectedOptions, (option) => option.value),
              })}
            >
              {reaction.evidence.map((item) => (
                <option value={item.evidence_id} key={item.evidence_id}>{item.evidence_id}</option>
              ))}
            </select>
            <input
              type="text"
              aria-label={t('{key} reason', { key })}
              data-testid={`check-reason-${key}`}
              placeholder={check.evidence_ids.length ? t('Optional reviewer note') : t('Required without evidence')}
              value={check.reason ?? ''}
              onChange={(event) => update(key, { reason: event.target.value })}
            />
          </div>
        )
      })}
      <p className={validation ? 'deck-failure' : 'cx-muted'} data-testid="checks-validation" role={validation ? 'alert' : undefined}>
        {validation ?? t('All four checks are explicitly resolved and sourced.')}
      </p>
      <button type="button" className="cx-btn" data-testid="checks-save" onClick={() => onSave(checks)}>
        {t('Save checks')}
      </button>
    </fieldset>
  )
}
