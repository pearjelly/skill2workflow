# Offline CLI Dependency Loading

## Evidence and scope

The preceding numeric editor loop finishes with 1,993 passing Python tests,
387 editor checks and all 22 installed Quickstart checks. Qualification still
needs unchanged finite execution budgets. Fresh-process observation shows a
normal `validate` call loads the executor, service, control plane, state store,
UI and many unrelated modules before reading the workflow.

Load fixed dependencies for existing local authoring commands only: `parse`,
`compile`, `validate`, `visualize`, `write-back`, `explain` and `preflight`.
Their outputs, exit codes, file boundaries, typed values and execution semantics
must stay unchanged. No arbitrary module or binding name comes from input.
Keep the existing full loader for execution, service and all other commands,
and preserve CLI-level patches and partial-to-full loading in one process.
HTTP declaration validation still imports connector/credential helper modules;
this is not a sandbox, a new authorization boundary or a no-network-library claim.

Tests precede CLI changes. Use fresh isolated processes for all seven commands,
known failures and help/argument refusals; inspect module presence rather than
asserting a fragile timing threshold. Verify local authoring followed by real
human-gated execution in one process, and existing patches before/after partial
loading. Require the same isolation cases against the installed wheel.

Record cold-process before/after timings and output/exit fingerprints on the
same public fixtures; timings are local observations, not a cross-host guarantee.
Keep actual installed executables, every qualification gate and deadline.
Run package qualification, native Quickstart and full discovery sequentially,
with no independent wheel build overlapping discovery. Preserve failures.
No UI edit, new dependency, schema change, commit, CI dispatch or release is in scope.

## Implementation and first qualification

Four new cold-process cases and the tightened post-help check first fail against
the original full loader. The fixed authoring loader now leaves the full-runtime
flag unset, preserves existing CLI bindings with setdefault, and retains the
original loader for all other commands and legacy attribute access. All 177
related CLI/package/example/documentation checks and nine Python 3.10.19 startup
cases pass. All nine startup cases are additionally mandatory inside the actual
installed boundary gate; the gate-membership test fails before that update.

Private five-sample observations are under
`/tmp/skill2workflow-offline-cli.UFuqZ6/`: `before.json`, `after.json` and
`installed.json`. All seven command exit codes and stdout/stderr fingerprints
match across the baseline, changed source and actual installed executable.
For validate, cold-process medians are 146.14ms before, 102.17ms after and
102.51ms installed; loaded product modules decrease from 49 to 11. These small
public-fixture local samples are not timing thresholds or cross-host guarantees.
The installed CLI file also byte-matches source.

Native Quickstart with opt-in private capture passes all 22 checks and the
expanded package gate under the original 60-second package deadline. Total
Quickstart wall time is 61.80s including the later journey, not the package
duration. Its summary reports no stderr bytes, capture error or truncation.

First full discovery is **failed**: 1,997 tests, one installed Quickstart
package timeout, zero errors/skips/capture errors, under the unchanged
240-second supervisor. Preserve `full-test-diagnostics/`; native/targeted
passes do not supersede it. No independent wheel build overlaps discovery.

The authoring UI drivers use separate temporary directories but probe a free
port before starting each once-only helper. Do not introduce concurrent use
of those drivers just to meet the budget. Instead, the existing installed
HTTP/runtime-boundary unittest process and release-preflight unittest process
now overlap in a two-job group. Their Python patches, temporary repositories,
state and owned loopback fixtures are isolated across separate processes.
Every original installed command, argument, assertion and deadline remains;
later phases wait for the group to drain, and either false/incomplete result
or exception fails qualification. New tests precede the helper and cover
exactly-once arguments/concurrency, either-group failure and drainage. Help,
runtime/release and trigger/HTTP groups do not overlap one another. This is a
top-level job bound, not a cap on all owned descendants or memory.

The expanded concurrency/package/startup/supervision/locking group passes all
76 checks; Python 3.10.19 passes the 42 concurrency/package/startup checks.
Native opt-in Quickstart in a fresh `quickstart-boundaries/` directory passes
all 22 checks in 57.83s total, with the original 60-second package deadline,
no captured stderr/truncation/capture error and an installed CLI byte-matching
source. This is a local observation, not a cross-host execution guarantee.

Final discovery passes all 2,000 tests with zero failures, errors, skips,
unexpected successes, truncation or capture errors under the unchanged
240-second supervisor. Its completed evidence is
`/tmp/skill2workflow-offline-cli.UFuqZ6/full-test-diagnostics-boundaries/summary.json`;
the failure log is empty. It starts only after the native process finishes,
with no independent wheel build overlap. The first failed full-discovery record
in `full-test-diagnostics/` remains separate and unchanged.

Documentation navigation, Python compilation, Python 3.9 CLI grammar, example
secret hygiene and the final diff check pass. No frontend, execution semantics,
Workflow DSL, default report schema, deadline, runtime dependency, published
version or repository release state changes. The broad goal remains active;
local qualification does not establish remote CI completion or explain the
historical unknown inner package nonzero exit.
