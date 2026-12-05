import json
import threading
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from skill2workflow.cli import main
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.quickstart import initialize_quickstart_workspace
from tests.http_fixtures import HTTPServer


ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / 'examples/skills/two-stage-http/SKILL.md'


def _waiting_sequence(state):
    return next(index + 1 for index in range(len(state['events']) - 1, -1, -1)
                if state['events'][index]['type'] == 'human_gate_waiting')


class TwoStageHttpExampleTests(TestCase):
    def test_real_http_effects_follow_independent_reviewed_gates(self):
        for approve_second in (False, True):
            with self.subTest(approve_second=approve_second), TemporaryDirectory() as directory:
                requests = []

                class Handler(BaseHTTPRequestHandler):
                    def do_POST(self, requests=requests):
                        length = int(self.headers['Content-Length'])
                        requests.append((self.path, json.loads(self.rfile.read(length))))
                        self.send_response(200)
                        self.send_header('Content-Length', '2')
                        self.end_headers()
                        self.wfile.write(b'{}')

                    def log_message(self, *args):
                        pass

                server = HTTPServer(('127.0.0.1', 0), Handler)
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    origin = 'http://127.0.0.1:' + str(server.server_port)
                    source = Path(directory) / 'SKILL.md'
                    source.write_text(SKILL.read_text(encoding='utf-8').replace(
                        'https://example.invalid', origin), encoding='utf-8')
                    result = initialize_quickstart_workspace(
                        Path(directory) / 'workspace', skill_path=source,
                        trigger_input={'case_id': 'case-测试'}, token_factory=lambda: 'q' * 48)
                    control = LocalControlPlane(Path(result['state_dir']), storage='sqlite')
                    first = control.get_run(result['run_id'])
                    self.assertEqual(first['status'], 'waiting')
                    self.assertEqual(requests, [])
                    arguments = result['operator_commands']['approve_run'][1:]
                    self.assertIn('--summary', arguments)
                    index = arguments.index('--expected-waiting-sequence') + 1
                    self.assertEqual(arguments[index], str(_waiting_sequence(first)))
                    approved_output = StringIO()
                    with redirect_stdout(approved_output):
                        self.assertEqual(main(arguments), 0)
                    self.assertEqual(json.loads(approved_output.getvalue()), {
                        'schema_version': 'skill2workflow-resume-summary-0.1.0', 'status': 'waiting'})
                    self.assertNotIn('case-测试', approved_output.getvalue())
                    second = control.get_run(result['run_id'])
                    self.assertEqual(second['status'], 'waiting')
                    self.assertNotEqual(first['current_node'], second['current_node'])
                    self.assertEqual(requests, [('/prepare', {'stage': 'prepare', 'case_id': 'case-测试'})])
                    for suffix in ([], ['--reject']):
                        output, errors = StringIO(), StringIO()
                        with redirect_stdout(output), redirect_stderr(errors):
                            self.assertEqual(main(arguments + suffix), 1)
                        self.assertEqual(output.getvalue(), '')
                        self.assertEqual(errors.getvalue(), 'execution ownership was fenced\n')
                        self.assertEqual(control.get_run(result['run_id']), second)
                        self.assertEqual(len(requests), 1)
                    review_output = StringIO()
                    with redirect_stdout(review_output):
                        self.assertEqual(main([
                            'approval-review', result['run_id'], '--state-dir', result['state_dir'],
                            '--format', 'json',
                        ]), 0)
                    review = json.loads(review_output.getvalue())
                    self.assertEqual(review['status'], 'ready_for_review')
                    self.assertEqual(review['waiting_event_sequence'], _waiting_sequence(second))
                    self.assertEqual(len(requests), 1)
                    self.assertNotIn('case-测试', review_output.getvalue())
                    choice = 'approve_run' if approve_second else 'reject_run'
                    fresh = review['operator_commands'][choice][1:]
                    final_output = StringIO()
                    with redirect_stdout(final_output):
                        self.assertEqual(main(fresh), 0)
                    self.assertEqual(json.loads(final_output.getvalue()), {
                        'schema_version': 'skill2workflow-resume-summary-0.1.0',
                        'status': 'completed' if approve_second else 'failed'})
                    self.assertNotIn('case-测试', final_output.getvalue())
                    final = control.get_run(result['run_id'])
                    self.assertEqual(final['status'], 'completed' if approve_second else 'failed')
                    expected = [('/prepare', {'stage': 'prepare', 'case_id': 'case-测试'})]
                    if approve_second:
                        expected.append(('/commit', {'stage': 'commit', 'case_id': 'case-测试'}))
                    self.assertEqual(requests, expected)
                    decisions = control.list_audit_events(run_id=result['run_id'], event_type='run_resumed')
                    self.assertEqual([event['approved'] for event in decisions], [True, approve_second])
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=5)
                    self.assertFalse(thread.is_alive())
