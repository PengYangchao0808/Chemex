/**
 * The learning loop.
 *
 * Human review events are classified into the contract's fixed error categories;
 * repeated failures propose deterministic candidate improvements. A candidate
 * may only become `approved` through a passing regression run, and even an
 * approved candidate is applied as a SUGGESTION file under the configured
 * workspace — this module never edits `skills/` or `benchmark/` itself.
 */

import { createHash } from 'node:crypto'
import { existsSync } from 'node:fs'
import { mkdir, readFile, rename, writeFile } from 'node:fs/promises'
import { dirname, join } from 'node:path'
import { clone, fail } from './schema.js'

/** Deterministic category -> candidate mapping (contract enum keys only). */
export const CANDIDATE_MAP = Object.freeze({
  yield_qualifier: {
    kind: 'normalize_rule',
    targetFile: 'skills/chemdata/scripts/normalize.py',
    summary: 'Repeated yield-qualifier loss: extend the yield parser rules.',
    suggestion:
      'Add regression cases for every observed qualifier form ("<10%", "54%（2 steps）", "n.r.", "n.d.") and keep ' +
      'measure.raw verbatim while setting operator/value/scope. Do not collapse "<10%" into 10.',
  },
  condition_inheritance: {
    kind: 'table_scope_tool',
    targetFile: 'skills/chemdata/scripts/table_scope.py',
    summary: 'Repeated condition-inheritance errors: proposal for a table-scope helper.',
    suggestion:
      'Add a helper that returns, per row, whether a condition cell is per-row or inherited from a merged/scaffold ' +
      'region, and records the scope explicitly instead of copying a neighbour value.',
  },
  scope_semantics: {
    kind: 'prompt_reference_update',
    targetFile: 'skills/chemdata/references/scope.md',
    summary: 'Repeated scope-semantics errors: tighten the scope reference.',
    suggestion:
      'State that single_step / sequence / global may only be filled from textual evidence (step counts, "2 steps", ' +
      'total-yield wording) and must be not_reported when the text is silent.',
  },
  stereochemistry: {
    kind: 'prompt_reference_update',
    targetFile: 'skills/chemdata/references/stereochemistry.md',
    summary: 'Repeated stereochemistry errors: tighten the stereochemistry reference.',
    suggestion:
      'Require canonical SMILES with explicit @/@@ and E/Z kept from the drawing; never infer stereo from a 2D ' +
      'depiction without wedge/hash evidence; flag ambiguous centres instead of guessing.',
  },
  structure_misassignment: {
    kind: 'chem_rule',
    targetFile: 'skills/chemdata/scripts/chemistry.py',
    summary: 'Repeated structure-misassignment errors: extend structure verification.',
    suggestion:
      'Before accepting a product SMILES, run same-structure/substructure checks against the reported substrate and ' +
      'template, and fail closed with a flag when atom/bond counts are implausible.',
  },
  evidence_misalignment: {
    kind: 'evidence_tool',
    targetFile: 'skills/chemdata/scripts/document.py',
    summary: 'Repeated evidence-misalignment errors: improve anchor targeting.',
    suggestion:
      'When a quoted span cannot be located on the claimed page, return a candidate page list and a SEED_ROW style ' +
      'provenance flag rather than emitting a page anchor that does not contain the quote.',
  },
  missing_experiment: {
    kind: 'coverage_rule',
    targetFile: 'skills/chemdata/references/coverage.md',
    summary: 'Repeated missing-experiment errors: strengthen coverage accounting.',
    suggestion:
      'Require every numbered entry (and every unnumbered row) in the source table to appear in coverage, with an ' +
      'explicit skipped/failed status, before the package is considered complete.',
  },
  competing_pathway: {
    kind: 'prompt_reference_update',
    targetFile: 'skills/chemdata/references/scope.md',
    summary: 'Repeated competing-pathway errors: separate literature facts from mechanism.',
    suggestion:
      'Record side products only as reported literature facts (outcome.role "competing"/"side"); never add mechanistic ' +
      'inference or pathway ordering to the ReviewPackage.',
  },
  format: {
    kind: 'validator_rule',
    targetFile: 'src/schema.js',
    summary: 'Repeated format errors: tighten validation before review.',
    suggestion:
      'Add a pre-import validation summary that names every schema path rejected, so the agent fixes shape errors ' +
      'before a human opens the package.',
  },
  other: {
    kind: 'review_note',
    targetFile: 'docs/DETAIL.md',
    summary: 'Uncategorised review corrections: collect examples for triage.',
    suggestion:
      'Review the linked events, assign a concrete errorCategory on the next pass, and document the resolved ' +
      'behaviour in the bundle detail page.',
  },
})

const SUPPORTED_CATEGORIES = Object.freeze(Object.keys(CANDIDATE_MAP))

function sha256(text) {
  return createHash('sha256').update(text, 'utf8').digest('hex')
}

function candidateIdFor(category, kind, eventIds) {
  const digest = sha256(`${category}\u0000${kind}\u0000${[...eventIds].sort().join(',')}`).slice(0, 16)
  return `cand_${digest}`
}

async function writeAtomic(path, data) {
  await mkdir(dirname(path), { recursive: true })
  const temp = `${path}.tmp-${process.pid}-${Date.now()}`
  await writeFile(temp, data, 'utf8')
  await rename(temp, path)
}

/**
 * @param {{store: object, config: {workspaceRoot: string, feedbackThreshold?: number}, now?: () => string, logger?: object}} options
 */
export function createFeedback({ store, config, now = () => new Date().toISOString(), logger }) {
  const workspaceRoot = config.workspaceRoot
  const threshold = Number.isInteger(config.feedbackThreshold) ? config.feedbackThreshold : 2

  function allEvents({ paperId, runId } = {}) {
    const rows = []
    for (const row of store.listIndex()) {
      if (paperId && row.paperId !== paperId) continue
      if (runId && row.runId !== runId) continue
      rows.push(...store.listEvents(row.paperId, row.runId))
    }
    if (rows.length > 0) return rows
    return store.listEvents(paperId, runId)
  }

  /** Count review events per contract error category. */
  function classify(events) {
    const source = events || allEvents()
    const buckets = new Map()
    for (const event of source) {
      const category = SUPPORTED_CATEGORIES.includes(event.errorCategory) ? event.errorCategory : 'other'
      if (event.errorCategory === undefined && event.action !== 'edit' && event.action !== 'reject') continue
      const bucket = buckets.get(category) || { category, count: 0, eventIds: [] }
      bucket.count += 1
      bucket.eventIds.push(event.eventId)
      buckets.set(category, bucket)
    }
    const categories = [...buckets.values()].sort((a, b) => b.count - a.count || a.category.localeCompare(b.category))
    return {
      total: source.length,
      classified: categories.reduce((sum, item) => sum + item.count, 0),
      categories,
    }
  }

  /**
   * Create deterministic candidates for categories at or above the threshold.
   * Ids are content-derived, so proposing twice never duplicates a candidate.
   */
  async function proposeCandidates(options = {}) {
    const summary = classify(allEvents(options))
    const created = []
    const existing = []
    const skipped = []
    for (const category of summary.categories) {
      if (category.count < threshold) {
        skipped.push({ category: category.category, count: category.count, reason: `below threshold ${threshold}` })
        continue
      }
      const mapping = CANDIDATE_MAP[category.category] || CANDIDATE_MAP.other
      const id = candidateIdFor(category.category, mapping.kind, category.eventIds)
      const current = store.getCandidate(id)
      if (current) {
        existing.push(current)
        continue
      }
      const candidate = {
        id,
        kind: mapping.kind,
        category: category.category,
        summary: mapping.summary,
        suggestion: mapping.suggestion,
        targetFile: mapping.targetFile,
        evidenceEventIds: [...category.eventIds].sort(),
        evidenceCount: category.count,
        status: 'candidate',
        createdAt: now(),
        proposedBy: 'chemdata-feedback/0.1.0',
        regression: null,
        appliedPath: null,
        appliedAt: null,
      }
      created.push(await store.putCandidate(candidate))
      logger?.warn?.(`chemdata feedback: proposed ${id} for ${category.category} (${category.count} events)`)
    }
    return { threshold, classified: summary, created, existing, skipped, candidates: [...existing, ...created] }
  }

  async function requireCandidate(candidateId) {
    const candidate = store.getCandidate(candidateId)
    if (!candidate) throw fail('not_found', `feedback candidate '${candidateId}' not found`, { candidateId })
    return candidate
  }

  /**
   * Gate a candidate on an external regression run. Only `passed === true`
   * moves a candidate to `approved`; a failed run leaves it a candidate.
   */
  async function gate(candidateId, { regressionRunId, passed } = {}) {
    if (typeof regressionRunId !== 'string' || regressionRunId.trim() === '') {
      throw fail('invalid_input', 'gate requires a regressionRunId from an actual benchmark run')
    }
    const candidate = await requireCandidate(candidateId)
    const regression = {
      runId: regressionRunId,
      passed: passed === true,
      at: now(),
    }
    const next = {
      ...candidate,
      status: passed === true ? 'approved' : 'candidate',
      regression,
      approvedAt: passed === true ? regression.at : candidate.approvedAt || null,
    }
    return store.putCandidate(next)
  }

  /**
   * Write the approved candidate as a suggestion patch file under
   * `<workspaceRoot>/generated-tools/candidates/`. Never touches the skill or
   * benchmark trees.
   */
  async function apply(candidateId) {
    const candidate = await requireCandidate(candidateId)
    if (candidate.status !== 'approved') {
      throw fail('not_approved', `candidate '${candidateId}' is '${candidate.status}'; a passing regression run must approve it first`, {
        candidateId,
        status: candidate.status,
      })
    }
    if (!candidate.regression || candidate.regression.passed !== true) {
      throw fail('not_approved', `candidate '${candidateId}' has no passing regression run recorded`, { candidateId })
    }
    const dir = join(workspaceRoot, 'generated-tools', 'candidates')
    const path = join(dir, `${candidate.id}.patch.json`)
    const payload = {
      candidateId: candidate.id,
      kind: candidate.kind,
      category: candidate.category,
      targetFile: candidate.targetFile,
      summary: candidate.summary,
      suggestion: candidate.suggestion,
      evidenceEventIds: candidate.evidenceEventIds,
      regression: candidate.regression,
      generatedAt: now(),
      generator: { name: 'dsh-plugin-chemdata', version: '0.1.0' },
      note:
        'Suggestion only. This file was written under the configured workspace; skills/ and benchmark/ were not modified. ' +
        'A human must review and edit the target file, then rerun the regression.',
    }
    const text = `${JSON.stringify(payload, null, 2)}\n`
    await writeAtomic(path, text)
    const applied = await store.putCandidate({
      ...candidate,
      appliedPath: path,
      appliedAt: payload.generatedAt,
      status: 'applied',
    })
    return { path, bytes: Buffer.byteLength(text, 'utf8'), sha256: sha256(text), candidate: applied }
  }

  /** JSONL training rows `(field, before, after, category)` from review events. */
  function exportTrainingSet(options = {}) {
    const rows = []
    for (const event of allEvents(options)) {
      if (event.before === undefined && event.after === undefined) continue
      if (event.action === 'note' || event.action === 'next') continue
      rows.push({
        paperId: event.paperId,
        runId: event.runId,
        eventId: event.eventId,
        action: event.action,
        field: event.target?.field || event.target?.kind || 'package',
        before: event.before === undefined ? null : clone(event.before),
        after: event.after === undefined ? null : clone(event.after),
        category: SUPPORTED_CATEGORIES.includes(event.errorCategory) ? event.errorCategory : 'other',
        at: event.createdAt,
      })
    }
    return {
      count: rows.length,
      rows,
      jsonl: rows.map(row => JSON.stringify(row)).join('\n') + (rows.length ? '\n' : ''),
    }
  }

  async function listCandidates() {
    return store.listCandidates()
  }

  return { classify, proposeCandidates, gate, apply, exportTrainingSet, listCandidates, threshold }
}

/** Verify that a suggestion file exists (used by diagnostics/tests). */
export function suggestionExists(path) {
  return existsSync(path)
}
