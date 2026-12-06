"""Deterministic local Lark/Feishu task connector dry-run smoke helper."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Dict

from .connector_journey import journey_report, publish_fixture, run_cli


DEFAULT_WORK_DIR = Path(tempfile.gettempdir()) / "skill2workflow-lark-task-connector"
LOCAL_SECRET = "local-lark-secret"


def run_lark_task_connector_smoke(
    repo_root: Path,
    work_dir: Path = DEFAULT_WORK_DIR,
    reset: bool = True,
) -> Dict[str, object]:
    """Run a published workflow through the explicitly loaded Lark task connector fixture."""
    workflow = _lark_task_connector_workflow()
    control = publish_fixture(repo_root, work_dir, reset, label="Lark task connector smoke", fixture="lark_task_connector.py",
                              credentials={"lark_bot_access_token": LOCAL_SECRET}, workflow=workflow)
    trigger_response = control.trigger_workflow(
        {
            "workflow_id": "workflow_lark_task_connector_smoke",
            "version": "0.1.0",
            "source": "local-lark-task-connector-smoke",
            "idempotency_key": "lark-task-001",
            "input": {
                "title": "Renewal risk follow-up",
                "description": "Customer ACME needs executive review",
                "assignee_open_id": "ou_lark_task_owner",
                "due_at": "2026-07-09T09:00:00Z",
            },
        }
    )
    return journey_report(control, workflow, trigger_response, command="run_lark_task_connector_smoke",
                          script="lark_task_connector_smoke", lark=True)


def main(argv=None) -> int:
    return run_cli(argv, run_lark_task_connector_smoke, DEFAULT_WORK_DIR, description="Generate and run the local Lark/Feishu task connector dry-run smoke.")


def _lark_task_connector_workflow() -> Dict[str, object]:
    return {
        "schema_version": "0.1.0",
        "workflow": {
            "id": "workflow_lark_task_connector_smoke",
            "name": "lark-task-connector-smoke",
            "description": "Local dry-run smoke for an explicitly loaded Lark/Feishu task connector fixture.",
            "version": "0.1.0",
            "status": "draft",
        },
        "entry": "start",
        "nodes": [
            {"id": "start", "type": "start", "title": "Start", "on_success": "create_lark_task"},
            {
                "id": "create_lark_task",
                "type": "tool_call",
                "title": "Create Lark task dry-run",
                "description": "Validate a Lark/Feishu task create request without calling the live Lark API.",
                "connector": {
                    "id": "lark_task",
                    "kind": "lark_task",
                    "operation": "create_task",
                    "mode": "dry_run",
                    "request": {
                        "body": {"source": "lark-task-connector-smoke"},
                        "input_mapping": [
                            {"from": "/input/title", "to": "/body/title", "required": True},
                            {"from": "/input/description", "to": "/body/description", "required": False},
                            {"from": "/input/assignee_open_id", "to": "/body/assignee_open_id", "required": False},
                            {"from": "/input/due_at", "to": "/body/due_at", "required": False},
                        ],
                    },
                    "credentials": [
                        {
                            "target": "header",
                            "name": "Authorization",
                            "handle": "lark_bot_access_token",
                            "prefix": "Bearer ",
                        }
                    ],
                },
                "on_success": "end",
                "on_failure": "failure",
            },
            {"id": "failure", "type": "failure", "title": "Failure"},
            {"id": "end", "type": "end", "title": "End"},
        ],
        "edges": [
            {"id": "edge_start_create_task", "from": "start", "to": "create_lark_task", "label": "next"},
            {"id": "edge_create_task_end", "from": "create_lark_task", "to": "end", "label": "next"},
            {"id": "edge_create_task_failure", "from": "create_lark_task", "to": "failure", "label": "failure"},
        ],
        "state_schema": {},
        "guards": [],
        "checkpoints": [],
        "policies": {"default_retry": {"max_attempts": 0}, "default_timeout_ms": 300000},
    }
