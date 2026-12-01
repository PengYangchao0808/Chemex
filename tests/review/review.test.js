import test from 'node:test'
import assert from 'node:assert/strict'
import { createReview } from '../../src/review.js'
import { makeEvent, makeServices, makeSmallPackage } from '../helpers/fixtures.js'

async function seed(services, pkg = makeSmallPackage()) {
  await services.store.putRevision(pkg, { actor: 'agent' })
  return pkg
}

test('a human confirm creates a new revision and leaves the baseline intact', async () => {
  const services = makeServices()
  const baseline = await seed(services)
  const result = await services.review.applyEvent(makeEvent(), { source: 'human' })

  assert.equal(result.revision, 2)
  assert.equal(result.package.experiments[0].status, 'human_confirmed')
  assert.deepEqual(services.store.getBaseline('p99', 'B00-p99-r1'), baseline)
  assert.deepEqual(result.package.templates, baseline.templates)

  const flag = result.package.flags.find(item => item.code === 'HUMAN_REVIEW')
  assert.ok(flag, 'expected a HUMAN_REVIEW package flag')
  assert.match(flag.message, /chemist-1/)

  const index = services.store.getIndex('p99', 'B00-p99-r1')
  assert.equal(index.confirmations.length, 1)
  assert.equal(index.confirmations[0].actorId, 'chemist-1')
  assert.equal(index.confirmations[0].revision, 2)
})

test('an agent source cannot submit actor "human"', async () => {
  const services = makeServices()
  await seed(services)
  await assert.rejects(
    () => services.review.applyEvent(makeEvent(), { source: 'agent' }),
    error => error.code === 'forbidden' || error.code === 'human_actor_required',
  )
})

test('an agent confirm event is refused by the review service', async () => {
  const services = makeServices()
  await seed(services)
  await assert.rejects(
    () => services.review.applyEvent(makeEvent({ actor: 'agent' }), { source: 'agent' }),
    error => error.code === 'agent_cannot_confirm',
  )
})

test('the review service itself rejects every non-note agent-source action', async () => {
  const services = makeServices()
  await seed(services)
  for (const action of ['edit', 'add', 'delete', 'reject', 'defer', 'next', 'reopen']) {
    await assert.rejects(
      () =>
        services.review.applyEvent(
          makeEvent({
            actor: 'agent',
            action,
            after: action === 'edit' ? { entryLabel: '1' } : undefined,
          }),
          { source: 'agent' },
        ),
      error => error.code === 'human_only_action',
      `service must reject agent ${action}`,
    )
  }
  assert.equal(services.review.getPackage('p99').revision, 1)
})

test('an edit bumps the target revision and the package revision', async () => {
  const services = makeServices()
  await seed(services)
  const result = await services.review.applyEvent(
    makeEvent({
      action: 'edit',
      target: { kind: 'experiment', id: 'exp_1', field: 'conditions.temperature' },
      after: { raw: '65', value: 65, operator: '=', unit: '°C' },
      errorCategory: 'condition_inheritance',
    }),
    { source: 'human' },
  )
  assert.equal(result.revision, 2)
  assert.equal(result.package.experiments[0].conditions.temperature.value, 65)
  assert.equal(result.package.experiments[0].revision, 2)
  assert.equal(
    result.package.flags.filter(flag => flag.code === 'HUMAN_REVIEW').length,
    0,
    'an edit must not add a confirmation flag',
  )
})

test('a workbench-style conditions edit replaces the whole conditions object', async () => {
  const services = makeServices()
  await seed(services)
  const result = await services.review.applyEvent(
    makeEvent({
      action: 'edit',
      target: { kind: 'experiment', id: 'exp_1', field: 'conditions' },
      after: { temperature: { raw: '70', value: 70, operator: '=', unit: '°C' }, solvent: [{ name: 'THF' }] },
      errorCategory: 'condition_inheritance',
    }),
    { source: 'human' },
  )
  assert.equal(result.revision, 2)
  assert.equal(result.package.experiments[0].conditions.temperature.value, 70)
  assert.deepEqual(result.package.experiments[0].conditions.solvent, [{ name: 'THF' }])
  assert.equal(result.package.experiments[0].revision, 2)
})

test('a workbench-style yield edit replaces the outcome yield object', async () => {
  const services = makeServices()
  await seed(services)
  const result = await services.review.applyEvent(
    makeEvent({
      action: 'edit',
      target: { kind: 'outcome', id: 'out_1', field: 'yield' },
      after: {
        raw: '<10%',
        measure: { raw: '<10%', value: 10, operator: '<', unit: '%' },
        basis: 'not_reported',
        scope: 'not_reported',
      },
      errorCategory: 'yield_qualifier',
    }),
    { source: 'human' },
  )
  assert.equal(result.package.outcomes[0].yield.raw, '<10%')
  assert.equal(result.package.outcomes[0].yield.measure.operator, '<')
  assert.equal(result.package.outcomes[0].yield.measure.value, 10)
})

test('a template edit re-opens every dependent experiment', async () => {
  const services = makeServices()
  const pkg = makeSmallPackage()
  pkg.experiments.push({
    ...JSON.parse(JSON.stringify(pkg.experiments[0])),
    experimentId: 'exp_2',
    entryLabel: '2',
  })
  pkg.outcomes.push({ ...JSON.parse(JSON.stringify(pkg.outcomes[0])), outcomeId: 'out_2', experimentId: 'exp_2' })
  await seed(services, pkg)
  await services.review.applyEvent(makeEvent({ target: { kind: 'experiment', id: 'exp_1' } }), { source: 'human' })

  const result = await services.review.applyEvent(
    makeEvent({
      reviewRevision: 2,
      action: 'edit',
      target: { kind: 'template', id: 'tpl_a' },
      after: { revision: 2, reactionSmiles: 'CCO>>CC=O' },
      errorCategory: 'evidence_misalignment',
    }),
    { source: 'human' },
  )
  assert.equal(result.package.templates[0].reactionSmiles, 'CCO>>CC=O')
  assert.equal(result.package.templates[0].revision, 2, 'the client-supplied revision bump must not be bumped twice')
  assert.deepEqual(result.affected.experimentIds.sort(), ['exp_1', 'exp_2'])
  assert.ok(result.package.experiments.every(item => item.status === 'needs_review'))
})

test('confirming a yield (outcome target) also confirms the parent experiment', async () => {
  const services = makeServices()
  await seed(services)
  const result = await services.review.applyEvent(
    makeEvent({ target: { kind: 'outcome', id: 'out_1', field: 'yield' } }),
    { source: 'human' },
  )
  assert.equal(result.package.outcomes[0].status, 'human_confirmed')
  assert.equal(result.package.experiments[0].status, 'human_confirmed')
  assert.equal(result.stats.verified, 1)
})

test('deleting an experiment also removes its outcomes', async () => {
  const services = makeServices()
  await seed(services)
  const result = await services.review.applyEvent(
    makeEvent({ action: 'delete', target: { kind: 'experiment', id: 'exp_1' } }),
    { source: 'human' },
  )
  assert.equal(result.package.experiments.length, 0)
  assert.equal(result.package.outcomes.length, 0)
  assert.deepEqual(result.affected.outcomeIds, ['out_1'])
})

test('stats report verified/total and verified-experiments-per-hour', async () => {
  const services = makeServices()
  await seed(services)
  await services.review.applyEvent(makeEvent({ elapsedMs: 1_800_000 }), { source: 'human' })
  const stats = services.review.getStats('p99', 'B00-p99-r1')
  assert.equal(stats.total, 1)
  assert.equal(stats.verified, 1)
  assert.equal(stats.pending, 0)
  assert.equal(stats.humanReviewMs, 1_800_000)
  assert.equal(stats.verifiedPerHour, 2)
})

test('error categories are counted from review events', async () => {
  const services = makeServices()
  await seed(services)
  await services.review.applyEvent(
    makeEvent({
      action: 'reject',
      errorCategory: 'stereochemistry',
      target: { kind: 'outcome', id: 'out_1' },
    }),
    { source: 'human' },
  )
  const stats = services.review.getStats('p99', 'B00-p99-r1')
  assert.equal(stats.errorCategories.stereochemistry, 1)
})

test('"next" records elapsed time without creating a revision', async () => {
  const services = makeServices()
  await seed(services)
  const result = await services.review.applyEvent(
    makeEvent({ action: 'next', elapsedMs: 15_000, target: { kind: 'package', id: 'p99' } }),
    { source: 'human' },
  )
  assert.equal(result.createdRevision, null)
  assert.equal(result.revision, 1)
  assert.equal(result.stats.humanReviewMs, 15_000)
})

test('reopen sends confirmed entries back to needs_review', async () => {
  const services = makeServices()
  await seed(services)
  await services.review.applyEvent(makeEvent(), { source: 'human' })
  const result = await services.review.reopen('p99', 'new SI attached', { runId: 'B00-p99-r1' })
  assert.equal(result.revision, 3)
  assert.equal(result.package.experiments[0].status, 'needs_review')
  assert.equal(result.package.outcomes[0].status, 'needs_review')
})

test('reviewRevision conflicts are rejected instead of overwriting a newer revision', async () => {
  const services = makeServices()
  await seed(services)
  await services.review.applyEvent(makeEvent(), { source: 'human' })
  await assert.rejects(
    () => services.review.applyEvent(makeEvent({ reviewRevision: 1, target: { kind: 'outcome', id: 'out_1' } }), { source: 'human' }),
    error => error.code === 'revision_conflict',
  )
})

test('editing an immutable element id is rejected with immutable_field', async () => {
  const services = makeServices()
  await seed(services)
  await assert.rejects(
    () =>
      services.review.applyEvent(
        makeEvent({
          action: 'edit',
          target: { kind: 'experiment', id: 'exp_1', field: 'experimentId' },
          after: 'exp_renamed',
        }),
        { source: 'human' },
      ),
    error => error.code === 'immutable_field',
  )
  await assert.rejects(
    () =>
      services.review.applyEvent(
        makeEvent({
          action: 'edit',
          target: { kind: 'experiment', id: 'exp_1' },
          after: { experimentId: 'exp_renamed', entryLabel: '1' },
        }),
        { source: 'human' },
      ),
    error => error.code === 'immutable_field',
  )
  // Nothing was written: the latest revision is still the baseline.
  assert.equal(services.review.getPackage('p99').revision, 1)
  assert.deepEqual(services.store.listRevisions('p99', 'B00-p99-r1'), [1])
})

test('editing an immutable package identity field is rejected', async () => {
  const services = makeServices()
  await seed(services)
  await assert.rejects(
    () =>
      services.review.applyEvent(
        makeEvent({
          action: 'edit',
          target: { kind: 'package', id: 'p99' },
          after: { paperId: 'p01' },
        }),
        { source: 'human' },
      ),
    error => error.code === 'immutable_field',
  )
})

test('getPackage exposes the immutable baseline next to the latest revision', async () => {
  const services = makeServices()
  await seed(services)
  await services.review.applyEvent(makeEvent(), { source: 'human' })
  const view = services.review.getPackage('p99')
  assert.equal(view.revision, 2)
  assert.equal(view.baselineIntact, true)
  assert.equal(view.baseline.revision, 1)
  assert.deepEqual(view.revisions, [1, 2])
})
