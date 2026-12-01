import test from 'node:test';
import assert from 'node:assert';
import { loadClient } from './harness.mjs';

let api;
test.before(async () => { api = (await loadClient()).api; });

test('runs of three or more identical keys collapse into one group, shorter runs stay rows', () => {
  const items = ['a', 'a', 'b', 'b', 'b', 'c', 'c', 'd', 'd', 'd'];
  const grouped = api.grouping.groupConsecutive(items, item => item, 3);
  assert.deepEqual(grouped.map(entry => entry.type), ['row', 'row', 'group', 'row', 'row', 'group']);
  assert.equal(grouped[2].count, 3); // 'b' run collapsed
  assert.deepEqual(grouped[2].items, ['b', 'b', 'b']);
  assert.equal(grouped[5].count, 3); // 'd' run collapsed
});

test('a custom minimum run length is honoured', () => {
  const grouped = api.grouping.groupConsecutive(['x', 'x', 'y'], item => item, 2);
  assert.equal(grouped[0].type, 'group');
  assert.equal(grouped[0].count, 2);
  assert.equal(grouped[1].type, 'row');
});

test('table rows keep every experiment exactly once and groups share one condition signature', () => {
  const pkg = api.mock.buildMockPackage();
  const review = api.state.createReviewState(pkg, { now: 1000 });
  const rows = api.state.tableRows(review);
  const seen = [];
  for (const row of rows) {
    if (row.type === 'group') {
      assert.ok(row.count >= 3);
      assert.equal(new Set(row.items.map(item => api.format.conditionSignature(item.conditions))).size, 1);
      for (const item of row.items) seen.push(item.experiment.experimentId);
    } else {
      seen.push(row.item.experiment.experimentId);
    }
  }
  assert.equal(seen.length, 6);
  assert.equal(new Set(seen).size, 6);

  const shared = api.state.sharedConditions(review);
  const solvent = shared.find(entry => entry.field === 'solvent');
  assert.equal(solvent.same, true);
  assert.equal(solvent.text, '1,2-Dichlorobenzene');
  const temperature = shared.find(entry => entry.field === 'temperature');
  assert.equal(temperature.same, false);
  assert.ok(temperature.distinct >= 3);
});

