import copy
import io
import json
import http.client
import selectors
import socket
import socketserver
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from contextlib import closing
from pathlib import Path
from http.server import BaseHTTPRequestHandler
from tests.http_fixtures import HTTPServer
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import ANY, patch
from datetime import datetime, timedelta, timezone

from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.backup import create_state_backup
from skill2workflow.service import (
    SERVICE_SCHEMA_VERSION,
    FileBearerTokenAuthenticator,
    MAX_AUTH_TOKEN_BYTES,
    MAX_SERVICE_CONFIG_BYTES,
    MAX_CONCURRENT_BUSINESS_REQUESTS,
    MAX_LIVE_CONTROL_SNAPSHOT_BYTES,
    MAX_AUDIT_CONSISTENCY_RESPONSE_BYTES,
    MAX_AUDIT_INTEGRITY_RESPONSE_BYTES,
    MAX_RUNTIME_INFO_RESPONSE_BYTES,
    RuntimeService,
    ServiceScheduleLoop,
    ServiceConfig,
    _http_server,
    load_service_config,
    serve_runtime_service,
)
from skill2workflow.schedules import (
    LocalScheduleRunner, RecurringScheduleDispatcher, RecurringScheduleStore, SchedulerLeaseError,
)
from skill2workflow.service_client import (
    ServiceActionError,
    post_workflow_release_preflight,
    post_workflow_release_target_review,
    post_workflow_release,
    post_workflow_promotion,
    post_workflow_deprecation,
    fetch_workflow_inventory,
    fetch_operational_readiness,
    fetch_workflow_diff,
    fetch_workflow_explanation,
    fetch_workflow_preflight,
    post_workflow_trigger,
)
from skill2workflow.service_bootstrap import rotate_service_token
from skill2workflow.telemetry import RuntimeTelemetry


AUTH_TOKEN = "loop42-test-bearer-token-0123456789abcdef"


class ServiceConfigTests(TestCase):
    def test_runtime_localhost_binds_numeric_loopback_without_name_resolution(self):
        real_bind, observed = socket.socket.bind, []

        def bind(sock, address):
            observed.append(address)
            return real_bind(sock, address)

        with patch.object(socket.socket, 'bind', new=bind):
            with _http_server('localhost', 0, BaseHTTPRequestHandler):
                pass
        self.assertEqual(observed[0][0], '127.0.0.1')

    def test_runtime_http_server_serves_loopback_without_reverse_dns(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header('Content-Length', '2')
                self.end_headers()
                self.wfile.write(b'ok')

            def log_message(self, *_args):
                pass

        hosts = ['127.0.0.1']
        if socket.has_ipv6:
            try:
                with closing(socket.socket(socket.AF_INET6, socket.SOCK_STREAM)) as probe:
                    probe.bind(('::1', 0))
            except OSError:
                pass
            else:
                hosts.append('::1')
        for host in hosts:
            with self.subTest(host=host), patch('socket.getfqdn', side_effect=AssertionError('unexpected reverse DNS')):
                with _http_server(host, 0, Handler) as server:
                    self.assertEqual(server.server_name, host)
                    self.assertFalse(server.daemon_threads)
                    self.assertTrue(server.block_on_close)
                    thread = threading.Thread(target=server.handle_request)
                    thread.start()
                    try:
                        with closing(http.client.HTTPConnection(host, server.server_port, timeout=3)) as connection:
                            connection.request('GET', '/')
                            response = connection.getresponse()
                            self.assertEqual((response.status, response.read()), (200, b'ok'))
                    finally:
                        thread.join(timeout=3)
                    self.assertFalse(thread.is_alive())

    def test_runtime_service_derives_lark_token_and_observes_secret_rotation(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = _service_config(root)
            app_secret = config.credential_dir / "lark_app_secret"
            app_secret.write_text("first-private-secret", encoding="utf-8")
            app_secret.chmod(0o600)
            config = ServiceConfig(
                config.host,
                config.port,
                config.state_dir,
                config.storage,
                config.auth_token_file,
                config.credential_dir,
                config.backup_parent_dir,
                config.http_allowed_origins,
                {
                    "handle": "lark_bot_access_token",
                    "app_id": "cli_example",
                    "app_secret_handle": "lark_app_secret",
                },
            )
            responses = [
                io.BytesIO(b'{"code":0,"tenant_access_token":"first-token"}'),
                io.BytesIO(b'{"code":0,"tenant_access_token":"second-token"}'),
            ]
            with patch("skill2workflow.credentials.urllib.request.build_opener") as opener:
                opener.return_value.open.side_effect = responses
                service = RuntimeService(config)
                try:
                    self.assertEqual(service.credential_provider.resolve("lark_bot_access_token"), "first-token")
                    app_secret.write_text("rotated-private-secret", encoding="utf-8")
                    self.assertEqual(service.credential_provider.resolve("lark_bot_access_token"), "second-token")
                    with self.assertRaisesRegex(Exception, "credential handle not found: lark_app_secret"):
                        service.credential_provider.resolve("lark_app_secret")
                finally:
                    service._server.server_close()
            sent = [json.loads(call.args[0].data.decode("utf-8")) for call in opener.return_value.open.call_args_list]
            self.assertEqual(sent, [
                {"app_id": "cli_example", "app_secret": "first-private-secret"},
                {"app_id": "cli_example", "app_secret": "rotated-private-secret"},
            ])
    def test_load_service_config_rejects_oversized_file_before_opening(self):
        with TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "service.json"
            config_path.write_bytes(b"{" + b"x" * MAX_SERVICE_CONFIG_BYTES)
            config_path.chmod(0o600)

            with patch("skill2workflow.service.os.open") as open_file:
                with self.assertRaisesRegex(ValueError, "size limit"):
                    load_service_config(config_path)

            open_file.assert_not_called()

    def test_load_service_config_rejects_symlink_and_path_replacement(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "target.json"
            config_path = root / "service.json"
            replacement = root / "replacement.json"
            payload = {
                "schema_version": SERVICE_SCHEMA_VERSION,
                "service": {"host": "127.0.0.1", "port": 8080},
                "runtime": {"state_dir": str(root / "state"), "storage": "sqlite"},
                "auth": {
                    "provider": "bearer_token_file",
                    "token_file": str(root / "ingress.token"),
                },
                "credentials": {
                    "provider": "directory",
                    "directory": str(root / "credentials"),
                },
            }
            target.write_text(json.dumps(payload), encoding="utf-8")
            target.chmod(0o600)
            config_path.symlink_to(target)

            with self.assertRaisesRegex(ValueError, "regular non-symlink"):
                load_service_config(config_path)

            config_path.unlink()
            config_path.write_text(json.dumps(payload), encoding="utf-8")
            config_path.chmod(0o600)
            replacement.write_text(json.dumps(payload), encoding="utf-8")
            replacement.chmod(0o600)
            real_open = __import__("os").open
            replaced = False

            def replace_before_open(path, flags, *args):
                nonlocal replaced
                if Path(path) == config_path and not replaced:
                    replaced = True
                    replacement.replace(config_path)
                return real_open(path, flags, *args)

            with patch("skill2workflow.service.os.open", side_effect=replace_before_open):
                with self.assertRaisesRegex(ValueError, "changed while being read"):
                    load_service_config(config_path)

    def test_load_service_config_rejects_growth_after_bounded_read(self):
        with TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "service.json"
            config_path.write_text("{}", encoding="utf-8")
            config_path.chmod(0o600)

            with patch(
                "skill2workflow.service.os.read",
                return_value=b"x" * (MAX_SERVICE_CONFIG_BYTES + 1),
            ):
                with self.assertRaisesRegex(ValueError, "size limit"):
                    load_service_config(config_path)

    def test_load_service_config_accepts_explicit_loopback_sqlite_configuration(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config_path = root / "service.json"
            state_dir = root / "state"
            token_file = root / "ingress.token"
            credential_dir = root / "credentials"
            config_path.write_text(
                json.dumps(
                    {
                        "schema_version": SERVICE_SCHEMA_VERSION,
                        "service": {"host": "127.0.0.1", "port": 8080},
                        "runtime": {"state_dir": str(state_dir), "storage": "sqlite"},
                        "auth": {
                            "provider": "bearer_token_file",
                            "token_file": str(token_file),
                        },
                        "credentials": {
                            "provider": "directory",
                            "directory": str(credential_dir),
                        },
                    }
                ),
                encoding="utf-8",
            )

            config = load_service_config(config_path)

        self.assertEqual(config.host, "127.0.0.1")
        self.assertEqual(config.port, 8080)
        self.assertEqual(config.state_dir, state_dir)
        self.assertEqual(config.storage, "sqlite")
        self.assertEqual(config.auth_token_file, token_file)
        self.assertEqual(config.credential_dir, credential_dir)

    def test_load_service_config_rejects_unversioned_non_loopback_or_json_runtime(self):
        invalid_configs = [
            {
                "service": {"host": "127.0.0.1", "port": 8080},
                "runtime": {"state_dir": "/tmp/state", "storage": "sqlite"},
            },
            {
                "schema_version": SERVICE_SCHEMA_VERSION,
                "service": {"host": "0.0.0.0", "port": 8080},
                "runtime": {"state_dir": "/tmp/state", "storage": "sqlite"},
                "auth": {"provider": "bearer_token_file", "token_file": "/tmp/auth-token"},
                "credentials": {"provider": "directory", "directory": "/tmp/credentials"},
            },
            {
                "schema_version": SERVICE_SCHEMA_VERSION,
                "service": {"host": "127.0.0.1", "port": 8080},
                "runtime": {"state_dir": "/tmp/state", "storage": "json"},
                "auth": {"provider": "bearer_token_file", "token_file": "/tmp/auth-token"},
                "credentials": {"provider": "directory", "directory": "/tmp/credentials"},
            },
            {
                "schema_version": SERVICE_SCHEMA_VERSION,
                "service": {"host": "127.0.0.1", "port": 8080},
                "runtime": {"state_dir": "/tmp/state", "storage": "sqlite"},
                "auth": {"provider": "inline", "token": "must-not-be-accepted"},
                "credentials": {"provider": "directory", "directory": "/tmp/credentials"},
            },
        ]

        with TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "service.json"
            for payload in invalid_configs:
                with self.subTest(payload=payload):
                    config_path.write_text(json.dumps(payload), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        load_service_config(config_path)

    def test_load_service_config_accepts_exact_http_origin_upper_bound(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config_path = root / "service.json"
            config_path.write_text(
                json.dumps(
                    {
                        "schema_version": SERVICE_SCHEMA_VERSION,
                        "service": {"host": "127.0.0.1", "port": 8080},
                        "runtime": {
                            "state_dir": str(root / "state"),
                            "storage": "sqlite",
                            "http_allowed_origins": [
                                "HTTPS://Example.com:443",
                                "http://api.example.com:80",
                            ],
                        },
                        "auth": {
                            "provider": "bearer_token_file",
                            "token_file": str(root / "ingress.token"),
                        },
                        "credentials": {
                            "provider": "directory",
                            "directory": str(root / "credentials"),
                        },
                    }
                ),
                encoding="utf-8",
            )
            config = load_service_config(config_path)

        self.assertEqual(
            config.http_allowed_origins,
            ("https://example.com", "http://api.example.com"),
        )

    def test_load_service_config_rejects_invalid_http_origin_policy(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config_path = root / "service.json"
            base = {
                "schema_version": SERVICE_SCHEMA_VERSION,
                "service": {"host": "127.0.0.1", "port": 8080},
                "runtime": {
                    "state_dir": str(root / "state"),
                    "storage": "sqlite",
                },
                "auth": {
                    "provider": "bearer_token_file",
                    "token_file": str(root / "ingress.token"),
                },
                "credentials": {
                    "provider": "directory",
                    "directory": str(root / "credentials"),
                },
            }
            for origins in (
                [],
                ["https://example.com/path"],
                ["https://example.com", "https://EXAMPLE.com/"],
            ):
                with self.subTest(origins=origins):
                    payload = json.loads(json.dumps(base))
                    payload["runtime"]["http_allowed_origins"] = origins
                    config_path.write_text(json.dumps(payload), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        load_service_config(config_path)


class RuntimeServiceTests(TestCase):
    def test_remote_detailed_preflight_explains_non_object_root_body(self):
        from contextlib import redirect_stdout
        from skill2workflow.cli import main
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _service_config(root)
            control = LocalControlPlane(config.state_dir, storage='sqlite')
            workflow = _workflow()
            workflow["nodes"][0]["on_success"] = "call_api"
            workflow['nodes'][1] = {'id': 'call_api', 'type': 'tool_call', 'title': 'Call', 'on_success': 'end',
                'connector': {'id': 'http', 'kind': 'http', 'request': {'url': 'https://example.invalid',
                    'body': 'private-body-canary', 'input_mapping': [{'from': '/input/v', 'to': '/body/v', 'required': False}]}}}
            workflow['nodes'].append({'id': 'end', 'type': 'end', 'title': 'End'})
            workflow['edges'] = [{'id': 'start_call', 'from': 'start', 'to': 'call_api'},
                                 {'id': 'call_end', 'from': 'call_api', 'to': 'end'}]
            control.publish_workflow(workflow)
            ready, holder = threading.Event(), {}
            thread = threading.Thread(target=serve_runtime_service, kwargs={
                'config': config, 'ready_callback': lambda service: (holder.update({'service': service}), ready.set())}, daemon=True)
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder['service'].server_address
            try:
                report = fetch_workflow_preflight(f'http://{host}:{port}', config.auth_token_file,
                    'workflow_service', '0.1.0', http_mapping_checks=True)
                output = io.StringIO()
                with redirect_stdout(output):
                    status = main(['service-workflow-preflight', 'workflow_service', '--version', '0.1.0',
                        '--service-url', f'http://{host}:{port}', '--auth-token-file', str(config.auth_token_file),
                        '--http-mapping-checks', '--format', 'text'])
            finally:
                holder["service"].begin_shutdown()
                thread.join(timeout=3)
            self.assertEqual(report['issues'][0]['code'], 'http_body_parent_invalid')
            self.assertFalse(report['ready'])
            self.assertNotIn('private-body-canary', json.dumps(report))
            self.assertEqual(status, 1)
            self.assertIn('Make each HTTP body mapping parent an object', output.getvalue())
            self.assertNotIn('private-body-canary', output.getvalue())
            self.assertFalse(thread.is_alive())

    def test_detailed_remote_preflight_omits_undeclared_input_names(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _service_config(root)
            control = LocalControlPlane(config.state_dir, storage='sqlite')
            workflow = _workflow()
            workflow['input_schema'] = {'type': 'object', 'properties': {}, 'additionalProperties': False}
            control.publish_workflow(workflow)
            ready, holder = threading.Event(), {}
            thread = threading.Thread(target=serve_runtime_service, kwargs={
                'config': config, 'ready_callback': lambda service: (holder.update({'service': service}), ready.set())}, daemon=True)
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder['service'].server_address
            base = f'http://{host}:{port}'
            try:
                report = fetch_workflow_preflight(base, config.auth_token_file, 'workflow_service', '0.1.0',
                    input_value={'private-key-canary': 'private-value-canary'}, input_present=True, http_mapping_checks=True)
            finally:
                holder['service'].begin_shutdown()
                thread.join(timeout=3)
            self.assertEqual(report['input']['error_code'], 'input_unknown_property')
            self.assertEqual(report['input']['error_path'], ['input'])
            self.assertEqual(report['issues'][0]['path'], ['input'])
            self.assertNotIn('private-key-canary', json.dumps(report))
            self.assertNotIn('private-value-canary', json.dumps(report))
            self.assertFalse(thread.is_alive())

    def test_opt_in_remote_http_preflight_is_bounded_read_only_and_versioned(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / 'state'
            config = _service_config(root, state_dir=state_dir)
            control = LocalControlPlane(state_dir, storage='sqlite')
            workflow = _workflow()
            workflow['nodes'][0]['on_success'] = 'call_api'
            workflow['nodes'][1] = {'id': 'call_api', 'type': 'tool_call', 'title': 'Call',
                                    'on_success': 'end', 'connector': {'id': 'http', 'kind': 'http',
                                    'request': {'url': 'https://example.invalid/private',
                                                'input_mapping': [{'from': '/input/v', 'to': '/query/k' + str(i)}
                                                                  for i in range(20)]}}}
            workflow['nodes'].append({'id': 'end', 'type': 'end', 'title': 'End'})
            workflow['edges'] = [{'id': 'start_call', 'from': 'start', 'to': 'call_api'},
                                 {'id': 'call_end', 'from': 'call_api', 'to': 'end'}]
            control.publish_workflow(workflow)
            audit_before = control.list_audit_events()
            ready, holder = threading.Event(), {}
            thread = threading.Thread(target=serve_runtime_service, kwargs={
                'config': config, 'ready_callback': lambda service: (holder.update({'service': service}), ready.set())}, daemon=True)
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder['service'].server_address
            base = f'http://{host}:{port}'
            url = base + '/api/v1/workflow-preflights/workflow_service/0.1.0'
            try:
                with patch('skill2workflow.connectors._open_http_request') as transport, \
                        patch('skill2workflow.connectors._apply_http_credentials') as credentials:
                    denied_status, _ = _post_json(url, {'input': {'v': {}}, 'report_version': '0.2.0'})
                    default_status, default = _post_json(url, {'input': {'v': {}}}, token=AUTH_TOKEN)
                    empty_status, empty = _post_json(url, {'report_version': '0.2.0'}, token=AUTH_TOKEN)
                    detail_status, detail = _post_json(url, {'input': {'v': {'private-canary': 1}},
                                                           'report_version': '0.2.0'}, token=AUTH_TOKEN)
                    bad_status, bad = _post_json(url, {'report_version': '0.4.0'}, token=AUTH_TOKEN)
                    invalid_envelopes = [_post_json(url, envelope, token=AUTH_TOKEN) for envelope in (
                        {'report_version': None}, {'report_version': True}, {'report_version': '0.1.0'},
                        {'report_version': ['0.3.0']}, {'report_version': {'version': '0.3.0'}},
                        {'report_version': '0.2.0', 'extra': 'private-canary'})]
                    budget_status, budget = _post_json(url, {'input': {'v': 'x' * 850000},
                                                           'report_version': '0.2.0'}, token=AUTH_TOKEN)
                    client = fetch_workflow_preflight(base, config.auth_token_file, 'workflow_service', '0.1.0',
                                                      input_value={'v': {}}, input_present=True,
                                                      http_mapping_checks=True)
                    transport.assert_not_called()
                    credentials.assert_not_called()
            finally:
                holder['service'].begin_shutdown()
                thread.join(timeout=3)
            self.assertEqual(denied_status, 401)
            self.assertEqual(default_status, 200)
            self.assertEqual(default['schema_version'], 'skill2workflow-workflow-preflight-0.1.0')
            self.assertTrue(default['ready'])
            self.assertEqual(empty_status, 200)
            self.assertEqual(empty['schema_version'], 'skill2workflow-workflow-preflight-0.2.0')
            self.assertFalse(empty['input']['provided'])
            self.assertEqual(detail_status, 200)
            self.assertEqual(detail['schema_version'], 'skill2workflow-workflow-preflight-0.2.0')
            self.assertFalse(detail['ready'])
            self.assertEqual(detail['issues'][0]['code'], 'http_query_value_invalid')
            self.assertNotIn('private-canary', json.dumps(detail))
            self.assertEqual(client['issues'][0]['code'], 'http_query_value_invalid')
            self.assertEqual((bad_status, bad), (400, {'error': 'workflow preflight request rejected'}))
            self.assertTrue(all(result == (400, {'error': 'workflow preflight request rejected'})
                                for result in invalid_envelopes))
            self.assertEqual((budget_status, budget), (400, {'error': 'workflow preflight request rejected'}))
            self.assertEqual(LocalControlPlane(state_dir, storage='sqlite').list_audit_events(), audit_before)
            self.assertEqual(LocalControlPlane(state_dir, storage='sqlite').list_runs(), [])
            self.assertFalse(thread.is_alive())

    def test_webhook_alias_replays_after_incompatible_input_contract_promotion(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _service_config(root)
            service = RuntimeService(config)
            control = service.control_plane
            for version, field in (('1.0.0', 'old'), ('2.0.0', 'new')):
                workflow = _workflow()
                workflow['workflow']['version'] = version
                workflow['input_schema'] = {'type': 'object', 'properties': {field: {'type': 'string'}},
                                            'required': [field], 'additionalProperties': False}
                control.publish_workflow(workflow)
            control.promote_workflow('workflow_service', '1.0.0', alias='production')
            ready = threading.Event()
            thread = threading.Thread(target=service.serve, kwargs={'ready_callback': lambda _: ready.set()}, daemon=True)
            thread.start()
            try:
                self.assertTrue(ready.wait(timeout=5))
                host, port = service.server_address
                url = f'http://{host}:{port}/webhooks/workflow_service/production'
                body = {'source': 'partner', 'idempotency_key': 'alias-event', 'input': {'old': 'value'}}
                status, first = _post_json(url, body, token=AUTH_TOKEN)
                self.assertEqual(status, 200)
                control.promote_workflow('workflow_service', '2.0.0', alias='production')
                replay_status, replay = _post_json(url, body, token=AUTH_TOKEN)
                self.assertEqual((replay_status, replay), (200, first))
                conflict_status, conflict = _post_json(url, {**body, 'input': {'old': 'changed'}}, token=AUTH_TOKEN)
                self.assertEqual(conflict_status, 409)
                self.assertEqual(conflict, {'error': 'idempotency key conflicts with an existing request'})
                invalid_status, _ = _post_json(url, {**body, 'idempotency_key': 'new-invalid'}, token=AUTH_TOKEN)
                self.assertEqual(invalid_status, 400)
                with closing(sqlite3.connect(config.state_dir / 'control.sqlite3')) as connection:
                    self.assertEqual(connection.execute('select count(*) from trigger_idempotency').fetchone()[0], 1)
                self.assertEqual(len(control.list_runs()), 1)
            finally:
                service.begin_shutdown()
                thread.join(timeout=5)
            self.assertFalse(thread.is_alive())

    def test_webhook_rejects_corrupt_idempotency_receipt_without_exposing_it(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _service_config(root)
            service = RuntimeService(config)
            service.control_plane.publish_workflow(_workflow())
            ready = threading.Event()
            thread = threading.Thread(target=service.serve, kwargs={'ready_callback': lambda _: ready.set()}, daemon=True)
            thread.start()
            try:
                self.assertTrue(ready.wait(timeout=5))
                host, port = service.server_address
                url = f'http://{host}:{port}/webhooks/workflow_service/0.1.0'
                body = {'idempotency_key': 'receipt-001', 'source': 'partner', 'input': {'id': 'example'}}
                status, first = _post_json(url, body, token=AUTH_TOKEN)
                self.assertEqual(status, 200)
                with closing(sqlite3.connect(config.state_dir / 'control.sqlite3')) as connection, connection:
                    connection.execute('update trigger_idempotency set response_json = ?',
                                       ('{"private_extra":"private-canary"}',))
                replay_status, response = _post_json(url, body, token=AUTH_TOKEN)
                self.assertEqual(replay_status, 409)
                self.assertEqual(response, {'error': 'idempotency key has an unresolved outcome; '
                                                     'inspect existing run and audit evidence before retrying'})
                self.assertNotIn('private-canary', json.dumps(response))
                self.assertEqual(len(service.control_plane.list_runs()), 1)
                self.assertEqual(service.control_plane.list_runs()[0]['run_id'], first['run_id'])
            finally:
                service.begin_shutdown()
                thread.join(timeout=5)
            self.assertFalse(thread.is_alive())

    def test_remote_recurring_create_serializes_with_local_one_shot_write(self):
        from skill2workflow import schedules as schedule_module
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _service_config(root)
            service = RuntimeService(config)
            runner = LocalScheduleRunner(config.state_dir, storage='sqlite')
            one_shot = {'schedule': {'id': 'shared', 'workflow_id': 'workflow_service', 'version': '0.1.0',
                                     'run_at': '2099-01-01T00:00:00Z'}, 'trigger': {'input': {}}}
            recurring = {'schema_version': 'skill2workflow-schedule-0.2.0',
                         'schedule': {'id': 'shared', 'workflow_id': 'workflow_service', 'version': '0.1.0',
                                      'starts_at': '2099-01-01T00:00:00Z', 'interval_seconds': 60,
                                      'missed_run_policy': 'latest'}, 'trigger': {'input': {}}}
            ready, entered, release, remote_done = (threading.Event() for _ in range(4))
            results = {}
            original_write = schedule_module._write_schedule_document
            def blocked_write(path, content):
                entered.set()
                if not release.wait(timeout=5):
                    raise RuntimeError('test did not release writer')
                return original_write(path, content)
            def save_local():
                try:
                    results['local'] = runner.add_schedule(one_shot)
                except Exception as error:
                    results['local_error'] = error
            def create_remote():
                try:
                    host, port = service.server_address
                    results['remote'] = _post_json(f'http://{host}:{port}/api/v1/recurring-schedules',
                                                   {'schedule': recurring}, token=AUTH_TOKEN)
                except Exception as error:
                    results['remote_error'] = error
                finally:
                    remote_done.set()
            server = threading.Thread(target=service.serve, kwargs={'ready_callback': lambda _: ready.set()}, daemon=True)
            server.start()
            local = threading.Thread(target=save_local, daemon=True)
            remote = threading.Thread(target=create_remote, daemon=True)
            try:
                self.assertTrue(ready.wait(timeout=5))
                with patch.object(schedule_module, '_write_schedule_document', side_effect=blocked_write):
                    try:
                        local.start()
                        self.assertTrue(entered.wait(timeout=3))
                        remote.start()
                        finished_early = remote_done.wait(timeout=0.3)
                    finally:
                        release.set()
                        local.join(timeout=5)
                        if remote.ident is not None:
                            remote.join(timeout=5)
                self.assertFalse(finished_early)
                self.assertFalse(local.is_alive())
                self.assertFalse(remote.is_alive())
                self.assertNotIn('local_error', results)
                self.assertNotIn('remote_error', results)
                self.assertEqual(results['local']['schedule']['id'], 'shared')
                self.assertEqual(results['remote'], (409, {'error': 'recurring schedule already exists'}))
                with runner.recurring_store._connection() as connection:
                    self.assertIsNone(connection.execute("select 1 from recurring_schedules where schedule_id = 'shared'").fetchone())
            finally:
                release.set()
                service.begin_shutdown()
                server.join(timeout=5)
            self.assertFalse(server.is_alive())

    def test_remote_recurring_create_rejects_corrupt_one_shot_name_collision(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _service_config(root)
            service = RuntimeService(config)
            schedules = config.state_dir / 'schedules'
            schedules.mkdir(exist_ok=True)
            path = schedules / 'shared.json'
            payload = b'{"private-canary":'
            path.write_bytes(payload)
            definition = {
                'schema_version': 'skill2workflow-schedule-0.2.0',
                'schedule': {'id': 'shared', 'workflow_id': 'workflow_service', 'version': '0.1.0',
                             'starts_at': '2099-01-01T00:00:00Z', 'interval_seconds': 60,
                             'missed_run_policy': 'latest'},
                'trigger': {'input': {}},
            }
            ready = threading.Event()
            thread = threading.Thread(target=service.serve, kwargs={'ready_callback': lambda _: ready.set()}, daemon=True)
            thread.start()
            try:
                self.assertTrue(ready.wait(timeout=5))
                host, port = service.server_address
                status, response = _post_json(f'http://{host}:{port}/api/v1/recurring-schedules',
                                              {'schedule': definition}, token=AUTH_TOKEN)
            finally:
                service.begin_shutdown()
                thread.join(timeout=5)
            self.assertFalse(thread.is_alive())
            self.assertEqual((status, response), (409, {'error': 'recurring schedule already exists'}))
            self.assertEqual(path.read_bytes(), payload)
            audit = service.control_plane.list_audit_events()
            self.assertFalse(any(event['type'] == 'recurring_schedule_created' for event in audit))
            with service.scheduler.dispatcher.store._connection() as connection:
                self.assertIsNone(connection.execute("select 1 from recurring_schedules where schedule_id = 'shared'").fetchone())

    def test_service_failed_lease_renewal_clears_recovery_admission(self):
        with TemporaryDirectory() as tmp:
            scheduler = ServiceScheduleLoop(Path(tmp))
            scheduler._mark_recovery_complete()
            with patch.object(scheduler.dispatcher, 'has_current_lease', return_value=True), \
                 patch.object(scheduler.dispatcher, 'renew', return_value=False), \
                 patch.object(scheduler._heartbeat_stop, 'wait', side_effect=lambda _: scheduler._heartbeat_stop.set()):
                scheduler._heartbeat()
            self.assertFalse(scheduler._recovery_complete.is_set())

    def test_service_batch_stops_after_lease_takeover_during_real_http(self):
        self._exercise_service_batch_lease_loss('takeover')

    def test_service_batch_stops_after_renewal_error_during_real_http(self):
        self._exercise_service_batch_lease_loss('renewal_error')

    def test_service_old_batch_stays_fenced_after_same_process_reacquires(self):
        self._exercise_service_batch_lease_loss('reacquire')

    def _exercise_service_batch_lease_loss(self, mode):
        entered, release = threading.Event(), threading.Event()
        calls = []
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                calls.append(self.path)
                entered.set()
                if not release.wait(timeout=8):
                    return
                payload = b'{"ok":true}'
                self.send_response(200)
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            def log_message(self, *args):
                pass
        server = HTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with TemporaryDirectory() as tmp:
                root = Path(tmp)
                scheduler = ServiceScheduleLoop(root)
                if mode in ('renewal_error', 'reacquire'):
                    scheduler.dispatcher.lease_seconds = 0.6
                url = 'http://127.0.0.1:' + str(server.server_address[1]) + '/effect'
                workflow = _credential_workflow(url)
                workflow['nodes'][1]['connector'].pop('credentials')
                workflow['nodes'][1]['connector']['request']['timeout_ms'] = 10000
                scheduler.dispatcher.control_plane.publish_workflow(workflow)
                start = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
                for schedule_id in ('first', 'second'):
                    scheduler.dispatcher.store.add({
                        'schema_version': 'skill2workflow-schedule-0.2.0',
                        'schedule': {'id': schedule_id, 'workflow_id': 'workflow_service_credential',
                                     'version': '0.1.0', 'starts_at': start, 'interval_seconds': 3600,
                                     'missed_run_policy': 'latest'},
                        'trigger': {'input': {}},
                    })
                successor = RecurringScheduleDispatcher(root, owner_id='successor', lease_seconds=10)
                scheduler.start()
                try:
                    self.assertTrue(entered.wait(timeout=5))
                    if mode == 'renewal_error':
                        def fail_renew(*args, **kwargs):
                            raise sqlite3.OperationalError('private renewal error')
                        scheduler.dispatcher.renew = fail_renew
                        deadline = time.monotonic() + 5
                        while time.monotonic() < deadline and not scheduler._last_error:
                            time.sleep(0.01)
                        self.assertEqual(scheduler._last_error, 'OperationalError')
                    else:
                        with successor.store._connection() as connection:
                            connection.execute('update scheduler_leases set expires_at = 0')
                    acquired = False
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline and not acquired:
                        acquired = successor.try_acquire(now_epoch=time.time())
                        if not acquired:
                            time.sleep(0.01)
                    self.assertTrue(acquired)
                    if mode == 'reacquire':
                        deadline = time.monotonic() + 5
                        while time.monotonic() < deadline and scheduler._recovery_complete.is_set():
                            time.sleep(0.01)
                        self.assertFalse(scheduler._recovery_complete.is_set())
                        successor.release()
                        deadline = time.monotonic() + 5
                        while time.monotonic() < deadline and not scheduler.is_ready():
                            time.sleep(0.01)
                        self.assertTrue(scheduler.is_ready())
                    release.set()
                    deadline = time.monotonic() + 5
                    second_status = 'claimed'
                    while time.monotonic() < deadline and second_status == 'claimed':
                        rows = scheduler.dispatcher.store.list_dispatches()
                        second_status = next(row['status'] for row in rows if row['schedule_id'] == 'second')
                        if second_status == 'claimed':
                            time.sleep(0.01)
                    self.assertNotEqual(second_status, 'claimed')
                finally:
                    release.set()
                    scheduler.stop()
                if mode != 'reacquire':
                    self.assertTrue(successor.has_lease(now_epoch=time.time()))
                self.assertEqual(calls, ['/effect'])
                records = {item['schedule_id']: item for item in scheduler.dispatcher.store.list_dispatches()}
                if mode == 'reacquire':
                    self.assertIn(records['first']['status'], ('completed', 'uncertain', 'failed'))
                else:
                    self.assertEqual(records['first']['status'], 'completed')
                self.assertEqual(records['second']['status'], 'uncertain')
                self.assertEqual(len(scheduler.dispatcher.control_plane.list_runs()), 1)
                successor.release()
        finally:
            release.set()
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

    def test_shutdown_batch_gate_prevents_second_real_http_effect(self):
        entered, release = threading.Event(), threading.Event()
        calls = []
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                calls.append(self.path)
                entered.set()
                if not release.wait(timeout=8):
                    return
                payload = b'{"ok":true}'
                self.send_response(200)
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            def log_message(self, *args):
                pass
        server = HTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        scheduler = None
        try:
            with TemporaryDirectory() as tmp:
                scheduler = ServiceScheduleLoop(Path(tmp))
                url = 'http://127.0.0.1:' + str(server.server_address[1]) + '/effect'
                workflow = _credential_workflow(url)
                workflow['nodes'][1]['connector'].pop('credentials')
                workflow['nodes'][1]['connector']['request']['timeout_ms'] = 10000
                scheduler.dispatcher.control_plane.publish_workflow(workflow)
                start = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
                for schedule_id in ('first', 'second'):
                    scheduler.dispatcher.store.add({
                        'schema_version': 'skill2workflow-schedule-0.2.0',
                        'schedule': {'id': schedule_id, 'workflow_id': 'workflow_service_credential',
                                     'version': '0.1.0', 'starts_at': start, 'interval_seconds': 3600,
                                     'missed_run_policy': 'latest'},
                        'trigger': {'input': {}},
                    })
                scheduler.start()
                try:
                    self.assertTrue(entered.wait(timeout=5))
                    scheduler.stop_dispatching()
                finally:
                    release.set()
                    scheduler.stop()
                self.assertEqual(calls, ['/effect'])
                records = {item['schedule_id']: item for item in scheduler.dispatcher.store.list_dispatches()}
                self.assertEqual(records['first']['status'], 'completed')
                self.assertEqual(records['second']['status'], 'uncertain')
                self.assertEqual(len(scheduler.dispatcher.control_plane.list_runs()), 1)
        finally:
            release.set()
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)
    def test_shutdown_does_not_start_later_claims_in_admitted_batch(self):
        with TemporaryDirectory() as tmp:
            scheduler = ServiceScheduleLoop(Path(tmp))
            start = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
            for schedule_id in ('first', 'second'):
                scheduler.dispatcher.store.add({
                    'schema_version': 'skill2workflow-schedule-0.2.0',
                    'schedule': {'id': schedule_id, 'workflow_id': 'workflow_service', 'version': '0.1.0',
                                 'starts_at': start, 'interval_seconds': 3600, 'missed_run_policy': 'latest'},
                    'trigger': {'input': {}},
                })
            entered, release = threading.Event(), threading.Event()
            calls = []
            def invoke(request):
                calls.append(request['source'])
                if len(calls) == 1:
                    entered.set()
                    if not release.wait(timeout=5):
                        raise AssertionError('first trigger was not released')
                return {'run_id': 'run_test', 'trigger_id': 'trigger_test'}
            with patch.object(scheduler.dispatcher.control_plane, 'trigger_workflow', side_effect=invoke):
                scheduler.start()
                try:
                    self.assertTrue(entered.wait(timeout=5))
                    self.assertEqual(len(scheduler.dispatcher.store.list_dispatches()), 2)
                    scheduler.stop_dispatching()
                finally:
                    release.set()
                    scheduler.stop()
            self.assertEqual(calls, ['recurring-schedule:first'])
            records = {item['schedule_id']: item for item in scheduler.dispatcher.store.list_dispatches()}
            self.assertEqual(records['first']['status'], 'completed')
            self.assertEqual(records['second']['status'], 'uncertain')
            self.assertEqual(records['second']['error_type'], 'DispatchNotAdmitted')

    def test_service_startup_corrupt_stale_claim_releases_listener_and_lease_without_replay(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _service_config(root)
            service = RuntimeService(config)
            store = RecurringScheduleStore(config.state_dir)
            future_start = (datetime.now(timezone.utc) + timedelta(days=365)).isoformat()
            store.add({
                'schema_version': 'skill2workflow-schedule-0.2.0',
                'schedule': {'id': 'future', 'workflow_id': 'workflow_service', 'version': '0.1.0',
                             'starts_at': future_start, 'interval_seconds': 60,
                             'missed_run_policy': 'latest'},
                'trigger': {'input': {}},
            })
            old = RecurringScheduleDispatcher(config.state_dir, owner_id='old-owner', lease_seconds=10)
            self.assertTrue(old.try_acquire(now_epoch=1))
            self.assertEqual(len(old.claim_due(future_start, now_epoch=1)), 1)
            with store._connection() as connection:
                original = connection.execute('select record_json from schedule_dispatches').fetchone()[0]
                connection.execute("update schedule_dispatches set record_json = '{'")
            address = service.server_address
            with self.assertRaises(ValueError):
                service.serve()
            self.assertEqual(service.status, 'stopped')
            self.assertEqual(service.control_plane.list_runs(), [])
            with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as listener:
                listener.bind(address)
            successor = RecurringScheduleDispatcher(config.state_dir, owner_id='successor')
            self.assertTrue(successor.try_acquire(now_epoch=time.time()))
            successor.release()
            with store._connection() as connection:
                row = connection.execute('select status, record_json from schedule_dispatches').fetchone()
                self.assertEqual(row, ('claimed', '{'))
                connection.execute('update schedule_dispatches set record_json = ?', (original,))
            restarted = RuntimeService(config)
            ready = []
            def stop_after_ready(instance):
                ready.append(instance.readiness()[0])
                instance.begin_shutdown()
            restarted.serve(ready_callback=stop_after_ready)
            self.assertEqual(ready, [200])
            self.assertEqual(store.list_dispatches()[0]['status'], 'uncertain')
            self.assertEqual(restarted.control_plane.list_runs(), [])

    def test_standby_recovery_failure_stays_not_ready_and_releases_lease(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            scheduler = ServiceScheduleLoop(root)
            store = scheduler.dispatcher.store
            future_start = (datetime.now(timezone.utc) + timedelta(days=365)).isoformat()
            store.add({
                'schema_version': 'skill2workflow-schedule-0.2.0',
                'schedule': {'id': 'future', 'workflow_id': 'workflow_service', 'version': '0.1.0',
                             'starts_at': future_start, 'interval_seconds': 60,
                             'missed_run_policy': 'latest'},
                'trigger': {'input': {}},
            })
            old = RecurringScheduleDispatcher(root, owner_id='old-owner', lease_seconds=10)
            self.assertTrue(old.try_acquire(now_epoch=1))
            self.assertEqual(len(old.claim_due(future_start, now_epoch=1)), 1)
            with store._connection() as connection:
                connection.execute("update schedule_dispatches set record_json = '{'")
            holder = RecurringScheduleDispatcher(root, owner_id='holder')
            self.assertTrue(holder.try_acquire(now_epoch=time.time()))
            successor = RecurringScheduleDispatcher(root, owner_id='successor')
            scheduler.start()
            try:
                self.assertFalse(scheduler.is_ready())
                holder.release()
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and not scheduler._last_error:
                    time.sleep(0.01)
                self.assertEqual(scheduler._last_error, 'JSONDecodeError')
                self.assertFalse(scheduler.is_ready())
                acquired = False
                while time.monotonic() < deadline and not acquired:
                    acquired = successor.try_acquire(now_epoch=time.time())
                    if not acquired:
                        time.sleep(0.01)
                self.assertTrue(acquired)
                self.assertEqual(scheduler.dispatcher.control_plane.list_runs(), [])
                with store._connection() as connection:
                    self.assertEqual(connection.execute('select status, record_json from schedule_dispatches').fetchone(),
                                     ('claimed', '{'))
            finally:
                scheduler.stop()
                holder.release()
            self.assertTrue(successor.has_lease(now_epoch=time.time()))
            successor.release()

    def test_webhook_invalid_unicode_is_rejected_without_claiming_idempotency(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / 'state'
            config = _service_config(root, state_dir=state_dir)
            control = LocalControlPlane(state_dir, storage='sqlite')
            control.publish_workflow(_workflow())
            ready, holder = threading.Event(), {}
            thread = threading.Thread(target=serve_runtime_service,
                kwargs={'config': config, 'ready_callback': lambda service: (holder.update(service=service), ready.set())},
                daemon=True)
            thread.start()
            try:
                self.assertTrue(ready.wait(timeout=3))
                host, port = holder['service'].server_address
                url = f'http://{host}:{port}/webhooks/workflow_service/0.1.0'
                cases = [({'idempotency_key': 'safe-idem', 'input': {'x': 'private-value-canary\ud800'}},
                          'webhook input must be valid UTF-8'),
                         ({'idempotency_key': 'safe-idem', 'source': 'private-source-canary\ud800'},
                          'source must be valid UTF-8'),
                         ({'idempotency_key': 'private-key-canary\ud800'},
                          'idempotency_key must be valid UTF-8')]
                for payload, message in cases:
                    with self.subTest(message=message):
                        status, response = _post_json(url, payload, token=AUTH_TOKEN)
                        self.assertEqual(status, 400)
                        self.assertEqual(response, {'error': message})
                        self.assertNotIn('private-', json.dumps(response))
                self.assertEqual(control.list_runs(), [])
                with closing(sqlite3.connect(state_dir / 'control.sqlite3')) as connection:
                    self.assertEqual(connection.execute('select count(*) from trigger_idempotency').fetchone()[0], 0)
                status, response = _post_json(url, {'idempotency_key': 'safe-idem', 'source': '合作方😀',
                                                   'input': {'姓名': '张三😀'}}, token=AUTH_TOKEN)
                self.assertEqual(status, 200)
                self.assertTrue(response['run_id'].startswith('run_'))
                self.assertEqual(response['source'], '合作方😀')
                self.assertEqual(len(control.list_runs()), 1)
                self.assertEqual(control.get_run(response['run_id'])['context']['input'], {'姓名': '张三😀'})
            finally:
                if 'service' in holder:
                    holder['service'].begin_shutdown()
                thread.join(timeout=3)
            self.assertFalse(thread.is_alive())

    def test_standby_is_not_ready_or_dispatching_until_takeover_recovery_finishes(self):
        with TemporaryDirectory() as temporary:
            state_dir = Path(temporary)
            owner = RecurringScheduleDispatcher(state_dir, owner_id='prior-owner', lease_seconds=10)
            self.assertTrue(owner.try_acquire(now_epoch=time.time()))
            scheduler = ServiceScheduleLoop(state_dir)
            entered, release, dispatched = threading.Event(), threading.Event(), threading.Event()
            recover = scheduler._recover_after_acquire
            def blocked_recovery():
                entered.set()
                if not release.wait(timeout=5):
                    raise RuntimeError('test recovery release timed out')
                recover()
            ready_during = ready_after = False
            dispatched_during = False
            with patch.object(scheduler, '_recover_after_acquire', side_effect=blocked_recovery), patch.object(
                scheduler.dispatcher, 'dispatch_due', side_effect=lambda *args, **kwargs: dispatched.set()
            ):
                try:
                    scheduler.start()
                    owner.release()
                    self.assertTrue(entered.wait(timeout=2))
                    self.assertTrue(scheduler.dispatcher.has_lease(now_epoch=time.time()))
                    ready_during = scheduler.is_ready()
                    dispatched_during = dispatched.wait(timeout=0.3)
                    release.set()
                    deadline = time.monotonic() + 2
                    while time.monotonic() < deadline:
                        if scheduler.is_ready():
                            ready_after = True
                            break
                        time.sleep(0.01)
                finally:
                    release.set()
                    scheduler.stop()
                    owner.release()
            self.assertFalse(ready_during)
            self.assertFalse(dispatched_during)
            self.assertTrue(ready_after)

    def test_service_http_origin_policy_is_shared_by_http_and_scheduler_execution(self):
        with TemporaryDirectory() as tmp:
            service = RuntimeService(
                _service_config(
                    Path(tmp),
                    http_allowed_origins=["HTTPS://Example.com:443"],
                )
            )
            self.assertEqual(
                service.connector_runtime.http_allowed_origins,
                ("https://example.com",),
            )
            self.assertIs(
                service.control_plane.executor.connector_runtime,
                service.connector_runtime,
            )
            self.assertIs(
                service.scheduler.dispatcher.control_plane.executor.connector_runtime,
                service.connector_runtime,
            )
            service._server.server_close()

    def test_readiness_checks_sqlite_registry_without_materializing_records(self):
        with TemporaryDirectory() as tmp:
            service = RuntimeService(_service_config(Path(tmp)))
            service._status = "ready"
            with patch.object(service.authenticator, "is_ready", return_value=True), patch.object(
                service.credential_provider, "is_ready", return_value=True
            ), patch.object(service.scheduler, "is_ready", return_value=True), patch.object(
                service.control_plane,
                "list_workflows",
                side_effect=AssertionError("readiness loaded the full workflow registry"),
            ):
                status, payload = service.readiness()
            service._server.server_close()

        self.assertEqual(status, 200)
        self.assertEqual(payload["status"], "ready")

    def test_idle_listener_wakes_for_shutdown_without_polling_or_an_http_request(self):
        waiting = threading.Event()
        errors = []
        waits = []

        class ObserveWait(selectors.DefaultSelector):
            def select(self, timeout=None):
                waits.append(timeout)
                waiting.set()
                return super().select(timeout)

        with TemporaryDirectory() as tmp:
            service = RuntimeService(_service_config(Path(tmp)))
            address = service.server_address
            # A timeout-based accept loop cannot exit by the test deadline.
            service._server.timeout = 30

            def serve():
                try:
                    service.serve()
                except BaseException as error:
                    errors.append(error)

            with patch.object(selectors, "DefaultSelector", ObserveWait), \
                    patch.object(socketserver, "_ServerSelector", ObserveWait), \
                    patch.object(service._server, "get_request", wraps=service._server.get_request) as accept:
                thread = threading.Thread(target=serve, daemon=True)
                thread.start()
                try:
                    self.assertTrue(waiting.wait(3))
                    service.begin_shutdown()
                    service.begin_shutdown()
                    thread.join(2)
                    self.assertFalse(thread.is_alive(), "idle listener still waiting after drain")
                    self.assertEqual(waits, [None])
                    accept.assert_not_called()
                finally:
                    service.begin_shutdown()
                    if thread.is_alive():
                        # Release a regressed blocking accept without a 30-second teardown.
                        with socket.create_connection(address, timeout=2):
                            pass
                        thread.join(3)
            self.assertEqual(errors, [])
            self.assertEqual(service.status, "stopped")

    def test_listener_wakeup_sockets_close_on_ready_callback_failure_or_early_drain(self):
        pair = socket.socketpair
        for fail in (False, True):
            with self.subTest(fail=fail), TemporaryDirectory() as tmp:
                owned = []
                def capture(owned=owned):
                    sockets = pair()
                    owned.extend(sockets)
                    return sockets

                def ready(service, fail=fail):
                    if fail:
                        raise RuntimeError("synthetic callback failure")
                    service.begin_shutdown()

                service = RuntimeService(_service_config(Path(tmp)))
                with patch.object(socket, "socketpair", side_effect=capture):
                    if fail:
                        with self.assertRaisesRegex(RuntimeError, "^synthetic callback failure$"):
                            service.serve(ready_callback=ready)
                    else:
                        service.serve(ready_callback=ready)
                self.assertEqual([s.fileno() for s in owned], [-1, -1])
                self.assertEqual(service.status, "stopped")
                service.begin_shutdown()

    def test_reentrant_drain_before_ready_store_cannot_reopen_the_listener(self):
        # A main-thread signal handler can run inside the RLock even after
        # the ready check. Deliver the same callback at that precise boundary.
        class DrainBeforeReadyStore(RuntimeService):
            def __setattr__(self, name, value):
                if name == "_status" and value == "ready":
                    self.begin_shutdown()
                super().__setattr__(name, value)

        with TemporaryDirectory() as tmp:
            service = DrainBeforeReadyStore(_service_config(Path(tmp)))
            with patch.object(service, "_log_lifecycle") as lifecycle:
                service.serve(ready_callback=lambda _: self.fail("drained service announced ready"))
            self.assertEqual([call.args[0] for call in lifecycle.call_args_list], ["draining", "stopped"])
            self.assertEqual(service.status, "stopped")

    def test_shutdown_requested_during_scheduler_start_does_not_restore_ready(self):
        with TemporaryDirectory() as tmp:
            service = RuntimeService(_service_config(Path(tmp)))
            callback_called = []

            def request_shutdown():
                service.begin_shutdown()

            with patch.object(service.scheduler, "start", side_effect=request_shutdown), patch.object(
                service._server,
                "handle_request",
                side_effect=AssertionError("draining service must not accept requests"),
            ):
                service.serve(ready_callback=lambda _service: callback_called.append(True))

        self.assertEqual(service.status, "stopped")
        self.assertEqual(callback_called, [])

    def test_ready_transition_is_atomic_against_shutdown_request(self):
        with TemporaryDirectory() as tmp:
            statuses = []

            class LifecycleLogger:
                def lifecycle(self, status):
                    statuses.append(status)

                def request_completed(self, **_kwargs):
                    return

            service = RuntimeService(
                _service_config(Path(tmp)),
                event_logger=LifecycleLogger(),
            )
            callback_called = []

            class ShutdownDuringTransitionLock:
                def __init__(self):
                    self._lock = threading.RLock()
                    self._triggered = False

                def __enter__(self):
                    self._lock.__enter__()
                    if not self._triggered:
                        self._triggered = True
                        service.begin_shutdown()
                    return self

                def __exit__(self, exc_type, exc_value, traceback):
                    return self._lock.__exit__(exc_type, exc_value, traceback)

            service._lifecycle_lock = ShutdownDuringTransitionLock()
            with patch.object(service.scheduler, "start"), patch.object(
                service._server,
                "handle_request",
                side_effect=AssertionError("draining service must not accept requests"),
            ):
                service.serve(ready_callback=lambda _service: callback_called.append(True))

        self.assertEqual(service.status, "stopped")
        self.assertEqual(callback_called, [])
        self.assertEqual(statuses, ["starting", "draining", "stopped"])

    def test_request_admission_is_atomic_against_shutdown_request(self):
        with TemporaryDirectory() as tmp:
            service = RuntimeService(_service_config(Path(tmp)))
            service._status = "ready"

            class ShutdownDuringAdmissionLock:
                def __init__(self):
                    self._lock = threading.RLock()
                    self._triggered = False

                def __enter__(self):
                    self._lock.__enter__()
                    if not self._triggered:
                        self._triggered = True
                        service.begin_shutdown()
                    return self

                def __exit__(self, exc_type, exc_value, traceback):
                    return self._lock.__exit__(exc_type, exc_value, traceback)

            service._lifecycle_lock = ShutdownDuringAdmissionLock()
            self.assertEqual(service.admit_request("workflow_trigger"), "draining")
            self.assertEqual(service.admit_request("metrics"), "admitted")
            service._request_admission.release()
            service._server.server_close()

        self.assertEqual(service.status, "draining")

    def test_draining_rejects_new_mutating_request_before_auth_or_body_side_effects(self):
        with TemporaryDirectory() as tmp:
            service = RuntimeService(_service_config(Path(tmp)))
            service._status = "ready"
            service.begin_shutdown()
            host, port = service.server_address
            with patch.object(service.authenticator, "authenticate") as authenticate, patch.object(
                service.control_plane,
                "trigger_workflow",
            ) as trigger_workflow:
                thread = threading.Thread(target=service._server.handle_request, daemon=True)
                thread.start()
                status, payload = _post_json(
                    f"http://{host}:{port}/webhooks/workflow_service/0.1.0",
                    {"idempotency_key": "must-not-be-consumed"},
                    token=AUTH_TOKEN,
                )
                thread.join(timeout=2)
            service._server.server_close()

        self.assertEqual(status, 503)
        self.assertEqual(payload, {"error": "service is draining"})
        authenticate.assert_not_called()
        trigger_workflow.assert_not_called()
        self.assertFalse(thread.is_alive())

    def test_shutdown_closes_scheduler_dispatch_gate_atomically(self):
        with TemporaryDirectory() as tmp:
            service = RuntimeService(_service_config(Path(tmp)))
            service._status = "ready"
            scheduler = service.scheduler

            class ShutdownDuringDispatchGate:
                def __init__(self):
                    self._lock = threading.RLock()
                    self._triggered = False

                def __enter__(self):
                    self._lock.__enter__()
                    if not self._triggered:
                        self._triggered = True
                        service.begin_shutdown()
                    return self

                def __exit__(self, exc_type, exc_value, traceback):
                    return self._lock.__exit__(exc_type, exc_value, traceback)

            scheduler._dispatch_gate_lock = ShutdownDuringDispatchGate()
            with patch.object(scheduler.dispatcher, "dispatch_due") as dispatch_due:
                self.assertFalse(scheduler._admit_dispatch())
                thread = threading.Thread(target=scheduler._dispatch, daemon=True)
                thread.start()
                thread.join(timeout=2)

            service._server.server_close()

        self.assertEqual(service.status, "draining")
        dispatch_due.assert_not_called()
        self.assertFalse(thread.is_alive())

    def test_scheduler_dispatch_pressure_gauge_tracks_admitted_dispatch(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            telemetry = RuntimeTelemetry(state_dir)
            scheduler = ServiceScheduleLoop(state_dir, telemetry=telemetry)
            entered = threading.Event()
            release = threading.Event()

            scheduler.dispatcher.has_current_lease = lambda: True
            scheduler._recovery_complete.set()

            def blocking_dispatch(*_args, **_kwargs):
                entered.set()
                self.assertTrue(release.wait(timeout=2))

            scheduler.dispatcher.dispatch_due = blocking_dispatch
            thread = threading.Thread(target=scheduler._dispatch, daemon=True)
            thread.start()
            self.assertTrue(entered.wait(timeout=2))
            self.assertEqual(telemetry.inflight_scheduler_dispatches(), 1)

            release.set()
            scheduler.stop_dispatching()
            thread.join(timeout=2)

        self.assertEqual(telemetry.inflight_scheduler_dispatches(), 0)
        self.assertFalse(thread.is_alive())

    def test_scheduler_dispatch_uses_fixed_batch_budget(self):
        with TemporaryDirectory() as tmp:
            scheduler = ServiceScheduleLoop(Path(tmp))
            dispatched = threading.Event()
            calls = []
            scheduler.dispatcher.has_current_lease = lambda: True
            scheduler._recovery_complete.set()

            def dispatch(*args, **kwargs):
                calls.append((args, kwargs))
                dispatched.set()
                scheduler.stop_dispatching()

            scheduler.dispatcher.dispatch_due = dispatch
            thread = threading.Thread(target=scheduler._dispatch, daemon=True)
            thread.start()
            self.assertTrue(dispatched.wait(timeout=2))
            thread.join(timeout=2)

        self.assertFalse(thread.is_alive())
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1]["max_items"], 100)

    def test_held_scheduler_keeps_recovery_and_lease_without_admitting_dispatch(self):
        with TemporaryDirectory() as tmp:
            scheduler = ServiceScheduleLoop(Path(tmp), recurring_dispatch_enabled=False)
            with patch.object(scheduler.dispatcher, "dispatch_due",
                              side_effect=lambda *args, **kwargs: scheduler.stop_dispatching()) as dispatch_due:
                try:
                    scheduler.start()
                    self.assertTrue(scheduler.is_ready())
                    self.assertIsNone(scheduler._dispatch_thread)
                    self.assertTrue(scheduler._deadline_thread.is_alive())
                    self.assertTrue(scheduler.dispatcher.has_current_lease())
                    scheduler._dispatch()  # Even an accidental loop invocation cannot claim work.
                    dispatch_due.assert_not_called()
                finally:
                    scheduler.stop()
            self.assertFalse(scheduler.dispatcher.has_current_lease())

    def test_scheduler_lease_recovery_runs_workflow_deadline_sweep(self):
        with TemporaryDirectory() as tmp:
            scheduler = ServiceScheduleLoop(Path(tmp))
            self.assertTrue(scheduler.dispatcher.try_acquire(now_epoch=time.time()))
            with patch.object(
                scheduler.dispatcher, "recover_stale_claims", return_value=2,
            ) as recover, patch.object(
                scheduler.dispatcher.control_plane,
                "recover_interrupted_runs_batch",
                return_value=([], 0),
            ) as interrupted, patch.object(
                scheduler.dispatcher.control_plane,
                "reconcile_interrupted_run_audits_batch",
                return_value=(0, 0, ""),
            ) as reconcile, patch.object(
                scheduler.dispatcher.control_plane, "expire_workflow_deadlines"
            ) as expire:
                scheduler._recover_after_acquire()

        recover.assert_called_once_with(max_items=100, after_acquire=True)
        interrupted.assert_called_once_with(max_items=100, write_guard=ANY)
        reconcile.assert_called_once_with(max_items=100, after_run_id="", write_guard=ANY)
        expire.assert_called_once()

    def test_scheduler_deadline_cadence_and_success_signal_are_monotonic(self):
        with TemporaryDirectory() as tmp:
            tick = [100.0]
            telemetry = RuntimeTelemetry(Path(tmp), monotonic=lambda: tick[0])
            scheduler = ServiceScheduleLoop(Path(tmp), telemetry=telemetry)
            self.assertTrue(scheduler.dispatcher.try_acquire(now_epoch=time.time()))
            with patch(
                "skill2workflow.service.time.monotonic", side_effect=lambda: tick[0],
            ), patch.object(
                scheduler.dispatcher.control_plane, "expire_workflow_deadlines",
            ) as expire:
                scheduler._sweep_workflow_deadlines(force=True)
                tick[0] += 0.5
                scheduler._sweep_workflow_deadlines()
                self.assertEqual(expire.call_count, 1)
                tick[0] += 2.0
                expire.side_effect = OSError("unavailable")
                with self.assertRaises(OSError):
                    scheduler._sweep_workflow_deadlines()
                self.assertEqual(telemetry.workflow_deadline_sweep_age_seconds(), 2.5)
                expire.side_effect = None
                scheduler._sweep_workflow_deadlines()
                self.assertEqual(telemetry.workflow_deadline_sweep_age_seconds(), 0.0)

    def test_scheduler_lease_recovery_renews_between_full_stale_claim_batches(self):
        with TemporaryDirectory() as tmp:
            scheduler = ServiceScheduleLoop(Path(tmp))
            self.assertTrue(scheduler.dispatcher.try_acquire(now_epoch=time.time()))
            with patch.object(
                scheduler.dispatcher,
                "recover_stale_claims",
                side_effect=[100, 2],
            ) as recover, patch.object(
                scheduler.dispatcher, "renew", return_value=True
            ) as renew, patch.object(
                scheduler.dispatcher.control_plane,
                "recover_interrupted_runs_batch",
                return_value=([], 0),
            ), patch.object(
                scheduler.dispatcher.control_plane,
                "reconcile_interrupted_run_audits_batch",
                return_value=(0, 0, ""),
            ), patch.object(
                scheduler.dispatcher.control_plane, "expire_workflow_deadlines"
            ):
                scheduler._recover_after_acquire()

        self.assertEqual(recover.call_count, 2)
        self.assertEqual(
            [call.kwargs["max_items"] for call in recover.call_args_list],
            [100, 100],
        )
        renew.assert_called_once()

    def test_scheduler_lease_recovery_renews_between_full_interrupted_batches(self):
        with TemporaryDirectory() as tmp:
            scheduler = ServiceScheduleLoop(Path(tmp))
            self.assertTrue(scheduler.dispatcher.try_acquire(now_epoch=time.time()))
            with patch.object(
                scheduler.dispatcher, "recover_stale_claims", return_value=0
            ), patch.object(
                scheduler.dispatcher.control_plane,
                "recover_interrupted_runs_batch",
                side_effect=[([], 100), ([], 2)],
            ) as recover, patch.object(
                scheduler.dispatcher, "renew", return_value=True
            ) as renew, patch.object(
                scheduler.dispatcher.control_plane,
                "reconcile_interrupted_run_audits_batch",
                return_value=(0, 0, ""),
            ), patch.object(
                scheduler.dispatcher.control_plane, "expire_workflow_deadlines"
            ):
                scheduler._recover_after_acquire()

        self.assertEqual(recover.call_count, 2)
        self.assertEqual(
            [call.kwargs["max_items"] for call in recover.call_args_list],
            [100, 100],
        )
        renew.assert_called_once()

    def test_scheduler_lease_recovery_renews_between_full_interrupted_audit_batches(self):
        with TemporaryDirectory() as tmp:
            scheduler = ServiceScheduleLoop(Path(tmp))
            self.assertTrue(scheduler.dispatcher.try_acquire(now_epoch=time.time()))
            with patch.object(
                scheduler.dispatcher, "recover_stale_claims", return_value=0
            ), patch.object(
                scheduler.dispatcher.control_plane,
                "recover_interrupted_runs_batch",
                return_value=([], 0),
            ), patch.object(
                scheduler.dispatcher.control_plane,
                "reconcile_interrupted_run_audits_batch",
                side_effect=[(0, 100, "run_a"), (0, 2, "run_b")],
            ) as reconcile, patch.object(
                scheduler.dispatcher, "renew", return_value=True
            ) as renew, patch.object(
                scheduler.dispatcher.control_plane, "expire_workflow_deadlines"
            ):
                scheduler._recover_after_acquire()

        self.assertEqual(reconcile.call_count, 2)
        self.assertEqual(
            [call.kwargs for call in reconcile.call_args_list],
            [
                {"max_items": 100, "after_run_id": "", "write_guard": ANY},
                {"max_items": 100, "after_run_id": "run_a", "write_guard": ANY},
            ],
        )
        renew.assert_called_once()

    def test_running_scheduler_expires_waiting_workflow_deadline(self):
        with TemporaryDirectory() as tmp:
            service = RuntimeService(_service_config(Path(tmp)))
            workflow = _approval_workflow()
            workflow["policies"] = {"workflow_timeout_ms": 50}
            service.control_plane.publish_workflow(workflow)
            waiting = service.control_plane.run_published_workflow(
                "workflow_service_approval", "0.1.0"
            )
            service.scheduler.start()
            deadline = time.monotonic() + 2
            failed = None
            while time.monotonic() < deadline:
                current = service.control_plane.get_run(waiting["run_id"])
                if current.get("status") == "failed":
                    failed = current
                    break
                time.sleep(0.02)
            service.scheduler.stop()
            service._server.server_close()
            audit_tail = service.control_plane.list_audit_events(
                run_id=waiting["run_id"]
            )[-1]

        self.assertIsNotNone(failed)
        self.assertEqual(failed["error_code"], "workflow_timeout")
        self.assertEqual(audit_tail["type"], "run_failed")

    def test_deadline_expires_while_recurring_connector_is_still_in_flight(self):
        entered, release = threading.Event(), threading.Event()
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                calls.append(self.path)
                entered.set()
                if release.wait(timeout=8):
                    self.send_response(200)
                    self.send_header("Content-Length", "2")
                    self.end_headers()
                    self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        receiver = threading.Thread(target=server.serve_forever, daemon=True)
        receiver.start()
        try:
            with TemporaryDirectory() as tmp:
                scheduler = ServiceScheduleLoop(Path(tmp))
                control = scheduler.dispatcher.control_plane
                workflow = _credential_workflow(f"http://127.0.0.1:{server.server_port}/slow")
                workflow["nodes"][1]["connector"].pop("credentials")
                workflow["nodes"][1]["connector"]["request"]["timeout_ms"] = 10000
                control.publish_workflow(workflow)
                approval = _approval_workflow()
                approval["policies"] = {"workflow_timeout_ms": 350}
                control.publish_workflow(approval)
                scheduler.dispatcher.store.add({
                    "schema_version": "skill2workflow-schedule-0.2.0",
                    "schedule": {"id": "slow", "workflow_id": "workflow_service_credential",
                                 "version": "0.1.0", "starts_at": (datetime.now(timezone.utc)
                                 - timedelta(minutes=1)).isoformat(), "interval_seconds": 3600,
                                 "missed_run_policy": "latest"},
                    "trigger": {"input": {}},
                })
                scheduler.start()
                try:
                    self.assertTrue(entered.wait(timeout=3))
                    waiting = control.run_published_workflow("workflow_service_approval", "0.1.0")
                    self.assertEqual(waiting["status"], "waiting")
                    until = time.monotonic() + 3
                    failed_audit = []
                    while time.monotonic() < until:
                        failed_audit = control.list_audit_events(
                            run_id=waiting["run_id"], event_type="run_failed",
                        )
                        if failed_audit:
                            break
                        time.sleep(0.02)
                    self.assertEqual(control.get_run(waiting["run_id"])["status"], "failed")
                    self.assertEqual(len(failed_audit), 1)
                    self.assertEqual(failed_audit[0]["error_code"], "workflow_timeout")
                    self.assertFalse(release.is_set())
                finally:
                    release.set()
                    scheduler.stop()
                self.assertEqual(calls, ["/slow"])
                dispatch, = scheduler.dispatcher.store.list_dispatches()
                self.assertEqual(dispatch["status"], "completed")
        finally:
            release.set()
            server.shutdown()
            server.server_close()
            receiver.join(timeout=3)

    def test_shutdown_drains_admitted_deadline_sweep_before_releasing_lease(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            scheduler = ServiceScheduleLoop(state_dir)
            replacement = RecurringScheduleDispatcher(state_dir, owner_id="deadline-replacement")
            entered, release = threading.Event(), threading.Event()

            def blocked_sweep(*args, **kwargs):
                entered.set()
                self.assertTrue(release.wait(timeout=5))

            scheduler.start()
            shutdown = threading.Thread(target=scheduler.stop, daemon=True)
            with patch.object(scheduler.dispatcher.control_plane, "expire_workflow_deadlines",
                              side_effect=blocked_sweep) as sweep:
                scheduler._next_workflow_deadline_sweep = 0
                try:
                    self.assertTrue(entered.wait(timeout=3))
                    scheduler.stop_dispatching()
                    shutdown.start()
                    self.assertFalse(scheduler.is_ready())
                    self.assertFalse(replacement.try_acquire(now_epoch=time.time()))
                    self.assertTrue(shutdown.is_alive())
                finally:
                    release.set()
                    if shutdown.ident is not None:
                        shutdown.join(timeout=3)
                    else:
                        scheduler.stop()
                sweep.assert_called_once()
            self.assertFalse(shutdown.is_alive())
            self.assertFalse(scheduler._deadline_thread.is_alive())
            self.assertTrue(replacement.try_acquire(now_epoch=time.time()))
            replacement.release()

    def test_deadline_admission_rejects_stale_generation_standby_and_shutdown(self):
        with TemporaryDirectory() as tmp:
            scheduler = ServiceScheduleLoop(Path(tmp))
            scheduler._recovery_generation = 2
            scheduler._recovery_complete.set()
            with patch.object(scheduler.dispatcher.control_plane, "expire_workflow_deadlines") as expire, \
                 patch.object(scheduler.dispatcher, "has_current_lease", return_value=False) as owned:
                scheduler._sweep_workflow_deadlines(generation=1)
                owned.assert_not_called()
                scheduler._sweep_workflow_deadlines(generation=2)
                self.assertFalse(scheduler._recovery_complete.is_set())
                with self.assertRaisesRegex(SchedulerLeaseError, "before deadline recovery"):
                    scheduler._sweep_workflow_deadlines(force=True)
                owned.return_value = True
                scheduler._mark_recovery_complete()
                scheduler.stop_dispatching()
                scheduler._sweep_workflow_deadlines(generation=3)
                scheduler._sweep_workflow_deadlines(force=True)
                expire.assert_not_called()

    def test_old_lease_probe_cannot_clear_new_scheduler_recovery(self):
        with TemporaryDirectory() as tmp:
            scheduler = ServiceScheduleLoop(Path(tmp))
            scheduler._mark_recovery_complete()

            def observe_old_lease():
                scheduler._mark_recovery_complete()
                return False

            with patch.object(scheduler.dispatcher, "has_current_lease", side_effect=observe_old_lease), \
                 patch.object(scheduler.dispatcher.control_plane, "expire_workflow_deadlines") as expire:
                scheduler._sweep_workflow_deadlines(generation=1)
                self.assertEqual(scheduler._recovery_generation, 2)
                self.assertTrue(scheduler._recovery_complete.is_set())
                expire.assert_not_called()

    def test_deadline_worker_start_failure_drains_started_workers_and_lease(self):
        original = threading.Thread.start

        def start(thread):
            if thread.name == "skill2workflow-scheduler-deadlines":
                raise RuntimeError("deadline worker unavailable")
            return original(thread)

        with TemporaryDirectory() as tmp:
            service = RuntimeService(_service_config(Path(tmp)))
            with patch.object(threading.Thread, "start", new=start), \
                 patch.object(service.scheduler.dispatcher, "dispatch_due") as dispatch:
                with self.assertRaisesRegex(RuntimeError, "deadline worker unavailable"):
                    service.serve()
                dispatch.assert_not_called()
            self.assertEqual(service.status, "stopped")
            self.assertFalse(service.scheduler._heartbeat_thread.is_alive())
            self.assertFalse(service.scheduler._dispatch_thread.is_alive())
            self.assertIsNone(service.scheduler._deadline_thread)
            self.assertFalse(service.scheduler.dispatcher.has_lease(now_epoch=time.time()))

    def test_lifecycle_logger_failure_cannot_break_startup_or_shutdown(self):
        class FailingLifecycleLogger:
            def __init__(self):
                self.statuses = []

            def lifecycle(self, status):
                self.statuses.append(status)
                raise RuntimeError("lifecycle collector failed")

            def request_completed(self, **_kwargs):
                return

        with TemporaryDirectory() as tmp:
            logger = FailingLifecycleLogger()
            service = RuntimeService(
                _service_config(Path(tmp)),
                event_logger=logger,
            )
            thread = threading.Thread(
                target=service.serve,
                kwargs={"ready_callback": lambda running: running.begin_shutdown()},
                daemon=True,
            )
            thread.start()
            thread.join(timeout=3)

        self.assertFalse(thread.is_alive())
        self.assertEqual(service.status, "stopped")
        self.assertEqual(logger.statuses, ["starting", "ready", "draining", "stopped"])

    def test_event_logger_failure_cannot_change_success_response(self):
        class FailingEventLogger:
            def lifecycle(self, _status):
                return

            def request_completed(self, **_kwargs):
                raise RuntimeError("event logger failed")

        with TemporaryDirectory() as tmp:
            service = RuntimeService(
                _service_config(Path(tmp)),
                event_logger=FailingEventLogger(),
            )
            thread = threading.Thread(
                target=service._server.handle_request,
                daemon=True,
            )
            thread.start()
            status, payload = _get_json(
                f"http://{service.server_address[0]}:{service.server_address[1]}/healthz"
            )
            thread.join(timeout=2)
            service._server.server_close()

        self.assertEqual(status, 200)
        self.assertEqual(payload, {"service": "skill2workflow", "status": "ok"})
        self.assertFalse(thread.is_alive())

    def test_unexpected_request_failure_returns_fixed_503_without_error_details(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            service = RuntimeService(_service_config(root))
            service._status = "ready"
            with patch.object(
                service,
                "readiness",
                return_value=(200, {"service": "skill2workflow", "status": "ready"}),
            ), patch.object(
                service.control_plane,
                "trigger_workflow",
                side_effect=RuntimeError("private internal failure"),
            ):
                thread = threading.Thread(
                    target=service._server.handle_request,
                    daemon=True,
                )
                thread.start()
                status, payload = _post_json(
                    f"http://{service.server_address[0]}:{service.server_address[1]}"
                    "/webhooks/workflow_service/0.1.0",
                    {},
                    token=AUTH_TOKEN,
                )
                thread.join(timeout=2)
            service._server.server_close()

        self.assertEqual(status, 503)
        self.assertEqual(payload, {"error": "service unavailable"})
        self.assertNotIn("private internal failure", json.dumps(payload))
        self.assertFalse(thread.is_alive())

    def test_early_eof_rejects_partial_body_with_bounded_error(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            service = RuntimeService(_service_config(root))
            host, port = service.server_address
            thread = threading.Thread(
                target=service._server.handle_request,
                daemon=True,
            )
            thread.start()
            with socket.create_connection((host, port), timeout=2) as connection:
                connection.sendall(
                    (
                        "POST /api/v1/retention-readiness HTTP/1.1\r\n"
                        f"Host: {host}\r\n"
                        f"Authorization: Bearer {AUTH_TOKEN}\r\n"
                        "Content-Length: 4\r\n"
                        "Connection: close\r\n"
                        "\r\n"
                        "{}"
                    ).encode("ascii")
                )
                connection.shutdown(socket.SHUT_WR)
                connection.settimeout(2)
                response = b""
                while True:
                    chunk = connection.recv(4096)
                    if not chunk:
                        break
                    response += chunk
            thread.join(timeout=2)
            service._server.server_close()

        self.assertIn(b"400 Bad Request", response)
        self.assertIn(b'"error": "request body incomplete"', response)
        self.assertFalse(thread.is_alive())

    def test_incomplete_request_body_times_out_with_bounded_error(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch(
                "skill2workflow.service.REQUEST_SOCKET_TIMEOUT_SECONDS",
                0.05,
            ):
                service = RuntimeService(_service_config(root))
                host, port = service.server_address
                thread = threading.Thread(
                    target=service._server.handle_request,
                    daemon=True,
                )
                thread.start()
                with socket.create_connection((host, port), timeout=2) as connection:
                    connection.sendall(
                        (
                            "POST /api/v1/retention-readiness HTTP/1.1\r\n"
                            f"Host: {host}\r\n"
                            f"Authorization: Bearer {AUTH_TOKEN}\r\n"
                            "Content-Length: 2\r\n"
                            "Connection: close\r\n"
                            "\r\n"
                        ).encode("ascii")
                    )
                    connection.settimeout(2)
                    response = _recv_http_response(connection)
                thread.join(timeout=2)
                service._server.server_close()

        self.assertIn(b"408 Request Timeout", response)
        self.assertIn(b'"error": "request timed out"', response)
        self.assertFalse(thread.is_alive())

    def test_audit_consistency_is_authenticated_bounded_and_read_only(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow())
            run = control.run_published_workflow("workflow_service", "0.1.0")
            audit_count_before = len(control.list_audit_events())
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda service: (
                        holder.update({"service": service}),
                        ready.set(),
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            url = f"http://{host}:{port}/api/v1/audit-consistency"

            denied_status, denied = _get_json(url)
            accepted_status, report = _get_json(url, token=AUTH_TOKEN)
            body_connection = http.client.HTTPConnection(host, port, timeout=2)
            body_connection.request(
                "GET",
                "/api/v1/audit-consistency",
                body=b"{}",
                headers={"Authorization": f"Bearer {AUTH_TOKEN}"},
            )
            body_response = body_connection.getresponse()
            body_payload = json.loads(body_response.read().decode("utf-8"))
            body_status = body_response.status
            body_connection.close()
            holder["service"].begin_shutdown()
            thread.join(timeout=3)
            audit_count_after = len(
                LocalControlPlane(state_dir, storage="sqlite").list_audit_events()
            )

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(accepted_status, 200)
        self.assertEqual(report["schema_version"], "skill2workflow-run-audit-report-0.1.0")
        self.assertEqual(report["summary"]["run_count"], 1)
        self.assertEqual(report["summary"]["attention_runs"], 0)
        self.assertEqual(report["runs"][0]["run_id"], run["run_id"])
        self.assertEqual(body_status, 400)
        self.assertEqual(
            body_payload,
            {"error": "audit consistency request must not include a body"},
        )
        self.assertEqual(audit_count_after, audit_count_before)
        self.assertFalse(thread.is_alive())

    def test_audit_consistency_rejects_oversized_projection_without_disclosure(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            service = RuntimeService(_service_config(root))
            host, port = service.server_address
            thread = threading.Thread(target=service._server.handle_request, daemon=True)
            private_value = "private-audit-report-value-" + (
                "x" * MAX_AUDIT_CONSISTENCY_RESPONSE_BYTES
            )
            with patch.object(
                service.control_plane,
                "inspect_run_audit",
                return_value={"private": private_value},
            ):
                thread.start()
                status, payload = _get_json(
                    f"http://{host}:{port}/api/v1/audit-consistency",
                    token=AUTH_TOKEN,
                )
                thread.join(timeout=2)
            service._server.server_close()

        self.assertEqual(status, 503)
        self.assertEqual(payload, {"error": "audit consistency unavailable"})
        self.assertNotIn("private-audit-report-value", json.dumps(payload))
        self.assertFalse(thread.is_alive())

    def test_audit_consistency_is_available_before_readiness(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            service = RuntimeService(_service_config(root))
            host, port = service.server_address
            thread = threading.Thread(target=service._server.handle_request, daemon=True)
            thread.start()
            status, report = _get_json(
                f"http://{host}:{port}/api/v1/audit-consistency",
                token=AUTH_TOKEN,
            )
            thread.join(timeout=2)
            service._server.server_close()

        self.assertEqual(status, 200)
        self.assertEqual(report["summary"]["run_count"], 0)
        self.assertEqual(service.status, "starting")
        self.assertFalse(thread.is_alive())

    def test_recurring_schedule_list_is_authenticated_redacted_and_available_before_readiness(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            service = RuntimeService(_service_config(root))
            service.scheduler.dispatcher.store.add(
                {
                    "schema_version": "skill2workflow-schedule-0.2.0",
                    "schedule": {
                        "id": "schedule_service_report",
                        "workflow_id": "workflow_service",
                        "version": "0.1.0",
                        "starts_at": "2026-08-11T00:00:00Z",
                        "interval_seconds": 60,
                        "missed_run_policy": "latest",
                        "enabled": True,
                    },
                    "trigger": {
                        "idempotency_key_prefix": "schedule_service_report",
                        "input": {"private": "private-schedule-input"},
                    },
                }
            )
            audit_count_before = len(
                LocalControlPlane(root / "state", storage="sqlite").list_audit_events()
            )
            host, port = service.server_address
            thread = threading.Thread(target=service._server.handle_request, daemon=True)
            thread.start()
            denied_status, denied = _get_json(
                f"http://{host}:{port}/api/v1/recurring-schedules"
            )
            thread.join(timeout=2)
            thread = threading.Thread(target=service._server.handle_request, daemon=True)
            thread.start()
            accepted_status, payload = _get_json(
                f"http://{host}:{port}/api/v1/recurring-schedules",
                token=AUTH_TOKEN,
            )
            thread.join(timeout=2)
            service._server.server_close()
            audit_count_after = len(
                LocalControlPlane(root / "state", storage="sqlite").list_audit_events()
            )

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(accepted_status, 200)
        self.assertEqual(
            payload["schema_version"],
            "skill2workflow-recurring-schedule-list-0.1.0",
        )
        self.assertEqual(payload["summary"]["total"], 1)
        self.assertEqual(payload["schedules"][0]["schedule_id"], "schedule_service_report")
        self.assertNotIn("private-schedule-input", json.dumps(payload, ensure_ascii=False))
        self.assertEqual(service.status, "starting")
        self.assertEqual(audit_count_after, audit_count_before)
        self.assertFalse(thread.is_alive())

    def test_recurring_schedule_create_is_authenticated_idempotent_redacted_and_audited(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            service = RuntimeService(config)
            definition = {
                "schema_version": "skill2workflow-schedule-0.2.0",
                "schedule": {
                    "id": "schedule_remote_create",
                    "workflow_id": "workflow_service",
                    "version": "0.1.0",
                    "starts_at": "2026-08-11T00:00:00Z",
                    "interval_seconds": 60,
                    "missed_run_policy": "latest",
                    "enabled": True,
                },
                "trigger": {"input": {"private": "must-not-leak"}},
            }
            ready = threading.Event()
            serve_thread = threading.Thread(
                target=service.serve,
                kwargs={"ready_callback": lambda _service: ready.set()},
                daemon=True,
            )
            serve_thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = service.server_address
            url = f"http://{host}:{port}/api/v1/recurring-schedules"
            denied_status, denied = _post_json(url, {"schedule": definition})
            invalid_status, invalid = _post_json(
                url,
                {"unexpected": definition},
                token=AUTH_TOKEN,
            )
            created_status, created = _post_json(
                url,
                {"schedule": definition},
                token=AUTH_TOKEN,
            )
            replay_status, replay = _post_json(
                url,
                {"schedule": definition},
                token=AUTH_TOKEN,
            )
            changed = json.loads(json.dumps(definition))
            changed["schedule"]["interval_seconds"] = 120
            conflict_status, conflict = _post_json(
                url,
                {"schedule": changed},
                token=AUTH_TOKEN,
            )
            service.begin_shutdown()
            serve_thread.join(timeout=3)
            stored = service.scheduler.dispatcher.store.get("schedule_remote_create")
            audit = LocalControlPlane(state_dir, storage="sqlite").list_audit_events()

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(invalid_status, 400)
        self.assertEqual(
            invalid,
            {"error": "recurring schedule create body must contain schedule"},
        )
        self.assertEqual(created_status, 200)
        self.assertTrue(created["created"])
        self.assertEqual(created["schedule_id"], "schedule_remote_create")
        self.assertEqual(replay_status, 200)
        self.assertFalse(replay["created"])
        self.assertEqual(
            {key: value for key, value in replay.items() if key != "created"},
            {key: value for key, value in created.items() if key != "created"},
        )
        self.assertEqual(conflict_status, 409)
        self.assertEqual(conflict, {"error": "recurring schedule already exists"})
        self.assertEqual(stored["schedule"]["interval_seconds"], 60)
        self.assertNotIn("must-not-leak", json.dumps(created, ensure_ascii=False))
        self.assertEqual(
            [event["type"] for event in audit if event.get("route") == "recurring_schedule_create"],
            [
                "ingress_authentication_denied",
                "ingress_authenticated",
                "ingress_authenticated",
                "ingress_authenticated",
                "ingress_authenticated",
            ],
        )
        created_events = [
            event for event in audit if event.get("type") == "recurring_schedule_created"
        ]
        self.assertEqual([event["created"] for event in created_events], [True, False])
        self.assertFalse(serve_thread.is_alive())

    def test_recurring_schedule_action_is_authenticated_idempotent_and_audited(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            service = RuntimeService(config)
            service.scheduler.dispatcher.store.add(
                {
                    "schema_version": "skill2workflow-schedule-0.2.0",
                    "schedule": {
                        "id": "schedule_service_report",
                        "workflow_id": "workflow_service",
                        "version": "0.1.0",
                        "starts_at": "2099-08-11T00:00:00Z",
                        "interval_seconds": 60,
                        "missed_run_policy": "latest",
                        "enabled": True,
                    },
                    "trigger": {"input": {"private": "must-not-leak"}},
                }
            )
            ready = threading.Event()
            serve_thread = threading.Thread(
                target=service.serve,
                kwargs={"ready_callback": lambda _service: ready.set()},
                daemon=True,
            )
            serve_thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = service.server_address
            denied_status, denied = _post_json(
                f"http://{host}:{port}/api/v1/recurring-schedules/schedule_service_report/disable",
                {},
            )
            invalid_status, invalid = _post_json(
                f"http://{host}:{port}/api/v1/recurring-schedules/schedule_service_report/disable",
                {"unexpected": True},
                token=AUTH_TOKEN,
            )
            null_status, null_value = _post_json(
                f"http://{host}:{port}/api/v1/recurring-schedules/schedule_service_report/disable",
                {"expected_next_run_at": None},
                token=AUTH_TOKEN,
            )
            stale_status, stale = _post_json(
                f"http://{host}:{port}/api/v1/recurring-schedules/schedule_service_report/disable",
                {"expected_next_run_at": "2099-08-11T00:01:00Z"},
                token=AUTH_TOKEN,
            )
            action_status, action = _post_json(
                f"http://{host}:{port}/api/v1/recurring-schedules/schedule_service_report/disable",
                {"expected_next_run_at": "2099-08-11T00:00:00Z"},
                token=AUTH_TOKEN,
            )
            repeat_status, repeated = _post_json(
                f"http://{host}:{port}/api/v1/recurring-schedules/schedule_service_report/disable",
                {},
                token=AUTH_TOKEN,
            )
            service.begin_shutdown()
            serve_thread.join(timeout=3)
            stored = service.scheduler.dispatcher.store.get("schedule_service_report")
            audit = LocalControlPlane(state_dir, storage="sqlite").list_audit_events()

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(invalid_status, 400)
        self.assertEqual(
            invalid,
            {"error": "recurring schedule action body must be an empty JSON object"},
        )
        self.assertEqual(null_status, 400)
        self.assertEqual(
            null_value,
            {"error": "expected_next_run_at must be a non-empty timestamp"},
        )
        self.assertEqual(stale_status, 409)
        self.assertEqual(
            stale,
            {"error": "recurring schedule action precondition failed"},
        )
        self.assertEqual(action_status, 200)
        self.assertEqual(action["schema_version"], "skill2workflow-recurring-schedule-action-0.1.0")
        self.assertEqual(action["schedule_id"], "schedule_service_report")
        self.assertFalse(action["enabled"])
        self.assertEqual(action["status"], "disabled")
        self.assertTrue(action["changed"])
        self.assertEqual(repeat_status, 200)
        self.assertFalse(repeated["changed"])
        self.assertFalse(stored["schedule"]["enabled"])
        self.assertEqual(
            [event["type"] for event in audit if event.get("route") == "recurring_schedule_action"],
            [
                "ingress_authentication_denied",
                "ingress_authenticated",
                "ingress_authenticated",
                "ingress_authenticated",
                "ingress_authenticated",
                "ingress_authenticated",
            ],
        )
        mutations = [event for event in audit if event.get("type") == "recurring_schedule_updated"]
        self.assertEqual(len(mutations), 2)
        self.assertEqual([event["changed"] for event in mutations], [True, False])
        self.assertNotIn("must-not-leak", json.dumps(audit, ensure_ascii=False))
        self.assertFalse(serve_thread.is_alive())

    def test_recurring_schedule_update_is_authenticated_cas_preserving_and_redacted(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            service = RuntimeService(config)
            definition = {
                "schema_version": "skill2workflow-schedule-0.2.0",
                "schedule": {
                    "id": "schedule_remote_update",
                    "workflow_id": "workflow_service",
                    "version": "0.1.0",
                    "starts_at": "2099-08-11T00:00:00Z",
                    "interval_seconds": 60,
                    "missed_run_policy": "latest",
                    "enabled": True,
                },
                "trigger": {"input": {"private": "must-not-leak"}},
            }
            service.scheduler.dispatcher.store.add(definition)
            dispatcher = service.scheduler.dispatcher
            self.assertTrue(dispatcher.try_acquire(now_epoch=1000))
            dispatcher.claim_due("2099-08-11T00:00:00Z", now_epoch=1001)
            current = dispatcher.store.get("schedule_remote_update")
            update = json.loads(json.dumps(definition))
            update["schedule"].update(
                {
                    "workflow_id": "workflow_service_v2",
                    "version": "2.0.0",
                    "interval_seconds": 120,
                    "enabled": True,
                }
            )
            ready = threading.Event()
            serve_thread = threading.Thread(
                target=service.serve,
                kwargs={"ready_callback": lambda _service: ready.set()},
                daemon=True,
            )
            serve_thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = service.server_address
            url = f"http://{host}:{port}/api/v1/recurring-schedules/schedule_remote_update"
            denied_status, denied = _put_json(
                url,
                {
                    "schedule": update,
                    "expected_next_run_at": "2099-08-11T00:00:00+00:00",
                },
            )
            invalid_status, invalid = _put_json(
                url,
                {"schedule": update},
                token=AUTH_TOKEN,
            )
            updated_status, updated = _put_json(
                url,
                {
                    "schedule": update,
                    "expected_next_run_at": current["schedule"]["next_run_at"],
                },
                token=AUTH_TOKEN,
            )
            repeated_status, repeated = _put_json(
                url,
                {
                    "schedule": update,
                    "expected_next_run_at": updated["next_run_at"],
                },
                token=AUTH_TOKEN,
            )
            stale_status, stale = _put_json(
                url,
                {
                    "schedule": dict(update, schedule=dict(update["schedule"], interval_seconds=300)),
                    "expected_next_run_at": "2099-08-11T00:00:00+00:00",
                },
                token=AUTH_TOKEN,
            )
            service.begin_shutdown()
            serve_thread.join(timeout=3)
            stored = dispatcher.store.get("schedule_remote_update")
            audit = LocalControlPlane(state_dir, storage="sqlite").list_audit_events()

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(invalid_status, 400)
        self.assertEqual(
            invalid,
            {"error": "recurring schedule update body must contain schedule and expected_next_run_at"},
        )
        self.assertEqual(updated_status, 200)
        self.assertTrue(updated["changed"])
        self.assertEqual(updated["workflow_id"], "workflow_service_v2")
        self.assertEqual(updated["workflow_version"], "2.0.0")
        self.assertEqual(updated["next_run_at"], "2099-08-11T00:01:00+00:00")
        self.assertEqual(repeated_status, 200)
        self.assertFalse(repeated["changed"])
        self.assertEqual(stale_status, 409)
        self.assertEqual(stale, {"error": "recurring schedule update precondition failed"})
        self.assertEqual(stored["schedule"]["interval_seconds"], 120)
        self.assertEqual(stored["schedule"]["next_run_at"], "2099-08-11T00:01:00+00:00")
        self.assertNotIn("must-not-leak", json.dumps(updated, ensure_ascii=False))
        self.assertEqual(
            [event["type"] for event in audit if event.get("route") == "recurring_schedule_update"],
            [
                "ingress_authentication_denied",
                "ingress_authenticated",
                "ingress_authenticated",
                "ingress_authenticated",
                "ingress_authenticated",
            ],
        )
        updates = [
            event for event in audit if event.get("type") == "recurring_schedule_definition_updated"
        ]
        self.assertEqual([event["changed"] for event in updates], [True, False])
        self.assertNotIn("must-not-leak", json.dumps(audit, ensure_ascii=False))
        self.assertFalse(serve_thread.is_alive())

    def test_recurring_schedule_patch_preserves_trigger_and_rejects_trigger_fields(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            service = RuntimeService(config)
            definition = {
                "schema_version": "skill2workflow-schedule-0.2.0",
                "schedule": {
                    "id": "schedule_remote_patch",
                    "workflow_id": "workflow_service",
                    "version": "0.1.0",
                    "starts_at": "2099-08-11T00:00:00Z",
                    "interval_seconds": 60,
                    "missed_run_policy": "latest",
                    "enabled": True,
                },
                "trigger": {"input": {"private": "patch-secret"}},
            }
            service.scheduler.dispatcher.store.add(definition)
            ready = threading.Event()
            serve_thread = threading.Thread(
                target=service.serve,
                kwargs={"ready_callback": lambda _service: ready.set()},
                daemon=True,
            )
            serve_thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = service.server_address
            url = f"http://{host}:{port}/api/v1/recurring-schedules/schedule_remote_patch"
            current = service.scheduler.dispatcher.store.get("schedule_remote_patch")
            patch = {"workflow_id": "workflow_service_v2", "version": "2.0.0", "interval_seconds": 120}
            denied_status, denied = _patch_json(
                url,
                {"schedule": patch, "expected_next_run_at": current["schedule"]["next_run_at"]},
            )
            updated_status, updated = _patch_json(
                url,
                {"schedule": patch, "expected_next_run_at": current["schedule"]["next_run_at"]},
                token=AUTH_TOKEN,
            )
            invalid_status, invalid = _patch_json(
                url,
                {
                    "schedule": {"trigger": {"input": {"private": "no"}}},
                    "expected_next_run_at": updated["next_run_at"],
                },
                token=AUTH_TOKEN,
            )
            stale_status, stale = _patch_json(
                url,
                {"schedule": {"enabled": False}, "expected_next_run_at": "2099-08-11T00:01:00+00:00"},
                token=AUTH_TOKEN,
            )
            service.begin_shutdown()
            serve_thread.join(timeout=3)
            stored = service.scheduler.dispatcher.store.get("schedule_remote_patch")
            audit = LocalControlPlane(state_dir, storage="sqlite").list_audit_events()

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(updated_status, 200)
        self.assertTrue(updated["changed"])
        self.assertEqual(updated["workflow_id"], "workflow_service_v2")
        self.assertEqual(updated["interval_seconds"], 120)
        self.assertEqual(invalid_status, 400)
        self.assertEqual(invalid, {"error": "recurring schedule patch rejected"})
        self.assertEqual(stale_status, 409)
        self.assertEqual(stale, {"error": "recurring schedule patch precondition failed"})
        self.assertEqual(stored["trigger"]["input"], {"private": "patch-secret"})
        self.assertNotIn("patch-secret", json.dumps(updated, ensure_ascii=False))
        self.assertNotIn("patch-secret", json.dumps(audit, ensure_ascii=False))
        self.assertTrue(any(event.get("type") == "recurring_schedule_patched" for event in audit))
        self.assertFalse(serve_thread.is_alive())

    def test_recurring_schedule_delete_requires_disabled_cas_and_preserves_history(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            service = RuntimeService(config)
            definition = {
                "schema_version": "skill2workflow-schedule-0.2.0",
                "schedule": {
                    "id": "schedule_remote_delete",
                    "workflow_id": "workflow_service",
                    "version": "0.1.0",
                    "starts_at": "2099-08-11T00:00:00Z",
                    "interval_seconds": 60,
                    "missed_run_policy": "latest",
                    "enabled": True,
                },
                "trigger": {"input": {"private": "must-not-leak"}},
            }
            store = service.scheduler.dispatcher.store
            store.add(definition)
            store.set_enabled_with_result("schedule_remote_delete", False)
            ready = threading.Event()
            serve_thread = threading.Thread(
                target=service.serve,
                kwargs={"ready_callback": lambda _service: ready.set()},
                daemon=True,
            )
            serve_thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = service.server_address
            url = f"http://{host}:{port}/api/v1/recurring-schedules/schedule_remote_delete"
            denied_status, denied = _delete_json(
                url,
                {
                    "expected_next_run_at": "2099-08-11T00:00:00+00:00",
                    "confirm": True,
                },
            )
            invalid_status, invalid = _delete_json(
                url,
                {"expected_next_run_at": "2099-08-11T00:00:00+00:00"},
                token=AUTH_TOKEN,
            )
            stale_status, stale = _delete_json(
                url,
                {
                    "expected_next_run_at": "2099-08-11T00:01:00+00:00",
                    "confirm": True,
                },
                token=AUTH_TOKEN,
            )
            deleted_status, deleted = _delete_json(
                url,
                {
                    "expected_next_run_at": "2099-08-11T00:00:00+00:00",
                    "confirm": True,
                },
                token=AUTH_TOKEN,
            )
            replay_status, replay = _delete_json(
                url,
                {
                    "expected_next_run_at": "2099-08-11T00:00:00+00:00",
                    "confirm": True,
                },
                token=AUTH_TOKEN,
            )
            service.begin_shutdown()
            serve_thread.join(timeout=3)
            audit = LocalControlPlane(state_dir, storage="sqlite").list_audit_events()
            with store._connection() as connection:
                dispatch_count = connection.execute(
                    "select count(*) from schedule_dispatches where schedule_id = ?",
                    ("schedule_remote_delete",),
                ).fetchone()[0]

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(invalid_status, 400)
        self.assertEqual(
            invalid,
            {
                "error": "recurring schedule delete body must contain expected_next_run_at and confirm"
            },
        )
        self.assertEqual(stale_status, 409)
        self.assertEqual(stale, {"error": "recurring schedule delete precondition failed"})
        self.assertEqual(deleted_status, 200)
        self.assertEqual(
            deleted,
            {
                "schema_version": "skill2workflow-recurring-schedule-delete-0.1.0",
                "schedule_id": "schedule_remote_delete",
                "deleted": True,
            },
        )
        self.assertEqual(replay_status, 200)
        self.assertEqual(replay["deleted"], False)
        self.assertEqual(dispatch_count, 0)
        self.assertEqual(
            [event["type"] for event in audit if event.get("route") == "recurring_schedule_delete"],
            [
                "ingress_authentication_denied",
                "ingress_authenticated",
                "ingress_authenticated",
                "ingress_authenticated",
                "ingress_authenticated",
            ],
        )
        deleted_events = [
            event for event in audit if event.get("type") == "recurring_schedule_deleted"
        ]
        self.assertEqual([event["deleted"] for event in deleted_events], [True, False])
        self.assertNotIn("must-not-leak", json.dumps(audit, ensure_ascii=False))
        self.assertFalse(serve_thread.is_alive())

    def test_recurring_schedule_dispatch_list_is_authenticated_bounded_and_redacted(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            service = RuntimeService(config)
            store = service.scheduler.dispatcher.store
            # This instance is used only to reach the scheduler's durable
            # store; no serving loop owns its listener, so close it before
            # starting the real service below.
            service._server.server_close()
            record = {
                "dispatch_id": "dispatch_private_001",
                "schedule_id": "schedule_private_report",
                "scheduled_for": "2026-08-11T00:00:00+00:00",
                "status": "uncertain",
                "owner_id": "private-dispatch-owner",
                "claim_expires_at": 1234.0,
                "coalesced_occurrences": 1,
                "run_id": "run_dispatch_private_001",
                "trigger_id": "trigger_dispatch_private_001",
                "error_type": "ProviderPrivateError",
                "completed_at": "2026-08-11T00:01:00+00:00",
                "input": "private-dispatch-input",
            }
            older_record = dict(record)
            older_record.update(
                {
                    "dispatch_id": "dispatch_private_000",
                    "scheduled_for": "2026-08-10T00:00:00+00:00",
                }
            )
            with store._connection() as connection:
                for item in (record, older_record):
                    connection.execute(
                        """
                        insert into schedule_dispatches (
                            dispatch_id, schedule_id, scheduled_for, status,
                            owner_id, claim_expires_at, record_json
                        ) values (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            item["dispatch_id"], item["schedule_id"], item["scheduled_for"],
                            item["status"], item["owner_id"], item["claim_expires_at"],
                            json.dumps(item),
                        ),
                    )
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda running: (holder.update({"service": running}), ready.set()),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            denied_status, denied = _get_json(
                f"http://{host}:{port}/api/v1/recurring-schedule-dispatches"
            )
            accepted_status, accepted = _get_json(
                f"http://{host}:{port}/api/v1/recurring-schedule-dispatches",
                token=AUTH_TOKEN,
            )
            targeted_status, targeted = _get_json(
                f"http://{host}:{port}/api/v1/recurring-schedules/schedule_private_report/dispatches",
                token=AUTH_TOKEN,
            )
            page_status, page = _get_json(
                f"http://{host}:{port}/api/v1/recurring-schedules/schedule_private_report/dispatch-pages?max_items=1",
                token=AUTH_TOKEN,
            )
            page_next_status, page_next = _get_json(
                f"http://{host}:{port}/api/v1/recurring-schedules/schedule_private_report/dispatch-pages?max_items=1&cursor={page['window']['next_cursor']}",
                token=AUTH_TOKEN,
            )
            holder["service"].begin_shutdown()
            thread.join(timeout=3)

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(accepted_status, 200)
        self.assertEqual(
            accepted["schema_version"],
            "skill2workflow-recurring-schedule-dispatch-list-0.1.0",
        )
        self.assertEqual(accepted["summary"]["status_counts"]["uncertain"], 2)
        self.assertEqual(targeted_status, 200)
        self.assertEqual(targeted["schedule_id"], "schedule_private_report")
        self.assertEqual(targeted["dispatches"][0]["status"], "uncertain")
        self.assertEqual(targeted["dispatches"][0]["error_type"], "ProviderPrivateError")
        self.assertEqual(page_status, 200)
        self.assertEqual(page["schema_version"], "skill2workflow-recurring-schedule-dispatch-page-0.1.0")
        self.assertEqual(page["window"]["returned"], 1)
        self.assertTrue(page["window"]["has_more"])
        self.assertEqual(page_next_status, 200)
        self.assertEqual(page_next["window"]["returned"], 1)
        self.assertFalse(page_next["window"]["has_more"])
        serialized = json.dumps(accepted, ensure_ascii=False)
        page_serialized = json.dumps(page, ensure_ascii=False)
        self.assertNotIn("private-dispatch-owner", serialized)
        self.assertNotIn("private-dispatch-input", serialized)
        self.assertNotIn("claim_expires_at", serialized)
        self.assertNotIn("private-dispatch-owner", page_serialized)
        self.assertNotIn("private-dispatch-input", page_serialized)
        self.assertNotIn("claim_expires_at", page_serialized)
        self.assertFalse(thread.is_alive())

    def test_uncertain_dispatch_review_is_authenticated_cas_and_durable(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            service = RuntimeService(config)
            service._server.server_close()
            store = service.scheduler.dispatcher.store
            record = {
                "dispatch_id": "dispatch_review_001",
                "schedule_id": "schedule_review_report",
                "scheduled_for": "2026-08-11T00:00:00+00:00",
                "status": "uncertain",
                "owner_id": "private-review-owner",
                "claim_expires_at": 1234.0,
                "coalesced_occurrences": 1,
                "run_id": "",
                "trigger_id": "",
                "error_type": "",
                "completed_at": "2026-08-11T00:01:00+00:00",
                "input": "private-review-input",
            }
            with store._connection() as connection:
                connection.execute(
                    """
                    insert into schedule_dispatches (
                        dispatch_id, schedule_id, scheduled_for, status,
                        owner_id, claim_expires_at, record_json
                    ) values (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record["dispatch_id"], record["schedule_id"], record["scheduled_for"],
                        record["status"], record["owner_id"], record["claim_expires_at"],
                        json.dumps(record),
                    ),
                )
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda running: (
                        holder.update({"service": running}), ready.set()
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            base = f"http://{host}:{port}/api/v1/recurring-schedule-dispatches/dispatch_review_001/review"
            denied_status, denied = _post_json(
                base,
                {
                    "expected_completed_at": record["completed_at"],
                    "outcome": "effect_not_observed",
                },
            )
            accepted_status, accepted = _post_json(
                base,
                {
                    "expected_completed_at": record["completed_at"],
                    "outcome": "effect_not_observed",
                },
                token=AUTH_TOKEN,
            )
            replay_status, replay = _post_json(
                base,
                {
                    "expected_completed_at": record["completed_at"],
                    "outcome": "effect_not_observed",
                },
                token=AUTH_TOKEN,
            )
            conflict_status, conflict = _post_json(
                base,
                {
                    "expected_completed_at": record["completed_at"],
                    "outcome": "effect_confirmed",
                },
                token=AUTH_TOKEN,
            )
            get_status, fetched = _get_json(base, token=AUTH_TOKEN)
            holder["service"].begin_shutdown()
            thread.join(timeout=3)
            persisted = RecurringScheduleStore(state_dir).list_dispatches()[0]
            audit_events = LocalControlPlane(state_dir, storage="sqlite").list_audit_events()

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(accepted_status, 200)
        self.assertTrue(accepted["changed"])
        self.assertEqual(accepted["status"], "uncertain")
        self.assertEqual(accepted["outcome"], "effect_not_observed")
        self.assertEqual(replay_status, 200)
        self.assertFalse(replay["changed"])
        self.assertEqual(conflict_status, 409)
        self.assertEqual(conflict, {"error": "recurring dispatch review conflict"})
        self.assertEqual(get_status, 200)
        self.assertFalse(fetched["changed"])
        self.assertEqual(fetched["reviewed_at"], accepted["reviewed_at"])
        self.assertEqual(persisted["status"], "uncertain")
        self.assertNotIn("private-review-input", json.dumps(fetched, ensure_ascii=False))
        review_events = [
            event for event in audit_events
            if event.get("type") == "recurring_schedule_dispatch_reviewed"
        ]
        self.assertEqual(len(review_events), 2)
        self.assertEqual(review_events[0]["outcome"], "effect_not_observed")
        self.assertTrue(review_events[0]["changed"])
        self.assertFalse(review_events[1]["changed"])
        self.assertFalse(thread.is_alive())

    def test_workflow_artifact_report_is_authenticated_bounded_and_value_free(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            service = RuntimeService(config)
            workflow = _workflow()
            workflow["workflow"]["name"] = "Private workflow title"
            service.control_plane.publish_workflow(workflow)
            # The bootstrap instance is used for persistence setup only; its
            # listener is never served and must be closed explicitly.
            service._server.server_close()
            (state_dir / "workflows" / "orphan.json").write_text("{}", encoding="utf-8")
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda running: (
                        holder.update({"service": running}), ready.set()
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            denied_status, denied = _get_json(
                f"http://{host}:{port}/api/v1/workflow-artifacts"
            )
            accepted_status, accepted = _get_json(
                f"http://{host}:{port}/api/v1/workflow-artifacts",
                token=AUTH_TOKEN,
            )
            holder["service"].begin_shutdown()
            thread.join(timeout=3)

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(accepted_status, 200)
        self.assertEqual(
            accepted["schema_version"],
            "skill2workflow-workflow-artifact-report-0.1.0",
        )
        self.assertEqual(accepted["status"], "attention")
        self.assertEqual(accepted["summary"]["issue_count"], 1)
        self.assertEqual(len(accepted["issues"]), 1)
        self.assertNotIn("Private workflow title", json.dumps(accepted, ensure_ascii=False))
        self.assertFalse(thread.is_alive())

    def test_backup_readiness_is_authenticated_and_reports_active_lease(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda running: (
                        holder.update({"service": running}), ready.set()
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            denied_status, denied = _get_json(
                f"http://{host}:{port}/api/v1/backup-readiness"
            )
            accepted_status, accepted = _get_json(
                f"http://{host}:{port}/api/v1/backup-readiness",
                token=AUTH_TOKEN,
            )
            holder["service"].begin_shutdown()
            thread.join(timeout=3)

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(accepted_status, 200)
        self.assertEqual(
            accepted["schema_version"],
            "skill2workflow-backup-readiness-0.1.0",
        )
        self.assertEqual(accepted["status"], "blocked")
        self.assertTrue(accepted["active_scheduler_lease"])
        self.assertFalse(accepted["backup_allowed"])
        self.assertEqual(accepted["blocking_reasons"], ["active_scheduler_lease"])
        self.assertFalse(thread.is_alive())

    def test_backup_inventory_is_authenticated_redacted_and_bounded(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            backup_parent = root / "backups"
            config = _service_config(
                root,
                state_dir=state_dir,
                backup_parent_dir=backup_parent,
            )
            initializer = RuntimeService(config)
            initializer._server.server_close()
            create_state_backup(state_dir, backup_parent / "customer-private-2026-08-17")
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda running: (
                        holder.update({"service": running}), ready.set()
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            base_url = f"http://{host}:{port}"
            denied_status, denied = _get_json(
                f"{base_url}/api/v1/backup-inventory?max_items=1"
            )
            accepted_status, accepted = _get_json(
                f"{base_url}/api/v1/backup-inventory?max_items=1",
                token=AUTH_TOKEN,
            )
            malformed_status, malformed = _get_json(
                f"{base_url}/api/v1/backup-inventory?max_items=101",
                token=AUTH_TOKEN,
            )
            holder["service"].begin_shutdown()
            thread.join(timeout=3)

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(accepted_status, 200)
        self.assertEqual(
            accepted["schema_version"],
            "skill2workflow-remote-backup-inventory-0.1.0",
        )
        self.assertEqual(accepted["total"], 1)
        self.assertEqual(accepted["window"], {"max_items": 1, "returned": 1, "truncated": False})
        self.assertEqual(accepted["backups"][0]["status"], "valid")
        self.assertNotIn("customer-private-2026-08-17", json.dumps(accepted))
        self.assertNotIn(str(backup_parent), json.dumps(accepted))
        self.assertEqual(malformed_status, 400)
        self.assertEqual(malformed, {"error": "backup inventory max_items must be an integer from 1 through 100"})
        self.assertFalse(thread.is_alive())

    def test_backup_inventory_page_is_authenticated_redacted_and_cursor_paged(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            backup_parent = root / "backups"
            config = _service_config(
                root,
                state_dir=state_dir,
                backup_parent_dir=backup_parent,
            )
            initializer = RuntimeService(config)
            initializer._server.server_close()
            for name, timestamp in (
                ("customer-private-old", "2026-08-14T00:00:01+00:00"),
                ("customer-private-middle", "2026-08-14T00:00:02+00:00"),
                ("customer-private-new", "2026-08-14T00:00:03+00:00"),
            ):
                backup_dir = backup_parent / name
                create_state_backup(state_dir, backup_dir)
                manifest_path = backup_dir / "manifest.json"
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                manifest["created_at"] = timestamp
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                manifest_path.chmod(0o600)
            invalid = backup_parent / "customer-private-ambiguous"
            create_state_backup(state_dir, invalid)
            manifest_path = invalid / "manifest.json"
            original = manifest_path.read_text(encoding="utf-8")
            manifest_path.write_text(original.replace("{", '{"database_count": 3,', 1), encoding="utf-8")
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda running: (
                        holder.update({"service": running}), ready.set()
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            base_url = f"http://{host}:{port}"
            try:
                denied_status, denied = _get_json(
                    f"{base_url}/api/v1/backup-inventory-pages?max_items=2"
                )
                first_status, first = _get_json(
                    f"{base_url}/api/v1/backup-inventory-pages?max_items=2",
                    token=AUTH_TOKEN,
                )
                cursor = first["window"]["next_cursor"]
                second_status, second = _get_json(
                    f"{base_url}/api/v1/backup-inventory-pages?max_items=2&cursor={cursor}",
                    token=AUTH_TOKEN,
                )
                malformed_status, malformed = _get_json(
                    f"{base_url}/api/v1/backup-inventory-pages?cursor=not-a-valid-cursor",
                    token=AUTH_TOKEN,
                )
            finally:
                holder["service"].begin_shutdown()
                thread.join(timeout=3)

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(first_status, 200)
        self.assertEqual(first["schema_version"], "skill2workflow-remote-backup-inventory-page-0.1.0")
        self.assertEqual(first["total"], 4)
        self.assertEqual(first["window"]["returned"], 2)
        self.assertEqual([item["status"] for item in first["backups"]], ["valid", "valid"])
        self.assertTrue(first["window"]["has_more"])
        self.assertEqual(second_status, 200)
        self.assertEqual(second["window"]["returned"], 2)
        self.assertEqual([item["status"] for item in second["backups"]], ["valid", "invalid"])
        self.assertFalse(second["window"]["has_more"])
        serialized = json.dumps({"first": first, "second": second}, ensure_ascii=False)
        self.assertNotIn("customer-private", serialized)
        self.assertNotIn(str(backup_parent), serialized)
        self.assertEqual(malformed_status, 400)
        self.assertEqual(malformed, {"error": "backup inventory page cursor is invalid"})
        self.assertFalse(thread.is_alive())

    def test_backup_retention_plan_is_authenticated_aggregate_and_redacted(self):
        policy = {
            "schema_version": "skill2workflow-backup-retention-policy-0.1.0",
            "retention": {
                "expire_before": "2026-08-14T00:00:03Z",
                "minimum_keep": 1,
            },
        }
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            backup_parent = root / "backups"
            config = _service_config(
                root,
                state_dir=state_dir,
                backup_parent_dir=backup_parent,
            )
            initializer = RuntimeService(config)
            initializer._server.server_close()
            for name, timestamp in (
                ("customer-private-old", "2026-08-14T00:00:01+00:00"),
                ("customer-private-new", "2026-08-14T00:00:04+00:00"),
            ):
                backup_dir = backup_parent / name
                create_state_backup(state_dir, backup_dir)
                manifest_path = backup_dir / "manifest.json"
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                manifest["created_at"] = timestamp
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                manifest_path.chmod(0o600)
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda running: (
                        holder.update({"service": running}), ready.set()
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            url = f"http://{host}:{port}/api/v1/backup-retention-plan"
            try:
                denied_status, denied = _post_json(url, {"policy": policy})
                malformed_status, malformed = _post_json(
                    url,
                    {"policy": {"schema_version": "unsupported"}},
                    token=AUTH_TOKEN,
                )
                accepted_status, accepted = _post_json(
                    url,
                    {"policy": policy},
                    token=AUTH_TOKEN,
                )
            finally:
                holder["service"].begin_shutdown()
                thread.join(timeout=3)

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(malformed_status, 400)
        self.assertEqual(malformed, {"error": "backup retention plan rejected"})
        self.assertEqual(accepted_status, 200)
        self.assertEqual(
            accepted["schema_version"],
            "skill2workflow-remote-backup-retention-plan-0.1.0",
        )
        self.assertEqual(accepted["status"], "ready")
        self.assertEqual(accepted["summary"]["eligible_backups"], 1)
        serialized = json.dumps(accepted, ensure_ascii=False)
        self.assertNotIn("customer-private", serialized)
        self.assertNotIn(str(backup_parent), serialized)
        self.assertFalse(thread.is_alive())

    def test_retention_readiness_is_authenticated_bounded_and_blocks_live_service(self):
        policy = {
            "schema_version": "skill2workflow-retention-policy-0.3.0",
            "retention": {
                "delete_before": "2026-01-01T00:00:00Z",
                "terminal_run_statuses": ["completed", "failed", "cancelled", "interrupted"],
                "terminal_dispatch_statuses": ["completed", "failed", "skipped", "uncertain"],
            },
        }
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda running: (
                        holder.update({"service": running}), ready.set()
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            url = f"http://{host}:{port}/api/v1/retention-readiness"
            try:
                denied_status, denied = _post_json(url, {"policy": policy})
                malformed_status, malformed = _post_json(
                    url,
                    {"policy": {"schema_version": "unsupported"}},
                    token=AUTH_TOKEN,
                )
                accepted_status, accepted = _post_json(
                    url,
                    {"policy": policy},
                    token=AUTH_TOKEN,
                )
            finally:
                holder["service"].begin_shutdown()
                thread.join(timeout=3)

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(malformed_status, 400)
        self.assertEqual(malformed, {"error": "retention readiness rejected"})
        self.assertEqual(accepted_status, 200)
        self.assertEqual(
            accepted["schema_version"],
            "skill2workflow-retention-readiness-0.1.0",
        )
        self.assertEqual(accepted["status"], "blocked")
        self.assertTrue(accepted["active_scheduler_lease"])
        self.assertFalse(accepted["plan_available"])
        self.assertEqual(accepted["blocking_reasons"], ["active_scheduler_lease"])
        self.assertTrue(all(value is None for value in accepted["eligible"].values()))
        self.assertFalse(thread.is_alive())

    def test_operational_readiness_is_authenticated_aggregate_and_redacted(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda running: (
                        holder.update({"service": running}), ready.set()
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            base_url = f"http://{host}:{port}"
            try:
                denied_status, denied = _get_json(
                    f"{base_url}/api/v1/operational-readiness"
                )
                report = fetch_operational_readiness(
                    base_url,
                    config.auth_token_file,
                )
                body_status, body = _get_raw_get(
                    f"{base_url}/api/v1/operational-readiness",
                    token=AUTH_TOKEN,
                    body=b"{}",
                )
            finally:
                holder["service"].begin_shutdown()
                thread.join(timeout=3)

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(report["status"], "ready")
        self.assertEqual(report["service"]["status"], "ready")
        self.assertTrue(report["service"]["ready"])
        self.assertEqual(report["checks"]["workflow_artifacts"], {
            "status": "clean",
            "issue_count": 0,
        })
        self.assertEqual(report["checks"]["audit_integrity"]["status"], "valid")
        self.assertEqual(report["checks"]["offline_backup"]["status"], "blocked")
        self.assertEqual(report["operator_notes"], ["offline_backup_requires_stop"])
        self.assertEqual(body_status, 400)
        self.assertEqual(body, {"error": "operational readiness request must not include a body"})
        self.assertFalse(thread.is_alive())

    def test_audit_integrity_is_authenticated_payload_free_and_read_only(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow())
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda running: (
                        holder.update({"service": running}), ready.set()
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            denied_status, denied = _get_json(
                f"http://{host}:{port}/api/v1/audit-integrity"
            )
            accepted_status, accepted = _get_json(
                f"http://{host}:{port}/api/v1/audit-integrity",
                token=AUTH_TOKEN,
            )
            body_connection = http.client.HTTPConnection(host, port, timeout=2)
            body_connection.request(
                "GET",
                "/api/v1/audit-integrity",
                body=b"{}",
                headers={"Authorization": f"Bearer {AUTH_TOKEN}"},
            )
            body_response = body_connection.getresponse()
            body_payload = json.loads(body_response.read().decode("utf-8"))
            body_status = body_response.status
            body_connection.close()
            holder["service"].begin_shutdown()
            thread.join(timeout=3)

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(accepted_status, 200)
        self.assertEqual(
            accepted["schema_version"],
            "skill2workflow-audit-integrity-0.1.0",
        )
        self.assertEqual(accepted["status"], "valid")
        self.assertEqual(accepted["algorithm"], "sha256-chain-v1")
        self.assertGreater(accepted["event_count"], 0)
        self.assertEqual(len(accepted["head_digest"]), 64)
        self.assertEqual(body_status, 400)
        self.assertEqual(
            body_payload,
            {"error": "audit integrity request must not include a body"},
        )
        self.assertFalse(thread.is_alive())

    def test_audit_integrity_rejects_oversized_projection_without_disclosure(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            service = RuntimeService(_service_config(root))
            host, port = service.server_address
            thread = threading.Thread(target=service._server.handle_request, daemon=True)
            private_value = "private-audit-integrity-value-" + (
                "x" * MAX_AUDIT_INTEGRITY_RESPONSE_BYTES
            )
            with patch.object(
                service.control_plane,
                "verify_audit_integrity",
                return_value={"private": private_value},
            ):
                thread.start()
                status, payload = _get_json(
                    f"http://{host}:{port}/api/v1/audit-integrity",
                    token=AUTH_TOKEN,
                )
                thread.join(timeout=2)
            service._server.server_close()

        self.assertEqual(status, 503)
        self.assertEqual(payload, {"error": "audit integrity unavailable"})
        self.assertNotIn("private-audit-integrity-value", json.dumps(payload))
        self.assertFalse(thread.is_alive())

    def test_runtime_info_is_authenticated_bounded_and_reports_compatibility(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _service_config(root)
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda running: (
                        holder.update({"service": running}), ready.set()
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            denied_status, denied = _get_json(
                f"http://{host}:{port}/api/v1/runtime-info"
            )
            accepted_status, accepted = _get_json(
                f"http://{host}:{port}/api/v1/runtime-info",
                token=AUTH_TOKEN,
            )
            body_connection = http.client.HTTPConnection(host, port, timeout=2)
            body_connection.request(
                "GET",
                "/api/v1/runtime-info",
                body=b"{}",
                headers={"Authorization": f"Bearer {AUTH_TOKEN}"},
            )
            body_response = body_connection.getresponse()
            body_payload = json.loads(body_response.read().decode("utf-8"))
            body_status = body_response.status
            body_connection.close()
            holder["service"].begin_shutdown()
            thread.join(timeout=3)

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(accepted_status, 200)
        self.assertEqual(
            accepted["schema_version"],
            "skill2workflow-runtime-info-0.1.0",
        )
        self.assertEqual(accepted["package_version"], "0.1.0")
        self.assertEqual(accepted["compatibility_line"], "0.1.x")
        self.assertEqual(accepted["service_schema_version"], SERVICE_SCHEMA_VERSION)
        self.assertEqual(accepted["workflow_dsl_schema_version"], "0.1.0")
        self.assertEqual(accepted["storage"], "sqlite")
        self.assertEqual(
            accepted["state_layout_version"],
            "skill2workflow-sqlite-layout-0.1.0",
        )
        self.assertEqual(accepted["service_status"], "ready")
        self.assertTrue(accepted["service_ready"])
        self.assertTrue(accepted["scheduler_lease_owned"])
        self.assertEqual(body_status, 400)
        self.assertEqual(
            body_payload,
            {"error": "runtime info request must not include a body"},
        )
        self.assertLess(len(json.dumps(accepted).encode("utf-8")), MAX_RUNTIME_INFO_RESPONSE_BYTES)
        self.assertFalse(thread.is_alive())

    def test_audit_consistency_can_target_one_run_beyond_the_global_window(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow())
            run = control.run_published_workflow("workflow_service", "0.1.0")
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda service: (
                        holder.update({"service": service}),
                        ready.set(),
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            url = f"http://{host}:{port}/api/v1/audit-consistency/{run['run_id']}"
            status, report = _get_json(url, token=AUTH_TOKEN)
            holder["service"].begin_shutdown()
            thread.join(timeout=3)

        self.assertEqual(status, 200)
        self.assertEqual(report["summary"]["run_count"], 1)
        self.assertEqual(report["summary"]["checked_runs"], 1)
        self.assertEqual(report["runs"][0]["run_id"], run["run_id"])
        self.assertFalse(report["summary"]["truncated"])
        self.assertFalse(thread.is_alive())
    def test_business_routes_fail_fast_when_admission_budget_is_exhausted_but_probes_remain_available(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            service = RuntimeService(_service_config(root))
            host, port = service.server_address
            held = [
                service._request_admission.acquire(blocking=False)
                for _ in range(MAX_CONCURRENT_BUSINESS_REQUESTS)
            ]
            self.assertTrue(all(held))
            try:
                metrics_thread = threading.Thread(target=service._server.handle_request, daemon=True)
                metrics_thread.start()
                metrics_status, metrics_payload = _get_json(
                    f"http://{host}:{port}/metrics",
                    token=AUTH_TOKEN,
                )
                metrics_thread.join(timeout=2)

                health_thread = threading.Thread(target=service._server.handle_request, daemon=True)
                health_thread.start()
                health_status, health_payload = _get_json(f"http://{host}:{port}/healthz")
                health_thread.join(timeout=2)
            finally:
                for acquired in held:
                    if acquired:
                        service._request_admission.release()
                service._server.server_close()

        self.assertEqual(metrics_status, 429)
        self.assertEqual(metrics_payload, {"error": "service concurrency limit reached"})
        self.assertEqual(health_status, 200)
        self.assertEqual(health_payload, {"service": "skill2workflow", "status": "ok"})
        self.assertFalse(metrics_thread.is_alive())
        self.assertFalse(health_thread.is_alive())

    def test_live_control_snapshot_is_authenticated_bounded_and_read_only(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow())
            control.run_published_workflow("workflow_service", "0.1.0")
            audit_count_before = len(control.list_audit_events())
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda service: (
                        holder.update({"service": service}),
                        ready.set(),
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            url = f"http://{host}:{port}/api/v1/control-snapshot"

            denied_status, denied = _get_json(url)
            accepted_status, snapshot = _get_json(url, token=AUTH_TOKEN)
            body_connection = http.client.HTTPConnection(host, port, timeout=2)
            body_connection.request(
                "GET",
                "/api/v1/control-snapshot",
                body=b"{}",
                headers={"Authorization": f"Bearer {AUTH_TOKEN}"},
            )
            body_response = body_connection.getresponse()
            body_payload = json.loads(body_response.read().decode("utf-8"))
            body_status = body_response.status
            body_connection.close()
            holder["service"].begin_shutdown()
            thread.join(timeout=3)
            audit_count_after = len(
                LocalControlPlane(
                    state_dir, storage="sqlite"
                ).list_audit_events()
            )

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(accepted_status, 200)
        self.assertEqual(
            snapshot["schema_version"],
            "skill2workflow-control-snapshot-0.1.0",
        )
        self.assertEqual(snapshot["summary"]["workflow_count"], 1)
        self.assertGreaterEqual(snapshot["summary"]["run_count"], 1)
        self.assertEqual(snapshot["window"]["max_items"], 100)
        self.assertEqual(body_status, 400)
        self.assertEqual(
            body_payload,
            {"error": "live control snapshot request must not include a body"},
        )
        self.assertEqual(audit_count_after, audit_count_before)
        self.assertFalse(thread.is_alive())

    def test_live_control_snapshot_is_available_before_readiness(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            service = RuntimeService(_service_config(root))
            host, port = service.server_address
            thread = threading.Thread(target=service._server.handle_request, daemon=True)
            thread.start()

            status, snapshot = _get_json(
                f"http://{host}:{port}/api/v1/control-snapshot",
                token=AUTH_TOKEN,
            )
            thread.join(timeout=2)
            service._server.server_close()

        self.assertEqual(status, 200)
        self.assertEqual(snapshot["summary"]["workflow_count"], 0)
        self.assertEqual(service.status, "starting")
        self.assertFalse(thread.is_alive())

    def test_live_control_snapshot_rejects_oversized_output_without_disclosure(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            service = RuntimeService(_service_config(root))
            host, port = service.server_address
            thread = threading.Thread(target=service._server.handle_request, daemon=True)
            oversized_private_value = "private-value-" + (
                "x" * MAX_LIVE_CONTROL_SNAPSHOT_BYTES
            )
            with patch(
                "skill2workflow.service.build_control_snapshot_from_control",
                return_value={"value": oversized_private_value},
            ):
                thread.start()
                status, payload = _get_json(
                    f"http://{host}:{port}/api/v1/control-snapshot",
                    token=AUTH_TOKEN,
                )
                thread.join(timeout=2)
            service._server.server_close()

        self.assertEqual(status, 503)
        self.assertEqual(payload, {"error": "control snapshot unavailable"})
        self.assertNotIn("private-value", json.dumps(payload))
        self.assertFalse(thread.is_alive())

    def test_run_detail_is_authenticated_redacted_bounded_and_read_only(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow())
            run = control.run_published_workflow("workflow_service", "0.1.0")
            state = control.get_run(run["run_id"])
            state["context"] = {"private_input": "private-input-value"}
            state["node_results"]["start"]["output"] = "private-output-value"
            state["events"].append(
                {
                    "type": "connector_failed",
                    "node_id": "start",
                    "timestamp": "2026-08-13T00:00:00+00:00",
                    "error": "private-error-value",
                    "response": "private-response-value",
                }
            )
            control.executor.store.save(state)
            audit_count_before = len(control.list_audit_events())
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda service: (
                        holder.update({"service": service}),
                        ready.set(),
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            url = f"http://{host}:{port}/runs/{run['run_id']}"

            denied_status, denied = _get_json(url)
            accepted_status, detail = _get_json(url, token=AUTH_TOKEN)
            missing_status, missing = _get_json(
                f"http://{host}:{port}/runs/run_missing_detail"
                , token=AUTH_TOKEN,
            )
            body_connection = http.client.HTTPConnection(host, port, timeout=2)
            body_connection.request(
                "GET",
                f"/runs/{run['run_id']}",
                body=b"{}",
                headers={"Authorization": f"Bearer {AUTH_TOKEN}"},
            )
            body_response = body_connection.getresponse()
            body_payload = json.loads(body_response.read().decode("utf-8"))
            body_status = body_response.status
            body_connection.close()
            holder["service"].begin_shutdown()
            thread.join(timeout=3)
            audit_count_after = len(
                LocalControlPlane(state_dir, storage="sqlite").list_audit_events()
            )

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(accepted_status, 200)
        self.assertEqual(detail["run"]["run_id"], run["run_id"])
        self.assertEqual(detail["schema_version"], "skill2workflow-run-detail-0.2.0")
        serialized = json.dumps(detail, ensure_ascii=False)
        for private_value in (
            "private-input-value",
            "private-output-value",
            "private-error-value",
            "private-response-value",
        ):
            self.assertNotIn(private_value, serialized)
        self.assertNotIn("context", serialized)
        self.assertNotIn("error", detail["events"][-1])
        self.assertIn("has_error", detail["events"][-1])
        self.assertEqual(missing_status, 404)
        self.assertEqual(missing, {"error": "run not found"})
        self.assertEqual(body_status, 400)
        self.assertEqual(body_payload, {"error": "run detail request must not include a body"})
        self.assertEqual(audit_count_after, audit_count_before)
        self.assertFalse(thread.is_alive())

    def test_run_detail_rejects_oversized_projection_without_disclosure(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            service = RuntimeService(_service_config(root))
            host, port = service.server_address
            thread = threading.Thread(target=service._server.handle_request, daemon=True)
            private_value = "private-run-detail-value-" + ("x" * 70000)
            with patch(
                "skill2workflow.service.build_run_detail_from_control",
                return_value={"private": private_value},
            ):
                thread.start()
                status, payload = _get_json(
                    f"http://{host}:{port}/runs/run_oversized_detail",
                    token=AUTH_TOKEN,
                )
                thread.join(timeout=2)
            service._server.server_close()

        self.assertEqual(status, 503)
        self.assertEqual(payload, {"error": "run detail unavailable"})
        self.assertNotIn("private-run-detail-value", json.dumps(payload))
        self.assertFalse(thread.is_alive())

    def test_run_list_is_authenticated_bounded_and_read_only(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow())
            run = control.run_published_workflow("workflow_service", "0.1.0")
            state = control.get_run(run["run_id"])
            state["context"] = {"private_input": "private-list-input"}
            state["node_results"]["start"]["output"] = "private-list-output"
            control.executor.store.save(state)
            audit_count_before = len(control.list_audit_events())
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda service: (
                        holder.update({"service": service}),
                        ready.set(),
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            url = f"http://{host}:{port}/runs"

            denied_status, denied = _get_json(url)
            accepted_status, listing = _get_json(url, token=AUTH_TOKEN)
            body_connection = http.client.HTTPConnection(host, port, timeout=2)
            body_connection.request(
                "GET",
                "/runs",
                body=b"{}",
                headers={"Authorization": f"Bearer {AUTH_TOKEN}"},
            )
            body_response = body_connection.getresponse()
            body_payload = json.loads(body_response.read().decode("utf-8"))
            body_status = body_response.status
            body_connection.close()
            holder["service"].begin_shutdown()
            thread.join(timeout=3)
            audit_count_after = len(
                LocalControlPlane(state_dir, storage="sqlite").list_audit_events()
            )

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(accepted_status, 200)
        self.assertEqual(listing["schema_version"], "skill2workflow-run-list-0.1.0")
        self.assertEqual(listing["summary"]["total"], 1)
        self.assertEqual(len(listing["runs"]), 1)
        serialized = json.dumps(listing, ensure_ascii=False)
        self.assertNotIn("private-list-input", serialized)
        self.assertNotIn("private-list-output", serialized)
        self.assertNotIn("context", serialized)
        self.assertEqual(body_status, 400)
        self.assertEqual(body_payload, {"error": "run list request must not include a body"})
        self.assertEqual(audit_count_after, audit_count_before)
        self.assertFalse(thread.is_alive())

    def test_run_page_is_authenticated_filtered_and_cursor_paged(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow())
            control.run_published_workflow("workflow_service", "0.1.0")
            control.run_published_workflow("workflow_service", "0.1.0")
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={"config": config, "ready_callback": lambda service: (holder.update({"service": service}), ready.set())},
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            status, page = _get_json(
                f"http://{host}:{port}/api/v1/runs?status=completed&workflow_id=workflow_service&max_items=1",
                token=AUTH_TOKEN,
            )
            holder["service"].begin_shutdown()
            thread.join(timeout=3)

        self.assertEqual(status, 200)
        self.assertEqual(page["schema_version"], "skill2workflow-run-list-0.2.0")
        self.assertEqual(page["filters"], {"status": "completed", "workflow_id": "workflow_service"})
        self.assertEqual(page["summary"]["total"], 2)
        self.assertEqual(page["window"]["returned"], 1)
        self.assertTrue(page["window"]["has_more"])
        self.assertFalse(thread.is_alive())

    def test_audit_event_page_is_authenticated_filtered_cursor_paged_and_redacted(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            control = LocalControlPlane(state_dir, storage="sqlite")
            for event_type in ("run_started", "connector_failed", "run_completed"):
                control.store.append_audit(
                    {
                        "type": event_type,
                        "workflow_id": "workflow_private_remote",
                        "workflow_version": "0.1.0",
                        "run_id": "run_private_remote",
                        "timestamp": "2026-08-17T00:00:00Z",
                        "error": "private raw provider error",
                        "connector_metadata": {"secret": "private connector value"},
                    }
                )
            audit_count_before = len(control.list_audit_events())
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda service: (
                        holder.update({"service": service}),
                        ready.set(),
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            base_url = f"http://{host}:{port}/api/v1/audit-events"
            denied_status, denied = _get_json(base_url)
            first_status, first = _get_json(
                base_url + "?workflow_id=workflow_private_remote&max_items=2",
                token=AUTH_TOKEN,
            )
            second_status, second = _get_json(
                base_url + "?workflow_id=workflow_private_remote&max_items=2&cursor=" + first["window"]["next_cursor"],
                token=AUTH_TOKEN,
            )
            body_status, body = _get_raw_get(base_url, token=AUTH_TOKEN, body=b"{}")
            holder["service"].begin_shutdown()
            thread.join(timeout=3)
            audit_count_after = len(LocalControlPlane(state_dir, storage="sqlite").list_audit_events())

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual((first_status, second_status), (200, 200))
        self.assertEqual(first["schema_version"], "skill2workflow-audit-event-list-0.1.0")
        self.assertEqual([event["sequence"] for event in first["events"]], [2, 3])
        self.assertEqual([event["sequence"] for event in second["events"]], [1])
        serialized = json.dumps(first, ensure_ascii=False)
        self.assertNotIn("private raw provider error", serialized)
        self.assertNotIn("private connector value", serialized)
        self.assertEqual(body_status, 400)
        self.assertEqual(body, {"error": "audit event page request must not include a body"})
        self.assertEqual(audit_count_after, audit_count_before)
        self.assertFalse(thread.is_alive())

    def test_support_bundle_is_authenticated_redacted_bounded_and_read_only(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow())
            run = control.run_published_workflow("workflow_service", "0.1.0")
            state = control.get_run(run["run_id"])
            state["context"] = {"private_input": "private-bundle-input"}
            state["node_results"]["start"]["output"] = "private-bundle-output"
            control.executor.store.save(state)
            audit_count_before = len(control.list_audit_events())
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda service: (
                        holder.update({"service": service}),
                        ready.set(),
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            url = f"http://{host}:{port}/api/v1/support-bundle"

            denied_status, denied = _get_json(url)
            accepted_status, bundle = _get_json(url, token=AUTH_TOKEN)
            body_connection = http.client.HTTPConnection(host, port, timeout=2)
            body_connection.request(
                "GET",
                "/api/v1/support-bundle",
                body=b"{}",
                headers={"Authorization": f"Bearer {AUTH_TOKEN}"},
            )
            body_response = body_connection.getresponse()
            body_payload = json.loads(body_response.read().decode("utf-8"))
            body_status = body_response.status
            body_connection.close()
            holder["service"].begin_shutdown()
            thread.join(timeout=3)
            audit_count_after = len(
                LocalControlPlane(state_dir, storage="sqlite").list_audit_events()
            )

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(accepted_status, 200)
        self.assertEqual(bundle["schema_version"], "skill2workflow-support-bundle-0.1.0")
        self.assertEqual(bundle["service"]["storage"], "sqlite")
        self.assertEqual(bundle["run_list"]["summary"]["total"], 1)
        self.assertEqual(bundle["observability"]["service_status"], "ready")
        serialized = json.dumps(bundle, ensure_ascii=False)
        self.assertNotIn("private-bundle-input", serialized)
        self.assertNotIn("private-bundle-output", serialized)
        self.assertNotIn(str(state_dir), serialized)
        self.assertEqual(body_status, 400)
        self.assertEqual(body_payload, {"error": "support bundle request must not include a body"})
        self.assertEqual(audit_count_after, audit_count_before)
        self.assertFalse(thread.is_alive())

    def test_support_bundle_rejects_oversized_projection_without_disclosure(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            service = RuntimeService(_service_config(root))
            host, port = service.server_address
            thread = threading.Thread(target=service._server.handle_request, daemon=True)
            private_value = "private-support-bundle-value-" + ("x" * 140000)
            with patch(
                "skill2workflow.service.build_support_bundle_from_control",
                return_value={"private": private_value},
            ):
                thread.start()
                status, payload = _get_json(
                    f"http://{host}:{port}/api/v1/support-bundle",
                    token=AUTH_TOKEN,
                )
                thread.join(timeout=2)
            service._server.server_close()

        self.assertEqual(status, 503)
        self.assertEqual(payload, {"error": "support bundle unavailable"})
        self.assertNotIn("private-support-bundle-value", json.dumps(payload))
        self.assertFalse(thread.is_alive())

    def test_auth_token_read_is_descriptor_bound_against_path_replacement(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            token_file = root / "ingress.token"
            replacement = root / "replacement.token"
            token_file.write_text(AUTH_TOKEN, encoding="utf-8")
            replacement.write_text("r" * 48, encoding="utf-8")
            token_file.chmod(0o600)
            replacement.chmod(0o600)
            real_open = __import__("os").open
            replaced = False

            def replace_before_open(path, flags, *args):
                nonlocal replaced
                if Path(path) == token_file and not replaced:
                    replaced = True
                    replacement.replace(token_file)
                return real_open(path, flags, *args)

            with patch("skill2workflow.service.os.open", side_effect=replace_before_open):
                with self.assertRaisesRegex(ValueError, "changed while being read"):
                    FileBearerTokenAuthenticator(token_file)

    def test_auth_token_read_rejects_oversized_file_before_decoding(self):
        with TemporaryDirectory() as tmp:
            token_file = Path(tmp) / "ingress.token"
            token_file.write_bytes(b"x" * (MAX_AUTH_TOKEN_BYTES + 1))
            token_file.chmod(0o600)

            with self.assertRaisesRegex(ValueError, "size limit"):
                FileBearerTokenAuthenticator(token_file)

    def test_metrics_route_requires_auth_and_exports_only_aggregate_text(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            LocalControlPlane(state_dir, storage="sqlite").publish_workflow(_workflow())
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda service: (
                        holder.update({"service": service}),
                        ready.set(),
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            url = f"http://{host}:{port}/metrics"

            denied_status, _, _ = _get_raw(url)
            accepted_status, content_type, first_metrics = _get_raw(
                url, token=AUTH_TOKEN
            )
            _, _, second_metrics = _get_raw(url, token=AUTH_TOKEN)
            holder["service"].begin_shutdown()
            thread.join(timeout=3)
            audit_count = len(
                LocalControlPlane(state_dir, storage="sqlite").list_audit_events()
            )

        self.assertEqual(denied_status, 401)
        self.assertEqual(accepted_status, 200)
        self.assertEqual(
            content_type,
            "text/plain; version=0.0.4; charset=utf-8",
        )
        self.assertIn("skill2workflow_service_ready 1", first_metrics)
        self.assertIn("skill2workflow_workflow_deadline_due_runs 0\n", first_metrics)
        self.assertRegex(first_metrics, r"(?m)^skill2workflow_workflow_deadline_sweep_age_seconds [0-9]+\.[0-9]{3}$")
        self.assertIn(
            'skill2workflow_http_requests_total{route="metrics",status_class="4xx"} 1',
            first_metrics,
        )
        self.assertIn(
            'skill2workflow_http_requests_total{route="metrics",status_class="2xx"} 1',
            second_metrics,
        )
        self.assertNotIn("workflow_id", first_metrics + second_metrics)
        self.assertNotIn("service continuity", first_metrics + second_metrics)
        self.assertNotIn(AUTH_TOKEN, first_metrics + second_metrics)
        self.assertEqual(audit_count, 1)
        self.assertFalse(thread.is_alive())

    def test_metrics_exposes_admitted_inflight_request_pressure(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            service = RuntimeService(_service_config(root))
            entered = threading.Event()
            release = threading.Event()
            result = {}

            def blocking_webhook(*_args, **_kwargs):
                entered.set()
                self.assertTrue(release.wait(timeout=2))
                return {"run_id": "run_inflight_metrics"}

            def send_blocked_request():
                status_code, payload = _post_json(
                    f"http://{service.server_address[0]}:{service.server_address[1]}"
                    "/webhooks/workflow_service/0.1.0",
                    {},
                    token=AUTH_TOKEN,
                )
                result.update({"status": status_code, "payload": payload})

            with patch(
                "skill2workflow.service.handle_webhook_request",
                side_effect=blocking_webhook,
            ), patch.object(
                service,
                "readiness",
                return_value=(200, {"service": "skill2workflow", "status": "ready"}),
            ):
                request_thread = threading.Thread(
                    target=send_blocked_request,
                    daemon=True,
                )
                request_server_thread = threading.Thread(
                    target=service._server.handle_request,
                    daemon=True,
                )
                request_server_thread.start()
                request_thread.start()
                self.assertTrue(entered.wait(timeout=2))

                metrics_thread = threading.Thread(
                    target=service._server.handle_request,
                    daemon=True,
                )
                metrics_thread.start()
                status, _, metrics = _get_raw(
                    f"http://{service.server_address[0]}:{service.server_address[1]}"
                    "/metrics",
                    token=AUTH_TOKEN,
                )
                metrics_thread.join(timeout=2)
                self.assertIn(
                    "skill2workflow_service_inflight_requests 1",
                    metrics,
                )

                release.set()
                request_thread.join(timeout=2)

                final_metrics_thread = threading.Thread(
                    target=service._server.handle_request,
                    daemon=True,
                )
                final_metrics_thread.start()
                _, _, final_metrics = _get_raw(
                    f"http://{service.server_address[0]}:{service.server_address[1]}"
                    "/metrics",
                    token=AUTH_TOKEN,
                )
                final_metrics_thread.join(timeout=2)
            service._server.server_close()

        self.assertEqual(status, 200)
        self.assertEqual(result, {"status": 200, "payload": {"run_id": "run_inflight_metrics"}})
        self.assertIn("skill2workflow_service_inflight_requests 0", final_metrics)
        self.assertFalse(request_thread.is_alive())
        self.assertFalse(request_server_thread.is_alive())
        self.assertFalse(metrics_thread.is_alive())
        self.assertFalse(final_metrics_thread.is_alive())

    def test_metrics_remain_authenticated_and_available_while_service_is_not_ready(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            service = RuntimeService(_service_config(root))
            host, port = service.server_address
            thread = threading.Thread(target=service._server.handle_request, daemon=True)
            thread.start()

            status, _, metrics = _get_raw(
                f"http://{host}:{port}/metrics", token=AUTH_TOKEN
            )
            thread.join(timeout=2)
            service._server.server_close()

        self.assertEqual(status, 200)
        self.assertIn("skill2workflow_service_ready 0", metrics)
        self.assertIn("skill2workflow_scheduler_lease_owned 0", metrics)
        self.assertFalse(thread.is_alive())

    def test_metrics_rejects_request_body_before_rendering(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            service = RuntimeService(_service_config(root))
            host, port = service.server_address
            thread = threading.Thread(target=service._server.handle_request, daemon=True)
            thread.start()

            with patch.object(
                service.telemetry,
                "render",
                wraps=service.telemetry.render,
            ) as render:
                status, payload = _get_raw_get(
                    f"http://{host}:{port}/metrics",
                    token=AUTH_TOKEN,
                    body=b"{}",
                )
            thread.join(timeout=2)
            service._server.server_close()

        self.assertEqual(status, 400)
        self.assertEqual(payload, {"error": "metrics request must not include a body"})
        render.assert_not_called()
        self.assertFalse(thread.is_alive())

    def test_unexpected_scheduler_failure_releases_lease_for_standby(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            scheduler = ServiceScheduleLoop(state_dir)

            def fail_dispatch(*_args, **_kwargs):
                raise RuntimeError("unexpected scheduler failure")

            scheduler.dispatcher.dispatch_due = fail_dispatch
            scheduler.start()
            replacement = RecurringScheduleDispatcher(
                state_dir,
                owner_id="replacement-owner",
                lease_seconds=10,
            )
            acquired = False
            try:
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    if scheduler._last_error:
                        acquired = replacement.try_acquire(now_epoch=time.time())
                        if acquired:
                            break
                    time.sleep(0.02)
            finally:
                scheduler.stop()
                if acquired:
                    replacement.release()

        self.assertEqual(scheduler._last_error, "RuntimeError")
        self.assertTrue(acquired)
        self.assertFalse(scheduler.is_ready())

    def test_heartbeat_storage_failure_is_fail_closed_without_killing_threads(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            scheduler = ServiceScheduleLoop(state_dir)
            scheduler.dispatcher.lease_seconds = 0.3
            scheduler.start()

            def fail_renew(*_args, **_kwargs):
                raise sqlite3.OperationalError("simulated heartbeat failure")

            scheduler.dispatcher.renew = fail_renew
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline and not scheduler._last_error:
                time.sleep(0.02)
            heartbeat_alive = scheduler._heartbeat_thread.is_alive()
            dispatch_alive = scheduler._dispatch_thread.is_alive()
            scheduler.stop()

        self.assertEqual(scheduler._last_error, "OperationalError")
        self.assertTrue(heartbeat_alive)
        self.assertTrue(dispatch_alive)
        self.assertFalse(scheduler.is_ready())

    def test_dispatch_disk_io_failure_is_fail_closed_and_releases_lease(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            scheduler = ServiceScheduleLoop(state_dir)
            replacement = RecurringScheduleDispatcher(
                state_dir, owner_id="replacement-owner", lease_seconds=10
            )

            def fail_dispatch(*_args, **_kwargs):
                raise sqlite3.OperationalError("disk I/O error")

            scheduler.dispatcher.dispatch_due = fail_dispatch
            scheduler.start()
            acquired = False
            try:
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    if scheduler._last_error:
                        acquired = replacement.try_acquire(now_epoch=time.time())
                        if acquired:
                            break
                    time.sleep(0.02)
                ready_after_error = scheduler.is_ready()
            finally:
                scheduler.stop()
                if acquired:
                    replacement.release()

        self.assertEqual(scheduler._last_error, "OperationalError")
        self.assertFalse(ready_after_error)
        self.assertTrue(acquired)

    def test_dispatch_disk_io_failure_keeps_service_live_but_readiness_closed(self):
        with TemporaryDirectory() as tmp:
            service = RuntimeService(_service_config(Path(tmp)))
            ready = threading.Event()

            def fail_dispatch(*_args, **_kwargs):
                raise sqlite3.OperationalError("private-storage-detail")

            service.scheduler.dispatcher.dispatch_due = fail_dispatch
            thread = threading.Thread(
                target=service.serve,
                kwargs={"ready_callback": lambda _service: ready.set()},
                daemon=True,
            )
            thread.start()
            try:
                self.assertTrue(ready.wait(timeout=2))
                deadline = time.monotonic() + 2
                while not service.scheduler._last_error and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertEqual(service.scheduler._last_error, "OperationalError")
                host, port = service.server_address
                health_status, health = _get_json(f"http://{host}:{port}/healthz")
                ready_status, readiness = _get_json(f"http://{host}:{port}/readyz")
            finally:
                service.begin_shutdown()
                thread.join(timeout=3)

        self.assertEqual(health_status, 200)
        self.assertEqual(health, {"service": "skill2workflow", "status": "ok"})
        self.assertEqual(ready_status, 503)
        self.assertEqual(readiness, {"service": "skill2workflow", "status": "not_ready"})
        self.assertNotIn("private-storage-detail", json.dumps(readiness))
        self.assertFalse(thread.is_alive())

    def test_deadline_sweep_storage_failure_keeps_readiness_closed(self):
        with TemporaryDirectory() as tmp:
            service = RuntimeService(_service_config(Path(tmp)))
            started = threading.Event()
            thread = threading.Thread(
                target=service.serve,
                kwargs={"ready_callback": lambda _service: started.set()},
                daemon=True,
            )
            thread.start()
            try:
                self.assertTrue(started.wait(timeout=2))

                def fail_sweep(*_args, **_kwargs):
                    raise sqlite3.OperationalError("private-run-store-detail")

                service.scheduler.dispatcher.control_plane.expire_workflow_deadlines = fail_sweep
                service.scheduler._next_workflow_deadline_sweep = 0
                deadline = time.monotonic() + 3
                while not service.scheduler._last_error and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertEqual(service.scheduler._last_error, "OperationalError")
                host, port = service.server_address
                status, readiness = _get_json(f"http://{host}:{port}/readyz")
            finally:
                service.begin_shutdown()
                thread.join(timeout=3)

        self.assertEqual(status, 503)
        self.assertEqual(readiness, {"service": "skill2workflow", "status": "not_ready"})
        self.assertNotIn("private-run-store-detail", json.dumps(readiness))
        self.assertFalse(thread.is_alive())

    def test_service_dispatches_recurring_schedule_and_persists_record(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            LocalControlPlane(state_dir, storage="sqlite").publish_workflow(_workflow())
            starts_at = (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
            RecurringScheduleStore(state_dir).add(
                {
                    "schema_version": "skill2workflow-schedule-0.2.0",
                    "schedule": {
                        "id": "schedule_service_tick",
                        "workflow_id": "workflow_service",
                        "version": "0.1.0",
                        "starts_at": starts_at,
                        "interval_seconds": 60,
                        "missed_run_policy": "latest",
                    },
                    "trigger": {"input": {}},
                }
            )
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda service: (
                        holder.update({"service": service}),
                        ready.set(),
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))

            deadline = time.monotonic() + 5
            runs = []
            while time.monotonic() < deadline:
                runs = LocalControlPlane(state_dir, storage="sqlite").list_runs()
                if runs:
                    break
                time.sleep(0.05)
            holder["service"].begin_shutdown()
            thread.join(timeout=3)
            dispatches = RecurringScheduleStore(state_dir).list_dispatches()

        self.assertEqual(len(runs), 1)
        self.assertEqual(dispatches[0]["status"], "completed")
        self.assertEqual(dispatches[0]["run_id"], runs[0]["run_id"])

    def test_only_lease_owner_is_ready_and_standby_takes_over_after_shutdown(self):
        recorded_failures = []
        original_record_failure = ServiceScheduleLoop._record_failure

        def capture_failure(loop, error):
            known = {"database is locked", "database table is locked", "database schema is locked",
                     "disk I/O error", "unable to open database file", "attempt to write a readonly database"}
            message = str(error)
            frames = [(Path(frame.filename).name, frame.name, frame.lineno)
                      for frame in traceback.extract_tb(error.__traceback__)]
            recorded_failures.append((loop, message if message in known else type(error).__name__,
                                      getattr(error, "sqlite_errorname", None), frames))
            return original_record_failure(loop, error)

        patcher = patch.object(ServiceScheduleLoop, "_record_failure", new=capture_failure)
        patcher.start()
        self.addCleanup(patcher.stop)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            first_ready = threading.Event()
            second_ready = threading.Event()
            holders = {}
            first_thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda service: (
                        holders.update({"first": service}),
                        first_ready.set(),
                    ),
                },
                daemon=True,
            )
            first_thread.start()
            self.assertTrue(first_ready.wait(timeout=2))
            second_thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda service: (
                        holders.update({"second": service}),
                        second_ready.set(),
                    ),
                },
                daemon=True,
            )
            second_thread.start()
            self.assertTrue(second_ready.wait(timeout=2))

            ownership_deadline = time.monotonic() + max(
                holders["first"].scheduler.dispatcher.lease_seconds,
                holders["second"].scheduler.dispatcher.lease_seconds,
            ) + 3
            first_status = second_status = 503
            while time.monotonic() < ownership_deadline:
                first_status, _ = holders["first"].readiness()
                second_status, _ = holders["second"].readiness()
                if sorted((first_status, second_status)) == [200, 503]:
                    break
                time.sleep(0.05)
            if first_status == 200 and second_status == 503:
                active = holders["first"]
                active_thread = first_thread
                standby = holders["second"]
                standby_thread = second_thread
            elif first_status == 503 and second_status == 200:
                active = holders["second"]
                active_thread = second_thread
                standby = holders["first"]
                standby_thread = first_thread
            else:
                holders["first"].begin_shutdown()
                holders["second"].begin_shutdown()
                first_thread.join(timeout=3)
                second_thread.join(timeout=3)
                self.fail(
                    "exactly one service must own the scheduler lease before takeover"
                )
            active.begin_shutdown()
            active_thread.join(timeout=3)
            deadline = (
                time.monotonic()
                + standby.scheduler.dispatcher.lease_seconds
                + 3
            )
            takeover_status = 503
            while time.monotonic() < deadline:
                takeover_status, _ = standby.readiness()
                if takeover_status == 200:
                    break
                time.sleep(0.05)
            takeover_diagnostics = {
                "service_status": standby.status,
                "scheduler_error_type": standby.scheduler._last_error,
                "recorded_failures": [
                    ("standby" if loop is standby.scheduler else "active", message, code, frames)
                    for loop, message, code, frames in recorded_failures
                ],
                "heartbeat_alive": standby.scheduler._heartbeat_thread.is_alive(),
                "dispatch_alive": standby.scheduler._dispatch_thread.is_alive(),
                "recovery_complete": standby.scheduler._recovery_complete.is_set(),
                "active_thread_alive": active_thread.is_alive(),
            }
            standby.begin_shutdown()
            standby_thread.join(timeout=3)

        self.assertEqual(sorted((first_status, second_status)), [200, 503])
        self.assertEqual(takeover_status, 200, repr(takeover_diagnostics))
        self.assertFalse(first_thread.is_alive())
        self.assertFalse(second_thread.is_alive())

    def test_ready_callback_failure_still_closes_listener(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            service = RuntimeService(
                _service_config(root)
            )
            host, port = service.server_address

            with self.assertRaisesRegex(RuntimeError, "callback failed"):
                service.serve(
                    ready_callback=lambda _service: (_ for _ in ()).throw(
                        RuntimeError("callback failed")
                    )
                )

            replacement = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                replacement.bind((host, port))
            finally:
                replacement.close()

        self.assertEqual(service.status, "stopped")

    def test_scheduler_start_failure_closes_listener_and_marks_stopped(self):
        with TemporaryDirectory() as tmp:
            service = RuntimeService(_service_config(Path(tmp)))
            host, port = service.server_address

            with patch.object(
                service.scheduler,
                "start",
                side_effect=RuntimeError("scheduler startup failed"),
            ), self.assertRaisesRegex(RuntimeError, "scheduler startup failed"):
                service.serve()

            replacement = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                replacement.bind((host, port))
            finally:
                replacement.close()

        self.assertEqual(service.status, "stopped")

    def test_scheduler_cleanup_failure_does_not_mask_startup_failure(self):
        with TemporaryDirectory() as tmp:
            service = RuntimeService(_service_config(Path(tmp)))

            with patch.object(
                service.scheduler,
                "start",
                side_effect=RuntimeError("scheduler startup failed"),
            ), patch.object(
                service.scheduler,
                "stop",
                side_effect=RuntimeError("scheduler shutdown failed"),
            ), self.assertRaisesRegex(RuntimeError, "scheduler startup failed"):
                service.serve()

        self.assertEqual(service.status, "stopped")

    def test_scheduler_stop_failure_still_closes_listener_and_marks_stopped(self):
        with TemporaryDirectory() as tmp:
            service = RuntimeService(_service_config(Path(tmp)))
            host, port = service.server_address

            with patch.object(service.scheduler, "start"), patch.object(
                service.scheduler,
                "stop",
                side_effect=RuntimeError("scheduler shutdown failed"),
            ), self.assertRaisesRegex(RuntimeError, "scheduler shutdown failed"):
                service.serve(
                    ready_callback=lambda running: running.begin_shutdown(),
                )

            replacement = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                replacement.bind((host, port))
            finally:
                replacement.close()

        self.assertEqual(service.status, "stopped")

    def test_service_exposes_health_readiness_and_graceful_draining(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            ready = threading.Event()
            address = {}
            service_holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": _service_config(root, state_dir=state_dir),
                    "ready_callback": lambda service: (
                        service_holder.update({"service": service}),
                        address.update({"value": service.server_address}),
                        ready.set(),
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = address["value"]

            health_status, health = _get_json(f"http://{host}:{port}/healthz")
            ready_status, readiness = _get_json(f"http://{host}:{port}/readyz")
            service_holder["service"].begin_shutdown()
            thread.join(timeout=3)

        self.assertEqual(health_status, 200)
        self.assertEqual(health, {"service": "skill2workflow", "status": "ok"})
        self.assertEqual(ready_status, 200)
        self.assertEqual(readiness["status"], "ready")
        self.assertEqual(readiness["storage"], "sqlite")
        self.assertFalse(thread.is_alive())
        self.assertEqual(service_holder["service"].status, "stopped")

    def test_sqlite_workflow_and_run_state_continue_after_service_restart(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow())
            first = _run_service_and_trigger(root, state_dir, "continuity-1")
            second = _run_service_and_trigger(root, state_dir, "continuity-2")
            reloaded = LocalControlPlane(state_dir, storage="sqlite")

            run_ids = {run["run_id"] for run in reloaded.list_runs()}
            audit_run_ids = {
                event.get("run_id")
                for event in reloaded.list_audit_events()
                if event.get("run_id")
            }

        self.assertNotEqual(first["run_id"], second["run_id"])
        self.assertEqual(run_ids, {first["run_id"], second["run_id"]})
        self.assertTrue(run_ids.issubset(audit_run_ids))

    def test_authenticated_webhook_idempotency_replays_conflicts_and_does_not_duplicate_runs(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow())
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda service: (
                        holder.update({"service": service}),
                        ready.set(),
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            url = f"http://{host}:{port}/webhooks/workflow_service/0.1.0"
            request_body = {
                "source": "partner",
                "idempotency_key": "partner-event-001",
                "input": {"customer_id": "private-customer-001"},
            }
            first_status, first = _post_json(url, request_body, token=AUTH_TOKEN)
            replay_status, replay = _post_json(
                url,
                {**request_body, "trigger_id": "trigger-retry"},
                token=AUTH_TOKEN,
            )
            conflict_status, conflict = _post_json(
                url,
                {**request_body, "input": {"customer_id": "private-customer-002"}},
                token=AUTH_TOKEN,
            )
            holder["service"].begin_shutdown()
            thread.join(timeout=3)
            reloaded = LocalControlPlane(state_dir, storage="sqlite")
            runs = reloaded.list_runs()
            audit = reloaded.list_audit_events()
            with closing(sqlite3.connect(state_dir / "control.sqlite3")) as connection:
                ledger = connection.execute(
                    "select status, response_json from trigger_idempotency"
                ).fetchall()

        self.assertEqual(first_status, 200)
        self.assertEqual(replay_status, 200)
        self.assertEqual(replay, first)
        self.assertEqual(conflict_status, 409)
        self.assertEqual(
            conflict,
            {"error": "idempotency key conflicts with an existing request"},
        )
        self.assertEqual(len(runs), 1)
        self.assertEqual(
            [event["type"] for event in audit if event.get("type") == "run_started"],
            ["run_started"],
        )
        self.assertEqual(ledger[0][0], "completed")
        self.assertNotIn("private-customer-001", json.dumps(ledger))
        self.assertNotIn("private-customer-002", json.dumps(ledger))

    def test_service_trigger_client_round_trip_replays_and_rejects_key_conflict(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow())
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda service: (
                        holder.update({"service": service}),
                        ready.set(),
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            service_url = f"http://{host}:{port}"
            try:
                first = post_workflow_trigger(
                    service_url,
                    config.auth_token_file,
                    "workflow_service",
                    "0.1.0",
                    idempotency_key="client-event-001",
                    trigger_input={"customer_id": "private-customer-001"},
                )
                replay = post_workflow_trigger(
                    service_url,
                    config.auth_token_file,
                    "workflow_service",
                    "0.1.0",
                    idempotency_key="client-event-001",
                    trigger_input={"customer_id": "private-customer-001"},
                )
                with self.assertRaises(ServiceActionError) as raised:
                    post_workflow_trigger(
                        service_url,
                        config.auth_token_file,
                        "workflow_service",
                        "0.1.0",
                        idempotency_key="client-event-001",
                        trigger_input={"customer_id": "private-customer-002"},
                    )
            finally:
                holder["service"].begin_shutdown()
                thread.join(timeout=3)
            runs = LocalControlPlane(state_dir, storage="sqlite").list_runs()

        self.assertEqual(first, replay)
        self.assertEqual(raised.exception.status_code, 409)
        self.assertEqual(len(runs), 1)
        self.assertFalse(thread.is_alive())

    def test_remote_workflow_publication_is_authenticated_immutable_and_redacted(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda service: (
                        holder.update({"service": service}),
                        ready.set(),
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            url = f"http://{host}:{port}/api/v1/workflow-releases"
            workflow = _workflow()
            try:
                denied_status, denied = _post_json(
                    url,
                    {"workflow": workflow},
                )
                malformed_status, malformed = _post_json(
                    url,
                    {"workflow": []},
                    token=AUTH_TOKEN,
                )
                published = post_workflow_release(
                    f"http://{host}:{port}",
                    config.auth_token_file,
                    workflow,
                )
                replay = post_workflow_release(
                    f"http://{host}:{port}",
                    config.auth_token_file,
                    workflow,
                )
                changed = json.loads(json.dumps(workflow))
                changed["description"] = "changed after publication"
                with self.assertRaises(ServiceActionError) as raised:
                    post_workflow_release(
                        f"http://{host}:{port}",
                        config.auth_token_file,
                        changed,
                    )
            finally:
                holder["service"].begin_shutdown()
                thread.join(timeout=3)
            records = LocalControlPlane(state_dir, storage="sqlite").list_workflows()

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(malformed_status, 400)
        self.assertEqual(malformed, {"error": "workflow publication rejected"})
        self.assertEqual(published, replay)
        self.assertEqual(
            set(published),
            {"schema_version", "workflow_id", "version", "status", "checksum"},
        )
        self.assertEqual(published["status"], "published")
        self.assertEqual(len(published["checksum"]), 64)
        self.assertNotIn("artifact", published)
        self.assertEqual(raised.exception.status_code, 409)
        self.assertEqual(len(records), 1)
        self.assertFalse(thread.is_alive())

    def test_remote_workflow_promotion_is_authenticated_cas_and_redacted(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda service: (
                        holder.update({"service": service}),
                        ready.set(),
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            base_url = f"http://{host}:{port}"
            url = f"{base_url}/api/v1/workflow-promotions"
            workflow_v1 = _workflow()
            workflow_v2 = json.loads(json.dumps(workflow_v1))
            workflow_v2["workflow"]["version"] = "0.2.0"
            try:
                denied_status, denied = _post_json(
                    url,
                    {
                        "workflow_id": "workflow_service",
                        "version": "0.1.0",
                        "alias": "production",
                        "expected_current_version": "",
                    },
                )
                malformed_status, malformed = _post_json(
                    url,
                    {"workflow_id": "workflow_service"},
                    token=AUTH_TOKEN,
                )
                post_workflow_release(base_url, config.auth_token_file, workflow_v1)
                post_workflow_release(base_url, config.auth_token_file, workflow_v2)
                first = post_workflow_promotion(
                    base_url,
                    config.auth_token_file,
                    "workflow_service",
                    "0.1.0",
                )
                second = post_workflow_promotion(
                    base_url,
                    config.auth_token_file,
                    "workflow_service",
                    "0.2.0",
                    expected_current_version="0.1.0",
                )
                replay = post_workflow_promotion(
                    base_url,
                    config.auth_token_file,
                    "workflow_service",
                    "0.2.0",
                    expected_current_version="0.2.0",
                )
                with self.assertRaises(ServiceActionError) as raised:
                    post_workflow_promotion(
                        base_url,
                        config.auth_token_file,
                        "workflow_service",
                        "0.1.0",
                        expected_current_version="0.1.0",
                    )
            finally:
                holder["service"].begin_shutdown()
                thread.join(timeout=3)
            records = LocalControlPlane(state_dir, storage="sqlite").list_workflows()
            audit = LocalControlPlane(state_dir, storage="sqlite").list_audit_events()

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(malformed_status, 400)
        self.assertEqual(malformed, {"error": "workflow promotion rejected"})
        self.assertEqual(first["status"], "promoted")
        self.assertEqual(second, replay)
        self.assertEqual(
            set(second),
            {"schema_version", "workflow_id", "version", "alias", "status", "checksum"},
        )
        self.assertNotIn("artifact", second)
        self.assertEqual(raised.exception.status_code, 409)
        promoted = {
            record["version"]: record
            for record in records
            if record.get("workflow_id") == "workflow_service"
        }
        self.assertNotIn("aliases", promoted["0.1.0"])
        self.assertEqual(promoted["0.2.0"]["aliases"], ["production"])
        self.assertEqual(
            sum(event.get("type") == "workflow_promoted" for event in audit),
            2,
        )
        self.assertFalse(thread.is_alive())

    def test_remote_workflow_diff_is_authenticated_value_free_and_read_only(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            control = LocalControlPlane(state_dir, storage="sqlite")
            first = _workflow()
            second = json.loads(json.dumps(first))
            second["workflow"]["version"] = "0.2.0"
            second["nodes"][0]["title"] = "Private customer review title"
            control.publish_workflow(first)
            control.publish_workflow(second)
            audit_count = len(control.list_audit_events())
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda service: (
                        holder.update({"service": service}),
                        ready.set(),
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            base_url = f"http://{host}:{port}"
            url = f"{base_url}/api/v1/workflow-diffs/workflow_service/0.1.0/0.2.0"
            try:
                denied_status, denied = _get_json(url)
                malformed_status, malformed = _get_raw_get(
                    url,
                    token=AUTH_TOKEN,
                    body=b"{}",
                )
                diff = fetch_workflow_diff(
                    base_url,
                    config.auth_token_file,
                    "workflow_service",
                    "0.1.0",
                    "0.2.0",
                )
            finally:
                holder["service"].begin_shutdown()
                thread.join(timeout=3)
            audit_after = len(LocalControlPlane(state_dir, storage="sqlite").list_audit_events())

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(malformed_status, 400)
        self.assertEqual(malformed, {"error": "workflow diff request must not include a body"})
        self.assertEqual(diff["schema_version"], "skill2workflow-workflow-diff-0.1.0")
        self.assertTrue(diff["changed"])
        self.assertEqual(diff["changes"]["nodes"]["changed"], ["start"])
        serialized = json.dumps(diff, ensure_ascii=False)
        self.assertNotIn("Private customer review title", serialized)
        self.assertNotIn("artifact", serialized)
        self.assertEqual(audit_after, audit_count)
        self.assertFalse(thread.is_alive())

    def test_remote_workflow_explanation_is_authenticated_bounded_and_value_free(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            control = LocalControlPlane(state_dir, storage="sqlite")
            workflow = _workflow()
            workflow["workflow"]["name"] = "private workflow name"
            workflow["nodes"][0]["title"] = "private title"
            control.publish_workflow(workflow)
            audit_count = len(control.list_audit_events())
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda service: (
                        holder.update({"service": service}),
                        ready.set(),
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            base_url = f"http://{host}:{port}"
            url = f"{base_url}/api/v1/workflow-explanations/workflow_service/0.1.0"
            try:
                denied_status, denied = _get_json(url)
                malformed_status, malformed = _get_raw_get(
                    url,
                    token=AUTH_TOKEN,
                    body=b"{}",
                )
                explanation = fetch_workflow_explanation(
                    base_url,
                    config.auth_token_file,
                    "workflow_service",
                    "0.1.0",
                )
            finally:
                holder["service"].begin_shutdown()
                thread.join(timeout=3)
            audit_after = len(LocalControlPlane(state_dir, storage="sqlite").list_audit_events())

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(malformed_status, 400)
        self.assertEqual(
            malformed,
            {"error": "workflow explanation request must not include a body"},
        )
        self.assertEqual(
            explanation["schema_version"],
            "skill2workflow-workflow-explanation-0.1.0",
        )
        self.assertEqual(explanation["workflow"]["status"], "published")
        serialized = json.dumps(explanation, ensure_ascii=False)
        self.assertNotIn("private workflow name", serialized)
        self.assertNotIn("private title", serialized)
        self.assertNotIn("artifact", serialized)
        self.assertEqual(audit_after, audit_count)
        self.assertFalse(thread.is_alive())

    def test_remote_workflow_preflight_is_authenticated_read_only_and_value_free(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            control = LocalControlPlane(state_dir, storage="sqlite")
            workflow = _workflow()
            workflow["nodes"][0]["on_success"] = "call_api"
            workflow["nodes"][1] = {
                "id": "call_api",
                "type": "tool_call",
                "title": "Private call",
                "action": {"kind": "tool_call", "instruction": "private"},
                "on_success": "end",
                "connector": {
                "id": "http",
                "kind": "http",
                "request": {
                    "url": "http://127.0.0.1/private",
                    "input_mapping": [
                        {"from": "/input/customer_id", "to": "/body/customer_id", "required": True}
                    ],
                },
                "credentials": [{"target": "header", "name": "Authorization", "handle": "secret_handle"}],
            }
            }
            workflow["nodes"].append({"id": "end", "type": "end", "title": "End"})
            workflow["edges"] = [
                {"id": "edge_start_call", "from": "start", "to": "call_api", "label": "next"},
                {"id": "edge_call_end", "from": "call_api", "to": "end", "label": "next"},
            ]
            control.publish_workflow(workflow)
            audit_count = len(control.list_audit_events())
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda service: (holder.update({"service": service}), ready.set()),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            base_url = f"http://{host}:{port}"
            url = f"{base_url}/api/v1/workflow-preflights/workflow_service/0.1.0"
            try:
                denied_status, denied = _post_json(url, {"input": {"customer_id": "private"}})
                malformed_status, malformed = _post_json(url, {"input": "not-object"}, token=AUTH_TOKEN)
                nonfinite_status, nonfinite = _post_json(url, {"input": {"private-canary": float('nan')}}, token=AUTH_TOKEN)
                numeric_input = b'{"input":{"payload":[' + b','.join([b'1e5'] * 125000) + b']}}'
                request = urllib.request.Request(url, data=numeric_input, method='POST',
                                  headers={'Authorization': 'Bearer ' + AUTH_TOKEN, 'Content-Type': 'application/json'})
                try:
                    with urllib.request.urlopen(request, timeout=5) as response:
                        oversized_status = response.status
                        oversized = json.loads(response.read())
                except urllib.error.HTTPError as error:
                    with error:
                        oversized_status = error.code
                        oversized = json.loads(error.read())
                report = fetch_workflow_preflight(
                    base_url,
                    config.auth_token_file,
                    "workflow_service",
                    "0.1.0",
                    input_value={"customer_id": "private"},
                    input_present=True,
                )
            finally:
                holder["service"].begin_shutdown()
                thread.join(timeout=3)
            audit_after = len(LocalControlPlane(state_dir, storage="sqlite").list_audit_events())

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(malformed_status, 400)
        self.assertEqual(malformed, {"error": "workflow preflight request rejected"})
        self.assertEqual(oversized_status, 400)
        self.assertEqual(oversized, {"error": "workflow preflight request rejected"})
        self.assertEqual(nonfinite_status, 400)
        self.assertEqual(nonfinite, {"error": "workflow preflight request rejected"})
        self.assertTrue(report["ready"])
        self.assertEqual(report["nodes"][1]["connector"]["credential_handle_count"], 1)
        self.assertFalse(report["safety"]["connector_calls"])
        self.assertNotIn("private", json.dumps(report, ensure_ascii=False))
        self.assertEqual(audit_after, audit_count)
        self.assertFalse(thread.is_alive())

    def test_remote_workflow_release_preflight_validates_unpublished_document_without_writing(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            control = LocalControlPlane(state_dir, storage="sqlite")
            workflow = _workflow()
            workflow["workflow"]["id"] = "workflow_unpublished"
            workflow["nodes"][0]["title"] = "private staged title"
            audit_count = len(control.list_audit_events())
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda service: (holder.update({"service": service}), ready.set()),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            base_url = f"http://{host}:{port}"
            url = f"{base_url}/api/v1/workflow-release-preflights"
            try:
                denied_status, denied = _post_json(url, {"workflow": workflow})
                malformed_status, malformed = _post_json(url, {"workflow": []}, token=AUTH_TOKEN)
                report = post_workflow_release_preflight(
                    base_url,
                    config.auth_token_file,
                    workflow,
                )
            finally:
                holder["service"].begin_shutdown()
                thread.join(timeout=3)
            audit_after = len(LocalControlPlane(state_dir, storage="sqlite").list_audit_events())
            records = LocalControlPlane(state_dir, storage="sqlite").list_workflows()

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(malformed_status, 400)
        self.assertEqual(malformed, {"error": "workflow release preflight rejected"})
        self.assertEqual(report["workflow"], {"id": "workflow_unpublished", "version": "0.1.0"})
        self.assertTrue(report["document_valid"])
        self.assertTrue(report["empty_trigger_ready"])
        self.assertNotIn("private", json.dumps(report, ensure_ascii=False))
        self.assertEqual(records, [])
        self.assertEqual(audit_after, audit_count)
        self.assertFalse(thread.is_alive())

    def test_remote_workflow_release_target_review_is_authenticated_read_only_and_race_advisory(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            control = LocalControlPlane(state_dir, storage="sqlite")
            candidate = _workflow()
            candidate["workflow"]["id"] = "workflow_target_review"
            candidate["nodes"][0]["title"] = "private staged title"
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda service: (
                        holder.update({"service": service}), ready.set()
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            base_url = f"http://{host}:{port}"
            url = f"{base_url}/api/v1/workflow-release-target-reviews"
            try:
                denied_status, denied = _post_json(url, {"workflow": candidate})
                malformed_status, malformed = _post_json(
                    url, {"workflow": []}, token=AUTH_TOKEN
                )
                new = post_workflow_release_target_review(
                    base_url, config.auth_token_file, candidate
                )
                audit_before_publish = len(control.list_audit_events())
                control.publish_workflow(candidate)
                audit_after_publish = len(control.list_audit_events())
                idempotent = post_workflow_release_target_review(
                    base_url, config.auth_token_file, candidate
                )
                conflict_candidate = copy.deepcopy(candidate)
                conflict_candidate["nodes"][0]["title"] = "different private title"
                conflict = post_workflow_release_target_review(
                    base_url, config.auth_token_file, conflict_candidate
                )
                audit_after_reviews = len(control.list_audit_events())
            finally:
                holder["service"].begin_shutdown()
                thread.join(timeout=3)
            records = LocalControlPlane(state_dir, storage="sqlite").list_workflows()

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(malformed_status, 400)
        self.assertEqual(malformed, {"error": "workflow release target review rejected"})
        self.assertEqual(new["target"], {"state": "new", "published_checksum": None})
        self.assertTrue(new["publication_ready"])
        self.assertEqual(idempotent["target"]["state"], "idempotent")
        self.assertTrue(idempotent["publication_ready"])
        self.assertEqual(
            idempotent["candidate_checksum"], idempotent["target"]["published_checksum"]
        )
        self.assertEqual(conflict["target"]["state"], "conflict")
        self.assertFalse(conflict["publication_ready"])
        self.assertNotEqual(
            conflict["candidate_checksum"], conflict["target"]["published_checksum"]
        )
        self.assertTrue(new["empty_trigger_ready"])
        self.assertNotIn("private", json.dumps([new, idempotent, conflict], ensure_ascii=False))
        self.assertEqual(audit_after_publish, audit_before_publish + 1)
        self.assertEqual(audit_after_reviews, audit_after_publish)
        self.assertEqual(len(records), 1)
        self.assertFalse(thread.is_alive())

    def test_remote_workflow_deprecation_is_authenticated_idempotent_and_redacted(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            control = LocalControlPlane(state_dir, storage="sqlite")
            workflow = _workflow()
            control.publish_workflow(workflow)
            control.promote_workflow("workflow_service", "0.1.0")
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda service: (
                        holder.update({"service": service}),
                        ready.set(),
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            base_url = f"http://{host}:{port}"
            url = f"{base_url}/api/v1/workflow-deprecations"
            try:
                denied_status, denied = _post_json(
                    url,
                    {"workflow_id": "workflow_service", "version": "0.1.0"},
                )
                malformed_status, malformed = _post_json(
                    url,
                    {"workflow_id": "workflow_service"},
                    token=AUTH_TOKEN,
                )
                first = post_workflow_deprecation(
                    base_url,
                    config.auth_token_file,
                    "workflow_service",
                    "0.1.0",
                )
                replay = post_workflow_deprecation(
                    base_url,
                    config.auth_token_file,
                    "workflow_service",
                    "0.1.0",
                )
            finally:
                holder["service"].begin_shutdown()
                thread.join(timeout=3)
            records = LocalControlPlane(state_dir, storage="sqlite").list_workflows()
            audit = LocalControlPlane(state_dir, storage="sqlite").list_audit_events()
            artifact_preserved = (state_dir / records[0]["artifact"]).is_file()

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(malformed_status, 400)
        self.assertEqual(malformed, {"error": "workflow deprecation rejected"})
        self.assertEqual(first, replay)
        self.assertEqual(
            set(first),
            {"schema_version", "workflow_id", "version", "status", "checksum"},
        )
        self.assertEqual(first["status"], "deprecated")
        self.assertNotIn("deprecated_at", first)
        self.assertNotIn("artifact", first)
        record = next(item for item in records if item.get("version") == "0.1.0")
        self.assertEqual(record["status"], "deprecated")
        self.assertNotIn("aliases", record)
        self.assertTrue(artifact_preserved)
        self.assertEqual(
            sum(event.get("type") == "workflow_deprecated" for event in audit),
            1,
        )
        self.assertFalse(thread.is_alive())

    def test_remote_workflow_deprecation_rejects_stale_compare_and_swap(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            control = LocalControlPlane(state_dir, storage="sqlite")
            published = control.publish_workflow(_workflow())
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda service: (
                        holder.update({"service": service}),
                        ready.set(),
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            base_url = f"http://{host}:{port}"
            try:
                control.promote_workflow("workflow_service", "0.1.0")
                with self.assertRaisesRegex(ServiceActionError, "workflow deprecation rejected") as raised:
                    post_workflow_deprecation(
                        base_url,
                        config.auth_token_file,
                        "workflow_service",
                        "0.1.0",
                        expected_checksum=published["checksum"],
                        expected_aliases=[],
                    )
            finally:
                holder["service"].begin_shutdown()
                thread.join(timeout=3)

            self.assertEqual(raised.exception.status_code, 409)
            record = next(
                item
                for item in LocalControlPlane(state_dir, storage="sqlite").list_workflows()
                if item.get("version") == "0.1.0"
            )
            self.assertEqual(record["status"], "published")
            self.assertEqual(record["aliases"], ["production"])
            self.assertFalse(thread.is_alive())

    def test_remote_workflow_inventory_is_authenticated_bounded_and_read_only(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            control = LocalControlPlane(state_dir, storage="sqlite")
            first = _workflow()
            second = json.loads(json.dumps(first))
            second["workflow"]["version"] = "0.2.0"
            control.publish_workflow(first)
            control.publish_workflow(second)
            control.promote_workflow("workflow_service", "0.1.0")
            control.deprecate_workflow("workflow_service", "0.1.0")
            audit_count = len(control.list_audit_events())
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda service: (
                        holder.update({"service": service}),
                        ready.set(),
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            base_url = f"http://{host}:{port}"
            url = f"{base_url}/api/v1/workflows"
            try:
                denied_status, denied = _get_json(url)
                malformed_status, malformed = _get_raw_get(
                    url,
                    token=AUTH_TOKEN,
                    body=b"{}",
                )
                inventory = fetch_workflow_inventory(
                    base_url,
                    config.auth_token_file,
                )
            finally:
                holder["service"].begin_shutdown()
                thread.join(timeout=3)
            audit_after = len(LocalControlPlane(state_dir, storage="sqlite").list_audit_events())

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(malformed_status, 400)
        self.assertEqual(malformed, {"error": "workflow inventory request must not include a body"})
        self.assertEqual(
            set(inventory),
            {"schema_version", "summary", "versions", "window"},
        )
        self.assertEqual(inventory["summary"]["total"], 2)
        self.assertEqual(
            inventory["summary"]["status_counts"],
            {"published": 1, "deprecated": 1, "other": 0},
        )
        self.assertEqual(inventory["window"]["returned"], 2)
        self.assertEqual(
            {version["version"] for version in inventory["versions"]},
            {"0.1.0", "0.2.0"},
        )
        deprecated = next(version for version in inventory["versions"] if version["version"] == "0.1.0")
        self.assertEqual(deprecated["status"], "deprecated")
        self.assertEqual(deprecated["aliases"], [])
        for version in inventory["versions"]:
            self.assertNotIn("artifact", version)
            self.assertNotIn("name", version)
        self.assertEqual(audit_after, audit_count)
        self.assertFalse(thread.is_alive())

    def test_business_routes_require_rotatable_bearer_auth_and_write_compact_audit(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow())
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda service: (
                        holder.update({"service": service}),
                        ready.set(),
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            url = f"http://{host}:{port}/webhooks/workflow_service/0.1.0"

            missing_status, _ = _post_json(url, {})
            invalid_status, _ = _post_json(url, {}, token="wrong-token-value-that-is-long-enough")
            accepted_status, accepted = _post_json(url, {}, token=AUTH_TOKEN)
            rotated_token = "rotated-loop42-bearer-token-0123456789abcdef"
            rotate_service_token(
                config.auth_token_file,
                token_factory=lambda: rotated_token,
            )
            old_status, _ = _post_json(url, {}, token=AUTH_TOKEN)
            new_status, _ = _post_json(
                url,
                {"idempotency_key": "after-rotation"},
                token=rotated_token,
            )
            config.credential_dir.rmdir()
            credential_provider_status, _ = _post_json(
                url,
                {"idempotency_key": "credential-provider-unavailable"},
                token=rotated_token,
            )
            config.credential_dir.mkdir()
            config.auth_token_file.unlink()
            unavailable_status, unavailable = _get_json(f"http://{host}:{port}/readyz")
            unavailable_business_status, _ = _post_json(url, {}, token=rotated_token)
            holder["service"].begin_shutdown()
            thread.join(timeout=3)

            audit = LocalControlPlane(state_dir, storage="sqlite").list_audit_events()

        self.assertEqual((missing_status, invalid_status), (401, 401))
        self.assertEqual(accepted_status, 200)
        self.assertEqual(accepted["run_status"], "completed")
        self.assertEqual((old_status, new_status), (401, 200))
        self.assertEqual(credential_provider_status, 503)
        self.assertEqual(unavailable_status, 503)
        self.assertEqual(unavailable_business_status, 503)
        self.assertEqual(unavailable["status"], "not_ready")
        ingress_events = [event for event in audit if str(event.get("type", "")).startswith("ingress_")]
        self.assertEqual(
            [event["type"] for event in ingress_events],
            [
                "ingress_authentication_denied",
                "ingress_authentication_denied",
                "ingress_authenticated",
                "ingress_authentication_denied",
                "ingress_authenticated",
            ],
        )
        serialized = json.dumps(ingress_events)
        self.assertNotIn(AUTH_TOKEN, serialized)
        self.assertNotIn(rotated_token, serialized)
        self.assertNotIn("wrong-token", serialized)

    def test_runtime_rejects_weak_or_overexposed_auth_token_file(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _service_config(root)
            config.auth_token_file.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "group or others"):
                RuntimeService(config)

            config.auth_token_file.write_text("short", encoding="utf-8")
            config.auth_token_file.chmod(0o600)
            with self.assertRaisesRegex(ValueError, "at least 32"):
                RuntimeService(config)

    def test_runtime_rejects_symlink_token_and_non_private_runtime_directories(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _service_config(root)
            outside_token = root / "outside.token"
            outside_token.write_text(AUTH_TOKEN, encoding="utf-8")
            outside_token.chmod(0o600)
            config.auth_token_file.unlink()
            config.auth_token_file.symlink_to(outside_token)

            with self.assertRaisesRegex(ValueError, "regular non-symlink"):
                RuntimeService(config)

            config.auth_token_file.unlink()
            config.auth_token_file.write_text(AUTH_TOKEN, encoding="utf-8")
            config.auth_token_file.chmod(0o600)
            config.credential_dir.chmod(0o755)
            with self.assertRaisesRegex(ValueError, "credential directory.*group or others"):
                RuntimeService(config)

            config.credential_dir.chmod(0o700)
            config.state_dir.chmod(0o755)
            with self.assertRaisesRegex(ValueError, "state directory.*group or others"):
                RuntimeService(config)

    def test_authenticated_ingress_rejects_oversized_body_before_reading_it(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _service_config(root)
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda service: (
                        holder.update({"service": service}),
                        ready.set(),
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            connection = http.client.HTTPConnection(host, port, timeout=2)
            connection.putrequest("POST", "/webhooks/workflow_service/0.1.0")
            connection.putheader("Authorization", f"Bearer {AUTH_TOKEN}")
            connection.putheader("Content-Type", "application/json")
            connection.putheader("Content-Length", str(1024 * 1024 + 1))
            connection.endheaders()
            response = connection.getresponse()
            payload = json.loads(response.read().decode("utf-8"))
            connection.close()
            transfer_connection = http.client.HTTPConnection(host, port, timeout=2)
            transfer_connection.putrequest("POST", "/webhooks/workflow_service/0.1.0")
            transfer_connection.putheader("Authorization", f"Bearer {AUTH_TOKEN}")
            transfer_connection.putheader("Transfer-Encoding", "chunked")
            transfer_connection.endheaders()
            transfer_response = transfer_connection.getresponse()
            transfer_payload = json.loads(transfer_response.read().decode("utf-8"))
            transfer_connection.close()
            holder["service"].begin_shutdown()
            thread.join(timeout=3)

        self.assertEqual(response.status, 413)
        self.assertEqual(payload, {"error": "request body exceeds 1048576 bytes"})
        self.assertEqual(transfer_response.status, 400)
        self.assertEqual(transfer_payload, {"error": "transfer encoding is not supported"})

    def test_authenticated_resume_endpoint_requires_exact_decision_and_reuses_audit_path(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            config = _service_config(root, state_dir=state_dir)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_approval_workflow())
            waiting = control.run_published_workflow("workflow_service_approval", "0.1.0")
            rejected = control.run_published_workflow("workflow_service_approval", "0.1.0")
            ready = threading.Event()
            holder = {}
            thread = threading.Thread(
                target=serve_runtime_service,
                kwargs={
                    "config": config,
                    "ready_callback": lambda service: (
                        holder.update({"service": service}),
                        ready.set(),
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = holder["service"].server_address
            url = f"http://{host}:{port}/runs/{waiting['run_id']}/resume"
            rejected_url = f"http://{host}:{port}/runs/{rejected['run_id']}/resume"

            denied_status, denied = _post_json(url, {"approved": True})
            extra_status, extra = _post_json(
                url,
                {"approved": True, "reason": "must-not-be-accepted"},
                token=AUTH_TOKEN,
            )
            accepted_status, accepted = _post_json(
                url,
                {"approved": True},
                token=AUTH_TOKEN,
            )
            rejected_status, rejected_payload = _post_json(
                rejected_url,
                {"approved": False},
                token=AUTH_TOKEN,
            )
            repeated_status, repeated = _post_json(
                url,
                {"approved": True},
                token=AUTH_TOKEN,
            )
            holder["service"].begin_shutdown()
            thread.join(timeout=3)
            audit = LocalControlPlane(state_dir, storage="sqlite").list_audit_events()

        self.assertEqual(denied_status, 401)
        self.assertEqual(denied, {"error": "authentication required"})
        self.assertEqual(extra_status, 400)
        self.assertEqual(extra, {"error": "run resume body must contain approved boolean"})
        self.assertEqual(accepted_status, 200)
        self.assertEqual(
            accepted,
            {"run_id": waiting["run_id"], "status": "completed", "approved": True},
        )
        self.assertEqual(rejected_status, 200)
        self.assertEqual(
            rejected_payload,
            {"run_id": rejected["run_id"], "status": "failed", "approved": False},
        )
        self.assertEqual(repeated_status, 409)
        self.assertEqual(repeated, {"error": "run is not waiting"})
        resume_auth_events = [
            event for event in audit if event.get("route") == "run_resume"
        ]
        self.assertEqual(
            [event["type"] for event in resume_auth_events],
            [
                "ingress_authentication_denied",
                "ingress_authenticated",
                "ingress_authenticated",
                "ingress_authenticated",
                "ingress_authenticated",
            ],
        )
        self.assertEqual([event["type"] for event in audit].count("run_resumed"), 2)
        serialized = json.dumps(audit)
        self.assertNotIn("must-not-be-accepted", serialized)

    def test_real_process_smoke_proves_sigterm_and_restart_continuity(self):
        with TemporaryDirectory() as tmp:
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/service_boundary_smoke.py",
                    "--work-dir",
                    str(Path(tmp) / "smoke"),
                ],
                cwd=str(Path(__file__).resolve().parents[1]),
                check=False,
                capture_output=True,
                text=True,
                timeout=15,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        evidence = json.loads(result.stdout)
        self.assertEqual(evidence["status"], "passed")
        self.assertTrue(evidence["checks"]["graceful_sigterm"])
        self.assertTrue(evidence["checks"]["sqlite_restart_continuity"])

    def test_connector_credentials_are_resolved_from_directory_for_each_execution(self):
        receiver = _CredentialReceiver()
        try:
            with TemporaryDirectory() as tmp:
                root = Path(tmp)
                state_dir = root / "state"
                config = _service_config(root, state_dir=state_dir)
                credential_file = config.credential_dir / "demo_api_token"
                credential_file.write_text("first-connector-secret", encoding="utf-8")
                credential_file.chmod(0o600)
                control = LocalControlPlane(state_dir, storage="sqlite")
                control.publish_workflow(_credential_workflow(receiver.url))
                ready = threading.Event()
                holder = {}
                thread = threading.Thread(
                    target=serve_runtime_service,
                    kwargs={
                        "config": config,
                        "ready_callback": lambda service: (
                            holder.update({"service": service}),
                            ready.set(),
                        ),
                    },
                    daemon=True,
                )
                thread.start()
                self.assertTrue(ready.wait(timeout=2))
                host, port = holder["service"].server_address
                url = f"http://{host}:{port}/webhooks/workflow_service_credential/0.1.0"

                first_status, _ = _post_json(url, {}, token=AUTH_TOKEN)
                credential_file.write_text("rotated-connector-secret", encoding="utf-8")
                second_status, _ = _post_json(
                    url,
                    {"idempotency_key": "credential-rotation"},
                    token=AUTH_TOKEN,
                )
                holder["service"].begin_shutdown()
                thread.join(timeout=3)
                persisted = json.dumps(
                    {
                        "runs": LocalControlPlane(state_dir, storage="sqlite").list_runs(),
                        "audit": LocalControlPlane(state_dir, storage="sqlite").list_audit_events(),
                    }
                )
        finally:
            receiver.close()

        self.assertEqual((first_status, second_status), (200, 200))
        self.assertEqual(
            receiver.authorization_headers,
            ["Bearer first-connector-secret", "Bearer rotated-connector-secret"],
        )
        self.assertNotIn("first-connector-secret", persisted)
        self.assertNotIn("rotated-connector-secret", persisted)

    def test_real_process_security_smoke_proves_auth_and_credential_rotation(self):
        with TemporaryDirectory() as tmp:
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/security_boundary_smoke.py",
                    "--work-dir",
                    str(Path(tmp) / "smoke"),
                ],
                cwd=str(Path(__file__).resolve().parents[1]),
                check=False,
                capture_output=True,
                text=True,
                timeout=15,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        evidence = json.loads(result.stdout)
        self.assertEqual(evidence["status"], "passed")
        self.assertTrue(evidence["checks"]["unauthenticated_denied"])
        self.assertTrue(evidence["checks"]["ingress_token_rotation"])
        self.assertTrue(evidence["checks"]["execution_time_credential_rotation"])
        serialized = json.dumps(evidence)
        self.assertNotIn("first-connector-token", serialized)

    def test_real_process_recurring_scheduler_smoke_proves_recovery_and_takeover(self):
        with TemporaryDirectory() as tmp:
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/recurring_scheduler_smoke.py",
                    "--work-dir",
                    str(Path(tmp) / "smoke"),
                ],
                cwd=str(Path(__file__).resolve().parents[1]),
                check=False,
                capture_output=True,
                text=True,
                timeout=25,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        evidence = json.loads(result.stdout)
        self.assertEqual(evidence["status"], "passed")
        self.assertTrue(evidence["checks"]["restart_recovery"])
        self.assertTrue(evidence["checks"]["latest_missed_run_coalesced"])
        self.assertTrue(evidence["checks"]["single_owner_readiness"])
        self.assertTrue(evidence["checks"]["standby_takeover"])
        self.assertTrue(evidence["checks"]["stale_claim_uncertain"])

    def test_real_process_live_control_snapshot_smoke_is_private_and_read_only(self):
        with TemporaryDirectory() as tmp:
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/live_control_snapshot_smoke.py",
                    "--work-dir",
                    str(Path(tmp) / "smoke"),
                ],
                cwd=str(Path(__file__).resolve().parents[1]),
                check=False,
                capture_output=True,
                text=True,
                timeout=15,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        evidence = json.loads(result.stdout)
        self.assertEqual(evidence["status"], "passed")
        self.assertTrue(evidence["checks"]["unauthenticated_denied"])
        self.assertTrue(evidence["checks"]["authenticated_cli_fetch"])
        self.assertTrue(evidence["checks"]["bounded_contract"])
        self.assertTrue(evidence["checks"]["persisted_state_unchanged"])
        self.assertTrue(evidence["checks"]["owner_only_output"])
        self.assertTrue(evidence["checks"]["fixed_observability"])
        self.assertNotIn(AUTH_TOKEN, result.stdout)


def _run_service_and_trigger(root: Path, state_dir: Path, idempotency_key: str):
    ready = threading.Event()
    address = {}
    holder = {}
    thread = threading.Thread(
        target=serve_runtime_service,
        kwargs={
            "config": _service_config(root, state_dir=state_dir),
            "ready_callback": lambda service: (
                holder.update({"service": service}),
                address.update({"value": service.server_address}),
                ready.set(),
            ),
        },
        daemon=True,
    )
    thread.start()
    if not ready.wait(timeout=2):
        raise AssertionError("service did not become ready")
    host, port = address["value"]
    body = json.dumps(
        {"source": "self-hosted-service", "idempotency_key": idempotency_key}
    ).encode("utf-8")
    request = urllib.request.Request(
        f"http://{host}:{port}/webhooks/workflow_service/0.1.0",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    request.add_header("Authorization", f"Bearer {AUTH_TOKEN}")
    with urllib.request.urlopen(request, timeout=2) as response:
        result = json.loads(response.read().decode("utf-8"))
    holder["service"].begin_shutdown()
    thread.join(timeout=3)
    if thread.is_alive():
        raise AssertionError("service did not stop gracefully")
    return result


def _get_json(url: str, token=None):
    request = urllib.request.Request(url)
    if token is not None:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=2) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read().decode("utf-8"))
        finally:
            error.close()


def _recv_http_response(connection):
    """Read one complete Content-Length framed response from a raw socket."""

    response = bytearray()
    expected_body_bytes = None
    while True:
        chunk = connection.recv(4096)
        if not chunk:
            break
        response.extend(chunk)
        header_end = response.find(b"\r\n\r\n")
        if header_end < 0:
            continue
        if expected_body_bytes is None:
            headers = response[:header_end].lower().split(b"\r\n")
            for header in headers:
                if header.startswith(b"content-length:"):
                    expected_body_bytes = int(header.split(b":", 1)[1].strip())
                    break
        if expected_body_bytes is not None:
            body_start = header_end + 4
            if len(response) - body_start >= expected_body_bytes:
                break
    return bytes(response)


def _get_raw_get(url: str, token=None, body=b""):
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=body, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=2) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read().decode("utf-8"))
        finally:
            error.close()


def _post_json(url: str, payload, token=None):
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=2) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read().decode("utf-8"))
        finally:
            error.close()


def _put_json(url: str, payload, token=None):
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="PUT",
    )
    try:
        with urllib.request.urlopen(request, timeout=2) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read().decode("utf-8"))
        finally:
            error.close()


def _patch_json(url: str, payload, token=None):
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="PATCH",
    )
    try:
        with urllib.request.urlopen(request, timeout=2) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read().decode("utf-8"))
        finally:
            error.close()


def _delete_json(url: str, payload, token=None):
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="DELETE",
    )
    try:
        with urllib.request.urlopen(request, timeout=2) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read().decode("utf-8"))
        finally:
            error.close()


def _get_raw(url: str, token=None):
    headers = {}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=2) as response:
            return (
                response.status,
                response.headers.get("Content-Type", ""),
                response.read().decode("utf-8"),
            )
    except urllib.error.HTTPError as error:
        try:
            return (
                error.code,
                error.headers.get("Content-Type", ""),
                error.read().decode("utf-8"),
            )
        finally:
            error.close()


def _service_config(
    root: Path,
    state_dir=None,
    backup_parent_dir=None,
    http_allowed_origins=None,
):
    token_file = root / "ingress.token"
    token_file.write_text(AUTH_TOKEN, encoding="utf-8")
    token_file.chmod(0o600)
    credential_dir = root / "credentials"
    credential_dir.mkdir(exist_ok=True)
    credential_dir.chmod(0o700)
    selected_state_dir = state_dir or root / "state"
    selected_state_dir.mkdir(parents=True, exist_ok=True)
    selected_state_dir.chmod(0o700)
    if backup_parent_dir is not None:
        backup_parent_dir = Path(backup_parent_dir)
        backup_parent_dir.mkdir(parents=True, exist_ok=True)
        backup_parent_dir.chmod(0o700)
    return ServiceConfig(
        "127.0.0.1",
        0,
        selected_state_dir,
        "sqlite",
        token_file,
        credential_dir,
        backup_parent_dir,
        http_allowed_origins,
    )


def _workflow():
    return {
        "schema_version": "0.1.0",
        "workflow": {
            "id": "workflow_service",
            "name": "service continuity",
            "version": "0.1.0",
            "status": "draft",
        },
        "entry": "start",
        "nodes": [
            {"id": "start", "type": "start", "title": "Start", "on_success": "end"},
            {"id": "end", "type": "end", "title": "End"},
        ],
        "edges": [{"id": "edge_start_end", "from": "start", "to": "end", "label": "next"}],
    }


def _approval_workflow():
    workflow = _workflow()
    workflow["workflow"]["id"] = "workflow_service_approval"
    workflow["nodes"] = [
        {"id": "start", "type": "start", "title": "Start", "on_success": "review"},
        {
            "id": "review",
            "type": "human_gate",
            "title": "Review",
            "on_success": "end",
            "on_failure": "failure",
        },
        {"id": "failure", "type": "failure", "title": "Failure"},
        {"id": "end", "type": "end", "title": "End"},
    ]
    workflow["edges"] = [
        {"id": "edge_start_review", "from": "start", "to": "review", "label": "next"},
        {"id": "edge_review_end", "from": "review", "to": "end", "label": "next"},
        {"id": "edge_review_failure", "from": "review", "to": "failure", "label": "failure"},
    ]
    return workflow


def _credential_workflow(url: str):
    return {
        "schema_version": "0.1.0",
        "workflow": {
            "id": "workflow_service_credential",
            "name": "service credential rotation",
            "version": "0.1.0",
            "status": "draft",
        },
        "entry": "start",
        "nodes": [
            {"id": "start", "type": "start", "title": "Start", "on_success": "call"},
            {
                "id": "call",
                "type": "tool_call",
                "title": "Call",
                "connector": {
                    "id": "http",
                    "kind": "http",
                    "request": {"method": "GET", "url": url, "timeout_ms": 1000},
                    "credentials": [
                        {
                            "target": "header",
                            "name": "Authorization",
                            "handle": "demo_api_token",
                            "prefix": "Bearer ",
                        }
                    ],
                },
                "on_success": "end",
                "on_failure": "failure",
            },
            {"id": "failure", "type": "failure", "title": "Failure"},
            {"id": "end", "type": "end", "title": "End"},
        ],
        "edges": [
            {"id": "edge_start_call", "from": "start", "to": "call", "label": "next"},
            {"id": "edge_call_end", "from": "call", "to": "end", "label": "next"},
            {"id": "edge_call_failure", "from": "call", "to": "failure", "label": "failure"},
        ],
    }


class _CredentialReceiver:
    def __init__(self):
        self.authorization_headers = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                owner.authorization_headers.append(self.headers.get("Authorization", ""))
                body = b'{"ok":true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                return

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self):
        host, port = self.server.server_address
        return f"http://{host}:{port}/credential"

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
