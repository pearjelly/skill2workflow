import copy
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from skill2workflow.schedules import RecurringScheduleDispatcher, SchedulerLeaseError
from skill2workflow.service import ServiceScheduleLoop
from skill2workflow.storage import _upsert_sqlite_state
from tests.test_approval_concurrency import _RecordingRuntime
from tests.test_service import _service_config
from tests.test_service_approval_lease import _waiting


def _due_waiting(config):
    control, waiting = _waiting(config, _RecordingRuntime())
    waiting["execution"].update(workflow_deadline_at="2026-09-01T00:00:00+00:00", workflow_timeout_ms=1)
    control.executor.store.save(waiting)
    return control, waiting


class SchedulerRunWriteLeaseTests(TestCase):
    def _race_writer(self, store, operation, after_wait):
        """Hold the real writer until the worker starts its SQLite transaction."""
        attempted = threading.Event()
        original = store._connection
        worker = None

        def run():
            nonlocal worker
            worker = threading.get_ident()
            return operation()

        @contextmanager
        def trace():
            with original() as connection:
                if threading.get_ident() == worker:
                    connection.set_trace_callback(
                        lambda sql: attempted.set() if sql.lower() == "begin immediate" else None
                    )
                yield connection

        with ThreadPoolExecutor(max_workers=1) as pool, patch.object(store, "_connection", side_effect=trace):
            with original() as connection:
                connection.execute("begin immediate")
                result = pool.submit(run)
                self.assertTrue(attempted.wait(3), "worker did not reach the contended writer")
                after_wait(connection)
            with self.assertRaises(SchedulerLeaseError):
                result.result(timeout=6)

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

                def take_over(_, mode=mode, replacement=replacement, scheduler=scheduler):
                    if mode == "recovered_generation":
                        scheduler.dispatcher.release()
                        self.assertTrue(scheduler.dispatcher.try_acquire(now_epoch=time.time()))
                        scheduler._mark_recovery_complete()
                    else:
                        self.assertTrue(replacement.try_acquire(now_epoch=time.time() + 20))

                try:
                    self._race_writer(
                        scheduler.dispatcher.control_plane.executor.store,
                        lambda force=force, generation=generation, scheduler=scheduler: scheduler._sweep_workflow_deadlines(force=force, generation=generation),
                        take_over,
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
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            control, waiting = _waiting(config, _RecordingRuntime())
            scheduler = ServiceScheduleLoop(config.state_dir)
            replacement = RecurringScheduleDispatcher(config.state_dir, owner_id="replacement")
            now = time.time()
            self.assertTrue(scheduler.dispatcher.try_acquire(now_epoch=now))
            running = copy.deepcopy(waiting)
            running["status"], running["current_node"] = "running", "effect_one"

            def replace_and_publish(connection):
                self.assertTrue(replacement.try_acquire(now_epoch=time.time() + 20))
                _upsert_sqlite_state(connection, running)
                connection.execute(
                    """insert into run_executions
                       (run_id, owner_id, execution_id, status, claimed_at, updated_at)
                       values (?, ?, 'replacement-ticket', 'active', 'fixture', 'fixture')""",
                    (waiting["run_id"], replacement.owner_id),
                )

            try:
                self._race_writer(
                    scheduler.dispatcher.control_plane.executor.store,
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

    def test_old_deadline_audit_append_does_not_advance_a_successful_sweep(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            control, waiting = _due_waiting(config)
            telemetry = Mock()
            scheduler = ServiceScheduleLoop(config.state_dir, telemetry=telemetry)
            replacement = RecurringScheduleDispatcher(config.state_dir, owner_id="replacement")
            self.assertTrue(scheduler.dispatcher.try_acquire(now_epoch=time.time()))
            scheduler._mark_recovery_complete()
            try:
                self._race_writer(
                    scheduler.dispatcher.control_plane.store,
                    lambda: scheduler._sweep_workflow_deadlines(generation=scheduler._recovery_generation),
                    lambda _: self.assertTrue(replacement.try_acquire(now_epoch=time.time() + 20)),
                )
                failed = control.get_run(waiting["run_id"])
                self.assertEqual(failed["error_code"], "workflow_timeout")
                self.assertEqual(control.list_audit_events(run_id=waiting["run_id"], event_type="run_failed"), [])
                telemetry.observe_workflow_deadline_sweep_completed.assert_not_called()
                self.assertEqual(scheduler.dispatcher.control_plane._workflow_timeout_audit_after, "")
                replacement.control_plane.expire_workflow_deadlines()
                self.assertEqual(len(control.list_audit_events(run_id=waiting["run_id"], event_type="run_failed")), 1)
                self.assertEqual(control.get_run(waiting["run_id"]), failed)
            finally:
                scheduler.stop()
                replacement.release()

    def test_abandoned_waiting_ticket_releases_count_against_recovery_budget(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            control, first = _waiting(config, _RecordingRuntime())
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
