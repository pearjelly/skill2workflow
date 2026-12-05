import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.schedules import RecurringScheduleDispatcher, RecurringScheduleStore
from skill2workflow.service_client import ServiceActionError, patch_recurring_schedule
from tests.test_approval_review import _invoke
from tests.test_http_json_admission import _runtime
from tests.test_recurring_schedules import _recurring_definition, _workflow
from tests.test_schedule_trigger_key_admission import SCHEDULE, _seed_legacy_prefix
from tests.test_service import AUTH_TOKEN, _patch_json, _service_config


PRIVATE_INPUT = {'report': 'private-original-input'}
REPAIRED = 'private-repaired-prefix'


class ScheduleKeyPrefixRepairTests(TestCase):
    def test_store_repair_is_prefix_only_idempotent_and_fenced(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            control = LocalControlPlane(root, storage='sqlite')
            control.publish_workflow(_workflow())
            store = RecurringScheduleStore(root)
            store.add(_recurring_definition(input_value=PRIVATE_INPUT))
            dispatcher = RecurringScheduleDispatcher(root, owner_id='owner', lease_seconds=30)
            self.assertTrue(dispatcher.try_acquire(now_epoch=1000))
            first = dispatcher.dispatch_due('2026-08-11T00:00:00Z', now_epoch=1001)['runs'][0]
            dispatcher.release()
            history = store.list_dispatches()
            store.set_enabled(SCHEDULE, False)
            original = _seed_legacy_prefix(store)
            cursor = original['schedule']['next_run_at']
            self.assertEqual(original['schedule']['last_run_id'], first['run_id'])
            with self.assertRaisesRegex(ValueError, 'precondition failed'):
                store.repair_key_prefix_with_result(SCHEDULE, REPAIRED, expected_next_run_at='2026-08-11T00:00:00Z')
            self.assertEqual(store.get(SCHEDULE), original)
            result, changed = store.repair_key_prefix_with_result(SCHEDULE, REPAIRED, expected_next_run_at=cursor)
            expected = {**original, 'trigger': {**original['trigger'], 'idempotency_key_prefix': REPAIRED}}
            self.assertEqual((result, changed), (expected, True))
            self.assertEqual(store.repair_key_prefix_with_result(SCHEDULE, REPAIRED, expected_next_run_at=cursor),
                             (expected, False))
            with self.assertRaisesRegex(ValueError, 'already usable'):
                store.repair_key_prefix_with_result(SCHEDULE, 'different-valid-prefix', expected_next_run_at=cursor)
            self.assertEqual(store.get(SCHEDULE), expected)
            self.assertEqual(store.list_dispatches(), history)
            self.assertEqual(len(control.list_runs()), 1)

    def test_two_concurrent_repairs_cannot_overwrite_each_other(self):
        with TemporaryDirectory() as tmp:
            store = RecurringScheduleStore(Path(tmp))
            store.add(_recurring_definition(extra_schedule={'enabled': False}))
            cursor = _seed_legacy_prefix(store)['schedule']['next_run_at']
            barrier = threading.Barrier(2)

            def repair(prefix):
                barrier.wait(timeout=3)
                try:
                    record, changed = store.repair_key_prefix_with_result(SCHEDULE, prefix, expected_next_run_at=cursor)
                except ValueError as error:
                    return str(error), None
                return changed, record['trigger']['idempotency_key_prefix']

            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(pool.map(repair, ('first-prefix', 'second-prefix')))
            winners = [prefix for result, prefix in outcomes if result is True]
            self.assertEqual(len(winners), 1)
            self.assertEqual(store.get(SCHEDULE)['trigger']['idempotency_key_prefix'], winners[0])
            rejected = next(result for result, prefix in outcomes if prefix is None)
            self.assertIn('already usable', rejected)

    def test_real_remote_patch_repairs_without_sending_input_or_returning_prefix(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _service_config(root)
            store = RecurringScheduleStore(config.state_dir)
            store.add(_recurring_definition(extra_schedule={'starts_at': '2099-08-11T00:00:00Z', 'enabled': False},
                                           input_value=PRIVATE_INPUT))
            original = _seed_legacy_prefix(store)
            cursor = original['schedule']['next_run_at']
            repair_file = root / 'repair.json'
            repair_file.write_text(json.dumps({'repair_key_prefix': REPAIRED}), encoding='utf-8')
            with _runtime(config) as (host, port):
                url = f'http://{host}:{port}'
                endpoint = f'{url}/api/v1/recurring-schedules/{SCHEDULE}'
                body = {'repair_key_prefix': REPAIRED, 'expected_next_run_at': cursor}
                self.assertEqual(_patch_json(endpoint, body, token='wrong')[0], 401)
                stale = _patch_json(endpoint, {**body, 'expected_next_run_at': '2099-08-11T00:01:00Z'}, token=AUTH_TOKEN)
                self.assertEqual(stale, (409, {'error': 'recurring schedule patch precondition failed'}))
                for invalid in ({**body, 'schedule': {'enabled': True}}, {**body, 'trigger': {'input': {}}},
                                {**body, 'repair_key_prefix': 'private invalid'}, {**body, 'repair_key_prefix': None},
                                {**body, 'expected_next_run_at': 'private body must not found'}):
                    status, error = _patch_json(endpoint, invalid, token=AUTH_TOKEN)
                    self.assertEqual(status, 400)
                    self.assertNotIn('private', json.dumps(error))
                    self.assertEqual(store.get(SCHEDULE), original)
                args = ['service-recurring-schedule-patch', SCHEDULE, str(repair_file),
                        '--expected-next-run-at', cursor, '--service-url', url,
                        '--auth-token-file', str(config.auth_token_file)]
                for expected_change in (True, False):
                    code, out, errors = _invoke(args)
                    self.assertEqual((code, errors), (0, ''))
                    result = json.loads(out)
                    self.assertEqual((result['changed'], result['enabled'], result['next_run_at']),
                                     (expected_change, False, cursor))
                    self.assertNotIn(REPAIRED, out)
                    self.assertNotIn(PRIVATE_INPUT['report'], out)
                status, error = _patch_json(endpoint, {**body, 'repair_key_prefix': 'no-overwrite'}, token=AUTH_TOKEN)
                self.assertEqual((status, error), (409, {'error': 'recurring schedule key prefix is already usable'}))
            persisted = store.get(SCHEDULE)
            self.assertEqual(persisted['schedule'], original['schedule'])
            self.assertEqual(persisted['trigger'], {**original['trigger'], 'idempotency_key_prefix': REPAIRED})
            control = LocalControlPlane(config.state_dir, storage='sqlite')
            events = control.list_audit_events()
            self.assertEqual([event['changed'] for event in events if event['type'] == 'recurring_schedule_patched'],
                             [True, False])
            audit = json.dumps(events, ensure_ascii=False)
            self.assertNotIn(REPAIRED, audit)
            self.assertNotIn(PRIVATE_INPUT['report'], audit)
            self.assertEqual(control.list_runs(), [])
            self.assertEqual(store.list_dispatches(), [])

    def test_repair_after_claim_only_affects_future_occurrences(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            control = LocalControlPlane(root, storage='sqlite')
            control.publish_workflow(_workflow())
            store = RecurringScheduleStore(root)
            store.add(_recurring_definition(input_value=PRIVATE_INPUT))
            _seed_legacy_prefix(store)
            dispatcher = RecurringScheduleDispatcher(root, owner_id='owner', lease_seconds=30)
            self.assertTrue(dispatcher.try_acquire(now_epoch=1000))

            def repair_after_claim():
                cursor = store.get(SCHEDULE)['schedule']['next_run_at']
                store.repair_key_prefix_with_result(SCHEDULE, REPAIRED, expected_next_run_at=cursor)
                return True

            first = dispatcher.dispatch_due('2026-08-11T00:00:00Z', now_epoch=1001, admit_trigger=repair_after_claim)
            self.assertEqual(first['count'], 0)
            self.assertEqual(store.list_dispatches()[0]['error_type'], 'DispatchRequestChanged')
            self.assertEqual(control.list_runs(), [])
            second = dispatcher.dispatch_due('2026-08-11T00:01:00Z', now_epoch=1002)['runs'][0]
            self.assertTrue(second['idempotency_key'].startswith(REPAIRED + ':'))
            self.assertEqual(control.get_run(second['run_id'])['context']['input'], PRIVATE_INPUT)

    def test_client_sends_only_prefix_and_does_not_fallback_to_full_update(self):
        args = ('https://service.example', Path('/unused'), SCHEDULE)
        cursor = '2026-08-11T00:00:00+00:00'
        with patch('skill2workflow.service_client._request_json',
                   side_effect=ServiceActionError('unsupported', status_code=400)) as request:
            for invalid in ({'repair_key_prefix': 'a' * 103}, {'repair_key_prefix': REPAIRED, 'enabled': True}):
                with self.assertRaises(ValueError):
                    patch_recurring_schedule(*args, invalid, expected_next_run_at=cursor)
            request.assert_not_called()
            with self.assertRaises(ServiceActionError):
                patch_recurring_schedule(*args, {'repair_key_prefix': REPAIRED}, expected_next_run_at=cursor)
            request.assert_called_once()
            self.assertEqual(request.call_args.kwargs['method'], 'PATCH')
            self.assertEqual(json.loads(request.call_args.kwargs['body']),
                             {'repair_key_prefix': REPAIRED, 'expected_next_run_at': cursor})
