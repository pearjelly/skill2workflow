import json
import os
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase, skipUnless
from unittest.mock import patch

import skill2workflow
from skill2workflow import service_client
from skill2workflow.compiler import compile_ir_to_workflow
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.dashboard import build_run_detail_from_control
from skill2workflow.parser import parse_skill_text
from skill2workflow.service import load_service_config
from tests.test_approval_preconditions import _control, _sequence, _service
from tests.test_approval_review import _invoke, _quickstart
from tests.test_http_json_admission import _runtime
from tests.test_service import AUTH_TOKEN, _get_json, _service_config


def _decision(run_id, url, token, sequence):
    return ['service-resume', run_id, '--service-url', url, '--auth-token-file', str(token),
            '--expected-waiting-sequence', str(sequence)]


class ApprovalOutcomeTests(TestCase):
    def test_interrupted_local_quickstart_decision_can_be_checked_with_service_running(self):
        with TemporaryDirectory(prefix='private-local-approval-') as tmp:
            parent = Path(tmp)
            initialized, _ = _quickstart(parent)
            args = initialized['operator_commands']['approve_run'][1:]
            config = load_service_config(Path(initialized['config_file']))
            control = LocalControlPlane(config.state_dir, storage='sqlite')
            run_id = initialized['run_id']
            first = control.get_run(run_id)
            approve = LocalControlPlane.resume_published_run

            def interrupt_after_commit(self, *positional, **named):
                approve(self, *positional, **named)
                raise KeyboardInterrupt('private-interrupt-canary')

            with patch.object(LocalControlPlane, 'resume_published_run', new=interrupt_after_commit):
                status, output, errors = _invoke(args)
            self.assertEqual((status, output), (130, ''))
            self.assertIn('outcome not confirmed', errors)
            self.assertIn('--outcome-only', errors)
            self.assertNotIn('private-', errors)
            later = control.get_run(run_id)
            audit = control.list_audit_events(run_id=run_id)
            self.assertEqual(later['status'], 'waiting')
            self.assertGreater(_sequence(later), _sequence(first))

            lookup = args + ['--outcome-only', '--credential-file', str(parent / 'private-missing-credentials')]
            with _runtime(replace(config, port=0)), \
                    patch('skill2workflow.local_approval.resume_reviewed_sqlite_run', side_effect=AssertionError('must not decide')), \
                    patch('skill2workflow.cli._credential_provider', side_effect=AssertionError('must not read credentials')), \
                    patch('skill2workflow.cli.LocalControlPlane', side_effect=AssertionError('must not initialize')):
                status, output, errors = _invoke(lookup)
                self.assertEqual((status, errors), (0, ''))
                self.assertEqual(json.loads(output), {
                    'schema_version': 'skill2workflow-approval-outcome-0.1.0', 'status': 'recorded',
                    'run_id': run_id, 'waiting_event_sequence': _sequence(first),
                    'decision_event_sequence': _sequence(first) + 1, 'recorded_approved': True,
                })
                self.assertNotIn('private-', output)
                status, output, errors = _invoke(lookup + ['--reject'])
                self.assertEqual((status, errors), (1, ''))
                self.assertEqual(json.loads(output)['status'], 'different_decision')
                fresh = lookup.copy()
                fresh[fresh.index('--expected-waiting-sequence') + 1] = str(_sequence(later))
                status, output, errors = _invoke(fresh)
                self.assertEqual((status, errors), (1, ''))
                self.assertEqual(json.loads(output)['status'], 'unconfirmed')
                self.assertEqual(control.get_run(run_id), later)
                self.assertEqual(control.list_audit_events(run_id=run_id), audit)

    def test_local_outcome_only_requires_existing_sqlite_and_the_reviewed_sequence(self):
        with TemporaryDirectory(prefix='private-outcome-') as tmp:
            state = Path(tmp) / 'missing'
            base = ['resume-published', 'run_example', '--state-dir', str(state), '--outcome-only']
            for extra in (['--storage', 'sqlite'], ['--storage', 'json', '--expected-waiting-sequence', '7']):
                with self.subTest(extra=extra), self.assertRaises(SystemExit) as exit:
                    _invoke(base + extra)
                self.assertEqual(exit.exception.code, 2)
                self.assertFalse(state.exists())
            complete = base + ['--storage', 'sqlite', '--expected-waiting-sequence', '7']
            status, output, errors = _invoke(complete)
            self.assertEqual((status, output), (1, ''))
            self.assertIn('local approval outcome unavailable', errors)
            self.assertNotIn(tmp, errors)
            self.assertFalse(state.exists())

    def test_indexed_lookup_confirms_a_decision_older_than_the_detail_window(self):
        with TemporaryDirectory(prefix='private-approval-index-') as tmp:
            config = _service_config(Path(tmp))
            control = LocalControlPlane(config.state_dir, storage='sqlite')
            steps = ['1. Review <!-- skill2workflow: human_gate -->']
            steps.extend(f'{number}. Record item {number}' for number in range(2, 36))
            workflow = compile_ir_to_workflow(parse_skill_text('## Steps\n' + '\n'.join(steps) + '\n'))
            control.publish_workflow(workflow)
            first = control.run_published_workflow(workflow['workflow']['id'], workflow['workflow']['version'])
            run_id, sequence = first['run_id'], _sequence(first)

            with _runtime(config) as (_, port):
                url = f'http://127.0.0.1:{port}'
                original = _decision(run_id, url, config.auth_token_file, sequence)
                status, result, stderr = _invoke(original)
                self.assertEqual((status, stderr, json.loads(result)['status']), (0, '', 'completed'))
                tail = service_client.fetch_run_detail(url, config.auth_token_file, run_id)
                self.assertTrue(tail['window']['truncated'])
                self.assertGreater(tail['events'][0]['sequence'], sequence + 1)
                before = control.get_run(run_id)
                audit = control.list_audit_events(run_id=run_id)
                endpoint = f'{url}/runs/{run_id}?approval_outcome={sequence}'
                self.assertEqual(_get_json(endpoint)[0], 401)
                for suffix in ('&private-option=1', f'&approval_outcome={sequence}', '0' * 100):
                    self.assertEqual(_get_json(endpoint + suffix, AUTH_TOKEN)[0], 400)
                self.assertEqual(_get_json(endpoint.rsplit('=', 1)[0] + '=1000000001', AUTH_TOKEN)[0], 400)
                with patch('skill2workflow.service.build_run_detail_from_control', side_effect=AssertionError('must not fetch tail')), \
                        patch('skill2workflow.storage._decode_sqlite_run_state', side_effect=AssertionError('must not load run')):
                    status, result, stderr = _invoke(original + ['--outcome-only'])
                self.assertEqual((status, stderr), (0, ''))
                report = json.loads(result)
                self.assertEqual(report['status'], 'recorded')
                self.assertEqual(report['decision_event_sequence'], sequence + 1)
                self.assertIs(report['recorded_approved'], True)
                self.assertNotIn(tmp, result)
                self.assertNotIn(AUTH_TOKEN, result)
                local = ['resume-published', run_id, '--state-dir', str(config.state_dir), '--storage', 'sqlite',
                         '--expected-waiting-sequence', str(sequence), '--outcome-only']
                local_status, local_result, local_errors = _invoke(local)
                self.assertEqual((local_status, local_errors, json.loads(local_result)), (0, '', report))
                self.assertEqual(control.get_run(run_id), before)
                self.assertEqual(control.list_audit_events(run_id=run_id), audit)

    def test_legacy_service_tail_is_used_in_the_same_authenticated_get(self):
        with TemporaryDirectory() as tmp, _service(Path(tmp)) as (service, _, waiting, config):
            run_id, sequence = waiting['run_id'], _sequence(waiting)
            url = f'http://127.0.0.1:{service.server_address[1]}'
            original = _decision(run_id, url, config.auth_token_file, sequence)
            self.assertEqual(_invoke(original)[0], 0)
            audit = service.control_plane.list_audit_events(run_id=run_id)
            with patch('skill2workflow.service._approval_outcome_query', return_value=None), \
                    patch('skill2workflow.service_client._get_json', wraps=service_client._get_json) as read:
                status, output, stderr = _invoke(original + ['--outcome-only'])
            self.assertEqual((status, stderr), (0, ''))
            self.assertEqual(json.loads(output)['status'], 'recorded')
            read.assert_called_once()
            self.assertEqual(read.call_args.args[2], f'/runs/{run_id}?approval_outcome={sequence}')
            self.assertEqual(service.control_plane.list_audit_events(run_id=run_id), audit)

    def test_indexed_reply_must_match_the_exact_run_sequence_and_types(self):
        valid = {'schema_version': 'skill2workflow-approval-outcome-0.1.0', 'status': 'recorded',
                 'run_id': 'run_example', 'waiting_event_sequence': 7,
                 'decision_event_sequence': 8, 'recorded_approved': True}
        for change in ({'run_id': 'run_other'}, {'waiting_event_sequence': 7.0},
                       {'decision_event_sequence': 9}, {'decision_event_sequence': 8.0},
                       {'recorded_approved': 1}, {'status': 'different_decision'}, {'private': 'canary'}):
            with self.subTest(change=change), patch('skill2workflow.service_client._get_json',
                                                     return_value={**valid, **change}) as read:
                with self.assertRaisesRegex(service_client.ServiceActionError, '^approval outcome unavailable$'):
                    service_client.fetch_run_approval_evidence('https://service.example', Path('token'), 'run_example', 7)
            read.assert_called_once()

    def test_indexed_reader_refuses_missing_or_ambiguous_projection_rows(self):
        with TemporaryDirectory() as tmp:
            control, _, first = _control(Path(tmp))
            run_id, sequence = first['run_id'], _sequence(first)
            control.resume_published_run(run_id, approved=True, expected_waiting_sequence=sequence)
            store = control.executor.store
            self.assertIs(store.read_recorded_approval(run_id, sequence), True)
            for damaged in ('missing', 'duplicate_boolean', 'oversized'):
                with self.subTest(damaged=damaged), closing(sqlite3.connect(store.db_path)) as connection:
                    original = connection.execute('select * from run_events where run_id=? and sequence=?',
                                                  (run_id, sequence + 1)).fetchone()
                    if damaged == 'missing':
                        connection.execute('delete from run_events where run_id=? and sequence=?', (run_id, sequence + 1))
                    else:
                        body = ('{"approved":false,' + original[-1][1:] if damaged == 'duplicate_boolean'
                                else ' ' * (64 * 1024) + original[-1])
                        connection.execute('update run_events set payload_json=? where run_id=? and sequence=?',
                                           (body, run_id, sequence + 1))
                    connection.commit()
                    with self.assertRaisesRegex(ValueError, '^approval outcome projection is inconsistent$'):
                        store.read_recorded_approval(run_id, sequence)
                    connection.execute('insert or replace into run_events values (?,?,?,?,?,?)', original)
                    connection.commit()

    def test_lost_decision_response_can_be_checked_without_replaying_or_touching_next_gate(self):
        with self.assertLogs("uvicorn.error", level="ERROR") as server_logs, \
                TemporaryDirectory(prefix='private-outcome-') as tmp, \
                _service(Path(tmp)) as (service, runtime, first, config):
            run_id = first['run_id']
            sequence = _sequence(first)
            url = f'http://127.0.0.1:{service.server_address[1]}'
            original = _decision(run_id, url, config.auth_token_file, sequence)
            self.assertEqual(json.loads(_invoke(original + ['--outcome-only'])[1])['status'], 'unconfirmed')
            self.assertEqual(runtime.calls, [])

            from skill2workflow.api.app import Resources as handler
            send = handler._send_json
            dropped = []
            response_started = Event()

            def lose_response(request, status, payload, **kwargs):
                if request.command == 'POST' and request.path == f'/runs/{run_id}/resume' and status == 200:
                    dropped.append(payload['approved'])
                    from starlette.responses import Response

                    class DroppedResponse(Response):
                        async def __call__(self, scope, receive, send):
                            await send({"type": "http.response.start", "status": 200,
                                        "headers": [(b"content-length", b"100")]})
                            response_started.set()
                            # Uvicorn closes an incomplete HTTP/1 response at return.

                    return DroppedResponse()
                return send(request, status, payload, **kwargs)

            with patch.object(handler, '_send_json', new=lose_response):
                code, stdout, stderr = _invoke(original)
            self.assertEqual((code, stdout), (1, ''))
            self.assertIn('outcome not confirmed', stderr)
            self.assertIn('--outcome-only', stderr)
            self.assertNotIn('private-', stderr)
            self.assertTrue(response_started.wait(2))
            self.assertEqual(dropped, [True])

            later = service.control_plane.get_run(run_id)
            audit = service.control_plane.list_audit_events(run_id=run_id)
            self.assertEqual(later['status'], 'waiting')
            with patch('skill2workflow.service_client._post_json', side_effect=AssertionError('must not write')) as write:
                code, stdout, stderr = _invoke(original + ['--outcome-only'])
                self.assertEqual((code, stderr), (0, ''))
                self.assertEqual(json.loads(stdout), {
                    'schema_version': 'skill2workflow-approval-outcome-0.1.0', 'status': 'recorded',
                    'run_id': run_id, 'waiting_event_sequence': sequence,
                    'decision_event_sequence': sequence + 1, 'recorded_approved': True,
                })
                self.assertNotIn(tmp, stdout)
                opposite = _invoke(original + ['--outcome-only', '--reject'])
                self.assertEqual((opposite[0], opposite[2]), (1, ''))
                self.assertEqual(json.loads(opposite[1])['status'], 'different_decision')
                later_args = _decision(run_id, url, config.auth_token_file, _sequence(later))
                code, stdout, stderr = _invoke(later_args + ['--outcome-only'])
                self.assertEqual((code, stderr), (1, ''))
                self.assertEqual(json.loads(stdout)['status'], 'unconfirmed')
                write.assert_not_called()
            self.assertEqual(service.control_plane.get_run(run_id), later)
            self.assertEqual(service.control_plane.list_audit_events(run_id=run_id), audit)
            self.assertEqual(runtime.calls, ['effect_one'])

            self.assertEqual(_invoke(later_args + ['--reject'])[0], 0)
            code, stdout, stderr = _invoke(later_args + ['--reject', '--outcome-only'])
            self.assertEqual((code, stderr), (0, ''))
            self.assertIs(json.loads(stdout)['recorded_approved'], False)
            self.assertEqual(_invoke(original + ['--outcome-only'])[0], 0)
            self.assertEqual(runtime.calls, ['effect_one'])

        self.assertEqual([record.getMessage() for record in server_logs.records],
                         ["ASGI callable returned without completing response."])

    @skipUnless(os.name == 'posix', 'requires POSIX signal delivery to the CLI process')
    def test_interrupting_remote_cli_does_not_cancel_the_admitted_decision(self):
        with TemporaryDirectory(prefix='private-approval-interrupt-') as tmp, _service(Path(tmp)) as (
                service, runtime, first, config):
            run_id, sequence = first['run_id'], _sequence(first)
            url = f'http://127.0.0.1:{service.server_address[1]}'
            decision = _decision(run_id, url, config.auth_token_file, sequence)
            lookup = decision + ['--outcome-only']
            admitted, release, response_finished = Event(), Event(), Event()
            control = service.control_plane
            resume = control.resume_published_run
            from skill2workflow.api.app import Resources as handler
            send = handler._send_json
            responses = []

            def pause_before_commit(*args, **kwargs):
                admitted.set()
                if not release.wait(12):
                    raise AssertionError('synthetic decision did not get released')
                return resume(*args, **kwargs)

            def observe_response(request, status, payload, **kwargs):
                if request.command != 'POST' or request.path != f'/runs/{run_id}/resume':
                    return send(request, status, payload, **kwargs)
                responses.append((status, payload.get('approved')))
                try:
                    return send(request, status, payload, **kwargs)
                finally:
                    response_finished.set()

            # Use the same package as the running test, including in wheel qualification.
            command = [sys.executable, '-I', '-c', 'import sys; sys.path.insert(0, sys.argv.pop(1)); '
                       'from skill2workflow.cli import main; raise SystemExit(main())',
                       str(Path(skill2workflow.__file__).resolve().parents[1]), *decision]
            with patch.object(control, 'resume_published_run', new=pause_before_commit), \
                    patch.object(handler, '_send_json', new=observe_response):
                try:
                    with subprocess.Popen(command, cwd=tmp, stdout=subprocess.PIPE,
                                          stderr=subprocess.PIPE, text=True) as client:
                        try:
                            self.assertTrue(admitted.wait(6), 'service never admitted the decision')
                            client.send_signal(signal.SIGINT)
                            stdout, stderr = client.communicate(timeout=6)
                        finally:
                            if client.poll() is None:
                                client.kill()
                    self.assertEqual((client.returncode, stdout), (130, ''), stderr)
                    self.assertIn('remote approval interrupted; outcome not confirmed', stderr)
                    self.assertIn('--outcome-only', stderr)
                    for private in (tmp, url, AUTH_TOKEN, 'Traceback'):
                        self.assertNotIn(private, stderr)
                    code, output, errors = _invoke(lookup)
                    self.assertEqual((code, errors, json.loads(output)['status']), (1, '', 'unconfirmed'))
                    self.assertEqual(runtime.calls, [])
                finally:
                    release.set()
                    if admitted.is_set():
                        self.assertTrue(response_finished.wait(6), 'service did not finish the admitted decision')

            later = control.get_run(run_id)
            audit = control.list_audit_events(run_id=run_id)
            code, output, errors = _invoke(lookup)
            self.assertEqual((code, errors), (0, ''))
            self.assertEqual(json.loads(output), {
                'schema_version': 'skill2workflow-approval-outcome-0.1.0', 'status': 'recorded',
                'run_id': run_id, 'waiting_event_sequence': sequence,
                'decision_event_sequence': sequence + 1, 'recorded_approved': True,
            })
            self.assertEqual((later['status'], later['current_node']), ('waiting', 'gate_two'))
            self.assertEqual(control.get_run(run_id), later)
            self.assertEqual(control.list_audit_events(run_id=run_id), audit)
            self.assertEqual(responses, [(200, True)])
            self.assertEqual(runtime.calls, ['effect_one'])

    def test_legacy_remote_write_and_read_only_lookup_keep_existing_interrupt_behavior(self):
        legacy = ['service-resume', 'run_example', '--service-url', 'https://service.example',
                  '--auth-token-file', 'private-token-path']
        lookup = legacy + ['--expected-waiting-sequence', '7', '--outcome-only']
        for argv, action in ((legacy, '_post_json'), (lookup, 'fetch_run_approval_evidence')):
            with self.subTest(action=action), \
                    patch(f'skill2workflow.service_client.{action}', side_effect=KeyboardInterrupt) as call:
                with self.assertRaises(KeyboardInterrupt):
                    _invoke(argv)
                call.assert_called_once()

    def test_lookup_does_not_infer_a_decision_from_missing_or_ambiguous_evidence(self):
        from skill2workflow.approval_review import fetch_service_approval_outcome

        with TemporaryDirectory() as tmp:
            control, _, first = _control(Path(tmp))
            run_id, sequence = first['run_id'], _sequence(first)
            control.resume_published_run(run_id, approved=True, expected_waiting_sequence=sequence)
            original = build_run_detail_from_control(control, run_id)
        for change in ('older_than_tail', 'other_node', 'truncated_node', 'different_event', 'missing_boolean', 'gap'):
            with self.subTest(change=change):
                detail = json.loads(json.dumps(original))
                events = detail['events']
                wait = next(event for event in events if event['sequence'] == sequence)
                resumed = next(event for event in events if event['sequence'] == sequence + 1)
                if change == 'older_than_tail':
                    detail['events'] = events[-1:]
                    detail['window'].update(max_events=1, returned=1, truncated=True)
                elif change == 'other_node':
                    resumed['node_id'] = 'private-other-node'
                elif change == 'truncated_node':
                    wait['node_id'] = resumed['node_id'] = 'x' * 256
                elif change == 'different_event':
                    resumed['type'] = 'run_cancelled'
                elif change == 'missing_boolean':
                    resumed.pop('approved')
                else:
                    resumed['sequence'] += 1
                with patch('skill2workflow.service_client.fetch_run_approval_evidence', return_value=detail) as read:
                    args = ('https://service.example', Path('token'), run_id)
                    if change == 'gap':
                        with self.assertRaisesRegex(ValueError, '^approval outcome unavailable$'):
                            fetch_service_approval_outcome(*args, sequence, approved=True)
                    else:
                        report = fetch_service_approval_outcome(*args, sequence, approved=True)
                        self.assertEqual(report['status'], 'unconfirmed')
                        self.assertIsNone(report['decision_event_sequence'])
                        self.assertIsNone(report['recorded_approved'])
                        self.assertNotIn('private-', json.dumps(report))
                    read.assert_called_once_with(*args, sequence)

    def test_outcome_only_requires_an_observed_sequence_before_transport(self):
        args = ['service-resume', 'run_example', '--service-url', 'https://service.example',
                '--auth-token-file', 'private-token-path', '--outcome-only']
        with patch('skill2workflow.service_client.read_service_bearer_token') as read, self.assertRaises(SystemExit) as exit:
            _invoke(args)
        self.assertEqual(exit.exception.code, 2)
        read.assert_not_called()

    def test_guarded_unconfirmed_response_does_not_change_legacy_or_explicit_refusal(self):
        from skill2workflow.service_client import ApprovalOutcomeUnconfirmed

        args = ('https://service.example', Path('token'), 'run_example', True)
        for code in (0, 200, 204, 400, 401, 404, 409, 500, 503):
            for guarded in (False, True):
                expected = guarded and (code in (0, 200, 204) or code >= 500)
                options = {'expected_waiting_sequence': 7} if guarded else {}
                failure = service_client.ServiceActionError('synthetic error', status_code=code)
                with self.subTest(code=code, guarded=guarded), \
                        patch('skill2workflow.service_client._post_json', side_effect=failure) as write, \
                        self.assertRaises(service_client.ServiceActionError) as refused:
                    service_client.post_run_resume(*args, **options)
                self.assertEqual(isinstance(refused.exception, ApprovalOutcomeUnconfirmed), expected)
                self.assertEqual(write.call_args.kwargs.get('reject_duplicate_keys', False), guarded)
                write.assert_called_once()

    def test_guarded_malformed_success_reply_is_unconfirmed_not_a_rejection(self):
        args = ('https://service.example', Path('token'), 'run_example', True)
        for reply in ({'run_id': 'run_other', 'status': 'waiting', 'approved': True},
                      {'run_id': 'run_example', 'status': 'running', 'approved': True},
                      {'run_id': 'run_example', 'status': 'waiting', 'approved': False}, {}):
            with self.subTest(reply=reply), patch('skill2workflow.service_client._post_json', return_value=reply):
                with self.assertRaises(service_client.ApprovalOutcomeUnconfirmed) as error:
                    service_client.post_run_resume(*args, expected_waiting_sequence=7)
                self.assertEqual(error.exception.status_code, 200)
