import copy
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from skill2workflow._sqlite_access import SQLiteRuntimeConnections
from skill2workflow.schedules import RecurringScheduleDispatcher, SchedulerLeaseError
from skill2workflow.service import ServiceScheduleLoop
from skill2workflow.storage import _upsert_sqlite_state
from tests.test_approval_concurrency import waiting_control, _RecordingRuntime, waiting_service_workspace
from tests.test_service import _service_config
from tests.support.lease_races import trace_writer


def _due_waiting(config):
    control, waiting = waiting_control(config.state_dir, _RecordingRuntime())
    waiting["execution"].update(workflow_deadline_at="2026-09-01T00:00:00+00:00", workflow_timeout_ms=1)
    control.executor.store.save(waiting)
    return control, waiting


class SchedulerRunWriteLeaseTests(TestCase):
    def _queue_behind_takeover(self, replacement, operation, after_wait=None):
        """Start an old worker while a real lease takeover is waiting to commit."""
        attempted = threading.Event()
        takeover_connection = replacement.store._connection
        worker = None
        result = None

        def run():
            nonlocal worker
            worker = threading.get_ident()
            return operation()

        @contextmanager
        def before_commit():
            nonlocal result
            with takeover_connection() as connection:
                yield connection
                if threading.get_ident() == worker:
                    return
                result = executor.submit(run)
                self.assertTrue(attempted.wait(3), "old worker did not reach the contended writer")
                if after_wait is not None:
                    after_wait(connection)

        with ThreadPoolExecutor(max_workers=1) as executor, trace_writer(
            SQLiteRuntimeConnections, "connection", lambda: worker, attempted,
        ), patch.object(replacement.store, "_connection", before_commit):
            self.assertTrue(replacement.try_acquire(now_epoch=time.time() + 20))
            with self.assertRaises(SchedulerLeaseError):
                result.result(timeout=6)

    def test_idle_periodic_deadline_sweep_checks_a_single_snapshot_then_rechecks_ownership(self):
        with TemporaryDirectory() as tmp:
            scheduler = ServiceScheduleLoop(Path(tmp), telemetry=Mock())
            dispatcher = scheduler.dispatcher
            self.addCleanup(dispatcher.store._connections.close)
            self.addCleanup(dispatcher.control_plane.close)
            self.assertTrue(dispatcher.try_acquire())
            scheduler._mark_recovery_complete()
            selects = []
            original = SQLiteRuntimeConnections.connection

            @contextmanager
            def traced(pool):
                with original(pool) as db:
                    db.set_trace_callback(lambda sql: selects.append(sql) if sql.lower().startswith("select ") else None)
                    try:
                        yield db
                    finally:
                        db.set_trace_callback(None)

            with patch.object(SQLiteRuntimeConnections, "connection", traced):
                scheduler._sweep_workflow_deadlines(generation=scheduler._recovery_generation)
            self.assertEqual(len(selects), 2, selects)
            self.assertIn("pending_timeout_audits", selects[0])
            self.assertIn("scheduler_leases", selects[0])
            self.assertIn("scheduler_leases", selects[1])
            scheduler.telemetry.observe_workflow_deadline_sweep_completed.assert_called_once()

    def test_other_process_taking_lease_during_idle_deadline_read_prevents_success(self):
        with TemporaryDirectory() as tmp:
            scheduler = ServiceScheduleLoop(Path(tmp), telemetry=Mock())
            dispatcher = scheduler.dispatcher
            self.addCleanup(dispatcher.store._connections.close)
            self.addCleanup(dispatcher.control_plane.close)
            self.assertTrue(dispatcher.try_acquire())
            scheduler._mark_recovery_complete()
            store = dispatcher.control_plane.executor.store
            original = store._connection
            takeover = """import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    assert db.execute("update scheduler_leases set owner_id='replacement' where lease_name=?", (sys.argv[2],)).rowcount == 1
"""
            @contextmanager
            def concurrent_reader():
                with original() as db:
                    class Reader:
                        def execute(self, sql, args):
                            cursor = db.execute(sql, args)
                            if "pending_timeout_audits" in sql:
                                # execute() has already stepped to a row in this WAL snapshot.
                                subprocess.run([sys.executable, "-c", takeover, str(store.db_path), dispatcher.LEASE_NAME],
                                               check=True, timeout=4)
                            return cursor
                    yield Reader()

            with patch.object(store, "_connection", concurrent_reader), self.assertRaises(SchedulerLeaseError):
                scheduler._sweep_workflow_deadlines(generation=scheduler._recovery_generation)
            scheduler.telemetry.observe_workflow_deadline_sweep_completed.assert_not_called()
            self.assertEqual(scheduler._next_workflow_deadline_sweep, 0.0)

    def test_recovered_owner_repairs_pending_audit_without_a_due_workflow(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            control, waiting = _due_waiting(config)
            self.addCleanup(control.close)
            run = waiting["run_id"]
            control.executor.expire_workflow_deadlines(now="2026-09-02T00:00:00+00:00")
            self.assertEqual(control.get_run(run)["error_code"], "workflow_timeout")
            self.assertEqual(control.list_audit_events(run_id=run, event_type="run_failed"), [])

            scheduler = ServiceScheduleLoop(config.state_dir)
            dispatcher = scheduler.dispatcher
            self.addCleanup(dispatcher.store._connections.close)
            self.addCleanup(dispatcher.control_plane.close)
            self.assertTrue(dispatcher.try_acquire())
            scheduler._mark_recovery_complete()
            for _ in range(2):
                scheduler._next_workflow_deadline_sweep = 0.0
                scheduler._sweep_workflow_deadlines(generation=scheduler._recovery_generation)
                self.assertEqual(len(control.list_audit_events(run_id=run, event_type="run_failed")), 1)

    def test_periodic_and_initial_deadline_sweeps_recheck_lease_after_writer_wait(self):
        for mode in ("periodic", "initial", "recovered_generation"):
            with self.subTest(mode=mode), TemporaryDirectory() as tmp:
                config = _service_config(Path(tmp))
                control, waiting = _due_waiting(config)
                telemetry = Mock()
                scheduler = ServiceScheduleLoop(config.state_dir, telemetry=telemetry)
                replacement = RecurringScheduleDispatcher(config.state_dir, owner_id="replacement")
                self.assertTrue(scheduler.dispatcher.try_acquire(now_epoch=time.time()))
                force = mode == "initial"
                if not force:
                    scheduler._mark_recovery_complete()
                generation = None if force else scheduler._recovery_generation

                def next_generation(_connection, scheduler=scheduler):
                    scheduler._mark_recovery_complete()

                try:
                    same_owner = mode == "recovered_generation"
                    self._queue_behind_takeover(
                        scheduler.dispatcher if same_owner else replacement,
                        lambda force=force, generation=generation, scheduler=scheduler: scheduler._sweep_workflow_deadlines(force=force, generation=generation),
                        next_generation if same_owner else None,
                    )
                    self.assertEqual(control.get_run(waiting["run_id"]), waiting)
                    self.assertEqual(control.list_audit_events(run_id=waiting["run_id"], event_type="run_failed"), [])
                    telemetry.observe_workflow_deadline_sweep_completed.assert_not_called()
                    self.assertEqual(scheduler._next_workflow_deadline_sweep, 0.0)
                finally:
                    scheduler.stop()
                    replacement.release()

    def test_lease_loss_during_activation_remains_recoverable(self):
        for activate_at_start in (True, False):
            with self.subTest(activate_at_start=activate_at_start), TemporaryDirectory() as tmp:
                state_dir = Path(tmp)
                scheduler = ServiceScheduleLoop(state_dir)
                replacement = RecurringScheduleDispatcher(state_dir, owner_id="replacement")
                lost_lease = threading.Event()
                original = scheduler._recover_after_acquire

                def recover(lost_lease=lost_lease, original=original, replacement=replacement):
                    if not lost_lease.is_set():
                        self.assertTrue(replacement.try_acquire(now_epoch=time.time() + 20))
                        try:
                            original()
                        finally:
                            lost_lease.set()
                    else:
                        original()

                if not activate_at_start:
                    self.assertTrue(replacement.try_acquire(now_epoch=time.time()))
                try:
                    with patch.object(scheduler, "_recover_after_acquire", side_effect=recover):
                        scheduler.start()
                        if not activate_at_start:
                            replacement.release()
                        self.assertTrue(lost_lease.wait(3))
                        self.assertFalse(scheduler.is_ready())
                        self.assertTrue(replacement.has_current_lease())
                        replacement.release()
                        self.assertTrue(scheduler._recovery_complete.wait(3))
                        self.assertTrue(scheduler.is_ready())
                        self.assertEqual(scheduler._recovery_generation, 1)
                finally:
                    scheduler.stop()
                    replacement.release()

    def test_old_takeover_worker_cannot_interrupt_a_run_owned_by_replacement(self):
        with waiting_service_workspace() as (config, control, waiting, _):
            scheduler = ServiceScheduleLoop(config.state_dir)
            replacement = RecurringScheduleDispatcher(config.state_dir, owner_id="replacement")
            now = time.time()
            self.assertTrue(scheduler.dispatcher.try_acquire(now_epoch=now))
            running = copy.deepcopy(waiting)
            running["status"], running["current_node"] = "running", "effect_one"

            def replace_and_publish(connection):
                _upsert_sqlite_state(connection, running)
                connection.execute(
                    """insert into run_executions
                       (run_id, owner_id, execution_id, status, claimed_at, updated_at)
                       values (?, ?, 'replacement-ticket', 'active', 'fixture', 'fixture')""",
                    (waiting["run_id"], replacement.owner_id),
                )

            try:
                self._queue_behind_takeover(
                    replacement,
                    scheduler._recover_after_acquire, replace_and_publish,
                )
                self.assertEqual(control.get_run(waiting["run_id"]), running)
                self.assertEqual(control.list_audit_events(run_id=waiting["run_id"], event_type="run_interrupted"), [])
                with control.executor.store._connection() as connection:
                    self.assertEqual(connection.execute("select owner_id, status from run_executions").fetchone(),
                                     ("replacement", "active"))
            finally:
                scheduler.stop()
                replacement.release()

    def test_old_deadline_writer_leaves_state_and_audit_for_new_owner(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            control, waiting = _due_waiting(config)
            telemetry = Mock()
            scheduler = ServiceScheduleLoop(config.state_dir, telemetry=telemetry)
            replacement = RecurringScheduleDispatcher(config.state_dir, owner_id="replacement")
            self.assertTrue(scheduler.dispatcher.try_acquire(now_epoch=time.time()))
            scheduler._mark_recovery_complete()
            try:
                self._queue_behind_takeover(
                    replacement,
                    lambda: scheduler._sweep_workflow_deadlines(generation=scheduler._recovery_generation),
                )
                self.assertEqual(control.get_run(waiting["run_id"]), waiting)
                self.assertEqual(control.list_audit_events(run_id=waiting["run_id"], event_type="run_failed"), [])
                telemetry.observe_workflow_deadline_sweep_completed.assert_not_called()
                self.assertEqual(scheduler.dispatcher.control_plane._workflow_timeout_audit_after, "")
                replacement.control_plane.expire_workflow_deadlines()
                self.assertEqual(len(control.list_audit_events(run_id=waiting["run_id"], event_type="run_failed")), 1)
                self.assertEqual(control.get_run(waiting["run_id"])["error_code"], "workflow_timeout")
            finally:
                scheduler.stop()
                replacement.release()

    def test_abandoned_waiting_ticket_releases_count_against_recovery_budget(self):
        with waiting_service_workspace() as (config, control, first, _):
            waiting = [first] + [control.run_published_workflow("workflow_concurrent_approval", "0.1.0")
                                 for _ in range(4)]
            store = control.executor.store
            for index, run in enumerate(waiting):
                store.claim_execution(run["run_id"], "old-owner", f"ticket-{index}", expected_state=run)
            replacement = RecurringScheduleDispatcher(config.state_dir, owner_id="replacement")
            for expected in (2, 2, 1, 0):
                self.assertEqual(replacement.control_plane.recover_interrupted_runs_batch(max_items=2), ([], expected))
            for run in waiting:
                self.assertEqual(control.get_run(run["run_id"]), run)
