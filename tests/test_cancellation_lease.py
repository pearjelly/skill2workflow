import copy
import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow import service
from skill2workflow.backup import create_state_backup, restore_state_backup
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.schedules import RecurringScheduleDispatcher, RecurringScheduleStore
from skill2workflow.storage import ExecutionFencedError
from tests.test_approval_concurrency import _RecordingRuntime
from tests.test_recurring_schedule_write_lease import _running
from tests.test_service import AUTH_TOKEN, _post_json, _service_config
from tests.test_service_approval_lease import _decision, _url, _waiting


def _cancel_url(runtime, run_id):
    return "http://{}:{}/runs/{}/cancel".format(*runtime.server_address, run_id)


class CancellationLeaseTests(TestCase):
    def test_delayed_cancel_is_refused_after_takeover_or_same_process_recovery(self):
        for mode in ("takeover", "reacquire", "drain"):
            with self.subTest(mode=mode), TemporaryDirectory() as tmp:
                config = _service_config(Path(tmp))
                control, waiting = _waiting(config, _RecordingRuntime())
                run_id = waiting["run_id"]
                replacement = RecurringScheduleDispatcher(config.state_dir, owner_id="replacement")
                entered, resume = threading.Event(), threading.Event()
                read_body = service.read_request_body

                def pause(handler, entered=entered, read_body=read_body, resume=resume):
                    entered.set()
                    if not resume.wait(4):
                        raise AssertionError("request body barrier was not released")
                    return read_body(handler)

                with _running(config) as runtime, ThreadPoolExecutor(max_workers=1) as pool, \
                        patch.object(service, "read_request_body", side_effect=pause):
                    url = _cancel_url(runtime, run_id)
                    request = pool.submit(_post_json, url, {}, token=AUTH_TOKEN)
                    try:
                        self.assertTrue(entered.wait(3))
                        if mode == "takeover":
                            self.assertTrue(replacement.try_acquire(now_epoch=time.time() + 20))
                        elif mode == "reacquire":
                            dispatcher = runtime.scheduler.dispatcher
                            dispatcher.release()
                            now = time.time()
                            self.assertTrue(dispatcher.try_acquire(now_epoch=now))
                            runtime.scheduler._recover_after_acquire()
                            runtime.scheduler._mark_recovery_complete()
                        else:
                            runtime.begin_shutdown()
                    finally:
                        resume.set()
                    if mode == "drain":
                        self.assertEqual(request.result(timeout=5), (200, {"run_id": run_id, "status": "cancelled"}))
                    else:
                        self.assertEqual(request.result(timeout=5), (503, {"error": "service is not ready"}))
                        self.assertEqual(control.get_run(run_id), waiting)
                        self.assertEqual(control.list_audit_events(run_id=run_id, event_type="run_cancel_requested"), [])
                        with control.executor.store._connection() as connection:
                            self.assertIsNone(connection.execute("select 1 from run_cancellations").fetchone())
                        if mode == "reacquire":
                            self.assertEqual(_post_json(url, {}, token=AUTH_TOKEN)[0], 200)
                if mode == "takeover":
                    self.assertTrue(replacement.has_lease(now_epoch=time.time()))
                    replacement.release()

    def test_cancel_rechecks_lease_after_waiting_for_the_run_writer(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            control, waiting = _waiting(config, _RecordingRuntime())
            run_id = waiting["run_id"]
            replacement = RecurringScheduleDispatcher(config.state_dir, owner_id="replacement")
            entered, resume, attempted = threading.Event(), threading.Event(), threading.Event()
            with _running(config) as runtime, ThreadPoolExecutor(max_workers=1) as pool:
                store = runtime.control_plane.executor.store
                write, connect = store.request_cancellation, store._connection
                writer_thread = None

                def pause(*args, **kwargs):
                    nonlocal writer_thread
                    writer_thread = threading.get_ident()
                    entered.set()
                    if not resume.wait(4):
                        raise AssertionError("writer barrier was not released")
                    return write(*args, **kwargs)

                @contextmanager
                def trace():
                    with connect() as connection:
                        if threading.get_ident() == writer_thread:
                            connection.set_trace_callback(
                                lambda sql: attempted.set() if sql.lower() == "begin immediate" else None
                            )
                        yield connection

                with patch.object(store, "request_cancellation", side_effect=pause), \
                        patch.object(store, "_connection", side_effect=trace):
                    request = pool.submit(_post_json, _cancel_url(runtime, run_id), {}, token=AUTH_TOKEN)
                    try:
                        self.assertTrue(entered.wait(3))
                        with control.executor.store._connection() as connection:
                            connection.execute("begin immediate")
                            resume.set()
                            self.assertTrue(attempted.wait(3))
                            self.assertTrue(replacement.try_acquire(now_epoch=time.time() + 20))
                    finally:
                        resume.set()
                    self.assertEqual(request.result(timeout=5), (503, {"error": "service is not ready"}))
                self.assertEqual(control.get_run(run_id), waiting)
                self.assertEqual(control.list_audit_events(run_id=run_id, event_type="run_cancel_requested"), [])
            replacement.release()

    def test_cancelling_between_resume_claim_and_save_leaves_no_phantom_decision(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            recorder = _RecordingRuntime()
            control, waiting = _waiting(config, recorder)
            run_id = waiting["run_id"]
            entered, resume = threading.Event(), threading.Event()
            with _running(config) as runtime, ThreadPoolExecutor(max_workers=1) as pool:
                runtime.control_plane.executor.connector_runtime = recorder
                store = runtime.control_plane.executor.store
                save = store.save_execution

                def pause(*args, **kwargs):
                    entered.set()
                    if not resume.wait(4):
                        raise AssertionError("approval was not released")
                    return save(*args, **kwargs)

                with patch.object(store, "save_execution", side_effect=pause):
                    approve = pool.submit(_post_json, _url(runtime, run_id), _decision(waiting), token=AUTH_TOKEN)
                    try:
                        self.assertTrue(entered.wait(3))
                        self.assertEqual(_post_json(_cancel_url(runtime, run_id), {}, token=AUTH_TOKEN),
                                         (200, {"run_id": run_id, "status": "cancelled"}))
                        terminal = control.get_run(run_id)
                        with store._connection() as connection:
                            ticket = connection.execute("select status from run_executions where run_id = ?", (run_id,)).fetchone()
                    finally:
                        resume.set()
                    self.assertEqual(approve.result(timeout=5), (409, {"error": "run is not waiting"}))
                self.assertEqual(ticket, ("released",))
                self.assertEqual(recorder.calls, [])
                self.assertEqual(control.get_run(run_id), terminal)
                self.assertNotIn("human_gate_resumed", [event["type"] for event in terminal["events"]])
                self.assertEqual(control.list_audit_events(run_id=run_id, event_type="run_resumed"), [])

    def test_expiring_claimed_wait_releases_ticket_without_writing_a_decision(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            control, waiting = _waiting(config, _RecordingRuntime())
            store, run_id = control.executor.store, waiting["run_id"]
            waiting["execution"].update(workflow_deadline_at="2026-09-01T00:00:00+00:00", workflow_timeout_ms=1)
            store.save(waiting)
            store.claim_execution(run_id, "old-owner", "ticket", expected_state=waiting)
            terminal, = store.expire_waiting_workflow_deadlines("2026-09-01T00:00:00+00:00")
            stale = copy.deepcopy(waiting)
            stale["status"] = "running"
            with self.assertRaises(ExecutionFencedError):
                store.save_execution(stale, "old-owner", "ticket")
            self.assertEqual(control.get_run(run_id), terminal)
            self.assertEqual(terminal["error_code"], "workflow_timeout")
            with store._connection() as connection:
                self.assertEqual(connection.execute("select status from run_executions").fetchone(), ("released",))

    def test_waiting_terminal_write_rolls_back_when_ticket_release_fails(self):
        for mode in ("cancel", "deadline"):
            with self.subTest(mode=mode), TemporaryDirectory() as tmp:
                config = _service_config(Path(tmp))
                control, waiting = _waiting(config, _RecordingRuntime())
                store, run_id = control.executor.store, waiting["run_id"]
                waiting["execution"].update(workflow_deadline_at="2026-09-01T00:00:00+00:00", workflow_timeout_ms=1)
                store.save(waiting)
                store.claim_execution(run_id, "old-owner", "ticket", expected_state=waiting)
                with store._connection() as connection:
                    connection.execute("""
                        create trigger refuse_release before update of status on run_executions
                        when new.status = 'released'
                        begin select raise(abort, 'synthetic ticket release failure'); end
                    """)
                with self.assertRaises(sqlite3.IntegrityError):
                    if mode == "cancel":
                        store.request_cancellation(run_id)
                    else:
                        store.expire_waiting_workflow_deadlines("2026-09-01T00:00:00+00:00")
                self.assertEqual(control.get_run(run_id), waiting)
                with store._connection() as connection:
                    self.assertEqual(connection.execute("select status from run_executions").fetchone(), ("active",))
                    self.assertIsNone(connection.execute("select 1 from run_cancellations").fetchone())

    def test_ownerless_stale_save_preserves_the_committed_cancellation_snapshot(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            control, waiting = _waiting(config, _RecordingRuntime())
            run_id = waiting["run_id"]
            terminal = control.cancel_published_run(run_id)
            stale = copy.deepcopy(waiting)
            stale["status"], stale["current_node"] = "running", "effect_one"
            stale["events"].append({"type": "human_gate_resumed", "node_id": waiting["current_node"]})
            control.executor.store.save(stale)
            self.assertEqual(stale, terminal)
            self.assertEqual(control.get_run(run_id), terminal)

    def test_ownerless_resume_that_loses_to_cancel_has_no_decision_audit(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            recorder = _RecordingRuntime()
            control, waiting = _waiting(config, recorder)
            run_id = waiting["run_id"]
            resume = control.executor.resume

            def cancel_before_resume(*args, **kwargs):
                control.cancel_published_run(run_id)
                return resume(*args, **kwargs)

            with patch.object(control.executor, "resume", side_effect=cancel_before_resume):
                state = control.resume_published_run(run_id, approved=True)
            self.assertEqual(state["status"], "cancelled")
            self.assertEqual(control.get_run(run_id), state)
            self.assertNotIn("human_gate_resumed", [event["type"] for event in state["events"]])
            self.assertEqual(control.list_audit_events(run_id=run_id, event_type="run_resumed"), [])
            self.assertEqual(recorder.calls, [])

    def test_backup_accepts_only_proven_legacy_terminal_tickets_and_recovery_releases_them(self):
        for terminal_kind in ("cancelled", "failed"):
            with self.subTest(terminal=terminal_kind), TemporaryDirectory() as tmp:
                root = Path(tmp)
                config = _service_config(root)
                control, waiting = _waiting(config, _RecordingRuntime())
                RecurringScheduleStore(config.state_dir)
                store, run_id = control.executor.store, waiting["run_id"]
                if terminal_kind == "failed":
                    waiting["execution"].update(workflow_deadline_at="2026-09-01T00:00:00+00:00", workflow_timeout_ms=1)
                    store.save(waiting)
                store.claim_execution(run_id, "old-owner", "ticket", expected_state=waiting)
                if terminal_kind == "cancelled":
                    terminal = control.cancel_published_run(run_id)
                else:
                    terminal, = store.expire_waiting_workflow_deadlines("2026-09-01T00:00:00+00:00")
                self.assertEqual(terminal["status"], terminal_kind)
                # Reconstruct the ticket left by an earlier runtime that did not release it.
                with store._connection() as connection:
                    connection.execute("update run_executions set status = 'active'")
                create_state_backup(config.state_dir, root / "backup")
                restore_state_backup(root / "backup", root / "restored")
                replacement = LocalControlPlane(root / "restored", storage="sqlite", execution_owner="replacement")
                self.assertEqual(replacement.recover_interrupted_runs_batch(max_items=10), ([], 1))
                self.assertEqual(replacement.get_run(run_id), terminal)
                with replacement.executor.store._connection() as connection:
                    self.assertEqual(connection.execute("select status from run_executions").fetchone(), ("released",))
                with store._connection() as connection:
                    if terminal_kind == "cancelled":
                        connection.execute("update run_cancellations set status = 'requested'")
                    else:
                        event = {**terminal["events"][-1], "source": "not-a-deadline-sweep"}
                        connection.execute("update run_events set payload_json = ? where run_id = ? and sequence = ?",
                                           (json.dumps(event), run_id, len(terminal["events"])))
                with self.assertRaisesRegex(ValueError, "SQLite run execution ledger is invalid"):
                    create_state_backup(config.state_dir, root / "invalid-backup")
                self.assertFalse((root / "invalid-backup").exists())
