import { ErrorNotice } from "./feedback";
import { useAction } from "./use-action";
import { useRef, useState } from "preact/hooks";
import { downloadJson, request, ServiceReplyError } from "./client";
import type { Workflow } from "./topology";

import { isRecord, rows, type JsonRecord } from "./json-records";
import { Select } from "./select";

declare const __WORKSPACE_CATALOG__: {examples: string[]; nodeTypes: Record<string, string[]>};
export const {examples, nodeTypes} = __WORKSPACE_CATALOG__;
export function FilePicker({ label, accept = ".json", disabled, open }: {
  label: string; accept?: string; disabled?: boolean; open: (file: File) => void;
}) {
  return <label class="studio-file">{label}
    <input type="file" accept={accept} disabled={disabled} onChange={e => {
      const file = e.currentTarget.files?.[0];
      e.currentTarget.value = "";
      if (file) open(file);
    }} />
  </label>;
}
export async function readFile(file: File, sizeMiB: number, name: string) {
  if (file.size > sizeMiB * 1024 * 1024)
    throw Error(`Choose a ${name} of at most ${sizeMiB} MiB.`);
  return new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer());
}
export function parseDocument(text: string) {
  return window.skill2workflowEditorJson.parseDraftJson(text);
}
function renderableNode(node: JsonRecord) {
  if (typeof node.id !== "string" || typeof node.type !== "string" || typeof node.title !== "string") return false;
  if (node.branches == null) return true;
  return node.type === "parallel"
    ? Array.isArray(node.branches) && node.branches.every(branch => typeof branch === "string")
    : rows(node.branches, branch => typeof branch.to === "string");
}
export function renderableWorkflow(value: unknown): Workflow {
  // The workspace checks only what the canvas needs. The service owns DSL validation.
  if (!isRecord(value) || !isRecord(value.workflow) || typeof value.workflow.id !== "string"
      || typeof value.workflow.version !== "string" || typeof value.entry !== "string"
      || !rows(value.nodes, renderableNode)
      || !rows(value.edges, edge => typeof edge.from === "string" && typeof edge.to === "string"))
    throw Error("Open a Workflow DSL document with workflow identity, nodes and edges.");
  if (value.nodes.length > 1000)
    throw Error("The canvas supports up to 1,000 nodes. Review larger workflows with the installed CLI.");
  return value as unknown as Workflow;
}
export async function loadExample(
  name: string,
  signal?: AbortSignal,
): Promise<Workflow> {
  if (!examples.includes(name)) throw new Error("Example not available.");
  const response = await fetch(
    "../examples/workflows/" + name + ".workflow.json",
    { signal, redirect: "error", credentials: "same-origin" },
  );
  if (!response.ok) throw new Error("Example unavailable.");
  return renderableWorkflow(parseDocument(await response.text()));
}
type ImportResult = { draft: Workflow; reason?: string; recover?: boolean };

async function importFile(file: File, signal: AbortSignal): Promise<ImportResult> {
  const source = await readFile(file, 8, "document");
  if (/\.md$/i.test(file.name)) {
    const compiled = await request<{workflow: unknown; review: {ordered_step_count: number}}>(
      "/api/v1/skill-compiles", {skill_markdown: source, diagnostics: true, diagnostic_version: "0.6.0"}, signal);
    const draft = renderableWorkflow(compiled.workflow);
    return { draft, reason: compiled.review.ordered_step_count ? undefined
      : "This Skill has no ordered steps. The compiler created a descriptive fallback step." };
  }
  const raw = parseDocument(source);
  if (!isRecord(raw) || raw.version !== "skill2workflow-litegraph-0.1.0") return { draft: renderableWorkflow(raw) };
  try {
    const result = await request<{workflow: unknown}>("/api/v1/graph-imports", {graph: raw}, signal);
    return { draft: renderableWorkflow(result.workflow) };
  } catch (error) {
    if (!(error instanceof ServiceReplyError) || error.status !== 400 || !isRecord(raw.extra)) throw error;
    return { draft: renderableWorkflow(raw.extra.source_workflow), recover: true,
      reason: "Graph import failed. Open its embedded DSL to replace the current draft and discard the visual edits." };
  }
}
export function Documents({
  workflow,
  dirty,
  disabled,
  onLoad,
  onSave,
}: {
  workflow: Workflow | null;
  dirty: boolean;
  disabled: boolean;
  onLoad(draft: Workflow): void;
  onSave(): void;
}) {
  const [sample, setSample] = useState(examples[0]);
  const { busy, error, setError, perform, read } = useAction();
  const [candidate, setCandidate] = useState<ImportResult | null>(null);
  const current = useRef({ workflow, dirty });
  current.current = { workflow, dirty };
  function open(file?: File) {
    return read<ImportResult>(async signal => {
      setError("");
      setCandidate(null);
      return file ? importFile(file, signal) : {draft: await loadExample(sample, signal)};
    }, result => {
      if (current.current.dirty || current.current.workflow !== workflow || result.reason)
        setCandidate({...result, reason: result.reason || "The current draft has unsaved edits."});
      else onLoad(result.draft);
    });
  }
  function save(graph = false) {
    if (!workflow) return;
    if (graph) return perform(async () => {
      const result = await request<{ graph: unknown }>("/api/v1/graph-exports", { workflow });
      downloadJson(workflow.workflow.id + ".litegraph.json", result.graph);
    });
    downloadJson(workflow.workflow.id + ".workflow.json", workflow);
    onSave();
  }
  return (
    <section class="studio-docs">
      <div class="studio-viewbar">
        <Select aria-label="Workflow example" value={sample} disabled={busy || disabled}
          options={examples} change={setSample} />
        <button disabled={busy || disabled} onClick={() => open()}>
          Load example
        </button>
        <FilePicker label="Open DSL or SKILL.md" accept=".json,.md" disabled={busy || disabled} open={open} />
        <button disabled={!workflow || disabled || busy} onClick={() => save()}>
          Save DSL
        </button>
        <button
          disabled={!workflow || disabled || busy}
          onClick={() => save(true)}
        >
          Save graph
        </button>
      </div>
      <ErrorNotice error={error} />
      {candidate && (
        <div class="studio-viewbar">
          <span>{candidate.reason}</span>
          <button
            onClick={() => {
              onLoad(candidate.draft);
              setCandidate(null);
            }}
            disabled={disabled}
          >
            {candidate.recover ? "Open embedded DSL" : "Replace draft"}
          </button>
          <button onClick={() => setCandidate(null)}>Keep current draft</button>
        </div>
      )}
    </section>
  );
}
