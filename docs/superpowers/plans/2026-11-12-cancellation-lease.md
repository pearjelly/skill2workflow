# Preserve cancellation and timeout outcomes across approval and takeover

Authenticated cancellation initially checked readiness before reading the
body, but could commit after takeover or same-process recovery. An approval
ticket claimed while the run was waiting also remained active if cancellation
or the deadline sweep saved a terminal state first. A stale approval could
then write the wrong history or overwrite the timeout. An ownerless SQLite
save could replace committed cancellation evidence with a stale snapshot.

Bind service cancellation to its original recovered lease and recheck after
obtaining the run writer. Save immediate waiting cancellation/timeout and
ticket release atomically. Preserve the committed cancellation snapshot
when an ownerless save arrives late, and do not audit a decision absent from
the newly persisted run segment. Keep cancellation of a running attempt
cooperative and do not recall an external request.

To keep earlier state recoverable, validate a leftover active ticket on a
terminal run only when the latest event matches the run's node and proves an
applied cancellation or a deadline-sweeper workflow timeout. Restore and
takeover release these tickets without changing the terminal state. Other
malformed combinations still fail closed. No new API fields, schemas,
Workflow DSL, trigger behavior or provider replay.

Acceptance uses real HTTP body and run-writer delays, same-process recovery,
graceful drain, an HTTP cancel racing the first approval save, timeout
fencing, exact ownerless history, and verified legacy backup/restore and
negative evidence. The installed package runs the same cases.

The first regression run reproduced six failing scenarios. A separate
fixture reproduced old-format terminal tickets failing backup validation
for both cancellation and timeout. The final focused source suites passed
373 tests, including the real-process cooperative cancellation drill;
14 additional documentation tests and 15 Python 3.9.6 cases passed.
Fault-injected ticket release rolled back the run, ticket, and cancellation
ledger. The documentation navigation and whitespace checks passed.

Supervised full discovery passed all 2,289 tests, including installed
Quickstart and wheel qualification, with no failures, errors, skips,
diagnostic capture errors, or timeout under the unchanged 240-second
deadline. The summary is
`/tmp/skill2workflow-cancellation-lease-full-20261112/summary.json`.
No remote CI, release, or project maturity change is claimed.
