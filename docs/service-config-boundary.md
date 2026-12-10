# Runtime Service Configuration Boundary

Loop 167 hardens the configuration file read performed before the
self-hosted service starts.

## Contract

`skill2workflow service`, `service-doctor`, `service-wait --config`, and
`systemd-unit` share a `65,536` byte (`64 KiB`) configuration read limit.
The loader requires a regular,
non-symlink file, checks size before opening it, binds the read to the
same device/inode, and reads at most one byte beyond the limit. It verifies
the descriptor and path again before accepting the bytes. A replacement,
growth race, or observed change to the file's size, timestamps or mode
fails closed, including an in-place edit that keeps the same inode and size.
An unavailable file, invalid UTF-8, or malformed JSON also fails closed.

Before JSON decoding, the loader checks that objects and arrays nest no
more than 16 levels deep, counting the outer object as level one. The
current configuration needs at most three. Sibling fields, array items,
and brackets or braces inside strings do not add levels. This check
applies to the service configuration file, not to Workflow DSL or trigger
input.

JSON objects must have unique field names, including nested objects and
names that match after JSON escape decoding. Keep one declaration per
field; later declarations do not override earlier ones. A refusal does not
print configuration contents. Doctor reports an invalid configuration and
skips the dependent checks; startup and unit generation do not proceed.

The limit protects startup parsing and does not replace the separate runtime
Doctor checks for state, credentials, authentication, SQLite integrity, and
loopback binding. The generated service workspace still publishes
`config/service.json` as an owner-only `0600` file. `systemd-unit` still
requires an absolute path and no group or other access. Runtime readers do
not add a new permission requirement for hand-made files. Keep the trusted
parent directory stable and complete configuration edits before running the
checks or starting the service. The checks do not reserve the file or reload
an already running service.

The optional `runtime.http_allowed_origins` field (written by repeated
`service-init --http-allowed-origin` options or by an owner editing the
configuration) is a service-wide upper
bound for the built-in HTTP connector. It accepts at most 32 exact `http` or
`https` origins, canonicalizes the scheme/host/default port, and rejects
userinfo, paths, queries, fragments, malformed ports, and duplicates before
the service starts. A request must satisfy both this service policy (when
configured) and any workflow-level `connector.request.allowed_origins` list.
The policy is shared by direct service triggers and recurring-schedule
dispatches, and is checked before credential resolution or network access.
Omitting the field preserves the existing unrestricted service behavior.

## Validate a generated configuration offline

Point your editor or deployment validator at the
[service configuration schema](../schemas/service-config-0.2.0.schema.json).
With a wheel installed in an activated virtual environment, the same file is
at `$VIRTUAL_ENV/share/skill2workflow/schemas/service-config-0.2.0.schema.json`.
Associate it in the editor or validator; do not add a `$schema` field to
`service.json`, which rejects extra top-level keys.

A directory-only configuration needs no changes. When you configure the
[Feishu provider](service-bootstrap.md), the optional
`credentials.lark_tenant_access_token` object contains exactly three strings:
`handle` (the derived token's name), `app_id`, and `app_secret_handle`
(the name of the mounted secret). Omission or `null` leaves the provider
disabled. Neither the secret nor the token belongs in the configuration.

The schema checks the shape offline. The loader also requires the two handles
to differ and limits the App ID to 256 **UTF-8 bytes**, not 256 characters.
Schema validation does not check mounted files, resolve credentials, or prove
an exchange will succeed.

## Scope and exclusions

The versioned `skill2workflow-service-0.2.0` document names the private files and workspaces used at startup.
Use `auth.access_file` for tenant roles and OIDC configuration, `runtime.adapters_file` for provider
profiles, and `runtime.notifications_file` for outbound subscriptions. The PostgreSQL extra reads a DSN
from `runtime.postgres_dsn_file`. Service Doctor checks the configured resources before startup.
[Workspace configuration](service-bootstrap.md) · [Doctor](service-doctor.md)
