import json
import sqlite3
from contextlib import closing
from scripts.skill2workflow_testing.service import approval_workflow, linear_workflow, tool_workflow
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from skill2workflow.control_plane import LocalControlPlane
from unittest.mock import patch

from skill2workflow.dashboard import (
    RUN_DETAIL_SCHEMA_VERSION,
    build_control_snapshot,
    build_control_snapshot_from_control,
    build_recurring_schedule_list_from_store,
    build_recurring_schedule_dispatch_list_from_store,
    build_recurring_schedule_dispatch_page_from_store,
    build_workflow_artifact_report_from_control,
    build_workflow_inventory_from_control,
    build_run_detail,
    build_run_detail_from_control,
    build_run_list,
    build_run_page_from_control,
    build_audit_event_page_from_control,
    build_support_bundle_from_control,
)
from skill2workflow.schedules import RecurringScheduleDispatcher, RecurringScheduleStore
from skill2workflow.telemetry import RuntimeTelemetry


def _commit_snapshot_node(db, run_id, node):
    return db.execute("update run_summaries set current_node=? where run_id=?", (node, run_id)).rowcount


def check_registry_inventory(test, control):
    """Workflow discovery must not depend on parsing an unrelated audit payload."""
    control.publish_workflow(_workflow(version="1.0.0", node_title="private title"))
    with control.store._writer() as db:
        db.execute("update audit_events set payload_json='invalid private audit'")
    inventory = build_workflow_inventory_from_control(control, max_items=1)
    test.assertEqual((inventory["summary"]["total"], inventory["versions"][0]["version"]), (1, "1.0.0"))
    test.assertNotIn("private", json.dumps(inventory))
    with test.assertRaises(ValueError):
        build_control_snapshot_from_control(control, max_items=1)


class DashboardTests(TestCase):
    def test_dispatch_review_builder_emits_the_shared_public_contract(self):
        from skill2workflow.dashboard import build_recurring_schedule_dispatch_review_response
        from skill2workflow.domain.mutations import DispatchReview
        review = {"dispatch_id": "dispatch_001", "schedule_id": "daily", "status": "uncertain",
                  "scheduled_for": "2026-01-01T00:00:00Z", "expected_completed_at": "2026-01-01T00:00:01Z",
                  "reviewed_at": "2026-01-01T00:03:00Z", "outcome": "effect_confirmed", "changed": True}
        report = build_recurring_schedule_dispatch_review_response(review)
        self.assertEqual(DispatchReview.model_validate(report).model_dump(), report)
        self.assertFalse(report["changed"])
        for fields in ({"outcome": ["private-value"]}, {"dispatch_id": "x" * 129}, {"schema_version": "private-value"}):
            with self.subTest(fields=fields):
                with self.assertRaises(ValueError) as caught:
                    build_recurring_schedule_dispatch_review_response({**review, **fields})
                self.assertNotIn("private-value", str(caught.exception))

    def test_workflow_inventory_reads_only_the_registry(self):
        with TemporaryDirectory() as tmp, closing(LocalControlPlane(Path(tmp))) as control:
            check_registry_inventory(self, control)

    def test_workflow_inventory_is_bounded_redacted_and_storage_compatible(self):
        for storage in ("json", "sqlite"):
            with self.subTest(storage=storage), TemporaryDirectory() as tmp:
                control = LocalControlPlane(Path(tmp), storage=storage)
                control.publish_workflow(_workflow(version="1.0.0", node_title="v1"))
                control.publish_workflow(
                    _workflow(version="2.0.0", node_title="private title")
                )
                inventory = build_workflow_inventory_from_control(control, max_items=1)

            self.assertEqual(
                inventory["schema_version"],
                "skill2workflow-workflow-inventory-0.1.0",
            )
            self.assertEqual(inventory["summary"]["total"], 2)
            self.assertEqual(inventory["window"]["returned"], 1)
            self.assertTrue(inventory["window"]["truncated"])
            self.assertEqual(inventory["versions"][0]["version"], "2.0.0")
            self.assertNotIn("private title", json.dumps(inventory))

    def test_run_page_is_filtered_redacted_and_cursor_paged(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow(version="1.0.0", node_title="Start"))
            control.run_published_workflow("workflow_dashboard", "1.0.0")
            control.run_published_workflow("workflow_dashboard", "1.0.0")
            page = build_run_page_from_control(
                control,
                max_items=1,
                status="completed",
                workflow_id="workflow_dashboard",
            )

        self.assertEqual(page["schema_version"], "skill2workflow-run-list-0.2.0")
        self.assertEqual(page["filters"], {"status": "completed", "workflow_id": "workflow_dashboard"})
        self.assertEqual(page["summary"]["total"], 2)
        self.assertEqual(page["window"]["returned"], 1)
        self.assertTrue(page["window"]["has_more"])
        self.assertTrue(page["window"]["next_cursor"])
        self.assertNotIn("context", json.dumps(page, ensure_ascii=False))

    def test_audit_event_page_is_cursor_paged_and_redacted(self):
        with TemporaryDirectory() as tmp:
            control = LocalControlPlane(Path(tmp), storage="sqlite")
            for event_type in ("run_started", "connector_failed", "run_completed"):
                control.store.append_audit(
                    {
                        "type": event_type,
                        "workflow_id": "workflow_private_audit",
                        "workflow_version": "0.1.0",
                        "run_id": "run_private_audit",
                        "timestamp": "2026-08-17T00:00:00Z",
                        "error": "private raw provider error",
                        "connector_metadata": {"secret": "private connector value"},
                    }
                )
            first = build_audit_event_page_from_control(
                control,
                max_items=2,
                workflow_id="workflow_private_audit",
            )
            second = build_audit_event_page_from_control(
                control,
                max_items=2,
                cursor=first["window"]["next_cursor"],
                workflow_id="workflow_private_audit",
            )

        serialized = json.dumps(first, ensure_ascii=False)
        self.assertEqual(first["schema_version"], "skill2workflow-audit-event-list-0.1.0")
        self.assertEqual(first["filters"]["workflow_id"], "workflow_private_audit")
        self.assertEqual([event["sequence"] for event in first["events"]], [2, 3])
        self.assertEqual([event["sequence"] for event in second["events"]], [1])
        self.assertTrue(first["window"]["truncated"])
        self.assertFalse(second["window"]["truncated"])
        self.assertNotIn("private raw provider error", serialized)
        self.assertNotIn("private connector value", serialized)
        self.assertTrue(first["events"][0]["has_error"])

    def test_sqlite_snapshot_projects_legacy_overlays_without_run_documents(self):
        from skill2workflow.visualizer import run_overlay_for_nodes

        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_failing_connector_workflow(version="1.0.0"))
            run = control.run_published_workflow("workflow_connector_failure", "1.0.0")
            with control.executor.store._connection() as connection:
                # Reproduce the pre-snapshot summary table in an existing layout.
                connection.execute("alter table run_summaries rename to old_summaries")
                connection.execute("""create table run_summaries as
                    select run_id, workflow_id, workflow_version, status, current_node,
                           event_count, node_result_count, updated_at, detail_projection_json
                    from old_summaries""")
                connection.execute("create unique index summary_pk on run_summaries(run_id)")
                connection.execute("drop table old_summaries")
            control = LocalControlPlane(state_dir, storage="sqlite")
            with control.executor.store._connection() as connection:
                connection.execute("update runs set state_json = 'unreadable'")

            with patch.object(control, "get_run", side_effect=AssertionError("N+1 run read")):
                for limit in (None, 2):
                    with self.subTest(limit=limit):
                        snapshot = build_control_snapshot_from_control(control, max_items=limit)
                        summary, = snapshot["runs"]
                        related = [event for event in snapshot["audit_events"]
                                   if event.get("run_id") == run["run_id"]]
                        expected = run_overlay_for_nodes(
                            [node["id"] for node in run["workflow"]["nodes"]], run, related
                        )
                        self.assertEqual(summary["node_overlays"], expected)
                        self.assertEqual(summary["event_count"], len(run["events"]))
                        self.assertEqual(summary["node_result_count"], len(run["node_results"]))
                        self.assertNotIn("context", summary)

    def test_full_snapshot_keeps_registry_and_audit_in_one_split_store_read(self):
        from tests.support.sqlite import before_query
        from tests.support.storage_layout import split_layout

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            split_layout(root)
            with closing(LocalControlPlane(root)) as reader, closing(LocalControlPlane(root)) as writer:
                def publish(version):
                    writer.publish_workflow(_workflow(version=version, node_title="Start"))

                publish("1.0.0")
                committed = []
                def between():
                    publish("2.0.0")
                    committed.append(True)
                traced = before_query(reader.store._connection, "select payload_json from audit_events", between)
                with patch.object(reader.store, "_connection", traced):
                    page = build_control_snapshot_from_control(reader)
                self.assertEqual(committed, [True])
                self.assertEqual([r["version"] for r in page["workflows"]], ["1.0.0"])
                self.assertEqual([e["workflow_version"] for e in page["audit_events"]], ["1.0.0"])
                self.assertEqual(build_control_snapshot_from_control(reader)["summary"]["audit_event_count"], 2)

    def test_bounded_snapshot_does_not_call_unbounded_list_paths(self):
        for storage in ("sqlite", "json"):
            with self.subTest(storage=storage), TemporaryDirectory() as tmp:
                state_dir = Path(tmp)
                control = LocalControlPlane(state_dir, storage=storage)
                control.publish_workflow(_workflow(version="1.0.0", node_title="Start v1"))
                control.publish_workflow(_workflow(version="1.1.0", node_title="Start v2"))
                control.run_published_workflow("workflow_dashboard", "1.0.0")
                control.run_published_workflow("workflow_dashboard", "1.1.0")

                def bounded_audit_list(*args, original=control.store.list_audit_events, **kwargs):
                    if kwargs.get("limit") is None:
                        raise AssertionError("unbounded audit read")
                    return original(*args, **kwargs)

                with patch.object(
                    control.store,
                    "list_audit_events",
                    side_effect=bounded_audit_list,
                ), patch.object(
                    control.executor.store,
                    "list",
                    side_effect=AssertionError("unbounded run read"),
                ):
                    snapshot = build_control_snapshot_from_control(control, max_items=1)

            self.assertEqual(snapshot["summary"]["workflow_count"], 2)
            self.assertEqual(snapshot["summary"]["run_count"], 2)
            self.assertEqual(len(snapshot["workflows"]), 1)
            self.assertEqual(len(snapshot["runs"]), 1)
            self.assertEqual(len(snapshot["audit_events"]), 1)
            self.assertTrue(snapshot["window"]["workflows"]["truncated"])
            self.assertTrue(snapshot["window"]["runs"]["truncated"])

    def test_bounded_snapshot_pins_registry_runs_and_audit_to_one_connection(self):
        with TemporaryDirectory() as tmp, closing(LocalControlPlane(Path(tmp))) as control:
            control.publish_workflow(_workflow(version="1.0.0", node_title="Start"))
            control.publish_workflow(_workflow(version="2.0.0", node_title="Start again"))
            previous = build_control_snapshot_from_control(control, max_items=20)
            run_store = control.executor.store
            snapshot_runs = run_store.snapshot_runs

            def commit_during_snapshot(*args, **kwargs):
                with closing(LocalControlPlane(Path(tmp))) as writer:
                    writer.run_published_workflow("workflow_dashboard", "2.0.0")
                return snapshot_runs(*args, **kwargs)

            with patch.object(run_store, "snapshot_runs", side_effect=commit_during_snapshot), \
                    patch.object(control.store._runtime, "connection", wraps=control.store._runtime.connection) as control_open, \
                    patch.object(run_store, "_connection", wraps=run_store._connection) as run_open:
                during = build_control_snapshot_from_control(control, max_items=20)

            self.assertEqual(during, previous)
            control_open.assert_called_once_with()
            run_open.assert_not_called()
            after = build_control_snapshot_from_control(control, max_items=20)
            self.assertEqual(after["summary"]["run_count"], 1)
            run, = after["runs"]
            self.assertTrue(any(event.get("run_id") == run["run_id"] for event in after["audit_events"]))

    def test_snapshot_version_stays_pinned_when_a_writer_commits_between_the_control_and_run_reads(self):
        from skill2workflow.sqlite_lock_probe import _wal_writer

        def check_commit(control, run_id, commit, prime_reads, isolated):
            read_control = control.store.snapshot_window
            limit = prime_reads + 10
            new_node = f"updated_{prime_reads}"
            queries = []

            def node():
                return build_control_snapshot_from_control(control, max_items=limit)["runs"][0]["current_node"]

            def commit_after_control_reads(length):
                window = read_control(length)
                with control.store._connection() as reader:
                    self.assertTrue(reader.in_transaction)
                    version = reader.execute("pragma data_version").fetchone()
                    self.assertEqual(commit(run_id, new_node), 1)
                    self.assertEqual(reader.execute("pragma data_version").fetchone(), version)
                    reader.set_trace_callback(queries.append)
                return window

            before = node()
            if prime_reads == 2:
                self.assertEqual(node(), before)
            with patch.object(control.store, "snapshot_window", side_effect=commit_after_control_reads):
                self.assertEqual(node(), before)
            # The second read builds the page; the third uses it, unless isolation requires a fresh handle.
            projected = any("s.detail_projection_json" in sql for sql in queries)
            self.assertEqual(projected, isolated or prime_reads == 1)
            with control.store._connection() as db:
                db.set_trace_callback(None)
            for _ in range(3):
                self.assertEqual(node(), new_node)

        for isolated in (False, True):
            with self.subTest(isolated=isolated), TemporaryDirectory() as tmp, patch(
                "skill2workflow._sqlite_access._needs_mode_isolation", return_value=isolated
            ), closing(LocalControlPlane(Path(tmp), storage="sqlite")) as control:
                run_id = control.executor.run(_workflow(version="1.0.0", node_title="Start"))["run_id"]
                with _wal_writer(control.store.db_path, _commit_snapshot_node) as commit:
                    for prime_reads in (1, 2):
                        with self.subTest(prime_reads=prime_reads):
                            check_commit(control, run_id, commit, prime_reads, isolated)

    def test_repeated_run_window_is_private_and_changes_only_after_committed_revisions(self):
        with TemporaryDirectory() as tmp, closing(LocalControlPlane(Path(tmp), storage="sqlite")) as control:
            dsl = _workflow(version="1.0.0", node_title="Start")
            state = control.executor.run(dsl)
            def snapshot():
                return build_control_snapshot_from_control(control, max_items=10)
            original = snapshot()
            exposed = snapshot()
            exposed["runs"][0]["node_overlays"]["start"]["audit_event_count"] = 999
            exposed["summary"]["run_status_counts"].clear()
            statements = []
            with control.store._connection() as db:
                db.set_trace_callback(statements.append)
            try:
                self.assertEqual(snapshot(), original)
            finally:
                with control.store._connection() as db:
                    db.set_trace_callback(None)
            self.assertFalse(any("s.detail_projection_json" in sql for sql in statements))
            # A nested snapshot may observe writes that will never commit.
            with self.assertRaises(RuntimeError):
                with control.store._writer() as db, control.store.join_checkpoint(db):
                    db.execute("update run_summaries set current_node='transient' where run_id=?", (state["run_id"],))
                    self.assertEqual(snapshot()["runs"][0]["current_node"], "transient")
                    raise RuntimeError("rollback")
            self.assertEqual(snapshot(), original)
            with control.store._connection() as db:
                db.execute("update run_summaries set current_node='same_connection' where run_id=?", (state["run_id"],))
            self.assertEqual(snapshot()["runs"][0]["current_node"], "same_connection")
            with control.executor.store._connection() as db:
                db.execute("update run_summaries set current_node='other_connection' where run_id=?", (state["run_id"],))
            self.assertEqual(snapshot()["runs"][0]["current_node"], "other_connection")
            # DDL on the same handle changes schema_version but not total_changes or data_version.
            snapshot()
            with control.store._connection() as db:
                db.execute("alter table run_summaries rename to unavailable_summaries")
            with self.assertRaises(sqlite3.OperationalError):
                snapshot()

    def test_oversized_or_mutable_stored_overlays_are_never_retained_across_requests(self):
        with TemporaryDirectory() as tmp, closing(LocalControlPlane(Path(tmp), storage="sqlite")) as control:
            state = control.executor.run(_workflow(version="1.0.0", node_title="Start"))
            for error in ({"unexpected": ["nested"]}, "x" * (1024 * 1024)):
                with self.subTest(kind=type(error).__name__):
                    with control.store._connection() as db:
                        db.execute("update run_summaries set snapshot_errors_json=? where run_id=?",
                                   (json.dumps({"start": error}), state["run_id"]))
                    for _ in range(3):
                        page = build_control_snapshot_from_control(control, max_items=10)
                        node = page["runs"][0]["node_overlays"]["start"]
                        self.assertEqual(node["error"], error)
                        if isinstance(error, dict):
                            node["error"]["unexpected"].append("caller modification")
                    self.assertIsNone(control.executor.store._dashboard_run_window[1])

    def test_bounded_snapshot_reports_total_and_returned_windows(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir)
            control.publish_workflow(_workflow(version="1.0.0", node_title="Start v1"))
            control.publish_workflow(_workflow(version="1.1.0", node_title="Start v2"))
            control.run_published_workflow("workflow_dashboard", "1.0.0")
            control.run_published_workflow("workflow_dashboard", "1.1.0")

            snapshot = build_control_snapshot(state_dir, max_items=1)

        self.assertEqual(snapshot["summary"]["workflow_count"], 2)
        self.assertEqual(snapshot["summary"]["run_count"], 2)
        self.assertGreater(snapshot["summary"]["audit_event_count"], 1)
        self.assertEqual(len(snapshot["workflows"]), 1)
        self.assertEqual(len(snapshot["runs"]), 1)
        self.assertEqual(len(snapshot["audit_events"]), 1)
        self.assertEqual(snapshot["audit_events"][0]["type"], "run_completed")
        self.assertEqual(snapshot["window"]["max_items"], 1)
        self.assertEqual(
            snapshot["window"]["workflows"],
            {"total": 2, "returned": 1, "truncated": True},
        )
        self.assertEqual(
            snapshot["window"]["runs"],
            {"total": 2, "returned": 1, "truncated": True},
        )
        self.assertEqual(
            snapshot["window"]["audit_events"],
            {
                "total": snapshot["summary"]["audit_event_count"],
                "returned": 1,
                "truncated": True,
            },
        )

    def test_bounded_snapshot_rejects_non_positive_or_boolean_limit(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            for value in (0, -1, True):
                with self.subTest(value=value):
                    with self.assertRaisesRegex(ValueError, "max_items"):
                        build_control_snapshot(state_dir, max_items=value)

    def test_build_control_snapshot_summarizes_registry_runs_audit_and_versions(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir)
            control.publish_workflow(_workflow(version="1.0.0", node_title="Start v1"))
            control.publish_workflow(_workflow(version="1.1.0", node_title="Start v2"))
            control.deprecate_workflow("workflow_dashboard", "1.0.0")
            run_state = control.run_published_workflow("workflow_dashboard", "1.1.0")

            snapshot = build_control_snapshot(state_dir)

        self.assertEqual(snapshot["schema_version"], "skill2workflow-control-snapshot-0.1.0")
        self.assertEqual(snapshot["summary"]["workflow_count"], 2)
        self.assertEqual(snapshot["summary"]["run_count"], 1)
        self.assertEqual(snapshot["summary"]["audit_event_count"], 6)
        self.assertEqual(snapshot["summary"]["connector_count"], 3)
        self.assertEqual(snapshot["summary"]["status_counts"], {"deprecated": 1, "published": 1})
        self.assertEqual(snapshot["workflows"][0]["workflow_id"], "workflow_dashboard")
        self.assertEqual(snapshot["runs"][0]["run_id"], run_state["run_id"])
        self.assertEqual(snapshot["runs"][0]["event_count"], len(run_state["events"]))
        self.assertEqual(
            [event["type"] for event in snapshot["audit_events"]],
            [
                "workflow_published",
                "workflow_published",
                "workflow_deprecated",
                "run_started",
                "node_completed",
                "run_completed",
            ],
        )
        comparison = snapshot["version_comparisons"][0]
        self.assertEqual(comparison["workflow_id"], "workflow_dashboard")
        self.assertEqual(comparison["versions"], ["1.0.0", "1.1.0"])
        self.assertTrue(comparison["checksum_changed"])
        self.assertEqual(comparison["node_count_delta"], 0)
        self.assertEqual(comparison["edge_count_delta"], 0)

    def test_version_comparisons_use_published_counts_and_support_older_registry_rows(self):
        with TemporaryDirectory() as tmp:
            control = LocalControlPlane(Path(tmp))
            for version in ("1.0.0", "1.1.0"):
                control.publish_workflow(_workflow(version, "Start " + version))
            updated = _approval_workflow("1.2.0")
            updated["workflow"]["id"] = "workflow_dashboard"
            control.publish_workflow(updated)
            with patch.object(control, "get_workflow", side_effect=AssertionError("full artifact read")):
                whole = build_control_snapshot_from_control(control)["version_comparisons"]
                bounded = build_control_snapshot_from_control(control, max_items=2)["version_comparisons"]
            self.assertEqual([row["versions"] for row in whole],
                             [["1.0.0", "1.1.0"], ["1.1.0", "1.2.0"]])
            self.assertEqual(bounded, whole[-1:])
            self.assertEqual((bounded[0]["node_count_delta"], bounded[0]["edge_count_delta"]), (2, 2))
            with control.store._connection() as db:
                db.execute("delete from workflow_topology_counts where record_key=?",
                           ("workflow_dashboard@1.1.0",))
            with patch.object(control, "get_workflow", wraps=control.get_workflow) as read:
                self.assertEqual(build_control_snapshot_from_control(control)["version_comparisons"], whole)
                read.assert_called_once_with("workflow_dashboard", "1.1.0")
            control.close()

    def test_build_control_snapshot_derives_operator_insights(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir)
            control.publish_workflow(_workflow(version="1.0.0", node_title="Start v1"))
            control.publish_workflow(_workflow(version="1.1.0", node_title="Start v2"))
            control.publish_workflow(_approval_workflow(version="1.0.0"))
            control.publish_workflow(_failing_connector_workflow(version="1.0.0"))

            waiting_run = control.run_published_workflow("workflow_waiting", "1.0.0")
            failed_run = control.run_published_workflow("workflow_connector_failure", "1.0.0")
            snapshot = build_control_snapshot(state_dir)

        waiting_summary = next(run for run in snapshot["runs"] if run["run_id"] == waiting_run["run_id"])
        failed_summary = next(run for run in snapshot["runs"] if run["run_id"] == failed_run["run_id"])
        waiting_overlay = waiting_summary["node_overlays"]["review"]
        connector_overlay = failed_summary["node_overlays"]["call_api"]

        insights = snapshot["operator_insights"]
        self.assertEqual(insights["attention_counts"]["waiting_runs"], 1)
        self.assertEqual(insights["attention_counts"]["failed_runs"], 1)
        self.assertEqual(insights["attention_counts"]["connector_failures"], 1)
        self.assertEqual(insights["attention_counts"]["version_changes"], 1)
        self.assertEqual(insights["connector_event_counts"]["connector_started"], 1)
        self.assertEqual(insights["connector_event_counts"]["connector_failed"], 1)
        self.assertEqual(insights["version_changes"][0]["workflow_id"], "workflow_dashboard")
        self.assertEqual(insights["version_changes"][0]["versions"], ["1.0.0", "1.1.0"])

        self.assertEqual(
            [(item["kind"], item.get("run_id")) for item in insights["attention_items"]],
            [("waiting_run", waiting_run["run_id"]), ("failed_run", failed_run["run_id"]),
             ("connector_failure", failed_run["run_id"])],
        )
        self.assertLessEqual(len(insights["recent_events"]), 5)
        self.assertEqual(insights["recent_events"][-1]["type"], "run_failed")
        self.assertEqual(waiting_overlay["status"], "waiting")
        self.assertEqual(waiting_overlay["current"], True)
        self.assertEqual(waiting_overlay["latest_event_type"], "human_gate_waiting")
        self.assertEqual(connector_overlay["status"], "failed")
        self.assertEqual(connector_overlay["connector_id"], "http")
        self.assertEqual(connector_overlay["connector_status"], "failed")
        self.assertEqual(connector_overlay["attempts"], 1)
        self.assertEqual(connector_overlay["audit_event_count"], 3)
        self.assertNotIn("output", connector_overlay)

    def test_interrupted_run_is_a_distinct_critical_attention_item(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir)
            control.publish_workflow(_workflow(version="1.0.0", node_title="Start"))
            run = control.run_published_workflow("workflow_dashboard", "1.0.0")
            detail = control.get_run(run["run_id"])
            detail["status"] = "interrupted"
            detail["events"].append(
                {
                    "type": "run_interrupted",
                    "node_id": detail["current_node"],
                    "timestamp": "2026-08-11T00:00:00+00:00",
                }
            )
            control.executor.store.save(detail)

            insights = build_control_snapshot(state_dir)["operator_insights"]

        self.assertEqual(insights["attention_counts"]["interrupted_runs"], 1)
        self.assertIn(
            ("interrupted_run", run["run_id"]),
            {
                (item["kind"], item.get("run_id"))
                for item in insights["attention_items"]
            },
        )

    def test_run_detail_is_bounded_and_redacts_context_results_and_errors(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow(version="1.0.0", node_title="Start"))
            run = control.run_published_workflow("workflow_dashboard", "1.0.0")
            detail = control.get_run(run["run_id"])
            detail["context"] = {
                "trigger": {
                    "input": "private-trigger-value",
                    "authorization": "private-auth-value",
                }
            }
            detail["node_results"]["start"]["output"] = "private-output-value"
            detail["events"].append(
                {
                    "type": "connector_failed",
                    "node_id": "start",
                    "timestamp": "2026-08-13T00:00:00+00:00",
                    "error": "private-provider-error",
                    "response": "private-provider-response",
                    "connector_id": {"secret": "nested-provider-secret"},
                }
            )
            for index in range(60):
                detail["events"].append(
                    {
                        "type": "private-event-type",
                        "node_id": "start",
                        "timestamp": f"2026-08-13T00:01:{index:02d}+00:00",
                        "secret": "private-event-value",
                    }
                )
            control.executor.store.save(detail)

            projected = build_run_detail(state_dir, run["run_id"], storage="sqlite")

        self.assertEqual(projected["schema_version"], RUN_DETAIL_SCHEMA_VERSION)
        self.assertEqual(projected["run"]["run_id"], run["run_id"])
        self.assertEqual(projected["window"], {
            "max_events": 50,
            "total": 64,
            "returned": 50,
            "truncated": True,
        })
        self.assertEqual(len(projected["events"]), 50)
        self.assertTrue(all("secret" not in event for event in projected["events"]))
        self.assertTrue(all("error" not in event for event in projected["events"]))
        self.assertNotIn("context", projected["run"])
        self.assertNotIn("output", json.dumps(projected, ensure_ascii=False))
        serialized = json.dumps(projected, ensure_ascii=False)
        for private_value in (
            "private-trigger-value",
            "private-auth-value",
            "private-output-value",
            "private-provider-error",
            "private-provider-response",
            "private-event-value",
            "nested-provider-secret",
        ):
            self.assertNotIn(private_value, serialized)
        self.assertIn("has_error", projected["run"]["node_overlays"]["start"])

    def test_run_detail_rejects_nested_values_in_persisted_operator_fields(self):
        with TemporaryDirectory() as tmp:
            control = LocalControlPlane(Path(tmp))
            control.publish_workflow(_workflow(version="1.0.0", node_title="Start"))
            run_id = control.run_published_workflow("workflow_dashboard", "1.0.0")["run_id"]
            with control.executor.store._connection() as db:
                value, = db.execute("SELECT detail_projection_json FROM run_summaries WHERE run_id=?", (run_id,)).fetchone()
                projection = json.loads(value)
                node = projection["node_ids"][0]
                projection["node_overlays"].setdefault(node, {})["connector_id"] = {"private": "fixture"}
                db.execute("UPDATE run_summaries SET detail_projection_json=? WHERE run_id=?", (json.dumps(projection), run_id))
            with self.assertRaisesRegex(ValueError, "^run detail projection is invalid$"):
                build_run_detail_from_control(control, run_id)

    def test_run_detail_reads_only_the_bounded_audit_tail(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow(version="1.0.0", node_title="Start"))
            run = control.run_published_workflow("workflow_dashboard", "1.0.0")
            original = control.store.list_audit_events

            def bounded_audit_list(*args, **kwargs):
                if kwargs.get("limit") is None:
                    raise AssertionError("run detail loaded the full audit history")
                return original(*args, **kwargs)

            with patch.object(
                control.store, "list_audit_events", side_effect=bounded_audit_list
            ):
                projected = build_run_detail_from_control(control, run["run_id"])

        self.assertEqual(projected["window"]["max_events"], 50)

    def test_sqlite_run_detail_uses_compact_projection_without_state_json(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow(version="1.0.0", node_title="Start"))
            run = control.run_published_workflow("workflow_dashboard", "1.0.0")
            expected_event_count = len(control.get_run(run["run_id"])["events"])
            with control.executor.store._connection() as connection:
                connection.execute(
                    "update runs set state_json = ? where run_id = ?",
                    ("not-json", run["run_id"]),
                )

            projected = build_run_detail(state_dir, run["run_id"], storage="sqlite")

        self.assertEqual(projected["run"]["run_id"], run["run_id"])
        self.assertEqual(projected["run"]["status"], "completed")
        self.assertEqual(projected["window"]["total"], expected_event_count)
        self.assertIn("start", projected["run"]["node_overlays"])

    def test_run_list_is_bounded_and_redacted(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow(version="1.0.0", node_title="Start"))
            first = control.run_published_workflow("workflow_dashboard", "1.0.0")
            second = control.run_published_workflow("workflow_dashboard", "1.0.0")
            state = control.get_run(first["run_id"])
            state["context"] = {"private_input": "private-list-input"}
            state["node_results"]["start"]["output"] = "private-list-output"
            control.executor.store.save(state)

            projected = build_run_list(state_dir, storage="sqlite", max_items=1)

        self.assertEqual(projected["schema_version"], "skill2workflow-run-list-0.1.0")
        self.assertEqual(projected["summary"]["total"], 2)
        self.assertEqual(sum(projected["summary"]["status_counts"].values()), 2)
        self.assertEqual(projected["window"], {
            "max_items": 1,
            "total": 2,
            "returned": 1,
            "truncated": True,
        })
        self.assertEqual(len(projected["runs"]), 1)
        self.assertEqual(
            set(projected["runs"][0]),
            {
                "run_id",
                "workflow_id",
                "workflow_version",
                "status",
                "current_node",
                "event_count",
                "node_result_count",
            },
        )
        serialized = json.dumps(projected, ensure_ascii=False)
        self.assertNotIn("private-list-input", serialized)
        self.assertNotIn("private-list-output", serialized)
        self.assertNotIn("context", serialized)
        self.assertNotEqual(projected["runs"][0]["run_id"], "")
        self.assertIn(projected["runs"][0]["run_id"], {first["run_id"], second["run_id"]})

    def test_recurring_schedule_list_is_bounded_and_excludes_trigger_input(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            store = RecurringScheduleStore(state_dir)
            store.add(_recurring_schedule_definition("schedule_active", enabled=True))
            store.add(_recurring_schedule_definition("schedule_disabled", enabled=False))

            with patch.object(store, "list", side_effect=AssertionError("unbounded schedule read")):
                projected = build_recurring_schedule_list_from_store(store, max_items=1)

        self.assertEqual(
            projected["schema_version"],
            "skill2workflow-recurring-schedule-list-0.1.0",
        )
        self.assertEqual(projected["summary"], {
            "total": 2,
            "status_counts": {"active": 1, "disabled": 1, "other": 0},
        })
        self.assertEqual(projected["window"], {
            "max_items": 1,
            "total": 2,
            "returned": 1,
            "truncated": True,
        })
        self.assertEqual(len(projected["schedules"]), 1)
        self.assertEqual(
            set(projected["schedules"][0]),
            {
                "schedule_id", "workflow_id", "workflow_version", "status", "enabled",
                "starts_at", "next_run_at", "interval_seconds", "missed_run_policy",
                "last_scheduled_for", "last_run_id", "last_trigger_id",
            },
        )
        serialized = json.dumps(projected, ensure_ascii=False)
        self.assertNotIn("private-schedule-input", serialized)
        self.assertNotIn("idempotency_key_prefix", serialized)

    def test_recurring_schedule_projection_uses_compact_store_summary(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            store = RecurringScheduleStore(state_dir)
            store.add(
                _recurring_schedule_definition(
                    "schedule_compact", enabled=True, input_value="private-schedule-input"
                )
            )
            with store._connection() as connection:
                connection.execute(
                    "update recurring_schedules set definition_json = ? where schedule_id = ?",
                    ("not-json", "schedule_compact"),
                )

            projected = build_recurring_schedule_list_from_store(store, max_items=1)

        self.assertEqual(projected["summary"]["total"], 1)
        self.assertEqual(projected["schedules"][0]["schedule_id"], "schedule_compact")

    def test_recurring_dispatch_list_is_bounded_and_excludes_lease_or_input_values(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow(version="1.0.0", node_title="Start"))
            store = RecurringScheduleStore(state_dir)
            store.add(
                _recurring_schedule_definition(
                    "schedule_dispatch", enabled=True,
                    input_value="private-dispatch-input",
                )
            )
            dispatcher = RecurringScheduleDispatcher(
                state_dir, owner_id="private-dispatch-owner", lease_seconds=30
            )
            self.assertTrue(dispatcher.try_acquire(now_epoch=1000))
            dispatcher.dispatch_due("2026-08-11T00:00:00Z", now_epoch=1001)

            with patch.object(
                store,
                "list_dispatches",
                side_effect=AssertionError("unbounded dispatch read"),
            ):
                projected = build_recurring_schedule_dispatch_list_from_store(
                    store, max_items=1
                )

        self.assertEqual(
            projected["schema_version"],
            "skill2workflow-recurring-schedule-dispatch-list-0.1.0",
        )
        self.assertEqual(projected["summary"]["total"], 1)
        self.assertEqual(projected["window"]["returned"], 1)
        self.assertEqual(
            set(projected["dispatches"][0]),
            {
                "dispatch_id", "schedule_id", "scheduled_for", "status",
                "coalesced_occurrences", "run_id", "trigger_id", "error_type",
                "completed_at",
            },
        )
        serialized = json.dumps(projected, ensure_ascii=False)
        self.assertNotIn("private-dispatch-input", serialized)

    def test_recurring_dispatch_page_is_cursor_paged_and_redacted(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow(version="1.0.0", node_title="Start"))
            store = RecurringScheduleStore(state_dir)
            for schedule_id in ("schedule_page_a", "schedule_page_b", "schedule_page_c"):
                store.add(
                    _recurring_schedule_definition(
                        schedule_id, enabled=True, input_value="private-page-input"
                    )
                )
            dispatcher = RecurringScheduleDispatcher(
                state_dir, owner_id="private-page-owner", lease_seconds=30
            )
            self.assertTrue(dispatcher.try_acquire(now_epoch=1000))
            dispatcher.dispatch_due("2026-08-11T00:01:00Z", now_epoch=1001)
            first = build_recurring_schedule_dispatch_page_from_store(store, max_items=2)
            second = build_recurring_schedule_dispatch_page_from_store(
                store, max_items=2, cursor=first["window"]["next_cursor"]
            )

        self.assertEqual(
            first["schema_version"],
            "skill2workflow-recurring-schedule-dispatch-page-0.1.0",
        )
        self.assertEqual(first["summary"]["total"], 3)
        self.assertEqual(first["window"]["returned"], 2)
        self.assertTrue(first["window"]["has_more"])
        self.assertTrue(first["window"]["next_cursor"])
        self.assertEqual(second["window"]["returned"], 1)
        self.assertFalse(second["window"]["has_more"])
        serialized = json.dumps(first, ensure_ascii=False)
        self.assertNotIn("private-page-input", serialized)
        self.assertNotIn("private-dispatch-owner", serialized)
        self.assertNotIn("claim_expires_at", serialized)

    def test_remote_workflow_artifact_report_is_bounded_and_reuses_fixed_contract(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow(version="1.0.0", node_title="Private title"))
            workflows_dir = state_dir / "workflows"
            for index in range(5):
                (workflows_dir / f"orphan-{index}.json").write_text("{}", encoding="utf-8")

            projected = build_workflow_artifact_report_from_control(control, max_issues=2)

        self.assertEqual(
            projected["schema_version"],
            "skill2workflow-workflow-artifact-report-0.1.0",
        )
        self.assertEqual(projected["status"], "attention")
        self.assertEqual(projected["summary"]["issue_count"], 5)
        self.assertEqual(len(projected["issues"]), 2)
        self.assertTrue(projected["summary"]["truncated"])
        self.assertNotIn("Private title", json.dumps(projected, ensure_ascii=False))

    def test_support_bundle_is_fixed_and_redacted(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow(version="1.0.0", node_title="Start"))
            run = control.run_published_workflow("workflow_dashboard", "1.0.0")
            state = control.get_run(run["run_id"])
            state["context"] = {"private_input": "private-bundle-input"}
            state["node_results"]["start"]["output"] = "private-bundle-output"
            control.executor.store.save(state)
            RecurringScheduleStore(state_dir)
            bundle = build_support_bundle_from_control(
                control,
                RuntimeTelemetry(state_dir, monotonic=lambda: 2.0),
                service_status="ready",
                ready=True,
                scheduler_lease_owned=False,
            )

        self.assertEqual(bundle["schema_version"], "skill2workflow-support-bundle-0.1.0")
        self.assertEqual(
            set(bundle), {"schema_version", "service", "run_list", "observability"}
        )
        self.assertEqual(bundle["service"]["storage"], "sqlite")
        self.assertEqual(bundle["run_list"]["summary"]["total"], 1)
        self.assertEqual(bundle["observability"]["service_status"], "ready")
        self.assertIn("support_bundle", bundle["observability"]["http_requests"])
        self.assertNotIn("recurring_schedule_create", bundle["observability"]["http_requests"])
        self.assertNotIn("recurring_schedule_update", bundle["observability"]["http_requests"])
        self.assertNotIn("recurring_schedule_patch", bundle["observability"]["http_requests"])
        self.assertNotIn("recurring_schedule_delete", bundle["observability"]["http_requests"])
        serialized = json.dumps(bundle, ensure_ascii=False)
        self.assertNotIn("private-bundle-input", serialized)
        self.assertNotIn("private-bundle-output", serialized)
        self.assertNotIn("context", serialized)


def _workflow(version: str, node_title: str):
    return linear_workflow('workflow_dashboard', 'dashboard', version, start_title=node_title)


def _recurring_schedule_definition(
    schedule_id: str, enabled: bool, input_value: str = "private-schedule-input"
):
    return {
        "schema_version": "skill2workflow-schedule-0.2.0",
        "schedule": {
            "id": schedule_id,
            "workflow_id": "workflow_dashboard",
            "version": "1.0.0",
            "starts_at": "2026-08-11T00:00:00Z",
            "interval_seconds": 60,
            "missed_run_policy": "latest",
            "enabled": enabled,
        },
        "trigger": {
            "idempotency_key_prefix": schedule_id,
            "input": {"private": input_value},
        },
    }


def _approval_workflow(version: str):
    return approval_workflow('workflow_waiting', 'waiting', version)


def _failing_connector_workflow(version: str):
    return tool_workflow(version, "workflow_connector_failure", "connector-failure", "call_api", "Call API", {
        "id": "http", "kind": "http", "request": {"method": "POST", "url": "ftp://example.test/not-called"},
    })
