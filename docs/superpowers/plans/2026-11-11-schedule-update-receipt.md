# Recover an unconfirmed recurring schedule update

The definition and control-plane audit are in separate SQLite databases. A
fault-injected audit append failed after a guarded private-input-only update:
the caller received 503, the same guards could no longer be used, and the
redacted edit state only showed that the revision had changed. The operator
could not establish the outcome of their specific request without host access.

Allow a fresh caller-generated operation identifier on a full guarded PUT.
Store a value-free result atomically with the update and its revision under
the existing lease and guards. Include successful no-ops, reject duplicate
identifiers in the current window, and retain the latest 1,024 receipts in
transaction order across all schedules. Keep the legacy PUT response and
unopted requests unchanged.

Expose one authenticated, read-only, bounded receipt lookup and installed
CLI command. The lookup does not need the lease, audit, or definition and
does not infer that a missing receipt means the update did not happen. The
result proves the original update/no-op, not the current configuration or
completion of the separate audit. Do not expose input, key prefixes,
definition fingerprints, or raw backend errors.

Exercise the failure with a real authenticated service and installed CLI;
verify proof after a later edit and deletion, rollback on receipt failure,
bounded no-op retention, backup/restore, strict refusal and no automatic
replay. No Workflow DSL changes, runtime dependency, or release advancement.

The focused suites passed 350 tests and Python 3.9.6 passed 16 schedule tests.
Supervised full discovery passed all 2,265 tests, including installed
Quickstart and wheel qualification, with no failures, errors, skips,
diagnostic capture errors, or timeout under the existing 240-second deadline.
The private summary is
`/tmp/skill2workflow-schedule-update-receipt-full-20261111/summary.json`.
Documentation navigation, schema JSON syntax, and whitespace checks passed.
This is local verification, not a new remote CI or release verdict.
