import ast
import copy
import http.client
import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from skill2workflow import service, ui, webhooks
from skill2workflow.control_plane import LocalControlPlane
from tests.http_fixtures import HTTPServer
from tests.test_service import AUTH_TOKEN, _approval_workflow, _service_config, _workflow


def _post(address, route, body, *, token=''):
    connection = http.client.HTTPConnection(*address, timeout=3)
    try:
        headers = {'Content-Type': 'application/json'}
        if token:
            headers['Authorization'] = 'Bearer ' + token
        connection.request('POST', route, body=body.encode('utf-8'), headers=headers)
        response = connection.getresponse()
        return response.status, json.loads(response.read().decode('utf-8'))
    finally:
        connection.close()


@contextmanager
def _runtime(config):
    ready, holder = threading.Event(), {}
    thread = threading.Thread(target=service.serve_runtime_service, kwargs={
        'config': config,
        'ready_callback': lambda instance: (holder.update(service=instance), ready.set()),
    }, daemon=True)
    thread.start()
    try:
        if not ready.wait(3):
            raise AssertionError('synthetic runtime did not become ready')
        yield holder['service'].server_address
    finally:
        if 'service' in holder:
            holder['service'].begin_shutdown()
        thread.join(3)
        if thread.is_alive():
            raise AssertionError('synthetic runtime did not stop')


class HttpJsonAdmissionTests(TestCase):
    def test_webhook_refuses_repeated_fields_before_triggering(self):
        bodies = [
            '{"input":{},"input":{}}',
            '{"input":{"private-key-canary":"first","private-key-canary":"private-value-canary"}}',
            '{"input":{"same":1,"same":1}}',
            '{"input":{"same":1,"s\\u0061me":2}}',
            '{"input":{"中文":1,"\\u4e2d\\u6587":2}}',
            '{"input":{"rows":[{"nested":1,"nested":2}]}}',
            '{"idempotency_key":"first","idempotency_key":"second"}',
        ]
        for body in bodies:
            with self.subTest(body=body):
                control = SimpleNamespace(trigger_workflow=Mock())
                with self.assertRaises(webhooks.WebhookError) as error:
                    webhooks.handle_webhook_request(control, 'POST', '/webhooks/workflow_demo/0.1.0', body.encode('utf-8'))
                self.assertEqual(error.exception.status_code, 400)
                self.assertEqual(str(error.exception), 'webhook body must be valid JSON')
                self.assertNotIn('private-', str(error.exception))
                control.trigger_workflow.assert_not_called()

    def test_unique_webhook_fields_keep_types_order_and_separate_scopes(self):
        raw = ('{"input":{"large":9007199254740993,"decimal":1.0,"negative_zero":-0.0,'
               '"left":{"same":1},"right":{"same":2},"__proto__":{"literal":true},"中文":"保留"}}')
        decoded = webhooks._parse_json_body(raw.encode('utf-8'))['input']
        self.assertEqual(list(decoded), ['large', 'decimal', 'negative_zero', 'left', 'right', '__proto__', '中文'])
        control = SimpleNamespace(trigger_workflow=Mock(return_value={'accepted': True}))
        result = webhooks.handle_webhook_request(control, 'POST', '/webhooks/workflow_demo/0.1.0', raw.encode('utf-8'))
        self.assertEqual(result, {'accepted': True})
        value = control.trigger_workflow.call_args.args[0]['input']
        # Trigger normalization already canonicalizes key order; do not change
        # that existing execution/idempotency contract to preserve source order.
        self.assertEqual(list(value), sorted(value))
        self.assertEqual(value['large'], 9007199254740993)
        self.assertIs(type(value['large']), int)
        self.assertIs(type(value['decimal']), float)
        self.assertEqual(json.dumps(value['negative_zero']), '-0.0')
        self.assertEqual(value['left'], {'same': 1})
        self.assertEqual(value['right'], {'same': 2})
        self.assertEqual(value['__proto__'], {'literal': True})
        self.assertEqual(value['中文'], '保留')

    def test_duplicate_exception_keeps_no_source_document_or_private_values(self):
        from skill2workflow._json_values import request_json_object
        raw = '{"private-key-canary":1,"private-key-canary":"private-value-canary"}'
        with self.assertRaises(json.JSONDecodeError) as error:
            json.loads(raw, object_pairs_hook=request_json_object)
        self.assertEqual(error.exception.doc, '')
        self.assertEqual(error.exception.pos, 0)
        self.assertEqual(error.exception.msg, 'JSON document contains duplicate object keys')
        self.assertNotIn('private-', str(error.exception))

    def test_ambiguous_approval_never_consumes_a_waiting_gate(self):
        with TemporaryDirectory() as directory:
            config = _service_config(Path(directory))
            control = LocalControlPlane(config.state_dir, storage='sqlite')
            control.publish_workflow(_approval_workflow())
            waiting = control.run_published_workflow('workflow_service_approval', '0.1.0')
            route = '/runs/{}/resume'.format(waiting['run_id'])
            with _runtime(config) as address:
                for body in ('{"approved":false,"approved":true}',
                             '{"approved":true,"approved":true}',
                             '{"approved":false,"approv\\u0065d":true}'):
                    with self.subTest(body=body):
                        status, payload = _post(address, route, body, token=AUTH_TOKEN)
                        self.assertEqual(status, 400)
                        self.assertEqual(payload, {'error': 'run resume body must contain approved boolean'})
                        self.assertEqual(control.get_run(waiting['run_id'])['status'], 'waiting')
                        self.assertFalse(any(event['type'] == 'run_resumed' for event in control.list_audit_events()))
                status, payload = _post(address, route, '{"approved":false}', token=AUTH_TOKEN)
                self.assertEqual(status, 200)
                self.assertEqual(payload['status'], 'failed')
                self.assertEqual(sum(event['type'] == 'run_resumed' for event in control.list_audit_events()), 1)

    def test_authenticated_webhook_and_release_refuse_ambiguity_without_business_writes(self):
        with TemporaryDirectory() as directory:
            config = _service_config(Path(directory))
            control = LocalControlPlane(config.state_dir, storage='sqlite')
            workflow = _workflow()
            control.publish_workflow(workflow)
            workflow_json = json.dumps(workflow)
            revision = copy.deepcopy(workflow)
            revision['workflow']['version'] = '0.2.0'
            revision_json = json.dumps(revision)
            cases = [
                ('/webhooks/workflow_service/0.1.0', '{"input":{"private-key-canary":1,"private-key-canary":"private-value-canary"}}'),
                ('/api/v1/workflow-releases', '{"workflow":' + workflow_json + ',"workflow":' + revision_json + '}'),
                ('/api/v1/workflow-release-preflights', '{"workflow":' + workflow_json + ',"workflow":' + revision_json + '}'),
                ('/api/v1/workflow-preflights/workflow_service/0.1.0', '{"input":{"same":1,"same":2}}'),
            ]
            with _runtime(config) as address:
                for route, body in cases:
                    with self.subTest(route=route):
                        status, payload = _post(address, route, body, token=AUTH_TOKEN)
                        self.assertEqual(status, 400)
                        self.assertNotIn('private-', json.dumps(payload))
                self.assertEqual(control.list_runs(), [])
                self.assertEqual(len(control.list_workflows()), 1)
                self.assertFalse(any(event['type'] in {'run_started', 'run_resumed'} for event in control.list_audit_events()))

    def test_ui_rejects_ambiguity_before_local_compile_validation_or_forwarding(self):
        observed = []

        class Upstream(BaseHTTPRequestHandler):
            def do_POST(self):
                observed.append(self.rfile.read(int(self.headers['Content-Length'])))
                body = b'{"error":"synthetic unavailable"}'
                self.send_response(503)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        upstream = HTTPServer(('127.0.0.1', 0), Upstream)
        upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        upstream_thread.start()
        try:
            with TemporaryDirectory() as directory:
                token = Path(directory) / 'token'
                token.write_text(AUTH_TOKEN, encoding='utf-8')
                token.chmod(0o600)
                ready, holder = threading.Event(), {}
                thread = threading.Thread(target=ui.serve_ui, kwargs={
                    'host': '127.0.0.1', 'port': 0,
                    'service_url': 'http://127.0.0.1:{}'.format(upstream.server_port),
                    'auth_token_file': token,
                    'ready_callback': lambda server: (holder.update(server=server), ready.set()),
                }, daemon=True)
                thread.start()
                try:
                    self.assertTrue(ready.wait(3))
                    address = holder['server'].server_address
                    workflow_json = json.dumps(_workflow())
                    duplicate_workflow = '{"workflow":' + workflow_json + ',"workflow":' + workflow_json + '}'
                    cases = [
                        ('skill-compiles', '{"skill_markdown":"# Demo\\n## Steps\\n1. Record.","skill_markdown":"# Demo\\n## Steps\\n1. Record."}'),
                        ('workflow-validations', duplicate_workflow),
                        ('workflow-input-preflights', '{"workflow_id":"workflow_service","version":"0.1.0","input":{"same":1,"same":2}}'),
                        ('workflow-input-triggers', '{"workflow_id":"workflow_service","version":"0.1.0","idempotency_key":"same-key","input":{},"input":{}}'),
                        ('workflow-releases', duplicate_workflow),
                        ('workflow-release-preflights', duplicate_workflow),
                        ('workflow-release-target-reviews', duplicate_workflow),
                        ('runs/run_0123456789abcdef/resume', '{"approved":false,"approved":true}'),
                    ]
                    for route, body in cases:
                        with self.subTest(route=route):
                            status, payload = _post(address, '/api/v1/' + route, body)
                            self.assertEqual(status, 400)
                            self.assertNotIn('private-', json.dumps(payload))
                    self.assertEqual(observed, [])
                    status, _ = _post(address, '/api/v1/workflow-validations', '{"workflow":' + workflow_json + '}')
                    self.assertEqual(status, 200)
                finally:
                    if 'server' in holder:
                        holder['server'].shutdown()
                    thread.join(3)
                    self.assertFalse(thread.is_alive())
        finally:
            upstream.shutdown()
            upstream.server_close()
            upstream_thread.join(3)
            self.assertFalse(upstream_thread.is_alive())

    def test_every_http_json_reader_has_duplicate_field_admission(self):
        # Inspect the actual imported module, including an installed wheel;
        # configuration and historical-state readers are outside this loop.
        bypasses = []
        for module in (service, ui, webhooks):
            tree = ast.parse(Path(module.__file__).read_text(encoding='utf-8'))
            for function in ast.walk(tree):
                if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if not (function.name.startswith(('_handle_', '_serve_', '_read_live_'))
                        or function.name == '_parse_json_body'):
                    continue
                for call in ast.walk(function):
                    if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                            and isinstance(call.func.value, ast.Name) and call.func.value.id == 'json'
                            and call.func.attr in {'load', 'loads'}):
                        if not any(keyword.arg == 'object_pairs_hook'
                                   and isinstance(keyword.value, ast.Name)
                                   and keyword.value.id in {'request_json_object', '_draft_preflight_object'}
                                   for keyword in call.keywords):
                            bypasses.append((module.__name__, function.name, call.lineno))
        self.assertEqual(bypasses, [], 'HTTP readers must not silently collapse repeated fields')
