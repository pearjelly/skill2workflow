"""Local-only identity for a reviewed first run; not a credential or an approval."""
import hashlib
import os

from ._json_values import encode_finite_json
from .artifact_io import workflow_content_checksum


PREVIEW_VERSION = "skill2workflow-quickstart-preview-0.1.0"


def validate_preview_checksum(value):
    if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise ValueError("expected preview checksum must be a lowercase SHA-256 hex digest")
    return value


def preview_checksum(skill_text, workflow, normalized_input, input_present, workspace, host, port):
    # Hash only data already accepted by this preparation. Never reopen an
    # input, recompile the source or include a fresh token/run identifier.
    identity = {
        "scope": PREVIEW_VERSION,
        "skill_text_sha256": hashlib.sha256(skill_text.encode("utf-8")).hexdigest(),
        "workflow_sha256": workflow_content_checksum(workflow),
        "input_present": input_present,
        "input": normalized_input,
        "workspace_bytes_hex": os.fsencode(workspace).hex(),
        "host": host,
        "port": port,
    }
    return hashlib.sha256(encode_finite_json(identity, label="quickstart preview")).hexdigest()
