# Operational Readiness Doctor

Loop 53 adds one read-only command for checking whether a self-hosted service
configuration is ready to start. Run it after `service-init`, after restoring
or upgrading state, and before changing a supervisor or reverse proxy to a new
workspace:

```bash
skill2workflow service-doctor --config /srv/skill2workflow/team-a/config/service.json --format text
```

The Doctor never starts the service, acquires the scheduler lease, creates a
database, writes a marker, or binds a long-lived listener. It does not modify
the configuration, token, credential directory, or state directory. The bind
probe uses the same loopback alias, socket reuse and listen behavior as service
startup. It closes the listener without serving requests. The result is
advisory: another process can still claim the address before service startup.

`--format text` shows each check with fixed guidance for failures, without
printing private configuration values, paths, or raw errors. It uses the
same checks and exit statuses as JSON. Omit the flag or use `--format json`
when parsing the existing result in a script.

## Result Contract

By default, the command writes one compact JSON object to stdout. Its fixed checks are
`config`, `auth`, `credentials`, `state`, and `bind`, in that order. Each check
contains only `id`, `status`, and `code`; it does not include configured paths,
token contents, connector credential values, workflow data, run identifiers,
or raw exception messages.

Example success:

```json
{
  "schema_version": "skill2workflow-service-doctor-result-0.1.0",
  "status": "ready",
  "checks": [
    {"id": "config", "status": "passed", "code": "valid"},
    {"id": "auth", "status": "passed", "code": "ready"},
    {"id": "credentials", "status": "passed", "code": "ready"},
    {"id": "state", "status": "passed", "code": "initializable"},
    {"id": "bind", "status": "passed", "code": "address_available"}
  ]
}
```

The command returns exit code `0` only when every check passes. It returns exit code `1`
with `status: "not_ready"` when any check fails. If configuration
cannot be loaded, `config` fails with `invalid` and dependent checks are
`skipped` with `blocked_by_config`.

Stable failure codes are deliberately coarse:

| Code | Operator action |
| --- | --- |
| `invalid` | Validate the versioned configuration or current SQLite state. |
| `unsafe_permissions` | Restrict the named runtime directory or token file to its owner. |
| `unsafe_path` | Replace a symbolic link or non-regular path with the documented file/directory type. |
| `oversized` | Replace the token file with one valid single-line value below 16 KiB. |
| `unavailable` | Restore the missing or unreadable provider. |
| `address_unavailable` | Stop the conflicting listener or select a different loopback port. |

The `state` check reports `initializable` for a secure empty workspace or a
current marker whose first service initialization has not completed. An
initialized state must pass current-layout identity, required database schema,
SQLite integrity, and workflow-artifact reference checks. Legacy or future
layouts remain fail-closed and require the documented upgrade path.

## Shared Startup Boundary

Doctor and `service` use the same token, credential-directory, state-directory,
layout, and integrity validation. Both reject symbolic-link token files,
path-replacement races while reading the token, token input above 16 KiB, and
state or credential directories accessible by group or others. The token is
read through one no-follow regular-file descriptor and is never printed.

The Doctor does not acquire the scheduler lease and therefore cannot prove that
this process will become the active instance. After startup, use `GET /readyz`
as the authoritative live readiness signal.

On one tested macOS 27.2 host using the system Python 3.9.6 and SQLite 3.54.0,
concurrent read-only and read-write connections to the same SQLite database in
one process intermittently produced `SQLITE_IOERR_LOCK` with `EBADF`. It was
observed during repeated metrics rendering in a single local service; the
scheduler failed closed and readiness remained unavailable. It was observed
in both the scheduling database and the run-state database; coordinating only
the scheduling database did not prevent the run-state failure. The error was
also reproduced outside Python in a standalone C test using the same system
SQLite library. The same test completed once without the error using another
local SQLite build; this does not establish that build is safe for production.
Reusing connections did not prevent the failure in the local mixed-read/write
test, so connection pooling alone should not be assumed to resolve it.
The underlying cause and impact on other environments remain unconfirmed. A 503
alone does not identify this issue. If readiness fails, preserve the state and
investigate the service runtime and storage before restarting. Do not bypass
read-only checks or change the database journal mode as an unqualified fix.
SQLite distinguishes [I/O errors from ordinary lock contention](https://www.sqlite.org/rescode.html).

For the reproduced Apple SQLite 3.54.0 source build, skill2workflow now
separates read-only and writable connection lifetimes for the same database
inside a process. Same-mode connections and different databases can still
overlap. A waiting mode is admitted in order; if it cannot acquire access
within five seconds, it fails closed before opening a connection. Actual
`mode=ro` access, SQLite's cross-process locks, the journal mode, and the
stopped-state backup protocol remain unchanged. The mitigation does not
apply to other SQLite clients or builds and does not repair storage faults.
Verify the running instance through readiness and deployment checks.

Use the optional installed probe to exercise mixed SQLite connections under
the Python runtime being investigated:

```bash
skill2workflow sqlite-lock-probe --iterations 1000
```

From a source checkout, `python3 scripts/sqlite_lock_probe.py --iterations 1000`
remains available and runs the same probe with that Python interpreter. The
installed command uses the interpreter in which `skill2workflow` is installed.

The probe uses a synthetic database in the runtime's default temporary
directory, not service state; that directory may be on a different filesystem.
To exercise a particular filesystem, supply an existing writable directory
on it, for example `--temp-dir /path/to/probe-parent`. The probe creates and
removes a private temporary subdirectory there; it does not open existing
databases. Choose a location with sufficient space and permissions. An
unavailable parent is reported as `probe_unavailable`, without its path.
Even on the same filesystem, the probe is not the service workload. It opens
unmanaged connections deliberately, so it can still expose the underlying
platform failure on a build where the service uses mode isolation.
Its JSON report identifies the Python and SQLite versions and source ID, completed
operations, integrity result, and a bounded error category without printing
paths or exception text. When available, SQLite's numeric error code determines
the I/O or lock-contention indicator. Otherwise, `indicator_source` identifies
an exact standard message used for the generic indicator. Message-based
classification does not identify an extended SQLite code or system errno;
`other_or_unknown` is not a diagnosis. `error_observed` reports a failure in the probe;
`probe_unavailable` means the probe could not complete. Both exit nonzero.
`no_failure_observed` describes only that run and is not a compatibility or
storage-safety guarantee. The probe does not replace Doctor or live readiness.

### WAL Read-Only Probe

Use a separate disposable check when a read-only command cannot open WAL
state, or when evaluating a Python/SQLite build for inspecting it:

```bash
skill2workflow sqlite-lock-probe --wal-read --temp-dir /path/to/probe-parent
```

Omit `--temp-dir` to use the runtime's temporary directory. This profile
creates two small synthetic databases. `cold_read` records whether the
native `-wal` and `-shm` sidecars exist before opening the first database
with `mode=ro`. `live_snapshot` pins a true read-only transaction on the
second database while an independent process commits a write. The check
verifies that the old snapshot stays stable, a new read sees the commit, and
SQLite integrity is `ok`. Both phases are reported even if the cold read
fails. The profile does not accept `--iterations`.

The separate [`sqlite-wal-read-probe-0.1.0` result](../schemas/sqlite-wal-read-probe-0.1.0.schema.json)
uses the same exit convention: zero only if both checks pass; one for an
observed failure or unavailable probe. The default mixed-connection command
and report are unchanged. The probe never opens service state and omits
paths and raw exception text.

On the reproduced Apple SQLite build, a cold WAL read failed before either
sidecar existed, even with a writable temporary parent. The live snapshot
passed with both sidecars managed by SQLite. A cold-only failure is not proof
of data corruption. Keep the database with its SQLite-managed sidecars and
recheck with a separately verified interpreter on the relevant filesystem.
Do not fabricate or remove sidecars, change a live database's journal mode,
or use `immutable` on live state. SQLite explains the [WAL read-only prerequisites](https://www.sqlite.org/wal.html#readonly).

## Running-Service Go-Live Check

`service-doctor` is a pre-start diagnostic: its `bind` check deliberately
verifies that the configured loopback address is available. Do not treat a
busy address from this command as a failure of an already-running service.
For post-start deployment verification, use the ordered read-only gate instead:

```bash
skill2workflow service-go-live-check \
  --config /srv/skill2workflow/team-a/config/service.json \
  --service-url http://127.0.0.1:8080 \
  --auth-token-file /srv/skill2workflow/team-a/secrets/ingress-token --format text
```

The gate reuses the same local safety checks while reporting only `bind` as
`skipped` with `running_service`; configuration, ingress authentication,
credential-directory, and state checks must still pass. It then checks the
fixed Probe before reading the protected operational-readiness endpoint. By
default it does not contact credential providers. The optional
`--verify-lark-tenant-credential` flag is the sole explicit Feishu China
provider preflight: it runs only after Doctor passes and short-circuits before
the Probe or protected token read when it is not ready. See the
[single-instance go-live checklist](go-live.md) for the complete operator
sequence.

## Evidence

Run the real CLI drill:

```bash
python3 scripts/service_doctor_smoke.py \
  --work-dir /tmp/skill2workflow-service-doctor-loop53
```

The drill proves a passing secure workspace, unchanged workspace content,
fixed check ordering, nonzero failure exits, unsafe permission detection, busy
address detection, and value redaction.
Use a dedicated work directory outside the checkout. The drill refuses unmarked
contents; `--no-reset` still requires a path that does not exist.

For configured workspaces, Doctor checks private access keys and pinned OIDC keys, tenant state and credential directories, adapter profiles, and notification policies. The report groups failures under the existing auth, credentials and state check IDs. These checks read local configuration without invoking providers or creating a tenant database.
