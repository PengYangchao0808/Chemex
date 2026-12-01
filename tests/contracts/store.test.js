import test from 'node:test'
import assert from 'node:assert/strict'
import { createStore } from '../../src/store.js'
import { createMemoryDomain } from '../helpers/memory-domain.js'
import { makeEvent, makeSmallPackage } from '../helpers/fixtures.js'

function setup() {
  const domain = createMemoryDomain()
  const store = createStore({ domain })
  return { domain, store }
}

test('machine baseline is stored and retrievable byte-for-byte', async () => {
  const { store } = setup()
  const pkg = makeSmallPackage()
  const stored = await store.putRevision(pkg, { actor: 'agent' })
  assert.deepEqual(stored, pkg)
  assert.deepEqual(store.getPackage('p99', 'B00-p99-r1', 1), pkg)
  assert.equal(store.getBaseline('p99', 'B00-p99-r1').revision, 1)
})

test('the revision-1 machine baseline cannot be overwritten', async () => {
  const { store } = setup()
  await store.putRevision(makeSmallPackage(), { actor: 'agent' })
  await assert.rejects(() => store.putRevision(makeSmallPackage(), { actor: 'agent' }), error => error.code === 'immutable_baseline')
})

test('an agent revision cannot introduce human_confirmed', async () => {
  const { store } = setup()
  await store.putRevision(makeSmallPackage(), { actor: 'agent' })
  const next = makeSmallPackage({ revision: 2 })
  next.experiments[0].status = 'human_confirmed'
  await assert.rejects(() => store.putRevision(next, { actor: 'agent' }), error => error.code === 'agent_cannot_confirm')
})

test('a human revision may carry human_confirmed statuses', async () => {
  const { store } = setup()
  await store.putRevision(makeSmallPackage(), { actor: 'agent' })
  const next = makeSmallPackage({ revision: 2 })
  next.experiments[0].status = 'human_confirmed'
  next.outcomes[0].status = 'human_confirmed'
  const stored = await store.putRevision(next, { actor: 'human' })
  assert.equal(stored.experiments[0].status, 'human_confirmed')
})

test('stable ids must be unique within a package', async () => {
  const { store } = setup()
  const pkg = makeSmallPackage()
  pkg.outcomes.push({ ...pkg.outcomes[0] })
  await assert.rejects(() => store.putRevision(pkg, { actor: 'agent' }), error => error.code === 'id_duplicate')
})

test('evidence refs must resolve', async () => {
  const { store } = setup()
  const pkg = makeSmallPackage()
  pkg.experiments[0].evidenceRefs = ['ev_missing']
  await assert.rejects(() => store.putRevision(pkg, { actor: 'agent' }), error => error.code === 'reference_missing')
})

test('revision numbers may not skip the latest revision', async () => {
  const { store } = setup()
  await store.putRevision(makeSmallPackage(), { actor: 'agent' })
  const next = makeSmallPackage({ revision: 3 })
  await assert.rejects(() => store.putRevision(next, { actor: 'agent' }), error => error.code === 'revision_gap')
})

test('ids are never reused after a deletion', async () => {
  const { store } = setup()
  await store.putRevision(makeSmallPackage(), { actor: 'agent' })
  const second = makeSmallPackage({ revision: 2 })
  second.experiments = []
  second.outcomes = []
  second.evidence = []
  second.templates = []
  second.flags = []
  await store.putRevision(second, { actor: 'human' })
  const third = makeSmallPackage({ revision: 3 })
  await assert.rejects(() => store.putRevision(third, { actor: 'human' }), error => error.code === 'id_reused')
})

test('returned packages are detached copies (no in-place corruption)', async () => {
  const { store } = setup()
  await store.putRevision(makeSmallPackage(), { actor: 'agent' })
  const first = store.getPackage('p99', 'B00-p99-r1', 1)
  first.experiments[0].status = 'human_confirmed'
  assert.equal(store.getPackage('p99', 'B00-p99-r1', 1).experiments[0].status, 'machine')
})

test('duplicate event ids replay idempotently and never overwrite the audit ledger', async () => {
  const { store } = setup()
  await store.putRevision(makeSmallPackage(), { actor: 'agent' })
  const event = makeEvent({ eventId: 'evt_dup_1' })
  const first = await store.appendEvent(event)
  assert.equal(first.eventId, 'evt_dup_1')
  const replay = await store.appendEvent(event)
  assert.equal(replay.eventId, 'evt_dup_1')
  assert.equal(store.listEvents().length, 1)

  // A workbench restart can reuse a local sequence with different content:
  // keep the audit record under a derived contract-valid id.
  const changed = await store.appendEvent({ ...event, note: 'second session with the same local id' })
  assert.notEqual(changed.eventId, 'evt_dup_1')
  assert.match(changed.eventId, /^evt_[A-Za-z0-9_.:-]+$/)
  assert.equal(store.listEvents().length, 2)
})

test('an agent review event cannot use action confirm', async () => {
  const { store } = setup()
  await store.putRevision(makeSmallPackage(), { actor: 'agent' })
  const event = makeEvent({ actor: 'agent' })
  await assert.rejects(() => store.appendEvent(event), error => error.code === 'agent_cannot_confirm')
})

test('a page-less evidence anchor requires a SEED_ROW_ANCHOR package flag', async () => {
  const { store } = setup()
  const unflagged = makeSmallPackage()
  unflagged.flags = []
  await assert.rejects(
    () => store.putRevision(unflagged, { actor: 'agent' }),
    error => error.code === 'seed_row_anchor_unflagged' && error.details.requiredFlag === 'SEED_ROW_ANCHOR',
  )

  const flagged = makeSmallPackage()
  assert.ok(flagged.flags.some(flag => flag.code === 'SEED_ROW_ANCHOR'))
  await store.putRevision(flagged, { actor: 'agent' })
  assert.equal(store.getLatest('p99', 'B00-p99-r1').revision, 1)
})

test('a page-anchored evidence record does not need the seed-row flag', async () => {
  const { store } = setup()
  const pkg = makeSmallPackage()
  pkg.flags = []
  pkg.evidence[0].anchor = { page: 7, sourcePath: 'paper.pdf' }
  await store.putRevision(pkg, { actor: 'agent' })
  assert.equal(store.getLatest('p99', 'B00-p99-r1').revision, 1)
})

test('an evidence anchor with neither page nor structured locator is rejected', async () => {
  const { store } = setup()
  const pkg = makeSmallPackage()
  pkg.evidence[0].anchor = { bbox: [0, 0, 1, 1] }
  await assert.rejects(() => store.putRevision(pkg, { actor: 'agent' }), error => error.code === 'schema_invalid')
})

test('storage keys are path-safe for ids containing dots and colons', async () => {
  const { store } = setup()
  const pkg = makeSmallPackage({ paperId: 'p.05:demo', runId: 'B02:p.05' })
  pkg.experiments[0].paperId = 'p.05:demo'
  await store.putRevision(pkg, { actor: 'agent' })
  const found = store.getLatest('p.05:demo', 'B02:p.05')
  assert.equal(found.paperId, 'p.05:demo')
  const keys = [...store.domain.table('review_packages').keys()]
  assert.ok(keys.every(key => /^[a-zA-Z0-9_-]+$/.test(key)), keys.join(','))
})
