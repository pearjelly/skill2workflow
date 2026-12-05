"""Validate new trigger keys without changing historical schedules or dispatches."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.schedules import RecurringScheduleDispatcher, RecurringScheduleStore
from tests.test_draft_release_preflight import _runtime
from tests.test_recurring_schedules import _recurring_definition, _workflow
from tests.test_service import AUTH_TOKEN, _post_json, _service_config


class RecurringPrefixAdmissionTests(TestCase):
    def test_boundary_dispatches_and_larger_prefixes_are_refused_before_storage(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            control = LocalControlPlane(root, storage="sqlite")
            control.publish_workflow(_workflow())
            store = RecurringScheduleStore(root)
            definition = _recurring_definition()
            for prefix in ("a" * 103, "z" * 128, "abc中", False, ""):
                definition["trigger"]["idempotency_key_prefix"] = prefix
                with self.subTest(prefix=prefix), self.assertRaisesRegex(ValueError, "102"):
                    store.add(definition)
            del definition["trigger"]["idempotency_key_prefix"]
            definition["schedule"]["id"] = "x" * 103
            with self.assertRaisesRegex(ValueError, "102"):
                store.add(definition)
            self.assertEqual(store.list(), [])
            definition["trigger"]["idempotency_key_prefix"] = "a" * 102
            store.add(definition)
            dispatcher = RecurringScheduleDispatcher(root, owner_id="boundary")
            self.assertTrue(dispatcher.try_acquire(now_epoch=1000))
            result = dispatcher.dispatch_due("2026-08-11T00:00:00Z", now_epoch=1001)
            self.assertEqual(result["failures"], 0)
            self.assertEqual(len(result["runs"][0]["idempotency_key"].encode("ascii")), 128)

    def test_historical_definition_and_dispatch_survive_read_and_explicit_repair(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            control = LocalControlPlane(root, storage="sqlite")
            control.publish_workflow(_workflow())
            store = RecurringScheduleStore(root)
            source = _recurring_definition(input_value={"report": "original"})
            record = store.add(source)
            schedule_id = record["schedule"]["id"]
            dispatcher = RecurringScheduleDispatcher(root, owner_id="history")
            self.assertTrue(dispatcher.try_acquire(now_epoch=1000))
            dispatcher.dispatch_due("2026-08-11T00:00:00Z", now_epoch=1001)
            dispatcher.release()
            history = store.list_dispatches()
            self.assertEqual(len(history), 1)
            original = store.get(schedule_id)
            original["trigger"]["idempotency_key_prefix"] = "x" * 128
            with store._connection() as connection:
                connection.execute("update recurring_schedules set definition_json=? where schedule_id=?",
                                   (json.dumps(original), schedule_id))
            reopened = RecurringScheduleStore(root)
            self.assertEqual(reopened.get(schedule_id), original)
            source["schedule"]["enabled"] = original["schedule"]["enabled"]
            source["trigger"]["idempotency_key_prefix"] = "repaired"
            with self.assertRaisesRegex(ValueError, "precondition failed"):
                reopened.update_with_result(schedule_id, source, expected_next_run_at="2000-01-01T00:00:00Z")
            self.assertEqual(reopened.get(schedule_id), original)
            fixed, changed = reopened.update_with_result(
                schedule_id, source, expected_next_run_at=original["schedule"]["next_run_at"])
            self.assertTrue(changed)
            self.assertEqual(fixed, {**original, "trigger": {**original["trigger"], "idempotency_key_prefix": "repaired"}})
            self.assertEqual(reopened.list_dispatches(), history)

    def test_create_api_reports_limit_without_echoing_the_prefix(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            definition = _recurring_definition()
            definition["trigger"]["idempotency_key_prefix"] = "private" * 15
            with _runtime(config) as (host, port):
                status, body = _post_json(f"http://{host}:{port}/api/v1/recurring-schedules", {"schedule": definition}, token=AUTH_TOKEN)
            self.assertEqual(status, 400)
            self.assertIn("102", body["error"])
            self.assertNotIn("private", body["error"])
