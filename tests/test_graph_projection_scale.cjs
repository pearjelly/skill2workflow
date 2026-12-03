const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

const root = path.resolve(__dirname, '..');
const app = fs.readFileSync(path.join(root, 'web/app.js'), 'utf8');

function editor() {
  const context = vm.createContext({window: {addEventListener() {}}});
  vm.runInContext(app.replace(/\}\)\(\);\s*$/, 'window.project = workflowDslToLiteGraph;})();'), context);
  return context;
}

test('editor projection retains the packaged link identities and input/output ports', () => {
  const {window} = editor();
  const fixtures = path.join(root, 'examples/workflows');
  const read = name => JSON.parse(fs.readFileSync(path.join(fixtures, name), 'utf8'));
  const ports = graph => graph.nodes.map(node => [node.inputs, node.outputs]);
  for (const name of fs.readdirSync(fixtures).filter(name => name.endsWith('.workflow.json'))) {
    const graph = JSON.parse(JSON.stringify(window.project(read(name))));
    const saved = read(name.replace('.workflow.json', '.litegraph.json'));
    assert.deepEqual(graph.links, saved.links, name);
    assert.equal(graph.last_link_id, saved.last_link_id, name);
    assert.deepEqual(ports(graph), ports(saved), name);
  }
});

test('many incoming failure links do not repeatedly scan nodes or prior links', () => {
  const context = editor();
  context.count = 256;
  const work = vm.runInContext(`(() => {
    const nodes = Array.from({length: count}, (_, i) => ({id: 'r' + i, type: 'step', on_failure: 'failure'}));
    const edges = nodes.map(node => ({from: node.id, to: 'failure', label: 'failure'}));
    nodes.push({id: 'failure', type: 'failure'});
    edges.splice(1, 0, {from: 'missing', to: 'failure'}, {from: 'r0', to: 'missing'});
    let visits = 0;
    // Count callback visits inside this isolated editor context.
    for (const method of ['find', 'filter']) {
      const original = Array.prototype[method];
      Array.prototype[method] = function (callback, receiver) {
        return original.call(this, (...args) => {
          visits++;
          return callback.apply(receiver, args);
        });
      };
    }
    const graph = window.project({nodes, edges});
    return {
      visits,
      slots: graph.links.map(link => link[4]),
      inputs: graph.nodes[count].inputs.map(port => port.link),
    };
  })()`, context);
  const expectedSlots = Array.from({length: context.count}, (_, index) => index);
  assert.deepEqual(Array.from(work.slots), expectedSlots);
  assert.deepEqual(Array.from(work.inputs), expectedSlots.map(index => index + 1));
  assert.ok(work.visits < 12 * context.count, 'unexpected full-array scans: ' + work.visits);
});

test('view of duplicate IDs still uses first source ports and last graph ID', () => {
  const graph = editor().window.project({
    nodes: [
      {id: 'dup', on_success: 'end', on_failure: 'failed'},
      {id: 'dup', on_success: 'end'},
      {id: 'end'},
      {id: 'failed'},
    ],
    edges: [{from: 'dup', to: 'failed'}],
  });
  assert.deepEqual(Array.from(graph.links[0]), [1, 2, 1, 4, 0, 'flow']);
});
