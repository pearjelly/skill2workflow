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


def runtime_info():
    return {
        "schema_version": "skill2workflow-runtime-info-0.1.0",
        "package_version": "0.1.0",
        "compatibility_line": "0.1.x",
        "service_schema_version": "skill2workflow-service-0.2.0",
        "workflow_dsl_schema_version": "0.1.0",
        "storage": "sqlite",
        "state_layout_version": "skill2workflow-sqlite-layout-0.1.0",
        "service_status": "ready",
        "service_ready": True,
        "scheduler_lease_owned": True,
    }


def audit_integrity():
    return {
        "schema_version": "skill2workflow-audit-integrity-0.1.0",
        "status": "valid",
        "algorithm": "sha256-chain-v1",
        "event_count": 3,
        "head_digest": "a" * 64,
        "first_invalid_sequence": 0,
        "reason": "",
    }


def trigger_receipt():
    return {
        "trigger_id": "trigger_remote_001",
        "workflow_id": "workflow_remote",
        "workflow_version": "0.1.0",
        "run_id": "run_remote_001",
        "run_status": "waiting",
        "source": "service-cli",
        "idempotency_key": "remote-001",
        "input_keys": ["customer_id"],
    }


def schedule_state(*, enabled):
    return {
        "schema_version": "skill2workflow-recurring-schedule-action-0.1.0",
        "schedule_id": "schedule_hourly_report",
        "enabled": enabled,
        "status": "active" if enabled else "disabled",
        "changed": True,
    }


def probe_report(status="ready"):
    unavailable = status == "unavailable"
    return {
        "schema_version": "skill2workflow-service-probe-0.1.0",
        "status": status,
        "health": {"status": "unavailable" if unavailable else "ok", "http_status": 0 if unavailable else 200},
        "readiness": {"status": status, "http_status": {"ready": 200, "not_ready": 503, "unavailable": 0}[status]},
    }


def _release_checks(workflow_id, version, node_count, issue_count):
    return {
        "workflow": {"id": workflow_id, "version": version},
        "empty_trigger_ready": issue_count == 0,
        "summary": {
            "node_count": node_count, "connector_node_count": 0, "side_effecting_node_count": 0,
            "mapping_count": 0, "blocked_node_count": 0, "issue_count": issue_count,
        },
        "issues": [],
        "safety": {"side_effect_free": True, "connector_calls": False,
                   "credentials_resolved": False, "raw_values_included": False},
    }


def release_preflight(workflow_id, version, *, nodes, issues=0):
    return {"schema_version": "skill2workflow-workflow-release-preflight-0.1.0", "document_valid": True,
            **_release_checks(workflow_id, version, nodes, issues)}


def release_target_review(workflow_id, version, *, nodes, checksum, issues=0):
    return {"schema_version": "skill2workflow-workflow-release-target-review-0.1.0",
            "candidate_checksum": checksum, "target": {"state": "new", "published_checksum": None},
            "publication_ready": True, **_release_checks(workflow_id, version, nodes, issues)}


def audit_consistency(run_id):
    return {
        "schema_version": "skill2workflow-run-audit-report-0.1.0",
        "status": "clean",
        "summary": {
            "run_count": 1,
            "checked_runs": 1,
            "attention_runs": 0,
            "missing_events": 0,
            "duplicate_events": 0,
            "unexpected_events": 0,
            "truncated": False,
        },
        "runs": [
            {
                "run_id": run_id,
                "workflow_id": "workflow_service",
                "workflow_version": "0.1.0",
                "run_status": "completed",
                "status": "clean",
                "expected_event_count": 2,
                "observed_event_count": 2,
                "missing": [],
                "duplicate": [],
                "unexpected": [],
            }
        ],
    }


def dispatch_review(changed=False):
    return {
        "schema_version": "skill2workflow-recurring-schedule-dispatch-review-0.1.0",
        "dispatch_id": "dispatch_001",
        "schedule_id": "schedule_hourly_report",
        "scheduled_for": "2026-08-11T00:00:00+00:00",
        "status": "uncertain",
        "expected_completed_at": "2026-08-11T00:01:00+00:00",
        "outcome": "effect_not_observed",
        "reviewed_at": "2026-08-11T00:02:00+00:00",
        "changed": changed,
    }


def artifact_report():
    return {
        "schema_version": "skill2workflow-workflow-artifact-report-0.1.0",
        "status": "attention",
        "summary": {
            "registry_records": 2,
            "referenced_artifacts": 2,
            "filesystem_artifacts": 3,
            "healthy": 1,
            "issue_count": 1,
            "missing": 0,
            "unsafe_reference": 0,
            "unsafe_artifact": 0,
            "invalid_json": 0,
            "oversized": 0,
            "checksum_mismatch": 0,
            "orphaned": 1,
            "truncated": False,
        },
        "issues": [{"kind": "orphaned", "artifact": "workflows/orphan.json"}],
    }


def backup_inventory():
    return {
        "schema_version": "skill2workflow-remote-backup-inventory-0.1.0",
        "status": "ok",
        "total": 1,
        "backups": [
            {
                "status": "valid",
                "created_at": "2026-08-17T00:00:00+00:00",
                "state_layout_version": "skill2workflow-sqlite-layout-0.1.0",
                "workflow_artifact_count": 2,
                "file_count": 6,
                "total_bytes": 4096,
            }
        ],
        "window": {"max_items": 7, "returned": 1, "truncated": False},
    }


def backup_page():
    return {
        "schema_version": "skill2workflow-remote-backup-inventory-page-0.1.0",
        "status": "ok",
        "total": 2,
        "backups": backup_inventory()["backups"],
        "window": {
            "max_items": 7,
            "total": 2,
            "returned": 1,
            "has_more": True,
            "next_cursor": "cursor-next",
        },
    }


def backup_plan():
    return {
        "schema_version": "skill2workflow-remote-backup-retention-plan-0.1.0",
        "status": "ready",
        "storage": "filesystem",
        "policy_sha256": "a" * 64,
        "expire_before": "2026-08-14T00:00:03+00:00",
        "minimum_keep": 1,
        "inventory": {"max_items": 1000, "returned": 2, "truncated": False},
        "summary": {
            "valid_backups": 2,
            "invalid_backups": 0,
            "eligible_backups": 1,
            "eligible_bytes": 4096,
            "preserved_backups": 1,
            "preserved_bytes": 4096,
        },
        "blocking_reasons": [],
    }


def backup_readiness():
    return {
        "schema_version": "skill2workflow-backup-readiness-0.1.0",
        "status": "blocked",
        "storage": "sqlite",
        "state_layout_version": "skill2workflow-sqlite-layout-0.1.0",
        "database_count": 3,
        "workflow_artifact_count": 2,
        "active_scheduler_lease": True,
        "scheduler_database_synthesized": False,
        "backup_allowed": False,
        "blocking_reasons": ["active_scheduler_lease"],
    }


def run_status_counts(**counts):
    return {**dict.fromkeys(("created", "running", "waiting", "completed", "failed", "cancelled",
                             "interrupted", "other"), 0), **counts}


def run_listing(*rows):
    counts = run_status_counts()
    for row in rows:
        counts[row["status"]] += 1
    return {
        "schema_version": "skill2workflow-run-list-0.1.0",
        "summary": {"total": len(rows), "status_counts": counts},
        "runs": list(rows),
        "window": {"max_items": 100, "total": len(rows), "returned": len(rows), "truncated": False},
    }


def filtered_run_page(limit, *, failed=0, cursor=None):
    return {
        "schema_version": "skill2workflow-run-list-0.2.0",
        "summary": {"total": failed, "status_counts": run_status_counts(failed=failed)},
        "filters": {"status": "failed", "workflow_id": "workflow"},
        "runs": [],
        "window": {"max_items": limit, "total": failed, "returned": 0,
                   "has_more": cursor is not None, "next_cursor": cursor},
    }


def workflow_receipt(action, workflow_id, version, status, checksum, **fields):
    return {
        "schema_version": f"skill2workflow-workflow-{action}-0.1.0",
        "workflow_id": workflow_id, "version": version, "status": status, "checksum": checksum, **fields,
    }


def workflow_inventory(workflow_id, version):
    return {
        "schema_version": "skill2workflow-workflow-inventory-0.1.0",
        "summary": {"total": 1, "status_counts": {"published": 1, "deprecated": 0, "other": 0}},
        "versions": [{"workflow_id": workflow_id, "version": version, "status": "published",
                      "aliases": ["production"], "checksum": "a" * 64}],
        "window": {"max_items": 100, "total": 1, "returned": 1, "truncated": False},
    }


def workflow_diff(workflow_id, old_version, new_version, *, production_version, sections=(), added_nodes=()):
    def revision(version, checksum):
        return {"version": version, "status": "published", "checksum": checksum,
                "aliases": ["production"] if production_version == version else []}

    return {
        "schema_version": "skill2workflow-workflow-diff-0.1.0", "workflow_id": workflow_id,
        "from": revision(old_version, "a" * 64), "to": revision(new_version, "b" * 64),
        "changed": bool(sections),
        "changes": {
            "sections": list(sections),
            "workflow_changed": "workflow" in sections, "entry_changed": False, "input_schema_changed": False,
            "policies_changed": False, "other_changed": False,
            "nodes": {"added": list(added_nodes), "removed": [], "changed": []},
            "edges": {"added": [], "removed": [], "changed": []},
        },
    }


def schedule_write(action, *, schedule_id="schedule_hourly_report", workflow_id="workflow_recurring",
                   version="1.0.0", interval=60, next_run_at="2026-08-11T00:00:00+00:00", **result):
    return {
        "schema_version": f"skill2workflow-recurring-schedule-{action}-0.1.0",
        "schedule_id": schedule_id, "workflow_id": workflow_id, "workflow_version": version,
        "status": "active", "enabled": True, "starts_at": "2026-08-11T00:00:00+00:00",
        "interval_seconds": interval, "missed_run_policy": "latest", "next_run_at": next_run_at, **result,
    }


def schedule_deleted(schedule_id):
    return {"schema_version": "skill2workflow-recurring-schedule-delete-0.1.0",
            "schedule_id": schedule_id, "deleted": True}
