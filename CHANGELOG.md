# Changelog

This file records notable user-visible changes. Work remains under
`Unreleased` until maintainers explicitly approve a package version and
release; Roadmap loop completion alone does not publish a new version.

## [Unreleased]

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
