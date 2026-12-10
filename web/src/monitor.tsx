import { ActionButtons, ErrorNotice } from "./feedback";
import { useAction } from "./use-action";
import { useState, useMemo } from "preact/hooks";
import {
  request, matchesWorkflow,
  type Snapshot,
  type RunDetail,
  type EventRecord,
  type PublishedTopology,
  type RunApproval,
  type WorkspaceRole,
} from "./client";
import { WorkflowGraph } from "./graph";
import { followRun } from "./events";
import { FilePicker, readFile } from "./documents";
import { Approval } from "./approval";
import { Operator } from "./operator";

import { readSnapshot, SnapshotRecords } from "./snapshot";

import { useReads, useResource } from "./use-reads";
import { Select } from "./select";

export function Monitor({ role }: { role: WorkspaceRole }) {
  const [remote, setRemote] = useState<{snapshot: Snapshot; revision: number} | null>(null);
  const [panel, setPanel] = useState<"snapshot" | "operator" | {run: string}>("snapshot");
  const openRun = (run: string) => setPanel({run});
  const [refresh, setRefresh] = useState(0);
  const {error, setError, clear, read} = useAction();
  const [source, setSource] = useState("live");
  const live = source === "live";
  const [local, setLocal] = useState<Snapshot | null>(null);
  const snapshot = source === "file" ? local : remote?.snapshot;
  const visibleRemote = source !== "file" && panel !== "operator" && remote?.revision !== refresh;
  const snapshotPath = visibleRemote ? (live ? "/api/v1/control-snapshot" : "../examples/control-plane-snapshot.json") : null;
  useResource<Snapshot>(snapshotPath, result => setRemote({snapshot: readSnapshot(result), revision: refresh}), setError, refresh);
  function reload() { setError(""); setRefresh(n => n + 1); }
  function changeSource(next: string) {
    clear();
    setSource(next);
    setRemote(null);
    setPanel("snapshot");
  }
  function loadFile(file: File) {
    changeSource("file");
    setLocal(null);
    read(() => readFile(file, 8, "snapshot"), text => setLocal(readSnapshot(JSON.parse(text))));
  }
  return (
    <section class="studio-monitor">
      <header>
        <h2>Control plane</h2>
        <Select aria-label="Snapshot source" value={source} change={changeSource}
          options={[["live", "Live service"], ["sample", "Example snapshot"], ["file", "Local file"]]} />
        {source === "file" ? (
          <FilePicker label="Open snapshot" open={loadFile} />
        ) : (
          <button onClick={reload}>Refresh</button>
        )}
        {live && <button onClick={() => { setError(""); setPanel(panel === "operator" ? "snapshot" : "operator"); }}>
          {panel === "operator" ? "View snapshot" : "Operator tools"}
        </button>}
      </header>
      <ErrorNotice error={error} />
      {live && panel === "operator" ? <Operator role={role} openRun={openRun} refresh={refresh} reload={reload} />
        : snapshot && <SnapshotRecords snapshot={snapshot} openRun={live ? openRun : undefined} />}
      {live && typeof panel === "object" && panel.run && <RunInspector key={panel.run} id={panel.run} role={role} refresh={refresh}
        reload={reload} fail={setError} />}
    </section>
  );
}

type RunWindow = Pick<RunDetail, "run" | "events"> & { refresh: number };
const boundaries = new Set(["run_completed", "run_failed", "run_cancelled", "run_interrupted", "human_gate_waiting", "human_gate_resumed"]);

function RunInspector({ id, role, refresh, reload, fail }: {
  id: string; role: WorkspaceRole; refresh: number; reload(): void; fail(error: string): void;
}) {
  const [observed, setObserved] = useState<RunWindow | null>(null);
  const [topology, setTopology] = useState<PublishedTopology | null>(null);
  const [gate, setGate] = useState<RunApproval["gate"]>(null);
  const [approvalRevision, refreshApproval] = useState(0);
  const [position, inspect] = useState<EventRecord | string | null>(null);
  const run = observed?.run;
  const fresh = observed?.refresh === refresh;
  const waiting = fresh && run?.status === "waiting";
  useReads([refresh], fail, (signal, receive) => {
    setGate(null);
    const detail = request<RunDetail>("/runs/" + encodeURIComponent(id), undefined, signal).catch(error => {
      if (!signal.aborted) setObserved(null);
      throw error;
    });
    receive(detail, async result => {
      if (result.run.run_id !== id) {
        setObserved(null);
        throw Error("Run detail belongs to another run.");
      }
      setObserved({run: result.run, events: result.events, refresh});
      if (result.run.status === "waiting") refreshApproval(n => n + 1);
      if (["completed", "failed", "cancelled", "interrupted"].includes(result.run.status)) return;
      await followRun(id, result.events.at(-1)?.sequence || 0, signal, event => {
        if (signal.aborted) return false;
        setObserved(current => current && {...current, events: [...current.events.slice(-99), event]});
        if (event.type === "gate_vote_recorded") refreshApproval(n => n + 1);
        if (!boundaries.has(event.type)) return true;
        reload();
        return false;
      });
    });
  });
  useResource<RunApproval>(waiting ? "/api/v1/runs/" + encodeURIComponent(id) + "/approval" : null, result => {
    if (result.run_id !== id) throw Error("Approval belongs to another run.");
    setGate(result.gate);
  }, fail, approvalRevision);
  const target = fresh && run ? {id: run.workflow_id, version: run.workflow_version} : null;
  const definition = target && !matchesWorkflow(topology?.workflow, target)
    ? "/api/v1/workflow-definitions/" + encodeURIComponent(target.id) + "/" + encodeURIComponent(target.version) : null;
  useResource<PublishedTopology>(definition, reply => {
    if (!target || !matchesWorkflow(reply.workflow, target)) throw Error("Topology belongs to another workflow version.");
    setTopology(reply);
  }, fail);
  const selected = typeof position === "string" ? position : position?.node_id;
  const events = observed?.events;
  const latestNode = useMemo(() => {
    if (events) for (let i = events.length - 1; i >= 0; i--)
      if (events[i].node_id) return events[i].node_id;
    return run?.current_node;
  }, [events, run?.current_node]);
  const active = position === null ? latestNode : undefined;

  if (!run || !events) return null;
  const mayApprove = role === "admin" || role === "approver";
  const label = (event: EventRecord) => event.sequence + " · " + event.type + " · " + (event.node_id || run.workflow_id);
  const shown = typeof position === "string" ? events.filter(e => e.node_id === position) : events;
  return <article>
    <header><h3>{id}</h3><span>{run.status}</span></header>
    {waiting && gate && (mayApprove
      ? <Approval key={gate.node.id + ":" + gate.expected_waiting_sequence} runId={id} node={gate.node}
          votesRecorded={gate.votes_recorded} sequence={gate.expected_waiting_sequence} onDecided={reload} />
      : <p>{gate.node.title} · Waiting for approval</p>)}
    {fresh && (role === "admin" || role === "operator") && ["waiting", "running", "created"].includes(run.status) &&
      <CancelRun key={refresh} id={id} onReview={reload} />}
    {topology && <WorkflowGraph workflow={topology} selected={selected ?? ""} onSelect={inspect} active={active} />}
    {position !== null && <div class="studio-viewbar">
      <output aria-label="Replay position">{typeof position === "string" ? "Events for " + position : label(position)}</output>
      <button onClick={() => inspect(null)}>Follow latest event</button>
    </div>}
    {!shown.length && typeof position === "string" && <p>No events for this node in the current window.</p>}
    <ol aria-label="Run event history">{shown.map(event => <li key={event.sequence}>
      <button aria-pressed={typeof position === "object" && position?.sequence === event.sequence}
        onClick={() => inspect(event)}>{label(event)}</button>
    </li>)}</ol>
  </article>;
}

function CancelRun({ id, onReview }: { id: string; onReview: () => void }) {
  const [confirm, setConfirm] = useState(false),
    [attempted, setAttempted] = useState(false);
  const { error, read } = useAction();
  function cancel() {
    if (attempted) return;
    return read(signal => {
      setAttempted(true);
      return request<{run_id: string; status: string}>("/runs/" + encodeURIComponent(id) + "/cancel", {}, signal);
    }, result => {
      if (result.run_id !== id || !result.status) throw Error("Cancellation unconfirmed.");
      onReview();
    });
  }
  return (
    <section>
      {!confirm ? (
        <button onClick={() => setConfirm(true)}>Cancel run</button>
      ) : (
        <>
          <p>Request cancellation of {id}?</p>
          <ActionButtons disabled={attempted} actions={[
            ["Confirm cancellation", cancel], ["Keep running", () => setConfirm(false)],
          ]} />
        </>
      )}
      <ErrorNotice error={error} review={onReview} />
    </section>
  );
}
