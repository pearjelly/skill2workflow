"""Local trigger envelope helpers."""

from __future__ import annotations

import copy
import hashlib
import json
import re
import uuid
from typing import Dict, Optional

from ._json_values import encode_finite_json
from ._operator_text import operator_text

Trigger = Dict[str, object]
MAX_IDEMPOTENCY_KEY_BYTES = 128
MAX_TRIGGER_INPUT_BYTES = 1024 * 1024
TRIGGER_RUN_REVIEW_SCHEMA_VERSION = "skill2workflow-trigger-run-review-0.1.0"
MAX_TRIGGER_RUN_REVIEW_BYTES = 4096
_IDEMPOTENCY_KEY_PATTERN = re.compile(r"^[A-Za-z0-9_.:+-]+$")
_TRIGGER_REVIEW_RUN_ID = re.compile(r"run_[A-Za-z0-9_-]{1,124}")


class TriggerIdempotencyError(ValueError):
    """Raised when a durable trigger key cannot safely be reused."""

    _MESSAGES = {
        "conflict": "idempotency key conflicts with an existing request",
        "unresolved": "idempotency key has an unresolved outcome; inspect existing run and audit evidence before retrying",
    }
    status_code = 409

    def __init__(self, reason: str):
        if reason not in self._MESSAGES:
            reason = "unresolved"
        self.reason = reason
        super().__init__(self._MESSAGES[reason])


def valid_trigger_idempotency_key(value: object) -> bool:
    """Check a required key; every character in the allowed alphabet is ASCII."""
    return (isinstance(value, str) and 1 <= len(value) <= MAX_IDEMPOTENCY_KEY_BYTES
            and _IDEMPOTENCY_KEY_PATTERN.fullmatch(value) is not None)


def normalize_trigger_request(request: object) -> Trigger:
    """Validate and normalize a local trigger request envelope."""

    if not isinstance(request, dict):
        raise ValueError("trigger request must be a JSON object")

    workflow_id = _required_text(request, "workflow_id")
    version = _required_text(request, "version")
    trigger_input = request.get("input", {})
    if trigger_input is None:
        trigger_input = {}
    if not isinstance(trigger_input, dict):
        raise ValueError("trigger input must be a JSON object")
    normalized_input = normalize_trigger_input(trigger_input)
    idempotency_key = _optional_text(request, "idempotency_key")
    if idempotency_key and not valid_trigger_idempotency_key(idempotency_key):
        raise ValueError(
            "idempotency_key must contain only letters, numbers, _, ., :, +, or - "
            f"and be at most {MAX_IDEMPOTENCY_KEY_BYTES} UTF-8 bytes"
        )

    return {
        "trigger_id": _optional_text(request, "trigger_id") or f"trigger_{uuid.uuid4().hex[:12]}",
        "workflow_id": workflow_id,
        "version": version,
        "source": _optional_text(request, "source") or "local",
        "idempotency_key": idempotency_key,
        "input": normalized_input,
        "input_keys": sorted(normalized_input.keys()),
    }


def normalize_trigger_input(value: object, label: str = "trigger input") -> Dict[str, object]:
    """Copy one JSON object under the shared bounded trigger-input contract."""

    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a JSON object")
    return _json_object_copy(value, label)


def trigger_request_fingerprint(trigger: Trigger) -> str:
    """Hash the replay-relevant trigger request without persisting its values."""

    payload = {
        "workflow_id": str(trigger.get("workflow_id", "")),
        "version": str(
            trigger.get("idempotency_version", trigger.get("version", ""))
        ),
        "source": str(trigger.get("source", "")),
        "idempotency_key": str(trigger.get("idempotency_key", "")),
        "input": copy.deepcopy(trigger.get("input", {}))
        if isinstance(trigger.get("input", {}), dict)
        else {},
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def trigger_audit_fields(trigger: Trigger) -> Dict[str, object]:
    """Return compact trigger metadata suitable for control-plane audit events."""

    return {
        "trigger_id": str(trigger.get("trigger_id", "")),
        "trigger_source": str(trigger.get("source", "local")),
        "idempotency_key": str(trigger.get("idempotency_key", "")),
        "input_keys": list(trigger.get("input_keys", [])) if isinstance(trigger.get("input_keys"), list) else [],
    }


def trigger_response(trigger: Trigger, state: Dict[str, object]) -> Dict[str, object]:
    """Return a compact response for a triggered published run."""

    return {
        "trigger_id": str(trigger.get("trigger_id", "")),
        "workflow_id": str(trigger.get("workflow_id", "")),
        "workflow_version": str(trigger.get("version", "")),
        "run_id": str(state.get("run_id", "")),
        "run_status": str(state.get("status", "")),
        "source": str(trigger.get("source", "local")),
        "idempotency_key": str(trigger.get("idempotency_key", "")),
        "input_keys": list(trigger.get("input_keys", [])) if isinstance(trigger.get("input_keys"), list) else [],
    }


def valid_trigger_run_review(report: object, workflow_id=None) -> bool:
    """Validate the bounded, value-free run locator at both wire boundaries."""
    if not isinstance(report, dict) or set(report) != {
        "schema_version", "run_id", "workflow_id", "workflow_version", "run_status",
    }:
        return False
    run_id, version, status = report["run_id"], report["workflow_version"], report["run_status"]
    reported_workflow = report["workflow_id"]
    return (
        report["schema_version"] == TRIGGER_RUN_REVIEW_SCHEMA_VERSION
        and _valid_run_review_text(reported_workflow)
        and (workflow_id is None or reported_workflow == workflow_id)
        and isinstance(run_id, str) and _TRIGGER_REVIEW_RUN_ID.fullmatch(run_id) is not None
        and _valid_run_review_text(version)
        and isinstance(status, str) and status in {
            "created", "running", "waiting", "completed", "failed", "cancelled", "interrupted",
        }
    )


def render_trigger_run_review_text(report: Dict[str, object]) -> str:
    """Present a validated lookup result without including original request data."""
    return _render_saved_run_text(report)


def render_recurring_dispatch_run_review_text(report: Dict[str, object]) -> str:
    """Present the bound run without claiming a dispatch outcome or writing a review."""
    return _render_saved_run_text(report["run"], dispatch_id=report["dispatch_id"])


def _render_saved_run_text(report: Dict[str, object], *, dispatch_id: Optional[str] = None) -> str:
    status = report["run_status"]
    run_id = operator_text(report["run_id"])
    workflow = f'{operator_text(report["workflow_id"])}@{operator_text(report["workflow_version"])}'
    guidance = {
        "interrupted": "The external outcome is unknown. Reconcile with the provider before taking action.",
        "waiting": "Review the current waiting gate before deciding.",
        "completed": "Completion does not prove an external action succeeded.",
        "failed": "Review the last node and any provider evidence.",
        "cancelled": "Review the last node and any provider evidence.",
    }.get(status, "Check its current status before taking action.")
    lines = [f"{'Trigger' if dispatch_id is None else 'Dispatch'} run found: {status}"]
    if dispatch_id is not None:
        lines.append(f"Dispatch: {operator_text(dispatch_id)}")
    lines.extend([
        f"Run: {run_id}", f"Workflow: {workflow}", guidance,
        f"Inspect the run with service-show {run_id}, using the same service address and token file.",
    ])
    if status == "interrupted":
        lines.append(f"Read its recorded attempts with service-run-events {run_id} --format text "
                     "using that same service address and token file.")
    if dispatch_id is None:
        lines.extend(["Do not resubmit the trigger or use a new key based on this lookup.",
                      "No trigger was submitted by this lookup."])
    else:
        lines.extend(["Finding a run does not resolve the dispatch. Do not replay it based on this lookup.",
                      "This lookup did not write a review or start a run."])
    return "\n".join(lines) + "\n"


def _valid_run_review_text(value: object) -> bool:
    return (isinstance(value, str) and 1 <= len(value) <= 128
            and all(ord(char) >= 0x20 and ord(char) != 0x7f and not 0xd800 <= ord(char) <= 0xdfff for char in value))


def trigger_run_context(trigger: Trigger) -> Dict[str, object]:
    """Return durable run context derived from a normalized trigger."""

    return {
        "trigger": {
            "trigger_id": str(trigger.get("trigger_id", "")),
            "source": str(trigger.get("source", "local")),
            "idempotency_key": str(trigger.get("idempotency_key", "")),
            "input_keys": list(trigger.get("input_keys", [])) if isinstance(trigger.get("input_keys"), list) else [],
        },
        "input": copy.deepcopy(trigger.get("input", {})) if isinstance(trigger.get("input"), dict) else {},
    }


def _required_text(request: Dict[str, object], key: str) -> str:
    value = request.get(key)
    if value is None:
        raise ValueError(f"{key} is required")
    text = _utf8_text(value, key)
    if text.strip() == "":
        raise ValueError(f"{key} is required")
    return text


def _optional_text(request: Dict[str, object], key: str) -> str:
    value = request.get(key, "")
    if value is None:
        return ""
    return _utf8_text(value, key)


def _utf8_text(value: object, key: str) -> str:
    text = str(value)
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(f"{key} must be valid UTF-8") from None
    return text


def _json_object_copy(value: Dict[str, object], label: str) -> Dict[str, object]:
    encoded = encode_finite_json(value, label=label)
    if len(encoded) > MAX_TRIGGER_INPUT_BYTES:
        raise ValueError(
            f"{label} exceeds {MAX_TRIGGER_INPUT_BYTES} bytes"
        )
    try:
        copied = json.loads(encoded)
    except (TypeError, ValueError, json.JSONDecodeError) as error:
        raise ValueError(f"{label} must be JSON serializable: {error}") from error
    if not isinstance(copied, dict):
        raise ValueError(f"{label} must be a JSON object")
    return copied
