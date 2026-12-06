import gc
import json
import weakref
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, IsolatedAsyncioTestCase

from fastapi.testclient import TestClient

from skill2workflow.api.app import create_app
from skill2workflow.service import RuntimeService
from tests.test_service import _service_config, AUTH_TOKEN


class ASGICompatibilityTests(TestCase):
    def test_sigterm_during_lifecycle_log_drains_after_the_write(self):
        import signal
        import subprocess
        import sys
        from textwrap import dedent
        if not hasattr(signal, "SIGALRM"):
            self.skipTest("requires POSIX signals")
        child = dedent("""
            import json, os, signal
            from pathlib import Path
            from tempfile import TemporaryDirectory
            from skill2workflow.service import serve_runtime_service
            from skill2workflow.telemetry import OperationalEventLogger
            from tests.test_service import _service_config

            class Sink:
                def write(self, line):
                    event = json.loads(line)
                    if event["event_type"] == "service_lifecycle":
                        print(event["status"], flush=True)
                        if event["status"] == "ready":
                            signal.alarm(3)
                            os.kill(os.getpid(), signal.SIGTERM)
                def flush(self):
                    pass

            with TemporaryDirectory() as root:
                serve_runtime_service(_service_config(Path(root)), event_logger=OperationalEventLogger(Sink()))
                signal.alarm(0)
        """)
        result = subprocess.run([sys.executable, "-c", child], capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        self.assertEqual(result.stdout.splitlines(), ["starting", "ready", "draining", "stopped"])

    def test_discovery_response_is_checked_before_serializing_private_extra_fields(self):
        from unittest.mock import patch
        from skill2workflow import service

        with TemporaryDirectory() as directory:
            runtime = RuntimeService(_service_config(Path(directory)))
            self.addCleanup(runtime._server.server_close)
            report = service.build_run_list_from_control(runtime.control_plane, max_items=10)
            with TestClient(create_app(runtime)) as client, patch.object(
                service, "build_run_list_from_control", return_value={**report, "context": "private-extra-value"},
            ):
                reply = client.get("/runs", headers={"Authorization": "Bearer " + AUTH_TOKEN})
                self.assertEqual(reply.status_code, 503)
                self.assertEqual(reply.json(), {"error": "run list unavailable"})

    def test_trigger_contract_rejects_unrecognized_and_oversized_requests_before_admission(self):
        import sqlite3
        import httpx
        from contextlib import closing
        from skill2workflow.webhooks import MAX_REQUEST_BODY_BYTES
        from tests.support.runtime import serving
        from tests.test_service import _workflow

        with TemporaryDirectory() as directory, serving(_service_config(Path(directory))) as runtime:
            runtime.control_plane.publish_workflow(_workflow())
            headers = {"Authorization": "Bearer " + AUTH_TOKEN}
            with httpx.Client(base_url="http://{}:{}".format(*runtime.server_address), trust_env=False) as client:
                for path in ("/webhooks/workflow_service/0.1.0", "/webhooks/workflow_service/0.1.0?wait_ms=30",
                             "/api/v1/triggers/workflow_service/0.1.0"):
                    for body, status in ((b'{"actor_id":"private-field"}', 400),
                                         (b'{"source":{"unexpected":"private-field"}}', 400),
                                         (b" " * (MAX_REQUEST_BODY_BYTES + 1), 413)):
                        with self.subTest(path=path, size=len(body), status=status):
                            response = client.post(path, content=body, headers=headers)
                            self.assertEqual(response.status_code, status)
                            self.assertNotIn("private-field", response.text)
                path = "/api/v1/triggers/workflow_service/0.1.0?wait_ms=1&private-field=1"
                response = client.post(path, json={}, headers=headers)
                self.assertEqual(response.status_code, 400)
                self.assertNotIn("private-field", response.text)
                self.assertEqual(runtime.control_plane.list_runs(), [])
                with closing(sqlite3.connect(runtime.control_plane.executor.store.db_path)) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM worker_jobs").fetchone()[0], 0)

    def test_completed_service_is_collectible_after_a_real_lifespan(self):
        with TemporaryDirectory() as directory:
            runtime = RuntimeService(_service_config(Path(directory)))
            reference = weakref.ref(runtime)
            runtime.serve(lambda service: service.begin_shutdown())
            del runtime
            gc.collect()
            self.assertIsNone(reference(), "the ASGI handler registry retained the stopped runtime")

    def test_same_origin_authoring_and_registered_routes(self):
        with TemporaryDirectory() as tmp:
            runtime = RuntimeService(_service_config(Path(tmp)))
            self.addCleanup(runtime._server.server_close)
            with TestClient(create_app(runtime)) as client:
                self.assertEqual(client.get("/healthz").json()["status"], "ok")
                self.assertEqual(client.get("/api/v1/workflows").status_code, 401)
                headers = {"Authorization": "Bearer " + AUTH_TOKEN}
                self.assertEqual(client.get("/api/v1/workflows", headers=headers).status_code, 200)
                result = client.post("/api/v1/skill-compiles", headers=headers,
                                     json={"skill_markdown": "## Steps\n1. Inspect the record"})
                self.assertEqual(result.status_code, 200)
                workflow = result.json()["workflow"]
                validation = client.post("/api/v1/workflow-validations", headers=headers, json={"workflow": workflow})
                self.assertTrue(validation.json()["valid"])
                self.assertEqual(client.post("/api/v1/skill-compiles", json={}).status_code, 401)
                self.assertNotIn(AUTH_TOKEN, json.dumps(client.get("/openapi.json").json()))

    def test_stream_resumes_in_order_and_filters_private_fields(self):
        from tests.test_service import _approval_workflow
        with TemporaryDirectory() as tmp:
            runtime = RuntimeService(_service_config(Path(tmp)))
            self.addCleanup(runtime._server.server_close)
            dsl = _approval_workflow()
            state = runtime.control_plane.executor.run(dsl, context={"secret": "private-canary"})
            state = runtime.control_plane.executor.resume(state["run_id"], approved=True)
            path = "/api/v1/runs/" + state["run_id"] + "/events/stream"
            headers = {"Authorization": "Bearer " + AUTH_TOKEN, "Last-Event-ID": "2"}
            with TestClient(create_app(runtime)) as client:
                self.assertEqual(client.get(path).status_code, 401)
                reply = client.get(path, headers=headers)
                self.assertEqual(reply.headers["content-type"].split(";")[0], "text/event-stream")
                events = [json.loads(row[6:]) for row in reply.text.splitlines() if row.startswith("data: ")]
                self.assertEqual([item["sequence"] for item in events], list(range(3, len(state["events"]) + 1)))
                self.assertTrue(all(item["run_id"] == state["run_id"] for item in events))
                self.assertNotIn("private-canary", reply.text)
                self.assertEqual(client.get(path, headers={**headers, "Last-Event-ID": "9000"}).status_code, 409)
                self.assertEqual(client.get(path, headers={**headers, "Last-Event-ID": "-1"}).status_code, 400)

    def test_durable_admission_job_lookup_and_compatibility_wait(self):
        from tests.test_service import _approval_workflow
        with TemporaryDirectory() as tmp:
            runtime = RuntimeService(_service_config(Path(tmp)))
            self.addCleanup(runtime._server.server_close)
            runtime.control_plane.publish_workflow(_approval_workflow())
            runtime.scheduler.start()
            runtime._status = "ready"
            headers = {"Authorization": "Bearer " + AUTH_TOKEN, "Idempotency-Key": "review.2024"}
            path = "/api/v1/triggers/workflow_service_approval/0.1.0"
            with TestClient(create_app(runtime)) as client:
                self.assertEqual(client.post(path, json={}).status_code, 401)
                reply = client.post(path, headers=headers, json={"input": {}})
                self.assertEqual(reply.status_code, 202, reply.text)
                job = reply.json()
                location = reply.headers["location"]
                legacy = client.post("/webhooks/workflow_service_approval/0.1.0", json={"input": {}},
                                     headers={**headers, "Prefer": "return=minimal, Respond-Async"})
                self.assertEqual((legacy.status_code, legacy.json().get("job_id")), (202, job["job_id"]))
                self.assertEqual(client.get(location).status_code, 401)
                self.assertEqual(client.get(location, headers=headers).json()["job_id"], job["job_id"])
                replay = client.post(path + "?wait_ms=3000", headers=headers, json={"input": {}})
                self.assertEqual(replay.json()["run_id"], job["run_id"])
                self.assertEqual(replay.json()["run_status"], "waiting")
                path = "/api/v1/runs/" + job["run_id"] + "/resume?wait_ms=3000"
                resumed = client.post(path, headers=headers, json={"approved": True})
                self.assertEqual(resumed.json()["status"], "completed")
            runtime.scheduler.stop()

    def test_latency_histogram_uses_bounded_labels(self):
        with TemporaryDirectory() as tmp:
            runtime = RuntimeService(_service_config(Path(tmp)))
            self.addCleanup(runtime._server.server_close)
            headers = {"Authorization": "Bearer " + AUTH_TOKEN}
            with TestClient(create_app(runtime)) as http:
                http.get("/api/v1/workflows", headers=headers)
                metrics = http.get("/metrics", headers=headers).text
                self.assertIn('skill2workflow_http_request_duration_seconds_count{route="workflow_inventory"} 1', metrics)
                self.assertNotIn(AUTH_TOKEN, metrics)

    def test_native_request_counts_match_an_authenticated_stream_lifetime(self):
        from http.client import HTTPConnection
        from io import StringIO
        import time
        from tests.support.runtime import serving
        from tests.test_service import _approval_workflow, _get_raw
        from skill2workflow.telemetry import OperationalEventLogger
        with TemporaryDirectory() as tmp, serving(_service_config(Path(tmp))) as runtime:
            origin = "http://{}:{}".format(*runtime.server_address)
            logs = StringIO()
            runtime.event_logger = OperationalEventLogger(logs)
            workflow = _approval_workflow()
            state = runtime.control_plane.executor.run(workflow)
            run_path = "/api/v1/runs/" + state["run_id"]
            headers = {"Authorization": "Bearer " + AUTH_TOKEN}
            conn = HTTPConnection(*runtime.server_address, timeout=4)
            try:
                conn.request("GET", run_path + "/events/stream", headers=headers)
                with conn.getresponse() as stream:
                    self.assertEqual(stream.status, 200)
                    self.assertTrue(stream.readline().startswith(b"id: "))
                    self.assertEqual(_get_raw(origin + "/healthz")[0], 200)
                    self.assertEqual(_get_raw(origin + run_path + "/approval", token=AUTH_TOKEN)[0], 200)
                    counters = _get_raw(origin + "/metrics", token=AUTH_TOKEN)[2]
                    self.assertIn("skill2workflow_service_inflight_requests 1\n", counters)
                    self.assertIn('skill2workflow_http_requests_total{route="run_approval",status_class="2xx"} 1\n', counters)
                    self.assertIn('skill2workflow_http_requests_total{route="run_event_stream",status_class="2xx"} 0\n', counters)
            finally:
                conn.close()
            deadline = time.monotonic() + 3
            while runtime.telemetry.inflight_requests() and time.monotonic() < deadline:
                time.sleep(.01)
            counters = _get_raw(origin + "/metrics", token=AUTH_TOKEN)[2]
            self.assertIn("skill2workflow_service_inflight_requests 0\n", counters)
            self.assertIn('skill2workflow_http_requests_total{route="run_event_stream",status_class="2xx"} 1\n', counters)
            events = [json.loads(row) for row in logs.getvalue().splitlines()]
            self.assertEqual([event["route"] for event in events].count("run_event_stream"), 1)
            self.assertNotIn(state["run_id"], logs.getvalue())


class LiveStreamAccessTests(IsolatedAsyncioTestCase):
    async def test_revocation_ends_a_busy_replay_before_the_next_page(self):
        from email.message import Message
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from skill2workflow.api.sse import events_response
        access = Mock()
        access.identify.return_value = (None, "invalid")
        service = SimpleNamespace(status="ready")
        store = Mock()
        store.read_event_window.side_effect = lambda *a, after_sequence, **kw: (
            "running", 10000, [(after_sequence + 1, {"type": "node_completed", "node_id": "s"})])
        service.control_plane = SimpleNamespace(executor=SimpleNamespace(store=store))
        state = SimpleNamespace(access=access, workspaces={"default": (service, None)})
        headers = Message()
        headers["Authorization"] = "Bearer previous"
        resource = SimpleNamespace(runtime_service=service, headers=headers, _authenticate=lambda: True,
                                   scope={"app": SimpleNamespace(state=state), "grant": "old"})
        with patch("skill2workflow.api.sse.anyio.current_time", side_effect=[0, 0, 16]):
            response = await events_response(resource, "run_demo")
            stream = response.body_iterator
            self.assertIn("id: 1", await anext(stream))
            with self.assertRaises(StopAsyncIteration):
                await anext(stream)
        access.identify.assert_called_once_with("Bearer previous")
