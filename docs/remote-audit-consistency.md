# Remote Audit Consistency

The self-hosted service exposes the local run/audit consistency diagnostic to
authenticated operators without requiring shell access to the state directory.
It is a read-only incident diagnostic: it never resumes, retries, repairs, or
deletes a run or an audit event.

## HTTP Contract

```http
GET /api/v1/audit-consistency
Authorization: Bearer <token>
```

The global 256-run window is selected from the newest durable run summaries
after a count-only scan; the service never materializes the complete run
history for this diagnostic. When that window is truncated, target one run
without shell access using the fixed path form:

```http
GET /api/v1/audit-consistency/run_<opaque-id>
Authorization: Bearer <token>
```

The target identifier must use the same `run_`-prefixed safe identifier grammar
as the run-detail endpoint. A targeted report has one run and is never marked
truncated because of the global window. An unknown target returns the fixed
`503` unavailable response rather than exposing state or filesystem details.

The request must have an empty body. The endpoint returns the existing
`skill2workflow-run-audit-report-0.1.0` contract from
[`run-audit-consistency.md`](run-audit-consistency.md), with a 64 KiB encoded
response bound. Authentication failures use the same fixed `401`/`503`
boundary as the other protected read routes. An invalid body returns `400` and
the fixed message `audit consistency request must not include a body`.

The endpoint is available before readiness when the authentication provider and
SQLite state are readable. It does not append an ingress audit event, acquire
the scheduler lease, or expose workflow instructions, trigger input, connector
output, credentials, or raw errors. If the projection cannot be read or would
exceed its bound, it returns `503` with `{"error":"audit consistency unavailable"}`.

## Check coverage without exporting run identities

A valid [audit chain](audit-integrity.md) checks what was written; it cannot
prove that every persisted run event reached the separate audit store. For an
aggregate diagnostic or when the detailed window exceeds 64 KiB, use:

```bash
skill2workflow service-audit-consistency --summary \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token
```

This sends one authenticated, body-free `GET /api/v1/audit-consistency?summary=1`.
It returns the [run-audit summary](../schemas/run-audit-summary-0.1.0.schema.json)
within 2 KiB: total and checked runs, runs with differences, and the missing,
duplicate, and unexpected event counts. It includes no run or workflow IDs.
`truncated: true` means runs outside the newest 256 were not checked; it makes
the status `attention` even when the checked runs have no differences. An
unreadable projection in the selected window makes the summary unavailable,
not clean. The count and run selection share one SQLite snapshot; the audit
comparison still reads separate databases, so active writes can produce
temporary differences. Recheck after activity settles. Neither status proves
provider outcomes or authorizes replay or repair.

`--summary` and `--run-id` are mutually exclusive. Use `--run-id` for a known
incident, including runs outside the summary window. Older servers that do not
return the summary contract are refused without falling back to a detailed
response. The CLI exits zero for a retrieved diagnostic, including `attention`;
automation should inspect the report's `status` and coverage fields.

## Walk beyond the recent window

If the incident run ID is unknown or you need to check older retained runs,
request pages rather than relying on the latest 256:

```bash
skill2workflow service-audit-consistency --page --max-items 32 \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token
```

Pass `window.next_cursor` as `--cursor` on the next call while
`window.has_more` is true. Pages are sorted by immutable run ID, not by time,
so changing an existing run's status or last-update time does not move it
across the cursor. `clean` applies to the returned page only. The page can
return fewer than `--max-items` to stay within 64 KiB; the cursor then resumes
after the last item actually returned. A missing projection in the selected
window produces an unavailable response rather than being skipped.

The authenticated request is `GET /api/v1/audit-consistency?page=1`, with
optional `max_items` (1–32) and `cursor`, and an empty body. It returns the
[run-audit page](../schemas/run-audit-page-0.1.0.schema.json) contract. This mode
cannot be combined with `--summary` or `--run-id`, and the client does not fall
back to an older report. Each page takes one run-store snapshot; the audit
database and subsequent pages are read separately. For complete coverage,
walk the pages with run creation and retention paused, and review any
differences after writes settle. New run IDs that sort before the cursor will
not appear later in that traversal. No page grants permission to replay work.

## Scan a bounded range automatically

Use `--scan` to follow the cursors automatically and print one
[scan report](../schemas/run-audit-scan-0.1.0.schema.json):

```bash
skill2workflow service-audit-consistency --scan --max-pages 32 \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token
```

Each invocation makes at most `--max-pages` sequential read-only requests
(default 32, maximum 100), checking at most `--max-items` runs per page
(default and maximum 32). The page budget bounds the number of requests,
not the total elapsed time. Only validated pages count. A failed page is not
retried, and a malformed cursor or report cannot advance the scan.

| Exit | Report | Meaning |
| --- | --- | --- |
| `0` | `clean`, `end` | Reached the end of the requested range with no differences. |
| `1` | `attention`, `end` | Reached the end and found differences. Invalid arguments can also exit nonzero without a report. |
| `3` | `incomplete` | Stopped at the page limit or an unavailable page. Counts cover only the accepted pages, even if they include differences. |
| `130` | `incomplete`, `interrupted` | Ctrl+C stopped the scan before the end. If no report was printed, reuse the previous cursor. |

On an incomplete result, run the same command with `--cursor` set to
`window.next_cursor`; if it is `null`, start from the beginning. A resumed
invocation sets `started_from_cursor: true` and counts only its own range.
Keep earlier segment reports when assessing coverage. Use
`first_attention_run_id` with `--run-id` to inspect the first known difference.
The scan emits no per-run details, but that ID and the continuation cursor are
operator metadata. The same no-snapshot-across-pages limits apply; a scan is
not proof that a live service was unchanged throughout the traversal.

## Installed Client

The installed CLI reads the Bearer token from an owner-only file and validates
the exact response shape before printing it:

```bash
skill2workflow service-audit-consistency \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token

skill2workflow service-audit-consistency \
  --service-url https://service.example \
  --auth-token-file /run/secrets/skill2workflow-ingress-token \
  --run-id run_...
```

The client rejects ambiguous origins, remote plain HTTP, redirects, malformed
headers, oversized responses, and extra or missing report fields. Use the
local `audit-consistency` command when the operator is already on the service
host; use this endpoint for a remote, TLS-terminated self-hosted deployment.

## Evidence

```bash
PYTHONPATH=src python3 -m unittest \
  tests.test_service.RuntimeServiceTests.test_audit_consistency_is_authenticated_bounded_and_read_only \
  tests.test_service.RuntimeServiceTests.test_audit_consistency_is_available_before_readiness \
  tests.test_service.RuntimeServiceTests.test_audit_consistency_rejects_oversized_projection_without_disclosure \
  tests.test_service.RuntimeServiceTests.test_audit_consistency_can_target_one_run_beyond_the_global_window \
  tests.test_service_client.ServiceClientTests.test_audit_consistency_uses_authenticated_get_and_validates_contract \
  tests.test_service_client.ServiceClientTests.test_audit_consistency_can_target_one_safe_run_id \
  tests.test_service_client.ServiceClientTests.test_audit_consistency_rejects_unsafe_target_before_network_access \
  tests.test_cli.CliTests.test_service_audit_consistency_command_prints_report \
  tests.test_cli.CliTests.test_service_audit_consistency_command_accepts_one_run_id \
  -v
```
