import json
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.cli import main
from skill2workflow.compiler import compile_ir_to_workflow, validate_workflow
from skill2workflow.connectors import execute_connector
from skill2workflow.frontmatter import skill_compile_diagnostic
from skill2workflow.http_assertions import load_skill_json
from skill2workflow.parser import parse_skill_text
from tests.test_http_assertions import Response
from tests import test_skill_compile_diagnostics as diagnostics_tests


def source(kind, literal):
    prefix = '---\nname: reviewed\n---\n'
    if kind == 'input_schema':
        return prefix + '<!-- skill2workflow: input_schema {"type":"object","properties":{"amount":{"type":"number","minimum":' + literal + '}}} -->\n## Steps\n1. Review\n2. Approve <!-- skill2workflow: human_gate -->\n'
    declaration = ('{"request":{"url":"https://example.invalid/check"},"assertions":[{"path":"/amount","equals":' + literal + '}]}'
                   if kind == 'http_assert' else
                   '{"request":{"url":"https://example.invalid/send","method":"POST","body":{"amount":' + literal + '}}}')
    return prefix + '## Steps\n1. private-source-canary <!-- skill2workflow: ' + kind + ' ' + declaration + ' -->\n2. Approve <!-- skill2workflow: human_gate -->\n'


def value(workflow, kind):
    if kind == 'input_schema':
        return workflow['input_schema']['properties']['amount']['minimum']
    binding = workflow['nodes'][1]['connector']
    return binding['assertions'][0]['equals'] if kind == 'http_assert' else binding['request']['body']['amount']


class SkillNumberPrecisionTests(TestCase):
    def test_integral_decimal_values_are_preserved_exactly_in_each_declaration(self):
        for kind in ('http_assert', 'http', 'input_schema'):
            for literal in ('9007199254740993.0', '-9007199254740993.0', '1.0000000000000001e20'):
                with self.subTest(kind=kind, literal=literal):
                    workflow = compile_ir_to_workflow(parse_skill_text(source(kind, literal)))
                    self.assertEqual(validate_workflow(workflow), [])
                    actual = value(workflow, kind)
                    self.assertIs(type(actual), int)
                    self.assertEqual(actual, int(Decimal(literal)))
                    self.assertEqual(value(json.loads(json.dumps(workflow)), kind), actual)

    def test_non_integral_rounding_and_underflow_are_refused_without_values(self):
        for kind in ('http_assert', 'http', 'input_schema'):
            for literal in ('0.10000000000000001', '1.0000000000000001', '1e-9999', '-1e-' + '9' * 120):
                with self.subTest(kind=kind, literal=literal):
                    with self.assertRaises(ValueError) as error:
                        parse_skill_text(source(kind, literal))
                    self.assertEqual(str(error.exception), 'Invalid Skill input schema declaration'
                                     if kind == 'input_schema' else 'Invalid Skill step annotation')
                    self.assertEqual(error.exception.line, 4 if kind == 'input_schema' else 5)
                    self.assertNotIn(literal, str(error.exception))
                    self.assertNotIn('private-', str(error.exception))

    def test_runtime_decisions_still_read_other_fields_from_http_bodies(self):
        from skill2workflow.decisions import condition_matches, data_context
        result = {'status': 'completed', 'connector': {'id': 'http'},
                  'output': {'body': '{"amount":1e-9999,"ready":true}'}}
        context = data_context({'node_results': {'fetch': result}})
        self.assertTrue(condition_matches({'path': '/nodes/fetch/output/body/ready', 'equals': True}, context))
        self.assertTrue(condition_matches({'path': '/nodes/fetch/output/body/amount', 'equals': 0}, context))

    def test_lossless_source_numbers_keep_normal_types_and_literal_strings(self):
        for literal, expected_type in (('1', int), ('9007199254740993', int),
                                       ('0.1', float), ('1.0', float), ('1e100', float),
                                       ('5e-324', float), ('-0.0', float), ('0e-' + '9' * 120, float)):
            parsed = load_skill_json('{"amount":' + literal + ',"text":"1e-9999"}')
            self.assertIs(type(parsed['amount']), expected_type)
            self.assertEqual(parsed['text'], '1e-9999')
            self.assertEqual(Decimal(str(parsed['amount'])),
                             Decimal(0) if literal.startswith('0e-') else Decimal(literal))

    def test_source_number_expansion_and_token_boundaries_remain_bounded(self):
        literal = '1.7976931348623158e308'
        actual = load_skill_json(literal)
        self.assertIs(type(actual), int)
        self.assertEqual(actual, int(Decimal(literal)))
        self.assertEqual(len(str(actual)), 309)
        self.assertEqual(load_skill_json('1.' + '0' * 126), 1.0)
        for literal in ('1.' + '0' * 127, '9' * 129, '1e9999', 'NaN'):
            with self.subTest(literal=literal), self.assertRaises(ValueError):
                load_skill_json(literal)

    def test_cli_precision_location_is_bounded_and_never_echoes_exception_text(self):
        from skill2workflow.frontmatter import format_number_precision_error
        from skill2workflow.frontmatter import SkillNumberPrecisionError
        for line in (None, True, 0, -1, 2097154, 'private-location-canary', [], 2):
            error = SkillNumberPrecisionError(line)
            error.args = ('private-exception-canary',)
            message = format_number_precision_error(error)
            self.assertEqual('near line' in message, type(line) is int and line == 2)
            self.assertNotIn('private-', message)

    def test_old_compile_diagnostic_versions_keep_generic_value_free_refusal(self):
        with self.assertRaises(ValueError) as error:
            parse_skill_text(source('http_assert', '1e-9999'))
        for flags in ({}, {'extended': True}, {'http_extended': True}, {'target_extended': True}, {'comment_extended': True}):
            diagnostic = skill_compile_diagnostic(error.exception, **flags)
            self.assertEqual(diagnostic['code'], 'skill_invalid')
            self.assertIsNone(diagnostic['line'])

    def test_cli_refusals_keep_outputs_and_workspaces_untouched(self):
        for kind in ('http_assert', 'http', 'input_schema'):
            with self.subTest(kind=kind), TemporaryDirectory(prefix='private-path-canary-') as temporary:
                root = Path(temporary)
                skill, output, artifacts, workspace = root / 'SKILL.md', root / 'workflow.json', root / 'artifacts', root / 'workspace'
                skill.write_text(source(kind, '1e-9999'), encoding='utf-8')
                output.write_text('existing-output-canary', encoding='utf-8')
                for arguments in (['parse', str(skill)], ['compile', str(skill), '-o', str(output)],
                                  ['authoring-export', str(skill), '--output-dir', str(artifacts)],
                                  ['quickstart', '--skill', str(skill), '--root', str(workspace), '--dry-run']):
                    stdout, stderr = StringIO(), StringIO()
                    with redirect_stdout(stdout), redirect_stderr(stderr), patch('skill2workflow.connectors._open_http_request') as network:
                        self.assertEqual(main(arguments), 1)
                    self.assertEqual(stdout.getvalue(), '')
                    self.assertIn('JSON number near line ' + ('4' if kind == 'input_schema' else '5'), stderr.getvalue())
                    self.assertIn('without changing its value', stderr.getvalue())
                    self.assertNotIn('private-', stderr.getvalue())
                    self.assertNotIn('1e-9999', stderr.getvalue())
                    self.assertEqual(output.read_text(encoding='utf-8'), 'existing-output-canary')
                    self.assertFalse(artifacts.exists())
                    self.assertFalse(workspace.exists())
                    network.assert_not_called()

    def test_existing_http_compile_endpoint_refuses_without_new_diagnostic_schema(self):
        helper = diagnostics_tests.SkillCompileDiagnosticTests()
        for kind in ('http_assert', 'http', 'input_schema'):
            for version in (None, '0.2.0', '0.5.0'):
                status, raw = helper.post(source(kind, '0.10000000000000001'), True, version)
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(raw)['diagnostic']['code'], 'skill_invalid')
                self.assertNotIn(b'private-', raw)
                self.assertNotIn(b'0.10000000000000001', raw)

    def test_integer_expectation_matches_authored_value_and_rejects_old_rounded_value(self):
        workflow = compile_ir_to_workflow(parse_skill_text(source('http_assert', '9007199254740993.0')))
        for literal, status in (('9007199254740993.0', 'completed'), ('9007199254740992.0', 'failed')):
            with patch('skill2workflow.connectors._open_http_request',
                       return_value=Response(('{"amount":' + literal + '}').encode())):
                self.assertEqual(execute_connector(workflow['nodes'][1])['status'], status)
