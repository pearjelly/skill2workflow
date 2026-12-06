import json
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from skill2workflow.cli import main
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.quickstart import initialize_quickstart_workspace


def write_skill(parent, mappings, schema=None):
    source = parent / 'preview.SKILL.md'
    declaration = '' if schema is None else '<!-- skill2workflow: input_schema ' + json.dumps(schema) + ' -->\n'
    request = {'url': 'https://example.invalid/tasks', 'method': 'POST', 'input_mapping': mappings}
    source.write_text('---\nname: readiness-preview\n---\n' + declaration + '## Steps\n'
                      '1. Review <!-- skill2workflow: human_gate -->\n'
                      '2. Submit <!-- skill2workflow: http ' + json.dumps({'request': request}) + ' -->\n'
                      '3. Deliver\n', encoding='utf-8')
    return source


class QuickstartPreviewTests(TestCase):
    def test_preview_locates_a_required_mapping_even_when_the_schema_field_is_optional(self):
        from skill2workflow.quickstart import preview_quickstart_text

        with TemporaryDirectory() as tmp, patch('skill2workflow.connectors._open_http_request') as send:
            parent = Path(tmp)
            source = write_skill(parent, [{'from': '/input/active', 'to': '/query/active'}],
                                 {'type': 'object', 'properties': {'active': {'type': 'boolean'}}})
            root = parent / 'workspace'
            blocked, text = preview_quickstart_text(root, skill_path=source)
            self.assertFalse(blocked['ready'])
            self.assertEqual(blocked['input']['status'], 'valid')
            self.assertIn('mapping #1 at "/active". Expected: true or false.', text)
            self.assertNotIn('/active', json.dumps(blocked))
            ready, text = preview_quickstart_text(root, skill_path=source, trigger_input={'active': False})
            self.assertTrue(ready['ready'])
            self.assertNotIn('Provide the input', text)
            self.assertFalse(root.exists())
            send.assert_not_called()

    def test_preview_and_initial_gate_keep_large_integer_input_exact_without_a_request(self):
        amount = 10**400 + 7
        schema = {'type': 'object', 'properties': {'amount': {'type': 'number'}}, 'required': ['amount']}
        with TemporaryDirectory() as tmp:
            parent = Path(tmp)
            source = write_skill(parent, [{'from': '/input/amount', 'to': '/body/amount'}], schema)
            root = parent / 'workspace'
            options = {'skill_path': source, 'trigger_input': {'amount': amount}, 'port': 0}
            token = Mock(return_value='q' * 48)
            with patch('skill2workflow.connectors._open_http_request') as transport, \
                    patch('skill2workflow.connectors._apply_http_credentials') as credentials:
                with patch('skill2workflow.quickstart.RecurringScheduleStore') as scheduling:
                    report = initialize_quickstart_workspace(root, dry_run=True, token_factory=token, **options)
                scheduling.assert_not_called()
                self.assertTrue(report['ready'])
                self.assertNotIn(str(amount), json.dumps(report))
                self.assertFalse(root.exists())
                token.assert_not_called()
                handoff = initialize_quickstart_workspace(root, token_factory=token, **options)
                self.assertEqual(handoff['run_status'], 'waiting')
                self.assertNotIn(str(amount), json.dumps(handoff))
                run = LocalControlPlane(root / 'state', storage='sqlite').get_run(handoff['run_id'])
                saved = run['context']['input']['amount']
                self.assertIs(type(saved), int)
                self.assertEqual(saved, amount)
                token.assert_called_once()
                transport.assert_not_called()
                credentials.assert_not_called()

    def test_static_http_request_defects_are_refused_before_preview_or_provisioning(self):
        url = 'https://private-endpoint-canary.invalid/tasks'
        origins = ['https://private-policy-canary.invalid']
        cases = (
            ('http', {'request': {'url': url, 'allowed_origins': origins}}, 'not allowed by allowed_origins'),
            ('http_assert', {'request': {'url': url, 'allowed_origins': origins},
                             'assertions': [{'path': '/ok', 'equals': True}]}, 'not allowed by allowed_origins'),
            ('http', {'request': {'url': url, 'headers': {'X-Review': 'private-header-canary-界'}}},
             'request metadata cannot be sent'),
        )
        for annotation, config, reason in cases:
            with self.subTest(annotation=annotation, reason=reason), TemporaryDirectory() as tmp:
                parent = Path(tmp)
                source = parent / 'private-source.SKILL.md'
                source.write_text('## Steps\n1. Review <!-- skill2workflow: human_gate -->\n'
                                  '2. Check <!-- skill2workflow: ' + annotation + ' ' + json.dumps(config) + ' -->\n',
                                  encoding='utf-8')
                root = parent / 'workspace'
                token = Mock()
                with patch('skill2workflow.connectors._open_http_request') as transport, \
                        patch('skill2workflow.connectors._apply_http_credentials') as credentials:
                    for dry_run in (False, True):
                        with self.subTest(dry_run=dry_run):
                            with self.assertRaisesRegex(ValueError, reason + r'.*\(workflow node 3\)') as refused:
                                initialize_quickstart_workspace(root, skill_path=source, dry_run=dry_run,
                                                                token_factory=token)
                            field = '/allowed_origins' if 'allowed_origins' in config['request'] else ''
                            self.assertIn(f'Source field: /nodes/2/connector/request{field} (recorded Skill line 3).',
                                          str(refused.exception))
                            self.assertNotIn('private-', str(refused.exception))
                            self.assertNotIn(tmp, str(refused.exception))
                            self.assertFalse(root.exists())
                    token.assert_not_called()
                    transport.assert_not_called()
                    credentials.assert_not_called()

    def test_cli_refuses_origin_conflict_and_corrected_skill_keeps_legacy_preview(self):
        with TemporaryDirectory() as tmp:
            parent = Path(tmp)
            source = parent / 'SKILL.md'
            root = parent / 'workspace'
            request = {'url': 'https://private-endpoint-canary.invalid:443/tasks',
                       'headers': {'X-Review': 'private-header-canary-界'}}
            # This exact-key binding can replace the unsendable literal. The
            # preview checks the descriptor, not the unresolved credential.
            config = {'request': request, 'credentials': [
                {'target': 'header', 'name': 'X-Review', 'handle': 'private-handle-canary'},
            ]}
            args = ['quickstart', '--root', str(root), '--skill', str(source), '--dry-run']
            for origin in ('https://private-policy-canary.invalid', 'https://private-endpoint-canary.invalid'):
                request['allowed_origins'] = [origin]
                source.write_text('## Steps\n1. Review <!-- skill2workflow: human_gate -->\n'
                                  '2. Submit <!-- skill2workflow: http ' + json.dumps(config) + ' -->\n',
                                  encoding='utf-8')
                stdout, stderr = StringIO(), StringIO()
                with self.subTest(origin=origin), redirect_stdout(stdout), redirect_stderr(stderr), \
                        patch('skill2workflow.connectors._apply_http_credentials') as credentials:
                    status = main(args)
                credentials.assert_not_called()
                self.assertNotIn('private-', stdout.getvalue() + stderr.getvalue())
                self.assertNotIn(tmp, stdout.getvalue() + stderr.getvalue())
                self.assertFalse(root.exists())
                if origin.startswith('https://private-policy'):
                    self.assertEqual(status, 1)
                    self.assertEqual(stdout.getvalue(), '')
                    self.assertIn('not allowed by allowed_origins', stderr.getvalue())
                else:
                    self.assertEqual((status, stderr.getvalue()), (0, ''))
                    report = json.loads(stdout.getvalue())
                    self.assertTrue(report['ready'])
                    self.assertEqual(report['schema_version'], 'skill2workflow-workflow-preflight-0.1.0')
                    self.assertNotIn('http_requests', report)

    def test_oversized_mapped_query_is_refused_before_workspace(self):
        from skill2workflow.connectors import MAX_HTTP_URL_BYTES
        with TemporaryDirectory(prefix='private-path-canary-') as temporary:
            parent = Path(temporary)
            source = write_skill(parent, [{'from': '/input/v', 'to': '/query/value'}])
            token = Mock(return_value='q' * 48)
            with patch('skill2workflow.connectors._open_http_request') as transport:
                for dry_run in (False, True):
                    with self.subTest(dry_run=dry_run):
                        with self.assertRaisesRegex(ValueError, 'quickstart HTTP request URL exceeds 16384 bytes') as error:
                            initialize_quickstart_workspace(parent / 'workspace', skill_path=source,
                                                            trigger_input={'v': 'private-canary' + 'x' * MAX_HTTP_URL_BYTES},
                                                            dry_run=dry_run, token_factory=token)
                        self.assertNotIn('private-canary', str(error.exception))
                        self.assertNotIn(temporary, str(error.exception))
                        self.assertFalse((parent / 'workspace').exists())
                token.assert_not_called()
                transport.assert_not_called()

    def test_quickstart_query_size_uses_final_overwrite(self):
        mappings = [{'from': '/input/large', 'to': '/query/value'},
                    {'from': '/input/small', 'to': '/query/value'}]
        with TemporaryDirectory() as temporary:
            parent = Path(temporary)
            source = write_skill(parent, mappings)
            report = initialize_quickstart_workspace(parent / 'workspace', skill_path=source,
                                                    trigger_input={'large': 'x' * 50000, 'small': 'ok'}, dry_run=True)
            self.assertTrue(report['ready'])
            self.assertFalse((parent / 'workspace').exists())

    def test_http_assertion_oversized_query_refuses_before_workspace(self):
        from skill2workflow.connectors import MAX_HTTP_URL_BYTES
        with TemporaryDirectory() as temporary:
            parent = Path(temporary)
            source = parent / 'SKILL.md'
            config = {'request': {'url': 'https://example.invalid/check',
                                  'input_mapping': [{'from': '/input/v', 'to': '/query/q'}]},
                      'assertions': [{'path': '/ok', 'equals': True}]}
            source.write_text('## Steps\n1. Review <!-- skill2workflow: human_gate -->\n'
                              '2. Check <!-- skill2workflow: http_assert ' + json.dumps(config) + ' -->\n')
            for dry_run in (False, True):
                with self.subTest(dry_run=dry_run):
                    with self.assertRaisesRegex(ValueError, 'quickstart HTTP request URL exceeds'):
                        initialize_quickstart_workspace(parent / 'workspace', skill_path=source,
                                                        trigger_input={'v': '界' * MAX_HTTP_URL_BYTES}, dry_run=dry_run)
                    self.assertFalse((parent / 'workspace').exists())

    def test_unescaped_http_path_is_refused_before_preview_or_workspace(self):
        with TemporaryDirectory(prefix='private-path-canary-') as temporary:
            parent = Path(temporary)
            source = parent / 'SKILL.md'
            config = {'request': {'url': 'https://example.invalid/private-url-canary path'}}
            source.write_text('## Steps\n1. Review <!-- skill2workflow: human_gate -->\n'
                              '2. Submit <!-- skill2workflow: http ' + json.dumps(config) + ' -->\n')
            token = Mock(return_value='q' * 48)
            with patch('skill2workflow.connectors._open_http_request') as transport:
                for dry_run in (False, True):
                    with self.subTest(dry_run=dry_run):
                        with self.assertRaisesRegex(ValueError, '^Invalid Skill step annotation$') as error:
                            initialize_quickstart_workspace(parent / 'workspace', skill_path=source,
                                                            dry_run=dry_run, token_factory=token)
                        self.assertNotIn('private-url-canary', str(error.exception))
                        self.assertFalse((parent / 'workspace').exists())
                token.assert_not_called()
                transport.assert_not_called()

    def test_oversized_mapped_body_is_refused_before_workspace_or_credentials(self):
        mappings = [{'from': '/input/v', 'to': '/body/first'},
                    {'from': '/input/v', 'to': '/body/second'}]
        with TemporaryDirectory(prefix='private-path-canary-') as temporary:
            parent = Path(temporary)
            source = write_skill(parent, mappings)
            token = Mock(return_value='q' * 48)
            supplied = {'v': 'private-value-canary' + '界' * 180000}
            with patch('skill2workflow.connectors._open_http_request') as transport, \
                    patch('skill2workflow.connectors._apply_http_credentials') as credentials:
                for dry_run in (False, True):
                    with self.subTest(dry_run=dry_run):
                        with self.assertRaisesRegex(ValueError, 'quickstart HTTP request body exceeds 1048576 bytes') as error:
                            initialize_quickstart_workspace(parent / 'workspace', skill_path=source,
                                                            trigger_input=supplied, dry_run=dry_run, token_factory=token)
                        self.assertNotIn('private-value-canary', str(error.exception))
                        self.assertNotIn(temporary, str(error.exception))
                        self.assertFalse((parent / 'workspace').exists())
                token.assert_not_called()
                transport.assert_not_called()
                credentials.assert_not_called()

    def test_body_mapping_size_limit_matches_runtime_json_bytes(self):
        from skill2workflow.connectors import MAX_HTTP_PAYLOAD_BYTES
        with TemporaryDirectory() as temporary:
            parent = Path(temporary)
            source = write_skill(parent, [{'from': '/input/v', 'to': '/body/out'}])
            length = MAX_HTTP_PAYLOAD_BYTES - len(json.dumps({'out': ''}, ensure_ascii=False).encode('utf-8'))
            for extra in (0, 1):
                value = 'x' * (length + extra)
                self.assertEqual(len(json.dumps({'out': value}, ensure_ascii=False).encode('utf-8')),
                                 MAX_HTTP_PAYLOAD_BYTES + extra)
                if extra == 0:
                    report = initialize_quickstart_workspace(parent / 'workspace', skill_path=source,
                                                            trigger_input={'v': value}, dry_run=True)
                    self.assertTrue(report['ready'])
                else:
                    with self.assertRaisesRegex(ValueError, 'quickstart HTTP request body exceeds'):
                        initialize_quickstart_workspace(parent / 'workspace', skill_path=source,
                                                        trigger_input={'v': value}, dry_run=True)
                self.assertFalse((parent / 'workspace').exists())

    def test_cli_refuses_oversized_mapped_body_without_disclosing_input(self):
        with TemporaryDirectory(prefix='private-path-canary-') as temporary:
            parent = Path(temporary)
            source = write_skill(parent, [{'from': '/input/v', 'to': '/body/first'},
                                          {'from': '/input/v', 'to': '/body/second'}])
            input_path = parent / 'input.json'
            input_path.write_text(json.dumps({'v': 'private-value-canary' + 'x' * 550000}))
            for dry_run in (False, True):
                stdout, stderr = StringIO(), StringIO()
                args = ['quickstart', '--root', str(parent / 'workspace'), '--skill', str(source),
                        '--input', str(input_path)] + (['--dry-run'] if dry_run else [])
                with self.subTest(dry_run=dry_run), redirect_stdout(stdout), redirect_stderr(stderr):
                    self.assertEqual(main(args), 1)
                self.assertEqual(stdout.getvalue(), '')
                self.assertIn('quickstart HTTP request body exceeds 1048576 bytes', stderr.getvalue())
                self.assertNotIn('private-value-canary', stderr.getvalue())
                self.assertNotIn(temporary, stderr.getvalue())
                self.assertFalse((parent / 'workspace').exists())

    def test_body_size_check_uses_final_overwrites_not_intermediate_values(self):
        mappings = [{'from': '/input/large', 'to': '/body/value'},
                    {'from': '/input/small', 'to': '/body/value'},
                    {'from': '/input/small', 'to': '/body/second'}]
        with TemporaryDirectory() as temporary:
            parent = Path(temporary)
            source = write_skill(parent, mappings)
            supplied = {'large': 'x' * 900000, 'small': 'ok'}
            report = initialize_quickstart_workspace(parent / 'workspace', skill_path=source,
                                                    trigger_input=supplied, dry_run=True)
            self.assertTrue(report['ready'])
            self.assertEqual(len(supplied['large']), 900000)

    def test_body_overlay_json_matches_runtime_serialization(self):
        from skill2workflow.connectors import _BodyMappingOverlay, _body_overlay_json_chunks, _mapped_http_request
        body = {'first': {'unchanged': '值\n'}, 'existing': 0, 'last': [1, True, None]}
        mappings = [{'from': '/input/a', 'to': '/body/first/new~1key'},
                    {'from': '/input/b', 'to': '/body/existing'},
                    {'from': '/input/c', 'to': '/body/added'},
                    {'from': '/input/a', 'to': '/body/added/nested'}]
        values = {'a': '界"\\\n', 'b': [False, 1.5], 'c': {'prior': None}}
        request = {'url': 'https://example.invalid', 'body': body, 'input_mapping': mappings}
        _, runtime_body, _ = _mapped_http_request(request, {'input': values})
        overlay = _BodyMappingOverlay(body)
        for mapping in mappings:
            tokens = [part.replace('~1', '/').replace('~0', '~') for part in mapping['to'].split('/')[2:]]
            self.assertTrue(overlay.set(tokens, values[mapping['from'].split('/')[-1]]))
        self.assertEqual(''.join(_body_overlay_json_chunks(overlay)),
                         json.dumps(runtime_body, ensure_ascii=False))
        self.assertEqual(values['c'], {'prior': None})
        self.assertEqual(body['existing'], 0)

    def test_review_checks_size_without_materializing_a_sendable_request_body(self):
        from skill2workflow.preflight import _http_mapping_failure
        from skill2workflow.quickstart import _require_http_mapping_values
        request = {"url": "https://example.invalid", "input_mapping": [{"from": "/input/x", "to": "/body/x"}]}
        workflow = {"nodes": [{"connector": {"id": "http", "request": request}}]}
        with patch("skill2workflow.connectors._materialize_body_overlay", side_effect=AssertionError):
            self.assertEqual(_http_mapping_failure(request, {"x": [1, 2]}), (None, None))
            _require_http_mapping_values(workflow, {"x": [1, 2]})

    def test_oversized_body_size_check_stops_before_serializing_all_repeated_values(self):
        from skill2workflow.quickstart import _require_http_mapping_values
        value = 'x' * 300000
        mappings = [{'from': '/input/v', 'to': '/body/k' + str(i)} for i in range(1000)]
        workflow = {'nodes': [{'connector': {'id': 'http', 'request': {'input_mapping': mappings}}}]}
        dumps = json.dumps
        with patch('skill2workflow.quickstart.json.dumps', wraps=dumps) as serialized:
            with self.assertRaisesRegex(ValueError, 'quickstart HTTP request body exceeds'):
                _require_http_mapping_values(workflow, {'v': value})
        copies = sum(call.args[0] is value for call in serialized.call_args_list)
        self.assertGreater(copies, 0)
        self.assertLessEqual(copies, 4)

    def test_body_mapping_parent_conflicts_are_refused_before_workspace(self):
        cases = [
            ([{'from': '/input/first', 'to': '/body/order'},
              {'from': '/input/second', 'to': '/body/order/id'}],
             {'first': 'private-value-canary', 'second': 7}),
            ([{'from': '/input/first', 'to': '/body/a~1b'},
              {'from': '/input/second', 'to': '/body/a~1b/~0key'}],
             {'first': [1], 'second': 7}),
        ]
        with TemporaryDirectory(prefix='private-path-canary-') as temporary:
            parent = Path(temporary)
            token = Mock(return_value='q' * 48)
            with patch('skill2workflow.connectors._open_http_request') as transport:
                for mappings, value in cases:
                    source = write_skill(parent, mappings)
                    for dry_run in (False, True):
                        with self.subTest(dry_run=dry_run, parent_type=type(value['first']).__name__):
                            with self.assertRaisesRegex(ValueError, 'body mapping target parent must be an object') as error:
                                initialize_quickstart_workspace(parent / 'workspace', skill_path=source,
                                                                trigger_input=value, dry_run=dry_run,
                                                                token_factory=token)
                            self.assertIn('mapping 2). Source field: /nodes/2/connector/request/input_mapping/1 '
                                          '(recorded Skill line 6).', str(error.exception))
                            self.assertNotIn('/input/second', str(error.exception))
                            self.assertNotIn(mappings[1]['to'], str(error.exception))
                            self.assertNotIn('private-value-canary', str(error.exception))
                            self.assertNotIn(temporary, str(error.exception))
                            self.assertFalse((parent / 'workspace').exists())
                token.assert_not_called()
                transport.assert_not_called()

    def test_body_mapping_preview_matches_runtime_overwrites_without_mutating_input(self):
        mappings = [{'from': '/input/first', 'to': '/body/record'},
                    {'from': '/input/second', 'to': '/body/record/id'},
                    {'from': '/input/third', 'to': '/body/record/id'},
                    {'from': '/input/missing', 'to': '/body/record/id/deeper', 'required': False}]
        supplied = {'first': {'old': 1}, 'second': 'one', 'third': None}
        with TemporaryDirectory() as temporary:
            parent = Path(temporary)
            source = write_skill(parent, mappings)
            report = initialize_quickstart_workspace(parent / 'workspace', skill_path=source,
                                                    trigger_input=supplied, dry_run=True)
            self.assertTrue(report['ready'])
            self.assertEqual(supplied, {'first': {'old': 1}, 'second': 'one', 'third': None})
            self.assertFalse((parent / 'workspace').exists())

    def test_cli_refuses_static_body_parent_conflict_without_private_values(self):
        with TemporaryDirectory(prefix='private-path-canary-') as temporary:
            parent = Path(temporary)
            source, input_path = parent / 'SKILL.md', parent / 'input.json'
            config = {'request': {'url': 'https://example.invalid', 'method': 'POST',
                                  'body': {'target': 'private-static-canary'},
                                  'input_mapping': [{'from': '/input/id', 'to': '/body/target/id'}]}}
            source.write_text('## Steps\n1. Review <!-- skill2workflow: human_gate -->\n'
                              '2. Submit <!-- skill2workflow: http ' + json.dumps(config) + ' -->\n')
            input_path.write_text(json.dumps({'id': 'private-input-canary'}))
            for dry_run in (False, True):
                stdout, stderr = StringIO(), StringIO()
                args = ['quickstart', '--root', str(parent / 'workspace'), '--skill', str(source),
                        '--input', str(input_path)] + (['--dry-run'] if dry_run else [])
                with self.subTest(dry_run=dry_run), redirect_stdout(stdout), redirect_stderr(stderr):
                    self.assertEqual(main(args), 1)
                self.assertEqual(stdout.getvalue(), '')
                self.assertIn('body mapping target parent must be an object', stderr.getvalue())
                for private in ('private-static-canary', 'private-input-canary', temporary):
                    self.assertNotIn(private, stderr.getvalue())
                self.assertFalse((parent / 'workspace').exists())

    def test_valid_nested_body_mapping_executes_only_after_approval(self):
        class Response(BytesIO):
            status, headers = 200, {}
        mappings = [{'from': '/input/container', 'to': '/body/record'},
                    {'from': '/input/id', 'to': '/body/record/id'}]
        supplied = {'container': {'original': 'value'}, 'id': 42}
        with TemporaryDirectory() as temporary, patch(
                'skill2workflow.connectors._open_http_request', return_value=Response(b'{}')) as transport:
            parent = Path(temporary)
            source = write_skill(parent, mappings)
            result = initialize_quickstart_workspace(parent / 'workspace', port=0, skill_path=source,
                                                    trigger_input=supplied, token_factory=lambda: 'q' * 48)
            self.assertEqual(result['run_status'], 'waiting')
            transport.assert_not_called()
            state = LocalControlPlane(parent / 'workspace' / 'state', storage='sqlite').resume_published_run(result['run_id'])
            self.assertEqual(state['status'], 'completed')
            self.assertEqual(json.loads(transport.call_args.args[0].data),
                             {'record': {'original': 'value', 'id': 42}})
            self.assertEqual(supplied, {'container': {'original': 'value'}, 'id': 42})

    def test_body_mapping_preview_matches_runtime_across_nested_overwrites(self):
        from skill2workflow.connectors import ConnectorExecutionError, _mapped_http_request
        from skill2workflow.quickstart import _require_http_mapping_values
        cases = [
            ({'a': 4}, [{'from': '/input/v', 'to': '/body/a/b'}], {'v': 1}),
            ({'a': None}, [{'from': '/input/v', 'to': '/body/a/b'}], {'v': 1}),
            ({}, [{'from': '/input/a', 'to': '/body/x'},
                  {'from': '/input/b', 'to': '/body/x/k'}], {'a': None, 'b': 1}),
            ({}, [{'from': '/input/a', 'to': '/body/x'},
                  {'from': '/input/b', 'to': '/body/x/k'}], {'a': ['v'], 'b': 1}),
            ({}, [{'from': '/input/a', 'to': '/body/x'},
                  {'from': '/input/a', 'to': '/body/y'},
                  {'from': '/input/b', 'to': '/body/x/k'},
                  {'from': '/input/b', 'to': '/body/y/k/z'}], {'a': {'k': {}}, 'b': 1}),
            ({'a/b': {'~key': 1}}, [{'from': '/input/v', 'to': '/body/a~1b/~0key/x'}], {'v': 1}),
        ]
        for body, mappings, values in cases:
            request = {'url': 'https://example.invalid', 'body': body, 'input_mapping': mappings}
            workflow = {'nodes': [{'connector': {'id': 'http', 'request': request}}]}
            before = json.dumps({'body': body, 'values': values}, sort_keys=True)
            with self.subTest(mappings=mappings):
                try:
                    _mapped_http_request(request, {'input': values})
                    runtime_ok = True
                except ConnectorExecutionError:
                    runtime_ok = False
                try:
                    _require_http_mapping_values(workflow, values)
                    preview_ok = True
                except ValueError:
                    preview_ok = False
                self.assertEqual(preview_ok, runtime_ok)
                self.assertEqual(json.dumps({'body': body, 'values': values}, sort_keys=True), before)

    def test_invalid_query_mapping_is_refused_before_preview_or_bootstrap(self):
        with TemporaryDirectory(prefix='private-path-canary-') as temporary:
            parent = Path(temporary)
            source = write_skill(parent, [{'from': '/input/customer/id', 'to': '/query/id', 'required': False}])
            token = Mock(return_value='q' * 48)
            with patch('skill2workflow.connectors._open_http_request') as transport:
                for value in (None, ['private-value-canary'], {'private-value-canary': 1}):
                    for dry_run in (False, True):
                        with self.subTest(value=type(value).__name__, dry_run=dry_run):
                            with self.assertRaisesRegex(ValueError, 'query input mapping must be a string, number, or boolean') as error:
                                initialize_quickstart_workspace(parent / 'workspace', skill_path=source,
                                                                trigger_input={'customer': {'id': value}},
                                                                dry_run=dry_run, token_factory=token)
                            self.assertIn('Source field: /nodes/2/connector/request/input_mapping/0 (recorded Skill line 6).',
                                          str(error.exception))
                            self.assertNotIn('private-value-canary', str(error.exception))
                            self.assertNotIn(temporary, str(error.exception))
                            self.assertFalse((parent / 'workspace').exists())
                token.assert_not_called()
                transport.assert_not_called()

    def test_query_mapping_accepts_scalars_and_absent_optional_input(self):
        with TemporaryDirectory() as temporary:
            parent = Path(temporary)
            source = write_skill(parent, [{'from': '/input/value', 'to': '/query/value', 'required': False}])
            for context in ({}, {'value': ''}, {'value': True}, {'value': 0}, {'value': 1.5}):
                with self.subTest(context=context):
                    report = initialize_quickstart_workspace(parent / 'workspace', skill_path=source,
                                                            trigger_input=context, dry_run=True)
                    self.assertTrue(report['ready'])
                    self.assertFalse((parent / 'workspace').exists())
            source = write_skill(parent, [{'from': '/input/value', 'to': '/body/value'}])
            for value in (None, [], {'nested': 'value'}):
                with self.subTest(body_type=type(value).__name__):
                    report = initialize_quickstart_workspace(parent / 'workspace', skill_path=source,
                                                            trigger_input={'value': value}, dry_run=True)
                    self.assertTrue(report['ready'])

    def test_query_check_preserves_existing_invalid_input_preview_report(self):
        with TemporaryDirectory() as temporary:
            parent = Path(temporary)
            schema = {'type': 'object', 'properties': {'value': {'type': 'string'}}, 'required': ['value']}
            source = write_skill(parent, [{'from': '/input/value', 'to': '/query/value'}], schema)
            report = initialize_quickstart_workspace(parent / 'workspace', skill_path=source,
                                                    trigger_input={'value': {}}, dry_run=True)
            self.assertFalse(report['ready'])
            self.assertEqual(report['input']['status'], 'invalid')

    def test_valid_query_input_reaches_http_only_after_approval(self):
        class Response(BytesIO):
            status, headers = 200, {}
        with TemporaryDirectory() as temporary, patch(
                'skill2workflow.connectors._open_http_request', return_value=Response(b'{}')) as transport:
            parent = Path(temporary)
            source = write_skill(parent, [{'from': '/input/value', 'to': '/query/value'}])
            result = initialize_quickstart_workspace(parent / 'workspace', port=0, skill_path=source,
                                                    trigger_input={'value': 'a b'}, token_factory=lambda: 'q' * 48)
            self.assertEqual(result['run_status'], 'waiting')
            transport.assert_not_called()
            control = LocalControlPlane(parent / 'workspace' / 'state', storage='sqlite')
            resumed = control.resume_published_run(result['run_id'])
            self.assertEqual(resumed['status'], 'completed')
            self.assertIn('value=a+b', transport.call_args.args[0].full_url)

    def test_cli_and_http_assertion_refuse_invalid_query_values_without_disclosure(self):
        with TemporaryDirectory(prefix='private-path-canary-') as temporary:
            parent = Path(temporary)
            source, input_path = parent / 'SKILL.md', parent / 'input.json'
            config = {'request': {'url': 'https://example.invalid/check', 'method': 'GET',
                                  'input_mapping': [{'from': '/input/value', 'to': '/query/value'}]},
                      'assertions': [{'path': '/ready', 'equals': True}]}
            source.write_text('## Steps\n1. Review <!-- skill2workflow: human_gate -->\n'
                              '2. Check <!-- skill2workflow: http_assert ' + json.dumps(config) + ' -->\n')
            input_path.write_text(json.dumps({'value': {'private-value-canary': 1}}))
            for dry_run in (False, True):
                stdout, stderr = StringIO(), StringIO()
                args = ['quickstart', '--root', str(parent / 'workspace'), '--skill', str(source),
                        '--input', str(input_path)] + (['--dry-run'] if dry_run else [])
                with self.subTest(dry_run=dry_run), redirect_stdout(stdout), redirect_stderr(stderr):
                    self.assertEqual(main(args), 1)
                self.assertEqual(stdout.getvalue(), '')
                self.assertIn('query input mapping must be a string, number, or boolean', stderr.getvalue())
                self.assertNotIn('private-value-canary', stderr.getvalue())
                self.assertNotIn(temporary, stderr.getvalue())
                self.assertFalse((parent / 'workspace').exists())

    def test_array_mapping_indices_are_preflighted_before_workspace_creation(self):
        with TemporaryDirectory() as temporary:
            parent = Path(temporary)
            token_factory = Mock(return_value='q' * 48)
            for index in ('²', '9' * 5000):
                source = write_skill(parent, [{'from': '/input/items/' + index, 'to': '/body/id'}])
                context = {'items': ['private-value']}
                with self.subTest(index=index[:4]):
                    report = initialize_quickstart_workspace(parent / 'workspace', skill_path=source,
                                                            trigger_input=context, dry_run=True,
                                                            token_factory=token_factory)
                    self.assertFalse(report['ready'])
                    self.assertNotIn('private-value', json.dumps(report))
                    with self.assertRaisesRegex(ValueError, 'required connector mappings'):
                        initialize_quickstart_workspace(parent / 'workspace', skill_path=source,
                                                        trigger_input=context, token_factory=token_factory)
                    self.assertFalse((parent / 'workspace').exists())
            token_factory.assert_not_called()

    def test_cli_shows_source_free_skill_recovery_before_initialization(self):
        with TemporaryDirectory(prefix='private-path-canary-') as temporary:
            parent = Path(temporary)
            source = parent / 'SKILL.md'
            cases = []
            for connector in ('http', 'http_assert'):
                config = {'request': {'url': 'HTTPS://private-url-canary.invalid/path'}}
                if connector == 'http_assert':
                    config['assertions'] = [{'path': '/ready', 'equals': True}]
                cases.append(('## Steps\n1. Approve <!-- skill2workflow: human_gate -->\n'
                              '2. Check <!-- skill2workflow: ' + connector + ' '
                              + json.dumps(config) + ' -->\n', 'line 3', 'lowercase'))
            cases.append(('---\nname: example\nname: private-value-canary\n---\n## Steps\n1. Review\n',
                          'line 3', 'one declaration'))
            for text, line, guidance in cases:
                source.write_text(text, encoding='utf-8')
                for dry_run in (False, True):
                    with self.subTest(line=line, guidance=guidance, dry_run=dry_run), \
                            patch('skill2workflow.service_bootstrap._new_ingress_token') as token, \
                            patch('skill2workflow.connectors._open_http_request') as transport:
                        stdout, stderr = StringIO(), StringIO()
                        args = ['quickstart', '--root', str(parent / 'workspace'), '--skill', str(source)]
                        if dry_run:
                            args.append('--dry-run')
                        with redirect_stdout(stdout), redirect_stderr(stderr):
                            self.assertEqual(main(args), 1)
                        self.assertEqual(stdout.getvalue(), '')
                        self.assertIn(line, stderr.getvalue())
                        self.assertIn(guidance, stderr.getvalue())
                        for private in ('private-url-canary', 'private-value-canary', temporary):
                            self.assertNotIn(private, stderr.getvalue())
                        self.assertNotIn('workspace cleanup could not be confirmed', stderr.getvalue())
                        self.assertFalse((parent / 'workspace').exists())
                        token.assert_not_called()
                        transport.assert_not_called()

    def test_specific_diagnostic_keeps_unconfirmed_cleanup_warning(self):
        from skill2workflow.frontmatter import SkillHttpSchemeError
        error = SkillHttpSchemeError(3)
        error.workspace_cleanup_unconfirmed = True
        stdout, stderr = StringIO(), StringIO()
        with patch('skill2workflow.cli.initialize_quickstart_workspace', side_effect=error), \
                redirect_stdout(stdout), redirect_stderr(stderr):
            self.assertEqual(main(['quickstart', '--root', '/unused']), 1)
        self.assertEqual(stdout.getvalue(), '')
        self.assertIn('line 3', stderr.getvalue())
        self.assertIn('lowercase', stderr.getvalue())
        self.assertIn('workspace cleanup could not be confirmed', stderr.getvalue())

    def test_unexecutable_http_scheme_is_refused_before_workspace_or_token(self):
        with TemporaryDirectory() as temporary:
            parent = Path(temporary)
            source = parent / 'SKILL.md'
            token = Mock(return_value='q' * 48)
            for connector in ('http', 'http_assert'):
                config = {'request': {'url': 'HTTPS://example.invalid/path'}}
                if connector == 'http_assert':
                    config['assertions'] = [{'path': '/ready', 'equals': True}]
                source.write_text('## Steps\n1. Approve <!-- skill2workflow: human_gate -->\n'
                                  '2. Check <!-- skill2workflow: ' + connector + ' '
                                  + json.dumps(config) + ' -->\n', encoding='utf-8')
                for dry_run in (False, True):
                    with self.subTest(connector=connector, dry_run=dry_run):
                        with self.assertRaisesRegex(ValueError, '^Invalid Skill step annotation$'):
                            initialize_quickstart_workspace(parent / 'workspace', skill_path=source,
                                                            dry_run=dry_run, token_factory=token)
                        self.assertFalse((parent / 'workspace').exists())
            token.assert_not_called()

    def test_missing_required_mapping_refuses_before_bootstrap_without_schema(self):
        with TemporaryDirectory() as temporary:
            parent = Path(temporary)
            source = write_skill(parent, [{'from': '/input/customer/id', 'to': '/body/id'}])
            token = Mock(return_value='q' * 48)
            with patch('skill2workflow.connectors._open_http_request') as transport:
                for value in (None, {'customer': {}}):
                    with self.subTest(value=value), self.assertRaisesRegex(
                            ValueError, 'quickstart input does not satisfy required connector mappings'):
                        initialize_quickstart_workspace(parent / 'workspace', skill_path=source,
                                                        trigger_input=value, token_factory=token)
            self.assertFalse((parent / 'workspace').exists())
            token.assert_not_called()
            transport.assert_not_called()

    def test_typed_input_can_still_be_missing_a_required_mapping(self):
        with TemporaryDirectory() as temporary:
            parent = Path(temporary)
            schema = {'type': 'object', 'properties': {'customer': {'type': 'object'}}, 'required': ['customer']}
            source = write_skill(parent, [{'from': '/input/customer/id', 'to': '/body/id'}], schema)
            with self.assertRaisesRegex(ValueError, 'required connector mappings'):
                initialize_quickstart_workspace(parent / 'workspace', skill_path=source,
                                                trigger_input={'customer': {}})
            self.assertFalse((parent / 'workspace').exists())

    def test_preview_reports_missing_contract_and_mapping_without_side_effects(self):
        with TemporaryDirectory() as temporary:
            parent = Path(temporary)
            schema = {'type': 'object', 'properties': {'id': {'type': 'string'}}, 'required': ['id']}
            source = write_skill(parent, [{'from': '/input/id', 'to': '/body/id'}], schema)
            token = Mock(return_value='q' * 48)
            with patch('skill2workflow.connectors._open_http_request') as transport:
                report = initialize_quickstart_workspace(parent / 'workspace', skill_path=source,
                                                        token_factory=token, dry_run=True)
            self.assertFalse(report['ready'])
            self.assertEqual(report['schema_version'], 'skill2workflow-workflow-preflight-0.1.0')
            self.assertEqual({issue['code'] for issue in report['issues']},
                             {'input_invalid', 'required_mapping_input_missing'})
            self.assertFalse(report['input']['provided'])
            token.assert_not_called()
            transport.assert_not_called()
            self.assertEqual(set(parent.iterdir()), {source})

    def test_corrected_preview_and_initialization_share_pointer_semantics(self):
        mappings = [{'from': '/input/a~1b/~0key/0/id', 'to': '/body/id'},
                    {'from': '/input/null', 'to': '/body/nullable'},
                    {'from': '/input/absent', 'to': '/body/optional', 'required': False}]
        supplied = {'a/b': {'~key': [{'id': 'private-business-canary'}]}, 'null': None}
        with TemporaryDirectory() as temporary:
            parent = Path(temporary)
            source = write_skill(parent, mappings)
            token = Mock(return_value='q' * 48)
            with patch('skill2workflow.connectors._open_http_request') as transport:
                report = initialize_quickstart_workspace(parent / 'workspace', skill_path=source,
                                                        trigger_input=supplied, dry_run=True, token_factory=token)
                self.assertTrue(report['ready'])
                self.assertEqual(report['summary']['mapping_count'], 3)
                self.assertNotIn('private-business-canary', json.dumps(report))
                self.assertNotIn(str(source), json.dumps(report))
                self.assertNotIn(str(parent / 'workspace'), json.dumps(report))
                token.assert_not_called()
                self.assertFalse((parent / 'workspace').exists())
                result = initialize_quickstart_workspace(parent / 'workspace', skill_path=source,
                                                        trigger_input=supplied, token_factory=token)
            self.assertEqual(result['run_status'], 'waiting')
            self.assertEqual(token.call_count, 1)
            transport.assert_not_called()

    def test_preview_validates_destination_host_port_without_changing_existing_data(self):
        with TemporaryDirectory() as temporary:
            parent = Path(temporary)
            occupied = parent / 'occupied'
            occupied.mkdir()
            sentinel = occupied / 'keep'
            sentinel.write_bytes(b'unchanged')
            cases = [(occupied, {}), (Path('relative'), {}), (parent / 'missing' / 'new', {}),
                     (parent / 'new', {'host': '0.0.0.0'}), (parent / 'new', {'port': 65536})]
            for root, options in cases:
                with self.subTest(options=options, root=root), self.assertRaises(ValueError):
                    initialize_quickstart_workspace(root, dry_run=True, **options)
            self.assertEqual(sentinel.read_bytes(), b'unchanged')
            self.assertEqual(set(parent.iterdir()), {occupied})

    def test_cli_preview_has_preflight_exit_status_and_does_not_consume_root(self):
        with TemporaryDirectory() as temporary:
            parent = Path(temporary)
            source = write_skill(parent, [{'from': '/input/id', 'to': '/body/id'}])
            root = parent / 'workspace'
            payload = parent / 'private-input.json'
            for value, expected in (({}, 1), ({'id': 'cli-private-canary'}, 0)):
                payload.write_text(json.dumps(value), encoding='utf-8')
                output, errors = StringIO(), StringIO()
                with redirect_stdout(output), redirect_stderr(errors):
                    status = main(['quickstart', '--root', str(root), '--skill', str(source),
                                   '--input', str(payload), '--dry-run'])
                self.assertEqual(status, expected, errors.getvalue())
                report = json.loads(output.getvalue())
                self.assertEqual(report['ready'], expected == 0)
                self.assertNotIn('cli-private-canary', output.getvalue())
                self.assertNotIn(str(payload), output.getvalue())
                self.assertFalse(root.exists())

    def test_preview_keeps_source_input_and_approval_boundaries(self):
        with TemporaryDirectory() as temporary:
            parent = Path(temporary)
            source = write_skill(parent, [])
            original = source.read_text(encoding='utf-8')
            source.write_text(original.replace('1. Review <!-- skill2workflow: human_gate -->',
                                               '1. Prepare').replace('3. Deliver',
                                               '3. Review <!-- skill2workflow: human_gate -->'), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'before the first human gate'):
                initialize_quickstart_workspace(parent / 'workspace', skill_path=source, dry_run=True)
            source.write_text(original, encoding='utf-8')
            for value in ({'bad': float('nan')}, {'large': 'x' * 1048576},
                          {str(index): index for index in range(129)}):
                with self.subTest(keys=len(value)), self.assertRaises(ValueError):
                    initialize_quickstart_workspace(parent / 'workspace', skill_path=source,
                                                    trigger_input=value, dry_run=True)
            self.assertEqual(set(parent.iterdir()), {source})

    def test_cli_preview_preserves_fixed_filesystem_failure(self):
        output, errors = StringIO(), StringIO()
        with patch('skill2workflow.cli.initialize_quickstart_workspace',
                   side_effect=OSError('private-filesystem-canary')), redirect_stdout(output), redirect_stderr(errors):
            status = main(['quickstart', '--root', '/unused/root', '--dry-run'])
        self.assertEqual(status, 1)
        self.assertEqual(output.getvalue(), '')
        self.assertEqual(errors.getvalue(), 'quickstart operation failed\n')
