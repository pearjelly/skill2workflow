# Invocation-owned concurrent approvals

## Scope

Qualify and close two related service-execution ownership windows: a delayed
decision must not acquire a released ticket for a newer waiting gate using an
old snapshot, and finishing an earlier invocation must not remove the execution
identity of another thread continuing the same run. Cleanup must cover an
early workflow-timeout return as well as normal completion and exceptions.
The same multi-gate exercise also exposes a blocking audit projection defect:
waiting audit recovery must reuse the durable human-gate waiting timestamp,
not generate a different timestamp on every retry and repair forever. Qualify
ordinary and failed-audit multi-gate advancement in both JSON and SQLite.

Use SQLite's existing immediate claim transaction to compare the expected
waiting snapshot before ticket mutation. Keep per-invocation execution IDs
outside durable state, using stdlib context-local ownership and scoped cleanup.
Preserve workflow schema, database layout, waiting/claim/takeover policy,
existing cancellation/deadline/audit recovery and JSON local-evaluation scope.
Do not retarget an old decision to the next gate or auto-replay an uncertain
provider effect. Map a fenced service decision to the existing 409 conflict
response; no new request field, error body or API version is needed.

## Acceptance

Test before changing executor/storage/service behavior. Deterministically hold
an old decision before claim while another reaches a later gate; require no
second connector call, no stale state overwrite and a usable explicit later
decision. On the same executor, hold the first invocation after its waiting
save while a second enters a connector, finish the old invocation, then take
over execution; require the second writer to remain fenced and no successor
connector call. Verify timeout identity cleanup and an actual authenticated
HTTP conflict response. No sleep-based race guessing or live SaaS access.

Require the complete regression class in isolated wheel qualification. Verify
related execution/storage/cancellation/recovery/control/service tests, actual
Python 3.9 cases, one fresh native installed Quickstart, then full discovery
under the original 240-second supervisor without overlapping a standalone
build. Retain failures separately; update guides, compatibility, changelog,
roadmap evidence and checks without a release or maturity promotion.

## Evidence

Private evidence root: `/tmp/skill2workflow-approval-concurrency.9B8ZnT/`.
The initial red run exposes a missing draft status in the new publication
fixture (two errors); fix the fixture, not the validator. The corrected
red-valid-fixture run has five failures and zero errors. Its shared-request
exercise is initially stopped by the existing control-plane audit-repair
ordering, not yet proof of a fencing failure. Preserve that run separately.
Explicitly exercise the repair handoff and add a normal/failed-audit multi-gate
test for JSON and SQLite. red-multigate records nine failures across six tests,
zero errors/skips/capture errors/truncation: normal later gates stay waiting,
and the stale snapshot makes effect_one execute twice.

Fix the waiting audit projection first, using the durable human_gate_waiting
timestamp instead of a fresh fallback. after-audit-only then passes the
sequential multi-gate cases but retains five failures. The now-reachable shared
request race overwrites interrupted state with completed after takeover; stale
claims still repeat effects. This isolates the two ownership defects rather
than treating the earlier fixture timeout as proof.

Inside the existing SQLite immediate claim transaction, canonicalize and compare
the bounded stored waiting document with the expected snapshot before ticket
mutation. The internal claim protocol gains a required expected_state keyword;
no public request or durable state field changes. A ContextVar holds immutable-
by-convention copied execution-ID maps; token reset wraps all run/resume exits,
including timeout. Map ExecutionFencedError in service resume to its existing
409 body. All six focused checks pass, including installed membership.

The primary interpreter passes 330 related executor/storage/control/cancellation/
interrupted-recovery/service/package cases. Actual CPython 3.9.24 passes 186
related execution/storage/control/package cases, including all new regressions.
Both compile the changed sources and tests. Documentation navigation, example
secret hygiene and diff checks pass.

Fresh native Quickstart in quickstart/ passes all 22 checks. Its package
supervisor retains return code zero, zero stderr bytes and no capture error or
truncation under the original 60-second limit. All four affected installed
runtime modules byte-match source. The complete five-method approval class is
required by the installed exact-count/no-skip gate. No standalone build overlaps
full discovery. The original 240-second full supervisor terminates with status
zero and timed_out=false. full-test-diagnostics/ records 2,076 tests passing,
zero failures/errors/skips/expected failures/unexpected successes, no capture
error or truncation and an empty failure log. All owned package, fixture,
service and full-test processes have terminated. Earlier failed evidence stays
separate and the original limits remain unchanged.

Limits: this protects the server-loaded snapshot through claim, not a stale
human view whose new request begins after a later gate is already current.
No client gate identity, historical audit rewrite, generic missing-runtime-audit
reconstruction, distributed ownership, concurrent JSON guarantee, automatic
provider replay or exactly-once claim is added. Existing diagnostics can still
flag older inconsistent audit projections. This scoped approval lifecycle fix
is complete; project maturity stays Self-hosted Beta and the broad product goal
remains active. No commit, remote CI dispatch, release or Production Baseline
completion is implied by these local results.
