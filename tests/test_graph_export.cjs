const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {spawnSync} = require('node:child_process');
const vm = require('node:vm');
const test = require('node:test');

const root = path.resolve(__dirname, '..');
const source = fs.readFileSync(path.join(root, 'web/app.js'), 'utf8');
const vendor = fs.readFileSync(path.join(root, 'web/vendor/litegraph-0.7.18/litegraph.min.js'), 'utf8');
const fixture = JSON.parse(fs.readFileSync(path.join(root, 'examples/workflows/approval-flow.workflow.json'), 'utf8'));
const clone = value => JSON.parse(JSON.stringify(value));

class Element {
  constructor() { this._value = ''; this.textContent = ''; this.children = []; this.classList = {add() {}}; }
  set value(value) { this._value = value == null ? '' : String(value); }
  get value() { return this._value; }
  appendChild(child) { this.children.push(child); }
  replaceChildren(...children) { this.children = children; this.textContent = ''; }
  set innerHTML(value) { assert.equal(value, ''); this.children = []; }
}

function setup() {
  const context = vm.createContext({console: {log() {}, warn() {}, error() {}}, setTimeout, clearTimeout});
  vm.runInContext(vendor, context);
  const elements = new Map();
  const downloads = [];
  let blob;
  context.window = {addEventListener() {}, requestAnimationFrame() {}};
  context.document = {
    getElementById(id) { if (!elements.has(id)) elements.set(id, new Element()); return elements.get(id); },
    createElement(tag) {
      if (tag !== 'a') return new Element();
      return {click() { downloads.push({filename:this.download, document:JSON.parse(blob.parts.join(''))}); }};
    },
  };
  context.Blob = class {constructor(parts) { this.parts = parts; }};
  context.URL = {createObjectURL(value) { blob = value; return 'blob:local-test'; }, revokeObjectURL() {}};
  const expose = `window.graphTest = {cacheElements, registerNodeTypes, saveGraph, saveWorkflow, exportHttpDraft, renderInspector, updateSelectedNode, workflowDslFromGraph, workflowFromEditor, exactIntegerInput,
    get graph() {return graph;}, get source() {return currentWorkflowDsl;},
    addType(type) {const node=LiteGraph.createNode('skill2workflow/'+type);
      node.properties.workflow_node_id='test_'+type; graph.add(node); return node;},
    load(workflow) {currentWorkflowDsl=deepClone(workflow); currentWorkflow=deepClone(workflow.workflow);
      graph=new LGraph(); graph.configure(workflowDslToLiteGraph(currentWorkflowDsl));},
    loadGraph(document) {currentWorkflowDsl=document.extra.source_workflow ? deepClone(document.extra.source_workflow) : null;
      currentWorkflow=deepClone(document.workflow); graph=new LGraph(); graph.configure(deepClone(document));}};`;
  assert.match(source, /\}\)\(\);\s*$/);
  require('./load_editor_json.js')(context);
  vm.runInContext(source.replace(/\}\)\(\);\s*$/, expose + '\n})();'), context);
  const api = context.window.graphTest;
  api.cacheElements();
  api.registerNodeTypes();
  api.load(fixture);
  return {api, downloads, elements, node:id => api.graph._nodes.find(node => node.properties.workflow_node_id === id),
    save() { api.saveGraph(); return downloads.at(-1)?.document; }};
}

function writeBack(graph, workflow=fixture, extraArgs=[]) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'skill2workflow-graph-test-'));
  try {
    const original = path.join(directory, 'workflow.json');
    const input = path.join(directory, 'graph.json');
    const output = path.join(directory, 'updated.json');
    fs.writeFileSync(original, JSON.stringify(workflow));
    fs.writeFileSync(input, JSON.stringify(graph));
    const result = spawnSync(process.env.SKILL2WORKFLOW_TEST_PYTHON || 'python3',
      ['-m', 'skill2workflow.cli', 'write-back', original, input, '-o', output, ...extraArgs],
      {cwd:root, env:{...process.env, PYTHONPATH:path.join(root, 'src')}, encoding:'utf8'});
    if (result.error) throw result.error;
    return {status:result.status, message:result.stdout + result.stderr,
      workflow:fs.existsSync(output) ? JSON.parse(fs.readFileSync(output, 'utf8')) : null};
  } finally { fs.rmSync(directory, {recursive:true, force:true}); }
}

test('decision branches keep separate real LiteGraph ports and survive CLI write-back', () => {
  const workflow = JSON.parse(fs.readFileSync(path.join(root, 'examples/workflows/risk-routing.workflow.json'), 'utf8'));
  const context = setup();
  context.api.load(workflow);
  const route = context.api.graph._nodes.find(node => node.properties.node_type === 'decision');
  assert.ok(route, 'decision is a registered node type');
  assert.deepEqual(Array.from(route.outputs, output => output.name), ['branch_0', 'branch_1', 'default']);
  const graph = context.save();
  const result = writeBack(graph, workflow);
  assert.equal(result.status, 0, result.message);
  assert.deepEqual(result.workflow, workflow);
  const branch = graph.links.find(link => link[1] === route.id && link[2] === 0);
  branch[2] = 2;
  assert.notEqual(writeBack(graph, workflow).status, 0);
});

test('browser export and real CLI write-back agree on imported HTTP policy edits', () => {
  for (const configured of [false, true]) {
    const workflow = clone(fixture);
    const item = workflow.nodes.find(node => node.type === 'step');
    item.type = 'tool_call';
    item.connector = {id:'http',kind:'http',request:{url:'https://example.invalid/read'}};
    if (configured) Object.assign(item.connector.request, {response_mode:'metadata',allowed_origins:['https://example.invalid']});
    const initial = setup(); initial.api.load(workflow); const graph = initial.save();
    const visual = graph.nodes.find(node => node.properties.workflow_node_id === item.id);
    Object.assign(visual.properties.connector.request, {response_mode:'full',allowed_origins:['https://api.example.invalid']});
    const imported = setup(); imported.api.loadGraph(graph);
    const browser = clone(imported.api.workflowDslFromGraph());
    const cli = writeBack(graph, workflow);
    assert.equal(cli.status, 0, cli.message);
    assert.deepEqual(browser, cli.workflow);
    assert.deepEqual(clone(imported.api.source), workflow);
  }
});

test('exact integer text in unvisited graph nodes reproduces the browser DSL in the real CLI', () => {
  const w=clone(fixture), item=w.nodes.find(n=>n.type==='step');
  item.type='tool_call';delete item.retry;
  item.connector={id:'http',kind:'http',request:{url:'https://example.invalid',timeout_ms:'5e2'}};
  const ui=setup();ui.api.load(w);const graph=ui.save();
  const props=graph.nodes.find(n=>n.properties.workflow_node_id===item.id).properties;
  props.retry={max_attempts:'2.0',backoff_ms:'1250e-1'};props.declare_retry=true;props.timeout_ms='8.64e5';
  ui.api.loadGraph(graph);
  const saved=ui.save(), edited=clone(ui.api.workflowDslFromGraph()), cli=writeBack(saved,w);
  const node=edited.nodes.find(n=>n.id===item.id);
  assert.deepEqual(node.retry,{max_attempts:2,backoff_ms:125});
  assert.equal(node.timeout_ms,864000);
  assert.equal(node.connector.request.timeout_ms,'5e2','unchanged legacy HTTP timeout is not a graph edit');
  assert.equal(cli.status,1);
  assert.match(cli.message,/timeout_ms/);
  const recovered=writeBack(saved,w,['--export-draft']);
  assert.equal(recovered.status,0,recovered.message);
  assert.deepEqual(recovered.workflow,edited);assert.deepEqual(saved.extra.source_workflow,edited);
});

test('editor and Python agree on the portable integer text boundary',()=>{
  const {api}=setup();
  const corpus=['', '.', '-0', '1.', '.2e1', '1_0', '１０', '1\n', '+2', ' 2', '1e', '.1e1',
    '0'.repeat(255)+'1', '0'.repeat(256)+'1', '-0.0e'+'9'.repeat(240)];
  for(const coefficient of ['0', '-00.00', '.01', '0002.5000', '-1', '9007199254740991', '9007199254740992',
    '90071992547409910', '1.0000000000000001']){
    for(const exponent of ['+00', '1', '-1', '-02', '15', '99999999999999999', '-99999999999999999']){
      corpus.push(coefficient+'E'+exponent);
    }
  }
  const result=spawnSync(process.env.SKILL2WORKFLOW_TEST_PYTHON || 'python3', ['-c',
    'import json,sys;from skill2workflow.visualizer import editor_integer_text as parse;print(json.dumps([parse(v) for v in json.load(sys.stdin)]))'],
    {cwd:root,env:{...process.env,PYTHONPATH:path.join(root,'src')},input:JSON.stringify(corpus),encoding:'utf8',timeout:5000});
  assert.equal(result.status,0,result.stderr);
  assert.deepEqual(JSON.parse(result.stdout),corpus.map(value=>api.exactIntegerInput(value)));
});

test('selecting a node cannot turn an invalid retry or deadline into an integer or inheritance', () => {
  for(const [field,control] of [['timeout_ms','node-timeout'],['max_attempts','node-retry-max'],['backoff_ms','node-retry-backoff']]){
    for(const bad of [[1],[],'','1\n2']){
      const ui=setup(),item=fixture.nodes.find(n=>n.retry),node=ui.node(item.id);
      const holder=field==='timeout_ms'?node.properties:node.properties.retry;
      holder[field]=bad;
      assert.throws(()=>ui.api.workflowDslFromGraph());
      const input=ui.elements.get(control);
      // The native single-line input removes CR/LF when JS assigns its value.
      Object.defineProperty(input,'value',{get(){return this._value;},
        set(value){this._value=String(value ?? '').replace(/[\r\n]/g,'');}});
      ui.api.renderInspector(node);
      assert.equal(ui.save(),undefined,field+' '+JSON.stringify(bad));
      assert.deepEqual(clone(holder[field]),bad);
      input.value='1';ui.api.updateSelectedNode();
      const fixed=ui.save().extra.source_workflow.nodes.find(n=>n.id===item.id);
      assert.equal(field==='timeout_ms'?fixed.timeout_ms:fixed.retry[field],1);
    }
  }
});

test('legacy HTTP metadata requires explicit recovery export in the browser and CLI', () => {
  for (const value of [null, false, 0, ['https://example.invalid/not-a-string'], {b:[true],a:1}]) {
    const workflow=clone(fixture), item=workflow.nodes[1]; item.type='tool_call';
    item.connector={id:'http',kind:'http',request:{method:value,url:value,headers:value}};
    const ui=setup(); ui.api.load(workflow); ui.api.renderInspector(ui.node(item.id));
    assert.equal(ui.elements.get('http-url-feedback').hidden,false);
    const expected=clone(workflow);
    ui.node('start').title=expected.nodes.find(n=>n.id==='start').title='Reviewed title';
    assert.equal(ui.api.workflowFromEditor(), null);
    assert.deepEqual(clone(ui.api.workflowFromEditor(true)),expected);
    const saved=ui.save(); assert.deepEqual(saved.extra.source_workflow,expected);
    assert.equal(writeBack(saved,workflow).status,1);
    const cli=writeBack(saved,workflow,["--export-draft"]);
    assert.equal(cli.status,0,cli.message); assert.deepEqual(cli.workflow,expected);
    assert.deepEqual(clone(ui.api.source),workflow);
  }
});

test('a displayed non-text HTTP value is not an implicit string edit; a typed replacement is', () => {
  const workflow=clone(fixture), item=workflow.nodes[1]; item.type='tool_call';
  item.connector={id:'http',kind:'http',request:{method:['POST'],url:['https://example.invalid/request'],headers:null}};
  const ui=setup(); ui.api.load(workflow); ui.api.renderInspector(ui.node(item.id));
  const method=ui.elements.get('node-http-method'), url=ui.elements.get('node-http-url');
  assert.equal(method.value,''); assert.equal(url.value,'');
  assert.match(method.placeholder,/non-text/i); assert.match(url.placeholder,/non-text/i);
  url.value=item.connector.request.url[0]; ui.api.updateSelectedNode();
  method.value='POST'; ui.api.updateSelectedNode();
  const expected=clone(workflow);
  expected.nodes[1].connector.request={method:'POST',url:url.value,headers:null};
  assert.equal(ui.api.workflowFromEditor(),null);
  assert.deepEqual(clone(ui.api.workflowFromEditor(true)),expected);
  assert.deepEqual(writeBack(ui.save(),workflow,["--export-draft"]).workflow,expected);
  assert.deepEqual(clone(ui.api.source),workflow);
});

test('an ill-typed HTTP metadata edit stays in the recovery graph, not the embedded or exported DSL', () => {
  for(const [key,value] of [['url',['https://private-canary.invalid']],['method',['POST']],['headers',null]]){
    const workflow=clone(fixture),item=workflow.nodes[1];item.type='tool_call';
    item.connector={id:'http',kind:'http',request:{url:'https://example.invalid',method:'GET',headers:{}}};
    const ui=setup();ui.api.load(workflow);
    ui.node(item.id).properties.connector.request[key]=value;
    assert.throws(()=>ui.api.workflowDslFromGraph(),new RegExp('connector.request.'+key));
    const saved=ui.save();
    assert.deepEqual(saved.nodes.find(n=>n.properties.workflow_node_id===item.id).properties.connector.request[key],value);
    assert.deepEqual(saved.extra.source_workflow,workflow);
    const cli=writeBack(saved,workflow);assert.equal(cli.status,1);assert.equal(cli.workflow,null);
    assert.match(cli.message,new RegExp('connector.request.'+key));assert.doesNotMatch(cli.message,/private-canary/);
    ui.node(item.id).properties.connector.request[key]=key==='headers'?{'X-Reviewed':'yes'}:'reviewed';
    if(key==='url')ui.node(item.id).properties.connector.request.url='https://example.invalid/reviewed';
    const fixed=ui.save(),result=writeBack(fixed,workflow);
    assert.equal(result.status,0,result.message);assert.deepEqual(result.workflow,fixed.extra.source_workflow);
  }
});

test('recovery graph retains malformed HTTP policy and real CLI accepts its corrected version', () => {
  const workflow=clone(fixture), item=workflow.nodes[1];item.type='tool_call';
  item.connector={id:'http',kind:'http',request:{url:'https://example.invalid',response_mode:'metadata',allowed_origins:['https://example.invalid']}};
  const initial=setup();initial.api.load(workflow);const graph=initial.save();
  graph.nodes.find(node=>node.properties.workflow_node_id===item.id).properties.connector.request.response_mode='invalid';
  const imported=setup();imported.api.loadGraph(graph);const saved=imported.save();
  assert.ok(saved);assert.match(imported.elements.get('status-pill').textContent,/HTTP policy invalid/i);
  assert.deepEqual(saved.extra.source_workflow,workflow);
  const rejected=writeBack(saved,workflow);assert.equal(rejected.status,1);assert.match(rejected.message,/response_mode/);
  saved.nodes.find(node=>node.properties.workflow_node_id===item.id).properties.connector.request.response_mode='full';
  const repaired=writeBack(saved,workflow);assert.equal(repaired.status,0,repaired.message);
  assert.equal(repaired.workflow.nodes[1].connector.request.response_mode,'full');
});

test('Save Graph materializes titles omitted by the real pinned LiteGraph serializer', () => {
  const context = setup();
  const raw = clone(context.api.graph.serialize());
  assert.equal(raw.nodes.find(node => node.properties.workflow_node_id === 'start').title, undefined);
  const exported = context.save();
  for (const node of exported.nodes) {
    assert.equal(node.title, context.api.graph.getNodeById(node.id).title);
  }
  const result = writeBack(exported);
  assert.equal(result.status, 0, result.message);
  assert.deepEqual(result.workflow, fixture);
});

test('custom and type-default title edits survive CLI write-back without changing execution fields', () => {
  const context = setup();
  const before = clone(context.api.source);
  const step = context.api.graph._nodes.find(node => node.properties.node_type === 'step');
  step.title = 'Step';
  context.node('start').title = '开始 العربية 😀 <script>literal</script>';
  const exported = context.save();
  const result = writeBack(exported);
  assert.equal(result.status, 0, result.message);
  const expected = clone(fixture);
  expected.nodes.find(node => node.id === step.properties.workflow_node_id).title = 'Step';
  expected.nodes.find(node => node.id === 'start').title = context.node('start').title;
  assert.deepEqual(result.workflow, expected);
  assert.deepEqual(exported.extra.source_workflow, expected);
  assert.deepEqual(clone(context.api.source), before);
});

test('all registered types retain explicit titles even in graph-only exports', () => {
  const context = setup();
  context.api.loadGraph({workflow:clone(fixture.workflow),extra:{},nodes:[],links:[]});
  const types = ['start','step','human_gate','tool_call','verification','instruction','failure','end'];
  for (const type of types) {
    context.api.addType(type);
  }
  assert.ok(context.api.graph.serialize().nodes.every(node => node.title === undefined));
  const exported = context.save();
  assert.equal(exported.nodes.length, types.length);
  assert.equal(exported.extra.source_workflow, undefined);
  for (const node of exported.nodes) assert.equal(node.title, context.api.graph.getNodeById(node.id).title);
});

test('repeated Save Graph and reload preserves titles, bindings and topology', () => {
  const context = setup();
  for (let index=0; index<3; index++) {
    const graph = context.save();
    const result = writeBack(graph);
    assert.equal(result.status, 0, result.message);
    assert.deepEqual(result.workflow, fixture);
    context.api.loadGraph(graph);
  }
});

test('title completion never repairs explicit blanks, changed identities or topology', () => {
  const context = setup();
  context.node('start').title = '';
  const empty = context.save();
  assert.equal(empty.nodes.find(node => node.properties.workflow_node_id === 'start').title, '');
  const result = writeBack(empty);
  assert.equal(result.status, 1);
  assert.match(result.message, /title must not be empty/);
  context.node('start').title = 'Start';
  const graph = context.save();
  const topology = clone(graph);
  topology.links.pop();
  assert.match(writeBack(topology).message, /graph topology does not match/);
  const identity = clone(graph);
  identity.nodes[0].properties.workflow_node_id = 'forged';
  assert.match(writeBack(identity).message, /graph node set does not match/);
});

test('a graph with changed node set is saved for recovery and rejected by real CLI write-back', () => {
  for (const action of ['add', 'remove']) {
    const context = setup();
    if (action === 'add') context.api.addType('step');
    else context.api.graph.remove(context.node('end'));
    const graph = context.save();
    assert.ok(graph, action);
    assert.match(context.elements.get('status-pill').textContent, /graph saved.*node mismatch/i);
    const result = writeBack(graph);
    assert.equal(result.status, 1, action);
    assert.match(result.message, /graph node set does not match workflow DSL/, action);
  }
});

test('real CLI refuses explicit node type conflicts and accepts omitted legacy metadata', () => {
  const context=setup();const base=context.save();
  for(const change of ['graph_type','property_type','both']){
    const graph=clone(base);const node=graph.nodes.find(item=>item.properties.workflow_node_id===fixture.nodes[1].id);
    if(change==='graph_type'||change==='both')node.type='skill2workflow/tool_call';
    if(change==='property_type'||change==='both')node.properties.node_type='tool_call';
    const result=writeBack(graph);assert.equal(result.status,1,change);assert.match(result.message,/node type.*workflow DSL/i);
  }
  const legacy=clone(base);for(const node of legacy.nodes){delete node.type;delete node.properties.node_type;}
  const result=writeBack(legacy);assert.equal(result.status,0,result.message);assert.deepEqual(result.workflow,fixture);
});

test('real CLI preserves omitted HTTP request fields from the source workflow', () => {
  const workflow=clone(fixture),node=workflow.nodes[1];node.type='tool_call';
  node.connector={id:'http',kind:'http',request:{url:'https://example.invalid/read',method:'POST',
    headers:{'X-Synthetic':'value'},body:{message:'synthetic'},timeout_ms:1000,allowed_origins:['https://example.invalid']}};
  const context=setup();context.api.load(workflow);const original=context.save();
  for(const missing of ['request','null','url','body','allowed_origins']){
    const graph=clone(original),binding=graph.nodes.find(n=>n.properties.workflow_node_id===node.id).properties.connector;
    if(missing==='request')delete binding.request;
    else if(missing==='null')binding.request=null;
    else delete binding.request[missing];
    const result=writeBack(graph,workflow);assert.equal(result.status,0,missing+': '+result.message);
    assert.deepEqual(result.workflow,workflow,missing);
  }
});

test('special node identifiers survive browser export and real CLI write-back', () => {
  for (const id of ['__proto__', 'constructor', 'toString']) {
    const workflow=clone(fixture), old=workflow.nodes[1].id;workflow.nodes[1].id=id;
    if(workflow.entry===old)workflow.entry=id;
    for(const node of workflow.nodes)for(const key of ['on_success','on_failure','on_fallback'])if(node[key]===old)node[key]=id;
    for(const edge of workflow.edges){if(edge.from===old)edge.from=id;if(edge.to===old)edge.to=id;}
    const context=setup();context.api.load(workflow);const graph=context.save();
    assert.ok(graph,id);const result=writeBack(graph,workflow);
    assert.equal(result.status,0,id+': '+result.message);assert.deepEqual(result.workflow,workflow,id);
  }
});

test('fallback transitions retain their own slot through browser export and CLI write-back', () => {
  for(const failure of [true,false]){
    const workflow=clone(fixture),node=workflow.nodes[4];node.type='tool_call';node.connector={id:'http',kind:'http',request:{url:'https://example.invalid'}};
    node.on_fallback=workflow.nodes[1].id;
    if(!failure){delete node.on_failure;workflow.edges=workflow.edges.filter(edge=>!(edge.from===node.id&&edge.label==='failure'));}
    workflow.edges.push({id:'fallback-edge',from:node.id,to:node.on_fallback,label:'fallback'});
    const context=setup();context.api.load(workflow);const graph=context.save();assert.ok(graph);
    const graphNode=graph.nodes.find(item=>item.properties.workflow_node_id===node.id);
    assert.deepEqual(graphNode.outputs.map(output=>output.name),failure?['success','failure','fallback']:['success','fallback']);
    const link=graph.links.find(item=>item[1]===graphNode.id&&item[2]===graphNode.outputs.length-1);
    assert.ok(link,'fallback link');
    const result=writeBack(graph,workflow);assert.equal(result.status,0,result.message);assert.deepEqual(result.workflow,workflow);
  }
});

test('graph-only recovery includes derived fallback links when explicit edges are absent', () => {
  const workflow=clone(fixture),node=workflow.nodes[4];node.type='tool_call';node.connector={id:'http',kind:'http',request:{url:'https://example.invalid'}};
  node.on_fallback=workflow.nodes[1].id;workflow.edges=[];
  const context=setup();context.api.load(workflow);const graph=context.save();assert.ok(graph);
  const graphNode=graph.nodes.find(item=>item.properties.workflow_node_id===node.id);
  const slot=graphNode.outputs.findIndex(output=>output.name==='fallback');assert.ok(slot>=0);
  assert.ok(graph.links.some(link=>link[1]===graphNode.id&&link[2]===slot));
  assert.equal(context.elements.get('status-pill').textContent,'Graph saved');
});

test('legacy failure and fallback edge labels round-trip through the real CLI unchanged', () => {
  for(const branch of ['failure','fallback'])for(const label of [null,'next','legacy_hint']){
    const workflow=clone(fixture),node=workflow.nodes[4];node.type='tool_call';node.connector={id:'http',kind:'http',request:{url:'https://example.invalid'}};
    let edge;
    if(branch==='fallback'){
      node.on_fallback=workflow.nodes[1].id;edge={id:'fallback-edge',from:node.id,to:node.on_fallback};workflow.edges.push(edge);
    }else{edge=workflow.edges.find(item=>item.from===node.id&&item.label==='failure');delete edge.label;}
    if(label!==null)edge.label=label;
    const context=setup();context.api.load(workflow);const graph=context.save();
    assert.equal(context.elements.get('status-pill').textContent,'Graph saved',branch+' '+label);
    const result=writeBack(graph,workflow);assert.equal(result.status,0,branch+' '+label+': '+result.message);
    assert.deepEqual(result.workflow,workflow,branch+' '+label);
  }
});

test('real CLI accepts recovery and failure targets for existing graph branches', () => {
  for(const branch of ['failure-to-recovery','success-to-failure']){
    const workflow=clone(fixture),node=workflow.nodes[4];node.type='tool_call';node.connector={id:'http',kind:'http',request:{url:'https://example.invalid'}};
    if(branch==='failure-to-recovery'){
      const edge=workflow.edges.find(e=>e.from===node.id&&e.label==='failure');node.on_failure=workflow.nodes[1].id;edge.to=node.on_failure;
    }else{
      const edge=workflow.edges.find(e=>e.from===node.id&&e.to===node.on_success);node.on_fallback=node.on_success;
      workflow.edges.push({id:'fallback-edge',from:node.id,to:node.on_fallback,label:'fallback'});
      node.on_success='failure';edge.to='failure';edge.label='success';
    }
    const context=setup();context.api.load(workflow);const graph=context.save();assert.ok(graph,branch);
    const result=writeBack(graph,workflow);assert.equal(result.status,0,branch+': '+result.message);assert.deepEqual(result.workflow,workflow,branch);
  }
});

test('invalid inspector input blocks graph download and valid saves announce success', () => {
  for (const graphOnly of [false,true]) {
    const context = setup();
    const document = context.save();
    assert.equal(context.elements.get('status-pill').textContent, 'Graph saved');
    assert.equal(context.downloads.length, 1);
    if (graphOnly) {
      delete document.extra.source_workflow;
      context.api.loadGraph(document);
    }
    const node = context.api.graph._nodes.find(node => node.properties.node_type === 'step');
    node.properties.connector = {id:'http',kind:'http',request:{url:'https://example.invalid'}};
    context.api.renderInspector(node);
    context.elements.get('node-http-body').value = '{';
    context.api.saveGraph();
    assert.equal(context.downloads.length, 1);
    assert.equal(context.elements.get('status-pill').textContent, 'Invalid DSL');
  }
});

test('graph-only download cannot silently discard invalid input after selecting another node', () => {
  const context = setup();const graph = context.save();delete graph.extra.source_workflow;
  context.api.loadGraph(graph);
  const node = context.api.graph._nodes.find(item => item.properties.node_type === 'step');
  node.properties.connector = {id:'http',kind:'http',request:{url:'https://example.invalid'}};
  context.api.renderInspector(node);
  context.elements.get('node-http-body').value = '{';context.api.updateSelectedNode();
  context.api.renderInspector(null);context.api.saveGraph();
  assert.equal(context.downloads.length,1);assert.notEqual(context.elements.get('status-pill').textContent,'Graph saved');
  context.api.renderInspector(node);assert.equal(context.elements.get('node-http-body').value,'{');
  context.elements.get('node-http-body').value = 'null';context.api.updateSelectedNode();context.api.saveGraph();
  assert.equal(context.downloads.length,2);assert.equal(context.elements.get('status-pill').textContent,'Graph saved');
});

test('graph-only direct save keeps invalid HTTP JSON private and recoverable across selection', () => {
  const context=setup();const graph=context.save();delete graph.extra.source_workflow;context.api.loadGraph(graph);
  const node=context.api.graph._nodes.find(item=>item.properties.node_type==='step');
  node.properties.connector={id:'http',kind:'http',request:{url:'https://example.invalid'}};
  context.api.renderInspector(node);context.elements.get('node-http-body').value='private-value-canary';
  context.api.saveGraph();assert.equal(context.downloads.length,1);
  const message=context.elements.get('validation-list').children.map(item=>item.textContent).join(' ');
  assert.match(message,/Body JSON must be valid JSON/);assert.doesNotMatch(message,/private-value-canary|unexpected token/i);
  context.api.renderInspector(null);context.api.renderInspector(node);
  assert.equal(context.elements.get('node-http-body').value,'private-value-canary');
  context.elements.get('node-http-body').value='null';context.api.updateSelectedNode();context.api.saveGraph();
  assert.equal(context.downloads.length,2);assert.equal(context.elements.get('status-pill').textContent,'Graph saved');
});

test('Save Graph synchronizes pending allowlisted form edits before serialization', () => {
  for (const graphOnly of [false,true]) {
    const context = setup();
    if (graphOnly) {
      const document = context.save();
      delete document.extra.source_workflow;
      context.api.loadGraph(document);
    }
    const node = context.api.graph._nodes.find(node => node.properties.node_type === 'step');
    context.api.renderInspector(node);
    context.elements.get('node-timeout').value = '1234';
    context.elements.get('node-retry-backoff').value = '25';
    const graph = context.save();
    const exported = graph.nodes.find(item => item.id === node.id);
    assert.equal(exported.properties.timeout_ms, 1234);
    assert.equal(exported.properties.retry.backoff_ms, 25);
    const result = writeBack(graph);
    assert.equal(result.status, 0, result.message);
    const expected = clone(fixture);
    const changed = expected.nodes.find(item => item.id === node.properties.workflow_node_id);
    changed.timeout_ms = 1234;
    changed.retry.backoff_ms = 25;
    assert.deepEqual(result.workflow, expected);
    if (!graphOnly) assert.deepEqual(result.workflow, graph.extra.source_workflow);
  }
});

test('workflow input contracts survive browser graph save and strict CLI write-back', () => {
  const context = setup();
  const workflow = clone(fixture);
  workflow.input_schema = {type:'object',properties:{record_id:{type:'string',minLength:1}},
    required:['record_id'],additionalProperties:false};
  context.api.load(workflow);
  const graph = context.save();
  assert.deepEqual(graph.extra.source_workflow.input_schema, workflow.input_schema);
  const result = writeBack(graph, workflow);
  assert.equal(result.status, 0, result.message);
  assert.deepEqual(result.workflow, workflow);
  assert.deepEqual(clone(context.api.source), workflow);
});

test('repairing a URL preserves literal node text across inspector, export and CLI write-back', () => {
  const workflow = JSON.parse(fs.readFileSync(path.join(root, 'examples/workflows/http-action-flow.workflow.json')));
  const step = workflow.nodes.find(node => node.connector?.id === 'http');
  step.title = ' Send\r\nsummary ';
  step.description = 'First\r\nSecond\rThird';
  step.action.instruction = 'Send\r\nthe report';
  step.action.prompt = null;
  const ui = setup();
  ui.api.load(workflow);
  // Model the values DOM controls return after sanitizing their assigned text.
  for (const id of ['node-title', 'node-description', 'node-action']) {
    const element = ui.elements.get(id);
    Object.defineProperty(element, 'value', {
      get() { return this._value; },
      set(value) {
        this._value = id === 'node-title' ? String(value).replace(/[\r\n]/g, '') : String(value).replace(/\r\n?/g, '\n');
      },
    });
  }
  ui.api.renderInspector(ui.node(step.id));
  const textControls = ['node-title', 'node-description', 'node-action'].map(id => ui.elements.get(id));
  const displayed = textControls.map(control => control.value);
  const url = 'https://example.invalid/review';
  ui.elements.get('node-http-url').value = url;
  ui.api.updateSelectedNode();
  const expected = clone(workflow);
  const edited = expected.nodes.find(node => node.id === step.id);
  edited.connector.request.url = url;
  function checkRoundTrip() {
    const graph = ui.save();
    assert.deepEqual(graph.extra.source_workflow, expected);
    const result = writeBack(graph, workflow);
    assert.equal(result.status, 0, result.message);
    assert.deepEqual(result.workflow, expected);
  }
  checkRoundTrip();
  ui.elements.get('node-action').value = 'Revised instruction';
  ui.elements.get('node-title').value = 'Revised title';
  ui.elements.get('node-description').value = 'Revised description';
  ui.api.updateSelectedNode();
  edited.action.instruction = 'Revised instruction';
  edited.title = 'Revised title';
  edited.description = 'Revised description';
  checkRoundTrip();

  textControls.forEach((control, index) => { control.value = displayed[index]; });
  ui.api.updateSelectedNode();
  Object.assign(edited, {title: step.title, description: step.description, action: step.action});
  checkRoundTrip();
});

test('legacy HTTP field types require explicit draft export and survive unrelated edits', async () => {
  const ui = setup();
  const workflow = JSON.parse(fs.readFileSync(path.join(root, 'examples/workflows/http-action-flow.workflow.json'), 'utf8'));
  const step = workflow.nodes.find(node => node.connector?.id === 'http');
  Object.assign(step.connector.request, {method:false, headers:null});
  ui.api.load(workflow);
  const edited = ui.node(step.id);
  edited.title = 'Edited only the title';
  await ui.api.saveWorkflow();
  assert.equal(ui.downloads.length, 0);
  ui.api.exportHttpDraft();
  assert.equal(ui.downloads.length, 1);
  const exported = ui.downloads[0];
  assert.match(exported.filename, /\.draft\.json$/);
  const actual = exported.document.nodes.find(node => node.id === step.id);
  assert.strictEqual(actual.connector.request.method, false);
  assert.strictEqual(actual.connector.request.headers, null);
  assert.equal(actual.title, edited.title);
  assert.deepEqual(clone(ui.api.source), workflow);
  edited.properties.connector.request.method = 0;
  ui.api.exportHttpDraft();
  assert.equal(ui.downloads.length, 1);
});
