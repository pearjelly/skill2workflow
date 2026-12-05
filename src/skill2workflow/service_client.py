"""Safe client for authenticated self-hosted service actions."""

from __future__ import annotations

import json
import math
import re
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from http.client import HTTPException
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import quote, urlencode, urlsplit, urlunsplit

from .backup import (
    BACKUP_READINESS_SCHEMA_VERSION,
    MAX_REMOTE_BACKUP_INVENTORY_ITEMS,
    MAX_REMOTE_BACKUP_INVENTORY_PAGE_ITEMS,
    REMOTE_BACKUP_INVENTORY_SCHEMA_VERSION,
    REMOTE_BACKUP_INVENTORY_PAGE_SCHEMA_VERSION,
    REMOTE_BACKUP_RETENTION_PLAN_SCHEMA_VERSION,
)
from .retention import RETENTION_READINESS_SCHEMA_VERSION
from .operational_readiness import (
    MAX_WORKSPACE_READINESS_REQUEST_BYTES, OPERATIONAL_READINESS_SCHEMA_VERSION,
    WORKSPACE_READINESS_MISMATCH, WORKSPACE_READINESS_SCHEMA_VERSION,
    WORKSPACE_DISPATCH_READINESS_SCHEMA_VERSION,
    _operational_readiness_blockers, _workspace_directory_identity, _workspace_proof_for_identity,
)
from .dashboard import (
    MAX_RECURRING_SCHEDULE_LIST_ITEMS,
    MAX_RECURRING_SCHEDULE_DISPATCH_LIST_ITEMS,
    MAX_RECURRING_SCHEDULE_DISPATCH_PAGE_ITEMS,
    MAX_RECURRING_SCHEDULE_DISPATCH_REVIEW_RESPONSE_BYTES,
    RECURRING_SCHEDULE_CREATE_SCHEMA_VERSION,
    MAX_RECURRING_SCHEDULE_CREATE_RESPONSE_BYTES,
    RECURRING_SCHEDULE_UPDATE_SCHEMA_VERSION,
    MAX_RECURRING_SCHEDULE_UPDATE_RESPONSE_BYTES,
    RECURRING_SCHEDULE_PATCH_SCHEMA_VERSION,
    MAX_RECURRING_SCHEDULE_PATCH_RESPONSE_BYTES,
    RECURRING_SCHEDULE_DELETE_SCHEMA_VERSION,
    MAX_RECURRING_SCHEDULE_DELETE_RESPONSE_BYTES,
    MAX_REMOTE_WORKFLOW_ARTIFACT_REPORT_ISSUES,
    MAX_WORKFLOW_INVENTORY_ITEMS,
    WORKFLOW_INVENTORY_SCHEMA_VERSION,
    RECURRING_SCHEDULE_DISPATCH_LIST_SCHEMA_VERSION,
    RECURRING_SCHEDULE_DISPATCH_PAGE_SCHEMA_VERSION,
    RECURRING_SCHEDULE_DISPATCH_REVIEW_SCHEMA_VERSION,
    RUN_DETAIL_SCHEMA_VERSION,
    RUN_LIST_SCHEMA_VERSION,
    RUN_PAGE_SCHEMA_VERSION,
    MAX_RUN_PAGE_ITEMS,
    AUDIT_EVENT_LIST_SCHEMA_VERSION,
    MAX_AUDIT_EVENT_LIST_ITEMS,
    RECURRING_SCHEDULE_ACTION_SCHEMA_VERSION,
    RECURRING_SCHEDULE_LIST_SCHEMA_VERSION,
    SUPPORT_BUNDLE_SCHEMA_VERSION,
)
from .artifact_io import (
    WORKFLOW_CANDIDATE_MISMATCH, WorkflowCandidateMismatch,
    publication_candidate_checksum, validate_expected_candidate_checksum,
)
from .control_plane import (
    normalize_expected_waiting_sequence,
    MAX_RUN_AUDIT_PAGE_ITEMS,
    MAX_RUN_AUDIT_PAGE_RESPONSE_BYTES,
    MAX_RUN_AUDIT_REPORT_RUNS,
    MAX_RUN_AUDIT_REPORT_TYPES,
    MAX_RUN_AUDIT_SUMMARY_RESPONSE_BYTES,
    RUN_AUDIT_REPORT_SCHEMA_VERSION,
    RUN_AUDIT_PAGE_SCHEMA_VERSION,
    RUN_AUDIT_SUMMARY_SCHEMA_VERSION,
    run_audit_page_cursor,
    run_audit_page_position,
    WORKFLOW_ARTIFACT_REPORT_SCHEMA_VERSION,
    WORKFLOW_DIFF_SCHEMA_VERSION,
)
from .explain import (
    MAX_WORKFLOW_EXPLANATION_EDGES,
    MAX_WORKFLOW_EXPLANATION_INPUT_PROPERTIES,
    MAX_WORKFLOW_EXPLANATION_NODES,
    WORKFLOW_EXPLANATION_SCHEMA_VERSION,
)
from ._json_values import unique_json_object
from .artifact_io import publication_candidate_checksum
from .preflight import (
    HTTP_REQUEST_PREFLIGHT_ISSUES, MappingHints, release_preflight_matches_input,
    WORKFLOW_HTTP_PREFLIGHT_SCHEMA_VERSION, WORKFLOW_HTTP_REQUEST_PREFLIGHT_SCHEMA_VERSION,
    WORKFLOW_RELEASE_REQUEST_PREFLIGHT_SCHEMA_VERSION,
    normalize_preflight_input,
    release_preflight_matches_input,
    MAX_WORKFLOW_PREFLIGHT_INPUT_KEYS,
    MAX_WORKFLOW_PREFLIGHT_ISSUES,
    MAX_WORKFLOW_PREFLIGHT_MAPPINGS,
    MAX_WORKFLOW_PREFLIGHT_NODES,
    WORKFLOW_PREFLIGHT_SCHEMA_VERSION,
    WORKFLOW_HTTP_PREFLIGHT_SCHEMA_VERSION,
    WORKFLOW_HTTP_REQUEST_PREFLIGHT_SCHEMA_VERSION,
    WORKFLOW_RELEASE_PREFLIGHT_SCHEMA_VERSION,
    WORKFLOW_RELEASE_REQUEST_PREFLIGHT_SCHEMA_VERSION,
    WORKFLOW_RELEASE_TARGET_REVIEW_SCHEMA_VERSION,
)
from .service import (
    RUNTIME_INFO_SCHEMA_VERSION,
    SERVICE_SCHEMA_VERSION,
    WORKFLOW_RELEASE_SCHEMA_VERSION,
    WORKFLOW_PROMOTION_SCHEMA_VERSION,
    WORKFLOW_DEPRECATION_SCHEMA_VERSION,
    WORKFLOW_DSL_SCHEMA_VERSION,
    read_service_bearer_token,
)
from .storage import AUDIT_INTEGRITY_ALGORITHM, AUDIT_INTEGRITY_SCHEMA_VERSION
from .run_audit_scan import DEFAULT_RUN_AUDIT_SCAN_PAGES, scan_run_audit_pages
from .triggers import MAX_TRIGGER_RUN_REVIEW_BYTES, normalize_trigger_request, valid_trigger_run_review
from .schedules import (
    MAX_RECURRING_SCHEDULE_EDIT_STATE_BYTES, RECURRING_DISPATCH_RUN_REVIEW_SCHEMA_VERSION,
    MAX_RECURRING_SCHEDULE_UPDATE_RECEIPT_BYTES,
    normalize_recurring_schedule_definition, valid_recurring_schedule_edit_state,
    valid_recurring_schedule_update_receipt, validate_recurring_key_prefix,
    validate_recurring_schedule_revision, validate_recurring_schedule_update_operation,
    validate_recurring_schedule_update_operation_id,
)
from .webhooks import MAX_REQUEST_BODY_BYTES


MAX_SERVICE_ACTION_RESPONSE_BYTES = 64 * 1024
MAX_RUN_PAGE_RESPONSE_BYTES = 64 * 1024
MAX_AUDIT_EVENT_LIST_RESPONSE_BYTES = 64 * 1024
MAX_SUPPORT_BUNDLE_RESPONSE_BYTES = 128 * 1024
MAX_AUDIT_CONSISTENCY_RESPONSE_BYTES = 64 * 1024
MAX_RECURRING_SCHEDULE_LIST_RESPONSE_BYTES = 64 * 1024
MAX_RECURRING_SCHEDULE_DISPATCH_LIST_RESPONSE_BYTES = 64 * 1024
MAX_RECURRING_SCHEDULE_DISPATCH_PAGE_RESPONSE_BYTES = 64 * 1024
MAX_RECURRING_SCHEDULE_DISPATCH_REVIEW_REQUEST_BYTES = MAX_REQUEST_BODY_BYTES
MAX_RECURRING_SCHEDULE_CREATE_REQUEST_BYTES = MAX_REQUEST_BODY_BYTES
MAX_RECURRING_SCHEDULE_UPDATE_REQUEST_BYTES = MAX_REQUEST_BODY_BYTES
MAX_RECURRING_SCHEDULE_PATCH_REQUEST_BYTES = MAX_REQUEST_BODY_BYTES
MAX_RECURRING_SCHEDULE_DELETE_REQUEST_BYTES = MAX_REQUEST_BODY_BYTES
MAX_WORKFLOW_ARTIFACT_REPORT_RESPONSE_BYTES = 64 * 1024
MAX_BACKUP_READINESS_RESPONSE_BYTES = 16 * 1024
MAX_REMOTE_BACKUP_INVENTORY_RESPONSE_BYTES = 64 * 1024
MAX_REMOTE_BACKUP_INVENTORY_PAGE_RESPONSE_BYTES = 64 * 1024
MAX_REMOTE_BACKUP_RETENTION_PLAN_REQUEST_BYTES = MAX_REQUEST_BODY_BYTES
MAX_REMOTE_BACKUP_RETENTION_PLAN_RESPONSE_BYTES = 16 * 1024
MAX_RETENTION_READINESS_REQUEST_BYTES = 64 * 1024
MAX_RETENTION_READINESS_RESPONSE_BYTES = 16 * 1024
MAX_OPERATIONAL_READINESS_RESPONSE_BYTES = 16 * 1024
SERVICE_PROBE_SCHEMA_VERSION = "skill2workflow-service-probe-0.1.0"
MAX_SERVICE_PROBE_RESPONSE_BYTES = 8 * 1024
SERVICE_PROBE_TIMEOUT_SECONDS = 5
SERVICE_WAIT_DEFAULT_TIMEOUT_SECONDS = 60.0
SERVICE_WAIT_MAX_TIMEOUT_SECONDS = 300.0
SERVICE_WAIT_DEFAULT_POLL_INTERVAL_SECONDS = 1.0
SERVICE_WAIT_MAX_POLL_INTERVAL_SECONDS = 10.0
MAX_AUDIT_INTEGRITY_RESPONSE_BYTES = 16 * 1024
MAX_RUNTIME_INFO_RESPONSE_BYTES = 16 * 1024
MAX_REMOTE_TRIGGER_REQUEST_BYTES = MAX_REQUEST_BODY_BYTES
MAX_REMOTE_WORKFLOW_RELEASE_REQUEST_BYTES = MAX_REQUEST_BODY_BYTES
MAX_REMOTE_WORKFLOW_RELEASE_RESPONSE_BYTES = 16 * 1024
MAX_REMOTE_WORKFLOW_RELEASE_PREFLIGHT_REQUEST_BYTES = MAX_REQUEST_BODY_BYTES
MAX_REMOTE_WORKFLOW_RELEASE_PREFLIGHT_RESPONSE_BYTES = 64 * 1024
MAX_REMOTE_WORKFLOW_PROMOTION_REQUEST_BYTES = MAX_REQUEST_BODY_BYTES
MAX_REMOTE_WORKFLOW_PROMOTION_RESPONSE_BYTES = 16 * 1024
MAX_REMOTE_WORKFLOW_DIFF_RESPONSE_BYTES = 64 * 1024
MAX_REMOTE_WORKFLOW_DEPRECATION_REQUEST_BYTES = MAX_REQUEST_BODY_BYTES
MAX_REMOTE_WORKFLOW_DEPRECATION_RESPONSE_BYTES = 16 * 1024
MAX_REMOTE_WORKFLOW_DEPRECATION_ALIASES = 16
MAX_REMOTE_WORKFLOW_INVENTORY_RESPONSE_BYTES = 64 * 1024
MAX_REMOTE_WORKFLOW_EXPLANATION_RESPONSE_BYTES = 64 * 1024
MAX_REMOTE_WORKFLOW_PREFLIGHT_REQUEST_BYTES = MAX_REQUEST_BODY_BYTES
MAX_REMOTE_WORKFLOW_PREFLIGHT_RESPONSE_BYTES = 64 * 1024
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}
_WORKFLOW_ALIAS_PATTERN = re.compile(r"^[a-z][a-z0-9._-]{0,63}$")


class ServiceActionError(ValueError):
    """Raised when a remote service action cannot be completed safely."""

    def __init__(self, message: str = "service action unavailable", status_code: int = 0):
        super().__init__(message)
        self.status_code = int(status_code)


class ApprovalOutcomeUnconfirmed(ServiceActionError):
    """The service may have recorded a guarded decision without a valid reply."""

    def __init__(self, status_code: int = 0):
        super().__init__("approval decision outcome not confirmed", status_code=status_code)


class TriggerPreflightError(ServiceActionError):
    """The guarded trigger was not sent; a safe report may explain the refusal."""

    def __init__(self, message: str, *, report=None, status_code: int = 0):
        super().__init__(f"trigger not sent: {message}", status_code=status_code)
        self.report = report


class TriggerOutcomeUnconfirmed(ServiceActionError):
    """A trigger attempt did not yield a trustworthy receipt."""


class TriggerPreparationInterrupted(KeyboardInterrupt):
    """Interruption in a known preparation stage that cannot submit a trigger."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


def fetch_service_probe(service_url: str) -> Dict[str, object]:
    """Probe health and readiness without credentials or response disclosure."""

    return _fetch_service_probe(service_url)


def _fetch_service_probe(
    service_url: str,
    *,
    deadline: Optional[float] = None,
    monotonic=time.monotonic,
) -> Dict[str, object]:
    health = _fetch_probe_endpoint(
        service_url,
        "/healthz",
        expected_status=200,
        expected_payload={"service": "skill2workflow", "status": "ok"},
        ready_status="ok",
        deadline=deadline,
        monotonic=monotonic,
    )
    readiness = _fetch_probe_endpoint(
        service_url,
        "/readyz",
        expected_status=200,
        expected_payload={
            "service": "skill2workflow",
            "status": "ready",
            "storage": "sqlite",
        },
        ready_status="ready",
        not_ready_status="not_ready",
        deadline=deadline,
        monotonic=monotonic,
    )
    return _service_probe_report(health, readiness)


def _service_probe_report(
    health: Dict[str, object], readiness: Dict[str, object],
) -> Dict[str, object]:
    if health["status"] == "ok" and readiness["status"] == "ready":
        status = "ready"
    elif health["status"] == "ok" and readiness["status"] == "not_ready":
        status = "not_ready"
    else:
        status = "unavailable"
    payload = {
        "schema_version": SERVICE_PROBE_SCHEMA_VERSION,
        "status": status,
        "health": health,
        "readiness": readiness,
    }
    _validate_service_probe(payload)
    return payload


def wait_for_service_ready(
    service_url: str,
    *,
    timeout_seconds: float = SERVICE_WAIT_DEFAULT_TIMEOUT_SECONDS,
    poll_interval_seconds: float = SERVICE_WAIT_DEFAULT_POLL_INTERVAL_SECONDS,
    monotonic=time.monotonic,
    sleep=time.sleep,
) -> Dict[str, object]:
    """Poll the fixed deployment probe until ready or a bounded deadline."""

    timeout = _bounded_wait_number(
        timeout_seconds,
        "timeout_seconds",
        maximum=SERVICE_WAIT_MAX_TIMEOUT_SECONDS,
        allow_zero=True,
    )
    interval = _bounded_wait_number(
        poll_interval_seconds,
        "poll_interval_seconds",
        maximum=SERVICE_WAIT_MAX_POLL_INTERVAL_SECONDS,
        allow_zero=False,
    )
    if timeout == 0:
        return fetch_service_probe(service_url)

    # Invalid origins still fail even when the budget is too small to probe.
    service_endpoint(service_url, "/healthz")
    deadline = float(monotonic()) + timeout
    last_result = None
    while float(monotonic()) < deadline:
        result = _fetch_service_probe(service_url, deadline=deadline, monotonic=monotonic)
        remaining = deadline - float(monotonic())
        if remaining <= 0:
            break
        if result["status"] == "ready":
            return result
        last_result = result
        sleep(min(interval, remaining))
    if last_result is not None:
        return last_result
    return _service_probe_report(
        {"status": "unavailable", "http_status": 0},
        {"status": "unavailable", "http_status": 0},
    )


def _bounded_wait_number(
    value: object,
    name: str,
    *,
    maximum: float,
    allow_zero: bool,
) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        or float(value) < (0 if allow_zero else 0.000001)
        or float(value) > maximum
    ):
        lower = "0" if allow_zero else "greater than 0"
        raise ValueError(f"{name} must be {lower} and at most {maximum:g} seconds")
    return float(value)


def _fetch_probe_endpoint(
    service_url: str,
    path: str,
    *,
    expected_status: int,
    expected_payload: Dict[str, object],
    ready_status: str,
    not_ready_status: str = "",
    deadline: Optional[float] = None,
    monotonic=time.monotonic,
) -> Dict[str, object]:
    endpoint = service_endpoint(service_url, path)
    request = urllib.request.Request(
        endpoint,
        headers={"Accept": "application/json"},
        method="GET",
    )
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirect,
    )
    timeout = SERVICE_PROBE_TIMEOUT_SECONDS
    if deadline is not None:
        timeout = min(timeout, deadline - float(monotonic()))
        if timeout <= 0:
            return {"status": "unavailable", "http_status": 0}
    status_code = 0
    payload = None
    try:
        with opener.open(request, timeout=timeout) as response:
            status_code = int(response.status)
            if _safe_json_response_headers(
                response,
                max_response_bytes=MAX_SERVICE_PROBE_RESPONSE_BYTES,
            ):
                payload = _decode_response(
                    response,
                    max_response_bytes=MAX_SERVICE_PROBE_RESPONSE_BYTES,
                    reject_duplicate_keys=True,
                )
    except urllib.error.HTTPError as error:
        status_code = int(error.code)
        try:
            if _safe_json_response_headers(
                error,
                max_response_bytes=MAX_SERVICE_PROBE_RESPONSE_BYTES,
            ):
                payload = _decode_response(
                    error,
                    max_response_bytes=MAX_SERVICE_PROBE_RESPONSE_BYTES,
                    reject_duplicate_keys=True,
                )
        except (ServiceActionError, OSError, HTTPException):
            payload = None
        finally:
            error.close()
    except ServiceActionError:
        return {"status": "unavailable", "http_status": status_code}
    except (OSError, HTTPException):
        return {"status": "unavailable", "http_status": 0}
    if status_code == expected_status and payload == expected_payload:
        return {"status": ready_status, "http_status": status_code}
    if (
        not_ready_status
        and status_code == 503
        and payload == {"service": "skill2workflow", "status": "not_ready"}
    ):
        return {"status": not_ready_status, "http_status": status_code}
    return {"status": "unavailable", "http_status": status_code}


def post_run_resume(
    service_url: str,
    token_file: Path,
    run_id: str,
    approved: bool,
    *,
    expected_waiting_sequence: Optional[int] = None,
) -> Dict[str, object]:
    """Approve or reject one waiting run through the authenticated service."""

    if not isinstance(approved, bool):
        raise ValueError("approved must be a boolean")
    request = {"approved": approved}
    if expected_waiting_sequence is not None:
        request['expected_waiting_sequence'] = normalize_expected_waiting_sequence(expected_waiting_sequence)
    normalized_run_id = _validate_run_id(run_id)
    guarded = expected_waiting_sequence is not None
    try:
        payload = _post_json(
            service_url,
            token_file,
            f"/runs/{normalized_run_id}/resume",
            request,
            conflict_message="run is not waiting",
            **({"reject_duplicate_keys": True} if guarded else {}),
        )
    except ServiceActionError as error:
        if guarded and (error.status_code == 0 or 200 <= error.status_code < 300 or error.status_code >= 500):
            raise ApprovalOutcomeUnconfirmed(error.status_code) from None
        raise
    if (
        set(payload) != {"run_id", "status", "approved"}
        or payload.get("run_id") != normalized_run_id
        or not isinstance(payload.get("status"), str)
        or not payload.get("status")
        # An older service could return 200/running for a concurrent retry.
        # Its durable choice can be inspected, but this isn't a settled reply.
        or (guarded and payload["status"] not in ("waiting", "completed", "failed", "cancelled", "interrupted"))
        or not isinstance(payload.get("approved"), bool)
        or payload.get("approved") != approved
    ):
        if guarded:
            raise ApprovalOutcomeUnconfirmed(200)
        raise ServiceActionError()
    return payload


def post_run_cancel(
    service_url: str,
    token_file: Path,
    run_id: str,
) -> Dict[str, object]:
    """Request cooperative cancellation for one published run."""

    normalized_run_id = _validate_run_id(run_id)
    payload = _post_json(
        service_url,
        token_file,
        f"/runs/{normalized_run_id}/cancel",
        {},
        conflict_message="run cannot be cancelled",
    )
    if (
        set(payload) != {"run_id", "status"}
        or payload.get("run_id") != normalized_run_id
        or not isinstance(payload.get("status"), str)
        or not payload.get("status")
    ):
        raise ServiceActionError()
    return payload


def fetch_run_detail(
    service_url: str,
    token_file: Path,
    run_id: str,
    *, detail_version: Optional[str] = None,
) -> Dict[str, object]:
    """Fetch one authenticated, redacted operator detail projection."""

    normalized_run_id = _validate_run_id(run_id)
    path = f"/runs/{normalized_run_id}"
    if detail_version is not None:
        if detail_version not in ("0.1.0", "0.2.0"):
            raise ValueError("unsupported run detail version")
        path += "?detail_version=" + detail_version
    payload = _get_json(
        service_url,
        token_file,
        path,
        conflict_message="run detail unavailable",
        reject_duplicate_keys=True,
    )
    _validate_run_detail(payload, normalized_run_id)
    if detail_version is not None and payload["schema_version"] != "skill2workflow-run-detail-" + detail_version:
        raise ServiceActionError("service returned a different run detail version")
    return payload


def fetch_run_event_page(service_url: str, token_file: Path, run_id: str, *, limit=25, before_sequence=None, explain_stop=False):
    """Read exactly one bounded event window. Never fall back to a newer tail."""
    from .run_event_page import MAX_BYTES, SCHEMA, checked_options, validate_event_page

    run_id = _validate_run_id(run_id)
    checked_options(limit, before_sequence)
    path = f"/runs/{run_id}?event_page={2 if explain_stop else 1}&limit={limit}"
    if before_sequence is not None:
        path += f"&before_sequence={before_sequence}"
    try:
        page = _get_json(service_url, token_file, path, conflict_message="event cursor outside current run",
                         max_response_bytes=MAX_BYTES, reject_duplicate_keys=True)
    except ServiceActionError as error:
        if explain_stop and error.status_code == 400:
            raise ServiceActionError("service refused the explained event page; check the service version", status_code=400) from None
        raise
    if page.get("schema_version") == RUN_DETAIL_SCHEMA_VERSION:
        raise ServiceActionError("service returned run detail instead of event history; check the service version")
    if explain_stop and page.get("schema_version") == SCHEMA:
        raise ServiceActionError("service returned ordinary event history instead of the explained page; check the service version")
    try:
        validate_event_page(page, run_id, limit=limit, before_sequence=before_sequence, explain_stop=explain_stop)
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise ServiceActionError("run event page unavailable") from None
    return page


def fetch_run_approval_evidence(service_url: str, token_file: Path, run_id: str,
                                waiting_sequence: int) -> Dict[str, object]:
    """Ask for the exact gate pair; older services return the ordinary detail."""
    from .approval_review import APPROVAL_OUTCOME_SCHEMA_VERSION, _approval_outcome_report

    normalized_run_id = _validate_run_id(run_id)
    sequence = normalize_expected_waiting_sequence(waiting_sequence)
    payload = _get_json(
        service_url, token_file, f"/runs/{normalized_run_id}?approval_outcome={sequence}",
        conflict_message="approval outcome unavailable", reject_duplicate_keys=True,
    )
    schema = payload.get("schema_version")
    if schema == RUN_DETAIL_SCHEMA_VERSION:
        _validate_run_detail(payload, normalized_run_id)
        return payload
    recorded = payload.get("recorded_approved")
    if (schema != APPROVAL_OUTCOME_SCHEMA_VERSION or type(payload.get("waiting_event_sequence")) is not int
            or (recorded is not None and (type(recorded) is not bool
                                          or type(payload.get("decision_event_sequence")) is not int))
            or payload != _approval_outcome_report(normalized_run_id, sequence, recorded)):
        raise ServiceActionError("approval outcome unavailable")
    return payload


def fetch_run_list(
    service_url: str,
    token_file: Path,
) -> Dict[str, object]:
    """Fetch the bounded, authenticated run-discovery projection."""

    payload = _get_json(
        service_url,
        token_file,
        "/runs",
        conflict_message="run list unavailable",
    )
    _validate_run_list(payload)
    return payload


def fetch_run_page(
    service_url: str,
    token_file: Path,
    *,
    max_items: int = MAX_RUN_PAGE_ITEMS,
    cursor: str = "",
    status: str = "",
    workflow_id: str = "",
) -> Dict[str, object]:
    """Fetch one filtered, cursor-paged authenticated run projection."""

    if isinstance(max_items, bool) or not isinstance(max_items, int) or not 1 <= max_items <= MAX_RUN_PAGE_ITEMS:
        raise ValueError("max_items must be an integer from 1 through 100")
    params = {"max_items": str(max_items)}
    if cursor:
        params["cursor"] = str(cursor)
    if status:
        params["status"] = str(status)
    if workflow_id:
        params["workflow_id"] = str(workflow_id)
    payload = _get_json(
        service_url,
        token_file,
        "/api/v1/runs?" + urlencode(params),
        conflict_message="run page unavailable",
        max_response_bytes=MAX_RUN_PAGE_RESPONSE_BYTES,
    )
    _validate_run_page(payload)
    return payload


def fetch_audit_events(
    service_url: str,
    token_file: Path,
    *,
    max_items: int = MAX_AUDIT_EVENT_LIST_ITEMS,
    cursor: str = "",
    workflow_id: str = "",
    workflow_version: str = "",
    run_id: str = "",
    event_type: str = "",
) -> Dict[str, object]:
    """Fetch a bounded, redacted, cursor-paged audit event projection."""

    if isinstance(max_items, bool) or not isinstance(max_items, int) or not 1 <= max_items <= MAX_AUDIT_EVENT_LIST_ITEMS:
        raise ValueError("max_items must be an integer from 1 through 100")
    normalized_workflow_id = _validate_workflow_ref(workflow_id, "workflow_id") if workflow_id else ""
    normalized_workflow_version = _validate_workflow_ref(workflow_version, "workflow_version") if workflow_version else ""
    normalized_run_id = _validate_run_id(run_id) if run_id else ""
    if not isinstance(event_type, str) or len(event_type) > 64 or any(
        ord(char) < 0x20 or ord(char) == 0x7F for char in event_type
    ):
        raise ValueError("event_type must be at most 64 characters")
    if not isinstance(cursor, str) or len(cursor) > 128 or any(
        char not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
        for char in cursor
    ):
        raise ValueError("cursor must be a safe audit event cursor")
    params = {"max_items": str(max_items)}
    if cursor:
        params["cursor"] = cursor
    if normalized_workflow_id:
        params["workflow_id"] = normalized_workflow_id
    if normalized_workflow_version:
        params["workflow_version"] = normalized_workflow_version
    if normalized_run_id:
        params["run_id"] = normalized_run_id
    if event_type:
        params["event_type"] = event_type
    payload = _get_json(
        service_url,
        token_file,
        "/api/v1/audit-events?" + urlencode(params),
        conflict_message="audit event list unavailable",
        max_response_bytes=MAX_AUDIT_EVENT_LIST_RESPONSE_BYTES,
    )
    _validate_audit_event_page(payload)
    return payload


def fetch_recurring_schedule_list(
    service_url: str,
    token_file: Path,
) -> Dict[str, object]:
    """Fetch the bounded, authenticated recurring-schedule projection."""

    payload = _get_json(
        service_url,
        token_file,
        "/api/v1/recurring-schedules",
        conflict_message="recurring schedule list unavailable",
        max_response_bytes=MAX_RECURRING_SCHEDULE_LIST_RESPONSE_BYTES,
    )
    _validate_recurring_schedule_list(payload)
    return payload


def fetch_recurring_schedule_edit_state(service_url: str, token_file: Path, schedule_id: str) -> Dict[str, object]:
    """Fetch one redacted schedule with the current configuration and progress guards."""
    schedule_id = _validate_schedule_id(schedule_id)
    payload = _get_json(
        service_url, token_file, f"/api/v1/recurring-schedules/{quote(schedule_id, safe='')}",
        conflict_message="recurring schedule edit state unavailable",
        not_found_message="recurring schedule edit state not found",
        max_response_bytes=MAX_RECURRING_SCHEDULE_EDIT_STATE_BYTES,
        reject_duplicate_keys=True,
    )
    if not valid_recurring_schedule_edit_state(payload, schedule_id):
        raise ServiceActionError()
    return payload


def fetch_recurring_schedule_update_receipt(
    service_url: str, token_file: Path, operation_id: str,
) -> Dict[str, object]:
    """Look up a committed update without resubmitting its definition."""
    validate_recurring_schedule_update_operation_id(operation_id)
    payload = _get_json(
        service_url, token_file, f"/api/v1/recurring-schedule-update-receipts/{operation_id}",
        conflict_message="recurring schedule update receipt unavailable",
        not_found_message="recurring schedule update receipt not found; outcome is not established",
        max_response_bytes=MAX_RECURRING_SCHEDULE_UPDATE_RECEIPT_BYTES,
        reject_duplicate_keys=True,
    )
    if not valid_recurring_schedule_update_receipt(payload, operation_id):
        raise ServiceActionError()
    return payload


def fetch_workflow_artifact_report(
    service_url: str,
    token_file: Path,
) -> Dict[str, object]:
    """Fetch the bounded, authenticated workflow artifact consistency report."""

    payload = _get_json(
        service_url,
        token_file,
        "/api/v1/workflow-artifacts",
        conflict_message="workflow artifact report unavailable",
        max_response_bytes=MAX_WORKFLOW_ARTIFACT_REPORT_RESPONSE_BYTES,
    )
    _validate_workflow_artifact_report(payload)
    return payload


def fetch_workflow_inventory(
    service_url: str,
    token_file: Path,
) -> Dict[str, object]:
    """Fetch bounded published-version metadata without workflow content."""

    payload = _get_json(
        service_url,
        token_file,
        "/api/v1/workflows",
        conflict_message="workflow inventory unavailable",
        max_response_bytes=MAX_REMOTE_WORKFLOW_INVENTORY_RESPONSE_BYTES,
    )
    _validate_workflow_inventory(payload)
    return payload


def fetch_workflow_explanation(
    service_url: str,
    token_file: Path,
    workflow_id: str,
    version: str,
) -> Dict[str, object]:
    """Fetch a bounded, value-free execution explanation for one version."""

    normalized_workflow_id = _validate_workflow_ref(workflow_id, "workflow_id")
    normalized_version = _validate_workflow_ref(version, "version")
    payload = _get_json(
        service_url,
        token_file,
        "/api/v1/workflow-explanations/{}/{}".format(
            quote(normalized_workflow_id, safe=""),
            quote(normalized_version, safe=""),
        ),
        conflict_message="workflow explanation unavailable",
        not_found_message="workflow version not found",
        max_response_bytes=MAX_REMOTE_WORKFLOW_EXPLANATION_RESPONSE_BYTES,
    )
    _validate_workflow_explanation_response(
        payload,
        workflow_id=normalized_workflow_id,
        version=normalized_version,
    )
    return payload


def fetch_workflow_preflight(
    service_url: str,
    token_file: Path,
    workflow_id: str,
    version: str,
    *,
    input_value: Optional[Dict[str, object]] = None,
    input_present: bool = False,
    http_mapping_checks: bool = False,
    http_request_checks: bool = False,
) -> Dict[str, object]:
    """Run the authenticated, side-effect-free trigger preflight endpoint."""

    if not isinstance(http_mapping_checks, bool):
        raise ValueError("http_mapping_checks must be a boolean")
    if not isinstance(http_request_checks, bool):
        raise ValueError("http_request_checks must be a boolean")
    if http_mapping_checks and http_request_checks:
        raise ValueError("select only one HTTP preflight profile")
    normalized_workflow_id = _validate_workflow_ref(workflow_id, "workflow_id")
    normalized_version = _validate_workflow_ref(version, "version")
    if input_present and not isinstance(input_value, dict):
        raise ValueError("preflight input must be a JSON object")
    if input_present and len(input_value) > MAX_WORKFLOW_PREFLIGHT_INPUT_KEYS:
        raise ValueError("preflight input has too many properties")
    body = {"input": normalize_preflight_input(input_value)} if input_present else {}
    if http_request_checks:
        body["report_version"] = "0.3.0"
    elif http_mapping_checks:
        body["report_version"] = "0.2.0"
    payload = _post_json(
        service_url,
        token_file,
        "/api/v1/workflow-preflights/{}/{}".format(
            quote(normalized_workflow_id, safe=""),
            quote(normalized_version, safe=""),
        ),
        body,
        conflict_message="workflow preflight unavailable",
        not_found_message="workflow version not found",
        max_request_bytes=MAX_REMOTE_WORKFLOW_PREFLIGHT_REQUEST_BYTES,
        max_response_bytes=MAX_REMOTE_WORKFLOW_PREFLIGHT_RESPONSE_BYTES,
        reject_duplicate_keys=True,
    )
    _validate_workflow_preflight_response(
        payload,
        workflow_id=normalized_workflow_id,
        version=normalized_version,
        http_mapping_checks=http_mapping_checks,
        http_request_checks=http_request_checks,
    )
    return payload


def fetch_backup_readiness(
    service_url: str,
    token_file: Path,
) -> Dict[str, object]:
    """Fetch the authenticated, read-only offline-backup preflight report."""

    payload = _get_json(
        service_url,
        token_file,
        "/api/v1/backup-readiness",
        conflict_message="backup readiness unavailable",
        max_response_bytes=MAX_BACKUP_READINESS_RESPONSE_BYTES,
    )
    _validate_backup_readiness(payload)
    return payload


def fetch_backup_inventory(
    service_url: str,
    token_file: Path,
    *,
    max_items: int = MAX_REMOTE_BACKUP_INVENTORY_ITEMS,
) -> Dict[str, object]:
    """Fetch a bounded, redacted inventory of configured offline backups."""

    if (
        isinstance(max_items, bool)
        or not isinstance(max_items, int)
        or not 1 <= max_items <= MAX_REMOTE_BACKUP_INVENTORY_ITEMS
    ):
        raise ValueError("max_items must be an integer from 1 through 100")
    payload = _get_json(
        service_url,
        token_file,
        "/api/v1/backup-inventory?" + urlencode({"max_items": str(max_items)}),
        conflict_message="backup inventory unavailable",
        max_response_bytes=MAX_REMOTE_BACKUP_INVENTORY_RESPONSE_BYTES,
    )
    _validate_backup_inventory(payload)
    return payload


def fetch_backup_inventory_page(
    service_url: str,
    token_file: Path,
    *,
    max_items: int = MAX_REMOTE_BACKUP_INVENTORY_PAGE_ITEMS,
    cursor: str = "",
) -> Dict[str, object]:
    """Fetch one cursor-paged, redacted inventory of configured backups."""

    if (
        isinstance(max_items, bool)
        or not isinstance(max_items, int)
        or not 1 <= max_items <= MAX_REMOTE_BACKUP_INVENTORY_PAGE_ITEMS
    ):
        raise ValueError("max_items must be an integer from 1 through 100")
    if not isinstance(cursor, str) or len(cursor) > 512 or any(
        character not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
        for character in cursor
    ):
        raise ValueError("cursor must be a safe remote backup inventory page cursor")
    params = {"max_items": str(max_items)}
    if cursor:
        params["cursor"] = cursor
    payload = _get_json(
        service_url,
        token_file,
        "/api/v1/backup-inventory-pages?" + urlencode(params),
        conflict_message="backup inventory page unavailable",
        max_response_bytes=MAX_REMOTE_BACKUP_INVENTORY_PAGE_RESPONSE_BYTES,
    )
    _validate_backup_inventory_page(payload)
    return payload


def fetch_retention_readiness(
    service_url: str,
    token_file: Path,
    policy: Dict[str, object],
) -> Dict[str, object]:
    """Fetch a policy-bound, authenticated retention preflight."""

    if not isinstance(policy, dict):
        raise ValueError("retention policy must be a JSON object")
    payload = _post_json(
        service_url,
        token_file,
        "/api/v1/retention-readiness",
        {"policy": policy},
        conflict_message="retention readiness unavailable",
        max_request_bytes=MAX_RETENTION_READINESS_REQUEST_BYTES,
        max_response_bytes=MAX_RETENTION_READINESS_RESPONSE_BYTES,
    )
    _validate_retention_readiness(payload)
    return payload


def fetch_backup_retention_plan(
    service_url: str,
    token_file: Path,
    policy: Dict[str, object],
) -> Dict[str, object]:
    """Fetch a redacted, policy-bound backup expiration plan."""

    if not isinstance(policy, dict):
        raise ValueError("backup retention policy must be a JSON object")
    payload = _post_json(
        service_url,
        token_file,
        "/api/v1/backup-retention-plan",
        {"policy": policy},
        conflict_message="backup retention plan unavailable",
        max_request_bytes=MAX_REMOTE_BACKUP_RETENTION_PLAN_REQUEST_BYTES,
        max_response_bytes=MAX_REMOTE_BACKUP_RETENTION_PLAN_RESPONSE_BYTES,
    )
    _validate_backup_retention_plan(payload)
    return payload


def fetch_operational_readiness(
    service_url: str,
    token_file: Path,
) -> Dict[str, object]:
    """Fetch the authenticated aggregate operator readiness report."""

    payload = _get_json(
        service_url,
        token_file,
        "/api/v1/operational-readiness",
        conflict_message="operational readiness unavailable",
        max_response_bytes=MAX_OPERATIONAL_READINESS_RESPONSE_BYTES,
        reject_duplicate_keys=True,
    )
    _validate_operational_readiness(payload)
    return payload


class RecurringDispatchEnabled(ServiceActionError):
    """The matched workspace's running process explicitly confirmed dispatch is enabled."""

    def __init__(self):
        super().__init__("recurring dispatch is enabled")


def fetch_workspace_operational_readiness(
    service_url: str, token_file: Path, state_dir: Path, *,
    expected_identity: Optional[tuple[int, int]] = None,
    require_recurring_dispatch_held: bool = False,
) -> Dict[str, object]:
    """Require a direct loopback service to confirm the configured workspace."""
    import secrets

    if type(require_recurring_dispatch_held) is not bool:
        raise ValueError("recurring dispatch hold requirement must be a boolean")
    path = "/api/v1/operational-readiness"
    if urlsplit(service_endpoint(service_url, path)).scheme != "http":
        raise ValueError("configured workspace readiness requires a loopback HTTP origin")
    identity = _workspace_directory_identity(state_dir)
    if expected_identity is not None and identity != expected_identity:
        raise ServiceActionError(WORKSPACE_READINESS_MISMATCH, status_code=412)
    challenge = secrets.token_hex(16)
    proof = _workspace_proof_for_identity(identity, challenge)
    request = {"challenge": challenge, "workspace_proof": proof}
    keys = {"schema_version", "workspace", "challenge", "operational_readiness"}
    schema = WORKSPACE_READINESS_SCHEMA_VERSION
    if require_recurring_dispatch_held:
        request["include_recurring_dispatch"] = True
        keys.add("recurring_dispatch")
        schema = WORKSPACE_DISPATCH_READINESS_SCHEMA_VERSION
    payload = _post_json(
        service_url, token_file, path, request,
        conflict_message="operational readiness unavailable",
        max_request_bytes=MAX_WORKSPACE_READINESS_REQUEST_BYTES,
        max_response_bytes=MAX_OPERATIONAL_READINESS_RESPONSE_BYTES,
        reject_duplicate_keys=True,
    )
    if (set(payload) != keys or payload["schema_version"] != schema
            or payload["workspace"] != "matched" or payload["challenge"] != challenge
            or not isinstance(payload["operational_readiness"], dict)
            or (require_recurring_dispatch_held and payload["recurring_dispatch"] not in ("held", "enabled"))):
        raise ServiceActionError()
    report = payload["operational_readiness"]
    _validate_operational_readiness(report)
    if _workspace_directory_identity(state_dir) != identity:
        raise ServiceActionError(WORKSPACE_READINESS_MISMATCH, status_code=412)
    if require_recurring_dispatch_held and payload["recurring_dispatch"] != "held":
        raise RecurringDispatchEnabled()
    return report


def fetch_audit_integrity(
    service_url: str,
    token_file: Path,
) -> Dict[str, object]:
    """Fetch the authenticated, payload-free SQLite audit-chain result."""

    payload = _get_json(
        service_url,
        token_file,
        "/api/v1/audit-integrity",
        conflict_message="audit integrity unavailable",
        max_response_bytes=MAX_AUDIT_INTEGRITY_RESPONSE_BYTES,
    )
    _validate_audit_integrity(payload)
    return payload


def fetch_runtime_info(
    service_url: str,
    token_file: Path,
) -> Dict[str, object]:
    """Fetch fixed runtime identity and compatibility metadata."""

    payload = _get_json(
        service_url,
        token_file,
        "/api/v1/runtime-info",
        conflict_message="runtime info unavailable",
        max_response_bytes=MAX_RUNTIME_INFO_RESPONSE_BYTES,
    )
    _validate_runtime_info(payload)
    return payload


def fetch_workflow_diff(
    service_url: str,
    token_file: Path,
    workflow_id: str,
    from_version: str,
    to_version: str,
) -> Dict[str, object]:
    """Fetch a bounded, value-free diff of two published workflow versions."""

    normalized_workflow_id = _validate_workflow_ref(workflow_id, "workflow_id")
    normalized_from = _validate_workflow_ref(from_version, "from_version")
    normalized_to = _validate_workflow_ref(to_version, "to_version")
    payload = _get_json(
        service_url,
        token_file,
        "/api/v1/workflow-diffs/{}/{}/{}".format(
            quote(normalized_workflow_id, safe=""),
            quote(normalized_from, safe=""),
            quote(normalized_to, safe=""),
        ),
        conflict_message="workflow diff unavailable",
        not_found_message="workflow version not found",
        max_response_bytes=MAX_REMOTE_WORKFLOW_DIFF_RESPONSE_BYTES,
    )
    _validate_workflow_diff_response(
        payload,
        workflow_id=normalized_workflow_id,
        from_version=normalized_from,
        to_version=normalized_to,
    )
    return payload


def post_workflow_trigger(
    service_url: str,
    token_file: Path,
    workflow_id: str,
    version: str,
    *,
    idempotency_key: str,
    source: str = "service-cli",
    trigger_input: Optional[Dict[str, object]] = None,
    require_ready_input: bool = False,
    require_ready_http_request: bool = False,
    receipt_only: bool = False,
    find_run: bool = False,
) -> Dict[str, object]:
    """Trigger one workflow, or look up its saved receipt or run without executing."""

    if not isinstance(require_ready_input, bool):
        raise ValueError("require_ready_input must be a boolean")
    if not isinstance(require_ready_http_request, bool):
        raise ValueError("require_ready_http_request must be a boolean")
    if not isinstance(receipt_only, bool):
        raise ValueError("receipt_only must be a boolean")
    if not isinstance(find_run, bool):
        raise ValueError("find_run must be a boolean")
    if sum((require_ready_input, require_ready_http_request, receipt_only, find_run)) > 1:
        raise ValueError("trigger preflight, receipt lookup and run lookup cannot be combined")
    guarded = require_ready_input or require_ready_http_request
    normalized_workflow_id = _validate_workflow_ref(workflow_id, "workflow_id")
    normalized_version = _validate_workflow_ref(version, "version")
    if not isinstance(idempotency_key, str) or not idempotency_key:
        raise ValueError("idempotency_key is required for remote triggers")
    if (
        not isinstance(source, str)
        or not source
        or len(source) > 128
        or any(ord(char) < 0x20 or ord(char) == 0x7F for char in source)
    ):
        raise ValueError("source must be a non-empty string of at most 128 characters")
    request = normalize_trigger_request(
        {
            "workflow_id": normalized_workflow_id,
            "version": normalized_version,
            "source": source,
            "idempotency_key": idempotency_key,
            "input": {} if trigger_input is None else trigger_input,
        }
    )
    # Freeze and bound the complete trigger envelope before doing any
    # authenticated preflight. No input file is reopened between the requests.
    body = _encode_request_body(
        {"source": request["source"], "idempotency_key": request["idempotency_key"], "input": request["input"]},
        MAX_REMOTE_TRIGGER_REQUEST_BYTES,
    )
    if guarded:
        profile = {"http_request_checks": True} if require_ready_http_request else {"http_mapping_checks": True}
        check_name = "HTTP request preflight" if require_ready_http_request else "input preflight"
        try:
            preflight = fetch_workflow_preflight(
                service_url, token_file, normalized_workflow_id, normalized_version,
                input_value=request["input"], input_present=trigger_input is not None,
                **profile,
            )
        except KeyboardInterrupt:
            raise TriggerPreparationInterrupted("trigger not sent: readiness check interrupted") from None
        except ServiceActionError as error:
            raise TriggerPreflightError(str(error), status_code=error.status_code) from None
        except (ValueError, OSError):
            raise TriggerPreflightError(f"{check_name} unavailable") from None
        if (
            preflight["input"]["provided"] != (trigger_input is not None)
            or preflight["input"]["provided_property_count"] != len(request["input"])
        ):
            raise TriggerPreflightError("service action unavailable")
        if preflight["workflow"]["status"] != "published":
            raise TriggerPreflightError("workflow version is not published")
        if preflight["ready"] is not True:
            raise TriggerPreflightError(f"{check_name} is blocked", report=preflight)

    route, conflict, options = "/webhooks", "trigger idempotency conflict", {}
    if receipt_only:
        route, conflict = "/api/v1/trigger-receipts", "trigger receipt cannot be confirmed"
        options["not_found_message"] = "trigger receipt not found or lookup unsupported; outcome is not confirmed"
    elif find_run:
        route, conflict = "/api/v1/trigger-run-reviews", "trigger run evidence cannot be confirmed"
        options = {"not_found_message": "bound run not found or lookup unsupported; outcome is not confirmed",
                   "max_response_bytes": MAX_TRIGGER_RUN_REVIEW_BYTES}
    try:
        payload = _request_json(
            service_url,
            token_file,
            "{}/{}/{}".format(
                route,
                quote(normalized_workflow_id, safe=""),
                quote(normalized_version, safe=""),
            ),
            method="POST",
            body=body,
            conflict_message=conflict,
            reject_duplicate_keys=True,
            **options,
        )
        if find_run:
            if not valid_trigger_run_review(payload, normalized_workflow_id):
                raise ServiceActionError()
            return payload
        _validate_trigger_response(
            payload,
            workflow_id=normalized_workflow_id,
            source=str(request["source"]),
            idempotency_key=str(request["idempotency_key"]),
            input_keys=sorted(request["input"].keys()),
        )
        if guarded and payload["workflow_version"] != normalized_version:
            raise ServiceActionError()
    except ServiceActionError as error:
        # These fixed protocol refusals precede triggering. Other failures
        # (including an unreadable 200 or 400/503 after admission) are not
        # evidence that the operation did not happen. Never interpret a
        # remote response body as operator guidance or retry on this path.
        if receipt_only or find_run or error.status_code in {401, 403, 404, 405, 413, 429}:
            raise
        raise TriggerOutcomeUnconfirmed(str(error), status_code=error.status_code) from None
    return payload


def post_workflow_release(
    service_url: str,
    token_file: Path,
    workflow: Dict[str, object],
    *,
    expected_candidate_checksum: Optional[str] = None,
) -> Dict[str, object]:
    """Publish one immutable Workflow DSL document through the service."""

    if not isinstance(workflow, dict):
        raise ValueError("workflow release must be a JSON object")
    body = {"workflow": workflow}
    if expected_candidate_checksum is not None:
        expected_candidate_checksum = validate_expected_candidate_checksum(expected_candidate_checksum)
    try:
        workflow_id, version = _workflow_document_identity(workflow)
        checksum = publication_candidate_checksum(workflow)
    except ValueError:
        raise ServiceActionError("workflow publication rejected", status_code=400) from None
    if expected_candidate_checksum is not None:
        if checksum != expected_candidate_checksum:
            raise WorkflowCandidateMismatch()
        body["expected_candidate_checksum"] = expected_candidate_checksum
    try:
        payload = _post_json(
            service_url,
            token_file,
            "/api/v1/workflow-releases",
            body,
            conflict_message="workflow version is immutable",
            max_request_bytes=MAX_REMOTE_WORKFLOW_RELEASE_REQUEST_BYTES,
            max_response_bytes=MAX_REMOTE_WORKFLOW_RELEASE_RESPONSE_BYTES,
            reject_duplicate_keys=True,
        )
    except ServiceActionError as error:
        if expected_candidate_checksum is not None and error.status_code == 412:
            raise ServiceActionError(WORKFLOW_CANDIDATE_MISMATCH, status_code=412) from None
        raise
    _validate_workflow_release_response(payload, workflow_id=workflow_id, version=version, checksum=checksum)
    return payload


def post_workflow_release_preflight(
    service_url: str,
    token_file: Path,
    workflow: Dict[str, object],
    *,
    http_request_checks: bool = False,
    input_value: Optional[Dict[str, object]] = None,
    input_present: bool = False,
    mapping_hints: Optional[MappingHints] = None,
) -> Dict[str, object]:
    """Validate one unpublished Workflow DSL document without storing it."""

    if mapping_hints is not None:
        mapping_hints.clear()
    if not isinstance(workflow, dict):
        raise ValueError("workflow release preflight must be a JSON object")
    if not isinstance(http_request_checks, bool) or not isinstance(input_present, bool):
        raise ValueError("workflow release preflight options must be boolean")
    if (input_present or input_value is not None) and not http_request_checks:
        raise ValueError("workflow release preflight input requires HTTP request checks")
    if input_value is not None and not input_present:
        raise ValueError("workflow release preflight input must be marked as provided")
    workflow_id, version = _workflow_document_identity(workflow)
    body = {"workflow": workflow}
    options = {}
    if http_request_checks:
        body["report_version"] = "0.2.0"
        if input_present:
            if not isinstance(input_value, dict) or len(input_value) > MAX_WORKFLOW_PREFLIGHT_INPUT_KEYS:
                raise ValueError("preflight input must be a bounded JSON object")
            body["input"] = normalize_preflight_input(input_value)
        checksum = publication_candidate_checksum(workflow)
        options["reject_duplicate_keys"] = True
    payload = _post_json(
        service_url,
        token_file,
        "/api/v1/workflow-release-preflights",
        body,
        conflict_message="workflow release preflight unavailable",
        max_request_bytes=MAX_REMOTE_WORKFLOW_RELEASE_PREFLIGHT_REQUEST_BYTES,
        max_response_bytes=MAX_REMOTE_WORKFLOW_RELEASE_PREFLIGHT_RESPONSE_BYTES,
        **options,
    )
    if http_request_checks:
        if (
            not isinstance(payload, dict)
            or set(payload) != {"schema_version", "candidate_checksum", "preflight"}
            or payload["schema_version"] != WORKFLOW_RELEASE_REQUEST_PREFLIGHT_SCHEMA_VERSION
            or payload["candidate_checksum"] != checksum
            or not isinstance(payload["preflight"], dict)
        ):
            raise ServiceActionError()
        report = payload["preflight"]
        _validate_workflow_preflight_response(
            report, workflow_id=workflow_id, version=version, http_request_checks=True, draft=True,
        )
        try:
            matches = release_preflight_matches_input(
                workflow, body.get("input"), input_present=input_present, report=report, mapping_hints=mapping_hints,
            )
        except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
            matches = False
        if not matches:
            raise ServiceActionError("release preflight findings do not match the submitted draft and input")
        return payload
    _validate_workflow_release_preflight_response(
        payload,
        workflow_id=workflow_id,
        version=version,
    )
    return payload


def post_workflow_release_target_review(
    service_url: str,
    token_file: Path,
    workflow: Dict[str, object],
) -> Dict[str, object]:
    """Review a candidate against the current immutable publication target.

    This is a point-in-time, read-only hint. It does not reserve the target;
    immutable publication remains the authoritative write boundary.
    """

    if not isinstance(workflow, dict):
        raise ValueError("workflow release target review must be a JSON object")
    workflow_id, version = _workflow_document_identity(workflow)
    try:
        checksum = publication_candidate_checksum(workflow)
    except ValueError:
        raise ServiceActionError("workflow release target review rejected", status_code=400) from None
    payload = _post_json(
        service_url,
        token_file,
        "/api/v1/workflow-release-target-reviews",
        {"workflow": workflow},
        conflict_message="workflow release target review unavailable",
        max_request_bytes=MAX_REMOTE_WORKFLOW_RELEASE_PREFLIGHT_REQUEST_BYTES,
        max_response_bytes=MAX_REMOTE_WORKFLOW_RELEASE_PREFLIGHT_RESPONSE_BYTES,
        reject_duplicate_keys=True,
    )
    _validate_workflow_release_target_review_response(
        payload,
        workflow_id=workflow_id,
        version=version,
        candidate_checksum=checksum,
    )
    return payload


def post_workflow_promotion(
    service_url: str,
    token_file: Path,
    workflow_id: str,
    version: str,
    *,
    alias: str = "production",
    expected_current_version: str = "",
) -> Dict[str, object]:
    """Promote one immutable workflow version through the service boundary."""

    normalized_workflow_id = _validate_workflow_ref(workflow_id, "workflow_id")
    normalized_version = _validate_workflow_ref(version, "version")
    normalized_alias = _validate_workflow_alias(alias)
    if not isinstance(expected_current_version, str):
        raise ValueError("expected_current_version must be a string")
    normalized_expected = (
        ""
        if not expected_current_version
        else _validate_workflow_ref(expected_current_version, "expected_current_version")
    )
    payload = _post_json(
        service_url,
        token_file,
        "/api/v1/workflow-promotions",
        {
            "workflow_id": normalized_workflow_id,
            "version": normalized_version,
            "alias": normalized_alias,
            "expected_current_version": normalized_expected,
        },
        conflict_message="workflow alias precondition failed",
        not_found_message="workflow version not found",
        max_request_bytes=MAX_REMOTE_WORKFLOW_PROMOTION_REQUEST_BYTES,
        max_response_bytes=MAX_REMOTE_WORKFLOW_PROMOTION_RESPONSE_BYTES,
    )
    _validate_workflow_promotion_response(
        payload,
        workflow_id=normalized_workflow_id,
        version=normalized_version,
        alias=normalized_alias,
    )
    return payload


def post_workflow_deprecation(
    service_url: str,
    token_file: Path,
    workflow_id: str,
    version: str,
    *,
    expected_checksum: str = "",
    expected_aliases: Optional[List[str]] = None,
) -> Dict[str, object]:
    """Deprecate one published version, optionally guarded by inventory CAS."""

    normalized_workflow_id = _validate_workflow_ref(workflow_id, "workflow_id")
    normalized_version = _validate_workflow_ref(version, "version")
    if not isinstance(expected_checksum, str):
        raise ValueError("expected_checksum must be a string")
    if not expected_checksum and expected_aliases is None:
        body_payload = {
            "workflow_id": normalized_workflow_id,
            "version": normalized_version,
        }
    else:
        if not expected_checksum or expected_aliases is None:
            raise ValueError("workflow deprecation precondition is incomplete")
        if not _is_hex_digest(expected_checksum):
            raise ValueError("expected_checksum must be a lowercase SHA-256 digest")
        if (
            not isinstance(expected_aliases, list)
            or len(expected_aliases) > MAX_REMOTE_WORKFLOW_DEPRECATION_ALIASES
        ):
            raise ValueError("expected_aliases must be a list of at most 16 aliases")
        normalized_aliases = []
        seen_aliases = set()
        for alias in expected_aliases:
            normalized_alias = _validate_workflow_alias(alias)
            if normalized_alias in seen_aliases:
                raise ValueError("expected_aliases must be unique")
            seen_aliases.add(normalized_alias)
            normalized_aliases.append(normalized_alias)
        body_payload = {
            "workflow_id": normalized_workflow_id,
            "version": normalized_version,
            "expected_checksum": expected_checksum,
            "expected_aliases": sorted(normalized_aliases),
        }
    payload = _post_json(
        service_url,
        token_file,
        "/api/v1/workflow-deprecations",
        body_payload,
        conflict_message="workflow deprecation rejected",
        not_found_message="workflow version not found",
        max_request_bytes=MAX_REMOTE_WORKFLOW_DEPRECATION_REQUEST_BYTES,
        max_response_bytes=MAX_REMOTE_WORKFLOW_DEPRECATION_RESPONSE_BYTES,
    )
    _validate_workflow_deprecation_response(
        payload,
        workflow_id=normalized_workflow_id,
        version=normalized_version,
    )
    return payload


def post_recurring_schedule_state(
    service_url: str,
    token_file: Path,
    schedule_id: str,
    enabled: bool,
    *,
    expected_next_run_at: Optional[str] = None,
    expected_revision: Optional[str] = None,
    operation_id: Optional[str] = None,
) -> Dict[str, object]:
    """Enable or disable one recurring schedule through the service boundary.

    The legacy empty-object request remains supported.  Supplying the last
    observed ``next_run_at`` adds a compare-and-swap guard for operators that
    need stale-inventory protection.
    """

    if not isinstance(enabled, bool):
        raise ValueError("enabled must be a boolean")
    normalized_schedule_id = _validate_schedule_id(schedule_id)
    action = "enable" if enabled else "disable"
    if expected_next_run_at is None:
        body_payload = {}
    else:
        if (
            not isinstance(expected_next_run_at, str)
            or not 1 <= len(expected_next_run_at) <= 64
            or any(ord(char) < 0x20 or ord(char) == 0x7F for char in expected_next_run_at)
        ):
            raise ValueError("expected_next_run_at must be a non-empty timestamp")
        body_payload = {"expected_next_run_at": expected_next_run_at}
    body_payload.update(_schedule_edit_fields(expected_revision, expected_next_run_at, operation_id))
    with _schedule_edit_confirmation(operation_id):
        payload = _post_json(
            service_url,
            token_file,
            f"/api/v1/recurring-schedules/{quote(normalized_schedule_id, safe='')}/{action}",
            body_payload,
            conflict_message=_schedule_edit_conflict("recurring schedule action precondition failed", operation_id),
            not_found_message="recurring schedule not found",
            **({"reject_duplicate_keys": True} if operation_id is not None else {}),
        )
        _validate_recurring_schedule_action(payload, normalized_schedule_id, enabled)
    return payload


def post_recurring_schedule_create(
    service_url: str,
    token_file: Path,
    definition: Dict[str, object],
) -> Dict[str, object]:
    """Create or replay one recurring schedule through the service boundary."""

    if not isinstance(definition, dict):
        raise ValueError("recurring schedule definition must be an object")
    normalized = normalize_recurring_schedule_definition(definition)
    payload = _post_json(
        service_url,
        token_file,
        "/api/v1/recurring-schedules",
        {"schedule": definition},
        conflict_message="recurring schedule already exists",
        max_request_bytes=MAX_RECURRING_SCHEDULE_CREATE_REQUEST_BYTES,
        max_response_bytes=MAX_RECURRING_SCHEDULE_CREATE_RESPONSE_BYTES,
    )
    _validate_recurring_schedule_create(payload, normalized)
    return payload


def put_recurring_schedule_update(
    service_url: str,
    token_file: Path,
    schedule_id: str,
    definition: Dict[str, object],
    *,
    expected_next_run_at: str,
    expected_revision: Optional[str] = None,
    operation_id: Optional[str] = None,
) -> Dict[str, object]:
    """Update one recurring schedule while preserving dispatch progress."""

    normalized_schedule_id = _validate_schedule_id(schedule_id)
    if not isinstance(definition, dict):
        raise ValueError("recurring schedule definition must be an object")
    if not isinstance(expected_next_run_at, str) or not 1 <= len(expected_next_run_at) <= 64:
        raise ValueError("expected_next_run_at must be a non-empty timestamp")
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in expected_next_run_at):
        raise ValueError("expected_next_run_at must be a non-empty timestamp")
    normalized = normalize_recurring_schedule_definition(definition)
    raw_schedule = definition.get("schedule")
    if not isinstance(raw_schedule, dict) or "enabled" not in raw_schedule:
        raise ValueError("recurring schedule update requires schedule.enabled")
    if normalized["schedule"]["id"] != normalized_schedule_id:
        raise ValueError("recurring schedule definition id does not match schedule_id")
    body = json.dumps(
        {
            "schedule": definition,
            "expected_next_run_at": expected_next_run_at,
            **_schedule_edit_fields(expected_revision, expected_next_run_at, operation_id),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    if len(body) > MAX_RECURRING_SCHEDULE_UPDATE_REQUEST_BYTES:
        raise ServiceActionError("service action body is too large", status_code=413)
    with _schedule_edit_confirmation(operation_id):
        payload = _request_json(
            service_url,
            token_file,
            f"/api/v1/recurring-schedules/{quote(normalized_schedule_id, safe='')}",
            method="PUT",
            body=body,
            conflict_message=_schedule_edit_conflict("recurring schedule update precondition failed", operation_id),
            not_found_message="recurring schedule not found",
            max_response_bytes=MAX_RECURRING_SCHEDULE_UPDATE_RESPONSE_BYTES,
            **({"reject_duplicate_keys": True} if operation_id is not None else {}),
        )
        _validate_recurring_schedule_update(payload, normalized)
    return payload


def patch_recurring_schedule(
    service_url: str,
    token_file: Path,
    schedule_id: str,
    patch: Dict[str, object],
    *,
    expected_next_run_at: str,
    expected_revision: Optional[str] = None,
    operation_id: Optional[str] = None,
) -> Dict[str, object]:
    """Patch schedule fields or repair a key prefix without reading trigger input."""

    normalized_schedule_id = _validate_schedule_id(schedule_id)
    if not isinstance(patch, dict) or not patch:
        raise ValueError("recurring schedule patch must contain at least one field")
    allowed_fields = {
        "workflow_id",
        "version",
        "starts_at",
        "interval_seconds",
        "missed_run_policy",
        "enabled",
    }
    repair = "repair_key_prefix" in patch
    if repair:
        if set(patch) != {"repair_key_prefix"}:
            raise ValueError("repair_key_prefix must be the only patch field")
        validate_recurring_key_prefix(patch["repair_key_prefix"])
    elif set(patch) - allowed_fields:
        raise ValueError("recurring schedule patch contains unsupported fields")
    if not isinstance(expected_next_run_at, str) or not 1 <= len(expected_next_run_at) <= 64:
        raise ValueError("expected_next_run_at must be a non-empty timestamp")
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in expected_next_run_at):
        raise ValueError("expected_next_run_at must be a non-empty timestamp")
    body_fields = dict(patch) if repair else {"schedule": patch}
    body_fields["expected_next_run_at"] = expected_next_run_at
    body_fields.update(_schedule_edit_fields(expected_revision, expected_next_run_at, operation_id))
    body = json.dumps(
        body_fields,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    if len(body) > MAX_RECURRING_SCHEDULE_PATCH_REQUEST_BYTES:
        raise ServiceActionError("service action body is too large", status_code=413)
    conflict = ("recurring schedule key repair refused; refresh schedule evidence before retrying"
                if repair else "recurring schedule patch precondition failed")
    with _schedule_edit_confirmation(operation_id):
        payload = _request_json(
            service_url,
            token_file,
            f"/api/v1/recurring-schedules/{quote(normalized_schedule_id, safe='')}",
            method="PATCH",
            body=body,
            conflict_message=_schedule_edit_conflict(conflict, operation_id),
            not_found_message="recurring schedule not found",
            max_response_bytes=MAX_RECURRING_SCHEDULE_PATCH_RESPONSE_BYTES,
            **({"reject_duplicate_keys": True} if repair or operation_id is not None else {}),
        )
        _validate_recurring_schedule_patch(payload, normalized_schedule_id)
    return payload


def delete_recurring_schedule(
    service_url: str,
    token_file: Path,
    schedule_id: str,
    *,
    expected_next_run_at: str,
    expected_revision: Optional[str] = None,
) -> Dict[str, object]:
    """Retire one disabled recurring schedule through the service boundary."""

    normalized_schedule_id = _validate_schedule_id(schedule_id)
    if not isinstance(expected_next_run_at, str) or not 1 <= len(expected_next_run_at) <= 64:
        raise ValueError("expected_next_run_at must be a non-empty timestamp")
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in expected_next_run_at):
        raise ValueError("expected_next_run_at must be a non-empty timestamp")
    body = json.dumps(
        {"expected_next_run_at": expected_next_run_at, "confirm": True, **_schedule_revision_field(expected_revision)},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    if len(body) > MAX_RECURRING_SCHEDULE_DELETE_REQUEST_BYTES:
        raise ServiceActionError("service action body is too large", status_code=413)
    payload = _request_json(
        service_url,
        token_file,
        f"/api/v1/recurring-schedules/{quote(normalized_schedule_id, safe='')}",
        method="DELETE",
        body=body,
        conflict_message="recurring schedule deletion conflict",
        not_found_message="recurring schedule not found",
        max_response_bytes=MAX_RECURRING_SCHEDULE_DELETE_RESPONSE_BYTES,
    )
    _validate_recurring_schedule_delete(payload, normalized_schedule_id)
    return payload


def _schedule_revision_field(expected_revision: Optional[str]) -> Dict[str, str]:
    if expected_revision is None:
        return {}
    validate_recurring_schedule_revision(expected_revision)
    return {"expected_revision": expected_revision}


def _schedule_edit_fields(
    expected_revision: Optional[str], expected_next_run_at: Optional[str], operation_id: Optional[str],
) -> Dict[str, str]:
    fields = _schedule_revision_field(expected_revision)
    if operation_id is not None:
        validate_recurring_schedule_update_operation(operation_id, expected_revision, expected_next_run_at)
        fields["operation_id"] = operation_id
    return fields


def _schedule_edit_conflict(default: str, operation_id: Optional[str]) -> str:
    if operation_id is None:
        return default
    return "recurring schedule update conflict; look up the original operation receipt before retrying"


@contextmanager
def _schedule_edit_confirmation(operation_id: Optional[str]):
    """Report unconfirmed writes without retrying or changing their guards."""
    try:
        yield
    except ServiceActionError as error:
        if operation_id is not None and (
            error.status_code < 400 or error.status_code == 408 or error.status_code >= 500
        ):
            raise ServiceActionError(
                "recurring schedule update outcome unconfirmed; use service-recurring-schedule-update-receipt "
                "with the original operation identifier before retrying", status_code=error.status_code,
            ) from None
        raise


def fetch_recurring_schedule_dispatches(
    service_url: str,
    token_file: Path,
    schedule_id: str = "",
) -> Dict[str, object]:
    """Fetch bounded recurring dispatch evidence, optionally for one schedule."""

    normalized_schedule_id = _validate_schedule_id(schedule_id) if schedule_id else ""
    path = "/api/v1/recurring-schedule-dispatches"
    if normalized_schedule_id:
        path = f"/api/v1/recurring-schedules/{quote(normalized_schedule_id, safe='')}/dispatches"
    payload = _get_json(
        service_url,
        token_file,
        path,
        conflict_message="recurring schedule dispatch list unavailable",
        max_response_bytes=MAX_RECURRING_SCHEDULE_DISPATCH_LIST_RESPONSE_BYTES,
    )
    _validate_recurring_schedule_dispatch_list(payload, normalized_schedule_id)
    return payload


def fetch_recurring_schedule_dispatch_page(
    service_url: str,
    token_file: Path,
    *,
    schedule_id: str = "",
    max_items: int = MAX_RECURRING_SCHEDULE_DISPATCH_PAGE_ITEMS,
    cursor: str = "",
) -> Dict[str, object]:
    """Fetch one cursor-paged recurring dispatch evidence window."""

    if (
        isinstance(max_items, bool)
        or not isinstance(max_items, int)
        or not 1 <= max_items <= MAX_RECURRING_SCHEDULE_DISPATCH_PAGE_ITEMS
    ):
        raise ValueError("max_items must be an integer from 1 through 100")
    normalized_schedule_id = _validate_schedule_id(schedule_id) if schedule_id else ""
    if not isinstance(cursor, str) or len(cursor) > 512 or any(
        char not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
        for char in cursor
    ):
        raise ValueError("cursor must be a safe recurring dispatch page cursor")
    params = {"max_items": str(max_items)}
    if cursor:
        params["cursor"] = cursor
    path = "/api/v1/recurring-schedule-dispatch-pages"
    if normalized_schedule_id:
        path = f"/api/v1/recurring-schedules/{quote(normalized_schedule_id, safe='')}/dispatch-pages"
    payload = _get_json(
        service_url,
        token_file,
        path + "?" + urlencode(params),
        conflict_message="recurring schedule dispatch page unavailable",
        max_response_bytes=MAX_RECURRING_SCHEDULE_DISPATCH_PAGE_RESPONSE_BYTES,
    )
    _validate_recurring_schedule_dispatch_page(payload, normalized_schedule_id)
    return payload


def post_recurring_schedule_dispatch_review(
    service_url: str,
    token_file: Path,
    dispatch_id: str,
    *,
    expected_completed_at: str,
    outcome: str,
) -> Dict[str, object]:
    """Persist one explicit review of an uncertain recurring dispatch."""

    normalized_dispatch_id = _validate_dispatch_id(dispatch_id)
    if (
        not isinstance(expected_completed_at, str)
        or not expected_completed_at
        or len(expected_completed_at) > 64
        or any(ord(char) < 0x20 or ord(char) == 0x7F for char in expected_completed_at)
    ):
        raise ValueError("expected_completed_at must be a non-empty timestamp")
    if not isinstance(outcome, str) or outcome not in {
        "effect_confirmed", "effect_not_observed", "no_conclusion"
    }:
        raise ValueError(
            "outcome must be effect_confirmed, effect_not_observed, or no_conclusion"
        )
    body = json.dumps(
        {
            "expected_completed_at": expected_completed_at,
            "outcome": outcome,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    if len(body) > MAX_RECURRING_SCHEDULE_DISPATCH_REVIEW_REQUEST_BYTES:
        raise ServiceActionError("service action body is too large", status_code=413)
    payload = _request_json(
        service_url,
        token_file,
        f"/api/v1/recurring-schedule-dispatches/{normalized_dispatch_id}/review",
        method="POST",
        body=body,
        conflict_message="recurring dispatch review conflict",
        not_found_message="recurring dispatch review not found",
        max_response_bytes=MAX_RECURRING_SCHEDULE_DISPATCH_REVIEW_RESPONSE_BYTES,
    )
    _validate_recurring_schedule_dispatch_review(payload, normalized_dispatch_id)
    if payload.get("outcome") != outcome:
        raise ServiceActionError()
    return payload


def fetch_recurring_schedule_dispatch_review(
    service_url: str,
    token_file: Path,
    dispatch_id: str,
) -> Dict[str, object]:
    """Fetch one persisted uncertain-dispatch review."""

    normalized_dispatch_id = _validate_dispatch_id(dispatch_id)
    payload = _get_json(
        service_url,
        token_file,
        f"/api/v1/recurring-schedule-dispatches/{normalized_dispatch_id}/review",
        conflict_message="recurring dispatch review unavailable",
        not_found_message="recurring dispatch review not found",
        max_response_bytes=MAX_RECURRING_SCHEDULE_DISPATCH_REVIEW_RESPONSE_BYTES,
    )
    _validate_recurring_schedule_dispatch_review(payload, normalized_dispatch_id)
    return payload


def fetch_recurring_dispatch_run_review(service_url: str, token_file: Path, dispatch_id: str) -> Dict[str, object]:
    """Find a recurring dispatch's bound run without submitting anything."""
    dispatch_id = _validate_dispatch_id(dispatch_id)
    payload = _get_json(
        service_url, token_file, f"/api/v1/recurring-schedule-dispatches/{quote(dispatch_id, safe='')}/run",
        conflict_message="recurring dispatch run evidence unavailable",
        not_found_message="bound dispatch run not found or lookup unsupported; outcome is not confirmed",
        max_response_bytes=MAX_TRIGGER_RUN_REVIEW_BYTES,
        reject_duplicate_keys=True,
    )
    if (set(payload) != {"schema_version", "dispatch_id", "run"}
            or payload["schema_version"] != RECURRING_DISPATCH_RUN_REVIEW_SCHEMA_VERSION
            or payload["dispatch_id"] != dispatch_id
            or not valid_trigger_run_review(payload["run"])):
        raise ServiceActionError()
    return payload


def fetch_support_bundle(
    service_url: str,
    token_file: Path,
) -> Dict[str, object]:
    """Fetch one authenticated, redacted diagnostic package."""

    payload = _get_json(
        service_url,
        token_file,
        "/api/v1/support-bundle",
        conflict_message="support bundle unavailable",
        max_response_bytes=MAX_SUPPORT_BUNDLE_RESPONSE_BYTES,
    )
    _validate_support_bundle(payload)
    return payload


def fetch_audit_consistency(
    service_url: str,
    token_file: Path,
    run_id: str = "",
    *,
    summary_only: bool = False,
) -> Dict[str, object]:
    """Fetch the bounded, authenticated run/audit consistency projection."""

    if not isinstance(summary_only, bool):
        raise ValueError("summary_only must be a boolean")
    if summary_only and run_id:
        raise ValueError("audit consistency summary cannot target a run")
    normalized_run_id = _validate_run_id(run_id) if run_id else ""
    path = "/api/v1/audit-consistency"
    if normalized_run_id:
        path += f"/{normalized_run_id}"
    if summary_only:
        path += "?summary=1"
    payload = _get_json(
        service_url,
        token_file,
        path,
        conflict_message="audit consistency unavailable",
        max_response_bytes=(MAX_RUN_AUDIT_SUMMARY_RESPONSE_BYTES if summary_only else MAX_AUDIT_CONSISTENCY_RESPONSE_BYTES),
        reject_duplicate_keys=True,
    )
    if summary_only:
        _validate_audit_consistency_summary(payload)
    else:
        _validate_audit_consistency(payload)
    return payload


def fetch_run_audit_page(
    service_url: str, token_file: Path, *, max_items: int = MAX_RUN_AUDIT_PAGE_ITEMS, cursor: str = "",
) -> Dict[str, object]:
    """Fetch one bounded page ordered by immutable run ID."""
    after_run_id = run_audit_page_position(max_items, cursor)
    params = {"page": "1", "max_items": str(max_items)}
    if cursor:
        params["cursor"] = cursor
    payload = _get_json(
        service_url, token_file, "/api/v1/audit-consistency?" + urlencode(params),
        conflict_message="audit consistency unavailable", max_response_bytes=MAX_RUN_AUDIT_PAGE_RESPONSE_BYTES,
        reject_duplicate_keys=True,
    )
    _validate_run_audit_page(payload, max_items, after_run_id)
    return payload


def scan_run_audit(
    service_url: str, token_file: Path, *, max_items: int = MAX_RUN_AUDIT_PAGE_ITEMS,
    max_pages: int = DEFAULT_RUN_AUDIT_SCAN_PAGES, cursor: str = "",
) -> Dict[str, object]:
    """Compare a bounded run range using only validated read-only pages."""
    service_endpoint(service_url, "/api/v1/audit-consistency")
    return scan_run_audit_pages(
        lambda **options: fetch_run_audit_page(service_url, token_file, **options),
        max_items=max_items, max_pages=max_pages, cursor=cursor,
    )


def service_endpoint(service_url: str, path: str) -> str:
    """Build one path under an unambiguous service origin."""

    if not isinstance(path, str) or not path.startswith("/") or "#" in path:
        raise ValueError("service URL must be an unambiguous HTTPS or loopback HTTP origin")
    path_parts = urlsplit(path)
    if path_parts.scheme or path_parts.netloc or not path_parts.path.startswith("/"):
        raise ValueError("service URL must be an unambiguous HTTPS or loopback HTTP origin")
    try:
        parsed = urlsplit(str(service_url))
        port = parsed.port
    except ValueError as error:
        raise ValueError("service URL must be an unambiguous HTTPS or loopback HTTP origin") from error
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or (parsed.scheme == "http" and parsed.hostname not in _LOOPBACK_HOSTS)
    ):
        raise ValueError("service URL must be an unambiguous HTTPS or loopback HTTP origin")
    netloc = parsed.hostname
    if parsed.scheme == "http" and netloc == "localhost":
        # The loopback-only HTTP exception must not depend on name resolution.
        netloc = "127.0.0.1"
    if ":" in netloc and not netloc.startswith("["):
        netloc = f"[{netloc}]"
    if port is not None:
        netloc = f"{netloc}:{port}"
    return urlunsplit((parsed.scheme, netloc, path_parts.path, path_parts.query, ""))


def _post_json(
    service_url: str,
    token_file: Path,
    path: str,
    payload: Dict[str, object],
    conflict_message: str,
    not_found_message: str = "run not found",
    max_request_bytes: int = 0,
    max_response_bytes: int = MAX_SERVICE_ACTION_RESPONSE_BYTES,
    reject_duplicate_keys: bool = False,
) -> Dict[str, object]:
    return _request_json(
        service_url,
        token_file,
        path,
        method="POST",
        body=_encode_request_body(payload, max_request_bytes),
        conflict_message=conflict_message,
        not_found_message=not_found_message,
        max_response_bytes=max_response_bytes,
        reject_duplicate_keys=reject_duplicate_keys,
    )


def _encode_request_body(payload: Dict[str, object], max_bytes: int) -> bytes:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if max_bytes and len(body) > max_bytes:
        raise ServiceActionError("service action body is too large", status_code=413)
    return body


def _get_json(
    service_url: str,
    token_file: Path,
    path: str,
    conflict_message: str,
    max_response_bytes: int = MAX_SERVICE_ACTION_RESPONSE_BYTES,
    not_found_message: str = "run not found",
    *,
    reject_duplicate_keys: bool = False,
) -> Dict[str, object]:
    return _request_json(
        service_url,
        token_file,
        path,
        method="GET",
        body=None,
        conflict_message=conflict_message,
        not_found_message=not_found_message,
        max_response_bytes=max_response_bytes,
        reject_duplicate_keys=reject_duplicate_keys,
    )


def _request_json(
    service_url: str,
    token_file: Path,
    path: str,
    *,
    method: str,
    body: Optional[bytes],
    conflict_message: str,
    max_response_bytes: int = MAX_SERVICE_ACTION_RESPONSE_BYTES,
    not_found_message: str = "run not found",
    reject_duplicate_keys: bool = False,
) -> Dict[str, object]:
    endpoint = service_endpoint(service_url, path)
    token = read_service_bearer_token(token_file)
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
    }
    if body is not None:
        headers.update(
            {
                "Content-Type": "application/json",
                "Content-Length": str(len(body)),
            }
        )
    request = urllib.request.Request(
        endpoint,
        data=body,
        headers=headers,
        method=method,
    )
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirect,
    )
    try:
        with opener.open(request, timeout=5) as response:
            if response.status != 200 or not _safe_json_response_headers(
                response, max_response_bytes=max_response_bytes
            ):
                raise ServiceActionError(status_code=int(response.status))
            return _decode_response(response, max_response_bytes=max_response_bytes, reject_duplicate_keys=reject_duplicate_keys)
    except urllib.error.HTTPError as error:
        try:
            status_code = int(error.code)
        finally:
            error.close()
        raise ServiceActionError(
            _error_message(status_code, conflict_message, not_found_message),
            status_code=status_code,
        ) from error
    except ServiceActionError:
        raise
    except (OSError, urllib.error.URLError, TimeoutError, HTTPException):
        raise ServiceActionError() from None


def _validate_run_detail(payload: Dict[str, object], run_id: str) -> None:
    """Reject responses outside the reviewed redacted detail contract."""

    if set(payload) != {"schema_version", "run", "events", "window"}:
        raise ServiceActionError()
    if payload.get("schema_version") not in {RUN_DETAIL_SCHEMA_VERSION, "skill2workflow-run-detail-0.1.0"}:
        raise ServiceActionError()
    run = payload.get("run")
    if not isinstance(run, dict) or set(run) != {
        "run_id", "workflow_id", "workflow_version", "status", "current_node",
        "event_count", "node_result_count", "node_overlays", "created_at", "updated_at",
    }:
        raise ServiceActionError()
    if run.get("run_id") != run_id or any(
        not isinstance(run.get(field), str)
        for field in ("run_id", "workflow_id", "workflow_version", "status", "current_node", "created_at", "updated_at")
    ):
        raise ServiceActionError()
    if any(
        isinstance(run.get(field), bool) or not isinstance(run.get(field), int) or run.get(field) < 0
        for field in ("event_count", "node_result_count")
    ):
        raise ServiceActionError()
    overlays = run.get("node_overlays")
    execution_fields = {"execution"} if payload.get("schema_version") == RUN_DETAIL_SCHEMA_VERSION else set()
    if not isinstance(overlays, dict) or any(
        not isinstance(node_id, str) or not isinstance(overlay, dict)
        or set(overlay) != execution_fields | {
            "node_id", "status", "current", "event_count", "latest_event_type", "result_status",
            "attempts", "max_attempts", "retry_count", "recovered", "connector_id", "connector_kind",
            "connector_status", "audit_event_count", "has_error",
        }
        or overlay.get("node_id") != node_id
        or ("execution" in overlay and overlay.get("execution") not in {"", "descriptive", "enforced"})
        or any(
            not isinstance(overlay.get(field), str)
            for field in ("node_id", "status", "latest_event_type", "result_status", "connector_id", "connector_kind", "connector_status")
        )
        or any(
            isinstance(overlay.get(field), bool) or not isinstance(overlay.get(field), int) or overlay.get(field) < 0
            for field in ("event_count", "attempts", "max_attempts", "retry_count", "audit_event_count")
        )
        or any(not isinstance(overlay.get(field), bool) for field in ("current", "recovered", "has_error"))
        for node_id, overlay in overlays.items()
    ):
        raise ServiceActionError()
    events = payload.get("events")
    if not isinstance(events, list) or any(
        not isinstance(event, dict)
        or set(event) - {
            "sequence", "type", "node_id", "timestamp", "approved", "attempt", "max_attempts",
            "connector_id", "connector_kind", "connector_status", "has_error",
        } - ({"execution", "branch_index"} if execution_fields else set())
        or not isinstance(event.get("sequence"), int) or isinstance(event.get("sequence"), bool)
        or not isinstance(event.get("type"), str) or not isinstance(event.get("has_error"), bool)
        or ("execution" in event and event.get("execution") not in {"", "descriptive", "enforced"})
        or ("branch_index" in event and event["branch_index"] is not None
            and (type(event["branch_index"]) is not int or event["branch_index"] < 0))
        or any(field in event and not isinstance(event.get(field), str) for field in ("node_id", "timestamp", "connector_id", "connector_kind", "connector_status"))
        or any(field in event and (isinstance(event.get(field), bool) or not isinstance(event.get(field), int) or event.get(field) < 0) for field in ("attempt", "max_attempts"))
        or ("approved" in event and not isinstance(event.get("approved"), bool))
        for event in events
    ):
        raise ServiceActionError()
    window = payload.get("window")
    if (
        not isinstance(window, dict)
        or set(window) != {"max_events", "total", "returned", "truncated"}
        or any(isinstance(window.get(field), bool) or not isinstance(window.get(field), int) or window.get(field) < 0 for field in ("max_events", "total", "returned"))
        or window.get("max_events") < 1 or window.get("max_events") > 50
        or window.get("returned") > window.get("max_events")
        or not isinstance(window.get("truncated"), bool)
        or window.get("returned") != len(events)
        or window.get("returned") > window.get("total")
        or window.get("truncated") != (window.get("returned") < window.get("total"))
    ):
        raise ServiceActionError()


def _validate_run_list(payload: Dict[str, object]) -> None:
    """Reject responses outside the fixed redacted run-list contract."""

    if set(payload) != {"schema_version", "summary", "runs", "window"}:
        raise ServiceActionError()
    if payload.get("schema_version") != RUN_LIST_SCHEMA_VERSION:
        raise ServiceActionError()
    summary = payload.get("summary")
    statuses = {"created", "running", "waiting", "completed", "failed", "cancelled", "interrupted", "other"}
    if (
        not isinstance(summary, dict)
        or set(summary) != {"total", "status_counts"}
        or not _is_non_negative_integer(summary.get("total"))
        or not isinstance(summary.get("status_counts"), dict)
        or set(summary["status_counts"]) != statuses
        or any(not _is_non_negative_integer(value) for value in summary["status_counts"].values())
        or sum(summary["status_counts"].values()) != summary["total"]
    ):
        raise ServiceActionError()
    runs = payload.get("runs")
    run_fields = {"run_id", "workflow_id", "workflow_version", "status", "current_node", "event_count", "node_result_count"}
    if not isinstance(runs, list) or any(
        not isinstance(run, dict)
        or set(run) != run_fields
        or not _is_safe_run_identifier(run.get("run_id"))
        or any(not isinstance(run.get(field), str) for field in ("run_id", "workflow_id", "workflow_version", "status", "current_node"))
        or run.get("status") not in statuses
        or any(not _is_non_negative_integer(run.get(field)) for field in ("event_count", "node_result_count"))
        for run in runs
    ):
        raise ServiceActionError()
    window = payload.get("window")
    if (
        not isinstance(window, dict)
        or set(window) != {"max_items", "total", "returned", "truncated"}
        or not _is_non_negative_integer(window.get("max_items"))
        or window.get("max_items") < 1 or window.get("max_items") > 100
        or not _is_non_negative_integer(window.get("total"))
        or not _is_non_negative_integer(window.get("returned"))
        or window.get("returned") != len(runs)
        or window.get("returned") > window.get("total")
        or window.get("returned") > window.get("max_items")
        or not isinstance(window.get("truncated"), bool)
        or window.get("truncated") != (window.get("returned") < window.get("total"))
        or window.get("total") != summary.get("total")
    ):
        raise ServiceActionError()


def _validate_run_page(payload: Dict[str, object]) -> None:
    """Reject responses outside the filtered paged run-list contract."""

    if set(payload) != {"schema_version", "summary", "filters", "runs", "window"}:
        raise ServiceActionError()
    if payload.get("schema_version") != RUN_PAGE_SCHEMA_VERSION:
        raise ServiceActionError()
    summary = payload.get("summary")
    statuses = {
        "created", "running", "waiting", "completed", "failed",
        "cancelled", "interrupted", "other",
    }
    if (
        not isinstance(summary, dict)
        or set(summary) != {"total", "status_counts"}
        or not _is_non_negative_integer(summary.get("total"))
        or not isinstance(summary.get("status_counts"), dict)
        or set(summary["status_counts"]) != statuses
        or any(not _is_non_negative_integer(value) for value in summary["status_counts"].values())
        or sum(summary["status_counts"].values()) != summary["total"]
    ):
        raise ServiceActionError()
    filters = payload.get("filters")
    if (
        not isinstance(filters, dict)
        or set(filters) != {"status", "workflow_id"}
        or not isinstance(filters["status"], str)
        or not isinstance(filters["workflow_id"], str)
    ):
        raise ServiceActionError()
    runs = payload.get("runs")
    run_fields = {
        "run_id", "workflow_id", "workflow_version", "status", "current_node",
        "event_count", "node_result_count",
    }
    if not isinstance(runs, list) or len(runs) > MAX_RUN_PAGE_ITEMS or any(
        not isinstance(run, dict)
        or set(run) != run_fields
        or not _is_safe_run_identifier(run.get("run_id"))
        or any(not isinstance(run.get(field), str) for field in ("run_id", "workflow_id", "workflow_version", "status", "current_node"))
        or run.get("status") not in statuses
        or any(not _is_non_negative_integer(run.get(field)) for field in ("event_count", "node_result_count"))
        for run in runs
    ):
        raise ServiceActionError()
    window = payload.get("window")
    if (
        not isinstance(window, dict)
        or set(window) != {"max_items", "total", "returned", "has_more", "next_cursor"}
        or not _is_non_negative_integer(window.get("max_items"))
        or window.get("max_items") < 1
        or window.get("max_items") > MAX_RUN_PAGE_ITEMS
        or not _is_non_negative_integer(window.get("total"))
        or not _is_non_negative_integer(window.get("returned"))
        or window.get("returned") != len(runs)
        or window.get("returned") > window.get("max_items")
        or window.get("returned") > window.get("total")
        or not isinstance(window.get("has_more"), bool)
        or window.get("has_more") != (window.get("returned") < window.get("total"))
        or (window.get("has_more") and not isinstance(window.get("next_cursor"), str))
        or (not window.get("has_more") and window.get("next_cursor") is not None)
        or (isinstance(window.get("next_cursor"), str) and len(window.get("next_cursor")) > 512)
        or window.get("total") != summary.get("total")
    ):
        raise ServiceActionError()


def _validate_audit_event_page(payload: Dict[str, object]) -> None:
    """Reject responses outside the fixed redacted audit-event contract."""

    if set(payload) != {"schema_version", "filters", "events", "window"}:
        raise ServiceActionError()
    if payload.get("schema_version") != AUDIT_EVENT_LIST_SCHEMA_VERSION:
        raise ServiceActionError()
    filters = payload.get("filters")
    filter_fields = {"workflow_id", "workflow_version", "run_id", "event_type"}
    if (
        not isinstance(filters, dict)
        or set(filters) != filter_fields
        or any(not isinstance(filters.get(field), str) for field in filter_fields)
        or len(filters.get("workflow_id", "")) > 128
        or len(filters.get("workflow_version", "")) > 128
        or len(filters.get("run_id", "")) > 128
        or len(filters.get("event_type", "")) > 64
    ):
        raise ServiceActionError()
    events = payload.get("events")
    event_fields = {
        "sequence", "type", "run_id", "workflow_id", "workflow_version", "timestamp",
        "node_id", "connector_id", "connector_kind", "connector_status", "attempt",
        "max_attempts", "next_attempt", "backoff_ms", "approved", "has_error",
    }
    if not isinstance(events, list) or len(events) > MAX_AUDIT_EVENT_LIST_ITEMS:
        raise ServiceActionError()
    for event in events:
        if (
            not isinstance(event, dict)
            or set(event) != event_fields
            or not _is_non_negative_integer(event.get("sequence"))
            or event.get("sequence") < 1
            or not isinstance(event.get("type"), str)
            or not event.get("type")
            or len(event.get("type")) > 64
            or any(
                not isinstance(event.get(field), str)
                for field in (
                    "run_id", "workflow_id", "workflow_version", "timestamp",
                    "node_id", "connector_id", "connector_kind", "connector_status",
                )
            )
            or not _is_non_negative_integer(event.get("attempt"))
            or not _is_non_negative_integer(event.get("max_attempts"))
            or not _is_non_negative_integer(event.get("next_attempt"))
            or not _is_non_negative_integer(event.get("backoff_ms"))
            or not isinstance(event.get("approved"), bool)
            or not isinstance(event.get("has_error"), bool)
            or len(event.get("run_id", "")) > 128
            or len(event.get("workflow_id", "")) > 128
            or len(event.get("workflow_version", "")) > 128
            or len(event.get("timestamp", "")) > 256
            or any(len(event.get(field, "")) > 128 for field in ("node_id", "connector_id", "connector_kind", "connector_status"))
        ):
            raise ServiceActionError()
    window = payload.get("window")
    if (
        not isinstance(window, dict)
        or set(window) != {"max_items", "total", "returned", "truncated", "next_cursor"}
        or not _is_non_negative_integer(window.get("max_items"))
        or window.get("max_items") < 1
        or window.get("max_items") > MAX_AUDIT_EVENT_LIST_ITEMS
        or not _is_non_negative_integer(window.get("total"))
        or not _is_non_negative_integer(window.get("returned"))
        or window.get("returned") != len(events)
        or window.get("returned") > window.get("total")
        or window.get("returned") > window.get("max_items")
        or not isinstance(window.get("truncated"), bool)
        or not isinstance(window.get("next_cursor"), str)
        or len(window.get("next_cursor", "")) > 128
        or any(
            char not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
            for char in window.get("next_cursor", "")
        )
        or window.get("truncated") != bool(window.get("next_cursor"))
    ):
        raise ServiceActionError()


def _validate_recurring_schedule_list(payload: Dict[str, object]) -> None:
    """Reject responses outside the fixed redacted recurring-schedule contract."""

    if set(payload) != {"schema_version", "summary", "schedules", "window"}:
        raise ServiceActionError()
    if payload.get("schema_version") != RECURRING_SCHEDULE_LIST_SCHEMA_VERSION:
        raise ServiceActionError()
    statuses = {"active", "disabled", "other"}
    summary = payload.get("summary")
    if (
        not isinstance(summary, dict)
        or set(summary) != {"total", "status_counts"}
        or not _is_non_negative_integer(summary.get("total"))
        or not isinstance(summary.get("status_counts"), dict)
        or set(summary["status_counts"]) != statuses
        or any(not _is_non_negative_integer(value) for value in summary["status_counts"].values())
        or sum(summary["status_counts"].values()) != summary["total"]
    ):
        raise ServiceActionError()
    schedules = payload.get("schedules")
    schedule_fields = {
        "schedule_id", "workflow_id", "workflow_version", "status", "enabled",
        "starts_at", "next_run_at", "interval_seconds", "missed_run_policy",
        "last_scheduled_for", "last_run_id", "last_trigger_id",
    }
    if not isinstance(schedules, list) or len(schedules) > MAX_RECURRING_SCHEDULE_LIST_ITEMS:
        raise ServiceActionError()
    for schedule in schedules:
        if (
            not isinstance(schedule, dict)
            or set(schedule) != schedule_fields
            or not isinstance(schedule.get("schedule_id"), str)
            or not schedule.get("schedule_id")
            or not isinstance(schedule.get("workflow_id"), str)
            or not isinstance(schedule.get("workflow_version"), str)
            or schedule.get("status") not in statuses
            or not isinstance(schedule.get("enabled"), bool)
            or any(
                not isinstance(schedule.get(field), str)
                for field in (
                    "starts_at", "next_run_at", "missed_run_policy",
                    "last_scheduled_for", "last_run_id", "last_trigger_id",
                )
            )
            or schedule.get("missed_run_policy") not in {"latest", "skip"}
            or not _is_non_negative_integer(schedule.get("interval_seconds"))
            or schedule.get("interval_seconds") < 1
        ):
            raise ServiceActionError()
    window = payload.get("window")
    if (
        not isinstance(window, dict)
        or set(window) != {"max_items", "total", "returned", "truncated"}
        or not _is_non_negative_integer(window.get("max_items"))
        or window.get("max_items") < 1
        or window.get("max_items") > MAX_RECURRING_SCHEDULE_LIST_ITEMS
        or not _is_non_negative_integer(window.get("total"))
        or not _is_non_negative_integer(window.get("returned"))
        or window.get("returned") != len(schedules)
        or window.get("returned") > window.get("total")
        or window.get("returned") > window.get("max_items")
        or not isinstance(window.get("truncated"), bool)
        or window.get("truncated") != (window.get("returned") < window.get("total"))
        or window.get("total") != summary.get("total")
    ):
        raise ServiceActionError()


def _validate_workflow_artifact_report(payload: Dict[str, object]) -> None:
    """Reject responses outside the fixed value-free artifact report contract."""

    if set(payload) != {"schema_version", "status", "summary", "issues"}:
        raise ServiceActionError()
    if payload.get("schema_version") != WORKFLOW_ARTIFACT_REPORT_SCHEMA_VERSION:
        raise ServiceActionError()
    if payload.get("status") not in {"clean", "attention"}:
        raise ServiceActionError()
    summary = payload.get("summary")
    summary_fields = {
        "registry_records", "referenced_artifacts", "filesystem_artifacts", "healthy",
        "issue_count", "missing", "unsafe_reference", "unsafe_artifact", "invalid_json",
        "oversized", "checksum_mismatch", "orphaned", "truncated",
    }
    if (
        not isinstance(summary, dict)
        or set(summary) != summary_fields
        or any(
            not _is_non_negative_integer(summary.get(field))
            for field in summary_fields
            if field != "truncated"
        )
        or not isinstance(summary.get("truncated"), bool)
    ):
        raise ServiceActionError()
    issue_counts = {
        "missing", "unsafe_reference", "unsafe_artifact", "invalid_json",
        "oversized", "checksum_mismatch", "orphaned",
    }
    if sum(summary.get(field, 0) for field in issue_counts) != summary["issue_count"]:
        raise ServiceActionError()
    issues = payload.get("issues")
    if (
        not isinstance(issues, list)
        or len(issues) > MAX_REMOTE_WORKFLOW_ARTIFACT_REPORT_ISSUES
    ):
        raise ServiceActionError()
    allowed_kinds = issue_counts
    for issue in issues:
        if (
            not isinstance(issue, dict)
            or "kind" not in issue
            or "artifact" not in issue
            or set(issue) - {"kind", "artifact", "workflow_id", "version"}
            or issue.get("kind") not in allowed_kinds
            or not isinstance(issue.get("artifact"), str)
            or len(issue.get("artifact")) > 1024
            or ("workflow_id" in issue and (
                not isinstance(issue.get("workflow_id"), str)
                or len(issue.get("workflow_id")) > 256
            ))
            or ("version" in issue and (
                not isinstance(issue.get("version"), str)
                or len(issue.get("version")) > 128
            ))
        ):
            raise ServiceActionError()
    if payload["status"] != ("clean" if summary["issue_count"] == 0 else "attention"):
        raise ServiceActionError()
    if summary["truncated"] != (len(issues) < summary["issue_count"]):
        raise ServiceActionError()


def _validate_workflow_explanation_response(
    payload: Dict[str, object],
    *,
    workflow_id: str,
    version: str,
) -> None:
    """Reject responses outside the fixed redacted explanation contract."""

    fields = {
        "schema_version",
        "workflow",
        "entry",
        "summary",
        "nodes",
        "edges",
        "input_contract",
        "policies",
        "safety",
    }
    if set(payload) != fields or payload.get("schema_version") != WORKFLOW_EXPLANATION_SCHEMA_VERSION:
        raise ServiceActionError()
    metadata = payload.get("workflow")
    if (
        not isinstance(metadata, dict)
        or set(metadata) != {"id", "version", "status"}
        or metadata.get("id") != workflow_id
        or metadata.get("version") != version
        or metadata.get("status") not in {"published", "deprecated"}
    ):
        raise ServiceActionError()
    if not _is_safe_workflow_ref(payload.get("entry")):
        raise ServiceActionError()
    summary = payload.get("summary")
    summary_fields = {
        "node_count",
        "edge_count",
        "human_gate_count",
        "connector_node_count",
        "side_effecting_node_count",
        "terminal_node_count",
        "retrying_node_count",
        "timed_node_count",
        "input_property_count",
        "required_input_count",
    }
    if (
        not isinstance(summary, dict)
        or set(summary) != summary_fields
        or any(not _is_non_negative_integer(summary.get(field)) for field in summary_fields)
    ):
        raise ServiceActionError()
    nodes = payload.get("nodes")
    if not isinstance(nodes, list) or len(nodes) > MAX_WORKFLOW_EXPLANATION_NODES:
        raise ServiceActionError()
    for node in nodes:
        if (
            not isinstance(node, dict)
            or set(node)
            != {
                "id",
                "type",
                "transitions",
                "connector",
                "external_side_effect",
                "retry",
                "timeout_ms",
            }
            or not _is_safe_workflow_ref(node.get("id"))
            or not isinstance(node.get("type"), str)
            or not node.get("type")
            or not isinstance(node.get("external_side_effect"), bool)
        ):
            raise ServiceActionError()
        transitions = node.get("transitions")
        if (
            not isinstance(transitions, dict)
            or set(transitions) != {"success", "failure", "fallback"}
            or any(
                value is not None and not _is_safe_workflow_ref(value)
                for value in transitions.values()
            )
        ):
            raise ServiceActionError()
        retry = node.get("retry")
        if (
            not isinstance(retry, dict)
            or set(retry) != {"max_attempts", "backoff_ms"}
            or not _is_non_negative_integer(retry.get("max_attempts"))
            or not _is_non_negative_integer(retry.get("backoff_ms"))
        ):
            raise ServiceActionError()
        timeout = node.get("timeout_ms")
        if timeout is not None and not _is_non_negative_integer(timeout):
            raise ServiceActionError()
        connector = node.get("connector")
        if connector is not None:
            if (
                not isinstance(connector, dict)
                or set(connector)
                != {
                    "id",
                    "kind",
                    "method",
                    "credential_handle_count",
                    "input_mapping_count",
                    "external_side_effect",
                }
                or not isinstance(connector.get("id"), str)
                or not isinstance(connector.get("kind"), str)
                or not isinstance(connector.get("method"), str)
                or not _is_non_negative_integer(connector.get("credential_handle_count"))
                or not _is_non_negative_integer(connector.get("input_mapping_count"))
                or not isinstance(connector.get("external_side_effect"), bool)
            ):
                raise ServiceActionError()
    edges = payload.get("edges")
    if not isinstance(edges, list) or len(edges) > MAX_WORKFLOW_EXPLANATION_EDGES:
        raise ServiceActionError()
    for edge in edges:
        if (
            not isinstance(edge, dict)
            or set(edge) != {"from", "to", "label", "conditioned"}
            or not _is_safe_workflow_ref(edge.get("from"))
            or not _is_safe_workflow_ref(edge.get("to"))
            or edge.get("label") not in {None, "next", "failure", "fallback", "custom"}
            or not isinstance(edge.get("conditioned"), bool)
        ):
            raise ServiceActionError()
    contract = payload.get("input_contract")
    if (
        not isinstance(contract, dict)
        or set(contract)
        != {"present", "type", "required", "properties", "additional_properties"}
        or not isinstance(contract.get("present"), bool)
        or not isinstance(contract.get("type"), str)
        or not isinstance(contract.get("additional_properties"), bool)
        or not isinstance(contract.get("required"), list)
        or len(contract.get("required")) > MAX_WORKFLOW_EXPLANATION_INPUT_PROPERTIES
        or any(not isinstance(value, str) or not value for value in contract.get("required"))
        or contract.get("required") != sorted(set(contract.get("required")))
    ):
        raise ServiceActionError()
    properties = contract.get("properties")
    if not isinstance(properties, list) or len(properties) > MAX_WORKFLOW_EXPLANATION_INPUT_PROPERTIES:
        raise ServiceActionError()
    for property_info in properties:
        if (
            not isinstance(property_info, dict)
            or set(property_info) != {"name", "type", "required", "nested"}
            or not isinstance(property_info.get("name"), str)
            or not property_info.get("name")
            or not isinstance(property_info.get("type"), str)
            or not isinstance(property_info.get("required"), bool)
            or not isinstance(property_info.get("nested"), bool)
        ):
            raise ServiceActionError()
    policies = payload.get("policies")
    if (
        not isinstance(policies, dict)
        or set(policies) != {"default_retry", "default_timeout_ms", "workflow_timeout_ms"}
        or not isinstance(policies.get("default_retry"), dict)
        or set(policies["default_retry"]) != {"max_attempts", "backoff_ms"}
        or not _is_non_negative_integer(policies["default_retry"].get("max_attempts"))
        or not _is_non_negative_integer(policies["default_retry"].get("backoff_ms"))
    ):
        raise ServiceActionError()
    for key in ("default_timeout_ms", "workflow_timeout_ms"):
        value = policies.get(key)
        if value is not None and not _is_non_negative_integer(value):
            raise ServiceActionError()
    safety = payload.get("safety")
    if safety != {
        "side_effect_free": True,
        "connector_calls": False,
        "credentials_resolved": False,
        "raw_values_included": False,
    }:
        raise ServiceActionError()
    if summary["node_count"] != len(nodes) or summary["edge_count"] != len(edges):
        raise ServiceActionError()


def _validate_workflow_preflight_response(
    payload: Dict[str, object],
    *,
    workflow_id: str,
    version: str,
    http_mapping_checks: bool = False,
    http_request_checks: bool = False,
    draft: bool = False,
) -> None:
    """Reject responses outside the fixed value-free preflight contract."""

    fields = {"schema_version", "workflow", "ready", "input", "summary", "nodes", "issues", "safety"}
    detailed_checks = http_mapping_checks or http_request_checks
    if http_request_checks:
        fields.add("http_requests")
        expected_schema = WORKFLOW_HTTP_REQUEST_PREFLIGHT_SCHEMA_VERSION
    elif http_mapping_checks:
        expected_schema = WORKFLOW_HTTP_PREFLIGHT_SCHEMA_VERSION
    else:
        expected_schema = WORKFLOW_PREFLIGHT_SCHEMA_VERSION
    if set(payload) != fields or payload.get("schema_version") != expected_schema:
        raise ServiceActionError()
    metadata = payload.get("workflow")
    if (
        not isinstance(metadata, dict)
        or set(metadata) != {"id", "version", "status"}
        or metadata.get("id") != workflow_id
        or metadata.get("version") != version
        or not isinstance(metadata.get("status"), str)
        or metadata.get("status") not in ({"draft"} if draft else {"published", "deprecated"})
        or not isinstance(payload.get("ready"), bool)
    ):
        raise ServiceActionError()
    input_report = payload.get("input")
    input_fields = {
        "provided", "status", "provided_property_count", "declared_property_count",
        "required_property_count", "missing_required_count", "unknown_property_count",
        "error_code", "error_path",
    }
    if (
        not isinstance(input_report, dict)
        or set(input_report) != input_fields
        or not isinstance(input_report.get("provided"), bool)
        or not isinstance(input_report.get("status"), str)
        or input_report.get("status") not in {"valid", "invalid"}
        or any(
            not _is_non_negative_integer(input_report.get(field))
            or input_report.get(field) > MAX_WORKFLOW_PREFLIGHT_INPUT_KEYS
            for field in (
                "provided_property_count", "declared_property_count", "required_property_count",
                "missing_required_count", "unknown_property_count",
            )
        )
        or (input_report.get("status") == "valid" and input_report.get("error_code") is not None)
        or (input_report.get("status") == "invalid" and not isinstance(input_report.get("error_code"), str))
        or (input_report.get("status") == "valid" and input_report.get("error_path") is not None)
        or (input_report.get("status") == "invalid" and not isinstance(input_report.get("error_path"), list))
        or (input_report.get("error_code") is not None and not _is_safe_workflow_ref(input_report.get("error_code")))
        or (
            input_report.get("error_path") is not None
            and (
                not isinstance(input_report.get("error_path"), list)
                or len(input_report.get("error_path")) > 16
                or any(not isinstance(part, (str, int)) or isinstance(part, bool) for part in input_report.get("error_path"))
            )
        )
    ):
        raise ServiceActionError()
    summary = payload.get("summary")
    summary_fields = {
        "node_count", "connector_node_count", "side_effecting_node_count",
        "mapping_count", "blocked_node_count", "issue_count",
    }
    if (
        not isinstance(summary, dict)
        or set(summary) != summary_fields
        or any(not _is_non_negative_integer(summary.get(field)) for field in summary_fields)
    ):
        raise ServiceActionError()
    nodes = payload.get("nodes")
    if not isinstance(nodes, list) or len(nodes) > MAX_WORKFLOW_PREFLIGHT_NODES:
        raise ServiceActionError()
    for node in nodes:
        if (
            not isinstance(node, dict)
            or set(node) != {"id", "type", "connector", "input_mapping"}
            or not _is_safe_workflow_ref(node.get("id"))
            or not isinstance(node.get("type"), str)
            or not node.get("type")
        ):
            raise ServiceActionError()
        connector = node.get("connector")
        if connector is not None and (
            not isinstance(connector, dict)
            or set(connector) != {"id", "kind", "external_side_effect", "credential_handle_count", "credentials_resolved"}
            or not _is_safe_workflow_ref(connector.get("id"))
            or not isinstance(connector.get("kind"), str)
            or not isinstance(connector.get("external_side_effect"), bool)
            or not _is_non_negative_integer(connector.get("credential_handle_count"))
            or not isinstance(connector.get("credentials_resolved"), bool)
            or connector.get("credentials_resolved")
        ):
            raise ServiceActionError()
        mapping = node.get("input_mapping")
        if (
            not isinstance(mapping, dict)
            or set(mapping) != {"status", "mapping_count", "mapped_count", "missing_required_count", "missing_optional_count"}
            or not isinstance(mapping.get("status"), str)
            or mapping.get("status") not in {"not_applicable", "ready", "skipped", "blocked"}
            or any(not _is_non_negative_integer(mapping.get(field)) for field in ("mapping_count", "mapped_count", "missing_required_count", "missing_optional_count"))
            or mapping.get("mapping_count") > MAX_WORKFLOW_PREFLIGHT_MAPPINGS
            or mapping.get("mapped_count") + mapping.get("missing_required_count") + mapping.get("missing_optional_count") != mapping.get("mapping_count")
        ):
            raise ServiceActionError()
    if detailed_checks and len({node["id"] for node in nodes}) != len(nodes):
        raise ServiceActionError()
    issues = payload.get("issues")
    if not isinstance(issues, list) or len(issues) > MAX_WORKFLOW_PREFLIGHT_ISSUES:
        raise ServiceActionError()
    http_codes = {"http_query_value_invalid", "http_body_parent_invalid", "http_url_too_large",
                  "http_body_too_large", "http_mapping_invalid"}
    allowed_codes = {"input_invalid", "required_mapping_input_missing"}
    if detailed_checks:
        allowed_codes.update(http_codes)
    request_codes = set()
    blocked_requests = {}
    if http_request_checks:
        request_codes = {code for code, _ in HTTP_REQUEST_PREFLIGHT_ISSUES.values()}
        allowed_codes.update(request_codes)
        blocked_requests = _validate_http_request_reviews(payload["http_requests"], nodes)
        request_issues = list(blocked_requests.values())[:MAX_WORKFLOW_PREFLIGHT_ISSUES]
        if issues[:len(request_issues)] != request_issues:
            raise ServiceActionError()
    for index, issue in enumerate(issues):
        if (
            not isinstance(issue, dict)
            or set(issue) != {"code", "severity", "node_id", "path"}
            or not isinstance(issue.get("code"), str)
            or issue.get("code") not in allowed_codes
            or issue.get("severity") != "error"
            or (issue.get("node_id") is not None and not _is_safe_workflow_ref(issue.get("node_id")))
            or not isinstance(issue.get("path"), list)
            or len(issue.get("path")) > 16
            or any(not isinstance(part, (str, int)) or isinstance(part, bool) for part in issue.get("path"))
        ):
            raise ServiceActionError()
        if issue["code"] in request_codes and index >= min(len(blocked_requests), MAX_WORKFLOW_PREFLIGHT_ISSUES):
            raise ServiceActionError()
        if issue["code"] in http_codes:
            matching = [node for node in nodes if node["id"] == issue["node_id"]]
            if (len(matching) != 1 or matching[0]["type"] != "tool_call"
                    or not matching[0]["connector"] or matching[0]["connector"]["id"] not in {"http", "http_assert"}
                    or matching[0]["input_mapping"]["status"] != "blocked"
                    or issue["node_id"] in blocked_requests
                    or issue["path"] != ["connector", "request", "input_mapping"]):
                raise ServiceActionError()
    safety = payload.get("safety")
    if not isinstance(safety, dict) or safety != {
        "side_effect_free": True,
        "connector_calls": False,
        "credentials_resolved": False,
        "raw_values_included": False,
    } or any(not isinstance(value, bool) for value in safety.values()):
        raise ServiceActionError()
    if (
        summary["node_count"] != len(nodes)
        or summary["issue_count"] != len(issues)
        or summary["connector_node_count"] != sum(1 for node in nodes if node["connector"] is not None)
        or summary["side_effecting_node_count"] != sum(1 for node in nodes if node["connector"] is not None and node["connector"]["external_side_effect"])
        or summary["mapping_count"] != sum(node["input_mapping"]["mapping_count"] for node in nodes)
        or summary["blocked_node_count"] != sum(
            1 for node in nodes if node["input_mapping"]["status"] == "blocked" or node["id"] in blocked_requests
        )
        or payload["ready"] != (input_report["status"] == "valid" and not issues)
        or (payload["ready"] and summary["blocked_node_count"] != 0)
    ):
        raise ServiceActionError()


def _validate_http_request_reviews(reviews, nodes):
    """Verify ordered coverage of every built-in HTTP tool node and derive its issue."""
    http_nodes = [
        node for node in nodes if node["type"] == "tool_call" and node["connector"]
        and node["connector"]["id"] in {"http", "http_assert"}
    ]
    if not isinstance(reviews, list) or len(reviews) != len(http_nodes):
        raise ServiceActionError()
    blocked = {}
    for review, node in zip(reviews, http_nodes):
        if (
            not isinstance(review, dict) or set(review) != {"node_id", "status"}
            or review["node_id"] != node["id"] or not isinstance(review["status"], str)
        ):
            raise ServiceActionError()
        status = review["status"]
        if status == "configured":
            continue
        if status not in HTTP_REQUEST_PREFLIGHT_ISSUES:
            raise ServiceActionError()
        code, path = HTTP_REQUEST_PREFLIGHT_ISSUES[status]
        blocked[node["id"]] = {"code": code, "severity": "error", "node_id": node["id"], "path": list(path)}
    return blocked


def _validate_workflow_release_preflight_response(
    payload: Dict[str, object],
    *,
    workflow_id: str,
    version: str,
) -> None:
    """Reject responses outside the fixed unpublished-artifact contract."""

    fields = {
        "schema_version", "workflow", "document_valid", "empty_trigger_ready",
        "summary", "issues", "safety",
    }
    if (
        set(payload) != fields
        or payload.get("schema_version") != WORKFLOW_RELEASE_PREFLIGHT_SCHEMA_VERSION
        or payload.get("document_valid") is not True
        or not isinstance(payload.get("empty_trigger_ready"), bool)
    ):
        raise ServiceActionError()
    metadata = payload.get("workflow")
    if (
        not isinstance(metadata, dict)
        or set(metadata) != {"id", "version"}
        or metadata.get("id") != workflow_id
        or metadata.get("version") != version
    ):
        raise ServiceActionError()
    summary = payload.get("summary")
    summary_fields = {
        "node_count", "connector_node_count", "side_effecting_node_count",
        "mapping_count", "blocked_node_count", "issue_count",
    }
    if (
        not isinstance(summary, dict)
        or set(summary) != summary_fields
        or any(not _is_non_negative_integer(summary.get(field)) for field in summary_fields)
        or summary["node_count"] > MAX_WORKFLOW_PREFLIGHT_NODES
        or summary["connector_node_count"] > summary["node_count"]
        or summary["side_effecting_node_count"] > summary["connector_node_count"]
        or summary["blocked_node_count"] > summary["node_count"]
        or summary["mapping_count"] > MAX_WORKFLOW_PREFLIGHT_NODES * MAX_WORKFLOW_PREFLIGHT_MAPPINGS
    ):
        raise ServiceActionError()
    issues = payload.get("issues")
    if (
        not isinstance(issues, list)
        or len(issues) > MAX_WORKFLOW_PREFLIGHT_ISSUES
        or summary["issue_count"] != len(issues)
    ):
        raise ServiceActionError()
    for issue in issues:
        if (
            not isinstance(issue, dict)
            or set(issue) != {"code", "severity", "node_id", "path"}
            or issue.get("code") not in {"input_invalid", "required_mapping_input_missing"}
            or issue.get("severity") != "error"
            or (issue.get("node_id") is not None and not _is_safe_workflow_ref(issue.get("node_id")))
            or not isinstance(issue.get("path"), list)
            or len(issue.get("path")) > 16
            or any(not isinstance(part, (str, int)) or isinstance(part, bool) for part in issue["path"])
        ):
            raise ServiceActionError()
    if payload.get("safety") != {
        "side_effect_free": True,
        "connector_calls": False,
        "credentials_resolved": False,
        "raw_values_included": False,
    }:
        raise ServiceActionError()


def _validate_workflow_release_target_review_response(
    payload: Dict[str, object],
    *,
    workflow_id: str,
    version: str,
    candidate_checksum: str,
) -> None:
    """Reject responses outside the fixed point-in-time target-review contract."""

    fields = {
        "schema_version", "workflow", "candidate_checksum", "target",
        "publication_ready", "empty_trigger_ready", "summary", "issues", "safety",
    }
    if (
        set(payload) != fields
        or payload.get("schema_version")
        != WORKFLOW_RELEASE_TARGET_REVIEW_SCHEMA_VERSION
        or payload.get("candidate_checksum") != candidate_checksum
        or not isinstance(payload.get("publication_ready"), bool)
        or not isinstance(payload.get("empty_trigger_ready"), bool)
    ):
        raise ServiceActionError()
    metadata = payload.get("workflow")
    if (
        not isinstance(metadata, dict)
        or set(metadata) != {"id", "version"}
        or metadata.get("id") != workflow_id
        or metadata.get("version") != version
    ):
        raise ServiceActionError()
    target = payload.get("target")
    if not isinstance(target, dict) or set(target) != {"state", "published_checksum"}:
        raise ServiceActionError()
    state = target.get("state")
    published_checksum = target.get("published_checksum")
    if (
        state not in {"new", "idempotent", "conflict"}
        or (state == "new" and published_checksum is not None)
        or (state != "new" and not _is_hex_digest(published_checksum))
        or payload["publication_ready"] != (state in {"new", "idempotent"})
        or (state == "idempotent" and published_checksum != payload["candidate_checksum"])
        or (state == "conflict" and published_checksum == payload["candidate_checksum"])
    ):
        raise ServiceActionError()
    _validate_workflow_release_review_projection(payload)


def _validate_workflow_release_review_projection(payload: Dict[str, object]) -> None:
    """Validate the shared value-free preflight projection in release reviews."""

    summary = payload.get("summary")
    summary_fields = {
        "node_count", "connector_node_count", "side_effecting_node_count",
        "mapping_count", "blocked_node_count", "issue_count",
    }
    if (
        not isinstance(summary, dict)
        or set(summary) != summary_fields
        or any(not _is_non_negative_integer(summary.get(field)) for field in summary_fields)
        or summary["node_count"] > MAX_WORKFLOW_PREFLIGHT_NODES
        or summary["connector_node_count"] > summary["node_count"]
        or summary["side_effecting_node_count"] > summary["connector_node_count"]
        or summary["blocked_node_count"] > summary["node_count"]
        or summary["mapping_count"]
        > MAX_WORKFLOW_PREFLIGHT_NODES * MAX_WORKFLOW_PREFLIGHT_MAPPINGS
    ):
        raise ServiceActionError()
    issues = payload.get("issues")
    if (
        not isinstance(issues, list)
        or len(issues) > MAX_WORKFLOW_PREFLIGHT_ISSUES
        or summary["issue_count"] != len(issues)
    ):
        raise ServiceActionError()
    for issue in issues:
        if (
            not isinstance(issue, dict)
            or set(issue) != {"code", "severity", "node_id", "path"}
            or issue.get("code") not in {"input_invalid", "required_mapping_input_missing"}
            or issue.get("severity") != "error"
            or (
                issue.get("node_id") is not None
                and not _is_safe_workflow_ref(issue.get("node_id"))
            )
            or not isinstance(issue.get("path"), list)
            or len(issue.get("path")) > 16
            or any(
                not isinstance(part, (str, int)) or isinstance(part, bool)
                for part in issue["path"]
            )
        ):
            raise ServiceActionError()
    if payload.get("safety") != {
        "side_effect_free": True,
        "connector_calls": False,
        "credentials_resolved": False,
        "raw_values_included": False,
    }:
        raise ServiceActionError()


def _is_safe_workflow_ref(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and len(value) <= 128
        and not any(ord(char) < 0x20 or ord(char) == 0x7F for char in value)
    )


def _validate_workflow_inventory(payload: Dict[str, object]) -> None:
    """Reject responses outside the fixed redacted workflow inventory contract."""

    if set(payload) != {"schema_version", "summary", "versions", "window"}:
        raise ServiceActionError()
    if payload.get("schema_version") != WORKFLOW_INVENTORY_SCHEMA_VERSION:
        raise ServiceActionError()
    summary = payload.get("summary")
    if (
        not isinstance(summary, dict)
        or set(summary) != {"total", "status_counts"}
        or not _is_non_negative_integer(summary.get("total"))
    ):
        raise ServiceActionError()
    status_counts = summary.get("status_counts")
    if (
        not isinstance(status_counts, dict)
        or set(status_counts) != {"published", "deprecated", "other"}
        or any(not _is_non_negative_integer(status_counts.get(key)) for key in status_counts)
    ):
        raise ServiceActionError()
    versions = payload.get("versions")
    version_fields = {"workflow_id", "version", "status", "aliases", "checksum"}
    if not isinstance(versions, list) or len(versions) > MAX_WORKFLOW_INVENTORY_ITEMS:
        raise ServiceActionError()
    for version in versions:
        if (
            not isinstance(version, dict)
            or set(version) != version_fields
            or not isinstance(version.get("workflow_id"), str)
            or not version.get("workflow_id")
            or not isinstance(version.get("version"), str)
            or not version.get("version")
            or version.get("status") not in {"published", "deprecated", "other"}
            or not isinstance(version.get("aliases"), list)
            or len(version.get("aliases")) > 16
            or any(
                not isinstance(alias, str) or not alias
                for alias in version.get("aliases")
            )
            or not _is_hex_digest(version.get("checksum"))
        ):
            raise ServiceActionError()
    window = payload.get("window")
    if (
        not isinstance(window, dict)
        or set(window) != {"max_items", "total", "returned", "truncated"}
        or not _is_non_negative_integer(window.get("max_items"))
        or window.get("max_items") < 1
        or window.get("max_items") > MAX_WORKFLOW_INVENTORY_ITEMS
        or not _is_non_negative_integer(window.get("total"))
        or not _is_non_negative_integer(window.get("returned"))
        or window.get("returned") != len(versions)
        or window.get("returned") > window.get("total")
        or window.get("returned") > window.get("max_items")
        or not isinstance(window.get("truncated"), bool)
        or window.get("truncated") != (window.get("returned") < window.get("total"))
        or window.get("total") != summary.get("total")
    ):
        raise ServiceActionError()
    if sum(status_counts.values()) != summary["total"]:
        raise ServiceActionError()


def _validate_backup_readiness(payload: Dict[str, object]) -> None:
    """Reject responses outside the fixed backup-readiness contract."""

    fields = {
        "schema_version", "status", "storage", "state_layout_version", "database_count",
        "workflow_artifact_count", "active_scheduler_lease",
        "scheduler_database_synthesized", "backup_allowed", "blocking_reasons",
    }
    if set(payload) != fields:
        raise ServiceActionError()
    if (
        payload.get("schema_version") != BACKUP_READINESS_SCHEMA_VERSION
        or payload.get("status") not in {"ready", "blocked"}
        or payload.get("storage") != "sqlite"
        or payload.get("state_layout_version") not in {
            "skill2workflow-sqlite-layout-legacy-unversioned",
            "skill2workflow-sqlite-layout-0.1.0",
        }
        or payload.get("database_count") != 3
        or not _is_non_negative_integer(payload.get("workflow_artifact_count"))
        or not isinstance(payload.get("active_scheduler_lease"), bool)
        or not isinstance(payload.get("scheduler_database_synthesized"), bool)
        or not isinstance(payload.get("backup_allowed"), bool)
        or payload.get("backup_allowed") is payload.get("active_scheduler_lease")
        or not isinstance(payload.get("blocking_reasons"), list)
        or payload.get("blocking_reasons") not in ([], ["active_scheduler_lease"])
        or payload.get("blocking_reasons")
        != (["active_scheduler_lease"] if payload.get("active_scheduler_lease") else [])
        or payload.get("status")
        != ("blocked" if payload.get("active_scheduler_lease") else "ready")
    ):
        raise ServiceActionError()


def _validate_backup_inventory(payload: Dict[str, object]) -> None:
    """Reject responses outside the fixed redacted backup inventory contract."""

    if set(payload) != {"schema_version", "status", "total", "backups", "window"}:
        raise ServiceActionError()
    if (
        payload.get("schema_version") != REMOTE_BACKUP_INVENTORY_SCHEMA_VERSION
        or payload.get("status") != "ok"
        or not _is_non_negative_integer(payload.get("total"))
    ):
        raise ServiceActionError()
    backups = payload.get("backups")
    fields = {
        "status",
        "created_at",
        "state_layout_version",
        "workflow_artifact_count",
        "file_count",
        "total_bytes",
    }
    if not isinstance(backups, list) or len(backups) > MAX_REMOTE_BACKUP_INVENTORY_ITEMS:
        raise ServiceActionError()
    for backup in backups:
        if (
            not isinstance(backup, dict)
            or set(backup) != fields
            or backup.get("status") not in {"valid", "invalid"}
            or not isinstance(backup.get("created_at"), str)
            or not isinstance(backup.get("state_layout_version"), str)
            or backup.get("state_layout_version") not in {
                "",
                "skill2workflow-sqlite-layout-legacy-unversioned",
                "skill2workflow-sqlite-layout-0.1.0",
            }
            or not _is_non_negative_integer(backup.get("workflow_artifact_count"))
            or not _is_non_negative_integer(backup.get("file_count"))
            or not _is_non_negative_integer(backup.get("total_bytes"))
        ):
            raise ServiceActionError()
    window = payload.get("window")
    if (
        not isinstance(window, dict)
        or set(window) != {"max_items", "returned", "truncated"}
        or not _is_non_negative_integer(window.get("max_items"))
        or not 1 <= window.get("max_items") <= MAX_REMOTE_BACKUP_INVENTORY_ITEMS
        or not _is_non_negative_integer(window.get("returned"))
        or window.get("returned") != len(backups)
        or window.get("returned") > payload.get("total")
        or window.get("returned") > window.get("max_items")
        or not isinstance(window.get("truncated"), bool)
        or window.get("truncated") != (window.get("returned") < payload.get("total"))
    ):
        raise ServiceActionError()


def _validate_backup_inventory_page(payload: Dict[str, object]) -> None:
    """Reject responses outside the fixed cursor-paged backup contract."""

    if set(payload) != {"schema_version", "status", "total", "backups", "window"}:
        raise ServiceActionError()
    if (
        payload.get("schema_version") != REMOTE_BACKUP_INVENTORY_PAGE_SCHEMA_VERSION
        or payload.get("status") != "ok"
        or not _is_non_negative_integer(payload.get("total"))
    ):
        raise ServiceActionError()
    backups = payload.get("backups")
    fields = {
        "status",
        "created_at",
        "state_layout_version",
        "workflow_artifact_count",
        "file_count",
        "total_bytes",
    }
    if not isinstance(backups, list) or len(backups) > MAX_REMOTE_BACKUP_INVENTORY_PAGE_ITEMS:
        raise ServiceActionError()
    for backup in backups:
        if (
            not isinstance(backup, dict)
            or set(backup) != fields
            or backup.get("status") not in {"valid", "invalid"}
            or not isinstance(backup.get("created_at"), str)
            or not isinstance(backup.get("state_layout_version"), str)
            or backup.get("state_layout_version") not in {
                "",
                "skill2workflow-sqlite-layout-legacy-unversioned",
                "skill2workflow-sqlite-layout-0.1.0",
            }
            or not _is_non_negative_integer(backup.get("workflow_artifact_count"))
            or not _is_non_negative_integer(backup.get("file_count"))
            or not _is_non_negative_integer(backup.get("total_bytes"))
        ):
            raise ServiceActionError()
    window = payload.get("window")
    if (
        not isinstance(window, dict)
        or set(window) != {"max_items", "total", "returned", "has_more", "next_cursor"}
        or not _is_non_negative_integer(window.get("max_items"))
        or not 1 <= window.get("max_items") <= MAX_REMOTE_BACKUP_INVENTORY_PAGE_ITEMS
        or not _is_non_negative_integer(window.get("total"))
        or window.get("total") != payload.get("total")
        or not _is_non_negative_integer(window.get("returned"))
        or window.get("returned") != len(backups)
        or window.get("returned") > window.get("total")
        or window.get("returned") > window.get("max_items")
        or not isinstance(window.get("has_more"), bool)
        or not isinstance(window.get("next_cursor"), str)
        or len(window.get("next_cursor")) > 512
        or any(
            character not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
            for character in window.get("next_cursor")
        )
        or window.get("has_more") != bool(window.get("next_cursor"))
    ):
        raise ServiceActionError()


def _validate_retention_readiness(payload: Dict[str, object]) -> None:
    """Reject responses outside the fixed retention-readiness contract."""

    fields = {
        "schema_version", "status", "storage", "state_layout_version",
        "active_scheduler_lease", "plan_available", "policy_sha256",
        "delete_before", "eligible", "preserved", "blocking_reasons",
    }
    if set(payload) != fields:
        raise ServiceActionError()
    active = payload.get("active_scheduler_lease")
    if (
        payload.get("schema_version") != RETENTION_READINESS_SCHEMA_VERSION
        or payload.get("status") not in {"ready", "blocked"}
        or payload.get("storage") != "sqlite"
        or payload.get("state_layout_version") != "skill2workflow-sqlite-layout-0.1.0"
        or not isinstance(active, bool)
        or not isinstance(payload.get("plan_available"), bool)
        or payload.get("plan_available") is active
        or not _is_hex_digest(payload.get("policy_sha256"))
        or not isinstance(payload.get("delete_before"), str)
        or not payload.get("delete_before")
        or not isinstance(payload.get("blocking_reasons"), list)
        or payload.get("blocking_reasons") != (["active_scheduler_lease"] if active else [])
        or payload.get("status") != ("blocked" if active else "ready")
    ):
        raise ServiceActionError()

    eligible = payload.get("eligible")
    preserved = payload.get("preserved")
    eligible_fields = {
        "terminal_runs", "run_events", "run_cancellations",
        "run_executions", "run_audit_events", "terminal_dispatches",
    }
    preserved_fields = {"nonterminal_runs", "claimed_dispatches"}
    if (
        not isinstance(eligible, dict)
        or set(eligible) != eligible_fields
        or not isinstance(preserved, dict)
        or set(preserved) != preserved_fields
    ):
        raise ServiceActionError()
    values = list(eligible.values()) + list(preserved.values())
    if active:
        if any(value is not None for value in values):
            raise ServiceActionError()
    elif any(not _is_non_negative_integer(value) for value in values):
        raise ServiceActionError()


def _validate_backup_retention_plan(payload: Dict[str, object]) -> None:
    """Reject responses outside the redacted backup-retention contract."""

    fields = {
        "schema_version", "status", "storage", "policy_sha256", "expire_before",
        "minimum_keep", "inventory", "summary", "blocking_reasons",
    }
    if set(payload) != fields:
        raise ServiceActionError()
    if (
        payload.get("schema_version") != REMOTE_BACKUP_RETENTION_PLAN_SCHEMA_VERSION
        or payload.get("status") not in {"ready", "blocked"}
        or payload.get("storage") != "filesystem"
        or not _is_hex_digest(payload.get("policy_sha256"))
        or not isinstance(payload.get("expire_before"), str)
        or not payload.get("expire_before")
        or not _is_non_negative_integer(payload.get("minimum_keep"))
        or not 1 <= payload.get("minimum_keep") <= 1000
        or not isinstance(payload.get("blocking_reasons"), list)
        or payload.get("blocking_reasons") != (
            ["inventory_truncated"] if payload.get("status") == "blocked" else []
        )
    ):
        raise ServiceActionError()
    inventory = payload.get("inventory")
    if (
        not isinstance(inventory, dict)
        or set(inventory) != {"max_items", "returned", "truncated"}
        or not _is_non_negative_integer(inventory.get("max_items"))
        or not 1 <= inventory.get("max_items") <= 1000
        or not _is_non_negative_integer(inventory.get("returned"))
        or inventory.get("returned") > inventory.get("max_items")
        or not isinstance(inventory.get("truncated"), bool)
        or inventory.get("truncated") != (payload.get("status") == "blocked")
    ):
        raise ServiceActionError()
    summary = payload.get("summary")
    summary_fields = {
        "valid_backups", "invalid_backups", "eligible_backups", "eligible_bytes",
        "preserved_backups", "preserved_bytes",
    }
    if not isinstance(summary, dict) or set(summary) != summary_fields:
        raise ServiceActionError()
    values = list(summary.values())
    if payload.get("status") == "blocked":
        if any(value is not None for value in values):
            raise ServiceActionError()
    elif any(not _is_non_negative_integer(value) for value in values):
        raise ServiceActionError()


def _validate_service_probe(payload: Dict[str, object]) -> None:
    """Reject probe results outside the fixed deployment-probe contract."""

    if set(payload) != {"schema_version", "status", "health", "readiness"}:
        raise ServiceActionError()
    if payload.get("schema_version") != SERVICE_PROBE_SCHEMA_VERSION:
        raise ServiceActionError()
    health = payload.get("health")
    readiness = payload.get("readiness")
    for value, allowed in (
        (health, {"ok", "unavailable"}),
        (readiness, {"ready", "not_ready", "unavailable"}),
    ):
        if (
            not isinstance(value, dict)
            or set(value) != {"status", "http_status"}
            or value.get("status") not in allowed
            or not isinstance(value.get("http_status"), int)
            or isinstance(value.get("http_status"), bool)
            or not 0 <= value.get("http_status") <= 599
        ):
            raise ServiceActionError()
    expected = (
        "ready"
        if health["status"] == "ok" and readiness["status"] == "ready"
        else "not_ready"
        if health["status"] == "ok" and readiness["status"] == "not_ready"
        else "unavailable"
    )
    if payload.get("status") != expected:
        raise ServiceActionError()
    if health["status"] == "ok" and health["http_status"] != 200:
        raise ServiceActionError()
    if readiness["status"] == "ready" and readiness["http_status"] != 200:
        raise ServiceActionError()
    if readiness["status"] == "not_ready" and readiness["http_status"] != 503:
        raise ServiceActionError()


def _validate_operational_readiness(payload: Dict[str, object]) -> None:
    """Reject responses outside the fixed aggregate readiness contract."""

    fields = {
        "schema_version",
        "status",
        "service",
        "checks",
        "blocking_reasons",
        "operator_notes",
    }
    if (not isinstance(payload, dict) or set(payload) != fields
            or payload.get("schema_version") != OPERATIONAL_READINESS_SCHEMA_VERSION):
        raise ServiceActionError()
    service = payload.get("service")
    if (
        not isinstance(service, dict)
        or set(service)
        != {
            "status",
            "ready",
            "storage",
            "state_layout_version",
            "scheduler_lease_owned",
        }
        or service.get("status") not in ("starting", "ready", "draining", "stopped")
        or not isinstance(service.get("ready"), bool)
        or service.get("storage") != "sqlite"
        or service.get("state_layout_version")
        != "skill2workflow-sqlite-layout-0.1.0"
        or not isinstance(service.get("scheduler_lease_owned"), bool)
        or (service["ready"] and (service["status"] != "ready" or not service["scheduler_lease_owned"]))
    ):
        raise ServiceActionError()
    checks = payload.get("checks")
    if not isinstance(checks, dict) or set(checks) != {
        "workflow_artifacts", "audit_integrity", "offline_backup"
    }:
        raise ServiceActionError()
    artifacts = checks.get("workflow_artifacts")
    if (
        not isinstance(artifacts, dict)
        or set(artifacts) != {"status", "issue_count"}
        or artifacts.get("status") not in ("clean", "attention", "unavailable")
    ):
        raise ServiceActionError()
    artifact_status, issue_count = artifacts["status"], artifacts["issue_count"]
    if artifact_status == "unavailable":
        if issue_count is not None:
            raise ServiceActionError()
    elif not _is_non_negative_integer(issue_count) or (issue_count == 0) != (artifact_status == "clean"):
        raise ServiceActionError()
    audit = checks.get("audit_integrity")
    if (
        not isinstance(audit, dict)
        or set(audit) != {"status"}
        or audit.get("status") not in ("valid", "invalid", "legacy_unsealed", "unavailable")
    ):
        raise ServiceActionError()
    backup = checks.get("offline_backup")
    if (
        not isinstance(backup, dict)
        or set(backup) != {"status", "active_scheduler_lease"}
        or backup.get("status") not in ("ready", "blocked", "unavailable")
    ):
        raise ServiceActionError()
    backup_status = backup["status"]
    if backup["active_scheduler_lease"] is not {"ready": False, "blocked": True, "unavailable": None}[backup_status]:
        raise ServiceActionError()
    reasons = payload.get("blocking_reasons")
    expected_reasons = _operational_readiness_blockers(
        service_ready=service["ready"], state_layout=service["state_layout_version"],
        artifacts=artifact_status, audit=audit["status"], backup=backup_status,
    )
    if (
        not isinstance(reasons, list)
        or len(reasons) != len(expected_reasons)
        or any(reason not in reasons for reason in expected_reasons)
    ):
        raise ServiceActionError()
    notes = payload.get("operator_notes")
    if (
        not isinstance(notes, list)
        or len(notes) > 1
        or any(note != "offline_backup_requires_stop" for note in notes)
        or ("offline_backup_requires_stop" in notes
            and backup.get("status") != "blocked")
        or (backup.get("status") == "blocked"
            and notes != ["offline_backup_requires_stop"])
    ):
        raise ServiceActionError()
    expected_status = "ready" if not expected_reasons else "attention"
    if payload.get("status") != expected_status:
        raise ServiceActionError()


def _validate_audit_integrity(payload: Dict[str, object]) -> None:
    """Reject responses outside the fixed audit-integrity contract."""

    fields = {
        "schema_version", "status", "algorithm", "event_count",
        "head_digest", "first_invalid_sequence", "reason",
    }
    if set(payload) != fields:
        raise ServiceActionError()
    status = payload.get("status")
    reason = payload.get("reason")
    algorithm = payload.get("algorithm")
    head_digest = payload.get("head_digest")
    if (
        payload.get("schema_version") != AUDIT_INTEGRITY_SCHEMA_VERSION
        or status not in {"valid", "invalid", "legacy_unsealed"}
        or algorithm not in {AUDIT_INTEGRITY_ALGORITHM, ""}
        or not _is_non_negative_integer(payload.get("event_count"))
        or not isinstance(head_digest, str)
        or not _is_non_negative_integer(payload.get("first_invalid_sequence"))
        or reason not in {
            "", "sqlite_storage_required", "integrity_columns_missing",
            "schema_mismatch", "sequence_invalid", "sequence_out_of_order",
            "payload_invalid", "column_mismatch", "prev_digest_mismatch",
            "digest_mismatch",
        }
    ):
        raise ServiceActionError()
    if status == "valid":
        if (
            algorithm != AUDIT_INTEGRITY_ALGORITHM
            or reason != ""
            or payload.get("first_invalid_sequence") != 0
            or (
                (payload.get("event_count") == 0 and head_digest != "")
                or (
                    payload.get("event_count") > 0
                    and not _is_hex_digest(head_digest)
                )
            )
        ):
            raise ServiceActionError()
    elif status == "legacy_unsealed":
        if (
            algorithm != ""
            or reason != "sqlite_storage_required"
            or payload.get("first_invalid_sequence") != 0
            or head_digest != ""
        ):
            raise ServiceActionError()
    elif (
        algorithm != AUDIT_INTEGRITY_ALGORITHM
        or reason == ""
        or head_digest != ""
    ):
        raise ServiceActionError()


def _validate_runtime_info(payload: Dict[str, object]) -> None:
    """Reject responses outside the fixed runtime-info contract."""

    fields = {
        "schema_version", "package_version", "compatibility_line",
        "service_schema_version", "workflow_dsl_schema_version", "storage",
        "state_layout_version", "service_status", "service_ready",
        "scheduler_lease_owned",
    }
    if set(payload) != fields:
        raise ServiceActionError()
    package_version = payload.get("package_version")
    service_status = payload.get("service_status")
    if (
        payload.get("schema_version") != RUNTIME_INFO_SCHEMA_VERSION
        or not isinstance(package_version, str)
        or not package_version
        or len(package_version) > 64
        or any(character.isspace() for character in package_version)
        or payload.get("compatibility_line") != "0.1.x"
        or payload.get("service_schema_version") != SERVICE_SCHEMA_VERSION
        or payload.get("workflow_dsl_schema_version") != WORKFLOW_DSL_SCHEMA_VERSION
        or payload.get("storage") != "sqlite"
        or payload.get("state_layout_version") != "skill2workflow-sqlite-layout-0.1.0"
        or service_status not in {"starting", "ready", "draining", "stopped"}
        or not isinstance(payload.get("service_ready"), bool)
        or not isinstance(payload.get("scheduler_lease_owned"), bool)
        or (payload.get("service_ready") and service_status != "ready")
    ):
        raise ServiceActionError()


def _validate_recurring_schedule_action(
    payload: Dict[str, object], schedule_id: str, enabled: bool
) -> None:
    if (
        set(payload) != {"schema_version", "schedule_id", "enabled", "status", "changed"}
        or payload.get("schema_version") != RECURRING_SCHEDULE_ACTION_SCHEMA_VERSION
        or payload.get("schedule_id") != schedule_id
        or payload.get("enabled") is not enabled
        or payload.get("status") not in {"active", "disabled"}
        or not isinstance(payload.get("changed"), bool)
    ):
        raise ServiceActionError()


def _validate_recurring_schedule_create(
    payload: Dict[str, object],
    definition: Dict[str, object],
) -> None:
    """Validate the fixed redacted recurring-schedule create response."""

    fields = {
        "schema_version",
        "schedule_id",
        "workflow_id",
        "workflow_version",
        "status",
        "enabled",
        "starts_at",
        "next_run_at",
        "interval_seconds",
        "missed_run_policy",
        "created",
    }
    if set(payload) != fields:
        raise ServiceActionError()
    if payload.get("schema_version") != RECURRING_SCHEDULE_CREATE_SCHEMA_VERSION:
        raise ServiceActionError()
    schedule = definition.get("schedule")
    if not isinstance(schedule, dict):
        raise ServiceActionError()
    for response_key, source_key in (
        ("schedule_id", "id"),
        ("workflow_id", "workflow_id"),
        ("workflow_version", "version"),
        ("starts_at", "starts_at"),
        ("interval_seconds", "interval_seconds"),
        ("missed_run_policy", "missed_run_policy"),
    ):
        if payload.get(response_key) != schedule.get(source_key):
            raise ServiceActionError()
    enabled = payload.get("enabled")
    if (
        payload.get("status") not in {"active", "disabled"}
        or (enabled is not True and enabled is not False)
        or (payload.get("status") == "active") != payload.get("enabled")
        or not isinstance(payload.get("next_run_at"), str)
        or not payload.get("next_run_at")
        or not isinstance(payload.get("created"), bool)
    ):
        raise ServiceActionError()
    if payload.get("created"):
        if (
            payload.get("status") != schedule.get("status")
            or payload.get("enabled") is not schedule.get("enabled")
            or payload.get("next_run_at") != schedule.get("next_run_at")
        ):
            raise ServiceActionError()


def _validate_recurring_schedule_update(
    payload: Dict[str, object],
    definition: Dict[str, object],
) -> None:
    """Validate the fixed redacted recurring schedule update response."""

    fields = {
        "schema_version",
        "schedule_id",
        "workflow_id",
        "workflow_version",
        "status",
        "enabled",
        "starts_at",
        "next_run_at",
        "interval_seconds",
        "missed_run_policy",
        "changed",
    }
    if set(payload) != fields:
        raise ServiceActionError()
    if payload.get("schema_version") != RECURRING_SCHEDULE_UPDATE_SCHEMA_VERSION:
        raise ServiceActionError()
    schedule = definition.get("schedule")
    if not isinstance(schedule, dict):
        raise ServiceActionError()
    for response_key, source_key in (
        ("schedule_id", "id"),
        ("workflow_id", "workflow_id"),
        ("workflow_version", "version"),
        ("starts_at", "starts_at"),
        ("interval_seconds", "interval_seconds"),
        ("missed_run_policy", "missed_run_policy"),
    ):
        if payload.get(response_key) != schedule.get(source_key):
            raise ServiceActionError()
    enabled = payload.get("enabled")
    if (
        payload.get("status") not in {"active", "disabled"}
        or (enabled is not True and enabled is not False)
        or (payload.get("status") == "active") != enabled
        or not isinstance(payload.get("next_run_at"), str)
        or not payload.get("next_run_at")
        or not isinstance(payload.get("changed"), bool)
    ):
        raise ServiceActionError()


def _validate_recurring_schedule_patch(
    payload: Dict[str, object],
    schedule_id: str,
) -> None:
    """Validate the fixed redacted recurring schedule patch response."""

    fields = {
        "schema_version",
        "schedule_id",
        "workflow_id",
        "workflow_version",
        "status",
        "enabled",
        "starts_at",
        "next_run_at",
        "interval_seconds",
        "missed_run_policy",
        "changed",
    }
    if set(payload) != fields:
        raise ServiceActionError()
    if payload.get("schema_version") != RECURRING_SCHEDULE_PATCH_SCHEMA_VERSION:
        raise ServiceActionError()
    if payload.get("schedule_id") != schedule_id:
        raise ServiceActionError()
    if (
        not isinstance(payload.get("workflow_id"), str)
        or not payload.get("workflow_id")
        or not isinstance(payload.get("workflow_version"), str)
        or not payload.get("workflow_version")
        or payload.get("status") not in {"active", "disabled"}
        or not isinstance(payload.get("enabled"), bool)
        or (payload.get("status") == "active") != payload.get("enabled")
        or not isinstance(payload.get("starts_at"), str)
        or not payload.get("starts_at")
        or not isinstance(payload.get("next_run_at"), str)
        or not payload.get("next_run_at")
        or not isinstance(payload.get("interval_seconds"), int)
        or isinstance(payload.get("interval_seconds"), bool)
        or not 1 <= payload.get("interval_seconds") <= 31536000
        or payload.get("missed_run_policy") not in {"latest", "skip"}
        or not isinstance(payload.get("changed"), bool)
    ):
        raise ServiceActionError()


def _validate_recurring_schedule_delete(
    payload: Dict[str, object],
    schedule_id: str,
) -> None:
    """Validate the fixed redacted recurring schedule deletion response."""

    if set(payload) != {"schema_version", "schedule_id", "deleted"}:
        raise ServiceActionError()
    if payload.get("schema_version") != RECURRING_SCHEDULE_DELETE_SCHEMA_VERSION:
        raise ServiceActionError()
    if payload.get("schedule_id") != schedule_id:
        raise ServiceActionError()
    if not isinstance(payload.get("deleted"), bool):
        raise ServiceActionError()


def _validate_recurring_schedule_dispatch_list(
    payload: Dict[str, object], schedule_id: str
) -> None:
    statuses = {"claimed", "completed", "failed", "skipped", "uncertain", "other"}
    if set(payload) != {"schema_version", "schedule_id", "summary", "dispatches", "window"}:
        raise ServiceActionError()
    if payload.get("schema_version") != RECURRING_SCHEDULE_DISPATCH_LIST_SCHEMA_VERSION:
        raise ServiceActionError()
    if payload.get("schedule_id") != schedule_id:
        raise ServiceActionError()
    summary = payload.get("summary")
    if (
        not isinstance(summary, dict)
        or set(summary) != {"total", "status_counts"}
        or not _is_non_negative_integer(summary.get("total"))
        or not isinstance(summary.get("status_counts"), dict)
        or set(summary["status_counts"]) != statuses
        or any(not _is_non_negative_integer(value) for value in summary["status_counts"].values())
        or sum(summary["status_counts"].values()) != summary["total"]
    ):
        raise ServiceActionError()
    dispatches = payload.get("dispatches")
    fields = {
        "dispatch_id", "schedule_id", "scheduled_for", "status",
        "coalesced_occurrences", "run_id", "trigger_id", "error_type", "completed_at",
    }
    if not isinstance(dispatches, list) or len(dispatches) > MAX_RECURRING_SCHEDULE_DISPATCH_LIST_ITEMS:
        raise ServiceActionError()
    for dispatch in dispatches:
        if (
            not isinstance(dispatch, dict)
            or set(dispatch) != fields
            or not isinstance(dispatch.get("dispatch_id"), str)
            or not dispatch.get("dispatch_id")
            or len(dispatch.get("dispatch_id")) > 128
            or not isinstance(dispatch.get("schedule_id"), str)
            or not dispatch.get("schedule_id")
            or len(dispatch.get("schedule_id")) > 128
            or (schedule_id and dispatch.get("schedule_id") != schedule_id)
            or dispatch.get("status") not in statuses
            or any(not isinstance(dispatch.get(field), str) for field in (
                "scheduled_for", "run_id", "trigger_id", "error_type", "completed_at"
            ))
            or len(dispatch.get("error_type", "")) > 64
            or not _is_non_negative_integer(dispatch.get("coalesced_occurrences"))
        ):
            raise ServiceActionError()
    window = payload.get("window")
    if (
        not isinstance(window, dict)
        or set(window) != {"max_items", "total", "returned", "truncated"}
        or not _is_non_negative_integer(window.get("max_items"))
        or window.get("max_items") < 1
        or window.get("max_items") > MAX_RECURRING_SCHEDULE_DISPATCH_LIST_ITEMS
        or not _is_non_negative_integer(window.get("total"))
        or not _is_non_negative_integer(window.get("returned"))
        or window.get("returned") != len(dispatches)
        or window.get("returned") > window.get("total")
        or window.get("returned") > window.get("max_items")
        or not isinstance(window.get("truncated"), bool)
        or window.get("truncated") != (window.get("returned") < window.get("total"))
        or window.get("total") != summary.get("total")
    ):
        raise ServiceActionError()


def _validate_recurring_schedule_dispatch_page(
    payload: Dict[str, object], schedule_id: str
) -> None:
    _validate_recurring_schedule_dispatch_list_page_shape(payload, schedule_id)


def _validate_recurring_schedule_dispatch_review(
    payload: Dict[str, object], dispatch_id: str
) -> None:
    fields = {
        "schema_version",
        "dispatch_id",
        "schedule_id",
        "scheduled_for",
        "status",
        "expected_completed_at",
        "outcome",
        "reviewed_at",
        "changed",
    }
    if set(payload) != fields:
        raise ServiceActionError()
    if (
        payload.get("schema_version") != RECURRING_SCHEDULE_DISPATCH_REVIEW_SCHEMA_VERSION
        or payload.get("dispatch_id") != dispatch_id
        or not isinstance(payload.get("schedule_id"), str)
        or not payload.get("schedule_id")
        or len(payload.get("schedule_id")) > 128
        or any(
            not isinstance(payload.get(field), str) or not payload.get(field)
            for field in ("scheduled_for", "expected_completed_at", "reviewed_at")
        )
        or payload.get("status") != "uncertain"
        or payload.get("outcome")
        not in {"effect_confirmed", "effect_not_observed", "no_conclusion"}
        or not isinstance(payload.get("changed"), bool)
    ):
        raise ServiceActionError()


def _validate_recurring_schedule_dispatch_list_page_shape(
    payload: Dict[str, object], schedule_id: str
) -> None:
    statuses = {"claimed", "completed", "failed", "skipped", "uncertain", "other"}
    if set(payload) != {"schema_version", "schedule_id", "summary", "dispatches", "window"}:
        raise ServiceActionError()
    if payload.get("schema_version") != RECURRING_SCHEDULE_DISPATCH_PAGE_SCHEMA_VERSION:
        raise ServiceActionError()
    if payload.get("schedule_id") != schedule_id:
        raise ServiceActionError()
    summary = payload.get("summary")
    if (
        not isinstance(summary, dict)
        or set(summary) != {"total", "status_counts"}
        or not _is_non_negative_integer(summary.get("total"))
        or not isinstance(summary.get("status_counts"), dict)
        or set(summary["status_counts"]) != statuses
        or any(not _is_non_negative_integer(value) for value in summary["status_counts"].values())
        or sum(summary["status_counts"].values()) != summary["total"]
    ):
        raise ServiceActionError()
    dispatches = payload.get("dispatches")
    fields = {
        "dispatch_id", "schedule_id", "scheduled_for", "status",
        "coalesced_occurrences", "run_id", "trigger_id", "error_type", "completed_at",
    }
    if not isinstance(dispatches, list) or len(dispatches) > MAX_RECURRING_SCHEDULE_DISPATCH_PAGE_ITEMS:
        raise ServiceActionError()
    for dispatch in dispatches:
        if (
            not isinstance(dispatch, dict)
            or set(dispatch) != fields
            or not isinstance(dispatch.get("dispatch_id"), str)
            or not dispatch.get("dispatch_id")
            or len(dispatch.get("dispatch_id")) > 128
            or not isinstance(dispatch.get("schedule_id"), str)
            or not dispatch.get("schedule_id")
            or len(dispatch.get("schedule_id")) > 128
            or (schedule_id and dispatch.get("schedule_id") != schedule_id)
            or dispatch.get("status") not in statuses
            or any(not isinstance(dispatch.get(field), str) for field in (
                "scheduled_for", "run_id", "trigger_id", "error_type", "completed_at"
            ))
            or len(dispatch.get("error_type", "")) > 64
            or not _is_non_negative_integer(dispatch.get("coalesced_occurrences"))
        ):
            raise ServiceActionError()
    window = payload.get("window")
    if (
        not isinstance(window, dict)
        or set(window) != {"max_items", "total", "returned", "has_more", "next_cursor"}
        or not _is_non_negative_integer(window.get("max_items"))
        or window.get("max_items") < 1
        or window.get("max_items") > MAX_RECURRING_SCHEDULE_DISPATCH_PAGE_ITEMS
        or not _is_non_negative_integer(window.get("total"))
        or not _is_non_negative_integer(window.get("returned"))
        or window.get("returned") != len(dispatches)
        or window.get("returned") > window.get("total")
        or window.get("returned") > window.get("max_items")
        or not isinstance(window.get("has_more"), bool)
        or not isinstance(window.get("next_cursor"), str)
        or len(window.get("next_cursor", "")) > 512
        or window.get("has_more") != bool(window.get("next_cursor"))
        or window.get("total") != summary.get("total")
    ):
        raise ServiceActionError()


def _validate_support_bundle(payload: Dict[str, object]) -> None:
    """Reject responses outside the fixed redacted support-bundle contract."""

    if set(payload) != {"schema_version", "service", "run_list", "observability"}:
        raise ServiceActionError()
    if payload.get("schema_version") != SUPPORT_BUNDLE_SCHEMA_VERSION:
        raise ServiceActionError()
    service = payload.get("service")
    statuses = {"starting", "ready", "draining", "stopped", "unknown"}
    if (
        not isinstance(service, dict)
        or set(service) != {"status", "ready", "storage", "scheduler_lease_owned"}
        or service.get("status") not in statuses
        or not isinstance(service.get("ready"), bool)
        or service.get("storage") != "sqlite"
        or not isinstance(service.get("scheduler_lease_owned"), bool)
    ):
        raise ServiceActionError()

    run_list = payload.get("run_list")
    if not isinstance(run_list, dict):
        raise ServiceActionError()
    _validate_run_list(run_list)

    observability = payload.get("observability")
    workflow_statuses = {"published", "deprecated", "other"}
    run_statuses = {
        "created", "running", "waiting", "completed", "failed", "cancelled", "interrupted", "other"
    }
    dispatch_statuses = {"claimed", "completed", "failed", "skipped", "uncertain", "other"}
    routes = {
        "health", "readiness", "metrics", "control_snapshot", "support_bundle", "run_list",
        "run_detail", "workflow_trigger", "run_cancel", "run_resume", "unknown",
    }
    status_classes = {"2xx", "4xx", "5xx"}

    def valid_counts(value, keys):
        return (
            isinstance(value, dict)
            and set(value) == keys
            and all(_is_non_negative_integer(item) for item in value.values())
        )

    http_requests = observability.get("http_requests") if isinstance(observability, dict) else None
    if (
        not isinstance(observability, dict)
        or set(observability) != {
            "service_status", "ready", "scheduler_lease_owned", "uptime_seconds",
            "workflow_status_counts", "run_status_counts", "dispatch_status_counts",
            "audit_event_count", "recurring_schedule_count", "http_requests",
        }
        or observability.get("service_status") not in statuses
        or observability.get("service_status") != service.get("status")
        or not isinstance(observability.get("ready"), bool)
        or observability.get("ready") != service.get("ready")
        or not isinstance(observability.get("scheduler_lease_owned"), bool)
        or observability.get("scheduler_lease_owned") != service.get("scheduler_lease_owned")
        or not isinstance(observability.get("uptime_seconds"), (int, float))
        or isinstance(observability.get("uptime_seconds"), bool)
        or not math.isfinite(float(observability.get("uptime_seconds")))
        or observability.get("uptime_seconds") < 0
        or not valid_counts(observability.get("workflow_status_counts"), workflow_statuses)
        or not valid_counts(observability.get("run_status_counts"), run_statuses)
        or not valid_counts(observability.get("dispatch_status_counts"), dispatch_statuses)
        or not _is_non_negative_integer(observability.get("audit_event_count"))
        or not _is_non_negative_integer(observability.get("recurring_schedule_count"))
        or not isinstance(http_requests, dict)
        or set(http_requests) != routes
        or any(
            not isinstance(counts, dict)
            or set(counts) != status_classes
            or any(not _is_non_negative_integer(item) for item in counts.values())
            for counts in http_requests.values()
        )
    ):
        raise ServiceActionError()


def _validate_audit_consistency_counts(summary) -> None:
    summary_fields = {
        "run_count", "checked_runs", "attention_runs", "missing_events",
        "duplicate_events", "unexpected_events", "truncated",
    }
    if (
        not isinstance(summary, dict)
        or set(summary) != summary_fields
        or any(not _is_non_negative_integer(summary.get(field)) for field in summary_fields - {"truncated"})
        or not isinstance(summary.get("truncated"), bool)
        or summary.get("checked_runs") > MAX_RUN_AUDIT_REPORT_RUNS
        or summary.get("run_count") < summary.get("checked_runs")
    ):
        raise ServiceActionError()


def _validate_audit_consistency_summary(payload: Dict[str, object]) -> None:
    if (set(payload) != {"schema_version", "status", "summary"}
            or payload["schema_version"] != RUN_AUDIT_SUMMARY_SCHEMA_VERSION):
        raise ServiceActionError()
    summary = payload["summary"]
    _validate_audit_consistency_counts(summary)
    checked = summary["checked_runs"]
    attention = summary["attention_runs"]
    differences = summary["missing_events"] + summary["duplicate_events"] + summary["unexpected_events"]
    if (checked != min(summary["run_count"], MAX_RUN_AUDIT_REPORT_RUNS)
            or summary["truncated"] != (checked < summary["run_count"])
            or attention > checked or attention > differences or bool(attention) != bool(differences)
            or payload["status"] != ("attention" if attention or summary["truncated"] else "clean")):
        raise ServiceActionError()


def _validate_audit_consistency(payload: Dict[str, object]) -> None:
    """Reject responses outside the fixed run-audit report contract."""

    if (set(payload) != {"schema_version", "status", "summary", "runs"}
            or payload["schema_version"] != RUN_AUDIT_REPORT_SCHEMA_VERSION
            or payload["status"] not in ("clean", "attention")):
        raise ServiceActionError()
    summary = payload["summary"]
    _validate_audit_consistency_counts(summary)
    _validate_run_audit_rows(payload["runs"], MAX_RUN_AUDIT_REPORT_RUNS)
    if summary["checked_runs"] != len(payload["runs"]):
        raise ServiceActionError()


def _validate_run_audit_rows(runs, max_items):
    if not isinstance(runs, list) or len(runs) > max_items:
        raise ServiceActionError()
    run_fields = {
        "run_id", "workflow_id", "workflow_version", "run_status", "status",
        "expected_event_count", "observed_event_count", "missing", "duplicate", "unexpected",
    }

    def valid_differences(value):
        return isinstance(value, list) and len(value) <= MAX_RUN_AUDIT_REPORT_TYPES and all(
            isinstance(item, dict)
            and set(item) == {"type", "count"}
            and isinstance(item.get("type"), str)
            and item.get("type")
            and _is_non_negative_integer(item.get("count"))
            and item.get("count") > 0
            for item in value
        )

    for run in runs:
        if (
            not isinstance(run, dict)
            or set(run) != run_fields
            or not _is_safe_run_identifier(run.get("run_id"))
            or any(
                not isinstance(run.get(field), str) or not run.get(field)
                for field in ("run_id", "workflow_id", "workflow_version", "run_status")
            )
            or run.get("status") not in ("clean", "attention")
            or any(
                not _is_non_negative_integer(run.get(field))
                for field in ("expected_event_count", "observed_event_count")
            )
            or not valid_differences(run.get("missing"))
            or not valid_differences(run.get("duplicate"))
            or not valid_differences(run.get("unexpected"))
        ):
            raise ServiceActionError()


def _validate_run_audit_page(payload, max_items, after_run_id):
    if (set(payload) != {"schema_version", "status", "summary", "runs", "window"}
            or payload["schema_version"] != RUN_AUDIT_PAGE_SCHEMA_VERSION):
        raise ServiceActionError()
    runs = payload["runs"]
    _validate_run_audit_rows(runs, max_items)
    ids = [run["run_id"] for run in runs]
    if ids != sorted(set(ids)) or (ids and ids[0] <= after_run_id):
        raise ServiceActionError()
    try:
        cursors = [run_audit_page_cursor(run_id) for run_id in ids]
    except ValueError:
        raise ServiceActionError() from None
    window = payload["window"]
    if (not isinstance(window, dict) or set(window) != {"max_items", "has_more", "next_cursor"}
            or type(window["max_items"]) is not int or window["max_items"] != max_items
            or type(window["has_more"]) is not bool
            or (window["has_more"] and (not cursors or window["next_cursor"] != cursors[-1]))
            or (not window["has_more"] and window["next_cursor"] is not None)):
        raise ServiceActionError()
    kinds = ("missing", "duplicate", "unexpected")
    attention = 0
    for run in runs:
        has_difference = any(run[kind] for kind in kinds)
        if (run["status"] != ("attention" if has_difference else "clean")
                or (not has_difference and run["expected_event_count"] != run["observed_event_count"])):
            raise ServiceActionError()
        attention += int(has_difference)
    summary = payload["summary"]
    if (not isinstance(summary, dict)
            or set(summary) != {"checked_runs", "attention_runs", *(f"{kind}_events" for kind in kinds)}
            or not all(_is_non_negative_integer(value) for value in summary.values())
            or summary["checked_runs"] != len(runs) or summary["attention_runs"] != attention
            or payload["status"] != ("attention" if attention else "clean")):
        raise ServiceActionError()
    for kind in kinds:
        visible = sum(row["count"] for run in runs for row in run[kind])
        capped = any(len(run[kind]) == MAX_RUN_AUDIT_REPORT_TYPES for run in runs)
        if summary[f"{kind}_events"] < visible or (not capped and summary[f"{kind}_events"] != visible):
            raise ServiceActionError()


def _is_non_negative_integer(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_hex_digest(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char.isdigit() or "a" <= char <= "f" for char in value)
    )


def _is_safe_run_identifier(value: object) -> bool:
    return (
        isinstance(value, str)
        and value.startswith("run_")
        and 5 <= len(value) <= 128
        and all(char.isalnum() or char in {"_", "-"} for char in value)
    )


def _safe_json_response_headers(
    response,
    *,
    max_response_bytes: int = MAX_SERVICE_ACTION_RESPONSE_BYTES,
) -> bool:
    declared_lengths = response.headers.get_all("Content-Length", [])
    if len(declared_lengths) > 1:
        return False
    transfer_encodings = response.headers.get_all("Transfer-Encoding", [])
    if transfer_encodings and (
        declared_lengths or len(transfer_encodings) != 1 or transfer_encodings[0].strip().lower() != "chunked"
    ):
        return False
    if declared_lengths:
        try:
            declared_length = int(declared_lengths[0])
        except (TypeError, ValueError):
            return False
        if declared_length < 0 or declared_length > max_response_bytes:
            return False
    return (
        response.headers.get_content_type() == "application/json"
        and not response.headers.get("Content-Encoding", "")
        and "no-store" in response.headers.get("Cache-Control", "").lower()
    )


def _decode_response(
    response,
    *,
    max_response_bytes: int = MAX_SERVICE_ACTION_RESPONSE_BYTES,
    reject_duplicate_keys: bool = False,
) -> Dict[str, object]:
    body = response.read(max_response_bytes + 1)
    if len(body) > max_response_bytes:
        raise ServiceActionError()
    declared = response.headers.get("Content-Length")
    if declared is not None and len(body) != int(declared):
        raise ServiceActionError()
    try:
        payload = json.loads(
            body.decode("utf-8"),
            object_pairs_hook=unique_json_object if reject_duplicate_keys else None,
        )
    except (ValueError, RecursionError) as error:
        raise ServiceActionError() from error
    if not isinstance(payload, dict):
        raise ServiceActionError()
    return payload


def _validate_run_id(run_id: str) -> str:
    value = str(run_id)
    if (
        not value.startswith("run_")
        or len(value) > 128
        or any(not (char.isalnum() or char in {"_", "-"}) for char in value)
    ):
        raise ValueError("run_id must be a safe run identifier")
    return value


def _workflow_document_identity(workflow: Dict[str, object]) -> tuple[str, str]:
    metadata = workflow.get("workflow")
    if not isinstance(metadata, dict):
        raise ValueError("workflow.workflow must be a JSON object")
    workflow_id = metadata.get("id")
    version = metadata.get("version")
    if not isinstance(workflow_id, str) or not isinstance(version, str):
        raise ValueError("workflow identity must be present")
    return (
        _validate_workflow_ref(workflow_id, "workflow_id"),
        _validate_workflow_ref(version, "version"),
    )


def _validate_workflow_ref(value: str, field: str) -> str:
    """Validate one workflow path component before URL quoting."""

    if not isinstance(value, str) or not value or len(value) > 128:
        raise ValueError(f"{field} must be a non-empty safe workflow identifier")
    if any(
        ord(char) < 0x20
        or ord(char) == 0x7F
        or char in {"/", "?", "#"}
        for char in value
    ):
        raise ValueError(f"{field} must be a non-empty safe workflow identifier")
    return value


def _validate_trigger_response(
    payload: Dict[str, object],
    *,
    workflow_id: str,
    source: str,
    idempotency_key: str,
    input_keys,
) -> None:
    """Reject responses outside the fixed published-trigger envelope."""

    fields = {
        "trigger_id",
        "workflow_id",
        "workflow_version",
        "run_id",
        "run_status",
        "source",
        "idempotency_key",
        "input_keys",
    }
    if set(payload) != fields:
        raise ServiceActionError()
    for field in ("trigger_id", "workflow_id", "workflow_version", "run_id", "run_status", "source", "idempotency_key"):
        if not isinstance(payload.get(field), str) or not payload.get(field):
            raise ServiceActionError()
    if payload["workflow_id"] != workflow_id or payload["source"] != source:
        raise ServiceActionError()
    if payload["idempotency_key"] != idempotency_key:
        raise ServiceActionError()
    if not payload["trigger_id"].startswith("trigger_"):
        raise ServiceActionError()
    try:
        _validate_run_id(payload["run_id"])
    except ValueError as error:
        raise ServiceActionError() from error
    if payload["run_status"] not in {
        "created",
        "running",
        "waiting",
        "completed",
        "failed",
        "cancelled",
        "interrupted",
    }:
        raise ServiceActionError()
    response_input_keys = payload["input_keys"]
    if (
        not isinstance(response_input_keys, list)
        or any(not isinstance(value, str) for value in response_input_keys)
        or response_input_keys != sorted(set(response_input_keys))
        or response_input_keys != list(input_keys)
    ):
        raise ServiceActionError()


def _validate_workflow_release_response(
    payload: Dict[str, object], *, workflow_id: str, version: str, checksum: str,
) -> None:
    """Only the compact receipt for the submitted candidate confirms its publication."""
    if payload != {
        "schema_version": WORKFLOW_RELEASE_SCHEMA_VERSION,
        "workflow_id": workflow_id,
        "version": version,
        "status": "published",
        "checksum": checksum,
    }:
        raise ServiceActionError("workflow publication outcome unconfirmed; review the target before retrying")


def _validate_workflow_promotion_response(
    payload: Dict[str, object],
    *,
    workflow_id: str,
    version: str,
    alias: str,
) -> None:
    """Reject responses outside the fixed redacted promotion contract."""

    fields = {
        "schema_version",
        "workflow_id",
        "version",
        "alias",
        "status",
        "checksum",
    }
    if set(payload) != fields or payload.get("schema_version") != WORKFLOW_PROMOTION_SCHEMA_VERSION:
        raise ServiceActionError()
    if (
        payload.get("workflow_id") != workflow_id
        or payload.get("version") != version
        or payload.get("alias") != alias
        or payload.get("status") != "promoted"
        or not _is_hex_digest(payload.get("checksum"))
    ):
        raise ServiceActionError()


def _validate_workflow_deprecation_response(
    payload: Dict[str, object],
    *,
    workflow_id: str,
    version: str,
) -> None:
    """Reject responses outside the fixed redacted deprecation contract."""

    fields = {"schema_version", "workflow_id", "version", "status", "checksum"}
    if set(payload) != fields or payload.get("schema_version") != WORKFLOW_DEPRECATION_SCHEMA_VERSION:
        raise ServiceActionError()
    if (
        payload.get("workflow_id") != workflow_id
        or payload.get("version") != version
        or payload.get("status") != "deprecated"
        or not _is_hex_digest(payload.get("checksum"))
    ):
        raise ServiceActionError()


def _validate_workflow_diff_response(
    payload: Dict[str, object],
    *,
    workflow_id: str,
    from_version: str,
    to_version: str,
) -> None:
    """Reject responses outside the fixed structural diff contract."""

    if set(payload) != {"schema_version", "workflow_id", "from", "to", "changed", "changes"}:
        raise ServiceActionError()
    if (
        payload.get("schema_version") != WORKFLOW_DIFF_SCHEMA_VERSION
        or payload.get("workflow_id") != workflow_id
        or not isinstance(payload.get("changed"), bool)
    ):
        raise ServiceActionError()

    def validate_record(record, expected_version):
        if (
            not isinstance(record, dict)
            or set(record) != {"version", "status", "checksum", "aliases"}
            or record.get("version") != expected_version
            or record.get("status") not in {"published", "deprecated"}
            or not _is_hex_digest(record.get("checksum"))
            or not isinstance(record.get("aliases"), list)
            or record.get("aliases") != sorted(set(record.get("aliases")))
            or any(not isinstance(alias, str) or not alias for alias in record.get("aliases"))
        ):
            raise ServiceActionError()

    validate_record(payload.get("from"), from_version)
    validate_record(payload.get("to"), to_version)
    changes = payload.get("changes")
    if not isinstance(changes, dict) or set(changes) != {
        "sections",
        "workflow_changed",
        "entry_changed",
        "input_schema_changed",
        "policies_changed",
        "other_changed",
        "nodes",
        "edges",
    }:
        raise ServiceActionError()
    sections = changes.get("sections")
    if (
        not isinstance(sections, list)
        or len(sections) != len(set(sections))
        or any(
            section not in {"workflow", "entry", "input_schema", "policies", "nodes", "edges", "other"}
            for section in sections
        )
        or any(not isinstance(changes.get(field), bool) for field in (
            "workflow_changed", "entry_changed", "input_schema_changed",
            "policies_changed", "other_changed",
        ))
    ):
        raise ServiceActionError()
    for field in ("nodes", "edges"):
        value = changes.get(field)
        if (
            not isinstance(value, dict)
            or set(value) != {"added", "removed", "changed"}
            or any(
                not isinstance(value.get(key), list)
                or value.get(key) != sorted(set(value.get(key)))
                or any(not isinstance(item, str) or not item for item in value.get(key))
                for key in ("added", "removed", "changed")
            )
        ):
            raise ServiceActionError()
def _validate_workflow_alias(alias: str) -> str:
    value = str(alias).strip()
    if len(value.encode("utf-8")) > 64 or not _WORKFLOW_ALIAS_PATTERN.fullmatch(value):
        raise ValueError(
            "workflow alias must start with a lowercase letter and contain only "
            "lowercase letters, numbers, ., _, or - (at most 64 UTF-8 bytes)"
        )
    return value


def _validate_schedule_id(schedule_id: str) -> str:
    value = str(schedule_id)
    if (
        not value
        or len(value) > 128
        or any(not (char.isalnum() or char in {"-", "_", "."}) for char in value)
    ):
        raise ValueError("schedule_id must be a safe schedule identifier")
    return value


def _validate_dispatch_id(dispatch_id: str) -> str:
    value = str(dispatch_id)
    if (
        not value
        or len(value) > 128
        or any(not (char.isalnum() or char in {"-", "_", "."}) for char in value)
    ):
        raise ValueError("dispatch_id must be a safe dispatch identifier")
    return value


def _error_message(
    status_code: int, conflict_message: str, not_found_message: str = "run not found"
) -> str:
    return {
        400: "invalid service action",
        401: "authentication required",
        404: not_found_message,
        409: conflict_message,
        413: "service action body is too large",
        503: "service unavailable",
    }.get(status_code, "service action failed")


def _validate_http_request_reviews(reviews, nodes):
    """Verify ordered coverage of every built-in HTTP tool node and derive its issue."""
    http_nodes = [
        node for node in nodes if node["type"] == "tool_call" and node["connector"]
        and node["connector"]["id"] in {"http", "http_assert"}
    ]
    if not isinstance(reviews, list) or len(reviews) != len(http_nodes):
        raise ServiceActionError()
    blocked = {}
    for review, node in zip(reviews, http_nodes):
        if (
            not isinstance(review, dict) or set(review) != {"node_id", "status"}
            or review["node_id"] != node["id"] or not isinstance(review["status"], str)
        ):
            raise ServiceActionError()
        status = review["status"]
        if status == "configured":
            continue
        if status not in HTTP_REQUEST_PREFLIGHT_ISSUES:
            raise ServiceActionError()
        code, path = HTTP_REQUEST_PREFLIGHT_ISSUES[status]
        blocked[node["id"]] = {"code": code, "severity": "error", "node_id": node["id"], "path": list(path)}
    return blocked
