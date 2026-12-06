import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.cli import main
from skill2workflow.compiler import compile_ir_to_workflow, validate_workflow
from skill2workflow.parser import parse_skill_text


def source(kind, url, mapping=None):
    request = {'url': url}
    if mapping:
        request['input_mapping'] = [{'from': '/input/term', 'to': mapping}]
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
            ['HTTP://example.invalid/a', None, 'scheme_case'],
            ['hTtPs://example.invalid/a', None, 'scheme_case'],
            [' https://example.invalid/a', None, 'scheme_invalid'],
            ['https://exa\tmple.invalid/a', '/query/q', 'tab'],
        ]
        for kind in ('http', 'http_assert'):
            for url, mapping, issue in cases:
                with self.subTest(kind=kind, url=url, mapping=mapping):
                    text = source(kind, url, mapping)
                    if issue:
                        with self.assertRaisesRegex(ValueError, '^Invalid Skill step annotation$'):
                            parse_skill_text(text)
                        if kind == 'http_assert' and mapping and mapping.startswith('/body/'):
                            continue
                        ir = parse_skill_text(source(kind, 'https://example.invalid', mapping))
                        ir['ordered_step_details'][0]['connector']['request']['url'] = url
                        with self.assertRaisesRegex(ValueError, '^Invalid Skill step annotation$'):
                            compile_ir_to_workflow(ir)
                    else:
                        workflow = compile_ir_to_workflow(parse_skill_text(text))
                        self.assertEqual(validate_workflow(workflow), [])
                        self.assertEqual(workflow['nodes'][1]['connector']['request']['url'], url)

    def test_cli_refusals_report_original_line_and_preserve_output(self):
        for kind in ('http', 'http_assert'):
            for url, correction in (('Https://private-url.invalid/', 'lowercase'),
                                    ('https://private-url.invalid/a b', 'percent-encode')):
                with self.subTest(kind=kind, url=url), TemporaryDirectory() as directory:
                    skill, output = Path(directory) / 'SKILL.md', Path(directory) / 'workflow.json'
                    skill.write_text(source(kind, url), encoding='utf-8')
                    output.write_bytes(b'existing')
                    workspace = Path(directory) / 'workspace'
                    for args in (['compile', str(skill), '-o', str(output)],
                                 ['quickstart', '--dry-run', '--skill', str(skill), '--root', str(workspace)]):
                        stdout, stderr = StringIO(), StringIO()
                        with redirect_stdout(stdout), redirect_stderr(stderr), patch(
                            'skill2workflow.connectors._open_http_request'
                        ) as transport, patch('skill2workflow.connectors._apply_http_credentials') as credentials:
                            self.assertEqual(main(args), 1)
                        self.assertIn('line 5', stderr.getvalue())
                        self.assertIn(correction, stderr.getvalue().lower())
                        self.assertNotIn('private-url', stderr.getvalue())
                        self.assertEqual(stdout.getvalue(), '')
                        self.assertEqual(output.read_bytes(), b'existing')
                        self.assertFalse(workspace.exists())
                        transport.assert_not_called()
                        credentials.assert_not_called()
