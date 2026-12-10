import ast
import copy
import http.client
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from skill2workflow import service, ui, webhooks
from skill2workflow.control_plane import LocalControlPlane
from tests.support.runtime import serving_address as _runtime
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

    def test_legacy_run_writes_validate_the_envelope_before_looking_up_the_run(self):
        with TemporaryDirectory() as directory:
            config = _service_config(Path(directory))
            with _runtime(config) as address:
                for action, body, expected in (
                    ("cancel", "{", "run cancellation body must be valid JSON"),
                    ("cancel", '{"private":1}', "run cancellation body must be an empty JSON object"),
                    ("resume", "{", "run resume body must contain approved boolean"),
                    ("resume", '{"approved":null}', "run resume body must contain approved boolean"),
                ):
                    with self.subTest(action=action, body=body):
                        path = "/runs/run_missing/" + action
                        self.assertEqual(_post(address, path, body, token=AUTH_TOKEN), (400, {"error": expected}))
                        self.assertEqual(_post(address, path, body), (401, {"error": "authentication required"}))
                for action, body in (("cancel", "{}"), ("resume", '{"approved":true}')):
                    self.assertEqual(_post(address, "/runs/run_missing/" + action, body, token=AUTH_TOKEN),
                                     (404, {"error": "run not found"}))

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

    def test_workspace_and_service_refuse_ambiguous_bodies_without_a_business_write(self):
        from tests.support.http import workspace_gateway

        with TemporaryDirectory() as directory:
            config = _service_config(Path(directory))
            control = LocalControlPlane(config.state_dir, storage="sqlite")
            workflow = _workflow()
            control.publish_workflow(workflow)
            document = json.dumps(workflow)
            duplicate_workflow = '{"workflow":' + document + ',"workflow":' + document + '}'
            cases = {
                "/api/v1/skill-compiles": '{"skill_markdown":"private-one","skill_markdown":"private-two"}',
                "/api/v1/workflow-validations": duplicate_workflow,
                "/api/v1/workflow-preflights/workflow_service/0.1.0": '{"input":{"same":1,"same":2}}',
                "/api/v1/triggers/workflow_service/0.1.0?wait_ms=3000": '{"input":{},"input":{}}',
                "/api/v1/workflow-releases": duplicate_workflow,
                "/api/v1/workflow-release-preflights": duplicate_workflow,
                "/api/v1/workflow-release-target-reviews": duplicate_workflow,
                "/runs/run_0123456789abcdef/resume": '{"approved":false,"approved":true}',
            }
            with _runtime(config) as service_address:
                service_url = "http://{}:{}".format(*service_address)
                with workspace_gateway(service_url=service_url, token_file=config.auth_token_file, once=False) as port:
                    for path, raw in cases.items():
                        with self.subTest(path=path):
                            status, result = _post(("127.0.0.1", port), path, raw)
                            self.assertEqual(status, 400)
                            self.assertNotIn("private-", json.dumps(result))
                    self.assertEqual(_post(("127.0.0.1", port), "/api/v1/workflow-validations",
                                           '{"workflow":' + document + '}')[0], 200)
            self.assertEqual(control.list_runs(), [])
            self.assertEqual(len(control.list_workflows()), 1)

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
