import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.cli import main
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.quickstart import initialize_quickstart_workspace


TWO_GATES = '''---
name: quickstart-observed-gates
---
## Checklist
1. First review <!-- skill2workflow: human_gate -->
2. Record the first checkpoint
3. Second review <!-- skill2workflow: human_gate -->
4. Record completion
'''


def _waiting_sequence(state):
    return next(index + 1 for index in range(len(state['events']) - 1, -1, -1)
                if state['events'][index]['type'] == 'human_gate_waiting')


class QuickstartApprovalPreconditionTests(TestCase):
    def test_generated_approval_cannot_be_reused_for_a_later_gate(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / 'SKILL.md'
            source.write_text(TWO_GATES, encoding='utf-8')
            result = initialize_quickstart_workspace(Path(directory) / 'workspace', skill_path=source,
                                                     token_factory=lambda: 'q' * 48)
            control = LocalControlPlane(Path(result['state_dir']), storage='sqlite')
            first = control.get_run(result['run_id'])
            self.assertEqual(sum(node['type'] == 'human_gate' for node in first['workflow']['nodes']), 2)
            arguments = result['operator_commands']['approve_run'][1:]
            with redirect_stdout(StringIO()):
                self.assertEqual(main(arguments), 0)
            second = control.get_run(result['run_id'])
            self.assertEqual(second['status'], 'waiting')
            self.assertNotEqual(first['current_node'], second['current_node'])
            for decision in ([], ['--reject']):
                output, errors = StringIO(), StringIO()
                with redirect_stdout(output), redirect_stderr(errors):
                    self.assertEqual(main(arguments + decision), 1)
                self.assertEqual(output.getvalue(), '')
                self.assertEqual(errors.getvalue(), 'execution ownership was fenced\n')
                self.assertEqual(control.get_run(result['run_id']), second)
            self.assertIn('--expected-waiting-sequence', arguments)
            index = arguments.index('--expected-waiting-sequence') + 1
            self.assertEqual(arguments[index], str(_waiting_sequence(first)))
            fresh = list(arguments)
            fresh[index] = str(_waiting_sequence(second))
            with redirect_stdout(StringIO()):
                self.assertEqual(main(fresh + ['--reject']), 0)
            self.assertEqual(control.get_run(result['run_id'])['status'], 'failed')
            decisions = control.list_audit_events(run_id=result['run_id'], event_type='run_resumed')
            self.assertEqual([event['approved'] for event in decisions], [True, False])
            self.assertEqual(result['schema_version'], 'skill2workflow-quickstart-result-0.1.0')
            self.assertNotIn('q' * 48, json.dumps(result))

    def test_local_cli_guard_is_optional_and_preserves_exact_legacy_call(self):
        output = StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit):
            main(['resume-published', '--help'])
        self.assertIn('--expected-waiting-sequence', output.getvalue())
        for storage, guarded in (("sqlite", False), ("json", True)):
            with patch('skill2workflow.cli.LocalControlPlane', create=True) as factory, redirect_stdout(StringIO()):
                factory.return_value.resume_published_run.return_value = {'status': 'waiting'}
                arguments = ['resume-published', 'run_observed', '--state-dir', '/unused/state', '--storage', storage]
                expected = {'approved': True}
                if guarded:
                    arguments += ['--expected-waiting-sequence', '7', '--reject']
                    expected = {'approved': False, 'expected_waiting_sequence': 7}
                self.assertEqual(main(arguments), 0)
                factory.return_value.resume_published_run.assert_called_once_with('run_observed', **expected)
        with patch('skill2workflow.local_approval.resume_reviewed_sqlite_run', return_value={'status': 'waiting'}) as resume, \
                patch('skill2workflow.cli.LocalControlPlane') as factory, \
                patch('skill2workflow.cli._credential_provider') as credentials, redirect_stdout(StringIO()):
            self.assertEqual(main(['resume-published', 'run_observed', '--state-dir', '/unused/state', '--storage', 'sqlite',
                                   '--expected-waiting-sequence', '7', '--reject']), 0)
            factory.assert_not_called()
            credentials.assert_not_called()
            self.assertEqual(resume.call_args.args, (Path('/unused/state'), 'run_observed'))
            self.assertEqual(resume.call_args.kwargs['expected_waiting_sequence'], 7)
            self.assertIs(resume.call_args.kwargs['approved'], False)
            resume.call_args.kwargs['credential_provider_factory']()
            credentials.assert_called_once()

    def test_resume_summary_is_opt_in_value_free_and_never_changes_decision(self):
        schema = json.loads((Path(__file__).resolve().parents[1] /
                             'schemas/resume-summary-0.1.0.schema.json').read_text(encoding='utf-8'))
        self.assertFalse(schema['additionalProperties'])
        self.assertEqual(set(schema['required']), {'schema_version', 'status'})
        self.assertEqual(schema['properties']['schema_version']['const'], 'skill2workflow-resume-summary-0.1.0')
        for status in schema['properties']['status']['enum'] + ['unknown-private-canary', None, []]:
            for summary in (False, True):
                output = StringIO()
                state = {'status': status, 'context': {'input': 'private-input-canary'},
                         'events': [{'result': 'private-result-canary'}]}
                with patch('skill2workflow.cli.LocalControlPlane') as factory, redirect_stdout(output):
                    factory.return_value.resume_published_run.return_value = state
                    arguments = ['resume-published', 'run_observed', '--storage', 'sqlite']
                    if summary:
                        arguments.append('--summary')
                    self.assertEqual(main(arguments), 0)
                    factory.return_value.resume_published_run.assert_called_once_with('run_observed', approved=True)
                parsed = json.loads(output.getvalue())
                if summary:
                    self.assertEqual(parsed, {'schema_version': 'skill2workflow-resume-summary-0.1.0',
                                              'status': status if status in schema['properties']['status']['enum'] else 'other'})
                    self.assertNotIn('private-', output.getvalue())
                    self.assertIn(parsed['status'], schema['properties']['status']['enum'])
                else:
                    self.assertEqual(parsed, state)

    def test_invalid_local_guard_is_value_free_and_precedes_state_and_credential_access(self):
        for value in ('private-guard-canary', '9' * 5000, '0', '-1', '1000000001', '١'):
            errors = StringIO()
            with patch('skill2workflow.cli.LocalControlPlane', create=True) as factory, \
                    patch('skill2workflow.cli._credential_provider') as credentials, redirect_stderr(errors), \
                    self.assertRaises(SystemExit) as result:
                main(['resume-published', 'run_observed', '--expected-waiting-sequence', value])
            self.assertEqual(result.exception.code, 2)
            self.assertTrue(errors.getvalue().endswith(
                'expected waiting sequence must be an integer from 1 through 1000000000\n'))
            self.assertNotIn(repr(value), errors.getvalue())
            if len(value) > 10:
                self.assertNotIn(value, errors.getvalue())
            factory.assert_not_called()
            credentials.assert_not_called()

    def test_quickstart_refuses_to_issue_an_unbound_command_when_waiting_event_is_missing(self):
        original = LocalControlPlane.run_published_workflow

        def missing_waiting(control, *args, **kwargs):
            state = original(control, *args, **kwargs)
            state['events'] = [event for event in state['events'] if event['type'] != 'human_gate_waiting']
            return state

        with TemporaryDirectory() as directory:
            root = Path(directory) / 'workspace'
            with patch.object(LocalControlPlane, 'run_published_workflow', new=missing_waiting):
                with self.assertRaisesRegex(ValueError, 'waiting'):
                    initialize_quickstart_workspace(root, token_factory=lambda: 'q' * 48)
            self.assertFalse(root.exists())
