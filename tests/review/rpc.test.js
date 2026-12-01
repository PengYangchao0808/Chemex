import test from 'node:test'
import assert from 'node:assert/strict'
import { existsSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createRpcHandler } from '../../src/rpc.js'
import { REPO_ROOT, makeEvent, makeServices, makeSmallPackage } from '../helpers/fixtures.js'

const ownerPeer = { id: 'peer-owner', principal: { kind: 'owner' } }

async function setup() {
  const services = makeServices()
  await services.store.putRevision(makeSmallPackage(), { actor: 'agent' })
  const handler = createRpcHandler({ review: services.review, python: services.python, exporter: services.exporter })
  return { services, handler }
}

test('reviews/list returns papers with both documented key spellings', async () => {
  const { handler } = await setup()
  const result = await handler('reviews/list', {}, undefined, ownerPeer)
  assert.equal(result.ok, true)
  assert.equal(result.value.papers.length, 1)
  assert.equal(result.value.rows[0].paperId, 'p99')
  assert.equal(result.value.rows[0].total, 1)
  assert.equal(result.value.rows[0].latestRevision, 1)
})

test('review/apply on the owner channel confirms and creates a revision', async () => {
  const { handler } = await setup()
  const result = await handler('review/apply', { event: makeEvent() }, undefined, ownerPeer)
  assert.equal(result.ok, true)
  assert.equal(result.value.revision, 2)
  assert.equal(result.value.package.experiments[0].status, 'human_confirmed')
  assert.equal(result.value.stats.verified, 1)
})

test('review/apply accepts the bare ReviewEvent payload used by the workbench', async () => {
  const { handler } = await setup()
  const result = await handler('review/apply', makeEvent(), undefined, ownerPeer)
  assert.equal(result.ok, true)
  assert.equal(result.value.accepted, true)
  assert.equal(result.value.revision, 2)
})

test('review/apply is refused for a non-owner peer', async () => {
  const { handler } = await setup()
  const result = await handler('review/apply', { event: makeEvent() }, undefined, { principal: { kind: 'api' } })
  assert.equal(result.ok, false)
  assert.equal(result.error.code, 'unauthorized')
  assert.equal(typeof result.error.details, 'object')
})

test('every endpoint fails closed for a missing peer', async () => {
  const { handler } = await setup()
  for (const endpoint of ['reviews/list', 'review/get', 'review/apply', 'review/stats', 'review/reopen', 'render/template', 'chem/validate', 'document/text', 'export']) {
    const result = await handler(endpoint, { paperId: 'p99', format: 'review-package' })
    assert.equal(result.ok, false, `${endpoint} must reject a missing peer`)
    assert.equal(result.error.code, 'unauthorized', `${endpoint} code`)
    assert.equal(result.error.details.reason, 'missing peer')
  }
})

test('every endpoint rejects an unrecognized principal', async () => {
  const { handler } = await setup()
  const apiPeer = { principal: { kind: 'api' } }
  for (const endpoint of ['reviews/list', 'export']) {
    const result = await handler(endpoint, { paperId: 'p99', format: 'review-package' }, undefined, apiPeer)
    assert.equal(result.ok, false)
    assert.equal(result.error.code, 'unauthorized')
    assert.equal(result.error.details.reason, 'unrecognized principal')
  }
})

test('export rejects an absolute outDir outside the workspace exports root', async () => {
  const { handler, services } = await setup()
  const outside = join(tmpdir(), `chemdata-escape-${process.pid}`)
  const result = await handler('export', { paperId: 'p99', format: 'review-package', outDir: outside }, undefined, ownerPeer)
  assert.equal(result.ok, false)
  assert.equal(result.error.code, 'path_outside_workspace')
  assert.equal(existsSync(outside), false)
  assert.ok(result.error.details.exportsRoot.startsWith(services.workspaceRoot))
})

test('export rejects a relative outDir that escapes with ..', async () => {
  const { handler } = await setup()
  const result = await handler(
    'export',
    { paperId: 'p99', format: 'review-package', outDir: '../../../../outside-workspace' },
    undefined,
    ownerPeer,
  )
  assert.equal(result.ok, false)
  assert.equal(result.error.code, 'path_outside_workspace')
})

test('export accepts a relative outDir inside the workspace exports root', async () => {
  const { handler, services } = await setup()
  const result = await handler('export', { paperId: 'p99', format: 'review-package', outDir: 'my-run' }, undefined, ownerPeer)
  assert.equal(result.ok, true)
  assert.ok(result.value.outDir.startsWith(join(services.workspaceRoot, 'exports')))
  assert.ok(existsSync(result.value.manifestPath))
})

test('document/text answers source_not_attached for a paper with no PDF', async () => {
  const { handler } = await setup()
  const result = await handler('document/text', { paperId: 'p99', page: 3 }, undefined, ownerPeer)
  assert.equal(result.ok, false)
  assert.equal(result.error.code, 'source_not_attached')
  assert.equal(result.error.details.paperId, 'p99')
})

test('document/text reports a precise file_missing for an explicit absent path', async () => {
  const { handler } = await setup()
  const result = await handler('document/text', { path: join(tmpdir(), 'no-such-paper.pdf'), page: 1 }, undefined, ownerPeer)
  assert.equal(result.ok, false)
  assert.equal(result.error.code, 'file_missing')
})

test('document/text delegates a real path to the pypdf extractor and propagates its error', async () => {
  const { handler } = await setup()
  // A non-PDF file is a precise extraction failure, never fabricated page text.
  const result = await handler('document/text', { path: join(REPO_ROOT, 'package.json'), page: 1 }, undefined, ownerPeer)
  assert.equal(result.ok, false)
  assert.ok(
    ['missing_input', 'provider_not_configured', 'internal_error', 'python_unavailable'].includes(result.error.code),
    result.error.code,
  )
  assert.equal(result.value, undefined)
})

test('review/apply ack reports the id actually stored for a reused local event id', async () => {
  const { handler } = await setup()
  await handler('review/apply', makeEvent({ eventId: 'evt_reuse_1' }), undefined, ownerPeer)
  const second = await handler(
    'review/apply',
    makeEvent({ eventId: 'evt_reuse_1', note: 'second session', reviewRevision: 2, action: 'note' }),
    undefined,
    ownerPeer,
  )
  assert.equal(second.ok, true)
  assert.equal(second.value.eventId, second.value.event.eventId)
  assert.notEqual(second.value.eventId, 'evt_reuse_1')
})

test('review/get returns the baseline alongside the latest revision', async () => {
  const { handler } = await setup()
  await handler('review/apply', { event: makeEvent() }, undefined, ownerPeer)
  const result = await handler('review/get', { paperId: 'p99' }, undefined, ownerPeer)
  assert.equal(result.ok, true)
  assert.equal(result.value.revision, 2)
  assert.equal(result.value.baseline.revision, 1)
  assert.equal(result.value.baselineIntact, true)
  assert.equal(result.value.events.length, 1)
})

test('review/stats surfaces VRPH and error categories', async () => {
  const { handler } = await setup()
  await handler('review/apply', { event: makeEvent({ elapsedMs: 3_600_000 }) }, undefined, ownerPeer)
  const result = await handler('review/stats', { paperId: 'p99' }, undefined, ownerPeer)
  assert.equal(result.ok, true)
  assert.equal(result.value.verified, 1)
  assert.equal(result.value.total, 1)
  assert.equal(result.value.verifiedPerHour, 1)
  assert.deepEqual(result.value.stats.errorCategories, {})
})

test('an unknown endpoint answers a structured not_found failure', async () => {
  const { handler } = await setup()
  const result = await handler('nope/nothing', {}, undefined, ownerPeer)
  assert.equal(result.ok, false)
  assert.equal(result.error.code, 'not_found')
  assert.equal(result.error.details.endpoint, 'nope/nothing')
})

test('render/template reports python_unavailable instead of an SVG when Python is missing', async () => {
  const { handler } = await setup()
  const result = await handler('render/template', { reactionSmiles: 'CCO>>CC=O' }, undefined, ownerPeer)
  assert.equal(result.ok, false)
  assert.equal(result.error.code, 'python_unavailable')
})
