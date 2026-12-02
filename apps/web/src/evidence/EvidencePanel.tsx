/**
 * Evidence panel (right half of the deck card at >=720 px, below the fields
 * below that).
 *
 * Three things a reviewer needs before approving an entry:
 *  1. the machine's doubts (`auto_flags`) and the four frozen checks;
 *  2. the verbatim quote for each anchor, with the anchor's own state;
 *  3. an honest "no anchor" when the migration could not resolve one.
 */
import type { Reaction } from '../../../../contracts/v2/model'
import { anchorDetail, anchorLabel, anchorState, hasQuote } from './anchors'

const CHECK_KEYS = ['structures', 'conditions', 'outcomes', 'provenance'] as const

export function EvidencePanel({
  reaction, focusEvidenceIds,
}: {
  reaction: Reaction
  /** When non-empty, only these evidence rows are emphasised (not hidden). */
  focusEvidenceIds: string[]
}) {
  const focus = new Set(focusEvidenceIds)
  return (
    <section className="deck-panel" data-testid="evidence-panel" aria-label="Evidence">
      <h3 className="deck-h3">Checks</h3>
      <ul className="check-list" data-testid="check-list">
        {CHECK_KEYS.map((key) => {
          const check = reaction.checks[key]
          return (
            <li key={key} className={`check-row check-${check.result}`} data-check={key} data-result={check.result}>
              <span className="check-key">{key}</span>
              <span className="check-result">{check.result}</span>
              {check.reason ? <span className="check-reason">{check.reason}</span> : null}
            </li>
          )
        })}
      </ul>

      <h3 className="deck-h3">Abnormalities <span className="ev-count" data-testid="abnormal-count">{reaction.auto_flags.length}</span></h3>
      {reaction.auto_flags.length === 0 ? (
        <p className="cx-muted" data-testid="flags-empty">No machine flag on this entry.</p>
      ) : (
        <ul className="flag-list" data-testid="flag-list">
          {reaction.auto_flags.map((flag) => (
            <li key={flag.flag_id} className={`flag-row flag-${flag.severity}`} data-severity={flag.severity}>
              <span className="flag-code">{flag.code}</span>
              <span className="flag-message">{flag.message}</span>
              {flag.field_path ? <span className="cx-mono cx-subtle">{flag.field_path}</span> : null}
            </li>
          ))}
        </ul>
      )}

      <h3 className="deck-h3">Evidence <span className="ev-count" data-testid="evidence-count">{reaction.evidence.length}</span></h3>
      <ul className="evidence-list" data-testid="evidence-list">
        {reaction.evidence.map((evidence) => {
          const state = anchorState(evidence)
          return (
            <li
              key={evidence.evidence_id}
              className={`evidence-row evidence-${state}${focus.has(evidence.evidence_id) ? ' evidence-focused' : ''}`}
              data-testid="evidence-item"
              data-evidence-state={state}
              data-evidence-id={evidence.evidence_id}
            >
              <span className="evidence-head">
                <span className="anchor-badge" data-testid="evidence-anchor">{state}</span>
                <span className="anchor-label" data-testid="evidence-anchor-label">{anchorLabel(evidence)}</span>
                {evidence.entry_label ? <span className="cx-muted">entry {evidence.entry_label}</span> : null}
              </span>
              <span className="cx-muted evidence-detail">{anchorDetail(evidence)}</span>
              {hasQuote(evidence) ? (
                <blockquote className="evidence-quote" data-testid="evidence-quote">{evidence.quote}</blockquote>
              ) : (
                <span className="cx-muted" data-testid="evidence-no-quote">no verbatim quote recorded</span>
              )}
            </li>
          )
        })}
        {reaction.evidence.length === 0 ? (
          <li className="cx-muted" data-testid="evidence-empty">This entry has no evidence anchor.</li>
        ) : null}
      </ul>

      <h3 className="deck-h3">Source crops</h3>
      {reaction.source_crops.length === 0 ? (
        <p className="cx-muted" data-testid="crops-empty">
          No crop recorded — the migrated baseline has workbook seed rows only.
        </p>
      ) : (
        <ul className="crop-list" data-testid="crop-list">
          {reaction.source_crops.map((crop) => (
            <li key={crop.crop_id} className="crop-row">
              <span className="cx-mono">{crop.crop_id}</span>
              <span className="cx-muted">page {crop.page} · bbox [{crop.bbox.join(', ')}]</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
