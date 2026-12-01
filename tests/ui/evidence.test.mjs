import test from 'node:test';
import assert from 'node:assert';
import { loadClient, makePackage, makeExperiment, makeOutcome } from './harness.mjs';

let api;
test.before(async () => { api = (await loadClient()).api; });

function reviewStateWith(evidence, refs, overrides = {}) {
  const experiment = makeExperiment({ evidenceRefs: refs });
  const outcome = makeOutcome({ evidenceRefs: refs });
  const pkg = makePackage(Object.assign({
    experiments: [experiment],
    outcomes: [outcome],
    evidence,
  }, overrides));
  return { state: api.state.createReviewState(pkg, { now: 1000 }), experiment, outcome };
}

test('page anchor selects the page mode with page number and quote', () => {
  const { state, experiment, outcome } = reviewStateWith(
    [{ evidenceId: 'ev_p1', kind: 'text', anchor: { page: 3 }, quote: 'heating at 150 °C', text: 'A long page text.' }],
    ['ev_p1'],
  );
  const selection = api.evidence.selectEvidence(state, api.evidence.refsForField(experiment, outcome, 'yield'));
  assert.equal(selection.mode, 'page');
  assert.equal(selection.page, 3);
  assert.equal(selection.quote, 'heating at 150 °C');
});

test('sheet/row/entry anchor selects the seed-row mode, never page mode', () => {
  const { state, experiment, outcome } = reviewStateWith(
    [{ evidenceId: 'ev_row13', kind: 'table', anchor: { sourcePath: 'data/sample.xlsx', sheet: 'Sheet1', row: 13, entry: '10' }, text: 'B13=10 | J13=0.35' }],
    ['ev_row13'],
  );
  const selection = api.evidence.selectEvidence(state, api.evidence.refsForField(experiment, outcome, 'temperature'));
  assert.equal(selection.mode, 'seed-row');
  assert.equal(selection.sheet, 'Sheet1');
  assert.equal(selection.row, 13);
  assert.equal(selection.entry, '10');
  assert.equal(selection.text, 'B13=10 | J13=0.35');
  assert.match(api.evidence.seedRowSummary(selection), /Seed row anchor · Sheet1 · row 13 · entry 10/);
});

test('no evidence reference at all selects the explicit missing state', () => {
  const { state } = reviewStateWith([], []);
  const selection = api.evidence.selectEvidence(state, []);
  assert.equal(selection.mode, 'missing');
  assert.match(selection.reason, /no evidence reference/);
});

test('a dangling evidence reference stays missing and says why', () => {
  const { state } = reviewStateWith([], ['ev_does_not_exist']);
  const selection = api.evidence.selectEvidence(state, ['ev_does_not_exist']);
  assert.equal(selection.mode, 'missing');
  assert.match(selection.reason, /not present in the package/);
});

test('a provenance-only anchor (sourcePath) is a seed row, not page-level proof', () => {
  const { state } = reviewStateWith(
    [{ evidenceId: 'ev_src', kind: 'other', anchor: { sourcePath: 'data/only-path.xlsx' } }],
    ['ev_src'],
  );
  const selection = api.evidence.selectEvidence(state, ['ev_src']);
  assert.equal(selection.mode, 'seed-row');
  assert.equal(selection.sourcePath, 'data/only-path.xlsx');
  assert.equal(selection.page, undefined);
});

