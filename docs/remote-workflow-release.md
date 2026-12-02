# Remote Workflow Publication

Loop 86 adds one controlled CI/CD entry point for a self-hosted service. The
protected `service-workflow-publish` command sends one Workflow DSL document to
the service, which reuses the existing immutable SQLite publication transaction
and returns a redacted record. Version promotion remains a separate operator
decision and is not performed by this command.

## Command

```bash
skill2workflow service-workflow-publish \
  /path/to/workflow.workflow.json \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token
```

The client reads the Bearer token from an owner-only file, refuses ambiguous
origins and redirects, and never prints the submitted Workflow DSL or service
artifact path. The service requires readiness and the active SQLite scheduler
lease before accepting the mutation.

## Request boundary

```text
POST /api/v1/workflow-releases
Authorization: Bearer <single-team-token>
```

The default JSON body is exactly `{"workflow": <Workflow DSL object>}`. The complete
request is capped at 1 MiB, and the existing Workflow DSL validator remains the
source of truth for schema and graph validity. Invalid requests are rejected
before publication. Do not put credentials, access tokens, or confidential
business payloads in a workflow artifact; credential handles remain references
to the separate local provider boundary.

## Release preflight

```bash
skill2workflow service-workflow-release-preflight \
  /path/to/workflow.workflow.json \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token
```

```text
POST /api/v1/workflow-release-preflights
Authorization: Bearer <single-team-token>
```

The default body is exactly the `{"workflow": <Workflow DSL object>}` envelope and
uses the same 1 MiB request bound. It is a side-effect-free check for an
*unpublished* document: the service validates the DSL, inspects the empty
trigger shape, and returns only bounded structural counts and issue paths.
It does not create an artifact or registry record, append an audit event,
resolve credentials, or invoke a connector. `empty_trigger_ready` describes
only the empty input contract and required mapping sources, not whether an
HTTP request is configured. A false result is not a publication failure.
For HTTP request readiness under the active deployment policy, opt into the
[candidate request check](#http-request-check-before-publication) below.

Successful preflight returns exactly these top-level fields:

```json
{
  "schema_version": "skill2workflow-workflow-release-preflight-0.1.0",
  "workflow": {"id": "workflow_approval_flow", "version": "0.1.0"},
  "document_valid": true,
  "empty_trigger_ready": false,
  "summary": {},
  "issues": [],
  "safety": {
    "side_effect_free": true,
    "connector_calls": false,
    "credentials_resolved": false,
    "raw_values_included": false
  }
}
```

Malformed envelopes or invalid DSL return `400`; an oversized body returns
`413`; unavailable service/state returns `503`. The installed live console uses
this route as a required staged-file check before exposing its separate publish
confirmation, and the CLI prints the same value-free report without publishing
the document.

### HTTP request check before publication

```bash
skill2workflow service-workflow-release-preflight /path/to/workflow.workflow.json \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token \
  --http-request-checks --input /path/to/non-secret-input.json --format text
```

This checks the submitted candidate against both its workflow rules and the
service's active HTTP origin policy, before creating an immutable version.
It uses the same [request and mapping checks](workflow-preflight.md#http-request-check)
as the published-version guard. Omit `--input` to check empty input. The
command exits nonzero if blocked; it neither publishes nor starts a run.

On the same endpoint, the opt-in request has exactly `workflow`,
`"report_version": "0.2.0"` and optional `input` (a JSON object). The original
envelope and report remain the default. The new
[`skill2workflow-workflow-release-preflight-0.2.0` schema](../schemas/workflow-release-preflight-0.2.0.schema.json)
contains `candidate_checksum` and a nested 0.3.0 request preflight. Its
`workflow.status` is always `draft`: it describes submitted data, not a
registry record. The checksum covers the Workflow DSL normalized to published
status, matching the publication-target review and receipt for the same
candidate; it does not cover trigger input. JSON is the default output.

For example, when the HTTP Action example is missing both `record_id` and
`title`, text mode names both fields and their expected types. For missing
required HTTP mappings it can also name the schema-declared source and type.
The CLI uses the actual input it sent (or `{}` for omitted input); it does
not print input values, unknown field names or enum choices.
If an input mapping fails, text mode points to its declaration in the
submitted candidate, with the recorded Skill step line when present.
The client uses the mapping check it already performs to verify the returned
findings; it sends no second request. If the service's origin policy
blocked that node before mapping, no mapping location is shown.

Before reporting ready or blocked, the client checks the returned schema and
mapping findings against that draft and input. It uses the service's HTTP
request statuses, so a destination blocked by the service is not treated as
locally approved. Contradictory findings produce an error, not a readiness
report or an automatic retry. This is a consistency check, not an input
digest: distinct inputs can legitimately give identical findings.

This review does not read or reserve the publication target, save the draft,
write audit state, or contact a connector. A ready report is not publication
approval or a guarantee that the policy will still match at execution. Older
services that do not support this report fail without falling back to the
default check.

## Publication-target review

Before an operator asks the service to publish, it can also inspect the exact
immutable target at the instant of the read:

```bash
skill2workflow service-workflow-release-target-review \
  /path/to/workflow.workflow.json \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token
```

```text
POST /api/v1/workflow-release-target-reviews
Authorization: Bearer <single-team-token>
```

The exact request envelope and 1 MiB bound are the same as release preflight.
The fixed `skill2workflow-workflow-release-target-review-0.1.0` response
contains only the workflow id/version, SHA-256 recognition digests, the existing
target state, and the existing value-free preflight projection. It never returns
the candidate DSL or published DSL, credentials, paths, or business values.

`target.state` is one of:

- `new`: no matching `workflow_id@version` was present at the read;
- `idempotent`: the matching immutable record has the exact candidate digest;
- `conflict`: a matching record exists with a different digest.

`publication_ready` is true for `new` and `idempotent`; an
`empty_trigger_ready: false` candidate can still be published when its trigger
contract requires input. The review is read-only and writes neither a registry
record nor an audit event. It is an advisory point-in-time result, not a lock,
reservation, authorization, or compare-and-swap precondition: another publisher
can win the target after the response. The subsequent immutable publish route
remains the authoritative atomic conflict decision.

### Publish the reviewed candidate

The CLI checks that a target review describes the file sent for review. On
publication, even without a guard, it accepts a receipt only for the submitted
ID, version and publication checksum. A mismatched receipt does not prove that
the write failed. Review the target again before deciding whether to retry.
These response checks do not pin a file between commands.

Copy `candidate_checksum` from the release request preflight or publication
target review. Pass that same value when you explicitly publish:

```bash
skill2workflow service-workflow-publish /path/to/workflow.workflow.json \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token \
  --expected-candidate-checksum "$REVIEWED_CHECKSUM"
```

The client compares the candidate it read with the reviewed checksum before
reading the token or sending a request. On the wire the only added field is
`expected_candidate_checksum`, a 64-character lowercase SHA-256 digest.
The server computes the checksum over the exact Workflow DSL it would
publish, including the normalized publication status, before creating an
artifact or registry record. A valid but nonmatching checksum receives
`412`; review the changed candidate before trying again. Malformed values
receive `400`. Authentication audit remains unchanged.

This guard checks content, not readiness or authorization: it does not
rerun request checks, reserve a version, or prove an operator approved it.
A different candidate that wins the version first still causes `409`;
an identical publication remains safe to retry. Older services refuse the
guarded request; the client never retries without the checksum. If submission
was sent but the receipt could not be verified, inspect the publication target
or retry the identical guarded candidate.

## Fixed response

Successful publication returns exactly:

```json
{
  "schema_version": "skill2workflow-workflow-release-0.1.0",
  "workflow_id": "workflow_approval_flow",
  "version": "0.1.0",
  "status": "published",
  "checksum": "sha256-hex"
}
```

The response contains no filesystem path, workflow content, credentials, or
request values. Publishing the same immutable version with identical content
is safe to retry and returns the same compact record. Publishing different
content under an existing version returns `409`; malformed DSL and envelope
errors return `400`; an oversized body returns `413`; unavailable service/state
returns `503`.

The server reuses the existing publication transaction: SQLite couples the
immutable artifact, registry record, and `workflow_published` audit row. This
route does not promote an alias, trigger a run, deprecate a version, or upload
an artifact elsewhere.

## Verification

```bash
PYTHONWARNINGS=ignore::ResourceWarning PYTHONPATH=src python3 -m unittest \
  tests.test_service.RuntimeServiceTests.test_remote_workflow_publication_is_authenticated_immutable_and_redacted \
  tests.test_service.RuntimeServiceTests.test_remote_workflow_release_preflight_validates_unpublished_document_without_writing \
  tests.test_service.RuntimeServiceTests.test_remote_workflow_release_target_review_is_authenticated_read_only_and_race_advisory \
  tests.test_service_client.ServiceClientTests.test_service_workflow_publish_uses_fixed_contract \
  tests.test_service_client.ServiceClientTests.test_service_workflow_release_preflight_uses_fixed_value_free_contract \
  tests.test_service_client.ServiceClientTests.test_service_workflow_release_target_review_uses_fixed_value_free_contract \
  tests.test_cli.CliTests.test_service_workflow_release_preflight_command_loads_unpublished_workflow \
  tests.test_cli.CliTests.test_service_workflow_release_target_review_command_loads_candidate \
  tests.test_cli.CliTests.test_service_workflow_publish_command_loads_workflow \
  -v
```
## Verified Authoring-Set Handoff

For a local authoring directory created by `authoring-export`, prefer
`authoring-service-release-preflight <authoring-dir>` and
`authoring-service-release-target-review <authoring-dir>` and
`authoring-service-publish <authoring-dir>` over reopening its `workflow.json`.
They load only the descriptor-bound bytes that pass complete authoring
verification before using the existing authenticated service routes. Preflight,
target review, and publication remain separate explicit actions; neither starts
a run.
Use `--http-request-checks` on the verified-set preflight command to apply
the same candidate review without manually opening `workflow.json`.
Use `--expected-candidate-checksum` with `authoring-service-publish` to require
the reviewed candidate after verifying the authoring set again.

For a portable `.s2w` instead of an authoring directory, use the
[verified bundle handoff](workflow-bundles.md#review-and-publish-a-bundle-to-a-service):
`bundle-service-release-preflight`, `bundle-service-release-target-review` and
`bundle-service-publish` use these same service routes, limits and reports.
No archive-upload endpoint or server upgrade is needed beyond support for
the selected release operation and its options.
