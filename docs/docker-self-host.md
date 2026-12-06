# Single-Service Docker Self-Hosting

This is one **Linux Docker Engine** deployment of one self-hosted,
single-tenant `skill2workflow` service. Docker host networking lets the
existing service keep its enforced `127.0.0.1` listener on the host. No port
is published. Docker Desktop, remote Docker daemons, Kubernetes, public
listeners, and multiple active service replicas are outside this path.

The image contains only the installed wheel and public packaged assets. The
build context uses an allowlist; configuration, SQLite state, and secrets are
never baked into the image. A short-lived initialization container creates
the workspace; the only long-running container is the service.
The image's wheel includes the same bundled example Skills and
[offline service configuration schema](service-config-boundary.md#validate-a-generated-configuration-offline)
as the ordinary Python installation. You do not need to mount a checkout to use them.

## Build and initialize

Run these Bash or Zsh commands as a **dedicated non-root Linux account** with
access to the local Docker Engine. Docker daemon access is host-privileged;
protect that account accordingly. Work from the repository root. The default
multi-stage build compiles the locked frontend directly from source. If the
workspace has already been prepared, BuildKit can reuse those checked bundles
with `--build-arg WORKSPACE=prepared`. The final image includes the same public
assets in both cases and runs without npm or Node.

```bash
umask 077
docker build --tag skill2workflow:0.1.0 .
install -d -m 0700 "$HOME/skill2workflow"
HOST_PARENT="$(realpath "$HOME/skill2workflow")"
HOST_ROOT="$HOST_PARENT/team-a"
S2W_USER="$(id -u):$(id -g)"

docker run --rm --network none --user "$S2W_USER" \
  --mount "type=bind,src=$HOST_PARENT,dst=/srv/skill2workflow" \
  skill2workflow:0.1.0 service-init \
  --root /srv/skill2workflow/team-a --host 127.0.0.1 --port 8080
```

`HOST_ROOT` must not already exist. Initialization generates a private ingress
token and config with container-absolute paths; it does not print the token.
For the built-in HTTP connector, add reviewed `--http-allowed-origin` values
to `service-init`. For the approved Feishu China credential, add the
non-secret `--lark-app-id` and `--lark-app-secret-handle` options, then place
the App Secret in the generated private connector directory using your secret
manager. Never pass a credential value as a CLI argument or Docker environment
variable.

Check the workspace before starting the service:

```bash
S2W_MOUNTS=(
  --mount "type=bind,src=$HOST_ROOT/config,dst=/srv/skill2workflow/team-a/config,readonly"
  --mount "type=bind,src=$HOST_ROOT/secrets,dst=/srv/skill2workflow/team-a/secrets,readonly"
  --mount "type=bind,src=$HOST_ROOT/backups,dst=/srv/skill2workflow/team-a/backups,readonly"
  --mount "type=bind,src=$HOST_ROOT/state,dst=/srv/skill2workflow/team-a/state"
)

docker run --rm --network host --user "$S2W_USER" --read-only \
  --cap-drop ALL --security-opt no-new-privileges \
  "${S2W_MOUNTS[@]}" skill2workflow:0.1.0 service-doctor \
  --config /srv/skill2workflow/team-a/config/service.json
```

Doctor must report `ready`. Keep the generated `config/` and `secrets/`
directories owner-only. Do not use a broad shared mount, a Docker socket mount,
or a second service instance against the same SQLite state. The SQLite timer
watcher uses the filesystem backing the writable state mount. Local ext4 supports
the native watcher. A shared filesystem such as virtiofs uses indexed checks.

## Start and verify

```bash
docker run --detach --name skill2workflow --restart unless-stopped \
  --network host --user "$S2W_USER" --read-only \
  --cap-drop ALL --security-opt no-new-privileges --pids-limit 128 \
  --stop-timeout 60 \
  --tmpfs /tmp:rw,nosuid,nodev,noexec,size=64m \
  "${S2W_MOUNTS[@]}" skill2workflow:0.1.0

docker exec skill2workflow skill2workflow service-wait \
  --config /srv/skill2workflow/team-a/config/service.json --timeout-seconds 60 &&
docker exec skill2workflow skill2workflow service-go-live-check \
  --config /srv/skill2workflow/team-a/config/service.json \
  --configured-instance
```

The wait uses the listener in the mounted configuration and runs only the
public probes. Require `status: "ready"` and `configured_instance.status:
"matched"` in the following go-live report. Run both inside the service
container so the second check sees the state mount actually in use. If the
wait fails, inspect the container's logs before allowing traffic. The go-live
check remains provider-free by default. Add
`--verify-lark-tenant-credential` only for an explicitly approved Feishu
credential preflight. This does not create a Feishu task.

Docker logs contain application diagnostics, not a secret-delivery channel.
Use the existing authenticated service API or the installed UI from the same
host. Cross-host access still requires an independently configured TLS reverse
proxy and firewall boundary. Do not replace `--network host` with `-p` and
change the service bind address to `0.0.0.0`.

## Persistence, updates, and recovery

`state/` is the sole writable runtime mount. `config/`, `secrets/`, and
`backups/` are read-only in the running container. The state is retained when
the container stops or is replaced. Stop the service before an offline state
backup, restore, or migration; use the documented [backup and restore](backup-restore.md)
and [state upgrade](upgrade-migration.md) procedures in a separate one-off
container with only the necessary explicit write mounts. Credential files
need an independent secure backup and rotation path; state backups do not
include them.

For one offline backup, stop the service and wait for `docker stop` to return.
The one-off command mounts SQLite state writable because the backup code must
take database locks; it mounts the backup parent writable to publish one new,
non-overwriting set. It mounts neither configuration nor credentials:

```bash
docker stop --time 60 skill2workflow
BACKUP_NAME="backup-$(date -u +%Y%m%dT%H%M%SZ)"
docker run --rm --network none --user "$S2W_USER" --read-only \
  --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /tmp:rw,nosuid,nodev,noexec,size=64m \
  --mount "type=bind,src=$HOST_ROOT/state,dst=/srv/skill2workflow/team-a/state" \
  --mount "type=bind,src=$HOST_ROOT/backups,dst=/srv/skill2workflow/team-a/backups" \
  skill2workflow:0.1.0 backup \
  --state-dir /srv/skill2workflow/team-a/state \
  --output-dir "/srv/skill2workflow/team-a/backups/$BACKUP_NAME"

docker run --rm --network none --user "$S2W_USER" --read-only \
  --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /tmp:rw,nosuid,nodev,noexec,size=64m \
  --mount "type=bind,src=$HOST_ROOT/backups,dst=/srv/skill2workflow/team-a/backups,readonly" \
  skill2workflow:0.1.0 backup-verify \
  --backup-dir "/srv/skill2workflow/team-a/backups/$BACKUP_NAME"
```

Require `status: "valid"` before copying the set to separately controlled,
encrypted storage. If backup or verification fails, do not resume traffic
until the state and failure have been reviewed. After a successful backup,
`docker start skill2workflow` restarts the original service; require `/readyz`
and the authenticated go-live check again.

For a recovery drill, restore into a **new** owner-only sibling directory. The
destination `state` child must not exist, and this does not switch the running
service to restored state:

```bash
install -d -m 0700 "$HOST_PARENT/restore-candidate"
docker run --rm --network none --user "$S2W_USER" --read-only \
  --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /tmp:rw,nosuid,nodev,noexec,size=64m \
  --mount "type=bind,src=$HOST_ROOT/backups,dst=/srv/skill2workflow/team-a/backups,readonly" \
  --mount "type=bind,src=$HOST_PARENT/restore-candidate,dst=/restore" \
  skill2workflow:0.1.0 restore \
  --backup-dir "/srv/skill2workflow/team-a/backups/$BACKUP_NAME" \
  --state-dir /restore/state \
  --require-clean-run-audit
```

Use an image built from the current checkout for this guard. The container
does not mount the original state or credentials, and has no network. An
audit difference or incomplete check leaves the candidate unpublished. For
investigation only, an ordinary restore can still be made into an isolated,
stopped directory; do not remove the guard to bypass a cutover refusal.

Review the restored state, then follow the [restore cutover contract](backup-restore.md)
before starting exactly one service against it. Stop the original container
first. A running container stays bound to the original directory if its host
path is renamed. Mount the restored `state/` at the same container path for
the new service and re-run readiness and authenticated go-live checks. Never overwrite the current
`state/` directory with a restore or start two containers on the same state.
Use the held-dispatch review below for the initial inspection before enabling
automatic recurring work.

### Review a restored service with recurring dispatch held

Traffic isolation alone does not stop background schedules. With an image
built from the current checkout, use a private configuration copy with
`runtime.recurring_dispatch_enabled: false` before starting the candidate.
This hold does not stop manual actions, recovery or deadline processing; it
is not a read-only mode. Keep clients isolated and the original service stopped
throughout the review.

The following one-off container creates only a new owner-only configuration
file. It has no network, state or credential mount, and leaves `service.json`
unchanged. Stop if creation fails; choose an unused filename rather than
overwriting an existing review configuration:

```bash
docker stop --time 60 skill2workflow
docker run --rm --network none --user "$S2W_USER" --read-only \
  --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /tmp:rw,nosuid,nodev,noexec,size=64m \
  --mount "type=bind,src=$HOST_ROOT/config,dst=/config" \
  --entrypoint python skill2workflow:0.1.0 -I -c '
import json, os
with open("/config/service.json", encoding="utf-8") as source:
    config = json.load(source)
config["runtime"]["recurring_dispatch_enabled"] = False
fd = os.open("/config/recovery-held.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w", encoding="utf-8") as destination:
    json.dump(config, destination)
'
```

Keep the container-absolute paths in that copy unchanged. Select the restored
state through its host bind mount, not by rewriting the state directory inside
the configuration. Use an unused container name and disable automatic restart
for this temporary review:

```bash
RECOVERY_MOUNTS=(
  --mount "type=bind,src=$HOST_ROOT/config,dst=/srv/skill2workflow/team-a/config,readonly"
  --mount "type=bind,src=$HOST_ROOT/secrets,dst=/srv/skill2workflow/team-a/secrets,readonly"
  --mount "type=bind,src=$HOST_ROOT/backups,dst=/srv/skill2workflow/team-a/backups,readonly"
  --mount "type=bind,src=$HOST_PARENT/restore-candidate/state,dst=/srv/skill2workflow/team-a/state"
)
docker run --detach --name skill2workflow-recovery --restart no \
  --network host --user "$S2W_USER" --read-only \
  --cap-drop ALL --security-opt no-new-privileges --pids-limit 128 \
  --stop-timeout 60 --tmpfs /tmp:rw,nosuid,nodev,noexec,size=64m \
  "${RECOVERY_MOUNTS[@]}" skill2workflow:0.1.0 service \
  --config /srv/skill2workflow/team-a/config/recovery-held.json

docker exec skill2workflow-recovery skill2workflow service-wait \
  --config /srv/skill2workflow/team-a/config/recovery-held.json --timeout-seconds 60 &&
docker exec skill2workflow-recovery skill2workflow service-go-live-check \
  --config /srv/skill2workflow/team-a/config/recovery-held.json \
  --configured-instance --require-recurring-dispatch-held --require-clean-run-audit
```

Require `status: "ready"`, a matched configured instance, confirmed
`recurring_dispatch.status: "held"`, and a clean run-audit result. A file edit
alone is not evidence that the process loaded the hold. Older images that
cannot confirm it must fail this required check; do not retry without the
guard. Review due definitions, cursors and uncertain effects before resuming.

Resume only through an explicit configuration change and restart: stop and
remove the review container, retaining its bind-mounted state; set only the
private copy's dispatch flag to `true`; then recreate exactly one container
with that configuration and the reviewed recovery mounts. Keep the original
container stopped and recheck readiness and authenticated go-live after the
restart. Apply the intended setting to every possible standby too. Resuming
may dispatch due work immediately; it does not promise exactly-once provider
effects or reconcile uncertain prior outcomes.

### Update the image

To update, build and qualify the new image with a separate disposable workspace
first. Then stop the old service and take a verified offline backup before
running a one-off Doctor from the new image against the actual mounted
workspace. Doctor probes the configured port, so the old service must remain
stopped during this check. Doctor must report `ready` before removing the old container
and starting **one** new service container from the reviewed image. If Doctor
fails, retain the stopped old container and review the failure before proceeding.
Keep the old image and the verified offline backup until readiness,
authenticated go-live checks, and recovery checks pass.
Never start old and new images concurrently on the same workspace. The
application does not promise exactly-once external effects, automatic
reconciliation, or rollback of provider requests.

The Linux container smoke gate builds this Dockerfile, initializes a fresh
workspace, passes Doctor and runs the installed readiness wait and go-live
check. It verifies actual container mounts and user identity, proves offline
backup/verification/fresh restore, restarts the original service, then starts
the restored state separately and requires authenticated go-live while
verifying the original SQLite files stay unchanged:

```bash
python3 scripts/docker_service_smoke.py
```

Run the gate as a non-root Linux operator with access to a trusted local
Docker Engine Unix socket. Before building, it checks the effective Docker
endpoint and refuses TCP or SSH endpoints (including loopback TCP), missing
sockets, Docker Desktop, and non-Linux daemons. A named context is fine if it
selects the local socket. Do not use a Unix socket that forwards to another host.
The build uses the selected Engine's built-in builder; the gate pins all Docker
commands, including cleanup, to the checked socket without changing your Docker
configuration. If the socket changes or disappears during the exercise, the
gate fails rather than switching engines; disposable artifacts may be left on
the original Engine for inspection.

The gate also points a one-off check at the restored listener using the same
config and token, but mounts the original state. This must return
`configured_instance.status: "mismatch"`, not merely a generic failure.
The one-off check does not start another service; the original SQLite
databases, any nonempty WAL files, and the original workflow artifact are
compared again afterwards.

Before taking the backup, the gate publishes a fixed, effect-free workflow
with its expected checksum and starts a run that waits for human approval.
Both the original restart and the restored service must preserve the workflow
checksum, exact trigger receipt, single run, and original waiting event.
The gate then approves that synthetic run **only on the restored copy** using
the observed waiting sequence. It checks that the same run completes without
creating another run and that the historical trigger receipt still matches.
The guarded restore must accept that clean backup. The gate also creates a
separate synthetic backup with a durable run but missing audit evidence. It
must pass ordinary backup verification, then fail the guarded container restore
with no destination or staging directory left behind. No original SQLite
database or workflow artifact is changed by either restore check.

After those checks, the gate adds one due, effect-free schedule only to the
isolated restored copy. It confirms the loaded hold and clean audit, then
observes an unchanged schedule revision/cursor, no dispatch and no new run
across multiple normal worker polls. An explicitly enabled restart must
dispatch that same occurrence once into a distinct run that still waits for
human approval; it does not prove a business outcome or exactly-once provider
effects. Editing the enabled configuration to false without restarting must
produce the specific loaded-`enabled` refusal, with later checks not performed.
All original checks and original SQLite/workflow comparisons remain in the
18-check drill. Private review copies never replace the normal configuration.
