import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from scripts import docker_service_smoke as smoke


def _schedule():
    return {"schema_version": "skill2workflow-recurring-schedule-edit-state-0.1.0",
            "schedule_id": "schedule_docker_recovery_hold", "workflow_id": "workflow_docker_recovery_smoke",
            "workflow_version": "0.1.0", "enabled": True, "status": "active",
            "starts_at": "2020-01-01T00:00:00+00:00", "next_run_at": "2020-01-01T00:00:00+00:00",
            "interval_seconds": 3600, "missed_run_policy": "latest", "revision": "schedrev_" + "a" * 32}


def _dispatches(items):
    return {"schema_version": "skill2workflow-recurring-schedule-dispatch-list-0.1.0",
            "schedule_id": _schedule()["schedule_id"], "dispatches": items,
            "summary": {"total": len(items)},
            "window": {"total": len(items), "returned": len(items), "truncated": False}}


class DockerDispatchHoldTests(TestCase):
    def test_container_cutover_documents_a_private_hold_copy_and_explicit_restart(self):
        root = Path(__file__).resolve().parents[1]
        guide = (root / 'docs/docker-self-host.md').read_text(encoding='utf-8')
        for text in ('runtime.recurring_dispatch_enabled', 'recovery-held.json',
                     '--require-recurring-dispatch-held', '--require-clean-run-audit',
                     '--restart no', 'does not stop manual actions'):
            self.assertIn(text, guide)
        self.assertIn('configuration change and restart', ' '.join(guide.split()))

    def test_review_configs_are_private_copies_and_never_replace_the_original(self):
        with TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            (workspace / 'config').mkdir()
            original = {"schema_version": "skill2workflow-service-0.2.0",
                        "runtime": {"state_dir": "/container/state", "storage": "sqlite"},
                        "service": {"host": "127.0.0.1", "port": 8080},
                        "auth": {"token_file": "/private/token-file-canary"}}
            source = workspace / 'config/service.json'
            source.write_text(json.dumps(original), encoding='utf-8')
            before = source.read_bytes()
            for enabled, name in ((False, 'docker-held.json'), (True, 'docker-enabled.json')):
                container_path = smoke._write_dispatch_review_config(workspace, name, enabled=enabled)
                path = workspace / 'config' / name
                self.assertEqual(container_path, smoke.CONTAINER_ROOT + '/config/' + name)
                copied = json.loads(path.read_text(encoding='utf-8'))
                self.assertEqual(copied, {**original, 'runtime': {**original['runtime'], 'recurring_dispatch_enabled': enabled}})
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(source.read_bytes(), before)
                with self.assertRaises(FileExistsError):
                    smoke._write_dispatch_review_config(workspace, name, enabled=not enabled)
                self.assertEqual(json.loads(path.read_text())['runtime']['recurring_dispatch_enabled'], enabled)

    def test_mode_gate_requires_loaded_mode_and_never_accepts_a_generic_refusal(self):
        for mode, code in (('held', 0), ('enabled', 1)):
            report = {"schema_version": "skill2workflow-go-live-check-0.1.0",
                      "status": "ready" if mode == 'held' else "not_ready",
                      "local_doctor": {"status": "ready"}, "service_probe": {"status": "ready"},
                      "operational_readiness": {"status": "ready" if mode == 'held' else 'not_checked'},
                      "configured_instance": {"status": "matched"},
                      "recurring_dispatch": {"status": mode},
                      "run_audit": ({"status": "clean", "checked_runs": 1, "attention_runs": 0}
                                    if mode == 'held' else {"status": "not_checked"})}
            docker = Mock(return_value=json.dumps(report))
            smoke._require_dispatch_mode(docker, 'fixture', '/config/review.json', mode=mode, expected_runs=1)
            self.assertEqual(docker.call_args.kwargs['expected_exit_code'], code)
            self.assertIn('--require-recurring-dispatch-held', docker.call_args.args)
            self.assertIn('--require-clean-run-audit', docker.call_args.args)
            self.assertIn('/config/review.json', docker.call_args.args)
            for key, value in (('configured_instance', {'status': 'mismatch'}),
                               ('recurring_dispatch', {'status': 'unavailable'}),
                               ('operational_readiness', {'status': 'not_checked' if mode == 'held' else 'ready'}),
                               ('status', 'private-invalid-canary')):
                with self.subTest(mode=mode, field=key), self.assertRaisesRegex(RuntimeError, 'dispatch mode gate') as refused:
                    smoke._require_dispatch_mode(Mock(return_value=json.dumps({**report, key: value})),
                                                 'fixture', '/config/review.json', mode=mode, expected_runs=1)
                self.assertNotIn('private-invalid-canary', str(refused.exception))

    def test_held_observation_requires_unchanged_revision_cursor_no_dispatch_and_one_run(self):
        expected = _schedule()
        fixture = smoke._WaitingRecoveryRun('a' * 64, {'run_id': 'run_original'}, 3)
        runs = {'runs': [{'run_id': 'run_original', 'status': 'completed'}]}
        cli = Mock(side_effect=[json.dumps(expected), json.dumps(_dispatches([])), json.dumps(runs)])
        smoke._require_held_due_schedule(cli, expected, fixture, ())
        self.assertEqual([call.args[0] for call in cli.call_args_list],
                         ['service-recurring-schedule-get', 'service-recurring-dispatches', 'service-runs'])
        for changed in ({**expected, 'next_run_at': '2030-01-01T00:00:00+00:00'},
                        {**expected, 'revision': 'schedrev_' + 'b' * 32},
                        {**expected, 'enabled': False}):
            with self.subTest(changed=changed), self.assertRaisesRegex(RuntimeError, 'held due schedule'):
                smoke._require_held_due_schedule(Mock(return_value=json.dumps(changed)), expected, fixture, ())
        incomplete = _dispatches([])
        incomplete['window']['truncated'] = True
        for dispatches in (_dispatches([{'status': 'claimed'}]), incomplete):
            with self.subTest(dispatches=dispatches), self.assertRaises(RuntimeError):
                smoke._require_held_due_schedule(Mock(side_effect=[json.dumps(expected), json.dumps(dispatches)]),
                                                expected, fixture, ())

    def test_pending_dispatch_observation_has_a_fixed_wait_bound(self):
        fixture = smoke._WaitingRecoveryRun('a' * 64, {'run_id': 'run_original'}, 3)
        with patch.object(smoke.time, 'monotonic', side_effect=[0, 0, 11]), \
                patch.object(smoke.time, 'sleep') as sleeping:
            with self.assertRaisesRegex(RuntimeError, 'resumed due schedule.*observation bound'):
                smoke._require_resumed_due_schedule(Mock(return_value=json.dumps(_dispatches([]))),
                                                   _schedule(), fixture, ())
        sleeping.assert_called_once_with(0.05)

    def test_hold_and_resume_require_separate_containers_and_leave_normal_config_unchanged(self):
        with TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            (workspace / 'config').mkdir()
            source = workspace / 'config/service.json'
            source.write_text(json.dumps({'runtime': {'state_dir': '/state', 'storage': 'sqlite'}}))
            original = source.read_bytes()
            fixture = smoke._WaitingRecoveryRun('a' * 64, {'run_id': 'run_original'}, 3)
            docker = Mock()

            def observed_mode(*args, mode, **kwargs):
                if mode == 'enabled':
                    payload = json.loads((workspace / 'config/docker-enabled.json').read_text())
                    self.assertIs(payload['runtime']['recurring_dispatch_enabled'], False)

            with patch.object(smoke, '_seed_restored_due_schedule', return_value=_schedule()) as seed, \
                    patch.object(smoke, '_verify_container_boundary') as boundary, \
                    patch.object(smoke, '_require_configured_service_wait') as wait, \
                    patch.object(smoke, '_require_dispatch_mode', side_effect=observed_mode) as mode, \
                    patch.object(smoke, '_require_held_due_schedule') as held, \
                    patch.object(smoke, '_require_resumed_due_schedule') as resumed, \
                    patch.object(smoke, '_require_configured_go_live'), patch.object(smoke.time, 'sleep'):
                smoke._exercise_restored_dispatch_hold(docker, 'image', 'fixture', workspace,
                                                       Path('/restored/state'), fixture, 8080, '/token')
            self.assertEqual([call.args[0] for call in docker.call_args_list],
                             ['run', 'stop', 'rm', 'run', 'stop', 'rm'])
            self.assertEqual([call.kwargs['mode'] for call in mode.call_args_list], ['held', 'enabled'])
            self.assertEqual((held.call_count, resumed.call_count, wait.call_count), (2, 2, 2))
            seed.assert_called_once_with(docker, 'image', Path('/restored/state'))
            self.assertTrue(all(call.kwargs['expected_state_source'] == Path('/restored/state')
                                for call in boundary.call_args_list))
            for call in docker.call_args_list:
                if call.args[0] == 'run':
                    self.assertIn('type=bind,src=/restored/state,dst=' + smoke.CONTAINER_ROOT + '/state', call.args)
            self.assertEqual(source.read_bytes(), original)

    def test_enabled_observation_requires_same_occurrence_and_a_distinct_waiting_run(self):
        expected = _schedule()
        fixture = smoke._WaitingRecoveryRun('a' * 64, {'run_id': 'run_original'}, 3)
        dispatch = {'status': 'completed', 'scheduled_for': expected['next_run_at'],
                    'run_id': 'run_scheduled', 'schedule_id': expected['schedule_id']}
        current = {**expected, 'next_run_at': '2030-01-01T00:00:00+00:00'}
        runs = {'runs': [{'run_id': 'run_original', 'status': 'completed'},
                         {'run_id': 'run_scheduled', 'status': 'waiting'}]}
        cli = Mock(side_effect=[json.dumps(_dispatches([dispatch])), json.dumps(current), json.dumps(runs)])
        with patch.object(smoke, '_waiting_sequence', return_value=3) as waiting, \
                patch.object(smoke, '_require_fixture_receipt'):
            smoke._require_resumed_due_schedule(cli, expected, fixture, ())
        self.assertEqual(waiting.call_args.args[1], 'run_scheduled')
        for changed in ({**dispatch, 'scheduled_for': 'different'},
                        {**dispatch, 'run_id': 'run_original'}, {**dispatch, 'status': 'failed'}):
            with self.subTest(changed=changed), self.assertRaisesRegex(RuntimeError, 'resumed due schedule'):
                smoke._require_resumed_due_schedule(Mock(return_value=json.dumps(_dispatches([changed]))),
                                                   expected, fixture, ())
        with self.assertRaisesRegex(RuntimeError, 'resumed due schedule'):
            smoke._require_resumed_due_schedule(Mock(return_value=json.dumps(_dispatches([dispatch, dispatch]))),
                                               expected, fixture, ())

    def test_dispatch_seed_is_offline_and_uses_only_the_restored_state(self):
        docker = Mock(return_value=json.dumps(_schedule()))
        state = Path('/isolated/restored/state')
        self.assertEqual(smoke._seed_restored_due_schedule(docker, 'image', state), _schedule())
        args = docker.call_args.args
        self.assertEqual(args[:3], ('run', '--rm', '--entrypoint'))
        self.assertIn('none', args)
        self.assertIn(f'type=bind,src={state},dst=/fixture-state', args)
        self.assertFalse(any('/secrets,' in str(arg) or '/config,' in str(arg) for arg in args))
