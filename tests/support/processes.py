"""Loopback liveness probe for tests that must reap a whole owned process group."""

from contextlib import suppress
import socket


LOOPBACK_CHILD = """
import socket, sys
from pathlib import Path

with socket.socket() as server:
    server.bind(("127.0.0.1", 0))
    server.listen()
    server.settimeout(8)
    ready = Path(sys.argv[1])
    pending = ready.with_suffix(".pending")
    pending.write_text(str(server.getsockname()[1]))
    pending.replace(ready)
    for token in sys.argv[2:]:
        expected = token.encode("ascii")
        peer, _ = server.accept()
        with peer, peer.makefile("rb") as incoming:
            peer.settimeout(3)
            if incoming.read(len(expected)) == expected:
                peer.sendall(b"owned-child-canary")
                if token == "probe":
                    incoming.read(4)
"""


def probe_owned_listener(port, message, *, timeout):
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as peer:
        try:
            peer.sendall(message)
            expected = b"owned-child-canary"
            with peer.makefile("rb") as incoming:
                return incoming.read(len(expected)) == expected
        finally:
            if message == b"probe":
                with suppress(OSError):
                    peer.sendall(b"stop")
