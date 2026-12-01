import test from 'node:test';
import assert from 'node:assert';
import { loadClient } from './harness.mjs';

let api;
test.before(async () => { api = (await loadClient()).api; });

test('qualified yield <10% keeps the operator and parsed value 10', () => {
  const result = api.format.measureText({ raw: '<10%', value: 10, operator: '<', unit: '%' });
  assert.equal(result.text, '<10%');
  assert.equal(result.parsed, 10);
  assert.equal(result.operator, '<');
  assert.equal(result.qualifier, true);
  assert.notEqual(result.text, '10%');
});

test('exact yield renders value and percent unit without a phantom qualifier', () => {
  const result = api.format.measureText({ raw: '35%', value: 35, operator: '=', unit: '%' });
  assert.equal(result.text, '35%');
  assert.equal(result.parsed, 35);
  assert.equal(result.qualifier, false);
});

test('not_reported keeps the verbatim raw cell and exposes no parsed number', () => {
  const result = api.format.measureText({ raw: 'n.r.', operator: 'not_reported' });
  assert.equal(result.text, 'n.r.');
  assert.equal(result.parsed, null);
  assert.equal(result.notReported, true);
});

test('measure with extra text keeps its raw value instead of inventing a number', () => {
  const result = api.format.measureText({ raw: '150 (microwave)', operator: '=' });
  assert.equal(result.text, '150 (microwave)');
  assert.equal(result.parsed, null);
  assert.equal(result.raw, '150 (microwave)');
});

test('parseYieldRaw keeps unparsed cells verbatim and parses a qualified cell', () => {
  const parsed = api.format.parseYieldRaw('<10%');
  assert.equal(parsed.measure.operator, '<');
  assert.equal(parsed.measure.value, 10);
  const unparsed = api.format.parseYieldRaw('54% (2 steps)');
  assert.equal(unparsed.raw, '54% (2 steps)');
  assert.equal(unparsed.measure.value, undefined);
  assert.ok(unparsed.note.includes('verbatim'));
});

