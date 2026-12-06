# Local Trigger API

This document describes the current local trigger boundary for published workflow runs.

Workflow DSL remains the execution truth source. The trigger API does not execute draft workflows and does not mutate published workflow artifacts. It accepts a small request envelope, delegates to the existing published-run control-plane path, and returns compact trigger/run identity. The `version` may be an exact immutable version or a control-plane alias such as `production`; the response always reports the resolved immutable version.

When the control plane uses SQLite (the self-hosted service production path), a
non-empty `idempotency_key` is durable and enforced before execution. JSON/local
evaluation remains metadata-only so the dependency-light behavior stays
backward-compatible.

## Trigger Request Envelope

A trigger request targets one immutable published workflow version or a stable alias:

```json
{
  "workflow_id": "workflow_approval_flow",
  "version": "0.1.0",
  "source": "local-cli",
  "idempotency_key": "example-001",
  "input": {
    "customer_id": "customer_123"
  }
}
```

Supported fields:

| Field | Required | Behavior |
| --- | --- | --- |
| `workflow_id` | Yes | Published workflow id to run. |
| `version` | Yes | Exact published workflow version or a published control-plane alias to resolve. |
| `source` | No | Local trigger source label. Defaults to `local`; the CLI uses `local-cli`. |
| `idempotency_key` | No | In SQLite, a safe non-empty key is durably enforced per workflow version; JSON/local evaluation records it as metadata only. |
| `input` | No | JSON object accepted as trigger input. Values are persisted in run context; audit and trigger responses expose only keys. |

`input` must be a JSON object when supplied. Trigger input keys are normalized as strings. The canonical UTF-8 JSON representation of the object is capped at **1 MiB (1,048,576 bytes)** before it is copied into durable run state or used to compute a SQLite idempotency fingerprint. CLI, one-shot schedule, and recurring schedule paths share this limit and reject oversized input with a fixed `ValueError`. The webhook parser maps that validation failure to HTTP 400; its earlier transport body bound may reject the larger wire request with HTTP 413. The limit bounds durable context and fingerprint work; it is not a confidentiality or redaction feature.

Input strings and trigger metadata must be encodable as UTF-8. Unpaired
surrogates are rejected with a fixed field-level error before trigger execution
or idempotency admission; the error does not include the submitted value. Valid
international text, including non-ASCII characters and emoji, is preserved.

Fresh HTTP JSON requests must also have unique field names in each object.
The service, local Webhook and UI helper/proxy reject repeated fields before
trigger or operation admission, even when values agree or a name uses an
equivalent JSON escape. A Webhook returns its existing fixed HTTP 400
`webhook body must be valid JSON` response; no submitted key/value is echoed.
Separate objects may reuse the same name, and valid numeric types and Unicode
remain unchanged. Authentication audit may still record an authenticated
attempt, but a duplicate-body refusal does not claim an idempotency key, create
a run, publish a version or execute a connector. This does not rewrite history
or recover fields already discarded by an external decoder.

Input numbers must also be finite, even when the workflow has no input schema.
`NaN` and positive/negative infinity receive the fixed
`trigger input must be JSON serializable` refusal before idempotency claims,
run creation, audit emission or connector execution; values are not echoed.
Valid input keeps its prior canonical bytes and key-normalization behavior.
A request rejected at this admission boundary can be corrected and retried with
the same key. This does not repair historical input or prove the outcome of an
older request: investigate any existing run or unresolved side effects before
changing keys or replaying it.

If the published workflow declares `input_schema`, the same trigger boundary
also validates the normalized object against that optional, bounded contract.
The root is an object and the supported subset is documented in
[`docs/workflow-dsl-contract.md`](workflow-dsl-contract.md). Validation runs
before SQLite idempotency claims, run-state creation, audit emission, and
connector execution. Invalid values receive a fixed error with a JSON path;
the rejected value is not included in the error. Workflows without
`input_schema` keep the historical open-object behavior.
For both `integer` and `number` fields, integer literals within the existing
JSON limits are compared with bounds without rounding. A one-unit difference
still matters for admission and idempotency. Nonfinite floating-point input
remains invalid.

Do not put secrets, credentials, access tokens, private keys, or long confidential documents in trigger input. Connector credentials should use the separate local credential-provider boundary documented in `docs/credential-boundary.md`. The current runtime does not provide secret redaction, encryption, or IAM.

## CLI Usage

Publish a workflow first:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli publish /tmp/skill2workflow-workflow.json --state-dir /tmp/skill2workflow-control
```

Write local trigger input metadata:

```bash
printf '{"customer_id":"customer_123"}' >/tmp/skill2workflow-trigger-input.json
```

Trigger the published workflow:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli trigger workflow_approval_flow \
  --version 0.1.0 \
  --state-dir /tmp/skill2workflow-control \
  --source local-cli \
  --idempotency-key example-001 \
  --input /tmp/skill2workflow-trigger-input.json
```

The command prints a compact response:

```json
{
  "trigger_id": "trigger_abc123def456",
  "workflow_id": "workflow_approval_flow",
  "workflow_version": "0.1.0",
  "run_id": "run_abc123def456",
  "run_status": "waiting",
  "source": "local-cli",
  "idempotency_key": "example-001",
  "input_keys": ["customer_id"]
}
```

Use `--storage sqlite` when the control plane is using SQLite-backed metadata and run storage.

For SQLite, a completed claim can replay the original compact response with
the same request and key without starting another run. If the request never
reached admission, resubmission can start a run. Reusing a key with a different
source or input is rejected with a fixed conflict. An unresolved claim stays
blocked. Inspect the original run and audit evidence; a new key is a new
request and may repeat the original effect.

## Stable Workflow Version Aliases

The control plane can assign a bounded, human-readable alias to one published
version without changing that version's immutable artifact. Aliases are scoped
to one `workflow_id`; the default CLI alias is `production`, and safe names
start with a lowercase letter and contain only lowercase letters, numbers,
`.`, `_`, or `-` (at most 64 UTF-8 bytes).

Promote a version and then trigger through the alias:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli promote workflow_approval_flow \
  --version 0.2.0 \
  --alias production \
  --state-dir /tmp/skill2workflow-control \
  --storage sqlite

PYTHONPATH=src python3 -m skill2workflow.cli trigger workflow_approval_flow \
  --version production \
  --state-dir /tmp/skill2workflow-control \
  --storage sqlite \
  --idempotency-key production-example-001
```

Promotion moves an alias to the selected published version and records a
`workflow_promoted` audit event. An exact version always wins if its text also
matches an alias. Deprecating a version clears its aliases; an alias never
silently falls back to another version. JSON and SQLite registry metadata both
retain aliases, while the published Workflow DSL artifact remains untouched.

For a reviewed multi-operator release, pass
`--expected-current-version <version>` to `promote`. The alias is moved only if
it still points to that exact published version; otherwise the command returns
`workflow alias precondition failed: <workflow_id>@<alias>` without changing
registry or audit state. See [`workflow-releases.md`](workflow-releases.md) for
the structural diff command and bounded output contract. In SQLite, the
precondition check, alias mutation, and `workflow_promoted` audit append share
one `BEGIN IMMEDIATE` transaction, so concurrent stale promotions cannot
overwrite a newer target. JSON remains the local-evaluation mode without
cross-process transaction coordination.

Alias resolution and published-version eligibility precede execution. In
SQLite, exact-version precedence and the indexed alias lookup use one read
snapshot; a selected alias holder must still match its registry record.
Legacy ambiguous aliases are refused rather than choosing a version.
For SQLite idempotency, the requested alias is the durable scope: a completed
identical retry replays its original compact response even if a later promotion
changed the input contract. A new key must pass the currently resolved
version's input validation before it is claimed or run. JSON storage and
requests without an idempotency key always validate the current version.
Webhooks and both schedule formats use the same trigger boundary, so their
version field can use an alias as well. An unavailable alias is still rejected.
For the self-hosted service, [receipt-only lookup](api-reference.md#remote-trigger--recover-a-receipt-without-starting-a-run)
can recover a matching original receipt after the alias is removed or its
version is deprecated, without resubmitting the trigger.

Inspect the run context:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli control-run <run_id> --state-dir /tmp/skill2workflow-control
```

Triggered run details include:

```json
{
  "context": {
    "trigger": {
      "trigger_id": "trigger_abc123def456",
      "source": "local-cli",
      "idempotency_key": "example-001",
      "input_keys": ["customer_id"]
    },
    "input": {
      "customer_id": "customer_123"
    }
  }
}
```

## Local Webhook Adapter

The local webhook adapter exposes the same trigger boundary over a dependency-free local HTTP server. It is intended for local pilot integration testing, not hosted ingress.
It accepts only loopback bind hosts (`127.0.0.1`, `::1`, or `localhost`) and
rejects public-interface bindings. `localhost` binds to IPv4 `127.0.0.1`;
use `::1` for IPv6 loopback and connect to the matching address.

Start the local server:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli webhook-server \
  --state-dir /tmp/skill2workflow-control \
  --host 127.0.0.1 \
  --port 8080
```

Send a local webhook request:

```bash
curl -sS -X POST http://127.0.0.1:8080/webhooks/workflow_approval_flow/0.1.0 \
  -H 'Content-Type: application/json' \
  -d '{"source":"local-webhook","idempotency_key":"example-001","input":{"customer_id":"customer_123"}}'
```

For deterministic local smoke tests, add `--once` so the server handles one request and exits:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli webhook-server \
  --state-dir /tmp/skill2workflow-control \
  --host 127.0.0.1 \
  --port 8080 \
  --once
```

Webhook route:

| Method | Path | Behavior |
| --- | --- | --- |
| `POST` | `/webhooks/<workflow_id>/<version-or-alias>` | Triggers the exact published workflow version or control-plane alias through `LocalControlPlane.trigger_workflow`. |

For an installed self-hosted operator, use the protected `service-trigger`
client documented in [`remote-trigger.md`](api-reference.md#remote-trigger). It requires a
stable idempotency key, reads the Bearer token from an owner-only file, and
validates the compact response before output; the underlying route and
execution authority remain unchanged.

Request body:

```json
{
  "source": "local-webhook",
  "idempotency_key": "example-001",
  "input": {
    "customer_id": "customer_123"
  }
}
```

Supported fields:

| Field | Required | Behavior |
| --- | --- | --- |
| `source` | No | Local webhook source label. Defaults to `local-webhook`. |
| `idempotency_key` | No | SQLite service requests enforce the durable replay contract below; local JSON webhook runs record it only. |
| `input` | No | JSON object copied into durable run context. Responses and audit events expose only keys. |
| `trigger_id` | No | Legacy clients may include a string hint. The service assigns the trigger ID and ignores this field when matching retries. |

The local adapter accepts at most 1 MiB of request body. It rejects transfer
encoding, duplicate/invalid/negative `Content-Length` values, and oversized
bodies before reading or triggering a workflow. An oversized request receives
HTTP `413`; malformed length metadata receives HTTP `400`.
After valid length parsing, body reads use a fixed five-second socket deadline.
A client that stalls before sending the advertised bytes receives HTTP `408`
with the fixed error `request timed out`; the adapter does not trigger a
workflow from a partial body. An early EOF before the advertised length
receives HTTP `400` with the fixed error `request body incomplete`; short reads
are never parsed as a complete request. The authenticated service uses the
same exact-length and error contract.

The response shape matches the CLI trigger response:

```json
{
  "trigger_id": "trigger_abc123def456",
  "workflow_id": "workflow_approval_flow",
  "workflow_version": "0.1.0",
  "run_id": "run_abc123def456",
  "run_status": "waiting",
  "source": "local-webhook",
  "idempotency_key": "example-001",
  "input_keys": ["customer_id"]
}
```

The adapter rejects unsupported methods, malformed webhook paths, invalid JSON bodies, extra top-level fields, and non-object bodies or `input` values with JSON error responses. It does not persist raw HTTP headers or raw request bodies by default.

## Local Scheduled Triggers

Local schedules are deterministic one-shot trigger definitions stored under the control-plane state directory. They are intended for local evaluation of recurring workflow shapes, not for production scheduling.

A schedule document targets one immutable published workflow version and stores a compact trigger template:

```json
{
  "schema_version": "skill2workflow-schedule-0.1.0",
  "schedule": {
    "id": "schedule_approval_flow_daily",
    "workflow_id": "workflow_approval_flow",
    "version": "0.1.0",
    "run_at": "2026-07-06T00:00:00Z"
  },
  "trigger": {
    "input": {
      "customer_id": "customer_123",
      "report_date": "2026-07-06"
    }
  }
}
```

Supported schedule fields:

| Field | Required | Behavior |
| --- | --- | --- |
| `schema_version` | No | Defaults to `skill2workflow-schedule-0.1.0` when omitted. |
| `schedule.id` | Yes | Local schedule id. It is used in the schedule file name and trigger source. |
| `schedule.workflow_id` | Yes | Published workflow id to trigger. |
| `schedule.version` | Yes | Exact published workflow version or a published control-plane alias to trigger. |
| `schedule.run_at` | Yes | ISO-8601 timestamp used by deterministic due checks. |
| `schedule.enabled` | No | Boolean flag. Defaults to `true`. |
| `trigger.source` | No | Optional source suffix. The runtime prefixes it with `local-schedule:<schedule.id>`. |
| `trigger.idempotency_key` | No | Defaults to `<schedule.id>:<normalized run_at>`. JSON storage records the key; SQLite enforces it as described below. |
| `trigger.input` | No | JSON object copied into durable run context. Responses and audit events expose only keys. |

One-shot configuration validates the effective trigger key before saving.
If the key is omitted, use a schedule ID of at
most **102 ASCII bytes**: the default key appends `:` and the 25-byte normalized
UTC timestamp, reaching the trigger API's 128-byte maximum. A longer or
non-ASCII ID can instead use an explicit valid ASCII `trigger.idempotency_key`
of at most 128 bytes. The trigger API accepts letters, digits, `_`, `.`, `:`,
`+`, and `-`. Existing invalid definitions remain readable but still fail when
due execution is attempted, without starting a run. Correct the definition
and use `schedule-add` with the same schedule ID; there is no automatic
replacement key. JSON storage records the key without deduplication; SQLite
enforces it. Review prior run evidence before choosing a replacement key.

Add a schedule:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli schedule-add /tmp/skill2workflow-schedule.json \
  --state-dir /tmp/skill2workflow-control
```

The local one-shot JSON document is capped at a fixed 2 MiB UTF-8 envelope on
save and every read path. Oversized or growth-raced files fail closed before
normalization; this envelope is separate from the shared 1 MiB canonical
`trigger.input` limit.

List schedules:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli schedules --state-dir /tmp/skill2workflow-control
```

For a bounded operator view, add `--limit 1` through `--limit 1000`:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli schedules \
  --state-dir /tmp/skill2workflow-control --limit 100
```

The bounded form returns `skill2workflow-local-schedule-list-0.1.0`, keeps only
the newest compact schedule summaries, and omits `trigger.input`. The complete
array form remains unchanged when `--limit` is omitted. The fixed contract is
[`schemas/local-schedule-list-0.1.0.schema.json`](../schemas/local-schedule-list-0.1.0.schema.json).

Run due schedules with an explicit timestamp:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli schedule-run-due \
  --state-dir /tmp/skill2workflow-control \
  --now 2026-07-06T00:00:00Z
```

`schedule-run-due` does not sleep, poll, or manage cron. It selects enabled schedules whose `run_at` is less than or equal to `--now`, triggers each due workflow through `LocalControlPlane.trigger_workflow`, and marks each successful one-shot schedule as `completed`.

If a trigger completes but saving the one-shot schedule status fails, the
schedule can remain `pending`. If that schedule file remains intact, retrying
the same unchanged schedule with SQLite reuses a completed idempotency receipt
and finishes the schedule update without running the workflow again. An unresolved or conflicting claim
still fails closed, and this does not establish exactly-once provider effects.
With JSON storage, the key is not enforced: retrying can execute the workflow
and its external actions again. Inspect the existing run and provider evidence
before retrying; do not assume a failed schedule update means no effect occurred.
The one-shot file write is not atomic; failure after writing begins can leave
the file incomplete. Protect and inspect the file and state before repair.
Unreadable JSON, invalid UTF-8, or JSON exceeding the decoder's limits stops
one-shot schedule inspection and due processing with a fixed error. The file
is not repaired or removed automatically. Examine the state and provider
evidence before repairing it or retrying, because an earlier trigger may have
already caused an external effect.
One-shot schedule reads and writes require a regular file; symbolic links to
regular files remain supported. Writes update the existing file rather than
replacing its inode, preserving normal link, ownership, and permission
semantics. On platforms with nonblocking file open, a FIFO substituted between
the path check and open is rejected instead of waiting for another process.
These checks are not a defense against all path replacement races or unsafe
devices: keep the schedule directory trusted and protected from other writers.
They do not make writes atomic or undo effects from an already triggered run.

For a controlled operator batch, add `--max-items 1` through `--max-items 100`:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli schedule-run-due \
  --state-dir /tmp/skill2workflow-control \
  --now 2026-07-06T00:00:00Z \
  --max-items 25
```

The bounded form processes at most that many one-shot or recurring schedule
records in one invocation and returns a `window` with `max_items`,
`processed`, and `budget_exhausted`. Unclaimed due schedules remain eligible
for the next invocation. For one-shot schedules, the bounded selector reads
schedule files lazily, retains at most the requested number of full
definitions, and chooses the earliest normalized `(run_at, schedule.id)`
records. The compact `schedules --limit` projection likewise does not
materialize the whole schedule-directory path list. Omitting `--max-items`
preserves the historical complete due-run behavior and filename ordering.

The scheduled trigger response uses the same compact trigger response shape plus `schedule_id`. The `run_started` audit event records the schedule identity through `trigger_source`, for example `local-schedule:schedule_approval_flow_daily`.

Run the deterministic smoke:

```bash
python3 scripts/schedule_smoke.py --work-dir /tmp/skill2workflow-schedule-loop29
```

The smoke publishes the approval example, writes a local schedule, runs due schedules with a fixed timestamp, resumes the manual gate, and exports a control-plane snapshot under `/tmp/skill2workflow-schedule-loop29/artifacts/`.

## Durable Recurring Scheduled Triggers

The self-hosted SQLite service also supports persistent interval schedules using `schema_version: "skill2workflow-schedule-0.2.0"`. Unlike the legacy one-shot format above, recurring definitions survive service restarts, retain a durable dispatch ledger, require an explicit `latest` or `skip` missed-run policy, and share a global SQLite dispatcher lease.

The service performs claim-before-execute and marks an expired in-flight claim `uncertain` instead of retrying an effect whose outcome is unknown. This is duplicate suppression, not exactly-once execution. Full contract, CLI examples, recovery guidance, and real-process evidence are in [`docs/recurring-scheduling.md`](recurring-scheduling.md).

## Durable Trigger Idempotency

The authenticated SQLite service and any `LocalControlPlane(storage="sqlite")`
trigger share one durable ledger in `control.sqlite3`. The ledger stores only
the workflow/requested-version scope, the safe key, a SHA-256 request fingerprint, a
small lifecycle status, timestamps, and the compact trigger response. It never
stores trigger input values, credentials, headers, or provider payloads.

Keys are at most 128 UTF-8 bytes and use only letters, numbers, `_`, `.`, `:`,
`+`, or `-`. The fingerprint covers workflow id, requested version (exact
version or alias), source, key, and the canonical JSON input; the generated `trigger_id` is intentionally excluded so
a client can retry after rebuilding its request envelope.

The fixed behavior is:

- The first request atomically claims the key before workflow execution.
- A completed identical request returns the stored response and creates no
  second run or duplicate run-lifecycle audit event. The authenticated
  service still records its normal ingress-authentication event for each
  accepted HTTP request.
- A different request using the same key returns HTTP/CLI conflict and does
  not execute.
- A concurrent, interrupted, or otherwise unresolved claim returns a fixed
  conflict. The runtime never guesses whether an external effect occurred and
  never automatically replays that key.

Before replaying a completed receipt, the control plane checks the existing
compact response shape and its stable request fields. Missing, extra,
unencodable, or mismatched fields produce the same unresolved conflict; the
stored record is not rewritten and the workflow is not rerun. This check does
not prove a receipt is authentic or verify that its run still exists. Inspect
run, audit and provider evidence before deciding how to recover. Do not use a
new key to retry an unresolved request.
Receipts exceeding 64 KiB are rejected in the SQLite query before their contents
are transferred to Python. This bounds application-side receipt transfer, not
SQLite's internal memory use when inspecting an already-corrupt database.
Alias replay returns the original resolved workflow version after a promotion;
the fingerprint still rejects changed input, source, or key scope.

The service maps idempotency conflicts to HTTP `409` with one of the fixed
messages `idempotency key conflicts with an existing request` or `idempotency
key has an unresolved outcome; inspect existing run and audit evidence before
retrying`. The ledger is inside the
verified SQLite backup boundary, so replay safety survives a stopped-service
backup and restore.

## Run Context Semantics

Triggered runs use the same published-run execution path as `run-published`, plus an initial run context.

The durable run context has two top-level fields:

| Field | Behavior |
| --- | --- |
| `context.trigger` | Compact trigger metadata: trigger id, source, idempotency key, and input keys. |
| `context.input` | A copied JSON object containing trigger input values. |

The context is stored with the run state in both JSON and SQLite storage modes. It does not mutate the published workflow artifact and does not change Workflow DSL `0.1.0`.

Node execution code can inspect `state["context"]` while running. Trigger input is not used for connector credential resolution. The current runtime supports constrained HTTP connector mapping from `/input/...` to `/body/...` fields or scalar `/query/<name>` parameters through `connector.request.input_mapping`; see `docs/connectors.md`.

## Audit Semantics

The `run_started` audit event includes trigger metadata:

```json
{
  "type": "run_started",
  "run_id": "run_abc123def456",
  "workflow_id": "workflow_approval_flow",
  "workflow_version": "0.1.0",
  "trigger_id": "trigger_abc123def456",
  "trigger_source": "local-cli",
  "idempotency_key": "example-001",
  "input_keys": ["customer_id"]
}
```

The terminal audit event remains `run_completed`, `run_waiting`, or `run_failed`, depending on workflow execution.

Audit events intentionally do not include full `context.input` values by default. Use run detail commands for local debugging when input values are needed.

## Current Limits

The trigger API intentionally does not provide:

- hosted webhooks or public ingress
- public hosted ingress or a managed service supervisor
- cron/calendar expressions, queues, or distributed scheduling
- authentication, RBAC, or IAM
- secret injection
- automatic alias promotion, rollback, or health-based version selection
- automatic idempotency enforcement for JSON/local evaluation (SQLite service enforcement is documented above)
- automatic retry of uncertain recurring effects across process restarts
- arbitrary input templating or connector request interpolation
- header, URL interpolation, path, credential, environment, or file mapping
- schema-based input mapping beyond the explicit body/query contract
- product-specific SaaS callbacks

Future hosted scheduler and integration adapters should call this trigger boundary instead of bypassing the control plane.
