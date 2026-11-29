# Repair an unusable recurring key prefix without resending input

Legacy prefixes remain readable, but the previous remote repair required a
full definition replacement. The redacted inventory intentionally does not
contain the input or prefix; reconstructing the definition risks losing private
input or changing unrelated settings. Add the mutually exclusive
`repair_key_prefix` body to the existing authenticated PATCH route and command.

Validate the new prefix before sending and again in the service. In one SQLite
write transaction, compare the observed `next_run_at` and check the current
prefix: same valid value is a no-op; another valid value is a conflict; only
an unusable value is replaced. This guards concurrent repairs even if the
cursor is unchanged. Preserve input, workflow, enablement and all progress.
Keep the redacted PATCH response and audit event, and never downgrade to PUT.
The claim-time fingerprint fence prevents an older claimed occurrence from
starting with the repaired key. Intentional rotation is still a full update.

The tests reproduce the missing narrow repair mode before implementation and
exercise real authenticated PATCH, two concurrent replacements, stale cursor,
strict request shape, value-free refusal, idempotent retry and unchanged input
through the next actual dispatch. Installed qualification includes the suite.

The focused source suite passed 161 cases; Python 3.9.6 passed 19 schedule-key
and dispatch-recovery cases including the final audit and stale-cursor checks.
Documentation navigation and whitespace checks passed.

Final supervised discovery passed all 2,249 tests, including installed
Quickstart and its wheel gate, without failures, errors, skips, capture
errors or timeouts. The private summary is
`/tmp/skill2workflow-schedule-key-prefix-repair-full-20261111/summary.json`.
This is local verification, not a new remote CI or release verdict.
