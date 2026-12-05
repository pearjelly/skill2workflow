# Safe, exclusively owned crash-recovery drill workspace

## Scope and selection evidence

The preceding approval concurrency loop is complete. Inspect the actual
takeover/audit contract before treating missing control-audit rows as proof of
an unexecuted decision: reconciliation explicitly repairs only run_interrupted,
not arbitrary historical/runtime audit reconstruction. That broader recovery
model remains unassigned; no inferred evidence or automatic provider retry is
introduced here.

Preparing the crash drill exposes an immediate prerequisite: its --work-dir
currently resolves a target and overwrites ingress.token/service.json before
provider startup, without refusing unrelated directories or excluding a second
runner. Close that concrete safety defect using the existing smoke workspace
admission and lifetime lease, including provider/service teardown and evidence
publication. Keep the current nine-check crash/takeover protocol and evidence
schema unchanged. No change to Workflow DSL, runtime state recovery, provider
replay, service authentication, release or maturity.

## Acceptance

Tests first: reject unmarked contents and target symlinks without changing
canaries; refuse root/home/repository paths before directory creation; create
private kind-specific ownership markers, reset only owned work and release on
exception; use a real held script process to refuse a second runner before
config/token writes. Refusal is fixed, concise and value/path-free. The safety
probe stops before provider startup and never launches a real service against
an unsafe path. Existing generic guard tests must also qualify the added kind.

The script deliberately remains repository tooling, not an installed CLI.
Require its regression class plus the imported installed guard in wheel
qualification without importing the source script into the parent interpreter.
Run the actual nine-check crash drill in a fresh admitted directory, relevant
tests on primary Python and actual 3.9, fresh native Quickstart and full tests
under unchanged deadlines without overlapping a standalone build. Preserve
initial failures and align docs, contributor commands and roadmap evidence.

## Evidence

Private evidence root: `/tmp/skill2workflow-interrupted-workspace.D25000/`.
The initial five-test red run records nine failures and one missing-marker
assertion-path error. Turn that lookup into an explicit marker-existence
assertion and move preservation assertions before exit checks. The corrected
red-preservation run records ten failures, zero errors/skips, no capture error
or truncation; it proves that an unmarked/alias target and a second runner
overwrite the synthetic ingress-token canary. All unsafe root/home/repository
probes intercept directory creation; no real service/provider starts there.

Add the recovery kind to the existing guard and enter a lifetime session before
target resolution or any drill writes. Admission errors are fixed/path-free;
busy keeps the shared exact message. Factor the original drill body unchanged
behind that session; evidence publication and provider/process cleanup occur
inside, passing stdout only after ExitStack confirms release. No no-reset
bypass, automatic old-directory adoption or new recovery behavior is added.

The primary interpreter passes 64 related script/guard/package/recovery tests;
actual CPython 3.9.24 passes 51 guard/script/package tests. Both compile the
changed sources. The fifth new method injects release failure and requires a
nonzero exit with empty stdout and a subsequently available lease. The first
actual admitted crash drill in real-drill/ passes the unchanged nine checks,
one provider attempt and zero successors. A separate actual 3.9 drill in
real-drill-39/ also passes all nine unchanged checks with the same attempt counts.
The final safety probe explicitly closes its unstarted synthetic provider
listener before leaving the body, including exceptional/held probes.

Fresh native Quickstart in quickstart/ passes all 22 checks. Its package
supervisor reports return code zero, zero stderr bytes and no capture error or
truncation under the original 60-second limit. The installed shared guard
byte-matches source. All five final safety methods also pass directly with the
actual installed interpreter/guard from isolated/, no source runtime import in
the parent, zero skips and exact count. Repository-script probes deliberately
load repository tooling in their own isolated children, not a claimed installed
recovery command.

Full discovery in full-test-diagnostics/ terminates with status zero and
timed_out=false under the original 240-second supervisor, after standalone
builds and installed checks terminate. Its summary records all 2,081 tests
passing, zero failures/errors/skips/expected failures/unexpected successes,
no capture error/truncation and an empty failure log. The final five-method
fixture version also passes again on actual Python 3.9 after explicit listener
cleanup. No owned fixture, service, build or full-test process remains live;
original failures stay separate.

This scoped repository-drill safety fix is complete. The broad goal remains
active; this loop does not reconstruct missing historical audit, qualify every
other drill's directory handling, claim hostile-filesystem isolation, dispatch
remote CI, create a release or advance Self-hosted Beta maturity.
