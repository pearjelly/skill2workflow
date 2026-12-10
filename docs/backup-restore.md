# Verified Backup And Restore

The `skill2workflow-state-backup-0.1.0` manifest identifies the source layout and hashes each database, the layout marker when present, and the referenced immutable workflow artifacts. Layout `skill2workflow-sqlite-layout-0.2.0` uses one file, `state.sqlite3`. Backups of split `0.1.0` and unversioned workspaces retain their original database files.

## Online snapshot

For a running unified workspace, use the SQLite online backup API through the CLI.

```bash
skill2workflow backup --online --state-dir /var/lib/skill2workflow --output-dir /var/backups/skill2workflow/snapshot
skill2workflow backup-verify --backup-dir /var/backups/skill2workflow/snapshot
```

The snapshot includes committed WAL frames. Its own registry determines which immutable artifacts to copy. Scheduler leases are cleared in the copy before verification. The published database can be read independently of the source WAL and shared-memory files.

## Offline backup with workspace files

For an offline workspace with local one-shot schedules or a connector inventory, include both in the same verified backup.

```bash
skill2workflow state backup --include-workspace-files \
  --state-dir /var/lib/skill2workflow --output-dir /var/backups/skill2workflow/workspace
skill2workflow backup-verify --backup-dir /var/backups/skill2workflow/workspace
```

This option uses the 0.2.0 backup manifest from the [standalone schema export](reference.md#standalone-json-schemas). It records the number of schedule files and whether `connectors.json` existed. An empty connector inventory stays empty when restored. A schedule link to a regular file becomes a separate owner-only file in the backup and the restored workspace. Stop the service and local writers before capturing these files. Use the current verifier and restore command for this format. Both commands also accept existing 0.1.0 backups.

## Before Taking A Backup

Stop the service gracefully and wait for the process to exit. Do not rely on traffic removal alone: the scheduler heartbeat remains a writer while the process is alive.

```bash
kill -TERM <skill2workflow-service-pid>
wait <skill2workflow-service-pid>
```

The default offline backup rejects an unexpired scheduler lease and holds write locks on the source databases while copying them. These locks exclude accidental concurrent CLI writes during the snapshot, but the supported operational contract remains offline: stop the service and do not run mutating CLI commands until backup completion.

Lock connections cannot create a source database, and copy connections
open the source read-only. The backup checks source file identities before
and after opening and copying, and checks the layout before releasing the
locks. An observed disappearance, replacement, or newly appeared legacy
scheduler database aborts creation without publishing a partial backup.
Keep the source directory, database files, and destination's parent stable:
these checks are not an atomic defense against deliberate path replacement.

### Check readiness without a running service

New [Quickstart workspaces](quickstart.md#back-up-before-the-first-decision)
prepare the SQLite runtime tables without a service or scheduler lease, so
their waiting run can be backed up before the first decision. Existing partial
workspaces remain subject to the same missing-database refusal; the readiness
check never creates a replacement database.

After a crash, confirm the original service process has exited and is not
being restarted before inspecting its workspace. A dead process can leave
an unexpired scheduler lease. Check it without starting a replacement:

```bash
skill2workflow backup-readiness --state-dir /var/lib/skill2workflow
```

For an operator-facing summary and next steps, add `--format text`:

```bash
skill2workflow backup-readiness \
  --state-dir /var/lib/skill2workflow --format text
```

`Backup preflight: READY` means no active scheduler lease was observed;
`Backup preflight: BLOCKED` tells you to confirm shutdown, prevent automatic
restart, wait for lease expiry and check again. Never delete or edit a lease
to bypass it. The text gives fixed checked counts and backup/verification
guidance, not paths, workflow identities, business data or lease-owner values.
It is not proof of process exit and not a writer lock or clean run audit.
`No backup was created` applies to either outcome. Legacy state without a
scheduler database is identified as a boundary the backup would synthesize;
the check itself does not create that database. Upgrade a separate copy before
starting the current service on legacy state.

JSON remains the default; `--format json` selects it explicitly. Both formats
use one report and retain the same exit statuses below. Formatting does not
reread state or change the remote service API.

The local command reuses the [backup-readiness report](reference.md#standalone-json-schemas "backup-readiness-0.1.0.schema.json")
and needs no service URL, token, or network access. Exit `0` with `ready`
means the preflight checks passed and no current lease was observed. Exit `1`
with `blocked` and `active_scheduler_lease` means wait for the lease to expire
before retrying the check. Exit `2` means the workspace could not be validated;
it is not a lease-expiry signal. Ctrl+C exits `130`. Only the first two outcomes
emit a JSON report. The command never acquires or removes a lease, creates a
backup, or initializes state; SQLite may use ordinary WAL coordination files.

`ready` is an observation, not proof of process exit, a writer lock, or a clean
run audit. Keep the service and other writers stopped. The `backup` command
rechecks the lease while holding SQLite write locks; verify its output separately.
If you need a snapshot of the abandoned claims before takeover, take the backup
before starting a replacement against the source. Do not delete a lease or edit
the database to make the check pass.

## Create And Verify

The destination must not already exist and must be outside the runtime state directory:

State and backup paths are treated as literal filesystem paths, including
spaces, Unicode and URI-reserved characters such as `?`, `#` and `%` where the
host filesystem permits them. Quote paths in the shell. Read-only SQLite
validation does not interpret those characters as URI parameters or fragments.
Backup verification and inventory open their SQLite databases in read-only
mode, including lease and workflow-registry checks. If a database disappears
between checks, validation fails instead of creating a replacement. This is not
an atomic snapshot of an actively changing backup directory; keep backup sets
protected from concurrent modification while verifying them.

```bash
skill2workflow backup \
  --state-dir /var/lib/skill2workflow \
  --output-dir /var/backups/skill2workflow/2026-08-11
```

Always verify a backup before copying it to long-term storage:

```bash
skill2workflow backup-verify \
  --backup-dir /var/backups/skill2workflow/2026-08-11
```

Inventory verifies each selected backup on its first read. Subsequent inventories reuse that result while every declared file and parent directory retains its identity, permissions, size and change timestamps. Explicit verification and restore always re-read and validate all backup members.

For a read-only view of a backup parent directory, use the bounded inventory
command:

```bash
skill2workflow backup-list \
  --parent-dir /var/backups/skill2workflow \
  --limit 100
```

`backup-list` scans direct child backup directories, retains the newest
`1` through `1000` manifest entries, and verifies only the returned sets. Each
entry reports a fixed integrity status, creation time, layout identity, file
count, workflow-artifact count, and total bytes; it never returns absolute paths,
workflow contents, credentials, or manifest error details. The command
is read-only and does not delete, upload, or rewrite backups. Its contract is
[`schemas/state-backup-list-0.1.0.schema.json`](reference.md#standalone-json-schemas "state-backup-list-0.1.0.schema.json").

Before any manual expiration, produce a read-only retention plan. The policy
requires an explicit UTC cutoff and the minimum number of newest valid backups
to keep:

```json
{
  "schema_version": "skill2workflow-backup-retention-policy-0.1.0",
  "retention": {
    "expire_before": "2026-08-01T00:00:00Z",
    "minimum_keep": 3
  }
}
```

```bash
skill2workflow backup-retention-plan \
  /etc/skill2workflow/backup-retention.json \
  --parent-dir /var/backups/skill2workflow
```

The plan is `ready` only when the bounded inventory is complete. The retention
preflight stops after the first over-budget directory, so an overgrown parent
does not require a full filesystem walk before it fails closed. It marks a
valid set as eligible only when it is strictly older than `expire_before` and
outside the newest `minimum_keep` valid sets. Invalid sets are always
preserved and do not satisfy the minimum. If the parent contains more than the
fixed inventory limit, the plan is `blocked` with `inventory_truncated` and
contains no deletion candidates. The output includes a policy digest, fixed
counts/byte totals, set names, reasons, and no absolute paths or backup
contents. This command never deletes, renames, uploads, or rewrites a backup.
The [standalone schema export](reference.md#standalone-json-schemas) includes
`backup-retention-policy-0.1.0.schema.json` and `backup-retention-plan-0.1.0.schema.json`.

From a source checkout, prefix each command with `PYTHONPATH=src python3 -m skill2workflow.cli`.

Creation stages the backup in a sibling temporary directory and publishes it
with a single atomic rename that cannot replace an existing destination.
If another process creates the destination after the initial check, the
command fails and leaves that entry untouched, even if it is an empty
directory. Failure removes staging and does not publish a partial backup.

Use a local destination filesystem that supports atomic directory rename
without replacement. On Linux this requires `renameat2` with
`RENAME_NOREPLACE` in the host C library, kernel, and destination filesystem;
on macOS the operation uses `renamex_np` with `RENAME_EXCL`. If atomic
publication is unavailable, use a supported host and local destination.
The command does not fall back to an overwriting rename or a copy into the
final path.

The SQLite workflow registry is read through a stable cursor while backup
preflight, creation, and restored-state validation process artifacts. The
runtime does not first materialize every registry row just to copy or verify
the referenced files; the manifest and artifact bytes remain the authoritative
backup boundary.

## Backup Contents

The default 0.1.0 backup contains:

- `control.sqlite3`: published version registry and compact audit events;
- `runs.sqlite3`: durable run state, run events, and the additive cancellation request ledger when present;
- `scheduler.sqlite3`: recurring definitions, compact schedule summaries, and dispatch records;
- the exact `workflows/**/*.json` artifacts referenced by `control.sqlite3`;
- `manifest.json` using `state-backup-manifest-0.1.0.schema.json` from the [standalone schema export](reference.md#standalone-json-schemas).

Each declared file has a byte length and lowercase SHA-256 digest. Verification rejects unknown fields, an unsupported or mismatched state layout marker, duplicate or unsafe paths, undeclared files, missing files, size or digest mismatches, invalid workflow JSON, workflow/control checksum disagreement, missing or incompatible core table columns, a malformed optional `run_cancellations` table, an invalid current SQLite audit chain, and any SQLite `integrity_check` result other than `ok`.

Creation records the digests of workflow artifacts and workspace files as it copies their source bytes, then independently verifies the staged files before publication. Workflow JSON must have unique object keys, and every registry entry referencing the same workflow file must agree on its checksum.

Keep the backup directory sealed: only the manifest, its declared regular
files, and their parent directories belong in it. Verification rejects
unlisted directories, symbolic links, and special files without traversing
unlisted subtrees. Member checksums are computed in bounded chunks from an
opened file whose identity is rechecked after reading.

The UTF-8 manifest has a 16 MiB limit for creation, verification, restore, and
inventory. This limits metadata, not the total database or backup size.
Duplicate object keys, invalid types, and an observed manifest replacement
or change during reading are refused. A selected backup with an invalid
manifest is marked invalid without preventing the rest of the inventory from
being reported. Creation and verification return counts from the manifest they
validated, without rereading the published path for the report.

After restore, Loop 70 performs the same workflow/control checksum check every
time a published artifact is read for inspection, promotion, trigger, or
execution. A restored artifact with a missing or mismatched registry checksum
is rejected rather than executed; see [`published-artifact-integrity.md`](published-artifact-integrity.md).

SQLite backups may also contain the derived deadline and workflow alias
indexes. Older backups without them remain valid; for current-layout state,
the first writable open after restore builds missing indexes from run and
registry state without changing the backup or the state layout version.

Loop 172 also caps artifact publication and every backup/restore artifact read
at 2 MiB through the shared regular-file/no-follow descriptor boundary. An
oversized, replaced, linked, or growing artifact fails before JSON decoding;
see [`published-artifact-read-boundary.md`](published-artifact-read-boundary.md).

Scheduler lease rows are cleared in the snapshot. Durable dispatch claims are preserved; after restore, the scheduler applies its normal stale-claim `uncertain` recovery semantics. A recognized legacy `v0.1.0` source without `scheduler.sqlite3` is still backed up safely: the manifest sets `scheduler_database_synthesized: true` and the snapshot contains a new empty scheduler database while the source remains untouched.

The default 0.1.0 format covers the SQLite state and registered workflow artifacts. Use the [offline workspace file option](#offline-backup-with-workspace-files) to include local one-shot schedules and `connectors.json`. Service configuration, Bearer token files, mounted credential directories, unrelated state files and legacy JSON runtime state remain outside the backup boundary. Back up and restore external secrets through the operator's secret manager, then rotate them according to policy.

## Restore

Verify first, then restore into a path that must not already exist:

```bash
skill2workflow backup-verify \
  --backup-dir /var/backups/skill2workflow/2026-08-11

skill2workflow restore \
  --backup-dir /var/backups/skill2workflow/2026-08-11 \
  --state-dir /var/lib/skill2workflow-restored
```

Restore revalidates the complete backup before creating a staging directory.
While copying, it rechecks each declared file and copies at most its declared
length. It reads one extra byte to detect growth without copying it. Restore
then rechecks the staged size and digest, reruns database integrity and
workflow-reference checks, and publishes with the same atomic no-replacement
rename. A failed restore does not publish a destination or change an entry
created there by another process. These checks do not make a mutable backup
set safe to edit while verification or restore is running.

### Require a clean run audit before publishing

For a cutover that must refuse missing or duplicate run audit evidence, add
the opt-in guard:

```bash
skill2workflow restore --require-clean-run-audit \
  --backup-dir /var/backups/skill2workflow/2026-08-11 \
  --state-dir /var/lib/skill2workflow-restored
```

The guard reads the private staged copy after normal verification and before
its final rename. It compares run and audit event counts in batches of 32,
without the operator scan's page limit. A successful check covers every
retained run; any difference, unavailable projection or detected state change
leaves the destination unpublished. It does not repair evidence or print run
identifiers. This requires current-layout SQLite and existing run projections;
it does not initialize an older copy. The successful restore report is
unchanged. Ctrl+C exits `130`; inspect the destination before retrying in case
publication completed just before the interruption.

Use the ordinary restore into a separate, stopped directory when you need to
investigate a backup with differences. Keep that directory isolated from
traffic. The guard and the offline scan do not establish that external effects
completed and are not permission to replay work.

When present, the additive `run_executions` ledger is preserved and its exact
column layout is validated. This keeps `active`, `released`, and `interrupted`
execution tickets intact across restore and rejects malformed crash-recovery state.
A waiting run can legitimately have an active ticket if its decision was
claimed but not saved. Verification requires the latest durable event to
match that waiting node. After restore, normal takeover releases the ticket
without deciding the gate or replaying work.
For an active ticket on a terminal run left by an older writer, verification
requires the matching terminal event at the run's current node and either an
applied cancellation or a workflow timeout from the deadline sweep. Other
terminal/active combinations still fail closed.

Before starting the restored service, run the [offline audit scan](run-audit-consistency.md#scan-a-stopped-restored-copy)
against the new directory. The backup verifier checks file integrity and the
audit chain, but a valid backup may still contain a run event that was never
written to the separate audit store. Investigate differences or incomplete
coverage before cutover; do not replay work from the scan result.

Point the service configuration at the restored absolute `runtime.state_dir`.
Before startup, keep the copy isolated and [hold automatic recurring dispatch](service.md#hold-automatic-recurring-dispatch-during-a-cutover)
with `runtime.recurring_dispatch_enabled: false`. Keeping traffic off by itself
does not stop due schedules. Mount the approved authentication and credential
files, start one service process, and check `/readyz` and the effective dispatch
mode in authenticated metrics. Keep the original state untouched while reviewing
restored workflow, run, audit, schedule, and dispatch counts. Resume recurring
dispatch by an explicit configuration change and restart only after review.
Use `service-go-live-check --configured-instance --require-recurring-dispatch-held`
to require the running process to confirm the hold instead of inferring it
from the edited configuration.

For a cutover that requires clean run audit evidence, also run the
[configured-instance live audit check](go-live.md#require-complete-run-audit-coverage-after-recovery)
after startup and before opening traffic. It confirms the configured copy and
refuses observed audit gaps, incomplete coverage, or a changing scan. Keep the
staged restore guard for the separate pre-publication boundary.

If the restored manifest reports `skill2workflow-sqlite-layout-legacy-unversioned`, the current service will refuse it. Follow [`upgrade-migration.md`](upgrade-migration.md) to create a verified current-layout copy; do not hand-edit the marker.

### Investigate a backup after an interrupted request

A verified backup can still contain incomplete run audit history after a
process loss. If the clean-audit guard reports differences, leave the cutover
destination unpublished. For investigation, restore to a separate directory,
keep it stopped and isolated from live traffic and production credentials, and
run the offline audit scan. Compare with the original if it is available and
stopped. A valid backup or a ready service is not evidence that a provider did
or did not commit the request.

The snapshot preserves saved request-to-run and dispatch-to-run bindings, as
well as uncertain dispatches and their recorded reviews. Use the existing
[manual trigger lookups](api-reference.md#remote-trigger--find-a-run-when-the-receipt-was-not-saved)
and [scheduled dispatch lookup](api-reference.md#remote-schedule-dispatch-reviews--find-the-run-behind-a-dispatch) on the
authoritative service, or on a deliberately isolated diagnostic instance.
An `interrupted` run still has an unknown external outcome. A missing binding
on an older snapshot may mean the request was recorded after the backup; it
does not authorize resubmitting with the original or a new key. Reconcile with
the provider before deciding on any separately reviewed follow-up.

## Security And Retention

Backup directories are owner-only (`0700`) and all files are owner-only (`0600`). Verification refuses a backup that became readable by group or others.

Although credentials are excluded, run context, workflow definitions, audit metadata, and connector results can contain confidential business data. Store backups outside the application host, encrypt them with an operator-managed mechanism, control access separately from the runtime account, define retention and deletion policy, and test recovery regularly. The runtime does not encrypt, upload, rotate, or delete backup sets.

Do not edit `manifest.json` or any backed-up file. SHA-256 detects accidental or untrusted modification but is not an authenticity signature; protect the whole backup with access controls and authenticated encryption.

## Recovery Drill Evidence

Run the real-process drill:

```bash
python3 scripts/backup_restore_smoke.py \
  --work-dir /tmp/skill2workflow-backup-restore-loop44
```

`backup_restore_smoke.py` verifies the offline and live audit gates, then proves
that a due schedule stays untouched while the restored service is held. A
separate enabled restart dispatches it once without affecting the source. The
drill also checks active-lease rejection, backup verification, point-in-time
restore, manual trigger compatibility, tamper rejection, credential exclusion,
and graceful shutdown. Its output contains booleans and counts only.
Give the drill a new, empty, or previously marked backup-smoke directory.
It refuses a live state directory or other unmarked contents and holds its
workspace lock until the service stops and evidence is written. Use a new
path to keep earlier evidence.
The separate [Linux Docker recovery gate](docker-self-host.md) also verifies
that a waiting approval and its saved trigger receipt survive the cutover,
then exercises guarded continuation on the restored copy only.

## Deferred Boundaries

Deferred backup features include incremental backup, compression, remote upload, encryption, signing, retention automation, scheduled backup jobs, point-in-time WAL recovery, network-filesystem coordination, or multi-node replication. State compatibility is documented in [`upgrade-migration.md`](upgrade-migration.md), bounded telemetry in [`observability.md`](observability.md), and offline terminal-data disposal in [`data-retention.md`](data-retention.md); backup-expiration automation, broader fault drills, and sustained operating evidence remain Production Baseline work.
