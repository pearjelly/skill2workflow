const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

const root = path.resolve(__dirname, '..');
const app = fs.readFileSync(path.join(root, 'web/app.js'), 'utf8');
function editor() {
  const ctx = vm.createContext({window:{addEventListener() {}}});
  require('./load_editor_json.js')(ctx);
  vm.runInContext(app.replace(/\}\)\(\);\s*$/, 'window.project=workflowDslToLiteGraph;window.normalize=normalizeDocument;})();'), ctx);
  return ctx;
}

test('editor projection retains the packaged link identities and input/output ports', () => {
  const ctx = editor(), fixtures = path.join(root, 'examples/workflows');
  for (const name of fs.readdirSync(fixtures).filter(n => n.endsWith('.workflow.json'))) {
    const graph = ctx.window.project(JSON.parse(fs.readFileSync(path.join(fixtures, name))));
    const saved = JSON.parse(fs.readFileSync(path.join(fixtures, name.replace('.workflow.json', '.litegraph.json'))));
    for (const field of ['links', 'last_link_id']) assert.deepEqual(JSON.parse(JSON.stringify(graph[field])), saved[field], name);
    assert.deepEqual(JSON.parse(JSON.stringify(graph.nodes.map(n => [n.inputs,n.outputs]))),
      saved.nodes.map(n => [n.inputs,n.outputs]), name);
  }
});

test('many incoming failure links do not repeatedly scan nodes or prior links', () => {
  const ctx = editor();
  const work = vm.runInContext(`(() => {
    const n = 256, nodes = Array.from({length:n}, (_, i) => ({id:'r'+i, type:'step', on_failure:'failure'}));
    const edges = nodes.map(n => ({from:n.id,to:'failure',label:'failure'}));
    nodes.push({id:'failure',type:'failure'});
    edges.splice(1, 0, {from:'missing',to:'failure'}, {from:'r0',to:'missing'});
    let visits = 0;
    // Count elements visited in these scoped scans, not elapsed browser time.
    for (const method of ['find','filter']) {
      const original = Array.prototype[method];
      Array.prototype[method] = function(fn, receiver) {
        return original.call(this, (...args) => { visits++; return fn.apply(receiver,args); });
      };
    }
    const graph = window.project({nodes,edges});
    return {visits, slots:graph.links.map(link => link[4]), inputs:graph.nodes[n].inputs.map(p=>p.link)};
  })()`, ctx);
  assert.deepEqual(Array.from(work.slots),Array.from({length:256},(_,i)=>i));
  assert.deepEqual(Array.from(work.inputs),Array.from({length:256},(_,i)=>i+1));
  assert.ok(work.visits < 12 * 256, 'unexpected full-array scans: ' + work.visits);
});

test('canvas admission uses the renderer limit for DSL and saved graphs, not an execution limit', () => {
  const ctx = editor();
  ctx.LiteGraph = {MAX_NUMBER_OF_NODES: 3};
  for (const header of [{workflow:{},edges:[]},{version:'skill2workflow-litegraph-0.1.0',links:[]}]) {
    const nodes = Array.from({length:3},(_,i)=>({id:'n'+i,type:'step'}));
    assert.doesNotThrow(() => ctx.window.normalize({...header,nodes}));
    assert.throws(() => ctx.window.normalize({...header,nodes:[...nodes,{id:'last',type:'end'}]}),
      /4 nodes.*canvas limit is 3.*CLI.*explain.*--node-page 1/i);
  }
});

test('view of duplicate IDs still uses first source ports and last graph ID', () => {
  const graph = editor().window.project({nodes:[
    {id:'dup', on_success:'end', on_failure:'failed'}, {id:'dup', on_success:'end'},
    {id:'end'}, {id:'failed'}], edges:[{from:'dup',to:'failed'}]});
  assert.deepEqual(Array.from(graph.links[0]), [1,2,1,4,0,'flow']);
});
