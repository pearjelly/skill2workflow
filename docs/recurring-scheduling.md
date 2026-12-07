# Durable Recurring Scheduling

Loop 43 adds persistent interval scheduling to the authenticated self-hosted service. The contract is `skill2workflow-schedule-0.2.0`, stored in SQLite and executed by the same published-workflow trigger boundary used by CLI and webhook runs. Workflow DSL remains the execution source of truth.

The service writes each occurrence and its queued job in the same transaction that advances the schedule cursor. The lease holder's worker pool can run independent occurrences concurrently within the configured worker limit. After takeover, jobs still queued can start under the new lease. Jobs that started execution without a confirmed result become `uncertain` for operator review. A manual `schedule-run-due` invocation returns its results synchronously.

## Schedule Contract

Create a JSON document such as:

```json
{
  "schema_version": "skill2workflow-schedule-0.2.0",
  "schedule": {
    "id": "schedule_hourly_report",
    "workflow_id": "workflow_hourly_report",
    "version": "0.1.0",
    "starts_at": "2026-08-11T00:00:00Z",
    "interval_seconds": 3600,
    "missed_run_policy": "latest",
    "enabled": true
  },
  "trigger": {
    "idempotency_key_prefix": "schedule_hourly_report",
    "input": {
      "report": "hourly"
    }
  }
}
```

`starts_at` must contain a timezone. `interval_seconds` accepts 1 through 31,536,000 seconds. `id` and `idempotency_key_prefix` use a constrained safe-character set. New recurring schedules accept an idempotency key prefix of 1–102 ASCII letters, digits, underscores, dots, colons, or hyphens. Omit the prefix to use the schedule ID, subject to the same limit. Each occurrence appends a colon and its UTC timestamp, bringing a 102-character prefix to the 128-byte trigger limit. The published workflow version must already exist in the same SQLite state directory.

Previously stored prefixes remain readable. To correct one, submit the original definition with the new prefix through `service-recurring-schedule-update` and supply the last observed `--expected-next-run-at`. The update preserves dispatch history and the scheduling cursor.


The runtime derives the trigger source as `recurring-schedule:<schedule.id>` and derives one idempotency key per scheduled occurrence. Callers cannot override the source. Trigger input is persisted in run context, so it must not contain secrets. The canonical UTF-8 JSON input object is capped at 1 MiB, matching CLI, webhook, and one-shot schedule triggers; oversized definitions are rejected before persistence.

Configuration validation rejects an unusable prefix before creation or a full
update. `idempotency_key_prefix` accepts **1–102 ASCII bytes**, using only
letters, digits, `_`, `.`, `:`, or `-`. Each generated key appends `:` and a
25-byte UTC timestamp, leaving a 128-byte trigger key. When the prefix is
omitted it defaults to the schedule ID, which must satisfy the same limit;
otherwise supply an explicit valid prefix. An explicit prefix must be a
nonempty string.

Previously stored invalid prefixes remain readable and can be disabled or
retired. They are never rewritten automatically. Enabling one, or applying an
ordinary patch that leaves it enabled, is refused until the prefix is fixed.
An already-active legacy definition can still produce a failed dispatch without
starting a run. Use [prefix-only repair](api-reference.md#remote-schedule-patch--repair-only-an-unusable-key-prefix)
with the observed `next_run_at` and `revision` to preserve input and dispatch
progress without overwriting another configuration edit.
The installed client safely encodes a previously stored non-ASCII schedule
ID for remote maintenance; the repaired key prefix itself must still be ASCII.

Inspect a failed dispatch and its run/audit evidence before taking action; the
scheduler does not automatically replay a failed occurrence. Changing the
prefix changes subsequent idempotency keys, so review the consequences and use
the existing controlled update and recovery procedures. Do not assume an
external effect did or did not occur merely from a failed dispatch.

The public JSON Schema, `recurring-schedule-0.2.0.schema.json`, is available in the [standalone schema export](reference.md#standalone-json-schemas).

### Cron calendars

Use `skill2workflow-schedule-0.3.0` for a calendar definition. Supply `cron` and `timezone` in the `schedule` object, omitting `interval_seconds`. All other author-controlled fields and trigger inputs follow the interval contract. For example, `"cron": "15 9 * * MON-FRI", "timezone": "Asia/Shanghai"` runs at 09:15 local time on weekdays. Each expression has five standard fields. Numeric ranges, lists, steps and English weekday/month abbreviations are supported.

The first occurrence is the first matching instant at or after `starts_at`. The durable cursor and occurrence key use UTC. A local time inside a daylight-saving gap fires at the first valid instant after the gap. A repeated local time in a fall-back fold yields two distinct UTC occurrences. Calendar edits preserve the pending occurrence. The new expression controls subsequent occurrences. Redacted responses include `cron`, `timezone` and an `interval_seconds` value of zero.

`jitter_seconds` sets a stable per-schedule delay of up to 59 seconds. The scheduler hashes the schedule ID to select the delay within this range. The stored UTC cursor includes that delay. Editing the jitter shifts the pending cursor by the change in delay.

`concurrency_policy` defaults to `allow`. With `forbid`, an earlier active run skips the new occurrence. With `replace`, the dispatcher requests cancellation of the earlier runs and admits the replacement once all have reached a terminal state. A cancellation still in progress skips that occurrence. Both guarded policies fence an unresolved earlier claim with unknown effects.

The HTTP service waits for the earlier of the next enabled recurring occurrence and the next durable workflow timer, including retry backoff. The worker loop keeps only the earliest indexed deadline from each source in its wakeup heap. Operator edits wake the local scheduler after commit. SQLite normally checks the indexed recurring deadline during lease renewal and the workflow timer deadline during worker maintenance.

On macOS, a service using a unified WAL database and compatible SQLite can watch its workspace with FSEvents. A filesystem hint waits for the writer to finish. In-process timer updates also signal after commit. The heartbeat checks SQLite’s connection-local `data_version` before refreshing both indexed deadlines. Each renewal samples the same version, which recovers a missed notification. A healthy, idle owner makes no deadline-index queries. A commit from another connection can refresh both deadlines even if a logical timer value stayed the same. The database schema and offline JSON archives keep their existing format.

On Linux with a unified SQLite WAL on local ext4, the service watches an owner-only,
empty `.skill2workflow-timer-notice` file with inotify. A compatible process that
changes a recurring deadline or a workflow timer signals by closing this file after
the database transaction. Services sharing the workspace can then refresh their
deadlines. The file stays in the workspace across service restarts. Older writers,
raw SQL, and writers that exit after commit but before notification are detected
during the next successful scheduler lease renewal, normally one third of the lease
duration. Each renewal performs a SQLite `data_version` read. A quiet trusted owner
reads neither deadline index.

A recovered SQLite owner can also suspend worker job claims and recovery checks
after an indexed read confirms that all jobs are terminal. Each unchanged commit
version keeps this observation valid until the earlier of scheduler lease expiry
and two scheduler renewal periods after the version read. The usual checks
resume at that deadline if confirmations stop. This optimization requires room
for three scheduler renewals within one worker maintenance period. Any queued,
leased or running job keeps the usual claim and recovery path active.

SQLite standbys, split databases and unsupported mounts or platforms use indexed
maintenance. A reported queue overflow, replacement of a watched file, or a failed
macOS writer barrier also restores indexed maintenance. A service restart reconnects
the watcher. A silent missed hint is reconciled at the next successful lease renewal.

PostgreSQL sends workspace notifications when transactions commit changes to either timer index. With psycopg 3.2.4 or later, each committed renewal of the recurring scheduler lease also sends its expiry through the same channel. While that delivery is current, service and worker maintenance continue with zero idle timer-index reads. The worker bounds confirmation by the lease expiry and by ten seconds on its local monotonic clock.

If the listener disconnects or confirmation expires, maintenance resumes both index checks. On reconnect the worker subscribes before reading both deadlines. A fresh lease notification after a delivery gap also prompts a read of both indexes. Older drivers retain the maintenance checks throughout.

The [standalone schema export](reference.md#standalone-json-schemas) includes `recurring-schedule-0.3.0.schema.json`.

## Missed-run Policy

Every schedule declares `missed_run_policy`:

- `latest` advances past all elapsed occurrences and claims only the latest due occurrence. The dispatch record reports how many older occurrences were coalesced.
- `skip` records the whole missed range as `skipped` when more than one occurrence is due. A single exactly-due occurrence still runs normally.

Disabling a schedule is durable. Re-enabling it preserves `next_run_at`, so the selected missed-run policy handles elapsed time explicitly rather than silently resetting the schedule.

## Claim And Recovery Semantics

Dispatch uses claim-before-execute inside a SQLite transaction. The scheduler first writes a unique `(schedule_id, scheduled_for)` dispatch record and advances `next_run_at`; only then does it invoke the workflow. Dispatch records are durable and inspectable with these terminal states:

| Status | Meaning |
| --- | --- |
| `completed` | The trigger returned a durable run and trigger id. |
| `failed` | Invocation raised an error; only the error type is retained. |
| `skipped` | The declared `skip` policy omitted a missed range. |
| `uncertain` | The previous owner did not record a terminal result, or the claimed request could not be admitted safely. |

Each new claim also records a private fingerprint of its exact trigger request
in that transaction. If the workflow ID, requested version/alias, input or
key prefix changes before the request is read for invocation, that claim
stays `uncertain` with `DispatchRequestChanged`; an unreadable request gets
`DispatchRequestUnavailable`. Neither is automatically retried. A later
occurrence can use the edited definition. Interval-only edits do not change
the trigger request. A stable alias is still resolved at trigger admission;
use an exact version when an occurrence must target that version.

After acquiring the scheduler lease and before admitting new work, the service
or manual runner moves previously started and historical unconfirmed claims to
`uncertain`. The service can resume a queued occurrence whose durable job has
not yet started. Recovery of an unconfirmed execution includes
records whose individual claim expiry is later than the former owner's global
lease. They are not retried automatically because the external effect might
already have happened. Inspect workflow and provider evidence before taking a
new manual action.

When the dispatch record lacks a run ID, use
[read-only run lookup](api-reference.md#remote-schedule-dispatch-reviews--find-the-run-behind-a-dispatch).
It does not change the dispatch or substitute for provider evidence.
The [real-process crash drill](interrupted-recovery.md#fault-drill) covers
this recovery path from an in-flight scheduled request through read-only
lookup and an explicit review that does not replay it.

After that inspection, an operator may persist one explicit review without
changing the dispatch status. The review outcome is one of
`effect_confirmed`, `effect_not_observed`, or `no_conclusion`; it is an
operator assertion, not provider reconciliation. The status remains
`uncertain`, a later contradictory conclusion is rejected, and no outcome
authorizes automatic replay. The write uses the observed `completed_at` value
as a compare-and-swap token, so a stale console cannot annotate a different
record.

Stale-claim recovery reads eligible dispatch rows through the SQLite cursor and
updates each claim as it is read. The long-running service takeover applies a
fixed 100-row batch boundary, renews the lease between full batches, and keeps
each write transaction bounded; a large dispatch ledger therefore cannot turn
restart recovery into one unbounded lease-held write or unbounded source read.
The `uncertain` transition never authorizes an automatic retry.

This design suppresses duplicate claims in one SQLite state directory, but it is not exactly-once. A crash can leave execution outcome uncertain, and a downstream system can still accept a duplicate if an operator retries. Use provider-native idempotency for effectful connectors and treat `schedule-dispatches` as the recovery ledger.

## Failed dispatches

`skill2workflow schedule-dispatches --state-dir STATE --dead-letters` lists the newest 100 unacknowledged trigger failures. Use `--schedule-id` and `--limit` to narrow the list. After reviewing a failure, `skill2workflow schedule-dispatches --state-dir STATE --acknowledge DISPATCH_ID` stores the acknowledgement timestamp. The original failure remains visible in the dispatch ledger.

## SQLite Lease And Standby

All SQLite scheduling paths share one global SQLite lease. The active service renews it while dispatching. A second process using the same state directory may run as a standby, but its `GET /readyz` returns HTTP 503 until it owns the lease. After a graceful active shutdown, the standby acquires the released lease and becomes ready. After a crash, takeover waits for lease expiry and marks stale claims `uncertain` before dispatching new work.

A dispatcher acquires the lease before selecting work. The lease coordinates service processes that share one local SQLite filesystem; it is not a distributed lock for network filesystems or multiple independent databases. Do not run `schedule-run-due` concurrently with the service: the command fails if another dispatcher already owns the lease, but see the expiry limitation below.

Live acquisition, renewal, claim recovery, and claiming due work read the lease
clock after acquiring the scheduler database's writer lock. A renewal that
obtains the writer after expiry cannot extend the old lease. Claiming due work
rechecks ownership before committing; a refused transaction leaves the schedule
and dispatch ledger unchanged. The `--now` option still selects which
occurrences are due and does not change the live lease clock.

[Guarded offline SQLite approval](human-approval.md#bind-a-decision-to-an-observed-gate)
uses the same lease. It refuses while an active service or another local
operation owns it, and does not select or dispatch any schedules.

### Remote operator writes during takeover

Remote create, update, patch (including prefix repair), enable/disable,
retirement and uncertain-dispatch review require the ready service. After
obtaining the SQLite writer lock, the service checks that its original
recovery generation still applies and that its lease is still owned and
unexpired. A request that read its body or waited for SQLite during takeover
cannot write from the old service, even if that same process later recovers
and becomes ready again. The refusal is HTTP `503` with
`{"error":"service is not ready"}`, without a scheduler change or a
successful-mutation audit event. Authentication may already have been audited.

During graceful shutdown, a request admitted while ready can finish while
the same lease remains valid; new remote writes are refused. Read-only
schedule inventory and edit-state reads remain available on a standby.
After a refusal, wait for the active service to become ready and re-read
[the edit state](api-reference.md#remote-schedule-update--read-the-revision-before-editing)
or [dispatch evidence](api-reference.md#remote-schedule-dispatch-reviews) before resubmitting.
Other failures can still occur after a commit; a generic `503` or disconnect
does not by itself prove that an edit was not applied.
For a guarded update, patch, prefix repair or enable/disable action, opt in to a
[durable outcome receipt](api-reference.md#remote-schedule-update--recover-an-unconfirmed-update)
before sending the request so you can check it without resubmitting the definition.

This applies to remote operator writes to the scheduler database. It does
not change local authoring commands, define a fence for in-flight provider
requests, or guarantee exactly-once delivery.

### Manual scheduler lease

The manual SQLite `schedule-run-due` lease lasts 60 seconds and is renewed
in the background while its batch runs. The command checks ownership before
and after each one-shot trigger and before admitting each recurring trigger;
renewal errors or observed lease loss stop further admission and cause the
command to fail. Claimed recurring triggers not admitted are marked
`uncertain` when possible. An already admitted trigger can still complete or
cause an external effect, and a one-shot schedule can remain pending after
its trigger completes. Inspect its run and idempotency receipt before retrying.
These checks are not an atomic fence around remote requests: pauses, clock
changes, storage failure, and lease takeover can still overlap with an
in-flight or already admitted request. Do not start the service or another
due-run command until the manual command has actually exited. A batch limit
does not guarantee an individual request finishes before lease expiry.

If `schedule-run-due` acquires the lease but stale-claim recovery raises an
error, it attempts to release its own lease before returning the error. It
does not release a lease already taken over by a different owner. This does not
repair a corrupt claim or replay an uncertain effect; investigate and repair
the underlying problem before retrying. A process crash or failed SQLite lease
release can still require waiting for lease expiry.

The service returns to standby after ordinary lease loss during recovery. If
another worker has already observed expiry and closed admission, a pending
renewal committing does not reopen the old generation; the next heartbeat
runs recovery before admitting work again. A
storage or invalid-state failure still fails closed: an initial startup failure
closes the listener and attempts lease cleanup; a standby that fails recovery
after takeover stays not ready and attempts to release its lease. Inspect the
durable state and provider evidence, repair the underlying issue, and restart
the failed instance; do not replay uncertain work automatically.

When manually draining a large backlog, use `schedule-run-due --max-items N`
with `N` from `1` through `100`. The invocation claims and processes at most
that many schedule records, returns a fixed `window` budget summary, and leaves
the remaining due records for a later invocation. Omitting the option retains
the historical complete-batch behavior.

During graceful service shutdown, the dispatcher closes its admission gate before
the process releases the lease. The gate is checked separately for each
claimed trigger, not just once per batch. A trigger admitted before draining
may still start or finish; none is admitted afterward. Remaining claimed but
unadmitted entries are recorded as `uncertain` with the fixed error type
`DispatchNotAdmitted` and are not replayed automatically. If recording fails or
the process crashes, normal stale-claim recovery still applies. Inspect the
ledger and any provider evidence before manual follow-up.

The service checks the original recovery generation and shutdown admission in
the transaction that claims due work, and checks ownership and recovery for each
claimed trigger. Losing and later reacquiring a lease does not reopen an older
batch; an obsolete batch waiting for the writer cannot advance an occurrence.
Unadmitted claims are conservatively recorded as `uncertain` when possible.
These checks are not atomic with external requests: a previously admitted
request can still start or finish after lease loss and can have provider effects.

The long-running service scheduler admits up to 100 due recurring occurrences
per dispatch batch. Remaining due occurrences stay eligible for the next batch.
The CLI processes the complete due set when `--max-items` is omitted.

## Workflow Deadline Sweep

The active service scheduler also owns a bounded workflow-deadline sweep. About
once per second, it selects waiting runs with a durable
`policies.workflow_timeout_ms` deadline that has elapsed and updates them in the
same SQLite state boundary under `BEGIN IMMEDIATE`. The transition records a
fixed `run_failed` event with `error_code: "workflow_timeout"`, clears the
deadline window, and never resumes the human gate or invokes a successor. A
pending cooperative cancellation wins the race. Audit emission is reconciled
with the same retry-safe missing-event path used by operator actions.

Only the current scheduler lease owner performs the sweep; a standby takes it
over after lease acquisition. Each pass selects up to 256 due runs in deadline
order, with run ID as the tie-breaker. A compact SQLite index excludes runs
without a deadline, future deadlines, and pending cancellations before the
sweep loads complete state. Expiry still rechecks the persisted execution
deadline in the same transaction. A backlog can take several passes; this
cadence is not a per-run expiry latency guarantee.
The poll interval uses monotonic time; eligibility still uses UTC wall time
against the persisted deadline. See [deadline gauges](observability.md#metric-contract)
to distinguish outstanding due work from a sweep that has not completed.

Periodic expiry runs on a separate worker from recurring dispatch and
heartbeat renewal. An outbound connector waiting for a response does not
directly block expiry of an unrelated waiting run. The worker starts new
passes only after lease recovery. It rechecks the admitting recovery generation
and live lease after acquiring each SQLite writer for run changes or audit
repair. Losing ownership stops that pass without recording sweep success.
Shutdown stops new passes, waits for an admitted pass to finish, then releases
the lease. A storage failure still closes scheduler readiness.

A separate page of up to 256 workflow-timeout run IDs lets the same owner
revisit missing audit evidence even while new deadlines expire. Already-audited
runs do not require a complete state read. If ownership changes after a run
commit but before the audit append, the committed timeout stands and the next
owner can repair its missing event from durable state. A restart begins the
repair scan again. The repair adds only missing terminal evidence and
does not rewrite or duplicate an existing terminal event, including an older
event with a different timestamp. This is not a reconstruction of all audit
history. The standalone JSON/SQLite executor still checks deadlines at its own
safe points, but does not run a background sweeper.

## Operator Commands

Add and inspect a recurring schedule using SQLite:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli schedule-add /tmp/hourly.json \
  --state-dir /var/lib/skill2workflow --storage sqlite

# From an authenticated service boundary, use the same recurring definition:
PYTHONPATH=src python3 -m skill2workflow.cli service-recurring-schedule-add \
  /tmp/hourly.json \
  --service-url http://127.0.0.1:8080 \
  --auth-token-file /run/secrets/skill2workflow-ingress-token

PYTHONPATH=src python3 -m skill2workflow.cli schedules \
  --state-dir /var/lib/skill2workflow --storage sqlite

PYTHONPATH=src python3 -m skill2workflow.cli schedules \
  --state-dir /var/lib/skill2workflow --storage sqlite --limit 100

PYTHONPATH=src python3 -m skill2workflow.cli schedule-dispatches \
  --state-dir /var/lib/skill2workflow --storage sqlite \
  --schedule-id schedule_hourly_report

PYTHONPATH=src python3 -m skill2workflow.cli schedule-dispatches \
  --state-dir /var/lib/skill2workflow --storage sqlite \
  --schedule-id schedule_hourly_report --limit 100

# After inspecting an uncertain record, persist the operator's conclusion:
PYTHONPATH=src python3 -m skill2workflow.cli schedule-dispatch-review \
  dispatch_0123456789abcdef \
  --expected-completed-at 2026-08-11T00:01:00+00:00 \
  --outcome effect_not_observed \
  --state-dir /var/lib/skill2workflow --storage sqlite

PYTHONPATH=src python3 -m skill2workflow.cli schedule-dispatch-review-get \
  dispatch_0123456789abcdef \
  --state-dir /var/lib/skill2workflow --storage sqlite
```

Remote operators can update an existing recurring definition through the
authenticated `PUT /api/v1/recurring-schedules/{schedule_id}` route. The
protected `service-recurring-schedule-update` command requires the last
observed `next_run_at` so a concurrent dispatch produces a safe `409`.
Use [`service-recurring-schedule-get`](api-reference.md#remote-schedule-update--read-the-revision-before-editing)
to read that cursor and the configuration revision together. Pass
`--expected-revision` as well to prevent overwriting another edit at the
same cursor. Use a [patch](api-reference.md#remote-schedule-patch) when trigger input should
remain untouched.

Retire a schedule only after disabling it and confirming the latest
`next_run_at`:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli service-recurring-schedule-delete \
  schedule_hourly_report \
  --expected-next-run-at 2026-08-11T01:00:00+00:00 \
  --expected-revision schedrev_0123456789abcdef0123456789abcdef \
  --service-url http://127.0.0.1:8080 \
  --auth-token-file /run/secrets/skill2workflow-ingress-token
```

The protected delete route rejects enabled schedules and active claims,
retains dispatch history, and uses a durable tombstone for safe replay. See
[`remote-schedule-delete.md`](api-reference.md#remote-schedule-delete).

The optional local `--limit` windows accept `1` through `1000`. Bounded
schedule output uses `skill2workflow-local-schedule-list-0.1.0` and omits
trigger inputs; bounded dispatch output uses
`skill2workflow-local-schedule-dispatch-list-0.1.0` and omits lease owner and
claim-expiry fields. Both retain newest records, include aggregate totals and
status counts, and leave the complete-list compatibility path unchanged when
the flag is omitted. Their schemas are
[`local-schedule-list-0.1.0.schema.json`](../schemas/local-schedule-list-0.1.0.schema.json)
and [`local-schedule-dispatch-list-0.1.0.schema.json`](../schemas/local-schedule-dispatch-list-0.1.0.schema.json).

The fixed remote `service-recurring-dispatches` tail remains available for a
quick recent view. For older evidence, use the separate cursor-paged
`service-recurring-dispatch-page` route and contract documented in
[`remote-schedule-dispatch-pages.md`](api-reference.md#remote-schedule-dispatch-pages); its
opaque cursor is source-bounded by SQLite and never exposes trigger input.

The authenticated `POST /api/v1/recurring-schedule-dispatches/{dispatch_id}/review`
route and `service-recurring-dispatch-review` command persist the same explicit
review remotely. Supply the `completed_at` copied from a redacted dispatch
page as `--expected-completed-at`; a stale value returns `409`. Read the
durable projection later with
`GET /api/v1/recurring-schedule-dispatches/{dispatch_id}/review` or
`service-recurring-dispatch-review-get`. The fixed contract is documented in
[`remote-schedule-dispatch-reviews.md`](api-reference.md#remote-schedule-dispatch-reviews).

For SQLite recurring schedules, the bounded inventory reads a transactional
`recurring_schedule_summaries` projection containing only scheduling metadata.
It does not parse complete definitions or trigger input for every historical
schedule. The projection is created and backfilled when an older scheduler
database is opened; complete `list`/`get` and dispatch execution paths retain
their existing full-definition behavior. The authenticated service inventory
route and the local bounded CLI both use this projection.

Pause and resume future dispatch:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli schedule-disable schedule_hourly_report \
  --state-dir /var/lib/skill2workflow --storage sqlite

PYTHONPATH=src python3 -m skill2workflow.cli schedule-enable schedule_hourly_report \
  --state-dir /var/lib/skill2workflow --storage sqlite
```

For deterministic operator testing without the long-running service:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli schedule-run-due \
  --state-dir /var/lib/skill2workflow --storage sqlite \
  --now 2026-08-11T00:00:00Z
```

The legacy `skill2workflow-schedule-0.1.0` format remains a local one-shot JSON schedule for evaluation and compatibility. Each one-shot document is capped at a fixed 2 MiB UTF-8 envelope on save and every read path; an oversized or growing file fails closed before JSON normalization. The long-running service dispatches the durable interval and calendar SQLite contracts.

New recurring definitions, including remote creates, reject an id already
occupied by a one-shot file, even if that file is corrupt or a dangling
symlink. Local one-shot creation likewise rejects an id already present in the
recurring table, even if its definition is corrupt. Existing historical
cross-kind collisions are not migrated, and an identical retry of an existing
recurring definition remains idempotent. SQLite-mode local one-shot adds and
recurring creates through the supported local or remote entry points serialize
their conflict check and write with the shared scheduler database's writer lock.
The lock is held during the file write, so slow or stalled storage can delay
other scheduler writes or cause a lock timeout. This is not an atomic
filesystem/SQLite transaction: a file-write or SQLite commit failure can leave
a partial or complete file despite an error. Inspect it before retrying. Direct
file changes, direct one-shot store writes and JSON-storage writers do not
participate in the lock. Protect the state directory and coordinate those
writers separately.

The remote create path is documented in
[`remote-schedule-create.md`](api-reference.md#remote-schedule-create). It is retry-safe for
an identical definition, rejects a changed existing definition, and returns
only scheduling metadata; it never echoes trigger input.

## Repeatable Evidence

Run the real-process evidence smoke:

```bash
python3 scripts/recurring_scheduler_smoke.py \
  --work-dir /tmp/skill2workflow-recurring-scheduler-loop43
```

The smoke starts and stops real authenticated service processes and proves recurring dispatch, restart recovery, `latest` coalescing, single-owner readiness, standby takeover, stale-claim `uncertain` recovery, and graceful exit. Its output is compact and contains no credentials, workflow inputs, run ids, trigger ids, or lease-owner ids.

## Deferred Boundaries

Loop 43 does not add distributed queues, network-filesystem locking, multi-tenant scheduler isolation, automatic retry of uncertain effects, dispatch retention, or exactly-once execution. Backup/restore, schema migration, bounded observability, and offline terminal-record retention are documented separately; automatic retention scheduling and broader fault-drill evidence remain Production Baseline work.
