"""Deterministic local demo bootstrap for contributor onboarding."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Dict

from scripts.skill2workflow_testing._smoke_workspace import prepare_smoke_workspace, smoke_workspace_session
from skill2workflow.compiler import compile_ir_to_workflow, validate_workflow
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.dashboard import build_control_snapshot
from skill2workflow.parser import parse_skill_file
from skill2workflow.visualizer import workflow_to_litegraph


DEFAULT_WORK_DIR = Path(tempfile.gettempdir()) / "skill2workflow-demo"
DEFAULT_UI_URL = "http://localhost:4173/web/control.html"


def run_demo_bootstrap(repo_root: Path, work_dir: Path = DEFAULT_WORK_DIR, reset: bool = True) -> Dict[str, object]:
    """Generate local demo artifacts from committed examples."""
    repo_root = Path(repo_root).resolve()
    with smoke_workspace_session(repo_root, work_dir, kind='demo', reset=reset) as workspace:
        return _run_demo_in_workspace(repo_root, workspace)


def _run_demo_in_workspace(repo_root: Path, work_dir: Path) -> Dict[str, object]:
    artifacts_dir = work_dir / "artifacts"
    state_dir = work_dir / "state"
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)

    skill_path = repo_root / "examples" / "skills" / "approval-flow" / "SKILL.md"
    if not skill_path.exists():
        raise ValueError(f"demo skill not found: {skill_path}")

    workflow = compile_ir_to_workflow(parse_skill_file(skill_path))
    errors = validate_workflow(workflow)
    if errors:
        raise ValueError("; ".join(errors))

    workflow_path = artifacts_dir / "workflow.json"
    litegraph_path = artifacts_dir / "workflow.litegraph.json"
    snapshot_path = artifacts_dir / "control-plane-snapshot.json"

    _write_json(workflow_path, workflow)
    _write_json(litegraph_path, workflow_to_litegraph(workflow))

    workflow_meta = workflow.get("workflow", {})
    if not isinstance(workflow_meta, dict):
        raise ValueError("workflow.workflow must be an object")
    workflow_id = str(workflow_meta.get("id", "workflow"))
    workflow_version = str(workflow_meta.get("version", "0.1.0"))

    control = LocalControlPlane(state_dir)
    control.publish_workflow(workflow)
    run_state = control.run_published_workflow(workflow_id, workflow_version)
    if run_state.get("status") == "waiting":
        run_state = control.resume_published_run(str(run_state["run_id"]), approved=True)

    snapshot = build_control_snapshot(state_dir)
    _write_json(snapshot_path, snapshot)

    return {
        "ok": True,
        "work_dir": str(work_dir),
        "state_dir": str(state_dir),
        "workflow_id": workflow_id,
        "workflow_version": workflow_version,
        "run_id": run_state.get("run_id", ""),
        "run_status": run_state.get("status", ""),
        "artifacts": {
            "workflow": str(workflow_path),
            "litegraph": str(litegraph_path),
            "snapshot": str(snapshot_path),
        },
        "snapshot_summary": snapshot.get("summary", {}),
        "commands": {
            "run_demo": f"python3 scripts/demo_bootstrap.py --work-dir {work_dir}",
            "serve_ui": "python3 -m http.server 4173",
            "ui_url": DEFAULT_UI_URL,
        },
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="demo_bootstrap", description="Generate local demo onboarding artifacts.")
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--work-dir", type=Path, default=DEFAULT_WORK_DIR)
    parser.add_argument("--no-reset", action="store_true", help="Keep existing demo work directory contents.")
    args = parser.parse_args(argv)

    try:
        result = run_demo_bootstrap(args.repo_root, args.work_dir, reset=not args.no_reset)
    except (OSError, RuntimeError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _reset_work_dir(repo_root: Path, work_dir: Path) -> Path:
    return prepare_smoke_workspace(repo_root, work_dir, kind='demo', reset=True)


def _write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
