# Changelog

This file records notable user-visible changes. Work remains under
`Unreleased` until maintainers explicitly approve a package version and
release; Roadmap loop completion alone does not publish a new version.

## [Unreleased]

## [0.2.0] - 2026-12-13

### Changed

- Source checkouts prepare the browser workspace with `python scripts/workspace_assets.py` before previewing or building a package. Wheel and sdist releases include the verified assets for offline installation.

### Added

- Workflow DSL 0.3 adds parallel execution, bounded iteration, published sub-workflows,
  compensation, durable waits and structured approval forms with authenticated voters.
- The ASGI service supports isolated workspaces, role-based keys, optional OIDC,
  SSE, OpenTelemetry and pooled PostgreSQL replicas. SQLite workspaces use a single WAL
  database. Operators can copy legacy SQLite state or import a JSON workspace into a new directory.
- The packaged offline editor supports topology changes, preflight, publishing and
  approval. Native model and MCP adapters support operator-configured providers.
  [Execution guide](docs/durable-execution.md) · [Refactor acceptance](docs/architecture-refactor-status.md)

- An offline `state backup --include-workspace-files` includes local one-shot
  schedules and the connector inventory. Offline retention and JSON export
  read those files from the same sealed snapshot as the database.
  [Backup and restore guide](docs/backup-restore.md#offline-backup-with-workspace-files)

- Quickstart can bind a reviewed preview to the exact Skill, compiled workflow,
  business input and workspace settings. A changed preview is refused before
  the workspace is created; matching runs still wait for human approval.

- Local Skill preflight can now require authored steps with
  `preflight --skill SKILL.md --require-ordered-steps`. Without the flag,
  text output identifies a generated fallback; JSON reports are unchanged.

- The editor keeps the current draft when Skill compilation finds no authored
  steps. Keep unfinished HTTP edits and test input, or explicitly open the
  generated review step. Existing Skill compilation and Workflow DSL are unchanged.

- Local `compile`, `visualize` and `write-back` accept `--atomic-output FILE`
  to install a complete private artifact without truncating an earlier
  candidate on a staging failure. Existing `-o` semantics are unchanged.

- `compile --require-ordered-steps` lets a build refuse the generated
  fallback when no Skill steps were selected. The refusal leaves existing
  output untouched and points to the relevant heading when present.

- `explain --node-page 1` reviews a long Skill or saved DSL in pages of 20
  nodes. Jump to HTTP targets to repair, approval waits or retrying tool
  calls, and pin subsequent pages to the same workflow. The complete
  explanation and the remote service keep their existing contracts.

- `diff --skills BEFORE AFTER` compares two Markdown Skills in memory.
  Text shows source lines, approval and HTTP dispatch behavior, and groups
  changes that only move a step. JSON and publication checksums match the
  exact compiled DSL for both paths.

- `explain --skill FILE` and `explain --example NAME` review a Skill
  without saving or executing a workflow. Text execution notes locate
  ordered steps by line, distinguish explicit annotations from inference,
  and identify the fallback when the compiler found no supported steps.

- Check a downloaded wheel against a trusted receipt with
  `python3 scripts/release_manifest.py --wheel WHEEL --verify MANIFEST`.
  Complete historical editor layouts are recognized again; new builds still
  require the current files and their checkout hashes.

- `skill2workflow example-input [NAME]` lists or prints synthetic JSON inputs
  for the four HTTP examples. Use the same object with the editor's **Load
  input file** or CLI preflight; no workflow is executed.

- **Load input file** fills the editor's test input from a local JSON file.
  It does not send or check the file, and an invalid file leaves the current
  text intact. The same file can be used with CLI `preflight --input`.

- Editor input checks now accept the same large integer literals as local
  preflight, without rounding them. Repeated fields identify their line;
  invalid Unicode or non-JSON whitespace no longer reaches the helper.

- Static editor previews no longer submit Skill files, workflow drafts or
  test input to discover that no helper is installed. Local-only downloads
  still work; the installed editor still provides compiler and HTTP checks.

- After validating or saving a draft with HTTP nodes, **Open HTTP checks**
  leads to the separate readiness check without submitting test input.
  The standard Python static preview can also download a locally checked DSL
  and points to the CLI commands to verify that file.

- The HTTP action and assertion inspectors show how many retries a node may
  make per visit and the delay between attempts. Each value identifies its
  source, so clearing an override is visibly different from setting it to zero.

- Editor and CLI now agree on exact decimal and exponent text in graph retry
  and timeout edits. An export check identifies CLI-only integer spellings;
  ordinary write-back remains compatible. Selecting a malformed retry or node
  timeout no longer turns an array or line break into an unintended number.

- A legacy graph can show zero retries while the executable DSL inherits a
  positive retry count. The export-pair check now flags unused visual retry
  fields. **Save Graph** preserves the recovery download and offers a separate
  copy without those fields, keeping the layout and DSL intact.

- **Save Graph** flags a connector that differs from the DSL it embeds,
  including a conflicting assertion or credential binding. Keep the recovery
  download, then use **Match graph connector to DSL** on the affected node
  to prepare a matching pair without losing exportable HTTP edits or layout.

- When editor downloads fail `write-back --check-export`, add
  `--explain-mismatch` for locations in the graph and saved DSL, or the
  wiring being checked. The explanation does not print workflow values,
  change the verdict or write a file.

- Imported HTTP graphs can now be reconciled with their executable source
  before sharing. **Save Graph** flags conflicting input mappings; **Use DSL
  mappings in graph** restores just those mappings without discarding URL
  edits or changing the workflow.

- The editor's detailed HTTP checks now point to the failed mapping in the
  current draft. **Inspect** selects its source or target in the read-only
  connector JSON; editing the draft or test input clears the old finding.
  Existing Workflow DSL and default preflight reports are unchanged.

- Detailed HTTP preflight text points to the failed mapping in a Skill,
  saved DSL, verified Bundle or submitted release candidate. If the input
  schema requires an object but the query needs a scalar, it explains why
  changing the input alone will not fix the request. No JSON format changed.

- Check a Skill directly with `preflight --skill SKILL.md` or try a bundled
  source with `preflight --example NAME`. Add `--http-request-checks --format text`
  to locate missing endpoints before saving a compiled workflow. Existing
  JSON reports, saved workflows and execution behavior are unchanged.

- Add a missing approval prompt or step instruction in the node inspector.
  Older actions that already contain a separate note keep it, and saving
  without typing does not add an empty field.

- Verify a pair of editor downloads without writing or running anything:
  `write-back ORIGINAL GRAPH --check-export SAVED_DSL` checks the embedded
  DSL, the graph's connector configuration and wiring, and replay against the
  original. Dangling links, inconsistent ports and unmatched parallel edges
  no longer count as matching exports. The editor reports wiring problems
  before DSL validation, input checks or download; **Save Graph** preserves a
  draft with a disconnected port for repair. When the DSL confirms the
  existing wires, **Reconnect missing ports** restores their missing port
  references without discarding HTTP edits or changing the workflow.
  When reopening a sparse graph with a matching embedded DSL, the editor
  shows inherited approval prompts, instructions and node timeouts. The
  export check refuses a graph that still hides them.
  It also checks the graph's workflow label against the saved DSL. The
  editor fills missing legacy header fields but keeps the current draft if
  an incoming graph explicitly names a different version or entry point.

- Review an editor HTTP correction in `diff --format text` or
  `bundle-diff --format text`. Both name the changed request fields without
  printing URLs, header names, body keys or values. JSON reports are unchanged.

- Compare the precise baseline and candidate Bundles with optional per-side
  archive SHA-256 checks in `bundle-diff`. Use `--include-archive-digests`
  to distinguish repackaging from a structural workflow change and identify
  the exact candidate for the next review step.

- Open a received Bundle in the editor with `bundle-export-dsl FILE -o NEW.json`
  and **Load JSON**. Export copies the exact verified DSL bytes, supports a
  reviewed archive digest, and never overwrites a local draft.

- Find the recorded cause of a runtime limit with
  `service-run-events RUN_ID --explain-stop --format text`. It distinguishes
  workflow, active execution and node deadlines from a node-visit limit
  without returning raw errors or replaying the request.

- Inspect earlier connector attempts on a live or standby service using
  `service-run-events RUN_ID --format text`. Page backwards by saved event
  number without loading the full run, submitting a decision or replaying a request.

- Find past approval and rejection visits by run ID with `show --list-gates`,
  including visits older than the compact event tail. Each recorded decision
  has its own waiting-event number for `--gate-trace`; a cancelled wait is
  not reported as a rejection. No raw run export or migration is needed.

- Trace the recorded connector attempts after one approval or rejection with
  `show RUN_ID --gate-trace WAITING_SEQUENCE`. The local report stops at the
  next gate or terminal event, even after the run has moved on. The text
  approval preview prints the matching read-only command.

- Preview both branches of a local SQLite approval with
  `approval-review RUN_ID --show-effects`. See connector attempts and possible
  next gates before using the guarded decision commands. Use `--http-request-checks`
  to check those requests against the run's saved input offline. Add
  `--require-ready-http-request` to a sequence-guarded SQLite decision to
  enforce that check on the chosen branch before leaving its gate. Text previews
  and checked refusals point to the blocked declaration in the saved DSL,
  including a recorded Skill line when available. Quickstart's terminal handoff
  offers the branch comparison; JSON reports are unchanged.

- Declare bounded retries on explicit HTTP actions and assertions in a Skill,
  without editing compiled DSL. Run `skill2workflow rehearse http-operation-retry`
  to see why a 503 after a write needs provider-side deduplication. The
  example reuses a body operation ID; other workflows gain no retries.

- The local `show --http-results --format text` report now distinguishes the
  final response from recorded earlier failures on the same node visit. A
  scheduled retry is not reported as sent. Existing JSON output, saved runs,
  and retry behavior are unchanged.

- Diagnose saved HTTP actions and JSON assertions with `show RUN_ID --http-results`
  (JSON by default, or `--format text`). This read-only local
  view reports the recorded status and outcome without replaying requests or
  exposing their payloads. Existing runs need no migration.

- Rehearse the bundled `http-action-flow` against a local provider. Compare
  a matching JSON result with `--provider-result not-ready`: the same POST
  201 and GET 200 can lead to different workflow outcomes. No real credential
  or external API is used.

- Try two human approvals and real HTTP requests with
  `skill2workflow rehearse two-stage-http`. This installed walkthrough uses
  temporary SQLite state and its own loopback receiver; no API account or
  checkout is needed. Neither approval is automatic.

- A reviewed standalone Bundle approval or rejection can now require the
  selected branch's HTTP checks to pass with `--require-ready-http-request`.
  A known problem later in that branch keeps the gate waiting before any
  earlier connector runs. The opposite branch and later approvals are not
  part of the check. Ordinary decisions are unchanged.

- Preview what a standalone Bundle gate covers before deciding. Add
  `--dry-run --format text` to the reviewed `resume` command to compare
  connector actions on approval and rejection up to the next gate or stop.
  Add `--http-request-checks` to identify local HTTP configuration or input
  mapping failures using the run's saved input. Omit `--format text` for
  JSON; its original format is unchanged without the new check. No connector
  is called or decision recorded.

- A reviewed local Bundle decision interrupted by Ctrl+C now preserves its
  last checkpoint: an unsubmitted gate stays waiting, and a committed,
  still-running branch becomes `interrupted` without replaying its connector.
  JSON and SQLite keep already-reached later gates and terminal outcomes.

- Look up a standalone Bundle gate decision after a lost CLI response by
  adding `--outcome-only` to the original reviewed `resume` command. JSON
  and SQLite can report the recorded choice without executing the run again.

- Decide a waiting local Bundle gate with `resume RUN_ID --reviewed-bundle-summary FILE`
  (optionally `--reject`). It checks the previously observed summary, refuses a
  different gate, and prints a value-free result. Plain `resume` is unchanged.

- Check an existing local Bundle run with `show RUN_ID --bundle-summary`.
  It returns the current status, counts and recorded archive digest without
  rerunning the workflow or printing input or result payloads. Both JSON
  and SQLite use the existing `bundle-run --summary` format.

- Require a ready HTTP request check before a local Bundle starts with
  `bundle-run --require-ready-http-request`. A blocked request or mapping
  leaves no run state; a passing check does not grant side-effect consent.
  Basic and mapping-only text preflights now identify HTTP configuration
  they did not report. Default JSON and ordinary runs are unchanged.

- Jump from editor validation to the unfinished field blocking a download.
  Its original input is preserved across node selection; the jump itself
  does not apply edits or change Workflow DSL. You can also discard just
  that node's unfinished inputs and return to its last applied draft,
  without resetting other nodes.

- A received `.s2w` bundle can now be checked against a service's HTTP policy,
  reviewed against its immutable target, and explicitly published with the
  installed CLI. The archive is verified locally. The service receives the
  verified DSL and any explicitly supplied test input or publication guard,
  not the archive or manifest.

- Compare two unpublished Workflow DSL files with `skill2workflow diff BEFORE AFTER`.
  The read-only JSON or text report identifies changed node fields without
  printing request values and includes the checksums for guarded publication.
  Local `publish`, `authoring-publish` and `bundle-publish` accept that reviewed
  checksum via `--expected-candidate-checksum`; a mismatch leaves state untouched.

- Quickstart accepts a non-secret JSON object from a pipe with `--input-stdin`.
  Preview bundled or local Skills without an input file, or initialize a
  workspace with the same input and human approval checks as `--input FILE`.

- Local preflight, verified Bundle checks, and Quickstart text previews locate
  missing schema-declared HTTP mapping inputs. They distinguish missing data
  from a source type that cannot be sent as a query parameter.

- Detailed text preflight distinguishes HTTP mapping checks that passed,
  failed, or did not run from counts of input sources found. JSON reports
  and admission decisions are unchanged.

- Open a blocked HTTP request directly from its editor preflight finding.
  Same-title nodes are distinguished by ID, and HTTP assertions remain read-only.

- Moving to the next incomplete HTTP request keeps late form edits and
  continues from the current node, even after its URL has been repaired.

- Loading another draft or leaving the editor now recognizes autofilled
  fields before their input events arrive. An edit made while an import,
  compilation or DSL save is in flight prevents it from replacing the draft
  or downloading a stale workflow.

- Missing mapping hints in the editor name the field to add to **Test input
  JSON**, or its nested path within that object, without the DSL's `/input`
  prefix. Existing mappings and preflight reports are unchanged.

- Input and HTTP request checks recognize a corrected inspector field on
  the first click, including autofill. A late response cannot mark a newer
  draft as checked, even when the two serialize to identical DSL.

- Browser and CLI graph write-back preserve the types of untouched HTTP
  method, URL and header fields. Changed fields must have the expected JSON
  type rather than being silently converted to text.

- Review an imported graph's incomplete HTTP request and explicitly restore
  omitted fields from its embedded DSL without overwriting existing draft
  values. Validation and export still refuse unresolved omissions.

- When several HTTP nodes need a URL or a correction, choose one by name
  in the editor's Validation panel instead of cycling through them all.
  The list follows the current draft and marks read-only assertions.
  Editing one URL no longer rebuilds unrelated choices or repeats unchanged
  validation messages in the live region.

- The editor distinguishes a missing HTTP URL from an uppercase scheme or
  an address over 16,384 UTF-8 bytes. Local request preflight shows the
  matching correction without rewriting or truncating the draft.
  Imported non-text URLs are reported as type errors, including on read-only
  assertions; inspection preserves their original JSON values.

- Local text preflight now gives a DSL JSON Pointer for each blocked HTTP
  request and a value-free correction for recognizable URL errors. Published
  reports without local source do not guess a position in a file.

- The editor now identifies an unescaped HTTP path or query while you type.
  It distinguishes literal queries from ones the runtime encodes and leaves
  imported URLs, fragments, and Workflow DSL exports unchanged.

- Local text preflight, including Quickstart and verified Bundles, identifies
  missing required fields in the same input object together and shows their
  expected JSON types. Machine-readable reports and validation are unchanged.

- Select a bundled Skill directly with `quickstart --example NAME`. It uses
  the same input, HTTP and approval checks as `--skill`; omitting both keeps
  the original quickstart.

- Quickstart refusals now locate a tool before approval, an unconfigured HTTP
  action, or a failing request or mapping in the compiled DSL and, when known,
  on its Skill source line. Preview and initialization still use the same checks.

- The editor flags invalid HTTP port numbers and usernames or passwords in
  the URL while you type. The warning also identifies affected read-only HTTP
  assertions without echoing the address or changing an imported workflow.

- Locate a missing HTTP action or assertion in its source: the editor notice
  and opt-in execution notes show the DSL field and, when recorded, the
  original Skill line. The hints do not print source filenames or step text.

- See per-tool dispatch limits and retry delays in `explain --format text
  --execution-notes`, Bundle review and quickstart dry runs. The notes
  distinguish configured retries from actual network requests. Default
  explanation reports and retry behavior are unchanged.

- Set the first retry count or delay for a tool call directly in the editor.
  Saved graphs can write that explicit edit back to the original DSL. Opening
  an older graph never activates previously ignored retry values.

- Inspect a verified portable workflow without extraction using
  `bundle-explain`. It returns the existing DSL explanation, accepts
  `--format text --execution-notes` and can require the reviewed archive digest.

- Bind Bundle preflight, local publication, or execution to a reviewed archive
  with `--expected-bundle-sha256`. A different archive is refused before
  trigger input or state is opened, even if its workflow ID and version match.

- Check a received workflow Bundle with `bundle-preflight --http-request-checks`
  or `--http-mapping-checks`, using a file or `--input-stdin` for test input.
  Review uses the verified DSL in memory; default reports, archive format,
  publication, and execution are unchanged.

- Show each HTTP node's static request status and the DSL field to review in
  `preflight --http-request-checks --format text`. Local drafts and submitted
  candidates can also point back to the recorded Skill step line. JSON reports,
  exit codes, and workflow execution are unchanged.

- List the seven bundled source Skills with `skill2workflow example-skill`, or
  print one by name. Installed users can edit and compile the original Markdown
  without cloning the repository. The DSL-only HTTP connector fixture is unchanged.

- Accept piped test input with local `preflight --input-stdin`. An exported
  editor draft can be checked without saving a separate input file. Existing
  file inputs, reports, Workflow DSL, and service commands are unchanged.

- Let authors check the current draft's HTTP requests and test input together
  before export. The editor uses local request preflight without sending
  requests, changing the DSL, or applying a live service policy.

- Make the bundled two-stage HTTP approval workflow selectable in the editor.
  Loading an example not recognized by the editor now keeps the current draft
  instead of opening an unrelated approval workflow.

- Prepare an empty private scheduler database in new Quickstart workspaces,
  allowing verified backup and guarded restore of the first waiting run before
  service startup or approval. No lease, worker or decision is created, and
  existing incomplete-state refusal remains unchanged.

- Add `backup-readiness --format text` with lease-aware offline next steps and
  explicit observation limits. Default JSON, exit codes, the remote API and
  the no-write boundary remain unchanged.

- Extend the Docker recovery drill and runbook to confirm a loaded recurring
  dispatch hold, unchanged due work, and explicit enabled restart on an isolated
  restored copy. A file-only pause edit is refused; runtime defaults and Workflow
  DSL remain unchanged.

- Put current roadmap planning before historical detail, with explicit folded
  delivery records and retained public heading links. Existing evidence,
  release scope and maturity remain unchanged.
  Check root-roadmap links too, while reusing reads/parsing only within each
  documentation check to avoid repeated large-history scans.

- Add `quickstart --dry-run --format text --execution-notes` to distinguish
  recorded steps, approvals and HTTP actions/checks before workspace creation.
  It uses one accepted Skill compilation and bounded, non-executing text;
  default output and Workflow DSL stay unchanged.

- Name checked input fields in `quickstart --dry-run --format text`
  corrections, using the same compiled Skill without rereading it. Unknown
  fields and submitted values stay out of text; JSON reports are unchanged.

- Add `service-go-live-check --configured-instance --require-recurring-dispatch-held`
  to confirm the live process loaded the recovery hold. Editing a config
  without restart or querying an older service cannot produce a passing check.

- Allow restored services to start with automatic recurring dispatch held via
  `runtime.recurring_dispatch_enabled: false`. Readiness and recovery remain
  available; due work retains its cursor until an explicitly enabled restart.

- Let `service-go-live-check --configured-instance --require-clean-run-audit`
  block a restored cutover when the matched local workspace has run-audit
  differences or cannot provide complete, stable coverage. Default checks and
  the remote readiness API are unchanged.

- Add read-only `backup-readiness --state-dir` for checking a stopped or
  crashed workspace without a service connection. The crash drill verifies
  that a pre-takeover backup preserves the abandoned runs and claims, and
  that its isolated restore takes over without replaying either request.

- Add text guidance for `service-recurring-dispatch-find-run`. The real crash
  drill now also finds an interrupted scheduled run and verifies that a
  `no_conclusion` review leaves the dispatch uncertain without replay.
  It also verifies that a backup preserves this evidence, the restore guard
  rejects the audit gaps, and an isolated diagnostic copy starts without
  replaying either request.

- Add `service-trigger --find-run --format text` for read-only recovery
  guidance when a trigger reply was lost. The crash drill now verifies the
  receipt refusal, exact interrupted-run lookup, and no repeated effect.

- Let `service-wait --config` use the configured local listener without
  reading the token file or runtime state. Use it before authenticated go-live
  verification in the Docker and systemd startup guides.

- Add `service-resume --outcome-only` to check a recorded approval or rejection
  after a lost reply without resubmitting a decision or consuming a later gate.
  Current services can find the original decision after it leaves the recent
  event window; older services retain bounded-window lookup. The same option
  on `resume-published` checks existing local SQLite state after interruption.
  Interrupted guarded remote approvals now exit `130` with the read-only
  recovery command rather than leaving an ambiguous traceback.
- Handle Ctrl+C in `service-trigger`: report when preparation was interrupted
  before submission, or guide uncertain submissions to the existing read-only
  receipt and run lookups without retrying.
- Add `service-go-live-check --format text` with a safe next step for a
  blocked startup check. Keep the default JSON report and exit codes.
- Add `service-go-live-check --configured-instance` to check the configured
  local workspace rather than independently checking a config and an address.
- Reject inconsistent or duplicate-field operational readiness replies, and
  sample lifecycle readiness after the state scans so an observed shutdown
  cannot be reported as ready.
- Add `service-audit-consistency --summary` to report bounded run-to-audit
  coverage and difference counts without exporting identifiers. Use compact
  JSON for detailed reads without increasing their 64 KiB limit.
- Add `service-audit-consistency --page` to inspect retained runs beyond the
  recent window. The cursor follows immutable run IDs and resumes after the
  last returned run if the page reaches its byte limit.
- Add `service-audit-consistency --scan` to follow a bounded number of pages,
  distinguish findings from incomplete coverage, and resume after a failed
  page or Ctrl+C without recounting accepted pages.
- Add a read-only `audit-consistency --scan --storage sqlite` path for stopped
  restored copies. Refuse active leases or observed changes, and exercise the
  check before startup in the backup/restore drill.
- Add `restore --require-clean-run-audit` to verify every retained run's audit
  counts in the staged copy before publishing it. Default restore is unchanged.
- Exercise the restore audit guard in the Linux Docker gate: accept a clean
  waiting-run backup, reject a separately verified backup with missing run
  audit evidence, and leave the original workspace untouched.
- Require the Linux Docker gate to verify the restored workspace and reject
  a one-off check still using the original state mount.
- Extend the Docker recovery gate to preserve a synthetic waiting run and its
  saved receipt across restart and backup, then approve only the restored copy.
- Refuse nonlocal Docker endpoints before building, and keep the Linux Docker
  gate's build, containers, and cleanup on the same checked Unix socket.

- Add opt-in `--http-request-checks` to local and service preflight. It detects
  missing or invalid HTTP request configuration without dispatching a connector.
  Existing reports, Workflow DSL, and publication behavior are unchanged.
- Let release preflight opt into HTTP request checks against the active
  service policy before storing a candidate, including verified authoring sets.
  The returned checksum can be compared with a later publication receipt.
- Add `--expected-candidate-checksum` to remote publication so operators can
  reject edited content before publishing the reviewed version.
- Add `service-trigger --require-ready-http-request` to require this stronger
  readiness check before sending a trigger. The default and mapping-only
  trigger modes are unchanged.

- Add `sqlite-lock-probe --wal-read` to distinguish cold WAL access from
  cross-process read-only snapshot behavior on disposable data.

- Add `service-doctor --format text` with fixed next steps for startup checks;
  the terminal Quickstart handoff uses this checklist.

- Add `quickstart --format text` for a copyable terminal handoff from the
  first waiting run. Default JSON and the guarded approval flow are unchanged.

- Look up recent outcomes of guarded schedule updates, patches, prefix
  repairs and enable/disable actions by operation ID, even after an
  unconfirmed response or a failed audit append.

- Read an opaque recurring schedule revision with
  `service-recurring-schedule-get`. Pass it with the observed dispatch cursor
  to prevent overwriting another operator's configuration changes.

- Repair an unusable recurring key prefix through the existing PATCH command
  without resending trigger input or replacing an already-usable prefix.

- Add `service-recurring-dispatch-find-run` to locate a saved run even when
  the scheduler did not record its result.

- Add `service-trigger --find-run` to locate an existing SQLite run by its
  exact original trigger request when no saved receipt is available.

- Add `service-trigger --receipt-only` to recover a matching saved trigger
  receipt without starting or replaying a run, even after version deprecation.

- Add opt-in `service-trigger --require-ready-input` to check detailed input
  readiness for an exact published version before submitting the same input.

- Add `service-approval-review` for a running service. It uses authenticated,
  redacted run evidence to print fresh guarded commands without deciding.

- Add a read-only local `approval-review` command that prints fresh, guarded
  approve and reject commands for a matching SQLite waiting event.

### Changed

- Preserve the JSON types of legacy HTTP request fields. Ordinary write-back
  requires a correction. The editor and CLI can export a separate recovery draft.

- Reject unusable recurring trigger key prefixes at creation. The maximum is
  102 ASCII characters. Stored schedules can be read and explicitly repaired.

- Allow explicit HTTP actions and assertions in Skill source to declare a bounded
  node retry policy. The default remains zero retries.

- Compile older Skills with the original approval and tool inference rules by
  passing `--legacy-inference` to `compile`. Existing published workflows
  continue to execute the DSL stored for their version.

- Check a downloaded wheel against a trusted release manifest with
  `python3 scripts/release_manifest.py --wheel WHEEL --verify MANIFEST`.

- Package qualification and reproducible builds can install pip and setuptools
  from a trusted local wheel directory. Set `SKILL2WORKFLOW_BUILD_WHEELHOUSE`
  and run `scripts/package_smoke.py --check-build-tools DIR` to check the tools.

- Build release wheels in fresh backend directories. Package qualification
  and reproducibility checks now compare runtime modules and packaged assets
  against the checkout before reporting success.

- Speed up compilation and LiteGraph projection of long ordered Skills. The
  CLI and browser editor now assign incoming link ports in a single pass.

- Check for the installed loopback editor before submitting Skill compilation,
  DSL validation or draft preflight requests. Static previews retain local
  graph checks and keep selected documents and test input in the browser.

- Preserve original node text when a different inspector field is edited.
  Repairing an HTTP URL keeps title spacing, multiline descriptions and action
  fields intact through graph export and CLI write-back.

- Reject mixed-case HTTP schemes and unescaped request targets in explicit
  Skill HTTP actions and assertions. The CLI reports the declaration line
  and suggests an edit before writing the workflow.

- Preserve authored numbers in Skill HTTP assertions, HTTP actions and input
  schemas. Integral decimals can compile as exact integers. The CLI reports the
  source line when a fraction would be rounded or underflow to zero.

- Compare HTTP assertion response numbers at their exact decimal value. A
  rounded or underflowed mismatch now takes the workflow failure path.

- Add opt-in `--http-request-checks` for local, bundle and authenticated
  workflow preflights, including unpublished candidates. The installed editor
  can run the local check. Incomplete HTTP drafts produce field-level
  diagnostics in this profile and still fail publication.

- Render decision guidance as normal sentence-case inspector help; preserve
  uppercase styling for short section labels.
  Record user-approved Inter detector exceptions scoped to the editor and
  control HTML pages, preserving their existing typography.
  Record a stylesheet-scoped detector exception for the existing semantic
  validation status markers.

- Keep the roadmap to one page with four goals and exit criteria; retain all
  285 delivery loops in `docs/loops/history.md`. Consolidate 26 remote API
  guides into `docs/api-reference.md` with stable resource/subsection anchors.
  Keep ten core agent commands and move the complete list to the contributor
  reference. Existing contract assertions follow their archived/resource scopes.
  Release-preflight path filters follow the consolidated API guide and extracted
  service route modules.

- Default CLI state storage to SQLite for all commands exposing `--storage`.
  Pass `--storage json` explicitly for existing JSON workspaces and examples.
  JSON run files are not migrated; Python library defaults and the existing
  JSON registry/audit import behavior remain unchanged.

- Move checkout demo, pilot and smoke helpers to
  `scripts/skill2workflow_testing`, excluding them from runtime wheels. Existing
  `scripts/*.py` entry points remain available; installed qualification drives
  the selected CLI from checkout tools. Shared private JSON I/O and tenant
  credential checks remain runtime capabilities.

- Align known Workflow DSL field shapes and conditional requirements between
  versioned JSON Schemas and the dependency-free validator. Reject malformed
  metadata, unsupported node types and mistyped declared fields before graph
  analysis; retain unknown extension properties. Qualify both schema versions
  against examples and malformed contracts in the development CI job.

- Dispatch CLI subcommands through individual `cmd_<name>` functions and
  argparse handler defaults while preserving argument construction and behavior.

- Split service resource handlers into workflow, run, schedule, backup and
  operations modules behind fixed/parameter route tables; preserve endpoint,
  admission, telemetry, authentication and exception behavior.

- Label descriptive versus enforced node results and audit events, expose the
  distinction in CLI/control UI, and version the closed remote run-detail
  contract as 0.2.0 while retaining client support for legacy 0.1.0 services.
  Increase muted control text contrast on tinted panels to meet WCAG AA.

- Reject HTTP and HTTP-assertion nodes without a request object during DSL
  validation and publication, with structured `connector_request_missing`
  diagnostics. The error locates the request in the DSL and includes the
  recorded Skill line when available.

- Tighten Skill inference to English whole words and explicit approval phrases,
  with Chinese approval/check vocabulary and per-step inference provenance.
  Prose commands compile as descriptive steps; only explicit declarations bind
  HTTP connectors. Compile review lists every inferred step for author review.
  Enterprise examples now declare their illustrative HTTP actions explicitly.

- Make the package smoke's simulated unit permissions independent of host
  umask, and skip the installed quickstart drill when ensurepip is unavailable.

- Long ordered Skills compile and convert to LiteGraph without scanning
  earlier nodes or links for each edge. Port numbering, graph exports and
  DSL output are unchanged. The editor reports its 1,000-node canvas limit
  before replacing the draft.

- A read-only HTTP assertion's Endpoint now describes its own URL correction
  and source field to keyboard and screen reader users. Graph-only previews
  are identified without guessing a source location.

- Choosing an HTTP request in the editor's review list now previews that
  node's correction and source location without changing the open form. The
  navigation button distinguishes editable requests from read-only assertions.

- Wheel release checks build into fresh setuptools directories and compare the
  shipped Python modules and data assets to the checkout before accepting a
  build. This prevents a cached deleted module from passing two identical builds.
  The gates need pip 23.1 or later; the installed product has no new dependency.

- Package qualification and reproducible builds can use one prechecked offline
  wheelhouse. Reproducible builds now refuse to clear unmarked directories or
  reuse old outputs with `--no-reset`. Keep old evidence and select a fresh
  directory for the first run after upgrading.

- Concurrent `bundle-create` and `authoring-bundle` commands no longer
  overwrite one another when they target the same new filename. One default
  writer succeeds; replacing a delivered Bundle still requires `--force`.

- Starting a named CLI command no longer builds the options for every other
  command. Repeated calls in the same Python thread reuse the argument
  grammar, not previous options, inputs, or results.

- Run the full production baseline once during release preflight rather than
  repeating its unit, compile and wheel checks. Keep per-attempt redacted
  evidence in a fresh directory and show it in the release CI summary.

- Give preflight text a concrete correction for invalid input or missing
  mappings. Confirm paths against the local draft, bundle or submitted
  candidate before naming declared fields; keep JSON and exit codes unchanged.

- Split the installed runtime qualification into two disjoint test groups to
  shorten the package gate while preserving its three-job limit and all tests.
- Give the production and recovery drills kind-specific workspace markers and
  exclusive locks. Reruns leave unmarked data alone and preserve the existing
  evidence formats.
- Bind configured-instance go-live checks to the directory checked by Doctor
  and opened by the running service. A replacement cannot be reported as a
  match just because it occupies the same path; report schemas stay unchanged.
- Refuse deterministic HTTP request defects in Quickstart before provisioning,
  including conflicts with the workflow's origin allowlist and unsendable
  static headers. Existing preview reports and Workflow DSL are unchanged.
- Check the decoded HTTP authority and effective header encoding before
  dispatch. The opt-in 0.3.0 preflight and built-in runtime agree on these
  deterministic failures without exposing metadata or looking up credentials
  for unsendable static requests.
- Report static HTTP bodies over the 1 MiB outbound limit in opt-in 0.3.0
  preflight, including when a compact publication fits or only query
  parameters are mapped. Body mappings still check their final output.
- Apply workflow and active service HTTP origin policies during opt-in
  request preflight. Policy denials identify the scope without exposing the
  request URL or allowlist.
- Apply the 512-byte HTTP origin limit only to the origin. Allowed paths and
  mapped queries retain the normal 16 KiB full URL limit.

- Isolate mixed read-only and writable SQLite connections within a process on
  the reproduced Apple SQLite build. Keep same-mode concurrency, read-only
  access, and cross-process recovery semantics unchanged.

- Use the runtime's listener setup in Service Doctor so pre-start checks
  agree with a service restart while old connections are closing.

- Check lease time inside SQLite scheduler writes so a blocked renewal cannot
  revive an expired lease and a stale batch cannot consume occurrences.
  Takeover surfaces abandoned claims for review without replaying them.

- Recheck the scheduler lease after waiting for run and audit writes during
  deadline expiry or takeover recovery. Count abandoned ticket releases in
  the bounded recovery batch and keep normal lease loss recoverable.

- Refuse service cancellation after its admitting lease is lost. Release
  provisional approval tickets atomically when a waiting run is cancelled or
  expires, preserving the actual terminal history.

- Bind authenticated service approval to the original recovered scheduler
  lease. Recheck it when claiming and saving the run and before connector
  attempts; return not-ready when takeover invalidates the old request.

- Guarded local SQLite approval now uses the shared scheduler lease and an
  execution ticket. A competing local command or active service cannot
  approve the same gate through this path.

- Preserve the original workspace identity from service setup through
  Quickstart publication and the first waiting run. Refuse observed
  replacement directories and handle Ctrl+C without treating cleanup as
  confirmed when ownership cannot be verified.

- Refuse remote recurring schedule changes and dispatch review writes from a
  service that lost its lease while reading a request or waiting for SQLite.
  Already admitted writes can still finish during graceful shutdown while the
  same lease remains valid.

- Reject unusable schedule trigger keys before saving or enabling new work.
  Preserve reads, disable and explicit repair of legacy definitions.

- Bind recurring dispatches to their original trigger request and refuse to
  execute a claim with later workflow, input, or idempotency key changes.

- Guide unconfirmed trigger submissions to read-only receipt recovery instead
  of suggesting a fresh key. Refuse incomplete or ambiguous trigger receipts.

- Report current registry publication status in authenticated workflow
  preflight without changing the immutable artifact.

- Reject overlapping ingress-token rotations in the same local private
  directory and distinguish publication from a later sync failure.

- Refuse observed rotation or mutation during ingress-token and credential
  reads. Nonblocking opens prevent a substituted named pipe from stalling
  authentication or connector credential resolution.

- Verify and restore backup files through length-checked, descriptor-bound
  reads. Reject unexpected directory entries and observed changes without
  publishing a partial restore.

- Bound backup manifest reads and creation to 16 MiB; reject ambiguous JSON
  and observed file changes without aborting the rest of an inventory.
  Report creation and verification from the manifest actually checked.

- Publish offline SQLite backups, restores, retained copies, and upgrades
  atomically without replacing destinations created after preflight. Refuse
  publication if the platform or filesystem cannot guarantee no replacement.

- Prevent SQLite backup source connections from recreating missing databases.
  Refuse publication when source database identities or layout change during
  the locked snapshot.

- Resolve and promote SQLite stable aliases through a transactional index
  instead of decoding the workflow's version history. Preserve exact-version
  precedence, immutable artifact checks, promotion CAS, and replay behavior.

- Run deadline sweeps independently of recurring connector dispatch, with
  lease and recovery checks before admission and graceful drain before release.

- Expose capped deadline backlog and successful sweep age in authenticated
  metrics, with a lease-aware starter alert. Use monotonic sweep cadence
  without changing persisted wall-clock deadlines.

- Use a compact transactional SQLite deadline index to select due runs and
  avoid loading future, unrelated, or already-audited run documents during
  routine sweeps. Older databases build the index on first writable open.

- Advance the bounded SQLite deadline and audit-repair scans past earlier
  batches. Use only the persisted execution deadline for expiry and avoid
  duplicate terminal audit evidence across recovery and publication.

- Mark configured deadline failures in redacted run detail's existing event
  and node error flags, without exposing error codes or changing the schema.

- Add SQLite-only `control-run-page` for bounded, read-only local discovery
  by run status and workflow ID. Local and authenticated pages now read counts
  and rows from one snapshot; legacy list output is unchanged.

- Add opt-in `resume-published --summary` for a fixed, value-free success
  status; newly generated Quickstart approval commands use it. Legacy calls
  still return full state, and the decision and observed-gate guard are unchanged.

- Add a source-first two-stage HTTP example with separate reviewed gates,
  mapped non-secret input, synchronized DSL/graph fixtures and an installed
  loopback regression for stale decisions, approval and rejection.

- Refuse redacted SQLite run review when its compact summary contradicts the
  run-row identity/status/node or selected event payloads contradict their
  indexed metadata. Preserve bounded reads and existing fixed failure shapes.

- Refuse redacted SQLite run details when the selected event tail is missing,
  misnumbered or malformed, rather than presenting an incorrect approval
  sequence. Keep valid detail responses, raw state and Workflow DSL unchanged.

- Protect service-soak evidence with the existing workspace lease through
  cutover, shutdown and report publication. Preserve the legacy marker and
  report contract while refusing linked or concurrently used directories.

- Protect the production-baseline evidence directory with an exclusive
  workspace lock through reset, checks, cleanup and report publication.
  Refuse linked or busy targets without overwriting evidence; retain the old
  safety marker, CLI options, report schema and all 19 check budgets.

- Keep package qualification within its original budget by admitting the same
  five isolated runtime/release/trigger/HTTP checks in one three-worker batch.
  Preserve all arguments, assertions, installed-source checks and failure
  drainage; UI/authoring stages and the 60-second deadline are unchanged.

- Add opt-in `control-run --redacted --storage sqlite` for bounded numbered
  run evidence without business payloads or runtime/state initialization.
  New Quickstarts emit this inspection argv; preserve raw local output and
  all DSL/state/report schemas, with explicit missing/corrupt/oversize refusal.

- Bind generated Quickstart approval commands to the initial waiting gate and
  add optional `resume-published --expected-waiting-sequence`. Refuse stale
  reuse without deciding a later gate, preserve legacy manual calls and result/
  DSL/state schemas, and qualify the actual emitted argv in installed journeys.

- Bind web-console human decisions to the reviewed waiting-event sequence.
  Require matching loaded evidence, refuse confirmation retargeting and forward
  the guard through the token-hiding proxy without an unguarded retry. Keep
  legacy direct proxy requests and existing unknown-outcome protections.

- Add opt-in observed-gate approval preconditions to the authenticated service,
  client and `service-resume --expected-waiting-sequence`. Reject stale or
  repeat-node decisions without effects, preserve legacy requests and define
  guarded audit-recovery behavior. Read run-detail status/events in one SQLite
  snapshot without changing DSL, stored state or response schemas.

- Bind approval execution to the control layer's original waiting snapshot,
  closing a handoff race that could approve a later gate. Keep the existing
  SQLite atomic claim and 409 response; copy supplied snapshots, reject a
  different run identity and preserve legacy direct executor calls.

- Retain bounded private package-child diagnostics before a failed installed-
  journey unittest removes its temporary workspace. Keep raw logs out of the
  assertion, preserve successful cleanup and fail on retention errors without
  changing runtime defaults, checks or deadlines.

- Protect the repository crash-recovery drill with a private kind-specific
  workspace marker and lifetime exclusive lease. Refuse unrelated directories,
  symlink targets and concurrent runners before token/config writes; keep the
  existing nine-check evidence and publish success only after confirmed release.

- Keep multi-gate approval audit recovery stable using the durable waiting
  timestamp. Bind SQLite resume claims to the loaded waiting snapshot, isolate
  execution tickets per invocation and clean up timeout returns. Fenced service
  decisions reuse the existing 409 response; DSL and state layout are unchanged.

- Reject repeated JSON object fields at service, Webhook and local UI helper/
  proxy admission, including equal and escaped-equivalent names at any depth.
  Reuse fixed malformed-request responses before approval, publication, trigger
  execution or proxy forwarding; preserve valid request types and DSL versions.

- Enable URI parsing explicitly for retention's read-only run-database
  attachment, fixing copy-on-write disposal on SQLite builds without a default
  `USE_URI` option. Preserve policies, protected/recent state and source bytes;
  require actual retained-copy and ledger-disposal cases in wheel qualification.

- Align package qualification and reproducible-build virtual environments with
  platform defaults (POSIX links, Windows copies), preserving shared-library
  paths for standalone Python interpreters. Keep isolated installs, all checks
  and deadlines; document real minimum-runtime qualification rather than grammar
  checks alone.

- Refuse duplicate fields before editor JSON imports, example/compile replies
  or HTTP headers/body edits can be applied. Preserve the current draft and
  unfinished fields with fixed, value-free correction guidance; keep numeric
  precision checks, stale-result fences and legitimate Unicode/object scopes.

- Refuse duplicate object fields in shared CLI JSON inputs and incoming Bundle/
  authoring-set members, including nested, equal and escape-equivalent names.
  Keep value-free errors, source/destination preservation, valid encodings and
  existing report codes; require the full installed regression class, including
  digest-matched refusals and explicit repair with original-byte backup.

- Offer opt-in HTTP mapping details in the editor's draft input check, reusing
  the existing 0.2.0 report for query types, body conflicts and mapped sizes.
  Keep the basic default, side-effect-free boundary and ephemeral input;
  reject wrong-version/stale results without silently downgrading. Require
  seven additional real installed checks and rendered detailed reports.

- Require finite UTF-8 JSON for new workflow validation, shared CLI JSON inputs,
  artifact encoding and trigger input copying. Refuse invalid values before new
  state/idempotency admission and reject nonfinite outbound HTTP bodies before
  credentials or transport. Keep valid bytes, numeric types, Unicode, existing
  error codes and limits; require the full regression class in the wheel.

- Read shared CLI JSON inputs through checked, bounded regular-file descriptors,
  refusing pipes/devices and observed replacement or in-place changes. Retain
  regular-file symlinks, exact 8 MiB inputs, JSON types and decoding; close
  descriptors on all paths and qualify real FIFO/race cases in the wheel.

- Admit and validate local publication sources before state initialization
  across raw Workflow, authoring-set and Bundle commands. Preserve verified
  inputs, existing state, final revalidation and immutable/idempotent publication;
  report missing raw input as a file error. Correct the authoring refusal test
  to assert absence while its temporary directory is still alive.

- Validate declared Workflow metadata before execution/publication: reject
  malformed or missing identity/name/version/status and non-string descriptions
  with the existing metadata error code and precise paths. Prevent validated
  CLI runs from reaching SQLite binding failures, preserve literal strings
  and extra metadata, and require the full regression class in wheel qualification.

- Diagnose malformed graph identities, references, node types and connector
  ids before topology indexing, with fixed messages and source paths rather
  than unhashable-key exceptions. Enforce existing string-id schema shapes
  without coercion; retain normal topology diagnostics and optional null
  transitions, and qualify CLI/editor/preflight/publication paths in the wheel.

- Return the existing structured validation report for decoded non-object
  Workflow JSON roots instead of crashing, preserving text refusals, object
  reports, DSL rules and exit codes. Require both refusal and compatibility
  checks against the installed wheel.

- Load only fixed authoring dependencies for local parse/compile/validate,
  visualize/write-back, explain and preflight commands, preserving reports,
  refusals, CLI patches and later runtime execution. Require fresh-process
  dependency/compatibility checks against the installed wheel.

- Add opt-in private, byte-bounded package stderr diagnostics to the checkout
  Quickstart drill, with source-free outcomes and unchanged default reports,
  qualification membership, process-group cleanup and execution deadlines.

- Reduce package qualification's sequential startup overhead with bounded
  help-command batches, isolated runtime/release checks and independent
  trigger-recovery/HTTP drills, keeping every installed
  command/assertion, failure propagation, workspace lease and existing deadline.

- Add opt-in local compile diagnostic `0.6.0` with a source-free numeric
  precision reason and declaration line, retaining all earlier reasons and
  legacy responses. Require three real installed refusals and a corrected-source
  success in package qualification. The editor now negotiates this version after
  earlier generic refusals and shows safe line/correction guidance, preserving
  old-helper fallback, draft ownership and the original shared deadline.

- Preserve exact integer-valued decimals in Skill HTTP/assertion/input-schema
  declarations and refuse other precision-losing numbers before output writes,
  with a source-free CLI correction and original line. Keep existing DSL and
  HTTP diagnostic contracts; require ten installed HTTP cases and three
  compile-time precision refusals in package qualification.

- Compare HTTP assertion response numbers without binary rounding or underflow,
  preventing distinct values from incorrectly allowing the success path;
  retain numeric equivalence, source parsing, fixed errors and response bounds.
  Require eight real installed-CLI assertion cases in package qualification.

- Restore the editor's missing-request warning when a newly configured HTTP
  URL is cleared back to its initial value while other edits remain invalid;
  preserve the last valid graph request and existing export refusals.

- Explain selected-node execution behavior beside the editor's Type field,
  distinguishing recorded progress, human decisions and connector calls;
  source mismatches remain explicit and exports/runtime behavior are unchanged.

- Offer optional private, byte-bounded unit failure diagnostics for the
  production-baseline bundle while preserving default evidence, check
  membership, supervision and execution budgets. A private progress snapshot
  identifies the last observed test and the three slowest finished cases even
  if the supervisor stops the worker before its final summary.

- Add opt-in text execution notes distinguishing recorded progress, human waits,
  connector dispatch and missing HTTP configuration; clarify the enterprise
  example pack without changing default reports or runtime behavior.

- Render terminal controls and direction-formatting characters as visible
  escapes in text workflow explanations, preserving ordinary Unicode, plain
  formatting, JSON reports and Workflow DSL semantics.

- Apply dedicated-directory admission and whole-run leases to the contributor
  demo and local authoring-delivery drill; refuse unrelated data before writes
  and report CLI refusals on stderr while preserving successful evidence.

- Hold an exclusive local-process lease throughout quickstart/package evidence
  runs, reject busy work directories before reset/build, and retain the lock
  inode across resets without changing workflow or evidence schemas.

- Guard quickstart/package qualification work directories with kind-specific
  safety markers before reset or reuse; refuse protected paths, target symlinks
  and unmarked non-empty directories without changing installed workflow APIs.

- Supervise the quickstart drill's wheel qualification in an owned POSIX
  process group, with bounded report capture and fail-closed timeout/interruption
  cleanup, without changing the 60-second qualification limit or its checks.

- Defer CLI execution and service imports until arguments are accepted, so
  help, version and parser refusals avoid loading the runtime while retaining
  existing output, command behavior and qualification deadlines.

- Avoid false missing-HTTP-request guidance for allowed whitespace in unsent
  URL fragments, preserving literal URLs and existing runtime checks.

- Use a local humanist UI font stack across the editor and control console,
  and replace heavy validation accent strips with fine status borders without
  changing workflow behavior.

- Make missing HTTP request guidance actionable with keyboard-accessible node
  navigation, retained pending edits, and unchanged Workflow DSL semantics.

- Offer opt-in, value-free production-baseline progress on stderr while
  preserving default JSON output, check membership, deadlines and verdicts.

- Fence live schedule and readiness reads to their originating snapshot,
  bound request/body waits, and label retained results after a live refresh.
  Accept valid readiness reports without changing their service contract,
  Workflow DSL, or execution behavior.

- Align browser and local UI-proxy run pagination with the service's existing
  512-character cursor bound, preserving audit's 128-character bound and
  fixed read-only routes; qualify this boundary against the installed wheel.

- Fence run and audit pagination to its originating live snapshot, bound
  request/body waits, accept the final audit page's empty cursor, and make
  the existing 500-row browser limit explicit instead of discarding pages.

- Pin unconfirmed dispatch-review retries to their original conclusion and
  completion timestamp, validate exact receipt outcomes, retain write guards
  across view changes, and bound evidence and review waits without replaying
  or changing dispatch execution.

- Serialize live version promotion and deprecation across view changes,
  bound their request and follow-up waits, and require fresh inventory after
  unconfirmed or conflicting changes without altering service CAS contracts.
  Contain hidden file inputs so they cannot widen narrow console layouts,
  while retaining a visible keyboard-focus indicator on the file action.

- Retain unconfirmed live workflow triggers across snapshot and selection
  changes, pin retry input and idempotency keys, prevent cross-mode bypasses,
  and bound trigger, staging, and preflight waits without changing the DSL.

- Fence staged workflow publication against obsolete async results, retain
  busy state across snapshot changes, bound waits, and require a fresh target
  review after an unconfirmed publication attempt.

- Preserve original staged workflow and trigger-input JSON in live UI proxy
  requests so browser number rounding cannot alter checks or execution input.

- Reject prototype and runtime override fields before configuring imported
  browser graphs, while preserving literal JSON keys in connector and metadata
  data during inspector staging and graph export.

- Restore the control console's empty-trigger status renderer so example and
  live snapshots can render without a missing-function error.

- Fence uncertain control-console approval and cancellation outcomes per run,
  require explicit reviewed acknowledgement, and discard stale snapshots.
  Bound live snapshot waits while preserving existing data on timeout.

- Bound editor JSON and Skill file-read waits to 60 seconds, keeping the
  current draft and previously staged Skill available for retry.

- Bound editor example loading to 60 seconds, preserving existing drafts and
  retaining the identified startup-only embedded fallback on timeout.

- Bound the editor's input preflight and streamed report to 60 seconds;
  retain the test input and never claim readiness when the check times out.

- Bound editor Workflow DSL validation and response reading to 60 seconds;
  timeouts preserve drafts and never trigger a local-only download.

- Bound editor Skill compilation and follow-up diagnostics with one 60-second
  deadline, preserving the draft and staged Skill when a helper stalls.

- Offer opt-in source-free HTML comment diagnostics and editor recovery hints,
  retaining older diagnostic responses and existing Workflow DSL behavior.

- Keep draft-wide HTTP URL guidance in sync with pending URL edits when other
  invalid inspector fields prevent applying them, without changing DSL export.

- Exclude standalone, list-prefixed and inline HTML comments from Skill step and
  hint inference, retaining same-line visible steps and refusing unclosed or
  ambiguous multiline blocks without changing published workflows. Refuse
  visible text or declarations after standalone comments instead of silently
  discarding them.

- Bound POSIX release-preflight Git commands to 30 seconds, terminating and
  reaping their owned process group on timeout and stopping if cleanup is uncertain.

- Bound retained Git output during release preflight and fail closed on
  oversized or invalid UTF-8 output.

- Keep Git error output out of release preflight results while preserving fixed
  failure codes and local diagnostic guidance.

- Discard release verification subprocess output and report a fixed failure
  summary instead of retaining or publishing arbitrary child logs.

- Fail release tag availability closed on unexpected local Git errors instead
  of treating them as an absent local tag.

- Label skipped release preflight checks as partial and add `--fail-on-skipped`
  for automation, preserving the existing default exit and JSON contracts.

- Give the production-baseline full unit suite up to 240 seconds while retaining
  the 600-second suite cap and 180-second limit for other checks.

- Add opt-in text output to authenticated remote workflow preflight, preserving
  JSON by default and escaping terminal controls in text summaries.

- Report a non-object HTTP root body as a body mapping parent error in the
  opt-in detailed preflight, with actionable text guidance.

- Reject malformed remote preflight statuses and non-boolean safety claims with
  the fixed value-free service error for both report versions.

- Omit undeclared input property names from opt-in 0.2.0 preflight error paths,
  retaining the existing 0.1.0 path for compatibility.

- Add opt-in local and authenticated service HTTP mapping preflight with a
  separate 0.2.0 report and a bounded work estimate; existing default, editor
  and bundle reports remain unchanged.

- Bound final HTTP query encoding before constructing an oversized URL and
  flag oversized mapped URLs during Quickstart preview and initialization.

- Bound ordinary JSON HTTP body mapping expansion before copying repeated
  inputs, including when large intermediate mappings are later overwritten.

- Reject raw tabs in HTTP URLs before query normalization can silently change
  the destination; percent-encoded tabs and unsent fragments remain allowed.

- Offer source-free line and percent-encoding guidance for unescaped HTTP
  targets in the CLI and opt-in editor diagnostics, with legacy fallbacks.

- Reject unescaped HTTP request targets before credential resolution and
  reject unexecutable explicit Skill HTTP declarations during compilation.

- Refuse oversized mapped HTTP bodies during Quickstart preview and setup,
  counting final UTF-8 JSON bytes without constructing the complete body.

- Detect conflicting HTTP body mapping parents in Quickstart before workspace
  creation, following runtime mapping order without copying business values.

- Validate all built-in HTTP credential descriptor shapes and header names
  before resolving any handle, without changing valid resolution order.

- Reject unserializable or oversized HTTP request bodies before resolving
  credential handles or contacting a credential provider.

- Check local links within every top-level public guide and exclude broken
  anchor links from documentation navigation paths.

- Refuse non-scalar HTTP query mapping inputs during Quickstart preview and
  initialization, before workspace creation or approval.

- Reject oversized SQLite trigger receipts before transferring their contents
  to Python, including during an atomic claim race.

- Replay matching completed SQLite trigger receipts across alias promotions
  with incompatible input schemas; validate new keys before claiming them.

- Reject malformed or request-mismatched SQLite trigger replay receipts as
  unresolved without repeating workflow execution or exposing stored values.

- Serialize SQLite-mode local one-shot additions with recurring creation to
  prevent concurrent cross-kind name collisions through supported entry points.

- Show selected-node missing HTTP URL guidance beside the editable field,
  while retaining the separate draft-wide status and accessible announcement.

- Preserve one-shot lookup failures and reject new cross-kind schedule-id
  collisions even when the existing record is corrupt; preserve old retries.

- Fence service recurring-trigger admission on lease ownership and recovery
  generation, including after a lease is lost and reacquired by the same process.

- Renew the manual SQLite due-run lease during long batches and stop further
  trigger admission on detected lease loss, without replaying uncertain work.

- Check the service shutdown gate for every recurring trigger in a claimed
  batch; record later unadmitted claims as uncertain without replaying them.

- Release the local SQLite due-runner's own lease when stale-claim recovery
  fails, without releasing a successor's lease or replaying uncertain work.

- Reject non-regular one-shot schedule files before reading or writing and use
  nonblocking open where supported to avoid hangs on substituted FIFOs; retain
  in-place updates for regular files.

- Report unreadable one-shot schedule JSON with a fixed, value-free error,
  including decoder depth and integer limits, before due processing.

- Reject unencodable trigger input and metadata with fixed, value-free errors
  before execution or idempotency admission.

- Normalize query input-mapping encoding failures into a fixed connector error
  before credential resolution or network access.

- Resolve input-mapping array indices without unbounded integer conversion,
  keeping runtime and preflight consistent for long and non-decimal tokens.

- Normalize HTTP transport invalid-URL, hostname-encoding and protocol
  exceptions into fixed, value-free failures, preserving failure routing.

- Open checked Skill files nonblocking where supported, preventing a swapped
  FIFO from stalling parsing before the descriptor identity check.

- Show the same source-free Skill correction hints in normal and preview
  quickstart refusals as in `compile`, before workspace creation.

- Add opt-in source-free HTTP scheme diagnostics and actionable editor and CLI
  recovery guidance without changing earlier diagnostic response versions.

- Refuse explicit Skill HTTP actions and assertions with uppercase or mixed-case
  URL schemes at compilation, matching the existing runtime rejection. Existing
  Workflow DSL and execution behavior are unchanged.

- Report anchored JSON decoder depth and integer-limit failures with fixed,
  source-free text, including during audit-evidence verification.

- Export the verified SQLite audit chain and redacted page from one read-only
  snapshot, without initializing missing state or migrating unsealed rows.

- Verify the SQLite audit schema, event count, and chain head in one read
  snapshot, preserving any caller-owned transaction during concurrent writes.

- Keep all SQLite lease and registry queries in backup validation read-only;
  a database removed between checks is not silently recreated.

- Encode filesystem paths in read-only SQLite audit and backup connections so
  URI-reserved characters cannot redirect validation or create an unintended
  database.

- Keep invalid HTTP inspector JSON private in save diagnostics and preserve
  unfinished input when a save first detects it, including graph-only drafts.

- Preserve malformed imported HTTP policy fields in a recovery graph without
  applying their node edits to the embedded source or hiding a missing URL.

- Make browser DSL export honor imported HTTP response-retention and
  exact-origin settings consistently with CLI write-back; expose the complete
  graph connector for read-only review before export.

- Flag HTTP request fields hidden by visual-graph omissions, while preserving
  source configuration and existing CLI write-back behavior.

- Warn when a visual connector differs from source DSL, preserving missing
  HTTP guidance and a recovery graph without changing legacy CLI write-back.

- Reject explicit visual node-type conflicts at write-back and in the editor;
  retain recovery graph export and accept omitted legacy graph type metadata.

- Allow editor inspection and safe graph export for existing DSL branches to
  recovery nodes or failure terminals, without rewriting their transitions.

- Preserve valid legacy failure and fallback edges without recognized branch
  labels across visualization and safe write-back, without changing the DSL
  or runtime routing.

- Update the editor's missing HTTP request warning as the current draft
  changes, including imported workflows, without modifying Workflow DSL or
  executing a request.

- Flag compiled HTTP tool nodes without requests in the editor's source-free
  compile review, with a clear distinction between the original compilation
  and later draft edits.

- Refuse unconfigured inferred HTTP actions in Quickstart previews and new
  workspaces before token generation or execution; preserve general DSL
  validation and existing published workflows.

- Clarify in first-use guidance and compile review that descriptive steps,
  verification nodes and hard-gate declarations do not execute the described
  work or replace an explicit human gate or executable connector.

- Refuse unclosed or mismatched Skill code fences before creating a draft, and
  offer an opt-in source-free diagnostic with the opening line. Existing 0.1.0
  diagnostic requests and published workflows remain unchanged.

### Added

- Add a separate development-only Ruff E/F/B and mypy CI job, with shared
  TypedDict contracts for Skill IR, Workflow DSL and RunState. Type checks
  preserve the Python 3.9 target; runtime dependencies remain empty.

- Add an explicit, provider-independent Agent connector protocol with filtered
  durable dependencies, bounded output-schema validation and opt-in structured
  result retention. Include a deterministic test adapter; no LLM SDK or runtime
  dependency is added and external code loading remains explicit.

- Add Workflow DSL 0.2.0 ordered decision nodes, durable input/output routing,
  explicit Skill branch references and convergence, multiple LiteGraph output
  ports, and the risk-routing example. Preserve 0.1.0 execution and HTTP result
  shapes; decision audit records contain branch indexes without business values.
- Surface nonempty descriptive/reserved DSL fields as advisory validation
  notices, and document their actual runtime behavior.

- Add 24 original Apache-2.0 Skill corpus cases and a CI benchmark for inference
  accuracy, false human gates and configured/enforced process-node coverage.

- Add an opt-in audit-evidence first-page consistency check without claiming
  authenticity or rejecting historical concurrent exports by default.

- Make the advisory synthetic SQLite lock probe available as the installed
  `sqlite-lock-probe` command, preserving the source-checkout entry point.

- Add an optional synthetic SQLite concurrency probe for comparing runtime
  environments without accessing service state or claiming that a clean run
  proves storage safety. An optional temporary parent directory selects the
  filesystem without opening existing databases.

- Declare `workflow_version` once in a Skill to compile, export, repair and
  quickstart a reviewed new workflow version without editing generated JSON.
  Keep the `0.1.0` default, immutable publication and existing run bindings.

- Add workflow-level input contract review and local draft input/mapping
  preflight to the editor, with ephemeral test input, stale-result protection,
  unchanged exports, and mandatory installed endpoint/asset qualification.

- Add a read-only quickstart readiness preview using the existing value-free
  input/mapping preflight report; check the unused workspace location without
  generating a token, publishing or running.

- Add optional quickstart business input, validated before initialization and
  retained through normal trigger admission for approval and connector mapping.

- Add explicit Skill trigger-input declarations using the existing bounded
  `input_schema`; qualify typed admission before claims, runs, audit or HTTP
  effects through the installed approval/action/assertion journey.

- Add explicit Skill HTTP action declarations with request bodies, input
  mappings, credential handles, and metadata-only response retention by default;
  qualify approval → POST → result check through the installed published-run CLI.

- Add a read-only HTTP assertion inspector with typed comparisons, source-DSL
  destinations, and complete connector configuration; keep the desktop canvas
  bounded while scrolling node parameters and prevent hidden file-input overflow.

- Add explicit HTTP assertion declarations in selected Skill steps, preserving
  clean titles, source mapping, and credential handles while generating the
  executable connector and failure transitions without manual DSL editing.

- Add the explicit `http_assert` connector for bounded GET/JSON equality
  checks, fixed response-free results, and ordinary success/failure transitions.

- Add explicit `<!-- skill2workflow: human_gate -->` step declarations so
  authors can require durable human approval independently of title wording;
  reject invalid declarations and remove markers from compiled display text.

- Added explicit numbered `Workflow` and `Steps` section compilation when no
  Checklist section is recognized. Source mapping, existing human gates, and
  Checklist precedence are preserved; ambiguous multiple processes are rejected
  instead of silently becoming a generic review step. Published DSL is unchanged.

- Added single-service Linux Docker self-hosting with a wheel-built non-root
  image, private read-only config and credential mounts, persistent SQLite
  state, and a manual operator runbook. A dedicated Linux CI drill covers
  bootstrap, authenticated go-live, offline backup/restore, restart, and
  restored-state startup. This does not publish an image or provide TLS,
  multi-instance coordination, or exactly-once external effects.

- Added `service-lark-tenant-credential-check`, an explicit value-free
  self-hosted Feishu China credential verification command. It performs one
  bounded token exchange without creating a task, starting a workflow,
  retaining a token, or printing credential material.

- Extended `service-go-live-check` with optional
  `--verify-lark-tenant-credential`. The explicit flag adds one value-free
  Feishu China credential preflight after local Doctor succeeds; a non-ready
  result short-circuits before service Probe or ingress-token access. Default
  go-live behavior remains local and provider-free.

- Added an optional Feishu China tenant-token credential descriptor for the
  self-hosted service. It derives `lark_bot_access_token` from a non-secret App
  ID and a reserved owner-only App Secret file per execution; issued tokens are
  not cached or persisted, and the App Secret handle cannot be requested by a
  connector.

- Added `service-go-live-check`, a read-only single-instance deployment gate.
  It orders the running-service Doctor, fixed unauthenticated Probe, and
  protected operational-readiness report, short-circuiting before network or
  token access when earlier prerequisites are not ready.

- Extended the protected live control UI with `Review Publish Target`. After a
  staged DSL passes release preflight, it shows a value-free `new`,
  `idempotent`, or `conflict` target result before enabling publication. The
  browser never receives the ingress token; the review is advisory and the
  existing immutable publication transaction remains authoritative.

### Fixed

- Audit evidence export checks that the staged JSON file still matches the
  descriptor it wrote before publishing. A substituted staging file causes
  export to fail.

- The editor now shows line breaks in imported HTTP URLs instead of displaying
  a different, apparently valid address. Removing the break updates the draft
  and both exports; a newly pasted multiline URL is not silently joined or saved.

- Repairing an HTTP URL in the editor no longer removes line breaks from an
  untouched node title or normalizes the description and action text. Graph
  write-back also preserves an unchanged title's surrounding whitespace.

- A deadline reached after a connector call or retry delay now commits the
  node result with the failed run. An accepted approval no longer returns a
  misleading conflict or loses its failure audit after the provider was called.

- Repeating an approval while its provider request is in flight now returns
  a conflict instead of acknowledging a second request or writing a spurious
  `run_running` audit row. Audit repair uses the most recent decision, even
  on a third visit to the same gate, and the service no longer confirms the
  opposite choice when it only repaired an earlier decision.

- When a transition cycle exhausts the existing node-visit limit, save a
  terminal failure that ties the gate trace and published audit to the same
  stop. Preserve prior connector results and refuse to manufacture new audit
  rows when a legacy failed decision has no terminal checkpoint.

- Graceful service shutdown wakes an idle HTTP listener immediately instead
  of waiting for its next poll. Existing requests still drain before the
  scheduler lease is released.

- Quickstart wheel qualification runs independent authoring and input checks
  in one bounded pool. Opt-in package diagnostics record the last stage
  entered before a timeout without relaxing the deadline or skipping checks.

- A detailed preflight of an unpublished draft now rejects a service report
  whose input or mapping findings disagree with the submitted data, even when
  the input has the same number of fields. Text output identifies the missing
  declared fields and types without printing input values.

- Remote target reviews and publication receipts now have to match the content
  submitted, not just a workflow ID and version. A mismatched receipt leaves
  the staged workflow available for another read-only target review; the
  control console does not report success or resend the publication.

- The control console now refuses malformed UTF-8 in a staged workflow or
  trigger input before sending a request. A failed replacement cannot reuse
  the previous candidate's checks; valid JSON text and numeric tokens are
  preserved for preflight and explicit submission.

- Loading local Workflow DSL or LiteGraph JSON in the editor now rejects invalid
  UTF-8 rather than silently changing string values. Valid files, including
  a literal replacement character, keep their existing import behavior.

- A UTF-8 byte order mark at the start of a Skill no longer hides its
  frontmatter or changes the workflow ID when compiled outside the editor.
  Repeated leading marks are refused; existing Workflow DSL is unchanged.

- Authoring commands no longer overwrite an input with another format when
  `-o` names the same file, even through a hard link or symlink. Intentional
  in-place `write-back` to the Workflow DSL is still supported.

- The public service configuration schema now accepts the optional Feishu
  credential references written by `service-init` and ships with the wheel
  for offline validation. The loader rejects non-string credential handles
  instead of silently converting them to names.

- A deeply nested service configuration now produces a normal refusal before
  JSON decoding. This prevents a startup or Doctor check from aborting in
  the Python 3.9.6 interpreter; valid configurations are unchanged.

- Find HTTP assertion nodes with missing endpoints in the editor. Navigation
  focuses the read-only endpoint and points back to the source for repair;
  visual-only changes no longer misrepresent what the exported DSL will run.

- Execution notes distinguish invalid HTTP targets from missing URLs for HTTP
  calls and assertions. The editor no longer flags spaces in a query the
  runtime will encode via an input mapping. DSL export preserves the literal
  URL; runtime behavior and preflight report formats are unchanged.

- Clearing a node's retry count or delay in the editor now restores that
  workflow default on save. Zero remains an explicit override. Sparse graph
  imports show the retained source value instead of a misleading empty field.

- Keep inherited retry settings distinct from zero in editor export and CLI
  write-back. Workflow explanations now report each node's effective retry
  count and delay independently, matching the executor for partial overrides.
  Invalid graph retry or node-timeout edits no longer silently become integers.

- Preserve the type and value of an unchanged HTTP request timeout in editor
  DSL export and CLI LiteGraph write-back. Moving a node no longer rounds
  `0.5` to zero or converts a legacy numeric string to milliseconds.
  New boolean or fractional timeout edits are rejected rather than coerced.

- Detect changes such as JSON `true` to `1` inside HTTP bodies, input schemas
  and other reviewed fields. Bundle and published-version diffs report the
  affected sections and IDs without exposing values. Each Bundle is read
  once so its reported workflow digest and compared content agree.

- Resume a run already at its second approval when the old writer recorded
  a different UTC timestamp on the wait audit row. Preserve the original
  records; a genuinely interrupted batch still needs repair, and conflicting
  evidence returns a conflict without deciding the gate.

- Compare trigger input integers and schema bounds exactly, including values
  larger than floating-point range. Local and remote preflight and trigger
  admission use the same checks; nonfinite floats remain invalid.

- Refuse duplicate fields and observed in-place changes in service configuration
  reads. Startup, Doctor, configured startup waiting, and systemd generation
  share the same 64 KiB reader; existing configuration versions and mode
  requirements stay unchanged.

- Make `service-wait` share its positive timeout across both probe endpoints
  and poll delays. Do not start an extra request or accept late readiness
  after expiry. Keep the zero-timeout single probe, output and exit codes.
  Treat ambiguous or unreadable probe replies as unavailable.

- Recognize indented and simple list/blockquote fenced examples during Skill
  compilation. Conservative container and indentation matching keeps an
  unclosed example from becoming executable; review the generated draft if
  later steps are excluded. Published workflows remain unchanged.

- Apply the same backtick and tilde fence rules to Checklist extraction and
  guidance hints as to explicit Workflow/Steps sections. Supported fenced examples no
  longer become newly compiled steps or hard gates; review changed drafts before
  publication. Existing published Workflow DSL is unchanged.

- Warn on standard error when failed service initialization or quickstart
  cannot confirm workspace cleanup. The fixed warning includes no path or
  secret and preserves the original error and exit status.

- On failed service initialization or quickstart, skip best-effort workspace
  cleanup if a pinned directory identity is unavailable or the target has
  already been replaced. Cleanup still requires a trusted, stable parent; its
  identity check and removal are not atomic. Document manual handling of any
  remaining workspace and ingress secret.

- Document both first-run approval and rejection, the rejection result status,
  and the unredacted local inspection boundary. Installed-wheel qualification
  now verifies that rejecting an input-aware Skill records the decision without
  sending its later HTTP request; the quickstart result contract is unchanged.

- Restore a short, task-oriented README and a complete public-guide reference;
  check local links, section anchors and bounded guide reachability without
  duplicating detailed contracts or delivery history in the product entrypoint.

- Align ordinary and remote preflight input normalization with the existing
  canonical 1 MiB trigger boundary, rejecting oversize/expanded or nonfinite
  input without a misleading ready report or internal availability error.

- Prevent obsolete JSON, example and Skill import work from replacing newer
  drafts or repainting stale errors. Preserve edits, keep example fallbacks
  current-intent-only and provide source-safe JSON read/parse recovery.

- Make rejected Skill imports recoverable with safe frontmatter reasons,
  approximate source lines and explicit edit/reselect/recompile guidance;
  preserve the active draft and fence stale requests. Keep legacy API refusals
  unchanged unless diagnostics are explicitly requested.

- Preserve Skill identity when optional metadata contains `name`/`description`;
  decode common multiline and quoted frontmatter strings, reject ambiguous
  duplicates safely, and qualify the real installed CLI/UI compilation path.

- Explain editor input-check failures with declared types, missing required
  fields and safe length/range hints instead of a generic path-only error;
  preserve check-only behavior and avoid echoing rejected values or unknown keys.

- Enforce the production-baseline bundle's shared remaining execution budget;
  stop owned POSIX check process groups on timeout and preserve artifacts when
  cleanup cannot be confirmed, without changing its 19 checks or evidence schema.

- Reduce repeated idle shutdown waits in owned HTTP test fixtures while
  preserving real network checks, all assertions and production timeout policies.

- Restrict UI static GET/HEAD to the fixed packaged public assets instead of
  serving its surrounding directory. Refuse directory listings, private
  neighbors, symlink components, special files and oversized assets; require
  installed-only private-file refusal qualification.

- Refuse quickstart initialization when a required HTTP input mapping source is
  missing, even when the declared input schema accepts the supplied object.

- Reject custom quickstart Skills with a non-manual connector before their
  first human gate, rather than running that connector during initialization.

- Make browser graph downloads compatible with strict CLI write-back by
  including actual type-default titles and synchronizing pending parameter
  edits before serialization; announce successful graph export explicitly.

- Preserve omitted HTTP request fields when inspecting and saving a node;
  reject invalid edits without partially changing the request, retain typed
  JSON bodies, and explain explicit reset values in the editor.

- Keep standby readiness and recurring dispatch inactive until takeover
  recovery and audit reconciliation complete, rather than enabling on lease
  acquisition alone.

- Pinned Python 3.9 CI and release preflight to Ubuntu 24.04 so the supported
  floor remains executable after `ubuntu-latest` moved to Ubuntu 26.04.
  Python 3.14 and the deployment gates still use `ubuntu-latest`.

- Corrected self-hosted go-live paths to the actual `service-init` result
  fields and `ingress-token` filename, and separated Docker initialization
  from the installed-wheel/systemd path.

- Made live human-decision and cancellation conflicts actionable. A `409` now
  disables actions from the stale run snapshot until a new live snapshot is
  loaded; the UI never retries or infers a run outcome.

- Made live-console dispatch-review conflicts actionable. A `409` now disables
  review controls based on stale dispatch evidence until the operator explicitly
  reloads it; the UI never retries or infers a review outcome.

- Made live-console promotion and deprecation conflicts actionable. A `409`
  now disables the stale action and requires an explicit workflow-inventory
  reload before another confirmation; the UI never retries or assumes a
  mutation succeeded.

- Made a live-console publication `409` actionable. A stale target review is
  discarded while the browser-only staged document is retained; the operator
  must explicitly re-review before another publish attempt, with no automatic
  retry.

- Included `web/control.js` in the wheel's allowlisted static data. Installed
  `control.html` references this script; release qualification now fetches and
  checks it so a missing interactive control plane cannot pass.

- Added `service-workflow-release-target-review` and
  `authoring-service-release-target-review` for authenticated, value-free,
  point-in-time review of an immutable publication target. They classify a
  candidate as `new`, safely `idempotent`, or `conflict` without reserving a
  version or writing registry/audit state; immutable publication remains the
  authoritative atomic decision.

- Added `authoring-service-release-preflight` and `authoring-service-publish`
  for verified private authoring sets targeting an authenticated self-hosted
  service. Both reject damaged local artifacts before token reads or network
  calls; preflight and immutable publication remain separate, and neither
  starts a run.

- Added `authoring-publish` for a same-machine handoff from a fully verified
  private authoring set to immutable local publication. It refuses altered
  artifacts before state initialization and does not trigger execution,
  resolve credentials, or call connectors.

- Extended installed `quickstart` with an explicit local `--skill` input for a
  user-owned controlled workflow. It validates and requires a real human gate
  before creating a workspace, copies accepted bytes into its private example
  directory, and keeps the caller's source path out of emitted Workflow DSL
  and command output.

- Added `audit-evidence` for a fresh, owner-only, bounded redacted local
  SQLite audit-page handoff. It verifies the full audit chain before an atomic
  no-overwrite write and records integrity plus page truncation without raw
  audit payload values.

- Added `audit-evidence-verify` and a public schema so recipients can validate
  an owner-only evidence envelope's fixed redaction and paging contract without
  reading runtime state; it explicitly does not claim signature or provenance.

- Added `authoring-repair` for a damaged local authoring set. It builds and
  verifies a replacement from the original Skill before a reversible sibling
  backup/replacement swap, preserving the prior directory for review.

- Added `authoring-repair --dry-run`, a no-target-write repair preflight that
  fully rebuilds and verifies a temporary candidate before an operator elects
  to perform the explicit backup/replacement swap.

- Extended the local authoring-delivery smoke to prove verification detection
  and repair before Bundle publication and both controlled human-gate outcomes.

- Added an end-to-end local authoring-delivery smoke. It proves the standard
  Skill-to-private-artifact-to-verified-Bundle-to-publication-to-human-gate
  path and records local audit/snapshot evidence without a network call,
  credential, or external connector.

- Extended the authoring-delivery smoke with an independent explicit-rejection
  run. The local evidence now proves both approved completion and a rejected
  human gate reaching `failed` with separate terminal audit evidence.

- Added a dedicated CI user-journey gate on Python 3.14. It exercises the
  local Pilot, scenario pack, explicit external connector fixture, and
  isolated installed-wheel quickstart without live providers or credentials.

- Hardened portable workflow provenance against local-path disclosure.
  `authoring-export` serializes the fixed `SKILL.md` source marker, while
  Bundle creation and verification reject absolute local node source paths.

- Hardened local authoring artifacts with the existing conservative
  secret-hygiene boundary. `authoring-export` now rejects obvious secret-like
  compiled values before writing any files, and `authoring-verify` rejects
  matching received or manually altered sets without echoing a value.

- Added `authoring-bundle` as the verified handoff from a local authoring set
  to the existing deterministic, secret-checked Workflow Bundle. It reads only
  the bytes that pass complete authoring verification and never publishes or
  executes the workflow.

- Added `authoring-verify` for read-only local authoring-artifact integrity
  checks. It returns fixed value-free errors while checking private permissions,
  member digests, DSL validity, source-free review consistency, and LiteGraph
  derivation; hashes remain integrity checks, not authenticity signatures.

- Added `authoring-export` for durable local Skill review. It creates a fresh
  owner-only directory with the authoritative Workflow DSL, derived LiteGraph
  view, source-free compile review, and checksum manifest; it neither copies
  Skill source nor resolves credentials, publishes, or executes a workflow.

- Improved installed-editor DSL validation findings with a safe node ordinal
  when the compiler error applies to a node. The response still excludes node
  names, paths, messages, and submitted values.

- Added authoritative local Workflow DSL validation to the installed editor.
  **Validate DSL** and installed **Save DSL** use the compiler validator before
  download and receive only bounded, source-free error codes.

- Extended isolated wheel qualification to compile a copied local `SKILL.md`
  with the installed `compile --review` command, validate the written Workflow
  DSL, and enforce the fixed source-free review contract.

- Added `compile --review` for headless authoring and CI. It emits the same
  fixed source-free compile-review contract as the editor while preserving the
  default DSL-only `compile` output.

- Added a source-free **SKILL Compile Review** to the local editor flow. It
  reports compiler-inferred structural counts and fixed missing-control notices
  without echoing Skill content or changing, publishing, or executing the
  draft.

- Hardened local `SKILL.md` staging with strict browser-side UTF-8 byte
  decoding. Malformed source files now stop before compilation instead of being
  silently rewritten by replacement decoding.

- Bundled pinned LiteGraph 0.7.18 editor assets in the wheel and static
  preview, including the upstream MIT notice and SHA-256 verification. The
  visual editor no longer requires CDN access or runtime internet egress.

- Added local `SKILL.md` compilation to the installed LiteGraph editor. One
  bounded Skill document can be compiled into an in-memory draft DSL through a
  fixed loopback route, with no file write, service-token access, publication,
  or execution.

- Added **Review Started Run** to the live workflow review. An accepted,
  validated trigger receipt can now open the existing bounded redacted run
  detail directly, without re-triggering work, accepting a user-supplied run
  id, or exposing input values.

- Added a staged business-input live trigger path. Operators can upload one
  bounded non-secret JSON object, receive a value-free service preflight, and
  explicitly start the exact published version through a fixed server-side-token
  proxy. The UI never renders input values; uncertain manual retries preserve
  the same staged object and idempotency key.

- Added a confirmation-protected **Start Empty Trigger** action for a selected
  published version that has just passed its empty-trigger preflight. The live
  proxy fixes the source and empty input, preserves its server-side ingress
  token, validates the compact receipt, and permits only an explicit retry with
  the same in-memory idempotency key after an uncertain outcome.

- Added an authenticated, side-effect-free Workflow release preflight and a
  required **Check Staged Workflow** control before live publication. It
  validates the complete staged DSL document without persisting it, resolving
  credentials, or invoking connectors, then returns only a bounded value-free
  structural and empty-trigger-readiness report.

- Added a confirmation-protected **Publish Staged Workflow** action to the
  installed live control-plane UI. It accepts one bounded local Workflow DSL
  JSON document, forwards only the fixed publication envelope through a
  server-side-token proxy, validates the compact redacted result, refreshes
  inventory, and never promotes an alias or starts a run.

- Added a confirmation-protected **Promote to production** action for a
  selected published live workflow version. It uses the observed production
  alias target as a compare-and-swap precondition through a fixed authenticated
  proxy and never accepts arbitrary aliases, workflow payloads, credentials, or
  trigger input.

- Added a confirmation-protected **Deprecate version** action for a selected
  live workflow version with no active alias. It sends the observed checksum
  and complete alias set through a fixed authenticated proxy; a stale inventory
  receives a conflict and cannot silently retire a version that changed during
  review. Immutable artifacts remain available for audit and rollback review.

- Added a confirmation-protected **Record Review** action for an uncertain
  recurring dispatch in the live console. It sends only the selected
  server-provided completion timestamp and a fixed outcome allowlist through a
  CAS-protected review route; it never replays, claims, or changes dispatch
  state.

- Added **Load Dispatch Evidence** to the live schedule view. Operators can
  inspect bounded redacted recurring-dispatch pages and load older evidence
  through fixed same-origin routes, including `uncertain` outcomes, without
  claiming, replaying, reviewing, or mutating a dispatch.

- Added **Compare Versions** to the live Workflow review. Operators can select
  another version of the same workflow and fetch a bounded structural diff
  through a fixed authenticated proxy. The browser accepts only the exact
  `skill2workflow-workflow-diff-0.1.0` contract; workflow values, credentials,
  provider data, and execution remain outside the UI boundary.

- Added a bounded **Check Empty Trigger** action to the live Workflow review.
  It sends only `{}` through a fixed authenticated preflight proxy and reports
  input/mapping readiness without accepting business values, resolving
  credentials, invoking connectors, or creating a run.

- Added a bounded **Review Workflow Plan** action to the live control-plane
  UI. It uses a fixed same-origin proxy for the existing authenticated,
  side-effect-free explanation contract and shows topology, gates, connector
  side effects, retries, and timeouts without exposing Workflow values,
  credentials, or invoking a connector.

- Added a bounded **Load Live Workflows** view to the live control-plane UI.
  It reuses the authenticated redacted published-version inventory through a
  fixed server-side proxy and shows lifecycle status, aliases, and recognition
  checksum prefixes without exposing Workflow content, paths, credentials,
  trigger inputs, or provider data.

- Added a bounded **Load Live Readiness** view to the live control-plane UI.
  It reuses the authenticated operational-readiness contract through a fixed
  server-side proxy and renders service, artifact, audit, backup, and blocking
  reason checks without exposing paths, workflow content, credentials, lease
  identities, or provider data.

- Added a bounded **Load Live Schedules** view to the live control-plane UI.
  It reuses the existing redacted recurring-schedule inventory through a fixed
  server-side proxy, keeps the token server-side, and exposes no schedule
  mutation, trigger input, lease identity, credential, or provider payload.

- Added a bounded **Load Older Audit** control to the live control-plane UI.
  It reuses the existing redacted audit-event cursor contract through a fixed
  server-side proxy, deduplicates sequence numbers, caps browser retention at
  500 events, and forwards no browser-authored filters or credentials.

- Added a confirmation-protected **Cancel run** action to the live control-plane
  UI for `created`, `running`, and `waiting` runs. It reuses durable
  cooperative cancellation and never claims forceful termination, rollback, or
  provider reconciliation.

- Added a bounded **Load Older Runs** control to the live control-plane UI.
  It reuses the redacted cursor-paged run-list contract, deduplicates rows,
  caps browser retention at 500 runs, and forwards no arbitrary service query.

- Added bounded redacted live run-detail inspection to the control-plane UI.
  Selecting a live run fetches at most the existing 50-event/64 KiB projection
  through a fixed server-side proxy before an operator makes a human-gate
  decision; raw workflow inputs, connector output, and credentials remain out
  of the browser contract.

- Added a confirmation-protected human-gate action to the live control-plane
  UI. Selecting a waiting run exposes fixed Approve/Reject controls that reuse
  the authenticated resume contract without placing the ingress token in the
  browser or adding arbitrary proxying.

- Added a live-console **Download Support Bundle** action for the existing
  bounded, redacted support artifact. It uses a fixed read-only proxy and
  protected server-side token handling; the bundle is never uploaded
  automatically.

- Added explicit fixed-interval live snapshot refresh to the installed control
  console. The 10-second timer pauses while the page is hidden, stops when the
  operator returns to static/file snapshots, and preserves the last valid view
  across transient refresh failures.

- Added a bounded service-readiness badge to the installed live control-plane
  UI. It composes the existing health/readiness probe contract through a fixed
  same-origin route and distinguishes static mode from a not-ready or
  unavailable service without exposing credentials.

- Added an opt-in live control-plane view to the installed `skill2workflow ui`
  launcher. With an exact service origin and owner-only ingress token file,
  **Load Live Snapshot** uses a fixed same-origin read-only proxy; the browser
  never receives the token and static mode remains the default.

- Added the installed `skill2workflow ui` launcher. Wheel users can serve the
  static LiteGraph editor, control-plane inspector, and example assets from a
  loopback-only command without a source checkout; the packaged surface does
  not read runtime state or credentials.

- Added a protected, compare-and-swap uncertain-dispatch review action. Operators
  can persist one of three fixed conclusions and read it back through the
  authenticated service or installed CLI without changing `uncertain` status,
  replaying work, or exposing provider data.

- Added an optional manifest-declared durable metadata vocabulary for explicit
  external connectors. Reviewed finite string enums, booleans, and bounded
  identifier lists can now survive the executor projection; malformed or
  duplicate declarations fail before registration, and direct connector
  results remain unchanged.

- Added a durable value-free projection for non-built-in connector metadata:
  `output`, `audit`, input-mapping, and credential summaries now retain only
  the fixed status/presence vocabulary and bounded identifier lists before
  entering JSON/SQLite run state or connector events. Immediate connector
  results remain unchanged.

- Added a durable executor boundary for external connector failure text:
  immediate connector callers retain their existing diagnostics, while failed
  external results use the fixed `external connector failed` message in run
  state, retries, and audit events.

- Added repeatable `service-init --http-allowed-origin` options so operators
  can configure the service-wide built-in HTTP egress policy without hand
  editing generated JSON; initialization canonicalizes and validates origins
  before creating the workspace.

- Added optional service-wide `runtime.http_allowed_origins` governance for
  the built-in HTTP connector. Exact origins are validated at service startup
  and enforced before credential resolution or network access for direct and
  recurring execution; omission remains backward compatible.

- Normalized unexpected exceptions from explicitly loaded external connector
  fixtures to the fixed `external connector execution failed` message before
  they can enter durable run state.

- Normalized built-in HTTP transport and request-body serialization failures
  to fixed value-free messages, preventing URLs, provider-transport details,
  proxy text, socket errors, and mapped-value representations from entering
  durable connector failure results.

- Added a fixed no-redirect boundary to the built-in HTTP connector. `3xx`
  responses now fail before any follow-up request, preventing credential
  headers from being replayed to another target; non-redirect behavior is
  unchanged.

- Added a direct-egress boundary to the built-in HTTP connector. Ambient
  `http_proxy`, `https_proxy`, and `ALL_PROXY` settings are ignored so
  resolved credentials cannot be routed through an unreviewed process proxy.

- Added bounded HTTP request metadata: 16,384-byte URLs, 32-byte ASCII
  methods, and 64-entry/65,536-byte headers. Invalid metadata now fails with
  the connector's normalized error contract before network access.

- Added optional exact-origin HTTP egress governance through
  `connector.request.allowed_origins`, enforced before credential resolution
  and network access; omission remains backward compatible.

- Added opt-in HTTP `response_mode: "metadata"` to discard raw response headers
  and bodies after bounded reading while preserving status and size metadata;
  `full` remains the backward-compatible default.

- Added bounded HTTP connector query-parameter input mapping through
  `/query/<name>` targets, with scalar-only values and no template or expression
  evaluation.

- Added `connectors --connector-fixture` so operators can inspect a reviewed
  external connector manifest before running it, without creating state or
  executing connector code.

- Hardened explicit external connector fixture loading with a 2 MiB UTF-8
  source bound, regular-file/no-follow checks, device/inode identity checks,
  replacement detection, and in-memory compilation.

- Added an explicit local `--connector-fixture` flag for `run`, `resume`, and
  `bundle-run`, allowing reviewed external connector fixtures to participate in
  one CLI process without changing the default registry or service boundary.

- Added secret-free `operator_commands` argv arrays to the installed quickstart
  result, plus the fixed `quickstart-result-0.1.0` schema, so wrappers can
  inspect, approve, doctor, and start the generated workspace without manual
  path reconstruction.

- Added a standard installed-console `skill2workflow --version` identity
  check, with wheel qualification proving it matches distribution metadata.

- Added optional `bundle-run --summary` output for a value-free successful-run
  contract containing status counters and Bundle provenance without workflow,
  input, node-result, connector, or credential payloads.

- Extended the isolated wheel package smoke to execute the installed
  `bundle-run --summary` command against SQLite and verify its fixed schema,
  waiting status, consent flag, and Bundle fingerprint.

- Added optional `bundle-run --format json` output for a stable, value-free
  side-effect-consent refusal report that automation can classify without
  parsing human-readable stderr.

- Added exact verified Bundle provenance to successful runs through the
  value-free `context.bundle_run.bundle_sha256` digest, computed from the same
  bounded archive read used for execution.

- Added compact `context.bundle_run` evidence to successful Bundle runs,
  recording verification and side-effect-consent booleans without retaining
  credentials, provider payloads, or extra Bundle values.

- Added an explicit `bundle-run --allow-side-effects` consent guard: a
  connector-bearing Bundle cannot create state, resolve credentials, or call a
  network connector until the operator opts in.

- Added `bundle-preflight` for value-free, side-effect-free admission checks on
  verified bundles and optional trigger input; `bundle-run --input` reuses the
  same check before creating state or resolving credentials.

- Added `bundle-run`: verify a portable bundle before delegating to the normal
  local executor, with no publication, alias mutation, or second execution
  authority.

- Added value-free `bundle-diff` review for two verified Workflow DSL bundles,
  reusing the published-version structural diff semantics without exposing
  workflow values or executing either artifact.

- Added explicit local `bundle-publish` handoff: a bundle is fully verified
  in memory before entering the normal immutable Workflow publication path.
  Publishing does not execute workflows, resolve credentials, or call
  connectors.

- Added deterministic local Workflow DSL bundles through `bundle-create` and
  `bundle-verify`. The fixed `skill2workflow-workflow-bundle-0.1.0` ZIP
  contains only a digest-bound manifest and validated `workflow.json`; creation
  and verification enforce secret hygiene, regular-file/path safety, bounded
  archive/member sizes, and no-extraction/no-execution verification. Bundles
  are a sharing format, not a credential container or second execution
  authority. See `docs/workflow-bundles.md`.

- Added local `preflight` and authenticated `service-workflow-preflight`
  commands for checking trigger input contracts and HTTP request mappings before
  execution. The fixed `skill2workflow-workflow-preflight-0.1.0` report is
  bounded, side-effect free, and value free: it never calls connectors,
  resolves credentials, writes state, or echoes trigger values. See
  `docs/workflow-preflight.md`.

- Added `explain` and authenticated `service-workflow-explain` execution-plan
  views for Workflow DSL artifacts. The fixed
  `skill2workflow-workflow-explanation-0.1.0` contract is bounded to 64 KiB,
  reports topology, human gates, connector metadata, input shape, retries, and
  timeouts, and excludes connector request values, instructions, credentials,
  and trigger inputs. The plan is strictly read-only and side-effect free;
  see `docs/workflow-explanation.md`.

- Bounded SQLite trigger-ledger `response_json` values to 64 KiB UTF-8 JSON
  objects. Completed-row writes validate before advancing the pending claim;
  oversized, malformed, empty, or non-object replay rows fail closed as
  unresolved idempotency outcomes without changing trigger keys, fingerprints,
  replay fields, or the public response schema. See
  `docs/sqlite-trigger-ledger-boundary.md`.

- Bounded SQLite workflow registry `record_json` values to 2 MiB UTF-8 JSON
  objects across publication, direct/complete reads, alias resolution,
  snapshots, diagnostics, deprecation, promotion, and JSON-to-SQLite import.
  Replacement and alias-update batches validate before mutation; registry
  fields, aliases, checksums, artifacts, and compatibility paths remain
  unchanged. See `docs/sqlite-workflow-record-boundary.md`.

- Bounded local control-plane audit events to 1 MiB UTF-8 JSON-object
  documents across JSONL and SQLite writes, bounded reads, and JSON-to-SQLite
  import. Batch appends validate before emitting any member; event fields,
  filters, and audit-chain semantics remain compatible. See
  `docs/audit-event-boundary.md`.

- Bounded complete SQLite run-state documents to 8 MiB on durable writes and
  full-state reads, including interrupted recovery, cancellation, deadline
  expiry, and startup summary repair. The SQLite service state shape and
  compact operator projections remain compatible; see
  `docs/sqlite-run-state-boundary.md`.

- Bounded the normalized result envelope returned by explicitly loaded
  external connectors to 1 MiB and required a strict standard-JSON
  round-trip before the result enters durable run state. Existing built-in
  HTTP payload limits and connector contracts remain unchanged; see
  `docs/external-connector-result-boundary.md`.

- Bounded immutable Workflow artifact publication and reads to 2 MiB with a
  shared regular-file/no-follow descriptor contract, device/inode identity,
  max-plus-one reads, and growth/replacement checks across control-plane
  execution, SQLite cleanup, and verified backup paths. Workflow DSL shape,
  checksums, and backup/SQLite contracts remain unchanged.

- Bounded the local JSON control-plane `workflows/index.json` to 8 MiB with
  regular-file, no-follow, descriptor identity, and growth/replacement-race
  checks across save, load, and JSON-to-SQLite import. Registry shape and
  SQLite service storage remain unchanged.

- Bounded local JSON run-state serialization and reads to 8 MiB with
  regular-file, no-follow, descriptor identity, and growth/replacement-race
  checks across save, load, listing, and interrupted-run recovery. SQLite
  service storage and the JSON state shape remain unchanged.

- Bounded local `SKILL.md` parse/compile inputs to 2 MiB with regular-file,
  no-follow, descriptor identity, and growth/replacement-race checks while
  preserving the existing parser and source-line mapping contract.

- Bounded local JSON credential-file reads to 2 MiB with regular-file,
  no-follow, descriptor identity, and growth/replacement-race checks. The
  existing local credential shape and service directory-provider contract are
  unchanged.

- Hardened runtime service configuration loading with a fixed 64 KiB bound,
  regular-file and no-symlink checks, descriptor identity binding, and
  growth/replacement-race rejection for `service` and `service-doctor`.

- Added a shared 8 MiB UTF-8 boundary for generic JSON files supplied to the
  local CLI. Reads check the size before opening and after a bounded read to
  catch growth races; invalid operator inputs now return a stable non-zero
  exit without a traceback. Trigger, one-shot schedule, and service-body
  limits remain stricter where their existing contracts require them.

- Bounded local one-shot schedule document reads to a fixed 2 MiB UTF-8
  envelope across save, lookup, listing, compact inventory, and due discovery.
  Oversized or growth-raced documents fail closed before normalization; the
  existing trigger-input and recurring SQLite contracts are unchanged.

- Bounded one-shot schedule discovery now lazily enumerates local schedule
  files. `schedule-run-due --max-items` retains only the requested number of
  earliest `(run_at, schedule.id)` definitions, and `schedules --limit` no
  longer materializes the complete directory path list; complete-list and
  complete due-run compatibility paths are unchanged.

- Bounded remote backup retention-plan directory scanning. The local and
  authenticated remote preflight stops after the first over-budget backup set,
  preserving the fixed `inventory_truncated` contract while preventing an
  arbitrarily large backup parent from causing an unbounded retention scan.

- Added protected remote backup retention planning through
  `POST /api/v1/backup-retention-plan` and the installed
  `service-backup-retention-plan` CLI. The fixed redacted
  `skill2workflow-remote-backup-retention-plan-0.1.0` contract reuses the
  normalized local policy, blocks incomplete inventories, reports aggregate
  eligible/preserved counts and bytes, and never deletes or exposes backup
  names, paths, manifests, or workflow values.

- Added cursor-paged protected remote backup inventory through
  `GET /api/v1/backup-inventory-pages` and the installed
  `service-backup-inventory-page` CLI. The separate redacted 100-item/64 KiB
  contract walks older evidence with an opaque continuation cursor while
  preserving the exact recent-window inventory route.
- Added protected remote backup inventory through
  `GET /api/v1/backup-inventory` and the installed
  `service-backup-inventory` CLI. The optional owner-only backup parent is
  created by service bootstrap; the 100-item/64 KiB response reports only
  redacted integrity, age, layout, and size metadata and never exposes backup
  names, paths, workflow values, or credentials.
- Added a separate cursor-paged recurring-schedule dispatch diagnostics
  surface at `GET /api/v1/recurring-schedule-dispatch-pages` (and its targeted
  schedule route), plus the installed `service-recurring-dispatch-page` CLI.
  The new redacted 100-item/64 KiB contract walks older evidence with an
  opaque SQLite ordering cursor while preserving the exact recent-tail route.
- Added protected remote recurring-schedule patches through
  `PATCH /api/v1/recurring-schedules/{schedule_id}` and the installed
  `service-recurring-schedule-patch` CLI. Operators can update only safe
  workflow/timing fields while the service preserves trigger input and durable
  dispatch progress; stale `next_run_at` intent returns a fixed `409`.
- Added optional compare-and-swap protection to the existing remote recurring
  schedule enable/disable actions. Legacy empty-body callers remain supported;
  protected CLI callers can bind the transition to the last observed
  `next_run_at` and receive a fixed `409` on stale intent.
- Added protected remote recurring-schedule retirement through
  `DELETE /api/v1/recurring-schedules/{schedule_id}` and the installed
  `service-recurring-schedule-delete` CLI. Deletion requires explicit
  confirmation, a disabled schedule, and a `next_run_at` compare-and-swap;
  it retains dispatch history and makes ambiguous retries safe with a durable
  tombstone.
- Added protected remote recurring-schedule updates through
  `PUT /api/v1/recurring-schedules/{schedule_id}` and the installed
  `service-recurring-schedule-update` CLI. The request carries the last
  observed `next_run_at` compare-and-swap token, preserves durable dispatch
  progress, rejects stale edits with a fixed `409`, and never returns trigger
  input.
- Added protected remote recurring-schedule creation through
  `POST /api/v1/recurring-schedules` and the installed
  `service-recurring-schedule-add` CLI. Identical retries are no-ops, changed
  definitions return a fixed conflict, SQLite creation serializes with
  dispatcher claims, and the response never returns trigger input.
- Added the authenticated, read-only `GET /api/v1/audit-events` route and
  `service-audit-events` CLI. The fixed redacted SQLite projection supports
  exact filters and opaque sequence cursors under a 100-item/64 KiB bound,
  and never returns workflow DSL, trigger context, connector metadata,
  credentials, or raw provider errors.
- Added a bounded Production Baseline evidence bundle that runs the approved
  release, state-safety, service, and observability checks with isolated child
  workspaces and a secret-free summary contract. Release preflight can opt in
  with `--production-baseline`.
- Added a bounded real-process service soak and cutover drill. It repeats
  authenticated triggers across SQLite restarts, verifies idempotency replay
  and conflict handling, checks audit integrity/consistency, and runs in the
  operational CI gate without external providers.
- Added a dependency-free fixed-epoch reproducibility proof for release wheels.
  The release path builds twice, requires byte and manifest equality, writes
  value-free `reproducible-build.json` evidence, and repeats the proof in the
  release preflight and CI artifact gate.
- Added a dependency-free SPDX 2.3 release artifact SBOM for qualified wheels.
  Package smoke writes a value-free member inventory bound to the wheel archive
  SHA-256, and a dedicated CI artifact gate verifies the qualification and
  repository secret hygiene.
- Added a dedicated CI recovery and state-safety gate that runs isolated
  backup/restore, migration, retention, cancellation, interrupted-recovery,
  scheduling, and service-Doctor drills on Python 3.14, with matching local
  reproduction commands for contributors and release operators.
- Bounded the source reads for `audit-consistency`: global inspection counts
  durable runs and loads only the newest 256 summaries, while `--run-id` reads
  one run directly; the fixed report contract and diagnostic-only semantics are
  unchanged.
- Added bounded compact local schedule inspection through `schedules --limit`
  and `schedule-dispatches --limit`. The 1-1000 windows omit trigger inputs,
  lease owners, and claim-expiry details while preserving complete-list
  compatibility when the flags are omitted.
- Added bounded local published-workflow inventory through `workflows --limit`.
  The 1-100 redacted window reuses the workflow-inventory contract and omits
  workflow content while preserving complete-list compatibility.
- Bounded workflow artifact diagnostics now retain only the fixed issue window
  while preserving full issue counts and truncation status.
- SQLite workflow artifact diagnostics now stream registry rows and check
  filesystem artifacts by exact reference, avoiding a full registry/path-set
  materialization on long-running production instances.
- SQLite audit-chain verification and legacy-chain rebuilds now stream ordered
  event rows after count-only reads, avoiding full audit-history materialization.
- SQLite backup preflight, creation, and restore validation now stream ordered
  workflow artifact references, avoiding full registry-row materialization.
- Stale recurring-dispatch claim recovery now streams eligible SQLite rows in
  the existing recovery transaction, avoiding full dispatch-ledger
  materialization while preserving `uncertain` and no-automatic-retry semantics.
- Interrupted-run takeover now streams foreign active-execution rows in the
  existing SQLite recovery transaction, avoiding full execution-ledger
  materialization while preserving fencing and no-replay semantics.
- SQLite workflow alias promotion now reads the target directly and streams
  only the selected workflow's registry rows, avoiding unrelated-version
  materialization while preserving CAS and audit atomicity.
- Interrupted-run audit reconciliation now streams interrupted states and
  checks one `(run_id,event_type)` projection at a time, avoiding complete
  run-table and audit-history materialization during startup recovery.
- Live readiness now checks SQLite workflow-registry readability with a count
  query instead of loading every published record; complete list APIs remain
  compatible.
- Stable-alias trigger resolution now performs a direct exact-version lookup
  and scans only the selected workflow's registry rows, avoiding global
  registry materialization while preserving alias and replay semantics.
- Long-running service scheduler passes now claim at most 100 recurring
  dispatches, keeping backlog processing batch-bounded while preserving the
  existing lease and claim-before-execute semantics.
- Long-running service takeover now marks stale recurring claims uncertain in
  fixed 100-row transactions and renews the lease between full batches,
  preserving no-automatic-retry semantics while bounding recovery writes.
- Long-running service interrupted-run takeover now fences foreign executions
  in fixed 100-row transactions and renews the lease between full batches,
  preserving no-replay and audit-reconciliation semantics.
- Added an optional `schedule-run-due --max-items` side-effect batch budget;
  bounded invocations process at most 100 schedule records and leave the rest
  eligible for a later run.
- Added bounded read-only backup expiration planning through
  `backup-retention-plan`. An explicit cutoff and minimum-valid-backup floor
  produce candidates only from a complete inventory; truncation, invalid sets,
  and minimum retention fail closed, and the command never deletes or rewrites.
- Added bounded read-only local backup inventory through `backup-list`, with
  fixed integrity status, creation time, layout, file count, and byte totals;
  it never deletes, uploads, or exposes backup paths or contents.
- Added bounded local run discovery through `runs --limit` and
  `control-runs --limit`. JSON and SQLite retain only the newest 1-1000
  summaries in durable timestamp order while the omitted flag preserves the complete
  list path.
- Added `control-snapshot --max-items` for bounded offline operator exports.
  JSON and SQLite snapshots retain newest collection windows up to 1,000 while
  preserving aggregate totals; live snapshots keep their fixed 100-item bound.
- Added bounded local audit inspection through `audit --limit`. Filters are
  applied in JSON/SQLite storage before retaining the newest matching events,
  with a fixed 1-1000 range and chronological output.
- Added atomic first-use SQLite state-layout marker publication. Concurrent
  starters now observe either no marker or a complete owner-only marker, never
  a partially-written JSON document.
- Added a fixed 1 MiB payload boundary to the built-in HTTP connector. Oversized
  serialized request bodies fail before network I/O; oversized or invalid-UTF-8
  success/error responses fail before partial payloads enter run state.
- Added bounded per-node active execution deadlines through node `timeout_ms`.
  Expiry records fixed `node_timeout` evidence, counts retry backoff inside the
  same node window, pauses while human gates wait, and never follows a
  successor after a safe-point timeout.
- Added protected cursor-paged run discovery at `GET /api/v1/runs` and the
  `service-run-page` CLI. Operators can filter by status/workflow and continue
  through history without loading unbounded run state; the existing `/runs`
  0.1.0 contract remains unchanged.
- Added a bounded global workflow deadline: `policies.workflow_timeout_ms`
  starts at run creation, continues while human gates wait, and records fixed
  `workflow_timeout` failure evidence at executor safe points. The deadline is
  capped at 30 days and does not forcefully abort an in-flight provider call.
- Added a lease-owned SQLite deadline sweeper that atomically expires waiting
  runs after their global deadline, preserves cancellation precedence, never
  runs a successor, and retries missing terminal audit evidence.
- Added bounded connector retry backoff: `retry.backoff_ms` and
  `policies.default_retry.backoff_ms` now provide a fixed, capped delay before
  connector retries, with timeout/cancellation safe points and run-state,
  control-plane audit, and local visual evidence. The default remains zero for
  compatibility.
- Added a dependency-free release artifact manifest for wheels, recording the
  archive and member SHA-256 hashes plus fixed package metadata without source
  paths or workflow values.
- Added an importable, read-only Grafana dashboard starter pack for the fixed service metrics, with a dependency-free JSON/privacy smoke check.
- Added a dependency-free Prometheus alert starter pack for the fixed service metrics, with a value-free repository smoke check.
- Added the installed `service-wait` command for bounded startup and cutover
  readiness polling using the existing unauthenticated probe contract; it
  prints only the final fixed probe payload and preserves stable exit codes.
- Added the label-free `skill2workflow_scheduler_dispatch_inflight` gauge to
  authenticated `/metrics`, exposing an already-admitted recurring dispatch
  during graceful drain without changing the support-bundle 0.1.0 contract.
- Added the authenticated, label-free `skill2workflow_service_inflight_requests`
  gauge to `/metrics`, aligned with the fixed request-admission budget while
  excluding probes and the scrape itself; the versioned support-bundle
  contract remains unchanged.
- Closed the scheduler shutdown window: once `draining` begins, no new
  recurring scheduled trigger is admitted, while an already admitted dispatch
  retains the existing completion/uncertain-outcome semantics.
- Added an atomic shutdown admission boundary: mutating routes now fail closed
  with a bounded retryable response after `draining`, while health, metrics,
  and read-only operator diagnostics remain available.
- Serialized service lifecycle transitions across shutdown callers and the
  serving thread, preventing a concurrent shutdown from overwriting `draining`
  with `ready` and preserving ordered lifecycle events.
- Hardened service lifecycle startup so a shutdown request received during
  scheduler initialization is preserved; the service no longer publishes
  `ready` or enters the request loop after draining begins.
- Hardened the authenticated `/metrics` read surface with the shared zero-body
  request contract: malformed, transfer-encoded, oversized, and non-empty
  scraper bodies are rejected before telemetry rendering.
- Corrected run-audit consistency projections for waiting and interrupted
  runs: lifecycle events are no longer counted twice, so healthy paused or
  recovered runs no longer raise false operator attention.
- Added cross-database operator-action reconciliation for resume and
  cancellation: when durable run state commits before control-plane audit
  evidence, a safe retry repairs only the missing bounded evidence instead of
  re-executing a workflow or gate decision. The same failure-window retry
  contract is documented for recurring schedule enable/disable actions.
- Added production-boundary CI gates for every supported Python matrix entry:
  security isolation, authenticated observability, and two-cycle SQLite service
  restart continuity now run on every push and pull request.
- Added deterministic service teardown: scheduler startup failures now close the
  listener, and scheduler cleanup failures cannot leave the port bound or stop
  the service from reaching the final `stopped` lifecycle state.
- Added lifecycle event-logger isolation: operational collector failures can no
  longer abort service startup, strand scheduler threads, raise from shutdown
  callbacks, or mask final cleanup; lifecycle logging remains best-effort.
- Added a fail-closed service exception boundary: unexpected handler failures
  return a fixed `503 service unavailable` response without exception details,
  while connection aborts and telemetry failures cannot cause a second write or
  leak a traceback through the service response.
- Added exact-length request-body reads: early EOF now returns the fixed
  `request body incomplete` error and cannot be parsed or trigger a workflow.
- Added the bounded `service-probe` deployment gate, with a fixed health and
  readiness contract, stable exit codes, no redirects or proxy use, and no
  server-body disclosure.
- Added a fixed five-second request-body socket deadline to the local webhook
  adapter and authenticated service. Half-open or stalled bodies now receive a
  bounded HTTP `408` response and release their handler slot without triggering
  a workflow or blocking graceful drain.
- Added authenticated remote operational readiness at
  `GET /api/v1/operational-readiness` and the protected
  `service-operational-readiness` CLI, combining fixed lifecycle,
  artifact-consistency, audit-integrity, and offline-backup statuses without
  lifecycle mutation or sensitive-value export.
- Added authenticated remote retention readiness at
  `POST /api/v1/retention-readiness` and the protected
  `service-retention-readiness` CLI, binding the normalized copy-on-write
  policy to a fixed preflight, blocking active leases with null counts, and
  returning aggregate eligibility only after a quiesced read-only inspection.
- Added local `service-token-rotate` for atomic owner-only ingress-token replacement without secret output or service restart.
- Added protected remote Workflow deprecation at
  `POST /api/v1/workflow-deprecations` and the installed
  `service-workflow-deprecate` client, with idempotent SQLite status/alias
  retirement, one audit event, immutable artifact preservation, and a fixed
  redacted response.
- Added authenticated remote Workflow inventory at `GET /api/v1/workflows`
  and the installed `service-workflows` client, with fixed redacted version
  metadata, lifecycle counts, 100-item/64 KiB bounds, and no-write semantics.
- Added atomic lifecycle/runtime audit batches and a bounded `audit-consistency`
  report for missing, duplicate, or unexpected projections between durable run
  state and the control-plane audit store.
- Added authenticated remote `GET /api/v1/audit-consistency` and the protected
  `service-audit-consistency` CLI, reusing the exact redacted report contract
  with a fixed response bound and zero-write/readiness-independent behavior.
- Added targeted remote audit inspection with a safe `/run_id` path and
  `service-audit-consistency --run-id`, avoiding global-window truncation while
  preserving the fixed report and error boundaries.
- Added an authenticated, read-only recurring-schedule inventory at
  `GET /api/v1/recurring-schedules` and the protected
  `service-recurring-schedules` CLI, with fixed bounds and trigger-input
  redaction.
- Added protected, idempotent recurring-schedule enable/disable actions at
  `POST /api/v1/recurring-schedules/{schedule_id}/enable|disable` and the
  `service-schedule-enable`/`service-schedule-disable` CLI commands, with
  dispatcher-safe SQLite serialization, fixed response schema, and bounded
  mutation audit evidence.
- Added bounded, authenticated recurring-schedule dispatch diagnostics at
  `GET /api/v1/recurring-schedule-dispatches` and the targeted schedule route,
  plus the protected `service-recurring-dispatches` CLI, with uncertain-state
  visibility and lease/input redaction.
- Added authenticated remote workflow artifact consistency diagnostics at
  `GET /api/v1/workflow-artifacts` and the protected
  `service-workflow-artifacts` CLI, reusing the fixed value-free report with
  bounded issue and response windows.
- Added authenticated remote backup readiness at `GET /api/v1/backup-readiness`
  and the protected `service-backup-readiness` CLI, reusing a fixed redacted
  report with a 16 KiB bound and active-scheduler-lease blocking semantics.
- Added authenticated remote SQLite audit-chain verification at
  `GET /api/v1/audit-integrity` and the protected `service-audit-integrity` CLI,
  reusing the fixed payload-free integrity result with a 16 KiB bound and no
  repair mutation.
- Added authenticated remote runtime identity at `GET /api/v1/runtime-info` and
  the protected `service-runtime-info` CLI, exposing fixed package,
  compatibility-line, state-layout, lifecycle, readiness, and lease metadata
  with a 16 KiB bound and no configuration disclosure.
- Added the protected `service-trigger` CLI for remote published-workflow
  triggering, requiring a stable idempotency key, reusing shared input/body
  bounds, and validating the compact response before output.
- Added protected `POST /api/v1/workflow-releases` and the
  `service-workflow-publish` CLI, reusing immutable SQLite publication with a
  1 MiB request bound and a fixed path-free checksum response.
- Added protected `POST /api/v1/workflow-promotions` and the
  `service-workflow-promote` CLI, reusing transactional SQLite alias promotion,
  an optional compare-and-swap guard, and a fixed path-free summary response.
- Added authenticated read-only `GET /api/v1/workflow-diffs/...` and the
  `service-workflow-diff` CLI, reusing the value-free structural diff contract
  with a bounded response and no scheduler or state mutation.
- Added a bounded `workflow-artifacts` registry/file consistency report and
  cleanup of newly-created SQLite publication artifacts after known failures.
- Added an authenticated self-hosted runtime service with loopback-safe defaults, health and readiness probes, graceful shutdown, and durable SQLite state.
- Added durable recurring scheduling with explicit missed-run policies, persisted dispatch records, lease takeover, and uncertain-recovery handling.
- Added verified offline backup and restore, explicit copy-on-write state upgrade, and operator-controlled data retention for supported SQLite layouts.
- Added bounded runtime observability through authenticated Prometheus metrics and allowlisted operational NDJSON.
- Added durable cooperative cancellation and interrupted-run recovery with execution tickets, stale-writer fencing, and no automatic replay of unknown external effects.
- Bounded interrupted-run audit reconciliation in the long-running SQLite service to fixed 100-row cursor pages with lease renewal between full pages; direct complete-batch recovery and no-replay semantics remain compatible.
- Run-detail projections now apply their fixed 50-event audit tail at the storage query boundary, avoiding full per-run audit-history loads without changing the redacted response contract.
- SQLite bounded run discovery, cursor paging, snapshots, and global audit consistency now read compact run-summary/event projections instead of parsing complete run state documents; explicit detail and compatibility reads remain unchanged.
- SQLite bounded recurring-schedule inventory now reads a compact schedule-summary projection instead of parsing complete definitions that may contain large trigger inputs; full schedule and dispatch compatibility paths remain unchanged.
- SQLite authenticated run-detail reads now use a compact node-overlay/summary projection and a bounded event tail instead of parsing complete run state documents; JSON and explicit full-state compatibility paths remain unchanged.
- Added a secure service bootstrap and an installed controlled quickstart that reaches a durable human approval gate without a source checkout.
- Added a read-only `service-doctor` command with fixed secret-free diagnostics for configuration, authentication, credential directories, SQLite state, and loopback binding.
- Added descriptor-bound connector credential reads with private-directory and file permissions, no-follow identity checks, a 64 KiB limit, and execution-time atomic rotation.
- Added authenticated live Operator snapshots with a machine-readable schema, consistent collection windows, fixed byte bounds, a safe no-redirect CLI client, zero-write polling, and owner-only atomic output.
- Added a manually reviewed Linux systemd unit generator with non-overwriting output, state-only write access, fixed hardening directives, restart backoff, and SIGTERM-only shutdown.
- Added a Linux CI gate that runs `systemd-analyze verify` against a generated unit without installing or starting a service.
- Added an authenticated human-gate decision endpoint with an exact boolean body, durable success/failure branching, and waiting-only conflict semantics.
- Added protected `service-resume` and `service-cancel` CLI clients that read Bearer tokens from owner-only files and reject unsafe origins, redirects, and unbounded responses.
- Added authenticated redacted run detail at `GET /runs/{run_id}` and the protected `service-show` CLI with a fixed 50-event window and no raw workflow, input, connector, credential, or error payloads.
- Added authenticated redacted run discovery at `GET /runs` and the protected `service-runs` CLI with fixed status counts, a 100-item window, and no payload or credential export.
- Added an authenticated redacted support bundle at `GET /api/v1/support-bundle` and the protected `service-support-bundle` CLI with fixed aggregate observability, a nested run list, and owner-only atomic output.
- Added durable SQLite trigger idempotency: identical keyed retries replay the compact result without a second run, mismatched requests return fixed conflicts, and unresolved outcomes fail closed without storing input values.
- Enforced the existing bounded `policies.default_timeout_ms` runtime boundary at executor safe points, with persisted deadlines, human-gate pause semantics, and fixed timeout failure evidence.
- Added explicit `tool_call.on_fallback` transitions after exhausted connector retries, preserving failed-attempt evidence and promoting fixed fallback audit events.
- Added SQLite `sha256-chain-v1` audit integrity links, compact `audit-verify` verification, legacy-column upgrade, backup rejection for invalid current chains, and retained-copy re-chaining.
- Added a shared 1 MiB canonical UTF-8 trigger-input limit across CLI, webhook, one-shot schedule, and recurring schedule entry paths, with fixed oversize errors and no Workflow DSL compatibility change.
- Added optional bounded declarative `input_schema` contracts for published workflows, with publication validation and pre-idempotency trigger rejection for missing, mistyped, out-of-range, and undeclared input values.
- Added a fixed process-local service admission budget of 16 active business handlers, with a fixed retryable `429` response and probe availability under overload.
- Added stable workflow version promotion aliases with a `promote` CLI command, exact-version precedence, deprecation cleanup, and alias-scoped SQLite idempotency replay across later promotions.
- Added runtime published-artifact integrity verification: reads, promotions, triggers, and executions now compare each artifact with its control-plane checksum and fail closed before side effects when state is missing, malformed, or modified.
- Added reviewable published workflow releases with a bounded `workflow-diff` contract and an optional compare-and-swap precondition for alias promotion.
- Made SQLite workflow alias promotion atomic: the compare-and-swap check, alias mutation, and `workflow_promoted` audit row now commit together, preventing concurrent stale operators from overwriting a newer target.
- Made SQLite workflow publication and deprecation atomic: immutable registry changes and their audit rows commit together, concurrent versions are additive, and same-version matching publication retries are idempotent.
- Added the scoped domestic Feishu task connector and finalized redacted evidence from its controlled paid Pilot.

### Changed

- Advanced the documented maturity to Self-hosted Beta while retaining the single-tenant, one-team deployment boundary.
- Qualified the distributed wheel through an isolated build and install, production CLI coverage, metadata inspection, license verification, and private-artifact exclusion.
- Expanded the supported interpreter evidence to Python 3.9 through 3.14 while keeping runtime code dependency-light.
- Updated the pinned GitHub Actions toolchain to the green Dependabot revisions for checkout 7.0.1 and setup-python 7.0.0.

### Security

- Required authenticated business routes, file-backed ingress secrets, runtime credential-handle resolution, and external TLS termination for network exposure.
- Added a fixed redacted published-artifact integrity failure boundary; the checksum guard detects local artifact tampering but is not a signature or remote-attestation mechanism.
- Added repository security, support, moderation, pull-request, and CI supply-chain policies; GitHub Actions now use fixed reviewed commits, read-only permissions, bounded jobs, and non-persistent checkout credentials.
- Added repository-wide pre-commit hygiene scanning that rejects private paths, runtime state, key material, misplaced binary media, and symbolic links without reading rejected artifacts or echoing suspected secret values.
- Hardened explicit JSON hygiene scans to reject symbolic links, non-regular or unavailable files, invalid UTF-8, invalid JSON, and inputs above 2 MiB with fixed redacted findings instead of tracebacks.
- Hardened the local webhook adapter with the same bounded request-body and strict `Content-Length` contract as the authenticated service boundary.
- Hardened authenticated run-action bodies so malformed, oversized, transfer-encoded, or ambiguous requests return fixed JSON errors instead of terminating the handler.
- Restricted the unauthenticated local webhook adapter to loopback hosts so a local test command cannot be accidentally exposed on a public interface.
- Bound state-layout marker validation to one owner-only regular-file descriptor, rejected path-replacement races, and capped marker input at 16 KiB before decoding.
- Generated systemd units carry no secret values or `Environment=` entries and require a private regular service configuration plus a non-symlink executable.
- Bound ingress-token reads to one owner-only no-follow regular-file descriptor, capped token input at 16 KiB, and made service startup reject unsafe state or credential directory permissions.
- Required directory-backed connector credentials to use `0700` directories and `0600` regular files; symbolic links, replacement races, invalid UTF-8, empty values, and oversized inputs now fail closed without value disclosure.
- Restored the byte-for-byte official Apache License 2.0 text and made wheel qualification reject any modified or truncated license copy.
- Added maintainer-led governance and CODEOWNERS review routing for legal, security, release, schema, and runtime boundaries.

### Compatibility

- Workflow DSL `0.1.0` remains the execution truth source and stays readable by the current runtime.
- Existing unversioned SQLite state requires an explicit verified state upgrade into a new directory before current production commands use it.
- The runtime does not provide exactly-once execution, automatic provider reconciliation, hosted multi-tenancy, built-in TLS, or forceful interruption of an already-sent external request.
- The package remains version `0.1.0` until a separate release change approves and prepares the next version.

## [0.1.0] - 2026-07-03

- Published the first open-source bootstrap release with Skill parsing, Workflow DSL compilation and validation, durable local execution, human-gate pause/resume, connector execution, auditability, LiteGraph visualization, and the initial contributor and compatibility contracts. See the [v0.1.0 release notes](docs/releases/v0.1.0.md).

[Unreleased]: https://github.com/pearjelly/skill2workflow/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/pearjelly/skill2workflow/releases/tag/v0.1.0
