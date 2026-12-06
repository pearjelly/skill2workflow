"""Read-only control-plane snapshot helpers for local operator UIs."""

from __future__ import annotations

import re
import json
import sqlite3
from contextlib import closing, ExitStack
from datetime import datetime
from itertools import pairwise
from pathlib import Path

from typing import Dict, List, Optional

from ._cursors import decode_cursor, encode_cursor
from .scheduler import calendar_fields
from .persistence.windows import status_inventory
from ._visit_limit import recorded_visit_limit
from .control_plane import (
    LocalControlPlane,
    WORKFLOW_ARTIFACT_REPORT_SCHEMA_VERSION,
)
from .storage import SqliteControlStore, SqliteRunStore, _OVERLAY_DEFAULTS


SNAPSHOT_SCHEMA_VERSION = "skill2workflow-control-snapshot-0.1.0"
RUN_DETAIL_SCHEMA_VERSION = "skill2workflow-run-detail-0.2.0"
RUN_LIST_SCHEMA_VERSION = "skill2workflow-run-list-0.1.0"
RUN_PAGE_SCHEMA_VERSION = "skill2workflow-run-list-0.2.0"
AUDIT_EVENT_LIST_SCHEMA_VERSION = "skill2workflow-audit-event-list-0.1.0"
SUPPORT_BUNDLE_SCHEMA_VERSION = "skill2workflow-support-bundle-0.1.0"
WORKFLOW_INVENTORY_SCHEMA_VERSION = "skill2workflow-workflow-inventory-0.1.0"
RECURRING_SCHEDULE_LIST_SCHEMA_VERSION = "skill2workflow-recurring-schedule-list-0.1.0"
RECURRING_SCHEDULE_ACTION_SCHEMA_VERSION = "skill2workflow-recurring-schedule-action-0.1.0"
RECURRING_SCHEDULE_CREATE_SCHEMA_VERSION = "skill2workflow-recurring-schedule-create-0.1.0"
RECURRING_SCHEDULE_UPDATE_SCHEMA_VERSION = "skill2workflow-recurring-schedule-update-0.1.0"
RECURRING_SCHEDULE_PATCH_SCHEMA_VERSION = "skill2workflow-recurring-schedule-patch-0.1.0"
RECURRING_SCHEDULE_DELETE_SCHEMA_VERSION = "skill2workflow-recurring-schedule-delete-0.1.0"
RECURRING_SCHEDULE_DISPATCH_LIST_SCHEMA_VERSION = "skill2workflow-recurring-schedule-dispatch-list-0.1.0"
RECURRING_SCHEDULE_DISPATCH_PAGE_SCHEMA_VERSION = "skill2workflow-recurring-schedule-dispatch-page-0.1.0"
RECURRING_SCHEDULE_DISPATCH_REVIEW_SCHEMA_VERSION = "skill2workflow-recurring-schedule-dispatch-review-0.1.0"
MAX_RECENT_EVENTS = 5
MAX_LIVE_SNAPSHOT_BYTES = 1024 * 1024
MAX_OFFLINE_SNAPSHOT_ITEMS = 1000
MAX_RUN_DETAIL_EVENTS = 50
MAX_RUN_DETAIL_TEXT_CHARS = 256
MAX_LOCAL_RUN_REVIEW_BYTES = 64 * 1024
MAX_LOCAL_RUN_PAGE_BYTES = 64 * 1024
MAX_RUN_LIST_ITEMS = 100
MAX_RUN_PAGE_ITEMS = 100
MAX_AUDIT_EVENT_LIST_ITEMS = 100
MAX_RECURRING_SCHEDULE_LIST_ITEMS = 100
MAX_RECURRING_SCHEDULE_DISPATCH_LIST_ITEMS = 100
MAX_RECURRING_SCHEDULE_DISPATCH_PAGE_ITEMS = 100
MAX_RECURRING_SCHEDULE_DISPATCH_REVIEW_RESPONSE_BYTES = 16 * 1024
MAX_RECURRING_SCHEDULE_CREATE_RESPONSE_BYTES = 16 * 1024
MAX_RECURRING_SCHEDULE_UPDATE_RESPONSE_BYTES = 16 * 1024
MAX_RECURRING_SCHEDULE_PATCH_RESPONSE_BYTES = 16 * 1024
MAX_RECURRING_SCHEDULE_DELETE_RESPONSE_BYTES = 16 * 1024
MAX_SUPPORT_BUNDLE_BYTES = 128 * 1024
MAX_REMOTE_WORKFLOW_ARTIFACT_REPORT_ISSUES = 64
MAX_WORKFLOW_INVENTORY_ITEMS = 100


def build_recurring_schedule_dispatch_review_response(
    review: Dict[str, object],
    *,
    changed: bool = False,
) -> Dict[str, object]:
    """Project one bounded operator review without raw dispatch metadata."""

    if not isinstance(review, dict):
        raise ValueError("recurring dispatch review must be an object")
    from pydantic import ValidationError
    from .domain.mutations import DispatchReview

    if "schema_version" in review:
        raise ValueError("recurring dispatch review contains unknown fields")
    if "changed" in review and type(review["changed"]) is not bool:
        raise ValueError("recurring dispatch review change state must be boolean")
    try:
        return DispatchReview.model_validate({
            **review, "schema_version": RECURRING_SCHEDULE_DISPATCH_REVIEW_SCHEMA_VERSION, "changed": changed,
        }).model_dump()
    except ValidationError:
        raise ValueError("recurring dispatch review is invalid") from None


def _schedule_mutation(definition, schema, action, flag, value):
    if not isinstance(definition, dict) or not isinstance(definition.get("schedule"), dict):
        raise ValueError("recurring schedule definition must be normalized")
    if not isinstance(value, bool):
        raise ValueError(f"recurring schedule {action} state must be boolean")
    schedule = definition["schedule"]
    return {
        "schema_version": schema,
        "schedule_id": str(schedule.get("id", "")),
        "workflow_id": str(schedule.get("workflow_id", "")),
        "workflow_version": str(schedule.get("version", "")),
        "status": str(schedule.get("status", "")),
        "enabled": bool(schedule.get("enabled", False)),
        "starts_at": str(schedule.get("starts_at", "")),
        "next_run_at": str(schedule.get("next_run_at", "")),
        "interval_seconds": int(schedule.get("interval_seconds", 0)),
        **calendar_fields(schedule),
        "missed_run_policy": str(schedule.get("missed_run_policy", "")),
        flag: value,
    }


def build_recurring_schedule_create_response(definition, *, created):
    return _schedule_mutation(definition, RECURRING_SCHEDULE_CREATE_SCHEMA_VERSION, "creation", "created", created)


def build_recurring_schedule_update_response(definition, *, changed):
    return _schedule_mutation(definition, RECURRING_SCHEDULE_UPDATE_SCHEMA_VERSION, "update", "changed", changed)


def build_recurring_schedule_patch_response(definition, *, changed):
    return _schedule_mutation(definition, RECURRING_SCHEDULE_PATCH_SCHEMA_VERSION, "patch", "changed", changed)


def build_recurring_schedule_delete_response(
    schedule_id: str,
    *,
    deleted: bool,
) -> Dict[str, object]:
    """Project one schedule retirement without returning definition data."""

    normalized_id = str(schedule_id)
    if not normalized_id:
        raise ValueError("recurring schedule id must be non-empty")
    if not isinstance(deleted, bool):
        raise ValueError("recurring schedule deletion state must be boolean")
    return {
        "schema_version": RECURRING_SCHEDULE_DELETE_SCHEMA_VERSION,
        "schedule_id": normalized_id,
        "deleted": deleted,
    }


def build_control_snapshot(
    state_dir: Path,
    storage: str = "sqlite",
    connector_runtime=None,
    max_items: Optional[int] = None,
) -> Dict[str, object]:
    """Build a read-only control-plane snapshot from existing local state."""
    with closing(LocalControlPlane(Path(state_dir), storage=storage, connector_runtime=connector_runtime)) as control:
        return build_control_snapshot_from_control(control, max_items=max_items)


def build_control_snapshot_from_control(
    control: LocalControlPlane,
    max_items: Optional[int] = None,
) -> Dict[str, object]:
    """Build a snapshot from an existing control plane with an optional tail window."""

    if max_items is not None and (
        isinstance(max_items, bool)
        or not isinstance(max_items, int)
        or max_items <= 0
        or max_items > MAX_OFFLINE_SNAPSHOT_ITEMS
    ):
        raise ValueError("max_items must be an integer from 1 through 1000")

    with ExitStack() as reading:
        connection = None
        if control._unified:
            connection = reading.enter_context(control.store._snapshot())
            reading.enter_context(control.store.join_checkpoint(connection))
        if max_items is not None:
            control_window = control.store.snapshot_window(max_items)
            workflows = control_window["workflows"]
            audit_events = control_window["audit_events"]
            workflow_total = int(control_window["workflow_total"])
            audit_total = int(control_window["audit_total"])
            workflow_status_counts = control_window["workflow_status_counts"]
        else:
            workflows = control.list_workflows()
            audit_events = control.list_audit_events()
            workflow_total = len(workflows)
            audit_total = len(audit_events)
            workflow_status_counts = _status_counts(workflows)
        window = control.executor.store.snapshot_runs(max_items, connection=connection)
        all_connectors = control.list_connectors()
        all_version_comparisons = _version_comparisons(control, workflows)

    runs = window["items"]
    run_total = window["total"]
    run_status_counts = window["status_counts"]
    overlays_by_run = {run["run_id"]: run["node_overlays"] for run in runs}
    for event in audit_events:
        overlays = overlays_by_run.get(event.get("run_id"))
        if overlays:
            overlay = overlays.get(str(event.get("node_id", "")))
            if overlay is not None:
                overlay["audit_event_count"] += 1

    connectors = _tail(all_connectors, max_items)
    version_comparisons = _tail(all_version_comparisons, max_items)

    snapshot = {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "summary": {
            "workflow_count": workflow_total,
            "run_count": run_total,
            "audit_event_count": audit_total,
            "connector_count": len(all_connectors),
            "status_counts": workflow_status_counts,
            "run_status_counts": run_status_counts,
        },
        "workflows": workflows,
        "runs": runs,
        "audit_events": audit_events,
        "connectors": connectors,
        "version_comparisons": version_comparisons,
        "operator_insights": _operator_insights(runs, audit_events, version_comparisons),
    }
    if max_items is not None:
        snapshot["window"] = {
            "max_items": max_items,
            "workflows": _window(workflow_total, len(workflows)),
            "runs": _window(run_total, len(runs)),
            "audit_events": _window(audit_total, len(audit_events)),
            "connectors": _window(len(all_connectors), len(connectors)),
            "version_comparisons": _window(
                len(all_version_comparisons), len(version_comparisons)
            ),
        }
    return snapshot


def build_run_detail(
    state_dir: Path,
    run_id: str,
    storage: str = "sqlite",
    max_events: int = MAX_RUN_DETAIL_EVENTS,
) -> Dict[str, object]:
    """Build one bounded, operator-safe detail view without exposing run state."""

    with closing(LocalControlPlane(Path(state_dir), storage=storage)) as control:
        return build_run_detail_from_control(control, run_id, max_events=max_events)


class _LocalRunReview:
    """Only the two existing read methods needed by the fixed detail projector."""

    def __init__(self, state_dir: Path):
        self.executor = SqliteRunStore(state_dir, read_only=True)
        self._audit = SqliteControlStore(state_dir, read_only=True)

    def list_audit_events(self, *, run_id: str, limit: int):
        return self._audit.list_audit_events(run_id=run_id, limit=limit)


def build_local_run_review(
    state_dir: Path, run_id: str, *, storage: str = "sqlite"
) -> Dict[str, object]:
    """Read existing SQLite compact evidence without runtime initialization."""

    if storage != "sqlite":
        raise ValueError("redacted local run review requires sqlite storage")
    try:
        reader = _LocalRunReview(Path(state_dir))
    except (OSError, ValueError, sqlite3.Error):
        raise ValueError("local run review unavailable") from None
    try:
        report = build_run_detail_from_control(reader, run_id)
        # Match the CLI's pretty-printed UTF-8 output, including its newline.
        encoded = (json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if len(encoded) > MAX_LOCAL_RUN_REVIEW_BYTES:
            raise ValueError("local run review unavailable")
        return report
    except FileNotFoundError:
        raise FileNotFoundError("run not found") from None
    except (OSError, ValueError, TypeError, sqlite3.Error):
        raise ValueError("local run review unavailable") from None


def build_run_list(
    state_dir: Path,
    storage: str = "sqlite",
    max_items: int = MAX_RUN_LIST_ITEMS,
) -> Dict[str, object]:
    """Build a bounded, operator-safe list of recent run summaries."""

    with closing(LocalControlPlane(Path(state_dir), storage=storage)) as control:
        return build_run_list_from_control(control, max_items=max_items)


def build_run_list_from_control(
    control: LocalControlPlane,
    max_items: int = MAX_RUN_LIST_ITEMS,
) -> Dict[str, object]:
    """Project recent runs without loading workflow, context, or result payloads."""

    _validate_limit(max_items, MAX_RUN_LIST_ITEMS, "max_items")
    window = control.executor.snapshot_window(max_items)
    total = int(window["total"])
    selected = window["items"]
    status_counts = _fixed_run_status_counts(window.get("status_counts", {}))
    runs = [_safe_run_summary(run) for run in selected if isinstance(run, dict)]
    return {
        "schema_version": RUN_LIST_SCHEMA_VERSION,
        "summary": {
            "total": total,
            "status_counts": status_counts,
        },
        "runs": runs,
        "window": {"max_items": max_items, **_window(total, len(runs))},
    }


def build_run_page_from_control(
    control: LocalControlPlane,
    *,
    max_items: int = MAX_RUN_PAGE_ITEMS,
    cursor: str = "",
    status: str = "",
    workflow_id: str = "",
) -> Dict[str, object]:
    """Build a filtered, cursor-paged redacted run projection for SQLite service use."""

    return _build_run_page(getattr(control.executor, "run_page", None),
                           max_items=max_items, cursor=cursor, status=status, workflow_id=workflow_id)


def build_local_run_page(
    state_dir: Path,
    *,
    max_items: int = MAX_RUN_PAGE_ITEMS,
    cursor: str = "",
    status: str = "",
    workflow_id: str = "",
) -> Dict[str, object]:
    """Discover runs using only an existing SQLite run database in read-only mode."""

    def read_page(limit, **filters):
        return SqliteRunStore(Path(state_dir), read_only=True).run_page(limit, **filters)

    try:
        report = _build_run_page(read_page, max_items=max_items, cursor=cursor,
                                 status=status, workflow_id=workflow_id)
        encoded = (json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if len(encoded) > MAX_LOCAL_RUN_PAGE_BYTES:
            raise ValueError("local run page exceeds output limit")
        return report
    except (OSError, ValueError, TypeError, sqlite3.Error):
        raise ValueError("local run page unavailable") from None


def _build_run_page(read_page, *, max_items, cursor, status, workflow_id) -> Dict[str, object]:
    _validate_limit(max_items, MAX_RUN_PAGE_ITEMS, "max_items")
    normalized_status = str(status or "")
    if normalized_status and normalized_status not in _RUN_STATUS_VALUES[:-1]:
        raise ValueError("run page status is invalid")
    normalized_workflow_id = str(workflow_id or "")
    if len(normalized_workflow_id) > 128:
        raise ValueError("run page workflow_id is too long")
    before_updated_at, before_run_id = _decode_run_page_cursor(cursor)
    if read_page is None:
        raise ValueError("run pages require sqlite storage")
    page = read_page(
        max_items,
        before_updated_at=before_updated_at,
        before_run_id=before_run_id,
        status=normalized_status,
        workflow_id=normalized_workflow_id,
    )
    runs = [
        _safe_run_summary(run)
        for run in page.get("items", [])
        if isinstance(run, dict)
    ]
    next_cursor = None
    if page.get("has_more") and isinstance(page.get("next_cursor"), dict):
        next_cursor = _encode_run_page_cursor(page["next_cursor"])
    total = int(page.get("total", 0))
    return {
        "schema_version": RUN_PAGE_SCHEMA_VERSION,
        "summary": {
            "total": total,
            "status_counts": _fixed_run_status_counts(page.get("status_counts", {})),
        },
        "filters": {
            "status": normalized_status,
            "workflow_id": normalized_workflow_id,
        },
        "runs": runs,
        "window": {
            "max_items": max_items,
            "total": total,
            "returned": len(runs),
            "has_more": bool(page.get("has_more")),
            "next_cursor": next_cursor,
        },
    }


def build_recurring_schedule_list_from_store(
    schedule_store,
    max_items: int = MAX_RECURRING_SCHEDULE_LIST_ITEMS,
) -> Dict[str, object]:
    """Project recurring schedule definitions without exposing trigger input."""

    _validate_limit(max_items, MAX_RECURRING_SCHEDULE_LIST_ITEMS, "max_items")
    bounded = schedule_store.list_compact_bounded(max_items)
    total = int(bounded["total"])
    status_counts = {"active": 0, "disabled": 0, "other": 0}
    for status, count in bounded["status_counts"].items():
        status_counts[status if status in status_counts else "other"] += int(count)
    projected = []
    for schedule in bounded["items"]:
        if not isinstance(schedule, dict):
            continue
        status = _safe_string(schedule.get("status"))
        projected.append({
            **{field: _safe_string(schedule.get(field)) for field in (
                "schedule_id", "workflow_id", "workflow_version", "starts_at",
                "next_run_at", "missed_run_policy", "last_scheduled_for",
                "last_run_id", "last_trigger_id",
            )},
            "status": status if status in status_counts else "other",
            "enabled": bool(schedule.get("enabled")),
            "interval_seconds": _safe_non_negative_int(schedule.get("interval_seconds")),
            **calendar_fields(schedule),
        })
    return status_inventory(RECURRING_SCHEDULE_LIST_SCHEMA_VERSION, "schedules", projected,
                            total=total, counts=status_counts, limit=max_items)


def build_recurring_schedule_dispatch_list_from_store(
    schedule_store,
    schedule_id: str = "",
    max_items: int = MAX_RECURRING_SCHEDULE_DISPATCH_LIST_ITEMS,
) -> Dict[str, object]:
    """Project recent dispatch metadata without lease or trigger payloads."""

    _validate_limit(max_items, MAX_RECURRING_SCHEDULE_DISPATCH_LIST_ITEMS, "max_items")
    normalized_schedule_id = _safe_string(schedule_id)
    bounded = schedule_store.list_dispatches_bounded(max_items, schedule_id=normalized_schedule_id)
    total = int(bounded["total"])
    status_counts = _fixed_dispatch_status_counts(bounded["status_counts"])
    projected = [_safe_dispatch_summary(row) for row in bounded["items"] if isinstance(row, dict)]
    return status_inventory(RECURRING_SCHEDULE_DISPATCH_LIST_SCHEMA_VERSION, "dispatches", projected,
                            total=total, counts=status_counts, limit=max_items, schedule_id=normalized_schedule_id)


def build_recurring_schedule_dispatch_page_from_store(
    schedule_store,
    *,
    schedule_id: str = "",
    max_items: int = MAX_RECURRING_SCHEDULE_DISPATCH_PAGE_ITEMS,
    cursor: str = "",
) -> Dict[str, object]:
    """Project one cursor-paged dispatch window without trigger payloads."""

    _validate_limit(max_items, MAX_RECURRING_SCHEDULE_DISPATCH_PAGE_ITEMS, "max_items")
    normalized_schedule_id = _safe_string(schedule_id)
    before_scheduled_for, before_dispatch_id = _decode_dispatch_page_cursor(cursor)
    reader = getattr(schedule_store, "list_dispatches_page", None)
    if not callable(reader):
        raise ValueError("dispatch pages require sqlite storage")
    page = reader(
        max_items,
        before_scheduled_for=before_scheduled_for,
        before_dispatch_id=before_dispatch_id,
        schedule_id=normalized_schedule_id,
    )
    selected = page.get("items", []) if isinstance(page, dict) else []
    if not isinstance(selected, list):
        raise ValueError("dispatch page is invalid")
    projected = [_safe_dispatch_summary(record) for record in selected if isinstance(record, dict)]
    total = _safe_non_negative_int(page.get("total", 0))
    has_more = bool(page.get("has_more"))
    next_cursor = ""
    if has_more:
        next_cursor = _encode_dispatch_page_cursor(page.get("next_cursor"))
    return {
        "schema_version": RECURRING_SCHEDULE_DISPATCH_PAGE_SCHEMA_VERSION,
        "schedule_id": normalized_schedule_id,
        "summary": {
            "total": total,
            "status_counts": _fixed_dispatch_status_counts(page.get("status_counts", {})),
        },
        "dispatches": projected,
        "window": {
            "max_items": max_items,
            "total": total,
            "returned": len(projected),
            "has_more": has_more,
            "next_cursor": next_cursor,
        },
    }


def _safe_dispatch_summary(record: Dict[str, object]) -> Dict[str, object]:
    status = _safe_string(record.get("status", ""))
    normalized_status = status if status in {
        "claimed", "completed", "failed", "skipped", "uncertain"
    } else "other"
    return {
        "dispatch_id": _safe_string(record.get("dispatch_id", "")),
        "schedule_id": _safe_string(record.get("schedule_id", "")),
        "scheduled_for": _safe_string(record.get("scheduled_for", "")),
        "status": normalized_status,
        "coalesced_occurrences": _safe_non_negative_int(
            record.get("coalesced_occurrences", 0)
        ),
        "run_id": _safe_string(record.get("run_id", "")),
        "trigger_id": _safe_string(record.get("trigger_id", "")),
        "error_type": _safe_dispatch_error_type(record.get("error_type", "")),
        "completed_at": _safe_string(record.get("completed_at", "")),
    }


def _fixed_dispatch_status_counts(value: object) -> Dict[str, int]:
    statuses = ("claimed", "completed", "failed", "skipped", "uncertain", "other")
    counts = {status: 0 for status in statuses}
    if isinstance(value, dict):
        for status, count in value.items():
            normalized = str(status) if str(status) in statuses else "other"
            counts[normalized] += _safe_non_negative_int(count)
    return counts


def build_workflow_artifact_report_from_control(
    control: LocalControlPlane,
    max_issues: int = MAX_REMOTE_WORKFLOW_ARTIFACT_REPORT_ISSUES,
) -> Dict[str, object]:
    """Project the value-free artifact report for a bounded remote read."""

    _validate_limit(max_issues, 256, "max_issues")
    report = control.inspect_workflow_artifacts(max_issues=max_issues)
    summary = dict(report.get("summary", {}))
    issues = list(report.get("issues", []))
    issue_count = int(summary.get("issue_count", len(issues)))
    summary["truncated"] = bool(summary.get("truncated", False)) or len(issues) > max_issues
    return {
        "schema_version": WORKFLOW_ARTIFACT_REPORT_SCHEMA_VERSION,
        "status": report.get("status", "attention" if issue_count else "clean"),
        "summary": summary,
        "issues": issues[:max_issues],
    }


def build_workflow_inventory_from_control(
    control: LocalControlPlane,
    max_items: int = MAX_WORKFLOW_INVENTORY_ITEMS,
) -> Dict[str, object]:
    """Project bounded published-version metadata without workflow content."""

    _validate_limit(max_items, MAX_WORKFLOW_INVENTORY_ITEMS, "max_items")

    window = control.store.snapshot_window(max_items)
    total = int(window["workflow_total"])
    selected = window["workflows"]
    raw_counts = window["workflow_status_counts"]
    status_counts = {"published": 0, "deprecated": 0, "other": 0}
    for status, count in (raw_counts.items() if isinstance(raw_counts, dict) else ()):
        normalized = status if status in {"published", "deprecated"} else "other"
        status_counts[normalized] += _safe_non_negative_int(count)

    versions = []
    for record in selected:
        if not isinstance(record, dict):
            raise ValueError("workflow inventory record is invalid")
        workflow_id = _inventory_reference(record.get("workflow_id"), "workflow_id")
        version = _inventory_reference(record.get("version"), "version")
        checksum = record.get("checksum")
        if (
            not isinstance(checksum, str)
            or len(checksum) != 64
            or any(char not in "0123456789abcdef" for char in checksum)
        ):
            raise ValueError("workflow inventory checksum is invalid")
        status = record.get("status")
        status = status if status in {"published", "deprecated"} else "other"
        aliases = record.get("aliases", [])
        if not isinstance(aliases, list) or len(aliases) > 16:
            raise ValueError("workflow inventory aliases are invalid")
        normalized_aliases = []
        for alias in aliases:
            if not isinstance(alias, str) or not alias or len(alias) > 64:
                raise ValueError("workflow inventory alias is invalid")
            if any(
                ord(char) < 0x20
                or ord(char) == 0x7F
                or char not in "abcdefghijklmnopqrstuvwxyz0123456789._-"
                for char in alias
            ):
                raise ValueError("workflow inventory alias is invalid")
            normalized_aliases.append(alias)
        versions.append(
            {
                "workflow_id": workflow_id,
                "version": version,
                "status": status,
                "aliases": sorted(set(normalized_aliases)),
                "checksum": checksum,
            }
        )

    return {
        "schema_version": WORKFLOW_INVENTORY_SCHEMA_VERSION,
        "summary": {
            "total": total,
            "status_counts": status_counts,
        },
        "versions": versions,
        "window": {"max_items": max_items, **_window(total, len(versions))},
    }


def _inventory_reference(value: object, field: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 128:
        raise ValueError(f"workflow inventory {field} is invalid")
    if any(
        ord(char) < 0x20
        or ord(char) == 0x7F
        or char in {"/", "?", "#"}
        for char in value
    ):
        raise ValueError(f"workflow inventory {field} is invalid")
    return value


def build_support_bundle_from_control(
    control: LocalControlPlane,
    telemetry,
    *,
    service_status: str,
    ready: bool,
    scheduler_lease_owned: bool,
    storage: str = "sqlite",
) -> Dict[str, object]:
    """Build one fixed, redacted diagnostic package from live service state."""

    from .domain.operations import SupportRoutes

    if storage not in {"sqlite", "postgres"}:
        raise ValueError("unsupported service storage")
    if service_status not in {"starting", "ready", "draining", "stopped", "unknown"}:
        raise ValueError("support bundle service status is invalid")
    run_list = build_run_list_from_control(control)
    observability = telemetry.aggregate(
        service_status=service_status,
        ready=ready,
        scheduler_lease_owned=scheduler_lease_owned,
    )
    # Keep the 0.1.0 support-bundle contract stable when new telemetry routes
    # are added; the live metrics endpoint remains the complete route matrix.
    requests = observability["http_requests"]
    observability = {**observability, "http_requests": {route: requests[route] for route in SupportRoutes.model_fields}}
    return {
        "schema_version": SUPPORT_BUNDLE_SCHEMA_VERSION,
        "service": {
            "status": service_status,
            "ready": bool(ready),
            "storage": storage,
            "scheduler_lease_owned": bool(scheduler_lease_owned),
        },
        "run_list": run_list,
        "observability": observability,
    }


_RUN_STATUS_VALUES = (
    "created",
    "running",
    "waiting",
    "completed",
    "failed",
    "cancelled",
    "interrupted",
    "other",
)


def _safe_run_summary(run: Dict[str, object]) -> Dict[str, object]:
    """Normalize one executor summary and discard every unlisted field."""

    status = _safe_string(run.get("status", ""))
    if status not in _RUN_STATUS_VALUES[:-1]:
        status = "other"
    return {
        "run_id": _safe_string(run.get("run_id", "")),
        "workflow_id": _safe_string(run.get("workflow_id", "")),
        "workflow_version": _safe_string(run.get("workflow_version", "")),
        "status": status,
        "current_node": _safe_string(run.get("current_node", "")),
        "event_count": _safe_non_negative_int(run.get("event_count", 0)),
        "node_result_count": _safe_non_negative_int(run.get("node_result_count", 0)),
    }


def _fixed_run_status_counts(value: dict) -> Dict[str, int]:
    counts = {status: 0 for status in _RUN_STATUS_VALUES}
    for status, count in value.items():
        normalized = status if status in _RUN_STATUS_VALUES[:-1] else "other"
        counts[normalized] += _safe_non_negative_int(count)
    return counts


def _ordered_page_fields(value, stamp, identifier, label, *, allow_naive=False):
    if not isinstance(value, dict) or value.keys() != {stamp, identifier}:
        raise ValueError(f"{label} cursor is invalid")
    timestamp, item_id = str(value[stamp]), str(value[identifier])
    try:
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except (ValueError, OverflowError) as error:
        raise ValueError(f"{label} cursor is invalid") from error
    if parsed.tzinfo is None and not (allow_naive and len(timestamp) == 19):
        raise ValueError(f"{label} cursor is invalid")
    prefix = identifier.removesuffix("id")
    if len(item_id) > 128 or not item_id.startswith(prefix) or not re.fullmatch(r"[A-Za-z0-9_-]+", item_id):
        raise ValueError(f"{label} cursor is invalid")
    return {stamp: timestamp, identifier: item_id}


def _encode_run_page_cursor(value):
    return encode_cursor(_ordered_page_fields(value, "updated_at", "run_id", "run page", allow_naive=True))


def _decode_run_page_cursor(cursor):
    if not cursor:
        return "", ""
    fields = decode_cursor(str(cursor), keys={"updated_at", "run_id"}, label="run page")
    return tuple(_ordered_page_fields(fields, "updated_at", "run_id", "run page", allow_naive=True).values())


def _encode_dispatch_page_cursor(value):
    return encode_cursor(_ordered_page_fields(value, "scheduled_for", "dispatch_id", "dispatch page"))


def _decode_dispatch_page_cursor(cursor):
    if not cursor:
        return "", ""
    fields = decode_cursor(str(cursor), keys={"scheduled_for", "dispatch_id"}, label="dispatch page")
    return tuple(_ordered_page_fields(fields, "scheduled_for", "dispatch_id", "dispatch page").values())


def _audit_cursor_sequence(sequence):
    if type(sequence) is not int or sequence <= 0:
        raise ValueError("audit event cursor is invalid")
    return sequence


def _encode_audit_page_cursor(sequence):
    return encode_cursor({"sequence": _audit_cursor_sequence(sequence)})


def _decode_audit_page_cursor(cursor):
    if not cursor:
        return 0
    value = decode_cursor(str(cursor), keys={"sequence"}, label="audit event", limit=128)
    return _audit_cursor_sequence(value["sequence"])


def _validate_audit_filter(value: object, field: str, limit: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, str) or len(value.encode("utf-8")) > limit:
        raise ValueError(f"audit event {field} filter is invalid")
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in value):
        raise ValueError(f"audit event {field} filter is invalid")
    return value


def build_run_detail_from_control(
    control: LocalControlPlane,
    run_id: str,
    max_events: int = MAX_RUN_DETAIL_EVENTS,
    *, detail_version: str = "0.2.0",
) -> Dict[str, object]:
    """Project one run into a fixed safe contract for authenticated operators.

    The complete run contains workflow DSL, trigger context, node results, and
    connector metadata.  None of those structures cross this boundary.  Only
    bounded status evidence and an allowlisted event tail are returned.
    """

    _validate_limit(max_events, MAX_RUN_DETAIL_EVENTS, "max_events")
    state = control.executor.get_run_detail_projection(str(run_id), max_events)
    events = state["events"]
    total_event_count = state["event_count"]
    current_node = _safe_string(state.get("current_node", ""))
    node_ids = [node_id for node_id in state["node_ids"] if isinstance(node_id, str) and node_id]
    if current_node and current_node not in node_ids:
        node_ids.append(current_node)
    compact_overlays = state.get("node_overlays")
    if not isinstance(compact_overlays, dict):
        raise ValueError("run detail projection is invalid")
    audit_events = control.list_audit_events(run_id=str(run_id), limit=max_events)
    safe_overlays = _safe_compact_run_overlays(node_ids, compact_overlays, audit_events, current_node, state)
    returned_events = events[-max_events:]
    start_index = max(0, total_event_count - len(returned_events))
    safe_events = []
    for index, event in enumerate(returned_events):
        if not isinstance(event, dict):
            continue
        safe_event = redacted_run_event(event, sequence=start_index + index + 1)
        # Deadline events carry a fixed code rather than error text. Use
        # the bounded event tail even for legacy SQLite overlays, without
        # publishing the code or treating a declared rejection as an error.
        if event.get("type") == "run_failed" and event.get("error_code") in (
            "workflow_timeout", "execution_timeout", "node_timeout",
        ):
            node_id = event.get("node_id")
            if isinstance(node_id, str) and node_id in safe_overlays:
                safe_overlays[node_id]["has_error"] = True
        safe_events.append(safe_event)
    if detail_version == "0.1.0":
        for overlay in safe_overlays.values():
            overlay.pop("execution", None)
        for event in safe_events:
            event.pop("execution", None)
            event.pop("branch_index", None)
    elif detail_version != "0.2.0":
        raise ValueError("unsupported run detail version")
    return {
        "schema_version": "skill2workflow-run-detail-" + detail_version,
        "run": {
            "run_id": _safe_string(state.get("run_id", "")),
            "workflow_id": _safe_string(state.get("workflow_id", "")),
            "workflow_version": _safe_string(state.get("workflow_version", "")),
            "status": _safe_string(state.get("status", "")),
            "current_node": current_node,
            "event_count": total_event_count,
            "node_result_count": _safe_non_negative_int(state.get("node_result_count")),
            **({"approval_waiting_sequence": state["approval_waiting_sequence"]}
               if detail_version == "0.2.0" and "approval_waiting_sequence" in state else {}),
            "node_overlays": safe_overlays,
            "created_at": _safe_string(state.get("created_at", "")),
            "updated_at": _safe_string(state.get("updated_at", "")),
        },
        "events": safe_events,
        "window": {"max_events": max_events, **_window(total_event_count, len(safe_events))},
    }


def build_audit_event_page_from_control(
    control: LocalControlPlane,
    *,
    max_items: int = MAX_AUDIT_EVENT_LIST_ITEMS,
    cursor: str = "",
    workflow_id: str = "",
    workflow_version: str = "",
    run_id: str = "",
    event_type: str = "",
) -> Dict[str, object]:
    """Project one bounded, redacted SQLite audit page for remote operators."""

    _validate_limit(max_items, MAX_AUDIT_EVENT_LIST_ITEMS, "max_items")
    filters = {
        "workflow_id": _validate_audit_filter(workflow_id, "workflow_id", 128),
        "workflow_version": _validate_audit_filter(workflow_version, "workflow_version", 128),
        "run_id": _validate_audit_filter(run_id, "run_id", 128),
        "event_type": _validate_audit_filter(event_type, "event_type", 64),
    }
    before_sequence = _decode_audit_page_cursor(cursor)
    reader = getattr(control, "audit_page", None)
    if not callable(reader):
        raise ValueError("audit event pages require sqlite storage")
    page = reader(
        max_items,
        before_sequence=before_sequence,
        workflow_id=filters["workflow_id"],
        version=filters["workflow_version"],
        run_id=filters["run_id"],
        event_type=filters["event_type"],
    )
    raw_items = page.get("items", []) if isinstance(page, dict) else []
    if not isinstance(raw_items, list):
        raise ValueError("audit event page is invalid")
    events = []
    for item in raw_items:
        if not isinstance(item, dict) or set(item) != {"sequence", "event"}:
            raise ValueError("audit event page is invalid")
        events.append(_safe_audit_event(item.get("event"), item.get("sequence")))
    total = _safe_non_negative_int(page.get("total", 0))
    has_more = bool(page.get("has_more"))
    next_cursor = ""
    if has_more:
        next_cursor = _encode_audit_page_cursor(page.get("next_cursor"))
    return {
        "schema_version": AUDIT_EVENT_LIST_SCHEMA_VERSION,
        "filters": filters,
        "events": events,
        "window": {
            "max_items": max_items,
            "total": total,
            "returned": len(events),
            "truncated": bool(has_more),
            "next_cursor": next_cursor,
        },
    }


def _safe_compact_run_overlays(
    node_ids: List[str],
    compact_overlays: Dict[str, object],
    audit_events: List[Dict[str, object]],
    current_node: str,
    state: Dict[str, object],
) -> Dict[str, Dict[str, object]]:
    """Add bounded audit counts to the persisted value-free node projection."""

    audit_counts: Dict[str, int] = {}
    for event in audit_events:
        if not isinstance(event, dict):
            continue
        node_id = _safe_string(event.get("node_id", ""))
        if node_id:
            audit_counts[node_id] = audit_counts.get(node_id, 0) + 1
    from .domain.run_detail import ExecutionOverlay

    projected = {}
    for node_id in node_ids:
        overlay = compact_overlays.get(node_id)
        if not isinstance(overlay, dict):
            overlay = dict(_OVERLAY_DEFAULTS, current=current_node == node_id,
                           status=state["status"] if current_node == node_id else "not_started")
        safe = {key: overlay.get(key) for key in ExecutionOverlay.model_fields}
        safe.update(node_id=node_id, audit_event_count=audit_counts.get(node_id, 0),
                    has_error=bool(overlay.get("error") or overlay.get("has_error")))
        try:
            projected[node_id] = ExecutionOverlay.model_validate(safe).model_dump()
        except ValueError:
            raise ValueError("run detail projection is invalid") from None
    return projected


def redacted_run_event(event: Dict[str, object], sequence: int) -> Dict[str, object]:
    """Project one event using a fixed allowlist; never copy arbitrary payloads."""

    safe: Dict[str, object] = {"sequence": _safe_non_negative_int(sequence)}
    from .domain.run_detail import ExecutionEvent

    for field in ExecutionEvent.__annotations__:
        if field == "sequence":
            continue
        if field == "has_error":
            safe[field] = bool(event.get("error") or event.get("last_error")
                               or (event.get("type") == "run_failed" and event.get("error_code") in
                                   ("workflow_timeout", "execution_timeout", "node_timeout"))
                               or recorded_visit_limit(event) is not None)
        elif field == "branch_index" and field in event:
            value = event[field]
            if value is None or (type(value) is int and value >= 0):
                safe[field] = value
        elif field in event:
            value = event.get(field)
            if field in {"approved"}:
                if isinstance(value, bool):
                    safe[field] = value
            elif field in {"attempt", "max_attempts"}:
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                    safe[field] = value
            else:
                safe[field] = _safe_string(value)
    return safe


def _safe_audit_event(event: object, sequence: object) -> Dict[str, object]:
    """Project one persisted audit row without copying payload or error text."""

    if (
        not isinstance(event, dict)
        or isinstance(sequence, bool)
        or not isinstance(sequence, int)
        or sequence <= 0
    ):
        raise ValueError("audit event row is invalid")
    event_type = _safe_string(event.get("type"), 64) or "event"
    failure_types = {
        "connector_failed", "node_failed", "run_failed", "run_interrupted",
    }
    return {
        "sequence": sequence,
        "type": event_type,
        "run_id": _safe_string(event.get("run_id"), 128),
        "workflow_id": _safe_string(event.get("workflow_id"), 128),
        "workflow_version": _safe_string(event.get("workflow_version"), 128),
        "timestamp": _safe_string(event.get("timestamp"), 256),
        "node_id": _safe_string(event.get("node_id"), 128),
        "connector_id": _safe_string(event.get("connector_id"), 128),
        "connector_kind": _safe_string(event.get("connector_kind"), 128),
        "connector_status": _safe_string(event.get("connector_status"), 128),
        "attempt": _safe_non_negative_int(event.get("attempt", 0)),
        "max_attempts": _safe_non_negative_int(event.get("max_attempts", 0)),
        "next_attempt": _safe_non_negative_int(event.get("next_attempt", 0)),
        "backoff_ms": _safe_non_negative_int(event.get("backoff_ms", 0)),
        "approved": event.get("approved") if isinstance(event.get("approved"), bool) else False,
        "has_error": bool(event.get("error") or event.get("last_error")) or event_type in failure_types,
    }


def _safe_string(value: object, limit: int = MAX_RUN_DETAIL_TEXT_CHARS) -> str:
    """Return only bounded primitive text; never stringify nested provider data."""

    if not isinstance(value, str):
        return ""
    return value[:limit]


def _safe_non_negative_int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _safe_dispatch_error_type(value: object) -> str:
    """Keep only a bounded exception type token, never provider error text."""

    if not isinstance(value, str):
        return ""
    candidate = value[:64]
    if candidate and all(char.isalnum() or char in {"_", ".", "-"} for char in candidate):
        return candidate
    return ""


def _tail(items: List[object], max_items: Optional[int]) -> List[object]:
    if max_items is None or len(items) <= max_items:
        return list(items)
    return list(items[-max_items:])


def _validate_limit(value: int, maximum: int, field: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        raise ValueError(f"{field} must be a positive bounded integer")


def _window(total: int, returned: int) -> Dict[str, object]:
    return {
        "total": total,
        "returned": returned,
        "truncated": returned < total,
    }


def _status_counts(workflows: List[Dict[str, object]]) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for record in workflows:
        status = str(record.get("status", "unknown"))
        counts[status] = counts.get(status, 0) + 1
    return dict(sorted(counts.items()))


def _version_comparisons(
    control: LocalControlPlane,
    workflows: List[Dict[str, object]],
) -> List[Dict[str, object]]:
    by_workflow: Dict[str, List[Dict[str, object]]] = {}
    for record in workflows:
        workflow_id = str(record.get("workflow_id", ""))
        by_workflow.setdefault(workflow_id, []).append(record)

    keys = [f"{workflow_id}@{record['version']}" for workflow_id, records in by_workflow.items()
            if len(records) > 1 for record in records]
    counts = control.store.workflow_topology_counts(keys)
    comparisons = []
    for workflow_id, records in sorted(by_workflow.items()):
        if len(records) < 2:
            continue
        ordered = sorted(records, key=lambda record: str(record["version"]))
        for record in ordered:
            version = str(record["version"])
            key = f"{workflow_id}@{version}"
            if key not in counts:
                # Registries written before topology projections still verify their immutable artifact.
                workflow = control.get_workflow(workflow_id, version)
                counts[key] = (len(workflow["nodes"]), len(workflow.get("edges", [])))
        for previous, current in pairwise(ordered):
            old_version, new_version = str(previous["version"]), str(current["version"])
            previous_nodes, previous_edges = counts[f"{workflow_id}@{old_version}"]
            current_nodes, current_edges = counts[f"{workflow_id}@{new_version}"]
            comparisons.append({
                "workflow_id": workflow_id, "versions": [old_version, new_version],
                "from_status": previous.get("status", ""), "to_status": current.get("status", ""),
                "checksum_changed": previous.get("checksum") != current.get("checksum"),
                "node_count_delta": current_nodes - previous_nodes,
                "edge_count_delta": current_edges - previous_edges,
            })
    return comparisons


def _operator_insights(
    runs: List[Dict[str, object]],
    audit_events: List[Dict[str, object]],
    version_comparisons: List[Dict[str, object]],
) -> Dict[str, object]:
    waiting_runs = [run for run in runs if str(run.get("status", "")) == "waiting"]
    failed_runs = [run for run in runs if str(run.get("status", "")) == "failed"]
    interrupted_runs = [
        run for run in runs if str(run.get("status", "")) == "interrupted"
    ]
    connector_failures = [
        event for event in audit_events if str(event.get("type", "")) == "connector_failed"
    ]
    version_changes = [
        _version_change_summary(comparison)
        for comparison in version_comparisons
        if bool(comparison.get("checksum_changed"))
    ]

    attention_items: List[Dict[str, object]] = []
    for run in waiting_runs:
        attention_items.append(_run_attention_item(run, "waiting_run", "warning"))
    for run in failed_runs:
        attention_items.append(_run_attention_item(run, "failed_run", "critical"))
    for run in interrupted_runs:
        attention_items.append(
            _run_attention_item(run, "interrupted_run", "critical")
        )
    for event in connector_failures:
        attention_items.append(_connector_failure_attention_item(event))

    return {
        "attention_counts": {
            "waiting_runs": len(waiting_runs),
            "failed_runs": len(failed_runs),
            "interrupted_runs": len(interrupted_runs),
            "connector_failures": len(connector_failures),
            "version_changes": len(version_changes),
        },
        "attention_items": attention_items,
        "recent_events": audit_events[-MAX_RECENT_EVENTS:],
        "connector_event_counts": _event_counts(
            [event for event in audit_events if str(event.get("type", "")).startswith("connector_")]
        ),
        "version_changes": version_changes,
    }


def _run_attention_item(run: Dict[str, object], kind: str, severity: str) -> Dict[str, object]:
    workflow_ref = f"{run.get('workflow_id', '')}@{run.get('workflow_version', '')}"
    return {
        "kind": kind,
        "severity": severity,
        "run_id": run.get("run_id", ""),
        "workflow_id": run.get("workflow_id", ""),
        "workflow_version": run.get("workflow_version", ""),
        "status": run.get("status", ""),
        "current_node": run.get("current_node", ""),
        "message": f"{workflow_ref} is {run.get('status', '')}",
    }


def _connector_failure_attention_item(event: Dict[str, object]) -> Dict[str, object]:
    workflow_ref = f"{event.get('workflow_id', '')}@{event.get('workflow_version', '')}"
    return {
        "kind": "connector_failure",
        "severity": "critical",
        "run_id": event.get("run_id", ""),
        "workflow_id": event.get("workflow_id", ""),
        "workflow_version": event.get("workflow_version", ""),
        "node_id": event.get("node_id", ""),
        "connector_id": event.get("connector_id", ""),
        "connector_kind": event.get("connector_kind", ""),
        "timestamp": event.get("timestamp", ""),
        "message": f"{workflow_ref} connector {event.get('connector_id', '')} failed",
    }


def _version_change_summary(comparison: Dict[str, object]) -> Dict[str, object]:
    versions = comparison.get("versions", [])
    if not isinstance(versions, list):
        versions = []
    return {
        "kind": "version_change",
        "workflow_id": comparison.get("workflow_id", ""),
        "versions": versions,
        "label": " -> ".join(str(version) for version in versions),
        "node_count_delta": comparison.get("node_count_delta", 0),
        "edge_count_delta": comparison.get("edge_count_delta", 0),
        "checksum_changed": comparison.get("checksum_changed", False),
    }


def _event_counts(events: List[Dict[str, object]]) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for event in events:
        event_type = str(event.get("type", "unknown"))
        counts[event_type] = counts.get(event_type, 0) + 1
    return dict(sorted(counts.items()))
