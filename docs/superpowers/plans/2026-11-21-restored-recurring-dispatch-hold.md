# Hold recurring dispatch while reviewing a restored service

## Problem and scope

Blocking inbound traffic does not stop a restored service's background
dispatcher. The existing backup drill used a future schedule, so a passing
startup and audit check did not show that an already due schedule could stay
untouched during inspection.

Add the optional boolean `runtime.recurring_dispatch_enabled` to the current
service configuration. Omission remains enabled. A held process does not start
the recurring-dispatch worker or admit new recurring claims. It still renews
its lease, fences abandoned executions, recovers uncertain dispatches, and
processes waiting deadlines. Manual HTTP actions retain their contracts.

This is neither read-only mode nor a global workspace hold. Every potential
standby must load the intended setting. A configuration edit is not hot reload;
resuming requires an explicit enabled restart. No schedule enable flag, cursor,
missed-run policy, Workflow DSL, or existing HTTP response changes.

Expose the effective process setting through the label-free
`skill2workflow_recurring_dispatch_enabled` metric, independently of service
readiness and lease ownership. Preserve the field when validating the systemd
configuration, without rewriting that configuration or changing the host.

## Acceptance and evidence

- Reject non-boolean values; default and explicit true remain compatible.
- A held scheduler stays ready after recovery, retains its lease and deadline
  worker, and never calls recurring dispatch, even on an accidental loop call.
- A held restored service leaves an already due schedule and cursor unchanged,
  makes no dispatch record, and passes its configured-instance audit check.
- A later enabled restart runs that same due occurrence once, advances its
  cursor, and leaves the source workspace's schedule and runs unchanged.
- Manual triggers remain available while held, so operator guidance must still
  require traffic isolation. Crash-copy diagnosis also loads the hold.
- Metrics distinguish the loaded setting from readiness and lease ownership;
  systemd keeps the original held configuration unchanged.

The original November 12 full test run was explicitly interrupted when the
goal was paused. It has no passing result and is not adopted as qualification.
On November 21, the current 209 related service, configuration, backup,
telemetry, systemd, and schema checks pass. The two new regression checks for
systemd propagation and metric independence pass separately. A fresh isolated
109-member wheel passes package qualification; its SHA-256 is
`de01bbd83c283a639b7787ace7b8de57b06c75e0c931aa719e18d504ea91df31`.
Eight focused checks, including both new cases, also pass against that actual
installed wheel, with source-package imports excluded.

Final full discovery passes all 2,460 tests, with zero failures, errors or
skips, an empty failure log, no capture error, and no timeout under the original
240-second supervisor. The private summary is
`/tmp/skill2workflow-dispatch-hold-full-20261121/summary.json`.
Python 3.9.6 passes nine focused cases. Fresh native macOS and Linux runs both
pass all 14 backup/restore checks and all 41 interrupted-recovery checks.
The native reports are under
`/tmp/skill2workflow-dispatch-hold-native-20261121/` and
`/tmp/skill2workflow-dispatch-hold-crash-native-20261121/`; the corresponding
Linux VM workspaces replace `native` with `linux`. Both copies of each drill
exit cleanly, with the crash provider receiving only its original manual and
scheduled attempts and no successor attempt. Documentation navigation and
whitespace checks pass.

This closes the scoped dispatch-hold qualification; the broad project goal
remains active. Interrupted evidence remains independent. No remote CI,
release, or project maturity change is claimed.
