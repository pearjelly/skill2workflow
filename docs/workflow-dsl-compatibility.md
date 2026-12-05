# Workflow DSL Compatibility

CLI storage selection now defaults to SQLite. Existing JSON workspaces remain
compatible with explicit `--storage json` on each command. JSON run files are
not migrated. Selecting SQLite retains the existing one-time JSON registry/audit
import into an empty control store. Python library defaults and DSL artifacts
are unchanged.
SQLite layout upgrades use the separate [state upgrade procedure](upgrade-migration.md);
changing this CLI default does not convert a JSON workspace.

Checkout demo/pilot/smoke Python imports have moved from `skill2workflow.*` to
`scripts.skill2workflow_testing.*`. They are contributor tools, excluded from
the wheel; their `scripts/*.py` entry points are unchanged. This packaging
change does not alter DSL, state or CLI command contracts. The production
tenant-credential check remains available through its existing CLI command.

Known-field shape validation now matches the published 0.1/0.2 JSON Schema
contracts for metadata, node headers, reserved fields, transitions and
connector request metadata. Previously accepted documents with missing titles,
unknown node types or mistyped declared fields are rejected on validation or
publication, rather than causing graph-analysis errors or silently descriptive
execution. Unknown extension properties remain accepted. Already stored
artifacts are not rewritten. The new 0.2 schema was added with decisions.
Runtime validation still owns cross-node references, reachability/DAG checks,
dependent input-contract rules and UTF-8 byte bounds; JSON Schema alone cannot
prove those execution semantics.

Explicit DSL 0.2 Agent tool calls use `connector.kind: agent`, an external
adapter ID, an `agent_instruction` action and mandatory `output_schema`.
Their `requires` node IDs must dominate the Agent and have successful durable
outputs at runtime. Completed schema-valid Agent output is explicitly retained
as business data for later decisions/Agents. Generic external connectors keep
metadata-only retention; changing a DSL kind alone cannot opt one in.
The adapter manifest declares `execution_contract.protocol:
skill2workflow-agent-0.1.0`. No SDK, implicit prose execution or dynamic service
loading is introduced. See [Agent connectors](connectors.md#agent-connector-protocol).

Workflow DSL 0.2.0 adds explicit ordered decisions over trigger input and
persisted outputs. Schema 0.1.0 and its execution behavior remain supported;
Skills without 0.2 declarations keep compiling to 0.1.0. No state upgrade or
automatic artifact rewrite is needed. Decision branches/default replace any
attempt to execute `edges[].condition`; those edge conditions, descriptive
guards and other reserved fields now have separate validator notices. See
[the versioned contract](workflow-dsl-contract.md#decisions-and-data-in-020).
Older runtimes reject the new schema instead of guessing a branch.

Run results/events now carry additive `execution` metadata: descriptive
steps/instructions/text-only verification record progress; connectors and
human gates enforce their configured mechanism. Completion alone is not
proof that described work happened. Node-completion audit events retain this
classification. The closed remote run-detail contract advances to 0.2.0;
the 0.1.0 schema is preserved and clients can still read legacy services.
No workflow artifact, existing result status or transition is rewritten.

Validation now rejects `http` and `http_assert` bindings without an object
`connector.request`, using `connector_request_missing`. Publication rejects
the same invalid drafts. This tightens 0.1.x validation: historical artifacts
with this defect already failed at execution and need correction and a new
version, rather than a state migration. Immutable stored bytes are preserved.

Skill inference now uses English whole words and explicit approval phrases,
plus Chinese approval and verification terms. `human-readable`, `latest`,
`contest`, `confirmation email` and `rerun` no longer invent control nodes.
Only explicit HTTP declarations create tool calls; prose commands remain
descriptive steps. Newly compiled source metadata includes `inferred_type`
and `matched_term`; source-free review notices list each inferred step by
index. These tightened inference rules change drafts on recompilation, not
already published workflows. Illustrative enterprise actions now use explicit
HTTP declarations with reserved example endpoints.

Runtime deadlines keep their existing fields, units, priority and failure
codes. A newly expired connector attempt and its terminal failure are saved
together. Existing workflows need no edits; older partial timeout records
are not rewritten or treated as provider receipts. See the
[timeout boundary](runtime-policy.md#timeout-boundary).

The optional [run event history](run-detail.md#read-earlier-run-events-from-the-service)
uses existing numbered SQLite events without a migration. Ordinary run detail,
Workflow DSL and decision semantics are unchanged. A newer client refuses
ordinary detail from an older service instead of showing the wrong page.
The optional `--explain-stop` profile uses a separate response version. It
reads only existing event metadata; ordinary event pages and local trace JSON
retain their original schemas. No upgrade of saved workflows or runs is needed.

The executor's existing per-segment node-visit limit now saves a final
`run_failed` event and fixed `execution_visit_limit` code at exhaustion.
The limit, transitions, retry behavior, existing error text and DSL are
unchanged. New traces can now identify the actual stop; older markerless
failures are not backfilled. A repeated decision on a failed run with no
usable terminal checkpoint refuses audit repair rather than appending
fresh failure timestamps. See [runtime behavior](runtime-policy.md#node-visit-limit).

Local `show --list-gates` discovers recorded visits from existing JSON and
SQLite state, including repeated visits to one node. It introduces a separate
[gate-history report](run-detail.md#find-gate-visits-by-run-id). Existing
gate traces, approval JSON, service responses, decisions and Workflow DSL
are unchanged; no history is backfilled or migrated.

Local `show --gate-trace WAITING_SEQUENCE` is a new read-only view over
existing JSON or SQLite run events. No DSL, event, audit, or state migration
is needed. Older or inconsistent records that cannot establish a decision
and its attempt evidence are not reconstructed. Existing `show` modes,
approval-review JSON, and service contracts are unchanged. See
[tracing a decision](run-detail.md#trace-one-recorded-decision).

Local `approval-review --show-effects` opts into a 0.2.0 report for one
waiting gate's possible branches. The unflagged compact review and service
review keep their 0.1.0 shapes and do not load the full run. Newly printed
Quickstart text offers the opt-in inspection before the decision; its JSON
command arrays and guarded decision arguments are unchanged. Older CLIs
reject the new flag. No run, published workflow, or DSL migration is needed.
See [local gate effects](quickstart.md#see-what-this-gate-can-release).

Local `approval-review --http-request-checks` opts into a
[0.3.0 report](../schemas/approval-review-0.3.0.schema.json) using the saved
input. Previewing does not change the decision commands. To enforce a check,
add `--require-ready-http-request` to the sequence-guarded SQLite
`resume-published` command. The new flag applies only to the chosen
continuation. Without it, decisions retain their original behavior. Neither
flag changes the service API, stored DSL, events, or database format.
Saved-declaration locations in local and Bundle gate checks are text diagnostics
only; they do not add fields to existing JSON reports or require recompilation.

An optional `retry` in an explicit Skill HTTP action or assertion now compiles
to the existing DSL 0.1.0 `node.retry` object. Existing source compiles as
before: no retries are inferred. An older Skill compiler refuses the new
annotation; compile it with an updated tool before handing its DSL to a
runtime that already supports the connector and node retry policy. No state
or provider idempotency header is introduced. See [declaring a retry](skill-http-actions.md#declare-a-retry).

`resume-published --summary` is an opt-in success-output projection containing
only a fixed schema version and status; unflagged commands still return full
state. Newly generated Quickstart approval argv includes this option and thus
requires an updated CLI. Existing generated argv is not rewritten. Decisions,
guard semantics, stored state and Workflow DSL are unchanged. See
[Quickstart decisions](quickstart.md#inspect-and-approve).

SQLite redacted run review also refuses disagreement between the compact run
summary and run-row identity/status/current node, or between selected event
payloads and their indexed type/node/timestamp. It does not read or verify the
complete run document, and does not authenticate database contents. Valid
responses, raw local output, state/response schemas and Workflow DSL remain
unchanged; unavailable local reviews and service 503 responses stay fixed.

SQLite redacted run review now refuses an inconsistent selected event tail
instead of assigning inferred sequence numbers to missing or malformed rows.
Local review returns its fixed unavailable error and the service returns 503;
the bounded check does not inspect older events outside the selected tail.
Valid event/state layouts, raw local output, response schemas and DSL remain
unchanged. See [run detail](run-detail.md).

`control-run --redacted --storage sqlite` is an opt-in local reader for the
existing run-detail 0.1.0 projection. It requires existing current-layout
databases, opens them read-only without initialization/import, numbers the
50-event tail and refuses printed output above 64 KiB. Raw `control-run`, JSON
storage behavior, remote responses, DSL and stored event fields stay unchanged.
New Quickstart `inspect_run` argv includes the flag; result keys/schema and old
saved outputs are unchanged. Old binaries refuse new argv, without automatic
raw-output downgrade. See [local run review](run-detail.md#local-sqlite-review).

Local `resume-published` now accepts optional `--expected-waiting-sequence` too.
Quickstart's generated `approve_run` argv includes its initial durable waiting
event position, so replaying that command cannot sequentially decide a later
gate. Its result schema, key set, stored events and DSL stay unchanged; direct
legacy calls can still omit the option. Local/ownerless mode keeps its existing
concurrency limits, and existing old quickstart outputs are not rewritten.
See [quickstart decisions](quickstart.md#inspect-and-approve).

Authenticated resume now accepts optional `expected_waiting_sequence`, also
available as `service-resume --expected-waiting-sequence`. It binds an explicit
decision to the existing one-based waiting-event ordinal and conflicts rather
than targeting a changed gate, including a repeated visit to the same node.
Omission keeps the exact legacy body and audit-repair behavior. Strict guarded
retry/current-gate repair semantics are documented in
[human decisions](human-approval.md#bind-a-decision-to-an-observed-gate).
Run-detail summary and events share one SQLite read snapshot; their 0.1.0
schema is unchanged. The current web console requires matching loaded gate
evidence and always forwards its observed sequence through the local proxy;
legacy direct proxy callers may still omit the field. No DSL/state field,
response version, credential authority or provider replay is introduced. Older services
refuse the extra request field, without a client downgrade fallback.

Approval processing now carries the control layer's first waiting snapshot
through executor handoff to the existing SQLite claim comparison. A delayed
request cannot silently retarget a later gate by loading its state again.
Direct executor calls without a supplied snapshot keep their previous behavior;
supplied snapshots are copied and must match the run identity. No HTTP/CLI
field, DSL/state schema or response version changes; the service keeps its
existing conflict response and ownerless concurrency limits. See
[human decisions](human-approval.md).

Multi-gate approval continuations now reuse durable waiting timestamps for
audit recovery, compare the loaded waiting snapshot when claiming SQLite
execution and keep execution IDs invocation-local. This fixes a blocked later
gate, stale-snapshot replay and cross-thread cleanup without changing DSL,
database layout, request fields or report versions. Fenced service decisions
use the existing 409 response. Historical audit rows are not rewritten; JSON
retains its non-concurrent local-evaluation boundary. See
[human decisions](human-approval.md) and
[interruption recovery](interrupted-recovery.md).

**Upgrading a run already waiting at a later gate:** an older writer used the
audit clock instead of the durable gate timestamp for the final `run_waiting`
row. Resume now recognizes the previous decision's complete, ordered audit
batch when only that UTC timestamp differs. It preserves the old rows and
applies the new decision without appending another wait. If the batch is
absent or ends at a matching prefix, an unguarded request repairs the missing
suffix only; review the current gate before sending a new decision. The
observed-gate guard retains its existing semantics. This comparison starts at
the **latest decision**, including when an older writer visited the same node
three or more times. A repeat during active execution now conflicts instead
of appending a `run_running` audit row. A settled decision without a matching
stop event and saved timestamps cannot repair its batch with the wall clock.
No historical rows are changed, including any `run_running` rows an old
service already wrote. Workflow DSL and storage formats are unchanged.

If this recovery finds conflicting evidence while looking for a missing wait
(for example, two old wait rows where one was expected), the service returns
HTTP 409 without changing the run or its decision audit. It does not rescan
history when the entire canonical batch is already present. If the audit was
already flagged for attention before upgrade, inspect it separately; do not
retry a decision to clean it up or edit historical rows. Rehearse the
[two-checkout probe](superpowers/plans/2026-11-27-upstream-compatibility.md)
with the actual writer and candidate: passing DSL validation does not test a
persisted run.

Fresh JSON requests to the service, local Webhook and UI helper/proxy now
require unique field names within each object. Repeated, equal or
escape-equivalent declarations receive the route's existing malformed-request
HTTP 400 before operation admission or proxy forwarding. Legal request value
types, independent scopes, Unicode, request/report versions and Workflow DSL
remain unchanged. This deliberately refuses an ambiguous transport source;
authentication/readiness ordering and ingress audit still apply. No historical
state or published artifact is rewritten, and no already-decoded field can be
recovered. See [trigger admission](triggers.md) and
[human decisions](human-approval.md).

The editor now also refuses repeated object fields in raw JSON document imports,
example/compile replies and HTTP headers/body edits before applying them. Names
are compared after JSON escapes are decoded, without Unicode normalization;
equal repeats are refused too. The active draft and unfinished fields are kept,
and explicit correction is required before download. Unique-key source values,
number-preservation rules, DSL/runtime semantics and exports remain unchanged.
This is not a new schema or a way to recover duplicates already discarded by
a caller's decoder; other specialized response parsers keep their own contracts.

Shared CLI JSON files and incoming Bundle/authoring-set members now refuse
repeated field names within the same object instead of silently keeping the
last value. This includes equal duplicates and equivalent escape spellings,
at any depth. Legal unique-key files keep field order, decoded numeric types,
literal Unicode and valid artifact bytes. The CLI uses a fixed value-free
stderr refusal; Bundle/authoring reports reuse their existing invalid-JSON
codes. This intentionally tightens previously accepted ambiguous source files.
Review and remove the conflicting declaration, or explicitly rebuild an
authoring set from its trusted Skill with the old bytes backed up. No historical
state migration, published-artifact rewrite, Unicode normalization or recovery
of already-decoded duplicate fields is performed. See
[source JSON keys](workflow-dsl-contract.md#unique-object-keys-in-source-json).

The editor's local draft-input route defaults to the unchanged 0.1.0 report.
It uses an explicit `report_version` for the mapping check (0.2.0) or request
configuration check (0.3.0). Unsupported versions are refused, not downgraded.
Test input, check selection and results are never added to DSL or graph exports.
No endpoint call, credential resolution, runtime dispatch, report schema or
new write-back permission is introduced. Older helpers require an update or
the documented CLI check for these opt-in paths.

Local `preflight --input-stdin` changes only the source of test input. For the
same accepted object and options, its report and exit status match `--input FILE`.
It does not reinterpret file paths, change remote requests, or introduce a
DSL or report version. See [the editor-to-CLI handoff](workflow-preflight.md#local-draft-check).

Workflow validation, shared CLI JSON inputs, new artifact encoding and trigger
input copying now refuse nonfinite numbers and strings/keys that cannot encode
as UTF-8. This tightens accidental acceptance of nonstandard `NaN`/infinity and
escaped unpaired surrogates; overflow-decoded numbers such as `1e400` are also
refused. Correct source values explicitly, rather than replacing them with zero
or null automatically. Valid finite artifact bytes, trigger fingerprints,
ordinary decoded numeric types, Unicode and existing byte limits are unchanged.
The existing root `workflow_invalid` code is reused by the Python validator;
CLI decoded-value failures remain stderr refusals before state initialization.
No DSL schema/version changes or historical artifact/state rewrites are made.
This is not exact numeric-lexeme preservation, a receipt-replay guarantee or
general direct-executor context validation. See
[JSON admission](workflow-dsl-contract.md#finite-utf-8-json-admission).

The shared CLI JSON reader now requires regular files and checks the opened
descriptor and observed source identity/size/mtime around a bounded read.
Symlinks to regular files, exact-limit inputs, Unicode and numeric decoding
remain compatible. Pipes/devices/directories that were previously opened are
now explicitly refused; write their JSON to a regular file before invoking
the CLI. Observed replacement or in-place changes require an explicit retry.
The existing 8 MiB limit and successful reports are unchanged. This is not a
file-lock or general I/O-timeout guarantee; see
[CLI JSON files](workflow-dsl-contract.md#cli-json-source-files).

Local publication now admits source bytes and validates DSL before state
initialization across `publish`, `authoring-publish` and `bundle-publish`.
Unreadable, malformed, tampered or invalid sources leave new state absent and
existing state untouched. A missing raw Workflow file now receives the normal
file-read diagnostic rather than `run not found`. Exit codes, successful
reports, verification/DSL rules, publication immutability and final control-plane
revalidation are unchanged. Later publication failures are not a filesystem
transaction; see [local admission](workflow-dsl-contract.md#local-publication-admission).

Declared Workflow metadata now follows its existing schema shapes during
validation, not only after publication or storage begins: id/name/version are
non-empty strings, status is draft/published/deprecated, and a present
description is a string. The default validator reports mainline field errors.
For example, a boolean workflow ID produces one `workflow_field_invalid`
at `["workflow", "id"]`. Clients using older field codes can run
`validate FILE --format json --legacy-diagnostics` to receive
`workflow_metadata_invalid` at the same path. Both profiles enforce the same
admission rules. Publication always uses the default validator.
Legacy documents relying on omitted required fields or implicit conversion
of numbers/containers are now refused. Correct them explicitly, and use a new
immutable version when replacing a published artifact; validation never edits
historical state or published files. Literal strings, extra metadata, valid
publication and report envelopes are unchanged. See
[metadata admission](workflow-dsl-contract.md#workflow-metadata-admission).

Graph identity/reference shape validation now precedes topology indexing.
Malformed node/edge ids, entry values, node types, transition targets and
connector ids receive fixed errors and paths instead of unhashable-key
exceptions or accidental acceptance. Non-empty string ids/endpoints are
already required by the versioned schema. Legacy documents relying on missing,
empty or non-string graph ids must be corrected explicitly; do not coerce ids
without reviewing every reference or overwrite an immutable published version.
Corrected published workflows require a new version. Existing well-shaped
topology diagnostics, literal Unicode identifiers, optional null transitions
and string extension identifiers remain unchanged. No DSL fields, schema
version or runtime dispatch semantics are added. See
[graph field admission](workflow-dsl-contract.md#graph-field-admission).

Local `validate --format json` now reports a decoded non-object root through
the existing validation envelope instead of raising an attribute error. It
uses `schema_version: null`, `workflow_not_object`, path `[]`, and exit status
`1`, without echoing the root value. Object-root reports, text refusals,
malformed-file handling, Workflow DSL validation and runtime behavior are
unchanged. See [the validation contract](workflow-dsl-contract.md).

Local `explain --format text --execution-notes` is an opt-in, static explanation
of recording-only nodes, human waits and connector dispatch. It flags missing
HTTP requests without executing or changing them. Default explanation JSON and
text, Workflow DSL and runtime behavior are unchanged; see
[execution notes](workflow-explanation.md#explain-what-actually-runs).

Local [node pages](workflow-explanation.md#review-a-workflow-too-large-for-the-canvas-or-a-full-plan)
are a separate opt-in review format. Their indices and checksum describe
one exact DSL document. The fields are never written back to the workflow,
and no page limit applies to the executor.

`explain --format text` now shows terminal control and direction-formatting
characters in identifiers as visible escapes. Ordinary Unicode and plain-text
formatting are preserved. This is presentation-only: JSON explanation reports,
source DSL values, validation, execution and service contracts are unchanged.

Local `preflight --skill` and `preflight --example` select a source, not a
new report format. They compile in memory and use the same input checks,
exit status and JSON profiles as checking the compiled DSL. The positional
file remains a Workflow DSL; no source flags are sent to services.
When no authored steps were selected, source preflight text labels the
generated fallback. Opt-in `--require-ordered-steps` with either source
flag refuses that case before any report or input read. It does not infer
authorship from saved DSL, or change existing JSON reports or exit codes
when the option is omitted.

The draft, Bundle, and service preflight `--http-mapping-checks` options emit a separate 0.2.0
readiness report with additional deterministic HTTP mapping checks. It does not
change Workflow DSL or the default 0.1.0 preflight report; ordinary Bundle execution
and basic editor checks still use that contract. Explicit detailed checks have
a bounded mapping-work budget as described in [workflow preflight](workflow-preflight.md).
The 0.2.0 report omits an undeclared input key from error paths; the default
0.1.0 path remains unchanged for compatibility.
Where the CLI has checked the draft itself, detailed text can identify the
failed mapping's DSL field and recorded Skill line. JSON issue paths, report
versions and mapping-work limits are unchanged.

Local draft, verified Bundle, and authenticated service preflight can also opt into
`--http-request-checks`. Its [0.3.0 report](workflow-preflight.md#http-request-check)
adds static built-in HTTP request status without changing Workflow DSL,
execution, the 0.1.0 and 0.2.0 reports, or publication and trigger guards.
The separate `service-trigger --require-ready-http-request` client option
requires a ready 0.3.0 report before submission. The default trigger and
`--require-ready-input` still use their existing contracts.
Local `bundle-run --require-ready-http-request` applies the same 0.3.0
profile before creating state. It does not change the archive, DSL, consent
requirement, successful run output, or admission rule when omitted.

Explicit Skill HTTP actions and assertions now refuse unescaped request
targets that the HTTP transport cannot send. Existing Workflow DSL validation
is unchanged; execution rejects an invalid final target before credential
resolution, using the existing fixed request-metadata error.
Raw tabs before a URL fragment are also rejected before mapping, rather than
silently stripped by the URL parser. A previously accepted workflow relying
on that transformation must explicitly encode its intended URL.

Preflight now applies the existing trigger input canonical-copy and 1 MiB UTF-8
bound before schema/mapping analysis. Over-limit or nonfinite input cannot
produce a ready report; authenticated malformed preflights receive fixed 400
refusals and clients reject invalid input before I/O. Workflow/report schemas,
runtime admission, exports and existing transport/report limits are unchanged.
See [preflight input limits](workflow-preflight.md#local-draft-check).

Trigger input and metadata containing unpaired surrogates now receive fixed
UTF-8 refusals before execution or idempotency admission. These values could
not be safely serialized to the existing UTF-8 state representation; valid
Unicode input and Workflow DSL are unchanged.

One-shot schedule files that cannot be decoded as JSON now receive a fixed
error, including when the JSON decoder's depth or integer limit is reached.
The files are left unchanged; schedule and Workflow DSL formats are unchanged.
One-shot schedule reads and writes now refuse non-regular files, and use
nonblocking open where supported to avoid stalling on a substituted FIFO.
Symlinks to regular files remain accepted; writes still update the existing
inode. The schedule JSON shape and Workflow DSL do not change.

Cross-kind schedule creation now treats an existing one-shot path or recurring
row as a name conflict even when its content is corrupt. A dangling one-shot
symlink also reserves its name. Existing historical collisions remain intact,
and identical recurring-create retries remain idempotent. Local lookups report
an existing one-shot file's error instead of treating it as a missing record.
SQLite-mode local one-shot additions and recurring creation through supported
entry points serialize their checks with the scheduler writer lock. This is not
an atomic filesystem/SQLite transaction and does not cover direct filesystem or
JSON-storage writers.

The local SQLite due runner now attempts to release its own scheduler lease if
stale-claim recovery fails. Ownership checks prevent deleting a successor's
lease. This does not change claim recovery, schedule definitions, or the DSL.

The manual SQLite due runner now renews its lease during long batches and
fails closed on detected lease loss before admitting further triggers. An
in-flight trigger can still have effects and a one-shot schedule may remain
pending after that trigger finishes. No Workflow DSL or schedule schema changes.

The service checks its shutdown admission gate for each claimed recurring
trigger. Claims not admitted during draining become `uncertain` with the fixed
error type `DispatchNotAdmitted`; they are not automatically replayed. An
already admitted trigger can still begin or finish. Schedule and Workflow DSL
schemas are unchanged.

Service recurring-trigger admission also checks lease ownership and the
batch's recovery generation. Detected lease loss, renewal failure or a later
reacquisition no longer admits additional work from the older batch; already
admitted work can still have effects. The DSL and dispatch schemas are unchanged.

SQLite trigger replay now rejects malformed or request-mismatched compact
receipts as unresolved rather than returning them as successful responses.
Receipts emitted since durable idempotency was introduced have the checked
shape; original alias-version replay remains unchanged. This does not prove
receipt authenticity or change Workflow DSL.

An existing matching SQLite trigger claim is now checked before validating the
currently resolved version's input schema. Completed alias retries therefore
retain their original receipt across incompatible schema changes; new keys
still require current input validation before admission. Changed requests and
unresolved or malformed claims remain fail-closed. Alias availability, JSON
storage semantics, the Workflow DSL and response shape are unchanged.

The editor now coordinates asynchronous JSON/example/Skill imports so obsolete
results cannot overwrite newer drafts or edits. Current JSON read/parse errors
use fixed recovery text and retain active-graph validation; document replacement
clears previously staged Skill text. This affects local UI ownership only, not
source formats, DSL, exports, validation semantics, publication or execution.
See [draft import ownership](authoring.md#keep-the-current-draft-during-imports).

An explicit standalone Skill `workflow_version` declaration selects the existing
`workflow.version` field for newly compiled drafts. No declaration retains
`0.1.0`; ordinary metadata is not deployment intent. This bounded source grammar
does not narrow manually authored DSL versions or alter published workflows,
version-pinned runs, schemas, aliases or execution policy. See
[versioned Skill iteration](skill-workflow-versions.md).

Skill compile failures now have opt-in, source-free diagnostic evidence and
fixed CLI/editor recovery wording. The library frontmatter `ValueError` string,
default API refusal and successful compile response stay compatible. Accepted
Skill forms, Workflow DSL, published artifacts and execution authority do not
change. See [compile recovery](skill-input-boundary.md#recover-from-a-compile-refusal).

New Skill compilation isolates top-level identity from nested metadata and
decodes the documented frontmatter string subset. Duplicate keys and unsupported
YAML now fail with a fixed refusal instead of producing ambiguous identity or
text. Parsed IR optional metadata becomes a scoped map; it is not emitted as
Workflow DSL or runtime permission. Existing flat valid Skills and source lines
remain compatible, while formerly misparsed identity/text may change on explicit
recompilation. Review that diff before publication; no stored workflow, alias,
run, DSL schema or execution behavior is rewritten. See
[frontmatter compatibility](skill-input-boundary.md#frontmatter-identity-and-text).

Older CLI builds could treat the header in a UTF-8 BOM-prefixed Skill as
body text and silently compile a fallback workflow ID. Recompilation now
uses the declared name, as the editor does. If you previously published such
a Skill, verify the new workflow ID before publishing or moving any alias;
this fix does not rename or migrate an existing version or run.

The UI static file server admits only the fixed packaged public resources for
GET/HEAD; arbitrary neighboring files and directory listings are not a supported
UI interface. Load custom workflows/snapshots with the existing file picker.
This tightened delivery boundary does not change the Workflow DSL, graph
write-back, local authoring helpers or authenticated service routes. See
[installed UI](installed-ui.md#fixed-static-asset-boundary).

Explicit Skill step declarations (`<!-- skill2workflow: human_gate -->`) affect
newly compiled drafts. They emit the existing `human_gate` node contract and
add no Workflow DSL fields. Unmarked Skill inference and published artifacts
retain their existing behavior. Invalid reserved declarations are rejected
before an output workflow is written; review the newly compiled draft before
publication.

Explicit Skill HTTP action and assertion declarations now require lowercase
`http://` or `https://` URL schemes. Earlier compilers accepted mixed-case
schemes that the runtime would reject. This tightens Skill source acceptance;
it does not rewrite or change validation or execution of existing Workflow DSL.
Opt-in compile diagnostics can report this source error under version `0.3.0`;
the existing `0.1.0` and `0.2.0` diagnostic contracts remain unchanged.

This document defines the compatibility policy for Workflow DSL `0.1.0`.

The editor's workflow-input review is read-only and its fixed local draft
preflight returns the existing `skill2workflow-workflow-preflight-0.1.0` report.
Ephemeral test input is not embedded into Workflow DSL, LiteGraph, downloads or
runtime state. No schema dialect, execution authority, service trigger semantics
or write-back permission is added. Static hosting retains honest helper-
unavailable feedback. See [draft input review](authoring.md#check-draft-input-in-the-editor).

Quickstart accepts optional `--input` and validates finite, bounded business
data against the compiled contract before initialization. Missing required
input and non-manual connectors before its first human gate now fail before
workspace or token creation. Explicit input uses existing SQLite trigger
admission; omitted valid empty input retains legacy first-run context. The
quickstart result schema, Workflow DSL, general executor and other direct-run
semantics are unchanged. See [input-aware quickstart](quickstart.md#provide-business-input).

Quickstart's optional [preview checksum](quickstart.md#initialize-only-the-first-run-you-reviewed)
binds one reviewed initialization. Only `--dry-run --show-preview-checksum`
opts into the new JSON envelope; ordinary dry runs and the result of a matching
initialization retain their existing contracts. It is not a publication
checksum, Bundle digest, runtime change or human approval.

New Quickstart workspaces initialize an empty private scheduler database before
publication, so the existing backup path can preserve their first waiting run
without starting a service or approving it. No scheduler lease or dispatch is
created. The state-layout version, result schema, decision commands, Workflow
DSL and dry-run no-write boundary are unchanged. Existing workspaces are not
repaired; missing-database refusal remains intact. See
[pre-service backup](quickstart.md#back-up-before-the-first-decision).

Quickstart now requires the existing bounded input/mapping preflight to be
ready before bootstrap, including required mapping sources not enforced by an
input schema. Optional `--dry-run` / Python `dry_run=True` returns the existing
workflow-preflight report without creating a workspace or run. Normal quickstart
result and preflight schemas remain unchanged. This stricter onboarding boundary
does not change general trigger or executor semantics; provider/credential health
and query scalar conversion remain execution-time checks. See
[readiness preview](quickstart.md#preview-before-creating-a-workspace).

Explicit [Skill trigger input declarations](skill-input-contracts.md) emit the
existing top-level `input_schema` on newly compiled drafts. Skills without the
declaration and published artifacts keep their prior behavior. Trigger admission
is unchanged; no schema dialect, default injection, coercion, raw-executor context
validation, implicit approval or new write-back field is added.

Service takeover readiness and recurring dispatch now wait for completed
recovery/reconciliation, rather than lease acquisition alone. This strengthens
the existing recovery contract without changing DSL, state layout, or replay
policy.

Explicit Skill `http` declarations emit the existing HTTP binding on newly
compiled drafts. They default `response_mode` to `metadata`; an explicit `full`
retains the existing opt-in response projection. Published DSL, unmarked Skill
inference, request execution, and legacy retention defaults are unchanged.

Skill `http_assert` declarations affect newly compiled drafts and emit the
existing tool-call/connector contract. They do not reinterpret published DSL
or infer endpoints from prose. Compile review includes these executable checks
in `verification_node_count`; its existing fields and version are unchanged.

The DSL is the execution truth source for `skill2workflow`. Visual graphs, editor state, run overlays, and generated artifacts must be converted back into Workflow DSL before execution or publication.

The read-only HTTP assertion inspector presents stored connector configuration
and source-DSL destinations without changing them. It adds no DSL fields,
execution behavior, credential resolution, or write-back permissions.

Quickstart preview and initialization now reject newly compiled Skills with an
unconfigured HTTP tool action, including tool nodes inferred from prose. This
avoids creating a workspace that reaches an action certain to fail for lack of
a request. General Workflow DSL validation, existing published workflows and
execution semantics are unchanged. See [Quickstart](quickstart.md#use-your-own-skill).

Standalone, list-prefixed, and inline HTML comments are no longer inferred as
steps or guidance in newly compiled drafts; unclosed blocks and ambiguous visible
text or declarations after a standalone comment, as well as visible text after
a multiline list or inline comment closing delimiter, are refused. Existing
published Workflow DSL is not modified or recompiled. Review changes when
recompiling a Skill that previously relied on comment contents. See
[Skill input boundary](skill-input-boundary.md#explicit-process-sections).

Parser support for explicit numbered `Workflow` and `Steps` sections changes
only newly compiled drafts that lack a Checklist section. Checklist precedence
and list formats are unchanged, but examples in supported fences no longer become steps or
guidance in newly compiled drafts, including recognized indented and simple
list/blockquote fences. Conservative matching now refuses Skills with an
unclosed or mismatched fence instead of silently excluding later steps. Some
Markdown documents that previously compiled, including valid unclosed fences,
must be corrected before a new draft can be compiled. Published Workflow DSL
artifacts are not recompiled or reinterpreted. The DSL schema and execution
semantics are unchanged. Authors should review newly recognized nodes before
publication, especially inferred tool calls and human gates. Multiple populated
fallback process sections now fail compilation instead of producing a generic
review step. See the [Skill input contract](skill-input-boundary.md#explicit-process-sections).

## Versioning

Current schema version:

```text
0.1.0
```

The schema file lives at:

```text
schemas/workflow.schema.json
```

The schema id is:

```text
https://skill2workflow.dev/schemas/workflow-0.1.0.json
```

## Compatibility Commitments For 0.1.x

`http_assert` is an additional explicit built-in connector for tool-call
nodes. Its bounded JSON response assertions execute on supporting runtimes;
older runtimes reject its unknown connector ID. Existing `http` and inferred
`verification` node behavior is preserved. See [HTTP JSON assertions](http-json-assertions.md).

HTTP response numeric assertions compare exact decimal values with the stored
expectation's canonical JSON number. Earlier matches caused only by binary
rounding or underflow now fail with the existing fixed mismatch result and
follow the declared failure/retry policy. Equal integer, decimal and exponent
forms still match. The response comparator does not rewrite DSL bytes or
published versions, change response bounds or affect the ordinary `http`
connector; no migration is needed.

New Skill compilations also preserve the decimal value of numeric declarations:
integer-valued decimals are converted to exact integers when a float would
round, and other non-round-trippable fractional/underflowing values are refused
before authoring outputs are written. Canonical float values keep their types.
This source boundary covers HTTP actions/assertions and input-schema values;
it does not reinterpret published workflows, plain DSL JSON loading or direct
Python IR values. Existing compile diagnostic versions keep their generic
refusal; the CLI provides a fixed, source-free correction and original line.
Explicit local compile clients may request diagnostic version `0.6.0` for the
additional `number_precision_loss` reason and declaration line. The default
and versions 0.1–0.5, successful compile envelopes and DSL schema are unchanged.
The editor negotiates 0.6.0 only after earlier trusted generic refusals, adding
source-free line/correction guidance without applying the rejected source.
Unsupported helpers retain generic recovery, and every diagnostic shares the
existing compile deadline. No published workflow or DSL migration is required.

Within the `0.1.x` release line:

- `schema_version: "0.1.0"` remains readable.
- Existing top-level fields keep their current meaning.
- Existing node ids, edge endpoints, and transition fields keep their semantics.
- Published workflow artifacts remain immutable after publication.
- Published artifact reads verify the registry checksum before promotion or
  execution; missing, unavailable, malformed, or mismatched artifacts fail
  closed with a fixed redacted error.
- The `workflow-artifacts` control-plane report remains additive and follows
  the bounded `skill2workflow-workflow-artifact-report-0.1.0` schema; it does
  not expose Workflow DSL values or mutate published artifacts.
- Structured validation errors keep the `code`, `message`, `path`, and `severity` keys.
- New metadata may be added through additional properties.
- New node types may be added when schema and validator tests document their contract.
- Readers should ignore unknown additional properties unless they explicitly validate that field.
- Optional `input_schema` contracts are additive. Readers that do not enforce
  them may retain the historical open-object behavior, while current
  publishers and trigger boundaries validate the documented bounded subset.
- The local Workflow Bundle manifest `skill2workflow-workflow-bundle-0.1.0`
  is an additive distribution wrapper around one unchanged `0.1.0` DSL
  artifact. Bundle verification checks the digest and revalidates the DSL;
  bundles do not change execution semantics or publication immutability.
  Local consumers can [require the reviewed archive SHA-256](workflow-bundles.md#hand-off-the-exact-archive-you-reviewed)
  without changing the archive, manifest, DSL, or unpinned command results.
  [DSL export](workflow-bundles.md#open-a-received-bundle-in-the-editor)
  copies the verified member byte for byte; it does not migrate the document.
  [Bundle comparison](workflow-bundles.md#compare-the-exact-deliveries)
  can pin either archive without changing its default report. The optional
  archive-digest report changes neither DSL nor the structural change rules.
  The [remote bundle handoff](workflow-bundles.md#review-and-publish-a-bundle-to-a-service)
  verifies the archive on the client and uses the same DSL-only release endpoints.
  [Bundle explanation](workflow-bundles.md#understand-a-received-bundle-before-running-it)
  returns the same `skill2workflow-workflow-explanation-0.1.0` report as the
  enclosed DSL; it does not introduce a Bundle-specific plan schema.

Workflow version aliases are control-plane registry metadata, not Workflow DSL
fields. They may point a trigger or schedule at one published immutable
artifact, but promotion never mutates the artifact or changes the DSL schema;
an exact version remains a valid and deterministic target.

The `workflow-diff` output and `--expected-current-version` promotion guard are
additive control-plane interfaces. They do not change Workflow DSL `0.1.0` or
the meaning of an existing published version.

When SQLite is the control-plane backend, the promotion guard, alias metadata
update, and promotion audit append commit in one transaction. This hardening
does not change the artifact contract or add fields to Workflow DSL.

The built-in HTTP connector rejects all `3xx` redirects before issuing a
follow-up request. This is an additive runtime safety boundary that prevents
credential-header replay; existing non-redirect response and error contracts
remain unchanged.

The built-in HTTP connector also ignores ambient proxy environment variables
and opens the configured URL directly. This keeps proxy routing out of the
implicit Workflow DSL execution contract; an explicit reviewed connector is
required for proxy-based egress.

Built-in HTTP request metadata has additive fixed bounds: URL length is capped
at 16,384 UTF-8 bytes, methods at 32 ASCII token bytes, and headers at 64
entries/65,536 UTF-8 bytes. Invalid URL, method, or header metadata fails
before network access with the existing connector failure boundary; existing
valid request behavior remains compatible.

The runtime and opt-in 0.3.0 HTTP preflight check the authority after transport
decoding and the header values the HTTP client would actually send. Malformed
decoded hosts and ports, and unencodable static values, use the existing
value-free error before credential lookup. Credential replacements, header
case folding, Latin-1 values, Workflow DSL validation, and stored artifacts
retain their existing contracts; 0.1.0 and 0.2.0 preflight are unchanged.

The opt-in 0.3.0 report also measures static request bodies using the
runtime's exact JSON serialization and existing 1 MiB limit. This does not
restrict Workflow DSL validation or publication. The outbound encoding,
mapped-body handling, and default readiness modes are unchanged.

The same opt-in report includes exact-origin policy results. Local preflight
checks workflow-declared allowed origins, and the authenticated service also
checks its active runtime allowlist. Workflow DSL, deployment configuration,
publication rules, exact-origin matching, and legacy report shapes are unchanged.
The authenticated release preflight also accepts a separate opt-in candidate
report, [release preflight 0.2.0](api-reference.md#remote-workflow-release--http-request-check-before-publication).
It applies the 0.3.0 request check to submitted DSL without publishing and
does not change the default release report or publication rules.
Remote publication can optionally require a reviewed candidate checksum.
The existing artifact checksum, Workflow DSL, unguarded request, and
successful publication receipt are unchanged; a guarded mismatch is rejected
before the candidate is stored.

`connector.request.allowed_origins` is an additive exact-origin egress
allowlist. Workflows that omit it retain legacy destination behavior; when
present, the runtime requires the normalized request origin to match one of
the declared entries before credential resolution or network access.
The 512-byte origin limit applies to the origin, not to the full URL; approved
paths and queries still use the existing 16 KiB full URL limit. A long URL on
an otherwise permitted origin is no longer refused by the origin-size check.

The self-hosted service configuration may additionally define
`runtime.http_allowed_origins` as a service-wide exact-origin upper bound.
This is outside Workflow DSL `0.1.0`, is optional for compatibility, and is
enforced for built-in HTTP execution (including recurring schedules) before
credential resolution or network access. A request must satisfy both lists
when both are present; external connector fixtures remain responsible for
their own provider-specific egress policy.

External connector failure text is also bounded at the executor persistence
boundary: direct connector callers retain the existing immediate result
contract, while failed non-built-in connector results use the fixed
`external connector failed` message in durable run state and retry/audit
events. This is additive runtime protection and does not change Workflow DSL
`0.1.0` fields.

The same durable boundary projects non-built-in connector `output`, `audit`,
input-mapping, and credential summaries to fixed status/presence fields and
bounded identifier lists. Unknown fields and invalid strings are dropped
before persistence; the immediate connector result remains unchanged. This is
also additive runtime protection and does not change Workflow DSL `0.1.0`
fields. Connector manifests may add a bounded, value-free
`audit_contract.durable_metadata` vocabulary for finite string enums, booleans,
and identifier lists; malformed declarations fail before explicit fixture
registration and do not alter the Workflow DSL contract.

Built-in HTTP transport failures use fixed, value-free connector messages:
`http connector request failed` for non-timeout network failures and
`http connector timed out` for timeouts. Request-body serialization failures
use `http connector request.body must be JSON serializable`; underlying URL,
provider-transport, proxy, socket, and exception text is not part of the
durable failure contract. Intentionally retained full response bodies remain
governed by `response_mode`.
Invalid URLs and hostname encoding errors raised by the transport now become
fixed metadata failures; HTTP protocol exceptions become fixed request failures.
Previously these exceptions could escape execution. They now follow the
existing failed-node, retry and failure-transition behavior without adding
Workflow DSL fields. A protocol failure can occur after a remote effect, so
an existing retry policy can repeat that effect.

SQLite publication and deprecation likewise mutate one registry record and its
audit row atomically. Concurrent publication of distinct immutable versions is
additive; a same-version checksum mismatch remains an immutable-version error.

Known SQLite publication failures may remove only a newly-created artifact
while its registry key is absent and its content still matches the attempted
checksum. The report and cleanup do not provide a filesystem transaction or
JSON cross-process coordination guarantee.

The runtime integrity guard is additive control-plane behavior. It does not
change the Workflow DSL schema or canonical checksum algorithm used at
publication. Existing records without a checksum are not executed
unverified; operators must use the documented state-upgrade and backup/restore
paths or publish a new immutable version.

## Breaking Changes

A change is breaking if it:

- Renames or removes an existing top-level DSL field
- Changes the meaning of node ids, edge endpoints, or transition targets
- Makes previously valid `0.1.0` fixtures invalid without a migration path
- Changes structured validation error keys
- Makes published workflow artifacts mutable
- Makes LiteGraph JSON authoritative for execution

Breaking changes require:

- A new schema version
- A migration note
- Updated examples
- Validator tests that cover old and new behavior

## Visual Write-Back

`write-back ORIGINAL GRAPH --check-export SAVED_DSL` optionally checks an
editor export pair. Only this read-only check requires an embedded DSL, a
matching workflow header,
matching visible connector configuration, action text and declared node
timeouts, and consistent links at both ports
with the same branch counts as the DSL. The editor checks port wiring and
branch counts before DSL export; a recoverable disconnected-port draft can
still be saved as Graph JSON. The optional **Reconnect missing ports** action
only fills absent visual references to links confirmed by explicit source
edges and transitions. It does not add link rows or modify DSL nodes or
edges. Ordinary write-back, including
inheritance for omitted legacy fields, and the Workflow DSL format are
unchanged. See the [export check example](authoring.md#browser-graph-export).
Add `--explain-mismatch` to the check for value-free locations and recovery
guidance on stderr. Its verdict, exit status and successful output are the
same as the plain check; the flag is not accepted for ordinary write-back.
The editor can explicitly reconcile a matched visual connector with this
same DSL write-back result. This changes only the graph draft, not the
write-back allowlist, assertion behavior, credential handles used at runtime,
or Workflow DSL schema.

The export check also rejects a graph that shows a concrete retry count or
backoff on a node whose DSL inherits its whole retry policy. Such legacy
fields still have no effect on ordinary write-back or execution. The editor
can download a separate graph copy without them, keeping layout, active
overrides, sparse retry patches and explicit inheritance unchanged.

For node timeouts, retry fields and changed HTTP request timeouts, ordinary
write-back also accepts the editor's exact integer text (for example,
`"1250e-1"` becomes `125`). The 256-character and safe-integer limits on
this additional syntax do not restrict existing DSL integers or the CLI's
previously accepted integer spellings. The optional export-pair check
distinguishes a CLI-only node field such as `"1_0"` from a browser-editable
value. An unchanged legacy HTTP timeout retains its original JSON type.

Visual write-back is allowlisted. The editor may update:

- Node title
- Node description
- Human approval prompt
- Tool-call instruction
- Node active timeout (`timeout_ms`, bounded to `0..86400000` milliseconds)
- Retry max attempts
- Fixed connector retry backoff in the bounded `0..60000` millisecond range
- Built-in HTTP connector request method, URL, exact-origin allowlist, headers, body, response retention mode, and timeout. Body/query input mappings are retained from the source DSL, not edited through graph write-back.

The browser can add the first prompt to an existing `human_approval` action,
or the first instruction to a `tool_call`, `verification` or `agent_instruction`
action. These are existing CLI write-back fields, not new DSL requirements.
An untouched missing field stays absent. An existing second text field stays
independently editable; unknown action kinds gain no new fields.

The editor must not change:

- Workflow node ids
- Edge topology
- Transition targets
- Source metadata
- Guard semantics
- Policy semantics
- Connector id or kind

For an edge whose label is absent or is not `success`, `failure`, or
`fallback`, visualization and write-back use the existing transition target
to select its graph output: fallback first, then failure, then success. This
also defines the visual choice when multiple transitions share a target.
The original edge and label remain unchanged in the Workflow DSL; graph
topology changes are still rejected. Runtime routing is unchanged.
The visual layer also accepts existing failure branches to recovery nodes and
success branches to failure terminals when declared in the DSL. Terminal
nodes still cannot have outgoing edges, and visual edits do not rewrite routes.

Write-back rejects an explicitly declared graph node type or `node_type`
that contradicts the source node's DSL type. Legacy graph nodes that omit
either or both type fields remain accepted by the CLI. This is a graph
write-back safety check, not a change to Workflow DSL or run semantics;
existing graphs with explicit conflicts need their types corrected.
The editor also refuses DSL checks and export when its visual connector
identity differs from the embedded source. CLI write-back retains its existing
compatibility behavior for omitted or null graph connector metadata: it makes
no connector edit and keeps the source binding.
If an HTTP request in the visual graph omits fields present in the source,
the editor requires repair or regeneration before checking or saving DSL;
CLI write-back continues to preserve omitted source request fields.
Unchanged legacy `method`, `url` and `headers` fields retain their JSON types.
A changed graph field must supply a string for method or URL, or an object
for headers. A new null is not the same as an omitted field. Previously some
non-string edits were converted to different text in JavaScript and Python;
replace those edits explicitly. Existing DSL validation and runtime request
checks have not changed: preserving a legacy value does not make it runnable.
An unchanged scalar `connector.request.timeout_ms` is also preserved literally
on CLI write-back and browser DSL export. Only explicit timeout edits are
converted to whole milliseconds; this does not change runtime or DSL validation.

## Connector Runtime Boundary

Workflow DSL `0.1.0` can carry built-in HTTP connector request metadata on
`tool_call` nodes. The current local runtime supports method, URL, headers,
body, per-request timeout metadata, optional bounded body/query `input_mapping`,
optional `response_mode` (`full` or `metadata`), and optional credential handle
metadata as documented in `docs/connectors.md`. Built-in HTTP request and
UTF-8 response bodies are bounded to 1 MiB at execution time; metadata mode
prevents the response projection from retaining raw headers or body, while the
default full mode preserves the legacy result shape.

`retry.max_attempts`, optional fixed `retry.backoff_ms`, and their
`policies.default_retry` counterparts are policy metadata honored by the
current local executor for connector nodes. `backoff_ms` is bounded to
`0..60000` milliseconds and defaults to zero. `policies.default_timeout_ms` is
a bounded active-execution segment budget: zero disables it, human-gate
waiting pauses it, and an expiry fails closed with
`error_code: "execution_timeout"`. A `tool_call` may declare an optional
`on_fallback`
transition; after connector retries are exhausted, the executor records the
failed node and routes to that explicit edge without automatically invoking
another provider. `policies.workflow_timeout_ms` is a separate bounded global
wall-clock deadline: zero disables it, human-gate waiting consumes it, and an
expiry fails closed with `error_code: "workflow_timeout"`. These fields are
preserved by readers, editable through the visual layer where supported, and
documented in `docs/runtime-policy.md`.

Nodes may additionally carry `timeout_ms`, an additive active-execution window
for that node. Zero or omission disables it; human-gate waiting is paused, and
expiry records fixed `error_code: "node_timeout"` evidence without following a
successor. This field is preserved by older readers that ignore unknown
metadata, while current validators reject values outside `0..86400000`.

Workflow DSL examples and fixtures must not store secrets. They may reference credential handles under connector metadata, but resolved credential values must stay in a local provider boundary outside Workflow DSL, LiteGraph fixtures, trigger input, run state, and audit events. Hosted credential storage, secret redaction, IAM, connector marketplaces, and product-specific SaaS connectors are outside the `0.1.x` built-in connector boundary.

The self-hosted SQLite service additionally sweeps elapsed waiting global
deadlines from the active scheduler lease; standalone executors remain
safe-point only. See `docs/recurring-scheduling.md` for the bounded expiry and
audit-reconciliation boundary.

The installed `sqlite-lock-probe` command is an optional synthetic diagnostic,
not a service readiness check or a change to SQLite state, journal mode, the
Workflow DSL, or execution. A clean run is not a production-safety guarantee.
See [Service Doctor](service-doctor.md) for interpretation and limitations.
Its optional `--wal-read` profile has a separate report for cold access and
live cross-process snapshot behavior. It leaves the default probe report,
application connection modes, and Workflow DSL unchanged.

Read-only SQLite audit and backup checks encode filesystem paths as literal
file URIs. Paths containing URI-reserved characters therefore identify the
intended database without changing Workflow DSL or the backup format.
Audit verification now reads its schema, event count, and chain in one SQLite
snapshot; its result shape and existing caller-owned transactions are unchanged.
The local audit-evidence export reads its validated chain and bounded page in
one read-only snapshot, without initializing missing state or sealing legacy
audit rows. Its envelope and redaction contract remain unchanged.

HTTP `connector.request.input_mapping` is a constrained runtime-copy mapping
contract. It reads only `/input/...` paths from durable run context and writes
either `/body/...` paths into the outbound HTTP request body copy or scalar
values into flat `/query/<name>` URL parameters. `connector.request.response_mode`
is an additive `full`/`metadata` retention choice; metadata mode omits raw
response headers and body from the node result after bounded reading. Header
mapping, URL interpolation, expression syntax, credential mapping, and
product-specific connector packages are outside the current compatibility
boundary.

Array source indices retain leading-zero and Unicode decimal-digit behavior.
Out-of-range or digit-like non-decimal tokens are treated as missing in both
preflight and execution, instead of raising an integer conversion exception;
valid Workflow DSL fields and mapping targets are unchanged.
Query mapping UTF-8 encoding errors now follow the normal connector failure
path with fixed text instead of escaping as raw encoding exceptions. Preflight
continues to check source presence, not query encoding.

`input_schema` is a constrained trigger-input contract, not full JSON Schema.
Its root is an object; supported nested types and keywords are documented in
`docs/workflow-dsl-contract.md`. The contract is bounded and rejected at
publication when malformed. Invalid trigger values are rejected before
idempotency claims or execution. Removing or changing an existing contract in
a new immutable workflow version is permitted; changing the meaning of an
already-published version is not.
Numeric contract validation no longer converts exact integers to floating
point before checking their type or bounds. Values within the existing JSON
limits now receive the normal ready or out-of-range verdict instead of a
conversion error. The supported types, field shape, and version are unchanged.

Connector manifests use the minimum contract documented in `docs/connectors.md`. Workflow DSL `connector.id` and `connector.kind` identify the connector a runtime should use, but Workflow DSL remains authoritative over node identity, transitions, guards, policies, and request metadata. The default runtime and long-running service expose only built-in manifests; local `run`, `resume`, and `bundle-run` may load one operator-supplied fixture through the explicit `--connector-fixture` flag for that process only.

Committed Workflow DSL and LiteGraph example fixtures are checked by `python3 scripts/secret_hygiene.py examples/workflows` for obvious secret-like values. See `docs/credential-boundary.md` for allowed placeholder patterns and the local credential-provider boundary.

## Connector Package Compatibility

Workflow DSL `0.1.0` compatibility is separate from connector package
conventions. Workflow DSL stores connector bindings such as `connector.id`,
`connector.kind`, request metadata, response retention mode, credential handles,
retry policy, and bounded body/query input mapping. A connector package supplies
executable code and a connector manifest version outside the Workflow DSL
schema.

Current connector package conventions use:

- Workflow DSL schema version: `0.1.0`
- Connector manifest version: `skill2workflow-connector-0.1.0`
- Connector execution contract version: `skill2workflow-connector-execution-0.1.0`
- Explicit local loader: `load_external_connector(path)`

The explicit loader's source-file safety boundary is documented in
[`external-connector-loading-boundary.md`](external-connector-loading-boundary.md):
regular non-symlink input, a 2 MiB UTF-8 source limit, no-follow descriptor
loading, device/inode identity checks, and replacement/growth detection. This
does not sandbox executable Python or make fixture loading available to the
service or remote trigger paths.

Changing the connector manifest version or execution contract version is not automatically a Workflow DSL breaking change. It becomes a Workflow DSL compatibility issue only if existing `schema_version: "0.1.0"` workflow artifacts can no longer bind to connector ids/kinds, preserve request metadata, validate, publish, or execute through an explicit runtime configuration.

Connector package conventions remain local-first: explicit file loading and registration are supported for examples and smoke tests, while automatic discovery, package installation, connector marketplaces, OAuth, hosted callbacks, queues, and product-specific connector packages remain outside the current compatibility boundary.

## Consumer Guidance

A first node retry override on a tool call is saved as an ordinary Workflow
DSL 0.1.0 `retry` object. A graph writing back to a source with a missing or
null retry policy must explicitly declare that edit; unmarked legacy graph
values are still ignored. Give older consumers the exported DSL rather than
the graph if they need that new override. See [Safe Write-Back](authoring.md#safe-write-back).

The live control UI sends staged workflow and trigger-input JSON from the
original text rather than a browser-number reserialization. Basic browser
checks and full request-size limits still apply; the service retains the
existing numeric validation and execution contracts. Large integer and float
handling therefore follows the service/CLI boundary, not browser rounding.

Browser graph exports explicitly include actual node titles even when LiteGraph
would normally omit a registered default. Pending form edits synchronize before
graph serialization. CLI write-back still requires non-empty titles and rejects
changed identities/topology; no fallback or field-deletion protocol is added.
When another field is edited, an unchanged title retains its original spacing,
and the browser preserves literal line endings in node text rather than
exporting the form's display normalization. New CLI title edits retain the
existing whitespace trimming behavior.
See [browser graph export](authoring.md#browser-graph-export).

Browser graph imports reject prototype and runtime override fields at visual
library assignment boundaries before configuration. Literal JSON keys inside
connector data, source metadata and graph `extra` data remain data and survive
staging and export. This adds no Workflow DSL restriction and does not change
the CLI write-back contract.

The HTTP browser inspector preserves omitted request properties on an unedited
save. Its explicit reset values (`GET`, `{}`, `null`, and timeout `0`) use the
existing DSL contract. Clearing a declared form control does not request field
deletion; CLI partial-graph write-back behavior and allowlists are unchanged.

The HTTP action inspector also exposes the complete visual connector as
read-only JSON. When an imported graph explicitly changes `response_mode` or
`allowed_origins`, browser DSL export applies those fields like CLI write-back;
neither is created merely by inspection. Pending invalid form edits remain
separate from the displayed graph configuration and block export. These fields
affect retention and egress, so review them before saving or publishing.
See [HTTP inspector editing](authoring.md#http-inspector-editing).

The editor's live HTTP request status reflects the current draft, including
existing workflows and incomplete form edits. It checks for a missing or
incomplete HTTP(S) URL; it does not validate a request or contact its endpoint.
Returning to an initially empty URL still restores the warning when other
invalid edits prevent that change from being applied to the graph.
The URL field shows literal line breaks in imported addresses without changing
their stored spelling. A new multiline URL edit is not a valid replacement;
it must be corrected before export. Read-only assertion bindings stay read-only.
The status does not change Workflow DSL, runtime behavior, publication, or
the existing write-back allowlist.

Consumers should:

- Branch on structured validation error `code` and `path`, not message text.
- Treat undocumented fields as experimental.
- Validate Workflow DSL before execution.
- Treat generated LiteGraph JSON as an editor/view format.
- Prefer example workflows under `examples/workflows/` as compatibility fixtures.

## Contributor Guidance

When changing DSL behavior:

- Add or update schema definitions.
- Add structured validator tests before changing behavior.
- Update `docs/workflow-dsl-contract.md`.
- Update example workflows when they represent the supported contract.
- Describe compatibility impact in the PR body.
