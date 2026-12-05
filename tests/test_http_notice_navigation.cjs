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
    set value(value) {
      const text = value == null ? '' : String(value);
      // Native text inputs discard line breaks; textarea.value normalizes them.
      this._value = this.id === 'node-title' ? text.replace(/[\r\n]/g, '')
        : this.id === 'node-http-url' && /<input\b[^>]*id="node-http-url"/.test(html) ? text.replace(/[\r\n]/g, '')
        : ['node-description', 'node-action', 'node-action-other', 'node-http-url', 'node-assertion-url'].includes(this.id) ? text.replace(/\r\n?/g, '\n') : text;
    }
    get value() { return this._value; }
    appendChild(child) { return this.insertBefore(child,null); }
    insertBefore(child, before) {
      if (child === before) return child;
      if (this.children.includes(child)) this.removeChild(child);
      const index = before ? this.children.indexOf(before) : this.children.length;
      assert.notEqual(index,-1); this.children.splice(index,0,child); return child;
    }
    removeChild(child) { const i = this.children.indexOf(child); assert.notEqual(i,-1); this.children.splice(i,1); return child; }
    replaceChildren(...children) { this.children = children; }
    set innerHTML(value) { assert.equal(value, ''); this.children = []; }
    setAttribute(name, value) { this.attributes[name] = value; }
    removeAttribute(name) { delete this.attributes[name]; }
    addEventListener(name, callback) { this.listeners[name] = callback; }
    click() { this.listeners.click?.({target:this}); }
    focus() { focused.push(this.id); }
  }
  const context = vm.createContext({console:{log() {},warn() {},error() {}}, setTimeout, clearTimeout, TextEncoder});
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
  require('./load_editor_json.js')(context);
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

test('direct request choices name the nodes, preserve their identity and focus the chosen endpoint', () => {
  const ui=setup(), doc=clone(ui.workflow), [one,two]=ui.targets.map(t=>doc.nodes.find(n=>n.id===t.id));
  one.title=two.title='<Deliver>';
  two.connector={id:'http_assert',kind:'http_assert',request:{url:'HTTPS://private.invalid'},
    assertions:[{path:'/ok',equals:true}]};
  ui.api.loadDocument(doc,'same titles');
  const select=ui.elements.get('http-request-choice'), group=ui.elements.get('http-request-picker');
  assert.match(html, /<label\b[^>]*id="http-request-picker"[^>]*hidden[^>]*>\s*Request to inspect\s*<select\b[^>]*id="http-request-choice"/);
  assert.equal(group.hidden,false);
  const options=select.children;
  assert.equal(options.length,3);
  assert.equal(options[0].textContent,'Next affected node');
  assert.ok(options[1].textContent.includes('<Deliver> ('+one.id+')'));
  assert.ok(options[2].textContent.includes('<Deliver> ('+two.id+')'));
  assert.match(options[1].textContent,/missing URL/i);
  assert.match(options[2].textContent,/correct URL.*read.only/i);
  assert.doesNotMatch(options.map(o=>o.textContent).join(' '),/private\.invalid/);
  select.value=options[2].value; ui.api.refreshHttpDraftNotice();
  assert.equal(select.children[2],options[2]); assert.equal(ui.api.selected,null);
  ui.api.graph._nodes.reverse(); ui.api.refreshHttpDraftNotice();
  assert.ok(select.children.find(o=>o.value===select.value).textContent.includes(two.id));
  ui.button.click(); assert.equal(ui.api.selected,ui.node(two.id)); assert.equal(ui.focused.at(-1),'node-assertion-url');
  assert.equal(select.value,''); assert.deepEqual(clone(ui.api.workflowDslFromGraph()),doc);
  ui.button.click(); assert.equal(ui.api.selected,ui.node(one.id)); assert.equal(ui.focused.at(-1),'node-http-url');
  const field=ui.elements.get('node-http-url'); field.value='https://example.invalid/ok'; field.listeners.input();
  assert.equal(group.hidden,true); assert.equal(ui.button.hidden,false);
  field.value=''; field.listeners.input(); assert.equal(group.hidden,false); assert.equal(select.value,'');
});

test('an explicit choice never jumps elsewhere after a late repair, removal or replacement', () => {
  const ui=setup(), select=ui.elements.get('http-request-choice'), group=ui.elements.get('http-request-picker');
  const [first,second]=ui.targets.map(t=>ui.node(t.id));
  ui.api.renderInspector(first); select.value=select.children[1].value;
  ui.elements.get('node-http-url').value='https://example.invalid/fixed';
  ui.button.click(); assert.equal(ui.api.selected,first); assert.equal(group.hidden,true);
  assert.equal(first.properties.connector.request.url,'https://example.invalid/fixed');
  ui.api.loadDocument(ui.workflow,'fresh'); select.value=select.children[2].value;
  ui.api.loadDocument(ui.workflow,'same IDs again'); assert.equal(select.value,'');
  ui.button.click(); assert.equal(ui.api.selected,ui.node(ui.targets[0].id));
  select.value=select.children[2].value;
  ui.api.graph.remove(ui.node(ui.targets[1].id)); assert.equal(group.hidden,true); assert.equal(select.value,'');
  assert.notEqual(ui.api.selected,second);
});

test('choosing a request previews its own correction and source without navigating or editing', () => {
  const ui = setup(), doc = clone(ui.workflow);
  const [action, check] = ui.targets.map(t => doc.nodes.find(n => n.id === t.id));
  action.metadata = {source:{kind:'ordered_step', line:8}};
  check.metadata = {source:{kind:'ordered_step', line:11}};
  check.connector = {id:'http_assert', kind:'http_assert', request:{url:'HTTPS://private.invalid'},
    assertions:[{path:'/ready',equals:true}]};
  ui.api.loadDocument(doc, 'mixed requests');
  ui.button.click();
  const select = ui.elements.get('http-request-choice'), notice = ui.elements.get('http-draft-notice');
  const choose = index => {select.value = select.children[index].value; select.listeners.change();};
  const focus = [...ui.focused];
  assert.equal(ui.api.selected, ui.node(action.id));
  choose(2);
  assert.equal(ui.button.textContent, 'Inspect HTTP assertion');
  assert.match(notice.textContent, /Chosen assertion: Use lowercase/);
  assert.ok(notice.textContent.includes('/nodes/' + doc.nodes.indexOf(check) + '/connector/request/url (recorded Skill line 11)'));
  assert.doesNotMatch(notice.textContent, /line 8\)|private\.invalid/);
  assert.deepEqual(ui.focused, focus);
  assert.equal(ui.api.selected, ui.node(action.id));
  assert.deepEqual(clone(ui.api.workflowDslFromGraph()), doc);
  // Returning to the default previews no explicit choice; the current
  // inspector's location is again appropriate for the aggregate notice.
  choose(0);
  assert.match(notice.textContent, /recorded Skill line 8/);
  assert.doesNotMatch(notice.textContent, /Chosen assertion:|recorded Skill line 11/);
  choose(1);
  assert.equal(ui.button.textContent, 'Find missing HTTP request');
  assert.match(notice.textContent, /Chosen HTTP action: Enter an HTTP\(S\) URL with a host/);
  choose(2);
  const url = ui.elements.get('node-http-url');
  url.value = 'https://example.invalid/repaired'; url.listeners.input();
  assert.equal(ui.elements.get('http-request-picker').hidden, true);
  assert.match(notice.textContent, /recorded Skill line 11/);
  assert.doesNotMatch(notice.textContent, /Chosen assertion:|tool request needs/);
  ui.button.click();
  assert.equal(ui.api.selected, ui.node(check.id));
  assert.equal(ui.focused.at(-1), 'node-assertion-url');
});

test('editing one URL keeps other choices attached, in order and selected across repairs', () => {
  const ui=setup(), doc=clone(ui.workflow);
  const template=doc.nodes.find(n=>n.id===ui.targets[0].id);
  for(let i=0;i<48;i++) doc.nodes.push({...clone(template),id:'review_'+i,title:'Review '+i});
  ui.api.loadDocument(doc,'many requests');
  const select=ui.elements.get('http-request-choice'), [placeholder,first,...rest]=select.children;
  select.value=rest.at(-1).value; ui.api.renderInspector(ui.node(template.id));
  const remove=select.removeChild.bind(select);
  select.removeChild=option=>{
    assert.ok(!rest.includes(option) && option!==placeholder,'an unrelated option must stay in the DOM');
    return remove(option);
  };
  select.replaceChildren=()=>assert.fail('a local edit must not reset the picker');
  const url=ui.elements.get('node-http-url'), edit=v=>{url.value=v;url.listeners.input();};
  for(const [value,repaired] of [['https://example.invalid',true],['https://example.invalid:99999',false],['',false]]) {
    edit(value);
    assert.equal(select.children[0],placeholder,'the default action stays attached');
    assert.equal(select.children.length,rest.length+(repaired?1:2));
    for(const [i,option] of rest.entries()) assert.equal(select.children[i+(repaired?1:2)],option,'unrelated option '+i);
    assert.equal(select.value,rest.at(-1).value);
  }
  const labelled=select.children[1];
  edit('https://example.invalid:99999'); assert.equal(select.children[1],labelled);
  assert.match(labelled.textContent,/correct URL/); assert.notEqual(labelled,first);
  ui.button.click(); assert.equal(ui.api.selected,ui.node('review_47'));
});

test('the validation live region replaces rows only when their messages change', () => {
  const ui=setup(), field=ui.elements.get('node-http-url'), list=ui.elements.get('validation-list');
  ui.button.click();
  const validRow=list.children[0], edit=v=>{field.value=v;field.listeners.input();};
  edit('https://example.invalid/a'); edit('https://example.invalid/ab');
  assert.equal(list.children[0],validRow);
  edit('h'); const invalidRow=list.children[0]; assert.notEqual(invalidRow,validRow);
  assert.match(invalidRow.textContent,/Set an HTTP/);
  edit('ht'); assert.equal(list.children[0],invalidRow);
  edit('https://example.invalid/abc'); assert.match(list.children[0].textContent,/Graph structure is valid/);
  assert.notEqual(list.children[0],invalidRow);
});

test('the named picker follows applied title and URL edits and retains unfinished inspector fields', () => {
  const ui=setup(), [first,last]=ui.targets.map(t=>ui.node(t.id)), select=ui.elements.get('http-request-choice');
  ui.api.renderInspector(first);
  const title=ui.elements.get('node-title'), url=ui.elements.get('node-http-url'), body=ui.elements.get('node-http-body');
  select.value=select.children[2].value;
  title.value='Shipping'; title.listeners.input();
  assert.ok(select.children[1].textContent.startsWith('Shipping'));
  url.value='https://example.invalid:99999/check'; url.listeners.input();
  assert.match(select.children[1].textContent,/correct URL/);
  body.value='{'; body.listeners.input();
  select.listeners.change();
  assert.equal(ui.api.selected,first); assert.equal(body.value,'{');
  assert.match(ui.elements.get('http-draft-notice').textContent,/Chosen HTTP action: Enter an HTTP\(S\) URL/);
  assert.throws(()=>ui.api.workflowDslFromGraph(),/pending invalid/i);
  ui.button.click(); assert.equal(ui.api.selected,last);
  select.value=select.children[1].value; ui.button.click(); assert.equal(ui.api.selected,first);
  assert.equal(body.value,'{'); assert.equal(url.value,'https://example.invalid:99999/check');
  assert.throws(()=>ui.api.workflowDslFromGraph(),/pending invalid/i);
});

test('an imported URL with a line break is visible, round-trips unchanged and can be explicitly repaired', () => {
  const clean = 'https://example.invalid/private-review';
  for (const url of ['https://example.invalid/private-\r\nreview', clean + '\n', '\r' + clean]) {
    const ui = setup(), doc = clone(ui.workflow);
    const [id, other] = ui.targets.map(n => n.id);
    const target = doc.nodes.find(n => n.id === id);
    target.connector.request = {url, method:'POST', body:{keep:'literal'}};
    doc.nodes.find(n => n.id === other).connector.request = {url: clean};
    ui.api.loadDocument(doc,'multiline source');
    ui.button.click();
    const field = ui.elements.get('node-http-url'), hint = ui.elements.get('http-url-feedback');
    const notice = ui.elements.get('http-draft-notice');
    assert.equal(field.value, url.replace(/\r\n?/g,'\n'));
    assert.equal(ui.focused.at(-1),field.id);
    assert.equal(field.attributes['aria-invalid'],'true');
    assert.equal(hint.hidden,false);
    assert.match(hint.textContent,/line break/i); assert.match(notice.textContent,/line break/i);
    assert.doesNotMatch(hint.textContent + notice.textContent,/private-review|example\.invalid/);
    assert.deepEqual(clone(ui.api.workflowDslFromGraph()), doc);
    field.value = clean; field.listeners.input();
    assert.equal(ui.button.hidden,true); assert.equal(hint.hidden,true);
    assert.equal(field.attributes['aria-invalid'],'false');
    assert.match(notice.textContent,/No missing HTTP request URL/);
    const expected = clone(doc); expected.nodes.find(n=>n.id===id).connector.request.url=clean;
    assert.deepEqual(clone(ui.api.workflowDslFromGraph()),expected);
    assert.deepEqual(clone(ui.api.source),doc);
  }
});

test('non-text URLs are corrections, not missing URLs, on both actions and read-only assertions', () => {
  const ui=setup(), doc=clone(ui.workflow), [action,check]=ui.targets.map(t=>doc.nodes.find(n=>n.id===t.id));
  check.connector={id:'http_assert',kind:'http_assert',assertions:[{path:'/ok',equals:true}]};
  for(const value of [false,0,42,[],['private-canary'],{private:'private-canary'},null,undefined,'']){
    const nonText=value!=null && typeof value!=='string';
    action.connector.request=value===undefined?{}:{url:value}; check.connector.request=clone(action.connector.request);
    ui.api.loadDocument(doc,'typed URL');
    const notice=ui.elements.get('http-draft-notice'), picker=ui.elements.get('http-request-choice');
    const expected=nonText?/URL correction/:/needs an HTTP\(S\) URL/;
    assert.match(notice.textContent,expected);
    for(const option of picker.children.slice(1)) assert.match(option.textContent,nonText?/correct URL/:/missing URL/);
    ui.button.click(); assert.equal(ui.focused.at(-1),'node-http-url');
    const field=ui.elements.get('node-http-url'), hint=ui.elements.get('http-url-feedback');
    assert.equal(field.value,''); assert.equal(field.attributes['aria-invalid'],'true');
    assert.match(hint.textContent,nonText?/not text.*https?:\/\//i:/Enter an HTTP\(S\) URL/);
    assert.equal(/Non-text/i.test(field.placeholder),nonText);
    assert.match(notice.textContent,expected); assert.doesNotMatch(hint.textContent+notice.textContent,/private-canary/);
    ui.button.click(); assert.equal(ui.focused.at(-1),'node-assertion-url');
    assert.match(ui.elements.get('node-assertion-url').value,nonText?/not text/i:/Not declared/);
    assert.match(ui.elements.get('node-execution-note').textContent,nonText?/not text/i:/needs an HTTP\(S\) URL/);
    assert.deepEqual(clone(ui.api.workflowDslFromGraph()),doc);
  }
});

test('the empty display of a preserved non-text URL does not hide or overwrite it while editing', () => {
  const ui=setup(), doc=clone(ui.workflow), [a,b]=ui.targets.map(t=>doc.nodes.find(n=>n.id===t.id));
  a.connector.request={url:[false],body:{original:true}}; b.connector.request={url:'https://example.invalid/other'};
  ui.api.loadDocument(doc,'legacy URL'); ui.button.click();
  const get=id=>ui.elements.get(id), edit=(id,v)=>{get(id).value=v;get(id).listeners.input();};
  edit('node-title','Renamed'); const renamed=clone(doc); renamed.nodes.find(n=>n.id===a.id).title='Renamed';
  assert.deepEqual(clone(ui.api.workflowDslFromGraph()),renamed);
  edit('node-http-body','{'); ui.api.renderInspector(ui.node(b.id));
  assert.match(get('http-draft-notice').textContent,/not text/i);
  ui.button.click(); assert.equal(get('node-http-body').value,'{');
  edit('node-http-body','{}');
  assert.match(get('validation-list').children[0].textContent,/not text/i);
  edit('node-http-url','h'); assert.doesNotMatch(get('http-url-feedback').textContent,/not text/i);
  edit('node-http-url','https://example.invalid/fixed');
  assert.equal(ui.button.hidden,true); assert.equal(get('http-url-feedback').hidden,true);
  renamed.nodes.find(n=>n.id===a.id).connector.request={url:'https://example.invalid/fixed',body:{}};
  assert.deepEqual(clone(ui.api.workflowDslFromGraph()),renamed);
  assert.deepEqual(clone(ui.api.source),doc);
  for(const absent of [false,0,null]){
    a.connector.request=absent; ui.api.loadDocument(doc,'no request object'); ui.button.click();
    assert.match(get('http-draft-notice').textContent,/needs an HTTP\(S\) URL/);
    assert.doesNotMatch(get('http-draft-notice').textContent,/not text/i);
  }
});

test('a pasted multiline URL stays pending across selection, including a trailing newline or one in a fragment', () => {
  const ui = setup(), doc = clone(ui.workflow);
  const [id, other] = ui.targets.map(n => n.id);
  const request = {url:'https://example.invalid/original',headers:{'X-Note':'keep'}};
  for (const key of [id,other]) doc.nodes.find(n=>n.id===key).connector.request = clone(request);
  ui.api.loadDocument(doc,'paste into valid request'); ui.api.renderInspector(ui.node(id));
  const field=ui.elements.get('node-http-url'), notice=ui.elements.get('http-draft-notice');
  for (const value of ['https://example.invalid/new\n','\rhttps://example.invalid/new',
    'https://example.invalid/ne\n    w','https://example.invalid/new#private\r\nfragment']) {
    field.value=value; field.listeners.input();
    assert.equal(ui.button.hidden,false); assert.equal(field.attributes['aria-invalid'],'true');
    assert.match(notice.textContent,/line break/i);
    assert.throws(()=>ui.api.workflowDslFromGraph(), /pending invalid input/i);
    assert.deepEqual(clone(ui.node(id).properties.connector.request),request);
    ui.api.renderInspector(ui.node(other)); assert.match(notice.textContent,/line break/i);
    ui.button.click(); assert.equal(field.value,value.replace(/\r\n?/g,'\n'));
  }
  field.value = '  https://example.invalid/repaired  '; field.listeners.input();
  assert.equal(ui.button.hidden,true); assert.equal(field.attributes['aria-invalid'],'false');
  const expected=clone(doc); expected.nodes.find(n=>n.id===id).connector.request.url=field.value.trim();
  assert.deepEqual(clone(ui.api.workflowDslFromGraph()),expected);
});

test('an assertion with a multiline URL gets a source-only correction and is never rewritten by navigation', () => {
  const ui=setup(), doc=clone(ui.workflow);
  const [id,other]=ui.targets.map(n=>n.id);
  doc.nodes.find(n=>n.id===id).connector={id:'http_assert',kind:'http',request:{url:'https://example.invalid/re\r\nview'},
    assertions:[{path:'/ok',equals:true}]};
  doc.nodes.find(n=>n.id===other).connector.request={url:'https://example.invalid/ok'};
  ui.api.loadDocument(doc,'assertion source'); ui.button.click();
  assert.equal(ui.focused.at(-1),'node-assertion-url');
  assert.match(ui.elements.get('http-draft-notice').textContent,/read-only/i);
  assert.match(ui.elements.get('http-draft-notice').textContent,/line break/i);
  assert.deepEqual(clone(ui.api.workflowDslFromGraph()),doc);
});

test('correcting an imported line break is only applied when the rest of that form can commit', () => {
  const ui=setup(), doc=clone(ui.workflow), [id,other]=ui.targets.map(n=>n.id);
  const clean='https://example.invalid/order';
  doc.nodes.find(n=>n.id===id).connector.request={url:clean+'\r\n',body:{keep:true}};
  doc.nodes.find(n=>n.id===other).connector.request={url:clean};
  ui.api.loadDocument(doc,'unfinished body'); ui.button.click();
  const url=ui.elements.get('node-http-url'), body=ui.elements.get('node-http-body');
  const notice=ui.elements.get('http-draft-notice');
  body.value='{'; body.listeners.input(); url.value=clean; url.listeners.input();
  assert.equal(url.attributes['aria-invalid'],'false');
  assert.match(notice.textContent,/entered URL is still pending/i);
  assert.equal(ui.node(id).properties.connector.request.url,clean+'\r\n');
  ui.api.renderInspector(ui.node(other)); ui.button.click();
  assert.equal(body.value,'{'); assert.equal(url.value,clean);
  assert.throws(()=>ui.api.workflowDslFromGraph(),/pending invalid input/i);
  body.value='{"keep":true}'; body.listeners.input();
  assert.equal(ui.button.hidden,true);
  const expected=clone(doc); expected.nodes.find(n=>n.id===id).connector.request.url=clean;
  assert.deepEqual(clone(ui.api.workflowDslFromGraph()),expected);
});
test('repairing a URL does not rewrite native-normalized text across selection, validation, or export', () => {
  const ui = setup(), doc = clone(ui.workflow), id = ui.targets[0].id;
  const n = doc.nodes.find(n => n.id === id);
  Object.assign(n, {title:' Review\r\nsummary ', description:'First\r\nSecond\rThird',
    action:{kind:'tool_call', instruction:'Review\r\nWrite\rAudit', prompt:null}});
  ui.api.loadDocument(doc, 'literal text');
  ui.button.click();
  const field = key => ui.elements.get('node-' + key);
  assert.equal(field('title').value, ' Reviewsummary ');
  assert.equal(field('description').value, 'First\nSecond\nThird');
  assert.equal(field('action').value, 'Review\nWrite\nAudit');
  assert.deepEqual(clone(ui.api.workflowDslFromGraph()), doc);
  field('http-body').value = '{'; ui.api.updateSelectedNode();
  field('http-url').value = 'https://example.invalid/work'; ui.api.updateSelectedNode();
  ui.button.click(); ui.button.click();
  assert.throws(() => ui.api.workflowDslFromGraph());
  field('http-body').value = ''; ui.api.updateSelectedNode();
  const expected = clone(doc);
  expected.nodes.find(n => n.id === id).connector.request = {url:field('http-url').value};
  assert.deepEqual(clone(ui.api.workflowDslFromGraph()), expected);
  assert.deepEqual(clone(ui.api.source), doc);
});

test('explicit text edits commit together and returning to the displayed originals restores their literal values', () => {
  const ui = setup(), doc = clone(ui.workflow), id = ui.targets[0].id;
  const n = doc.nodes.find(n => n.id === id);
  Object.assign(n, {title:'Review\nsummary', description:'First\rSecond',
    action:{kind:'tool_call', instruction:'Review\r\nWrite', prompt:'Untouched extension'}});
  ui.api.loadDocument(doc, 'explicit edits'); ui.button.click();
  const fields = ['node-title','node-description','node-action'].map(key => ui.elements.get(key));
  const original = fields.map(f => f.value);
  assert.equal(original[2],'Review\nWrite');
  ui.elements.get('node-http-body').value = '{'; ui.api.updateSelectedNode();
  fields.forEach((f,i) => {f.value = 'edited ' + i; ui.api.updateSelectedNode();});
  assert.equal(ui.api.selected.title,n.title);
  assert.deepEqual(clone(ui.api.selected.properties.action),n.action);
  ui.elements.get('node-http-body').value = ''; ui.api.updateSelectedNode();
  const edited = clone(ui.api.workflowDslFromGraph()).nodes.find(n => n.id === id);
  assert.deepEqual([edited.title,edited.description,edited.action.instruction],fields.map(f=>f.value));
  assert.equal(edited.action.prompt,'Untouched extension');
  fields.forEach((f,i) => {f.value = original[i]; ui.api.updateSelectedNode();});
  assert.deepEqual(clone(ui.api.workflowDslFromGraph()),doc);
});

test('export before input dispatch captures a gate prompt without replacing its instruction or another node’s text', () => {
  const ui = setup(), doc = clone(ui.workflow);
  const gate = doc.nodes.find(n => n.type === 'human_gate');
  gate.action = {kind:'human_approval', prompt:'', instruction:'Keep\r\noperator note'};
  const http = doc.nodes.find(n => n.id === ui.targets[0].id);
  http.description = 'Keep\r\nstep note';
  ui.api.loadDocument(doc, 'gate text'); ui.button.click();
  ui.api.renderInspector(ui.node(gate.id));
  assert.equal(ui.elements.get('node-action').value,'');
  ui.elements.get('node-action').value = 'Approve now?';
  ui.elements.get('node-description').value = 'Reviewed';
  const expected = clone(doc), reviewed = expected.nodes.find(n => n.id === gate.id);
  reviewed.action.prompt = 'Approve now?'; reviewed.description = 'Reviewed';
  assert.deepEqual(clone(ui.api.workflowDslFromGraph()),expected);
  ui.api.renderInspector(ui.node(http.id));
  assert.deepEqual(clone(ui.api.workflowDslFromGraph()),expected);
  assert.deepEqual(clone(ui.api.source),doc);
});
test('a first approval prompt or instruction is editable, optional, and exported only on its supported kind', () => {
  const ui = setup(false), field = ui.elements.get('node-action');
  for (const [kind, key] of [['human_approval','prompt'], ['verification','instruction'],
    ['agent_instruction','instruction'], ['tool_call','instruction'], ['custom',null], [null,null]]) {
    const doc = clone(ui.workflow), target = doc.nodes.find(n => n.type === (kind === 'human_approval' ? 'human_gate' : 'step'));
    if (kind === 'verification' || kind === 'tool_call') target.type = kind;
    target.action = kind ? {kind, extension:{retained:true}} : null;
    ui.api.loadDocument(doc, 'old draft');
    ui.api.renderInspector(ui.node(target.id));
    assert.equal(field.disabled, !key, String(kind));
    assert.deepEqual(clone(ui.api.workflowDslFromGraph()), doc);
    if (!key) continue;
    field.value = 'Review amount\nthen sign off'; field.listeners.input();
    const expected = clone(doc);
    expected.nodes.find(n => n.id === target.id).action[key] = field.value;
    assert.deepEqual(clone(ui.api.workflowDslFromGraph()), expected);
    field.value = ''; field.listeners.input();
    assert.deepEqual(clone(ui.api.workflowDslFromGraph()), doc, 'undo should restore the omission');
    assert.deepEqual(clone(ui.api.source), doc);
  }
});

test('an imported non-text first prompt needs an explicit text edit, not a silent conversion', () => {
  const ui = setup(false), doc = clone(ui.workflow), gate = doc.nodes.find(n => n.type === 'human_gate');
  gate.action = {kind:'human_approval'};
  ui.api.loadDocument(doc, 'typed first prompt');
  const visual = ui.node(gate.id);
  visual.properties.action.prompt = {private:'test-canary'};
  ui.api.renderInspector(visual);
  assert.throws(() => ui.api.workflowDslFromGraph(), {message:'A new action prompt must be text. Edit the field before saving DSL.'});
  const prompt = ui.elements.get('node-action');
  prompt.value = 'Review the total'; prompt.listeners.input();
  const expected = clone(doc);
  expected.nodes.find(n => n.id === gate.id).action.prompt = prompt.value;
  assert.deepEqual(clone(ui.api.workflowDslFromGraph()), expected);
  assert.deepEqual(clone(ui.api.source), doc);
});

test('a legacy alternate action field remains independently editable without becoming the first approval prompt', () => {
  const ui = setup(false), doc = clone(ui.workflow), gate = doc.nodes.find(n => n.type === 'human_gate');
  gate.action = {kind:'human_approval', instruction:'Old\r\nnote', extension:{keep:true}};
  ui.api.loadDocument(doc, 'alternate only'); ui.api.renderInspector(ui.node(gate.id));
  const primary = ui.elements.get('node-action'), other = ui.elements.get('node-action-other');
  assert.equal(primary.value, '');
  assert.equal(other.value, 'Old\nnote'); assert.equal(other.disabled, false);
  primary.value = 'Approve the shipment?';
  const expected = clone(doc), action = expected.nodes.find(n => n.id === gate.id).action;
  action.prompt = primary.value;
  assert.deepEqual(clone(ui.api.workflowDslFromGraph()), expected); // save before input dispatch
  other.value = 'Changed note'; other.listeners.input();
  action.instruction = 'Changed note';
  ui.api.renderInspector(ui.node(ui.targets[0].id));
  assert.equal(other.disabled, true); assert.equal(other.value, '');
  assert.deepEqual(clone(ui.api.workflowDslFromGraph()), expected);
  assert.deepEqual(clone(ui.api.source), doc);
});

test('two declared texts on a custom action keep their roles across unfinished edits and reselection', () => {
  const ui = setup(false), doc = clone(ui.workflow), target = doc.nodes.find(n => n.type === 'human_gate');
  target.action = {kind:'legacy_review', prompt:'Original question', instruction:'Old note'};
  ui.api.loadDocument(doc, 'legacy action'); ui.api.renderInspector(ui.node(target.id));
  const prompt = ui.elements.get('node-action'), note = ui.elements.get('node-action-other');
  const timeout = ui.elements.get('node-timeout');
  prompt.value = ''; prompt.listeners.input();
  timeout.value = '-'; timeout.listeners.input();
  prompt.value = 'Revised question'; prompt.listeners.input();
  note.value = 'Revised note'; note.listeners.input();
  ui.api.renderInspector(ui.node(ui.targets[0].id)); ui.api.renderInspector(ui.node(target.id));
  assert.equal(ui.elements.get('node-action-label').textContent, 'Action prompt');
  timeout.value = ''; timeout.listeners.input();
  const expected = clone(doc);
  Object.assign(expected.nodes.find(n => n.id === target.id).action, {prompt:'Revised question', instruction:'Revised note'});
  assert.deepEqual(clone(ui.api.workflowDslFromGraph()), expected);
  assert.deepEqual(clone(ui.api.source), doc);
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
test('discard returns only the selected form to its last applied draft, not the imported DSL', () => {
  const ui = setup(), [one, two] = ui.targets.map(t => ui.node(t.id));
  const discard = ui.elements.get('discard-pending-edit'), review = ui.elements.get('review-pending-edit');
  const tag = html.match(/<button\b[^>]*id="discard-pending-edit"[^>]*>/);
  assert.ok(tag); assert.match(tag[0], /type="button"/); assert.match(tag[0], /\bhidden\b/);
  assert.match(tag[0], /aria-controls="node-form"/); assert.equal(discard.hidden, true);
  const body = ui.elements.get('node-http-body'), url = ui.elements.get('node-http-url');
  const title = ui.elements.get('node-title'), notice = ui.elements.get('http-draft-notice');
  ui.api.renderInspector(one);
  url.value = 'https://example.invalid/accepted'; url.listeners.input();
  body.value = '{"accepted":true}'; body.listeners.input();
  const expected = clone(ui.api.workflowDslFromGraph()), source = clone(ui.api.source);
  body.value = '{'; body.listeners.input();
  title.value = 'unapplied title'; title.listeners.input();
  assert.equal(discard.hidden, false);
  ui.api.renderInspector(two);
  assert.equal(discard.hidden, true); discard.click();
  body.value = '['; body.listeners.input();
  url.value = 'https://example.invalid/pending'; url.listeners.input();
  assert.match(notice.textContent, /entered URL.*pending/i);
  ui.api.renderInspector(one); discard.click();
  assert.equal(ui.focused.at(-1), 'node-http-body'); assert.equal(discard.hidden, true);
  assert.equal(url.value, 'https://example.invalid/accepted'); assert.deepEqual(JSON.parse(body.value), {accepted:true});
  assert.equal(title.value, one.title); assert.notEqual(title.value, 'unapplied title');
  assert.equal(review.hidden, false); assert.throws(() => ui.api.workflowDslFromGraph(), /pending invalid/i);
  review.click(); assert.equal(ui.api.selected, two); assert.equal(body.value, '[');
  assert.equal(url.value, 'https://example.invalid/pending'); discard.click();
  assert.equal(body.value, ''); assert.equal(url.value, ''); assert.equal(ui.focused.at(-1), 'node-http-body');
  assert.equal(review.hidden, true); assert.equal(discard.hidden, true);
  assert.match(notice.textContent, /needs an HTTP\(S\) URL/); assert.doesNotMatch(notice.textContent, /pending/i);
  assert.deepEqual(clone(ui.api.workflowDslFromGraph()), expected); assert.deepEqual(clone(ui.api.source), source);
  assert.equal(ui.api.hasUnsavedGraphDraft(), true);
});

test('discard does not commit late form values, dirty an unchanged graph, or affect a replacement', () => {
  const ui = setup(), one = ui.node(ui.targets[0].id);
  const discard = ui.elements.get('discard-pending-edit'), url = ui.elements.get('node-http-url');
  ui.api.renderInspector(one);
  url.value = 'not a URL'; url.listeners.input();
  url.value = 'https://example.invalid/autofill';
  discard.click();
  assert.equal(url.value, ''); assert.equal(ui.focused.at(-1), 'node-http-url');
  assert.equal(ui.api.hasUnsavedGraphDraft(), false);
  assert.deepEqual(clone(ui.api.workflowDslFromGraph()), ui.workflow);
  url.value = 'not a URL'; url.listeners.input();
  ui.api.loadDocument(ui.workflow, 'replacement'); discard.click();
  assert.equal(discard.hidden, true); assert.equal(ui.api.selected, null);
  assert.deepEqual(clone(ui.api.workflowDslFromGraph()), ui.workflow);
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
test('inspect selects the checked occurrence of repeated mapping text, only in a matching configuration', () => {
  const ui = setup(), doc = clone(ui.workflow);
  const [action, assertion] = ui.targets.map(t => doc.nodes.find(n => n.id === t.id));
  const from = '/input/a"😀', to = '/body/duplicate';
  for (const [node, kind] of [[action,'http'], [assertion,'http_assert']]) {
    node.connector = {id:kind, kind, request:{url:'https://example.invalid', input_mapping:[{from,to},{from,to}]}};
  }
  assertion.connector.assertions = [{path:'/ok', equals:true}];
  ui.api.loadDocument(doc,'repeated mapping fields');
  const before = clone(ui.api.graph.serialize()), inspect = ui.api.requestNavigator();
  for (const [node, id] of [[action,'node-http-config'],[assertion,'node-assertion-config']]) {
    const field = ui.elements.get(id), details = {open:false};
    let selection;
    field.closest = () => details;
    field.setSelectionRange = (start, end) => {selection = [start, end];};
    for (const [code,literal] of [['required_mapping_input_missing',from],['http_body_parent_invalid',to]]) {
      assert.equal(inspect(node.id,code,1),true);
      assert.equal(ui.focused.at(-1),id); assert.equal(details.open,true);
      const expected = JSON.stringify(literal), start = field.value.lastIndexOf(expected);
      assert.ok(start > field.value.indexOf(expected)); assert.deepEqual(selection,[start,start+expected.length]);
    }
  }
  assert.deepEqual(clone(ui.api.graph.serialize()),before); assert.deepEqual(clone(ui.api.source),doc);
  ui.node(action.id).properties.connector.request.input_mapping[1].from = '/input/another';
  const focusCount = ui.focused.length;
  assert.equal(inspect(action.id,'required_mapping_input_missing',1),false); // Old snapshot.
  assert.equal(ui.focused.length,focusCount);
  assert.equal(ui.api.requestNavigator()(action.id,'required_mapping_input_missing',1),'review-mappings');
  assert.equal(ui.focused.at(-1),'restore-request-fields'); // Not a mismatched literal.
  assert.equal(ui.node(action.id).properties.connector.request.input_mapping[1].from,'/input/another');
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
test('finding the next request admits a late edit and continues past the repaired middle node', () => {
  const ui = setup(), doc = clone(ui.workflow);
  const third = doc.nodes.find(n => n.type === 'step');
  third.type = 'tool_call'; third.connector = {id:'http',kind:'http'};
  const url = ui.elements.get('node-http-url'), fixed = 'https://example.invalid/middle';
  for (const sendInput of [true, false]) {
    ui.api.loadDocument(doc, 'three missing URLs');
    const [a,b] = ui.targets.map(t => ui.node(t.id));
    ui.api.renderInspector(b); url.value = fixed;
    if (sendInput) url.listeners.input();
    ui.button.click();
    assert.equal(ui.api.selected.properties.workflow_node_id, third.id);
    assert.equal(b.properties.connector.request.url, fixed);
    assert.match(ui.elements.get('http-draft-notice').textContent, /2 HTTP tool requests/);
    ui.button.click(); assert.equal(ui.api.selected, a);
    const expected = clone(doc); expected.nodes.find(n => n.id === ui.targets[1].id).connector.request = {url:fixed};
    assert.deepEqual(clone(ui.api.workflowDslFromGraph()), expected);
  }
  assert.deepEqual(clone(ui.api.source), doc);
});

test('navigation retains a late invalid form, and accepts a late undo of that pending edit', () => {
  const ui = setup(), [a,b] = ui.targets.map(t => ui.node(t.id));
  const body = ui.elements.get('node-http-body'), url = ui.elements.get('node-http-url');
  ui.button.click(); body.value = '{'; url.value = 'https://example.invalid/proposed';
  ui.button.click(); assert.equal(ui.api.selected, b);
  assert.throws(() => ui.api.workflowDslFromGraph(), /pending invalid input/i);
  ui.button.click(); assert.equal(ui.api.selected, a);
  assert.equal(body.value, '{'); assert.equal(url.value, 'https://example.invalid/proposed');
  assert.equal(a.properties.connector.request, undefined);
  body.value = ''; url.value = '';
  ui.button.click();
  assert.deepEqual(clone(ui.api.workflowDslFromGraph()), ui.workflow);
});

test('switching the inspector captures outgoing text but removal and replacement discard it', () => {
  const ui = setup(), [a,b] = ui.targets.map(t => ui.node(t.id));
  const url = ui.elements.get('node-http-url'), body = ui.elements.get('node-http-body');
  ui.api.renderInspector(a); url.value = 'https://example.invalid/edited'; ui.api.renderInspector(null);
  assert.equal(a.properties.connector.request.url, 'https://example.invalid/edited');
  ui.api.renderInspector(a); body.value = '{'; ui.api.renderInspector(b);
  assert.throws(() => ui.api.workflowDslFromGraph(), /pending invalid input/i);
  ui.api.renderInspector(a); assert.equal(body.value, '{');
  body.value = 'still invalid'; ui.api.graph.remove(a);
  assert.equal(ui.elements.get('review-pending-edit').hidden, true);
  ui.api.renderInspector(b); url.value = 'https://example.invalid/discard';
  ui.api.loadDocument(ui.workflow, 'replacement with the same IDs');
  assert.deepEqual(clone(ui.api.workflowDslFromGraph()), ui.workflow);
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

test('the read-only Endpoint owns its source correction even when the picker previews another node', () => {
  const ui = setup(), doc = clone(ui.workflow);
  const [action, check] = ui.targets.map(t => doc.nodes.find(n => n.id === t.id));
  action.metadata = {source:{kind:'ordered_step',line:8}};
  check.metadata = {source:{kind:'ordered_step',line:22,file:'private-name',text:'private-original'}};
  check.connector = {id:'http_assert',kind:'http_assert',request:{url:'HTTPS://private.invalid'},
    assertions:[{path:'/ready',equals:true}]};
  ui.api.loadDocument(doc, 'mismatched visual URL');
  const visual = ui.node(check.id), endpoint = ui.elements.get('node-assertion-url');
  const feedback = ui.elements.get('assertion-url-feedback'), picker = ui.elements.get('http-request-choice');
  visual.properties.connector.request.url = 'https://visual.invalid';
  ui.api.renderInspector(visual);
  const description = feedback.textContent;
  assert.equal(feedback.hidden, false); assert.match(description, /Use lowercase/);
  assert.ok(description.includes('/nodes/' + doc.nodes.indexOf(check) + '/connector/request/url (recorded Skill line 22)'));
  assert.doesNotMatch(description, /private|visual\.invalid|line 8/);
  assert.equal(endpoint.value, 'HTTPS://private.invalid');
  assert.equal(endpoint.attributes['aria-invalid'], 'true');
  assert.equal(endpoint.attributes['aria-describedby'], 'assertion-url-feedback assertion-edit-hint');
  picker.value = picker.children[1].value; picker.listeners.change();
  assert.match(ui.elements.get('http-draft-notice').textContent, /Chosen HTTP action:.*line 8/);
  assert.equal(feedback.textContent, description);
  assert.deepEqual(clone(ui.api.source), doc);

  // A matching ID alone is not enough to attribute an editor repair to source.
  visual.properties.connector.id = 'manual'; ui.api.refreshHttpDraftNotice();
  assert.equal(feedback.hidden, true); assert.equal(feedback.textContent, '');
  assert.equal(endpoint.attributes['aria-describedby'], 'assertion-edit-hint');
  check.connector.request.url = 'https://example.invalid';
  ui.api.loadDocument(doc, 'corrected source'); ui.api.renderInspector(ui.node(check.id));
  assert.equal(feedback.hidden, true); assert.notEqual(endpoint.attributes['aria-invalid'], 'true');
  assert.equal(endpoint.attributes['aria-describedby'], 'assertion-edit-hint');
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
  const local = ui.elements.get('assertion-url-feedback');
  assert.equal(local.hidden,false); assert.match(local.textContent,/Graph preview only.*URL with a host/);
  assert.doesNotMatch(local.textContent,/Source field:|recorded Skill line/i);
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

test('restoring omitted fields and replacing different mappings are separate choices', () => {
  const ui = setup(), {doc, id, visual} = omittedRequestGraph();
  const source = doc.extra.source_workflow.nodes.find(n => n.id === id).connector.request;
  const wrong = [{from:'/input/unreviewed',to:'/query/only'}];
  visual.request.input_mapping = wrong;
  ui.api.loadDocument(doc,'both problems');
  const restore=ui.elements.get('restore-request-fields');
  ui.elements.get('review-request-omissions').click();
  assert.equal(restore.textContent,'Restore missing fields from DSL');
  restore.click();
  const live=ui.node(id).properties.connector;
  assert.deepEqual(clone(live.request.input_mapping),wrong);
  assert.equal(restore.textContent,'Use DSL mappings in graph'); assert.equal(ui.focused.at(-1),restore.id);
  const body=ui.elements.get('node-http-body'); body.value='{'; restore.click();
  assert.equal(restore.disabled,true);assert.equal(body.value,'{');
  assert.deepEqual(clone(ui.node(id).properties.connector.request.input_mapping),wrong);
  body.value='{"edited":true}'; body.listeners.input(); restore.click();
  const fixed=ui.node(id).properties.connector.request;
  assert.deepEqual(clone(fixed.input_mapping),source.input_mapping);assert.notEqual(fixed.input_mapping,source.input_mapping);
  assert.deepEqual(clone(fixed.body),{edited:true}); assert.equal(restore.hidden,true);
});

test('typing does not reread another node’s mappings; reviewing the graph compares them afresh', () => {
  const ui=setup(), doc=clone(ui.workflow), [a,b]=ui.targets;
  for (const t of [a,b]) doc.nodes.find(n=>n.id===t.id).connector.request={
    url:'https://example.invalid',input_mapping:[{from:'/input/id',to:'/query/id'}]};
  ui.api.loadDocument(doc,'matched maps');
  let reads=0;
  const entries=ui.node(b.id).properties.connector.request.input_mapping;
  entries[0]=new Proxy(entries[0],{ownKeys(value){reads++;return Reflect.ownKeys(value);}});
  ui.api.renderInspector(ui.node(a.id)); assert.ok(reads>0); reads=0;
  const url=ui.elements.get('node-http-url'); url.value+='?updated'; url.listeners.input();
  assert.equal(reads,0);
  entries[0].from='/input/changed-in-place'; ui.api.refreshHttpDraftNotice();
  const review=ui.elements.get('review-request-omissions');
  assert.equal(review.hidden,false);review.click();assert.equal(ui.api.selected,ui.node(b.id));
});

test('matching the full graph connector preserves late form edits and never crosses an invalid one', () => {
  const ui=setup(), doc=clone(ui.workflow), id=ui.targets[0].id;
  const node=doc.nodes.find(n=>n.id===id);
  node.connector.request={url:'https://example.invalid/original',timeout_ms:'3000'};
  node.connector.credentials=[{target:'header',name:'Authorization',handle:'source-handle'}];
  ui.api.loadDocument(doc,'checked source');
  const live=ui.node(id);
  live.properties.connector.credentials[0].handle='graph-only-handle';
  ui.api.renderInspector(live);
  const restore=ui.elements.get('restore-request-fields'), url=ui.elements.get('node-http-url');
  const body=ui.elements.get('node-http-body');
  assert.equal(restore.textContent,'Match graph connector to DSL');
  body.value='{';restore.click();
  assert.equal(restore.disabled,true);assert.equal(body.value,'{');
  assert.equal(live.properties.connector.credentials[0].handle,'graph-only-handle');
  body.value='null';body.listeners.input();url.value='https://example.invalid/revised';
  restore.click();
  assert.equal(restore.hidden,true);assert.equal(ui.focused.at(-1),'node-http-url');
  assert.deepEqual(clone(live.properties.connector.credentials),node.connector.credentials);
  assert.notEqual(live.properties.connector.credentials,ui.api.source.nodes.find(n=>n.id===id).connector.credentials);
  assert.deepEqual(clone(live.properties.connector.request),{url:url.value,body:null,timeout_ms:'3000'});
  assert.equal(url.value,'https://example.invalid/revised');
  assert.deepEqual(clone(ui.api.source),doc);
});

test('reviewing another incomplete graph request preserves late fields and skips the repaired middle node', () => {
  const ui = setup(), doc = clone(ui.workflow);
  const third = doc.nodes.find(n => n.type === 'step');
  third.type = 'tool_call'; third.connector = {id:'http',kind:'http'};
  const ids = [...ui.targets.map(n => n.id), third.id];
  for (const id of ids) doc.nodes.find(n => n.id === id).connector.request = {url:'https://example.invalid/source', body:null};
  ui.api.loadDocument(doc, 'three incomplete graph requests');
  for (const id of ids) delete ui.node(id).properties.connector.request.url;
  ui.api.renderInspector(ui.node(ids[1]));
  ui.elements.get('node-http-url').value = 'https://example.invalid/reviewed';
  ui.elements.get('review-request-omissions').click();
  assert.equal(ui.api.selected.properties.workflow_node_id, third.id);
  assert.equal(ui.node(ids[1]).properties.connector.request.url, 'https://example.invalid/reviewed');
  for (const id of [ids[0], ids[2]]) assert.deepEqual(clone(ui.node(id).properties.connector.request), {body:null});
  assert.deepEqual(clone(ui.api.source), doc);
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
      const correction = issue === 'scheme_case' ? /lowercase.*http:\/\/.*https:\/\//i
        : issue === 'port_syntax' ? /compatibility across Python versions.*65535/
        : issue === 'port_range' ? /0.*65535/ : /username.*password/i;
      assert.match(feedback.textContent, correction);
      ui.button.click(); assert.equal(ui.focused.at(-1), 'node-assertion-url');
      for (const id of ['http-draft-notice','node-execution-note','assertion-url-feedback']) {
        const text = ui.elements.get(id).textContent;
        assert.match(text, correction); assert.doesNotMatch(text, /example\.invalid|author:placeholder|\[::1\]/);
        if (issue === 'port_syntax') assert.doesNotMatch(text, /will fail/i);
      }
    } else {
      ui.api.renderInspector(ui.node(assertion.id));
      assert.equal(ui.elements.get('assertion-url-feedback').hidden, true);
    }
    assert.deepEqual(clone(ui.api.workflowDslFromGraph()), document, url);
  }
});

test('literal URL size uses UTF-8 bytes on actions and assertions, without changing exports', () => {
  const ui = setup(), doc = clone(ui.workflow), limit = 16384;
  const [action,check] = ui.targets.map(t => doc.nodes.find(n => n.id === t.id));
  check.connector = {id:'http_assert',kind:'http_assert',assertions:[{path:'/ok',equals:true}]};
  const prefix = 'https://example.invalid/path?query=keep#';
  for (const glyph of ['x','审','🌍']) {
    const n = Math.floor((limit-prefix.length)/Buffer.byteLength(glyph));
    const base = prefix + glyph.repeat(n) + 'x'.repeat(limit-prefix.length-n*Buffer.byteLength(glyph));
    for (const [url, over] of [[base,false],[base+'x',true]]) {
      assert.equal(Buffer.byteLength(url),limit+Number(over));
      action.connector.request = {url}; check.connector.request = {url};
      ui.api.loadDocument(doc,'byte limit'); ui.api.renderInspector(ui.node(action.id));
      const hint = ui.elements.get('http-url-feedback'), notice = ui.elements.get('http-draft-notice');
      assert.equal(hint.hidden,!over,glyph); assert.equal(ui.button.hidden,!over,glyph);
      if (over) {
        assert.match(hint.textContent,/16,384 UTF-8 bytes.*fragment/i);
        assert.match(notice.textContent,/URL correction/); assert.doesNotMatch(notice.textContent,/example\.invalid|query=keep/);
        ui.button.click(); assert.equal(ui.focused.at(-1),'node-assertion-url');
        assert.match(ui.elements.get('node-execution-note').textContent,/16,384 UTF-8 bytes/);
      }
      assert.deepEqual(clone(ui.api.workflowDslFromGraph()),doc);
    }
  }
});

test('correcting the scheme or length updates the field immediately, without truncating an editable URL', () => {
  const ui = setup(), doc = clone(ui.workflow);
  const [one,two] = ui.targets.map(t => doc.nodes.find(n => n.id === t.id));
  two.connector.request = {url:'https://example.invalid/other'};
  ui.api.loadDocument(doc,'repair'); ui.button.click();
  const url = ui.elements.get('node-http-url'), notice = ui.elements.get('http-draft-notice');
  const edit = value => {url.value=value; url.listeners.input();};
  edit('Https://example.invalid/KeepCase');
  assert.match(notice.textContent,/lowercase/i);
  assert.match(ui.elements.get('validation-list').children[0].textContent,/lowercase/i);
  assert.throws(()=>ui.api.workflowDslFromGraph(),/pending invalid/i);
  const exact = 'https://example.invalid/KeepCase?term='.padEnd(16384,'x');
  edit(exact+'x'); assert.match(notice.textContent,/16,384 UTF-8 bytes/);
  assert.equal(ui.node(one.id).properties.connector.request.url,exact+'x');
  edit(exact); assert.equal(ui.button.hidden,true); assert.match(notice.textContent,/No missing HTTP/);
  assert.equal(clone(ui.api.workflowDslFromGraph()).nodes.find(n=>n.id===one.id).connector.request.url,exact);
  assert.deepEqual(clone(ui.api.source),doc);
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
