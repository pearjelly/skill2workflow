import json
import os
import signal
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from skill2workflow.control_plane import LocalControlPlane
from skill2workflow import service_client
from skill2workflow.service_client import ServiceActionError
from skill2workflow.storage import SqliteControlStore
from tests.http_fixtures import HTTPServer
from tests.test_approval_review import _invoke
from tests.test_http_json_admission import _runtime
from tests.test_service import AUTH_TOKEN, _post_json, _service_config, _workflow


def _args(url, token_file):
    return ['service-trigger', 'workflow_service', '--version', '0.1.0',
            '--service-url', url, '--auth-token-file', str(token_file), '--idempotency-key', 'once-only']


class TriggerOutcomeRecoveryTests(TestCase):
    @skipUnless(os.name == 'posix', 'requires POSIX signal delivery to the CLI process')
    def test_interrupted_trigger_recovers_original_run_then_receipt_without_resubmission(self):
        with TemporaryDirectory(prefix='private-trigger-interrupt-') as tmp:
            root = Path(tmp)
            config = _service_config(root)
            control = LocalControlPlane(config.state_dir, storage='sqlite')
            control.publish_workflow(_workflow())
            input_file = root / 'private-trigger-input.json'
            input_file.write_text('{"case_id":"private-trigger-value"}', encoding='utf-8')
            pending, release, finished = (threading.Event() for _ in range(3))
            save = SqliteControlStore.complete_trigger_idempotency
            saved = []

            def pause_before_receipt(store, *args, **kwargs):
                pending.set()
                try:
                    if not release.wait(12):
                        raise AssertionError('synthetic receipt commit was not released')
                    save(store, *args, **kwargs)
                    saved.append(True)
                finally:
                    finished.set()

            with _runtime(config) as (host, port):
                url = f'http://{host}:{port}'
                original = _args(url, config.auth_token_file) + ['--input', str(input_file)]
                command = [sys.executable, '-I', '-c', 'import sys; sys.path.insert(0, sys.argv.pop(1)); '
                           'from skill2workflow.cli import main; raise SystemExit(main())',
                           str(Path(service_client.__file__).resolve().parents[1]),
                           *original, '--require-ready-input']
                with patch.object(SqliteControlStore, 'complete_trigger_idempotency', new=pause_before_receipt):
                    try:
                        with subprocess.Popen(command, cwd=tmp, stdout=subprocess.PIPE,
                                              stderr=subprocess.PIPE, text=True) as client:
                            try:
                                self.assertTrue(pending.wait(6), 'trigger never reached receipt persistence')
                                client.send_signal(signal.SIGINT)
                                stdout, stderr = client.communicate(timeout=6)
                            finally:
                                if client.poll() is None:
                                    client.kill()
                        self.assertEqual((client.returncode, stdout), (130, ''), stderr)
                        for hint in ('Trigger outcome not confirmed', '--receipt-only', '--find-run',
                                     'Do not retry with a new key'):
                            self.assertIn(hint, stderr)
                        for private in (tmp, url, AUTH_TOKEN, 'private-trigger-value', 'once-only', 'Traceback'):
                            self.assertNotIn(private, stderr)
                        self.assertEqual(_invoke(original + ['--receipt-only']),
                                         (1, '', 'trigger receipt cannot be confirmed\n'))
                        code, stdout, stderr = _invoke(original + ['--find-run'])
                        self.assertEqual((code, stderr), (0, ''))
                        run_id = json.loads(stdout)['run_id']
                        self.assertEqual([run['run_id'] for run in control.list_runs()], [run_id])
                        self.assertNotIn('private-trigger-value', stdout)
                    finally:
                        release.set()
                        if pending.is_set():
                            self.assertTrue(finished.wait(6), 'receipt persistence did not finish')

                code, stdout, stderr = _invoke(original + ['--receipt-only'])
                self.assertEqual((code, stderr), (0, ''))
                receipt = json.loads(stdout)
                self.assertEqual(receipt['run_id'], run_id)
                self.assertEqual(receipt['input_keys'], ['case_id'])
                self.assertNotIn('private-trigger-value', stdout)
                self.assertEqual(saved, [True])
                self.assertEqual([run['run_id'] for run in control.list_runs()], [run_id])

    def test_readiness_and_lookup_interruptions_do_not_imply_a_trigger_was_submitted(self):
        args = _args('https://service.example', '/unused/token')
        for mode, route, expected in (
                ('--require-ready-input', '/api/v1/workflow-preflights/', 'trigger not sent: readiness check interrupted'),
                ('--require-ready-http-request', '/api/v1/workflow-preflights/', 'trigger not sent: readiness check interrupted'),
                ('--receipt-only', '/api/v1/trigger-receipts/', 'trigger lookup interrupted'),
                ('--find-run', '/api/v1/trigger-run-reviews/', 'trigger lookup interrupted')):
            with self.subTest(mode=mode), patch('skill2workflow.service_client._request_json',
                    side_effect=KeyboardInterrupt('private-phase-interrupt')) as request:
                self.assertEqual(_invoke(args + [mode]), (130, '', expected + '\n'))
                request.assert_called_once()
                self.assertTrue(request.call_args.args[2].startswith(route))
        with patch('skill2workflow.cli._load_trigger_input', side_effect=KeyboardInterrupt('private-input-interrupt')), \
                patch('skill2workflow.service_client._request_json') as request:
            self.assertEqual(_invoke(args + ['--input', '/unused/input.json']),
                             (130, '', 'trigger not sent: input preparation interrupted\n'))
            request.assert_not_called()

    def test_default_trigger_interrupt_during_transport_or_output_only_prints_recovery_guidance(self):
        args = _args('https://service.example', '/unused/token')
        receipt = {'trigger_id': 'trigger_saved', 'workflow_id': 'workflow_service',
                   'workflow_version': '0.1.0', 'run_id': 'run_saved', 'run_status': 'completed',
                   'source': 'service-cli', 'idempotency_key': 'once-only', 'input_keys': []}
        for phase in ('transport', 'output'):
            with self.subTest(phase=phase), \
                    patch('skill2workflow.service_client._request_json', return_value=receipt,
                          side_effect=KeyboardInterrupt if phase == 'transport' else None) as request, \
                    patch('skill2workflow.cli._print_json', side_effect=KeyboardInterrupt) as emit:
                code, output, errors = _invoke(args)
                self.assertEqual((code, output), (130, ''))
                self.assertIn('Trigger outcome not confirmed', errors)
                self.assertIn('--receipt-only', errors)
                self.assertNotIn('trigger not sent', errors)
                request.assert_called_once()
                self.assertEqual(request.call_args.args[2], '/webhooks/workflow_service/0.1.0')
                self.assertEqual(emit.call_count, int(phase == 'output'))

    def test_effect_already_happened_before_receipt_storage_failure(self):
        received = []

        class Receiver(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers['Content-Length']))
                received.append((self.path, json.loads(body)))
                self.send_response(204)
                self.end_headers()

            def log_message(self, *_args):
                pass

        with HTTPServer(('127.0.0.1', 0), Receiver) as receiver, TemporaryDirectory() as tmp:
            thread = threading.Thread(target=receiver.serve_forever, daemon=True)
            thread.start()
            try:
                origin = f'http://127.0.0.1:{receiver.server_port}'
                config = _service_config(Path(tmp), http_allowed_origins=[origin])
                control = LocalControlPlane(config.state_dir, storage='sqlite')
                workflow = _workflow()
                workflow['nodes'][0]['on_success'] = 'send'
                workflow['nodes'].insert(1, {'id': 'send', 'type': 'tool_call', 'title': 'Send', 'on_success': 'end',
                    'connector': {'id': 'http', 'kind': 'http', 'request': {
                        'url': origin + '/effect', 'method': 'POST', 'body': {'record': 'synthetic'}}}})
                workflow['edges'] = [{'id': 'to_send', 'from': 'start', 'to': 'send'},
                                     {'id': 'to_end', 'from': 'send', 'to': 'end'}]
                control.publish_workflow(workflow)
                with _runtime(config) as (host, port):
                    url = f'http://{host}:{port}'
                    args = _args(url, config.auth_token_file)
                    with patch.object(SqliteControlStore, 'complete_trigger_idempotency',
                                      side_effect=OSError('private receipt storage error')):
                        code, out, errors = _invoke(args + ['--require-ready-input'])
                    self.assertEqual((code, out), (1, ''))
                    self.assertIn('service unavailable', errors)
                    self.assertIn('Trigger outcome not confirmed', errors)
                    self.assertIn('--receipt-only', errors)
                    self.assertIn('--find-run', errors)
                    self.assertNotIn('private receipt storage error', errors)
                    self.assertNotIn(AUTH_TOKEN, errors)
                    self.assertEqual(received, [('/effect', {'record': 'synthetic'})])

                    result = _post_json(url + '/webhooks/workflow_service/0.1.0', {
                        'source': 'service-cli', 'idempotency_key': 'once-only', 'input': {}}, token=AUTH_TOKEN)
                    self.assertEqual(result, (409, {'error': 'idempotency key has an unresolved outcome; '
                                                           'inspect existing run and audit evidence before retrying'}))
                    code, out, errors = _invoke(args + ['--receipt-only'])
                    self.assertEqual((code, out, errors), (1, '', 'trigger receipt cannot be confirmed\n'))
                    code, out, errors = _invoke(args + ['--find-run'])
                    self.assertEqual((code, errors), (0, ''))
                    self.assertEqual(json.loads(out)['run_id'], control.list_runs()[0]['run_id'])
                    self.assertEqual(received, [('/effect', {'record': 'synthetic'})])
                    self.assertEqual(len(control.list_runs()), 1)
            finally:
                receiver.shutdown()
                thread.join(timeout=3)
            self.assertFalse(thread.is_alive())

    def test_cli_guides_ambiguous_submission_failures_without_followup_requests(self):
        args = _args('https://service.example', '/unused/token')
        for status in (0, 200, 400, 408, 409, 503):
            with self.subTest(status=status), patch('skill2workflow.service_client._request_json',
                    side_effect=ServiceActionError('fixed transport error', status_code=status)) as request:
                code, out, errors = _invoke(args)
                self.assertEqual((code, out), (1, ''))
                self.assertIn('fixed transport error\n', errors)
                self.assertIn('Trigger outcome not confirmed', errors)
                self.assertIn('--receipt-only', errors)
                self.assertIn('Do not retry with a new key', errors)
                request.assert_called_once()
                self.assertIn('/webhooks/', request.call_args.args[2])

    def test_untrusted_success_receipt_gets_recovery_guidance_but_known_refusals_do_not(self):
        args = _args('https://service.example', '/unused/token')
        with patch('skill2workflow.service_client._request_json', return_value={'unknown': True}) as request:
            code, out, errors = _invoke(args)
            self.assertEqual((code, out), (1, ''))
            self.assertIn('--receipt-only', errors)
            request.assert_called_once()
        for status in (401, 403, 404, 405, 413, 429):
            with self.subTest(status=status), patch('skill2workflow.service_client._request_json',
                    side_effect=ServiceActionError('fixed refusal', status_code=status)) as request:
                self.assertEqual(_invoke(args), (1, '', 'fixed refusal\n'))
                request.assert_called_once()
        with patch('skill2workflow.service_client._request_json',
                   side_effect=ServiceActionError('service unavailable', status_code=503)) as request:
            self.assertEqual(_invoke(args + ['--require-ready-input']),
                             (1, '', 'trigger not sent: service unavailable\n'))
            request.assert_called_once()
            self.assertIn('/api/v1/workflow-preflights/', request.call_args.args[2])

    def test_real_malformed_or_incomplete_http_reply_is_not_a_confirmed_receipt(self):
        receipt = {'trigger_id': 'trigger_saved', 'workflow_id': 'workflow_service',
                   'workflow_version': '0.1.0', 'run_id': 'run_saved', 'run_status': 'completed',
                   'source': 'service-cli', 'idempotency_key': 'once-only', 'input_keys': []}
        raw = json.dumps(receipt).encode('utf-8')
        duplicate = raw[:-1] + b', "source": "service-cli"}'

        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            for reply in ('malformed-status', 'incomplete-length', 'duplicate-fields', 'conflicting-framing'):
                with self.subTest(reply=reply):
                    seen = []

                    class Handler(BaseHTTPRequestHandler):
                        def do_POST(self, reply=reply, seen=seen):
                            seen.append(self.path)
                            self.rfile.read(int(self.headers['Content-Length']))
                            if reply == 'malformed-status':
                                self.wfile.write(b'private response canary\r\n\r\n')
                                return
                            body = duplicate if reply == 'duplicate-fields' else raw
                            self.send_response(200)
                            self.send_header('Content-Type', 'application/json')
                            self.send_header('Cache-Control', 'no-store')
                            self.send_header('Content-Length', str(len(body) + (reply == 'incomplete-length')))
                            if reply == 'conflicting-framing':
                                self.send_header('Transfer-Encoding', 'chunked')
                                body = f'{len(body):x}\r\n'.encode('ascii') + body + b'\r\n0\r\n\r\n'
                            self.end_headers()
                            self.wfile.write(body)

                        def log_message(self, *_args):
                            pass

                    with HTTPServer(('127.0.0.1', 0), Handler) as server:
                        thread = threading.Thread(target=server.handle_request, daemon=True)
                        thread.start()
                        try:
                            url = f'http://127.0.0.1:{server.server_port}'
                            code, out, errors = _invoke(_args(url, config.auth_token_file))
                        finally:
                            thread.join(timeout=3)
                    self.assertFalse(thread.is_alive())
                    self.assertEqual((code, out), (1, ''))
                    self.assertIn('--receipt-only', errors)
                    self.assertNotIn('private response canary', errors)
                    self.assertEqual(seen, ['/webhooks/workflow_service/0.1.0'])
