"""Loopback-only HTTP servers for standalone smoke-test providers."""

import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer as _HTTPServer
from http.server import ThreadingHTTPServer as _ThreadingHTTPServer
from socketserver import TCPServer


class _NoReverseDns:
    def server_bind(self):
        if self.server_address[0] not in ('127.0.0.1', '::1'):
            raise ValueError('HTTP fixture must bind to numeric loopback')
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def serve_forever(self, poll_interval=0.01):
        return super().serve_forever(poll_interval=poll_interval)


class HTTPServer(_NoReverseDns, _HTTPServer):
    pass


class ThreadingHTTPServer(_NoReverseDns, _ThreadingHTTPServer):
    pass


class LoopbackPeer:
    """Own a listening socket and its serving thread for a test or smoke journey."""

    def __init__(self, handler, *, port=0, threaded=False, **attributes):
        server_type = ThreadingHTTPServer if threaded else HTTPServer
        self.server = server_type(("127.0.0.1", port), handler)
        try:
            for name, value in attributes.items():
                setattr(self.server, name, value)
            self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
            self.thread.start()
        except BaseException:
            self.server.server_close()
            raise

    def url(self, path=""):
        return f"http://127.0.0.1:{self.server.server_port}{path}"

    def close(self):
        try:
            self.server.shutdown()
        finally:
            self.server.server_close()
            self.thread.join(3)
        if self.thread.is_alive():
            raise TimeoutError("loopback server did not stop")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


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
    requests = []
    with LoopbackPeer(_RecordPost, port=port, requests=requests) as peer:
        yield peer.url(path), requests
