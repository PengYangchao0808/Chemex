/**
 * Field panel (lower half of the deck card).
 *
 * Every value is shown through its `Field<T>` wrapper, so the three frozen
 * states (`reported`, `not_reported`, `unresolved`) and the origin are always
 * visible. A field that references evidence is a button: selecting it filters the
 * evidence panel instead of dumping every quote at the reviewer at once.
 */
import type { Field, Reaction } from '../../../../contracts/v2/model'
import { fieldOriginLabel, fieldStateLabel } from './anchors'

function stateClass<T>(field: Field<T>): string {
  return `ev-state ev-state-${field.state}`
}

function FieldRow<T>({
  label, field, testId, render, onFocusEvidence,
}: {
  label: string
  field: Field<T>
  testId: string
  render?: (value: T) => string
  onFocusEvidence?: (evidenceIds: string[]) => void
}) {
  const evidenceCount = field.evidence_ids.length
  return (
    <div className="field-row" data-testid={testId} data-field-state={field.state}>
      <span className="field-label">{label}</span>
      <span className="field-value">
        <span className={stateClass(field)} data-testid={`${testId}-state`}>
          {fieldStateLabel(field)}
        </span>
        <span className="field-text">
          {field.value === null
            ? (field.origin === 'unknown' ? '—' : `— (origin: ${fieldOriginLabel(field)})`)
            : render
              ? render(field.value)
              : JSON.stringify(field.value)}
        </span>
      </span>
      {evidenceCount > 0 ? (
        <button
          type="button"
          className="ev-link"
          data-testid={`${testId}-evidence`}
          aria-label={`${label}: ${evidenceCount} evidence item(s)`}
          onClick={() => onFocusEvidence?.(field.evidence_ids)}
        >
          ⚑ {evidenceCount} evidence
        </button>
      ) : (
        <span className="ev-link ev-link-empty" title="no evidence reference recorded">no evidence</span>
      )}
    </div>
  )
}

function participantSummary(reaction: Reaction): string {
  const describe = (bucket: Reaction['products']) => bucket
    .map((participant) => `${participant.label ?? participant.participant_id} (${participant.structure.state})`)
    .join(', ')
  const parts = [
    describe(reaction.reactants) ? `substrates: ${describe(reaction.reactants)}` : null,
    describe(reaction.reagents) ? `reagents: ${describe(reaction.reagents)}` : null,
    describe(reaction.products) ? `products: ${describe(reaction.products)}` : null,
  ].filter((part): part is string => part !== null)
  return parts.length > 0 ? parts.join(' · ') : 'no participants recorded'
}

export function FieldsPanel({
  reaction, onFocusEvidence, onEditStructure, onEditConditions,
}: {
  reaction: Reaction
  onFocusEvidence: (evidenceIds: string[]) => void
  onEditStructure: (participantId: string) => void
  onEditConditions: () => void
}) {
  const firstStructureTarget = [...reaction.products, ...reaction.reactants][0] ?? null
  return (
    <section className="deck-panel" data-testid="fields-panel" aria-label="Fields">
      <h3 className="deck-h3">Fields</h3>
      <FieldRow
        label="Description" field={reaction.description} testId="field-description"
        render={(value) => value} onFocusEvidence={onFocusEvidence}
      />
      <div className="field-row" data-testid="field-participants">
        <span className="field-label">Participants</span>
        <span className="field-value">
          <span className="field-text">{participantSummary(reaction)}</span>
          <button
            type="button"
            className="cx-btn ev-edit"
            data-testid="field-structure-edit"
            aria-label="Open the focused molecule editor (E)"
            onClick={() => onEditStructure(firstStructureTarget?.participant_id ?? '')}
          >
            Edit molecule (E)
          </button>
        </span>
      </div>
      <button type="button" className="cx-btn" data-testid="field-conditions-edit" onClick={onEditConditions}>
        Edit conditions
      </button>
      <FieldRow
        label="Temperature" field={reaction.conditions.temperature} testId="field-temperature"
        render={(qty) => `${qty.raw}${qty.unit ? ` ${qty.unit}` : ''}${qty.operator && qty.operator !== '=' ? ` (${qty.operator})` : ''}`}
        onFocusEvidence={onFocusEvidence}
      />
      <FieldRow
        label="Time" field={reaction.conditions.time} testId="field-time"
        render={(qty) => `${qty.raw}${qty.unit ? ` ${qty.unit}` : ''}`}
        onFocusEvidence={onFocusEvidence}
      />
      <FieldRow
        label="Concentration" field={reaction.conditions.concentration} testId="field-concentration"
        render={(qty) => `${qty.raw}${qty.unit ? ` ${qty.unit}` : ''}`}
        onFocusEvidence={onFocusEvidence}
      />
      <FieldRow
        label="Solvents" field={reaction.conditions.solvents} testId="field-solvents"
        render={(solvents) => solvents.map((solvent) => solvent.name).join(', ')}
        onFocusEvidence={onFocusEvidence}
      />
      <FieldRow
        label="Equivalents" field={reaction.conditions.equivalents} testId="field-equivalents"
        render={(items) => items
          .map((item) => `${item.label}${item.amount ? ` ${item.amount.raw}${item.amount.unit ? ` ${item.amount.unit}` : ''}` : ''}`)
          .join(', ')}
        onFocusEvidence={onFocusEvidence}
      />
      <FieldRow
        label="Atmosphere" field={reaction.conditions.atmosphere} testId="field-atmosphere"
        render={(value) => value} onFocusEvidence={onFocusEvidence}
      />
      {reaction.outcomes.map((outcome) => (
        <FieldRow
          key={outcome.outcome_id}
          label={`Outcome (${outcome.role})`}
          field={outcome.yield}
          testId={`field-outcome-${outcome.outcome_id}`}
          render={(value) => `${value.measure.raw} · basis ${value.basis} · scope ${value.scope}`}
          onFocusEvidence={onFocusEvidence}
        />
      ))}
    </section>
  )
}
