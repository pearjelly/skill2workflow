import io
import json
import sqlite3
import subprocess
import sys
from scripts.skill2workflow_testing.service import linear_workflow
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tests.support.smoke import check_workspace_smoke
from tests.support.sqlite import before_query
from tests.support.state import cancellation_workflow
from tests.support.storage_layout import split_layout
from skill2workflow._sqlite_access import sqlite_connection
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.schedules import RecurringScheduleStore
from skill2workflow.telemetry import (
    TELEMETRY_EVENT_SCHEMA_VERSION,
    OperationalEventLogger,
    RuntimeTelemetry,
)


class RuntimeTelemetryTests(TestCase):
    def test_scrape_observes_one_commit_across_workflow_and_run_counts(self):
        with TemporaryDirectory() as tmp, closing(LocalControlPlane(Path(tmp))) as control:
            control.publish_workflow(_workflow())
            control.run_published_workflow("workflow_private_customer_48392", "0.1.0")
            RecurringScheduleStore(Path(tmp))
            telemetry = RuntimeTelemetry(Path(tmp))
            render = dict(service_status="ready", ready=True, scheduler_lease_owned=False)

            def reclassify():
                # A separate process owns the WAL writer, including on macOS
                # builds that cannot safely mix SQLite open modes in-process.
                subprocess.run([sys.executable, "-c", """
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    db.execute("update workflow_versions set status='deprecated'")
    db.execute("update runs set status='interrupted'")
""", str(control.store.db_path)], check=True, timeout=5)

            mid_read = before_query(sqlite_connection, "from runs group by status", reclassify)
            with patch("skill2workflow.telemetry.sqlite_connection", mid_read):
                before = telemetry.render(**render)
            after = telemetry.render(**render)

            self.assertIn('skill2workflow_workflows{status="published"} 1', before)
            self.assertIn('skill2workflow_runs{status="completed"} 1', before)
            self.assertIn('skill2workflow_workflows{status="deprecated"} 1', after)
            self.assertIn('skill2workflow_runs{status="interrupted"} 1', after)

    def test_split_workspace_reports_all_three_physical_stores(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            split_layout(root)
            with closing(LocalControlPlane(root)) as control:
                control.publish_workflow(_workflow())
                control.run_published_workflow("workflow_private_customer_48392", "0.1.0")
                RecurringScheduleStore(root).add(_schedule())
                aggregate = RuntimeTelemetry(root).aggregate(
                    service_status="ready", ready=True, scheduler_lease_owned=False,
                )
            self.assertEqual(aggregate["workflow_status_counts"]["published"], 1)
            self.assertEqual(aggregate["run_status_counts"]["completed"], 1)
            self.assertGreater(aggregate["audit_event_count"], 0)
            self.assertEqual(aggregate["recurring_schedule_count"], 1)
            self.assertFalse((root / "state.sqlite3").exists())

    def test_recurring_dispatch_mode_is_independent_of_readiness_and_lease(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            LocalControlPlane(state_dir, storage="sqlite")
            RecurringScheduleStore(state_dir)
            telemetry = RuntimeTelemetry(state_dir)
            for enabled, ready, lease in ((False, True, True), (False, False, False), (True, False, False)):
                with self.subTest(enabled=enabled, ready=ready, lease=lease):
                    rendered = telemetry.render(service_status="ready" if ready else "starting", ready=ready,
                                                scheduler_lease_owned=lease, recurring_dispatch_enabled=enabled)
                    self.assertIn(f"skill2workflow_recurring_dispatch_enabled {int(enabled)}\n", rendered)
                    self.assertIn(f"skill2workflow_service_ready {int(ready)}\n", rendered)
                    self.assertIn(f"skill2workflow_scheduler_lease_owned {int(lease)}\n", rendered)
            default = telemetry.render(service_status="ready", ready=True, scheduler_lease_owned=True)
            self.assertIn("skill2workflow_recurring_dispatch_enabled 1\n", default)
            self.assertNotIn("recurring_dispatch_enabled", telemetry.aggregate(
                service_status="ready", ready=True, scheduler_lease_owned=True,
            ))

    def test_deadline_backlog_is_bounded_and_uses_only_eligible_index_rows(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir, storage="sqlite")
            RecurringScheduleStore(state_dir)
            store = control.executor.store
            now = datetime(2026, 8, 13, tzinfo=timezone.utc)
            due = {"status": "waiting", "execution": {"workflow_deadline_at": now.isoformat()},
                   "context": {"input": "private-deadline-payload"}}
            store.save(dict(due, run_id="run_private_due"))
            store.save(dict(due, run_id="run_private_cancelling"))
            store.save(dict(due, run_id="run_private_future",
                            execution={"workflow_deadline_at": "2026-08-13T00:00:00.000001+00:00"}))
            store.save(dict(due, run_id="run_private_terminal", status="failed", error_code="workflow_timeout"))
            with store._connection() as connection:
                connection.execute(
                    "insert into run_cancellations values (?, ?, ?, ?)",
                    ("run_private_cancelling", now.isoformat(), "requested", ""),
                )
            telemetry = RuntimeTelemetry(state_dir, now=lambda: now)
            with patch("skill2workflow.storage._decode_sqlite_run_state", side_effect=AssertionError("loaded state")):
                metrics = telemetry.render(service_status="ready", ready=True, scheduler_lease_owned=False)
            self.assertIn("skill2workflow_workflow_deadline_due_runs 1\n", metrics)
            self.assertNotIn("run_private", metrics)
            self.assertNotIn("private-deadline-payload", metrics)
            for index in range(258):
                store.save(dict(due, run_id=f"run_private_bulk_{index}"))
            metrics = telemetry.render(service_status="ready", ready=True, scheduler_lease_owned=True)
            self.assertIn("skill2workflow_workflow_deadline_due_runs 257\n", metrics)
            # A read-only scrape must not infer an empty queue for a pre-index workspace.
            with store._connection() as connection:
                connection.execute("drop table run_deadline_index")
            metrics = telemetry.render(service_status="starting", ready=False, scheduler_lease_owned=False)
            self.assertNotIn("skill2workflow_workflow_deadline_due_runs", metrics)

    def test_deadline_sweep_age_uses_monotonic_time_since_success(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            LocalControlPlane(state_dir, storage="sqlite")
            RecurringScheduleStore(state_dir)
            tick = [10.0]
            telemetry = RuntimeTelemetry(state_dir, monotonic=lambda: tick[0])
            tick[0] = 15.0
            metrics = telemetry.render(service_status="ready", ready=True, scheduler_lease_owned=True)
            self.assertIn("skill2workflow_workflow_deadline_sweep_age_seconds 5.000\n", metrics)
            telemetry.observe_workflow_deadline_sweep_completed()
            tick[0] = 17.25
            metrics = telemetry.render(service_status="ready", ready=True, scheduler_lease_owned=True)
            self.assertIn("skill2workflow_workflow_deadline_sweep_age_seconds 2.250\n", metrics)
            aggregate = telemetry.aggregate(service_status="ready", ready=True, scheduler_lease_owned=True)
            self.assertNotIn("workflow_deadline_sweep_age_seconds", aggregate)

    def test_inflight_request_gauge_is_live_route_free_and_excludes_scrape(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            LocalControlPlane(state_dir, storage="sqlite")
            RecurringScheduleStore(state_dir)
            telemetry = RuntimeTelemetry(state_dir)

            self.assertFalse(telemetry.begin_request("metrics"))
            self.assertEqual(telemetry.inflight_requests(), 0)
            tracked = telemetry.begin_request("workflow_trigger")
            self.assertTrue(tracked)
            rendered = telemetry.render(
                service_status="ready",
                ready=True,
                scheduler_lease_owned=False,
            )
            self.assertIn(
                "skill2workflow_service_inflight_requests 1",
                rendered,
            )

            telemetry.end_request(tracked)
            telemetry.end_request(False)
            self.assertEqual(telemetry.inflight_requests(), 0)
            rendered = telemetry.render(
                service_status="ready",
                ready=True,
                scheduler_lease_owned=False,
            )
            self.assertIn(
                "skill2workflow_service_inflight_requests 0",
                rendered,
            )

    def test_scheduler_dispatch_gauge_is_live_and_route_free(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            LocalControlPlane(state_dir, storage="sqlite")
            RecurringScheduleStore(state_dir)
            telemetry = RuntimeTelemetry(state_dir)

            tracked = telemetry.begin_scheduler_dispatch()
            self.assertTrue(tracked)
            rendered = telemetry.render(
                service_status="draining",
                ready=False,
                scheduler_lease_owned=True,
            )
            self.assertIn(
                "skill2workflow_scheduler_dispatch_inflight 1",
                rendered,
            )

            telemetry.end_scheduler_dispatch(tracked)
            self.assertEqual(telemetry.inflight_scheduler_dispatches(), 0)
            rendered = telemetry.render(
                service_status="draining",
                ready=False,
                scheduler_lease_owned=True,
            )
            self.assertIn(
                "skill2workflow_scheduler_dispatch_inflight 0",
                rendered,
            )

    def test_cancelled_runs_have_a_fixed_aggregate_status(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_waiting_workflow())
            waiting = control.run_published_workflow("workflow_waiting", "0.1.0")
            control.cancel_published_run(waiting["run_id"])
            RecurringScheduleStore(state_dir)

            rendered = RuntimeTelemetry(state_dir).render(
                service_status="ready",
                ready=True,
                scheduler_lease_owned=False,
            )

        self.assertIn('skill2workflow_runs{status="cancelled"} 1', rendered)
        self.assertNotIn('skill2workflow_runs{status="other"} 1', rendered)

    def test_metrics_are_aggregate_low_cardinality_and_private_value_free(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow())
            control.trigger_workflow(
                {
                    "workflow_id": "workflow_private_customer_48392",
                    "version": "0.1.0",
                    "source": "telemetry-test",
                    "idempotency_key": "private-idempotency-value",
                    "input": {"customer": "private-customer-value"},
                }
            )
            RecurringScheduleStore(state_dir).add(_schedule())
            telemetry = RuntimeTelemetry(state_dir, monotonic=lambda: 15.25)
            telemetry.observe_http("workflow_trigger", 200)
            telemetry.observe_http("control_snapshot", 200)
            telemetry.observe_http("audit_consistency", 200)
            telemetry.observe_http("recurring_schedule_dispatch_list", 200)
            telemetry.observe_http("recurring_schedule_dispatch_page", 200)
            telemetry.observe_http("recurring_schedule_dispatch_review", 200)
            telemetry.observe_http("recurring_schedule_update", 200)
            telemetry.observe_http("recurring_schedule_patch", 200)
            telemetry.observe_http("recurring_schedule_delete", 200)
            telemetry.observe_http("workflow_artifact_report", 200)
            telemetry.observe_http("backup_readiness", 200)
            telemetry.observe_http("retention_readiness", 200)
            telemetry.observe_http("operational_readiness", 200)
            telemetry.observe_http("audit_integrity", 200)
            telemetry.observe_http("runtime_info", 200)
            telemetry.observe_http("workflow_release", 200)
            telemetry.observe_http("workflow_release_target_review", 200)
            telemetry.observe_http("workflow_promotion", 200)
            telemetry.observe_http("workflow_deprecation", 200)
            telemetry.observe_http("workflow_inventory", 200)
            telemetry.observe_http("workflow_diff", 200)
            telemetry.observe_http("support_bundle", 200)
            telemetry.observe_http("run_list", 200)
            telemetry.observe_http("run_detail", 200)
            telemetry.observe_http("run_resume", 409)
            telemetry.observe_http("unknown-private-route", 418)

            rendered = telemetry.render(
                service_status="ready",
                ready=True,
                scheduler_lease_owned=True,
            )

        for line in (
            "skill2workflow_service_ready 1",
            "skill2workflow_scheduler_lease_owned 1",
            'skill2workflow_workflows{status="published"} 1',
            'skill2workflow_runs{status="completed"} 1',
            "skill2workflow_audit_events 4",
            "skill2workflow_recurring_schedules 1",
            'skill2workflow_http_requests_total{route="workflow_trigger",status_class="2xx"} 1',
            'skill2workflow_http_requests_total{route="control_snapshot",status_class="2xx"} 1',
            'skill2workflow_http_requests_total{route="recurring_schedule_list",status_class="2xx"} 0',
            'skill2workflow_http_requests_total{route="recurring_schedule_create",status_class="2xx"} 0',
            'skill2workflow_http_requests_total{route="recurring_schedule_action",status_class="2xx"} 0',
            'skill2workflow_http_requests_total{route="recurring_schedule_update",status_class="2xx"} 1',
            'skill2workflow_http_requests_total{route="recurring_schedule_patch",status_class="2xx"} 1',
            'skill2workflow_http_requests_total{route="recurring_schedule_delete",status_class="2xx"} 1',
            'skill2workflow_http_requests_total{route="recurring_schedule_dispatch_list",status_class="2xx"} 1',
            'skill2workflow_http_requests_total{route="recurring_schedule_dispatch_page",status_class="2xx"} 1',
            'skill2workflow_http_requests_total{route="recurring_schedule_dispatch_review",status_class="2xx"} 1',
            'skill2workflow_http_requests_total{route="workflow_artifact_report",status_class="2xx"} 1',
            'skill2workflow_http_requests_total{route="backup_readiness",status_class="2xx"} 1',
            'skill2workflow_http_requests_total{route="retention_readiness",status_class="2xx"} 1',
            'skill2workflow_http_requests_total{route="operational_readiness",status_class="2xx"} 1',
            'skill2workflow_http_requests_total{route="audit_integrity",status_class="2xx"} 1',
            'skill2workflow_http_requests_total{route="runtime_info",status_class="2xx"} 1',
            'skill2workflow_http_requests_total{route="workflow_release",status_class="2xx"} 1',
            'skill2workflow_http_requests_total{route="workflow_release_target_review",status_class="2xx"} 1',
            'skill2workflow_http_requests_total{route="workflow_promotion",status_class="2xx"} 1',
            'skill2workflow_http_requests_total{route="workflow_deprecation",status_class="2xx"} 1',
            'skill2workflow_http_requests_total{route="workflow_inventory",status_class="2xx"} 1',
            'skill2workflow_http_requests_total{route="workflow_diff",status_class="2xx"} 1',
            'skill2workflow_http_requests_total{route="support_bundle",status_class="2xx"} 1',
            'skill2workflow_http_requests_total{route="run_list",status_class="2xx"} 1',
            'skill2workflow_http_requests_total{route="run_detail",status_class="2xx"} 1',
            'skill2workflow_http_requests_total{route="run_resume",status_class="4xx"} 1',
            'skill2workflow_http_requests_total{route="unknown",status_class="4xx"} 1',
        ):
            self.assertIn(line, rendered)
        self.assertTrue(rendered.endswith("\n"))
        for forbidden in (
            "workflow_private_customer_48392",
            "private-idempotency-value",
            "private-customer-value",
            "unknown-private-route",
            str(state_dir),
        ):
            self.assertNotIn(forbidden, rendered)

    def test_aggregate_support_bundle_contract_is_fixed_and_value_free(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow())
            control.trigger_workflow(
                {
                    "workflow_id": "workflow_private_customer_48392",
                    "version": "0.1.0",
                    "source": "support-bundle-test",
                    "idempotency_key": "private-idempotency-value",
                    "input": {"customer": "private-customer-value"},
                }
            )
            RecurringScheduleStore(state_dir)
            telemetry = RuntimeTelemetry(state_dir, monotonic=lambda: 4.0)
            aggregate = telemetry.aggregate(
                service_status="ready",
                ready=True,
                scheduler_lease_owned=False,
            )

        self.assertEqual(
            set(aggregate),
            {
                "service_status",
                "ready",
                "scheduler_lease_owned",
                "uptime_seconds",
                "workflow_status_counts",
                "run_status_counts",
                "dispatch_status_counts",
                "audit_event_count",
                "recurring_schedule_count",
                "http_requests",
            },
        )
        self.assertEqual(
            set(aggregate["http_requests"]),
            {
                "health",
                "readiness",
                "metrics",
                "control_snapshot",
                "recurring_schedule_list",
                "recurring_schedule_create",
                "recurring_schedule_action",
                "recurring_schedule_update",
                "recurring_schedule_patch",
                "recurring_schedule_delete",
                "recurring_schedule_dispatch_list",
                "recurring_schedule_dispatch_page",
                "recurring_schedule_dispatch_review",
                "recurring_schedule_dispatch_run_review",
                "recurring_schedule_edit_state",
                "recurring_schedule_update_receipt",
                "workflow_artifact_report",
                "backup_readiness",
                "backup_inventory",
                "backup_inventory_page",
                "backup_retention_plan",
                "retention_readiness",
                "operational_readiness",
                "audit_integrity",
                "runtime_info",
                "audit_consistency",
                "support_bundle",
                "run_list",
                "run_page",
                "run_detail",
                "workflow_trigger",
                "run_cancel",
                "trigger_receipt",
                "trigger_run_review",
                "audit_event_list",
                "workflow_release",
                "workflow_release_target_review",
                "workflow_promotion",
                "workflow_deprecation",
                "workflow_inventory",
                "workflow_diff",
                "workflow_explanation",
                "workflow_preflight",
                "run_resume",
                "run_approval",
                "workspace_access",
                "run_vote",
                "run_event_stream",
                "job_detail",
                "workflow_definition",
                "run_signal",
                "run_checkpoint",
                "workflow_release_preflight",
                "draft_input_preflight",
                "workflow_validation",
                "graph_export",
                "graph_import",
                "skill_compile",
                "unknown",
            },
        )
        serialized = json.dumps(aggregate, ensure_ascii=False)
        for forbidden in (
            "workflow_private_customer_48392",
            "private-idempotency-value",
            "private-customer-value",
            str(state_dir),
        ):
            self.assertNotIn(forbidden, serialized)

    def test_operational_events_have_strict_allowlisted_ndjson_shapes(self):
        stream = io.StringIO()

        def fixed_now():
            return datetime(2026, 8, 11, 0, 0, tzinfo=timezone.utc)

        logger = OperationalEventLogger(stream=stream, now=fixed_now)

        logger.lifecycle("ready")
        logger.request_completed(
            method="POST-with-private-suffix",
            route="/webhooks/private-workflow/value",
            status_code=201,
            duration_ms=12.7,
        )
        events = [json.loads(line) for line in stream.getvalue().splitlines()]

        self.assertEqual(
            set(events[0]),
            {"schema_version", "timestamp", "event_type", "service", "status"},
        )
        self.assertEqual(events[0]["schema_version"], TELEMETRY_EVENT_SCHEMA_VERSION)
        self.assertEqual(events[0]["status"], "ready")
        self.assertEqual(
            set(events[1]),
            {
                "schema_version",
                "timestamp",
                "event_type",
                "service",
                "method",
                "route",
                "status_code",
                "status_class",
                "duration_ms",
            },
        )
        self.assertEqual(events[1]["method"], "OTHER")
        self.assertEqual(events[1]["route"], "unknown")
        self.assertNotIn("private", stream.getvalue())

    def test_unknown_persisted_statuses_collapse_into_other_without_leaking(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow())
            control.trigger_workflow(
                {
                    "workflow_id": "workflow_private_customer_48392",
                    "version": "0.1.0",
                    "idempotency_key": "unknown-status-test",
                }
            )
            RecurringScheduleStore(state_dir)
            with closing(sqlite3.connect(control.store.db_path)) as connection, connection:
                connection.execute(
                    "update workflow_versions set status = ?",
                    ("private-workflow-status-49382",),
                )
            with closing(sqlite3.connect(control.executor.store.db_path)) as connection, connection:
                connection.execute(
                    "update runs set status = ?",
                    ("private-run-status-49382",),
                )

            rendered = RuntimeTelemetry(state_dir).render(
                service_status="ready",
                ready=True,
                scheduler_lease_owned=False,
            )

        self.assertIn('skill2workflow_workflows{status="other"} 1', rendered)
        self.assertIn('skill2workflow_runs{status="other"} 1', rendered)
        self.assertNotIn("private-workflow-status-49382", rendered)
        self.assertNotIn("private-run-status-49382", rendered)

    def test_real_process_observability_smoke_proves_auth_metrics_and_logs(self):
        check_workspace_smoke(self, "observability_smoke.py", 20, required=(
            "unauthenticated_metrics_denied",
            "authenticated_metrics_exported",
            "aggregate_state_visible",
            "inflight_request_gauge_visible",
            "low_cardinality_labels",
            "private_values_absent",
            "structured_lifecycle_logs",
        ))


def _workflow():
    return linear_workflow('workflow_private_customer_48392', 'Private telemetry fixture')


def _schedule():
    return {
        "schema_version": "skill2workflow-schedule-0.2.0",
        "schedule": {
            "id": "schedule_private_customer_48392",
            "workflow_id": "workflow_private_customer_48392",
            "version": "0.1.0",
            "starts_at": "2099-01-01T00:00:00+00:00",
            "interval_seconds": 3600,
            "missed_run_policy": "latest",
        },
        "trigger": {"input": {}},
    }


def _waiting_workflow():
    return cancellation_workflow("workflow_waiting", "Waiting telemetry fixture")
