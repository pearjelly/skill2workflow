# Runtime Observability

The self-hosted service exposes authenticated metrics, redacted run-event streams and optional distributed traces. Loop 108 adds live HTTP in-flight-request pressure, Loop 109 adds recurring scheduler-dispatch pressure, Loop 112 adds an importable Grafana dashboard, and Loop 179 adds the fixed preflight route label to that boundary. It exposes authenticated Prometheus text metrics and emits structured operational lifecycle/request events as NDJSON. Both surfaces are deliberately aggregate and low-cardinality: they do not export workflow IDs, versions, run IDs, schedule IDs, request paths, bodies, credentials, remote addresses, or connector payloads.

Workflow audit events remain the durable business evidence. Operational metrics and logs answer a narrower question: whether the service is healthy enough for an operator to detect and investigate runtime problems.

## Authenticated Metrics

`GET /metrics` uses the same file-backed Bearer authenticator as workflow trigger routes:

```text
GET /metrics
Authorization: Bearer <single-team-token>
```

The request is a zero-body read: a non-zero `Content-Length`, duplicate or
invalid length, or `Transfer-Encoding` header is rejected with the shared
bounded `400`/`413` request contract before telemetry is rendered. This keeps
scraper failures from leaving unread bytes at the service boundary.

An absent, malformed, or invalid token returns `401` and `WWW-Authenticate: Bearer`. An unavailable token provider returns `503`. Metrics authentication attempts do not create persisted workflow audit events, avoiding scrape-driven audit growth. The in-memory HTTP counter still records the fixed route and response class.

Unlike workflow triggers, authenticated metrics remain available while `/readyz` reports `503`. This lets an operator diagnose a starting, draining, or standby process. The exported `skill2workflow_service_ready` and `skill2workflow_scheduler_lease_owned` gauges show that state directly. A SQLite read failure returns a compact `503 metrics unavailable` response without storage details.

During graceful shutdown, new mutating routes are rejected before their
authentication or request bodies are processed, but `/metrics` remains a
read-only diagnostic surface. Its `service_state` gauge therefore continues to
expose the transition through `draining` until the listener stops.

The live `skill2workflow_service_inflight_requests` gauge counts in-progress
business requests. Health, readiness and metrics requests are excluded.
The ASGI service handles synchronous triggers and resumes in a separate
execution lane, so run reads, cooperative cancellation and metrics can complete
while connectors are busy. Tune concurrency alerts to the deployment's load.

The `skill2workflow_scheduler_dispatch_inflight` gauge reports recurring
dispatcher calls that passed the shutdown admission gate and have not returned.
It is process-local, has no labels, and is `0` when the scheduler is polling
without owning the lease. During drain, a value of `1` means an already-admitted
dispatch may still be finishing; it does not mean a second dispatch can start.
This gauge is also omitted from support-bundle 0.1.0.

The response content type is:

```text
text/plain; version=0.0.4; charset=utf-8
```

## Metric Contract

| Metric | Type | Labels | Source and meaning |
| --- | --- | --- | --- |
| `skill2workflow_service_ready` | gauge | none | `1` only when normal readiness passes |
| `skill2workflow_scheduler_lease_owned` | gauge | none | `1` when this process currently owns the local scheduler lease |
| `skill2workflow_recurring_dispatch_enabled` | gauge | none | `0` when the running process loaded the recurring-dispatch hold; `1` otherwise. Does not imply lease ownership or block manual actions. |
| `skill2workflow_service_uptime_seconds` | gauge | none | Monotonic process uptime; resets at restart |
| `skill2workflow_service_inflight_requests` | gauge | none | Admitted non-metrics handlers currently in flight; process-local and resets at restart |
| `skill2workflow_scheduler_dispatch_inflight` | gauge | none | Admitted recurring scheduler dispatch calls currently in flight; process-local and resets at restart |
| `skill2workflow_workflow_deadline_due_runs` | gauge | none | Eligible waiting deadlines at scrape time, capped at 257; excludes pending cancellations |
| `skill2workflow_workflow_deadline_sweep_age_seconds` | gauge | none | Monotonic time since the last successful local expiry and audit sweep, or since startup before the first success |
| `skill2workflow_service_state` | gauge | fixed `status` | One-hot lifecycle state: `starting`, `ready`, `draining`, `stopped`, or `unknown` |
| `skill2workflow_workflows` | gauge | fixed `status` | SQLite workflow-version counts: `published`, `deprecated`, or `other` |
| `skill2workflow_runs` | gauge | fixed `status` | SQLite run counts: `created`, `running`, `waiting`, `completed`, `failed`, `cancelled`, `interrupted`, or `other` |
| `skill2workflow_audit_events` | gauge | none | Total persisted audit events |
| `skill2workflow_recurring_schedules` | gauge | none | Total persisted recurring schedules |
| `skill2workflow_schedule_dispatches` | gauge | fixed `status` | Dispatch counts: `claimed`, `completed`, `failed`, `skipped`, `uncertain`, or `other` |
| `skill2workflow_http_requests_total` | counter | fixed `route`, fixed `status_class` | Requests observed by this process; resets at restart |

Every registered service API route has a fixed label. For example, `run_resume` counts approval requests, `run_signal` counts named signals, and `run_checkpoint` counts checkpoint restarts. `run_event_stream` remains in flight until the SSE response ends or its reader disconnects. The request counter, duration histogram, and JSON request log then record the completion once. Unrecognized routes use `unknown`. The response-class labels are `2xx`, `4xx`, and `5xx`. Run IDs, credentials, and user-supplied paths never become labels. See the [route registry](../src/skill2workflow/service_routes/__init__.py).

Prometheus or another compatible scraper should connect through the same externally terminated TLS and private operator boundary documented in [`security-boundary.md`](security-boundary.md). Store the Bearer token in the scraper's secret facility and do not put it in repository configuration, command history, or scrape labels.

For [deadline sweeps](recurring-scheduling.md#workflow-deadline-sweep), a due
count of 257 means **at least** 257, not an exact total. The scrape uses the
same indexed candidate selection as the scheduler and does not load full run
documents, expire runs or write audit. It omits the due gauge if the derived
index is not present, rather than implying the queue is empty. The count can
be read on a standby; evaluate sweep age alongside the lease-owned gauge,
because a standby is not expected to sweep. These gauges are not part of the
versioned support-bundle JSON aggregate.

## Operational NDJSON

The `skill2workflow service` CLI writes one JSON object per line to standard output using schema `skill2workflow-operational-event-0.1.0`. Library callers remain quiet unless they explicitly provide an `OperationalEventLogger`.

Lifecycle events contain only:

- schema version, UTC timestamp, event type, fixed service name;
- lifecycle status: `starting`, `ready`, `draining`, or `stopped`.

Request-completion events contain only:

- schema version, UTC timestamp, event type, fixed service name;
- normalized method: `GET`, `POST`, `PUT`, `DELETE`, or `OTHER`;
- normalized route from the fixed route list;
- numeric status, response class, and rounded non-negative duration in milliseconds.

The application logger never receives raw URLs, query strings, headers, bodies, workflow/run identifiers, credential values, or exception messages. Forward standard output with an operator-managed log collector. Configure the reverse proxy separately so its access logs also exclude Authorization headers and request bodies.

Operational event delivery is best-effort. A closed pipe, unavailable
collector, or custom logger exception is swallowed at the service boundary so
logging cannot prevent startup, strand scheduler threads, raise from a signal
handler, or mask shutdown cleanup. Durable workflow audit events remain the
source of business evidence; an operational log gap must be investigated as an
observability incident rather than treated as a workflow-state failure.

Lifecycle cleanup does not depend on successful event delivery: the listener
and scheduler teardown path remain authoritative even when the collector is
unavailable.

## Verification

Run the real-process observability drill:

```bash
python3 scripts/observability_smoke.py \
  --work-dir /tmp/skill2workflow-observability-loop108
```

The drill starts the CLI service, proves unauthenticated denial, performs authenticated scrapes and a workflow trigger, verifies aggregate SQLite state and the fixed label vocabulary, terminates the process, and validates starting/ready/draining/stopped NDJSON events. Its evidence file contains booleans and counts only.

## Run event streams and distributed traces

Open `GET /api/v1/runs/{run_id}/events/stream` with the same workspace credential used to read the run. Each `run_event` includes the persisted sequence, run ID and a redacted event projection. Reconnect with the last received sequence as `Last-Event-ID`. The service closes the stream after the final event and periodically rechecks the caller's credentials. The Prometheus histogram `skill2workflow_http_request_duration_seconds` groups duration by bounded route name.

Install the `otel` extra in the service environment to export request, worker and outbound HTTP spans. Set `OTEL_TRACES_EXPORTER=otlp` and `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` to the collector's HTTP traces endpoint. The `console` exporter writes spans to stderr for local diagnosis. The default exporter setting is `none`. An embedding application can supply its own OpenTelemetry tracer provider.

An incoming W3C `traceparent` follows the durable job through execution and into HTTP, model and MCP requests. Attributed audit events record the trace ID, actor ID and tenant ID. Request bodies, provider headers and exception text are excluded from span attributes. Process-local metrics reset at restart. Use the stored run history and hash-chain verification for durable evidence.

Operators can configure signed lifecycle webhooks in the private file named by `runtime.notifications_file`. Each subscription specifies a stable `id`, fixed `url`, list of `events` and optional `signing_handle`. A new subscription starts at the current audit sequence. The target origin must appear in `runtime.http_allowed_origins`. The receiver gets the audit digest as `Idempotency-Key`. When configured, `X-Workflow-Signature` contains the HMAC-SHA256 over the exact JSON body. A rejected or unconfirmed delivery stops the cursor for operator review.
