# Authenticated Run List

## Local run summaries

The local CLI keeps its existing complete-list behavior when no limit is given:

```bash
skill2workflow runs --state-dir /var/lib/skill2workflow --storage sqlite
skill2workflow control-runs --state-dir /var/lib/skill2workflow --storage sqlite
```

For routine inspection of a long-running instance, request only the newest
window:

```bash
skill2workflow runs \
  --state-dir /var/lib/skill2workflow \
  --storage sqlite \
  --limit 100
```

`--limit` accepts `1` through `1000` and returns the same compact run-summary
array as the unbounded command. SQLite orders the window by durable update time
and run ID and reads a compact summary/event projection without parsing complete
run state documents containing workflow, input, or node-result data; JSON uses
the newest durable event timestamp (with a filesystem fallback for legacy states
without timestamps) and applies the fixed 8 MiB local JSON run-state boundary
documented in [`json-run-state-boundary.md`](json-run-state-boundary.md). The
read is storage-bounded and does not mutate runs,
append audit events, or change retention. The complete path remains available
when the flag is omitted.

The equivalent `control-runs --limit N` form uses the same bound for published
workflow runs.

## Local SQLite run discovery

If you have an existing workspace but do not know the run ID, find waiting
runs without starting the service or loading the full run state:

```bash
skill2workflow control-run-page \
  --state-dir /srv/skill2workflow/quickstart/state \
  --status waiting --max-items 25
```

This command uses the same
[0.2.0 page contract](reference.md#standalone-json-schemas "run-list-0.2.0.schema.json") as the authenticated
filtered route below. Use `--workflow-id` to narrow the search, and pass
`window.next_cursor` as `--cursor` with the same filters to continue.
`--max-items` accepts 1–100 (default 100). One SQLite read snapshot keeps
the filtered total, counts and rows consistent within each page; subsequent
pages see live changes, not a frozen inventory.

The command requires a trusted, stable path to existing current-layout SQLite
state. It opens only `runs.sqlite3` in read-only mode and does not initialize,
migrate, acquire a lease or open the control/audit database. SQLite may use
its ordinary WAL sidecars. The page contains identifiers, statuses and counts,
not trigger values, full workflow documents, results, or credentials. A
storage failure, invalid page filter or cursor, or printed output over 64 KiB
exits one with `local run page unavailable` and no partial JSON. Try a smaller
page when the output is too large. Legacy `control-runs` output is unchanged.

Use the returned `run_id` with [redacted local review](run-detail.md#local-sqlite-review)
to inspect the current gate before any decision. The listing does not prove
which waiting event is current or grant approval authority.

## Authenticated service discovery

Operators can discover run identifiers through the bounded read-only service
route:

```http
GET /runs
Authorization: Bearer <service-ingress-token>
```

The response follows
[`schemas/run-list-0.1.0.schema.json`](reference.md#standalone-json-schemas "run-list-0.1.0.schema.json")
and is versioned as `skill2workflow-run-list-0.1.0`. It contains at most the
latest 100 compact run summaries plus fixed status counts. Each summary
contains only the run ID, workflow reference, status, current node, event
count, and node-result count. It never returns workflow DSL, trigger input,
node-result payloads, connector responses, credentials, or raw errors.

The `window` object reports total, returned, and truncation state. The endpoint
is available while the service is starting, draining, or standby when its
authenticated SQLite state is readable; it does not append audit events and does not acquire the scheduler lease.
Responses are `Cache-Control: no-store` and
bounded to 64 KiB. Missing authentication returns `401`; a non-empty request
body returns `400`; and a storage or response-bound failure returns the fixed
`{"error":"run list unavailable"}` response.

## Protected CLI client

```bash
skill2workflow service-runs \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token
```

The CLI keeps the token out of argv, disables proxies and redirects, validates
the response headers and schema, and prints only the fixed redacted contract.
Use a returned `run_id` with [`service-show`](run-detail.md),
`service-resume`, or `service-cancel`.

## Filtered cursor pages

For history beyond the fixed 0.1.0 tail, use the additive 0.2.0 read route:

```http
GET /api/v1/runs?status=failed&workflow_id=workflow_sales&max_items=25
Authorization: Bearer <service-ingress-token>
```

The response follows
[`schemas/run-list-0.2.0.schema.json`](reference.md#standalone-json-schemas "run-list-0.2.0.schema.json")
and returns the same redacted summaries with explicit `filters` and a bounded
`window.next_cursor`. Pass that opaque cursor back as `cursor` to continue the
same filtered view. Pages are ordered by durable update time and run ID; the
total and fixed status counts describe the filter, not only the current page.
Counts and rows share one SQLite read snapshot per page, not across pages.
Supported statuses are `created`, `running`, `waiting`, `completed`, `failed`,
`cancelled`, and `interrupted`. The route is read-only, requires no scheduler
lease, rejects unknown or duplicate query fields, and remains capped at 100
items/64 KiB.

Protected CLI:

```bash
skill2workflow service-run-page \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token \
  --status failed \
  --max-items 25
```

Use the returned `window.next_cursor` with `--cursor` for the next page.

## Verification

```bash
PYTHONPATH=src python3 -m unittest \
  tests.test_dashboard.DashboardTests.test_run_list_is_bounded_and_redacted \
  tests.test_service.RuntimeServiceTests.test_run_list_is_authenticated_bounded_and_read_only \
  tests.test_service_client.ServiceClientTests.test_run_list_uses_authenticated_get_and_validates_contract \
  tests.test_dashboard.DashboardTests.test_run_page_is_filtered_redacted_and_cursor_paged \
  tests.test_service.RuntimeServiceTests.test_run_page_is_authenticated_filtered_and_cursor_paged \
  tests.test_service_client.ServiceClientTests.test_run_page_uses_authenticated_get_with_filters_and_cursor \
  -v
```
