import copy
import json
import threading
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlsplit

from skill2workflow.cli import main
from skill2workflow.compiler import compile_ir_to_workflow
from skill2workflow.connectors import MAX_HTTP_ORIGIN_BYTES, MAX_HTTP_PAYLOAD_BYTES, MAX_HTTP_URL_BYTES
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.parser import parse_skill_text
from skill2workflow.preflight import build_workflow_preflight, build_workflow_release_preflight, render_workflow_preflight_text
from skill2workflow.service import RuntimeService
from skill2workflow.service_client import ServiceActionError, fetch_workflow_preflight
from tests.test_service import _service_config


ROOT = Path(__file__).resolve().parents[1]


def _unconfigured_http_workflow():
    workflow = _example()
    node = _call(workflow)
    node["connector"].pop("request")
    node["metadata"] = {"source": {"kind": "ordered_step", "line": 4}}
    return workflow


def _example():
    return json.loads((ROOT / 'examples/workflows/http-connector.workflow.json').read_text(encoding='utf-8'))


def _call(workflow):
    return next(node for node in workflow['nodes'] if node['type'] == 'tool_call'
                and (node.get('connector') or {}).get('id') == 'http')


class HttpRequestPreflightTests(TestCase):
    def test_detailed_local_text_locates_the_mapping_that_failed_in_one_pass(self):
        from skill2workflow.connectors import _mapped_http_request
        def invoke(*args, supplied):
            path = Path(tmp) / "input.json"
            path.write_bytes(supplied)
            out, err = StringIO(), StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                status = main([str(arg) for arg in (*args, "--input", path)])
            return status, out.getvalue(), err.getvalue()

        workflow = _example()
        node = _call(workflow)
        index = workflow['nodes'].index(node)
        node['metadata'] = {'source': {'kind': 'ordered_step', 'line': 21}}
        workflow['input_schema'] = {'type': 'object', 'properties': {'lookup': {'type': 'object'}}}
        request = node['connector']['request'] = {'url': 'https://example.invalid/demo'}
        request['input_mapping'] = [
            {'from': '/input/lookup/id', 'to': '/query/ok'},
            {'from': '/input/lookup', 'to': '/query/private-target'},
        ]
        value = {'lookup': {'id': 'private-value'}}
        base = f'Source field: /nodes/{index}/connector/request'
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'workflow.json'
            for problem, issue, suffix in [('query', 'http_query_value_invalid', '/input_mapping/1/from'),
                    ('parent', 'http_body_parent_invalid', '/input_mapping/1/to'),
                    ('root', 'http_body_parent_invalid', '/body'),
                    ('aggregate', 'http_url_too_large', ''),
                    ('aggregate body', 'http_body_too_large', ''),
                    ('required', 'required_mapping_input_missing', '/input_mapping/1/from'),
                    ('fixed', None, '')]:
                if problem == 'parent':
                    request['body'] = {'private-target': False}
                    request['input_mapping'][1]['to'] = '/body/private-target/id'
                elif problem == 'root':
                    request['body'] = []
                elif problem == 'aggregate':
                    del request['body']
                    request['input_mapping'][1] = {'from': '/input/lookup/id', 'to': '/query/private-target'}
                    value['lookup']['id'] = 'x' * MAX_HTTP_URL_BYTES
                elif problem == 'aggregate body':
                    request['input_mapping'][0]['to'] = '/body/first'
                    request['input_mapping'][1]['to'] = '/body/second'
                    value['lookup']['id'] = 'x' * (MAX_HTTP_PAYLOAD_BYTES // 2)
                elif problem == 'required':
                    value['lookup']['id'] = 'private-value'
                    request['input_mapping'][1]['from'] = '/input/private-field'
                elif problem == 'fixed':
                    request['input_mapping'][1]['from'] = '/input/lookup/id'
                path.write_text(json.dumps(workflow), encoding='utf-8')
                for option in ('--http-mapping-checks', '--http-request-checks'):
                    with self.subTest(problem=problem, option=option), patch(
                            'skill2workflow.preflight._mapped_http_request', wraps=_mapped_http_request) as mapped:
                        args = ['preflight', path, option]
                        raw = json.dumps(value).encode()
                        code, text, err = invoke(*args, '--format', 'text', supplied=raw)
                        self.assertEqual((code, err), (int(issue is not None), ''))
                        self.assertEqual(mapped.call_count, int(problem != 'required'))
                        if issue:
                            self.assertIn(base + suffix + ' (recorded Skill line 21).', text)
                            self.assertEqual(text.count('Source field:'), 1)
                        else:
                            self.assertNotIn('Source field:', text)
                        self.assertEqual('declared as a JSON object' in text, problem == 'query')
                        self.assertNotIn('private-', text)
                        report = json.loads(invoke(*args, supplied=raw)[1])
                        self.assertEqual([i['code'] for i in report['issues']], [issue] if issue else [])
                        if issue and problem != 'required':
                            self.assertEqual(report['issues'][0]['path'], ['connector', 'request', 'input_mapping'])
                        self.assertNotIn('Source field:', json.dumps(report))
                        self.assertNotIn('Source field:', render_workflow_preflight_text(report))

    def test_locations_follow_the_final_issue_cap_and_do_not_survive_a_new_check(self):
        draft = _example()
        node = _call(draft)
        req = node['connector']['request'] = {'url': '', 'input_mapping': [
            {'from': f'/input/private-{i}', 'to': f'/body/k{i}'} for i in range(70)]}
        hints = {}
        report = build_workflow_preflight(draft, http_request_checks=True, mapping_hints=hints)
        self.assertEqual(report['issues'][0]['code'], 'http_url_missing')
        # Static request issue first, followed by only the first 63 absent mappings.
        self.assertEqual((len(report['issues']), len(hints)), (64, 63))
        self.assertTrue(any('/input_mapping/62/from' in h for h in hints.values()))
        self.assertFalse(any('/input_mapping/63/from' in h or 'private-' in h for h in hints.values()))
        del req['input_mapping']
        req['url'] = 'https://example.invalid/ready'
        self.assertTrue(build_workflow_preflight(draft, http_request_checks=True, mapping_hints=hints)['ready'])
        self.assertEqual(hints, {})
        hints['old'] = 'obsolete'
        with self.assertRaises(ValueError):
            build_workflow_preflight({}, http_request_checks=True, mapping_hints=hints)
        self.assertEqual(hints, {})

    def test_text_distinguishes_mapping_sources_from_the_actual_http_value_check(self):
        from skill2workflow.connectors import _mapped_http_request

        workflow = json.loads((ROOT / 'tests/fixtures/two-stage-http.workflow.json').read_bytes())
        workflow.pop('input_schema')
        first, second = [n for n in workflow['nodes'] if n.get('connector', {}).get('id') == 'http']
        second['connector'] = {'id': 'http_assert', 'kind': 'http_assert', 'assertions': [{'path': '/ok', 'equals': True}],
                               'request': {'url': 'https://example.invalid/check', 'input_mapping': [
                                   {'from': '/input/q', 'to': '/query/q', 'required': False}]}}
        unusual = {'private-value-canary': 1}

        def observe(options, supplied, expected, calls):
            with patch('skill2workflow.preflight._mapped_http_request', wraps=_mapped_http_request) as mapping:
                report = build_workflow_preflight(workflow, supplied, input_present=True, **options)
                original = copy.deepcopy(report)
                text = render_workflow_preflight_text(report)
                self.assertEqual(mapping.call_count, calls)
            checks = {row.split()[1]: row.split('; http_mapping_check=')[1].split(';')[0]
                      for row in text.splitlines() if '; http_mapping_check=' in row}
            self.assertEqual(checks, dict(zip((first['id'], second['id']), expected, strict=False)))
            self.assertNotIn('private-', text)
            self.assertEqual(report, original)
            return text

        for options in ({'http_mapping_checks': True}, {'http_request_checks': True}):
            with self.subTest(options=options):
                text = observe(options, {'q': unusual}, ['not_run (missing required source)'] * 2, 0)
                self.assertIn('mapping=ready (1/1)', text)
                observe(options, {'case_id': 'ok', 'q': unusual}, ['passed', 'blocked'], 2)
                text = observe(options, {'case_id': 'ok'}, ['passed', 'passed'], 2)
                self.assertIn('mapping=skipped (0/1)', text)  # optional source absent
                workflow['input_schema'] = {'type': 'object', 'required': ['approval'],
                                            'properties': {'approval': {'type': 'boolean'}}}
                observe(options, {'case_id': 'ok', 'q': unusual}, ['not_run (invalid input)'] * 2, 0)
                del workflow['input_schema']
        del first['connector']['request']['url']
        observe({'http_request_checks': True}, {'case_id': 'ok', 'q': unusual}, ['not_run (request blocked)', 'blocked'], 1)
        text = observe({}, {'case_id': 'ok', 'q': unusual}, [], 0)
        self.assertIn('Basic report: mapping counts show source presence only.', text)

    def test_editor_target_encoding_examples_match_offline_request_preflight(self):
        cases = json.loads((ROOT / 'tests/fixtures/http-url-target.json').read_text(encoding='utf-8'))
        workflow = _example()
        for url, mapping, issue in cases:
            with self.subTest(url=url, mapping=mapping):
                request = {'url': url}
                if mapping:
                    request['input_mapping'] = [{'from': '/input/term', 'to': mapping, 'required': False}]
                _call(workflow)['connector']['request'] = request
                report = build_workflow_preflight(workflow, http_request_checks=True)
                self.assertEqual(report['http_requests'][0]['status'], 'invalid_url' if issue else 'configured')
                self.assertEqual(report['ready'], issue is None)

    def test_editor_authority_examples_match_static_http_preflight(self):
        cases = json.loads((ROOT / 'tests/fixtures/http-url-authority.json').read_text(encoding='utf-8'))
        workflow = _example()
        for url, issue, *variation in cases:
            with self.subTest(url=url):
                _call(workflow)['connector']['request'] = {'url': url}
                report = build_workflow_preflight(workflow, http_request_checks=True)
                expected = 'invalid_url' if issue else 'configured'
                if variation:
                    self.assertEqual(variation, ['parser-dependent'])
                    # These signed/underscored ports work on older Python.
                    try:
                        _ = urlsplit(url).port
                    except ValueError:
                        pass
                    else:
                        expected = 'configured'
                self.assertEqual(report['http_requests'][0]['status'], expected)

    def test_missing_and_non_text_url_evidence_is_distinct_for_actions_and_assertions(self):
        for kind in ('http', 'http_assert'):
            workflow = _example()
            binding = _call(workflow)['connector']
            if kind == 'http_assert':
                binding.update(id=kind, kind=kind, assertions=[{'path': '/ok', 'equals': True}])
            for request in ({}, {'url': None}, {'url': ''}, {'url': False}, {'url': 0},
                            {'url': ['private-canary']}, {'url': {'endpoint': 'private-canary'}}):
                with self.subTest(kind=kind, value_type=type(request.get('url'))):
                    binding['request'] = request
                    missing = request.get('url') is None or request.get('url') == ''
                    report = build_workflow_preflight(workflow, http_request_checks=True)
                    self.assertEqual(report['http_requests'][0]['status'], 'missing_url' if missing else 'invalid_url')
                    self.assertEqual([i['code'] for i in report['issues']], ['http_url_missing' if missing else 'http_url_invalid'])
                    self.assertNotIn('private-canary', json.dumps(report))

    def test_origin_policy_is_value_free_and_matches_service_then_workflow_order(self):
        workflow = _example()
        node = _call(workflow)
        binding = {'id': 'http_assert', 'kind': 'http_assert',
                   'request': {'url': 'https://Private-Target.invalid:443/check?private-query=1'},
                   'assertions': [{'path': '/ok', 'equals': True}]}
        node['connector'] = binding
        allowed = 'https://private-target.invalid'
        other = 'https://private-allowlist.invalid'
        for service, declared, status, code, path in (
            (None, [allowed], 'configured', None, None),
            ((allowed,), [allowed], 'configured', None, None),
            (None, [other], 'workflow_origin_blocked', 'http_workflow_origin_blocked', 'allowed_origins'),
            ((allowed,), [other], 'workflow_origin_blocked', 'http_workflow_origin_blocked', 'allowed_origins'),
            ((other,), [allowed], 'service_origin_blocked', 'http_service_origin_blocked', 'url'),
            ((other,), [other], 'service_origin_blocked', 'http_service_origin_blocked', 'url'),
        ):
            with self.subTest(status=status), patch('socket.getaddrinfo') as dns, \
                    patch('skill2workflow.connectors._open_http_request') as transport, \
                    patch('skill2workflow.connectors._apply_http_credentials') as credentials:
                binding['request']['allowed_origins'] = declared
                options = {'service_http_allowed_origins': service} if service is not None else {}
                report = build_workflow_preflight(workflow, http_request_checks=True, **options)
                self.assertEqual(report['http_requests'], [{'node_id': 'call_api', 'status': status}])
                self.assertEqual(report['ready'], code is None)
                expected = [] if code is None else [{
                    'code': code, 'severity': 'error', 'node_id': 'call_api',
                    'path': ['connector', 'request', path],
                }]
                self.assertEqual(report['issues'], expected)
                self.assertNotIn('private-', (json.dumps(report) + render_workflow_preflight_text(report)).lower())
                self.assertTrue(build_workflow_preflight(workflow)['ready'])
                self.assertTrue(build_workflow_preflight(workflow, http_mapping_checks=True)['ready'])
                dns.assert_not_called()
                transport.assert_not_called()
                credentials.assert_not_called()

        binding['request']['allowed_origins'] = [other]
        binding['request']['input_mapping'] = [{'from': '/input/q', 'to': '/query/q'}]
        missing_input = build_workflow_preflight(workflow, http_request_checks=True)
        self.assertEqual([issue['code'] for issue in missing_input['issues']],
                         ['http_workflow_origin_blocked', 'required_mapping_input_missing'])
        self.assertEqual(missing_input['summary']['blocked_node_count'], 1)

    def test_literal_url_byte_limit_includes_multibyte_fragments_on_actions_and_assertions(self):
        prefix = 'https://example.invalid/path?query=keep#'
        for kind in ('http', 'http_assert'):
            workflow = _example()
            binding = _call(workflow)['connector']
            if kind == 'http_assert':
                binding.update(id=kind, kind=kind, assertions=[{'path': '/ok', 'equals': True}])
            for glyph in ('x', '审', '🌍'):
                count, padding = divmod(MAX_HTTP_URL_BYTES - len(prefix), len(glyph.encode('utf-8')))
                exact = prefix + glyph * count + 'x' * padding
                for url, ready in ((exact, True), (exact + 'x', False)):
                    with self.subTest(kind=kind, glyph=glyph, ready=ready):
                        binding['request'] = {'url': url}
                        report = build_workflow_preflight(workflow, http_request_checks=True)
                        self.assertEqual(report['ready'], ready)
                        self.assertEqual(report['http_requests'][0]['status'], 'configured' if ready else 'invalid_url')
                        self.assertEqual([i['code'] for i in report['issues']], [] if ready else ['http_url_invalid'])
                        self.assertNotIn(prefix, json.dumps(report))

    def test_origin_policy_is_separate_from_the_full_url_limit(self):
        workflow = _example()
        origin = 'https://example.invalid'
        path = '/read/' + 'x' * (MAX_HTTP_ORIGIN_BYTES + 100)
        prefix = origin + path + '?q='
        exact = 'x' * (MAX_HTTP_URL_BYTES - len(prefix))
        request = {
            'url': origin + path,
            'input_mapping': [{'from': '/input/q', 'to': '/query/q'}],
        }
        _call(workflow)['connector']['request'] = request
        for scope in ('workflow', 'service'):
            options = {'http_request_checks': True}
            if scope == 'workflow':
                request['allowed_origins'] = ['https://example.invalid']
            else:
                request.pop('allowed_origins')
                options['service_http_allowed_origins'] = ('https://example.invalid',)
            with self.subTest(scope=scope):
                fixed = build_workflow_preflight(workflow, {'q': exact}, input_present=True, **options)
                self.assertTrue(fixed['ready'])
                self.assertEqual(fixed['http_requests'][0]['status'], 'configured')
                refused = build_workflow_preflight(workflow, {'q': exact + 'x'}, input_present=True, **options)
                self.assertFalse(refused['ready'])
                self.assertEqual(refused['issues'][0]['code'], 'http_url_too_large')
                self.assertEqual(refused['http_requests'][0]['status'], 'configured')
                self.assertEqual(refused['summary']['blocked_node_count'], 1)

    def test_static_body_uses_the_wire_byte_limit_with_or_without_query_mappings(self):
        workflow = _example()
        request = {'method': 'POST', 'url': 'https://example.invalid/check'}
        _call(workflow)['connector']['request'] = request
        exact = '\u00e9' * ((MAX_HTTP_PAYLOAD_BYTES - 2) // 2)
        for mappings in ([], [{'from': '/input/q', 'to': '/query/q', 'required': False}]):
            request['input_mapping'] = mappings
            for body, status in ((None, 'configured'), (exact, 'configured'), (exact + 'x', 'body_too_large')):
                with self.subTest(mappings=bool(mappings), status=status):
                    request['body'] = body
                    report = build_workflow_preflight(workflow, http_request_checks=True)
                    self.assertEqual(report['http_requests'], [{'node_id': 'call_api', 'status': status}])
                    self.assertEqual(report['ready'], status == 'configured')
                    if status == 'body_too_large':
                        self.assertEqual(report['issues'], [{
                            'code': 'http_request_body_too_large', 'severity': 'error', 'node_id': 'call_api',
                            'path': ['connector', 'request', 'body'],
                        }])
                        self.assertEqual(report['summary']['blocked_node_count'], 1)
                        self.assertIn('1 MiB', render_workflow_preflight_text(report))
                        self.assertTrue(build_workflow_preflight(workflow)['ready'])
                        self.assertTrue(build_workflow_preflight(workflow, http_mapping_checks=True)['ready'])

    def test_static_body_size_is_value_free_and_independent_of_input(self):
        workflow = _example()
        workflow['input_schema'] = {'type': 'object', 'properties': {'v': {'type': 'string'}}, 'required': ['v']}
        request = {'url': 'https://example.invalid/check'}
        _call(workflow)['connector']['request'] = request
        request['body'] = {'private-body-canary': '\n' * (MAX_HTTP_PAYLOAD_BYTES // 2)}
        report = build_workflow_preflight(workflow, http_request_checks=True)
        self.assertEqual(report['http_requests'], [{'node_id': 'call_api', 'status': 'body_too_large'}])
        self.assertEqual([issue['code'] for issue in report['issues']], ['http_request_body_too_large', 'input_invalid'])
        self.assertEqual(report['issues'][0]['path'], ['connector', 'request', 'body'])
        self.assertNotIn('private-body-canary', json.dumps(report) + render_workflow_preflight_text(report))
        request['body'] = {'private-body-canary': '\ud800'}
        with self.assertRaisesRegex(ValueError, '^workflow document must be finite UTF-8 JSON$'):
            build_workflow_preflight(workflow, http_request_checks=True)

    def test_body_mapping_checks_the_final_body_not_a_value_it_can_replace(self):
        workflow = _example()
        request = {'url': 'https://example.invalid/check',
                   'input_mapping': [{'from': '/input/v', 'to': '/body/value', 'required': False}]}
        _call(workflow)['connector']['request'] = request
        request['body'] = {'value': 'x' * MAX_HTTP_PAYLOAD_BYTES}
        corrected = build_workflow_preflight(workflow, {'v': 'fixed'}, input_present=True,
                                             http_request_checks=True)
        self.assertTrue(corrected['ready'])
        self.assertEqual(corrected['http_requests'], [{'node_id': 'call_api', 'status': 'configured'}])
        unchanged = build_workflow_preflight(workflow, http_request_checks=True)
        self.assertEqual(unchanged['issues'][0]['code'], 'http_body_too_large')
        self.assertEqual(unchanged['issues'][0]['path'], ['connector', 'request', 'input_mapping'])

    def test_legacy_inferred_http_requires_configuration_before_publication(self):
        skill = parse_skill_text("# Example\n## Steps\n1. Ask for approval\n2. Run a shell command\n")
        workflow = compile_ir_to_workflow(skill, legacy_inference=True)
        node = _call(workflow)
        self.assertNotIn("request", node["connector"])
        report = build_workflow_preflight(workflow, http_request_checks=True)
        self.assertEqual(report["http_requests"], [{"node_id": node["id"], "status": "missing_request"}])
        with self.assertRaisesRegex(ValueError, "requires connector.request"):
            build_workflow_release_preflight(workflow)

    def test_invalid_request_has_a_blocked_review_and_is_refused_by_publication(self):
        workflow = _unconfigured_http_workflow()
        node = _call(workflow)
        original = copy.deepcopy(workflow)
        self.assertNotIn('request', node['connector'])
        for options in ({}, {'http_mapping_checks': True}):
            with self.assertRaisesRegex(ValueError, 'requires connector.request'):
                build_workflow_preflight(workflow, **options)
        with self.assertRaisesRegex(ValueError, 'requires connector.request'):
            build_workflow_release_preflight(workflow)
        with TemporaryDirectory() as temp:
            control = LocalControlPlane(Path(temp), storage="sqlite")
            with self.assertRaisesRegex(ValueError, "requires connector.request"):
                control.publish_workflow(workflow)
            self.assertEqual(control.list_workflows(), [])
        with patch('skill2workflow.connectors._open_http_request') as network, patch(
            'skill2workflow.connectors._apply_http_credentials',
        ) as credentials:
            report = build_workflow_preflight(workflow, http_request_checks=True)
        self.assertEqual(report['schema_version'], 'skill2workflow-workflow-preflight-0.3.0')
        self.assertFalse(report['ready'])
        self.assertEqual(report['http_requests'], [{'node_id': node['id'], 'status': 'missing_request'}])
        self.assertEqual(report['issues'], [{'code': 'http_request_missing', 'severity': 'error',
                                              'node_id': node['id'], 'path': ['connector', 'request']}])
        self.assertEqual(report['summary']['blocked_node_count'], 1)
        self.assertEqual(workflow, original)
        network.assert_not_called()
        credentials.assert_not_called()

    def test_static_request_issues_are_visible_when_input_is_invalid(self):
        for request, status, code, path in (
            ({'method': 'POST'}, 'missing_url', 'http_url_missing', ['url']),
            ({'url': 'https://example.invalid/private-target canary'}, 'invalid_url', 'http_url_invalid', ['url']),
            ({'url': 'https://private-host%20canary.invalid/check'}, 'invalid_url', 'http_url_invalid', ['url']),
            ({'url': 'https://private-host.invalid%3A65536/check'}, 'invalid_url', 'http_url_invalid', ['url']),
            ({'url': 'https://\u200d.private-host-canary.invalid/check'}, 'invalid_url', 'http_url_invalid', ['url']),
            ({'url': 'https://\u4f8b.private-host-canary.invalid/check'}, 'invalid_url', 'http_url_invalid', ['url']),
            ({'url': 'https://example.invalid/private-target', 'method': 'private invalid method'},
             'invalid_metadata', 'http_request_metadata_invalid', []),
            ({'url': 'https://example.invalid/private-target', 'headers': {'X-Example': 'private\r\nvalue'}},
             'invalid_metadata', 'http_request_metadata_invalid', []),
            ({'url': 'https://example.invalid/private-target', 'headers': {'X-Example': 'private \u4e2d'}},
             'invalid_metadata', 'http_request_metadata_invalid', []),
        ):
            with self.subTest(status=status, path=path):
                workflow = _example()
                workflow['input_schema'] = {'type': 'object', 'properties': {'id': {'type': 'string'}},
                                            'required': ['id'], 'additionalProperties': False}
                _call(workflow)['connector']['request'] = request
                supplied = {'private-input-key': 'private-input-value'}
                report = build_workflow_preflight(workflow, supplied, input_present=True, http_request_checks=True)
                self.assertFalse(report['ready'])
                self.assertEqual(report['http_requests'], [{'node_id': 'call_api', 'status': status}])
                self.assertEqual([issue['code'] for issue in report['issues']], [code, 'input_invalid'])
                self.assertEqual(report['issues'][0]['path'], ['connector', 'request', *path])
                self.assertNotIn('private', json.dumps(report) + render_workflow_preflight_text(report))

    def test_request_profile_checks_wire_headers_with_effective_casing_and_credential_targets(self):
        workflow = _example()
        connector = _call(workflow)['connector']
        connector['credentials'] = [{'target': 'header', 'name': 'Authorization', 'handle': 'private-handle-canary'}]
        for headers, status in (
            ({'Authorization': '\u4e2d', 'X-Example': 'caf\u00e9'}, 'configured'),
            ({'authorization': '\u4e2d'}, 'configured'),
            ({'X-Example': '\u4e2d', 'x-example': 'effective'}, 'configured'),
            ({'Connection': '\u4e2d'}, 'configured'),
            ({'Authorization': 'old', 'authorization': '\u4e2d'}, 'invalid_metadata'),
            ({'X-Example': '\u4e2d'}, 'invalid_metadata'),
        ):
            with self.subTest(status=status, keys=tuple(headers)), \
                    patch('socket.getaddrinfo') as dns, patch('socket.create_connection') as connect, \
                    patch('skill2workflow.connectors._apply_http_credentials') as resolve:
                connector['request'] = {'url': 'https://b\u00fccher.example.invalid/check', 'headers': headers}
                report = build_workflow_preflight(workflow, http_request_checks=True)
                self.assertEqual(report['http_requests'], [{'node_id': 'call_api', 'status': status}])
                self.assertEqual(report['ready'], status == 'configured')
                self.assertNotIn('private-handle-canary', json.dumps(report))
                dns.assert_not_called()
                connect.assert_not_called()
                resolve.assert_not_called()
                self.assertTrue(build_workflow_preflight(workflow, http_mapping_checks=True)['ready'])
        # An otherwise encodable hostname may need a compatible explicit Host.
        connector['request'] = {'url': 'https://\u4f8b.example.invalid/check', 'headers': {'Host': 'xn--fsq.example.invalid'}}
        self.assertTrue(build_workflow_preflight(workflow, http_request_checks=True)['ready'])
        connector['request'].pop('headers')
        connector['credentials'][0]['name'] = 'Host'
        self.assertTrue(build_workflow_preflight(workflow, http_request_checks=True)['ready'])

    def test_configured_profile_checks_mappings_and_ignores_non_tool_http_metadata(self):
        workflow = _example()
        workflow['nodes'][0]['connector'] = {'id': 'http', 'kind': 'http', 'request': {'input_mapping': [
            {'from': '/input/unused', 'to': '/body/ignored', 'required': False}]}}
        request = _call(workflow)['connector']['request']
        request['url'] = 'https://example.invalid/check?old=two words#not sent\t'
        request['input_mapping'] = [{'from': '/input/term', 'to': '/query/term'}]
        good = build_workflow_preflight(workflow, {'term': 'ok'}, input_present=True, http_request_checks=True)
        self.assertTrue(good['ready'])
        self.assertEqual(good['http_requests'], [{'node_id': 'call_api', 'status': 'configured'}])
        bad = build_workflow_preflight(workflow, {'term': {}}, input_present=True, http_request_checks=True)
        self.assertFalse(bad['ready'])
        text = render_workflow_preflight_text(bad)
        self.assertEqual(text.count('; http_mapping_check='), 1)
        self.assertIn('HTTP requests: 1 checked; 1 configured; no connector requests sent', text)
        self.assertIn('mapping=blocked', next(line for line in text.splitlines() if '; http_request=configured' in line))
        self.assertEqual(text.count('; http_request='), 1)
        self.assertEqual(bad['issues'][0]['code'], 'http_query_value_invalid')
        self.assertEqual(bad['summary']['blocked_node_count'], 1)
        request['input_mapping'] = []
        self.assertEqual(build_workflow_preflight(workflow, http_request_checks=True)['issues'][0]['code'], 'http_url_invalid')
        request['url'] = 'https://example.invalid/check#not sent\t'
        self.assertTrue(build_workflow_preflight(workflow, http_request_checks=True)['ready'])
        call = _call(workflow)
        call['connector'] = {'id': 'http_assert', 'kind': 'http_assert', 'request': {'url': request['url']},
                             'assertions': [{'path': '/ok', 'equals': True}]}
        assertion = build_workflow_preflight(workflow, http_request_checks=True)
        self.assertEqual(assertion['http_requests'], good['http_requests'])
        self.assertTrue(assertion['ready'])
        self.assertEqual(render_workflow_preflight_text(assertion).count('; http_request=configured'), 1)

    def test_truncated_issues_still_count_every_unconfigured_node(self):
        workflow = _example()
        call = _call(workflow)
        call['connector'].pop('request')
        extra = [{**copy.deepcopy(call), 'id': f'http_{index}'} for index in range(69)]
        chain = [call, *extra]
        for index, node in enumerate(chain):
            node['on_success'] = chain[index + 1]['id'] if index + 1 < len(chain) else 'end'
        workflow['nodes'].extend(extra)
        workflow['edges'] = [{'id': f'edge_{index}', 'from': node['id'], 'to': node[key]}
                             for index, (node, key) in enumerate((node, key) for node in workflow['nodes']
                             for key in ('on_success', 'on_failure', 'on_fallback') if node.get(key))]
        report = build_workflow_preflight(workflow, http_request_checks=True)
        self.assertFalse(report['ready'])
        self.assertEqual(len(report['http_requests']), 70)
        self.assertEqual(report['summary']['blocked_node_count'], 70)
        self.assertEqual(len(report['issues']), 64)
        text = render_workflow_preflight_text(report)
        self.assertEqual(text.count('; http_request=missing_request'), 70)
        self.assertIn('HTTP requests: 70 checked; 0 configured', text)
        local_text = render_workflow_preflight_text(report, local_nodes=workflow['nodes'])
        self.assertEqual(local_text.count('(DSL /nodes/'), 70)
        self.assertIn(f'(DSL /nodes/{len(workflow["nodes"]) - 1}/connector/request)', local_text)
        meta = workflow['workflow']
        report['workflow']['status'] = 'published'
        with patch('skill2workflow.service_client._post_json', return_value=report):
            self.assertEqual(fetch_workflow_preflight('http://127.0.0.1:8080', Path('unused-token'),
                                                     meta['id'], meta['version'], http_request_checks=True), report)

        # Static request findings fill the issue list. The last two nodes
        # still distinguish a present query source from a value check that ran.
        for node, source in zip(chain[-2:], ('present', 'absent'), strict=True):
            node['connector']['request'] = {'url': 'https://example.invalid',
                                            'input_mapping': [{'from': '/input/' + source, 'to': '/query/q'}]}
        report = build_workflow_preflight(workflow, {'present': {}}, input_present=True, http_request_checks=True)
        self.assertEqual(len(report['issues']), 64)
        self.assertEqual({i['code'] for i in report['issues']}, {'http_request_missing'})
        self.assertEqual(render_workflow_preflight_text(report).count('http_mapping_check=not_run (missing required source)'), 2)

    def test_local_cli_text_blocks_and_reports_correction(self):
        with TemporaryDirectory() as tmp:
            workflow = Path(tmp) / 'workflow.json'
            draft = _unconfigured_http_workflow()
            _call(draft)['metadata']['source']['file'] = 'private-source-location'
            workflow.write_text(json.dumps(draft), encoding='utf-8')
            stdout, stderr = StringIO(), StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                status = main(['preflight', str(workflow), '--http-request-checks', '--format', 'text'])
        self.assertEqual((status, stderr.getvalue()), (1, ''))
        self.assertIn('BLOCKED', stdout.getvalue())
        self.assertIn('Configure an explicit HTTP request', stdout.getvalue())
        index = draft['nodes'].index(_call(draft))
        self.assertIn(f'(DSL /nodes/{index}/connector/request)', stdout.getvalue())
        self.assertIn('Add a request object with a url field', stdout.getvalue())
        self.assertIn('; http_request=missing_request; recorded Skill line 4', stdout.getvalue())
        self.assertNotIn('private-source-location', stdout.getvalue())

    def test_request_text_distinguishes_empty_check_from_older_reports(self):
        draft = compile_ir_to_workflow(parse_skill_text('# Example\n## Steps\n1. Review\n'))
        for options in ({}, {'http_mapping_checks': True}):
            text = render_workflow_preflight_text(build_workflow_preflight(draft, **options))
            self.assertNotIn('HTTP requests:', text)
            self.assertNotIn('; http_request=', text)
        text = render_workflow_preflight_text(build_workflow_preflight(draft, http_request_checks=True))
        self.assertIn('HTTP requests: 0 checked; 0 configured', text)
        self.assertNotIn('; http_request=', text)

    def test_basic_and_mapping_text_do_not_imply_the_http_configuration_was_checked(self):
        draft = json.loads((ROOT / 'tests/fixtures/two-stage-http.workflow.json').read_bytes())
        nodes = [n for n in draft['nodes'] if n['type'] == 'tool_call']
        nodes[0]['connector']['request'] = {}
        nodes[1]['connector'] = {'id': 'http_assert', 'kind': 'http_assert',
                                 'request': {'url': 'https://example.invalid/check'},
                                 'assertions': [{'path': '/ok', 'equals': True}]}
        for options in ({}, {'http_mapping_checks': True}):
            report = build_workflow_preflight(draft, {'case_id': 'private-case'}, input_present=True, **options)
            self.assertTrue(report['ready'])
            original = copy.deepcopy(report)
            text = render_workflow_preflight_text(report)
            self.assertIn('HTTP request configuration: not reported for 2 HTTP nodes', text)
            self.assertIn('--http-request-checks', text)
            self.assertNotIn('; http_request=', text)
            self.assertEqual(report, original)
        checked = build_workflow_preflight(draft, {'case_id': 'private-case'}, input_present=True, http_request_checks=True)
        self.assertNotIn('not reported', render_workflow_preflight_text(checked))

    def test_cli_repair_from_reported_pointer_and_recheck_without_executing(self):
        draft = _unconfigured_http_workflow()
        with TemporaryDirectory() as tmp, patch('socket.getaddrinfo') as dns, \
                patch('skill2workflow.connectors._open_http_request') as transport, \
                patch('skill2workflow.connectors._apply_http_credentials') as credentials:
            file = Path(tmp) / 'export.workflow.json'

            def check():
                file.write_text(json.dumps(draft), encoding='utf-8')
                before = file.read_bytes()
                out, err = StringIO(), StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    status = main(['preflight', str(file), '--http-request-checks', '--format', 'text'])
                self.assertEqual(file.read_bytes(), before)
                self.assertEqual(err.getvalue(), '')
                self.assertNotIn('private-canary', out.getvalue())
                return status, out.getvalue()

            def field(text):
                pointer = text.split('(DSL ', 1)[1].split(')', 1)[0]
                parent = draft
                *parents, key = pointer.lstrip('/').split('/')
                for part in parents:
                    parent = parent[int(part)] if isinstance(parent, list) else parent[part]
                return parent, key

            status, text = check()
            self.assertEqual(status, 1)
            parent, key = field(text)
            self.assertNotIn(key, parent)
            parent[key] = {'url': 'https://private-canary.invalid/two words'}
            status, text = check()
            self.assertEqual(status, 1)
            self.assertIn('URL path', text)
            parent, key = field(text)
            parent[key] = parent[key].replace(' ', '%20')
            status, text = check()
            self.assertEqual(status, 0)
            self.assertIn('http_request=configured', text)
            self.assertNotIn('(DSL ', text)
            dns.assert_not_called()
            transport.assert_not_called()
            credentials.assert_not_called()

    def test_mixed_request_rows_identify_the_blocked_dsl_field_and_original_step(self):
        draft = json.loads((ROOT / 'tests/fixtures/two-stage-http.workflow.json').read_bytes())
        first, second = [node for node in draft['nodes'] if node['type'] == 'tool_call']
        second['connector'].pop('request')
        report = build_workflow_preflight(draft, {'case_id': 'private-input'}, input_present=True, http_request_checks=True)
        local_nodes = list(reversed(draft['nodes']))
        text = render_workflow_preflight_text(report, local_nodes=local_nodes)
        self.assertIn('HTTP requests: 2 checked; 1 configured', text)
        for node, suffix in ((first, 'configured; recorded Skill line 19'),
                             (second, 'missing_request; recorded Skill line 21; review connector.request'
                                      f' (DSL /nodes/{local_nodes.index(second)}/connector/request)')):
            row = next(line for line in text.splitlines() if line.startswith('- ' + node['id'] + ' ['))
            self.assertTrue(row.endswith('; http_request=' + suffix), row)
        self.assertNotIn('private-input', text)
        self.assertNotIn('example.invalid', text)

    def test_local_target_corrections_are_specific_value_free_and_only_for_rejected_urls(self):
        draft = _example()
        node = _call(draft)
        index = draft['nodes'].index(node)
        cases = [
            ({'bad': 'private-canary'}, 'URL is not text'),
            ('HTTPS://private-canary.invalid/', 'lowercase http:// or https://'),
            ('https://private-canary.invalid/\n', 'single line'),
            ('https://private-canary.invalid/#' + '字' * 5500, '16,384 UTF-8 bytes'),
            ('https://account:private-canary@example.invalid/', 'Remove the username or password'),
            ('https://private-canary.invalid:65536/', 'port from 0 to 65535'),
            ('https://private-canary.invalid/two words', 'URL path'),
            ('https://private-canary.invalid/a\tb', 'URL path'),
            ('https://private-\tcanary.invalid/', 'Review the HTTP(S) URL'),
            ('https://private-canary.invalid/?q=two words', 'query string'),
            ('https://private-canary.invalid/?q=a\tb', '%09'),
            ('https://private-canary%20host.invalid/', 'Review the HTTP(S) URL'),
            ('https://private-canary.invalid/#two words', None),
        ]
        for url, hint in cases:
            with self.subTest(hint=hint):
                node['connector']['request'] = {'url': url}
                report = build_workflow_preflight(draft, http_request_checks=True)
                before = copy.deepcopy(report)
                text = render_workflow_preflight_text(report, local_nodes=draft['nodes'])
                self.assertNotIn('private-canary', text)
                pointer = f'DSL /nodes/{index}/connector/request/url'
                if hint:
                    self.assertFalse(report['ready'])
                    self.assertIn(hint, text)
                    self.assertIn(pointer, text)
                else:
                    self.assertTrue(report['ready'])
                    self.assertNotIn('DSL /nodes/', text)
                self.assertEqual(report, before)
        # Mappings rebuild the query: a literal space there need not be corrected.
        node['connector']['request'] = {'url': 'https://example.invalid/?q=two words',
                                        'input_mapping': [{'from': '/input/q', 'to': '/query/q', 'required': False}]}
        report = build_workflow_preflight(draft, http_request_checks=True)
        self.assertTrue(report['ready'])
        self.assertNotIn('query string', render_workflow_preflight_text(report, local_nodes=draft['nodes']))

    def test_report_only_or_ambiguous_local_binding_does_not_guess_a_location_or_correction(self):
        draft = _example()
        node = _call(draft)
        node['connector']['request'] = {'url': 'HTTPS://private-canary.invalid/'}
        report = build_workflow_preflight(draft, http_request_checks=True)
        other = copy.deepcopy(node)
        other['connector']['id'] = 'http_assert'
        # A caller may retain a matching node for guidance without having
        # the entire DSL array from which a positional pointer can be derived.
        partial = render_workflow_preflight_text(report, local_nodes=[node])
        self.assertIn('lowercase', partial)
        self.assertNotIn('DSL /nodes/', partial)
        for nodes in ((), [other], [node, node], [other, node], [node, other]):
            text = render_workflow_preflight_text(report, local_nodes=nodes)
            self.assertIn('Review the HTTP(S) URL', text)
            self.assertNotIn('DSL /nodes/', text)
            self.assertNotIn('lowercase', text)
            self.assertNotIn('recorded Skill line', text)
            self.assertNotIn('private-canary', text)

    def test_unusable_optional_source_metadata_does_not_hide_status_or_print_source_text(self):
        draft = _unconfigured_http_workflow()
        report = build_workflow_preflight(draft, http_request_checks=True)
        node = _call(draft)
        for source in (None, 'private-source', {'kind': 'private-source', 'line': 6},
                       *({'kind': 'ordered_step', 'line': value} for value in
                         (True, -1, 0, 'private-source', 2**50))):
            node['metadata']['source'] = source
            text = render_workflow_preflight_text(report, local_nodes=draft['nodes'])
            self.assertNotIn('recorded Skill line', text)
            self.assertNotIn('private-source', text)
            self.assertIn('; http_request=missing_request', text)

    def test_remote_profile_and_cli_are_read_only_and_keep_legacy_requests(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            workflow = _unconfigured_http_workflow()
            _call(workflow)['connector']['request'] = {}
            meta = workflow['workflow']
            LocalControlPlane(config.state_dir, storage='sqlite').publish_workflow(workflow)
            runtime = RuntimeService(config)
            ready = threading.Event()
            server = threading.Thread(target=runtime.serve, kwargs={'ready_callback': lambda _: ready.set()}, daemon=True)
            server.start()
            try:
                self.assertTrue(ready.wait(3))
                url = 'http://127.0.0.1:' + str(runtime.server_address[1])
                args = (url, config.auth_token_file, meta['id'], meta['version'])
                before = runtime.control_plane.list_audit_events()
                self.assertTrue(fetch_workflow_preflight(*args)['ready'])
                self.assertTrue(fetch_workflow_preflight(*args, http_mapping_checks=True)['ready'])
                report = fetch_workflow_preflight(*args, http_request_checks=True)
                self.assertFalse(report['ready'])
                self.assertEqual(report['workflow']['status'], 'published')
                self.assertEqual(report['issues'][0]['code'], 'http_url_missing')
                stdout, stderr = StringIO(), StringIO()
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    status = main(['service-workflow-preflight', meta['id'], '--version', meta['version'],
                                   '--service-url', url, '--auth-token-file', str(config.auth_token_file),
                                   '--http-request-checks', '--format', 'text'])
                self.assertEqual((status, stderr.getvalue()), (1, ''))
                self.assertIn('Set an explicit HTTP(S) URL', stdout.getvalue())
                self.assertIn('; http_request=missing_url', stdout.getvalue())
                self.assertNotIn('recorded Skill line', stdout.getvalue())
                self.assertNotIn('DSL /nodes/', stdout.getvalue())
                self.assertEqual(runtime.control_plane.list_runs(), [])
                self.assertEqual(runtime.control_plane.list_audit_events(), before)
            finally:
                runtime.begin_shutdown()
                server.join(3)
            self.assertFalse(server.is_alive())

    def test_remote_profile_rejects_inconsistent_status_and_downgrade(self):
        from pydantic import ValidationError
        from skill2workflow.domain.reviews import RequestPreflight
        workflow = _unconfigured_http_workflow()
        workflow['workflow']['status'] = 'published'
        meta = workflow['workflow']
        valid = build_workflow_preflight(workflow, http_request_checks=True)
        args = ('http://127.0.0.1:8080', Path('unused-token'), meta['id'], meta['version'])
        invalid = [
            {**valid, 'http_requests': []},
            {**valid, 'http_requests': [{**valid['http_requests'][0], 'status': {}}]},
            {**valid, 'http_requests': [{**valid['http_requests'][0], 'url': 'private'}]},
            {**valid, 'ready': True}, {**valid, 'issues': []},
            {**valid, 'issues': [{**valid['issues'][0], 'path': ['connector', 'request', 'url']}]},
            {**valid, 'summary': {**valid['summary'], 'blocked_node_count': 0}},
            build_workflow_preflight(_example(), http_mapping_checks=True),
        ]
        for reply in invalid:
            with self.assertRaises(ValidationError):
                RequestPreflight.model_validate(reply)
            with patch('skill2workflow.service_client._post_json', return_value=reply) as request:
                with self.assertRaises(ServiceActionError):
                    fetch_workflow_preflight(*args, http_request_checks=True)
                self.assertEqual(request.call_args.args[3], {'report_version': '0.3.0'})

    def test_reviewable_binding_errors_still_block_publication_and_unrelated_dsl_errors_still_fail(self):
        for kind in ('http', 'http_assert'):
            for invalid, status in (({}, 'missing_request'), ({'request': None}, 'missing_request'),
                                    ({'request': 'private'}, 'missing_request'),
                                    ({'request': {'url': False}}, 'invalid_url'),
                                    ({'request': {'url': 'https://example.invalid', 'headers': []}}, 'invalid_metadata')):
                with self.subTest(kind=kind, invalid=invalid), TemporaryDirectory() as tmp:
                    draft = _example()
                    node = _call(draft)
                    node['connector'] = {'id': kind, **invalid}
                    if kind == 'http_assert':
                        node['connector']['assertions'] = [{'path': '/ok', 'equals': True}]
                    original = copy.deepcopy(draft)
                    report = build_workflow_preflight(draft, http_request_checks=True)
                    self.assertFalse(report['ready'])
                    self.assertEqual(report['http_requests'], [{'node_id': node['id'], 'status': status}])
                    self.assertEqual(draft, original)
                    control = LocalControlPlane(Path(tmp), storage='sqlite')
                    with self.assertRaises(ValueError):
                        control.publish_workflow(draft)
                    self.assertEqual(control.list_workflows(), [])
                    draft['entry'] = 'absent'
                    with self.assertRaises(ValueError):
                        build_workflow_preflight(draft, http_request_checks=True)
