# Fence delayed service approval across lease takeover

An authenticated approval checked readiness before reading its body, but
could claim and write the run after losing the scheduler lease. Real HTTP
fixtures reproduced this after body delay, after waiting for the run writer,
after recovery by the same process, and during a connector segment.

Bind each request to its original recovery generation and use a
request-scoped execution guard. Run the guard after taking the SQLite run
writer lock when claiming the ticket or saving execution state, and check
again before admitting new connector attempts. Preserve the waiting snapshot
compare-and-swap and graceful drain of an already admitted decision that
still holds the lease. A detected loss uses the existing fixed not-ready
response, including when the successor has already fenced the run ticket.
Do not downgrade it to an ordinary waiting-gate conflict.

The scheduler and run state stay separate: this guards admission and
observed loss, not atomic cross-database publication or exactly-once provider
effects. An admitted request can still take effect, so review after an
unconfirmed outcome. Normal service recovery fences and reconciles the
interrupted ticket; it does not replay a connector. Do not alter cancellation,
trigger, Workflow DSL, auth, or request/response formats.

Acceptance checks both run-claim and first-save lock waits, refusal without
a decision, fresh approval after takeover, same-process recovery, graceful
drain, and an admitted effect with no successor after loss. The installed
package runs the same regression cases.

The first-save takeover drill also exposed an existing readiness failure:
validation classified every active ticket on a waiting run as corruption,
even though takeover already knows how to release an abandoned claim.
Recognize that intermediate ledger state only when the indexed latest
waiting event matches the run's current node. Verify that backup/restore
retains it, refuses conflicting evidence, and does not decide the gate.

Before the change, the real HTTP suite had four failing takeover cases.
Before the ledger adjustment, the first-save takeover could not start
and the backup fixture refused the same recoverable state. The final
focused suites passed 322 tests; Python 3.9.6 passed 18 targeted cases.
Documentation navigation and whitespace checks passed.

Supervised full discovery passed all 2,281 tests, including installed
Quickstart and wheel qualification, without failures, errors, skips,
diagnostic capture errors, or timeout under the unchanged 240-second
deadline. The summary is
`/tmp/skill2workflow-service-approval-lease-full-20261111/summary.json`.
No remote CI, release, or project maturity change is claimed.
