# Find the exact run after a missing trigger receipt

When execution has saved a run but receipt storage fails, receipt-only lookup
correctly cannot confirm a receipt. A time- or workflow-filtered audit page
cannot establish which run belongs to the exact request. Add indexed run
evidence, without interpreting it as an execution receipt or replay permission.

New keyed SQLite requests bind the existing canonical request fingerprint to
their generated run and resolved workflow identity in the same transaction as
initial run state (and owner ticket for service execution). A duplicate binding
rolls back the initial run before any connector executes. Do not backfill old
runs or expose the fingerprint, input, key, source, or full run document.

`service-trigger --find-run` uses the original bounded request on a separate
authenticated read-only route. It returns the existing run's identity and
persisted status, checks that the bound and saved identities agree, and does not
read the current workflow registry, assume an effect succeeded, or retry. The
stored receipt, default trigger and Workflow DSL contracts are unchanged.
Legacy, purged, or unmatched evidence remains unknown. Existing SQLite state
acquires the optional table on open; verified backups preserve it and retained
copies remove the binding with the run.

The loopback service confirms matching recovery after receipt storage fails
and the original alias is retired. The earlier connector-effect fault drill
also finds the original run while observing only one effect. Tests cover wrong
request/version, no full-state or registry read, duplicate-write rollback,
binding/run identity disagreement, current versus historical status, no
legacy backfill, backup/restore and retention. A focused suite passed 157
cases, with 20 trigger/recovery cases passing on Python 3.9.6. Documentation
navigation and whitespace checks passed; wheel qualification runs the new
review suite and the extended connector-effect fault drill.

Final supervised discovery passed all 2,230 cases, including installed
Quickstart and its wheel gate, without failures, errors, skips, capture errors,
or timeouts. The private summary is
`/tmp/skill2workflow-trigger-run-review-full-20261111/summary.json`. This is
local qualification, not a push, remote CI result, or release.
