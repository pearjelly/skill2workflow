"""Numeric loopback listeners used by the standalone UI and webhook CLIs."""
import socket
from http.server import HTTPServer, ThreadingHTTPServer
from socketserver import TCPServer


def loopback_host(host, label):
    host = str(host).lower()
    if host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError(f"{label} must bind to a loopback host")
    return "127.0.0.1" if host == "localhost" else host


def local_listener(host, port, handler, *, threaded=False):
    class Listener(ThreadingHTTPServer if threaded else HTTPServer):
        address_family = socket.AF_INET6 if host == "::1" else socket.AF_INET

        def server_bind(self):
            TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]

    return Listener((host, int(port)), handler)
