"""Publish a fixture connector and capture artifacts from its real run."""
import argparse
import json
import shutil
from pathlib import Path
from urllib.parse import urlsplit

from skill2workflow.compiler import validate_workflow
from skill2workflow.connectors import ConnectorRuntime
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.credentials import StaticCredentialProvider
from skill2workflow.dashboard import build_control_snapshot
from skill2workflow.external_connectors import load_external_connector
from skill2workflow.visualizer import workflow_to_litegraph


def reset_fixture(root, work, label):
    if work == Path(work.anchor):
        raise ValueError(f"{label} work_dir cannot be a filesystem root")
    if work.is_relative_to(root) or root.is_relative_to(work):
        raise ValueError(f"{label} work_dir must be outside the repository when reset is enabled")
    if work.exists():
        shutil.rmtree(work)


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def saved_connector_port(workflow_path, node_id):
    try:
        workflow = json.loads(workflow_path.read_bytes())
        node = next(node for node in workflow["nodes"] if node.get("id") == node_id)
        return urlsplit(node["connector"]["request"]["url"]).port or 0
    except (OSError, TypeError, ValueError, AttributeError, KeyError, StopIteration):
        return 0


def publish_fixture(repo_root, work_dir, reset, *, label, fixture, credentials, workflow):
    root = Path(repo_root).resolve()
    work = Path(work_dir).resolve()
    if reset:
        reset_fixture(root, work, label)
    (work / "artifacts").mkdir(parents=True, exist_ok=True)
    runtime = ConnectorRuntime([load_external_connector(root / "examples" / "connectors" / fixture)])
    errors = validate_workflow(workflow)
    if errors:
        raise ValueError("; ".join(errors))
    control = LocalControlPlane(work / "state", credential_provider=StaticCredentialProvider(credentials),
                                connector_runtime=runtime)
    control.publish_workflow(workflow)
    return control


def connector_summary(event, *, lark):
    summary = {key: str(event.get(key, "")) for key in
               ("connector_id", "connector_status", "credential_status", "input_mapping_status")}
    for key in ("credential_handles", "input_mapping_keys"):
        values = event.get(key)
        summary[key] = [str(item) for item in values] if isinstance(values, list) else []
    if lark:
        metadata = event.get("connector_metadata")
        if not isinstance(metadata, dict):
            metadata = {}
        summary.update({key: str(metadata.get(key, "")) for key in ("operation", "mode")})
        summary.update({key: bool(metadata.get(key)) for key in
                        ("task_title_present", "task_description_present", "assignee_present", "due_at_present")})
    return summary


def journey_report(control, workflow, trigger, *, command, script, lark=False, overlay=False):
    work = control.state_dir.parent
    run = control.get_run(trigger["run_id"])
    events = control.list_audit_events(run_id=run["run_id"])
    completed = next((event for event in events if event.get("type") == "connector_completed"), {})
    snapshot = build_control_snapshot(control.state_dir, connector_runtime=control.connector_runtime)
    connectors = control.connector_runtime.list_connectors()
    documents = {"workflow": ("workflow.json", workflow), "trigger_response": ("trigger-response.json", trigger),
                 "run": ("run.json", run), "audit": ("audit.json", events),
                 "snapshot": ("control-plane-snapshot.json", snapshot), "connectors": ("connectors.json", connectors)}
    if overlay:
        graph = workflow_to_litegraph(workflow, run_state=run, audit_events=events)
        documents["litegraph_overlay"] = ("workflow.overlay.litegraph.json", graph)
    artifacts = {}
    for key, (filename, document) in documents.items():
        path = work / "artifacts" / filename
        write_json(path, document)
        artifacts[key] = str(path)
    return {
        "ok": True, "work_dir": str(work), "state_dir": str(control.state_dir),
        "workflow_id": workflow["workflow"]["id"], "workflow_version": workflow["workflow"]["version"],
        "run_id": run["run_id"], "run_status": run.get("status", ""), "artifacts": artifacts,
        "default_connector_ids": [row["id"] for row in ConnectorRuntime().list_connectors()],
        "connector_ids": [row["id"] for row in connectors], "connector_summary": connector_summary(completed, lark=lark),
        "snapshot_summary": snapshot.get("summary", {}),
        "commands": {command: f"python3 scripts/{script}.py --work-dir {work}", "serve_ui": "skill2workflow ui --port 4173",
                     "ui_url": "http://localhost:4173/web/control.html"},
    }


def run_cli(argv, run, work_dir, *, description):
    command = run.__name__.removeprefix("run_")
    parser = argparse.ArgumentParser(prog=command.removesuffix("_smoke") + "_smoke", description=description)
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--work-dir", type=Path, default=work_dir)
    parser.add_argument("--no-reset", action="store_true", help="Keep the existing artifacts.")
    args = parser.parse_args(argv)
    print(json.dumps(run(args.repo_root, args.work_dir, reset=not args.no_reset), ensure_ascii=False, indent=2))
    return 0
