/**
 * Revisioned, append-only review-package store on the DSH host
 * `storageDomain` service.
 *
 * Storage layout is `per-record` (one JSON document per record under
 * `$DSH_HOME/storages/chemdata_review/<table>/<key>.json`). That backend
 * requires keys matching `[A-Za-z0-9_-]+`, so every logical id is escaped with
 * an injective `_<hex>_` scheme before it becomes a key; the original ids stay
 * inside the record values and in the contract fields.
 *
 * Tables: `review_packages`, `review_events` (append-only), `packages_index`,
 * `feedback_candidates`, `export_jobs`.
 *
 * Critical invariant policy notes (kept precise, not aspirational):
 *  1. stable unique ids, never reused across revisions — enforced in
 *     `checkPackageInvariants`,
 *  2. confirmed elements carry evidence refs, and a page-less evidence anchor
 *     requires the package-level `SEED_ROW_ANCHOR` flag — enforced here,
 *  3. literature-vs-inference separation is a POLICY, not a value diff: the
 *     agent-facing tool cannot edit/add/delete or confirm at all
 *     (`src/tools.js` human-only gate), the human RPC path records an audited
 *     `before`/`after` event per change, and the `rph` export emits literature
 *     facts only. This store does not attempt to detect mechanistic inference,
 *  4. an agent actor can never write `human_confirmed` — enforced here,
 *  5. the machine baseline (revision 1) is immutable; corrections are new
 *     records — enforced here,
 *  6. every stored record keeps paperId/runId/revision — enforced by the
 *     frozen contract validation plus the index.
 */

import { createHash } from 'node:crypto'
import { isDeepStrictEqual } from 'node:util'
import { assertValid, clone, fail, loadContracts } from './schema.js'

/** The DSH storage spec for this plugin's domain. */
export function createDomainSpec() {
  // DSH validates stored records at open with `valueSchema.parse(value)` only.
  // A plain `{parse}` shim is a duck-typed equivalent of a zod schema for that
  // single call site (verified in @deepseek-ai/dsh-storage-domain src/index.ts
  // line 128); the store validates every write against the frozen contracts
  // itself, so no zod dependency is needed.
  const record = name => ({
    parse(value) {
      if (value === null || typeof value !== 'object' || Array.isArray(value)) {
        throw new Error(`chemdata_review.${name}: stored record must be a JSON object`)
      }
      return value
    },
  })
  return {
    name: 'chemdata_review',
    version: 1,
    layout: 'per-record',
    tables: {
      // DSH reads `spec.tables[name].valueSchema.parse(value)` when it re-loads
      // persisted records at open time, so the schema must sit under
      // `valueSchema` — not directly on the table declaration.
      review_packages: { valueSchema: record('review_packages') },
      review_events: { valueSchema: record('review_events') },
      packages_index: { valueSchema: record('packages_index') },
      feedback_candidates: { valueSchema: record('feedback_candidates') },
      export_jobs: { valueSchema: record('export_jobs') },
    },
  }
}

/** Escape any id into a storage-key-safe segment (injective, `_` is escaped too). */
export function safeKeySegment(value) {
  return String(value).replace(/[^A-Za-z0-9-]/g, ch => `_${ch.codePointAt(0).toString(16)}_`)
}

export const packageKey = (paperId, runId, revision) =>
  `pkg_${safeKeySegment(paperId)}__${safeKeySegment(runId)}__r${revision}`
export const indexKey = (paperId, runId) => `idx_${safeKeySegment(paperId)}__${safeKeySegment(runId)}`
export const eventKey = eventId => `evt_${safeKeySegment(eventId)}`
export const candidateKey = candidateId => `cand_${safeKeySegment(candidateId)}`
export const exportJobKey = jobId => `job_${safeKeySegment(jobId)}`

const ID_COLLECTIONS = {
  templates: 'templateId',
  experiments: 'experimentId',
  outcomes: 'outcomeId',
  evidence: 'evidenceId',
  flags: 'flagId',
}

function deepContainsStatus(value, wanted) {
  if (value === null || typeof value !== 'object') return false
  if (Array.isArray(value)) return value.some(item => deepContainsStatus(item, wanted))
  for (const [key, item] of Object.entries(value)) {
    if (key === 'status' && item === wanted) return true
    if (deepContainsStatus(item, wanted)) return true
  }
  return false
}

function collectIds(pkg) {
  const ids = {}
  for (const [collection, field] of Object.entries(ID_COLLECTIONS)) {
    ids[collection] = new Set((pkg[collection] || []).map(item => item?.[field]).filter(Boolean))
  }
  return ids
}

function requireArray(pkg, collection) {
  const value = pkg[collection]
  if (!Array.isArray(value)) throw fail('schema_invalid', `${collection} must be an array`, { collection })
  return value
}

/**
 * Enforce the six invariants on a candidate review package.
 * @param {object} pkg candidate package
 * @param {object|null} previous latest revision before this one, if any
 * @param {Array<object>} history earlier revisions (for id-reuse checks)
 * @param {'agent'|'human'} actor who produced the write
 */
export function checkPackageInvariants(pkg, previous, history, actor) {
  if (actor !== 'agent' && actor !== 'human') {
    throw fail('invalid_input', `unknown actor '${actor}'`, { actor })
  }
  if (!Number.isInteger(pkg.revision) || pkg.revision < 1) {
    throw fail('schema_invalid', 'package.revision must be a positive integer', { revision: pkg.revision })
  }

  // Invariant 1: stable ids, unique within the package.
  const seen = new Map()
  const ids = collectIds(pkg)
  for (const [collection, field] of Object.entries(ID_COLLECTIONS)) {
    requireArray(pkg, collection)
    for (const item of pkg[collection]) {
      const id = item?.[field]
      if (typeof id !== 'string' || id === '') {
        throw fail('schema_invalid', `${collection} entry is missing ${field}`, { collection })
      }
      if (seen.has(id)) {
        throw fail('id_duplicate', `id '${id}' appears in both ${seen.get(id)} and ${collection}`, { id, collections: [seen.get(id), collection] })
      }
      seen.set(id, collection)
    }
  }

  // Invariant 1 (across revisions): ids are never reused.
  const previousIds = previous ? collectIds(previous) : null
  for (const collection of Object.keys(ID_COLLECTIONS)) {
    const olderHistory = history.filter(item => item.revision < pkg.revision)
    for (const id of ids[collection]) {
      if (previousIds && previousIds[collection].has(id)) continue
      const resurrected = olderHistory.some(item => collectIds(item)[collection].has(id))
      if (resurrected) {
        throw fail('id_reused', `id '${id}' was used in an earlier revision and cannot be reused`, { id, collection })
      }
    }
  }

  // Invariant 2 (provenance): a page-less anchor is seed-row provenance and
  // MUST be declared by a package-level SEED_ROW_ANCHOR flag (contracts/README).
  const hasSeedRowFlag = (pkg.flags || []).some(flag => flag?.code === 'SEED_ROW_ANCHOR')
  for (const item of pkg.evidence) {
    const anchor = item?.anchor
    if (anchor === null || typeof anchor !== 'object') {
      throw fail('schema_invalid', `evidence '${item?.evidenceId}' has no anchor object`, { evidenceId: item?.evidenceId })
    }
    const hasPage = Number.isInteger(anchor.page)
    const hasStructuredLocator = ['sourcePath', 'entry', 'sheet'].some(key => typeof anchor[key] === 'string' && anchor[key] !== '')
    if (!hasPage && !hasStructuredLocator) {
      throw fail('schema_invalid', `evidence '${item?.evidenceId}' anchor has neither a page nor a structured locator`, {
        evidenceId: item?.evidenceId,
      })
    }
    if (!hasPage && !hasSeedRowFlag) {
      throw fail(
        'seed_row_anchor_unflagged',
        `evidence '${item?.evidenceId}' has a page-less anchor but the package carries no SEED_ROW_ANCHOR flag; ` +
          'seed-row provenance must be declared explicitly (contracts/README.md)',
        { evidenceId: item?.evidenceId, requiredFlag: 'SEED_ROW_ANCHOR' },
      )
    }
  }

  // Invariant 2: references resolve and confirmed fields carry evidence.
  const evidence = ids.evidence
  const flagIds = ids.flags
  const templateIds = ids.templates
  const experimentIds = ids.experiments
  for (const template of pkg.templates) {
    for (const ref of template.evidenceRefs || []) {
      if (!evidence.has(ref)) throw fail('reference_missing', `template '${template.templateId}' references unknown evidence '${ref}'`, { ref, collection: 'evidence' })
    }
  }
  for (const experiment of pkg.experiments) {
    if (experiment.paperId !== pkg.paperId) {
      throw fail('invalid_input', `experiment '${experiment.experimentId}' paperId '${experiment.paperId}' does not match package paperId '${pkg.paperId}'`, {
        experimentId: experiment.experimentId,
      })
    }
    if (experiment.templateRef !== undefined && !templateIds.has(experiment.templateRef)) {
      throw fail('reference_missing', `experiment '${experiment.experimentId}' references unknown template '${experiment.templateRef}'`, {
        ref: experiment.templateRef,
      })
    }
    for (const ref of experiment.evidenceRefs || []) {
      if (!evidence.has(ref)) throw fail('reference_missing', `experiment '${experiment.experimentId}' references unknown evidence '${ref}'`, { ref })
    }
    for (const ref of experiment.flags || []) {
      if (!flagIds.has(ref)) throw fail('reference_missing', `experiment '${experiment.experimentId}' references unknown flag '${ref}'`, { ref, collection: 'flags' })
    }
    if (experiment.status === 'human_confirmed' && (experiment.evidenceRefs || []).length === 0) {
      throw fail('missing_evidence', `experiment '${experiment.experimentId}' cannot be human_confirmed without an evidence anchor`, {
        experimentId: experiment.experimentId,
      })
    }
  }
  for (const outcome of pkg.outcomes) {
    if (!experimentIds.has(outcome.experimentId)) {
      throw fail('reference_missing', `outcome '${outcome.outcomeId}' references unknown experiment '${outcome.experimentId}'`, {
        ref: outcome.experimentId,
      })
    }
    for (const ref of outcome.evidenceRefs || []) {
      if (!evidence.has(ref)) throw fail('reference_missing', `outcome '${outcome.outcomeId}' references unknown evidence '${ref}'`, { ref })
    }
    if (outcome.status === 'human_confirmed' && (outcome.evidenceRefs || []).length === 0) {
      throw fail('missing_evidence', `outcome '${outcome.outcomeId}' cannot be human_confirmed without an evidence anchor`, {
        outcomeId: outcome.outcomeId,
      })
    }
  }

  // Invariant 4: a machine actor can never introduce a human confirmation.
  if (actor === 'agent') {
    const previousStatus = (collection, id, field) => {
      const found = (previous?.[collection] || []).find(item => item?.[field] === id)
      return found?.status
    }
    for (const [collection, field] of [['experiments', 'experimentId'], ['outcomes', 'outcomeId']]) {
      for (const item of pkg[collection]) {
        if (item.status === 'human_confirmed' && previousStatus(collection, item[field], field) !== 'human_confirmed') {
          throw fail('agent_cannot_confirm', `an agent write cannot set ${collection}.${item[field]} to human_confirmed`, {
            collection,
            id: item[field],
          })
        }
      }
    }
  }

  return pkg
}

/** Latest-revision statistics computed from a package. */
export function packageCounts(pkg) {
  const total = pkg.experiments.length
  const verified = pkg.experiments.filter(item => item.status === 'human_confirmed').length
  const rejected = pkg.experiments.filter(item => item.status === 'human_rejected').length
  return { total, verified, rejected, pending: Math.max(0, total - verified - rejected) }
}

/**
 * Create the store over an already-open storage domain.
 * @param {{domain: object, logger?: object}} options
 */
export function createStore({ domain, logger }) {
  const packages = () => domain.table('review_packages')
  const events = () => domain.table('review_events')
  const index = () => domain.table('packages_index')
  const candidates = () => domain.table('feedback_candidates')
  const jobs = () => domain.table('export_jobs')

  const warn = message => logger?.warn?.(`chemdata store: ${message}`)

  function listIndex() {
    return [...index().entries()].map(([, value]) => clone(value)).sort((a, b) => String(a.paperId).localeCompare(String(b.paperId)) || String(a.runId).localeCompare(String(b.runId)))
  }

  function getIndex(paperId, runId) {
    const value = index().get(indexKey(paperId, runId))
    return value ? clone(value) : undefined
  }

  async function putIndex(record) {
    await index().put(indexKey(record.paperId, record.runId), clone(record))
  }

  function getPackage(paperId, runId, revision) {
    const value = packages().get(packageKey(paperId, runId, revision))
    return value ? clone(value) : undefined
  }

  function getLatest(paperId, runId) {
    const meta = getIndex(paperId, runId)
    if (meta) return getPackage(paperId, runId, meta.latestRevision)
    const revisions = listRevisions(paperId, runId)
    const last = revisions[revisions.length - 1]
    return last === undefined ? undefined : getPackage(paperId, runId, last)
  }

  function getBaseline(paperId, runId) {
    return getPackage(paperId, runId, 1)
  }

  function listRevisions(paperId, runId) {
    const prefix = `pkg_${safeKeySegment(paperId)}__${safeKeySegment(runId)}__r`
    const revisions = []
    for (const key of packages().keys()) {
      if (!String(key).startsWith(prefix)) continue
      const revision = Number(String(key).slice(prefix.length))
      if (Number.isInteger(revision)) revisions.push(revision)
    }
    return revisions.sort((a, b) => a - b)
  }

  function listPackages(paperId, runId) {
    return listRevisions(paperId, runId).map(revision => getPackage(paperId, runId, revision))
  }

  function listEvents(paperId, runId) {
    const rows = []
    for (const [, value] of events().entries()) {
      const event = clone(value)
      if (paperId !== undefined && event.paperId !== paperId) continue
      if (runId !== undefined && event.runId !== runId) continue
      rows.push(event)
    }
    return rows.sort((a, b) => {
      const left = `${a.createdAt || ''}\u0000${a.eventId || ''}`
      const right = `${b.createdAt || ''}\u0000${b.eventId || ''}`
      return left.localeCompare(right)
    })
  }

  function getEvent(eventId) {
    const value = events().get(eventKey(eventId))
    return value ? clone(value) : undefined
  }

  function buildIndex(pkg, previousIndex, extras = {}) {
    const counts = packageCounts(pkg)
    return {
      paperId: pkg.paperId,
      runId: pkg.runId,
      latestRevision: pkg.revision,
      baselineRevision: 1,
      updatedAt: extras.updatedAt || new Date().toISOString(),
      ...counts,
      humanReviewMs: previousIndex?.humanReviewMs ?? 0,
      humanEvents: previousIndex?.humanEvents ?? 0,
      confirmations: previousIndex?.confirmations ?? [],
      lastEventAt: previousIndex?.lastEventAt ?? null,
      statusCounts: {
        machine: pkg.experiments.filter(item => item.status === 'machine').length,
        imported: pkg.experiments.filter(item => item.status === 'imported').length,
        needs_review: pkg.experiments.filter(item => item.status === 'needs_review').length,
        human_confirmed: counts.verified,
        human_rejected: counts.rejected,
      },
    }
  }

  /**
   * Write one new revision. Rejects any overwrite of an existing revision, and
   * any revision that is not exactly `latest + 1`.
   * @param {object} pkg review package
   * @param {{actor: 'agent'|'human', now?: string}} options
   */
  async function putRevision(pkg, { actor = 'agent' } = {}) {
    assertValid(loadContracts().reviewPackage, pkg, 'review-package')
    if (typeof pkg.paperId !== 'string' || typeof pkg.runId !== 'string') {
      throw fail('invalid_input', 'package must carry paperId and runId')
    }
    const key = packageKey(pkg.paperId, pkg.runId, pkg.revision)
    if (packages().get(key) !== undefined) {
      if (pkg.revision === 1) {
        throw fail('immutable_baseline', `machine baseline for ${pkg.paperId}/${pkg.runId} already exists and is immutable`, {
          paperId: pkg.paperId,
          runId: pkg.runId,
          revision: 1,
        })
      }
      throw fail('revision_exists', `revision ${pkg.revision} for ${pkg.paperId}/${pkg.runId} already exists`, {
        paperId: pkg.paperId,
        runId: pkg.runId,
        revision: pkg.revision,
      })
    }
    const meta = getIndex(pkg.paperId, pkg.runId)
    const revisions = listRevisions(pkg.paperId, pkg.runId)
    if (revisions.length === 0) {
      if (pkg.revision !== 1) {
        throw fail('revision_gap', `first stored revision for ${pkg.paperId}/${pkg.runId} must be 1, got ${pkg.revision}`, {
          paperId: pkg.paperId,
          runId: pkg.runId,
          revision: pkg.revision,
        })
      }
    } else {
      const latest = meta?.latestRevision ?? revisions[revisions.length - 1]
      if (pkg.revision !== latest + 1) {
        throw fail('revision_gap', `revision must be ${latest + 1} after latest ${latest}, got ${pkg.revision}`, {
          paperId: pkg.paperId,
          runId: pkg.runId,
          revision: pkg.revision,
          latest,
        })
      }
    }
    const previous = revisions.length ? getPackage(pkg.paperId, pkg.runId, revisions[revisions.length - 1]) : null
    const history = listPackages(pkg.paperId, pkg.runId)
    checkPackageInvariants(pkg, previous, history, actor)

    await packages().put(key, clone(pkg))
    await putIndex(buildIndex(pkg, meta, { updatedAt: new Date().toISOString() }))
    warn(`stored ${pkg.paperId}/${pkg.runId} r${pkg.revision} (${actor})`)
    return clone(pkg)
  }

  /**
   * Append one review event. Append-only: an existing eventId with identical
   * content is treated as an idempotent retry; a different payload that reuses
   * an eventId (e.g. the workbench restarts its local sequence after reload)
   * is stored under a derived contract-valid id instead of overwriting or
   * dropping the audit record.
   * Invariant 4 is enforced here as a second line of defence.
   */
  async function appendEvent(event) {
    assertValid(loadContracts().reviewEvent, event, 'review-event')
    if (event.actor === 'agent') {
      if (event.action === 'confirm') {
        throw fail('agent_cannot_confirm', `an agent event cannot use action 'confirm'`, { eventId: event.eventId })
      }
      if (event.after !== undefined && deepContainsStatus(event.after, 'human_confirmed')) {
        throw fail('agent_cannot_confirm', `an agent event cannot set status human_confirmed`, { eventId: event.eventId })
      }
    }
    let record = event
    const existing = events().get(eventKey(event.eventId))
    if (existing !== undefined) {
      if (isDeepStrictEqual(existing, event)) return clone(existing)
      const digest = createHash('sha256').update(JSON.stringify(event)).digest('hex').slice(0, 10)
      let derivedId = `${event.eventId}__${digest}`
      let attempt = 1
      while (events().get(eventKey(derivedId)) !== undefined) {
        attempt += 1
        derivedId = `${event.eventId}__${digest}_${attempt}`
      }
      record = { ...clone(event), eventId: derivedId }
      warn(`duplicate event id '${event.eventId}' reused; stored audit record as '${derivedId}'`)
    }
    await events().put(eventKey(record.eventId), clone(record))
    const meta = getIndex(record.paperId, record.runId)
    if (meta) {
      const next = clone(meta)
      if (record.actor === 'human') {
        next.humanEvents = (next.humanEvents || 0) + 1
        if (Number.isFinite(record.elapsedMs)) next.humanReviewMs = (next.humanReviewMs || 0) + record.elapsedMs
        if (record.action === 'confirm') {
          next.confirmations = [
            ...(next.confirmations || []),
            {
              revision: record.reviewRevision,
              eventId: record.eventId,
              actorId: record.actorId || 'human',
              createdAt: record.createdAt,
            },
          ]
        }
      }
      next.lastEventAt = record.createdAt
      await putIndex(next)
    }
    return clone(record)
  }

  function listCandidates() {
    return [...candidates().entries()].map(([, value]) => clone(value)).sort((a, b) => String(a.id).localeCompare(String(b.id)))
  }

  function getCandidate(id) {
    const value = candidates().get(candidateKey(id))
    return value ? clone(value) : undefined
  }

  async function putCandidate(candidate) {
    await candidates().put(candidateKey(candidate.id), clone(candidate))
    return clone(candidate)
  }

  function listExportJobs() {
    return [...jobs().entries()].map(([, value]) => clone(value)).sort((a, b) => String(a.createdAt).localeCompare(String(b.createdAt)))
  }

  async function recordExportJob(job) {
    await jobs().put(exportJobKey(job.id), clone(job))
    return clone(job)
  }

  return {
    domain,
    listIndex,
    getIndex,
    putIndex,
    getPackage,
    getLatest,
    getBaseline,
    listRevisions,
    listPackages,
    putRevision,
    listEvents,
    getEvent,
    appendEvent,
    listCandidates,
    getCandidate,
    putCandidate,
    listExportJobs,
    recordExportJob,
  }
}

const DOMAIN_NAME = 'chemdata_review'
const OPEN_ATTEMPTS = 2

/** Stable description of one storage-open failure, safe to put in tool details. */
export function describeOpenError(error) {
  if (error === null || error === undefined) return { name: null, code: null, message: 'unknown storage-open failure' }
  return {
    name: typeof error.name === 'string' ? error.name : null,
    code: typeof error.code === 'string' ? error.code : null,
    message: typeof error.message === 'string' ? error.message : String(error),
    ...(error.cause ? { causeMessage: String(error.cause?.message ?? error.cause) } : {}),
  }
}

function isAlreadyOpen(error) {
  const described = describeOpenError(error)
  if (described.code === 'already-open') return true
  // The installed storage stack has TWO double-open surfaces: the domain's
  // DomainError('already-open') and the json backend's plain Error
  // ("unit 'X' is already open; a unit has exactly one live handle") which
  // carries no `code`. Match both shapes, never just the coded one.
  return /already[- ]open/i.test(described.message)
}

function delay(ms) {
  return new Promise(resolve => setTimeout(resolve, ms))
}

// One open attempt chain per domain name in this process: a second `apply()`
// can never race a first one into two live handles for the same domain.
const openQueues = new Map()

async function openOnce(storageDomain, options) {
  const domain = await storageDomain.open(createDomainSpec())
  return { domain, store: createStore({ domain, ...options }) }
}

/**
 * Open the storage domain with bounded, deterministic recovery for the
 * remove+install reload path.
 *
 * Recovery, per attempt: capture the failure, then if the facility exposes
 * `get(name)` and holds a live handle, `await handle.close()` (the domain name
 * is only freed after close completes); then retry. If `get` is absent or
 * returns nothing, retry once anyway after a short backoff. On final failure,
 * reject with `storage_open_failed` carrying `details.openError` and
 * `details.closeError` so degradation is diagnosable.
 *
 * @param {object} storageDomain the host `storageDomain` service
 * @param {object} [options]
 */
export async function openStore(storageDomain, options = {}) {
  const previous = openQueues.get(DOMAIN_NAME) ?? Promise.resolve()
  const task = previous.catch(() => {}).then(async () => {
    const attempts = []
    let lastCloseError = null
    for (let attempt = 1; attempt <= OPEN_ATTEMPTS; attempt += 1) {
      try {
        return { ...(await openOnce(storageDomain, options)), attempts }
      } catch (error) {
        const openError = describeOpenError(error)
        attempts.push({ attempt, openError })
        if (attempt === OPEN_ATTEMPTS) {
          throw fail('storage_open_failed', `could not open storage domain '${DOMAIN_NAME}': ${openError.message}`, {
            domain: DOMAIN_NAME,
            attempts,
            openError,
            closeError: lastCloseError,
          })
        }
        if (!isAlreadyOpen(error)) {
          // A non-double-open failure gets its one retry as-is.
          await delay(25)
          continue
        }
        let closed = false
        try {
          if (typeof storageDomain.get === 'function') {
            const existing = storageDomain.get(DOMAIN_NAME)
            if (existing && typeof existing.close === 'function') {
              await existing.close()
              closed = true
            }
          }
        } catch (closeError) {
          lastCloseError = describeOpenError(closeError)
        }
        await delay(closed ? 10 : 75)
      }
    }
    // Unreachable: the loop either returns or throws on its last attempt.
    throw fail('storage_open_failed', `could not open storage domain '${DOMAIN_NAME}'`, { attempts })
  })
  openQueues.set(DOMAIN_NAME, task)
  try {
    return await task
  } finally {
    if (openQueues.get(DOMAIN_NAME) === task) openQueues.delete(DOMAIN_NAME)
  }
}
