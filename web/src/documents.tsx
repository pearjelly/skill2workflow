import { useEffect, useRef, useState } from "preact/hooks";
import { downloadJson, message, request, ServiceReplyError } from "./client";
import type { Workflow } from "./topology";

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
function object(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
export function renderableWorkflow(value: unknown): Workflow {
  // Keep malformed imports out of the canvas. The service owns DSL validation.
  if (
    !object(value) ||
    !object(value.workflow) ||
    typeof value.workflow.id !== "string" ||
    typeof value.workflow.version !== "string" ||
    typeof value.entry !== "string" ||
    !Array.isArray(value.nodes) ||
    !Array.isArray(value.edges) ||
    value.nodes.some(
      (n) =>
        !object(n) ||
        typeof n.id !== "string" ||
        typeof n.type !== "string" ||
        typeof n.title !== "string" ||
        (n.branches != null &&
          (!Array.isArray(n.branches) ||
            n.branches.some((b) =>
              n.type === "parallel"
                ? typeof b !== "string"
                : !object(b) || typeof b.to !== "string",
            ))),
    ) ||
    value.edges.some(
      (e) =>
        !object(e) || typeof e.from !== "string" || typeof e.to !== "string",
    )
  ) {
    throw new Error(
      "Open a Workflow DSL document with workflow identity, nodes and edges.",
    );
  }
  if (value.nodes.length > 1000)
    throw new Error(
      "The canvas supports up to 1,000 nodes. Review larger workflows with the installed CLI.",
    );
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
  const [sample, setSample] = useState(examples[0]),
    [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [candidate, setCandidate] = useState<{
    draft: Workflow;
    reason: string;
    recover: boolean;
  } | null>(null);
  const current = useRef({ workflow, dirty });
  current.current = { workflow, dirty };
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  async function open(file?: File) {
    const starting = workflow;
    setBusy(true);
    setError("");
    setCandidate(null);
    try {
      let draft: Workflow,
        reason = "", recover = false;
      if (!file) {
        draft = await loadExample(sample);
      } else {
        const source = await readFile(file, 8, "document");
        if (/\.md$/i.test(file.name)) {
          const compiled = await request<{
            workflow: unknown;
            review: { ordered_step_count: number };
          }>("/api/v1/skill-compiles", {
            skill_markdown: source,
            diagnostics: true,
            diagnostic_version: "0.6.0",
          });
          draft = renderableWorkflow(compiled.workflow);
          if (!compiled.review.ordered_step_count)
            reason =
              "This Skill has no ordered steps. The compiler created a descriptive fallback step.";
        } else {
          const raw = parseDocument(source);
          if (object(raw) && raw.version === "skill2workflow-litegraph-0.1.0") {
            try {
              const result = await request<{ workflow: unknown }>(
                "/api/v1/graph-imports", { graph: raw },
              );
              draft = renderableWorkflow(result.workflow);
            } catch (error) {
              if (!(error instanceof ServiceReplyError) || error.status !== 400 || !object(raw.extra))
                throw error;
              draft = renderableWorkflow(raw.extra.source_workflow);
              reason = "Graph import failed. Open its embedded DSL to replace the current draft and discard the visual edits.";
              recover = true;
            }
          } else draft = renderableWorkflow(raw);
        }
      }
      if (!mounted.current) return;
      if (
        current.current.dirty ||
        current.current.workflow !== starting ||
        reason
      )
        setCandidate({
          draft, recover,
          reason: reason || "The current draft has unsaved edits.",
        });
      else onLoad(draft);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  async function save(graph = false) {
    if (!workflow) return;
    let documentToSave: unknown = workflow;
    if (graph) {
      setBusy(true);
      try {
        documentToSave = (
          await request<{ graph: unknown }>("/api/v1/graph-exports", {
            workflow,
          })
        ).graph;
      } catch (e) {
        setError(message(e));
        return;
      } finally {
        setBusy(false);
      }
    }
    downloadJson(
      workflow.workflow.id + (graph ? ".litegraph.json" : ".workflow.json"),
      documentToSave,
    );
    if (!graph) onSave();
  }
  return (
    <section class="studio-docs">
      <div class="studio-viewbar">
        <select
          aria-label="Workflow example"
          value={sample}
          disabled={busy || disabled}
          onChange={(e) => setSample(e.currentTarget.value)}
        >
          {examples.map((ex) => (
            <option key={ex}>{ex}</option>
          ))}
        </select>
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
      {error && <p role="alert">{error}</p>}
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
