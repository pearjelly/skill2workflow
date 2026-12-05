# Recover safe schedule edits without replay

A guarded full update had an outcome receipt, but the preferred safe patch
and the enable/disable commands did not. An operator could not opt into
recovery on those paths; using full replacement just to obtain a receipt
would require unnecessary access to the trigger definition.

Allow the same fresh operation ID on ordinary patches, prefix-only repairs
and enable/disable. Require both the dispatch cursor and the configuration
revision. All four edit paths, including full replacement, share a writer
transaction for lease checks, operation-ID conflicts, definition changes,
revision rotation and receipts. The successful no-op path records evidence
without rotating the revision. Do not expand edit permissions or return
trigger values or prefixes.

Use the original receipt command, schema, retention window and read-only
route. Keep legacy mutation response contracts and old request bodies.
Creation and retirement retain their separate idempotent retry mechanisms;
this does not alter Workflow DSL, audit recovery or provider execution.

Acceptance exercises real CLI PATCH, repair and enable/disable through
post-commit audit failures, then looks up their original outcome. Check
cross-command operation-ID reuse, missing guards, durable no-op receipts,
private input preservation, and refusal without a receipt after lease loss
while waiting for SQLite. The existing installed suite runs the new cases.

The focused source suites passed 434 tests, and Python 3.9.6 passed all
19 targeted schedule tests. Supervised full discovery passed all 2,268
tests, including installed Quickstart and wheel qualification, without
failures, errors, skips, diagnostic capture errors, or a timeout under
the unchanged 240-second deadline. The private summary is
`/tmp/skill2workflow-schedule-edit-receipts-full-20261111/summary.json`.
Documentation navigation and whitespace checks passed. No remote CI,
release, or project maturity change is claimed.
