# Secure Service Bootstrap

Loop 51 provides the shortest safe path from an installed wheel to one ready
self-hosted service workspace. It creates configuration, durable-state, ingress
secret, and connector-credential locations together so operators do not have to
hand-assemble absolute paths or file permissions.

## Initialize

Choose an absolute path whose trusted parent already exists. Keep the parent
and workspace stable and exclude concurrent modification throughout
initialization and cleanup. The target itself must not already exist:

```bash
skill2workflow service-init \
  --root /srv/skill2workflow/team-a \
  --host 127.0.0.1 \
  --port 8080 \
  --http-allowed-origin https://api.example.com
```

The command creates this layout:

```text
team-a/                              0700
  config/                            0700
    service.json                     0600
  state/                             0700
  backups/                           0700
  secrets/                           0700
    ingress-token                    0600
    connectors/                      0700
```

The generated ingress secret contains at least 32 random bytes. The command
never prints its value; its compact JSON output contains paths only. The service
configuration contains only provider names and absolute file locations, never
inline secrets.

The owner-only `backups/` directory is recorded as the optional
`runtime.backup_parent_dir` setting. It is a read-only source for the protected
remote backup inventory; the service never creates or deletes backup sets
through HTTP.

For a deployment that uses the built-in HTTP connector, pass one or more
repeated `--http-allowed-origin` options during initialization. The command
canonicalizes and writes the owner-reviewed service-wide upper bound directly
into `config/service.json`:

```json
{
  "runtime": {
    "http_allowed_origins": [
      "https://api.example.com"
    ]
  }
}
```

The equivalent generated field is shown above. If editing an existing file,
merge it into the generated `runtime` object; do not replace the required
`state_dir` or `storage` fields. Each entry must be one exact
`http`/`https` origin without a path, query, fragment, userinfo, or wildcard.
The service checks this list before credentials or network access for direct
triggers and recurring schedules. Omit it only when the deployment's network
boundary intentionally permits the legacy unrestricted behavior.

Initialization is fail-closed. A relative root, non-loopback host, invalid port,
missing parent, symlink target, weak generated secret, or existing target is
rejected. The target must not already exist, and there is no force or overwrite
mode. Bootstrap checks the identity of the new directory before reporting
success. If setup fails or is interrupted with Ctrl+C, cleanup is best-effort:
it uses the original held directory identity and skips recursive removal if it
cannot be verified or the path has been replaced. Ctrl+C exits with status
`130`; after setup has completed it can leave a complete workspace. The
identity checks and path operations are not atomic. Use a trusted, stable
parent; abrupt termination or arbitrary concurrent changes are not covered.
If cleanup is skipped or fails, a partial workspace or a moved original may
remain, including an ingress secret. Locate and protect it, then inspect and
remove it manually only after confirming ownership; choose an unused root for
the next attempt. Never delete a replacement path merely because it has the
same name.

When cleanup cannot be confirmed, the CLI keeps the original failure status and
adds the fixed warning `workspace cleanup could not be confirmed`. The warning
does not print a path or secret, and it cannot locate a moved workspace. Python
callers can check `workspace_cleanup_unconfirmed` on exceptions that support
attributes. This is a best-effort signal, not a substitute for the trusted,
stable-parent requirement.

## Start And Verify

Run the generated configuration through the read-only Doctor before startup:

```bash
skill2workflow service-doctor \
  --config /srv/skill2workflow/team-a/config/service.json
```

All five fixed checks must pass. See [`service-doctor.md`](service-doctor.md)
for stable failure codes and the distinction between preflight and live
readiness.

After installation, use [`service-token-rotation.md`](service-token-rotation.md)
to rotate the generated ingress credential atomically; do not edit the token
file in place.

Start the generated configuration directly:

```bash
skill2workflow service \
  --config /srv/skill2workflow/team-a/config/service.json
```

Readiness is available at `http://127.0.0.1:8080/readyz`. Authenticated local
requests can read the secret into a process-local shell variable without
printing it:

```bash
TOKEN="$(cat /srv/skill2workflow/team-a/secrets/ingress-token)"
curl -H "Authorization: Bearer ${TOKEN}" http://127.0.0.1:8080/metrics
unset TOKEN
```

Add connector credential files beneath `secrets/connectors/` using the Workflow
DSL credential handle as the filename and mode `0600`. The runtime resolves them
at execution time.

For the approved Feishu China live task connector, initialize the non-secret
descriptor with `--lark-app-id cli_example --lark-app-secret-handle
lark_app_secret`, then create `secrets/connectors/lark_app_secret` as an
owner-only file through your secret manager. The service derives the existing
`lark_bot_access_token` handle in memory for each execution; do not create or
rotate a static tenant-token file. The App Secret is never a command-line
value, configuration value, or Workflow DSL field.
Both the default and Feishu configurations can be
[validated offline](service-config-boundary.md#validate-a-generated-configuration-offline)
before mounting credentials.

After creating the private App Secret file, explicitly verify the Feishu
credential exchange before sending business work:

```bash
skill2workflow service-lark-tenant-credential-check \
  --config /srv/skill2workflow/team-a/config/service.json
```

This command intentionally performs one bounded direct token exchange. It does
not create a task, start a workflow, retain a token, or print a secret. It
returns only `ready`/`not_ready` with a fixed reason; ordinary go-live Doctor
and readiness checks remain local and do not make this provider call.

## Workspace credentials and roles

The bootstrap token authenticates the local administrator. For additional identities, set `auth.access_file` in the service configuration to an absolute owner-only JSON file. Each API key uses its own private token file. Workspace roots and credential directories must be distinct absolute paths. A key or OIDC subject selects its workspace before any run, release, approval or audit lookup.

```json
{
  "workspaces": {
    "operations": {"state_dir": "/srv/operations/state", "credential_dir": "/srv/operations/credentials"}
  },
  "keys": [
    {"actor_id": "audit-reader", "role": "viewer", "tenant_id": "operations", "token_file": "/srv/keys/audit-reader"},
    {"actor_id": "reviewer", "role": "approver", "tenant_id": "operations", "token_file": "/srv/keys/reviewer"}
  ]
}
```

A viewer reads resources and runs preflight. An operator can trigger, cancel and signal runs, request checkpoint continuation and enable or disable recurring schedules. An approver submits forms and decisions against the waiting sequence. An admin also manages publications and schedules. The `default` tenant refers to the bootstrap workspace.

Install the `oidc` extra for signed bearer tokens. In the access file, provide `oidc.issuer`, `oidc.audience`, a private absolute `oidc.jwks_file` and `oidc.subjects` mapping trusted subjects to actor, tenant and role. The service verifies RS256 signatures against the local JWKS and enforces issuer, audience and expiry. Replacing the token or JWKS file rotates credentials. Restart the service to apply workspace or grant changes.

## Data And Security Boundary

The generated listener remains loopback-only. `localhost` binds to IPv4
`127.0.0.1`; use `::1` for IPv6 loopback and connect to the matching address.
Public or cross-host traffic still
requires the external TLS reverse-proxy boundary described in
[`security-boundary.md`](security-boundary.md). The initializer does not create
certificates, proxy rules, firewall policy, or a service account. For a
manually reviewed Linux systemd unit after bootstrap, see
[`systemd-service.md`](systemd-service.md); initialization itself never writes,
installs, or enables a supervisor.

Only `state/` belongs to the runtime backup and migration commands. The ingress
secret and connector files are not included in state backups; protect, rotate,
and recover them through an operator-managed secret system. Do not copy the
entire bootstrap root as a substitute for the verified backup procedure.

## Evidence

Run the real-process drill:

```bash
python3 scripts/service_bootstrap_smoke.py \
  --work-dir /tmp/skill2workflow-service-bootstrap-loop51
```

It initializes a fresh workspace through the CLI, checks owner-only permissions
and redacted output, proves a second initialization cannot overwrite the secret,
starts the generated service unchanged, verifies readiness and authenticated
metrics, rejects an unauthenticated request, sends `SIGTERM`, and confirms the
durable SQLite state was initialized.

### PostgreSQL replicas

Install the PostgreSQL driver with `pip install 'skill2workflow[postgres]'` and provide libpq. Use PostgreSQL 14 or later. In the existing service configuration, set the following runtime fields on every replica.

```json
{
  "state_dir": "/srv/skill2workflow/state",
  "storage": "postgres",
  "postgres_dsn_file": "/srv/skill2workflow/secrets/database.dsn",
  "postgres_workspace": "operations"
}
```

The DSN file contains one libpq connection string and must have owner-only permissions. The database role needs permission to create a schema in the database and own its tables. Replicas share the workspace name and database. Each replica can keep its configuration, bearer token and credential directory on its own host. Configured tenants get separate schemas derived from the workspace name and tenant identifier.

Workflow publications, events, checkpoints, trigger receipts, audit hashes, schedules, timers and worker jobs reside in PostgreSQL. Workers claim jobs using `FOR UPDATE SKIP LOCKED`; committed job changes wake other replicas using PostgreSQL notifications. One lease holder runs scheduled dispatches and sweeps. New trigger and approval jobs can be admitted and executed by every healthy replica.

Use PostgreSQL backups for these workspaces. Restore the database together with the service configurations and credential files needed by the restored workflows. Use `state retention-apply POLICY --online --config SERVICE` to prune a PostgreSQL workspace in live batches. The authenticated retention readiness route reports counts from a repeatable-read snapshot while the scheduler is active.
