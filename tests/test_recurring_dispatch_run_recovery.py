import json
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.backup import create_state_backup, restore_state_backup
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.retention import apply_state_retention
from skill2workflow.state_layout import runtime_database
from skill2workflow.schedules import RecurringScheduleDispatcher, RecurringScheduleStore
from skill2workflow.storage import SqliteControlStore
from skill2workflow.service_client import ServiceActionError, fetch_recurring_dispatch_run_review
from tests.test_approval_review import _invoke
from tests.test_http_json_admission import _runtime
from tests.test_recurring_schedules import _recurring_definition, _workflow
from tests.test_retention import _policy
from tests.test_service import AUTH_TOKEN, _get_json, _service_config


SCHEDULE = 'schedule_hourly_report'


def _replace(store, definition):
    definition['schedule']['enabled'] = True
    return store.update_with_result(SCHEDULE, definition,
        expected_next_run_at=store.get(SCHEDULE)['schedule']['next_run_at'])


class RecurringDispatchRunRecoveryTests(TestCase):
    def test_edit_during_admission_never_retargets_the_claimed_occurrence(self):
        for field in ('input', 'prefix', 'version'):
            with self.subTest(field=field), TemporaryDirectory() as tmp:
                root = Path(tmp)
                control = LocalControlPlane(root, storage='sqlite')
                control.publish_workflow(_workflow())
                second = _workflow()
                second['workflow']['version'] = '2.0.0'
                control.publish_workflow(second)
                store = RecurringScheduleStore(root)
                store.add(_recurring_definition())
                dispatcher = RecurringScheduleDispatcher(root, owner_id='old', lease_seconds=30)
                self.assertTrue(dispatcher.try_acquire(now_epoch=1000))
                replacement = _recurring_definition(input_value={'report': 'changed'} if field == 'input' else None,
                    extra_schedule={'version': '2.0.0'} if field == 'version' else None)
                if field == 'prefix':
                    replacement['trigger']['idempotency_key_prefix'] = 'new-prefix'

                def change_after_claim(replacement=replacement, store=store):
                    _, changed = _replace(store, replacement)
                    self.assertTrue(changed)
                    return True

                outcome = dispatcher.dispatch_due('2026-08-11T00:00:00Z', now_epoch=1001,
                                                  admit_trigger=change_after_claim)
                self.assertEqual(outcome['count'], 0)
                self.assertEqual(control.list_runs(), [])
                record = store.list_dispatches()[0]
                self.assertEqual((record['status'], record['error_type']), ('uncertain', 'DispatchRequestChanged'))
                self.assertEqual(dispatcher.dispatch_due('2026-08-11T00:00:00Z', now_epoch=1002)['count'], 0)
                following = dispatcher.dispatch_due('2026-08-11T00:01:00Z', now_epoch=1003)
                self.assertEqual(following['count'], 1)
                run = following['runs'][0]
                self.assertEqual(run['workflow_version'], replacement['schedule']['version'])
                self.assertEqual(control.get_run(run['run_id'])['context']['input'], replacement['trigger']['input'])
                if field == 'prefix':
                    self.assertTrue(run['idempotency_key'].startswith('new-prefix:'))

    def test_same_trigger_with_changed_cadence_is_not_falsely_withheld(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            control = LocalControlPlane(root, storage='sqlite')
            control.publish_workflow(_workflow())
            store = RecurringScheduleStore(root)
            store.add(_recurring_definition())
            dispatcher = RecurringScheduleDispatcher(root, owner_id='old', lease_seconds=30)
            self.assertTrue(dispatcher.try_acquire(now_epoch=1000))

            def change_cadence():
                _replace(store, _recurring_definition(interval_seconds=120))
                return True

            outcome = dispatcher.dispatch_due('2026-08-11T00:00:00Z', now_epoch=1001, admit_trigger=change_cadence)
            self.assertEqual(outcome['count'], 1)
            self.assertEqual(store.get(SCHEDULE)['schedule']['interval_seconds'], 120)

    def test_remote_lookup_finds_failed_and_recovered_dispatch_runs_after_schedule_edit(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            control = LocalControlPlane(config.state_dir, storage='sqlite')
            control.publish_workflow(_workflow())
            starts = {'starts_at': '2099-08-11T00:00:00Z'}
            store = RecurringScheduleStore(config.state_dir)
            store.add(_recurring_definition(extra_schedule=starts, input_value={'report': 'private-dispatch-input'}))
            dispatcher = RecurringScheduleDispatcher(config.state_dir, owner_id='old', lease_seconds=30)
            self.assertTrue(dispatcher.try_acquire(now_epoch=1000))
            with patch.object(SqliteControlStore, 'complete_trigger_idempotency', side_effect=OSError):
                result = dispatcher.dispatch_due(starts['starts_at'], now_epoch=1001)
            self.assertEqual((result['count'], result['failures']), (0, 1))
            first_run = control.list_runs()[0]['run_id']
            with patch.object(dispatcher, '_finish_claim', side_effect=OSError), self.assertRaises(OSError):
                dispatcher.dispatch_due('2099-08-11T00:01:00Z', now_epoch=1002)
            dispatcher.release()
            second_run = next(run['run_id'] for run in control.list_runs() if run['run_id'] != first_run)
            failed, pending = store.list_dispatches()
            self.assertEqual((failed['status'], pending['status']), ('failed', 'claimed'))
            self.assertEqual((failed['run_id'], pending['run_id']), ('', ''))
            self.assertNotIn('fingerprint', json.dumps([failed, pending]))
            _replace(store, _recurring_definition(extra_schedule=starts, input_value={'report': 'new-value'}))
            with _runtime(config) as (host, port):
                url = f'http://{host}:{port}'
                before = control.list_audit_events()
                observed = store.list_dispatches()
                self.assertEqual([dispatch['status'] for dispatch in observed], ['failed', 'uncertain'])
                route = f"{url}/api/v1/recurring-schedule-dispatches/{failed['dispatch_id']}/run"
                self.assertEqual(_get_json(route, token='wrong')[0], 401)
                with patch.object(LocalControlPlane, 'trigger_workflow', side_effect=AssertionError('write route')), \
                        patch.object(RecurringScheduleStore, 'get', side_effect=AssertionError('current definition')):
                    for dispatch, run_id in zip(observed, (first_run, second_run), strict=True):
                        dispatch_id = dispatch['dispatch_id']
                        code, out, errors = _invoke(['service-recurring-dispatch-find-run', dispatch_id,
                            '--service-url', url, '--auth-token-file', str(config.auth_token_file)])
                        self.assertEqual((code, errors), (0, ''))
                        report = json.loads(out)
                        self.assertEqual(report['dispatch_id'], dispatch_id)
                        self.assertEqual((report['run']['run_id'], report['run']['run_status']),
                                         (run_id, 'interrupted' if run_id == first_run else 'completed'))
                        for private in ('private-dispatch-input', 'new-value', 'fingerprint', AUTH_TOKEN):
                            self.assertNotIn(private, out)
                        code, text, errors = _invoke(['service-recurring-dispatch-find-run', dispatch_id,
                            '--service-url', url, '--auth-token-file', str(config.auth_token_file), '--format', 'text'])
                        self.assertEqual((code, errors), (0, ''))
                        self.assertIn("Dispatch run found: " + report["run"]["run_status"], text)
                        self.assertIn('Dispatch: ' + dispatch_id, text)
                        self.assertIn('service-show ' + run_id, text)
                        explanation = ('The external outcome is unknown.' if run_id == first_run else
                                       'Completion does not prove an external action succeeded.')
                        self.assertIn(explanation, text)
                        self.assertIn('Finding a run does not resolve the dispatch.', text)
                        self.assertIn('This lookup did not write a review or start a run.', text)
                        for private in ('private-dispatch-input', 'new-value', 'fingerprint', AUTH_TOKEN, tmp):
                            self.assertNotIn(private, text)
                self.assertEqual(_get_json(route + '?ignored=1', token=AUTH_TOKEN)[0], 404)
            self.assertEqual(control.list_audit_events(), before)
            self.assertEqual(store.list_dispatches(), observed)
            self.assertEqual(len(control.list_runs()), 2)

    def test_backups_preserve_bindings_and_retention_purges_them_with_dispatches(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, backup, restored, retained = [root / part for part in ('source', 'backup', 'restored', 'retained')]
            control = LocalControlPlane(source, storage='sqlite')
            control.publish_workflow(_workflow())
            store = RecurringScheduleStore(source)
            starts = '2025-12-01T00:00:00Z'
            store.add(_recurring_definition(extra_schedule={'starts_at': starts}))
            dispatcher = RecurringScheduleDispatcher(source, owner_id='old', lease_seconds=30)
            self.assertTrue(dispatcher.try_acquire(now_epoch=1000))
            run = dispatcher.dispatch_due(starts, now_epoch=1001)['runs'][0]
            dispatcher.release()
            with control.executor.store._connection() as connection:
                connection.execute("update runs set updated_at='2026-02-01' where run_id=?", (run['run_id'],))
            dispatch_id = run['dispatch_id']
            expected = store.lookup_dispatch_trigger_binding(dispatch_id)
            self.assertIsNotNone(expected)
            create_state_backup(source, backup)
            restore_state_backup(backup, restored)
            self.assertEqual(RecurringScheduleStore(restored).lookup_dispatch_trigger_binding(dispatch_id), expected)
            result = apply_state_retention(source, retained, _policy())
            self.assertEqual(result['deleted_terminal_dispatches'], 1)
            self.assertEqual(result['deleted_terminal_runs'], 0)
            self.assertIsNone(RecurringScheduleStore(retained).lookup_dispatch_trigger_binding(dispatch_id))
            with closing(sqlite3.connect(runtime_database(retained, 'scheduler.sqlite3'))) as connection:
                self.assertEqual(connection.execute('select count(*) from dispatch_trigger_bindings').fetchone()[0], 0)
            self.assertEqual(store.lookup_dispatch_trigger_binding(dispatch_id), expected)

    def test_claim_binding_and_cursor_roll_back_together(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = RecurringScheduleStore(root)
            original = store.add(_recurring_definition())
            dispatcher = RecurringScheduleDispatcher(root, owner_id='old', lease_seconds=30)
            self.assertTrue(dispatcher.try_acquire(now_epoch=1000))
            with store._connection() as connection:
                connection.execute("""
                    create trigger refuse_binding before insert on dispatch_trigger_bindings
                    begin select raise(abort, 'synthetic fault'); end
                """)
            with self.assertRaises(sqlite3.IntegrityError):
                dispatcher.claim_due('2026-08-11T00:00:00Z', now_epoch=1001)
            self.assertEqual(store.list_dispatches(), [])
            self.assertEqual(store.get(SCHEDULE), original)

    def test_client_refuses_wrong_dispatch_id_without_followup_request(self):
        with patch('skill2workflow.service_client._get_json', return_value={
            'schema_version': 'skill2workflow-recurring-dispatch-run-review-0.1.0',
            'dispatch_id': 'dispatch_other', 'run': {},
        }) as get:
            with self.assertRaises(ServiceActionError):
                fetch_recurring_dispatch_run_review('http://127.0.0.1', Path('/unused/token'), 'dispatch_original')
            get.assert_called_once()
            self.assertTrue(get.call_args.kwargs['reject_duplicate_keys'])
