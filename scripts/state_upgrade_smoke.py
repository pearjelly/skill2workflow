#!/usr/bin/env python3
"""Exercise legacy preflight, copy-on-write upgrade, rollback, and service startup."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import sys
import urllib.error
import urllib.request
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
    write_config as _write_config, open_json as _open_json, linear_workflow,
    available_port as _available_port,
    start_service as _start_service,
    stop_service,
    wait_until_ready as _wait_ready,
)
from scripts.skill2workflow_testing._smoke_workspace import run_smoke_workspace_cli
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.migration import inspect_state_upgrade, upgrade_state
from skill2workflow.schedules import RecurringScheduleStore
from skill2workflow.state_layout import SPLIT_STATE_LAYOUT_VERSION, STATE_LAYOUT_MARKER, write_state_layout_marker


AUTH_TOKEN = "state-upgrade-smoke-token-0123456789abcdef"
WORKFLOW_ID = "workflow_state_upgrade_smoke"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True)
    args = parser.parse_args(argv)

    return run_smoke_workspace_cli(ROOT, args.work_dir, kind='state-upgrade', exercise=_run_in_workspace)


def _run_in_workspace(work_dir: Path) -> dict:
    source = work_dir / "legacy-state"
    upgraded = work_dir / "upgraded-state"
    backup = work_dir / "pre-upgrade-backup"
    write_state_layout_marker(source, layout=SPLIT_STATE_LAYOUT_VERSION)
    control = LocalControlPlane(source, storage="sqlite")
    control.publish_workflow(_workflow())
    control.trigger_workflow(_trigger("before-upgrade"))
    RecurringScheduleStore(source)
    del control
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

    token_file = work_dir / "ingress.token"
    token_file.write_text(AUTH_TOKEN, encoding="utf-8")
    token_file.chmod(0o600)
    credentials = work_dir / "credentials"
    credentials.mkdir()
    credentials.chmod(0o700)
    port = _available_port()
    config = _write_config(
        work_dir / "service.json", upgraded, token_file, credentials, port
    )
    service = _start_service(config)
    service_ready = False
    service_trigger = False
    try:
        _wait_ready(port, service)
        service_ready = True
        status, payload = _post_trigger(port)
        service_trigger = status == 200 and payload.get("run_status") == "completed"
    finally:
        graceful_exit = _stop_service(service) == 0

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

    evidence = {
        "schema_version": "skill2workflow-state-upgrade-evidence-0.1.0",
        "status": "passed",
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
    if not all(evidence["checks"].values()):
        evidence["status"] = "failed"
    (work_dir / "state-upgrade-smoke.json").write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return evidence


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


def _post_trigger(port: int):
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/webhooks/{WORKFLOW_ID}/0.1.0",
        data=json.dumps({"idempotency_key": "after-upgrade"}).encode("utf-8"),
        headers={"Authorization": f"Bearer {AUTH_TOKEN}", "Content-Type": "application/json"},
        method="POST",
    )
    return _open_json(request)


def _stop_service(process) -> int:
    return stop_service(process)[0]


def _trigger(key: str):
    return {
        "workflow_id": WORKFLOW_ID,
        "version": "0.1.0",
        "source": "state-upgrade-smoke",
        "idempotency_key": key,
        "input": {},
    }


def _workflow():
    return linear_workflow(WORKFLOW_ID, "State upgrade smoke")


if __name__ == "__main__":
    raise SystemExit(main())
