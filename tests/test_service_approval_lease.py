import time
from unittest import TestCase

from skill2workflow.schedules import RecurringScheduleDispatcher
from tests.support.lease_races import paused_request, recover_generation, request_behind_takeover
from tests.support.runtime import serving
from tests.test_approval_concurrency import waiting_service_workspace
from tests.test_service import AUTH_TOKEN, _post_json


def _url(runtime, run_id):
    return "http://{}:{}/runs/{}/resume".format(*runtime.server_address, run_id)


def _decision(waiting):
    return {"approved": True, "expected_waiting_sequence": len(waiting["events"])}


class ServiceApprovalLeaseTests(TestCase):
    def test_delayed_approval_cannot_use_a_replacement_or_recovered_lease(self):
        for mode in ("replacement", "same-process", "drain"):
            with self.subTest(mode=mode), waiting_service_workspace() as (config, control, waiting, recorder):
                replacement = RecurringScheduleDispatcher(config.state_dir, owner_id="replacement")
                with serving(config, join_timeout=4) as runtime:
                    runtime.control_plane.executor.connector_runtime = recorder
                    url = _url(runtime, waiting["run_id"])
                    body = _decision(waiting) if mode != "replacement" else {"approved": True}
                    with paused_request(_post_json, url, body, AUTH_TOKEN) as (request, _, _):
                        if mode == "replacement":
                            self.assertTrue(replacement.try_acquire(
                                now_epoch=time.time() + runtime.scheduler.dispatcher.lease_seconds + 1))
                        elif mode == "same-process":
                            recover_generation(self, runtime)
                        else:
                            runtime.begin_shutdown()
                    response = request.result()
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
        with waiting_service_workspace() as (config, control, waiting, recorder):
            replacement = RecurringScheduleDispatcher(config.state_dir, owner_id="replacement")
            with serving(config, join_timeout=4) as runtime:
                executor = runtime.control_plane.executor
                executor.connector_runtime = recorder
                response = request_behind_takeover(self, executor.store, method, replacement, _post_json,
                                                   _url(runtime, waiting["run_id"]), _decision(waiting), AUTH_TOKEN)
                self.assertEqual(response, (503, {"error": "service is not ready"}))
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
        with waiting_service_workspace() as (config, control, first, recorder):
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
