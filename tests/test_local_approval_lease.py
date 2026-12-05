import threading
import time
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.cli import main
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.executor import LocalExecutor
from skill2workflow.schedules import RecurringScheduleStore
from tests.test_approval_concurrency import _RecordingRuntime, _workflow
from tests.test_http_json_admission import _runtime
from tests.test_service import _service_config


def _waiting(state_dir, runtime):
    control = LocalControlPlane(state_dir, storage="sqlite", connector_runtime=runtime)
    control.publish_workflow(_workflow())
    return control, control.run_published_workflow("workflow_concurrent_approval", "0.1.0")


def _argv(state_dir, waiting):
    return ["resume-published", waiting["run_id"], "--state-dir", str(state_dir), "--storage", "sqlite",
            "--summary", "--expected-waiting-sequence", str(len(waiting["events"]))]


class LocalApprovalLeaseTests(TestCase):
    def test_only_one_local_reviewed_command_can_execute_the_same_waiting_gate(self):
        with TemporaryDirectory() as tmp:
            state_dir, runtime = Path(tmp), _RecordingRuntime()
            control, waiting = _waiting(state_dir, runtime)
            args = _argv(state_dir, waiting)
            entered, release = threading.Event(), threading.Event()
            outcome = {}
            resume = LocalExecutor.resume

            def pause_first(executor, *args, **kwargs):
                if not entered.is_set():
                    entered.set()
                    if not release.wait(4):
                        raise AssertionError("first command was not released")
                return resume(executor, *args, **kwargs)

            worker = threading.Thread(target=lambda: outcome.update(first=main(args)), daemon=True)
            with patch.object(LocalExecutor, "resume", new=pause_first), \
                    patch("skill2workflow.executor.ConnectorRuntime", return_value=runtime), \
                    redirect_stdout(StringIO()), redirect_stderr(StringIO()) as errors:
                worker.start()
                try:
                    self.assertTrue(entered.wait(3))
                    outcome["second"] = main(args)
                finally:
                    release.set()
                    worker.join(4)
            self.assertFalse(worker.is_alive())
            self.assertEqual(runtime.calls, ["effect_one"])
            self.assertEqual(outcome, {"first": 0, "second": 1})
            self.assertIn("local approval requires exclusive access", errors.getvalue())
            self.assertEqual(control.get_run(waiting["run_id"])["current_node"], "gate_two")

    def test_guarded_cli_does_not_read_credentials_or_decide_while_service_owns_lease(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            runtime = _RecordingRuntime()
            control, waiting = _waiting(config.state_dir, runtime)
            out, errors = StringIO(), StringIO()
            with _runtime(config), patch("skill2workflow.cli._credential_provider") as credentials, \
                    patch("skill2workflow.executor.ConnectorRuntime", return_value=runtime), \
                    redirect_stdout(out), redirect_stderr(errors):
                status = main(_argv(config.state_dir, waiting))
            self.assertEqual((status, out.getvalue(), runtime.calls), (1, "", []))
            credentials.assert_not_called()
            self.assertIn("service-approval-review", errors.getvalue())
            self.assertEqual(control.get_run(waiting["run_id"]), waiting)

    def test_lease_loss_after_an_admitted_effect_blocks_successors(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            state_dir, first_runtime = config.state_dir, _RecordingRuntime()
            control, first = _waiting(state_dir, first_runtime)
            second = control.resume_published_run(first["run_id"], approved=True)
            self.assertEqual(second["current_node"], "gate_two")
            store = RecurringScheduleStore(state_dir)
            runtime = _RecordingRuntime()
            effect = runtime.execute_connector

            def replace_lease(node, **kwargs):
                result = effect(node, **kwargs)
                if node["id"] == "effect_two":
                    with store._connection() as connection:
                        connection.execute("update scheduler_leases set owner_id = ?, expires_at = ?",
                                           ("replacement", time.time() + 60))
                return result

            runtime.execute_connector = replace_lease
            out, errors = StringIO(), StringIO()
            with patch("skill2workflow.executor.ConnectorRuntime", return_value=runtime), \
                    redirect_stdout(out), redirect_stderr(errors):
                status = main(_argv(state_dir, second))
            self.assertEqual(runtime.calls, ["effect_two"])
            self.assertEqual((status, out.getvalue()), (1, ""))
            self.assertIn("inspect", errors.getvalue())
            self.assertIn("--outcome-only", errors.getvalue())
            self.assertEqual(control.get_run(first["run_id"])["current_node"], "effect_two")
            with store._connection() as connection:
                self.assertEqual(connection.execute("select owner_id from scheduler_leases").fetchone(), ("replacement",))
                connection.execute("update scheduler_leases set expires_at = ?", (time.time() - 1,))
            with _runtime(config):
                recovered = control.get_run(first["run_id"])
                self.assertEqual(recovered["status"], "interrupted")
                self.assertEqual(recovered["current_node"], "effect_two")
                self.assertEqual(runtime.calls, ["effect_two"])
                self.assertEqual(len(control.list_audit_events(run_id=first["run_id"], event_type="run_interrupted")), 1)

    def test_guarded_sqlite_cli_does_not_initialize_missing_state(self):
        with TemporaryDirectory() as tmp:
            state = Path(tmp) / "missing"
            with redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()):
                status = main(_argv(state, {"run_id": "run_missing", "events": [{}]}))
            self.assertEqual((status, output.getvalue()), (1, ""))
            self.assertFalse(state.exists())
