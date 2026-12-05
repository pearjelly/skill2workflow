# Verify approval evidence against the SQLite event tail

The redacted SQLite view previously selected payloads without their stored
sequence, dropped non-object payloads and inferred ordinals from the summary
count. A missing row could therefore present an incorrect reviewed event
sequence. Before changing storage, two new local/service tests reproduce seven
failures across missing rows, non-object payload, count mismatch and sparse
legacy state. The service test uses an owned authenticated loopback instance.

Read the stored sequence with each bounded tail row in the existing transaction.
Require an integer nonnegative summary count, exactly the expected number of
rows, contiguous one-based positions through the summary count, and object
payloads. Existing local and service failure boundaries produce fixed errors;
do not load full state, modify data, alter schemas or infer a repair. This is a
tail consistency check only, not verification of the complete event history.
Valid SQLite and JSON behavior, the response shape and Workflow DSL stay intact.

## Verification and limits

The focused local/service, storage, WAL and documentation group passes 71
tests. A further same-count but misnumbered-row case passes as well; a missing
row outside the selected 50-event tail remains outside this check. The complete
`LocalRunReviewTests` class is already mandatory in isolated installed-wheel
qualification. The first and final full runs each pass all 2,128 cases; the
final result is retained under
`/tmp/skill2workflow-tail-integrity.Yizds2/full-final/`, with exit zero, no
timeout, failures, errors, skips, expected failures, unexpected successes,
capture error or truncation, and an empty failure log. No independent wheel
build overlapped either run. No product or test edit followed the final run's
start; only documentation closure follows.

The direct test-first failure output belongs to synthetic local fixtures; no
real provider or business data was used. This closes the scoped ordinal-safety
gap, not the broader project goal or a production-maturity decision. Existing
ownerless concurrency, backup epoch and trusted-state limitations remain.
