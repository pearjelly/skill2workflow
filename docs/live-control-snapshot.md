# Authenticated Live Operator Snapshot

Loop 55 turns the existing offline `control-snapshot` artifact into a safe,
read-only view of one running self-hosted service. It does not make the visual
graph authoritative and does not add a remote mutation API.

## Service Contract

The service exposes:

```text
GET /api/v1/control-snapshot
Authorization: Bearer <single-team-token>
Accept: application/json
```

The route requires the same file-backed Bearer authentication as workflow
traffic. Missing, malformed, or invalid credentials return `401`; an unavailable
token provider returns `503`. The response always carries
`Cache-Control: no-store`. Authenticated requests with a body, transfer encoding,
or an invalid content length are rejected before snapshot construction.

The endpoint remains available while `/readyz` is not ready. This lets an
operator inspect a starting, draining, or standby process, provided its
authentication and SQLite control state remain readable. Storage or snapshot
construction failures return the fixed `503 control snapshot unavailable`
response without exception or state details.

Every live response is bounded to the most recent 100 items in each top-level
collection and to 1 MiB after UTF-8 JSON encoding. The `summary` reports total
state counts. The `window` object reports the fixed limit plus total, returned,
and truncated counts for each returned collection. Operator insights describe
the returned window, not hidden older records. SQLite workflow, run, and audit
windows are selected with bounded queries rather than loading complete history
and trimming it in process memory.

The machine-readable shape is published at
[`schemas/control-snapshot-0.1.0.schema.json`](../schemas/control-snapshot-0.1.0.schema.json).
The `window` member is optional for complete offline exports and required by the
live client. In addition to structural validation, the client verifies that
summary totals, collection lengths, returned counts, and truncation flags agree.

The endpoint does not append persisted audit events. This prevents polling from
changing the state it observes or creating unbounded audit growth. Requests are
still visible through the fixed `control_snapshot` route in process-local HTTP
metrics and allowlisted operational NDJSON. Neither surface records the raw URL,
Bearer token, workflow identifiers, or response body.

## Safe CLI Client

Use the installed CLI so the token is read from its protected file instead of
placing it in shell history or process arguments:

```bash
skill2workflow control-snapshot \
  --service-url http://127.0.0.1:8080 \
  --auth-token-file /run/secrets/skill2workflow-ingress-token \
  --output /var/lib/skill2workflow/operator-snapshot.json
```

The client accepts HTTPS or loopback HTTP origins only. A base URL cannot
contain credentials, a path, query, or fragment. The client refuses redirects,
compressed bodies, the wrong media type or schema, a missing `no-store`
directive, invalid JSON, and responses above 1 MiB. These checks prevent the
Bearer token from being redirected to a different endpoint and keep client
memory bounded. Environment-configured HTTP proxies are bypassed so they cannot
receive the Authorization header; HTTPS certificate validation remains enabled.

When `--output` is used, both local and live snapshots are atomically published
as an owner-only `0600` file. Standard output remains an explicit option and may
contain workflow and run metadata, so operators must protect terminals and log
collectors accordingly.

The original offline command remains unchanged in meaning and is unlimited:

```bash
skill2workflow control-snapshot \
  --state-dir /var/lib/skill2workflow \
  --storage sqlite \
  --output /var/lib/skill2workflow/offline-snapshot.json
```

Use the offline form for a complete stopped-state export. Use the live form for
a bounded operational view.

For routine inspection of a long-running local state directory, request a
bounded offline window:

```bash
skill2workflow control-snapshot \
  --state-dir /var/lib/skill2workflow \
  --storage sqlite \
  --max-items 100 \
  --output /var/lib/skill2workflow/operator-snapshot.json
```

`--max-items` accepts `1` through `1000` and adds the same `window` accounting
used by the live snapshot. JSON and SQLite storage retain only the newest
window for runs, audit events, and workflow records while computing aggregate
totals. The flag is rejected for `--service-url`, whose live bound is fixed at
100 items. Omitting it keeps the complete offline export compatibility path.

## Inspect a snapshot in the workspace

Open **Control plane** at `/web/`. Choose **Example** or **Local file** to
review an offline snapshot. The active table displays its returned and total
record counts. Choose **Live service** for the latest snapshot from
`GET /api/v1/control-snapshot`. Opening a live run loads its published
topology, redacted detail and durable server-sent events. Refreshing reconnects
the timeline at its stored sequence.

`skill2workflow ui --service-url <origin> --auth-token-file <path>` keeps the
credential in the loopback process. **Operator tools** uses service paths
directly for paginated runs and audit events, published versions, schedule
dispatch reviews and the support bundle. Health and readiness use the public
`/healthz` and `/readyz` endpoints.

A waiting run opens the active approval form, including a gate inside a
parallel branch or subworkflow. Submitting a vote sends the expected waiting
sequence and form to the service. Confirmed cancellation uses
`POST /runs/{run_id}/cancel`. The service enforces authorization, quorum and
concurrency checks. See the [installed workspace](installed-ui.md) for the
full browser workflow and the [API reference](api-reference.md) for wire formats.

## Verification

Run the real-process drill:

```bash
python3 scripts/live_control_snapshot_smoke.py \
  --work-dir /tmp/skill2workflow-live-snapshot-loop55
```

The drill starts the CLI service, proves unauthenticated denial, fetches through
the CLI with a protected token file, verifies the bounded schema and `0600`
output, proves persisted audit state is unchanged, and checks fixed metrics and
NDJSON without publishing private values in its evidence.

## Boundary

The loopback UI forwards a fixed set of workspace resources to its configured
service origin. Tenant access and operation permissions are enforced by the
service. The gateway retains its credential server-side, checks the local
browser origin and refuses upstream redirects. Network exposure requirements
are documented in [the security boundary](security-boundary.md).
