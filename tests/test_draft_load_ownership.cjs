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
const copy = value => JSON.parse(JSON.stringify(value));
const draft = name => {const value=copy(fixture);value.workflow.name=name;return value;};
const deferred = () => {let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});return {promise,resolve,reject};};
const rawReply = raw => {const bytes=new TextEncoder().encode(raw);return {ok:true,text:async()=>raw,
  headers:{get:()=>String(bytes.length)},body:new ReadableStream({start(c){c.enqueue(bytes);c.close();}})};};
const reply = data => ({...rawReply(JSON.stringify(data)),json:async()=>data});
const compiled = name => ({workflow:draft(name),review:{schema_version:'skill2workflow-skill-compile-review-0.1.0',ordered_step_count:4,executable_node_count:4,human_gate_count:1,verification_node_count:0,hard_gate_count:1,notices:[]}});
class Element {
  constructor(){this.value='';this.textContent='';this.children=[];this.listeners={};this.dataset={};this.classList={add(){}};}
  addEventListener(type,listener){(this.listeners[type] ||= []).push(listener);}
  emit(type){for(const listener of this.listeners[type]||[])listener({target:this});}
  appendChild(child){this.children.push(child);}
  replaceChildren(...children){this.children=children;this.textContent='';}
  set innerHTML(value){assert.equal(value,'');this.children=[];}
}
function setup(fetcher=async()=>reply(draft('Example')),clock={setTimeout,clearTimeout}){
  const elements=new Map(),downloads=[];let blob;
  const context=vm.createContext({console:{log(){},warn(){},error(){}},setTimeout:clock.setTimeout,clearTimeout:clock.clearTimeout,TextEncoder,TextDecoder,AbortController,fetch:fetcher});
  vm.runInContext(vendor,context);
  const windowListeners={};
  context.window={addEventListener(type,listener){(windowListeners[type] ||= []).push(listener);},requestAnimationFrame(){},confirm(){return true;}};
  require('./load_editor_helper.cjs')(context);
  context.document={getElementById(id){if(!elements.has(id))elements.set(id,new Element());return elements.get(id);},
    createElement(tag){return tag==='a'?{click(){downloads.push({filename:this.download,document:JSON.parse(blob.parts.join(''))});}}:new Element();}};
  context.Blob=class {constructor(parts){this.parts=parts;}};
  context.URL={createObjectURL(value){blob=value;return 'blob:local-test';},revokeObjectURL(){}};
  const expose=`window.ownershipTest={cacheElements,registerNodeTypes,bindEvents,loadSelectedFile,loadSample,stageSelectedSkill,compileStagedSkill,loadDocument,renderInspector,workflowDslFromGraph,workflowFromEditor,saveWorkflow,saveGraph,validateCurrentWorkflow,connectionAllowed,
    parseDraftJson,get graph(){return graph;},get source(){return currentWorkflowDsl;},
    set inputReview(value){inputReview=value;},
    baseline(){markGraphDraftReference(false);},
    load(value){graph=new LGraph();bindDraftGraphChanges();loadDocument(value,'Loaded test draft');},
    empty(){graph=new LGraph();bindDraftGraphChanges();currentWorkflowDsl=null;}};`;
  require('./load_editor_json.js')(context);
  vm.runInContext(source.replace(/\}\)\(\);\s*$/,expose+'\n})();'),context);
  const api=context.window.ownershipTest;api.cacheElements();api.registerNodeTypes();api.load(draft('Original'));api.bindEvents();
  return {api,elements,context,windowListeners,downloads,snapshot:()=>JSON.stringify({workflow:api.source,graph:api.graph.serialize()}),
    feedback:()=>elements.get('skill-compile-feedback').textContent,
    json(text,name='selected.json'){return api.loadSelectedFile({target:{value:name,files:[{
      name,arrayBuffer:async()=>new TextEncoder().encode(await text).buffer,
    }]}});},
    async stage(text='---\nname: reviewed\n---\n## Steps\n1. Review\n'){
      const bytes=new TextEncoder().encode(text);await api.stageSelectedSkill({target:{value:'SKILL.md',files:[{size:bytes.length,arrayBuffer:async()=>bytes.buffer}]}});
    }};
}

function fallbackReply() {
  const w=draft('Generated fallback');
  w.nodes=[{id:'start',type:'start',on_success:'review'},{id:'review',type:'step',on_success:'end',on_failure:'failure'},
    {id:'failure',type:'failure'},{id:'end',type:'end'}];
  w.edges=[{id:'one',from:'start',to:'review'},{id:'two',from:'review',to:'end'},{id:'three',from:'review',to:'failure'}];
  return {workflow:w,review:{schema_version:'skill2workflow-skill-compile-review-0.1.0',ordered_step_count:0,
    executable_node_count:1,human_gate_count:0,verification_node_count:0,hard_gate_count:0,
    notices:['checklist_not_found','human_gate_not_inferred','verification_not_inferred']}};
}

test('a fallback is a choice, not a replacement; accepting consumes the same compile result once', async()=>{
  let calls=0; const ui=setup(async()=>{calls++;return reply(fallbackReply());});
  await ui.stage('# private narrative'); const before=ui.snapshot();
  await ui.api.compileStagedSkill();
  assert.equal(ui.snapshot(),before);
  const el=id=>ui.elements.get(id);
  assert.equal(el('compile-fallback-choice').hidden,false);
  assert.match(el('compile-fallback-message').textContent,/no authored steps.*draft.*unchanged/is);
  assert.doesNotMatch(el('compile-fallback-message').textContent,/private/);
  await ui.api.compileStagedSkill(); assert.equal(calls,1);
  el('keep-compile-draft').emit('click'); assert.equal(ui.snapshot(),before);
  assert.equal(el('compile-fallback-choice').hidden,true);
  assert.equal(el('compile-skill').disabled,false);
  el('use-compile-fallback').emit('click'); assert.equal(ui.snapshot(),before);
  await ui.api.compileStagedSkill(); el('use-compile-fallback').emit('click'); el('use-compile-fallback').emit('click');
  assert.equal(calls,2); assert.deepEqual(copy(ui.api.source),fallbackReply().workflow);
  assert.equal(el('compile-fallback-choice').hidden,true);assert.equal(el('compile-skill').disabled,true);
});

test('fallback choice never supersedes a new Skill, import, input or silent layout edit',async()=>{
  for(const change of ['skill','json','layout','input','clear','mappings']){
    const ui=setup(async()=>reply(fallbackReply())); await ui.stage();await ui.api.compileStagedSkill();
    if(change==='skill')await ui.stage('## Steps\n1. Prepare\n');
    if(change==='json')await ui.json(JSON.stringify(draft('New import')));
    if(change==='layout')ui.api.graph._nodes[0].pos[0]+=31;
    if(change==='input')ui.elements.get('draft-input-json').value='{"edited":true}';
    if(change==='clear')ui.elements.get('clear-draft-input').emit('click');
    if(change==='mappings')ui.elements.get('check-http-mappings').checked=true;
    const before=ui.snapshot();ui.elements.get('use-compile-fallback').emit('click');
    assert.equal(ui.snapshot(),before,change);assert.equal(ui.elements.get('compile-fallback-choice').hidden,true,change);
  }
});

test('contradictory zero-step review evidence cannot replace the current draft',async()=>{
  for(const change of ['omitted','false-notice','tool']){
    const result=fallbackReply();
    if(change==='omitted')result.review.notices=[];
    if(change==='false-notice')result.review.ordered_step_count=1;
    if(change==='tool')Object.assign(result.workflow.nodes[1],{type:'tool_call',connector:{id:'http',kind:'http'}});
    const ui=setup(async()=>reply(result));await ui.stage();const before=ui.snapshot();
    await ui.api.compileStagedSkill(); assert.equal(ui.snapshot(),before);
    assert.match(ui.feedback(),/invalid compiled draft/i);
  }
});

test('keeping a fallback preserves unfinished HTTP text, including a silent edit after the choice appears', async () => {
  const ui = setup(async () => reply(fallbackReply()));
  const {body, url} = openHttpInspector(ui);
  body.value = '{'; body.emit('input');
  url.value = 'https://example.invalid/pending'; url.emit('input');
  await ui.stage(); const before = ui.snapshot();
  await ui.api.compileStagedSkill();
  ui.elements.get('keep-compile-draft').emit('click');
  assert.equal(ui.snapshot(), before); assert.equal(body.value, '{');
  assert.equal(url.value, 'https://example.invalid/pending');
  assert.throws(() => ui.api.workflowDslFromGraph(), /pending invalid input/i);
  await ui.api.compileStagedSkill(); body.value = '{ ';
  ui.elements.get('use-compile-fallback').emit('click');
  assert.equal(ui.elements.get('compile-fallback-choice').hidden, true);
  assert.equal(ui.snapshot(), before); assert.equal(body.value, '{ ');
});

test('typing test input during the compile, or an unreadable graph at accept time, preserves the draft', async () => {
  const result = deferred(), ui = setup(() => result.promise);
  await ui.stage(); const before = ui.snapshot();
  const compiling = ui.api.compileStagedSkill();
  ui.elements.get('draft-input-json').value = '{"new":1}';
  result.resolve(reply(fallbackReply())); await compiling;
  assert.equal(ui.elements.get('compile-fallback-choice').hidden, true); assert.equal(ui.snapshot(), before);
  const next = setup(async () => reply(fallbackReply())); await next.stage(); await next.api.compileStagedSkill();
  const graph = next.api.graph; graph.serialize = () => {throw new Error('cannot serialize');};
  next.elements.get('use-compile-fallback').emit('click');
  assert.equal(next.api.graph, graph); assert.equal(next.elements.get('compile-fallback-choice').hidden, true);
});

test('an authored step with the fallback title still loads normally', async () => {
  const result = fallbackReply(); result.workflow.nodes[1].title = 'Review skill guidance';
  result.review.ordered_step_count = 1; result.review.notices.shift();
  const ui = setup(async () => reply(result)); await ui.stage(); await ui.api.compileStagedSkill();
  assert.deepEqual(copy(ui.api.source), result.workflow);
  assert.equal(ui.elements.get('compile-fallback-choice').hidden, true);
});

test('a sparse source-backed graph displays and re-exports the inherited approval and timeout',()=>{
  const w=draft('Sparse approval'), gate=w.nodes.find(n=>n.type==='human_gate');
  gate.timeout_ms=4200; gate.action.prompt='Review the posted amount\r\nbefore approval';
  const first=setup(); first.api.loadDocument(w,'Original'); first.api.saveGraph();
  const g=first.downloads[0].document, props=g.nodes.find(n=>n.properties.workflow_node_id===gate.id).properties;
  delete props.action.prompt; delete props.timeout_ms;
  const ui=setup(); ui.api.loadDocument(g,'Sparse');
  const live=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===gate.id);
  ui.api.renderInspector(live);
  assert.equal(ui.elements.get('node-action').value,gate.action.prompt);
  assert.equal(String(ui.elements.get('node-timeout').value),'4200');
  assert.equal(ui.elements.get('node-action').disabled,false);
  ui.api.saveGraph();
  const saved=ui.downloads[0].document, savedNode=saved.nodes.find(n=>n.properties.workflow_node_id===gate.id);
  assert.equal(savedNode.properties.action.prompt,gate.action.prompt);
  assert.equal(savedNode.properties.timeout_ms,4200);
  assert.deepEqual(saved.extra.source_workflow,w);
  assert.equal(Object.hasOwn(props.action,'prompt'),false,'loading must not mutate the imported object');
  ui.elements.get('node-action').value='Revised approval'; ui.elements.get('node-timeout').value='';
  ui.api.saveGraph();
  const updated=ui.downloads[1].document.extra.source_workflow.nodes.find(n=>n.id===gate.id);
  assert.equal(updated.action.prompt,'Revised approval');
  assert.equal(Object.hasOwn(updated,'timeout_ms'),false);
});

test('source-backed inspector inheritance preserves explicit clears and ignores ambiguous identities',()=>{
  const w=draft('Approval'), gate=w.nodes.find(n=>n.type==='human_gate');
  gate.timeout_ms=4200;
  const first=setup(); first.api.loadDocument(w,'Original'); first.api.saveGraph();
  for(const shape of ['missing action','null patch','empty overrides','explicit kind conflict',
                       'duplicate visual id','duplicate source id','type mismatch','graph only']){
    const g=copy(first.downloads[0].document), row=g.nodes.find(n=>n.properties.workflow_node_id===gate.id);
    delete row.properties.action; delete row.properties.timeout_ms;
    if(shape==='null patch')row.properties.action=null;
    if(shape==='empty overrides'){row.properties.action={kind:'human_approval',prompt:''};row.properties.timeout_ms=null;}
    if(shape==='explicit kind conflict')row.properties.action={kind:'tool_call'};
    if(shape==='duplicate visual id')g.nodes.find(n=>n!==row).properties.workflow_node_id=gate.id;
    if(shape==='duplicate source id')g.extra.source_workflow.nodes.find(n=>n.id!==gate.id).id=gate.id;
    if(shape==='type mismatch')row.properties.node_type='step';
    if(shape==='graph only')delete g.extra.source_workflow;
    const ui=setup(); ui.api.loadDocument(g,'Imported'); const props=ui.api.graph.getNodeById(row.id).properties;
    if(['missing action','null patch'].includes(shape)){
      assert.deepEqual(copy(props.action),gate.action,shape);assert.equal(props.timeout_ms,4200,shape);
    }else if(shape==='empty overrides'){
      assert.equal(props.action.prompt,'');assert.equal(props.timeout_ms,null);
    }else if(shape==='explicit kind conflict'){
      assert.deepEqual(copy(props.action),{kind:'tool_call'});
    }else{
      assert.equal(props.action,undefined,shape);assert.equal(props.timeout_ms,undefined,shape);
    }
  }
});

test('conflicting graph headers refuse before replacing the live draft and do not echo values',()=>{
  const first=setup();first.api.loadDocument(draft('Incoming'),'Source');first.api.saveGraph();
  const view=first.downloads[0].document;
  for(const field of ['id','name','version','status','description','entry','malformed']){
    const wrong=copy(view);
    if(field==='malformed')wrong.workflow=['private-header-canary'];
    else wrong.workflow[field]='private-header-canary';
    const ui=setup(), live=ui.api.graph, source=ui.api.source;
    const selected=live._nodes.find(n=>n.properties.node_type==='human_gate');
    ui.api.renderInspector(selected);
    ui.elements.get('node-action').value='Keep this unsaved review';
    ui.api.loadDocument(wrong,'Incoming');
    assert.equal(ui.api.graph,live,field);assert.equal(ui.api.source,source,field);
    assert.equal(ui.elements.get('node-action').value,'Keep this unsaved review',field);
    const feedback=ui.elements.get('skill-compile-feedback').textContent;
    assert.match(feedback,/header/i);assert.match(feedback,/draft was kept/i);
    assert.doesNotMatch(feedback,/private-header-canary/);
    if(field!=='malformed')assert.ok(feedback.includes(field),field);
  }
});

test('missing header fields are restored from the embedded DSL without changing extensions or input',()=>{
  const first=setup();first.api.loadDocument(draft('Canonical source'),'Source');first.api.saveGraph();
  const full=first.downloads[0].document;
  for(const shape of ['partial','absent','null']){
    const incoming=copy(full);
    if(shape==='partial')incoming.workflow={id:full.workflow.id,'x-view':{color:'blue'}};
    if(shape==='absent')delete incoming.workflow;
    if(shape==='null')incoming.workflow=null;
    const before=JSON.stringify(incoming), ui=setup();
    ui.api.loadDocument(incoming,'Opened');ui.api.saveGraph();
    const result=ui.downloads[0];
    assert.equal(result.filename,'Canonical source.litegraph.json');
    assert.deepEqual(result.document.workflow,shape==='partial'?{...full.workflow,'x-view':{color:'blue'}}:full.workflow);
    assert.deepEqual(result.document.extra.source_workflow,full.extra.source_workflow);
    assert.equal(JSON.stringify(incoming),before);
  }
  const standalone=copy(full);delete standalone.extra.source_workflow;
  standalone.workflow={name:'Visual notes','x-view':{color:'blue'}};
  const graphOnly=setup();graphOnly.api.loadDocument(standalone,'Graph only');graphOnly.api.saveGraph();
  assert.equal(graphOnly.api.source,null);
  assert.deepEqual(graphOnly.downloads[0].document.workflow,standalone.workflow);
  assert.equal(graphOnly.downloads[0].filename,'Visual notes.litegraph.json');
});

test('unsupported graph format is distinct from the workflow version and does not claim DSL extensions',()=>{
  const ui=setup(), original=ui.api.graph;
  ui.api.saveGraph();const view=ui.downloads[0].document;
  for(const format of [undefined,view.workflow.version,'private-format-canary']){
    const g=copy(view);if(format===undefined)delete g.version;else g.version=format;
    ui.api.loadDocument(g,'Unsupported');assert.equal(ui.api.graph,original);
    const message=ui.elements.get('skill-compile-feedback').textContent;
    assert.match(message,/graph format version/i);assert.doesNotMatch(message,/private-format-canary/);
  }
  const dsl=draft('DSL carrying extension fields');
  dsl.links=[];dsl.version='custom-extension';ui.api.loadDocument(dsl,'DSL');
  assert.deepEqual(copy(ui.api.source),dsl);
});

const validDslReport = () => ({schema_version:'skill2workflow-local-workflow-validation-0.1.0',
  valid:true,error_count:0,errors:[],truncated:false});

test('each gallery choice loads its own bundled DSL, including the two-stage approval example', async () => {
  const select = html.match(/<select\b[^>]*id="example-select"[^>]*>([\s\S]*?)<\/select>/)[1];
  const choices = Array.from(select.matchAll(/<option\s+value="([^"]+)"/g), match => match[1]);
  assert.ok(choices.includes('two-stage-http.workflow.json'));
  for (const name of choices) {
    const asset = '../examples/workflows/' + name;
    const expected = JSON.parse(fs.readFileSync(path.join(root, 'examples/workflows', name), 'utf8'));
    const requests = [];
    const ui = setup(async url => { requests.push(url); return reply(expected); });
    ui.elements.get('example-select').value = name;
    await ui.api.loadSample();
    assert.deepEqual(requests, [asset]);
    assert.deepEqual(copy(ui.api.source), expected);
    assert.equal(ui.downloads.length, 0);
  }
});

test('a gallery option unavailable in this editor build keeps the draft without fetching a substitute', async () => {
  let requests = 0;
  const ui = setup(async () => { requests++; return reply(fixture); });
  const before = ui.snapshot();
  ui.elements.get('example-select').value = 'newer-example.workflow.json';
  await ui.api.loadSample();
  assert.equal(requests, 0);
  assert.equal(ui.snapshot(), before);
  assert.match(ui.feedback(), /example.*unavailable/i);
});

test('HTTP URL input events refresh draft guidance without changing the source workflow',()=>{
  const workflow=draft('HTTP draft');const source=workflow.nodes.find(node=>node.type==='step');
  source.type='tool_call';source.connector={id:'http',kind:'http'};
  let requests=0;const ui=setup(async()=>{requests++;throw new Error('Unexpected request');});
  ui.api.loadDocument(workflow,'Loaded');
  const original=JSON.stringify(ui.api.source);
  const node=ui.api.graph._nodes.find(item=>item.properties.workflow_node_id===source.id);
  const url=ui.elements.get('node-http-url'), notice=ui.elements.get('http-draft-notice');
  ui.api.renderInspector(node);assert.match(notice.textContent,/HTTP.*needs.*URL/i);
  url.value='https://example.invalid/path';url.emit('input');ui.elements.get('node-form').emit('input');
  assert.match(notice.textContent,/no missing.*HTTP.*URL/i);
  url.value='';url.emit('input');ui.elements.get('node-form').emit('input');
  assert.match(notice.textContent,/HTTP.*needs.*URL/i);
  ui.api.renderInspector(null);ui.api.renderInspector(node);
  assert.equal(url.value,'');assert.match(notice.textContent,/HTTP.*needs.*URL/i);
  url.value='https://example.invalid/restored';url.emit('input');ui.elements.get('node-form').emit('input');
  assert.match(notice.textContent,/no missing.*HTTP.*URL/i);
  assert.equal(JSON.stringify(ui.api.source),original);assert.equal(requests,0);
  const exported=copy(ui.api.workflowDslFromGraph());
  assert.equal(exported.nodes.find(item=>item.id===source.id).connector.request.url,'https://example.invalid/restored');
});

test('HTTP status follows pending URL edits even when another field prevents committing them',()=>{
  const workflow=draft('Pending HTTP');const item=workflow.nodes.find(node=>node.type==='step');
  item.type='tool_call';item.connector={id:'http',kind:'http'};
  const ui=setup();ui.api.loadDocument(workflow,'Loaded');
  const node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id);
  const other=ui.api.graph._nodes.find(n=>n!==node);const before=ui.snapshot();
  const url=ui.elements.get('node-http-url'),method=ui.elements.get('node-http-method');
  const notice=ui.elements.get('http-draft-notice');ui.api.renderInspector(node);
  method.value='bad method';method.emit('input');
  url.value='https://example.invalid/draft';url.emit('input');
  assert.match(notice.textContent,/HTTP.*needs.*URL/i);
  assert.match(notice.textContent,/entered URL.*pending.*invalid.*before saving/i);
  assert.doesNotMatch(notice.textContent,/example\.invalid/);
  assert.throws(()=>ui.api.workflowDslFromGraph(),/pending|invalid/i);
  assert.equal(ui.snapshot(),before);
  ui.api.renderInspector(other);assert.match(notice.textContent,/entered URL.*pending/i);
  ui.api.renderInspector(node);assert.equal(url.value,'https://example.invalid/draft');
  url.value='';url.emit('input');assert.match(notice.textContent,/HTTP.*needs.*URL/i);
  assert.doesNotMatch(notice.textContent,/entered URL.*pending/i);
  url.value='https://example.invalid/draft';url.emit('input');
  assert.match(notice.textContent,/entered URL.*pending/i);
  method.value='POST';method.emit('input');
  assert.match(notice.textContent,/no missing.*HTTP.*URL/i);
  assert.equal(copy(ui.api.workflowDslFromGraph()).nodes.find(n=>n.id===item.id).connector.request.url,'https://example.invalid/draft');
});

test('HTTP status considers each pending node and preserves unchanged source URL semantics',()=>{
  const workflow=draft('Multiple HTTP');const items=workflow.nodes.filter(node=>node.type==='step').slice(0,2);
  assert.equal(items.length,2);
  for(const item of items){item.type='tool_call';item.connector={id:'http',kind:'http'};}
  const ui=setup();ui.api.loadDocument(workflow,'Loaded');
  const nodes=items.map(item=>ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id));
  const url=ui.elements.get('node-http-url'),method=ui.elements.get('node-http-method'),notice=ui.elements.get('http-draft-notice');
  for(const node of nodes){ui.api.renderInspector(node);method.value='bad method';method.emit('input');
    url.value='https://example.invalid/draft';url.emit('input');}
  assert.match(notice.textContent,/entered URL.*pending/i);
  ui.api.renderInspector(nodes[0]);url.value='';url.emit('input');
  ui.api.renderInspector(nodes[1]);assert.match(notice.textContent,/2 HTTP tool requests need an HTTP\(S\) URL/);
  ui.api.graph.remove(nodes[0]);assert.match(notice.textContent,/entered URL.*pending/i);

  const legacy=draft('Legacy URL');const item=legacy.nodes.find(n=>n.type==='step');
  item.type='tool_call';item.connector={id:'http',kind:'http',request:{url:' https://example.invalid/ '}};
  ui.api.loadDocument(legacy,'Loaded');const node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id);
  ui.api.renderInspector(node);method.value='bad method';method.emit('input');
  assert.match(notice.textContent,/HTTP.*needs.*URL/i);
  ui.api.renderInspector(null);assert.match(notice.textContent,/HTTP.*needs.*URL/i);
});

test('late DSL validation never marks or downloads a changed draft',async()=>{
  for(const action of ['validate','save'])for(const result of ['valid',404,405,501,'failure']){
    const slow=deferred(), started=deferred();let signal;const ui=setup(async(_url,options)=>{signal=options.signal;started.resolve();return slow.promise;});
    const pending=action==='validate'?ui.api.validateCurrentWorkflow():ui.api.saveWorkflow();
    await started.promise;
    const node=ui.api.graph._nodes.find(n=>n.properties.node_type==='step');ui.api.renderInspector(node);
    ui.elements.get('node-title').value='Edited';ui.elements.get('node-title').emit('input');ui.elements.get('node-form').emit('input');
    const before=ui.snapshot();
    if(result==='valid')slow.resolve(reply(validDslReport()));
    else if(typeof result==='number')slow.resolve({ok:false,status:result});
    else slow.reject(new Error('private-validation-canary'));
    await pending;assert.equal(ui.snapshot(),before,action+' '+result);assert.equal(ui.downloads.length,0,action+' '+result);
    assert.notEqual(ui.elements.get('status-pill').textContent,'Workflow valid');
    assert.doesNotMatch(ui.elements.get('validation-list').children.map(n=>n.textContent).join(' '),/private-validation-canary/);
    assert.equal(signal.aborted,true,action+' '+result);
  }
});

test('DSL validation deadline fails closed on a stalled request or response and allows retry',async()=>{
  for(const action of ['validate','save'])for(const mode of ['fetch','fetch-404','stream']){
    let fire,signal,release,reading=false,cancelled=false,cleared=false,retry=false;
    const clock={setTimeout(fn,ms){assert.equal(ms,60000);fire=fn;return 1;},clearTimeout(){cleared=true;}};
    const fetcher=async(_url,options)=>{signal=options.signal;if(retry)return reply(validDslReport());
      if(mode.startsWith('fetch'))return new Promise(done=>{release=done;});
      const r=reply(validDslReport());r.body=new ReadableStream({start(){},cancel(){cancelled=true;return new Promise(()=>{});}});
      const getReader=r.body.getReader.bind(r.body);r.body.getReader=()=>{reading=true;return getReader();};return r;};
    const ui=setup(fetcher,clock);const before=ui.snapshot();const run=()=>action==='validate'?ui.api.validateCurrentWorkflow():ui.api.saveWorkflow();
    const pending=run();for(let i=0;i<30&&(!signal||!fire||mode==='stream'&&!reading);i++)await new Promise(done=>setTimeout(done,0));
    assert.ok(fire);fire();await pending;
    assert.equal(signal.aborted,true);assert.equal(cleared,true);assert.equal(ui.snapshot(),before);assert.equal(ui.downloads.length,0);
    assert.match(ui.elements.get('validation-list').children.map(n=>n.textContent).join(' '),/timed out.*retry/i);
    assert.equal(ui.elements.get('status-pill').textContent,'DSL validation failed');
    if(mode==='stream')assert.equal(cancelled,true);
    if(release){let lateCancelled=false;const late=mode==='fetch-404'?{ok:false,status:404}:reply(validDslReport());late.body=new ReadableStream({start(){},cancel(){lateCancelled=true;}});
      release(late);await new Promise(done=>setTimeout(done,0));assert.equal(lateCancelled,true);assert.equal(ui.downloads.length,0);}
    retry=true;await run();assert.equal(ui.downloads.length,action==='save'?1:0);
    assert.equal(ui.elements.get('status-pill').textContent,action==='save'?'DSL saved':'Workflow valid');
  }
});

test('superseded stalled DSL validation settles without downloading or overwriting newer results',async()=>{
  let fire,cleared=0,calls=0;const clock={setTimeout(fn){fire=fn;return calls;},clearTimeout(){cleared++;}};
  const started=deferred();
  const ui=setup(async()=>{if(++calls===1){started.resolve();return new Promise(()=>{});}return reply(validDslReport());},clock);
  const first=ui.api.saveWorkflow();await started.promise;await ui.api.validateCurrentWorkflow();await first;
  assert.ok(fire);assert.equal(cleared,2);assert.equal(ui.downloads.length,0);
  assert.equal(ui.elements.get('status-pill').textContent,'Workflow valid');
});

test('DSL validation rejects oversized or malformed responses without exposing private errors',async()=>{
  for(const kind of ['oversized','utf8','network']){
    const response=kind==='network'?null:{ok:true,status:200,headers:{get:()=>null},body:new ReadableStream({start(c){
      c.enqueue(kind==='oversized'?new Uint8Array(32769):new Uint8Array([255]));c.close();
    }})};
    const ui=setup(async()=>{if(kind==='network')throw new Error('private-validation-canary');return response;});
    await ui.api.validateCurrentWorkflow();const message=ui.elements.get('validation-list').children.map(n=>n.textContent).join(' ');
    assert.match(message,/could not validate|validation.*unavailable/i,kind);assert.doesNotMatch(message,/private-validation-canary/);
    assert.equal(ui.downloads.length,0);
  }
});

test('DSL validation never displays unknown server-supplied codes as user-facing content',async()=>{
  const report={schema_version:'skill2workflow-local-workflow-validation-0.1.0',valid:false,error_count:2,
    errors:[{code:'connector_binding_missing',node_index:0},{code:'private_value_canary',node_index:1}],truncated:false};
  const ui=setup(async()=>reply(report));await ui.api.validateCurrentWorkflow();
  const message=ui.elements.get('validation-list').children.map(n=>n.textContent).join(' ');
  assert.match(message,/connector binding missing/i);assert.match(message,/unrecognized.*validation|unknown.*validation/i);
  assert.doesNotMatch(message,/private.value.canary/i);assert.equal(ui.elements.get('status-pill').textContent,'Invalid DSL');
});

test('graph field shape codes remain specific through validate and save refusals',async()=>{
  const codes=['node_id_invalid','node_type_invalid','node_transition_target_invalid','connector_id_invalid',
    'edge_id_invalid','edge_source_invalid','edge_target_invalid'];
  for(const mode of ['validate','save']){
    let report={schema_version:'skill2workflow-local-workflow-validation-0.1.0',valid:false,
      error_count:codes.length,errors:codes.map(code=>code.startsWith('edge_')?{code}:{code,node_index:0}),truncated:false};
    const ui=setup(async()=>reply(report)),before=ui.snapshot();
    if(mode==='validate')await ui.api.validateCurrentWorkflow();else await ui.api.saveWorkflow();
    const message=ui.elements.get('validation-list').children.map(n=>n.textContent).join(' ');
    for(const code of codes)assert.ok(message.includes(code.replace(/_/g,' ')),mode+' '+code);
    assert.doesNotMatch(message,/unrecognized|unknown|private/i);
    assert.match(message,/Workflow DSL node 1: node id invalid/);
    assert.equal(ui.elements.get('status-pill').textContent,'Invalid DSL');
    assert.equal(ui.snapshot(),before);assert.equal(ui.downloads.length,0);
    report=validDslReport();await ui.api.validateCurrentWorkflow();
    assert.equal(ui.elements.get('status-pill').textContent,'Workflow valid');
    assert.equal(ui.snapshot(),before);assert.equal(ui.downloads.length,0);
  }
});

test('DSL validation rejects node ordinals outside the validated draft',async()=>{
  for(const mode of ['validate','save'])for(const index of [fixture.nodes.length,100000]){
    const report={schema_version:'skill2workflow-local-workflow-validation-0.1.0',valid:false,
      error_count:1,errors:[{code:'connector_binding_missing',node_index:index}],truncated:false};
    const ui=setup(async()=>reply(report));
    if(mode==='validate')await ui.api.validateCurrentWorkflow();else await ui.api.saveWorkflow();
    const message=ui.elements.get('validation-list').children.map(n=>n.textContent).join(' ');
    assert.match(message,/could not validate/i,mode+' '+index);assert.doesNotMatch(message,new RegExp('node '+(index+1)+'\\b'));
    assert.equal(ui.elements.get('status-pill').textContent,'DSL validation failed');assert.equal(ui.downloads.length,0);
  }
  const report={schema_version:'skill2workflow-local-workflow-validation-0.1.0',valid:false,
    error_count:1,errors:[{code:'connector_binding_missing',node_index:fixture.nodes.length-1}],truncated:false};
  const ui=setup(async()=>reply(report));await ui.api.validateCurrentWorkflow();
  assert.match(ui.elements.get('validation-list').children[0].textContent,new RegExp('node '+fixture.nodes.length+'\\b'));
  assert.equal(ui.elements.get('status-pill').textContent,'Invalid DSL');
});

test('DSL validation rejects response findings with undeclared fields',async()=>{
  const report={schema_version:'skill2workflow-local-workflow-validation-0.1.0',valid:false,
    error_count:1,errors:[{code:'connector_binding_missing',extra:'private-canary'}],truncated:false};
  const ui=setup(async()=>reply(report));await ui.api.validateCurrentWorkflow();
  const message=ui.elements.get('validation-list').children.map(n=>n.textContent).join(' ');
  assert.match(message,/could not validate/i);assert.doesNotMatch(message,/private-canary|connector binding missing/i);
  assert.equal(ui.elements.get('status-pill').textContent,'DSL validation failed');
});

test('DSL validation saves only the validated snapshot and retains static-host fallback',async()=>{
  for(const mode of ['valid','fallback','invalid']){
    const invalid={schema_version:'skill2workflow-local-workflow-validation-0.1.0',valid:false,
      error_count:1,errors:[{code:'connector_binding_missing',node_index:0}],truncated:false};
    const ui=setup(async()=>mode==='fallback'?{ok:false,status:404}:reply(mode==='invalid'?invalid:validDslReport()));
    const source=JSON.stringify(ui.api.source);await ui.api.saveWorkflow();
    assert.equal(JSON.stringify(ui.api.source),source,mode);
    if(mode==='invalid'){
      assert.equal(ui.downloads.length,0);assert.equal(ui.elements.get('status-pill').textContent,'Invalid DSL');
    }else{
      assert.equal(ui.downloads.length,1);assert.equal(ui.downloads[0].document.workflow.name,'Original');
      assert.equal(ui.elements.get('status-pill').textContent,mode==='fallback'?'DSL saved (local checks)':'DSL saved');
    }
  }
});

test('static method refusals allow an explicitly local-only download, never compiler or HTTP readiness',async()=>{
  for(const status of [404,405,501]){
    let posts=0,cancelled=0;
    const ui=setup(async(_url,options)=>{assert.equal(options.method,'POST');posts++;return {ok:false,status,
      body:{cancel(){cancelled++;},getReader(){throw new Error('unexpected static HTML read');}}};});
    const w=draft('Static'),node=w.nodes.find(n=>n.type==='step');
    node.type='tool_call';node.connector={id:'http',kind:'http'};
    ui.api.loadDocument(w,'Static');await ui.api.validateCurrentWorkflow();
    assert.equal(ui.elements.get('status-pill').textContent,'Local checks only');assert.equal(ui.downloads.length,0);
    await ui.api.saveWorkflow();assert.equal(posts,2);assert.equal(cancelled,2);
    assert.equal(ui.elements.get('status-pill').textContent,'DSL saved (local checks)');
    assert.deepEqual(ui.downloads.map(d=>d.document),[w]);
    const note=ui.elements.get('http-validation-handoff');
    assert.equal(note.hidden,false);assert.match(note.textContent,/preflight FILE --http-request-checks/);
    assert.equal(ui.elements.get('open-http-checks').hidden,true);
  }
  for(const status of [400,401,403,413,429,500,502,503,504]){
    const ui=setup(async()=>({ok:false,status}));await ui.api.saveWorkflow();
    assert.equal(ui.downloads.length,0,String(status));assert.equal(ui.elements.get('status-pill').textContent,'DSL validation failed');
  }
});

test('compiler-backed HTTP handoff separates DSL validity from request readiness without submitting input',async()=>{
  const w=draft('Review'),node=w.nodes.find(n=>n.type==='step');
  node.type='tool_call';node.connector={id:'http',kind:'http'};
  let posts=0;const ui=setup(async(url)=>{assert.match(url,/workflow-validations$/);posts++;return reply(validDslReport());});
  ui.api.loadDocument(w,'Original');await ui.api.validateCurrentWorkflow();
  const note=ui.elements.get('http-validation-handoff'),open=ui.elements.get('open-http-checks'),
    panel=ui.elements.get('workflow-input-panel'),requests=ui.elements.get('check-draft-requests');
  assert.match(ui.elements.get('status-pill').textContent,/DSL valid.*review HTTP URL/i);
  assert.match(note.textContent,/URL.*needs review/i);assert.equal(open.hidden,false);
  let focused=false;requests.focus=()=>{focused=true;};
  open.emit('click');assert.equal(panel.open,true);assert.equal(focused,true);assert.equal(posts,1);
  assert.deepEqual(copy(ui.api.source),w);assert.equal(ui.downloads.length,0);
  await ui.api.saveWorkflow();assert.match(ui.elements.get('status-pill').textContent,/DSL saved.*review HTTP URL/i);
  assert.deepEqual(ui.downloads[0].document,w);
  const n=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===node.id);
  ui.api.renderInspector(n);const url=ui.elements.get('node-http-url');url.value='https://example.invalid/';url.emit('input');
  assert.equal(note.hidden,true);assert.equal(open.hidden,true);
  await ui.api.validateCurrentWorkflow();assert.doesNotMatch(note.textContent,/URL.*needs review/i);
  assert.match(note.textContent,/does not check HTTP readiness/i);
  ui.api.loadDocument(draft('Other'),'Replaced');assert.equal(note.hidden,true);assert.equal(open.hidden,true);
});

test('newer DSL validation owns the result and layout changes also fence pending saves',async()=>{
  const old=deferred(),current=deferred();let calls=0,firstSignal;
  const ui=setup(async(_url,options)=>{if(++calls===1){firstSignal=options.signal;return old.promise;}return current.promise;});
  const first=ui.api.validateCurrentWorkflow();await new Promise(resolve=>setImmediate(resolve));const second=ui.api.validateCurrentWorkflow();
  assert.equal(firstSignal.aborted,true);current.resolve(reply(validDslReport()));await second;
  assert.equal(ui.elements.get('status-pill').textContent,'Workflow valid');
  old.reject(new Error('private-stale-canary'));await first;
  assert.equal(ui.elements.get('status-pill').textContent,'Workflow valid');
  assert.doesNotMatch(ui.elements.get('validation-list').children.map(n=>n.textContent).join(' '),/private-stale-canary/);
  const delayed=deferred(),layout=setup(async()=>delayed.promise);const saving=layout.api.saveWorkflow();
  layout.api.graph._nodes[0].pos[0]+=10;delayed.resolve(reply(validDslReport()));await saving;
  assert.equal(layout.downloads.length,0);assert.match(layout.elements.get('status-pill').textContent,/draft changed/i);
});

test('DSL export refuses added, removed, or replaced graph nodes without losing the visual draft',async()=>{
  for(const action of ['add','remove','replace']){
    let requests=0;const ui=setup(async()=>{requests++;return {ok:false,status:404};});
    if(action==='add'){
      const node=ui.context.LiteGraph.createNode('skill2workflow/step');node.properties.workflow_node_id='private-added-node';ui.api.graph.add(node);
    }else if(action==='remove'){
      const workflow=draft('Original');workflow.nodes.push({id:'isolated',type:'end',title:'Isolated'});ui.api.loadDocument(workflow,'Loaded');
      ui.api.graph.remove(ui.api.graph._nodes.find(n=>n.properties.workflow_node_id==='isolated'));
    }else ui.api.graph._nodes[0].properties.workflow_node_id='private-replaced-node';
    const before=ui.snapshot();assert.throws(()=>ui.api.workflowDslFromGraph(),/graph node set.*workflow DSL/i,action);
    await ui.api.saveWorkflow();assert.equal(ui.downloads.length,0,action);assert.equal(requests,0,action);
    assert.equal(ui.snapshot(),before,action);
    const message=ui.elements.get('validation-list').children.map(n=>n.textContent).join(' ');
    assert.match(message,/graph node set.*workflow DSL/i);assert.doesNotMatch(message,/private-/);
    ui.api.saveGraph();assert.equal(ui.downloads.length,1,action);
    assert.equal(ui.downloads[0].document.nodes.length,ui.api.graph._nodes.length,action);
    assert.equal(JSON.stringify(ui.downloads[0].document.extra.source_workflow.nodes.map(n=>n.id)),JSON.stringify(ui.api.source.nodes.map(n=>n.id)));
    assert.match(ui.elements.get('status-pill').textContent,/graph saved.*node mismatch/i,action);
    assert.match(ui.elements.get('validation-list').children.map(n=>n.textContent).join(' '),/restore.*node.*write.back/i,action);
  }
});

test('conflicting graph node types are flagged and remain recoverable without hiding missing HTTP',async()=>{
  for(const change of ['graph_type','property_type','both']){
    const workflow=draft('HTTP source');const sourceNode=workflow.nodes[1];sourceNode.type='tool_call';sourceNode.connector={id:'http',kind:'http'};
    const setupUi=setup();setupUi.api.loadDocument(workflow,'Loaded');setupUi.api.saveGraph();
    const graph=setupUi.downloads[0].document;const node=graph.nodes.find(n=>n.properties.workflow_node_id===sourceNode.id);
    if(change==='graph_type'||change==='both')node.type='skill2workflow/step';
    if(change==='property_type'||change==='both')node.properties.node_type='step';
    let requests=0;const ui=setup(async()=>{requests++;return reply(validDslReport());});ui.api.loadDocument(graph,'Loaded conflict');
    const message=ui.elements.get('validation-list').children.map(n=>n.textContent).join(' ');
    assert.match(message,/node type.*workflow DSL/i,change);
    assert.match(ui.elements.get('http-draft-notice').textContent,/HTTP.*needs.*URL/i,change);
    assert.throws(()=>ui.api.workflowDslFromGraph(),/node type.*workflow DSL/i,change);
    await ui.api.saveWorkflow();assert.equal(requests,0,change);assert.equal(ui.downloads.length,0,change);
    ui.api.saveGraph();assert.equal(ui.downloads.length,1,change);
    assert.match(ui.elements.get('status-pill').textContent,/graph saved.*type mismatch/i,change);
    assert.deepEqual(ui.downloads[0].document.extra.source_workflow,workflow,change);
  }
});

test('legacy graphs with omitted node-type property retain their source identity',()=>{
  const workflow=draft('Legacy');const first=setup();first.api.loadDocument(workflow,'Loaded');first.api.saveGraph();
  const graph=first.downloads[0].document;for(const node of graph.nodes)delete node.properties.node_type;
  const ui=setup();ui.api.loadDocument(graph,'Loaded legacy');
  assert.equal(ui.elements.get('status-pill').textContent,'Loaded legacy');
  assert.deepEqual(copy(ui.api.workflowDslFromGraph()),workflow);
});

test('graph connector conflicts are flagged without hiding the source HTTP warning',async()=>{
  for(const change of ['null','omitted','id','kind','malformed']){
    const workflow=draft('HTTP source');const sourceNode=workflow.nodes[1];sourceNode.type='tool_call';sourceNode.connector={id:'http',kind:'http'};
    const first=setup();first.api.loadDocument(workflow,'Loaded');first.api.saveGraph();const graph=first.downloads[0].document;
    const node=graph.nodes.find(n=>n.properties.workflow_node_id===sourceNode.id);
    node.title='Visual recovery title';
    if(change==='null')node.properties.connector=null;
    if(change==='omitted')delete node.properties.connector;
    if(change==='id')node.properties.connector.id='private-connector-canary';
    if(change==='kind')node.properties.connector.kind='private-kind-canary';
    if(change==='malformed')node.properties.connector='private-connector-canary';
    let requests=0;const ui=setup(async()=>{requests++;return reply(validDslReport());});ui.api.loadDocument(graph,'Loaded conflict');
    const text=ui.elements.get('validation-list').children.map(n=>n.textContent).join(' ');
    assert.match(text,/connector.*workflow DSL/i,change);assert.doesNotMatch(text,/private-/);
    assert.match(ui.elements.get('http-draft-notice').textContent,/HTTP.*needs.*URL/i,change);
    assert.throws(()=>ui.api.workflowDslFromGraph(),/connector.*workflow DSL/i,change);
    await ui.api.saveWorkflow();assert.equal(requests,0,change);assert.equal(ui.downloads.length,0,change);
    ui.api.saveGraph();assert.equal(ui.downloads.length,1,change);
    assert.match(ui.elements.get('status-pill').textContent,/graph saved.*connector mismatch/i,change);
    assert.deepEqual(ui.downloads[0].document.extra.source_workflow,workflow,change);
    assert.equal(ui.downloads[0].document.nodes.find(n=>n.properties.workflow_node_id===sourceNode.id).title,'Visual recovery title',change);
  }
});

test('a graph-only invented connector cannot be mistaken for a source action',async()=>{
  const workflow=draft('Source without connector');const first=setup();first.api.loadDocument(workflow,'Loaded');first.api.saveGraph();
  const graph=first.downloads[0].document;graph.nodes[1].properties.connector={id:'http',kind:'http',request:{url:'https://example.invalid'}};
  const ui=setup();ui.api.loadDocument(graph,'Loaded conflict');assert.throws(()=>ui.api.workflowDslFromGraph(),/connector.*workflow DSL/i);
  await ui.api.saveWorkflow();assert.equal(ui.downloads.length,0);ui.api.saveGraph();
  assert.match(ui.elements.get('status-pill').textContent,/connector mismatch/i);
});

test('omitted visual HTTP request fields cannot conceal source configuration',async()=>{
  for(const missing of ['request','null','url','method','headers','body','timeout_ms','response_mode','input_mapping','allowed_origins']){
    const workflow=draft('Configured');const source=workflow.nodes[1];source.type='tool_call';
    source.connector={id:'http',kind:'http',request:{url:'https://example.invalid/private',method:'POST',headers:{'X-Synthetic':'v'},
      body:{value:'private-body-canary'},timeout_ms:1000,response_mode:'metadata',input_mapping:[],allowed_origins:['https://example.invalid']}};
    const first=setup();first.api.loadDocument(workflow,'Loaded');first.api.saveGraph();const graph=first.downloads[0].document;
    const node=graph.nodes.find(n=>n.properties.workflow_node_id===source.id);node.title='Visual recovery title';
    if(missing==='request')delete node.properties.connector.request;
    else if(missing==='null')node.properties.connector.request=null;
    else delete node.properties.connector.request[missing];
    let requests=0;const ui=setup(async()=>{requests++;return reply(validDslReport());});ui.api.loadDocument(graph,'Loaded conflict');
    const text=ui.elements.get('validation-list').children.map(n=>n.textContent).join(' ');
    assert.match(text,/HTTP request.*source DSL/i,missing);assert.doesNotMatch(text,/private/);
    assert.equal(ui.elements.get('http-draft-notice').hidden,true,missing);
    assert.throws(()=>ui.api.workflowDslFromGraph(),/HTTP request.*source DSL/i,missing);
    await ui.api.saveWorkflow();assert.equal(requests,0,missing);assert.equal(ui.downloads.length,0,missing);
    ui.api.saveGraph();assert.equal(ui.downloads.length,1,missing);
    assert.match(ui.elements.get('status-pill').textContent,/graph saved.*HTTP request mismatch/i,missing);
    assert.deepEqual(ui.downloads[0].document.extra.source_workflow,workflow,missing);
    assert.equal(ui.downloads[0].document.nodes.find(n=>n.properties.workflow_node_id===source.id).title,'Visual recovery title',missing);
  }
});

test('missing source URL remains warned when the visual HTTP request omits source fields',()=>{
  const workflow=draft('Missing');const source=workflow.nodes[1];source.type='tool_call';
  source.connector={id:'http',kind:'http',request:{headers:{'X-Synthetic':'v'}}};
  const first=setup();first.api.loadDocument(workflow,'Loaded');first.api.saveGraph();const graph=first.downloads[0].document;
  delete graph.nodes.find(n=>n.properties.workflow_node_id===source.id).properties.connector.request.headers;
  const ui=setup();ui.api.loadDocument(graph,'Loaded conflict');
  assert.match(ui.elements.get('validation-list').children.map(n=>n.textContent).join(' '),/HTTP request.*source DSL/i);
  assert.match(ui.elements.get('http-draft-notice').textContent,/HTTP.*needs.*URL/i);
});

test('a local request restore invalidates old input checks and owns the draft over a slower example load',async()=>{
  const slow=deferred(), ui=setup(()=>slow.promise);
  const graph=JSON.parse(fs.readFileSync(path.join(root,'examples/workflows/http-connector.litegraph.json'),'utf8'));
  const node=graph.nodes.find(n=>n.properties.connector?.id==='http');
  delete node.properties.connector.request.input_mapping;
  ui.api.loadDocument(graph,'Legacy graph');
  let invalidated=0; ui.api.inputReview={invalidate(){invalidated++;},reset(){}};
  ui.elements.get('example-select').value='approval-flow.workflow.json';
  const replacing=ui.api.loadSample();
  ui.elements.get('review-request-omissions').emit('click');
  assert.equal(invalidated,0);
  ui.elements.get('restore-request-fields').emit('click');
  assert.equal(invalidated,1);
  const restored=ui.snapshot(); slow.resolve(reply(fixture)); await replacing;
  assert.equal(ui.snapshot(),restored); assert.equal(ui.downloads.length,0);
  assert.deepEqual(copy(ui.api.workflowDslFromGraph()),graph.extra.source_workflow);
});

test('graph-only HTTP mapping changes are recoverable without changing checked DSL or unrelated edits',()=>{
  for (const kind of ['http','http_assert']) for (const original of ['declared','absent']) {
    const workflow=draft('Mapping handoff'), node=workflow.nodes[1];
    node.type='tool_call'; node.connector={id:kind,kind,request:{url:'https://example.invalid/source'}};
    const request=node.connector.request, maps=[{from:'/input/source',to:'/query/item'}];
    if(original==='declared') request.input_mapping=maps;
    if(kind==='http_assert')node.connector.assertions=[{path:'/ok',equals:true}];
    const first=setup();first.api.loadDocument(workflow,'Original');first.api.saveGraph();
    const graph=first.downloads[0].document, props=g=>g.nodes.find(n=>n.properties.workflow_node_id===node.id).properties;
    props(graph).connector.request.input_mapping=[{from:'/input/private-canary',to:'/query/other'}];
    if(kind==='http')props(graph).connector.request.url='https://example.invalid/edited';
    const ui=setup(); ui.api.loadDocument(graph,'Edited mapping');
    const expected=copy(ui.api.workflowDslFromGraph());
    ui.api.saveGraph(); const recovery=ui.downloads[0].document;
    assert.match(ui.elements.get('status-pill').textContent,/graph saved.*mapping/i);
    assert.deepEqual(recovery.extra.source_workflow,expected);
    assert.deepEqual(props(recovery).connector.request,props(graph).connector.request);
    const review=ui.elements.get('review-request-omissions'), restore=ui.elements.get('restore-request-fields');
    assert.equal(review.hidden,false); assert.match(review.textContent,/mapping/i);
    let invalidated=0;ui.api.inputReview={invalidate(){invalidated++;},reset(){}};
    review.emit('click');assert.equal(invalidated,0);assert.equal(restore.hidden,false);
    assert.match(restore.textContent,original==='declared'?/use DSL mappings/i:/remove graph-only mappings/i);
    assert.doesNotMatch(ui.elements.get('request-omissions-hint').textContent,/private-canary|example\.invalid/);
    restore.emit('click'); assert.equal(invalidated,1);
    assert.equal(restore.hidden,true);assert.equal(review.hidden,true);ui.api.saveGraph();
    const fixed=ui.downloads[1].document, target=expected.nodes.find(n=>n.id===node.id).connector;
    assert.equal(ui.elements.get('status-pill').textContent,'Graph saved');assert.deepEqual(props(fixed).connector,target);
    assert.deepEqual(fixed.extra.source_workflow,expected);assert.deepEqual(copy(ui.api.source),workflow);
  }
});

test('saving also surfaces a live mapping difference that was not present on import',()=>{
  const ui=setup(), graph=JSON.parse(fs.readFileSync(path.join(root,'examples/workflows/http-connector.litegraph.json'),'utf8'));
  ui.api.loadDocument(graph,'Matching pair');
  const review=ui.elements.get('review-request-omissions');
  assert.equal(review.hidden,true);
  const live=ui.api.graph._nodes.find(n=>n.properties.connector?.id==='http');
  live.properties.connector.request.input_mapping[0].from='/input/changed-after-import';
  ui.api.saveGraph(); assert.match(ui.elements.get('status-pill').textContent,/mapping difference/i);
  assert.equal(review.hidden,false); review.emit('click');
  assert.equal(ui.elements.get('restore-request-fields').textContent,'Use DSL mappings in graph');
});

test('reviewed graph connectors match actual exported DSL, not just matching mappings or the unedited source',()=>{
  const source=JSON.parse(fs.readFileSync(path.join(root,'examples/workflows/http-action-flow.workflow.json'),'utf8'));
  for (const kind of ['http_assert','http','custom']) {
    const workflow=copy(source);
    const target=workflow.nodes.find(n=>n.connector?.id===(kind==='http'?'http':'http_assert'));
    if (kind==='custom') target.connector={id:'custom',kind:'external',settings:{approved:true}};
    const first=setup();first.api.loadDocument(workflow,'Source');first.api.saveGraph();
    const graph=first.downloads[0].document;
    const find=g=>g.nodes.find(n=>n.properties.workflow_node_id===target.id);
    const row=find(graph), binding=row.properties.connector;
    row.title='Current graph title';row.pos=[137,395];
    if(kind==='http_assert'){
      binding.assertions[0].equals=false;binding.credentials[0].handle='private-handle';
      binding.request.url='https://private.invalid/graph-only';
    } else if(kind==='http'){
      binding.request.url='https://example.invalid/edited';binding.request.body={edited:true};
      binding.credentials[0].handle='private-handle';
    } else binding.settings.approved=false;
    binding['private-extension']='private-canary';
    const ui=setup();ui.api.loadDocument(graph,'Conflict');
    const expected=copy(ui.api.workflowDslFromGraph()), saved=expected.nodes.find(n=>n.id===target.id);
    ui.api.saveGraph();
    assert.match(ui.elements.get('status-pill').textContent,/graph saved.*connector difference/i);
    const recovery=ui.downloads[0].document;
    assert.deepEqual(find(recovery).properties.connector,binding);assert.deepEqual(recovery.extra.source_workflow,expected);
    const review=ui.elements.get('review-request-omissions'), restore=ui.elements.get('restore-request-fields');
    assert.match(review.textContent,/review connector difference/i);review.emit('click');
    const hint=ui.elements.get('request-omissions-hint').textContent;
    assert.match(hint,/other connector fields/i);assert.doesNotMatch(hint,/private-|private\.invalid/);
    if(kind==='http_assert') assert.match(hint,/assertion criteria/);
    if(kind!=='custom') assert.match(hint,/credential bindings/);
    assert.equal(restore.textContent,'Match graph connector to DSL');restore.emit('click');
    assert.equal(restore.hidden,true);ui.api.saveGraph();
    const fixed=ui.downloads[1].document;
    assert.equal(ui.elements.get('status-pill').textContent,'Graph saved');
    assert.deepEqual(find(fixed).properties.connector,saved.connector);assert.deepEqual(fixed.extra.source_workflow,expected);
    assert.deepEqual(find(fixed).pos,[137,395]);assert.equal(find(fixed).title,'Current graph title');
    assert.deepEqual(copy(ui.api.source),workflow);
    if(kind==='http'){assert.equal(saved.connector.request.url,binding.request.url);assert.deepEqual(saved.connector.request.body,{edited:true});}
  }
});

test('a graph-only null HTTP request is recoverable, but is never replaced or reported as a matching connector',()=>{
  const workflow=draft('Absent request'), target=workflow.nodes[1];target.type='tool_call';target.connector={id:'http',kind:'http'};
  const first=setup();first.api.loadDocument(workflow,'Source');first.api.saveGraph();
  const graph=first.downloads[0].document, find=g=>g.nodes.find(n=>n.properties.workflow_node_id===target.id);
  find(graph).properties.connector.request=null;
  const ui=setup();ui.api.loadDocument(graph,'Explicit non-object');ui.api.saveGraph();
  assert.equal(ui.elements.get('status-pill').textContent,'Graph saved (connector difference)');
  assert.match(ui.elements.get('validation-list').children.map(n=>n.textContent).join(' '),/no connector repair is available/i);
  assert.equal(ui.elements.get('review-request-omissions').hidden,true);
  assert.deepEqual(find(ui.downloads[0].document).properties.connector,{id:'http',kind:'http',request:null});
  assert.deepEqual(ui.downloads[0].document.extra.source_workflow,workflow);
});

test('invalid imported HTTP policy stays recoverable without applying it to the embedded source',async()=>{
  for(const [field,value] of [['response_mode','private-canary'],['response_mode',null],
    ['allowed_origins','private-canary'],['allowed_origins',null]]){
    const workflow=draft('Policy recovery');const source=workflow.nodes[1];source.type='tool_call';
    source.connector={id:'http',kind:'http',request:{url:'https://example.invalid',response_mode:'metadata',allowed_origins:['https://example.invalid']}};
    const first=setup();first.api.loadDocument(workflow,'Loaded');first.api.saveGraph();
    const graph=first.downloads[0].document;
    const visual=graph.nodes.find(n=>n.properties.workflow_node_id===source.id);
    visual.properties.connector.request[field]=value;visual.title='Unsaved node title';
    const other=graph.nodes.find(n=>n.properties.workflow_node_id!==source.id);other.title='Safe unrelated title';
    let requests=0;const ui=setup(async()=>{requests++;return reply(validDslReport());});
    ui.api.loadDocument(graph,'Loaded invalid policy');
    const messages=()=>ui.elements.get('validation-list').children.map(n=>n.textContent).join(' ');
    assert.match(messages(),/HTTP.*policy.*Save Graph/i,field);assert.doesNotMatch(messages(),/private-canary/);
    await ui.api.saveWorkflow();assert.equal(requests,0,field);assert.equal(ui.downloads.length,0,field);
    ui.api.saveGraph();assert.equal(ui.downloads.length,1,field);
    assert.match(ui.elements.get('status-pill').textContent,/graph saved.*HTTP policy/i,field);
    const saved=ui.downloads[0].document;
    assert.deepEqual(saved.nodes.find(n=>n.properties.workflow_node_id===source.id).properties.connector.request[field],value);
    assert.deepEqual(saved.extra.source_workflow.nodes.find(n=>n.id===source.id),source);
    assert.equal(saved.extra.source_workflow.nodes.find(n=>n.id===other.properties.workflow_node_id).title,'Safe unrelated title');
    assert.deepEqual(copy(ui.api.source),workflow);
    saved.nodes.find(n=>n.properties.workflow_node_id===source.id).properties.connector.request[field]=source.connector.request[field];
    const repaired=setup();repaired.api.loadDocument(saved,'Repaired');
    assert.doesNotThrow(()=>repaired.api.workflowDslFromGraph());
  }
});

test('invalid graph policy cannot hide an unconfigured source HTTP request',()=>{
  const workflow=draft('Missing source');const source=workflow.nodes[1];source.type='tool_call';
  source.connector={id:'http',kind:'http'};
  const first=setup();first.api.loadDocument(workflow,'Loaded');first.api.saveGraph();
  const graph=first.downloads[0].document;
  graph.nodes.find(n=>n.properties.workflow_node_id===source.id).properties.connector.request={
    url:'https://example.invalid/visual',response_mode:'private-canary'};
  const ui=setup();ui.api.loadDocument(graph,'Loaded invalid policy');
  assert.match(ui.elements.get('http-draft-notice').textContent,/HTTP.*needs.*URL/i);
  assert.doesNotMatch(ui.elements.get('http-draft-notice').textContent,/private-canary|example\.invalid/);
  ui.api.saveGraph();assert.deepEqual(ui.downloads[0].document.extra.source_workflow.nodes.find(n=>n.id===source.id),source);
});

test('invalid HTTP policy recovery never discards pending invalid inspector edits',()=>{
  const workflow=draft('Pending recovery');const source=workflow.nodes[1];source.type='tool_call';
  source.connector={id:'http',kind:'http',request:{url:'https://example.invalid',response_mode:'metadata'}};
  const first=setup();first.api.loadDocument(workflow,'Loaded');first.api.saveGraph();const graph=first.downloads[0].document;
  graph.nodes.find(n=>n.properties.workflow_node_id===source.id).properties.connector.request.response_mode='invalid';
  const ui=setup();ui.api.loadDocument(graph,'Loaded');const node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===source.id);
  ui.api.renderInspector(node);ui.elements.get('node-http-body').value='{';ui.elements.get('node-http-body').emit('input');
  ui.api.renderInspector(null);ui.api.saveGraph();assert.equal(ui.downloads.length,0);
  ui.api.renderInspector(node);assert.equal(ui.elements.get('node-http-body').value,'{');
  ui.elements.get('node-http-body').value='null';ui.elements.get('node-http-body').emit('input');
  ui.api.saveGraph();assert.equal(ui.downloads.length,1);assert.match(ui.elements.get('status-pill').textContent,/HTTP policy/i);
  assert.equal(ui.downloads[0].document.nodes.find(n=>n.properties.workflow_node_id===source.id).properties.connector.request.body,null);
  assert.deepEqual(ui.downloads[0].document.extra.source_workflow.nodes.find(n=>n.id===source.id),source);
});

test('reserved JavaScript object names remain valid workflow node identities',()=>{
  for(const id of ['__proto__','constructor','toString']){
    const workflow=draft('Special');const old=workflow.nodes[1].id;workflow.nodes[1].id=id;
    if(workflow.entry===old)workflow.entry=id;
    for(const node of workflow.nodes)for(const key of ['on_success','on_failure','on_fallback'])if(node[key]===old)node[key]=id;
    for(const edge of workflow.edges){if(edge.from===old)edge.from=id;if(edge.to===old)edge.to=id;}
    const ui=setup();ui.api.loadDocument(workflow,'Loaded special');
    assert.equal(ui.elements.get('status-pill').textContent,'Loaded special',id);
    assert.equal(ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===id).properties.workflow_node_id,id);
    assert.equal(ui.api.graph.serialize().links.length,workflow.edges.length,id);
    assert.deepEqual(copy(ui.api.workflowDslFromGraph()),workflow,id);
  }
});

function attachInputReview(ui, getWorkflow = ui.api.workflowFromEditor) {
  vm.runInContext(fs.readFileSync(process.env.S2W_INPUT_REVIEW_MODULE || path.join(root,'web/input-review.js'),'utf8'),ui.context);
  const elements=Object.fromEntries(['panel','summary','fields','schema','schemaDetails','input','check','httpChecks','requests','clear','status','issues'].map(key=>[key,new Element()]));
  const review=ui.context.window.skill2workflowInputReview.create({elements,getWorkflow});
  review.reset(ui.api.source);ui.api.inputReview=review;
  return {elements,review};
}

test('input preflight refuses a graph node mismatch without sending a request',async()=>{
  let calls=0;const ui=setup(async()=>{calls++;throw new Error('unexpected');});
  const {elements,review}=attachInputReview(ui);
  const node=ui.context.LiteGraph.createNode('skill2workflow/step');node.properties.workflow_node_id='extra';ui.api.graph.add(node);
  await review.check();assert.equal(calls,0);assert.equal(elements.status.dataset.state,'error');
  assert.match(elements.status.textContent,/fix.*draft/i);assert.match(ui.elements.get('validation-list').children[0].textContent,/node set/i);
});

test('topology comparison distinguishes node identifiers containing edge separators',async()=>{
  const workflow=draft('Delimiters');workflow.entry='a->b';workflow.nodes=[
    {id:'a->b',type:'start',title:'Start',on_success:'c'},
    {id:'c',type:'step',title:'C',on_success:'a'},
    {id:'a',type:'step',title:'A',on_success:'b->c'},
    {id:'b->c',type:'end',title:'End'}];
  workflow.edges=[{id:'one',from:'a->b',to:'c',label:'success'},
    {id:'two',from:'c',to:'a',label:'success'},{id:'three',from:'a',to:'b->c',label:'success'}];
  let requests=0;const ui=setup(async()=>{requests++;return {ok:false,status:404};});ui.api.loadDocument(workflow,'Loaded');
  ui.api.graph.removeLink(ui.api.graph.serialize().links[0][0]);await ui.api.saveWorkflow();
  assert.equal(ui.downloads.length,0);assert.equal(requests,0);
  assert.match(ui.elements.get('validation-list').children.map(n=>n.textContent).join(' '),/topology.*match/i);
});

test('a disconnected port blocks DSL and preflight immediately, preserves a recovery graph, and clears on reload', async()=>{
  let requests=0; const ui=setup(async()=>{requests++;return {ok:false,status:404};});
  ui.api.saveGraph(); const intact=ui.downloads.pop().document, damaged=copy(intact);
  const [key, , , target, slot]=damaged.links[0];
  damaged.nodes.find(n=>n.id===target).inputs[slot].link=null;
  ui.api.loadDocument(damaged,'Loaded damaged graph');
  const errors=()=>ui.elements.get('validation-list').children.map(n=>n.textContent).join(' ');
  assert.match(errors(),/link.*ports.*reconnect/i);
  const {review}=attachInputReview(ui);
  await ui.api.validateCurrentWorkflow(); await review.check('requests'); await ui.api.saveWorkflow();
  assert.equal(requests,0); assert.equal(ui.downloads.length,0);
  ui.api.saveGraph();
  assert.match(ui.elements.get('status-pill').textContent,/graph saved.*wiring/i);
  const recovery=ui.downloads.pop().document;
  assert.equal(recovery.nodes.find(n=>n.id===target).inputs[slot].link,null);
  assert.deepEqual(recovery.extra.source_workflow,intact.extra.source_workflow);
  recovery.nodes.find(n=>n.id===target).inputs[slot].link=key;
  ui.api.loadDocument(recovery,'Loaded corrected graph');
  assert.match(errors(),/structure is valid/i);
  await ui.api.saveWorkflow(); assert.equal(requests,1);
  assert.deepEqual(ui.downloads.pop().document,intact.extra.source_workflow);
});

test('validation does not silently accept a phantom output, doubled port reference or unknown branch name',()=>{
  const ui=setup(); ui.api.saveGraph(); const base=ui.downloads.pop().document;
  for (const kind of ['phantom','duplicate','unknown','malformed port']) {
    const doc=copy(base), row=doc.links[0];
    const out=doc.nodes.find(n=>n.id===row[1]).outputs[row[2]];
    if (kind==='malformed port') doc.nodes[0].outputs.push('private-bad-port');
    else if (kind==='unknown') out.name='private-branch-name';
    else out.links.push(kind==='duplicate'?row[0]:'private-link-name');
    ui.api.loadDocument(doc,'Loaded');
    const issue=ui.elements.get('validation-list').children.map(n=>n.textContent).join(' ');
    assert.match(issue,/link.*ports/i,kind); assert.doesNotMatch(issue,/private-/i);
    assert.equal(ui.api.workflowFromEditor(),null);
  }
});

test('an HTTP URL correction survives wiring recovery without clearing the unrelated port warning',()=>{
  const ui=setup(), doc=draft('Unconfigured request'), action=doc.nodes.find(n=>n.type==='step');
  action.type='tool_call'; action.connector={id:'http',kind:'http'};
  ui.api.loadDocument(doc,'HTTP draft'); ui.api.saveGraph();
  const broken=ui.downloads.pop().document, link=broken.links[0];
  broken.nodes.find(n=>n.id===link[3]).inputs[link[4]].link=null;
  ui.api.loadDocument(broken,'Repair'); ui.api.renderInspector(ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===action.id));
  const notice=ui.elements.get('http-draft-notice'), url=ui.elements.get('node-http-url');
  assert.match(notice.textContent,/needs an HTTP\(S\) URL/i);
  url.value='https://example.invalid/review'; url.emit('input');
  assert.match(notice.textContent,/No missing HTTP request URL/);
  assert.match(ui.elements.get('validation-list').children.map(n=>n.textContent).join(' '),/link.*ports/i);
  ui.api.saveGraph(); const recovery=ui.downloads.pop().document;
  assert.equal(recovery.nodes.find(n=>n.id===link[3]).inputs[link[4]].link,null);
  const reconnect=ui.elements.get('reconnect-ports');
  assert.equal(reconnect.hidden,false);
  reconnect.emit('click'); assert.equal(reconnect.hidden,true);
  assert.deepEqual(copy(ui.api.graph.serialize().links),broken.links);
  assert.equal(ui.api.graph.getNodeById(link[3]).inputs[link[4]].link,link[0]);
  const expected=copy(doc); expected.nodes.find(n=>n.id===action.id).connector.request={url:'https://example.invalid/review'};
  assert.deepEqual(copy(ui.api.workflowFromEditor()),expected);
});

test('reconnect fills only missing references across parallel connections without changing order or pending inspector text',()=>{
  assert.match(html,/<button[^>]+id="reconnect-ports"[^>]+type="button"[^>]+aria-describedby="validation-list"[^>]+hidden[^>]*>Reconnect missing ports</);
  const ui=setup(), workflow=draft('Parallel repair');
  const action=workflow.nodes.find(n=>n.type==='step');action.type='tool_call';action.connector={id:'http',kind:'http'};
  workflow.edges.push({...workflow.edges[0],id:'second-edge'});
  ui.api.loadDocument(workflow,'Source');ui.api.saveGraph();const doc=ui.downloads.pop().document;
  const a=doc.links[0],b=doc.links.at(-1),src=doc.nodes.find(n=>n.id===a[1]),dst=doc.nodes.find(n=>n.id===a[3]);
  src.outputs[a[2]].links=[b[0]]; dst.inputs[a[4]].link=null; dst.inputs[b[4]].link=null;
  src.pos=[333,444]; ui.api.loadDocument(doc,'Repair');const button=ui.elements.get('reconnect-ports');
  assert.equal(button.hidden,false);const node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===action.id);
  ui.api.renderInspector(node);
  const body=ui.elements.get('node-http-body');body.value='{';body.emit('input');
  let focused=false;ui.elements.get('validation-list').focus=()=>{focused=true;};
  button.emit('click');assert.equal(focused,true);assert.equal(button.hidden,true);assert.equal(body.value,'{');
  const repaired=ui.api.graph.serialize();
  assert.deepEqual(copy(repaired.links),doc.links);assert.deepEqual(copy(ui.api.source),workflow);
  assert.deepEqual(copy(ui.api.graph.getNodeById(src.id).outputs[a[2]].links),[b[0],a[0]]);
  assert.deepEqual(Array.from(ui.api.graph.getNodeById(src.id).pos),[333,444]);
  assert.equal(ui.api.graph.getNodeById(dst.id).inputs[a[4]].link,a[0]);
  assert.equal(ui.api.graph.getNodeById(dst.id).inputs[b[4]].link,b[0]);
  assert.equal(ui.api.workflowFromEditor(),null);assert.equal(ui.downloads.length,0);
});

test('reconnect refuses conflicts, missing source evidence, and a stale offer without partially mutating the graph',()=>{
  const ui=setup();ui.api.saveGraph();const base=ui.downloads.pop().document;
  for (const kind of ['phantom ref','branch mismatch','transition mismatch','missing port','non-flow port','shared input','no source','stale']) {
    const doc=copy(base), [a,b]=doc.links;
    const src=doc.nodes.find(n=>n.id===a[1]), dst=doc.nodes.find(n=>n.id===a[3]);
    dst.inputs[a[4]].link=null;
    if(kind==='phantom ref') src.outputs[a[2]].links.push('not-a-wire');
    if(kind==='branch mismatch') doc.extra.source_workflow.edges.push({...doc.extra.source_workflow.edges[0],id:'extra'});
    if(kind==='transition mismatch') doc.extra.source_workflow.nodes.find(n=>n.id===src.properties.workflow_node_id).on_success='another-node';
    if(kind==='missing port') b[4]=999;
    if(kind==='non-flow port') dst.inputs[a[4]].type='number';
    if(kind==='shared input') {b[3]=a[3];b[4]=a[4];}
    if(kind==='no source') delete doc.extra.source_workflow;
    ui.api.loadDocument(doc,'Conflict'); const button=ui.elements.get('reconnect-ports');
    assert.equal(button.hidden,kind!=='stale',kind);
    if(kind==='stale') ui.api.graph.getNodeById(src.id).outputs[a[2]].links.push('new-conflict');
    const before=ui.snapshot();button.emit('click');assert.equal(ui.snapshot(),before,kind);
    assert.equal(button.hidden,true,kind);
  }
  assert.equal(ui.downloads.length,0);
});

test('reconnecting marks the graph unsaved and retires an in-flight example without requesting a workflow check',async()=>{
  const slow=deferred();let requests=0;
  const ui=setup(()=>{requests++;return slow.promise;});ui.api.saveGraph();const doc=ui.downloads.pop().document;
  const row=doc.links[0];doc.nodes.find(n=>n.id===row[3]).inputs[row[4]].link=null;
  ui.api.loadDocument(doc,'Repair');
  const loading=ui.api.loadSample();
  ui.elements.get('reconnect-ports').emit('click');const repaired=ui.snapshot();
  slow.resolve(reply(draft('Late example')));await loading;
  assert.equal(ui.snapshot(),repaired);assert.equal(requests,1);assert.equal(ui.downloads.length,0);
  let prompted=false;ui.context.window.confirm=()=>{prompted=true;return false;};
  await ui.api.loadSample();assert.equal(prompted,true);assert.equal(requests,1);
});

test('every shipped LiteGraph export yields unchanged DSL before and after reconnecting its missing port references',()=>{
  const dir=path.join(root,'examples/workflows'), ui=setup();
  const names=fs.readdirSync(dir).filter(n=>n.endsWith('.workflow.json'));
  assert.ok(names.length);
  for (const name of names) {
    const graph=name.replace(/\.workflow\.json$/,'.litegraph.json');
    const visual=JSON.parse(fs.readFileSync(path.join(dir,graph),'utf8'));
    const expected=JSON.parse(fs.readFileSync(path.join(dir,name),'utf8'));
    ui.api.loadDocument(visual,name);assert.deepEqual(copy(ui.api.workflowFromEditor()),expected,name);
    const reconnect=ui.elements.get('reconnect-ports');assert.equal(reconnect.hidden,true,name);
    for (const node of visual.nodes) {
      for (const port of node.inputs || []) port.link=null;
      for (const port of node.outputs || []) port.links=[];
    }
    ui.api.loadDocument(visual,name);assert.equal(reconnect.hidden,false,name);
    reconnect.emit('click');assert.equal(reconnect.hidden,true,name);
    assert.deepEqual(copy(ui.api.graph.serialize().links),visual.links,name);
    assert.deepEqual(copy(ui.api.workflowFromEditor()),expected,name);
  }
});

test('graph validation compares branch multiplicity while accepting declared parallel edges',async()=>{
  let requests=0; const ui=setup(async()=>{requests++;return {ok:false,status:404};});
  const workflow=draft('Parallel edges');
  workflow.edges.push({...workflow.edges[0],id:'second-edge'});
  ui.api.loadDocument(workflow,'Parallel');
  await ui.api.saveWorkflow(); assert.equal(requests,1); assert.deepEqual(ui.downloads.pop().document,workflow);
  ui.api.saveGraph(); const missing=ui.downloads.pop().document, row=missing.links.pop();
  const output=missing.nodes.find(n=>n.id===row[1]).outputs[row[2]];
  output.links=output.links.filter(id=>id!==row[0]); missing.nodes.find(n=>n.id===row[3]).inputs[row[4]].link=null;
  ui.api.loadDocument(missing,'Missing parallel edge');
  assert.match(ui.elements.get('validation-list').children.map(n=>n.textContent).join(' '),/topology.*match/i);
  await ui.api.saveWorkflow(); assert.equal(requests,1); assert.equal(ui.downloads.length,0);
  ui.api.saveGraph(); assert.match(ui.elements.get('status-pill').textContent,/graph saved.*topology mismatch/i);
});

test('loading a graph schedules no connection checks for the detached candidate; live callbacks share one frame',()=>{
  const ui=setup(), frames=[];
  ui.context.window.requestAnimationFrame=fn=>{frames.push(fn);};
  const old=ui.api.graph;
  ui.api.loadDocument(draft('Replacement'),'Loaded');
  const node=ui.api.graph._nodes[0];
  assert.equal(frames.length,0);
  old._nodes[0].onConnectionsChange(); assert.equal(frames.length,0);
  node.onConnectionsChange(); node.onConnectionsChange(); assert.equal(frames.length,1);
  frames.shift()(); node.onConnectionsChange(); assert.equal(frames.length,1);
});

test('fallback topology can be validated and saved, but a removed fallback cannot be silently ignored',async()=>{
  const workflow=draft('Fallback');const node=workflow.nodes[4];node.type='tool_call';node.connector={id:'http',kind:'http'};
  node.on_fallback=workflow.nodes[1].id;workflow.edges.push({id:'fallback-edge',from:node.id,to:node.on_fallback,label:'fallback'});
  let requests=0;const ui=setup(async()=>{requests++;return reply(validDslReport());});ui.api.loadDocument(workflow,'Loaded');
  await ui.api.saveWorkflow();assert.equal(ui.downloads.length,1);assert.deepEqual(ui.downloads[0].document,workflow);
  const graphNode=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===node.id);
  const slot=graphNode.outputs.findIndex(output=>output.name==='fallback');
  const link=ui.api.graph.serialize().links.find(item=>item[1]===graphNode.id&&item[2]===slot);assert.ok(link);
  ui.api.graph.removeLink(link[0]);await ui.api.saveWorkflow();
  assert.equal(requests,1);assert.equal(ui.downloads.length,1);
  assert.match(ui.elements.get('validation-list').children.map(n=>n.textContent).join(' '),/topology.*match/i);
  ui.api.saveGraph();assert.equal(ui.downloads.length,2);
  assert.match(ui.elements.get('status-pill').textContent,/graph saved.*topology mismatch/i);
});

test('unlabeled failure and fallback edges can be saved without rewriting the DSL',async()=>{
  for(const branch of ['failure','fallback'])for(const label of [null,'next','legacy_hint']){
    const workflow=draft('Legacy');const node=workflow.nodes[4];node.type='tool_call';node.connector={id:'http',kind:'http'};
    let edge;
    if(branch==='fallback'){
      node.on_fallback=workflow.nodes[1].id;edge={id:'fallback-edge',from:node.id,to:node.on_fallback};workflow.edges.push(edge);
    }else{edge=workflow.edges.find(e=>e.from===node.id&&e.label==='failure');delete edge.label;}
    if(label!==null)edge.label=label;
    let requests=0;const ui=setup(async()=>{requests++;return reply(validDslReport());});ui.api.loadDocument(workflow,'Loaded');
    await ui.api.saveWorkflow();assert.equal(requests,1,branch+' '+label);assert.equal(ui.downloads.length,1,branch+' '+label);
    assert.deepEqual(ui.downloads[0].document,workflow,branch+' '+label);
  }
});

test('shared failure and fallback targets use the same branch choice in the editor',async()=>{
  for(const [label,expected] of [[null,'fallback'],['next','fallback'],['failure','failure']]){
    const workflow=draft('Shared');const item=workflow.nodes[4];item.type='tool_call';item.connector={id:'http',kind:'http'};
    item.on_fallback=item.on_failure;const edge=workflow.edges.find(e=>e.from===item.id&&e.to===item.on_failure);
    delete edge.label;if(label!==null)edge.label=label;
    const ui=setup(async()=>reply(validDslReport()));ui.api.loadDocument(workflow,'Loaded');
    const graphNode=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id);
    const target=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.on_failure);
    const link=ui.api.graph.serialize().links.find(row=>row[1]===graphNode.id&&row[3]===target.id);
    assert.equal(graphNode.outputs[link[2]].name,expected,String(label));
    await ui.api.saveWorkflow();assert.equal(ui.downloads.length,1,String(label));assert.deepEqual(ui.downloads[0].document,workflow);
  }
});

test('branch outputs accept DSL target types but terminal nodes cannot connect out',()=>{
  const workflow=draft('Fallback'),item=workflow.nodes[4];item.type='tool_call';item.connector={id:'http',kind:'http'};
  item.on_fallback=workflow.nodes[1].id;workflow.edges.push({id:'fallback-edge',from:item.id,to:item.on_fallback,label:'fallback'});
  const ui=setup();ui.api.loadDocument(workflow,'Loaded');
  const node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id);
  const failure=ui.api.graph._nodes.find(n=>n.properties.node_type==='failure');
  const normal=ui.api.graph._nodes.find(n=>n.properties.node_type==='step');
  const slot=name=>node.outputs.findIndex(output=>output.name===name);
  assert.equal(ui.api.connectionAllowed(node,slot('fallback'),failure),true);
  assert.equal(ui.api.connectionAllowed(node,slot('fallback'),normal),true);
  assert.equal(ui.api.connectionAllowed(node,slot('failure'),normal),true);
  assert.equal(ui.api.connectionAllowed(node,slot('success'),failure),true);
  assert.equal(ui.api.connectionAllowed(failure,0,normal),false);
});

test('existing DSL branches to recovery nodes or failure terminals remain editable',async()=>{
  for(const branch of ['failure-to-recovery','success-to-failure']){
    const workflow=draft('Branch');const node=workflow.nodes[4];node.type='tool_call';node.connector={id:'http',kind:'http'};
    if(branch==='failure-to-recovery'){
      const edge=workflow.edges.find(e=>e.from===node.id&&e.label==='failure');node.on_failure=workflow.nodes[1].id;edge.to=node.on_failure;
    }else{
      const edge=workflow.edges.find(e=>e.from===node.id&&e.to===node.on_success);node.on_fallback=node.on_success;
      workflow.edges.push({id:'fallback-edge',from:node.id,to:node.on_fallback,label:'fallback'});
      node.on_success='failure';edge.to='failure';edge.label='success';
    }
    let requests=0;const ui=setup(async()=>{requests++;return reply(validDslReport());});ui.api.loadDocument(workflow,'Loaded');
    assert.equal(ui.elements.get('status-pill').textContent,'Loaded',branch);
    await ui.api.saveWorkflow();assert.equal(requests,1,branch);assert.equal(ui.downloads.length,1,branch);
    assert.deepEqual(ui.downloads[0].document,workflow,branch);
    ui.api.saveGraph();assert.equal(ui.downloads.length,2,branch);assert.equal(ui.elements.get('status-pill').textContent,'Graph saved',branch);
  }
});

test('adding or removing an isolated node invalidates input review and pending replacement immediately',async()=>{
  for(const action of ['add','remove']){
    const ui=setup();const node=ui.context.LiteGraph.createNode('skill2workflow/step');
    node.properties.workflow_node_id='new-isolated-node';
    if(action==='remove')ui.api.graph.add(node);
    let invalidations=0;ui.api.inputReview={invalidate(){invalidations++;}};
    const read=deferred();const pending=ui.json(read.promise);
    if(action==='add')ui.api.graph.add(node);else ui.api.graph.remove(node);
    assert.equal(invalidations,1,action);
    assert.equal(ui.elements.get('status-pill').textContent,'Draft changed',action);
    const snapshot=ui.snapshot();read.resolve(JSON.stringify(draft('Stale')));await pending;
    assert.equal(ui.snapshot(),snapshot,action);
    assert.equal(ui.api.source.workflow.name,'Original',action);
  }
});

test('a late streamed compile response cannot replace a draft changed during body reading',async()=>{
  const chunk=deferred();let reading=false,signal,done=false;
  const ui=setup(async(_url,options)=>{
    signal=options.signal;
    return {ok:true,headers:{get:()=>null},body:{getReader(){return {
      read(){reading=true;if(done)return Promise.resolve({done:true});done=true;return chunk.promise;},
      releaseLock(){},cancel(){return Promise.resolve();}
    };}}};
  });
  await ui.stage();const pending=ui.api.compileStagedSkill();
  for(let i=0;i<5&&!reading;i++)await Promise.resolve();assert.equal(reading,true);
  const node=ui.context.LiteGraph.createNode('skill2workflow/step');node.properties.workflow_node_id='new-isolated-node';
  ui.api.graph.add(node);assert.equal(signal.aborted,true);const snapshot=ui.snapshot();
  chunk.resolve({done:false,value:new TextEncoder().encode(JSON.stringify(compiled('Stale')))});await pending;
  assert.equal(ui.snapshot(),snapshot);assert.equal(ui.api.source.workflow.name,'Original');
});

test('isolated node changes clear real input-review results and fence late responses',async()=>{
  for(const action of ['add','remove']){
   for(const phase of ['completed','inflight']){
    let delay=false, signal, late=deferred();
    const ui=setup(async(_url,options)=>{
      const workflow=JSON.parse(options.body).workflow;signal=options.signal;
      const payload={schema_version:'skill2workflow-workflow-preflight-0.1.0',workflow:workflow.workflow,ready:true,
        input:{status:'valid',error_code:null,error_path:null},summary:{node_count:0,connector_node_count:0,
          side_effecting_node_count:0,mapping_count:0,blocked_node_count:0,issue_count:0},nodes:[],issues:[],
        safety:{side_effect_free:true,connector_calls:false,credentials_resolved:false,raw_values_included:false}};
      const bytes=new TextEncoder().encode(JSON.stringify(payload));
      const response={ok:true,status:200,headers:{get:()=>String(bytes.length)},
        body:new ReadableStream({start(controller){controller.enqueue(bytes);controller.close();}})};
      return delay?late.promise:response;
    });
    let node;
    if(action==='remove'){
      const workflow=draft('Original');workflow.nodes.push({id:'isolated',type:'end',title:'Isolated'});
      ui.api.loadDocument(workflow,'Loaded');node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id==='isolated');
    }else{
      node=ui.context.LiteGraph.createNode('skill2workflow/step');node.properties.workflow_node_id='isolated';
    }
    const {elements,review}=attachInputReview(ui,ui.api.workflowDslFromGraph);
    await review.check();assert.equal(elements.status.dataset.state,'ready',action);
    let pending;
    if(phase==='inflight'){
      delay=true;pending=review.check();assert.equal(elements.status.dataset.state,'checking',action);await new Promise(resolve=>setImmediate(resolve));
    }
    if(action==='add')ui.api.graph.add(node);else ui.api.graph.remove(node);
    if(phase==='inflight'){
      assert.equal(signal.aborted,true,action);late.resolve({ok:false,status:500});await pending;
    }
    assert.equal(elements.status.dataset.state,'unchecked',action);
   }
  }
});

test('timeout and retry backoff edits independently survive selecting another node and export',()=>{
  for(const [field,value] of [['node-timeout',1234],['node-retry-backoff',25]]){
    const ui=setup();const node=ui.api.graph._nodes.find(n=>n.properties.retry);
    assert.ok(node);const original=copy(ui.api.source);ui.api.renderInspector(node);
    ui.elements.get(field).value=String(value);ui.elements.get(field).emit('input');
    ui.api.renderInspector(null);ui.api.renderInspector(node);
    assert.equal(ui.elements.get(field).value,String(value));
    const exported=copy(ui.api.workflowDslFromGraph());
    const expected=copy(original).nodes.find(n=>n.id===node.properties.workflow_node_id);
    if(field==='node-timeout') expected.timeout_ms=value;else expected.retry.backoff_ms=value;
    const expectedWorkflow=copy(original);expectedWorkflow.nodes[expectedWorkflow.nodes.findIndex(n=>n.id===expected.id)]=expected;
    assert.deepEqual(exported,expectedWorkflow);assert.deepEqual(copy(ui.api.source),original);
  }
});

test('invalid timeout and retry backoff inputs are reported without mutating the graph',()=>{
  for(const field of ['node-timeout','node-retry-backoff']){
    const ui=setup();const node=ui.api.graph._nodes.find(n=>n.properties.retry);ui.api.renderInspector(node);
    const before=copy(node.properties);ui.elements.get(field).value='-1';ui.elements.get(field).emit('input');
    assert.equal(ui.elements.get('status-pill').textContent,'Invalid input');
    assert.deepEqual(copy(node.properties),before);assert.throws(()=>ui.api.workflowDslFromGraph());
  }
});

test('numeric fields preserve incomplete text instead of browser number sanitization',()=>{
  for(const id of ['node-timeout','node-retry-max','node-retry-backoff','node-http-timeout']){
    const tag=html.match(new RegExp('<input\\b[^>]*id="'+id+'"[^>]*>'));
    assert.ok(tag, id);assert.match(tag[0],/type="text"/);assert.match(tag[0],/inputmode="numeric"/);
  }
});

test('incomplete numeric edits remain pending across selection and block export',()=>{
  for(const field of ['node-timeout','node-retry-max','node-retry-backoff','node-http-timeout']){
    for(const value of ['-','1e','  ','0x10']){
      const workflow=draft('Numeric');const item=workflow.nodes.find(n=>n.type==='step');
      item.type='tool_call';item.connector={id:'http',kind:'http',request:{url:'https://example.invalid',timeout_ms:500}};
      const ui=setup();ui.api.loadDocument(workflow,'Loaded');const node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id);
      ui.api.renderInspector(node);const before=copy(node.properties);
      ui.elements.get(field).value=value;ui.elements.get(field).emit('input');
      assert.equal(ui.elements.get('status-pill').textContent,'Invalid input',field+' '+JSON.stringify(value));
      assert.deepEqual(copy(node.properties),before);ui.api.renderInspector(null);
      assert.throws(()=>ui.api.workflowDslFromGraph(),/pending|invalid/i);
      ui.api.renderInspector(node);assert.equal(ui.elements.get(field).value,value);
      ui.elements.get(field).value='123';ui.elements.get(field).emit('input');
      assert.doesNotThrow(()=>ui.api.workflowDslFromGraph());
    }
  }
});

test('numeric edits never round unsafe integers, fractional values or underflow to another integer',()=>{
  for(const field of ['node-timeout','node-retry-max','node-retry-backoff','node-http-timeout']){
    for(const value of ['9007199254740993','9007199254740991.1','1e-1000','0.00000000000000000001']){
      const workflow=draft('Precision');const item=workflow.nodes.find(n=>n.type==='step');
      item.type='tool_call';item.connector={id:'http',kind:'http',request:{url:'https://example.invalid',timeout_ms:500}};
      const ui=setup();ui.api.loadDocument(workflow,'Loaded');const node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id);
      ui.api.renderInspector(node);const before=copy(node.properties);
      ui.elements.get(field).value=value;ui.elements.get(field).emit('input');
      assert.equal(ui.elements.get('status-pill').textContent,'Invalid input',field+' '+value);
      assert.deepEqual(copy(node.properties),before);ui.api.renderInspector(null);
      assert.throws(()=>ui.api.workflowDslFromGraph(),/pending|invalid/i);
      ui.api.renderInspector(node);assert.equal(ui.elements.get(field).value,value);
    }
  }
});

test('exact decimal and exponent integers remain usable, including the safe integer boundary',()=>{
  for(const [field,value,expected] of [['node-timeout','1e3',1000],['node-retry-max','1.0',1],
    ['node-retry-max','9007199254740991',9007199254740991],['node-http-timeout','9007199254740991',9007199254740991]]){
    const workflow=draft('Exact');const item=workflow.nodes.find(n=>n.type==='step');
    item.type='tool_call';item.connector={id:'http',kind:'http',request:{url:'https://example.invalid',timeout_ms:500}};
    const ui=setup();ui.api.loadDocument(workflow,'Loaded');const node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id);
    ui.api.renderInspector(node);ui.elements.get(field).value=value;ui.elements.get(field).emit('input');
    assert.equal(ui.elements.get('status-pill').textContent,'Valid',field+' '+value);
    if(field==='node-timeout')assert.equal(node.properties.timeout_ms,expected);
    if(field==='node-retry-max')assert.equal(node.properties.retry.max_attempts,expected);
    if(field==='node-http-timeout')assert.equal(node.properties.connector.request.timeout_ms,expected);
  }
});

test('saving a layout or title preserves legacy scalar HTTP timeouts instead of normalizing them',()=>{
  for(const original of [0.5,'3000',true,false,null,0,125]){
    const workflow=draft('Existing');const item=workflow.nodes.find(n=>n.type==='step');
    item.type='tool_call';item.connector={id:'http',kind:'http',request:{url:'https://example.invalid',timeout_ms:original}};
    const ui=setup();ui.api.loadDocument(workflow,'Loaded');
    const node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id);node.pos=[120,200];
    ui.api.renderInspector(node);ui.elements.get('node-title').value='Reviewed';ui.elements.get('node-title').emit('input');
    assert.equal(ui.elements.get('status-pill').textContent,'Valid',String(original));
    const result=ui.api.workflowDslFromGraph().nodes.find(n=>n.id===item.id);
    assert.equal(result.connector.request.timeout_ms,original);
    assert.equal(item.connector.request.timeout_ms,original);
  }
});

test('changed graph HTTP timeouts are not coerced from booleans, arrays, null or fractions',()=>{
  for(const changed of [true,false,null,[],[1],0.5,-0.5,'1.0000000000000001']){
    const workflow=draft('Existing');const item=workflow.nodes.find(n=>n.type==='step');
    item.type='tool_call';item.connector={id:'http',kind:'http',request:{url:'https://example.invalid',timeout_ms:1}};
    const ui=setup();ui.api.loadDocument(workflow,'Loaded');
    const node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id);
    node.properties.connector.request.timeout_ms=changed;
    assert.throws(()=>ui.api.workflowDslFromGraph(),/timeout_ms.*integer/,String(changed));
    assert.equal(item.connector.request.timeout_ms,1);
  }
});

test('first tool retry requires an explicit edit; dormant graph values never become sibling overrides',()=>{
  for(const initial of [{},{retry:null}]){
    const workflow=draft('First retry'), item=workflow.nodes.find(n=>n.type==='step');
    item.type='tool_call';item.connector={id:'http',kind:'http',request:{url:'https://example.invalid'}};
    delete item.retry;Object.assign(item,initial);
    workflow.policies={default_retry:{max_attempts:2,backoff_ms:125}};
    const ui=setup();ui.api.loadDocument(workflow,'Loaded');
    const node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id);
    const exported=()=>copy(ui.api.workflowDslFromGraph()).nodes.find(n=>n.id===item.id);
    const original=copy(item);
    const count=ui.elements.get('node-retry-max'),delay=ui.elements.get('node-retry-backoff');
    ui.api.renderInspector(node);
    assert.equal(count.disabled,false);assert.equal(delay.disabled,false);
    assert.deepEqual(exported(),original);
    node.properties.retry={max_attempts:7,backoff_ms:333};ui.api.renderInspector(node);
    assert.equal(count.value,'');assert.equal(delay.value,'');
    assert.deepEqual(exported(),original);
    assert.deepEqual(copy(node.properties.retry),{max_attempts:7,backoff_ms:333});
    delay.value='0';delay.emit('input');
    assert.deepEqual(exported(),{...original,retry:{backoff_ms:0}});
    assert.deepEqual(copy(node.properties.retry),{backoff_ms:0});
    ui.api.saveGraph();
    const saved=ui.downloads.at(-1).document;
    assert.equal(saved.nodes.find(n=>n.properties.workflow_node_id===item.id).properties.declare_retry,true);
    delay.value='';delay.emit('input');assert.deepEqual(exported(),original);
    ui.api.loadDocument(saved,'Reopen');assert.deepEqual(exported(),{...original,retry:{backoff_ms:0}});
    assert.deepEqual(item,original);
  }
});

test('a pending invalid connector edit cannot partially declare the first retry',()=>{
  const workflow=draft('Atomic declaration'),item=workflow.nodes.find(n=>n.type==='step');
  item.type='tool_call';item.connector={id:'http',kind:'http',request:{url:'https://example.invalid'}};
  delete item.retry;
  const ui=setup();ui.api.loadDocument(workflow,'Loaded');
  const node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id);
  ui.api.renderInspector(node);
  const before=copy(node.properties),body=ui.elements.get('node-http-body'),count=ui.elements.get('node-retry-max');
  body.value='{';body.emit('input');count.value='1';count.emit('input');
  assert.deepEqual(copy(node.properties),before);assert.throws(()=>ui.api.workflowDslFromGraph());
  body.value='{}';body.emit('input');
  assert.deepEqual(copy(ui.api.workflowDslFromGraph()).nodes.find(n=>n.id===item.id).retry,{max_attempts:1});
});

test('retry preview changes on input, hides pending values, and does not carry a limit to another node',()=>{
  const w=draft('Retry preview'),item=w.nodes.find(n=>n.type==='step');
  item.type='tool_call';delete item.retry;
  item.connector={id:'http',kind:'http',request:{url:'https://example.invalid/'}};
  w.policies.default_retry={max_attempts:2,backoff_ms:125};
  const ui=setup();ui.api.loadDocument(w,'Original');
  const node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id);
  ui.api.renderInspector(node);
  const note=ui.elements.get('retry-preview'),count=ui.elements.get('node-retry-max');
  const edit=(field,text)=>{field.value=text;field.emit('input');};
  edit(count,'0');assert.match(note.textContent,/no retries \(node override\)/i);assert.match(note.textContent,/unused/);
  edit(count,'');assert.match(note.textContent,/up to 2 retries \(workflow default\)/);
  const delay=ui.elements.get('node-retry-backoff');edit(delay,'5e1');
  assert.match(note.textContent,/50 ms \(node override\)/);
  const body=ui.elements.get('node-http-body');edit(body,'{');edit(count,'4');
  assert.match(note.textContent,/unfinished edits/i);assert.doesNotMatch(note.textContent,/per visit/);
  ui.api.renderInspector(ui.api.graph._nodes.find(n=>n!==node));assert.equal(note.hidden,true);
  ui.api.renderInspector(node);assert.match(note.textContent,/unfinished edits/i);
  edit(body,'{}');assert.match(note.textContent,/up to 4 retries \(node override\)/);
  assert.deepEqual(copy(ui.api.workflowDslFromGraph()).nodes.find(n=>n.id===item.id).retry,{max_attempts:4,backoff_ms:50});
  assert.deepEqual(ui.api.source.nodes.find(n=>n.id===item.id).retry,undefined);
});

test('export keeps legacy unused retry values for recovery and offers a separate scoped copy',()=>{
  const w=draft('Retry review'), tool=w.nodes.find(n=>n.type==='step'), gate=w.nodes.find(n=>n.type==='human_gate');
  tool.type='tool_call'; tool.connector={id:'http',kind:'http',request:{url:'https://example.invalid/'}};
  delete tool.retry;gate.retry=null;w.policies.default_retry={max_attempts:2,backoff_ms:125};
  const ui=setup();ui.api.loadDocument(w,'Original');
  const live=id=>ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===id);
  live(tool.id).properties.retry={max_attempts:0,backoff_ms:null,'x-view':{keep:true}};
  live(gate.id).properties.retry={backoff_ms:125};live(gate.id).properties.declare_retry=true;
  ui.api.saveGraph();
  assert.equal(ui.elements.get('status-pill').textContent,'Graph saved (unused retry fields)');
  const recovery=ui.downloads[0],button=ui.elements.get('download-retry-copy');
  assert.equal(button.hidden,false);assert.deepEqual(recovery.document.extra.source_workflow,w);
  button.emit('click');const cleaned=ui.downloads[1];
  assert.notEqual(cleaned.filename,recovery.filename);
  const expected=copy(recovery.document),props=id=>expected.nodes.find(n=>n.properties.workflow_node_id===id).properties;
  delete props(tool.id).retry.max_attempts;delete props(gate.id).retry.backoff_ms;
  assert.deepEqual(cleaned.document,expected);
  assert.equal(live(tool.id).properties.retry.max_attempts,0);
  ui.api.loadDocument(cleaned.document,'Copy');ui.api.saveGraph();
  assert.equal(ui.elements.get('status-pill').textContent,'Graph saved');
  assert.equal(button.hidden,true);button.emit('click');assert.equal(ui.downloads.length,3);
});

test('a visual first-retry declaration requires a tool call and a literal boolean',()=>{
  for(const type of ['step','tool_call']){
    const workflow=draft('Legacy'),item=workflow.nodes.find(n=>n.type==='step');
    delete item.retry;item.type=type;
    if(type==='tool_call')item.connector={id:'http',kind:'http',request:{url:'https://example.invalid'}};
    const ui=setup();ui.api.loadDocument(workflow,'Loaded');
    const node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id);
    node.properties.retry={max_attempts:2};
    for(const flag of [false,1,'true',true]){
      node.properties.declare_retry=flag;ui.api.renderInspector(node);
      const declared=type==='tool_call' && flag===true;
      assert.equal(ui.elements.get('node-retry-max').disabled,type!=='tool_call');
      assert.equal(String(ui.elements.get('node-retry-max').value),declared?'2':'');
      assert.deepEqual(copy(ui.api.workflowDslFromGraph()).nodes.find(n=>n.id===item.id).retry,
        declared?{max_attempts:2}:undefined);
    }
  }
});

test('editing another field keeps null inherited retries distinct from explicit zero and absence',()=>{
  for(const retry of [{},{max_attempts:null,backoff_ms:null},{max_attempts:0,backoff_ms:null},{backoff_ms:0}]){
    const workflow=draft('Existing');const item=workflow.nodes.find(n=>n.type==='step');
    item.retry=copy(retry);workflow.policies={default_retry:{max_attempts:2,backoff_ms:125}};
    const ui=setup();ui.api.loadDocument(workflow,'Loaded');
    const node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id);
    ui.api.renderInspector(node);ui.elements.get('node-title').value='Reviewed';ui.elements.get('node-title').emit('input');
    assert.equal(ui.elements.get('status-pill').textContent,'Valid');
    assert.deepEqual(copy(ui.api.workflowDslFromGraph()).nodes.find(n=>n.id===item.id).retry,retry);
  }
});

test('clearing either retry override in the inspector survives selection, graph save and DSL export',()=>{
  for(const [field,key] of [['node-retry-max','max_attempts'],['node-retry-backoff','backoff_ms']]){
    const workflow=draft('Clear override'), item=workflow.nodes.find(n=>n.type==='step');
    const original={max_attempts:0,backoff_ms:300}; item.retry=copy(original);
    workflow.policies={default_retry:{max_attempts:2,backoff_ms:125}};
    const ui=setup();ui.api.loadDocument(workflow,'Loaded');
    const node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id);
    ui.api.renderInspector(node);const input=ui.elements.get(field);
    input.value='';input.emit('input');
    const expected=copy(original);delete expected[key];
    const exported=()=>copy(ui.api.workflowDslFromGraph()).nodes.find(n=>n.id===item.id).retry;
    assert.deepEqual(exported(),expected);
    ui.api.renderInspector(null);ui.api.renderInspector(node);assert.equal(input.value,'');
    ui.api.saveGraph();const saved=ui.downloads.at(-1).document;
    assert.deepEqual(saved.nodes.find(n=>n.properties.workflow_node_id===item.id).properties.retry,
      {...original,[key]:null});
    ui.api.loadDocument(saved,'Reopened graph');
    ui.api.renderInspector(ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id));
    assert.equal(input.value,'');assert.deepEqual(exported(),expected);
    input.value='0';input.emit('input');assert.deepEqual(exported(),{...original,[key]:0});
    assert.deepEqual(item.retry,original);
  }
});

test('a sparse visual retry shows the retained source override and only changes it when edited',()=>{
  for(const sparse of [{},null,undefined]){
    const workflow=draft('Sparse'), item=workflow.nodes.find(n=>n.type==='step');
    item.retry={max_attempts:3,backoff_ms:0};
    const ui=setup();ui.api.loadDocument(workflow,'Loaded');
    const node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id);
    if(sparse===undefined) delete node.properties.retry; else node.properties.retry=sparse;
    ui.api.renderInspector(node);
    const count=ui.elements.get('node-retry-max'),delay=ui.elements.get('node-retry-backoff');
    assert.equal(count.disabled,false);assert.equal(delay.disabled,false);
    assert.equal(String(count.value),'3');assert.equal(String(delay.value),'0');
    ui.elements.get('node-title').value='Reviewed';ui.elements.get('node-title').emit('input');
    assert.deepEqual(copy(node.properties).retry,sparse);
    delay.value='';delay.emit('input');
    assert.deepEqual(copy(node.properties.retry),{backoff_ms:null});
    assert.deepEqual(copy(ui.api.workflowDslFromGraph()).nodes.find(n=>n.id===item.id).retry,{max_attempts:3});
  }
});

test('selecting a malformed graph retry value never repairs it via its textbox representation',()=>{
  for(const value of [[1],[],false,-1]){
    const ui=setup();const node=ui.api.graph._nodes.find(n=>n.properties.retry);
    node.properties.retry.max_attempts=value;ui.api.renderInspector(node);
    ui.elements.get('node-title').value='Reviewed';ui.elements.get('node-title').emit('input');
    assert.equal(ui.elements.get('status-pill').textContent,'Invalid input');
    assert.deepEqual(copy(node.properties.retry.max_attempts),value);
    assert.throws(()=>ui.api.workflowDslFromGraph(),/pending|invalid|Retry attempts/i);
    ui.elements.get('node-retry-max').value='2';ui.elements.get('node-retry-max').emit('input');
    assert.equal(ui.api.workflowDslFromGraph().nodes.find(n=>n.id===node.properties.workflow_node_id).retry.max_attempts,2);
  }
});

test('clearing a retry override while another inspector field is invalid stays pending until corrected',()=>{
  const workflow=draft('Atomic'), item=workflow.nodes.find(n=>n.type==='step');
  item.retry={max_attempts:1,backoff_ms:250};
  const ui=setup();ui.api.loadDocument(workflow,'Loaded');
  const node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id);
  ui.api.renderInspector(node);
  const count=ui.elements.get('node-retry-max'),delay=ui.elements.get('node-retry-backoff');
  delay.value='-';delay.emit('input');count.value='';count.emit('input');
  assert.deepEqual(copy(node.properties.retry),item.retry);
  ui.api.renderInspector(null);assert.throws(()=>ui.api.workflowDslFromGraph(),/pending|invalid/i);
  ui.api.renderInspector(node);assert.equal(count.value,'');assert.equal(delay.value,'-');
  delay.value='0';delay.emit('input');
  assert.deepEqual(copy(ui.api.workflowDslFromGraph()).nodes.find(n=>n.id===item.id).retry,{backoff_ms:0});
});

test('unselected graph retry and node timeout edits reject booleans, arrays and non-integral values',()=>{
  for(const field of ['max_attempts','backoff_ms','timeout_ms'])for(const value of [true,false,[],[1],1.5,'1.0000000000000001']){
    const workflow=draft('Existing');const item=workflow.nodes.find(n=>n.type==='step');
    item.retry={max_attempts:0};const ui=setup();ui.api.loadDocument(workflow,'Loaded');
    const props=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id).properties;
    (field==='timeout_ms'?props:props.retry)[field]=value;
    assert.throws(()=>ui.api.workflowDslFromGraph(),new RegExp(field));
    assert.equal(item.retry.max_attempts,0);
  }
});

test('resetting graph retry overrides to inherit does not introduce nulls into new DSL',()=>{
  const workflow=draft('Existing');const item=workflow.nodes.find(n=>n.type==='step');
  item.retry={max_attempts:0};const ui=setup();ui.api.loadDocument(workflow,'Loaded');
  const props=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id).properties;
  props.retry={max_attempts:null,backoff_ms:null};
  assert.deepEqual(copy(ui.api.workflowDslFromGraph()).nodes.find(n=>n.id===item.id).retry,{});
  assert.deepEqual(item.retry,{max_attempts:0});
});

test('editing another field does not reject an unchanged large retry or HTTP timeout',()=>{
  const workflow=draft('Existing');const item=workflow.nodes.find(n=>n.type==='step');
  item.type='tool_call';item.retry.max_attempts=9007199254740992;
  item.connector={id:'http',kind:'http',request:{url:'https://example.invalid',timeout_ms:9007199254740992}};
  const ui=setup();ui.api.loadDocument(workflow,'Loaded');const node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id);
  ui.api.renderInspector(node);ui.elements.get('node-title').value='Existing revised';ui.elements.get('node-title').emit('input');
  assert.equal(ui.elements.get('status-pill').textContent,'Valid');
  const exported=copy(ui.api.workflowDslFromGraph()).nodes.find(n=>n.id===item.id);
  assert.equal(exported.retry.max_attempts,9007199254740992);
  assert.equal(exported.connector.request.timeout_ms,9007199254740992);
  assert.equal(exported.title,'Existing revised');
});

test('invalid inspector edits survive node selection and block export until corrected',()=>{
  const workflow=draft('Pending');const item=workflow.nodes.find(n=>n.type==='step');
  item.type='tool_call';item.connector={id:'http',kind:'http',request:{url:'https://example.invalid'}};
  const ui=setup();ui.api.loadDocument(workflow,'Loaded');
  const node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id);
  const before=copy(node.properties);ui.api.renderInspector(node);
  ui.elements.get('node-http-url').value='';ui.elements.get('node-http-url').emit('input');
  ui.elements.get('node-title').value='Pending title';ui.elements.get('node-title').emit('input');
  ui.api.renderInspector(null);
  assert.throws(()=>ui.api.workflowDslFromGraph(),/pending|invalid/i);
  assert.match(ui.elements.get('http-draft-notice').textContent,/needs.*URL/i);
  assert.deepEqual(copy(node.properties),before);
  ui.api.renderInspector(node);
  assert.equal(ui.elements.get('node-http-url').value,'');assert.equal(ui.elements.get('node-title').value,'Pending title');
  assert.match(ui.elements.get('validation-list').children.map(item=>item.textContent).join(' '),/Set an HTTP\(S\) URL/);
  ui.elements.get('node-http-url').value='https://example.invalid/new';ui.elements.get('node-http-url').emit('input');
  const result=copy(ui.api.workflowDslFromGraph()).nodes.find(n=>n.id===item.id);
  assert.equal(result.title,'Pending title');assert.equal(result.connector.request.url,'https://example.invalid/new');
});

test('removing a node or replacing the draft discards only its pending invalid input',()=>{
  for(const replacement of [false,true]){
    const ui=setup();const node=ui.api.graph._nodes.find(n=>n.properties.retry);ui.api.renderInspector(node);
    ui.elements.get('node-retry-backoff').value='-1';ui.elements.get('node-retry-backoff').emit('input');
    ui.api.renderInspector(null);assert.throws(()=>ui.api.workflowDslFromGraph(),/pending|invalid/i);
    if(replacement)ui.api.loadDocument(draft('Replacement'),'Loaded');else ui.api.graph.remove(node);
    if(replacement)assert.doesNotThrow(()=>ui.api.workflowDslFromGraph());
    else{
      assert.throws(()=>ui.api.workflowDslFromGraph(),/graph node set/i);
      assert.equal(ui.elements.get('status-pill').textContent,'Valid');
    }
  }
});

test('pending edits on different nodes remain independent until each is corrected',()=>{
  const ui=setup();const nodes=ui.api.graph._nodes.filter(n=>n.properties.node_type==='step').slice(0,2);
  assert.equal(nodes.length,2);for(const node of nodes)node.properties.retry={max_attempts:2,backoff_ms:10};
  for(const [index,node] of nodes.entries()){
    ui.api.renderInspector(node);ui.elements.get('node-retry-backoff').value=String(-1-index);
    ui.elements.get('node-retry-backoff').emit('input');
  }
  ui.api.renderInspector(nodes[0]);assert.equal(ui.elements.get('node-retry-backoff').value,'-1');
  ui.elements.get('node-retry-backoff').value='20';ui.elements.get('node-retry-backoff').emit('input');
  assert.throws(()=>ui.api.workflowDslFromGraph(),/pending|invalid/i);
  ui.api.renderInspector(nodes[1]);assert.equal(ui.elements.get('node-retry-backoff').value,'-2');
  ui.elements.get('node-retry-backoff').value='30';ui.elements.get('node-retry-backoff').emit('input');
  assert.doesNotThrow(()=>ui.api.workflowDslFromGraph());
});

test('reselecting an invalid JSON edit restores actionable feedback without exposing its content',()=>{
  const workflow=draft('Pending');const item=workflow.nodes.find(n=>n.type==='step');
  item.type='tool_call';item.connector={id:'http',kind:'http',request:{url:'https://example.invalid'}};
  const ui=setup();ui.api.loadDocument(workflow,'Loaded');
  const node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id);ui.api.renderInspector(node);
  ui.elements.get('node-http-body').value='{ private-canary';ui.elements.get('node-http-body').emit('input');
  ui.api.renderInspector(null);ui.api.renderInspector(node);
  const text=ui.elements.get('validation-list').children.map(item=>item.textContent).join(' ');
  assert.match(text,/Body JSON must be valid JSON/);assert.doesNotMatch(text,/private-canary/);
});

test('direct save failures never include raw HTTP JSON parser errors',async()=>{
  for(const action of ['graph','dsl'])for(const field of ['headers','body']){
    const workflow=draft('Private draft');const item=workflow.nodes.find(n=>n.type==='step');
    item.type='tool_call';item.connector={id:'http',kind:'http',request:{url:'https://example.invalid'}};
    let requests=0;const ui=setup(async()=>{requests++;return reply(validDslReport());});ui.api.loadDocument(workflow,'Loaded');
    const node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id);ui.api.renderInspector(node);
    const before=copy(node.properties);const input=ui.elements.get('node-http-'+field);
    input.value='private-value-canary';
    if(action==='graph')ui.api.saveGraph();else await ui.api.saveWorkflow();
    const text=ui.elements.get('validation-list').children.map(n=>n.textContent).join(' ');
    assert.match(text,new RegExp(field+' JSON must be valid JSON','i'),action+' '+field);
    assert.doesNotMatch(text,/private-value-canary|unexpected token/i,action+' '+field);
    assert.equal(input.value,'private-value-canary');assert.deepEqual(copy(node.properties),before);
    assert.equal(ui.downloads.length,0);assert.equal(requests,0);
    ui.api.renderInspector(null);ui.api.renderInspector(node);
    assert.equal(input.value,'private-value-canary',action+' '+field+' must survive selection');
    input.value=field==='headers'?'{}':'null';input.emit('input');
    if(action==='graph')ui.api.saveGraph();else await ui.api.saveWorkflow();
    assert.equal(ui.downloads.length,1,action+' '+field);
  }
});

test('direct save of a cleared URL preserves it and immediately refreshes HTTP guidance',async()=>{
  for(const action of ['graph','dsl']){
    const workflow=draft('Pending URL');const item=workflow.nodes.find(n=>n.type==='step');
    item.type='tool_call';item.connector={id:'http',kind:'http',request:{url:'https://example.invalid'}};
    const ui=setup();ui.api.loadDocument(workflow,'Loaded');const node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id);
    ui.api.renderInspector(node);ui.elements.get('node-http-url').value='';
    if(action==='graph')ui.api.saveGraph();else await ui.api.saveWorkflow();
    assert.equal(ui.downloads.length,0);assert.match(ui.elements.get('http-draft-notice').textContent,/needs.*URL/i,action);
    ui.api.renderInspector(null);ui.api.renderInspector(node);assert.equal(ui.elements.get('node-http-url').value,'');
    assert.equal(node.properties.connector.request.url,'https://example.invalid');
  }
});

test('save-detected pending edits invalidate older document loads and input review',async()=>{
  const workflow=draft('Keep');const item=workflow.nodes.find(n=>n.type==='step');
  item.type='tool_call';item.connector={id:'http',kind:'http',request:{url:'https://example.invalid'}};
  const ui=setup();ui.api.loadDocument(workflow,'Loaded');const node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id);
  ui.api.renderInspector(node);let invalidations=0;ui.api.inputReview={invalidate(){invalidations++;},reset(){}};
  const delayed=deferred();const loading=ui.json(delayed.promise);
  ui.elements.get('node-http-body').value='private-value-canary';ui.api.saveGraph();
  assert.ok(invalidations>0);assert.equal(ui.downloads.length,0);
  delayed.resolve(JSON.stringify(draft('Older replacement')));await loading;
  assert.equal(ui.api.source.workflow.name,'Keep');
  ui.api.renderInspector(null);ui.api.renderInspector(node);
  assert.equal(ui.elements.get('node-http-body').value,'private-value-canary');
});

test('invalid edits and their corrected valid changes remain protected until graph download',()=>{
  const ui=setup();const node=ui.api.graph._nodes.find(n=>n.properties.retry);ui.api.renderInspector(node);
  let prevented=false;const event={returnValue:undefined,preventDefault(){prevented=true;}};
  for(const listener of ui.windowListeners.beforeunload||[])listener(event);
  assert.equal(prevented,false);
  ui.elements.get('node-retry-backoff').value='-1';ui.elements.get('node-retry-backoff').emit('input');
  for(const listener of ui.windowListeners.beforeunload||[])listener(event);
  assert.equal(prevented,true);assert.equal(event.returnValue,'');
  ui.elements.get('node-retry-backoff').value='10';ui.elements.get('node-retry-backoff').emit('input');
  prevented=false;for(const listener of ui.windowListeners.beforeunload||[])listener(event);
  assert.equal(prevented,true);
  ui.api.saveGraph();prevented=false;for(const listener of ui.windowListeners.beforeunload||[])listener(event);
  assert.equal(prevented,false);
});

function leavingWouldWarn(ui){
  let prevented=false;const event={returnValue:undefined,preventDefault(){prevented=true;}};
  for(const listener of ui.windowListeners.beforeunload||[])listener(event);
  return prevented;
}

function openHttpInspector(ui) {
  const doc = draft('Keep my HTTP draft'), action = doc.nodes.find(n => n.type === 'step');
  action.type = 'tool_call'; action.connector = {id:'http',kind:'http',request:{url:'https://example.invalid/original'}};
  ui.api.loadDocument(doc, 'Loaded');
  const node = ui.api.graph._nodes.find(n => n.properties.workflow_node_id === action.id);
  ui.api.renderInspector(node);
  return {node, url:ui.elements.get('node-http-url'), body:ui.elements.get('node-http-body')};
}

test('all input checks use the visible repaired HTTP form on the first click, just like DSL export', async () => {
  for (const mode of ['basic','mapping','requests']) {
    const sent = [];
    const ui = setup(async (route, options) => {
      const {workflow,input,report_version:version} = JSON.parse(options.body);
      sent.push({route,workflow,input,version});
      const result = {schema_version:'skill2workflow-workflow-preflight-' + (version || '0.1.0'),
        ready:true, workflow:workflow.workflow, input:{status:'valid',error_code:null,error_path:null},
        summary:{node_count:workflow.nodes.length,connector_node_count:2,side_effecting_node_count:1,mapping_count:0,
          blocked_node_count:0,issue_count:0},nodes:workflow.nodes.map(n => ({id:n.id})),issues:[],
        safety:{side_effect_free:true,connector_calls:false,credentials_resolved:false,raw_values_included:false}};
      if (version === '0.3.0') result.http_requests = [{node_id:node.properties.workflow_node_id,status:'configured'}];
      return reply(result);
    });
    const {node,url,body} = openHttpInspector(ui);
    const {elements,review} = attachInputReview(ui);
    elements.httpChecks.checked = mode === 'mapping';
    elements.input.value = '{"id":"tab-only"}';
    body.value = '{'; body.emit('input');
    url.value = 'https://example.invalid/corrected'; url.emit('input');
    await review.check(mode);
    assert.equal(elements.status.dataset.state,'error'); assert.equal(sent.length,0);
    body.value = '{"checked":true}'; // Autofill changes the DOM before its input event.
    await review.check(mode);
    assert.equal(elements.status.dataset.state,'ready',mode);
    assert.equal(elements.check.disabled,false); assert.equal(elements.requests.disabled,false);
    assert.equal(sent.length,1); assert.equal(sent[0].route,'/api/v1/draft-input-preflights');
    assert.equal(sent[0].version,{basic:undefined,mapping:'0.2.0',requests:'0.3.0'}[mode]);
    assert.deepEqual(sent[0].input,{id:'tab-only'});
    assert.deepEqual(sent[0].workflow,copy(ui.api.workflowDslFromGraph()));
    assert.deepEqual(copy(node.properties.connector.request),{url:url.value,body:{checked:true}});
    assert.doesNotMatch(JSON.stringify(sent[0].workflow),/tab-only/);
  }
});

test('replacement asks about the visible HTTP form before reading, fetching or compiling', async () => {
  for (const kind of ['example','json','compile']) for (const invalid of [false,true]) {
    let requests = 0, reads = 0;
    const ui = setup(async () => { requests++; return reply(kind === 'compile' ? compiled('Other') : draft('Other')); });
    const {node,url,body} = openHttpInspector(ui);
    if (kind === 'compile') await ui.stage();
    url.value = 'https://example.invalid/form-only';
    if (invalid) body.value = '{private-text';
    const prompts = [];
    ui.context.window.confirm = msg => { prompts.push(msg); return false; };
    if (kind === 'example') await ui.api.loadSample();
    else if (kind === 'compile') await ui.api.compileStagedSkill();
    else await ui.api.loadSelectedFile({target:{files:[{name:'other.json',async arrayBuffer(){
      reads++; return new TextEncoder().encode(JSON.stringify(draft('Other'))).buffer;
    }}]}});
    assert.equal(prompts.length,1,kind);
    assert.match(prompts[0],invalid ? /unfinished invalid/ : /graph draft has changed/i);
    assert.doesNotMatch(prompts[0],/private-text|form-only/);
    assert.equal(requests,0); assert.equal(reads,0);
    assert.equal(ui.api.source.workflow.name,'Keep my HTTP draft');
    assert.equal(node.properties.connector.request.url, invalid ? 'https://example.invalid/original' : url.value);
    assert.equal(body.value, invalid ? '{private-text' : '');
  }
});

test('closing the page recognizes a late edit and its undo against the saved graph', () => {
  const ui = setup(), {url,body} = openHttpInspector(ui);
  assert.equal(leavingWouldWarn(ui),false);
  body.value = '{'; assert.equal(leavingWouldWarn(ui),true);
  body.value = ''; assert.equal(leavingWouldWarn(ui),false);
  url.value = 'https://example.invalid/kept'; assert.equal(leavingWouldWarn(ui),true);
  ui.api.saveGraph(); assert.equal(leavingWouldWarn(ui),false);
  assert.equal(ui.downloads.length,1);
});

test('a late HTTP edit after confirmation supersedes pending example, file and compile results', async () => {
  for (const kind of ['example','json','compile']) for (const failed of [false,true]) {
    const slow = deferred(), ui = setup(() => slow.promise);
    const {node,url,body} = openHttpInspector(ui);
    if (kind === 'compile') await ui.stage();
    body.value = '{first'; body.emit('input');
    let asked = 0; ui.context.window.confirm = () => { asked++; return true; };
    const pending = kind === 'example' ? ui.api.loadSample() : kind === 'compile' ? ui.api.compileStagedSkill() : ui.json(slow.promise);
    // A confirmation covered the old pending input, not this new edit.
    url.value = 'https://example.invalid/newer';
    body.value = failed ? '{newer' : '';
    if (failed) slow.reject(new Error('private-old-failure'));
    else slow.resolve(kind === 'json' ? JSON.stringify(draft('Stale')) : reply(kind === 'compile' ? compiled('Stale') : draft('Stale')));
    await pending;
    assert.equal(asked,1); assert.equal(ui.api.source.workflow.name,'Keep my HTTP draft',kind);
    assert.equal(node.properties.connector.request.url,failed ? 'https://example.invalid/original' : url.value);
    assert.equal(body.value,failed ? '{newer' : '');
    assert.doesNotMatch(ui.feedback(),/private-old-failure|could not|unavailable|compile failed/i);
    assert.equal(leavingWouldWarn(ui),true);
  }
});

test('staging a Skill after a form-only change does not discard the draft or cancel the new selection', async () => {
  const ui = setup(), {url,node} = openHttpInspector(ui);
  ui.context.window.confirm = () => { throw new Error('Staging does not replace the draft'); };
  url.value = 'https://example.invalid/before-staging'; await ui.stage();
  assert.equal(ui.elements.get('status-pill').textContent,'SKILL staged');
  assert.equal(ui.elements.get('compile-skill').disabled,false);
  assert.equal(node.properties.connector.request.url,url.value);
});

test('a late form change during DSL validation never downloads the previously checked destination', async () => {
  for (const response of ['valid','static','failed']) for (const invalid of [false,true]) {
    const slow = deferred();
    let calls = 0;
    const ui = setup(() => ++calls === 1 ? slow.promise : Promise.resolve(reply(validDslReport())));
    const {url,body,node} = openHttpInspector(ui);
    const saving = ui.api.saveWorkflow();
    url.value = 'https://example.invalid/corrected';
    if (invalid) body.value = '{unfinished';
    if (response === 'failed') slow.reject(new Error('obsolete failure'));
    else slow.resolve(response === 'static' ? {ok:false,status:404} : reply(validDslReport()));
    await saving;
    assert.equal(ui.downloads.length,0,response);
    assert.equal(node.properties.connector.request.url,invalid ? 'https://example.invalid/original' : url.value);
    assert.doesNotMatch(ui.feedback(),/obsolete failure/);
    if (invalid) body.value = '';
    await ui.api.saveWorkflow();
    assert.equal(ui.downloads.length,1);
    const saved = ui.downloads[0].document.nodes.find(n => n.id === node.properties.workflow_node_id);
    assert.deepEqual(saved.connector.request,{url:url.value});
  }
});

test('valid inspector and visual layout edits warn until a graph download is initiated',async()=>{
  const ui=setup(async()=>reply(validDslReport()));const node=ui.api.graph._nodes.find(n=>n.properties.node_type==='step');
  assert.equal(leavingWouldWarn(ui),false);
  ui.api.renderInspector(node);ui.elements.get('node-title').value='Edited title';ui.elements.get('node-title').emit('input');
  assert.equal(leavingWouldWarn(ui),true);
  await ui.api.saveWorkflow();assert.equal(ui.downloads.length,1);assert.equal(leavingWouldWarn(ui),true);
  ui.api.saveGraph();assert.equal(ui.downloads.length,2);assert.equal(leavingWouldWarn(ui),false);
  node.pos[0]+=30;assert.equal(leavingWouldWarn(ui),true);
  ui.api.saveGraph();assert.equal(leavingWouldWarn(ui),false);
});

test('replacing a changed valid graph requires confirmation without discarding it prematurely',async()=>{
  for(const kind of ['example','json','compile']){
    let requests=0,reads=0,questions=0;const ui=setup(async()=>{requests++;return reply(kind==='compile'?compiled('New'):draft('New'));});
    if(kind==='compile')await ui.stage();
    const node=ui.api.graph._nodes.find(n=>n.properties.node_type==='step');ui.api.renderInspector(node);
    ui.elements.get('node-title').value='Changed draft';ui.elements.get('node-title').emit('input');
    const before=ui.snapshot();ui.context.window.confirm=message=>{questions++;assert.match(message,/graph.*(changed|discard)|discard.*graph/i);return false;};
    if(kind==='example')await ui.api.loadSample();
    if(kind==='json')await ui.api.loadSelectedFile({target:{value:'new.json',files:[{name:'new.json',async arrayBuffer(){reads++;return new TextEncoder().encode(JSON.stringify(draft('New'))).buffer;}}]}});
    if(kind==='compile')await ui.api.compileStagedSkill();
    assert.equal(questions,1);assert.equal(requests,0);assert.equal(reads,0);assert.equal(ui.snapshot(),before);
    assert.equal(leavingWouldWarn(ui),true);
  }
});

test('unavailable or failed draft replacement confirmation keeps the current graph',async()=>{
  for(const failure of ['missing','throws']){
    const ui=setup();const node=ui.api.graph._nodes.find(n=>n.properties.node_type==='step');
    node.pos[0]+=15;const before=ui.snapshot();
    ui.context.window.confirm=failure==='missing'?undefined:()=>{throw new Error('private-confirm-error');};
    await ui.json(JSON.stringify(draft('New')));
    assert.equal(ui.snapshot(),before);assert.equal(leavingWouldWarn(ui),true);
    assert.match(ui.elements.get('status-pill').textContent,/confirmation unavailable.*draft kept/i);
    assert.match(ui.feedback(),/confirmation unavailable.*draft.*kept/i);
    assert.doesNotMatch(ui.elements.get('status-pill').textContent,/private-confirm-error/);
    assert.doesNotMatch(ui.feedback(),/private-confirm-error/);
    ui.context.window.confirm=()=>true;await ui.json(JSON.stringify(draft('Recovered')));
    assert.equal(ui.api.source.workflow.name,'Recovered');assert.equal(ui.feedback(),'');
  }
});

test('newly compiled skill drafts are protected before their first graph download',async()=>{
  const ui=setup(async()=>reply(compiled('Compiled')));await ui.stage();await ui.api.compileStagedSkill();
  assert.equal(ui.api.source.workflow.name,'Compiled');assert.equal(leavingWouldWarn(ui),true);
  ui.api.saveGraph();assert.equal(leavingWouldWarn(ui),false);
});

test('reverting a layout edit removes the warning, while failed replacement preserves it',async()=>{
  const ui=setup();const node=ui.api.graph._nodes.find(n=>n.properties.node_type==='step');const original=node.pos[0];
  node.pos[0]+=15;assert.equal(leavingWouldWarn(ui),true);
  node.pos[0]=original;assert.equal(leavingWouldWarn(ui),false);
  node.pos[0]+=15;const before=ui.snapshot();let questions=0;
  ui.context.window.confirm=()=>{questions++;return true;};await ui.json('{invalid JSON');
  assert.equal(questions,1);assert.equal(ui.snapshot(),before);assert.equal(leavingWouldWarn(ui),true);
});

test('a user-created graph is protected while the initial example is still loading',async()=>{
  assert.match(source,/graph\.start\(\);\s*markGraphDraftReference\(false\);\s*loadSample\(true\)/);
  const slow=deferred();const ui=setup(()=>slow.promise);ui.api.empty();ui.api.baseline();
  const pending=ui.api.loadSample(true);
  const node=ui.context.LiteGraph.createNode('skill2workflow/step');ui.api.graph.add(node);
  assert.equal(leavingWouldWarn(ui),true);
  slow.resolve(reply(draft('Example')));await pending;
  assert.equal(ui.api.graph._nodes.includes(node),true);assert.equal(leavingWouldWarn(ui),true);
});

test('a failed graph download does not clear the changed-draft warning',()=>{
  const ui=setup();const node=ui.api.graph._nodes.find(n=>n.properties.node_type==='step');node.pos[0]+=15;
  ui.context.URL.createObjectURL=()=>{throw new Error('synthetic download failure');};
  assert.throws(()=>ui.api.saveGraph(),/synthetic download failure/);
  assert.equal(leavingWouldWarn(ui),true);
});

test('prototype-bearing graph properties cannot inject an undeclared node timeout',async()=>{
  const exported=setup();exported.api.saveGraph();const graph=copy(exported.downloads[0].document);
  const target=graph.nodes.find(n=>n.properties.node_type==='step');
  Object.defineProperty(target.properties,'__proto__',{value:{timeout_ms:12345},enumerable:true});
  const ui=setup();const before=ui.snapshot();await ui.json(JSON.stringify(graph),'untrusted.json');
  assert.equal(ui.api.graph._nodes.find(n=>n.properties.node_type==='step').properties.timeout_ms,undefined);
  assert.equal(ui.elements.get('status-pill').textContent,'Load failed');assert.equal(ui.snapshot(),before);
  assert.match(ui.feedback(),/prototype or runtime override fields.*current draft was kept/i);
});

test('graph prototype keys are rejected before shared LiteGraph prototypes can be modified',()=>{
  for(const location of ['graph','node','properties','flags'])for(const key of ['__proto__','constructor','prototype']){
    const exported=setup();exported.api.saveGraph();const graph=copy(exported.downloads[0].document);
    const node=graph.nodes.find(n=>n.properties.node_type==='step');
    const object=location==='graph'?graph:location==='node'?node:node[location];
    Object.defineProperty(object,key,{value:{prototype_canary:'private-prototype-canary'},enumerable:true});
    const ui=setup();const originalNode=ui.api.graph._nodes.find(n=>n.properties.node_type==='step');const before=ui.snapshot();
    ui.api.loadDocument(graph,'Untrusted graph');
    assert.equal(ui.elements.get('status-pill').textContent,'Load failed',location+' '+key);
    assert.equal(originalNode.prototype_canary,undefined,location+' '+key);assert.equal(ui.snapshot(),before,location+' '+key);
    assert.doesNotMatch(ui.feedback(),/private-prototype-canary/);
  }
});

test('literal prototype-like keys in Workflow DSL HTTP data survive graph save and reload',()=>{
  const workflow=draft('Literal JSON data'),source=workflow.nodes.find(n=>n.type==='step');
  const data=JSON.parse('{"__proto__":{"value":"literal"},"constructor":"data","prototype":{"flag":true}}');
  source.type='tool_call';source.connector={id:'http',kind:'http',request:{url:'https://example.invalid',body:data}};
  source.metadata={...source.metadata,literal:data};
  const first=setup();first.api.loadDocument(workflow,'Loaded');first.api.saveGraph();
  const ui=setup();ui.api.loadDocument(first.downloads[0].document,'Reloaded graph');
  assert.notEqual(ui.elements.get('status-pill').textContent,'Load failed');
  const restored=copy(ui.api.workflowDslFromGraph());
  assert.deepEqual(restored,workflow);assert.deepEqual(restored.nodes.find(n=>n.id===source.id).connector.request.body,data);
});

test('runtime graph references and method collisions are rejected before configuration',()=>{
  for(const location of ['graph','node'])for(const key of location==='graph'?['serialize','configure','toString']:['graph','serialize','onDrawForeground','toString']){
    const exported=setup();exported.api.saveGraph();const graph=copy(exported.downloads[0].document);
    const target=location==='graph'?graph:graph.nodes.find(n=>n.properties.node_type==='step');target[key]={prototype_canary:'private-runtime-canary'};
    const ui=setup();const before=ui.snapshot();ui.api.loadDocument(graph,'Unsafe runtime fields');
    assert.equal(ui.elements.get('status-pill').textContent,'Load failed',location+' '+key);
    assert.equal(ui.snapshot(),before,location+' '+key);assert.doesNotMatch(ui.feedback(),/private-runtime-canary/);
  }
});

test('editing an HTTP title cannot turn a literal prototype field into an inherited request',()=>{
  const workflow=draft('Literal connector'),source=workflow.nodes.find(n=>n.type==='step');source.type='tool_call';
  source.connector=JSON.parse('{"id":"http","kind":"http","__proto__":{"request":{"url":"https://example.invalid/undeclared"}}}');
  const ui=setup();ui.api.loadDocument(workflow,'Loaded');const node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===source.id);
  ui.api.renderInspector(node);ui.elements.get('node-title').value='Edited title';ui.elements.get('node-title').emit('input');
  assert.equal(node.properties.connector.request,undefined);
  assert.match(ui.elements.get('http-draft-notice').textContent,/HTTP.*needs.*URL/i);
  const restored=copy(ui.api.workflowDslFromGraph()).nodes.find(n=>n.id===source.id);
  assert.deepEqual(restored.connector,source.connector);assert.equal(Object.hasOwn(restored.connector,'request'),false);
});

test('literal prototype fields in connector data and graph extra survive inspector staging and export',()=>{
  const workflow=draft('Literal fields'),source=workflow.nodes.find(n=>n.type==='step');source.type='tool_call';
  source.connector=JSON.parse('{"id":"http","kind":"http","request":{"url":"https://example.invalid"},"__proto__":{"tag":"literal"}}');
  const ui=setup();ui.api.loadDocument(workflow,'Loaded');const node=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===source.id);
  ui.api.renderInspector(node);ui.elements.get('node-title').value='Edited title';ui.elements.get('node-title').emit('input');ui.api.saveGraph();
  const exported=ui.downloads[0].document;assert.deepEqual(exported.nodes.find(n=>n.properties.workflow_node_id===source.id).properties.connector,source.connector);
  Object.defineProperty(exported.extra,'__proto__',{value:{tag:'literal graph metadata'},enumerable:true});
  const reloaded=setup();reloaded.api.loadDocument(exported,'Reloaded');reloaded.api.saveGraph();
  assert.deepEqual(reloaded.downloads[0].document.extra.__proto__,{tag:'literal graph metadata'});
});

test('cancelling replacement preserves pending input and avoids reading or compiling a new draft',async()=>{
  for(const kind of ['example','json','compile']){
    let requests=0,reads=0,questions=0;const ui=setup(async()=>{requests++;return reply(compiled('New'));});
    if(kind==='compile')await ui.stage();
    const node=ui.api.graph._nodes.find(n=>n.properties.retry);ui.api.renderInspector(node);
    ui.elements.get('node-retry-backoff').value='-1';ui.elements.get('node-retry-backoff').emit('input');
    ui.context.window.confirm=message=>{questions++;assert.match(message,/invalid.*discard|discard.*invalid/i);return false;};
    const before=ui.snapshot();
    if(kind==='example')await ui.api.loadSample();
    if(kind==='json')await ui.api.loadSelectedFile({target:{value:'new.json',files:[{name:'new.json',async arrayBuffer(){reads++;return new TextEncoder().encode(JSON.stringify(draft('New'))).buffer;}}]}});
    if(kind==='compile')await ui.api.compileStagedSkill();
    assert.equal(questions,1);assert.equal(requests,0);assert.equal(reads,0);assert.equal(ui.snapshot(),before);
    ui.api.renderInspector(null);ui.api.renderInspector(node);assert.equal(ui.elements.get('node-retry-backoff').value,'-1');
  }
});

test('confirmed replacement discards pending input only after a new document is accepted',async()=>{
  for(const kind of ['example','json','compile']){
    let questions=0;const ui=setup(async()=>reply(kind==='compile'?compiled('New'):draft('New')));
    if(kind==='compile')await ui.stage();
    const node=ui.api.graph._nodes.find(n=>n.properties.retry);ui.api.renderInspector(node);
    ui.elements.get('node-retry-backoff').value='-1';ui.elements.get('node-retry-backoff').emit('input');
    ui.context.window.confirm=()=>{questions++;return true;};
    if(kind==='example')await ui.api.loadSample();
    if(kind==='json')await ui.json(JSON.stringify(draft('New')));
    if(kind==='compile')await ui.api.compileStagedSkill();
    assert.equal(questions,1);assert.equal(ui.api.source.workflow.name,'New');
    let prevented=false;for(const listener of ui.windowListeners.beforeunload||[])listener({preventDefault(){prevented=true;}});
    assert.equal(prevented,kind==='compile');
  }
  const ui=setup();const node=ui.api.graph._nodes.find(n=>n.properties.retry);ui.api.renderInspector(node);
  ui.elements.get('node-retry-backoff').value='-1';ui.elements.get('node-retry-backoff').emit('input');
  await ui.json('{ invalid JSON');ui.api.renderInspector(null);ui.api.renderInspector(node);
  assert.equal(ui.elements.get('node-retry-backoff').value,'-1');
});

test('the most recent JSON selection owns the draft even when an older read finishes last',async()=>{
  const ui=setup(),old=deferred();const first=ui.json(old.promise,'older.json');
  await ui.json(JSON.stringify(draft('Newest')),'newest.json');const after=ui.snapshot();
  old.resolve(JSON.stringify(draft('Older')));await first;assert.equal(ui.snapshot(),after);assert.equal(ui.api.source.workflow.name,'Newest');
});

test('an obsolete JSON read failure cannot repaint the current draft or expose its parser message',async()=>{
  const ui=setup(),old=deferred();const first=ui.json(old.promise);await ui.json(JSON.stringify(draft('Current')));
  const after=ui.snapshot();old.reject(new Error('private-read-canary'));await first;
  assert.equal(ui.snapshot(),after);assert.equal(ui.feedback(),'');assert.equal(ui.elements.get('validation-list').children[0].textContent,'Graph structure is valid.');
});

test('a late example success cannot replace a subsequently loaded JSON draft',async()=>{
  const slow=deferred();let signal;let parsed=false;
  const ui=setup(async(_url,options)=>{signal=options.signal;return slow.promise;});const pending=ui.api.loadSample();
  await ui.json(JSON.stringify(draft('Current JSON')));const after=ui.snapshot();
  slow.resolve({ok:true,json:async()=>{parsed=true;return draft('Old example');}});await pending;
  assert.equal(ui.snapshot(),after);assert.equal(signal.aborted,true);assert.equal(parsed,false);
});

test('an obsolete example failure cannot inject the embedded fallback into a newer draft',async()=>{
  const slow=deferred(),ui=setup(async()=>slow.promise);const pending=ui.api.loadSample();
  await ui.json(JSON.stringify(draft('Current JSON')));const after=ui.snapshot();slow.reject(new Error('private-network-canary'));await pending;
  assert.equal(ui.snapshot(),after);assert.equal(ui.feedback(),'');
});

test('example body parsing is also fenced after a newer example request',async()=>{
  const body=deferred();let calls=0,done=false;const ui=setup(async()=>++calls===1?{ok:true,headers:{get:()=>null},body:{getReader(){return {
    read(){if(done)return Promise.resolve({done:true});done=true;return body.promise;},releaseLock(){},cancel(){return Promise.resolve();}
  };}}}:reply(draft('New example')));
  const pending=ui.api.loadSample();await Promise.resolve();await ui.api.loadSample();const after=ui.snapshot();
  body.resolve({done:false,value:new TextEncoder().encode(JSON.stringify(draft('Old body')))});await pending;assert.equal(ui.snapshot(),after);assert.equal(ui.api.source.workflow.name,'New example');
});

test('staging a Skill abandons pending JSON and example loads without needing to compile it',async()=>{
  for(const kind of ['json','example']){
    const old=deferred(),ui=setup(async()=>old.promise);const pending=kind==='json'?ui.json(old.promise):ui.api.loadSample();
    await ui.stage();const after=ui.snapshot();old.resolve(kind==='json'?JSON.stringify(draft('Old JSON')):reply(draft('Old example')));await pending;
    assert.equal(ui.snapshot(),after);assert.equal(ui.elements.get('compile-skill').disabled,false);assert.equal(ui.elements.get('status-pill').textContent,'SKILL staged');
  }
});

test('choosing JSON immediately aborts an older Skill compile before the new file read completes',async()=>{
  const response=deferred(),file=deferred();let signal;const ui=setup(async(_url,options)=>{signal=options.signal;return response.promise;});
  await ui.stage();const compile=ui.api.compileStagedSkill();await new Promise(setImmediate);const before=ui.snapshot();const selected=ui.json(file.promise);
  response.resolve(reply(compiled('Obsolete compiled Skill')));await compile;assert.equal(signal.aborted,true);assert.equal(ui.snapshot(),before);
  file.resolve(JSON.stringify(draft('New JSON')));await selected;assert.equal(ui.api.source.workflow.name,'New JSON');assert.equal(ui.elements.get('compile-skill').disabled,true);
});

test('failed example or JSON imports retain the staged Skill for retry',async()=>{
  const skill='---\nname: preserved\n---\n## Steps\n1. Review private-skill-canary\n';
  for(const kind of ['example','read','syntax','structure','precision']){
    let posted;const ui=setup(async(_url,options)=>{
      if(options.method==='POST'){posted=JSON.parse(options.body).skill_markdown;return reply(compiled('Recovered Skill'));}
      throw new Error('private-network-canary');
    });
    await ui.stage(skill);const before=ui.snapshot();
    if(kind==='example')await ui.api.loadSample();
    if(kind==='read')await ui.json(Promise.reject(new Error('private-read-canary')));
    if(kind==='syntax')await ui.json('{private-canary');
    if(kind==='structure')await ui.json(JSON.stringify({version:'skill2workflow-litegraph-0.1.0',nodes:[null],links:[]}));
    if(kind==='precision')await ui.json('{"counter":9007199254740993}');
    assert.equal(ui.snapshot(),before,kind);assert.equal(ui.elements.get('compile-skill').disabled,false,kind);
    assert.doesNotMatch(ui.feedback(),/private-(skill|network|read)-canary/);
    await ui.api.compileStagedSkill();assert.equal(posted,skill,kind);
    assert.equal(ui.api.source.workflow.name,'Recovered Skill');
  }
});

test('a failed newer import cancels an in-flight compile but keeps the Skill retryable',async()=>{
  const old=deferred();let signal,calls=0;const ui=setup(async(_url,options)=>{
    if(++calls===1){signal=options.signal;return old.promise;}return reply(compiled('Retry'));
  });
  await ui.stage();const compiling=ui.api.compileStagedSkill();await new Promise(resolve=>setImmediate(resolve));await ui.json('{bad');
  assert.equal(signal.aborted,true);assert.equal(ui.elements.get('compile-skill').disabled,false);
  const before=ui.snapshot();old.resolve(reply(compiled('Obsolete')));await compiling;assert.equal(ui.snapshot(),before);
  await ui.api.compileStagedSkill();assert.equal(ui.api.source.workflow.name,'Retry');
});

test('successful example and JSON replacements clear the staged Skill',async()=>{
  for(const kind of ['example','json']){
    const ui=setup(async()=>reply(draft('Replacement')));await ui.stage();
    if(kind==='example')await ui.api.loadSample();else await ui.json(JSON.stringify(draft('Replacement')));
    assert.equal(ui.api.source.workflow.name,'Replacement');assert.equal(ui.elements.get('compile-skill').disabled,true);
  }
});

test('compiling a staged Skill supersedes a pending JSON import',async()=>{
  const file=deferred();const ui=setup(async()=>reply(compiled('Compiled while waiting')));await ui.stage();
  const pending=ui.json(file.promise);assert.equal(ui.elements.get('compile-skill').disabled,false);
  await ui.api.compileStagedSkill();const after=ui.snapshot();file.resolve(JSON.stringify(draft('Obsolete JSON')));await pending;
  assert.equal(ui.snapshot(),after);assert.equal(ui.api.source.workflow.name,'Compiled while waiting');
});

test('a rejected Skill selection keeps the previous Skill and identifies it as the next compile input',async()=>{
  const previous='---\nname: previous\n---\n## Steps\n1. Review private-source-canary\n';
  for(const failure of ['empty','utf8','read','decoder']){
    let sent;const ui=setup(async(_url,options)=>{sent=JSON.parse(options.body).skill_markdown;return reply(compiled('Previous'));});
    await ui.stage(previous);const before=ui.snapshot();
    if(failure==='decoder')ui.context.TextDecoder=undefined;
    const file=failure==='empty'?{size:0}:failure==='utf8'?{size:1,arrayBuffer:async()=>new Uint8Array([255]).buffer}:
      {size:1,arrayBuffer:async()=>{throw new Error('private-read-canary');}};
    await ui.api.stageSelectedSkill({target:{value:'private-filename',files:[file]}});
    assert.equal(ui.snapshot(),before);assert.equal(ui.elements.get('compile-skill').disabled,false,failure);
    assert.match(ui.feedback(),/previous.*skill.*staged.*compile/i);assert.doesNotMatch(ui.feedback(),/private-/);
    await ui.api.compileStagedSkill();assert.equal(sent,previous,failure);
  }
});

test('one UTF-8 signature is transport metadata; a second cannot replace a staged Skill',async()=>{
  let sent;const ui=setup(async(_url,options)=>{sent=JSON.parse(options.body).skill_markdown;return reply(compiled('Reviewed'));});
  const skill='---\r\nname: reviewed\r\n---\r\n## Steps\r\n1. Record\uFEFF result\r\n';
  await ui.stage('\uFEFF'+skill);
  const before=ui.snapshot();
  await ui.stage('\uFEFF\uFEFF---\nname: private-canary\n---\n');
  assert.match(ui.feedback(),/multiple leading UTF-8 byte order marks/i);
  assert.match(ui.feedback(),/previous Skill is still staged/i);
  assert.doesNotMatch(ui.feedback(),/private-canary/);
  assert.equal(ui.snapshot(),before);
  await ui.api.compileStagedSkill();assert.equal(sent,skill);
});

test('a first rejected Skill selection does not imply a previous Skill exists',async()=>{
  const ui=setup();await ui.api.stageSelectedSkill({target:{value:'',files:[{size:0}]}});
  assert.equal(ui.elements.get('compile-skill').disabled,true);
  assert.doesNotMatch(ui.feedback(),/previous.*skill.*staged/i);assert.match(ui.feedback(),/UTF-8/);
});

test('reading a new Skill disables compilation until that specific selection settles',async()=>{
  const input=deferred();let calls=0,sent;const ui=setup(async(_url,options)=>{calls++;sent=JSON.parse(options.body).skill_markdown;return reply(compiled('New'));});
  await ui.stage('## Steps\n1. Previous\n');
  const pending=ui.api.stageSelectedSkill({target:{value:'',files:[{size:20,arrayBuffer:()=>input.promise}]}});
  assert.equal(ui.elements.get('compile-skill').disabled,true);await ui.api.compileStagedSkill();assert.equal(calls,0);
  const next='## Steps\n1. New selection\n';input.resolve(new TextEncoder().encode(next).buffer);await pending;
  assert.equal(ui.elements.get('compile-skill').disabled,false);await ui.api.compileStagedSkill();assert.equal(sent,next);
});

test('a superseding JSON import cancels an unfinished Skill read without losing the previous staging',async()=>{
  const input=deferred();let sent;const ui=setup(async(_url,options)=>{sent=JSON.parse(options.body).skill_markdown;return reply(compiled('Previous'));});
  const previous='## Steps\n1. Previous\n';await ui.stage(previous);
  const pending=ui.api.stageSelectedSkill({target:{value:'',files:[{size:20,arrayBuffer:()=>input.promise}]}});
  await ui.json('{bad');assert.equal(ui.elements.get('compile-skill').disabled,false);
  input.resolve(new TextEncoder().encode('## Steps\n1. Obsolete\n').buffer);await pending;
  await ui.api.compileStagedSkill();assert.equal(sent,previous);
});

test('a rejected new Skill cancels the prior compile while leaving that Skill retryable',async()=>{
  const old=deferred();let calls=0,signal,sent;const ui=setup(async(_url,options)=>{
    if(++calls===1){signal=options.signal;return old.promise;}
    sent=JSON.parse(options.body).skill_markdown;return reply(compiled('Retried'));
  });
  const previous='## Steps\n1. Previous\n';await ui.stage(previous);const compiling=ui.api.compileStagedSkill();await new Promise(resolve=>setImmediate(resolve));
  await ui.api.stageSelectedSkill({target:{value:'',files:[{size:0}]}});
  assert.equal(signal.aborted,true);assert.equal(ui.elements.get('compile-skill').disabled,false);
  const before=ui.snapshot();old.resolve(reply(compiled('Obsolete')));await compiling;assert.equal(ui.snapshot(),before);
  await ui.api.compileStagedSkill();assert.equal(sent,previous);assert.equal(ui.api.source.workflow.name,'Retried');
});

test('a pending Skill byte read cannot repaint after a newer JSON selection starts',async()=>{
  const bytes=deferred(),file=deferred(),ui=setup();const staged=ui.api.stageSelectedSkill({target:{value:'',files:[{size:5,arrayBuffer:()=>bytes.promise}]}});
  const selected=ui.json(file.promise);bytes.resolve(new Uint8Array([255]).buffer);await staged;assert.equal(ui.feedback(),'');
  file.resolve(JSON.stringify(draft('New JSON')));await selected;assert.equal(ui.api.source.workflow.name,'New JSON');
});

test('local file reads time out without replacing the draft or losing a staged Skill',async()=>{
  for(const kind of ['json','skill'])for(const previous of [false,true]){
    let fire,clears=0,sent;const clock={setTimeout(fn,ms){assert.equal(ms,60000);fire=fn;return 1;},clearTimeout(){clears++;}};
    const ui=setup(async(_url,options)=>{sent=JSON.parse(options.body).skill_markdown;return reply(compiled('Retried'));},clock);
    const old='## Steps\n1. Previous\n';if(previous)await ui.stage(old);const before=ui.snapshot();const slow=deferred();
    const pending=kind==='json'?ui.json(slow.promise):ui.api.stageSelectedSkill({target:{value:'private-name',files:[{size:20,arrayBuffer:()=>slow.promise}]}});
    assert.ok(fire);fire();await pending;assert.equal(ui.snapshot(),before);assert.match(ui.feedback(),/timed out/i);
    assert.doesNotMatch(ui.feedback(),/private-name/i);assert.equal(ui.elements.get('compile-skill').disabled,!previous);
    if(previous)assert.match(ui.feedback(),/previous.*skill.*staged.*compile/i);
    else assert.doesNotMatch(ui.feedback(),/previous.*skill.*staged/i);
    const after=ui.snapshot();slow.resolve(kind==='json'?JSON.stringify(draft('Late')):new TextEncoder().encode('## Steps\n1. Late\n').buffer);
    await new Promise(done=>setTimeout(done,0));assert.equal(ui.snapshot(),after);
    if(previous){await ui.api.compileStagedSkill();assert.equal(sent,old);}
    else if(kind==='json'){await ui.json(JSON.stringify(draft('Retry')));assert.equal(ui.api.source.workflow.name,'Retry');}
    else{await ui.stage('## Steps\n1. Retry\n');assert.equal(ui.elements.get('compile-skill').disabled,false);}
    assert.ok(clears>=1);
  }
});

test('superseded local file reads settle without waiting for the deadline',async()=>{
  for(const kind of ['json','skill'])for(const native of [true,false]){
    let clears=0;const clock={setTimeout(){return 1;},clearTimeout(){clears++;}};
    const ui=setup(undefined,clock);if(!native)ui.context.AbortController=undefined;const slow=deferred();
    const pending=kind==='json'?ui.json(slow.promise):ui.api.stageSelectedSkill({target:{value:'',files:[{size:5,arrayBuffer:()=>slow.promise}]}});
    ui.api.loadDocument(draft('Newer'),'Newer');await pending;assert.equal(ui.api.source.workflow.name,'Newer');assert.ok(clears>=1);
    slow.reject(new Error('private-read-canary'));await new Promise(done=>setTimeout(done,0));
    assert.equal(ui.api.source.workflow.name,'Newer');assert.doesNotMatch(ui.feedback(),/private-read-canary/);
  }
});

test('draft edits explain a cancelled Skill read and identify any previous staged Skill',async()=>{
  for(const previous of [false,true])for(const edit of ['form','node','layout']){
    const input=deferred();let sent;const ui=setup(async(_url,options)=>{
      sent=JSON.parse(options.body).skill_markdown;return reply(compiled('Retried'));
    });
    const old='## Steps\n1. Previous\n';if(previous)await ui.stage(old);
    const pending=ui.api.stageSelectedSkill({target:{value:'private-name',files:[{size:20,arrayBuffer:()=>input.promise}]}});
    if(edit==='form')ui.elements.get('node-form').emit('input');
    else if(edit==='node')ui.api.graph.add(ui.context.LiteGraph.createNode('skill2workflow/step'));
    else ui.api.graph._nodes[0].pos[0]+=10;
    input.resolve(new TextEncoder().encode('## Steps\n1. New private-canary\n').buffer);await pending;
    assert.match(ui.feedback(),/skill.*(cancel|changed)|(?:cancel|changed).*skill/i,edit);
    assert.doesNotMatch(ui.feedback(),/private-/);
    const warning=ui.feedback();ui.elements.get('node-form').emit('input');assert.equal(ui.feedback(),warning,edit);
    assert.equal(ui.elements.get('compile-skill').disabled,!previous,edit);
    if(previous){
      assert.match(ui.feedback(),/previous.*skill.*staged.*compile/i,edit);
      await ui.api.compileStagedSkill();assert.equal(sent,old,edit);
    }else{
      assert.doesNotMatch(ui.feedback(),/previous.*skill.*staged/i);
      const replacement='## Steps\n1. Replacement\n';await ui.stage(replacement);
      assert.equal(ui.feedback(),'');await ui.api.compileStagedSkill();assert.equal(sent,replacement,edit);
    }
  }
});

test('even an uncommitted form edit invalidates pending reads and example responses',async()=>{
  for(const kind of ['json','example'])for(const failure of [false,true]){
    const slow=deferred(),ui=setup(async()=>slow.promise);const pending=kind==='json'?ui.json(slow.promise):ui.api.loadSample();
    ui.elements.get('node-form').emit('input');const after=ui.snapshot();
    if(failure)slow.reject(new Error('private-pending-canary'));else slow.resolve(kind==='json'?JSON.stringify(draft('Old JSON')):reply(draft('Old example')));
    await pending;assert.equal(ui.snapshot(),after);assert.equal(ui.feedback(),'');assert.equal(ui.elements.get('status-pill').textContent,'Draft changed');
  }
});

test('layout changes during a pending import preserve the current graph snapshot',async()=>{
  for(const kind of ['json','example']){
    const slow=deferred(),ui=setup(async()=>slow.promise);const pending=kind==='json'?ui.json(slow.promise):ui.api.loadSample();
    ui.api.graph._nodes[0].pos[0]+=40;const after=ui.snapshot();slow.resolve(kind==='json'?JSON.stringify(draft('Old JSON')):reply(draft('Old example')));
    await pending;assert.equal(ui.snapshot(),after);assert.equal(ui.elements.get('status-pill').textContent,'Draft changed');
  }
});

test('an earlier JSON read cannot overwrite a subsequently compiled Skill',async()=>{
  const old=deferred(),ui=setup(async()=>reply(compiled('Current compiled Skill')));const pending=ui.json(old.promise);
  await ui.stage();await ui.api.compileStagedSkill();const after=ui.snapshot();old.resolve(JSON.stringify(draft('Old JSON')));await pending;
  assert.equal(ui.snapshot(),after);assert.equal(ui.api.source.workflow.name,'Current compiled Skill');
});

test('direct document replacement invalidates pending JSON and example work',async()=>{
  for(const kind of ['json','example']){
    const old=deferred(),ui=setup(async()=>old.promise);const pending=kind==='json'?ui.json(old.promise):ui.api.loadSample();
    ui.api.loadDocument(draft('Direct replacement'),'New document');const after=ui.snapshot();
    old.resolve(kind==='json'?JSON.stringify(draft('Old JSON')):reply(draft('Old example')));await pending;assert.equal(ui.snapshot(),after);
  }
});

test('local DSL and LiteGraph imports refuse malformed UTF-8 inside an otherwise valid HTTP request',async()=>{
  for(const kind of ['workflow','litegraph']){
    const document=JSON.parse(fs.readFileSync(path.join(root,'examples/workflows/http-connector.'+kind+'.json'),'utf8'));
    const dsl=kind==='workflow'?document:document.extra.source_workflow;
    dsl.nodes.find(n=>n.connector?.id==='http').connector.request.body={note:'private-body-MARK'};
    const [before,after]=JSON.stringify(document).split('MARK');
    const file=Object.assign(new Blob([before,Uint8Array.of(0xff),after]),{name:'private-filename.json'});
    assert.ok((await file.text()).includes('private-body-�')); // A lossy read is still parseable JSON.
    let sent;const ui=setup(async(_url,opt)=>{sent=JSON.parse(opt.body).skill_markdown;return reply(compiled('Retried'));});
    const skill='## Steps\n1. A staged Skill\n';await ui.stage(skill);const original=ui.snapshot();
    await ui.api.loadSelectedFile({target:{files:[file],value:'selected'}});
    assert.equal(ui.snapshot()===original,true,kind);assert.match(ui.feedback(),/not valid UTF-8/i);
    assert.match(ui.feedback(),/save.*UTF-8.*choose/i);assert.doesNotMatch(ui.feedback(),/private-/);
    await ui.api.compileStagedSkill();assert.equal(sent,skill);
  }
});

test('local JSON streams preserve split Unicode, a real replacement character, and the manual size contract',async()=>{
  const ui=setup();const name='人工审批 �';const json=JSON.stringify(draft(name));
  const split=json.indexOf(name);const bytes=new TextEncoder().encode(name);
  const stream=new ReadableStream({start(c){
    c.enqueue(Uint8Array.of(0xef));c.enqueue(Uint8Array.of(0xbb,0xbf)); // one split UTF-8 BOM
    c.enqueue(new Uint8Array(8*1024*1024).fill(32)); // the gallery response cap does not apply here
    c.enqueue(new TextEncoder().encode(json.slice(0,split)));
    c.enqueue(bytes.subarray(0,1));c.enqueue(bytes.subarray(1));
    c.enqueue(new TextEncoder().encode(json.slice(split+name.length)));c.close();
  }});
  const file={name:'review.json',stream:()=>stream,arrayBuffer(){throw new Error('do not reread');}};
  await ui.api.loadSelectedFile({target:{files:[file]}});
  assert.equal(ui.api.source.workflow.name,name);assert.equal(ui.feedback(),'');
});

test('local JSON refuses incomplete byte sequences at EOF on both byte readers',async()=>{
  for(const kind of ['stream','buffer']){
    const ui=setup(),before=ui.snapshot(),bytes=new Uint8Array([0x7b,0xe4,0xb8]);
    const file={name:'truncated.json',text(){throw new Error('never use lossy text');},
      ...(kind==='stream'?{stream:()=>new Blob([bytes]).stream()}:{arrayBuffer:async()=>bytes.buffer})};
    await ui.api.loadSelectedFile({target:{files:[file]}});
    assert.equal(ui.snapshot(),before);assert.match(ui.feedback(),/not valid UTF-8/);
  }
});

test('a browser without a strict local JSON byte path never falls back to file.text()',async()=>{
  for(const missing of ['decoder','bytes']){
    const ui=setup(),before=ui.snapshot();let calls=0;
    const file={name:'draft.json',text(){calls++;return JSON.stringify(draft('Unexpected'));}};
    if(missing==='decoder'){ui.context.TextDecoder=undefined;file.stream=()=>{calls++;return new Blob([]).stream();};}
    await ui.api.loadSelectedFile({target:{files:[file]}});
    assert.equal(calls,0);assert.equal(ui.snapshot(),before);assert.match(ui.feedback(),/browser cannot verify UTF-8/);
  }
});

test('replacing a local streamed JSON import cancels its reader without waiting for cancellation',async()=>{
  let cancelled=false;const ui=setup();
  const slow=new ReadableStream({start(c){c.enqueue(new Uint8Array([0xe4]));},
    cancel(){cancelled=true;return new Promise(()=>{});}});
  const pending=ui.api.loadSelectedFile({target:{files:[{name:'late.json',stream:()=>slow}]}});
  await ui.json(JSON.stringify(draft('New choice')));await pending;
  assert.equal(cancelled,true);assert.equal(ui.api.source.workflow.name,'New choice');assert.equal(ui.feedback(),'');
});

test('current JSON read errors offer fixed recovery while keeping the active graph valid',async()=>{
  const ui=setup();const before=ui.snapshot();await ui.json(Promise.reject(new Error('private-read-canary')));
  assert.equal(ui.snapshot(),before);assert.match(ui.feedback(),/Could not load JSON.*Choose.*JSON/i);assert.doesNotMatch(ui.feedback(),/private-read-canary/);
  assert.equal(ui.elements.get('validation-list').children[0].textContent,'Graph structure is valid.');
  await ui.json(JSON.stringify(draft('Corrected')));assert.equal(ui.feedback(),'');assert.equal(ui.api.source.workflow.name,'Corrected');
});

test('structurally malformed JSON preserves the draft and unfinished edits without exposing input',async()=>{
  const malformed=[null,{workflow:{name:'private-canary'},nodes:[null],edges:[]},
    {version:'skill2workflow-litegraph-0.1.0',nodes:[null],links:[],private:'private-canary'}];
  for(const value of malformed){
    const ui=setup();const node=ui.api.graph._nodes.find(n=>n.properties.retry);ui.api.renderInspector(node);
    ui.elements.get('node-retry-backoff').value='-1';ui.elements.get('node-retry-backoff').emit('input');
    const before=ui.snapshot();await ui.json(JSON.stringify(value));
    assert.equal(ui.snapshot(),before);assert.equal(ui.elements.get('status-pill').textContent,'Load failed');
    assert.match(ui.feedback(),/could not load.*(workflow|graph)/i);assert.doesNotMatch(ui.feedback(),/private-canary/);
    ui.api.renderInspector(null);ui.api.renderInspector(node);
    assert.equal(ui.elements.get('node-retry-backoff').value,'-1');assert.throws(()=>ui.api.workflowDslFromGraph(),/pending|invalid/i);
  }
});

test('malformed example and compile workflows leave the current draft intact',async()=>{
  for(const kind of ['example','compile']){
    const value=kind==='example'?{version:'skill2workflow-litegraph-0.1.0',nodes:[null],links:[]}:
      {...compiled('Malformed'),workflow:{workflow:{},nodes:[null],edges:[]}};
    const ui=setup(async()=>reply(value));if(kind==='compile')await ui.stage();
    const before=ui.snapshot();if(kind==='example')await ui.api.loadSample();else await ui.api.compileStagedSkill();
    assert.equal(ui.snapshot(),before);assert.equal(ui.elements.get('status-pill').textContent,'Load failed');
    assert.match(ui.feedback(),/could not load.*(workflow|graph)/i);
  }
});

test('graph imports refuse nodes and links that LiteGraph would silently drop or renumber',async()=>{
  const original=JSON.parse(fs.readFileSync(path.join(root,'examples/workflows/http-connector.litegraph.json'),'utf8'));
  const damage=[g=>g.links.push(null),g=>g.links.push(copy(g.links[0])),g=>{g.links[0]=[null,1,0,2,0,'flow'];},
    g=>{g.links[0]={id:1,origin_id:1,origin_slot:0,target_id:2};},
    g=>{g.links[0][0]='__proto__';},g=>g.nodes.push(copy(g.nodes[0])),g=>{delete g.nodes[0].id;},
    g=>{g.nodes[0].id='__proto__';},g=>{g.nodes[1].id=String(g.nodes[0].id);}];
  for(const corrupt of damage){
    const value=copy(original);corrupt(value);const ui=setup();const before=ui.snapshot();
    await ui.json(JSON.stringify(value));
    assert.equal(ui.snapshot(),before);assert.equal(ui.elements.get('status-pill').textContent,'Load failed');
    assert.match(ui.feedback(),/could not load.*draft.*kept/i);
  }
});

test('graph imports retain supported object-form links',async()=>{
  const input=JSON.parse(fs.readFileSync(path.join(root,'examples/workflows/http-connector.litegraph.json'),'utf8'));
  input.links=input.links.map(([id,origin_id,origin_slot,target_id,target_slot,type])=>
    ({id,origin_id,origin_slot,target_id,target_slot,type}));
  const ui=setup();await ui.json(JSON.stringify(input));const output=copy(ui.api.graph.serialize());
  assert.equal(output.nodes.length,input.nodes.length);assert.deepEqual(output.links.map(link=>link.slice(0,5)),
    input.links.map(link=>[link.id,link.origin_id,link.origin_slot,link.target_id,link.target_slot]));
});

test('shipped LiteGraph fixtures preserve node and link identity when loaded',async()=>{
  const directory=path.join(root,'examples/workflows');
  const names=fs.readdirSync(directory).filter(name=>name.endsWith('.litegraph.json')).sort();assert.ok(names.length>=7);
  for(const name of names){
    const input=JSON.parse(fs.readFileSync(path.join(directory,name),'utf8'));const ui=setup();await ui.json(JSON.stringify(input));
    const result=copy(ui.api.graph.serialize());
    assert.deepEqual(result.nodes.map(node=>node.id),input.nodes.map(node=>node.id),name);
    assert.deepEqual(result.links.map(link=>link.slice(0,5)),input.links.map(link=>link.slice(0,5)),name);
  }
});

test('JSON imports refuse precision-losing numbers without replacing or exposing the current draft',async()=>{
  for(const number of ['9007199254740993','1e1000','1e-1000','9007199254740991.1']){
    const value=draft('Unsafe');value.nodes[0].metadata={counter:'NUMBER_CANARY',description:'private-canary'};
    const raw=JSON.stringify(value).replace('"NUMBER_CANARY"',number);
    const ui=setup();const before=ui.snapshot();await ui.json(raw);
    assert.equal(ui.snapshot(),before);assert.match(ui.feedback(),/precision.*CLI/i);
    assert.doesNotMatch(ui.feedback(),/900719|private-canary|NUMBER_CANARY/);
  }
});

test('JSON imports refuse root, nested, equal and escaped duplicate fields without replacing the draft',async()=>{
  const original=draft('Ambiguous');
  const graph=JSON.parse(fs.readFileSync(path.join(root,'examples/workflows/http-connector.litegraph.json'),'utf8'));
  const cases=[
    '{"workflow":{"private-key-canary":1},'+JSON.stringify(original).slice(1),
    JSON.stringify({...original,extra:'DUPLICATE_CANARY'}).replace('"DUPLICATE_CANARY"','{"private-key-canary":1,"private-key-canary":1}'),
    JSON.stringify({...original,extra:'DUPLICATE_CANARY'}).replace('"DUPLICATE_CANARY"','{"name":1,"\\u006eame":2}'),
    JSON.stringify({...original,extra:'DUPLICATE_CANARY'}).replace('"DUPLICATE_CANARY"','{"name":1.0,"name":2}'),
    '{"last_node_id":"private-value-canary",'+JSON.stringify(graph).slice(1),
  ];
  for(const raw of cases){
    const ui=setup();const before=ui.snapshot();await ui.json(raw,'private-filename-canary.json');
    assert.equal(ui.snapshot(),before);assert.match(ui.feedback(),/repeated|repeats|unique/i);
    assert.match(ui.feedback(),/correct.*file/i);assert.doesNotMatch(ui.feedback(),/private-|DUPLICATE_CANARY/);
  }
});

test('an obsolete duplicate-file failure cannot repaint a newer successful import',async()=>{
  const slow=deferred(),ui=setup();const old=ui.json(slow.promise);
  await ui.json(JSON.stringify(draft('New current')));
  const before=ui.snapshot();slow.resolve('{"schema_version":"private-canary","schema_version":"0.1.0"}');await old;
  assert.equal(ui.snapshot(),before);assert.equal(ui.api.source.workflow.name,'New current');
  assert.equal(ui.feedback(),'');
});

test('duplicate checks retain object scope, escaped string contents and literal Unicode identities',()=>{
  const ui=setup();
  const value={a:[{id:1},{id:2}],b:{'':0},c:{'':1},strings:['{,}', '["name":1,"name":2]', 'quoted \\" { } , : 123'],
    'é':1,'é':2,'🧭':'safe', '__proto__-literal':{constructor:'literal'}};
  const parsed=ui.api.parseDraftJson(JSON.stringify(value));
  assert.deepEqual(copy(parsed),value);
  for(const raw of ['{"":1,"":1}','{"🧭":1,"\\ud83e\\udded":2}','{"__proto__":1,"__proto__":2}',
    '{"x":{"a":1,"a":2}}']) assert.throws(()=>ui.api.parseDraftJson(raw));
  const depth=2000,deep='['.repeat(depth)+'{"name":1}'+']'.repeat(depth);
  assert.doesNotThrow(()=>ui.api.parseDraftJson(deep));
});

test('ambiguous example and compile responses cannot replace the current draft or trigger startup fallback',async()=>{
  for(const kind of ['example','initial-example','compile']){
    const value=kind==='compile'?compiled('Ambiguous'):draft('Ambiguous');
    const raw='{"workflow":{"private-key-canary":"private-value-canary"},'+JSON.stringify(value).slice(1);
    const ui=setup(async()=>rawReply(raw));
    if(kind==='compile')await ui.stage();
    const before=ui.snapshot();
    if(kind==='compile')await ui.api.compileStagedSkill();else await ui.api.loadSample(kind==='initial-example');
    assert.equal(ui.snapshot(),before,kind);assert.match(ui.feedback(),/repeated|repeats|unique/i);
    assert.doesNotMatch(ui.feedback(),/private-|Ambiguous/);
  }
});

test('duplicate HTTP JSON stays pending across selections and blocks downloads until explicitly corrected',()=>{
  const source=draft('HTTP duplicate');const action=source.nodes.find(node=>node.type==='step');
  action.type='tool_call';action.connector={id:'http',kind:'http',request:{url:'https://example.invalid/read',body:{original:true}}};
  const ui=setup();ui.api.loadDocument(source,'HTTP draft');
  const node=ui.api.graph._nodes.find(item=>item.properties.workflow_node_id===action.id);
  const other=ui.api.graph._nodes.find(item=>item!==node);
  const before=JSON.stringify(ui.api.source);ui.api.renderInspector(node);
  const body=ui.elements.get('node-http-body');const raw='{"private-key-canary":1,"private-key-canary":2}';
  body.value=raw;body.emit('input');ui.elements.get('node-form').emit('input');
  ui.api.renderInspector(other);ui.api.saveGraph();assert.equal(ui.downloads.length,0);
  assert.throws(()=>ui.api.workflowDslFromGraph(),/pending invalid input/i);
  ui.api.renderInspector(node);assert.equal(body.value,raw);assert.equal(JSON.stringify(ui.api.source),before);
  body.value='{"reviewed":2}';body.emit('input');ui.elements.get('node-form').emit('input');
  ui.api.saveGraph();assert.equal(ui.downloads.length,1);
  assert.deepEqual(copy(ui.api.workflowDslFromGraph()).nodes.find(item=>item.id===action.id).connector.request.body,{reviewed:2});
});

test('safe numbers and number-like strings remain importable',async()=>{
  const value=draft('Safe');value.nodes[0].metadata={counter:9007199254740991,description:'9007199254740993 and escaped \\"1e1000'};
  const ui=setup();await ui.json(JSON.stringify(value));
  assert.equal(ui.api.source.workflow.name,'Safe');assert.deepEqual(copy(ui.api.source),value);
});

test('all shipped Workflow DSL examples load and export unchanged through the editor',async()=>{
  const directory=path.join(root,'examples/workflows');
  const names=fs.readdirSync(directory).filter(name=>name.endsWith('.workflow.json')).sort();
  assert.ok(names.length>=7);
  for(const name of names){
    const raw=fs.readFileSync(path.join(directory,name),'utf8');
    const expected=JSON.parse(raw);const ui=setup();await ui.json(raw,name);
    assert.deepEqual(copy(ui.api.source),expected,name+' import');
    assert.deepEqual(copy(ui.api.workflowDslFromGraph()),expected,name+' export');
  }
});

test('JSON imports accept exactly round-trippable numbers and reject changed values or types',async()=>{
  for(const number of ['9007199254740992','-9007199254740992','0.1','1.5','1e-7','0.1'+'0'.repeat(300)]){
    const value=draft('Exact');value.nodes[0].metadata={counter:'NUMBER_CANARY'};
    const ui=setup();await ui.json(JSON.stringify(value).replace('"NUMBER_CANARY"',number));
    assert.equal(ui.api.source.workflow.name,'Exact',number);
    assert.equal(ui.api.source.nodes[0].metadata.counter,Number(number));
    assert.equal(copy(ui.api.workflowDslFromGraph()).nodes[0].metadata.counter,Number(number));
  }
  for(const number of ['9007199254740993','0.10000000000000001','1.0','1e3','-0.0','1e-1000','1e1000']){
    const value=draft('Lossy');value.nodes[0].metadata={counter:'NUMBER_CANARY',private:'private-canary'};
    const ui=setup();const before=ui.snapshot();await ui.json(JSON.stringify(value).replace('"NUMBER_CANARY"',number));
    assert.equal(ui.snapshot(),before,number);assert.match(ui.feedback(),/precision.*CLI/i);
    assert.doesNotMatch(ui.feedback(),/private-canary/);
  }
});

test('raw example and compile responses accept exactly round-trippable large integers',async()=>{
  for(const kind of ['example','compile']){
    const value=kind==='example'?draft('Exact'):compiled('Exact');
    const workflow=kind==='example'?value:value.workflow;workflow.nodes[0].metadata={counter:'NUMBER_CANARY'};
    const raw=JSON.stringify(value).replace('"NUMBER_CANARY"','9007199254740992');
    const ui=setup(async()=>rawReply(raw));
    if(kind==='compile')await ui.stage();
    if(kind==='example')await ui.api.loadSample();else await ui.api.compileStagedSkill();
    assert.equal(ui.api.source.workflow.name,'Exact',kind);
    assert.equal(ui.api.source.nodes[0].metadata.counter,9007199254740992);
  }
});

test('unsafe example and compiled responses do not replace the draft or load a fallback',async()=>{
  for(const kind of ['example','compile']){
    const value=kind==='example'?draft('Unsafe'):compiled('Unsafe');
    const workflow=kind==='example'?value:value.workflow;workflow.nodes[0].metadata={counter:'NUMBER_CANARY'};
    const raw=JSON.stringify(value).replace('"NUMBER_CANARY"','9007199254740993');
    const ui=setup(async()=>rawReply(raw));
    if(kind==='compile')await ui.stage();
    const before=ui.snapshot();
    if(kind==='example')await ui.api.loadSample();else await ui.api.compileStagedSkill();
    assert.equal(ui.snapshot(),before);assert.match(ui.feedback(),/precision.*CLI/i);
    assert.doesNotMatch(ui.feedback(),/900719/);
  }
});

test('an unavailable example preserves the active draft and gives safe retry guidance',async()=>{
  for(const response of [()=>{throw new Error('private-network-canary');},()=>({ok:false}),()=>({ok:true,text:async()=>'not JSON private-canary'})]){
    const ui=setup(async()=>response());const before=ui.snapshot();await ui.api.loadSample();
    assert.equal(ui.snapshot(),before);assert.equal(ui.elements.get('status-pill').textContent,'Example load failed');
    assert.match(ui.feedback(),/example.*(unavailable|could not).*draft.*(kept|unchanged).*try again/i);
    assert.doesNotMatch(ui.feedback(),/private/);
  }
});

test('example loading deadline preserves drafts, permits startup fallback, and allows retry',async()=>{
  for(const mode of ['fetch','stream'])for(const startup of [false,true])for(const native of [true,false]){
    let fire,signal,release,reading=false,cancelled=false,cleared=false,retry=false;
    const clock={setTimeout(fn,ms){assert.equal(ms,60000);fire=fn;return 1;},clearTimeout(){cleared=true;}};
    const ui=setup(async(_url,options)=>{signal=options.signal;if(retry)return reply(draft('Retry example'));
      if(mode==='fetch')return new Promise(done=>{release=done;});
      const r=reply(draft('Old example'));r.body=new ReadableStream({start(){},cancel(){cancelled=true;return new Promise(()=>{});}});
      const getReader=r.body.getReader.bind(r.body);r.body.getReader=()=>{reading=true;return getReader();};return r;},clock);
    if(!native)ui.context.AbortController=undefined;
    if(startup)ui.api.empty();const before=ui.snapshot();const pending=ui.api.loadSample(startup);
    for(let i=0;i<30&&(!fire||mode==='stream'&&!reading);i++)await new Promise(done=>setTimeout(done,0));
    assert.ok(fire);fire();await pending;if(native)assert.equal(signal.aborted,true);else assert.equal(signal,undefined);assert.equal(cleared,true);
    assert.match(ui.feedback(),/timed out/i);
    if(startup){assert.ok(ui.api.source);assert.equal(ui.elements.get('status-pill').textContent,'embedded-example');assert.match(ui.feedback(),/embedded.*example/i);}
    else{assert.equal(ui.snapshot(),before);assert.match(ui.feedback(),/draft.*kept/i);}
    if(mode==='stream')assert.equal(cancelled,true);
    if(release){let lateCancelled=false;const late=reply(draft('Late'));late.body=new ReadableStream({start(){},cancel(){lateCancelled=true;}});
      const after=ui.snapshot();release(late);await new Promise(done=>setTimeout(done,0));
      assert.equal(lateCancelled,true);assert.equal(ui.snapshot(),after);}
    retry=true;await ui.api.loadSample();assert.equal(ui.api.source.workflow.name,'Retry example');
  }
});

test('example loading settles on replacement even without native abort support',async()=>{
  let fire,cleared=false,release;const clock={setTimeout(fn){fire=fn;return 1;},clearTimeout(){cleared=true;}};
  const ui=setup(()=>new Promise(done=>{release=done;}),clock);ui.context.AbortController=undefined;
  const pending=ui.api.loadSample();ui.api.loadDocument(draft('Newer'),'Newer');await pending;
  assert.ok(fire);assert.equal(cleared,true);assert.equal(ui.api.source.workflow.name,'Newer');
  let cancelled=false;const late=reply(draft('Old'));late.body=new ReadableStream({start(){},cancel(){cancelled=true;}});
  release(late);await new Promise(done=>setTimeout(done,0));assert.equal(cancelled,true);assert.equal(ui.api.source.workflow.name,'Newer');
});

test('a timed-out startup example never replaces an unannounced layout edit',async()=>{
  let fire;const clock={setTimeout(fn){fire=fn;return 1;},clearTimeout(){}};
  const ui=setup(()=>new Promise(()=>{}),clock);const pending=ui.api.loadSample(true);
  ui.api.graph._nodes[0].pos[0]+=31;const before=ui.snapshot();fire();await pending;
  assert.equal(ui.snapshot(),before);assert.equal(ui.elements.get('status-pill').textContent,'Draft changed');
  assert.doesNotMatch(ui.feedback(),/embedded/i);
});

test('example responses are streamed with an 8 MiB limit and preserve the active draft on failure',async()=>{
  for(const kind of ['header','stream','utf8','missing-body']){
    let cancelled=false,unbounded=false;
    const bytes=kind==='stream'?new Uint8Array(8*1024*1024+1):new Uint8Array([255]);
    const response={ok:true,headers:{get:()=>kind==='header'?String(8*1024*1024+1):null},
      body:kind==='missing-body'?null:new ReadableStream({start(c){c.enqueue(bytes);},cancel(){cancelled=true;}}),
      text:async()=>{unbounded=true;return 'private-response-canary';},json:async()=>{unbounded=true;return draft('bad');}};
    const ui=setup(async()=>response);const before=ui.snapshot();await ui.api.loadSample();
    assert.equal(ui.snapshot(),before,kind);assert.equal(unbounded,false,kind);
    assert.match(ui.feedback(),/example.*could not.*draft.*kept/i,kind);
    assert.doesNotMatch(ui.feedback(),/private-response-canary/);
    if(kind==='header'||kind==='stream')assert.equal(cancelled,true,kind);
  }
});

test('oversized example or compile responses do not wait for an unresponsive stream cancellation',async()=>{
  for(const kind of ['example','compile'])for(const when of ['header','stream']){
    const cancelled=deferred(), limit=(kind==='example'?8:2)*1024*1024;
    let cancelCalled=false;const bytes=new Uint8Array(when==='stream'?limit+1:1);
    const response={ok:true,status:200,headers:{get:()=>when==='header'?String(limit+1):null},
      body:new ReadableStream({start(c){c.enqueue(bytes);},cancel(){cancelCalled=true;return cancelled.promise;}})};
    const ui=setup(async()=>response);if(kind==='compile')await ui.stage();const before=ui.snapshot();
    const pending=kind==='example'?ui.api.loadSample():ui.api.compileStagedSkill();
    let timer;const completed=await Promise.race([pending.then(()=>true),new Promise(resolve=>{timer=setTimeout(()=>resolve(false),250);})]);
    clearTimeout(timer);cancelled.resolve();await pending;
    assert.equal(cancelCalled,true,kind+' '+when);assert.equal(completed,true,kind+' '+when);
    assert.equal(ui.snapshot(),before);assert.equal(ui.elements.get('compile-skill').disabled,kind!=='compile');
  }
});

test('example loading accepts exactly 8 MiB of streamed UTF-8 without rounding values',async()=>{
  const value=draft('示例');value.nodes[0].metadata={counter:'NUMBER_CANARY'};
  const initial=new TextEncoder().encode(JSON.stringify(value).replace('"NUMBER_CANARY"','9007199254740992'));
  const bytes=new Uint8Array(8*1024*1024);bytes.fill(32);bytes.set(initial);
  const marker=new TextEncoder().encode('示例');
  const start=initial.findIndex((value,index)=>marker.every((part,offset)=>initial[index+offset]===part));assert.ok(start>=0);
  const ui=setup(async()=>({ok:true,headers:{get:()=>null},body:new ReadableStream({start(c){
    c.enqueue(bytes.slice(0,start+1));c.enqueue(bytes.slice(start+1));c.close();
  }})}));
  await ui.api.loadSample();assert.equal(ui.api.source.workflow.name,'示例');
  assert.equal(ui.api.source.nodes[0].metadata.counter,9007199254740992);
});

test('a failed example replacement preserves confirmed unfinished edits until corrected',async()=>{
  const ui=setup(async()=>{throw new Error('offline');});const node=ui.api.graph._nodes.find(n=>n.properties.retry);
  ui.api.renderInspector(node);ui.elements.get('node-retry-backoff').value='-1';ui.elements.get('node-retry-backoff').emit('input');
  const before=ui.snapshot();await ui.api.loadSample();assert.equal(ui.snapshot(),before);
  ui.api.renderInspector(null);ui.api.renderInspector(node);assert.equal(ui.elements.get('node-retry-backoff').value,'-1');
  assert.throws(()=>ui.api.workflowDslFromGraph(),/pending|invalid/i);
});

test('discarding an unfinished form retires an in-flight replacement before it can overwrite the draft', async () => {
  const slow = deferred(), ui = setup(() => slow.promise);
  const node = ui.api.graph._nodes.find(n => n.properties.retry);
  const field = ui.elements.get('node-retry-backoff');
  field.focus = () => {};
  ui.api.renderInspector(node);
  const original = field.value;
  field.value = '-1'; field.emit('input');
  const loading = ui.api.loadSample();
  assert.equal(ui.elements.get('status-pill').textContent, 'Loading');
  ui.elements.get('discard-pending-edit').emit('click');
  slow.resolve(reply(draft('Obsolete replacement'))); await loading;
  assert.equal(field.value, original);
  assert.deepEqual(copy(ui.api.workflowDslFromGraph()), draft('Original'));
});

test('the initial unavailable example can still load an explicitly identified embedded fallback',async()=>{
  const ui=setup(async()=>{throw new Error('offline');});ui.api.empty();await ui.api.loadSample(true);
  assert.ok(ui.api.source);assert.equal(ui.elements.get('status-pill').textContent,'embedded-example');
  assert.match(ui.feedback(),/embedded.*example/i);
});

test('retry after an example loading failure can replace the draft normally',async()=>{
  let calls=0;const ui=setup(async()=>++calls===1?{ok:false}:reply(draft('Recovered')));
  await ui.api.loadSample();assert.equal(ui.api.source.workflow.name,'Original');
  await ui.api.loadSample();assert.equal(ui.api.source.workflow.name,'Recovered');
  assert.equal(ui.feedback(),'');
});

test('loading a valid JSON file clears an earlier example failure',async()=>{
  const ui=setup(async()=>({ok:false}));await ui.api.loadSample();assert.notEqual(ui.feedback(),'');
  await ui.json(JSON.stringify(draft('Recovered from file')));
  assert.equal(ui.api.source.workflow.name,'Recovered from file');assert.equal(ui.feedback(),'');
});

test('the example button does not enable startup fallback on an existing draft',async()=>{
  const ui=setup(async()=>({ok:false}));const before=ui.snapshot();
  await ui.elements.get('load-sample').listeners.click[0]({type:'click'});
  assert.equal(ui.snapshot(),before);assert.match(ui.feedback(),/draft.*kept/i);
});

test('revision fencing still works when fetch cancellation is unavailable',async()=>{
  const slow=deferred(),ui=setup(async()=>slow.promise);ui.context.AbortController=undefined;
  const pending=ui.api.loadSample();await ui.json(JSON.stringify(draft('Current JSON')));const after=ui.snapshot();
  slow.resolve(reply(draft('Obsolete example')));await pending;assert.equal(ui.snapshot(),after);
});
