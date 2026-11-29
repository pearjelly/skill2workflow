const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const root = path.resolve(__dirname, '..');
const source = fs.readFileSync(process.env.S2W_EDITOR_MODULE || path.join(root, 'web/app.js'), 'utf8');
const html = fs.readFileSync(process.env.S2W_EDITOR_INDEX || path.join(root, 'web/index.html'), 'utf8');
const vendor = fs.readFileSync(process.env.S2W_EDITOR_VENDOR || path.join(root, 'web/vendor/litegraph-0.7.18/litegraph.min.js'), 'utf8');
const fixture = JSON.parse(fs.readFileSync(path.join(root, 'examples/workflows/approval-flow.workflow.json'), 'utf8'));
const clone = value => JSON.parse(JSON.stringify(value));

function setup(missing = true) {
  const elements = new Map(), focused = [];
  class Element {
    constructor(id) { this.id = id; this._value = ''; this.children = []; this.textContent = ''; this.listeners = {}; this.attributes = {}; this.classList = {add() {},remove() {}}; this.clientWidth = 900; this.clientHeight = 600; }
    set value(value) { this._value = value == null ? '' : String(value); }
    get value() { return this._value; }
    appendChild(child) { this.children.push(child); return child; }
    replaceChildren(...children) { this.children = children; }
    set innerHTML(value) { assert.equal(value, ''); this.children = []; }
    setAttribute(name, value) { this.attributes[name] = value; }
    removeAttribute(name) { delete this.attributes[name]; }
    addEventListener(name, callback) { this.listeners[name] = callback; }
    click() { this.listeners.click?.({target:this}); }
    focus() { focused.push(this.id); }
  }
  const context = vm.createContext({console:{log() {},warn() {},error() {}}, setTimeout, clearTimeout});
  vm.runInContext(vendor, context);
  context.window = {addEventListener() {}, requestAnimationFrame() {}};
  context.document = {
    getElementById(id) { if (!elements.has(id)) elements.set(id, new Element(id)); return elements.get(id); },
    createElement(tag) { return new Element(tag); },
  };
  context.fetch = () => { throw new Error('Navigation must not issue a request'); };
  const expose = `window.noticeNavigationTest={cacheElements,registerNodeTypes,bindEvents,loadDocument,renderInspector,
    updateSelectedNode,refreshHttpDraftNotice,hasUnsavedGraphDraft,workflowDslFromGraph,workflowFromEditor,requestNavigator,
    get graph(){return graph;},get canvas(){return canvas;},get source(){return currentWorkflowDsl;},get selected(){return selectedNode;},
    initialize(){canvas=Object.create(LGraphCanvas.prototype);canvas.canvas={width:900,height:600};
      canvas.ds={scale:0.5,offset:[0,0]};canvas.selected_nodes={};canvas.highlighted_links={};canvas.setDirty=()=>{};
      canvas.onNodeDeselected=()=>renderInspector(null);canvas.setGraph=function(next){this.graph=next;this.selected_nodes={};this.highlighted_links={};};},
    disableCanvas(){canvas=null;}};`;
  vm.runInContext(source.replace(/\}\)\(\);\s*$/, expose + '\n})();'), context);
  const api = context.window.noticeNavigationTest;
  api.cacheElements(); api.registerNodeTypes(); api.bindEvents(); api.initialize();
  const workflow = clone(fixture);
  const targets = workflow.nodes.filter(node => node.type === 'step').slice(0, 2);
  if (missing) for (const node of targets) { node.type = 'tool_call'; node.connector = {id:'http',kind:'http'}; }
  api.loadDocument(workflow, 'test');
  const button = elements.get('find-http-request');
  return {api,elements,focused,button,workflow,targets,
    node: id => api.graph._nodes.find(node => node.properties.workflow_node_id === id)};
}

test('missing-request navigation is a native, initially hidden button associated with its notice', () => {
  const tag = html.match(/<button\b[^>]*id="find-http-request"[^>]*>/);
  assert.ok(tag); assert.match(tag[0], /\btype="button"/); assert.match(tag[0], /\bhidden\b/);
  assert.match(tag[0], /aria-describedby="http-draft-notice"/);
});
test('unfinished edits lead back to the exact field without leaking or applying the invalid draft', () => {
  const tag = html.match(/<button\b[^>]*id="review-pending-edit"[^>]*>/);
  assert.ok(tag); assert.match(tag[0], /type="button"/); assert.match(tag[0], /\bhidden\b/);
  assert.match(tag[0], /aria-controls="node-form"/); assert.match(tag[0], /aria-describedby="validation-list"/);
  const ui = setup(), doc = clone(ui.workflow);
  const id = ui.targets[0].id;
  doc.nodes.find(node => node.id === id).connector.request = {url:'https://example.invalid/work', headers:{}, body:null};
  for (const [key, bad] of [
    ['node-timeout','-'], ['node-retry-max','-1'], ['node-retry-backoff','60001'],
    ['node-http-method','two words'], ['node-http-url',''], ['node-http-timeout','-1'],
    ['node-http-headers','[]'], ['node-http-headers',''], ['node-http-body',''],
    ['node-http-headers','{"private-marker":'], ['node-http-body','{"private-marker":'],
    ['node-http-body','1.00000000000000000001'],
  ]) {
    ui.api.loadDocument(doc,'new draft');
    const review = ui.elements.get('review-pending-edit'), field = ui.elements.get(key);
    const hint = ui.elements.get('inspector-edit-error');
    const label = {after(el) { this.nextElementSibling = el; }};
    field.closest = name => name === 'label' ? label : null;
    assert.equal(review.hidden,true);
    const node = ui.node(id); ui.api.renderInspector(node);
    const original = field.value;
    field.value = bad; ui.api.updateSelectedNode();
    ui.api.renderInspector(null);
    assert.equal(hint.hidden,true);
    assert.equal(ui.api.workflowFromEditor(),null,key); assert.equal(review.hidden,false,key);
    const before = clone(ui.api.graph.serialize());
    review.click();
    assert.equal(ui.api.selected,node); assert.equal(ui.api.canvas.selected_nodes[node.id],node);
    assert.equal(ui.focused.at(-1),key); assert.equal(field.value,bad);
    if (key !== 'node-http-url') {
      assert.equal(hint.hidden,false); assert.equal(label.nextElementSibling,hint);
      assert.equal(field.attributes['aria-errormessage'],hint.id);
      assert.equal(field.attributes['aria-invalid'],'true'); assert.doesNotMatch(hint.textContent,/private-marker/);
    }
    assert.doesNotMatch(ui.elements.get('validation-list').children.map(item => item.textContent).join(' '), /private-marker/);
    assert.deepEqual(clone(ui.api.graph.serialize()),before); assert.deepEqual(clone(ui.api.source),doc);
    assert.throws(() => ui.api.workflowDslFromGraph(),/pending invalid input/i);
    field.value = original; ui.api.updateSelectedNode();
    assert.equal(hint.hidden,true); assert.equal(field.attributes['aria-errormessage'],undefined);
    assert.equal(review.hidden,true,key); assert.deepEqual(clone(ui.api.workflowDslFromGraph()),doc);
  }
});
test('unfinished-field navigation follows the selected node, remaining errors, removal and draft replacement', () => {
  const ui = setup(), nodes = ui.targets.map(n => ui.node(n.id));
  const review = ui.elements.get('review-pending-edit');
  for (const node of nodes) {
    ui.api.renderInspector(node);
    ui.elements.get('node-timeout').value = '-'; ui.api.updateSelectedNode();
  }
  ui.elements.get('node-http-body').value = '{'; ui.api.updateSelectedNode();
  ui.elements.get('save-graph').click();
  review.click(); assert.equal(ui.api.selected,nodes[1]); assert.equal(ui.focused.at(-1),'node-timeout');
  assert.match(ui.elements.get('validation-list').children.map(item => item.textContent).join(' '), /Node timeout must/);
  ui.elements.get('node-timeout').value = ''; ui.api.updateSelectedNode();
  review.click(); assert.equal(ui.api.selected,nodes[1]); assert.equal(ui.focused.at(-1),'node-http-body');
  ui.elements.get('node-http-body').value = ''; ui.api.updateSelectedNode();
  assert.equal(review.hidden,false); review.click(); assert.equal(ui.api.selected,nodes[0]);
  ui.api.graph.remove(nodes[0]); assert.equal(review.hidden,true);
  ui.api.renderInspector(nodes[1]); ui.elements.get('node-timeout').value = '-'; ui.api.updateSelectedNode();
  ui.api.loadDocument(ui.workflow,'replacement'); review.click();
  assert.equal(review.hidden,true); assert.equal(ui.api.selected,null);
});
test('a request finding focuses its own action or read-only assertion and never writes the graph', () => {
  const ui = setup(), doc = clone(ui.workflow);
  const [action,check] = ui.targets.map(n => doc.nodes.find(item => item.id === n.id));
  check.connector = {id:'http_assert',kind:'http_assert',assertions:[{path:'/ok',equals:true}]};
  ui.api.loadDocument(doc,'two findings');
  const before = clone(ui.api.graph.serialize()), inspect = ui.api.requestNavigator();
  for (const [id,code,target] of [
    [check.id,'http_url_missing','node-assertion-url'], [action.id,'http_request_missing','node-http-url'],
    [action.id,'http_url_invalid','node-http-url'], [action.id,'http_workflow_origin_blocked','node-http-url'],
    [action.id,'http_request_body_too_large','node-http-body'], [action.id,'http_request_metadata_invalid','node-http-config'],
    [check.id,'http_request_body_too_large','node-assertion-config'], [check.id,'http_request_metadata_invalid','node-assertion-config'],
  ]) {
    const details = {open:false};
    ui.elements.get(target).closest = () => target.endsWith('-config') ? details : null;
    assert.equal(inspect(id,code), true); assert.equal(ui.focused.at(-1),target);
    assert.equal(details.open, target.endsWith('-config'));
    assert.equal(ui.api.selected.properties.workflow_node_id,id);
  }
  assert.equal(inspect(action.id,'unexpected'),false);
  assert.deepEqual(clone(ui.api.graph.serialize()),before); assert.deepEqual(clone(ui.api.source),doc);
  ui.elements.get('node-title').value = 'unfinished';
  assert.equal(inspect(action.id,'http_request_missing'),false);
  assert.equal(ui.api.selected.properties.workflow_node_id,check.id); assert.equal(ui.elements.get('node-title').value,'unfinished');
  ui.api.renderInspector(null);
  ui.node(action.id).properties.connector.request = {url:'https://example.invalid'};
  assert.equal(inspect(check.id,'http_url_missing'),false);
  ui.api.loadDocument(doc,'replaced'); assert.equal(inspect(action.id,'http_request_missing'),false);
});
test('locating a missing request selects and centers the actual node without editing or making requests', () => {
  const ui = setup(), before = clone(ui.api.graph.serialize()), original = clone(ui.api.source);
  assert.equal(ui.button.hidden, false); assert.equal(ui.api.hasUnsavedGraphDraft(), false);
  ui.button.click(); const node = ui.node(ui.targets[0].id);
  assert.equal(ui.api.selected, node); assert.equal(ui.api.canvas.selected_nodes[node.id], node);
  assert.equal(ui.focused.at(-1), 'node-http-url'); assert.equal(ui.api.canvas.ds.scale >= 1, true);
  const [x,y] = ui.api.canvas.ds.offset, scale = ui.api.canvas.ds.scale;
  assert.ok(Math.abs((node.pos[0] + node.size[0]/2 + x)*scale - 450) < 0.01);
  assert.ok(Math.abs((node.pos[1] + node.size[1]/2 + y)*scale - 300) < 0.01);
  assert.deepEqual(clone(ui.api.graph.serialize()), before); assert.deepEqual(clone(ui.api.source), original);
  assert.equal(ui.api.hasUnsavedGraphDraft(), false);
});
test('repeated navigation cycles current missing nodes and disappears once their URLs are corrected', () => {
  const ui = setup();
  const notice = ui.elements.get('http-draft-notice');
  assert.match(notice.textContent, /2 HTTP tool requests need an HTTP\(S\) URL/);
  for (let index=0; index<3; index++) { ui.button.click(); assert.equal(ui.api.selected.properties.workflow_node_id, ui.targets[index%2].id); }
  ui.elements.get('node-http-url').value = 'https://example.invalid:99999/first'; ui.api.updateSelectedNode();
  assert.match(notice.textContent, /An HTTP tool request needs an HTTP\(S\) URL/);
  assert.match(notice.textContent, /An HTTP tool request needs a URL correction/);
  ui.elements.get('node-http-url').value = 'https://example.invalid/first'; ui.api.updateSelectedNode();
  assert.match(notice.textContent, /An HTTP tool request needs an HTTP\(S\) URL/);
  assert.doesNotMatch(notice.textContent, /2 HTTP|needs a URL correction/);
  ui.button.click(); assert.equal(ui.api.selected.properties.workflow_node_id, ui.targets[1].id);
  ui.elements.get('node-http-url').value = 'https://example.invalid/second'; ui.api.updateSelectedNode();
  assert.equal(ui.button.hidden, true);
  assert.match(ui.elements.get('http-draft-notice').textContent, /No missing HTTP request URL/);
  assert.deepEqual(clone(ui.api.source), ui.workflow);
});
test('clearing a newly configured URL stays missing when other edits prevent reverting the request', () => {
  const ui = setup(), document = clone(ui.workflow);
  document.nodes.find(node => node.id === ui.targets[1].id).connector.request = {url:'https://example.invalid/other'};
  ui.api.loadDocument(document, 'single missing request'); ui.button.click();
  ui.elements.get('node-http-url').value = 'https://example.invalid/new';
  ui.elements.get('node-http-body').value = 'null'; ui.api.updateSelectedNode();
  const applied = clone(ui.api.selected.properties.connector);
  assert.equal(ui.button.hidden, true);
  ui.elements.get('node-http-url').value = ''; ui.api.updateSelectedNode();
  assert.equal(ui.button.hidden, false);
  assert.match(ui.elements.get('http-draft-notice').textContent, /needs an HTTP\(S\) URL/);
  assert.equal(ui.elements.get('http-url-feedback').hidden, false);
  assert.deepEqual(clone(ui.api.selected.properties.connector), applied);
  assert.throws(() => ui.api.workflowDslFromGraph());
  ui.button.click();
  assert.equal(ui.elements.get('node-http-url').value, '');
  assert.equal(ui.elements.get('node-http-body').value, 'null');
  assert.deepEqual(clone(ui.api.source), document);
});
test('pending missing URLs track repeated corrections even when the value equals the initial snapshot', () => {
  const ui = setup(), document = clone(ui.workflow);
  document.nodes.find(node => node.id === ui.targets[1].id).connector.request = {url:'https://example.invalid/other'};
  ui.api.loadDocument(document, 'single missing request'); ui.button.click();
  ui.elements.get('node-http-url').value = 'https://example.invalid/new'; ui.api.updateSelectedNode();
  const applied = clone(ui.api.selected.properties.connector);
  ui.elements.get('node-http-body').value = '{'; ui.api.updateSelectedNode();
  for (const url of ['', 'https://example.invalid/pending', '']) {
    ui.elements.get('node-http-url').value = url; ui.api.updateSelectedNode();
    const notice = ui.elements.get('http-draft-notice').textContent;
    if (!url) assert.match(notice, /needs an HTTP\(S\) URL/);
    else assert.match(notice, /No missing HTTP request URL.*Pending invalid edits/);
    assert.equal(ui.button.hidden, Boolean(url));
    assert.equal(/entered URL.*pending/.test(notice), false);
    assert.deepEqual(clone(ui.api.selected.properties.connector), applied);
  }
  assert.deepEqual(clone(ui.api.source), document);
});
test('navigation preserves unfinished invalid fields when moving between missing requests', () => {
  const ui = setup(); ui.button.click();
  ui.elements.get('node-http-url').value = 'https://example.invalid/pending';
  ui.elements.get('node-http-body').value = '{'; ui.api.updateSelectedNode();
  ui.button.click(); assert.equal(ui.api.selected.properties.workflow_node_id, ui.targets[1].id);
  ui.button.click(); assert.equal(ui.elements.get('node-http-url').value, 'https://example.invalid/pending');
  assert.equal(ui.elements.get('node-http-body').value, '{');
  assert.throws(() => ui.api.workflowDslFromGraph());
  assert.deepEqual(clone(ui.node(ui.targets[0].id).properties.connector), {id:'http',kind:'http'});
  assert.deepEqual(clone(ui.api.source), ui.workflow);
});
test('a stale navigation action cannot select a node from a replaced or removed graph', () => {
  const ui = setup(), old = ui.node(ui.targets[0].id); ui.api.loadDocument(clone(fixture), 'replacement');
  assert.equal(ui.button.hidden, true); ui.button.click(); assert.equal(ui.api.selected, null);
  ui.api.loadDocument(ui.workflow, 'new graph'); ui.button.click(); assert.notEqual(ui.api.selected, old);
  const first = ui.api.selected; ui.api.graph.remove(first); ui.button.click();
  assert.notEqual(ui.api.selected, first); assert.equal(ui.api.selected.properties.workflow_node_id, ui.targets[1].id);
});
test('source-identity mismatches locate evidence without silently restoring or editing the connector', () => {
  for (const mutate of [node => { node.properties.connector = {id:'manual',kind:'manual'}; },
    node => { node.properties.connector.kind = 'manual'; }, node => { node.type = 'skill2workflow/step'; }]) {
    const ui = setup(), first = ui.node(ui.targets[0].id); mutate(first);
    const connector = clone(first.properties.connector), type = first.type;
    ui.api.refreshHttpDraftNotice(); ui.button.click();
    assert.equal(ui.api.selected, first); assert.equal(ui.focused.at(-1), 'node-id');
    assert.deepEqual(clone(first.properties.connector), connector); assert.equal(first.type, type);
    assert.deepEqual(clone(ui.api.source), ui.workflow); assert.throws(() => ui.api.workflowDslFromGraph());
  }
});
test('no missing ordinary HTTP request means no navigation action', () => {
  const ui = setup(false); assert.equal(ui.button.hidden, true); ui.button.click(); assert.equal(ui.api.selected, null);
});

test('missing assertion endpoints use read-only source evidence and do not change the exported DSL', () => {
  const ui = setup(), document = clone(ui.workflow);
  const action = document.nodes.find(n => n.id === ui.targets[0].id);
  action.connector.request = {url:'https://example.invalid/action'};
  const check = document.nodes.find(n => n.id === ui.targets[1].id);
  check.connector = {id:'http_assert',kind:'http_assert',request:{},assertions:[{path:'/ready',equals:true}]};
  ui.api.loadDocument(document,'assertion draft');
  const visual = ui.node(check.id);
  visual.properties.connector.request.url = 'https://example.invalid/stale';
  visual.properties.connector.assertions[0].equals = false;
  ui.api.refreshHttpDraftNotice();
  assert.equal(ui.button.hidden,false);
  const notice=ui.elements.get('http-draft-notice').textContent;
  assert.match(notice,/HTTP assertion.*URL/i);assert.match(notice,/Skill or source DSL/i);
  assert.doesNotMatch(notice,/stale|configure the request in the draft/i);
  const before=clone(ui.api.graph.serialize());
  ui.button.click();assert.equal(ui.api.selected,visual);assert.equal(ui.focused.at(-1),'node-assertion-url');
  assert.equal(ui.elements.get('node-assertion-url').value,'Not declared');
  assert.deepEqual(JSON.parse(ui.elements.get('node-assertion-config').value),check.connector);
  assert.match(ui.elements.get('node-execution-note').textContent,/missing|needs an HTTP/i);
  assert.deepEqual(clone(ui.api.graph.serialize()),before);
  assert.deepEqual(clone(ui.api.workflowDslFromGraph()),document);
  check.connector.request.url='https://example.invalid/corrected';
  ui.api.loadDocument(document,'corrected source');
  ui.node(check.id).properties.connector.request={};
  ui.api.refreshHttpDraftNotice();ui.api.renderInspector(ui.node(check.id));
  assert.equal(ui.button.hidden,true);
  assert.equal(ui.elements.get('node-assertion-url').value,check.connector.request.url);
});

test('navigation cycles editable HTTP and read-only assertions without losing pending inputs', () => {
  const ui=setup(),document=clone(ui.workflow);
  const check=document.nodes.find(n=>n.id===ui.targets[1].id);
  check.connector={id:'http_assert',kind:'http_assert',request:{url:'https://'},assertions:[{path:'/ready',equals:true}]};
  ui.api.loadDocument(document,'mixed missing');
  ui.button.click();assert.equal(ui.focused.at(-1),'node-http-url');
  ui.elements.get('node-http-body').value='{';ui.elements.get('node-http-url').value='https://example.invalid/task';
  ui.api.updateSelectedNode();ui.button.click();assert.equal(ui.focused.at(-1),'node-assertion-url');
  assert.match(ui.elements.get('http-draft-notice').textContent,/pending/i);
  ui.button.click();assert.equal(ui.elements.get('node-http-body').value,'{');
  ui.elements.get('node-http-body').value='null';ui.api.updateSelectedNode();
  assert.match(ui.elements.get('http-draft-notice').textContent,/HTTP assertion/i);
  assert.doesNotMatch(ui.elements.get('http-draft-notice').textContent,/pending|configure the request in the draft/i);
  ui.button.click();assert.equal(ui.focused.at(-1),'node-assertion-url');
  ui.node(check.id).properties.connector={id:'manual',kind:'manual'};
  ui.api.refreshHttpDraftNotice();ui.button.click();assert.equal(ui.focused.at(-1),'node-id');
  assert.throws(()=>ui.api.workflowDslFromGraph());assert.deepEqual(clone(ui.api.source),document);
});

test('a graph without source can locate an assertion for inspection but cannot export DSL', () => {
  const ui=setup(), graph=JSON.parse(fs.readFileSync(path.join(root,'examples/workflows/http-action-flow.litegraph.json'),'utf8'));
  delete graph.extra.source_workflow;
  const check=graph.nodes.find(n=>n.properties.connector?.id==='http_assert');
  delete check.properties.connector.request.url;
  ui.api.loadDocument(graph,'graph only');
  assert.equal(ui.api.source,null);ui.button.click();
  assert.equal(ui.focused.at(-1),'node-assertion-url');
  assert.equal(ui.elements.get('node-assertion-success').textContent,'Source DSL unavailable');
  assert.equal(ui.elements.get('node-assertion-url').value,'Not declared');
  assert.doesNotMatch(ui.elements.get('http-draft-notice').textContent,/Source field:|recorded Skill line/i);
  assert.equal(ui.api.workflowFromEditor(),null);
  assert.equal(ui.elements.get('status-pill').textContent,'No source DSL');
});

test('HTTP repair locations follow the selected missing source node, never visual order or metadata', () => {
  const ui=setup(), doc=clone(ui.workflow);
  const [a,b]=ui.targets.map(target=>doc.nodes.find(n=>n.id===target.id));
  a.metadata={source:{kind:'ordered_step',line:7,file:'private-path',text:'private-original'}};
  b.metadata={source:{kind:'ordered_step',line:22,file:'private-path'}};
  b.connector={id:'http_assert',kind:'http_assert',request:{},assertions:[{path:'/ready',equals:true}]};
  ui.api.loadDocument(doc,'repair locations');
  const notice=ui.elements.get('http-draft-notice'), first=ui.node(a.id), second=ui.node(b.id);
  ui.api.graph._nodes.reverse();
  first.properties.source={kind:'ordered_step',line:99};second.properties.source=first.properties.source;
  ui.api.refreshHttpDraftNotice();assert.doesNotMatch(notice.textContent,/Source field:|recorded Skill line/);
  ui.button.click();assert.equal(ui.api.selected,second);
  assert.ok(notice.textContent.includes('Source field: /nodes/'+doc.nodes.indexOf(b)+'/connector/request/url (recorded Skill line 22).'));
  ui.button.click();assert.equal(ui.api.selected,first);
  assert.ok(notice.textContent.includes('Source field: /nodes/'+doc.nodes.indexOf(a)+'/connector/request (recorded Skill line 7).'));
  assert.doesNotMatch(notice.textContent,/private-|line 99/);
  ui.elements.get('node-http-url').value='https://example.invalid/fixed';ui.api.updateSelectedNode();
  assert.ok(notice.textContent.includes('recorded Skill line 22'));assert.doesNotMatch(notice.textContent,/line 7/);
  assert.deepEqual(clone(ui.api.source),doc);
});

test('HTTP repair locations omit untrusted lines and never guess through an identity mismatch', () => {
  const ui=setup(),doc=clone(ui.workflow),item=doc.nodes.find(n=>n.id===ui.targets[0].id);
  doc.nodes.find(n=>n.id===ui.targets[1].id).connector.request={url:'https://example.invalid'};
  for(const metadata of [null,{source:{kind:'other',line:2}},...[false,0,-2,'7',2.5,2097153].map(line=>({source:{kind:'ordered_step',line}}))]){
    item.metadata=metadata;ui.api.loadDocument(doc,'missing line');
    const notice=ui.elements.get('http-draft-notice');
    assert.ok(notice.textContent.includes('Source field: /nodes/'+doc.nodes.indexOf(item)+'/connector/request.'));
    assert.doesNotMatch(notice.textContent,/recorded Skill line/);
  }
  const node=ui.node(item.id);node.properties.connector={id:'manual',kind:'manual'};ui.api.refreshHttpDraftNotice();
  assert.doesNotMatch(ui.elements.get('http-draft-notice').textContent,/Source field:|recorded Skill line/);
  assert.equal(ui.button.hidden,false);
  node.properties.connector=clone(item.connector);
  ui.node(ui.targets[1].id).properties.workflow_node_id=item.id;
  ui.api.renderInspector(node);
  assert.doesNotMatch(ui.elements.get('http-draft-notice').textContent,/Source field:|recorded Skill line/);
});
test('the inspector remains usable if canvas navigation APIs are unavailable', () => {
  const ui = setup(); ui.api.disableCanvas(); ui.button.click();
  assert.equal(ui.api.selected.properties.workflow_node_id, ui.targets[0].id);
  assert.equal(ui.focused.at(-1), 'node-http-url');
});

function omittedRequestGraph() {
  const doc = JSON.parse(fs.readFileSync(path.join(root,'examples/workflows/http-connector.litegraph.json'),'utf8'));
  const node = doc.nodes.find(n => n.properties.connector?.id === 'http');
  const id = node.properties.workflow_node_id;
  const original = doc.extra.source_workflow.nodes.find(n => n.id === id).connector.request;
  const visual = node.properties.connector;
  visual.request.url = 'https://example.invalid/reviewed';
  delete visual.request.body; delete visual.request.input_mapping;
  return {doc, original, visual, id};
}

test('review locates but does not change an incomplete graph request; restore copies only omitted source fields', () => {
  const ui = setup(), {doc, id} = omittedRequestGraph();
  ui.api.loadDocument(doc, 'legacy graph');
  const review = ui.elements.get('review-request-omissions'), restore = ui.elements.get('restore-request-fields');
  const hint = ui.elements.get('request-omissions-hint');
  const before = clone(ui.api.graph.serialize());
  assert.equal(review.hidden, false); assert.equal(restore.hidden, true);
  review.click();
  assert.equal(ui.api.selected, ui.node(id)); assert.equal(ui.focused.at(-1), restore.id);
  assert.deepEqual(clone(ui.api.graph.serialize()), before);
  assert.match(hint.textContent, /body/i); assert.match(hint.textContent, /input.mapping/i);
  assert.doesNotMatch(hint.textContent, /example\.invalid|\/input\//);
  assert.throws(() => ui.api.workflowDslFromGraph(), /omits fields/);
  restore.click();
  assert.equal(restore.hidden, true); assert.equal(review.hidden, true); assert.equal(ui.focused.at(-1), 'node-http-url');
  const expected = clone(doc.extra.source_workflow);
  expected.nodes.find(n => n.id === id).connector.request.url = 'https://example.invalid/reviewed';
  assert.deepEqual(clone(ui.api.workflowDslFromGraph()), expected);
  assert.deepEqual(clone(ui.api.source), doc.extra.source_workflow);
  assert.notEqual(ui.node(id).properties.connector.request.body,
    ui.api.source.nodes.find(n => n.id === id).connector.request.body);
  assert.equal(ui.api.hasUnsavedGraphDraft(), true);
});

test('review cycles between omissions; each restore changes just its matched HTTP node', () => {
  const ui = setup(), doc = clone(ui.workflow);
  for (const target of ui.targets) doc.nodes.find(n => n.id === target.id).connector.request = {
    url:'https://example.invalid/original', headers:{old:'original'}, body:{value:42}, 'private-extension':{flag:true},
  };
  ui.api.loadDocument(doc, 'two requests');
  for (const target of ui.targets) ui.node(target.id).properties.connector.request = {headers:{}, body:null};
  ui.api.refreshHttpDraftNotice();
  const review = ui.elements.get('review-request-omissions'), restore = ui.elements.get('restore-request-fields');
  review.click(); review.click();
  assert.equal(ui.api.selected, ui.node(ui.targets[1].id));
  const hint = ui.elements.get('request-omissions-hint').textContent;
  assert.match(hint, /url, 1 other field/); assert.doesNotMatch(hint, /private-extension/);
  restore.click();
  assert.equal(review.hidden, false); assert.equal(restore.hidden, true);
  assert.deepEqual(clone(ui.node(ui.targets[0].id).properties.connector.request), {headers:{}, body:null});
  assert.deepEqual(clone(ui.node(ui.targets[1].id).properties.connector.request),
    {url:'https://example.invalid/original', headers:{}, body:null, 'private-extension':{flag:true}});
  assert.throws(() => ui.api.workflowDslFromGraph(), /omits fields/);
  review.click(); restore.click(); assert.equal(review.hidden, true);
  assert.deepEqual(clone(ui.api.source), doc);
});

test('restore checks form text that has not delivered an input event', () => {
  const ui = setup(), {doc, id} = omittedRequestGraph();
  ui.api.loadDocument(doc, 'legacy graph'); ui.elements.get('review-request-omissions').click();
  const restore = ui.elements.get('restore-request-fields'), body = ui.elements.get('node-http-body');
  body.value = '{'; restore.click();
  assert.equal(body.value, '{'); assert.equal(restore.disabled, true);
  assert.equal(ui.node(id).properties.connector.request.input_mapping, undefined);
  body.value = 'null'; body.listeners.input();
  ui.elements.get('node-title').value = 'Reviewed title';
  ui.elements.get('node-http-url').value = 'https://example.invalid/revised';
  restore.click();
  const exported = clone(ui.api.workflowDslFromGraph()).nodes.find(n => n.id === id);
  assert.equal(exported.title, 'Reviewed title'); assert.equal(exported.connector.request.body, null);
  assert.equal(exported.connector.request.url, 'https://example.invalid/revised');
  assert.deepEqual(exported.connector.request.input_mapping, doc.extra.source_workflow.nodes.find(n => n.id === id).connector.request.input_mapping);
});

test('restoration handles an absent request but refuses conflicting identity, explicit nonobjects and pending fields', () => {
  const ui = setup();
  const review = ui.elements.get('review-request-omissions'), restore = ui.elements.get('restore-request-fields');
  for (const change of [
    ({visual}) => {visual.request = null;}, ({visual}) => {visual.request = [];},
    ({visual}) => {visual.kind = 'manual';}, ({doc}) => {delete doc.extra.source_workflow;},
    ({doc}) => {const node = doc.nodes.find(n => n.properties.connector?.id === 'http'); node.properties.node_type = 'step';},
  ]) {
    const f = omittedRequestGraph(); change(f); ui.api.loadDocument(f.doc, 'unrepairable'); ui.api.renderInspector(ui.node(f.id));
    const before = clone(ui.api.graph.serialize());
    assert.equal(review.hidden, true); assert.equal(restore.hidden, true); restore.click();
    assert.deepEqual(clone(ui.api.graph.serialize()), before);
  }
  const f = omittedRequestGraph(); delete f.visual.request; ui.api.loadDocument(f.doc, 'missing request'); review.click();
  const body = ui.elements.get('node-http-body'); body.value = '{'; body.listeners.input();
  assert.equal(restore.disabled, true); restore.click(); assert.equal(body.value, '{');
  assert.equal(ui.node(f.id).properties.connector.request, undefined);
  body.value = ''; body.listeners.input(); assert.equal(restore.disabled, false); restore.click();
  assert.deepEqual(clone(ui.api.workflowDslFromGraph()), f.doc.extra.source_workflow);
});

test('restoration never guesses through duplicate or missing workflow identities', () => {
  const ui = setup();
  for (const ambiguous of [true, false]) {
    const {doc, id} = omittedRequestGraph();
    const visual = doc.nodes.find(n => n.properties.workflow_node_id === id);
    if (ambiguous) doc.nodes.find(n => n !== visual).properties.workflow_node_id = id;
    else {
      doc.extra.source_workflow.nodes.find(n => n.id === id).id = '';
      visual.properties.workflow_node_id = '';
    }
    ui.api.loadDocument(doc, 'unmatched request');
    const before = clone(ui.api.graph.serialize());
    ui.api.renderInspector(ui.api.graph._nodes.find(n => n.id === visual.id));
    assert.equal(ui.elements.get('review-request-omissions').hidden, true);
    assert.equal(ui.elements.get('restore-request-fields').hidden, true);
    ui.elements.get('restore-request-fields').click();
    assert.deepEqual(clone(ui.api.graph.serialize()), before);
  }
});

test('action and assertion notices agree with preflight on literal ports and URL user information', () => {
  const cases = JSON.parse(fs.readFileSync(path.join(root,'tests/fixtures/http-url-authority.json'),'utf8'));
  const ui = setup(), document = clone(ui.workflow);
  const [action, assertion] = ui.targets.map(t => document.nodes.find(n => n.id === t.id));
  assertion.connector = {id:'http_assert',kind:'http_assert',assertions:[{path:'/ready',equals:true}]};
  for (const [url, issue] of cases) {
    action.connector.request = {url}; assertion.connector.request = {url};
    ui.api.loadDocument(document, 'authority examples');
    ui.api.renderInspector(ui.node(action.id));
    assert.equal(ui.button.hidden, !issue, url);
    const feedback = ui.elements.get('http-url-feedback');
    assert.equal(feedback.hidden, !issue, url);
    if (issue) {
      const correction = issue === 'port_syntax' ? /compatibility across Python versions.*65535/
        : issue === 'port_range' ? /0.*65535/ : /username.*password/i;
      assert.match(feedback.textContent, correction);
      ui.button.click(); assert.equal(ui.focused.at(-1), 'node-assertion-url');
      for (const id of ['http-draft-notice','node-execution-note']) {
        const text = ui.elements.get(id).textContent;
        assert.match(text, correction); assert.doesNotMatch(text, /example\.invalid|author:placeholder|\[::1\]/);
        if (issue === 'port_syntax') assert.doesNotMatch(text, /will fail/i);
      }
    }
    assert.deepEqual(clone(ui.api.workflowDslFromGraph()), document, url);
  }
});

test('a corrected port is not reported as applied while other inspector changes are invalid', () => {
  const ui = setup(), document = clone(ui.workflow);
  const [first, other] = ui.targets.map(t => document.nodes.find(n => n.id === t.id));
  first.connector.request = {url:'https://example.invalid:65536/check'};
  other.connector.request = {url:'https://example.invalid/check'};
  ui.api.loadDocument(document, 'invalid port');
  ui.button.click();
  const change = (id, value) => {ui.elements.get(id).value = value; ui.api.updateSelectedNode();};
  change('node-http-body','{');
  change('node-http-url','https://example.invalid:65535/check');
  assert.equal(ui.elements.get('http-url-feedback').hidden, true);
  assert.match(ui.elements.get('http-draft-notice').textContent,/entered URL.*pending/i);
  assert.throws(() => ui.api.workflowDslFromGraph());
  change('node-http-body','{}');
  assert.equal(ui.button.hidden,true);
  change('node-http-url', 'https://example.invalid:service/check');
  assert.match(ui.elements.get('http-url-feedback').textContent,/0.*65535/);
  change('node-http-url', '');
  assert.match(ui.elements.get('http-url-feedback').textContent,/URL with a host/i);
  assert.deepEqual(clone(ui.api.source), document);
});

test('runtime-allowed fragment whitespace is not mistaken for a missing request and round-trips literally', () => {
  for (const suffix of ['review section', 'review\tsection', '未发送 片段']) {
    const ui = setup(), document = clone(ui.workflow), url = 'http://example.invalid/read#' + suffix;
    for (const node of document.nodes.filter(node => ui.targets.some(target => target.id === node.id))) {
      node.connector.request = {url};
    }
    ui.api.loadDocument(document, 'fragment fixture'); ui.api.renderInspector(ui.node(ui.targets[0].id));
    assert.equal(ui.button.hidden, true, suffix);
    assert.equal(ui.elements.get('http-url-feedback').hidden, true, suffix);
    assert.equal(ui.elements.get('node-http-url').attributes['aria-invalid'], 'false');
    const exported = clone(ui.api.workflowDslFromGraph());
    for (const node of exported.nodes.filter(node => ui.targets.some(target => target.id === node.id))) {
      assert.equal(node.connector.request.url, url);
    }
    assert.deepEqual(clone(ui.api.source), document);
  }
});

test('literal path and query encoding hints match preflight without rewriting an imported request', () => {
  const cases = JSON.parse(fs.readFileSync(path.join(root, 'tests/fixtures/http-url-target.json'), 'utf8'));
  const ui = setup();
  for (const [url, mapping, issue] of cases) {
    const doc = clone(ui.workflow), [action, check] = ui.targets.map(t => doc.nodes.find(n => n.id === t.id));
    const request = {url};
    if (mapping) request.input_mapping = [{from:'/input/term', to:mapping, required:false}];
    action.connector.request = request;
    check.connector = {id:'http_assert', kind:'http_assert', assertions:[{path:'/ok', equals:true}],
      request:mapping === '/body/term' ? {url:'https://example.invalid/ok'} : clone(request)};
    ui.api.loadDocument(doc, 'literal URL'); ui.api.renderInspector(ui.node(action.id));
    const feedback = ui.elements.get('http-url-feedback');
    assert.equal(feedback.hidden, !issue, url); assert.equal(ui.button.hidden, !issue, url);
    if (issue) {
      const hint = {path_encoding:/percent-encode.*path/i, query_encoding:/percent-encode.*query/i,
        query_tab:/tab.*query.*%09/i}[issue];
      assert.match(feedback.textContent, hint);
      if (mapping !== '/body/term') {
        ui.button.click(); assert.equal(ui.focused.at(-1), 'node-assertion-url');
        assert.match(ui.elements.get('node-execution-note').textContent, hint);
      }
      const notice = ui.elements.get('http-draft-notice').textContent;
      assert.match(notice, hint); assert.doesNotMatch(notice, /审批|example\.invalid/);
    }
    assert.deepEqual(clone(ui.api.workflowDslFromGraph()), doc);
  }
});

test('an allowed fragment URL still remains pending when another inspector field is invalid', () => {
  const ui = setup(), document = clone(ui.workflow);
  document.nodes.find(node => node.id === ui.targets[1].id).connector.request = {url:'https://example.invalid/other'};
  ui.api.loadDocument(document, 'pending fragment fixture'); ui.button.click();
  const url = 'https://example.invalid/read#review\tsection';
  ui.elements.get('node-http-url').value = url; ui.elements.get('node-http-body').value = '{'; ui.api.updateSelectedNode();
  assert.equal(ui.elements.get('http-url-feedback').hidden, true);
  assert.equal(ui.button.hidden, false); assert.match(ui.elements.get('http-draft-notice').textContent, /entered URL.*pending/);
  assert.throws(() => ui.api.workflowDslFromGraph());
  ui.elements.get('node-http-body').value = 'null'; ui.api.updateSelectedNode();
  assert.equal(ui.button.hidden, true);
  assert.equal(clone(ui.api.workflowDslFromGraph()).nodes.find(node => node.id === ui.targets[0].id).connector.request.url, url);
  assert.deepEqual(clone(ui.api.source), document);
});

test('input events move the encoding correction from path to query and clear it only after pending edits apply', () => {
  const ui = setup(), doc = clone(ui.workflow);
  doc.nodes.find(n => n.id === ui.targets[1].id).connector.request = {url:'https://example.invalid/other'};
  ui.api.loadDocument(doc, 'draft'); ui.button.click();
  const edit = (id, value) => {
    const field = ui.elements.get(id); field.value = value; field.listeners.input({target:field});
  };
  const feedback = ui.elements.get('http-url-feedback'), notice = ui.elements.get('http-draft-notice');
  const base = 'https://example.invalid/';
  edit('node-http-url', base + '审批?q=审批'); assert.match(feedback.textContent, /percent-encode.*path/i);
  edit('node-http-url', base + 'review?q=审批'); assert.match(feedback.textContent, /percent-encode.*query/i);
  edit('node-http-body', '{');
  const corrected = base + 'review?q=%E5%AE%A1#审批';
  edit('node-http-url', corrected);
  assert.equal(feedback.hidden, true); assert.match(notice.textContent, /entered URL.*pending/i);
  assert.throws(() => ui.api.workflowDslFromGraph());
  edit('node-http-body', '');
  assert.equal(ui.button.hidden, true); assert.match(notice.textContent, /No missing HTTP request/);
  const expected = clone(doc);
  expected.nodes.find(n => n.id === ui.targets[0].id).connector.request = {url:corrected};
  assert.deepEqual(clone(ui.api.workflowDslFromGraph()), expected);
  assert.deepEqual(clone(ui.api.source), doc);
});

test('a query mapping allows spaces in the query, not in the path or in a static query', () => {
  const url = 'https://example.invalid/search?q=two words', mapping = {from:'/input/term',to:'/query/term'};
  for (const [mappings, value, present] of [
    [[mapping],url,true], [[],url,false], [[{...mapping,to:'/body/term'}],url,false],
    [[mapping],'https://example.invalid/a b?q=ok',false], [[mapping],'https://?q=two words',false],
    [[mapping],'https://example.invalid/?q=a\tb',false],
  ]) {
    const ui = setup(), document = clone(ui.workflow);
    for (const node of document.nodes.filter(n => ui.targets.some(t => t.id === n.id))) {
      node.connector.request = {url:value, input_mapping:mappings};
    }
    ui.api.loadDocument(document, 'query fixture'); ui.api.renderInspector(ui.node(ui.targets[0].id));
    assert.equal(ui.button.hidden,present,value);
    assert.equal(ui.elements.get('http-url-feedback').hidden,present,value);
    assert.deepEqual(clone(ui.api.workflowDslFromGraph()),document);
  }
});

test('pending query URLs use the retained DSL mapping, not a visual-only mapping edit', () => {
  const ui = setup(), document = clone(ui.workflow);
  const request = {input_mapping:[{from:'/input/term',to:'/query/term'}]};
  document.nodes.find(n => n.id===ui.targets[0].id).connector.request=request;
  document.nodes.find(n => n.id===ui.targets[1].id).connector.request={url:'https://example.invalid/'};
  ui.api.loadDocument(document,'pending query'); ui.button.click();
  ui.api.selected.properties.connector.request.input_mapping[0].to='/body/ignored';
  ui.api.renderInspector(ui.api.selected);
  const url='https://example.invalid/search?q=two words';
  ui.elements.get('node-http-body').value='{';ui.elements.get('node-http-url').value=url;ui.api.updateSelectedNode();
  assert.equal(ui.elements.get('http-url-feedback').hidden,true);
  assert.match(ui.elements.get('http-draft-notice').textContent,/entered URL.*pending/i);
  assert.throws(()=>ui.api.workflowDslFromGraph());
  ui.elements.get('node-http-body').value='null';ui.api.updateSelectedNode();
  assert.equal(ui.button.hidden,true);
  const exported=clone(ui.api.workflowDslFromGraph()).nodes.find(n=>n.id===ui.targets[0].id).connector.request;
  assert.equal(exported.url,url);assert.deepEqual(exported.input_mapping,request.input_mapping);
});

test('fragment handling does not hide missing hosts, forbidden metadata controls or whitespace before the fragment', () => {
  for (const url of ['http://#review section', 'http://bad host/read#review', 'http://example.invalid/a b#review',
    'http://example.invalid/read?q=bad\tvalue#review', 'HTTP://example.invalid/read#review',
    'http://example.invalid/read#bad\rvalue', 'http://example.invalid/read#bad\nvalue', 'http://example.invalid/read#bad\u0000value']) {
    const ui = setup(), document = clone(ui.workflow);
    for (const node of document.nodes.filter(node => ui.targets.some(target => target.id === node.id))) node.connector.request = {url};
    ui.api.loadDocument(document, 'invalid URL fixture'); ui.api.renderInspector(ui.node(ui.targets[0].id));
    assert.equal(ui.button.hidden, false, JSON.stringify(url));
    assert.equal(ui.elements.get('http-url-feedback').hidden, false, JSON.stringify(url));
    assert.deepEqual(clone(ui.api.source), document);
  }
});
