import { useAction } from "./use-action";
import { render } from "preact";
import { useEffect, useMemo, useRef, useState } from "preact/hooks";
import {
  addNode,
  ports,
  removeNode,
  replaceNode,
  setTransition,
  type Workflow,
  type WorkflowNode,
} from "./topology";
import { WorkflowGraph } from "./graph";
import { Monitor } from "./monitor";
import { Documents, FilePicker, nodeTypes, loadExample, readFile, renderableWorkflow } from "./documents";
import { JsonDraft } from "./source";
import {
  inputRequest,
  message,
  request,
  type ReleaseReview,
  type Validation,
  type WorkspaceAccess,
  type WorkspaceRole,
} from "./client";
import "./workspace.css";

import { useReads } from "./use-reads";
import { Select } from "./select";

function Workspace() {
  const [tab, setTab] = useState(() => {
    const view = new URLSearchParams(window.location.search).get("view");
    return view === "inspector"
      ? "Source"
      : view === "control"
        ? "Control plane"
        : "Topology";
  });
  const [workflow, setWorkflow] = useState<Workflow | null>(null);
  const [selected, setSelected] = useState(""),
    [kind, setKind] = useState("step");
  const [edited, setEdited] = useState(false),
    [draft, setDraft] = useState<string | null>(null);
  const [feedback, setFeedback] = useState("");
  const { busy: acting, error, setError, perform } = useAction();
  const currentCheck = useRef<AbortController | null>(null);
  const [checking, setChecking] = useState(false);
  const busy = acting || checking;
  useEffect(() => () => currentCheck.current?.abort(), []);
  const [validation, setValidation] = useState<Validation | null>(null);
  const [review, setReview] = useState<ReleaseReview | null>(null);
  const [input, setInput] = useState("{}"),
    [preview, setPreview] = useState<{report: unknown} | {error: string} | null>(null);
  const [role, setRole] = useState<WorkspaceRole>(null);
  const needsAccess = tab === "Control plane" || review !== null;
  useReads([needsAccess], () => setRole(null), (signal, receive) => {
    if (needsAccess)
      receive(request<WorkspaceAccess>("/api/v1/workspace-access", undefined, signal), access => setRole(access.role));
  });
  const generation = useRef(0);
  function invalidatePreflight() {
    currentCheck.current?.abort();
    currentCheck.current = null;
    setChecking(false);
    setPreview(null);
  }
  const [checkMode, setCheckMode] = useState("0.1.0");
  const node = workflow?.nodes.find((n) => n.id === selected);
  const targets = useMemo(() => workflow?.nodes.map(n => [n.id, n.title + " · " + n.id] as const) ?? [], [workflow?.nodes]);
  const authoring = tab !== "Control plane";
  useReads([authoring, workflow], setError, (signal, receive) => {
    if (!authoring || workflow) return;
    const rev = generation.current;
    receive(loadExample("approval-flow", signal), draft => {
      if (generation.current === rev) {
        setWorkflow(draft);
        setSelected(draft.entry);
      }
    });
  });
  function load(draft: Workflow) {
    edit(draft);
    setEdited(false);
    setSelected(draft.entry);
    setDraft(null);
    setInput("{}");
  }
  function edit(next: Workflow) {
    generation.current++;
    setWorkflow(next);
    setEdited(true);
    setReview(null);
    setValidation(null);
    setFeedback("");
    invalidatePreflight();
    setError("");
  }
  function navigate(next: string) {
    if (busy || tab === next) return;
    if (draft !== null) {
      setError("Apply or discard the pending edits first.");
      return;
    }
    setTab(next);
    setError("");
    setFeedback("");
  }
  useEffect(() => {
    const guard = (event: BeforeUnloadEvent) => {
      if (edited || draft !== null) {
        event.preventDefault();
        event.returnValue = "";
      }
    };
    window.addEventListener("beforeunload", guard);
    return () => window.removeEventListener("beforeunload", guard);
  }, [edited, draft]);
  useReads([tab, workflow], setError, (signal, receive) => {
    if (tab !== "Topology" || !workflow) return;
    const timer = setTimeout(() => {
      receive(request<Validation>("/api/v1/workflow-validations", { workflow }, signal), setValidation);
    }, 240);
    return () => clearTimeout(timer);
  });
  async function checkInput() {
    if (!workflow || draft !== null || acting || currentCheck.current) return;
    const owner = new AbortController();
    currentCheck.current = owner;
    setChecking(true);
    setFeedback("");
    setError("");
    try {
      const result = await inputRequest("/api/v1/draft-input-preflights",
        { workflow, ...(checkMode === "0.1.0" ? {} : { report_version: checkMode }) }, input, owner.signal);
      if (!owner.signal.aborted) setPreview({report: result});
    } catch (e) {
      if (!owner.signal.aborted) setPreview({error: message(e)});
    } finally {
      if (!owner.signal.aborted) {
        currentCheck.current = null;
        setChecking(false);
      }
    }
  }
  function operate(mode: "review" | "publish") {
    if (!workflow || draft !== null) return;
    const rev = generation.current;
    return perform(async () => {
      setError("");
      setFeedback("");
      if (mode === "review") {
        const result = await request<{ document_valid: boolean }>(
          "/api/v1/workflow-release-preflights",
          { workflow },
        );
        if (!result.document_valid)
          throw new Error("Release preflight rejected this draft.");
        const target = await request<ReleaseReview>(
          "/api/v1/workflow-release-target-reviews",
          { workflow },
        );
        if (rev === generation.current) {
          if (
            target.workflow?.id !== workflow.workflow.id ||
            target.workflow.version !== workflow.workflow.version ||
            !target.publication_ready ||
            !/^[a-f0-9]{64}$/.test(target.candidate_checksum)
          )
            throw new Error(
              "This version cannot be published to the selected target.",
            );
          setReview(target);
        }
      } else if (review && rev === generation.current) {
        setReview(null);
        const result = await request<{ status: string; checksum: string }>(
          "/api/v1/workflow-releases",
          { workflow, expected_candidate_checksum: review.candidate_checksum },
        );
        if (
          result.status !== "published" ||
          result.checksum !== review.candidate_checksum
        )
          throw new Error(
            "Publication outcome could not be confirmed. Refresh the registry before retrying.",
          );
        setFeedback(
          "Published " + workflow.workflow.id + "@" + workflow.workflow.version,
        );
      }
    }, e => { if (rev === generation.current) setError(message(e)); });
  }
  function select(id: string) {
    if (draft !== null) {
      setError("Apply or discard the pending node configuration.");
      return;
    }
    setSelected(id);
  }
  function connect(id: string, port: string, to: string) {
    if (workflow && draft === null && !busy) {
      try {
        edit(setTransition(workflow, id, port, to));
      } catch (e) {
        setError(message(e));
      }
    }
  }
  function applyConfig(value: unknown) {
    const next = value as WorkflowNode;
    if (!next || next.id !== node?.id || typeof next.title !== "string" || typeof next.type !== "string")
      throw new Error("Keep the current node ID and provide a title and type.");
    edit(replaceNode(workflow!, next));
  }
  const draftField = { draft, change: setDraft, report: setError, busy };
  return (
    <>
      <nav class="studio-nav" aria-label="Workflow workspace">
        {["Topology", "Source", "Control plane"].map((item) => (
          <button
            key={item}
            disabled={busy}
            aria-current={tab === item ? "page" : undefined}
            onClick={() => navigate(item)}
          >
            {item}
          </button>
        ))}
      </nav>
      {error && (
        <div class="studio-alert" role="alert">
          {error}
        </div>
      )}
      {tab === "Control plane" && <Monitor role={role} />}
      {tab === "Source" && workflow && (
        <section class="studio-source">
          <h2>Workflow DSL</h2>
          <JsonDraft {...draftField} source value={workflow} apply={value => edit(renderableWorkflow(value))} />
        </section>
      )}
      {tab === "Topology" && (
        <Documents
          workflow={workflow}
          dirty={edited}
          disabled={busy || draft !== null}
          onLoad={load}
          onSave={() => setEdited(false)}
        />
      )}
      {tab === "Topology" && workflow && (
        <main class="studio">
          <header>
            <h1>{workflow.workflow.name || workflow.workflow.id}</h1>
            <span>{workflow.workflow.version}</span>
            <output aria-live="polite">
              {validation
                ? validation.valid
                  ? "Valid DSL"
                  : validation.errors.length + " validation issues"
                : "Checking…"}
            </output>
          </header>
          <div class="studio-workspace">
            <section class="studio-canvas">
              <div class="studio-viewbar">
                <label>
                  DSL version
                  <Select value={workflow.schema_version} disabled={busy || draft !== null}
                      options={Object.keys(nodeTypes)} change={schema_version => {
                        edit({ ...workflow, schema_version });
                        setKind("step");
                      }} />
                </label>
                <Select aria-label="New node type" value={kind} change={setKind}
                    options={nodeTypes[workflow.schema_version] ?? []} />
                <button
                  disabled={busy || draft !== null}
                  onClick={() => {
                    if (workflow.nodes.length >= 1000) {
                      setError("The canvas supports up to 1,000 nodes.");
                      return;
                    }
                    const [draft, id] = addNode(workflow, kind);
                    edit(draft);
                    setSelected(id);
                  }}
                >
                  Add node
                </button>
                <label>
                  Entry{" "}
                  <Select value={workflow.entry} disabled={busy || draft !== null} placeholder="Select entry"
                      options={workflow.nodes.map(n => [n.id, n.title])}
                      change={entry => edit({ ...workflow, entry })} />
                </label>
              </div>
              <WorkflowGraph
                workflow={workflow}
                selected={selected}
                onSelect={select}
                onWire={connect}
              />
              {validation && !validation.valid && (
                <ul class="studio-issues">
                  {validation.errors.map((issue, i) => (
                    <li key={i}>
                      {issue.node_index != null &&
                        `Node ${issue.node_index + 1} · `}
                      {issue.code}
                    </li>
                  ))}
                </ul>
              )}
            </section>
            <aside class="studio-inspector">
              {node && (
                <section>
                  <header>
                    <h2>{node.title}</h2>
                    <code>{node.type}</code>
                  </header>
                  <label>
                    Title
                    <input
                      disabled={busy || draft !== null}
                      value={node.title}
                      onInput={(e) =>
                        edit(
                          replaceNode(workflow, {
                            ...node,
                            title: e.currentTarget.value,
                          }),
                        )
                      }
                    />
                  </label>
                  {ports(node).map(([port, to]) => (
                    <label key={port}>
                      {port}
                      <Select aria-label={port + " target"} value={to} disabled={busy || draft !== null}
                          placeholder="Disconnected" options={targets} change={target => connect(node.id, port, target)} />
                    </label>
                  ))}
                  <details>
                    <summary>Node configuration</summary>
                    <JsonDraft {...draftField} value={node} apply={applyConfig} />
                  </details>
                  <button
                    disabled={busy || draft !== null}
                    onClick={() => {
                      edit(removeNode(workflow, node.id));
                      setSelected("");
                    }}
                  >
                    Delete node
                  </button>
                </section>
              )}
              <section>
                <h2>Preflight</h2>
                <details>
                  <summary>Input schema</summary>
                  <pre>
                    {JSON.stringify(workflow.input_schema || {}, null, 2)}
                  </pre>
                </details>
                <label>
                  Check scope
                  <Select value={checkMode}
                      options={[["0.1.0", "Input contract"], ["0.2.0", "HTTP mappings"], ["0.3.0", "HTTP requests"]]}
                      change={value => { setCheckMode(value); invalidatePreflight(); }} />
                </label>
                <label>
                  Test input
                  <textarea
                    value={input}
                    onInput={(e) => {
                      setInput(e.currentTarget.value);
                      invalidatePreflight();
                    }}
                  />
                </label>
                <FilePicker label="Open input JSON" disabled={busy} open={async file => {
                  const rev = generation.current;
                  try {
                    const source = await readFile(file, 1, "JSON input");
                    if (rev === generation.current) {
                      setInput(source);
                      invalidatePreflight();
                    }
                  } catch (e) {
                    if (rev === generation.current) setError(message(e));
                  }
                }} />
                <button
                  disabled={busy || !validation?.valid || draft !== null}
                  onClick={checkInput}
                >
                  Check input
                </button>
                {preview && ("error" in preview
                  ? <p class="studio-alert" role="alert">{preview.error}</p>
                  : <pre>{JSON.stringify(preview.report, null, 2)}</pre>)}
              </section>
              <section>
                <h2>Publication</h2>
                {review ? (
                  <>
                    <p>
                      {review.workflow.id}@{review.workflow.version} ·{" "}
                      {review.target.state}
                    </p>
                    <code>{review.candidate_checksum}</code>
                    {role === "admin" && <button disabled={busy} onClick={() => operate("publish")}>
                      Publish this version
                    </button>}
                  </>
                ) : (
                  <button
                    disabled={busy || draft !== null || !validation?.valid}
                    onClick={() => operate("review")}
                  >
                    Review publication
                  </button>
                )}
                <output>{feedback}</output>
              </section>
            </aside>
          </div>
        </main>
      )}
    </>
  );
}
const mount = document.getElementById("workflow-workspace");
if (mount) render(<Workspace />, mount);
