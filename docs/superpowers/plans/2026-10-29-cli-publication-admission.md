# CLI source admission before publication state

## Evidence and intended boundary

The preceding metadata loop makes concrete progress with 2,022 passing full
tests and a native 22-check Quickstart. This loop checks failed first-use
publication, not frontend design, a new DSL capability or a maturity advance.

Raw `publish` and `authoring-publish` construct `LocalControlPlane` before
evaluating their source-loader argument. Consequently a missing, malformed,
invalid or tampered input can initialize JSON/SQLite state before refusal.
`bundle-publish` already verifies its input before construction; retain that.

The existing authoring-tamper test checks `state_dir.exists()` only after
TemporaryDirectory has removed its parent. Move its three assertions inside
the live context before changing implementation: the test now fails because
the state directory really exists. Add complete fresh/existing destination
checks for all local publication entrances.

## Test-first evidence

Six new methods cover raw missing/syntax/UTF-8/size/deep/root/metadata/graph
refusals in both storage modes, no publisher construction and existing-state
preservation, authoring package preservation, the existing Bundle verification
guard, successful/idempotent three-path publication without execution, and
final control-plane revalidation after an injected in-memory change.
Their first run records 34 failed assertions. Two deep-input expectations
assume decoder recursion behavior that differs on Python 3.14; fix those test
expectations to accept either existing controlled JSON refusal without changing
decoder limits. The corrected raw-input method still fails all 16 subcases
before implementation; its installed-membership test fails as well (17 total).
The separately corrected old test also fails before implementation. All absence
and preservation assertions execute before temporary-directory cleanup.

## Implementation

Read or verify raw/authoring sources before entering the control action, just
like Bundle verification. A shared private CLI helper validates the loaded DSL
before constructing persistent state, then invokes the unchanged control-plane
publisher. Keep its second validation, checksums, audit, concurrency, immutability
and idempotent retry rules. No source is reopened, normalized or repaired by
this new helper. Raw missing input now uses the same ordinary file-read refusal
as other file commands, replacing the unrelated generic run-not-found message.
Exit codes and successful report shapes are unchanged.

Require the entire new class plus the corrected old authoring-tamper case in
installed qualification. Existing cases and exact-count/no-skip failure gates
remain. All 200 targeted CLI/package/startup/metadata/graph/concurrency tests
pass; actual Python 3.10.19 passes all 49 focused publication/package/startup/
concurrency checks. Python compilation and 3.9 CLI grammar pass; grammar alone
does not establish a real Python 3.9 runtime test. Documentation navigation and
diff checks pass.

Native Quickstart in
`/tmp/skill2workflow-publication-admission.lhgL9F/quickstart/` passes all 22 checks,
including the new full admission class and the corrected old test. Private
package diagnostics report status passed, return code zero, no stderr bytes,
truncation or capture error under the original 60-second package deadline.
The installed CLI byte-matches source. Actual source and installed console
commands both reject public missing/invalid-DSL fixtures with exit status one
and leave both requested SQLite state directories absent. Installed commands
run outside the repository with `PYTHONPATH` removed.

Full discovery passes all 2,028 tests with zero failures, errors, skips,
unexpected successes, truncation or capture errors. The original 240-second
supervisor returns status zero without timeout, and the retained failure log
is empty. Discovery starts only after native qualification finishes, without
another wheel build in parallel. Completed private evidence is
`/tmp/skill2workflow-publication-admission.lhgL9F/full-test-diagnostics/summary.json`.
Final documentation navigation and diff checks pass. Historical failure records
are untouched; this local qualification does not establish remote CI completion
or a release. The scoped admission loop is complete; the broad goal stays active.

## Limits

The guarantee ends after source admission. Initialization, encoding, path,
registry, conflict or storage errors can still occur later, and this is not a
filesystem transaction or general rollback. The injected late-change test
intentionally initializes state but proves the inner publisher still refuses
invalid DSL with no artifact, record, run or audit. Direct control-plane
construction and remote publication are unchanged. No new reader limit, file
kind policy, descriptor identity guarantee, runtime dependency or release is
introduced. The broad open-source product goal remains active.
