import copy
import inspect
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.executor import LocalExecutor
from skill2workflow.service import serve_runtime_service
from skill2workflow.storage import ExecutionFencedError
from tests.support.storage_layout import split_layout
from tests.test_http_json_admission import _post
from tests.test_service import AUTH_TOKEN, _service_config


def _workflow():
    nodes = [
        {'id': 'start', 'type': 'start', 'on_success': 'gate_one'},
        {'id': 'gate_one', 'type': 'human_gate', 'on_success': 'effect_one', 'on_failure': 'failure'},
        {'id': 'effect_one', 'type': 'tool_call', 'connector': {'id': 'recording', 'kind': 'local'}, 'on_success': 'gate_two'},
        {'id': 'gate_two', 'type': 'human_gate', 'on_success': 'effect_two', 'on_failure': 'failure'},
        {'id': 'effect_two', 'type': 'tool_call', 'connector': {'id': 'recording', 'kind': 'local'}, 'on_success': 'effect_three'},
        {'id': 'effect_three', 'type': 'tool_call', 'connector': {'id': 'recording', 'kind': 'local'}, 'on_success': 'end'},
        {'id': 'end', 'type': 'end'},
        {'id': 'failure', 'type': 'failure'},
    ]
    edges = []
    for node in nodes:
        node['title'] = node['id']
        for outcome in ('success', 'failure'):
            if 'on_' + outcome in node:
                edges.append({'id': node['id'] + '_' + outcome, 'from': node['id'],
                              'to': node['on_' + outcome], 'label': outcome})
    return {'schema_version': '0.1.0',
            'workflow': {'id': 'workflow_concurrent_approval', 'version': '0.1.0',
                         'name': 'Concurrent approval', 'status': 'draft'},
            'entry': 'start', 'nodes': nodes, 'edges': edges}


class _RecordingRuntime:
    def __init__(self, block_second=False):
        self.calls = []
        self.block_second = block_second
        self.second_started = threading.Event()
        self.release_second = threading.Event()

    def execute_connector(self, node, credential_provider=None, context=None):
        self.calls.append(node['id'])
        if self.block_second and node['id'] == 'effect_two':
            self.second_started.set()
            if not self.release_second.wait(3):
                raise AssertionError('synthetic second effect did not release')
        return {'status': 'completed', 'connector': {'id': 'recording', 'kind': 'local'}, 'output': {}}


def _invoke(control, run_id, outcome):
    try:
        outcome['state'] = control.resume_published_run(run_id, approved=True)
    except Exception as error:
        outcome['error'] = error


class ApprovalConcurrencyTests(TestCase):
    def test_control_snapshot_survives_a_delayed_executor_handoff(self):
        with TemporaryDirectory() as directory:
            runtime = _RecordingRuntime()
            winner = LocalControlPlane(Path(directory), storage='sqlite', connector_runtime=runtime,
                                       execution_owner='service-owner-a')
            winner.publish_workflow(_workflow())
            waiting = winner.run_published_workflow('workflow_concurrent_approval', '0.1.0')
            stale = LocalControlPlane(Path(directory), storage='sqlite', connector_runtime=runtime,
                                      execution_owner='service-owner-a')
            entered, release, outcome = threading.Event(), threading.Event(), {}
            original_resume = stale.executor.resume

            def delay_executor(*args, **kwargs):
                entered.set()
                if not release.wait(3):
                    raise AssertionError('synthetic executor handoff did not release')
                return original_resume(*args, **kwargs)

            worker = threading.Thread(target=_invoke, args=(stale, waiting['run_id'], outcome), daemon=True)
            with patch.object(stale.executor, 'resume', side_effect=delay_executor):
                worker.start()
                try:
                    self.assertTrue(entered.wait(2))
                    current = winner.resume_published_run(waiting['run_id'], approved=True)
                    self.assertEqual(current['current_node'], 'gate_two')
                finally:
                    release.set()
                    worker.join(3)
            self.assertFalse(worker.is_alive())
            self.assertEqual(runtime.calls, ['effect_one'])
            self.assertIsInstance(outcome.get('error'), ExecutionFencedError)
            self.assertEqual(winner.get_run(waiting['run_id']), current)
            self.assertEqual(len(winner.list_audit_events(run_id=waiting['run_id'], event_type='run_resumed')), 1)
            self.assertEqual(winner.resume_published_run(waiting['run_id'], approved=False)['status'], 'failed')
            self.assertEqual(runtime.calls, ['effect_one'])

    def test_http_request_cannot_approve_the_next_gate_during_executor_handoff(self):
        with TemporaryDirectory() as directory:
            config = _service_config(Path(directory))
            control = LocalControlPlane(config.state_dir, storage='sqlite')
            control.publish_workflow(_workflow())
            waiting = control.run_published_workflow('workflow_concurrent_approval', '0.1.0')
            ready, holder = threading.Event(), {}
            service_thread = threading.Thread(target=serve_runtime_service, kwargs={
                'config': config,
                'ready_callback': lambda instance: (holder.update(service=instance), ready.set()),
            }, daemon=True)
            service_thread.start()
            entered, release, outcome = threading.Event(), threading.Event(), {}
            request_thread = None
            try:
                self.assertTrue(ready.wait(3))
                instance, runtime = holder['service'], _RecordingRuntime()
                instance.control_plane.executor.connector_runtime = runtime
                original_resume = instance.control_plane.executor.resume

                def delay_first_request(*args, **kwargs):
                    if not entered.is_set():
                        entered.set()
                        if not release.wait(3):
                            raise AssertionError('synthetic HTTP handoff did not release')
                    return original_resume(*args, **kwargs)

                route = '/runs/{}/resume'.format(waiting['run_id'])

                def submit_old_request():
                    try:
                        outcome['response'] = _post(instance.server_address, route, '{"approved":true}', token=AUTH_TOKEN)
                    except Exception as error:
                        outcome['error'] = error

                with patch.object(instance.control_plane.executor, 'resume', side_effect=delay_first_request):
                    request_thread = threading.Thread(target=submit_old_request, daemon=True)
                    request_thread.start()
                    try:
                        self.assertTrue(entered.wait(2))
                        status, payload = _post(instance.server_address, route, '{"approved":true}', token=AUTH_TOKEN)
                        self.assertEqual((status, payload['status']), (200, 'waiting'))
                        self.assertEqual(control.get_run(waiting['run_id'])['current_node'], 'gate_two')
                    finally:
                        release.set()
                        request_thread.join(3)
                    self.assertFalse(request_thread.is_alive())
                    self.assertEqual(runtime.calls, ['effect_one'])
                    self.assertEqual(outcome.get('response'), (409, {'error': 'run is not waiting'}))
                    self.assertEqual(control.get_run(waiting['run_id'])['current_node'], 'gate_two')
                    self.assertEqual(len(control.list_audit_events(run_id=waiting['run_id'], event_type='run_resumed')), 1)
                    status, payload = _post(instance.server_address, route, '{"approved":false}', token=AUTH_TOKEN)
                    self.assertEqual((status, payload['status']), (200, 'failed'))
                    self.assertEqual(runtime.calls, ['effect_one'])
            finally:
                release.set()
                if request_thread is not None:
                    request_thread.join(3)
                if 'service' in holder:
                    holder['service'].begin_shutdown()
                service_thread.join(3)
                self.assertFalse(service_thread.is_alive())

    def test_supplied_resume_snapshot_is_copied_and_cannot_target_another_run(self):
        with TemporaryDirectory() as directory:
            runtime = _RecordingRuntime()
            executor = LocalExecutor(Path(directory), storage='sqlite', connector_runtime=runtime,
                                     execution_owner='service-owner-a')
            first, second = executor.run(_workflow()), executor.run(_workflow())
            before = copy.deepcopy(first)
            self.assertIn('expected_state', inspect.signature(executor.resume).parameters)
            with self.assertRaises(ExecutionFencedError):
                executor.resume(second['run_id'], approved=True, expected_state=first)
            self.assertEqual(executor.get_run(second['run_id']), second)
            self.assertEqual(runtime.calls, [])
            rejected = executor.resume(first['run_id'], approved=False, expected_state=first)
            self.assertEqual(rejected['status'], 'failed')
            self.assertEqual(first, before)
            self.assertEqual(runtime.calls, [])
            # Existing direct callers still load the current state themselves.
            self.assertEqual(executor.resume(second['run_id'], approved=False)['status'], 'failed')

    def test_old_waiting_snapshot_cannot_reclaim_a_later_gate_or_repeat_effects(self):
        with TemporaryDirectory() as directory:
            runtime = _RecordingRuntime()
            winner = LocalControlPlane(Path(directory), storage='sqlite', connector_runtime=runtime,
                                       execution_owner='service-owner-a')
            winner.publish_workflow(_workflow())
            waiting = winner.run_published_workflow('workflow_concurrent_approval', '0.1.0')
            stale = LocalControlPlane(Path(directory), storage='sqlite', connector_runtime=runtime,
                                      execution_owner='service-owner-a')
            loaded, release = threading.Event(), threading.Event()
            original_claim = stale.executor.store.claim_execution

            def delay_claim(*args, **kwargs):
                loaded.set()
                if not release.wait(3):
                    raise AssertionError('synthetic stale decision did not release')
                return original_claim(*args, **kwargs)

            outcome = {}
            worker = threading.Thread(target=_invoke, args=(stale, waiting['run_id'], outcome), daemon=True)
            with patch.object(stale.executor.store, 'claim_execution', side_effect=delay_claim):
                worker.start()
                try:
                    self.assertTrue(loaded.wait(2))
                    current = winner.resume_published_run(waiting['run_id'], approved=True)
                    self.assertEqual((current['status'], current['current_node']), ('waiting', 'gate_two'))
                finally:
                    release.set()
                    worker.join(3)
            self.assertFalse(worker.is_alive())
            self.assertEqual(runtime.calls, ['effect_one'])
            self.assertIsInstance(outcome.get('error'), ExecutionFencedError)
            self.assertEqual(winner.get_run(waiting['run_id']), current)
            self.assertEqual(len(winner.list_audit_events(run_id=waiting['run_id'], event_type='run_resumed')), 1)
            rejected = winner.resume_published_run(waiting['run_id'], approved=False)
            self.assertEqual(rejected['status'], 'failed')
            self.assertEqual(runtime.calls, ['effect_one'])

    def test_finishing_old_request_cannot_clear_new_execution_fencing(self):
        with TemporaryDirectory() as directory:
            runtime = _RecordingRuntime(block_second=True)
            control = LocalControlPlane(Path(directory), storage='sqlite', connector_runtime=runtime,
                                        execution_owner='service-owner-a')
            control.publish_workflow(_workflow())
            waiting = control.run_published_workflow('workflow_concurrent_approval', '0.1.0')
            first_saved, release_first = threading.Event(), threading.Event()
            original_drive = control.executor._drive

            def delay_old_cleanup(state):
                result = original_drive(state)
                if threading.current_thread().name == 'first-decision':
                    first_saved.set()
                    if not release_first.wait(3):
                        raise AssertionError('synthetic first decision did not release')
                return result

            first, second = {}, {}
            old = threading.Thread(name='first-decision', target=_invoke,
                                   args=(control, waiting['run_id'], first), daemon=True)
            new = threading.Thread(name='second-decision', target=_invoke,
                                   args=(control, waiting['run_id'], second), daemon=True)
            with patch.object(control.executor, '_drive', side_effect=delay_old_cleanup):
                old.start()
                try:
                    self.assertTrue(first_saved.wait(2))
                    # The first gate and its decision audit commit together even while
                    # the original request is still returning. A second caller sees the new gate.
                    self.assertEqual(control.get_run(waiting['run_id'])['current_node'], 'gate_two')
                    self.assertEqual(len(control.list_audit_events(run_id=waiting['run_id'], event_type='run_resumed')), 1)
                    self.assertEqual(runtime.calls, ['effect_one'])
                    new.start()
                    self.assertTrue(runtime.second_started.wait(2))
                    release_first.set()
                    old.join(2)
                    self.assertFalse(old.is_alive())
                    self.assertNotIn('error', first)
                    takeover = LocalControlPlane(Path(directory), storage='sqlite', execution_owner='service-owner-b')
                    self.assertEqual(takeover.recover_interrupted_runs(), 1)
                    self.assertEqual(takeover.get_run(waiting['run_id'])['status'], 'interrupted')
                finally:
                    release_first.set()
                    runtime.release_second.set()
                    old.join(3)
                    if new.ident is not None:
                        new.join(3)
            self.assertFalse(new.is_alive())
            self.assertEqual(control.get_run(waiting['run_id'])['status'], 'interrupted')
            self.assertIsInstance(second.get('error'), ExecutionFencedError)
            self.assertEqual(runtime.calls, ['effect_one', 'effect_two'])

    def test_later_gate_is_not_trapped_in_repeated_waiting_audit_repair(self):
        for storage in ('json', 'sqlite'):
            for audit_failure in (False, True):
                with self.subTest(storage=storage, audit_failure=audit_failure), TemporaryDirectory() as directory:
                    if audit_failure:
                        split_layout(directory, storage)
                    runtime = _RecordingRuntime()
                    control = LocalControlPlane(Path(directory), storage=storage, connector_runtime=runtime,
                                                execution_owner='service-owner-a' if storage == 'sqlite' else '')
                    control.publish_workflow(_workflow())
                    waiting = control.run_published_workflow('workflow_concurrent_approval', '0.1.0')
                    if audit_failure:
                        with patch.object(control, '_append_missing_audit_events', side_effect=OSError('synthetic audit failure')):
                            with self.assertRaisesRegex(OSError, 'synthetic audit failure'):
                                control.resume_published_run(waiting['run_id'], approved=True)
                        repaired = control.resume_published_run(waiting['run_id'], approved=True)
                        self.assertEqual(repaired['current_node'], 'gate_two')
                    else:
                        advanced = control.resume_published_run(waiting['run_id'], approved=True)
                        self.assertEqual(advanced['current_node'], 'gate_two')
                    rejected = control.resume_published_run(waiting['run_id'], approved=False)
                    self.assertEqual(rejected['status'], 'failed')
                    self.assertEqual(runtime.calls, ['effect_one'])
                    audit = control.list_audit_events(run_id=waiting['run_id'])
                    self.assertEqual(sum(event['type'] == 'run_waiting' for event in audit), 2)
                    self.assertEqual(sum(event['type'] == 'run_resumed' for event in audit), 2)
                    self.assertEqual(sum(event['type'] == 'run_failed' for event in audit), 1)

    def test_timeout_return_releases_invocation_execution_identity(self):
        with TemporaryDirectory() as directory:
            clock = ['2026-10-29T00:00:00+00:00']
            executor = LocalExecutor(Path(directory), storage='sqlite', execution_owner='service-owner-a',
                                     clock=lambda: clock[0], connector_runtime=_RecordingRuntime())
            workflow = _workflow()
            workflow['policies'] = {'workflow_timeout_ms': 1000}
            waiting = executor.run(workflow)
            clock[0] = '2026-10-29T00:00:02+00:00'
            failed = executor.resume(waiting['run_id'])
            self.assertEqual(failed['error_code'], 'workflow_timeout')
            with patch.object(executor.store, 'save_execution',
                              side_effect=AssertionError('finished invocation retained execution ownership')) as owned:
                with patch.object(executor.store, 'save', wraps=executor.store.save) as plain:
                    executor._save(copy.deepcopy(failed))
            owned.assert_not_called()
            plain.assert_called_once()

    def test_service_maps_fenced_decision_to_existing_conflict_response(self):
        with TemporaryDirectory() as directory:
            config = _service_config(Path(directory))
            ready, holder = threading.Event(), {}
            thread = threading.Thread(target=serve_runtime_service, kwargs={
                'config': config,
                'ready_callback': lambda instance: (holder.update(service=instance), ready.set()),
            }, daemon=True)
            thread.start()
            try:
                self.assertTrue(ready.wait(3))
                instance = holder['service']
                with patch.object(instance.control_plane, 'resume_published_run',
                                  side_effect=ExecutionFencedError('execution ownership was fenced')):
                    status, payload = _post(instance.server_address, '/runs/run_concurrent/resume',
                                            '{"approved":true}', token=AUTH_TOKEN)
                self.assertEqual((status, payload), (409, {'error': 'run is not waiting'}))
            finally:
                if 'service' in holder:
                    holder['service'].begin_shutdown()
                thread.join(3)
                self.assertFalse(thread.is_alive())
