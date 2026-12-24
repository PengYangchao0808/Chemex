import test from 'node:test';
import assert from 'node:assert/strict';
import * as F from './fields.js';

test('yield ledger preserves single, range, bounds, zero, empty and null distinctions', () => {
  assert.equal(F.displayYield({ yield_raw: '82%', yield_value: 82, yield_lower: 82, yield_upper: 82, outcome: 'product' }), '82%');
  assert.equal(F.displayYield({ yield_raw: '82%', yield_value: null, yield_lower: 78, yield_upper: 82, outcome: 'product' }), '78–82%');
  assert.equal(F.displayYield({ yield_raw: '>99%', yield_value: null, yield_lower: 99, yield_upper: null, outcome: 'product' }), '>99%');
  assert.equal(F.displayYield({ yield_raw: 'trace', yield_value: null, outcome: 'trace' }), 'trace');
  assert.equal(F.displayYield({ yield_raw: 'not reported', yield_value: null, outcome: 'not_reported' }), 'not reported');
  assert.equal(F.displayYield({ yield_raw: '0%', yield_value: 0, yield_lower: 0, yield_upper: 0, outcome: 'zero_yield' }), '0%');
  assert.equal(F.displayYield({ yield_raw: '', yield_value: null, outcome: 'not_reported' }), '—');
  assert.equal(F.displayYield({ yield_raw: null, yield_value: null, outcome: 'not_reported' }), '—');
  assert.equal(F.displayYield({ yield_raw: '78–82%', yield_value: null, yield_lower: 78, yield_upper: 82, outcome: 'product', preview: null }), '78–82%');
});

test('standardizeYield mirrors the Python contract for raw/type/scope', () => {
  const std = F.standardizeYield('82%', 'isolated', 'single_step');
  assert.deepEqual({ value: std.yield_value, lower: std.yield_lower, upper: std.yield_upper, outcome: std.outcome, type: std.yield_type, scope: std.yield_scope },
    { value: 82, lower: 82, upper: 82, outcome: 'product', type: 'isolated', scope: 'single_step' });
  assert.equal(F.standardizeYield('trace', 'isolated', '').outcome, 'trace');
  assert.equal(F.standardizeYield('trace', 'isolated', '').yield_scope, null);
  assert.equal(F.standardizeYield('<5%', null, null).outcome, 'below_limit');
  assert.equal(F.standardizeYield('<5%', null, null).yield_upper, 5);
  assert.equal(F.standardizeYield('52% over 3 steps', 'isolated', null).yield_scope, 'sequence');
  assert.equal(F.standardizeYield('', null, null).yield_raw, '');
  assert.equal(F.standardizeYield(null, null, null).yield_raw, null);
  // P1-6/P2-1: 'quant.' follows the legacy convention (≈100%) on every parser, always flagged.
  const quant = F.standardizeYield('quant.', 'isolated', null);
  assert.deepEqual({ value: quant.yield_value, upper: quant.yield_upper, outcome: quant.outcome, warns: quant.warnings },
    { value: 100, upper: 100, outcome: 'product', warns: ['convention_quantitative_as_100'] });
});

test('raw yield evidence conflict is surfaced without deleting raw text', () => {
  assert.match(F.yieldRawConflict('82%', { yield_raw: '82%', yield_value: 78, yield_lower: 78, yield_upper: 82, outcome: 'product' }), /请核对/);
  assert.equal(F.yieldRawConflict('82%', { yield_raw: '82%', yield_value: 82, yield_lower: 82, yield_upper: 82, outcome: 'product' }), '');
  assert.match(F.yieldRawConflict('trace', { yield_raw: 'trace', yield_value: 0, yield_lower: 0, yield_upper: 0, outcome: 'product' }), /请核对/);
});

test('validation accepts negative temperature, comparator strings, and rejects invalid numeric text', () => {
  assert.deepEqual(F.validateValue('temperature_c', '-20', {}), { ok: true, value: -20 });
  assert.equal(F.validateValue('temperature_c', 'rt', {}).ok, false);
  assert.equal(F.validateValue('time_h', '-1', {}).ok, false);
  assert.deepEqual(F.validateValue('ee', '>99', {}), { ok: true, value: '>99' });
  assert.deepEqual(F.validateValue('dr', '13:1', {}), { ok: true, value: '13:1' });
  assert.equal(F.validateValue('yield_lower', '90', { yield_upper: 82 }).ok, false);
  assert.ok(Object.hasOwn(F.diffDraft({ ...F.draftFromPayload({}), temperature_c: 0 }, F.draftFromPayload({})), 'temperature_c'));
});

test('three-part reaction SMILES are never silently collapsed to a two-part reaction', () => {
  const three = F.parseReactionRoles('C=C>O>CC');
  assert.equal(three.kind, 'three-part');
  assert.equal(three.threePart, true);
  assert.deepEqual(three.reactants, ['C=C']);
  assert.deepEqual(three.agents, ['O']);
  assert.deepEqual(three.products, ['CC']);
  const two = F.parseReactionRoles('C=C.O>>CC');
  assert.equal(two.kind, 'reaction');
  assert.deepEqual(two.reactants, ['C=C', 'O']);
  assert.equal(F.reactionFromSide(F.splitDot('CC.O'), 'product', F.splitDot('C=C'), []), 'C=C>>CC.O');
  assert.equal(F.parseReactionRoles('CCO').kind, 'molecule');
});

test('solvent formatting is reading-only and only formats compact formulae', () => {
  assert.equal(F.formatSolvent('CH2Cl2'), 'CH₂Cl₂');
  assert.equal(F.formatSolvent('1,4-dioxane'), '1,4-dioxane');
  assert.equal(F.formatSolvent(null), '');
  assert.equal(F.formatTemperature(-20), '-20 °C');
  assert.equal(F.formatTime(1.5), '1.5 h');
  assert.equal(F.formatTemperature('室温'), '室温');
});

test('source summary keeps provenance separate and marks unknown flags for checking', () => {
  const payload = { flags: ['PRODUCT_NAME_TO_SMILES_OPSIN', 'RING_ASSIGNMENT_AUTO_DERIVED', 'NEW_UNKNOWN_FLAG'], notes: 'RDKit retro-[3+2] template' };
  const sources = F.summarizeSources(payload, [{ evidence_id: 1 }], { last_review: { source: 'loopback-editor', reviewer: 'human', decision: 'draft_edit' } });
  const labels = sources.map((s) => s.label);
  assert.ok(labels.includes('产物由名称解析'));
  assert.ok(labels.includes('模板反推 · Retro-[3+2]'));
  assert.ok(labels.includes('文献报告'));
  assert.ok(labels.includes('人工修改'));
  assert.ok(labels.includes('待核对'));
  assert.ok(!labels.includes('已验证'));
  const unknown = sources.find((s) => s.kind === 'unknown');
  assert.deepEqual(unknown.unknown, ['NEW_UNKNOWN_FLAG']);
});

test('missing condition hints follow actual draft values while raw flags stay untouched', () => {
  const flags = ['ENTRY_TEMP_TIME_NOT_RESOLVED'];
  assert.deepEqual(F.computeMissingHints({ temperature_c: null, time_h: null }, flags).map((h) => h.label), ['缺温度和时间']);
  assert.deepEqual(F.computeMissingHints({ temperature_c: -10, time_h: null }, flags).map((h) => h.label), ['缺时间']);
  assert.deepEqual(F.computeMissingHints({ temperature_c: null, time_h: 2 }, flags).map((h) => h.label), ['缺温度']);
  assert.deepEqual(F.computeMissingHints({ temperature_c: -10, time_h: 2 }, flags).map((h) => h.label), ['条件待核验']);
  assert.ok(flags.includes('ENTRY_TEMP_TIME_NOT_RESOLVED'));
});

test('v4 draft surfaces scale_mmol and trimmed reagent strings with fallbacks', () => {
  const d = F.draftFromPayload({ conditions: { scale_mmol: 0.1, reagents: ['Fe(OTf)2 (10 mol%)', '  ', 'nitrone 2 (1.2 equiv)'] } });
  assert.equal(d.scale_mmol, 0.1);
  assert.deepEqual(d.reagents, ['Fe(OTf)2 (10 mol%)', 'nitrone 2 (1.2 equiv)']);
  assert.equal(F.draftFromPayload({ conditions: { scale_mmol: 0.1 }, scale_mmol: null }).scale_mmol, 0.1);
  assert.equal(F.draftFromPayload({ conditions: { scale_mmol: 0.1 }, scale_mmol: 0.25 }).scale_mmol, 0.25);
});
