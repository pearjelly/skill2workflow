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


def _startup_failure(operation):
    try:
        operation()
    except BaseException as error:
        return error  # Keep the traceback and partially initialized runtime alive.
    raise AssertionError("startup unexpectedly succeeded")


class ASGICompatibilityTests(TestCase):
    def test_listener_bind_failure_releases_sqlite_handles_with_a_live_traceback(self):
        self._check_initialization_handles("sqlite")

    def test_invalid_embedded_storage_releases_the_scheduler_store(self):
        self._check_initialization_handles("unsupported")

    def _check_initialization_handles(self, storage):
        import errno
        import socket
        import sqlite3
        from dataclasses import replace
        from unittest.mock import patch
        from skill2workflow._sqlite_access import _RuntimeHandle

        handles = []
        initialize = _RuntimeHandle.__init__
        def observe(handle, *args, **options):
            initialize(handle, *args, **options)
            handles.append(handle.db)

        with TemporaryDirectory() as root, socket.create_server(("127.0.0.1", 0)) as occupied:
            config = replace(_service_config(Path(root)), port=occupied.getsockname()[1], storage=storage)
            with patch.object(_RuntimeHandle, "__init__", observe):
                error = _startup_failure(lambda: RuntimeService(config))
            if storage == "sqlite":
                self.assertIsInstance(error, OSError)
                self.assertEqual(error.errno, errno.EADDRINUSE)
            else:
                self.assertIsInstance(error, ValueError)
                self.assertEqual(str(error), "unsupported run storage: unsupported")
            self.assertIsNotNone(error.__traceback__)
            for db in handles:
                with self.assertRaises(sqlite3.ProgrammingError):
                    db.execute("select 1")

    def test_early_initialization_failure_closes_an_acquired_postgres_backend(self):
        from dataclasses import replace
        from unittest.mock import Mock, patch
        from skill2workflow.persistence.postgres import PostgresBackend

        backend, failure = Mock(spec=PostgresBackend), RuntimeError("telemetry initialization")
        with TemporaryDirectory() as directory:
            config = replace(_service_config(Path(directory)), storage="postgres")
            with patch("skill2workflow.persistence.postgres.inspect_workspace"), \
                    patch.object(PostgresBackend, "from_config", return_value=backend), \
                    patch("skill2workflow.service.RuntimeTelemetry", side_effect=failure):
                self.assertIs(_startup_failure(lambda: RuntimeService(config)), failure)
        backend.close.assert_called_once_with()

    def test_partial_signal_setup_restores_handlers_and_releases_listener(self):
        import signal
        import socket
        from unittest.mock import patch
        from skill2workflow.service import serve_runtime_service

        install, bind = signal.signal, socket.create_server
        previous = signal.getsignal(signal.SIGINT)
        failure, listeners = RuntimeError("cannot install SIGTERM"), []
        def capture(*args, **options):
            sock = bind(*args, **options)
            listeners.append(sock)
            return sock
        def refuse(signum, handler):
            if signum == signal.SIGTERM:
                raise failure
            return install(signum, handler)

        try:
            with TemporaryDirectory() as directory, patch.object(socket, "create_server", capture), \
                    patch.object(signal, "signal", refuse):
                config = _service_config(Path(directory))
                self.assertIs(_startup_failure(lambda: serve_runtime_service(config)), failure)
                self.assertEqual([sock.fileno() for sock in listeners], [-1])
                self.assertIs(signal.getsignal(signal.SIGINT), previous)
        finally:
            install(signal.SIGINT, previous)
            for listener in listeners:
                listener.close()

    def test_asgi_configuration_failure_releases_wakeup_sockets(self):
        import socket
        from unittest.mock import patch
        import uvicorn

        pair, sockets = socket.socketpair, []
        def capture():
            result = pair()
            sockets.extend(result)
            return result

        with TemporaryDirectory() as directory, patch.object(socket, "socketpair", capture):
            runtime = RuntimeService(_service_config(Path(directory)))
            failure = ValueError("invalid server configuration")
            close_storage = runtime.close_storage
            def close_with_error():
                close_storage()
                raise OSError("storage close diagnostic")
            with patch.object(uvicorn, "Config", side_effect=failure), patch.object(runtime, "close_storage", close_with_error):
                self.assertIs(_startup_failure(runtime.serve), failure)
            self.assertTrue(all(sock.fileno() == -1 for sock in sockets))

    def test_tenant_partial_scheduler_start_releases_heartbeat_and_lease(self):
        import threading
        from dataclasses import replace
        from unittest.mock import patch
        from skill2workflow.service import ServiceScheduleLoop

        with TemporaryDirectory() as directory:
            root = Path(directory)
            config = _service_config(root)
            tenant_state = root / "tenant"
            tenant_state.mkdir(mode=0o700)
            tenant_credentials = root / "tenant-credentials"
            tenant_credentials.mkdir(mode=0o700)
            access = root / "access.json"
            access.write_text(json.dumps({"workspaces": {"tenant": {
                "state_dir": str(tenant_state), "credential_dir": str(tenant_credentials),
            }}}))
            access.chmod(0o600)
            runtime = RuntimeService(replace(config, access_file=access))
            failure = RuntimeError("tenant deadline thread unavailable")
            start = ServiceScheduleLoop._start_worker
            stop = ServiceScheduleLoop.stop
            schedulers = []
            def stop_with_error(loop):
                stop(loop)
                raise OSError("tenant stop diagnostic")
            def fail_deadline(target, name):
                if name == "deadlines":
                    schedulers.append(target.__self__)
                    raise failure
                return start(target, name)
            try:
                with patch.object(ServiceScheduleLoop, "_start_worker", staticmethod(fail_deadline)), \
                        patch.object(ServiceScheduleLoop, "stop", stop_with_error):
                    def activate():
                        with TestClient(create_app(runtime)):
                            self.fail("tenant startup must fail")
                    self.assertIs(_startup_failure(activate), failure)
                scheduler, = schedulers
                self.assertIsInstance(scheduler._heartbeat_thread, threading.Thread)
                self.assertFalse(scheduler._heartbeat_thread.is_alive())
                self.assertFalse(scheduler.dispatcher.has_current_lease())
            finally:
                for scheduler in schedulers:
                    scheduler.stop()
                runtime._server.server_close()
                runtime.close_storage()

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

    def test_sigterm_delivered_to_worker_wakes_idle_main_listener(self):
        import subprocess
        import sys
        from textwrap import dedent

        if not sys.platform.startswith("linux"):
            self.skipTest("requires Linux thread signals and process wait channels")
        child = dedent("""
            import os, signal, socket, sys, threading, time
            from pathlib import Path
            from skill2workflow.service import serve_runtime_service
            from tests.test_service import _service_config

            ready = threading.Event()
            signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})

            def terminate_while_main_polls():
                signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGTERM})
                if not ready.wait(3):
                    os._exit(2)
                wait_channel = Path(f"/proc/{os.getpid()}/wchan")
                deadline = time.monotonic() + 2
                while "poll" not in wait_channel.read_text():
                    if time.monotonic() >= deadline:
                        os._exit(3)
                    time.sleep(0.001)
                # Only this worker admits SIGTERM, while the main thread waits for I/O.
                os.kill(os.getpid(), signal.SIGTERM)

            sender = threading.Thread(target=terminate_while_main_polls, daemon=True)
            reader, writer = socket.socketpair()
            with reader, writer:
                writer.setblocking(False)
                signal.set_wakeup_fd(writer.fileno())
                try:
                    sender.start()
                    serve_runtime_service(_service_config(Path(sys.argv[1])), ready_callback=lambda _: ready.set())
                finally:
                    previous = signal.set_wakeup_fd(-1)
                assert previous == writer.fileno()
            sender.join(1)
            assert not sender.is_alive()
        """)
        with TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, "-c", child, directory], capture_output=True, text=True, timeout=7)
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))

    def test_paged_discovery_checks_auth_body_and_query_before_reading(self):
        from unittest.mock import patch
        from tests.support.runtime import api_request

        with TemporaryDirectory() as directory, api_request(_service_config(Path(directory))) as send:
            for path, label, builder, read_error in (
                ("/api/v1/runs", "run page", "build_run_page_from_control", (400, "invalid cursor")),
                ("/api/v1/audit-events", "audit event page", "build_audit_event_page_from_control",
                 (503, "audit event page unavailable")),
            ):
                with self.subTest(path=path), patch("skill2workflow.service." + builder, side_effect=ValueError("invalid cursor")) as read:
                    invalid = path + "?unknown=1"
                    self.assertEqual(send("GET", invalid, {}, None), (401, {"error": "authentication required"}))
                    self.assertEqual(send("GET", invalid, {}, AUTH_TOKEN), (400, {"error": label + " request must not include a body"}))
                    self.assertEqual(send("GET", invalid, token=AUTH_TOKEN)[0], 400)
                    read.assert_not_called()
                    code, message = read_error
                    self.assertEqual(send("GET", path, token=AUTH_TOKEN), (code, {"error": message}))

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

    def test_native_vote_validates_path_before_workspace_authentication(self):
        from tests.support.runtime import asgi_client
        with TemporaryDirectory() as directory:
            runtime = RuntimeService(_service_config(Path(directory)))
            with asgi_client(runtime, ready=True) as client:
                path = "/api/v1/runs/run_missing/approval-votes/"
                response = client.get(path + "0")
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()["detail"][0]["loc"], ["path", "waiting_sequence"])
                response = client.get(path + "1")
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.headers["WWW-Authenticate"], "Bearer")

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

    def test_dispatch_and_telemetry_share_the_request_lookup(self):
        from unittest.mock import patch
        from starlette.datastructures import URL
        from skill2workflow import service_routes
        from tests.support.runtime import asgi_client

        with TemporaryDirectory() as tmp:
            runtime = RuntimeService(_service_config(Path(tmp)))
            with asgi_client(runtime, ready=True) as client, patch.object(service_routes, "match_route", wraps=service_routes.match_route) as lookup:
                headers = {"Authorization": "Bearer " + AUTH_TOKEN}
                path = "/api/v1/workflows"
                self.assertEqual(client.get(path, headers=headers).status_code, 200)
                lookup.assert_called_once_with("GET", path)
                lookup.reset_mock()

                raw = "/api/v1/%77orkflows"
                result = client.get(raw, headers=headers)
                self.assertEqual((result.status_code, result.json()), (405, {"error": "webhook requests must use POST"}))
                self.assertEqual([entry.args for entry in lookup.call_args_list], [("GET", path), ("GET", raw)])

                lookup.reset_mock()
                raw = "/api/v1/workflow-explanations/draft%3Freview/1"
                result = client.get(raw, headers=headers)
                self.assertEqual(result.status_code, 404)
                decoded = raw.replace("%3F", "?")
                # The drain guard uses Starlette's URL path. Its handling of a decoded
                # question mark differs across supported Starlette releases.
                drain_path = URL(scope={"path": decoded, "headers": []}).path
                paths = dict.fromkeys((decoded, raw, drain_path))
                self.assertEqual([entry.args for entry in lookup.call_args_list], [("GET", p) for p in paths])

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

    def test_waiting_http_replay_uses_the_acknowledged_terminal_receipt(self):
        from contextlib import nullcontext
        from unittest.mock import patch
        from skill2workflow.engine.worker_pool import WorkerPool
        from tests.support.runtime import asgi_client
        from tests.test_service import _approval_workflow

        with TemporaryDirectory() as tmp:
            runtime = RuntimeService(_service_config(Path(tmp)))
            runtime.control_plane.publish_workflow(_approval_workflow())
            path = "/api/v1/triggers/workflow_service_approval/0.1.0"
            headers = {"Authorization": "Bearer " + AUTH_TOKEN}
            with asgi_client(runtime, ready=True) as client:
                for status, error in ((200, None), (409, ValueError("unavailable")), (503, OSError("interrupted"))):
                    with self.subTest(status=status):
                        headers["Idempotency-Key"] = f"settled-{status}"
                        execution = patch.object(WorkerPool, "_execute", side_effect=error) if error else nullcontext()
                        with execution:
                            done = client.post(path + "?wait_ms=3000", headers=headers, json={})
                        self.assertEqual(done.status_code, status)
                        with patch.object(WorkerPool, "wait", side_effect=AssertionError("already settled")):
                            replay = client.post(path + "?wait_ms=3000", headers=headers, json={})
                        self.assertEqual((replay.status_code, replay.content), (status, done.content))

                headers["Idempotency-Key"] = "settled-cancelled"
                with patch.object(WorkerPool, "_start_commands", return_value=0):
                    job = client.post(path, headers=headers, json={})
                    self.assertEqual(job.status_code, 202)
                    stop = client.post("/runs/" + job.json()["run_id"] + "/cancel", headers=headers, json={})
                    self.assertEqual(stop.status_code, 200)
                location = job.headers["Location"]
                done = client.get(location, headers=headers)
                self.assertEqual(done.json()["status"], "cancelled")
                with patch.object(WorkerPool, "wait", side_effect=AssertionError("already settled")):
                    replay = client.post(path + "?wait_ms=3000", headers=headers, json={})
                self.assertEqual((replay.status_code, replay.content, replay.headers["Location"]), (202, done.content, location))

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
        resource = SimpleNamespace(runtime_service=service, headers=headers, _authentication_error=lambda: None,
                                   scope={"app": SimpleNamespace(state=state), "grant": "old"})
        with patch("skill2workflow.api.sse.anyio.current_time", side_effect=[0, 0, 16]):
            response = await events_response(resource, "run_demo")
            stream = response.body_iterator
            self.assertIn("id: 1", await anext(stream))
            with self.assertRaises(StopAsyncIteration):
                await anext(stream)
        access.identify.assert_called_once_with("Bearer previous")
