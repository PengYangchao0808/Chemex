import test from 'node:test';
import assert from 'node:assert';
import { loadClient } from './harness.mjs';

let api;
test.before(async () => { api = (await loadClient()).api; });

test('VRPH is confirmed rows per hour: 3 confirmations in 6 minutes = 30/h', () => {
  assert.equal(api.vrph.compute(3, 6 * 60 * 1000), 30);
  assert.equal(api.vrph.compute(1, 60 * 60 * 1000), 1);
});

test('elapsed time is floored at one minute so a fast first confirmation is finite', () => {
  assert.equal(api.vrph.compute(1, 0), 60);
  assert.equal(api.vrph.compute(1, 5 * 1000), 60);
  assert.equal(api.vrph.compute(0, 123456), 0);
});

test('computeStats counts only Host-acked statuses plus per-category errors', () => {
  const pkg = api.mock.buildMockPackage();
  const review = api.state.createReviewState(pkg, { now: 1_000_000 });
  const withStatuses = Object.assign({}, review, {
    statuses: {
      exp_10: 'human_confirmed',
      exp_11: 'human_confirmed',
      exp_12: 'human_rejected',
      exp_13: 'deferred',
    },
    events: [
      { eventId: 'evt_a', action: 'reject', actor: 'human', errorCategory: 'format', target: { kind: 'experiment', id: 'exp_12' } },
    ],
  });
  const stats = api.vrph.computeStats(withStatuses, 1_000_000 + 6 * 60 * 1000);
  assert.equal(stats.total, 6);
  assert.equal(stats.confirmed, 2);
  assert.equal(stats.rejected, 1);
  assert.equal(stats.deferred, 1);
  assert.equal(stats.pending, 2);
  assert.equal(stats.perCategory.format, 1);
  assert.equal(stats.vrph, 20); // 2 confirmations / 6 minutes
  assert.equal(stats.elapsedMs, 6 * 60 * 1000);

  // The pending discipline: an unacked confirm contributes nothing.
  const pending = api.reducers.confirm(review, { now: 1_000_000, elapsedMs: 100 });
  const pendingStats = api.vrph.computeStats(pending.state, 1_000_000 + 6 * 60 * 1000);
  assert.equal(pendingStats.confirmed, 0);
  assert.equal(pendingStats.vrph, 0);
});
