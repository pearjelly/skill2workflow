"""Prove the local Skill-to-controlled-runtime authoring journey."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Dict, Optional, Sequence

from scripts.skill2workflow_testing._smoke_workspace import prepare_smoke_workspace, smoke_workspace_session
from skill2workflow.authoring_artifacts import (
    create_authoring_artifacts,
    load_verified_authoring_workflow,
    repair_authoring_artifacts,
    verify_authoring_artifacts,
)
from skill2workflow.bundles import create_workflow_bundle, verify_workflow_bundle
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.dashboard import build_control_snapshot


AUTHORING_DELIVERY_EVIDENCE_SCHEMA_VERSION = (
    "skill2workflow-authoring-delivery-evidence-0.1.0"
)
DEFAULT_WORK_DIR = Path(tempfile.gettempdir()) / "skill2workflow-authoring-delivery"
_REPO_ROOT = Path(__file__).resolve().parents[2]


def run_authoring_delivery_smoke(
    work_dir: Path = DEFAULT_WORK_DIR,
    *,
    reset: bool = True,
    repo_root: Optional[Path] = None,
) -> Dict[str, object]:
    """Run a private authoring set through Bundle publication and gate decisions.

    This deterministic local drill creates no network listener, external
    connector, credential, or live provider request. It is evidence that the
    documented authoring handoff reaches the existing durable runtime boundary.
    """

    with smoke_workspace_session(repo_root or _REPO_ROOT, work_dir,
                                 kind='authoring-delivery', reset=reset) as root:
        return _run_authoring_in_workspace(root)


def _run_authoring_in_workspace(root: Path) -> Dict[str, object]:
    source = root / "SKILL.md"
    authoring_dir = root / "authoring"
    authoring_backup_dir = root / "authoring-before-repair"
    bundle = root / "authoring-delivery.s2w"
    artifacts_dir = root / "artifacts"
    state_dir = root / "state"
    artifacts_dir.mkdir(mode=0o700)
    state_dir.mkdir(mode=0o700)
    source.write_text(_SMOKE_SKILL, encoding="utf-8")
    source.chmod(0o600)

    export = create_authoring_artifacts(source, authoring_dir)
    (authoring_dir / "workflow.json").write_text("{}", encoding="utf-8")
    damaged_authoring_verification = verify_authoring_artifacts(authoring_dir)
    authoring_repair = repair_authoring_artifacts(
        source,
        authoring_dir,
        authoring_backup_dir,
    )
    authoring_verification = verify_authoring_artifacts(authoring_dir)
    workflow = load_verified_authoring_workflow(authoring_dir)
    bundle_result = create_workflow_bundle(workflow, bundle)
    bundle_verification = verify_workflow_bundle(bundle)

    control = LocalControlPlane(state_dir, storage="sqlite")
    publication = control.publish_workflow(workflow)

    def decide(idempotency_key, *, approved):
        trigger = control.trigger_workflow({
            "workflow_id": str(publication["workflow_id"]),
            "version": str(publication["version"]),
            "source": "local-authoring-delivery-smoke",
            "idempotency_key": idempotency_key,
            "input": {},
        })
        run_id = str(trigger["run_id"])
        waiting = control.get_run(run_id)
        decided = control.resume_published_run(run_id, approved=approved)
        return waiting, decided, control.list_audit_events(run_id=run_id)

    waiting, completed, audit_events = decide("authoring-delivery-001", approved=True)
    rejected_waiting, rejected, rejected_audit_events = decide("authoring-delivery-002", approved=False)
    snapshot = build_control_snapshot(state_dir, storage="sqlite")

    artifacts = {"bundle": str(bundle)}
    reports = {
        "authoring_verification": ("authoring-verification.json", authoring_verification),
        "damaged_authoring_verification": ("damaged-authoring-verification.json", damaged_authoring_verification),
        "authoring_repair": ("authoring-repair.json", authoring_repair),
        "bundle_verification": ("bundle-verification.json", bundle_verification),
        "run": ("run.json", completed),
        "audit": ("audit.json", audit_events),
        "rejected_run": ("rejected-run.json", rejected),
        "rejected_audit": ("rejected-audit.json", rejected_audit_events),
        "snapshot": ("control-plane-snapshot.json", snapshot),
    }
    for key, (filename, report) in reports.items():
        path = artifacts_dir / filename
        _write_private_json(path, report)
        artifacts[key] = str(path)

    checks = {
        "authoring_exported": export.get("valid") is True,
        "damaged_authoring_detected": damaged_authoring_verification.get("valid") is False,
        "authoring_repaired": authoring_repair.get("valid") is True
        and authoring_repair.get("previous_valid") is False,
        "authoring_verified": authoring_verification.get("valid") is True,
        "bundle_created": bundle_result.get("valid") is True and bundle.is_file(),
        "bundle_verified": bundle_verification.get("valid") is True,
        "published": publication.get("status") == "published",
        "initial_human_gate_waiting": waiting.get("status") == "waiting",
        "approved_run_completed": completed.get("status") == "completed",
        "audit_recorded": any(event.get("type") == "run_completed" for event in audit_events),
        "rejected_human_gate_waiting": rejected_waiting.get("status") == "waiting",
        "rejected_run_failed": rejected.get("status") == "failed",
        "rejection_audit_recorded": any(
            event.get("type") == "run_failed" for event in rejected_audit_events
        ),
        "snapshot_recorded": snapshot.get("summary", {}).get("run_status_counts")
        == {"completed": 1, "failed": 1},
    }
    return {
        "schema_version": AUTHORING_DELIVERY_EVIDENCE_SCHEMA_VERSION,
        "status": "passed" if all(checks.values()) else "failed",
        "checks": checks,
        "damaged_authoring_valid": damaged_authoring_verification.get("valid") is True,
        "repaired_authoring_valid": authoring_verification.get("valid") is True,
        "initial_run_status": str(waiting.get("status") or ""),
        "final_run_status": str(completed.get("status") or ""),
        "rejected_initial_run_status": str(rejected_waiting.get("status") or ""),
        "rejected_final_run_status": str(rejected.get("status") or ""),
        "artifacts": artifacts,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, default=DEFAULT_WORK_DIR)
    parser.add_argument("--repo-root", type=Path, default=_REPO_ROOT)
    parser.add_argument("--no-reset", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = run_authoring_delivery_smoke(args.work_dir, reset=not args.no_reset, repo_root=args.repo_root)
    except (OSError, RuntimeError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if result["status"] == "passed" else 1


def _reset_work_dir(work_dir: Path, *, repo_root: Optional[Path] = None) -> Path:
    return prepare_smoke_workspace(repo_root or _REPO_ROOT, work_dir, kind='authoring-delivery', reset=True)


def _write_private_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    path.chmod(0o600)


_SMOKE_SKILL = """---
name: authoring-delivery-smoke
description: local authoring delivery verification
---

## Checklist

1. Ask user for approval — private authoring delivery instruction
2. Verify completion
"""
