# Run Audit Consistency

Loop 75 adds a bounded diagnostic for the split between durable run state and
the control-plane audit database. A run is persisted in `runs.sqlite3`, while
its operator evidence is persisted in `control.sqlite3`; a process can stop
between those transactions. The diagnostic compares the event projection
expected from each run state with the audit events actually present.

Run it against the private service state directory:

```bash
skill2workflow audit-consistency \
  --state-dir /var/lib/skill2workflow \
  --storage sqlite
```

To inspect one run:

```bash
skill2workflow audit-consistency \
  --state-dir /var/lib/skill2workflow \
  --storage sqlite \
  --run-id run_...
```

The command prints the `skill2workflow-run-audit-report-0.1.0` contract from
[`schemas/run-audit-report-0.1.0.schema.json`](reference.md#standalone-json-schemas "run-audit-report-0.1.0.schema.json").
It is bounded to 256 runs and 64 event-type counters per run. Global inspection
counts the durable run rows/files and reads only the newest 256 summaries; it
does not load the complete run history into memory. A `--run-id` inspection
reads that one run directly instead of scanning the run collection. It reports
only run identifiers, workflow identity, status, and event counts; it never
prints workflow instructions, trigger input, connector output, credentials, or
raw errors. When more than 256 runs exist, the top-level status is `attention`
and `summary.truncated` is true; use `--run-id` to inspect a specific run.

`missing` means the durable run state implies an audit projection that is not
present. `duplicate` means an expected event type appears more often than the
projection permits. `unexpected` means the audit contains an event type that
cannot be derived from the current run state. An `attention` result is an
operator signal, not permission to replay the workflow or a connector.

The current `waiting` and `interrupted` states are each represented by their
durable lifecycle event (`human_gate_waiting` or `run_interrupted`); the report
does not count the status field a second time. The terminal projection can be
present while earlier expected audit events are missing. For example, a crash
after the provider receives an HTTP request but before its response is saved
can leave `run_started` and connector audit events missing even after takeover
records `run_interrupted`. The scan reports `attention` in that case; it
remains read-only and does not infer provider outcomes.

In current SQLite workspaces and on PostgreSQL, a published run checkpoint and
its audit events commit together. Each diagnostic request compares run and audit
rows in one transaction snapshot. Separate page requests can observe later commits.
Historical split SQLite workspaces retain independent run and control databases.
After an interruption, inspect the evidence in both files before closing the incident.

## Scan a stopped restored copy

To check a [restored SQLite workspace](backup-restore.md#restore) before
starting the service or mounting credentials, use the bounded offline scan:

```bash
skill2workflow audit-consistency --scan --storage sqlite \
  --state-dir /var/lib/skill2workflow-restored
```

This mode requires an existing current-layout directory with all three SQLite
databases. It opens them read-only, does not initialize or repair state, does
not acquire a lease, and uses no network or credentials. It refuses an active
scheduler lease. The run and audit connections each hold a read snapshot; an
observed database commit or path replacement during the invocation invalidates
the result, including its continuation cursor. Keep the service and all
mutating commands stopped, and keep the directory stable. These checks are
not a writer lock or protection against hostile filesystem changes. SQLite
may use its usual WAL coordination sidecars; the scan makes no database writes.

The command uses the same [scan report and exit codes](api-reference.md#remote-audit-consistency--scan-a-bounded-range-automatically)
as remote scanning. If the page budget is exhausted, resume with `--cursor`
against the same unchanged copy and retain the earlier reports. A refusal
because the state changed produces no report; restart from the beginning on a
stable copy. A clean scan compares retained run and audit projections; it does
not replace backup verification or prove an external operation succeeded.

## Evidence

```bash
PYTHONPATH=src python3 -m unittest \
  tests.test_control_plane.ControlPlaneTests.test_published_run_audit_batch_is_all_or_nothing \
  tests.test_control_plane.ControlPlaneTests.test_run_audit_consistency_report_detects_missing_and_duplicate_events \
  tests.test_control_plane.ControlPlaneTests.test_run_audit_consistency_report_is_clean_for_waiting_and_resumed_run \
  tests.test_cli.CliTests.test_audit_consistency_command_reports_run_evidence_without_values \
  -v
```
