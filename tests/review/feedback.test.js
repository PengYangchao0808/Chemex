import test from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { makeEvent, makeServices, makeSmallPackage } from '../helpers/fixtures.js'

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

test('a failed regression run never approves a candidate', async () => {
  const services = makeServices()
  await seedWithEvents(services, [editEvent(1), editEvent(2)])
  const { created } = await services.feedback.proposeCandidates()
  const gated = await services.feedback.gate(created[0].id, { regressionRunId: 'B02-p03-r1', passed: false })
  assert.equal(gated.status, 'candidate')
  assert.equal(gated.regression.passed, false)
  await assert.rejects(() => services.feedback.gate(created[0].id, { passed: true }), error => error.code === 'invalid_input')
})

test('only a passing regression run approves, and apply writes a suggestion outside skills/', async () => {
  const services = makeServices()
  await seedWithEvents(services, [editEvent(1), editEvent(2)])
  const { created } = await services.feedback.proposeCandidates()
  const id = created[0].id
  await assert.rejects(() => services.feedback.apply(id), error => error.code === 'not_approved')

  const approved = await services.feedback.gate(id, { regressionRunId: 'B02-p03-r1', passed: true })
  assert.equal(approved.status, 'approved')
  const applied = await services.feedback.apply(id)
  assert.ok(existsSync(applied.path))
  assert.ok(applied.path.startsWith(join(services.workspaceRoot, 'generated-tools', 'candidates')))
  const payload = JSON.parse(readFileSync(applied.path, 'utf8'))
  assert.equal(payload.candidateId, id)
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
