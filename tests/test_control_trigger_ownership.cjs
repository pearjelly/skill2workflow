const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const root = path.resolve(__dirname, '..');
const source = fs.readFileSync(process.env.S2W_CONTROL_MODULE || path.join(root, 'web/control.js'), 'utf8');
const fixture = JSON.parse(fs.readFileSync(path.join(root, 'examples/control-plane-snapshot.json'), 'utf8'));
const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done; }); return { promise, resolve }; };
const workflow = id => ({ workflow_id: id, version: '1.0', status: 'published' });
const response = payload => ({ ok: true, status: 200, json: async () => payload });
const receipt = body => { const value = JSON.parse(body); return {
  trigger_id: 'trigger_test', workflow_id: value.workflow_id, workflow_version: value.version,
  run_id: 'run_test', run_status: 'waiting', source: 'live-ui', idempotency_key: value.idempotency_key,
  input_keys: Object.keys(value.input || {}).sort(),
}; };
function setup(fetcher = async () => ({ ok: false, status: 503 }), clock = { setTimeout, clearTimeout }) {
  const requests = []; let random = 0;
  const context = vm.createContext({ console, TextEncoder, TextDecoder, AbortController,
    setTimeout: clock.setTimeout, clearTimeout: clock.clearTimeout, document: {},
    fetch: (url, options) => { requests.push({ url, options }); return fetcher(url, options); },
    window: { addEventListener() {}, confirm() { return true; }, crypto: { getRandomValues(bytes) { bytes.fill(++random); } } },
  });
  const expose = `window.triggerTest={state,els,loadSnapshot,rejectSnapshot,triggerLiveWorkflowEmpty,triggerStagedWorkflowInput,
    stageWorkflowInputFile,preflightStagedWorkflowInput,loadLiveWorkflowPreflight,
    updateWorkflowEmptyTriggerControls,updateWorkflowInputTriggerControls};
    render=()=>{};renderDetail=()=>{};updateRunPageControls=()=>{};updateAuditPageControls=()=>{};
    updateLiveScheduleControls=()=>{};updateLiveReadinessControls=()=>{};updateLiveWorkflowControls=()=>{};updateWorkflowReleaseControls=()=>{};
    setRunPageStatus=()=>{};setAuditPageStatus=()=>{};setSchedulePageStatus=()=>{};setReadinessPageStatus=()=>{};setWorkflowPageStatus=()=>{};
    validateWorkflowPreflight=()=>true;`;
  vm.runInContext(source.replace(/\}\)\(\);\s*$/, expose + '\n})();'), context);
  const api = context.window.triggerTest;
  for (const key of ['status', 'workflowEmptyTriggerStatus', 'workflowInputTriggerStatus', 'workflowPreflightStatus',
    'triggerWorkflowEmpty', 'triggerWorkflowInput', 'workflowInputTriggerActions', 'workflowInputFile', 'workflowInputFileAction',
    'preflightWorkflowInput', 'loadWorkflowPreflight']) api.els[key] = { classList: { toggle() {} }, setAttribute() {} };
  api.state.liveModeConfigured = true;
  const load = label => api.loadSnapshot(JSON.parse(JSON.stringify(fixture)), label);
  const select = (id = 'workflow_a') => {
    api.state.selected = { kind: 'live workflow', value: workflow(id) };
    api.updateWorkflowEmptyTriggerControls(); api.updateWorkflowInputTriggerControls();
  };
  load('Live Service Snapshot'); select();
  return { api, context, requests, select,
    live() { load('Live Service Snapshot'); select(); }, offline() { load('Offline snapshot'); },
    readyEmpty() { api.state.liveWorkflowPreflightKey = 'workflow_a@1.0'; api.state.liveWorkflowPreflight = { ready: true }; },
    async input(raw = '{"large":9007199254740993}') {
      await api.stageWorkflowInputFile({ target: { value: 'input.json', files: [new Blob([raw])] } });
      api.state.liveWorkflowInputCandidate.preflight = { ready: true }; return api.state.liveWorkflowInputCandidate;
    },
  };
}
test('snapshot changes cannot release a pending trigger or allow a second trigger mode', async () => {
  for (const mode of ['empty', 'input']) {
    const slow = deferred(), ui = setup(() => slow.promise); ui.readyEmpty(); await ui.input();
    const pending = mode === 'empty' ? ui.api.triggerLiveWorkflowEmpty() : ui.api.triggerStagedWorkflowInput();
    ui.offline(); ui.live(); ui.readyEmpty(); ui.select('workflow_b');
    assert.equal(ui.api.state[mode === 'empty' ? 'liveWorkflowEmptyTriggerLoading' : 'liveWorkflowInputTriggerLoading'], true);
    await ui.api.triggerLiveWorkflowEmpty(); await ui.api.triggerStagedWorkflowInput();
    assert.equal(ui.requests.length, 1); slow.resolve({ ok: false, status: 503 }); await pending;
  }
});
test('unknown triggers restore the original key and raw input after live, offline, and invalid snapshots', async () => {
  for (const mode of ['empty', 'input']) {
    const ui = setup(); ui.readyEmpty(); const candidate = await ui.input();
    const trigger = () => mode === 'empty' ? ui.api.triggerLiveWorkflowEmpty() : ui.api.triggerStagedWorkflowInput();
    await trigger(); const first = ui.requests[0].options.body;
    ui.offline(); ui.api.rejectSnapshot('invalid', {}); ui.live(); ui.readyEmpty();
    if (mode === 'input') {
      assert.equal(ui.api.state.liveWorkflowInputCandidate, candidate);
      assert.equal(candidate.preflight, null); candidate.preflight = { ready: true };
    }
    await trigger(); assert.equal(ui.requests.length, 2); assert.equal(ui.requests[1].options.body, first);
    assert.equal(ui.api.state.liveWorkflowUnconfirmedTriggers.size, 1);
  }
});
test('an unknown trigger locks both its input replacement and its alternate trigger mode', async () => {
  for (const mode of ['empty', 'input']) {
    const ui = setup(); ui.readyEmpty(); await ui.input();
    await (mode === 'empty' ? ui.api.triggerLiveWorkflowEmpty() : ui.api.triggerStagedWorkflowInput());
    let reads = 0;
    await ui.api.stageWorkflowInputFile({ target: { files: [{ size: 2, arrayBuffer: async () => { reads++; return new TextEncoder().encode('{}').buffer; } }] } });
    await (mode === 'empty' ? ui.api.triggerStagedWorkflowInput() : ui.api.triggerLiveWorkflowEmpty());
    ui.api.updateWorkflowInputTriggerControls(); ui.api.updateWorkflowEmptyTriggerControls();
    assert.equal(reads, 0); assert.equal(ui.requests.length, 1); assert.equal(ui.api.els.workflowInputFile.disabled, true);
    assert.equal(ui.api.els[mode === 'empty' ? 'triggerWorkflowInput' : 'triggerWorkflowEmpty'].disabled, true);
  }
});
test('unknown attempts are isolated by exact workflow identity and survive selecting another version', async () => {
  const ui = setup(); ui.readyEmpty(); await ui.api.triggerLiveWorkflowEmpty(); const first = ui.requests[0].options.body;
  ui.select('workflow_b'); ui.api.state.liveWorkflowPreflightKey = 'workflow_b@1.0'; ui.api.state.liveWorkflowPreflight = { ready: true };
  await ui.api.triggerLiveWorkflowEmpty(); assert.notEqual(JSON.parse(ui.requests[1].options.body).idempotency_key, JSON.parse(first).idempotency_key);
  ui.select(); ui.readyEmpty(); await ui.api.triggerLiveWorkflowEmpty(); assert.equal(ui.requests[2].options.body, first);
});
test('late accepted triggers clear their journal but cannot replace another workflow view', async () => {
  for (const mode of ['empty', 'input']) {
    const slow = deferred(), ui = setup(() => slow.promise); ui.readyEmpty(); await ui.input();
    const pending = mode === 'empty' ? ui.api.triggerLiveWorkflowEmpty() : ui.api.triggerStagedWorkflowInput();
    ui.offline(); ui.live(); ui.select('workflow_b'); const status = ui.api.els.status.textContent;
    slow.resolve(response(receipt(ui.requests[0].options.body))); await pending;
    assert.equal(ui.api.state.liveWorkflowUnconfirmedTriggers.size, 0); assert.equal(ui.api.state.liveWorkflowTriggeredRun, null);
    assert.equal(ui.api.els.status.textContent, status);
  }
});
test('fetch and response-body deadlines retain the key, settle busy state, and never auto-retry', async () => {
  for (const mode of ['empty', 'input']) for (const phase of ['fetch', 'body']) {
    const slow = deferred(), timers = []; let reading = false;
    const clock = { setTimeout(fn, ms) { assert.equal(ms, 60000); timers.push(fn); return timers.length; }, clearTimeout() {} };
    const ui = setup(() => phase === 'fetch' ? slow.promise : { ok: true, json() { reading = true; return slow.promise; } }, clock);
    ui.context.AbortController = undefined; ui.readyEmpty(); await ui.input();
    const pending = mode === 'empty' ? ui.api.triggerLiveWorkflowEmpty() : ui.api.triggerStagedWorkflowInput();
    for (let i = 0; i < 20 && phase === 'body' && !reading; i++) await new Promise(done => setTimeout(done, 0));
    timers.at(-1)(); await pending; assert.equal(ui.requests.length, 1);
    assert.equal(ui.api.state.liveWorkflowEmptyTriggerLoading, false); assert.equal(ui.api.state.liveWorkflowInputTriggerLoading, false);
    assert.equal(ui.api.state.liveWorkflowUnconfirmedTriggers.size, 1);
    const status = ui.api.els.status.textContent;
    slow.resolve(phase === 'fetch' ? response(receipt(ui.requests[0].options.body)) : receipt(ui.requests[0].options.body));
    await new Promise(done => setTimeout(done, 0)); assert.equal(ui.api.state.liveWorkflowUnconfirmedTriggers.size, 1);
    assert.equal(ui.api.els.status.textContent, status);
  }
});
test('accepted current triggers still expose their run and clear the unresolved fence', async () => {
  for (const mode of ['empty', 'input']) {
    const ui = setup(async (_url, options) => response(receipt(options.body))); ui.readyEmpty(); await ui.input();
    await (mode === 'empty' ? ui.api.triggerLiveWorkflowEmpty() : ui.api.triggerStagedWorkflowInput());
    assert.equal(ui.api.state.liveWorkflowUnconfirmedTriggers.size, 0); assert.equal(ui.api.state.liveWorkflowTriggeredRun.receipt.run_id, 'run_test');
  }
});
test('declining confirmation stores no unresolved request and sends nothing', async () => {
  const ui = setup(); ui.context.window.confirm = () => false; ui.readyEmpty(); await ui.input();
  await ui.api.triggerLiveWorkflowEmpty(); await ui.api.triggerStagedWorkflowInput();
  assert.equal(ui.requests.length, 0); assert.equal(ui.api.state.liveWorkflowUnconfirmedTriggers.size, 0);
});
test('obsolete staged input and preflight reads cannot overwrite a later view', async () => {
  const slow = deferred(), ui = setup(() => slow.promise);
  await ui.input(); const pending = ui.api.preflightStagedWorkflowInput(); ui.offline(); ui.live();
  slow.resolve(response({ ready: true })); await pending;
  assert.equal(ui.api.state.liveWorkflowInputCandidate, null); assert.equal(ui.api.els.status.textContent, 'Loaded');
  const file = deferred(); const staging = ui.api.stageWorkflowInputFile({ target: { value: 'old', files: [{ size: 2, arrayBuffer: async () => new TextEncoder().encode(await file.promise).buffer }] } });
  ui.offline(); ui.live(); file.resolve('{}'); await staging; assert.equal(ui.api.state.liveWorkflowInputCandidate, null);
});
test('an obsolete empty preflight cannot authorize a start in a later snapshot', async () => {
  const slow = deferred(), ui = setup(() => slow.promise);
  const pending = ui.api.loadLiveWorkflowPreflight(); ui.offline(); ui.live();
  assert.equal(ui.api.state.liveWorkflowPreflightLoading, true);
  slow.resolve(response({ ready: true })); await pending;
  assert.equal(ui.api.state.liveWorkflowPreflight, null); assert.equal(ui.api.els.triggerWorkflowEmpty.disabled, true);
  assert.equal(ui.api.els.status.textContent, 'Loaded');
});
test('file staging and both read-only checks have bounded waits without authorizing execution', async () => {
  for (const phase of ['file', 'empty-fetch', 'empty-body', 'input-fetch', 'input-body']) {
    const slow = deferred(), timers = []; let reading = false;
    const clock = { setTimeout(fn, ms) { assert.equal(ms, 60000); timers.push(fn); return timers.length; }, clearTimeout() {} };
    const ui = setup(() => phase.endsWith('body') ? { ok: true, json() { reading = true; return slow.promise; } } : slow.promise, clock);
    let pending;
    if (phase === 'file') pending = ui.api.stageWorkflowInputFile({ target: { files: [{ size: 2, arrayBuffer: async () => new TextEncoder().encode(await slow.promise).buffer }] } });
    else if (phase.startsWith('input')) { await ui.input(); pending = ui.api.preflightStagedWorkflowInput(); }
    else pending = ui.api.loadLiveWorkflowPreflight();
    for (let i = 0; i < 20 && phase.endsWith('body') && !reading; i++) await new Promise(done => setTimeout(done, 0));
    timers.at(-1)(); await pending;
    assert.equal(ui.api.state.liveWorkflowPreflightLoading, false); assert.equal(ui.api.state.liveWorkflowInputStaging, false);
    assert.equal(ui.api.state.liveWorkflowInputPreflightLoading, false); assert.equal(ui.api.state.liveWorkflowPreflight, null);
    assert.equal(ui.api.state.liveWorkflowUnconfirmedTriggers.size, 0);
    slow.resolve(phase === 'file' ? '{}' : phase.endsWith('body') ? { ready: true } : response({ ready: true }));
    await new Promise(done => setTimeout(done, 0));
    assert.equal(ui.api.state.liveWorkflowPreflight, null);
    assert.ok(!ui.api.state.liveWorkflowInputCandidate || !ui.api.state.liveWorkflowInputCandidate.preflight);
  }
});
test('the unresolved journal has a fixed limit and never evicts a retry key to accept a new start', async () => {
  const ui = setup();
  for (let i = 0; i < 33; i++) {
    ui.select('workflow_' + i); ui.api.state.liveWorkflowPreflightKey = 'workflow_' + i + '@1.0';
    ui.api.state.liveWorkflowPreflight = { ready: true }; await ui.api.triggerLiveWorkflowEmpty();
  }
  assert.equal(ui.requests.length, 32); assert.equal(ui.api.state.liveWorkflowUnconfirmedTriggers.size, 32);
  assert.match(ui.api.els.status.textContent, /unconfirmed trigger limit/i);
  const first = ui.requests[0].options.body; ui.select('workflow_0'); ui.api.state.liveWorkflowPreflightKey = 'workflow_0@1.0';
  ui.api.state.liveWorkflowPreflight = { ready: true }; await ui.api.triggerLiveWorkflowEmpty();
  assert.equal(ui.requests.length, 33); assert.equal(ui.requests.at(-1).options.body, first);
});
test('an invalid receipt retains the original request rather than claiming an accepted run', async () => {
  const ui = setup(async (_url, options) => response({ ...receipt(options.body), workflow_id: 'workflow_other' }));
  ui.readyEmpty(); await ui.api.triggerLiveWorkflowEmpty();
  assert.equal(ui.api.state.liveWorkflowUnconfirmedTriggers.size, 1); assert.equal(ui.api.state.liveWorkflowTriggeredRun, null);
  assert.match(ui.api.els.workflowEmptyTriggerStatus.textContent, /outcome is unavailable/i);
});
test('a failed retry preflight never implies the previous uncertain trigger did not execute', async () => {
  const ui = setup(); await ui.input(); await ui.api.triggerStagedWorkflowInput(); ui.offline(); ui.live();
  await ui.api.preflightStagedWorkflowInput();
  assert.match(ui.api.els.workflowInputTriggerStatus.textContent, /previous trigger outcome is still unconfirmed/i);
  assert.equal(ui.api.state.liveWorkflowUnconfirmedTriggers.size, 1);
});
test('a receipt accepted after refreshing the same workflow remains available for run review', async () => {
  for (const mode of ['empty', 'input']) {
    const slow = deferred(), ui = setup(() => slow.promise); ui.readyEmpty(); await ui.input();
    const pending = mode === 'empty' ? ui.api.triggerLiveWorkflowEmpty() : ui.api.triggerStagedWorkflowInput();
    ui.live(); slow.resolve(response(receipt(ui.requests[0].options.body))); await pending;
    assert.equal(ui.api.state.liveWorkflowUnconfirmedTriggers.size, 0);
    assert.equal(ui.api.state.liveWorkflowTriggeredRun.receipt.run_id, 'run_test');
  }
});
