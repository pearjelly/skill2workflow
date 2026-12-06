"""Independent wire documents shared by browser and Python SDK contract tests."""


def schedule_list():
    return {
        "schema_version": "skill2workflow-recurring-schedule-list-0.1.0",
        "summary": {
            "total": 1,
            "status_counts": {"active": 1, "disabled": 0, "other": 0},
        },
        "schedules": [
            {
                "schedule_id": "schedule_hourly_report",
                "workflow_id": "workflow_service",
                "workflow_version": "0.1.0",
                "status": "active",
                "enabled": True,
                "starts_at": "2026-08-11T00:00:00+00:00",
                "next_run_at": "2026-08-11T01:00:00+00:00",
                "interval_seconds": 3600,
                "missed_run_policy": "latest",
                "last_scheduled_for": "",
                "last_run_id": "",
                "last_trigger_id": "",
            }
        ],
        "window": {
            "max_items": 100,
            "total": 1,
            "returned": 1,
            "truncated": False,
        },
    }


def dispatch_list(schedule_id=""):
    return {
        "schema_version": "skill2workflow-recurring-schedule-dispatch-list-0.1.0",
        "schedule_id": schedule_id,
        "summary": {
            "total": 1,
            "status_counts": {
                "claimed": 0,
                "completed": 0,
                "failed": 0,
                "skipped": 0,
                "uncertain": 1,
                "other": 0,
            },
        },
        "dispatches": [
            {
                "dispatch_id": "dispatch_001",
                "schedule_id": "schedule_hourly_report",
                "scheduled_for": "2026-08-11T00:00:00+00:00",
                "status": "uncertain",
                "coalesced_occurrences": 1,
                "run_id": "run_dispatch_001",
                "trigger_id": "trigger_dispatch_001",
                "error_type": "ProviderTimeout",
                "completed_at": "2026-08-11T00:01:00+00:00",
            }
        ],
        "window": {
            "max_items": 100,
            "total": 1,
            "returned": 1,
            "truncated": False,
        },
    }


def dispatch_page(schedule_id="", next_cursor=""):
    payload = dispatch_list(schedule_id)
    payload["schema_version"] = "skill2workflow-recurring-schedule-dispatch-page-0.1.0"
    payload["window"] = {"max_items": 1, "total": 1, "returned": 1,
                         "has_more": bool(next_cursor), "next_cursor": next_cursor}
    return payload


def audit_page(run_id):
    return {
        "schema_version": "skill2workflow-audit-event-list-0.1.0",
        "filters": {
            "workflow_id": "workflow",
            "workflow_version": "0.1.0",
            "run_id": run_id,
            "event_type": "connector_failed",
        },
        "events": [
            {
                "sequence": 1,
                "type": "connector_failed",
                "run_id": run_id,
                "workflow_id": "workflow",
                "workflow_version": "0.1.0",
                "timestamp": "2026-08-17T00:00:00Z",
                "node_id": "call_api",
                "connector_id": "http",
                "connector_kind": "http",
                "connector_status": "failed",
                "attempt": 1,
                "max_attempts": 2,
                "next_attempt": 0,
                "backoff_ms": 0,
                "approved": False,
                "has_error": True,
            }
        ],
        "window": {
            "max_items": 10,
            "total": 1,
            "returned": 1,
            "truncated": False,
            "next_cursor": "",
        },
    }
