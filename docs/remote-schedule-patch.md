# Remote Recurring-Schedule Patch

The authenticated `PATCH /api/v1/recurring-schedules/{schedule_id}` endpoint
updates only non-sensitive schedule fields while preserving the stored trigger
input and durable dispatch progress. This is the safe remote alternative when
the inventory endpoint intentionally redacts trigger metadata.

For an ordinary field patch, the request body must contain `schedule` and
`expected_next_run_at`, with optional `expected_revision`. Read both
preconditions from the [edit state](remote-schedule-update.md#read-the-revision-before-editing)
to guard against concurrent configuration changes as well as dispatch progress:

```json
{
  "schedule": {
    "workflow_id": "workflow_service_v2",
    "version": "2.0.0",
    "interval_seconds": 120,
    "missed_run_policy": "latest",
    "enabled": true
  },
  "expected_next_run_at": "2026-08-11T00:01:00+00:00",
  "expected_revision": "schedrev_0123456789abcdef0123456789abcdef"
}
```

The safe fields are `workflow_id`, `version`, `starts_at`,
`interval_seconds`, `missed_run_policy`, and `enabled`; `schedule` may contain
only these fields. It must not contain an `id`, `status`, progress fields, or a
`trigger` object. Omitted fields remain unchanged. The path identifier is
authoritative. The server merges the patch inside the same `BEGIN IMMEDIATE`
transaction as the `expected_next_run_at` compare-and-swap check, so a stale
inventory is rejected with `409` and the response
`{ "error": "recurring schedule patch precondition failed" }`.
Legacy schedules with an unusable trigger key may be disabled with an ordinary
patch, but an ordinary patch leaving the schedule enabled returns `400`.

The response is the fixed redacted contract
`skill2workflow-recurring-schedule-patch-0.1.0`, described by
[`schemas/recurring-schedule-patch-0.1.0.schema.json`](../schemas/recurring-schedule-patch-0.1.0.schema.json).
It never includes trigger input, idempotency prefixes, or audit payloads.

For an ordinary patch, the installed CLI accepts a JSON object containing only
the safe schedule fields:

```bash
skill2workflow service-recurring-schedule-patch schedule_service_report patch.json \
  --expected-next-run-at 2026-08-11T00:01:00+00:00 \
  --expected-revision schedrev_0123456789abcdef0123456789abcdef \
  --service-url http://127.0.0.1:8080 \
  --auth-token-file /run/secrets/skill2workflow-ingress-token
```

The operation requires the normal authenticated, ready SQLite service. It
does not require reconstructing a full `PUT` definition, and it does not
claim exactly-once provider execution.
Add a fresh `--operation-id` with both observed guards to
[look up the result without replaying the patch](remote-schedule-update.md#recover-an-unconfirmed-update)
if the response is lost. This does not change the PATCH response or require
trigger input.

## Repair only an unusable key prefix

If a legacy schedule has a bad prefix, use the same command with a patch file
containing only:

```json
{"repair_key_prefix": "report-hourly"}
```

Keep `--expected-next-run-at` and `--expected-revision` set to the observed
values. In this mode the client sends `repair_key_prefix`,
`expected_next_run_at`, and `expected_revision` if supplied in the authenticated
PATCH body. A fresh `operation_id` is optional when both guards are present.
Do not include `schedule`, `trigger`, or any other fields. The
replacement must be a [usable ASCII prefix](recurring-scheduling.md#schedule-contract).
Neither the original prefix nor the trigger input is needed in the request.

The service changes only the unusable prefix. It preserves the stored input,
workflow, enabled state, dispatch history, and progress. The same replacement
with matching preconditions is a no-op with `changed: false`. A stale cursor,
stale revision or a different already-usable prefix returns `409`; concurrent repairs cannot
overwrite each other. An older service can reject the new body and the client
never falls back to a full write. The response and audit remain redacted.
An opted-in receipt also omits both the original and replacement prefix.

Repair does not replay an occurrence. If a claim still holds the old request,
it cannot start with the new prefix; subsequent occurrences use the repaired
definition. Use a reviewed [full update](remote-schedule-update.md) if you
intentionally need to change an already-usable prefix.
