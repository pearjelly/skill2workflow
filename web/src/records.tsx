import type { ComponentChildren } from "preact";
import { useMemo, useRef, useState } from "preact/hooks";
import { indexRows, type Row } from "./record-index";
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

export function Records({ rows, columns, choose, filter, toolbar, scroll, children }: {
  rows: readonly Row[]; columns: readonly string[]; choose(row: Row): void;
  filter?: string; toolbar?: ComponentChildren; scroll?: boolean; children?: ComponentChildren;
}) {
  const search = useMemo(() => indexRows(rows, columns, !!filter), [rows, columns, filter]);
  const query = useRef("");
  const [, update] = useState(0);
  const entries = search(query.current);
  function change(raw: string) {
    const before = search(query.current);
    query.current = raw.trim().toLowerCase();
    // The uncontrolled input displays every keystroke, including refinements with the same matches.
    if (search(query.current) !== before) update(revision => revision + 1);
  }
  const field = filter && <input type="search" aria-label={filter} placeholder={filter}
    onCompositionEnd={e => change(e.currentTarget.value)}
    onInput={e => { if (!(e as InputEvent).isComposing) change(e.currentTarget.value); }} />;
  const select = useRef(choose);
  select.current = choose;
  const table = useMemo(() => columns.length > 0 && <table>
    <thead><tr>{columns.map(key => <th key={key}>{key.replaceAll("_", " ")}</th>)}</tr></thead>
    <tbody>{entries.map(({ row, key, values }) =>
      <tr key={key}>{values.map((value, i) =>
        <td key={columns[i]}>{i ? value : <button onClick={() => select.current(row)}>{value || "Details"}</button>}</td>
      )}</tr>
    )}</tbody>
  </table>, [entries, columns]);
  return <>
    {toolbar ? <div class="studio-viewbar">{toolbar}{field}</div> : field}
    {children}
    {scroll ? <div class="studio-table">{table}</div> : table}
  </>;
}
