# State Upgrade And Migration

New SQLite workspaces store workflow revisions, run checkpoints, audit events, trigger receipts, and schedules in `state.sqlite3`. The owner-only `state-layout.json` marker identifies this layout as `skill2workflow-sqlite-layout-0.2.0`. Its `service_initialized` flag records that service initialization finished.

The offline upgrade accepts the versioned three-database `0.1.0` layout and the older unversioned layout. It publishes a separate current-layout workspace and keeps a verified backup in the original layout.

## Preflight

Before preflight, stop the service and every mutating CLI process, then inspect the source:

```bash
skill2workflow state-upgrade-plan \
  --state-dir /var/lib/skill2workflow-old
```

From a source checkout, prefix commands with `PYTHONPATH=src python3 -m skill2workflow.cli`.

Preflight is read-only. It validates the layout marker through a descriptor
bound to the same owner-only regular file identity observed by `lstat`, refuses
symbolic-link or replacement races, and limits the marker to 16 KiB before
UTF-8/JSON decoding. It also checks required SQLite `integrity_check` results,
exact required columns, immutable workflow references and checksums, and the
absence of an active scheduler lease when that database exists. It reports
`upgrade_required` for a valid split or unversioned state and `current` for unified state. Missing control/run state, overexposed-marker,
corrupt, oversized, replaced, or future layout state fails closed.

## Upgrade

Choose two paths that must not already exist and that are outside the source directory:

```bash
skill2workflow state-upgrade \
  --state-dir /var/lib/skill2workflow-old \
  --backup-dir /var/backups/skill2workflow/pre-upgrade-2026-08-11 \
  --output-dir /var/lib/skill2workflow-new
```

The command first creates and verifies an owner-only pre-upgrade backup. For
released `v0.1.0` SQLite state that predates durable recurring scheduling, the
backup records `scheduler_database_synthesized: true` and adds an empty
scheduler database to the snapshot without changing the source. The command
then restores the snapshot into private staging and upgrades its derived indexes. It copies the tables into the shipped schema in one transaction, preserves sequence values, checks foreign keys, and verifies the resulting workspace through a second backup. Service leases are cleared in snapshots.

The upgrade also reads one-shot schedule definitions from `schedules/*.json` and the optional
`connectors.json` inventory under the same offline database locks. It validates these documents and
copies their original bytes into owner-only files in the upgraded directory. For a one-shot
schedule linked to a regular file, the upgrade copies the target content into a new regular
file. Later dispatches update that new file and leave the old target untouched. The independently
verifiable `skill2workflow-state-backup-0.1.0` manifest covers databases, the layout marker and registered workflow artifacts.

Only then does it publish the new state with one atomic rename that cannot
replace an existing destination. If another process creates the destination
after preflight, upgrade leaves it intact and reports a conflict. A failure
does not publish upgraded state, preserves the source byte-for-byte, and
retains any successfully created pre-upgrade backup. Both output paths need
the same local filesystem support as
[backup and restore](backup-restore.md#create-and-verify).

## Cutover

1. Keep the old service stopped.
2. Point a copied service configuration at the new absolute `runtime.state_dir`.
3. Mount the authentication token and connector credentials separately; they are not in the backup.
4. Start one new service process.
5. Require `/readyz` to return `200`, then inspect workflow, run, audit, schedule, and dispatch counts.
6. Perform one approved authenticated canary trigger before returning normal traffic.

Do not run old and new binaries concurrently against either directory. Do not copy SQLite files between the two directories after cutover.

## Rollback

Rollback is a directory and binary switch, not a reverse migration:

1. Stop the new service.
2. Preserve the failed new directory for investigation.
3. Start the old binary against the untouched old state directory. If restoring the verified pre-upgrade backup into a fresh directory instead, also restore any one-shot schedule documents and connector inventory from the retained offline source before starting the old binary.
4. Confirm readiness and perform the same canary checks before returning traffic.

Writes accepted after cutover exist only in the new state. Rolling back to the old directory loses those post-cutover writes unless an operator reconciles them separately. For that reason, keep the validation window short and control ingress during cutover.

The current binary intentionally refuses legacy state and any future layout it does not understand. A future layout requires a separately shipped, forward-only migration step and corresponding evidence; operators must never edit `state-layout.json` to bypass compatibility checks. Fresh current markers are written through an atomic, non-overwriting publication path so concurrent first-use processes never parse a partial marker.

## Evidence

Run the real-process drill:

```bash
python3 scripts/state_upgrade_smoke.py \
  --work-dir /tmp/skill2workflow-state-upgrade-loop45
```

The drill starts from the released two-database legacy shape and proves scheduler synthesis, legacy preflight, verified pre-upgrade backup, source immutability, copy-on-write publication, upgraded-service readiness, an authenticated post-upgrade trigger, future layout rejection, and graceful shutdown. Its report contains booleans and counts only.
Give it a new, empty, or previously marked upgrade-smoke directory, never
your real state or backup directory. An earlier unmarked run is left in
place; use a new path. Reruns reset only the drill's own marked directory
and refuse a second concurrent invocation there.

## Deferred Boundaries

Loop 45 does not provide online schema migration, in-place upgrades, automatic service orchestration, downgrade conversion, post-cutover data reconciliation, cross-filesystem atomic rename, multi-node coordination, arbitrary historical layout support, or application-version package management. Bounded telemetry is documented in [`observability.md`](observability.md), and offline terminal-data disposal in [`data-retention.md`](data-retention.md); broader fault injection and sustained operating evidence remain separate Production Baseline work.

## JSON interchange

Stop the service and mutating CLI processes before running either command.
Export a unified SQLite workspace or import a historical directory with
`runs/*.json`, `workflows/index.json`, one-shot schedules and its JSONL audit log.

```bash
skill2workflow state export-json --state-dir /var/lib/skill2workflow --output-dir /private/export
skill2workflow state import-json --state-dir /private/export --output-dir /var/lib/skill2workflow-restored
```

The owner-only export contains workflow documents, run inputs and outputs, relational rows, audit history and receipts in a checksummed JSON-lines file. Local schedules and the connector inventory come from the same sealed offline snapshot as the database. Export requires regular schedule files. The [offline backup with workspace files](backup-restore.md#offline-backup-with-workspace-files) can also materialize a schedule link to a regular file. Protect the export like the source database. Import verifies the checksum, foreign keys, workflow artifacts and audit chain before publishing a fresh directory. Historical JSON audit records receive an integrity chain during import.
