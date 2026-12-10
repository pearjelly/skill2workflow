#!/usr/bin/env python3
"""Exercise legacy preflight, copy-on-write upgrade, rollback, and service startup."""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from skill2workflow.backup import verify_state_backup
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.skill2workflow_testing.service import (
    available_port, linear_workflow, post_webhook, ready_service,
    seed_trigger, service_credentials, write_config,
)
from scripts.skill2workflow_testing._smoke_workspace import run_evidence_drill
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.migration import inspect_state_upgrade, upgrade_state
from skill2workflow.schedules import RecurringScheduleStore
from skill2workflow.state_layout import SPLIT_STATE_LAYOUT_VERSION, STATE_LAYOUT_MARKER, write_state_layout_marker


AUTH_TOKEN = "state-upgrade-smoke-token-0123456789abcdef"
WORKFLOW_ID = "workflow_state_upgrade_smoke"


def main(argv=None) -> int:
    return run_evidence_drill(argv, ROOT, __doc__, kind="state-upgrade", exercise=_run_in_workspace)


def _run_in_workspace(work_dir: Path) -> dict:
    source = work_dir / "legacy-state"
    upgraded = work_dir / "upgraded-state"
    backup = work_dir / "pre-upgrade-backup"
    write_state_layout_marker(source, layout=SPLIT_STATE_LAYOUT_VERSION)
    with closing(LocalControlPlane(source, storage="sqlite")) as control:
        control.publish_workflow(linear_workflow(WORKFLOW_ID, "State upgrade smoke"))
        control.trigger_workflow(seed_trigger(WORKFLOW_ID, "before-upgrade", source="state-upgrade-smoke"))
    RecurringScheduleStore(source)
    # The historical source was a stopped rollback-journal database.
    # Materialize that format before hashing its untouched rollback copy.
    for database in source.glob("*.sqlite3"):
        with closing(sqlite3.connect(database)) as db:
            db.execute("pragma journal_mode=delete")
    (source / STATE_LAYOUT_MARKER).unlink()
    (source / "scheduler.sqlite3").unlink()
    before = _state_digest(source)

    plan = inspect_state_upgrade(source)
    result = upgrade_state(source, upgraded, backup)
    verified = verify_state_backup(backup)
    source_unchanged = (
        _state_digest(source) == before and not (source / STATE_LAYOUT_MARKER).exists()
    )

    token_file, credentials = service_credentials(work_dir, AUTH_TOKEN)
    port = available_port()
    config = write_config(
        work_dir / "service.json", upgraded, token_file, credentials, port
    )
    with ready_service(config, port) as service:
        service_ready = True
        status, body = post_webhook(port, WORKFLOW_ID, "after-upgrade", AUTH_TOKEN)
        payload = json.loads(body.decode("utf-8"))
        service_trigger = status == 200 and payload.get("run_status") == "completed"
    graceful_exit = service.returncode == 0

    future = work_dir / "future-state"
    shutil.copytree(upgraded, future)
    marker_path = future / STATE_LAYOUT_MARKER
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    marker["state_layout_version"] = "skill2workflow-sqlite-layout-99.0.0"
    marker_path.write_text(json.dumps(marker), encoding="utf-8")
    try:
        LocalControlPlane(future, storage="sqlite")
        future_rejected = False
    except ValueError:
        future_rejected = True

    return {
        "checks": {
            "preflight_detected_legacy": plan["status"] == "upgrade_required",
            "preupgrade_backup_verified": verified["status"] == "valid",
            "legacy_scheduler_synthesized": result["scheduler_database_synthesized"],
            "source_unchanged": source_unchanged,
            "copy_on_write_upgrade": result["status"] == "upgraded",
            "upgraded_service_ready": service_ready,
            "upgraded_service_trigger": service_trigger,
            "future_layout_rejected": future_rejected,
            "graceful_exit": graceful_exit,
        },
        "migrated_database_count": result["database_count"],
        "migrated_workflow_artifact_count": result["workflow_artifact_count"],
    }


def _state_digest(state_dir: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(
        path
        for path in state_dir.rglob("*")
        if path.is_file() and path.name != STATE_LAYOUT_MARKER
    ):
        digest.update(path.relative_to(state_dir).as_posix().encode("utf-8"))
        digest.update(path.read_bytes())
    return digest.hexdigest()


if __name__ == "__main__":
    raise SystemExit(main())
