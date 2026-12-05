# Authoring Workflows

This guide describes the current authoring surface for `skill2workflow`.

Workflow DSL remains the execution truth source. The LiteGraph editor is an inspection and editing surface that must round-trip back through Workflow DSL validation before a workflow is published or run.

The installed editor bundles its pinned LiteGraph JavaScript and stylesheet.
Opening it through `skill2workflow ui` therefore needs no CDN access, internet
egress, or browser-time dependency install. The version, MIT license, and
asset SHA-256 records live in `web/vendor/litegraph-0.7.18/` for review.

## Compile an existing Skill with legacy inference

Use `skill2workflow compile SKILL.md --legacy-inference --review` to inspect a
draft built with the original substring rules for unannotated steps. For
example, “human-readable summary” becomes a manual approval and “Run the
pipeline command” becomes an HTTP tool placeholder. Provide a valid HTTP
request before publishing such a placeholder. Explicit annotations retain
their declared behavior. Normal compilation uses the current inference
rules. Published versions and waiting runs use their saved Workflow DSL.

## Compile A Local SKILL.md

Common literal/folded frontmatter descriptions and scoped `metadata` maps are
supported without changing the workflow identity. Review the
[frontmatter string subset](skill-input-boundary.md#frontmatter-identity-and-text)
and newly compiled identity when importing existing Skills; unsupported YAML
is refused rather than flattened or interpreted as workflow instructions.

For an approval → HTTP call → result-check journey without manual binding
edits, see [Skill HTTP action declarations](skill-http-actions.md).
For workflow-level business input validation without editing generated JSON,
use [Skill trigger input declarations](skill-input-contracts.md).

When the editor is served by the installed `skill2workflow ui` command, choose
one local `SKILL.md` and select **Compile SKILL**. The loopback UI process parses
and compiles that one in-memory document into a draft Workflow DSL document,
then loads the result into the normal editor for review and allowlisted edits.

If compilation is refused, the inline message identifies a supported safe reason
and approximate source line when available. An unclosed or mismatched code
fence must be closed with a matching fence and container. Correct the local file, choose it
again and compile explicitly. The active draft and its validation are preserved;
changing the selection or draft discards pending compile results. No source
values or exception text are displayed. See [compile recovery](skill-input-boundary.md#recover-from-a-compile-refusal).

The request is bounded to 2 MiB and decoded from the selected file's bytes as
strict UTF-8. Invalid UTF-8 stops the import rather than replacing bytes with
look-alike characters. It has no filesystem output, does not access the runtime
state directory or a service token, and never executes, publishes, or persists
the result. The generated source reference is the fixed `SKILL.md`, not the
browser's local file path. The editor renders the returned Workflow DSL only
after its normal local validation. Use the CLI `compile` command when you need
a durable JSON artifact in a specified filesystem location.

After a successful compile, the editor shows a source-free **SKILL Compile
Review**: inferred process, human-gate, verification, and hard-gate
declaration counts, plus fixed notices when a checklist, approval node, or
verification node was not inferred. Explicit
[Skill HTTP assertions](http-json-assertions.md#declare-a-check-in-skillmd) count
as verification nodes even though their executable DSL type is `tool_call`.
Ordinary steps and text-only verification nodes record progress; they do not
execute their described work or check results. A hard-gate declaration alone
does not pause a run: use a human gate for approval and an explicit connector
for an automated action or check. This is a conservative review aid, not a
proof of business safety or an execution policy. Review and edit the Workflow
DSL before publication; the summary neither changes the draft nor authorizes a
side effect.

The HTTP connector status in the validation area updates as the draft changes,
including when a URL is cleared or left incomplete. It applies to both
Skill-compiled drafts and imported workflows. Configure an HTTP(S) URL in each
`http` connector request when an HTTP call is intended, or revise the Skill and
compile it again. Inferred shell commands are not executed. This status checks
for a missing or incomplete URL only; it does not validate the request, endpoint
availability, credentials, or execution. The compile counts and inferred notices
remain a snapshot of the original compilation, not later edits.

Selecting an explicit HTTP assertion node opens a read-only criteria panel
above the ordinary fields. It shows the endpoint, typed expected values,
source-DSL success/failure destinations, and expandable connector configuration.
It does not execute the check or resolve credential handles. See
[editor assertion review](http-json-assertions.md#review-in-the-editor).

Numbered steps under an exact `Workflow` or `Steps` heading are also supported
when no Checklist section is recognized. Multiple populated process sections
must be consolidated before compilation. The [Skill input contract](skill-input-boundary.md#explicit-process-sections)
defines precedence, nesting, fences, and source mapping for both CLI and editor
compilation. The legacy `checklist_not_found` notice means no supported ordered
steps were found, not that a heading must literally be named Checklist.

The same review is available to local automation. To write the ordinary DSL
artifact while emitting only the source-free review on standard output:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli compile path/to/SKILL.md \
  -o /tmp/workflow.json --review > /tmp/skill-compile-review.json
```

Without `-o`, `compile --review` intentionally prints an explicit
`{"workflow": ..., "review": ...}` wrapper. Plain `compile` without
`--review` keeps its existing DSL-only output for compatibility.

For the next reviewed release of an edited Skill, declare its version in the
source with `<!-- skill2workflow: workflow_version 0.2.0 -->`. Compile, editor,
export, repair and custom quickstart then agree on the same `workflow.version`.
See [versioned Skill iteration](skill-workflow-versions.md) for two-version
review/publication without manually editing generated JSON. Omitting the
declaration still produces `0.1.0`; publication remains explicit and immutable.

## Keep The Current Draft During Imports

Starting **Load Example**, choosing a JSON file or staging a Skill immediately
retires older pending imports. A late response, file read, parse failure or
embedded-example fallback cannot replace or repaint a newer selection. Editing
node fields (including an uncommitted invalid edit) or connections also retires
pending work; layout changes are checked against the current graph snapshot.
Retry the intended import explicitly after editing. Cancellation is best-effort;
revision/snapshot checks still protect the draft when a fetch cannot be aborted.

A current JSON read/parse failure shows fixed correction/reselection guidance
beside the toolbar without echoing parser text, private values or filenames.
The loaded graph and its separate validation are retained. Choose a corrected
Workflow DSL or LiteGraph JSON file to recover. Loading a document clears a
previously staged Skill; choose the intended Skill again before compiling it.
The existing embedded example remains a fallback only for the current unchanged
example request.

This does not add autosave, an unsaved-change dialog or browser persistence.
A newly requested import may still replace the prior draft intentionally; the
protection is against obsolete asynchronous work. Save the reviewed DSL/graph
through the existing explicit downloads. Execution and publication remain
separate actions.

## Check Draft Input In The Editor

Choose **Check HTTP requests** to review endpoints, origin policy, body size
and input mappings for every HTTP tool node in the draft. A blocked result
identifies the request field to edit. [HTTP request checks](workflow-preflight.md#http-request-checks)

The inspector's **Workflow input** disclosure reviews the whole draft, not the
selected node. A declared contract opens it automatically. It lists field names,
types and required/optional status; **Full input schema** exposes the complete
read-only source contract, including nested constraints. Change the Skill or
source DSL to edit the schema. Without a declaration, the panel explains that
required connector mappings can still need input. A graph without embedded
source DSL cannot be checked.

Use **HTTP Action + Typed Input** in the example selector, or compile your own
Skill. Enter non-secret JSON in **Test input JSON** and choose **Check input**.
Blank input checks `{}` as omitted; supplied input must be a finite object.
The installed `skill2workflow ui` helper runs the existing
[input/mapping preflight](workflow-preflight.md) against the current draft,
including allowlisted node edits. No live service configuration is required.

Blocked results explain missing required fields, expected JSON types, disallowed
enum values, text length and numeric bounds using the existing backend verdict
and declared schema. Input locations are JSON pointers relative to the payload:
`/record_id` means the top-level field, not an extra `input` wrapper; nested
array items include their index, and `~1`/`~0` escape `/`/`~` in field names.
Undeclared fields get a removal hint without repeating their names. Rejected
values and arbitrary backend messages are never displayed. Unknown or
unsupported reason evidence gets a generic schema-review hint; contradictory
reports fail the check. Required mapping issues still identify their source and
node. Correct the JSON and check again. Ready means the input contract and
required mapping sources passed, not that credentials, query conversion,
provider availability or future execution are proven. A check never publishes,
starts or resumes a run, resolves credentials, or sends the workflow's HTTP
request. Static hosting reports that the installed UI helper is needed rather
than claiming validation passed.

Input is ephemeral test data: the editor does not put it in browser local
storage, Save DSL, Save Graph, or server-side files. **Clear input** removes it;
loading or compiling another workflow clears it and the old result. Input and
node edits invalidate readiness, and stale asynchronous responses cannot mark a
changed draft ready. This is not encrypted or secret storage. The check sends
the original JSON number text to the local helper, avoiding browser rounding
before Python validation; it does not echo input values in its result.

The text box accepts at most 1 MiB of UTF-8 input; canonical input also uses the
shared 1 MiB limit. Draft DSL is bounded to 2 MiB, the combined request to
3 MiB + 1 KiB, and the streamed report to 64 KiB. Existing preflight bounds
remain 1,000 nodes, 128 top-level input properties, 2,000 mappings per node and
64 issues. Duplicate keys, nonfinite values and malformed UTF-8/JSON are refused.
Reports may contain workflow/node identities and field paths; review names
before sharing them. No new Workflow DSL or report schema is introduced.

Developer qualification keeps Python-only installation unchanged. Package smoke
requires all eight existing schema-reason reports from the installed helper;
the release-artifact CI job additionally runs `scripts/draft_input_ui_smoke.py
--executable /path/to/installed/skill2workflow --browser-module-tests` with Node
against the actual served module and real installed reports. Node is a
development test tool, not an application runtime dependency.

## Export A Reviewable Local Authoring Set

When an author needs durable review artifacts instead of an in-memory editor
draft, create a fresh destination directory in one command:

```bash
skill2workflow authoring-export path/to/SKILL.md \
  --output-dir /tmp/skill2workflow-authoring-set
```

The command refuses to replace an existing destination and creates the new
directory with owner-only permissions. Its files are also owner-only:

- `workflow.json` — the authoritative compiled Workflow DSL;
- `workflow.litegraph.json` — the derived LiteGraph inspection view;
- `compile-review.json` — the fixed source-free structural compile review;
- `manifest.json` — workflow identity plus byte counts and SHA-256 values.

The original `SKILL.md` is read for compilation but is never copied into this
set. The command does not publish or execute a workflow, resolve credentials,
or access runtime/service state. Review `workflow.json` and validate it before
using a separate publish or run command.

Node source mapping retains the compiled Skill's line and section information,
but the exported file reference is always the fixed `SKILL.md`. The local path
passed to the command is never written into an authoring set or a Bundle
created from it.

Before creating the directory, the compiler-generated Workflow DSL passes the
same conservative secret-hygiene scan used by portable Bundles. Obvious
secret-like values cause a fixed refusal and leave no output directory. This is
not a replacement for secret management or human review; do not put tokens,
customer data, or credentials in a Skill.

Before accepting a set from another local workspace or using it in CI, verify
the exact artifact names, owner-only permission boundary, file digests,
Workflow DSL validity, source-free review consistency, and that the graph is
still derived from that Workflow DSL:

```bash
skill2workflow authoring-verify /tmp/skill2workflow-authoring-set
```

The result is a value-free report with fixed error codes and a nonzero exit
status when verification fails. Hashes detect accidental or untrusted local
modification; they are not an authenticity signature. Protect the directory
and use an authenticated sharing channel when provenance matters.
Verification also rejects a Workflow DSL containing an obvious secret-like
value, including a historical set whose digests were rewritten after a manual
edit.

## Repair A Local Authoring Set

If verification reports a damaged local set and the original `SKILL.md` is
available, rebuild it with an explicit sibling backup:

```bash
skill2workflow authoring-repair path/to/SKILL.md \
  /tmp/skill2workflow-authoring-set \
  --backup-dir /tmp/skill2workflow-authoring-set-before-repair
```

Before replacing anything, run the identical rebuild and verification path in
preflight mode:

```bash
skill2workflow authoring-repair path/to/SKILL.md \
  /tmp/skill2workflow-authoring-set \
  --backup-dir /tmp/skill2workflow-authoring-set-before-repair \
  --dry-run
```

`--dry-run` creates and removes only a private temporary candidate. It leaves
the selected authoring directory and requested backup path unchanged, while
checking the source can produce a fully verified replacement. Its `ready`
result includes only fixed status, prior validity, workflow identity, and
digest; use it to review repair readiness before running the mutating command.

The destination must already be a regular directory and the backup must be a
new directory in the same parent. The command first compiles and completely
verifies a fresh private replacement. Only then does it rename the old set to
the requested backup and place the verified replacement at the original path.
If compilation or replacement preparation fails, the existing set is left
unchanged; if the final replacement rename fails, it attempts to restore the
old set. The compact result reports only whether the prior set was valid, its
fixed verification error codes, and the new workflow identity/digest—never
Skill contents or verification values.

Repair is not an in-place edit, a merge, a provenance signature, or a way to
recover a lost source Skill. Review the preserved backup before deleting it;
publish and execute remain separate explicit actions.

To turn an unchanged, verified authoring set into the existing portable
Workflow Bundle without manually reopening `workflow.json`, use:

```bash
skill2workflow authoring-bundle /tmp/skill2workflow-authoring-set \
  --output /tmp/skill2workflow-authoring-set.s2w
```

This command reads the same descriptor-bound bytes that pass full
`authoring-verify`, then invokes the normal deterministic, secret-checked
Bundle writer. A modified or invalid authoring set cannot produce a Bundle;
the output file is not created. The result is still only a distribution
artifact. Use `bundle-verify` to inspect it and `bundle-publish` separately
when a deliberate immutable publication is appropriate.

## Publish A Verified Local Authoring Set

When the authoring set stays on the same trusted machine as the local control
plane, publish it directly without creating a transport Bundle:

```bash
skill2workflow authoring-publish /tmp/skill2workflow-authoring-set \
  --state-dir /srv/skill2workflow/control \
  --storage sqlite
```

`authoring-publish` reads only the same descriptor-bound Workflow DSL bytes
that pass full authoring-artifact verification, then uses the normal immutable
local publication path. A damaged or altered set is refused before the control
plane is initialized. Repeating an identical publication follows the existing
idempotent publication contract; a different document for the same workflow
version is rejected.

It only publishes. It does not trigger a run, resolve credentials, call a
connector, promote an alias, or approve a human gate. Use the separate
`trigger` or `run-published` command after reviewing the publication result.
Use `authoring-bundle` instead when the set must cross a workstation or review
handoff boundary.

## Preflight And Publish To A Self-Hosted Service

When the verified authoring set is local but the self-hosted control plane runs
behind its authenticated service boundary, preserve the same verified-read
contract for both remote steps:

```bash
skill2workflow authoring-service-release-preflight \
  /tmp/skill2workflow-authoring-set \
  --service-url https://workflow.example.internal \
  --auth-token-file /run/secrets/skill2workflow-ingress-token

skill2workflow authoring-service-release-target-review \
  /tmp/skill2workflow-authoring-set \
  --service-url https://workflow.example.internal \
  --auth-token-file /run/secrets/skill2workflow-ingress-token

skill2workflow authoring-service-publish \
  /tmp/skill2workflow-authoring-set \
  --service-url https://workflow.example.internal \
  --auth-token-file /run/secrets/skill2workflow-ingress-token
```

The first command performs only the existing remote release preflight; it does
not write an artifact or call a connector. The second reviews whether the
current `workflow_id@version` is `new`, safely `idempotent`, or already a
`conflict`, using recognition digests only. The third is the separate explicit
immutable publication action. All three refuse a damaged local set before they
read the token or make a network request. Remote publication still does not
trigger work, resolve credentials, promote an alias, or decide a human gate.
Both review responses are point-in-time advice, not authorization, a lock, or
a reservation on later publication; inspect the explicit publication receipt.

## Reproduce The Controlled Local Delivery Path

To exercise the complete safe handoff from a standard Skill through controlled
runtime completion, run:

```bash
python3 scripts/authoring_delivery_smoke.py \
  --work-dir /tmp/skill2workflow-authoring-delivery
```

The drill creates a private authoring set, deliberately damages it to prove
verification detection, repairs it from the original Skill with an explicit
backup, and then verifies and bundles the recovered set. It publishes the
resulting DSL to an isolated SQLite control plane and proves both human gate
outcomes: one run is explicitly approved to completion and an independent
second run is explicitly rejected to a safe `failed` terminal state. It writes
Bundle, verification, repair, run, audit, and snapshot evidence under the work
directory. It has no network listener, external connector, or credential; it
is a local contract drill rather than a business-workflow or live-provider
validation.

## Validate Before Download

For a draft opened in the installed editor, select **Validate DSL**. The fixed
loopback route validates the assembled Workflow DSL with the same compiler
validator as the CLI. Its bounded response reports only stable issue codes, so
author-entered content and local paths cannot be reflected into the result. An
issue that applies to a node can additionally report only its zero-based node
ordinal; the editor renders that ordinal without accepting a server-provided
node name. **Save DSL** repeats the same check before downloading the artifact.

This is a structural contract check, not business approval, credential
validation, publication, execution, or a guarantee that a workflow's effects
are appropriate. A generic static server can still provide local graph checks,
but it cannot provide this compiler-backed result; use `skill2workflow ui` or
`skill2workflow validate path/to/workflow.json --format json` before release.

This local compile route is intentionally unavailable from a generic static
server such as `python3 -m http.server`; use `skill2workflow ui` for the
interactive compiler path. Do not place credentials, tokens, customer data, or
other secrets in a Skill document.

## Example Gallery

The web editor can load example Workflow DSL files from:

```text
examples/workflows/
```

Current examples:

- `approval-flow.workflow.json`: approval-oriented flow with a manual human gate
- `sales-follow-up.workflow.json`: sales follow-up with account-owner approval and CRM update boundary
- `customer-service-escalation.workflow.json`: support escalation with SLA check, lead approval, and handoff audit
- `risk-review.workflow.json`: risk decisioning with policy check, analyst approval, and disposition audit
- `operations-analysis.workflow.json`: operating metrics analysis with owner confirmation and action tracking
- `http-connector.workflow.json`: authoring example with manual approval followed by an HTTP connector request and input mapping

See `docs/examples.md` for scenario notes and inspection commands.

Regenerate a LiteGraph fixture from a Workflow DSL file:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli visualize examples/workflows/http-connector.workflow.json -o examples/workflows/http-connector.litegraph.json
```

## Run Overlay Inspection

The editor can also inspect read-only execution evidence when a run-state file is supplied:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli visualize examples/workflows/approval-flow.workflow.json --run-state /tmp/skill2workflow-state/runs/<run_id>.json -o /tmp/approval-flow-overlay.litegraph.json
```

Overlay data is attached under `properties.run_overlay` for each LiteGraph node and summarized under `extra.run_overlay`. It is derived from run state and, when available through control snapshots, promoted audit events. It can include status, current-node marker, event count, latest event type, connector id/kind/status, attempts, retry/recovery flags, compact trigger metadata, and audit event counts.

Overlay data is view state only:

- It is not part of Workflow DSL.
- It is not written back by `write-back`.
- It must not contain raw connector output, resolved credentials, authorization headers, raw webhook bodies, or full trigger input values.

For control-plane inspection, export a snapshot and open the Nodes tab in `web/control.html`:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli control-snapshot --state-dir /tmp/skill2workflow-control -o /tmp/skill2workflow-control-snapshot.json
python3 -m http.server 4173
```

Wheel users can serve the packaged editor and inspector with
`skill2workflow ui --port 4173`; see [`installed-ui.md`](installed-ui.md).

## Safe Write-Back

`write-back` preserves topology and execution identity:

- Node ids are not changed.
- Edges and transition targets are not changed.
- Source metadata, guards, policies, and connector identity are not changed.
- Connector `id` and `kind` are not changed by visual edits.
- Run overlay fields are ignored.

Allowlisted fields:

- Node `title`
- Node `description`
- `action.prompt` for `human_approval`
- `action.instruction` for instruction-like actions
- `retry.max_attempts`
- `retry.backoff_ms` (0..60000 milliseconds)
- HTTP `connector.request.method`
- HTTP `connector.request.url`
- HTTP `connector.request.headers`
- HTTP `connector.request.body`
- HTTP `connector.request.response_mode` (`full` or `metadata`)
- HTTP `connector.request.timeout_ms`
- Node active timeout `timeout_ms` (0..86400000 milliseconds)

Unsupported visual edits should be rejected or ignored rather than silently changing execution semantics.

### Browser Graph Export

`Save Graph` writes every live node title explicitly, including titles equal to
the node type's default (such as Start, Failure, and End). It synchronizes the
selected parameter form before serializing, so node timeout and retry-backoff
edits appear in both graph properties and the embedded source DSL. A successful
download shows `Graph saved`; invalid form input blocks the download.

Use the downloaded graph with its original Workflow DSL, then validate the
edited result before publishing or running it:

```bash
skill2workflow write-back original.workflow.json downloaded.litegraph.json -o edited.workflow.json
skill2workflow validate edited.workflow.json --format json
```

Graph-only editing also synchronizes parameter controls,
but does not invent an embedded source DSL. This does not repair blank titles,
accept changed identities/topology, or add new editable execution fields.
The pinned third-party LiteGraph assets are unchanged.

### HTTP Inspector Editing

Selecting an HTTP node and saving without edits preserves its request exactly,
including omitted method, headers, body, and timeout fields. Blank controls mean
not declared; placeholders show runtime defaults but do not insert them. Only
changed controls are applied. Invalid JSON, method or timeout edits and missing
HTTP(S) URLs are rejected before changing the HTTP request. Reverting all
controls to their selected values restores the original request, including
property absence.

To reset a previously declared value, enter `GET` for method, `{}` for literal
headers, `null` for no body, or `0` for the default timeout. Clearing a declared
control is not a field-deletion command. Explicit JSON `null`, `false`, `0`,
empty strings, arrays, and objects remain typed values. `null` supplies no
literal body; existing body input mappings can still build one at execution.
Credential handles, input mappings, response retention, origin policies,
and other fields not exposed by the form remain unchanged. The generic HTTP
editor does not edit the read-only HTTP assertion binding.

These are browser editing rules, not a new DSL or CLI write-back deletion
protocol. Continue validating saved DSL before publishing or running it.

## Adding Node Types

When adding a node type:

1. Update `schemas/workflow.schema.json`.
2. Update `compile_ir_to_workflow()` if the parser/compiler can emit the node type.
3. Update `validate_workflow_structured()` with node-specific requirements.
4. Update `workflow_to_litegraph()` and `web/app.js` so the editor can render and inspect it.
5. Add tests before behavior changes.
6. Add or update an example workflow if the node type is user-facing.

## Adding Compiler Rules

For an author-declared approval, append `<!-- skill2workflow: human_gate -->`
to the selected Skill step. This supports Chinese and other titles without
approval keywords. See [explicit approvals](skill-input-boundary.md#explicit-human-approval)
for placement, rejection rules, and the durable decision behavior.

Compiler rules should stay conservative:

- Prefer explicit Skill IR signals over broad keyword matching.
- Preserve source mapping in `metadata.source`.
- Generate failure transitions for non-terminal executable nodes.
- Keep generated workflows valid under `validate_workflow_structured()`.
- Avoid adding runtime dependencies unless the rule directly supports a spec-backed capability.

Useful test targets:

```bash
PYTHONPATH=src python3 -m unittest tests.test_compiler tests.test_dsl_contract tests.test_visualizer -v
```
