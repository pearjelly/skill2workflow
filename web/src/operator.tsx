import { useEffect, useMemo, useRef, useState } from "preact/hooks";
import { downloadJson, inputRequest, message, request, type WorkspaceRole } from "./client";

import { RecordFilter, Rows, text, useRecordFilter, type Row } from "./records";
import { indexRows } from "./record-index";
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
    columns: ["workflow_id", "version", "status", "aliases"],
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
    columns: ["run_id", "workflow_id", "status", "current_node"],
  },
  audit: {
    path: "/api/v1/audit-events?max_items=100",
    field: "events",
    columns: ["type", "workflow_id", "run_id", "timestamp"],
  },
  readiness: { path: "/api/v1/operational-readiness", field: "", columns: [] },
} as const;
type View = keyof typeof views;
const dispatchColumns = ["dispatch_id", "status", "completed_at", "run_id"] as const;
function Json({ data }: { data: unknown }) {
  return <pre class="studio-json">{JSON.stringify(data, null, 2)}</pre>;
}
function ServiceProbe({ path, title }: { path: string; title: string }) {
  const [status, setStatus] = useState("Checking…");
  useEffect(() => {
    const abort = new AbortController();
    request<{ status: string }>(path, undefined, abort.signal)
      .then((reply) => {
        if (!abort.signal.aborted) setStatus(reply.status);
      })
      .catch((error) => {
        if (!abort.signal.aborted) setStatus(message(error));
      });
    return () => abort.abort();
  }, [path]);
  return (
    <p>
      {title} · {status}
    </p>
  );
}

export function Operator({ openRun, role }: { role: WorkspaceRole; openRun: (id: string) => void }) {
  const [view, setView] = useState<View>("versions"),
    [selected, setSelected] = useState<Row | null>(null);
  const [data, setData] = useState<Page | null>(null),
    [rows, setRows] = useState<Row[]>([]),
    [refresh, setRefresh] = useState(0);
  const { entries, change } = useRecordFilter(rows, views[view].columns);
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const abort = useRef<AbortController | null>(null);
  async function load(cursor = "") {
    abort.current?.abort();
    const controller = new AbortController();
    abort.current = controller;
    const spec = views[view];
    setBusy(true);
    setError("");
    try {
      const page = await request<Page>(
        spec.path + (cursor ? "&cursor=" + encodeURIComponent(cursor) : ""),
        undefined,
        controller.signal,
      );
      const next = spec.field ? page[spec.field] : [];
      if (!Array.isArray(next))
        throw new Error("Unexpected service projection.");
      if (!controller.signal.aborted) {
        setRows((old) => (cursor ? [...old, ...next] : next));
        setData(page);
      }
    } catch (e) {
      if (!controller.signal.aborted) setError(message(e));
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  useEffect(() => {
    setSelected(null);
    setData(null);
    setRows([]);
    load();
    return () => abort.current?.abort();
  }, [view, refresh]);
  function choose(row: Row) {
    if (view === "runs") openRun(text(row, "run_id"));
    else setSelected(row);
  }
  return (
    <section class="studio-table">
      <div class="studio-viewbar">
        {(Object.keys(views) as View[]).map((k) => (
          <button aria-pressed={k === view} onClick={() => setView(k)}>
            {k}
          </button>
        ))}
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
      {error && <p role="alert">{error}</p>}
      {data?.window && (
        <p>
          {rows.length} loaded of {data.window.total}
          {data.window.truncated || data.window.has_more
            ? " · bounded window"
            : ""}
        </p>
      )}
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
      {data?.window?.next_cursor && (
        <button disabled={busy} onClick={() => load(data.window!.next_cursor!)}>
          Load older records
        </button>
      )}
      {selected && view === "versions" && (
        <Version role={role}
          key={text(selected, "workflow_id") + ":" + text(selected, "version")}
          row={selected}
          complete={!data?.window?.truncated && !data?.window?.has_more}
          versions={rows}
          openRun={openRun}
          refresh={() => setRefresh((v) => v + 1)}
        />
      )}
      {selected && view === "schedules" && (
        <Dispatches mayReview={role === "admin"}
          key={text(selected, "schedule_id")}
          schedule={text(selected, "schedule_id")}
        />
      )}
      {selected && view === "audit" && <Json data={selected} />}
    </section>
  );
}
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
    [error, setError] = useState(""),
    [data, setData] = useState<unknown>(null);
  const [ready, setReady] = useState(false),
    [pending, setPending] = useState(""),
    [busy, setBusy] = useState(false);
  const abort = useRef(new AbortController()),
    [run, setRun] = useState("");
  const key = useRef(crypto.randomUUID());
  const [job, setJob] = useState("");
  useEffect(() => () => abort.current.abort(), []);
  async function act(action: string) {
    if (busy) return;
    setBusy(true);
    setError("");
    setPending("");
    try {
      let response;
      const post = (path: string, body?: unknown) =>
        request<Row>(path, body, abort.current.signal);
      if (action === "explain")
        response = await post("/api/v1/workflow-explanations/" + ref);
      if (action === "compare")
        response = await post(
          "/api/v1/workflow-diffs/" + ref + "/" + encodeURIComponent(target),
        );
      if (action === "check") {
        response = await inputRequest<Row>(
          "/api/v1/workflow-preflights/" + ref,
          {},
          input,
          abort.current.signal,
        );
        if (!abort.current.signal.aborted) setReady(response.ready === true);
      }
      if (action === "trigger") {
        response = await inputRequest<Row>(
          "/api/v1/triggers/" + ref + "?wait_ms=3000",
          { source: "live-ui", idempotency_key: key.current },
          input,
          abort.current.signal,
        );
        if (!abort.current.signal.aborted) {
          if (typeof response.job_id === "string") setJob(response.job_id);
          else if (typeof response.run_id === "string") setRun(response.run_id);
          setReady(false);
        }
      }
      if (action === "job") {
        response = await post("/api/v1/jobs/" + encodeURIComponent(job));
        if (response.job_id !== job || response.operation !== "trigger")
          throw Error("Unexpected trigger job.");
        if (!abort.current.signal.aborted && response.status === "succeeded") {
          setRun(String(response.run_id));
          setJob("");
        }
      }
      if (action === "promote" || action === "deprecate") {
        const production = versions.find(
          (v) =>
            v.workflow_id === id &&
            Array.isArray(v.aliases) &&
            v.aliases.includes("production"),
        );
        if (action === "promote" && !production && !complete)
          throw Error(
            "Refresh a complete registry before changing the production alias.",
          );
        const path =
          "/api/v1/workflow-" +
          (action === "promote" ? "promotions" : "deprecations");
        await post(path, {
          workflow_id: id,
          version,
          ...(action === "promote"
            ? {
                alias: "production",
                expected_current_version: production?.version || "",
              }
            : {
                expected_checksum: row.checksum,
                expected_aliases: row.aliases,
              }),
        });
        if (!abort.current.signal.aborted) refresh();
      }
      if (!abort.current.signal.aborted) setData(response);
    } catch (e) {
      if (!abort.current.signal.aborted) setError(message(e));
    } finally {
      if (!abort.current.signal.aborted) setBusy(false);
    }
  }
  return (
    <article class="studio-operator">
      <h3>
        {id} · {version}
      </h3>
      <fieldset disabled={busy}>
        <button onClick={() => act("explain")}>Review workflow plan</button>
        <label>
          Compare to
          <select
            value={target}
            onChange={(e) => setTarget(e.currentTarget.value)}
          >
            <option value="">Select version</option>
            {versions
              .filter((v) => v.workflow_id === id && v.version !== version)
              .map((v) => (
                <option>{text(v, "version")}</option>
              ))}
          </select>
        </label>
        <button disabled={!target} onClick={() => act("compare")}>
          Compare versions
        </button>
        <label>
          Trigger input JSON
          <textarea
            value={input}
            onInput={(e) => {
              setInput(e.currentTarget.value);
              setReady(false);
              setPending("");
              setRun("");
              setJob("");
              setData(null);
              key.current = crypto.randomUUID();
            }}
          />
        </label>
        <button onClick={() => act("check")}>Check trigger input</button>
        {(role === "admin" || role === "operator") && <button disabled={!ready} onClick={() => setPending("trigger")}>
          Start run
        </button>}
        {job && <button onClick={() => act("job")}>Check trigger job</button>}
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
            <button onClick={() => act(pending)}>Confirm {pending}</button>
            <button onClick={() => setPending("")}>Keep existing state</button>
          </div>
        )}
      </fieldset>
      {error && <p role="alert">{error}</p>}
      {data != null && <Json data={data} />}
    </article>
  );
}
function Dispatches({ schedule, mayReview }: { schedule: string; mayReview: boolean }) {
  const [page, setPage] = useState<Page | null>(null),
    [rows, setRows] = useState<Row[]>([]),
    [selected, setSelected] = useState<Row | null>(null);
  const [outcome, setOutcome] = useState("no_conclusion"),
    [confirm, setConfirm] = useState(false),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const abort = useRef(new AbortController());
  useEffect(() => () => abort.current.abort(), []);
  async function load(cursor = "") {
    setBusy(true);
    setError("");
    try {
      const next = await request<Page>(
        "/api/v1/recurring-schedules/" +
          encodeURIComponent(schedule) +
          "/dispatch-pages?max_items=100" +
          (cursor ? "&cursor=" + encodeURIComponent(cursor) : ""),
        undefined,
        abort.current.signal,
      );
      if (!abort.current.signal.aborted) {
        setPage(next);
        setRows((old) => [
          ...(cursor ? old : []),
          ...(next.dispatches as Row[]),
        ]);
      }
    } catch (e) {
      if (!abort.current.signal.aborted) setError(message(e));
    } finally {
      if (!abort.current.signal.aborted) setBusy(false);
    }
  }
  async function record() {
    if (!selected) return;
    setConfirm(false);
    setBusy(true);
    try {
      await request(
        "/api/v1/recurring-schedule-dispatches/" +
          encodeURIComponent(text(selected, "dispatch_id")) +
          "/review",
        { expected_completed_at: selected.completed_at, outcome },
        abort.current.signal,
      );
      if (!abort.current.signal.aborted) {
        setSelected(null);
        await load();
      }
    } catch (e) {
      if (!abort.current.signal.aborted) setError(message(e));
    } finally {
      if (!abort.current.signal.aborted) setBusy(false);
    }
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
      {page?.window?.next_cursor && (
        <button disabled={busy} onClick={() => load(page.window!.next_cursor!)}>
          Load older dispatches
        </button>
      )}
      {selected && (
        <>
          <Json data={selected} />
          {mayReview && selected.status === "uncertain" && (
            <fieldset disabled={busy}>
              <label>
                Review outcome
                <select
                  value={outcome}
                  onChange={(e) => {
                    setOutcome(e.currentTarget.value);
                    setConfirm(false);
                  }}
                >
                  {[
                    "no_conclusion",
                    "effect_confirmed",
                    "effect_not_observed",
                  ].map((o) => (
                    <option>{o}</option>
                  ))}
                </select>
              </label>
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
      {error && <p role="alert">{error}</p>}
    </article>
  );
}
