import copy
import http.client
import json
import threading
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.preflight import build_workflow_preflight
from skill2workflow.ui import serve_ui


ROOT = Path(__file__).resolve().parents[1]
PATH = '/api/v1/draft-input-preflights'


def workflow():
    value = json.loads((ROOT / 'examples/workflows/http-action-flow.workflow.json').read_text(encoding='utf-8'))
    return value


def post(payload, path=PATH, headers=None, raw=None):
    ready = threading.Event()
    address = {}
    def callback(server):
        address['port'] = server.server_port
        ready.set()
    thread = threading.Thread(target=serve_ui, kwargs={'port': 0, 'once': True, 'ready_callback': callback}, daemon=True)
    thread.start()
    if not ready.wait(3):
        raise AssertionError('local UI did not start')
    connection = http.client.HTTPConnection('127.0.0.1', address['port'], timeout=3)
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8') if raw is None else raw
    try:
        if isinstance(headers, list):
            connection.putrequest('POST', path)
            for key, value in headers:
                connection.putheader(key, value)
            connection.endheaders(body)
        else:
            connection.request('POST', path, body=body, headers=headers or {'Content-Type': 'application/json'})
        response = connection.getresponse()
        result = response.status, dict(response.headers), response.read()
    finally:
        connection.close()
        thread.join(3)
    if thread.is_alive():
        raise AssertionError('local UI did not close')
    return result


class DraftInputPreflightTests(TestCase):
    def test_editor_can_request_the_checked_mapping_index_without_changing_the_wire_report(self):
        from skill2workflow.connectors import _mapped_http_request

        draft = workflow()
        assertion = next(n for n in draft['nodes'] if (n.get('connector') or {}).get('id') == 'http_assert')
        request = assertion['connector']['request']
        draft['input_schema']['properties']['lookup'] = {'type': 'object', 'properties': {'id': {'type': 'string'}}}
        request['input_mapping'].append({'from': '/input/lookup', 'to': '/query/private-target'})
        supplied = {'record_id': 'one', 'title': 'demo', 'lookup': {'id': 'private-value'}}
        media = 'application/vnd.skill2workflow.draft-mapping-review.v1+json'
        for version in ('0.2.0', '0.3.0'):
            payload = {'workflow': draft, 'input': supplied, 'report_version': version}
            status, headers, plain = post(payload)
            self.assertEqual(status, 200)
            self.assertTrue(headers['Content-Type'].startswith('application/json'))
            with patch('skill2workflow.preflight._mapped_http_request', wraps=_mapped_http_request) as mapped, \
                    patch('skill2workflow.connectors._open_http_request') as transport:
                status, headers, raw = post(payload, headers={'Accept': media + ', application/json'})
                self.assertEqual(mapped.call_count, 2)  # One pass on each of the two HTTP nodes.
                transport.assert_not_called()
            self.assertEqual(status, 200)
            self.assertEqual(headers['Content-Type'].split(';')[0], media)
            self.assertEqual(json.loads(raw), {'report': json.loads(plain), 'mapping_indices': [1]})
            self.assertNotIn(b'private-', raw)
            self.assertEqual(post(payload, headers={'Accept': media + ';q=0, application/json'})[2], plain)
        request['input_mapping'][1]['from'] += '/id'
        result = json.loads(post(payload, headers={'Accept': media})[2])
        self.assertTrue(result['report']['ready'])
        self.assertEqual(result['mapping_indices'], [])

    def test_editor_mapping_indices_follow_the_capped_display_order(self):
        draft = workflow()
        draft.pop('input_schema')
        action = next(n for n in draft['nodes'] if (n.get('connector') or {}).get('id') == 'http')
        del action['connector']['request']  # Static issue is displayed first.
        gate = next(n for n in draft['nodes'] if n['type'] == 'human_gate')
        gate['connector']['request'] = {'input_mapping': [{'from': '/input/custom', 'to': '/custom'}]}
        assertion = next(n for n in draft['nodes'] if (n.get('connector') or {}).get('id') == 'http_assert')
        assertion['connector']['request']['input_mapping'] = [
            {'from': '/input/missing', 'to': f'/query/q{i}'} for i in range(70)]
        payload = {'workflow': draft, 'report_version': '0.3.0'}
        media = 'application/vnd.skill2workflow.draft-mapping-review.v1+json'
        raw = post(payload, headers={'Accept': media})[2]
        result = json.loads(raw)
        self.assertEqual(result['report'], json.loads(post(payload)[2]))
        issues = result['report']['issues']
        self.assertEqual([issue['node_id'] for issue in issues[:2]], [action['id'], gate['id']])
        self.assertEqual(result['mapping_indices'], [None, None] + list(range(62)))
        self.assertEqual([issue['path'][-2] for issue in issues[2:]], list(range(62)))

    def test_array_mapping_indices_match_preflight_without_exposing_input(self):
        cases = [('²', True, False), ('9' * 5000, True, False),
                 ('0' * 5000, True, True), ('²', False, True)]
        for token, required, ready in cases:
            draft = workflow()
            draft.pop('input_schema', None)
            call = next(node for node in draft['nodes'] if node.get('connector', {}).get('id') == 'http')
            call['connector']['request']['input_mapping'] = [
                {'from': '/input/items/' + token, 'to': '/body/id', 'required': required}]
            supplied = {'items': ['private-value-canary'], 'record_id': 'synthetic-id'}
            before = copy.deepcopy((draft, supplied))
            with self.subTest(token=token[:4], required=required), \
                    patch('skill2workflow.connectors._open_http_request') as transport:
                status, headers, raw = post({'workflow': draft, 'input': supplied})
                self.assertEqual(status, 200)
                self.assertEqual(headers['Cache-Control'], 'no-store')
                self.assertEqual(json.loads(raw), build_workflow_preflight(draft, supplied, input_present=True))
                self.assertEqual(json.loads(raw)['ready'], ready)
                self.assertNotIn(b'private-value-canary', raw)
                transport.assert_not_called()
            self.assertEqual((draft, supplied), before)

    def test_editor_input_review_wiring_is_ephemeral_and_requires_source(self):
        page = (ROOT / 'web/index.html').read_text(encoding='utf-8')
        app = (ROOT / 'web/app.js').read_text(encoding='utf-8')
        module = (ROOT / 'web/input-review.js').read_text(encoding='utf-8')
        self.assertLess(page.index('id="workflow-input-panel"'), page.index('id="node-form"'))
        self.assertLess(page.index('./editor-helper.js'), page.index('./input-review.js'))
        self.assertLess(page.index('./input-review.js'), page.index('./app.js'))
        self.assertIn('inputReview.reset(currentWorkflowDsl)', app)
        self.assertIn('inputReview.invalidate()', app)
        self.assertIn('Read-only source contract', page)
        self.assertIn('not in exports', page)
        self.assertNotIn('localStorage', module)
        self.assertNotIn('downloadJson', module)
        guide = (ROOT / 'docs/authoring.md').read_text(encoding='utf-8')
        for phrase in ('Check Draft Input In The Editor', 'ephemeral test data',
                       '3 MiB + 1 KiB', 'stale asynchronous responses', '1,000 nodes'):
            self.assertIn(phrase, guide)

    def test_installed_gate_requires_all_case_and_module_evidence(self):
        from scripts import package_smoke
        complete = {'ok': True, 'installed': True, 'cases_verified': 26, 'module_served': True,
                    'diagnostics_verified': 8, 'http_mapping_cases_verified': 7, 'http_request_cases_verified': 2}
        for value in (complete, {}, dict(complete, cases_verified=17), dict(complete, module_served=False),
                      dict(complete, diagnostics_verified=0), dict(complete, http_mapping_cases_verified=0),
                      dict(complete, http_request_cases_verified=0)):
            with patch('scripts.package_smoke._run', return_value=json.dumps(value)):
                if value == complete:
                    self.assertTrue(package_smoke._qualify_installed_draft_input_ui(Path('/repo'), Path('/bin/cli'), Path('/isolated')))
                else:
                    with self.assertRaisesRegex(RuntimeError, 'qualification failed'):
                        package_smoke._qualify_installed_draft_input_ui(Path('/repo'), Path('/bin/cli'), Path('/isolated'))

    def test_local_report_matches_existing_preflight_and_never_calls_a_provider(self):
        draft = workflow()
        supplied = {'record_id': 'private-input-canary', 'title': 'Synthetic request'}
        before = copy.deepcopy((draft, supplied))
        with patch('skill2workflow.connectors._open_http_request') as transport, \
             patch('skill2workflow.ui.read_service_bearer_token') as token:
            for payload in ({'workflow': draft}, {'workflow': draft, 'input': supplied}):
                status, headers, raw = post(payload)
                self.assertEqual(status, 200)
                self.assertEqual(headers['Cache-Control'], 'no-store')
                expected = build_workflow_preflight(draft, payload.get('input'), input_present='input' in payload)
                self.assertEqual(json.loads(raw), expected)
                self.assertNotIn(b'private-input-canary', raw)
                self.assertNotIn(b'https://', raw)
            transport.assert_not_called()
            token.assert_not_called()
        self.assertEqual((draft, supplied), before)

    def test_invalid_types_and_missing_mapping_return_blocked_not_an_execution(self):
        draft = workflow()
        for value in ({'record_id': 3, 'title': 'x'}, {'record_id': 'x', 'title': 'x', 'extra': True}):
            status, _, raw = post({'workflow': draft, 'input': value})
            self.assertEqual(status, 200)
            self.assertFalse(json.loads(raw)['ready'])
        draft.pop('input_schema')
        status, _, raw = post({'workflow': draft, 'input': {}})
        self.assertEqual(status, 200)
        report = json.loads(raw)
        self.assertFalse(report['ready'])
        self.assertIn('required_mapping_input_missing', {issue['code'] for issue in report['issues']})

    def test_malformed_input_has_fixed_value_free_refusal(self):
        draft = workflow()
        bodies = [b'{private-canary}', b'\xff', b'[]', b'{"workflow":{},"workflow":{}}',
                  json.dumps({'workflow': draft, 'input': {'value': float('nan')}}).encode(),
                  json.dumps({'workflow': draft, 'input': {'value': float('inf')}}).encode()]
        payloads = [{}, {'workflow': draft, 'extra': 'private-canary'},
                    {'workflow': draft, 'input': None}, {'workflow': draft, 'input': []},
                    {'workflow': {'private-canary': 'private-value'}},
                    {'workflow': draft, 'input': {'large': 'x' * 1048576}},
                    {'workflow': draft, 'input': {str(i): i for i in range(129)}}]
        for raw in bodies:
            with self.subTest(raw=raw[:35]):
                status, _, result = post(None, raw=raw)
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(result), {'error': 'draft input preflight rejected'})
        for payload in payloads:
            with self.subTest(keys=list(payload)):
                status, _, result = post(payload)
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(result), {'error': 'draft input preflight rejected'})

    def test_transport_path_and_response_limits_fail_closed(self):
        status, _, raw = post({}, path=PATH + '?debug=1')
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(raw), {'error': 'draft input preflight path is not available'})
        status, _, raw = post(None, raw=b'x', headers={'Content-Length': str(4 * 1024 * 1024)})
        self.assertEqual(status, 413)
        self.assertEqual(json.loads(raw), {'error': 'draft input preflight body is too large'})
        status, _, raw = post(None, raw=b'{}', headers={'Transfer-Encoding': 'chunked'})
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw), {'error': 'draft input preflight rejected'})

    def test_header_and_response_bounds_have_fixed_refusals(self):
        for headers in ([], [('Content-Length', '-1')], [('Content-Length', 'invalid')],
                        [('Content-Length', '2'), ('Content-Length', '2')]):
            status, _, raw = post(None, raw=b'{}', headers=headers)
            self.assertEqual(status, 400)
            self.assertEqual(json.loads(raw), {'error': 'draft input preflight rejected'})
        with patch('skill2workflow.ui.build_workflow_preflight', return_value={'canary': 'x' * 65536}):
            status, _, raw = post({'workflow': workflow()})
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw), {'error': 'draft input preflight rejected'})

    def test_opt_in_request_review_returns_a_blocked_report_for_an_incomplete_draft(self):
        draft = workflow()
        node = next(n for n in draft['nodes'] if n.get('connector', {}).get('id') == 'http')
        del node['connector']['request']
        status, _, raw = post({'workflow': draft, 'report_version': '0.3.0'})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw), build_workflow_preflight(draft, http_request_checks=True))
        self.assertEqual(json.loads(raw)['issues'][0]['code'], 'http_request_missing')
        self.assertEqual(post({'workflow': draft})[0], 400)
        self.assertEqual(post({'workflow': draft, 'report_version': 'unknown'})[0], 400)
