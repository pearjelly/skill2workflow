const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const root = path.resolve(__dirname, '..');
const source = fs.readFileSync(process.env.S2W_CONTROL_MODULE || path.join(root, 'web/control.js'), 'utf8');
const fixture = JSON.parse(fs.readFileSync(path.join(root, 'examples/control-plane-snapshot.json'), 'utf8'));
const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done; }); return { promise, resolve }; };
const dispatch = (scheduleId = 'schedule_a', dispatchId = 'dispatch_a') => ({
  schedule_id: scheduleId, dispatch_id: dispatchId, status: 'uncertain', completed_at: '2026-10-28T00:00:00Z',
  scheduled_for: '2026-10-27T23:59:00Z', run_id: '', trigger_id: '', error_type: '', coalesced_occurrences: 0,
});
const page = (scheduleId = 'schedule_a', rows = [dispatch(scheduleId)]) => ({
  schema_version: 'skill2workflow-recurring-schedule-dispatch-page-0.1.0', schedule_id: scheduleId, dispatches: rows,
  summary: { total: rows.length, status_counts: { claimed: 0, completed: 0, failed: 0, skipped: 0, uncertain: rows.length, other: 0 } },
  window: { max_items: 100, returned: rows.length, total: rows.length, has_more: false, next_cursor: '' },
});
const response = value => ({ ok: true, status: 200, json: async () => value });
const receipt = (body, value = dispatch()) => ({
  schema_version: 'skill2workflow-recurring-schedule-dispatch-review-0.1.0',
  dispatch_id: value.dispatch_id, schedule_id: value.schedule_id, scheduled_for: value.scheduled_for,
  status: 'uncertain', expected_completed_at: value.completed_at, outcome: JSON.parse(body).outcome,
  reviewed_at: '2026-10-28T00:01:00Z', changed: true,
});
function setup(fetcher = async () => ({ ok: false, status: 503 }), clock = { setTimeout, clearTimeout }) {
  const requests = [], confirmations = [];
  const context = vm.createContext({ console, AbortController, TextEncoder, setTimeout: clock.setTimeout, clearTimeout: clock.clearTimeout,
    document: { createElement() { return {}; } }, window: { addEventListener() {}, confirm(message) { confirmations.push(message); return true; } },
    fetch(url, options) { requests.push({ url, options }); return fetcher(url, options); },
  });
  const expose = `window.dispatchTest={state,els,loadSnapshot,rejectSnapshot,loadLiveScheduleDispatches,reviewLiveScheduleDispatch,
    updateLiveScheduleDispatchControls,updateLiveScheduleDispatchReviewControls,renderLiveScheduleDispatchReviewChoices,
    select(id){state.selected={kind:'schedule',value:{schedule_id:id}};
      if(typeof invalidateScheduleDispatchView==='function')invalidateScheduleDispatchView();}};
    render=()=>{};renderTables=()=>{};renderDetail=()=>{renderLiveScheduleDispatchReviewChoices(selectedLiveSchedule());};
    updateRunPageControls=()=>{};updateAuditPageControls=()=>{};updateLiveScheduleControls=()=>{};
    updateLiveReadinessControls=()=>{};updateLiveWorkflowControls=()=>{};updateWorkflowReleaseControls=()=>{};
    setRunPageStatus=()=>{};setAuditPageStatus=()=>{};setSchedulePageStatus=()=>{};setReadinessPageStatus=()=>{};setWorkflowPageStatus=()=>{};`;
  vm.runInContext(source.replace(/\}\)\(\);\s*$/, expose + '\n})();'), context);
  const api = context.window.dispatchTest;
  for (const key of ['status', 'scheduleDispatchStatus', 'scheduleDispatchReviewStatus', 'scheduleDispatchActions',
    'loadScheduleDispatches', 'loadOlderScheduleDispatches', 'reviewScheduleDispatch', 'scheduleDispatchReviewOutcome']) api.els[key] = {};
  api.els.scheduleDispatchReviewTarget = { value: '', replaceChildren() { this.value = ''; }, appendChild(option) { if (!this.value) this.value = option.value; } };
  api.state.liveModeConfigured = true;
  const load = label => api.loadSnapshot(JSON.parse(JSON.stringify(fixture)), label);
  const seed = (id = 'schedule_a', rows = [dispatch(id)]) => {
    api.state.liveScheduleDispatchScheduleId = id; api.state.liveScheduleDispatchRows = rows;
    api.state.liveScheduleDispatchPage = page(id, rows); api.els.scheduleDispatchReviewTarget.value = rows[0]?.dispatch_id || '';
    api.els.scheduleDispatchReviewOutcome.value = 'effect_confirmed'; api.updateLiveScheduleDispatchReviewControls();
  };
  load('Live Service Snapshot'); api.select('schedule_a'); seed();
  return { api, context, requests, confirmations, seed,
    offline: () => load('Offline snapshot'), live() { load('Live Service Snapshot'); api.select('schedule_a'); },
    select(id) { api.select(id); seed(id); },
  };
}
test('a pending review survives snapshot changes and blocks duplicate writes for every selection', async () => {
  const slow = deferred(), ui = setup(() => slow.promise), pending = ui.api.reviewLiveScheduleDispatch();
  ui.offline(); ui.live(); ui.select('schedule_b');
  assert.equal(ui.api.state.liveScheduleDispatchReviewLoading, true);
  await ui.api.reviewLiveScheduleDispatch(); assert.equal(ui.requests.length, 1);
  assert.equal(ui.api.els.reviewScheduleDispatch.disabled, true);
  slow.resolve({ ok: false, status: 503 }); await pending;
  assert.equal(ui.api.state.liveScheduleDispatchReviewLoading, false);
});
test('unknown review retries preserve the original conclusion and timestamp across views', async () => {
  const ui = setup(); await ui.api.reviewLiveScheduleDispatch(); const body = ui.requests[0].options.body;
  ui.offline(); ui.api.rejectSnapshot('invalid', {}); ui.live(); ui.seed();
  ui.api.els.scheduleDispatchReviewOutcome.value = 'effect_not_observed'; ui.api.updateLiveScheduleDispatchReviewControls();
  assert.equal(ui.api.els.scheduleDispatchReviewOutcome.value, 'effect_confirmed');
  assert.equal(ui.api.els.scheduleDispatchReviewOutcome.disabled, true);
  assert.equal(ui.api.els.reviewScheduleDispatch.textContent, 'Retry Review');
  await ui.api.reviewLiveScheduleDispatch(); assert.equal(ui.requests.length, 2); assert.equal(ui.requests[1].options.body, body);
});
test('dispatch evidence loading cannot release a pending review', async () => {
  const slow = deferred(), ui = setup(async url => url.includes('dispatch-pages') ? response(page()) : slow.promise);
  const pending = ui.api.reviewLiveScheduleDispatch(); await ui.api.loadLiveScheduleDispatches({ reset: true });
  assert.equal(ui.api.state.liveScheduleDispatchReviewLoading, true);
  await ui.api.reviewLiveScheduleDispatch(); assert.equal(ui.requests.length, 2);
  slow.resolve({ ok: false, status: 503 }); await pending;
});
test('only receipts bound to the exact conclusion, dispatch, schedule and occurrence are accepted', async () => {
  for (const mismatch of [{ outcome: 'no_conclusion' }, { dispatch_id: 'dispatch_other' }, { schedule_id: 'schedule_other' },
    { expected_completed_at: '2026-10-28T00:02:00Z' }, { scheduled_for: '2026-10-28T00:01:00Z' }, { private: 'private-response' }]) {
    const ui = setup(async (_url, options) => response({ ...receipt(options.body), ...mismatch }));
    await ui.api.reviewLiveScheduleDispatch();
    assert.equal(ui.requests.length, 1); assert.match(ui.api.els.scheduleDispatchReviewStatus.textContent, /unconfirmed/i);
    assert.equal(ui.api.state.liveScheduleDispatchReviewAttempts.size, 1);
    assert.doesNotMatch(ui.api.els.scheduleDispatchReviewStatus.textContent, /private-response/);
  }
});
test('late valid review receipts clear recovery state without repainting or refreshing another schedule', async () => {
  const slow = deferred(), ui = setup(() => slow.promise), pending = ui.api.reviewLiveScheduleDispatch();
  ui.select('schedule_b'); const status = ui.api.els.status.textContent;
  slow.resolve(response(receipt(ui.requests[0].options.body))); await pending;
  assert.equal(ui.requests.length, 1); assert.equal(ui.api.state.liveScheduleDispatchReviewAttempts.size, 0);
  assert.equal(ui.api.state.selected.value.schedule_id, 'schedule_b'); assert.equal(ui.api.els.status.textContent, status);
});
test('review fetch and body deadlines work without native abort and never auto-retry', async () => {
  for (const phase of ['fetch', 'body']) {
    const slow = deferred(), timers = []; let reading = false;
    const ui = setup(() => phase === 'fetch' ? slow.promise : { ok: true, json() { reading = true; return slow.promise; } },
      { setTimeout(fn, ms) { assert.equal(ms, 60000); timers.push(fn); return timers.length; }, clearTimeout() {} });
    ui.context.AbortController = undefined; const pending = ui.api.reviewLiveScheduleDispatch();
    for (let i = 0; i < 20 && phase === 'body' && !reading; i++) await new Promise(done => setTimeout(done, 0));
    timers[0](); await pending; assert.equal(ui.requests.length, 1);
    assert.equal(ui.api.state.liveScheduleDispatchReviewLoading, false);
    assert.equal(ui.api.state.liveScheduleDispatchReviewAttempts.size, 1);
    slow.resolve(phase === 'fetch' ? response(receipt(ui.requests[0].options.body)) : receipt(ui.requests[0].options.body));
    await new Promise(done => setTimeout(done, 0)); assert.equal(ui.requests.length, 1);
    assert.equal(ui.api.state.liveScheduleDispatchReviewAttempts.size, 1);
  }
});
test('only actual HTTP conflicts require a fresh first page and old reads cannot release that guard', async () => {
  const old = deferred(), post = deferred(); let reads = 0;
  const ui = setup(async url => url.includes('dispatch-pages') ? ++reads === 1 ? old.promise : response(page()) : post.promise);
  const write = ui.api.reviewLiveScheduleDispatch(), read = ui.api.loadLiveScheduleDispatches({ reset: true });
  post.resolve({ ok: false, status: 409 }); await write;
  old.resolve(response(page())); await read; ui.api.updateLiveScheduleDispatchReviewControls();
  assert.equal(ui.api.els.reviewScheduleDispatch.disabled, true);
  await ui.api.loadLiveScheduleDispatches({ reset: true }); assert.equal(ui.api.els.reviewScheduleDispatch.disabled, false);
  const spoof = setup(async () => { throw new Error('dispatch review target changed'); }); await spoof.api.reviewLiveScheduleDispatch();
  assert.equal(spoof.api.state.liveScheduleDispatchReviewConflict, false);
  assert.match(spoof.api.els.scheduleDispatchReviewStatus.textContent, /unconfirmed/i);
});
test('a late dispatch page cannot replace the newer schedule, rows or loading owner', async () => {
  const old = deferred(), newer = deferred(); let reads = 0;
  const ui = setup(() => ++reads === 1 ? old.promise : newer.promise);
  const first = ui.api.loadLiveScheduleDispatches({ reset: true }); ui.select('schedule_b');
  const second = ui.api.loadLiveScheduleDispatches({ reset: true }); old.resolve(response(page())); await first;
  assert.equal(ui.api.state.liveScheduleDispatchLoading, true);
  newer.resolve(response(page('schedule_b'))); await second;
  assert.equal(ui.api.state.liveScheduleDispatchLoading, false);
  assert.equal(ui.api.state.liveScheduleDispatchRows[0].schedule_id, 'schedule_b');
});
test('a failed first-page reload preserves the previously loaded evidence', async () => {
  const ui = setup(), rows = ui.api.state.liveScheduleDispatchRows;
  await ui.api.loadLiveScheduleDispatches({ reset: true }); assert.equal(ui.api.state.liveScheduleDispatchRows, rows);
});
test('confirmed reviews remain confirmed when follow-up evidence is unavailable and cannot be rewritten', async () => {
  const ui = setup(async (url, options) => url.includes('dispatch-pages') ? { ok: false, status: 503 } : response(receipt(options.body)));
  await ui.api.reviewLiveScheduleDispatch(); assert.equal(ui.requests.length, 2);
  assert.match(ui.api.els.status.textContent, /saved.*reload/i); assert.doesNotMatch(ui.api.els.status.textContent, /unconfirmed/i);
  assert.equal(ui.api.els.reviewScheduleDispatch.disabled, true);
  ui.api.els.scheduleDispatchReviewOutcome.value = 'effect_not_observed'; await ui.api.reviewLiveScheduleDispatch();
  assert.equal(ui.requests.length, 2);
});
test('the follow-up read has a bounded wait without relabelling a confirmed review', async () => {
  const slow = deferred(), timers = []; let refreshing = false;
  const ui = setup(async (url, options) => {
    if (url.includes('dispatch-pages')) { refreshing = true; return slow.promise; } return response(receipt(options.body));
  }, { setTimeout(fn) { timers.push(fn); return timers.length; }, clearTimeout() {} });
  const pending = ui.api.reviewLiveScheduleDispatch();
  for (let i = 0; i < 20 && !refreshing; i++) await new Promise(done => setTimeout(done, 0));
  timers[0](); await pending; assert.match(ui.api.els.status.textContent, /saved.*reload/i);
  timers.at(-1)(); slow.resolve(response(page())); await new Promise(done => setTimeout(done, 0));
});
test('unknown attempts whose completion token changed are fenced rather than rewritten', async () => {
  const ui = setup(); await ui.api.reviewLiveScheduleDispatch(); ui.offline(); ui.live();
  ui.seed('schedule_a', [{ ...dispatch(), completed_at: '2026-10-28T00:02:00Z' }]);
  await ui.api.reviewLiveScheduleDispatch(); assert.equal(ui.requests.length, 1);
  assert.equal(ui.api.els.reviewScheduleDispatch.disabled, true);
  assert.match(ui.api.els.scheduleDispatchReviewStatus.textContent, /changed.*reconcile/i);
});
test('declining review confirmation sends nothing and records no unresolved attempt', async () => {
  const ui = setup(); ui.context.window.confirm = () => false; await ui.api.reviewLiveScheduleDispatch();
  assert.equal(ui.requests.length, 0); assert.equal(ui.api.state.liveScheduleDispatchReviewAttempts.size, 0);
});
test('unconfirmed recovery records are bounded without evicting existing retry requests', async () => {
  const ui = setup();
  for (let i = 0; i < 129; i++) { ui.seed('schedule_a', [dispatch('schedule_a', 'dispatch_' + i)]); await ui.api.reviewLiveScheduleDispatch(); }
  assert.equal(ui.requests.length, 128); assert.equal(ui.api.state.liveScheduleDispatchReviewAttempts.size, 128);
  assert.match(ui.api.els.scheduleDispatchReviewStatus.textContent, /limit reached/i);
  const original = ui.requests[0].options.body;
  ui.seed('schedule_a', [dispatch('schedule_a', 'dispatch_0')]); await ui.api.reviewLiveScheduleDispatch();
  assert.equal(ui.requests.length, 129); assert.equal(ui.requests.at(-1).options.body, original);
});
test('an idempotent same-conclusion receipt resolves uncertainty without rewriting the dispatch', async () => {
  let posts = 0;
  const ui = setup(async (url, options) => url.includes('dispatch-pages') ? response(page()) : ++posts === 1
    ? { ok: false, status: 503 } : response({ ...receipt(options.body), changed: false }));
  await ui.api.reviewLiveScheduleDispatch(); await ui.api.reviewLiveScheduleDispatch();
  assert.equal(ui.api.state.liveScheduleDispatchReviewAttempts.size, 0); assert.equal(ui.api.state.liveScheduleDispatchReviewReceipt.changed, false);
  assert.equal(ui.requests[0].options.body, ui.requests[1].options.body);
  assert.equal(ui.api.state.liveScheduleDispatchRows[0].status, 'uncertain');
  assert.equal(ui.api.els.reviewScheduleDispatch.disabled, true);
});
test('evidence fetch and body timeouts preserve rows and ignore late data', async () => {
  for (const phase of ['fetch', 'body']) {
    const slow = deferred(), timers = []; let reading = false;
    const ui = setup(() => phase === 'fetch' ? slow.promise : { ok: true, json() { reading = true; return slow.promise; } },
      { setTimeout(fn, ms) { assert.equal(ms, 60000); timers.push(fn); return timers.length; }, clearTimeout() {} });
    const rows = ui.api.state.liveScheduleDispatchRows, pending = ui.api.loadLiveScheduleDispatches({ reset: true });
    for (let i = 0; i < 20 && phase === 'body' && !reading; i++) await new Promise(done => setTimeout(done, 0));
    timers[0](); await pending; assert.equal(ui.api.state.liveScheduleDispatchRows, rows);
    assert.equal(ui.api.state.liveScheduleDispatchLoading, false); assert.match(ui.api.els.scheduleDispatchStatus.textContent, /timed out/i);
    slow.resolve(phase === 'fetch' ? response(page('schedule_a', [])) : page('schedule_a', []));
    await new Promise(done => setTimeout(done, 0)); assert.equal(ui.api.state.liveScheduleDispatchRows, rows);
  }
});
test('unconfigured live mode disables evidence and review inputs instead of leaving inert actions enabled', async () => {
  const ui = setup(); ui.api.state.liveModeConfigured = false;
  ui.api.updateLiveScheduleDispatchControls(); ui.api.updateLiveScheduleDispatchReviewControls();
  assert.equal(ui.api.els.loadScheduleDispatches.disabled, true);
  assert.equal(ui.api.els.loadOlderScheduleDispatches.disabled, true);
  assert.equal(ui.api.els.scheduleDispatchReviewTarget.disabled, true);
  assert.equal(ui.api.els.scheduleDispatchReviewOutcome.disabled, true);
  await ui.api.loadLiveScheduleDispatches({ reset: true }); await ui.api.reviewLiveScheduleDispatch();
  assert.equal(ui.requests.length, 0);
});
