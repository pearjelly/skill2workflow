import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.backup import create_state_backup, restore_state_backup
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.schedules import RecurringScheduleDispatcher, RecurringScheduleStore
from skill2workflow.service_client import ServiceActionError, patch_recurring_schedule
from tests.test_approval_review import _invoke
from tests.test_http_json_admission import _runtime
from tests.test_recurring_schedules import _recurring_definition, _workflow
from tests.test_schedule_trigger_key_admission import SCHEDULE, _seed_legacy_prefix
from tests.test_service import AUTH_TOKEN, _delete_json, _get_json, _patch_json, _post_json, _put_json, _service_config


class RecurringScheduleRevisionTests(TestCase):
    def test_store_checks_cursor_before_revision_and_reads_both_in_one_lookup(self):
        from contextlib import contextmanager
        from skill2workflow.schedules import RecurringScheduleStore
        from tests.test_recurring_schedules import _recurring_definition

        with TemporaryDirectory() as tmp:
            store = RecurringScheduleStore(Path(tmp))
            definition = store.add(_recurring_definition())
            meta = definition["schedule"]
            key = meta["id"]
            cursor = meta["next_run_at"]
            revision = store.get_edit_state(key)["revision"]
            with self.assertRaisesRegex(ValueError, "patch precondition failed"):
                store.patch_with_result(key, {"enabled": False}, expected_next_run_at="2031-01-01T00:00:00Z",
                                        expected_revision="invalid")
            with self.assertRaisesRegex(ValueError, "recurring schedule not found"):
                store.patch_with_result("missing", {"enabled": False}, expected_next_run_at=cursor, expected_revision="invalid")
            with self.assertRaisesRegex(ValueError, "expected_revision must"):
                store.delete_with_result("missing", expected_next_run_at=cursor, expected_revision="invalid")
            queries = []
            connect = store._connection

            @contextmanager
            def traced():
                with connect() as db:
                    db.set_trace_callback(queries.append)
                    try:
                        yield db
                    finally:
                        db.set_trace_callback(None)

            with patch.object(store, "_connection", traced):
                _, changed = store.patch_with_result(key, {"enabled": False}, expected_next_run_at=cursor,
                                                     expected_revision=revision)
            self.assertTrue(changed)
            reads = [sql for sql in queries if sql.lstrip().lower().startswith("select") and
                     ("from recurring_schedules" in sql.lower() or "from recurring_schedule_revisions" in sql.lower())]
            self.assertEqual(len(reads), 1, reads)
            self.assertIn("recurring_schedule_revisions", reads[0])
            self.assertNotEqual(store.get_edit_state(key)["revision"], revision)

    def test_remote_guard_refuses_stale_edit_when_only_private_input_changed(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            store = RecurringScheduleStore(config.state_dir)
            control = LocalControlPlane(config.state_dir, storage='sqlite')
            fields = {'starts_at': '2099-08-11T00:00:00Z', 'enabled': False}
            store.add(_recurring_definition(extra_schedule=fields, input_value={'record': 'private-before'}))
            with _runtime(config) as (host, port):
                origin = f'http://{host}:{port}'
                path = f'{origin}/api/v1/recurring-schedules/{SCHEDULE}'
                audit = control.list_audit_events()
                self.assertEqual(_get_json(path, token='wrong')[0], 401)
                with patch.object(RecurringScheduleStore, 'get', side_effect=AssertionError('full definition')):
                    code, out, error = _invoke(['service-recurring-schedule-get', SCHEDULE, '--service-url', origin,
                                                '--auth-token-file', str(config.auth_token_file)])
                self.assertEqual((code, error), (0, ''))
                self.assertEqual(_get_json(path + '?ignored=1', token=AUTH_TOKEN)[0], 400)
                self.assertEqual(control.list_audit_events(), audit)
                before = json.loads(out)
                self.assertNotIn('private-before', out)
                self.assertNotIn('idempotency_key_prefix', out)
                guard = {'expected_next_run_at': before['next_run_at'], 'expected_revision': before['revision']}
                winner = _recurring_definition(extra_schedule=fields, input_value={'record': 'private-winner'})
                status, changed = _put_json(path, {'schedule': winner, **guard}, token=AUTH_TOKEN)
                self.assertEqual((status, changed['changed']), (200, True))
                fresh = _get_json(path, token=AUTH_TOKEN)[1]
                self.assertNotEqual(fresh['revision'], before['revision'])
                self.assertEqual({**fresh, 'revision': before['revision']}, before)
                loser = _recurring_definition(interval_seconds=90, extra_schedule=fields)
                self.assertEqual(_put_json(path, {'schedule': loser, **guard}, token=AUTH_TOKEN)[0], 409)
                self.assertEqual(_patch_json(path, {'schedule': {'interval_seconds': 90}, **guard}, token=AUTH_TOKEN)[0], 409)
                self.assertEqual(_post_json(path + '/enable', guard, token=AUTH_TOKEN)[0], 409)
                self.assertEqual(_delete_json(path, {'confirm': True, **guard}, token=AUTH_TOKEN)[0], 409)
                self.assertEqual(_patch_json(path, {'schedule': {'interval_seconds': 90},
                                                   **{**guard, 'expected_revision': None}}, token=AUTH_TOKEN)[0], 400)
                self.assertEqual(store.get(SCHEDULE)['trigger']['input'], winner['trigger']['input'])
                self.assertFalse(store.get(SCHEDULE)['schedule']['enabled'])
                patch_file = Path(tmp) / 'patch.json'
                patch_file.write_text('{"interval_seconds":90}', encoding='utf-8')
                code, out, error = _invoke(['service-recurring-schedule-patch', SCHEDULE, str(patch_file),
                    '--expected-next-run-at', fresh['next_run_at'], '--expected-revision', fresh['revision'],
                    '--service-url', origin, '--auth-token-file', str(config.auth_token_file)])
                self.assertEqual((code, error), (0, ''))
                self.assertTrue(json.loads(out)['changed'])
                self.assertEqual(store.get(SCHEDULE)['trigger']['input'], winner['trigger']['input'])

    def test_edit_state_refuses_an_incomplete_projection_without_fabricating_a_missing_schedule(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            store = RecurringScheduleStore(config.state_dir)
            store.add(_recurring_definition(extra_schedule={'starts_at': '2099-08-11T00:00:00Z', 'enabled': False}))
            with _runtime(config) as (host, port):
                origin = f'http://{host}:{port}/api/v1/recurring-schedules'
                self.assertEqual(_get_json(origin + '/does-not-exist', token=AUTH_TOKEN)[0], 404)
                with store._connection() as connection:
                    connection.execute('delete from recurring_schedule_revisions where schedule_id = ?', (SCHEDULE,))
                self.assertEqual(_get_json(origin + '/' + SCHEDULE, token=AUTH_TOKEN),
                                 (503, {'error': 'recurring schedule edit state unavailable'}))

    def test_scheduler_progress_and_noop_do_not_rotate_revision_but_aba_edit_does(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            control = LocalControlPlane(root, storage='sqlite')
            control.publish_workflow(_workflow())
            store = RecurringScheduleStore(root)
            store.add(_recurring_definition())
            initial = store.get_edit_state(SCHEDULE)
            dispatcher = RecurringScheduleDispatcher(root, owner_id='owner', lease_seconds=30)
            self.assertTrue(dispatcher.try_acquire(now_epoch=1000))
            self.assertEqual(dispatcher.dispatch_due('2026-08-11T00:00:00Z', now_epoch=1001)['count'], 1)
            current = store.get_edit_state(SCHEDULE)
            self.assertEqual(current['revision'], initial['revision'])
            self.assertNotEqual(current['next_run_at'], initial['next_run_at'])
            with self.assertRaisesRegex(ValueError, 'patch precondition failed'):
                store.patch_with_result(SCHEDULE, {'interval_seconds': 120}, expected_next_run_at=initial['next_run_at'],
                                        expected_revision=initial['revision'])
            guard = {'expected_next_run_at': current['next_run_at'], 'expected_revision': current['revision']}
            self.assertFalse(store.patch_with_result(SCHEDULE, {'interval_seconds': 60}, **guard)[1])
            self.assertEqual(store.get_edit_state(SCHEDULE), current)
            store.set_enabled_with_result(SCHEDULE, False, **guard)
            disabled = store.get_edit_state(SCHEDULE)
            with self.assertRaisesRegex(ValueError, 'revision precondition failed'):
                store.delete_with_result(SCHEDULE, **guard)
            store.set_enabled_with_result(SCHEDULE, True, expected_revision=disabled['revision'])
            restored = store.get_edit_state(SCHEDULE)
            self.assertEqual({**restored, 'revision': current['revision']}, current)
            self.assertNotIn(restored['revision'], (current['revision'], disabled['revision']))

    def test_prefix_repair_rotates_revision_and_stale_delete_cannot_remove_schedule(self):
        with TemporaryDirectory() as tmp:
            store = RecurringScheduleStore(Path(tmp))
            store.add(_recurring_definition(extra_schedule={'enabled': False}))
            _seed_legacy_prefix(store)
            before = store.get_edit_state(SCHEDULE)
            guard = {'expected_next_run_at': before['next_run_at'], 'expected_revision': before['revision']}
            store.repair_key_prefix_with_result(SCHEDULE, 'repaired', **guard)
            after = store.get_edit_state(SCHEDULE)
            self.assertNotEqual(after['revision'], before['revision'])
            with self.assertRaisesRegex(ValueError, 'revision precondition failed'):
                store.delete_with_result(SCHEDULE, **guard)
            self.assertTrue(store.delete_with_result(SCHEDULE, expected_next_run_at=after['next_run_at'],
                                                      expected_revision=after['revision']))
            self.assertIsNone(store.get_edit_state(SCHEDULE))

    def test_existing_database_backfills_opaque_revision_once_and_backups_preserve_it(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, backup, restored = (root / name for name in ('source', 'backup', 'restored'))
            LocalControlPlane(source, storage='sqlite')
            original = RecurringScheduleStore(source)
            original.add(_recurring_definition())
            with original._connection() as connection:
                connection.execute('drop table recurring_schedule_revisions')
            upgraded = RecurringScheduleStore(source)
            state = upgraded.get_edit_state(SCHEDULE)
            self.assertRegex(state['revision'], r'^schedrev_[0-9a-f]{32}$')
            self.assertEqual(RecurringScheduleStore(source).get_edit_state(SCHEDULE), state)
            create_state_backup(source, backup)
            restore_state_backup(backup, restored)
            self.assertEqual(RecurringScheduleStore(restored).get_edit_state(SCHEDULE), state)

    def test_client_never_removes_revision_when_service_does_not_support_it(self):
        args = ('https://service.example', Path('/unused'), SCHEDULE, {'interval_seconds': 120})
        cursor, revision = '2026-08-11T00:00:00+00:00', 'schedrev_' + 'a' * 32
        with patch('skill2workflow.service_client._request_json',
                   side_effect=ServiceActionError('unsupported', status_code=400)) as request:
            with self.assertRaisesRegex(ValueError, 'expected_revision'):
                patch_recurring_schedule(*args, expected_next_run_at=cursor, expected_revision='invalid')
            request.assert_not_called()
            with self.assertRaises(ServiceActionError):
                patch_recurring_schedule(*args, expected_next_run_at=cursor, expected_revision=revision)
            request.assert_called_once()
            self.assertEqual(json.loads(request.call_args.kwargs['body'])['expected_revision'], revision)

    def test_concurrent_guarded_edits_and_rollback_preserve_the_winner(self):
        with TemporaryDirectory() as tmp:
            store = RecurringScheduleStore(Path(tmp))
            store.add(_recurring_definition())
            original = store.get_edit_state(SCHEDULE)
            guard = {'expected_next_run_at': original['next_run_at'], 'expected_revision': original['revision']}
            barrier = threading.Barrier(2)

            def edit(interval):
                barrier.wait(timeout=3)
                try:
                    return store.patch_with_result(SCHEDULE, {'interval_seconds': interval}, **guard)[1]
                except ValueError as error:
                    return str(error)

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(edit, (120, 180)))
            self.assertCountEqual(results, [True, 'recurring schedule revision precondition failed'])
            winner = store.get_edit_state(SCHEDULE)
            self.assertIn(winner['interval_seconds'], (120, 180))
            self.assertNotEqual(winner['revision'], original['revision'])
            with patch('skill2workflow.schedules._rotate_recurring_revision', side_effect=OSError):
                with self.assertRaises(OSError):
                    store.patch_with_result(SCHEDULE, {'interval_seconds': 240},
                                            expected_next_run_at=winner['next_run_at'], expected_revision=winner['revision'])
            self.assertEqual(store.get_edit_state(SCHEDULE), winner)
            self.assertEqual(store.get(SCHEDULE)['schedule']['interval_seconds'], winner['interval_seconds'])
