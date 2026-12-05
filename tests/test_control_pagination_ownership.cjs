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
const run = id => ({ run_id: 'run_' + id, workflow_id: 'workflow_test', workflow_version: '1.0', status: 'waiting', current_node: 'review', event_count: 1, node_result_count: 0 });
const event = sequence => ({ sequence, type: 'run_started', run_id: 'run_test', workflow_id: 'workflow_test', workflow_version: '1.0',
  timestamp: '2026-10-28T00:00:00Z', node_id: 'start', connector_id: '', connector_kind: '', connector_status: '',
  attempt: 0, max_attempts: 0, next_attempt: 0, backoff_ms: 0, approved: false, has_error: false });
const runPage = (rows = [run('older')], cursor = null) => ({ schema_version: 'skill2workflow-run-list-0.2.0',
  filters: { status: '', workflow_id: '' }, runs: rows,
  summary: { total: rows.length + (cursor ? 1 : 0), status_counts: { created: 0, running: 0, waiting: rows.length + (cursor ? 1 : 0), completed: 0, failed: 0, cancelled: 0, interrupted: 0, other: 0 } },
  window: { max_items: 100, returned: rows.length, total: rows.length + (cursor ? 1 : 0), has_more: Boolean(cursor), next_cursor: cursor } });
const auditPage = (rows = [event(999)], cursor = '') => ({ schema_version: 'skill2workflow-audit-event-list-0.1.0',
  filters: { workflow_id: '', workflow_version: '', run_id: '', event_type: '' }, events: rows,
  window: { max_items: 100, returned: rows.length, total: rows.length + (cursor ? 1 : 0), truncated: Boolean(cursor), next_cursor: cursor } });
const kinds = [
  { kind: 'run', method: 'loadOlderRuns', rows: 'liveRunRows', cursor: 'liveRunPageCursor', more: 'liveRunPageHasMore', loading: 'liveRunPageLoading', status: 'runPageStatus', button: 'loadOlderRuns', update: 'updateRunPageControls', page: runPage },
  { kind: 'audit', method: 'loadOlderAudit', rows: 'liveAuditRows', cursor: 'liveAuditPageCursor', more: 'liveAuditPageHasMore', loading: 'liveAuditPageLoading', status: 'auditPageStatus', button: 'loadOlderAudit', update: 'updateAuditPageControls', page: auditPage },
];
const response = value => ({ ok: true, status: 200, json: async () => value });
function setup(fetcher = async () => response({}), clock = { setTimeout, clearTimeout }) {
  const requests = [];
  const context = vm.createContext({ console, AbortController, TextEncoder, document: {},
    setTimeout: clock.setTimeout, clearTimeout: clock.clearTimeout, window: { addEventListener() {} },
    fetch(url, options) { requests.push({ url, options }); return fetcher(url, options); } });
  const expose = `window.paginationTest={state,els,loadSnapshot,rejectSnapshot,loadSelectedFile,loadOlderRuns,loadOlderAudit,
    updateRunPageControls,updateAuditPageControls};
    render=()=>{};renderTables=()=>{};renderDetail=()=>{};loadServiceProbe=()=>{};
    updateLiveScheduleControls=()=>{};updateLiveReadinessControls=()=>{};updateLiveWorkflowControls=()=>{};updateWorkflowReleaseControls=()=>{};
    setSchedulePageStatus=()=>{};setReadinessPageStatus=()=>{};setWorkflowPageStatus=()=>{};`;
  vm.runInContext(source.replace(/\}\)\(\);\s*$/, expose + '\n})();'), context);
  const api = context.window.paginationTest;
  for (const key of ['status', 'runPageStatus', 'auditPageStatus', 'loadOlderRuns', 'loadOlderAudit']) api.els[key] = {};
  api.state.liveModeConfigured = true;
  const load = label => api.loadSnapshot(JSON.parse(JSON.stringify(fixture)), label);
  load('Live Service Snapshot');
  const ready = kind => { api.state[kind.more] = true; api[kind.update](); };
  return { api, context, requests, ready, live: () => load('Live Service Snapshot'), offline: () => load('Offline snapshot') };
}
test('final run and audit pages are accepted and disable further pagination', async () => {
  for (const kind of kinds) {
    const ui = setup(async () => response(kind.page())); ui.ready(kind); await ui.api[kind.method]();
    assert.ok(ui.api.state[kind.rows], kind.kind); assert.equal(ui.api.state[kind.more], false);
    assert.equal(ui.api.els[kind.button].disabled, true); assert.equal(ui.requests.length, 1);
    await ui.api[kind.method](); assert.equal(ui.requests.length, 1);
  }
});
test('late pages and errors cannot populate a replacement or invalid snapshot', async () => {
  for (const kind of kinds) for (const view of ['offline', 'live', 'invalid']) for (const ok of [true, false]) {
    const slow = deferred(), ui = setup(() => slow.promise); ui.ready(kind); const pending = ui.api[kind.method]();
    if (view === 'invalid') ui.api.rejectSnapshot('invalid', {}); else ui[view]();
    const status = ui.api.els[kind.status].textContent, overall = ui.api.els.status.textContent;
    slow.resolve(ok ? response(kind.page(undefined, 'cursor_next')) : { ok: false, status: 503 }); await pending;
    assert.equal(ui.api.state[kind.rows], null, kind.kind + view); assert.equal(ui.api.els[kind.status].textContent, status);
    assert.equal(ui.api.els.status.textContent, overall);
  }
});
test('an older request cannot release a newer request after refreshing the live snapshot', async () => {
  for (const kind of kinds) {
    const older = deferred(), newer = deferred(); let count = 0;
    const ui = setup(() => ++count === 1 ? older.promise : newer.promise); ui.ready(kind);
    const first = ui.api[kind.method](); ui.live(); ui.ready(kind); const second = ui.api[kind.method]();
    older.resolve(response(kind.page(undefined, 'old_cursor'))); await first;
    assert.equal(ui.api.state[kind.loading], true); assert.equal(ui.api.state[kind.rows], null);
    newer.resolve(response(kind.page(undefined, 'new_cursor'))); await second;
    assert.equal(ui.api.state[kind.cursor], 'new_cursor'); assert.equal(ui.api.state[kind.loading], false);
  }
});
test('request and body deadlines preserve the cursor and rows, allow retry, and ignore late data', async () => {
  for (const kind of kinds) for (const phase of ['fetch', 'body']) {
    const slow = deferred(), timers = []; let reading = false, count = 0;
    const ui = setup(() => ++count > 1 ? response(kind.page(undefined, 'next_cursor')) : phase === 'fetch' ? slow.promise
      : { ok: true, json() { reading = true; return slow.promise; } },
    { setTimeout(fn, ms) { assert.equal(ms, 60000); timers.push(fn); return timers.length; }, clearTimeout() {} });
    ui.context.AbortController = undefined; ui.ready(kind); ui.api.state[kind.cursor] = 'original_cursor';
    const rows = ui.api.state[kind.rows] = kind.kind === 'run' ? [run('retained')] : [event(1000)];
    const pending = ui.api[kind.method]();
    for (let i = 0; i < 20 && phase === 'body' && !reading; i++) await new Promise(done => setTimeout(done, 0));
    timers[0](); await pending; assert.equal(ui.api.state[kind.rows], rows); assert.equal(ui.api.state[kind.cursor], 'original_cursor');
    assert.equal(ui.api.state[kind.loading], false); assert.equal(ui.api.els[kind.button].disabled, false);
    assert.match(ui.api.els[kind.status].textContent, /timed out/i); assert.equal(ui.requests.length, 1);
    await ui.api[kind.method](); const currentRows = ui.api.state[kind.rows];
    slow.resolve(phase === 'fetch' ? response(kind.page(undefined, 'late_cursor')) : kind.page(undefined, 'late_cursor'));
    await new Promise(done => setTimeout(done, 0)); assert.equal(ui.api.state[kind.rows], currentRows);
    assert.equal(ui.api.state[kind.cursor], 'next_cursor'); assert.equal(ui.requests.length, 2);
  }
});
test('pending file intent fences pagination before the new snapshot is available', async () => {
  for (const kind of kinds) {
    const slow = deferred(), file = deferred(), ui = setup(() => slow.promise); ui.ready(kind);
    const page = ui.api[kind.method](); const selection = ui.api.loadSelectedFile({ target: { files: [{ name: 'next.json', text: () => file.promise }] } });
    ui.api[kind.update](); assert.equal(ui.api.els[kind.button].disabled, true);
    slow.resolve(response(kind.page(undefined, 'old_cursor'))); await page;
    assert.equal(ui.api.state[kind.rows], null); await ui.api[kind.method](); assert.equal(ui.requests.length, 1);
    file.resolve(JSON.stringify(fixture)); await selection;
  }
});
test('unconfigured mode blocks all pagination and concurrent clicks submit only one read', async () => {
  for (const kind of kinds) {
    const slow = deferred(), ui = setup(() => slow.promise); ui.ready(kind); ui.api.state.liveModeConfigured = false;
    ui.api[kind.update](); assert.equal(ui.api.els[kind.button].disabled, true); await ui.api[kind.method](); assert.equal(ui.requests.length, 0);
    ui.api.state.liveModeConfigured = true; const pending = ui.api[kind.method](); await ui.api[kind.method]();
    assert.equal(ui.requests.length, 1); slow.resolve(response(kind.page())); await pending;
  }
});
test('a run page started before a run action cannot restore pre-action summaries', async () => {
  const slow = deferred(), kind = kinds[0], ui = setup(() => slow.promise); ui.ready(kind);
  const pending = ui.api.loadOlderRuns(); ui.api.state.liveRunActionGeneration++;
  slow.resolve(response(runPage(undefined, 'old_cursor'))); await pending; assert.equal(ui.api.state.liveRunRows, null);
});
test('pagination status never overwrites an unrelated action result', async () => {
  for (const kind of kinds) {
    const ui = setup(async () => response(kind.page())); ui.ready(kind); ui.api.els.status.textContent = 'Action outcome unconfirmed';
    await ui.api[kind.method](); assert.equal(ui.api.els.status.textContent, 'Action outcome unconfirmed');
  }
});
test('non-advancing cursors are rejected without committing rows or losing the retry cursor', async () => {
  for (const kind of kinds) {
    const ui = setup(async () => response(kind.page(undefined, 'same_cursor'))); ui.ready(kind); ui.api.state[kind.cursor] = 'same_cursor';
    await ui.api[kind.method](); assert.equal(ui.api.state[kind.rows], null); assert.equal(ui.api.state[kind.cursor], 'same_cursor');
    assert.match(ui.api.els[kind.status].textContent, /unavailable/i);
  }
});
test('the 500-row browser limit stops further reads instead of silently discarding older pages', async () => {
  for (const kind of kinds) {
    const rows = Array.from({ length: 499 }, (_, i) => kind.kind === 'run' ? run('retained_' + i) : event(1000 + i));
    const next = Array.from({ length: 100 }, (_, i) => kind.kind === 'run' ? run('next_' + i) : event(500 + i));
    const ui = setup(async () => response(kind.page(next, 'more_cursor'))); ui.ready(kind); ui.api.state[kind.rows] = rows;
    await ui.api[kind.method](); assert.equal(ui.api.state[kind.rows].length, 500);
    assert.equal(ui.api.els[kind.button].disabled, true); assert.match(ui.api.els[kind.status].textContent, /browser limit/i);
    await ui.api[kind.method](); assert.equal(ui.requests.length, 1);
  }
});
test('unsafe cursors and changed filters are refused without exposing response contents', async () => {
  for (const kind of kinds) for (const mismatch of ['cursor', 'filter', 'schema']) {
    const payload = kind.page(undefined, 'next_cursor');
    if (mismatch === 'cursor') payload.window.next_cursor = 'private-value/unsafe';
    if (mismatch === 'filter') payload.filters.workflow_id = 'private-workflow';
    if (mismatch === 'schema') payload.schema_version = 'private-schema';
    const ui = setup(async () => response(payload)); ui.ready(kind); await ui.api[kind.method]();
    assert.equal(ui.api.state[kind.rows], null); assert.doesNotMatch(ui.api.els[kind.status].textContent, /private-/);
  }
});
test('real SQLite service projections are accepted through the actual console module', async () => {
  const code = `import json, tempfile\nfrom pathlib import Path\nfrom skill2workflow.control_plane import LocalControlPlane\nfrom skill2workflow.dashboard import build_run_page_from_control, build_audit_event_page_from_control\nwith tempfile.TemporaryDirectory() as tmp:\n c=LocalControlPlane(Path(tmp), storage='sqlite')\n w=json.loads(Path('examples/workflows/approval-flow.workflow.json').read_text())\n c.publish_workflow(w)\n c.run_published_workflow(w['workflow']['id'], w['workflow']['version'])\n print(json.dumps({'run':build_run_page_from_control(c,max_items=100),'audit':build_audit_event_page_from_control(c,max_items=100)}))`;
  const pages = JSON.parse(execFileSync('python3', ['-c', code], { cwd: root, env: { ...process.env, PYTHONPATH: path.join(root, 'src') }, encoding: 'utf8', timeout: 10000 }));
  for (const kind of kinds) {
    const ui = setup(async () => response(pages[kind.kind])); ui.ready(kind); await ui.api[kind.method]();
    assert.ok(ui.api.state[kind.rows]); assert.equal(ui.api.state[kind.more], false);
    assert.equal(ui.api.els[kind.button].disabled, true);
  }
});
test('a timed-out snapshot file selection restores paging controls for the retained live view', async () => {
  for (const kind of kinds) {
    const file = deferred(), timers = [], ui = setup(async () => response(kind.page()),
      { setTimeout(fn) { timers.push(fn); return timers.length; }, clearTimeout() {} });
    ui.ready(kind); const snapshot = ui.api.state.snapshot;
    const pending = ui.api.loadSelectedFile({ target: { files: [{ name: 'slow.json', text: () => file.promise }] } });
    assert.equal(ui.api.els[kind.button].disabled, true); timers[0](); await pending;
    assert.equal(ui.api.state.snapshot, snapshot); assert.equal(ui.api.state.snapshotChoicePending, false);
    assert.equal(ui.api.els[kind.button].disabled, false); await ui.api[kind.method](); assert.equal(ui.requests.length, 1);
    file.resolve(JSON.stringify(fixture)); await new Promise(done => setTimeout(done, 0)); assert.equal(ui.api.state.snapshot, snapshot);
  }
});
test('service-generated long run cursors are accepted and forwarded unchanged for the next page', async () => {
  const code = `from skill2workflow.dashboard import _encode_run_page_cursor\nprint(_encode_run_page_cursor({'updated_at':'2026-10-28T00:00:00+00:00','run_id':'run_'+'x'*124}))`;
  const cursor = execFileSync('python3', ['-c', code], { cwd: root, env: { ...process.env, PYTHONPATH: path.join(root, 'src') }, encoding: 'utf8', timeout: 10000 }).trim();
  assert.ok(cursor.length > 128 && cursor.length <= 512);
  let count = 0; const ui = setup(async () => response(++count === 1 ? runPage(undefined, cursor) : runPage([run('last')])));
  ui.ready(kinds[0]); await ui.api.loadOlderRuns(); assert.equal(ui.api.state.liveRunPageCursor, cursor);
  await ui.api.loadOlderRuns(); assert.equal(ui.requests[1].url, '/api/v1/run-page?cursor=' + cursor);
  assert.equal(ui.api.state.liveRunPageHasMore, false);
});
test('run cursor bounds match the service while audit cursor bounds remain independent', async () => {
  for (const length of [128, 129, 512, 513]) for (const kind of kinds) {
    const cursor = 'a'.repeat(length), ui = setup(async () => response(kind.page(undefined, cursor)));
    ui.ready(kind); await ui.api[kind.method]();
    const accepted = length <= (kind.kind === 'run' ? 512 : 128);
    assert.equal(ui.api.state[kind.cursor], accepted ? cursor : '', kind.kind + length);
    assert.equal(Boolean(ui.api.state[kind.rows]), accepted);
  }
});
