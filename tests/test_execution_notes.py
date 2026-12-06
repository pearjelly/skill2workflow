import copy
import json
import unicodedata
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from skill2workflow import explain
from skill2workflow.cli import main
from skill2workflow.compiler import compile_ir_to_workflow
from skill2workflow.executor import LocalExecutor
from skill2workflow.parser import parse_skill_text
from tests.test_explain import _workflow


SKILL = '''---
name: execution-notes
description: Review actual execution boundaries.
---
<HARD-GATE>
Never deliver before approval.
</HARD-GATE>
## Steps
1. Prepare account context
2. Ask user for approval
3. Run CRM update command
4. Verify CRM result
'''


class ExecutionNotesTests(TestCase):
    def test_control_nodes_have_executable_notes_and_schema_valid_behavior(self):
        schema = json.loads((Path(__file__).resolve().parents[1] / "schemas/workflow-explanation-page-0.1.0.schema.json").read_bytes())
        behavior_schema = schema["$defs"]["node"]["properties"]["behavior"]
        self.assertEqual(set(behavior_schema) - {"type", "title"}, {"enum"})
        self.assertEqual(behavior_schema.get("type", "string"), "string")
        for kind in ("decision", "parallel", "for_each", "sub_workflow", "timer", "wait_signal"):
            with self.subTest(kind=kind):
                facts = explain.node_execution_facts({"type": kind}, 1, {})
                self.assertEqual(facts["behavior"], kind)
                self.assertIn(facts["behavior"], behavior_schema["enum"])
                self.assertNotIn("records progress", explain.describe_node_execution(facts))

    def test_http_target_notes_point_to_dsl_and_only_valid_recorded_skill_lines(self):
        workflow = _workflow()
        node = workflow['nodes'][2]
        for request, field in ((None, 'request'), ({}, 'request/url'),
                               ({'url': 'https://'}, 'request/url')):
            node['connector']['request'] = request
            for kind, line, valid in [('ordered_step', 22, True), ('other', 22, False),
                                      ('ordered_step', '22', False), ('ordered_step', True, False),
                                      ('ordered_step', 0, False), ('ordered_step', 2097153, False)]:
                with self.subTest(request=request, line=line, kind=kind):
                    node['metadata'] = {'source': {'kind': kind, 'line': line, 'file': 'private-path', 'text': 'private-text'}}
                    notes = explain.render_workflow_execution_notes(workflow, include_plan=False)
                    self.assertIn(f'Source field: /nodes/2/connector/{field}', notes)
                    self.assertEqual('recorded Skill line 22' in notes, valid)
                    if not valid:
                        self.assertNotIn('recorded Skill line', notes)
                    self.assertNotIn('private-path', notes)
                    self.assertNotIn('private-text', notes)
        node['connector']['request'] = {'url': 'https://example.invalid'}
        self.assertNotIn('Source field:', explain.render_workflow_execution_notes(workflow))

    def test_notes_distinguish_enabled_dispatch_retries_from_configuration_on_other_nodes(self):
        workflow = _workflow()
        workflow['policies']['default_retry'] = {'max_attempts': 2, 'backoff_ms': 125}
        tool = next(n for n in workflow['nodes'] if n['type'] == 'tool_call')
        for retry, expected, enabled in (
            ({}, '1 initial attempt + up to 2 retries (125 ms before each retry)', 1),
            ({'max_attempts': 1}, '1 initial attempt + up to 1 retry (125 ms before each retry)', 1),
            ({'max_attempts': None, 'backoff_ms': 0}, '1 initial attempt + up to 2 retries (0 ms before each retry)', 1),
            ({'max_attempts': 0}, '1 attempt; no retries', 0),
        ):
            with self.subTest(retry=retry):
                tool['retry'] = retry
                report = explain.build_workflow_explanation(workflow)
                self.assertGreater(report['summary']['retrying_node_count'], enabled)
                self.assertNotIn('Dispatch limit per visit', explain.render_workflow_explanation_text(report))
                for include_plan in (False, True):
                    notes = explain.render_workflow_execution_notes(workflow, include_plan=include_plan)
                    per_node = [line for line in notes.splitlines() if 'Dispatch limit per visit:' in line]
                    self.assertEqual(len(per_node), 1)
                    self.assertTrue(per_node[0].startswith('- call_api:'))
                    self.assertIn(expected, per_node[0])
                    self.assertIn(f'Tool calls with retries enabled: {enabled} of 1.', notes)
        tool['type'] = 'verification'
        notes = explain.render_workflow_execution_notes(workflow)
        self.assertNotIn('Dispatch limit per visit:', notes)
        self.assertIn('No tool calls; connector retries do not apply.', notes)

    def test_notes_only_does_not_require_an_unused_json_plan_to_fit(self):
        skill = "## Steps\n1. Review <!-- skill2workflow: human_gate -->\n" + "".join(
            str(index + 2) + ". Record stage " + str(index) + "\n" for index in range(100)
        )
        workflow = compile_ir_to_workflow(parse_skill_text(skill))
        with self.assertRaisesRegex(ValueError, 'workflow explanation exceeds 65536 bytes'):
            explain.build_workflow_explanation(workflow)
        notes = explain.render_workflow_execution_notes(workflow, include_plan=False)
        self.assertLess(len(notes.encode('utf-8')), explain.MAX_WORKFLOW_EXPLANATION_BYTES)
        for node in workflow['nodes']:
            self.assertIn('- ' + node['id'] + ':', notes)

    def test_notes_only_preserves_workflow_validation_and_node_bounds(self):
        with self.assertRaisesRegex(ValueError, 'workflow document must be a JSON object'):
            explain.render_workflow_execution_notes([], include_plan=False)
        workflow = _workflow()
        workflow['entry'] = 'missing-entry'
        with self.assertRaises(ValueError):
            explain.render_workflow_execution_notes(workflow, include_plan=False)
        skill = "## Steps\n1. Review <!-- skill2workflow: human_gate -->\n" + "".join(
            str(index + 2) + ". Record stage " + str(index) + "\n" for index in range(1000)
        )
        workflow = compile_ir_to_workflow(parse_skill_text(skill))
        with self.assertRaisesRegex(ValueError, 'supports at most 1000 nodes'):
            explain.render_workflow_execution_notes(workflow, include_plan=False)

    def test_notes_only_reuses_the_same_static_notes_without_repeating_the_plan(self):
        workflow = compile_ir_to_workflow(parse_skill_text(SKILL))
        complete = explain.render_workflow_execution_notes(workflow)
        notes = explain.render_workflow_execution_notes(workflow, include_plan=False)
        marker = 'Execution notes (static; built-in runtime):'
        self.assertEqual(notes, marker + complete.split(marker, 1)[1])
        self.assertNotIn('entry:', notes)
        self.assertIn('records progress only', notes)

    def test_notes_distinguish_recording_decisions_and_missing_http_requests(self):
        workflow = compile_ir_to_workflow(parse_skill_text(SKILL), legacy_inference=True)
        before = copy.deepcopy(workflow)
        with patch('skill2workflow.connectors._open_http_request') as transport, \
             patch('skill2workflow.connectors._apply_http_credentials') as credentials:
            text = explain.render_workflow_execution_notes(workflow)
        self.assertIn('Execution notes (static; built-in runtime):', text)
        self.assertIn('records progress only; does not execute the instruction', text)
        self.assertIn('records progress only; does not verify business results', text)
        self.assertIn('waits for an explicit approve/reject decision', text)
        self.assertIn('HTTP request is missing', text)
        self.assertIn('before credentials or network access', text)
        self.assertIn('does not execute shell/code text', text)
        self.assertIn('Completion does not prove the described business work was done.', text)
        self.assertEqual(workflow, before)
        transport.assert_not_called()
        credentials.assert_not_called()

    def test_notes_do_not_claim_connector_availability_or_dispatch_on_other_node_types(self):
        for node_type, connector_id, expected in (
            ('tool_call', 'http', 'attempts the declared HTTP request'),
            ('tool_call', 'external_demo', 'requires an explicitly registered connector'),
            ('tool_call', 'manual', 'manual connector requires a human_gate'),
            ('step', 'http', 'Connector metadata on this node type is not dispatched.'),
            ('verification', 'http', 'does not verify business results'),
            ('instruction', 'http', 'does not execute the instruction'),
        ):
            workflow = _workflow()
            workflow['nodes'][2]['type'] = node_type
            workflow['nodes'][2]['connector']['id'] = connector_id
            with self.subTest(node_type=node_type, connector_id=connector_id):
                text = explain.render_workflow_execution_notes(workflow)
                self.assertIn(expected, text)
                for private in ('https://private.example/secret', 'Bearer private-header',
                                'private-body', 'private-credential', 'do-not-copy'):
                    self.assertNotIn(private, text)
        self.assertIn('availability, credentials and provider results are not checked', text)
        workflow['nodes'][2]['type'] = 'unknown_type'
        with self.assertRaises(ValueError):
            explain.render_workflow_execution_notes(workflow)

    def test_notes_identify_a_missing_http_url_without_claiming_full_request_validation(self):
        for request in ({}, {'url': ''}, {'url': None}):
            workflow = _workflow()
            workflow['nodes'][2]['connector']['request'] = request
            with self.subTest(request=request):
                text = explain.render_workflow_execution_notes(workflow)
                self.assertIn('HTTP URL is missing', text)
                self.assertIn('Full request validity and service policy are not checked.', text)

    def test_notes_and_preflight_agree_on_http_and_assertion_request_targets(self):
        from skill2workflow.preflight import build_workflow_preflight
        mapping = [{'from': '/input/term', 'to': '/query/term', 'required': False}]
        for connector_id in ('http', 'http_assert'):
            for url, mappings, status in (
                (None, [], 'missing_url'), ('https://', [], 'invalid_url'),
                ('https://example.invalid:bad/private-canary', [], 'invalid_url'),
                ('https://example.invalid/a b', mapping, 'invalid_url'),
                ('https://example.invalid/?q=two words', [], 'invalid_url'),
                ('https://example.invalid/?q=two words', mapping, 'configured'),
                ('https://example.invalid/path#two words', [], 'configured'),
            ):
                with self.subTest(connector_id=connector_id, status=status, url=url):
                    workflow = _workflow()
                    connector = {'id': connector_id, 'kind': 'http', 'request': {'url': url, 'input_mapping': mappings}}
                    if connector_id == 'http_assert':
                        connector['assertions'] = [{'path': '/ready', 'equals': True}]
                    workflow['nodes'][2]['connector'] = connector
                    before = copy.deepcopy(workflow)
                    with patch('skill2workflow.connectors._open_http_request') as transport, \
                         patch('skill2workflow.connectors._apply_http_credentials') as credentials:
                        notes = explain.render_workflow_execution_notes(workflow)
                        report = build_workflow_preflight(workflow, http_request_checks=True)
                    self.assertEqual(report['http_requests'][0]['status'], status)
                    line = next(line for line in notes.splitlines() if line.startswith('- call_api:'))
                    self.assertIn({'missing_url': 'HTTP URL is missing', 'invalid_url': 'HTTP URL is invalid',
                                   'configured': 'attempts an HTTP request' if connector_id == 'http_assert'
                                   else 'attempts the declared HTTP request'}[status], line)
                    self.assertNotIn('example.invalid', line)
                    self.assertNotIn('private-canary', line)
                    self.assertEqual(workflow, before)
                    transport.assert_not_called()
                    credentials.assert_not_called()

    def test_notes_identify_real_http_assertion_as_an_executable_check(self):
        root = Path(__file__).resolve().parents[1]
        workflow = json.loads((root / 'examples/workflows/http-action-flow.workflow.json').read_text())
        workflow['policies']['default_retry'] = {'max_attempts': 1, 'backoff_ms': 125}
        tools = {n['connector']['id']: n for n in workflow['nodes'] if n['type'] == 'tool_call'}
        tools['http']['retry'] = {'max_attempts': 0}
        tools['http_assert']['retry'] = {'backoff_ms': 25}
        text = explain.render_workflow_execution_notes(workflow)
        self.assertIn('attempts an HTTP request and checks the declared JSON assertions', text)
        self.assertIn('Tool calls with retries enabled: 1 of 2.', text)
        assertion = next(line for line in text.splitlines() if line.startswith('- ' + tools['http_assert']['id'] + ':'))
        self.assertIn('up to 1 retry (25 ms before each retry)', assertion)
        self.assertNotIn('https://records.example', text)

    def test_cli_notes_are_opt_in_text_only_and_do_not_modify_source(self):
        workflow = _workflow()
        workflow['nodes'][2]['connector'].pop('request')
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / 'workflow.json'
            source = json.dumps(workflow).encode('utf-8')
            path.write_bytes(source)
            plain, detailed, raw, errors = StringIO(), StringIO(), StringIO(), StringIO()
            with redirect_stdout(plain), redirect_stderr(errors):
                self.assertEqual(main(['explain', str(path), '--draft-review', '--format', 'text']), 0)
            with redirect_stdout(detailed), redirect_stderr(errors):
                self.assertEqual(main(['explain', str(path), '--format', 'text', '--execution-notes']), 0)
            with redirect_stdout(raw), redirect_stderr(errors):
                self.assertEqual(main(['explain', str(path), '--draft-review']), 0)
            report = explain.build_draft_explanation(workflow)
            self.assertEqual(plain.getvalue(), explain.render_workflow_explanation_text(report))
            self.assertEqual(raw.getvalue(), json.dumps(report, ensure_ascii=False, indent=2) + '\n')
            self.assertTrue(detailed.getvalue().startswith(plain.getvalue()))
            self.assertIn('Execution notes (static; built-in runtime):', detailed.getvalue())
            self.assertIn('HTTP request is missing', detailed.getvalue())
            self.assertEqual(errors.getvalue(), '')
            self.assertEqual(path.read_bytes(), source)
            self.assertEqual(list(Path(temporary).iterdir()), [path])

    def test_notes_escape_identifiers_and_retain_source_values(self):
        workflow = _workflow()
        workflow['workflow']['id'] = '流程\x1b[2J\u202e'
        old, new = 'call_api', '调用\r\nFAKE\u2028'
        for node in workflow['nodes']:
            if node['id'] == old:
                node['id'] = new
            for key in ('on_success', 'on_failure', 'on_fallback'):
                if node.get(key) == old:
                    node[key] = new
        for edge in workflow['edges']:
            for key in ('from', 'to'):
                if edge[key] == old:
                    edge[key] = new
        before = copy.deepcopy(workflow)
        text = explain.render_workflow_execution_notes(workflow)
        self.assertIn('调用\\r\\nFAKE\\u2028: attempts', text)
        self.assertFalse(any(unicodedata.category(char) in {'Cc', 'Cf', 'Cs', 'Zl', 'Zp'}
                             for char in text if char != '\n'))
        self.assertEqual(workflow, before)

    def test_cli_oversized_notes_fail_before_printing_a_partial_plan(self):
        workflow = _workflow()
        workflow['workflow']['id'] = '\u202e' * 11000
        explain.build_workflow_explanation(workflow)
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / 'workflow.json'
            path.write_text(json.dumps(workflow), encoding='utf-8')
            output, errors = StringIO(), StringIO()
            with redirect_stdout(output), redirect_stderr(errors):
                self.assertEqual(main(['explain', str(path), '--format', 'text', '--execution-notes']), 1)
            self.assertEqual(output.getvalue(), '')
            self.assertEqual(errors.getvalue(), 'workflow execution notes exceed 65536 bytes\n')

    def test_notes_match_real_recording_pause_and_refused_placeholder(self):
        workflow = compile_ir_to_workflow(parse_skill_text(SKILL), legacy_inference=True)
        call = next(node for node in workflow['nodes'] if node['type'] == 'tool_call')
        call.pop('retry', None)
        workflow['policies']['default_retry'] = {'max_attempts': 2, 'backoff_ms': 125}
        notes = explain.render_workflow_execution_notes(workflow)
        provider = Mock()
        delays = []
        with TemporaryDirectory() as temporary, \
             patch('skill2workflow.connectors._open_http_request') as transport:
            executor = LocalExecutor(Path(temporary), storage='sqlite', credential_provider=provider, sleeper=delays.append)
            waiting = executor.run(workflow)
            self.assertEqual(waiting['status'], 'waiting')
            step = next(node for node in workflow['nodes'] if node['type'] == 'step')
            self.assertEqual(waiting['node_results'][step['id']]['status'], 'completed')
            failed = executor.resume(waiting['run_id'], approved=True)
            self.assertEqual(failed['status'], 'failed')
            self.assertEqual(failed['node_results'][call['id']]['error'], 'http connector requires connector.request')
            self.assertEqual(failed['node_results'][call['id']]['attempts'], 3)
            self.assertEqual(delays, [0.125, 0.125])
            self.assertEqual(executor.get_run(waiting['run_id'])['status'], 'failed')
            transport.assert_not_called()
            provider.resolve.assert_not_called()
        self.assertIn('HTTP request is missing', notes)
        self.assertIn('Tool calls with retries enabled: 1 of 1.', notes)
        self.assertIn('up to 2 retries (125 ms before each retry)', notes)

    def test_recorded_verification_can_complete_without_business_check_or_connector_dispatch(self):
        workflow = _workflow()
        workflow['nodes'][2]['type'] = 'verification'
        runtime = Mock()
        with TemporaryDirectory() as temporary:
            executor = LocalExecutor(Path(temporary), storage='sqlite', connector_runtime=runtime)
            waiting = executor.run(workflow)
            self.assertEqual(waiting['status'], 'waiting')
            completed = executor.resume(waiting['run_id'], approved=True)
            self.assertEqual(completed['status'], 'completed')
            self.assertEqual(completed['node_results']['call_api']['status'], 'completed')
            runtime.execute_connector.assert_not_called()
        text = explain.render_workflow_execution_notes(workflow)
        self.assertIn('does not verify business results', text)
        self.assertIn('Connector metadata on this node type is not dispatched.', text)

    def test_enterprise_fixture_notes_match_real_waiting_and_placeholder_failure_paths(self):
        root = Path(__file__).resolve().parents[1] / 'examples/workflows'
        for name in ('approval-flow', 'sales-follow-up', 'customer-service-escalation',
                     'risk-review', 'operations-analysis'):
            path = root / (name + '.workflow.json')
            original = path.read_bytes()
            workflow = json.loads(original)
            for node in workflow['nodes']:
                binding = node.get('connector', {})
                if binding.get('id') == 'http':
                    self.assertIn('attempts the declared HTTP request', explain.render_workflow_execution_notes(workflow))
                    del binding['request']  # Recreate the legacy placeholder from the shipped example.
            provider = Mock()
            with self.subTest(scenario=name), TemporaryDirectory() as temporary, \
                 patch('skill2workflow.connectors._open_http_request') as transport:
                notes = explain.render_workflow_execution_notes(workflow)
                executor = LocalExecutor(Path(temporary), storage='sqlite', credential_provider=provider)
                state = executor.run(workflow)
                if name == 'operations-analysis':
                    self.assertEqual(state['status'], 'failed')
                else:
                    self.assertEqual(state['status'], 'waiting')
                    state = executor.resume(state['run_id'], approved=True)
                if name == 'approval-flow':
                    self.assertEqual(state['status'], 'completed')
                    self.assertIn('records progress only', notes)
                else:
                    self.assertEqual(state['status'], 'failed')
                    self.assertIn('HTTP request is missing', notes)
                    self.assertTrue(any(result.get('error') == 'http connector requires connector.request'
                                        for result in state['node_results'].values()))
                self.assertEqual(executor.get_run(state['run_id'])['status'], state['status'])
                transport.assert_not_called()
                provider.resolve.assert_not_called()
            self.assertEqual(path.read_bytes(), original)
