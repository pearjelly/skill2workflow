"""Deterministic local external connector prototype smoke helper."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Dict

from .connector_journey import journey_report, publish_fixture, run_cli


DEFAULT_WORK_DIR = Path(tempfile.gettempdir()) / "skill2workflow-external-connector"
LOCAL_SECRET = "local-secret-value"


def run_external_connector_smoke(
    repo_root: Path,
    work_dir: Path = DEFAULT_WORK_DIR,
    reset: bool = True,
) -> Dict[str, object]:
    """Run a published workflow through an explicitly loaded external connector fixture."""
    workflow = _external_connector_workflow()
    control = publish_fixture(repo_root, work_dir, reset, label="external connector smoke", fixture="local_echo_connector.py",
                              credentials={"demo_api_token": LOCAL_SECRET}, workflow=workflow)
    trigger_response = control.trigger_workflow(
        {
            "workflow_id": "workflow_external_connector_smoke",
            "version": "0.1.0",
            "source": "local-external-connector-smoke",
            "idempotency_key": "local-echo-001",
            "input": {
                "customer_id": "customer_123",
            },
        }
    )
    return journey_report(control, workflow, trigger_response, command="run_external_connector_smoke",
                          script="external_connector_smoke")


def main(argv=None) -> int:
    return run_cli(argv, run_external_connector_smoke, DEFAULT_WORK_DIR, description="Generate and run the local external connector prototype smoke.")


def _external_connector_workflow() -> Dict[str, object]:
    return {
        "schema_version": "0.1.0",
        "workflow": {
            "id": "workflow_external_connector_smoke",
            "name": "external-connector-smoke",
            "description": "Local smoke for an explicitly loaded external connector fixture.",
            "version": "0.1.0",
            "status": "draft",
        },
        "entry": "start",
        "nodes": [
            {"id": "start", "type": "start", "title": "Start", "on_success": "call_echo"},
            {
                "id": "call_echo",
                "type": "tool_call",
                "title": "Call local echo connector",
                "description": "Invoke the explicitly loaded local echo external connector fixture.",
                "connector": {
                    "id": "local_echo",
                    "kind": "local_echo",
                    "request": {
                        "body": {"source": "external-connector-smoke"},
                        "input_mapping": [
                            {"from": "/input/customer_id", "to": "/body/customer_id", "required": True}
                        ],
                    },
                    "credentials": [
                        {
                            "target": "header",
                            "name": "Authorization",
                            "handle": "demo_api_token",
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
            {"id": "edge_start_call", "from": "start", "to": "call_echo", "label": "next"},
            {"id": "edge_call_end", "from": "call_echo", "to": "end", "label": "next"},
            {"id": "edge_call_failure", "from": "call_echo", "to": "failure", "label": "failure"},
        ],
        "state_schema": {},
        "guards": [],
        "checkpoints": [],
        "policies": {"default_retry": {"max_attempts": 0}, "default_timeout_ms": 300000},
    }
