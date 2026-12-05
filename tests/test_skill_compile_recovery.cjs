const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const {spawnSync} = require('node:child_process');
const root = path.resolve(__dirname, '..');
const source = fs.readFileSync(process.env.S2W_EDITOR_MODULE || path.join(root, 'web/app.js'), 'utf8');
const vendor = fs.readFileSync(process.env.S2W_EDITOR_VENDOR || path.join(root, 'web/vendor/litegraph-0.7.18/litegraph.min.js'), 'utf8');
const editorHtml = fs.readFileSync(process.env.S2W_EDITOR_INDEX || path.join(root, 'web/index.html'), 'utf8');
const fixture = JSON.parse(fs.readFileSync(path.join(root, 'examples/workflows/approval-flow.workflow.json'), 'utf8'));
const markdown = '---\nname: reviewed\ndescription: Synthetic example.\nname: private-value-canary\n---\n## Steps\n1. Review\n';
const version = 'skill2workflow-skill-compile-diagnostic-0.1.0';
const rejected = (code='frontmatter_duplicate_key', line=4) => ({error:'skill compile rejected', diagnostic:{schema_version:version, code, line}});
class Element {
  constructor() {this.value='';this.textContent='';this.children=[];this.classList={add(){}};}
  setAttribute(name,value) {this[name]=value;}
  removeAttribute(name) {delete this[name];}
  appendChild(child) {this.children.push(child);}
  replaceChildren(...children) {this.children=children;this.textContent='';}
  set innerHTML(value) {assert.equal(value,'');this.children=[];}
}
function response(payload, status=400, raw=JSON.stringify(payload)) {
  const bytes=new TextEncoder().encode(raw);
  return {ok:status>=200 && status<300,status,headers:{get:()=>String(bytes.length)},json:async()=>payload,
    body:new ReadableStream({start(c){c.enqueue(bytes);c.close();}})};
}
function setup(fetcher, missingStatus=false, missingInline=false, clock={setTimeout,clearTimeout}) {
  const elements=new Map();
  const context=vm.createContext({console:{log(){},warn(){},error(){}},setTimeout:clock.setTimeout,clearTimeout:clock.clearTimeout,TextEncoder,TextDecoder,AbortController,fetch:fetcher});
  vm.runInContext(vendor,context);
  context.window={addEventListener(){},requestAnimationFrame(){}};
  require('./load_editor_helper.cjs')(context);
  context.document={getElementById(id){if(missingStatus && id==='http-draft-notice' || missingInline && id==='http-url-feedback')return null;if(!elements.has(id))elements.set(id,new Element());return elements.get(id);},createElement(){return new Element();}};
  const expose=`window.recoveryTest={cacheElements,registerNodeTypes,stageSelectedSkill,compileStagedSkill,beginWorkflowValidation,requestWorkflowValidation,loadDocument,renderInspector,updateSelectedNode,workflowDslFromGraph,bindDraftGraphChanges,
    get graph(){return graph;},get source(){return currentWorkflowDsl;},
    load(workflow){graph=new LGraph();bindDraftGraphChanges();loadDocument(workflow,'Loaded test draft');}};`;
  require('./load_editor_json.js')(context);
  vm.runInContext(source.replace(/\}\)\(\);\s*$/,expose+'\n})();'),context);
  const api=context.window.recoveryTest;
  api.cacheElements();api.registerNodeTypes();api.load(JSON.parse(JSON.stringify(fixture)));
  return {context,api,elements,issues:()=>elements.get('skill-compile-feedback').textContent,
    async stage(text=markdown){const bytes=new TextEncoder().encode(text);await api.stageSelectedSkill({target:{value:'',files:[{size:bytes.length,arrayBuffer:async()=>bytes.buffer}]}});}};
}
function compiled() {return {workflow:JSON.parse(JSON.stringify(fixture)),review:{schema_version:'skill2workflow-skill-compile-review-0.1.0',ordered_step_count:4,executable_node_count:4,human_gate_count:1,verification_node_count:0,hard_gate_count:1,notices:[]}};}
test('HTTP draft feedback has a persistent accessible status region',()=>{
  if(process.env.S2W_EDITOR_MODULE)assert.ok(process.env.S2W_EDITOR_INDEX,'Served-module qualification requires the served editor HTML');
  const tag=editorHtml.match(/<li\b[^>]*id="http-draft-notice"[^>]*>/);
  assert.ok(tag);assert.match(tag[0],/role="status"/);assert.match(tag[0],/aria-live="polite"/);
  assert.match(tag[0],/aria-atomic="true"/);assert.match(tag[0],/\bhidden\b/);
});

test('selected HTTP URL has nearby accessible feedback that follows edits and selection',()=>{
  const input=editorHtml.match(/<textarea\b[^>]*id="node-http-url"[^>]*>/);
  const hint=editorHtml.match(/<span\b[^>]*id="http-url-feedback"[^>]*>/);
  assert.ok(input);assert.doesNotMatch(input[0],/aria-describedby=/);
  assert.ok(hint);assert.match(hint[0],/\bhidden\b/);assert.doesNotMatch(hint[0],/aria-live|role="status"/);
  assert.match(editorHtml,/<\/label>\s*<span\b[^>]*id="http-url-feedback"/);
  assert.match(editorHtml,/<span\b[^>]*id="http-url-feedback"[^>]*>Enter an HTTP\(S\) URL with a host\.<\/span>/);
  const workflow=compiled().workflow;const node=workflow.nodes.find(item=>item.type==='step');
  node.type='tool_call';node.connector={id:'http',kind:'http'};
  const original=JSON.stringify(workflow);const ui=setup(async()=>{throw new Error('No network expected');});
  ui.api.loadDocument(workflow,'Imported draft');
  const graphNode=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===node.id);
  const feedback=ui.elements.get('http-url-feedback'),url=ui.elements.get('node-http-url');
  ui.api.renderInspector(graphNode);
  assert.equal(feedback.hidden,false);
  assert.equal(url['aria-invalid'],'true');
  assert.equal(url['aria-describedby'],'http-url-feedback');
  url.value='https://example.invalid/path';ui.elements.get('node-http-headers').value='{';ui.api.updateSelectedNode();
  assert.equal(feedback.hidden,true);assert.equal(url['aria-invalid'],'false');assert.equal(url['aria-describedby'],undefined);
  assert.match(visibleReview(ui),/http.*request.*(missing|needs)/i);
  ui.elements.get('node-http-headers').value='{}';ui.api.updateSelectedNode();
  assert.equal(feedback.hidden,true);assert.equal(url['aria-invalid'],'false');
  url.value='https://';ui.api.updateSelectedNode();
  assert.equal(feedback.hidden,false);assert.equal(url['aria-invalid'],'true');
  assert.doesNotMatch(feedback.textContent,/example\.invalid|private/);
  ui.api.renderInspector(null);assert.equal(feedback.hidden,true);assert.equal(url['aria-invalid'],'false');assert.equal(url['aria-describedby'],undefined);
  ui.api.renderInspector(graphNode);assert.equal(feedback.hidden,false);assert.equal(url.value,'https://');
  assert.equal(JSON.stringify(ui.api.source),original);
});

test('draft validation updates are announced without replacing list semantics',()=>{
  const tag=editorHtml.match(/<ul\b[^>]*id="validation-list"[^>]*>/);
  assert.ok(tag);assert.match(tag[0],/aria-live="polite"/);assert.match(tag[0],/aria-atomic="true"/);
  assert.doesNotMatch(tag[0],/\brole=/);
});
const visibleReview = ui => [
  ...ui.elements.get('skill-review-list').children.filter(item=>!item.hidden).map(item=>item.textContent),
  ...(!ui.elements.get('http-draft-notice').hidden ? [ui.elements.get('http-draft-notice').textContent] : []),
].join(' ');

test('HTTP request warning follows current edits across multiple nodes without mutating source DSL',async()=>{
  const result=compiled();const changed=result.workflow.nodes.filter(item=>item.type==='step').slice(0,2);
  for(const node of changed){node.type='tool_call';node.connector={id:'http',kind:'http'};}
  const original=JSON.stringify(result.workflow);let calls=0;const ui=setup(async()=>{calls++;return response(result,200);});
  await ui.stage();await ui.api.compileStagedSkill();
  const nodes=changed.map(item=>ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===item.id));
  assert.match(visibleReview(ui),/2 HTTP tool requests need an HTTP\(S\) URL/);
  const notice=ui.elements.get('http-draft-notice');
  assert.ok(notice);
  ui.api.renderInspector(nodes[0]);ui.elements.get('node-http-url').value='https://example.invalid/one';ui.api.updateSelectedNode();
  assert.match(visibleReview(ui),/http.*request.*(missing|needs)/i);
  ui.api.renderInspector(nodes[1]);ui.elements.get('node-http-url').value='https://example.invalid/two';ui.api.updateSelectedNode();
  assert.doesNotMatch(visibleReview(ui),/http.*request.*(missing|needs)/i);
  assert.match(visibleReview(ui),/no missing.*http.*url/i);
  const exported=JSON.parse(JSON.stringify(ui.api.workflowDslFromGraph()));
  const expected=JSON.parse(original);
  expected.nodes.find(n=>n.id===changed[0].id).connector.request={url:'https://example.invalid/one'};
  expected.nodes.find(n=>n.id===changed[1].id).connector.request={url:'https://example.invalid/two'};
  assert.deepEqual(exported,expected);
  assert.equal(JSON.stringify(ui.api.source),original);assert.equal(calls,1);
  ui.elements.get('node-http-url').value='';ui.api.updateSelectedNode();
  assert.match(visibleReview(ui),/http.*request.*(missing|needs)/i);
  assert.doesNotMatch(visibleReview(ui),/example\.invalid|private-/i);
  ui.api.renderInspector(nodes[0]);assert.match(visibleReview(ui),/http.*request.*(missing|needs)/i);
  ui.api.renderInspector(nodes[1]);ui.elements.get('node-http-url').value='https://example.invalid/two';ui.api.updateSelectedNode();
  assert.match(visibleReview(ui),/no missing.*http.*url/i);
  ui.api.loadDocument(fixture,'Another draft');assert.equal(ui.elements.get('skill-review-panel').hidden,true);
});

test('imported Workflow DSL receives the same live HTTP warning without a compile review',()=>{
  const workflow=compiled().workflow;const node=workflow.nodes.find(item=>item.type==='step');
  node.type='tool_call';node.connector={id:'http',kind:'http'};
  const original=JSON.stringify(workflow);const ui=setup(async()=>{throw new Error('No network expected');});
  ui.api.loadDocument(workflow,'Imported draft');
  assert.equal(ui.elements.get('skill-review-panel').hidden,true);
  assert.match(visibleReview(ui),/http.*request.*(missing|needs)/i);
  const graphNode=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===node.id);ui.api.renderInspector(graphNode);
  ui.elements.get('node-http-url').value='https://example.invalid/imported';ui.api.updateSelectedNode();
  assert.match(visibleReview(ui),/no missing.*http.*url/i);
  assert.equal(JSON.stringify(ui.api.source),original);
  const exported=JSON.parse(JSON.stringify(ui.api.workflowDslFromGraph()));const expected=JSON.parse(original);
  expected.nodes.find(item=>item.id===node.id).connector.request={url:'https://example.invalid/imported'};
  assert.deepEqual(exported,expected);
});

test('an older editor shell without the status region can still load a draft',async()=>{
  const result=compiled();const ui=setup(async()=>response(result,200),true);
  await ui.stage();await ui.api.compileStagedSkill();
  assert.equal(ui.elements.get('status-pill').textContent,'Compiled SKILL.md');
  assert.deepEqual(JSON.parse(JSON.stringify(ui.api.source)),result.workflow);
});

test('an older editor shell without inline URL feedback retains draft-wide status',()=>{
  const workflow=compiled().workflow;const node=workflow.nodes.find(item=>item.type==='step');
  node.type='tool_call';node.connector={id:'http',kind:'http'};
  const ui=setup(async()=>{throw new Error('No network expected');},false,true);
  ui.api.loadDocument(workflow,'Imported draft');
  const selected=ui.api.graph._nodes.find(item=>item.properties.workflow_node_id===node.id);
  ui.api.renderInspector(selected);assert.match(visibleReview(ui),/http.*request.*(missing|needs)/i);
  ui.elements.get('node-http-url').value='https://example.invalid';ui.api.updateSelectedNode();
  assert.match(visibleReview(ui),/no missing.*http.*url/i);
});

test('partial URL and invalid form edits never report an incomplete HTTP request as resolved',async()=>{
  const result=compiled();const node=result.workflow.nodes.find(item=>item.type==='step');
  node.type='tool_call';node.connector={id:'http',kind:'http'};
  const ui=setup(async()=>response(result,200));await ui.stage();await ui.api.compileStagedSkill();
  const graphNode=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===node.id);ui.api.renderInspector(graphNode);
  for(const value of ['','  ','https://','private-canary']){ui.elements.get('node-http-url').value=value;ui.api.updateSelectedNode();assert.match(visibleReview(ui),/http.*request.*(missing|needs)/i);}
  ui.elements.get('node-http-url').value='https://example.invalid/ok';ui.elements.get('node-http-headers').value='{';ui.api.updateSelectedNode();
  assert.match(visibleReview(ui),/http.*request.*(missing|needs)/i);assert.doesNotMatch(visibleReview(ui),/private-canary/);
  ui.elements.get('node-http-headers').value='{}';ui.api.updateSelectedNode();assert.match(visibleReview(ui),/no missing.*http.*url/i);
});

test('clearing an existing URL reports pending invalid input without overwriting its source',async()=>{
  const result=compiled();const node=result.workflow.nodes.find(item=>item.type==='step');
  node.type='tool_call';node.connector={id:'http',kind:'http',request:{url:'https://example.invalid/original'}};
  const ui=setup(async()=>response(result,200));await ui.stage();await ui.api.compileStagedSkill();
  const graphNode=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===node.id);ui.api.renderInspector(graphNode);
  assert.doesNotMatch(visibleReview(ui),/http.*request.*(missing|needs)/i);
  ui.elements.get('node-http-url').value='';ui.api.updateSelectedNode();
  assert.match(visibleReview(ui),/http.*request.*(missing|needs)/i);
  assert.equal(graphNode.properties.connector.request.url,'https://example.invalid/original');
  ui.api.renderInspector(null);assert.match(visibleReview(ui),/http.*request.*(missing|needs)/i);
  ui.api.renderInspector(graphNode);assert.equal(ui.elements.get('node-http-url').value,'');
  ui.elements.get('node-http-url').value='https://example.invalid/original';ui.api.updateSelectedNode();
  assert.match(visibleReview(ui),/no missing.*http.*url/i);
  assert.equal(ui.api.source.nodes.find(item=>item.id===node.id).connector.request.url,'https://example.invalid/original');
});

test('untrimmed stored URLs are not presented as configured',async()=>{
  const result=compiled();const node=result.workflow.nodes.find(item=>item.type==='step');
  node.type='tool_call';node.connector={id:'http',kind:'http',request:{url:'  https://example.invalid/'}};
  const ui=setup(async()=>response(result,200));await ui.stage();await ui.api.compileStagedSkill();
  assert.match(visibleReview(ui),/http.*request.*(missing|needs)/i);
});

test('whitespace in stored or edited URLs keeps the HTTP draft notice actionable',()=>{
  for(const url of ['https://example.invalid/ ', 'https://example.invalid/a b', 'https://example.invalid/\nprivate-canary']){
    const workflow=compiled().workflow;const node=workflow.nodes.find(item=>item.type==='step');
    node.type='tool_call';node.connector={id:'http',kind:'http',request:{url}};
    const original=JSON.stringify(workflow);const ui=setup(async()=>{throw new Error('No network expected');});
    ui.api.loadDocument(workflow,'Imported draft');
    assert.match(visibleReview(ui),/http.*request.*(missing|needs)/i);
    assert.doesNotMatch(visibleReview(ui),/example\.invalid|private-canary/);
    assert.equal(JSON.stringify(ui.api.source),original);
  }
  const workflow=compiled().workflow;const node=workflow.nodes.find(item=>item.type==='step');
  node.type='tool_call';node.connector={id:'http',kind:'http'};
  const ui=setup(async()=>{throw new Error('No network expected');});ui.api.loadDocument(workflow,'Imported draft');
  const graphNode=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===node.id);ui.api.renderInspector(graphNode);
  ui.elements.get('node-http-url').value='https://example.invalid/path with space';ui.api.updateSelectedNode();
  assert.match(visibleReview(ui),/http.*request.*(missing|needs)/i);
  ui.elements.get('node-http-url').value='https://example.invalid/path%20with%20space?x=a#b';ui.api.updateSelectedNode();
  assert.match(visibleReview(ui),/no missing.*http.*url/i);
});

test('HTTP draft warning identifies a missing or incomplete host without validating requests',()=>{
  const workflow=compiled().workflow;const node=workflow.nodes.find(item=>item.type==='step');
  node.type='tool_call';node.connector={id:'http',kind:'http',request:{url:'http://:8080'}};
  const original=JSON.stringify(workflow);const ui=setup(async()=>{throw new Error('No network expected');});
  ui.api.loadDocument(workflow,'Imported draft');
  assert.match(visibleReview(ui),/http.*request.*(missing|needs)/i);
  const graphNode=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===node.id);ui.api.renderInspector(graphNode);
  for(const url of ['http://:8080/path','http://user@','http://[::1','http://[]']){
    ui.elements.get('node-http-url').value=url;ui.api.updateSelectedNode();
    assert.match(visibleReview(ui),/http.*request.*(missing|needs)/i,url);
  }
  for(const url of ['http://[::1]:8080/path','https://example.invalid/path']){
    ui.elements.get('node-http-url').value=url;ui.api.updateSelectedNode();
    assert.match(visibleReview(ui),/no missing.*http.*url/i,url);
  }
  assert.equal(JSON.stringify(ui.api.source),original);
  const exported=JSON.parse(JSON.stringify(ui.api.workflowDslFromGraph()));
  assert.equal(exported.nodes.find(item=>item.id===node.id).connector.request.url,'https://example.invalid/path');
});

test('removing or adding HTTP nodes refreshes the current warning without changing the source',async()=>{
  const result=compiled();const node=result.workflow.nodes.find(item=>item.type==='step');
  node.type='tool_call';node.connector={id:'http',kind:'http'};
  const ui=setup(async()=>response(result,200));await ui.stage();await ui.api.compileStagedSkill();
  const target=ui.api.graph._nodes.find(n=>n.properties.workflow_node_id===node.id);const sourceBefore=JSON.stringify(ui.api.source);
  ui.api.graph.remove(target);assert.match(visibleReview(ui),/no missing.*http.*url/i);
  ui.api.graph.add(target);assert.match(visibleReview(ui),/http.*request.*(missing|needs)/i);
  assert.equal(JSON.stringify(ui.api.source),sourceBefore);
});

test('compile review flags a missing HTTP request without exposing the source or changing the draft',async()=>{
  const result=compiled();const node=result.workflow.nodes.find(item=>item.type==='step');
  node.type='tool_call';node.connector={id:'http',kind:'http'};node.title='private-command-canary';
  const original=JSON.stringify(result.workflow);const ui=setup(async()=>response(result,200));
  await ui.stage();await ui.api.compileStagedSkill();
  const text=visibleReview(ui);
  assert.match(text,/http.*request.*(missing|needs)/i);assert.match(text,/fail.*if reached/i);
  assert.match(text,/counts.*compilation.*not.*later edits/i);
  assert.match(text,/configure.*request|request.*configure/i);assert.match(text,/shell commands.*not executed/i);
  assert.doesNotMatch(text,/private-command-canary/);assert.equal(JSON.stringify(ui.api.source),original);
  ui.api.loadDocument(fixture,'Another draft');assert.equal(ui.elements.get('skill-review-panel').hidden,true);
});

test('compile review does not flag a configured HTTP action as missing its request',async()=>{
  const result=compiled();const node=result.workflow.nodes.find(item=>item.type==='step');
  node.type='tool_call';node.connector={id:'http',kind:'http',request:{url:'https://example.invalid'}};
  const ui=setup(async()=>response(result,200));await ui.stage();await ui.api.compileStagedSkill();
  const text=visibleReview(ui);
  assert.doesNotMatch(text,/http.*request.*(missing|needs)/i);
});

test('a real compiled prose command stays descriptive and lists its inference',async()=>{
  let compiledFixture;
  if(process.env.S2W_EDITOR_MODULE){
    assert.ok(process.env.S2W_COMPILE_ACTION,'Served-module qualification requires a real compile response');
    compiledFixture=JSON.parse(fs.readFileSync(process.env.S2W_COMPILE_ACTION,'utf8'));
  }else{
    const input='## Steps\n1. Review <!-- skill2workflow: human_gate -->\n2. Run private-command-canary\n';
    const code='import json,sys\nfrom skill2workflow.parser import parse_skill_text\nfrom skill2workflow.compiler import compile_ir_to_workflow,summarize_skill_compile\ns=sys.stdin.read()\nir=parse_skill_text(s)\nw=compile_ir_to_workflow(ir)\nprint(json.dumps({"source":s,"reply":{"workflow":w,"review":summarize_skill_compile(ir,w)}}))';
    const child=spawnSync(process.env.SKILL2WORKFLOW_TEST_PYTHON||'python3',['-c',code],{cwd:root,env:{...process.env,PYTHONPATH:path.join(root,'src')},input,encoding:'utf8',timeout:5000});
    if(child.error)throw child.error;assert.equal(child.status,0,child.stderr);compiledFixture=JSON.parse(child.stdout);
  }
  const ui=setup(async()=>response(compiledFixture.reply,200));await ui.stage(compiledFixture.source);await ui.api.compileStagedSkill();
  const text=visibleReview(ui);
  assert.doesNotMatch(text,/http.*request.*(missing|needs)/i);assert.doesNotMatch(text,/private-command-canary/);
  assert.match(text,/Step 2: inferred step/);
  assert.deepEqual(JSON.parse(JSON.stringify(ui.api.source)),compiledFixture.reply.workflow);
});

test('compile review distinguishes recorded progress from executed work and enforced gates',async()=>{
  const result=compiled();result.review.notices=['verification_not_inferred'];
  const ui=setup(async()=>response(result,200));await ui.stage();await ui.api.compileStagedSkill();
  const panel=ui.elements.get('skill-review-panel');const items=ui.elements.get('skill-review-list').children.map(item=>item.textContent);
  assert.equal(panel.hidden,false);assert.match(items[0],/process node/i);assert.doesNotMatch(items[0],/executable node/i);
  assert.match(items.join(' '),/steps.*verification.*do not.*(perform|execute|check)/i);
  assert.match(items.join(' '),/hard.gate.*(does not|do not|not).*pause/i);
  assert.match(items.join(' '),/explicit.*(check|assertion)/i);
  assert.doesNotMatch(items.join(' '),/private-value-canary/);
  ui.api.loadDocument(fixture,'Another draft');assert.equal(panel.hidden,true);
});

test('compile review does not claim a hard-gate declaration when none was inferred',async()=>{
  const result=compiled();result.review.hard_gate_count=0;result.review.verification_node_count=1;
  const ui=setup(async()=>response(result,200));await ui.stage();await ui.api.compileStagedSkill();
  const text=ui.elements.get('skill-review-list').children.map(item=>item.textContent).join(' ');
  assert.match(text,/text-only verification.*do not perform/i);
  assert.doesNotMatch(text,/A hard-gate declaration does not pause/i);
});

test('missing human approval guidance names a pausing gate',async()=>{
  const result=compiled();result.review.human_gate_count=0;result.review.notices=['human_gate_not_inferred'];
  const ui=setup(async()=>response(result,200));await ui.stage();await ui.api.compileStagedSkill();
  const text=ui.elements.get('skill-review-list').children.map(item=>item.textContent).join(' ');
  assert.match(text,/no human approval node.*add.*human gate/i);
});

test('compile refusal gives a safe location and recovery without replacing the active draft',async()=>{
  let observed;
  const ui=setup(async(url,options)=>{observed={url,options};return response(rejected());});
  const before=JSON.stringify(ui.api.source);
  await ui.stage();await ui.api.compileStagedSkill();
  assert.equal(JSON.parse(observed.options.body).diagnostics,true);
  assert.match(ui.issues(),/line 4/i);assert.match(ui.issues(),/one declaration/i);assert.match(ui.issues(),/choose.*compile again/i);
  assert.doesNotMatch(ui.issues(),/private-value-canary|frontmatter_duplicate_key/);
  assert.equal(JSON.stringify(ui.api.source),before);
  assert.equal(ui.elements.get('skill-compile-feedback').hidden,false);
  assert.equal(ui.elements.get('validation-list').children[0].textContent,'Graph structure is valid.');
});

test('static preview keeps Skill and DSL bodies in the browser', async () => {
  const ui = setup();
  const requests = [];
  ui.context.fetch = async (url, options) => {
    requests.push([url, options.method, options.body]);
    return {status: 200, headers: new Headers()};
  };
  await ui.stage();
  await ui.api.compileStagedSkill();
  assert.match(ui.issues(), /skill2workflow ui/);
  assert.equal(await ui.api.requestWorkflowValidation(fixture, ui.api.beginWorkflowValidation()), null);
  assert.deepEqual(requests, Array(2).fill(['/web/index.html', 'HEAD', undefined]));
});

test('unclosed fence gets a versioned, source-free location and preserves the draft',async()=>{
  const seen=[];const source='## Checklist\n1. Review\n~~~markdown\nprivate-source-canary\n';
  const ui=setup(async(_url,options)=>{seen.push(JSON.parse(options.body));
    if(seen.length===1)return response(rejected('skill_invalid',null));
    return response({error:'skill compile rejected',diagnostic:{schema_version:'skill2workflow-skill-compile-diagnostic-0.2.0',code:'unclosed_fence',line:3}});});
  const before=JSON.stringify(ui.api.source);await ui.stage(source);await ui.api.compileStagedSkill();
  assert.equal(seen.length,2);assert.equal(seen[1].diagnostic_version,'0.2.0');
  assert.match(ui.issues(),/fence.*line 3/i);assert.match(ui.issues(),/close.*compile again/i);
  assert.doesNotMatch(ui.issues(),/private-source-canary|unclosed_fence/);assert.equal(JSON.stringify(ui.api.source),before);
});

test('an older helper can reject extended diagnostics without losing the generic error',async()=>{
  let count=0;const ui=setup(async()=>++count===1?response(rejected('skill_invalid',null)):response({error:'skill compile body is malformed'}));
  await ui.stage();await ui.api.compileStagedSkill();assert.equal(count,2);assert.match(ui.issues(),/rejected.*Review/i);
});

test('HTTP scheme diagnostic provides source-free recovery without replacing the draft',async()=>{
  const seen=[];const source='## Steps\n1. Check <!-- skill2workflow: http {"request":{"url":"HTTPS://private-canary.invalid"}} -->\n';
  const ui=setup(async(_url,options)=>{const request=JSON.parse(options.body);seen.push(request);
    if(seen.length===1)return response(rejected('skill_invalid',null));
    const version=seen.length===2?'0.2.0':'0.3.0';
    return response({error:'skill compile rejected',diagnostic:{schema_version:'skill2workflow-skill-compile-diagnostic-'+version,
      code:seen.length===2?'skill_invalid':'http_scheme_case',line:seen.length===2?null:2}});});
  const before=JSON.stringify(ui.api.source);await ui.stage(source);await ui.api.compileStagedSkill();
  assert.deepEqual(seen.map(x=>x.diagnostic_version||'0.1.0'),['0.1.0','0.2.0','0.3.0']);
  assert.match(ui.issues(),/line 2/i);assert.match(ui.issues(),/lowercase.*http/i);
  assert.doesNotMatch(ui.issues(),/private-canary|http_scheme_case/);assert.equal(JSON.stringify(ui.api.source),before);
});

test('unescaped HTTP target gets versioned, source-free recovery without replacing the draft',async()=>{
  const seen=[];const source='## Steps\n1. Check <!-- skill2workflow: http {"request":{"url":"https://example.invalid/private-canary path"}} -->\n';
  const ui=setup(async(_url,options)=>{const request=JSON.parse(options.body);seen.push(request);
    const version=request.diagnostic_version||'0.1.0';
    return response({error:'skill compile rejected',diagnostic:{schema_version:'skill2workflow-skill-compile-diagnostic-'+version,
      code:version==='0.4.0'?'http_target_unescaped':'skill_invalid',line:version==='0.4.0'?2:null}});});
  const before=JSON.stringify(ui.api.source);await ui.stage(source);await ui.api.compileStagedSkill();
  assert.deepEqual(seen.map(x=>x.diagnostic_version||'0.1.0'),['0.1.0','0.2.0','0.3.0','0.4.0']);
  assert.match(ui.issues(),/line 2/i);assert.match(ui.issues(),/percent.encode/i);assert.match(ui.issues(),/compile again/i);
  assert.match(ui.issues(),/remove tabs/i);assert.match(ui.issues(),/request URL/i);
  assert.doesNotMatch(ui.issues(),/private-canary|http_target_unescaped/);assert.equal(JSON.stringify(ui.api.source),before);
});

test('older helpers rejecting the target diagnostic retain generic guidance',async()=>{
  let calls=0;const ui=setup(async(_url,options)=>{calls++;const version=JSON.parse(options.body).diagnostic_version||'0.1.0';
    if(version==='0.4.0')return response({error:'skill compile body is malformed'});
    return response({error:'skill compile rejected',diagnostic:{schema_version:'skill2workflow-skill-compile-diagnostic-'+version,code:'skill_invalid',line:null}});});
  await ui.stage('## Steps\n1. Review\n');await ui.api.compileStagedSkill();
  assert.equal(calls,4);assert.match(ui.issues(),/rejected.*Review/i);assert.doesNotMatch(ui.issues(),/percent.encode/i);
});

test('comment diagnostics give actionable, source-free recovery and preserve the draft',async()=>{
  for(const [code,expected] of [['unclosed_html_comment',/comment.*line 3.*close/i],
    ['ambiguous_html_comment',/comment.*line 3.*separate line/i]]){
    const seen=[];const ui=setup(async(_url,options)=>{const body=JSON.parse(options.body);seen.push(body.diagnostic_version||'0.1.0');
      const v=body.diagnostic_version||'0.1.0';return response({error:'skill compile rejected',diagnostic:{
        schema_version:'skill2workflow-skill-compile-diagnostic-'+v,code:v==='0.5.0'?code:'skill_invalid',line:v==='0.5.0'?3:null}});});
    const before=JSON.stringify(ui.api.source);await ui.stage('## Steps\n1. Review\n<!-- private-canary\n');await ui.api.compileStagedSkill();
    assert.deepEqual(seen,['0.1.0','0.2.0','0.3.0','0.4.0','0.5.0']);
    assert.match(ui.issues(),expected);assert.match(ui.issues(),/compile again/i);
    assert.doesNotMatch(ui.issues(),/private-canary|unclosed_html_comment|ambiguous_html_comment/);
    assert.equal(JSON.stringify(ui.api.source),before);
  }
});

test('unsupported and untrusted comment diagnostics retain generic recovery',async()=>{
  for(const kind of ['old','unknown','null','outside','extra']){
    let calls=0;const ui=setup(async(_url,options)=>{calls++;const v=JSON.parse(options.body).diagnostic_version||'0.1.0';
      if(v==='0.5.0'&&kind==='old')return response({error:'skill compile body is malformed'});
      const d={schema_version:'skill2workflow-skill-compile-diagnostic-'+v,code:v==='0.5.0'?'unclosed_html_comment':'skill_invalid',line:v==='0.5.0'?2:null};
      if(v==='0.5.0'&&kind==='unknown')d.code='private-canary';if(v==='0.5.0'&&kind==='null')d.line=null;
      if(v==='0.5.0'&&kind==='outside')d.line=9999;if(v==='0.5.0'&&kind==='extra')d.extra='private-canary';
      return response({error:'skill compile rejected',diagnostic:d});});
    await ui.stage('## Steps\n1. Review\n');await ui.api.compileStagedSkill();
    assert.equal(calls,5);assert.match(ui.issues(),/rejected.*review/i);assert.doesNotMatch(ui.issues(),/private-canary|9999|comment.*close/i);
  }
});

test('late comment diagnostics cannot repaint a newer draft',async()=>{
  let resolve;const ui=setup(async(_url,options)=>{const v=JSON.parse(options.body).diagnostic_version||'0.1.0';
    if(v==='0.5.0')return new Promise(done=>{resolve=done;});
    return response({error:'skill compile rejected',diagnostic:{schema_version:'skill2workflow-skill-compile-diagnostic-'+v,code:'skill_invalid',line:null}});});
  await ui.stage('## Steps\n1. Review\n<!-- private\n');const pending=ui.api.compileStagedSkill();
  for(let i=0;i<100&&!resolve;i++)await new Promise(done=>setTimeout(done,0));
  assert.ok(resolve);ui.api.loadDocument(fixture,'New draft');
  resolve(response({error:'skill compile rejected',diagnostic:{schema_version:'skill2workflow-skill-compile-diagnostic-0.5.0',code:'unclosed_html_comment',line:3}}));
  await pending;assert.doesNotMatch(ui.issues(),/comment.*line 3|private/i);
});

test('number precision diagnostic gives source-free recovery and retains the draft',async()=>{
  const seen=[];const ui=setup(async(_url,options)=>{const body=JSON.parse(options.body);seen.push(body);
    const v=body.diagnostic_version||'0.1.0';return response({error:'skill compile rejected',diagnostic:{
      schema_version:'skill2workflow-skill-compile-diagnostic-'+v,code:v==='0.6.0'?'number_precision_loss':'skill_invalid',line:v==='0.6.0'?2:null}});});
  const before=JSON.stringify(ui.api.source);await ui.stage('## Steps\n1. private-canary number 1e-9999\n');await ui.api.compileStagedSkill();
  assert.deepEqual(seen.map(body=>body.diagnostic_version||'0.1.0'),['0.1.0','0.2.0','0.3.0','0.4.0','0.5.0','0.6.0']);
  assert.match(ui.issues(),/number.*line 2/i);assert.match(ui.issues(),/exact integer/i);
  assert.match(ui.issues(),/reduce precision only if intended/i);assert.match(ui.issues(),/choose.*compile again/i);
  assert.doesNotMatch(ui.issues(),/private-canary|1e-9999|number_precision_loss/);
  assert.equal(JSON.stringify(ui.api.source),before);assert.equal(ui.elements.get('compile-skill').disabled,false);
  assert.ok(seen.every(body=>body.diagnostics===true));
});

test('unsupported and untrusted numeric diagnostics retain generic recovery',async()=>{
  for(const kind of ['old','unknown','null','outside','extra','version','boolean','fraction','zero','success']){
    const seen=[];const ui=setup(async(_url,options)=>{const v=JSON.parse(options.body).diagnostic_version||'0.1.0';seen.push(v);
      if(v==='0.6.0'&&kind==='old')return response({error:'skill compile body is malformed'});
      if(v==='0.6.0'&&kind==='success')return response(compiled(),200);
      const d={schema_version:'skill2workflow-skill-compile-diagnostic-'+v,code:v==='0.6.0'?'number_precision_loss':'skill_invalid',line:v==='0.6.0'?2:null};
      if(v==='0.6.0'){
        if(kind==='unknown')d.code='private-canary';if(kind==='null')d.line=null;if(kind==='outside')d.line=9999;
        if(kind==='extra')d.extra='private-canary';if(kind==='version')d.schema_version='private-canary';
        if(kind==='boolean')d.line=true;if(kind==='fraction')d.line=1.5;if(kind==='zero')d.line=0;
      }
      return response({error:'skill compile rejected',diagnostic:d});});
    const before=JSON.stringify(ui.api.source);await ui.stage('## Steps\n1. private-canary\n');await ui.api.compileStagedSkill();
    assert.equal(seen.length,6,kind);assert.match(ui.issues(),/rejected.*review/i,kind);
    assert.doesNotMatch(ui.issues(),/private-canary|9999|exact integer|number_precision_loss/i,kind);
    assert.equal(JSON.stringify(ui.api.source),before,kind);
  }
});

test('a numeric reason in an earlier diagnostic version cannot fabricate guidance',async()=>{
  let calls=0;const ui=setup(async(_url,options)=>{calls++;const v=JSON.parse(options.body).diagnostic_version||'0.1.0';
    return response({error:'skill compile rejected',diagnostic:{schema_version:'skill2workflow-skill-compile-diagnostic-'+v,
      code:v==='0.5.0'?'number_precision_loss':'skill_invalid',line:v==='0.5.0'?2:null}});});
  await ui.stage('## Steps\n1. Review\n');await ui.api.compileStagedSkill();
  assert.equal(calls,5);assert.match(ui.issues(),/rejected.*review/i);assert.doesNotMatch(ui.issues(),/exact integer|precision/i);
});

test('late numeric diagnostics cannot repaint newer documents, source selections or edits',async()=>{
  for(const replacement of ['document','selection','edit']){
    let resolve;const ui=setup(async(_url,options)=>{const v=JSON.parse(options.body).diagnostic_version||'0.1.0';
      if(v==='0.6.0')return new Promise(done=>{resolve=done;});
      return response({error:'skill compile rejected',diagnostic:{schema_version:'skill2workflow-skill-compile-diagnostic-'+v,code:'skill_invalid',line:null}});});
    await ui.stage('## Steps\n1. private-canary\n');const pending=ui.api.compileStagedSkill();
    for(let i=0;i<100&&!resolve;i++)await new Promise(done=>setTimeout(done,0));assert.ok(resolve,replacement);
    if(replacement==='document')ui.api.loadDocument(fixture,'New draft');
    if(replacement==='selection')await ui.stage('## Steps\n1. New source\n');
    if(replacement==='edit')ui.api.graph._nodes[1].title='Current local edit';
    const before=JSON.stringify(ui.api.graph.serialize());
    resolve(response({error:'skill compile rejected',diagnostic:{schema_version:'skill2workflow-skill-compile-diagnostic-0.6.0',code:'number_precision_loss',line:2}}));
    await pending;assert.doesNotMatch(ui.issues(),/number.*line 2|exact integer|private-canary/i,replacement);
    assert.equal(JSON.stringify(ui.api.graph.serialize()),before,replacement);
  }
});

test('numeric diagnostics share the original compile deadline and allow corrected-source retry',async()=>{
  for(const mode of ['fetch','stream']){
    let fire,signal,release,reading=false,cancelled=false,ready=false,timers=0;
    const clock={setTimeout(fn,ms){assert.equal(ms,60000);timers++;fire=fn;return timers;},clearTimeout(){}};
    const ui=setup(async(_url,options)=>{signal=options.signal;if(ready)return response(compiled(),200);
      const v=JSON.parse(options.body).diagnostic_version||'0.1.0';
      if(v==='0.6.0'){
        if(mode==='fetch')return new Promise(done=>{release=done;});
        reading=true;return {ok:false,status:400,headers:{get:()=>null},body:new ReadableStream({start(){},cancel(){cancelled=true;}})};
      }
      return response({error:'skill compile rejected',diagnostic:{schema_version:'skill2workflow-skill-compile-diagnostic-'+v,code:'skill_invalid',line:null}});
    },false,false,clock);
    const before=JSON.stringify(ui.api.source);await ui.stage('## Steps\n1. private-canary\n');const priorTimers=timers;const pending=ui.api.compileStagedSkill();
    for(let i=0;i<100&&!release&&!reading;i++)await new Promise(done=>setTimeout(done,0));assert.ok(release||reading,mode);
    assert.equal(timers,priorTimers+1);fire();await pending;assert.equal(signal.aborted,true);
    assert.match(ui.issues(),/rejected.*diagnostics timed out/i);assert.doesNotMatch(ui.issues(),/private-canary|exact integer/);
    assert.equal(JSON.stringify(ui.api.source),before);assert.equal(ui.elements.get('compile-skill').disabled,false);
    if(mode==='stream')assert.equal(cancelled,true);
    ready=true;await ui.stage('## Steps\n1. Corrected source\n');await ui.api.compileStagedSkill();
    assert.equal(ui.elements.get('status-pill').textContent,'Compiled SKILL.md');assert.equal(ui.issues(),'');
  }
});

test('actual numeric diagnostics render for HTTP actions, assertions and input schemas',async()=>{
  let rows;
  if(process.env.S2W_EDITOR_MODULE){
    assert.ok(process.env.S2W_NUMBER_DIAGNOSTICS,'Served-module qualification requires actual numeric responses');
    rows=JSON.parse(fs.readFileSync(process.env.S2W_NUMBER_DIAGNOSTICS,'utf8'));
  }else{
    const sources=[
      '## Steps\n1. private-canary <!-- skill2workflow: http_assert {"request":{"url":"https://example.invalid/check"},"assertions":[{"path":"/amount","equals":1e-9999}]} -->\n',
      '## Steps\n1. private-canary <!-- skill2workflow: http {"request":{"url":"https://example.invalid/send","body":{"amount":1e-9999}}} -->\n',
      '<!-- skill2workflow: input_schema {"type":"object","properties":{"amount":{"type":"number","minimum":1e-9999}}} -->\n## Steps\n1. private-canary\n',
    ];
    const code='import json,sys\nfrom skill2workflow.parser import parse_skill_text\nfrom skill2workflow.frontmatter import skill_compile_diagnostic\nrows=[]\nfor text in json.load(sys.stdin):\n try: parse_skill_text(text)\n except ValueError as e: rows.append({"source":text,"reply":{"error":"skill compile rejected","diagnostic":skill_compile_diagnostic(e,number_extended=True)}})\nprint(json.dumps(rows))';
    const child=spawnSync(process.env.SKILL2WORKFLOW_TEST_PYTHON||'python3',['-c',code],{cwd:root,env:{...process.env,PYTHONPATH:path.join(root,'src')},input:JSON.stringify(sources),encoding:'utf8',timeout:5000});
    assert.equal(child.status,0,child.stderr);rows=JSON.parse(child.stdout);
  }
  assert.equal(rows.length,3);
  for(const [index,row] of rows.entries()){
    const ui=setup(async(_url,options)=>{const v=JSON.parse(options.body).diagnostic_version||'0.1.0';
      return response(v==='0.6.0'?row.reply:{error:'skill compile rejected',diagnostic:{schema_version:'skill2workflow-skill-compile-diagnostic-'+v,code:'skill_invalid',line:null}});});
    await ui.stage(row.source);await ui.api.compileStagedSkill();
    assert.match(ui.issues(),new RegExp('number.*line '+(index===2?1:2),'i'));
    assert.match(ui.issues(),/exact integer.*reduce precision only if intended/i);
    assert.doesNotMatch(ui.issues(),/1e-9999|private-canary|example\.invalid|number_precision_loss/);
  }
});

test('compile deadline releases a stalled fetch or stream and retains the draft for retry',async()=>{
  for(const mode of ['fetch','success-stream','diagnostic-stream','extended-fetch']){
    let fire,signal,release,cancelled=false,calls=0,cleared=false,reading=false,allowRetry=false;
    const clock={setTimeout(fn,ms){assert.equal(ms,60000);fire=fn;return 1;},clearTimeout(){cleared=true;}};
    const fetcher=async(_url,options)=>{calls++;signal=options.signal;if(allowRetry)return response(compiled(),200);
      if(mode==='fetch'||mode==='extended-fetch'&&calls===2)return new Promise(done=>{release=done;});
      if(mode==='extended-fetch')return response(rejected('skill_invalid',null));
      const r=response(mode==='success-stream'?compiled():rejected(),mode==='success-stream'?200:400);
      r.body=new ReadableStream({start(){},cancel(){cancelled=true;return new Promise(()=>{});}});
      const getReader=r.body.getReader.bind(r.body);r.body.getReader=()=>{reading=true;return getReader();};return r;};
    const ui=setup(fetcher,false,false,clock);const before=JSON.stringify(ui.api.source);
    await ui.stage('## Steps\n1. Review\n');const pending=ui.api.compileStagedSkill();
    for(let i=0;i<30&&(!calls||!fire||mode==='extended-fetch'&&calls<2||mode.endsWith('stream')&&!reading);i++)await new Promise(done=>setTimeout(done,0));
    assert.ok(fire,mode);fire();await pending;
    assert.equal(signal.aborted,true,mode);assert.equal(cleared,true,mode);assert.equal(JSON.stringify(ui.api.source),before,mode);
    assert.equal(ui.elements.get('compile-skill').disabled,false,mode);assert.match(ui.issues(),/timed out.*retry/i,mode);
    if(mode==='extended-fetch')assert.match(ui.issues(),/rejected.*additional diagnostics timed out/i);
    if(mode.endsWith('stream'))assert.equal(cancelled,true,mode);
    if(release){let lateCancelled=false;const late=response(compiled(),200);
      late.body=new ReadableStream({start(){},cancel(){lateCancelled=true;}});release(late);
      await new Promise(done=>setTimeout(done,0));assert.equal(lateCancelled,true,mode);
      assert.equal(JSON.stringify(ui.api.source),before,mode);}
    allowRetry=true;await ui.api.compileStagedSkill();assert.equal(ui.elements.get('status-pill').textContent,'Compiled SKILL.md',mode);
  }
});

test('superseding a stalled compile settles it without waiting for the deadline or repainting',async()=>{
  let fire,cleared=false;const clock={setTimeout(fn){fire=fn;return 1;},clearTimeout(){cleared=true;}};
  const ui=setup(()=>new Promise(()=>{}),false,false,clock);await ui.stage('## Steps\n1. Review\n');
  const pending=ui.api.compileStagedSkill();const newer=compiled().workflow;newer.workflow.name='Newer';
  ui.api.loadDocument(newer,'New draft');await pending;
  assert.equal(cleared,true);assert.equal(ui.api.source.workflow.name,'Newer');
  assert.doesNotMatch(ui.issues(),/timed out/i);assert.ok(fire);
});

test('real backend comment evidence renders in the editor without exposing the Skill',async()=>{
  const source='## Steps\n1. Review <!-- private-canary\n';
  let real;
  if(process.env.S2W_EDITOR_MODULE){
    assert.ok(process.env.S2W_COMMENT_DIAGNOSTIC);real=JSON.parse(fs.readFileSync(process.env.S2W_COMMENT_DIAGNOSTIC,'utf8'));
  }else{
    const script='import json,sys\nfrom skill2workflow.parser import parse_skill_text\nfrom skill2workflow.frontmatter import skill_compile_diagnostic\ntry: parse_skill_text(sys.stdin.read())\nexcept ValueError as e: print(json.dumps({"error":"skill compile rejected","diagnostic":skill_compile_diagnostic(e,comment_extended=True)}))';
    const child=spawnSync(process.env.SKILL2WORKFLOW_TEST_PYTHON || 'python3',['-c',script],{cwd:root,input:source,encoding:'utf8',timeout:5000,env:{...process.env,PYTHONPATH:path.join(root,'src')}});
    assert.equal(child.status,0,child.stderr);real=JSON.parse(child.stdout);
  }
  const ui=setup(async(_url,options)=>{const v=JSON.parse(options.body).diagnostic_version||'0.1.0';
    return response(v==='0.5.0'?real:{error:'skill compile rejected',diagnostic:{schema_version:'skill2workflow-skill-compile-diagnostic-'+v,code:'skill_invalid',line:null}});});
  await ui.stage(source);await ui.api.compileStagedSkill();
  assert.match(ui.issues(),/comment.*line 2.*close/i);assert.doesNotMatch(ui.issues(),/private-canary/i);
});

test('untrusted target diagnostics cannot fabricate guidance or expose data',async()=>{
  const bad=[{schema_version:'skill2workflow-skill-compile-diagnostic-0.4.0',code:'http_target_unescaped',line:null},
    {schema_version:'skill2workflow-skill-compile-diagnostic-0.4.0',code:'http_target_unescaped',line:9999},
    {schema_version:'skill2workflow-skill-compile-diagnostic-0.4.0',code:'private-canary',line:2},
    {schema_version:'private-canary',code:'http_target_unescaped',line:2}];
  for(const diagnostic of bad){let calls=0;const ui=setup(async(_url,options)=>{
    calls++;const version=JSON.parse(options.body).diagnostic_version||'0.1.0';
    return response({error:'skill compile rejected',diagnostic:version==='0.4.0'?diagnostic:
      {schema_version:'skill2workflow-skill-compile-diagnostic-'+version,code:'skill_invalid',line:null}});});
    await ui.stage('## Steps\n1. Review\n');await ui.api.compileStagedSkill();
    assert.equal(calls,4);assert.match(ui.issues(),/rejected.*Review/i);assert.doesNotMatch(ui.issues(),/percent.encode|private-canary|9999/i);
  }
});

test('late target diagnostics cannot repaint a newer draft',async()=>{
  let resolve;const ui=setup(async(_url,options)=>{const version=JSON.parse(options.body).diagnostic_version||'0.1.0';
    if(version==='0.4.0')return new Promise(done=>{resolve=done;});
    return response({error:'skill compile rejected',diagnostic:{schema_version:'skill2workflow-skill-compile-diagnostic-'+version,code:'skill_invalid',line:null}});});
  await ui.stage('## Steps\n1. Review\n');const pending=ui.api.compileStagedSkill();
  for(let i=0;i<100&&!resolve;i++)await new Promise(done=>setTimeout(done,0));
  assert.ok(resolve);ui.api.loadDocument(fixture,'New draft');
  resolve(response({error:'skill compile rejected',diagnostic:{schema_version:'skill2workflow-skill-compile-diagnostic-0.4.0',code:'http_target_unescaped',line:2}}));
  await pending;assert.doesNotMatch(ui.issues(),/percent.encode|line 2/i);
});

test('unsupported or untrusted HTTP diagnostics keep generic guidance',async()=>{
  const bad=[null,
    {schema_version:'skill2workflow-skill-compile-diagnostic-0.3.0',code:'http_scheme_case',line:null},
    {schema_version:'skill2workflow-skill-compile-diagnostic-0.3.0',code:'http_scheme_case',line:9999},
    {schema_version:'skill2workflow-skill-compile-diagnostic-0.3.0',code:'private-canary',line:2},
    {schema_version:'private-canary',code:'http_scheme_case',line:2}];
  for(const diagnostic of bad){let calls=0;const ui=setup(async()=>{
    calls++;if(calls===1)return response(rejected('skill_invalid',null));
    if(calls===2)return response({error:'skill compile rejected',diagnostic:{schema_version:'skill2workflow-skill-compile-diagnostic-0.2.0',code:'skill_invalid',line:null}});
    return response(diagnostic?{error:'skill compile rejected',diagnostic}:{error:'skill compile body is malformed'});});
    await ui.stage('## Steps\n1. Review\n');await ui.api.compileStagedSkill();
    assert.equal(calls,3);assert.match(ui.issues(),/rejected.*Review/i);
    assert.doesNotMatch(ui.issues(),/lowercase|private-canary|9999/i);
  }
});

test('late HTTP diagnostic cannot replace newer draft feedback',async()=>{
  let calls=0,resolve;const ui=setup(async()=>{
    calls++;if(calls===1)return response(rejected('skill_invalid',null));
    if(calls===2)return response({error:'skill compile rejected',diagnostic:{schema_version:'skill2workflow-skill-compile-diagnostic-0.2.0',code:'skill_invalid',line:null}});
    return new Promise(done=>{resolve=done;});});
  await ui.stage('## Steps\n1. Review\n');const pending=ui.api.compileStagedSkill();
  for(let i=0;i<100&&!resolve;i++)await new Promise(done=>setTimeout(done,0));
  assert.ok(resolve);ui.api.loadDocument(fixture,'New draft');
  resolve(response({error:'skill compile rejected',diagnostic:{schema_version:'skill2workflow-skill-compile-diagnostic-0.3.0',code:'http_scheme_case',line:2}}));
  await pending;assert.doesNotMatch(ui.issues(),/lowercase|line 2/i);
});

test('a stale streamed extended response cannot trigger an HTTP diagnostic request',async()=>{
  let calls=0,release,cancelled=false,reads=0;const ui=setup(async()=>{
    calls++;if(calls===1)return response(rejected('skill_invalid',null));
    const payload={error:'skill compile rejected',diagnostic:{schema_version:'skill2workflow-skill-compile-diagnostic-0.2.0',code:'skill_invalid',line:null}};
    const r=response(payload);r.headers.get=()=>null;
    let read=false;r.body={getReader(){return {read(){reads++;if(read)return Promise.resolve({done:true});read=true;
      return new Promise(done=>{release=()=>done({done:false,value:new TextEncoder().encode(JSON.stringify(payload))});});},
      cancel(){cancelled=true;return new Promise(()=>{});},releaseLock(){}};}};
    return r;});
  await ui.stage('## Steps\n1. Review\n');const pending=ui.api.compileStagedSkill();
  for(let i=0;i<100&&!release;i++)await new Promise(done=>setTimeout(done,0));
  assert.ok(release);ui.api.loadDocument(fixture,'New draft');release();await pending;
  await new Promise(done=>setTimeout(done,0));assert.equal(reads,1);
  assert.equal(cancelled,true);assert.equal(calls,2);assert.doesNotMatch(ui.issues(),/lowercase|line 2/i);
});

test('invalid extended evidence never fabricates a fence diagnosis or exposes private data',async()=>{
  const bad=[{schema_version:'skill2workflow-skill-compile-diagnostic-0.2.0',code:'unclosed_fence',line:9999},
    {schema_version:'skill2workflow-skill-compile-diagnostic-0.2.0',code:'unclosed_fence',line:null},
    {schema_version:'skill2workflow-skill-compile-diagnostic-0.2.0',code:'private-code-canary',line:3},
    {schema_version:'private-version-canary',code:'unclosed_fence',line:3}];
  for(const diagnostic of bad){let count=0;const ui=setup(async()=>++count===1?response(rejected('skill_invalid',null)):response({error:'skill compile rejected',diagnostic}));
    await ui.stage('## Checklist\n1. Review\n~~~markdown\nprivate-source-canary\n');await ui.api.compileStagedSkill();
    assert.match(ui.issues(),/rejected.*Review/i);assert.doesNotMatch(ui.issues(),/fence|private-|9999/i);}
});

test('late extended diagnostics cannot repaint a newer Skill selection',async()=>{
  let count=0,resolve;const ui=setup(async()=>++count===1?response(rejected('skill_invalid',null)):new Promise(done=>{resolve=done;}));
  await ui.stage('## Checklist\n1. Review\n~~~markdown\nprivate-source-canary\n');
  const pending=ui.api.compileStagedSkill();for(let i=0;i<100 && !resolve;i++)await new Promise(done=>setTimeout(done,0));
  assert.ok(resolve,'extended diagnostic request was not made');
  await ui.stage('## Steps\n1. Current draft\n');
  resolve(response({error:'skill compile rejected',diagnostic:{schema_version:'skill2workflow-skill-compile-diagnostic-0.2.0',code:'unclosed_fence',line:3}}));
  await pending;assert.doesNotMatch(ui.issues(),/fence|line 3|private-source-canary/i);
});

test('oversized and invalid UTF-8 diagnostics are bounded and never displayed',async()=>{
  for(const declared of [true,false]){
    let canceled=false;const r=response({private:'private-value-canary'.repeat(200)});
    const bytes=new TextEncoder().encode('private-value-canary'.repeat(200));
    r.headers.get=()=>declared?String(bytes.length):null;
    r.body=new ReadableStream({start(c){c.enqueue(bytes);},cancel(){canceled=true;}});
    const ui=setup(async()=>r);await ui.stage();await ui.api.compileStagedSkill();assert.equal(canceled,true);assert.doesNotMatch(ui.issues(),/private-value-canary/);
  }
  const r=response({});r.headers.get=()=>null;r.body=new ReadableStream({start(c){c.enqueue(new Uint8Array([255]));c.close();}});
  const ui=setup(async()=>r);await ui.stage();await ui.api.compileStagedSkill();assert.match(ui.issues(),/Review/);
});

test('an oversized diagnostic returns a safe refusal without waiting for cancellation',async()=>{
  for(const when of ['header','stream']){
    let release, cancelled=false;const cancellation=new Promise(resolve=>{release=resolve;});
    const bytes=new Uint8Array(1025);const r={ok:false,status:400,headers:{get:()=>when==='header'?'1025':null},
      body:new ReadableStream({start(c){c.enqueue(bytes);},cancel(){cancelled=true;return cancellation;}})};
    const ui=setup(async()=>r);await ui.stage();const pending=ui.api.compileStagedSkill();
    let timer;const completed=await Promise.race([pending.then(()=>true),new Promise(resolve=>{timer=setTimeout(()=>resolve(false),250);})]);
    clearTimeout(timer);release();await pending;
    assert.equal(cancelled,true,when);assert.equal(completed,true,when);assert.match(ui.issues(),/Review/i,when);
    assert.equal(ui.elements.get('compile-skill').disabled,false,when);
  }
});

test('known syntax and unsupported forms explain the next edit in fixed copy',async()=>{
  for(const [code,expected] of [['frontmatter_invalid',/quoting.*indentation/i],['frontmatter_unsupported',/supported.*strings|flat metadata/i]]){
    const ui=setup(async()=>response(rejected(code,3)));await ui.stage();await ui.api.compileStagedSkill();
    assert.match(ui.issues(),/line 3/i);assert.match(ui.issues(),expected);
  }
});

test('malformed, private, unknown and oversized error evidence never becomes visible source text',async()=>{
  const cases=[{error:'private-response-canary'},rejected('private-code-canary'),rejected('frontmatter_invalid',true),
    rejected('frontmatter_invalid',99999),{...rejected(),diagnostic:{...rejected().diagnostic,schema_version:'private-version-canary'}},
    {...rejected(),diagnostic:{...rejected().diagnostic,extra:'private-extra-canary'}},{huge:'private-value-canary'.repeat(200)},null];
  for(const payload of cases){const ui=setup(async()=>response(payload));await ui.stage();await ui.api.compileStagedSkill();
    assert.doesNotMatch(ui.issues(),/private-|line 4|line 99999/);assert.match(ui.issues(),/correct|review/i);}
});

test('static, size, offline and older-helper failures have honest fallback actions',async()=>{
  for(const [fetcher,expected] of [[async()=>response({},404),/skill2workflow ui/i],
    [async()=>response({},413),/limit.*CLI|CLI.*limit/i],[async()=>{throw new Error('private-network-canary');},/retry|try again/i],
    [async()=>response({error:'skill compile rejected'}),/rejected.*correct|review/i]]){
    const ui=setup(fetcher);await ui.stage();await ui.api.compileStagedSkill();assert.match(ui.issues(),expected);assert.doesNotMatch(ui.issues(),/private-network-canary/);}
});

test('correcting and reselecting a Skill can compile successfully after a rejection',async()=>{
  let next=response(rejected());const ui=setup(async()=>next);await ui.stage();await ui.api.compileStagedSkill();
  next=response(compiled(),200);await ui.stage('---\nname: corrected\n---\n## Steps\n1. Review\n');await ui.api.compileStagedSkill();
  assert.equal(ui.elements.get('status-pill').textContent,'Compiled SKILL.md');assert.doesNotMatch(ui.issues(),/repeats|rejected|failed/i);
});

test('selection replacement prevents stale failures and permits a new compile',async()=>{
  let resolve;const ui=setup(()=>new Promise(done=>{resolve=done;}));await ui.stage();const pending=ui.api.compileStagedSkill();
  await new Promise(setImmediate);
  await ui.stage('---\nname: corrected\n---\n## Steps\n1. Review\n');
  assert.equal(ui.elements.get('compile-skill').disabled,false);
  resolve(response(rejected()));await pending;assert.doesNotMatch(ui.issues(),/line 4|repeated|repeats/);
});

test('draft replacement and edits cannot be overwritten by an earlier compile response',async()=>{
  for(const edit of [false,true]){let resolve;const ui=setup(()=>new Promise(done=>{resolve=done;}));await ui.stage();const pending=ui.api.compileStagedSkill();
    await new Promise(setImmediate);
    if(edit)ui.api.graph._nodes[1].title='Current local edit';
    else{const newer=compiled().workflow;newer.workflow.name='Newly loaded draft';ui.api.loadDocument(newer,'Newly loaded draft');}
    const snapshot=JSON.stringify(ui.api.graph.serialize());resolve(response(compiled(),200));await pending;
    assert.equal(JSON.stringify(ui.api.graph.serialize()),snapshot);
    if(!edit)assert.equal(ui.api.source.workflow.name,'Newly loaded draft');}
});

test('a slower prior file read cannot replace the most recently selected Skill',async()=>{
  let finish;let sent;
  const ui=setup(async(_url,options)=>{sent=JSON.parse(options.body);return response(rejected('skill_invalid',null));});
  const older=ui.api.stageSelectedSkill({target:{value:'',files:[{size:5,arrayBuffer:()=>new Promise(done=>{finish=done;})}]}});
  const current='---\nname: current\n---\n## Steps\n1. Review\n';await ui.stage(current);
  finish(new TextEncoder().encode('older').buffer);await older;await ui.api.compileStagedSkill();assert.equal(sent.skill_markdown,current);
});

test('a pending file read cannot repaint feedback after a document replacement',async()=>{
  let finish;let calls=0;const ui=setup(async()=>{calls++;return response(rejected());});
  const pending=ui.api.stageSelectedSkill({target:{value:'',files:[{size:5,arrayBuffer:()=>new Promise(done=>{finish=done;})}]}});
  ui.api.loadDocument(compiled().workflow,'Newly loaded draft');finish(new Uint8Array([255]).buffer);await pending;
  assert.equal(ui.elements.get('status-pill').textContent,'Newly loaded draft');assert.equal(ui.issues(),'');
  await ui.api.compileStagedSkill();assert.equal(calls,0);
});

test('invalid successful responses do not echo response text or replace the draft',async()=>{
  const r=response({},200);r.json=async()=>{throw new Error('private-success-canary');};
  const ui=setup(async()=>r);const before=JSON.stringify(ui.api.source);await ui.stage();await ui.api.compileStagedSkill();
  assert.doesNotMatch(ui.issues(),/private-success-canary/);assert.match(ui.issues(),/invalid compiled draft/);assert.equal(JSON.stringify(ui.api.source),before);
});

test('successful compile responses are bounded while streaming and never expose response content',async()=>{
  for(const kind of ['header','stream','utf8']){
    let cancelled=false, fallbackUsed=false;
    const bytes=kind==='stream'?new Uint8Array(2*1024*1024+1):new Uint8Array([255]);
    const r={ok:true,status:200,headers:{get:()=>kind==='header'?String(2*1024*1024+1):null},
      body:new ReadableStream({start(controller){controller.enqueue(bytes);},cancel(){cancelled=true;}}),
      text:async()=>{fallbackUsed=true;return 'private-response-canary';},
      json:async()=>{fallbackUsed=true;throw new Error('private-response-canary');}};
    const ui=setup(async()=>r);const before=JSON.stringify(ui.api.source);await ui.stage();await ui.api.compileStagedSkill();
    assert.equal(fallbackUsed,false,kind);assert.equal(JSON.stringify(ui.api.source),before,kind);
    assert.match(ui.issues(),/invalid compiled draft/i,kind);assert.doesNotMatch(ui.issues(),/private-response-canary/);
    if(kind!=='utf8')assert.equal(cancelled,true,kind);
  }
});

test('compile accepts an exactly bounded streamed UTF-8 response without rounding the draft',async()=>{
  const payload=compiled();payload.workflow.workflow.name='编译';
  payload.workflow.nodes[0].metadata={counter:'NUMBER_CANARY'};
  const raw=JSON.stringify(payload).replace('"NUMBER_CANARY"','9007199254740992');
  const initial=new TextEncoder().encode(raw);const total=2*1024*1024;
  const bytes=new Uint8Array(total);bytes.fill(32);bytes.set(initial);
  const marker=new TextEncoder().encode('编译');
  const start=initial.findIndex((value,index)=>marker.every((part,offset)=>initial[index+offset]===part));
  assert.ok(start>=0);
  const r={ok:true,status:200,headers:{get:()=>null},body:new ReadableStream({start(controller){
    controller.enqueue(bytes.slice(0,start+1));controller.enqueue(bytes.slice(start+1));controller.close();
  }})};
  const ui=setup(async()=>r);await ui.stage();await ui.api.compileStagedSkill();
  assert.equal(ui.api.source.workflow.name,'编译');assert.equal(ui.api.source.nodes[0].metadata.counter,9007199254740992);
  assert.equal(ui.elements.get('status-pill').textContent,'Compiled SKILL.md');
});

test('actual backend diagnostics render through the real editor module',async()=>{
  let fixtures;
  if(process.env.S2W_EDITOR_MODULE){
    assert.ok(process.env.S2W_COMPILE_DIAGNOSTICS && process.env.S2W_EDITOR_VENDOR,'Served-module qualification requires real reports and the served vendor');
    fixtures=JSON.parse(fs.readFileSync(process.env.S2W_COMPILE_DIAGNOSTICS,'utf8'));
  }else{
    const inputs=[markdown,'---\nname: reviewed\ndescription: "private-value-canary\n---',
      '---\nname: reviewed\ndescription: *private-value-canary\n---','## Workflow\n1. Review\n## Steps\n1. Deliver\n',
      '---\nname: reviewed\n---\n## Checklist\n1. Ask for approval\n2. Verify draft\n    ~~~markdown\n    private-value-canary\n~~~\n3. Deliver output\n',
      '## Steps\n1. Review <!-- skill2workflow: http {"request":{"url":"HTTPS://private-value-canary.invalid"}} -->\n',
      '## Steps\n1. Review <!-- skill2workflow: http {"request":{"url":"https://example.invalid/private-value-canary path"}} -->\n'];
    const code='import json,sys\nfrom skill2workflow.parser import parse_skill_text\nfrom skill2workflow.frontmatter import skill_compile_diagnostic\nrows=[]\nfor index,text in enumerate(json.load(sys.stdin)):\n try: parse_skill_text(text)\n except ValueError as error: rows.append({"source":text,"reply":{"error":"skill compile rejected","diagnostic":skill_compile_diagnostic(error,extended=(index==4),http_extended=(index==5),target_extended=(index==6))}})\nprint(json.dumps(rows))';
    const child=spawnSync(process.env.SKILL2WORKFLOW_TEST_PYTHON||'python3',['-c',code],{cwd:root,env:{...process.env,PYTHONPATH:path.join(root,'src')},input:JSON.stringify(inputs),encoding:'utf8',timeout:5000});
    if(child.error)throw child.error;assert.equal(child.status,0,child.stderr);fixtures=JSON.parse(child.stdout);
  }
  assert.equal(fixtures.length,7);
  const expected=[/one declaration/i,/quoting.*indentation/i,/supported.*strings|flat metadata/i,/was rejected.*Review/,/fence.*line 7/i,/lowercase.*http/i,/percent.encode/i];
  for(const [index,fixture] of fixtures.entries()){
    let calls=0;const ui=setup(async()=>{calls++;
      if(index>=4&&calls===1)return response(rejected('skill_invalid',null));
      if(index>=5&&calls===2)return response({error:'skill compile rejected',diagnostic:{schema_version:'skill2workflow-skill-compile-diagnostic-0.2.0',code:'skill_invalid',line:null}});
      if(index===6&&calls===3)return response({error:'skill compile rejected',diagnostic:{schema_version:'skill2workflow-skill-compile-diagnostic-0.3.0',code:'skill_invalid',line:null}});
      return response(fixture.reply);});await ui.stage(fixture.source);await ui.api.compileStagedSkill();
    assert.match(ui.issues(),expected[index]);assert.doesNotMatch(ui.issues(),/private-|frontmatter_duplicate_key|skill_invalid/);
  }
});
