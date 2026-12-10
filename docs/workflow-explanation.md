# Workflow Explanation

Loop 178 adds a side-effect-free execution plan for a Workflow DSL artifact.
It is the operator checkpoint between authoring/release review and a real
trigger: it explains the graph and runtime policy without executing a node,
resolving a credential, or calling a connector.

For an older draft whose HTTP action omits `connector.request`, run
`skill2workflow explain workflow.json --draft-review`. This read-only option
prints the structural plan in JSON or text and exits 0 when review succeeds.
The ordinary command reports the missing request and exits 1. Publication
requires correcting the original draft.

## Local CLI

For a local draft or release candidate:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli explain \
  examples/workflows/http-connector.workflow.json
PYTHONPATH=src python3 -m skill2workflow.cli explain \
  examples/workflows/http-connector.workflow.json --format text
```

The JSON result uses the fixed
`skill2workflow-workflow-explanation-0.1.0` contract in
[`schemas/workflow-explanation-0.1.0.schema.json`](reference.md#standalone-json-schemas "workflow-explanation-0.1.0.schema.json").
The text form is a presentation of the same result and is not an execution
input.

If you received a portable `.s2w` instead of a JSON draft,
[`bundle-explain`](workflow-bundles.md#understand-a-received-bundle-before-running-it)
verifies the archive first, then returns this same explanation. Its optional
`--expected-bundle-sha256` ties the review to a specific archive.

In text output, terminal control and direction-formatting characters in
workflow/node identifiers, types, entry/transition targets and connector IDs
appear as visible escapes rather than changing the terminal display. For
example, a newline in an identifier appears as `\n` on the same line;
ordinary Unicode identifiers, including Chinese text, remain readable. This
is not a redaction or a new identifier restriction: review metadata before
sharing it. JSON reports, source DSL values, validation, execution and remote
service responses remain unchanged. Existing preflight text uses the same
presentation rule.

### Review a Skill before saving a workflow

Start with the file you are editing. No input JSON, service, workspace or
intermediate workflow file is needed:

```bash
skill2workflow explain --skill SKILL.md --format text --execution-notes
```

In the execution notes, each compiled ordered step names its Skill line and
says whether the node type came from an **explicit annotation** or was
**inferred from text**. For example, a step inferred as an HTTP action can
still lack a request; a text-only verification records progress but does not
check a result. If no supported ordered steps were found, the notes identify
the generated review step and suggest where to add a numbered list. They do
not treat other prose or code examples as executable steps.

Try the distinction without a checkout:

```bash
skill2workflow explain --example sales-follow-up --format text --execution-notes
skill2workflow preflight --example sales-follow-up --http-request-checks --format text
```

The explanation succeeds: line 19 is an inferred action with no HTTP
request. The second command reports `BLOCKED`. Explaining a draft is not
certifying it as ready. To change the action, [edit the Skill and recheck
your copy](workflow-preflight.md#check-a-skill-before-saving-a-workflow).

Use exactly one source: a positional DSL file, `--skill FILE`, or
`--example NAME` from `example-skill`. Without execution notes, JSON and
plain-text plans match explaining the compiled DSL. Saved DSL and bundles
can carry recorded locations, but do not establish whether a source
annotation is present in the author's current file.

### Review a workflow too large for the canvas or a full plan

Start with page 1. You do not need a node ID or a running service:

```bash
skill2workflow explain --skill SKILL.md --node-page 1 --format text
# Or open the saved DSL directly:
skill2workflow explain workflow.json --node-page 1 --format text
```

The first lines tell you where to look. **HTTP targets to repair** counts
HTTP actions and assertions with a missing request, missing URL or invalid
target. **Approval waits** and **Tool calls with retries enabled** have
separate counts. Each count covers the entire validated DSL, not just the
current page or a predicted execution path. The first matching node and
the next match after this page include page numbers: for example,
`/nodes/1000 (page 51)`. To jump directly there on the same draft, use
the checksum from page 1:

```bash
skill2workflow explain workflow.json --node-page 51 --format text \
  --expected-workflow-checksum "$WORKFLOW_CHECKSUM"
```

Each page shows up to 20 nodes in **DSL array order**, not run order.
Follow the entry and success/failure/fallback indices to trace control flow.
Pages start at 1; DSL indices start at 0. A fresh Skill identifies inferred
versus explicitly annotated steps, or the generated review step if there was
no supported checklist. A saved DSL line is recorded provenance.
No titles, identifiers, file paths, URLs, request values or credentials are printed
in the report. Pointers such as `/nodes/1000/connector/request` locate the
repair in the source DSL. A zero HTTP issue count is not a readiness result:
input mappings, credentials, service policy and provider availability still
need their own checks.

Omit `--format text` to get the separate
[node page JSON contract](reference.md#standalone-json-schemas "workflow-explanation-page-0.1.0.schema.json").
`next_page` is null on the last page. In each `review_index` group,
`first_index` is the first match in the workflow and `next_index` is the
first match **after** this page; either is null when absent. The checksum
covers the entire canonical DSL, including status, fields the report omits
and recorded source locations. Formatting the JSON does not change it.
It is not a publication candidate checksum, bundle digest or an approval.
Reuse the same Skill path, or the DSL compiled from that path. If a pin no
longer matches, start a new review; no partial page is printed.

The local page mode admits up to 10,000 nodes and 20,000 edges. The source
limits are 8 MiB for DSL JSON and 2 MiB for Markdown; the DSL that the Skill
would write must also fit 8 MiB. Each output is at most 64 KiB. These are
review limits, not changes to the DSL, runtime, complete explanation or
remote service. The source is reread and the whole graph validated on each
invocation. No cursor, intermediate file or execution state is created.
For a large `.s2w`, first [export its verified DSL](workflow-bundles.md#open-a-received-bundle-in-the-editor)
to a new file, then page that file. Use the archive digest for the export
and the workflow checksum for subsequent pages.

## Explain What Actually Runs

For an explicit, static review of the built-in executor's behavior, add the
opt-in text notes:

```bash
skill2workflow explain workflow.json --format text --execution-notes
```

The ordinary plan is followed by one note per node. `step`, `instruction` and
text-only `verification` nodes record progress only: they do not execute the
described work or check business results. A `human_gate` waits for an explicit
decision; a hard-gate declaration alone does not create that wait. `tool_call`
nodes attempt connector dispatch, not shell/code instructions. HTTP assertions
perform an HTTP request and the declared JSON checks. Connector metadata on
non-tool nodes is not dispatched as a request.

Each tool call shows its dispatch limit **per visit**: the initial attempt,
any retries allowed after failure, and the fixed delay before each retry.
For example, `1 initial attempt + up to 2 retries (125 ms before each retry)`
permits at most three dispatch attempts if that node is reached. A successful
first attempt needs no retry. Repeating a dispatch can repeat an external
effect, but a missing request can fail every attempt without sending anything.

**Tool calls with retries enabled** counts only tool-call nodes with a positive
retry limit. The JSON field `summary.retrying_node_count` instead counts all
nodes with a positive resolved policy, including gates and recording-only
steps that never dispatch. Neither number predicts requests for a run.

The notes identify unconfigured HTTP requests, missing URLs and invalid
request targets for ordinary HTTP and HTTP assertions. They share the
target check used by HTTP request preflight, without printing the URL.
When a target needs repair, its note gives the source DSL pointer and, if
available, the recorded Skill step line. The pointer uses the zero-based
index in the reviewed DSL; the Skill line is one-based and may have moved
since compilation. No file path or original step text is printed.
A query mapping rebuilds the query, not the path; a fragment is not sent.
Use `preflight --http-request-checks` with sample input to check mappings,
request metadata and workflow origin policy. A usable target alone does not
prove that a request is valid or safe. Unknown
connector IDs require an explicitly registered implementation. The notes do
not load plugins, inspect credential stores, validate service policy, call a
provider, test availability or prove a successful business outcome. They cover
all nodes, not just the path a particular decision will take. A completed run
can still contain only recorded progress rather than completed business work.
A successful exit means the static notes were rendered, not that the workflow
is ready to run; warnings about missing requests do not change that exit code.

This local option requires `--format text`; using it with default JSON is an
argument error before the workflow is read. The enhanced text has a combined
64 KiB UTF-8 bound and refuses oversized output before printing a partial plan.
The default JSON report, ordinary text output, Workflow DSL, publication and
execution remain unchanged; the remote explanation route has no new option.

For an uncompiled controlled Skill, use
`quickstart --skill SKILL.md --root /absolute/unused-root --dry-run --format text --execution-notes`
with non-secret input as needed. It pairs the readiness summary with these same
node notes from one compilation, before any workspace is created; see
[Quickstart static review](quickstart.md#review-what-would-actually-run).

The editor also shows a compact, read-only node-type explanation below **Type**.
It requires matching source DSL and does not establish request readiness;
see [selected-node review](authoring.md#compile-a-local-skillmd).

## Remote published version

An authenticated self-hosted operator can inspect an immutable published
version before triggering it:

```bash
skill2workflow service-workflow-explain workflow_http_connector \
  --version 0.1.0 \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token
```

The service route is:

```text
GET /api/v1/workflow-explanations/{workflow_id}/{version}
Authorization: Bearer <single-team-token>
```

The request must have an empty body. It requires only the protected operator
token, does not acquire the scheduler lease, and does not append audit events
or mutate workflow state. Missing versions return a fixed `404`; malformed
bodies return a fixed `400`; unreadable artifacts return a fixed `503`.

## Contract and redaction

The explanation includes only:

- immutable workflow id/version/status and the entry node;
- node ids and types, declared success/failure/fallback transitions, connector
  id/kind/method, credential and input-mapping counts, retry/timeout policy;
- edge endpoints, fixed labels, and whether a condition exists;
- top-level input property names, types, required flags, and nested markers;
- aggregate counts and the default/workflow timeout and retry policies.

It deliberately excludes node titles/descriptions/instructions, connector URLs,
headers, bodies, mapping values, enum values, resolved credentials, trigger
inputs, and raw condition expressions. The fixed safety marker states that the
operation is side-effect free, made no connector calls, resolved no
credentials, and included no raw values.

The complete response is limited to 64 KiB, 1,000 nodes, 2,000 edges, and 128
top-level input properties. The builder fails closed when a valid artifact
cannot fit those bounds; it never returns a misleading partial plan.

## Verification

```bash
PYTHONPATH=src python3 -m unittest \
  tests.test_explain \
  tests.test_execution_notes \
  tests.test_workflow_explanation_remote \
  tests.test_service.RuntimeServiceTests.test_remote_workflow_explanation_is_authenticated_bounded_and_value_free \
  -v
```

The explanation is a review aid, not a second workflow authority. Workflow DSL
remains the only execution source of truth.
