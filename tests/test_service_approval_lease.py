import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow import service
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.schedules import RecurringScheduleDispatcher
from tests.support.runtime import serving
from tests.test_approval_concurrency import _RecordingRuntime, _workflow
from tests.test_service import AUTH_TOKEN, _post_json, _service_config


def _waiting(config, runtime):
    control = LocalControlPlane(config.state_dir, storage="sqlite", connector_runtime=runtime)
    control.publish_workflow(_workflow())
    return control, control.run_published_workflow("workflow_concurrent_approval", "0.1.0")


def _url(runtime, run_id):
    return "http://{}:{}/runs/{}/resume".format(*runtime.server_address, run_id)


def _decision(waiting):
    return {"approved": True, "expected_waiting_sequence": len(waiting["events"])}


def _take_over_behind_writer(test, replacement, proceed, attempting):
    """Commit a real takeover once an admitted request is queued on the unified writer."""
    opened = replacement.store._connection

    @contextmanager
    def before_commit():
        with opened() as db:
            yield db
            proceed.set()
            test.assertTrue(attempting.wait(3))

    with patch.object(replacement.store, "_connection", before_commit):
        test.assertTrue(replacement.try_acquire(now_epoch=time.time() + 20))


class ServiceApprovalLeaseTests(TestCase):
    def test_delayed_approval_cannot_use_a_replacement_or_recovered_lease(self):
        for mode in ("replacement", "same-process", "drain"):
            with self.subTest(mode=mode), TemporaryDirectory() as tmp:
                config = _service_config(Path(tmp))
                recorder = _RecordingRuntime()
                control, waiting = _waiting(config, recorder)
                replacement = RecurringScheduleDispatcher(config.state_dir, owner_id="replacement")
                entered, resume = threading.Event(), threading.Event()
                read_body = service.read_request_body

                def pause(handler, entered=entered, read_body=read_body, resume=resume):
                    entered.set()
                    if not resume.wait(4):
                        raise AssertionError("request body barrier was not released")
                    return read_body(handler)

                with serving(config, join_timeout=4) as runtime, ThreadPoolExecutor(max_workers=1) as pool, \
                        patch.object(service, "read_request_body", side_effect=pause):
                    runtime.control_plane.executor.connector_runtime = recorder
                    url = _url(runtime, waiting["run_id"])
                    body = _decision(waiting) if mode != "replacement" else {"approved": True}
                    submitted = pool.submit(_post_json, url, body, token=AUTH_TOKEN)
                    try:
                        self.assertTrue(entered.wait(3))
                        if mode == "replacement":
                            self.assertTrue(replacement.try_acquire(
                                now_epoch=time.time() + runtime.scheduler.dispatcher.lease_seconds + 1))
                        elif mode == "same-process":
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
                    response = submitted.result(timeout=5)
                    if mode == "drain":
                        self.assertEqual(response[0], 200)
                        self.assertEqual(recorder.calls, ["effect_one"])
                        self.assertEqual(control.get_run(waiting["run_id"])["current_node"], "gate_two")
                    else:
                        self.assertEqual(response, (503, {"error": "service is not ready"}))
                        self.assertEqual(recorder.calls, [])
                        self.assertEqual(control.get_run(waiting["run_id"]), waiting)
                        self.assertEqual(control.list_audit_events(run_id=waiting["run_id"], event_type="run_resumed"), [])
                        if mode == "same-process":
                            self.assertEqual(_post_json(url, _decision(waiting), token=AUTH_TOKEN)[0], 200)
                            self.assertEqual(recorder.calls, ["effect_one"])
                if mode == "replacement":
                    self.assertTrue(replacement.has_lease(now_epoch=time.time()))
                    replacement.release()

    def test_claim_and_first_decision_save_recheck_lease_after_waiting_for_run_writer(self):
        for method in ("claim_execution", "save_execution"):
            with self.subTest(method=method):
                self._exercise_waiting_for_writer(method)

    def _exercise_waiting_for_writer(self, method):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            recorder = _RecordingRuntime()
            control, waiting = _waiting(config, recorder)
            replacement = RecurringScheduleDispatcher(config.state_dir, owner_id="replacement")
            before_write, proceed, attempting = threading.Event(), threading.Event(), threading.Event()
            with serving(config, join_timeout=4) as runtime, ThreadPoolExecutor(max_workers=1) as pool:
                executor = runtime.control_plane.executor
                executor.connector_runtime = recorder
                write = getattr(executor.store, method)
                connect = executor.store._connection
                writer_thread = None

                def pause_write(*args, **kwargs):
                    nonlocal writer_thread
                    writer_thread = threading.get_ident()
                    before_write.set()
                    if not proceed.wait(4):
                        raise AssertionError("write barrier was not released")
                    return write(*args, **kwargs)

                @contextmanager
                def trace_connection():
                    with connect() as connection:
                        if threading.get_ident() == writer_thread:
                            connection.set_trace_callback(
                                lambda sql: attempting.set() if sql.lower() == "begin immediate" else None
                            )
                        yield connection

                with patch.object(executor.store, method, side_effect=pause_write), \
                        patch.object(executor.store, "_connection", side_effect=trace_connection):
                    submitted = pool.submit(_post_json, _url(runtime, waiting["run_id"]), _decision(waiting),
                                            token=AUTH_TOKEN)
                    try:
                        self.assertTrue(before_write.wait(3))
                        _take_over_behind_writer(self, replacement, proceed, attempting)
                    finally:
                        proceed.set()
                    self.assertEqual(submitted.result(timeout=5), (503, {"error": "service is not ready"}))
                self.assertEqual(recorder.calls, [])
                self.assertEqual(control.get_run(waiting["run_id"]), waiting)
                with control.executor.store._connection() as connection:
                    ticket = connection.execute("select status from run_executions where run_id = ?",
                                                (waiting["run_id"],)).fetchone()
                self.assertEqual(ticket, None if method == "claim_execution" else ("active",))
            replacement.release()
            with serving(config, join_timeout=4) as recovered:
                recovered.control_plane.executor.connector_runtime = recorder
                self.assertEqual(_post_json(_url(recovered, waiting["run_id"]), _decision(waiting), token=AUTH_TOKEN)[0], 200)
                self.assertEqual(recorder.calls, ["effect_one"])

    def test_lease_loss_after_one_effect_refuses_successor_and_keeps_recoverable_state(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            recorder = _RecordingRuntime()
            control, first = _waiting(config, recorder)
            second = control.resume_published_run(first["run_id"], approved=True)
            self.assertEqual(second["current_node"], "gate_two")
            recorder.calls.clear()
            replacement = RecurringScheduleDispatcher(config.state_dir, owner_id="replacement")
            execute = recorder.execute_connector

            def lose_lease(node, **kwargs):
                result = execute(node, **kwargs)
                if node["id"] == "effect_two":
                    self.assertTrue(replacement.try_acquire(now_epoch=time.time() + 20))
                return result

            recorder.execute_connector = lose_lease
            with serving(config, join_timeout=4) as runtime:
                runtime.control_plane.executor.connector_runtime = recorder
                response = _post_json(_url(runtime, second["run_id"]), _decision(second), token=AUTH_TOKEN)
                self.assertEqual(response, (503, {"error": "service is not ready"}))
            self.assertEqual(recorder.calls, ["effect_two"])
            pending = control.get_run(second["run_id"])
            self.assertEqual((pending["status"], pending["current_node"]), ("running", "effect_two"))
            replacement.release()
            with serving(config, join_timeout=4):
                recovered = control.get_run(second["run_id"])
                self.assertEqual((recovered["status"], recovered["current_node"]), ("interrupted", "effect_two"))
                self.assertEqual(recorder.calls, ["effect_two"])
