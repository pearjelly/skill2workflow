import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import { inputRequest, objectRequest, request, reviewedJob } from "./client.ts";

const context = { window: {} };
vm.runInNewContext(
  readFileSync(new URL("../editor-json.js", import.meta.url), "utf8"),
  context,
);
globalThis.window = context.window;

test("staged input retains raw decimal, integer, and negative zero tokens", async (t) => {
  let sent = "";
  t.mock.method(globalThis, "fetch", async (_url, options) => {
    sent = options.body;
    assert.deepEqual(options.headers, { "Content-Type": "application/json" });
    return Response.json({ ready: true });
  });
  const input = '{"n":1.0,"integer":9007199254740993,"zero":-0.0}';
  await inputRequest(
    "/api/v1/draft-input-preflights",
    { report_version: "0.3.0" },
    input,
  );
  assert.equal(sent, '{"report_version":"0.3.0","input":' + input + "}");
  await objectRequest("/api/v1/runs/sample/resume", { approved: true }, "form", input);
  assert.equal(sent, '{"approved":true,"form":' + input + "}");
  assert.throws(() => objectRequest("/api/v1/runs/sample/resume", {}, "form", '{"items":[{"x":1,"x":2}]}'));
  for (const invalid of [
    '{"x":0,"x":1}',
    "[]",
    '{"x":1e999}',
    '{"x":"\\uD800"}',
  ]) {
    assert.throws(() =>
      inputRequest("/api/v1/draft-input-preflights", {}, invalid),
    );
  }
});
test("compile failures display a source-free diagnostic and line only", async (t) => {
  t.mock.method(globalThis, "fetch", async () =>
    Response.json(
      {
        error: "private-input-canary",
        diagnostic: {
          schema_version: "skill2workflow-skill-compile-diagnostic-0.6.0",
          code: "frontmatter_duplicate_key",
          line: 4,
        },
      },
      { status: 400 },
    ),
  );
  await assert.rejects(request("/api/v1/skill-compiles", {}), {
    message: "frontmatter duplicate key on line 4.",
  });
});

test("a polled job must belong to the submitted operation, job and approval run", async t => {
  const job = {job_id: "job_a", run_id: "run_b", operation: "resume", status: "succeeded"};
  t.mock.method(globalThis, "fetch", async () => Response.json(job));
  const signal = new AbortController().signal;
  assert.deepEqual(await reviewedJob("job_a", "resume", signal, "run_b"), job);
  await assert.rejects(reviewedJob("job_a", "resume", signal, "run_c"), /Unexpected job receipt/);
  await assert.rejects(reviewedJob("job_c", "resume", signal, "run_b"), /Unexpected job receipt/);
  await assert.rejects(reviewedJob("job_a", "trigger", signal), /Unexpected trigger job/);
  job.operation = "trigger";
  assert.deepEqual(await reviewedJob("job_a", "trigger", signal), job);
});
