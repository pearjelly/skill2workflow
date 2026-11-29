# Private Quickstart Package Diagnostics

## Evidence and scope

The previous local full suite and native Quickstart now pass, but the earlier
package-child nonzero exit remains unexplained: its stderr was deliberately
discarded and its temporary workspace removed. Timing evidence did not prove
that failure's cause. Make a future reproduction diagnosable without weakening
the qualification gate or exposing child output in a public result.

Add an explicit `--package-diagnostics` option to the local Quickstart evidence
drill, not the product `quickstart` command. Default stderr disposal, result
schema and all 22 checks stay unchanged. Under the existing outer workspace
lease, create a fresh owner-only `package-diagnostics/` directory, retaining at
most 1 MiB of raw stderr plus a fixed-field summary. Raw bytes may contain
private values and are not redacted or suitable for automatic artifact upload.
Do not echo their raw contents, child command arguments, private values or
exception details into stdout, stderr or the summary. Preserve existing managed
artifact paths in the normal success report without adding diagnostic paths.
Do not copy the managed package workspace into evidence.

Drain stdout and stderr concurrently under the original shared 60-second
monotonic package deadline. Preserve stdout's 1 MiB UTF-8 refusal and the
owned-process-group/five-second-reap rules. Stderr truncation is explicit and
does not stop draining. Capture failure cannot produce a passing drill. Preserve
timeout, interruption and unconfirmed-cleanup outcomes; no retry, fallback,
new dependency, skipped check or longer deadline is allowed. Refuse existing
diagnostic paths instead of following links or overwriting earlier evidence.
Resetting the dedicated outer directory removes its old diagnostics, so use a
new directory to preserve a failed run. A temporary outer directory still has
its normal lifetime; opt-in capture does not extend it.

## Verification

Tests precede implementation. Use actual owned children to exercise simultaneous
streams, nonzero exit, raw non-UTF-8 stderr, bounded truncation and timeout.
Test private modes, path refusal, fail-closed capture, no console/source echo,
CLI forwarding and prevention of later journey steps after a failure. Existing
default-mode and descendant-cleanup tests remain unchanged. Run focused checks,
one native opt-in installed Quickstart drill, and full discovery sequentially
without an overlapping wheel build. Preserve any failures as separate evidence.

Numeric editor diagnostic integration remains pending: the documented browser
inventory again timed out and reset its controller on this turn. No UI asset
is edited, no design ignore is added, and no old screenshot qualifies that
unfinished recovery path. The broad goal remains active.

## Recorded implementation and verification

The new opt-in tests first failed against the absent option/capture interface;
the documentation contract also failed before the guide was added. Fourteen
diagnostic tests plus the added owned-descendant supervision test now pass.
The focused diagnostic/supervision/workspace/documentation/governance group
passes all 72 tests. The existing Python 3.10.19 runtime passes all 29 diagnostic
and supervision tests; Python 3.9 grammar checks also pass, without claiming an
unavailable Python 3.9 runtime was exercised.

The native opt-in drill passes all 22 checks in 59.17 seconds total under the
unchanged 60-second package budget. Its private artifacts remain beneath
`/tmp/skill2workflow-private-package-diagnostics-20261029-quickstart/`. The
diagnostic summary reports package status `passed`, return code zero, zero
stderr bytes, no truncation and no capture error. Modes are verified as 0700
for the diagnostic directory and 0600 for both files. These are local results,
not cross-host timing guarantees. The same installed module byte-matches source
and all 29 diagnostic/supervision tests pass against that wheel with source
imports disabled. Synthetic child failures, timeout, binary stderr and overflow
are qualified by the real-process tests, not inferred from the zero-byte log.

After that native drill and installed tests finished, full discovery passes
all 1,990 tests under the unchanged 240-second supervisor, with zero failures,
errors, skips, unexpected successes or capture errors. Completed evidence is
`/tmp/skill2workflow-private-package-diagnostics-20261029-tests/summary.json`;
its failure log is empty. No independent wheel build overlapped discovery.
Documentation navigation, Python compilation, example secret hygiene and final
diff checks pass. No UI asset, design ignore, dependency, CI run, commit, push,
tag or release was added. This does not recover the earlier discarded stderr
or explain that historical inner nonzero exit.

## Subsequent numeric editor closure

The pending UI integration noted at this checkpoint is completed by the later
follow-up in `2026-10-29-number-compile-diagnostic.md`: real installed numeric
failure/correction review, 387 Node checks and final 1,993-test Python discovery
pass. That follow-up also uses private capture to retain a timed-out stage
observation without changing the original deadline or exposing raw logs.
All earlier failed records and the unexplained historical nonzero exit remain
separate evidence; this does not claim a remote CI task finished.
