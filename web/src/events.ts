import type { EventRecord } from "./client";

interface RunEvent {
  run_id: string;
  sequence: number;
  event: EventRecord;
}
function parseFrame(
  frame: string,
  id: string,
  cursor: number,
): RunEvent | null {
  let kind = "",
    eventId = "";
  const payload: string[] = [];
  for (const line of frame.split("\n")) {
    if (line.startsWith("event:")) kind = line.slice(6).trim();
    else if (line.startsWith("id:")) eventId = line.slice(3).trim();
    else if (line.startsWith("data:")) payload.push(line.slice(5).trimStart());
  }
  if (kind !== "run_event") return null;
  const entry: RunEvent = JSON.parse(payload.join("\n"));
  if (
    entry.run_id !== id ||
    !Number.isSafeInteger(entry.sequence) ||
    String(entry.sequence) !== eventId ||
    !entry.event ||
    typeof entry.event.type !== "string"
  )
    throw new Error("Invalid run event.");
  if (entry.sequence <= cursor) return null;
  if (entry.sequence !== cursor + 1)
    throw new Error("Run event sequence skipped. Refresh the run.");
  return entry;
}
export async function followRun(
  id: string,
  cursor: number,
  signal: AbortSignal,
  receive: (event: EventRecord) => boolean,
) {
  // Resume at the stored sequence after a dropped TCP stream, including the first request.
  while (!signal.aborted) {
    let response: Response | undefined;
    try {
      response = await fetch(
        "/api/v1/runs/" + encodeURIComponent(id) + "/events/stream",
        {
          signal,
          redirect: "error",
          credentials: "same-origin",
          cache: "no-store",
          headers: {
            "Last-Event-ID": String(cursor),
            Accept: "text/event-stream",
          },
        },
      );
    } catch (e) {
      if (signal.aborted) return;
    }
    if (response) {
      if (
        !response.ok ||
        !response.headers
          .get("content-type")
          ?.startsWith("text/event-stream") ||
        !response.body
      )
        throw new Error("Run stream unavailable. Refresh the run.");
      const reader = response.body
        .pipeThrough(new TextDecoderStream())
        .getReader();
      let buffer = "";
      try {
        while (!signal.aborted) {
          let chunk;
          try {
            chunk = await reader.read();
          } catch {
            break;
          }
          if (chunk.done) break;
          buffer += chunk.value;
          buffer = buffer.replaceAll("\r\n", "\n");
          for (
            let end = buffer.indexOf("\n\n");
            end !== -1;
            end = buffer.indexOf("\n\n")
          ) {
            if (end > 128 * 1024)
              throw new Error("Run event exceeds the display limit.");
            const entry = parseFrame(buffer.slice(0, end), id, cursor);
            buffer = buffer.slice(end + 2);
            if (entry) {
              cursor = entry.sequence;
              if (!receive({ ...entry.event, sequence: cursor })) return;
            }
          }
          if (buffer.length > 128 * 1024)
            throw new Error("Run event exceeds the display limit.");
        }
      } finally {
        await reader.cancel().catch(() => {});
        reader.releaseLock();
      }
    }
    if (!signal.aborted)
      await new Promise<void>((resolve) => setTimeout(resolve, 1000));
  }
}
