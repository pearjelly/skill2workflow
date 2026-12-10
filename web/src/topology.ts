/** Graph edits always produce Workflow DSL. Canvas positions are view state. */
export interface WorkflowNode {
  id: string;
  type: string;
  title: string;
  on_success?: string;
  on_failure?: string;
  on_fallback?: string;
  default?: string;
  branches?: (string | { to: string; when: unknown })[];
  body?: string;
  [key: string]: unknown;
}
export interface Edge {
  id: string;
  from: string;
  to: string;
  label?: string;
  [key: string]: unknown;
}
export interface Workflow {
  schema_version: string;
  entry: string;
  workflow: { id: string; version: string; [key: string]: unknown };
  nodes: WorkflowNode[];
  edges: Edge[];
  [key: string]: unknown;
}

type TargetField = "on_success" | "on_failure" | "on_fallback" | "default" | "body";
type Port = [label: string, target: string, location: TargetField | number];

export function portLocations(node: WorkflowNode): Port[] {
  if (node.type === "end" || node.type === "failure") return [];
  const field = (name: string, key: TargetField): Port => [name, node[key] || "", key];
  const numbered: Port[] = (node.branches || []).map((branch, i) => [
    (node.type === "parallel" ? "parallel_" : "branch_") + i, typeof branch === "string" ? branch : branch.to, i,
  ]);
  if (node.type === "decision") return [...numbered, field("default", "default")];
  const result = [field("next", "on_success")];
  if (node.type !== "start") result.push(field("failure", "on_failure"));
  if (node.type === "tool_call" || node.on_fallback) result.push(field("fallback", "on_fallback"));
  if (node.type === "parallel") result.push(...numbered);
  if (node.type === "for_each") result.push(field("body", "body"));
  return result;
}
export function ports(node: WorkflowNode): [string, string][] {
  return portLocations(node).map(([name, target]) => [name, target]);
}
function edgePorts(ports: [string, string][], version: string) {
  const named = new Map(ports.filter(([, target]) => target));
  // Mixed historical labels resolve shared destinations to the last declared port.
  const byTarget = new Map(Array.from(named, ([name, target]) => [target, name]));
  const first = named.keys().next().value || "next";
  return (edge: Edge) => {
    const label = edge.label?.toLowerCase();
    const name = label === "success" ? "next" : label === "next" && version !== "0.3.0" ? undefined : label;
    return name && named.has(name) ? name : byTarget.get(edge.to) ?? first;
  };
}
function freshId(used: Set<string>, stem: string) {
  let id = stem;
  for (let i = 2; used.has(id); i++) id = `${stem}_${i}`;
  return id;
}
export function addNode(workflow: Workflow, type: string): [Workflow, string] {
  const id = freshId(new Set(workflow.nodes.map((n) => n.id)), type);
  const node: WorkflowNode = { id, type, title: type.replaceAll("_", " ") };
  if (type === "decision")
    Object.assign(node, {
      branches: [{ when: { path: "/input/approved", equals: true }, to: "" }],
      default: "",
    });
  if (type === "parallel") node.branches = ["", ""];
  if (type === "for_each")
    Object.assign(node, {
      items: "/input/items",
      body: "",
      max_concurrency: 2,
      max_items: 32,
    });
  if (type === "wait_signal") node.signal = "continue";
  if (type === "timer") node.delay_ms = 1000;
  return [{ ...workflow, nodes: [...workflow.nodes, node] }, id];
}
export function replaceNode(
  workflow: Workflow,
  updated: WorkflowNode,
): Workflow {
  const original = workflow.nodes.find((n) => n.id === updated.id);
  if (!original) throw new Error("Choose a node in this workflow.");
  const nodes = workflow.nodes.map((node) => node === original ? updated : node);
  const originalPorts = ports(original);
  const updatedPorts = ports(updated);
  if (originalPorts.length === updatedPorts.length && originalPorts.every(
    ([name, target], i) => updatedPorts[i][0] === name && updatedPorts[i][1] === target,
  )) return {...workflow, nodes};
  const resolvePort = edgePorts(originalPorts, workflow.schema_version);
  const targets = new Map(updatedPorts);
  const edges: Edge[] = [];
  const seen = new Set<string>();
  const used = new Set(workflow.edges.map((e) => e.id));
  for (const edge of workflow.edges) {
    if (edge.from !== original.id) {
      edges.push(edge);
      continue;
    }
    const port = resolvePort(edge);
    const target = targets.get(port);
    if (target) {
      seen.add(port);
      edges.push({ ...edge, to: target });
    }
  }
  for (const [port, target] of targets) {
    if (target && !seen.has(port)) {
      const id = freshId(used, `edge_${updated.id}_${port}`);
      used.add(id);
      edges.push({
        id,
        from: updated.id,
        to: target,
        label: port,
        condition: null,
      });
    }
  }
  return {
    ...workflow,
    nodes,
    edges,
  };
}

function updateTargets(node: WorkflowNode, change: (name: string, current: string) => string | undefined) {
  let result = node;
  for (const [name, current, location] of portLocations(node)) {
    const next = change(name, current);
    if (next === undefined) continue;
    if (result === node) result = {...node};
    if (typeof location === "number") {
      if (result.branches === node.branches) result.branches = node.branches!.slice();
      const original = node.branches![location];
      result.branches![location] = typeof original === "string" ? next : {...original, to: next};
    } else if (next) result[location] = next;
    else delete result[location];
  }
  return result;
}

export function setTransition(workflow: Workflow, source: string, port: string, target: string): Workflow {
  const node = workflow.nodes.find(n => n.id === source);
  const next = node && updateTargets(node, name => name === port ? target : undefined);
  if (!next || next === node || (target && !workflow.nodes.some(n => n.id === target)))
    throw Error("The selected connection no longer exists.");
  return replaceNode(workflow, next);
}
export function removeNode(workflow: Workflow, id: string): Workflow {
  return {
    ...workflow,
    entry: workflow.entry === id ? "" : workflow.entry,
    nodes: workflow.nodes.filter(n => n.id !== id).map(node =>
      updateTargets(node, (_, target) => target === id ? "" : undefined)),
    edges: workflow.edges.filter(edge => edge.from !== id && edge.to !== id),
  };
}
