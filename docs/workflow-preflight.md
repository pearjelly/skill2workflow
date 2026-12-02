# Workflow trigger preflight

Trigger preflight answers whether a JSON object satisfies a workflow's
published input contract and whether HTTP request mappings have all required
source fields. Select the HTTP request profile to also check static request
configuration and evaluate mappings against the supplied input. It is an admission check, not a dry-run: it never starts a run,
calls a connector, resolves a credential, writes state, or includes input
values in its result.

The default result is `skill2workflow-workflow-preflight-0.1.0`, documented by
[`schemas/workflow-preflight-0.1.0.schema.json`](../schemas/workflow-preflight-0.1.0.schema.json).

## Local draft check

```bash
PYTHONPATH=src python3 -m skill2workflow.cli preflight \
  examples/workflows/http-connector.workflow.json

PYTHONPATH=src python3 -m skill2workflow.cli preflight \
  examples/workflows/http-connector.workflow.json \
  --input /path/to/trigger-input.json --format text
```

Without `--input`, preflight validates an empty object and reports
`provided: false`. For a valid draft, a blocked input or mapping returns a readiness
report and exit status 1. The report contains counts, stable issue codes,
and paths.

Default preflight validates the DSL before it builds a readiness report. If an
`http` or `http_assert` binding omits `request` or supplies a non-object,
the CLI exits with status 1 and prints the field location to stderr, for
example `/nodes/2/connector/request`. Set that field to an object with the
intended endpoint in `url`, then rerun preflight. For a compiled ordered step,
the diagnostic also shows the Skill line recorded during compilation when
available. Use `validate --format json` for the structured
`connector_request_missing` error and path. Publishing the invalid draft
also fails.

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

The [0.3.0 report](../schemas/workflow-preflight-0.3.0.schema.json) lists the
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
[0.2.0 mapping report](../schemas/workflow-preflight-0.2.0.schema.json).

For an unpublished candidate, `service-workflow-release-preflight`,
`authoring-service-release-preflight` and `bundle-service-release-preflight`
accept `--http-request-checks`, optional `--input` and `--format text`.
The [candidate response](../schemas/workflow-release-preflight-0.2.0.schema.json)
binds the nested 0.3.0 report to a SHA-256 digest of the candidate as it would
be published. The client verifies the digest and the submitted input against
the findings.

## Quickstart source preview

For an uncompiled local Skill, `quickstart --skill SKILL.md --input input.json
--root /absolute/unused-root --dry-run` returns this same report after checking
the quickstart approval and location boundaries. It creates no workspace and
does not start a run. Real quickstart initialization also requires ready input
and mappings; general trigger admission is unchanged. See
[quickstart preview](quickstart.md#preview-before-creating-a-workspace).

## Editor draft check

The installed editor's **Workflow input → Check input** checks the in-memory
draft through `POST /api/v1/draft-input-preflights`, independent of any live
service. The default body is `{"workflow": <DSL>}` with optional object `input`.
**Check HTTP requests** adds `"report_version": "0.3.0"` and displays the
field to review in the current draft.
It returns this same value-free report with `Cache-Control: no-store`; valid
requests return HTTP 200 even when `ready` is false. Malformed/invalid envelopes,
duplicate keys, nonfinite input or invalid DSL receive the fixed 400 refusal;
over-limit request bodies receive 413, and query parameters are refused with
404. The response contains no request values, credential values or input values.
See [draft input review](authoring.md#check-draft-input-in-the-editor) for bounds,
ephemeral input behavior and the distinction between readiness and execution.

## Published service check

The authenticated client calls:

```text
POST /api/v1/workflow-preflights/{workflow_id}/{version}
```

The default body is either `{}` or `{"input": <object>}`. Add
`"report_version": "0.3.0"` for HTTP requests or `"report_version": "0.2.0"`
for HTTP mappings. The route is available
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

The report includes per-node mapping status (`not_applicable`, `ready`,
`skipped`, or `blocked`), connector and credential-handle counts, and a fixed
safety block proving that no connector call or credential resolution occurred.
It deliberately does not inspect credential stores or external connector
preflight hooks; those remain execution-time concerns.
