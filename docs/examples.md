# Workflow Examples

The [public Skill corpus](../tests/fixtures/skill_corpus/README.md) contains 24
original Apache-2.0 Skills and independent expected node sequences. Run
`python3 scripts/skill_corpus_benchmark.py` before/after compiler changes.
CI requires 100% inference accuracy, zero false human gates, and at least 25%
configured/enforced process nodes. At the report baseline (`03aa8d1`) these
metrics were 53.52%, 6, and 46.88%; after inference correction they are 100%,
0, and 51.04%. This curated regression set does not estimate general Skill
coverage, and the benchmark never executes a connector.

The example pack shows how standard Agent `SKILL.md` files become controlled Workflow DSL fixtures. Each example keeps Workflow DSL as the execution truth source; LiteGraph JSON is committed only as an inspectable visual fixture.

## Preview a bundled Skill

For a read-only HTTP check without a workspace path, run
`skill2workflow preflight --example sales-follow-up --http-request-checks --format text`.
It points to the unconfigured CRM step. [Edit a copy and recheck it](workflow-preflight.md#check-a-skill-before-saving-a-workflow)
before trying the controlled quickstart below.

Run `skill2workflow example-skill` to list the bundled source-backed examples.
To try one **without copying a file**, preview it with an unused absolute root:

```bash
skill2workflow quickstart --example approval-flow --root /tmp/approval-preview --dry-run --format text
```

Choose according to what you want to test:

| Bundled Skill | What to expect from Quickstart |
| --- | --- |
| `approval-flow` | Ready with no input. Remove `--dry-run` to create a workspace waiting at the human gate. |
| `http-action-flow` · `two-stage-http` | Supply non-secret JSON with `--input FILE` or `--input-stdin`: string fields `record_id` and `title` for the first, or `case_id` for the second. The HTTP endpoints are placeholders; preview does not send a request. |
| `http-operation-retry` | Supply non-secret strings `operation_id` and `title`. One approval covers the initial POST and up to one retry. Use only with an API that deduplicates that body field. |
| `customer-service-escalation` · `risk-review` · `sales-follow-up` | Refused as shipped: each has an inferred HTTP action without a request. Export and edit the Skill if you intend to run it. |
| `operations-analysis` | Refused as shipped: a tool precedes the first approval. Review the order and configure the intended request in a local copy. |

Use `--example` for the unchanged bundled source or `--skill` for your edited
copy, not both. Neither option changes approval or request checks.

To try the HTTP example, start with no input:

```bash
skill2workflow quickstart --example http-action-flow --root /tmp/http-preview --dry-run --format text
```

`BLOCKED` is expected. The two input corrections identify `/record_id` and
`/title` as JSON strings. Pipe in the bundled sample to check the correction:

```bash
skill2workflow example-input http-action-flow | \
  skill2workflow quickstart --example http-action-flow --root /tmp/http-preview --dry-run --format text --input-stdin
```

This reports `READY`. Neither preview creates the workspace or contacts an
endpoint. If you already have a file, use `--input input.json` instead.

### Use the same input in the editor and CLI

Run `skill2workflow example-input` to list the four examples with synthetic
input. A name prints just the JSON object. In a new, empty directory:

```bash
skill2workflow example-input http-action-flow > input.json
skill2workflow preflight --example http-action-flow --input input.json --http-request-checks --format text
```

In the installed editor, load **HTTP Action + Typed Input**, choose **Load
input file**, select that same file, then click **Check HTTP requests**.
Both checks report two configured requests. Loading the file alone sends
nothing. For an edited draft, use **Save DSL** and check the downloaded file
instead of the unchanged `--example`.

The other sample names are `two-stage-http`, `http-operation-retry`, and
`http-connector`. The last one has no source Skill: load **HTTP Connector**,
save its DSL, and pass the downloaded workflow path to `preflight` instead of
`--example`. The retry sample's operation ID is fixed for offline checks;
do not reuse it for independent real operations.

## Rehearse a POST after an ambiguous response

Run `skill2workflow rehearse http-operation-retry` after installation. Type
`approve`: a local receiver records one operation, then returns HTTP 503.
The executor repeats the POST with the same operation ID. The receiver
recognizes it and returns 200 without a second write. Compare the saved
attempt report with the independent receiver count: **2 POST requests; 1
provider write**. With `reject` neither request is sent. No account, real
credential or external API is used; the temporary SQLite and receiver state
are discarded on exit.

Export the source with `skill2workflow example-skill http-operation-retry`.
It uses ordinary body mappings plus an [explicit node retry](skill-http-actions.md#declare-a-retry).
The receiver is a single-process demonstration, not a production deduplication
store. A real API must enforce its own key contract; sending an ID alone
does not make a POST safe to repeat.

## Rehearse two approvals locally

With the CLI installed, run:

```bash
skill2workflow rehearse two-stage-http
```

Start by typing `approve` at the first prompt, then `reject` at the second.
You should see `Receiver observed: POST /prepare` followed by
`Run status: failed (gate rejected)`. The first POST happened; rejecting the
second gate does not undo it. The `SQLite audit` line shows the choices read
back from the run's audit records; the receiver line independently reports
the mapped POSTs it accepted. Run the command again and try other choices:

| Your decisions | What the local receiver observes |
| --- | --- |
| Reject first | No requests |
| Approve first, reject second | Only `POST /prepare` |
| Approve both | `POST /prepare`, then `POST /commit` |

This runs the actual bundled Skill through compilation, local publication,
SQLite execution and two separate human gates. Only the two reserved HTTP
targets in the temporary DSL are rebound to this process's IPv4 loopback
receiver. It uses synthetic input; no checkout, API key, external service or
chosen port is required. The receiver counts a POST only when its path and
mapped body match the expected stage. It is not a test of a real provider.

Type `quit` to leave without deciding the current gate. A blank or unrecognized
word does not approve. End-of-input at a prompt stops with exit 1; Ctrl+C
exits 130. Finishing either branch or typing `quit` exits 0. The receiver
closes and the temporary state is removed on normal exit: this is a
walkthrough, not a resumable workspace. For a persistent run, use
[Quickstart](quickstart.md).

## Rehearse an HTTP result check

Can an approved run fail even when **both HTTP requests succeed**? Try the
installed example with the local provider set to “not ready”:

```bash
skill2workflow rehearse http-action-flow --provider-result not-ready
```

Type `approve`. The POST creates a synthetic record; the GET reads the status
of **that same record** using the mapped input ID. The receiver accepts the
POST with 201 and returns 200 for the status check, but its JSON says
`{"ready":false}`. The CLI reads back the connector results from SQLite:

```text
POST /tasks: HTTP 201 (accepted)
GET /tasks/status: HTTP 200
Assertion /ready == true: not matched
Delivery step: not reached. The accepted POST was not rolled back.
Run status: failed
```

Run `skill2workflow rehearse http-action-flow` for the default “ready” result
and approve again. Both HTTP status codes stay the same, but the assertion now
matches and the delivery step is recorded. That step marks progress; it does
not send a separate delivery. Try `reject` at the gate to prevent **both**
requests. Approval covers this POST and its read-back, not two separate gates.

The example's credential handle is resolved only from a generated in-memory
fixture. No account, credential file, custom URL, or real business input is
needed. The temporary workspace and receiver have the same lifetime as the
two-approval rehearsal. An observed mismatch is an expected demonstration
and exits 0; inability to verify the saved evidence exits nonzero.

## Copy a source Skill from an installation

You don't need a checkout. In a new, empty directory, copy the two-stage example
(the shell redirection would overwrite an existing `SKILL.md`):

```bash
skill2workflow example-skill two-stage-http > SKILL.md
skill2workflow compile SKILL.md -o workflow.json
skill2workflow example-input two-stage-http | skill2workflow preflight workflow.json --input-stdin --http-request-checks --format text
```

The unmodified example reports `READY` and `HTTP requests: 2 checked; 2 configured`.
The two HTTP node rows point back to lines 19 and 21 of the copied Skill.
Preflight does not send either request. Edit the copied steps, then repeat the compile and
preflight commands to check your changes. The compiler records the source path you
supplied, so a copy compiled as `SKILL.md` has different source references from
the repository fixture. The HTTP connector fixture has no source Skill; its DSL
is listed separately below.

## Example Matrix

| Scenario | Source Skill | Workflow DSL | LiteGraph | Control Pattern |
| --- | --- | --- | --- | --- |
| Approval flow | `examples/skills/approval-flow/SKILL.md` | `examples/workflows/approval-flow.workflow.json` | `examples/workflows/approval-flow.litegraph.json` | Manual approval before publication |
| Sales follow-up | `examples/skills/sales-follow-up/SKILL.md` | `examples/workflows/sales-follow-up.workflow.json` | `examples/workflows/sales-follow-up.litegraph.json` | Account-owner approval before CRM update |
| Customer service escalation | `examples/skills/customer-service-escalation/SKILL.md` | `examples/workflows/customer-service-escalation.workflow.json` | `examples/workflows/customer-service-escalation.litegraph.json` | SLA check, lead approval, handoff audit |
| Risk review | `examples/skills/risk-review/SKILL.md` | `examples/workflows/risk-review.workflow.json` | `examples/workflows/risk-review.litegraph.json` | Policy check, analyst approval, disposition audit |
| Risk routing | `examples/skills/risk-routing/SKILL.md` | `examples/workflows/risk-routing.workflow.json` | `examples/workflows/risk-routing.litegraph.json` | DSL 0.2: fetch → decision → manual or automatic approval |
| Operations analysis | `examples/skills/operations-analysis/SKILL.md` | `examples/workflows/operations-analysis.workflow.json` | `examples/workflows/operations-analysis.litegraph.json` | Metrics query, threshold check, owner confirmation |
| HTTP connector | n/a | `examples/workflows/http-connector.workflow.json` | `examples/workflows/http-connector.litegraph.json` | Editable HTTP connector request and body input-mapping fixture |
| Skill HTTP action | `examples/skills/http-action-flow/SKILL.md` | `examples/workflows/http-action-flow.workflow.json` | `examples/workflows/http-action-flow.litegraph.json` | Explicit approval, mapped POST, credential handles, and executable result check |
| Two-stage HTTP action | `examples/skills/two-stage-http/SKILL.md` | `examples/workflows/two-stage-http.workflow.json` | `examples/workflows/two-stage-http.litegraph.json` | Separately reviewed gates before two mapped POST actions |
| Provider-deduplicated operation | [Skill](../examples/skills/http-operation-retry/SKILL.md) | [Workflow](../examples/workflows/http-operation-retry.workflow.json) | [LiteGraph](../examples/workflows/http-operation-retry.litegraph.json) | One gate covers the initial POST and one retry with a stable body key |
| Local external connector | `examples/connectors/local_echo_connector.py` | runtime-generated | n/a | Explicitly loaded external connector fixture with credential and audit redaction |
| Lark/Feishu task connector | `examples/connectors/lark_task_connector.py` | runtime-generated | n/a | Explicitly loaded product-shaped dry-run connector package with compact audit metadata |
| Lark/Feishu task pilot | `examples/connectors/lark_task_connector.py` | runtime-generated | runtime-generated | Sales renewal risk workflow with manual gate before dry-run owner task handoff |

## Inspecting Examples

Compile a source skill into Workflow DSL:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli compile examples/skills/sales-follow-up/SKILL.md -o examples/workflows/sales-follow-up.workflow.json
```

Validate a Workflow DSL fixture:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli validate examples/workflows/sales-follow-up.workflow.json --format json
```

Generate a LiteGraph fixture:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli visualize examples/workflows/sales-follow-up.workflow.json -o examples/workflows/sales-follow-up.litegraph.json
```

From a checkout, first prepare the static workspace with Node 22.12+ and the
Python runtime environment. Use `--offline` with a populated npm cache. Later
previews need only the Python static server.

```bash
python3 scripts/workspace_assets.py
python3 -m http.server 4173
```

Then visit:

```text
http://localhost:4173/web/
```

## Scenario Notes

The approval and four enterprise scenarios are **control-shape fixtures**, not
ready-to-run business integrations. The runtime does not execute shell or code
instructions. Ordinary steps and text-only verification record progress rather
than performing or verifying business work. Inferred command steps have an
unconfigured HTTP connector and must be deliberately configured before use;
hard-gate prose alone does not enforce an approval. Review actual node behavior:

```bash
skill2workflow explain examples/workflows/sales-follow-up.workflow.json \
  --format text --execution-notes
```

For a source-first executable approval/action/check path, use the
[Skill HTTP action example](skill-http-actions.md), with reviewed endpoints,
input and credential handles. Compilation or a completed example run alone is
not evidence that CRM updates, messages or business checks were performed.

### Sales Follow-Up

This shape places an account-owner human gate before a CRM update placeholder.
It does not send a follow-up or update CRM as committed. Bind a reviewed action
and replace the text-only audit check with an explicit assertion when automated
business evidence is intended.

### Customer Service Escalation

This shape separates recorded triage and escalation preparation from a support
lead's decision. The handoff action is an HTTP placeholder; SLA and acknowledgement
checks are descriptive verification nodes, not executable checks.

### Risk Review

This shape illustrates an analyst decision before a disposition placeholder.
It does not collect evidence, run a risk model, apply a hold/release or verify
the resulting record without separately configured actions and checks.

### Operations Analysis

This shape has an unconfigured query before the owner decision, so the committed
runtime path fails at that request rather than collecting metrics. Threshold
and follow-up checks are descriptive. It is not accepted by controlled
quickstart's approval-before-connector rule; use the HTTP action example above
for that first-use journey.

### HTTP Connector

This example demonstrates the built-in HTTP connector request metadata, including a bounded `input_mapping` that copies non-secret trigger input into the outbound request body at runtime. Query-parameter mappings use the same contract with `/query/<name>` targets.

### Skill HTTP Action

This source-first example compiles the approval, POST action, and GET/JSON result
check without manual DSL binding edits. Replace its reserved endpoints/origins
with a reviewed API, supply non-secret record ID/title trigger inputs, and use
a separate credential provider for the header handle. It defaults action
responses to metadata-only retention and adds no retries. See the
[declaration and published-run guide](skill-http-actions.md); the installed-wheel
qualification uses a real isolated loopback server, not a live provider.

### Two-stage HTTP action

This source-first example places a separate human decision before each POST.
It maps the same non-secret `case_id` into both bodies; the first approval
does not authorize the second action. The checked-in `example.invalid` origins
are placeholders, not a working service. Before any real use, review and
replace both URLs and allowed origins, arrange any necessary credentials
separately, and confirm the provider's side-effect and retry semantics.

To review the compiled flow without making requests:

```bash
PYTHONPATH=src python3 -m skill2workflow.cli explain examples/workflows/two-stage-http.workflow.json --format text --execution-notes
```

In the [installed editor](installed-ui.md), select **Two Approvals**
and click **Load Example**. Follow the success path on the canvas: each
**Review** node precedes its own **Submit** action. Under **Workflow input**,
enter `{"case_id":"demo-001"}` and click **Check HTTP requests** to check both
actions and their mappings. Compare with `{}` to see the missing required
field. To repeat the check outside the browser, choose **Save DSL**. In the
directory containing that downloaded file, run:

```bash
printf '%s\n' '{"case_id":"demo-001"}' | skill2workflow preflight \
  two-stage-http.workflow.json --input-stdin --http-request-checks --format text
```

The installed CLI should print `READY`; replacing the object with `{}`
prints `BLOCKED` and exits 1. No checkout or saved test-input file is
needed. Neither check approves a gate or contacts an endpoint.

For a configured copy, [controlled quickstart](quickstart.md) starts at the
first gate. After approving it, inspect the current run again before deciding
the second gate. The generated approval command is bound to the first waiting
event and must not be reused for the second; use
[`approval-review` to get fresh guarded commands](quickstart.md#refresh-commands-for-a-later-gate).
Rejecting the second gate
prevents its POST but does not undo the first. Neither approval nor replay
protection guarantees exactly-once effects or reversibility. The example uses
metadata-only response retention and no automatic retries; it does not verify
the business outcome.

To exercise these paths without editing an endpoint, use the
[local two-approval rehearsal](#rehearse-two-approvals-locally).

### Local External Connector Prototype

The local external connector prototype is generated at runtime rather than committed as a static Workflow DSL fixture. It explicitly loads `examples/connectors/local_echo_connector.py`, registers it with `ConnectorRuntime`, publishes a workflow that calls `local_echo`, and verifies that credential handles and input mapping evidence remain compact:

```bash
python3 scripts/external_connector_smoke.py --work-dir /tmp/skill2workflow-external-connector
```

Use it to evaluate the connector extension boundary without product-specific SaaS APIs, OAuth, automatic discovery, hosted callbacks, queues, or production schedulers.

### Local Connector Package Shape

`examples/connectors/local_echo_connector.py` is the reference package-shape fixture for local external connectors. It is intentionally a single Python file with module-level `MANIFEST` and `execute(binding, credential_provider=None, context=None)` symbols so contributors can inspect the smallest repeatable package boundary.

The fixture is not a committed Workflow DSL example. The workflow, run, audit, connector list, trigger response, and control-plane snapshot are runtime-generated smoke artifacts produced by:

```bash
python3 scripts/external_connector_smoke.py --work-dir /tmp/skill2workflow-external-connector
```

Use this package shape when reviewing connector package conventions. Do not treat it as automatic connector discovery, a package installer, marketplace behavior, or a product-specific SaaS connector template.

### Lark/Feishu Task Connector Dry-Run

The Lark/Feishu task connector smoke is generated at runtime rather than committed as a static Workflow DSL fixture. It explicitly loads `examples/connectors/lark_task_connector.py`, registers `lark_task` with a local `ConnectorRuntime`, publishes a workflow that validates a `create_task` request in `dry_run` mode, and verifies that credential handles, mapped input keys, and task-field presence are recorded without duplicating raw payload values:

```bash
python3 scripts/lark_task_connector_smoke.py --work-dir /tmp/skill2workflow-lark-task-connector
```

Use it to evaluate the first product-shaped connector package boundary. It is not a live Lark/Feishu API client, OAuth flow, hosted callback, connector installer, marketplace entry, queue, or production scheduler.

### Lark/Feishu Task Pilot

The Lark/Feishu task pilot is generated at runtime and uses the `lark_task` dry-run connector inside a sales renewal risk workflow. It starts through the local webhook trigger boundary, waits at a manual review gate, resumes with approval, then invokes the explicitly loaded connector to validate an owner follow-up task request:

```bash
python3 scripts/lark_task_pilot_smoke.py --work-dir /tmp/skill2workflow-lark-task-pilot
```

The pilot writes workflow, trigger response, run state, audit, connector list, control-plane snapshot, and LiteGraph overlay artifacts. Use it to inspect whether a product connector package remains understandable in a business workflow with a control point. It is still dry-run only and does not create live Lark/Feishu tasks.

This local example is the dry-run baseline, not evidence from the controlled real-team pilot. Operators running the separately approved paid engagement must use `docs/controlled-live-pilot.md`; dry-run remains the default and controlled live execution remains limited to one fixed action.

### Local Pilot Scenario Pack

The pilot scenario pack is generated at runtime rather than committed as static fixtures. It runs customer support escalation, sales renewal follow-up, and risk exception review through local-only workflows and HTTP receivers:

```bash
python3 scripts/pilot_scenario_pack_smoke.py --work-dir /tmp/skill2workflow-pilot-pack
```

Use it when evaluating whether trigger input, body/query connector mapping, credential handles, manual gates, audit, snapshots, and LiteGraph overlays generalize across more than one workflow shape.

## Fixture Synchronization

`tests/test_examples.py` keeps the example pack synchronized:

- every required enterprise scenario must have a source `SKILL.md`
- every source skill must compile to its committed Workflow DSL fixture
- every Workflow DSL fixture must render to its committed LiteGraph fixture

When changing a bundled source, also check its `example-skill` export and its
named Quickstart preview against the guide above. A source that cannot start
as shipped should explain why, not silently fall back to the default Skill.

Run the focused check with:

```bash
PYTHONPATH=src python3 -m unittest tests.test_examples tests.test_example_skill_cli -v
```
