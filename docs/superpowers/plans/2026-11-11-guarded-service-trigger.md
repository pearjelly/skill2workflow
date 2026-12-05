# Use the checked input for an exact-version service trigger

The documented remote check and trigger were separate commands. They could
read different bytes from the same file, and a workflow artifact retained
its publication-time status even after the registry deprecated the version.
A regression reproduced the incorrect status before the fix.

Add opt-in `service-trigger --require-ready-input`. Freeze and size-check
the complete trigger envelope first, then request the existing detailed
preflight for the exact version. Submit those same frozen input values only
after a coherent, ready, published report. Reject missing or unsupported
preflight instead of falling back; a guarded receipt must match the exact
version. Keep the existing webhook, success envelope, idempotency, aliases
in the unguarded command, and Workflow DSL unchanged. Preflight reports
registry status without changing the artifact or the meaning of input
readiness.

The loopback service tests show that an invalid HTTP mapping creates no run,
audit event, or idempotency claim; changing the file after preflight does
not change the submitted input; and a retry with the same request returns
the same run. Alias and deprecated-version refusal, deprecation between
the two requests, a too-large envelope, older or inconsistent preflight,
and a wrong-version receipt also have coverage.

This is a client opt-in check, not a dry run, approval, or distributed
transaction. A passing check can start the run and does not guarantee
connector policy, provider availability, or the business outcome. An
ambiguous receipt after submission still requires the ordinary recovery
and idempotency workflow.

The focused source suite passed 223 tests, Python 3.9 passed the six new
cases, and Linux passed 87 client and trigger tests. Installed-wheel
qualification includes the new class. Documentation navigation and
whitespace checks passed.

The first full discovery ran 2,214 tests and recorded one failure: the
installed Quickstart package child reached the existing 60-second deadline.
The retained diagnostic has status `timed_out` with no stderr or exit code;
it does not identify a failing qualification case. The private full report
is `/tmp/skill2workflow-guarded-service-trigger-full-20261111/summary.json`.
No deadline or qualification case was relaxed.

A standalone Quickstart under the same deadline also recorded a package
timeout. Separate diagnostic timing completed the package successfully in
52.76 seconds; it measured 13.80 seconds across four sequential, independent
authoring checks (compile recovery, versioned Skills, draft input UI, and
preflight input boundaries). The timing is not the result of either timed-out
run and does not identify their exact cause. These four checks now share a
three-worker batch that drains every admitted check before returning success
or failure. All use isolated fixtures and read the installed assets; the
static exclusion check, which writes an asset canary, stays outside the batch.
Test membership, subprocess isolation, and the 60-second deadline are intact.

The focused package and trigger suite passed all 45 tests. A fresh standalone
installed Quickstart passed all 22 checks in 48.619 seconds end to end,
including the package gate at the original deadline. The two earlier timeouts
remain separate failed attempts.

The first post-batch full discovery ran 2,216 cases and had one failure:
the preflight documentation test expected a direct call to its installed
drill. Quickstart passed in that run. The assertion now checks that the main
qualifier reaches the authoring batch and that the batch includes the drill;
the behavioral package test still checks that the drill is called once.
The original failure is retained in
`/tmp/skill2workflow-guarded-service-trigger-full-confirmed-20261111/summary.json`.

Final full discovery passed all 2,216 tests with zero failures, errors, skips,
or diagnostic-capture errors under the unchanged supervisor. The failure log
is empty. The private result is
`/tmp/skill2workflow-guarded-service-trigger-full-final-20261111/summary.json`.
This is local qualification, not a push, remote CI run, or release.
