"""A running service arms both durable job sources on the same clock."""
import asyncio
import time
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.engine.worker_pool import WorkerPool
from skill2workflow.service import ServiceScheduleLoop
from skill2workflow.schedules import LocalScheduleStore
from tests.test_engine_checkpoints import chain
from tests.test_recurring_schedules import _recurring_definition, _workflow
from tests.test_schedules import _schedule_definition


@contextmanager
def pending_schedule():
    with TemporaryDirectory() as directory, ExitStack() as cleanup:
        scheduler = ServiceScheduleLoop(Path(directory), queued=True)
        dispatcher = scheduler.dispatcher
        cleanup.callback(dispatcher.control_plane.close)
        cleanup.callback(dispatcher.store._connections.close)
        due = int(time.time()) + 2
        dispatcher.store.add(_recurring_definition(extra_schedule={
            "starts_at": datetime.fromtimestamp(due, timezone.utc).isoformat(),
        }))
        try:
            yield scheduler, dispatcher, due
        finally:
            scheduler.stop()


class DispatchTimerTests(IsolatedAsyncioTestCase):
    async def test_worker_pump_cancellation_wins_a_simultaneous_wake(self):
        with TemporaryDirectory() as directory, closing(LocalControlPlane(Path(directory))) as control:
            pool = WorkerPool(control, workers=1)
            waiting = asyncio.Event()
            wait = pool._wake.wait

            async def observed_wait():
                waiting.set()
                return await wait()

            try:
                with patch.object(pool._wake, "wait", observed_wait):
                    await pool.start()
                    await asyncio.wait_for(waiting.wait(), 2)
                    pool._wake.set()
                    pool._pump.cancel()
                    finished, _ = await asyncio.wait([pool._pump], timeout=2)
                    self.assertIn(pool._pump, finished)
                    self.assertTrue(pool._pump.cancelled())
            finally:
                try:
                    await pool.close()
                except asyncio.CancelledError:
                    pass

    async def test_disarming_only_the_recurring_clock_leaves_the_workflow_timer_live(self):
        await self.check_clock("recurring")

    async def test_disarming_only_the_workflow_clock_leaves_the_recurring_timer_live(self):
        await self.check_clock("workflow")

    async def check_clock(self, held):
        with pending_schedule() as (scheduler, dispatcher, due):
            control = dispatcher.control_plane
            manual = LocalScheduleStore(control.state_dir)
            saved = manual.save(_schedule_definition(run_at="2000-01-01T00:00:00Z"))
            control.publish_workflow(_workflow())
            control.publish_workflow(chain([{"id": "delay", "title": "Delay", "type": "timer", "delay_ms": 650}]))
            pending = control.run_published_workflow("flow", "1")
            run_id = pending["run_id"]
            pool = WorkerPool(control, scheduler=scheduler, workers=2)
            scheduler.start()
            armed = {}
            arm = pool._arm_timer

            def hold(source, deadline, **options):
                if source == held and deadline is not None:
                    armed[source] = deadline
                    deadline = None
                arm(source, deadline, **options)

            def outcomes():
                run = control.get_run(run_id)
                dispatches = dispatcher.store.list_dispatches()
                return (sum(event["type"] == "timer_elapsed" for event in run["events"]),
                        sum(record["status"] == "completed" for record in dispatches))

            try:
                with patch.object(pool, "_arm_timer", hold):
                    await pool.start()
                    await asyncio.sleep(max(due, pending["execution"]["wait"]["due_at"]) - time.time() + 0.05)
                    expected = (1, 0) if held == "recurring" else (0, 1)
                    until = time.monotonic() + 2
                    while outcomes() == (0, 0) and time.monotonic() < until:
                        await asyncio.sleep(0.01)
                    self.assertEqual(outcomes(), expected)
                arm(held, armed[held])
                until = time.monotonic() + 2
                while outcomes() != (1, 1) and time.monotonic() < until:
                    await asyncio.sleep(0.01)
                self.assertEqual(outcomes(), (1, 1))
                self.assertEqual(manual.get_schedule(saved["schedule"]["id"]), saved)
            finally:
                await pool.close()

    async def test_a_stopped_worker_pump_hands_the_recurring_clock_back(self):
        # A failed ASGI consumer must leave the owning dispatcher able to enqueue
        # occurrences for the next worker, even with no new schedule writes.
        with pending_schedule() as (scheduler, dispatcher, due):
            pool = WorkerPool(dispatcher.control_plane, scheduler=scheduler, workers=1)
            scheduler.start()
            try:
                await pool.start()
                until = time.monotonic() + 1
                while (due, "recurring") not in pool._timers and time.monotonic() < until:
                    await asyncio.sleep(0.005)
                self.assertIn((due, "recurring"), pool._timers)
                pool._pump.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await pool._pump
                until = due + 1
                while not dispatcher.store.list_dispatches() and time.time() < until:
                    await asyncio.sleep(0.01)
                self.assertEqual([r["status"] for r in dispatcher.store.list_dispatches()], ["claimed"])
            finally:
                try:
                    await pool.close()
                except asyncio.CancelledError:
                    pass
