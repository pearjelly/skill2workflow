# Installed Controlled Quickstart

Loop 52 gives an installed `skill2workflow` wheel a complete first-value path
without requiring the source checkout or an external connector. One command
creates a secure service workspace, compiles Workflow DSL, publishes it into
SQLite, starts a run, and stops at a real human gate.

Ordinary steps and text-only verification nodes record progress; they do not
execute the described work or check results. A hard-gate declaration alone
does not pause a run: use a human gate for approval and an explicit connector
for an automated action or check. Completion records workflow progress, not
proof that the described business work was performed.

## Create The Workspace

Choose a new absolute path under an existing trusted parent. Keep the parent
and workspace stable and exclude concurrent modification during initialization
and cleanup. The target must not already exist:

```bash
skill2workflow quickstart \
  --root /srv/skill2workflow/quickstart \
  --host 127.0.0.1 \
  --port 8080 --format text
```

The text handoff prints copyable POSIX-shell commands for redacted run
inspection, a comparison of both gate branches, separate guarded approve and
reject choices, and service checks.
It does not execute any of those commands. Copy them one at a time. Review
the business request through a protected channel and choose one decision
only while the service is stopped. If the gate changes, use the printed
`approval-review` command to obtain fresh evidence.

The handoff quotes paths containing spaces, apostrophes, or shell punctuation.
A resolved workspace path containing terminal controls cannot be shown as a
command: text mode refuses it before creating the workspace. Use an ordinary
path or the JSON argument arrays. If your output encoding cannot represent the
path, use UTF-8 output or a different path before retrying.

Omit `--format text` (or pass `--format json`) for automation or an older build.
The unchanged compact JSON result has `status: "ready_for_review"`, `run_status:
"waiting"`, workflow and run identifiers, and paths to the generated service
configuration, example Skill, Workflow DSL, state, and secret files. It never
contains the generated ingress value. It also includes four secret-free
`operator_commands` argv arrays (`inspect_run`, `approve_run`,
`service_doctor`, and `start_service`) so an installer or wrapper can continue
the journey without reconstructing paths or shell-quoting user input. The
result contract is defined by
[`schemas/quickstart-result-0.1.0.schema.json`](../schemas/quickstart-result-0.1.0.schema.json).

The workspace uses the owner-only layout documented in
[`service-bootstrap.md`](service-bootstrap.md), plus:

```text
example/                 0700
  SKILL.md               0600
  workflow.json          0600
```

Unlike the source-checkout contributor demo, quickstart has no reset or force
mode. It never deliberately overwrites an existing path. Quickstart keeps the
same directory identity from service setup through publication and the first
waiting run. It refuses an observed replacement instead of adopting it as
the new workspace, and rechecks the root before reporting success.

If provisioning fails or is interrupted with Ctrl+C, cleanup is best-effort.
It skips recursive removal when the original directory identity cannot be
verified or the path has already been replaced. Ctrl+C exits with status
`130`; an interruption after setup has completed can still leave a complete
workspace. Keep the trusted parent and root stable: the identity checks and
path operations are not atomic and do not defend against arbitrary concurrent
filesystem changes or abrupt process termination.
A partial or moved workspace can remain with an ingress secret: locate and
protect it, verify ownership before manual removal, and use a new unused root
for another attempt. When cleanup cannot be confirmed, the CLI adds the fixed
warning `workspace cleanup could not be confirmed` without printing the path
or secret. The warning does not identify where a moved workspace went. See
[service bootstrap](service-bootstrap.md) for the same boundary.

## Back Up Before The First Decision

New Quickstart workspaces include an empty scheduler database, so you can back
up the waiting run before the first service start or approval. Initialization
acquires no scheduler lease, creates no schedule or dispatch, and does not
start the service. The service-initialized marker remains false until the
normal service startup completes.

With the service and other writers stopped, choose a new backup destination:

```bash
skill2workflow backup-readiness \
  --state-dir /srv/skill2workflow/quickstart/state --format text

skill2workflow backup \
  --state-dir /srv/skill2workflow/quickstart/state \
  --output-dir /srv/skill2workflow/quickstart/backups/before-first-decision

skill2workflow backup-verify \
  --backup-dir /srv/skill2workflow/quickstart/backups/before-first-decision
```

Require ready preflight and valid verification, not just successful command
launch. These commands do not approve the gate. The backup preserves the run,
its input, waiting event, immutable workflow and audit evidence. It does not
copy credentials or the ingress token; protect those separately. Backups still
contain private business data and need separate access and encryption controls.

For an isolated recovery check, restore to another unused state directory:

```bash
skill2workflow restore --require-clean-run-audit \
  --backup-dir /srv/skill2workflow/quickstart/backups/before-first-decision \
  --state-dir /srv/skill2workflow/quickstart-restored-state
```

Inspect the same run and waiting event on that copy before any separately
reviewed decision or service cutover. Never run both copies as active services
or overwrite the original state. See [backup and restore](backup-restore.md).
This change does not repair existing workspaces or relax incomplete-state
refusals. Do not create an empty database by hand to bypass a failed check.
Dry-run still creates no database, workspace or token, and Quickstart's result
schema and generated decision commands are unchanged.

## Use Your Own Skill

To try a named example directly from the installation, run
`skill2workflow quickstart --example approval-flow --root /tmp/approval-preview --dry-run --format text`.
This preview needs no input file and does not create the root. Use
`skill2workflow example-skill` to list names; the [example guide](examples.md#preview-a-bundled-skill)
identifies which examples require input or source changes. Omit both
`--example` and `--skill` to keep the original controlled quickstart.

To start with a local Skill instead of the bundled example, pass one explicit
path:

```bash
skill2workflow quickstart \
  --root /srv/skill2workflow/customer-review \
  --skill /srv/customer-workflows/review/SKILL.md \
  --host 127.0.0.1 \
  --port 8080
```

Before it creates the workspace, quickstart reads that one local regular file
through the standard bounded, no-symlink Skill boundary and compiles it in
memory. The resulting workflow must be valid and contain a `human_gate`; a
Skill without one is refused and no workspace is created. The accepted bytes
are copied to the new private `example/SKILL.md` and the generated DSL uses
the fixed `SKILL.md` source marker. The supplied source path is not retained
in the generated Workflow DSL or printed in the JSON result.

For supported frontmatter errors, HTTP URL scheme case and unescaped target errors, both normal
and `--dry-run` invocations give a source-free line and correction hint, as
`compile` does. Correct the local Skill and retry with the same unused root;
other invalid declarations still receive the generic refusal.

Quickstart does not add a human gate to an uncontrolled Skill. Author the
approval instruction explicitly, review the generated waiting run, and approve
or reject it through the normal operator command.

A custom Skill's explicit `workflow_version` declaration selects the initial
published/run version; otherwise it remains `0.1.0`. This does not change the
package or DSL schema version. See [versioned Skill iteration](skill-workflow-versions.md)
before preparing subsequent immutable versions. Quickstart still requires a
new workspace; it never upgrades or replaces an existing one.

Quickstart refuses a non-manual connector before the first human gate on the
compiled initial success path. HTTP actions and HTTP assertions before approval
are rejected before initialization. Descriptive preparation steps can precede
the gate, but the runtime does not perform that preparation.
This conservative onboarding check does not change the general executor or
insert a gate into the Skill.

Quickstart also refuses an unconfigured HTTP action before workspace creation,
including during `--dry-run`. A prose step such as “Run a command” can be
inferred as an HTTP tool node without a request; shell commands are not executed.
Replace it with a reviewed [explicit HTTP action](skill-http-actions.md) when
an HTTP request is intended, or revise the Skill to describe the real supported
workflow. A descriptive step alone does not execute the work. This check applies
to new Quickstart workspaces, not to existing published workflows or general
Workflow DSL validation.

On either refusal, look for `Source field:` on stderr. For example, the
sales-follow-up Skill reports `/nodes/4/connector/request` and recorded Skill
line 19. Open that line in the Skill you supplied, declare the intended HTTP
request, and rerun the same command with `--dry-run`. For a tool before
approval, the pointer identifies the tool: place the intended human approval
before it. Quickstart does not move steps for you.

Static request and input-mapping errors also locate the declaration. A DSL
pointer counts nodes and mappings from zero; Skill lines and the parenthetical
node/mapping numbers count from one. Combined-size errors point to the
request as a whole, not to a guessed input value. If no ordered-step line
was recorded, use the DSL pointer. The hint does not print the source filename,
step text, endpoint or supplied input.

## Provide Business Input

For a Skill with a [typed input contract](skill-input-contracts.md), prepare a
non-secret JSON object, for example:

```json
{"record_id":"reviewed-record-001","title":"Example task"}
```

Pass its explicit local path:

```bash
skill2workflow quickstart \
  --root /srv/skill2workflow/customer-review \
  --skill /srv/customer-workflows/review/SKILL.md \
  --input /srv/customer-workflows/review/input.json \
  --host 127.0.0.1 --port 8080
```

For a one-off input, pipe it directly into a preview:

```bash
printf '%s\n' '{"case_id":"demo-001"}' | skill2workflow quickstart \
  --example two-stage-http --root /tmp/two-stage-preview --dry-run --format text --input-stdin
```

Use `--input-stdin` **or** `--input FILE`, not both. The stream must end at
EOF and may contain at most 1 MiB of UTF-8 bytes, including whitespace. An
empty stream is an error; send `{}` for an explicit empty object. Quickstart
does not read from a terminal or consume stdin unless asked. `--input -`
still reads a regular file named `-`.

Input must be a finite JSON object. File input accepts at most 8 MiB of raw
bytes; both sources have the same **1 MiB** canonical UTF-8 input limit.
The compiled `input_schema` is checked before workspace initialization,
ingress-token generation, publication or execution. Missing, wrong-typed,
out-of-range and extra values fail without creating the destination. If input
is omitted, `{}` must still satisfy the declared contract. Correct the input
and rerun against the still-unused root; quickstart never overwrites a root.

Explicit input starts the first run through normal SQLite trigger admission,
with source `quickstart` and the workspace-local key `quickstart-initial`.
The existing private run context retains the values for approval/resume and
input mappings. The input file is not copied into `example/`; its path and
values are not added to the compact result or operator command arrays. The
result schema remains unchanged. When input is omitted and `{}` is valid,
legacy bundled/custom first-run context remains unchanged.

To initialize from a pipe, supply the input again without `--dry-run`.
It is retained in the private run context just like file input. Use only
synthetic values in shell literals; pipe business data from a trusted producer.

Input is durable business data, not a credential store, encryption or redaction
boundary. Use the separate [credential provider](credential-boundary.md) for
authentication. Custom HTTP workflows may need an explicit credential file
when resumed and can cause their declared effects only after approval; the
generated command does not invent that credential setup. Review endpoints,
origins and response retention before approving.

## Preview Before Creating A Workspace

Add `--dry-run` to the same quickstart command to review input readiness without
creating the workspace:

```bash
skill2workflow quickstart \
  --root /srv/skill2workflow/customer-review \
  --skill /srv/customer-workflows/review/SKILL.md \
  --input /srv/customer-workflows/review/input.json --dry-run
```

This compiles the selected Skill, checks its initial human-gate boundary and
the unused absolute root, existing parent, loopback host and port range. It
returns the existing value-free
[`workflow-preflight` report](workflow-preflight.md), not a quickstart result:
`ready: true` exits zero; invalid typed input or missing required mapping sources
returns `ready: false` and exits one. Malformed files, unsafe pre-approval
connectors and invalid workspace locations are refusals with no report.

No workspace, ingress token, publication, run, audit, credential lookup or HTTP
request is created. The report omits input values, request URLs/bodies, local
source/input/destination paths and generated operator commands. Correct the
input and preview again using the same unused root, then remove `--dry-run` to
explicitly initialize. Python callers can pass `dry_run=True`.
Use `--dry-run --format text` for the same report as a terminal summary
starting with `READY` or `BLOCKED`. The exit status and no-write boundary are
the same. The mapping fractions in this basic report count input sources found,
not value checks. Quickstart applies its separate HTTP readiness checks once
the input contract and required sources pass. A blocked preview names a missing
declared field, expected JSON type, or violated rule at a checked JSON Pointer, such as
`Add the required field "/record_id".` or
`Use a whole number at "/items/0/count".` It uses the schema from the exact
Skill read and compilation that produced the report, not a second file read.
If several required fields are missing from the first failing object, the
text preview lists their pointers and expected JSON types together (up to
eight, then a count of the rest). Fix that object and preview again; there
may still be errors elsewhere in the input.
Unknown fields are not repeated; guidance names only their declared parent
object. Missing or unverified path evidence keeps the existing generic hint.
If the input is schema-valid but an HTTP mapping still needs a declared field,
the preview names its input pointer and type, or explains a query type conflict.
If the source is undeclared, use the mapping number to inspect the Skill.
Neither text mode nor its
local rendering context changes the `0.1.0` JSON report, which does not gain a
schema copy. Text omits input values, local paths, and decision commands.

### Initialize only the first run you reviewed

Two different business inputs can both be ready. If the Skill or input can
change between preview and launch, request a checksum in the **same preview**
you review. This example uses an unused directory and never approves the gate:

```bash
skill2workflow quickstart --root /tmp/reviewed-order --example approval-flow \
  --dry-run --format text --show-preview-checksum
```

On `READY`, set `REVIEWED_CHECKSUM` to the 64-character checksum from that output. Keep the same
root, host, port, source and input options; remove the preview-only options:

```bash
skill2workflow quickstart --root /tmp/reviewed-order --example approval-flow \
  --expected-preview-checksum "$REVIEWED_CHECKSUM"
```

A mismatch exits 1
before creating the root, token, publication or run. Review the new preview
before using a new checksum. A match still runs the normal checks and stops
at the human gate. The checksum neither approves a decision nor reserves a
directory, port, credential, endpoint or future runtime outcome.

The check covers the decoded Skill text, compiled DSL, canonical input JSON,
whether input was supplied, resolved workspace path, and requested service
host and port. Reordering input object keys or changing JSON whitespace is
fine; omitting input is different from explicitly passing `{}`. Even a
prose-only Skill edit changes the copy that would be installed. Input values
are not printed. Keep checksums with private review material: a digest is
not encryption and predictable values can be guessed.

For automation use `--dry-run --show-preview-checksum` with the default JSON
format. Its [preview envelope](../schemas/quickstart-preview-0.1.0.schema.json)
contains the ordinary `preflight` report and `preview_checksum` (null when
blocked, exit 1). Plain dry-run output and the successful initialization
result keep their existing schemas. Add `--execution-notes` to a text preview
to see the node behavior and checksum from one compilation.

### Review What Would Actually Run

Add `--execution-notes` to the explicit text preview to review the same compiled
Skill's built-in execution behavior before creating its workspace:

```bash
skill2workflow quickstart \
  --root /srv/skill2workflow/customer-review \
  --skill /srv/customer-workflows/review/SKILL.md \
  --input /srv/customer-workflows/review/input.json \
  --dry-run --format text --execution-notes
```

The readiness summary is followed by static node notes, without repeating a
second plan. They distinguish recorded instructions and text-only verification
from human decision waits, HTTP requests and executable HTTP JSON assertions.
They do not execute nodes or prove provider availability, credentials or a
business outcome. A ready input is not evidence that business work was done.
The notes cover all compiled nodes, not only the path a particular decision
will take. Review metadata before sharing it: workflow and node IDs remain
visible, but instructions, URLs, headers, bodies, input values and credential
handles are not printed as request or instruction content.

This option requires both `--dry-run` and `--format text`; other combinations
are argument errors before reading files or loading the runtime. The command
reads and compiles the Skill only once for corrections and notes together.
The combined UTF-8 output is limited to 64 KiB and fails before printing a
partial summary. Earlier readiness and safety refusals still apply; a blocked
input still exits one even when its notes can be displayed. Default JSON and
ordinary text preview are unchanged. Remove both `--dry-run` and
`--execution-notes` only after review to explicitly initialize the workspace.
There are no decision commands, workspace writes, credential lookups or HTTP
requests in this preview. See [execution notes](workflow-explanation.md#explain-what-actually-runs)
for their static-review boundary.

### Shared Admission And Request Limits

Real initialization now performs the same preflight before bootstrap. Required
mapping sources must be present even without an `input_schema`, or when that
schema permits an object lacking a mapped nested field. JSON Pointer escapes,
array indexes and explicit null retain their existing meaning; optional missing
mappings remain allowed. Refusal uses the fixed error `quickstart input does
not satisfy required connector mappings` without echoing values.

When the input contract and required mapping sources are otherwise ready,
Quickstart checks the declared requests on built-in HTTP actions and HTTP
assertions before preview or initialization. For example, a URL outside the
request's `allowed_origins` or a static header value the HTTP client cannot
send is refused without creating the workspace. The error gives the one-based
node position and what to correct, not the URL, allowlist, headers or local
paths. This is the workflow's request policy, not a check of a running service's
policy. A corrected Skill still returns the same preview report format.

Quickstart also checks every present built-in HTTP or HTTP assertion query
mapping before preview or initialization. Query values must be strings,
numbers or booleans; objects, arrays and null are refused, including present
optional values. The value-free error identifies the one-based Workflow node
and mapping positions.
The node position refers to the compiled DSL's `nodes` array; use the normal
`compile` command to inspect it locally if needed. Use a scalar value or adjust
the mapping, then retry with the same unused root.
Quickstart also checks the final encoded URL against the runtime's 16,384-byte
limit before preview or initialization. Repeated mappings and final query
overwrites follow runtime rules; an oversized URL is refused without showing
input values or creating a workspace.
Body mappings may still carry objects, arrays or null. This Quickstart-only
refusal does not change the general preflight report schema or runtime rules.
Quickstart also refuses a present body mapping when an existing target parent
would not be an object after earlier mappings are applied. It respects mapping
order, escaped pointer tokens, missing optional sources, and the runtime rule
that a null parent can become an object. The value-free error identifies the
one-based Workflow node and mapping positions. This shape check neither builds
the outbound body nor resolves credentials. Quickstart also counts the final
mapped body's UTF-8 JSON bytes against the runtime's 1 MiB limit, stopping once
the limit is exceeded rather than assembling repeated values into a complete
body. This accounts for final overwrites, escaping and UTF-8 byte length; an
oversized body is refused before workspace creation. It is not a guarantee that
the provider will accept the request or that execution will succeed.

The shared readiness bounds are 1,000 nodes, 128 top-level input properties,
2,000 mappings per node, 64 reported issues and a 64 KiB report, in addition to
the Skill/input byte bounds above. This conservative quickstart check is not a
change to general trigger/runtime admission. The request and mapping checks
do not check provider availability, credentials, port availability, filesystem
write access or future workflow success. Quickstart neither reserves the
root nor authorizes an effect; initialization rechecks the location and approval
remains explicit. Review property names and issue paths before sharing reports.

## Inspect And Approve

Copy `run_id` and `state_dir` from the command result.

If the original output was lost, use
[`control-run-page --status waiting`](run-list.md#local-sqlite-run-discovery)
against the workspace's existing `state/` directory to find the run ID
without starting the service. Then review the current run:

The equivalent `operator_commands.inspect_run` array is already present in the
JSON result; the expanded command below is shown for interactive shells.

```bash
skill2workflow control-run <run_id> \
  --state-dir /srv/skill2workflow/quickstart/state \
  --storage sqlite --redacted
```

The generated `inspect_run` argv now includes `--redacted`. This SQLite-only,
read-only view returns the fixed run-detail 0.1.0 contract: compact status,
numbered `events[].sequence`, at most 50 events and 64 KiB of printed output.
It requires existing current state and does not initialize, migrate or import
it. It omits business input, node-result payloads and raw errors. Review the
business request through an appropriately protected channel too; status alone
does not authorize a decision. See [local review boundaries](run-detail.md#local-sqlite-review).

Omit `--redacted` only when you explicitly need the full stored run, including
business input and potentially retained connector results. That legacy output
is not redacted; inspect it in a private environment and protect saved output.
The remote [`service-show`](run-detail.md) view remains redacted as before.

The run is `waiting` at the example human gate. After reviewing the input,
workflow and any intended external effects, choose exactly one decision. To
approve, prefer the generated `approve_run` argv, which now includes the
observed `--expected-waiting-sequence` and `--summary`. It is bound to the initial waiting gate,
not whichever gate might be current when you later paste the command. Written
manually, the equivalent command is:

```bash
skill2workflow resume-published <run_id> \
  --state-dir /srv/skill2workflow/quickstart/state \
  --storage sqlite --summary --expected-waiting-sequence <reviewed_sequence>
```

To reject instead, use the same run and state directory:

```bash
skill2workflow resume-published <run_id> --reject \
  --state-dir /srv/skill2workflow/quickstart/state \
  --storage sqlite --summary --expected-waiting-sequence <reviewed_sequence>
```

Add `--reject` to the generated argv to reject the same observed gate. For a
manual command, replace `<reviewed_sequence>` with the `sequence` of the latest
`human_gate_waiting` event matching `run.current_node` in the redacted review.
It is the one-based position in the complete per-run events array, not its
position within the returned tail, a node number or global audit sequence.
The legacy raw output has no added sequence fields; its complete events array
can still be counted explicitly. Do not reuse the initial command to decide a later gate, even
if the workflow revisits the same node. A stale command exits one with the
fixed `execution ownership was fenced` message; inspect again and make a new
explicit decision rather than automatically removing/replacing the guard.

On success, `--summary` prints only the fixed `schema_version` and run `status`
defined by [resume-summary-0.1.0](../schemas/resume-summary-0.1.0.schema.json).
It omits business input, node results and connector responses. `waiting` may
mean the run reached another gate; inspect and review it before deciding again.
Without `--summary`, the legacy command prints the full run state, which can
include business input and retained results. Protect that output. This option
does not redact stored state, workflow files or error messages. A missing or
failed output after a submitted decision is an unknown outcome. Add
`--outcome-only` to the original generated command, keeping the waiting sequence
and the original `--reject` choice if present. This [read-only lookup](human-approval.md#check-an-uncertain-decision-without-replaying-it)
returns a fixed report without deciding again, even while the service runs.
It does not prove that a connector effect succeeded; inspect protected run and
audit evidence before taking further action.

### Refresh Commands For A Later Gate

When `--summary` returns `waiting`, get fresh commands for the same run:

```bash
skill2workflow approval-review <run_id> \
  --state-dir /srv/skill2workflow/quickstart/state
```

This read-only command prints the current node and observed waiting event,
a redacted inspection command, and copyable POSIX-shell approval and
rejection commands when the evidence matches. It does not decide, run, or
publish a workflow. Review the actual business request through a protected
channel, then choose one command only with the service stopped. If the
service is running, use the [authenticated decision path](human-approval.md#bind-a-decision-to-an-observed-gate).
`service-approval-review` in that guide provides the equivalent handoff for
the running service; do not use the generated local decision commands there.

If the run is not waiting or the matching event is unavailable in the
latest 50 events, the review offers inspection only. Inconsistent SQLite
evidence makes the review unavailable. Neither case is a reason to guess an
ordinal or remove the guard. For tooling or other shells, `--format json`
returns [approval-review-0.1.0](../schemas/approval-review-0.1.0.schema.json)
with exact argument arrays. The report omits input values, connector results,
and credentials; it contains the local state path and workflow identifiers.

### See what this gate can release

```bash
skill2workflow approval-review "$RUN_ID" --state-dir "$STATE_DIR" --show-effects
```

Read **both** branches before choosing: rejection can also lead to a
connector. Each branch lists the possible connector calls, recognized HTTP
methods, maximum attempts **per node visit**, next approvals, and terminal
states. For the bundled `http-operation-retry`, approval lists one POST with
up to two attempts; rejection goes to failure without dispatch. For
`two-stage-http`, the first review stops at the second gate and does not
include that gate's POST. A failure fallback or cycle can change the path;
these are not predictions or totals.

This opt-in local SQLite review reads the waiting run's saved document (up
to 8 MiB) and the compact gate evidence in **one read snapshot**. It checks
run identity, status, current node, event count and selected tail for
agreement. It uses the DSL saved in the run, not an edited Skill, visual
graph, or current publication alias. It opens no provider connection, resolves no
credentials, and does not take a decision lease. Requests, inputs, titles,
headers and raw errors are not printed; authored node/workflow IDs and the
state directory are visible. Review the intended payload and destination
separately. The preview is not an HTTP readiness check or a reservation.

Add `--format json` for the [0.2.0 report](../schemas/approval-review-0.2.0.schema.json).
When no matching wait can be established it offers inspection only:
`effects` is null, never an empty “safe” branch. Unreadable or inconsistent
state, a graph beyond 1,000 nodes / 2,000 edges, or a report over 64 KiB
fails without printing decision commands. If a run advances after the read,
its old ordinal is not retargeted: request fresh commands for the new gate.
With neither preview option, the original compact reader and 0.1.0 report
are unchanged. Service approval review does not read the full run or expose
these local options.

To answer “does this run have the input for those HTTP requests?”, use:

```bash
skill2workflow approval-review "$RUN_ID" --state-dir "$STATE_DIR" --http-request-checks
```

This includes the same branch preview. It checks each reachable HTTP action
or JSON assertion against the input saved with the gate, without asking for
the original input file. Read the result under **Approve** or **Reject**:
one path may be missing a required input even when the other passes. Requests
beyond the next approval are not checked. A pass covers local request
configuration, the workflow's origin restrictions, and input mappings; it
does not verify deployment policy, credentials, connectivity, or provider
behavior. A blocked check is a finding, not an enforced decision guard.

When blocked, look for `Source field:` in the text preview or the refused
decision. For example, `/nodes/2/connector/request/input_mapping/0/from`
identifies the first mapping's source declaration on the third saved node;
it is **not** a path into the submitted payload. A recorded Skill line, when
available, identifies the original step, not necessarily its position in
today's file. For a final URL or body that is too large after combining
mappings, the location is the whole request, not a guessed mapping.

If the mapping is correct but the input is missing, correct the input for a
new run. If the declaration is wrong, correct the source workflow for a new
version. Neither edit changes the waiting run. Check its earlier attempts
and provider evidence before starting a replacement: earlier actions may
already have taken effect.

To **refuse the decision** if a request on the chosen branch fails its
check, append `--require-ready-http-request` to the printed approve or reject
command. Keep its exact `--expected-waiting-sequence` and `--storage sqlite`.
With the service stopped, the command checks the saved run again under the
local scheduler lease. If it finds a problem, the run stays at the gate:
the command does not load credentials, record a decision, or call a connector. A
blocked *other* branch does not prevent the choice. A successful check does
not guarantee delivery or provider success. To look up an uncertain result
without deciding again, add `--outcome-only` to the same command.

In the [opt-in 0.3.0 JSON report](../schemas/approval-review-0.3.0.schema.json),
`http_request_checks` lists each HTTP node once with its ID, status, and a
value-free issue code. An empty list means neither branch reaches HTTP before
the next gate or stop; `null` means there was no confirmed gate to check.
Invalid saved input or a mapping assessment over budget produces an error
instead of a partial list or decision commands. No input or request values
are printed.

After choosing, use the read-only `show --gate-trace` command at the end of
the text preview to [trace that decision](run-detail.md#trace-one-recorded-decision).
It keeps the original waiting sequence even if the run has already advanced;
recorded connector attempts are not proof of provider writes.
If the original terminal output is gone, [list the run's gate visits](run-detail.md#find-gate-visits-by-run-id)
to recover the waiting-event number without opening raw business data.

The decision flag `--expected-waiting-sequence` accepts integers 1 through 1,000,000,000. Omitting it
retains legacy current-gate behavior for existing manual callers. The generated
command arrays have changed, but their keys and quickstart-result schema 0.1.0
are unchanged. The generated guarded SQLite decision requires the shared
scheduler lease and an execution ticket. It refuses another lease holder
before reading credentials or making the decision. Legacy ownerless calls
without the guard still lack concurrent execution ownership. Use these local commands
with the service stopped; after starting a lease-owned service, use the authenticated, guarded
[`service-resume` decision path](human-approval.md#bind-a-decision-to-an-observed-gate).
On lease loss or an unconfirmed result, inspect the run and audit rather than
retrying without the guard. A request already sent to a provider may still
have taken effect.
New generated inspection/approval argv requires a binary that supports these
options; an older binary refuses them. Do not strip redaction, summary or the
guard automatically to make an old binary accept them.

The bundled and custom Skills compiled by quickstart route rejection to their
`on_failure` terminal, so the run ends `failed` without executing later steps.
The command's zero exit status means the decision was processed, not that the
run succeeded. Inspect the returned status and gate decision. Other Workflow
DSL artifacts can define a different `on_failure` path; review it before
deciding. The bundled example completes after approval. Custom workflows depend
on their reviewed input, connector configuration and provider outcomes.

## Start The Service

The same workspace is ready for the long-running service without configuration
edits:

```bash
skill2workflow service-doctor \
  --config /srv/skill2workflow/quickstart/config/service.json --format text

skill2workflow service \
  --config /srv/skill2workflow/quickstart/config/service.json
```

Only start after the pre-start checklist reports `READY`. If a check fails,
the text output suggests what to inspect without exposing paths or secrets.
Correct the problem and rerun the [Service Doctor](service-doctor.md); you do
not need to recreate the workspace or repeat the first approval.

Once the service is running, check it from a separate terminal:

```bash
skill2workflow service-go-live-check \
  --config /srv/skill2workflow/quickstart/config/service.json \
  --configured-instance --format text
```

This [post-start checklist](go-live.md#4-verify-the-running-service) checks
the running workspace without starting another service or triggering a run.
If it is blocked, follow the indicated check before sending traffic.

An authenticated webhook trigger starts another durable run of the generated
workflow version, which again waits for a human decision. Follow
[`service-bootstrap.md`](service-bootstrap.md) for safe local token use and
[`security-boundary.md`](security-boundary.md) before exposing traffic.

## Boundary

The bundled workflow demonstrates compilation, immutable publication, SQLite
state, audit, and approval control. It does not call an external connector,
create a real business side effect, configure TLS, install a supervisor, or
claim that the example is a production business process. Replace the example
Skill only after understanding the authoring, connector, credential, and
runtime-policy contracts.

## Evidence

Run the installed-wheel real-process journey:

```bash
python3 scripts/quickstart_smoke.py \
  --work-dir /tmp/skill2workflow-quickstart-loop52
```

The drill builds and installs the wheel, disables source imports, invokes the
installed bundled and custom-Skill quickstarts, verifies their waiting runs,
resumes the bundled run to completion, starts the generated service unchanged,
submits an authenticated webhook, and proves the second run waits at the same
human gate before graceful shutdown.
It also qualifies typed initial input, invalid-input rejection before workspace
creation, rejection of network-before-approval Skills, and approval to a real
owned loopback HTTP receiver. The same input checks are mandatory in isolated
wheel package qualification; no live SaaS endpoint is contacted.
The full drill requires 22 passing checks, including refusal of unconfigured
actions without a workspace, and a rejected input-aware run
that makes no HTTP request, ready and blocked
read-only previews, corrected input under the same unused root, and real
initialization refusal on a missing required mapping without an input schema.

The drill's wheel-qualification stage retains its 60-second monotonic execution
budget, including process creation and report capture. It runs in a dedicated
POSIX session/process group, captures at most 1 MiB of UTF-8 report bytes, and
discards child stderr by default. On timeout or a Python interruption (such as Ctrl-C)
while the packager leader is unreaped, the supervisor sends SIGKILL only to
that owned group and waits up to
five seconds to reap the direct child. This covers descendants that remain in
the group, not deliberately detached processes, arbitrary process trees,
external force-killing of the supervisor, or a host/container security boundary.
OS scheduling, process creation stalls and cleanup can add wall time; this is
not an absolute wall-clock guarantee.

Safe group supervision requires POSIX process groups (the Linux/macOS path).
If that support is unavailable, the
drill refuses before resetting or creating its work directory. This restriction
belongs to the evidence drill, not the installed `quickstart` command. If
signaling/reaping cannot be confirmed (including a late result after the leader
was reaped), the fixed error includes `cleanup could not be confirmed`; the
drill fails, preserves partial artifacts, and launches no later journey step.
Inspect surviving processes and protect any partial secret files before manual
cleanup or resetting the dedicated work directory for a retry. A timed-out or
late zero exit is not a pass. No checks are skipped and all 22 passing checks
remain required for successful evidence.

### Private Package Failure Diagnostics

For an intermittent wheel-qualification failure, explicitly opt in on the
checkout evidence drill, using a fresh persistent dedicated directory:

```bash
python3 scripts/quickstart_smoke.py \
  --work-dir /tmp/skill2workflow-quickstart-private-review \
  --package-diagnostics
```

This is not an option on the product `skill2workflow quickstart` command. The
default drill still discards package stderr. Opt-in capture holds the same outer
workspace lease and creates a fresh `package-diagnostics/` directory with mode
`0700` and exclusive `0600` files on POSIX. Existing diagnostic paths, including
symlinks, are refused rather than overwritten; `--no-reset` is not an evidence
overwrite bypass. The parent and managed directory must remain stable and
trusted, as described below.

To locate a slow stage, look locally at lines beginning with `package-stage`
in `stderr.log`. For example, `package-stage 12000ms runtime-and-recovery`
means the packager **entered** its runtime/recovery checks 12 seconds after
it started. The time between markers is the elapsed time in the preceding
stage. The last marker before a timeout narrows the search; it does not prove
which individual test failed. No marker is guaranteed if startup fails or
the log is already full. The supervisor's summary determines the outcome,
not the markers. To see the same stages in a standalone qualification, use
`python3 scripts/package_smoke.py --stage-progress --work-dir <fresh-directory>`.
Stage lines go to stderr; the final JSON stays on stdout.

`stderr.log` contains at most 1 MiB of **raw bytes**, possibly non-UTF-8. It is
not redacted: child errors can include commands, local paths, workflow data or
credentials. Do not upload the directory, paste the raw log into an issue, or
treat private file modes as sanitization. Review and redact a minimal excerpt
locally before sharing. No raw log contents or child exception details are
forwarded into the drill's console output, successful evidence or summary.
The opt-in adds no diagnostic path to those outputs; existing managed artifact
paths in the normal successful report remain unchanged.

`summary.json` uses `skill2workflow-quickstart-package-diagnostics-0.1.0` and only
these fixed fields: `schema_version`, `status`, `returncode`, `stderr_bytes`,
`stderr_truncated` and `capture_error`. Status is `passed`, `failed`, `timed_out`,
`interrupted` or `cleanup_unconfirmed`. The return code is present only when the
package runner returns normally; otherwise it is null. Retained byte count is
bounded by the log cap; truncation remains explicit while stderr continues to
drain. On failure or timeout the captured log can be partial. A failed capture
or summary write fails the drill; an earlier cleanup failure or interruption is
never replaced by a success. Inspect a complete, valid summary together with
the command exit status, not a partial file after an external kill.

This summary describes only the package subprocess, not all 22 Quickstart
checks or release readiness. Both streams share the original 60-second package
execution deadline, stdout retains its separate 1 MiB UTF-8 limit, and owned
group cleanup is unchanged. Capture does not retry a failed run or increase a
budget. File operations, final evidence closure and cleanup are not absolute
wall-clock guarantees. A log cannot recover bytes already discarded in an old
run or explain an earlier nonzero exit by itself.

Resetting the outer evidence directory removes its old diagnostics. Choose a
new directory to preserve a failed run; do not reset an active or unreviewed
one. A temporary directory still has its normal lifetime, and capture does not
keep a test harness's deleted workspace alive. These files are private local
investigation material, not published release artifacts.

### Evidence Work Directory Safety

The quickstart drill accepts a new or empty dedicated directory and writes its
private `.skill2workflow-quickstart-smoke` safety marker. A non-empty directory
must already have the matching regular-file marker before reset or reuse;
`--no-reset` does not bypass this admission check. Filesystem roots, the home
directory and its ancestors, the repository and its ancestors/descendants,
target symlinks and invalid/symlink markers are refused before packaging starts.
New/adopted directories are owner-only (`0700`) and markers are `0600` on POSIX.
The runner holds an exclusive nonblocking lease on `.skill2workflow-smoke.lock`
for its whole execution. Another participating runner using that same directory
fails with `smoke work_dir is already in use` before reset or packaging, even
with `--no-reset`. Reset removes owned contents but preserves the directory,
marker and lock inode. The owner-only lock file remains after exit; its presence
does not mean a process is active, and the OS lock is released when its owning
descriptor closes. Do not delete or replace the lock file to force a retry.
The nested package check applies its own distinct marker as documented in
[release qualification](release-artifact-qualification.md#evidence-command).

Older unmarked evidence directories are not automatically adopted or deleted.
Choose a fresh unused path, or inspect and protect the old artifacts before
manual cleanup. Do not add a marker to an unrelated directory to force a retry.
`--no-reset` keeps the outer directory but is not a read-only mode: managed
qualification outputs can still be rebuilt. Keep the target and its trusted
parent stable, with no nonparticipating writer. External artifact consumers
must also hold the same `smoke_workspace_session(..., reset=False)` lease or
be kept separate from resets; simply reading the generated environment does not
acquire a lease. Do not independently reuse an active drill's managed nested
directories. This is local-process coordination on a stable local filesystem,
not distributed/NFS locking, protection against manual lock removal or hostile
path replacement, or host/container isolation. The marker remains an
accidental-reset guard, not an authorization token. These rules also protect the
[contributor demo and authoring-delivery drill](authoring.md#reproduce-the-controlled-local-delivery-path), not ordinary
`skill2workflow quickstart` workspaces or existing Workflow DSL.

Real multi-process locking qualification targets Linux/macOS. The Windows
adapter uses the standard-library nonblocking one-byte range operation; its
dispatch is unit-tested, not a claim of full Windows drill qualification. See
the [Python locking API](https://docs.python.org/3.9/library/msvcrt.html#msvcrt.locking).
