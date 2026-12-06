import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import TestCase

from skill2workflow.adapters.http import request_bytes


class PooledHTTPTests(TestCase):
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
