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

const transitionKeys = {
  next: "on_success",
  failure: "on_failure",
  fallback: "on_fallback",
} as const;
export function ports(node: WorkflowNode): [string, string][] {
  if (node.type === "end" || node.type === "failure") return [];
  const branches: [string, string][] = (node.branches || []).map(
    (branch, i) => [
      `${node.type === "parallel" ? "parallel" : "branch"}_${i}`,
      typeof branch === "string" ? branch : branch.to,
    ],
  );
  if (node.type === "decision")
    return [...branches, ["default", node.default || ""]];
  const result: [string, string][] = [["next", node.on_success || ""]];
  if (node.type !== "start") result.push(["failure", node.on_failure || ""]);
  if (node.type === "tool_call" || node.on_fallback)
    result.push(["fallback", node.on_fallback || ""]);
  if (node.type === "parallel") result.push(...branches);
  if (node.type === "for_each") result.push(["body", node.body || ""]);
  return result;
}

function edgePort(edge: Edge, declared: [string, string][], version: string): string {
  // Historical "next" labels also appear on fallback and failure links.
  const label = edge.label?.toLowerCase();
  const named = label === "success" ? "next" : label === "next" && version !== "0.3.0" ? undefined : label;
  for (const [name] of declared) if (name === named) return name;
  for (let i = declared.length - 1; i >= 0; i--)
    if (declared[i][1] === edge.to) return declared[i][0];
  return declared[0]?.[0] || "next";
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
  const declared = originalPorts.filter(([, target]) => target);
  const targets = new Map(updatedPorts);
  const edges: Edge[] = [];
  const seen = new Set<string>();
  const used = new Set(workflow.edges.map((e) => e.id));
  for (const edge of workflow.edges) {
    if (edge.from !== original.id) {
      edges.push(edge);
      continue;
    }
    const port = edgePort(edge, declared, workflow.schema_version);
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

function withTarget(
  node: WorkflowNode,
  port: string,
  target: string,
): WorkflowNode {
  if (
    /^(?:branch|parallel)_/.test(port) &&
    (node.type === "decision" || node.type === "parallel")
  ) {
    const index = Number(port.split("_")[1]);
    return {
      ...node,
      branches: node.branches!.map((b, i) =>
        i === index
          ? typeof b === "string"
            ? target
            : { ...b, to: target }
          : b,
      ),
    };
  }
  const key =
    port === "body"
      ? "body"
      : port === "default"
        ? "default"
        : transitionKeys[port as keyof typeof transitionKeys];
  if (!key) throw new Error("Choose a valid output port.");
  const result = { ...node };
  if (target) result[key] = target;
  else delete result[key];
  return result;
}

export function setTransition(
  workflow: Workflow,
  source: string,
  port: string,
  target: string,
): Workflow {
  const node = workflow.nodes.find((n) => n.id === source);
  if (
    !node ||
    !ports(node).some((p) => p[0] === port) ||
    (target && !workflow.nodes.some((n) => n.id === target))
  ) {
    throw new Error("The selected connection no longer exists.");
  }
  return replaceNode(workflow, withTarget(node, port, target));
}
export function removeNode(workflow: Workflow, id: string): Workflow {
  return {
    ...workflow,
    entry: workflow.entry === id ? "" : workflow.entry,
    nodes: workflow.nodes
      .filter((n) => n.id !== id)
      .map((node) => {
        let edited = node;
        for (const [port, target] of ports(node))
          if (target === id) edited = withTarget(edited, port, "");
        return edited;
      }),
    edges: workflow.edges.filter((e) => e.from !== id && e.to !== id),
  };
}
