const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const root = path.resolve(__dirname, '..');
const source = fs.readFileSync(process.env.S2W_CONTROL_MODULE || path.join(root, 'web/control.js'), 'utf8');

function setup() {
  const requests=[];
  const context=vm.createContext({console,TextEncoder,TextDecoder,setTimeout,clearTimeout,AbortController,
    window:{addEventListener(){},confirm(){return true;},crypto:{getRandomValues(bytes){bytes.fill(7);}}},
    document:{},fetch:async(url,options)=>{requests.push({url,options});return {ok:false,status:503};}});
  const expose=`window.transportTest={state,els,stageWorkflowInputFile,preflightStagedWorkflowInput,triggerStagedWorkflowInput,
    stageWorkflowReleaseFile,preflightStagedWorkflow,reviewStagedWorkflowTarget,publishStagedWorkflow};
    selectedLiveWorkflow=()=>({workflow_id:'workflow_test',version:'1.0',status:'published'});
    updateWorkflowInputTriggerControls=()=>{};updateWorkflowEmptyTriggerControls=()=>{};
    updateWorkflowReleaseControls=()=>{};renderDetail=()=>{};`;
  vm.runInContext(source.replace(/\}\)\(\);\s*$/,expose+'\n})();'),context);
  const api=context.window.transportTest;
  for(const key of ['status','workflowInputTriggerStatus'])api.els[key]={textContent:''};
  api.state.liveModeConfigured=true;api.state.sourceLabel='Live Service Snapshot';api.state.snapshot={};
  const file=(kind,blob)=>(kind==='input'?api.stageWorkflowInputFile:api.stageWorkflowReleaseFile)(
    {target:{value:'selected.json',files:[blob]}});
  return {api,requests,context,file,input:raw=>file('input',new Blob([raw])),
    workflow:raw=>file('workflow',new Blob([raw]))};
}

const stagedExample=kind=>kind==='input'?' { "note":"private-MARK", "count":9007199254740993 } ':
  ' { "schema_version":"0.1.0","workflow":{"id":"workflow_test","version":"1.0"},"description":"private-MARK","nodes":[],"edges":[] } ';
const stagedCandidate=(ui,kind)=>kind==='input'?ui.api.state.liveWorkflowInputCandidate:ui.api.state.liveWorkflowReleaseCandidate;
const stagedStatus=(ui,kind)=>(kind==='input'?ui.api.els.workflowInputTriggerStatus:ui.api.els.status).textContent;

test('invalid UTF-8 in either live file cannot arm an action or leave the previous candidate armed',async()=>{
  for(const kind of ['input','workflow']){
    const ui=setup(),raw=stagedExample(kind);
    await ui[kind](raw);
    const previous=stagedCandidate(ui,kind);assert.ok(previous);
    previous.preflight={ready:true};previous.targetReview={publication_ready:true};
    const [prefix,tail]=raw.split('MARK');
    const blob=Object.assign(new Blob([prefix,Uint8Array.of(0xff),tail]),{name:'private-filename.json'});
    assert.ok((await blob.text()).includes('private-�')); // Lossy decoding would still be valid JSON.
    await ui.file(kind,blob);
    assert.equal(stagedCandidate(ui,kind),null,kind);assert.match(stagedStatus(ui,kind),/UTF-8/);
    assert.doesNotMatch(stagedStatus(ui,kind),/private-|MARK/);
    if(kind==='input'){await ui.api.preflightStagedWorkflowInput();await ui.api.triggerStagedWorkflowInput();}
    else{await ui.api.preflightStagedWorkflow();await ui.api.reviewStagedWorkflowTarget();await ui.api.publishStagedWorkflow();}
    assert.equal(ui.requests.length,0,kind);
    const corrected=raw.replace('MARK','人工审批�');
    await ui[kind]('\uFEFF'+corrected);
    const staged=stagedCandidate(ui,kind);
    assert.ok(staged);assert.equal(staged.preflight,null);
    if(kind==='input')await ui.api.preflightStagedWorkflowInput();else await ui.api.preflightStagedWorkflow();
    assert.equal(ui.requests.length,1);assert.ok(ui.requests[0].options.body.endsWith(corrected+'}'));
  }
});

test('staging checks the original byte count and has no lossy fallback',async()=>{
  for(const kind of ['input','workflow']){
    const raw=stagedExample(kind),bytes=new TextEncoder().encode(raw);
    for(const fault of ['oversize','short-read','extra-bytes','no-decoder','no-byte-reader']){
      const ui=setup();let reads=0,texts=0;
      const f={size:fault==='oversize'?1024*1024+1:bytes.length+(fault==='short-read'?1:fault==='extra-bytes'?-1:0),
        text:async()=>{texts++;return raw;},arrayBuffer:async()=>{reads++;return bytes.buffer;}};
      if(fault==='no-decoder')ui.context.TextDecoder=undefined;
      if(fault==='no-byte-reader')delete f.arrayBuffer;
      await ui.file(kind,f);
      assert.equal(stagedCandidate(ui,kind),null,kind+': '+fault);assert.equal(ui.requests.length,0);
      assert.equal(texts,0);assert.equal(reads,['short-read','extra-bytes'].includes(fault)?1:0);
    }
  }
});

test('staged input preflight and idempotent retries preserve the original JSON text',async()=>{
  const raw=' { "large": 9007199254740993, "decimal": 1.0, "negative_zero": -0.0, "tiny": 1e-400, "text": "private-value-canary", "__proto__": {"literal":true} } ';
  const ui=setup();await ui.input(raw);assert.ok(ui.api.state.liveWorkflowInputCandidate);
  await ui.api.preflightStagedWorkflowInput();assert.equal(ui.requests.length,1);
  assert.ok(ui.requests[0].options.body.endsWith(',"input":'+raw+'}'));
  ui.api.state.liveWorkflowInputCandidate.preflight={ready:true};
  await ui.api.triggerStagedWorkflowInput();await ui.api.triggerStagedWorkflowInput();
  assert.equal(ui.requests.length,3);assert.equal(ui.requests[1].options.body,ui.requests[2].options.body);
  assert.ok(ui.requests[1].options.body.endsWith(',"input":'+raw+'}'));
  assert.doesNotMatch(ui.api.els.workflowInputTriggerStatus.textContent,/private-value-canary|9007199254740993/);
});

test('browser staging never substitutes null or rounded values for valid JSON number tokens',async()=>{
  for(const raw of ['{"number":1e309}','{"number":'+ '9'.repeat(400)+'}',
    '{"nested":[9007199254740993,1.0,-0.0],"text":"escaped \\\"input\\\": true"}']){
    const ui=setup();await ui.input(raw);assert.ok(ui.api.state.liveWorkflowInputCandidate);
    await ui.api.preflightStagedWorkflowInput();assert.equal(ui.requests.length,1);
    assert.ok(ui.requests[0].options.body.endsWith(',"input":'+raw+'}'));
  }
});

test('workflow checks, target review and publication send the same original JSON document',async()=>{
  const raw=' {"schema_version":"0.1.0","workflow":{"id":"workflow_test","version":"1.0"},"metadata":{"large":9007199254740993,"decimal":1.0,"tiny":1e-400,"text":"private-workflow-canary"},"nodes":[],"edges":[]} ';
  const ui=setup();await ui.workflow(raw);const candidate=ui.api.state.liveWorkflowReleaseCandidate;assert.ok(candidate);
  await ui.api.preflightStagedWorkflow();candidate.preflight={};await ui.api.reviewStagedWorkflowTarget();
  candidate.targetReview={publication_ready:true,candidate_checksum:'a'.repeat(64)};await ui.api.publishStagedWorkflow();
  assert.equal(ui.requests.length,3);
  for(const request of ui.requests)assert.equal(request.options.body,'{"workflow":'+raw+'}');
  assert.doesNotMatch(ui.api.els.status.textContent,/private-workflow-canary|9007199254740993/);
});

test('raw staged documents still enforce JSON objects and the full request byte limit',async()=>{
  for(const kind of ['input','workflow'])for(const raw of ['[]','null','{"value":NaN}','{"value":Infinity}',
    '{"value":"'+ '界'.repeat(350000)+'"}']){
    const ui=setup();await ui[kind](raw);
    const candidate=kind==='input'?ui.api.state.liveWorkflowInputCandidate:ui.api.state.liveWorkflowReleaseCandidate;
    assert.equal(candidate,null,kind);assert.equal(ui.requests.length,0);
  }
  const prefix='{"schema_version":"0.1.0","workflow":{"id":"workflow_test","version":"1.0"},"metadata":{"value":"';
  const raw=prefix+'x'.repeat(1024*1024-prefix.length-3)+'"}}';
  assert.equal(new TextEncoder().encode(raw).length,1024*1024);
  const ui=setup();await ui.workflow(raw);assert.equal(ui.api.state.liveWorkflowReleaseCandidate,null);
  const input='{"value":"'+'x'.repeat(1024*1024-12)+'"}';
  assert.equal(new TextEncoder().encode(input).length,1024*1024);
  const staged=setup();await staged.input(input);assert.equal(staged.api.state.liveWorkflowInputCandidate,null);
});

test('exactly 1 MiB envelopes still stage; one extra whitespace byte requires reselection',async()=>{
  const limit=1024*1024;
  for(const kind of ['workflow','input']){
    const envelope=kind==='workflow'?'{"workflow":}':
      '{"workflow_id":"workflow_test","version":"1.0","idempotency_key":"live-ui-'+'0'.repeat(36)+'","input":}';
    const raw=stagedExample(kind).replace('MARK','审批�');
    const atLimit=raw+' '.repeat(limit-Buffer.byteLength(envelope+raw));
    const ui=setup();
    for(const signature of ['', '\uFEFF']){
      await ui[kind](signature+atLimit);
      const candidate=stagedCandidate(ui,kind);assert.ok(candidate,kind);
      if(kind==='workflow')assert.equal(Buffer.byteLength(candidate.body),limit);
      else assert.equal(candidate.inputJson,atLimit);
      await ui[kind](signature+atLimit+' ');
      assert.equal(stagedCandidate(ui,kind),null);
      assert.equal(ui.requests.length,0);
    }
  }
});
