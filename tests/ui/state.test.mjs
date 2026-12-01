import test from 'node:test';
import assert from 'node:assert';
import { loadClient } from './harness.mjs';

let api;
test.before(async () => { api = (await loadClient()).api; });

const NOW = 1_700_000_000_000;

function demoState() {
  const pkg = api.mock.buildMockPackage();
  return api.state.createReviewState(pkg, { now: NOW });
}

/** A server package clone where entry index `index` carries a new status. */
function packageWithStatus(index, status) {
  const pkg = api.mock.buildMockPackage();
  pkg.experiments[index] = Object.assign({}, pkg.experiments[index], { status });
  pkg.outcomes[index] = Object.assign({}, pkg.outcomes[index], { status });
  pkg.revision = 2;
  return pkg;
}

test('createReviewState sorts entries numerically and indexes outcomes and evidence', () => {
  const pkg = api.mock.buildMockPackage();
  const shuffled = Object.assign({}, pkg, { experiments: pkg.experiments.slice().reverse() });
  const review = api.state.createReviewState(shuffled, { now: NOW });
  assert.deepEqual(review.experiments.map(e => e.entryLabel), ['10', '11', '12', '13', '14', '15']);
  assert.equal(review.experiments[0].experimentId, 'exp_10');
  assert.equal(review.index.primaryOutcomeByExp.exp_10.outcomeId, 'out_10');
  assert.equal(review.index.evidenceById.ev_row13.anchor.row, 13);
  assert.deepEqual(review.pending, {});
  assert.equal(review.reviewRevision, 1);
});

test('a confirm is pending until the Host acks: no status, no confirmed count, no VRPH yet', () => {
  const review = demoState();
  const result = api.reducers.confirm(review, { now: NOW, elapsedMs: 1234, actorId: 'tester' });
  assert.equal(result.event.action, 'confirm');
  assert.equal(result.event.actor, 'human');
  assert.equal(result.event.target.kind, 'outcome');
  assert.equal(result.event.target.id, 'out_10');
  assert.equal(result.event.elapsedMs, 1234);
  assert.equal(result.event.reviewRevision, 1);
  assert.equal(result.state.statuses.exp_10, undefined);
  assert.equal(api.state.statusOf(result.state, result.state.experiments[0]), 'imported');
  const stats = api.vrph.computeStats(result.state, NOW + 60_000);
  assert.equal(stats.confirmed, 0);
  assert.equal(stats.vrph, 0);
  assert.equal(result.state.pending[result.event.eventId].action, 'confirm');
  assert.equal(result.state.pending[result.event.eventId].experimentId, 'exp_10');
  assert.equal(result.state.focus.index, 1);
});

test('the Host ack adopts the returned package and only then advances status and VRPH', () => {
  const review = demoState();
  const confirmed = api.reducers.confirm(review, { now: NOW, elapsedMs: 1000 });
  const acked = api.reducers.acceptAck(confirmed.state, {
    accepted: true,
    revision: 2,
    package: packageWithStatus(0, 'human_confirmed'),
  }, confirmed.event.eventId);
  assert.equal(api.state.statusOf(acked, acked.experiments[0]), 'human_confirmed');
  const stats = api.vrph.computeStats(acked, NOW + 60_000);
  assert.equal(stats.confirmed, 1);
  assert.equal(stats.vrph, 60);
  assert.deepEqual(acked.pending, {});
  assert.equal(acked.reviewRevision, 2);
  assert.equal(acked.events[0].reviewRevision, 2);
});

test('a rejected write is rolled back, focus restored, and the next keystroke keeps its target', () => {
  const review = demoState();
  const pending = api.reducers.confirm(review, { now: NOW, elapsedMs: 1200 });
  const failure = api.queue.classifyWriteFailure(Object.assign(new Error('missing_evidence'), { code: 'missing_evidence' }));
  assert.equal(failure.serverRejected, true);
  assert.equal(failure.retryable, true);
  assert.equal(failure.code, 'missing_evidence');
  assert.equal(failure.autoRetry, false);
  const rolledBack = api.reducers.rollbackPending(pending.state, pending.event.eventId);
  assert.deepEqual(rolledBack.pending, {});
  assert.equal(api.state.statusOf(rolledBack, rolledBack.experiments[0]), 'imported');
  assert.equal(rolledBack.focus.index, 0);
  const retried = api.reducers.confirm(rolledBack, { now: NOW, elapsedMs: 50 });
  assert.equal(retried.event.target.kind, 'outcome');
  assert.equal(retried.event.target.id, 'out_10');
  assert.equal(retried.state.focus.index, 1);
});

test('defer is pending and only becomes deferred after the Host ack', () => {
  const review = demoState();
  const result = api.reducers.defer(review, { now: NOW, elapsedMs: 60 });
  assert.equal(result.state.pending[result.event.eventId].action, 'defer');
  assert.equal(api.state.statusOf(result.state, result.state.experiments[0]), 'imported');
  const acked = api.reducers.acceptAck(result.state, {
    revision: 2,
    package: packageWithStatus(0, 'needs_review'),
  }, result.event.eventId);
  assert.equal(api.state.statusOf(acked, acked.experiments[0]), 'deferred');
  assert.equal(api.vrph.computeStats(acked, NOW).deferred, 1);
});

test('editField keeps the qualifier optimistically and rolls back its field edit on failure', () => {
  const review = demoState();
  const result = api.reducers.editField(review, { now: NOW, elapsedMs: 2000, field: 'yield', raw: '<10%' });
  const edited = result.state.fieldEdits.exp_10.yield;
  assert.equal(edited.raw, '<10%');
  assert.equal(edited.measure.operator, '<');
  assert.equal(edited.measure.value, 10);
  assert.equal(result.event.after.measure.operator, '<');
  assert.equal(result.event.before.raw, 'n.r.');
  assert.equal(result.state.pending[result.event.eventId].action, 'edit');
  const rolledBack = api.reducers.rollbackPending(result.state, result.event.eventId);
  assert.equal(rolledBack.fieldEdits.exp_10, undefined);
});

test('addExperiment is pending until acked and rolls back on failure', () => {
  const review = demoState();
  const result = api.reducers.addExperiment(review, { now: NOW, elapsedMs: 500, entryLabel: '16', note: 'missed in extraction' });
  assert.equal(result.state.experiments.length, 7);
  assert.equal(result.state.focus.index, 6);
  assert.equal(result.state.pending[result.event.eventId].optimisticExperiment.experimentId, 'exp_added_7');
  const rolledBack = api.reducers.rollbackPending(result.state, result.event.eventId);
  assert.equal(rolledBack.experiments.length, 6);
  assert.equal(rolledBack.focus.index, 0);
  assert.deepEqual(rolledBack.pending, {});
});

test('bumpTemplate is a pending template edit, not an optimistic status reset', () => {
  const review = demoState();
  const result = api.reducers.bumpTemplate(review, {
    now: NOW, elapsedMs: 900, templateId: 'tpl_nitrone_3plus2', reactionSmiles: 'C>C>>CC',
  });
  assert.equal(result.dependents, 6);
  assert.equal(result.event.target.kind, 'template');
  assert.equal(result.state.index.templatesById.tpl_nitrone_3plus2.revision, 2);
  assert.equal(result.state.index.templatesById.tpl_nitrone_3plus2.reactionSmiles, 'C>C>>CC');
  assert.match(result.event.note, /6 dependent entries re-enter review/);
  for (const experiment of result.state.experiments) {
    assert.equal(result.state.statuses[experiment.experimentId], undefined);
  }
  assert.equal(result.state.pending[result.event.eventId].action, 'edit');
  const rolledBack = api.reducers.rollbackPending(result.state, result.event.eventId);
  assert.equal(rolledBack.index.templatesById.tpl_nitrone_3plus2.revision, 1);
  assert.equal(rolledBack.index.templatesById.tpl_nitrone_3plus2.reactionSmiles, undefined);
});
