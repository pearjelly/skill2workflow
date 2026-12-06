import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.schedules import LocalScheduleRunner, RecurringScheduleStore, normalize_recurring_schedule_definition
from skill2workflow.service_client import (
    post_recurring_schedule_create, post_recurring_schedule_state, put_recurring_schedule_update,
)
from tests.test_http_json_admission import _runtime
from tests.test_recurring_schedules import _recurring_definition, _workflow as recurring_workflow
from tests.test_schedules import _schedule_definition, _workflow as one_shot_workflow
from tests.test_service import AUTH_TOKEN, _get_json, _patch_json, _post_json, _put_json, _service_config


SCHEDULE = 'schedule_hourly_report'


def _seed_legacy_prefix(store):
    definition = store.get(SCHEDULE)
    definition['trigger']['idempotency_key_prefix'] = 'private-旧-prefix'
    with store._connection() as connection:
        connection.execute('update recurring_schedules set definition_json=? where schedule_id=?',
                           (json.dumps(definition, ensure_ascii=False), SCHEDULE))
    return definition


class ScheduleTriggerKeyAdmissionTests(TestCase):
    def test_one_shot_rejects_unusable_explicit_and_default_keys_before_writing(self):
        with TemporaryDirectory() as tmp:
            runner = LocalScheduleRunner(Path(tmp), storage='sqlite')
            for schedule_id, explicit in (('a' * 103, None), ('报告', None), ('safe', 'private key'),
                                          ('safe', 'a' * 129), ('safe', 42), ('safe', 'bad\ud800')):
                with self.subTest(schedule_id=schedule_id, explicit=explicit):
                    definition = _schedule_definition(schedule_id=schedule_id)
                    if explicit is not None:
                        definition['trigger']['idempotency_key'] = explicit
                    with self.assertRaisesRegex(ValueError, r'trigger\.idempotency_key.*128 ASCII') as error:
                        runner.add_schedule(definition)
                    self.assertNotIn('private key', str(error.exception))
                    self.assertEqual(runner.list_schedules(), [])
            repaired = _schedule_definition(schedule_id='报告')
            repaired['trigger']['idempotency_key'] = 'x' * 127 + '+'
            self.assertEqual(runner.add_schedule(repaired)['trigger']['idempotency_key'], 'x' * 127 + '+')

    def test_legacy_one_shot_remains_readable_and_can_be_corrected_without_rekeying_it_implicitly(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            runner = LocalScheduleRunner(root, storage='sqlite')
            runner.control_plane.publish_workflow(one_shot_workflow('1.0.0'))
            definition = _schedule_definition(schedule_id='报告')
            path = runner.store.schedules_dir / '报告.json'
            path.write_text(json.dumps(definition), encoding='utf-8')
            self.assertTrue(runner.get_schedule('报告')['trigger']['idempotency_key'].startswith('报告:'))
            self.assertEqual(runner.list_schedules_bounded(10)['summary']['total'], 1)
            self.assertEqual(len(runner.list_due_schedules('2026-07-06T00:00:00Z', max_items=1)), 1)
            with self.assertRaisesRegex(ValueError, 'idempotency_key'):
                runner.run_due('2026-07-06T00:00:00Z')
            self.assertEqual(runner.control_plane.list_runs(), [])
            self.assertEqual(json.loads(path.read_text(encoding='utf-8')), definition)
            definition['trigger']['idempotency_key'] = 'repaired-once'
            runner.add_schedule(definition)
            result = runner.run_due('2026-07-06T00:00:00Z')
            self.assertEqual(result['runs'][0]['idempotency_key'], 'repaired-once')

    def test_recurring_authoring_requires_usable_prefix_even_when_defaulted(self):
        for prefix in ('a' * 103, '私有', 'not+allowed', '', None, 42, 'bad\ud800'):
            with self.subTest(prefix=prefix):
                definition = _recurring_definition()
                definition['trigger']['idempotency_key_prefix'] = prefix
                with self.assertRaisesRegex(ValueError, r'trigger\.idempotency_key_prefix.*102 ASCII'):
                    normalize_recurring_schedule_definition(definition)
        for schedule_id in ('a' * 103, '报告'):
            definition = _recurring_definition(extra_schedule={'id': schedule_id})
            with self.assertRaisesRegex(ValueError, 'explicit prefix'):
                normalize_recurring_schedule_definition(definition)
            definition['trigger']['idempotency_key_prefix'] = 'a' * 102
            accepted = normalize_recurring_schedule_definition(definition)
            self.assertEqual(accepted['schedule']['id'], schedule_id)
            self.assertEqual(accepted['trigger']['idempotency_key_prefix'], 'a' * 102)

    def test_legacy_recurring_can_be_disabled_and_repaired_but_not_reenabled_with_bad_prefix(self):
        with TemporaryDirectory() as tmp:
            store = RecurringScheduleStore(Path(tmp))
            store.add(_recurring_definition())
            original = _seed_legacy_prefix(store)
            cursor = original['schedule']['next_run_at']
            self.assertEqual(store.get(SCHEDULE), original)
            self.assertEqual(store.list(), [original])
            disabled, changed = store.set_enabled_with_result(SCHEDULE, False, expected_next_run_at=cursor)
            self.assertTrue(changed)
            self.assertEqual(disabled['trigger'], original['trigger'])
            for enable in (lambda: store.set_enabled(SCHEDULE, True),
                           lambda: store.patch_with_result(SCHEDULE, {'enabled': True}, expected_next_run_at=cursor)):
                with self.assertRaisesRegex(ValueError, 'idempotency_key_prefix.*102 ASCII'):
                    enable()
                self.assertEqual(store.get(SCHEDULE), disabled)
            store.patch_with_result(SCHEDULE, {'interval_seconds': 120}, expected_next_run_at=cursor)
            repair = _recurring_definition(interval_seconds=120, extra_schedule={'enabled': True})
            repair['trigger']['idempotency_key_prefix'] = 'explicit-fixed'
            updated, changed = store.update_with_result(SCHEDULE, repair, expected_next_run_at=cursor)
            self.assertTrue(changed)
            self.assertEqual(updated['schedule']['next_run_at'], cursor)
            self.assertEqual(updated['trigger']['idempotency_key_prefix'], 'explicit-fixed')

    def test_service_rejects_bad_authoring_and_legacy_activation_without_persisting_a_change(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            control = LocalControlPlane(config.state_dir, storage='sqlite')
            control.publish_workflow(recurring_workflow())
            store = RecurringScheduleStore(config.state_dir)
            starts = '2099-08-11T00:00:00Z'
            valid = _recurring_definition(extra_schedule={'starts_at': starts, 'enabled': False})
            store.add(valid)
            original = _seed_legacy_prefix(store)
            cursor = original['schedule']['next_run_at']
            invalid_new = _recurring_definition(extra_schedule={'id': 'new', 'starts_at': starts})
            invalid_new['trigger']['idempotency_key_prefix'] = 'private-' + 'x' * 105
            invalid_update = _recurring_definition(extra_schedule={'starts_at': starts, 'enabled': True})
            invalid_update['trigger']['idempotency_key_prefix'] = 'private-' + 'x' * 105
            with _runtime(config) as (host, port):
                base = f'http://{host}:{port}/api/v1/recurring-schedules'
                path = f'{base}/{SCHEDULE}'
                for status, error in (
                    _post_json(base, {'schedule': invalid_new}, token=AUTH_TOKEN),
                    _put_json(path, {'schedule': invalid_update, 'expected_next_run_at': cursor}, token=AUTH_TOKEN),
                    _post_json(path + '/enable', {'expected_next_run_at': cursor}, token=AUTH_TOKEN),
                    _patch_json(path, {'schedule': {'enabled': True}, 'expected_next_run_at': cursor}, token=AUTH_TOKEN),
                ):
                    self.assertEqual(status, 400)
                    self.assertIn('102 ASCII', error['error'])
                    self.assertNotIn('private-', error['error'])
                self.assertEqual(store.list(), [original])
                self.assertEqual(_get_json(base, token=AUTH_TOKEN)[0], 200)
                self.assertEqual(control.list_runs(), [])
                self.assertEqual(store.list_dispatches(), [])
                self.assertFalse(any(event['type'] in {'recurring_schedule_created', 'recurring_schedule_updated',
                    'recurring_schedule_patched', 'recurring_schedule_enabled'} for event in control.list_audit_events()))
                repaired = _put_json(path, {'schedule': valid, 'expected_next_run_at': cursor}, token=AUTH_TOKEN)
                self.assertEqual(repaired[0], 200)
                self.assertEqual(_post_json(path + '/enable', {'expected_next_run_at': cursor}, token=AUTH_TOKEN)[0], 200)

    def test_remote_client_refuses_bad_authoring_before_network(self):
        definition = _recurring_definition(extra_schedule={'enabled': True})
        definition['trigger']['idempotency_key_prefix'] = 'a' * 103
        with patch('skill2workflow.service_client._request_json') as request:
            args = ('https://service.example', Path('/unused'))
            with self.assertRaisesRegex(ValueError, '102 ASCII'):
                post_recurring_schedule_create(*args, definition)
            with self.assertRaisesRegex(ValueError, '102 ASCII'):
                put_recurring_schedule_update(*args, SCHEDULE, definition,
                    expected_next_run_at='2026-08-11T00:00:00+00:00')
            request.assert_not_called()

    def test_legacy_unicode_schedule_id_can_be_disabled_and_repaired_over_http(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            schedule_id = '定时报表'
            store = RecurringScheduleStore(config.state_dir)
            repair = _recurring_definition(extra_schedule={
                'id': schedule_id, 'starts_at': '2099-08-11T00:00:00Z', 'enabled': True,
            })
            repair['trigger']['idempotency_key_prefix'] = 'portable-prefix'
            legacy = store.add(repair)
            cursor = legacy['schedule']['next_run_at']
            legacy['trigger']['idempotency_key_prefix'] = schedule_id
            with store._connection() as connection:
                connection.execute('update recurring_schedules set definition_json=? where schedule_id=?',
                                   (json.dumps(legacy, ensure_ascii=False), schedule_id))
            with _runtime(config) as (host, port):
                args = (f'http://{host}:{port}', config.auth_token_file, schedule_id)
                disabled = post_recurring_schedule_state(*args, enabled=False, expected_next_run_at=cursor)
                self.assertEqual((disabled['schedule_id'], disabled['status']), (schedule_id, 'disabled'))
                result = put_recurring_schedule_update(*args, repair, expected_next_run_at=cursor)
                self.assertEqual((result['schedule_id'], result['next_run_at']), (schedule_id, cursor))
                self.assertEqual(store.get(schedule_id)['trigger']['idempotency_key_prefix'], 'portable-prefix')

    def test_decoded_schedule_route_still_requires_one_safe_component(self):
        from skill2workflow.service_routes import resolve

        base = '/api/v1/recurring-schedules/'
        route, arguments = resolve('PUT', base + '%E6%8A%A5%E8%A1%A8')
        self.assertEqual(route.name, 'recurring_schedule_update')
        self.assertEqual(arguments, (('报表',), {}))
        for suffix in ('bad%2Fid', 'bad%00id', '%FF', 'bad%252Fid', 'bad%3Fid'):
            self.assertEqual(resolve('PUT', base + suffix), (None, None))
