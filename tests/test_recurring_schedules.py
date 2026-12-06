import json
import sqlite3
from scripts.skill2workflow_testing.service import linear_workflow
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.state_layout import runtime_database
from skill2workflow.schedules import (
    RECURRING_SCHEDULE_SCHEMA_VERSION,
    LocalScheduleRunner,
    LocalScheduleStore,
    RecurringScheduleDispatcher,
    RecurringScheduleStore,
    _iter_stale_claim_rows,
    normalize_recurring_schedule_definition,
)
from skill2workflow.triggers import MAX_TRIGGER_INPUT_BYTES


class RecurringScheduleContractTests(TestCase):
    def test_restart_smoke_waits_for_the_first_new_dispatch_to_settle(self):
        from scripts import recurring_scheduler_smoke as smoke

        prior = {"dispatch_id": "prior", "status": "completed"}
        early = {"dispatch_id": "first-new", "status": "claimed"}
        later = {"dispatch_id": "second-new", "status": "completed"}
        for outcome in ("completed", "failed", "uncertain"):
            with self.subTest(outcome=outcome), TemporaryDirectory() as tmp:
                settled = {**early, "status": outcome}
                with patch.object(smoke, "RecurringScheduleStore") as store:
                    read = store.return_value.list_dispatches
                    read.side_effect = [[prior, early, later], [prior, settled, later]]
                    self.assertEqual(smoke._wait_for_first_dispatch(Path(tmp), {"prior"}), settled)
                    self.assertEqual(read.call_count, 2)

    def test_normalize_recurring_schedule_has_explicit_recovery_semantics(self):
        schedule = normalize_recurring_schedule_definition(_recurring_definition())

        self.assertEqual(schedule["schema_version"], RECURRING_SCHEDULE_SCHEMA_VERSION)
        self.assertEqual(
            schedule["schedule"],
            {
                "id": "schedule_hourly_report",
                "workflow_id": "workflow_recurring",
                "version": "1.0.0",
                "starts_at": "2026-08-11T00:00:00+00:00",
                "interval_seconds": 60,
                "missed_run_policy": "latest",
                "enabled": True,
                "status": "active",
                "next_run_at": "2026-08-11T00:00:00+00:00",
                "last_scheduled_for": "",
                "last_run_id": "",
                "last_trigger_id": "",
            },
        )
        self.assertEqual(
            schedule["trigger"],
            {
                "source": "recurring-schedule:schedule_hourly_report",
                "idempotency_key_prefix": "schedule_hourly_report",
                "input": {"report": "hourly"},
            },
        )

    def test_normalize_recurring_schedule_rejects_unsafe_or_ambiguous_contracts(self):
        cases = [
            ({}, "schema_version"),
            ({"schedule": {}}, "schema_version"),
            (_recurring_definition(interval_seconds=0), "interval_seconds"),
            (_recurring_definition(missed_run_policy="all"), "missed_run_policy"),
            (_recurring_definition(extra_schedule={"next_run_at": "2026-01-01T00:00:00Z"}), "unknown"),
        ]
        for payload, pattern in cases:
            with self.subTest(pattern=pattern):
                with self.assertRaisesRegex(ValueError, pattern):
                    normalize_recurring_schedule_definition(payload)

        with self.assertRaisesRegex(ValueError, "recurring schedule trigger input exceeds"):
            normalize_recurring_schedule_definition(
                _recurring_definition(input_value={"payload": "x" * MAX_TRIGGER_INPUT_BYTES})
            )


class RecurringSchedulePersistenceTests(TestCase):
    def test_existing_recurring_retry_survives_historical_one_shot_collision(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = RecurringScheduleStore(root)
            definition = _recurring_definition()
            original, created = store.add_with_result(definition)
            self.assertTrue(created)
            LocalScheduleStore(root).save({
                'schedule': {'id': 'schedule_hourly_report', 'workflow_id': 'workflow_recurring',
                             'version': '1.0.0', 'run_at': '2026-08-11T00:00:00Z'},
                'trigger': {'input': {}},
            })
            replay, created = store.add_with_result(definition)
            self.assertFalse(created)
            self.assertEqual(replay, original)

    def test_unadmitted_claim_preserves_previous_run_and_is_not_replayed(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            control = LocalControlPlane(root, storage='sqlite')
            control.publish_workflow(_workflow())
            store = RecurringScheduleStore(root)
            store.add(_recurring_definition())
            dispatcher = RecurringScheduleDispatcher(root, owner_id='owner', lease_seconds=30)
            self.assertTrue(dispatcher.try_acquire(now_epoch=1000))
            first = dispatcher.dispatch_due('2026-08-11T00:00:00Z', now_epoch=1001)
            self.assertEqual(first['count'], 1)
            run_id = first['runs'][0]['run_id']
            second = dispatcher.dispatch_due('2026-08-11T00:01:00Z', now_epoch=1002,
                                             admit_trigger=lambda: False)
            self.assertEqual(second['count'], 0)
            records = {row['scheduled_for']: row for row in store.list_dispatches()}
            withheld = records['2026-08-11T00:01:00+00:00']
            self.assertEqual((withheld['status'], withheld['error_type']), ('uncertain', 'DispatchNotAdmitted'))
            self.assertEqual(store.get('schedule_hourly_report')['schedule']['last_run_id'], run_id)
            self.assertEqual(len(control.list_runs()), 1)
            repeated = dispatcher.dispatch_due('2026-08-11T00:01:00Z', now_epoch=1003)
            self.assertEqual(repeated['count'], 0)
            self.assertEqual(len(control.list_runs()), 1)

    def test_due_runner_releases_lease_after_real_corrupt_stale_claim_then_recovers(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            control = LocalControlPlane(root, storage='sqlite')
            control.publish_workflow(_workflow())
            runner = LocalScheduleRunner(root, storage='sqlite')
            runner.add_schedule(_recurring_definition())
            old = RecurringScheduleDispatcher(root, owner_id='old-owner', lease_seconds=10)
            self.assertTrue(old.try_acquire(now_epoch=900))
            claims = old.claim_due('2026-08-11T00:00:00Z', now_epoch=900)
            self.assertEqual(len(claims), 1)
            with old.store._connection() as connection:
                original = connection.execute('select record_json from schedule_dispatches').fetchone()[0]
                connection.execute("update schedule_dispatches set record_json = '{'")
            with self.assertRaises(ValueError):
                runner.run_due('2026-08-11T00:00:00Z', lease_now_epoch=1000)
            self.assertEqual(control.list_runs(), [])
            with old.store._connection() as connection:
                status, contents = connection.execute('select status, record_json from schedule_dispatches').fetchone()
                self.assertEqual((status, contents), ('claimed', '{'))
                connection.execute('update schedule_dispatches set record_json = ?', (original,))
            result = runner.run_due('2026-08-11T00:00:00Z', lease_now_epoch=1001)
            self.assertEqual(result['count'], 0)
            self.assertEqual(runner.list_dispatches()[0]['status'], 'uncertain')
            self.assertEqual(control.list_runs(), [])

    def test_due_runner_releases_owned_lease_after_stale_recovery_failure(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            control = LocalControlPlane(root, storage='sqlite')
            control.publish_workflow(_workflow())
            runner = LocalScheduleRunner(root, storage='sqlite')
            runner.add_schedule(_recurring_definition())
            with patch.object(RecurringScheduleDispatcher, 'recover_stale_claims',
                              side_effect=OSError('synthetic recovery failure')):
                with self.assertRaisesRegex(OSError, 'synthetic recovery failure'):
                    runner.run_due('2026-08-11T00:00:00Z', lease_now_epoch=1000)
            self.assertEqual(control.list_runs(), [])
            self.assertEqual(runner.list_dispatches(), [])
            result = runner.run_due('2026-08-11T00:00:00Z', lease_now_epoch=1001)
            self.assertEqual(result['count'], 1)
            self.assertEqual(len(control.list_runs()), 1)
            self.assertEqual(runner.list_dispatches()[0]['status'], 'completed')

    def test_due_runner_recovery_failure_never_releases_new_owner_lease(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            runner = LocalScheduleRunner(root, storage='sqlite')
            successor = RecurringScheduleDispatcher(root, owner_id='successor', lease_seconds=30)
            def takeover_then_fail(_dispatcher, now_epoch, *, after_acquire):
                self.assertTrue(after_acquire)
                self.assertTrue(successor.try_acquire(now_epoch=now_epoch + 61))
                raise OSError('synthetic recovery failure after takeover')
            with patch.object(RecurringScheduleDispatcher, 'recover_stale_claims',
                              autospec=True, side_effect=takeover_then_fail):
                with self.assertRaisesRegex(OSError, 'synthetic recovery failure after takeover'):
                    runner.run_due('2026-08-11T00:00:00Z', lease_now_epoch=1000)
            self.assertTrue(successor.has_lease(now_epoch=1062))
            competitor = RecurringScheduleDispatcher(root, owner_id='competitor')
            self.assertFalse(competitor.try_acquire(now_epoch=1062))

    def test_ascii_prefix_at_trigger_key_byte_limit_dispatches_successfully(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir, storage='sqlite')
            control.publish_workflow(_workflow())
            definition = _recurring_definition()
            definition['trigger']['idempotency_key_prefix'] = 'a' * 102
            store = RecurringScheduleStore(state_dir)
            store.add(definition)
            dispatcher = RecurringScheduleDispatcher(state_dir, owner_id='boundary-owner')
            self.assertTrue(dispatcher.try_acquire(now_epoch=1000))
            result = dispatcher.dispatch_due('2026-08-11T00:00:00Z', now_epoch=1001)
            records = store.list_dispatches()
        self.assertEqual(result['count'], 1)
        self.assertEqual(result['failures'], 0)
        self.assertEqual(records[0]['status'], 'completed')
        self.assertEqual(len(result['runs'][0]['idempotency_key'].encode('utf-8')), 128)

    def test_add_with_result_replays_identical_definition_without_resetting_state(self):
        with TemporaryDirectory() as tmp:
            store = RecurringScheduleStore(Path(tmp))
            first, created = store.add_with_result(_recurring_definition())
            repeated, replayed = store.add_with_result(_recurring_definition())
            store.set_enabled_with_result("schedule_hourly_report", False)

            with self.assertRaisesRegex(ValueError, "already exists"):
                store.add_with_result(_recurring_definition())

        self.assertTrue(created)
        self.assertFalse(replayed)
        self.assertEqual(first, repeated)

    def test_update_with_result_preserves_progress_and_requires_next_run_precondition(self):
        with TemporaryDirectory() as tmp:
            store = RecurringScheduleStore(Path(tmp))
            store.add(_recurring_definition())
            dispatcher = RecurringScheduleDispatcher(Path(tmp), owner_id="owner-a", lease_seconds=30)
            self.assertTrue(dispatcher.try_acquire(now_epoch=1000))
            dispatcher.claim_due("2026-08-11T00:00:00Z", now_epoch=1001)
            current = store.get("schedule_hourly_report")
            changed_definition = _recurring_definition(
                extra_schedule={
                    "enabled": True,
                    "workflow_id": "workflow_recurring_v2",
                    "version": "2.0.0",
                    "interval_seconds": 120,
                },
                input_value={"report": "updated"},
            )

            updated, changed = store.update_with_result(
                "schedule_hourly_report",
                changed_definition,
                expected_next_run_at=current["schedule"]["next_run_at"],
            )
            repeated, repeated_changed = store.update_with_result(
                "schedule_hourly_report",
                changed_definition,
                expected_next_run_at=updated["schedule"]["next_run_at"],
            )

            with self.assertRaisesRegex(ValueError, "precondition failed"):
                store.update_with_result(
                    "schedule_hourly_report",
                    _recurring_definition(extra_schedule={"enabled": False}),
                    expected_next_run_at="2026-08-11T00:00:00+00:00",
                )

        self.assertTrue(changed)
        self.assertFalse(repeated_changed)
        self.assertEqual(updated, repeated)
        self.assertEqual(updated["schedule"]["workflow_id"], "workflow_recurring_v2")
        self.assertEqual(updated["schedule"]["version"], "2.0.0")
        self.assertEqual(updated["schedule"]["interval_seconds"], 120)
        self.assertEqual(updated["schedule"]["next_run_at"], "2026-08-11T00:01:00+00:00")
        self.assertEqual(updated["schedule"]["last_scheduled_for"], "2026-08-11T00:00:00+00:00")

    def test_update_with_result_rejects_path_definition_id_mismatch_and_missing_schedule(self):
        with TemporaryDirectory() as tmp:
            store = RecurringScheduleStore(Path(tmp))
            store.add(_recurring_definition())
            with self.assertRaisesRegex(ValueError, "does not match"):
                store.update_with_result(
                    "schedule_other",
                    _recurring_definition(extra_schedule={"enabled": True}),
                    expected_next_run_at="2026-08-11T00:00:00+00:00",
                )

    def test_patch_with_result_preserves_trigger_and_progress_and_rejects_unsafe_fields(self):
        with TemporaryDirectory() as tmp:
            store = RecurringScheduleStore(Path(tmp))
            store.add(_recurring_definition(input_value={"private": "trigger-secret"}))
            dispatcher = RecurringScheduleDispatcher(Path(tmp), owner_id="patch-owner")
            self.assertTrue(dispatcher.try_acquire(now_epoch=1000))
            dispatcher.claim_due("2026-08-11T00:00:00Z", now_epoch=1001)
            current = store.get("schedule_hourly_report")
            patched, changed = store.patch_with_result(
                "schedule_hourly_report",
                {"workflow_id": "workflow_recurring_v2", "version": "2.0.0", "interval_seconds": 120},
                expected_next_run_at=current["schedule"]["next_run_at"],
            )
            disabled, disabled_changed = store.patch_with_result(
                "schedule_hourly_report",
                {"enabled": False},
                expected_next_run_at=patched["schedule"]["next_run_at"],
            )
            repeated, repeated_changed = store.patch_with_result(
                "schedule_hourly_report",
                {"workflow_id": "workflow_recurring_v2", "version": "2.0.0", "interval_seconds": 120},
                expected_next_run_at=disabled["schedule"]["next_run_at"],
            )
            with self.assertRaisesRegex(ValueError, "unknown fields"):
                store.patch_with_result(
                    "schedule_hourly_report",
                    {"trigger": {"input": {"leak": "no"}}},
                    expected_next_run_at=disabled["schedule"]["next_run_at"],
                )
            with self.assertRaisesRegex(ValueError, "precondition failed"):
                store.patch_with_result(
                    "schedule_hourly_report",
                    {"enabled": False},
                    expected_next_run_at="2026-08-11T00:00:00Z",
                )

        self.assertTrue(changed)
        self.assertTrue(disabled_changed)
        self.assertFalse(repeated_changed)
        self.assertEqual(repeated, disabled)
        self.assertEqual(disabled["schedule"]["status"], "disabled")
        self.assertFalse(disabled["schedule"]["enabled"])
        self.assertEqual(disabled["schedule"]["next_run_at"], "2026-08-11T00:01:00+00:00")
        self.assertEqual(disabled["schedule"]["last_scheduled_for"], "2026-08-11T00:00:00+00:00")
        self.assertEqual(disabled["trigger"]["input"], {"private": "trigger-secret"})

    def test_delete_with_result_requires_disabled_cas_preserves_history_and_tombstones_id(self):
        with TemporaryDirectory() as tmp:
            store = RecurringScheduleStore(Path(tmp))
            store.add(_recurring_definition())
            with self.assertRaisesRegex(ValueError, "must be disabled"):
                store.delete_with_result(
                    "schedule_hourly_report",
                    expected_next_run_at="2026-08-11T00:00:00+00:00",
                )
            store.set_enabled_with_result("schedule_hourly_report", False)
            with store._connection() as connection:
                connection.execute(
                    "insert into schedule_dispatches (dispatch_id, schedule_id, scheduled_for, status, owner_id, claim_expires_at, record_json) values (?, ?, ?, ?, ?, ?, ?)",
                    (
                        "dispatch_history",
                        "schedule_hourly_report",
                        "2026-08-11T00:00:00+00:00",
                        "completed",
                        "owner",
                        0.0,
                        "{}",
                    ),
                )
            self.assertTrue(
                store.delete_with_result(
                    "schedule_hourly_report",
                    expected_next_run_at="2026-08-11T00:00:00+00:00",
                )
            )
            self.assertFalse(
                store.delete_with_result(
                    "schedule_hourly_report",
                    expected_next_run_at="2026-08-11T00:00:00+00:00",
                )
            )
            with self.assertRaisesRegex(ValueError, "not found"):
                store.get("schedule_hourly_report")
            with store._connection() as connection:
                self.assertIsNotNone(
                    connection.execute(
                        "select 1 from schedule_dispatches where dispatch_id = ?",
                        ("dispatch_history",),
                    ).fetchone()
                )
            with self.assertRaisesRegex(ValueError, "retired"):
                store.add(_recurring_definition())

    def test_delete_with_result_rejects_stale_token_and_active_claim(self):
        with TemporaryDirectory() as tmp:
            store = RecurringScheduleStore(Path(tmp))
            store.add(_recurring_definition())
            store.set_enabled_with_result("schedule_hourly_report", False)
            with self.assertRaisesRegex(ValueError, "precondition failed"):
                store.delete_with_result(
                    "schedule_hourly_report",
                    expected_next_run_at="2026-08-11T00:01:00+00:00",
                )
            store.set_enabled_with_result("schedule_hourly_report", True)
            dispatcher = RecurringScheduleDispatcher(Path(tmp), owner_id="owner-delete", lease_seconds=30)
            self.assertTrue(dispatcher.try_acquire(now_epoch=1000))
            dispatcher.claim_due("2026-08-11T00:00:00Z", now_epoch=1001)
            store.set_enabled_with_result("schedule_hourly_report", False)
            current = store.get("schedule_hourly_report")
            with self.assertRaisesRegex(ValueError, "active dispatch"):
                store.delete_with_result(
                    "schedule_hourly_report",
                    expected_next_run_at=current["schedule"]["next_run_at"],
                )
            with self.assertRaisesRegex(ValueError, "not found"):
                store.update_with_result(
                    "schedule_missing",
                    _recurring_definition(
                        extra_schedule={"id": "schedule_missing", "enabled": True}
                    ),
                    expected_next_run_at="2026-08-11T00:00:00+00:00",
                )

    def test_set_enabled_with_result_is_idempotent_and_serialized(self):
        with TemporaryDirectory() as tmp:
            store = RecurringScheduleStore(Path(tmp))
            store.add(_recurring_definition())

            disabled, changed = store.set_enabled_with_result(
                "schedule_hourly_report", False
            )
            with store._connection() as connection:
                first_updated_at = connection.execute(
                    "select updated_at from recurring_schedules where schedule_id = ?",
                    ("schedule_hourly_report",),
                ).fetchone()[0]
            repeated, repeated_changed = store.set_enabled_with_result(
                "schedule_hourly_report", False
            )
            with store._connection() as connection:
                second_updated_at = connection.execute(
                    "select updated_at from recurring_schedules where schedule_id = ?",
                    ("schedule_hourly_report",),
                ).fetchone()[0]

        self.assertFalse(disabled["schedule"]["enabled"])
        self.assertEqual(disabled["schedule"]["status"], "disabled")
        self.assertTrue(changed)
        self.assertFalse(repeated_changed)
        self.assertEqual(repeated, disabled)
        self.assertEqual(second_updated_at, first_updated_at)

    def test_set_enabled_with_result_can_reject_stale_cas_and_accept_current_token(self):
        with TemporaryDirectory() as tmp:
            store = RecurringScheduleStore(Path(tmp))
            store.add(_recurring_definition())
            with self.assertRaisesRegex(ValueError, "precondition failed"):
                store.set_enabled_with_result(
                    "schedule_hourly_report",
                    False,
                    expected_next_run_at="2026-08-11T00:01:00Z",
                )

            disabled, changed = store.set_enabled_with_result(
                "schedule_hourly_report",
                False,
                expected_next_run_at="2026-08-11T00:00:00Z",
            )
            repeated, repeated_changed = store.set_enabled_with_result(
                "schedule_hourly_report",
                False,
                expected_next_run_at=disabled["schedule"]["next_run_at"],
            )

        self.assertTrue(changed)
        self.assertFalse(repeated_changed)
        self.assertEqual(repeated, disabled)

    def test_existing_schedule_cli_boundary_accepts_recurring_only_with_sqlite(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            LocalControlPlane(state_dir, storage="sqlite").publish_workflow(_workflow())
            runner = LocalScheduleRunner(state_dir, storage="sqlite")

            added = runner.add_schedule(_recurring_definition())
            result = runner.run_due("2026-08-11T00:00:00Z")
            listed = runner.list_schedules()
            dispatches = runner.list_dispatches()

            historical = LocalScheduleRunner(state_dir / "json", storage="json")
            self.assertEqual(historical.add_schedule(_recurring_definition()), added)

        self.assertEqual(added["schema_version"], RECURRING_SCHEDULE_SCHEMA_VERSION)
        self.assertEqual(result["count"], 1)
        self.assertEqual(listed[0]["schedule"]["next_run_at"], "2026-08-11T00:01:00+00:00")
        self.assertEqual(dispatches[0]["status"], "completed")

    def test_recurring_dispatch_budget_claims_only_requested_batch(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            LocalControlPlane(state_dir, storage="sqlite").publish_workflow(_workflow())
            runner = LocalScheduleRunner(state_dir, storage="sqlite")
            runner.add_schedule(_recurring_definition())
            runner.add_schedule(
                _recurring_definition(extra_schedule={"id": "schedule_second"})
            )

            result = runner.run_due("2026-08-11T00:00:00Z", max_items=1)
            remaining = runner.list_schedules()

        self.assertEqual(result["count"], 1)
        self.assertEqual(result["window"], {
            "max_items": 1,
            "processed": 1,
            "budget_exhausted": True,
        })
        self.assertEqual(
            [item["schedule"]["id"] for item in remaining if item["schedule"]["next_run_at"] == "2026-08-11T00:00:00+00:00"],
            ["schedule_second"],
        )

    def test_cli_due_run_honors_service_lease_before_any_sqlite_dispatch(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow())
            runner = LocalScheduleRunner(state_dir, storage="sqlite")
            runner.add_schedule(
                {
                    "schema_version": "skill2workflow-schedule-0.1.0",
                    "schedule": {
                        "id": "one_shot_guarded",
                        "workflow_id": "workflow_recurring",
                        "version": "1.0.0",
                        "run_at": "2026-08-11T00:00:00Z",
                    },
                    "trigger": {"input": {}},
                }
            )
            owner = RecurringScheduleDispatcher(state_dir, owner_id="service-owner", lease_seconds=30)
            self.assertTrue(owner.try_acquire(now_epoch=1000))

            with self.assertRaisesRegex(ValueError, "lease is held"):
                runner.run_due("2026-08-11T00:00:00Z", lease_now_epoch=1001)

            runs = control.list_runs()

        self.assertEqual(runs, [])

    def test_sqlite_store_persists_definitions_and_dispatches_across_restart(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            store = RecurringScheduleStore(state_dir)
            stored = store.add(_recurring_definition())
            reloaded = RecurringScheduleStore(state_dir)
            reloaded_schedule = reloaded.get("schedule_hourly_report")
            dispatches = reloaded.list_dispatches()

        self.assertEqual(stored, reloaded_schedule)
        self.assertEqual(dispatches, [])

    def test_edit_rejects_definition_borrowed_from_another_schedule_without_mutating_either(self):
        with TemporaryDirectory() as tmp:
            store = RecurringScheduleStore(Path(tmp))
            for key in ("first", "second"):
                store.add(_recurring_definition(extra_schedule={"id": key}))
            with closing(sqlite3.connect(store.db_path)) as db, db:
                db.execute("update recurring_schedules set definition_json=(select definition_json from "
                           "recurring_schedules where schedule_id='second') where schedule_id='first'")
                db.commit()
                before = list(db.iterdump())
                with self.assertRaisesRegex(ValueError, "identity"):
                    store.set_enabled("first", False)
                self.assertEqual(list(db.iterdump()), before)

    def test_sqlite_store_streams_bounded_schedule_inventory(self):
        with TemporaryDirectory() as tmp:
            store = RecurringScheduleStore(Path(tmp))
            store.add(_recurring_definition())
            store.add(_recurring_definition(extra_schedule={"id": "schedule_second"}))
            inventory = store.list_bounded(1)

        self.assertEqual(inventory["total"], 2)
        self.assertEqual(inventory["status_counts"], {"active": 2, "disabled": 0, "other": 0})
        self.assertEqual(len(inventory["items"]), 1)
        self.assertEqual(inventory["items"][0]["schedule"]["id"], "schedule_second")

    def test_bounded_definition_inventory_decodes_only_selected_private_inputs(self):
        from skill2workflow import schedules

        with TemporaryDirectory() as tmp:
            store = RecurringScheduleStore(Path(tmp))
            for name in ("a", "b", "c"):
                store.add(_recurring_definition(extra_schedule={"id": name, "enabled": name != "a"},
                                                input_value={"private": name}))
            with patch.object(schedules, "_load_recurring_definition", wraps=schedules._load_recurring_definition) as load:
                inventory = store.list_bounded(2)
            self.assertCountEqual([call.args[1] for call in load.call_args_list], ["b", "c"])
            self.assertEqual([item["trigger"]["input"] for item in inventory["items"]], [{"private": "b"}, {"private": "c"}])
            self.assertEqual(inventory["status_counts"], {"active": 2, "disabled": 1, "other": 0})
            self.assertEqual(inventory["total"], 3)

    def test_sqlite_compact_schedule_inventory_uses_summary_projection(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            store = RecurringScheduleStore(state_dir)
            store.add(_recurring_definition())
            with closing(sqlite3.connect(runtime_database(state_dir, "scheduler.sqlite3"))) as raw:
                with raw:
                    raw.execute(
                        "update recurring_schedules set definition_json = ? where schedule_id = ?",
                        ("not-json", "schedule_hourly_report"),
                    )

            inventory = store.list_compact_bounded(1)

        self.assertEqual(inventory["total"], 1)
        self.assertEqual(
            inventory["status_counts"],
            {"active": 1, "pending": 0, "completed": 0, "disabled": 0, "other": 0},
        )
        self.assertEqual(inventory["items"][0]["schedule_id"], "schedule_hourly_report")
        self.assertEqual(inventory["items"][0]["workflow_id"], "workflow_recurring")

    def test_sqlite_schedule_summary_projection_backfills_legacy_scheduler_state(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            store = RecurringScheduleStore(state_dir)
            store.add(_recurring_definition())
            with closing(sqlite3.connect(runtime_database(state_dir, "scheduler.sqlite3"))) as raw:
                with raw:
                    raw.execute("drop table recurring_schedule_summaries")

            reloaded = RecurringScheduleStore(state_dir)
            inventory = reloaded.list_compact_bounded(1)

        self.assertEqual(inventory["total"], 1)
        self.assertEqual(inventory["items"][0]["schedule_id"], "schedule_hourly_report")

    def test_sqlite_store_streams_bounded_dispatch_inventory_and_filters(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow())
            store = RecurringScheduleStore(state_dir)
            store.add(_recurring_definition())
            store.add(_recurring_definition(extra_schedule={"id": "schedule_second"}))
            dispatcher = RecurringScheduleDispatcher(state_dir, owner_id="owner-a", lease_seconds=30)
            self.assertTrue(dispatcher.try_acquire(now_epoch=1000))
            dispatcher.dispatch_due("2026-08-11T00:00:00Z", now_epoch=1001)
            inventory = store.list_dispatches_bounded(1)
            filtered = store.list_dispatches_bounded(
                1, schedule_id="schedule_hourly_report"
            )

        self.assertEqual(inventory["total"], 2)
        self.assertEqual(inventory["status_counts"]["completed"], 2)
        self.assertEqual(len(inventory["items"]), 1)
        self.assertEqual(filtered["total"], 1)
        self.assertEqual(
            filtered["items"][0]["schedule_id"], "schedule_hourly_report"
        )

    def test_dispatch_window_reads_its_aggregate_and_page_from_one_commit(self):
        from tests.support.sqlite import before_query

        with TemporaryDirectory() as tmp:
            store = RecurringScheduleStore(Path(tmp))
            with closing(sqlite3.connect(store.db_path)) as writer:
                def insert(dispatch_id):
                    writer.execute(
                        """insert into schedule_dispatches
                           (dispatch_id, schedule_id, scheduled_for, status, owner_id, claim_expires_at, record_json)
                           values(?, ?, '2026-01-01', 'claimed', 'owner', 0, ?)""",
                        (dispatch_id, dispatch_id, json.dumps({"dispatch_id": dispatch_id})),
                    )
                    writer.commit()

                insert("a")
                opening = before_query(store._connection, "select record_json,", lambda: insert("b"))
                with patch.object(store, "_connection", opening):
                    page = store.list_dispatches_page(1)
                self.assertEqual((page["total"], page["has_more"], page["items"]), (1, False, [{"dispatch_id": "a"}]))
                newest = store.list_dispatches_page(1)
                self.assertEqual(newest["status_counts"]["claimed"], 2)
                self.assertEqual(newest["items"], [{"dispatch_id": "b"}])
                self.assertEqual(newest["next_cursor"], {"scheduled_for": "2026-01-01", "dispatch_id": "b"})
                older = store.list_dispatches_page(1, before_scheduled_for="2026-01-01", before_dispatch_id="b")
                self.assertEqual(older["items"], page["items"])

    def test_local_dispatch_cli_projection_is_bounded_and_has_fixed_window(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow())
            runner = LocalScheduleRunner(state_dir, storage="sqlite")
            runner.add_schedule(_recurring_definition())
            dispatcher = RecurringScheduleDispatcher(state_dir, owner_id="owner-a", lease_seconds=30)
            self.assertTrue(dispatcher.try_acquire(now_epoch=1000))
            dispatcher.dispatch_due("2026-08-11T00:00:00Z", now_epoch=1001)
            inventory = runner.list_dispatches_bounded(1)

        self.assertEqual(
            inventory["schema_version"],
            "skill2workflow-local-schedule-dispatch-list-0.1.0",
        )
        self.assertEqual(inventory["summary"]["total"], 1)
        self.assertEqual(
            inventory["window"],
            {"max_items": 1, "total": 1, "returned": 1, "truncated": False},
        )
        self.assertEqual(inventory["dispatches"][0]["status"], "completed")
        self.assertNotIn("owner_id", inventory["dispatches"][0])
        self.assertNotIn("claim_expires_at", inventory["dispatches"][0])

        with self.assertRaisesRegex(ValueError, "schedule dispatch list limit"):
            runner.list_dispatches_bounded(0)

    def test_latest_policy_coalesces_missed_occurrences_into_one_durable_dispatch(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow())
            store = RecurringScheduleStore(state_dir)
            store.add(_recurring_definition())
            dispatcher = RecurringScheduleDispatcher(state_dir, owner_id="owner-a", lease_seconds=30)
            self.assertTrue(dispatcher.try_acquire(now_epoch=1000))

            result = dispatcher.dispatch_due("2026-08-11T00:03:10Z", now_epoch=1001)
            second = dispatcher.dispatch_due("2026-08-11T00:03:10Z", now_epoch=1002)
            persisted = RecurringScheduleStore(state_dir).get("schedule_hourly_report")
            records = RecurringScheduleStore(state_dir).list_dispatches()

        self.assertEqual(result["count"], 1)
        self.assertEqual(result["runs"][0]["scheduled_for"], "2026-08-11T00:03:00+00:00")
        self.assertEqual(result["runs"][0]["coalesced_occurrences"], 3)
        self.assertEqual(second["count"], 0)
        self.assertEqual(persisted["schedule"]["next_run_at"], "2026-08-11T00:04:00+00:00")
        self.assertEqual(records[0]["status"], "completed")
        self.assertEqual(records[0]["coalesced_occurrences"], 3)
        self.assertTrue(records[0]["run_id"].startswith("run_"))

    def test_skip_policy_records_missed_range_then_dispatches_next_occurrence(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow())
            store = RecurringScheduleStore(state_dir)
            store.add(_recurring_definition(missed_run_policy="skip"))
            dispatcher = RecurringScheduleDispatcher(state_dir, owner_id="owner-a", lease_seconds=30)
            self.assertTrue(dispatcher.try_acquire(now_epoch=1000))

            missed = dispatcher.dispatch_due("2026-08-11T00:03:10Z", now_epoch=1001)
            next_result = dispatcher.dispatch_due("2026-08-11T00:04:00Z", now_epoch=1002)
            records = RecurringScheduleStore(state_dir).list_dispatches()

        self.assertEqual(missed["count"], 0)
        self.assertEqual(missed["skipped"], 4)
        self.assertEqual(next_result["count"], 1)
        self.assertEqual([record["status"] for record in records], ["skipped", "completed"])
        self.assertEqual(records[0]["coalesced_occurrences"], 4)

    def test_global_sqlite_lease_allows_only_one_dispatch_owner_and_clean_takeover(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            first = RecurringScheduleDispatcher(state_dir, owner_id="owner-a", lease_seconds=30)
            second = RecurringScheduleDispatcher(state_dir, owner_id="owner-b", lease_seconds=30)

            self.assertTrue(first.try_acquire(now_epoch=1000))
            self.assertFalse(second.try_acquire(now_epoch=1001))
            self.assertTrue(first.renew(now_epoch=1010))
            first.release()
            self.assertTrue(second.try_acquire(now_epoch=1011))

    def test_disable_and_reenable_are_durable_and_recovery_policy_handles_elapsed_time(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            LocalControlPlane(state_dir, storage="sqlite").publish_workflow(_workflow())
            store = RecurringScheduleStore(state_dir)
            store.add(_recurring_definition())
            disabled = store.set_enabled("schedule_hourly_report", False)
            dispatcher = RecurringScheduleDispatcher(state_dir, owner_id="owner-a", lease_seconds=30)
            self.assertTrue(dispatcher.try_acquire(now_epoch=1000))
            while_disabled = dispatcher.dispatch_due("2026-08-11T00:03:10Z", now_epoch=1001)
            enabled = store.set_enabled("schedule_hourly_report", True)
            after_enable = dispatcher.dispatch_due("2026-08-11T00:03:10Z", now_epoch=1002)

        self.assertEqual(disabled["schedule"]["status"], "disabled")
        self.assertEqual(while_disabled["count"], 0)
        self.assertEqual(enabled["schedule"]["status"], "active")
        self.assertEqual(after_enable["count"], 1)
        self.assertEqual(after_enable["runs"][0]["coalesced_occurrences"], 3)

    def test_stale_claim_becomes_uncertain_and_is_not_automatically_retried(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            store = RecurringScheduleStore(state_dir)
            store.add(_recurring_definition())
            first = RecurringScheduleDispatcher(state_dir, owner_id="owner-a", lease_seconds=5)
            self.assertTrue(first.try_acquire(now_epoch=1000))
            claimed = first.claim_due("2026-08-11T00:00:00Z", now_epoch=1001)
            second = RecurringScheduleDispatcher(state_dir, owner_id="owner-b", lease_seconds=5)

            self.assertTrue(second.try_acquire(now_epoch=1007))
            recovered = second.recover_stale_claims(now_epoch=1007)
            rerun = second.dispatch_due("2026-08-11T00:00:00Z", now_epoch=1008)
            records = RecurringScheduleStore(state_dir).list_dispatches()

        self.assertEqual(len(claimed), 1)
        self.assertEqual(recovered, 1)
        self.assertEqual(rerun["count"], 0)
        self.assertEqual(records[0]["status"], "uncertain")

    def test_uncertain_dispatch_review_is_cas_idempotent_and_preserves_status(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            store = RecurringScheduleStore(state_dir)
            store.add(_recurring_definition())
            first = RecurringScheduleDispatcher(state_dir, owner_id="owner-a", lease_seconds=5)
            self.assertTrue(first.try_acquire(now_epoch=1000))
            first.claim_due("2026-08-11T00:00:00Z", now_epoch=1001)
            second = RecurringScheduleDispatcher(state_dir, owner_id="owner-b", lease_seconds=5)
            self.assertTrue(second.try_acquire(now_epoch=1007))
            self.assertEqual(second.recover_stale_claims(now_epoch=1007), 1)
            uncertain = RecurringScheduleStore(state_dir).list_dispatches()[0]

            reviewed, changed = store.review_uncertain_dispatch_with_result(
                uncertain["dispatch_id"],
                expected_completed_at=uncertain["completed_at"],
                outcome="effect_not_observed",
            )
            replayed, replay_changed = store.review_uncertain_dispatch_with_result(
                uncertain["dispatch_id"],
                expected_completed_at=uncertain["completed_at"],
                outcome="effect_not_observed",
            )
            persisted = RecurringScheduleStore(state_dir).get_dispatch_review(
                uncertain["dispatch_id"]
            )
            records = RecurringScheduleStore(state_dir).list_dispatches()

        self.assertTrue(changed)
        self.assertFalse(replay_changed)
        self.assertEqual(reviewed["outcome"], "effect_not_observed")
        self.assertEqual(replayed["reviewed_at"], reviewed["reviewed_at"])
        self.assertEqual(persisted["status"], "uncertain")
        self.assertEqual(persisted["changed"], False)
        self.assertEqual(records[0]["status"], "uncertain")
        self.assertEqual(records[0]["review"]["outcome"], "effect_not_observed")

    def test_uncertain_dispatch_review_rejects_stale_or_conflicting_conclusions(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            store = RecurringScheduleStore(state_dir)
            store.add(_recurring_definition())
            first = RecurringScheduleDispatcher(state_dir, owner_id="owner-a", lease_seconds=5)
            self.assertTrue(first.try_acquire(now_epoch=1000))
            first.claim_due("2026-08-11T00:00:00Z", now_epoch=1001)
            second = RecurringScheduleDispatcher(state_dir, owner_id="owner-b", lease_seconds=5)
            self.assertTrue(second.try_acquire(now_epoch=1007))
            second.recover_stale_claims(now_epoch=1007)
            uncertain = RecurringScheduleStore(state_dir).list_dispatches()[0]

            with self.assertRaisesRegex(ValueError, "precondition failed"):
                store.review_uncertain_dispatch_with_result(
                    uncertain["dispatch_id"],
                    expected_completed_at="2026-08-11T00:00:00+00:00",
                    outcome="no_conclusion",
                )
            store.review_uncertain_dispatch_with_result(
                uncertain["dispatch_id"],
                expected_completed_at=uncertain["completed_at"],
                outcome="effect_confirmed",
            )
            with self.assertRaisesRegex(ValueError, "already exists"):
                store.review_uncertain_dispatch_with_result(
                    uncertain["dispatch_id"],
                    expected_completed_at=uncertain["completed_at"],
                    outcome="effect_not_observed",
                )

    def test_late_owner_completion_cannot_replace_recovered_dispatch_evidence(self):
        with TemporaryDirectory() as tmp:
            store = RecurringScheduleStore(Path(tmp))
            store.add(_recurring_definition())
            first = RecurringScheduleDispatcher(Path(tmp), owner_id="first", lease_seconds=5)
            second = RecurringScheduleDispatcher(Path(tmp), owner_id="second", lease_seconds=5)
            self.assertTrue(first.try_acquire(now_epoch=1000))
            claim, = first.claim_due("2026-08-11T00:00:00Z", now_epoch=1001)
            legacy = {**claim, "run_id": "unconfirmed", "legacy_evidence": "retained"}
            del legacy["dispatch_id"]
            with store._writer() as db:
                db.execute("update schedule_dispatches set record_json = ? where dispatch_id = ?",
                           (json.dumps(legacy), claim["dispatch_id"]))
            self.assertTrue(second.try_acquire(now_epoch=1007))
            self.assertEqual(second.recover_stale_claims(now_epoch=1007), 1)
            recovered, = store.list_dispatches()
            self.assertEqual((recovered["status"], recovered["legacy_evidence"]), ("uncertain", "retained"))
            self.assertEqual(recovered["run_id"], "unconfirmed")
            self.assertNotIn("dispatch_id", recovered)
            first._finish_claim(claim, "completed", "late-run", "late-trigger")
            self.assertEqual(store.list_dispatches(), [recovered])

    def test_stale_claim_rows_stream_without_fetchall(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            store = RecurringScheduleStore(state_dir)
            store.add(_recurring_definition())
            first = RecurringScheduleDispatcher(state_dir, owner_id="owner-a", lease_seconds=5)
            self.assertTrue(first.try_acquire(now_epoch=1000))
            first.claim_due("2026-08-11T00:00:00Z", now_epoch=1001)

            with closing(sqlite3.connect(runtime_database(state_dir, "scheduler.sqlite3"))) as raw:
                connection = _NoStaleClaimFetchAllConnection(raw)
                with raw:
                    rows = list(_iter_stale_claim_rows(connection, 1007))

        self.assertEqual(len(rows), 1)

    def test_stale_claim_recovery_accepts_a_bounded_batch(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            store = RecurringScheduleStore(state_dir)
            store.add(_recurring_definition())
            store.add(_recurring_definition(extra_schedule={"id": "schedule_second"}))
            first = RecurringScheduleDispatcher(state_dir, owner_id="owner-a", lease_seconds=5)
            self.assertTrue(first.try_acquire(now_epoch=1000))
            claimed = first.claim_due("2026-08-11T00:00:00Z", now_epoch=1001)
            second = RecurringScheduleDispatcher(state_dir, owner_id="owner-b", lease_seconds=5)
            self.assertTrue(second.try_acquire(now_epoch=1007))

            first_batch = second.recover_stale_claims(now_epoch=1007, max_items=1)
            second_batch = second.recover_stale_claims(now_epoch=1007, max_items=1)
            records = RecurringScheduleStore(state_dir).list_dispatches()

        self.assertEqual(len(claimed), 2)
        self.assertEqual(first_batch, 1)
        self.assertEqual(second_batch, 1)
        self.assertEqual([record["status"] for record in records], ["uncertain", "uncertain"])


class _NoStaleClaimFetchAllCursor:
    def __init__(self, cursor):
        self._cursor = cursor

    def __iter__(self):
        return iter(self._cursor)

    def fetchall(self):
        raise AssertionError("stale claim rows must be streamed")

    def __getattr__(self, name):
        return getattr(self._cursor, name)


class _NoStaleClaimFetchAllConnection:
    def __init__(self, connection):
        self._connection = connection

    def execute(self, query, parameters=()):
        cursor = self._connection.execute(query, parameters)
        normalized = " ".join(str(query).lower().split())
        if "select dispatch_id, record_json from schedule_dispatches" in normalized:
            return _NoStaleClaimFetchAllCursor(cursor)
        return cursor


def _recurring_definition(
    interval_seconds=60,
    missed_run_policy="latest",
    extra_schedule=None,
    input_value=None,
):
    schedule = {
        "id": "schedule_hourly_report",
        "workflow_id": "workflow_recurring",
        "version": "1.0.0",
        "starts_at": "2026-08-11T00:00:00Z",
        "interval_seconds": interval_seconds,
        "missed_run_policy": missed_run_policy,
    }
    schedule.update(extra_schedule or {})
    return {
        "schema_version": "skill2workflow-schedule-0.2.0",
        "schedule": schedule,
        "trigger": {"input": input_value if input_value is not None else {"report": "hourly"}},
    }


def _workflow():
    return linear_workflow('workflow_recurring', 'Recurring', '1.0.0')
