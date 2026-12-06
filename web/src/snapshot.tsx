import { useEffect, useMemo, useState } from "preact/hooks";
import type { Snapshot } from "./client";

import { auditColumns, Json, RecordFilter, RecordTabs, Rows, runColumns, text, useRecordFilter, workflowColumns, type Row } from "./records";
const views = {
  runs: { title: "Runs", columns: runColumns },
  workflows: { title: "Registry", columns: workflowColumns },
  audit_events: { title: "Audit", columns: auditColumns },
  connectors: { title: "Connectors", columns: ["id", "name", "kind", "status"] },
  version_comparisons: { title: "Version changes", columns: [
    "workflow_id", "versions", "from_status", "to_status", "node_count_delta", "edge_count_delta",
  ] },
} as const;
const stats = {
  workflow_count: "Workflow versions", run_count: "Runs", audit_event_count: "Audit events", connector_count: "Connectors",
};
const countFields = Object.keys(stats) as (keyof typeof stats)[];
type Tab = keyof typeof views;
export function readSnapshot(value: unknown): Snapshot {
  if (!value || typeof value !== "object")
    throw Error("Choose a control-plane snapshot.");
  const data = value as Row;
  if (
    data.schema_version !== "skill2workflow-control-snapshot-0.1.0" ||
    !data.summary ||
    typeof data.summary !== "object" ||
    countFields.some((k) => {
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
  const {columns} = views[tab],
    records = snapshot[tab],
    bounds = snapshot.window?.[tab];
  const { entries, change } = useRecordFilter(records, columns);
  const summary = useMemo(() => JSON.stringify(
    { summary: snapshot.summary, insights: snapshot.operator_insights }, null, 2,
  ), [snapshot]);
  return (
    <section>
      <dl class="studio-stats">
        {countFields.map(key => (
          <div key={key}>
            <dt>{stats[key]}</dt>
            <dd>{snapshot.summary[key]}</dd>
          </div>
        ))}
      </dl>
      <div class="studio-viewbar">
        <RecordTabs views={views} value={tab} change={setTab} />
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
      {selected && <Json data={selected} />}
    </section>
  );
}
