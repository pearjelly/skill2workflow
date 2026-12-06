import { test } from "node:test";
import assert from "node:assert/strict";
import { followRun } from "./events.ts";

function event(id: number, run = "run_demo") {
  return (
    "id: " +
    id +
    "\r\nevent: run_event\r\ndata: " +
    JSON.stringify({
      run_id: run,
      sequence: id,
      event: { type: "node_started", node_id: "start" },
    }) +
    "\r\n\r\n"
  );
}
function stream(body: string) {
  return new Response(body, {
    headers: { "Content-Type": "text/event-stream" },
  });
}
test("reconnects from the last received sequence and ignores repeated events", async (t) => {
  const cursors: string[] = [];
  t.mock.method(globalThis, "fetch", async (_url, options) => {
    cursors.push(options.headers["Last-Event-ID"]);
    return stream(
      cursors.length === 1 ? event(8) + event(9) : event(9) + event(10),
    );
  });
  const received: number[] = [];
  await followRun("run_demo", 8, new AbortController().signal, (row) => {
    received.push(row.sequence);
    return row.sequence < 10;
  });
  assert.deepEqual(received, [9, 10]);
  assert.deepEqual(cursors, ["8", "9"]);
});
test("rejects a gap or a different run", async (t) => {
  const mock = t.mock.method(globalThis, "fetch");
  for (const payload of [event(3), event(1, "run_other")]) {
    mock.mock.mockImplementation(async () => stream(payload));
    await assert.rejects(
      followRun("run_demo", 0, new AbortController().signal, () => false),
    );
  }
});
