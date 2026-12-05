# Runtime Policy And Recovery

This document describes the local runtime policy behavior currently implemented by `skill2workflow`.

Workflow DSL remains the execution truth source. Runtime policy fields are read from workflow nodes and top-level workflow policies; visual graphs can edit allowlisted fields only after writing back to Workflow DSL.

## Retry Semantics

Connector nodes can declare retry policy:

```json
{
  "id": "call_api",
  "type": "tool_call",
  "retry": {
    "max_attempts": 1,
    "backoff_ms": 250
  }
}
```

`retry.max_attempts` means retries after the first attempt. A value of `1` allows at most two total connector executions: the first attempt and one retry.
`retry.backoff_ms` is an optional fixed delay before each retry. It is bounded
to 60,000 milliseconds; values above the bound are clamped for legacy
documents. The default is `0`, preserving immediate retries when no delay is
declared. This bounded connector retry backoff is intentionally fixed rather
than exponential. Node policy takes precedence over `policies.default_retry`.

The two fields inherit independently. For example, with workflow defaults of
two retries and a 125 ms delay, a node with `{"max_attempts":1}` still waits
125 ms before its single retry. Omit a field in new DSL to inherit its default;
the runtime also accepts `null` in legacy files. An explicit zero overrides
the default. Local and Bundle explanation JSON
show the effective settings in each node's `retry` object.

If a node does not declare `retry.max_attempts`, the executor falls back to:

```json
{
  "policies": {
    "default_retry": {
      "max_attempts": 0
    }
  }
}
```

Missing, invalid, negative, and boolean retry values are treated as `0`;
legacy `backoff_ms` values above the bound are clamped to `60000`.

To see what actually happened to a saved HTTP action, use the local
[`show --http-results --format text` report](run-detail.md#diagnose-saved-http-results-locally).
It distinguishes a scheduled retry from a started attempt and can show an
earlier failure even when the final attempt succeeded. Neither the retry
policy nor a later success proves how many effects the provider applied.

## Node-visit limit

A transition can lead back to an earlier node, including a connector that
already succeeded. To stop an active segment from looping indefinitely, the
executor allows **the number of distinct workflow nodes plus one** node
visits per drive. The initial drive includes the entry node. A human gate
ends the drive; resuming starts a fresh budget at the chosen successor.
Retries within one connector visit do not consume additional node visits.
This existing limit is not a count of HTTP requests or a lifetime limit on
how many decisions a run may have.

When all visits are used and another node is next, the run stops **before**
starting that visit. It saves one terminal `run_failed` event with
`error_code: "execution_visit_limit"`, the numeric `visit_limit`, and the
next node's ID. It clears the active clocks and preserves earlier node
results. In particular, a successful POST on an earlier visit is not
relabeled as failed or rolled back. Inspect the saved transitions for a
cycle and check provider evidence before considering a new run. A cycle
need not always exhaust the limit: it can exit, stop at another gate, or
fail for a different reason first.

After a decision, [trace the recorded visits and attempts](run-detail.md#trace-one-recorded-decision)
to see the stop. The published terminal audit row uses the saved failure
timestamp, including after repair of a missing audit append. An already
audited decision cannot append another failure by being submitted again.

## Timeout Boundary

`connector.request.timeout_ms` is the built-in HTTP connector request timeout. The
top-level `policies.default_timeout_ms` is a separate active-execution segment
budget: `0` disables it, positive values are bounded to 24 hours, and the
executor checks it before each node and after connector returns. A timeout
fails the run with fixed `error_code: "execution_timeout"` evidence; it never
interrupts an outbound request already in flight. The budget is persisted with
the run and is cleared while a human gate is waiting, so operator review time
does not consume execution budget. It does not cover queueing, downstream
systems after a returned connector call, or local process scheduling.

`policies.workflow_timeout_ms` is an optional global wall-clock deadline for the
whole run. `0` disables it; positive values are bounded to 30 days and start
when the run is created. Unlike `default_timeout_ms`, the global deadline keeps
running while a human gate is waiting and fails closed with fixed
`error_code: "workflow_timeout"` evidence when the operator resumes after the
deadline. The executor checks it before each node, after connector returns, and
after retry backoff. It is persisted in the run's internal execution state and
cleared only at terminal completion, cancellation, or failure. It cannot
forcefully interrupt a provider call already in flight, and it does not provide
background expiry when used as a standalone local executor. The self-hosted
SQLite service adds a bounded deadline sweep on the active scheduler lease:
roughly once per second it atomically expires waiting runs whose deadline has
passed, records the same fixed failure evidence, and reconciles the terminal
audit event. A pending cancellation wins over expiry. The indexed sweep loads
up to 256 candidates per pass, oldest due deadline first, so a backlog can
take several passes. Terminal audit repair has a separate bounded scan.
Neither resumes the workflow nor executes a successor.

Each node may also declare an optional `timeout_ms` active-execution boundary
from `0` to 24 hours. A node timeout starts when that node becomes current and
is checked before node work and after connector returns. Retry backoff belongs
to the same node window, so a slow retry sequence cannot outlive the node's
budget. Human-gate waiting clears the node window; review time is not charged
against it. Expiry fails closed with `error_code: "node_timeout"`, preserves
the failed node evidence, and never follows a successor transition. As with
the other local deadlines, a provider call already in flight is observed only
after it returns; this is a safe-point boundary rather than forceful thread or
socket cancellation.

If a deadline expires during an attempt or its retry backoff, the executor
saves the node result and the terminal `run_failed` event together. The
attempt count includes only requests the executor started. For example, a
provider can receive a POST and return `201` after the node budget expires:
the run fails, no successor starts, and the runtime does not record a
connector finish. Check the provider's operation record before sending the
request again. If cancellation wins the SQLite write first, the run instead
keeps the last committed attempt evidence and ends as cancelled.

To identify the budget from a run ID without reading raw state, use the
[explained event page](run-detail.md#read-earlier-run-events-from-the-service).

The local executor does not yet implement general scheduled recovery. A
configured retry backoff is part of both the active execution segment and,
when declared, the current node window.

## Fallback Transitions

Connector failures normally follow `on_failure`. A `tool_call` can instead
declare an explicit `on_fallback` edge for a controlled alternate path:

- all declared retries run first;
- the failed node result, connector attempt metadata, and `node_failed` event
  remain durable;
- `node_fallback` records the target and the executor continues there;
- no alternate provider call is synthesized and no failed output is erased.

Use a fallback node for a safe notification, manual escalation, or compensating
workflow step. It is not an exactly-once guarantee and it must not be used to
blindly repeat an effect whose provider outcome is unknown.

## Run Events

The executor records policy and recovery visibility in run state:

| Event | Meaning |
| --- | --- |
| `connector_started` | A connector attempt started. Includes `attempt` and `max_attempts`. |
| `connector_failed` | A connector attempt failed. Includes connector metadata, `attempt`, `max_attempts`, and `error`. |
| `node_retrying` | A failed connector node will be retried. Includes `attempt`, `next_attempt`, `max_attempts`, `backoff_ms`, and `error`. |
| `node_recovered` | A connector node succeeded after at least one failed attempt. Includes final `attempt`, `max_attempts`, and last error. |
| `node_failed` | A connector node failed after exhausting available retry attempts; it may still route through `on_fallback`. |
| `node_fallback` | A failed connector node routed to its explicit `on_fallback` target after retries were exhausted. |
| `run_interrupted` | A replacement service fenced an active execution owned by a lost process. The external outcome is unknown and no automatic retry occurs. |

Node results for connector nodes include:

```json
{
  "status": "completed",
  "attempts": 2,
  "max_attempts": 1,
  "backoff_ms": 250,
  "last_error": "HTTP 503"
}
```

`last_error` is present only when an earlier failed attempt exists.

## Control-Plane Audit

Published runs promote connector and runtime policy events into control-plane audit logs.

Useful filters:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli audit --state-dir /tmp/skill2workflow-control --event-type node_retrying
PYTHONPATH=src python3 -m skill2workflow.cli audit --state-dir /tmp/skill2workflow-control --event-type node_recovered
PYTHONPATH=src python3 -m skill2workflow.cli audit --state-dir /tmp/skill2workflow-control --event-type node_failed
```

The audit events include workflow identity, run id, node id, attempt metadata, and error text when available.
For long-running state directories, add `--limit 100` (the accepted range is
`1` through `1000`) to return only the newest matching events while preserving
chronological order. Filters are applied before the storage-level tail bound;
omitting the flag preserves the complete-list compatibility path.

## Current Limits

The local runtime intentionally does not yet provide:

- background workers
- distributed scheduling
- automatic idempotency enforcement for JSON/local evaluation (SQLite service enforcement is documented in `docs/triggers.md`)
- compensation or rollback handlers
- enterprise credential management
- secret injection or redaction

For local pilots, use deterministic test endpoints and non-sensitive example data. Keep secrets out of Workflow DSL and follow `docs/credential-boundary.md` for allowed placeholder patterns and fixture hygiene checks.
