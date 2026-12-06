"""Loopback-only HTTP servers for standalone smoke-test providers."""

import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer as _HTTPServer
from http.server import ThreadingHTTPServer as _ThreadingHTTPServer
from socketserver import TCPServer


class _NoReverseDns:
    def server_bind(self):
        if self.server_address[0] != '127.0.0.1':
            raise ValueError('smoke HTTP fixture must bind to IPv4 loopback')
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class HTTPServer(_NoReverseDns, _HTTPServer):
    pass


class ThreadingHTTPServer(_NoReverseDns, _ThreadingHTTPServer):
    pass


class _RecordPost(BaseHTTPRequestHandler):
    def do_POST(self):
        data = self.rfile.read(int(self.headers.get("Content-Length", "0") or "0"))
        self.server.requests.append({"method": "POST", "path": self.path, "headers": dict(self.headers.items()),
                                     "body": json.loads(data.decode("utf-8")) if data else {}})
        payload = b'{"ok": true, "received": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format, *args):
        pass


@contextmanager
def recorded_posts(path, port=0):
    """Serve a real loopback connector and retain its observed requests."""
    with HTTPServer(("127.0.0.1", port), _RecordPost) as server:
        server.requests = []
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}{path}", server.requests
        finally:
            server.shutdown()
            thread.join()
