"""Aggregate, redacted production-readiness checks for the service boundary."""

from __future__ import annotations

import hashlib
import stat
from pathlib import Path
from typing import Dict, List

from .dashboard import (
    MAX_REMOTE_WORKFLOW_ARTIFACT_REPORT_ISSUES,
    build_workflow_artifact_report_from_control,
)
from .state_layout import VERSIONED_LAYOUTS, inspect_state_layout


OPERATIONAL_READINESS_SCHEMA_VERSION = (
    "skill2workflow-operational-readiness-0.1.0"
)
WORKSPACE_READINESS_SCHEMA_VERSION = "skill2workflow-workspace-readiness-0.1.0"
WORKSPACE_DISPATCH_READINESS_SCHEMA_VERSION = "skill2workflow-workspace-readiness-0.2.0"
MAX_WORKSPACE_READINESS_REQUEST_BYTES = 256
WORKSPACE_READINESS_MISMATCH = "operational readiness workspace mismatch"


def workspace_readiness_proof(state_dir: Path, challenge: str) -> str:
    """Compare same-host directory identity without transferring a path or inode."""
    return _workspace_proof_for_identity(_workspace_directory_identity(state_dir), challenge)


def _workspace_directory_identity(state_dir: Path) -> tuple[int, int]:
    identity = state_dir.lstat()
    if not stat.S_ISDIR(identity.st_mode) or not identity.st_ino:
        raise ValueError("workspace identity unavailable")
    return identity.st_dev, identity.st_ino


def _workspace_proof_for_identity(identity: tuple[int, int], challenge: str) -> str:
    if not _workspace_hex(challenge, 32):
        raise ValueError("workspace readiness challenge is invalid")
    device, inode = identity
    material = f"{WORKSPACE_READINESS_SCHEMA_VERSION}:{challenge}:{device}:{inode}"
    return hashlib.sha256(material.encode("ascii")).hexdigest()


def validate_workspace_readiness_request(payload):
    from .domain.requests import WORKSPACE_PROOF
    payload = WORKSPACE_PROOF.parse(payload, "operational readiness workspace check rejected")
    return payload["challenge"], payload["workspace_proof"]


def _workspace_hex(value, size):
    return isinstance(value, str) and len(value) == size and all(char in "0123456789abcdef" for char in value)


def _operational_readiness_blockers(*, service_ready: bool, state_layout: str,
                                    artifacts: str, audit: str, backup: str) -> List[str]:
    """Derive the fixed aggregate reasons from the individual observations."""
    reasons = []
    if not service_ready:
        reasons.append("service_not_ready")
    if state_layout not in VERSIONED_LAYOUTS and state_layout != "skill2workflow-postgres-layout-0.2.0":
        reasons.append("state_layout_not_current")
    if artifacts == "attention":
        reasons.append("workflow_artifacts_attention")
    elif artifacts == "unavailable":
        reasons.append("workflow_artifacts_unavailable")
    if audit in {"invalid", "legacy_unsealed"}:
        reasons.append("audit_integrity_not_valid")
    elif audit == "unavailable":
        reasons.append("audit_integrity_unavailable")
    if backup == "unavailable":
        reasons.append("offline_backup_unavailable")
    return reasons


def service_layout_version(service):
    if service.config.storage == "postgres":
        return service.backend.layout_version
    return inspect_state_layout(Path(service.config.state_dir))


def build_operational_readiness_report(service) -> Dict[str, object]:
    """Build one fixed, value-free readiness report without changing state."""

    state_dir = Path(service.config.state_dir)
    state_layout = service_layout_version(service)
    postgres = service.config.storage == "postgres"
    artifact = _artifact_check(service)
    audit = _audit_check(service)
    if postgres:
        backup = {"status": "not_applicable", "active_scheduler_lease": None}
        notes = ["postgres_backup_requires_external_verification"]
    else:
        backup = _backup_check(state_dir)
        notes = ["offline_backup_requires_stop"] if backup["status"] == "blocked" else []

    # The scans can outlast a shutdown or lease transition. Check the live
    # admission facts after them, and never call a known contradiction ready.
    readiness_status, _ = service.readiness()
    scheduler_lease_owned = bool(service.scheduler.dispatcher.has_lease())
    lifecycle_status = service.status
    service_ready = readiness_status == 200 and (postgres or scheduler_lease_owned) and lifecycle_status == "ready"
    blocking_reasons = _operational_readiness_blockers(
        service_ready=service_ready, state_layout=state_layout, artifacts=artifact["status"],
        audit=audit["status"], backup=backup["status"],
    )

    return {
        "schema_version": OPERATIONAL_READINESS_SCHEMA_VERSION,
        "status": "ready" if not blocking_reasons else "attention",
        "service": {
            "status": lifecycle_status,
            "ready": service_ready,
            "storage": service.config.storage,
            "state_layout_version": state_layout,
            "scheduler_lease_owned": scheduler_lease_owned,
        },
        "checks": {
            "workflow_artifacts": artifact,
            "audit_integrity": audit,
            "offline_backup": backup,
        },
        "blocking_reasons": blocking_reasons,
        "operator_notes": notes,
    }


def _artifact_check(service) -> Dict[str, object]:
    try:
        report = build_workflow_artifact_report_from_control(
            service.control_plane,
            max_issues=MAX_REMOTE_WORKFLOW_ARTIFACT_REPORT_ISSUES,
        )
        summary = report["summary"]
        status = report["status"]
        if status not in {"clean", "attention"}:
            raise ValueError("workflow artifact report status is invalid")
        return {"status": status, "issue_count": int(summary["issue_count"])}
    except (KeyError, TypeError, ValueError, OSError):
        return {"status": "unavailable", "issue_count": None}


def _audit_check(service) -> Dict[str, object]:
    try:
        result = service.control_plane.verify_audit_integrity()
        status = result.get("status")
        if status not in {"valid", "invalid", "legacy_unsealed"}:
            raise ValueError("audit integrity status is invalid")
        return {"status": status}
    except (AttributeError, KeyError, TypeError, ValueError, OSError):
        return {"status": "unavailable"}


def _backup_check(state_dir: Path) -> Dict[str, object]:
    from .backup import build_state_backup_readiness_report

    try:
        report = build_state_backup_readiness_report(state_dir)
        status = report["status"]
        if status not in {"ready", "blocked"}:
            raise ValueError("backup readiness status is invalid")
        return {
            "status": status,
            "active_scheduler_lease": bool(report["active_scheduler_lease"]),
        }
    except (KeyError, TypeError, ValueError, OSError):
        return {"status": "unavailable", "active_scheduler_lease": None}
