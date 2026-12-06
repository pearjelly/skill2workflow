import { useMemo, useRef, useState } from "preact/hooks";
import { indexRows, type DisplayRow, type Row } from "./record-index";
export { text, type Row } from "./record-index";

export const runColumns = ["run_id", "workflow_id", "status", "current_node"] as const;
export const workflowColumns = ["workflow_id", "version", "status"] as const;
export const auditColumns = ["type", "workflow_id", "run_id", "timestamp"] as const;

export function RecordTabs<K extends string>({ views, value, change }: {
  views: Record<K, { title?: string; columns: readonly string[] }>; value: K; change: (key: K) => void;
}) {
  return <>{(Object.keys(views) as K[]).map(key => (
    <button key={key} aria-pressed={key === value} onClick={() => change(key)}>{views[key].title ?? key}</button>
  ))}</>;
}
export function Json({ data }: { data: unknown }) {
  return <pre class="studio-json">{JSON.stringify(data, null, 2)}</pre>;
}

export function RecordFilter({ label, change }: { label: string; change: (value: string) => void }) {
  const publish = (value: string) => change(value.trim().toLowerCase());
  return <input type="search" aria-label={label} placeholder={label}
    onCompositionEnd={(e) => publish(e.currentTarget.value)}
    onInput={(e) => { if (!(e as InputEvent).isComposing) publish(e.currentTarget.value); }} />;
}

export function useRecordFilter(rows: readonly Row[], columns: readonly string[]) {
  const search = useMemo(() => indexRows(rows, columns), [rows, columns]);
  const query = useRef("");
  const [, update] = useState(0);
  const entries = search(query.current);
  function change(value: string) {
    const before = search(query.current);
    query.current = value;
    // The uncontrolled input displays every keystroke, including refinements with the same matches.
    if (search(value) !== before) update(revision => revision + 1);
  }
  return { entries, change };
}

export function Rows({ entries, columns, choose }: {
  entries: readonly DisplayRow[];
  columns: readonly string[];
  choose: (row: Row) => void;
}) {
  const select = useRef(choose);
  select.current = choose;
  return useMemo(() => <table>
    <thead><tr>{columns.map(key => <th key={key}>{key.replaceAll("_", " ")}</th>)}</tr></thead>
    <tbody>{entries.map(({ row, key, values }) =>
      <tr key={key}>{values.map((value, i) =>
        <td key={columns[i]}>{i ? value : <button onClick={() => select.current(row)}>{value || "Details"}</button>}</td>
      )}</tr>
    )}</tbody>
  </table>, [entries, columns]);
}
