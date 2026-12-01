/**
 * The human-review service.
 *
 * A review event is applied to the latest revision and produces a NEW package
 * revision. The machine baseline (revision 1) is never touched: corrections are
 * new records, and revision 1 stays retrievable byte-for-byte.
 *
 * Human-only rule: `actor: "human"` events are accepted only from the human
 * RPC path (`review/apply` on an owner peer). The agent-facing tool
 * `chemdata_review` is read-only plus `action:"note"`; it refuses every
 * data-changing action (`edit`/`add`/`delete`/`confirm`/`reject`/`defer`/
 * `reopen`) with `human_only_action`. The service itself additionally refuses
 * agent events that would introduce `human_confirmed`.
 *
 * Confirmation provenance: the frozen ReviewPackage provenance object forbids
 * extra fields, so `confirmedBy`-style data lives in the side record
 * `packages_index.confirmations` plus a visible `HUMAN_REVIEW` package flag.
 */

import { assertValid, clone, fail, loadContracts } from './schema.js'
import { packageCounts } from './store.js'

const HOUR_MS = 3_600_000
let eventCounter = 0

/** A fresh contract-valid event id (`evt_*`). */
export function newEventId() {
  eventCounter = (eventCounter + 1) % 1_000_000
  const stamp = new Date().toISOString().replace(/[-:.]/g, '')
  return `evt_${stamp}_${String(eventCounter).padStart(6, '0')}`
}

function findById(list, field, id) {
  return (list || []).find(item => item?.[field] === id)
}

function setDottedPath(target, path, value) {
  const parts = String(path).split('.').filter(Boolean)
  if (parts.length === 0) throw fail('invalid_input', 'empty field path')
  let cursor = target
  for (const part of parts.slice(0, -1)) {
    if (cursor[part] === null || typeof cursor[part] !== 'object') {
      throw fail('invalid_input', `field path '${path}' does not exist`, { path })
    }
    cursor = cursor[part]
  }
  cursor[parts[parts.length - 1]] = clone(value)
}

function mergeElement(element, patch) {
  if (patch === null || typeof patch !== 'object' || Array.isArray(patch)) {
    throw fail('invalid_input', 'edit after-value must be an object')
  }
  return { ...element, ...clone(patch) }
}

function targetElement(pkg, target) {
  switch (target.kind) {
    case 'package':
      return pkg
    case 'template':
      return findById(pkg.templates, 'templateId', target.id)
    case 'experiment':
      return findById(pkg.experiments, 'experimentId', target.id)
    case 'outcome':
      return findById(pkg.outcomes, 'outcomeId', target.id)
    case 'evidence':
      return findById(pkg.evidence, 'evidenceId', target.id)
    default:
      return undefined
  }
}

function collectionName(kind) {
  switch (kind) {
    case 'template':
      return 'templates'
    case 'experiment':
      return 'experiments'
    case 'outcome':
      return 'outcomes'
    case 'evidence':
      return 'evidence'
    default:
      return undefined
  }
}

function idField(kind) {
  switch (kind) {
    case 'template':
      return 'templateId'
    case 'experiment':
      return 'experimentId'
    case 'outcome':
      return 'outcomeId'
    case 'evidence':
      return 'evidenceId'
    default:
      return undefined
  }
}

/** Computed review statistics for one package + its event ledger. */
export function computeStats(pkg, events, index) {
  const counts = packageCounts(pkg)
  const humanEvents = (events || []).filter(event => event.actor === 'human')
  const humanReviewMs = humanEvents.reduce((sum, event) => (Number.isFinite(event.elapsedMs) ? sum + event.elapsedMs : sum), 0)
  const hours = humanReviewMs / HOUR_MS
  const errorCategories = {}
  for (const event of events || []) {
    if (typeof event.errorCategory === 'string') {
      errorCategories[event.errorCategory] = (errorCategories[event.errorCategory] || 0) + 1
    }
  }
  return {
    paperId: pkg.paperId,
    runId: pkg.runId,
    revision: pkg.revision,
    ...counts,
    verifiedPerHour: hours > 0 ? Math.round((counts.verified / hours) * 100) / 100 : null,
    humanReviewMs,
    humanEventCount: humanEvents.length,
    errorCategories,
    remainingMs: hours > 0 ? Math.round((HOUR_MS * counts.pending) / Math.max(counts.verified, 1)) : null,
    confirmations: clone(index?.confirmations || []),
  }
}

/**
 * @param {{store: object, now?: () => string, logger?: object}} options
 */
export function createReview({ store, now = () => new Date().toISOString(), logger }) {
  const warn = message => logger?.warn?.(`chemdata review: ${message}`)

  function resolveRun(paperId, runId) {
    if (typeof paperId !== 'string' || paperId === '') throw fail('invalid_input', 'paperId is required')
    const rows = store.listIndex().filter(row => row.paperId === paperId)
    if (rows.length === 0) throw fail('not_found', `no review package stored for paper '${paperId}'`, { paperId })
    if (runId !== undefined && runId !== null && runId !== '') {
      const row = rows.find(item => item.runId === runId)
      if (!row) throw fail('not_found', `no review package stored for ${paperId}/${runId}`, { paperId, runId })
      return row
    }
    if (rows.length === 1) return rows[0]
    return rows.sort((a, b) => String(b.updatedAt).localeCompare(String(a.updatedAt)))[0]
  }

  function listPapers() {
    return store.listIndex().map(row => {
      const vrph = row.humanReviewMs > 0 ? Math.round((row.verified / (row.humanReviewMs / HOUR_MS)) * 100) / 100 : null
      const pkg = store.getPackage(row.paperId, row.runId, row.latestRevision)
      const meta = pkg?.meta || {}
      const hasPageAnchor = (pkg?.evidence || []).some(item => Number.isInteger(item?.anchor?.page))
      const hasPdfSource = (meta.sourceFiles || []).some(item => item?.kind === 'pdf')
      return {
        paperId: row.paperId,
        runId: row.runId,
        title: meta.title ?? null,
        doi: meta.doi ?? null,
        journal: meta.journal ?? null,
        year: meta.year ?? null,
        latestRevision: row.latestRevision,
        baselineRevision: row.baselineRevision,
        total: row.total,
        verified: row.verified,
        rejected: row.rejected,
        pending: row.pending,
        statusCounts: clone(row.statusCounts),
        humanReviewMs: row.humanReviewMs,
        humanEventCount: row.humanEvents,
        verifiedPerHour: vrph,
        sourceAvailable: hasPageAnchor && hasPdfSource,
        sourceLabel:
          hasPageAnchor && hasPdfSource
            ? 'page anchors'
            : 'seed row anchors (no paper PDF attached)',
        updatedAt: row.updatedAt,
      }
    })
  }

  function getStats(paperId, runId) {
    const row = resolveRun(paperId, runId)
    const pkg = store.getPackage(row.paperId, row.runId, row.latestRevision)
    const events = store.listEvents(row.paperId, row.runId)
    return computeStats(pkg, events, row)
  }

  function getPackage(paperId, runId) {
    const row = resolveRun(paperId, runId)
    const pkg = store.getPackage(row.paperId, row.runId, row.latestRevision)
    const baseline = store.getBaseline(row.paperId, row.runId)
    const events = store.listEvents(row.paperId, row.runId)
    return {
      paperId: row.paperId,
      runId: row.runId,
      revision: pkg.revision,
      package: pkg,
      baseline,
      baselineIntact: Boolean(baseline) && baseline.revision === 1,
      revisions: store.listRevisions(row.paperId, row.runId),
      events,
      stats: computeStats(pkg, events, row),
    }
  }

  function listRevisions(paperId, runId) {
    const row = resolveRun(paperId, runId)
    return store.listRevisions(row.paperId, row.runId)
  }

  function applyHumanFlag(pkg, event, revision) {
    const existing = new Set((pkg.flags || []).map(flag => flag.flagId))
    let index = 1
    let flagId = `flag_human_review_r${revision}`
    while (existing.has(flagId)) {
      index += 1
      flagId = `flag_human_review_r${revision}_${index}`
    }
    pkg.flags = [
      ...(pkg.flags || []),
      {
        flagId,
        code: 'HUMAN_REVIEW',
        severity: 'info',
        message:
          `Human review action '${event.action}' by ${event.actorId || 'human'} produced revision ${revision} ` +
          `(event ${event.eventId}) at ${event.createdAt}. The machine baseline stays revision 1.`,
        target: { kind: 'package' },
      },
    ]
  }

  /**
   * Apply one ReviewEvent, producing a new revision for mutating actions.
   * @param {object} event ReviewEvent (contract-validated here)
   * @param {{source: 'human'|'agent'}} options `human` only from the owner RPC path
   */
  async function applyEvent(event, { source = 'human' } = {}) {
    if (source !== 'human' && source !== 'agent') {
      throw fail('invalid_input', `unknown event source '${source}'`, { source })
    }
    assertValid(loadContracts().reviewEvent, event, 'review-event')

    if (source === 'agent' && event.actor !== 'agent') {
      throw fail('forbidden', 'the agent tool must record events with actor "agent"', { actor: event.actor })
    }
    if (event.actor === 'agent') {
      if (event.action === 'confirm') {
        throw fail('agent_cannot_confirm', 'only a human can confirm extracted data', { eventId: event.eventId })
      }
      if (event.after !== undefined && JSON.stringify(event.after).includes('"human_confirmed"')) {
        throw fail('agent_cannot_confirm', 'an agent cannot set status human_confirmed', { eventId: event.eventId })
      }
    }
    // Structural defence in depth: the agent source has exactly one writable
    // action (`note`). The agent tool already enforces this; the service must
    // not depend on that caller for the invariant.
    if (source === 'agent' && event.action !== 'note') {
      throw fail(
        'human_only_action',
        `agent source cannot perform '${event.action}'; data-changing review actions are human-only ` +
          '(Review Workbench `/chemdata` review/apply)',
        { action: event.action, humanPath: 'Review Workbench /chemdata review/apply' },
      )
    }

    const row = resolveRun(event.paperId, event.runId)
    const latest = store.getPackage(row.paperId, row.runId, row.latestRevision)
    if (event.reviewRevision !== latest.revision) {
      throw fail('revision_conflict', `event targets revision ${event.reviewRevision} but latest is ${latest.revision}`, {
        expected: latest.revision,
        received: event.reviewRevision,
      })
    }
    if (event.actor === 'human' && source !== 'human') {
      throw fail('human_actor_required', 'human review events are only accepted from the owner review channel', {
        eventId: event.eventId,
      })
    }

    const next = clone(latest)
    const affected = { experimentIds: [], outcomeIds: [], templateIds: [], evidenceIds: [] }
    let mutated = false

    const requireTarget = () => {
      const element = targetElement(next, event.target)
      if (element === undefined) {
        throw fail('not_found', `target ${event.target.kind} '${event.target.id}' not found in revision ${latest.revision}`, {
          target: clone(event.target),
        })
      }
      return element
    }

    switch (event.action) {
      case 'confirm': {
        if (event.target.kind === 'package') {
          const missing = next.experiments.filter(item => item.status !== 'human_confirmed' && (item.evidenceRefs || []).length === 0)
          if (missing.length > 0) {
            throw fail('missing_evidence', `${missing.length} experiment(s) have no evidence anchor and cannot be confirmed`, {
              experimentIds: missing.map(item => item.experimentId),
            })
          }
          const missingOutcomes = next.outcomes.filter(
            item => item.status !== 'human_confirmed' && item.status !== 'human_rejected' && (item.evidenceRefs || []).length === 0,
          )
          if (missingOutcomes.length > 0) {
            throw fail('missing_evidence', `${missingOutcomes.length} outcome(s) have no evidence anchor and cannot be confirmed`, {
              outcomeIds: missingOutcomes.map(item => item.outcomeId),
            })
          }
          for (const experiment of next.experiments) {
            if (experiment.status !== 'human_confirmed' && experiment.status !== 'human_rejected') {
              experiment.status = 'human_confirmed'
              affected.experimentIds.push(experiment.experimentId)
            }
          }
          for (const outcome of next.outcomes) {
            if (outcome.status !== 'human_confirmed' && outcome.status !== 'human_rejected') {
              outcome.status = 'human_confirmed'
              affected.outcomeIds.push(outcome.outcomeId)
            }
          }
        } else {
          const element = requireTarget()
          if (event.target.kind !== 'experiment' && event.target.kind !== 'outcome') {
            throw fail('invalid_input', `confirm targets must be package, experiment or outcome, got '${event.target.kind}'`)
          }
          if ((element.evidenceRefs || []).length === 0) {
            throw fail('missing_evidence', `${event.target.kind} '${event.target.id}' has no evidence anchor`, { id: event.target.id })
          }
          element.status = 'human_confirmed'
          if (event.target.kind === 'experiment') {
            element.revision = (element.revision || 1) + 1
            affected.experimentIds.push(element.experimentId)
          } else {
            affected.outcomeIds.push(element.outcomeId)
            // The workbench confirms an entry when the focused field is its
            // yield/product, so an outcome confirmation also confirms its
            // parent experiment (stats count experiments, not outcomes).
            const parent = findById(next.experiments, 'experimentId', element.experimentId)
            if (parent && parent.status !== 'human_rejected') {
              if ((parent.evidenceRefs || []).length === 0) {
                throw fail('missing_evidence', `experiment '${parent.experimentId}' has no evidence anchor`, {
                  experimentId: parent.experimentId,
                })
              }
              parent.status = 'human_confirmed'
              parent.revision = (parent.revision || 1) + 1
              affected.experimentIds.push(parent.experimentId)
            }
          }
        }
        mutated = true
        break
      }
      case 'reject': {
        const element = requireTarget()
        if (event.target.kind !== 'experiment' && event.target.kind !== 'outcome') {
          throw fail('invalid_input', `reject targets must be experiment or outcome, got '${event.target.kind}'`)
        }
        element.status = 'human_rejected'
        if (event.target.kind === 'experiment') {
          element.revision = (element.revision || 1) + 1
          affected.experimentIds.push(element.experimentId)
        } else {
          affected.outcomeIds.push(element.outcomeId)
          const parent = findById(next.experiments, 'experimentId', element.experimentId)
          if (parent && parent.status !== 'human_confirmed') {
            parent.status = 'human_rejected'
            parent.revision = (parent.revision || 1) + 1
            affected.experimentIds.push(parent.experimentId)
          }
        }
        mutated = true
        break
      }
      case 'defer': {
        if (event.target.kind === 'package') {
          for (const experiment of next.experiments) {
            if (experiment.status !== 'human_confirmed' && experiment.status !== 'human_rejected') {
              experiment.status = 'needs_review'
              affected.experimentIds.push(experiment.experimentId)
            }
          }
          mutated = true
          break
        }
        const element = requireTarget()
        if (event.target.kind !== 'experiment' && event.target.kind !== 'outcome') {
          throw fail('invalid_input', `defer targets must be package, experiment or outcome, got '${event.target.kind}'`)
        }
        element.status = 'needs_review'
        if (event.target.kind === 'experiment') {
          element.revision = (element.revision || 1) + 1
          affected.experimentIds.push(element.experimentId)
        } else {
          affected.outcomeIds.push(element.outcomeId)
          const parent = findById(next.experiments, 'experimentId', element.experimentId)
          if (parent && parent.status !== 'human_confirmed' && parent.status !== 'human_rejected') {
            parent.status = 'needs_review'
            parent.revision = (parent.revision || 1) + 1
            affected.experimentIds.push(parent.experimentId)
          }
        }
        mutated = true
        break
      }
      case 'edit': {
        if (event.after === undefined) throw fail('invalid_input', "edit requires an 'after' value")
        const element = requireTarget()
        const isPackage = event.target.kind === 'package'
        if (isPackage) {
          if (event.after && typeof event.after === 'object') {
            for (const key of ['paperId', 'runId', 'revision']) {
              if (event.after[key] !== undefined && event.after[key] !== next[key]) {
                throw fail('immutable_field', `package field '${key}' is immutable in a review edit`, {
                  field: key,
                  before: next[key],
                  after: event.after[key],
                })
              }
            }
          }
          if (event.target.field) {
            setDottedPath(next, event.target.field, event.after)
          } else {
            for (const key of ['meta', 'coverage', 'flags', 'provenance']) {
              if (event.after[key] !== undefined) next[key] = clone(event.after[key])
            }
          }
          mutated = true
          break
        }
        const immutableIdField = idField(event.target.kind)
        if (immutableIdField) {
          const patch = event.target.field ? undefined : event.after
          const targetsIdField =
            event.target.field === immutableIdField ||
            (typeof event.target.field === 'string' && event.target.field.startsWith(`${immutableIdField}.`))
          const rewritesId =
            patch && typeof patch === 'object' && patch[immutableIdField] !== undefined && patch[immutableIdField] !== element[immutableIdField]
          if (targetsIdField || rewritesId) {
            throw fail('immutable_field', `${event.target.kind} id '${element[immutableIdField]}' cannot be edited; add a new element instead`, {
              field: immutableIdField,
              id: element[immutableIdField],
            })
          }
        }
        const patched = event.target.field
          ? (() => {
              const copy = clone(element)
              setDottedPath(copy, event.target.field, event.after)
              return copy
            })()
          : mergeElement(element, event.after)
        const collection = collectionName(event.target.kind)
        const field = idField(event.target.kind)
        next[collection] = next[collection].map(item => (item[field] === patched[field] ? patched : item))
        if (event.target.kind === 'template') {
          patched.revision = (element.revision || 1) + 1
          affected.templateIds.push(patched.templateId)
          for (const experiment of next.experiments) {
            if (experiment.templateRef === patched.templateId) {
              experiment.status = 'needs_review'
              affected.experimentIds.push(experiment.experimentId)
            }
          }
        } else if (event.target.kind === 'experiment') {
          patched.revision = (element.revision || 1) + 1
          affected.experimentIds.push(patched.experimentId)
        } else if (event.target.kind === 'outcome') {
          affected.outcomeIds.push(patched.outcomeId)
        } else {
          affected.evidenceIds.push(patched.evidenceId)
        }
        mutated = true
        break
      }
      case 'add': {
        if (event.after === undefined) throw fail('invalid_input', "add requires an 'after' value")
        const kind = event.after.kind || event.target.kind
        const collection = collectionName(kind)
        if (!collection) throw fail('invalid_input', `cannot add target kind '${kind}'`)
        const value = event.after.value ?? event.after.item
        if (value === null || typeof value !== 'object') {
          throw fail('invalid_input', 'add requires after.value with the new element object')
        }
        const element = clone(value)
        const field = idField(kind)
        if (!element[field]) throw fail('invalid_input', `new ${kind} must carry ${field}`)
        if (next[collection].some(item => item[field] === element[field])) {
          throw fail('id_duplicate', `${kind} id '${element[field]}' already exists`, { id: element[field] })
        }
        next[collection] = [...next[collection], element]
        if (kind === 'experiment') affected.experimentIds.push(element.experimentId)
        if (kind === 'outcome') affected.outcomeIds.push(element.outcomeId)
        if (kind === 'template') affected.templateIds.push(element.templateId)
        if (kind === 'evidence') affected.evidenceIds.push(element.evidenceId)
        mutated = true
        break
      }
      case 'delete': {
        const kind = event.target.kind
        const collection = collectionName(kind)
        if (!collection) throw fail('invalid_input', `cannot delete target kind '${kind}'`)
        const field = idField(kind)
        const element = requireTarget()
        if (kind === 'evidence') {
          const inUse = [
            ...next.experiments.filter(item => (item.evidenceRefs || []).includes(element.evidenceId)).map(item => item.experimentId),
            ...next.outcomes.filter(item => (item.evidenceRefs || []).includes(element.evidenceId)).map(item => item.outcomeId),
          ]
          if (inUse.length > 0) {
            throw fail('evidence_in_use', `cannot delete evidence '${element.evidenceId}'; still referenced`, { referencedBy: inUse })
          }
        }
        next[collection] = next[collection].filter(item => item[field] !== element[field])
        if (kind === 'experiment') {
          const removedOutcomes = next.outcomes.filter(item => item.experimentId === element.experimentId)
          next.outcomes = next.outcomes.filter(item => item.experimentId !== element.experimentId)
          affected.experimentIds.push(element.experimentId)
          affected.outcomeIds.push(...removedOutcomes.map(item => item.outcomeId))
        } else if (kind === 'outcome') {
          affected.outcomeIds.push(element.outcomeId)
        } else if (kind === 'template') {
          affected.templateIds.push(element.templateId)
          for (const experiment of next.experiments) {
            if (experiment.templateRef === element.templateId) {
              delete experiment.templateRef
              experiment.status = 'needs_review'
              affected.experimentIds.push(experiment.experimentId)
            }
          }
        } else {
          affected.evidenceIds.push(element.evidenceId)
        }
        mutated = true
        break
      }
      case 'approve_template_patch': {
        const element = requireTarget()
        if (event.target.kind !== 'template') {
          throw fail('invalid_input', "approve_template_patch target must be a template")
        }
        element.revision = (element.revision || 1) + 1
        affected.templateIds.push(element.templateId)
        for (const experiment of next.experiments) {
          if (experiment.templateRef === element.templateId) {
            experiment.status = 'needs_review'
            affected.experimentIds.push(experiment.experimentId)
          }
        }
        mutated = true
        break
      }
      case 'reopen': {
        if (event.target.kind === 'package') {
          for (const experiment of next.experiments) {
            if (experiment.status !== 'human_rejected') {
              experiment.status = 'needs_review'
              affected.experimentIds.push(experiment.experimentId)
            }
          }
          for (const outcome of next.outcomes) {
            if (outcome.status !== 'human_rejected') {
              outcome.status = 'needs_review'
              affected.outcomeIds.push(outcome.outcomeId)
            }
          }
          mutated = true
          break
        }
        const element = requireTarget()
        if (event.target.kind !== 'experiment' && event.target.kind !== 'outcome') {
          throw fail('invalid_input', `reopen targets must be package, experiment or outcome, got '${event.target.kind}'`)
        }
        element.status = 'needs_review'
        if (event.target.kind === 'experiment') {
          element.revision = (element.revision || 1) + 1
          affected.experimentIds.push(element.experimentId)
        } else {
          affected.outcomeIds.push(element.outcomeId)
          const parent = findById(next.experiments, 'experimentId', element.experimentId)
          if (parent && parent.status !== 'human_rejected') {
            parent.status = 'needs_review'
            parent.revision = (parent.revision || 1) + 1
            affected.experimentIds.push(parent.experimentId)
          }
        }
        mutated = true
        break
      }
      case 'next':
      case 'note':
        mutated = false
        break
      default:
        throw fail('invalid_input', `unsupported review action '${event.action}'`, { action: event.action })
    }

    let stored = latest
    let appended
    if (mutated) {
      next.revision = latest.revision + 1
      if (event.actor === 'human' && event.action === 'confirm') applyHumanFlag(next, event, next.revision)
      stored = await store.putRevision(next, { actor: event.actor })
      appended = await store.appendEvent({ ...clone(event), reviewRevision: stored.revision })
    } else {
      appended = await store.appendEvent(clone(event))
    }
    warn(`event ${event.eventId} (${event.action}, ${event.actor}) -> revision ${stored.revision}`)
    const events = store.listEvents(stored.paperId, stored.runId)
    const index = store.getIndex(stored.paperId, stored.runId)
    return {
      package: stored,
      revision: stored.revision,
      createdRevision: mutated ? stored.revision : null,
      event: appended,
      affected,
      stats: computeStats(stored, events, index),
    }
  }

  /**
   * Re-open a reviewed package: every confirmed or deferred entry returns to
   * `needs_review` in a new revision. Human action only.
   */
  async function reopen(paperId, reason, { runId, actorId = 'human' } = {}) {
    const row = resolveRun(paperId, runId)
    return applyEvent(
      {
        schemaVersion: '0.1.0',
        eventId: newEventId(),
        paperId: row.paperId,
        runId: row.runId,
        reviewRevision: row.latestRevision,
        target: { kind: 'package', id: row.paperId },
        action: 'reopen',
        actor: 'human',
        actorId,
        note: reason || 'reopened for review',
        createdAt: now(),
      },
      { source: 'human' },
    )
  }

  return { listPapers, getPackage, getStats, applyEvent, reopen, listRevisions, resolveRun }
}
