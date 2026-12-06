"""Exercise live scheduler time and generation under a real SQLite writer wait."""

import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow import schedules
from skill2workflow.schedules import LocalScheduleRunner, RecurringScheduleDispatcher, SchedulerLeaseError
from skill2workflow.service import ServiceScheduleLoop
from tests.test_recurring_schedules import _recurring_definition


class SchedulerTransactionClockTests(TestCase):
    def _wait_on_scheduler_writer(self, scheduler, operation, during_wait):
        store = scheduler.dispatcher.store
        original = store._connection
        entered = threading.Event()
        worker_id = None

        def run():
            nonlocal worker_id
            worker_id = threading.get_ident()
            return operation()

        @contextmanager
        def observed():
            with original() as connection:
                if threading.get_ident() == worker_id:
                    def trace(sql):
                        statement = sql.lower().strip()
                        if statement == "begin immediate" or statement.startswith("update scheduler_leases"):
                            entered.set()
                    connection.set_trace_callback(trace)
                yield connection

        with ThreadPoolExecutor(max_workers=1) as pool, patch.object(store, "_connection", side_effect=observed):
            with original() as connection:
                connection.execute("begin immediate")
                future = pool.submit(run)
                self.assertTrue(entered.wait(3), "scheduler did not reach the contended SQLite writer")
                during_wait(connection)
            return future.result(timeout=5)

    def test_takeover_renews_only_between_full_progressing_batches(self):
        from contextlib import ExitStack
        with TemporaryDirectory() as tmp, ExitStack() as stack:
            loop = ServiceScheduleLoop(Path(tmp))
            dispatcher = loop.dispatcher
            stack.callback(dispatcher.control_plane.close)
            stack.callback(dispatcher.store._connections.close)
            self.assertTrue(dispatcher.try_acquire())
            trace = []
            def batch(label, values):
                results = iter(values)
                def invoke(**options):
                    trace.append((label, options.get("after_run_id")))
                    return next(results)
                return invoke
            stack.enter_context(patch("skill2workflow.service.MAX_SERVICE_SCHEDULER_BATCH", 1))
            for owner, name, operation in (
                (dispatcher, "recover_stale_claims", batch("claims", [1, 0])),
                (dispatcher.control_plane, "recover_interrupted_runs_batch", batch("runs", [([], 1), ([], 0)])),
                (dispatcher.control_plane, "reconcile_interrupted_run_audits_batch", batch("audit", [(0, 1, "r"), (0, 1, "r")])),
                (dispatcher, "renew", batch("renew", [True] * 3)),
                (loop, "_sweep_workflow_deadlines", batch("deadline", [None])),
            ):
                stack.enter_context(patch.object(owner, name, side_effect=operation))
            loop._recover_after_acquire()
            self.assertEqual(trace, [(name, None) for name in ("claims", "renew", "claims", "runs", "renew", "runs")]
                             + [("audit", ""), ("renew", None), ("audit", "r"), ("deadline", None)])

    def test_heartbeat_cannot_renew_a_lease_that_expires_while_waiting(self):
        with TemporaryDirectory() as tmp:
            scheduler = ServiceScheduleLoop(Path(tmp))
            dispatcher = scheduler.dispatcher
            self.assertTrue(dispatcher.try_acquire(now_epoch=1000))
            scheduler._mark_recovery_complete()
            clock = [1009.0]
            with patch("skill2workflow.schedules.time.time", side_effect=lambda: clock[0]), patch.object(
                scheduler._heartbeat_stop, "wait", side_effect=lambda _: scheduler._heartbeat_stop.set(),
            ):
                self._wait_on_scheduler_writer(
                    scheduler, scheduler._heartbeat, lambda _: clock.__setitem__(0, 1010.0),
                )
            self.assertFalse(scheduler._recovery_complete.is_set())
            self.assertFalse(dispatcher.has_lease(now_epoch=1010))
            self.assertFalse(scheduler._last_error)

    def test_heartbeat_recovers_after_an_expired_view_retires_the_previous_generation(self):
        with TemporaryDirectory() as tmp:
            scheduler = ServiceScheduleLoop(Path(tmp))
            dispatcher = scheduler.dispatcher
            self.assertTrue(dispatcher.try_acquire(now_epoch=1000))
            scheduler._mark_recovery_complete()
            generation = scheduler._recovery_generation
            clock = [1009.0]
            before_commit, proceed = threading.Event(), threading.Event()
            original = dispatcher.store._connection

            def trace(sql):
                if sql.lower() == "commit":
                    before_commit.set()
                    proceed.wait(5)

            @contextmanager
            def observed():
                with original() as connection:
                    connection.set_trace_callback(trace)
                    yield connection

            with patch("skill2workflow.schedules.time.time", side_effect=lambda: clock[0]), patch.object(
                scheduler._heartbeat_stop, "wait", side_effect=lambda _: scheduler._heartbeat_stop.set(),
            ), patch.object(dispatcher.store, "_connection", side_effect=observed), ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(scheduler._heartbeat)
                try:
                    self.assertTrue(before_commit.wait(3))
                    clock[0] = 1010.0
                    self.assertFalse(scheduler._admit_scheduler_work(generation))
                finally:
                    proceed.set()
                future.result(timeout=5)
                self.assertFalse(scheduler._recovery_complete.is_set())
                self.assertTrue(dispatcher.has_current_lease())
                scheduler._heartbeat_stop.clear()
                scheduler._heartbeat()
                self.assertTrue(scheduler._recovery_complete.is_set())
                self.assertFalse(scheduler._admit_scheduler_work(generation))
                self.assertTrue(scheduler._admit_scheduler_work(generation + 1))

    def test_startup_acquires_when_foreign_lease_expires_during_writer_wait(self):
        with TemporaryDirectory() as tmp:
            scheduler = ServiceScheduleLoop(Path(tmp))
            foreign = RecurringScheduleDispatcher(Path(tmp), owner_id="foreign")
            self.assertTrue(foreign.try_acquire(now_epoch=1000))
            clock = [1009.0]
            with patch("skill2workflow.schedules.time.time", side_effect=lambda: clock[0]), patch.object(
                scheduler, "_start_worker",
            ):
                try:
                    self._wait_on_scheduler_writer(
                        scheduler, scheduler.start, lambda _: clock.__setitem__(0, 1011.0),
                    )
                    self.assertTrue(scheduler._recovery_complete.is_set())
                    self.assertTrue(scheduler.dispatcher.has_lease(now_epoch=1020.9))
                    self.assertFalse(scheduler.dispatcher.has_lease(now_epoch=1021.0))
                finally:
                    scheduler.stop()

    def test_delayed_batch_does_not_consume_occurrences_after_expiry_recovery_or_shutdown(self):
        for reason in ("expiry", "new_generation", "shutdown"):
            with self.subTest(reason=reason), TemporaryDirectory() as tmp:
                scheduler = ServiceScheduleLoop(Path(tmp))
                dispatcher = scheduler.dispatcher
                original = dispatcher.store.add(
                    _recurring_definition(extra_schedule={"starts_at": "2000-01-01T00:00:00Z"})
                )
                self.assertTrue(dispatcher.try_acquire(now_epoch=1000))
                scheduler._mark_recovery_complete()
                clock = [1009.0]

                def invalidate(connection, clock=clock, reason=reason, scheduler=scheduler):
                    if reason == "new_generation":
                        clock[0] = 1011.0
                        connection.execute("update scheduler_leases set expires_at = 1021")
                        scheduler._mark_recovery_complete()
                    elif reason == "shutdown":
                        scheduler.stop_dispatching()
                    else:
                        clock[0] = 1010.0

                with patch("skill2workflow.schedules.time.time", side_effect=lambda clock=clock: clock[0]), patch.object(
                    scheduler.dispatcher.store.changed, "wait", side_effect=lambda _, scheduler=scheduler: scheduler._dispatch_stop.set(),
                ), patch.object(dispatcher.control_plane, "trigger_workflow") as trigger:
                    self._wait_on_scheduler_writer(scheduler, scheduler._dispatch, invalidate)
                    trigger.assert_not_called()
                self.assertFalse(scheduler._last_error)
                self.assertEqual(dispatcher.store.list_dispatches(), [])
                self.assertEqual(dispatcher.store.get(original["schedule"]["id"]), original)

    def test_still_owned_batch_uses_fresh_claim_time_after_writer_wait(self):
        with TemporaryDirectory() as tmp:
            scheduler = ServiceScheduleLoop(Path(tmp))
            dispatcher = scheduler.dispatcher
            dispatcher.store.add(_recurring_definition())
            self.assertTrue(dispatcher.try_acquire(now_epoch=1000))
            clock = [1001.0]
            with patch("skill2workflow.schedules.time.time", side_effect=lambda: clock[0]):
                claim, = self._wait_on_scheduler_writer(
                    scheduler, lambda: dispatcher.claim_due("2026-08-11T00:00:00Z"),
                    lambda _: clock.__setitem__(0, 1009.0),
                )
            self.assertEqual(claim["claim_expires_at"], 1019.0)
            self.assertEqual(dispatcher.store.list_dispatches(), [claim])

    def test_expiry_mid_claim_rolls_back_ledger_binding_and_schedule(self):
        with TemporaryDirectory() as tmp:
            scheduler = ServiceScheduleLoop(Path(tmp))
            dispatcher = scheduler.dispatcher
            store = dispatcher.store
            saved = store.add(_recurring_definition())
            self.assertTrue(dispatcher.try_acquire(now_epoch=1000))
            clock = [1009.0]
            original = schedules._upsert_recurring_schedule_summary

            def expire_after_write(connection, definition):
                original(connection, definition)
                clock[0] = 1010.0

            with patch("skill2workflow.schedules.time.time", side_effect=lambda: clock[0]), patch.object(
                schedules, "_upsert_recurring_schedule_summary", side_effect=expire_after_write,
            ):
                with self.assertRaises(SchedulerLeaseError):
                    dispatcher.claim_due("2026-08-11T00:00:00Z")
            self.assertEqual(clock[0], 1010.0)
            self.assertEqual(store.list_dispatches(), [])
            self.assertEqual(store.get(saved["schedule"]["id"]), saved)
            with store._connection() as connection:
                self.assertEqual(connection.execute("select count(*) from dispatch_trigger_bindings").fetchone(), (0,))

    def test_stale_claim_recovery_does_not_write_after_lease_expires_in_queue(self):
        with TemporaryDirectory() as tmp:
            scheduler = ServiceScheduleLoop(Path(tmp))
            prior = RecurringScheduleDispatcher(Path(tmp), owner_id="prior")
            prior.store.add(_recurring_definition())
            self.assertTrue(prior.try_acquire(now_epoch=970))
            prior.claim_due("2026-08-11T00:00:00Z", now_epoch=971)
            self.assertTrue(scheduler.dispatcher.try_acquire(now_epoch=1000))
            clock = [1009.0]
            with patch("skill2workflow.schedules.time.time", side_effect=lambda: clock[0]):
                with self.assertRaises(SchedulerLeaseError):
                    self._wait_on_scheduler_writer(
                        scheduler, scheduler._recover_after_acquire,
                        lambda _: clock.__setitem__(0, 1010.0),
                    )
            self.assertEqual([record["status"] for record in prior.store.list_dispatches()], ["claimed"])

    def test_new_owner_recovers_claim_even_if_its_original_claim_expiry_is_later(self):
        for runner in ("service", "manual"):
            with self.subTest(runner=runner), TemporaryDirectory() as tmp:
                state_dir = Path(tmp)
                prior = RecurringScheduleDispatcher(state_dir, owner_id="prior")
                prior.store.add(_recurring_definition())
                self.assertTrue(prior.try_acquire(now_epoch=1000))
                cutoff = "2026-08-11T00:00:00Z"
                claim, = prior.claim_due(cutoff, now_epoch=1009)
                self.assertGreater(claim["claim_expires_at"], 1011)
                saved = prior.store.get(claim["schedule_id"])
                if runner == "service":
                    scheduler = ServiceScheduleLoop(state_dir)
                    with patch("skill2workflow.schedules.time.time", return_value=1011), patch.object(
                        scheduler, "_start_worker",
                    ), patch.object(scheduler.dispatcher.control_plane, "trigger_workflow") as trigger:
                        try:
                            scheduler.start()
                            self.assertTrue(scheduler._recovery_complete.is_set())
                            trigger.assert_not_called()
                        finally:
                            scheduler.stop()
                else:
                    manual = LocalScheduleRunner(state_dir, storage="sqlite")
                    self.assertEqual(manual.run_due(cutoff, lease_now_epoch=1011)["count"], 0)
                evidence, = prior.store.list_dispatches()
                self.assertEqual(evidence["dispatch_id"], claim["dispatch_id"])
                self.assertEqual(evidence["status"], "uncertain")
                self.assertEqual(prior.store.get(claim["schedule_id"]), saved)
