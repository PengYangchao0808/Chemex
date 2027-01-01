// Exercise the actual workbench event handlers, with deterministic network and PDF timing.
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { readFileSync } from 'node:fs';
import { setImmediate as tick } from 'node:timers/promises';

const source = ['app', 'field_events', 'navigation', 'group_views'].map(name =>
  readFileSync(new URL('./' + name + '.js', import.meta.url), 'utf8')
).join('\n');
const bundle = new vm.Script(source.slice(source.indexOf('const byId =')));
const noop = () => {};
const row = (id, revision = 0) => ({reaction_id:id, revision, paper_id:'paper', review_status:'draft'});
const conflict = () => Object.assign(new Error('revision conflict: expected 1, actual 0'), {status:409});

function fixture(rev = 1, search = '?v23=1') {
  const calls = [], messages = [], elements = {};
  const el = id => elements[id] ??= {classList:{toggle:noop}, setAttribute:noop, focus:noop};
  const ui = vm.createContext({
    document:{getElementById:el}, location:{search}, URLSearchParams, setTimeout, clearTimeout,
    api(path, options = {}) {
      return new Promise((resolve, reject) => calls.push({path, ...options, resolve, reject}));
    },
  });
  bundle.runInContext(ui);
  const prefetch = ui.scheduleNeighborPrefetch;
  for (const name of ['renderCurrent','renderHeader','renderLoadingState','renderV23GroupCard',
    'renderV23CompoundRefs','renderQueueList','renderFilters','renderPaperOptions','renderFieldMarks',
    'closeTracePopover','closeRolePopover','pulseChangedMetrics','syncUrl','fetchV23Groups',
    'updateEmbedBar','progressFor','scheduleNeighborPrefetch']) ui[name] = noop;
  Object.assign(ui, {
    formFromPayload: () => ({}), typedBaseline: () => ({}), structureSmiles: () => '',
    showToast: text => messages.push(text), evaluateForm: () => ({errors:{},changes:{}}),
  });
  const s = vm.runInContext('state', ui);
  s.list = [row('A',rev), row('B'), row('C')];
  s.filtered = s.list;
  s.statusFilter = 'all';
  ui.hydrateDetail(s.list[0]);
  return {ui, s, calls, el, messages, prefetch,
    replyQueue: (i = 1) => calls[i].resolve({mode:'v23', reactions:s.list, papers:[{paper_id:'paper'}]})};
}

for (const rev of [1,0]) test('switch never submits old data, including matching revisions: '+rev, async () => {
  const {ui,s,calls,el} = fixture(rev);
  const moving = ui.selectReaction('B');
  assert.equal(s.currentId,'A');
  assert.equal(el('reviewBody').inert,true);
  assert.equal(el('btnConfirm').disabled,true);
  ui.triggerConfirmAction();
  assert.equal(await ui.submitReview('needs_fix'),false);
  await ui.batchConfirmGroup(null,['A']);
  await ui.undoLastV23Verdict('A');
  assert.equal(calls.length,1);
  calls[0].resolve(row('B'));
  assert.equal(await moving,true);
  assert.equal(s.detail.reaction_id,'B');
  assert.equal(s.revision,0);
  assert.equal(el('btnConfirm').disabled,false);
});

test('older response cannot win or unlock a later request', async () => {
  const {ui,s,calls} = fixture();
  const first = ui.selectReaction('B'), second = ui.selectReaction('C');
  calls[0].resolve(row('B'));
  assert.equal(await first,false);
  assert.equal(ui.reviewReady(),false);
  calls[1].resolve(row('C'));
  assert.equal(await second,true);
  assert.equal(s.currentId,'C');
});

test('wrong detail ID or failed load leaves no writable stale form', async () => {
  for (const fail of [true,false]) {
    const {ui,calls} = fixture();
    const moving = ui.selectReaction('B');
    if (fail) calls[0].reject(new Error('offline'));
    else calls[0].resolve(row('C'));
    assert.equal(await moving,false);
    assert.equal(await ui.submitReview('confirm'),false);
    assert.equal(calls.length,1);
  }
});

test('stale ID or revision cannot be submitted even if both controls are unlocked', async () => {
  const {ui,s,calls} = fixture();
  s.currentId='B';
  assert.equal(await ui.submitReview('confirm'),false);
  s.currentId='A'; s.revision=0;
  assert.equal(await ui.submitReview('confirm'),false);
  assert.equal(calls.length,0);
});

test('cache hits keep controls locked through PDF navigation', async () => {
  const {ui,calls} = fixture();
  let done;
  ui.pdf = {setReaction: () => new Promise(resolve => {done=resolve;})};
  vm.runInContext('pane=pdf',ui);
  ui.cacheDetail('B',row('B'));
  const moving = ui.selectReaction('B');
  ui.triggerConfirmAction();
  assert.equal(calls.length,0);
  done();
  assert.equal(await moving,true);
  assert.equal(ui.reviewReady(),true);
});

test('confirmation holds lock through refresh and automatic advance', async () => {
  const {ui,s,calls,replyQueue} = fixture();
  const saving = ui.submitReview('confirm');
  assert.equal(calls[0].body.reaction_id,'A');
  assert.equal(calls[0].body.expected_revision,1);
  calls[0].resolve({revision:2});
  await tick();
  ui.triggerConfirmAction();
  assert.equal(await ui.selectReaction('C',{force:true}),false);
  replyQueue();
  await tick();
  ui.triggerConfirmAction();
  assert.equal(calls[2].path,'/api/reaction?rxn=B');
  assert.equal(calls.filter(r=>r.method==='POST').length,1);
  calls[2].resolve(row('B'));
  assert.equal(await saving,true);
  assert.equal(s.currentId,'B');
  assert.equal(ui.reviewReady(),true);
});

for (const action of ['batch','undo']) test(action+' also serializes refresh', async () => {
  const {ui,calls,replyQueue} = fixture();
  const run = () => action==='batch' ? ui.batchConfirmGroup(null,['A']) : ui.undoLastV23Verdict('A');
  const op = run();
  calls[0].resolve({});
  await tick();
  await run();
  replyQueue();
  await tick();
  assert.equal(calls[2].path,'/api/reaction?rxn=A');
  calls[2].resolve(row('A',2));
  await op;
  assert.equal(calls.filter(r=>r.method==='POST').length,1);
  assert.equal(ui.reviewReady(),true);
});

test('409 only reports a successful reload after receiving fresh detail, never retries the write', async () => {
  const {ui,s,calls,messages,replyQueue} = fixture();
  const saving = ui.submitReview('confirm');
  calls[0].reject(conflict());
  await tick();
  replyQueue();
  await tick();
  assert.equal(messages.length,0);
  assert.equal(ui.reviewReady(),false);
  calls[2].resolve(row('A',0));
  assert.equal(await saving,false);
  assert.match(messages.at(-1),/已载入最新版本/);
  assert.equal(s.revision,0);
  assert.equal(calls.length,3);
});

test('failed refresh after conflict or successful save does not invite resubmission', async () => {
  for (const saved of [true,false]) {
    const {ui,calls,messages} = fixture();
    const saving = ui.submitReview('confirm');
    if (saved) calls[0].resolve({revision:2});
    else calls[0].reject(conflict());
    await tick();
    calls[1].reject(new Error('offline'));
    await saving;
    assert.match(messages.at(-1),saved ? /已保存，但刷新失败/ : /重新载入失败/);
    assert.equal(ui.reviewReady(),false);
    assert.equal(calls.length,2);
  }
});

test('a late prefetch cannot restore an invalidated detail', async () => {
  const {ui,s,calls,prefetch} = fixture();
  ui.requestIdleCallback = run => run();
  prefetch();
  assert.equal(calls[0].path,'/api/reaction?rxn=B');
  ui.invalidateDetailCache('B');
  calls[0].resolve(row('B'));
  await tick();
  assert.equal(s.detailCache.has('B'),false);
  ui.cacheDetail('B',row('B',1));
  assert.equal(ui.getCachedDetail('B'),null);
});

test('pending filter advances once and locks the empty queue after the last confirmation', async () => {
  const {ui,s,calls,replyQueue} = fixture();
  s.statusFilter='pending';
  s.list.pop();
  const saving = ui.submitReview('confirm');
  calls[0].resolve({revision:2});
  await tick();
  s.list[0] = {...row('A',2),review_status:'human_confirmed'};
  replyQueue();
  await tick();
  calls[2].resolve(row('B'));
  assert.equal(await saving,true);
  assert.equal(s.currentId,'B');
  const last = ui.submitReview('confirm');
  calls[3].resolve({revision:1});
  await tick();
  s.list[1] = {...row('B',1),review_status:'human_confirmed'};
  replyQueue(4);
  assert.equal(await last,true);
  assert.equal(s.currentId,null);
  assert.equal(ui.reviewReady(),false);
  assert.equal(s.writing,false);
});

test('an unrelated 409 keeps the local draft without reloading', async () => {
  const {ui,s,calls} = fixture();
  s.form.notes='local draft';
  const saving = ui.submitReview('confirm');
  calls[0].reject(Object.assign(new Error('isomers incomplete'),{status:409}));
  assert.equal(await saving,false);
  assert.equal(s.form.notes,'local draft');
  assert.equal(calls.length,1);
  assert.equal(ui.reviewReady(),true);
});

test('P6-C frozen review stays read only', async () => {
  const {ui,s,calls} = fixture(0,'?review=1');
  s.review = {m4_frozen:true};
  assert.equal(await ui.submitReview('confirm'),false);
  assert.equal(calls.length,0);
});
