# Recheck the scheduler lease at background run writers

Deadline sweeps and interrupted-run recovery checked ownership before waiting
for SQLite. A takeover could happen while the old worker waited, and the old
recovery worker could then mark a newly admitted run as interrupted. Recovery
could also release more tickets than its batch limit when the runs were already
waiting or terminal.

Check ownership after acquiring the run and audit writer locks. For periodic
expiry, also check the generation that originally admitted the sweep, even if
the same process has reacquired its lease. Do not advance sweep success or the
repair cursor after detecting loss. A run timeout already committed before
handoff remains durable; a new owner can repair its missing audit evidence.
The separate stores do not provide a distributed transaction. No workflow
execution is retried, and no provider effect is recalled by lease loss.

Apply the recovery bound at the SQLite cursor so interrupted runs and released
tickets use one shared budget. Normal lease loss during activation returns the
instance to standby; genuine storage failures still fail closed. No Workflow
DSL, service route, response, or persisted schema changes are required.

Acceptance uses real SQLite writer waits during foreign-owner and same-process
takeover, recovery of missing audit evidence, bounded waiting-ticket releases,
and a second lease acquisition after loss during startup or heartbeat recovery.
The isolated installed-package gate includes these cases. Before the fixes,
lock contention let the obsolete writer proceed, five waiting tickets bypassed
a two-item batch limit, and lease loss either aborted startup or permanently
disabled a running standby.

Supervised full discovery passed 2,294 tests, including installed-wheel
qualification, with no failures, errors, skips, or timeout under the unchanged
240-second limit. Python 3.9.6 passed 16 scheduler and operator lease cases;
five repetitions of the new scheduler suite passed 25 cases. Documentation
navigation and whitespace checks passed. The local full-suite summary is
`/tmp/skill2workflow-scheduler-run-write-lease-full-20261112/summary.json`.
No remote CI run, release, or project maturity change is claimed.
