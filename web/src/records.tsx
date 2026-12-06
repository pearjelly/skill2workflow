import { useMemo } from "preact/hooks";

export type Row = Record<string, unknown>;

export function text(row: Row, key: string) {
  const value = row[key];
  return Array.isArray(value) ? value.join(", ") : String(value ?? "");
}

export function RecordFilter({ label, change }: { label: string; change: (value: string) => void }) {
  const publish = (value: string) => change(value.trim().toLowerCase());
  return <input type="search" aria-label={label} placeholder={label}
    onCompositionEnd={(e) => publish(e.currentTarget.value)}
    onInput={(e) => { if (!(e as InputEvent).isComposing) publish(e.currentTarget.value); }} />;
}

export function Rows({ rows, columns, choose, filter }: {
  rows: readonly Row[];
  columns: readonly string[];
  choose: (row: Row) => void;
  filter: string;
}) {
  const index = useMemo(() => rows.map((row, key) => {
    const values = columns.map(column => text(row, column));
    return { row, key, values, search: values.map(value => value.toLowerCase()) };
  }), [rows, columns]);
  const visible = useMemo(() => filter
    ? index.filter(entry => entry.search.some(value => value.includes(filter)))
    : index, [index, filter]);
  return <table>
    <thead><tr>{columns.map(key => <th key={key}>{key.replaceAll("_", " ")}</th>)}</tr></thead>
    <tbody>{visible.map(({ row, key, values }) =>
      <tr key={key}>{values.map((value, i) =>
        <td key={columns[i]}>{i ? value : <button onClick={() => choose(row)}>{value || "Details"}</button>}</td>
      )}</tr>
    )}</tbody>
  </table>;
}
