# Authenticated Run Detail

For offline local SQLite state, [`approval-review`](quickstart.md#refresh-commands-for-a-later-gate)
uses the same bounded run snapshot to generate commands for a matching waiting
event. It does not approve or reject the run.

The opt-in [local gate effects view](quickstart.md#see-what-this-gate-can-release)
also reads the waiting run's saved workflow in that snapshot. The default
detail projection and remote endpoint do not read the stored run document.

While `run.status` is `waiting`, the latest matching `human_gate_waiting`
entry's per-run `events[].sequence` can be supplied to the optional
`service-resume --expected-waiting-sequence` guard. SQLite reads the compact
summary and event tail in one read snapshot; an advancing run may make the
result stale, but cannot mix a prior gate summary with a newer waiting ordinal.
Do not use a global audit index or guess a missing ordinal. See
[observed-gate decisions](human-approval.md#bind-a-decision-to-an-observed-gate).

SQLite checks that the selected event tail is complete, contiguous and agrees
with the summary count before assigning its one-based sequences. A missing,
misnumbered or non-object event in that tail makes the review unavailable;
do not guess an ordinal or remove an approval guard. This bounded check is not
an audit of events outside the selected tail or a full database integrity check.

The same SQLite snapshot also compares run identity, status and current node
between the run row and its compact summary, and compares each selected
event's type, node and timestamp with its indexed columns. An inconsistent or
missing projection makes the review unavailable. These redundant copies can
detect disagreement; they do not verify the complete stored run document or
protect against coordinated database modification.

The self-hosted service exposes one bounded, read-only projection for an
operator who needs to inspect a run before approving or cancelling it:

```http
GET /runs/{run_id}
Authorization: Bearer <service-ingress-token>
```

An unversioned request returns 0.2.0. To request the closed legacy report, use
`GET /runs/{run_id}?detail_version=0.1.0` or `service-show --detail-version 0.1.0`.
The selector must be the only query parameter. A client requesting a specific version
checks the returned version. Without a selector the current client also accepts 0.1.0 from older services.

The current response is versioned as
`skill2workflow-run-detail-0.2.0` and follows
[`schemas/run-detail-0.2.0.schema.json`](reference.md#standalone-json-schemas "run-detail-0.2.0.schema.json").
The closed [0.1.0 schema](reference.md#standalone-json-schemas "run-detail-0.1.0.schema.json") remains
available; clients accept legacy 0.1.0 services. Version 0.2 adds node/event
`execution`: `descriptive` means recorded progress only (仅记录); `enforced`
means a connector or control-flow mechanism ran (已强制执行), including a
human gate waiting for a decision. It is independent of success/failure.
Historical rows without evidence show an empty execution label, not success.
It contains the run identity and status, a compact per-node operational
overlay, and at most the latest 50 allowlisted run events. The `window` object
states the total event count, returned count, and truncation status. The
storage query applies the same 50-event tail before projection, so a run with
long retry or connector history does not require loading its complete control
audit history merely to serve this fixed detail view. With SQLite, the detail
source also comes from the transactional run-summary/node-overlay projection
and the bounded `run_events` tail; the complete `state_json` document is not
parsed for this remote read. JSON storage and explicit local state retrieval
retain their compatibility behavior.

This is an operator read surface, not a state export. It never returns the
workflow DSL, trigger context or input values, node-result payloads, connector
responses, credential values, or raw error strings. Errors are represented only
by the boolean `has_error` flag. The endpoint does not append audit events and
does not require the scheduler lease or service readiness, so a standby can be
used for diagnosis when its SQLite state is readable.

When the selected tail contains a failure from a configured workflow,
execution-segment, or node [deadline](runtime-policy.md#timeout-boundary),
the event and its matching node overlay report `has_error: true`, even when
the event has no error text. The flag does not identify which deadline expired
or prove an external request was stopped. A recorded human rejection
(`human_gate_resumed` with `approved: false`) can lead to a failed run without
itself being an execution error. Use the event sequence and node context to
interpret the result. For a recorded deadline or visit limit, use
[`service-run-events --explain-stop`](#read-earlier-run-events-from-the-service)
without exporting raw state.

A recorded [node-visit limit](runtime-policy.md#node-visit-limit) sets
`has_error` on the terminal event, **not** on the next node's overlay. The
run failed between visits; an earlier completed visit remains completed.

Unauthenticated requests return `401`; an unavailable token provider returns
`503`; a missing run returns `404`; a non-empty request body returns `400`; and
an internal or oversized projection returns the fixed `503` response
`{"error":"run detail unavailable"}`. Responses carry `Cache-Control:
no-store` and are capped at 64 KiB.

The stable remote projection intentionally omits retry-delay values; operators
can inspect the effective bounded `backoff_ms` in the local run state, control-
plane audit events, or LiteGraph overlay without changing this bounded response
shape.

## Local SQLite review

For **older events on a live service**, use the [paged event history](#read-earlier-run-events-from-the-service).

The local CLI can read the same fixed redacted contract without a service or
token. Use existing current-layout SQLite state:

```bash
skill2workflow control-run run_example \
  --state-dir /srv/skill2workflow/quickstart/state \
  --storage sqlite --redacted
```

This opt-in reader returns at most 50 numbered events and caps the complete
printed UTF-8 output, including its newline, at 64 KiB. It opens both databases
with explicit SQLite URI `mode=ro`, without constructing an executor, creating
directories, initializing or migrating schemas, importing JSON fallback state,
acquiring a lease or appending audit events. The compact run summary and event
tail use one read snapshot; audit overlays come from a separate bounded read of
the control database, not an atomic snapshot across both databases. Committed
WAL changes remain visible. SQLite may use its ordinary WAL sidecars; this is
not a promise of zero filesystem metadata activity. Keep the local state path
stable and trusted: regular-file checks are not descriptor-bound protection
against concurrent path replacement.

JSON storage is not supported by this new reader. Missing runs exit one with
`run not found`; unavailable, legacy, corrupt or oversized state exits one with
the fixed `local run review unavailable`, without raw error or path details.
It does not repair state or clip an oversized report into partial evidence.

While waiting, use the latest matching `human_gate_waiting` entry's per-run
`sequence` for an explicit guarded local decision. Review business input and
intended effects through a protected channel as well: this status projection
does not expose them or authorize approval. Run local decisions with the
service stopped; local/ownerless concurrency guarantees do not change.

Without `--redacted`, `control-run` retains its original complete stored-run
output, including business data and unnumbered raw events. Existing raw
commands and the remote contract are unchanged. Newly generated Quickstart
`inspect_run` argv uses the redacted reader; old saved results are not rewritten
and an older binary refuses the new option without automatic downgrade.

## Read earlier run events from the service

`service-show` shows the latest 50 events. A connector that ran before that
window will not appear there. With just the service and run ID you can read
backwards without exporting the workflow, opening the database, or replaying:

```bash
skill2workflow service-run-events "$RUN_ID" --service-url "$SERVICE_URL" \
  --auth-token-file "$TOKEN_FILE" --format text
```

Each page is printed oldest first. If it starts at **#45**, repeat the same
command with `--before-sequence 45` to read up to **#44**. Use the actual
number printed. These are per-run event positions, not audit sequence numbers,
attempt numbers, or time offsets. `--limit` accepts 1–50 (default 25). In
[JSON](reference.md#standalone-json-schemas "run-event-page-0.1.0.schema.json"), continue with
`window.next_before_sequence`; `null` means there are no earlier positions.
One command fetches one page. Each page has its **current** run status and
event total; new events can arrive between reads without moving the earlier
positions. Do not reuse cursors across runs or restored workspaces.

A connector start records admission, not a provider receipt. A scheduled
retry is not another start. If one page ends with a start, check the **later**
page for a finish. If the start is followed by a failure, cancellation, or
interruption with no connector finish, check the provider's operation record
before any follow-up. A failed run does not mean the provider rejected a
write. Exit 0 means the page was available, **not** that the run succeeded.

To see **which runtime limit stopped the run**, request the latest page:

```bash
skill2workflow service-run-events "$RUN_ID" --service-url "$SERVICE_URL" \
  --auth-token-file "$TOKEN_FILE" --explain-stop --format text
```

For example, `node execution deadline (node.timeout_ms), 500 ms` means
the node budget expired. **500 ms is the configured budget**, not an elapsed
time or an HTTP request timeout. A workflow wall-clock deadline includes
time waiting for approval; an active execution deadline does not. A node-visit
limit counts visits instead of time. The adjacent numbered events show
whether an attempt started or a retry was merely scheduled.

The [explained JSON page](reference.md#standalone-json-schemas "run-event-page-0.2.0.schema.json") adds
`runtime_limit`: the final event number, a fixed code, and `timeout_ms` or
`visit_limit`. It is `null` if this page does not contain the final failure
or the saved marker has no recognized, valid limit. This does not rule out a
timeout in older or incomplete data. It never derives a cause from an error
message, an HTTP status, or today's workflow settings.

The service reads the summary and only the selected SQLite event rows in
one read-only transaction, even on a standby. It does not load raw run state,
overlays, or control audit. Event fields use the same redaction as run detail
(including 256-character display strings). Node IDs may be shortened; use
ordinals, not a displayed ID prefix, to identify events. A missing or
inconsistent selected row is an error, never silently skipped. Each raw
event payload is bounded at 64 KiB and the report is bounded at 64 KiB.
For an oversized page try a smaller limit; a single oversized source row
remains unavailable. This is not an integrity scan of unselected rows.
The command makes a single authenticated `GET /runs/{run_id}?event_page=1`
with the selected bounds, or `event_page=2` for `--explain-stop`. The
explained page also checks that the terminal failure names the current node
in both SQLite indexes. Older services may reject the new profile or return
ordinary detail. The client reports the mismatch; it does not retry, repair
anything, or substitute an unexplained page. Omit the flag to request the
original contract.

## Find gate visits by run ID

If you no longer have the waiting-event number, start here. This lists
**visits**, not the gates declared in the workflow. If a run returned to
the same node twice, you will see two different numbers.

```bash
skill2workflow show "$RUN_ID" --storage sqlite --state-dir "$STATE_DIR" --list-gates --format text
```

For example, approving one visit and rejecting a later one can show:

```text
  #67  node_033_final_review: rejected at #68; inspect with --gate-trace 67
  #3  node_001_first_review: approved at #4; inspect with --gate-trace 3
```

Replace `--list-gates` with the chosen `--gate-trace N` to inspect that
decision. These are per-run waiting-event numbers, not global audit
sequences. A currently waiting gate has no decision to trace. A gate that
timed out or was cancelled while waiting is **stopped without a recorded
decision**, not rejected. Use a fresh approval review if a decision is
needed; this historical list generates no approval or rejection commands.

The newest ten visits come first, even if their events fall outside the
compact detail's 50-event window. For older visits keep `--list-gates` and
add the displayed `--before-waiting-sequence N`. The cursor excludes N; if
a run advances between pages, newer visits do not shift the older page.
Each invocation reads a fresh snapshot, not a reservation. Omit `--format
text` for [versioned JSON](../schemas/gate-history-0.1.0.schema.json);
`total_visits` counts the entire observed run and a null cursor ends paging.

Use either trusted local SQLite or JSON state. The command reads one saved
run, not the service or audit database. Only a waiting event immediately
followed by a boolean resume for the same gate establishes a choice. It
does not copy input, prompts, raw events, credentials, timestamps or
connector results. Run and authored gate IDs remain visible. A malformed
gate sequence or unreadable run fails without printing a partial page;
there is no fallback to raw `show`. The 8 MiB document, 1,000-node,
100,000-event, 512-character gate ID and 64 KiB report limits apply.
An empty history means no recorded visits, not proof of a complete audit.

## Trace one recorded decision

Keep the waiting-event number from the approval review, or [look it up in the saved run](#find-gate-visits-by-run-id). After deciding,
inspect what the runtime recorded **for that decision**, even if the run
has since passed another gate:

```bash
skill2workflow show "$RUN_ID" --storage sqlite --state-dir "$STATE_DIR" \
  --gate-trace "$WAITING_SEQUENCE" --format text
```

For example, after both approvals in `two-stage-http`, waiting event **3**
shows the first connector's start at #6 and completion at #7, stopping at
the next gate (#9). To see the second connector, inspect **9**, not 3.
A rejection is traced in exactly the same way; do not assume its branch did
nothing. If the same gate or connector is revisited, each visit keeps its
own attempt numbers. The report does not substitute a node's latest result
for an earlier visit.

Each row is a **recorded connector attempt**, not a provider receipt. A
failure can be followed by a retry being scheduled without another start. A
start with no matching finish remains `unconfirmed`, even if the run was
interrupted, cancelled or timed out. An `open` slice means there is no next
gate or terminal event yet in the saved running snapshot; inspect again
without replaying. For response or assertion details from the **latest**
node visits use [HTTP results](#diagnose-saved-http-results-locally); for
business effects, check the provider.

If the segment exhausted its node-visit limit, the text trace explains the
stop when the saved limit matches the recorded visit count. The JSON stop
keeps its existing `failed` shape. Older runs that stopped at the limit
without a terminal event have no exact stop ordinal to trace; use gate
history, saved results and audit. Reading does not invent missing events.
If the segment instead ended at a recorded workflow, execution, or node
deadline, the text trace names the budget from that final event.

Omit `--format text` for [versioned JSON](../schemas/gate-trace-0.1.0.schema.json).
Historical standalone JSON run documents can still be inspected read-only with `--storage json`.
This reads one trusted saved run document, not the audit ledger, live service,
visual graph, or a provider. It checks an adjacent waiting/decision pair
for the same node. It does not initialize state, resolve credentials, take a
lease, or execute a decision. Run and authored node IDs are visible; input,
destinations, connector-specific metadata, raw errors and results are not.
This is not an integrity proof about missing or altered history.

Exit 0 means the trace could be read, not that the run succeeded. An
unconfirmed decision, inconsistent or unsupported evidence, repeated JSON
fields, or an exceeded limit fails without a partial report (exit 1). An
invalid sequence or conflicting display option is a usage error (exit 2).
Limits: 8 MiB saved state, 1,000 nodes, 100,000 events, 512 characters per
reviewed node ID, 256 attempts per slice and 64 KiB per report. A non-running
snapshot without the required boundary event is unavailable, not an empty success.

## Diagnose saved HTTP results locally

If an action was accepted but its workflow failed, inspect the saved HTTP
results **before** deciding whether another attempt is safe:

```bash
skill2workflow show "$RUN_ID" --state-dir "$STATE_DIR" --storage sqlite --http-results --format text
```

For example, these two lines can appear in the same failed run:

```text
  node_002_node (http): HTTP 201; successful HTTP response recorded; business outcome not checked; attempts: 1
  node_003_node (http_assert): HTTP 200; JSON assertion did not match; attempts: 1
```

The first response is not proof of the intended business effect, and the
failed check does not roll the action back. This command reads one existing
local JSON or SQLite run (standalone or published); it does not load
credentials, contact the provider, retry, or change the run. Unlike the
compact SQLite `control-run --redacted` projection, it needs read access to
the stored run document, which may contain sensitive data. Use trusted local
state. Plain `show` still prints the **full** document.

Omit `--format text` for [versioned JSON](../schemas/run-http-results-0.1.0.schema.json).
It lists only built-in `http` and `http_assert` tool nodes in workflow order.
Run and authored node IDs remain visible; check them before sharing. The
report omits URLs, headers, bodies, assertion paths/values, credential
handles, titles and raw errors. A reported attempt count is for that saved
node visit, not a count of requests received by the provider.

When a node retried, the text report labels the **final attempt** and shows
up to three preceding failures from the same visit. For example:

```text
  node_002_node (http): final attempt 2: HTTP 201; successful HTTP response recorded; business outcome not checked
    attempt 1 failed: HTTP 503
  node_003_node (http_assert): final attempt 2: HTTP 200; JSON assertion matched
    attempt 1 failed: JSON assertion did not match; response code not recorded
```

Here the first POST may have had an effect despite the 503; check the
provider's records before replaying it. A failed assertion event does not
carry the response code, so the later 200 is **not** attributed to the first
GET. During retry backoff the report distinguishes a scheduled retry from a
recorded start. A start with no final node result leaves the outcome
unconfirmed, even if this node succeeded on a previous visit.

Only a matching sequence of start, failure and retry events supplies the
earlier attempt lines. Missing or contradictory history is not reconstructed
from raw error text. The report marks omitted attempts; if the expanded text
would exceed the report limit it keeps the node summaries and marks the
omission. JSON keeps its existing final-result schema and does not include
the text-only retry detail.

| Saved outcome | What the record supports |
| --- | --- |
| `response_received` / `http_error` | The action recorded a 2xx, or the provider returned a recorded 4xx/5xx. |
| `assertion_matched` / `assertion_mismatch` / `invalid_assertion_response` | The assertion received a 2xx; the JSON checks matched, did not match, or could not be evaluated. |
| `local_request_refused` | A recognized built-in configuration check refused the request on this attempt. |
| `no_response_recorded` | The connector failed without a saved response code. This does **not** prove the request was never sent. |
| `no_result` / `unconfirmed` | No result or start is recorded, or the latest visit is incomplete or its evidence is inconsistent. An earlier visit's status is not substituted for an unfinished visit. |

Exit 0 means inspection succeeded, even if the workflow failed. Missing or
unreadable run data and oversize reports fail without partial JSON (exit 1);
invalid CLI options exit 2. The reader accepts a run document up to 8 MiB,
1,000 workflow nodes and 100,000 events. A reported node ID is limited to
512 characters; the rendered report is limited to 64 KiB. This is an opt-in
local view, not a change to the remote run-detail contract or Workflow DSL.

## Protected CLI client

The installed CLI reads the Bearer token from an owner-only file and applies
the same origin, redirect, proxy, response-size, and schema checks as the
action clients:

```bash
skill2workflow service-show run_example \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token
```

The command prints only the redacted detail contract. It does not retry, write
state, or place the token in argv.

Use [`service-approval-review`](human-approval.md#bind-a-decision-to-an-observed-gate)
to turn the same authenticated detail into fresh, guarded decision commands.
It rejects ambiguous JSON and requires a contiguous event tail whose count
matches the run summary before it offers an approval or rejection command.

To discover a suitable `run_id` first, use the bounded [`service-runs`](run-list.md)
client. The list → detail → decision sequence keeps broad registry and audit
collections out of a routine operator handoff.

## Verification

```bash
PYTHONPATH=src python3 -m unittest \
  tests.test_dashboard.DashboardTests.test_sqlite_run_detail_uses_compact_projection_without_state_json \
  tests.test_dashboard.DashboardTests.test_run_detail_is_bounded_and_redacts_context_results_and_errors \
  tests.test_service.RuntimeServiceTests.test_run_detail_is_authenticated_redacted_bounded_and_read_only \
  tests.test_service_client.ServiceClientTests.test_run_detail_uses_authenticated_get_and_validates_redacted_contract \
  -v
```
