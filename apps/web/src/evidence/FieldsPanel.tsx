/** Compact, evidence-linked chemistry fields for the audit workbench. */
import type { Field, Qty, Reaction } from '../../../../contracts/v2/model'
import { fieldOriginLabel } from './anchors'
import { t, useLang } from '../i18n'

/** `raw` is already the reported cell and often includes its unit. */
export function formatQuantity(qty: Qty): string {
  const raw = qty.raw.trim()
  const unit = qty.unit?.trim() ?? ''
  const equivalentMolarUnit = /^(?:mol\/l|m)$/i.test(unit) && /(?:^|\s|\d)M$/i.test(raw)
  const needsUnit = unit.length > 0 && !equivalentMolarUnit && !new RegExp(`(?:^|\\s)${unit.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}(?:$|\\s)`, 'i').test(raw)
  const operator = qty.operator && qty.operator !== '=' && !/^(?:<|>|<=|>=|~)/.test(raw)
    ? `${qty.operator} ` : ''
  return `${operator}${raw}${needsUnit ? ` ${unit}` : ''}`
}

function FieldRow<T>({ label, field, testId, render, onFocusEvidence }: {
  label: string
  field: Field<T>
  testId: string
  render?: (value: T) => string
  onFocusEvidence?: (evidenceIds: string[]) => void
}) {
  const evidenceCount = field.evidence_ids.length
  const value = field.value === null
    ? (field.origin === 'unknown' ? '—' : t('— (origin: {origin})', { origin: fieldOriginLabel(field) }))
    : render ? render(field.value) : JSON.stringify(field.value)
  return (
    <div
      className="field-row" data-testid={testId} data-field-state={field.state}
      role={evidenceCount ? 'button' : undefined} tabIndex={evidenceCount ? 0 : undefined}
      onClick={() => onFocusEvidence?.(field.evidence_ids)}
      onKeyDown={(event) => {
        if (evidenceCount && (event.key === 'Enter' || event.key === ' ')) {
          event.preventDefault(); onFocusEvidence?.(field.evidence_ids)
        }
      }}
      aria-label={evidenceCount ? t('{label}: {n} evidence item(s)', { label, n: evidenceCount }) : undefined}
    >
      <span className="field-label"><i className={`field-dot field-dot-${field.state}`} aria-hidden="true" />{label}</span>
      <span className="field-value"><span className="field-text">{value}</span></span>
      {evidenceCount > 0 ? (
        <button type="button" className="ev-link" data-testid={`${testId}-evidence`}
          aria-label={t('{label}: {n} evidence item(s)', { label, n: evidenceCount })}
          onClick={(event) => { event.stopPropagation(); onFocusEvidence?.(field.evidence_ids) }}>
          <span className="cx-sr-only">{t('{n} evidence', { n: evidenceCount })}</span>
        </button>
      ) : <span className="ev-link ev-link-empty" title={t('no evidence reference recorded')}><span className="cx-sr-only">{t('no evidence')}</span></span>}
    </div>
  )
}

function participantSummary(reaction: Reaction): string {
  const describe = (bucket: Reaction['products']) => bucket.map((participant) => t('{name} ({state})', {
    name: participant.label ?? participant.participant_id, state: t(participant.structure.state),
  })).join(', ')
  const parts = [
    describe(reaction.reactants) ? t('substrates: {list}', { list: describe(reaction.reactants) }) : null,
    describe(reaction.reagents) ? t('reagents: {list}', { list: describe(reaction.reagents) }) : null,
    describe(reaction.products) ? t('products: {list}', { list: describe(reaction.products) }) : null,
  ].filter((part): part is string => part !== null)
  return parts.length > 0 ? parts.join(' · ') : t('no participants recorded')
}

export function FieldsPanel({ reaction, onFocusEvidence, onEditStructure, onEditConditions }: {
  reaction: Reaction
  onFocusEvidence: (evidenceIds: string[]) => void
  onEditStructure: (participantId: string) => void
  onEditConditions: () => void
}) {
  useLang()
  const firstStructureTarget = [...reaction.products, ...reaction.reactants][0] ?? null
  return (
    <section className="deck-panel fields-panel" data-testid="fields-panel" aria-label={t('Fields')}>
      <div className="deck-section-head"><h3 className="deck-h3">{t('Fields')}</h3>
        <button type="button" className="cx-btn cx-btn-quiet" data-testid="field-conditions-edit" onClick={onEditConditions}>{t('Edit conditions')}</button>
      </div>
      <div className="field-description">
        <FieldRow label={t('Description')} field={reaction.description} testId="field-description" render={(value) => value} onFocusEvidence={onFocusEvidence} />
      </div>
      <div className="field-row field-participants" data-testid="field-participants">
        <span className="field-label">{t('Participants')}</span>
        <span className="field-value"><span className="field-text">{participantSummary(reaction)}</span>
          <button type="button" className="cx-btn cx-btn-quiet ev-edit" data-testid="field-structure-edit"
            aria-label={t('Open the focused molecule editor (E)')}
            onClick={() => onEditStructure(firstStructureTarget?.participant_id ?? '')}>{t('Edit molecule (E)')}</button>
        </span>
      </div>
      <div className="conditions-grid" aria-label={t('Reaction conditions')}>
        <FieldRow label={t('Temperature')} field={reaction.conditions.temperature} testId="field-temperature" render={formatQuantity} onFocusEvidence={onFocusEvidence} />
        <FieldRow label={t('Time')} field={reaction.conditions.time} testId="field-time" render={formatQuantity} onFocusEvidence={onFocusEvidence} />
        <FieldRow label={t('Concentration')} field={reaction.conditions.concentration} testId="field-concentration" render={formatQuantity} onFocusEvidence={onFocusEvidence} />
        <FieldRow label={t('Solvents')} field={reaction.conditions.solvents} testId="field-solvents" render={(items) => items.map((item) => item.name).join(', ')} onFocusEvidence={onFocusEvidence} />
        <FieldRow label={t('Equivalents')} field={reaction.conditions.equivalents} testId="field-equivalents" render={(items) => items.map((item) => `${item.label}${item.amount ? ` ${formatQuantity(item.amount)}` : ''}`).join(', ')} onFocusEvidence={onFocusEvidence} />
        <FieldRow label={t('Atmosphere')} field={reaction.conditions.atmosphere} testId="field-atmosphere" render={(value) => value} onFocusEvidence={onFocusEvidence} />
      </div>
      <div className="outcome-grid">
        {reaction.outcomes.map((outcome) => (
          <div className="outcome-item" key={outcome.outcome_id}>
            <FieldRow label={t('Outcome ({role})', { role: outcome.role })} field={outcome.yield} testId={`field-outcome-${outcome.outcome_id}`}
              render={(value) => value.measure.raw} onFocusEvidence={onFocusEvidence} />
            <span className="outcome-meta">{t('basis {basis} · scope {scope}', { basis: valueOrUnknown(outcome.yield.value?.basis), scope: valueOrUnknown(outcome.yield.value?.scope) })}</span>
            {outcome.selectivity.value?.length ? <span className="outcome-selectivity">{outcome.selectivity.value.map((item) => `${item.kind} ${item.raw}`).join(' · ')}</span> : null}
          </div>
        ))}
      </div>
    </section>
  )
}

function valueOrUnknown(value: string | undefined): string { return value ?? 'unknown' }
