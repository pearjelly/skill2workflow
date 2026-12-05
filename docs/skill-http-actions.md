# Declare HTTP Actions In A Skill

An explicit `http` step compiles directly into the existing HTTP tool-call
binding. You do not need to edit the generated DSL to attach the request.

Use a standalone [typed trigger input declaration](skill-input-contracts.md)
to require and constrain mapped business fields before trigger admission. The
complete example Skill includes that source-level contract.

```markdown
## Steps
1. 负责人审批 <!-- skill2workflow: human_gate -->
2. 提交请求 <!-- skill2workflow: http {"request":{"method":"POST","url":"https://example.invalid/tasks","body":{"source":"workflow"}}} -->
3. 校验结果 <!-- skill2workflow: http_assert {"request":{"url":"https://example.invalid/tasks/status"},"assertions":[{"path":"/ready","equals":true}]} -->
4. Deliver result
```

The endpoints above are reserved placeholders, not a live integration. Replace
them with a reviewed API and matching result contract. For ID-based input
mapping and credential handles, start from the complete
[example Skill](../examples/skills/http-action-flow/SKILL.md) and inspect its
[compiled DSL](../examples/workflows/http-action-flow.workflow.json).

## Declaration Contract

Append one single-line declaration to a nonempty selected Checklist, Workflow,
or Steps item. The existing section precedence, fence rules, and one-marker
limit apply. Configuration has `request` plus optional `credentials` and `retry`;
unknown fields and malformed, duplicate-key, or nonfinite JSON are rejected
with `Invalid Skill step annotation`. Literal nested HTML comment delimiters
are rejected; use JSON Unicode escapes when those characters are data.

Start the URL with lowercase `http://` or `https://`. Percent-encode spaces,
control characters and non-ASCII characters in the path and in any query
sent verbatim. A query input mapping rebuilds and encodes the query at
runtime. Remove literal tabs before the fragment even with a query mapping.
For example, write `https://example.invalid/monthly%20review` for a path
containing a space. These rules also apply to explicit `http_assert` steps.

Numeric literals must retain their decimal value in the compiled JSON. Ordinary
round-trippable decimals such as `0.1` are unchanged. An integer-valued decimal
such as `9007199254740993.0` becomes the exact integer `9007199254740993` rather
than a rounded float. Other decimals that would round or underflow, such as
`0.10000000000000001` or `1e-9999`, are refused with the same fixed declaration
error before output or workspace creation. The CLI adds a source-free line and
correction; do not reduce a business value's precision unless intended. The
existing 128-character number-token and nonfinite/overflow boundaries remain.
This applies to HTTP bodies, assertion expectations and input-schema numbers;
it does not modify existing Workflow DSL or expand browser numeric support.

The request supports existing HTTP fields:

- `url`: required reviewed endpoint beginning with lowercase `http://` or
  `https://`, without embedded credentials, matching the runtime contract;
- `method`: optional ASCII HTTP token, at most 32 bytes; runtime defaults to
  GET and uppercases the method;
- `headers`: string names and values, at most 64 entries / 65,536 UTF-8 bytes;
- `body`: optional JSON value, at most 1 MiB encoded as UTF-8 JSON;
- `input_mapping`: existing `/input/...` sources to `/body/...` or
  `/query/<name>`, with optional boolean `required` (default true);
- `allowed_origins`: optional exact-origin allowlist, subject to service-wide
  origin policy as well;
- `timeout_ms`: integer 0–86,400,000; zero retains the HTTP runtime's default
  timeout rather than disabling it;
- `response_mode`: `metadata` by default for these new declarations, or
  explicit `full` when retaining provider response values is necessary.

The 16,384-byte URL bound, metadata character checks, redirect rejection,
direct transport, and response-size/UTF-8 boundaries remain the existing
[HTTP connector contract](connectors.md). Header credential descriptors use
exactly `target`, `name`, and `handle`: target is `header`, with at most 32
descriptors and 1,024 UTF-8 bytes per handle. Credential header names count
toward the request metadata bounds. Body mappings require an object body or
the omitted/null body that runtime initializes as an object.

Uppercase or mixed-case URL schemes are now refused in Skill declarations:
earlier versions could compile them, but the existing runtime rejected them.
This does not change Workflow DSL validation or runtime behavior.

Path text must be percent-encoded when it contains spaces, controls or
non-ASCII characters. A query without query mappings has the same requirement;
query mappings normalize and encode the existing query at execution. Explicit
declarations with an unescaped request target are refused during Skill
compilation. Existing Workflow DSL validation remains unchanged; execution
rejects an unescaped final target before resolving credentials.
Raw tabs in the URL before its fragment are rejected even when query mappings
are present, because URL parsing would silently remove them; use `%09` for
an intentional tab in a path or query.

Compilation copies bindings, preserves original source lines, and removes
the marker from node title/description/ID. Parsed configuration values do not
become inferred rules or tool/approval/verification hints. Ordinary HTTP actions
do not count as verification nodes merely because a request completed.

## Declare a retry

Place `"retry":{"max_attempts":1,"backoff_ms":25}` **beside** `request` in
an explicit `http` or `http_assert` step. It compiles to the existing
`node.retry` policy, not a request field. The required `max_attempts` is
an integer from 0 to 3 and counts **retries after the first attempt**.
Optional `backoff_ms` is a fixed integer delay from 0 to 60,000 ms. Booleans,
nulls, unknown keys, and out-of-range values are rejected, not clamped.
Omitting `retry` keeps the compiled default of zero retries. This authoring
limit does not change the range of hand-authored Workflow DSL.

One approval covers the whole node visit. The executor can retry any failed
connector result, including a 4xx or mismatching JSON assertion: there is no
new status filter, second approval, or promise of exactly-once writes. Before
enabling retries on writes, verify how the provider handles duplicate requests.
The [bundled example](../examples/skills/http-operation-retry/SKILL.md) uses
a caller-issued `operation_id` mapped to the body. The provider must record
the key and effect atomically, recognize the same payload on retry, reject
changed payloads for an existing key, and retain keys for the replay window.
A trigger idempotency key deduplicates run admission, not provider effects.
If your API requires a per-operation **header** instead, this body mapping
does not implement its contract; do not enable retries on that basis.

Run [the local rehearsal](examples.md#rehearse-a-post-after-an-ambiguous-response)
to observe the receiver's effect count. Inspect the compiled policy before
publishing with `skill2workflow explain workflow.json --format text --execution-notes`.

## Review, Publish, And Run

Compile and validate the example, review its request and transitions, then
publish only after replacing the placeholder endpoints. Supply this non-secret
input through a local JSON file:

```json
{"record_id":"reviewed-record-001","title":"Example task"}
```

```bash
skill2workflow compile ./SKILL.md --review -o ./workflow.json
skill2workflow validate ./workflow.json --format json
skill2workflow publish ./workflow.json --state-dir ./state --storage sqlite
skill2workflow trigger workflow_http_action_flow --version 0.1.0 \
  --state-dir ./state --storage sqlite --source local-cli \
  --idempotency-key reviewed-request-001 --input ./input.json
skill2workflow resume-published <run_id> --state-dir ./state --storage sqlite \
  --credential-file /absolute/private/credentials.json
```

Use the actual workflow ID shown by compilation when editing the Skill name.
The example pauses before POST; `--reject` stops it without calling the API.
Approving sends mapped input, then checks the result endpoint. HTTP failure or
a mismatching assertion stops delivery. Missing required input and disallowed
origins fail before the outbound call and credential resolution.

The declaration itself does not add approval. A workflow without a preceding
human gate may call the endpoint as soon as it is run. Compilation, validation,
and publication make no HTTP request and resolve no credentials. Review and
publish/run are separate actions.

Use handles rather than literal secrets. Trigger input is durable business
data; it is not a secret store. New-declaration metadata mode discards response
body/headers, including error responses. Explicit full mode retains them under
the legacy HTTP contract. Neither mode changes provider effects, retry behavior,
or exactly-once guarantees. Existing DSL and unmarked Skill inference keep their
previous behavior and retention defaults. Credential-file format is defined in
the [credential boundary guide](credential-boundary.md).

## Local Qualification

Run the isolated loopback journey without a live provider:

```bash
python3 scripts/skill_http_action_smoke.py
```

It compiles and publishes the Skill, triggers input, resumes the human gate,
performs real POST/GET requests, and verifies match, mismatch, HTTP failure,
rejection, successor suppression, and response/credential exclusion. Package CI
runs the same journey against the installed wheel with source imports disabled.
