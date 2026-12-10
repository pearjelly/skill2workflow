# Executable HTTP JSON Assertions

## Declare A Check In SKILL.md

The request URL must start with lowercase `http://` or `https://`, matching
the existing HTTP runtime. Uppercase or mixed-case schemes are refused during
Skill parsing; earlier versions could compile them but the runtime rejected
them. Existing Workflow DSL validation and runtime behavior are unchanged.

Percent-encode spaces, controls and non-ASCII characters in the request path
and in a query without query mappings. Explicit declarations with an unescaped
target are refused during Skill compilation. Query mappings encode the final
query at execution. Existing Workflow DSL validation is unchanged; execution
rejects an unescaped final target before resolving credentials.
Raw tabs before a URL fragment are rejected even with query mappings; use
`%09` when a tab is intentional.

Append a single-line JSON declaration to the selected step. The compiler builds
the connector and transitions for you:

```markdown
## Workflow
1. 整理结果
2. 负责人审批 <!-- skill2workflow: human_gate -->
3. 校验接口结果 <!-- skill2workflow: http_assert {"request":{"url":"https://example.invalid/result"},"assertions":[{"path":"/ready","equals":true}]} -->
4. 交付结果
```

Replace the example endpoint with your reviewed result endpoint. `request`
and `assertions` are required; optional `credentials` contain header handle
descriptors, never resolved values. The step may declare a
[retry policy](skill-http-actions.md#declare-a-retry) beside `request` to
repeat a failed GET and its assertions. Request options include GET, headers,
timeout, allowed origins, query input mapping, and full response mode. The
declaration rejects unknown configuration/request fields, malformed or
duplicate-key JSON, invalid scalar checks, and literal comment delimiters
inside the JSON. Use JSON Unicode escapes for delimiter characters when they
are part of an expected string. Credential descriptors are limited to 32
header handles of at most 1,024 UTF-8 bytes each.

Use a lowercase HTTP scheme and percent-encode the literal request target.
The compiler reports the declaration line for mixed-case schemes and target
encoding errors. [HTTP declaration URL rules](skill-http-actions.md#declaration-contract).

When compiling an `equals` value, the compiler keeps decimal values that
round-trip through the DSL, such as `0.1`. It writes `9007199254740993.0`
as the exact integer `9007199254740993`. If a fraction would change value,
such as `0.10000000000000001` or `1e-9999`, compilation stops and the CLI
reports the declaration line.

The declaration must be on one nonempty selected Checklist/Workflow/Steps
item and takes precedence over keyword inference. Use separate steps for
approval and checking. It is removed from the displayed title, description,
and node ID; source lines remain available. Invalid declarations use the fixed
`Invalid Skill step annotation` error. Compilation reads no credentials and
makes no HTTP request. Normal compile review includes this connector in its
verification count, which does not prove execution.
Parsed configuration values are excluded from legacy rule/hint scanning, so
an expected string containing rule-like words or tags remains comparison data.

```bash
skill2workflow compile ./SKILL.md --review -o ./workflow.json
skill2workflow validate ./workflow.json --format json
```

Review and publish the resulting workflow through the existing handoff. During
execution, the approval waits before the endpoint is called; rejection stops
the run. The delivery step is reached only if all response assertions match.
To see an HTTP 200 response fail a business check without contacting a real
API, [rehearse the result check locally](examples.md#rehearse-an-http-result-check).

## Review In The Editor

In **Topology**, select the assertion and expand **Node configuration**.
Review the HTTP request and the JSON values under `connector.assertions`.
JSON booleans and strings remain distinct. The node’s `on_success` and
`on_failure` fields identify its destinations. Edit the configuration and
choose **Apply**, or change the whole workflow in **Source**.

Choose **HTTP requests** and **Check input** to run a local preflight.
A run executes the assertion against the response. For portable review,
save the DSL and graph together and run the
[export-pair check](authoring.md#browser-graph-export).

## Bind Directly In Workflow DSL

Use the explicit `http_assert` connector on a `tool_call` node to fetch a
result endpoint and require JSON fields to match expected values. A matching
HTTP status alone is insufficient: all assertions must pass before the node
follows `on_success`; a mismatch follows its normal `on_failure` path.

```json
{
  "id": "verify_result",
  "type": "tool_call",
  "title": "Verify result readiness",
  "on_success": "deliver",
  "on_failure": "failure",
  "connector": {
    "id": "http_assert",
    "kind": "http_assert",
    "request": {
      "method": "GET",
      "url": "https://example.invalid/results/123",
      "allowed_origins": ["https://example.invalid"],
      "timeout_ms": 5000
    },
    "assertions": [
      {"path": "/ready", "equals": true},
      {"path": "/result/status", "equals": "complete"}
    ]
  }
}
```

Supply a real reviewed endpoint and matching transition edges in your DSL,
then validate it before publication. This connector is not inferred from free
prose; the explicit Skill declaration above is also supported. Existing inferred `verification` nodes remain descriptive completion
markers; their presence does not prove that a result was checked. This
explicit connector performs the network request and comparisons.

## Request And Assertions

Only exact uppercase `GET` (or the omitted default) is supported. A `body`
property is rejected even when null. Existing credential handles, timeout,
allowed origins, service-wide origin policy, direct transport, redirect
rejection, and strict UTF-8/1 MiB response bounds apply. Input mapping may
target query parameters only. Response mode is `full` internally for checking;
`metadata` is rejected because it discards the content needed by assertions.
The response is discarded after comparison in either outcome.

Provide 1–16 checks. Each object has exactly `path` and `equals`:

- `path` is a JSON pointer, at most 1,024 UTF-8 bytes and 32 tokens. Empty
  pointer selects the root. `~1` means `/`; `~0` means `~`. Array indexes use
  canonical decimal notation (`0`, `1`, …), with at most nine digits.
- `equals` is a JSON scalar: string, finite number, boolean, or null. Its
  UTF-8 JSON encoding is at most 4,096 bytes. Objects and arrays are excluded.
- All checks must match. Missing values fail, including missing versus null.
  JSON numbers compare numerically; booleans never match numeric zero or one.
- Response numbers are compared as exact decimal values, without binary
  floating-point rounding or underflow. `1`, `1.0` and `1e0` compare equally;
  `9007199254740993.0` does not match `9007199254740992`, and nonzero `1e-9999`
  does not match zero. A finite float expectation uses the decimal in its
  canonical JSON representation (for example `0.1`), not its hidden binary
  fraction. Skill declarations preserve an integer-valued decimal exactly as
  an integer when ordinary float parsing would change it, and refuse other
  non-round-trippable decimals instead of silently changing the expectation.
  Existing loaded DSL cannot recover precision already lost upstream.
- Invalid JSON, duplicate object keys, nonfinite numbers, and numeric literals
  longer than 128 characters fail. No code or expressions are evaluated.

Invalid configuration fails before credentials or network access. Connector
results retain only HTTP status, assertion count, a match boolean, and a fixed
error. They exclude response bodies, headers, compared values, and paths.
Expected values remain part of the workflow artifact; use non-secret business
expectations, not secrets. Network failures retain the existing fixed HTTP
failure boundary.

## Runtime And Compatibility

The connector uses ordinary tool-call retries, failure transitions, cancellation,
and deadlines. It performs one GET per attempt and does not poll. GET endpoints
can still have provider effects; use a reviewed read endpoint and retry policy.
An older runtime rejects the unknown connector ID instead of silently treating
the request as successful HTTP. The DSL remains `0.1.0`; deploy a runtime that
lists `http_assert` before publishing this binding. Existing HTTP and inferred
verification nodes keep their behavior.

For a saved run, use [`show --http-results`](run-detail.md#diagnose-saved-http-results-locally)
to distinguish an HTTP error, a JSON mismatch, and an unreadable assertion
response without opening the payload or issuing another request.

Run the real loopback CLI qualification:

```bash
python3 scripts/http_assertion_smoke.py
python3 scripts/http_assertion_smoke.py --executable /path/to/installed/skill2workflow
```

The installed mode clears source-import assistance and verifies matching and
failing responses across ten cases, including decimal equality, precision
loss, underflow and exact source-integer preservation, plus three compile-time
precision refusals for assertion, HTTP body and input-schema declarations.
It verifies identical persisted SQLite results, successor
suppression, one GET per attempt, no compile/validate request, and response-value
discarding. CI runs it against the qualified wheel on Python 3.9 and 3.14.
