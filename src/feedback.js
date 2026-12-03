/**
 * The learning loop.
 *
 * Human review events are classified into the contract's fixed error categories;
 * repeated failures propose deterministic candidate improvements. A candidate
 * may only become `approved` through a *hash-verified* regression report file:
 * the gate no longer accepts a caller-supplied `passed: true`. It requires the
 * report file to exist, its pinned sha256 to match, the candidate patch hash and
 * the current target-file hash to match, and the report's own suite counts to
 * show a real pass. Even an approved candidate is applied as a SUGGESTION file
 * under the configured workspace — this module never edits `skills/` or
 * `benchmark/` itself.
 */

import { createHash } from 'node:crypto'
import { existsSync } from 'node:fs'
import { mkdir, readFile, rename, writeFile } from 'node:fs/promises'
import { dirname, isAbsolute, join, resolve } from 'node:path'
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
    newFile: true,
    summary: 'Repeated condition-inheritance errors: proposal for a table-scope helper.',
    suggestion:
      'Add a helper that returns, per row, whether a condition cell is per-row or inherited from a merged/scaffold ' +
      'region, and records the scope explicitly instead of copying a neighbour value.',
  },
  scope_semantics: {
    kind: 'prompt_reference_update',
    targetFile: 'skills/chemdata/references/experimental-conditions.md',
    summary: 'Repeated scope-semantics errors: tighten the scope reference.',
    suggestion:
      'State that single_step / sequence / global may only be filled from textual evidence (step counts, "2 steps", ' +
      'total-yield wording) and must be not_reported when the text is silent.',
  },
  stereochemistry: {
    kind: 'prompt_reference_update',
    // The stereochemistry guidance is a lesson in the shipped skill, not a reference file.
    // v0.1.3 fix: the old mapping pointed at a file that does not exist.
    targetFile: 'skills/chemdata/lessons/stereochemistry.md',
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
    // Coverage accounting is stated in the skill itself; no references/coverage.md exists.
    targetFile: 'skills/chemdata/SKILL.md',
    summary: 'Repeated missing-experiment errors: strengthen coverage accounting.',
    suggestion:
      'Require every numbered entry (and every unnumbered row) in the source table to appear in coverage, with an ' +
      'explicit skipped/failed status, before the package is considered complete.',
  },
  competing_pathway: {
    kind: 'prompt_reference_update',
    // The output-discipline rule lives in the skill body ("desired/competing/side/unassigned").
    targetFile: 'skills/chemdata/SKILL.md',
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

function sha256Buffer(buffer) {
  return createHash('sha256').update(buffer).digest('hex')
}

/** Order-independent JSON text used for content-addressed candidate hashes. */
function stableStringify(value) {
  if (value === null || typeof value !== 'object') return JSON.stringify(value)
  if (Array.isArray(value)) return `[${value.map(stableStringify).join(',')}]`
  const keys = Object.keys(value).sort()
  return `{${keys.map(key => `${JSON.stringify(key)}:${stableStringify(value[key])}`).join(',')}}`
}

/** Canonical candidate-patch payload. A regression report must pin this exact content by sha256. */
export function candidatePatchPayload(candidate) {
  return {
    candidateId: candidate.id,
    kind: candidate.kind,
    category: candidate.category,
    targetFile: candidate.targetFile,
    summary: candidate.summary,
    suggestion: candidate.suggestion,
    evidenceEventIds: [...(candidate.evidenceEventIds || [])].sort(),
  }
}

/** sha256 of the canonical candidate patch; the value a regression report must reproduce. */
export function candidatePatchSha256(candidate) {
  return sha256(stableStringify(candidatePatchPayload(candidate)))
}

/** Schema id of the regression report a hash-verified gate consumes. */
export const REGRESSION_REPORT_SCHEMA = 'chemex-feedback-regression/1.0.0'

/** Strip an optional `#anchor` and resolve a candidate target path against the repo root. */
export function resolveTargetFile(targetFile, repoRoot = process.cwd()) {
  if (typeof targetFile !== 'string' || targetFile.trim() === '') return null
  const withoutAnchor = targetFile.split('#')[0]
  return isAbsolute(withoutAnchor) ? withoutAnchor : resolve(repoRoot, withoutAnchor)
}

/**
 * Audit every deterministic candidate mapping: each target must be an existing file, unless the
 * mapping explicitly declares `newFile: true` (a proposed tool that does not exist yet).
 */
export function auditCandidateTargets({ repoRoot = process.cwd() } = {}) {
  const entries = Object.entries(CANDIDATE_MAP).map(([category, mapping]) => {
    const newFile = mapping.newFile === true
    const path = resolveTargetFile(mapping.targetFile, repoRoot)
    const exists = path !== null && existsSync(path)
    return { category, kind: mapping.kind, targetFile: mapping.targetFile, newFile, exists, ok: newFile || exists }
  })
  const failures = entries.filter(entry => !entry.ok)
  return { ok: failures.length === 0, entries, failures }
}

function candidateIdFor(category, kind, eventIds) {
  const digest = sha256(`${category}\u0000${kind}\u0000${[...eventIds].sort().join(',')}`).slice(0, 16)
  return `cand_${digest}`
}

function safeFileSegment(value) {
  return String(value).replace(/[^A-Za-z0-9_.-]+/g, '_').replace(/^_+|_+$/g, '') || 'regression'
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

  async function resolvePinnedReportSha256(options, reportPath) {
    if (options.reportSha256 !== undefined && options.reportSha256 !== null) {
      const value = String(options.reportSha256).trim().toLowerCase()
      if (!/^[0-9a-f]{64}$/.test(value)) {
        throw fail('invalid_input', 'reportSha256 must be a 64-character hex sha256', { reportSha256: options.reportSha256 })
      }
      return value
    }
    try {
      const sidecar = await readFile(`${reportPath}.sha256`, 'utf8')
      const token = sidecar.trim().split(/\s+/)[0] || ''
      if (!/^[0-9a-f]{64}$/i.test(token)) {
        throw fail('unverified_regression', `sidecar '${reportPath}.sha256' does not contain a sha256`, { reportPath })
      }
      return token.toLowerCase()
    } catch (error) {
      if (error && error.code === 'ENOENT') return null
      throw error
    }
  }

  /**
   * Gate a candidate on a *hash-verified* regression report file.
   *
   * The caller-supplied `passed` boolean is no longer authoritative; it is only accepted as a
   * cross-check. Approval requires all of:
   *   1. the report file exists and its sha256 matches a pinned value
   *      (`reportSha256` option or a `<report>.sha256` sidecar);
   *   2. the report's `candidateSha256` equals sha256 of the canonical candidate patch;
   *   3. the report's `targetFile` equals the candidate target and the current target file's
   *      sha256 equals the report's `targetFileSha256` (the regression ran on this exact tree);
   *   4. the report's own suite counts show a real pass (`tests > 0`, 0 failures, 0 errors).
   * Any mismatch refuses approval; a caller assertion alone can never approve a candidate.
   */
  async function gate(candidateId, options = {}) {
    const { regressionRunId } = options
    if (typeof regressionRunId !== 'string' || regressionRunId.trim() === '') {
      throw fail('invalid_input', 'gate requires a regressionRunId from an actual benchmark run')
    }
    const candidate = await requireCandidate(candidateId)
    const repoRoot = options.repoRoot || config.repoRoot || process.cwd()
    const reportPath = options.reportPath
      || join(workspaceRoot, 'generated-tools', 'regressions', `${safeFileSegment(regressionRunId)}.json`)
    let reportBytes
    try {
      reportBytes = await readFile(reportPath)
    } catch (error) {
      if (error && error.code === 'ENOENT') {
        throw fail('unverified_regression', `gate requires a real regression report file at '${reportPath}'; a caller-supplied passed flag is not evidence`, {
          candidateId,
          regressionRunId,
          reportPath,
        })
      }
      throw fail('unverified_regression', `gate could not read the regression report at '${reportPath}'`, {
        candidateId,
        regressionRunId,
        reportPath,
        reason: String((error && error.message) || error),
      })
    }
    const reportSha256 = sha256Buffer(reportBytes)
    const pinnedSha256 = await resolvePinnedReportSha256(options, reportPath)
    if (pinnedSha256 === null) {
      throw fail('unverified_regression', `gate requires a pinned sha256 for '${reportPath}' (options.reportSha256 or a '<report>.sha256' sidecar)`, {
        candidateId,
        reportPath,
      })
    }
    if (pinnedSha256 !== reportSha256) {
      throw fail('regression_hash_mismatch', `regression report sha256 ${reportSha256} does not match the pinned ${pinnedSha256}`, {
        candidateId,
        reportPath,
        computed: reportSha256,
        pinned: pinnedSha256,
      })
    }
    let report
    try {
      report = JSON.parse(reportBytes.toString('utf8'))
    } catch {
      throw fail('unverified_regression', `regression report at '${reportPath}' is not valid JSON`, { candidateId, reportPath })
    }
    if (!report || report.schemaVersion !== REGRESSION_REPORT_SCHEMA) {
      throw fail('unverified_regression', `regression report schemaVersion must be '${REGRESSION_REPORT_SCHEMA}'`, {
        candidateId,
        reportPath,
        schemaVersion: report && report.schemaVersion,
      })
    }
    if (report.regressionRunId !== regressionRunId) {
      throw fail('regression_run_mismatch', `regression report is for run '${report.regressionRunId}', not requested '${regressionRunId}'`, {
        candidateId,
        reportPath,
      })
    }
    if (report.candidateId !== candidate.id) {
      throw fail('candidate_mismatch', `regression report is for candidate '${report.candidateId}', not '${candidate.id}'`, {
        candidateId,
        reportPath,
      })
    }
    const candidateSha256 = candidatePatchSha256(candidate)
    if (report.candidateSha256 !== candidateSha256) {
      throw fail('candidate_hash_mismatch', `regression report candidate sha256 ${report.candidateSha256} does not match the candidate patch ${candidateSha256}`, {
        candidateId,
        reportPath,
        expected: candidateSha256,
        reported: report.candidateSha256,
      })
    }
    if (report.targetFile !== candidate.targetFile) {
      throw fail('target_file_mismatch', `regression report target '${report.targetFile}' does not match candidate target '${candidate.targetFile}'`, {
        candidateId,
        reportPath,
      })
    }
    const targetPath = resolveTargetFile(candidate.targetFile, repoRoot)
    let targetBytes
    try {
      targetBytes = await readFile(targetPath)
    } catch {
      throw fail('target_hash_mismatch', `target file '${candidate.targetFile}' does not exist under '${repoRoot}'`, {
        candidateId,
        targetFile: candidate.targetFile,
        repoRoot,
      })
    }
    const targetFileSha256 = sha256Buffer(targetBytes)
    if (report.targetFileSha256 !== targetFileSha256) {
      throw fail('target_hash_mismatch', `target file '${candidate.targetFile}' sha256 ${targetFileSha256} does not match the regression report ${report.targetFileSha256}`, {
        candidateId,
        targetFile: candidate.targetFile,
        computed: targetFileSha256,
        reported: report.targetFileSha256,
      })
    }
    const suite = report.suite && typeof report.suite === 'object' ? report.suite : {}
    const suitePassed = report.passed === true
      && Number.isInteger(suite.tests) && suite.tests > 0
      && suite.failures === 0 && suite.errors === 0
      && suite.passed === suite.tests
    if (options.passed === true && !suitePassed) {
      throw fail('unverified_regression', 'caller asserted passed=true but the hash-verified regression report does not show a clean pass', {
        candidateId,
        reportPath,
        suite,
      })
    }
    const verifiedAt = now()
    const regression = {
      runId: regressionRunId,
      passed: suitePassed,
      verified: true,
      reportPath,
      reportSha256,
      candidateSha256,
      targetFile: candidate.targetFile,
      targetFileSha256,
      baselineTargetFileSha256: typeof report.baselineTargetFileSha256 === 'string' ? report.baselineTargetFileSha256 : null,
      suite: {
        command: typeof suite.command === 'string' ? suite.command : null,
        tests: Number.isInteger(suite.tests) ? suite.tests : null,
        passed: Number.isInteger(suite.passed) ? suite.passed : null,
        failures: Number.isInteger(suite.failures) ? suite.failures : null,
        errors: Number.isInteger(suite.errors) ? suite.errors : null,
        skipped: Number.isInteger(suite.skipped) ? suite.skipped : null,
      },
      artifacts: Array.isArray(report.artifacts) ? report.artifacts : [],
      verifiedAt,
    }
    const next = {
      ...candidate,
      status: suitePassed ? 'approved' : 'candidate',
      regression,
      approvedAt: suitePassed ? verifiedAt : candidate.approvedAt || null,
    }
    return store.putCandidate(next)
  }

  /** Re-verify that an approved candidate's report and target file are still the ones tested. */
  async function requireFreshRegression(candidate, repoRoot) {
    const regression = candidate.regression
    if (!regression || regression.verified !== true || regression.passed !== true) {
      throw fail('not_approved', `candidate '${candidate.id}' has no hash-verified passing regression report recorded`, {
        candidateId: candidate.id,
      })
    }
    const targetPath = resolveTargetFile(candidate.targetFile, repoRoot)
    let targetBytes
    try {
      targetBytes = await readFile(targetPath)
    } catch {
      throw fail('stale_regression', `target file '${candidate.targetFile}' is missing; cannot apply a regression-verified suggestion`, {
        candidateId: candidate.id,
        targetFile: candidate.targetFile,
      })
    }
    if (sha256Buffer(targetBytes) !== regression.targetFileSha256) {
      throw fail('stale_regression', `target file '${candidate.targetFile}' changed after the regression ran (sha256 mismatch)`, {
        candidateId: candidate.id,
        targetFile: candidate.targetFile,
      })
    }
    if (typeof regression.reportPath === 'string') {
      let reportBytes
      try {
        reportBytes = await readFile(regression.reportPath)
      } catch {
        throw fail('stale_regression', `regression report '${regression.reportPath}' is missing`, { candidateId: candidate.id })
      }
      if (sha256Buffer(reportBytes) !== regression.reportSha256) {
        throw fail('stale_regression', `regression report '${regression.reportPath}' changed after approval`, { candidateId: candidate.id })
      }
    }
    return true
  }

  /**
   * Write the approved candidate as a suggestion patch file under
   * `<workspaceRoot>/generated-tools/candidates/`. Never touches the skill or
   * benchmark trees.
   */
  async function apply(candidateId, options = {}) {
    const candidate = await requireCandidate(candidateId)
    if (candidate.status !== 'approved') {
      throw fail('not_approved', `candidate '${candidateId}' is '${candidate.status}'; a hash-verified passing regression report must approve it first`, {
        candidateId,
        status: candidate.status,
      })
    }
    const repoRoot = options.repoRoot || config.repoRoot || process.cwd()
    await requireFreshRegression(candidate, repoRoot)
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
