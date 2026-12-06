import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.quickstart import initialize_quickstart_workspace
from tests.support.cli import invoke_cli
from tests.support.http import recorded_action_posts


ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / 'examples/skills/two-stage-http/SKILL.md'


def _waiting_sequence(state):
    return next(index + 1 for index in range(len(state['events']) - 1, -1, -1)
                if state['events'][index]['type'] == 'human_gate_waiting')


class TwoStageHttpExampleTests(TestCase):
    def check_summary(self, arguments, status):
        result = invoke_cli(*arguments)
        self.assertEqual((result.status, result.stderr), (0, ''))
        self.assertEqual(json.loads(result.stdout), {
            'schema_version': 'skill2workflow-resume-summary-0.1.0', 'status': status})
        self.assertNotIn('case-测试', result.stdout)

    def test_real_http_effects_follow_independent_reviewed_gates(self):
        for approve_second in (False, True):
            with (self.subTest(approve_second=approve_second), TemporaryDirectory() as directory,
                  recorded_action_posts() as (origin, requests)):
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
                self.check_summary(arguments, 'waiting')
                second = control.get_run(result['run_id'])
                self.assertEqual(second['status'], 'waiting')
                self.assertNotEqual(first['current_node'], second['current_node'])
                self.assertEqual(requests, [('/prepare', {'stage': 'prepare', 'case_id': 'case-测试'})])
                for suffix in ([], ['--reject']):
                    self.assertEqual(invoke_cli(*arguments, *suffix), (1, '', 'execution ownership was fenced\n'))
                    self.assertEqual(control.get_run(result['run_id']), second)
                    self.assertEqual(len(requests), 1)
                found = invoke_cli('approval-review', result['run_id'], '--state-dir', result['state_dir'], '--format', 'json')
                self.assertEqual((found.status, found.stderr), (0, ''))
                review = json.loads(found.stdout)
                self.assertEqual(review['status'], 'ready_for_review')
                self.assertEqual(review['waiting_event_sequence'], _waiting_sequence(second))
                self.assertEqual(len(requests), 1)
                self.assertNotIn('case-测试', found.stdout)
                choice = 'approve_run' if approve_second else 'reject_run'
                fresh = review['operator_commands'][choice][1:]
                self.check_summary(fresh, 'completed' if approve_second else 'failed')
                final = control.get_run(result['run_id'])
                self.assertEqual(final['status'], 'completed' if approve_second else 'failed')
                expected = [('/prepare', {'stage': 'prepare', 'case_id': 'case-测试'})]
                if approve_second:
                    expected.append(('/commit', {'stage': 'commit', 'case_id': 'case-测试'}))
                self.assertEqual(requests, expected)
                decisions = control.list_audit_events(run_id=result['run_id'], event_type='run_resumed')
                self.assertEqual([event['approved'] for event in decisions], [True, approve_second])
