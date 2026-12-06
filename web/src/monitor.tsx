import { useEffect, useState, useRef, useMemo } from "preact/hooks";
import {
  message,
  request,
  type Snapshot,
  type RunDetail,
  type EventRecord,
  type PublishedTopology,
  type RunApproval,
} from "./client";
import { WorkflowGraph } from "./graph";
import { followRun } from "./events";
import { FilePicker, readFile } from "./documents";
import { Approval } from "./approval";
import { Operator } from "./operator";

import { readSnapshot, SnapshotRecords } from "./snapshot";

import { useReads } from "./use-reads";
import { Select } from "./select";

export function Monitor({ role }: { role: import("./client").WorkspaceRole }) {
  const [topology, setTopology] = useState<PublishedTopology | null>(null);
  const [gate, setGate] = useState<RunApproval["gate"]>(null);
  const [remote, setRemote] = useState<Snapshot | null>(null);
  const [id, setId] = useState(""),
    [detail, setDetail] = useState<RunDetail | null>(null);
  const [replay, setReplay] = useState<EventRecord[]>([]);
  const [refresh, setRefresh] = useState(0),
    [error, setError] = useState("");
  const [source, setSource] = useState("live"),
    [operator, setOperator] = useState(false);
  const live = source === "live";
  const [local, setLocal] = useState<Snapshot | null>(null);
  const upload = useRef(0);
  const snapshot = source === "file" ? local : remote;
  useReads([refresh, source], setError, (signal, receive) => {
    if (source === "file") return;
    setError("");
    receive(request<Snapshot>(live ? "/api/v1/control-snapshot" : "../examples/control-plane-snapshot.json", undefined, signal),
      result => setRemote(readSnapshot(result)));
  });
  useReads([id, refresh, live], setError, (signal, receive) => {
    setDetail(null);
    setTopology(null);
    setGate(null);
    setReplay([]);
    if (!id || !live) return;
    let approvalRevision = 0;
    function loadApproval() {
      const revision = ++approvalRevision;
      request<RunApproval>("/api/v1/runs/" + encodeURIComponent(id) + "/approval", undefined, signal)
        .then((reply) => {
          if (reply.run_id !== id) throw Error("Approval belongs to another run.");
          if (!signal.aborted && revision === approvalRevision) setGate(reply.gate);
        })
        .catch((error) => {
          if (!signal.aborted && revision === approvalRevision) setError(message(error));
        });
    }
    receive(request<RunDetail>("/runs/" + encodeURIComponent(id), undefined, signal), async result => {
      setDetail(result);
      setReplay(result.events);
      if (result.run.status === "waiting") {
        loadApproval();
      }
      const { workflow_id, workflow_version } = result.run;
      receive(request<PublishedTopology>(
        "/api/v1/workflow-definitions/" + encodeURIComponent(workflow_id) + "/" + encodeURIComponent(workflow_version),
        undefined, signal,
      ), setTopology);
      if (
        ["completed", "failed", "cancelled", "interrupted"].includes(
          result.run.status,
        )
      )
        return;
      await followRun(
        id,
        result.events.at(-1)?.sequence || 0,
        signal,
        (event) => {
          if (signal.aborted) return false;
          setReplay((events) => [...events.slice(-99), event]);
          if (event.type === "gate_vote_recorded") loadApproval();
          if (
            [
              "run_completed",
              "run_failed",
              "run_cancelled",
              "run_interrupted",
              "human_gate_waiting",
              "human_gate_resumed",
            ].includes(event.type)
          ) {
            setRefresh((n) => n + 1);
            return false;
          }
          return true;
        },
      );
    });
  });
  function changeSource(next: string) {
    upload.current++;
    setSource(next);
    setRemote(null);
    setId("");
    setOperator(false);
    setError("");
  }
  async function loadFile(file: File) {
    changeSource("file");
    setLocal(null);
    const rev = upload.current;
    try {
      const text = await readFile(file, 8, "snapshot");
      if (rev === upload.current) setLocal(readSnapshot(JSON.parse(text)));
    } catch (e) {
      if (rev === upload.current) setError(message(e));
    }
  }
  // An SSE replay update changes the timeline, independently of the snapshot and graph.
  const records = useMemo(() => snapshot && (
    <SnapshotRecords snapshot={snapshot} openRun={live ? setId : undefined} />
  ), [snapshot, live]);
  const activeNode = replay.at(-1)?.node_id;
  const diagram = useMemo(() => topology && (
    <WorkflowGraph workflow={topology} selected="" onSelect={() => {}} active={activeNode} />
  ), [topology, activeNode]);
  return (
    <section class="studio-monitor">
      <header>
        <h2>Control plane</h2>
        <Select aria-label="Snapshot source" value={source} change={changeSource}
          options={[["live", "Live service"], ["sample", "Example snapshot"], ["file", "Local file"]]} />
        {source === "file" ? (
          <FilePicker label="Open snapshot" open={loadFile} />
        ) : (
          <button onClick={() => setRefresh((n) => n + 1)}>Refresh</button>
        )}
        {live && (
          <button
            onClick={() => {
              setId("");
              setOperator(!operator);
            }}
          >
            {operator ? "View snapshot" : "Operator tools"}
          </button>
        )}
      </header>
      {error && <p role="alert">{error}</p>}
      {live && operator ? (
        <Operator role={role}
          openRun={(target) => {
            setOperator(false);
            setId(target);
          }}
        />
      ) : records}
      {live && detail?.run.run_id === id && detail && (
        <article>
          <header>
            <h3>{detail.run.run_id}</h3>
            <span>{detail.run.status}</span>
          </header>
          {detail.run.status === "waiting" && gate && role !== "admin" && role !== "approver" && (
            <p>{gate.node.title} · Waiting for approval</p>
          )}
          {detail.run.status === "waiting" && gate && (role === "admin" || role === "approver") && (
            <Approval
              key={id + ":" + gate.node.id + ":" + gate.expected_waiting_sequence}
              runId={id}
              node={gate.node}
              votesRecorded={gate.votes_recorded}
              sequence={gate.expected_waiting_sequence}
              onDecided={() => setRefresh((n) => n + 1)}
            />
          )}
          {(role === "admin" || role === "operator") && ["waiting", "running", "created"].includes(detail.run.status) && (
            <CancelRun
              key={id + ":" + refresh}
              id={id}
              onReview={() => setRefresh((n) => n + 1)}
            />
          )}
          {diagram}
          <ol>
            {replay.map((e) => (
              <li key={e.sequence}>
                {e.type} · {e.node_id || detail.run.workflow_id}
              </li>
            ))}
          </ol>
        </article>
      )}
    </section>
  );
}

function CancelRun({ id, onReview }: { id: string; onReview: () => void }) {
  const [confirm, setConfirm] = useState(false),
    [attempted, setAttempted] = useState(false),
    [error, setError] = useState("");
  const abort = useRef(new AbortController());
  useEffect(() => () => abort.current.abort(), []);
  async function cancel() {
    if (attempted) return;
    setAttempted(true);
    try {
      const result = await request<{ run_id: string; status: string }>(
        "/runs/" + encodeURIComponent(id) + "/cancel",
        {},
        abort.current.signal,
      );
      if (result.run_id !== id || !result.status)
        throw Error("Cancellation unconfirmed.");
      if (!abort.current.signal.aborted) onReview();
    } catch (e) {
      if (!abort.current.signal.aborted) setError(message(e));
    }
  }
  return (
    <section>
      {!confirm ? (
        <button onClick={() => setConfirm(true)}>Cancel run</button>
      ) : (
        <>
          <p>Request cancellation of {id}?</p>
          <button disabled={attempted} onClick={cancel}>
            Confirm cancellation
          </button>
          <button disabled={attempted} onClick={() => setConfirm(false)}>
            Keep running
          </button>
        </>
      )}
      {error && (
        <p role="alert">
          {error} <button onClick={onReview}>Refresh run</button>
        </p>
      )}
    </section>
  );
}
