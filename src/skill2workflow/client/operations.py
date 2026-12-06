"""Guarded service operations shared by the SDK, compatibility CLI and workspace gateway."""

from __future__ import annotations

import json
import math
import time
import urllib.error
from contextlib import contextmanager
from functools import wraps
from http.client import HTTPException
from pathlib import Path
from typing import Callable, Dict, List, Optional, ParamSpec
from urllib.parse import urlencode, urlsplit

from pydantic import BaseModel, ValidationError

from ..service_routes import (
    ENDPOINTS, run_identifier, schedule_identifier, url_for, workflow_identifier,
)
from .transport import MAX_SERVICE_ACTION_RESPONSE_BYTES, ServiceActionError, _decode_response, open_response, service_endpoint
from ..domain import audit, mutations, operations, resources, reviews, run_detail
from ..domain.requests import OPERATIONS
from ..domain.api import ContinuationReceipt, Health, NotReady, Ready, ResumeReceipt, TriggerReceipt
from ..backup import (
    MAX_REMOTE_BACKUP_INVENTORY_ITEMS,
    MAX_REMOTE_BACKUP_INVENTORY_PAGE_ITEMS,
)
from ..operational_readiness import (
    MAX_WORKSPACE_READINESS_REQUEST_BYTES, WORKSPACE_READINESS_MISMATCH,
    _workspace_directory_identity, _workspace_proof_for_identity,
)
from ..dashboard import (
    MAX_RECURRING_SCHEDULE_DISPATCH_PAGE_ITEMS,
    MAX_RECURRING_SCHEDULE_DISPATCH_REVIEW_RESPONSE_BYTES,
    MAX_RECURRING_SCHEDULE_CREATE_RESPONSE_BYTES,
    MAX_RECURRING_SCHEDULE_UPDATE_RESPONSE_BYTES,
    MAX_RECURRING_SCHEDULE_PATCH_RESPONSE_BYTES,
    MAX_RECURRING_SCHEDULE_DELETE_RESPONSE_BYTES,
    RUN_DETAIL_SCHEMA_VERSION,
    MAX_RUN_PAGE_ITEMS,
    MAX_AUDIT_EVENT_LIST_ITEMS,
)
from ..artifact_io import (
    WORKFLOW_CANDIDATE_MISMATCH, WorkflowCandidateMismatch,
    publication_candidate_checksum, validate_expected_candidate_checksum,
)
from ..control_plane import (
    _normalize_deprecation_precondition, _normalize_workflow_alias as _validate_workflow_alias,
    normalize_expected_waiting_sequence,
    MAX_RUN_AUDIT_PAGE_ITEMS,
    MAX_RUN_AUDIT_PAGE_RESPONSE_BYTES,
    MAX_RUN_AUDIT_SUMMARY_RESPONSE_BYTES,
    run_audit_page_position,
)
from ..preflight import (
    MappingHints, normalize_preflight_input,
    release_preflight_matches_input,
    MAX_WORKFLOW_PREFLIGHT_INPUT_KEYS,
)
from ..credentials import read_service_bearer_token
from ..run_audit_scan import DEFAULT_RUN_AUDIT_SCAN_PAGES, scan_run_audit_pages
from ..triggers import MAX_TRIGGER_RUN_REVIEW_BYTES, normalize_trigger_request, valid_trigger_run_review
from ..scheduler import calendar_fields
from ..schedules import (
    MAX_RECURRING_SCHEDULE_EDIT_STATE_BYTES as MAX_RECURRING_SCHEDULE_EDIT_STATE_BYTES, SCHEDULE_PATCH_FIELDS,
    MAX_RECURRING_SCHEDULE_UPDATE_RECEIPT_BYTES as MAX_RECURRING_SCHEDULE_UPDATE_RECEIPT_BYTES,
    normalize_recurring_schedule_definition, validate_recurring_key_prefix,
    validate_recurring_schedule_revision, validate_recurring_schedule_update_operation,
    validate_recurring_schedule_update_operation_id,
)
from ..webhooks import MAX_REQUEST_BODY_BYTES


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
MAX_REMOTE_WORKFLOW_INVENTORY_RESPONSE_BYTES = 64 * 1024
MAX_REMOTE_WORKFLOW_EXPLANATION_RESPONSE_BYTES = 64 * 1024
MAX_REMOTE_WORKFLOW_PREFLIGHT_REQUEST_BYTES = MAX_REQUEST_BODY_BYTES
MAX_REMOTE_WORKFLOW_PREFLIGHT_RESPONSE_BYTES = 64 * 1024


def validated_response(payload, model, **identity):
    """Validate the projection and its request identity with redacted protocol errors."""
    try:
        result = model.model_validate(payload)
    except ValidationError:
        raise ServiceActionError() from None
    if any(getattr(result, field) != expected for field, expected in identity.items()):
        raise ServiceActionError()
    return result


Arguments = ParamSpec("Arguments")


def read_resource(resource, service_url, token_file, options=None):
    """Bind each discovery response to the requested resource, filters and window."""
    from ..service_routes.pagination import PAGED_ROUTES
    options = dict(options or {})
    route = ENDPOINTS[resource.operation]
    path_fields = {key: options.pop(key) for key in route.fields if key in options}
    if "schedule_id" in path_fields:
        path_fields["schedule_id"] = schedule_identifier(path_fields["schedule_id"])
    if "operation_id" in path_fields:
        validate_recurring_schedule_update_operation_id(path_fields["operation_id"])
    if "dispatch_id" in path_fields:
        path_fields["dispatch_id"] = schedule_identifier(path_fields["dispatch_id"], "dispatch_id")
    path = url_for(resource.operation, **path_fields)
    if options:
        paging = PAGED_ROUTES.get(resource.operation)
        if paging is None:
            raise ValueError("this discovery resource does not accept query parameters")
        if resource is resources.AUDIT_EVENTS:
            for key in ("workflow_id", "workflow_version"):
                if options.get(key):
                    workflow_identifier(options[key], key)
            if options.get("run_id"):
                run_identifier(options["run_id"])
            kind = options.get("event_type", "")
            if not isinstance(kind, str) or len(kind) > 64 or any(ord(ch) < 32 or ord(ch) == 127 for ch in kind):
                raise ValueError("event_type must be at most 64 characters")
        options = paging.client_parameters(options)
        path += "?" + urlencode(options)
    payload = _get_json(service_url, token_file, path, conflict_message=resource.label + " unavailable",
                        not_found_message=resource.not_found, max_response_bytes=resource.byte_limit,
                        reject_duplicate_keys=resource.reject_duplicate_keys)
    if resource in (resources.DISPATCHES, resources.DISPATCH_PAGE):
        path_fields["schedule_id"] = ""
    result = validated_response(payload, resource.model, **path_fields)
    if options and result.window.max_items != options["max_items"]:
        raise ServiceActionError("service returned a different page size")
    if options and (filters := getattr(result, "filters", None)):
        if any(options[key] != value for key, value in filters.model_dump().items() if key in options):
            raise ServiceActionError("service returned different page filters")
    return payload, result


def _as_document(operation: Callable[Arguments, BaseModel]) -> Callable[Arguments, dict]:
    """Keep dictionary results for callers of the original service client."""
    @wraps(operation)
    def document(*args, **kwargs):
        return operation(*args, **kwargs).model_dump(by_alias=True, exclude_unset=True)
    return document


def _checked_response(payload, model, **identity):
    validated_response(payload, model, **identity)
    return payload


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


def fetch_service_probe(service_url: str) -> Dict[str, object]:
    """Probe health and readiness without credentials or response disclosure."""

    return _fetch_service_probe(service_url)


def _fetch_service_probe(
    service_url: str,
    *,
    deadline: Optional[float] = None,
    monotonic=time.monotonic,
) -> Dict[str, object]:
    budget = {"deadline": deadline, "monotonic": monotonic}
    health = _fetch_probe_endpoint(service_url, url_for("health"), models={200: Health}, **budget)
    readiness = _fetch_probe_endpoint(service_url, url_for("readiness"), models={200: Ready, 503: NotReady}, **budget)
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
    _checked_response(payload, operations.ServiceProbe)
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
    service_endpoint(service_url, url_for("health"))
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
    models: dict[int, type[BaseModel]],
    deadline: Optional[float] = None,
    monotonic=time.monotonic,
) -> Dict[str, object]:
    endpoint = service_endpoint(service_url, path)
    timeout = SERVICE_PROBE_TIMEOUT_SECONDS
    if deadline is not None:
        timeout = min(timeout, deadline - float(monotonic()))
        if timeout <= 0:
            return {"status": "unavailable", "http_status": 0}
    status_code = 0
    payload = None
    try:
        with open_response(endpoint, method="GET", timeout=timeout) as response:
            status_code = int(response.status)
            payload = _decode_response(response, max_response_bytes=MAX_SERVICE_PROBE_RESPONSE_BYTES,
                                       reject_duplicate_keys=True)
    except ServiceActionError:
        return {"status": "unavailable", "http_status": status_code}
    except (OSError, HTTPException):
        return {"status": "unavailable", "http_status": status_code if status_code >= 300 else 0}
    if model := models.get(status_code):
        try:
            return {"status": model.model_validate(payload).status, "http_status": status_code}
        except ValidationError:
            pass
    return {"status": "unavailable", "http_status": status_code}


@contextmanager
def approval_confirmation(guarded):
    try:
        yield
    except ServiceActionError as error:
        if guarded and (error.status_code == 0 or 200 <= error.status_code < 300 or error.status_code >= 500):
            raise ApprovalOutcomeUnconfirmed(error.status_code) from None
        raise


def approval_receipt(payload, run_id, approved, *, guarded, legacy=False):
    try:
        result = validated_response(payload, ResumeReceipt, run_id=run_id, approved=approved)
        if legacy and result.model_fields_set - {"run_id", "status", "approved"}:
            raise ServiceActionError()
        if guarded and result.status not in ("waiting", "completed", "failed", "cancelled", "interrupted"):
            raise ServiceActionError()
    except ServiceActionError:
        raise ServiceActionError(status_code=200 if guarded else 0) from None
    return result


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
    normalized_run_id = run_identifier(run_id)
    guarded = expected_waiting_sequence is not None
    with approval_confirmation(guarded):
        payload = _post_json(
            service_url,
            token_file,
            url_for("run_resume", run_id=normalized_run_id),
            request,
            conflict_message="run is not waiting",
            **({"reject_duplicate_keys": True} if guarded else {}),
        )
        return approval_receipt(payload, normalized_run_id, approved, guarded=guarded, legacy=True).model_dump(exclude_unset=True)


def cancel_run(service_url: str, token_file: Path, run_id: str) -> ContinuationReceipt:
    """Request cooperative cancellation for one published run."""

    normalized_run_id = run_identifier(run_id)
    payload = _post_json(
        service_url,
        token_file,
        url_for("run_cancel", run_id=normalized_run_id),
        {},
        conflict_message="run cannot be cancelled",
    )
    return validated_response(payload, ContinuationReceipt, run_id=normalized_run_id)


post_run_cancel = _as_document(cancel_run)


def read_run_detail(
    service_url: str,
    token_file: Path,
    run_id: str,
    *, detail_version: Optional[str] = None,
) -> run_detail.RunDetail:
    """Fetch one authenticated, redacted operator detail projection."""

    normalized_run_id = run_identifier(run_id)
    path = url_for("run_detail", run_id=normalized_run_id)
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
    detail = _checked_detail(payload, normalized_run_id)
    if detail_version is not None and payload["schema_version"] != "skill2workflow-run-detail-" + detail_version:
        raise ServiceActionError("service returned a different run detail version")
    return detail


fetch_run_detail = _as_document(read_run_detail)


def fetch_run_event_page(service_url: str, token_file: Path, run_id: str, *, limit=25, before_sequence=None, explain_stop=False):
    """Read exactly one bounded event window. Never fall back to a newer tail."""
    from ..run_event_page import MAX_BYTES, SCHEMA, checked_options, validate_event_page

    run_id = run_identifier(run_id)
    checked_options(limit, before_sequence)
    path = url_for("run_detail", run_id=run_id) + f"?event_page={2 if explain_stop else 1}&limit={limit}"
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
    normalized_run_id = run_identifier(run_id)
    sequence = normalize_expected_waiting_sequence(waiting_sequence)
    payload = _get_json(
        service_url, token_file, url_for("run_detail", run_id=normalized_run_id) + f"?approval_outcome={sequence}",
        conflict_message="approval outcome unavailable", reject_duplicate_keys=True,
    )
    schema = payload.get("schema_version")
    if schema == RUN_DETAIL_SCHEMA_VERSION:
        _checked_detail(payload, normalized_run_id)
        return payload
    try:
        outcome = validated_response(payload, run_detail.ApprovalOutcome, run_id=normalized_run_id,
                                     waiting_event_sequence=sequence)
        if outcome.status == "different_decision":
            raise ServiceActionError()
    except ServiceActionError:
        raise ServiceActionError("approval outcome unavailable") from None
    return payload


fetch_run_list = resources.RUNS.document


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

    return resources.RUN_PAGE.document(service_url, token_file, {"max_items": max_items, "cursor": cursor,
                                                                  "status": status, "workflow_id": workflow_id})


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

    return resources.AUDIT_EVENTS.document(service_url, token_file, {"max_items": max_items, "cursor": cursor,
        "workflow_id": workflow_id, "workflow_version": workflow_version, "run_id": run_id, "event_type": event_type})


fetch_recurring_schedule_list = resources.SCHEDULES.document


def read_schedule(service_url: str, token_file: Path, schedule_id: str) -> mutations.ScheduleEditState:
    """Fetch one redacted schedule with the current configuration and progress guards."""
    return resources.SCHEDULE.fetch(service_url, token_file, {"schedule_id": schedule_id})


fetch_recurring_schedule_edit_state = _as_document(read_schedule)


def read_schedule_receipt(
    service_url: str, token_file: Path, operation_id: str,
) -> mutations.ScheduleUpdateReceipt:
    """Look up a committed update without resubmitting its definition."""
    return resources.SCHEDULE_RECEIPT.fetch(service_url, token_file, {"operation_id": operation_id})


fetch_recurring_schedule_update_receipt = _as_document(read_schedule_receipt)


fetch_workflow_artifact_report = resources.ARTIFACTS.document


fetch_workflow_inventory = resources.WORKFLOWS.document


def _exchange(service_url, token_file, operation, body=None, *, reject_duplicate_keys=False, **path_fields):
    contract = OPERATIONS[operation]
    path = url_for(operation, **path_fields)
    options = {
        "max_response_bytes": contract.byte_limit,
        "conflict_message": contract.conflict or contract.label + " unavailable",
        "not_found_message": contract.not_found,
        "reject_duplicate_keys": reject_duplicate_keys or contract.reject_duplicate_keys,
    }
    if contract.request is None:
        return _get_json(service_url, token_file, path, **options)
    return _post_json(service_url, token_file, path, body, max_request_bytes=contract.request_limit, **options)


def explain_workflow(
    service_url: str,
    token_file: Path,
    workflow_id: str,
    version: str,
) -> reviews.WorkflowExplanation:
    """Fetch a bounded, value-free execution explanation for one version."""

    normalized_workflow_id = workflow_identifier(workflow_id, "workflow_id")
    normalized_version = workflow_identifier(version, "version")
    payload = _exchange(service_url, token_file, "workflow_explanation",
                                 workflow_id=normalized_workflow_id, version=normalized_version)
    return _review_response(payload, reviews.WorkflowExplanation, normalized_workflow_id, normalized_version)


fetch_workflow_explanation = _as_document(explain_workflow)


def preflight_workflow(
    service_url: str,
    token_file: Path,
    workflow_id: str,
    version: str,
    *,
    input_value: Optional[Dict[str, object]] = None,
    input_present: bool = False,
    http_mapping_checks: bool = False,
    http_request_checks: bool = False,
) -> reviews.Preflight:
    """Run the authenticated, side-effect-free trigger preflight endpoint."""

    if not isinstance(http_mapping_checks, bool):
        raise ValueError("http_mapping_checks must be a boolean")
    if not isinstance(http_request_checks, bool):
        raise ValueError("http_request_checks must be a boolean")
    if http_mapping_checks and http_request_checks:
        raise ValueError("select only one HTTP preflight profile")
    normalized_workflow_id = workflow_identifier(workflow_id, "workflow_id")
    normalized_version = workflow_identifier(version, "version")
    if input_present and not isinstance(input_value, dict):
        raise ValueError("preflight input must be a JSON object")
    if input_present and len(input_value) > MAX_WORKFLOW_PREFLIGHT_INPUT_KEYS:
        raise ValueError("preflight input has too many properties")
    body = {"input": normalize_preflight_input(input_value)} if input_present else {}
    if http_request_checks:
        body["report_version"] = "0.3.0"
    elif http_mapping_checks:
        body["report_version"] = "0.2.0"
    payload = _exchange(service_url, token_file, "workflow_preflight", body,
                                 workflow_id=normalized_workflow_id, version=normalized_version)
    model = reviews.RequestPreflight if http_request_checks else reviews.MappingPreflight if http_mapping_checks else reviews.Preflight
    return _review_response(payload, model, normalized_workflow_id, normalized_version)


fetch_workflow_preflight = _as_document(preflight_workflow)


fetch_backup_readiness = resources.BACKUP_READINESS.document


def fetch_backup_inventory(
    service_url: str,
    token_file: Path,
    *,
    max_items: int = MAX_REMOTE_BACKUP_INVENTORY_ITEMS,
) -> Dict[str, object]:
    """Fetch a bounded, redacted inventory of configured offline backups."""

    return resources.BACKUPS.document(service_url, token_file, {"max_items": max_items})


def fetch_backup_inventory_page(
    service_url: str,
    token_file: Path,
    *,
    max_items: int = MAX_REMOTE_BACKUP_INVENTORY_PAGE_ITEMS,
    cursor: str = "",
) -> Dict[str, object]:
    """Fetch one cursor-paged, redacted inventory of configured backups."""

    return resources.BACKUP_PAGE.document(service_url, token_file, {"max_items": max_items, "cursor": cursor})


def fetch_retention_readiness(
    service_url: str,
    token_file: Path,
    policy: Dict[str, object],
) -> Dict[str, object]:
    """Fetch a policy-bound, authenticated retention preflight."""

    if not isinstance(policy, dict):
        raise ValueError("retention policy must be a JSON object")
    payload = _exchange(service_url, token_file, "retention_readiness", {"policy": policy})
    return _checked_response(payload, operations.RetentionReadiness)


def fetch_backup_retention_plan(
    service_url: str,
    token_file: Path,
    policy: Dict[str, object],
) -> Dict[str, object]:
    """Fetch a redacted, policy-bound backup expiration plan."""

    if not isinstance(policy, dict):
        raise ValueError("backup retention policy must be a JSON object")
    payload = _exchange(service_url, token_file, "backup_retention_plan", {"policy": policy})
    return _checked_response(payload, operations.BackupRetentionPlan)


fetch_operational_readiness = resources.READINESS.document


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
    path = url_for("workspace_readiness")
    if urlsplit(service_endpoint(service_url, path)).scheme != "http":
        raise ValueError("configured workspace readiness requires a loopback HTTP origin")
    identity = _workspace_directory_identity(state_dir)
    if expected_identity is not None and identity != expected_identity:
        raise ServiceActionError(WORKSPACE_READINESS_MISMATCH, status_code=412)
    challenge = secrets.token_hex(16)
    proof = _workspace_proof_for_identity(identity, challenge)
    request = {"challenge": challenge, "workspace_proof": proof}
    if require_recurring_dispatch_held:
        request["include_recurring_dispatch"] = True
    payload = _post_json(
        service_url, token_file, path, request,
        conflict_message="operational readiness unavailable",
        max_request_bytes=MAX_WORKSPACE_READINESS_REQUEST_BYTES,
        max_response_bytes=MAX_OPERATIONAL_READINESS_RESPONSE_BYTES,
        reject_duplicate_keys=True,
    )
    model = operations.WorkspaceDispatchReadiness if require_recurring_dispatch_held else operations.WorkspaceReadiness
    validated_response(payload, model, challenge=challenge)
    report = payload["operational_readiness"]
    if _workspace_directory_identity(state_dir) != identity:
        raise ServiceActionError(WORKSPACE_READINESS_MISMATCH, status_code=412)
    if require_recurring_dispatch_held and payload["recurring_dispatch"] != "held":
        raise RecurringDispatchEnabled()
    return report


fetch_audit_integrity = resources.AUDIT_INTEGRITY.document


fetch_runtime_info = resources.RUNTIME_INFO.document


def compare_workflows(
    service_url: str,
    token_file: Path,
    workflow_id: str,
    from_version: str,
    to_version: str,
) -> mutations.WorkflowDiff:
    """Fetch a bounded, value-free diff of two published workflow versions."""

    normalized_workflow_id = workflow_identifier(workflow_id, "workflow_id")
    normalized_from = workflow_identifier(from_version, "from_version")
    normalized_to = workflow_identifier(to_version, "to_version")
    payload = _exchange(service_url, token_file, "workflow_diff",
                                 workflow_id=normalized_workflow_id, from_version=normalized_from, to_version=normalized_to)
    report = validated_response(payload, mutations.WorkflowDiff, workflow_id=normalized_workflow_id)
    if report.before.version != normalized_from or report.to.version != normalized_to:
        raise ServiceActionError()
    return report


fetch_workflow_diff = _as_document(compare_workflows)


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
    normalized_workflow_id = workflow_identifier(workflow_id, "workflow_id")
    normalized_version = workflow_identifier(version, "version")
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

    route, conflict, options = "workflow_trigger", "trigger idempotency conflict", {}
    if receipt_only:
        route, conflict = "trigger_receipt", "trigger receipt cannot be confirmed"
        options["not_found_message"] = "trigger receipt not found or lookup unsupported; outcome is not confirmed"
    elif find_run:
        route, conflict = "trigger_run_review", "trigger run evidence cannot be confirmed"
        options = {"not_found_message": "bound run not found or lookup unsupported; outcome is not confirmed",
                   "max_response_bytes": MAX_TRIGGER_RUN_REVIEW_BYTES}
    try:
        payload = _request_json(
            service_url,
            token_file,
            url_for(route, workflow_id=normalized_workflow_id, version=normalized_version),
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
        trigger_receipt(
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


def publish_workflow(
    service_url: str,
    token_file: Path,
    workflow: Dict[str, object],
    *,
    expected_candidate_checksum: Optional[str] = None,
) -> mutations.PublishedRevision:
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
        payload = _exchange(service_url, token_file, "workflow_release", body)
    except ServiceActionError as error:
        if expected_candidate_checksum is not None and error.status_code == 412:
            raise ServiceActionError(WORKFLOW_CANDIDATE_MISMATCH, status_code=412) from None
        raise
    try:
        return validated_response(payload, mutations.PublishedRevision, workflow_id=workflow_id, version=version, checksum=checksum)
    except ServiceActionError:
        raise ServiceActionError("workflow publication outcome unconfirmed; review the target before retrying") from None


post_workflow_release = _as_document(publish_workflow)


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
    if http_request_checks:
        body["report_version"] = "0.2.0"
        if input_present:
            if not isinstance(input_value, dict) or len(input_value) > MAX_WORKFLOW_PREFLIGHT_INPUT_KEYS:
                raise ValueError("preflight input must be a bounded JSON object")
            body["input"] = normalize_preflight_input(input_value)
        checksum = publication_candidate_checksum(workflow)
    payload = _exchange(service_url, token_file, "workflow_release_preflight", body,
                                 reject_duplicate_keys=http_request_checks)
    if http_request_checks:
        projection = validated_response(payload, reviews.ReleaseRequestPreflight, candidate_checksum=checksum)
        if (projection.preflight.workflow.id, projection.preflight.workflow.version) != (workflow_id, version):
            raise ServiceActionError()
        report = payload["preflight"]
        try:
            matches = release_preflight_matches_input(
                workflow, body.get("input"), input_present=input_present, report=report, mapping_hints=mapping_hints,
            )
        except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
            matches = False
        if not matches:
            raise ServiceActionError("release preflight findings do not match the submitted draft and input")
        return payload
    _review_response(payload, reviews.ReleasePreflight, workflow_id, version)
    return payload


def review_publication(
    service_url: str,
    token_file: Path,
    workflow: Dict[str, object],
) -> reviews.ReleaseTargetReview:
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
    payload = _exchange(service_url, token_file, "workflow_release_target_review", {"workflow": workflow})
    return _review_response(payload, reviews.ReleaseTargetReview, workflow_id, version, candidate_checksum=checksum)


post_workflow_release_target_review = _as_document(review_publication)


def promote_workflow(
    service_url: str,
    token_file: Path,
    workflow_id: str,
    version: str,
    *,
    alias: str = "production",
    expected_current_version: str = "",
) -> mutations.WorkflowPromotion:
    """Promote one immutable workflow version through the service boundary."""

    normalized_workflow_id = workflow_identifier(workflow_id, "workflow_id")
    normalized_version = workflow_identifier(version, "version")
    normalized_alias = _validate_workflow_alias(alias)
    if not isinstance(expected_current_version, str):
        raise ValueError("expected_current_version must be a string")
    normalized_expected = (
        ""
        if not expected_current_version
        else workflow_identifier(expected_current_version, "expected_current_version")
    )
    body = {"workflow_id": normalized_workflow_id, "version": normalized_version,
            "alias": normalized_alias, "expected_current_version": normalized_expected}
    payload = _exchange(service_url, token_file, "workflow_promotion", body)
    return validated_response(payload, mutations.WorkflowPromotion, workflow_id=normalized_workflow_id,
                              version=normalized_version, alias=normalized_alias)


post_workflow_promotion = _as_document(promote_workflow)


def deprecate_workflow(
    service_url: str,
    token_file: Path,
    workflow_id: str,
    version: str,
    *,
    expected_checksum: str = "",
    expected_aliases: Optional[List[str]] = None,
) -> mutations.WorkflowDeprecation:
    """Deprecate one published version, optionally guarded by inventory CAS."""

    normalized_workflow_id = workflow_identifier(workflow_id, "workflow_id")
    normalized_version = workflow_identifier(version, "version")
    checksum, aliases = _normalize_deprecation_precondition(expected_checksum, expected_aliases)
    body_payload = {"workflow_id": normalized_workflow_id, "version": normalized_version}
    if aliases is not None:
        body_payload.update(expected_checksum=checksum, expected_aliases=aliases)
    payload = _exchange(service_url, token_file, "workflow_deprecation", body_payload)
    matches = {"checksum": checksum} if checksum else {}
    return validated_response(payload, mutations.WorkflowDeprecation, workflow_id=normalized_workflow_id,
                              version=normalized_version, **matches)


post_workflow_deprecation = _as_document(deprecate_workflow)


def set_schedule_enabled(
    service_url: str,
    token_file: Path,
    schedule_id: str,
    enabled: bool,
    *,
    expected_next_run_at: Optional[str] = None,
    expected_revision: Optional[str] = None,
    operation_id: Optional[str] = None,
) -> mutations.ScheduleAction:
    """Enable or disable one recurring schedule through the service boundary.

    The legacy empty-object request remains supported.  Supplying the last
    observed ``next_run_at`` adds a compare-and-swap guard for operators that
    need stale-inventory protection.
    """

    if not isinstance(enabled, bool):
        raise ValueError("enabled must be a boolean")
    normalized_schedule_id = schedule_identifier(schedule_id)
    action = "enable" if enabled else "disable"
    body_payload = _schedule_edit_fields(expected_revision, expected_next_run_at, operation_id)
    with _schedule_edit_confirmation(operation_id):
        payload = _post_json(
            service_url,
            token_file,
            url_for("recurring_schedule_" + action, schedule_id=normalized_schedule_id),
            body_payload,
            conflict_message=_schedule_edit_conflict("recurring schedule action precondition failed", operation_id),
            not_found_message="recurring schedule not found",
            **({"reject_duplicate_keys": True} if operation_id is not None else {}),
        )
        return validated_response(payload, mutations.ScheduleAction, schedule_id=normalized_schedule_id, enabled=enabled)


post_recurring_schedule_state = _as_document(set_schedule_enabled)


def create_schedule(
    service_url: str,
    token_file: Path,
    definition: Dict[str, object],
) -> mutations.ScheduleCreate:
    """Create or replay one recurring schedule through the service boundary."""

    if not isinstance(definition, dict):
        raise ValueError("recurring schedule definition must be an object")
    normalized = normalize_recurring_schedule_definition(definition)
    payload = _post_json(
        service_url,
        token_file,
        url_for("recurring_schedule_create"),
        {"schedule": definition},
        conflict_message="recurring schedule already exists",
        max_request_bytes=MAX_RECURRING_SCHEDULE_CREATE_REQUEST_BYTES,
        max_response_bytes=MAX_RECURRING_SCHEDULE_CREATE_RESPONSE_BYTES,
    )
    return _checked_schedule_definition(payload, mutations.ScheduleCreate, normalized)


post_recurring_schedule_create = _as_document(create_schedule)


def update_schedule(
    service_url: str,
    token_file: Path,
    schedule_id: str,
    definition: Dict[str, object],
    *,
    expected_next_run_at: str,
    expected_revision: Optional[str] = None,
    operation_id: Optional[str] = None,
) -> mutations.ScheduleUpdate:
    """Update one recurring schedule while preserving dispatch progress."""

    normalized_schedule_id = schedule_identifier(schedule_id)
    if not isinstance(definition, dict):
        raise ValueError("recurring schedule definition must be an object")
    _schedule_timestamp(expected_next_run_at)
    normalized = normalize_recurring_schedule_definition(definition)
    raw_schedule = definition.get("schedule")
    if not isinstance(raw_schedule, dict) or "enabled" not in raw_schedule:
        raise ValueError("recurring schedule update requires schedule.enabled")
    if normalized["schedule"]["id"] != normalized_schedule_id:
        raise ValueError("recurring schedule definition id does not match schedule_id")
    fields = {"schedule": definition, **_schedule_edit_fields(expected_revision, expected_next_run_at, operation_id)}
    with _schedule_edit_confirmation(operation_id):
        payload = _send_schedule_edit(service_url, token_file, normalized_schedule_id, "update", fields,
                                      conflict="recurring schedule update precondition failed")
        return _checked_schedule_definition(payload, mutations.ScheduleUpdate, normalized)


put_recurring_schedule_update = _as_document(update_schedule)


def patch_schedule(
    service_url: str,
    token_file: Path,
    schedule_id: str,
    patch: Dict[str, object],
    *,
    expected_next_run_at: str,
    expected_revision: Optional[str] = None,
    operation_id: Optional[str] = None,
) -> mutations.SchedulePatch:
    """Patch schedule fields or repair a key prefix without reading trigger input."""

    normalized_schedule_id = schedule_identifier(schedule_id)
    if not isinstance(patch, dict) or not patch:
        raise ValueError("recurring schedule patch must contain at least one field")
    repair = "repair_key_prefix" in patch
    if repair:
        if set(patch) != {"repair_key_prefix"}:
            raise ValueError("repair_key_prefix must be the only patch field")
        validate_recurring_key_prefix(patch["repair_key_prefix"])
    elif set(patch) - SCHEDULE_PATCH_FIELDS:
        raise ValueError("recurring schedule patch contains unsupported fields")
    _schedule_timestamp(expected_next_run_at)
    body_fields = dict(patch) if repair else {"schedule": patch}
    body_fields.update(_schedule_edit_fields(expected_revision, expected_next_run_at, operation_id))
    conflict = ("recurring schedule key repair refused; refresh schedule evidence before retrying"
                if repair else "recurring schedule patch precondition failed")
    with _schedule_edit_confirmation(operation_id):
        payload = _send_schedule_edit(service_url, token_file, normalized_schedule_id, "patch", body_fields, conflict=conflict)
        return validated_response(payload, mutations.SchedulePatch, schedule_id=normalized_schedule_id)


patch_recurring_schedule = _as_document(patch_schedule)


def delete_schedule(
    service_url: str,
    token_file: Path,
    schedule_id: str,
    *,
    expected_next_run_at: str,
    expected_revision: Optional[str] = None,
) -> mutations.ScheduleDelete:
    """Retire one disabled recurring schedule through the service boundary."""

    normalized_schedule_id = schedule_identifier(schedule_id)
    _schedule_timestamp(expected_next_run_at)
    fields = {"confirm": True, **_schedule_edit_fields(expected_revision, expected_next_run_at, None)}
    payload = _send_schedule_edit(service_url, token_file, normalized_schedule_id, "delete", fields,
                                  conflict="recurring schedule deletion conflict")
    return validated_response(payload, mutations.ScheduleDelete, schedule_id=normalized_schedule_id)


delete_recurring_schedule = _as_document(delete_schedule)


_SCHEDULE_EDIT_LIMITS = {
    "update": (MAX_RECURRING_SCHEDULE_UPDATE_REQUEST_BYTES, MAX_RECURRING_SCHEDULE_UPDATE_RESPONSE_BYTES),
    "patch": (MAX_RECURRING_SCHEDULE_PATCH_REQUEST_BYTES, MAX_RECURRING_SCHEDULE_PATCH_RESPONSE_BYTES),
    "delete": (MAX_RECURRING_SCHEDULE_DELETE_REQUEST_BYTES, MAX_RECURRING_SCHEDULE_DELETE_RESPONSE_BYTES),
}


def _send_schedule_edit(service_url, token_file, schedule_id, action, fields, *, conflict):
    request_limit, response_limit = _SCHEDULE_EDIT_LIMITS[action]
    operation = "recurring_schedule_" + action
    return _request_json(
        service_url, token_file, url_for(operation, schedule_id=schedule_id), method=ENDPOINTS[operation].method,
        body=_encode_request_body(fields, request_limit), max_response_bytes=response_limit,
        conflict_message=_schedule_edit_conflict(conflict, fields.get("operation_id")),
        not_found_message="recurring schedule not found",
        reject_duplicate_keys="operation_id" in fields or "repair_key_prefix" in fields,
    )


def _schedule_timestamp(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 64 or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("expected_next_run_at must be a non-empty timestamp")
    return value


def _schedule_edit_fields(
    expected_revision: Optional[str], expected_next_run_at: Optional[str], operation_id: Optional[str],
) -> Dict[str, str]:
    fields = {}
    if expected_next_run_at is not None:
        fields["expected_next_run_at"] = _schedule_timestamp(expected_next_run_at)
    if expected_revision is not None:
        validate_recurring_schedule_revision(expected_revision)
        fields["expected_revision"] = expected_revision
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

    if schedule_id:
        return resources.SCHEDULE_DISPATCHES.document(service_url, token_file, {"schedule_id": schedule_id})
    return resources.DISPATCHES.document(service_url, token_file)


def fetch_recurring_schedule_dispatch_page(
    service_url: str,
    token_file: Path,
    *,
    schedule_id: str = "",
    max_items: int = MAX_RECURRING_SCHEDULE_DISPATCH_PAGE_ITEMS,
    cursor: str = "",
) -> Dict[str, object]:
    """Fetch one cursor-paged recurring dispatch evidence window."""

    options = {"max_items": max_items, "cursor": cursor}
    if schedule_id:
        return resources.SCHEDULE_DISPATCH_PAGE.document(service_url, token_file, {**options, "schedule_id": schedule_id})
    return resources.DISPATCH_PAGE.document(service_url, token_file, options)


def post_recurring_schedule_dispatch_review(
    service_url: str,
    token_file: Path,
    dispatch_id: str,
    *,
    expected_completed_at: str,
    outcome: str,
) -> Dict[str, object]:
    """Persist one explicit review of an uncertain recurring dispatch."""

    normalized_dispatch_id = schedule_identifier(dispatch_id, "dispatch_id")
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
    body = _encode_request_body({
            "expected_completed_at": expected_completed_at,
            "outcome": outcome,
        }, MAX_RECURRING_SCHEDULE_DISPATCH_REVIEW_REQUEST_BYTES)
    payload = _request_json(
        service_url,
        token_file,
        url_for("record_dispatch_review", dispatch_id=normalized_dispatch_id),
        method="POST",
        body=body,
        conflict_message="recurring dispatch review conflict",
        not_found_message="recurring dispatch review not found",
        max_response_bytes=MAX_RECURRING_SCHEDULE_DISPATCH_REVIEW_RESPONSE_BYTES,
    )
    _checked_response(payload, mutations.DispatchReview, dispatch_id=normalized_dispatch_id,
                      expected_completed_at=expected_completed_at, outcome=outcome)
    return payload


def fetch_recurring_schedule_dispatch_review(
    service_url: str,
    token_file: Path,
    dispatch_id: str,
) -> Dict[str, object]:
    """Fetch one persisted uncertain-dispatch review."""

    return resources.DISPATCH_REVIEW.document(service_url, token_file, {"dispatch_id": dispatch_id})


def fetch_recurring_dispatch_run_review(service_url: str, token_file: Path, dispatch_id: str) -> Dict[str, object]:
    """Find a recurring dispatch's bound run without submitting anything."""
    return resources.DISPATCH_RUN.document(service_url, token_file, {"dispatch_id": dispatch_id})


fetch_support_bundle = resources.SUPPORT.document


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
    normalized_run_id = run_identifier(run_id) if run_id else ""
    path = url_for("audit_consistency", run_id=normalized_run_id) if normalized_run_id else url_for("all_audit_consistency")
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
    return _checked_response(payload, audit.RunAuditSummary if summary_only else audit.RunAuditReport)


def fetch_run_audit_page(
    service_url: str, token_file: Path, *, max_items: int = MAX_RUN_AUDIT_PAGE_ITEMS, cursor: str = "",
) -> Dict[str, object]:
    """Fetch one bounded page ordered by immutable run ID."""
    after_run_id = run_audit_page_position(max_items, cursor)
    params = {"page": "1", "max_items": str(max_items)}
    if cursor:
        params["cursor"] = cursor
    payload = _get_json(
        service_url, token_file, url_for("all_audit_consistency") + "?" + urlencode(params),
        conflict_message="audit consistency unavailable", max_response_bytes=MAX_RUN_AUDIT_PAGE_RESPONSE_BYTES,
        reject_duplicate_keys=True,
    )
    _checked_response(payload, audit.RunAuditPage)
    if payload["window"]["max_items"] != max_items or (payload["runs"] and payload["runs"][0]["run_id"] <= after_run_id):
        raise ServiceActionError()
    return payload


def scan_run_audit(
    service_url: str, token_file: Path, *, max_items: int = MAX_RUN_AUDIT_PAGE_ITEMS,
    max_pages: int = DEFAULT_RUN_AUDIT_SCAN_PAGES, cursor: str = "",
) -> Dict[str, object]:
    """Compare a bounded run range using only validated read-only pages."""
    service_endpoint(service_url, url_for("all_audit_consistency"))
    return scan_run_audit_pages(
        lambda **options: fetch_run_audit_page(service_url, token_file, **options),
        max_items=max_items, max_pages=max_pages, cursor=cursor,
    )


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
    accepted_statuses=(200,),
    timeout: float = 5,
) -> Dict[str, object]:
    endpoint = service_endpoint(service_url, path)
    token = read_service_bearer_token(token_file)
    try:
        with open_response(endpoint, method=method, timeout=timeout, body=body, token=token) as response:
            status = int(response.status)
            if status not in accepted_statuses:
                raise ServiceActionError(_error_message(status, conflict_message, not_found_message), status_code=status)
            return _decode_response(response, max_response_bytes=max_response_bytes, reject_duplicate_keys=reject_duplicate_keys)
    except ServiceActionError:
        raise
    except (OSError, urllib.error.URLError, TimeoutError, HTTPException):
        raise ServiceActionError() from None


def _checked_detail(payload: Dict[str, object], run_id: str) -> run_detail.RunDetail:
    model = run_detail.ExecutionDetail if payload.get("schema_version") == RUN_DETAIL_SCHEMA_VERSION else run_detail.RunDetail
    detail = validated_response(payload, model)
    if detail.run.run_id != run_id:
        raise ServiceActionError()
    return detail


def _review_response(payload, model, workflow_id, version, **identity):
    result = validated_response(payload, model, **identity)
    workflow = result.workflow
    if (workflow.id, workflow.version) != (workflow_id, version) or getattr(workflow, "status", None) == "draft":
        raise ServiceActionError()
    return result


def _checked_schedule_definition(payload, model, definition):
    schedule = definition["schedule"]
    result = validated_response(payload, model, schedule_id=schedule["id"], workflow_id=schedule["workflow_id"],
                      workflow_version=schedule["version"], starts_at=schedule["starts_at"],
                      missed_run_policy=schedule["missed_run_policy"], interval_seconds=schedule.get("interval_seconds", 0))
    if calendar_fields(payload) != calendar_fields(schedule):
        raise ServiceActionError()
    if payload.get("created") and any(payload[k] != schedule[k] for k in ("status", "enabled", "next_run_at")):
        raise ServiceActionError()
    return result


def _workflow_document_identity(workflow: Dict[str, object]) -> tuple[str, str]:
    metadata = workflow.get("workflow")
    if not isinstance(metadata, dict):
        raise ValueError("workflow.workflow must be a JSON object")
    workflow_id = metadata.get("id")
    version = metadata.get("version")
    if not isinstance(workflow_id, str) or not isinstance(version, str):
        raise ValueError("workflow identity must be present")
    return (
        workflow_identifier(workflow_id, "workflow_id"),
        workflow_identifier(version, "version"),
    )


def trigger_receipt(
    payload: Dict[str, object],
    *,
    workflow_id: str,
    source: str,
    idempotency_key: str,
    input_keys,
) -> TriggerReceipt:
    """Validate a trigger receipt against its request before returning the run identifier."""
    result = validated_response(payload, TriggerReceipt, workflow_id=workflow_id, source=source,
                                idempotency_key=idempotency_key, input_keys=list(input_keys))
    if not result.workflow_version:
        raise ServiceActionError()
    try:
        run_identifier(result.run_id)
    except ValueError:
        raise ServiceActionError() from None
    return result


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
