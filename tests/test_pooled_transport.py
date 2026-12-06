import threading
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import TestCase
from unittest.mock import patch

import anyio
from anyio.from_thread import start_blocking_portal

from skill2workflow.adapters.http import request_bytes
from skill2workflow.engine import io_window


class PooledHTTPTests(TestCase):
    def test_interrupt_cancels_an_admitted_request_before_leaving_the_io_window(self):
        admitted, stopped = threading.Event(), threading.Event()

        async def hold_request(*args):
            admitted.set()
            try:
                await anyio.sleep_forever()
            finally:
                stopped.set()

        with start_blocking_portal() as portal, ExitStack() as patches:
            start_task = portal.start_task_soon

            def interrupt_wait_after_admission(*args):
                future = start_task(*args)
                self.assertTrue(admitted.wait(2))
                patches.enter_context(patch.object(future, "result", side_effect=KeyboardInterrupt))
                return future

            with patch.object(portal, "start_task_soon", interrupt_wait_after_admission):
                with io_window.bind(("waiting-run",), None, lambda: False), self.assertRaises(KeyboardInterrupt):
                    io_window.request(portal, hold_request, "POST", "http://127.0.0.1/", {}, None, 30, 32, None)
            self.assertTrue(stopped.wait(2))
            self.assertNotIn("waiting-run", io_window._waiters)

    def test_keepalive_without_cookie_replay(self):
        calls = []

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                calls.append((self.client_address, self.headers.get("Cookie")))
                self.send_response(200)
                self.send_header("Set-Cookie", "private=session")
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/"
                for _ in range(2):
                    self.assertEqual(request_bytes("GET", url, {}, None, 2, 32)[2], b"ok")
            finally:
                server.shutdown()
                worker.join(2)
        self.assertEqual(calls, [(calls[0][0], None)] * 2)
