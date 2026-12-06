# Self-hosted Runtime Service

The service hosts the ASGI API, authenticated workspace resources, background workers and the scheduler.
A default installation uses one SQLite WAL database and a private administrator token. Configure an access
policy for additional keys, OIDC identities and isolated tenant workspaces. The PostgreSQL extra supports
multiple replicas sharing the same workspace. [Bootstrap and access policy](service-bootstrap.md) ·
[PostgreSQL replicas](service-bootstrap.md#postgresql-replicas)

An asynchronous trigger returns a durable job ID and run ID. Workers resume from stored checkpoints, and
authenticated clients can follow individual runs over SSE. Existing synchronous webhook, receipt and
approval paths remain available. [Durable execution](durable-execution.md) · [API reference](api-reference.md)

The HTTP control plane and recurring dispatcher share the scheduler lease owner.
Graceful drain withdraws both mutating HTTP admission and new recurring-dispatch
admission. An idle listener is woken directly by shutdown: it needs neither
another client request nor a periodic accept timeout. The service still waits
for in-flight HTTP handlers before releasing the scheduler lease. A
dispatch already admitted before draining may finish under the existing
uncertain-outcome contract. After
an ungraceful process loss, a replacement becomes ready only after lease expiry and
marks foreign active execution tickets `interrupted`; it never automatically
replays an external request with an unknown outcome.

The same lease owner runs the bounded `workflow_timeout_ms` deadline sweep. It
checks a bounded page of waiting runs about once per second, gives pending
cooperative cancellation precedence, and reconciles missing `run_failed`
audit evidence without executing a successor. Its separate worker can make
progress while a recurring connector is waiting for a response. See the
[sweep and backlog behavior](recurring-scheduling.md#workflow-deadline-sweep).

Loop 118 adds per-node `timeout_ms` safe-point enforcement to the shared
executor. A connector node's active work and retry backoff stay within its
declared bound; human-gate waiting is paused, and a `node_timeout` failure is
persisted without following a successor. This does not forcefully abort a
provider request already in flight.

Loop 119 adds a fixed 1 MiB payload boundary to the built-in HTTP connector.
Serialized request bodies fail before network I/O when oversized, and success
or error response bodies are bounded before they can enter run state. Invalid
UTF-8 responses use a fixed connector failure. External connector fixtures
retain their own explicit I/O contract.

Loop 120 publishes a fresh SQLite `state-layout.json` through a fully-written,
fsynced temporary file and a non-overwriting link. Concurrent starters sharing
one empty state directory therefore cannot parse a partial marker; this does
not add distributed locking or replication.

This boundary is intentionally loopback-only and uses SQLite. Loop 42 adds mandatory single-team Bearer authentication and execution-time directory credentials. Loop 43 adds durable recurring dispatch and an active/standby lease for processes sharing one state directory. Loop 46 adds low-cardinality metrics and allowlisted operational NDJSON. Loop 48 adds authenticated, idempotent, cooperative cancellation. Loop 57 adds the authenticated human-gate decision route documented in [`human-approval.md`](human-approval.md). Loop 59 adds the bounded redacted run detail route documented in [`run-detail.md`](run-detail.md). Loop 60 adds bounded redacted run discovery documented in [`run-list.md`](run-list.md). Loop 61 adds the bounded redacted support bundle documented in [`support-bundle.md`](support-bundle.md). Loop 78 adds the read-only recurring schedule inventory documented in [`remote-schedule-inventory.md`](api-reference.md#remote-schedule-inventory). Loop 79 adds protected, idempotent recurring schedule state actions documented in [`remote-schedule-actions.md`](api-reference.md#remote-schedule-actions). Loop 80 adds bounded, redacted recurring dispatch diagnostics documented in [`remote-schedule-dispatches.md`](api-reference.md#remote-schedule-dispatches). Loop 81 adds remote workflow artifact consistency diagnostics documented in [`remote-workflow-artifacts.md`](api-reference.md#remote-workflow-artifacts). Loop 82 adds remote backup readiness documented in [`remote-backup-readiness.md`](api-reference.md#remote-backup-readiness). Loop 83 adds remote audit-chain verification documented in [`remote-audit-integrity.md`](api-reference.md#remote-audit-integrity). Loop 84 adds remote runtime identity documented in [`remote-runtime-info.md`](api-reference.md#remote-runtime-info). Loop 86 adds protected remote Workflow publication documented in [`remote-workflow-release.md`](api-reference.md#remote-workflow-release). Loop 89 adds local ingress-token rotation documented in [`service-token-rotation.md`](service-token-rotation.md). Loop 90 adds protected remote Workflow deprecation documented in [`remote-workflow-deprecation.md`](api-reference.md#remote-workflow-deprecation). Loop 91 adds bounded remote Workflow inventory documented in [`remote-workflow-inventory.md`](api-reference.md#remote-workflow-inventory). Loop 92 adds authenticated, policy-bound retention readiness documented in [`remote-retention-readiness.md`](api-reference.md#remote-retention-readiness). The complete security and external TLS termination contract is documented in [`security-boundary.md`](security-boundary.md), scheduler semantics in [`recurring-scheduling.md`](recurring-scheduling.md), telemetry semantics in [`observability.md`](observability.md), and cancellation semantics in [`cancellation.md`](cancellation.md).

## Configuration

The service accepts one versioned JSON configuration file. Use an absolute state path so restarts resolve the same durable state independently of the process working directory.

For a new installation, [`service-bootstrap.md`](service-bootstrap.md) provides
the non-overwriting `service-init` command that generates this configuration,
an owner-only ingress token, the connector credential directory, and the state
directory together.

Use [`service-token-rotation.md`](service-token-rotation.md) and the local
`service-token-rotate` command to atomically replace the ingress credential
without restarting the service. The command never prints the token and is not
exposed as a remote API.

For one manually reviewed Linux systemd supervisor definition, use
[`systemd-service.md`](systemd-service.md) only after the generated workspace
passes the Doctor. The runtime does not start, install, or enable a supervisor
itself.

The [service configuration schema](../schemas/service-config-0.2.0.schema.json)
is also [available offline in the wheel](service-config-boundary.md#validate-a-generated-configuration-offline).
Runtime validation additionally checks absolute paths and provider constraints.
An ordinary directory-credential configuration looks like this:

```json
{
  "schema_version": "skill2workflow-service-0.2.0",
  "service": {
    "host": "127.0.0.1",
    "port": 8080
  },
  "runtime": {
    "state_dir": "/var/lib/skill2workflow",
    "storage": "sqlite",
    "backup_parent_dir": "/var/backups/skill2workflow",
    "http_allowed_origins": [
      "https://api.example.com",
      "https://lark.example.com"
    ]
  },
  "auth": {
    "provider": "bearer_token_file",
    "token_file": "/run/secrets/skill2workflow-ingress-token"
  },
  "credentials": {
    "provider": "directory",
    "directory": "/run/secrets/skill2workflow-connectors"
  }
}
```

Validation is fail-closed: unknown fields, a wrong schema version, missing security providers, relative paths, JSON storage, an invalid port, a non-loopback bind address, or malformed service-level HTTP origins prevent startup. The token file and credential directory must be usable before readiness. Port `0` is accepted for test harnesses that need an operating-system-assigned port. Service-level HTTP origins are exact origins, not wildcard patterns; requests must also satisfy any workflow-level allowlist.

### Hold automatic recurring dispatch during a cutover

Set the optional `runtime.recurring_dispatch_enabled` field to JSON `false`
in the isolated instance's configuration **before starting it**. It defaults
to `true`; other types are refused. With it off, this process does not claim
new recurring work or advance schedule cursors. It still acquires the lease,
recovers abandoned claims and runs, and processes waiting deadlines. Normal
readiness and diagnostics still work. Confirm the running process loaded
the setting with `skill2workflow_recurring_dispatch_enabled 0` in its
[authenticated metrics](observability.md#metric-contract).
For automated recovery review, require the running process's authenticated
confirmation with `service-go-live-check --configured-instance
--require-recurring-dispatch-held`; see [the cutover check](go-live.md#require-complete-run-audit-coverage-after-recovery).
It refuses a configuration-only edit when the live process still dispatches.

This is not read-only mode or an ingress block. Keep traffic isolated, do
not submit manual triggers or approvals while inspecting, and never start a
second active copy against the same providers. After review, stop this
process, set the field to `true` or remove it, then restart. Schedule-specific
enable flags are unchanged. Due work is handled by each schedule's existing
missed-run policy, so review the backlog and provider outcome before resuming.
The hold belongs to this process's loaded configuration, not to the shared
workspace. Apply it to every possible standby or supervisor restart during
inspection; another process configured with the default can acquire the lease
and dispatch. Editing the file does not change an already running process.

After installing the package, start the service with:

```bash
skill2workflow service --config /etc/skill2workflow/service.json
```

Before startup or cutover, run the read-only [operational readiness
Doctor](service-doctor.md):

```bash
skill2workflow service-doctor --config /etc/skill2workflow/service.json
```

It checks the fixed configuration, authentication, credential-directory,
state, and loopback-bind boundaries without starting the service or modifying
the workspace. A passing Doctor is a preflight signal; `GET /readyz` remains
the authoritative live signal after the process owns its scheduler lease.

For a live deployment gate, use the fixed, unauthenticated service probe:

```bash
skill2workflow service-probe --service-url https://service.example
```

Require exit code `0` (`status: "ready"`) before routing application traffic.
See [`service-probe.md`](service-probe.md) for the contract and the distinct
`not_ready` versus `unavailable` exit states.

For a bounded restart or rollout wait, use the same contract without writing a
custom polling loop:

```bash
skill2workflow service-wait \
  --service-url https://service.example \
  --timeout-seconds 60 \
  --poll-interval-seconds 1
```

From a source checkout, the equivalent command is:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli service \
  --config /etc/skill2workflow/service.json
```

## HTTP Boundary

| Request | Behavior |
| --- | --- |
| `GET /healthz` | Confirms that the process HTTP boundary is alive. |
| `GET /readyz` | Returns `200` only while the service accepts work, its providers and SQLite control state are usable, and this process owns the scheduler lease with takeover recovery/reconciliation completed. |
| `GET /metrics` | Requires Bearer authentication and exports aggregate Prometheus text metrics, including while the process is not ready. |
| `GET /api/v1/control-snapshot` | Requires Bearer authentication and returns a read-only, 100-item-per-collection, 1 MiB Operator snapshot without appending persisted audit state. |
| `GET /api/v1/workflow-artifacts` | Requires Bearer authentication and returns the fixed value-free workflow artifact consistency report with at most 64 remote issue records and a 64 KiB response cap. It does not repair registry or filesystem state. |
| `GET /api/v1/backup-readiness` | Requires Bearer authentication and returns the fixed offline-backup preflight with layout, artifact-count, and active-lease metadata within 16 KiB; it does not create or upload a backup. |
| `GET /api/v1/backup-inventory` | Requires Bearer authentication and an empty body. Returns at most 100 redacted configured-backup integrity/age/layout/size entries within 64 KiB; it never exposes backup names or paths and does not mutate backups. See [`remote-backup-inventory.md`](api-reference.md#remote-backup-inventory). |
| `GET /api/v1/backup-inventory-pages` | Requires Bearer authentication and an empty body. Returns one newest-first, at-most-100 redacted backup page within 64 KiB; `window.next_cursor` continues toward older entries without exposing names or paths. Malformed cursors return fixed `400`; missing or unsafe backup configuration returns fixed `503`. See [`remote-backup-inventory-pages.md`](api-reference.md#remote-backup-inventory-pages). |
| `POST /api/v1/backup-retention-plan` | Requires Bearer authentication and exactly `{"policy": <backup retention policy>}`. Returns the fixed redacted aggregate plan within 16 KiB; incomplete inventories return `blocked` with null summary values, while ready plans report eligible/preserved counts and bytes. It never deletes or exposes backup names, paths, manifests, or workflow values. See [`remote-backup-retention-plan.md`](api-reference.md#remote-backup-retention-plan). |
| `POST /api/v1/retention-readiness` | Requires Bearer authentication and exactly `{"policy": <retention policy>}`. Returns the fixed retention preflight within 16 KiB; an active lease blocks the plan and counts remain null, while a quiesced current-layout read returns aggregate eligibility only. It never applies retention or mutates state. See [`remote-retention-readiness.md`](api-reference.md#remote-retention-readiness). |
| `GET /api/v1/operational-readiness` | Requires Bearer authentication and no body. Returns the fixed aggregate service/artifact/audit/backup readiness report within 16 KiB; it does not mutate lifecycle or state and does not claim an atomic cross-database snapshot. See [`remote-operational-readiness.md`](api-reference.md#remote-operational-readiness). |
| `POST /api/v1/operational-readiness` | Authenticated same-host workspace check for `service-go-live-check --configured-instance`. Accepts `challenge` and `workspace_proof` within 256 bytes. A different directory receives 412. A match returns the [0.1.0 report](reference.md#standalone-json-schemas "workspace-readiness-0.1.0.schema.json"). Explicit `include_recurring_dispatch: true` selects the [0.2.0 report](reference.md#standalone-json-schemas "workspace-readiness-0.2.0.schema.json"), including only the loaded `held`/`enabled` mode. Other values are refused. No proof storage, audit write, or filesystem identity disclosure. |
| `GET /api/v1/audit-integrity` | Requires Bearer authentication and returns the fixed payload-free SQLite audit-chain verification result within 16 KiB; it does not repair or rewrite audit state. |
| `GET /api/v1/runtime-info` | Requires Bearer authentication and returns fixed package, compatibility-line, state-layout, lifecycle, readiness, and lease metadata within 16 KiB; it does not expose paths or configuration values. |
| `GET /api/v1/workflows` | Requires Bearer authentication and no body. Returns at most 100 redacted published-version records, fixed lifecycle counts, aliases, and checksums within 64 KiB without acquiring the scheduler lease or mutating state; the installed `service-workflows` client wraps this route. See [`remote-workflow-inventory.md`](api-reference.md#remote-workflow-inventory). |
| `GET /api/v1/workflow-explanations/{workflow_id}/{version}` | Requires Bearer authentication and no body. Returns the fixed, side-effect-free `skill2workflow-workflow-explanation-0.1.0` execution plan for one published version within 64 KiB; it excludes connector values, credentials, instructions, and trigger inputs and does not mutate state. The installed `service-workflow-explain` client wraps this route. See [`workflow-explanation.md`](workflow-explanation.md). |
| `POST /api/v1/workflow-preflights/{workflow_id}/{version}` | Requires Bearer authentication. Accepts an empty body or an object with optional `input` and `report_version`. Supplied input must be finite JSON within trigger admission's canonical 1 MiB UTF-8 limit; invalid input receives fixed 400 request refusal, independent of the existing wire-body limit. The default `skill2workflow-workflow-preflight-0.1.0` admission report, opt-in 0.2.0 mapping report and opt-in 0.3.0 request report are each bounded to 64 KiB. The check does not call connectors, resolve credentials, write state, or return request/input values. See [`workflow-preflight.md`](workflow-preflight.md) for selectors and client options. |
| `POST /api/v1/workflow-release-preflights` | Requires readiness and Bearer authentication. Within the 1 MiB request bound, accepts exactly `{"workflow": <object>}` for the original structural/empty-trigger report, or adds `"report_version": "0.2.0"` and optional object `input` for candidate request readiness under active HTTP policy. Does not store an artifact, append audit state, resolve credentials, or invoke connectors. The installed `service-workflow-release-preflight` and verified-set `authoring-service-release-preflight` clients wrap this route. See [`remote-workflow-release.md`](api-reference.md#remote-workflow-release). |
| `POST /api/v1/workflow-release-target-reviews` | Requires readiness and Bearer authentication with exactly `{"workflow": <object>}` within the 1 MiB request bound. Reads the matching immutable target and returns only candidate/existing recognition digests plus `new`, `idempotent`, or `conflict` and the existing value-free preflight projection. It does not write registry or audit state, reserve the version, resolve credentials, or invoke connectors. The result is advisory at one instant; immutable publication remains the authoritative race-safe decision. The installed `service-workflow-release-target-review` and verified-set `authoring-service-release-target-review` clients wrap this route. See [`remote-workflow-release.md`](api-reference.md#remote-workflow-release). |
| `POST /api/v1/workflow-releases` | Requires readiness, the active scheduler lease, and Bearer authentication. Within the 1 MiB request bound, accepts `{"workflow": <object>}` and optionally `expected_candidate_checksum`; a mismatch returns 412 before artifact creation. Publishes one immutable Workflow DSL version and returns the same redacted fixed record. The installed `service-workflow-publish` and verified-set `authoring-service-publish` clients wrap this route. It does not promote aliases or trigger runs. See [`remote-workflow-release.md`](api-reference.md#remote-workflow-release). |
| `POST /api/v1/workflow-promotions` | Requires readiness, the active scheduler lease, Bearer authentication, and the exact promotion envelope. Atomically moves one alias with an optional expected-current-version CAS guard and returns a redacted fixed summary; the installed `service-workflow-promote` client wraps this route. It does not publish or trigger runs. See [`remote-workflow-promotion.md`](api-reference.md#remote-workflow-promotion). |
| `POST /api/v1/workflow-deprecations` | Requires readiness, the active scheduler lease, Bearer authentication, and either the legacy `{"workflow_id": <string>, "version": <string>}` body or the protected form with `expected_checksum` and sorted `expected_aliases`. The CAS form atomically checks the observed metadata before marking one published version deprecated, removing its stable aliases, appending one audit event, and returning the fixed redacted deprecation summary; the installed `service-workflow-deprecate` client wraps this route. A stale CAS returns `409` without mutation. It does not delete artifacts, publish, promote, or trigger runs. See [`remote-workflow-deprecation.md`](api-reference.md#remote-workflow-deprecation). |
| `GET /api/v1/workflow-diffs/{workflow_id}/{from_version}/{to_version}` | Requires Bearer authentication and no body. Returns the existing bounded, value-free structural diff for two exact published versions without acquiring the scheduler lease or mutating state; the installed `service-workflow-diff` client wraps this route. See [`remote-workflow-diff.md`](api-reference.md#remote-workflow-diff). |
| `GET /api/v1/recurring-schedules` | Requires Bearer authentication and returns a read-only, 100-item, 64 KiB redacted recurring-schedule inventory without acquiring the scheduler lease or changing schedule state. |
| `POST /api/v1/recurring-schedules` | Requires readiness, the active scheduler lease, Bearer authentication, and exactly `{"schedule": <recurring schedule definition>}`. Creates or replays one durable recurring schedule under the fixed redacted create contract; a changed existing definition returns `409`, and trigger input is never returned. See [`remote-schedule-create.md`](api-reference.md#remote-schedule-create). |
| `PUT /api/v1/recurring-schedules/{schedule_id}` | Requires readiness, Bearer authentication, a complete definition with explicit `schedule.enabled`, and the last observed `expected_next_run_at`. Performs a SQLite compare-and-swap that preserves durable progress; stale updates return `409` under the fixed redacted update contract. See [`remote-schedule-update.md`](api-reference.md#remote-schedule-update). |
| `PATCH /api/v1/recurring-schedules/{schedule_id}` | Requires readiness, Bearer authentication, and the observed `expected_next_run_at`. Accepts either safe schedule fields or a standalone `repair_key_prefix` for an unusable prefix. Preserves trigger input and durable progress; stale writes and conflicting repairs return `409` under the fixed redacted patch contract. See [`remote-schedule-patch.md`](api-reference.md#remote-schedule-patch). |
| `POST /api/v1/recurring-schedules/{schedule_id}/enable` or `/disable` | Requires Bearer authentication and either the legacy empty JSON object or one `expected_next_run_at` CAS field. Applies one idempotent schedule state change only while ready, serializes with dispatcher claims, and returns the fixed action contract documented in [`remote-schedule-actions.md`](api-reference.md#remote-schedule-actions). |
| `GET /api/v1/recurring-schedule-dispatches` or `/api/v1/recurring-schedules/{schedule_id}/dispatches` | Requires Bearer authentication and no body. Returns at most 100 chronological, redacted dispatch records and fixed status counts within 64 KiB, without claiming scheduler ownership or mutating dispatch state. See [`remote-schedule-dispatches.md`](api-reference.md#remote-schedule-dispatches). |
| `GET /api/v1/recurring-schedule-dispatch-pages` or `/api/v1/recurring-schedules/{schedule_id}/dispatch-pages` | Requires Bearer authentication and no body. Returns a cursor-paged, redacted dispatch projection under a separate 100-item/64 KiB contract; the opaque cursor walks toward older records without changing the fixed recent-tail route. See [`remote-schedule-dispatch-pages.md`](api-reference.md#remote-schedule-dispatch-pages). |
| `GET /api/v1/recurring-schedule-dispatches/{dispatch_id}/run` | Requires Bearer authentication, no body, and no query. Finds one saved run bound to the original dispatch, even if its result was not recorded. Does not read current schedule settings, write a review, or replay work. See [dispatch run recovery](api-reference.md#remote-schedule-dispatch-reviews--find-the-run-behind-a-dispatch). |
| `GET /api/v1/audit-consistency` or `GET /api/v1/audit-consistency/{run_id}` | Requires Bearer authentication and returns the bounded, value-free run/audit consistency report with a 64 KiB response cap and no persisted-state mutation. The targeted form bypasses the global 256-run window for one safe run identifier. |
| `GET /api/v1/audit-consistency?page=1` | Authenticated, body-free run-audit pages, ordered by immutable run ID. `max_items` (1–32) and `cursor` are optional; the response stays within 64 KiB without dropping deferred rows. See [walk beyond the recent window](api-reference.md#remote-audit-consistency--walk-beyond-the-recent-window). |
| `GET /api/v1/audit-events` | Requires Bearer authentication and no body. Returns the fixed `skill2workflow-audit-event-list-0.1.0` redacted SQLite audit projection with exact filters, an opaque sequence cursor, a 100-item/64 KiB bound, no raw payload or error disclosure, and no state mutation. The installed `service-audit-events` client wraps this route. See [`remote-audit-events.md`](api-reference.md#remote-audit-events). |
| `GET /runs/{run_id}` | Requires Bearer authentication and returns one redacted, read-only run detail projection with at most 50 allowlisted events and a 64 KiB response cap. |
| `GET /runs/{run_id}?event_page=1` | Authenticated [event history](run-detail.md#read-earlier-run-events-from-the-service), also readable before readiness. Select `event_page=2` to include a recorded runtime limit. Optional `limit` (1–50) and exclusive `before_sequence` (1–1,000,000,000) use canonical decimal integers. Invalid page queries or nonempty bodies are refused; 404 means no run, 409 an out-of-range cursor, and 503 an unavailable projection. No raw run or audit is returned. |
| `GET /runs/{run_id}?approval_outcome={waiting_sequence}` | Authenticated read-only lookup of two exact indexed SQLite event positions. The sole query parameter is a canonical decimal waiting ordinal from 1 to 1,000,000,000. Returns the [approval outcome report](reference.md#standalone-json-schemas "approval-outcome-0.1.0.schema.json") without event payloads or node names. The service reports `recorded` for either saved decision; the CLI compares it with the original choice. Older services return ordinary run detail, which the client checks without a second request. |
| `GET /runs` | Requires Bearer authentication and returns at most 100 redacted run summaries for operator discovery, with fixed status counts and a 64 KiB response cap. |
| `GET /api/v1/runs` | Requires Bearer authentication and no body. Returns filtered, cursor-paged redacted run summaries under `skill2workflow-run-list-0.2.0`, with status/workflow filters, a 100-item/64 KiB bound, no scheduler lease acquisition, and no state mutation. The installed `service-run-page` client wraps this route. See [`run-list.md`](run-list.md). |
| `GET /api/v1/support-bundle` | Requires Bearer authentication and returns fixed lifecycle, aggregate observability, and nested redacted run-list data with a 128 KiB response cap. |
| `POST /webhooks/<workflow_id>/<version>` | Requires Bearer authentication, then uses the existing trigger contract to start a published workflow. SQLite requests with a non-empty idempotency key claim and replay durably; key conflicts return `409`. The installed `service-trigger` client wraps this route with a required retry key and fixed response validation; see [`remote-trigger.md`](api-reference.md#remote-trigger). |
| `POST /api/v1/trigger-receipts/<workflow_id>/<version-or-alias>` | Requires Bearer authentication and the original bounded `source`, `idempotency_key`, and `input` object. Returns a matching saved SQLite receipt without claim, execution, or current version/alias resolution. Absence is `404`; a mismatch, unresolved claim, or invalid receipt is `409`. See [receipt recovery](api-reference.md#remote-trigger--recover-a-receipt-without-starting-a-run). |
| `POST /api/v1/trigger-run-reviews/<workflow_id>/<version-or-alias>` | Requires Bearer authentication and the same original bounded body. Reads the exact SQLite request-to-run binding and returns the saved run ID and current status, not a receipt. Returns `404` for missing evidence. No current registry lookup, claim, execution, or repair. See [run recovery](api-reference.md#remote-trigger--find-a-run-when-the-receipt-was-not-saved). |
| `POST /runs/{run_id}/resume` | Requires Bearer authentication and `{"approved": true|false}`, with optional `expected_waiting_sequence` to bind the observed gate. For legacy requests, retrying the same decision repairs only missing evidence; guarded current-gate and committed-decision retries follow [human approval](human-approval.md#bind-a-decision-to-an-observed-gate). Stale or reconciled old decisions return the existing `409`. |
| `POST /runs/{run_id}/cancel` | Requires Bearer authentication and an empty JSON object, then durably requests idempotent cooperative cancellation. If state commits before audit evidence, retrying the same action repairs only missing evidence. |

The ASGI service reserves separate capacity for read requests and execution work. Configure
`runtime.worker_concurrency` for the number of active jobs per workspace. Clients can submit to
`POST /api/v1/triggers/{workflow_id}/{version}` and poll the returned job while other clients
read or cancel runs. Health and readiness probes remain available during a drain.
[Execution and HTTP semantics](durable-execution.md)

Request bodies are read to the exact advertised `Content-Length` with a fixed
five-second socket deadline (`REQUEST_SOCKET_TIMEOUT_SECONDS`). The authenticated
`GET /metrics` route is a zero-body read surface and rejects a non-zero or
invalid `Content-Length`, or any `Transfer-Encoding`, before rendering
telemetry. A client that
advertises a body but stalls before delivering it receives HTTP `408` with
`{"error":"request timed out"}`; a client that closes early receives HTTP `400`
with `{"error":"request body incomplete"}`. Neither path can reach a workflow
trigger, and the handler releases its admission slot and closes the
connection. This bounds slow, half-open, and truncated body reads during
overload and graceful drain. It is a per-request read deadline, not a total
workflow or connector execution timeout.

The webhook request and response contract remains documented in [`triggers.md`](triggers.md). Health does not imply readiness: during shutdown, readiness is withdrawn before the HTTP server closes. The readiness probe checks SQLite workflow-registry readability with a count query and does not materialize the complete published-version registry; the complete local workflow-list API remains available for explicit inspection. Stable-alias trigger resolution checks an exact version first, then looks up the alias in an index in the same SQLite snapshot. Historical versions that do not hold the alias are not decoded on the request path.

Unexpected exceptions from a business handler are converted to the fixed
`503` `service unavailable` response. Connection-abort errors close the socket
without attempting a second write. Request telemetry and operational event
logging are best-effort both after the response path and across lifecycle
transitions; they cannot replace or corrupt the fixed response contract or
prevent orderly startup and shutdown.

The live snapshot remains available before readiness when authentication and
control state are readable. Its CLI client, response bounds, zero-write polling
contract, and real-process drill are documented in
[`live-control-snapshot.md`](live-control-snapshot.md).

The per-run detail remains available before readiness when authentication and
SQLite state are readable. Its fixed schema, redaction boundary, response cap,
and protected `service-show` client are documented in [`run-detail.md`](run-detail.md).

The run/audit consistency diagnostic is also available before readiness when
authentication and SQLite state are readable. It reuses the local report
contract, performs no writes or provider calls, and is documented in
[`remote-audit-consistency.md`](api-reference.md#remote-audit-consistency).

## Shutdown And Restart Continuity

`SIGINT` and `SIGTERM` begin graceful shutdown. The service stops accepting new work, closes the listening socket, waits for already accepted HTTP handlers, then releases the scheduler lease. A shutdown request that arrives during scheduler startup is preserved; the service does not publish `ready`, invoke the ready callback, or enter the HTTP request loop after draining has begun. Lifecycle state transitions are serialized across signal and embedding callers, so the ready/draining decision cannot be overwritten and lifecycle events remain ordered. Once `draining` is published, mutating routes are rejected before authentication, body parsing, or control-plane side effects with the fixed `503` `service is draining` response and `Retry-After: 1`. Accepted handlers can still serve probes, metrics, and read-only operator diagnostics; clients cannot rely on opening a fresh connection during drain. Startup or scheduler-cleanup failures also close the listener and force the observable lifecycle state to `stopped` before the original exception is reported. Operators should use `/readyz` for traffic removal and `/healthz` only for process liveness. The in-flight request gauge returns to its previous value when a request completes or a client disconnects.

Concurrent request handling allows a cancellation request to be persisted while another handler is blocked in a connector. Cancellation remains cooperative and does not interrupt an external request already in flight; see [`cancellation.md`](cancellation.md) before operating side-effecting connectors.

SQLite is mandatory on this service path. Published workflow records, run state, audit events, recurring definitions, and dispatch records therefore remain available when a new process starts with the same `runtime.state_dir`. A renewable SQLite lease provides active/standby coordination for local processes sharing that directory. It is not a distributed lock and does not provide exactly-once delivery.

Loop 70 verifies each published artifact against its control-plane checksum
before a service trigger or run can proceed. Missing or mismatched artifacts
fail closed before idempotency claims, run creation, or audit emission; see
[`published-artifact-integrity.md`](published-artifact-integrity.md).

Run the real-process evidence smoke with:

```bash
python3 scripts/service_boundary_smoke.py \
  --work-dir /tmp/skill2workflow-service-boundary
```

The smoke starts the service twice against one SQLite state directory, checks health and readiness, triggers one run per cycle, sends `SIGTERM`, and writes `service-boundary-smoke.json`. The report contains only booleans and counts; it excludes request values, run identifiers, and credentials.

For scrape configuration, the fixed metric vocabulary, operational log schema, and the real-process telemetry drill, follow [`observability.md`](observability.md).

For repeated local cutovers and durable trigger replay evidence, follow
[`service-soak.md`](service-soak.md).

Use `backup --online` to take a consistent SQLite snapshot while the scheduler runs. Online
retention applies a reviewed policy in bounded transactions. The offline paths produce a
separate, verified destination for cutover. Keep operator credentials and configuration in a
separate backup. [Backup and restore](backup-restore.md) · [Retention](data-retention.md)

To move an older three-file SQLite workspace to the unified layout, stop the old service
and use the copy-on-write `state-upgrade` command. Verify the destination before cutover.
[Upgrade and migration](upgrade-migration.md)

## Current Security Boundary

- Bind addresses are limited to `127.0.0.1`, `::1`, or `localhost`.
- Business routes require a file-backed Bearer token by default; probes remain minimal and anonymous.
- Connector handles resolve from a mounted directory at execution time.
- TLS terminates at an external reverse proxy that forwards only to loopback.
- Put no live credential or business payload in the service configuration or smoke evidence.
- For a SQLite workspace one active service owns its scheduler lease. PostgreSQL replicas can accept work concurrently while a single lease holder dispatches schedules. Tenant identities select their configured storage and credential directories.
