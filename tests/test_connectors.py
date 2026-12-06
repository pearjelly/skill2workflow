import json
import httpx
import importlib.util
import os
import random
import time
import traceback
from http.server import BaseHTTPRequestHandler
from tests.support.http import LoopbackServer
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from skill2workflow.connectors import (
    CONNECTOR_MANIFEST_VERSION,
    EXTERNAL_CONNECTOR_DURABLE_FAILURE,
    EXTERNAL_CONNECTOR_EXECUTION_FAILURE,
    MAX_HTTP_HEADER_BYTES,
    MAX_HTTP_HEADER_COUNT,
    MAX_HTTP_ALLOWED_ORIGINS,
    MAX_HTTP_ORIGIN_BYTES,
    MAX_HTTP_PAYLOAD_BYTES,
    MAX_HTTP_URL_BYTES,
    MAX_EXTERNAL_CONNECTOR_RESULT_BYTES,
    ConnectorRuntime,
    ConnectorExecutionError,
    ExternalConnector,
    _timeout_seconds,
    default_connectors,
    execute_connector,
    normalize_http_allowed_origins,
    validate_connector_manifest,
)
from skill2workflow.credentials import StaticCredentialProvider


class ConnectorTests(TestCase):
    def test_oversized_repeated_query_mappings_stop_before_full_url_encoding(self):
        from urllib.parse import urlencode as real_urlencode
        value = 'private-query-canary' + 'x' * 1000
        mappings = [{'from': '/input/v', 'to': '/query/k' + str(i)} for i in range(100)]
        node = _credential_http_node('http://127.0.0.1:9/path')
        node['connector']['request']['input_mapping'] = mappings
        provider = Mock()
        with patch('skill2workflow.connectors.urlencode', wraps=real_urlencode) as encoder, \
                patch('skill2workflow.connectors._open_http_request') as transport:
            with self.assertRaisesRegex(ConnectorExecutionError, 'http connector request URL exceeds') as error:
                execute_connector(node, credential_provider=provider, context={'input': {'v': value}})
            provider.resolve.assert_not_called()
            transport.assert_not_called()
            self.assertNotIn('private-query-canary', str(error.exception))
        self.assertLess(sum(len(call.args[0]) for call in encoder.call_args_list), len(mappings))

    def test_query_mapping_url_limit_and_final_overwrite_match_runtime(self):
        base = 'http://127.0.0.1:9/path'
        node = _http_node(base, input_mapping=[{'from': '/input/v', 'to': '/query/q'}])
        count = MAX_HTTP_URL_BYTES - len(base.encode('utf-8')) - len('?q=')
        for extra in (0, 1):
            with self.subTest(extra=extra), patch('skill2workflow.connectors._open_http_request',
                                                   return_value=(200, {'Content-Type': 'application/octet-stream'}, b'{}')) as transport:
                if extra:
                    with self.assertRaisesRegex(ConnectorExecutionError, 'http connector request URL exceeds'):
                        execute_connector(node, context={'input': {'v': 'x' * (count + extra)}})
                    transport.assert_not_called()
                else:
                    result = execute_connector(node, context={'input': {'v': 'x' * count}})
                    self.assertEqual(result['status'], 'completed')
                    self.assertEqual(len(transport.call_args.kwargs['url'].encode('utf-8')), MAX_HTTP_URL_BYTES)
        node['connector']['request']['input_mapping'] = [
            {'from': '/input/large', 'to': '/query/q'}, {'from': '/input/small', 'to': '/query/q'}]
        with patch('skill2workflow.connectors._open_http_request', return_value=(200, {'Content-Type': 'application/octet-stream'}, b'{}')) as transport:
            result = execute_connector(node, context={'input': {'large': 'x' * 50000, 'small': 'ok'}})
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(transport.call_args.kwargs['url'], base + '?q=ok')

    def test_bounded_query_encoding_matches_standard_library(self):
        from urllib.parse import urlencode, urlsplit, urlunsplit
        from skill2workflow.connectors import _bounded_query_url
        parsed = urlsplit('https://example.invalid/p%20q#片段')
        cases = [[], [('name', '')], [('a b', '中文 +/?'), ('repeat', '1'), ('repeat', '2')],
                 [('~', 'line\nbreak'), ('encoded/名', '%09')]]
        rng = random.Random(91)
        cases += [[(''.join(rng.choices('a界 =/%', k=rng.randrange(8))),
                    ''.join(rng.choices('b值 +?&', k=rng.randrange(10))))
                   for _ in range(rng.randrange(8))] for _ in range(1000)]
        for parts in cases:
            with self.subTest(parts=parts):
                expected = urlunsplit((parsed.scheme, parsed.netloc, parsed.path,
                                       urlencode(parts, doseq=True), parsed.fragment))
                self.assertEqual(_bounded_query_url(parsed, parts), expected)

    def test_single_oversized_query_value_is_not_encoded(self):
        node = _http_node('http://127.0.0.1:9/', input_mapping=[{'from': '/input/v', 'to': '/query/q'}])
        with patch('skill2workflow.connectors.urlencode') as encoder, \
                patch('skill2workflow.connectors._open_http_request') as transport:
            with self.assertRaisesRegex(ConnectorExecutionError, 'http connector request URL exceeds'):
                execute_connector(node, context={'input': {'v': 'x' * (MAX_HTTP_URL_BYTES + 1)}})
            encoder.assert_not_called()
            transport.assert_not_called()

    def test_json_body_mapping_matches_legacy_across_seeded_cases(self):
        import copy
        from skill2workflow.connectors import _encode_http_request_body, _mapped_http_request, _json_pointer_set_body
        rng = random.Random(418)
        leaves = [None, False, 0, 1, 'x', [], [1], {}, {'a': 1}, {'b': {'a': 3}}, {'a': None}]
        for case in range(5000):
            static = {key: copy.deepcopy(rng.choice(leaves))
                      for key in rng.sample(['a', 'b', 'c'], rng.randrange(4))}
            values = {key: copy.deepcopy(rng.choice(leaves)) for key in ['x', 'y', 'z']}
            mappings = [{'from': '/input/' + rng.choice(['x', 'y', 'z']),
                         'to': '/body/' + '/'.join(rng.choices(['a', 'b', 'c'], k=rng.randrange(1, 4)))}
                        for _ in range(rng.randrange(1, 8))]
            before = json.dumps({'body': static, 'input': values}, ensure_ascii=False)
            expected = copy.deepcopy(static)
            try:
                for mapping in mappings:
                    value = values[mapping['from'].split('/')[-1]]
                    _json_pointer_set_body(expected, mapping['to'], copy.deepcopy(value))
                legacy = ('ok', json.dumps(expected, ensure_ascii=False))
            except ConnectorExecutionError as error:
                legacy = ('error', str(error))
            try:
                _, actual, _ = _mapped_http_request(
                    {'url': 'http://example.invalid/', 'body': static, 'input_mapping': mappings},
                    {'input': values})
                current = ('ok', _encode_http_request_body(actual).decode('utf-8'))
            except ConnectorExecutionError as error:
                current = ('error', str(error))
            self.assertEqual(current, legacy, f'case {case}')
            self.assertEqual(json.dumps({'body': static, 'input': values}, ensure_ascii=False), before, f'case {case}')

    def test_mixed_body_and_query_mapping_reaches_loopback_unchanged(self):
        server = LoopbackServer(_ConnectorRequestHandler)
        supplied = {'record': {'owner': '测试'}, 'replacement': 42, 'query': 'a b'}
        node = _http_node(server.url('/collect?existing=1'), method='POST', body={'source': 'fixture'},
                          input_mapping=[{'from': '/input/record', 'to': '/body/result'},
                                         {'from': '/input/query', 'to': '/query/search'},
                                         {'from': '/input/replacement', 'to': '/body/result/id'},
                                         {'from': '/input/absent', 'to': '/body/unused', 'required': False}])
        try:
            result = execute_connector(node, context={'input': supplied})
            self.assertEqual(result['status'], 'completed')
            self.assertEqual(len(server.requests), 1)
            self.assertEqual(server.requests[0]['path'], '/collect?existing=1&search=a+b')
            self.assertEqual(server.requests[0]['body'], {'source': 'fixture', 'result': {'owner': '测试', 'id': 42}})
            self.assertEqual(supplied, {'record': {'owner': '测试'}, 'replacement': 42, 'query': 'a b'})
        finally:
            server.close()

    def test_overwritten_large_mappings_are_not_copied_before_final_body(self):
        values = ['x'] * 100000
        mappings = ([{'from': '/input/large', 'to': '/body/k' + str(i)} for i in range(10)] +
                    [{'from': '/input/small', 'to': '/body/k' + str(i)} for i in range(10)])
        node = _http_node('http://127.0.0.1:9/', method='POST', body={}, input_mapping=mappings)
        import copy
        real_deepcopy = copy.deepcopy
        copied_values = []
        def tracked(value, *args, **kwargs):
            if value is values:
                copied_values.append(True)
            return real_deepcopy(value, *args, **kwargs)
        with patch('skill2workflow.connectors.copy.deepcopy', side_effect=tracked), \
                patch('skill2workflow.connectors._open_http_request', return_value=(200, {'Content-Type': 'application/octet-stream'}, b'{}')) as transport:
            result = execute_connector(node, context={'input': {'large': values, 'small': 'ok'}})
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(json.loads(transport.call_args.kwargs['body']), {'k' + str(i): 'ok' for i in range(10)})
        self.assertEqual(copied_values, [])

    def test_python_api_preserves_aliased_body_and_input_mapping_semantics(self):
        from skill2workflow.connectors import _mapped_http_request
        shared = {'x': 1}
        request = {'url': 'http://127.0.0.1:9/', 'body': {'a': shared, 'b': shared},
                   'input_mapping': [{'from': '/input/n', 'to': '/body/a/x'}]}
        _, body, _ = _mapped_http_request(request, {'input': {'n': 2}})
        self.assertEqual(body, {'a': {'x': 2}, 'b': {'x': 2}})
        self.assertEqual(shared, {'x': 1})
        shared = {'x': 1}
        value = {'left': shared, 'right': shared}
        request = {'url': 'http://127.0.0.1:9/', 'body': {}, 'input_mapping': [
            {'from': '/input/value', 'to': '/body/out'},
            {'from': '/input/n', 'to': '/body/out/left/x'}]}
        _, body, _ = _mapped_http_request(request, {'input': {'value': value, 'n': 2}})
        self.assertEqual(body, {'out': {'left': {'x': 2}, 'right': {'x': 2}}})
        self.assertEqual(value, {'left': {'x': 1}, 'right': {'x': 1}})

    def test_oversized_repeated_body_mapping_fails_before_copying_values(self):
        values = ['x'] * 100000
        node = _credential_http_node('http://127.0.0.1:9/not-called')
        node['connector']['request'].update({'method': 'POST', 'body': {}, 'input_mapping': [
            {'from': '/input/value', 'to': '/body/k' + str(index)} for index in range(10)]})
        provider = Mock()
        import copy
        real_deepcopy = copy.deepcopy
        copied_values = []
        def tracked(value, *args, **kwargs):
            if value is values:
                copied_values.append(True)
            return real_deepcopy(value, *args, **kwargs)
        with patch('skill2workflow.connectors.copy.deepcopy', side_effect=tracked), \
                patch('skill2workflow.connectors._open_http_request') as transport:
            with self.assertRaisesRegex(ConnectorExecutionError, 'http connector request body exceeds'):
                execute_connector(node, credential_provider=provider, context={'input': {'value': values}})
            provider.resolve.assert_not_called()
            transport.assert_not_called()
        self.assertEqual(copied_values, [])

    def test_bounded_body_mapping_preserves_overwrites_and_input_ownership(self):
        node = _http_node('http://127.0.0.1:9/', method='POST', body={'existing': {'left': 1}},
                          input_mapping=[{'from': '/input/data', 'to': '/body/a'},
                                         {'from': '/input/data', 'to': '/body/b'},
                                         {'from': '/input/value', 'to': '/body/a/nested'},
                                         {'from': '/input/value', 'to': '/body/existing/right'}])
        supplied = {'data': {'nested': {'original': True}}, 'value': 7}
        with patch('skill2workflow.connectors._open_http_request',
                   return_value=(200, {'Content-Type': 'application/octet-stream'}, b'{}')) as transport:
            result = execute_connector(node, context={'input': supplied})
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(json.loads(transport.call_args.kwargs['body']), {
            'existing': {'left': 1, 'right': 7}, 'a': {'nested': 7},
            'b': {'nested': {'original': True}}})
        self.assertEqual(supplied, {'data': {'nested': {'original': True}}, 'value': 7})

    def test_mapped_request_reuses_checked_wire_bytes_without_copying_input(self):
        import copy
        from skill2workflow.connectors import _open_http_request

        supplied = {'record': {'display': '一行\n二行', 'flags': [False, None, 2]}}
        expected = {'original': '值', 'mapped': supplied['record']}
        wire = json.dumps(expected, ensure_ascii=False, allow_nan=False).encode('utf-8')
        original_deepcopy = copy.deepcopy
        copied_inputs = []

        def track(value, *args, **kwargs):
            if value is supplied['record']:
                copied_inputs.append(value)
            return original_deepcopy(value, *args, **kwargs)

        with LoopbackServer(_ConnectorRequestHandler) as server, \
                patch('skill2workflow.connectors.copy.deepcopy', side_effect=track), \
                patch('skill2workflow.connectors._open_http_request', wraps=_open_http_request) as request:
            node = _http_node(server.url('/collect'), method='POST', body={'original': '值'},
                              input_mapping=[{'from': '/input/record', 'to': '/body/mapped'}])
            self.assertEqual(execute_connector(node, context={'input': supplied})['status'], 'completed')
            self.assertEqual(server.requests[0]['body'], expected)
            self.assertEqual(request.call_args.kwargs['body'], wire)
        self.assertEqual(copied_inputs, [])

    def test_nonfinite_mapped_body_preserves_origin_error_order_and_never_resolves_credentials(self):
        node = _credential_http_node('http://127.0.0.1:9/path')
        request = node['connector']['request']
        request['input_mapping'] = [{'from': '/input/value', 'to': '/body/mapped'}]
        provider = Mock()
        for allowed, error in (
            (['http://127.0.0.1:9'], 'request.body must be JSON serializable'),
            (['http://127.0.0.1:10'], 'request URL is not in allowed_origins'),
        ):
            request['allowed_origins'] = allowed
            with self.subTest(allowed=allowed), patch('skill2workflow.connectors._open_http_request') as send:
                with self.assertRaisesRegex(ConnectorExecutionError, error):
                    execute_connector(node, credential_provider=provider, context={'input': {'value': [float('nan')]}})
                provider.resolve.assert_not_called()
                send.assert_not_called()

    def test_mapped_body_accepts_exact_limit_and_rejects_one_more_byte(self):
        node = _http_node('http://127.0.0.1:9/', method='POST', body={},
                          input_mapping=[{'from': '/input/v', 'to': '/body/out'}])
        overhead = len(json.dumps({'out': ''}, ensure_ascii=False).encode('utf-8'))
        for extra in (0, 1):
            value = 'x' * (MAX_HTTP_PAYLOAD_BYTES - overhead + extra)
            with self.subTest(extra=extra), patch('skill2workflow.connectors._open_http_request',
                                                   return_value=(200, {'Content-Type': 'application/octet-stream'}, b'{}')) as transport:
                if extra:
                    with self.assertRaisesRegex(ConnectorExecutionError, 'http connector request body exceeds'):
                        execute_connector(node, context={'input': {'v': value}})
                    transport.assert_not_called()
                else:
                    result = execute_connector(node, context={'input': {'v': value}})
                    self.assertEqual(result['status'], 'completed')
                    self.assertEqual(len(transport.call_args.kwargs['body']), MAX_HTTP_PAYLOAD_BYTES)

    def test_bounded_body_mapping_matches_legacy_output_and_error_order(self):
        from skill2workflow.connectors import _encode_http_request_body, _mapped_http_request, _json_pointer_set_body
        cases = [
            ({'first': {'a': 1}, 'last': True}, {'v': {'k': '界\n'}, 'n': None}, [
                {'from': '/input/v', 'to': '/body/first/new~1key'},
                {'from': '/input/n', 'to': '/body/new'},
                {'from': '/input/v', 'to': '/body/new/nested'}]),
            ({}, {'v': [1, 2], 'n': 3}, [
                {'from': '/input/v', 'to': '/body/a'},
                {'from': '/input/n', 'to': '/body/a/nested'}]),
            ({'base': None}, {'v': {'a': 1}}, [
                {'from': '/input/missing', 'to': '/body/base/not-used', 'required': False},
                {'from': '/input/v', 'to': '/body/base/key'}]),
        ]
        import copy
        for static, values, mappings in cases:
            expected = copy.deepcopy(static)
            failure = None
            for mapping in mappings:
                name = mapping['from'].split('/')[-1]
                if name not in values:
                    continue
                try:
                    _json_pointer_set_body(expected, mapping['to'], copy.deepcopy(values[name]))
                except ConnectorExecutionError as error:
                    failure = str(error)
                    break
            request = {'url': 'http://127.0.0.1:9/', 'body': static, 'input_mapping': mappings}
            with self.subTest(mappings=mappings):
                if failure:
                    with self.assertRaises(ConnectorExecutionError) as actual:
                        _mapped_http_request(request, {'input': values})
                    self.assertEqual(str(actual.exception), failure)
                else:
                    _, actual, _ = _mapped_http_request(request, {'input': values})
                    self.assertEqual(_encode_http_request_body(actual), json.dumps(expected, ensure_ascii=False).encode('utf-8'))

    def test_raw_tab_in_url_is_rejected_before_query_normalization_or_credentials(self):
        for target, mappings in [('/private-canary\tpath', []),
                                 ('/path?q=private-canary\tvalue', []),
                                 ('/private-canary\tpath', [{'from': '/input/q', 'to': '/query/q'}]),
                                 ('/path?q=private-canary\tvalue', [{'from': '/input/q', 'to': '/query/q'}])]:
            node = _credential_http_node('http://127.0.0.1:9' + target)
            node['connector']['request']['input_mapping'] = mappings
            provider = Mock()
            with self.subTest(target=repr(target), mapped=bool(mappings)), \
                    patch('skill2workflow.connectors._open_http_request') as transport:
                with self.assertRaisesRegex(ConnectorExecutionError, '^http connector request metadata is invalid$') as error:
                    execute_connector(node, credential_provider=provider, context={'input': {'q': 'ok'}})
                provider.resolve.assert_not_called()
                transport.assert_not_called()
                self.assertNotIn('private-canary', str(error.exception))

    def test_tab_in_unsent_fragment_and_encoded_tab_query_remain_usable(self):
        node = _credential_http_node('http://127.0.0.1:9/path#not-sent\tfragment')
        node['connector']['request']['input_mapping'] = [{'from': '/input/q', 'to': '/query/q'}]
        provider = Mock()
        provider.resolve.return_value = 'token'
        with patch('skill2workflow.connectors._open_http_request',
                   return_value=(200, {'Content-Type': 'application/octet-stream'}, b'{}')) as transport:
            result = execute_connector(node, credential_provider=provider, context={'input': {'q': 'a\tb'}})
        self.assertEqual(result['status'], 'completed')
        self.assertIn('q=a%09b', transport.call_args.kwargs['url'])

    def test_fragment_whitespace_is_not_sent_to_a_real_loopback_receiver(self):
        with LoopbackServer(_ConnectorRequestHandler) as server:
            for fragment in ('review section', 'review\tsection', '未发送 片段'):
                with self.subTest(fragment=fragment):
                    url = server.url('/fragment-check?kind=ok#' + fragment)
                    node = _http_node(url)
                    result = execute_connector(node)
                    self.assertEqual(result['status'], 'completed')
                    self.assertEqual(server.requests[-1]['path'], '/fragment-check?kind=ok')
                    self.assertEqual(node['connector']['request']['url'], url)
            self.assertEqual(len(server.requests), 3)

    def test_raw_tab_cannot_silently_change_a_real_loopback_destination(self):
        server = LoopbackServer(_ConnectorRequestHandler)
        provider = Mock()
        provider.resolve.return_value = 'secret'
        try:
            node = _credential_http_node(server.url('/pri\tvate?item=x'))
            node['connector']['request']['input_mapping'] = [{'from': '/input/q', 'to': '/query/q'}]
            with self.assertRaisesRegex(ConnectorExecutionError, '^http connector request metadata is invalid$'):
                execute_connector(node, credential_provider=provider, context={'input': {'q': 'ok'}})
            provider.resolve.assert_not_called()
            self.assertEqual(server.requests, [])
        finally:
            server.close()

    def test_raw_tab_in_authority_is_refused_before_credentials(self):
        node = _credential_http_node('http://example.\tinvalid/path')
        provider = Mock()
        with patch('skill2workflow.connectors._open_http_request') as transport:
            with self.assertRaisesRegex(ConnectorExecutionError, '^http connector request metadata is invalid$'):
                execute_connector(node, credential_provider=provider)
            provider.resolve.assert_not_called()
            transport.assert_not_called()

    def test_unescaped_request_target_fails_before_credential_resolution(self):
        for target in ('/private-canary path', '/private-canary/界', '/path?q=private-canary value',
                       '/path?q=private-canary界', '/private-canary\x7fpath'):
            with self.subTest(target=repr(target)), \
                    patch('skill2workflow.connectors._open_http_request') as transport:
                provider = Mock()
                node = _credential_http_node('http://127.0.0.1:9' + target)
                with self.assertRaisesRegex(ConnectorExecutionError, '^http connector request metadata is invalid$') as error:
                    execute_connector(node, credential_provider=provider)
                provider.resolve.assert_not_called()
                transport.assert_not_called()
                self.assertNotIn('private-canary', str(error.exception))

    def test_query_mapping_encoding_and_percent_encoded_paths_remain_usable(self):
        node = _credential_http_node('http://127.0.0.1:9/a%20b?old=值 空#片段')
        node['connector']['request']['input_mapping'] = [{'from': '/input/q', 'to': '/query/q'}]
        provider = Mock()
        provider.resolve.return_value = 'token'
        with patch('skill2workflow.connectors._open_http_request',
                   return_value=(200, {'Content-Type': 'application/octet-stream'}, b'{}')) as transport:
            result = execute_connector(node, credential_provider=provider, context={'input': {'q': 'a b'}})
        self.assertEqual(result['status'], 'completed')
        self.assertIn('/a%20b?old=%E5%80%BC+%E7%A9%BA&q=a+b', transport.call_args.kwargs['url'])
        provider.resolve.assert_called_once()

    def test_percent_encoded_target_reaches_real_loopback_server(self):
        with LoopbackServer(_ConnectorRequestHandler) as server:
            node = _credential_http_node(server.url('/a%20b?old=值 空#片段'))
            node['connector']['request']['input_mapping'] = [{'from': '/input/q', 'to': '/query/q'}]
            result = execute_connector(node, credential_provider=StaticCredentialProvider({'demo_api_token': 'secret'}),
                                       context={'input': {'q': 'a b'}})
            self.assertEqual(result['status'], 'completed')
            self.assertEqual(server.requests[0]['path'], '/a%20b?old=%E5%80%BC+%E7%A9%BA&q=a+b')
            self.assertEqual(server.requests[0]['headers']['Authorization'], 'Bearer secret')
            self.assertNotIn('secret', json.dumps(result))

    def test_malformed_later_credential_is_rejected_before_any_resolution(self):
        invalid = [
            (None, 'connector.credentials\\[1\\] must be an object'),
            ({'target': 'body', 'name': 'X-Key', 'handle': 'other'}, 'target must be header'),
            ({'target': 'header', 'name': '', 'handle': 'other'}, 'name is required'),
            ({'target': 'header', 'name': 'X-Key', 'handle': ''}, 'handle is required'),
            ({'target': 'header', 'name': 'private-name-canary\r\nX', 'handle': 'other'},
             'request headers contain invalid characters'),
        ]
        for malformed, expected in invalid:
            node = _credential_http_node('http://127.0.0.1:9/not-called')
            node['connector']['credentials'].append(malformed)
            provider = Mock()
            provider.resolve.return_value = 'private-secret-canary'
            with self.subTest(expected=expected), patch('skill2workflow.connectors._open_http_request') as transport:
                with self.assertRaisesRegex(ConnectorExecutionError, expected) as error:
                    execute_connector(node, credential_provider=provider)
                provider.resolve.assert_not_called()
                transport.assert_not_called()
                self.assertNotIn('private-secret-canary', str(error.exception))
                self.assertNotIn('private-name-canary', str(error.exception))

    def test_valid_multiple_credentials_keep_resolution_order_and_overwrite_behavior(self):
        node = _credential_http_node('http://127.0.0.1:9/valid')
        node['connector']['credentials'].append(
            {'target': 'header', 'name': 'Authorization', 'handle': 'second', 'prefix': 'Token '})
        provider = Mock()
        provider.resolve.side_effect = ['first-secret', 'second-secret']
        with patch('skill2workflow.connectors._open_http_request',
                   return_value=(200, {'Content-Type': 'application/octet-stream'}, b'{}')) as transport:
            result = execute_connector(node, credential_provider=provider)
        self.assertEqual(result['status'], 'completed')
        self.assertEqual([call.args[0] for call in provider.resolve.call_args_list], ['demo_api_token', 'second'])
        self.assertEqual(transport.call_args.kwargs['headers']['Authorization'], 'Token second-secret')
        self.assertNotIn('second-secret', json.dumps(result))

    def test_invalid_http_body_does_not_resolve_credentials(self):
        cases = [
            ({'body': {'value': 'private-value-canary\ud800'}}, {}, 'request.body must be JSON serializable'),
            ({'body': {'value': 'x' * MAX_HTTP_PAYLOAD_BYTES}}, {}, 'request body exceeds'),
            ({'body': {}, 'input_mapping': [{'from': '/input/value', 'to': '/body/value'}]},
             {'input': {'value': 'x' * MAX_HTTP_PAYLOAD_BYTES}}, 'request body exceeds'),
        ]
        for options, context, message in cases:
            node = _credential_http_node('http://127.0.0.1:9/not-called')
            node['connector']['request'].update(options)
            with self.subTest(message=message), \
                    patch('skill2workflow.connectors._apply_http_credentials') as credentials, \
                    patch('skill2workflow.connectors._open_http_request') as transport:
                with self.assertRaisesRegex(ConnectorExecutionError, message) as error:
                    execute_connector(node, context=context)
                credentials.assert_not_called()
                transport.assert_not_called()
                self.assertNotIn('private-value-canary', str(error.exception))

    def test_valid_http_body_keeps_credential_content_type_precedence(self):
        node = _credential_http_node('http://127.0.0.1:9/valid')
        node['connector']['request'].update({'method': 'POST', 'body': {'ok': True}})
        node['connector']['credentials'][0].update({'name': 'content-type', 'prefix': ''})
        provider = Mock()
        provider.resolve.return_value = 'application/custom'
        with patch('skill2workflow.connectors._open_http_request',
                   return_value=(200, {'Content-Type': 'application/octet-stream'}, b'{}')) as transport:
            result = execute_connector(node, credential_provider=provider)
        self.assertEqual(result['status'], 'completed')
        provider.resolve.assert_called_once_with('demo_api_token')
        self.assertEqual(transport.call_args.kwargs['headers']['Content-Type'], 'application/custom')
        self.assertEqual(json.loads(transport.call_args.kwargs['body']), {'ok': True})

    def test_query_mapping_rejects_unencodable_text_without_network_or_disclosure(self):
        cases = [({'from': '/input/value', 'to': '/query/id'}, {'value': 'private-value-canary\ud800'}),
                 ({'from': '/input/value', 'to': '/query/private-key-canary\ud800'}, {'value': 'safe'})]
        for mapping, supplied in cases:
            node = _http_node('http://127.0.0.1:9/', input_mapping=[mapping])
            with self.subTest(target=mapping['to'][:16]), \
                    patch('skill2workflow.connectors._open_http_request') as transport, \
                    patch('skill2workflow.connectors._apply_http_credentials') as credentials:
                with self.assertRaisesRegex(ConnectorExecutionError, '^http connector query input mapping must be valid UTF-8$') as raised:
                    execute_connector(node, context={'input': supplied})
                transport.assert_not_called()
                credentials.assert_not_called()
                formatted = ''.join(traceback.format_exception(type(raised.exception), raised.exception,
                                                               raised.exception.__traceback__))
                self.assertNotIn('private-value-canary', formatted)
                self.assertNotIn('private-key-canary', formatted)

    def test_array_mapping_indices_match_preflight_without_unbounded_conversion(self):
        cases = [('0' * 5000, True), ('9' * 5000, False), ('²', False),
                 ('٠١', True), ('01', True), ('-1', False)]
        for token, present in cases:
            node = _http_node('http://127.0.0.1:9/', method='POST', body={}, input_mapping=[
                {'from': '/input/items/' + token, 'to': '/body/item', 'required': True}])
            with self.subTest(token=token[:4], length=len(token)):
                if present:
                    response = (200, {'Content-Type': 'application/octet-stream'}, b'{}')
                    with patch('skill2workflow.connectors._open_http_request', return_value=response) as transport:
                        result = execute_connector(node, context={'input': {'items': ['private-value', 'private-value']}})
                    self.assertEqual(result['status'], 'completed')
                    self.assertEqual(json.loads(transport.call_args.kwargs['body']), {'item': 'private-value'})
                else:
                    with patch('skill2workflow.connectors._open_http_request') as transport:
                        with self.assertRaisesRegex(ConnectorExecutionError, 'required input mapping value missing') as raised:
                            execute_connector(node, context={'input': {'items': ['private-value', 'private-value']}})
                    transport.assert_not_called()
                    self.assertNotIn('private-value', str(raised.exception))

        mapping = {'from': '/input/items/²', 'to': '/body/item', 'required': True}
        node = _http_node('http://127.0.0.1:9/', method='POST', body={}, input_mapping=[mapping])
        with patch('skill2workflow.connectors._open_http_request', return_value=(200, {'Content-Type': 'application/octet-stream'}, b'{}')) as transport:
            execute_connector(node, context={'input': {'items': {'²': 'private-value'}}})
        self.assertEqual(json.loads(transport.call_args.kwargs['body']), {'item': 'private-value'})
        mapping['required'] = False
        with patch('skill2workflow.connectors._open_http_request', return_value=(200, {'Content-Type': 'application/octet-stream'}, b'{}')) as transport:
            execute_connector(node, context={'input': {'items': ['private-value']}})
        self.assertEqual(json.loads(transport.call_args.kwargs['body']), {})

    def test_default_connector_manifests_follow_extension_contract(self):
        for manifest in default_connectors():
            with self.subTest(connector=manifest["id"]):
                self.assertEqual(validate_connector_manifest(manifest), [])
                self.assertEqual(manifest["manifest_version"], CONNECTOR_MANIFEST_VERSION)
                self.assertIn("execution_contract", manifest)
                self.assertIn("credential_contract", manifest)
                self.assertIn("audit_contract", manifest)

    def test_validate_connector_manifest_reports_contract_gaps(self):
        errors = validate_connector_manifest(
            {
                "id": "",
                "kind": "http",
                "status": "active",
                "node_types": "tool_call",
                "config_schema": [],
                "execution_contract": {"mode": "dynamic"},
                "credential_contract": {"supports_handles": "yes"},
                "audit_contract": {"value_policy": ""},
            }
        )

        self.assertIn("manifest_version must be skill2workflow-connector-0.1.0", errors)
        self.assertIn("id is required", errors)
        self.assertIn("node_types must be a non-empty list", errors)
        self.assertIn("config_schema must be an object", errors)
        self.assertIn("execution_contract.mode must be built_in or external", errors)
        self.assertIn("credential_contract.supports_handles must be a boolean", errors)
        self.assertIn("audit_contract.value_policy is required", errors)

    def test_connector_runtime_requires_explicit_external_registration(self):
        runtime = ConnectorRuntime()

        self.assertEqual([manifest["id"] for manifest in runtime.list_connectors()], ["manual", "http", "http_assert"])

        fixture = _load_local_echo_fixture()
        self.assertEqual(validate_connector_manifest(fixture.MANIFEST), [])
        external_runtime = ConnectorRuntime([ExternalConnector(fixture.MANIFEST, fixture.execute)])

        self.assertEqual(
            [manifest["id"] for manifest in external_runtime.list_connectors()],
            ["manual", "http", "http_assert", "local_echo"],
        )
        self.assertEqual([manifest["id"] for manifest in default_connectors()], ["manual", "http", "http_assert"])

    def test_manifest_declared_metadata_policy_is_bounded_and_exposed(self):
        fixture = _load_local_echo_fixture()
        manifest = json.loads(json.dumps(fixture.MANIFEST))
        manifest["audit_contract"]["durable_metadata"] = {
            "string_enums": {"region": ["cn", "us"]},
            "booleans": ["request_id_present"],
            "lists": ["safe_keys"],
        }

        self.assertEqual(validate_connector_manifest(manifest), [])
        runtime = ConnectorRuntime([ExternalConnector(manifest, fixture.execute)])
        policy = runtime.external_durable_metadata_policy("local_echo")
        self.assertEqual(policy["string_enums"]["region"], frozenset({"cn", "us"}))
        self.assertEqual(policy["booleans"], {"request_id_present"})
        self.assertEqual(policy["lists"], {"safe_keys"})

    def test_manifest_declared_metadata_policy_rejects_unsafe_shape(self):
        fixture = _load_local_echo_fixture()
        manifest = json.loads(json.dumps(fixture.MANIFEST))
        manifest["audit_contract"]["durable_metadata"] = {
            "string_enums": {"bad field": ["ok"]},
            "booleans": ["region"],
            "lists": ["region"],
            "unknown": [],
        }

        errors = validate_connector_manifest(manifest)

        self.assertTrue(any("unsupported sections" in error for error in errors))
        self.assertTrue(any("invalid field name" in error for error in errors))
        self.assertTrue(any("duplicate field names" in error for error in errors))

    def test_explicit_external_connector_executes_normalized_result_without_secret(self):
        fixture = _load_local_echo_fixture()
        runtime = ConnectorRuntime([ExternalConnector(fixture.MANIFEST, fixture.execute)])

        result = runtime.execute_connector(
            _local_echo_node(handle="demo_api_token"),
            credential_provider=StaticCredentialProvider({"demo_api_token": "secret-token"}),
            context={"input": {"customer_id": "customer_123"}},
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["connector"], {"id": "local_echo", "kind": "local_echo"})
        self.assertEqual(result["output"]["body_keys"], ["customer_id", "source"])
        self.assertEqual(result["credentials"], {"status": "resolved", "handles": ["demo_api_token"]})
        self.assertEqual(result["input_mapping"], {"status": "applied", "input_keys": ["customer_id"]})
        self.assertNotIn("secret-token", json.dumps(result))
        self.assertNotIn("customer_123", json.dumps(result))

    def test_external_connector_missing_credential_fails_before_completion(self):
        fixture = _load_local_echo_fixture()
        runtime = ConnectorRuntime([ExternalConnector(fixture.MANIFEST, fixture.execute)])

        with self.assertRaisesRegex(ConnectorExecutionError, "credential handle not found: missing_token"):
            runtime.execute_connector(
                _local_echo_node(handle="missing_token"),
                context={"input": {"customer_id": "customer_123"}},
            )

    def test_external_connector_rejects_oversized_normalized_result(self):
        fixture = _load_local_echo_fixture()

        def execute(_binding, credential_provider=None, context=None):
            return {
                "status": "completed",
                "connector": {"id": "local_echo", "kind": "local_echo"},
                "output": {"payload": "x" * MAX_EXTERNAL_CONNECTOR_RESULT_BYTES},
            }

        runtime = ConnectorRuntime([ExternalConnector(fixture.MANIFEST, execute)])

        with self.assertRaisesRegex(
            ConnectorExecutionError,
            f"external connector result exceeds {MAX_EXTERNAL_CONNECTOR_RESULT_BYTES} bytes",
        ):
            runtime.execute_connector(_local_echo_node())

    def test_external_connector_rejects_non_json_normalized_result(self):
        fixture = _load_local_echo_fixture()

        def execute(_binding, credential_provider=None, context=None):
            return {
                "status": "completed",
                "connector": {"id": "local_echo", "kind": "local_echo"},
                "output": {"not_json": object()},
            }

        runtime = ConnectorRuntime([ExternalConnector(fixture.MANIFEST, execute)])

        with self.assertRaisesRegex(
            ConnectorExecutionError,
            "external connector result must be JSON serializable",
        ):
            runtime.execute_connector(_local_echo_node())

    def test_external_connector_normalizes_unexpected_executor_failures(self):
        fixture = _load_local_echo_fixture()
        private_marker = "private-provider-detail-should-not-leak"

        def execute(_binding, credential_provider=None, context=None):
            raise RuntimeError(f"provider request failed: {private_marker}")

        runtime = ConnectorRuntime([ExternalConnector(fixture.MANIFEST, execute)])

        with self.assertRaisesRegex(
            ConnectorExecutionError,
            f"^{EXTERNAL_CONNECTOR_EXECUTION_FAILURE}$",
        ) as raised:
            runtime.execute_connector(_local_echo_node())
        self.assertNotIn(private_marker, str(raised.exception))

    def test_external_connector_direct_failed_result_keeps_immediate_contract(self):
        fixture = _load_local_echo_fixture()
        private_marker = "provider-detail-visible-to-direct-caller"

        def execute(_binding, credential_provider=None, context=None):
            return {
                "status": "failed",
                "connector": {"id": "local_echo", "kind": "local_echo"},
                "error": private_marker,
                "output": {},
            }

        runtime = ConnectorRuntime([ExternalConnector(fixture.MANIFEST, execute)])
        result = runtime.execute_connector(_local_echo_node())

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"], private_marker)
        self.assertNotEqual(EXTERNAL_CONNECTOR_DURABLE_FAILURE, result["error"])

    def test_external_connector_direct_metadata_keeps_immediate_contract(self):
        fixture = _load_local_echo_fixture()
        private_marker = "provider-payload-visible-to-direct-caller"

        def execute(_binding, credential_provider=None, context=None):
            return {
                "status": "completed",
                "connector": {"id": "local_echo", "kind": "local_echo"},
                "output": {"provider_message": private_marker},
                "audit": {"raw_provider_message": private_marker},
                "input_mapping": {
                    "status": "applied",
                    "input_keys": [private_marker],
                },
                "credentials": {
                    "status": "resolved",
                    "handles": [private_marker],
                },
            }

        runtime = ConnectorRuntime([ExternalConnector(fixture.MANIFEST, execute)])
        result = runtime.execute_connector(_local_echo_node())

        self.assertEqual(result["output"]["provider_message"], private_marker)
        self.assertEqual(result["audit"]["raw_provider_message"], private_marker)
        self.assertEqual(result["input_mapping"]["input_keys"], [private_marker])
        self.assertEqual(result["credentials"]["handles"], [private_marker])

    def test_http_connector_sends_method_headers_json_body_and_normalizes_response(self):
        with LoopbackServer(_ConnectorRequestHandler) as server:
            result = execute_connector(
                _http_node(
                    server.url("/success"),
                    method="PUT",
                    headers={"X-Workflow": "approval", "X-Attempt": 3},
                    body={"account_id": "acct_123"},
                    timeout_ms=1200,
                )
            )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["connector"], {"id": "http", "kind": "http"})
        self.assertEqual(result["output"]["status_code"], 201)
        self.assertEqual(json.loads(result["output"]["body"]), {"ok": True})

        request = server.requests[0]
        self.assertEqual(request["method"], "PUT")
        self.assertEqual(request["path"], "/success")
        self.assertEqual(request["body"], {"account_id": "acct_123"})
        self.assertEqual(request["headers"]["X-Workflow"], "approval")
        self.assertEqual(request["headers"]["X-Attempt"], "3")
        self.assertEqual(request["headers"]["Content-Type"], "application/json")

    def test_http_connector_metadata_response_discards_body_and_headers(self):
        with LoopbackServer(_ConnectorRequestHandler) as server:
            result = execute_connector(
                _http_node(server.url("/success"), response_mode="metadata")
            )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(
            result["output"],
            {
                "status_code": 201,
                "header_count": 4,
                "body_bytes": len(json.dumps({"ok": True}).encode("utf-8")),
                "body_discarded": True,
            },
        )
        self.assertNotIn("ok", json.dumps(result))

    def test_http_connector_metadata_response_preserves_error_status_without_body(self):
        with LoopbackServer(_ConnectorRequestHandler) as server:
            result = execute_connector(
                _http_node(server.url("/fail"), response_mode="metadata")
            )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"], "HTTP 503")
        self.assertEqual(result["output"]["status_code"], 503)
        self.assertTrue(result["output"]["body_discarded"])
        self.assertNotIn("unavailable", json.dumps(result))

    def test_http_connector_rejects_unknown_response_mode_before_network_call(self):
        with patch("skill2workflow.connectors._open_http_request") as urlopen:
            with self.assertRaisesRegex(
                ConnectorExecutionError,
                "request.response_mode must be full or metadata",
            ):
                execute_connector(
                    _http_node(
                        "http://127.0.0.1:1/not-called",
                        response_mode="raw",
                    )
                )
        urlopen.assert_not_called()

    def test_http_connector_maps_context_input_into_body_without_mutating_binding(self):
        server = LoopbackServer(_ConnectorRequestHandler)
        node = _http_node(
            server.url("/success"),
            method="POST",
            body={"source": "static"},
            input_mapping=[
                {"from": "/input/customer_id", "to": "/body/customer_id", "required": True},
                {"from": "/input/account/tier", "to": "/body/account/tier", "required": True},
            ],
        )

        try:
            result = execute_connector(
                node,
                context={
                    "input": {
                        "customer_id": "customer_123",
                        "account": {"tier": "gold"},
                    }
                },
            )
        finally:
            server.close()

        self.assertEqual(result["status"], "completed")
        self.assertEqual(
            server.requests[0]["body"],
            {
                "source": "static",
                "customer_id": "customer_123",
                "account": {"tier": "gold"},
            },
        )
        self.assertEqual(result["input_mapping"], {"status": "applied", "input_keys": ["account", "customer_id"]})
        self.assertEqual(node["connector"]["request"]["body"], {"source": "static"})

    def test_http_connector_maps_scalar_context_input_into_query_without_mutating_binding(self):
        server = LoopbackServer(_ConnectorRequestHandler)
        node = _http_node(
            server.url("/success?existing=1"),
            method="GET",
            input_mapping=[
                {"from": "/input/existing", "to": "/query/existing", "required": True},
                {"from": "/input/customer_id", "to": "/query/customer_id", "required": True},
                {"from": "/input/page", "to": "/query/page", "required": True},
                {"from": "/input/active", "to": "/query/active", "required": True},
            ],
        )

        try:
            result = execute_connector(
                node,
                context={
                    "input": {
                        "existing": 2,
                        "customer_id": "customer 123",
                        "page": 2,
                        "active": True,
                    }
                },
            )
        finally:
            server.close()

        self.assertEqual(result["status"], "completed")
        self.assertEqual(
            server.requests[0]["path"],
            "/success?existing=2&customer_id=customer+123&page=2&active=true",
        )
        self.assertEqual(
            result["input_mapping"],
            {"status": "applied", "input_keys": ["active", "customer_id", "existing", "page"]},
        )
        self.assertEqual(node["connector"]["request"]["url"], server.url("/success?existing=1"))

    def test_http_connector_rejects_non_scalar_query_mapping_value_before_network_call(self):
        with LoopbackServer(_ConnectorRequestHandler) as server:
            with self.assertRaisesRegex(
                ConnectorExecutionError,
                "query input mapping value must be a string, number, or boolean",
            ):
                execute_connector(
                    _http_node(
                        server.url("/success"),
                        input_mapping=[
                            {"from": "/input/filter", "to": "/query/filter", "required": True}
                        ],
                    ),
                    context={"input": {"filter": {"status": "open"}}},
                )

        self.assertEqual(server.requests, [])

    def test_http_connector_rejects_nested_query_mapping_target(self):
        with self.assertRaisesRegex(
            ConnectorExecutionError,
            "to must be /query/<name>",
        ):
            execute_connector(
                _http_node(
                    "http://127.0.0.1:1/not-called",
                    input_mapping=[
                        {"from": "/input/customer_id", "to": "/query/filter/customer_id", "required": True}
                    ],
                ),
                context={"input": {"customer_id": "customer_123"}},
            )

    def test_http_connector_rejects_malformed_query_mapping_url(self):
        with self.assertRaisesRegex(
            ConnectorExecutionError,
            "http connector request.url is invalid",
        ):
            execute_connector(
                _http_node(
                    "http://[invalid",
                    input_mapping=[
                        {"from": "/input/page", "to": "/query/page", "required": True}
                    ],
                ),
                context={"input": {"page": 2}},
            )

    def test_http_connector_missing_required_input_mapping_fails_before_network_call(self):
        with LoopbackServer(_ConnectorRequestHandler) as server:
            with self.assertRaisesRegex(ConnectorExecutionError, "required input mapping value missing: /input/customer_id"):
                execute_connector(
                    _http_node(
                        server.url("/success"),
                        method="POST",
                        body={"source": "static"},
                        input_mapping=[
                            {"from": "/input/customer_id", "to": "/body/customer_id", "required": True}
                        ],
                    ),
                    context={"input": {}},
                )

        self.assertEqual(server.requests, [])

    def test_http_connector_optional_missing_input_mapping_keeps_static_body(self):
        with LoopbackServer(_ConnectorRequestHandler) as server:
            result = execute_connector(
                _http_node(
                    server.url("/success"),
                    method="POST",
                    body={"source": "static"},
                    input_mapping=[
                        {"from": "/input/customer_id", "to": "/body/customer_id", "required": False}
                    ],
                ),
                context={"input": {}},
            )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["input_mapping"], {"status": "skipped", "input_keys": []})
        self.assertEqual(server.requests[0]["body"], {"source": "static"})

    def test_http_connector_returns_failed_result_for_http_error_response(self):
        with LoopbackServer(_ConnectorRequestHandler) as server:
            result = execute_connector(_http_node(server.url("/fail"), method="POST", body={"ok": False}))

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["connector"], {"id": "http", "kind": "http"})
        self.assertEqual(result["output"]["status_code"], 503)
        self.assertEqual(json.loads(result["output"]["body"]), {"error": "unavailable"})
        self.assertEqual(result["error"], "HTTP 503")

    def test_http_connector_closes_bounded_streams_for_success_and_error_statuses(self):
        class Chunks(httpx.AsyncByteStream):
            def __init__(self, chunks):
                self.chunks = chunks
                self.closed = False

            async def __aiter__(self):
                for chunk in self.chunks:
                    yield chunk

            async def aclose(self):
                self.closed = True

        encoded = "界界ok".encode()
        for status in (200, 404, 503):
            for mode in ("full", "metadata"):
                for body, diagnostic in ((encoded, None), (encoded + b"x", "body exceeds 8 bytes"),
                                         (b"\xff", "body must be valid UTF-8")):
                    with self.subTest(status=status, mode=mode, diagnostic=diagnostic):
                        stream = Chunks([body[:3], body[3:]])
                        reply = httpx.Response(status, headers={"X-Case": "test"}, stream=stream)
                        node = _http_node("https://example.test/stream", response_mode=mode)
                        with patch("httpx.AsyncClient.send", return_value=reply), patch(
                                "skill2workflow.connectors.MAX_HTTP_PAYLOAD_BYTES", 8):
                            if diagnostic:
                                with self.assertRaisesRegex(ConnectorExecutionError, diagnostic):
                                    execute_connector(node)
                            else:
                                result = execute_connector(node)
                                self.assertEqual(result["status"], "completed" if status == 200 else "failed")
                                self.assertEqual(result.get("error"), None if status == 200 else f"HTTP {status}")
                                expected = ({"body": body.decode(), "headers": {"X-Case": "test"}} if mode == "full"
                                            else {"body_bytes": len(body), "body_discarded": True, "header_count": 1})
                                self.assertEqual(result["output"], {"status_code": status, **expected})
                        self.assertTrue(stream.closed)

    def test_http_connector_rejects_missing_request_and_invalid_url_before_network_call(self):
        cases = [
            ({"id": "http", "kind": "http"}, "requires connector.request"),
            (
                {"id": "http", "kind": "http", "request": {"url": "ftp://example.test/file"}},
                "request.url must be http:// or https://",
            ),
            (
                {"id": "http", "kind": "http", "request": {"method": "GET"}},
                "request.url must be http:// or https://",
            ),
        ]

        for binding, pattern in cases:
            with self.subTest(binding=binding):
                with self.assertRaisesRegex(ConnectorExecutionError, pattern):
                    execute_connector({"id": "call_api", "type": "tool_call", "connector": binding})

    def test_http_connector_normalizes_invalid_request_metadata_before_network_call(self):
        cases = [
            ({"headers": {"X-Bad": "ok\r\nInjected: yes"}}, "headers contain invalid characters"),
            ({"url": "http://127.0.0.1:bad-port/not-called"}, "request.url is invalid"),
            ({"method": "bad method"}, "request.method is invalid"),
        ]

        for overrides, pattern in cases:
            request = {"url": "http://127.0.0.1:1/not-called"}
            request.update(overrides)
            with self.subTest(overrides=overrides):
                with patch("skill2workflow.connectors._open_http_request") as opener:
                    with self.assertRaisesRegex(ConnectorExecutionError, pattern):
                        execute_connector(
                            {
                                "id": "call_api",
                                "type": "tool_call",
                                "connector": {"id": "http", "kind": "http", "request": request},
                            }
                        )
                opener.assert_not_called()

    def test_http_connector_rejects_oversized_request_metadata_before_network_call(self):
        cases = [
            (
                {"url": "http://127.0.0.1:1/" + ("x" * MAX_HTTP_URL_BYTES)},
                f"request URL exceeds {MAX_HTTP_URL_BYTES} bytes",
            ),
            (
                {"headers": {f"X-{index}": "value" for index in range(MAX_HTTP_HEADER_COUNT + 1)}},
                f"request headers exceed {MAX_HTTP_HEADER_COUNT} entries",
            ),
            (
                {"headers": {"X-Large": "x" * MAX_HTTP_HEADER_BYTES}},
                f"request headers exceed {MAX_HTTP_HEADER_BYTES} bytes",
            ),
        ]

        for overrides, pattern in cases:
            request = {"url": "http://127.0.0.1:1/not-called"}
            request.update(overrides)
            with self.subTest(pattern=pattern):
                with patch("skill2workflow.connectors._open_http_request") as opener:
                    with self.assertRaisesRegex(ConnectorExecutionError, pattern):
                        execute_connector(
                            {
                                "id": "call_api",
                                "type": "tool_call",
                                "connector": {"id": "http", "kind": "http", "request": request},
                            }
                        )
                opener.assert_not_called()

    def test_wire_invalid_static_host_and_header_fail_before_credentials_and_transport(self):
        cases = (
            ("http://private-host canary.invalid/", {}),
            ("http://private-host%20canary.invalid/", {}),
            ("http://private-host.invalid%3A65536/", {}),
            ("http://\u200d.private-host-canary.invalid/", {}),
            ("http://\u4f8b.private-host-canary.invalid/", {}),
            ("http://127.0.0.1:9/", {"X-Example": "private-header-canary \u4e2d"}),
            ("http://127.0.0.1:9/", {"Authorization": "old", "authorization": "private-header-canary \u4e2d"}),
        )
        for index, (url, headers) in enumerate(cases):
            with self.subTest(case=index):
                node = _credential_http_node(url)
                node["connector"]["request"]["headers"] = headers
                provider = Mock()
                with patch("skill2workflow.connectors._open_http_request") as transport, \
                        patch("socket.getaddrinfo") as dns, patch("socket.create_connection") as connect:
                    with self.assertRaisesRegex(ConnectorExecutionError,
                                                "^http connector request metadata is invalid$") as error:
                        execute_connector(node, credential_provider=provider)
                provider.resolve.assert_not_called()
                transport.assert_not_called()
                dns.assert_not_called()
                connect.assert_not_called()
                detail = "".join(traceback.format_exception(type(error.exception), error.exception,
                                                            error.exception.__traceback__))
                self.assertNotIn("private-", detail)

    def test_wire_header_check_preserves_replacements_casing_order_and_latin1(self):
        with LoopbackServer(_ConnectorRequestHandler) as server:
            for name in ("Authorization", "authorization"):
                with self.subTest(name=name):
                    node = _credential_http_node(server.url("/success"))
                    node["connector"]["request"]["headers"] = {
                        name: "\u4e2d", "X-Comment": "caf\u00e9", "X-Fold": "\u4e2d", "x-fold": "effective",
                        "Connection": "\u4e2d",
                    }
                    provider = Mock()
                    provider.resolve.return_value = "test-token"
                    result = execute_connector(node, credential_provider=provider)
                    self.assertEqual(result["status"], "completed")
                    sent = server.requests[-1]["headers"]
                    self.assertEqual(sent["Authorization"], "Bearer test-token")
                    self.assertEqual(sent["X-Comment"], "caf\u00e9")
                    self.assertEqual(sent["X-Fold"], "effective")
                    self.assertEqual(sent["Connection"], "close")
                    provider.resolve.assert_called_once_with("demo_api_token")

    def test_wire_invalid_resolved_header_is_redacted_and_not_sent(self):
        node = _credential_http_node("http://127.0.0.1:9/")
        provider = Mock()
        provider.resolve.return_value = "private-token-canary \u4e2d"
        with patch("skill2workflow.connectors._open_http_request") as transport:
            with self.assertRaisesRegex(ConnectorExecutionError, "^http connector request metadata is invalid$") as error:
                execute_connector(node, credential_provider=provider)
        provider.resolve.assert_called_once_with("demo_api_token")
        transport.assert_not_called()
        detail = "".join(traceback.format_exception(type(error.exception), error.exception,
                                                    error.exception.__traceback__))
        self.assertNotIn("private-token-canary", detail)

    def test_http_connector_rejects_non_json_body_before_network_call(self):
        with self.assertRaisesRegex(
            ConnectorExecutionError,
            "^http connector request.body must be JSON serializable$",
        ):
            execute_connector(
                _http_node(
                    "http://127.0.0.1:1/not-called",
                    method="POST",
                    body={"not_json": object()},
                )
            )

        # An unpaired surrogate fails while encoding the JSON string, after
        # json.dumps has already accepted the value.  It must use the same
        # fixed message rather than exposing the encoding exception.
        with self.assertRaisesRegex(
            ConnectorExecutionError,
            "^http connector request.body must be JSON serializable$",
        ):
            execute_connector(
                _http_node(
                    "http://127.0.0.1:1/not-called",
                    method="POST",
                    body={"private": "\ud800"},
                )
            )

    def test_http_connector_rejects_oversized_request_body_before_network_call(self):
        oversized_body = {"payload": "x" * MAX_HTTP_PAYLOAD_BYTES}

        with self.assertRaisesRegex(
            ConnectorExecutionError,
            f"http connector request body exceeds {MAX_HTTP_PAYLOAD_BYTES} bytes",
        ):
            execute_connector(
                _http_node(
                    "http://127.0.0.1:1/not-called",
                    method="POST",
                    body=oversized_body,
                )
            )

    def test_http_connector_resolves_header_credentials_without_returning_secret(self):
        with LoopbackServer(_ConnectorRequestHandler) as server:
            result = execute_connector(
                _credential_http_node(server.url("/success")),
                credential_provider=StaticCredentialProvider({"demo_api_token": "secret-token"}),
            )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(server.requests[0]["headers"]["Authorization"], "Bearer secret-token")
        self.assertNotIn("secret-token", json.dumps(result))

    def test_http_connector_rejects_redirect_before_replaying_credentials(self):
        target = LoopbackServer(_ConnectorRequestHandler)
        redirect = LoopbackServer(_RedirectConnectorRequestHandler, target_url=target.url("/success"))

        try:
            with self.assertRaisesRegex(
                ConnectorExecutionError,
                "http connector redirects are disabled",
            ):
                execute_connector(
                    _credential_http_node(redirect.url("/redirect")),
                    credential_provider=StaticCredentialProvider({"demo_api_token": "secret-token"}),
                )
        finally:
            redirect.close()
            target.close()

        self.assertEqual(target.requests, [])

    def test_http_connector_ignores_ambient_proxy_for_credentialed_request(self):
        target = LoopbackServer(_ConnectorRequestHandler)
        proxy = LoopbackServer(_ProxyConnectorRequestHandler)
        proxy_url = proxy.url()
        proxy_environment = {
            "http_proxy": proxy_url,
            "https_proxy": proxy_url,
            "HTTP_PROXY": proxy_url,
            "HTTPS_PROXY": proxy_url,
            "all_proxy": proxy_url,
            "ALL_PROXY": proxy_url,
            "no_proxy": "",
            "NO_PROXY": "",
        }

        try:
            with patch.dict(os.environ, proxy_environment):
                result = execute_connector(
                    _credential_http_node(target.url("/success")),
                    credential_provider=StaticCredentialProvider({"demo_api_token": "secret-token"}),
                )
        finally:
            proxy.close()
            target.close()

        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(target.requests), 1)
        self.assertEqual(target.requests[0]["headers"]["Authorization"], "Bearer secret-token")
        self.assertEqual(proxy.requests, [])

    def test_http_connector_enforces_exact_origin_allowlist_before_credentials(self):
        with LoopbackServer(_ConnectorRequestHandler) as server:
            result = execute_connector(
                _credential_http_node(server.url("/success")) | {
                    "connector": {
                        "id": "http",
                        "kind": "http",
                        "request": {
                            "url": server.url("/success"),
                            "allowed_origins": [server.url()],
                        },
                        "credentials": [
                            {
                                "target": "header",
                                "name": "Authorization",
                                "handle": "demo_api_token",
                                "prefix": "Bearer ",
                            }
                        ],
                    }
                },
                credential_provider=StaticCredentialProvider({"demo_api_token": "secret-token"}),
            )
            self.assertEqual(result["status"], "completed")
            self.assertEqual(server.requests[0]["headers"]["Authorization"], "Bearer secret-token")

            server.requests.clear()
            disallowed = _credential_http_node(server.url("/success"), handle="missing_token")
            disallowed["connector"]["request"]["allowed_origins"] = ["https://api.example.com"]
            with self.assertRaisesRegex(
                ConnectorExecutionError,
                "http connector request URL is not in allowed_origins",
            ):
                execute_connector(disallowed)
            self.assertEqual(server.requests, [])

            malformed = _http_node(server.url("/success"))
            malformed["connector"]["request"]["allowed_origins"] = ["https://api.example.com/path"]
            with self.assertRaisesRegex(ConnectorExecutionError, "must not contain a path"):
                execute_connector(malformed)

            oversized = _http_node(server.url("/success"))
            oversized["connector"]["request"]["allowed_origins"] = [
                server.url()
            ] * (MAX_HTTP_ALLOWED_ORIGINS + 1)
            with self.assertRaisesRegex(ConnectorExecutionError, "allowed_origins exceeds"):
                execute_connector(oversized)

    def test_connector_runtime_enforces_service_origin_upper_bound_before_credentials(self):
        server = LoopbackServer(_ConnectorRequestHandler)
        runtime = ConnectorRuntime(http_allowed_origins=[server.url()])

        try:
            result = runtime.execute_connector(
                _http_node(server.url("/success")),
            )
            self.assertEqual(result["status"], "completed")
            self.assertEqual(len(server.requests), 1)

            server.requests.clear()
            disallowed = _credential_http_node(
                "https://api.example.com/secret",
                handle="missing_token",
            )
            with self.assertRaisesRegex(
                ConnectorExecutionError,
                "http connector request URL is not in service http_allowed_origins",
            ):
                runtime.execute_connector(disallowed)
            self.assertEqual(server.requests, [])

            workflow_mismatch = _http_node(server.url("/success"))
            workflow_mismatch["connector"]["request"]["allowed_origins"] = [
                "https://api.example.com"
            ]
            with self.assertRaisesRegex(
                ConnectorExecutionError,
                "http connector request URL is not in allowed_origins",
            ):
                runtime.execute_connector(workflow_mismatch)
            self.assertEqual(server.requests, [])
        finally:
            server.close()

    def test_mapped_destination_shares_review_and_execution_origin_checks(self):
        from urllib.parse import urlsplit
        from skill2workflow.preflight import _http_request_status
        with LoopbackServer(_ConnectorRequestHandler) as server:
            origin = server.url()
            runtime = ConnectorRuntime(http_allowed_origins=[origin])
            self.assertIs(type(runtime.http_allowed_origins), tuple)
            url = server.url("/read")
            node = _http_node(url)
            request = node["connector"]["request"]
            request.update(
                allowed_origins=[origin + "/"],
                input_mapping=[{"from": "/input/v", "to": "/query/q"}],
            )
            calls = []

            def parse(value, *args, **kwargs):
                calls.append(value)
                return urlsplit(value, *args, **kwargs)

            with patch("skill2workflow.connectors.urlsplit", side_effect=parse), \
                    patch("skill2workflow.http_assertions.urlsplit", side_effect=parse):
                self.assertEqual(_http_request_status(node["connector"], runtime.http_allowed_origins), "configured")
                result = runtime.execute_connector(node, context={"input": {"v": "example"}})
            self.assertEqual(result["status"], "completed")
            self.assertEqual([r["path"] for r in server.requests], ["/read?q=example"])
            self.assertEqual(calls.count(origin), 2, "both entry points must validate the raw service policy")
            self.assertEqual(calls.count(origin + "/"), 2, "both entry points must validate the raw workflow policy")
            self.assertEqual(calls.count(url), 2, "each entry point should parse the fixed target once")
            self.assertEqual(calls.count(url + "?q=example"), 1, "execution should check the final mapped target once")

            for bad_policy, expected in (
                ([origin, origin + "/config"], "http connector request.allowed_origins[1] must not contain a path, query, or fragment"),
                (["http://localhost"], "http connector request URL is not in allowed_origins"),
            ):
                with self.subTest(policy=bad_policy):
                    request["allowed_origins"] = bad_policy
                    self.assertEqual(_http_request_status(node["connector"], runtime.http_allowed_origins), "workflow_origin_blocked")
                    with self.assertRaises(ConnectorExecutionError) as raised:
                        runtime.execute_connector(node, context={"input": {"v": "example"}})
                    self.assertEqual(str(raised.exception), expected)
            # Replacing the operator policy through the SDK still validates raw
            # tuples completely and takes precedence over the invalid workflow policy.
            runtime.http_allowed_origins = (origin, origin + "/config")
            self.assertEqual(_http_request_status(node["connector"], runtime.http_allowed_origins), "service_origin_blocked")
            with self.assertRaises(ConnectorExecutionError) as raised:
                runtime.execute_connector(node, context={"input": {"v": "example"}})
            self.assertEqual(str(raised.exception), "service runtime.http_allowed_origins[1] must not contain a path, query, or fragment")
            self.assertEqual(len(server.requests), 1)

    def test_runtime_preserves_use_time_limit_for_expanding_canonical_origin(self):
        # A configuration entry fits the input limit but Unicode lowercase
        # expands its canonical spelling. Report the original use-site error.
        origin = "http://" + "İ" * ((MAX_HTTP_ORIGIN_BYTES - 7) // 2)
        runtime = ConnectorRuntime(http_allowed_origins=[origin])
        with self.assertRaises(ConnectorExecutionError) as raised:
            runtime.execute_connector(_http_node("http://127.0.0.1/read"))
        self.assertEqual(str(raised.exception), f"service runtime.http_allowed_origins[0] exceeds {MAX_HTTP_ORIGIN_BYTES} bytes")

    def test_origin_allowlists_admit_long_targets_without_relaxing_either_boundary(self):
        with LoopbackServer(_ConnectorRequestHandler) as server:
            origin = server.url()
            runtime = ConnectorRuntime(http_allowed_origins=[origin])
            static_path = '/read/' + 'x' * (MAX_HTTP_ORIGIN_BYTES + 100)
            static = _http_node(server.url(static_path))
            static['connector']['request']['allowed_origins'] = [origin]
            self.assertEqual(runtime.execute_connector(static)['status'], 'completed')
            self.assertEqual(server.requests[-1]['path'], static_path)

            prefix = origin + '/read?q='
            exact = 'x' * (MAX_HTTP_URL_BYTES - len(prefix))
            mapped = _credential_http_node(origin + '/read')
            mapped['connector']['request'].update(
                allowed_origins=[origin], input_mapping=[{'from': '/input/value', 'to': '/query/q'}],
            )
            provider = Mock()
            provider.resolve.return_value = 'fixture-value'
            result = runtime.execute_connector(mapped, credential_provider=provider, context={'input': {'value': exact}})
            self.assertEqual(result['status'], 'completed')
            self.assertEqual(server.requests[-1]['path'], '/read?q=' + exact)
            provider.resolve.assert_called_once_with('demo_api_token')
            provider.reset_mock()
            with patch('skill2workflow.connectors._open_http_request') as transport:
                with self.assertRaisesRegex(ConnectorExecutionError, f'request URL exceeds {MAX_HTTP_URL_BYTES} bytes'):
                    runtime.execute_connector(mapped, credential_provider=provider, context={'input': {'value': exact + 'x'}})
                oversized_origin = _credential_http_node('http://' + 'x' * MAX_HTTP_ORIGIN_BYTES + '/read')
                with self.assertRaisesRegex(ConnectorExecutionError, f'origin exceeds {MAX_HTTP_ORIGIN_BYTES} bytes'):
                    runtime.execute_connector(oversized_origin, credential_provider=provider)
                for denied_policy in (
                    'http://127.0.0.1',
                    origin.replace('http://', 'https://'),
                    origin.replace('127.0.0.1', 'localhost'),
                ):
                    denied_runtime = ConnectorRuntime(http_allowed_origins=[denied_policy])
                    with self.assertRaisesRegex(ConnectorExecutionError, 'request URL is not in service http_allowed_origins'):
                        denied_runtime.execute_connector(mapped, credential_provider=provider, context={'input': {'value': exact}})
                mapped['connector']['request']['allowed_origins'] = ['http://127.0.0.1']
                with self.assertRaisesRegex(ConnectorExecutionError, 'request URL is not in allowed_origins'):
                    runtime.execute_connector(mapped, credential_provider=provider, context={'input': {'value': exact}})
                transport.assert_not_called()
            provider.resolve.assert_not_called()
            self.assertEqual(len(server.requests), 2)

    def test_service_origin_policy_normalizes_and_rejects_ambiguous_values(self):
        self.assertEqual(
            normalize_http_allowed_origins(
                ["HTTPS://Example.com:443", "http://[::1]:80"]
            ),
            ("https://example.com", "http://[::1]"),
        )
        with self.assertRaisesRegex(ValueError, "must not contain duplicate origins"):
            normalize_http_allowed_origins(["https://example.com", "https://EXAMPLE.com/"])
        with self.assertRaisesRegex(ValueError, "must not contain a path"):
            normalize_http_allowed_origins(["https://example.com/api"])
        prefix = "https://"
        exact = prefix + "x" * (MAX_HTTP_ORIGIN_BYTES - len(prefix))
        self.assertEqual(normalize_http_allowed_origins([exact]), (exact,))
        with self.assertRaisesRegex(ValueError, f"exceeds {MAX_HTTP_ORIGIN_BYTES} bytes"):
            normalize_http_allowed_origins([exact + "x"])

    def test_http_connector_missing_credential_fails_before_network_call(self):
        with self.assertRaisesRegex(ConnectorExecutionError, "credential handle not found: missing_token"):
            execute_connector(_credential_http_node("http://127.0.0.1:1/not-called", handle="missing_token"))

    def test_http_connector_normalizes_transport_failures_without_leaking_details(self):
        private_marker = "private-target-detail-should-not-leak"
        failures = [
            (httpx.ConnectError(f"connection failed for {private_marker}"), "http connector request failed"),
            (OSError(f"socket failed for {private_marker}"), "http connector request failed"),
            (TimeoutError(f"timeout while contacting {private_marker}"), "http connector timed out"),
            (httpx.ReadTimeout(f"timeout while contacting {private_marker}"), "http connector timed out"),
        ]
        for failure, expected in failures:
            with self.subTest(expected=expected, failure=type(failure).__name__):
                with patch("skill2workflow.adapters.http.request_bytes", side_effect=failure):
                    with self.assertRaisesRegex(ConnectorExecutionError, f"^{expected}$") as raised:
                        execute_connector(_http_node("https://provider.example.test/private"))
                self.assertNotIn(private_marker, str(raised.exception))

    def test_http_protocol_and_invalid_url_errors_are_value_free(self):
        private_marker = 'private-url-canary'
        url = 'http://127.0.0.1:9/' + private_marker + ' unescaped'
        with patch('socket.create_connection') as connect:
            with self.assertRaisesRegex(ConnectorExecutionError, '^http connector request metadata is invalid$') as raised:
                execute_connector(_http_node(url))
            connect.assert_not_called()
        self.assertNotIn(private_marker, str(raised.exception))
        self.assertNotIn(private_marker, ''.join(traceback.format_exception(type(raised.exception), raised.exception,
                                                                           raised.exception.__traceback__)))
        with patch('skill2workflow.adapters.http.request_bytes',
                   side_effect=httpx.RemoteProtocolError('private-provider-canary')):
            with self.assertRaisesRegex(ConnectorExecutionError, '^http connector request failed$') as raised:
                execute_connector(_http_node('http://127.0.0.1:9/'))
        self.assertNotIn('private-provider-canary', str(raised.exception))

    def test_malformed_provider_status_is_a_value_free_connector_failure(self):
        class MalformedHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.connection.sendall(b'private-provider-canary\r\n\r\n')
                self.close_connection = True

            def log_message(self, *args):
                pass

        with LoopbackServer(MalformedHandler) as server:
            url = server.url("/")
            with self.assertRaisesRegex(ConnectorExecutionError, '^http connector request failed$') as raised:
                execute_connector(_http_node(url))
            details = ''.join(traceback.format_exception(type(raised.exception), raised.exception,
                                                         raised.exception.__traceback__))
            self.assertNotIn('private-provider-canary', details)

    def test_hostname_encoding_error_is_a_value_free_failure(self):
        private_marker = 'private-host-canary'
        with patch('socket.getaddrinfo', side_effect=UnicodeError(private_marker)) as resolve:
            with self.assertRaisesRegex(ConnectorExecutionError, '^http connector request metadata is invalid$') as raised:
                execute_connector(_http_node('http://example.invalid/'))
            resolve.assert_called_once()
        details = ''.join(traceback.format_exception(type(raised.exception), raised.exception,
                                                     raised.exception.__traceback__))
        self.assertNotIn(private_marker, details)

    def test_http_connector_timeout_becomes_connector_execution_error(self):
        with LoopbackServer(_ConnectorRequestHandler) as server:
            with self.assertRaisesRegex(ConnectorExecutionError, "timed out|timeout"):
                execute_connector(_http_node(server.url("/slow"), timeout_ms=20))

    def test_timeout_seconds_converts_positive_milliseconds_and_defaults_invalid_values(self):
        self.assertEqual(_timeout_seconds(2500), 2.5)
        self.assertEqual(_timeout_seconds(500), 0.5)
        self.assertEqual(_timeout_seconds(0), 5.0)
        self.assertEqual(_timeout_seconds(-100), 5.0)
        self.assertEqual(_timeout_seconds("2000"), 5.0)


def _http_node(
    url,
    method="GET",
    headers=None,
    body=None,
    timeout_ms=500,
    input_mapping=None,
    response_mode=None,
):
    request = {
        "method": method,
        "url": url,
        "headers": headers or {},
        "timeout_ms": timeout_ms,
    }
    if body is not None:
        request["body"] = body
    if input_mapping is not None:
        request["input_mapping"] = input_mapping
    if response_mode is not None:
        request["response_mode"] = response_mode
    return {
        "id": "call_api",
        "type": "tool_call",
        "connector": {"id": "http", "kind": "http", "request": request},
    }


def _credential_http_node(url, handle="demo_api_token"):
    node = _http_node(url)
    node["connector"]["credentials"] = [
        {
            "target": "header",
            "name": "Authorization",
            "handle": handle,
            "prefix": "Bearer ",
        }
    ]
    return node


def _local_echo_node(handle="demo_api_token"):
    return {
        "id": "call_echo",
        "type": "tool_call",
        "connector": {
            "id": "local_echo",
            "kind": "local_echo",
            "request": {
                "body": {"source": "connector-test"},
                "input_mapping": [
                    {"from": "/input/customer_id", "to": "/body/customer_id", "required": True},
                ],
            },
            "credentials": [
                {
                    "target": "header",
                    "name": "Authorization",
                    "handle": handle,
                    "prefix": "Bearer ",
                }
            ],
        },
    }


def _load_local_echo_fixture():
    path = Path(__file__).resolve().parents[1] / "examples" / "connectors" / "local_echo_connector.py"
    spec = importlib.util.spec_from_file_location("local_echo_connector", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _ConnectorRequestHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(length).decode("utf-8")
        body = json.loads(raw_body) if raw_body else None
        self.server.requests.append(
            {
                "method": self.command,
                "path": self.path,
                "headers": dict(self.headers.items()),
                "body": body,
            }
        )

        if self.path == "/slow":
            time.sleep(0.25)
            self._send_json(200, {"ok": True})
            return

        if self.path == "/fail":
            self._send_json(503, {"error": "unavailable"})
            return

        self._send_json(201, {"ok": True})

    do_PUT = do_POST = do_GET

    def _send_json(self, status_code, payload):
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            return

    def log_message(self, format, *args):
        return


class _RedirectConnectorRequestHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(302)
        self.send_header("Location", self.server.target_url)
        self.end_headers()

    def log_message(self, format, *args):
        return


class _ProxyConnectorRequestHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.requests.append({"method": self.command, "path": self.path})
        raw = b"ambient proxy should not receive connector requests"
        self.send_response(502)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, format, *args):
        return
