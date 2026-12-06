"""Bounded, descriptor-bound reads for immutable Workflow artifacts."""

from __future__ import annotations

import hashlib
import json
import stat
from pathlib import Path

from .security.safe_io import path_has_symlink_component, read_stable_regular_file
from ._json_values import canonical_json_checksum, encode_finite_json, is_sha256


MAX_WORKFLOW_ARTIFACT_BYTES = 2 * 1024 * 1024
WORKFLOW_CANDIDATE_MISMATCH = "workflow candidate checksum does not match the reviewed draft"


class WorkflowCandidateMismatch(ValueError):
    def __init__(self):
        super().__init__(WORKFLOW_CANDIDATE_MISMATCH)


def validate_expected_candidate_checksum(value: object) -> str:
    if not is_sha256(value):
        raise ValueError("expected candidate checksum must be a lowercase SHA-256 hex digest")
    return value


def encode_workflow_artifact(value: object) -> bytes:
    """Serialize one published artifact without exceeding its byte boundary."""

    raw = encode_finite_json(value, label="workflow artifact", indent=2, sort_keys=False, compact=False)
    if len(raw) > MAX_WORKFLOW_ARTIFACT_BYTES:
        raise ValueError(
            f"workflow artifact exceeds {MAX_WORKFLOW_ARTIFACT_BYTES} bytes"
        )
    return raw


def read_workflow_artifact_bytes(path: Path) -> bytes:
    return read_stable_regular_file(path, label="workflow artifact", max_bytes=MAX_WORKFLOW_ARTIFACT_BYTES,
                                    oversized_message=f"workflow artifact exceeds {MAX_WORKFLOW_ARTIFACT_BYTES} bytes",
                                    owner_only=False, preserve_os_errors=True)


def read_workflow_artifact(path: Path):
    return json.loads(read_workflow_artifact_bytes(path).decode("utf-8"))


def workflow_content_checksum(workflow: object) -> str:
    """Digest the canonical JSON of a finite Workflow DSL object."""
    return hashlib.sha256(encode_finite_json(workflow, label="workflow document")).hexdigest()


def publication_candidate_checksum(workflow: dict) -> str:
    """Use the status projection applied by immutable publication."""
    metadata = workflow.get("workflow")
    if not isinstance(metadata, dict):
        raise ValueError("workflow.workflow must be an object")
    candidate = {**workflow, "workflow": {**metadata, "status": "published"}}
    return workflow_content_checksum(candidate)


def workflow_artifact_issue(state_dir: Path, path: Path, checksum: str):
    return inspect_workflow_artifact(state_dir, path, checksum)[1]


def inspect_workflow_artifact(state_dir: Path, path: Path, checksum: str):
    """Return the decoded artifact and the same integrity diagnosis used by inventory and publication."""
    if path_has_symlink_component(state_dir, path):
        return None, "unsafe_artifact"
    try:
        details = path.lstat()
    except FileNotFoundError:
        return None, "missing"
    except (OSError, ValueError):
        return None, "unsafe_artifact"
    if not stat.S_ISREG(details.st_mode):
        return None, "unsafe_artifact"
    if details.st_size > MAX_WORKFLOW_ARTIFACT_BYTES:
        return None, "oversized"
    try:
        workflow = read_workflow_artifact(path)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return None, "invalid_json"
    if not checksum or canonical_json_checksum(workflow) != checksum:
        return None, "checksum_mismatch"
    return workflow, None
