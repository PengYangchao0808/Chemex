/**
 * ChemEx v2 DSH bridge — V1 review history → v2-consumable migration record.
 *
 * V1 stores immutable package revisions plus an append-only human/agent event
 * log; v2 wants per-reaction events with `before`/`after` Reaction snapshots.
 * The snapshots do not exist in V1, so this module exports the history as an
 * explicit **migration record** (`chemex-v2/review-history-migration/1.0.0`)
 * that keeps every V1 field verbatim and only *hints* at the v2 operation kind.
 * Nothing here claims to be a contract `ReviewEvent`.
 */

import { fail } from '../schema.js'
import { sha256Json, nowIso } from './paths.js'
import { resolveRun } from './runs.js'

export const HISTORY_CONTRACT = 'chemex-v2/review-history-migration/1.0.0'

/** v2 Operation kind that best corresponds to a V1 action (null = has no peer). */
const OPERATION_HINT = Object.freeze({
  confirm: 'verify',
  edit: 'edit',
  add: 'edit',
  delete: 'edit',
  reject: 'reject',
  defer: 'flag',
  note: 'flag',
  reopen: 'undo',
  approve_template_patch: 'set_template',
  next: null,
})

function statusCounts(pkg) {
  const experiments = { machine: 0, imported: 0, needs_review: 0, human_confirmed: 0, human_rejected: 0 }
  for (const experiment of pkg.experiments || []) {
    if (experiment.status in experiments) experiments[experiment.status] += 1
  }
  const outcomes = { machine: 0, needs_review: 0, human_confirmed: 0, human_rejected: 0 }
  for (const outcome of pkg.outcomes || []) {
    if (outcome.status in outcomes) outcomes[outcome.status] += 1
  }
  return { experiments, outcomes }
}

/**
 * Export the complete review history of one run for the v2 migrator.
 *
 * @param {{store: object, paperId?: string, runId: string, now?: () => string}} options
 */
export function exportReviewHistory({ store, paperId, runId, now = () => new Date().toISOString() } = {}) {
  const resolved = resolveRun({ store, paperId, runId })
  const revisions = store.listRevisions(resolved.paperId, resolved.runId).map(revision => {
    const pkg = store.getPackage(resolved.paperId, resolved.runId, revision)
    return {
      revision,
      package_sha256: sha256Json(pkg),
      experiments: pkg.experiments.length,
      outcomes: pkg.outcomes.length,
      evidence: pkg.evidence.length,
      status_counts: statusCounts(pkg),
    }
  })
  if (revisions.length === 0) {
    throw fail('run_not_found', `no stored revision for ${resolved.paperId}/${resolved.runId}`, resolved)
  }

  const events = store.listEvents(resolved.paperId, resolved.runId).map(event => ({
    paper_id: resolved.paperId,
    run_id: resolved.runId,
    experiment_id: event.target?.kind === 'experiment' ? event.target.id : null,
    outcome_id: event.target?.kind === 'outcome' ? event.target.id : null,
    event_id: event.eventId,
    client_op_id: event.eventId,
    actor: {
      actor_id: event.actorId || `actor_${event.actor}`,
      display_name: event.actorId || event.actor,
      kind: event.actor,
    },
    created_at: event.createdAt,
    v1: {
      review_revision: event.reviewRevision,
      target: event.target ?? null,
      action: event.action,
      before: event.before ?? null,
      after: event.after ?? null,
      note: event.note ?? null,
      error_category: event.errorCategory ?? null,
      elapsed_ms: event.elapsedMs ?? null,
    },
    operation_kind_hint: OPERATION_HINT[event.action] ?? null,
  }))

  const confirmed = revisions[revisions.length - 1].status_counts
  return {
    contract: HISTORY_CONTRACT,
    generated_at: nowIso(now),
    paper_id: resolved.paperId,
    run_id: resolved.runId,
    latest_revision: revisions[revisions.length - 1].revision,
    revisions,
    events,
    counts: {
      revisions: revisions.length,
      events: events.length,
      human_events: events.filter(event => event.v1.target && event.actor.kind === 'human').length,
      verified_experiments: confirmed.experiments.human_confirmed,
      verified_outcomes: confirmed.outcomes.human_confirmed,
    },
  }
}
