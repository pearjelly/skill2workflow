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
import { Approval } from "./approval";
import { Operator } from "./operator";

import { readSnapshot, SnapshotRecords } from "./snapshot";

export function Monitor({ role }: { role: import("./client").WorkspaceRole }) {
  const [topology, setTopology] = useState<PublishedTopology | null>(null);
  const [gate, setGate] = useState<RunApproval["gate"]>(null);
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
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
  useEffect(() => {
    const abort = new AbortController();
    setError("");
    if (source === "file") {
      setSnapshot(local);
      return;
    }
    request<Snapshot>(
      live
        ? "/api/v1/control-snapshot"
        : "../examples/control-plane-snapshot.json",
      undefined,
      abort.signal,
    )
      .then((result) => {
        if (!abort.signal.aborted) setSnapshot(readSnapshot(result));
      })
      .catch((e) => {
        if (!abort.signal.aborted) setError(message(e));
      });
    return () => abort.abort();
  }, [refresh, source, local]);
  useEffect(() => {
    setDetail(null);
    setTopology(null);
    setGate(null);
    setReplay([]);
    if (!id || !live) return;
    const abort = new AbortController();
    let approvalRevision = 0;
    function loadApproval() {
      const revision = ++approvalRevision;
      request<RunApproval>("/api/v1/runs/" + encodeURIComponent(id) + "/approval", undefined, abort.signal)
        .then((reply) => {
          if (reply.run_id !== id) throw Error("Approval belongs to another run.");
          if (!abort.signal.aborted && revision === approvalRevision) setGate(reply.gate);
        })
        .catch((error) => {
          if (!abort.signal.aborted && revision === approvalRevision) setError(message(error));
        });
    }
    request<RunDetail>(
      "/runs/" + encodeURIComponent(id),
      undefined,
      abort.signal,
    )
      .then(async (result) => {
        if (abort.signal.aborted) return;
        setDetail(result);
        setReplay(result.events);
        if (result.run.status === "waiting") {
          loadApproval();
        }
        const { workflow_id, workflow_version } = result.run;
        request<PublishedTopology>(
          "/api/v1/workflow-definitions/" +
            encodeURIComponent(workflow_id) +
            "/" +
            encodeURIComponent(workflow_version),
          undefined,
          abort.signal,
        )
          .then((definition) => {
            if (!abort.signal.aborted) setTopology(definition);
          })
          .catch((e) => {
            if (!abort.signal.aborted) setError(message(e));
          });
        if (
          ["completed", "failed", "cancelled", "interrupted"].includes(
            result.run.status,
          )
        )
          return;
        await followRun(
          id,
          result.events.at(-1)?.sequence || 0,
          abort.signal,
          (event) => {
            if (abort.signal.aborted) return false;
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
      })
      .catch((e) => {
        if (!abort.signal.aborted) setError(message(e));
      });
    return () => {
      abort.abort();
    };
  }, [id, refresh, live]);
  function changeSource(next: string) {
    upload.current++;
    setSource(next);
    setSnapshot(null);
    setId("");
    setOperator(false);
    setError("");
  }
  async function loadFile(file: File) {
    changeSource("file");
    setLocal(null);
    const rev = upload.current;
    try {
      if (file.size > 8 * 1024 * 1024)
        throw Error("Choose a snapshot of at most 8 MiB.");
      const value = JSON.parse(
        new TextDecoder("utf-8", { fatal: true }).decode(
          await file.arrayBuffer(),
        ),
      );
      if (rev === upload.current) setLocal(readSnapshot(value));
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
        <select
          aria-label="Snapshot source"
          value={source}
          onChange={(e) => changeSource(e.currentTarget.value)}
        >
          <option value="live">Live service</option>
          <option value="sample">Example snapshot</option>
          <option value="file">Local file</option>
        </select>
        {source === "file" ? (
          <label class="studio-file">
            Open snapshot
            <input
              type="file"
              accept=".json"
              onChange={(e) => {
                const file = e.currentTarget.files?.[0];
                e.currentTarget.value = "";
                if (file) loadFile(file);
              }}
            />
          </label>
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
