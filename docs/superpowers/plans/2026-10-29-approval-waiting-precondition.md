# Opt-in observed-gate approval precondition

## Scope

Add optional expected_waiting_sequence to authenticated resume requests, the
service client and --expected-waiting-sequence to service-resume. Use the existing
one-based sequence of the durable human_gate_waiting event in service-show's
run-detail events, not a global audit index or node ordinal. Bind the observed
gate to the existing control snapshot and atomic SQLite claim. Accept only
non-boolean integers 1..1,000,000,000; explicit HTTP null is invalid. Omission
retains the exact legacy body and behavior. No UI-only capability, DSL/state
field, new response version, credential permission, automatic retry or provider
exactly-once promise.

The run-detail summary and event tail must be read in one bounded SQLite read
transaction, so the precondition cannot be chosen from mixed gate generations.
Keep the existing event/report schema and read-only projection limits.

## Audit recovery semantics

A latest already-committed decision may repair missing audit once when its
preceding waiting sequence and boolean match the retry; it does not consume a
later gate. A stale/different boolean conflicts before audit repair. A request
explicitly bound to the current gate may repair previous audit and continue
with its own decision under the snapshot claim. Unbound requests keep the
existing repair-only return behavior. Completed projections retain the normal
conflict on a repeated old decision; no arbitrary history reconstruction.

## Acceptance

Tests before storage/control/client/CLI changes: coherent run-detail reads across
a real WAL writer, guarded real service/client/CLI flow, stale and repeat-node
sequence rejection without effects, strict pre-auth-client/pre-run validation,
exact optional serialization and legacy body, value-free CLI refusals, matched
audit recovery versus explicit next-gate decision, fenced handoff, and HTTP null/
type/range refusal. Require the whole new class in isolated wheel qualification.

Verify related source tests and actual Python 3.9, fresh native 22-check installed
Quickstart, then full tests under the unchanged 240-second supervisor without
overlapping standalone builds. Retain any failed package diagnostics privately;
the previous unrecorded package nonzero remains unexplained. Align public guides,
compatibility, contributor command/help, changelog and roadmap. Keep the broad
goal active and Self-hosted Beta maturity unchanged.

## Evidence

Private evidence root: `/tmp/skill2workflow-approval-precondition.hMX7PS/`.
The initial 11-case run (ten new methods plus installed membership) records ten
failures, zero errors/skips/capture errors/truncation. It proves the missing
guard and an actual mixed run-detail read: after a real WAL writer advances to
gate two, the old reader combines gate-one summary with the gate-two event.

Add an explicit bounded read transaction; strict shared ordinal normalization;
the optional control/client/HTTP argument and CLI type; bound current/retry
classification before audit repair; and whole-class installed membership.
The first positive run exposes a new test's substring mistake: refusing zero
still prints the fixed upper range 1000000000. Require the exact fixed error
suffix and absence of quoted/private/long input instead; no product rule is
relaxed. All 500 related primary-runtime and 167 actual Python 3.9 cases pass,
including all ten new methods, legacy contracts and CLI startup boundaries.

Fresh native Quickstart in quickstart/ passes all 22 checks. The original
60-second package supervisor reports return code zero, zero stderr bytes and
no capture error/truncation. All five changed installed runtime modules byte-
match source. The whole ten-method precondition class runs in the installed
exact-count/no-skip gate; no standalone build overlaps full discovery.

The first full run in full-test-diagnostics/ completes 2,097 tests without
timeout/capture error/truncation, but fails two documentation assertions: the
single-JSON-object statement and exact legacy repair-only wording were removed
while documenting the optional field. Restore both true compatibility promises,
qualify the optional field clearly, and strengthen the existing guide test with
the new parameter, ordinal, bounds, coherent-read and no-downgrade semantics.
No functional test fails in that run; its 52,889-byte failure log is preserved.
The earlier unrecorded package nonzero is still not explained by these passes.

The corrected documentation passes all 16 related checks. Clarify that the
internal snapshot handoff alone is not an observation precondition; the opt-in
client field is separate. The guide retains both the single-object admission
rule and the exact legacy repair-only promise.

Final full discovery in full-test-diagnostics-final/ passes all 2,097 tests
under the original 240-second supervisor: exit zero, no timeout, failures,
errors, skips, expected failures, unexpected successes, truncation or capture
error. The failure log is empty. The earlier failed summary/log remain intact;
neither later qualification nor the prior native pass explains an unrelated
historical package nonzero. No test membership or deadline is relaxed.

After the final full run, all five affected runtime modules again byte-match
the qualified installed package. Documentation navigation, example secret
hygiene and whitespace checks pass. No owned test/build process remains live.
No remote CI dispatch, commit, release or maturity promotion is performed.
The optional service/client/CLI boundary is qualified; current web-console and
local UI-proxy decisions still use the documented legacy contract. Adoption
there requires its own compatibility, stale-view and real interaction checks.
The broad goal stays active.
