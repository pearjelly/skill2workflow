import json
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from tests.support.state import cancellation_workflow
from tests.http_fixtures import HTTPServer

from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.executor import LocalExecutor
from skill2workflow.service import RuntimeService, ServiceConfig


AUTH_TOKEN = "loop48-cancellation-bearer-token-0123456789abcdef"


class CancellationTests(TestCase):
    def test_cancel_during_malformed_http_response_prevents_retry(self):
        started, release = threading.Event(), threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers['Content-Length']))
                self.server.calls += 1
                started.set()
                if release.wait(timeout=8):
                    self.connection.sendall(b'private-provider-canary\r\n\r\n')
                self.close_connection = True

            def log_message(self, *args):
                pass

        server = HTTPServer(('127.0.0.1', 0), Handler)
        server.calls = 0
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        worker = None
        errors, result = [], {}
        try:
            with TemporaryDirectory() as tmp:
                state_dir = Path(tmp)
                executor = LocalExecutor(state_dir, storage='sqlite')
                workflow = _connector_workflow(retries=3)
                workflow['nodes'][1]['connector'] = {
                    'id': 'http', 'kind': 'http',
                    'request': {'method': 'POST', 'url': 'http://127.0.0.1:' + str(server.server_address[1]) + '/',
                                'body': {'operation': 'example'}, 'timeout_ms': 10000},
                }

                def run():
                    try:
                        result.update(executor.run(workflow))
                    except Exception as error:
                        errors.append(error)

                worker = threading.Thread(target=run, daemon=True)
                worker.start()
                self.assertTrue(started.wait(timeout=5), 'HTTP request did not reach the receiver')
                runs = LocalExecutor(state_dir, storage='sqlite').list_runs()
                self.assertEqual(len(runs), 1)
                requested = LocalExecutor(state_dir, storage='sqlite').cancel(runs[0]['run_id'])
                self.assertEqual(requested['status'], 'cancel_requested')
                release.set()
                worker.join(timeout=8)
                self.assertFalse(worker.is_alive())
                self.assertEqual(errors, [])
                persisted = LocalExecutor(state_dir, storage='sqlite').get_run(result['run_id'])
                for state in (result, persisted):
                    self.assertEqual(state['status'], 'cancelled')
                    events = [event['type'] for event in state['events']]
                    self.assertIn('run_cancelled', events)
                    self.assertNotIn('node_retrying', events)
                    self.assertNotIn('end', state['node_results'])
                    self.assertNotIn('private-provider-canary', json.dumps(state))
                self.assertEqual(server.calls, 1)
        finally:
            release.set()
            if worker is not None:
                worker.join(timeout=8)
            server.shutdown()
            server.server_close()
            server_thread.join(timeout=3)
        self.assertFalse(server_thread.is_alive())

    def test_service_stop_timeout_reports_only_process_and_pipe_state(self):
        import io
        import os
        from contextlib import redirect_stderr
        from unittest.mock import Mock, call
        from scripts.cancellation_smoke import _stop_service

        marker = b"private-output-canary"
        for status, keep_writer in ((None, True), (0, True), (0, False)):
            with self.subTest(status=status, keep_writer=keep_writer):
                read_fd, write_fd = os.pipe()
                with os.fdopen(read_fd, "rb") as reader:
                    os.write(write_fd, marker)
                    if not keep_writer:
                        os.close(write_fd)
                    process = Mock(pid=os.getpid(), stderr=reader, returncode=status)
                    process.poll.return_value = status
                    process.communicate.side_effect = [subprocess.TimeoutExpired("service", 5), ("", "")]
                    diagnostic = io.StringIO()
                    try:
                        with redirect_stderr(diagnostic), self.assertRaisesRegex(RuntimeError, "did not stop after SIGTERM"):
                            _stop_service(process)
                    finally:
                        if keep_writer:
                            os.close(write_fd)
                    report = diagnostic.getvalue()
                    self.assertIn("child=" + ("running" if status is None else "exited"), report)
                    self.assertIn("kernel_wait=", report)
                    if sys.platform.startswith("linux"):
                        self.assertIn("stderr_writer=" + ("open" if keep_writer else "closed"), report)
                        self.assertIn(f"queued_stderr_bytes={len(marker)}", report)
                    self.assertNotIn(marker.decode(), report)
                    self.assertEqual(process.communicate.call_args_list, [call(timeout=5), call(timeout=5)])
                    process.kill.assert_called_once_with()

    def test_real_process_smoke_proves_concurrent_and_durable_cancellation(self):
        with TemporaryDirectory() as tmp:
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/cancellation_smoke.py",
                    "--work-dir",
                    str(Path(tmp) / "smoke"),
                ],
                cwd=str(Path(__file__).resolve().parents[1]),
                check=False,
                capture_output=True,
                text=True,
                timeout=20,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        evidence = json.loads(result.stdout)
        self.assertEqual(evidence["status"], "passed")
        self.assertTrue(evidence["checks"]["concurrent_request_persisted"])
        self.assertTrue(evidence["checks"]["external_attempt_recorded"])
        self.assertTrue(evidence["checks"]["successor_suppressed"])
        self.assertTrue(evidence["checks"]["waiting_cancel_immediate"])
        self.assertTrue(evidence["checks"]["compact_audit"])

    def test_waiting_run_cancellation_is_terminal_idempotent_and_not_resumable(self):
        for storage in ("json", "sqlite"):
            with self.subTest(storage=storage), TemporaryDirectory() as tmp:
                executor = LocalExecutor(Path(tmp), storage=storage)
                waiting = executor.run(_waiting_workflow())

                first = executor.cancel(waiting["run_id"])
                second = executor.cancel(waiting["run_id"])

                self.assertEqual(first["status"], "cancelled")
                self.assertEqual(second["status"], "cancelled")
                self.assertEqual(
                    [event["type"] for event in second["events"]].count("run_cancel_requested"),
                    1,
                )
                self.assertEqual(
                    [event["type"] for event in second["events"]].count("run_cancelled"),
                    1,
                )
                with self.assertRaisesRegex(ValueError, "not waiting"):
                    executor.resume(waiting["run_id"])

    def test_completed_and_failed_runs_reject_cancellation(self):
        with TemporaryDirectory() as tmp:
            executor = LocalExecutor(Path(tmp), storage="sqlite")
            completed = executor.run(_completed_workflow())

            with self.assertRaisesRegex(ValueError, "already completed"):
                executor.cancel(completed["run_id"])

    def test_stale_active_save_cannot_overwrite_a_waiting_cancellation(self):
        with TemporaryDirectory() as tmp:
            executor = LocalExecutor(Path(tmp), storage="sqlite")
            waiting = executor.run(_waiting_workflow())
            stale = executor.get_run(waiting["run_id"])

            executor.cancel(waiting["run_id"])
            stale["status"] = "running"
            stale["current_node"] = "end"
            executor.store.save(stale)
            persisted = executor.get_run(waiting["run_id"])

        self.assertEqual(stale["status"], "cancelled")
        self.assertEqual(persisted["status"], "cancelled")

    def test_running_connector_finishes_but_successor_never_starts_after_cancel(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            runtime = _BlockingRuntime()
            executor = LocalExecutor(
                state_dir,
                storage="sqlite",
                connector_runtime=runtime,
            )
            result = {}
            thread = threading.Thread(
                target=lambda: result.update(executor.run(_connector_workflow())),
                daemon=True,
            )
            thread.start()
            self.assertTrue(runtime.started.wait(timeout=2))

            requested = LocalExecutor(state_dir, storage="sqlite").cancel(
                runtime.run_id
            )
            runtime.release.set()
            thread.join(timeout=3)

            self.assertEqual(requested["status"], "cancel_requested")
            self.assertEqual(result["status"], "cancelled")
            self.assertIn("call", result["node_results"])
            self.assertNotIn("end", result["node_results"])
            self.assertFalse(thread.is_alive())

    def test_cancellation_requested_by_failed_attempt_prevents_retry(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            runtime = _CancelOnFirstAttemptRuntime(state_dir)
            executor = LocalExecutor(
                state_dir,
                storage="sqlite",
                connector_runtime=runtime,
            )

            result = executor.run(_connector_workflow(retries=3))

            self.assertEqual(result["status"], "cancelled")
            self.assertEqual(runtime.attempts, 1)
            self.assertNotIn("node_retrying", [event["type"] for event in result["events"]])

    def test_control_plane_writes_compact_cancellation_audit_once(self):
        with TemporaryDirectory() as tmp:
            control = LocalControlPlane(Path(tmp), storage="sqlite")
            control.publish_workflow(_waiting_workflow())
            waiting = control.run_published_workflow("workflow_cancel", "0.1.0")

            first = control.cancel_published_run(waiting["run_id"])
            second = control.cancel_published_run(waiting["run_id"])
            events = control.list_audit_events(run_id=waiting["run_id"])

            self.assertEqual(first["status"], "cancelled")
            self.assertEqual(second["status"], "cancelled")
            self.assertEqual(
                [event["type"] for event in events].count("run_cancel_requested"),
                1,
            )
            self.assertEqual(
                [event["type"] for event in events].count("run_cancelled"),
                1,
            )
            self.assertNotIn("reason", json.dumps(events))

    def test_control_plane_retries_cancellation_to_reconcile_audit_after_state_commit(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_waiting_workflow())
            waiting = control.run_published_workflow("workflow_cancel", "0.1.0")

            with patch(
                "skill2workflow.storage._append_audit_connection",
                side_effect=RuntimeError("audit append failed"),
            ):
                with self.assertRaisesRegex(RuntimeError, "audit append failed"):
                    control.cancel_published_run(waiting["run_id"])

            retried = control.cancel_published_run(waiting["run_id"])
            events = control.list_audit_events(run_id=waiting["run_id"])
            report = control.inspect_run_audit(run_id=waiting["run_id"])

        self.assertEqual(retried["status"], "cancelled")
        self.assertEqual(
            [event["type"] for event in events],
            ["run_started", "node_completed", "run_waiting", "run_cancel_requested", "run_cancelled"],
        )
        self.assertEqual(report["status"], "clean")

    def test_authenticated_service_route_cancels_waiting_run(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            token_file = root / "auth.token"
            token_file.write_text(AUTH_TOKEN, encoding="utf-8")
            token_file.chmod(0o600)
            credential_dir = root / "credentials"
            credential_dir.mkdir()
            credential_dir.chmod(0o700)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_waiting_workflow())
            control.publish_workflow(_completed_workflow())
            waiting = control.run_published_workflow("workflow_cancel", "0.1.0")
            completed = control.run_published_workflow("workflow_completed", "0.1.0")
            service = RuntimeService(
                ServiceConfig(
                    host="127.0.0.1",
                    port=0,
                    state_dir=state_dir,
                    storage="sqlite",
                    auth_token_file=token_file,
                    credential_dir=credential_dir,
                )
            )
            thread = threading.Thread(target=service.serve, daemon=True)
            thread.start()
            host, port = service.server_address
            url = f"http://{host}:{port}/runs/{waiting['run_id']}/cancel"
            try:
                denied_status, _ = _post(url)
                bad_body_status, _ = _post(
                    url, token=AUTH_TOKEN, payload={"reason": "must not persist"}
                )
                accepted_status, accepted = _post(url, token=AUTH_TOKEN)
                missing_status, _ = _post(
                    f"http://{host}:{port}/runs/run_missing123/cancel",
                    token=AUTH_TOKEN,
                )
                terminal_status, _ = _post(
                    f"http://{host}:{port}/runs/{completed['run_id']}/cancel",
                    token=AUTH_TOKEN,
                )
            finally:
                service.begin_shutdown()
                thread.join(timeout=3)

            self.assertEqual(denied_status, 401)
            self.assertEqual(bad_body_status, 400)
            self.assertEqual(accepted_status, 200)
            self.assertEqual(missing_status, 404)
            self.assertEqual(terminal_status, 409)
            self.assertEqual(accepted["status"], "cancelled")
            self.assertEqual(accepted["run_id"], waiting["run_id"])

    def test_authenticated_cancel_retry_repairs_audit_after_service_503(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            token_file = root / "auth.token"
            token_file.write_text(AUTH_TOKEN, encoding="utf-8")
            token_file.chmod(0o600)
            credential_dir = root / "credentials"
            credential_dir.mkdir()
            credential_dir.chmod(0o700)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_waiting_workflow())
            waiting = control.run_published_workflow("workflow_cancel", "0.1.0")
            service = RuntimeService(
                ServiceConfig(
                    host="127.0.0.1",
                    port=0,
                    state_dir=state_dir,
                    storage="sqlite",
                    auth_token_file=token_file,
                    credential_dir=credential_dir,
                )
            )
            thread = threading.Thread(target=service.serve, daemon=True)
            thread.start()
            host, port = service.server_address
            url = f"http://{host}:{port}/runs/{waiting['run_id']}/cancel"
            try:
                with patch.object(
                    service.control_plane.store,
                    "append_lifecycle_if_missing",
                    side_effect=RuntimeError("audit append failed"),
                ):
                    failed_status, failed = _post(url, token=AUTH_TOKEN)
                retried_status, retried = _post(url, token=AUTH_TOKEN)
            finally:
                service.begin_shutdown()
                thread.join(timeout=3)

            report = LocalControlPlane(state_dir, storage="sqlite").inspect_run_audit(
                run_id=waiting["run_id"]
            )

        self.assertEqual(failed_status, 503)
        self.assertEqual(failed, {"error": "service unavailable"})
        self.assertEqual(retried_status, 200)
        self.assertEqual(retried["status"], "cancelled")
        self.assertEqual(report["status"], "clean")
        self.assertFalse(thread.is_alive())


class _BlockingRuntime:
    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.run_id = ""

    def execute_connector(self, _node, credential_provider=None, context=None):
        self.run_id = str(context["_execution"]["run_id"])
        self.started.set()
        if not self.release.wait(timeout=3):
            raise AssertionError("test connector was not released")
        return {"status": "completed", "output": {}, "audit": {}}


class _CancelOnFirstAttemptRuntime:
    def __init__(self, state_dir):
        self.state_dir = state_dir
        self.attempts = 0

    def execute_connector(self, _node, credential_provider=None, context=None):
        self.attempts += 1
        LocalExecutor(self.state_dir, storage="sqlite").cancel(
            str(context["_execution"]["run_id"])
        )
        return {"status": "failed", "error": "synthetic failure", "output": {}}


def _post(url, token="", payload=None):
    body = {} if payload is None else payload
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        method="POST",
    )
    request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=3) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read().decode("utf-8"))
        finally:
            error.close()


def _waiting_workflow():
    workflow = cancellation_workflow("workflow_cancel", "Cancellation")
    workflow["workflow"]["status"] = "published"
    return workflow


def _completed_workflow():
    workflow = _waiting_workflow()
    workflow["workflow"]["id"] = "workflow_completed"
    workflow["nodes"] = [
        {"id": "start", "title": "start", "type": "start", "on_success": "end"},
        {"id": "end", "title": "end", "type": "end"},
    ]
    workflow["edges"] = [
        {"id": "edge_start_end", "from": "start", "to": "end", "label": "next"}
    ]
    return workflow


def _connector_workflow(retries=0):
    return {
        "schema_version": "0.1.0",
        "workflow": {
            "id": "workflow_connector_cancel",
            "name": "Connector cancellation",
            "version": "0.1.0",
            "status": "published",
            "policies": {"default_retry": {"max_attempts": retries}},
        },
        "entry": "start",
        "nodes": [
            {"id": "start", "title": "start", "type": "start", "on_success": "call"},
            {
                "id": "call", "title": "call",
                "type": "tool_call",
                "connector": {"id": "synthetic", "kind": "synthetic"},
                "on_success": "end",
                "on_failure": "failure",
            },
            {"id": "failure", "title": "failure", "type": "failure"},
            {"id": "end", "title": "end", "type": "end"},
        ],
        "edges": [
            {"id": "edge_start_call", "from": "start", "to": "call", "label": "next"},
            {"id": "edge_call_end", "from": "call", "to": "end", "label": "success"},
            {"id": "edge_call_failure", "from": "call", "to": "failure", "label": "failure"},
        ],
    }
