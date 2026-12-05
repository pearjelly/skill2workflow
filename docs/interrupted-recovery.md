# Interrupted Run Recovery

Lease-owned approval continuations retain an invocation-local execution ticket.
Finishing an older request for the same run cannot clear a newer thread's
ticket; takeover still fences that newer writer and prevents its successor
nodes from starting. A SQLite resume claim also compares the waiting snapshot
under its existing immediate transaction, refusing an old snapshot after a
different decision reaches another gate. These controls do not undo a provider
effect already sent or make JSON storage concurrent; see
[human decisions](human-approval.md) for conflict and refresh behavior.

Loop 49 makes service-process loss explicit instead of leaving a run permanently
`running`. When a replacement service acquires the persisted scheduler lease, it
marks active executions owned by the lost process as `interrupted`. This status
means **unknown external outcome**: a connector request may have reached its
provider even though skill2workflow did not persist a terminal response.

The runtime deliberately performs no automatic retry, successor transition, or
compensation for an interrupted run. Those actions require provider evidence and
an operator decision.

## Execution ownership and fencing

Every service-owned run attempt has a row in the additive SQLite
`run_executions` ledger:

- `owner_id` is the process-unique owner of the scheduler lease;
- `execution_id` is a unique execution ticket for one initial run or resume;
- `active`, `released`, and `interrupted` are the only ticket states;
- initial run creation includes its ticket, and execution state saves update
  the ticket in the same SQLite transaction.

The HTTP control plane and recurring dispatcher share one owner identity. A run
holds an active execution ticket only while it is executing. Entering `waiting`,
`completed`, `failed`, or `cancelled` releases the ticket. Resuming a waiting run
claims a new ticket before saving the decision. If the lease is lost in
that gap, the run still has the original waiting event and no committed
decision. Startup admits this recoverable pair only when the latest event
matches the waiting node. Takeover releases the abandoned ticket without
interrupting the waiting run or recording an approval. A fresh decision
must still be reviewed and submitted.

Cancellation and deadline expiry of a waiting run now release a claimed but
unsaved approval ticket in the same transaction as the terminal state. For
older state that left the ticket active, recovery recognizes only a matching
durable cancellation or deadline-sweep event; it releases the ticket without
changing the outcome or adding a decision.

Takeover resolves every foreign active ticket before dispatch can resume.
It marks runs that had started executing as interrupted, and leaves verified
waiting or terminal outcomes unchanged. The service processes at most 100
tickets per SQLite transaction, including tickets it only releases, and renews
the scheduler lease between full batches. It checks ownership after taking the
run writer lock, before it can change another owner's run. The ticket
then provides fencing: a delayed write from the old process is rejected and
cannot replace `interrupted` with a stale success or failure snapshot. Owner
identities and ticket values are not copied into run JSON, audit events, metrics,
or the control snapshot.

Acquiring a lease alone does not make a standby ready. An internal completion
barrier keeps readiness false and recurring dispatch inactive until takeover
recovery and audit reconciliation finish. If a different owner takes the
lease during activation, the instance returns to standby and can try takeover
again once the lease is available. This does not retry any workflow execution.

Foreign active-execution rows are read through the SQLite cursor and converted one
at a time. Recovery therefore avoids materializing the full execution ledger or
holding one unbounded lease-held write transaction before fencing runs; the
returned recovered-state list and takeover semantics remain compatible.

After takeover, control-plane audit reconciliation streams the durable
`interrupted` run states and checks each `(run_id, run_interrupted)` projection
with a bounded existence query. The long-running service scans and repairs
those projections in the same fixed 100-row cursor batches, renewing the
scheduler lease between full pages and checking it again after acquiring the
audit writer lock. It does not reload the complete run table
or audit history during service startup, so an old interrupted-run backlog
cannot turn recovery into an unbounded diagnostic read or lease-held repair.

This is not a reconstruction of all control-audit history. A decision or
connector event can be durable in run state even when the corresponding control
audit append did not finish. Missing control-audit rows do not prove that an
approval or provider operation never happened. Inspect the durable run-detail
events and provider evidence before deciding what to do; do not infer a retry
from the missing audit row.

The direct control-plane recovery method retains its complete-batch behavior
for local compatibility. The service path uses the cursor form, and the
cursor is an internal `run_id` continuation only; it is not exposed as a
remote API or an operator-controlled audit filter.

The executor rechecks the ticket before every node and connector attempt and
persists `connector_started` before transport. If takeover occurs between two
nodes, the old owner cannot start the successor. A tiny check-to-send interval
still exists before an external request, which is why machine fencing and
exactly-once delivery remain outside this contract.

Ownerless JSON/SQLite CLI runs are outside the service ownership protocol and are
not reclassified. A `waiting` run has no active execution and is also preserved.

## Takeover and graceful shutdown

The service uses the recurring scheduler lease as its single active-owner boundary.
Recovery runs only after a process successfully acquires that lease. A standby
that is still returning `503` readiness cannot recover or mutate the active
process's runs.

During graceful drain, the HTTP listener waits for in-flight request threads before
the scheduler lease is released. This lets the current connector result reach its
normal durable state and prevents a standby from misclassifying healthy work.
The scheduler also stops admitting deadline sweeps and drains any admitted
sweep before stopping its heartbeat and releasing the lease.
After `SIGKILL`, machine loss, or an unrecoverable process exit, the old lease
expires; the standby acquires it, recovers stale schedule claims, and then marks
foreign active executions `interrupted`.

This is crash detection, not exactly-once execution. There is an unavoidable
interval between sending an external request and durably saving its response.

## Operator workflow

On a running or standby service, start with the redacted history:

```bash
skill2workflow service-run-events "$RUN_ID" --service-url "$SERVICE_URL" \
  --auth-token-file "$TOKEN_FILE" --format text
```

Follow the printed `--before-sequence` back to the connector start if
necessary. A start without a finish does not tell you whether the provider
committed. See [how to read the pages](run-detail.md#read-earlier-run-events-from-the-service).

Inspect affected runs and compact audit evidence:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli control-runs \
  --state-dir /srv/skill2workflow/state --storage sqlite

PYTHONPATH=src python3 -m skill2workflow.cli control-run <run_id> \
  --state-dir /srv/skill2workflow/state --storage sqlite

PYTHONPATH=src python3 -m skill2workflow.cli audit \
  --state-dir /srv/skill2workflow/state --storage sqlite \
  --run-id <run_id> --event-type run_interrupted
```

For each interrupted run:

1. inspect the last node and connector attempt;
2. query the provider using its idempotency key or provider-side operation record;
3. determine whether the side effect committed, failed, or remains unknown;
4. create a separately reviewed follow-up or compensation workflow when needed;
5. do not edit the authoritative run into a guessed success state.

If the original trigger reply was lost, first look up its receipt with the
same original arguments. When the receipt cannot be confirmed, use
[`service-trigger --find-run --format text`](api-reference.md#remote-trigger--find-a-run-when-the-receipt-was-not-saved)
to locate the exact request's saved run. An interrupted run remains an
unknown external outcome. Neither lookup submits a trigger; do not retry
under a new key based on a missing receipt or a found run.

`cancel-run` rejects an already interrupted run. Cancellation cannot retract an
external request whose outcome is unknown.

Prometheus exposes only the fixed aggregate series
`skill2workflow_runs{status="interrupted"}`. The operator snapshot creates a
critical `interrupted_run` attention item. The control audit event contains only
workflow/run identity, type, and timestamp; it contains no owner, ticket, payload,
credential, or provider response.

## Backup and retention

Verified backup/restore preserves and validates the optional `run_executions`
table. Its exact columns are checked so malformed ownership state fails closed.
The copy also preserves saved trigger/dispatch lookup bindings and uncertain
dispatch reviews. See [investigating a backup after an interruption](backup-restore.md#investigate-a-backup-after-an-interrupted-request)
for the difference between a verified backup, a refused cutover and a private
diagnostic copy.

After investigation and the applicable retention period, use policy
`skill2workflow-retention-policy-0.3.0`. It adds `interrupted` to the exact terminal
run set and removes the linked execution ticket, events, audit rows, and run from
the copy-on-write retained state. Policies `0.1.0` and `0.2.0` remain accepted for
compatibility and intentionally do not delete interrupted runs.

## Fault drill

Run the real-process drill:

```bash
python3 scripts/interrupted_recovery_smoke.py \
  --work-dir /tmp/skill2workflow-interrupted-recovery
```

Choose a new or empty dedicated directory outside the repository. Reuse is
allowed only with the exact regular-file
`.skill2workflow-interrupted-recovery-smoke` marker. An owned rerun clears prior
drill outputs, so retain needed evidence separately. Old unmarked directories,
target symlinks, root/home/repository paths and wrong markers are refused before
token/config writes or provider/service startup; old evidence is not adopted.
New/adopted directories use `0700` and marker/lock files `0600` on POSIX. One exclusive local
lease remains held through process teardown and evidence publication. A busy
runner returns `smoke work_dir is already in use` without changing its files;
wait for the owner instead of deleting the lock. Success JSON is printed only
after release is confirmed. Keep the path and trusted parent stable: this is
cooperating-process and accidental-reset protection, not hostile filesystem or
distributed locking. Never point this disposable drill at real service state.

The drill waits for a local synthetic provider to receive one manual and one
scheduled request, then sends `SIGKILL` to the service before either response
is persisted. Before any standby starts, `backup-readiness` and `backup`
both refuse the unexpired lease. Once it expires, a verified backup retains
both `running` executions, their active tickets, and the `claimed` dispatch
without copying the lease. The audit guard refuses this backup for cutover.
A separate synthetic diagnostic copy takes over first: both runs become
`interrupted`, the original dispatch becomes `uncertain`, and the existing
read-only lookups find the original run IDs. The source remains unrecovered
until its own standby starts; the copy does not change the source or send a
provider request.

The drill then starts a standby against the original workspace. Both runs get
one `run_interrupted` event and audit record, their execution tickets are
fenced, unrelated waiting work is preserved, and the aggregate metric reports
both interruptions.
It also exercises the actual CLI: the original reply is unconfirmed,
`--receipt-only` cannot reconstruct a receipt, and `--find-run` locates the
same interrupted run in JSON and text without changing the run or audit
history. As a negative assertion only on the isolated fixture, the drill
checks that resending the original key is refused and creates no second run.
The scheduled dispatch is `uncertain`, with no run ID in its dispatch record.
The read-only dispatch lookup locates the exact `interrupted` run in JSON and
text. An explicit `no_conclusion` review is recorded and audited separately;
it leaves the dispatch uncertain and does not create a run.

The drill stops that standby and verifies a second backup of the recovered
workspace. The clean-audit guard refuses to publish because the crash left
missing audit events in both interrupted runs. The offline scan of a separate
diagnostic restore reports the same differences. The drill also starts this
synthetic loopback copy, checks that the running service uses the copied
workspace, and repeats the read-only lookups. The normal readiness checks
pass but `service-go-live-check --require-clean-run-audit` blocks cutover
because of the two runs with missing audit evidence. Both interrupted runs, the
unconfirmed receipt, the uncertain dispatch and its review, and the waiting
run are preserved. The original workspace and sealed backup are unchanged by
the restore and inspection. Across the whole drill the provider sees one
attempt per original request and zero successor attempts. This is diagnostic
evidence, not permission to start a real unguarded restore with live traffic.

## Explicit boundary

Loop 49 does not provide provider reconciliation adapters, automatic replay,
automatic compensation, distributed worker leasing, machine fencing, connector
idempotency, or exactly-once execution. It turns an ambiguous crash into durable,
observable operator work without silently repeating a possibly committed side
effect.
