# Remote recurring-schedule updates

Loop 155 adds a protected way to change one durable recurring schedule without
opening the service host shell or resetting dispatch progress. The operation is
designed to preserve durable dispatch progress and complements remote creation
and enable/disable actions.

## Read the revision before editing

First read the schedule's configuration revision and dispatch cursor together:

```bash
skill2workflow service-recurring-schedule-get schedule_hourly_report \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token
```

This is an authenticated, read-only `GET /api/v1/recurring-schedules/{schedule_id}`.
It accepts no body or query parameters and returns a
[bounded edit-state report](../schemas/recurring-schedule-edit-state-0.1.0.schema.json)
of at most 16 KiB from one SQLite snapshot, with `Cache-Control: no-store`.
It does not require the scheduler lease, append audit events, or return
trigger input or the key prefix. A missing or retired schedule returns `404`.

Use the returned `revision` as `--expected-revision` and `next_run_at` as
`--expected-next-run-at`. The JSON field is `expected_revision`; it works with
full updates, ordinary patches, prefix repairs, enable/disable and deletion.
The revision changes on an actual configuration change, including changes to
private trigger input; no-ops and ordinary dispatch progress do not rotate it.
It is an opaque value, not a hash of the definition. The cursor separately
guards against dispatch progress moving since the read.

If either value has changed, the request returns `409` without applying the
edit. Re-read both values and review what changed before deciding whether to
resubmit. In particular, retrying a successful guarded configuration change
with the old revision returns `409`; it does not apply the write again.
Deletion keeps its existing tombstone-based no-op retry after retirement.
Older request bodies still work without a revision, but cursor-only requests
do not guard against configuration edits that leave the cursor unchanged.
An older service may refuse the new field; the client never removes it or
retries without the guard.

## Contract

The endpoint requires the service Bearer token, readiness, and one exact
compare-and-swap body with an optional revision:

```text
PUT /api/v1/recurring-schedules/{schedule_id}
```

```json
{
  "schedule": {
    "schema_version": "skill2workflow-schedule-0.2.0",
    "schedule": {
      "id": "schedule_hourly_report",
      "workflow_id": "workflow_hourly_report",
      "version": "1.1.0",
      "starts_at": "2026-08-11T00:00:00Z",
      "interval_seconds": 3600,
      "missed_run_policy": "latest",
      "enabled": true
    },
    "trigger": {
      "idempotency_key_prefix": "schedule_hourly_report",
      "input": {"report": "hourly-v2"}
    }
  },
  "expected_next_run_at": "2026-08-11T01:00:00+00:00",
  "expected_revision": "schedrev_0123456789abcdef0123456789abcdef"
}
```

`expected_next_run_at` must equal the last value observed by the operator. The
SQLite store compares it inside the same `BEGIN IMMEDIATE` transaction used by
dispatcher claims. A stale value returns:

```json
{"error": "recurring schedule update precondition failed"}
```

with HTTP `409`. The update never accepts persisted progress fields from the
request. `next_run_at`, `last_scheduled_for`, `last_run_id`, and
`last_trigger_id` are copied from the durable row, so a successful update
cannot move scheduling backwards or erase dispatch evidence. The request must
include `schedule.enabled` explicitly to avoid accidentally re-enabling a
disabled schedule.

The response is the fixed redacted
[`recurring-schedule-update-0.1.0`](../schemas/recurring-schedule-update-0.1.0.schema.json)
contract. It returns scheduling metadata and `changed`, but never trigger
input, the derived source, or the idempotency-key prefix. A matching request
that leaves the definition unchanged returns `200` with `changed: false`.
With both guards present, an optional `operation_id` enables
[read-only outcome recovery](#recover-an-unconfirmed-update) without changing
this response.

The request is bounded by the shared 1 MiB body/input limit and the response is
capped at 16 KiB. Unknown IDs return a fixed `404`; malformed bodies and
invalid definitions return fixed `400` errors. Authenticated ingress and
value-free definition-update evidence are written to the control-plane audit.
For a legacy invalid key prefix, prefer
[prefix-only repair](remote-schedule-patch.md#repair-only-an-unusable-key-prefix)
when the other fields should remain unchanged. This full update remains the
operation for intentional rotation of an already-usable prefix. Reuse the
original authored input and check existing run evidence before rotating; the
new prefix changes the keys for subsequent occurrences.

## CLI

```bash
skill2workflow service-recurring-schedule-update \
  schedule_hourly_report /path/to/recurring-schedule-v2.json \
  --expected-next-run-at 2026-08-11T01:00:00+00:00 \
  --expected-revision schedrev_0123456789abcdef0123456789abcdef \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token
```

The installed client validates the HTTPS-or-loopback origin, owner-only token
file, redirect policy, request/response bounds, schedule identifier, and the
complete response schema before printing it.

## Recover an unconfirmed update

For an edit that must be verifiable even if the response is lost,
generate a fresh identifier **before** sending it and keep the identifier
with your change record. The service accepts `schedop_` followed by 32
lowercase hexadecimal digits; use 128 random bits and never reuse one
identifier for another update:

```bash
operation_id=$(python3 -c 'import secrets; print("schedop_" + secrets.token_hex(16))')
printf '%s\n' "$operation_id"

skill2workflow service-recurring-schedule-update \
  schedule_hourly_report /path/to/recurring-schedule-v2.json \
  --expected-next-run-at 2026-08-11T01:00:00+00:00 \
  --expected-revision schedrev_0123456789abcdef0123456789abcdef \
  --operation-id "$operation_id" \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token
```

Use the actual guards from the edit-state read. The wire field is
`operation_id`. It requires both `expected_revision` and
`expected_next_run_at` for every supported command: full update,
[safe field patch or prefix repair](remote-schedule-patch.md), and
[enable or disable](remote-schedule-actions.md). Prefer a patch when you
do not intend to replace trigger input. Creation and retirement keep their
existing retry contracts. An older service may reject `operation_id`; the
client does not retry without it.

If the request did not return a trustworthy confirmation, look up the
original identifier without sending the schedule definition or applying it
again:

```bash
skill2workflow service-recurring-schedule-update-receipt "$operation_id" \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token
```

The authenticated `GET /api/v1/recurring-schedule-update-receipts/{operation_id}`
requires an empty request (no body or query) and returns the
[fixed receipt](../schemas/recurring-schedule-update-receipt-0.1.0.schema.json)
with a 4 KiB limit and `Cache-Control: no-store`. It reads no definitions,
adds no audit event, and does not require the scheduler lease. The receipt
records the schedule ID, previous and resulting revisions, `changed`, and a
commit timestamp, never the input, key prefix, or a fingerprint of either.
Check that the schedule and previous revision match the submitted update.

The receipt and update commit together in SQLite. A later edit or retirement
does not change an earlier receipt. The receipt still proves the original
result if the later control-plane audit append or response delivery failed;
it does not repair the audit or describe current settings. A successful no-op
records `changed: false` with the same revision. A second write using an
identifier still in the receipt window returns `409` without changing state,
even if the new request uses a different schedule or edit command.

Only the latest 1,024 receipts are retained across all schedules in the
service. Backups preserve the window they captured. A `404` means no receipt
is available in the current database, not that the update never ran. If
absent, review current state and audit evidence before taking further action;
do not resubmit merely because the receipt is missing.

## Boundary and verification

This is a single-tenant recurring-definition update. It does not delete
schedules, change one-shot schedules, publish workflows, expose trigger
values, or claim exactly-once provider delivery. On first writable open,
existing scheduler databases receive the revision table without changing
schedule definitions or dispatch history. Backup and restore preserve revisions;
re-read the edit state after restoring. Do not mix old and new scheduler
writers against the same database.

```bash
PYTHONPATH=src python3 -m unittest \
  tests.test_recurring_schedule_update_receipt \
  tests.test_recurring_schedule_revision \
  tests.test_recurring_schedules \
  tests.test_service_client \
  tests.test_service \
  tests.test_cli \
  tests.test_telemetry -v
```
