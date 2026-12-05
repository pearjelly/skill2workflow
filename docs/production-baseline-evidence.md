# Production Baseline Evidence Bundle

Loop 152 gives maintainers one bounded command for reviewing the existing
self-hosted production baseline. It does not add runtime behavior; it makes
the already-approved evidence reproducible as one release decision input.

## Run the bundle

Use a new temporary directory outside the checkout:

```bash
python3 scripts/production_baseline_smoke.py \
  --work-dir /tmp/skill2workflow-production-baseline
```

### Workspace ownership

The path must be new, empty, or an existing dedicated directory with the
original regular-file `.skill2workflow-production-baseline` safety marker.
Symlinks at the requested directory or marker, unrelated contents, the checkout
and its ancestors, and the home directory and its ancestors are refused. An accepted
rerun clears old outputs in place. Use a fresh directory to retain previous
reports or private failure diagnostics; never mark an unrelated directory to
force a reset.

Pass `--require-new-work-dir` to refuse all existing directories, even empty
or previously marked ones. Use it when each run must preserve independent
evidence; refusal leaves the existing report untouched.

The runner holds an exclusive `.skill2workflow-smoke.lock` from before reset
through the checks, child cleanup and report write. A second current runner
using the same directory refuses with `smoke work_dir is already in use`,
without launching checks or overwriting the live run's evidence. Wait for the
owner or select another directory. Never remove the lock to bypass the owner.
The lock file remains after exit; its presence does not mean a run is active.
This coordinates cooperating local processes, not older runners that bypass
the lock or hostile concurrent path changes. Keep the directory and its trusted
parent stable.

The drills also protect their own working directories when run individually.
For standalone runs use separate paths outside the bundle directory; a bundle
rerun replaces its outputs, including the child drill directories.

### Progress

Add `--progress` when running interactively to see each check start and finish:

```bash
python3 scripts/production_baseline_smoke.py \
  --work-dir /tmp/skill2workflow-production-baseline --progress
```

Progress is opt-in and goes only to **stderr**. Default execution remains
quiet until the final JSON report on stdout. Each line contains only the
fixed check index/count, name and state: `started`, `passed`, `failed`,
`skipped`, or `cleanup_unconfirmed`. It never forwards child logs, command
arguments, paths, input values or raw errors. A started line is not a pass;
the final JSON report remains the evidence authority. A closed or unavailable
progress stream does not change check verdicts. For a completed report, a
closed progress pipe also leaves its final exit code unchanged.
`cleanup_unconfirmed` means
the bundle stopped without a final report; inspect the preserved workspace
before operator cleanup. The flag does not change the
19 checks, execution budgets, process supervision, evidence schema or exit
codes, and is an option of this script, not of `release_preflight.py`.

### Private unit-test failure diagnostics

When investigating an intermittent `unit_tests` failure, choose another fresh
work directory and explicitly retain private failure details:

```bash
python3 scripts/production_baseline_smoke.py \
  --work-dir /tmp/skill2workflow-baseline-diagnostic-review \
  --progress --unit-test-diagnostics
```

This replaces only the unit command with an instrumented unittest runner using
the same discovery, verbosity and warning policy. It does not rerun failed
tests, select a smaller suite or turn skips/failures into passes. The existing
POSIX process group, 240-second unit budget and shared 600-second budget remain
in force. Default execution still uses the original `python -m unittest`
command. The other 18 commands, aggregate JSON and progress contract are
unchanged, and child stdout/stderr remain suppressed by the supervisor.

The optional runner leaves `unit-test-diagnostics/` beside the aggregate
report. The directory is `0700`; its non-overwriting `failures.log` and
`summary.json` files are `0600` on POSIX. The log retains at most **1 MiB** of
UTF-8 failure/error/subtest/unexpected-success details. Excess details are
discarded while the complete suite continues; the summary marks `truncated`
and includes the full unittest result counts, `tests_successful`, and
`capture_error`. A successful suite leaves an empty failure log. Summary fields
contain counts and fixed statuses, not test names, paths or exception text.

If the supervisor times out before writing a summary, inspect the sibling
`progress.json` locally. The runner atomically replaces this private (`0600`)
snapshot at discovery and at each test start and stop. It retains one case
label, counts of cases started and finished, elapsed milliseconds at that
observation, and the three slowest finished cases with their durations.
It records module, class and method names only (up to 256 ASCII characters
per label), not custom test IDs, subtest arguments, output or tracebacks.

- `discovering`: no case observed yet; discovery or suite setup may be running.
- `in_test`: the named case started; its stop callback has not been recorded.
- `between_tests`: the named case stopped; class/module fixtures or runner
  cleanup may still be executing.

The snapshot is not a heartbeat, proof a process is still live, a verdict,
or proof that the last case caused a timeout. Finished counts include tests
that failed or skipped. If interrupted mid-update, only read `progress.json`,
not a leftover `progress.tmp`; the previous complete observation is retained
if published. Only a completed summary and supervisor result establish the
outcome. Neither the snapshot nor its case names enters the public evidence.

The failure log is **not redacted**. Assertion values, test parameters, local
paths or sensitive exception contents can appear. Keep it private; review and
redact minimal excerpts before sharing. Do not attach the whole directory to
a public issue. This flag does not copy service state or resolve credentials,
but tests and their failures can contain private material. The byte limit
bounds this log, not unittest's own memory use.

Diagnostic setup or summary-write errors fail the unit check. A captured log
or snapshot write error sets `capture_error` and also fails the check without erasing the
underlying test result counts. A killed/interrupted runner can leave partial
files and no summary; those files are not a completed result. They remain for
private inspection rather than being removed with ordinary child artifacts.
Keep the chosen directory and its trusted parent stable; this is accidental
reuse protection, not hostile-filesystem isolation.
Use a fresh directory for a retry: resetting a previously marked baseline
directory also removes its earlier diagnostics. A later passing run does not
explain an earlier failure or replace its evidence. This is an option of this
script, not of the runtime CLI or `release_preflight.py`.

The command runs 19 fixed checks: the unit suite and Python compilation,
qualified/reproducible wheel checks, secret hygiene, security and
observability drills, service boundary and Doctor checks, backup/upgrade/
retention/cancellation/recovery/scheduling drills, and the three-cycle service
soak. Check execution shares one 600-second monotonic budget. The full unit
suite receives at most 240 seconds; every other check receives at most 180
seconds. Each is also limited by the remaining suite budget, including time
spent starting its process. The absolute shared deadline is passed through rather
than restarted during command preparation. Exhausted budgets launch no child:
not-yet-admitted entries are `skipped` with `suite_timeout`, and the bundle fails.
An admitted check that loses its budget during preparation is a failed timeout
without process creation. A zero exit observed after its deadline is also a
timeout, not a pass.

Each built-in check runs in its own POSIX session/process group. On a running
check's timeout or interruption, the supervisor sends SIGKILL only to that owned
group and waits up to five seconds to reap its direct child before cleaning the
known child work directory. This covers ordinary descendants that inherit the
group, not a program that deliberately detaches, arbitrary process trees or a
container/host security boundary. Safe process-group supervision is required
before launch; this qualification path is verified on Linux/macOS, not Windows.

The 600 seconds bound check execution, not an absolute wall-clock guarantee over
OS scheduling, process creation stalls, reap handling or filesystem cleanup.
Reap handling and directory/evidence writes can add wall time. The legacy
injected command runner exists for unit tests; the CLI/release path always uses
the built-in supervisor, not an untrusted runner's claimed verdict.

Owned HTTP test fixtures use the shared test-only short-polling servers from
`tests/http_fixtures.py`. They still perform real protocol requests and ordinary
joined shutdown/close; only avoidable idle teardown waits are shortened.
Production server classes, check membership, assertions and the bounded
guards are unchanged. Faster fixture teardown adds deadline headroom, but does
not prove the cause of an earlier timing failure or guarantee future CI timing.

Known child artifacts are removed after a check has stopped. If group signaling
or direct-child reaping cannot be confirmed, the bundle stops immediately with a
fixed cleanup error and preserves the owner-only work directory; no successful
evidence is written and later checks are not launched. Inspect that directory
and any surviving processes before operator cleanup. This does not search for
or delete arbitrary temporary files created elsewhere by a check.
Without private unit diagnostics, an ordinary completed bundle's owner-only
directory contains the safety marker, the owner-only lock file and
`production-baseline-evidence.json`. The CLI reports success only after the
workspace lease is released. If release cannot be confirmed, treat any report
file as diagnostic evidence, not as a successful CLI verdict.
If the process is interrupted, treat the directory as sensitive until it has
been inspected and removed by the operator.

## Evidence contract

The JSON output uses schema
`skill2workflow-production-baseline-evidence-0.1.0` and contains only the
fixed check name, pass/fail/skip status, exit code, and timeout flag. It never
includes command output, paths, run identifiers, inputs, credentials, or raw
errors. A failed check is intentionally terse; rerun that named check directly
to inspect its documented diagnostics.

`status: "passed"` with a successful CLI exit proves that this checkout and
toolchain passed the bounded local evidence suite. It is not an
independent-builder attestation, hosted
availability claim, disaster-recovery guarantee, exactly-once provider claim,
or automatic maturity promotion.

The 19-check bundle does not build or run the optional Linux Docker image.
For a Docker deployment or image release review, also run the independent
[`docker_service_smoke.py` gate](docker-self-host.md) on a local Linux Docker
Engine (or require its dedicated CI job). A passing baseline bundle alone is
not Docker deployment evidence.

## Release integration

The release preflight keeps the bundle opt-in because it adds real-process
drills. The bundle already runs the unit suite, Python compilation and both
wheel checks, so `--production-baseline` uses it instead of running those
checks separately. For a release or production-boundary review:

```bash
PYTHONPATH=src python3 scripts/release_preflight.py \
  --version <version> \
  --notes docs/releases/v<version>.md \
  --dry-run \
  --production-baseline \
  --production-baseline-work-dir /tmp/skill2workflow-release-baseline-attempt-1
```

The explicit work directory must be new and absolute; release preflight
passes `--require-new-work-dir` to preserve earlier evidence. Inspect its
`production-baseline-evidence.json` together with the release preflight exit
status. A missing report means no completed stage report was produced.
The release-preflight GitHub Actions workflow uses a fresh directory for each
attempt and includes the redacted report in the job summary, not child logs or
private diagnostics. The bundle does not access live providers or credentials.
