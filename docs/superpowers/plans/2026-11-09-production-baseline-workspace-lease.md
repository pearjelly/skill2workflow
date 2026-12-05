# Preserve production baseline evidence during concurrent reviews

The Production Baseline bundle is a release decision input, not an ordinary
scratch command. Its prior reset resolves the requested path before checking
for links, follows the marker with `read_text`, and removes the whole marked
directory without coordinating with a live owner. That lets a second review
erase active evidence or a linked invocation reset the wrong target.

Reuse the existing local smoke-workspace lease for a sixth kind. Retain the
exact legacy baseline marker, require a dedicated stable trusted directory,
and hold the same lock inode across reset, checks, child cleanup and report
write. A competing invocation must refuse before admission to the suite. The
CLI emits its final JSON only after lease release. Preserve all 19 checks,
deadlines, process-group cleanup and progress/diagnostic/schema contracts.
This is not a defense against hostile path replacement or old runners that
do not cooperate. A final report file alone does not establish a successful CLI
exit after unconfirmed lease release. No production runtime/API/DSL change.

## Reproduction and qualification

Use disposable roots only. Test target and marker links, a real independent
owner during a check and report publication, exact legacy marker/inode reuse,
and release failure. Preserve existing marker-refusal assertions through the
actual runner and require the whole new class in the isolated wheel gate.
Run the real 19-check bundle on the current checkout under the existing
600-second suite bound, with private full-suite diagnostics. Do not overlap it
with an independent build. Keep failed records separate and make no maturity
promotion on the basis of local evidence alone.

Private evidence root: `/tmp/skill2workflow-baseline-workspace.wmKWga/`.
The test-first red run records four cases, five failures including two link
subtests, zero errors/skips/capture issues and 3,544 failure-log bytes. The
linked and competing invocations actually reset synthetic evidence. After the
change the 129-case workspace, baseline, package and release group passes.
The earlier November 1 temporary verification directory and Python 3.9 runtime
are not present on the resumed host; do not reuse those paths as current evidence.

## Final evidence

The real `production_baseline_smoke.py --progress --unit-test-diagnostics` run
in `baseline/` exits zero on Python 3.14.2. Every one of the 19 original checks
passes with no timeout, including isolated wheel qualification, reproducible
build, secret hygiene, security, observability, backup/restore, state upgrade,
retention, cancellation, interrupted recovery, scheduling and the three-cycle
service soak. No other package build overlaps this run. The isolated gate
admits the entire new workspace class with its existing exact-count/no-skip
rule. The full-suite report records 2,120 tests, zero failures/errors/skips or
capture issues, and an empty failure log. No product or test change follows
the bundle launch. The changed code also passes Python 3.9 grammar parsing;
this is not a new Python 3.9 execution qualification.

An independent no-reset probe against the live bundle receives the fixed busy
refusal. After successful exit, the same workspace can be reacquired without
reset. Inspection verifies the original marker bytes, `0700` workspace,
`0600` lock, stable lock inode, unchanged report bytes, exact legacy report
keys and all 19 check names/order. Known child directories have been removed;
only the marker, lock, report and opted-in private unit diagnostics remain.
The initial red evidence is untouched. This closes the local workspace safety
gap without changing production runtime behavior or claiming a release,
production maturity or sustained real-team operating evidence.
