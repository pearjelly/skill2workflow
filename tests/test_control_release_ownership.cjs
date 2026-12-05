const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const root=path.resolve(__dirname,'..');
const source=fs.readFileSync(process.env.S2W_CONTROL_MODULE || path.join(root,'web/control.js'),'utf8');
const fixture=JSON.parse(fs.readFileSync(path.join(root,'examples/control-plane-snapshot.json'),'utf8'));
const deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});return {promise,resolve,reject};};
const raw=id=>JSON.stringify({schema_version:'0.1.0',workflow:{id,version:'1.0'},nodes:[],edges:[]});
const response=payload=>({ok:true,status:200,json:async()=>payload});
function setup(fetcher=async()=>response({}),clock={setTimeout,clearTimeout}){
  let refreshes=0;const context=vm.createContext({console,TextEncoder,TextDecoder,AbortController,
    setTimeout:clock.setTimeout,clearTimeout:clock.clearTimeout,fetch:fetcher,document:{},
    window:{addEventListener(){},confirm(){return true;}}});
  const expose=`const realReleaseReceipt=validateWorkflowRelease;
    window.releaseTest={state,els,loadSnapshot,stageWorkflowReleaseFile,preflightStagedWorkflow,reviewStagedWorkflowTarget,publishStagedWorkflow,renderControls:updateWorkflowReleaseControls,
    useRealReceipt(){validateWorkflowRelease=realReleaseReceipt;},
    useRealInventory(){loadLiveWorkflows=originalInventory;renderTables=()=>{};validateWorkflowInventory=()=>true;},
    setInventory(fn){loadLiveWorkflows=fn;},originalInventory:loadLiveWorkflows};
    const originalInventory=loadLiveWorkflows;
    render=()=>{};updateRunPageControls=()=>{};updateAuditPageControls=()=>{};updateLiveScheduleControls=()=>{};
    updateLiveReadinessControls=()=>{};updateLiveWorkflowControls=()=>{};updateWorkflowReleaseControls=()=>{};
    updateWorkflowPromotionControls=()=>{};updateWorkflowDeprecationControls=()=>{};
    setRunPageStatus=()=>{};setAuditPageStatus=()=>{};setSchedulePageStatus=()=>{};setReadinessPageStatus=()=>{};setWorkflowPageStatus=()=>{};
    validateWorkflowReleasePreflight=()=>true;validateWorkflowReleaseTargetReview=()=>true;validateWorkflowRelease=()=>true;
    loadLiveWorkflows=async()=>{window.refreshed();};`;
  context.window.refreshed=()=>{refreshes++;};vm.runInContext(source.replace(/\}\)\(\);\s*$/,expose+'\n})();'),context);
  const api=context.window.releaseTest;api.els.status={};api.state.liveModeConfigured=true;
  for(const key of ['workflowReleaseFile','workflowReleaseFileAction','preflightStagedWorkflow','reviewStagedWorkflowTarget','publishWorkflow']){
    api.els[key]={classList:{toggle(){}},setAttribute(){}};
  }
  const load=label=>api.loadSnapshot(JSON.parse(JSON.stringify(fixture)),label);load('Live Service Snapshot');
  return {api,context,get refreshes(){return refreshes;},live:()=>load('Live Service Snapshot'),offline:()=>load('Offline snapshot'),
    stage:text=>api.stageWorkflowReleaseFile({target:{value:'workflow.json',files:[typeof text==='string'?new Blob([text]):{
      size:new Blob([raw('workflow_old')]).size,arrayBuffer:async()=>new TextEncoder().encode(await text).buffer,
    }]}}),
    async candidate(){await this.stage(raw('workflow_old'));const value=api.state.liveWorkflowReleaseCandidate;
      value.preflight={};value.targetReview={publication_ready:true,candidate_checksum:'a'.repeat(64)};return value;}};
}

test('a pending workflow file read stays busy across snapshot changes and cannot overwrite a later view',async()=>{
  const slow=deferred(),ui=setup();const pending=ui.stage(slow.promise);
  ui.offline();ui.live();assert.equal(ui.api.state.liveWorkflowReleaseLoading,true);
  await ui.stage(raw('workflow_new'));assert.equal(ui.api.state.liveWorkflowReleaseCandidate,null);
  slow.resolve(raw('workflow_old'));await pending;
  assert.equal(ui.api.state.liveWorkflowReleaseCandidate,null);assert.equal(ui.api.els.status.textContent,'Loaded');
  await ui.stage(raw('workflow_new'));assert.equal(ui.api.state.liveWorkflowReleaseCandidate.workflowId,'workflow_new');
});

test('late release checks cannot apply their result after switching to an offline snapshot',async()=>{
  for(const method of ['preflightStagedWorkflow','reviewStagedWorkflowTarget']){
    const slow=deferred(),ui=setup(()=>slow.promise);await ui.candidate();
    const pending=ui.api[method]();ui.offline();
    slow.resolve(response({empty_trigger_ready:true,publication_ready:true}));await pending;
    assert.equal(ui.api.state.liveWorkflowReleaseCandidate,null,method);
    assert.equal(ui.api.els.status.textContent,'Loaded',method);assert.equal(ui.refreshes,0);
  }
});

test('publication is not unlocked by snapshot changes and an obsolete success cannot refresh live data',async()=>{
  const slow=deferred();let calls=0;const ui=setup(()=>{calls++;return slow.promise;});await ui.candidate();
  const pending=ui.api.publishStagedWorkflow();assert.equal(calls,1);ui.offline();
  assert.equal(ui.api.state.liveWorkflowReleaseLoading,true);ui.live();ui.api.renderControls();
  assert.equal(ui.api.els.workflowReleaseFile.disabled,true);assert.equal(ui.api.els.publishWorkflow.disabled,true);
  await ui.stage(raw('workflow_new'));
  assert.equal(ui.api.state.liveWorkflowReleaseCandidate,null);await ui.api.publishStagedWorkflow();assert.equal(calls,1);
  ui.offline();slow.resolve(response({}));await pending;
  assert.equal(ui.refreshes,0);assert.equal(ui.api.els.status.textContent,'Loaded');
  assert.equal(ui.api.state.liveWorkflowReleaseLoading,false);
});

test('release read and publication waits time out, ignore late responses, and never retry automatically',async()=>{
  for(const method of ['preflightStagedWorkflow','reviewStagedWorkflowTarget','publishStagedWorkflow'])for(const phase of ['fetch','body']){
    const slow=deferred(),timers=[];let calls=0,reading=false;
    const clock={setTimeout(fn,ms){assert.equal(ms,60000);timers.push(fn);return timers.length;},clearTimeout(){}};
    const ui=setup(async()=>{calls++;return phase==='fetch'?slow.promise:{ok:true,status:200,json:()=>{reading=true;return slow.promise;}};},clock);
    const candidate=await ui.candidate(),pending=ui.api[method]();
    for(let i=0;i<20&&(!timers.length||phase==='body'&&!reading);i++)await new Promise(done=>setTimeout(done,0));
    assert.ok(timers.length,method+' '+phase);timers.at(-1)();await pending;
    assert.equal(calls,1);assert.equal(ui.api.state.liveWorkflowReleaseLoading,false);
    assert.equal(ui.api.state.liveWorkflowReleasePreflightLoading,false);assert.equal(ui.api.state.liveWorkflowReleaseTargetReviewLoading,false);
    if(method==='publishStagedWorkflow'){
      assert.equal(candidate.targetReview,null);assert.match(ui.api.els.status.textContent,/outcome unknown.*review/i);
    }else assert.match(ui.api.els.status.textContent,/timed out/i);
    const status=ui.api.els.status.textContent;slow.resolve(phase==='fetch'?response({}):{});
    await new Promise(done=>setTimeout(done,0));assert.equal(ui.api.els.status.textContent,status);assert.equal(calls,1);
  }
});

test('a live snapshot refresh retains the current publication pipeline and successful publication still refreshes inventory',async()=>{
  const slow=deferred(),ui=setup(()=>slow.promise);const candidate=await ui.candidate();
  const pending=ui.api.publishStagedWorkflow();ui.live();assert.equal(ui.api.state.liveWorkflowReleaseCandidate,candidate);
  slow.resolve(response({}));await pending;assert.equal(ui.refreshes,1);
  assert.equal(ui.api.state.liveWorkflowReleaseCandidate,null);assert.equal(ui.api.els.status.textContent,'Published');
});

test('publication inventory refresh cannot repopulate a later offline snapshot',async()=>{
  const slow=deferred();let refreshing=false;const ui=setup(async url=>{
    if(url==='/api/v1/workflows'){refreshing=true;return slow.promise;}return response({});
  });await ui.candidate();ui.api.useRealInventory();
  const pending=ui.api.publishStagedWorkflow();
  for(let i=0;i<20&&!refreshing;i++)await new Promise(done=>setTimeout(done,0));assert.equal(refreshing,true);
  ui.offline();slow.resolve(response({window:{returned:0,total:0,truncated:false},workflows:[]}));await pending;
  assert.equal(ui.api.state.liveWorkflowInventory,null);assert.equal(ui.api.els.status.textContent,'Loaded');
});

test('stalled file staging settles, keeps the candidate empty and permits a new file',async()=>{
  const slow=deferred(),timers=[];const clock={setTimeout(fn){timers.push(fn);return timers.length;},clearTimeout(){}};
  const ui=setup(undefined,clock),pending=ui.stage(slow.promise);timers.at(-1)();await pending;
  assert.equal(ui.api.state.liveWorkflowReleaseLoading,false);assert.equal(ui.api.state.liveWorkflowReleaseCandidate,null);
  assert.match(ui.api.els.status.textContent,/staging timed out/i);await ui.stage(raw('workflow_new'));
  slow.resolve(raw('workflow_old'));await new Promise(done=>setTimeout(done,0));
  assert.equal(ui.api.state.liveWorkflowReleaseCandidate.workflowId,'workflow_new');
});

test('unconfirmed publication failures discard the target review and require another read-only review',async()=>{
  for(const kind of ['network','503','invalid','409']){
    let calls=0;const ui=setup(async()=>{calls++;if(kind==='network')throw new Error('private-network');
      if(kind==='503'||kind==='409')return {ok:false,status:Number(kind)};
      return {ok:true,status:200,json:async()=>{throw new Error('private-response');}};});
    const candidate=await ui.candidate();await ui.api.publishStagedWorkflow();
    assert.equal(candidate.targetReview,null);await ui.api.publishStagedWorkflow();assert.equal(calls,1);
    assert.doesNotMatch(ui.api.els.status.textContent,/private-/);
  }
});

test('publication without a reviewed checksum stays disabled and sends nothing',async()=>{
  let calls=0;
  const ui=setup(async()=>{calls++;return response({});}),staged=await ui.candidate();
  for(const digest of [undefined,'not a digest']){
    staged.targetReview={publication_ready:true,candidate_checksum:digest};
    ui.api.renderControls();assert.equal(ui.api.els.publishWorkflow.disabled,true);
    await ui.api.publishStagedWorkflow();assert.equal(calls,0);
  }
});

test('publication confirms only the checksum of the consumed target review',async()=>{
  for(const matches of [false,true]){
    let calls=0;
    const ui=setup(async()=>{calls++;return response({schema_version:'skill2workflow-workflow-release-0.1.0',
      workflow_id:'workflow_old',version:'1.0',status:'published',checksum:(matches?'a':'b').repeat(64)});});
    ui.api.useRealReceipt();
    const staged=await ui.candidate();
    await ui.api.publishStagedWorkflow();
    assert.equal(staged.targetReview,null);
    assert.equal(ui.api.state.liveWorkflowReleaseCandidate,matches?null:staged);
    assert.equal(ui.refreshes,matches?1:0);
    assert.match(ui.api.els.status.textContent,matches?/^Published$/:/outcome unknown.*review/i);
    await ui.api.publishStagedWorkflow();assert.equal(calls,1);
  }
});

test('a confirmed publication followed by a stalled inventory is not labelled as an unknown publication',async()=>{
  const timers=[];let refreshing=false;const clock={setTimeout(fn){timers.push(fn);return timers.length;},clearTimeout(){}};
  const ui=setup(async()=>response({}),clock);await ui.candidate();
  ui.api.setInventory(()=>{refreshing=true;return new Promise(()=>{});});
  const pending=ui.api.publishStagedWorkflow();
  for(let i=0;i<20&&!refreshing;i++)await new Promise(done=>setTimeout(done,0));assert.equal(refreshing,true);
  timers.at(-1)();await pending;
  assert.equal(ui.api.state.liveWorkflowReleaseCandidate,null);assert.equal(ui.api.state.liveWorkflowReleaseLoading,false);
  assert.match(ui.api.els.status.textContent,/published.*reload/i);assert.doesNotMatch(ui.api.els.status.textContent,/outcome unknown/i);
});

test('all release phases remain mutually exclusive and work without native abort support',async()=>{
  const slow=deferred(),timers=[];let calls=0;
  const clock={setTimeout(fn){timers.push(fn);return timers.length;},clearTimeout(){}};
  const ui=setup(()=>{calls++;return slow.promise;},clock);await ui.candidate();ui.context.AbortController=undefined;
  const pending=ui.api.reviewStagedWorkflowTarget();
  await ui.api.preflightStagedWorkflow();await ui.api.publishStagedWorkflow();await ui.stage(raw('workflow_other'));
  assert.equal(calls,1);timers.at(-1)();await pending;
  assert.equal(ui.api.state.liveWorkflowReleaseTargetReviewLoading,false);assert.match(ui.api.els.status.textContent,/timed out/i);
});

test('publication consumes its target review before sending, even if service visibility changes',async()=>{
  const slow=deferred();let calls=0;const ui=setup(()=>{calls++;return slow.promise;});const candidate=await ui.candidate();
  const pending=ui.api.publishStagedWorkflow();assert.equal(candidate.targetReview,null);
  ui.api.state.liveModeConfigured=false;slow.resolve(response({}));await pending;
  ui.api.state.liveModeConfigured=true;await ui.api.publishStagedWorkflow();assert.equal(calls,1);
});

test('an older inventory request cannot release a newer request after snapshot switching',async()=>{
  const old=deferred(),newer=deferred();let calls=0;const ui=setup(()=>++calls===1?old.promise:newer.promise);ui.api.useRealInventory();
  const first=ui.api.originalInventory();ui.offline();ui.live();const second=ui.api.originalInventory();
  old.resolve(response({window:{returned:0,total:0,truncated:false},workflows:[]}));await first;
  assert.equal(ui.api.state.liveWorkflowInventoryLoading,true);
  const inventory={window:{returned:0,total:0,truncated:false},workflows:[],newer:true};newer.resolve(response(inventory));await second;
  assert.equal(ui.api.state.liveWorkflowInventory,inventory);assert.equal(ui.api.state.liveWorkflowInventoryLoading,false);
});

test('an inventory response may update rows but cannot overwrite newer staging feedback',async()=>{
  const slow=deferred(),ui=setup(()=>slow.promise);ui.api.useRealInventory();const pending=ui.api.originalInventory();
  await ui.stage(raw('workflow_new'));const status=ui.api.els.status.textContent;
  slow.resolve(response({window:{returned:0,total:0,truncated:false},workflows:[]}));await pending;
  assert.equal(ui.api.state.liveWorkflowReleaseCandidate.workflowId,'workflow_new');assert.equal(ui.api.els.status.textContent,status);
});

test('the current staged workflow can still complete check, target review and publication in order',async()=>{
  const requests=[];const ui=setup(async url=>{requests.push(url);
    if(url.endsWith('release-preflights'))return response({empty_trigger_ready:true});
    if(url.endsWith('release-target-reviews'))return response({target:{state:'new'},publication_ready:true,candidate_checksum:'a'.repeat(64)});
    return response({});});
  await ui.stage(raw('workflow_current'));const candidate=ui.api.state.liveWorkflowReleaseCandidate;
  await ui.api.preflightStagedWorkflow();assert.equal(candidate.preflight.empty_trigger_ready,true);
  await ui.api.reviewStagedWorkflowTarget();assert.equal(candidate.targetReview.publication_ready,true);
  await ui.api.publishStagedWorkflow();assert.equal(requests.length,3);
  assert.equal(ui.api.state.liveWorkflowReleaseCandidate,null);assert.equal(ui.refreshes,1);
  assert.equal(ui.api.els.status.textContent,'Published');
});
