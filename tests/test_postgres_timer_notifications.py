"""PostgreSQL clock hints are committed, workspace-scoped wakeups."""
import os
import threading
from collections import Counter
from contextlib import ExitStack, closing
from dataclasses import replace
from functools import partial
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from skill2workflow.engine.postgres import _TimerWatch, _buffers_notifications
from tests.test_cron_replace_failover import _dispatcher
from tests.test_engine_checkpoints import chain
from tests.test_recurring_schedules import _recurring_definition


def clock_service(root, stack, lease):
    from skill2workflow.engine.worker_pool import WorkerPool
    from skill2workflow.service import RuntimeService
    from tests.test_service_schedule_jobs import service_config

    config = replace(service_config(root, "postgres", stack), http_allowed_origins=None)
    service = RuntimeService(config)
    service.scheduler.dispatcher.lease_seconds = lease
    stack.enter_context(patch("skill2workflow.api.app.WorkerPool", partial(WorkerPool, lease_seconds=lease)))
    return service


class TimerConfirmationTests(TestCase):
    def test_a_remote_expiry_cannot_extend_delivery_trust_past_the_local_bound(self):
        clock = _TimerWatch()
        with patch("time.time", return_value=1000), patch("time.monotonic", return_value=6):
            for expiry in ("nan", "inf", "oops", "999"):
                self.assertFalse(clock.confirm(expiry))
                self.assertFalse(clock.is_set())
            self.assertTrue(clock.confirm("9999999999"))
        with patch("time.time", return_value=0), patch("time.monotonic", return_value=16):
            self.assertFalse(clock.is_set())


@skipUnless(os.environ.get("HALFBEAK_TEST_POSTGRES_DSN"), "requires a disposable PostgreSQL database")
class PostgresTimerNoticeTests(TestCase):
    def test_old_writers_notify_only_for_committed_timer_index_changes(self):
        import psycopg

        with TemporaryDirectory() as tmp, _dispatcher(Path(tmp), uuid4().hex, cleanup=True) as owner:
            backend = owner.control_plane.backend
            owner.store.add(_recurring_definition())
            owner.control_plane.publish_workflow(chain([{"id": "t", "title": "Timer", "type": "timer", "delay_ms": 90000}]))
            owner.control_plane.run_published_workflow("flow", "1")
            events = Queue()

            with closing(backend.job_queue()) as queue, psycopg.connect(backend.pool.conninfo, autocommit=True) as peer:
                queue.watch(events.put)
                events.get(timeout=4)  # LISTEN has committed.

                def barrier():
                    token = uuid4().hex
                    peer.execute("select pg_notify(%s,%s)", (backend.namespace, token))
                    notices = []
                    while (event := events.get(timeout=4)) != token:
                        notices.append(event)
                    return notices

                barrier()  # Drain initial catch-up signals.

                def write(writer):
                    writer.execute(f"update {backend.namespace}.run_timers set due_at = due_at + 60")
                    writer.execute(f"update {backend.namespace}.recurring_schedule_summaries set enabled = 0")

                with psycopg.connect(backend.pool.conninfo) as writer:
                    write(writer)
                    self.assertEqual(barrier(), [])
                    writer.rollback()
                    self.assertEqual(barrier(), [])
                    write(writer)
                    writer.commit()
                    self.assertCountEqual(barrier(), ["timer", "recurring"])
                    writer.execute(f"update {backend.namespace}.recurring_schedule_summaries set enabled = enabled")
                    writer.execute(f"update {backend.namespace}.run_timers set due_at = due_at")
                    writer.commit()
                    self.assertEqual(barrier(), [])

    def test_timer_probes_follow_the_installed_drivers_delivery_guarantee(self):
        import psycopg
        self.check_idle_reads(buffered=_buffers_notifications(psycopg.__version__))

    def test_older_generator_keeps_probing_on_every_maintenance(self):
        import psycopg
        with patch.object(psycopg, "__version__", "3.2.3"):
            self.check_idle_reads(buffered=False)

    def check_idle_reads(self, *, buffered):
        import psycopg
        from skill2workflow.engine.worker_pool import WorkerPool
        from tests.support.runtime import asgi_client, poll_until

        with TemporaryDirectory() as directory, ExitStack() as stack:
            service = clock_service(Path(directory), stack, 3)
            for index in range(100):
                service.scheduler.dispatcher.store.add(_recurring_definition(extra_schedule={
                    "id": f"future_{index}", "starts_at": "2099-01-01T00:00:00Z",
                }))
            prefixes = {"schedule_lease": "update scheduler_leases set expires_at",
                        "job_recovery": "select job_id,run_id,operation,request_json from worker_jobs",
                        "recurring": "select next_run_at from recurring_schedule_summaries",
                        "workflow": "select min(due_at) from run_timers"}
            queries = Counter()
            confirmed = threading.Event()
            catch_up = {source: threading.Event() for source in ("recurring", "workflow")}
            notify = WorkerPool._notify
            execute = psycopg.Connection.execute

            def observe_hint(pool, payload):
                if payload == "resync" and pool.queue.timer_listening.is_set():
                    confirmed.set()
                notify(pool, payload)

            def observe(db, statement, *args, **kwargs):
                after_confirmation = confirmed.is_set()
                result = execute(db, statement, *args, **kwargs)
                query = " ".join(str(statement).lower().split())
                for key, prefix in prefixes.items():
                    if query.startswith(prefix):
                        queries[key] += 1
                        if after_confirmation and key in catch_up:
                            catch_up[key].set()
                return result

            stack.enter_context(patch.object(WorkerPool, "_notify", observe_hint))
            stack.enter_context(patch.object(psycopg.Connection, "execute", observe))
            stack.enter_context(asgi_client(service, ready=True))
            def cycles():
                return min(queries["schedule_lease"], queries["job_recovery"])
            if buffered:
                # The first confirmed lease triggers a legitimate reread of both indexes.
                for source, seen in catch_up.items():
                    self.assertTrue(seen.wait(5), f"{source} catch-up did not complete")
            target = cycles() + 1
            initial = poll_until(cycles, lambda n: n >= target, timeout=6)
            self.assertGreaterEqual(initial, target)
            before = queries.copy()
            self.assertGreaterEqual(poll_until(cycles, lambda n: n >= initial + 2, timeout=6), initial + 2)
            for source in ("recurring", "workflow"):
                if buffered:
                    self.assertEqual(queries[source], before[source])
                else:
                    self.assertGreater(queries[source], before[source])

    def test_disconnected_clock_watches_fall_back_to_lease_maintenance(self):
        self.check_reconnection(use_heartbeat=True)

    def test_listen_before_resync_finds_commits_missed_during_disconnect(self):
        self.check_reconnection(use_heartbeat=False)

    def check_reconnection(self, *, use_heartbeat):
        import psycopg
        from skill2workflow.schedules import RecurringScheduleStore
        from tests.support.runtime import asgi_client, poll_until
        from tests.test_recurring_schedules import _workflow

        with TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            # The long-lease case must succeed before either maintenance cycle.
            service = clock_service(root, stack, 3 if use_heartbeat else 90)
            control = service.control_plane
            control.publish_workflow(_workflow())
            control.publish_workflow(chain([{"id": "t", "title": "Timer", "type": "timer", "delay_ms": 50}]))
            client = stack.enter_context(asgi_client(service, ready=True))
            pool = client.app.state.workspaces["default"][1]

            connect = psycopg.connect
            offline, reconnect = threading.Event(), threading.Event()

            def hold_reconnect(*args, **kwargs):
                if threading.current_thread().name == "workflow-job-notifications":
                    offline.set()
                    if not reconnect.wait(12):
                        raise AssertionError("listener reconnect was not released")
                return connect(*args, **kwargs)

            with connect(control.backend.pool.conninfo, autocommit=True) as admin:
                def listener_pid():
                    return admin.execute(
                        "select pid from pg_stat_activity where datname=current_database() and state='idle' and query=%s",
                        (f'listen "{control.backend.namespace}"',),
                    ).fetchone()

                row = poll_until(listener_pid, timeout=5)
                self.assertIsNotNone(row)
                self.assertTrue(service.scheduler.dispatcher.renew())
                if _buffers_notifications(psycopg.__version__):
                    self.assertTrue(poll_until(pool.queue.timer_listening.is_set, timeout=5))
                # Only intercept the replacement connection once LISTEN has committed.
                stack.enter_context(patch.object(psycopg, "connect", hold_reconnect))
                try:
                    self.assertTrue(admin.execute("select pg_terminate_backend(%s)", row).fetchone()[0])
                    self.assertTrue(offline.wait(5))
                    self.assertFalse(pool.queue.timer_listening.is_set())
                    write_store = RecurringScheduleStore(root, storage=control.backend)
                    pending = control.run_published_workflow("flow", "1")
                    write_store.add(_recurring_definition(extra_schedule={"starts_at": "2000-01-01T00:00:00Z"},
                                                         interval_seconds=604800))
                    if not use_heartbeat:
                        reconnect.set()

                    def completed():
                        return (control.get_run(pending["run_id"])["status"],
                                [r["status"] for r in write_store.list_dispatches()])

                    expected = ("completed", ["completed"])
                    self.assertEqual(poll_until(completed, lambda result: result == expected, timeout=5), expected)
                    if use_heartbeat:
                        self.assertFalse(pool.queue.timer_listening.is_set())
                finally:
                    reconnect.set()

    def test_silent_listener_expires_while_the_writer_connection_keeps_committing(self):
        import psycopg
        from skill2workflow.schedules import RecurringScheduleStore
        from tests.support.runtime import asgi_client, poll_until
        from tests.test_recurring_schedules import _workflow

        if not _buffers_notifications(psycopg.__version__):
            self.skipTest("older generators already use unconditional maintenance probes")
        with TemporaryDirectory() as directory, ExitStack() as stack:
            service = clock_service(Path(directory), stack, 3)
            control = service.control_plane
            control.publish_workflow(_workflow())
            control.publish_workflow(chain([{"id": "t", "title": "Timer", "type": "timer", "delay_ms": 50}]))
            notifies = psycopg.Connection.notifies
            silent, lost = threading.Event(), threading.Event()

            def isolate(connection, **options):
                for notice in notifies(connection, **options):
                    if silent.is_set():
                        lost.set()
                    else:
                        yield notice

            stack.enter_context(patch.object(psycopg.Connection, "notifies", isolate))
            client = stack.enter_context(asgi_client(service, ready=True))
            pool = client.app.state.workspaces["default"][1]
            self.assertTrue(poll_until(pool.queue.timer_listening.is_set, timeout=5))
            silent.set()
            write_store = RecurringScheduleStore(Path(directory), storage=control.backend)
            run = control.run_published_workflow("flow", "1")
            write_store.add(_recurring_definition(extra_schedule={"starts_at": "2000-01-01T00:00:00Z"}, interval_seconds=604800))
            self.assertTrue(lost.wait(4))
            def completed():
                return (control.get_run(run["run_id"])["status"], [r["status"] for r in write_store.list_dispatches()])
            expected = ("completed", ["completed"])
            self.assertEqual(poll_until(completed, lambda state: state == expected, timeout=6), expected)
            self.assertFalse(pool.queue.timer_listening.is_set())
            silent.clear()
            self.assertTrue(poll_until(pool.queue.timer_listening.is_set, timeout=4))
