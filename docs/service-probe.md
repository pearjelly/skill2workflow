# Deployment Service Probe

Loop 95 adds the installed `service-probe` command for supervisors, reverse
proxies, and CI cutovers that need one stable answer about the live service.
It performs two read-only requests to the existing public probe endpoints; it
does not add an HTTP route, require an ingress token, or mutate runtime state.

## Command

```bash
skill2workflow service-probe --service-url https://service.example
```

For a bounded startup or cutover wait, use the same fixed probe contract with
the installed `service-wait` command:

```bash
skill2workflow service-wait \
  --service-url https://service.example \
  --timeout-seconds 60 \
  --poll-interval-seconds 1
```

With a positive timeout, `service-wait` starts an immediate probe, then polls
using one deadline across both endpoint requests and all delays. It does not
start another request after the deadline or report a late `ready` as success.
It prints the last probe completed before the deadline, or `unavailable` if
none completed. The exit codes match `service-probe`: `0` for `ready`, `1` for
`not_ready`, and `2` for `unavailable`. The timeout is limited to 300 seconds
and the poll interval to 10 seconds. `--timeout-seconds 0` runs one ordinary
probe without polling, using the same request limits as `service-probe`.

For a local supervised instance, avoid copying its host and port into a second
command. Run under an account that can read the private service configuration:

```bash
skill2workflow service-wait \
  --config /srv/skill2workflow/team-a/config/service.json \
  --timeout-seconds 60
```

`--config` and `--service-url` are mutually exclusive. The command validates
the configuration once and probes its fixed loopback listener. It does not
open the token file, credential directory, or SQLite state. An invalid config
or port `0` exits `1` before probing and prints only a fixed message to stderr.
It checks the listener, not the workspace behind it; use
[`service-go-live-check --configured-instance`](go-live.md#4-verify-the-running-service)
for the authenticated workspace check after startup.

The URL must be an HTTPS origin without credentials, query, fragment, or path.
Plain HTTP is accepted only for loopback origins, which keeps local smoke tests
possible without weakening the external TLS boundary. The client disables
proxies and redirects and accepts at most 8 KiB from each endpoint. It uses a
five-second timeout for socket operations, capped by the remaining budget when
each request starts during a positive wait. DNS resolution or a slowly
streaming response can still delay the command's return; the completion check
prevents either from making a late response count as ready.

## Fixed contract

The command first reads `GET /healthz`, then `GET /readyz`. Its JSON output is
defined by [`schemas/service-probe-0.1.0.schema.json`](reference.md#standalone-json-schemas "service-probe-0.1.0.schema.json"):

```json
{
  "schema_version": "skill2workflow-service-probe-0.1.0",
  "status": "ready",
  "health": {"status": "ok", "http_status": 200},
  "readiness": {"status": "ready", "http_status": 200}
}
```

`status` is `ready` when both endpoints return HTTP 200 and match their published response types.
The readiness payload accepts `sqlite` and `postgres` storage. The probe reports
`not_ready` when health is valid and readiness returns the service's exact
HTTP 503 `{"service":"skill2workflow","status":"not_ready"}` payload. Any
network failure, redirect, unsafe response headers, invalid or duplicate-field
JSON, unexpected status, or unexpected payload produces `unavailable`. The
output never copies server error bodies, headers, URLs, paths, or credentials.

The process exit codes are stable for automation:

| Exit code | Meaning |
| ---: | --- |
| `0` | `status: "ready"` |
| `1` | `status: "not_ready"`, or an invalid local target |
| `2` | `status: "unavailable"` |

The health and readiness endpoints remain intentionally unauthenticated so a
process supervisor can use them before protected application traffic is
enabled. Expose them externally only through the deployment's existing TLS and
network policy.

## Safe operating sequence

1. Run `service-doctor` against the generated configuration before startup.
2. Use `service-probe` for the live cutover gate and require exit code `0`.
   Use `service-wait` when a restart or rollout needs a bounded readiness wait.
3. Use the authenticated `service-operational-readiness` report for deeper
   artifact, audit, and backup checks; this probe does not replace it.

## Verification

```bash
PYTHONWARNINGS=ignore::ResourceWarning PYTHONPATH=src python3 -m unittest \
  tests.test_service_client.ServiceClientTests.test_service_probe_returns_fixed_ready_contract_without_credentials \
  tests.test_service_client.ServiceClientTests.test_service_probe_distinguishes_not_ready_from_unavailable \
  tests.test_service_client.ServiceClientTests.test_service_wait_shares_real_transport_budget_and_does_not_contact_after_expiry \
  tests.test_service_client.ServiceClientTests.test_service_wait_refuses_late_ready_and_retains_the_last_complete_probe \
  tests.test_cli.CliTests.test_service_probe_command_prints_contract_and_maps_ready_exit_code \
  -v
```
