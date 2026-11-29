const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const source = fs.readFileSync(process.env.S2W_EDITOR_MODULE || path.join(__dirname, '../web/app.js'), 'utf8');
const html = fs.readFileSync(process.env.S2W_EDITOR_INDEX || path.join(__dirname, '../web/index.html'), 'utf8');
const clone = value => JSON.parse(JSON.stringify(value));

class Element {
  constructor(id) { this.id=id; this._value=''; this._text=''; this.writes=0; this.children=[]; this.attributes={}; this.classList={add(){},remove(){}}; }
  set value(value) { this._value=value == null ? '' : String(value); }
  get value() { return this._value; }
  set textContent(value) { this._text=String(value); this.writes++; }
  get textContent() { return this._text; }
  appendChild(child) { this.children.push(child); return child; }
  replaceChildren(...children) { this.children=children; }
  set innerHTML(value) { assert.equal(value, '', 'Guidance must never interpret markup'); this.children=[]; }
  setAttribute(name,value) { this.attributes[name]=value; }
  removeAttribute(name) { delete this.attributes[name]; }
}

function setup(type='step', connector) {
  const elements=new Map();
  const context=vm.createContext({setTimeout,clearTimeout,window:{addEventListener(){}},document:{
    getElementById(id) { if(!elements.has(id)) elements.set(id,new Element(id)); return elements.get(id); },
    createElement(tag) { return new Element(tag); },
  },fetch(){throw new Error('Execution notes must not request or resolve anything');}});
  const expose=`window.executionNoteTest={cacheElements,renderInspector,renderNodeExecutionNote,validateGraph,updateSelectedNode,workflowDslFromGraph,
    setContext(workflow,nodes){currentWorkflowDsl=workflow;graph={_nodes:nodes,links:{}};},
    get source(){return currentWorkflowDsl;}};`;
  vm.runInContext(source.replace(/\}\)\(\);\s*$/, expose+'\n})();'),context);
  const api=context.window.executionNoteTest;
  const nodeSource={id:'node',type,title:'Review',action:{instruction:'private-action-value-canary'}};
  if(connector) nodeSource.connector=clone(connector);
  const workflow={nodes:[nodeSource],edges:[]};
  const node={id:1,type:'skill2workflow/'+type,title:'Review',setDirtyCanvas(){},
    properties:{workflow_node_id:'node',node_type:type,action:clone(nodeSource.action)}};
  if(connector) node.properties.connector=clone(connector);
  api.setContext(workflow,[node]); api.cacheElements();
  return {api,node,workflow,elements,note:elements.get('node-execution-note')};
}

test('node behavior is an initially hidden, polite description associated with Type',()=>{
  const note=html.match(/<p\b[^>]*id="node-execution-note"[^>]*>/);
  assert.ok(note); assert.match(note[0],/\bhidden\b/); assert.match(note[0],/role="status"/);
  assert.match(note[0],/aria-live="polite"/); assert.match(note[0],/aria-atomic="true"/);
  assert.match(html.match(/<input\b[^>]*id="node-type"[^>]*>/)[0],/aria-describedby="node-execution-note"/);
});

test('known node types explain recording, decisions and terminal tracking without private values',()=>{
  for(const [type,phrase] of [['step','Records progress only'],['instruction','instruction text is not executed'],
    ['verification','does not check business results'],['human_gate','explicit approve or reject decision'],
    ['start','control flow'],['end','does not prove'],['failure','run as failed']]) {
    const ui=setup(type),before=clone({workflow:ui.workflow,properties:ui.node.properties});
    ui.api.renderInspector(ui.node);
    assert.equal(ui.note.hidden,false,type); assert.ok(ui.note.textContent.includes(phrase),type);
    assert.ok(!ui.note.textContent.includes('private-'),type);
    assert.deepEqual(clone({workflow:ui.workflow,properties:ui.node.properties}),before);
  }
});

test('connector notes describe attempts, executable assertions and explicit external registration',()=>{
  for(const [id,phrase] of [['http','HTTP request'],['http_assert','declared JSON assertions'],
    ['external_demo','explicitly registered connector'],['manual','requires a human gate']]) {
    const connector={id,kind:id,request:{url:'https://private.example/secret',headers:{Authorization:'private-header-canary'}},
      credentials:[{handle:'private-credential-canary'}],assertions:[{path:'/ready',equals:true}]};
    const ui=setup('tool_call',connector),before=clone(ui.node.properties);
    ui.api.renderInspector(ui.node);
    assert.ok(ui.note.textContent.includes(phrase),id);
    assert.ok(!ui.note.textContent.includes('private-'));
    assert.ok(!ui.note.textContent.includes('https://'));
    assert.deepEqual(clone(ui.node.properties),before);
  }
});

test('selection changes replace guidance and no selection clears and hides it',()=>{
  const ui=setup('verification'); ui.api.renderInspector(ui.node);
  assert.match(ui.note.textContent,/does not check business results/);
  ui.api.renderInspector(null); assert.equal(ui.note.hidden,true); assert.equal(ui.note.textContent,'');
  ui.node.type='skill2workflow/human_gate'; ui.node.properties.node_type='human_gate'; ui.workflow.nodes[0].type='human_gate';
  ui.api.renderInspector(ui.node); assert.match(ui.note.textContent,/approve or reject/);
  assert.doesNotMatch(ui.note.textContent,/business results/);
});

test('graph-only drafts cannot be presented as an authoritative execution plan',()=>{
  const ui=setup('verification'); ui.api.setContext(null,[ui.node]); ui.api.renderInspector(ui.node);
  assert.match(ui.note.textContent,/requires the source Workflow DSL/);
  assert.doesNotMatch(ui.note.textContent,/Records progress only/);
});

test('mismatched source type, connector, identity and duplicate identities never receive confident guidance',()=>{
  for(const mutate of [ui=>{ui.node.type='skill2workflow/step';},ui=>{ui.node.properties.node_type='step';},
    ui=>{ui.node.properties.workflow_node_id='different';},ui=>{ui.node.properties.connector.id='manual';},
    ui=>{ui.node.properties.connector.kind='different';},ui=>{ui.workflow.nodes.push(clone(ui.workflow.nodes[0]));},
    ui=>{ui.api.setContext(ui.workflow,[ui.node,{...ui.node,id:2}]);}]) {
    const ui=setup('tool_call',{id:'http',kind:'http'}); mutate(ui);
    const before=clone({source:ui.workflow,properties:ui.node.properties});
    ui.api.renderInspector(ui.node);
    assert.match(ui.note.textContent,/cannot be determined/);
    assert.deepEqual(clone({source:ui.workflow,properties:ui.node.properties}),before);
  }
});

test('validation refreshes stale guidance after a graph identity change without repairing it',()=>{
  const ui=setup('step'); ui.api.renderInspector(ui.node); assert.match(ui.note.textContent,/Records progress only/);
  ui.node.properties.node_type='human_gate'; ui.api.validateGraph();
  assert.match(ui.note.textContent,/cannot be determined/);
  assert.equal(ui.node.properties.node_type,'human_gate'); assert.equal(ui.workflow.nodes[0].type,'step');
});

test('uncommitted invalid HTTP edits are not applied or presented as request readiness',()=>{
  const ui=setup('tool_call',{id:'http',kind:'http'}); ui.api.renderInspector(ui.node);
  const note=ui.note.textContent;
  ui.elements.get('node-http-url').value='https://private.example/pending';
  ui.elements.get('node-http-body').value='{'; ui.api.updateSelectedNode();
  assert.equal(ui.note.textContent,note); assert.match(note,/No request is made here/);
  assert.deepEqual(clone(ui.node.properties.connector),{id:'http',kind:'http'});
  assert.throws(()=>ui.api.workflowDslFromGraph());
  ui.api.renderInspector(ui.node); assert.equal(ui.elements.get('node-http-body').value,'{');
  assert.equal(ui.note.textContent,note);
});

test('stable guidance is not re-announced on unrelated edits and uses only literal text',()=>{
  const ui=setup('step'); ui.node.title='<img src=x onerror=alert(1)>';
  ui.api.renderInspector(ui.node); const count=ui.note.writes;
  ui.api.renderNodeExecutionNote(ui.node); assert.equal(ui.note.writes,count);
  assert.ok(!ui.note.textContent.includes('<img'));
  ui.node.properties.workflow_node_id={toString:null};
  ui.api.renderNodeExecutionNote(ui.node); assert.match(ui.note.textContent,/cannot be determined/);
});

test('unsupported node types and ignored connector metadata have honest descriptions',()=>{
  const unsupported=setup('future_type'); unsupported.api.renderInspector(unsupported.node);
  assert.match(unsupported.note.textContent,/not supported by the editor/);
  const ignored=setup('verification',{id:'http',kind:'http'}); ignored.api.renderInspector(ignored.node);
  assert.match(ignored.note.textContent,/not dispatched/);
});
