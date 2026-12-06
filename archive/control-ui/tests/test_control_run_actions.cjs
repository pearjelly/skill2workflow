const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const root = path.resolve(__dirname, '..');
const source = fs.readFileSync(process.env.S2W_CONTROL_MODULE || path.join(root, 'web/control.js'), 'utf8');
const html = fs.readFileSync(process.env.S2W_CONTROL_INDEX || path.join(root, 'web/control.html'), 'utf8');
const deferred = () => {let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});return {promise,resolve,reject};};
function setup(fetcher, clock={setTimeout,clearTimeout}, sessionStorage) {
  const confirmation=[];
  const context=vm.createContext({console,fetch:fetcher,AbortController,setTimeout:clock.setTimeout,clearTimeout:clock.clearTimeout,
    window:{addEventListener(){},sessionStorage,confirm(message){confirmation.push(message);return true;}},document:{}});
  const expose=`window.actionTest={state,els,decideSelectedRun,cancelSelectedRun,reviewUnknownRunAction,triggerLiveWorkflowEmpty,triggerStagedWorkflowInput,publishStagedWorkflow,promoteLiveWorkflow,deprecateLiveWorkflow,reviewLiveScheduleDispatch,renderHumanGateActions,renderRunCancelActions,renderRunActionReview,renderPendingRunActions,reviewNextUnknownRun,setWorkflowEmptyTriggerStatus,
    originalRefresh:loadLiveSnapshot,originalRunDetail:loadLiveRunDetail,loadSnapshot,loadExample,loadSelectedFile,setRefresh(fn){loadLiveSnapshot=fn;},
    stubRender(){render=()=>{};renderTables=()=>{};renderDetail=()=>{};updateRunPageControls=()=>{};updateAuditPageControls=()=>{};updateLiveScheduleControls=()=>{};updateLiveReadinessControls=()=>{};updateLiveWorkflowControls=()=>{};updateWorkflowReleaseControls=()=>{};loadLiveRunDetail=()=>{};},
    stubServiceProbe(){loadServiceProbe=()=>{};},
    stubRunDetail(fn){loadLiveRunDetail=fn;},
    stubProtectedTargets(){
      const workflow={workflow_id:'workflow_a',version:'1.0'};
      liveEmptyTriggerTarget=()=>({workflow});liveEmptyTriggerAttempt=()=>({receipt:null,idempotencyKey:'key'});
      liveInputTriggerTarget=()=>({workflow,candidate:{inputJson:'{}',inputKeys:[]}});liveInputTriggerAttempt=()=>({receipt:null,idempotencyKey:'key'});
      selectedLiveWorkflow=()=>workflow;liveWorkflowPromotionTarget=()=>({expectedCurrentVersion:null});
      liveWorkflowDeprecationTarget=()=>({expectedChecksum:'checksum',expectedAliases:[]});
      selectedLiveSchedule=()=>({schedule_id:'schedule_a'});
      state.liveScheduleDispatchScheduleId='schedule_a';
      updateWorkflowEmptyTriggerControls=()=>{};updateWorkflowInputTriggerControls=()=>{};updateWorkflowReleaseControls=()=>{};
      updateWorkflowPromotionControls=()=>{};updateWorkflowDeprecationControls=()=>{};updateLiveScheduleDispatchReviewControls=()=>{};
      renderDetail=()=>{};
    },
    stubLoads(load,reject){loadSnapshot=load;rejectSnapshot=reject;loadServiceProbe=()=>{};stopAutoRefresh=()=>{};},
    stubSnapshot(fn){loadSnapshot=fn;loadServiceProbe=()=>{};renderSnapshotScope=()=>{};stopAutoRefresh=()=>{};}};`;
  vm.runInContext(source.replace(/\}\)\(\);\s*$/,expose+'\n})();'),context);
  const api=context.window.actionTest;
  for(const key of ['status','runPageStatus','auditPageStatus','humanGateActions','humanGateStatus','approveRun','rejectRun','runCancelActions','runCancelStatus','cancelRun','runActionReview','runActionReviewStatus','reviewRunAction','pendingRunActions','pendingRunActionStatus','reviewPendingRun','workflowEmptyTriggerStatus','workflowInputTriggerStatus','workflowPromotionStatus','workflowDeprecationStatus','scheduleDispatchReviewStatus','scheduleDispatchReviewTarget','scheduleDispatchReviewOutcome'])api.els[key]={};
  api.els.loadOlderRuns={};api.els.loadOlderAudit={};
  api.els.loadLiveSchedules={};api.els.loadLiveReadiness={};
  api.els.schedulePageStatus={};api.els.readinessPageStatus={};
  api.state.snapshot={};api.state.sourceLabel='Live Service Snapshot';
  api.state.selected={kind:'run',value:{run_id:'run_alpha',status:'waiting',current_node:'gate_one',event_count:7}};
  api.state.liveRunDetailId='run_alpha';
  api.state.liveRunDetail={schema_version:'skill2workflow-run-detail-0.1.0',run:{...api.state.selected.value},
    events:[{sequence:7,type:'human_gate_waiting',node_id:'gate_one',has_error:false}],
    window:{max_events:50,total:7,returned:1,truncated:true}};
  api.setRefresh(async()=>{});
  return {api,context,confirmation};
}

test('approval and rejection submit only the displayed waiting-event precondition',async()=>{
  for(const approved of [true,false]){
    const requests=[],ui=setup(async(url,options)=>{requests.push({url,options});return {ok:false,status:409};});
    ui.api.renderHumanGateActions();assert.equal(ui.api.els.approveRun.disabled,false);
    assert.match(ui.api.els.humanGateStatus.textContent,/reviewed.*7/i);
    await ui.api.decideSelectedRun(approved);
    assert.equal(requests.length,1);assert.equal(requests[0].url,'/api/v1/runs/run_alpha/resume');
    assert.deepEqual(JSON.parse(requests[0].options.body),{approved,expected_waiting_sequence:7});
    assert.match(ui.confirmation[0],/reviewed.*7/i);
  }
});

test('decision buttons describe the evidence and recovery status accessibly',()=>{
  for(const id of ['approve-run','reject-run']){
    const tag=html.match(new RegExp('<button\\b[^>]*id="'+id+'"[^>]*>'));
    assert.ok(tag);assert.match(tag[0],/aria-describedby="human-gate-status"/);
  }
});

test('missing, loading, failed and incoherent gate evidence disables decisions without sending',async()=>{
  const changes=[s=>{s.liveRunDetail=null;},s=>{s.liveRunDetailLoading=true;},s=>{s.liveRunDetailError=true;},
    s=>{s.liveRunDetailId='run_other';},s=>{s.snapshotChoicePending=true;},
    s=>{s.liveRunDetail.run.run_id='run_other';},s=>{s.liveRunDetail.run.status='completed';},
    s=>{s.liveRunDetail.run.current_node='gate_two';},s=>{s.liveRunDetail.run.event_count=8;},
    s=>{s.liveRunDetail.window.total=8;},s=>{s.liveRunDetail.events=[];s.liveRunDetail.window.returned=0;},
    s=>{s.liveRunDetail.events[0].node_id='gate_two';},
    s=>{s.liveRunDetail.events[0].type='human_gate_resumed';}];
  for(const change of changes){
    let calls=0;const ui=setup(async()=>{calls++;});change(ui.api.state);ui.api.renderHumanGateActions();
    assert.equal(ui.api.els.approveRun.disabled,true);assert.equal(ui.api.els.rejectRun.disabled,true);
    assert.match(ui.api.els.humanGateStatus.textContent,/evidence|Load Live/i);
    await ui.api.decideSelectedRun(true);await ui.api.decideSelectedRun(false);
    assert.equal(calls,0);assert.equal(ui.confirmation.length,0);assert.equal(ui.api.state.liveRunActionUnknown.size,0);
  }
});

test('guard ordinals reject nonintegers, duplicates, out-of-order and noncontiguous event tails',async()=>{
  for(const value of [true,0,-1,1.5,'7',1000000001,Number.MAX_SAFE_INTEGER]){
    const ui=setup(async()=>{assert.fail('invalid sequence sent');});
    ui.api.state.liveRunDetail.events[0].sequence=value;
    ui.api.renderHumanGateActions();assert.equal(ui.api.els.approveRun.disabled,true);
    await ui.api.decideSelectedRun(true);assert.equal(ui.confirmation.length,0);
  }
  for(const sequences of [[7,7],[7,6],[5,7]]){
    const ui=setup(async()=>{assert.fail('ambiguous evidence sent');});
    const detail=ui.api.state.liveRunDetail;
    detail.events=sequences.map(sequence=>({sequence,type:'human_gate_waiting',node_id:'gate_one',has_error:false}));
    detail.window.returned=2;await ui.api.decideSelectedRun(true);assert.equal(ui.confirmation.length,0);
  }
});

test('changing the viewed gate or selection during confirmation never sends a retargeted decision',async()=>{
  for(const change of [s=>{s.selected={kind:'run',value:{run_id:'run_beta',status:'waiting'}};},
    s=>{s.liveRunDetail={...s.liveRunDetail};},s=>{s.snapshot={};},
    s=>{s.liveRunDetail.events[0].sequence=8;s.liveRunDetail.window.total=8;
      s.liveRunDetail.run.event_count=8;s.selected.value.event_count=8;}]){
    let calls=0;const ui=setup(async()=>{calls++;});
    ui.context.window.confirm=()=>{change(ui.api.state);return true;};
    await ui.api.decideSelectedRun(true);assert.equal(calls,0);assert.equal(ui.api.state.liveRunActionUnknown.size,0);
  }
});

test('a guarded refusal never downgrades or retries and keeps outcome review protection',async()=>{
  const bodies=[],ui=setup(async(_url,options)=>{bodies.push(JSON.parse(options.body));return {ok:false,status:400};});
  await ui.api.decideSelectedRun(true);await ui.api.decideSelectedRun(true);
  assert.deepEqual(bodies,[{approved:true,expected_waiting_sequence:7}]);
  assert.equal(ui.api.state.liveRunActionUnknown.has('run_alpha'),true);
  assert.match(ui.api.els.status.textContent,/guarded.*refused.*compatibility/i);
  assert.doesNotMatch(ui.api.els.status.textContent,/private-/);
});

test('empty-trigger status is available during normal snapshot rendering',()=>{
  const ui=setup(async()=>{});ui.api.setWorkflowEmptyTriggerStatus('Check input first.','is-invalid');
  assert.equal(ui.api.els.workflowEmptyTriggerStatus.textContent,'Check input first.');
  assert.equal(ui.api.els.workflowEmptyTriggerStatus.className,'is-invalid');
  ui.api.setWorkflowEmptyTriggerStatus('Ready','');assert.equal(ui.api.els.workflowEmptyTriggerStatus.className,'');
});

test('operator action status is announced without interrupting the current task',()=>{
  const tag=html.match(/<div\b[^>]*id="status-pill"[^>]*>/);
  assert.ok(tag);assert.match(tag[0],/role="status"/);assert.match(tag[0],/aria-live="polite"/);
  assert.match(tag[0],/aria-atomic="true"/);
});

test('newer snapshot selections own the result across file and example loads',async()=>{
  for(const stale of ['file-success','file-error','example-success','example-error']){
    const slow=deferred();const applied=[],rejected=[];
    const ui=setup(()=>slow.promise);ui.api.stubLoads((snapshot,label)=>applied.push([snapshot,label]),label=>rejected.push(label));
    const pending=stale.startsWith('file')
      ?ui.api.loadSelectedFile({target:{files:[{name:'old.json',text:()=>slow.promise}]}})
      :ui.api.loadExample();
    await ui.api.loadSelectedFile({target:{files:[{name:'new.json',text:async()=>'{"new":true}'}]}});
    if(stale.endsWith('error'))slow.reject(new Error('private-error'));
    else if(stale.startsWith('file'))slow.resolve('{"old":true}');
    else slow.resolve({ok:true,json:async()=>({old:true})});
    await pending;
    assert.equal(applied.length,1,stale);assert.equal(applied[0][1],'new.json');
    assert.equal(applied[0][0].new,true);assert.deepEqual(rejected,[]);
  }
});

test('example response body cannot replace a newer snapshot selection',async()=>{
  const body=deferred(),applied=[];let reading=false;
  const ui=setup(async()=>({ok:true,json:()=>{reading=true;return body.promise;}}));
  ui.api.stubLoads((_snapshot,label)=>applied.push(label),()=>{});
  const older=ui.api.loadExample();
  for(let i=0;i<20&&!reading;i++)await new Promise(done=>setTimeout(done,0));assert.equal(reading,true);
  await ui.api.loadSelectedFile({target:{files:[{name:'new.json',text:async()=>'{}'}]}});
  body.resolve({old:true});await older;assert.deepEqual(applied,['new.json']);
});

test('stalled example and file reads time out without replacing the current snapshot',async()=>{
  for(const phase of ['example-fetch','example-body','file']){
    const slow=deferred(),applied=[],rejected=[];let fire,reading=false,signal;
    const clock={setTimeout(fn,ms){assert.equal(ms,60000);fire=fn;return 1;},clearTimeout(){}};
    const ui=setup(async(_url,options)=>{signal=options.signal;return phase==='example-fetch'?slow.promise:
      {ok:true,json:()=>{reading=true;return slow.promise;}};},clock);
    ui.api.stubLoads((_snapshot,label)=>applied.push(label),label=>rejected.push(label));
    const original=ui.api.state.snapshot;
    const pending=phase==='file'?ui.api.loadSelectedFile({target:{files:[{name:'slow.json',text:()=>slow.promise}]}}):ui.api.loadExample();
    for(let i=0;i<20&&(!fire||phase==='example-body'&&!reading);i++)await new Promise(done=>setTimeout(done,0));
    assert.ok(fire);if(phase==='example-body')assert.equal(reading,true);fire();await pending;
    if(phase!=='file')assert.equal(signal.aborted,true);
    assert.equal(ui.api.state.snapshot,original);assert.equal(ui.api.state.snapshotChoicePending,false);
    assert.match(ui.api.els.status.textContent,/timed out/i);assert.deepEqual(rejected,[]);
    slow.resolve(phase==='example-fetch'?{ok:true,json:async()=>({late:true})}:phase==='file'?'{"late":true}':{late:true});
    await new Promise(done=>setTimeout(done,0));assert.deepEqual(applied,[]);
  }
});

test('an obsolete read timeout cannot replace the result of a newer selection',async()=>{
  const slow=deferred(),timers=[];const applied=[];
  const clock={setTimeout(fn){timers.push(fn);return timers.length;},clearTimeout(){}};
  const ui=setup(()=>slow.promise,clock);ui.context.AbortController=undefined;
  ui.api.stubLoads((_snapshot,label)=>{applied.push(label);ui.api.els.status.textContent='Loaded newer';},()=>{});
  const old=ui.api.loadExample();
  await ui.api.loadSelectedFile({target:{files:[{name:'new.json',text:async()=>'{}'}]}});
  timers[0]();await old;
  assert.deepEqual(applied,['new.json']);assert.equal(ui.api.els.status.textContent,'Loaded newer');
  assert.equal(ui.api.state.snapshotChoicePending,false);
});

test('pending file selection fences live refresh, and a newer live selection fences the file',async()=>{
  for(const order of ['file-after-live','live-after-file']){
    const slow=deferred(),applied=[];let liveCalls=0;
    const valid=JSON.parse(fs.readFileSync(path.join(root,'examples/control-plane-snapshot.json'),'utf8'));
    const ui=setup(async()=>{liveCalls++;return order==='file-after-live'?slow.promise:{ok:true,status:200,json:async()=>valid};});
    ui.api.stubLoads((snapshot,label)=>applied.push([snapshot,label]),()=>{});
    if(order==='file-after-live'){
      const live=ui.api.originalRefresh();
      await ui.api.loadSelectedFile({target:{files:[{name:'new.json',text:async()=>'{"new":true}'}]}});
      slow.resolve({ok:true,status:200,json:async()=>valid});await live;
      assert.equal(applied.length,1);assert.equal(applied[0][1],'new.json');
    }else{
      const file=ui.api.loadSelectedFile({target:{files:[{name:'old.json',text:()=>slow.promise}]}});
      await ui.api.originalRefresh({background:true});assert.equal(liveCalls,0);
      await ui.api.originalRefresh();slow.resolve('{"old":true}');await file;
      assert.equal(applied.length,1);assert.equal(applied[0][1],'Live Service Snapshot');
    }
  }
});

test('a newer manual live request owns loading state and the resulting snapshot',async()=>{
  const old=deferred(),newer=deferred(),applied=[];let calls=0;
  const ui=setup(()=>++calls===1?old.promise:newer.promise);ui.api.stubLoads((snapshot,label)=>applied.push(label),()=>{});
  const first=ui.api.originalRefresh();const second=ui.api.originalRefresh();
  old.reject(new Error('private-old-error'));await first;
  assert.equal(ui.api.state.liveLoading,true);assert.equal(ui.api.state.snapshotChoicePending,true);
  const valid=JSON.parse(fs.readFileSync(path.join(root,'examples/control-plane-snapshot.json'),'utf8'));
  newer.resolve({ok:true,status:200,json:async()=>valid});await second;
  assert.deepEqual(applied,['Live Service Snapshot']);assert.equal(ui.api.state.liveLoading,false);
  assert.equal(ui.api.state.snapshotChoicePending,false);
});

test('a pending manual live selection blocks decisions until evidence can be reviewed',async()=>{
  const snapshot=deferred();let posts=0;const ui=setup(async url=>{
    if(url.includes('control-snapshot'))return snapshot.promise;
    posts++;return {ok:true,status:200,json:async()=>({run_id:'run_alpha',approved:true,status:'running'})};});
  ui.api.stubLoads(()=>{},()=>{});ui.api.setRefresh(ui.api.originalRefresh);
  const pending=ui.api.originalRefresh();assert.equal(ui.api.els.approveRun.disabled,true);
  await ui.api.decideSelectedRun(true);
  snapshot.resolve({ok:true,status:200,json:async()=>({})});await pending;
  assert.equal(posts,0);assert.equal(ui.api.state.liveRunActionUnknown.size,0);
  assert.equal(ui.api.state.liveLoading,false);assert.equal(ui.api.state.snapshotChoicePending,false);
});

test('the control console bootstraps and renders the real example snapshot',async()=>{
  class Element {
    constructor(){this.children=[];this.dataset={};this.textContent='';this.value='';this.classList={add(){},remove(){},toggle(){}};}
    addEventListener(){} setAttribute(){} appendChild(child){this.children.push(child);} replaceChildren(...children){this.children=children;}
  }
  const elements=new Map();let init;
  const example=JSON.parse(fs.readFileSync(path.join(root,'examples/control-plane-snapshot.json'),'utf8'));
  const context=vm.createContext({console,AbortController,setTimeout,clearTimeout,
    window:{addEventListener(name,callback){if(name==='DOMContentLoaded')init=callback;}},
    document:{getElementById(id){if(!elements.has(id))elements.set(id,new Element());return elements.get(id);},
      querySelectorAll(){return [];},addEventListener(){},createElement(){return new Element();}},
    fetch:async url=>url.includes('service-probe')?{ok:false,status:404}:{ok:true,status:200,json:async()=>example}});
  vm.runInContext(source,context);assert.ok(init);init();
  for(let i=0;i<20&&elements.get('status-pill').textContent!=='Loaded';i++)await new Promise(done=>setTimeout(done,0));
  assert.equal(elements.get('status-pill').textContent,'Loaded');assert.equal(elements.get('metric-runs').textContent,'2');
  assert.match(elements.get('snapshot-scope-title').textContent,/Complete offline snapshot/);
});

test('saved unconfirmed actions are visible before a slow example snapshot finishes loading',async()=>{
  class Element {
    constructor(){this.children=[];this.dataset={};this.textContent='';this.value='';this.classList={add(){},remove(){},toggle(){}};}
    addEventListener(){} setAttribute(){} appendChild(child){this.children.push(child);} replaceChildren(...children){this.children=children;}
  }
  const elements=new Map(),slow=deferred();let init;const storage=sessionStore();
  storage.setItem('skill2workflow.control.unknownActions.v1',JSON.stringify(['run_old']));
  const example=JSON.parse(fs.readFileSync(path.join(root,'examples/control-plane-snapshot.json'),'utf8'));
  const context=vm.createContext({console,AbortController,setTimeout,clearTimeout,
    window:{sessionStorage:storage,addEventListener(name,callback){if(name==='DOMContentLoaded')init=callback;}},
    document:{getElementById(id){if(!elements.has(id))elements.set(id,new Element());return elements.get(id);},
      querySelectorAll(){return [];},addEventListener(){},createElement(){return new Element();}},
    fetch:url=>url.includes('service-probe')?Promise.resolve({ok:false,status:404}):slow.promise});
  vm.runInContext(source,context);init();
  const visible=elements.get('pending-run-actions').hidden;
  const status=elements.get('pending-run-action-status').textContent;
  slow.resolve({ok:true,status:200,json:async()=>example});
  for(let i=0;i<20&&elements.get('status-pill').textContent!=='Loaded';i++)await new Promise(done=>setTimeout(done,0));
  assert.equal(visible,false);assert.match(status,/1.*unconfirmed.*load live/i);
});

test('unknown run action outcomes remain fenced across refresh until explicit reviewed acknowledgement',async()=>{
  assert.match(html,/id="review-run-action"/);
  for(const action of ['approve','reject','cancel'])for(const failure of ['network','spoofed-conflict','503','invalid','body']){
    let calls=0;const ui=setup(async()=>{calls++;if(failure==='network')throw new Error('private-network-canary');
      if(failure==='spoofed-conflict')throw new Error('run action target changed');
      if(failure==='503')return {ok:false,status:503};
      return {ok:true,status:200,json:async()=>{if(failure==='body')throw new Error('private-body-canary');return {run_id:'wrong'};}};});
    if(action==='cancel')await ui.api.cancelSelectedRun();else await ui.api.decideSelectedRun(action==='approve');
    assert.equal(calls,1);assert.equal(ui.api.state.liveRunActionUnknown.has('run_alpha'),true,action+' '+failure);
    assert.equal(ui.api.els.approveRun.disabled,true);assert.equal(ui.api.els.rejectRun.disabled,true);assert.equal(ui.api.els.cancelRun.disabled,true);
    assert.match(ui.api.els.runActionReviewStatus.textContent,/unknown.*review/i);assert.doesNotMatch(ui.api.els.runActionReviewStatus.textContent,/private-/i);
    ui.api.state.liveRunActionConflict=false;ui.api.renderHumanGateActions();ui.api.renderRunCancelActions();
    await ui.api.decideSelectedRun(true);await ui.api.cancelSelectedRun();assert.equal(calls,1);
    ui.api.reviewUnknownRunAction();assert.equal(ui.api.state.liveRunActionUnknown.has('run_alpha'),false);
    assert.match(ui.confirmation.at(-1),/review.*outcome|outcome.*review/i);assert.equal(calls,1);
  }
});

function sessionStore() {
  const entries=new Map();
  return {getItem(key){return entries.has(key)?entries.get(key):null;},setItem(key,value){entries.set(key,value);},entries};
}

test('unconfirmed action is recorded before sending and survives a tab reload until reviewed',async()=>{
  const storage=sessionStore(),slow=deferred();
  const first=setup(()=>slow.promise,{setTimeout,clearTimeout},storage);
  const pending=first.api.decideSelectedRun(true);
  assert.deepEqual(JSON.parse([...storage.entries.values()][0]),['run_alpha']);
  const reloaded=setup(async()=>{throw new Error('no repeat');},{setTimeout,clearTimeout},storage);
  reloaded.api.renderHumanGateActions();reloaded.api.renderRunCancelActions();
  assert.equal(reloaded.api.state.liveRunActionUnknown.has('run_alpha'),true);
  assert.equal(reloaded.api.els.approveRun.disabled,true);assert.equal(reloaded.api.els.cancelRun.disabled,true);
  assert.match(reloaded.api.els.runActionReviewStatus.textContent,/reload/i);
  slow.reject(new Error('unavailable'));await pending;
  reloaded.api.state.selected.value.status='completed';reloaded.api.renderRunActionReview();
  assert.equal(reloaded.api.els.runActionReview.hidden,false);
  reloaded.api.reviewUnknownRunAction();assert.equal(reloaded.api.state.liveRunActionUnknown.size,0);
  const afterReview=setup(async()=>{}, {setTimeout,clearTimeout},storage);
  assert.equal(afterReview.api.state.liveRunActionUnknown.size,0);
});

test('persisted unknown actions remain discoverable and reviewable outside the bounded run list',async()=>{
  const storage=sessionStore();storage.setItem('skill2workflow.control.unknownActions.v1',JSON.stringify(['run_old','run_next']));
  const ui=setup(async()=>{}, {setTimeout,clearTimeout},storage);let requested=[];
  ui.api.stubRender();ui.api.stubRunDetail(id=>requested.push(id));ui.api.state.selected=null;
  ui.api.renderPendingRunActions();assert.equal(ui.api.els.pendingRunActions.hidden,false);
  assert.match(ui.api.els.pendingRunActionStatus.textContent,/2.*unconfirmed/i);
  assert.equal(ui.api.els.reviewPendingRun.disabled,false);
  ui.api.reviewNextUnknownRun();assert.equal(ui.api.state.selected.value.run_id,'run_old');
  assert.equal(ui.api.state.selected.value.status,'unknown');assert.deepEqual(requested,['run_old']);
  ui.api.renderHumanGateActions();ui.api.renderRunCancelActions();assert.equal(ui.api.els.approveRun.disabled,true);
  assert.equal(ui.api.els.cancelRun.disabled,true);ui.api.reviewUnknownRunAction();
  assert.match(ui.api.els.pendingRunActionStatus.textContent,/1.*unconfirmed/i);
  ui.api.reviewNextUnknownRun();assert.deepEqual(requested,['run_old','run_next']);
  ui.api.reviewUnknownRunAction();assert.equal(ui.api.els.pendingRunActions.hidden,true);
});

test('uncertain action entry is read-only, guarded while offline or actions are in flight, and supports older HTML',()=>{
  const ui=setup(async()=>{});ui.api.state.liveRunActionUnknown.add('run_old');ui.api.stubRender();
  let requests=0;ui.api.stubRunDetail(()=>requests++);
  for(const source of ['Example Snapshot','Offline snapshot']){
    ui.api.state.sourceLabel=source;ui.api.renderPendingRunActions();
    assert.equal(ui.api.els.pendingRunActions.hidden,false);assert.equal(ui.api.els.reviewPendingRun.disabled,true);
    assert.match(ui.api.els.pendingRunActionStatus.textContent,/load live/i);ui.api.reviewNextUnknownRun();
  }
  ui.api.state.sourceLabel='Live Service Snapshot';ui.api.state.humanGateLoading=true;ui.api.renderPendingRunActions();
  assert.equal(ui.api.els.reviewPendingRun.disabled,true);ui.api.reviewNextUnknownRun();assert.equal(requests,0);
  ui.api.els.pendingRunActions=null;ui.api.els.pendingRunActionStatus=null;ui.api.els.reviewPendingRun=null;
  assert.doesNotThrow(()=>ui.api.renderPendingRunActions());
});

test('review entry uses only the fixed redacted run-detail route and never submits an action',async()=>{
  const requests=[];const detail={schema_version:'skill2workflow-run-detail-0.1.0',run:{run_id:'run_old'},events:[],
    window:{max_events:50,total:0,returned:0,truncated:false}};
  const ui=setup(async(url,options)=>{requests.push({url,options});return {ok:true,json:async()=>detail};});
  ui.api.stubRender();ui.api.stubRunDetail(ui.api.originalRunDetail);ui.api.state.liveRunActionUnknown.add('run_old');
  ui.api.reviewNextUnknownRun();
  for(let i=0;i<20&&ui.api.state.liveRunDetailLoading;i++)await new Promise(done=>setTimeout(done,0));
  assert.equal(requests.length,1);assert.match(requests[0].url,/\/api\/v1\/runs\/run_old$/);
  assert.equal(requests[0].options.method,undefined);assert.equal(ui.api.state.liveRunDetail,detail);
  assert.equal(ui.api.state.liveRunActionUnknown.has('run_old'),true);
});

test('run detail timeout allows retry and a late same-run response cannot replace the newer result',async()=>{
  const old=deferred(),timers=[];let calls=0;
  const clock={setTimeout(fn){timers.push(fn);return timers.length;},clearTimeout(){}};
  const detail={schema_version:'skill2workflow-run-detail-0.1.0',run:{run_id:'run_alpha'},events:[],
    window:{max_events:50,total:0,returned:0,truncated:false}};
  const ui=setup(()=>++calls===1?old.promise:Promise.resolve({ok:true,json:async()=>detail}),clock);ui.api.stubRender();
  const first=ui.api.originalRunDetail('run_alpha');timers[0]();await first;
  assert.equal(ui.api.state.liveRunDetailLoading,false);assert.equal(ui.api.state.liveRunDetailError,true);
  await ui.api.originalRunDetail('run_alpha');assert.equal(ui.api.state.liveRunDetailError,false);
  assert.equal(ui.api.state.liveRunDetail,detail);
  old.resolve({ok:true,json:async()=>({...detail,old:true})});await new Promise(done=>setTimeout(done,0));
  assert.equal(ui.api.state.liveRunDetail,detail);
});

test('overlapping detail requests for the same run retain the newer result',async()=>{
  const old=deferred(),newer=deferred();let calls=0;
  const detail={schema_version:'skill2workflow-run-detail-0.1.0',run:{run_id:'run_alpha'},events:[],
    window:{max_events:50,total:0,returned:0,truncated:false}};
  const ui=setup(()=>++calls===1?old.promise:newer.promise);ui.api.stubRender();
  const first=ui.api.originalRunDetail('run_alpha'),second=ui.api.originalRunDetail('run_alpha');
  newer.resolve({ok:true,json:async()=>detail});await second;
  old.resolve({ok:true,json:async()=>({...detail,old:true})});await first;
  assert.equal(ui.api.state.liveRunDetail,detail);assert.equal(ui.api.state.liveRunDetailLoading,false);
});

test('confirmed or explicitly conflicting run actions clear the persisted pending marker',async()=>{
  for(const action of ['approve','cancel'])for(const conflict of [false,true]){
    const storage=sessionStore();
    const ui=setup(async()=>conflict?{ok:false,status:409}:{ok:true,status:200,json:async()=>action==='approve'
      ?{run_id:'run_alpha',approved:true,status:'running'}:{run_id:'run_alpha',status:'cancelled'}}, {setTimeout,clearTimeout},storage);
    if(action==='approve')await ui.api.decideSelectedRun(true);else await ui.api.cancelSelectedRun();
    const reloaded=setup(async()=>{}, {setTimeout,clearTimeout},storage);
    assert.equal(reloaded.api.state.liveRunActionUnknown.size,0,action+' '+conflict);
  }
});

test('unavailable or corrupt session storage falls back to a clearly disclosed in-memory warning',async()=>{
  for(const storage of [undefined,{getItem(){throw new Error('private');},setItem(){throw new Error('private');}},
    {getItem(){return '{bad';},setItem(){throw new Error('private');}},
    {getItem(){return JSON.stringify(['run_alpha','private-canary']);},setItem(){throw new Error('private');}},
    {getItem(){return 'x'.repeat(131073);},setItem(){throw new Error('private');}},
    {getItem(){return null;},setItem(){throw new Error('private');}}]){
    const ui=setup(async()=>{throw new Error('unavailable');},{setTimeout,clearTimeout},storage);
    ui.api.renderHumanGateActions();ui.api.renderRunCancelActions();
    if(!ui.api.state.liveRunActionStorageAvailable)assert.match(ui.api.els.runCancelStatus.textContent,/lost on reload/i);
    await ui.api.cancelSelectedRun();assert.equal(ui.api.state.liveRunActionUnknown.has('run_alpha'),true);
    assert.match(ui.api.els.runActionReviewStatus.textContent,/lost on reload/i);
    assert.doesNotMatch(ui.api.els.runActionReviewStatus.textContent,/private/);
  }
});

test('run actions time out as unknown and cannot be repeated automatically',async()=>{
  for(const action of ['approve','cancel'])for(const phase of ['fetch','body']){
    let fire,signal,cleared=false,calls=0,reading=false;const slow=deferred();
    const clock={setTimeout(fn,ms){assert.equal(ms,60000);fire=fn;return 1;},clearTimeout(){cleared=true;}};
    const ui=setup(async(_url,options)=>{calls++;signal=options.signal;return phase==='fetch'?slow.promise:{ok:true,status:200,json:()=>{reading=true;return slow.promise;}};},clock);
    const pending=action==='approve'?ui.api.decideSelectedRun(true):ui.api.cancelSelectedRun();
    for(let i=0;i<30&&(!fire||phase==='body'&&!reading);i++)await new Promise(done=>setTimeout(done,0));assert.ok(fire);if(phase==='body')assert.equal(reading,true);fire();await pending;
    assert.equal(signal.aborted,true);assert.equal(cleared,true);assert.equal(calls,1);
    assert.equal(ui.api.state.liveRunActionUnknown.has('run_alpha'),true);assert.match(ui.api.els.status.textContent,/unknown/i);
    if(phase==='fetch')slow.resolve({ok:true,json:async()=>({run_id:'run_alpha',approved:true,status:'completed'})});
    else slow.resolve({run_id:'run_alpha',approved:true,status:'completed'});
    await new Promise(done=>setTimeout(done,0));assert.equal(calls,1);assert.equal(ui.api.state.liveRunActionUnknown.has('run_alpha'),true);
  }
});

test('explicit conflict keeps the established reload path and does not invent an unknown outcome',async()=>{
  for(const action of ['approve','cancel']){
    const ui=setup(async()=>({ok:false,status:409}));
    if(action==='approve')await ui.api.decideSelectedRun(true);else await ui.api.cancelSelectedRun();
    assert.equal(ui.api.state.liveRunActionConflict,true);assert.equal(ui.api.state.liveRunActionUnknown.size,0);
    assert.match(ui.api.els.humanGateStatus.textContent,/Load Live/i);assert.equal(ui.api.els.runActionReview.hidden,true);
  }
});

test('acknowledgement requires an explicit confirmation and cannot clear another run',async()=>{
  const ui=setup(async()=>{throw new Error('unavailable');});await ui.api.decideSelectedRun(true);
  ui.context.window.confirm=()=>false;ui.api.reviewUnknownRunAction();assert.equal(ui.api.state.liveRunActionUnknown.has('run_alpha'),true);
  ui.api.state.selected={kind:'run',value:{run_id:'run_beta',status:'waiting'}};
  ui.context.window.confirm=()=>true;ui.api.reviewUnknownRunAction();assert.equal(ui.api.state.liveRunActionUnknown.has('run_alpha'),true);
});

test('a genuine new live snapshot does not clear an uncertain action without acknowledgement',async()=>{
  const ui=setup(async()=>{throw new Error('unavailable');});await ui.api.decideSelectedRun(true);
  const snapshot=JSON.parse(fs.readFileSync(path.join(root,'examples/control-plane-snapshot.json'),'utf8'));
  snapshot.runs[0].run_id='run_alpha';snapshot.runs[0].status='waiting';ui.api.stubRender();
  ui.api.loadSnapshot(snapshot,'Live Service Snapshot');ui.api.renderHumanGateActions();ui.api.renderRunCancelActions();
  assert.equal(ui.api.state.liveRunActionUnknown.has('run_alpha'),true);assert.equal(ui.api.els.approveRun.disabled,true);
  assert.equal(ui.api.els.cancelRun.disabled,true);assert.equal(ui.api.els.runActionReview.hidden,false);
});

test('older control shells without the review panel still fail closed',async()=>{
  const ui=setup(async()=>{throw new Error('unavailable');});
  ui.api.els.runActionReview=null;ui.api.els.runActionReviewStatus=null;ui.api.els.reviewRunAction=null;
  await ui.api.cancelSelectedRun();assert.equal(ui.api.state.liveRunActionUnknown.has('run_alpha'),true);
  assert.equal(ui.api.els.approveRun.disabled,true);assert.equal(ui.api.els.cancelRun.disabled,true);
  assert.match(ui.api.els.runCancelStatus.textContent,/unknown.*review/i);
});

test('in-flight run actions fence both controls even when the selection changes',async()=>{
  const slow=deferred();let calls=0;const ui=setup(()=>{calls++;return slow.promise;});
  const pending=ui.api.cancelSelectedRun();ui.api.state.selected={kind:'run',value:{run_id:'run_beta',status:'waiting'}};
  ui.api.renderHumanGateActions();ui.api.renderRunCancelActions();
  assert.equal(ui.api.els.approveRun.disabled,true);assert.equal(ui.api.els.cancelRun.disabled,true);
  await ui.api.decideSelectedRun(true);await ui.api.cancelSelectedRun();assert.equal(calls,1);
  slow.reject(new Error('unavailable'));await pending;assert.equal(ui.api.state.liveRunActionUnknown.has('run_alpha'),true);
  assert.equal(ui.api.state.liveRunActionUnknown.has('run_beta'),false);
});

test('approval, rejection and cancellation never submit when confirmation is unavailable or fails',async()=>{
  for(const action of ['approve','reject','cancel'])for(const failure of ['missing','throws','declined','not-boolean']){
    let calls=0;const ui=setup(async()=>{calls++;return {ok:true};});
    ui.context.window.confirm=failure==='missing'?undefined:failure==='throws'?()=>{throw new Error('private-confirm-error');}:()=>failure==='not-boolean'?'yes':false;
    if(action==='cancel')await ui.api.cancelSelectedRun();else await ui.api.decideSelectedRun(action==='approve');
    assert.equal(calls,0,action+' '+failure);assert.equal(ui.api.state.liveRunActionUnknown.size,0);
    assert.equal(ui.api.state.humanGateLoading,false);assert.equal(ui.api.state.runCancelLoading,false);
    if(failure==='missing'||failure==='throws')assert.match(ui.api.els.status.textContent,/confirmation.*unavailable/i);
    assert.doesNotMatch(ui.api.els.status.textContent || '',/private-confirm-error/);
  }
});

test('all protected workflow and schedule actions refuse to submit without working confirmation',async()=>{
  const methods=['triggerLiveWorkflowEmpty','triggerStagedWorkflowInput','publishStagedWorkflow',
    'promoteLiveWorkflow','deprecateLiveWorkflow','reviewLiveScheduleDispatch'];
  for(const method of methods)for(const failure of ['missing','throws','declined']){
    let calls=0,confirmCalls=0;const ui=setup(async()=>{calls++;return {ok:false,status:503};});ui.api.stubProtectedTargets();
    ui.api.state.liveModeConfigured=true;
    ui.api.state.liveWorkflowReleaseCandidate={preflight:{},targetReview:{publication_ready:true,candidate_checksum:'a'.repeat(64)},workflowId:'workflow_a',version:'1.0',body:'{"workflow":{}}'};
    ui.api.state.liveScheduleDispatchRows=[{dispatch_id:'dispatch_a',schedule_id:'schedule_a',status:'uncertain',completed_at:'2026-01-01T00:00:00Z'}];
    ui.api.els.scheduleDispatchReviewTarget.value='dispatch_a';ui.api.els.scheduleDispatchReviewOutcome.value='effect_confirmed';
    ui.context.window.confirm=failure==='missing'?undefined:()=>{confirmCalls++;if(failure==='throws')throw new Error('private-confirm-error');return false;};
    await ui.api[method]();
    assert.equal(calls,0,method+' '+failure);
    if(failure!=='missing')assert.equal(confirmCalls,1,method+' '+failure);
    if(failure!=='declined')assert.match(ui.api.els.status.textContent,/confirmation.*unavailable/i,method+' '+failure);
    assert.doesNotMatch(ui.api.els.status.textContent || '',/private-confirm-error/);
  }
});

test('protected workflow and schedule actions still submit once after explicit confirmation',async()=>{
  const methods=['triggerLiveWorkflowEmpty','triggerStagedWorkflowInput','publishStagedWorkflow',
    'promoteLiveWorkflow','deprecateLiveWorkflow','reviewLiveScheduleDispatch'];
  for(const method of methods){
    const requests=[];const ui=setup(async(url,options)=>{requests.push({url,options});return {ok:false,status:503};});ui.api.stubProtectedTargets();
    ui.api.state.liveModeConfigured=true;
    ui.api.state.liveWorkflowReleaseCandidate={preflight:{},targetReview:{publication_ready:true,candidate_checksum:'a'.repeat(64)},workflowId:'workflow_a',version:'1.0',body:'{"workflow":{}}'};
    ui.api.state.liveScheduleDispatchRows=[{dispatch_id:'dispatch_a',schedule_id:'schedule_a',status:'uncertain',completed_at:'2026-01-01T00:00:00Z'}];
    ui.api.els.scheduleDispatchReviewTarget.value='dispatch_a';ui.api.els.scheduleDispatchReviewOutcome.value='effect_confirmed';
    await ui.api[method]();
    assert.equal(ui.confirmation.length,1,method);assert.equal(requests.length,1,method);
    assert.equal(requests[0].options.method,'POST',method);
  }
});

test('review acknowledgement remains blocked if confirmation is unavailable or throws',async()=>{
  for(const failure of ['missing','throws']){
    const ui=setup(async()=>{throw new Error('unavailable');});await ui.api.decideSelectedRun(true);
    ui.context.window.confirm=failure==='missing'?undefined:()=>{throw new Error('private-confirm-error');};
    assert.doesNotThrow(()=>ui.api.reviewUnknownRunAction());
    assert.equal(ui.api.state.liveRunActionUnknown.has('run_alpha'),true);
    assert.match(ui.api.els.status.textContent,/confirmation.*unavailable/i);
    assert.doesNotMatch(ui.api.els.status.textContent,/private-confirm-error/);
  }
});

test('a completed action cannot reload live data over a subsequently chosen offline snapshot',async()=>{
  for(const action of ['approve','cancel']){
    const slow=deferred();let refreshes=0;const ui=setup(()=>slow.promise);ui.api.setRefresh(async()=>{refreshes++;});
    const pending=action==='approve'?ui.api.decideSelectedRun(true):ui.api.cancelSelectedRun();
    ui.api.state.sourceLabel='Offline snapshot';ui.api.els.status.textContent='Offline loaded';
    slow.resolve({ok:true,status:200,json:async()=>action==='approve'
      ?{run_id:'run_alpha',approved:true,status:'running'}:{run_id:'run_alpha',status:'cancelled'}});
    await pending;assert.equal(refreshes,0);assert.equal(ui.api.state.sourceLabel,'Offline snapshot');
    assert.equal(ui.api.els.status.textContent,'Offline loaded');
  }
});

test('confirmed action followed by a stalled refresh is not misreported as an unknown action',async()=>{
  let fire;const clock={setTimeout(fn){fire=fn;return 1;},clearTimeout(){}};
  const ui=setup(async()=>({ok:true,status:200,json:async()=>({run_id:'run_alpha',approved:true,status:'running'})}),clock);
  let refreshing=false;ui.api.setRefresh(()=>{refreshing=true;return new Promise(()=>{});});
  const pending=ui.api.decideSelectedRun(true);for(let i=0;i<30&&!refreshing;i++)await new Promise(done=>setTimeout(done,0));
  assert.equal(refreshing,true);fire();await pending;assert.equal(ui.api.state.liveRunActionUnknown.size,0);
  assert.equal(ui.api.state.liveRunActionConflict,true);assert.match(ui.api.els.status.textContent,/action recorded.*reload/i);
  assert.equal(ui.api.els.approveRun.disabled,true);
});

test('confirmed actions distinguish failed or already-running refreshes from an unknown outcome',async()=>{
  for(const action of ['approve','cancel'])for(const refresh of ['failure','busy','invalid']){
    const ui=setup(async url=>url.includes('control-snapshot')?(refresh==='invalid'
      ?{ok:true,status:200,json:async()=>({invalid:true})}:{ok:false,status:503}):
      {ok:true,status:200,json:async()=>action==='approve'
        ?{run_id:'run_alpha',approved:true,status:'running'}:{run_id:'run_alpha',status:'cancelled'}});
    ui.api.stubSnapshot(()=>{});ui.api.setRefresh(ui.api.originalRefresh);
    if(refresh==='busy')ui.api.state.liveLoading=true;
    if(action==='approve')await ui.api.decideSelectedRun(true);else await ui.api.cancelSelectedRun();
    assert.equal(ui.api.state.liveRunActionUnknown.size,0,action+' '+refresh);
    assert.equal(ui.api.state.liveRunActionConflict,true);
    assert.match(ui.api.els.status.textContent,/action recorded.*reload/i,action+' '+refresh);
    assert.equal(ui.api.els.cancelRun.disabled,true);
  }
});

test('a confirmed action followed by a fresh snapshot clears the reload fence',async()=>{
  const snapshot=JSON.parse(fs.readFileSync(path.join(root,'examples/control-plane-snapshot.json'),'utf8'));
  const ui=setup(async url=>url.includes('control-snapshot')?{ok:true,status:200,json:async()=>snapshot}:
    {ok:true,status:200,json:async()=>({run_id:'run_alpha',approved:true,status:'running'})});
  ui.api.stubRender();ui.api.stubServiceProbe();ui.api.setRefresh(ui.api.originalRefresh);
  await ui.api.decideSelectedRun(true);
  assert.equal(ui.api.state.liveRunActionConflict,false);
  assert.equal(ui.api.state.liveRunActionUnknown.size,0);
  assert.equal(ui.api.els.status.textContent,'Loaded');
});

test('invalid background snapshot after a confirmed action preserves the last snapshot and receipt',async()=>{
  const ui=setup(async url=>url.includes('control-snapshot')?{ok:true,status:200,json:async()=>({invalid:true})}:
    {ok:true,status:200,json:async()=>({run_id:'run_alpha',approved:true,status:'running'})});
  ui.api.stubRender();ui.api.stubServiceProbe();ui.api.setRefresh(ui.api.originalRefresh);
  const previous=ui.api.state.snapshot;
  await ui.api.decideSelectedRun(true);
  assert.equal(ui.api.state.snapshot,previous);
  assert.equal(ui.api.state.liveRunActionConflict,true);
  assert.equal(ui.api.state.liveRunActionUnknown.size,0);
  assert.match(ui.api.els.status.textContent,/action recorded.*reload/i);
});

test('snapshot requests started before a run action cannot release its safety fence',async()=>{
  const old=deferred();let snapshots=0;
  const ui=setup(async(url)=>url.includes('control-snapshot')?old.promise:
    {ok:true,status:200,json:async()=>({run_id:'run_alpha',approved:true,status:'running'})});
  ui.api.stubSnapshot(()=>{snapshots++;});ui.api.setRefresh(ui.api.originalRefresh);
  const pending=ui.api.originalRefresh({background:true});await ui.api.decideSelectedRun(true);
  assert.equal(ui.api.state.liveRunActionConflict,true);assert.equal(ui.api.state.liveLoading,true);
  old.resolve({ok:true,status:200,json:async()=>({})});await pending;
  assert.equal(snapshots,0);assert.equal(ui.api.state.liveRunActionConflict,true);
});

test('snapshot requests started while an action is pending cannot release its safety fence',async()=>{
  const action=deferred(),snapshot=deferred();let snapshots=0;
  const ui=setup(async(url)=>url.includes('control-snapshot')?snapshot.promise:action.promise);
  ui.api.stubSnapshot(()=>{snapshots++;});ui.api.setRefresh(ui.api.originalRefresh);
  const actionPending=ui.api.decideSelectedRun(true);const snapshotPending=ui.api.originalRefresh();
  action.resolve({ok:true,status:200,json:async()=>({run_id:'run_alpha',approved:true,status:'running'})});
  await actionPending;assert.equal(ui.api.state.liveRunActionConflict,true);
  snapshot.resolve({ok:true,status:200,json:async()=>({})});await snapshotPending;
  assert.equal(snapshots,0);assert.equal(ui.api.state.liveRunActionConflict,true);
});

test('stalled live snapshots time out without replacing current data and allow retry',async()=>{
  const validSnapshot=JSON.parse(fs.readFileSync(path.join(root,'examples/control-plane-snapshot.json'),'utf8'));
  for(const phase of ['fetch','body'])for(const background of [true,false]){
    let fire,signal,cleared=0,reading=false,retry=false,loaded=0;const slow=deferred();
    const clock={setTimeout(fn,ms){assert.equal(ms,60000);fire=fn;return 1;},clearTimeout(){cleared++;}};
    const ui=setup(async(_url,options)=>{signal=options.signal;if(retry)return {ok:true,status:200,json:async()=>validSnapshot};
      return phase==='fetch'?slow.promise:{ok:true,status:200,json:()=>{reading=true;return slow.promise;}};},clock);
    ui.api.stubSnapshot(()=>{loaded++;});const original=ui.api.state.snapshot;
    const pending=ui.api.originalRefresh({background});
    for(let i=0;i<30&&(!fire||phase==='body'&&!reading);i++)await new Promise(done=>setTimeout(done,0));
    assert.ok(fire);if(phase==='body')assert.equal(reading,true);fire();await pending;
    assert.equal(signal.aborted,true);assert.equal(cleared,1);assert.equal(ui.api.state.liveLoading,false);
    assert.equal(ui.api.state.snapshot,original);assert.equal(loaded,0);assert.match(ui.api.els.status.textContent,/timed out/i);
    slow.resolve(phase==='fetch'?{ok:true,json:async()=>({late:true})}:{late:true});await new Promise(done=>setTimeout(done,0));
    assert.equal(loaded,0);retry=true;await ui.api.originalRefresh({background:true});assert.equal(loaded,1);
  }
});

test('an older live snapshot cannot overwrite a newly selected offline snapshot',async()=>{
  for(const result of ['success','failure']){
    const slow=deferred();let loaded=0;const ui=setup(()=>slow.promise);ui.api.stubSnapshot(()=>{loaded++;});
    const pending=ui.api.originalRefresh({background:true});const offline={newer:true};
    ui.api.state.snapshot=offline;ui.api.state.sourceLabel='Offline snapshot';ui.api.els.status.textContent='Offline loaded';
    if(result==='success')slow.resolve({ok:true,status:200,json:async()=>({old:true})});else slow.reject(new Error('private-canary'));
    await pending;assert.equal(loaded,0);assert.equal(ui.api.state.snapshot,offline);assert.equal(ui.api.els.status.textContent,'Offline loaded');
  }
});

test('action and snapshot deadlines work without native abort support',async()=>{
  for(const kind of ['action','snapshot']){
    let fire;const clock={setTimeout(fn){fire=fn;return 1;},clearTimeout(){}};
    const ui=setup(()=>new Promise(()=>{}),clock);ui.context.AbortController=undefined;ui.api.stubSnapshot(()=>{});
    const pending=kind==='action'?ui.api.decideSelectedRun(true):ui.api.originalRefresh({background:true});
    assert.ok(fire);fire();await pending;
    if(kind==='action')assert.equal(ui.api.state.liveRunActionUnknown.has('run_alpha'),true);
    else{assert.equal(ui.api.state.liveLoading,false);assert.match(ui.api.els.status.textContent,/timed out/i);}
  }
});
