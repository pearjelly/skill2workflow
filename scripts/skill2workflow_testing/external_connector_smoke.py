"""Deterministic local external connector prototype smoke helper."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Dict

from .connector_journey import bearer_connector, connector_workflow, journey_report, publish_fixture, run_cli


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
    return connector_workflow(
        "workflow_external_connector_smoke", "external-connector-smoke",
        "Local smoke for an explicitly loaded external connector fixture.",
        {"id": "call_echo", "title": "Call local echo connector",
         "description": "Invoke the explicitly loaded local echo external connector fixture.",
         "connector": bearer_connector("local_echo", "demo_api_token", {
             "body": {"source": "external-connector-smoke"},
             "input_mapping": [{"from": "/input/customer_id", "to": "/body/customer_id", "required": True}],
         })}, edge_name="call",
    )
