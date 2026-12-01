import test from 'node:test';
import assert from 'node:assert';
import { loadClient } from './harness.mjs';

let api;
test.before(async () => { api = (await loadClient()).api; });

/** Text of every element whose className contains the given class. */
function textsForClass(node, className) {
  const found = [];
  function walk(current) {
    if (current === null || current === undefined || current === false) return;
    if (Array.isArray(current)) { current.forEach(walk); return; }
    if (typeof current !== 'object') return;
    if (typeof current.type === 'function') { walk(current.props && current.props.children); return; }
    const props = current.props || {};
    if (typeof props.className === 'string' && props.className.split(/\s+/).includes(className)) {
      found.push(visibleText(current));
    }
    const children = Array.isArray(current.children) ? current.children : [];
    children.forEach(walk);
  }
  walk(node);
  return found;
}
function visibleText(node) {
  if (node === null || node === undefined || node === false) return '';
  if (Array.isArray(node)) return node.map(visibleText).join('');
  if (typeof node !== 'object') return String(node);
  if (typeof node.type === 'function') return visibleText(node.props && node.props.children);
  const children = Array.isArray(node.children) ? node.children : [];
  return children.map(visibleText).join('');
}
function modelFor(pkg, reviewState, overrides = {}) {
  return api.render.createViewModel(Object.assign({
    phase: 'ready',
    papers: api.mock.papers(),
    pkg,
    state: reviewState,
    now: Date.now(),
    mock: false,
    hostError: null,
    notice: '',
    access: { status: 'saved', pending: 0, error: null },
    editor: null,
    overlay: null,
    renderCache: {},
    pageTextCache: {},
    pythonUnavailable: false,
  }, overrides));
}

test('a machine row can never render a human_confirmed badge; a pending confirm cannot either', () => {
  const pkg = api.mock.buildMockPackage();
  const review = api.state.createReviewState(pkg, { now: Date.now() });
  for (const experiment of review.experiments) {
    assert.notEqual(api.state.statusOf(review, experiment), 'human_confirmed');
  }
  const machineTree = api.render.renderApp(modelFor(pkg, review), api.render.makeNoopActions());
  for (const label of textsForClass(machineTree, 'cdw-status')) {
    assert.doesNotMatch(label, /confirmed/, 'machine row claimed confirmed');
  }
  const pending = api.reducers.confirm(review, { now: Date.now(), elapsedMs: 10 });
  const pendingTree = api.render.renderApp(modelFor(pkg, pending.state), api.render.makeNoopActions());
  for (const label of textsForClass(pendingTree, 'cdw-status')) {
    assert.doesNotMatch(label, /confirmed/, 'pending confirm claimed confirmed');
  }
  assert.ok(textsForClass(pendingTree, 'cdw-saving-chip').length > 0, 'pending row shows saving');

  const confirmedPkg = api.mock.buildMockPackage();
  confirmedPkg.experiments[0] = Object.assign({}, confirmedPkg.experiments[0], { status: 'human_confirmed' });
  confirmedPkg.outcomes[0] = Object.assign({}, confirmedPkg.outcomes[0], { status: 'human_confirmed' });
  confirmedPkg.revision = 2;
  const acked = api.reducers.acceptAck(pending.state, { revision: 2, package: confirmedPkg }, pending.event.eventId);
  const ackedTree = api.render.renderApp(modelFor(confirmedPkg, acked), api.render.makeNoopActions());
  assert.ok(textsForClass(ackedTree, 'cdw-status').some(label => /confirmed/.test(label)));
});

test('the mock banner and mock acks never pretend persistence', async () => {
  const pkg = api.mock.buildMockPackage();
  const review = api.state.createReviewState(pkg, { now: Date.now() });
  const tree = api.render.renderApp(modelFor(pkg, review, {
    mock: true,
    access: { status: 'saved', pending: 0, error: null },
  }), api.render.makeNoopActions());
  const text = visibleText(tree);
  assert.match(text, /MOCK DATA — host unavailable/);
  assert.match(text, /demo · not saved/);
  assert.match(text, /simulated — not persisted/);
  assert.doesNotMatch(text, /saved ·/);

  const host = api.mock.createMockHost(pkg);
  assert.equal(host.available, false);
  const ack = await host.applyEvent({ eventId: 'evt_mock', action: 'confirm' });
  assert.equal(ack.stored, false);
  assert.equal(ack.mode, 'mock');
});

test('page evidence distinguishes provider_not_configured and an empty page from missing page text', () => {
  const pkg = api.mock.buildMockPackage();
  pkg.evidence[0] = {
    evidenceId: 'ev_page',
    kind: 'text',
    anchor: { page: 3, sourcePath: 'papers/p05.pdf' },
    quote: 'heated at 150 °C',
  };
  pkg.experiments[0] = Object.assign({}, pkg.experiments[0], { evidenceRefs: ['ev_page'] });
  pkg.outcomes[0] = Object.assign({}, pkg.outcomes[0], { evidenceRefs: ['ev_page'] });
  const review = api.state.createReviewState(pkg, { now: Date.now() });
  const key = 'p05:3';

  const unavailable = api.render.renderApp(modelFor(pkg, review, {
    pageTextCache: { [key]: { state: 'error', code: 'provider_not_configured', error: 'no provider' } },
  }), api.render.makeNoopActions());
  assert.match(visibleText(unavailable), /Page text provider not configured/);

  const empty = api.render.renderApp(modelFor(pkg, review, {
    pageTextCache: { [key]: { state: 'empty', text: '' } },
  }), api.render.makeNoopActions());
  const emptyText = visibleText(empty);
  assert.match(emptyText, /Page 3 is empty/);
  assert.doesNotMatch(emptyText, /provider not configured/);

  const loading = api.render.renderApp(modelFor(pkg, review, {
    pageTextCache: { [key]: { state: 'loading' } },
  }), api.render.makeNoopActions());
  assert.match(visibleText(loading), /Loading page text/);
});
