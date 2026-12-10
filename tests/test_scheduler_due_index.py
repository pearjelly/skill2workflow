"""The due scan uses compact UTC keys and takes a write lock only for due work."""

import subprocess
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.service import ServiceScheduleLoop
from skill2workflow.schedules import RecurringScheduleDispatcher, SchedulerLeaseError, _normalize_timestamp
from tests.test_recurring_schedules import _recurring_definition


class SchedulerDueIndexTests(TestCase):
    def test_due_index_utc_keys_validate_dates_and_truncate_fractional_seconds(self):
        from datetime import datetime
        for text in ("2028-02-29T00:00:00Z", "2028-02-29T00:00:00+00:00",
                     "2028-02-29T05:30:00.999999+05:30", "2028-02-28T21:00:00-03:00",
                     "2028-02-29 00:00:00.800", "2028-02-29"):
            with self.subTest(text=text):
                self.assertEqual(_normalize_timestamp(text, "now"), "2028-02-29T00:00:00+00:00")
        for invalid in ("2027-02-29T00:00:00Z", "2028-02-29T25:00:00+00:00", ""):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "^now must be an ISO-8601 timestamp"):
                _normalize_timestamp(invalid, "now")
        end_of_day = "2028-02-29T24:00:00+00:00"
        try:
            expected = datetime.fromisoformat(end_of_day)
        except ValueError:
            with self.assertRaises(ValueError):
                _normalize_timestamp(end_of_day, "now")
        else:
            self.assertEqual(_normalize_timestamp(end_of_day, "now"), expected.isoformat())

    def test_idle_claim_checks_lease_without_loading_inputs_or_taking_writer(self):
        with TemporaryDirectory() as tmp:
            dispatcher = RecurringScheduleDispatcher(Path(tmp))
            dispatcher.store.add(_recurring_definition())
            dispatcher.store.add(_recurring_definition(extra_schedule={
                "id": "disabled", "starts_at": "2026-01-01T00:00:00Z", "enabled": False,
            }))
            dispatcher.try_acquire(now_epoch=1000)
            statements = []
            connection_scope = dispatcher.store._connection

            @contextmanager
            def observed():
                with connection_scope() as connection:
                    connection.set_trace_callback(statements.append)
                    try:
                        yield connection
                    finally:
                        connection.set_trace_callback(None)

            with patch.object(dispatcher.store, "_connection", observed), patch(
                "skill2workflow.schedules._load_recurring_definition", side_effect=AssertionError("loaded input")
            ):
                self.assertEqual(dispatcher.claim_due("2026-08-10T23:59:59Z", now_epoch=1001), [])
                with self.assertRaises(SchedulerLeaseError):
                    dispatcher.claim_due("2026-08-10T23:59:59Z", now_epoch=1011)
            self.assertFalse(any("begin immediate" in s.lower() for s in statements))

            with connection_scope() as connection:
                probe = next(sql for sql in statements if "recurring_schedule_summaries" in sql)
                plan = connection.execute("explain query plan " + probe).fetchall()
                self.assertIn("COVERING INDEX", str(plan))
                self.assertIn("next_run_at", str(plan))

    def test_runtime_connection_configuration_and_thread_reuse(self):
        with TemporaryDirectory() as tmp:
            store = RecurringScheduleDispatcher(Path(tmp)).store
            with store._connection() as first:
                for setting, expected in (("journal_mode", "wal"), ("synchronous", 1),
                                          ("foreign_keys", 1), ("busy_timeout", 5000)):
                    self.assertEqual(first.execute(f"pragma {setting}").fetchone(), (expected,))
            with store._connection() as second:
                self.assertIs(first, second)


    @contextmanager
    def waiting_dispatcher(self, scheduler):
        waiting, dispatched = threading.Event(), threading.Event()
        store = scheduler.dispatcher.store
        wait = store.changed.wait

        def wait_for_change(delay):
            if delay is None or delay > 60:
                waiting.set()
            return wait(delay)

        def trigger(request):
            dispatched.set()
            return {"run_id": "run_1", "trigger_id": "trigger_1"}

        with patch.object(store.changed, "wait", side_effect=wait_for_change), patch.object(
            scheduler.dispatcher.control_plane, "trigger_workflow", side_effect=trigger
        ), patch.object(scheduler.dispatcher, "dispatch_due", wraps=scheduler.dispatcher.dispatch_due) as dispatch:
            scheduler.start()
            try:
                self.assertTrue(waiting.wait(3))
                yield dispatched, dispatch
            finally:
                scheduler.stop()

    def test_service_waits_for_committed_schedule_changes(self):
        with TemporaryDirectory() as tmp:
            scheduler = ServiceScheduleLoop(Path(tmp))
            with self.waiting_dispatcher(scheduler) as (dispatched, dispatch):
                self.assertFalse(dispatched.wait(0.45))
                self.assertEqual(dispatch.call_count, 1)
                scheduler.dispatcher.store.add(_recurring_definition(extra_schedule={"starts_at": "2000-01-01T00:00:00Z"}))
                self.assertTrue(dispatched.wait(2))

    def test_renewal_wakes_an_idle_dispatcher_after_an_independent_index_repair(self):
        from tests.support.storage_layout import split_layout

        for split in (False, True):
            with self.subTest(split=split), TemporaryDirectory() as directory:
                root = Path(directory)
                if split:
                    split_layout(root)
                loop = ServiceScheduleLoop(root)
                loop.dispatcher.lease_seconds = 3
                store = loop.dispatcher.store
                schedule = store.add(_recurring_definition(extra_schedule={"starts_at": "2000-01-01T00:00:00Z"}))
                # An incomplete historical index is rebuilt by the next workspace open.
                with store._writer() as db:
                    db.execute("delete from recurring_schedule_summaries")
                if split:
                    # Also cover an armed far-future timer when an earlier deadline appears.
                    store.add(_recurring_definition(extra_schedule={"id": "later", "starts_at": "2099-01-01T00:00:00Z"}))
                with store._connection() as db:
                    revision = db.execute("select revision from schedule_changes").fetchone()[0]
                with self.waiting_dispatcher(loop) as (dispatched, _):
                    command = [sys.executable, "-m", "skill2workflow.cli", "schedules", "list",
                               "--state-dir", str(root), "--limit", "2"]
                    result = subprocess.run(command, capture_output=True, timeout=10)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn(schedule["schedule"]["id"].encode(), result.stdout)
                    with store._connection() as db:
                        self.assertEqual(db.execute("select revision from schedule_changes").fetchone()[0], revision)
                    self.assertTrue(dispatched.wait(2), "repaired due occurrence did not wake the dispatcher")
                self.assertEqual([row["status"] for row in store.list_dispatches()], ["completed"])

    def test_retry_after_first_dispatch_preserves_advanced_cursor(self):
        with TemporaryDirectory() as tmp:
            dispatcher = RecurringScheduleDispatcher(Path(tmp))
            definition = _recurring_definition()
            dispatcher.store.add(definition)
            dispatcher.try_acquire(now_epoch=1000)
            dispatcher.claim_due("2026-08-11T00:00:00Z", now_epoch=1001)
            persisted = dispatcher.store.get(definition["schedule"]["id"])
            replay, created = dispatcher.store.add_with_result(definition)
            self.assertFalse(created)
            self.assertEqual(replay, persisted)
            self.assertEqual(replay["schedule"]["next_run_at"], "2026-08-11T00:01:00+00:00")
