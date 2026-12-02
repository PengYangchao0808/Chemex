import test from 'node:test';
import assert from 'node:assert';
import { readFile } from 'node:fs/promises';
import { loadClient, CLIENT_PATH, PREVIEW_PATH, countNodes, textOf } from './harness.mjs';

let api;
let plugin;
test.before(async () => {
  const loaded = await loadClient();
  api = loaded.api;
  plugin = loaded.plugin;
});

const PUBLIC_DEMO = new URL('../../benchmark/fixtures/nitrone-3plus2/paper-p05.review-package.json', import.meta.url);

test('the embedded demo package is the public six-entry p05 fixture (seed-row anchors only)', async () => {
  const pkg = api.mock.buildMockPackage();
  assert.equal(pkg.paperId, 'p05');
  assert.equal(pkg.runId, 'B02-p05-r1');
  assert.equal(pkg.experiments.length, 6);
  assert.equal(pkg.outcomes.length, 6);
  assert.equal(pkg.evidence.length, 6);
  assert.equal(pkg.flags.length, 7);
  assert.equal(pkg.templates.length, 1);
  assert.equal(pkg.provenance.modelId, 'human-seed-import');

  // The mock is not a hand-maintained copy: it must equal the published demo package byte-for-data.
  const fixture = JSON.parse(await readFile(PUBLIC_DEMO, 'utf8'));
  assert.deepEqual(pkg, fixture);

  const expected = pkg.experiments.map(e => ({ entry: e.entryLabel, row: 13 + Number(e.entryLabel) - 10 }));
  for (const expectation of expected) {
    const evidence = pkg.evidence.find(record => record.anchor.entry === expectation.entry);
    assert.ok(evidence, 'missing evidence for entry ' + expectation.entry);
    assert.equal(evidence.kind, 'table');
    assert.equal(evidence.anchor.sheet, 'Sheet1');
    assert.equal(evidence.anchor.row, expectation.row);
    assert.ok(evidence.anchor.sourcePath.endsWith('.xlsx'));
    assert.ok(evidence.text.length > 0, 'seed-row text must be verbatim, not empty');
    assert.match(evidence.checksum, /^[a-f0-9]{64}$/);
  }

  // The demo never invents page evidence.
  for (const record of pkg.evidence) assert.equal(record.anchor.page, undefined);
  for (const experiment of pkg.experiments) assert.equal(experiment.status, 'imported');
  for (const outcome of pkg.outcomes) assert.equal(outcome.status, 'machine');
});

test('mock package loading yields a complete review state with no confirmed rows', () => {
  const pkg = api.mock.buildMockPackage();
  const review = api.state.createReviewState(pkg, { now: 1_000_000 });
  assert.equal(review.experiments.length, 6);
  assert.equal(api.vrph.computeStats(review, 1_000_000).confirmed, 0);
  assert.equal(api.state.statusOf(review, review.experiments[0]), 'imported');
  const yieldCells = api.state.tableRows(review)
    .flatMap(row => row.type === 'group' ? row.items : [row.item])
    .map(item => api.state.effectiveYield(review, item.experiment));
  assert.equal(yieldCells.length, 6);
  assert.equal(yieldCells[0].raw, 'n.r.');
  assert.equal(yieldCells[1].raw, '35%');
});

test('the client registers a keyed main panel and a matching sidebar panellist entry', () => {
  const injected = [];
  const registered = [];
  const fakeCtx = {
    slots: {
      inject(key, callback) {
        injected.push(key);
        return callback();
      },
      register(options, component) {
        registered.push({ options, component });
        return () => {};
      },
    },
  };
  plugin.apply(fakeCtx);
  assert.deepEqual(plugin.inject, ['slots', 'connection']);
  assert.deepEqual(injected, ['main', 'sidebar.panellist']);
  assert.deepEqual(registered[0].options, { name: 'main', key: 'chemdata-review' });
  assert.equal(typeof registered[0].component, 'function');
  assert.deepEqual(registered[1].options, {
    name: 'sidebar.panellist', id: 'chemdata-review', order: 100, label: 'ChemData Review',
  });
  assert.equal(typeof registered[1].component, 'function');
});

test('the V0.2.0 workbench is an explicit, reversible opt-in; V1 stays the default', async () => {
  const collect = (node, type, found = []) => {
    if (!node || typeof node !== 'object') return found;
    if (node.type === type) found.push(node);
    for (const child of (Array.isArray(node.children) ? node.children : [])) collect(child, type, found);
    return found;
  };
  const register = (loaded) => {
    const registered = [];
    loaded.plugin.apply({
      slots: { inject: (_key, callback) => callback(), register: (options, component) => (registered.push({ options, component }), () => {}) },
    });
    return registered;
  };

  // Default (no flag): exactly the V1 registration the test above asserts.
  const v1 = register(await loadClient());
  assert.deepEqual(v1[0].options, { name: 'main', key: 'chemdata-review' });

  // Opt-in: the main slot embeds the V0.2.0 workbench served by the local service.
  const v2 = await loadClient({ workbench: 'v2', workbenchUrl: 'http://127.0.0.1:8765/' });
  const switched = register(v2)[0];
  assert.deepEqual(switched.options, { name: 'main', key: 'chemdata-review-v2' });
  const tree = switched.component();
  assert.match(textOf(tree), /ChemEx v0\.2\.0 workbench/);
  const frames = collect(tree, 'iframe');
  assert.equal(frames.length, 1);
  assert.equal(frames[0].props.src, 'http://127.0.0.1:8765/');
  const back = collect(tree, 'button').find((node) => textOf(node) === 'Back to V1 workbench');
  assert.ok(back, 'the V0.2.0 panel offers an explicit way back');
  back.props.onClick();
  assert.equal(v2.reloads(), 1, 'leaving V0.2.0 reloads the host once');
});

test('preview.html loads the real client half with a local hook and no network references', async () => {
  const html = await readFile(PREVIEW_PATH, 'utf8');
  const hookIndex = html.indexOf('__CHEMDATA_H__');
  const scriptIndex = html.indexOf('../../client/client.js');
  assert.ok(hookIndex !== -1, 'preview must define the element-factory hook');
  assert.ok(scriptIndex !== -1, 'preview must load ../../client/client.js');
  assert.ok(hookIndex < scriptIndex, 'the hook and ModuleLoader stub must be defined before client.js loads');
  assert.match(html, /__CHEMDATA_TEST_HOOK__/);
  assert.match(html, /__CD_API__/);
  assert.doesNotMatch(html, /https?:\/\//i, 'preview must not reference any network URL');
  assert.match(html, /file:/i);
});

test('the real render tree for the demo package shows mock, seed-row and machine truth states', async () => {
  const pkg = api.mock.buildMockPackage();
  const review = api.state.createReviewState(pkg, { now: Date.now() });
  const model = api.render.createViewModel({
    phase: 'ready',
    papers: api.mock.papers(),
    pkg,
    state: review,
    now: Date.now(),
    mock: true,
    hostError: null,
    notice: '',
    access: { status: 'saved', pending: 0, error: null },
    editor: null,
    overlay: null,
    renderCache: {},
    pythonUnavailable: false,
  });
  const tree = api.render.renderApp(model, api.render.makeNoopActions());
  const text = textOf(tree);
  assert.ok(countNodes(tree) > 150, 'render tree should be substantial');
  assert.match(text, /ChemData · Review/);
  assert.match(text, /MOCK DATA — host unavailable/);
  assert.match(text, /Seed row anchor · Sheet1 · row 13/);
  assert.match(text, /Experiment data/);
  assert.match(text, /Shared scaffold/);
  assert.match(text, /reviewed once/);
  assert.match(text, /machine/);
  assert.match(text, /0\/6/);
  assert.match(text, /Source not attached/);
  assert.match(text, /seed-row provenance only/);
  const clientSource = await readFile(CLIENT_PATH, 'utf8');
  assert.doesNotMatch(clientSource, /<script/i, 'the client half must not inject script tags');
});

test('the preview element-factory override renders the same tree without React hooks', async () => {
  const { api: previewApi } = await loadClient({ hOverride: true });
  const pkg = previewApi.mock.buildMockPackage();
  const review = previewApi.state.createReviewState(pkg, { now: Date.now() });
  const model = previewApi.render.createViewModel({
    phase: 'ready', papers: previewApi.mock.papers(), pkg, state: review, now: Date.now(),
    mock: true, hostError: null, notice: '', access: { status: 'saved' },
    editor: null, overlay: null, renderCache: {}, pythonUnavailable: false,
  });
  const tree = previewApi.render.renderApp(model, previewApi.render.makeNoopActions());
  assert.ok(countNodes(tree) > 150);
  assert.match(textOf(tree), /MOCK DATA — host unavailable/);
  assert.equal(tree.type, 'div');
  assert.match(tree.props.className, /cdw-root/);
});

