const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const source = fs.readFileSync(process.env.S2W_EDITOR_TRANSPORT || path.join(__dirname, '../web/editor-helper.js'), 'utf8');
const body = '{"sample":"browser-only-example"}', route = '/api/v1/skill-compiles';
function setup(reply, location = new URL('http://127.0.0.1:4173/web/')) {
  const calls = [], controller = new AbortController();
  const window = {location};
  vm.runInNewContext(source, {window, fetch(url, options) {
    calls.push({url, options});
    if (options.method === 'HEAD') return reply(controller);
    return {status: 200};
  }});
  return {calls, post: () => window.skill2workflowEditorHelper.post(route, {body, signal:controller.signal})};
}
const head = (status, marker) => ({status, headers:{get: key => key.toLowerCase() === 'x-skill2workflow-editor-helpers' ? marker : null}});
test('only an explicitly advertised loopback helper gets a body', async () => {
  for (const [status, marker, result] of [[200, null, null], [200, 'other', null], [404, null, null],
    [405, null, null], [501, null, null], [200, 'local-v1', 200]]) {
    const {calls,post} = setup(() => head(status,marker));
    assert.equal((await post())?.status ?? null, result);
    assert.equal(calls.length, result ? 2 : 1);
    assert.equal(calls[0].url, '/web/index.html');
    assert.equal(calls[0].options.method, 'HEAD'); assert.equal(calls[0].options.body, undefined);
    assert.equal(calls[0].options.headers, undefined);
    for (const {options} of calls) {
      assert.equal(options.redirect, 'error'); assert.equal(options.credentials, 'omit');
      assert.equal(options.mode, 'same-origin'); assert.equal(options.cache, 'no-store');
      assert.equal(options.referrerPolicy, 'no-referrer');
    }
    if (result) { assert.equal(calls[1].url, route); assert.equal(calls[1].options.body, body); }
  }
});
test('recheck before each submission, including after an installed helper is replaced by a static preview', async () => {
  let marker = 'local-v1';
  const {calls,post} = setup(() => head(200,marker));
  assert.equal((await post()).status,200);
  marker = null; assert.equal(await post(),null);
  marker = 'local-v1'; assert.equal((await post()).status,200);
  assert.deepEqual(calls.map(c => c.options.method),['HEAD','POST','HEAD','HEAD','POST']);
});
test('remote and file previews do not probe or post; failed or retired probes never post', async () => {
  for (const origin of ['https://preview.example.invalid/web/', 'file:///tmp/example.html']) {
    const {calls,post} = setup(() => head(200,'local-v1'), new URL(origin));
    assert.equal(await post(),null); assert.equal(calls.length,0);
  }
  for (const reply of [() => head(503,'local-v1'), () => {throw new Error('unavailable');},
    controller => { controller.abort(); return head(200,'local-v1'); }]) {
    const {calls,post} = setup(reply);
    await assert.rejects(post()); assert.deepEqual(calls.map(c => c.options.method),['HEAD']);
  }
});
