import { ErrorNotice } from "./feedback";
import { useAction } from "./use-action";
import { useEffect, useMemo, useRef, useState } from "preact/hooks";
import { downloadJson, inputRequest, message, request, reviewedJob, type WorkspaceRole } from "./client";

import { auditColumns, Json, RecordFilter, RecordTabs, Rows, runColumns, text, useRecordFilter, workflowColumns, type Row } from "./records";
import { indexRows } from "./record-index";
import { useReads } from "./use-reads";
import { Select, TextField } from "./select";

type Page = {
  window?: {
    returned: number;
    total: number;
    next_cursor?: string | null;
    truncated?: boolean;
    has_more?: boolean;
  };
  [key: string]: unknown;
};
const views = {
  versions: {
    path: "/api/v1/workflows",
    field: "versions",
    columns: [...workflowColumns, "aliases"],
  },
  schedules: {
    path: "/api/v1/recurring-schedules",
    field: "schedules",
    columns: [
      "schedule_id",
      "workflow_id",
      "status",
      "interval_seconds",
      "cron",
      "timezone",
      "next_run_at",
    ],
  },
  runs: {
    path: "/api/v1/runs?max_items=100",
    field: "runs",
    columns: runColumns,
  },
  audit: {
    path: "/api/v1/audit-events?max_items=100",
    field: "events",
    columns: auditColumns,
  },
  readiness: { path: "/api/v1/operational-readiness", field: "", columns: [] },
} as const;
type View = keyof typeof views;
const dispatchColumns = ["dispatch_id", "status", "completed_at", "run_id"] as const;
function ServiceProbe({ path, title }: { path: string; title: string }) {
  const [status, setStatus] = useState("Checking…");
  useReads([path], setStatus, (signal, receive) => {
    receive(request<{ status: string }>(path, undefined, signal), reply => setStatus(reply.status));
  });
  return (
    <p>
      {title} · {status}
    </p>
  );
}

const emptyRows: Row[] = [];
function usePages(path: string, field: string) {
  const [result, setResult] = useState<{ path: string; page: Page; rows: Row[] } | null>(null);
  const current = result?.path === path ? result : null;
  const {busy, error, setError, clear, read} = useAction();
  function run<T>(fetch: (signal: AbortSignal) => Promise<T>, apply: (value: T) => void) {
    clear();
    return read(fetch, apply);
  }
  function load(cursor = "") {
    const suffix = cursor ? (path.includes("?") ? "&" : "?") + "cursor=" + encodeURIComponent(cursor) : "";
    return run(signal => request<Page>(path + suffix, undefined, signal), next => {
      const items = field ? next[field] : [];
      if (!Array.isArray(items)) throw Error("Unexpected service projection.");
      setResult(old => ({ path, page: next, rows: cursor && old?.path === path ? [...old.rows, ...items] : items }));
    });
  }
  function reset() {
    setResult(null);
    load();
  }
  const cursor = current?.page.window?.next_cursor;
  return { page: current?.page, rows: current?.rows ?? emptyRows, busy, error, setError, run, load, reset,
    older: cursor ? () => load(cursor) : undefined };
}

export function Operator({ openRun, role }: { role: WorkspaceRole; openRun: (id: string) => void }) {
  const [view, setView] = useState<View>("versions"),
    [selected, setSelected] = useState<Row | null>(null);
  const [refresh, setRefresh] = useState(0);
  const spec = views[view];
  const { page: data, rows, busy, error, setError, older, reset } = usePages(spec.path, spec.field);
  const bounds = data?.window, bounded = bounds?.truncated || bounds?.has_more;
  const { entries, change } = useRecordFilter(rows, spec.columns);
  useEffect(() => {
    setSelected(null);
    reset();
  }, [view, refresh]);
  function choose(row: Row) {
    if (view === "runs") openRun(text(row, "run_id"));
    else setSelected(row);
  }
  return (
    <section class="studio-table">
      <div class="studio-viewbar">
        <RecordTabs views={views} value={view} change={setView} />
        <button disabled={busy} onClick={() => setRefresh((v) => v + 1)}>
          Reload
        </button>
        <button
          onClick={async () => {
            try {
              downloadJson(
                "skill2workflow-support-bundle.json",
                await request("/api/v1/support-bundle"),
              );
            } catch (error) {
              setError(message(error));
            }
          }}
        >
          Download support bundle
        </button>
      </div>
      <RecordFilter label="Filter service records" change={change} />
      <ErrorNotice error={error} />
      {bounds && <p>{rows.length} loaded of {bounds.total}{bounded && " · bounded window"}</p>}
      {view === "readiness" ? (
        <div key={refresh}>
          <ServiceProbe path="/healthz" title="Service health" />
          <ServiceProbe path="/readyz" title="Service readiness" />
          {data && <Json data={data} />}
        </div>
      ) : (
        <Rows
          entries={entries}
          columns={views[view].columns}
          choose={choose}
        />
      )}
      {older && <button disabled={busy} onClick={older}>Load older records</button>}
      {data && selected && view === "versions" && (
        <Version role={role}
          key={text(selected, "workflow_id") + ":" + text(selected, "version")}
          row={selected}
          complete={!bounded}
          versions={rows}
          openRun={openRun}
          refresh={() => setRefresh((v) => v + 1)}
        />
      )}
      {data && selected && view === "schedules" && (
        <Dispatches mayReview={role === "admin"}
          key={text(selected, "schedule_id")}
          schedule={text(selected, "schedule_id")}
        />
      )}
      {data && selected && view === "audit" && <Json data={selected} />}
    </section>
  );
}
type RegistryAction = "trigger" | "promote" | "deprecate";

function Version({
  role, row,
  versions,
  complete,
  openRun,
  refresh,
}: {
  role: WorkspaceRole;
  complete: boolean;
  row: Row;
  versions: Row[];
  openRun: (id: string) => void;
  refresh: () => void;
}) {
  const id = text(row, "workflow_id"),
    version = text(row, "version"),
    ref = encodeURIComponent(id) + "/" + encodeURIComponent(version);
  const [input, setInput] = useState("{}"),
    [target, setTarget] = useState(""),
    [data, setData] = useState<unknown>(null);
  const { busy, error, setError, read } = useAction();
  const [ready, setReady] = useState(false),
    [pending, setPending] = useState<RegistryAction | "">("");
  const [run, setRun] = useState("");
  const key = useRef(crypto.randomUUID());
  const [job, setJob] = useState("");
  function inspect<T>(load: (signal: AbortSignal) => Promise<T>, accept?: (reply: T) => void) {
    setError("");
    setPending("");
    return read(load, reply => { setData(reply); accept?.(reply); });
  }
  function inspectPath(path: string) {
    return inspect(signal => request(path, undefined, signal));
  }
  function preflight() {
    return inspect(signal => inputRequest<Row>("/api/v1/workflow-preflights/" + ref, {}, input, signal),
      reply => setReady(reply.ready === true));
  }
  function checkJob() {
    return inspect(signal => reviewedJob(job, "trigger", signal), reply => {
      if (reply.status === "succeeded") {
        setRun(String(reply.run_id));
        setJob("");
      }
    });
  }
  function confirm(action: RegistryAction) {
    if (action === "trigger")
      return inspect(signal => inputRequest<Row>("/api/v1/triggers/" + ref + "?wait_ms=3000",
        {source: "live-ui", idempotency_key: key.current}, input, signal), reply => {
        if (typeof reply.job_id === "string") setJob(reply.job_id);
        else if (typeof reply.run_id === "string") setRun(reply.run_id);
        setReady(false);
      });
    setError("");
    setPending("");
    return read(signal => {
      if (action === "deprecate")
        return request("/api/v1/workflow-deprecations", {workflow_id: id, version,
          expected_checksum: row.checksum, expected_aliases: row.aliases}, signal);
      const production = versions.find(v => v.workflow_id === id && Array.isArray(v.aliases) && v.aliases.includes("production"));
      if (!production && !complete) throw Error("Refresh a complete registry before changing the production alias.");
      return request("/api/v1/workflow-promotions", {workflow_id: id, version,
        alias: "production", expected_current_version: production?.version || ""}, signal);
    }, () => { setData(null); refresh(); });
  }
  return (
    <article class="studio-operator">
      <h3>
        {id} · {version}
      </h3>
      <fieldset disabled={busy}>
        <button onClick={() => inspectPath("/api/v1/workflow-explanations/" + ref)}>Review workflow plan</button>
        <Select label="Compare to" value={target} change={setTarget} placeholder="Select version"
            options={versions.filter(v => v.workflow_id === id && v.version !== version).map(v => text(v, "version"))} />
        <button disabled={!target} onClick={() => inspectPath("/api/v1/workflow-diffs/" + ref + "/" + encodeURIComponent(target))}>
          Compare versions
        </button>
        <TextField label="Trigger input JSON" value={input} multiline change={value => {
          setInput(value);
          setReady(false);
          setPending("");
          setRun("");
          setJob("");
          setData(null);
          key.current = crypto.randomUUID();
        }} />
        <button onClick={preflight}>Check trigger input</button>
        {(role === "admin" || role === "operator") && <button disabled={!ready} onClick={() => setPending("trigger")}>
          Start run
        </button>}
        {job && <button onClick={checkJob}>Check trigger job</button>}
        {run && (
          <button onClick={() => openRun(run)}>Review started run</button>
        )}
        {role === "admin" && row.status === "published" && (
          <>
            <button onClick={() => setPending("promote")}>
              Promote to production
            </button>
            <button onClick={() => setPending("deprecate")}>
              Deprecate version
            </button>
          </>
        )}
        {pending && (
          <div role="group">
            <p>
              {pending} · {id}@{version}
            </p>
            <button onClick={() => confirm(pending)}>Confirm {pending}</button>
            <button onClick={() => setPending("")}>Keep existing state</button>
          </div>
        )}
      </fieldset>
      <ErrorNotice error={error} />
      {data != null && <Json data={data} />}
    </article>
  );
}
function Dispatches({ schedule, mayReview }: { schedule: string; mayReview: boolean }) {
  const [selected, setSelected] = useState<Row | null>(null);
  const [outcome, setOutcome] = useState("no_conclusion"), [confirm, setConfirm] = useState(false);
  const { page, rows, busy, error, load, older, run } = usePages(
    "/api/v1/recurring-schedules/" + encodeURIComponent(schedule) + "/dispatch-pages?max_items=100", "dispatches",
  );
  function record() {
    if (!selected) return;
    setConfirm(false);
    run(signal => request(
      "/api/v1/recurring-schedule-dispatches/" + encodeURIComponent(text(selected, "dispatch_id")) + "/review",
      { expected_completed_at: selected.completed_at, outcome }, signal,
    ), () => {
      setSelected(null);
      load();
    });
  }
  const entries = useMemo(() => indexRows(rows, dispatchColumns)(""), [rows]);
  return (
    <article class="studio-operator">
      <h3>{schedule}</h3>
      <button disabled={busy} onClick={() => load()}>
        Load dispatch evidence
      </button>
      {page && (
        <Rows
          entries={entries}
          columns={dispatchColumns}
          choose={(r) => {
            setSelected(r);
            setConfirm(false);
          }}
        />
      )}
      {older && <button disabled={busy} onClick={older}>Load older dispatches</button>}
      {selected && (
        <>
          <Json data={selected} />
          {mayReview && selected.status === "uncertain" && (
            <fieldset disabled={busy}>
              <Select label="Review outcome" value={outcome} options={["no_conclusion", "effect_confirmed", "effect_not_observed"]}
                   change={value => { setOutcome(value); setConfirm(false); }} />
              <button onClick={() => setConfirm(true)}>Record review</button>
              {confirm && (
                <button onClick={record}>
                  Confirm review for {text(selected, "dispatch_id")}
                </button>
              )}
            </fieldset>
          )}
        </>
      )}
      <ErrorNotice error={error} />
    </article>
  );
}
