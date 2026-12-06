"""Runnable local pilot playbook smoke helper."""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
from typing import Dict

from scripts.smoke_http_fixture import recorded_posts
from .connector_journey import reset_fixture, saved_connector_port, write_json

from skill2workflow.compiler import validate_workflow
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.credentials import StaticCredentialProvider
from skill2workflow.dashboard import build_control_snapshot
from skill2workflow.visualizer import workflow_to_litegraph
from skill2workflow.webhooks import handle_webhook_request


DEFAULT_WORK_DIR = Path(tempfile.gettempdir()) / "skill2workflow-pilot"
DEFAULT_UI_URL = "http://localhost:4173/web/control.html"
PILOT_SECRET = "local-secret-value"


def run_pilot_playbook(repo_root: Path, work_dir: Path = DEFAULT_WORK_DIR, reset: bool = True) -> Dict[str, object]:
    """Generate and run a deterministic local pilot scenario."""
    repo_root = Path(repo_root).resolve()
    work_dir = Path(work_dir).resolve()
    if reset:
        reset_fixture(repo_root, work_dir, "pilot")

    artifacts_dir = work_dir / "artifacts"
    state_dir = work_dir / "state"
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)

    workflow_path = artifacts_dir / "workflow.json"
    port = saved_connector_port(workflow_path, "call_support_api") if not reset else 0
    with recorded_posts("/support/escalations", port) as (url, requests):
        workflow = _pilot_workflow(url)
        errors = validate_workflow(workflow)
        if errors:
            raise ValueError("; ".join(errors))

        credential_provider = StaticCredentialProvider({"pilot_api_token": PILOT_SECRET})
        control = LocalControlPlane(state_dir, credential_provider=credential_provider)
        control.publish_workflow(workflow)

        trigger_payload = {
            "source": "local-webhook",
            "idempotency_key": "ticket-123-escalation",
            "input": {
                "customer_id": "customer_123",
                "priority": "high",
                "ticket_id": "ticket_123",
            },
        }
        trigger_response = handle_webhook_request(
            control,
            "POST",
            "/webhooks/workflow_customer_support_pilot/0.1.0",
            json.dumps(trigger_payload).encode("utf-8"),
        )
        run_id = str(trigger_response["run_id"])
        run_state = control.get_run(run_id)
        if run_state.get("status") == "waiting":
            run_state = control.resume_published_run(run_id, approved=True)

        snapshot = build_control_snapshot(state_dir)
        audit_events = control.list_audit_events(run_id=run_id)
        litegraph_overlay = workflow_to_litegraph(workflow, run_state=run_state, audit_events=audit_events)

        trigger_path = artifacts_dir / "trigger-response.json"
        run_path = artifacts_dir / "run.json"
        snapshot_path = artifacts_dir / "control-plane-snapshot.json"
        overlay_path = artifacts_dir / "workflow.overlay.litegraph.json"

        write_json(workflow_path, workflow)
        write_json(trigger_path, trigger_response)
        write_json(run_path, run_state)
        write_json(snapshot_path, snapshot)
        write_json(overlay_path, litegraph_overlay)

        connector_request = requests[-1] if requests else {}
        return {
            "ok": True,
            "work_dir": str(work_dir),
            "state_dir": str(state_dir),
            "workflow_id": "workflow_customer_support_pilot",
            "workflow_version": "0.1.0",
            "run_id": run_id,
            "run_status": run_state.get("status", ""),
            "trigger_response": trigger_response,
            "snapshot_summary": snapshot.get("summary", {}),
            "connector_request": _connector_request_summary(connector_request),
            "artifacts": {
                "workflow": str(workflow_path),
                "trigger_response": str(trigger_path),
                "run": str(run_path),
                "snapshot": str(snapshot_path),
                "litegraph_overlay": str(overlay_path),
            },
            "commands": {
                "run_pilot": f"python3 scripts/pilot_playbook_smoke.py --work-dir {work_dir}",
                "serve_ui": "python3 -m http.server 4173",
                "ui_url": DEFAULT_UI_URL,
            },
        }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="pilot_playbook_smoke",
        description="Generate and run the local pilot playbook scenario.",
    )
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--work-dir", type=Path, default=DEFAULT_WORK_DIR)
    parser.add_argument("--no-reset", action="store_true", help="Keep existing pilot work directory contents.")
    args = parser.parse_args(argv)

    result = run_pilot_playbook(args.repo_root, args.work_dir, reset=not args.no_reset)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _pilot_workflow(connector_url: str) -> Dict[str, object]:
    return {
        "schema_version": "0.1.0",
        "workflow": {
            "id": "workflow_customer_support_pilot",
            "name": "customer-support-pilot",
            "description": "Local pilot scenario for customer support escalation.",
            "version": "0.1.0",
            "status": "draft",
        },
        "entry": "start",
        "nodes": [
            {
                "id": "start",
                "type": "start",
                "title": "Receive escalation",
                "description": "Start the local customer support pilot workflow.",
                "on_success": "intake_review",
            },
            {
                "id": "intake_review",
                "type": "human_gate",
                "title": "Review escalation",
                "description": "Manual review before notifying the local support API.",
                "action": {
                    "kind": "human_approval",
                    "prompt": "Approve the support escalation for the local pilot.",
                },
                "connector": {"id": "manual", "kind": "manual"},
                "on_success": "call_support_api",
                "on_failure": "failure",
            },
            {
                "id": "call_support_api",
                "type": "tool_call",
                "title": "Notify support API",
                "description": "Call the local HTTP receiver with a credential handle.",
                "action": {
                    "kind": "tool_call",
                    "instruction": "Notify the local support API that the escalation was approved.",
                },
                "retry": {"max_attempts": 0},
                "connector": {
                    "id": "http",
                    "kind": "http",
                    "request": {
                        "method": "POST",
                        "url": connector_url,
                        "headers": {"Content-Type": "application/json"},
                        "body": {
                            "source": "skill2workflow-pilot",
                            "event": "support_escalation_approved",
                        },
                        "input_mapping": [
                            {"from": "/input/customer_id", "to": "/body/customer_id", "required": True},
                            {"from": "/input/priority", "to": "/body/priority", "required": True},
                            {"from": "/input/ticket_id", "to": "/body/ticket_id", "required": True},
                        ],
                        "timeout_ms": 2000,
                    },
                    "credentials": [
                        {
                            "target": "header",
                            "name": "Authorization",
                            "handle": "pilot_api_token",
                            "prefix": "Bearer ",
                        }
                    ],
                },
                "on_success": "end",
                "on_failure": "failure",
            },
            {
                "id": "failure",
                "type": "failure",
                "title": "Failure",
                "description": "Terminal failure for rejected or failed pilot runs.",
            },
            {
                "id": "end",
                "type": "end",
                "title": "Escalation recorded",
                "description": "The local pilot completed successfully.",
            },
        ],
        "edges": [
            {"id": "edge_start_review", "from": "start", "to": "intake_review", "label": "next"},
            {"id": "edge_review_api", "from": "intake_review", "to": "call_support_api", "label": "next"},
            {"id": "edge_review_failure", "from": "intake_review", "to": "failure", "label": "failure"},
            {"id": "edge_api_end", "from": "call_support_api", "to": "end", "label": "next"},
            {"id": "edge_api_failure", "from": "call_support_api", "to": "failure", "label": "failure"},
        ],
        "state_schema": {},
        "guards": [],
        "checkpoints": [],
        "policies": {
            "default_retry": {"max_attempts": 0},
            "default_timeout_ms": 300000,
        },
    }


def _connector_request_summary(request: Dict[str, object]) -> Dict[str, object]:
    headers = request.get("headers", {}) if isinstance(request, dict) else {}
    authorization = headers.get("Authorization") if isinstance(headers, dict) else ""
    body = request.get("body", {}) if isinstance(request, dict) else {}
    body = body if isinstance(body, dict) else {}
    expected_body = {
        "customer_id": "customer_123",
        "priority": "high",
        "ticket_id": "ticket_123",
    }
    return {
        "received": bool(request),
        "method": request.get("method", "") if isinstance(request, dict) else "",
        "path": request.get("path", "") if isinstance(request, dict) else "",
        "authorization_present": bool(authorization),
        "credential_header_matched": authorization == f"Bearer {PILOT_SECRET}",
        "body_keys": sorted(str(key) for key in body.keys()),
        "mapped_input_keys": sorted(expected_body.keys()),
        "mapped_body_matched": all(body.get(key) == value for key, value in expected_body.items()),
    }
