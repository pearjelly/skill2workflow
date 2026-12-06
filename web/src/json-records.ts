/** Shape checks that the offline editor and monitor need before rendering untrusted JSON. */
export type JsonRecord = Record<string, unknown>;

export function isRecord(value: unknown): value is JsonRecord {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}
export function rows(value: unknown, accepts?: (row: JsonRecord) => boolean): value is JsonRecord[] {
  return Array.isArray(value) && value.every(row => isRecord(row) && (!accepts || accepts(row)));
}
