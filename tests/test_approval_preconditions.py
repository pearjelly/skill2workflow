import inspect
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.cli import main
from skill2workflow.approval_review import fetch_service_approval_outcome
from skill2workflow.connectors import ConnectorRuntime
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.dashboard import build_run_detail_from_control
from skill2workflow.rehearsal import _FixtureHandler, _serving
from skill2workflow.service_client import ServiceActionError, fetch_run_detail, post_run_resume
from skill2workflow.sqlite_lock_probe import _wal_writer
from skill2workflow.storage import ExecutionFencedError
from tests.support.runtime import serving_entry
from tests.support.storage_layout import split_layout
from tests.support.sqlite import install_run_fixture, before_query
from tests.test_approval_concurrency import _RecordingRuntime, _workflow
from tests.test_http_json_admission import _post
from tests.test_service import AUTH_TOKEN, _service_config


def _sequence(state):
    return next(index + 1 for index in range(len(state['events']) - 1, -1, -1)
                if state['events'][index].get('type') == 'human_gate_waiting')


def _control(root, storage='sqlite', *, legacy=False):
    if legacy:
        split_layout(root, storage)
    runtime = _RecordingRuntime()
    control = LocalControlPlane(root, storage=storage, connector_runtime=runtime,
                                execution_owner='service-owner-a' if storage == 'sqlite' else '')
    control.publish_workflow(_workflow())
    return control, runtime, control.run_published_workflow('workflow_concurrent_approval', '0.1.0')


def _approve_in_wal_writer(_connection, root, run_id):
    runtime = _RecordingRuntime()
    writer = LocalControlPlane(root, storage='sqlite', execution_owner='service-owner-a', connector_runtime=runtime)
    advanced = writer.resume_published_run(run_id, approved=True)
    return advanced['current_node'], runtime.calls


@contextmanager
def _service(root, *, legacy=False):
    config = _service_config(root)
    if legacy:
        split_layout(config.state_dir)
    control = LocalControlPlane(config.state_dir, storage='sqlite')
    control.publish_workflow(_workflow())
    waiting = control.run_published_workflow('workflow_concurrent_approval', '0.1.0')
    with serving_entry(config, ready_timeout=3) as (instance, _):
        runtime = _RecordingRuntime()
        instance.control_plane.executor.connector_runtime = runtime
        yield instance, runtime, waiting, config


class ApprovalPreconditionTests(TestCase):
    def test_fenced_retry_reads_the_committed_suffix_once(self):
        with TemporaryDirectory() as tmp:
            control, runtime, waiting = _control(Path(tmp))
            self.addCleanup(control.close)
            run_id = waiting["run_id"]
            control.resume_published_run(run_id, approved=False)
            committed = control.get_run(run_id)

            class Trace(list):
                reads = 0

                def __getitem__(self, index):
                    if index == len(self) - 1:
                        self.reads += 1
                    return super().__getitem__(index)

            events = Trace(committed["events"])
            observed = {**committed, "events": events}
            with patch.object(control.executor, "get_run", return_value=observed), self.assertRaises(ExecutionFencedError):
                control.resume_published_run(run_id, approved=False, expected_waiting_sequence=10**9)
            self.assertEqual(events.reads, 1)
            self.assertEqual(runtime.calls, [])
            self.assertEqual(control.get_run(run_id), committed)

    def require_guard(self, method):
        self.assertIn('expected_waiting_sequence', inspect.signature(method).parameters)

    def test_repeat_decisions_during_a_provider_write_do_not_project_a_finished_batch(self):
        received, release, posts = threading.Event(), threading.Event(), []

        class Receiver(_FixtureHandler):
            def do_POST(self):
                posts.append(self.path)
                received.set()
                self.reply(201 if release.wait(3) else 503)

        with TemporaryDirectory() as root, _service(Path(root)) as (service, _, _, config), _serving(Receiver) as origin:
            control = service.control_plane
            workflow = _workflow()
            workflow['workflow']['id'] = 'inflight_http'
            workflow['nodes'][2]['connector'] = {'id': 'http', 'kind': 'http', 'request': {
                'method': 'POST', 'url': origin + '/work', 'allowed_origins': [origin]}}
            control.executor.connector_runtime = ConnectorRuntime(http_allowed_origins=[origin])
            control.publish_workflow(workflow)
            first = control.run_published_workflow('inflight_http', '0.1.0')
            rid, sequence = first['run_id'], _sequence(first)
            def decide(approved, guarded):
                body = {'approved': approved}
                if guarded:
                    body['expected_waiting_sequence'] = sequence
                return _post(service.server_address, f'/runs/{rid}/resume', json.dumps(body), token=AUTH_TOKEN)

            with ThreadPoolExecutor(max_workers=1) as pool:
                original = pool.submit(decide, True, True)
                try:
                    self.assertTrue(received.wait(2))
                    active = control.get_run(rid)
                    self.assertEqual((active['status'], active['events'][-1]['type']), ('running', 'connector_started'))
                    before = control.list_audit_events(run_id=rid)
                    for choice, guarded in ((True, True), (True, False), (False, True), (False, False)):
                        self.assertEqual(decide(choice, guarded), (409, {'error': 'run is not waiting'}))
                    url = f'http://127.0.0.1:{service.server_address[1]}'
                    outcome = fetch_service_approval_outcome(url, config.auth_token_file, rid, sequence, approved=True)
                    self.assertEqual((outcome['status'], outcome['recorded_approved']), ('recorded', True))
                    self.assertEqual(control.get_run(rid), active)
                    self.assertEqual(control.list_audit_events(run_id=rid), before)
                finally:
                    release.set()
                self.assertEqual(original.result(), (200, {'run_id': rid, 'status': 'waiting', 'approved': True}))
            self.assertEqual(posts, ['/work'])
            self.assertEqual(control.get_run(rid)['current_node'], 'gate_two')
            self.assertEqual(control.inspect_run_audit(rid)['status'], 'clean')
            rows = control.list_audit_events(run_id=rid)
            self.assertNotIn('run_running', [row['type'] for row in rows])
            self.assertEqual([row['approved'] for row in rows if row['type'] == 'run_resumed'], [True])

    def test_opposite_unguarded_choice_cannot_claim_a_terminal_decision_with_missing_audit(self):
        for storage in ('sqlite', 'json'):
            for choice in (False, True):
                with self.subTest(storage=storage, choice=choice), TemporaryDirectory() as root:
                    control, runtime, first = _control(Path(root), storage, legacy=True)
                    rid = first['run_id']
                    second = control.resume_published_run(rid, expected_waiting_sequence=_sequence(first))
                    before = control.list_audit_events(run_id=rid)
                    with patch.object(control, '_append_missing_audit_events', side_effect=OSError('lost audit')), self.assertRaises(OSError):
                        control.resume_published_run(rid, approved=choice, expected_waiting_sequence=_sequence(second))
                    final = control.get_run(rid)
                    self.assertEqual(final['status'], 'completed' if choice else 'failed')
                    calls = list(runtime.calls)
                    with self.assertRaisesRegex(ValueError, 'not waiting'):
                        control.resume_published_run(rid, approved=not choice)
                    self.assertEqual(control.list_audit_events(run_id=rid), before)
                    self.assertEqual(control.resume_published_run(rid, approved=choice), final)
                    with self.assertRaisesRegex(ValueError, 'not waiting'):
                        control.resume_published_run(rid, approved=choice)
                    self.assertEqual([r['approved'] for r in control.list_audit_events(run_id=rid, event_type='run_resumed')],
                                     [True, choice])
                    self.assertEqual(runtime.calls, calls)

    def test_service_does_not_acknowledge_an_opposite_choice_after_a_repair_only_return(self):
        with TemporaryDirectory() as root, _service(Path(root), legacy=True) as (service, runtime, first, config):
            control, rid = service.control_plane, first['run_id']
            with patch.object(control, '_append_missing_audit_events', side_effect=OSError('lost audit')), self.assertRaises(OSError):
                control.resume_published_run(rid, approved=True)
            second = control.get_run(rid)
            route = f'/runs/{rid}/resume'
            # Legacy repair still fills the old batch, without deciding the next gate.
            self.assertEqual(_post(service.server_address, route, '{"approved":false}', token=AUTH_TOKEN)[0], 409)
            self.assertEqual(control.get_run(rid), second)
            self.assertEqual([e['approved'] for e in control.list_audit_events(run_id=rid, event_type='run_resumed')], [True])
            self.assertEqual(control.inspect_run_audit(rid)['status'], 'clean')
            reviewed = {'approved': False, 'expected_waiting_sequence': _sequence(second)}
            self.assertEqual(_post(service.server_address, route, json.dumps(reviewed), token=AUTH_TOKEN),
                             (200, {'run_id': rid, 'approved': False, 'status': 'failed'}))
            self.assertEqual(runtime.calls, ['effect_one'])

    def test_no_wall_clock_substitution_for_incomplete_decision_or_stop_evidence(self):
        with TemporaryDirectory() as root:
            control, _, first = _control(Path(root))
            rid = first['run_id']
            second = control.resume_published_run(rid)
            seq = _sequence(second)
            final = control.resume_published_run(rid, expected_waiting_sequence=seq)
            audit = control.list_audit_events(run_id=rid)
            started = next(i for i in range(seq, len(final['events'])) if final['events'][i]['type'] == 'connector_started')
            missing_time = {k: v for k, v in final['events'][started].items() if k != 'timestamp'}
            for events in (final['events'][:-1],
                           [*final['events'][:-1], dict(final['events'][-1], node_id='gate_one')],
                           [*final['events'][:-1], dict(final['events'][-1], timestamp=True)],
                           [*final['events'][:started], missing_time, *final['events'][started+1:]],
                           [*final['events'][:seq], dict(final['events'][seq], timestamp=''), *final['events'][seq+1:]]):
                with self.subTest(last=events[-1]['type']):
                    install_run_fixture(control.executor.store, dict(final, events=events))
                    with self.assertRaisesRegex(ValueError, 'not waiting'):
                        control.resume_published_run(rid, expected_waiting_sequence=seq)
                    self.assertEqual(control.list_audit_events(run_id=rid), audit)
                    self.assertEqual(control.get_run(rid)['events'], events)

    def test_run_detail_reads_status_and_waiting_sequence_from_one_sqlite_snapshot(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            _, _, waiting = _control(root)
            reader = LocalControlPlane(root, storage='sqlite')
            store = reader.executor.store
            original = store._connection
            changed = []

            with _wal_writer(store.db_path, _approve_in_wal_writer) as commit:
                opening = before_query(original, "from run_events", lambda: changed.append(commit(root, waiting["run_id"])))
                with patch.object(store, "_connection", opening):
                    report = build_run_detail_from_control(reader, waiting['run_id'])
            latest_wait = [event for event in report['events'] if event['type'] == 'human_gate_waiting'][-1]
            self.assertEqual(report['run']['current_node'], latest_wait['node_id'])
            self.assertEqual(report['run']['current_node'], 'gate_one')
            self.assertEqual(latest_wait['sequence'], _sequence(waiting))
            self.assertEqual(changed, [('gate_two', ['effect_one'])])
            self.assertEqual(reader.get_run(waiting['run_id'])['current_node'], 'gate_two')

    def test_guarded_service_and_cli_reject_stale_observation_without_next_gate_effects(self):
        self.require_guard(post_run_resume)
        with TemporaryDirectory() as directory, _service(Path(directory)) as (service, runtime, waiting, config):
            host, port = service.server_address
            url = 'http://{}:{}'.format(host, port)
            first = fetch_run_detail(url, config.auth_token_file, waiting['run_id'])
            observed = [event for event in first['events'] if event['type'] == 'human_gate_waiting'][-1]['sequence']
            advanced = post_run_resume(url, config.auth_token_file, waiting['run_id'], approved=True,
                                       expected_waiting_sequence=observed)
            self.assertEqual(advanced['status'], 'waiting')
            current = service.control_plane.get_run(waiting['run_id'])
            self.assertEqual(current['current_node'], 'gate_two')
            for approved in (True, False):
                with self.subTest(approved=approved), self.assertRaises(ServiceActionError) as error:
                    post_run_resume(url, config.auth_token_file, waiting['run_id'], approved=approved,
                                    expected_waiting_sequence=observed)
                self.assertEqual(error.exception.status_code, 409)
            self.assertEqual(service.control_plane.get_run(waiting['run_id']), current)
            self.assertEqual(runtime.calls, ['effect_one'])
            fresh = fetch_run_detail(url, config.auth_token_file, waiting['run_id'])
            second = [event for event in fresh['events'] if event['type'] == 'human_gate_waiting'][-1]['sequence']
            self.assertGreater(second, observed)
            output = StringIO()
            with redirect_stdout(output):
                status = main(['service-resume', waiting['run_id'], '--service-url', url,
                               '--auth-token-file', str(config.auth_token_file), '--reject',
                               '--expected-waiting-sequence', str(second)])
            self.assertEqual((status, json.loads(output.getvalue())['status']), (0, 'failed'))
            self.assertEqual(runtime.calls, ['effect_one'])
            self.assertEqual(len(service.control_plane.list_audit_events(
                run_id=waiting['run_id'], event_type='run_resumed')), 2)

    def test_repeated_visits_to_same_gate_require_a_new_waiting_sequence(self):
        self.require_guard(LocalControlPlane.resume_published_run)
        with TemporaryDirectory() as directory:
            runtime = _RecordingRuntime()
            control = LocalControlPlane(Path(directory), storage='sqlite', connector_runtime=runtime,
                                        execution_owner='service-owner-a')
            workflow = _workflow()
            workflow['nodes'] = [node for node in workflow['nodes'] if node['id'] in {'start', 'gate_one', 'effect_one', 'end'}]
            workflow['nodes'][1]['on_failure'] = 'end'
            workflow['nodes'][2]['on_success'] = 'gate_one'
            workflow['edges'] = [{'id': node['id'] + '_' + outcome, 'from': node['id'],
                                  'to': node['on_' + outcome], 'label': outcome}
                                 for node in workflow['nodes'] for outcome in ('success', 'failure')
                                 if 'on_' + outcome in node]
            control.publish_workflow(workflow)
            first = control.run_published_workflow('workflow_concurrent_approval', '0.1.0')
            second = control.resume_published_run(first['run_id'], approved=True,
                                                  expected_waiting_sequence=_sequence(first))
            self.assertEqual(second['current_node'], first['current_node'])
            self.assertGreater(_sequence(second), _sequence(first))
            with self.assertRaises(ExecutionFencedError):
                control.resume_published_run(first['run_id'], approved=True, expected_waiting_sequence=_sequence(first))
            self.assertEqual(control.get_run(first['run_id']), second)
            final = control.resume_published_run(first['run_id'], approved=False,
                                                 expected_waiting_sequence=_sequence(second))
            self.assertEqual(final['status'], 'completed')
            self.assertEqual(runtime.calls, ['effect_one'])

    def test_client_guard_is_optional_exact_and_rejects_invalid_values_before_token_access(self):
        self.require_guard(post_run_resume)
        reply = {'run_id': 'run_precondition', 'status': 'waiting', 'approved': True}
        with patch('skill2workflow.service_client._post_json', return_value=reply) as post:
            post_run_resume('https://service.example', Path('/unused/token'), 'run_precondition', approved=True)
            self.assertEqual(post.call_args.args[3], {'approved': True})
            post_run_resume('https://service.example', Path('/unused/token'), 'run_precondition', approved=True,
                            expected_waiting_sequence=7)
            self.assertEqual(post.call_args.args[3], {'approved': True, 'expected_waiting_sequence': 7})
        for value in (True, False, 0, -1, 1.0, 'private-guard-canary', 1_000_000_001):
            with self.subTest(kind=type(value).__name__), \
                 patch('skill2workflow.service_client.read_service_bearer_token') as token, \
                 patch('skill2workflow.service_client._post_json') as post:
                with self.assertRaises(ValueError) as error:
                    post_run_resume('https://service.example', Path('/unused/token'), 'run_precondition',
                                    approved=True, expected_waiting_sequence=value)
                self.assertNotIn('private-', str(error.exception))
                token.assert_not_called()
                post.assert_not_called()

    def test_control_rejects_invalid_guard_before_loading_run_state(self):
        self.require_guard(LocalControlPlane.resume_published_run)
        with TemporaryDirectory() as directory:
            control = LocalControlPlane(Path(directory), storage='sqlite')
            with patch.object(control.executor, 'get_run') as load:
                for value in (True, 0, -1, 'private-guard-canary', 1_000_000_001):
                    with self.subTest(kind=type(value).__name__), self.assertRaises(ValueError) as error:
                        control.resume_published_run('run_precondition', expected_waiting_sequence=value)
                    self.assertNotIn('private-', str(error.exception))
                load.assert_not_called()
                for options in ({}, {'expected_waiting_sequence': 7}):
                    with self.assertRaisesRegex(ValueError, 'approved must be a boolean'):
                        control.resume_published_run('run_precondition', approved=1, **options)
                load.assert_not_called()

    def test_cli_guard_is_opt_in_and_invalid_arguments_do_not_echo_values(self):
        output = StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit):
            main(['service-resume', '--help'])
        self.assertIn('--expected-waiting-sequence', output.getvalue())
        arguments = ['service-resume', 'run_precondition', '--service-url', 'https://service.example',
                     '--auth-token-file', '/unused/token']
        with patch('skill2workflow.cli.post_run_resume', return_value={
            'run_id': 'run_precondition', 'status': 'failed', 'approved': False}) as post, redirect_stdout(StringIO()):
            self.assertEqual(main(arguments + ['--reject', '--expected-waiting-sequence', '7']), 0)
            post.assert_called_once_with('https://service.example', Path('/unused/token'), 'run_precondition',
                                         approved=False, expected_waiting_sequence=7)
        for value in ('private-guard-canary', '9' * 5000, '0', '-1', '1000000001'):
            errors = StringIO()
            with self.subTest(size=len(value)), patch('skill2workflow.cli.post_run_resume') as post, \
                 redirect_stderr(errors), self.assertRaises(SystemExit) as error:
                main(arguments + ['--expected-waiting-sequence', value])
            self.assertEqual(error.exception.code, 2)
            self.assertTrue(errors.getvalue().endswith(
                'expected waiting sequence must be an integer from 1 through 1000000000\n'))
            self.assertNotIn(repr(value), errors.getvalue())
            if len(value) > 10:
                self.assertNotIn(value, errors.getvalue())
            post.assert_not_called()

    def test_bound_retry_repairs_committed_decision_without_approving_next_gate(self):
        self.require_guard(LocalControlPlane.resume_published_run)
        for storage in ('json', 'sqlite'):
            with self.subTest(storage=storage), TemporaryDirectory() as directory:
                control, runtime, first = _control(Path(directory), storage, legacy=True)
                with patch.object(control, '_append_missing_audit_events', side_effect=OSError('synthetic audit failure')):
                    with self.assertRaises(OSError):
                        control.resume_published_run(first['run_id'], approved=True,
                                                     expected_waiting_sequence=_sequence(first))
                second = control.get_run(first['run_id'])
                self.assertEqual(second['current_node'], 'gate_two')
                with self.assertRaises(ExecutionFencedError):
                    control.resume_published_run(first['run_id'], approved=False,
                                                 expected_waiting_sequence=_sequence(first))
                self.assertEqual(control.list_audit_events(run_id=first['run_id'], event_type='run_resumed'), [])
                repaired = control.resume_published_run(first['run_id'], approved=True,
                                                        expected_waiting_sequence=_sequence(first))
                self.assertEqual(repaired, second)
                self.assertEqual(runtime.calls, ['effect_one'])
                self.assertEqual(len(control.list_audit_events(run_id=first['run_id'], event_type='run_resumed')), 1)
                with self.assertRaises(ExecutionFencedError):
                    control.resume_published_run(first['run_id'], approved=True,
                                                 expected_waiting_sequence=_sequence(first))

    def test_fresh_bound_gate_can_repair_previous_audit_and_apply_its_own_decision(self):
        self.require_guard(LocalControlPlane.resume_published_run)
        with TemporaryDirectory() as directory:
            control, runtime, first = _control(Path(directory), legacy=True)
            with patch.object(control, '_append_missing_audit_events', side_effect=OSError('synthetic audit failure')):
                with self.assertRaises(OSError):
                    control.resume_published_run(first['run_id'], approved=True,
                                                 expected_waiting_sequence=_sequence(first))
            second = control.get_run(first['run_id'])
            final = control.resume_published_run(first['run_id'], approved=False,
                                                 expected_waiting_sequence=_sequence(second))
            self.assertEqual(final['status'], 'failed')
            self.assertEqual(runtime.calls, ['effect_one'])
            decisions = control.list_audit_events(run_id=first['run_id'], event_type='run_resumed')
            self.assertEqual([event['approved'] for event in decisions], [True, False])

    def test_bound_guard_remains_fenced_across_control_to_executor_handoff(self):
        self.require_guard(LocalControlPlane.resume_published_run)
        with TemporaryDirectory() as directory:
            control, runtime, first = _control(Path(directory))
            winner = LocalControlPlane(Path(directory), storage='sqlite', connector_runtime=runtime,
                                       execution_owner='service-owner-a')
            entered, release, outcome = threading.Event(), threading.Event(), {}
            original = control.executor.resume

            def delay(*args, **kwargs):
                entered.set()
                if not release.wait(3):
                    raise AssertionError('synthetic guarded handoff did not release')
                return original(*args, **kwargs)

            def decide():
                try:
                    outcome['state'] = control.resume_published_run(first['run_id'], approved=True,
                                                                    expected_waiting_sequence=_sequence(first))
                except Exception as error:
                    outcome['error'] = error

            worker = threading.Thread(target=decide, daemon=True)
            with patch.object(control.executor, 'resume', side_effect=delay):
                worker.start()
                try:
                    self.assertTrue(entered.wait(2))
                    second = winner.resume_published_run(first['run_id'], approved=True)
                finally:
                    release.set()
                    worker.join(3)
            self.assertFalse(worker.is_alive())
            self.assertIsInstance(outcome.get('error'), ExecutionFencedError)
            self.assertEqual(control.get_run(first['run_id']), second)
            self.assertEqual(runtime.calls, ['effect_one'])

    def test_http_refuses_invalid_or_null_guard_before_control_operation(self):
        with TemporaryDirectory() as directory, _service(Path(directory)) as (service, runtime, waiting, config):
            for value in (None, True, False, 0, -1, 1.0, 'private-guard-canary', 1_000_000_001):
                with self.subTest(kind=type(value).__name__), patch.object(service.control_plane, 'resume_published_run') as resume:
                    status, payload = _post(service.server_address, '/runs/{}/resume'.format(waiting['run_id']),
                                            json.dumps({'approved': True, 'expected_waiting_sequence': value}), token=AUTH_TOKEN)
                    self.assertEqual((status, payload), (400, {'error': 'run resume body must contain approved boolean'}))
                    resume.assert_not_called()
            self.assertEqual(runtime.calls, [])
