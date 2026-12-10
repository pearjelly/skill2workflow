# Service Ingress-Token Rotation

The self-hosted service uses one owner-only Bearer token file. Loop 89 adds a
local, atomic rotation command so an operator can replace that credential
without editing configuration, printing the token, or restarting the service.

```bash
skill2workflow service-token-rotate \
  --config /srv/skill2workflow/config/service.json
```

The command acquires an exclusive, nonblocking lock on the private token
directory, then reads and validates the configured token file. It creates a
new cryptographically random token in the same directory and publishes it
with an atomic `os.replace` after rechecking the original file identity and
metadata. The replacement remains owner-only (`0600`), and the parent must
remain a private, non-symlink directory. The old token is not returned and is
invalid on the next request. The running service checks file identity and permissions per request,
so no restart is required.

Use a trusted, stable local directory on a host that supports directory locks
and directory-relative publication. On Linux and macOS the lock is on the
directory itself, so no lock file needs removal. If another rotation holds
the directory lock, the command reports `service auth token rotation is already in progress`
and exits without replacing the token. Coordinate the handoff with the other
operator before attempting a separate rotation. There is no unlocked fallback
and the lock does not coordinate external writers that do not use this command.

If the directory sync fails after the replacement, the command reports that
the token was already replaced but durability could not be confirmed. A
change to the visible directory at publication is also reported separately.
Inspect the current protected file and service before retrying; a failure exit
does not mean the old token is still valid. Do not rename the directory while
a rotation is running.

If a request overlaps rotation and the token changes during the file read,
authentication fails closed for that request. A subsequent request can use the
new token. Rotation does not undo a request that already passed authentication
and is executing; if a decision outcome is uncertain, inspect the run and audit
evidence before submitting another decision.

The command prints only this fixed result shape:

```json
{
  "schema_version": "skill2workflow-service-token-rotation-result-0.1.0",
  "status": "rotated",
  "token_file": "/srv/skill2workflow/secrets/ingress-token"
}
```

The token value never appears in stdout, stderr, configuration, audit events,
or repository evidence. Read the protected file through the operator's secret
handling mechanism when updating a reverse proxy, scraper, or CLI environment.
Treat rotation as a local filesystem operation and coordinate consumers so the
old token is replaced everywhere before it is discarded.

The command is deliberately not a remote API: making credential replacement a
remote request would make a lost response ambiguous and could strand the only
operator credential. It also does not manage multiple active tokens, expiry,
OAuth, RBAC, external secret managers, or service-manager reloads.

Run the focused checks with:

```bash
PYTHONPATH=src python3 -m unittest \
  tests.test_service_bootstrap.ServiceBootstrapTests.test_rotate_replaces_valid_token_atomically_without_returning_secret \
  tests.test_service_bootstrap.ServiceBootstrapTests.test_rotate_rejects_unsafe_or_invalid_inputs_without_mutating_old_token \
  tests.test_service_bootstrap.ServiceBootstrapTests.test_rotate_fails_closed_when_token_path_changes_during_generation \
  tests.test_service.RuntimeServiceTests.test_business_routes_require_rotatable_bearer_auth_and_write_compact_audit \
  -v
```
