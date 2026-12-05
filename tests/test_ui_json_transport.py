import json
import math
import os
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest import TestCase

from tests.http_fixtures import HTTPServer
from skill2workflow.ui import serve_ui


ROOT = Path(__file__).resolve().parents[1]


class UiJsonTransportTests(TestCase):
    def test_live_proxy_preserves_integer_precision_and_float_types(self):
        observed = []

        class UpstreamHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                observed.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                body = b'{"error":"synthetic unavailable"}'
                self.send_response(503)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        upstream = HTTPServer(('127.0.0.1', 0), UpstreamHandler)
        upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        upstream_thread.start()
        try:
            with tempfile.TemporaryDirectory() as directory:
                token = Path(directory) / 'token'
                token.write_text('ui-test-token-012345678901234567890123456789\n', encoding='utf-8')
                os.chmod(token, 0o600)
                ready, target = threading.Event(), {}

                def on_ready(server):
                    target['server'] = server
                    ready.set()

                thread = threading.Thread(target=serve_ui, kwargs={
                    'host': '127.0.0.1', 'port': 0,
                    'service_url': 'http://127.0.0.1:{}'.format(upstream.server_port),
                    'auth_token_file': token, 'ready_callback': on_ready,
                }, daemon=True)
                thread.start()
                self.assertTrue(ready.wait(3))
                server = target['server']
                try:
                    numbers = '{"large":9007199254740993,"decimal":1.0,"negative_zero":-0.0,"__proto__":{"literal":true}}'
                    workflow = json.loads((ROOT / 'examples/workflows/approval-flow.workflow.json').read_text(encoding='utf-8'))
                    workflow['nodes'][0].setdefault('metadata', {})['transport'] = 'NUMERIC_INPUT_CANARY'
                    workflow_json = json.dumps(workflow).replace('"NUMERIC_INPUT_CANARY"', numbers)
                    prefix = '{"workflow_id":"workflow_approval_flow","version":"0.1.0"'
                    requests = [
                        ('workflow-input-preflights', prefix + ',"input":' + numbers + '}', 'input'),
                        ('workflow-input-triggers', prefix + ',"idempotency_key":"live-ui-012345678901234567890123456789012345","input":' + numbers + '}', 'input'),
                        ('workflow-release-preflights', '{"workflow":' + workflow_json + '}', 'workflow'),
                        ('workflow-release-target-reviews', '{"workflow":' + workflow_json + '}', 'workflow'),
                        ('workflow-releases', '{"workflow":' + workflow_json + '}', 'workflow'),
                    ]
                    for route, raw, field in requests:
                        with self.subTest(route=route):
                            before = len(observed)
                            request = urllib.request.Request(
                                'http://127.0.0.1:{}/api/v1/{}'.format(server.server_port, route),
                                data=raw.encode('utf-8'), headers={'Content-Type': 'application/json'}, method='POST')
                            with self.assertRaises(urllib.error.HTTPError) as error:
                                urllib.request.urlopen(request, timeout=3)
                            self.assertEqual(error.exception.code, 503)
                            error.exception.close()
                            self.assertEqual(len(observed), before + 1)
                            value = observed[-1][field]
                            if field == 'workflow':
                                value = value['nodes'][0]['metadata']['transport']
                            self.assertEqual(value['large'], 9007199254740993)
                            self.assertIs(type(value['large']), int)
                            self.assertIs(type(value['decimal']), float)
                            self.assertEqual(value['decimal'], 1.0)
                            self.assertEqual(math.copysign(1, value['negative_zero']), -1)
                            self.assertEqual(value['__proto__'], {'literal': True})
                finally:
                    server.shutdown()
                    thread.join(timeout=3)
                    self.assertFalse(thread.is_alive())
        finally:
            upstream.shutdown()
            upstream.server_close()
            upstream_thread.join(timeout=3)
