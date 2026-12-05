"""Detailed draft mapping checks reuse the existing side-effect-free report."""

import copy
import json
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.preflight import build_workflow_preflight
from tests.test_ui_draft_preflight import post, workflow


class EditorHttpMappingTests(TestCase):
    def test_request_check_uses_current_draft_and_never_executes_it(self):
        draft = workflow()
        supplied = {'record_id': 'example', 'title': 'Example request'}
        target = next(node for node in draft['nodes'] if node.get('connector', {}).get('id') == 'http')
        original = target['connector'].pop('request')
        with patch('skill2workflow.connectors._open_http_request') as transport, \
             patch('skill2workflow.connectors._apply_http_credentials') as credentials:
            for configured in (False, True):
                if configured:
                    target['connector']['request'] = original
                before = copy.deepcopy(draft)
                status, _, raw = post({'workflow': draft, 'input': supplied, 'report_version': '0.3.0'})
                self.assertEqual(status, 200)
                report = json.loads(raw)
                self.assertEqual(report, build_workflow_preflight(draft, supplied, input_present=True,
                                                                  http_request_checks=True))
                self.assertEqual(report['ready'], configured)
                self.assertIn({'node_id': target['id'], 'status': 'configured' if configured else 'missing_request'},
                              report['http_requests'])
                self.assertEqual(draft, before)
            transport.assert_not_called()
            credentials.assert_not_called()

    def test_opt_in_checks_block_runtime_mapping_failures_without_effects(self):
        cases = [
            ({'url': 'https://example.invalid/task', 'input_mapping': [{'from': '/input/value', 'to': '/query/id'}]},
             {'value': ['private-value-canary']}, 'http_query_value_invalid'),
            ({'url': 'https://example.invalid/task', 'body': {'parent': 7},
              'input_mapping': [{'from': '/input/value', 'to': '/body/parent/id'}]},
             {'value': 'private-value-canary'}, 'http_body_parent_invalid'),
            ({'url': 'https://example.invalid/task', 'input_mapping': [{'from': '/input/value', 'to': '/query/id'}]},
             {'value': 'private-value-canary' * 1000}, 'http_url_too_large'),
            ({'url': 'https://example.invalid/task', 'body': {'base': 'x' * 600000},
              'input_mapping': [{'from': '/input/value', 'to': '/body/id'}]},
             {'value': 'private-value-canary' * 30000}, 'http_body_too_large'),
        ]
        for request, supplied, code in cases:
            draft = workflow()
            draft.pop('input_schema')
            for node in draft['nodes']:
                if node.get('connector', {}).get('id') == 'http':
                    node['connector']['request'] = copy.deepcopy(request)
                elif node.get('connector', {}).get('id') == 'http_assert':
                    node['connector'] = {'id': 'manual', 'kind': 'manual'}
            before = copy.deepcopy((draft, supplied))
            self.assertTrue(build_workflow_preflight(draft, supplied, input_present=True)['ready'])
            with self.subTest(code=code), patch('skill2workflow.connectors._open_http_request') as transport, \
                 patch('skill2workflow.connectors._apply_http_credentials') as credentials, \
                 patch('skill2workflow.ui.read_service_bearer_token') as token:
                status, headers, raw = post({'workflow': draft, 'input': supplied, 'report_version': '0.2.0'})
                self.assertEqual(status, 200)
                self.assertEqual(headers['Cache-Control'], 'no-store')
                report = json.loads(raw)
                self.assertEqual(report, build_workflow_preflight(draft, supplied, input_present=True, http_mapping_checks=True))
                self.assertFalse(report['ready'])
                self.assertEqual({issue['code'] for issue in report['issues']}, {code})
                self.assertNotIn(b'private-value-canary', raw)
                transport.assert_not_called()
                credentials.assert_not_called()
                token.assert_not_called()
            self.assertEqual((draft, supplied), before)

    def test_detailed_valid_input_and_default_report_remain_compatible(self):
        draft = workflow()
        supplied = {'record_id': 'synthetic-record', 'title': 'Synthetic request'}
        for version in (None, '0.2.0'):
            payload = {'workflow': draft, 'input': supplied}
            if version:
                payload['report_version'] = version
            with self.subTest(version=version):
                status, _, raw = post(payload)
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(raw), build_workflow_preflight(
                    draft, supplied, input_present=True, http_mapping_checks=version is not None))
                self.assertTrue(json.loads(raw)['ready'])

    def test_detailed_unknown_input_keys_are_redacted_to_declared_parent(self):
        draft = workflow()
        status, _, raw = post({'workflow': draft, 'input': {
            'record_id': 'synthetic-record', 'title': 'Synthetic request', 'private-key-canary': 'private-value-canary',
        }, 'report_version': '0.2.0'})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)['input']['error_path'], ['input'])
        self.assertNotIn(b'private-', raw)

    def test_versions_and_detailed_work_budget_fail_closed_without_report(self):
        draft = workflow()
        for version in ('0.1.0', '0.4.0', '', None, True, 2, {}, []):
            with self.subTest(version=version):
                status, _, raw = post({'workflow': draft, 'report_version': version})
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(raw), {'error': 'draft input preflight rejected'})
        with patch('skill2workflow.preflight.MAX_HTTP_MAPPING_PREFLIGHT_WORK_BYTES', 1):
            status, _, raw = post({'workflow': draft, 'input': {'record_id': 'record', 'title': 'request'}, 'report_version': '0.2.0'})
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw), {'error': 'draft input preflight rejected'})
