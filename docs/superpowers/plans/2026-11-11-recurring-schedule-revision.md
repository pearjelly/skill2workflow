# Prevent stale recurring schedule edits at an unchanged cursor

Two real SQLite PATCH operations using the same observed `next_run_at` both
reported success. The second interval change overwrote the first, even though
the cursor never moved. A dispatch cursor alone cannot guard operator edits.

Read one redacted schedule and its cursor and opaque configuration revision
from the same SQLite snapshot. An authenticated GET and the installed
`service-recurring-schedule-get` command expose no trigger input or key prefix.
Compare the optional expected revision in the same writer transaction as the
existing cursor and mutation. Rotate it on actual changes, including
private-input-only changes, enablement, and prefix repair; preserve it on
no-ops and scheduler progress. Reject stale guarded writes without downgrade.

Keep existing mutation bodies and responses, inventory, Workflow DSL,
dispatch records and the SQLite layout version compatible. Backfill revisions
once on a writable open, and preserve them in validated backups. Mixed-version
scheduler writers are not supported. A missing projection for a known schedule
is an unavailable edit state, not an assertion that the schedule is missing.

Acceptance exercises two simultaneous writes with the same guards, rollback
after a definition write but before revision publication, successful dispatch
with stable revision and advanced cursor, an ABA configuration change, strict
authenticated read/write and non-disclosure, older-service refusal without
fallback, and backup/restore. The installed-wheel drill runs the same suite.
This loop adds no runtime dependencies and does not change maturity or release
status.

The focused suites passed all 360 tests, including service client, CLI,
backup, telemetry and docs checks. Python 3.9.6 passed 46 schedule tests.
Supervised full discovery passed all 2,256 tests, including installed
Quickstart and wheel qualification, with no failures, errors, skips,
diagnostic capture errors or timeout under the unchanged 240-second deadline.
The private summary is
`/tmp/skill2workflow-recurring-schedule-revision-full-20261111/summary.json`.
Documentation navigation and whitespace checks passed. This is local evidence;
no new remote CI run or release is claimed.
