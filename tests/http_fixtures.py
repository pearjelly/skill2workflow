"""Owned HTTP fixtures with prompt shutdown, without changing runtime servers.

The stdlib's half-second idle polling interval dominates many short tests.
Only these test subclasses use a 10 ms default and skip reverse DNS at bind;
explicit intervals and HTTP handling, shutdown and close remain inherited.
"""

from http.server import HTTPServer as _HTTPServer
from http.server import ThreadingHTTPServer as _ThreadingHTTPServer
from socketserver import TCPServer


class _FixturePolling:
    def server_bind(self):
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def serve_forever(self, poll_interval=0.01):
        return super().serve_forever(poll_interval=poll_interval)


class HTTPServer(_FixturePolling, _HTTPServer):
    pass


class ThreadingHTTPServer(_FixturePolling, _ThreadingHTTPServer):
    pass
