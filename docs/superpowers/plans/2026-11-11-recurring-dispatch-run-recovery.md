# Bind recurring dispatches to their claim-time request

The scheduler claimed an occurrence, advanced its cursor and then read the
schedule again for execution. Deterministic tests reproduced an earlier
occurrence running with newer input, key prefix, or version. Record the exact
request fingerprint and workflow ID with the claim and cursor in one SQLite
transaction. Verify the request snapshot before invoking it. Changed or
unavailable requests stay uncertain without a trigger or automatic retry.
Keep interval-only edits and normal alias resolution unchanged. A batch holds
only the small fingerprints, not copies of each schedule's input.

The private optional projection joins a dispatch to the existing exact
trigger-to-run binding. A separate authenticated, read-only route and CLI
return the bound run's identity and current status without reading the newer
definition, logging a new audit decision, or replaying anything. A missing
binding or run is not proof of no effect. Do not infer older or skipped
bindings. Backup/restore retains the projection; retention removes it with
the dispatch. No Workflow DSL, schedule definition, dispatch list/review, or
support-bundle schema changes.

The fault drill saves two runs: one cannot finish its trigger receipt and
the other cannot finish its scheduler claim. A new real loopback service
recovers the latter as uncertain and finds both original runs after the
schedule is edited. The lookups write no run, dispatch or audit state.
The suite also covers input, prefix and version changes, unchanged request
with a cadence change, claim/locator/cursor rollback, wrong dispatch response,
backup/restore and retention. All 252 focused tests and 45 Python 3.9.6
tests pass. The installed wheel qualifies the new CLI and fault drill.

Final supervised discovery passed all 2,236 tests, including installed
Quickstart and its wheel gate, with zero failures, errors, skips, capture
errors or timeouts. The private report is
`/tmp/skill2workflow-recurring-dispatch-run-recovery-full-20261111/summary.json`.
This is local evidence; no release or remote CI verdict changes.
