const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

const source = fs.readFileSync(process.env.S2W_EDITOR_MODULE || path.join(__dirname, '../web/app.js'), 'utf8');
const html = fs.readFileSync(process.env.S2W_EDITOR_INDEX || path.join(__dirname, '../web/index.html'), 'utf8');
const clone = value => JSON.parse(JSON.stringify(value));

class Element {
  constructor() { this._value = ''; this.children = []; this.textContent = ''; }
  set value(value) { this._value = value == null ? '' : String(value); }
  get value() { return this._value; }
  appendChild(child) { this.children.push(child); return child; }
  replaceChildren(...children) { this.children = children; }
  set innerHTML(value) { throw new Error('Inspector must not interpret markup'); }
}

function setup(connector) {
  const elements = new Map();
  const context = { window: { addEventListener() {} }, document: {
    getElementById(id) { if (!elements.has(id)) elements.set(id, new Element()); return elements.get(id); },
    createElement() { return new Element(); },
  } };
  vm.createContext(context);
  const exposure = `window.inspectorTest = {cacheElements, renderInspector, syncInspectorToSelectedNode,
    workflowDslFromGraph, setContext(workflow, nodes) { currentWorkflowDsl = workflow; graph = {_nodes:nodes}; }};`;
  assert.match(source, /\}\)\(\);\s*$/);
  require('./load_editor_json.js')(context);
  vm.runInContext(source.replace(/\}\)\(\);\s*$/, exposure + '\n})();'), context);
  const api = context.window.inspectorTest;
  const workflow = {nodes:[{id:'api', type:'tool_call', title:'API', connector:clone(connector)}], edges:[]};
  const node = {type:'skill2workflow/tool_call',title:'API', properties:{workflow_node_id:'api', node_type:'tool_call', connector:clone(connector)}};
  api.setContext(workflow, [node]);
  api.cacheElements();
  api.renderInspector(node);
  return {api, node, workflow, elements, field:id => elements.get('node-http-' + id)};
}

function binding(request) { return {id:'http', kind:'http', request}; }
function exported(context) { return clone(context.api.workflowDslFromGraph().nodes[0].connector); }

test('HTTP connector review exposes the full visual configuration without editing it', () => {
  const connector = binding({url:'https://example.invalid/read', response_mode:'metadata',
    allowed_origins:['https://example.invalid'], input_mapping:[{from:'/input/id',to:'/query/id'}]});
  const context = setup(connector);
  const tag = html.match(/<textarea\b[^>]*id="node-http-config"[^>]*>/);
  assert.ok(tag); assert.match(tag[0], /\breadonly\b/);
  assert.deepEqual(JSON.parse(context.elements.get('node-http-config').value), connector);
  assert.deepEqual(exported(context), connector);
  context.field('method').value = 'POST';
  assert.equal(context.api.syncInspectorToSelectedNode(false).ok, true);
  assert.equal(JSON.parse(context.elements.get('node-http-config').value).request.method, 'POST');
  context.api.renderInspector(null);
  assert.equal(context.elements.get('node-http-config').value, '');
});

test('visual retention and origin changes are written back like CLI changes', () => {
  for (const original of [{url:'https://example.invalid/read'},
    {url:'https://example.invalid/read',response_mode:'metadata',allowed_origins:['https://example.invalid']}]) {
    const context = setup(binding(original));
    context.node.properties.connector.request.response_mode = 'full';
    context.node.properties.connector.request.allowed_origins = ['https://api.example.invalid'];
    context.api.renderInspector(context.node);
    assert.deepEqual(JSON.parse(context.elements.get('node-http-config').value).request,
      {...original,response_mode:'full',allowed_origins:['https://api.example.invalid']});
    assert.deepEqual(exported(context).request,
      {...original,response_mode:'full',allowed_origins:['https://api.example.invalid']});
    assert.deepEqual(context.workflow.nodes[0].connector.request,original);
  }
});

test('malformed visual retention and origin changes are refused without changing source', () => {
  for (const [field,value] of [['response_mode','private-canary'],['response_mode',null],
    ['allowed_origins','private-canary'],['allowed_origins',null]]) {
    const original = {url:'https://example.invalid/read'};
    const context = setup(binding(original));
    context.node.properties.connector.request[field] = value;
    context.api.renderInspector(context.node);
    assert.throws(() => context.api.workflowDslFromGraph(), /response_mode|allowed_origins/);
    assert.deepEqual(context.workflow.nodes[0].connector.request,original);
  }
});

test('inspecting and saving a bodyless GET preserves every omitted field', () => {
  const connector = binding({url:'https://example.invalid/read', response_mode:'metadata',
    input_mapping:[{from:'/input/id',to:'/query/id'}], allowed_origins:['https://example.invalid']});
  connector.credentials = [{target:'header',name:'Authorization',handle:'api_token'}];
  const context = setup(connector);
  assert.deepEqual(exported(context), connector);
  assert.deepEqual(clone(context.node.properties.connector), connector);
});

test('a placeholder HTTP binding stays unconfigured until a request is edited', () => {
  const connector = {id:'http',kind:'http'};
  const context = setup(connector);
  assert.deepEqual(exported(context), connector);
  context.field('url').value = 'https://example.invalid/new';
  assert.deepEqual(exported(context), binding({url:'https://example.invalid/new'}));
});

test('explicit JSON body values and zero timeout are not confused with omission', () => {
  for (const body of [null, false, 0, '', [], {}, {message:'中文 العربية 😀 <script>literal</script>'}]) {
    const connector = binding({method:'POST',url:'https://example.invalid/send',body,headers:{},timeout_ms:0});
    assert.deepEqual(exported(setup(connector)), connector);
  }
});

test('changing one field preserves mappings, retention, handles and other omissions', () => {
  const connector = binding({url:'https://example.invalid/read',response_mode:'metadata',
    input_mapping:[{from:'/input/name',to:'/body/name'}]});
  connector.credentials = [{target:'header',name:'Authorization',handle:'api_token'}];
  const context = setup(connector);
  context.field('method').value = 'POST';
  assert.equal(context.api.syncInspectorToSelectedNode(false).ok, true);
  assert.deepEqual(exported(context), {...connector, request:{...connector.request,method:'POST'}});
});

test('reverting controls restores the original request including property absence', () => {
  const connector = binding({url:'https://example.invalid/read'});
  const context = setup(connector);
  const initial = {method:context.field('method').value,body:context.field('body').value};
  context.field('method').value = 'POST';
  context.field('body').value = '{"title":"draft"}';
  assert.equal(context.api.syncInspectorToSelectedNode(false).ok, true);
  context.field('method').value = initial.method;
  context.field('body').value = initial.body;
  assert.deepEqual(exported(context), connector);
});

test('invalid JSON and timeout edits do not partially change the HTTP request', () => {
  for (const [field,value] of [['body','{'],['headers','[]'],['timeout','-1']]) {
    const connector = binding({method:'GET',url:'https://example.invalid/read',body:{original:true}});
    const context = setup(connector);
    context.field('method').value = 'POST';
    context.field('url').value = 'https://example.invalid/changed';
    context.field(field).value = value;
    assert.equal(context.api.syncInspectorToSelectedNode(false).ok, false);
    assert.deepEqual(clone(context.node.properties.connector), connector);
    assert.throws(() => context.api.workflowDslFromGraph());
  }
});

test('HTTP JSON edits refuse precision-losing numbers without changing the request', () => {
  for (const [field,value] of [['body','{"counter":9007199254740993}'],['body','{"counter":1e-1000}'],
    ['headers','{"X-Count":9007199254740993}']]) {
    const connector = binding({url:'https://example.invalid/read',body:{original:true}});
    const context = setup(connector);context.field(field).value = value;
    const result = context.api.syncInspectorToSelectedNode(false);
    assert.equal(result.ok,false);assert.match(result.error,/precision.*CLI/i);
    assert.deepEqual(clone(context.node.properties.connector),connector);
    assert.throws(()=>context.api.workflowDslFromGraph(),/precision/i);
  }
});

test('HTTP headers and body refuse duplicate names without applying or exposing any edit',()=>{
  for(const field of ['headers','body']){
    const connector=binding({url:'https://example.invalid/read',headers:{'X-Original':'kept'},body:{original:true}});
    const context=setup(connector),before=clone(context.node.properties);
    context.elements.get('node-title').value='Pending title';
    context.field(field).value='{"private-key-canary":"one","private-key-canary":"two"}';
    const result=context.api.syncInspectorToSelectedNode(false);
    assert.equal(result.ok,false);assert.match(result.error,/repeated|repeats|unique/i);
    assert.doesNotMatch(result.error,/private-key-canary|"one"|"two"/);
    assert.deepEqual(clone(context.node.properties),before);
    assert.throws(()=>context.api.workflowDslFromGraph(),/repeated|repeats|unique/i);
    context.field(field).value='{"reviewed":"two"}';
    assert.equal(context.api.syncInspectorToSelectedNode(false).ok,true);
    assert.deepEqual(clone(context.node.properties.connector.request[field]),{reviewed:'two'});
  }
});

test('HTTP JSON edits preserve exact numbers and reject rounded decimals and changed numeric types', () => {
  for (const field of ['body','headers']) {
    const context = setup(binding({url:'https://example.invalid/read'}));
    context.field(field).value = '{"counter":9007199254740992,"fraction":0.1}';
    assert.equal(context.api.syncInspectorToSelectedNode(false).ok,true);
    assert.equal(context.node.properties.connector.request[field].counter,9007199254740992);
    for (const value of ['0.10000000000000001','1.0','1e3','-0.0']) {
      const before=clone(context.node.properties.connector);
      context.field(field).value = '{"counter":'+value+'}';
      const result=context.api.syncInspectorToSelectedNode(false);
      assert.equal(result.ok,false,field+' '+value);assert.match(result.error,/precision.*CLI/i);
      assert.deepEqual(clone(context.node.properties.connector),before);
    }
  }
});

test('an invalid inspector field leaves all node properties unchanged until the whole edit is valid', () => {
  for (const invalidField of ['http-body', 'retry-backoff', 'timeout']) {
    const context = setup(binding({url:'https://example.invalid/read'}));
    context.node.properties.action = {prompt:'original'};
    context.node.properties.retry = {max_attempts:2, backoff_ms:10};
    context.workflow.nodes[0].retry = clone(context.node.properties.retry);
    context.node.properties.timeout_ms = 500;
    context.api.renderInspector(context.node);
    const before = clone(context.node.properties);
    const elements = context.elements;
    elements.get('node-action').value = 'updated';
    elements.get('node-retry-max').value = '3';
    elements.get('node-timeout').value = '600';
    elements.get('node-' + invalidField).value = invalidField === 'http-body' ? '{' : '-1';
    assert.equal(context.api.syncInspectorToSelectedNode(false).ok, false);
    assert.deepEqual(clone(context.node.properties), before);
    assert.throws(() => context.api.workflowDslFromGraph());
    assert.deepEqual(clone(context.node.properties), before);
    elements.get('node-' + invalidField).value = invalidField === 'http-body' ? 'null' : '20';
    assert.equal(context.api.syncInspectorToSelectedNode(false).ok, true);
    assert.equal(context.node.properties.action.prompt, 'updated');
    assert.equal(context.node.properties.retry.max_attempts, 3);
    assert.equal(context.node.properties.retry.backoff_ms, invalidField === 'retry-backoff' ? 20 : 10);
    assert.equal(context.node.properties.timeout_ms, invalidField === 'timeout' ? 20 : 600);
    assert.deepEqual(clone(context.node.properties.connector.request), invalidField === 'http-body'
      ? {url:'https://example.invalid/read',body:null} : {url:'https://example.invalid/read'});
  }
});

test('clearing declared JSON is explicit rather than silently keeping a hidden payload', () => {
  for (const [field,original,recovery] of [['body',{send:true},/null/],['headers',{'X-Example':'value'},/\{\}/]]) {
    const connector = binding({url:'https://example.invalid/send',[field]:original});
    const context = setup(connector);
    context.field(field).value = '';
    const result = context.api.syncInspectorToSelectedNode(false);
    assert.equal(result.ok, false);
    assert.match(result.error, recovery);
    assert.deepEqual(clone(context.node.properties.connector), connector);
    context.field(field).value = field === 'body' ? 'null' : '{}';
    assert.equal(context.api.syncInspectorToSelectedNode(false).ok, true);
    assert.deepEqual(exported(context).request[field], field === 'body' ? null : {});
  }
});

test('selection changes cannot reuse another node snapshot or edit assertion bindings', () => {
  const context = setup(binding({url:'https://example.invalid/first'}));
  const second = {title:'Other',properties:{workflow_node_id:'other',node_type:'tool_call',
    connector:binding({url:'https://example.invalid/second',body:{second:true}})}};
  context.api.renderInspector(second);
  assert.equal(context.api.syncInspectorToSelectedNode(false).ok, true);
  assert.deepEqual(clone(second.properties.connector), binding({url:'https://example.invalid/second',body:{second:true}}));
  const check = {id:'http_assert',kind:'http_assert',request:{url:'https://example.invalid/check'},assertions:[{path:'/ready',equals:true}]};
  second.properties.connector = clone(check);
  context.api.renderInspector(second);
  context.field('body').value = '{"forbidden":true}';
  assert.equal(context.api.syncInspectorToSelectedNode(false).ok, true);
  assert.deepEqual(clone(second.properties.connector), check);
});

test('empty declared method, timeout and URL have explicit recovery and never partially apply', () => {
  for (const [field,recovery] of [['method',/GET/],['timeout',/0/],['url',/URL/]]) {
    const connector = binding({method:'POST',url:'https://example.invalid/send',timeout_ms:1000});
    const context = setup(connector);
    context.field(field).value = '';
    const result = context.api.syncInspectorToSelectedNode(false);
    assert.equal(result.ok, false);
    assert.match(result.error, recovery);
    assert.deepEqual(clone(context.node.properties.connector), connector);
  }
});
