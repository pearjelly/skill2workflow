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
  appendChild(child) {this.children.push(child);}
  replaceChildren(...children) {this.children=children;this.textContent='';}
  set innerHTML(value) {assert.equal(value,'');this.children=[];}
}
function response(payload, status=400, raw=JSON.stringify(payload)) {
  const bytes=new TextEncoder().encode(raw);
  return {ok:status>=200 && status<300,status,headers:{get:()=>String(bytes.length)},json:async()=>payload,
    body:new ReadableStream({start(c){c.enqueue(bytes);c.close();}})};
}
function setup(fetcher, missingStatus=false) {
  const elements=new Map();
  const context=vm.createContext({console:{log(){},warn(){},error(){}},setTimeout,clearTimeout,TextEncoder,TextDecoder,AbortController,fetch:fetcher});
  vm.runInContext(vendor,context);
  context.window={addEventListener(){},requestAnimationFrame(){}};
  context.document={getElementById(id){if(missingStatus && id==='http-draft-notice')return null;if(!elements.has(id))elements.set(id,new Element());return elements.get(id);},createElement(){return new Element();}};
  const expose=`window.recoveryTest={requestWorkflowValidation,cacheElements,registerNodeTypes,stageSelectedSkill,compileStagedSkill,loadDocument,renderInspector,updateSelectedNode,workflowDslFromGraph,bindDraftGraphChanges,
    get graph(){return graph;},get source(){return currentWorkflowDsl;},
    load(workflow){graph=new LGraph();bindDraftGraphChanges();loadDocument(workflow,'Loaded test draft');}};`;
  require('./load_editor_helper.cjs')(context);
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
  assert.match(visibleReview(ui),/http.*request.*(missing|needs)/i);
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
  ui.api.renderInspector(null);assert.match(visibleReview(ui),/no missing.*http.*url/i);
  assert.equal(ui.api.source.nodes.find(item=>item.id===node.id).connector.request.url,'https://example.invalid/original');
});

test('untrimmed stored URLs are not presented as configured',async()=>{
  const result=compiled();const node=result.workflow.nodes.find(item=>item.type==='step');
  node.type='tool_call';node.connector={id:'http',kind:'http',request:{url:'  https://example.invalid/'}};
  const ui=setup(async()=>response(result,200));await ui.stage();await ui.api.compileStagedSkill();
  assert.match(visibleReview(ui),/http.*request.*(missing|needs)/i);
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
  assert.equal(observed.options.credentials,'omit');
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
  assert.equal(await ui.api.requestWorkflowValidation(fixture), null);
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

test('actual backend diagnostics render through the real editor module',async()=>{
  let fixtures;
  if(process.env.S2W_EDITOR_MODULE){
    assert.ok(process.env.S2W_COMPILE_DIAGNOSTICS && process.env.S2W_EDITOR_VENDOR,'Served-module qualification requires real reports and the served vendor');
    fixtures=JSON.parse(fs.readFileSync(process.env.S2W_COMPILE_DIAGNOSTICS,'utf8'));
  }else{
    const inputs=[markdown,'---\nname: reviewed\ndescription: "private-value-canary\n---',
      '---\nname: reviewed\ndescription: *private-value-canary\n---','## Workflow\n1. Review\n## Steps\n1. Deliver\n',
      '---\nname: reviewed\n---\n## Checklist\n1. Ask for approval\n2. Verify draft\n    ~~~markdown\n    private-value-canary\n~~~\n3. Deliver output\n'];
    const code='import json,sys\nfrom skill2workflow.parser import parse_skill_text\nfrom skill2workflow.frontmatter import skill_compile_diagnostic\nrows=[]\nfor index,text in enumerate(json.load(sys.stdin)):\n try: parse_skill_text(text)\n except ValueError as error: rows.append({"source":text,"reply":{"error":"skill compile rejected","diagnostic":skill_compile_diagnostic(error,extended=(index==4))}})\nprint(json.dumps(rows))';
    const child=spawnSync(process.env.SKILL2WORKFLOW_TEST_PYTHON||'python3',['-c',code],{cwd:root,env:{...process.env,PYTHONPATH:path.join(root,'src')},input:JSON.stringify(inputs),encoding:'utf8',timeout:5000});
    if(child.error)throw child.error;assert.equal(child.status,0,child.stderr);fixtures=JSON.parse(child.stdout);
  }
  assert.equal(fixtures.length,5);
  const expected=[/one declaration/i,/quoting.*indentation/i,/supported.*strings|flat metadata/i,/was rejected.*Review/,/fence.*line 7/i];
  for(const [index,fixture] of fixtures.entries()){
    let calls=0;const ui=setup(async()=>response(index===4 && ++calls===1 ? rejected('skill_invalid',null) : fixture.reply));await ui.stage(fixture.source);await ui.api.compileStagedSkill();
    assert.match(ui.issues(),expected[index]);assert.doesNotMatch(ui.issues(),/private-|frontmatter_duplicate_key|skill_invalid/);
  }
});
