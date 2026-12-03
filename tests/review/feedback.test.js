import test from 'node:test'
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { candidatePatchSha256 } from '../../src/feedback.js'
import { REPO_ROOT, makeEvent, makeServices, makeSmallPackage } from '../helpers/fixtures.js'

async function seedWithEvents(services, events) {
  await services.store.putRevision(makeSmallPackage(), { actor: 'agent' })
  for (const event of events) await services.store.appendEvent(event)
}

function editEvent(index, overrides = {}) {
  return makeEvent({
    eventId: `evt_edit_${index}`,
    action: 'edit',
    target: { kind: 'experiment', id: 'exp_1', field: 'conditions.time' },
    before: { raw: '10 h' },
    after: { raw: '12 h', value: 12, operator: '=', unit: 'h' },
    errorCategory: 'yield_qualifier',
    ...overrides,
  })
}

function fileSha256(path) {
  return createHash('sha256').update(readFileSync(path)).digest('hex')
}

/**
 * Write a real regression report plus its `.sha256` sidecar, exactly as an external benchmark
 * runner would. The report pins the candidate patch hash and the target file hash, so the gate can
 * only approve against these bytes.
 */
function writeRegressionReport({ workspaceRoot, candidate, regressionRunId, suite, targetFileSha256 }) {
  const dir = join(workspaceRoot, 'generated-tools', 'regressions')
  mkdirSync(dir, { recursive: true })
  const reportPath = join(dir, `${regressionRunId}.json`)
  const report = {
    schemaVersion: 'chemex-feedback-regression/1.0.0',
    regressionRunId,
    candidateId: candidate.id,
    candidateSha256: candidatePatchSha256(candidate),
    targetFile: candidate.targetFile,
    targetFileSha256,
    baselineTargetFileSha256: null,
    suite,
    passed: suite.failures === 0 && suite.errors === 0 && suite.tests > 0 && suite.passed === suite.tests,
    artifacts: [],
    createdAt: '2026-12-03T00:00:00Z',
    createdBy: 'review-test',
  }
  const text = `${JSON.stringify(report, null, 2)}\n`
  writeFileSync(reportPath, text)
  const reportSha256 = createHash('sha256').update(text, 'utf8').digest('hex')
  writeFileSync(`${reportPath}.sha256`, `${reportSha256}\n`)
  return { reportPath, reportSha256, text }
}

test('classify groups events by contract error category', async () => {
  const services = makeServices()
  await seedWithEvents(services, [editEvent(1), editEvent(2), editEvent(3, { errorCategory: 'stereochemistry' })])
  const classification = services.feedback.classify()
  assert.equal(classification.categories[0].category, 'yield_qualifier')
  assert.equal(classification.categories[0].count, 2)
  assert.equal(classification.categories[1].category, 'stereochemistry')
  assert.equal(classification.classified, 3)
})

test('proposeCandidates creates deterministic candidates above the threshold', async () => {
  const services = makeServices()
  await seedWithEvents(services, [editEvent(1), editEvent(2)])
  const first = await services.feedback.proposeCandidates()
  assert.equal(first.created.length, 1)
  const candidate = first.created[0]
  assert.match(candidate.id, /^cand_[0-9a-f]{16}$/)
  assert.equal(candidate.kind, 'normalize_rule')
  assert.equal(candidate.targetFile, 'skills/chemdata/scripts/normalize.py')
  assert.equal(candidate.status, 'candidate')
  assert.deepEqual(candidate.evidenceEventIds, ['evt_edit_1', 'evt_edit_2'])

  const second = await services.feedback.proposeCandidates()
  assert.equal(second.created.length, 0)
  assert.equal(second.existing.length, 1)
  assert.equal((await services.feedback.listCandidates()).length, 1)
})

test('a failed regression report never approves a candidate', async () => {
  const services = makeServices()
  await seedWithEvents(services, [editEvent(1), editEvent(2)])
  const { created } = await services.feedback.proposeCandidates()
  const candidate = created[0]
  const targetFileSha256 = fileSha256(join(REPO_ROOT, candidate.targetFile))
  const { reportPath } = writeRegressionReport({
    workspaceRoot: services.workspaceRoot,
    candidate,
    regressionRunId: 'B02-p03-r1',
    targetFileSha256,
    suite: { command: 'python -m pytest tests/regression', tests: 128, passed: 127, failures: 1, errors: 0, skipped: 0 },
  })

  const gated = await services.feedback.gate(candidate.id, {
    regressionRunId: 'B02-p03-r1',
    reportPath,
    repoRoot: REPO_ROOT,
  })
  assert.equal(gated.status, 'candidate')
  assert.equal(gated.regression.passed, false)
  assert.equal(gated.regression.verified, true)
  await assert.rejects(() => services.feedback.apply(candidate.id, { repoRoot: REPO_ROOT }), error => error.code === 'not_approved')

  // A caller assertion is not evidence: a run without a report file cannot be gated at all.
  await assert.rejects(
    () => services.feedback.gate(candidate.id, { regressionRunId: 'B02-p03-no-report', repoRoot: REPO_ROOT }),
    error => error.code === 'unverified_regression',
  )
  await assert.rejects(() => services.feedback.gate(candidate.id, { passed: true }), error => error.code === 'invalid_input')
})

test('only a hash-verified passing regression report approves, and apply writes a suggestion outside skills/', async () => {
  const services = makeServices()
  await seedWithEvents(services, [editEvent(1), editEvent(2)])
  const { created } = await services.feedback.proposeCandidates()
  const id = created[0].id
  const candidate = created[0]
  await assert.rejects(() => services.feedback.apply(id, { repoRoot: REPO_ROOT }), error => error.code === 'not_approved')

  const targetFileSha256 = fileSha256(join(REPO_ROOT, candidate.targetFile))
  const { reportPath, reportSha256, text } = writeRegressionReport({
    workspaceRoot: services.workspaceRoot,
    candidate,
    regressionRunId: 'B02-p03-r1',
    targetFileSha256,
    suite: { command: 'python -m pytest tests/regression', tests: 128, passed: 128, failures: 0, errors: 0, skipped: 0 },
  })

  // Tampering with the report invalidates the pinned sha256.
  const tampered = text.replace('"tests": 128', '"tests": 129')
  writeFileSync(reportPath, tampered)
  await assert.rejects(
    () => services.feedback.gate(id, { regressionRunId: 'B02-p03-r1', reportPath, repoRoot: REPO_ROOT }),
    error => error.code === 'regression_hash_mismatch',
  )
  writeFileSync(reportPath, text)
  writeFileSync(`${reportPath}.sha256`, `${reportSha256}\n`)

  const approved = await services.feedback.gate(id, {
    regressionRunId: 'B02-p03-r1',
    reportPath,
    repoRoot: REPO_ROOT,
  })
  assert.equal(approved.status, 'approved')
  assert.equal(approved.regression.verified, true)
  assert.equal(approved.regression.reportSha256, reportSha256)
  assert.equal(approved.regression.candidateSha256, candidatePatchSha256(candidate))

  const applied = await services.feedback.apply(id, { repoRoot: REPO_ROOT })
  assert.ok(existsSync(applied.path))
  assert.ok(applied.path.startsWith(join(services.workspaceRoot, 'generated-tools', 'candidates')))
  const payload = JSON.parse(readFileSync(applied.path, 'utf8'))
  assert.equal(payload.candidateId, id)
  assert.equal(payload.regression.verified, true)
  assert.equal(payload.regression.reportSha256, reportSha256)
  assert.match(payload.note, /skills\/ and benchmark\/ were not modified/)
  assert.equal(applied.candidate.status, 'applied')
})

test('exportTrainingSet produces JSONL (field, before, after, category) rows', async () => {
  const services = makeServices()
  await seedWithEvents(services, [editEvent(1), editEvent(2)])
  const set = services.feedback.exportTrainingSet()
  assert.equal(set.count, 2)
  const rows = set.jsonl.trim().split('\n').map(line => JSON.parse(line))
  assert.equal(rows.length, 2)
  assert.equal(rows[0].field, 'conditions.time')
  assert.deepEqual(rows[0].before, { raw: '10 h' })
  assert.equal(rows[0].after.raw, '12 h')
  assert.equal(rows[0].category, 'yield_qualifier')
})
