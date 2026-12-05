"""Loopback-only HTTP servers for standalone smoke-test providers."""

from http.server import HTTPServer as _HTTPServer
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
