# Remote Workflow Trigger

Loop 85 turns the existing authenticated webhook boundary into a usable
installed-CLI path. `service-trigger` starts one published workflow through the
self-hosted service without requiring callers to hand-build URLs or response
parsers.

## Command

```bash
skill2workflow service-trigger workflow_approval_flow \
  --version production \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token \
  --idempotency-key partner-event-001 \
  --source partner-system \
  --input /path/to/non-secret-input.json
```

`--idempotency-key` is required. The client reads the Bearer token from the
owner-only token file, refuses ambiguous origins and redirects, and never
prints the token or request input. `--input` must contain one JSON object; an
omitted file means `{}`. Trigger inputs are durable run context, not a secret
store, so credentials and confidential payloads must stay outside the input
file.

## Check input before starting

To check the exact published version and input immediately before submission,
replace the alias in the command above with an exact version (for example,
`--version 0.1.0`) and add `--require-ready-input`. The client first bounds the
complete trigger envelope and then requests the
[detailed HTTP mapping preflight](workflow-preflight.md#detailed-http-mapping-check).
It submits the trigger only after a ready report for that exact, published
version, using the input it already read. It does not reopen the input file.

This option **starts the run when the check passes**. It is not a dry run or
an approval gate. For inspection without starting a run, use
`service-workflow-preflight --http-mapping-checks --format text`. The check
does not establish connector credentials, provider availability, policy
admission, or eventual workflow success. A version deprecated after the
check is still subject to the existing server admission rules.

### Also require HTTP request configuration

For a workflow with built-in HTTP actions or assertions, replace
`--require-ready-input` with `--require-ready-http-request`. This uses the
[0.3.0 request and mapping preflight](workflow-preflight.md#http-request-check)
for the same exact published version and input. A missing request, missing URL,
invalid request metadata, oversized outbound body, or rejection by a workflow
or service HTTP origin policy stops the trigger before submission, even for
nodes in alternate branches. An older service that cannot produce the selected
report is not treated as ready. To inspect without
starting a run, use `service-workflow-preflight --http-request-checks` instead.
The client requires this report before submitting; this does not replace
runtime policy enforcement or any approval gate. It does not test the endpoint
or check the credentials.

### Refused and unconfirmed outcomes

If the check is blocked, the command exits nonzero with no trigger receipt
and prints the value-free explanation on stderr. If an old service does not
support the detailed report, the command fails without sending the trigger;
it does not fall back. If a trigger was sent but the receipt could not be
confirmed, [look up the original receipt](#recover-a-receipt-without-starting-a-run)
without resubmitting it. Successful output and the default behavior without
the flag are unchanged.

## Recover a receipt without starting a run

If the response was lost or you pressed Ctrl+C while waiting for it, repeat
the original arguments with `--receipt-only` instead of submitting another
trigger. Use the same service, requested version **or alias**, source,
idempotency key and JSON input values:

```bash
skill2workflow service-trigger workflow_approval_flow \
  --version production \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token \
  --idempotency-key partner-event-001 --source partner-system \
  --input /path/to/non-secret-input.json --receipt-only
```

Replace the original readiness flag (`--require-ready-input` or
`--require-ready-http-request`) with `--receipt-only`, if used. The client sends only
an authenticated `POST /api/v1/trigger-receipts/<workflow_id>/<version-or-alias>`
with the same bounded JSON envelope, including all three fields `source`,
`idempotency_key`, and `input`. The service reads the existing SQLite ledger;
it never claims a key, starts a run, or contacts a connector. Current alias
resolution and publication status are not consulted. A matching receipt still
works after an alias is moved or removed, or its version is deprecated.

Success returns the original compact receipt, including the status **at
trigger time**, not the current run status. Use the returned `run_id` to
[inspect the run](run-detail.md). `404` means no record was found or the
service does not support lookup. `409` means the request did not match, the
outcome is unresolved, or the saved receipt could not be verified. Neither
status proves that no run or external effect occurred. Inspect existing run
and audit evidence before choosing any action; do not switch to a new key or
automatically submit a trigger. Older services never receive a fallback write.

Ctrl+C exits the client with `130`. If it interrupted input preparation or the
readiness check, the command says the trigger was not sent. Otherwise, a
client interruption does not cancel an already admitted request: the service
can still finish the run or save its receipt. The client suggests the read-only
lookups without invoking them. Interrupting a lookup does not submit a trigger.

## Find a run when the receipt was not saved

If `--receipt-only` cannot confirm a receipt, try `--find-run` with the same
original workflow, requested version or alias, source, key and input. Replace
the previous mode flag; `--find-run`, `--receipt-only`,
`--require-ready-input`, and `--require-ready-http-request` are mutually
exclusive.

```bash
skill2workflow service-trigger workflow_approval_flow \
  --version production \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token \
  --idempotency-key partner-event-001 --source partner-system \
  --input /path/to/non-secret-input.json --find-run --format text
```

The authenticated `POST /api/v1/trigger-run-reviews/<workflow_id>/<version-or-alias>`
accepts the same bounded request body as receipt lookup. A successful response
is a [run review](../schemas/trigger-run-review-0.1.0.schema.json): the run ID,
resolved workflow identity, and its **current persisted status**. This is
evidence that the exact request has a saved run, not a reconstructed receipt
or proof that a connector or business action succeeded. Use the run ID to
[inspect the run](run-detail.md). Nothing is resumed, retried, or repaired.

`--format text` adds a fixed next step, including the `service-show` command
and run ID. When the run is `interrupted`, it says the external outcome is
unknown and asks you to reconcile with the provider before taking action.
It does not print the original source, input, retry key or token path. A
successful lookup exits `0` even when the saved run was interrupted; that
exit code confirms the lookup, not the business outcome. Omit `--format text`
or use `--format json` for the existing run review report. Text is accepted
only with `--find-run`, never with a trigger submission or receipt lookup.

SQLite binds new keyed requests to their run at the first run-state commit,
before executing any connector. The lookup does not use current publication,
the alias's current destination, or a scan of runs or audit events. A `404`
means no matching retained binding was found or the service is too old for
this lookup. Runs started before upgrade have no new binding and are not
matched by guesswork. An absent result does not establish that no effect occurred.
Do not use a new key simply because the query did not find a run.

## Request and response boundary

The client calls the existing protected route:

```text
POST /webhooks/<workflow_id>/<version-or-alias>
Authorization: Bearer <single-team-token>
```

The canonical request envelope contains only `source`, `idempotency_key`, and
`input`. The shared canonical UTF-8 JSON-object input limit remains 1 MiB, and
the complete remote request is capped at the service's 1 MiB body boundary.
Workflow IDs and versions are validated as one safe path component before URL
quoting; aliases such as `production` are allowed.

The client validates the complete bounded JSON response, rejecting conflicting
HTTP framing, mismatched declared length, or duplicate object fields. A
successful response is the existing compact trigger receipt:

```json
{
  "trigger_id": "trigger_opaque",
  "workflow_id": "workflow_approval_flow",
  "workflow_version": "0.1.0",
  "run_id": "run_opaque",
  "run_status": "waiting",
  "source": "partner-system",
  "idempotency_key": "partner-event-001",
  "input_keys": ["customer_id"]
}
```

The returned version is the resolved immutable version, even when the request
used an alias. The response contains keys rather than input values.

## Retry and failure semantics

For SQLite service state, while the requested version or alias is still
eligible, resubmitting the same workflow, requested version, source,
idempotency key, and canonical input replays the compact response without
starting a second run. Resubmission can start a run if the original request
did not reach admission. Reusing the key with a different request, or retrying
an unresolved external outcome, returns `409`; the client surfaces a fixed
`trigger idempotency conflict` error. When submission fails without a
trustworthy result (for example a timeout, `409`, unavailable service, or
invalid receipt), the CLI gives the read-only `--receipt-only` and `--find-run`
next steps on stderr. It makes no recovery request automatically and does not
suggest a new key. A refusal from local checks or input preflight is separate: the
trigger was not sent. Authentication, malformed input,
oversized bodies, unavailable service, and missing workflows retain the
existing `401`, `400`, `413`, `503`, and `404` boundaries.

## Verification

```bash
PYTHONWARNINGS=ignore::ResourceWarning PYTHONPATH=src python3 -m unittest \
  tests.test_service_client.ServiceClientTests.test_service_trigger_posts_bounded_idempotent_envelope \
  tests.test_service_client.ServiceClientTests.test_service_trigger_requires_idempotency_and_rejects_unsafe_path_before_network \
  tests.test_service_client.ServiceClientTests.test_service_trigger_rejects_oversized_complete_body_before_network \
  tests.test_cli.CliTests.test_service_trigger_command_loads_input_and_requires_retry_key \
  -v
```

The service boundary smoke also exercises the authenticated webhook with a
real service process and SQLite restart continuity.
