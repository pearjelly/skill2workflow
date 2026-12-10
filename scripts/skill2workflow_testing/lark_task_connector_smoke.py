"""Deterministic local Lark/Feishu task connector dry-run smoke helper."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Dict

from .connector_journey import bearer_connector, connector_workflow, journey_report, publish_fixture, run_cli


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
    return connector_workflow(
        "workflow_lark_task_connector_smoke", "lark-task-connector-smoke",
        "Local dry-run smoke for an explicitly loaded Lark/Feishu task connector fixture.",
        {"id": "create_lark_task", "title": "Create Lark task dry-run",
         "description": "Validate a Lark/Feishu task create request without calling the live Lark API.",
         "connector": bearer_connector("lark_task", "lark_bot_access_token", {
             "body": {"source": "lark-task-connector-smoke"},
             "input_mapping": [{"from": "/input/" + key, "to": "/body/" + key, "required": key == "title"}
                               for key in ("title", "description", "assignee_open_id", "due_at")],
         }, mode="dry_run", operation="create_task")}, edge_name="create_task",
    )
