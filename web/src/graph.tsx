import { Graph, layout } from "@dagrejs/dagre";
import { useMemo, useRef, useState } from "preact/hooks";
import type { PublishedTopology } from "./client";
import { portLocations, type Workflow, type WorkflowNode } from "./topology";

const width = 196;
const height = 68;
// Editing a label and temporarily leaving the canvas both preserve its topology.
// A workflow releases its layout when its immutable edge array is collected.
const layouts = new WeakMap<Workflow["edges"] | PublishedTopology["edges"], {
  ids: string[];
  diagram: Graph;
}>();
function nodeId(target: EventTarget | null) {
  return target instanceof Element ? target.closest("[data-node]")?.getAttribute("data-node") : null;
}

export function WorkflowGraph({
  workflow,
  selected,
  onSelect,
  onWire,
  active,
}: {
  workflow: Workflow | PublishedTopology;
  selected: string;
  onSelect(id: string): void;
  onWire?(source: string, port: string, target: string): void;
  active?: string;
}) {
  const diagram = useMemo(() => {
    const previous = layouts.get(workflow.edges);
    if (previous && previous.ids.length === workflow.nodes.length &&
        previous.ids.every((id, i) => workflow.nodes[i].id === id)) return previous.diagram;
    const graph = new Graph({ multigraph: true });
    graph.setGraph({
      rankdir: "LR",
      ranksep: 64,
      nodesep: 32,
      marginx: 32,
      marginy: 32,
    });
    const ids = workflow.nodes.map(n => n.id);
    for (const id of ids) graph.setNode("n:" + id, { width, height });
    workflow.edges.forEach((edge, i) => {
      if (graph.hasNode("n:" + edge.from) && graph.hasNode("n:" + edge.to))
        graph.setEdge("n:" + edge.from, "n:" + edge.to, {}, String(i));
    });
    layout(graph);
    layouts.set(workflow.edges, { ids, diagram: graph });
    return graph;
  }, [workflow.nodes, workflow.edges]);
  const arrows = useMemo(() => diagram.edges().map(edge => (
    <polyline key={edge.name} marker-end="url(#flow-arrow)"
      points={diagram.edge(edge).points.map((p: { x: number; y: number }) => p.x + "," + p.y).join(" ")} />
  )), [diagram]);
  const editable = !!onWire;
  const nodes = useMemo(() => <>{workflow.nodes.map(node => {
    const point = diagram.node("n:" + node.id),
      outputs = editable ? portLocations(node as WorkflowNode) : [];
    return (
      <g
        key={node.id} data-node={node.id}
        transform={`translate(${point.x - width / 2} ${point.y - height / 2})`}
        role="button"
        tabindex={0}
        aria-label={node.title + " (" + node.type + ")"}
        aria-pressed={selected === node.id}
        class={
          "studio-node" +
          (selected === node.id ? " selected" : "") +
          (active === node.id ? " running" : "")
        }
      >
        <title>
          {node.title} · {node.id}
        </title>
        <rect width={width} height={height} rx="9" />
        <text x="14" y="24" class="kind">
          {node.type.replaceAll("_", " ")}
        </text>
        <text x="14" y="48">
          {node.title.length > 22
            ? node.title.slice(0, 21) + "…"
            : node.title}
        </text>
        {outputs.map(([port], i) => (
          <circle
            key={port}
            cx={width}
            cy={((i + 1) * height) / (outputs.length + 1)}
            r="6"
            class="port"
            data-port={port}
          >
            <title>{"Drag " + port + " to a node"}</title>
          </circle>
        ))}
      </g>
    );
  })}</>, [workflow.nodes, diagram, editable, selected, active]);
  const drag = useRef<{ id: string; port: string } | null>(null);
  const dim = diagram.graph();
  const [zoom, setZoom] = useState(1);
  const viewport = useRef<HTMLDivElement>(null);
  const graphWidth = dim.width || 160,
    graphHeight = dim.height || 120;
  function fit() {
    const node = viewport.current;
    if (node)
      setZoom(
        Math.min(
          1,
          node.clientWidth / graphWidth,
          Math.max(220, node.clientHeight) / graphHeight,
        ),
      );
  }
  return (
    <>
      <div class="studio-zoom" role="group" aria-label="Canvas zoom">
        <button
          aria-label="Zoom out"
          onClick={() => setZoom((value) => Math.max(0.1, value / 1.25))}
        >
          −
        </button>
        <output>{Math.round(zoom * 100)}%</output>
        <button
          aria-label="Zoom in"
          onClick={() => setZoom((value) => Math.min(3, value * 1.25))}
        >
          +
        </button>
        <button onClick={fit}>Fit graph</button>
      </div>
      <div ref={viewport} class="studio-graph" aria-label="Workflow topology">
        <svg
          viewBox={`0 0 ${graphWidth} ${graphHeight}`}
          width={graphWidth * zoom}
          height={graphHeight * zoom}
          role="group"
          aria-label="Workflow nodes and connections"
          onClick={e => { const id = nodeId(e.target); if (id != null) onSelect(id); }}
          onKeyDown={e => {
            const id = nodeId(e.target);
            if (id != null && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); onSelect(id); }
          }}
          onPointerDown={e => {
            const port = e.target instanceof Element ? e.target.closest("circle[data-port]") : null;
            const id = nodeId(port);
            if (!port || id == null) return;
            e.preventDefault();
            e.stopPropagation();
            if (port.hasPointerCapture(e.pointerId)) port.releasePointerCapture(e.pointerId);
            drag.current = { id, port: port.getAttribute("data-port")! };
          }}
          onPointerUp={e => {
            const id = nodeId(e.target);
            if (drag.current && id != null) onWire?.(drag.current.id, drag.current.port, id);
            drag.current = null;
          }}
          onPointerCancel={() => { drag.current = null; }}
        >
          <defs>
            <marker
              id="flow-arrow"
              viewBox="0 0 8 8"
              refX="7"
              refY="4"
              markerWidth="7"
              markerHeight="7"
              orient="auto"
            >
              <path d="M0,0 L8,4 L0,8" fill="#7995a8" />
            </marker>
          </defs>
          {arrows}
          {nodes}
        </svg>
      </div>
    </>
  );
}
