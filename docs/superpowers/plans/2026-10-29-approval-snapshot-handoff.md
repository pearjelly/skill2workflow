# Bind the control-to-executor approval handoff

## Scope

The previous SQLite claim guard compares the executor's loaded snapshot, but
the control plane already loaded a waiting snapshot before handing off. A
different request can reach the next gate during that handoff; a second load
inside the executor must not silently retarget the old control-layer decision.
Carry a defensive copy of the control snapshot through the existing atomic
SQLite claim comparison. Keep existing direct executor calls working when no
snapshot is supplied, reject a supplied snapshot for a different run, and do
not mutate the caller's snapshot.

No new HTTP body/CLI field, client gate token, DSL field, database layout,
response version, implicit retry or provider reconciliation. A fenced service
request retains the existing 409 response. This protects the server request
handoff, not a stale human view whose request begins only after the next gate
is current; ownerless/JSON concurrency guarantees remain unchanged.

## Acceptance and verification

Tests first: hold the executor entry after the control read while another
decision reaches gate two; require no gate-two effects or audit decision, no
state overwrite and a usable later explicit rejection. Repeat through two
actual authenticated HTTP requests on one service/executor. Verify snapshot
copying/run identity and legacy direct-call behavior. The existing whole-class
installed gate must automatically include these new cases without skips.

Run related execution/control/storage/service/ownership tests on primary
Python and actual 3.9, one fresh native installed Quickstart, then full tests
under the original 240-second supervisor without overlapping standalone builds.
Keep failed evidence separate, align docs/changelog/roadmap and run checks.

## Evidence

Private evidence root: `/tmp/skill2workflow-approval-handoff.qZdWxj/`.
The first recorder invocation used a nonexistent temporary parent and ran no
tests; correct that orchestration path without creating/adopting it. The actual
red run records all three new tests failing, zero errors/skips, no capture error
or truncation. Both direct control handoff and real authenticated HTTP requests
silently approve gate two and invoke effect_two/effect_three. The third check
confirms the missing optional snapshot interface before implementation.

Add an optional expected_state keyword to executor resume: absent preserves the
existing direct load, supplied requires the same run ID and is deep-copied.
Pass the control layer's current snapshot through that keyword. The existing
atomic SQLite claim performs the final comparison; no second target load is
used for this control path. All nine focused cases pass (the full eight-method
approval class plus existing installed-membership guard).

The primary interpreter passes 333 related executor/storage/control/
cancellation/interrupted-recovery/service/package cases. Actual CPython 3.9.24
passes 189 related execution/control/storage/package cases, including the full
eight-method approval class. Both compile the affected sources and tests.
Documentation navigation, example secret hygiene and diff checks pass.

Fresh native Quickstart in quickstart/ passes all 22 checks. The original
60-second package supervisor reports return code zero, zero stderr bytes and
no capture error/truncation. Both affected installed runtime modules byte-match
source. The existing whole-class installed gate includes all eight approval
methods dynamically; no case is skipped or replaced with source-only runtime.

The first full discovery in full-test-diagnostics/ terminates without timeout,
but one of 2,084 cases fails: the installed Quickstart journey reports a
nonzero package child. The package's lower-level stderr was not captured and
its TemporaryDirectory was removed. Its cause remains unknown, not inferred
as a deadline, load issue or this approval fix. Preserve the 488-byte failure
log and that failed summary; the earlier native pass does not explain it.

Add three test-first diagnostic-retention regressions; diagnostic-red records
three failures with zero errors/skips/capture errors. The real journey unittest
now opts into the existing child diagnostics and, only after a nonzero result,
copies fixed regular-file summary/stderr sources into a new private temporary
directory before cleanup. Bounds are 8 KiB and 1 MiB; source size/identity/type,
symlink refusal and private modes are checked. Raw package stderr is not included
in the assertion. Capture failure still fails the test; success retains no copy.
Both interpreters pass all 44 related diagnostic/supervision tests. This changes
test evidence retention only, not product code, retry policy or deadlines.

Fresh full discovery in full-test-diagnostics-retained/ terminates with status
zero and timed_out=false under the original 240-second supervisor. All 2,087
tests pass with zero failures/errors/skips/expected failures/unexpected successes,
no capture error/truncation and an empty failure log. No standalone build
overlaps it and no owned test/build/service process remains live. No original
failure evidence is replaced: the initial package nonzero remains unexplained,
not considered fixed or diagnosed by this later pass.

The control-to-executor handoff fix and test-evidence improvement are locally
qualified. No binding exists before the control layer's first state read, and
no browser-observed gate token is introduced. The broad goal remains active,
with Self-hosted Beta maturity unchanged and no commit, remote CI dispatch or
release authorized by this loop.
