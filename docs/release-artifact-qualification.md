# Release Artifact Qualification

Loop 50 turns installability into release evidence. The qualification builds a
real wheel from the source tree, installs that wheel into a separate virtual
environment, and runs the installed product from a directory outside the
repository.

## Evidence Command

```bash
python3 scripts/package_smoke.py --work-dir /tmp/skill2workflow-package-smoke
```

Choose a new or empty dedicated work directory. The qualifier creates a private
`.skill2workflow-package-smoke` safety marker; a non-empty directory must have
that exact regular-file marker before reset or reuse. `--no-reset` does not
bypass admission or make managed build outputs read-only. Roots, the home
directory and its ancestors, repository ancestors/descendants, target symlinks
and invalid/symlink markers are refused before any environment is cleared.
New/adopted directories use `0700` and markers `0600` on POSIX.

The runner also holds an exclusive local-process lease on the owner-only
`.skill2workflow-smoke.lock` for the entire qualification. A second participating
runner receives `smoke work_dir is already in use` before clearing environments
or building, including with `--no-reset`. Reset preserves the directory, marker
and lock inode; lock-file presence alone is not proof of a live owner. Do not
delete the lock to force a retry. Failure to acquire or confirm release fails
the qualification rather than falling back to an unlocked run.

Old unmarked evidence directories are never auto-adopted or deleted. Use a
fresh unused path, or inspect/protect their contents before manual cleanup;
never stamp an unrelated folder to force acceptance. Keep the selected target
and trusted parent stable, without nonparticipating writers. Output consumers
must hold the same `smoke_workspace_session(..., reset=False)` lease or be kept
separate from resets. Do not reuse another active drill's managed subdirectories.
The lease coordinates cooperating local processes, not distributed/NFS users,
manual lock removal or malicious path replacement. Marker checks prevent
accidental reset, not hostile concurrent changes.
The source-only directory guard is loaded from this checkout without importing
product runtime modules into the qualifier; installed checks still execute
against the isolated wheel with source imports disabled.

### Check build tools before an offline run

The product wheel declares its default dependencies from `requirements-runtime.in`.
The transitive lock in `requirements-runtime.txt` includes wheel hashes and
Python version markers. Prepare binary wheels on a connected machine with
the target operating system, architecture and Python version.

```bash
wheels="$HOME/.cache/skill2workflow/build-wheels"
mkdir -p "$wheels"
python3 -m pip download --only-binary=:all: --no-deps --dest "$wheels" "pip>=23.1" "setuptools>=77.0.1"
python3 -m pip download --only-binary=:all: --require-hashes --dest "$wheels" -r requirements-runtime.txt
```

Copy the directory to the offline host if needed. Before starting the full
suite, set its **absolute path** and check it with that host's interpreter:

```bash
export SKILL2WORKFLOW_BUILD_WHEELHOUSE="$HOME/.cache/skill2workflow/build-wheels"
python3 scripts/package_smoke.py --check-build-tools "$SKILL2WORKFLOW_BUILD_WHEELHOUSE"
```

The build requires pip 23.1 or later to pass separate setuptools build options;
this is a qualifier requirement, not a runtime dependency. The check installs
both tools in a disposable virtual environment, checks
their dependencies and imports the build backend. Success prints the two
installed versions as JSON. A missing wheel or incompatible version fails
without building the project, resetting a smoke workspace or changing the
wheelhouse. Replace the missing or incompatible wheels and repeat the check.

With the variable still exported, run the normal package command above, the
[fixed-epoch reproducible build](reproducible-builds.md), or the full unit
suite. Both release gates and the nested Quickstart qualification use the same
wheelhouse. Their packaging commands ignore pip configuration, package indexes
and the pip cache; the build-tool installer considers only regular local pip
and setuptools wheel files, never source archives or links from HTML. Keep
these trusted files unchanged between precheck and build. This is a build
tool availability check, not wheel authentication or a replacement for the
installed product checks. Unset the variable to restore normal pip behavior.

### Share one release across independent runners

For a Git checkout, prepare the workspace once with
`python scripts/workspace_assets.py`, or pass `--offline` with a populated npm
cache. The published sdist carries the prepared bundles and their fingerprints.
Its wheel can be built with only Python and the local build-tool wheels.

CI builds the locked browser sources once per run and supplies those checked
bytes to the Python jobs. Each independent wheel build checks the JavaScript
fingerprints. CI compares two fixed-epoch builds, then uses the first verified wheel to
prepare the release. The artifact contains `wheelhouse/`, the release manifest
and the SPDX inventory. The wheelhouse includes the runtime lock and CycloneDX
inventory. Each consumer checks the project sources and public assets against
the wheel, verifies the supplied receipts, and installs into a fresh environment
with disabled indexes and cache.

```bash
python scripts/package_smoke.py --prepare-wheel /path/to/product.whl --work-dir /tmp/prepared-release
python scripts/package_smoke.py --from-release /tmp/prepared-release --work-dir /tmp/full-qualification
python scripts/package_smoke.py --from-release /tmp/prepared-release --install-only --work-dir /tmp/installed-drills
```

Full qualification executes the installed CLI, recovery, artifact, and static
asset checks. The shorter installation path provides the same wheel and locked
dependencies to independent browser and enterprise tests. Set
`SKILL2WORKFLOW_QUICKSTART_RELEASE` to the prepared directory to run full
qualification and the installed quickstart against that release. Each consumer
needs its own writable work directory and a matching platform and interpreter.

CI runs the runtime and operator portions of qualification on independent
runners. The operator job also completes the installed Quickstart. Each job
publishes its scope and the installed wheel's SHA-256 in a qualification
receipt. The release artifact gate requires both jobs to pass and verifies that
both receipts name the same wheel. The local command above runs the full suite.

### Installed evidence

The qualifier builds the application wheel in `build-venv` and downloads
the platform's locked runtime wheels into `wheelhouse/`. It installs the
entire set with `--no-index --require-hashes` into the isolated `venv`,
runs `pip check`, then exercises the installed console script. It compares
the installation report against every wheel archive's SHA-256 before writing
the deterministic CycloneDX 1.6 inventory to `wheelhouse/bom.cdx.json`.

Copy the complete `wheelhouse/` to a matching offline target. After checking
the lock and SBOM from your qualified build, install into a fresh environment.

```bash
python3 -m venv runtime
runtime/bin/python -m pip install --no-index --find-links ./wheelhouse --require-hashes -r wheelhouse/requirements.txt
runtime/bin/python -m pip check
runtime/bin/skill2workflow --version
```

The lock and BOM cover the default runtime. Optional `postgres`, `oidc` and `otel`
extras require a wheelhouse qualified with the chosen extras.

The two environments are created in parallel in separate directories. Both
must finish successfully before build-tool installation begins. Both follow
`python -m venv` platform defaults: POSIX links preserve standalone
interpreter shared-library paths, while Windows keeps copies. System site
packages stay disabled, and the base interpreter must remain stable and
available while qualification runs. This is a build-environment compatibility
choice, not a weaker installation/source-isolation check or a self-contained
Python distribution promise. Environment failures still fail the gate.

Runtime checks execute under `PYTHONNOUSERSITE=1` with `PYTHONPATH` removed.
They run from `isolated/`, not from the checkout, and verify package metadata,
workflow validation, production-module imports, and help for the minimum
release command set: publish/run, service, recurring dispatch, backup/restore,
state upgrade, retention, cancellation, and operator snapshot export.
Every required command still runs through the actual installed executable.
The read-only `--help` checks run in batches of at most four; a failed batch
drains its started jobs without admitting the next batch. One later batch
runs six jobs with at most three active: two installed runtime test partitions,
release preflight, trigger recovery, HTTP assertions, and Skill HTTP actions.
The partitions enumerate the same ordered inventory and run alternating,
non-overlapping cases. A missing result, skipped test, duplicate test ID, or
failed test fails the gate. The long runtime and trigger-recovery jobs start
first. Their patches, temporary state and owned provider fixtures are isolated;
shared installed assets and source inputs are read-only.
The help and runtime batches do not overlap. All six jobs drain, including
after failure, before later authoring/input checks start. Each UI journey
retains its existing per-request helper startup and port-selection behavior.
Every original test remains required exactly once.
This bounds admitted qualification jobs, not all OS processes or memory; each
drill/test retains its existing owned descendants and per-command behavior.
Exceptions or incomplete results fail the gate, and
the workspace lease stays held until the worker contexts finish. This reduces
startup/wait overhead without changing Quickstart's existing 60-second package
budget or claiming a wall-clock guarantee under arbitrary load.
When reproducing an intermittent failure through the checkout Quickstart drill,
opt-in [private package diagnostics](quickstart.md#private-package-failure-diagnostics)
retain bounded raw stderr and a fixed-field outcome without changing this gate.
These non-redacted local logs are not release artifacts or safe upload bundles.
The installed boundary also runs all nine CLI startup cases in fresh isolated
processes: offline authoring success/refusals must avoid loading service,
execution and state modules, while later real execution and existing CLI patches
still work. Required HTTP binding/credential helpers remain normal dependencies;
no wall-time threshold or new authorization boundary is inferred from imports.
The same installed gate checks decoded non-object Workflow roots in JSON and
text validation, requiring the fixed `workflow_not_object` refusal, null JSON
schema version, unchanged input bytes and no files added beside the input.
Valid, missing-schema and unsupported-schema object reports must still match
the validator exactly. File decode failures keep their separate stderr path.
It also runs every `WorkflowStructureTests` case against installed code:
graph-field shape diagnostics, unchanged string/null compatibility and topology,
CLI refusal without input replacement, preflight before transport/credentials,
JSON/SQLite publication without artifacts/records/runs/audit, and an actual
loopback validation response with fixed codes and node ordinals only. This
does not constitute full JSON Schema validation or expand runtime dispatch.
The compiler/editor code-inventory regression remains strict about literal
compiler codes and the fixed browser allowlist. Contributor browser-module
checks also cover recognized shape reasons, unknown-code fallback, blocked
invalid downloads and corrected current results; no Node runtime dependency
is added to normal package installation or the Python-only qualification gate.
The entire `WorkflowMetadataTests` class is required as well. It checks fixed
metadata errors and paths, required versus optional fields, literal Unicode
identity and open extension metadata, both CLI validation formats and untouched
source, rejection before CLI JSON/SQLite state initialization, preflight and
explanation refusals, and JSON/SQLite publication without invalid artifacts,
records, runs or audit. Valid publication must retain exact string identities
and extension metadata while copying status to published. The existing metadata
error code and editor allowlist remain unchanged.
`CliPublicationAdmissionTests` runs in full against installed code, plus the
corrected existing authoring-tamper CLI case whose absence assertion now executes
before temporary-directory cleanup. JSON/SQLite checks cover bad raw sources,
verified-set and Bundle refusals before publisher construction, unchanged input
and existing destinations, successful/idempotent publication without execution,
and retained final control-plane validation after a CLI precheck. Missing input
must be diagnosed as a file, not a run. No later storage rollback is inferred.
The full `CliJsonFileTests` class is required too: real FIFO and post-stat FIFO
substitution must refuse in bounded child processes, while regular-file links
and JSON types remain compatible. Exact 8 MiB input, descriptor-size and read
growth bounds, path/link replacement, same-size in-place changes, disappearance,
and descriptor closure across success/read/decode failures are checked against
installed code. The existing no-skip gate still applies; this qualification
uses platforms with the required named-pipe/nonblocking primitives. It makes
no general filesystem deadline or hostile-writer snapshot claim.
The installed `PreflightStdinTests` separately compare file and opt-in stream
input across all local preflight profiles. They cover a real piped command,
a literal file named `-`, the exact raw byte limit, short reads, invalid
input and interruption without producing a readiness verdict.
The full 11-case `JsonValueBoundaryTests` class is also required against the
wheel. It covers fixed finite/UTF-8 workflow refusals, cycles and unsupported
objects, retained schema diagnostics, CLI refusal before JSON/SQLite state,
overflow literals and valid Unicode/numbers, unchanged artifact bytes, trigger
copy compatibility and rejection before key/run/audit admission, corrected
same-key retry, invalid publication without artifacts or records, and literal/
mapped outbound HTTP body refusal before credentials/transport with unchanged
valid request bytes. Exact test-count and no-skip requirements are retained;
this does not qualify migration or replay of historical invalid data.
The entire seven-method `JsonDuplicateAdmissionTests` class is mandatory too.
It checks equal/nested/escaped duplicate fields, unique-key order and decoded
types, raw workflow refusal before JSON/SQLite state, write-back preservation,
checksum-matched Bundle and every authoring member, verified-load/publication
refusals and explicit source repair retaining all original backup bytes.
Known invalid-JSON codes and no-skip/exact-count gates remain unchanged; runtime
historical readers and already-decoded caller dictionaries are out of scope.
The full `HttpJsonAdmissionTests` class is mandatory against installed code.
It covers direct Webhook rejection, a real authenticated waiting gate that is
not consumed by a repeated decision, service trigger/release/preflight refusal,
local compilation/validation and live-proxy refusal without forwarding, corrected
requests, valid types/scopes and a checked inventory of HTTP JSON readers.
Duplicate exceptions retain no source document or submitted key/value. This
qualifies fresh request admission, not historical-state rewriting or provider
exactly-once behavior.

The full `ApprovalConcurrencyTests` class is also mandatory. Deterministic
barriers verify stale waiting-snapshot refusal without a repeated effect,
the earlier control-to-executor handoff through actual overlapping authenticated
requests without approving the next gate, snapshot copying/run identity,
same-executor overlapping invocation cleanup followed by real SQLite takeover,
timeout identity cleanup, multi-gate advancement and failed-audit repair in
JSON/SQLite, and the existing authenticated HTTP conflict response. All owned
threads and synthetic connector effects are bounded; no live provider or
exactly-once claim is involved.

The installed gate also runs the full `LegacyWaitingAuditTests` class. It
checks complete and interrupted historical batches in JSON and SQLite, and
verifies that conflicting evidence leaves the run untouched and returns
HTTP 409. Use the separate two-checkout probe for a real old writer.

The full `ApprovalPreconditionTests` class is required too. It checks a real
concurrent WAL writer against the compact read snapshot, actual guarded service/
client/CLI decisions, stale and repeat-node sequence refusal without effects,
fixed optional serialization and legacy bytes, invalid values before token/run
access, strict HTTP null/type/range rejection, bound audit retry/current-gate
semantics and the existing atomic handoff fence. No web-console adoption or
new report/DSL schema is implied by these installed checks.

The full `ConsoleApprovalPreconditionTests` class separately requires exact
guarded and legacy proxy bytes, token hiding, invalid/duplicate guard refusal
before forwarding, fixed upstream refusal without downgrade and a real service
stale-view race that never consumes the later gate. The Node control-action
suite covers matching loaded evidence, reviewed-ordinal capture, confirmation
ownership, disabled/recovery descriptions and existing unknown-outcome fences.

The full `QuickstartApprovalPreconditionTests` class is also mandatory. A real
compiled two-gate Skill proves that the emitted local approval argv works once
and cannot approve/reject a later gate. Freshly reviewed rejection, unchanged
legacy forwarding, value-free pre-state/credential refusals and missing-waiting-
evidence cleanup run against the installed code. The existing 22-check native
Quickstart drill independently inspects the actual installed waiting event,
checks exact generated argv, and executes the emitted approval/rejection argv
for the bundled and input-aware journeys instead of reconstructing unbound
commands. No response field, check, no-skip rule or deadline is removed.

The full `LocalRunReviewTests` class is mandatory too: raw CLI compatibility,
redaction and waiting ordinals, no-initialization/no-full-state/no-JSON-import
reads, fixed missing/unsafe/corrupt state refusals, explicit read-only URI opens
on reserved/Unicode paths, database-level write refusal, bounded 50-event and
64 KiB output, coherent concurrent WAL evidence and actual emitted Quickstart
inspection. The native 22-check journey executes that `inspect_run` argv and
compares its waiting ordinal to independent full-state evidence. Existing
commands and response schemas remain unchanged; a local read does not claim a
cross-database backup snapshot or hostile path-replacement defense.
The class also corrupts the selected SQLite event tail and requires fixed local
and authenticated-service refusals. It covers missing and misnumbered rows,
non-object payloads, summary-count mismatches and sparse legacy state. Damage
outside the bounded selected tail is not claimed as detected by this check.
The same installed class also requires fixed local and authenticated-service
refusal when summary/run-row metadata or selected event payload/index metadata
disagree, including missing run/summary rows. A valid missing run remains not
found. This comparison does not authenticate the database or read full state.

`InterruptedWorkspaceTests` also runs in full: the imported installed workspace
guard must accept the recovery kind, and isolated repository-script probes must
refuse unrelated/symlink/forbidden targets, preserve live-runner canaries, keep
private markers, reset only owned outputs and fail rather than print passing
JSON when release cannot be confirmed. Script probes stop before provider
startup and do not import source modules into the parent interpreter. This
qualifies repository tooling and its shared installed guard, not an installed
recovery CLI command; the real nine-check crash drill remains a separate gate.

`ProductionBaselineWorkspaceTests` runs in full as well. It exercises the
wheel's baseline marker and lock through the repository runner, including an
actual competing process during checks and report publication. Old valid marker
bytes remain accepted; target/marker symlinks cannot reset evidence, and a
failed release cannot print a successful verdict. This is workspace-boundary
qualification, not a replacement for the actual 19-check baseline bundle.

`ServiceSoakWorkspaceTests` also runs in full against the wheel's shared
workspace guard. Repository-script probes cover legacy marker compatibility,
target/marker symlink refusal, an independent busy contender, lifetime
ownership and unconfirmed-release refusal. The actual service-soak cutover
drill remains a separate real-process check.

Installed retention checks also require explicit parent-connection URI handling,
read-only run-database attachment under reserved/Unicode paths, source/protected
state preservation, and cancelled/interrupted ledger disposal. These real
copy-on-write cases must run in the installed interpreter, not merely appear
in command help; SQLite build defaults must not hide a missing URI flag.
The mandatory HTTP assertion journey also runs all ten real loopback cases
through that installed CLI. It checks ordinary matches/failures, exact numeric
equality, precision/underflow refusals, successor suppression and identical
persisted SQLite results, plus three source-precision refusals without output
replacement or network access. Earlier two/eight-case results no longer qualify it;
see [HTTP JSON assertions](http-json-assertions.md).
The installed command set also includes the protected `service-resume`,
`service-cancel`, redacted `service-show`, bounded `service-runs`, bounded
`service-run-page`, bounded
`service-audit-events`, bounded
`service-recurring-schedules`, bounded `service-recurring-dispatches`, bounded
`service-workflow-artifacts`, bounded `service-backup-readiness`, bounded
`service-backup-inventory`, bounded `service-backup-inventory-page`, bounded
`service-backup-retention-plan`, bounded
`service-retention-readiness`, bounded
`service-operational-readiness`, bounded
`service-probe`, bounded `service-wait`, bounded `service-audit-integrity`, bounded
`service-runtime-info`, protected
`service-workflow-release-preflight`, protected `service-workflow-publish`, protected
`service-workflow-promote`, protected
`service-workflows`, protected
`service-workflow-diff`, protected
`service-workflow-deprecate`, protected
`service-trigger`, protected
`service-schedule-enable`, `service-schedule-disable`,
`service-recurring-schedule-get`, `service-recurring-schedule-add`, `service-recurring-schedule-update`,
`service-recurring-schedule-update-receipt`,
`service-recurring-schedule-delete`, and
owner-only `service-support-bundle` operator
clients.

Each help check remains a separate invocation of the installed console script.
Help, version and argument-parser refusals defer execution/service imports;
passing those probes is not evidence that the runtime works. Qualification
retains explicit production-module imports and real installed command checks,
without cached help, omitted checks or expanded deadlines.

Installed workspace checks replace the root during service setup and the
Quickstart handoff, verify no replacement is deleted or reported as success,
and test Ctrl+C with both confirmed and unconfirmed cleanup.
The guided terminal handoff checks real POSIX argument parsing with spaces,
Unicode and shell punctuation, executes the redacted inspection and both
guarded decision choices, and checks refusal before provisioning if a path
cannot be shown safely. Text preview retains the JSON preflight exit status
and creates no workspace or decision commands.
The installed Service Doctor checklist keeps fixed guidance and JSON exit
parity, and the listener probe is checked against an active service listener,
a restart with a connection in `TIME_WAIT`, and a failed listen that must
close its socket.
The installed configured-instance go-live check starts two disposable
workspaces with the same port and token. It rejects the wrong state directory,
accepts the configured one, and refuses legacy or stale acknowledgements.
Installed checks also refuse contradictory readiness reports on both paths,
reject duplicate reply fields, and exercise a real service draining during the
aggregate check without reporting ready.
The live audit scan fixture uses a temporary WAL database so an independent
writer really commits between pages. It verifies the commit and the second
page read: a writer timeout returning the same public refusal is not a pass.
The installed tests also create a real backup and restore with a published
workflow and waiting run. They verify its checksum, saved receipt and waiting
sequence after restart and restore, then complete the same run on the restored
copy without changing the original state. This is not a substitute for the
[Linux Docker gate](docker-self-host.md), which separately verifies the
actual container mounts.
Installed local backup-readiness checks also cover optional terminal guidance
against real held/released leases and legacy state, preserving default JSON,
exit statuses, source bytes and value-free failure/interruption output.
New Quickstart workspaces additionally prove pre-service backup readiness and
guarded restore of their unchanged waiting gate, no lease or dispatch, failed
initialization cleanup and refusal to publish into a replaced workspace.
The SQLite connection-mode regression forces the affected-build policy in
the installed package, checks ordered admission and true read-only access,
then exercises metrics and go-live reads concurrently with real run writes.
This does not qualify every system SQLite build or filesystem.
The installed WAL read probe distinguishes a platform cold-read failure from
a coherent live snapshot. It checks snapshot stability through a real
separate writer commit and verifies the new value and database integrity.
Alias, run-review, and audit evidence snapshot fixtures use the same
cross-process writer boundary, with SQLite-created sidecars.
Installed approval checks also exercise the guarded offline SQLite command
against a concurrent local decision, an active service, and lease loss after
an admitted effect. The command must not enter a successor connector after
observing lease loss.
The installed service approval cases cover delayed bodies, run-writer lock
waits, same-process recovery, graceful drain, and takeover during a connector
attempt without executing its successor.
The installed cancellation cases verify a delayed request after takeover,
an approval racing immediate cancellation or deadline expiry, and restoration
of older terminal states with corroborated execution tickets.
Installed scheduler cases contend real SQLite run and audit writers during
takeover, check the original sweep generation after reacquisition, and verify
that releasing abandoned waiting tickets respects the recovery batch limit.
They also delay lease renewal, acquisition, claim recovery, and due-work
claiming behind a real scheduler writer. Expired or obsolete claims must not
advance the schedule, and takeover must expose abandoned claims even if their
individual expiry is later than the old lease.

The installed trigger/recovery drill also checks receipt-only recovery after
alias removal and version deprecation, including absent, pending, conflicting
and invalid receipts, without sending a second trigger.
It also simulates receipt storage failing after an actual loopback connector
effect, checks refusal of malformed HTTP receipts, and verifies that recovery
guidance does not perform another request.
The same gate verifies run lookup without a saved receipt, first-write
atomicity, alias retirement, backup/restore and retention of the binding.
It also checks that schedule edits do not retarget a claimed occurrence and
that `service-recurring-dispatch-find-run` locates saved runs after a failed or
interrupted dispatch without replaying them.
Schedule key admission checks cover write-time refusal, the legacy repair
path, and remote create, update, patch and enable boundaries.
The installed prefix-only repair drill checks concurrent repairs, unchanged
input/progress and refusal to retarget an already-claimed occurrence.
The installed schedule revision drill checks redacted edit-state reads,
stale configuration guards at unchanged dispatch progress, concurrent edits,
atomic rollback and revision persistence across backup/restore.
The installed scheduler write drill checks HTTP requests blocked across
takeover or while waiting for the SQLite writer, with expired lease,
same-process recovery and graceful shutdown cases.
The installed schedule update receipt drill injects a post-commit audit
failure, verifies the outcome without replay, and checks rollback, bounded
retention and backup/restore.
It also exercises the same lookup for ordinary patches, prefix repair, and
enable/disable, checking shared operation-ID conflicts, no-ops and lease-loss
refusal without a receipt.

The qualification also copies the public approval-flow `SKILL.md` fixture into
`isolated/` and invokes the installed `compile --output … --review` command.
It requires the output file to validate as Workflow DSL and requires the review
to have the exact source-free schema, bounded non-negative counters, and only
the documented finite notice codes. It does not retain or print Skill source,
resolve credentials, publish, or execute a workflow.

It also runs installed `authoring-export` into a fresh private local directory.
Qualification requires the exact four-file artifact set (Workflow DSL,
LiteGraph view, source-free review, and checksum manifest), validates the
exported Workflow DSL, and confirms no `SKILL.md` is copied. This remains a
local authoring operation: it does not publish, execute, or resolve a
credential.

The installed `authoring-verify` command must then accept the exported set
with its exact value-free verification result.
The installed `authoring-bundle` command must create and the normal
`bundle-verify` command must accept the resulting portable Bundle.

The installed process-section compilation drill requires both CLI and local UI
compilation to keep the top-level Skill identity and decode a folded description
despite nested metadata with colliding names. It verifies original step source
lines, gates and resulting DSL validation as well; module imports or source
markers alone do not qualify frontmatter compatibility.

The installed compile-recovery drill runs 30 CLI and API cases. These include
12 bounded diagnostic refusals, two exact legacy refusals, invalid opt-in
rejection, four API success/correction cases and 11 CLI checks. It checks
no-store, source-free diagnostics and the absence of API filesystem effects.

In Chromium, `scripts/editor_http_browser_smoke.py` opens the wheel's workspace
and selects a Skill containing an unrepresentable numeric assertion. The file
control requests diagnostic version 0.6.0. The editor must show exactly
`number precision loss on line 2.` and retain the current DSL. Selecting the
corrected Skill must clear the error and produce the same complete Workflow
DSL as compiling `SKILL.md` with the installed CLI.

The same browser journey covers source and node edits, pending-edit navigation,
visible-port wiring, graph round trips and a damaged graph's explicit recovery
choice. In the source editor, an integer above JavaScript's safe-integer range
and a negative floating-point zero must remain intact in the edit buffer
after a refused apply. Chromium checks an invalid edge expression's diagnostic
and the disabled preflight action. Correcting the expression must produce a
download with the reviewed predicate that the installed CLI accepts.

The mandatory installed `scripts/preflight_input_boundary_smoke.py` journey
compiles and publishes through the selected CLI, accepts exact-limit ASCII and
multibyte input, rejects over-limit/expanded canonical input, checks Bundle
parity and preserves run/audit inventory after refused work. An exact-limit
trigger must reach its human gate. All eight checks must pass with source
imports disabled; no help-marker or partial report qualifies this boundary.

The mandatory installed `scripts/skill_version_smoke.py` drill requires ten
actual path checks for source-declared Workflow versions: default/explicit CLI
compilation, two verified authoring sets, backed-up repair with preview, Bundle
diff, two-version publication, immutable-conflict preservation, version-pinned
waiting/approved/rejected runs, custom quickstart, the local editor compile
route, and invalid-source refusal without output creation. All commands run
outside the checkout with source imports disabled. Every check must be exactly
true; incomplete evidence or truthy placeholders fail package qualification.
It uses synthetic manual steps only and makes no provider/credential call.

The installed command set also includes `ui`. The qualification starts it with
its fixed public asset inventory and requires a separate ten-case static-boundary
drill. That drill creates a synthetic private neighbor in the disposable wheel
installation, proves GET/HEAD exclude it, checks fixed refusals and editor
redirects, and removes the neighbor afterward. The selected installed CLI runs
outside the checkout with source imports disabled. Incomplete refusal evidence
fails the package gate.

The 26 installed draft-input cases cover all eight schema-reason codes and
paths, the original input and array-source cases, seven detailed mapping
checks and two HTTP request checks. Mapping evidence covers invalid query
values, body parents, mapped URL/body size, corrected success, unknown-key
redaction and unsupported-version refusal.

Chromium selects HTTP mappings and HTTP requests in the workspace's **Check
scope** control. The browser checks the submitted numeric tokens
`9007199254740993`, `-0.0` and `1.0`, and verifies that the displayed report
matches the selected version and omits the private input value. It holds
completed responses from the installed service to test both arrival orders.
A late success must preserve the newer report. A late HTTP 400 must leave the
corrected request in progress, with its button disabled until its own reply.
A current HTTP 400 remains visible until the input changes. The installed
browser journey also displays missing and configured HTTP request results for
the reviewed Sales Follow-Up draft.

The installed HTTP boundary suite also requires the opt-in 0.3.0
[request preflight](workflow-preflight.md#http-request-check) cases. They
exercise the local CLI and authenticated loopback service, confirm fixed
read-only and value-free responses, and reject a downgrade to the mapping-only
report. Legacy readiness results must remain unchanged.
Its transport cases require the installed executor to refuse malformed
decoded hosts and unsendable headers before credential lookup, retain a
value-free durable failure, and still send Latin-1 values and credential
overrides correctly to loopback.

The installed trigger/recovery suite also requires the 0.3.0 opt-in guard to
refuse an unconfigured version without a run, audit append or idempotency claim;
a configured version must start once with the checked input, pause at approval
and remain recoverable by the existing receipt lookup.
The installed guard also refuses a valid compactly published workflow whose
static JSON body expands past the outbound 1 MiB limit, without creating a
run or claiming its trigger key. The installed preflight cases distinguish
exact-limit UTF-8, query-only mappings, and body mappings that replace values.
The same suites verify exact-origin policy checks independent of URL length and
prove that the running service's allowlist cannot be overridden by a caller.
The installed guard must block a prohibited version without a trigger claim
and still allow a permitted version to reach the original approval gate.
An installed connector must also send a long path and an exact-limit mapped
URL to an allowed loopback origin, refuse one extra byte, and continue to
reject disallowed schemes, hosts, and ports before credential lookup.
The installed candidate preflight checks unpublished DSL under the active
service policy, rejects unbound or downgraded reports, and requires an intact
verified authoring set before any network request. The reviewed checksum must
match a later explicit publication of the same candidate.
The installed publication guard must reject changed raw and verified-set
candidates before networking, reject a server-side mismatch before artifact
creation, and preserve the one-winner rule for concurrent publications to
the same immutable version.

The package result also includes `ui_cursor_boundary_status`. This gate runs
the named UI-proxy cursor tests with the installed interpreter in isolated
mode, rejecting an accidental import from `src/`. It checks a real
service-generated long run cursor, unchanged forwarding through the fixed
read-only proxy, the 512-character run bound, unchanged 128-character audit
bound, and refusal of extra parameters or invalid characters. These are
disposable loopback requests; no production service or credential is used.

The qualification also starts the installed `ui` with
the source checkout unavailable, fetches `/web/index.html`, and checks that the
static editor, interactive control script, and example assets were carried into
the wheel's data area.
It then starts a second once-only installed UI process and submits the copied
public Workflow DSL to its fixed local validation route, requiring the exact
valid, value-free validation result and `no-store` response.

Before the command checks, the smoke runs the installed console script's
`--version` flag and requires an exact match with the wheel metadata. This
keeps support reports and upgrade checks tied to the artifact that is actually
being executed.

The installed command set also includes local `service-token-rotate`; package
qualification runs it against the generated bootstrap workspace and verifies
that the new token is usable while neither token value appears in command
output.

The qualification also starts a strict loopback fixture and makes the installed
`control-snapshot` command perform one authenticated live fetch. It verifies the
fixed endpoint, protected token-file path, bounded schema, empty standard output,
and owner-only `0600` artifact from outside the source checkout. It also runs
the installed `systemd-unit` command against a fixed-port copy of the secure
bootstrap configuration, checking the generated unit's permissions, journal
output directives, state-only write path, sandboxing, and secret redaction.

The wheel is also passed through `scripts/release_manifest.py`. The
qualification writes `release-artifact-manifest.json` under its work directory
and reports the archive SHA-256, member SHA-256 hashes, member count, and
manifest status. The manifest is a public, value-free integrity companion; see
[`release-artifact-manifest.md`](release-artifact-manifest.md) for the schema
and independent verification sequence.

The same qualified wheel is passed through `scripts/release_sbom.py`. The
qualification writes `release-artifact-sbom.json` with an SPDX 2.3 package,
one SHA-256 entry per wheel member, and `CONTAINS` relationships. Its document
comment binds the SBOM to the archive SHA-256, and the generator inherits the
manifest's fail-closed private-content and zero-runtime-dependency boundary;
see [`release-artifact-sbom.md`](release-artifact-sbom.md).

The release path also runs `scripts/reproducible_build.py`. It builds the
checkout twice with a fixed `SOURCE_DATE_EPOCH`, compares the wheel bytes and
release manifests, and writes `reproducible-build.json` as public evidence;
see [`reproducible-builds.md`](reproducible-builds.md) for the exact inputs and
review boundary.

Before installation, the qualification opens the wheel itself. It requires
the byte-for-byte official Apache-2.0 license under the single `dist-info`
directory, pinned by SHA-256, verifies the name, version, license expression,
and Python compatibility metadata, and allows only the `skill2workflow`
package, its `dist-info` content, and the exact packaged data area. Both wheel
gates give setuptools a new build directory and require a newly produced wheel;
neither clears nor reuses the checkout's `build/lib`. Before installing or
writing new evidence, the gates check the full Python module inventory and
compare each module and declared data asset to the checkout by size and SHA-256.
The service configuration schema is a local deployment resource, not a UI route.
The bundled source `SKILL.md` files are CLI resources for
[`example-skill`](examples.md#copy-a-source-skill-from-an-installation); they
are not added to the installed UI's static file allowlist.
The current wheel must include both editor scripts (`editor-helper.js` and
`editor-json.js`), the HTTP operation retry Skill and its two generated
JSON fixtures. To check an earlier download against its own trusted receipt,
use [`release_manifest.py --verify`](release-artifact-manifest.md#check-a-downloaded-wheel).
This recognizes complete historical inventories without qualifying them for
a new release; an unrecorded combination of old and new files is rejected.
It rejects private or state artifacts
such as Pilot evidence, secret directories, SQLite databases, tokens, keys,
JSONL state, bytecode, and unexpected top-level trees.

The inspected METADATA also carries canonical Homepage, Documentation,
Repository, Issues, Changelog, and Security project URLs plus classifiers for
Python 3.10 through 3.14. The CI matrix targets the supported floor and current
stable endpoint; require passing evidence for the exact release revision.
The classifiers make the compatibility intent visible
to package-index users, while the extra links expose release history and the
private vulnerability-reporting policy directly from the package record.

An editable install remains useful for development, but it is not release
artifact evidence because imports may still resolve from the checkout.

## Check build tools before an offline run

On a connected machine with the target Python version, download trusted binary
wheels for the build tools and locked runtime. Keep this directory separate from the smoke
and reproducibility work directories.

```bash
wheels="$HOME/.cache/skill2workflow/build-wheels"
python3 -m pip download --only-binary=:all: --no-deps --dest "$wheels" "pip>=23.1" "setuptools>=77.0.1"
python3 -m pip download --only-binary=:all: --require-hashes --dest "$wheels" -r requirements-runtime.txt
```

Copy the wheels to the offline host. Set the absolute path there and check it
with the interpreter that will run qualification.

```bash
export SKILL2WORKFLOW_BUILD_WHEELHOUSE="$HOME/.cache/skill2workflow/build-wheels"
python3 scripts/package_smoke.py --check-build-tools "$SKILL2WORKFLOW_BUILD_WHEELHOUSE"
```

The check installs pip and setuptools into a temporary environment, runs
`pip check`, imports the backend and prints the installed versions as JSON.
Keep the variable exported for package qualification, the Quickstart smoke
test or reproducible builds. These pip operations use only the selected local
wheels, with package indexes, pip configuration and caching disabled. Missing
or incompatible wheels cause a failure. Unset the variable to use the default
build-tool installation.

## Release Preflight

`scripts/release_preflight.py` includes the wheel qualification in its default
verification commands. The release pull-request workflow watches the package
smoke, packaging tests, release tests, metadata, and release inputs so those
changes cannot bypass artifact verification.

The package metadata classifier is aligned with the documented Self-hosted
Beta maturity. The package version and Workflow DSL compatibility line remain
unchanged until a separately approved release is prepared.

## Boundary

This qualification does not upload a package, create a tag, publish a GitHub
Release, sign an artifact, attest a source commit, compare independent
builders, or certify every supported operating system and Python version. The
manifest, SPDX SBOM, and fixed-epoch reproducibility evidence are public
integrity/inventory/review companions, not signatures, trusted key
attestations, or registry publication.
