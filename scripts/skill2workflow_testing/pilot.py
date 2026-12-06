"""Runnable local pilot playbook smoke helper."""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
from typing import Dict

from scripts.smoke_http_fixture import recorded_posts
from .connector_journey import connector_workflow, http_pilot_action, reset_fixture, saved_connector_port, write_artifacts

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

    payload = {"customer_id": "customer_123", "priority": "high", "ticket_id": "ticket_123"}
    report = run_http_pilot(work_dir, reset, _pilot_workflow, node_id="call_support_api", path="/support/escalations",
                            key="ticket-123-escalation", payload=payload)
    return {
        **report,
        "work_dir": str(work_dir), "state_dir": str(work_dir / "state"),
        "commands": {"run_pilot": f"python3 scripts/pilot_playbook_smoke.py --work-dir {work_dir}",
                     "serve_ui": "python3 -m http.server 4173", "ui_url": DEFAULT_UI_URL},
    }


def run_http_pilot(work_dir, reset, build, *, node_id, path, key, payload):
    artifacts_dir = work_dir / "artifacts"
    state_dir = work_dir / "state"
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)
    port = 0 if reset else saved_connector_port(artifacts_dir / "workflow.json", node_id)
    with recorded_posts(path, port) as (url, requests):
        workflow = build(url)
        errors = validate_workflow(workflow)
        if errors:
            raise ValueError("; ".join(errors))
        control = LocalControlPlane(state_dir, credential_provider=StaticCredentialProvider({"pilot_api_token": PILOT_SECRET}))
        control.publish_workflow(workflow)
        meta = workflow["workflow"]
        trigger = handle_webhook_request(control, "POST", f"/webhooks/{meta['id']}/{meta['version']}",
                                        json.dumps({"source": "local-webhook", "idempotency_key": key,
                                                    "input": payload}).encode("utf-8"))
        run_id = trigger["run_id"]
        run = control.get_run(run_id)
        if run.get("status") == "waiting":
            run = control.resume_published_run(run_id, approved=True)
        snapshot = build_control_snapshot(state_dir)
        events = control.list_audit_events(run_id=run_id)
        overlay = workflow_to_litegraph(workflow, run_state=run, audit_events=events)
        artifacts = write_artifacts(artifacts_dir, {
            "workflow": ("workflow.json", workflow), "trigger_response": ("trigger-response.json", trigger),
            "run": ("run.json", run), "snapshot": ("control-plane-snapshot.json", snapshot),
            "litegraph_overlay": ("workflow.overlay.litegraph.json", overlay),
        })
        return {
            "ok": True, "workflow_id": meta["id"], "workflow_version": meta["version"],
            "run_id": run_id, "run_status": run.get("status", ""), "trigger_response": trigger,
            "snapshot_summary": snapshot.get("summary", {}), "artifacts": artifacts,
            "connector_request": _connector_request_summary(requests[-1] if requests else {}, payload),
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
    return connector_workflow(
        "workflow_customer_support_pilot", "customer-support-pilot", "Local pilot scenario for customer support escalation.",
        http_pilot_action("call_support_api", "Notify support API", "Call the local HTTP receiver with a credential handle.",
                          "Notify the local support API that the escalation was approved.", connector_url,
                          "skill2workflow-pilot", "support_escalation_approved",
                          [{"from": "/input/" + key, "to": "/body/" + key, "required": True}
                           for key in ("customer_id", "priority", "ticket_id")]),
        edge_name="api",
        start={"title": "Receive escalation", "description": "Start the local customer support pilot workflow."},
        review={"id": "intake_review", "title": "Review escalation",
                "description": "Manual review before notifying the local support API.",
                "action": {"kind": "human_approval", "prompt": "Approve the support escalation for the local pilot."}},
        failure={"description": "Terminal failure for rejected or failed pilot runs."},
        end={"title": "Escalation recorded", "description": "The local pilot completed successfully."},
    )


def _connector_request_summary(request: dict, expected_body: dict) -> Dict[str, object]:
    headers = request.get("headers", {}) if isinstance(request, dict) else {}
    authorization = headers.get("Authorization") if isinstance(headers, dict) else ""
    body = request.get("body", {}) if isinstance(request, dict) else {}
    body = body if isinstance(body, dict) else {}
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
