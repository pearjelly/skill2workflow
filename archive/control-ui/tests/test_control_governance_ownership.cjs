const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const root = path.resolve(__dirname, '..');
const source = fs.readFileSync(process.env.S2W_CONTROL_MODULE || path.join(root, 'web/control.js'), 'utf8');
const fixture = JSON.parse(fs.readFileSync(path.join(root, 'examples/control-plane-snapshot.json'), 'utf8'));
const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done; }); return { promise, resolve }; };
const row = (id = 'workflow_a', version = '1.0') => ({ workflow_id: id, version, status: 'published', checksum: 'a'.repeat(64), aliases: [] });
const inventory = (versions = [row(), row('workflow_b')]) => ({
  schema_version: 'skill2workflow-workflow-inventory-0.1.0', versions,
  summary: { total: versions.length, status_counts: {
    published: versions.filter(item => item.status === 'published').length,
    deprecated: versions.filter(item => item.status === 'deprecated').length, other: 0,
  } }, window: { max_items: 100, returned: versions.length, total: versions.length, truncated: false },
});
const response = value => ({ ok: true, status: 200, json: async () => value });
const receipt = (method, body) => {
  const value = JSON.parse(body), promotion = method === 'promoteLiveWorkflow';
  return { schema_version: promotion ? 'skill2workflow-workflow-promotion-0.1.0' : 'skill2workflow-workflow-deprecation-0.1.0',
    workflow_id: value.workflow_id, version: value.version, status: promotion ? 'promoted' : 'deprecated',
    checksum: 'a'.repeat(64), ...(promotion ? { alias: 'production' } : {}) };
};
const methods = ['promoteLiveWorkflow', 'deprecateLiveWorkflow'];
function setup(fetcher = async () => ({ ok: false, status: 503 }), clock = { setTimeout, clearTimeout }) {
  const requests = [];
  const context = vm.createContext({ console, TextEncoder, AbortController, document: {},
    setTimeout: clock.setTimeout, clearTimeout: clock.clearTimeout,
    window: { addEventListener() {}, confirm() { return true; } },
    fetch(url, options) { requests.push({ url, options }); return fetcher(url, options); },
  });
  const expose = `window.governanceTest={state,els,loadSnapshot,rejectSnapshot,loadLiveWorkflows,promoteLiveWorkflow,deprecateLiveWorkflow,
    updateWorkflowPromotionControls,updateWorkflowDeprecationControls,
    select(value){state.selected={kind:'live workflow',value};
      if(typeof invalidateWorkflowGovernanceView==='function')invalidateWorkflowGovernanceView();}};
    render=()=>{};renderDetail=()=>{};renderTables=()=>{};updateRunPageControls=()=>{};updateAuditPageControls=()=>{};
    updateLiveScheduleControls=()=>{};updateLiveReadinessControls=()=>{};updateWorkflowReleaseControls=()=>{};
    setRunPageStatus=()=>{};setAuditPageStatus=()=>{};setSchedulePageStatus=()=>{};setReadinessPageStatus=()=>{};`;
  vm.runInContext(source.replace(/\}\)\(\);\s*$/, expose + '\n})();'), context);
  const api = context.window.governanceTest;
  for (const key of ['status', 'workflowPageStatus', 'workflowPromotionStatus', 'workflowDeprecationStatus',
    'loadLiveWorkflows', 'promoteWorkflow', 'deprecateWorkflow']) api.els[key] = {};
  api.state.liveModeConfigured = true;
  const load = label => api.loadSnapshot(JSON.parse(JSON.stringify(fixture)), label);
  const seed = () => { api.state.liveWorkflowInventory = inventory(); };
  load('Live Service Snapshot'); seed(); api.select(row());
  return { api, context, requests, seed, select: id => api.select(row(id)),
    offline: () => load('Offline snapshot'), live() { load('Live Service Snapshot'); seed(); api.select(row()); },
    controls() { api.updateWorkflowPromotionControls(); api.updateWorkflowDeprecationControls(); },
  };
}
test('view changes cannot release a pending version change or allow the other mutation', async () => {
  for (const method of methods) {
    const slow = deferred(), ui = setup(() => slow.promise); const pending = ui.api[method]();
    ui.offline(); ui.live(); ui.select('workflow_b'); ui.controls();
    assert.equal(ui.api.els.promoteWorkflow.disabled, true); assert.equal(ui.api.els.deprecateWorkflow.disabled, true);
    await ui.api.promoteLiveWorkflow(); await ui.api.deprecateLiveWorkflow(); assert.equal(ui.requests.length, 1);
    slow.resolve({ ok: false, status: 503 }); await pending;
    assert.equal(ui.api.state.liveWorkflowPromotionLoading, false); assert.equal(ui.api.state.liveWorkflowDeprecationLoading, false);
  }
});
test('late accepted mutations cannot reload or select their old workflow after navigation', async () => {
  for (const method of methods) {
    const slow = deferred(), ui = setup(() => slow.promise); const pending = ui.api[method]();
    ui.offline(); ui.live(); ui.select('workflow_b'); const status = ui.api.els.status.textContent;
    slow.resolve(response(receipt(method, ui.requests[0].options.body))); await pending;
    assert.equal(ui.requests.length, 1); assert.equal(ui.api.state.selected.value.workflow_id, 'workflow_b');
    assert.equal(ui.api.els.status.textContent, status); assert.equal(ui.api.state.liveWorkflowGovernanceNeedsReview, true);
  }
});
test('network errors, invalid receipts and HTTP failures require fresh inventory across all views', async () => {
  for (const method of methods) for (const kind of ['network', 'invalid', '503', '409']) {
    const ui = setup(async url => {
      if (url === '/api/v1/workflows') return response(inventory());
      if (kind === 'network') throw new Error('private-network');
      return kind === 'invalid' ? response({ private: 'private-receipt' }) : { ok: false, status: Number(kind) };
    });
    await ui.api[method](); assert.equal(ui.api.state.liveWorkflowGovernanceNeedsReview, true, method + kind);
    assert.equal(ui.api.state[method === 'promoteLiveWorkflow' ? 'liveWorkflowPromotionConflict' : 'liveWorkflowDeprecationConflict'], kind === '409');
    ui.offline(); ui.api.rejectSnapshot('invalid', {}); ui.live(); ui.controls();
    assert.equal(ui.api.els.promoteWorkflow.disabled, true); assert.equal(ui.api.els.deprecateWorkflow.disabled, true);
    await ui.api[method](); assert.equal(ui.requests.length, 1);
    await ui.api.loadLiveWorkflows(); assert.equal(ui.api.state.liveWorkflowGovernanceNeedsReview, false);
    await ui.api[method](); assert.equal(ui.requests.length, 3);
    assert.doesNotMatch(ui.api.els.status.textContent, /private-/);
  }
});
test('only an actual HTTP 409 is labelled as a compare-and-swap conflict', async () => {
  for (const method of methods) {
    const ui = setup(async () => { throw new Error(method === 'promoteLiveWorkflow'
      ? 'workflow promotion target changed' : 'workflow deprecation target changed'); });
    await ui.api[method]();
    assert.equal(ui.api.state[method === 'promoteLiveWorkflow' ? 'liveWorkflowPromotionConflict' : 'liveWorkflowDeprecationConflict'], false);
    assert.match(ui.api.els.status.textContent, /unconfirmed/i);
  }
});
test('version-change fetch and body waits time out as unconfirmed without auto-retrying', async () => {
  for (const method of methods) for (const phase of ['fetch', 'body']) {
    const slow = deferred(), timers = []; let reading = false;
    const ui = setup(() => phase === 'fetch' ? slow.promise : { ok: true, json() { reading = true; return slow.promise; } },
      { setTimeout(fn, ms) { assert.equal(ms, 60000); timers.push(fn); return timers.length; }, clearTimeout() {} });
    ui.context.AbortController = undefined; const pending = ui.api[method]();
    for (let i = 0; i < 20 && phase === 'body' && !reading; i++) await new Promise(done => setTimeout(done, 0));
    timers[0](); await pending; ui.controls();
    assert.equal(ui.requests.length, 1); assert.equal(ui.api.state.liveWorkflowGovernanceNeedsReview, true);
    assert.equal(ui.api.els.promoteWorkflow.disabled, true); assert.equal(ui.api.els.deprecateWorkflow.disabled, true);
    assert.match(ui.api.els.status.textContent, /unconfirmed/i);
    slow.resolve(phase === 'fetch' ? response(receipt(method, ui.requests[0].options.body)) : receipt(method, ui.requests[0].options.body));
    await new Promise(done => setTimeout(done, 0)); assert.equal(ui.requests.length, 1);
    assert.equal(ui.api.state.liveWorkflowGovernanceNeedsReview, true);
  }
});
test('an inventory request started before a mutation cannot clear the review fence', async () => {
  const old = deferred(); let reads = 0;
  const ui = setup(async url => url === '/api/v1/workflows' ? ++reads === 1 ? old.promise : response(inventory()) : { ok: false, status: 503 });
  const pending = ui.api.loadLiveWorkflows(); await ui.api.promoteLiveWorkflow();
  const previous = ui.api.state.liveWorkflowInventory; old.resolve(response(inventory([]))); await pending;
  assert.equal(ui.api.state.liveWorkflowGovernanceNeedsReview, true); assert.equal(ui.api.state.liveWorkflowInventory, previous);
  await ui.api.loadLiveWorkflows(); assert.equal(ui.api.state.liveWorkflowGovernanceNeedsReview, false);
});
test('an inventory read made during the pending mutation cannot qualify as the required review', async () => {
  const slow = deferred(), ui = setup(async url => url === '/api/v1/workflows' ? response(inventory()) : slow.promise);
  const pending = ui.api.promoteLiveWorkflow(); await ui.api.loadLiveWorkflows();
  assert.equal(ui.api.state.liveWorkflowGovernanceNeedsReview, true);
  slow.resolve({ ok: false, status: 503 }); await pending;
  assert.equal(ui.api.state.liveWorkflowGovernanceNeedsReview, true);
  await ui.api.loadLiveWorkflows(); assert.equal(ui.api.state.liveWorkflowGovernanceNeedsReview, false);
});
test('a failed inventory reload preserves the review fence and previously displayed rows', async () => {
  const ui = setup(); await ui.api.deprecateLiveWorkflow(); const previous = ui.api.state.liveWorkflowInventory;
  await ui.api.loadLiveWorkflows(); assert.equal(ui.api.state.liveWorkflowInventory, previous);
  assert.equal(ui.api.state.liveWorkflowGovernanceNeedsReview, true);
});
test('successful current operations reconcile metadata from a validated fresh inventory', async () => {
  for (const method of methods) {
    const updated = { ...row(), ...(method === 'promoteLiveWorkflow' ? { aliases: ['production'] } : { status: 'deprecated' }) };
    const ui = setup(async (url, options) => response(url === '/api/v1/workflows' ? inventory([updated, row('workflow_b')]) : receipt(method, options.body)));
    await ui.api[method](); assert.equal(ui.requests.length, 2);
    assert.equal(ui.api.state.liveWorkflowGovernanceNeedsReview, false);
    assert.equal(ui.api.state.selected.value.status, updated.status);
    assert.deepEqual(Array.from(ui.api.state.selected.value.aliases), updated.aliases);
    assert.match(ui.api.els.status.textContent, method === 'promoteLiveWorkflow' ? /promoted/i : /deprecated/i);
  }
});
test('navigation during a confirmed follow-up refresh never selects the mutation target again', async () => {
  for (const method of methods) {
    const slow = deferred(); let reading = false;
    const ui = setup(async (url, options) => {
      if (url === '/api/v1/workflows') { reading = true; return slow.promise; }
      return response(receipt(method, options.body));
    });
    const pending = ui.api[method]();
    for (let i = 0; i < 20 && !reading; i++) await new Promise(done => setTimeout(done, 0));
    ui.select('workflow_b'); const status = ui.api.els.status.textContent;
    slow.resolve(response(inventory())); await pending;
    assert.equal(ui.api.state.selected.value.workflow_id, 'workflow_b'); assert.equal(ui.api.els.status.textContent, status);
  }
});
test('confirmed operations followed by a stalled inventory are not reported as unconfirmed writes', async () => {
  for (const method of methods) {
    const slow = deferred(), timers = []; let refreshing = false;
    const ui = setup(async (url, options) => {
      if (url === '/api/v1/workflows') { refreshing = true; return slow.promise; }
      return response(receipt(method, options.body));
    }, { setTimeout(fn) { timers.push(fn); return timers.length; }, clearTimeout() {} });
    const pending = ui.api[method]();
    for (let i = 0; i < 20 && !refreshing; i++) await new Promise(done => setTimeout(done, 0));
    timers[0](); await pending; assert.match(ui.api.els.status.textContent, /confirmed.*reload/i);
    assert.doesNotMatch(ui.api.els.status.textContent, /unconfirmed/i);
    assert.equal(ui.api.state.liveWorkflowGovernanceNeedsReview, true);
    timers.at(-1)(); slow.resolve(response(inventory())); await new Promise(done => setTimeout(done, 0));
  }
});
test('a fresh bounded inventory cannot authorize mutations using a selected version absent from its rows', async () => {
  const ui = setup(async () => response(inventory([]))); await ui.api.loadLiveWorkflows(); ui.controls();
  await ui.api.promoteLiveWorkflow(); await ui.api.deprecateLiveWorkflow();
  assert.equal(ui.requests.length, 1); assert.equal(ui.api.els.promoteWorkflow.disabled, true);
  assert.equal(ui.api.els.deprecateWorkflow.disabled, true);
});
test('declined confirmations do not consume inventory review or send an operation', async () => {
  const ui = setup(); ui.context.window.confirm = () => false;
  await ui.api.promoteLiveWorkflow(); await ui.api.deprecateLiveWorkflow();
  assert.equal(ui.requests.length, 0); assert.equal(ui.api.state.liveWorkflowGovernanceNeedsReview, false);
});
test('version changes retain the existing minimal CAS request contracts', async () => {
  for (const method of methods) {
    const ui = setup(); ui.api.state.liveWorkflowInventory = inventory([row(), { ...row('workflow_a', '0.9'), aliases: ['production'] }]);
    await ui.api[method](); const request = ui.requests[0]; assert.equal(request.options.method, 'POST');
    assert.deepEqual(JSON.parse(request.options.body), method === 'promoteLiveWorkflow'
      ? { workflow_id: 'workflow_a', version: '1.0', alias: 'production', expected_current_version: '0.9' }
      : { workflow_id: 'workflow_a', version: '1.0', expected_checksum: 'a'.repeat(64), expected_aliases: [] });
  }
});
