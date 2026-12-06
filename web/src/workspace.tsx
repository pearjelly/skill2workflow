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
import { JsonDraft, useTextBuffer } from "./source";
import {
  inputRequest,
  matchesWorkflow,
  message,
  request,
  type ReleaseReview,
  type Validation,
  type WorkspaceAccess,
  type WorkspaceRole,
} from "./client";
import "./workspace.css";

import { useReads, useResource } from "./use-reads";
import { Select, TextField } from "./select";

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
    [draft, setDraft] = useTextBuffer<string | null>(null);
  const [feedback, setFeedback] = useState("");
  const { busy: acting, error, setError, perform, read } = useAction();
  const [validation, setValidation] = useState<Validation | null>(null);
  const [review, setReview] = useState<ReleaseReview | null>(null);
  const [input, setInput] = useTextBuffer<string>("{}"),
    [preview, setPreview] = useState<{report: unknown} | {error: string} | null>(null);
  const check = useAction(), inputFile = useAction();
  const busy = acting || check.busy;
  const draftLocked = busy || draft.current !== null;
  const hasUnsavedEdits = edited || draft.current !== null;
  const [role, setRole] = useState<WorkspaceRole>(null);
  const needsAccess = tab === "Control plane" || review !== null;
  useResource<WorkspaceAccess>(needsAccess ? "/api/v1/workspace-access" : null,
    access => setRole(access.role), () => setRole(null));
  const generation = useRef(0);
  function invalidatePreflight() {
    check.clear();
    setPreview(null);
  }
  const [checkMode, setCheckMode] = useState("0.1.0");
  const node = workflow?.nodes.find((n) => n.id === selected);
  const entries = useMemo(() => workflow?.nodes.map(n => [n.id, n.title] as const) ?? [], [workflow?.nodes]);
  const targets = useMemo(() => entries.map(([id, title]) => [id, title + " · " + id] as const), [entries]);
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
    setInput("{}", true);
  }
  function edit(next: Workflow) {
    generation.current++;
    inputFile.clear();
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
    if (draft.current !== null) {
      setError("Apply or discard the pending edits first.");
      return;
    }
    setTab(next);
    setError("");
    setFeedback("");
  }
  useEffect(() => {
    const guard = (event: BeforeUnloadEvent) => {
      if (hasUnsavedEdits) {
        event.preventDefault();
        event.returnValue = "";
      }
    };
    window.addEventListener("beforeunload", guard);
    return () => window.removeEventListener("beforeunload", guard);
  }, [hasUnsavedEdits]);
  useReads([tab, workflow], setError, (signal, receive) => {
    if (tab !== "Topology" || !workflow || validation) return;
    const timer = setTimeout(() => {
      receive(request<Validation>("/api/v1/workflow-validations", { workflow }, signal), setValidation);
    }, 240);
    return () => clearTimeout(timer);
  });
  function changeInput(value: string, external = false) {
    inputFile.clear();
    setInput(value, external);
    invalidatePreflight();
  }
  function checkInput() {
    if (!workflow || draft.current !== null || acting) return;
    setFeedback("");
    setError("");
    check.read(signal => inputRequest("/api/v1/draft-input-preflights",
      { workflow, ...(checkMode === "0.1.0" ? {} : { report_version: checkMode }) }, input.current, signal),
    report => setPreview({report}), e => setPreview({error: message(e)}));
  }
  function release() {
    if (!workflow || draft.current !== null) return;
    const rev = generation.current;
    setError("");
    setFeedback("");
    const reject = (e: unknown) => { if (rev === generation.current) setError(message(e)); };
    if (review) {
      return perform(async () => {
        setReview(null);
        const receipt = await request<{ status: string; checksum: string }>("/api/v1/workflow-releases",
          { workflow, expected_candidate_checksum: review.candidate_checksum });
        if (receipt.status !== "published" || receipt.checksum !== review.candidate_checksum)
          throw Error("Publication outcome could not be confirmed. Refresh the registry before retrying.");
        setFeedback("Published " + workflow.workflow.id + "@" + workflow.workflow.version);
      }, reject);
    }
    // The target review validates the candidate before looking up its immutable target.
    return read(signal => request<ReleaseReview>("/api/v1/workflow-release-target-reviews", {workflow}, signal), target => {
      if (rev !== generation.current) return;
      if (!matchesWorkflow(target.workflow, workflow.workflow) || target.publication_ready !== true ||
          !["new", "idempotent"].includes(target.target?.state) ||
          typeof target.candidate_checksum !== "string" || !/^[a-f0-9]{64}$/.test(target.candidate_checksum))
        throw Error("This version cannot be published to the selected target.");
      setReview(target);
    }, reject);
  }
  function select(id: string) {
    if (draft.current !== null) {
      setError("Apply or discard the pending node configuration.");
      return;
    }
    setSelected(id);
  }
  function connect(id: string, port: string, to: string) {
    if (workflow && !draftLocked) {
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
          dirty={hasUnsavedEdits}
          disabled={draftLocked}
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
                <Select label="DSL version" value={workflow.schema_version} disabled={draftLocked}
                      options={Object.keys(nodeTypes)} change={schema_version => {
                        edit({ ...workflow, schema_version });
                        setKind("step");
                      }} />
                <Select aria-label="New node type" value={kind} change={setKind}
                    options={nodeTypes[workflow.schema_version] ?? []} />
                <button
                  disabled={draftLocked}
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
                <Select label="Entry" value={workflow.entry} disabled={draftLocked} placeholder="Select entry"
                    options={entries} change={entry => edit({ ...workflow, entry })} />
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
                  <TextField label="Title" value={node.title} disabled={draftLocked}
                    change={title => edit(replaceNode(workflow, {...node, title}))} />
                  {ports(node).map(([port, to]) => (
                    <Select key={port} label={port} aria-label={port + " target"} value={to} disabled={draftLocked}
                      placeholder="Disconnected" options={targets} change={target => connect(node.id, port, target)} />
                  ))}
                  <details>
                    <summary>Node configuration</summary>
                    <JsonDraft {...draftField} value={node} apply={applyConfig} />
                  </details>
                  <button
                    disabled={draftLocked}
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
                <Select label="Check scope" value={checkMode}
                  options={[["0.1.0", "Input contract"], ["0.2.0", "HTTP mappings"], ["0.3.0", "HTTP requests"]]}
                  change={value => { setCheckMode(value); invalidatePreflight(); }} />
                <TextField label="Test input" value={input.current} change={changeInput} multiline />
                <FilePicker label="Open input JSON" disabled={busy}
                  open={file => {
                    inputFile.clear();
                    inputFile.read(() => readFile(file, 1, "JSON input"), value => changeInput(value, true), e => setError(message(e)));
                  }} />
                <button
                  disabled={draftLocked || !validation?.valid}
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
                    {role === "admin" && <button disabled={busy} onClick={release}>
                      Publish this version
                    </button>}
                  </>
                ) : (
                  <button
                    disabled={draftLocked || !validation?.valid}
                    onClick={release}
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
