#!/usr/bin/env python3
"""Prove the authenticated bounded live Operator snapshot across real processes."""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

if not __package__:
    sys.path.insert(0, str(ROOT))

from scripts.skill2workflow_testing.service import (
    collect_service_output, linear_workflow, service_credentials, write_config, request_text, run_source_cli,
    available_port as _available_port,
    start_service,
    wait_until_ready as _wait_until_ready,
)
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.dashboard import SNAPSHOT_SCHEMA_VERSION


AUTH_TOKEN = "live-snapshot-smoke-token-0123456789abcdef"
PRIVATE_WORKFLOW_ID = "workflow_private_live_snapshot_73921"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    work_dir = args.work_dir.resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    state_dir = work_dir / "state"
    token_file, credential_dir = service_credentials(work_dir, AUTH_TOKEN, exist_ok=True)
    snapshot_file = work_dir / "live-snapshot.json"
    port = _available_port()
    config_path = write_config(work_dir / "service.json", state_dir, token_file, credential_dir, port, owner_only=False)
    control = LocalControlPlane(state_dir, storage="sqlite")
    control.publish_workflow(_workflow())
    control.run_published_workflow(PRIVATE_WORKFLOW_ID, "0.1.0")
    audit_count_before = len(control.list_audit_events())

    process = start_service(config_path, capture_stdout=True)
    try:
        _wait_until_ready(port, process)
        denied_status, _ = _request(
            f"http://127.0.0.1:{port}/api/v1/control-snapshot"
        )
        client = run_source_cli(
            "control-snapshot", "--service-url", f"http://127.0.0.1:{port}",
            "--auth-token-file", token_file, "--output", snapshot_file, timeout=5,
        )
        snapshot = json.loads(snapshot_file.read_text(encoding="utf-8"))
        metrics_status, metrics = _request(
            f"http://127.0.0.1:{port}/metrics",
            token=AUTH_TOKEN,
        )
    finally:
        stdout, stderr = collect_service_output(process)

    audit_count_after = len(
        LocalControlPlane(state_dir, storage="sqlite").list_audit_events()
    )
    events = [json.loads(line) for line in stdout.splitlines() if line.strip()]
    snapshot_requests = [
        event
        for event in events
        if event.get("event_type") == "http_request_completed"
        and event.get("route") == "control_snapshot"
    ]
    evidence = {
        "schema_version": "skill2workflow-live-control-snapshot-evidence-0.1.0",
        "status": "passed",
        "checks": {
            "unauthenticated_denied": denied_status == 401,
            "authenticated_cli_fetch": client.returncode == 0 and not client.stdout,
            "bounded_contract": (
                snapshot.get("schema_version") == SNAPSHOT_SCHEMA_VERSION
                and snapshot.get("window", {}).get("max_items") == 100
                and snapshot.get("summary", {}).get("workflow_count") == 1
            ),
            "persisted_state_unchanged": audit_count_after == audit_count_before,
            "owner_only_output": snapshot_file.stat().st_mode & 0o777 == 0o600,
            "fixed_observability": (
                metrics_status == 200
                and 'route="control_snapshot",status_class="2xx"} 1' in metrics
                and 'route="control_snapshot",status_class="4xx"} 1' in metrics
                and {event.get("status_class") for event in snapshot_requests}
                == {"2xx", "4xx"}
            ),
            "private_values_absent_from_operations": (
                AUTH_TOKEN not in stdout
                and PRIVATE_WORKFLOW_ID not in stdout
                and AUTH_TOKEN not in stderr
                and PRIVATE_WORKFLOW_ID not in stderr
            ),
            "graceful_exit": process.returncode == 0 and not stderr.strip(),
        },
        "snapshot_collection_count": 5,
        "operational_snapshot_request_count": len(snapshot_requests),
    }
    if not all(evidence["checks"].values()):
        evidence["status"] = "failed"
    (work_dir / "live-control-snapshot-smoke.json").write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(evidence, ensure_ascii=False, indent=2))
    return 0 if evidence["status"] == "passed" else 1


def _request(url: str, token=None):
    try:
        return request_text(url, token)
    except urllib.error.URLError:
        return 0, ""


def _workflow():
    return linear_workflow(PRIVATE_WORKFLOW_ID, "Private live snapshot workflow")


if __name__ == "__main__":
    raise SystemExit(main())
