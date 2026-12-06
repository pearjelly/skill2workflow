"""Bounded, descriptor-bound reads for immutable Workflow artifacts."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .security.safe_io import read_stable_regular_file
from ._json_values import encode_finite_json


MAX_WORKFLOW_ARTIFACT_BYTES = 2 * 1024 * 1024
WORKFLOW_CANDIDATE_MISMATCH = "workflow candidate checksum does not match the reviewed draft"


class WorkflowCandidateMismatch(ValueError):
    def __init__(self):
        super().__init__(WORKFLOW_CANDIDATE_MISMATCH)


def validate_expected_candidate_checksum(value: object) -> str:
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)):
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
