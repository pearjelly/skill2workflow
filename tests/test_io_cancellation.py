import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from skill2workflow.control_plane import LocalControlPlane
from tests.http_fixtures import ThreadingHTTPServer
from tests.test_engine_checkpoints import chain


class IOCancellation(TestCase):
    def test_real_http_wait_is_aborted_by_run_cancel_and_deadline(self):
        started = threading.Event()
        release = threading.Event()
        class Hold(BaseHTTPRequestHandler):
            def do_GET(self):
                started.set()
                release.wait(5)
                self.send_response(200)
                self.end_headers()

            def log_message(self, *_):
                pass
        with ThreadingHTTPServer(("127.0.0.1", 0), Hold) as host, TemporaryDirectory() as tmp:
            thread = threading.Thread(target=host.serve_forever, daemon=True)
            thread.start()
            try:
                origin = f"http://127.0.0.1:{host.server_port}"
                control = LocalControlPlane(Path(tmp), storage="sqlite", execution_owner="worker")
                call = {"id": "http", "title": "HTTP", "type": "tool_call", "connector": {
                    "id": "http", "kind": "http", "request": {"url": origin, "timeout_ms": 4000}}}
                flow = chain([call])
                with ThreadPoolExecutor(max_workers=1) as pool:
                    done = pool.submit(control.executor.run, flow, assigned_run_id="run_cancelled")
                    self.assertTrue(started.wait(2))
                    control.executor.cancel("run_cancelled")
                    cancelled = done.result(timeout=1)
                    self.assertEqual(cancelled["status"], "cancelled")
                    events = [event["type"] for event in cancelled["events"]]
                    self.assertIn("connector_cancelled", events)
                    self.assertNotIn("connector_failed", events)
                    started.clear()
                    # A different OS process has no local transport future to wake.
                    remote = pool.submit(control.executor.run, flow, assigned_run_id="run_remote")
                    self.assertTrue(started.wait(2))
                    control.executor.store.request_cancellation("run_remote")
                    self.assertEqual(remote.result(timeout=2)["status"], "cancelled")
                call["timeout_ms"] = 120
                began = time.monotonic()
                result = control.executor.run(flow)
                self.assertEqual(result.get("error_code"), "node_timeout")
                self.assertLess(time.monotonic() - began, 1)
            finally:
                release.set()
                host.shutdown()
                thread.join()
