# Use transaction-time scheduler admission

Sampling wall time before waiting for the scheduler SQLite writer let a late
heartbeat renew an expired lease. Acquisition could also miss an owner that
expired during the wait. A dispatch batch could consume due occurrences before
discovering lease loss, reacquisition, or shutdown. During takeover, the stale
claim scan could leave a record permanently `claimed` when its individual
expiry was later than the former owner's lease.

Sample live lease time after the writer lock for acquisition, renewal, due-work
claims and claim recovery. Check ownership before committing new claims and
recovery writes. The service also binds the claim transaction to the same
recovery generation and shutdown gate as admission. A refusal rolls back the
dispatch ledger, exact trigger binding, and schedule cursor together.
A second regression pauses a renewal just before commit while another worker
observes the previous expiry and retires its generation. The next heartbeat
must recover and publish a fresh generation even though the committed lease
row is current again; it must not indefinitely renew an inactive generation.

Recover prior `claimed` records before a newly acquired service or manual
lease starts dispatching, regardless of their individual expiry. Retain their
dispatch identity and exact run lookup; no provider action is replayed. Keep
the existing service batch limit and explicit historical-epoch hooks. No DSL,
service API, CLI output, or SQLite schema changes are required.

Acceptance uses a real SQLite lock and a controlled clock; before the fix six
lock-wait scenarios and both abandoned-claim cases failed. Regression coverage
also proves that a still-current batch uses a fresh claim time and that expiry
after writes but before commit rolls back all three stored changes. The
installed qualification gate runs the same tests.

Final supervised discovery passed 2,302 tests, including installed-wheel
qualification, with no failures, errors, skips, or timeout under the existing
240-second limit. Python 3.9.6 passed 51 scheduler, local approval, and recurring
schedule cases. Ten repetitions of the new suite passed 80 cases. Documentation
navigation and whitespace checks passed. The local diagnostic summary is
`/tmp/skill2workflow-scheduler-transaction-clock-final-20261112/summary.json`.
This does not claim a new remote CI run, release, or change in project maturity.
