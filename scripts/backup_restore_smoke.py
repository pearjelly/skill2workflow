#!/usr/bin/env python3
"""Exercise verified backup, point-in-time restore, and restored service startup."""

from __future__ import annotations

import json
import shutil
import sys
import time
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
from scripts.skill2workflow_testing.service import (
    available_port, linear_workflow, post_webhook, ready_service,
    run_source_cli, seed_trigger, service_credentials, write_config,
)
from scripts.skill2workflow_testing._smoke_workspace import run_evidence_drill
from skill2workflow.schedules import RecurringScheduleDispatcher, RecurringScheduleStore
from skill2workflow.state_layout import UNIFIED_DATABASE


AUTH_TOKEN = "backup-restore-smoke-token-0123456789abcdef"
CONNECTOR_SECRET = "backup-restore-connector-secret"
WORKFLOW_ID = "workflow_backup_restore_smoke"
SCHEDULE_ID = "schedule_backup_restore_smoke"


def main(argv=None) -> int:
    return run_evidence_drill(argv, ROOT, __doc__, kind="backup-restore", exercise=_run_in_workspace)


def _run_in_workspace(work_dir: Path) -> dict:
    state_dir = work_dir / "state"
    backup_dir = work_dir / "backup"
    restored_dir = work_dir / "restored"
    blocked_backup = work_dir / "blocked-backup"
    control = LocalControlPlane(state_dir, storage="sqlite")
    control.publish_workflow(linear_workflow(WORKFLOW_ID, "Backup restore smoke"))
    control.trigger_workflow(seed_trigger(WORKFLOW_ID, "before-backup", source="backup-restore-smoke"))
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
    control.trigger_workflow(seed_trigger(WORKFLOW_ID, "after-backup", source="backup-restore-smoke"))
    restored = restore_state_backup(backup_dir, restored_dir, require_clean_run_audit=True)
    offline_audit_clean = _check_restored_offline_audit(restored_dir)
    if not offline_audit_clean:
        raise RuntimeError("restored offline run audit scan did not pass")
    restored_control = LocalControlPlane(restored_dir, storage="sqlite")
    restored_schedules = RecurringScheduleStore(restored_dir)
    source_run_count = len(control.list_runs())
    restored_run_count = len(restored_control.list_runs())

    token_file, credential_dir = service_credentials(work_dir, AUTH_TOKEN)
    (credential_dir / "unused-secret").write_text(CONNECTOR_SECRET, encoding="utf-8")
    (credential_dir / "unused-secret").chmod(0o600)
    port = available_port()
    config_path = write_config(
        work_dir / "service.json",
        restored_dir,
        token_file,
        credential_dir,
        port,
        hold_dispatch=True,
    )
    with ready_service(config_path, port) as service:
        restored_service_ready = True
        held_service_reports_dispatch_disabled = _reports_dispatch_mode(port, enabled=False)
        restored_go_live_audit_clean = _check_go_live(config_path, held=True)
        if not restored_go_live_audit_clean:
            raise RuntimeError("restored live run audit check did not pass")
        status, body = post_webhook(port, WORKFLOW_ID, "restored-service", AUTH_TOKEN)
        payload = json.loads(body.decode("utf-8"))
        restored_service_trigger = status == 200 and payload.get("run_status") == "completed"
        # Give an accidentally running scheduler more than one poll cycle to
        # claim the due item. A separate restart below proves it was eligible.
        time.sleep(0.45)
    graceful_exit = service.returncode == 0

    held_service_preserves_due_dispatch = (
        restored_schedules.get(SCHEDULE_ID) == due_schedule and not restored_schedules.list_dispatches(SCHEDULE_ID)
        and len(restored_control.list_runs()) == 2
    )
    if not held_service_preserves_due_dispatch:
        raise RuntimeError("held service changed the due schedule or ran extra work")
    enabled_config = write_config(
        work_dir / "dispatch-enabled-service.json", restored_dir, token_file, credential_dir, port,
    )
    with ready_service(enabled_config, port) as service:
        resumed_mode = _reports_dispatch_mode(port, enabled=True)
        _wait_for_due_dispatch(restored_schedules)
        # The running process must report the loaded setting after its config changes on disk.
        config = json.loads(enabled_config.read_text(encoding="utf-8"))
        config["runtime"]["recurring_dispatch_enabled"] = False
        enabled_config.write_text(json.dumps(config), encoding="utf-8")
        enabled_process_refuses_edited_hold_config = _check_go_live(enabled_config, held=False)
    graceful_exit = graceful_exit and service.returncode == 0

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
    with (tampered_dir / UNIFIED_DATABASE).open("ab") as handle:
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
    return {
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


def _check_restored_offline_audit(state_dir: Path) -> bool:
    completed = run_source_cli("audit-consistency", "--scan", "--storage", "sqlite", "--state-dir", state_dir)
    if completed.returncode or completed.stderr:
        return False
    report = json.loads(completed.stdout)
    return (report["schema_version"] == "skill2workflow-run-audit-scan-0.1.0"
            and report["status"] == "clean" and report["summary"]["checked_runs"] == 1
            and report["window"]["stop_reason"] == "end" and not report["window"]["started_from_cursor"])


def _check_go_live(config_path, *, held):
    audit = ["--require-clean-run-audit"] if held else []
    completed = run_source_cli("service-go-live-check", "--config", config_path, "--configured-instance",
                               *audit, "--require-recurring-dispatch-held")
    if completed.returncode != (0 if held else 1) or completed.stderr:
        return False
    report = json.loads(completed.stdout)
    return (report["status"] == ("ready" if held else "not_ready")
            and report["configured_instance"] == {"status": "matched"}
            and report["recurring_dispatch"] == {"status": "held" if held else "enabled"}
            and (not held or report["run_audit"] == {"status": "clean", "checked_runs": 1, "attention_runs": 0}))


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


if __name__ == "__main__":
    raise SystemExit(main())
