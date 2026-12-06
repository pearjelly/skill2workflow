import http.client
import http.server
import importlib
import inspect
from pathlib import Path
import threading
from unittest import TestCase
from unittest.mock import patch

from tests import http_fixtures


ROOT = Path(__file__).resolve().parents[1]


class HttpFixtureHelperTests(TestCase):
    def test_peer_closes_its_bound_socket_when_worker_start_fails(self):
        from tests.support.http import LoopbackServer

        bound = []
        bind = http_fixtures.HTTPServer.server_bind

        def observe(server):
            bind(server)
            bound.append(server.socket)

        try:
            with patch.object(http_fixtures.HTTPServer, 'server_bind', observe), \
                    patch('threading.Thread.start', side_effect=RuntimeError('cannot start fixture thread')):
                with self.assertRaisesRegex(RuntimeError, 'cannot start fixture thread'):
                    LoopbackServer(http.server.BaseHTTPRequestHandler)
            self.assertEqual([listener.fileno() for listener in bound], [-1])
        finally:
            for listener in bound:
                listener.close()

    def test_short_default_and_explicit_intervals_are_forwarded_without_global_patch(self):
        for server_class in (http_fixtures.HTTPServer, http_fixtures.ThreadingHTTPServer):
            with self.subTest(server_class=server_class.__name__):
                with server_class(('127.0.0.1', 0), http.server.BaseHTTPRequestHandler) as server, \
                     patch('http.server.HTTPServer.serve_forever') as run:
                    server.serve_forever()
                    run.assert_called_once_with(poll_interval=0.01)
                    run.reset_mock()
                    server.serve_forever(poll_interval=0.125)
                    run.assert_called_once_with(poll_interval=0.125)
        self.assertEqual(inspect.signature(http.server.HTTPServer.serve_forever)
                         .parameters['poll_interval'].default, 0.5)
        from skill2workflow import ui
        self.assertIs(ui.ThreadingHTTPServer, http.server.ThreadingHTTPServer)

    def test_real_protocol_request_and_clean_joined_shutdown_are_preserved(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                self.send_response(200)
                self.send_header('Content-Length', '7')
                self.end_headers()
                self.wfile.write(b'fixture')
        for server_class in (http_fixtures.HTTPServer, http_fixtures.ThreadingHTTPServer):
            with server_class(('127.0.0.1', 0), Handler) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)
                try:
                    connection.request('GET', '/fixture')
                    response = connection.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.read(), b'fixture')
                finally:
                    connection.close()
                    server.shutdown()
                    thread.join(3)
                self.assertFalse(thread.is_alive())

    def test_fixture_servers_bind_without_reverse_dns(self):
        for server_class in (http_fixtures.HTTPServer, http_fixtures.ThreadingHTTPServer):
            with self.subTest(server_class=server_class.__name__), patch(
                'socket.getfqdn', side_effect=AssertionError('unexpected reverse DNS')
            ):
                with server_class(('127.0.0.1', 0), http.server.BaseHTTPRequestHandler) as server:
                    self.assertEqual(server.server_name, '127.0.0.1')
                    self.assertGreater(server.server_port, 0)

    def test_standalone_smokes_use_loopback_servers_without_reverse_dns(self):
        helper = importlib.import_module('scripts.smoke_http_fixture')
        for name in ('http_assertion_smoke', 'skill_http_action_smoke', 'cancellation_smoke',
                     'security_boundary_smoke', 'interrupted_recovery_smoke'):
            module = importlib.import_module('scripts.' + name)
            self.assertIs(module.LoopbackPeer, helper.LoopbackPeer)
        self.assertIs(http_fixtures.HTTPServer, helper.HTTPServer)
        self.assertIs(http_fixtures.ThreadingHTTPServer, helper.ThreadingHTTPServer)
        for server_class in (helper.HTTPServer, helper.ThreadingHTTPServer):
            with self.subTest(server_class=server_class.__name__), patch(
                'socket.getfqdn', side_effect=AssertionError('unexpected reverse DNS')
            ):
                with server_class(('127.0.0.1', 0), http.server.BaseHTTPRequestHandler) as server:
                    self.assertEqual(server.server_name, '127.0.0.1')
                    self.assertGreater(server.server_port, 0)

    def test_owned_http_fixtures_share_the_test_only_helper(self):
        import tests
        self.assertEqual(Path(tests.__file__).resolve().parent, ROOT / 'tests')
        from tests.support.http import ConnectorPeer, LoopbackServer, json_peer, request_json

        for name, create in (
            ("loopback", lambda: LoopbackServer(json_peer("POST", {"ok": True}))),
            ("connector", ConnectorPeer),
        ):
            with self.subTest(peer=name), patch("socket.getfqdn", side_effect=AssertionError("unexpected reverse DNS")):
                with create() as peer:
                    self.assertIsInstance(peer.server, http_fixtures.HTTPServer)
                    host, port = peer.server.server_address
                    self.assertEqual(host, "127.0.0.1")
                    self.assertGreater(port, 0)
                    url = f"http://{host}:{port}/connector"
                    self.assertEqual(request_json("POST", url, {"case": name}), (200, {"ok": True}))
                    if name == "connector":
                        self.assertEqual(peer.requests[0]["body"], {"case": name})
                self.assertFalse(peer.thread.is_alive())
                self.assertEqual(peer.server.socket.fileno(), -1)
                with http_fixtures.HTTPServer((host, port), http.server.BaseHTTPRequestHandler) as rebound:
                    self.assertEqual(rebound.server_port, port)
