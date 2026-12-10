import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tests.support.cli import invoke_cli
from tests.support.review import HTTP_CREDENTIALS, HTTP_SEND, no_calls
from tests.test_skill_http_actions import declaration as action
from tests.test_skill_http_assertions import declaration as assertion
from skill2workflow.connectors import ConnectorExecutionError, ConnectorRuntime
from skill2workflow.compiler import compile_ir_to_workflow, validate_workflow
from skill2workflow.parser import parse_skill_text


def source(kind, url, mapping=None, *, input_key="term"):
    request = {'url': url}
    if mapping:
        request['input_mapping'] = [{'from': '/input/' + input_key, 'to': mapping}]
    config = {'request': request}
    if kind == 'http_assert':
        config['assertions'] = [{'path': '/ready', 'equals': True}]
    return '---\nname: check\n---\n## Steps\n1. Check <!-- skill2workflow: ' + kind + ' ' + json.dumps(config) + ' -->\n'


class SkillHttpUrlTests(TestCase):
    def test_literal_http_declarations_share_the_header_admission_check(self):
        from skill2workflow.connectors import _validate_http_headers

        for kind in ('http', 'http_assert'):
            with self.subTest(kind=kind), patch('skill2workflow.connectors._validate_http_headers',
                                                wraps=_validate_http_headers) as check:
                ir = parse_skill_text(source(kind, 'https://example.invalid'))
                self.assertEqual(ir['ordered_step_details'][0]['connector']['id'], kind)
                check.assert_called_once_with({})

    def test_source_declarations_and_direct_ir_follow_request_target_rules(self):
        fixtures = Path(__file__).parent / 'fixtures' / 'http-url-target.json'
        cases = json.loads(fixtures.read_text(encoding='utf-8')) + [
            *[('https://example.invalid' + path, None, 'request_target') for path in (
                '/private-canary path', '/private-canary/界', '/private-canary\x7f', '/private-canary\tpath',
                '/path?q=private-canary\tvalue', '/path?q=private-canary 界',
            )],
            ('https://example.invalid/%E7%95%8C%20path', None, None),
            ('https://example.invalid/path?q=private-canary\tvalue', '/query/q', 'query_tab', 'q'),
            ('https://example.invalid/path?q=值 空', '/query/q', None, 'q'),
            ('HTTP://example.invalid/path', None, 'scheme_case'),
            ('Https://example.invalid/path', None, 'scheme_case'),
            ['HTTP://example.invalid/a', None, 'scheme_case'],
            ['hTtPs://example.invalid/a', None, 'scheme_case'],
            [' https://example.invalid/a', None, 'scheme_invalid'],
            ['https://exa\tmple.invalid/a', '/query/q', 'tab'],
        ]
        for kind in ('http', 'http_assert'):
            for case in cases:
                with self.subTest(kind=kind, target=case):
                    self.check_target(kind, *case)

    def check_target(self, kind, url, mapping, issue, input_key="term"):
        text = source(kind, url, mapping, input_key=input_key)
        if issue:
            with no_calls(HTTP_SEND), self.assertRaisesRegex(ValueError, '^Invalid Skill step annotation$') as error:
                parse_skill_text(text)
            self.assertNotIn('private-canary', str(error.exception))
            if kind == 'http_assert' and mapping and mapping.startswith('/body/'):
                return
            ir = parse_skill_text(source(kind, 'https://example.invalid', mapping, input_key=input_key))
            ir['ordered_step_details'][0]['connector']['request']['url'] = url
            with self.assertRaisesRegex(ValueError, '^Invalid Skill step annotation$'):
                compile_ir_to_workflow(ir)
        else:
            workflow = compile_ir_to_workflow(parse_skill_text(text))
            self.assertEqual(validate_workflow(workflow), [])
            self.assertEqual(workflow['nodes'][1]['connector']['request']['url'], url)

    def test_forged_uppercase_scheme_is_rejected_by_compiler_and_runtime(self):
        for kind in ('http', 'http_assert'):
            with self.subTest(kind=kind), no_calls(HTTP_SEND):
                ir = parse_skill_text(source(kind, 'https://example.invalid/path'))
                workflow = compile_ir_to_workflow(ir)
                upper = 'HTTPS://example.invalid/path'
                workflow['nodes'][1]['connector']['request']['url'] = upper
                self.assertEqual(validate_workflow(workflow), [])
                with self.assertRaisesRegex(ConnectorExecutionError, 'must be http:// or https://'):
                    ConnectorRuntime().execute_connector(workflow['nodes'][1])
                ir['ordered_step_details'][0]['connector']['request']['url'] = upper
                with self.assertRaisesRegex(ValueError, '^Invalid Skill step annotation$'):
                    compile_ir_to_workflow(ir)

    def test_annotations_belong_to_an_unambiguous_selected_step_outside_fences(self):
        for declare, title in ((action, '提交'), (assertion, '校验')):
            note = declare()
            step = f'1. {title} {note}\n'
            for text in (f'## Notes\nText {note}', f'## Steps\n1. {note}\n',
                         f'## Steps\n{step}## Checklist\n',
                         f'## Steps\n{step.rstrip()} <!-- skill2workflow: human_gate -->\n'):
                with self.subTest(title=title, text=text), self.assertRaises(ValueError):
                    parse_skill_text(text)
            ir = parse_skill_text(f'```markdown\n## Steps\n{step}```\n## Steps\n1. 工作\n')
            self.assertNotIn('connector', ir['ordered_step_details'][0])

    def test_cli_refusals_report_original_line_and_preserve_output(self):
        for kind in ('http', 'http_assert'):
            reviewed = b'reviewed-artifact' if kind == 'http' else b'existing-reviewed-artifact'
            cases = [(source(kind, 'Https://private-url.invalid/'), 'lowercase', b'existing'),
                     (source(kind, 'https://private-url.invalid/a b'), 'percent-encode', b'existing'),
                     (f'## Steps\n1. private-source <!-- skill2workflow: {kind} {{}} -->\n', None, reviewed)]
            for text, correction, existing in cases:
                with self.subTest(kind=kind, correction=correction), TemporaryDirectory() as directory:
                    skill, output = Path(directory) / 'SKILL.md', Path(directory) / 'workflow.json'
                    skill.write_text(text, encoding='utf-8')
                    output.write_bytes(existing)
                    workspace = Path(directory) / 'workspace'
                    for args in (['compile', str(skill), '-o', str(output)],
                                 ['quickstart', '--dry-run', '--skill', str(skill), '--root', str(workspace)]):
                        with no_calls(HTTP_SEND, HTTP_CREDENTIALS):
                            stderr = invoke_cli(*args).refusal(self)
                        if correction:
                            self.assertIn('line 5', stderr)
                            self.assertIn(correction, stderr.lower())
                        self.assertNotIn('private-url', stderr)
                        self.assertEqual(output.read_bytes(), existing)
                        self.assertFalse(workspace.exists())
