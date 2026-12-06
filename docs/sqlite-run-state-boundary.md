# SQLite Run-State Boundary

The default runtime stores checkpoints, workflow documents, event history
and audit evidence in `state.sqlite3`. The logical run document has an
**8 MiB** (8,388,608 byte) UTF-8 JSON limit. This covers the workflow
definition, trigger context, node results, execution metadata and run events.

## Checkpoints and operator reads

SQLite and PostgreSQL append business events to `run_events`. The same
transaction records the event sequence and changes to private run fields
in `run_checkpoint_changes`. The first revision and every 32nd revision
after it contain a complete set of those fields. A cold read applies at
most 31 changes and joins the event history and the SHA-256-addressed
workflow. Runs using the same workflow share its immutable document.

The run row holds a small revision reference. The run store can replay
any recorded revision and rebuild the current run row, dashboard summary,
timer and deadline projections. Rebuilding a projection executes no
workflow node and emits no new audit event. Opening a writable workspace
restores missing summaries and run references. Upgrading older checkpoints
seeds the first revision after checking the independently stored events.
A historical checkpoint records the state at upgrade time. Revisions
before that baseline are unavailable.

The dashboard reads compact run summaries, node overlays and aggregate
counts. A detail request reads a bounded event tail and audit window for
one selected run. Authenticated detail responses show fixed status and error
indicators. Trigger input, raw provider errors and connector results stay
in the durable run.

For bounded dashboard reads, SQLite keeps an ordered directory of run IDs and
shares up to 64 distinct summary and overlay definitions of at most 16 KiB
each. Run and summary writes maintain the directory in the same transaction.
A window with many distinct definitions or an uncatalogued run reads the
original summaries. Each SQLite connection verifies the requested recent range
against those summaries before reusing it. A schema change or a request that
reaches farther back verifies that window again. Backup verification checks
the entire directory. The response gives each returned node its own mutable
overlay. Removing the last reference to a definition deletes it, including
its stored error text. Offline JSON exchange rebuilds the directory on
import. PostgreSQL serves the same response from its existing projections.

The deadline index records run IDs, deadlines and terminal timeout markers.
A sweep selects due candidates and checks their persisted state before
expiring them. A writable open builds missing projections in a transaction.
Read-only inspection leaves existing data intact. Stop older writers
before upgrading a workspace.

For keyed triggers, the first durable run write records the private binding
between the request and its run before connector execution. Lookup reads the
matching run identity and status. The index travels with the database in
backups. Retention deletes the binding when it deletes its run.
[Trigger lookup](api-reference.md#remote-trigger--find-a-run-when-the-receipt-was-not-saved)

Use `skill2workflow state import-json --state-dir SOURCE --output-dir NEW` to
import a historical JSON workspace. The import preserves its source. Follow
the retention guide to dispose of eligible terminal runs.
[Data retention](data-retention.md)

## Verification

```bash
PYTHONPATH=src python3 -m unittest tests.test_storage tests.test_unified_storage tests.test_dashboard tests.test_local_run_review -v
```
