#!/usr/bin/env python3
"""Prove authenticated aggregate metrics and safe operational logs in a real process."""

from __future__ import annotations

import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from skill2workflow.control_plane import LocalControlPlane
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.skill2workflow_testing.service import (
    collect_service_output, linear_workflow, service_credentials, write_config, request_text, request_bytes,
    available_port as _available_port,
    start_service,
    wait_until_ready as _wait_until_ready,
)
from scripts.skill2workflow_testing._smoke_workspace import run_evidence_drill
from skill2workflow.telemetry import TELEMETRY_EVENT_SCHEMA_VERSION


AUTH_TOKEN = "observability-smoke-token-0123456789abcdef"
PRIVATE_WORKFLOW_ID = "workflow_observability_private_92841"
PRIVATE_INPUT = "private-customer-observability-value"


def main(argv=None) -> int:
    return run_evidence_drill(argv, ROOT, __doc__, kind="observability", exercise=_run_in_workspace)


def _run_in_workspace(work_dir: Path) -> dict:
    state_dir = work_dir / "state"
    token_file, credential_dir = service_credentials(work_dir, AUTH_TOKEN, exist_ok=True)
    port = _available_port()
    config_path = write_config(work_dir / "service.json", state_dir, token_file, credential_dir, port, owner_only=False)
    LocalControlPlane(state_dir, storage="sqlite").publish_workflow(_workflow())

    process = start_service(config_path, capture_stdout=True)
    try:
        _wait_until_ready(port, process)
        base = f"http://127.0.0.1:{port}"
        metrics_url = base + "/metrics"
        denied_status, _ = request_text(metrics_url)
        first_status, first_metrics = request_text(metrics_url, token=AUTH_TOKEN)
        trigger_status, _ = request_bytes(
            f"{base}/webhooks/{PRIVATE_WORKFLOW_ID}/0.1.0", "POST",
            {"idempotency_key": "observability-smoke-run", "input": {"customer": PRIVATE_INPUT}}, AUTH_TOKEN,
        )
        second_status, second_metrics = request_text(metrics_url, token=AUTH_TOKEN)
    finally:
        stdout, stderr = collect_service_output(process)

    try:
        events = [json.loads(line) for line in stdout.splitlines() if line.strip()]
    except json.JSONDecodeError as error:
        raise RuntimeError("service emitted a non-NDJSON operational log") from error
    private_values = (AUTH_TOKEN, PRIVATE_WORKFLOW_ID, PRIVATE_INPUT, str(state_dir))
    serialized_logs = json.dumps(events, ensure_ascii=False)
    combined_metrics = first_metrics + second_metrics
    label_keys = _metric_label_keys(combined_metrics)
    lifecycle = {
        event.get("status")
        for event in events
        if event.get("event_type") == "service_lifecycle"
    }
    requests = [event for event in events if event.get("event_type") == "http_request_completed"]
    return {
        "checks": {
            "unauthenticated_metrics_denied": denied_status == 401,
            "authenticated_metrics_exported": first_status == 200 and second_status == 200,
            "aggregate_state_visible": (
                trigger_status == 200
                and 'skill2workflow_workflows{status="published"} 1' in second_metrics
                and 'skill2workflow_runs{status="completed"} 1' in second_metrics
                and 'skill2workflow_http_requests_total{route="workflow_trigger",status_class="2xx"} 1'
                in second_metrics
            ),
            "inflight_request_gauge_visible": (
                "skill2workflow_service_inflight_requests 0" in second_metrics
            ),
            "scheduler_dispatch_gauge_visible": (
                "skill2workflow_scheduler_dispatch_inflight 0" in second_metrics
            ),
            "workflow_deadline_gauges_visible": (
                "skill2workflow_workflow_deadline_due_runs 0\n" in second_metrics
                and any(line.startswith("skill2workflow_workflow_deadline_sweep_age_seconds ")
                        for line in second_metrics.splitlines())
            ),
            "low_cardinality_labels": label_keys <= {"status", "route", "status_class", "le"},
            "private_values_absent": all(
                value not in combined_metrics and value not in serialized_logs
                for value in private_values
            ),
            "structured_lifecycle_logs": (
                process.returncode == 0
                and not stderr.strip()
                and lifecycle >= {"starting", "ready", "draining", "stopped"}
                and bool(requests)
                and all(
                    event.get("schema_version") == TELEMETRY_EVENT_SCHEMA_VERSION
                    for event in events
                )
            ),
        },
        "metric_label_key_count": len(label_keys),
        "operational_event_count": len(events),
    }


def _metric_label_keys(metrics: str):
    keys = set()
    for line in metrics.splitlines():
        if line.startswith("#") or "{" not in line:
            continue
        labels = line.split("{", 1)[1].split("}", 1)[0]
        for item in labels.split(","):
            if "=" in item:
                keys.add(item.split("=", 1)[0])
    return keys


def _workflow():
    return linear_workflow(PRIVATE_WORKFLOW_ID, "Private observability fixture")


if __name__ == "__main__":
    raise SystemExit(main())
