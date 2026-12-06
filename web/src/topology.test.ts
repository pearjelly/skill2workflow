import { strict as assert } from "node:assert";
import { test } from "node:test";
import {
  ports,
  setTransition,
  removeNode,
  replaceNode,
  type Workflow,
} from "./topology.ts";

const draft: Workflow = {
  schema_version: "0.2.0",
  entry: "route",
  workflow: { id: "sample", version: "1" },
  nodes: [
    {
      id: "route",
      title: "Route",
      type: "decision",
      branches: [{ when: { path: "/input/high", equals: true }, to: "yes" }],
      default: "no",
    },
    { id: "yes", title: "Yes", type: "end" },
    { id: "no", title: "No", type: "end" },
  ],
  edges: [
    {
      id: "branch",
      from: "route",
      to: "yes",
      label: "branch_0",
      condition: { expr: "preserved" },
    },
    { id: "default", from: "route", to: "no", label: "default" },
  ],
};
test("a port edit retargets exactly its canonical DSL transition and edge", () => {
  const changed = setTransition(draft, "route", "branch_0", "no");
  assert.deepEqual(ports(changed.nodes[0]), [
    ["branch_0", "no"],
    ["default", "no"],
  ]);
  assert.deepEqual(changed.edges, [
    { ...draft.edges[0], to: "no" },
    draft.edges[1],
  ]);
  assert.deepEqual(draft.nodes[0].branches![0].to, "yes");
});
test("a node edit updates transitions and preserves unrelated edge metadata", () => {
  const replaced = replaceNode(draft, { ...draft.nodes[0], default: "yes" });
  assert.deepEqual(replaced.edges, [
    draft.edges[0],
    { ...draft.edges[1], to: "yes" },
  ]);
});
test("deleting a target clears references and leaves an editable incomplete branch", () => {
  const changed = removeNode(draft, "yes");
  assert.equal(changed.nodes[0].branches![0].to, "");
  assert.equal(changed.nodes[0].default, "no");
  assert.deepEqual(changed.edges, [draft.edges[1]]);
});
test("fan-out edges retain independent targets and metadata when retitled or rewired", () => {
  const branches = ["yes", "no", ...Array.from({length: 62}, (_, i) => "child_" + i)];
  const group = {...draft.nodes[0], type: "parallel", branches, on_success: "join"};
  let reads = 0;
  const edges = branches.map((target, i) => ({
    id: "fork_" + i, from: group.id, get to() { reads++; return target; },
    ...(i === 0 ? {condition: null} : i > 1 ? {condition: {guard: i}} : {}),
  }));
  const join = {id: "c", from: group.id, to: "join", label: "next"};
  const nodes = [group, ...[...branches, "join"].map(id => ({id, title: id, type: "end"}))];
  const result = setTransition({...draft, nodes, edges: [...edges, join]}, group.id, "parallel_0", "join");
  assert.deepEqual(result.nodes[0].branches, ["join", ...branches.slice(1)]);
  assert.deepEqual(result.edges, [{...edges[0], to: "join"}, ...edges.slice(1), join]);
  assert.ok(reads <= edges.length * 3, `read ${reads} destinations for ${edges.length} wires`);
});

test("legacy next labels follow their destination while modern next labels identify the success port", () => {
  const step = {id: "task", type: "tool_call", title: "Task", on_success: "yes",
    on_failure: "no", on_fallback: "no"};
  const flow = {...draft, nodes: [step, ...draft.nodes.slice(1)], edges: [
    {id: "continue", from: "task", to: "yes", label: "success"},
    {id: "recover", from: "task", to: "no", label: "next", extension: {review: true}},
  ]};
  assert.deepEqual(replaceNode(flow, {...step, title: "Edited"}).edges, flow.edges);
  const result = setTransition(flow, "task", "fallback", "yes");
  assert.deepEqual(result.edges.find(e => e.id === "recover"), {...flow.edges[1], to: "yes"});
  assert.equal(result.edges.find(e => e.id === "continue")?.to, "yes");
  const modern = {...flow, schema_version: "0.3.0", nodes: [
    {...step, on_success: "no"}, ...flow.nodes.slice(1),
  ]};
  const reconnected = setTransition(modern, "task", "next", "yes");
  assert.equal(reconnected.edges.find(e => e.id === "recover")?.to, "yes");
});

test("a topology edit preserves all conditioned edges on the same declared port", () => {
  const extra = {...draft.edges[0], id: "second-condition", condition: {flag: true}};
  const flow = {...draft, edges: [...draft.edges, extra]};
  const result = setTransition(flow, "route", "branch_0", "no");
  assert.deepEqual(result.edges, [{...draft.edges[0], to: "no"}, draft.edges[1], {...extra, to: "no"}]);
});

test("removing a shared branch target copies a fan-out draft in linear space", () => {
  let allocated = 0;
  class Branches extends Array<string> {
    constructor(length: number) { super(length); allocated += length; }
  }
  const branches = new Branches(64).fill("yes");
  const group = {...draft.nodes[0], type: "parallel", branches, on_fallback: "yes"};
  const flow = {...draft, nodes: [group, ...draft.nodes.slice(1)]};
  allocated = 0;
  const result = removeNode(flow, "yes");
  assert.deepEqual([...result.nodes[0].branches!], Array(64).fill(""));
  assert.equal("on_fallback" in result.nodes[0], false);
  assert.equal(branches.every(target => target === "yes"), true);
  assert.ok(allocated <= 3 * branches.length, `copied ${allocated} array slots for ${branches.length} branches`);
});
