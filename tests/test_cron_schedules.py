from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow import service_client
from tests.support.runtime import serving
from tests.test_service import _approval_workflow, _service_config
from skill2workflow.schedules import LocalScheduleRunner, RecurringScheduleDispatcher
from tests.test_recurring_schedules import _recurring_definition


def _calendar(expr, zone, starts_at, policy="latest"):
    definition = _recurring_definition(missed_run_policy=policy, extra_schedule={
        "cron": expr, "timezone": zone, "starts_at": starts_at
    })
    del definition["schedule"]["interval_seconds"]
    definition["schema_version"] = "skill2workflow-schedule-0.3.0"
    return definition


class CronScheduleTests(TestCase):
    def test_backlogged_fixed_utc_cron_advances_from_the_recorded_cursor_in_one_match(self):
        from croniter import croniter

        with TemporaryDirectory() as tmp, ExitStack() as cleanup:
            runner = RecurringScheduleDispatcher(Path(tmp), owner_id="cron-owner")
            cleanup.callback(runner.control_plane.close)
            cleanup.callback(runner.store._connections.close)
            rule = _calendar("5 */2 * * *", "UTC", "2024-01-01T00:00:00Z")
            saved = runner.store.add(rule)["schedule"]
            # Editing the cadence can leave a cursor between two slots of the new rule.
            runner.store.patch_with_result(saved["id"], {"cron": "15 */2 * * *"},
                                           expected_next_run_at=saved["next_run_at"])
            self.assertTrue(runner.try_acquire(now_epoch=100))
            with patch.object(croniter, "get_next", autospec=True, side_effect=croniter.get_next) as next_match:
                claim, = runner.claim_due("2024-02-01T02:15:00Z", now_epoch=101)
            self.assertEqual((claim["scheduled_for"], claim["coalesced_occurrences"]),
                             ("2024-02-01T02:15:00+00:00", 374))
            self.assertEqual(runner.store.get(saved["id"])["schedule"]["next_run_at"],
                             "2024-02-01T04:15:00+00:00")
            self.assertLessEqual(next_match.call_count, 1)

    def test_calendar_catchup_keeps_uneven_midnight_spacing_and_weekday_restrictions(self):
        from skill2workflow.scheduler.cron import due_window

        first = datetime(2024, 1, 2, tzinfo=timezone.utc)
        cutoff = datetime(2024, 1, 9, tzinfo=timezone.utc)
        for expression, next_date, count in (
            ("*/23 * * * *", datetime(2024, 1, 9, 0, 23, tzinfo=timezone.utc), 505),
            ("0 0 * * TUE", datetime(2024, 1, 16, tzinfo=timezone.utc), 2),
        ):
            with self.subTest(expression=expression):
                self.assertEqual(due_window(expression, "UTC", first, cutoff), (cutoff, next_date, count))

    def test_calendar_insert_and_update_bind_named_columns_in_a_reordered_table(self):
        with TemporaryDirectory() as tmp:
            runner = LocalScheduleRunner(Path(tmp))
            store = runner.recurring_store
            with store._connection() as db:
                db.execute("drop table schedule_calendars")
                db.execute("""create table schedule_calendars(
                    timezone text not null, concurrency_policy text not null, schedule_id text primary key
                    references recurring_schedules(schedule_id) on delete cascade, jitter_seconds integer not null,
                    cron text not null)""")
            saved = runner.add_schedule(_calendar("15 9 * * MON", "Asia/Shanghai", "2099-01-01T00:00:00Z"))["schedule"]
            store.patch_with_result(saved["id"], {"concurrency_policy": "forbid"}, expected_next_run_at=saved["next_run_at"])
            item, = store.list_compact_bounded(1)["items"]
            self.assertEqual((item["cron"], item["timezone"], item["jitter_seconds"], item["concurrency_policy"]),
                             ("15 9 * * MON", "Asia/Shanghai", 0, "forbid"))

    def test_reopened_dispatch_observes_both_fall_back_occurrences(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            runner = LocalScheduleRunner(root, storage="sqlite")
            saved = runner.add_schedule(_calendar("30 1 * * *", "America/New_York", "2026-11-01T00:00:00Z"))
            self.assertEqual(saved["schedule"]["next_run_at"], "2026-11-01T05:30:00+00:00")
            dispatcher = RecurringScheduleDispatcher(root)
            dispatcher.try_acquire(now_epoch=1000)
            first, = dispatcher.claim_due("2026-11-01T05:30:00Z", now_epoch=1001)
            second, = dispatcher.claim_due("2026-11-01T06:30:00Z", now_epoch=1002)
            self.assertNotEqual(first["dispatch_id"], second["dispatch_id"])
            self.assertEqual(second["coalesced_occurrences"], 0)
            self.assertEqual(runner.get_schedule(first["schedule_id"])["schedule"]["next_run_at"],
                             "2026-11-02T06:30:00+00:00")

    def test_spring_gap_skipped_history_and_redacted_projection(self):
        with TemporaryDirectory() as tmp:
            dispatcher = RecurringScheduleDispatcher(Path(tmp))
            store = dispatcher.store
            saved = store.add(_calendar("30 2 * * *", "America/New_York", "2026-03-07T07:30:00Z", "skip"))
            dispatcher.try_acquire(now_epoch=1000)
            claim, = dispatcher.claim_due("2026-03-08T07:01:00Z", now_epoch=1001)
            self.assertEqual(claim["status"], "skipped")
            self.assertEqual(claim["scheduled_for"], "2026-03-08T07:00:00+00:00")
            self.assertEqual(claim["coalesced_occurrences"], 2)
            for row in [store.get_edit_state(saved["schedule"]["id"]), store.list_compact_bounded(10)["items"][0]]:
                self.assertEqual((row["cron"], row["timezone"], row["interval_seconds"]),
                                 ("30 2 * * *", "America/New_York", 0))

    def test_rejects_invalid_or_nondeterministic_calendar(self):
        with TemporaryDirectory() as tmp:
            runner = LocalScheduleRunner(Path(tmp), storage="sqlite")
            for expr, zone in [("R * * * *", "UTC"), ("bad", "UTC"), ("* * * * *", "../bad")]:
                with self.subTest(expr=expr, zone=zone), self.assertRaises(ValueError):
                    runner.add_schedule(_calendar(expr, zone, "2026-01-01T00:00:00Z"))


    def test_cron_through_published_service_endpoints_and_client(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _service_config(root)
            with serving(config, ready_timeout=3) as service:
                url = f"http://127.0.0.1:{service.server_address[1]}"
                token = root / "ingress.token"
                definition = _calendar("15 9 * * MON", "Asia/Shanghai", "2099-01-01T00:00:00Z")
                definition["schedule"]["enabled"] = True
                key = definition["schedule"]["id"]
                created = service_client.post_recurring_schedule_create(url, token, definition)
                listed, = service_client.fetch_recurring_schedule_list(url, token)["schedules"]
                edit = service_client.fetch_recurring_schedule_edit_state(url, token, key)
                for row in (created, listed, edit):
                    self.assertEqual(row["timezone"], "Asia/Shanghai")
                    self.assertEqual(row["cron"], "15 9 * * MON")
                updated = service_client.patch_recurring_schedule(
                    url, token, key, {"timezone": "UTC"}, expected_next_run_at=edit["next_run_at"]
                )
                self.assertTrue(updated["changed"])
                self.assertEqual(updated["timezone"], "UTC")

    def test_jitter_is_stable_across_reopen_and_survives_missed_slots(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            schedule = _calendar("* * * * *", "UTC", "2026-01-01T00:00:00Z")
            schedule["schedule"]["jitter_seconds"] = 30
            runner = LocalScheduleRunner(root, storage="sqlite")
            saved = runner.add_schedule(schedule)
            cursor = saved["schedule"]["next_run_at"]
            from datetime import datetime
            seconds = datetime.fromisoformat(cursor).second
            self.assertIn(seconds, range(31))
            dispatcher = RecurringScheduleDispatcher(root)
            dispatcher.try_acquire(now_epoch=1000)
            self.assertEqual(dispatcher.store.get(saved["schedule"]["id"])["schedule"]["next_run_at"], cursor)
            claim, = dispatcher.claim_due("2026-01-01T00:02:30Z", now_epoch=1001)
            self.assertEqual(claim["scheduled_for"], f"2026-01-01T00:02:{seconds:02d}+00:00")
            self.assertEqual(claim["coalesced_occurrences"], 2)


    def test_overlap_policies_include_waiting_workflows(self):
        for policy in ("allow", "forbid", "replace"):
            with self.subTest(policy=policy), TemporaryDirectory() as tmp:
                dispatcher = RecurringScheduleDispatcher(Path(tmp))
                workflow = _approval_workflow()
                dispatcher.control_plane.publish_workflow(workflow)
                definition = _calendar("* * * * *", "UTC", "2026-01-01T00:00:00Z")
                definition["schedule"].update(workflow_id=workflow["workflow"]["id"], version="0.1.0",
                                              concurrency_policy=policy)
                dispatcher.store.add(definition)
                dispatcher.try_acquire(now_epoch=1000)
                first = dispatcher.dispatch_due("2026-01-01T00:00:00Z", now_epoch=1001)
                second = dispatcher.dispatch_due("2026-01-01T00:01:00Z", now_epoch=1002)
                prior = dispatcher.control_plane.get_run(first["runs"][0]["run_id"])
                self.assertEqual(second["count"], 0 if policy == "forbid" else 1)
                self.assertEqual(prior["status"], "cancelled" if policy == "replace" else "waiting")
                if policy == "forbid":
                    self.assertEqual(second["skipped"], 1)

    def test_failed_dispatch_enters_durable_dlq_and_acknowledgement_does_not_replay(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            dispatcher = RecurringScheduleDispatcher(root)
            dispatcher.store.add(_calendar("* * * * *", "UTC", "2026-01-01T00:00:00Z"))
            dispatcher.try_acquire(now_epoch=1000)
            result = dispatcher.dispatch_due("2026-01-01T00:00:00Z", now_epoch=1001)
            self.assertEqual(result["failures"], 1)
            reopened = LocalScheduleRunner(root, storage="sqlite").recurring_store
            letter, = reopened.list_dead_letters(max_items=1)
            self.assertEqual(letter["status"], "failed")
            self.assertNotIn("input", letter)
            self.assertTrue(reopened.acknowledge_dead_letter(letter["dispatch_id"])["changed"])
            self.assertFalse(reopened.acknowledge_dead_letter(letter["dispatch_id"])["changed"])
            self.assertEqual(reopened.list_dead_letters(), [])
            self.assertEqual(reopened.list_dispatches()[0]["status"], "failed")
