import json
from pathlib import Path
from tempfile import TemporaryDirectory
from tests.support.quickstart import QuickstartCase
from unittest.mock import Mock, patch

from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.quickstart import initialize_quickstart_workspace
from skill2workflow.triggers import MAX_TRIGGER_INPUT_BYTES
from tests.support.cli import invoke_cli


SCHEMA = {'type': 'object', 'properties': {
    'customer_id': {'type': 'string', 'minLength': 1},
    'count': {'type': 'integer', 'minimum': 1}},
    'required': ['customer_id', 'count'], 'additionalProperties': False}
INPUT = {'customer_id': 'business-input-canary', 'count': 2}
HTTP = {'request': {'method': 'POST', 'url': 'https://example.invalid/tasks',
                   'input_mapping': [{'from': '/input/customer_id', 'to': '/body/id'},
                                     {'from': '/input/count', 'to': '/body/count'}]}}


def write_skill(parent, network_first=False, assertion=False):
    source = parent / 'private-source.SKILL.md'
    schema = dict(SCHEMA, required=[]) if network_first else SCHEMA
    http = {'request': dict(HTTP['request'], input_mapping=[])} if network_first else HTTP
    if assertion:
        annotation = 'http_assert ' + json.dumps({'request': {'url': 'https://example.invalid/result'},
                                                'assertions': [{'path': '/ready', 'equals': True}]})
    else:
        annotation = 'http ' + json.dumps(http)
    steps = ['Review <!-- skill2workflow: human_gate -->',
             'Submit <!-- skill2workflow: ' + annotation + ' -->', 'Deliver']
    if network_first:
        steps[0], steps[1] = steps[1], steps[0]
    source.write_text('---\nname: input-quickstart\n---\n'
                      '<!-- skill2workflow: input_schema ' + json.dumps(schema) + ' -->\n## Steps\n'
                      + '\n'.join(str(index) + '. ' + step for index, step in enumerate(steps, 1)) + '\n',
                      encoding='utf-8')
    return source


class QuickstartInputTests(QuickstartCase):
    def test_preview_reuses_validation_of_the_compiled_workflow_and_canonical_input(self):
        from skill2workflow import compiler, triggers

        check_graph = Mock(wraps=compiler.validate_workflow_structured)
        workspace = self.root / "workspace"
        value = {"data": "旅程" * (MAX_TRIGGER_INPUT_BYTES // 16)}
        with patch.object(compiler, "validate_workflow_structured", check_graph), \
                patch("skill2workflow.preflight.validate_workflow_structured", check_graph), \
                patch.object(triggers, "encode_finite_json", wraps=triggers.encode_finite_json) as encode_input:
            result = initialize_quickstart_workspace(workspace, trigger_input=value, dry_run=True)

        self.assertTrue(result["ready"])
        self.assertEqual(result["input"]["provided_property_count"], 1)
        self.assertFalse(workspace.exists())
        self.assertEqual(check_graph.call_count, 1)
        self.assertEqual(encode_input.call_count, 1)

    def test_advanced_quickstart_preview_checks_the_compiled_graph_once(self):
        from skill2workflow import compiler

        skill = self.root / "advanced.md"
        skill.write_text(
            "## Steps\n"
            "1. Review order <!-- skill2workflow: human_gate -->\n"
            '2. Wait for completion <!-- skill2workflow: timer {"delay_ms":500} -->\n',
            encoding="utf-8",
        )
        destination = self.root / "advanced-workspace"
        with patch.object(compiler, "validate_workflow_structured", wraps=compiler.validate_workflow_structured) as check:
            result = initialize_quickstart_workspace(destination, skill_path=skill, dry_run=True)

        self.assertTrue(result["ready"])
        self.assertFalse(destination.exists())
        check.assert_called_once()

    def test_initial_dag_paths_must_reach_approval_before_an_external_action(self):
        branch = 'Inspect <!-- skill2workflow: http {"request":{"url":"https://example.invalid"}} -->'
        flows = [
            (['Collect <!-- skill2workflow: parallel {"branches":[2,3],"next":4,"max_concurrency":2} -->',
              'Inspect bill <!-- skill2workflow: step {"next":4} -->', branch, 'Review <!-- skill2workflow: human_gate -->'], False),
            (['Choose <!-- skill2workflow: decision {"branches":[{"when":{"path":"/input/x","exists":true},"to":2}],"default":3} -->',
              branch, 'Review <!-- skill2workflow: human_gate -->'], False),
            (['Choose <!-- skill2workflow: decision {"branches":[{"when":{"path":"/input/x","exists":true},"to":2}],"default":3} -->',
              'Review first <!-- skill2workflow: human_gate -->', 'Review alternate <!-- skill2workflow: human_gate -->'], True),
            (['Wait <!-- skill2workflow: timer {"delay_ms":500} -->', 'Review <!-- skill2workflow: human_gate -->'], False),
        ]
        for steps, accepted in flows:
            with self.subTest(steps=steps), TemporaryDirectory() as temporary:
                parent = Path(temporary)
                skill = parent / "SKILL.md"
                skill.write_text("## Steps\n" + "".join(f"{i}. {step}\n" for i, step in enumerate(steps, 1)))
                root = parent / "workspace"
                with patch("skill2workflow.connectors._open_http_request", side_effect=AssertionError) as transport:
                    if accepted:
                        result = initialize_quickstart_workspace(root, skill_path=skill)
                        self.assertEqual(result["run_status"], "waiting")
                    else:
                        with self.assertRaisesRegex(ValueError, "before the first human gate"):
                            initialize_quickstart_workspace(root, skill_path=skill, dry_run=True)
                        self.assertFalse(root.exists())
                    transport.assert_not_called()

    def test_installed_gate_requires_every_input_and_approval_check(self):
        from scripts import package_smoke
        from scripts.quickstart_input_smoke import INPUT_CHECKS

        checks = dict.fromkeys(INPUT_CHECKS, True)
        for result in (checks, dict(checks, network_prefix_refused=False), dict(checks, reviewed_first_run=False),
                       {k: v for k, v in checks.items() if k != 'reviewed_first_run'},
                       dict(checks, custom_input_rejected_without_http=False),
                       dict(checks, unconfigured_action_refused=False),
                       {key: value for key, value in checks.items()
                        if key != 'custom_input_rejected_without_http'},
                       {'custom_input_waiting': True}):
            with self.subTest(check_count=len(result)), patch('scripts.package_smoke._run', return_value=json.dumps(result)):
                verified = {}
                if result == checks:
                    self.assertTrue(package_smoke._qualify_installed_quickstart_inputs(
                        Path('/test/skill2workflow'), Path('/test'), verified))
                    self.assertEqual(verified, checks)
                else:
                    with self.assertRaisesRegex(RuntimeError, 'qualification failed'):
                        package_smoke._qualify_installed_quickstart_inputs(
                            Path('/test/skill2workflow'), Path('/test'), verified)
                    self.assertEqual(verified, {})

    def test_required_input_is_validated_before_bootstrap_even_when_omitted(self):
        self.assert_refused(write_skill(self.root), "required trigger input property is missing", modes=(False,))

    def test_unconfigured_explicit_action_is_refused_before_initialization_or_preview(self):
        source = self.root / "private-source-canary.md"
        source.write_text("## Steps\n1. Review <!-- skill2workflow: human_gate -->\n"
                          "2. Run private-command-canary <!-- skill2workflow: http {} -->\n", encoding="utf-8")
        self.assert_refused(source, r"^Invalid Skill step annotation\Z", private=("private-command-canary", str(source)))

    def test_first_refusal_follows_execution_order_and_can_be_corrected_in_the_same_skill(self):
        from tests.test_quickstart_handoff import _cli
        gate = 'Review <!-- skill2workflow: human_gate -->'
        placeholder = 'Run private-command-canary'
        action = 'Submit <!-- skill2workflow: http {"request":{"url":"https://private-url-canary.invalid/"}} -->'
        with TemporaryDirectory() as temporary, patch('skill2workflow.connectors._open_http_request') as transport, \
                patch('skill2workflow.quickstart._provision_service_workspace') as provision:
            parent = Path(temporary).resolve()
            skill, root = parent / 'private-source-canary.md', parent / 'workspace'
            for steps, reason, pointer in (
                    ([action, gate], 'before the first human gate', '/nodes/1 (recorded Skill line 4)'),
                    ([gate, placeholder], None, None),
                    ([gate, action], None, None)):
                skill.write_text('\n## Steps\n\n' + ''.join(f'{i}. {step}\n' for i, step in enumerate(steps, 1)),
                                 encoding='utf-8')
                for mode in ('json', 'text'):
                    args = ['quickstart', '--root', str(root), '--skill', str(skill), '--dry-run', '--format', mode]
                    status, out, err = _cli(*args)
                    if reason:
                        self.assertEqual((status, out), (1, ''))
                        self.assertIn(reason, err)
                        self.assertIn('Source field: ' + pointer + '.', err)
                        self.assertNotIn('private-', err)
                        self.assertNotIn(temporary, err)
                    else:
                        self.assertEqual((status, err), (0, ''))
                        self.assertTrue(json.loads(out)['ready'] if mode == 'json' else out.startswith('READY\n'))
                    self.assertFalse(root.exists())
            provision.assert_not_called()
            transport.assert_not_called()

    def test_gate_location_uses_the_compiled_index_not_visit_order_or_source_strings(self):
        from skill2workflow.quickstart import _require_pre_effect_gate
        workflow = {'entry': 'start', 'nodes': [
            {'id': 'private-action', 'type': 'tool_call', 'connector': {'id': 'http'},
             'metadata': {'source': {'kind': 'ordered_step', 'line': 'private-line', 'file': 'private-file'}}},
            {'id': 'gate', 'type': 'human_gate'},
            {'id': 'start', 'type': 'start', 'on_success': 'private-action'},
        ]}
        with self.assertRaises(ValueError) as failure:
            _require_pre_effect_gate(workflow)
        message = str(failure.exception)
        self.assertTrue(message.endswith('Source field: /nodes/0.'))
        self.assertNotIn('recorded Skill line', message)
        self.assertNotIn('private-', message)

    def test_cli_refuses_unconfigured_action_without_source_or_workspace(self):
        source = self.root / "private-source-canary.md"
        source.write_text("## Steps\n1. Review <!-- skill2workflow: human_gate -->\n"
                          "2. Run private-command-canary <!-- skill2workflow: http {} -->\n", encoding="utf-8")
        self.assert_cli_refused(source, "Invalid Skill step annotation", workspace=self.root / "private-workspace-canary",
                                private=("private-",))

    def test_ordinary_command_prose_is_descriptive_without_an_http_binding(self):
        from skill2workflow.compiler import compile_ir_to_workflow, validate_workflow
        from skill2workflow.executor import LocalExecutor
        from skill2workflow.parser import parse_skill_text
        workflow = compile_ir_to_workflow(parse_skill_text(
            '## Steps\n1. Review <!-- skill2workflow: human_gate -->\n2. Run a command\n'))
        self.assertEqual(validate_workflow(workflow), [])
        self.assertEqual(workflow['nodes'][2]['type'], 'step')
        self.assertNotIn('connector', workflow['nodes'][2])
        with TemporaryDirectory() as temporary, patch('skill2workflow.connectors._open_http_request') as transport:
            executor = LocalExecutor(Path(temporary))
            waiting = executor.run(workflow)
            self.assertEqual(waiting['status'], 'waiting')
            completed = executor.resume(waiting['run_id'])
            self.assertEqual(completed['status'], 'completed')
            transport.assert_not_called()

    def test_valid_input_reaches_approval_without_http_and_survives_resume(self):
        with TemporaryDirectory() as temporary, patch('skill2workflow.connectors._open_http_request',
                                                     return_value=(201, {}, b'{}')) as transport:
            parent = Path(temporary)
            source = write_skill(parent)
            root = parent / 'workspace'
            supplied = dict(INPUT)
            result = initialize_quickstart_workspace(root, port=0, skill_path=source,
                                                    trigger_input=supplied, token_factory=lambda: 'q' * 48)
            supplied['count'] = 99
            control = LocalControlPlane(root / 'state', storage='sqlite')
            state = control.get_run(result['run_id'])
            self.assertEqual(state['status'], 'waiting')
            self.assertEqual(state['context']['input'], INPUT)
            self.assertEqual(state['context']['trigger']['source'], 'quickstart')
            transport.assert_not_called()
            self.assertNotIn('business-input-canary', json.dumps(result))
            self.assertNotIn(str(source), json.dumps(result))
            self.assertFalse((root / 'example' / 'input.json').exists())
            completed = control.resume_published_run(result['run_id'])
            self.assertEqual(completed['status'], 'completed')
            self.assertEqual(json.loads(transport.call_args.kwargs['body']), {'id': INPUT['customer_id'], 'count': 2})
            self.assertNotIn('business-input-canary', json.dumps(control.list_audit_events()))

    def test_invalid_contract_values_leave_no_workspace_token_or_network(self):
        source = write_skill(self.root)
        for value in ({}, {"customer_id": 123, "count": 2}, {"customer_id": "private-value", "count": 0},
                      dict(INPUT, extra="private-value")):
            with self.subTest(keys=tuple(value)):
                self.assert_refused(source, "", modes=(False,), trigger_input=value, private=("private-value",))

    def test_rejecting_the_input_aware_initial_gate_suppresses_http(self):
        with TemporaryDirectory() as temporary, patch('skill2workflow.connectors._open_http_request') as transport:
            parent = Path(temporary)
            root = parent / 'workspace'
            result = initialize_quickstart_workspace(root, port=0, skill_path=write_skill(parent),
                                                    trigger_input=INPUT, token_factory=lambda: 'q' * 48)
            state = LocalControlPlane(root / 'state', storage='sqlite').resume_published_run(
                result['run_id'], approved=False)
            self.assertEqual(state['status'], 'failed')
            transport.assert_not_called()

    def test_input_normalization_is_bounded_finite_and_value_free_before_bootstrap(self):
        cyclic = {}
        cyclic['self'] = cyclic
        for value in ([], {'value': float('nan')}, {'value': float('inf')}, cyclic,
                      {'value': object()}, {'value': 'private-value' + 'x' * MAX_TRIGGER_INPUT_BYTES}):
            with self.subTest(value_type=type(value).__name__), TemporaryDirectory() as temporary:
                root = Path(temporary) / 'workspace'
                token = Mock(return_value='q' * 48)
                with self.assertRaisesRegex(ValueError, 'quickstart input must be a finite JSON object') as rejected:
                    initialize_quickstart_workspace(root, trigger_input=value, token_factory=token)
                self.assertNotIn('private-value', str(rejected.exception))
                token.assert_not_called()
                self.assertFalse(root.exists())

    def test_network_before_the_first_gate_is_refused_without_bootstrap(self):
        for assertion in (False, True):
            with self.subTest(assertion=assertion), TemporaryDirectory() as temporary, patch(
                    'skill2workflow.connectors._open_http_request', return_value=(200, {}, b'{"ready":true}')) as transport:
                parent = Path(temporary)
                source = write_skill(parent, network_first=True, assertion=assertion)
                root = parent / 'workspace'
                token = Mock(return_value='q' * 48)
                with self.assertRaisesRegex(ValueError, 'before the first human gate'):
                    initialize_quickstart_workspace(root, skill_path=source, token_factory=token)
                token.assert_not_called()
                transport.assert_not_called()
                self.assertFalse(root.exists())

    def test_cli_accepts_input_file_without_echoing_values_or_source_paths(self):
        with TemporaryDirectory() as temporary:
            parent = Path(temporary)
            source = write_skill(parent)
            input_file = parent / 'private-input.json'
            input_file.write_text(json.dumps(INPUT), encoding='utf-8')
            root = parent / 'workspace'
            status, stdout, stderr = invoke_cli(
                'quickstart', '--root', str(root), '--skill', str(source), '--input', str(input_file), '--port',
                '0',
            )
            self.assertEqual(status, 0, stderr)
            result = json.loads(stdout)
            self.assertEqual(result['run_status'], 'waiting')
            self.assertNotIn('business-input-canary', stdout)
            self.assertNotIn(str(input_file), stdout)
            self.assertNotIn(str(source), stdout)
            state = LocalControlPlane(root / 'state', storage='sqlite').get_run(result['run_id'])
            self.assertEqual(state['context']['input'], INPUT)

    def test_cli_bad_input_files_fail_before_creating_the_workspace(self):
        for raw in (b'null', b'[]', b'{private-input-canary}', b'{"x":"\xff"}',
                    b'{"value":NaN}', b' ' * (8 * 1024 * 1024 + 1)):
            with self.subTest(prefix=raw[:20]), TemporaryDirectory() as temporary:
                parent = Path(temporary)
                input_file = parent / 'private-input.json'
                input_file.write_bytes(raw)
                root = parent / 'workspace'
                status, stdout, stderr = invoke_cli('quickstart', '--root', str(root), '--input', str(input_file))
                self.assertEqual(status, 1)
                self.assertFalse(root.exists())
                self.assertNotIn('private-input-canary', stdout + stderr)

    def test_empty_explicit_input_is_supported_but_omission_keeps_legacy_context(self):
        with TemporaryDirectory() as temporary:
            parent = Path(temporary)
            for explicit in (False, True):
                root = parent / str(explicit)
                kwargs = {'trigger_input': {}} if explicit else {}
                result = initialize_quickstart_workspace(root, port=0, token_factory=lambda: 'q' * 48, **kwargs)
                context = LocalControlPlane(root / 'state', storage='sqlite').get_run(result['run_id'])['context']
                self.assertEqual(context.get('input', {}), {})
                self.assertEqual('trigger' in context, explicit)
