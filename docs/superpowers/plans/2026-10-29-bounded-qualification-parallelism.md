# Bounded Package Qualification Parallelism

## Evidence and direction

The prior full discovery has one unresolved Quickstart qualification failure
among 1,970 tests. A separate native Quickstart observer reached the existing
60-second package deadline. Preserve both records; the latter timeout does not
explain the former package child's nonzero exit because its stderr was lost.

A one-off stage observer now completes the entire unchanged package pipeline
successfully in 62.027 seconds, with all 158 recorded top-level command launches and 100 wheel
members. This directly demonstrates a deadline-headroom problem without
dropping a failed gate or changing the budget. Metadata-only stage logs are
under `/tmp/skill2workflow-package-stage-profile-20261029/`; any private failure
log is not redacted and must not be shared unreviewed.

Retain every command, response assertion and installed-source isolation check.
Reduce only safe sequential waiting: actual read-only per-command `--help`
checks in batches of at most four; the independent HTTP assertion and Skill
HTTP-action drills in two concurrent workers. Those drills already own separate
temporary directories, provider servers and service/state fixtures. No runtime
behavior, API, CLI argument, result schema, dependency or release label changes.

## Safety and acceptance

Use stdlib workers in the development-only package script. A failed help batch
admits no later batch and drains current jobs before the package workspace lease
is released. Keep input-order failure reporting deterministic. The HTTP pair
must both return an explicit success; exceptions and false/incomplete results
cannot qualify. Later checks wait for both. Actual installed executables,
arguments, environment filtering, isolated cwd and check membership remain
unchanged. No aggregate success is emitted before every mandatory gate passes.

Children still inherit the existing parent process group; the unchanged
Quickstart supervisor retains its 60-second execution bound, 1 MiB stdout
report limit and owned-group cleanup. Thread concurrency is not a total memory
or wall-clock guarantee. Direct standalone package qualification retains its
existing supervision boundary; no new unbounded fallback or retry is added.

Tests first: prove real argument vectors and exactly-once coverage for every
help command, a peak of four workers, current-batch drainage/no later admission,
child-failure propagation, simultaneous completion of both HTTP drills, and
failure on either false result or exception. Existing package, workspace-lease
and Quickstart-supervision tests must remain intact. Compare the full profiled
pipeline, then run the native Quickstart drill under the original deadline and
full discovery sequentially with no external wheel build overlap.

Do not call the historical nonzero exit explained by timing alone. Preserve
its failure evidence even if the optimized deadline path and fresh discovery
pass. The numeric browser-message integration remains outstanding, and the
broad goal remains active. No CI dispatch, commit, push, tag or release occurs.

## Recorded qualification evidence

The five concurrency tests first failed before implementation. All 52 related
package, concurrency, workspace-locking and Quickstart-supervision checks then
passed. After correcting two stale textual assertions, the 51-test packaging/
documentation/concurrency/supervision group passes, as do all 37 relevant
checks on the existing Python 3.10.19 runtime. Those assertions now inspect
the actual command-runner call structure and execute both HTTP gates instead
of depending on quote style or a direct-call spelling. Coverage is stronger,
not removed: exactly-once argument/cwd coverage and failure propagation stay
executable requirements.

The complete after-change observer passes in 51.101 seconds, with the same
158 top-level launches and 100-member wheel. Its help group takes 1.650 seconds
and the paired HTTP group 5.213 seconds. Evidence is under
`/tmp/skill2workflow-package-stage-profile-after-20261029/`; compare the before
summary/log above. These are single local observations, not cross-host timing
guarantees or proof of the earlier nonzero exit's cause.

The unmodified native `scripts/quickstart_smoke.py` then passes all 22 checks
with a fresh dedicated directory, in 54.44 seconds total, under the original
60-second package deadline. No private observer, injected runner, skip or
budget extension was used for that run. Its artifacts remain under
`/tmp/skill2workflow-qualification-parallel-20261029-quickstart/`.

The first after-change full discovery ran 1,975 tests and failed only the two
old source-text assertions described above; Quickstart itself passed. Retain
`/tmp/skill2workflow-qualification-parallel-20261029-tests/` as that failed
record. The revised structural/behavioral tests pass independently; final
full discovery is a separate run, not a replacement of its failure history.

Final full discovery passes all 1,975 tests with zero failures, errors, skips,
unexpected successes or diagnostic capture errors under the unchanged
240-second supervisor. Its completed result is retained in
`/tmp/skill2workflow-qualification-parallel-20261029-tests-final/summary.json`.
No independent package build overlapped this discovery. The historical inner
nonzero exit remains unexplained; this green result qualifies the current local
state, not that earlier run or a pending remote CI task. Numeric browser-message
integration is still outstanding and no frontend asset changed in this step.

## Subsequent budget-pressure follow-up

The numeric editor integration later passes rendered/installed recovery but its
full discovery reaches the existing package timeout again. A separate observer
under that same 60-second supervisor records the trigger process at 8.016s and
HTTP pair at 7.124s before later input admission reaches the bound. The harness
now overlaps those independent process/state/port boundaries, with at most
three top-level jobs and unchanged checks/deadlines, before admitting later
sequential authoring checks. Job descendants are not included in that concurrency
count. See `2026-10-29-number-compile-diagnostic.md` for retained failed evidence,
TDD/argument/drainage coverage and current qualification results. This follow-up
does not reinterpret the earlier unexplained nonzero exit or overwrite its logs.

Final follow-up discovery passes all 1,993 tests after retaining both observed
failed runs and correcting the overflow test fixtures' fast-exit group race.
Production permission-error cleanup remains fail-closed. The native 22-check
Quickstart also passes with the original stage deadline. Detailed summaries and
scope limits are recorded in the numeric compile-diagnostic plan above.

The subsequent offline CLI dependency loop adds a separate two-job group for
isolated runtime-boundary/release unittest processes; all UI authoring request
drills stay sequential. Every prior check/argument remains, with all nine cold
CLI startup cases now mandatory as well. Its native 22-check Quickstart and
final 2,000-test discovery pass under the original stage/suite limits, retaining
the earlier 1,997-test timeout record. See
`2026-10-29-offline-cli-dependencies.md` for exact observations and scope.

The November 1 local-run-review recovery retains another native 60-second
timeout and a separately bounded metadata observer. The two sequential runtime
and trigger/HTTP batches consume about 24.5 seconds in that observation. They
now share one fixed five-check list with at most three top-level worker jobs,
not nested worker groups. Exact executable/argument coverage, all false/None/
exception results, drainage and main admission are tested before changing the
scheduler. Every original gate remains; later UI/authoring checks stay
sequential and the original deadline/caps/lease/cleanup behavior is unchanged.
Fresh native 22-check qualification and final 2,116-case discovery pass after
retaining one stale integration-test failure and updating that test to exercise
all five actual gates. See `2026-10-29-local-redacted-run-review.md` for complete
source, Python 3.9 and failed/passing evidence; no historical failure is relabelled.
