# Single-Instance Go-Live Checklist

This guide turns the existing self-hosted Beta controls into one operator
sequence for a single team. It does not create accounts, install a supervisor,
configure TLS, or issue credentials. The optional Feishu credential preflight
in step 2a is the sole exception: it contacts the fixed Feishu China
tenant-token endpoint without creating business work. Complete each step with
your deployment's own change-control and privacy requirements.

For the single-container Linux path, follow [Docker self-hosting](docker-self-host.md)
for build, initialization, and startup **instead of steps 1-3 below**. The
checks and operating rules from step 4 onward still apply, but use that
guide's `docker exec` commands and container paths rather than copying the
host-install command examples verbatim.

## 1. Prepare a secure workspace

Install the wheel and create a non-overwriting workspace as the dedicated
non-root service account. In this example `/srv/skill2workflow` is an existing
owner-only directory writable by that account; the `team-a` child must not
already exist. The command creates an owner-only ingress token without
printing it:

```bash
skill2workflow service-init \
  --root /srv/skill2workflow/team-a \
  --host 127.0.0.1 \
  --port 8080
```

Read the returned JSON and retain the reported `config_file` and
`token_file` paths privately. Add reviewed connector credentials only through
the documented owner-only credential directory; do not place credentials in a
Workflow DSL document.

## 2. Check before starting

To diagnose the prepared workspace before the service exists, run the local,
read-only Doctor directly:

```bash
skill2workflow service-doctor \
  --config /srv/skill2workflow/team-a/config/service.json --format text
```

Proceed only when the Doctor reports `READY`. Without `--format text`, the
same result is `status: "ready"` in JSON. A
failed check does not modify the workspace. Correct configuration, permission,
credential-directory, state, or bind problems first; see
[Service Doctor](service-doctor.md).

### 2a. Preflight a configured Feishu China credential

Only when `team-a/config/service.json` contains the approved
`lark_tenant_access_token` descriptor, run this separate, explicit preflight
after the App Secret file has been created and before sending any business
work:

```bash
skill2workflow service-lark-tenant-credential-check \
  --config /srv/skill2workflow/team-a/config/service.json
```

It performs one bounded direct tenant-token exchange and exits `0` only when
the result is `ready`. It does not start the service, publish or start a
workflow, retain a token, or create a Feishu task. Its fixed result is
value-free; use `not_ready` to correct the private App Secret or approved
application configuration through normal change control. Do not run it for a
deployment without that descriptor: it returns `not_configured` and does not
contact Feishu. The ordinary Doctor and composite go-live gate intentionally
remain local/provider-free, so this explicit step cannot be skipped by
mistaking local readiness for provider credential validity.

After the service is running, an operator who needs one combined deployment
report may opt into the same preflight within the composite gate:

```bash
skill2workflow service-go-live-check \
  --config /srv/skill2workflow/team-a/config/service.json \
  --service-url http://127.0.0.1:8080 \
  --auth-token-file /srv/skill2workflow/team-a/secrets/ingress-token \
  --verify-lark-tenant-credential
```

The flag is explicit and off by default. The gate runs local Doctor first; a
failed Doctor prevents any Feishu exchange. A non-ready credential result
short-circuits before the service Probe or ingress-token read. When selected,
the JSON report adds only `lark_tenant_credential.status`, `.provider`, and
`.reason`; it contains no secret, token, provider message, or configuration
path. Without the flag, the command retains its existing local/provider-free
behavior and response shape.

## 3. Start under reviewed supervision

For a Linux host, generate and manually review the least-privilege systemd
unit before enabling it:

```bash
skill2workflow systemd-unit \
  --config /srv/skill2workflow/team-a/config/service.json \
  --output /tmp/skill2workflow.service \
  --service-user skill2workflow \
  --executable /usr/local/bin/skill2workflow
```

Follow [Systemd supervision](systemd-service.md) for the required host-side
account creation, `systemd-analyze verify`, review, installation, and service
manager actions. For a non-systemd deployment, use an equivalent reviewed
supervisor that sends `SIGTERM` and preserves the same private filesystem
boundary. The project does not install or enable a supervisor for you.
Do not run systemd and Docker service instances against the same SQLite
workspace at once.

## 4. Verify the running service

After starting the service under your reviewed supervisor, wait for the
configured listener to be ready:

```bash
skill2workflow service-wait \
  --config /srv/skill2workflow/team-a/config/service.json \
  --timeout-seconds 60
```

This wait uses only the public probes; it does not open the token or state
files. Continue only on exit `0`. If the wait times out, check the supervisor
logs and use the [probe result](service-probe.md#fixed-contract) to distinguish
a service that is not ready from a listener that cannot be verified.

Next use the composite read-only gate. It runs the local Doctor, then the
unauthenticated fixed Probe, and only then reads the protected operational
readiness report:

```bash
skill2workflow service-go-live-check \
  --config /srv/skill2workflow/team-a/config/service.json \
  --configured-instance --format text
```

Use `--format text` for a terminal checklist with `READY`, `BLOCKED`, or
`UNAVAILABLE`, the stages that were skipped, and a next step for each known
blocker. Omit it or use `--format json` for the unchanged machine report.
The format does not change check order, network calls, or exit codes.

Use `--configured-instance` when running on the same host and filesystem
namespace as the service. It derives the loopback address and token file from
the exact configuration checked by Doctor and requires a nonzero configured
port. It returns `configured_instance.status: "matched"` only after the
running service confirms the state directory checked by Doctor and opened
at service startup. The client and service recheck that identity before
accepting the report. Use the current client and service for both checks.
A different workspace is `mismatch`, even when the port and token happen
to match. A directory change detected by Doctor or an unavailable directory
also prevents a match. Older services without the workspace-check route
fail closed. No path, inode, token or proof is printed.

For an explicit remote or reverse-proxied endpoint, use the original form:

```bash
skill2workflow service-go-live-check \
  --config /srv/skill2workflow/team-a/config/service.json \
  --service-url http://127.0.0.1:8080 \
  --auth-token-file /srv/skill2workflow/team-a/secrets/ingress-token
```

The explicit form checks the local configuration and remote target
independently; it does not prove that they refer to the same workspace.
Do not combine explicit address or token options with
`--configured-instance`. A workspace match is a point-in-time check, not a
security attestation or proof that a changed configuration has been reloaded.
It is not a lock on the filesystem. Stop the service before moving or
replacing its workspace, then restart and check again.

The command exits `0` only for `status: "ready"`. Doctor checks the configured
token file locally. If Doctor or the Probe is not ready, the command does not
send an authenticated request. A successful
Probe or matching workspace is not enough: if the protected report contradicts
its individual checks, the command reports `UNAVAILABLE` and exits nonzero.
Its output is a fixed, value-free summary: no paths, credentials, workflow content,
inputs, or raw errors. Because this command runs after the service starts, its
local Doctor report marks only the port-bind check as `skipped` with
`running_service`; the Probe is the authoritative running-service check. The
configuration, authentication, credential-directory, and state checks still
must pass.

Use the unauthenticated fixed probe to distinguish ready, not-ready, and
unavailable service state:

```bash
skill2workflow service-probe --service-url http://127.0.0.1:8080
```

`ready` means the local service is accepting its documented runtime boundary;
it does not prove provider availability or external side effects. A deployment
exposed beyond loopback needs an operator-managed TLS and network boundary as
described in [Service](service.md).

### Require complete run audit coverage after recovery

Before returning traffic to a restored instance, keep it isolated and
[hold automatic recurring dispatch](service.md#hold-automatic-recurring-dispatch-during-a-cutover)
before startup. The audit check does not pause schedules. Then require the
additional same-host check:

```bash
skill2workflow service-go-live-check \
  --config /srv/skill2workflow/team-a/config/service.json \
  --configured-instance --require-recurring-dispatch-held \
  --require-clean-run-audit --format text
```

`--require-recurring-dispatch-held` requires the local configuration to disable
recurring dispatch and the matching running process to explicitly confirm it
loaded the hold. A file edit without restart cannot pass. The optional stage
adds `recurring_dispatch.status` to JSON: `held`, `enabled` (still running),
`not_configured` (local setting enables it), `unavailable`, or `not_checked`.
Only `held` can pass this stage. Text explains the next action without exposing
configuration values. An older service that cannot confirm the mode is refused;
the client never falls back to a workspace-only check. The option requires
`--configured-instance`; both it and `--require-clean-run-audit` are read-only.

The run-audit stage requires a ready operational report for the configured
workspace and storage backend. It compares run and audit event counts in up to
100 batches of 32 runs. When a dispatch hold is required, the service must
confirm the hold before the scan.

SQLite reads the existing local run and audit databases. A file replacement or
an observed run/audit commit invalidates the scan. Renewal of a lease in a
separate scheduler database can proceed during the read.

For PostgreSQL, the configured client uses a read-only transaction to hold a
fresh advisory lock for the duration of the authenticated workspace request.
The challenge and configured schema identity determine the lock key. On its
own connection, the service checks the schema and verifies that the client's
lock is visible in the same database. It calculates coverage in that same
read-only, repeatable-read transaction. Concurrent commits appear on the next
check. Connection aliases work when both sessions reach the same instance,
database and namespace. A restart, failover or closed client transaction
invalidates the proof. Older services must be upgraded before using required
PostgreSQL audit coverage.

JSON adds only `run_audit.status`, `checked_runs`, and `attention_runs`, with
no IDs, paths, or continuation cursor. `clean` requires complete coverage and
no differences. `attention` (differences), `incomplete` (batch limit),
`unavailable` (read failed or state changed), and `not_checked` (an earlier
gate did not pass) cannot produce exit `0`. Counts are null if the scan did
not yield a stable observation. Ctrl+C in this mode exits `130` without a
passing report. Without the option, the command and report are unchanged.
The same interruption behavior applies to `--require-recurring-dispatch-held`.

The mode confirmation extends only the opt-in matched-workspace response to
[`skill2workflow-workspace-readiness-0.2.0`](reference.md#standalone-json-schemas "workspace-readiness-0.2.0.schema.json").
It retains the challenge, directory match and operational report, and adds the
fixed loaded mode. Workspace-only requests retain their `0.1.0` response; the
ordinary readiness GET is unchanged. The opt-in PostgreSQL audit proof uses
[workspace readiness 0.3.0](reference.md#standalone-json-schemas "workspace-readiness-0.3.0.schema.json")
and includes the checked counts and loaded dispatch mode. Requests still fit the 256-byte bound
and responses the 16 KiB bound. A successful observation does not freeze a
process or its supervisor: recheck after every restart, and apply the hold to
every standby. This check is for isolated recovery review, not a normal
requirement for enabling production schedules.

Keep traffic off on any refusal. For a workspace larger than the live limit,
investigate SQLite with the [offline audit scan on a stopped copy](run-audit-consistency.md#scan-a-stopped-restored-copy).
For PostgreSQL, the [authenticated remote scan](api-reference.md#remote-audit-consistency--scan-a-bounded-range-automatically)
can continue through additional pages. Keep the resulting evidence for a separately
reviewed cutover. The required live check still reports `incomplete` above its limit.
Its result describes a point in time. Confirm provider actions and replay decisions
using separate evidence. For staged SQLite restores, use the
[staged restore guard](backup-restore.md#require-a-clean-run-audit-before-publishing).

## 5. Review authenticated operational readiness

After the probe is ready, use the protected aggregate check. It reads the
token only from its owner-only file and returns a bounded, value-free report:

```bash
skill2workflow service-operational-readiness \
  --service-url http://127.0.0.1:8080 \
  --auth-token-file /srv/skill2workflow/team-a/secrets/ingress-token
```

Investigate every `blocking_reasons` entry before business traffic. The report
checks service readiness, state layout, workflow-artifact consistency, audit
integrity, and offline-backup readiness without exporting workflow content,
inputs, credentials, paths, or audit payloads. See
[Remote operational readiness](api-reference.md#remote-operational-readiness).

For normal go-live verification, prefer the preceding `service-go-live-check`
command so this protected read cannot run before the Doctor and Probe succeed.
After an interrupted run, also check run-to-audit coverage. Use the
[same-host cutover check](#require-complete-run-audit-coverage-after-recovery)
or [remote audit diagnostics](api-reference.md#remote-audit-consistency--check-coverage-without-exporting-run-identities).
A valid audit chain and a ready service do not prove that every run event was
recorded across both databases.

## 6. Publish and operate deliberately

Publish reviewed Workflow DSL only through immutable release controls; review
the execution plan and trigger preflight before starting a run. Use an
idempotency key for every trigger. Human decisions, cancellations, promotion,
deprecation, and uncertain-dispatch reviews remain explicit operator actions.
If the live console reports a conflict, reload the indicated bounded evidence
before another confirmation; it never retries a write automatically.

For a first controlled workflow, use [Quickstart](quickstart.md). For remote
operator actions, use the installed clients documented in [Human approval](human-approval.md),
[Remote trigger](api-reference.md#remote-trigger), and [Workflow releases](workflow-releases.md).

## 7. Preserve recovery evidence

Before a planned upgrade or retention cutover, run the documented backup,
Doctor, and operational-readiness checks. Use [Backup and restore](backup-restore.md)
for offline verified snapshots, [Upgrade and migration](upgrade-migration.md)
for copy-on-write upgrades, and [Production Baseline Evidence](production-baseline-evidence.md)
for the repository's repeatable qualification bundle.

This checklist supports one self-hosted, single-tenant service. It does not
claim multi-tenant RBAC, high availability, hosted secret management, automatic
external-effect reconciliation, or exactly-once provider execution.
