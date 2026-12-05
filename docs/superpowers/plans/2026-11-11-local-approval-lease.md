# Lease-own a guarded offline SQLite decision

Quickstart and local approval review generate SQLite resume commands with an
observed waiting-event sequence. On the ownerless local path, that check was
not an atomic execution claim. Two real CLI invocations that observed the
same gate both executed its next connector. A guarded local invocation
also executed while a running service held the shared scheduler lease.

For SQLite CLI decisions with the observed-sequence flag, require existing
state, acquire and renew the service's SQLite lease, and use the existing
atomic execution ticket for the exact reviewed state. Do not construct the
control plane or read credentials if another operation holds the lease.
Guard saves and new connector attempts while the ticket is active. Refuse
observed loss without reporting success; inspect run, audit and provider
evidence before retrying. Release only the original owner's lease.

Keep legacy CLI calls without the flag, JSON, direct ownerless Python calls,
Workflow DSL, Quickstart output and existing service behavior unchanged.
No schedule is dispatched and no abandoned work is automatically resumed.
Normal service takeover can recover an interrupted ticket after the local
lease is released or expires. This does not fence a request already sent
to an external provider or claim distributed or exactly-once execution.

Acceptance covers the duplicate effect, active-service refusal before
credentials, missing state with no initialization, and durable lease
replacement while a connector is active. The last case must not admit its
successor or release the replacement lease. Run the same tests against the
installed package along with the guarded Quickstart approval/rejection flow.

Before the fix, all four new cases failed: two effects occurred for one
reviewed gate, the live-service case executed, a successor ran after the
simulated replacement, and a missing state path was created. After the fix,
205 focused checks and 27 targeted Python 3.9.6 checks passed. An independent
two-process Quickstart drill confirmed that the first command completed
while a competing command returned one without a decision.

The first supervised discovery finished all 2,277 tests with one failure in
the Quickstart documentation assertion and no errors or skips. The note on
legacy ownerless commands was restored; all nine Quickstart documentation
tests and the navigation and whitespace checks passed. The original report
remains at `/tmp/skill2workflow-local-approval-lease-full-20261111/summary.json`.

Final supervised discovery passed all 2,277 tests, including installed
Quickstart and wheel qualification, with no failures, errors, skips,
diagnostic capture errors, or timeout under the unchanged 240-second budget.
The final summary is
`/tmp/skill2workflow-local-approval-lease-final-20261111/summary.json`.
Documentation navigation and whitespace checks passed. No remote CI,
release, or maturity change is claimed.
