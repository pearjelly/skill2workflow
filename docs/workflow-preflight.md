# Workflow trigger preflight

Trigger preflight answers whether a JSON object satisfies a workflow's
published input contract and whether HTTP request mappings have all required
source fields. Select the HTTP request profile to also check static request
configuration and evaluate mappings against the supplied input. It is an admission check, not a dry-run: it never starts a run,
calls a connector, resolves a credential, writes state, or includes input
values in its result.

The default result is `skill2workflow-workflow-preflight-0.1.0`, documented by
[`schemas/workflow-preflight-0.1.0.schema.json`](reference.md#standalone-json-schemas "workflow-preflight-0.1.0.schema.json").

## Check a Skill before saving a workflow

You can check the Skill you are editing directly. To see a real missing
request without a checkout or a workspace, try:

```bash
skill2workflow preflight --example sales-follow-up --http-request-checks --format text
```

Expect `BLOCKED` (exit 1). The CRM step is a placeholder: its text describes
an update but supplies no HTTP request. The report identifies the ordered
step at recorded Skill line 19 and the corresponding field in the compiled
DSL. It does not execute the command described by the step.
To see why that step became an HTTP action, run
`skill2workflow explain --example sales-follow-up --format text --execution-notes`.
Its [source explanation](workflow-explanation.md#review-a-skill-before-saving-a-workflow)
distinguishes an annotation from a type inferred from text.

In a new directory, copy the example with
`skill2workflow example-skill sales-follow-up > SKILL.md`. For an offline
exercise, append this annotation to the end of the CRM update step:

```markdown
<!-- skill2workflow: http {"request":{"method":"POST","url":"https://example.invalid/follow-ups"}} -->
```

Now check **your copy**, not the unchanged bundled example:

```bash
skill2workflow preflight --skill SKILL.md --http-request-checks --format text
```

Expect `READY` (exit 0) with one configured request. No request was sent;
the reserved address illustrates a declaration, not a real CRM integration.
Choose a reviewed endpoint, method, input and credential contract before
running a workflow. For a more complete annotation, print
`skill2workflow example-skill http-action-flow`.

Choose exactly one source: a positional Workflow DSL JSON file, `--skill`,
or `--example`. The latter two compile the current Skill in memory each
time. All three accept the same input and report options; JSON matches
compiling that source and checking its DSL. Without `--http-request-checks`,
the default report does **not** check for missing endpoints. To check a
browser edit, pass the **Save DSL** file as the positional operand; selecting
the original Skill again does not include unsaved or exported browser edits.
Preflight does not enforce quickstart's requirement that a human gate precede
the first non-manual connector.

`READY` can also describe a generated fallback with **no authored steps**.
When checking Skill source, the text report identifies that case directly
under the verdict. To require real list items before checking the input and
HTTP requests, use:

```bash
skill2workflow preflight --skill SKILL.md --require-ordered-steps --http-request-checks --format text
```

If the parser selected no items, this exits 1 with a source correction on
stderr (including the relevant heading line when available). It prints no
report, does not read test input, and needs no intermediate file. Once the
Skill has an authored step, the usual input and HTTP checks determine the
verdict. The flag also works with `--example`; a saved DSL or Bundle cannot
establish which items were authored. To retain an artifact for publication,
[compile a candidate and preflight that same file](authoring.md#stop-a-build-when-the-skill-has-no-selected-steps).

## Detailed HTTP mapping check

For a local Workflow DSL file, explicitly opt into additional deterministic
HTTP mapping checks:

```bash
skill2workflow preflight workflow.json --input input.json \
  --http-mapping-checks --format text
```

This uses the separate
[`skill2workflow-workflow-preflight-0.2.0` report](reference.md#standalone-json-schemas "workflow-preflight-0.2.0.schema.json").
After the existing input contract and required-source checks pass, it examines
built-in HTTP actions and assertions with input mappings. It detects non-scalar
query values, incompatible body mapping parents (including a non-object root
body), and final mapped URLs or
bodies exceeding runtime byte limits. Text output names the node and a concise
correction; JSON uses fixed issue codes and never includes mapped values or
provider responses. At most 64 issues are reported; the blocked-node count
still covers all checked nodes.

In text output, the fraction after `mapping=` counts **sources found / mappings
declared**. A node can show `mapping=ready (1/1)` even though a missing source
elsewhere prevented its values from being checked. For each built-in HTTP
action or assertion with mappings, the detailed reports add
`http_mapping_check=passed`, `blocked`, or `not_run` with a reason. A pass is
for the supplied input; absent optional sources are still optional. The basic
report shows source presence only and does not report a value-check result.

When a detailed local check fails, `Source field:` points into the **compiled
DSL**. For example, `/nodes/2/connector/request/input_mapping/1/from` means
the second mapping on the third node. If the node came from an ordered Skill
step, the same line gives its recorded line number. A missing required source
or non-scalar query value points to `from`; a body target with a non-object
parent points to `to`. A non-object root body points to `request/body`.
If the final URL or body is too large, the pointer names the whole request:
the limit applies to the combined result, not necessarily the last mapping.

For example, an input of `{"customer":{"id":"demo"}}` can satisfy the schema
yet fail a query mapping from `/input/customer`. If the schema declares
`customer` as an object, replacing it with a string would break input
validation. If the API expects the ID, change the indicated `from` to
`/input/customer/id` and rerun with the **same input**. These locations are
captured during the check, not inferred from runtime values or added to JSON.

When an input object contains an undeclared property, the 0.2.0 report omits
that property name from both error paths and identifies its declared parent
instead. Declared property names and array indexes may still appear. For
compatibility, the default 0.1.0 JSON report retains its existing error path,
which can include an undeclared input key; review it before sharing. The
editor's displayed guidance does not repeat undeclared keys.

No connector, provider, HTTP request, credential lookup or state write is
performed by the check. It is opt-in for both the local CLI and the authenticated
service; default CLI, service, editor and Bundle requests retain the 0.1.0 report
and existing behavior. The editor can explicitly request the detailed check
with **Also check HTTP mapping details**.
When the original input or required-source checks fail, correct those first;
the additional checks do not run. Direct Python workflows containing shared
containers, cycles or non-JSON request objects are conservatively reported as
`http_mapping_invalid` rather than inspected. This remains a readiness hint,
not validation of static URLs, headers, credentials, provider availability,
authorization, or eventual workflow success.

To bound additional mapping work, the canonical input's UTF-8 byte count
multiplied by the total mapping count on eligible HTTP nodes must not exceed
16 MiB. The budget applies after the original checks pass. An over-budget
local check is refused without a report; the service returns its fixed 400
request rejection. This is a work estimate, not a memory or runtime guarantee.

## Local draft check

```bash
PYTHONPATH=src python3 -m skill2workflow.cli preflight \
  examples/workflows/http-connector.workflow.json

PYTHONPATH=src python3 -m skill2workflow.cli preflight \
  examples/workflows/http-connector.workflow.json \
  --input /path/to/trigger-input.json --format text
```

For a bundled example, `skill2workflow example-input` lists the available
[sample inputs](examples.md#use-the-same-input-in-the-editor-and-cli).
If you already have an input file, use **Load input file** beside the editor's
**Test input JSON**, then select **Check HTTP requests**. Use the same file
with `--input input.json` when checking the **Save DSL** download.
To reuse typed input without creating an input file,
save the workflow using **Save DSL**, then pipe the same JSON to the local
command. For the **Two Approvals** example, run this from the export directory:

```bash
printf '%s\n' '{"case_id":"demo-001"}' | skill2workflow preflight \
  two-stage-http.workflow.json --input-stdin --http-request-checks --format text
```

`--input-stdin` reads one UTF-8 JSON object from a pipe or redirection.
The raw stream, including whitespace, may be at most 1 MiB; close the stream
to finish the document. An empty stream is not `{}`, and non-object JSON,
repeated fields, or nonfinite values produce no report. A terminal is not
read interactively. Interrupting the read exits 130 without running the
check. File input retains its existing limits and handling: `--input -`
still names a regular file called `-`. Choose only one input source.
For the same review as a blank editor input, omit both input options. For
supplied input, pipe the original object text: even large integer literals
keep their digits. Reformatting it through a floating-point JSON tool first
can change the result.
Both `preflight` and [`bundle-preflight`](workflow-bundles.md#review-http-requests-in-a-received-bundle)
accept this input locally; neither sends it to a service.
To check a source Skill, use `preflight --skill SKILL.md --input-stdin`.
The [controlled quickstart preview](quickstart.md#provide-business-input)
also accepts the same stream.
The example above uses synthetic data. For private business data, pipe from
a trusted producer instead of typing the values into shell history.

Default preflight validates the DSL before it builds a readiness report. If an
`http` or `http_assert` binding omits `request` or supplies a non-object,
the CLI exits with status 1 and prints the field location to stderr, for
example `/nodes/2/connector/request`. Set that field to an object with the
intended endpoint in `url`, then rerun preflight. For a compiled ordered step,
the diagnostic also shows the Skill line recorded during compilation when
available. Use `validate --format json` for the structured
`connector_request_missing` error and path. Publishing the invalid draft
also fails.

Without either input option, preflight validates an empty object and reports
`provided: false`. A non-zero exit means the check did not pass. JSON contains
counts, stable issue codes and paths rather than input values. Review JSON paths
before sharing, particularly with the default 0.1.0 report.

With `--format text`, the summary gives a correction such as `Add the required
field "/items/0/record_id".` or `Use a whole number at "/items/0/count".`.
Paths are JSON Pointers relative to the supplied input object. They appear
only when the command has the local input schema to confirm the path. Text
does not show input values or undeclared field names. For a missing required
mapping, it names the workflow node and the mapping's one-based position.
An input can be valid against its schema yet omit a field required by an HTTP
mapping. Local draft and verified Bundle checks can then point straight to the
field: `Provide the input required by mapping #1 at "/case_id". Expected: a JSON string.`
The hint uses the local mapping, an explicitly declared schema path, and the
input actually checked. If the declared source is an object, array or null
but the target is a query parameter, change the mapping or input contract;
supplying that type cannot satisfy a scalar query. Without verified local
context, or for an undeclared or unusually long path, review the numbered
entry's `from` path in the DSL. JSON versions, decisions and exit codes are unchanged.

For a missing required field, local draft and verified Bundle text checks can
use the exact input object too: they list up to eight missing fields in that
object, in schema order, with their expected JSON types. A count covers any
remaining fields. Fix that object and rerun; this is not a full validation of
every row in an array. These hints do not expose input values or enum choices.

The [candidate release check](api-reference.md#remote-workflow-release--http-request-check-before-publication)
can give these same corrections: the client has both the draft and the input
it sent. It does not reopen either file after the service responds. When
checking an already published version remotely, the client does not have that
local draft and gives fixed guidance instead.

Supplied input uses trigger admission's canonical JSON copy and **1 MiB of
canonical UTF-8 bytes**, before schema or mapping checks. Exactly 1 MiB is
accepted; one byte more is refused without a readiness report. The local
8 MiB file limit and service request-body limit are separate: compact numeric
JSON can grow when parsed and canonically serialized, while whitespace can
shrink. Multibyte text is counted in bytes, not characters. Nonfinite,
unencodable and non-JSON values are refused with fixed, value-free input
guidance. This aligns ordinary draft preflight with Bundle, quickstart and
editor checks; it does not raise their existing transport or report limits.

## HTTP request checks

```bash
skill2workflow preflight examples/workflows/http-connector.workflow.json \
  --http-request-checks --format text
```

Add `--input input.json` to evaluate the intended trigger input. The check
reviews every built-in `http` and `http_assert` tool node, including alternate
branches. It checks the URL and outbound request target, method, headers,
workflow origin policy, final mapped query and body. The URL limit is 16 KiB.
The JSON body limit is 1 MiB measured in its outbound UTF-8 representation.
The service also applies its configured origin policy. DNS, credentials and
endpoint availability remain execution-time concerns.

The [0.3.0 report](reference.md#standalone-json-schemas "workflow-preflight-0.3.0.schema.json") lists the
node ID and status in `http_requests`. Static request findings appear first
even when input is invalid. Detailed mapping checks require valid input and
the required mapping sources. The summary counts blocked nodes once, and up
to 64 issues are returned. Text reports for a local document show the DSL
pointer and available recorded Skill line. A blocked report exits with code 1.
A missing or non-object request is reviewable as `http_request_missing`.
Publication still rejects it with `connector_request_missing`. A successful
review neither publishes a version nor starts a run.

The same option works on `bundle-preflight` for a verified bundle and
`service-workflow-preflight` for a published version. To check only mapped
values, use `--http-mapping-checks` to select the
[0.2.0 mapping report](reference.md#standalone-json-schemas "workflow-preflight-0.2.0.schema.json").

For an unpublished candidate, `service-workflow-release-preflight`,
`authoring-service-release-preflight` and `bundle-service-release-preflight`
accept `--http-request-checks`, optional `--input` and `--format text`.
The [candidate response](reference.md#standalone-json-schemas "workflow-release-preflight-0.2.0.schema.json")
binds the nested 0.3.0 report to a SHA-256 digest of the candidate as it would
be published. The client verifies the digest and the submitted input against
the findings.

## Quickstart source preview

For an uncompiled local Skill, `quickstart --skill SKILL.md --input input.json
--root /absolute/unused-root --dry-run` returns this same report after checking
the quickstart approval and location boundaries. It creates no workspace and
does not start a run. When that report would otherwise be ready, Quickstart also
refuses present non-scalar HTTP query values, conflicting HTTP body mapping
parents, and mapped URLs or bodies over the runtime limits before producing a
report or creating a workspace. Real quickstart initialization also requires ready input
and mappings; general preflight and trigger admission are unchanged. See
[quickstart preview](quickstart.md#preview-before-creating-a-workspace).
Its `--format text` uses that same compiled Skill's declared input schema for
field-specific corrections. It does not reread the Skill, create a workspace,
or add the schema to the JSON report.
Add `--execution-notes` only with `--dry-run --format text` to also explain
the compiled nodes' built-in execution behavior, without another Skill read or
workspace creation. The combined text is bounded to 64 KiB; the ready/blocked
exit and default JSON report do not change. See
[static Quickstart review](quickstart.md#review-what-would-actually-run).

## Editor draft check

The installed editor's **Workflow input → Check input** checks the in-memory
draft through `POST /api/v1/draft-input-preflights`, independent of any live
service. The default body is `{"workflow": <DSL>}` with optional object `input`.
**Check HTTP requests** adds `"report_version": "0.3.0"` and displays the
field to review in the current draft.
Omitting the selector uses 0.1.0. Select 0.2.0 for detailed HTTP mapping checks. Other versions and extra fields are refused. The mapping-work estimate is bounded to 16 MiB.
It returns this same value-free report with `Cache-Control: no-store`; valid
requests return HTTP 200 even when `ready` is false. Malformed/invalid envelopes,
duplicate keys, nonfinite input or invalid DSL receive the fixed 400 refusal;
over-limit request bodies receive 413, and query parameters are refused with
404. The response contains no request values, credential values or input values.
See [draft input review](authoring.md#check-draft-input-in-the-editor) for bounds,
ephemeral input behavior and the distinction between readiness and execution.

## HTTP request check

Before publishing a local draft, use:

```bash
skill2workflow preflight workflow.json --input input.json \
  --http-request-checks --format text
```

This selects the
[`skill2workflow-workflow-preflight-0.3.0` report](reference.md#standalone-json-schemas "workflow-preflight-0.3.0.schema.json").
The [installed editor's **Check HTTP requests** action](authoring.md) uses
the same local report. The editor can also use the checked mapping index to
select its failing field in the inspector without running the check again.
The report includes the 0.2.0 input and mapping checks and reviews each
`http` or `http_assert` tool node, including nodes in alternate branches.
It detects a missing request, missing URL, invalid HTTP(S) URL or request
target, and invalid method or headers. A Skill may compile to a placeholder
HTTP node that passes DSL validation but needs an explicit request before use.
URL and header checks include the transport's decoded host and port, the
default `Host` header, and static values that cannot be encoded as Latin-1.
When a credential target would replace a header, its value remains unchecked
until execution. The report does not resolve it or perform DNS.

For a static request body, including one paired only with query mappings, the
check measures the exact outbound UTF-8 JSON representation, including
spacing and escaping. Exactly 1 MiB is allowed; larger bodies report
`http_request_body_too_large` at `connector.request.body`. A body mapping
can replace or shrink draft content, so the mapping check sizes the final
body instead. A workflow that fits a compact publication request may still
exceed the outbound body limit.

The local check applies the workflow's `connector.request.allowed_origins`
policy. The authenticated service also applies its configured
`runtime.http_allowed_origins`; callers cannot override it in a preflight
request. Both use the built-in connector's exact-origin matching (scheme,
host, and port), independent of the path and query. The 512-byte origin limit
does not reduce the separate 16 KiB full URL limit. A query mapping cannot
change the origin, so known denials can be reported before input is supplied;
the mapping check still enforces the full URL limit on the final result.
Fixed issue codes `http_workflow_origin_blocked` and
`http_service_origin_blocked` identify the policy source without returning the
URL, query or allowlist.

The JSON `http_requests` list gives each checked node's ID and status, not its
request values. Static request issues appear first, even when trigger input is
invalid. At most 64 issues are shown; the summary counts each blocked node
once. Detailed mapping checks still require valid input and all required
mapping sources, and skip nodes whose static request is blocked. The report
does not prove endpoint reachability, external network policy, or success
with real credentials and responses. The service policy result applies at
review time; the runtime checks again before dispatch. Preflight never sends
a request.

In `--format text`, the HTTP summary counts checked and configured requests
even when there are none. Read each HTTP node's `http_request` status separately
from its input mapping: a configured request can still have blocked input.
A blocked static request names the DSL field to review, such as
`connector.request.url`. Its mapping check does not run; other configured
nodes can still be checked if the input and required sources pass. For a
local draft or an unpublished candidate with
compiler source metadata, the same row shows the recorded Skill step line.
This is the line at compile time: preflight does not reopen the source file,
print its path, or infer a line for hand-written DSL or published versions.

When the CLI has the reviewed DSL, a blocked row also gives a JSON Pointer
into that document. For example, the bundled Sales Follow-Up draft reports
`missing_request` at `/nodes/4/connector/request`. That field does not exist
yet: add a `request` object to that connector and set its `url` to the
intended endpoint. If the field exists but the address was rejected, the
text gives a specific correction when it can, such as using a lowercase
scheme or percent-encoding spaces in the path. It never prints the address.
Run the same check again after editing. A published-version report without
local DSL keeps the node ID and relative field; it does not guess a file
position. JSON reports and exit codes are unchanged.

Add the same option to `service-workflow-preflight` to check an already
published version. It is an alternative to `--http-mapping-checks`, not a
second flag to combine with it. A reviewer can use either profile on a verified
Bundle without extracting it. When HTTP nodes are present, basic and
mapping-only text reports say that request configuration is not reported.
A `READY` result for either profile is not a per-node HTTP request check.
Default JSON reports and the `service-trigger --require-ready-input` guard are unchanged.
For a local Bundle, [require the HTTP check before creating a run](workflow-bundles.md#require-http-checks-before-creating-a-run).
To require this report to pass before submitting a run, use
[`service-trigger --require-ready-http-request`](api-reference.md#remote-trigger--also-require-http-request-configuration).
For a candidate not yet published, use
[`service-workflow-release-preflight --http-request-checks`](api-reference.md#remote-workflow-release--http-request-check-before-publication)
to apply the service policy without saving it.

## Published service check

The authenticated client calls:

```text
POST /api/v1/workflow-preflights/{workflow_id}/{version}
```

By default, the body is either `{}` or `{"input": <object>}`. Include
`"report_version": "0.2.0"` for detailed mapping checks or
`"report_version": "0.3.0"` for request and mapping checks, optionally alongside
`input`; other report versions and extra fields are rejected. The route is available
before runtime readiness, is bounded to the normal service request limit, and
does not append an audit event because it has no durable or external side
effect. Unknown workflow versions return the same fixed 404 contract as the
other published-version inspection routes.

Malformed, nonfinite or over-canonical-limit input returns the existing fixed
HTTP 400 `workflow preflight request rejected`, not a ready report or an
internal availability error. Oversize wire bodies retain the existing 413
boundary. The client applies the same input normalization before reading a
token or making a network request. Rejected preflight does not create a run,
dispatch a connector, resolve a credential or append an audit event.

```bash
skill2workflow service-workflow-preflight workflow_http_connector \
  --version 0.1.0 --service-url http://127.0.0.1:8080 \
  --auth-token-file /run/secrets/skill2workflow-ingress-token \
  --input /path/to/trigger-input.json
```

Add `--http-mapping-checks` for the 0.2.0 report or `--http-request-checks`
for 0.3.0. Use `--format text` for the same compact, actionable summary as local
preflight. The default remains JSON; either format exits nonzero when blocked.
Text output escapes terminal control and direction-formatting characters in
workflow and node identifiers and types; it still contains workflow metadata,
so review it before sharing.
The client rejects a response with a different version or malformed detailed
issues. For all versions, malformed status fields and non-boolean safety
claims receive a fixed, value-free client error. Older services that do not recognize the option reject the request;
they are not silently treated as having run the additional checks.

On a running service, the workflow status in the report comes from the
registry, not the immutable artifact's publication-time status. A deprecated
version can still have ready input but cannot start a new run. To make a ready
report a condition for submission with the same input, see
[`service-trigger --require-ready-input`](api-reference.md#remote-trigger--check-input-before-starting).

The report includes per-node mapping status (`not_applicable`, `ready`,
`skipped`, or `blocked`), connector and credential-handle counts, and a fixed
safety block proving that no connector call or credential resolution occurred.
It deliberately does not inspect credential stores or external connector
preflight hooks; those remain execution-time concerns.
