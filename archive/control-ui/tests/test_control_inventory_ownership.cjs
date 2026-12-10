const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const { execFileSync } = require('node:child_process');
const root = path.resolve(__dirname, '..');
const source = fs.readFileSync(process.env.S2W_CONTROL_MODULE || path.join(root, 'web/control.js'), 'utf8');
const fixture = JSON.parse(fs.readFileSync(path.join(root, 'examples/control-plane-snapshot.json'), 'utf8'));
const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done; }); return { promise, resolve }; };
const schedule = (id = 'schedule_a', enabled = true) => ({ schedule_id: id, workflow_id: 'workflow_test', workflow_version: '1.0', enabled,
  status: enabled ? 'active' : 'disabled', interval_seconds: 60, missed_run_policy: 'skip', starts_at: '2026-10-28T00:00:00Z',
  next_run_at: '2026-10-28T00:01:00Z', last_scheduled_for: '', last_run_id: '', last_trigger_id: '' });
const schedulePage = (rows = [schedule()]) => ({ schema_version: 'skill2workflow-recurring-schedule-list-0.1.0', schedules: rows,
  summary: { total: rows.length, status_counts: { active: rows.filter(row => row.enabled).length, disabled: rows.filter(row => !row.enabled).length, other: 0 } },
  window: { max_items: 100, returned: rows.length, total: rows.length, truncated: false } });
const readiness = (ready = true) => ({ schema_version: 'skill2workflow-operational-readiness-0.1.0', status: ready ? 'ready' : 'attention',
  service: { status: ready ? 'ready' : 'starting', ready, storage: 'sqlite', state_layout_version: 'skill2workflow-sqlite-layout-0.1.0', scheduler_lease_owned: false },
  checks: { workflow_artifacts: { status: 'clean', issue_count: 0 }, audit_integrity: { status: 'valid' }, offline_backup: { status: 'ready', active_scheduler_lease: false } },
  blocking_reasons: ready ? [] : ['service_not_ready'], operator_notes: [] });
const response = value => ({ ok: true, status: 200, json: async () => value });
const kinds = [
  { kind: 'schedules', method: 'loadLiveSchedules', field: 'liveSchedules', loading: 'liveSchedulesLoading', button: 'loadLiveSchedules',
    update: 'updateLiveScheduleControls', status: 'schedulePageStatus', payload: schedulePage, value: () => [schedule()], path: '/api/v1/recurring-schedules' },
  { kind: 'readiness', method: 'loadLiveReadiness', field: 'liveReadiness', loading: 'liveReadinessLoading', button: 'loadLiveReadiness',
    update: 'updateLiveReadinessControls', status: 'readinessPageStatus', payload: readiness, value: readiness, path: '/api/v1/operational-readiness' },
];
function setup(fetcher = async () => response({}), clock = { setTimeout, clearTimeout }) {
  const requests = [], details = [];
  const context = vm.createContext({ console, AbortController, TextEncoder, document: {},
    setTimeout: clock.setTimeout, clearTimeout: clock.clearTimeout, window: { addEventListener() {} },
    fetch(url, options) { requests.push({ url, options }); return fetcher(url, options); } });
  context.window.detail = value => details.push(value);
  const expose = `window.inventoryTest={state,els,loadSnapshot,rejectSnapshot,loadSelectedFile,loadLiveSchedules,loadLiveReadiness,
    updateLiveScheduleControls,updateLiveReadinessControls};
    render=()=>{};renderTables=()=>{};renderDetail=()=>{window.detail(state.selected);};loadServiceProbe=()=>{};
    updateLiveWorkflowControls=()=>{};updateWorkflowReleaseControls=()=>{};setWorkflowPageStatus=()=>{};`;
  vm.runInContext(source.replace(/\}\)\(\);\s*$/, expose + '\n})();'), context);
  const api = context.window.inventoryTest;
  for (const key of ['status', 'runPageStatus', 'auditPageStatus', 'loadOlderRuns', 'loadOlderAudit',
    'loadLiveSchedules', 'loadLiveReadiness', 'schedulePageStatus', 'readinessPageStatus']) api.els[key] = {};
  api.state.liveModeConfigured = true;
  const load = label => api.loadSnapshot(JSON.parse(JSON.stringify(fixture)), label);
  load('Live Service Snapshot');
  return { api, context, requests, details, live: () => load('Live Service Snapshot'), offline: () => load('Offline snapshot') };
}
test('valid inventory reads update only their own data and inline status using fixed read-only routes', async () => {
  for (const kind of kinds) {
    const ui = setup(async () => response(kind.payload())); ui.api.els.status.textContent = 'Action outcome unconfirmed';
    const selected = ui.api.state.selected = { kind: 'run', value: { run_id: 'run_selected' } };
    await ui.api[kind.method](); assert.ok(ui.api.state[kind.field]); assert.equal(ui.requests.length, 1);
    assert.equal(ui.requests[0].url, kind.path); assert.equal(ui.requests[0].options.method, undefined);
    assert.equal(ui.api.state.selected, selected); assert.equal(ui.api.els.status.textContent, 'Action outcome unconfirmed');
  }
});
test('existing attention, unavailable-check and blocked-backup readiness contracts remain accepted', async () => {
  const attention = readiness(false), unavailable = readiness();
  unavailable.status = 'attention';
  unavailable.checks.workflow_artifacts = { status: 'unavailable', issue_count: null };
  unavailable.checks.audit_integrity = { status: 'unavailable' };
  unavailable.checks.offline_backup = { status: 'unavailable', active_scheduler_lease: null };
  unavailable.blocking_reasons = ['workflow_artifacts_unavailable', 'audit_integrity_unavailable', 'offline_backup_unavailable'];
  const blocked = readiness();
  blocked.checks.offline_backup = { status: 'blocked', active_scheduler_lease: true };
  blocked.operator_notes = ['offline_backup_requires_stop'];
  for (const report of [attention, unavailable, blocked]) {
    const ui = setup(async () => response(report)); await ui.api.loadLiveReadiness();
    assert.equal(ui.api.state.liveReadiness, report);
    assert.match(ui.api.els.readinessPageStatus.textContent, report.status === 'ready' ? /^Ready:/ : /^Attention:/);
  }
});
test('late inventory requests and bodies cannot repopulate offline, rejected or refreshed snapshots', async () => {
  for (const kind of kinds) for (const view of ['offline', 'live', 'invalid']) for (const phase of ['fetch', 'body']) {
    const slow = deferred(); let reading = false;
    const ui = setup(() => phase === 'fetch' ? slow.promise : { ok: true, json() { reading = true; return slow.promise; } });
    const pending = ui.api[kind.method]();
    for (let i = 0; i < 20 && phase === 'body' && !reading; i++) await new Promise(done => setTimeout(done, 0));
    if (view === 'invalid') ui.api.rejectSnapshot('invalid', {}); else ui[view]();
    const status = ui.api.els[kind.status].textContent;
    slow.resolve(phase === 'fetch' ? response(kind.payload()) : kind.payload()); await pending;
    assert.equal(ui.api.state[kind.field], null, kind.kind + view + phase); assert.equal(ui.api.els[kind.status].textContent, status);
  }
});
test('late inventory failures do not repaint a newly selected snapshot', async () => {
  for (const kind of kinds) {
    const slow = deferred(), ui = setup(() => slow.promise), pending = ui.api[kind.method](); ui.offline();
    const status = ui.api.els[kind.status].textContent;
    slow.resolve({ ok: false, status: 503 }); await pending; assert.equal(ui.api.els[kind.status].textContent, status);
  }
});
test('an old inventory request cannot release a newer request after a live snapshot refresh', async () => {
  for (const kind of kinds) {
    const older = deferred(), newer = deferred(); let calls = 0;
    const ui = setup(() => ++calls === 1 ? older.promise : newer.promise);
    const first = ui.api[kind.method](); ui.live(); const second = ui.api[kind.method]();
    assert.equal(ui.requests.length, 2); older.resolve(response(kind.payload())); await first;
    assert.equal(ui.api.state[kind.loading], true); assert.equal(ui.api.state[kind.field], null);
    newer.resolve(response(kind.payload())); await second; assert.equal(ui.api.state[kind.loading], false);
    assert.ok(ui.api.state[kind.field]);
  }
});
test('fetch and body deadlines retain prior results, release controls, and ignore late data without native abort', async () => {
  for (const kind of kinds) for (const phase of ['fetch', 'body']) {
    const slow = deferred(), timers = []; let calls = 0, reading = false;
    const ui = setup(() => ++calls > 1 ? response(kind.payload()) : phase === 'fetch' ? slow.promise
      : { ok: true, json() { reading = true; return slow.promise; } },
    { setTimeout(fn, ms) { assert.equal(ms, 60000); timers.push(fn); return timers.length; }, clearTimeout() {} });
    ui.context.AbortController = undefined; const previous = ui.api.state[kind.field] = kind.value();
    const pending = ui.api[kind.method]();
    for (let i = 0; i < 20 && phase === 'body' && !reading; i++) await new Promise(done => setTimeout(done, 0));
    timers[0](); await pending;
    assert.equal(ui.api.state[kind.field], previous); assert.equal(ui.api.state[kind.loading], false);
    assert.equal(ui.api.els[kind.button].disabled, false); assert.match(ui.api.els[kind.status].textContent, /timed out/i);
    assert.equal(ui.requests.length, 1); await ui.api[kind.method](); const current = ui.api.state[kind.field];
    slow.resolve(phase === 'fetch' ? response(kind.payload()) : kind.payload()); await new Promise(done => setTimeout(done, 0));
    assert.equal(ui.api.state[kind.field], current); assert.equal(ui.requests.length, 2);
  }
});
test('live snapshot refresh preserves earlier results but labels them as needing a new check', () => {
  for (const kind of kinds) {
    const ui = setup(), previous = ui.api.state[kind.field] = kind.value(); ui.live();
    assert.equal(ui.api.state[kind.field], previous);
    assert.match(ui.api.els[kind.status].textContent, /earlier|previous/i); assert.match(ui.api.els[kind.status].textContent, /reload/i);
    assert.doesNotMatch(ui.api.els[kind.status].className, /is-valid|is-invalid/);
  }
});
test('pending snapshot file intent disables inventory reads and fences already pending responses', async () => {
  for (const kind of kinds) {
    const slow = deferred(), file = deferred(), ui = setup(() => slow.promise), pending = ui.api[kind.method]();
    const selection = ui.api.loadSelectedFile({ target: { files: [{ name: 'offline.json', text: () => file.promise }] } });
    assert.equal(ui.api.els[kind.button].disabled, true); slow.resolve(response(kind.payload())); await pending;
    assert.equal(ui.api.state[kind.field], null); await ui.api[kind.method](); assert.equal(ui.requests.length, 1);
    file.resolve(JSON.stringify(fixture)); await selection;
  }
});
test('unconfigured mode and duplicate clicks cannot submit extra inventory reads', async () => {
  for (const kind of kinds) {
    const slow = deferred(), ui = setup(() => slow.promise); ui.api.state.liveModeConfigured = false; ui.api[kind.update]();
    assert.equal(ui.api.els[kind.button].disabled, true); await ui.api[kind.method](); assert.equal(ui.requests.length, 0);
    ui.api.state.liveModeConfigured = true; const pending = ui.api[kind.method](); await ui.api[kind.method](); assert.equal(ui.requests.length, 1);
    slow.resolve(response(kind.payload())); await pending;
  }
});
test('malformed or private responses retain old results without exposing values', async () => {
  for (const kind of kinds) {
    const ui = setup(async () => response({ ...kind.payload(), private: 'private-response-canary' }));
    const previous = ui.api.state[kind.field] = kind.value(); await ui.api[kind.method]();
    assert.equal(ui.api.state[kind.field], previous); assert.match(ui.api.els[kind.status].textContent, /unavailable/i);
    assert.doesNotMatch(ui.api.els[kind.status].textContent, /private-response-canary/);
  }
});
test('refreshing schedules updates the currently selected matching schedule without taking over navigation', async () => {
  const slow = deferred(), ui = setup(() => slow.promise), pending = ui.api.loadLiveSchedules();
  ui.api.state.selected = { kind: 'schedule', value: schedule('schedule_b', true) };
  slow.resolve(response(schedulePage([schedule(), schedule('schedule_b', false)]))); await pending;
  assert.equal(ui.api.state.selected.value.schedule_id, 'schedule_b'); assert.equal(ui.api.state.selected.value.enabled, false);
});
test('a refreshed readiness check updates its selected detail, including a removed blocking-reasons row', async () => {
  for (const check of ['service', 'blocking reasons']) {
    const ui = setup(async () => response(readiness()));
    ui.api.state.selected = { kind: 'readiness', value: { check, status: 'attention', details: 'previous evidence' } };
    await ui.api.loadLiveReadiness(); assert.equal(ui.api.state.selected.value.check, check);
    assert.equal(ui.api.state.selected.value.status, check === 'service' ? 'ready' : 'not reported');
    assert.notEqual(ui.api.state.selected.value.details, 'previous evidence');
  }
});
test('actual SQLite-backed projection builders remain compatible with the console validators', async () => {
  const code = `import json,tempfile\nfrom pathlib import Path\nfrom types import SimpleNamespace\nfrom skill2workflow.control_plane import LocalControlPlane\nfrom skill2workflow.schedules import RecurringScheduleStore\nfrom skill2workflow.dashboard import build_recurring_schedule_list_from_store\nfrom skill2workflow.operational_readiness import build_operational_readiness_report\nwith tempfile.TemporaryDirectory() as tmp:\n root=Path(tmp)\n control=LocalControlPlane(root,storage='sqlite')\n store=RecurringScheduleStore(root)\n service=SimpleNamespace(config=SimpleNamespace(state_dir=root,storage='sqlite'),control_plane=control,status='ready',readiness=lambda:(200,{}),scheduler=SimpleNamespace(dispatcher=SimpleNamespace(has_lease=lambda **kwargs:False)))\n print(json.dumps({'schedules':build_recurring_schedule_list_from_store(store,max_items=100),'readiness':build_operational_readiness_report(service)}))`;
  const payload = JSON.parse(execFileSync('python3', ['-c', code], { cwd: root, env: { ...process.env, PYTHONPATH: path.join(root, 'src') }, encoding: 'utf8', timeout: 10000 }));
  for (const kind of kinds) {
    const ui = setup(async () => response(payload[kind.kind])); await ui.api[kind.method]();
    assert.ok(ui.api.state[kind.field], kind.kind);
    assert.doesNotMatch(ui.api.els[kind.status].textContent, /unavailable/i);
  }
});
