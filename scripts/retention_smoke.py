#!/usr/bin/env python3
"""Prove stopped, copy-on-write retention and retained-service cutover."""

from __future__ import annotations

import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from skill2workflow.control_plane import LocalControlPlane
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.skill2workflow_testing.service import (
    available_port, post_webhook, ready_service, run_source_cli, seed_trigger, service_credentials, write_config,
)
from scripts.skill2workflow_testing._smoke_workspace import run_evidence_drill
from skill2workflow.schedules import RecurringScheduleStore
from skill2workflow.state_layout import UNIFIED_DATABASE


AUTH_TOKEN = "retention-smoke-ingress-token-0123456789abcdef"
PRIVATE_OLD_VALUE = "private-old-retention-payload-49382"


def main(argv=None) -> int:
    return run_evidence_drill(argv, ROOT, __doc__, kind="retention", exercise=_run_in_workspace)


def _run_in_workspace(work_dir: Path) -> dict:
    source = work_dir / "source-state"
    retained = work_dir / "retained-state"
    blocked_output = work_dir / "blocked-output"
    policy_path = work_dir / "retention-policy.json"
    token_file, credential_dir = service_credentials(work_dir, AUTH_TOKEN, exist_ok=True)
    policy_path.write_text(json.dumps(_policy(), indent=2), encoding="utf-8")
    _populate(source)

    first_port = available_port()
    first_config = work_dir / "source-service.json"
    write_config(first_config, source, token_file, credential_dir, first_port)
    with ready_service(first_config, first_port):
        blocked = _retention_cli(source, blocked_output, policy_path)
    with closing(sqlite3.connect(source / UNIFIED_DATABASE)) as connection, connection:
        connection.execute(
            "update schedule_dispatches set status = 'claimed', record_json = '{}' "
            "where dispatch_id = 'dispatch-old-claimed'"
        )
    source_before = _database_bytes(source)
    applied = _retention_cli(source, retained, policy_path)
    applied_summary = json.loads(applied.stdout) if applied.returncode == 0 else {}
    source_preserved = source_before == _database_bytes(source)
    removed, protected = _inspect_retained(retained)
    retained_bytes = b"".join(_database_bytes(retained).values())

    second_port = available_port()
    second_config = work_dir / "retained-service.json"
    write_config(second_config, retained, token_file, credential_dir, second_port)
    with ready_service(second_config, second_port) as retained_process:
        trigger_status, _ = post_webhook(second_port, "workflow_retention_smoke", "retained-cutover", AUTH_TOKEN)

    serialized_operation = applied.stdout + applied.stderr + blocked.stdout + blocked.stderr
    return {
        "checks": {
            "active_service_blocked": (
                blocked.returncode == 1
                and "active scheduler lease" in blocked.stderr
                and not blocked_output.exists()
            ),
            "source_preserved": source_preserved,
            "terminal_data_removed": (
                applied.returncode == 0
                and applied_summary.get("deleted_terminal_runs") == 1
                and applied_summary.get("deleted_terminal_dispatches") == 1
                and removed
                and PRIVATE_OLD_VALUE.encode("utf-8") not in retained_bytes
            ),
            "protected_state_preserved": protected,
            "retained_service_ready": retained_process.returncode == 0,
            "retained_service_trigger": trigger_status == 200,
            "private_values_absent": (
                PRIVATE_OLD_VALUE not in serialized_operation
                and AUTH_TOKEN not in serialized_operation
            ),
        },
        "deleted_terminal_runs": int(
            applied_summary.get("deleted_terminal_runs", 0)
        ),
        "preserved_protected_records": int(
            applied_summary.get("preserved_nonterminal_runs", 0)
        )
        + int(applied_summary.get("preserved_claimed_dispatches", 0)),
    }


def _populate(state_dir: Path) -> None:
    with closing(LocalControlPlane(state_dir, storage="sqlite")) as control:
        control.publish_workflow(_workflow("workflow_retention_smoke", gate=False))
        control.publish_workflow(_workflow("workflow_retention_waiting", gate=True))
        old = control.trigger_workflow(seed_trigger("workflow_retention_smoke", "retention-old",
                                                   inputs={"private": PRIVATE_OLD_VALUE}))
        waiting = control.trigger_workflow(seed_trigger("workflow_retention_waiting", "retention-waiting",
                                                       inputs={"protected": "waiting-value"}))
    RecurringScheduleStore(state_dir)
    with closing(sqlite3.connect(state_dir / UNIFIED_DATABASE)) as connection, connection:
        connection.execute(
            "update runs set updated_at = ? where run_id in (?, ?)",
            ("2025-01-01 00:00:00", old["run_id"], waiting["run_id"]),
        )
    with closing(sqlite3.connect(state_dir / UNIFIED_DATABASE)) as connection, connection:
        for suffix, status, evidence in (("terminal", "completed", {"private": PRIVATE_OLD_VALUE}),
                                         ("claimed", "claimed", {})):
            connection.execute("insert into schedule_dispatches values (?, ?, ?, ?, ?, ?, ?)",
                               (f"dispatch-old-{suffix}", f"schedule-old-{suffix}", "2025-01-01T00:00:00+00:00",
                                status, "owner", 0, json.dumps(evidence)))


def _retention_cli(state_dir, output_dir, policy_path):
    return run_source_cli("state-retention-apply", policy_path, "--state-dir", state_dir, "--output-dir", output_dir)


def _inspect_retained(state_dir: Path):
    with closing(sqlite3.connect(state_dir / UNIFIED_DATABASE)) as connection:
        statuses = [str(row[0]) for row in connection.execute("select status from runs")]
        dispatch_statuses = [str(row[0]) for row in connection.execute("select status from schedule_dispatches")]
    return (
        statuses == ["waiting"] and dispatch_statuses == ["claimed"],
        "waiting" in statuses and "claimed" in dispatch_statuses,
    )


def _database_bytes(state_dir: Path):
    return {
        name: (state_dir / name).read_bytes()
        for name in (UNIFIED_DATABASE, UNIFIED_DATABASE + "-wal")
        if (state_dir / name).is_file() and (state_dir / name).stat().st_size
    }


def _policy():
    return {
        "schema_version": "skill2workflow-retention-policy-0.1.0",
        "retention": {
            "delete_before": "2026-01-01T00:00:00Z",
            "terminal_run_statuses": ["completed", "failed"],
            "terminal_dispatch_statuses": [
                "completed",
                "failed",
                "skipped",
                "uncertain",
            ],
        },
    }


def _workflow(workflow_id: str, gate: bool):
    middle = (
        {"id": "gate", "type": "human_gate", "title": "Gate", "on_success": "end", "on_failure": "end"}
        if gate
        else {"id": "step", "type": "step", "title": "Step", "on_success": "end"}
    )
    return {
        "schema_version": "0.1.0",
        "workflow": {
            "id": workflow_id,
            "name": "Retention smoke",
            "version": "0.1.0",
            "status": "draft",
        },
        "entry": "start",
        "nodes": [
            {"id": "start", "type": "start", "title": "Start", "on_success": middle["id"]},
            middle,
            {"id": "end", "type": "end", "title": "End"},
        ],
        "edges": [
            {"id": "edge-start-middle", "from": "start", "to": middle["id"], "label": "next"},
            {"id": "edge-middle-end", "from": middle["id"], "to": "end", "label": "next"},
        ],
    }


if __name__ == "__main__":
    raise SystemExit(main())
