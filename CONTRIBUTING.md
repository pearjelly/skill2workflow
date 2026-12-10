# Contributing to skill2workflow

Local CLI state defaults to SQLite. Use `--storage json` explicitly when testing
the JSON backend or inspecting JSON state created by a library fixture; Python
library defaults remain unchanged. Do not mix backends in one workspace.

Demo, pilot and smoke orchestration lives in `scripts/skill2workflow_testing`.
Run it through the existing `python3 scripts/<name>.py` entry points from a
source checkout. Tests import `scripts.skill2workflow_testing`; these helpers
are excluded from the installed runtime wheel. Package qualification checks
that separation and exercises the installed CLI from an isolated directory.

For executable HTTP result checks, see [HTTP JSON assertions](docs/http-json-assertions.md).
For explicit Agent adapters, follow the [Agent protocol](docs/connectors.md#agent-connector-protocol)
and run `PYTHONPATH=src python3 -m unittest tests.test_agent_connector`.
Keep provider SDKs outside the runtime package and use deterministic fixtures
to prove dependency filtering, output contracts, routing and restart behavior.
The package smoke runs their real loopback CLI checks against the isolated
wheel; keep that contract aligned when changing connector execution.

The package smoke requires all ten real loopback CLI cases against the
isolated wheel, including numeric comparisons, exact source-number preservation
and persisted results, plus three compile-time precision refusals; keep that
contract aligned when changing connector execution.

Package qualification uses bounded concurrency for read-only help batches
(four actual CLI processes), then one batch of runtime, release,
trigger-recovery and HTTP checks with at most three top-level jobs.
These checks keep separate process-local patches, state and provider fixtures.
The help and runtime batches do not overlap. After runtime drains, six
authoring and input checks share a single three-job pool. Compile fixtures
and Quickstart input cases have distinct work directories. The static UI
exclusion check mutates installed assets and must run after all six finish.
Run `tests.test_package_qualification_parallelism` for exact job/argument
coverage, peak concurrency, main-pipeline admission and failure drainage.
Keep every assertion, source-isolation
check, workspace lease and existing timeout; do not skip gates to meet a budget.
These are qualification-job bounds, not a total process/memory cap: the drills
and tests still create their own existing owned descendants.

When exercising several commands through `cli.main(argv)`, reuse only
the argument grammar. Each call must parse fresh options and read its own
inputs. The wheel gate checks repeated calls, locale changes, and isolation
between threads. A normal console invocation builds just its named subcommand;
top-level help and errors still show the full command list. The wheel gate
still runs console-entrypoint help in real subprocesses.

The installed compile-recovery gate additionally requires all 30 cases,
including the opt-in `0.6.0` numeric diagnostic for three declaration kinds and
a corrected source, 12 diagnostic checks, two legacy checks and 11 CLI checks.
The editor also negotiates numeric recovery after earlier trusted generic
refusals, keeping old-helper fallback, current-draft ownership and the shared
deadline. Require real rendered failure/correction review in addition to backend
diagnostic and served-module evidence; neither alone proves the whole UI path.

Thank you for helping improve `skill2workflow`. The project is currently at
Self-hosted Beta maturity, so the most valuable contributions are scoped,
runnable, and easy to verify without overstating the production boundary.

If you arrived from a developer post, start by running the fresh-checkout CLI smoke below. Then pick a contribution lane that ends in a focused test, fixture, or documentation artifact.

## Project Direction

Keep README focused on a safe first run and a short product boundary, not a
per-loop changelog or command catalogue. Put detailed contracts in their topic
guides, link every public top-level guide from [the reference](docs/reference.md),
and keep the [task guide](docs/README.md) useful for authoring, deployment and
recovery. Keep current priorities in ROADMAP, completed delivery history in
`docs/loops/history.md`, and user-visible changes in CHANGELOG.

Keep current roadmap planning before `Delivery History`, within 160 lines.
Completed numbered records, matrices and delivery-time scope snapshots belong
in the history disclosures, not the active loop or selection queue. Preserve
existing public heading anchors when reorganizing evidence; run
`tests.test_roadmap_structure` and `tests.test_production_roadmap` after changes.
Moving a record does not update its maturity claim or authorize a new loop.

Run `python3 scripts/documentation_check.py` after documentation changes. The
ordinary Python suite requires the same check: README at most 300 lines, a
compact roadmap summary, valid local links/anchors (including `ROADMAP.md`)
and all public guides reachable within three links. It also checks links within
each top-level public guide and does not count a broken anchor as a navigation path. The
check never fetches external URLs or scan nested historical specs. Keep
specialist contract assertions in their authoritative guides; use real
navigation assertions rather than duplicating their text in README to satisfy
a test. Existing source-of-truth, approval and maturity contracts still apply.
The checker reuses document and anchor parsing within one invocation only;
new checks must read changed files afresh rather than reuse a process-global cache.

`skill2workflow` converts standard Agent `SKILL.md` files into controlled workflows that can be validated, visualized, executed, resumed, and audited.

The Workflow DSL is the execution truth source. LiteGraph JSON and the web editor are views and authoring surfaces; they must round-trip through Workflow DSL before execution or publication.

UI static resources are a fixed public inventory, not a directory tree. Keep
`UI_STATIC_FILES`, package data and the strict release-manifest inventory equal
when adding an asset. Run `tests.test_ui_static_boundary` and the package smoke;
the latter requires installed-only GET/HEAD and synthetic private-file refusal
evidence. The static loader requires no-follow descriptor-relative file support;
do not add a path-based fallback or loosen the gate to bypass that requirement.

The package smoke also runs installed backup, verification and restore under
filesystem names containing URI-reserved characters. Keep that check isolated
from the source checkout and retain the read-only SQLite connection boundary.
It also executes named audit snapshot regressions with isolated Python against
the installed wheel, including concurrent appends, caller-owned transactions,
read-only evidence export without implicit state initialization, and the
optional first-page consistency checks with historical compatibility.

## Local Setup

Requirements:

- Python 3.10 or newer
- Node 22.12+ and npm for preparing the workspace from source
- Git
- A shell that can run the commands below

Install the pinned runtime wheels into a virtual environment with
`python -m pip install --require-hashes -r requirements-runtime.txt` before running tests. Prepare the source workspace once with
`python scripts/workspace_assets.py` for the full suite and local package builds.

Development checks run separately from the runtime matrix. Use Python 3.10+
to install `requirements-dev.txt`, then run `ruff check src scripts tests` and
`mypy`. The latter checks parser, compiler, executor and connectors against the
Python 3.10 target, including unannotated function bodies. Shared `TypedDict`
contracts in `models.py` describe Skill IR, Workflow DSL and RunState; JSON
extension maps remain dynamic and runtime validation stays authoritative.
Ruff enables E/F/B rules. Long serialized protocol/example lines are exempt
from E501; checkout bootstrappers have scoped E402 exceptions. Exact test
callback reads with iteration-scoped lifetimes carry local B023 explanations.
Do not expand those exceptions to runtime callbacks or undefined-name checks.
Run `PYTHONPATH=src python -m unittest tests.test_schema_conformance -v` in that
development environment when changing DSL fields. The runtime-only installation
skips this optional-tool check when jsonschema is absent. CI's development job
installs it and always executes the conformance cases.

Use `PYTHONPATH=src python scripts/test_suite.py --workers 4` for isolated parallel unit tests.
CI partitions each interpreter’s discovered modules across two runners. To repeat one partition locally, append `--shard 1 2` or `--shard 2 2`. A separate job merges both Python 3.14 coverage files before comparing branch counts.
`python scripts/refactor_gates.py --coverage REPORT.json` compares those counts
with the pre-refactor baseline. Add `--require-size` to enforce the delivery-size gates.

Run the installed wheel journey with `PYTHONPATH=src python -m unittest tests.e2e.test_installed_quickstart`. If you are working
offline, [prepare and check the two build-tool wheels](docs/release-artifact-qualification.md#check-build-tools-before-an-offline-run)
before starting discovery; the nested Quickstart test uses the same local files.

Run the full test suite:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

CLI startup regressions live in `tests.test_cli_startup`. They use fresh
isolated Python processes to keep help, version and argument refusals free of
execution/service imports. Existing local `parse`, `compile`, `validate`,
`visualize`, `write-back`, `explain` and `preflight` commands load only their
fixed authoring dependencies rather than the service/executor/state runtime.
Connector/credential helper imports needed for HTTP declaration validation
remain; this is not a new sandbox or a no-network-library guarantee.
Tests also cover known file refusals, real execution after partial loading and
CLI-level patches before/after the transition. All nine startup cases are
required against the installed wheel. Package qualification invokes the installed
entry point for every required command's help in one isolated interpreter.
Top-level help and version also run through the installed console executable.

CLI validation regressions in `tests.test_cli` also run against the installed
wheel. Decoded non-object roots must produce `workflow_not_object` without
echoing the value; JSON mode retains its envelope with a null schema version.
Keep text refusals and valid/invalid object reports compatible with the
[validation contract](docs/workflow-dsl-contract.md).

`tests.test_workflow_structure` checks graph-field shapes before topology,
fixed value-free error paths, literal string identifiers, CLI file preservation,
preflight refusal, JSON/SQLite publication refusal and the real local validation
route. The installed runtime-boundary gate must run the entire class, not just
inspect source membership. Do not replace malformed ids with strings or rewrite
published artifacts as a validation shortcut.
Keep compiler validation codes literal at their `_validation_error` call sites
and update the editor's fixed known-code set when adding a code. The existing
compiler/editor inventory test must remain strict. Run the draft-ownership
browser-module cases as well: recognized findings stay specific, unknown codes
remain generic, and invalid DSL must not download or replace the current draft.

`tests.test_workflow_metadata` is also mandatory in installed qualification.
Keep metadata error values private, schema-required fields explicit, literal
valid strings and additional properties unchanged. Validate before CLI run
state creation; publication refusals must not create artifacts, records, runs
or audit rows. Do not use identity coercion or change immutable artifacts to
repair malformed source. See [metadata admission](docs/workflow-dsl-contract.md#workflow-metadata-admission).

`tests.test_cli_publication_admission` and the corrected authoring-tamper CLI
test are mandatory against the wheel. Check state absence and source/existing
destination preservation while the temporary directory still exists; an
assertion after its cleanup cannot prove admission ordering. Keep verification
and CLI validation before initialization, control-plane revalidation after it,
and successful/idempotent publication without execution. Later storage failures
remain outside the source-admission guarantee.

`tests.test_cli_json_files` is mandatory in the installed boundary gate. Keep
real FIFO and substituted-FIFO checks bounded with fully reaped child processes,
and preserve regular-file symlinks and the existing exact byte limit. Check
opened-descriptor bounds, observed replacements/in-place edits, read growth and
descriptor cleanup on read/decode/success paths. Use real post-stat growth for
the older CLI growth regression, rather than mocking a reader no longer used.
These checks do not establish file locking or a general filesystem I/O timeout.

For local preflight input changes, also run `tests.test_preflight_stdin`.
Keep pipe input explicit, bounded to 1 MiB of raw bytes, and independent of
regular-file admission. The installed gate compares all three report profiles
and runs a real child with a pipe and a separate file named `-`.
For source selection and Skill corrections, run `tests.test_skill_preflight`:
the three report profiles must match checking the compiled DSL, including
after the author repairs a bundled example in a local copy.
For Skill execution notes, run `tests.test_skill_explanation`. Only a fresh
Skill read may label a step as explicitly annotated or inferred. Plain text
and JSON plans must still match the saved DSL, including from the installed wheel.
For changes to list selection, run `tests.test_process_steps` and
`tests.test_required_skill_steps`. The opt-in compile gate must use the same
selected items, preserve an existing candidate on refusal, and accept
authored items even if their names match the generated fallback.
For authoring file publication, run `tests.test_atomic_authoring_output`
and `tests.test_authoring_outputs`: qualify storage failure and abrupt
exit as well as successful private replacement and legacy direct writes.
For paged reviews, run `tests.test_explanation_page`. Check whole-DSL
validation and checksum pinning, absolute node indices, and that even a
warning outside the current page can be found from the first page.
For direct Skill comparisons, run `tests.test_draft_diff`: both publication
pins must match compiling the same file paths, even when the text groups
location-only changes. Never infer node identity from similar step titles.
For a changed bundled input, run `tests.test_example_skill_cli`: the sample
must work both as a file against the saved DSL and piped to preflight.

`tests.test_json_value_boundaries` is mandatory in installed qualification.
Keep nonfinite numbers, overflow-decoded literals, unpaired-surrogate values
and keys, cycles and unsupported objects fail-closed without value echo.
Verify admission before new state/idempotency and outbound body rejection
before credentials/transport; retain corrected same-key retry, valid artifact
and HTTP bytes, Unicode, supported key normalization and existing schema errors.
Do not silently rewrite invalid values or historical artifacts to make them pass.
See [JSON admission](docs/workflow-dsl-contract.md#finite-utf-8-json-admission).

The complete seven-method `tests.test_json_duplicate_admission` class is also
mandatory against the installed wheel. Exercise escaped/equal/nested duplicate
keys, unique-key order/types/Unicode, raw CLI admission before state, graph
write-back destination preservation, digest-matched Bundle and all authoring
members, publication refusals, and explicit source repair with unchanged backup
bytes. A checksum failure alone cannot prove duplicate-key rejection. Keep
existing fixed report codes, exact counts and no-skip requirements.

`tests.test_quickstart_supervision` also exercises real owned loopback listeners
and process groups for the quickstart drill's package stage. Keep its 60-second
execution budget, five-second reap bound and 1 MiB report cap; cleanup failure
must stop the journey and retain partial artifacts. See the platform and
cleanup limits in [quickstart evidence](docs/quickstart.md#evidence).
Keep intentionally overflowing process fixtures alive until the supervisor
stops them, and always reap owned fixtures in `finally` so a failed assertion
cannot leak a ResourceWarning into another test. Production permission errors
must remain fail-closed, not be accepted as successful cleanup.

For an intermittent package-child failure, explicitly add `--package-diagnostics`
to `scripts/quickstart_smoke.py` with a fresh persistent dedicated work directory.
This retains a private bounded log, flushed stage names with elapsed time,
and a fixed-field summary without relaxing any deadline or check.
Raw stderr is not redacted; never upload its directory or
paste it into an issue without local review and redaction. Reset deletes old
diagnostics, and capture does not extend a temporary directory's lifetime.
Run `tests.test_quickstart_package_diagnostics` for stream, cap, file-mode,
failure and default-compatibility checks. See
[private package diagnostics](docs/quickstart.md#private-package-failure-diagnostics).

The real installed-journey unittest enables that capture and, on a completed
nonzero drill, copies only the package summary (at most 8 KiB) and raw stderr
(at most 1 MiB) into a new private `skill2workflow-package-failure-*` temporary
directory before removing its managed test workspace. The assertion records
that local path, never the raw package log. POSIX directory/file modes are
`0700`/`0600`; retention failure still fails the test. Success keeps no extra
copy. Review/redact these non-public logs locally and remove them when no
longer needed; they have no automatic retention quota and do not explain older
failures whose logs were already lost. Run `tests.test_baseline_unit_diagnostics`
for this test-only retention boundary. Runtime defaults and deadlines are unchanged.

Contributor demo, authoring-delivery, quickstart/package, interrupted-recovery
production-baseline and service-soak evidence directories must be new, empty or carry their
matching safety marker. `--no-reset` is not an admission bypass or a read-only
mode. Old unmarked directories are preserved: use a fresh path, inspect old
artifacts before manual cleanup, and never stamp an unrelated directory to
force a reset. See [directory safety](docs/quickstart.md#evidence-work-directory-safety).
Run `tests.test_smoke_workspace` for these guards. Keep the chosen directory
and trusted parent stable; the marker is not an atomic anti-race security boundary.
These seven runners hold an exclusive `.skill2workflow-smoke.lock` lease through
execution. `smoke work_dir is already in use` means wait for the owner. Do not delete
the lock to bypass it. Artifact consumers also need `smoke_workspace_session(..., reset=False)`
or separation from resets; avoid reusing a running drill's nested paths.
Use `tests.test_smoke_workspace_locking` for real competing-process and release
checks. This is cooperating local-process coordination, not a distributed lease.
Run `tests.test_interrupted_workspace` for the crash-recovery script boundary:
its `.skill2workflow-interrupted-recovery-smoke` marker is distinct from the other
drills, and its lease covers provider/service cleanup and evidence publication.
The script remains repository tooling, not an installed CLI command. Do not use
an actual service workspace or manually mark old evidence to force a reset.
Run `tests.test_production_baseline_workspace` for the baseline runner's
legacy-marker compatibility, linked-path refusal, real cross-process ownership
through check cleanup and report publication, and failure on unconfirmed lease
release. The full class runs in the installed gate: repository runner probes
use the wheel's shared guard, not an installed baseline CLI. Keep the 19 checks,
report schema and existing deadlines unchanged. See
[baseline workspace ownership](docs/production-baseline-evidence.md#workspace-ownership).

Before qualifying a change to multi-gate resume or its audit projection, run
`python3 scripts/two_gate_upgrade_smoke.py --baseline-checkout /path/to/old-checkout`
from the candidate checkout. This offline developer probe uses only new
temporary JSON and SQLite state. Both source checkouts must be trusted.
It tests an already-waiting run across versions, not just a fresh run on the
candidate. See the [compatibility results and exit codes](docs/superpowers/plans/2026-11-27-upstream-compatibility.md).

For approval changes, run `tests.test_approval_preconditions`,
`tests.test_approval_concurrency` and `tests.test_legacy_waiting_audit`,
plus `tests.test_console_approval_preconditions`
and the Node control-action suite for browser/proxy changes. The optional `service-resume
--expected-waiting-sequence` uses the per-run waiting-event sequence returned by
`service-show`, not a global audit index. Keep exact unguarded request bytes and
legacy repair-only behavior; never downgrade a refused guard automatically.
The required installed class covers coherent SQLite detail reads, repeat-node
visits, real service/client/CLI refusal and matched audit recovery. The console
requires matching loaded evidence and always forwards the observed sequence;
preserve legacy direct proxy callers without adding a browser downgrade path.
For local CLI or quickstart handoff changes, also run
`tests.test_quickstart_approval_preconditions`. Keep generated first-gate argv
bound to the actual waiting event while preserving omission for legacy manual
calls. The native Quickstart drill must execute those exact emitted commands,
not a reconstructed unguarded equivalent; its existing 22 checks still apply.
For Quickstart text output, run `tests.test_quickstart_handoff` and
`tests.test_quickstart_preview` too. Preview corrections must use the same
accepted Skill read, preserve the default JSON report, and never print input
values, undeclared field names or source paths. Keep the whole handoff class
in installed-wheel qualification; source-only output tests are not a substitute.
For static Quickstart execution review, also run
`tests.test_quickstart_execution_notes` and `tests.test_execution_notes`.
Keep the former whole class in installed runtime qualification, preserve
ordinary preview/default JSON, and enforce text-preview-only admission and a
combined 64 KiB refusal before partial output. The renderer must use the same
compiled Skill rather than reading or compiling it again.
For local run-review changes, also run `tests.test_local_run_review` in full.
Keep raw `control-run` compatibility and prove the opt-in SQLite projection
opens existing state read-only without runtime/schema initialization or JSON
import. Require no-payload reads, fixed refusals, explicit URI behavior, bounded
numbered evidence and coherent WAL status/events in the installed whole-class
gate. The native drill must execute emitted `inspect_run` argv too; redacted
status does not replace protected business-input review.
When changing the SQLite detail projection, retain its bounded contiguous-tail
checks: never invent an approval ordinal when a selected event is missing,
misnumbered or malformed. The fixed local unavailable error and authenticated
503 must not trigger an automatic raw-output or unguarded-decision fallback.
Preserve the same-snapshot run-summary/run-row and event payload/index metadata
comparisons without reading full state or calling the check an integrity audit.
Also run `tests.test_onboarding_workspace_safety` when changing the first-use
demo or authoring-delivery harness. Their successful output/approval examples
remain unchanged; refused directories must produce no successful JSON or
artifact write. The demo remains an automatic example-gate resume, not an
operator approval journey.

Use `tests.http_fixtures.HTTPServer` or `ThreadingHTTPServer` for owned local
HTTP fixtures. They inherit the real stdlib protocol and shutdown behavior but
use a 10 ms idle polling interval, avoiding repeated half-second teardown waits.
Explicit intervals remain supported. Keep this optimization test-only: do not
change production server polling, bypass network assertions, or relax release
deadlines to speed up tests. Restore scoped substitutions and join/close owned
servers during cleanup.

The optional production-baseline bundle keeps all 19 checks within a shared
execution budget on qualified POSIX hosts. Its supervisor must stop the owned
process group and reap its direct child before normal artifact cleanup; an
unconfirmed stop preserves the work directory and fails the bundle. Do not
replace this with direct-child-only termination, reset the suite budget between
checks, or treat skipped checks as a passing release. See
[execution/cleanup limits](docs/production-baseline-evidence.md).
Release preflight with `--production-baseline` uses that one suite for the
overlapping unit, compile and wheel checks. For review, pass
`--production-baseline-work-dir` with a new absolute path outside the checkout
and share only the redacted `production-baseline-evidence.json` alongside
the preflight verdict. A missing report is not a pass.
For an interactive run of `scripts/production_baseline_smoke.py`, add
`--progress` for fixed phase feedback on stderr; stdout remains the final JSON
evidence, and a progress message never substitutes for a passing report.
For an intermittent unit failure, explicitly add `--unit-test-diagnostics` in
a fresh work directory to retain bounded owner-only failure details. If the
suite times out with no summary, inspect the private `progress.json` for the
last observed case and the slowest finished cases. It is not a pass or proof
of the cause. Keep the unredacted failure log private.
See [private diagnostics](docs/production-baseline-evidence.md#private-unit-test-failure-diagnostics);
the option does not reduce the suite or extend its budgets.

For a source checkout, prepare the workspace once with Node 22.12+ and the
active Python runtime environment. The command installs the frontend lockfile,
generates API types, runs the frontend tests and type checker, builds the Vite
assets and checks their SHA-256 fingerprints.

```sh
python scripts/workspace_assets.py
```

A populated npm cache supports `python scripts/workspace_assets.py --offline`;
set `npm_config_cache` to select a specific cache. Start the static preview or
build wheels and source distributions after preparation. A wheel or published
sdist already carries the workspace and supports offline Python installation.
After an intentional frontend change, `npm run build --prefix web` refreshes
the release fingerprints. Review them with the source change and run
`npm run verify --prefix web`. CI builds the bundles from the current revision
and compares every released byte in the installed workspace.
See the [installed workspace guide](docs/installed-ui.md).
Use the [standalone contract export](docs/reference.md#standalone-json-schemas)
to inspect versioned response schemas. Run `python scripts/export_contracts.py`
to refresh the tracked contract fingerprints after an intentional model change.

Documentation tests protect the product/safety boundary and real, bounded
navigation paths, not one exact README phrase or the position of community
links. Keep missing/broken-link and removed-boundary fixtures failing when
changing copy. Package smoke markers should track the current implementation;
the JavaScript behavior tests must still prove promotion/deprecation conflict
guards and other operational outcomes after shared-handler refactoring.

For a bounded local investigation of SQLite read-only and writer concurrency,
run `python3 scripts/sqlite_lock_probe.py --iterations 1000`. It uses only a
temporary synthetic database; use `--temp-dir` with an existing writable
directory to select its filesystem. A run without an observed error is not a safety
guarantee. See the [service Doctor guide](docs/service-doctor.md) for the known
environment-specific failure and interpretation of the report. Installed wheel
users can run the same diagnostic as `skill2workflow sqlite-lock-probe`; package
qualification checks its report contract without treating either observed
outcome as proof of production storage safety.

For the local draft-input helper and packaged editor module, the focused drill
compiles a synthetic Skill and checks omitted, invalid, corrected and missing-
mapping input without a live provider:

```bash
PYTHONPATH=src python3 scripts/draft_input_ui_smoke.py
```

Package qualification also runs it through the isolated installed CLI with
source imports disabled, including all eight existing schema rejection reasons.
It now requires 26 actual checks, including seven detailed-mapping cases: four
runtime mapping failures, corrected success, private unknown-key redaction and
unsupported-version refusal. Two request-configuration cases load a missing
request and its corrected draft through the local 0.3.0 endpoint. Keep the default report unchanged, detailed
responses bound to the requested version, and option changes fenced like input
edits. Run `tests.test_editor_http_mapping_checks` and the complete Node suite.
The release-artifact job additionally requires the actual served module to
render those real basic and detailed reports through the Node regression suite:

```bash
python3 scripts/draft_input_ui_smoke.py --executable /path/to/installed/skill2workflow --browser-module-tests
```

This optional local flag is mandatory in that CI job; Node remains development
tooling only. Keep new browser modules in both the wheel data list
and the release artifact's strict public-member allowlist.

These module tests do not launch a browser. For native input, focus and
download behavior, use the [real-browser HTTP draft check](#real-browser-http-draft-check).

CI runs core tests on Python 3.10, 3.12 and 3.14. The supported floor uses
Ubuntu 24.04. The artifact job runs the installed quickstart and reuses its
qualified wheel environment for the remaining installed CLI and UI drills.
Each matrix entry also
runs the security-boundary, observability, and service restart-continuity
smokes, while a dedicated Python 3.14 job runs the backup, migration,
retention, cancellation, crash-recovery, scheduling, and Doctor gates. A green
unit suite therefore cannot hide a broken real-process or state-safety
boundary. Contributors may use any supported Python locally;
compatibility-sensitive changes should be reviewed against both matrix
endpoints.

Use a real interpreter for the supported floor, not only an AST grammar check:

```bash
PYTHONPATH=src python3.10 -m unittest discover -s tests -v
python3.10 scripts/quickstart_smoke.py --work-dir /tmp/skill2workflow-python310-quickstart --package-diagnostics
```

Use a fresh dedicated work directory and protect the optional private diagnostics.
Repeat relevant checks with the primary runtime as well. Local compatibility
evidence must identify the interpreter and host; a macOS run is not Linux CI
evidence or an upstream security-maintenance guarantee. Package qualification
and reproducible builds use the same virtual-environment defaults as
`python -m venv`: links on POSIX and copies on Windows, without system packages.
Keep the base interpreter available and stable for the duration of qualification.
Do not skip installed checks or enlarge deadlines to compensate for a broken
interpreter/build environment.

Parser changes must preserve the checked-in Checklist fixtures and exercise
the explicit `Workflow`/`Steps` fallback through `tests.test_process_steps`,
CLI/editor compilation, and installed-wheel qualification. The accepted
heading/list grammar is documented in [the Skill input boundary](docs/skill-input-boundary.md#explicit-process-sections).

Run `tests.test_skill_frontmatter` for identity isolation, quoted/commented
strings, block-scalar folding/chomping and fixed refusals. The installed
process-section drill now also requires the intended root name, decoded folded
description and unchanged source lines despite colliding nested metadata. The
documented [frontmatter subset](docs/skill-input-boundary.md#frontmatter-identity-and-text)
is not full YAML support; do not add constructors, alias resolution or a runtime
dependency as an incidental parser fix.

Run `tests.test_skill_compile_diagnostics` and `npm test --prefix web` for compiler
diagnostics and the editor’s source and input handling. The installed package
gate exercises 30 CLI/API recovery cases, including 12 diagnostic checks,
two legacy checks and 11 CLI checks. To check the installed JavaScript
bundle alongside these cases, run

```bash
python3 scripts/skill_compile_recovery_smoke.py --executable /path/to/installed/skill2workflow --browser-module-tests
```

Node is development qualification only, not a runtime dependency. Keep error
evidence source-free and preserve the library's fixed `ValueError` text.

The native workspace keeps raw JSON text until submission. Cover duplicate
and escape-equivalent keys, prototype-shaped keys, large integers, decimals
and negative zero when changing the parser. The HTTP precision test exercises
the same input across preflight, release and trigger requests.

Versioned Skill iteration is covered by `tests.test_skill_workflow_version` and
the installed-only package gate. Run the full synthetic two-version journey:

```bash
python3 scripts/skill_version_smoke.py
python3 scripts/skill_version_smoke.py --executable /path/to/installed/skill2workflow
```

It requires compile/export/repair, Bundle review, immutable publication and
version-pinned runs plus quickstart/local-helper evidence, with no live provider.
Keep the no-declaration `0.1.0` output and original source lines unchanged;
ordinary metadata must never become deployment version intent.

Run `tests.test_bundle_service_release` for the portable-archive handoff to an
authenticated service. Installed qualification exercises archive replacement,
both review pins, service policy, DSL transport bounds and immutable publication
against loopback fixtures; it needs no external service or credentials.

Run `python3 scripts/preflight_input_boundary_smoke.py` for canonical trigger-
input admission parity. Its `--executable /path/to/installed/skill2workflow`
mode uses only that actual CLI with source imports disabled. Wheel
qualification requires all eight checks: exact ASCII/UTF-8 limits, oversize
refusals, compact-number expansion, Bundle parity, unchanged run/audit inventory
after refusals and an exact-limit trigger reaching its human gate.

A separate Python 3.14 CI job also runs the local end-user journeys: the
customer-support Pilot, the three-scenario Pilot pack, explicit external
connector loading, and the installed-wheel quickstart. These drills use local
receivers and fixtures only; they do not call a live provider or require a
credential.

Optionally install the checkout in editable mode to use the `skill2workflow` console script:

```bash
python3 -m venv /tmp/skill2workflow-venv
/tmp/skill2workflow-venv/bin/python -m pip install --upgrade pip "setuptools>=77.0.1"
/tmp/skill2workflow-venv/bin/python -m pip install --no-build-isolation -e .
/tmp/skill2workflow-venv/bin/skill2workflow --help
/tmp/skill2workflow-venv/bin/skill2workflow --version
```

The version check should report the package version from the active
environment. It is useful for catching an unintended PATH or virtualenv
mismatch before reproducing a bug.

You can also run the package smoke helper, which builds a wheel, installs it
into a separate temporary virtual environment, and validates the installed
console script outside the checkout with source-import paths disabled:

```bash
python3 scripts/package_smoke.py --work-dir /tmp/skill2workflow-package-smoke
python3 scripts/reproducible_build.py --work-dir /tmp/skill2workflow-reproducible-build
```

The same run emits `release-artifact-manifest.json` and
`release-artifact-sbom.json`, public value-free archive/member integrity and
SPDX inventory companions for release review. The CI artifact gate requires both
parts of the Python 3.14 qualification to pass on the same wheel.

For a packaged data change, record the new complete layout in
`scripts/release_manifest.py` and run `tests.test_release_manifest`.
Keep historical layouts intact: a previously generated receipt must still
[verify](docs/release-artifact-manifest.md#check-a-downloaded-wheel), while
neither package gate should accept old assets in a build of today's checkout.

The reproducible-build command separately builds the wheel twice with a fixed
epoch and writes `reproducible-build.json`; it proves equality for the current
checkout and toolchain without signing or publishing the artifact. It uses the
same optional offline wheelhouse as package smoke, but requires a separate
dedicated work directory. Both checks build without reusing `build/lib` and
compare the wheel's runtime modules and data files to your working tree.
If an older unmarked directory is refused, keep it
and choose a new path; see the [reproducible build guide](docs/reproducible-builds.md).

On Linux, run the systemd smoke with `--systemd-analyze-verify` to exercise the
host parser against the generated unit. This check never installs, enables, or
starts a service; the same verification runs in the Linux CI job.

For the single-service Docker path, use a local Linux Docker Engine and a
non-root operator account:

```bash
python3 scripts/docker_service_smoke.py
```

This builds the wheel-backed image, creates only a temporary private
workspace, verifies the actual container mount and user boundary, checks
service readiness and authenticated go-live, proves an offline backup,
verification, and fresh restore without mounting credentials, then restarts
the original and restored states separately to prove go-live and SQLite file
continuity. It never contacts a live
connector provider.
The restored-copy stage also confirms a loaded recurring-dispatch hold,
unchanged due schedule and explicit enabled restart. It checks that editing
only the file cannot masquerade as a held process. Private review copies leave
the normal service configuration unchanged. Before running the real Linux
drill, run `PYTHONPATH=src python3 -m unittest tests.test_docker_dispatch_hold tests.test_docker_self_host -q`;
mocked checks do not replace the installed container exercise.
The dedicated Linux CI job runs the same drill. See the
[Docker self-hosting guide](docs/docker-self-host.md) for deployment commands.

CI runs the security, observability and service boundary drills through its
unittest shards. Run any of the drills directly when investigating a failure.

```bash
python3 scripts/security_boundary_smoke.py --work-dir /tmp/skill2workflow-security-ci
python3 scripts/observability_smoke.py --work-dir /tmp/skill2workflow-observability-ci
python3 scripts/observability_rules_smoke.py
python3 scripts/observability_dashboard_smoke.py
python3 scripts/service_boundary_smoke.py --work-dir /tmp/skill2workflow-service-boundary-ci
python3 scripts/service_soak_smoke.py --work-dir /tmp/skill2workflow-service-soak-ci --cycles 3 --triggers-per-cycle 6
# Full production-baseline evidence is release-scoped and repeats the suite.
python3 scripts/production_baseline_smoke.py --work-dir /tmp/skill2workflow-production-baseline-ci
```

The CI recovery and state-safety gate can be reproduced locally as one isolated
sequence:

```bash
python3 scripts/backup_restore_smoke.py --work-dir /tmp/skill2workflow-backup-ci
python3 scripts/state_upgrade_smoke.py --work-dir /tmp/skill2workflow-state-upgrade-ci
python3 scripts/retention_smoke.py --work-dir /tmp/skill2workflow-retention-ci
python3 scripts/cancellation_smoke.py --work-dir /tmp/skill2workflow-cancellation-ci
python3 scripts/interrupted_recovery_smoke.py --work-dir /tmp/skill2workflow-interrupted-ci
python3 scripts/schedule_smoke.py --work-dir /tmp/skill2workflow-schedule-ci
python3 scripts/recurring_scheduler_smoke.py --work-dir /tmp/skill2workflow-recurring-scheduler-ci
python3 scripts/service_doctor_smoke.py --work-dir /tmp/skill2workflow-service-doctor-ci
```

Use a separate, disposable work directory outside the checkout for each drill.
The drills that take `--work-dir` above accept a new or empty directory. They
reset only a directory carrying their own safety marker and refuse another
run holding its lock. The systemd unit drill follows the same rule. Old,
unmarked outputs are left intact; use a new path instead of adding a marker
manually. Keep the directory and its parent stable, and do not run a standalone
drill in a child directory of an active baseline bundle. The recovery gate
uses no live providers, credentials, or host service manager.

To reproduce the local user-journey CI gate:

```bash
python3 scripts/pilot_playbook_smoke.py --work-dir /tmp/skill2workflow-pilot-ci
python3 scripts/pilot_scenario_pack_smoke.py --work-dir /tmp/skill2workflow-pilot-pack-ci
python3 scripts/external_connector_smoke.py --work-dir /tmp/skill2workflow-external-connector-ci
python3 scripts/quickstart_smoke.py --work-dir /tmp/skill2workflow-quickstart-ci
python3 scripts/authoring_delivery_smoke.py --work-dir /tmp/skill2workflow-authoring-delivery-ci
```

These commands exercise only local deterministic fixtures and an isolated
installed wheel. They are evidence for the documented user journeys, not a
claim of live-provider reliability or hosted service operation.

For a change to a bundled source Skill, run `tests.test_example_skill_cli` and
`tests.test_examples`. They compare the installed CLI's source output with the
checked-in Markdown and the compiled DSL with its fixture; the former suite
also runs against the wheel during package qualification.

Run a fresh-checkout CLI smoke:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli compile examples/skills/approval-flow/SKILL.md -o /tmp/skill2workflow-workflow.json
PYTHONPATH=src python3 -m skill2workflow.cli validate /tmp/skill2workflow-workflow.json --format json
PYTHONPATH=src python3 -m skill2workflow.cli visualize /tmp/skill2workflow-workflow.json -o /tmp/skill2workflow-litegraph.json
PYTHONPATH=src python3 -m skill2workflow.cli write-back /tmp/skill2workflow-workflow.json /tmp/skill2workflow-litegraph.json -o /tmp/skill2workflow-edited-workflow.json
```

Run the local executor:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli run /tmp/skill2workflow-workflow.json --state-dir /tmp/skill2workflow-state
```

The sample workflow pauses at a human gate. Resume it with the returned run id:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli resume <run_id> --state-dir /tmp/skill2workflow-state
```

Run the deterministic local scheduled-trigger smoke:

```bash
python3 scripts/schedule_smoke.py --work-dir /tmp/skill2workflow-schedule-loop29
```

For durable recurring schedule, runtime service, or scheduler lease changes, run:

```bash
python3 scripts/recurring_scheduler_smoke.py --work-dir /tmp/skill2workflow-recurring-scheduler-loop43
```

For backup, restore, SQLite state layout, or recovery changes, run:

```bash
python3 scripts/backup_restore_smoke.py --work-dir /tmp/skill2workflow-backup-restore-loop44
```

For changes to [offline backup readiness](docs/backup-restore.md#check-readiness-without-a-running-service)
or backup before lease takeover, also run the interrupted-recovery drill below.
It checks the live lease refusal, real expiry, and first takeover on a copy.
The optional `backup-readiness --format text` must retain the same report and
exit statuses without touching state. Run `tests.test_backup`,
`tests.test_backup_docs` and `tests.test_cli_startup`; the package gate also
requires the held/released, legacy and unavailable/interrupted text cases
against the installed code.
For Quickstart's pre-service backup boundary, run `tests.test_quickstart_docs`
and the four `InstalledQuickstartTests` cases covering backup readiness,
guarded restore, failed scheduler initialization and workspace replacement.
These same cases are mandatory in isolated wheel qualification; no service or
decision may be needed just to make the new workspace backup-ready.
For [recurring-dispatch holds](docs/service.md#hold-automatic-recurring-dispatch-during-a-cutover),
the backup/restore drill checks that due work stays untouched until an enabled
restart; also run `tests.test_service_config_reads` and `tests.test_telemetry`.
For the running-process hold confirmation, run `tests.test_configured_go_live`;
the same drill rejects a file-only pause edit after the enabled restart.

For state layout identity, upgrade, migration, cutover, or rollback changes, also run:

```bash
python3 scripts/state_upgrade_smoke.py --work-dir /tmp/skill2workflow-state-upgrade-loop45
```

For service metrics, route classification, or operational logging changes, also run:

```bash
python3 scripts/observability_smoke.py --work-dir /tmp/skill2workflow-observability-loop46
```

For retention policy, state disposal, or retained-copy cutover changes, also run:

```bash
python3 scripts/retention_smoke.py --work-dir /tmp/skill2workflow-retention-loop47
```

For run lifecycle, cancellation, retry safe-point, or concurrent service changes, also run:

```bash
PYTHONPATH=src python3 -m unittest tests.test_cancellation tests.test_cancellation_docs -v
python3 scripts/cancellation_smoke.py --work-dir /tmp/skill2workflow-cancellation-loop48
```

For service ownership, lease takeover, crash recovery, or stale-writer fencing changes, also run:

```bash
PYTHONPATH=src python3 -m unittest tests.test_interrupted_recovery tests.test_interrupted_recovery_docs -v
python3 scripts/interrupted_recovery_smoke.py --work-dir /tmp/skill2workflow-interrupted-loop49
```

Open the web editor after the one-time workspace preparation above:

```bash
python3 -m http.server 4173
```

Then visit:

```text
http://localhost:4173/web/
```

Generate a control-plane snapshot and inspect it locally:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli control-snapshot --state-dir /tmp/skill2workflow-control -o /tmp/skill2workflow-control-snapshot.json
```

Then visit:

```text
http://localhost:4173/web/control.html
```

### Installed browser qualification

Build and install the candidate wheel into an isolated virtual environment.
From the checkout, install the pinned development tools, launch the packaged
UI on an ephemeral loopback port and exercise the offline editor in Chromium.

```bash
npm ci --prefix web
web/node_modules/.bin/playwright-cli install-browser chrome
/path/to/wheel-venv/bin/python -I scripts/editor_http_browser_smoke.py --playwright-cli web/node_modules/.bin/playwright-cli --bundle-handoff
```

The browser imports a workflow, checks two input preflights, edits an HTTP
action, inserts a node and reroutes its transition. It downloads three DSL
and LiteGraph pairs. The installed CLI checks their wiring, writes the edited
graph back, validates the result and, with `--bundle-handoff`, packs and reviews
the final candidate. See [the installed workspace guide](docs/installed-ui.md).

## Contribution Lanes

Good first contribution lanes for developers:

- Parser coverage for real-world `SKILL.md` formats
- Workflow node types and compiler rules
- Validator improvements and JSON Schema coverage
- LiteGraph node UI and allowlisted write-back fields
- Executor policies such as retry, timeout, and checkpoint behavior
- Connector manifests and example connectors
- Example workflows for sales, approvals, customer service, risk review, and operations analysis
- Documentation and enterprise adoption guides
- Portable Workflow DSL bundles and reproducible example artifacts

Before changing behavior, read:

- `docs/README.md`
- `ROADMAP.md`
- `HARNESS.md`
- `SECURITY.md`
- `SUPPORT.md`
- `GOVERNANCE.md`
- `CODE_OF_CONDUCT.md`
- `docs/credential-boundary.md`
- `docs/workflow-dsl-contract.md`
- `docs/workflow-dsl-compatibility.md`
- `docs/stability.md`
- `docs/authoring.md`
- `docs/release-process.md`

## Change Rules

- Keep changes scoped to one closed loop.
- Add tests before changing parser, compiler, executor, validator, visualizer, storage, connector, or CLI behavior.
- Keep Workflow DSL as the execution truth source.
- Do not make LiteGraph JSON authoritative for execution.
- Preserve published workflow immutability.
- Do not commit secrets, credentials, private keys, cookies, production authorization headers, or customer data in Workflow DSL or LiteGraph fixtures.
- Avoid runtime dependencies unless they directly support a spec-backed capability.
- Update docs and examples when user-facing behavior changes.
- Add user-visible changes to the `Unreleased` section of `CHANGELOG.md` without choosing a release version in an ordinary feature PR.

## Connector Example Safety

Connector examples should be deterministic and safe from a fresh checkout. Prefer local endpoints such as `http://127.0.0.1` or documented placeholders such as `<redacted>`, `REDACTED`, `placeholder`, `example-token`, and `token-placeholder`.

Connector manifest changes must follow the extension contract in `docs/connectors.md`. Add or update manifest contract tests when changing connector registry metadata. Do not add product-specific SaaS connector packages, dynamic plugin loading, OAuth flows, hosted credential stores, or connector marketplaces without a dedicated roadmap loop.

Run the committed-fixture secret hygiene check before opening connector or example PRs:

```bash
python3 scripts/secret_hygiene.py examples/workflows
python3 scripts/secret_hygiene.py --repository-root .
```

The focused command catches obvious secret-like keys and values in committed
JSON fixtures. Repository mode enumerates tracked files plus unignored local
candidates, rejects private state, credential files, key material, and media
outside `docs/assets`, then scans allowed JSON. Findings never echo suspected
secret values. These checks are guardrails, not replacements for review.

## Pull Request Checklist

Before opening a PR:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 -m py_compile src/skill2workflow/*.py
python3 scripts/package_smoke.py --work-dir /tmp/skill2workflow-package-smoke
python3 scripts/reproducible_build.py --work-dir /tmp/skill2workflow-reproducible-build
python3 scripts/secret_hygiene.py examples/workflows
python3 scripts/secret_hygiene.py --repository-root .
git diff --check
```

For Workflow DSL or visualizer changes, also run:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli validate examples/workflows/approval-flow.workflow.json --format json
PYTHONPATH=src python3 -m skill2workflow.cli validate examples/workflows/http-connector.workflow.json --format json
PYTHONPATH=src python3 -m skill2workflow.cli visualize examples/workflows/http-connector.workflow.json -o /tmp/http-connector.litegraph.json
```

For trigger, schedule, connector, or control-plane changes, also run:

```bash
python3 scripts/schedule_smoke.py --work-dir /tmp/skill2workflow-schedule-loop29
```

For recurring schedule or service coordination changes, also run:

```bash
python3 scripts/recurring_scheduler_smoke.py --work-dir /tmp/skill2workflow-recurring-scheduler-loop43
```

For backup, restore, SQLite state layout, or disaster-recovery changes, also run:

```bash
python3 scripts/backup_restore_smoke.py --work-dir /tmp/skill2workflow-backup-restore-loop44
```

For state upgrade or migration changes, also run:

```bash
python3 scripts/state_upgrade_smoke.py --work-dir /tmp/skill2workflow-state-upgrade-loop45
```

For metrics or operational log changes, also run:

```bash
python3 scripts/observability_smoke.py --work-dir /tmp/skill2workflow-observability-loop46
```

For retention or disposal changes, also run:

```bash
python3 scripts/retention_smoke.py --work-dir /tmp/skill2workflow-retention-loop47
```

For cancellation behavior or service concurrency changes, also run:

```bash
python3 scripts/cancellation_smoke.py --work-dir /tmp/skill2workflow-cancellation-loop48
```

For interrupted-run recovery or execution fencing changes, also run:

```bash
python3 scripts/interrupted_recovery_smoke.py --work-dir /tmp/skill2workflow-interrupted-loop49
```

For release PRs, run the release preflight with the target version and notes:

```bash
PYTHONPATH=src python3 scripts/release_preflight.py --version <version> --notes docs/releases/v<version>.md --dry-run
```

Before that command, move the finalized entries from `Unreleased` into the
matching dated version heading in `CHANGELOG.md`. A version bump remains a
separate maintainer decision.

For docs-only changes, the full test suite should still pass unless the PR description explains why local verification was not possible.

PR descriptions should include:

- What changed
- Why it changed
- User or contributor impact
- Validation commands and results
- Any compatibility or migration notes

## Issue Reports

Use the GitHub issue templates for:

- Bugs
- Feature requests
- Real-world workflow examples

Workflow examples are especially useful when they expose where standard Agent skills need stronger execution control.
