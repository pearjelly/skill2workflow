import { useEffect, useMemo, useState } from "preact/hooks";
import type { Snapshot } from "./client";

import { RecordFilter, Rows, text, useRecordFilter, type Row } from "./records";
const views = {
  runs: ["run_id", "workflow_id", "status", "current_node"],
  workflows: ["workflow_id", "version", "status"],
  audit_events: ["type", "workflow_id", "run_id", "timestamp"],
  connectors: ["id", "name", "kind", "status"],
  version_comparisons: [
    "workflow_id",
    "versions",
    "from_status",
    "to_status",
    "node_count_delta",
    "edge_count_delta",
  ],
} as const;
const titles = {
  runs: "Runs",
  workflows: "Registry",
  audit_events: "Audit",
  connectors: "Connectors",
  version_comparisons: "Version changes",
};
type Tab = keyof typeof views;
export function readSnapshot(value: unknown): Snapshot {
  if (!value || typeof value !== "object")
    throw Error("Choose a control-plane snapshot.");
  const data = value as Row;
  if (
    data.schema_version !== "skill2workflow-control-snapshot-0.1.0" ||
    !data.summary ||
    typeof data.summary !== "object" ||
    [
      "workflow_count",
      "run_count",
      "audit_event_count",
      "connector_count",
    ].some((k) => {
      const n = (data.summary as Row)[k];
      return typeof n !== "number" || !Number.isSafeInteger(n) || n < 0;
    }) ||
    !data.operator_insights ||
    Object.keys(views).some(
      (k) =>
        !Array.isArray(data[k]) ||
        (data[k] as unknown[]).some(
          (v) => !v || typeof v !== "object" || Array.isArray(v),
        ),
    )
  ) {
    throw Error("Unrecognized control-plane snapshot.");
  }
  return data as Snapshot;
}
export function SnapshotRecords({
  snapshot,
  openRun,
}: {
  snapshot: Snapshot;
  openRun?: (id: string) => void;
}) {
  const [tab, setTab] = useState<Tab>("runs");
  const [selected, setSelected] = useState<Row | null>(null);
  useEffect(() => setSelected(null), [snapshot, tab]);
  const columns = views[tab],
    records = snapshot[tab],
    bounds = snapshot.window?.[tab];
  const { entries, change } = useRecordFilter(records, columns);
  const summary = useMemo(() => JSON.stringify(
    { summary: snapshot.summary, insights: snapshot.operator_insights }, null, 2,
  ), [snapshot]);
  return (
    <section>
      <dl class="studio-stats">
        {(
          [
            ["Workflow versions", snapshot.summary.workflow_count],
            ["Runs", snapshot.summary.run_count],
            ["Audit events", snapshot.summary.audit_event_count],
            ["Connectors", snapshot.summary.connector_count],
          ] as const
        ).map(([label, count]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>{count}</dd>
          </div>
        ))}
      </dl>
      <div class="studio-viewbar">
        {(Object.keys(views) as Tab[]).map((k) => (
          <button key={k} aria-pressed={k === tab} onClick={() => setTab(k)}>
            {titles[k]}
          </button>
        ))}
        <RecordFilter label="Filter records" change={change} />
      </div>
      <details>
        <summary>Summary and operator insights</summary>
        <pre class="studio-json">
          {summary}
        </pre>
      </details>
      {bounds && (
        <p>
          {bounds.returned} shown of {bounds.total}
        </p>
      )}
      <div class="studio-table">
        <Rows entries={entries} columns={columns}
          choose={(row) => tab === "runs" && openRun ? openRun(text(row, "run_id")) : setSelected(row)} />
      </div>
      {selected && (
        <pre class="studio-json">{JSON.stringify(selected, null, 2)}</pre>
      )}
    </section>
  );
}
