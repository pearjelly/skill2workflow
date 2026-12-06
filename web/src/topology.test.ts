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
  const group = {
    ...draft.nodes[0],
    type: "parallel",
    branches: ["yes", "no"],
    on_success: "join",
  };
  const dsl = {
    ...draft,
    nodes: [
      group,
      ...draft.nodes.slice(1),
      { id: "join", title: "Join", type: "end" },
    ],
    edges: [
      { id: "a", from: "route", to: "yes", condition: null },
      { id: "b", from: "route", to: "no" },
      { id: "c", from: "route", to: "join", label: "next" },
    ],
  };
  const changed = setTransition(dsl, "route", "parallel_0", "join");
  assert.deepEqual(changed.nodes[0].branches, ["join", "no"]);
  assert.deepEqual(changed.edges[0], { ...dsl.edges[0], to: "join" });
  assert.equal(changed.edges[1].to, "no");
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
