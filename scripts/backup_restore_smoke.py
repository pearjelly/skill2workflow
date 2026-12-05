#!/usr/bin/env python3
"""Exercise verified backup, point-in-time restore, and restored service startup."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from skill2workflow.backup import (
    create_state_backup,
    restore_state_backup,
    verify_state_backup,
)
from skill2workflow.control_plane import LocalControlPlane
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.skill2workflow_testing._smoke_workspace import run_smoke_workspace_cli
from skill2workflow.schedules import RecurringScheduleDispatcher, RecurringScheduleStore
from skill2workflow.service import SERVICE_SCHEMA_VERSION


AUTH_TOKEN = "backup-restore-smoke-token-0123456789abcdef"
CONNECTOR_SECRET = "backup-restore-connector-secret"
WORKFLOW_ID = "workflow_backup_restore_smoke"
SCHEDULE_ID = "schedule_backup_restore_smoke"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True)
    args = parser.parse_args(argv)

    return run_smoke_workspace_cli(ROOT, args.work_dir, kind='backup-restore', exercise=_run_in_workspace)


def _run_in_workspace(work_dir: Path) -> dict:
    state_dir = work_dir / "state"
    backup_dir = work_dir / "backup"
    restored_dir = work_dir / "restored"
    blocked_backup = work_dir / "blocked-backup"
    control = LocalControlPlane(state_dir, storage="sqlite")
    control.publish_workflow(_workflow())
    control.trigger_workflow(_trigger("before-backup"))
    source_schedules = RecurringScheduleStore(state_dir)
    due_schedule = source_schedules.add(_due_schedule())

    active = RecurringScheduleDispatcher(
        state_dir,
        owner_id="backup-smoke-active-owner",
        lease_seconds=30,
    )
    active.try_acquire(now_epoch=time.time())
    active_lease_blocked = False
    try:
        try:
            create_state_backup(state_dir, blocked_backup)
        except ValueError:
            active_lease_blocked = not blocked_backup.exists()
    finally:
        active.release()

    create_state_backup(state_dir, backup_dir)
    verified = verify_state_backup(backup_dir)
    control.trigger_workflow(_trigger("after-backup"))
    restored = restore_state_backup(backup_dir, restored_dir, require_clean_run_audit=True)
    offline_audit_clean = _check_restored_offline_audit(restored_dir)
    if not offline_audit_clean:
        raise RuntimeError("restored offline run audit scan did not pass")
    restored_control = LocalControlPlane(restored_dir, storage="sqlite")
    restored_schedules = RecurringScheduleStore(restored_dir)
    source_run_count = len(control.list_runs())
    restored_run_count = len(restored_control.list_runs())

    token_file = work_dir / "ingress.token"
    token_file.write_text(AUTH_TOKEN, encoding="utf-8")
    token_file.chmod(0o600)
    credential_dir = work_dir / "credentials"
    credential_dir.mkdir()
    credential_dir.chmod(0o700)
    (credential_dir / "unused-secret").write_text(CONNECTOR_SECRET, encoding="utf-8")
    (credential_dir / "unused-secret").chmod(0o600)
    port = _available_port()
    config_path = _write_config(
        work_dir / "service.json",
        restored_dir,
        token_file,
        credential_dir,
        port,
        hold_dispatch=True,
    )
    service = _start_service(config_path)
    restored_service_ready = False
    restored_go_live_audit_clean = False
    restored_service_trigger = False
    try:
        _wait_until_ready(port, service)
        restored_service_ready = True
        held_service_reports_dispatch_disabled = _reports_dispatch_mode(port, enabled=False)
        restored_go_live_audit_clean = _check_restored_go_live_audit(config_path)
        if not restored_go_live_audit_clean:
            raise RuntimeError("restored live run audit check did not pass")
        status, payload = _post_trigger(port)
        restored_service_trigger = status == 200 and payload.get("run_status") == "completed"
        # Give an accidentally running scheduler more than one poll cycle to
        # claim the due item. A separate restart below proves it was eligible.
        time.sleep(0.45)
    finally:
        graceful_exit = _stop_service(service) == 0

    held_service_preserves_due_dispatch = (
        restored_schedules.get(SCHEDULE_ID) == due_schedule and not restored_schedules.list_dispatches(SCHEDULE_ID)
        and len(restored_control.list_runs()) == 2
    )
    if not held_service_preserves_due_dispatch:
        raise RuntimeError("held service changed the due schedule or ran extra work")
    enabled_config = _write_config(
        work_dir / "dispatch-enabled-service.json", restored_dir, token_file, credential_dir, port,
    )
    service = _start_service(enabled_config)
    try:
        _wait_until_ready(port, service)
        resumed_mode = _reports_dispatch_mode(port, enabled=True)
        _wait_for_due_dispatch(restored_schedules)
        enabled_process_refuses_edited_hold_config = _check_enabled_process_refuses_hold(enabled_config)
    finally:
        graceful_exit = (_stop_service(service) == 0) and graceful_exit

    dispatches = restored_schedules.list_dispatches(SCHEDULE_ID)
    original_due = due_schedule["schedule"]["next_run_at"]
    restarted_service_dispatches_due_once = (
        resumed_mode and len(dispatches) == 1 and dispatches[0]["status"] == "completed"
        and dispatches[0]["scheduled_for"] == original_due
        and restored_schedules.get(SCHEDULE_ID)["schedule"]["next_run_at"] != original_due
        and len(restored_control.list_runs()) == 3
        and source_schedules.get(SCHEDULE_ID) == due_schedule and not source_schedules.list_dispatches(SCHEDULE_ID)
        and len(control.list_runs()) == source_run_count
    )

    tampered_dir = work_dir / "tampered-backup"
    shutil.copytree(backup_dir, tampered_dir)
    with (tampered_dir / "runs.sqlite3").open("ab") as handle:
        handle.write(b"tampered")
    try:
        verify_state_backup(tampered_dir)
        tampering_rejected = False
    except ValueError:
        tampering_rejected = True

    backup_bytes = b"".join(
        path.read_bytes() for path in backup_dir.rglob("*") if path.is_file()
    )
    credentials_excluded = (
        AUTH_TOKEN.encode("utf-8") not in backup_bytes
        and CONNECTOR_SECRET.encode("utf-8") not in backup_bytes
    )
    evidence = {
        "schema_version": "skill2workflow-backup-restore-evidence-0.1.0",
        "status": "passed",
        "checks": {
            "active_lease_blocked": active_lease_blocked,
            "verified_before_restore": verified["status"] == "valid",
            "point_in_time_snapshot": source_run_count == 2 and restored_run_count == 1,
            "restore_run_audit_guard_passed": restored["status"] == "restored",
            "restored_offline_audit_clean": offline_audit_clean,
            "restored_service_ready": restored_service_ready,
            "restored_go_live_audit_clean": restored_go_live_audit_clean,
            "held_service_reports_dispatch_disabled": held_service_reports_dispatch_disabled,
            "held_service_preserves_due_dispatch": held_service_preserves_due_dispatch,
            "restarted_service_dispatches_due_once": restarted_service_dispatches_due_once,
            "enabled_process_refuses_edited_hold_config": enabled_process_refuses_edited_hold_config,
            "restored_service_trigger": restored_service_trigger,
            "tampering_rejected": tampering_rejected,
            "credentials_excluded": credentials_excluded,
            "graceful_exit": graceful_exit,
        },
        "restored_database_count": verified["database_count"],
        "restored_workflow_artifact_count": verified["workflow_artifact_count"],
    }
    if not all(evidence["checks"].values()):
        evidence["status"] = "failed"
    (work_dir / "backup-restore-smoke.json").write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return evidence


def _write_config(
    path: Path,
    state_dir: Path,
    token_file: Path,
    credential_dir: Path,
    port: int,
    *, hold_dispatch: bool = False,
) -> Path:
    runtime = {"state_dir": str(state_dir), "storage": "sqlite"}
    if hold_dispatch:
        runtime["recurring_dispatch_enabled"] = False
    path.write_text(
        json.dumps(
            {
                "schema_version": SERVICE_SCHEMA_VERSION,
                "service": {"host": "127.0.0.1", "port": port},
                "runtime": runtime,
                "auth": {
                    "provider": "bearer_token_file",
                    "token_file": str(token_file),
                },
                "credentials": {
                    "provider": "directory",
                    "directory": str(credential_dir),
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    path.chmod(0o600)
    return path


def _source_environment():
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(SRC) + (
        os.pathsep + environment["PYTHONPATH"]
        if environment.get("PYTHONPATH")
        else ""
    )
    return environment


def _check_restored_offline_audit(state_dir: Path) -> bool:
    completed = subprocess.run(
        [sys.executable, "-m", "skill2workflow.cli", "audit-consistency", "--scan",
         "--storage", "sqlite", "--state-dir", str(state_dir)],
        cwd=str(ROOT), env=_source_environment(), capture_output=True, text=True, timeout=10,
    )
    if completed.returncode or completed.stderr:
        return False
    report = json.loads(completed.stdout)
    return (report["schema_version"] == "skill2workflow-run-audit-scan-0.1.0"
            and report["status"] == "clean" and report["summary"]["checked_runs"] == 1
            and report["window"]["stop_reason"] == "end" and not report["window"]["started_from_cursor"])


def _check_restored_go_live_audit(config_path: Path) -> bool:
    completed = subprocess.run(
        [sys.executable, "-m", "skill2workflow.cli", "service-go-live-check", "--config", str(config_path),
         "--configured-instance", "--require-clean-run-audit", "--require-recurring-dispatch-held"],
        cwd=str(ROOT), env=_source_environment(), capture_output=True, text=True, timeout=10,
    )
    if completed.returncode or completed.stderr:
        return False
    report = json.loads(completed.stdout)
    return (report["status"] == "ready" and report["configured_instance"] == {"status": "matched"}
            and report["recurring_dispatch"] == {"status": "held"}
            and report["run_audit"] == {"status": "clean", "checked_runs": 1, "attention_runs": 0})


def _check_enabled_process_refuses_hold(config_path: Path) -> bool:
    # Deliberately edit only the disposable file, without restarting the normal
    # process. Local intent must not be mistaken for its loaded setting.
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["runtime"]["recurring_dispatch_enabled"] = False
    config_path.write_text(json.dumps(config), encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, "-m", "skill2workflow.cli", "service-go-live-check", "--config", str(config_path),
         "--configured-instance", "--require-recurring-dispatch-held"],
        cwd=str(ROOT), env=_source_environment(), capture_output=True, text=True, timeout=10,
    )
    if completed.returncode != 1 or completed.stderr:
        return False
    report = json.loads(completed.stdout)
    return (report["status"] == "not_ready" and report["configured_instance"] == {"status": "matched"}
            and report["recurring_dispatch"] == {"status": "enabled"})


def _start_service(config_path: Path):
    return subprocess.Popen(
        [sys.executable, "-m", "skill2workflow.cli", "service", "--config", str(config_path)],
        cwd=str(ROOT),
        env=_source_environment(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )


def _stop_service(process) -> int:
    if process.poll() is None:
        process.terminate()
    try:
        return process.wait(timeout=5)
    except subprocess.TimeoutExpired as error:
        process.kill()
        process.wait(timeout=5)
        raise RuntimeError("restored service did not stop after SIGTERM") from error
    finally:
        if process.stderr is not None:
            process.stderr.close()


def _reports_dispatch_mode(port: int, *, enabled: bool) -> bool:
    request = urllib.request.Request(f"http://127.0.0.1:{port}/metrics",
                                     headers={"Authorization": f"Bearer {AUTH_TOKEN}"})
    with urllib.request.urlopen(request, timeout=2) as response:
        lines = response.read().decode("utf-8").splitlines()
    return f"skill2workflow_recurring_dispatch_enabled {int(enabled)}" in lines


def _wait_for_due_dispatch(schedules: RecurringScheduleStore) -> None:
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        dispatches = schedules.list_dispatches(SCHEDULE_ID)
        if dispatches and dispatches[0]["status"] != "claimed":
            return
        time.sleep(0.05)
    raise RuntimeError("normal restart did not finish the due dispatch")


def _wait_until_ready(port: int, process) -> None:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if process.poll() is not None:
            stderr = process.stderr.read().strip() if process.stderr else ""
            raise RuntimeError(f"restored service stopped before readiness: {stderr}")
        try:
            status, payload = _request_json(port, "/readyz")
            if status == 200 and payload.get("status") == "ready":
                return
        except OSError:
            pass
        time.sleep(0.05)
    raise RuntimeError("restored service readiness timed out")


def _post_trigger(port: int):
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/webhooks/{WORKFLOW_ID}/0.1.0",
        data=json.dumps({"idempotency_key": "restored-service"}).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {AUTH_TOKEN}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    return _open_json(request)


def _request_json(port: int, path: str):
    return _open_json(
        urllib.request.Request(f"http://127.0.0.1:{port}{path}", method="GET")
    )


def _open_json(request):
    try:
        with urllib.request.urlopen(request, timeout=2) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read().decode("utf-8"))
        finally:
            error.close()


def _available_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _trigger(key: str):
    return {
        "workflow_id": WORKFLOW_ID,
        "version": "0.1.0",
        "source": "backup-restore-smoke",
        "idempotency_key": key,
        "input": {},
    }


def _due_schedule():
    starts_at = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(seconds=30)
    return {
        "schema_version": "skill2workflow-schedule-0.2.0",
        "schedule": {
            "id": SCHEDULE_ID,
            "workflow_id": WORKFLOW_ID,
            "version": "0.1.0",
            "starts_at": starts_at.isoformat(),
            "interval_seconds": 3600,
            "missed_run_policy": "latest",
        },
        "trigger": {"input": {}},
    }


def _workflow():
    return {
        "schema_version": "0.1.0",
        "workflow": {
            "id": WORKFLOW_ID,
            "name": "Backup restore smoke",
            "version": "0.1.0",
            "status": "draft",
        },
        "entry": "start",
        "nodes": [
            {"id": "start", "type": "start", "title": "Start", "on_success": "end"},
            {"id": "end", "type": "end", "title": "End"},
        ],
        "edges": [
            {"id": "edge_start_end", "from": "start", "to": "end", "label": "next"}
        ],
    }


if __name__ == "__main__":
    raise SystemExit(main())
