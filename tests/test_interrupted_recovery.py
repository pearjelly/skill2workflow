import json
import sqlite3
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.skill2workflow_testing.service import recovery_gate, recovery_workflow
from tests.support.smoke import check_workspace_smoke
from tests.support.state import StateWorkspaceTestCase

from skill2workflow.backup import (
    create_state_backup,
    inspect_state_backup_readiness,
    restore_state_backup,
    verify_state_backup,
)
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.schedules import RecurringScheduleStore
from skill2workflow.service import RuntimeService, ServiceScheduleLoop
from skill2workflow.storage import ExecutionFencedError, SqliteRunStore
from skill2workflow.telemetry import RuntimeTelemetry


class _BlockingConnectorRuntime:
    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls = 0

    def execute_connector(self, node, credential_provider=None, context=None):
        self.calls += 1
        self.started.set()
        if not self.release.wait(timeout=5):
            raise RuntimeError("test connector timed out")
        return {
            "status": "completed",
            "connector": {"id": "blocking", "kind": "local"},
            "output": {},
        }


class _RecordingConnectorRuntime:
    def __init__(self):
        self.calls = []

    def execute_connector(self, node, credential_provider=None, context=None):
        self.calls.append(str(node.get("id", "")))
        return {
            "status": "completed",
            "connector": {"id": "recording", "kind": "local"},
            "output": {},
        }


class InterruptedRunRecoveryTests(StateWorkspaceTestCase):
    @contextmanager
    def foreign_active_run(self):
        state_dir = self.root / "state"
        runtime = _BlockingConnectorRuntime()
        active = LocalControlPlane(state_dir, storage="sqlite", connector_runtime=runtime, execution_owner="service-owner-a")
        active.publish_workflow(_tool_workflow())
        with ThreadPoolExecutor(max_workers=1) as executor:
            worker = executor.submit(active.run_published_workflow, "workflow_interrupted", "0.1.0")
            try:
                self.assertTrue(runtime.started.wait(timeout=2))
                run_id = active.list_runs()[0]["run_id"]
                yield LocalControlPlane(state_dir, storage="sqlite", execution_owner="service-owner-b"), run_id
            finally:
                runtime.release.set()
            with self.assertRaisesRegex(ExecutionFencedError, "execution ownership was fenced"):
                worker.result(timeout=2)
            self.assertEqual(runtime.calls, 1)

    def test_real_process_crash_smoke_proves_takeover_and_diagnostic_restore_without_replay(self):
        # Four services, a lease expiry, two backups and two restores share the 90-second deadline.
        required = (
            "trigger_reply_unconfirmed", "receipt_remains_unconfirmed", "find_run_reports_interrupted",
            "event_page_explains_unconfirmed_attempt",
            "find_run_text_guides_recovery", "read_only_lookups_preserve_state", "original_key_replay_refused",
            "scheduled_dispatch_was_claimed", "scheduled_dispatch_remains_uncertain",
            "scheduled_run_marked_interrupted", "scheduled_find_run_reports_interrupted",
            "scheduled_find_run_text_guides_recovery", "scheduled_lookup_read_only",
            "scheduled_review_does_not_replay", "scheduled_provider_called_once",
            "post_crash_backup_verified", "guarded_restore_verified_atomic_audit",
            "restored_offline_audit_preserved", "diagnostic_service_matches_restored_workspace",
            "diagnostic_go_live_verified_atomic_audit",
            "restored_trigger_lookup_preserved", "restored_dispatch_lookup_preserved",
            "restored_recovery_state_preserved", "diagnostic_restore_left_source_unchanged",
            "diagnostic_restore_did_not_replay",
            "cold_backup_blocked_while_lease_live", "cold_backup_verified_after_lease_expired",
            "cold_restore_preserved_unrecovered_state", "cold_guarded_restore_verified_atomic_audit",
            "cold_restore_first_takeover_fenced_both_runs", "cold_restore_claim_became_uncertain",
            "cold_restore_lookups_preserved", "cold_restore_did_not_change_source_or_replay",
        )
        evidence = check_workspace_smoke(self, "interrupted_recovery_smoke.py", timeout=90, required=required,
                                        evidence_file="interrupted-recovery-smoke.json")
        self.assertEqual(evidence["provider_attempts"], 1)
        self.assertEqual(evidence["scheduled_provider_attempts"], 1)
        self.assertEqual(evidence["successor_attempts"], 0)

    def test_takeover_marks_foreign_active_run_interrupted_and_fences_old_writer(self):
        with self.foreign_active_run() as (takeover, run_id):
            self.assertEqual(takeover.recover_interrupted_runs(), 1)
            self.assertEqual(takeover.recover_interrupted_runs(), 0)
            self.assertEqual(takeover.get_run(run_id)["status"], "interrupted")
            with self.assertRaisesRegex(ValueError, "already interrupted"):
                takeover.cancel_published_run(run_id)
        durable = takeover.get_run(run_id)
        self.assertEqual(durable["status"], "interrupted")
        event_types = [event["type"] for event in durable["events"]]
        self.assertEqual(event_types.count("run_interrupted"), 1)
        self.assertIn("connector_started", event_types)
        audits = takeover.list_audit_events(run_id=run_id, event_type="run_interrupted")
        self.assertEqual(len(audits), 1)
        self.assertNotIn("owner_id", audits[0])

    def test_interrupted_takeover_accepts_a_bounded_write_batch(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            store = SqliteRunStore(state_dir)
            for index in range(2):
                store.start_execution(
                    {
                        "run_id": f"run_batch_{index}",
                        "workflow_id": "workflow_batch",
                        "workflow_version": "0.1.0",
                        "status": "running",
                        "current_node": "start",
                        "context": {},
                        "node_results": {},
                        "events": [],
                        "workflow": {},
                    },
                    "service-owner-a",
                    f"execution_batch_{index}",
                )
            takeover = LocalControlPlane(
                state_dir,
                storage="sqlite",
                execution_owner="service-owner-b",
            )

            first, first_processed = takeover.executor.recover_interrupted_runs_batch(1)
            second, second_processed = takeover.executor.recover_interrupted_runs_batch(1)
            empty, empty_processed = takeover.executor.recover_interrupted_runs_batch(1)
            states = [takeover.get_run(f"run_batch_{index}") for index in range(2)]

        self.assertEqual(len(first), 1)
        self.assertEqual(first_processed, 1)
        self.assertEqual(len(second), 1)
        self.assertEqual(second_processed, 1)
        self.assertEqual(empty, [])
        self.assertEqual(empty_processed, 0)
        self.assertEqual([state["status"] for state in states], ["interrupted", "interrupted"])

    def test_interrupted_audit_reconciliation_accepts_a_bounded_cursor_batch(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            store = SqliteRunStore(state_dir)
            for index in range(2):
                store.save(
                    {
                        "run_id": f"run_reconcile_{index}",
                        "workflow_id": "workflow_reconcile",
                        "workflow_version": "0.1.0",
                        "status": "interrupted",
                        "current_node": "start",
                        "context": {},
                        "node_results": {},
                        "events": [
                            {
                                "type": "run_interrupted",
                                "node_id": "start",
                                "timestamp": f"2026-08-14T00:00:0{index}Z",
                            }
                        ],
                        "workflow": {},
                    }
                )
            control = LocalControlPlane(state_dir, storage="sqlite")

            with patch("skill2workflow.storage._decode_sqlite_run_state", side_effect=AssertionError("opened full run state")):
                first = control.reconcile_interrupted_run_audits_batch(1)
            second = control.reconcile_interrupted_run_audits_batch(
                1, after_run_id=first[2]
            )
            empty = control.reconcile_interrupted_run_audits_batch(
                1, after_run_id=second[2]
            )
            events = control.list_audit_events(event_type="run_interrupted")

        self.assertEqual(first, (1, 1, "run_reconcile_0"))
        self.assertEqual(second, (1, 1, "run_reconcile_1"))
        self.assertEqual(empty, (0, 0, "run_reconcile_1"))
        self.assertEqual(len(events), 2)

    def test_recovery_reconciliation_does_not_enumerate_full_runs_or_audit(self):
        with self.foreign_active_run() as (takeover, _):
            with (
                patch.object(takeover, "list_audit_events", side_effect=AssertionError("recovery loaded the full audit history")),
                patch.object(takeover.executor, "list_runs", side_effect=AssertionError("recovery loaded the full run table")),
            ):
                self.assertEqual(takeover.recover_interrupted_runs(), 1)

    def test_fenced_old_owner_cannot_start_the_next_connector(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            runtime = _RecordingConnectorRuntime()
            active = LocalControlPlane(
                state_dir,
                storage="sqlite",
                connector_runtime=runtime,
                execution_owner="service-owner-a",
            )
            active.publish_workflow(_two_connector_workflow())
            successor_persisted = threading.Event()
            release_old_owner = threading.Event()
            outcome = {}
            original_save = active.executor._save

            def pause_after_successor_persisted(state):
                original_save(state)
                if (
                    state.get("status") == "running"
                    and state.get("current_node") == "second"
                ):
                    successor_persisted.set()
                    release_old_owner.wait(timeout=5)

            active.executor._save = pause_after_successor_persisted

            def execute():
                try:
                    active.run_published_workflow(
                        "workflow_two_connectors", "0.1.0"
                    )
                except Exception as error:
                    outcome["error"] = error

            worker = threading.Thread(target=execute, daemon=True)
            worker.start()
            self.assertTrue(successor_persisted.wait(timeout=2))
            takeover = LocalControlPlane(
                state_dir,
                storage="sqlite",
                execution_owner="service-owner-b",
            )
            self.assertEqual(takeover.recover_interrupted_runs(), 1)
            release_old_owner.set()
            worker.join(timeout=2)
            durable = takeover.list_runs()[0]

        self.assertEqual(runtime.calls, ["first"])
        self.assertEqual(durable["status"], "interrupted")
        self.assertIn("execution ownership was fenced", str(outcome["error"]))

    def test_waiting_current_owner_and_ownerless_runs_are_not_recovered(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            active = LocalControlPlane(
                state_dir,
                storage="sqlite",
                execution_owner="service-owner-a",
            )
            active.publish_workflow(_waiting_workflow())
            waiting = active.run_published_workflow("workflow_waiting", "0.1.0")
            same_owner = LocalControlPlane(
                state_dir,
                storage="sqlite",
                execution_owner="service-owner-a",
            )
            takeover = LocalControlPlane(
                state_dir,
                storage="sqlite",
                execution_owner="service-owner-b",
            )

            self.assertEqual(same_owner.recover_interrupted_runs(), 0)
            self.assertEqual(takeover.recover_interrupted_runs(), 0)
            self.assertEqual(takeover.get_run(waiting["run_id"])["status"], "waiting")

            runtime = _BlockingConnectorRuntime()
            local = LocalControlPlane(
                state_dir,
                storage="sqlite",
                connector_runtime=runtime,
            )
            local.publish_workflow(_tool_workflow("workflow_ownerless"))
            worker = threading.Thread(
                target=lambda: local.run_published_workflow(
                    "workflow_ownerless", "0.1.0"
                ),
                daemon=True,
            )
            worker.start()
            self.assertTrue(runtime.started.wait(timeout=2))
            self.assertEqual(takeover.recover_interrupted_runs(), 0)
            runtime.release.set()
            worker.join(timeout=2)

        self.assertFalse(worker.is_alive())

    def test_takeover_repairs_missing_control_audit_after_mid_recovery_crash(self):
        with self.foreign_active_run() as (takeover, run_id):
            self.assertEqual(len(takeover.executor.recover_interrupted_runs()), 1)
            self.assertEqual(takeover.list_audit_events(run_id=run_id, event_type="run_interrupted"), [])
            self.assertEqual(takeover.recover_interrupted_runs(), 0)
            self.assertEqual(len(takeover.list_audit_events(run_id=run_id, event_type="run_interrupted")), 1)

    def test_service_and_scheduler_share_one_execution_owner(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _service_config(root)
            service = RuntimeService(config)
            try:
                owner = service.scheduler.dispatcher.owner_id
                self.assertEqual(service.control_plane.executor.execution_owner, owner)
                self.assertEqual(
                    service.scheduler.dispatcher.control_plane.executor.execution_owner,
                    owner,
                )
                self.assertEqual(service._server.socket.getsockname(), service.server_address)
                self.assertGreater(service.server_address[1], 0)
            finally:
                service._server.server_close()

    def test_graceful_drain_keeps_lease_until_inflight_request_finishes(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _service_config(root)
            first = RuntimeService(config)
            runtime = _BlockingConnectorRuntime()
            first.control_plane.executor.connector_runtime = runtime
            first.control_plane.publish_workflow(_tool_workflow())
            first_ready = threading.Event()
            first_thread = threading.Thread(
                target=first.serve,
                kwargs={"ready_callback": lambda _service: first_ready.set()},
                daemon=True,
            )
            first_thread.start()
            self.assertTrue(first_ready.wait(timeout=2))
            host, port = first.server_address
            request_outcome = {}

            def trigger():
                request = urllib.request.Request(
                    f"http://{host}:{port}/webhooks/workflow_interrupted/0.1.0",
                    data=json.dumps(
                        {
                            "source": "graceful-drain-test",
                            "idempotency_key": "drain-001",
                        }
                    ).encode("utf-8"),
                    headers={
                        "Authorization": "Bearer " + "t" * 32,
                        "Content-Type": "application/json",
                    },
                    method="POST",
                )
                try:
                    with urllib.request.urlopen(request, timeout=5) as response:
                        request_outcome["status"] = response.status
                except Exception as error:
                    request_outcome["error"] = error

            request_thread = threading.Thread(target=trigger, daemon=True)
            request_thread.start()
            self.assertTrue(runtime.started.wait(timeout=2))
            first.begin_shutdown()

            second = RuntimeService(config)
            second_ready = threading.Event()
            second_thread = threading.Thread(
                target=second.serve,
                kwargs={"ready_callback": lambda _service: second_ready.set()},
                daemon=True,
            )
            second_thread.start()
            self.assertTrue(second_ready.wait(timeout=2))
            time.sleep(0.3)
            self.assertTrue(first_thread.is_alive())
            self.assertEqual(second.readiness()[0], 503)

            runtime.release.set()
            request_thread.join(timeout=2)
            first_thread.join(timeout=3)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and second.readiness()[0] != 200:
                time.sleep(0.05)
            run = second.control_plane.list_runs()[0]
            interruption_audit = second.control_plane.list_audit_events(
                run_id=run["run_id"], event_type="run_interrupted"
            )
            second.begin_shutdown()
            second_thread.join(timeout=3)

        self.assertEqual(request_outcome.get("status"), 200)
        self.assertEqual(run["status"], "completed")
        self.assertEqual(interruption_audit, [])
        self.assertFalse(first_thread.is_alive())
        self.assertFalse(second_thread.is_alive())

    def test_interrupted_status_is_exported_as_fixed_metric(self):
        with self.foreign_active_run() as (takeover, _):
            self.assertEqual(takeover.recover_interrupted_runs(), 1)
            state_dir = self.root / "state"
            RecurringScheduleStore(state_dir)
            rendered = RuntimeTelemetry(state_dir).render(service_status="ready", ready=True, scheduler_lease_owned=True)
            self.assertIn('skill2workflow_runs{status="interrupted"} 1', rendered)

    def test_scheduler_runs_recovery_only_after_it_acquires_the_lease(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            first = ServiceScheduleLoop(state_dir)
            second = ServiceScheduleLoop(state_dir)
            recovered = threading.Event()
            calls = []
            original = second.dispatcher.control_plane.recover_interrupted_runs_batch

            def record_recovery(*, max_items, write_guard):
                result = original(max_items=max_items, write_guard=write_guard)
                calls.append("recovered")
                recovered.set()
                return result

            second.dispatcher.control_plane.recover_interrupted_runs_batch = record_recovery
            first.start()
            second.start()
            try:
                time.sleep(0.25)
                self.assertEqual(calls, [])
                first.stop()
                self.assertTrue(recovered.wait(timeout=2))
            finally:
                if first._heartbeat_thread and first._heartbeat_thread.is_alive():
                    first.stop()
                second.stop()

    def test_backup_preserves_and_strictly_validates_execution_ledger(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            control = LocalControlPlane(
                state_dir,
                storage="sqlite",
                execution_owner="service-owner-a",
            )
            control.publish_workflow(_waiting_workflow())
            waiting = control.run_published_workflow("workflow_waiting", "0.1.0")
            RecurringScheduleStore(state_dir)
            backup = root / "backup"
            restored = root / "restored"

            create_state_backup(state_dir, backup)
            verify_state_backup(backup)
            restore_state_backup(backup, restored)
            with closing(sqlite3.connect(restored / "state.sqlite3")) as connection, connection:
                row = connection.execute(
                    "select status from run_executions where run_id = ?",
                    (waiting["run_id"],),
                ).fetchone()

            with closing(sqlite3.connect(state_dir / "state.sqlite3")) as connection, connection:
                connection.execute("drop table run_executions")
                connection.execute("create table run_executions (run_id text)")
                connection.commit()
            with self.assertRaisesRegex(ValueError, "incompatible layout"):
                inspect_state_backup_readiness(state_dir, require_stopped=False)

            with closing(sqlite3.connect(state_dir / "state.sqlite3")) as connection, connection:
                connection.execute("drop table run_executions")
                connection.execute(
                    """
                    create table run_executions (
                        run_id text, owner_id text, execution_id text,
                        status text, claimed_at text, updated_at text
                    )
                    """
                )
                connection.execute(
                    "insert into run_executions values (?, ?, ?, ?, ?, ?)",
                    (
                        "missing-run",
                        "",
                        "",
                        "invalid",
                        "",
                        "",
                    ),
                )
                connection.commit()
            with self.assertRaisesRegex(ValueError, "execution ledger"):
                inspect_state_backup_readiness(state_dir, require_stopped=False)

        self.assertEqual(row, ("released",))


def _tool_workflow(workflow_id="workflow_interrupted"):
    return recovery_workflow(workflow_id, "Interrupted recovery", [
        {"id": "call", "type": "tool_call", "title": "Call connector", "connector": {"id": "blocking", "kind": "local"}},
    ])


def _two_connector_workflow():
    steps = [{"id": node, "type": "tool_call", "title": node, "connector": {"id": "recording", "kind": "local"}}
             for node in ("first", "second")]
    return recovery_workflow("workflow_two_connectors", "Two connector fencing", steps, end_title="end", failure_title="failure")


def _waiting_workflow():
    return recovery_gate("workflow_waiting", "Waiting recovery")


def _service_config(root: Path):
    from skill2workflow.service import ServiceConfig

    token = root / "auth-token"
    token.write_text("t" * 32, encoding="utf-8")
    token.chmod(0o600)
    credentials = root / "credentials"
    credentials.mkdir()
    credentials.chmod(0o700)
    state = root / "state"
    state.mkdir()
    state.chmod(0o700)
    return ServiceConfig(
        host="127.0.0.1",
        port=0,
        state_dir=state,
        storage="sqlite",
        auth_token_file=token,
        credential_dir=credentials,
    )
