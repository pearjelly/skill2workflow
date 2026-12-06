"""Deterministic local sales renewal pilot using the Lark/Feishu task dry-run connector."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Dict

from .connector_journey import journey_report, publish_fixture, run_cli
from skill2workflow.webhooks import handle_webhook_request


DEFAULT_WORK_DIR = Path(tempfile.gettempdir()) / "skill2workflow-lark-task-pilot"
LOCAL_SECRET = "local-lark-secret"


def run_lark_task_pilot(
    repo_root: Path,
    work_dir: Path = DEFAULT_WORK_DIR,
    reset: bool = True,
) -> Dict[str, object]:
    """Run the sales renewal risk pilot through a manual gate and Lark task dry-run."""
    workflow = build_lark_task_pilot_workflow()
    control = publish_fixture(repo_root, work_dir, reset, label="Lark task pilot", fixture="lark_task_connector.py",
                              credentials={"lark_bot_access_token": LOCAL_SECRET}, workflow=workflow)
    trigger_payload = {
        "source": "local-webhook",
        "idempotency_key": "sales-renewal-risk-001",
        "input": _pilot_trigger_input(),
    }
    trigger_response = handle_webhook_request(
        control,
        "POST",
        "/webhooks/workflow_lark_task_pilot/0.1.0",
        json.dumps(trigger_payload).encode("utf-8"),
    )
    run_id = str(trigger_response["run_id"])
    waiting_state = control.get_run(run_id)
    gate_summary = _gate_summary(waiting_state, approved=False)
    run_state = waiting_state
    if waiting_state.get("status") == "waiting":
        run_state = control.resume_published_run(run_id, approved=True)
        gate_summary = _gate_summary(run_state, approved=True)

    report = journey_report(control, workflow, trigger_response, command="run_lark_task_pilot",
                            script="lark_task_pilot_smoke", lark=True, overlay=True)
    report.update(scenario={"id": "sales_renewal_risk_followup", "control": "manual_gate_before_lark_task"},
                  trigger_response=trigger_response, trigger_summary=_trigger_summary(trigger_payload), gate_summary=gate_summary)
    return report


def main(argv=None) -> int:
    return run_cli(argv, run_lark_task_pilot, DEFAULT_WORK_DIR, description="Generate and run the local sales renewal Lark/Feishu task pilot.")


def _pilot_trigger_input() -> Dict[str, object]:
    return {
        "account_id": "acct_123",
        "account_name": "ACME Global",
        "renewal_risk": "High renewal risk because executive sponsor changed",
        "owner_open_id": "ou_lark_task_owner",
        "due_at": "2026-08-15T09:00:00Z",
    }


def build_lark_task_pilot_workflow(
    mode: str = "dry_run",
    workflow_id: str = "workflow_lark_task_pilot",
    workflow_version: str = "0.1.0",
    workflow_name: str = "lark-task-sales-renewal-pilot",
) -> Dict[str, object]:
    if mode not in ("dry_run", "live"):
        raise ValueError("mode must be dry_run or live")
    live = mode == "live"
    return {
        "schema_version": "0.1.0",
        "workflow": {
            "id": workflow_id,
            "name": workflow_name,
            "description": (
                "Controlled sales renewal risk pilot using the scoped live Lark/Feishu task connector."
                if live
                else "Local sales renewal risk pilot using the Lark/Feishu task dry-run connector."
            ),
            "version": workflow_version,
            "status": "draft",
        },
        "entry": "start",
        "nodes": [
            {
                "id": "start",
                "type": "start",
                "title": "Receive renewal risk",
                "description": "Receive durable sales renewal risk trigger input.",
                "on_success": "review_renewal_risk",
            },
            {
                "id": "review_renewal_risk",
                "type": "human_gate",
                "title": "Review renewal risk",
                "description": "Manual control point before creating an owner follow-up task.",
                "action": {
                    "kind": "human_approval",
                    "prompt": "Approve the renewal risk follow-up task for the account owner.",
                },
                "connector": {"id": "manual", "kind": "manual"},
                "on_success": "create_lark_task",
                "on_failure": "failure",
            },
            {
                "id": "create_lark_task",
                "type": "tool_call",
                "title": "Create owner follow-up task",
                "description": (
                    "Create the approved Lark/Feishu owner follow-up task through the scoped live connector."
                    if live
                    else "Validate a Lark/Feishu owner follow-up task request without calling the live API."
                ),
                "action": {
                    "kind": "tool_call",
                    "instruction": (
                        "Create the approved live Lark/Feishu task for the account owner."
                        if live
                        else "Create a dry-run Lark/Feishu task for the account owner."
                    ),
                },
                "retry": {"max_attempts": 0},
                "connector": {
                    "id": "lark_task",
                    "kind": "lark_task",
                    "operation": "create_task",
                    "mode": mode,
                    "request": {
                        "body": {
                            "source": "skill2workflow-lark-task-pilot",
                            "scenario": "sales_renewal_risk_followup",
                        },
                        "input_mapping": [
                            {"from": "/input/account_name", "to": "/body/title", "required": True},
                            {"from": "/input/renewal_risk", "to": "/body/description", "required": True},
                            {"from": "/input/owner_open_id", "to": "/body/assignee_open_id", "required": True},
                            {"from": "/input/due_at", "to": "/body/due_at", "required": True},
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
            {"id": "end", "type": "end", "title": "Renewal follow-up captured"},
        ],
        "edges": [
            {"id": "edge_start_review", "from": "start", "to": "review_renewal_risk", "label": "next"},
            {"id": "edge_review_task", "from": "review_renewal_risk", "to": "create_lark_task", "label": "next"},
            {"id": "edge_review_failure", "from": "review_renewal_risk", "to": "failure", "label": "failure"},
            {"id": "edge_task_end", "from": "create_lark_task", "to": "end", "label": "next"},
            {"id": "edge_task_failure", "from": "create_lark_task", "to": "failure", "label": "failure"},
        ],
        "state_schema": {},
        "guards": [],
        "checkpoints": [],
        "policies": {"default_retry": {"max_attempts": 0}, "default_timeout_ms": 300000},
    }


def _trigger_summary(trigger_payload: Dict[str, object]) -> Dict[str, object]:
    trigger_input = trigger_payload.get("input", {})
    input_keys = sorted(str(key) for key in trigger_input.keys()) if isinstance(trigger_input, dict) else []
    return {
        "source": str(trigger_payload.get("source", "")),
        "idempotency_key": str(trigger_payload.get("idempotency_key", "")),
        "input_keys": input_keys,
    }


def _gate_summary(run_state: Dict[str, object], approved: bool) -> Dict[str, object]:
    node_results = run_state.get("node_results", {})
    result = node_results.get("review_renewal_risk", {}) if isinstance(node_results, dict) else {}
    return {
        "node_id": "review_renewal_risk",
        "resumed": bool(result),
        "approved": bool(result.get("approved")) if isinstance(result, dict) else approved,
    }
