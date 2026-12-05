const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const file = process.env.S2W_INPUT_REVIEW_MODULE || path.join(__dirname, '../web/input-review.js');

class Element {
  constructor() { this.children = []; this.textContent = ''; this.value = ''; this.disabled = false; this.hidden = false; this.open = false; this.dataset = {}; this.events = {}; }
  appendChild(child) { this.children.push(child); return child; }
  replaceChildren(...children) { this.children = children; this.textContent = ''; }
  addEventListener(name, callback) { this.events[name] = callback; }
  setAttribute(name, value) { this[name] = value; }
  dispatch(name) { if (this.events[name]) return this.events[name](); }
  focus() { this.focused = true; }
  set innerHTML(value) { throw new Error('Input review must not interpret markup'); }
}
function text(element) { return [element.textContent, ...element.children.map(text)].join(' '); }
function draft() {
  return { workflow: { id: 'workflow_review', version: '0.1.0', status: 'draft' },
    input_schema: { type: 'object', properties: { id: { type: 'string', minLength: 1 }, nested: { type: 'object' } }, required: ['id'], additionalProperties: false },
    nodes: [{ id: 'submit', title: 'Submit', connector: { request: { input_mapping: [{ from: '/input/id', to: '/body/id' }] } } }] };
}
function report(workflow, ready = true) {
  return { schema_version: 'skill2workflow-workflow-preflight-0.1.0', workflow: workflow.workflow, ready,
    input: { status: 'valid', error_code: null, error_path: null }, summary: { node_count: 1, connector_node_count: 1,
      side_effecting_node_count: 1, mapping_count: 1, blocked_node_count: ready ? 0 : 1, issue_count: ready ? 0 : 1 },
    nodes: [{}], issues: ready ? [] : [{ code: 'required_mapping_input_missing', severity: 'error', node_id: 'submit', path: ['connector', 'request', 'input_mapping', 0, 'from'] }],
    safety: { side_effect_free: true, connector_calls: false, credentials_resolved: false, raw_values_included: false } };
}
function response(payload, status = 200) {
  const bytes = new TextEncoder().encode(JSON.stringify(payload));
  return { ok: status >= 200 && status < 300, status,
    headers: { get: () => String(bytes.length) }, body: new ReadableStream({ start(c) { c.enqueue(bytes); c.close(); } }) };
}
const mappingMedia = 'application/vnd.skill2workflow.draft-mapping-review.v1+json';
test('checked mapping ordinals point to the right declaration; old servers keep their bare report', async () => {
  const calls = [], {context,elements,review} = setup(undefined, undefined, {
    requestNavigator: () => (...args) => {calls.push(args); return true;},
  });
  const node = context.workflow.nodes[0];
  Object.assign(node, {type:'tool_call', metadata:{source:{kind:'ordered_step',line:8}}, connector:{id:'http_assert',
    request:{url:'https://example.invalid',input_mapping:[
      {from:'/input/id',to:'/body/id'}, {from:'/input/private-field',to:'/query/private-target'}]}}});
  const r = report(context.workflow,false);
  r.schema_version='skill2workflow-workflow-preflight-0.2.0';
  r.issues=[{code:'http_query_value_invalid',severity:'error',node_id:node.id,path:['connector','request','input_mapping']}];
  let indices = [1], negotiated = true, requests = 0;
  context.mockPost = async (_url, opts) => {
    requests++;
    assert.ok(opts.headers.Accept.includes(mappingMedia));
    const res = response(negotiated ? {report:r,mapping_indices:indices} : r);
    const get = res.headers.get;
    res.headers.get = key => key === 'Content-Type' ? (negotiated ? mappingMedia : 'application/json') : get(key);
    return res;
  };
  elements.httpChecks.checked = true; elements.input.value = '{"private-field":{}}';
  await review.check();
  assert.equal(elements.status.dataset.state,'blocked');
  const [reason,button] = elements.issues.children[0].children;
  assert.match(reason.textContent,/\/nodes\/0\/connector\/request\/input_mapping\/1\/from \(recorded Skill line 8\)/);
  assert.doesNotMatch(reason.textContent,/private-/);
  button.dispatch('click'); assert.deepEqual(calls,[[node.id,'http_query_value_invalid',1]]);
  assert.equal(requests,1);
  elements.input.value='{}'; button.dispatch('click'); assert.equal(calls.length,1);
  assert.equal(elements.status.dataset.state,'unchecked');
  for (indices of [[], [null], [0], [true], [2], ['private-canary']]) {
    await review.check(); assert.equal(elements.status.dataset.state,'error');
    assert.equal(elements.issues.children.length,0);
  }
  negotiated=false; await review.check();
  assert.equal(elements.status.dataset.state,'blocked');
  assert.doesNotMatch(text(elements.issues),/Source field:|Inspect:|private-/);
});
test('mapping review distinguishes a source field, literal body, aggregate request and non-HTTP connector', async () => {
  const calls = [], {context,elements,review} = setup(undefined, undefined, {
    requestNavigator: () => (...args) => { calls.push(args); return true; },
  });
  const node = context.workflow.nodes[0], entries = [
    {from:'/input/items/0/a~1b',to:'/query/item'}, {from:'/input/obj',to:'/body/parent/name'}];
  Object.assign(node,{type:'tool_call',connector:{id:'http',request:{input_mapping:entries}}});
  context.workflow.input_schema.properties.items = {type:'array',items:{type:'object',properties:{'a/b':{type:'array'}}}};
  const r = report(context.workflow,false), issue = r.issues[0];
  r.schema_version = 'skill2workflow-workflow-preflight-0.2.0';
  let index;
  context.mockPost = async () => {
    const res = response({report:r,mapping_indices:[index]}), get = res.headers.get;
    res.headers.get = key => key === 'Content-Type' ? mappingMedia : get(key);
    return res;
  };
  elements.httpChecks.checked = true;
  for (const [code,at,pointer] of [
    ['http_query_value_invalid',0,'/input_mapping/0/from'],
    ['http_body_parent_invalid',1,'/input_mapping/1/to'],
    ['http_body_parent_invalid',null,'/body'],
    ['http_body_too_large',null,''], ['http_url_too_large',null,''],
  ]) {
    node.connector.request.body = code === 'http_body_parent_invalid' && at === null ? [] : {};
    issue.code = code; issue.path = ['connector','request','input_mapping']; index = at;
    await review.check(); assert.equal(elements.status.dataset.state,'blocked');
    const [reason,button] = elements.issues.children[0].children;
    assert.ok(reason.textContent.includes('Source field: /nodes/0/connector/request' + pointer + '.'));
    if (code === 'http_query_value_invalid') assert.match(reason.textContent,/schema requires an array/);
    button.dispatch('click'); assert.deepEqual(calls.at(-1),[node.id,code,at]);
  }
  index = 0; await review.check();
  assert.equal(elements.status.dataset.state,'error'); // No single ordinal for a combined URL limit.
  node.connector.id='custom'; index=null; issue.code='required_mapping_input_missing';
  issue.path=['connector','request','input_mapping',1,'from'];
  await review.check(); assert.equal(elements.status.dataset.state,'blocked');
  assert.match(text(elements.issues), /Missing required mapping source/);
  assert.doesNotMatch(text(elements.issues), /Inspect:|Source field:/);
});
function invalid(workflow, code, errorPath) {
  const result = report(workflow, false);
  result.input = { status: 'invalid', error_code: code, error_path: errorPath };
  result.issues = [{ code: 'input_invalid', severity: 'error', node_id: null, path: errorPath }];
  return result;
}
function setup(fetcher, clock={setTimeout,clearTimeout}, reviewOptions={}) {
  const elements = Object.fromEntries(['panel', 'summary', 'fields', 'schema', 'schemaDetails', 'input', 'file', 'loadFile', 'httpChecks', 'requests', 'check', 'clear', 'status', 'issues'].map(key => [key, new Element()]));
  const context = { window: {}, document: { createElement: () => new Element() }, TextEncoder, TextDecoder,
    AbortController, setTimeout:clock.setTimeout, clearTimeout:clock.clearTimeout,
    mockPost: fetcher || (async () => response(report(context.workflow))), workflow: draft() };
  context.fetch = (url, options) => context.mockPost(url, options);
  vm.createContext(context);
  require('./load_editor_json.js')(context);
  require('./load_editor_helper.cjs')(context);
  vm.runInContext(fs.existsSync(file) ? fs.readFileSync(file, 'utf8') : '', context);
  assert.equal(typeof context.window.skill2workflowInputReview?.create, 'function', 'Actual input-review module must exist');
  const review = context.window.skill2workflowInputReview.create({ elements, getWorkflow: () => context.workflow, ...reviewOptions });
  review.reset(context.workflow);
  return { context, elements, review };
}

function chooseInput(ui, file) {
  const picker = ui.elements.file;
  picker.files = file ? [file] : [];
  picker.value = file ? 'private-file-canary.json' : '';
  return picker.dispatch('change');
}

function fileReader(ui, read = blob => blob.arrayBuffer()) {
  // FileReader is a browser API, not a Node runtime dependency.
  ui.context.FileReader = class {
    readAsArrayBuffer(blob) { read(blob).then(value => {
      this.result = value; this.onload?.(); this.onloadend?.();
    }, () => { this.onerror?.(); this.onloadend?.(); }); }
    abort() { this.onabort?.(); this.onloadend?.(); }
  };
}

test('load input file stages only a complete UTF-8 object, preserving previous text on refusal', async () => {
  let posts = 0, reads = 0;
  const ui = setup(async () => { posts++; return response(report(ui.context.workflow)); });
  fileReader(ui, blob => { reads++; return blob.arrayBuffer(); });
  const {elements:e,review} = ui, raw = '{"id":"💚","amount":1' + '0'.repeat(309) + '}';
  e.input.value = '{"existing":true}';
  await chooseInput(ui, new Blob([raw]));
  assert.equal(e.input.value,raw); assert.equal(e.file.value,''); assert.equal(posts,0);
  assert.equal(e.status.dataset.state,'unchecked'); assert.match(e.status.textContent,/loaded.*not checked/i);
  await review.check(); assert.equal(posts,1);
  for (const [blob,reason] of [
    [new Blob(['']),/contain.*object/i], [new Blob([' \r\n']),/contain.*object/i],
    [new Blob(['{}x']),/valid JSON/i], [new Blob(['[]']),/JSON object/i],
    [new Blob(['{"q":1,\n"q":2}']),/repeated field.*line 2 of the selected file/i],
    [new Blob([Uint8Array.of(0xc3,0x28)]),/UTF-8/i], [new Blob(['\ufeff{}']),/JSON|BOM/i],
    [new Blob([' '.repeat(1048577)]),/1 MiB/i],
  ]) {
    const before = reads; await chooseInput(ui,blob);
    assert.equal(e.input.value,raw); assert.equal(e.status.dataset.state,'error');
    assert.match(e.status.textContent,reason); assert.match(e.status.textContent,/kept/i);
    assert.doesNotMatch(e.status.textContent,/private-file-canary|existing|💚/);
    assert.equal(e.issues.children.length,0); assert.equal(e.file.value,''); assert.equal(posts,1);
    if (blob.size > 1048576) assert.equal(reads,before);
  }
  const before = e.status.textContent;
  await chooseInput(ui,null); assert.equal(e.status.textContent,before);
  review.reset(null); assert.equal(e.loadFile.disabled,true);
  const held = reads; await chooseInput(ui,new Blob([raw])); assert.equal(reads,held);
  review.reset(ui.context.workflow); assert.equal(e.loadFile.disabled,false);
});

test('an unfinished file read cannot submit old input or overwrite a newer edit, selection or workflow', async () => {
  for (const action of ['type','clear','replace','new file','silent edit','draft edit','mode']) {
    let finish, posts = 0;
    const ui = setup(async () => { posts++; return response(report(ui.context.workflow)); });
    fileReader(ui, () => new Promise(resolve => {finish=resolve;}));
    const {elements:e,review} = ui; e.input.value='{"old":true}';
    const pending=chooseInput(ui,new Blob(['{"late":true}']));
    assert.equal(e.check.disabled,true); assert.equal(e.requests.disabled,true);
    await review.check('requests'); assert.equal(posts,0);
    if (action === 'type' || action === 'silent edit') { e.input.value='{"typed":true}'; if (action==='type') e.input.dispatch('input'); }
    if (action === 'clear') e.clear.dispatch('click');
    if (action === 'replace') review.reset(ui.context.workflow);
    if (action === 'draft edit') review.invalidate();
    if (action === 'mode') e.httpChecks.dispatch('change');
    if (action === 'new file') {fileReader(ui); await chooseInput(ui,new Blob(['{"new":true}']));}
    const kept=e.input.value;
    finish(new TextEncoder().encode('{"late":true}').buffer); await pending;
    assert.equal(e.input.value,kept); assert.equal(e.status.dataset.state,'unchecked',action);
    assert.equal(e.check.disabled,false); assert.equal(e.requests.disabled,false); assert.equal(posts,0);
  }
});

test('a chooser opened for a previous workflow cannot stage its file after replacement', async () => {
  const ui=setup(), e=ui.elements; let opened=0, reads=0;
  e.file.click=()=>{opened++;};
  fileReader(ui, blob=>{reads++;return blob.arrayBuffer();});
  e.loadFile.dispatch('click'); assert.equal(opened,1);
  ui.review.reset(draft()); e.input.value='{"current":true}';
  await chooseInput(ui,new Blob(['{"previous":true}']));
  assert.equal(reads,0); assert.equal(e.input.value,'{"current":true}');
  e.loadFile.dispatch('click'); await chooseInput(ui,new Blob(['{}']));
  assert.equal(reads,1); assert.equal(e.input.value,'{}');
});

test('a local file timeout keeps the old text, releases checks and allows an exact-limit retry', async () => {
  let fire, late, cleared = 0;
  const ui=setup(undefined,{setTimeout(fn,ms){ assert.equal(ms,60000); fire=fn; return 1; },clearTimeout(){cleared++;}});
  fileReader(ui, () => new Promise(resolve => {late=resolve;}));
  ui.elements.input.value='{"current":true}';
  const pending=chooseInput(ui,new Blob(['{}']));
  fire(); await pending; late(new TextEncoder().encode('{}').buffer);
  assert.match(ui.elements.status.textContent,/timed out.*kept/i); assert.equal(cleared,1);
  assert.equal(ui.elements.input.value,'{"current":true}'); assert.equal(ui.elements.check.disabled,false);
  fileReader(ui);
  const limit='{}'.padEnd(1024*1024);
  await chooseInput(ui,new Blob([limit]));
  assert.equal(ui.elements.input.value,limit); assert.equal(ui.elements.status.dataset.state,'unchecked');
  await chooseInput(ui,{size:2,slice(){return new Blob(['{"new":2}']);}});
  assert.match(ui.elements.status.textContent,/changed.*choose it again/i); assert.equal(ui.elements.input.value,limit);
});

test('selecting input retires a running preflight even if its result arrives after the file loads', async () => {
  let release, signal;
  const ui=setup((_url,opts)=>{signal=opts.signal;return new Promise(done=>{release=done;});});
  fileReader(ui); const pending=ui.review.check();
  await new Promise(setImmediate);
  await chooseInput(ui,new Blob(['{"id":"new"}']));
  release(response(report(ui.context.workflow))); await pending;
  assert.equal(signal.aborted,true); assert.equal(ui.elements.status.dataset.state,'unchecked');
  assert.match(ui.elements.status.textContent,/loaded.*not checked/i); assert.equal(ui.elements.input.value,'{"id":"new"}');
});

test('Check HTTP requests uses the current input, reports a missing request and never falls back', async () => {
  const {context, elements, review} = setup();
  const node = context.workflow.nodes[0];
  Object.assign(node, {type:'tool_call', connector:{id:'http'}});
  elements.input.value = '{"id":"example"}';
  let calls = 0, reply = 'blocked';
  context.mockPost = async (_url, options) => {
    calls++;
    const sent = JSON.parse(options.body);
    assert.equal(sent.report_version, '0.3.0'); assert.deepEqual(sent.input, {id:'example'});
    const r = report(context.workflow, reply !== 'blocked');
    r.schema_version = 'skill2workflow-workflow-preflight-' + (reply === 'old' ? '0.2.0' : '0.3.0');
    r.http_requests = [{node_id:node.id, status:reply === 'blocked' ? 'missing_request' : 'configured'}];
    if(reply === 'blocked') r.issues = [{code:'http_request_missing',node_id:node.id,path:['connector','request'],severity:'error'}];
    if(reply === 'incomplete') r.http_requests = [];
    return response(r);
  };
  for(const [kind, state] of [['blocked','blocked'],['configured','ready'],['old','error'],['incomplete','error']]) {
    reply = kind;
    if(kind === 'configured') node.connector.request = {url:'https://example.invalid'};
    await elements.requests.events.click();
    assert.equal(elements.status.dataset.state,state);
    if(kind === 'blocked') assert.match(text(elements.issues), /request.*Submit/i);
    if(kind === 'configured') assert.match(elements.status.textContent, /1 HTTP request.*not contacted/i);
  }
  assert.equal(calls,4);
  review.reset(null); assert.equal(elements.requests.disabled,true);
});

test('a static finding opens its exact node, disambiguates titles and retires stale actions', async () => {
  const calls = [];
  const {context,elements,review} = setup(undefined, undefined, {requestNavigator:() => (...args) => {calls.push(args); return true;}});
  const title = '<same title>';
  context.workflow.nodes = ['first','second'].map(id => ({id,title,type:'tool_call',connector:{id:'http'}}));
  const r = report(context.workflow,false);
  Object.assign(r,{schema_version:'skill2workflow-workflow-preflight-0.3.0',nodes:context.workflow.nodes,
    http_requests:context.workflow.nodes.map(n => ({node_id:n.id,status:'missing_request'})),
    issues:context.workflow.nodes.map(n => ({node_id:n.id,severity:'error',code:'http_request_missing',path:['connector','request']}))});
  Object.assign(r.summary,{node_count:2,issue_count:2,blocked_node_count:2});
  let fetches = 0;
  context.mockPost = async () => { fetches++; return response(r); };
  await review.check('requests');
  const [reason,action] = elements.issues.children[1].children;
  assert.equal(action.type,'button'); assert.equal(action.textContent,'Inspect: <same title> (second)');
  assert.equal(action['aria-describedby'],reason.id); assert.match(reason.textContent,/Configure an HTTP request/);
  action.dispatch('click'); assert.deepEqual(calls,[['second','http_request_missing']]); assert.equal(fetches,1);
  elements.input.value = '{"unannounced":1}'; action.dispatch('click');
  assert.equal(elements.status.dataset.state,'unchecked'); assert.equal(elements.issues.children.length,0);
  assert.equal(elements.requests.focused,true);
  await review.check('requests'); action.dispatch('click');
  assert.equal(calls.length,1); assert.equal(elements.status.dataset.state,'blocked');
});

test('only invalid URL findings use a correction from the checked request, with or without navigation', async () => {
  for (const inspect of [false,true]) {
    const seen = [];
    const {context,elements,review} = setup(undefined, undefined, {
      requestNavigator: () => inspect ? () => true : null,
      requestUrlCorrection: request => {seen.push(request.url); return request.url.startsWith('HTTPS:') ? 'Use a lowercase scheme.' : null;},
    });
    const urls = ['HTTPS://private-target.invalid','https://private-target.invalid/unknown','https://private-target.invalid/metadata'];
    const nodes = context.workflow.nodes = urls.map((url,i) => ({id:'node'+i,title:'Step '+i,type:'tool_call',connector:{id:'http',request:{url}}}));
    const r = report(context.workflow,false);
    Object.assign(r,{schema_version:'skill2workflow-workflow-preflight-0.3.0',nodes,
      http_requests:nodes.map((n,i) => ({node_id:n.id,status:i<2?'invalid_url':'invalid_metadata'})),
      issues:nodes.map((n,i) => ({node_id:n.id,severity:'error',code:i<2?'http_url_invalid':'http_request_metadata_invalid',
        path:i<2?['connector','request','url']:['connector','request']}))});
    Object.assign(r.summary,{node_count:3,connector_node_count:3,issue_count:3,blocked_node_count:3});
    context.mockPost = async () => response(r);
    await review.check('requests');
    assert.equal(elements.status.dataset.state,'blocked');
    assert.deepEqual(seen,urls.slice(0,2));
    const [precise,generic,other] = elements.issues.children.map(text);
    assert.match(precise,/lowercase scheme/); assert.match(generic,/host and port/); assert.match(other,/method and headers/);
    assert.doesNotMatch(text(elements.issues),/private-target/);
  }
});

test('served request review distinguishes a placeholder from a configured draft', async () => {
  if (!process.env.S2W_INPUT_REVIEW_HTTP_REQUESTS) {
    assert.ok(!process.env.S2W_INPUT_REVIEW_MODULE, 'Served-module checks require request reports'); return;
  }
  const entries = JSON.parse(fs.readFileSync(process.env.S2W_INPUT_REVIEW_HTTP_REQUESTS,'utf8'));
  assert.deepEqual(entries.map(entry => entry.report.ready), [false,true]);
  for(const entry of entries) {
    const {context,elements,review} = setup(async () => response(entry.report));
    context.workflow = entry.workflow; review.reset(context.workflow); elements.input.value = JSON.stringify(entry.input);
    await elements.requests.events.click();
    assert.equal(elements.status.dataset.state,entry.report.ready ? 'ready' : 'blocked');
    assert.doesNotMatch(text(elements.issues) + text(elements.status), /private-|https:\/\//);
  }
});

test('detailed reviews distinguish missing mapping sources from unchecked HTTP mapping values', async () => {
  const {context, elements, review} = setup();
  const node = context.workflow.nodes[0];
  Object.assign(node, {type:'tool_call'});
  Object.assign(node.connector, {id:'http'});
  node.connector.request.url = 'https://example.invalid/submit';
  context.workflow.input_schema.required = [];
  const result = report(context.workflow, false);
  result.nodes = [{id:node.id, input_mapping:{status:'blocked', missing_required_count:1}}];
  context.mockPost = async () => response(result);
  await review.check();
  assert.doesNotMatch(elements.status.textContent, /mapping values were not checked/i);
  assert.match(text(elements.issues), /Test input JSON.*top-level field "id"/);
  for (const mode of ['mapping', 'requests']) {
    elements.httpChecks.checked = mode === 'mapping';
    result.schema_version = 'skill2workflow-workflow-preflight-' + (mode === 'mapping' ? '0.2.0' : '0.3.0');
    if (mode === 'requests') result.http_requests = [{node_id:node.id, status:'configured'}];
    await review.check(mode);
    assert.equal(elements.status.dataset.state,'blocked');
    assert.match(elements.status.textContent, /HTTP mapping values were not checked/i);
    assert.match(text(elements.issues), /Missing required mapping source/);
    assert.match(text(elements.issues), /Test input JSON.*top-level field "id"/);
    elements.input.dispatch('input');
    assert.equal(elements.status.dataset.state, 'unchecked');
    assert.doesNotMatch(elements.status.textContent, /mapping values were not checked/i);
  }
});

test('an edit retires a pending request check; changing the draft never leaves a ready result', async () => {
  let finish;
  const {context,elements,review} = setup(() => new Promise(done => {finish = done;}));
  const pending = elements.requests.events.click();
  await new Promise(setImmediate);
  assert.equal(elements.requests.disabled,true);
  elements.input.value = '{"id":"new"}'; elements.input.dispatch('input');
  finish(response({...report(context.workflow),schema_version:'skill2workflow-workflow-preflight-0.3.0',http_requests:[]}));
  await pending;
  assert.equal(elements.status.dataset.state,'unchecked'); assert.equal(elements.requests.disabled,false);
  review.reset(null); assert.equal(elements.requests.disabled,true);
});

test('a capped request report remains blocked even if the input issue falls beyond the report limit', async () => {
  const {context,elements} = setup();
  context.workflow.nodes = Array.from({length:65}, (_,i) => ({id:'n'+i,type:'tool_call',connector:{id:'http'}}));
  const r = invalid(context.workflow, 'input_required', ['input','id']);
  Object.assign(r, {schema_version:'skill2workflow-workflow-preflight-0.3.0',nodes:context.workflow.nodes,
    http_requests:context.workflow.nodes.map(n => ({node_id:n.id,status:'missing_request'})),
    issues:context.workflow.nodes.slice(0,64).map(n => ({node_id:n.id,severity:'error',code:'http_request_missing',path:['connector','request']}))});
  Object.assign(r.summary,{node_count:65,blocked_node_count:65,issue_count:64});
  context.mockPost = async () => response(r);
  await elements.requests.events.click();
  assert.equal(elements.status.dataset.state,'blocked'); assert.equal(elements.issues.children.length,65);
  assert.match(text(elements.issues.children.at(-1)), /limit reached/);
  assert.doesNotMatch(elements.status.textContent, /mapping values were not checked/i); // no mappings
  const last = context.workflow.nodes[64];
  last.connector.request = {url:'https://example.invalid/submit', input_mapping:[{from:'/input/id', to:'/query/id'}]};
  r.http_requests[64].status = 'configured';
  r.nodes = r.nodes.map(n => ({id:n.id, input_mapping:{missing_required_count:n === last ? 1 : 0}}));
  for (const status of ['invalid', 'valid']) {
    if (status === 'valid') r.input = {status, error_code:null, error_path:null};
    await elements.requests.events.click();
    assert.equal(elements.status.dataset.state, 'blocked');
    assert.match(elements.status.textContent, /HTTP mapping values were not checked/i);
  }
  r.http_requests[0].status = 'configured';
  await elements.requests.events.click(); assert.equal(elements.status.dataset.state,'error');
});

test('input summary distinguishes a single declared field from zero or multiple fields', () => {
  const { context, elements, review } = setup();
  for (const [names, label] of [[[], '0 fields'], [['case_id'], '1 field'], [['id', 'title'], '2 fields']]) {
    context.workflow.input_schema.properties = Object.fromEntries(names.map(name => [name, {type:'string'}]));
    context.workflow.input_schema.required = names;
    review.reset(context.workflow);
    assert.equal(elements.summary.textContent, label + ' · ' + names.length + ' required');
  }
});

test('contract review exposes types and required fields without changing the DSL', () => {
  const { context, elements, review } = setup();
  context.workflow.input_schema.properties['<img onerror=alert(1)>'] = { type: 'string', enum: ['</textarea><script>x</script>'] };
  const before = JSON.stringify(context.workflow);
  review.reset(context.workflow);
  assert.match(text(elements.fields), /id.*string.*Required/);
  assert.match(text(elements.fields), /nested.*object.*Optional/);
  assert.ok(text(elements.fields).includes('<img'));
  assert.equal(JSON.stringify(JSON.parse(elements.schema.value)), JSON.stringify(context.workflow.input_schema));
  assert.equal(elements.panel.open, true);
  assert.equal(JSON.stringify(context.workflow), before);
});

test('HTTP detail option is explicit, defaults off and resets with the document', () => {
  const {context, elements, review} = setup();
  const html = fs.readFileSync(process.env.S2W_EDITOR_INDEX || path.join(__dirname, '../web/index.html'), 'utf8');
  assert.match(html, /type="checkbox"[^>]*id="check-http-mappings"/);
  assert.match(html, /Also check HTTP mapping details/);
  assert.equal(elements.httpChecks.checked, false);
  elements.httpChecks.checked = true;
  review.reset(null);
  assert.equal(elements.httpChecks.checked, false);
  assert.equal(elements.httpChecks.disabled, true);
  review.reset(context.workflow);
  assert.equal(elements.httpChecks.disabled, false);
});

test('detailed mapping reports explain fixed runtime failures without showing input values', async () => {
  const reasons = {http_query_value_invalid: /string, number, or boolean/, http_body_parent_invalid: /object.*body/i,
    http_url_too_large: /URL.*16,384/, http_body_too_large: /body.*1 MiB/, http_mapping_invalid: /Review.*HTTP.*mapping/i};
  for (const [code, message] of Object.entries(reasons)) {
    let request;
    const {context, elements, review} = setup(async (_url, options) => {
      request = options;
      const result = report(context.workflow, false);
      result.schema_version = 'skill2workflow-workflow-preflight-0.2.0';
      result.issues = [{code, severity:'error', node_id:'submit', path:['connector','request','input_mapping']}];
      return response(result);
    });
    Object.assign(context.workflow.nodes[0], {type:'tool_call'});
    context.workflow.nodes[0].connector.id = 'http';
    elements.httpChecks.checked = true;
    elements.input.value = '{"private-key-canary":"private-value-canary","large":9007199254740993}';
    const before = JSON.stringify(context.workflow);
    await review.check();
    assert.equal(JSON.parse(request.body).report_version, '0.2.0');
    assert.ok(request.body.includes('9007199254740993'));
    assert.equal(elements.status.dataset.state, 'blocked', code);
    assert.match(text(elements.issues), message);
    assert.match(text(elements.issues), /Submit/);
    assert.doesNotMatch(elements.status.textContent, /mapping values were not checked/i);
    assert.doesNotMatch(text(elements.issues) + text(elements.status), /private-/);
    assert.equal(JSON.stringify(context.workflow), before);
  }
});

test('detailed success is version-bound and never silently falls back to the default report', async () => {
  for (const version of ['skill2workflow-workflow-preflight-0.1.0', 'skill2workflow-workflow-preflight-0.2.0']) {
    const {context, elements, review} = setup(async () => response({...report(context.workflow), schema_version:version}));
    elements.httpChecks.checked = true;
    await review.check();
    assert.equal(elements.status.dataset.state, version.endsWith('0.2.0') ? 'ready' : 'error');
    if (version.endsWith('0.2.0')) assert.match(elements.status.textContent, /HTTP mapping.*pass/);
    else assert.match(elements.status.textContent, /No readiness result/);
  }
});

test('changing the detail option invalidates a pending or completed check', async () => {
  let resolve;
  const {context, elements, review} = setup(() => new Promise(done => {resolve=done;}));
  const pending = review.check();
  await new Promise(setImmediate);
  elements.httpChecks.checked = true; elements.httpChecks.dispatch('change');
  resolve(response(report(context.workflow)));
  await pending;
  assert.equal(elements.status.dataset.state, 'unchecked');
  assert.equal(elements.check.disabled, false);
  context.mockPost = async () => response({...report(context.workflow), schema_version:'skill2workflow-workflow-preflight-0.2.0'});
  await review.check(); assert.equal(elements.status.dataset.state, 'ready');
  elements.httpChecks.checked = false; elements.httpChecks.dispatch('change');
  assert.equal(elements.status.dataset.state, 'unchecked');
});

test('unannounced detail changes and old helper refusals never become ready', async () => {
  let resolve;
  const {context, elements, review} = setup(() => new Promise(done => {resolve=done;}));
  const pending = review.check(); await new Promise(setImmediate); elements.httpChecks.checked = true;
  resolve(response(report(context.workflow))); await pending;
  assert.equal(elements.status.dataset.state, 'unchecked');
  let requests = 0;
  context.mockPost = async () => { requests++; return response({error:'private-provider-canary'}, 400); };
  await review.check();
  assert.equal(requests, 1);
  assert.equal(elements.status.dataset.state, 'error');
  assert.match(elements.status.textContent, /up-to-date.*ui.*--http-mapping-checks/);
  assert.doesNotMatch(text(elements.status), /private-/);
});

test('served module consumes actual detailed HTTP reports and corrected success', async () => {
  if (!process.env.S2W_INPUT_REVIEW_HTTP_MAPPINGS) {
    assert.ok(!process.env.S2W_INPUT_REVIEW_MODULE, 'Served-module checks require detailed reports'); return;
  }
  const entries = JSON.parse(fs.readFileSync(process.env.S2W_INPUT_REVIEW_HTTP_MAPPINGS, 'utf8'));
  assert.equal(entries.length, 6);
  for (const entry of entries) {
    const {context, elements, review} = setup(async () => response(entry.report));
    context.workflow = entry.workflow; review.reset(context.workflow); elements.httpChecks.checked = true;
    elements.input.value = JSON.stringify(entry.input);
    const before = JSON.stringify(context.workflow); await review.check();
    assert.equal(elements.status.dataset.state, entry.ready ? 'ready' : 'blocked');
    assert.doesNotMatch(text(elements.status) + text(elements.issues), /private-(?:value|key)-canary/);
    assert.equal(JSON.stringify(context.workflow), before);
    if (entry.code) assert.ok(text(elements.issues).trim());
  }
});

test('detailed unknown-property guidance uses only the declared parent path', async () => {
  const {context, elements, review} = setup(async () => response({
    ...invalid(context.workflow, 'input_unknown_property', ['input']), schema_version:'skill2workflow-workflow-preflight-0.2.0',
  }));
  elements.httpChecks.checked = true;
  await review.check();
  assert.match(text(elements.issues), /Remove undeclared fields from the input object/);
});

test('detailed issues with unknown nodes, paths or codes fail closed', async () => {
  for (const change of [{node_id:'private-node-canary'}, {path:['private-path-canary']}, {code:'private_code_canary'}]) {
    const {context, elements, review} = setup(async () => {
      const result = report(context.workflow, false);
      result.schema_version = 'skill2workflow-workflow-preflight-0.2.0';
      result.issues = [{code:'http_body_parent_invalid', severity:'error', node_id:'submit', path:['connector','request','input_mapping'], ...change}];
      return response(result);
    });
    Object.assign(context.workflow.nodes[0], {type:'tool_call'}); context.workflow.nodes[0].connector.id='http';
    elements.httpChecks.checked = true;
    await review.check();
    assert.equal(elements.status.dataset.state, 'error');
    assert.doesNotMatch(text(elements.issues) + text(elements.status), /private-/);
  }
});

test('new documents clear ephemeral input and graph-only/absent schema states are honest', () => {
  const { context, elements, review } = setup();
  elements.input.value = 'private-value';
  review.reset(null);
  assert.equal(elements.input.value, '');
  assert.equal(elements.check.disabled, true);
  assert.match(elements.status.textContent, /source DSL/i);
  const open = draft(); delete open.input_schema;
  context.workflow = open; review.reset(open);
  assert.equal(elements.check.disabled, false);
  assert.match(text(elements.fields), /No declared input schema/);
  assert.match(text(elements.fields), /mappings/);
});

test('static preview sends no draft or test input for either preflight', async () => {
  const {context, elements, review} = setup();
  const requests = [];
  context.fetch = async (url, options) => {
    requests.push([url, options.method, options.body]);
    return {status: 200, headers: new Headers()};
  };
  elements.input.value = '{"id":"private-input-canary"}';
  for (const detailed of [false, true]) {
    await review.check(detailed);
    assert.equal(elements.status.dataset.state, 'unavailable');
  }
  assert.deepEqual(requests, Array(2).fill(['/web/index.html', 'HEAD', undefined]));
});

test('checking uses exact raw JSON numbers and never mixes test input into source', async () => {
  let observed;
  const { context, elements, review } = setup(async (url, options) => { observed = { url, options }; return response(report(context.workflow)); });
  const before = JSON.stringify(context.workflow);
  elements.input.value = '{"id":"private-input-canary","large":9007199254740993}';
  await review.check();
  assert.equal(observed.url, '/api/v1/draft-input-preflights');
  assert.ok(observed.options.body.includes('9007199254740993'));
  assert.equal(elements.status.dataset.state, 'ready');
  assert.match(elements.status.textContent, /Input ready/);
  assert.ok(!text(elements.status).includes('private-input-canary'));
  assert.equal(JSON.stringify(context.workflow), before);
});

test('blocked mappings name the top-level test input field and node, not submitted values', async () => {
  const { context, elements, review } = setup(async () => response(report(context.workflow, false)));
  elements.input.value = '{"private":"input-value-canary"}';
  await review.check();
  assert.equal(elements.status.dataset.state, 'blocked');
  assert.match(text(elements.issues), /Test input JSON.*top-level field "id"/);
  assert.doesNotMatch(text(elements.issues), /\/input\/id/);
  assert.match(text(elements.issues), /Submit/);
  assert.ok(!text(elements.issues).includes('input-value-canary'));
});

test('mapping corrections use input-relative paths without relying on an input schema', async () => {
  for (const [from, expected] of [
    ['/input/customer_id', 'top-level field "customer_id"'],
    ['/input/a~1b~0c', 'top-level field "a/b~c"'],
    ['/input/input', 'top-level field "input"'],
    ['/input/input/items/0/a~1b~0c', 'at "/input/items/0/a~1b~0c"'],
    ['/input/items//name', 'at "/items//name"'],
    ['/input/rows/old~key', 'at "/rows/old~0key"'],
  ]) {
    const {context, elements, review} = setup(async () => response(report(context.workflow, false)));
    delete context.workflow.input_schema;
    context.workflow.nodes[0].connector.request.input_mapping[0].from = from;
    review.reset(context.workflow);
    elements.input.value = '{"input":{"private-test-key":"private-test-value"}}';
    const before = JSON.stringify(context.workflow);
    await review.check();
    assert.equal(elements.status.dataset.state, 'blocked');
    assert.ok(text(elements.issues).includes(expected), from);
    assert.doesNotMatch(text(elements.issues), /private-test/);
    assert.equal(JSON.stringify(context.workflow), before);
    elements.input.dispatch('input');
    assert.equal(elements.issues.children.length, 0);
  }
});

test('unbound mapping issues do not present remote paths or unrelated fields as corrections', async () => {
  for (const change of [
    (issue) => { issue.node_id = 'private-remote-node'; },
    (issue) => { issue.path[0] = 'private-remote-key'; },
    (issue) => { issue.path[3] = '0'; },
    (issue) => { issue.path.push('private-remote-key'); },
    (issue, entry) => { entry.required = false; },
  ]) {
    const {context, elements, review} = setup();
    const entry = context.workflow.nodes[0].connector.request.input_mapping[0];
    entry.from = '/input/unrelated-key';
    const result = report(context.workflow, false);
    change(result.issues[0], entry);
    context.mockPost = async () => response(result);
    await review.check();
    assert.equal(elements.status.dataset.state, 'blocked');
    assert.doesNotMatch(text(elements.issues), /private-remote|unrelated-key|top-level field/);
    assert.match(text(elements.issues), /[Rr]eview.*mapping/);
  }
});

test('array mapping reports do not expose input values or change the draft', async () => {
  for(const ready of [false,true]){
    const {context,elements,review}=setup(async()=>response(report(context.workflow,ready)));
    context.workflow.nodes[0].connector.request.input_mapping[0].from='/input/items/²';
    const before=JSON.stringify(context.workflow);elements.input.value='{"items":["private-value-canary"]}';
    await review.check();assert.equal(elements.status.dataset.state,ready?'ready':'blocked');
    if(!ready)assert.match(text(elements.issues),/at "\/items\/²"/);
    assert.doesNotMatch(text(elements.issues)+text(elements.status),/private-value-canary/);
    assert.equal(JSON.stringify(context.workflow),before);
  }
});

test('served module consumes actual array mapping reports',async()=>{
  if(!process.env.S2W_INPUT_REVIEW_MAPPINGS){assert.ok(!process.env.S2W_INPUT_REVIEW_MODULE,'Served-module tests require real array mapping reports');return;}
  const cases=JSON.parse(fs.readFileSync(process.env.S2W_INPUT_REVIEW_MAPPINGS,'utf8'));
  assert.equal(cases.length,4);
  for(const entry of cases){
    const {context,elements,review}=setup(async()=>response(entry.report));
    context.workflow=entry.workflow;review.reset(context.workflow);
    const before=JSON.stringify(context.workflow);elements.input.value=JSON.stringify(entry.input);
    await review.check();assert.equal(elements.status.dataset.state,entry.ready?'ready':'blocked');
    if(!entry.ready){
      const source = entry.workflow.nodes.find(n => n.connector?.id === 'http').connector.request.input_mapping[0].from;
      assert.match(text(elements.issues), source.endsWith('/²') ? /at "\/items\/²"/ : /Review the source of mapping #1/);
      assert.doesNotMatch(text(elements.issues), /9{50}/);
    }
    assert.doesNotMatch(text(elements.issues)+text(elements.status),/private-array-input-canary/);
    assert.equal(JSON.stringify(context.workflow),before);
  }
});

test('schema failures explain each existing reason using declared contract evidence', async () => {
  const cases = [
    ['input_required', ['input', 'id'], /Add required field "\/id"/],
    ['input_type', ['input', 'id'], /Use a JSON string.*"\/id"/],
    ['input_enum', ['input', 'id'], /not allowed.*Full input schema/],
    ['input_string_too_short', ['input', 'id'], /too short.*at least 1 character/],
    ['input_string_too_long', ['input', 'title'], /too long.*at most 4 characters/],
    ['input_number_too_small', ['input', 'amount'], /too small.*at least 2/],
    ['input_number_too_large', ['input', 'amount'], /too large.*at most 10/],
    ['input_unknown_property', ['input', 'rejected-key-canary'], /Remove undeclared fields from the input object/],
  ];
  for (const [code, errorPath, expected] of cases) {
    const {context, elements, review} = setup(async () => response(invalid(context.workflow, code, errorPath)));
    Object.assign(context.workflow.input_schema.properties, {title: {type:'string', maxLength:4}, amount:{type:'number', minimum:2, maximum:10}});
    context.workflow.input_schema.properties.id.enum = ['private-enum-canary'];
    elements.input.value = '{"id":"rejected-value-canary"}';
    const before = JSON.stringify(context.workflow);
    await review.check();
    assert.equal(elements.status.dataset.state, 'blocked', code);
    assert.match(text(elements.issues), expected, code);
    assert.doesNotMatch(text(elements.issues), /rejected-key-canary|rejected-value-canary|private-enum-canary|input_required/);
    assert.equal(JSON.stringify(context.workflow), before);
  }
});

test('type guidance and nested JSON pointers are precise without wrapping input', async () => {
  for (const type of ['string','integer','number','boolean','object','array','null']) {
    const {context, elements, review} = setup(async () => response(invalid(context.workflow, 'input_type', ['input','rows',0,'a/b~c'])));
    context.workflow.input_schema.properties.rows = {type:'array', items:{type:'object', properties:{'a/b~c':{type}}}};
    await review.check();
    assert.match(text(elements.issues), /"\/rows\/0\/a~1b~0c"/);
    assert.doesNotMatch(text(elements.issues), /\/input\//);
    assert.ok(text(elements.issues).includes({string:'JSON string',integer:'whole number',number:'number',boolean:'true or false',object:'JSON object',array:'JSON array',null:'null'}[type]));
  }
});

test('unrecognized or unsupported diagnostics use a fixed fallback without invented causes', async () => {
  for (const [code, errorPath] of [
    ['future_private_code_canary',['input','id']], ['input_type',['input','unknown-key-canary']],
    ['input_required',['input','nested']], ['input_string_too_long',['input','id']],
    ['input_number_too_small',['input','id']], ['input_enum',['input','nested']],
    ['input_unknown_property',['input','unknown-parent-canary','unknown-key-canary']],
  ]) {
    const {context, elements, review} = setup(async () => response(invalid(context.workflow, code, errorPath)));
    await review.check();
    assert.equal(text(elements.issues).trim(), 'Input does not match the contract. Review Full input schema.');
  }
});

test('unknown input keys stay private at nested declared locations', async () => {
  const {context, elements, review} = setup(async () => response(invalid(context.workflow, 'input_unknown_property', ['input','nested','private-key-canary'])));
  context.workflow.input_schema.properties.nested.additionalProperties = false;
  await review.check();
  assert.match(text(elements.issues), /Remove undeclared fields.*"\/nested"/);
  assert.doesNotMatch(text(elements.issues), /private-key-canary/);
});

test('unsafe bounds and hostile declared names remain safe and literal', async () => {
  const name = '<img>"\n/~';
  let reason = 'input_type', field = name;
  const {context, elements, review} = setup(async () => response(invalid(context.workflow,reason,['input',field])));
  context.workflow.input_schema.properties[name] = {type:'boolean'};
  await review.check();
  assert.ok(text(elements.issues).includes(JSON.stringify('/' + name.replace(/~/g,'~0').replace(/\//g,'~1'))));
  assert.match(text(elements.issues), /true or false/);
  for (const bound of [Infinity, 9007199254740992, 'private-bound-canary']) {
    context.workflow.input_schema.properties.id = {type:'string', maxLength:bound};
    reason = 'input_string_too_long'; field = 'id';
    await review.check();
    assert.match(text(elements.issues), /^ Input does not match the contract\. Review Full input schema\.$/);
  }
});

test('malformed or contradictory reason evidence cannot become a specific rejection', async () => {
  for (const mutate of [
    r => {delete r.input.error_code;}, r => {r.input.error_path=['elsewhere','id'];},
    r => {r.input.error_code='<script>private-code-canary</script>';},
    r => {r.issues[0].path=['input','nested'];}, r => {r.input.status='valid';},
    r => {r.issues[0].node_id='submit';}, r => {r.input.error_path=['input',-1];},
  ]) {
    const {context, elements, review} = setup(async () => {const r=invalid(context.workflow,'input_required',['input','id']); mutate(r); return response(r);});
    await review.check();
    assert.equal(elements.status.dataset.state, 'error');
    assert.equal(elements.issues.children.length, 0);
    assert.doesNotMatch(elements.status.textContent, /private-code-canary/);
  }
});

test('served module explains all real installed backend reasons when qualification fixtures are supplied', async () => {
  if (!process.env.S2W_INPUT_REVIEW_DIAGNOSTICS) return; // Ordinary source suite; installed CI requires this fixture.
  const fixtures = JSON.parse(fs.readFileSync(process.env.S2W_INPUT_REVIEW_DIAGNOSTICS, 'utf8'));
  assert.equal(fixtures.length, 8);
  const expected = [/Add required field/, /JSON string/, /not allowed/, /too short/, /too long/, /too small/, /too large/, /Remove undeclared fields/];
  for (const [index, fixture] of fixtures.entries()) {
    const {context, elements, review} = setup(async () => response(fixture.report));
    context.workflow = fixture.workflow;
    review.reset(context.workflow);
    await review.check();
    assert.equal(elements.status.dataset.state, 'blocked');
    assert.match(text(elements.issues), expected[index]);
    assert.doesNotMatch(text(elements.issues), /private-key-canary|private-smoke-input-canary/);
  }
});

test('input edits and document replacement invalidate pending ready responses', async () => {
  for (const replace of [false, true]) {
    let resolve;
    const { context, elements, review } = setup(() => new Promise(r => { resolve = r; }));
    elements.input.value = '{"id":"old"}';
    const pending = review.check();
    await new Promise(setImmediate);
    assert.equal(elements.status.dataset.state, 'checking');
    if (replace) { context.workflow = draft(); review.reset(context.workflow); }
    else { elements.input.value = '{"id":"new"}'; elements.input.dispatch('input'); }
    resolve(response(report(context.workflow)));
    await pending;
    assert.notEqual(elements.status.dataset.state, 'ready');
    assert.equal(elements.issues.children.length, 0);
    assert.equal(elements.check.disabled, false);
    if (replace) assert.equal(elements.input.value, '');
  }
});

test('a timed-out input check preserves input and never reports readiness',async()=>{
  for(const mode of ['fetch','stream','fetch-404']){
    let fire,signal,release,reading=false,cancelled=false,cleared=false,retry=false;
    const clock={setTimeout(fn,ms){assert.equal(ms,60000);fire=fn;return 1;},clearTimeout(){cleared=true;}};
    const {context,elements,review}=setup(async(_url,options)=>{signal=options.signal;
      if(retry)return response(report(context.workflow));
      if(mode.startsWith('fetch'))return new Promise(done=>{release=done;});
      const r=response(report(context.workflow));r.body=new ReadableStream({start(){},cancel(){cancelled=true;return new Promise(()=>{});}});
      const getReader=r.body.getReader.bind(r.body);r.body.getReader=()=>{reading=true;return getReader();};return r;},clock);
    elements.input.value='{"id":"private-canary"}';const before=JSON.stringify(context.workflow);
    const pending=review.check();for(let i=0;i<30&&(!signal||!fire||mode==='stream'&&!reading);i++)await new Promise(done=>setTimeout(done,0));
    assert.ok(fire);fire();await pending;
    assert.equal(signal.aborted,true);assert.equal(cleared,true);assert.equal(elements.check.disabled,false);
    assert.equal(elements.status.dataset.state,'error');assert.match(elements.status.textContent,/timed out.*retry/i);
    assert.doesNotMatch(elements.status.textContent,/private-canary/i);assert.equal(elements.input.value,'{"id":"private-canary"}');
    assert.equal(JSON.stringify(context.workflow),before);assert.equal(elements.issues.children.length,0);
    if(mode==='stream')assert.equal(cancelled,true);
    if(release){let lateCancelled=false;const late=mode==='fetch-404'?response({},404):response(report(context.workflow));
      late.body=new ReadableStream({start(){},cancel(){lateCancelled=true;}});release(late);
      await new Promise(done=>setTimeout(done,0));assert.equal(lateCancelled,true);assert.equal(elements.status.dataset.state,'error');}
    retry=true;await review.check();assert.equal(elements.status.dataset.state,'ready');
  }
});

test('input edits supersede stalled checks without waiting for timeout or repainting',async()=>{
  let fire,cleared=false;const clock={setTimeout(fn){fire=fn;return 1;},clearTimeout(){cleared=true;}};
  const {elements,review}=setup(()=>new Promise(()=>{}),clock);elements.input.value='{"id":"old"}';
  const pending=review.check();elements.input.value='{"id":"new"}';elements.input.dispatch('input');await pending;
  assert.ok(fire);assert.equal(cleared,true);assert.equal(elements.check.disabled,false);
  assert.equal(elements.status.dataset.state,'unchecked');assert.doesNotMatch(elements.status.textContent,/timed out/i);
});

test('a timeout after an unannounced draft or input change does not claim to check it',async()=>{
  for(const changed of ['draft','input']){
    let fire;const clock={setTimeout(fn){fire=fn;return 1;},clearTimeout(){}};
    const {context,elements,review}=setup(()=>new Promise(()=>{}),clock);const pending=review.check();
    if(changed==='draft')context.workflow.nodes[0].title='Changed';else elements.input.value='{"id":"new"}';
    fire();await pending;assert.equal(elements.status.dataset.state,'unchecked');assert.match(elements.status.textContent,/changed.*again/i);
  }
});

test('canceled input streams are not read further even if cancellation is ignored',async()=>{
  let release,cancelled=false,reads=0;
  const {context,elements,review}=setup(async()=>{const r=response(report(context.workflow));r.headers.get=()=>null;
    r.body={getReader(){return {read(){reads++;return new Promise(done=>{release=()=>done({done:false,value:new TextEncoder().encode('{}')});});},
      cancel(){cancelled=true;return new Promise(()=>{});},releaseLock(){}};}};return r;});
  const pending=review.check();for(let i=0;i<30&&!release;i++)await new Promise(done=>setTimeout(done,0));
  assert.ok(release);elements.input.dispatch('input');await pending;release();await new Promise(done=>setTimeout(done,0));
  assert.equal(cancelled,true);assert.equal(reads,1);assert.equal(elements.status.dataset.state,'unchecked');
});

test('draft edits during a check cannot repaint an earlier ready result', async () => {
  let resolve;
  const { context, elements, review } = setup(() => new Promise(r => { resolve = r; }));
  const old = JSON.parse(JSON.stringify(context.workflow));
  const pending = review.check();
  await new Promise(setImmediate);
  context.workflow.nodes[0].title = 'Changed title';
  resolve(response(report(old)));
  await pending;
  assert.notEqual(elements.status.dataset.state, 'ready');
  assert.match(elements.status.textContent, /changed|again/i);
});

test('a stale static-host response cannot replace unchecked feedback for a newer input', async () => {
  for (const status of [404,405,501]) {
    let resolve;
    const {elements,review} = setup(() => new Promise(done => {resolve=done;}));
    const pending = review.check('requests');
    await new Promise(setImmediate);
    elements.input.value = '{"id":"changed-without-event"}';
    resolve(response({},status)); await pending;
    assert.equal(elements.status.dataset.state,'unchecked',status);
    assert.equal(elements.check.disabled,false); assert.equal(elements.requests.disabled,false);
    assert.doesNotMatch(elements.status.textContent,/Static hosting|changed-without-event/);
  }
});

test('reconciling a late but equivalent edit at response time still retires the old check', async () => {
  let reads = 0, resolve;
  const {context,elements,review} = setup(() => new Promise(done => { resolve=done; }), undefined, {
    getWorkflow() {
      if (++reads === 2) review.invalidate(); // Same serialized DSL, different form revision.
      return context.workflow;
    },
  });
  const pending = review.check();
  await new Promise(setImmediate);
  resolve(response(report(context.workflow))); await pending;
  assert.equal(elements.status.dataset.state,'unchecked');
  assert.equal(elements.check.disabled,false); assert.equal(elements.requests.disabled,false);
});

test('invalid and oversized input never sends a request; clear removes prior results', async () => {
  let calls = 0;
  const { elements, review } = setup(async () => { calls++; throw new Error('unexpected'); });
  for (const value of ['{', '[]', 'null', '{"x":1e309}', '{"x":"' + 'x'.repeat(1048576) + '"}']) {
    elements.input.value = value;
    await review.check();
    assert.equal(elements.status.dataset.state, 'error');
  }
  assert.equal(calls, 0);
  elements.clear.dispatch('click');
  assert.equal(elements.input.value, '');
  assert.equal(elements.issues.children.length, 0);
});

test('all three input checks reject ambiguous text before contacting a helper and keep the exact draft', async () => {
  for (const mode of ['basic','mapping','requests']) {
    let calls = 0;
    const {elements,review} = setup(async () => { calls++; throw new Error('unexpected submission'); });
    elements.httpChecks.checked = mode === 'mapping';
    for (const [raw,reason] of [
      ['[{"id":1}]', /JSON object/i],
      [' \n\u00a0', /valid JSON/i], ['\ufeff', /valid JSON/i],
      ['{\r\n"rows":[{"private-field":2,\r\n"private-\\u0066ield":3}]}', /repeated field.*line 3/i],
      ['{"private-value":"\\ud800"}', /Unicode/i],
      ['{"\\udfff":12}', /Unicode/i], ['{"q":"' + '\ud800' + '"}', /Unicode/i],
      ['{"v":1.9e999}', /finite/i],
    ]) {
      elements.input.value = raw;
      await review.check(mode === 'requests' ? 'requests' : undefined);
      assert.equal(calls,0,mode); assert.equal(elements.status.dataset.state,'error');
      assert.match(elements.status.textContent,reason);
      assert.doesNotMatch(elements.status.textContent,/private-|\\ud800|1\.9e/);
      assert.equal(elements.issues.children.length,0); assert.equal(elements.input.value,raw);
    }
  }
});

test('raw trigger input preserves exact integers, whitespace and Unicode without applying DSL number rules', async () => {
  let sent;
  const {context,elements,review} = setup(async (_url,opts) => {sent = opts.body; return response(report(context.workflow));});
  const digits = '1' + '0'.repeat(309);
  const raw = ' \n{"id":-' + digits + ',"rows":[{"id":"💚"},{"id":"\\ud83d\\udc9a"}],"text":"1e999, {}\\\""}\t';
  elements.input.value = raw; await review.check();
  assert.equal(elements.status.dataset.state,'ready');
  assert.ok(sent.includes(',"input":' + raw + '}')); assert.equal(elements.input.value,raw);
  for (const blank of ['', '\t \r\n']) {
    elements.input.value=blank; await review.check();
    assert.equal(elements.status.dataset.state,'ready'); assert.equal(Object.hasOwn(JSON.parse(sent),'input'),false);
  }
});

test('static hosting, malformed and unsafe responses do not claim validation passed', async () => {
  for (const mode of ['offline', 'unsupported-post', 'method-not-allowed', 'malformed', 'unsafe', 'oversized']) {
    const { context, elements, review } = setup(async () => {
      if (mode === 'offline') return response({}, 404);
      if (mode === 'unsupported-post') return response({}, 501);
      if (mode === 'method-not-allowed') return response({}, 405);
      if (mode === 'oversized') return response({ text: 'x'.repeat(65536) });
      const payload = report(context.workflow);
      if (mode === 'malformed') payload.schema_version = 'wrong';
      if (mode === 'unsafe') payload.safety.connector_calls = true;
      return response(payload);
    });
    await review.check();
    assert.notEqual(elements.status.dataset.state, 'ready');
    if (['offline', 'unsupported-post', 'method-not-allowed'].includes(mode)) {
      assert.equal(elements.status.dataset.state, 'unavailable');
      assert.match(elements.status.textContent, /Static hosting/);
    }
  }
});

test('HTTP review requests 0.3 and shows the location for the selected draft', async () => {
  let submitted;
  const {context, elements} = setup(async (_url, options) => {
    submitted = JSON.parse(options.body);
    const result = report(context.workflow, false);
    result.schema_version = 'skill2workflow-workflow-preflight-0.3.0';
    result.http_requests = [{node_id: 'submit', status: 'missing_request'}];
    result.issues = [{code: 'http_request_missing', severity: 'error', node_id: 'submit', path: ['connector', 'request']}];
    return response(result);
  });
  Object.assign(context.workflow.nodes[0], {type: 'tool_call', connector: {id: 'http'}});
  await elements.requests.events.click();
  assert.equal(submitted.report_version, '0.3.0');
  assert.equal(elements.status.dataset.state, 'blocked');
  assert.match(text(elements.issues), /\/nodes\/0\/connector\/request/);
});

test('oversized preflight reports do not wait for stream cancellation', async () => {
  for (const when of ['header', 'stream', 'reject']) {
    let release, rejectCancel, cancelled = false;
    const cancellation = new Promise((resolve, reject) => { release = resolve; rejectCancel = reject; });
    const result = {ok:true, status:200, headers:{get:()=>when === 'header' ? '65537' : null},
      body:new ReadableStream({start(c){c.enqueue(new Uint8Array(65537));},
        cancel(){cancelled=true;return cancellation;}})};
    const {elements, review} = setup(async () => result);
    const pending=review.check();let timer;
    const completed=await Promise.race([pending.then(()=>true),new Promise(resolve=>{timer=setTimeout(()=>resolve(false),250);})]);
    clearTimeout(timer);
    if(when==='reject')rejectCancel(new Error('private-cancel-canary'));else release();
    await pending;
    assert.equal(cancelled,true,when);assert.equal(completed,true,when);
    assert.equal(elements.status.dataset.state,'error',when);
    assert.doesNotMatch(elements.status.textContent,/private-cancel-canary/);
    assert.equal(elements.check.disabled,false,when);
  }
});
