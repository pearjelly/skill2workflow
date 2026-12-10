"""Native clock delivery is an optimization over the durable SQLite lease and timer indexes."""
import asyncio
import os
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import patch

from skill2workflow._sqlite_access import SQLiteRuntimeConnections, _needs_mode_isolation
from skill2workflow.engine.worker_pool import WorkerPool
from skill2workflow.service import ServiceScheduleLoop
from tests.test_engine_checkpoints import chain
from tests.test_recurring_schedules import _recurring_definition, _workflow


async def eventually(f):
    for _ in range(600):
        if f():
            return
        await asyncio.sleep(.01)
    raise AssertionError("timer observation did not arrive")


def native_events():
    if sys.platform == "linux":
        from skill2workflow.persistence._inotify_timer import FileEvents
    else:
        from skill2workflow.persistence._fsevents import FileEvents
    return FileEvents


@skipUnless(sys.platform in ("darwin", "linux") and sqlite3.sqlite_version_info >= (3, 35) and not _needs_mode_isolation(),
            "requires native timer notification support and compatible SQLite WAL mode")
class SQLiteNativeTimerTests(IsolatedAsyncioTestCase):
    def setUp(self):
        if sys.platform == "linux":
            from skill2workflow.persistence._inotify_timer import _local_ext4
            fd = os.open(gettempdir(), os.O_DIRECTORY)
            try:
                if not _local_ext4(fd):
                    self.skipTest("requires a local ext4 workspace for Linux inotify")
            finally:
                os.close(fd)

    def test_direct_fork_registers_independently_while_the_parent_registry_is_locked(self):
        # Isolate fork from the test runner's worker threads and FSEvent queues.
        code = """import os, signal
from skill2workflow import _sqlite_access as pool
unregister = pool.observe_timer_writes((1, 2), object())
with pool._clock_registry_lock:
    child = os.fork()
    if child == 0:
        signal.alarm(2)
        clean = not pool._clock_subscribers
        remove = pool.observe_timer_writes((1, 2), object())
        remove()
        os._exit(0 if clean and not pool._clock_subscribers else 1)
    status = os.waitpid(child, 0)[1]
assert os.waitstatus_to_exitcode(status) == 0, status
assert len(pool._clock_subscribers) == 1
unregister()
"""
        subprocess.run([sys.executable, "-c", code], check=True, timeout=5)

    async def test_warm_clock_ignores_lease_writes_and_reconciles_committed_old_sql_after_exit(self):
        with TemporaryDirectory() as tmp:
            scheduler = ServiceScheduleLoop(Path(tmp), queued=True)
            dispatcher = scheduler.dispatcher
            dispatcher.lease_seconds = 3
            store = dispatcher.store
            self.addCleanup(dispatcher.control_plane.close)
            self.addCleanup(store._connections.close)
            for i in range(100):
                store.add(_recurring_definition(extra_schedule={"id": f"future_{i}", "starts_at": "2099-01-01T00:00:00Z"},
                                                input_value={"pad": "x" * 4096}))
            control = dispatcher.control_plane
            control.publish_workflow(chain([{"id": "delay", "title": "Timer", "type": "timer", "delay_ms": 86400000}]))
            run = control.run_published_workflow("flow", "1")
            quick = chain([{"id": "brief", "title": "Timer", "type": "timer", "delay_ms": 80}])
            quick["workflow"]["id"] = "quick"
            control.publish_workflow(quick)
            control.publish_workflow(_workflow())
            pool = WorkerPool(control, scheduler=scheduler, workers=1, lease_seconds=3)
            queries = Counter()
            def trace(sql):
                sql = " ".join(sql.lower().split())
                if sql.startswith("select next_run_at from recurring_schedule_summaries"):
                    queries["recurring"] += 1
                elif sql.startswith("select min(due_at) from run_timers"):
                    queries["workflow"] += 1
                elif sql.startswith("update scheduler_leases set expires_at="):
                    queries["renew"] += 1
                elif sql.startswith("select 1 from (select lease_until from worker_jobs"):
                    queries["recover"] += 1
                elif sql.startswith("select 1 from worker_jobs j"):
                    queries["claim"] += 1
            opened = SQLiteRuntimeConnections.connection
            @contextmanager
            def traced(pool):
                with opened(pool) as db:
                    db.set_trace_callback(trace)
                    yield db
            with patch.object(SQLiteRuntimeConnections, "connection", traced):
                scheduler.start()
                try:
                    await pool.start()
                    await eventually(lambda: pool._timer_listening and pool._timer_listening.is_set())
                    await eventually(lambda: queries["renew"] >= 3)
                    before = queries.copy()
                    await eventually(lambda: queries["renew"] >= before["renew"] + 2)
                    self.assertEqual((queries["recurring"], queries["workflow"]), (before["recurring"], before["workflow"]))
                    # Equal worker/scheduler periods do not provide enough delivery margin.
                    self.assertGreater(queries["claim"], before["claim"])
                    self.assertGreater(queries["recover"], before["recover"])
                    # Retain the historical lease shape, including positional inserts.
                    with store._writer() as db:
                        db.execute("insert into scheduler_leases values('legacy', 'peer', 0)")
                        from skill2workflow.persistence.json_exchange import _tables
                        self.assertNotIn("service_timer_clock", _tables(db))
                    async def lengthen_lease():
                        dispatcher.lease_seconds = 60
                        previous = queries["renew"]
                        await eventually(lambda: queries["renew"] > previous)
                        return queries["renew"]

                    # FSEvents delivers old writers directly. Linux reconciles them
                    # on renewal, then must handle current public writers before the next renewal.
                    renews = await lengthen_lease() if sys.platform == "darwin" else queries["renew"]
                    future = 1900000000
                    code = """import os, sqlite3, sys
db=sqlite3.connect(sys.argv[1])
db.execute('update run_timers set due_at=? where run_id=?',(int(sys.argv[4]),sys.argv[2]))
if sys.argv[3]=='commit': db.commit()
os._exit(0)"""
                    for action in ("rollback", "commit"):
                        proc = await asyncio.create_subprocess_exec(sys.executable, "-c", code,
                                                                    str(store.db_path), run["run_id"], action, str(future))
                        self.assertEqual(await proc.wait(), 0)
                        if action == "rollback":
                            self.assertEqual(control.get_run(run["run_id"])["status"], "waiting")
                            with store._connection() as db:
                                remaining = db.execute("select due_at from run_timers where run_id=?", (run["run_id"],)).fetchone()
                            self.assertNotEqual(remaining[0], future)
                    await eventually(lambda: (future, "workflow") in pool._timers)
                    if sys.platform == "linux":
                        self.assertGreater(queries["renew"], renews)
                        renews = await lengthen_lease()
                    # Independent and same-process public writers wake the owner within its current lease.
                    public = """from skill2workflow.control_plane import LocalControlPlane
import os,sys
from pathlib import Path
run=LocalControlPlane(Path(sys.argv[1]),storage='sqlite').run_published_workflow('quick','1')
print(run['run_id'],flush=True)
os._exit(0)"""
                    proc = await asyncio.create_subprocess_exec(sys.executable, "-c", public, tmp, stdout=asyncio.subprocess.PIPE)
                    child_run_id = (await proc.stdout.readline()).decode().strip()
                    self.assertEqual(await proc.wait(), 0)
                    await eventually(lambda: control.get_run(child_run_id)["status"] == "completed")
                    local_run = control.run_published_workflow("quick", "1")
                    await eventually(lambda: control.get_run(local_run["run_id"])["status"] == "completed")
                    from skill2workflow.schedules import RecurringScheduleStore
                    other = RecurringScheduleStore(Path(tmp))
                    self.addCleanup(other._connections.close)
                    other.add(_recurring_definition(interval_seconds=604800, extra_schedule={
                        "id": "same_process_due", "starts_at": "2000-01-01T00:00:00Z",
                    }))
                    await eventually(lambda: any(row["schedule_id"] == "same_process_due" and row["status"] == "completed"
                                                 for row in store.list_dispatches()))
                    self.assertEqual(queries["renew"], renews)
                finally:
                    await pool.close()
                    scheduler.stop()

    async def test_idle_owner_skips_command_queries_and_silent_old_writer_is_recovered_within_one_worker_period(self):
        from contextlib import ExitStack

        with ExitStack() as stack:
            root = Path(stack.enter_context(TemporaryDirectory()))
            scheduler = ServiceScheduleLoop(root, queued=True)
            owner = scheduler.dispatcher
            owner.lease_seconds = 2
            stack.callback(owner.control_plane.close)
            stack.callback(owner.store._connections.close)
            owner.control_plane.publish_workflow(_workflow())
            pool = WorkerPool(owner.control_plane, scheduler=scheduler, workers=1, lease_seconds=6)
            period = pool.lease_seconds / 3
            sql = []
            opened = pool.queue._connections.connection

            @contextmanager
            def trace_jobs():
                with opened() as db:
                    db.set_trace_callback(lambda query: sql.append(query) if "worker_jobs" in query.lower() else None)
                    yield db

            stack.enter_context(patch.object(pool.queue._connections, "connection", trace_jobs))
            # Model an old writer with no file hint. Lease renewal still samples the real database.
            events = native_events()
            stack.enter_context(patch.object(events, "__init__", return_value=None))
            stack.enter_context(patch.object(events, "close"))
            scheduler.start()
            try:
                await pool.start()
                clock = pool._sqlite_clock
                await eventually(clock.is_set)
                await asyncio.sleep(period)
                before = len(sql)
                await asyncio.sleep(2 * period)
                self.assertEqual(sql[before:], [])
                peer = stack.enter_context(closing(sqlite3.connect(owner.store.db_path)))
                def status(key):
                    return peer.execute("select status from worker_jobs where job_id=?", (key,)).fetchone()[0]

                # Neither an uncommitted insert nor rollback is work.
                def insert_running(key, expires):
                    peer.execute("""insert into worker_jobs(job_id,run_id,operation,status,request_json,fingerprint,lease_until)
                                    values(?,'old-run','signal','running','{}','',?)""", (key, expires))

                insert_running("rolled-back", 0)
                await asyncio.sleep(owner.lease_seconds / 3 + .1)
                with closing(sqlite3.connect(owner.store.db_path)) as reader:
                    self.assertIsNone(reader.execute("select 1 from worker_jobs where job_id='rolled-back'").fetchone())
                self.assertEqual(status("rolled-back"), "running")
                peer.rollback()
                self.assertIsNone(peer.execute("select 1 from worker_jobs where job_id='rolled-back'").fetchone())

                # An old live lease has no more writes between commit and expiry.
                expiry = time.time() + period * 1.5
                insert_running("old-owner", expiry)
                peer.commit()
                await eventually(lambda: pool._job_snapshot == (clock.revision, False))
                self.assertEqual(status("old-owner"), "running")
                await asyncio.wait_for(eventually(lambda: status("old-owner") == "uncertain"),
                                       expiry - time.time() + period + .1)

                await eventually(lambda: pool._job_snapshot == (clock.revision, True))
                previous = clock.sampled_at
                await eventually(lambda: clock.sampled_at > previous)
                # Isolate both event delivery and renewal confirmations. A separate
                # legacy writer commits and exits without any local wake.
                stack.enter_context(patch.object(clock, "observe", return_value=None))
                code = """import json, os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
trigger = {"workflow_id": "workflow_recurring", "version": "1.0.0", "input": {}}
for key, status, operation, data in [("lost-hint", "running", "signal", {}),
    ("old-claim", "leased", "trigger", {"trigger": trigger, "pinned_version": "1.0.0"})]:
    db.execute("insert into worker_jobs(job_id,run_id,operation,status,request_json,fingerprint,lease_until) "
               "values(?,?,?,?,?,'',0)", (key, "run_" + key.replace("-", "_"), operation, status, json.dumps(data)))
db.commit()
os._exit(0)"""
                child = await asyncio.create_subprocess_exec(sys.executable, "-c", code, str(owner.store.db_path))
                self.assertEqual(await child.wait(), 0)
                await asyncio.wait_for(eventually(lambda: status("lost-hint") == "uncertain"), period + .1)
                await eventually(lambda: status("old-claim") == "succeeded")
                self.assertEqual(owner.control_plane.get_run("run_old_claim")["status"], "completed")
            finally:
                await pool.close()
                scheduler.stop()

    async def test_silent_stream_catches_external_commit_on_lease_renewal_and_drop_restores_probes(self):
        with TemporaryDirectory() as tmp:
            FileEvents = native_events()
            from skill2workflow.persistence.sqlite_clock import SQLiteTimerWatch
            scheduler = ServiceScheduleLoop(Path(tmp), queued=True)
            dispatcher = scheduler.dispatcher
            dispatcher.lease_seconds = 3
            self.addCleanup(dispatcher.control_plane.close)
            self.addCleanup(dispatcher.store._connections.close)
            control = dispatcher.control_plane
            control.publish_workflow(chain([{"id": "delay", "title": "Short timer", "type": "timer", "delay_ms": 30}]))
            pool = WorkerPool(control, scheduler=scheduler, workers=1, lease_seconds=3)
            # Simulate a silently isolated native channel, with the database and lease still live.
            with patch.object(FileEvents, "__init__", return_value=None), patch.object(FileEvents, "close"):
                scheduler.start()
                try:
                    await pool.start()
                    clock = pool._timer_listening
                    self.assertIsInstance(clock, SQLiteTimerWatch)
                    await eventually(clock.is_set)
                    for dropped in (False, True):
                        if dropped:
                            clock.file_event(invalid=True)
                            self.assertFalse(clock.is_set())
                        public = """from pathlib import Path
from skill2workflow.control_plane import LocalControlPlane
import os,sys
run=LocalControlPlane(Path(sys.argv[1]),storage='sqlite').run_published_workflow('flow','1')
print(run['run_id'],flush=True)
os._exit(0)"""
                        proc = await asyncio.create_subprocess_exec(sys.executable, "-c", public, tmp, stdout=asyncio.subprocess.PIPE)
                        run_id = (await proc.stdout.readline()).decode().strip()
                        self.assertEqual(await proc.wait(), 0)
                        await eventually(lambda run_id=run_id: control.get_run(run_id)["status"] == "completed")
                        self.assertEqual(clock.is_set(), not dropped)
                finally:
                    await pool.close()
                    scheduler.stop()

    async def test_standby_trusts_only_its_recovered_generation(self):
        with TemporaryDirectory() as tmp:
            schedulers = [ServiceScheduleLoop(Path(tmp), queued=True) for _ in range(2)]
            pools = []
            try:
                for scheduler in schedulers:
                    dispatcher = scheduler.dispatcher
                    dispatcher.lease_seconds = 3
                    self.addCleanup(dispatcher.control_plane.close)
                    self.addCleanup(dispatcher.store._connections.close)
                    scheduler.start()
                    pool = WorkerPool(dispatcher.control_plane, scheduler=scheduler, workers=1, lease_seconds=3)
                    pools.append(pool)
                    await pool.start()
                first, second = (pool._timer_listening for pool in pools)
                await eventually(first.is_set)
                self.assertFalse(second.is_set())
                self.assertIsNotNone(first.job_observation(3)[0])
                self.assertIsNone(first.job_observation(.1)[0])  # Short worker cadence keeps fallback checks.
                self.assertIsNone(second.job_observation(3)[0])
                old_generation = second.generation
                await pools[0].close()
                schedulers[0].stop()
                await eventually(second.is_set)
                second.observe(True, old_generation, 0)
                self.assertTrue(second.is_set())
                self.assertGreater(second.generation, old_generation)
                self.assertIsNotNone(second.job_observation(3)[0])
            finally:
                for pool in pools:
                    await pool.close()
                for scheduler in schedulers:
                    scheduler.stop()

    @skipUnless(sys.platform == "darwin", "FSEvents observes unmodified writers before commit")
    async def test_busy_external_writer_reverts_to_indexed_maintenance_before_its_commit(self):
        with TemporaryDirectory() as tmp:
            scheduler = ServiceScheduleLoop(Path(tmp), queued=True)
            dispatcher = scheduler.dispatcher
            dispatcher.lease_seconds = 3
            self.addCleanup(dispatcher.control_plane.close)
            self.addCleanup(dispatcher.store._connections.close)
            pool = WorkerPool(dispatcher.control_plane, scheduler=scheduler, workers=1)
            scheduler.start()
            try:
                await pool.start()
                clock = pool._timer_listening
                await eventually(clock.is_set)
                with closing(sqlite3.connect(dispatcher.store.db_path)) as blocker:
                    blocker.execute("begin immediate")
                    clock.file_event()
                    await eventually(lambda: clock.stopped)
                    blocker.rollback()
                self.assertFalse(clock.is_set())
                await eventually(scheduler.is_ready)
            finally:
                await pool.close()
                scheduler.stop()

    async def test_replacement_file_cannot_extend_watcher_trust_on_the_previous_inode(self):
        from skill2workflow.persistence.sqlite_clock import SQLiteTimerWatch

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            scheduler = ServiceScheduleLoop(root / "state", queued=True)
            store = scheduler.dispatcher.store
            path = store.db_path
            self.addCleanup(scheduler.dispatcher.control_plane.close)
            self.addCleanup(store._connections.close)
            scheduler.dispatcher.control_plane.close()
            store._connections.close()
            replacement = root / "replacement.sqlite3"
            with closing(sqlite3.connect(path)) as old, closing(sqlite3.connect(replacement)) as new:
                old.backup(new)
            clock = SQLiteTimerWatch.attach(path, scheduler, lambda _: None)
            self.assertIsNotNone(clock)
            self.addCleanup(clock.close)
            os.replace(replacement, path)
            with store._writer() as db:
                self.assertEqual(clock.renew_lease(db, "update scheduler_leases set expires_at=0 where 0", ()),
                                 (False, None))
            self.assertTrue(clock.stopped)
            self.assertFalse(clock.is_set())

    async def test_unavailable_native_stream_keeps_the_existing_schema(self):
        FileEvents = native_events()
        from skill2workflow.persistence.sqlite_clock import SQLiteTimerWatch
        with TemporaryDirectory() as tmp:
            scheduler = ServiceScheduleLoop(Path(tmp), queued=True)
            store = scheduler.dispatcher.store
            self.addCleanup(scheduler.dispatcher.control_plane.close)
            self.addCleanup(store._connections.close)
            def catalog():
                with store._connection() as db:
                    return db.execute("select type,name,sql from main.sqlite_schema order by name").fetchall()
            original = catalog()
            with patch.object(FileEvents, "__init__", side_effect=OSError("unavailable")):
                self.assertIsNone(SQLiteTimerWatch.attach(store.db_path, scheduler, lambda _: None))
            self.assertEqual(catalog(), original)
            clock = SQLiteTimerWatch.attach(store.db_path, scheduler, lambda _: None)
            self.assertIsNotNone(clock)
            try:
                self.assertEqual(catalog(), original)
            finally:
                clock.close()
            self.assertEqual(catalog(), original)


@skipUnless(sys.platform == "linux", "requires Linux inotify")
class LinuxTimerNoticeTests(IsolatedAsyncioTestCase):
    async def test_unverified_mount_keeps_indexed_maintenance_without_creating_a_notice(self):
        from skill2workflow.persistence import _inotify_timer as notice
        from skill2workflow.persistence.sqlite_clock import SQLiteTimerWatch
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            scheduler = ServiceScheduleLoop(root, queued=True)
            store = scheduler.dispatcher.store
            self.addCleanup(scheduler.dispatcher.control_plane.close)
            self.addCleanup(store._connections.close)
            with patch.object(notice, "_local_ext4", return_value=False):
                self.assertIsNone(SQLiteTimerWatch.attach(store.db_path, scheduler, lambda _: None))
            self.assertFalse((root / notice._NAME).exists())

    async def test_missing_native_binding_leaves_indexed_maintenance_available(self):
        from skill2workflow.persistence import _inotify_timer as notice
        from skill2workflow.persistence.sqlite_clock import SQLiteTimerWatch

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            scheduler = ServiceScheduleLoop(root, queued=True)
            store = scheduler.dispatcher.store
            self.addCleanup(scheduler.dispatcher.control_plane.close)
            self.addCleanup(store._connections.close)
            for missing in (patch.dict(sys.modules, {"ctypes": None}),
                            patch("ctypes.CDLL", side_effect=OSError("no libc handle")),
                            patch("ctypes.CDLL", return_value=object())):
                with self.subTest(missing=missing), missing:
                    self.assertIsNone(SQLiteTimerWatch.attach(store.db_path, scheduler, lambda _: None))
                    self.assertFalse((root / notice._NAME).exists())

    async def test_two_watchers_observe_post_transaction_close_and_reject_replacement(self):
        from skill2workflow.persistence import _inotify_timer as notice
        from skill2workflow._sqlite_access import timer_written
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            fd = os.open(root, os.O_DIRECTORY)
            try:
                if not notice._local_ext4(fd):
                    self.skipTest("requires local ext4")
            finally:
                os.close(fd)
            seen = [[], []]
            for log in seen:
                watch = notice.FileEvents(root, log.append)
                self.addCleanup(watch.close)
            marker = root / notice._NAME
            self.assertEqual(marker.stat().st_mode & 0o777, 0o600)
            connections = SQLiteRuntimeConnections(root / "state.sqlite3")
            self.addCleanup(connections.close)
            with connections.connection() as db:
                db.execute("create table example(value)")
            with connections.connection() as db:
                db.execute("insert into example values (1)")
                timer_written(db)
                await asyncio.sleep(.05)
                self.assertEqual(seen, [[], []])
            await eventually(lambda: seen == [[False], [False]])
            marker.rename(root / "previous")
            await eventually(lambda: seen == [[False, True], [False, True]])
            marker.symlink_to(root / "previous")
            with self.assertRaises(OSError):
                notice.FileEvents(root, lambda _: None)
            marker.unlink()
            marker.write_bytes(b"existing private data")
            marker.chmod(0o600)
            with self.assertRaises(OSError):
                notice.FileEvents(root, lambda _: None)
            notice.pulse(root / "state.sqlite3")
            self.assertEqual(marker.read_bytes(), b"existing private data")
