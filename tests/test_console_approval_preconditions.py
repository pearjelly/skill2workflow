import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.ui import serve_ui
from tests.http_fixtures import HTTPServer
from tests.test_approval_preconditions import _service, _sequence
from tests.test_http_json_admission import _post
from tests.test_service import _service_config


@contextmanager
def _proxy(service_url, token_file):
    ready, holder = threading.Event(), {}
    thread = threading.Thread(target=serve_ui, kwargs={
        'host': '127.0.0.1', 'port': 0, 'service_url': service_url,
        'auth_token_file': token_file,
        'ready_callback': lambda server: (holder.update(server=server), ready.set()),
    }, daemon=True)
    thread.start()
    try:
        if not ready.wait(3):
            raise AssertionError('synthetic approval proxy did not become ready')
        yield holder['server'].server_address
    finally:
        if 'server' in holder:
            holder['server'].shutdown()
        thread.join(3)
        if thread.is_alive():
            raise AssertionError('synthetic approval proxy did not stop')


@contextmanager
def _upstream(status, observed):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers['Content-Length']))
            observed.append((self.path, self.headers.get('Authorization'), raw))
            request = json.loads(raw)
            payload = ({'run_id': 'run_console', 'approved': request['approved'], 'status': 'waiting'}
                       if status == 200 else {'error': 'private-upstream-error'})
            body = json.dumps(payload).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = HTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield 'http://{}:{}'.format(*server.server_address)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(3)
        if thread.is_alive():
            raise AssertionError('synthetic approval upstream did not stop')


class ConsoleApprovalPreconditionTests(TestCase):
    def test_proxy_preserves_exact_guard_and_legacy_body_without_browser_credentials(self):
        with TemporaryDirectory() as directory:
            config = _service_config(Path(directory))
            observed = []
            with _upstream(200, observed) as url, _proxy(url, config.auth_token_file) as address:
                for body in ('{"approved":true}', '{"approved":false,"expected_waiting_sequence":7}'):
                    status, payload = _post(address, '/api/v1/runs/run_console/resume', body)
                    self.assertEqual(status, 200)
                    self.assertEqual(payload['approved'], json.loads(body)['approved'])
                    self.assertNotIn('token', json.dumps(payload))
            self.assertEqual([entry[2] for entry in observed], [
                b'{"approved":true}', b'{"approved":false,"expected_waiting_sequence":7}'])
            self.assertTrue(all(entry[0] == '/runs/run_console/resume' for entry in observed))
            self.assertTrue(all(entry[1].startswith('Bearer ') for entry in observed))

    def test_proxy_refuses_invalid_or_ambiguous_guard_before_forwarding(self):
        with TemporaryDirectory() as directory:
            config = _service_config(Path(directory))
            bodies = [json.dumps({'approved': True, 'expected_waiting_sequence': value})
                      for value in (None, True, False, 0, -1, 1.0, 'private-guard-canary', 1_000_000_001)]
            bodies += ['{"approved":true,"expected_waiting_sequence":7,"expected_waiting_sequence":8}',
                       '{"approved":true,"expected_waiting_sequence":7,"extra":false}']
            with _proxy('http://127.0.0.1:9', config.auth_token_file) as address, \
                    patch('skill2workflow.ui.post_run_resume') as forward:
                for body in bodies:
                    status, payload = _post(address, '/api/v1/runs/run_console/resume', body)
                    self.assertEqual((status, payload), (400, {
                        'error': 'human gate decision body must contain approved boolean'}))
                forward.assert_not_called()

    def test_guarded_upstream_refusal_is_fixed_and_never_retried_without_guard(self):
        with TemporaryDirectory() as directory:
            config = _service_config(Path(directory))
            observed = []
            with _upstream(400, observed) as url, _proxy(url, config.auth_token_file) as address:
                status, payload = _post(address, '/api/v1/runs/run_console/resume',
                                        '{"approved":true,"expected_waiting_sequence":7}')
                self.assertEqual((status, payload), (400, {'error': 'guarded human gate decision was refused'}))
            self.assertEqual(len(observed), 1)
            self.assertEqual(json.loads(observed[0][2]), {'approved': True, 'expected_waiting_sequence': 7})
            self.assertNotIn('private-', json.dumps(payload))

    def test_real_proxy_rejects_stale_view_without_consuming_later_gate(self):
        with TemporaryDirectory() as directory, _service(Path(directory)) as (service, runtime, first, config):
            url = 'http://{}:{}'.format(*service.server_address)
            route = '/api/v1/runs/{}/resume'.format(first['run_id'])
            with _proxy(url, config.auth_token_file) as address:
                status, _ = _post(address, route, json.dumps({
                    'approved': True, 'expected_waiting_sequence': _sequence(first)}))
                self.assertEqual(status, 200)
                second = service.control_plane.get_run(first['run_id'])
                self.assertEqual(second['current_node'], 'gate_two')
                for approved in (True, False):
                    status, payload = _post(address, route, json.dumps({
                        'approved': approved, 'expected_waiting_sequence': _sequence(first)}))
                    self.assertEqual((status, payload), (409, {'error': 'run is not waiting'}))
                    self.assertEqual(service.control_plane.get_run(first['run_id']), second)
                status, result = _post(address, route, json.dumps({
                    'approved': False, 'expected_waiting_sequence': _sequence(second)}))
                self.assertEqual((status, result['status']), (200, 'failed'))
            self.assertEqual(runtime.calls, ['effect_one'])
            decisions = service.control_plane.list_audit_events(run_id=first['run_id'], event_type='run_resumed')
            self.assertEqual([event['approved'] for event in decisions], [True, False])
