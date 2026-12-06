import copy
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from skill2workflow.cli import main
from skill2workflow.preflight import (
    WORKFLOW_PREFLIGHT_SCHEMA_VERSION,
    WORKFLOW_RELEASE_TARGET_REVIEW_SCHEMA_VERSION,
    build_workflow_preflight,
    build_workflow_release_target_review,
    check_scoped_http_requests,
)
from tests.support.schemas import load_schema
from tests.support.cli import invoke_cli


class WorkflowPreflightTests(unittest.TestCase):
    def test_preflight_validates_the_input_schema_once_and_reports_value_errors(self):
        from unittest.mock import Mock, patch
        from skill2workflow import input_schema

        self.workflow["input_schema"] = {
            "type": "object", "properties": {"order_id": {"type": "integer"}}, "required": ["order_id"],
        }
        for mode in ({}, {"http_mapping_checks": True}, {"http_request_checks": True}):
            with self.subTest(mode=mode):
                check = Mock(wraps=input_schema.validate_input_schema_contract)
                with (patch.object(input_schema, "validate_input_schema_contract", check),
                      patch("skill2workflow.compiler.validate_input_schema_contract", check)):
                    report = build_workflow_preflight(self.workflow, {"order_id": "private"}, input_present=True, **mode)
                self.assertEqual(report["input"]["error_code"], "input_type")
                self.assertEqual(report["input"]["error_path"], ["input", "order_id"])
                self.assertFalse(report["ready"])
                check.assert_called_once()

    def test_local_mapping_hints_use_declared_fields_and_do_not_echo_unverified_sources(self):
        from skill2workflow.preflight import render_workflow_preflight_text

        workflow = copy.deepcopy(self.workflow)
        key = '订单/号~\u202e'
        field = {'type': 'integer', 'enum': [987654321]}
        workflow['input_schema'] = {'type': 'object', 'properties': {
            'rows': {'type': 'array', 'items': {'type': 'object', 'properties': {key: field}}},
            'lookup': {'type': 'object', 'properties': {'01': {'type': 'boolean'}}},
            'params': {'type': 'object'},
        }}
        call = next(n for n in workflow['nodes'] if n['id'] == 'call_api')
        mappings = call['connector']['request']['input_mapping'] = [
            {'from': '/input/rows/٠١/订单~1号~0\u202e', 'to': '/body/id'},
            {'from': '/input/lookup/01', 'to': '/query/active'},
            {'from': '/input/private-key-canary', 'to': '/body/other'},
            {'from': '/input/params', 'to': '/query/private-target-canary'},
        ]
        supplied = {'rows': [{key: 987654321}, {}], 'lookup': {}, 'other': 'private-value-canary'}
        for flags in ({}, {'http_mapping_checks': True}, {'http_request_checks': True}):
            report = build_workflow_preflight(workflow, supplied, input_present=True, **flags)
            before = copy.deepcopy(report)
            args = {'input_schema': workflow['input_schema'], 'local_nodes': workflow['nodes'], 'local_input': supplied}
            actual = render_workflow_preflight_text(report, **args)
            self.assertIn('mapping #1 at "/rows/1/订单~1号~0\\u202e". Expected: a whole number.', actual)
            self.assertIn('mapping #2 at "/lookup/01". Expected: true or false.', actual)
            self.assertIn("mapping #3 (its 'from' path).", actual)
            self.assertIn('mapping #4', actual)
            self.assertIn('"/params"', actual)
            self.assertIn('HTTP query mappings require a string, number, or boolean', actual)
            self.assertNotIn('Expected: a JSON object', actual)
            for private in ('private-', '987654321', '\u202e'):
                self.assertNotIn(private, actual)
            for missing_context in ({'input_schema': None}, {'local_nodes': ()}, {'local_input': None},
                                    {'local_input': {'rows': [{}, {key: None}]}}):
                text = render_workflow_preflight_text(report, **{**args, **missing_context})
                self.assertIn("mapping #1 (its 'from' path).", text)
                self.assertNotIn('订单', text)
            self.assertEqual(report, before)
        mappings[0]['from'] = '/input/rows/' + '9' * 5000 + '/private-field-canary'
        report = build_workflow_preflight(workflow)
        text = render_workflow_preflight_text(report, input_schema=workflow['input_schema'],
                                              local_nodes=workflow['nodes'], local_input={})
        self.assertIn("mapping #1 (its 'from' path).", text)
        self.assertNotIn('999999', text)

    def test_mapping_pointer_hint_requires_an_unambiguous_matching_binding_and_bounded_location(self):
        from skill2workflow.preflight import render_workflow_preflight_text

        workflow = copy.deepcopy(self.workflow)
        call = next(n for n in workflow['nodes'] if n['id'] == 'call_api')
        call['connector']['request']['input_mapping'] = [{'from': '/input/id', 'to': '/body/id'}]
        workflow['input_schema'] = {'type': 'object', 'properties': {'id': {'type': 'string'}}}
        report = build_workflow_preflight(workflow)

        def hint(local_nodes):
            return render_workflow_preflight_text(report, input_schema=workflow['input_schema'],
                                                  local_nodes=local_nodes, local_input={})

        self.assertIn('at "/id"', hint([call]))
        for variant in ('duplicate', 'count', 'optional', 'not_dispatched', 'different_connector'):
            with self.subTest(variant=variant):
                node = copy.deepcopy(call)
                entries = node['connector']['request']['input_mapping']
                if variant == 'count':
                    entries.append(entries[0].copy())
                elif variant == 'optional':
                    entries[0]['required'] = False
                elif variant == 'not_dispatched':
                    node['type'] = 'step'
                elif variant == 'different_connector':
                    node['connector']['id'] = 'manual'
                text = hint([node, call] if variant == 'duplicate' else [node])
                self.assertIn("mapping #1 (its 'from' path).", text)
                self.assertNotIn('"/id"', text)

        key = 'k' * 128
        schema = {'type': 'string'}
        for _ in range(4):
            schema = {'type': 'object', 'properties': {key: schema}}
        workflow['input_schema'] = schema
        call['connector']['request']['input_mapping'][0]['from'] = '/input' + ('/' + key) * 4
        report = build_workflow_preflight(workflow)
        self.assertIn("mapping #1 (its 'from' path).", hint([call]))
        self.assertNotIn(key, hint([call]))

    def test_missing_field_hints_check_the_local_object_and_limit_long_lists(self):
        from skill2workflow.preflight import render_workflow_preflight_text

        # Schema order differs from lexical order. Only inspect the first invalid row.
        names = ['客户/编号~', 'present', 'ok\u202e', *('field' + str(i) for i in range(10))]
        row = {'type': 'object', 'properties': {name: {'type': 'integer'} for name in names}, 'required': names}
        row['properties'][names[0]]['enum'] = [42, 987654321]
        row['properties']['private-optional-name'] = {'type': 'string'}
        schema = {'type': 'object', 'properties': {'items': {'type': 'array', 'items': row}}}
        supplied = {'items': [dict.fromkeys(names, 42), {'present': 0, 'private-key': 'private-value'}, {}]}
        report = build_workflow_preflight(dict(self.workflow, input_schema=schema), supplied, input_present=True)
        original = copy.deepcopy(report)
        text = render_workflow_preflight_text(report, input_schema=schema, local_input=supplied)
        hints = [line for line in text.splitlines() if line.startswith('input correction: Add')]
        self.assertEqual(len(hints), 8)
        self.assertTrue(hints[0].endswith('"/items/1/客户~1编号~0". Expected: a whole number.'))
        self.assertTrue(hints[1].endswith('"/items/1/ok\\u202e". Expected: a whole number.'))
        self.assertIn('4 more required fields are missing from this object.', text)
        for absent in ('/items/0/', '/items/2/', '/present', '/field6', 'private-', '987654321', '\u202e'):
            self.assertNotIn(absent, text)
        for context in ({}, {'local_input': {}}, {'local_input': {'items': [None, dict.fromkeys(names)]}}):
            fallback = render_workflow_preflight_text(report, input_schema=schema, **context)
            self.assertNotIn('ok\\u202e', fallback)
            self.assertNotIn('more required fields', fallback)
        self.assertEqual(report, original)

    def test_cli_preflight_text_names_the_declared_nested_field_and_required_mapping(self):
        workflow = copy.deepcopy(self.workflow)
        field = '客户/编号~'
        workflow['input_schema'] = {'type': 'object', 'required': ['items'], 'properties': {
            'items': {'type': 'array', 'items': {'type': 'object', 'required': [field],
                      'properties': {field: {'type': 'integer'}}}},
        }}
        call = next(node for node in workflow['nodes'] if node['id'] == 'call_api')
        call['connector']['request']['input_mapping'] = [
            {'from': '/input/items/0/客户~1编号~0', 'to': '/body/id'},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            workflow_path, input_path = Path(tmp) / 'workflow.json', Path(tmp) / 'input.json'
            workflow_path.write_text(json.dumps(workflow), encoding='utf-8')
            for row, expected, code in (({}, 'Add the required field "/items/0/客户~1编号~0".', 1),
                                        ({field: 'private-value-canary'}, 'Use a whole number at "/items/0/客户~1编号~0".', 1),
                                        ({field: 7}, 'READY\n', 0)):
                supplied = {'items': [row]}
                input_path.write_text(json.dumps(supplied), encoding='utf-8')
                args = ['preflight', str(workflow_path), '--input', str(input_path), '--http-request-checks']
                text, raw, errors = StringIO(), StringIO(), StringIO()
                with self.subTest(code=code, expected=expected), redirect_stderr(errors):
                    with redirect_stdout(text):
                        self.assertEqual(main(args + ['--format', 'text']), code)
                    with redirect_stdout(raw):
                        self.assertEqual(main(args), code)
                    self.assertEqual(json.loads(raw.getvalue()), build_workflow_preflight(
                        workflow, supplied, input_present=True, http_request_checks=True,
                    ))
                    self.assertIn(expected, text.getvalue())
                    if not row:
                        self.assertIn('call_api: Provide the input required by mapping #1', text.getvalue())
                    self.assertNotIn('private-value-canary', text.getvalue())
                    self.assertEqual(errors.getvalue(), '')

    def test_preflight_text_never_prints_undeclared_or_unverified_paths(self):
        from skill2workflow.preflight import render_workflow_preflight_text

        workflow = copy.deepcopy(self.workflow)
        parent = 'group\x1b\n\u202e'
        schema = {'type': 'object', 'properties': {parent: {'type': 'object',
                  'properties': {}, 'additionalProperties': False}}, 'additionalProperties': False}
        workflow['input_schema'] = schema
        supplied = {parent: {'private-key-canary': 'private-value-canary'}}
        for options in ({}, {'http_mapping_checks': True}, {'http_request_checks': True}):
            with self.subTest(options=options):
                report = build_workflow_preflight(workflow, supplied, input_present=True, **options)
                before = copy.deepcopy(report)
                local = render_workflow_preflight_text(report, input_schema=schema)
                remote = render_workflow_preflight_text(report)
                self.assertIn('Remove undeclared fields from the object at "/group\\u001b\\n\\u202e".', local)
                self.assertIn('Remove undeclared fields from the input.', remote)
                self.assertNotIn('group', remote)
                self.assertNotIn('private-', local + remote)
                for char in ('\x1b', '\u202e'):
                    self.assertNotIn(char, local)
                self.assertEqual(report, before)

    def test_preflight_text_uses_fixed_guidance_when_report_paths_cannot_be_verified(self):
        from skill2workflow.preflight import render_workflow_preflight_text

        workflow = copy.deepcopy(self.workflow)
        schema = {'type': 'object', 'properties': {'count': {'type': 'integer'}}, 'required': ['count']}
        workflow['input_schema'] = schema
        report = build_workflow_preflight(workflow)
        report['input']['error_path'] = ['input', 'private-field-canary']
        mapping = next(issue for issue in report['issues'] if issue['code'] == 'required_mapping_input_missing')
        mapping['path'] = ['connector', 'request', 'input_mapping', 2000, 'from']
        text = render_workflow_preflight_text(report, input_schema=schema)
        self.assertIn('Add the required field listed in the input schema.', text)
        self.assertIn('call_api: Review the required input mapping', text)
        self.assertNotIn('private-field-canary', text)
        self.assertNotIn('#2001', text)

    def test_preflight_text_escapes_controls_and_preserves_unicode_metadata(self):
        from skill2workflow.preflight import render_workflow_preflight_text
        report = build_workflow_preflight(self.workflow)
        report['workflow']['id'] = '流程\x1b[2J\u202e'
        report['nodes'][0]['id'] = '节点\nspoof'
        report['nodes'][0]['type'] = 'start\u0085\u2028'
        before = copy.deepcopy(report)
        text = render_workflow_preflight_text(report)
        self.assertIn('流程', text)
        self.assertIn('节点', text)
        for char in ('\x1b', '\u202e', '\u0085', '\u2028'):
            self.assertNotIn(char, text)
        self.assertNotIn('\nspoof', text)
        self.assertEqual(report, before)

    def test_detailed_preflight_reports_non_object_root_body_as_mapping_parent_error(self):
        from unittest.mock import patch
        from skill2workflow.connectors import ConnectorExecutionError, _mapped_http_request
        from skill2workflow.preflight import render_workflow_preflight_text
        for body in (False, 0, '', [], 'private-body-canary'):
            for present in (False, True):
                workflow = copy.deepcopy(self.workflow)
                node = next(item for item in workflow['nodes'] if item['id'] == 'call_api')
                request = node['connector']['request']
                request['body'] = body
                request['input_mapping'] = [{'from': '/input/value', 'to': '/body/item', 'required': False}]
                supplied = {'value': 'private-input-canary'} if present else {}
                with self.subTest(body=body, present=present):
                    with self.assertRaisesRegex(ConnectorExecutionError, 'body must be an object'):
                        _mapped_http_request(request, {'input': supplied})
                    self.assertTrue(build_workflow_preflight(workflow, supplied, input_present=True)['ready'])
                    with patch('skill2workflow.connectors._open_http_request') as transport, \
                         patch('skill2workflow.connectors._apply_http_credentials') as credentials:
                        report = build_workflow_preflight(workflow, supplied, input_present=True, http_mapping_checks=True)
                    self.assertFalse(report['ready'])
                    self.assertEqual(report['issues'][0]['code'], 'http_body_parent_invalid')
                    self.assertEqual(report['issues'][0]['path'], ['connector', 'request', 'input_mapping'])
                    self.assertIn('Make each HTTP body mapping parent an object', render_workflow_preflight_text(report))
                    self.assertNotIn('private-', json.dumps(report) + render_workflow_preflight_text(report))
                    transport.assert_not_called()
                    credentials.assert_not_called()
        for body in (None, {}):
            workflow = copy.deepcopy(self.workflow)
            request = next(item for item in workflow['nodes'] if item['id'] == 'call_api')['connector']['request']
            request['body'] = body
            request['input_mapping'] = [{'from': '/input/value', 'to': '/body/item', 'required': False}]
            self.assertTrue(build_workflow_preflight(workflow, {}, input_present=True, http_mapping_checks=True)['ready'])
        workflow = copy.deepcopy(self.workflow)
        request = next(item for item in workflow['nodes'] if item['id'] == 'call_api')['connector']['request']
        request['body'] = 'unchanged'
        request['input_mapping'] = [{'from': '/input/value', 'to': '/query/item'}]
        self.assertTrue(build_workflow_preflight(workflow, {'value': 'ok'}, input_present=True, http_mapping_checks=True)['ready'])

    def test_detailed_preflight_redacts_undeclared_input_names_but_preserves_legacy_path(self):
        workflow = copy.deepcopy(self.workflow)
        workflow['input_schema'] = {'type': 'object', 'properties': {
            'rows': {'type': 'array', 'items': {'type': 'object',
                     'properties': {'id': {'type': 'string'}}, 'additionalProperties': False}}},
            'additionalProperties': False}
        for supplied, parent, key in (({'private-key-canary': 'private-value-canary'}, ['input'], 'private-key-canary'),
                                      ({'rows': [{'id': 'ok', 'private-nested-canary': 'private-value-canary'}]},
                                       ['input', 'rows', 0], 'private-nested-canary')):
            with self.subTest(parent=parent):
                legacy = build_workflow_preflight(workflow, supplied, input_present=True)
                detailed = build_workflow_preflight(workflow, supplied, input_present=True, http_mapping_checks=True)
                self.assertEqual(legacy['input']['error_path'], parent + [key])
                self.assertEqual(detailed['input']['error_code'], 'input_unknown_property')
                self.assertEqual(detailed['input']['error_path'], parent)
                self.assertEqual(detailed['issues'][0]['path'], parent)
                self.assertNotIn(key, json.dumps(detailed))
                self.assertNotIn('private-value-canary', json.dumps(detailed))
                self.assertFalse(detailed['ready'])

    def test_detailed_cli_preflight_omits_undeclared_input_names(self):
        workflow = copy.deepcopy(self.workflow)
        workflow['input_schema'] = {'type': 'object', 'properties': {}, 'additionalProperties': False}
        with tempfile.TemporaryDirectory() as tmp:
            workflow_path, input_path = Path(tmp) / 'workflow.json', Path(tmp) / 'input.json'
            workflow_path.write_text(json.dumps(workflow), encoding='utf-8')
            input_path.write_text(json.dumps({'private-key-canary': 'private-value-canary'}), encoding='utf-8')
            output = StringIO()
            with redirect_stdout(output):
                status = main(['preflight', str(workflow_path), '--input', str(input_path), '--http-mapping-checks'])
            report = json.loads(output.getvalue())
            self.assertEqual(status, 1)
            self.assertEqual(report['input']['error_path'], ['input'])
            self.assertNotIn('private-key-canary', output.getvalue())
            self.assertNotIn('private-value-canary', output.getvalue())

    def test_http_mapping_preflight_work_budget_is_bounded_before_mapping(self):
        from unittest.mock import patch
        from skill2workflow.triggers import MAX_TRIGGER_INPUT_BYTES
        workflow = copy.deepcopy(self.workflow)
        call = next(node for node in workflow['nodes'] if node['id'] == 'call_api')
        payload = {'v': 'x' * (MAX_TRIGGER_INPUT_BYTES - len('{"v":""}'))}
        for mapping_count in (16, 17):
            call['connector']['request']['input_mapping'] = [
                {'from': '/input/v', 'to': '/body/k' + str(index)} for index in range(mapping_count)]
            checks = {
                "workflow": lambda: build_workflow_preflight(
                    workflow, payload, input_present=True, http_mapping_checks=True)["ready"],
                "gate": lambda: check_scoped_http_requests(
                    {call["id"]: call["connector"]}, payload)[0]["status"] == "passed",
            }
            for scope, check in checks.items():
                with self.subTest(scope=scope, mapping_count=mapping_count), \
                        patch('skill2workflow.preflight._mapped_http_request') as mapping:
                    if mapping_count == 16:
                        self.assertTrue(check())
                        mapping.assert_called_once()
                    else:
                        with self.assertRaisesRegex(ValueError, 'HTTP mapping preflight exceeds work budget'):
                            check()
                        mapping.assert_not_called()
            self.assertTrue(build_workflow_preflight(workflow, payload, input_present=True)['ready'])

    def test_repeated_mapping_sources_share_preflight_lookup_without_merging_findings(self):
        from unittest.mock import patch
        from skill2workflow.domain.pointers import mapping_value

        call = next(node for node in self.workflow["nodes"] if node["id"] == "call_api")
        call["connector"]["request"]["input_mapping"] = [
            {"from": "/input/present", "to": "/body/one"},
            {"from": "/input/present", "to": "/body/two"},
            {"from": "/input/absent", "to": "/body/three"},
            {"from": "/input/absent", "to": "/body/four", "required": False},
            {"from": "/input/absent", "to": "/body/five"},
        ]
        with patch("skill2workflow.preflight._json_pointer_get", wraps=mapping_value) as lookup:
            report = build_workflow_preflight(self.workflow, {"present": None}, input_present=True)
        self.assertEqual([issue["path"][-2] for issue in report["issues"]], [2, 4])
        mapping = next(node["input_mapping"] for node in report["nodes"] if node["id"] == call["id"])
        self.assertEqual((mapping["mapped_count"], mapping["missing_required_count"], mapping["missing_optional_count"]),
                         (2, 2, 1))
        self.assertEqual(lookup.call_count, 2)

    def test_descriptive_connector_metadata_retains_unresolved_nonstrings(self):
        call = next(node for node in self.workflow["nodes"] if node["id"] == "call_api")
        call["connector"] = {
            "id": "external_example",
            "kind": "external",
            "request": {"input_mapping": [{"from": ["input"], "to": "/body/value"}]},
        }
        report = build_workflow_preflight(self.workflow)
        self.assertEqual([issue["code"] for issue in report["issues"]], ["required_mapping_input_missing"])

    def test_opt_in_http_mapping_preflight_catches_deterministic_failures(self):
        from unittest.mock import patch
        cases = [
            ([{'from': '/input/v', 'to': '/query/q'}], {'v': {'private-value-canary': 1}}, 'http_query_value_invalid'),
            ([{'from': '/input/v', 'to': '/query/q'}], {'v': 'x' * 17000}, 'http_url_too_large'),
            ([{'from': '/input/v', 'to': '/body/a'}, {'from': '/input/n', 'to': '/body/a/b'}],
             {'v': 'private-value-canary', 'n': 1}, 'http_body_parent_invalid'),
            ([{'from': '/input/v', 'to': '/body/a'}, {'from': '/input/v', 'to': '/body/b'}],
             {'v': 'x' * 600000}, 'http_body_too_large'),
        ]
        with patch('skill2workflow.connectors._open_http_request') as transport, \
                patch('skill2workflow.connectors._apply_http_credentials') as credentials:
            for mappings, supplied, code in cases:
                workflow = copy.deepcopy(self.workflow)
                call = next(node for node in workflow['nodes'] if node['id'] == 'call_api')
                call['connector']['request']['input_mapping'] = mappings
                with self.subTest(code=code):
                    legacy = build_workflow_preflight(workflow, supplied, input_present=True)
                    self.assertTrue(legacy['ready'])
                    self.assertEqual(legacy['schema_version'], WORKFLOW_PREFLIGHT_SCHEMA_VERSION)
                    report = build_workflow_preflight(workflow, supplied, input_present=True,
                                                      http_mapping_checks=True)
                    self.assertEqual(report['schema_version'], 'skill2workflow-workflow-preflight-0.2.0')
                    self.assertFalse(report['ready'])
                    self.assertEqual(report['summary']['blocked_node_count'], 1)
                    self.assertEqual(report['issues'][0]['code'], code)
                    self.assertEqual(report['issues'][0]['node_id'], 'call_api')
                    self.assertNotIn('private-value-canary', json.dumps(report))
            transport.assert_not_called()
            credentials.assert_not_called()

    def test_opt_in_http_mapping_preflight_accepts_overwritten_values(self):
        workflow = copy.deepcopy(self.workflow)
        call = next(node for node in workflow['nodes'] if node['id'] == 'call_api')
        call['connector']['request']['input_mapping'] = [
            {'from': '/input/large', 'to': '/query/q'}, {'from': '/input/small', 'to': '/query/q'},
            {'from': '/input/large', 'to': '/body/a'}, {'from': '/input/small', 'to': '/body/a'}]
        report = build_workflow_preflight(workflow, {'large': 'x' * 50000, 'small': 'ok'},
                                          input_present=True, http_mapping_checks=True)
        self.assertTrue(report['ready'])
        self.assertEqual(report['issues'], [])

    def test_cli_opt_in_http_mapping_preflight_is_value_free(self):
        with tempfile.TemporaryDirectory(prefix='private-path-canary-') as temporary:
            root = Path(temporary)
            workflow = copy.deepcopy(self.workflow)
            call = next(node for node in workflow['nodes'] if node['id'] == 'call_api')
            call['connector']['request']['input_mapping'] = [{'from': '/input/v', 'to': '/query/q'}]
            workflow_path, input_path = root / 'workflow.json', root / 'input.json'
            workflow_path.write_text(json.dumps(workflow))
            input_path.write_text(json.dumps({'v': {'private-value-canary': 1}}))
            status, stdout, stderr = invoke_cli('preflight', str(workflow_path), '--input', str(input_path), '--http-mapping-checks')
            self.assertEqual(status, 1)
            self.assertEqual(stderr, '')
            report = json.loads(stdout)
            self.assertEqual(report['issues'][0]['code'], 'http_query_value_invalid')
            self.assertNotIn('private-value-canary', stdout)
            self.assertNotIn(temporary, stdout)

    def test_opt_in_preflight_reports_existing_contract_errors_first(self):
        workflow = copy.deepcopy(self.workflow)
        workflow['input_schema'] = {'type': 'object', 'properties': {'required': {'type': 'string'}},
                                    'required': ['required']}
        call = next(node for node in workflow['nodes'] if node['id'] == 'call_api')
        call['connector']['request']['input_mapping'] = [{'from': '/input/value', 'to': '/query/q'}]
        report = build_workflow_preflight(workflow, {'value': {}}, input_present=True, http_mapping_checks=True)
        self.assertFalse(report['ready'])
        self.assertEqual([issue['code'] for issue in report['issues']], ['input_invalid'])

    def test_opt_in_preflight_does_not_evaluate_aliased_python_request(self):
        from unittest.mock import patch
        workflow = copy.deepcopy(self.workflow)
        call = next(node for node in workflow['nodes'] if node['id'] == 'call_api')
        shared = {'item': 1}
        call['connector']['request']['body'] = {'a': shared, 'b': shared}
        call['connector']['request']['input_mapping'] = [{'from': '/input/value', 'to': '/body/result'}]
        with patch('skill2workflow.preflight._mapped_http_request') as mapping:
            report = build_workflow_preflight(workflow, {'value': 1}, input_present=True, http_mapping_checks=True)
        mapping.assert_not_called()
        self.assertFalse(report['ready'])
        self.assertEqual(report['issues'][0]['code'], 'http_mapping_invalid')

    def test_cli_text_detailed_preflight_identifies_node_and_correction(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workflow = copy.deepcopy(self.workflow)
            call = next(node for node in workflow['nodes'] if node['id'] == 'call_api')
            call['connector']['request']['input_mapping'] = [{'from': '/input/v', 'to': '/query/q'}]
            workflow_path, input_path = root / 'workflow.json', root / 'input.json'
            workflow_path.write_text(json.dumps(workflow))
            input_path.write_text(json.dumps({'v': {'private-value-canary': 1}}))
            status, stdout, stderr = invoke_cli(
                'preflight', str(workflow_path), '--input', str(input_path), '--http-mapping-checks', '--format',
                'text',
            )
            self.assertEqual(status, 1)
            self.assertIn('call_api', stdout)
            self.assertIn('string, number, or boolean', stdout)
            self.assertNotIn('private-value-canary', stdout)
            self.assertEqual(stderr, '')

    def test_http_preflight_schema_preserves_legacy_shape_and_codes(self):
        legacy = load_schema('workflow-preflight-0.1.0.schema.json')
        detailed = load_schema('workflow-preflight-0.2.0.schema.json')
        self.assertEqual(detailed['properties']['schema_version']['const'], 'skill2workflow-workflow-preflight-0.2.0')
        self.assertEqual(detailed['required'], legacy['required'])
        self.assertFalse(detailed['additionalProperties'])
        def expand(schema):
            def resolve(value):
                if isinstance(value, list):
                    return [resolve(item) for item in value]
                if isinstance(value, dict):
                    if "$ref" in value:
                        return resolve(schema["$defs"][value["$ref"].split("/")[-1]])
                    return {key: resolve(item) for key, item in value.items() if key not in ("$defs", "title")}
                return value
            return resolve(schema)

        legacy, detailed = expand(legacy), expand(detailed)
        old_codes = set(legacy['properties']['issues']['items']['properties']['code']['enum'])
        new_codes = set(detailed['properties']['issues']['items']['properties']['code']['enum'])
        self.assertEqual(new_codes - old_codes, {'http_query_value_invalid', 'http_body_parent_invalid',
                                                'http_url_too_large', 'http_body_too_large', 'http_mapping_invalid'})
        self.assertTrue(old_codes <= new_codes)
        normalized = copy.deepcopy(detailed)
        normalized['$id'] = legacy['$id']
        normalized['properties']['schema_version'] = legacy['properties']['schema_version']
        normalized['properties']['issues']['items']['properties']['code'] = legacy['properties']['issues']['items']['properties']['code']
        self.assertEqual(normalized, legacy)

    def test_http_preflight_bounds_issues_without_losing_blocked_node_count(self):
        workflow = copy.deepcopy(self.workflow)
        original = next(node for node in workflow['nodes'] if node['id'] == 'call_api')
        original['connector']['request']['input_mapping'] = [{'from': '/input/v', 'to': '/query/q'}]
        successors = []
        for index in range(69):
            node = copy.deepcopy(original)
            node['id'] = 'more_' + str(index)
            successors.append(node)
        chain = [original] + successors
        for index, node in enumerate(chain):
            node['on_success'] = chain[index + 1]['id'] if index + 1 < len(chain) else 'end'
        workflow['nodes'].extend(successors)
        workflow['edges'] = [{'id': 'edge_' + str(i), 'from': node['id'], 'to': node[key]}
                             for i, (node, key) in enumerate(
                                 (node, key) for node in workflow['nodes']
                                 for key in ('on_success', 'on_failure', 'on_fallback') if node.get(key))]
        report = build_workflow_preflight(workflow, {'v': {}}, input_present=True, http_mapping_checks=True)
        self.assertFalse(report['ready'])
        self.assertEqual(len(report['issues']), 64)
        self.assertEqual(report['summary']['issue_count'], 64)
        self.assertEqual(report['summary']['blocked_node_count'], 70)
        self.assertEqual(sum(node['input_mapping']['status'] == 'blocked' for node in report['nodes']), 70)

    def test_http_preflight_does_not_execute_external_connector_mapping(self):
        from unittest.mock import patch
        workflow = copy.deepcopy(self.workflow)
        call = next(node for node in workflow['nodes'] if node['id'] == 'call_api')
        call['connector']['id'] = 'external_example'
        call['connector']['kind'] = 'external'
        call['connector']['request']['input_mapping'] = [{'from': '/input/v', 'to': '/query/q'}]
        with patch('skill2workflow.preflight._mapped_http_request') as mapping:
            report = build_workflow_preflight(workflow, {'v': {}}, input_present=True, http_mapping_checks=True)
        mapping.assert_not_called()
        self.assertTrue(report['ready'])

    def test_http_assertion_mapping_is_checked_without_altering_workflow_or_input(self):
        workflow = copy.deepcopy(self.workflow)
        call = next(node for node in workflow['nodes'] if node['id'] == 'call_api')
        call['connector'] = {'id': 'http_assert', 'kind': 'http_assert',
                             'request': {'url': 'https://example.invalid/check',
                                         'input_mapping': [{'from': '/input/v', 'to': '/query/q'}]},
                             'assertions': [{'path': '/ok', 'equals': True}]}
        supplied = {'v': {'nested': 'private-value-canary'}}
        before_workflow, before_input = copy.deepcopy(workflow), copy.deepcopy(supplied)
        report = build_workflow_preflight(workflow, supplied, input_present=True, http_mapping_checks=True)
        self.assertFalse(report['ready'])
        self.assertEqual(report['issues'][0]['code'], 'http_query_value_invalid')
        self.assertEqual(workflow, before_workflow)
        self.assertEqual(supplied, before_input)
        self.assertNotIn('private-value-canary', json.dumps(report))

    def test_http_preflight_option_requires_boolean(self):
        for value in (None, 1, 'true', []):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'must be a boolean'):
                build_workflow_preflight(self.workflow, http_mapping_checks=value)

    def test_very_long_array_indices_do_not_require_large_integer_conversion(self):
        import skill2workflow.preflight as preflight_module
        package_root = str(Path(preflight_module.__file__).resolve().parent.parent)
        script = '''
import sys
sys.path.insert(0, sys.argv[1])
from skill2workflow import connectors, preflight
root = {'input': {'items': ['value']}}
for module in (connectors, preflight):
    missing = module._json_pointer_get(root, '/input/items/' + '9' * 900000)
    present = module._json_pointer_get(root, '/input/items/' + '0' * 900000)
    if missing is not module._MISSING or present != 'value':
        raise SystemExit(2)
'''
        try:
            result = subprocess.run([sys.executable, '-I', '-c', script, package_root],
                                    capture_output=True, text=True, timeout=8)
        except subprocess.TimeoutExpired:
            self.fail('array pointer conversion exceeded the regression time bound')
        self.assertEqual(result.returncode, 0, result.stderr[:1000])
        self.assertEqual(result.stdout, '')

    def test_array_mapping_indices_are_bounded_and_consistent(self):
        cases = [('0' * 5000, True), ('9' * 5000, False), ('²', False),
                 ('٠١', True), ('01', True), ('-1', False)]
        for token, ready in cases:
            workflow = copy.deepcopy(self.workflow)
            call = next(node for node in workflow['nodes'] if node['id'] == 'call_api')
            call['connector']['request']['input_mapping'] = [
                {'from': '/input/items/' + token, 'to': '/body/item', 'required': True}]
            with self.subTest(token=token[:4], length=len(token)):
                report = build_workflow_preflight(workflow, {'items': ['private-value', 'private-value']}, input_present=True)
                self.assertEqual(report['ready'], ready)
                self.assertNotIn('private-value', json.dumps(report))
                if not ready:
                    self.assertIn('required_mapping_input_missing', [issue['code'] for issue in report['issues']])

        workflow = copy.deepcopy(self.workflow)
        call = next(node for node in workflow['nodes'] if node['id'] == 'call_api')
        mapping = {'from': '/input/items/²', 'to': '/body/item', 'required': True}
        call['connector']['request']['input_mapping'] = [mapping]
        self.assertTrue(build_workflow_preflight(workflow, {'items': {'²': 'private-value'}}, input_present=True)['ready'])
        mapping['required'] = False
        self.assertTrue(build_workflow_preflight(workflow, {'items': ['private-value']}, input_present=True)['ready'])

    def test_cli_reports_missing_array_mapping_without_echoing_input(self):
        with tempfile.TemporaryDirectory(prefix='private-path-canary-') as temporary:
            root = Path(temporary)
            input_file, workflow_file = root / 'input.json', root / 'workflow.json'
            input_file.write_text(json.dumps({'items': ['private-value-canary']}), encoding='utf-8')
            for token in ('²', '9' * 5000):
                workflow = copy.deepcopy(self.workflow)
                call = next(node for node in workflow['nodes'] if node['id'] == 'call_api')
                call['connector']['request']['input_mapping'] = [
                    {'from': '/input/items/' + token, 'to': '/body/item', 'required': True}]
                workflow_file.write_text(json.dumps(workflow), encoding='utf-8')
                with self.subTest(token=token[:4]):
                    code, stdout, stderr = invoke_cli('preflight', str(workflow_file), '--input', str(input_file))
                    self.assertEqual(code, 1)
                report = json.loads(stdout)
                self.assertFalse(report['ready'])
                self.assertIn('required_mapping_input_missing', [issue['code'] for issue in report['issues']])
                self.assertEqual(stderr, '')
                self.assertNotIn('private-value-canary', stdout)
                self.assertNotIn(temporary, stdout)

    def setUp(self):
        self.workflow = json.loads(
            (Path(__file__).resolve().parents[1] / "examples/workflows/http-connector.workflow.json").read_text()
        )

    def test_missing_mapping_is_blocked_without_echoing_input(self):
        report = build_workflow_preflight(self.workflow)
        self.assertEqual(report["schema_version"], WORKFLOW_PREFLIGHT_SCHEMA_VERSION)
        self.assertFalse(report["ready"])
        self.assertEqual(report["summary"]["blocked_node_count"], 1)
        self.assertEqual(report["issues"][0]["code"], "required_mapping_input_missing")
        self.assertNotIn("example", json.dumps(report))
        self.assertEqual(report["safety"]["connector_calls"], False)
        self.assertEqual(report["safety"]["credentials_resolved"], False)

    def test_supplied_input_makes_mapping_ready(self):
        report = build_workflow_preflight(
            self.workflow,
            {"customer_id": "sensitive-value"},
            input_present=True,
        )
        self.assertTrue(report["ready"])
        self.assertEqual(report["input"]["provided_property_count"], 1)
        mapping = next(node for node in report["nodes"] if node["id"] == "call_api")["input_mapping"]
        self.assertEqual(mapping["status"], "ready")
        self.assertNotIn("sensitive-value", json.dumps(report))

    def test_input_schema_failure_is_value_free(self):
        workflow = copy.deepcopy(self.workflow)
        workflow["input_schema"] = {
            "type": "object",
            "properties": {"customer_id": {"type": "string"}},
            "required": ["customer_id"],
            "additionalProperties": False,
        }
        report = build_workflow_preflight(workflow, {"other": "secret"}, input_present=True)
        self.assertFalse(report["ready"])
        self.assertEqual(report["input"]["status"], "invalid")
        self.assertEqual(report["input"]["error_code"], "input_required")
        self.assertEqual(report["input"]["error_path"], ["input", "customer_id"])
        self.assertNotIn("secret", json.dumps(report))

    def test_cli_preflight_returns_nonzero_for_blocked_input(self):
        output = StringIO()
        with redirect_stdout(output):
            status = main([
                "preflight",
                "examples/workflows/http-connector.workflow.json",
                "--format",
                "json",
            ])
        self.assertEqual(status, 1)
        payload = json.loads(output.getvalue())
        self.assertFalse(payload["ready"])

    def test_cli_preflight_accepts_object_input_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.json"
            path.write_text('{"customer_id":"secret"}')
            output = StringIO()
            with redirect_stdout(output):
                status = main([
                    "preflight",
                    "examples/workflows/http-connector.workflow.json",
                    "--input",
                    str(path),
                ])
        self.assertEqual(status, 0)
        self.assertNotIn("secret", output.getvalue())

    def test_release_target_review_distinguishes_new_idempotent_and_conflicting_versions(self):
        workflow = copy.deepcopy(self.workflow)
        workflow["workflow"]["id"] = "workflow_target_review"
        workflow["workflow"]["name"] = "private candidate name"
        new = build_workflow_release_target_review(workflow)
        same = build_workflow_release_target_review(
            workflow,
            {
                "workflow_id": "workflow_target_review",
                "version": "0.1.0",
                "checksum": new["candidate_checksum"],
            },
        )
        conflict = build_workflow_release_target_review(
            workflow,
            {
                "workflow_id": "workflow_target_review",
                "version": "0.1.0",
                "checksum": "a" * 64,
            },
        )

        self.assertEqual(
            new["schema_version"], WORKFLOW_RELEASE_TARGET_REVIEW_SCHEMA_VERSION
        )
        self.assertEqual(new["target"]["state"], "new")
        self.assertTrue(new["publication_ready"])
        self.assertEqual(same["target"]["state"], "idempotent")
        self.assertTrue(same["publication_ready"])
        self.assertEqual(conflict["target"]["state"], "conflict")
        self.assertFalse(conflict["publication_ready"])
        self.assertNotIn("private candidate name", json.dumps(conflict))

    def test_release_target_review_schema_locks_the_value_free_contract(self):
        schema = load_schema("workflow-release-target-review-0.1.0.schema.json")

        self.assertTrue(schema["additionalProperties"] is False)
        self.assertEqual(
            schema["properties"]["schema_version"]["const"],
            WORKFLOW_RELEASE_TARGET_REVIEW_SCHEMA_VERSION,
        )
        self.assertCountEqual(
            schema["required"],
            [
                "schema_version",
                "workflow",
                "candidate_checksum",
                "target",
                "publication_ready",
                "empty_trigger_ready",
                "summary",
                "issues",
                "safety",
            ],
        )
        self.assertEqual(
            schema["$defs"][schema["properties"]["target"]["$ref"].split("/")[-1]]["properties"]["state"]["enum"],
            ["new", "idempotent", "conflict"],
        )
