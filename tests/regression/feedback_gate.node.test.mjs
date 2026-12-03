/**
 * Gate-verifiability regression suite for src/feedback.js (V0.1.3 P1 fix).
 *
 * Run directly with a Node 20+ binary:
 *
 *     node --test tests/regression/feedback_gate.node.test.mjs
 *
 * These tests never mock the hash checks. They write a real regression report file plus its
 * `.sha256` sidecar, and point the gate at the real repository target file (or a temp repo root for
 * the stale-target case), so approval only happens when the bytes on disk match.
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  CANDIDATE_MAP,
  REGRESSION_REPORT_SCHEMA,
  auditCandidateTargets,
  candidatePatchPayload,
  candidatePatchSha256,
  createFeedback,
} from '../../src/feedback.js'

const REPO_ROOT = fileURLToPath(new URL('../..', import.meta.url))

function sha256Text(text) {
  return createHash('sha256').update(text, 'utf8').digest('hex')
}

function sha256File(path) {
  return createHash('sha256').update(readFileSync(path)).digest('hex')
}

function makeTempDir(prefix = 'chemdata-gate-') {
  return mkdtempSync(join(tmpdir(), prefix))
}

function makeMemoryStore() {
  const candidates = new Map()
  return {
    getCandidate: id => (candidates.has(id) ? structuredClone(candidates.get(id)) : undefined),
    putCandidate: async candidate => {
      const copy = structuredClone(candidate)
      candidates.set(copy.id, copy)
      return structuredClone(copy)
    },
    listCandidates: async () => [...candidates.values()].map(value => structuredClone(value)),
    listIndex: () => [],
    listEvents: () => [],
  }
}

function makeCandidate(overrides = {}) {
  return {
    id: 'cand_feedfacefeedface',
    kind: 'prompt_reference_update',
    category: 'stereochemistry',
    summary: 'Repeated stereochemistry errors: tighten the stereochemistry reference.',
    suggestion: 'Require explicit @/@@ from wedge/hash evidence; flag ambiguous centres instead of guessing.',
    targetFile: 'skills/chemdata/lessons/stereochemistry.md',
    evidenceEventIds: ['evt_a', 'evt_b'],
    evidenceCount: 2,
    status: 'candidate',
    createdAt: '2026-12-03T00:00:00Z',
    proposedBy: 'chemdata-feedback/0.1.0',
    regression: null,
    appliedPath: null,
    appliedAt: null,
    ...overrides,
  }
}

function suiteOf(overrides = {}) {
  return {
    command: 'python -m pytest tests/regression -q',
    tests: 128,
    passed: 128,
    failures: 0,
    errors: 0,
    skipped: 0,
    ...overrides,
  }
}

/** Write a real report file; optionally write the `.sha256` sidecar the gate pins against. */
function writeReport({ workspaceRoot, candidate, regressionRunId, targetFileSha256, targetFile, suite = suiteOf(), candidateSha256, sidecar = true, passed = true }) {
  const dir = join(workspaceRoot, 'generated-tools', 'regressions')
  mkdirSync(dir, { recursive: true })
  const reportPath = join(dir, `${regressionRunId}.json`)
  const report = {
    schemaVersion: REGRESSION_REPORT_SCHEMA,
    regressionRunId,
    candidateId: candidate.id,
    candidateSha256: candidateSha256 ?? candidatePatchSha256(candidate),
    targetFile: targetFile ?? candidate.targetFile,
    targetFileSha256,
    baselineTargetFileSha256: null,
    suite,
    passed,
    artifacts: [],
    createdAt: '2026-12-03T00:00:00Z',
    createdBy: 'feedback-gate-test',
  }
  const text = `${JSON.stringify(report, null, 2)}\n`
  writeFileSync(reportPath, text)
  const reportSha256 = sha256Text(text)
  if (sidecar) writeFileSync(`${reportPath}.sha256`, `${reportSha256}\n`)
  return { reportPath, reportSha256, text }
}

function makeServices() {
  const workspaceRoot = makeTempDir()
  const store = makeMemoryStore()
  const feedback = createFeedback({
    store,
    config: { workspaceRoot, repoRoot: REPO_ROOT, feedbackThreshold: 2 },
    now: () => '2026-12-03T00:00:00Z',
  })
  return { workspaceRoot, store, feedback }
}

test('candidate patch hash is deterministic and content-bound', () => {
  const candidate = makeCandidate()
  const reordered = { ...candidate }
  assert.equal(candidatePatchSha256(candidate), candidatePatchSha256(reordered))
  assert.deepEqual(candidatePatchPayload(candidate).evidenceEventIds, ['evt_a', 'evt_b'])
  const changed = { ...candidate, suggestion: `${candidate.suggestion} Extra clause.` }
  assert.notEqual(candidatePatchSha256(changed), candidatePatchSha256(candidate))
})

test('every CANDIDATE_MAP target is a real file or an explicit new-file proposal', () => {
  const audit = auditCandidateTargets({ repoRoot: REPO_ROOT })
  assert.equal(audit.ok, true, JSON.stringify(audit.failures))
  assert.equal(CANDIDATE_MAP.stereochemistry.targetFile, 'skills/chemdata/lessons/stereochemistry.md')
  const stereo = audit.entries.find(entry => entry.category === 'stereochemistry')
  assert.equal(stereo.exists, true)
  assert.equal(stereo.ok, true)
  for (const entry of audit.entries) {
    if (entry.newFile) continue
    assert.equal(entry.exists, true, `${entry.category} -> ${entry.targetFile}`)
  }
})

test('approves a candidate only on a matching report pinned by its sha256 sidecar', async () => {
  const services = makeServices()
  const candidate = makeCandidate()
  await services.store.putCandidate(candidate)
  const targetFileSha256 = sha256File(join(REPO_ROOT, candidate.targetFile))
  const { reportPath, reportSha256 } = writeReport({ workspaceRoot: services.workspaceRoot, candidate, regressionRunId: 'B02-p03-r1', targetFileSha256 })

  const approved = await services.feedback.gate(candidate.id, { regressionRunId: 'B02-p03-r1', reportPath, repoRoot: REPO_ROOT })
  assert.equal(approved.status, 'approved')
  assert.equal(approved.regression.verified, true)
  assert.equal(approved.regression.passed, true)
  assert.equal(approved.regression.reportSha256, reportSha256)
  assert.equal(approved.regression.candidateSha256, candidatePatchSha256(candidate))
  assert.equal(approved.regression.targetFileSha256, targetFileSha256)
})

test('rejects approval when the regression report file is absent', async () => {
  const services = makeServices()
  const candidate = makeCandidate()
  await services.store.putCandidate(candidate)
  await assert.rejects(
    () => services.feedback.gate(candidate.id, { regressionRunId: 'B02-p03-r1', repoRoot: REPO_ROOT }),
    error => error.code === 'unverified_regression',
  )
  // A caller-supplied passed flag alone can never approve.
  await assert.rejects(
    () => services.feedback.gate(candidate.id, { regressionRunId: 'B02-p03-r1', passed: true, repoRoot: REPO_ROOT }),
    error => error.code === 'unverified_regression',
  )
})

test('rejects approval when no sha256 is pinned for the report', async () => {
  const services = makeServices()
  const candidate = makeCandidate()
  await services.store.putCandidate(candidate)
  const targetFileSha256 = sha256File(join(REPO_ROOT, candidate.targetFile))
  const { reportPath } = writeReport({ workspaceRoot: services.workspaceRoot, candidate, regressionRunId: 'B02-p03-r1', targetFileSha256, sidecar: false })
  await assert.rejects(
    () => services.feedback.gate(candidate.id, { regressionRunId: 'B02-p03-r1', reportPath, repoRoot: REPO_ROOT }),
    error => error.code === 'unverified_regression',
  )
})

test('rejects a tampered report whose bytes no longer match the pinned sha256', async () => {
  const services = makeServices()
  const candidate = makeCandidate()
  await services.store.putCandidate(candidate)
  const targetFileSha256 = sha256File(join(REPO_ROOT, candidate.targetFile))
  const { reportPath, text } = writeReport({ workspaceRoot: services.workspaceRoot, candidate, regressionRunId: 'B02-p03-r1', targetFileSha256 })
  writeFileSync(reportPath, text.replace('"tests": 128', '"tests": 129'))
  await assert.rejects(
    () => services.feedback.gate(candidate.id, { regressionRunId: 'B02-p03-r1', reportPath, repoRoot: REPO_ROOT }),
    error => error.code === 'regression_hash_mismatch',
  )
})

test('rejects a report whose candidate patch hash does not match the candidate', async () => {
  const services = makeServices()
  const candidate = makeCandidate()
  await services.store.putCandidate(candidate)
  const targetFileSha256 = sha256File(join(REPO_ROOT, candidate.targetFile))
  const { reportPath } = writeReport({
    workspaceRoot: services.workspaceRoot,
    candidate,
    regressionRunId: 'B02-p03-r1',
    targetFileSha256,
    candidateSha256: '0'.repeat(64),
  })
  await assert.rejects(
    () => services.feedback.gate(candidate.id, { regressionRunId: 'B02-p03-r1', reportPath, repoRoot: REPO_ROOT }),
    error => error.code === 'candidate_hash_mismatch',
  )
})

test('rejects a report for a different target file', async () => {
  const services = makeServices()
  const candidate = makeCandidate()
  await services.store.putCandidate(candidate)
  const targetFileSha256 = sha256File(join(REPO_ROOT, candidate.targetFile))
  const { reportPath } = writeReport({
    workspaceRoot: services.workspaceRoot,
    candidate,
    regressionRunId: 'B02-p03-r1',
    targetFile: 'skills/chemdata/references/experimental-conditions.md',
    targetFileSha256,
  })
  await assert.rejects(
    () => services.feedback.gate(candidate.id, { regressionRunId: 'B02-p03-r1', reportPath, repoRoot: REPO_ROOT }),
    error => error.code === 'target_file_mismatch',
  )
})

test('rejects a report whose target-file hash does not match the current file', async () => {
  const services = makeServices()
  const candidate = makeCandidate()
  await services.store.putCandidate(candidate)
  const { reportPath } = writeReport({
    workspaceRoot: services.workspaceRoot,
    candidate,
    regressionRunId: 'B02-p03-r1',
    targetFileSha256: 'f'.repeat(64),
  })
  await assert.rejects(
    () => services.feedback.gate(candidate.id, { regressionRunId: 'B02-p03-r1', reportPath, repoRoot: REPO_ROOT }),
    error => error.code === 'target_hash_mismatch',
  )
})

test('an authentic failing regression report keeps the candidate unapproved', async () => {
  const services = makeServices()
  const candidate = makeCandidate()
  await services.store.putCandidate(candidate)
  const targetFileSha256 = sha256File(join(REPO_ROOT, candidate.targetFile))
  const { reportPath } = writeReport({
    workspaceRoot: services.workspaceRoot,
    candidate,
    regressionRunId: 'B02-p03-r1',
    targetFileSha256,
    suite: suiteOf({ tests: 128, passed: 127, failures: 1 }),
    // A report that claims passed while its own suite counts disagree must not approve either.
    passed: true,
  })
  const gated = await services.feedback.gate(candidate.id, { regressionRunId: 'B02-p03-r1', reportPath, repoRoot: REPO_ROOT })
  assert.equal(gated.status, 'candidate')
  assert.equal(gated.regression.verified, true)
  assert.equal(gated.regression.passed, false)
  await assert.rejects(() => services.feedback.apply(candidate.id, { repoRoot: REPO_ROOT }), error => error.code === 'not_approved')
})

test('apply refuses a target file that changed after the regression', async () => {
  const repoRoot = makeTempDir('chemdata-gate-repo-')
  const targetFile = 'docs/patch-target.md'
  mkdirSync(join(repoRoot, dirname(targetFile)), { recursive: true })
  writeFileSync(join(repoRoot, targetFile), 'v1\n')
  const services = makeServices()
  const candidate = makeCandidate({ targetFile })
  await services.store.putCandidate(candidate)
  const targetFileSha256 = sha256File(join(repoRoot, targetFile))
  const { reportPath } = writeReport({ workspaceRoot: services.workspaceRoot, candidate, regressionRunId: 'B02-p03-r1', targetFileSha256 })
  const approved = await services.feedback.gate(candidate.id, { regressionRunId: 'B02-p03-r1', reportPath, repoRoot })
  assert.equal(approved.status, 'approved')
  writeFileSync(join(repoRoot, targetFile), 'v2 after regression\n')
  await assert.rejects(
    () => services.feedback.apply(candidate.id, { repoRoot }),
    error => error.code === 'stale_regression',
  )
})

test('apply refuses a report that changed after approval', async () => {
  const services = makeServices()
  const candidate = makeCandidate()
  await services.store.putCandidate(candidate)
  const targetFileSha256 = sha256File(join(REPO_ROOT, candidate.targetFile))
  const { reportPath, text } = writeReport({ workspaceRoot: services.workspaceRoot, candidate, regressionRunId: 'B02-p03-r1', targetFileSha256 })
  await services.feedback.gate(candidate.id, { regressionRunId: 'B02-p03-r1', reportPath, repoRoot: REPO_ROOT })
  writeFileSync(reportPath, text.replace('"skipped": 0', '"skipped": 1'))
  await assert.rejects(
    () => services.feedback.apply(candidate.id, { repoRoot: REPO_ROOT }),
    error => error.code === 'stale_regression',
  )
})

test('apply writes a suggestion outside skills/ and records the verified evidence', async () => {
  const services = makeServices()
  const candidate = makeCandidate()
  await services.store.putCandidate(candidate)
  const targetFileSha256 = sha256File(join(REPO_ROOT, candidate.targetFile))
  const { reportPath, reportSha256 } = writeReport({ workspaceRoot: services.workspaceRoot, candidate, regressionRunId: 'B02-p03-r1', targetFileSha256 })
  await services.feedback.gate(candidate.id, { regressionRunId: 'B02-p03-r1', reportPath, repoRoot: REPO_ROOT })
  const applied = await services.feedback.apply(candidate.id, { repoRoot: REPO_ROOT })
  const payload = JSON.parse(readFileSync(applied.path, 'utf8'))
  assert.equal(payload.regression.verified, true)
  assert.equal(payload.regression.reportSha256, reportSha256)
  assert.match(payload.note, /skills\/ and benchmark\/ were not modified/)
  assert.equal(applied.path.startsWith(join(services.workspaceRoot, 'generated-tools', 'candidates')), true)
  assert.equal(applied.candidate.status, 'applied')
})
