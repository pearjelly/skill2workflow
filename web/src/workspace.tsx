import { render } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";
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
import { Documents, loadExample, parseDocument } from "./documents";
import { Source } from "./source";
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
    [config, setConfig] = useState<string | null>(null);
  const [feedback, setFeedback] = useState(""),
    [error, setError] = useState("");
  const [validation, setValidation] = useState<Validation | null>(null);
  const [review, setReview] = useState<ReleaseReview | null>(null),
    [busy, setBusy] = useState(false);
  const [input, setInput] = useState("{}"),
    [preview, setPreview] = useState<unknown>(null);
  const [role, setRole] = useState<WorkspaceRole>(null);
  const needsAccess = tab === "Control plane" || review !== null;
  useEffect(() => {
    if (!needsAccess) return;
    const abort = new AbortController();
    request<WorkspaceAccess>("/api/v1/workspace-access", undefined, abort.signal)
      .then(access => { if (!abort.signal.aborted) setRole(access.role); })
      .catch(() => { if (!abort.signal.aborted) setRole(null); });
    return () => abort.abort();
  }, [needsAccess]);
  const generation = useRef(0);
  const [sourcePending, setSourcePending] = useState(false);
  const [checkMode, setCheckMode] = useState("0.1.0");
  const node = workflow?.nodes.find((n) => n.id === selected);
  useEffect(() => {
    const abort = new AbortController();
    const rev = generation.current;
    loadExample("approval-flow", abort.signal)
      .then((draft) => {
        if (!abort.signal.aborted && generation.current === rev) {
          setWorkflow(draft);
          setSelected(draft.entry);
        }
      })
      .catch((e) => {
        if (!abort.signal.aborted) setError(message(e));
      });
    return () => abort.abort();
  }, []);
  function load(draft: Workflow) {
    edit(draft);
    setEdited(false);
    setSelected(draft.entry);
    setConfig(null);
    setInput("{}");
  }
  function edit(next: Workflow) {
    generation.current++;
    setWorkflow(next);
    setEdited(true);
    setReview(null);
    setValidation(null);
    setFeedback("");
    setPreview(null);
    setError("");
  }
  function navigate(next: string) {
    if (busy || tab === next) return;
    if (config !== null || sourcePending) {
      setError("Apply or discard the pending edits first.");
      return;
    }
    setTab(next);
    setError("");
    setFeedback("");
  }
  useEffect(() => {
    const previous = () => {
      if (edited || config !== null || sourcePending) return true;
    };
    const guard = (event: BeforeUnloadEvent) => {
      if (previous()) {
        event.preventDefault();
        event.returnValue = "";
      }
    };
    window.addEventListener("beforeunload", guard);
    return () => window.removeEventListener("beforeunload", guard);
  }, [edited, config, sourcePending]);
  useEffect(() => {
    if (tab !== "Topology" || !workflow) return;
    const abort = new AbortController();
    const timer = setTimeout(() => {
      request<Validation>(
        "/api/v1/workflow-validations",
        { workflow },
        abort.signal,
      )
        .then((result) => {
          if (!abort.signal.aborted) setValidation(result);
        })
        .catch((e) => {
          if (!abort.signal.aborted) setError(message(e));
        });
    }, 240);
    return () => {
      clearTimeout(timer);
      abort.abort();
    };
  }, [tab, workflow]);
  async function operate(mode: "preview" | "review" | "publish") {
    if (!workflow || busy || config !== null) return;
    const rev = generation.current;
    setBusy(true);
    setError("");
    setFeedback("");
    try {
      if (mode === "preview") {
        const result = await inputRequest(
          "/api/v1/draft-input-preflights",
          {
            workflow,
            ...(checkMode === "0.1.0" ? {} : { report_version: checkMode }),
          },
          input,
        );
        if (rev === generation.current) setPreview(result);
      } else if (mode === "review") {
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
    } catch (e) {
      if (rev === generation.current) setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  function select(id: string) {
    if (config !== null) {
      setError("Apply or discard the pending node configuration.");
      return;
    }
    setSelected(id);
  }
  function connect(id: string, port: string, to: string) {
    if (workflow && config === null && !busy) {
      try {
        edit(setTransition(workflow, id, port, to));
      } catch (e) {
        setError(message(e));
      }
    }
  }
  function applyConfig() {
    if (!workflow || !node || config === null) return;
    try {
      const next = parseDocument(config) as WorkflowNode;
      if (
        !next ||
        next.id !== node.id ||
        typeof next.title !== "string" ||
        typeof next.type !== "string"
      )
        throw new Error(
          "Keep the current node ID and provide a title and type.",
        );
      edit(replaceNode(workflow, next));
      setConfig(null);
    } catch (e) {
      setError(message(e));
    }
  }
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
        <Source
          workflow={workflow}
          onEdit={edit}
          onPending={setSourcePending}
        />
      )}
      {tab === "Topology" && (
        <Documents
          workflow={workflow}
          dirty={edited}
          disabled={busy || config !== null}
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
                  <select
                    value={workflow.schema_version}
                    disabled={busy || config !== null}
                    onChange={(e) => {
                      edit({
                        ...workflow,
                        schema_version: e.currentTarget.value,
                      });
                      setKind("step");
                    }}
                  >
                    {["0.1.0", "0.2.0", "0.3.0"].map((v) => (
                      <option key={v}>{v}</option>
                    ))}
                  </select>
                </label>
                <select
                  aria-label="New node type"
                  value={kind}
                  onChange={(e) => setKind(e.currentTarget.value)}
                >
                  {[
                    "start",
                    "step",
                    "end",
                    "failure",
                    "human_gate",
                    "decision",
                    "tool_call",
                    "verification",
                    "instruction",
                    ...(workflow.schema_version === "0.3.0"
                      ? [
                          "parallel",
                          "for_each",
                          "sub_workflow",
                          "wait_signal",
                          "timer",
                        ]
                      : []),
                  ].map((type) => (
                    <option>{type}</option>
                  ))}
                </select>
                <button
                  disabled={busy || config !== null}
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
                  <select
                    disabled={busy || config !== null}
                    value={workflow.entry}
                    onChange={(e) =>
                      edit({ ...workflow, entry: e.currentTarget.value })
                    }
                  >
                    <option value="">Select entry</option>
                    {workflow.nodes.map((n) => (
                      <option value={n.id}>{n.title}</option>
                    ))}
                  </select>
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
                      disabled={busy || config !== null}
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
                      <select
                        aria-label={port+" target"}
                        value={to}
                        disabled={busy || config !== null}
                        onChange={(e) =>
                          connect(node.id, port, e.currentTarget.value)
                        }
                      >
                        <option value="">Disconnected</option>
                        {workflow.nodes.map((n) => (
                          <option value={n.id}>
                            {n.title} · {n.id}
                          </option>
                        ))}
                      </select>
                    </label>
                  ))}
                  <details>
                    <summary>Node configuration</summary>
                    <textarea
                      aria-label="Node JSON"
                      value={config ?? JSON.stringify(node, null, 2)}
                      disabled={busy}
                      onInput={(e) => setConfig(e.currentTarget.value)}
                    />
                    <button
                      disabled={config === null || busy}
                      onClick={applyConfig}
                    >
                      Apply
                    </button>
                    <button
                      disabled={config === null || busy}
                      onClick={() => setConfig(null)}
                    >
                      Discard
                    </button>
                  </details>
                  <button
                    disabled={busy || config !== null}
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
                  <select
                    value={checkMode}
                    onChange={(e) => {
                      setCheckMode(e.currentTarget.value);
                      setPreview(null);
                    }}
                  >
                    <option value="0.1.0">Input contract</option>
                    <option value="0.2.0">HTTP mappings</option>
                    <option value="0.3.0">HTTP requests</option>
                  </select>
                </label>
                <label>
                  Test input
                  <textarea
                    value={input}
                    onInput={(e) => {
                      setInput(e.currentTarget.value);
                      setPreview(null);
                    }}
                  />
                </label>
                <label class="studio-file">
                  Open input JSON
                  <input
                    type="file"
                    accept=".json"
                    disabled={busy}
                    onChange={async (e) => {
                      const file = e.currentTarget.files?.[0];
                      e.currentTarget.value = "";
                      if (!file) return;
                      const rev = generation.current;
                      try {
                        if (file.size > 1024 * 1024)
                          throw new Error(
                            "Choose a JSON input of at most 1 MiB.",
                          );
                        const source = new TextDecoder("utf-8", {
                          fatal: true,
                        }).decode(await file.arrayBuffer());
                        if (rev === generation.current) {
                          setInput(source);
                          setPreview(null);
                        }
                      } catch (e) {
                        setError(message(e));
                      }
                    }}
                  />
                </label>
                <button
                  disabled={busy || !validation?.valid || config !== null}
                  onClick={() => operate("preview")}
                >
                  Check input
                </button>
                {preview != null && (
                  <pre>{JSON.stringify(preview, null, 2)}</pre>
                )}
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
                    disabled={busy || config !== null || !validation?.valid}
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
