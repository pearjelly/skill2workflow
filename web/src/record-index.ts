export type Row = Record<string, unknown>;

export type DisplayRow = { row: Row; key: number; values: string[] };

export function text(row: Row, key: string) {
  const value = row[key];
  return Array.isArray(value) ? value.join(", ") : String(value ?? "");
}

export function indexRows(rows: readonly Row[], columns: readonly string[]) {
  const entries = rows.map((row, key) => {
    const values = columns.map(column => text(row, column));
    return { row, key, values, search: values.map(value => value.toLowerCase()) };
  });
  // Identifiers, versions and statuses often share a prefix across an entire page.
  const common = [...(entries[0]?.search ?? [])];
  for (const { search } of entries) {
    for (let i = 0; i < common.length; i++) {
      const prefix = common[i];
      if (prefix && !search[i].startsWith(prefix)) {
        let end = 0;
        while (end < prefix.length && prefix[end] === search[i][end]) end++;
        common[i] = prefix.slice(0, end);
      }
    }
  }
  const empty: typeof entries = [];
  let previous = "", result = entries;
  return (query: string): DisplayRow[] => {
    if (query === previous) return result;
    if (!query || common.some(prefix => prefix.includes(query))) {
      result = entries;
    } else {
      // Adding characters can only remove matches. A paste or deletion may add them.
      const candidates = query.startsWith(previous) ? result : entries;
      const matches = candidates.filter(entry => entry.search.some(value => value.includes(query)));
      if (matches.length === candidates.length) result = candidates;
      else result = matches.length ? matches : empty;
    }
    previous = query;
    return result;
  };
}
