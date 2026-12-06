# Authenticated Human-Gate Decisions

The self-hosted service can expose a waiting `human_gate` as one narrow,
authenticated decision boundary. An operator may approve or reject exactly one
waiting run; the existing durable executor then follows the workflow's
declared `on_success` or `on_failure` transition.

This is a single-tenant control-plane capability. It is not a hosted approval
product, a multi-tenant identity layer, or a replacement for the external TLS
and access-control boundary described in [`security-boundary.md`](security-boundary.md).

If you started a standalone run with `bundle-run`, use its
[reviewed Bundle command](workflow-bundles.md#decide-the-gate-you-reviewed)
instead. Before deciding, you can [compare both branches and check their HTTP
requests against the saved input](workflow-bundles.md#what-does-this-approval-cover).
To make a local check a condition of the decision, [guard the chosen
branch](workflow-bundles.md#stop-a-decision-before-a-known-http-failure).
After a lost response, [check that gate's recorded choice](workflow-bundles.md#recover-a-decision-when-the-terminal-disconnects)
using the original summary file; no service connection is needed.

## Endpoint

```http
POST /runs/{run_id}/resume
Authorization: Bearer <service-ingress-token>
Content-Type: application/json
```

The request body must be exactly one JSON object with a required boolean
`approved` field:

```json
{"approved": true}
```

`false` rejects the gate. One optional `expected_waiting_sequence` integer can
bind the decision to an observed gate, as described below. Extra fields other
than this optional precondition, missing fields, non-boolean decisions,
empty bodies, malformed JSON, and oversized or ambiguous HTTP bodies are
rejected. The body intentionally does not accept a free-form reason or an
operator-supplied identity: the service's authenticated ingress audit records
the request class, while the durable run audit records the boolean decision.

Repeating `approved` is invalid JSON admission, including equal booleans or
escape-equivalent names. The service and local UI proxy return their existing
HTTP 400 decision-body error before consuming the waiting gate or forwarding a
decision. Correct the body to one explicit boolean; an authenticated rejected
attempt may still have ingress audit evidence, but no `run_resumed` event is
created by this refusal.

On success the service returns a compact result:

```json
{"run_id": "run_example", "status": "completed", "approved": true}
```

The status is the resulting run status and may be `completed`, `failed`, or
another non-terminal status when the resumed workflow continues to a later
node.

## Failure contract

- `401` means the Bearer token is missing or invalid. `503` means the token
  provider is unavailable or the service is not ready.
- `400` means the decision body is invalid.
- `404` means the run does not exist in the published control plane.
- `409` means the decision was not accepted. Refresh the run to check whether
  it is still waiting at the reviewed gate. If the service reports
  `waiting run audit requires review`, it found conflicting historical
  evidence while recovering the prior decision. Stop and inspect the run and
  audit rather than resubmitting or editing old rows. Older clients may show
  a generic conflict. See [upgrade behavior](workflow-dsl-compatibility.md).

For lease-owned SQLite execution, acquiring a resume ticket compares the
request's loaded waiting-state snapshot inside the same write transaction. A
delayed request cannot claim a later waiting gate with an older snapshot or
repeat the earlier connector segment. A competing/fenced decision uses the
existing `409` response; refresh the run before making another explicit
decision. Execution identity is local to each invocation, so an older request's
cleanup cannot remove a newer request's fencing, including after timeout.
Without the opt-in precondition below, a newly submitted request still targets
the run's current gate, so clients must review fresh run details. The internal
snapshot comparison alone does not bind a decision to the client's observation.
JSON storage retains its local-evaluation, non-concurrent scope.

The snapshot is the one read by the control layer at the start of its decision
processing, not a later executor reload. It is defensively copied through the
handoff to the existing SQLite comparison. If another request reaches a later
gate during that handoff, the old request conflicts rather than approving that
later gate. The caller's snapshot is not mutated; direct executor calls without
an explicit snapshot retain their ordinary current-state load behavior. This
internal handoff itself adds no HTTP request field or client-visible gate token;
the optional observation precondition below is a separate client contract.

The service also binds the request to its recovered scheduler lease before
checking readiness. It rechecks that lease after taking the SQLite writer
lock for the resume ticket and state saves, and before each connector
attempt. A request held across takeover or a new recovery in the same
process cannot use the new lease. Normal graceful drain can finish an
already admitted decision while its original lease remains valid.

Observed lease loss returns `503` with `service is not ready`. Before the
decision is saved, the waiting gate remains unchanged (an ingress audit
event may already exist). After a decision or connector attempt has been
admitted, a `503` does not prove it did not happen: inspect run, audit and
provider evidence. Takeover can fence and mark the interrupted execution
without replaying it. The scheduler and run databases remain separate, and
the checks cannot recall an already-admitted external request.

## Bind a decision to an observed gate

For an interactive handoff, ask the live service for fresh commands:

```bash
skill2workflow service-approval-review run_example \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token
```

The review makes one authenticated, read-only run-detail request. It shows
the service, current node, observed waiting event, and copyable guarded
approve/reject commands only when the evidence matches. It never makes the
decision. Review the business request through a protected channel before
choosing one command. If there is another gate, run the review again; do
not reuse either previous decision command.

Non-waiting runs or a missing, superseded, or possibly truncated matching
event offer inspection only. An invalid event count or discontinuous tail
fails without a report. `--format json` returns the
[service approval review contract](../schemas/service-approval-review-0.1.0.schema.json)
with exact argv for tooling. The report contains the normalized service
origin and token-file **path**, never the token value, business input,
connector results, or raw server error text.

For operators or automation that must not approve a newer gate after their
observation, use the opt-in precondition. To construct it manually, run
`service-show` and confirm
`run.status` is `waiting`. Find the latest `human_gate_waiting` entry in its
`events`, matching `run.current_node`, and use that entry's one-based `sequence`.
This is a per-run event ordinal, **not** the global audit sequence or graph/node
position. The SQLite detail reader obtains its summary and event tail in one
bounded read transaction so they cannot describe different gate generations.
Refresh rather than guess if the waiting event is absent.

For example, if the observed waiting entry has `sequence: 7`:

```bash
skill2workflow service-resume run_example \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token \
  --expected-waiting-sequence 7
```

Add `--reject` to reject that same observed gate. Replace `7` with the sequence
you actually reviewed. The equivalent request body is:

```json
{"approved": true, "expected_waiting_sequence": 7}
```

Only non-boolean integers from 1 through 1,000,000,000 are accepted; explicit
HTTP `null`, strings, floats and out-of-range values are invalid. A mismatched
or resolved gate returns the existing `409` body without advancing a node,
even when the workflow revisits the same node ID. The validated observation
is carried through the existing snapshot claim, so a change during handoff also
conflicts. Refresh and review before making another explicit decision; never
retry without the precondition as an automatic fallback.

Omitting the option keeps the exact legacy `{"approved":true|false}` request
and current-gate semantics for direct service/client/CLI and legacy proxy
callers. The web console always sends the reviewed waiting sequence after
matching its selected summary to the loaded run-detail evidence; see the
[installed UI decision flow](installed-ui.md). Missing or inconsistent evidence
disables browser decisions. Older services reject the added field; the client does not
silently remove it. The ordinal is a freshness check, not an authorization
secret, a backup epoch, distributed fencing or provider exactly-once guarantee.
Atomic concurrent enforcement requires a lease-owned SQLite execution. It
applies to the service and to the guarded local command below. JSON, unguarded
local calls and ownerless Python execution keep their existing limits.

Local `resume-published --expected-waiting-sequence N` accepts the same optional
precondition. With `--storage sqlite`, it requires existing state and first
acquires the same SQLite lease as the service and scheduler. If another
operation holds it, the CLI refuses before reading credentials or making a
decision. Use `service-approval-review` when the service is running. The
SQLite-only `control-run --redacted` view gives the same
numbered waiting evidence without business payloads or runtime initialization;
see [local review](run-detail.md#local-sqlite-review). In the full `control-run` output, use the reviewed waiting event's
one-based position in the events array; unlike `service-show`, that raw local
array does not add a `sequence` field to each event. Quickstart emits the initial
guard in its existing `approve_run` argv, and adding `--reject` retains it. A
later gate needs a newly reviewed decision, never automatic retargeting. Local
raw inspection may expose business data. Redacted status does not replace
protected business-input review. See the
[quickstart decision guide](quickstart.md#inspect-and-approve).

For trusted local SQLite state, [`approval-review --show-effects`](quickstart.md#see-what-this-gate-can-release)
shows what approval **or rejection** may release before the next gate,
including attempt limits. It emits the same sequence-guarded decisions and
does not submit one. Use `--http-request-checks` to also see whether each
reachable HTTP request can be constructed from this run's saved input.
Neither preview sends a request. On the sequence-guarded local decision,
add `--require-ready-http-request` to recheck the selected branch and leave
the gate waiting if the check fails. This does not change the live service
handoff or add an HTTP-readiness requirement to existing workflows.

The guarded local command renews the lease while it runs and uses an atomic
execution ticket for the exact observed state. An observed lease loss stops
later connector attempts; it cannot undo an already-admitted request. Inspect
the run, audit and provider evidence before acting on an unconfirmed outcome.
If the command dies after claiming an execution, let the lease expire or be
released and use normal service takeover recovery. Do not remove the guard
or run an unguarded command to bypass an active or interrupted execution.

The endpoint delegates to the same `LocalControlPlane.resume_published_run`
and executor path used by the CLI. It therefore preserves waiting-only checks,
durable `run_resumed` audit evidence, the declared success/failure branch, and
connector retry policy. It does not claim exactly-once effects for a provider
request that was already sent before a process failure.

If a connector on the chosen branch exceeds a runtime deadline, the first
decision can return `200` with status `failed`: the decision was accepted,
but the branch stopped. A provider may already have applied the request.
Inspect the [event history](run-detail.md#read-earlier-run-events-from-the-service)
and the provider's record before attempting another operation.

Run state and control audit are separate SQLite databases. If the gate decision
is committed but the audit transaction fails, the request can return `503`
after the run has already advanced. A second request while the approved or
rejected branch is **still running** gets `409`, even if a provider has
already received a POST. It cannot finish the original request's audit batch.
Use [the read-only outcome lookup](#check-an-uncertain-decision-without-replaying-it)
to check the choice; `recorded` confirms the decision, not the provider result.
If an older service instead replies `200` with status `running`, a guarded
client treats the outcome as unconfirmed and offers that lookup.

Once the branch reaches its next wait or terminal checkpoint, retrying the
same **sequence and choice** repairs only missing bounded audit evidence.
The control plane uses the saved `human_gate_resumed` event; it does not
execute the gate a second time. If the decision has already been fully
audited, the normal `409` non-waiting response remains in force. When a resumed workflow reaches a later
human gate, repair of an earlier evidence gap is completed before accepting the
later decision.

For a resumed run that waits at another gate, the waiting audit uses that
gate's durable `human_gate_waiting` timestamp. Ordinary next-gate decisions no
longer enter an endless repair cycle, and a failed audit append can be repaired
once without executing the gate again. Existing audit history is not deleted
or rewritten; older inconsistent projections can remain visible to diagnostics.

With the optional precondition, a matching latest already-committed decision
may repair its missing audit once only when both the old waiting sequence and
boolean agree; it never consumes the later gate. A repeat after that audit is
complete conflicts. An explicitly reviewed current-gate sequence may instead
repair previous evidence and then apply its own decision in the same request.
Unbound legacy requests retain the repair-only return behavior: the previous
audit can be repaired while the next gate stays waiting. An unbound success
alone cannot identify which gate visit was decided. If the submitted
boolean differs from the repaired choice, the service returns `409` rather
than confirming a decision that was not recorded. Review
the current gate and its sequence before deciding it. On a terminal run, the
opposite choice cannot repair even a missing batch.

### Check an uncertain decision without replaying it

If a guarded `service-resume` is interrupted by Ctrl+C, loses its response,
receives an invalid success reply, or gets a server error, inspect the original
decision without retrying the write. Add `--outcome-only` to the same command.
Keep the original service, run ID, waiting sequence, and `--reject` choice if
it was a rejection:

```bash
skill2workflow service-resume run_example \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token \
  --expected-waiting-sequence 7 --outcome-only
```

The lookup requires the waiting sequence and performs one authenticated,
read-only run-detail request. It never submits a decision, repairs audit
records, or executes a node. The fixed
[approval outcome report](reference.md#standalone-json-schemas "approval-outcome-0.1.0.schema.json") contains
only the run ID, event ordinals, and the recorded decision if found:

- `recorded` (exit `0`): the exact waiting event is followed by the requested decision.
- `different_decision` (exit `1`): the exact event has the opposite decision.
- `unconfirmed` (exit `1`): the available evidence cannot establish the decision.

Ctrl+C exits the guarded client with `130` and does not cancel an admitted
request on the service. The service may still record it after the client exits.
If an immediate lookup is `unconfirmed`, check again in read-only mode rather
than resubmitting the decision.

Current services use two indexed event positions in one SQLite read snapshot,
so the outcome can still be found after it leaves the ordinary 50-event tail.
Older services return the existing tail from the same request; if the pair
is no longer visible there, the result stays unconfirmed. Only the adjacent
waiting/decision pair counts; a later visit to the same node cannot satisfy
the lookup. A missing event is not evidence that nothing happened. A recorded
decision does not prove which operator submitted it, that audit projection
succeeded, or that a provider effect completed. Inspect protected run, audit,
and provider evidence before taking another action. Do not remove the guard
or reuse the command for a later gate. The existing decision request and
response format are unchanged.

A failed run needs a saved terminal failure checkpoint to repair its
decision audit. In particular, some older runs hit the
[node-visit limit](runtime-policy.md#node-visit-limit) without saving a
`run_failed` event. Repeating the decision on such a run now conflicts
instead of appending another failure with a fresh wall-clock timestamp.
Previously stored state and audit rows, including any duplicates, are left
untouched. Check the original decision with `--outcome-only` and inspect
the existing audit separately.

With trusted local state, [trace the connector attempts after this decision](run-detail.md#trace-one-recorded-decision)
using the same waiting-event number. The trace stops at the next gate or
terminal event and does not resubmit the choice.
If you only have the run ID, [find the recorded visits](run-detail.md#find-gate-visits-by-run-id)
before choosing a historical trace; never substitute a newer gate's number.

For an interrupted local decision, add `--outcome-only` to the original
`resume-published` command instead. Keep the original run ID, SQLite state
directory, waiting sequence, and `--reject` choice if present:

```bash
skill2workflow resume-published run_example \
  --state-dir /srv/skill2workflow/quickstart/state --storage sqlite \
  --expected-waiting-sequence 7 --outcome-only
```

The lookup uses the same report and exit codes, reads existing SQLite state
directly, and can run while the service owns the lease.
It does not acquire a lease or initialize state, and ignores `--credential-file`
and `--summary` in lookup mode. A guarded local command interrupted by Ctrl+C
exits `130` with a reminder to check the outcome; it does not retry.

## Example

Keep the token outside source files and avoid putting real secrets in shell
history. Replace the placeholders below through your deployment's secret
manager or an owner-only environment:

```bash
curl -sS -X POST \
  "https://service.example/runs/run_example/resume" \
  -H "Authorization: Bearer ${SKILL2WORKFLOW_INGRESS_TOKEN}" \
  -H "Content-Type: application/json" \
  --data '{"approved":true}'
```

Terminate TLS and apply team authentication, authorization, rate limiting, and
audit retention at the deployment boundary. The built-in service authenticates
one mounted Bearer secret and deliberately does not implement multi-user RBAC.

## Protected CLI client

An installed operator can use the same boundary without placing the token in
the command line or writing request JSON by hand. The CLI reads the token from
the owner-only file, disables proxy and redirect handling, validates the
service origin, and prints only the compact response:

```bash
skill2workflow service-resume run_example \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token

skill2workflow service-resume run_example --reject \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token

skill2workflow service-cancel run_example \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token
```

The client refuses remote plain HTTP, embedded URL credentials, query strings,
redirects, oversized or non-JSON responses, and unsafe run identifiers. It
does not retry a decision or cancellation automatically.

Before choosing a run, use the authenticated, redacted [`service-runs`](run-list.md)
client to discover candidates, then [`service-show`](run-detail.md) to inspect
one run without fetching the full control snapshot:

```bash
skill2workflow service-show run_example \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token
```

For incident handoff, `service-support-bundle` writes one bounded, redacted
diagnostic artifact without exporting the full control snapshot; see
[`support-bundle.md`](support-bundle.md).

## Verification

The real threaded-service regression covers the full route, exact body
contract, auth audit classification, durable resume audit, rejection branch,
and repeat-decision conflict:

```bash
PYTHONPATH=src python3 -m unittest \
  tests.test_service.RuntimeServiceTests.test_authenticated_resume_endpoint_requires_exact_decision_and_reuses_audit_path \
  -v
```

For the complete repository gate, run the test and smoke commands in
[`CONTRIBUTING.md`](../CONTRIBUTING.md).
