#!/usr/bin/env python3
"""Build and exercise the Linux single-service Docker deployment boundary."""

from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional


REPO_ROOT = Path(__file__).resolve().parents[1]
CONTAINER_ROOT = "/srv/skill2workflow/team-a"
_RECOVERY_WORKFLOW_ID = "workflow_docker_recovery_smoke"
_RECOVERY_WORKFLOW_VERSION = "0.1.0"
_RECOVERY_GATE = "review"
_RECOVERY_SCHEDULE_ID = "schedule_docker_recovery_hold"


def _docker_cli(*args: str, environment: dict[str, str], endpoint: Optional[str] = None,
                timeout: int = 300, expected_exit_code: int = 0,
                expected_stderr: Optional[str] = None) -> str:
    target = [] if endpoint is None else ["--host", endpoint]
    try:
        result = subprocess.run(
            ["docker", *target, *args], env=environment, capture_output=True, text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"Docker command timed out: {args[0]}") from None
    except (OSError, UnicodeError):
        raise RuntimeError(f"Could not run Docker command: {args[0]}") from None
    if result.returncode != expected_exit_code:
        raise RuntimeError(f"Docker command failed: {args[0]}")
    if expected_stderr is not None and result.stderr.strip() != expected_stderr:
        raise RuntimeError(f"Docker command did not report the expected refusal: {args[0]}")
    return result.stdout.strip()


def _socket_identity(path: Path) -> Optional[tuple[int, int]]:
    try:
        info = path.lstat()
    except OSError:
        return None
    return (info.st_dev, info.st_ino) if stat.S_ISSOCK(info.st_mode) else None


@dataclass(frozen=True)
class _LocalDocker:
    socket_path: Path
    identity: tuple[int, int]
    environment: dict[str, str]

    def __call__(self, *args: str, expected_exit_code: int = 0, timeout: int = 300,
                 expected_stderr: Optional[str] = None) -> str:
        if _socket_identity(self.socket_path) != self.identity:
            raise RuntimeError("Docker socket changed after preflight; refusing to use a different daemon")
        return _docker_cli(
            *args, environment=self.environment, endpoint=f"unix://{self.socket_path}",
            expected_exit_code=expected_exit_code, timeout=timeout, expected_stderr=expected_stderr,
        )

    def cleanup(self, *args: str) -> None:
        try:
            self(*args, timeout=30)
        except RuntimeError:
            # Best effort for uniquely named fixtures, never on a different engine.
            pass


def _socket_path_supported(path: str) -> bool:
    # Docker trims the host argument. Never stat a socket whose path would be
    # interpreted differently when passed back to the CLI.
    return (path.startswith("/") and path == path.rstrip() and "://" not in path
            and all(ord(char) >= 32 and ord(char) != 127 for char in path))


def _select_local_docker() -> _LocalDocker:
    original_environment = dict(os.environ)
    # Inspecting the active context is local metadata, not a daemon request.
    # Let Docker itself resolve precedence between its context and host settings.
    selected = _docker_cli(
        "context", "inspect", "--format", '{{json (index .Endpoints "docker").Host}}',
        environment=original_environment, timeout=10,
    )
    refusal = "Docker smoke requires an existing local Unix socket for the selected Docker endpoint"
    try:
        endpoint = json.loads(selected)
        if not isinstance(endpoint, str) or not endpoint.startswith("unix://"):
            raise ValueError
        path = endpoint[len("unix://"):]
        if not _socket_path_supported(path):
            raise ValueError
        resolved = Path(path).resolve(strict=True)
        if not _socket_path_supported(str(resolved)):
            raise ValueError
    except (ValueError, OSError, RuntimeError, RecursionError):
        raise RuntimeError(refusal) from None
    identity = _socket_identity(resolved)
    if identity is None:
        raise RuntimeError(refusal)

    environment = original_environment.copy()
    for name in ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_TLS", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH", "BUILDKIT_HOST"):
        environment.pop(name, None)
    # `--host` selects the default context. Pin its built-in builder too,
    # even for clients that would honor a separately selected Buildx builder.
    environment["BUILDX_BUILDER"] = "default"
    docker = _LocalDocker(resolved, identity, environment)
    engine = docker("info", "--format", "{{.OSType}}\n{{.OperatingSystem}}", timeout=10).splitlines()
    if (len(engine) != 2 or engine[0] != "linux" or not engine[1].strip()
            or "docker desktop" in engine[1].casefold()):
        raise RuntimeError("Docker smoke requires a native Linux Docker Engine, not Docker Desktop or a non-Linux daemon")
    return docker


def _user_args() -> list[str]:
    return ["--user", f"{os.getuid()}:{os.getgid()}"]


def _runtime_args(workspace: Path, *, state_dir: Optional[Path] = None) -> list[str]:
    args = [
        "--network", "host",
        "--read-only",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--pids-limit", "128",
        "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=64m",
        *_user_args(),
    ]
    for name in ("config", "secrets", "backups", "state"):
        source = state_dir if name == "state" and state_dir is not None else workspace / name
        args.extend(
            [
                "--mount",
                f"type=bind,src={source},dst={CONTAINER_ROOT}/{name}"
                + ("" if name == "state" else ",readonly"),
            ]
        )
    return args


def _offline_runtime_args() -> list[str]:
    return [
        "--network", "none",
        "--read-only",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=64m",
        *_user_args(),
    ]


def _offline_args(workspace: Path, *, writable_backup: bool, include_state: bool,
                  state_dir: Optional[Path] = None) -> list[str]:
    args = [
        *_offline_runtime_args(),
        "--mount",
        f"type=bind,src={workspace / 'backups'},dst={CONTAINER_ROOT}/backups"
        + ("" if writable_backup else ",readonly"),
    ]
    if include_state:
        args.extend([
            "--mount",
            f"type=bind,src={state_dir or workspace / 'state'},dst={CONTAINER_ROOT}/state",
        ])
    return args


def _restore_offline_candidate(
    docker: Callable[..., str], image: str, workspace: Path, backup_dir: str, parent: Path,
    *, guarded: bool = True, expect_audit_difference: bool = False,
) -> Optional[Path]:
    options = {}
    if expect_audit_difference:
        if not guarded:
            raise ValueError("expected audit refusal requires the restore guard")
        options = {"expected_exit_code": 1,
                   "expected_stderr": "restore found run audit differences; destination not published"}
    raw = docker(
        "run", "--rm", *_offline_args(workspace, writable_backup=False, include_state=False),
        "--mount", f"type=bind,src={parent},dst=/restore",
        image, "restore", "--backup-dir", backup_dir, "--state-dir", "/restore/state",
        *(["--require-clean-run-audit"] if guarded else []), **options,
    )
    state = parent / "state"
    if expect_audit_difference:
        if raw or any(parent.iterdir()):
            raise RuntimeError("Docker audit refusal left a restore candidate")
        return None
    if json.loads(raw).get("status") != "restored" or not state.is_dir():
        raise RuntimeError("Docker offline restore did not complete")
    return state


def _exercise_audit_gap_restore(docker: Callable[..., str], image: str, workspace: Path,
                                parent: Path, backup_dir: str, run_id: str) -> None:
    """Create a separate synthetic split-commit fixture, never on the original state."""
    clone_parent = parent / "audit-gap-source"
    clone_parent.mkdir(mode=0o700)
    _restore_offline_candidate(docker, image, workspace, backup_dir, clone_parent, guarded=False)
    clone_state = clone_parent / "state"
    docker(
        "run", "--rm", "--entrypoint", "python", *_offline_runtime_args(),
        "--mount", f"type=bind,src={clone_state},dst=/fixture-state",
        image, "-I", "-c", (
            "import sys; from pathlib import Path; from skill2workflow.storage import SqliteRunStore; "
            "store=SqliteRunStore(Path('/fixture-state')); run=store.load(sys.argv[1]); "
            "assert run['status']=='waiting'; store.save(dict(run, run_id='run_docker_audit_gap'))"
        ), run_id,
    )
    gap_backup = f"{CONTAINER_ROOT}/backups/smoke-audit-gap"
    created = json.loads(docker(
        "run", "--rm", *_offline_args(workspace, writable_backup=True, include_state=True, state_dir=clone_state),
        image, "backup", "--state-dir", f"{CONTAINER_ROOT}/state", "--output-dir", gap_backup,
    ))
    verified = json.loads(docker(
        "run", "--rm", *_offline_args(workspace, writable_backup=False, include_state=False),
        image, "backup-verify", "--backup-dir", gap_backup,
    ))
    if created.get("status") != "created" or verified.get("status") != "valid":
        raise RuntimeError("Docker audit gap fixture was not a valid backup")
    rejected_parent = parent / "audit-gap-rejected"
    rejected_parent.mkdir(mode=0o700)
    _restore_offline_candidate(docker, image, workspace, gap_backup, rejected_parent, expect_audit_difference=True)


def _available_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def _require_configured_service_wait(docker: Callable[..., str], container: str, *,
                                     config_file: Optional[str] = None) -> None:
    """Exercise the installed startup wait inside the service's namespace."""
    output = docker(
        "exec", container, "skill2workflow", "service-wait", "--config",
        config_file or f"{CONTAINER_ROOT}/config/service.json", "--timeout-seconds", "25",
        "--poll-interval-seconds", "0.25", timeout=35,
    )
    try:
        report = json.loads(output)
    except (ValueError, RecursionError):
        raise RuntimeError("Docker configured service wait returned an invalid report") from None
    if report != {
        "schema_version": "skill2workflow-service-probe-0.1.0", "status": "ready",
        "health": {"status": "ok", "http_status": 200},
        "readiness": {"status": "ready", "http_status": 200},
    }:
        raise RuntimeError("Docker configured service wait did not confirm readiness")


def _verify_container_boundary(docker: Callable[..., str], container: str, *,
                               expected_state_source: Optional[Path] = None) -> None:
    details = json.loads(docker("inspect", container))[0]
    if details["HostConfig"]["NetworkMode"] != "host":
        raise RuntimeError("Docker service lost host networking")
    if not details["HostConfig"]["ReadonlyRootfs"]:
        raise RuntimeError("Docker service root filesystem is writable")
    if details["Config"]["User"] != f"{os.getuid()}:{os.getgid()}":
        raise RuntimeError("Docker service is not running as the operator account")
    mounts = {
        mount["Destination"]: mount
        for mount in details["Mounts"]
        if mount["Type"] == "bind"
    }
    expected = {
        f"{CONTAINER_ROOT}/{name}": name == "state"
        for name in ("config", "secrets", "backups", "state")
    }
    if {destination: mount["RW"] for destination, mount in mounts.items()} != expected:
        raise RuntimeError("Docker service mount write boundary changed")
    if expected_state_source is not None:
        actual_source = Path(mounts[f"{CONTAINER_ROOT}/state"]["Source"]).resolve()
        if actual_source != expected_state_source.resolve():
            raise RuntimeError("Docker restored state mount source changed")


def _sqlite_checksums(state_dir: Path) -> dict[str, str]:
    checksums = {}
    for path in sorted((*state_dir.glob("*.sqlite3"), *state_dir.glob("*.sqlite3-wal"))):
        contents = path.read_bytes()
        # A read-only check can create transient sidecars. An empty WAL has
        # no durable data; any nonempty WAL must be preserved as well.
        if contents or not path.name.endswith("-wal"):
            checksums[path.name] = hashlib.sha256(contents).hexdigest()
    return checksums


def _require_configured_go_live(docker: Callable[..., str], *docker_command: str, expect_match: bool = True,
                                config_file: Optional[str] = None) -> None:
    """Require evidence of the exact workspace, not just a ready port and token."""
    output = docker(
        *docker_command, "service-go-live-check", "--config", config_file or f"{CONTAINER_ROOT}/config/service.json",
        "--configured-instance", expected_exit_code=0 if expect_match else 1,
    )
    try:
        report = json.loads(output)
    except (ValueError, RecursionError):
        raise RuntimeError("Docker configured workspace gate returned an invalid report") from None
    expected_statuses = {
        "local_doctor": "ready",
        "service_probe": "ready",
        "operational_readiness": "ready" if expect_match else "not_checked",
    }
    if (
        not isinstance(report, dict)
        or report.get("schema_version") != "skill2workflow-go-live-check-0.1.0"
        or report.get("status") != ("ready" if expect_match else "not_ready")
        or report.get("configured_instance") != {"status": "matched" if expect_match else "mismatch"}
        or any(not isinstance(report.get(key), dict) or report[key].get("status") != status
               for key, status in expected_statuses.items())
    ):
        raise RuntimeError("Docker configured workspace gate did not prove the expected result")


def _verify_restored_workspace(docker: Callable[..., str], container: str, image: str, original_workspace: Path) -> None:
    _require_configured_go_live(docker, "exec", container, "skill2workflow")
    # Same host listener, config and token as the restored service, but the
    # inspection command mounts the original state. Doctor may need transient
    # SQLite sidecars; the caller also checks durable SQLite bytes afterwards.
    _require_configured_go_live(
        docker, "run", "--rm", *_runtime_args(original_workspace), image, expect_match=False,
    )


@dataclass(frozen=True)
class _WaitingRecoveryRun:
    checksum: str
    receipt: dict[str, object]
    waiting_sequence: int


def _write_waiting_recovery_workflow(path: Path) -> str:
    """Stage a fixed, effect-free fixture; never approve a user-supplied draft."""
    workflow = {
        "schema_version": "0.1.0",
        "workflow": {
            "id": _RECOVERY_WORKFLOW_ID, "name": "Docker recovery smoke",
            "version": _RECOVERY_WORKFLOW_VERSION, "status": "draft",
        },
        "entry": "start",
        "nodes": [
            {"id": "start", "type": "start", "title": "Start", "on_success": _RECOVERY_GATE},
            {"id": _RECOVERY_GATE, "type": "human_gate", "title": "Review synthetic fixture",
             "on_success": "end", "on_failure": "failed", "connector": {"id": "manual", "kind": "manual"}},
            {"id": "end", "type": "end", "title": "End"},
            {"id": "failed", "type": "failure", "title": "Rejected"},
        ],
        "edges": [
            {"id": "start_review", "from": "start", "to": _RECOVERY_GATE},
            {"id": "review_end", "from": _RECOVERY_GATE, "to": "end"},
            {"id": "review_failed", "from": _RECOVERY_GATE, "to": "failed"},
        ],
    }
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as handle:
        json.dump(workflow, handle)
    published = {**workflow, "workflow": {**workflow["workflow"], "status": "published"}}
    canonical = json.dumps(published, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _recovery_state_checksums(state_dir: Path) -> dict:
    artifact = state_dir / "workflows" / _RECOVERY_WORKFLOW_ID / f"{_RECOVERY_WORKFLOW_VERSION}.json"
    return {
        "databases": _sqlite_checksums(state_dir),
        "fixture_artifact": hashlib.sha256(artifact.read_bytes()).hexdigest(),
    }


def _fixture_auth(port: int, token_file: str) -> tuple[str, ...]:
    return ("--service-url", f"http://127.0.0.1:{port}", "--auth-token-file", token_file)


def _fixture_trigger(auth: tuple[str, ...]) -> tuple[str, ...]:
    return ("service-trigger", _RECOVERY_WORKFLOW_ID, "--version", _RECOVERY_WORKFLOW_VERSION,
            "--idempotency-key", "before-backup", "--source", "docker-recovery-smoke", *auth)


def _fixture_json(cli: Callable[..., str], *arguments: str) -> dict:
    try:
        report = json.loads(cli(*arguments))
    except (ValueError, RecursionError):
        raise RuntimeError("Docker recovery fixture returned an invalid report") from None
    if not isinstance(report, dict):
        raise RuntimeError("Docker recovery fixture returned an invalid report")
    return report


def _waiting_sequence(cli: Callable[..., str], run_id: str, auth: tuple[str, ...]) -> int:
    review = _fixture_json(cli, "service-approval-review", run_id, "--format", "json", *auth)
    sequence = review.get("waiting_event_sequence")
    if (
        review.get("status") != "ready_for_review"
        or review.get("run") != {"run_id": run_id, "workflow_id": _RECOVERY_WORKFLOW_ID,
                                 "workflow_version": _RECOVERY_WORKFLOW_VERSION, "status": "waiting",
                                 "current_node": _RECOVERY_GATE}
        or type(sequence) is not int or not 1 <= sequence <= 1_000_000_000
    ):
        raise RuntimeError("Docker recovery fixture did not preserve its waiting gate")
    return sequence


def _seed_waiting_recovery_run(
    cli: Callable[..., str], workflow_file: str, expected_checksum: str, port: int, token_file: str,
) -> _WaitingRecoveryRun:
    auth = _fixture_auth(port, token_file)
    release = _fixture_json(
        cli, "service-workflow-publish", workflow_file, "--expected-candidate-checksum", expected_checksum, *auth,
    )
    checksum = release.get("checksum")
    if (
        (release.get("workflow_id"), release.get("version"), release.get("status"))
        != (_RECOVERY_WORKFLOW_ID, _RECOVERY_WORKFLOW_VERSION, "published")
        or checksum != expected_checksum
    ):
        raise RuntimeError("Docker recovery fixture publication was not confirmed")
    receipt = _fixture_json(cli, *_fixture_trigger(auth))
    run_id = receipt.get("run_id")
    if (
        (receipt.get("workflow_id"), receipt.get("workflow_version"), receipt.get("run_status"))
        != (_RECOVERY_WORKFLOW_ID, _RECOVERY_WORKFLOW_VERSION, "waiting")
        or not isinstance(run_id, str) or not re.fullmatch(r"run_[A-Za-z0-9_-]{1,123}", run_id)
    ):
        raise RuntimeError("Docker recovery fixture did not start a waiting run")
    return _WaitingRecoveryRun(checksum, receipt, _waiting_sequence(cli, run_id, auth))


def _require_fixture_receipt(cli: Callable[..., str], fixture: _WaitingRecoveryRun, auth: tuple[str, ...]) -> None:
    if _fixture_json(cli, *_fixture_trigger(auth), "--receipt-only") != fixture.receipt:
        raise RuntimeError("Docker recovery fixture saved trigger receipt changed")


def _require_single_fixture_run(cli: Callable[..., str], fixture: _WaitingRecoveryRun, status: str,
                                auth: tuple[str, ...]) -> None:
    runs = _fixture_json(cli, "service-runs", *auth).get("runs")
    if (
        not isinstance(runs, list) or len(runs) != 1 or not isinstance(runs[0], dict)
        or (runs[0].get("run_id"), runs[0].get("status")) != (fixture.receipt["run_id"], status)
    ):
        raise RuntimeError("Docker recovery fixture did not preserve the single expected run")


def _verify_waiting_recovery_run(cli: Callable[..., str], fixture: _WaitingRecoveryRun, port: int, token_file: str) -> None:
    auth = _fixture_auth(port, token_file)
    inventory = _fixture_json(cli, "service-workflows", *auth)
    if inventory.get("versions") != [{"workflow_id": _RECOVERY_WORKFLOW_ID, "version": _RECOVERY_WORKFLOW_VERSION,
                                      "status": "published", "aliases": [], "checksum": fixture.checksum}]:
        raise RuntimeError("Docker recovery fixture published workflow changed")
    _require_fixture_receipt(cli, fixture, auth)
    if _waiting_sequence(cli, str(fixture.receipt["run_id"]), auth) != fixture.waiting_sequence:
        raise RuntimeError("Docker recovery fixture waiting sequence changed")
    _require_single_fixture_run(cli, fixture, "waiting", auth)


def _complete_restored_recovery_run(cli: Callable[..., str], fixture: _WaitingRecoveryRun, port: int, token_file: str) -> None:
    _verify_waiting_recovery_run(cli, fixture, port, token_file)
    auth = _fixture_auth(port, token_file)
    run_id = str(fixture.receipt["run_id"])
    result = _fixture_json(cli, "service-resume", run_id, "--expected-waiting-sequence", str(fixture.waiting_sequence), *auth)
    if (result.get("run_id"), result.get("status")) != (run_id, "completed"):
        raise RuntimeError("Docker restored fixture did not complete the same guarded run")
    _require_fixture_receipt(cli, fixture, auth)
    _require_single_fixture_run(cli, fixture, "completed", auth)


def _write_dispatch_review_config(workspace: Path, name: str, *, enabled: bool) -> str:
    """Copy fixture configuration without changing its normal startup file."""
    if Path(name).name != name or name == "service.json" or type(enabled) is not bool:
        raise ValueError("invalid Docker review configuration")
    config = json.loads((workspace / "config" / "service.json").read_text(encoding="utf-8"))
    config["runtime"]["recurring_dispatch_enabled"] = enabled
    target = workspace / "config" / name
    with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as stream:
        json.dump(config, stream)
    return f"{CONTAINER_ROOT}/config/{name}"


def _seed_restored_due_schedule(docker: Callable[..., str], image: str, state: Path) -> dict:
    """Add only an effect-free synthetic occurrence to the isolated restored copy."""
    raw = docker(
        "run", "--rm", "--entrypoint", "python", *_offline_runtime_args(),
        "--mount", f"type=bind,src={state},dst=/fixture-state", image, "-I", "-c", (
            "import json; from pathlib import Path; from datetime import datetime,timedelta,timezone; "
            "from skill2workflow.schedules import RecurringScheduleStore; "
            "store=RecurringScheduleStore(Path('/fixture-state')); "
            "start=(datetime.now(timezone.utc).replace(microsecond=0)-timedelta(seconds=30)).isoformat(); "
            "store.add({'schema_version':'skill2workflow-schedule-0.2.0','schedule':{"
            f"'id':'{_RECOVERY_SCHEDULE_ID}','workflow_id':'{_RECOVERY_WORKFLOW_ID}',"
            f"'version':'{_RECOVERY_WORKFLOW_VERSION}',"
            "'starts_at':start,'interval_seconds':3600,'missed_run_policy':'latest'},'trigger':{'input':{}}}); "
            f"print(json.dumps(store.get_edit_state('{_RECOVERY_SCHEDULE_ID}')))"
        ),
    )
    try:
        expected = json.loads(raw)
        due = datetime.fromisoformat(expected["next_run_at"].replace("Z", "+00:00"))
        if (expected["schedule_id"] != _RECOVERY_SCHEDULE_ID or expected["workflow_id"] != _RECOVERY_WORKFLOW_ID
                or expected["workflow_version"] != _RECOVERY_WORKFLOW_VERSION or expected["enabled"] is not True
                or due.tzinfo is None or due > datetime.now(timezone.utc)):
            raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise RuntimeError("Docker recovery schedule fixture was not confirmed due") from None
    return expected


def _require_dispatch_mode(docker: Callable[..., str], container: str, config_file: str, *,
                           mode: str, expected_runs: int) -> None:
    if mode not in ("held", "enabled"):
        raise ValueError("invalid Docker dispatch mode expectation")
    raw = docker(
        "exec", container, "skill2workflow", "service-go-live-check", "--config", config_file,
        "--configured-instance", "--require-recurring-dispatch-held", "--require-clean-run-audit",
        expected_exit_code=0 if mode == "held" else 1,
    )
    try:
        report = json.loads(raw)
        audit = report.get("run_audit", {})
        valid = (
            report.get("schema_version") == "skill2workflow-go-live-check-0.1.0"
            and report.get("status") == ("ready" if mode == "held" else "not_ready")
            and report.get("configured_instance") == {"status": "matched"}
            and report.get("recurring_dispatch") == {"status": mode}
            and all(report.get(key, {}).get("status") == "ready"
                    for key in ("local_doctor", "service_probe"))
            and report.get("operational_readiness", {}).get("status") == ("ready" if mode == "held" else "not_checked")
            and (audit == {"status": "clean", "checked_runs": expected_runs, "attention_runs": 0}
                 if mode == "held" else audit.get("status") == "not_checked")
        )
    except (ValueError, TypeError, AttributeError, RecursionError):
        valid = False
    if not valid:
        raise RuntimeError("Docker dispatch mode gate did not prove the expected loaded setting")


def _due_dispatches(cli: Callable[..., str], auth: tuple[str, ...]) -> list:
    report = _fixture_json(cli, "service-recurring-dispatches", "--schedule-id", _RECOVERY_SCHEDULE_ID, *auth)
    dispatches = report.get("dispatches")
    window, summary = report.get("window", {}), report.get("summary", {})
    if (report.get("schema_version") != "skill2workflow-recurring-schedule-dispatch-list-0.1.0"
            or report.get("schedule_id") != _RECOVERY_SCHEDULE_ID or not isinstance(dispatches, list)
            or window.get("truncated") is not False
            or any(type(value) is not int or value != len(dispatches)
                   for value in (window.get("total"), window.get("returned"), summary.get("total")))):
        raise RuntimeError("Docker due schedule dispatch evidence is incomplete")
    return dispatches


def _require_held_due_schedule(cli: Callable[..., str], expected: dict, fixture: _WaitingRecoveryRun,
                               auth: tuple[str, ...]) -> None:
    if _fixture_json(cli, "service-recurring-schedule-get", _RECOVERY_SCHEDULE_ID, *auth) != expected:
        raise RuntimeError("Docker held due schedule changed its revision or cursor")
    if _due_dispatches(cli, auth):
        raise RuntimeError("Docker held due schedule was dispatched")
    _require_single_fixture_run(cli, fixture, "completed", auth)


def _require_resumed_due_schedule(cli: Callable[..., str], expected: dict, fixture: _WaitingRecoveryRun,
                                  auth: tuple[str, ...]) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        dispatches = _due_dispatches(cli, auth)
        if len(dispatches) > 1 or any(item.get("status") not in ("claimed", "completed") for item in dispatches):
            raise RuntimeError("Docker resumed due schedule did not dispatch exactly once")
        if dispatches and dispatches[0].get("status") == "completed":
            dispatch = dispatches[0]
            run_id = dispatch.get("run_id")
            if (dispatch.get("scheduled_for") != expected["next_run_at"]
                    or dispatch.get("schedule_id") != _RECOVERY_SCHEDULE_ID
                    or not isinstance(run_id, str) or not run_id or run_id == fixture.receipt["run_id"]):
                raise RuntimeError("Docker resumed due schedule changed its occurrence or run")
            current = _fixture_json(cli, "service-recurring-schedule-get", _RECOVERY_SCHEDULE_ID, *auth)
            if (not current.get("next_run_at") or current["next_run_at"] == expected["next_run_at"]
                    or current != {**expected, "next_run_at": current["next_run_at"]}):
                raise RuntimeError("Docker resumed due schedule did not advance only its cursor")
            runs = _fixture_json(cli, "service-runs", *auth).get("runs")
            if (not isinstance(runs, list) or len(runs) != 2
                    or {item.get("run_id"): item.get("status") for item in runs}
                    != {fixture.receipt["run_id"]: "completed", run_id: "waiting"}):
                raise RuntimeError("Docker resumed due schedule did not retain the expected two runs")
            _waiting_sequence(cli, run_id, auth)
            _require_fixture_receipt(cli, fixture, auth)
            return
        time.sleep(0.05)
    raise RuntimeError("Docker resumed due schedule did not finish within the observation bound")


def _exercise_restored_dispatch_hold(docker: Callable[..., str], image: str, container: str, workspace: Path,
                                      state: Path, fixture: _WaitingRecoveryRun, port: int, token_file: str) -> None:
    expected = _seed_restored_due_schedule(docker, image, state)
    held = _write_dispatch_review_config(workspace, "docker-held.json", enabled=False)
    enabled = _write_dispatch_review_config(workspace, "docker-enabled.json", enabled=True)
    auth = _fixture_auth(port, token_file)

    def cli(*arguments):
        return docker("exec", container, "skill2workflow", *arguments)

    for config_file, holding in ((held, True), (enabled, False)):
        docker("run", "--detach", "--name", container, *_runtime_args(workspace, state_dir=state),
               image, "service", "--config", config_file)
        try:
            _verify_container_boundary(docker, container, expected_state_source=state)
            _require_configured_service_wait(docker, container, config_file=config_file)
            if holding:
                _require_dispatch_mode(docker, container, config_file, mode="held", expected_runs=1)
                _require_held_due_schedule(cli, expected, fixture, auth)
                time.sleep(0.45)  # More than two normal 0.2-second dispatch polls.
                _require_held_due_schedule(cli, expected, fixture, auth)
            else:
                _require_configured_go_live(docker, "exec", container, "skill2workflow", config_file=config_file)
                _require_resumed_due_schedule(cli, expected, fixture, auth)
                time.sleep(0.45)
                _require_resumed_due_schedule(cli, expected, fixture, auth)
                path = workspace / "config" / "docker-enabled.json"
                payload = json.loads(path.read_text(encoding="utf-8"))
                payload["runtime"]["recurring_dispatch_enabled"] = False
                path.write_text(json.dumps(payload), encoding="utf-8")
                _require_dispatch_mode(docker, container, config_file, mode="enabled", expected_runs=2)
        finally:
            docker("stop", "--time", "20", container)
            docker("rm", container)


def _expected_package_version() -> str:
    match = re.search(
        r'(?m)^version\s*=\s*["\']([^"\']+)["\']',
        (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"),
    )
    if not match:
        raise RuntimeError("pyproject.toml does not declare a project version")
    return match.group(1)


def main() -> int:
    if sys.platform != "linux" or os.geteuid() == 0:
        raise RuntimeError("Docker smoke requires a non-root Linux operator")
    docker = _select_local_docker()
    suffix = uuid.uuid4().hex[:12]
    image = f"skill2workflow:smoke-{suffix}"
    container = f"skill2workflow-smoke-{suffix}"
    try:
        # CI can reuse its same-run Vite output. The wheel build checks both fingerprints.
        prepared = ["--build-arg", "WORKSPACE=prepared"] if os.environ.get("S2W_PREPARED_WORKSPACE") == "1" else []
        docker("build", *prepared, "--tag", image, str(REPO_ROOT))
        if docker("image", "inspect", "--format", "{{.Config.User}}", image) != "65532:65532":
            raise RuntimeError("Docker image must default to a non-root user")
        expected_version = f"skill2workflow {_expected_package_version()}"
        if docker("run", "--rm", "--network", "none", image, "--version") != expected_version:
            raise RuntimeError("Docker image does not contain the installed CLI")
        schema = docker("run", "--rm", "--network", "none", "--entrypoint", "python", image,
                        "-I", "-m", "skill2workflow.api")
        fingerprint = (REPO_ROOT / "schemas/openapi.sha256").read_text().strip()
        if hashlib.sha256((schema + "\n").encode()).hexdigest() != fingerprint:
            raise RuntimeError("Docker image exported a different OpenAPI contract")
        with tempfile.TemporaryDirectory(prefix="skill2workflow-docker-") as parent_string:
            parent = Path(parent_string).resolve()
            workspace = parent / "team-a"
            port = _available_port()
            bootstrap = json.loads(
                docker(
                    "run", "--rm", "--network", "none", *_user_args(),
                    "--mount", f"type=bind,src={parent},dst=/srv/skill2workflow",
                    image, "service-init", "--root", CONTAINER_ROOT,
                    "--host", "127.0.0.1", "--port", str(port),
                )
            )
            if bootstrap.get("status") != "initialized":
                raise RuntimeError("Docker bootstrap did not initialize")
            doctor = json.loads(
                docker(
                    "run", "--rm", *_runtime_args(workspace), image,
                    "service-doctor", "--config", f"{CONTAINER_ROOT}/config/service.json",
                )
            )
            if doctor.get("status") != "ready":
                raise RuntimeError("Docker Doctor did not pass")

            staged_name = "docker-recovery-smoke.workflow.json"
            expected_checksum = _write_waiting_recovery_workflow(workspace / "config" / staged_name)
            fixture_token = f"{CONTAINER_ROOT}/secrets/ingress-token"

            def run_cli(*arguments: str) -> str:
                return docker("exec", container, "skill2workflow", *arguments)

            state_identity = None
            for cycle in range(2):
                docker(
                    "run", "--detach", "--name", container,
                    *_runtime_args(workspace), image,
                )
                try:
                    _verify_container_boundary(docker, container)
                    _require_configured_service_wait(docker, container)
                    _require_configured_go_live(docker, "exec", container, "skill2workflow")
                    if cycle == 0:
                        fixture = _seed_waiting_recovery_run(
                            run_cli, f"{CONTAINER_ROOT}/config/{staged_name}", expected_checksum, port, fixture_token,
                        )
                    else:
                        _verify_waiting_recovery_run(run_cli, fixture, port, fixture_token)
                finally:
                    docker("stop", "--time", "20", container)
                    docker("rm", container)
                current_identity = {
                    path.name: path.stat().st_ino
                    for path in (workspace / "state").glob("*.sqlite3")
                }
                if not current_identity:
                    raise RuntimeError("Docker service did not initialize SQLite state")
                if state_identity is None:
                    state_identity = current_identity
                    backup_dir = f"{CONTAINER_ROOT}/backups/smoke-backup"
                    created = json.loads(docker(
                        "run", "--rm",
                        *_offline_args(workspace, writable_backup=True, include_state=True),
                        image, "backup", "--state-dir", f"{CONTAINER_ROOT}/state",
                        "--output-dir", backup_dir,
                    ))
                    if created.get("status") != "created":
                        raise RuntimeError("Docker offline backup did not complete")
                    verified = json.loads(docker(
                        "run", "--rm",
                        *_offline_args(workspace, writable_backup=False, include_state=False),
                        image, "backup-verify", "--backup-dir", backup_dir,
                    ))
                    if verified.get("status") != "valid":
                        raise RuntimeError("Docker offline backup did not verify")
                    restore_parent = parent / "restore"
                    restore_parent.mkdir(mode=0o700)
                    original_before_restores = _recovery_state_checksums(workspace / "state")
                    _restore_offline_candidate(docker, image, workspace, backup_dir, restore_parent)
                    _exercise_audit_gap_restore(docker, image, workspace, parent, backup_dir, fixture.receipt["run_id"])
                    if _recovery_state_checksums(workspace / "state") != original_before_restores:
                        raise RuntimeError("Docker offline restore checks changed original SQLite state or workflow artifact")
                elif current_identity != state_identity:
                    raise RuntimeError("Docker service did not preserve SQLite files across restart")
            original_checksums = _recovery_state_checksums(workspace / "state")
            restored_state = restore_parent / "state"
            docker(
                "run", "--detach", "--name", container,
                *_runtime_args(workspace, state_dir=restored_state), image,
            )
            try:
                _verify_container_boundary(docker, container, expected_state_source=restored_state)
                _require_configured_service_wait(docker, container)
                _verify_restored_workspace(docker, container, image, workspace)
                _complete_restored_recovery_run(run_cli, fixture, port, fixture_token)
            finally:
                docker("stop", "--time", "20", container)
                docker("rm", container)
            _exercise_restored_dispatch_hold(docker, image, container, workspace, restored_state,
                                              fixture, port, fixture_token)
            if _recovery_state_checksums(workspace / "state") != original_checksums:
                raise RuntimeError("Docker restored service changed original SQLite state or workflow artifact")
            print(json.dumps({"status": "passed", "checks": [
                "wheel_image", "bootstrap", "doctor", "mount_boundary", "configured_service_wait", "go_live",
                "offline_backup_restore", "restart_persistence", "restored_service_go_live",
                "restored_workspace_mismatch",
                "waiting_run_persistence", "restored_guarded_approval",
                "offline_restore_run_audit_guard", "offline_restore_audit_gap_rejected",
                "restored_dispatch_hold_confirmed", "held_due_schedule_unchanged",
                "restored_dispatch_resumed_once", "edited_hold_requires_restart", "offline_openapi",
            ]}))
    finally:
        docker.cleanup("rm", "--force", container)
        docker.cleanup("image", "rm", image)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
