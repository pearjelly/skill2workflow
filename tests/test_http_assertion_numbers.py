import copy
import json
from decimal import Decimal
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.compiler import compile_ir_to_workflow, validate_workflow
from skill2workflow.connectors import execute_connector
from skill2workflow.executor import LocalExecutor
from skill2workflow.http_assertions import load_assertion_json
from skill2workflow.parser import parse_skill_text
from tests.test_http_assertions import Response, node


class HttpAssertionNumberTests(TestCase):
    def result(self, literal, expected):
        candidate = node()
        candidate['connector']['assertions'] = [{'path': '/number', 'equals': expected}]
        payload = ('{"number":' + literal + ',"private":"response-number-canary"}').encode()
        with patch('skill2workflow.connectors._open_http_request', return_value=Response(payload)):
            return execute_connector(candidate)

    def test_distinct_decimal_values_cannot_pass_after_rounding_or_underflow(self):
        for literal, expected in (
            ('9007199254740993.0', 9007199254740992),
            ('-9007199254740993.0', -9007199254740992),
            ('0.10000000000000001', 0.1),
            ('1.0000000000000001', 1),
            ('1e-9999', 0), ('-1e-9999', 0),
            ('1e-' + '9' * 120, 0),
            ('4.9406564584124654e-324', 5e-324),
        ):
            with self.subTest(literal=literal, expected=expected):
                result = self.result(literal, expected)
                self.assertEqual(result['status'], 'failed')
                self.assertEqual(result['error'], 'http assertion did not match')
                self.assertFalse(result['output']['matched'])
                self.assertNotIn('response-number-canary', json.dumps(result))

    def test_equal_numbers_keep_decimal_exponent_integer_and_zero_equivalence(self):
        for literal, expected in (
            ('1.0', 1), ('1e0', 1.0), ('1.2300e2', 123), ('1000e-3', 1),
            ('0.1', 0.1), ('10e-2', 0.1), ('5e-324', 5e-324),
            ('1' + '0' * 100, 1e100), ('1e100', 10 ** 100),
            ('1.7976931348623157e308', 1.7976931348623157e308),
            ('-0.0000', 0), ('0e-' + '9' * 120, -0.0),
            ('1.' + '0' * 126, 1), ('9' * 128, int('9' * 128)),
        ):
            with self.subTest(literal=literal):
                result = self.result(literal, expected)
                self.assertEqual(result['status'], 'completed')
                self.assertTrue(result['output']['matched'])
                self.assertNotIn('response-number-canary', json.dumps(result))

    def test_response_types_remain_distinct_from_numbers(self):
        for literal, expected in (
            ('true', 1), ('false', 0), ('1.0', True), ('0e0', False),
            ('"0.1"', 0.1), ('0.1', '0.1'), ('[]', 0), ('{}', 0), ('null', 0),
        ):
            with self.subTest(literal=literal, expected=expected):
                self.assertEqual(self.result(literal, expected)['status'], 'failed')

    def test_numeric_equality_matches_an_independent_decimal_oracle(self):
        for sign, whole, fraction, exponent in product(
                ('', '-'), ('0', '1', '12345678901234567890', '9007199254740993'),
                ('0', '1', '00001', '12345678901234567890'), (-300, -10, 0, 10, 100)):
            literal = '{}{}.{}e{}'.format(sign, whole, fraction, exponent)
            expected = float(literal)
            matches = Decimal(literal) == Decimal(str(expected))
            with self.subTest(literal=literal):
                self.assertEqual(self.result(literal, expected)['status'],
                                 'completed' if matches else 'failed')

    def test_response_length_and_finite_range_limits_still_fail_closed(self):
        for literal in ('9' * 129, '1.' + '0' * 127, '1e9999', '-1e9999', 'NaN', 'Infinity'):
            with self.subTest(literal=literal):
                result = self.result(literal, 1)
                self.assertEqual(result['status'], 'failed')
                self.assertEqual(result['error'], 'http assertion response is invalid')

    def test_source_annotation_numbers_still_use_ordinary_json_types(self):
        parsed = load_assertion_json('{"fraction":0.1,"whole":1e0}')
        self.assertIs(type(parsed['fraction']), float)
        self.assertIs(type(parsed['whole']), float)
        config = copy.deepcopy(node()['connector'])
        config.pop('id')
        config.pop('kind')
        config['assertions'] = [{'path': '/number', 'equals': 0.1}]
        workflow = compile_ir_to_workflow(parse_skill_text(
            '## Steps\n1. Check <!-- skill2workflow: http_assert ' + json.dumps(config) + ' -->\n'))
        self.assertEqual(validate_workflow(workflow), [])
        expected = workflow['nodes'][1]['connector']['assertions'][0]['equals']
        self.assertIs(type(expected), float)
        self.assertEqual(json.loads(json.dumps(workflow)), workflow)

    def test_rounded_mismatch_persists_failure_and_never_runs_successor(self):
        config = {'request': {'url': 'https://example.invalid/check'},
                  'assertions': [{'path': '/number', 'equals': 0}]}
        workflow = compile_ir_to_workflow(parse_skill_text(
            '## Steps\n1. Check <!-- skill2workflow: http_assert ' + json.dumps(config) + ' -->\n2. Deliver output\n'))
        self.assertEqual(validate_workflow(workflow), [])
        for storage in ('json', 'sqlite'):
            with self.subTest(storage=storage), TemporaryDirectory() as temporary:
                executor = LocalExecutor(Path(temporary), storage=storage)
                with patch('skill2workflow.connectors._open_http_request',
                           return_value=Response(b'{"number":1e-9999,"private":"number-response-canary"}')):
                    state = executor.run(workflow)
                persisted = executor.get_run(state['run_id'])
                for result in (state, persisted):
                    self.assertEqual(result['status'], 'failed')
                    self.assertEqual(result['node_results'][workflow['nodes'][1]['id']]['error'],
                                     'http assertion did not match')
                    self.assertNotIn(workflow['nodes'][2]['id'], result['node_results'])
                    self.assertNotIn('number-response-canary', json.dumps(result))
                    self.assertNotIn('1e-9999', json.dumps(result))
