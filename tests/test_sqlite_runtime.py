import json
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from skill2workflow._sqlite_access import _needs_mode_isolation
from skill2workflow.compiler import compile_ir_to_workflow
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.state_layout import SPLIT_STATE_LAYOUT_VERSION, write_state_layout_marker
from skill2workflow.executor import LocalExecutor
from skill2workflow.parser import parse_skill_text
from skill2workflow.storage import SqliteRunStore


class SQLiteRuntimeTests(TestCase):
    def test_unified_control_and_runs_share_idle_handles_but_isolate_borrowed_transactions(self):
        for mixed in ((True,) if _needs_mode_isolation() else (False, True)):
            with self.subTest(mixed=mixed), patch("skill2workflow._sqlite_access._needs_mode_isolation", return_value=mixed):
                with TemporaryDirectory() as directory:
                    control = LocalControlPlane(Path(directory))
                    runs = control.executor.store
                    self.assertIs(control.store._runtime, runs._runtime)
                    with runs._writer() as writer:
                        writer.execute("create table pending_publication(value)")
                        with control.store._connection() as independent:
                            self.assertIsNot(independent, writer)
                            self.assertIsNone(independent.execute("select 1 from sqlite_master where name='pending_publication'").fetchone())
                        with control.store.join_checkpoint(writer), control.store._connection() as joined:
                            self.assertIs(joined, writer)
                    with control.store._connection() as borrowed:
                        if not mixed:
                            self.assertIs(borrowed, writer)
                        control.close()
                        self.assertEqual(borrowed.execute("select count(*) from pending_publication").fetchone(), (0,))
                    with self.assertRaises(sqlite3.ProgrammingError):
                        borrowed.execute("select 1")

    def test_failed_unified_schema_install_rolls_back_both_domains(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            write_state_layout_marker(root)
            with closing(sqlite3.connect(root / "state.sqlite3")) as external:
                external.execute("create table audit_events(legacy_marker text)")
                external.execute("insert into audit_events values('keep')")
                external.commit()
                with self.assertRaises(sqlite3.OperationalError):
                    LocalControlPlane(root)
                self.assertEqual(external.execute("select name from sqlite_master").fetchall(), [("audit_events",)])
                self.assertEqual(external.execute("select * from audit_events").fetchall(), [("keep",)])

    def test_split_control_and_runs_keep_separate_files_and_connections(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            write_state_layout_marker(root, layout=SPLIT_STATE_LAYOUT_VERSION)
            with closing(LocalControlPlane(root)) as control:
                with control.store._connection() as registry, control.executor.store._connection() as runs:
                    for connection, own, other in ((registry, "audit_events", "runs"), (runs, "runs", "audit_events")):
                        self.assertEqual(connection.execute("select name from sqlite_master where name in (?,?)", (own, other)).fetchall(), [(own,)])

    def test_run_writers_wait_before_sqlite_and_recheck_ownership_after_commit(self):
        with TemporaryDirectory() as directory, ThreadPoolExecutor(max_workers=1) as worker:
            store = SqliteRunStore(Path(directory))
            started, reached_sqlite = threading.Event(), threading.Event()
            open_connection = store._connection

            @contextmanager
            def observe_connection():
                with open_connection() as db:
                    db.set_trace_callback(lambda sql: reached_sqlite.set() if sql.lower() == "begin immediate" else None)
                    try:
                        yield db
                    finally:
                        db.set_trace_callback(None)

            def reject_obsolete_writer():
                with open_connection() as db:
                    self.assertEqual(db.execute("select owner from test_lease").fetchone(), ("new",))
                raise ValueError("ownership changed")

            def write():
                started.set()
                with store._writer(reject_obsolete_writer):
                    self.fail("an obsolete writer reached the transaction body")

            with store._writer() as holder:
                holder.execute("create table test_lease(owner)")
                holder.execute("insert into test_lease values ('new')")
                with patch.object(store, "_connection", observe_connection):
                    queued = worker.submit(write)
                    self.assertTrue(started.wait(2))
                    self.assertFalse(reached_sqlite.wait(.1), "queued sibling entered SQLite's busy handler")
            with self.assertRaisesRegex(ValueError, "ownership changed"):
                queued.result(timeout=2)
            with store._writer() as db:
                self.assertEqual(db.execute("select owner from test_lease").fetchone(), ("new",))

    def test_local_queue_and_external_writer_share_the_connection_busy_timeout(self):
        from skill2workflow._sqlite_access import _RuntimeConnection

        with TemporaryDirectory() as directory, ThreadPoolExecutor(max_workers=1) as worker:
            store = SqliteRunStore(Path(directory))
            opened, execute = store._connection, _RuntimeConnection.execute
            opening_contender, timeouts = threading.Event(), []
            main = threading.get_ident()
            with closing(sqlite3.connect(store.db_path)) as external:
                @contextmanager
                def handoff():
                    with opened() as db:
                        if threading.get_ident() != main:
                            db.execute("pragma busy_timeout=1000")
                            opening_contender.set()
                        try:
                            yield db
                        finally:
                            if threading.get_ident() != main:
                                self.assertEqual(db.execute("pragma busy_timeout").fetchone(), (1000,))
                    if threading.get_ident() == main:
                        external.execute("begin immediate")

                def observe_begin(db, sql, *args):
                    if sql.lower() == "begin immediate" and threading.get_ident() != main:
                        timeouts.append(execute(db, "pragma busy_timeout").fetchone()[0])
                    return execute(db, sql, *args)

                def write():
                    with self.assertRaisesRegex(sqlite3.OperationalError, "database is locked"), store._writer():
                        self.fail("an external SQLite writer still owns the transaction")

                with patch.object(store, "_connection", handoff), patch.object(_RuntimeConnection, "execute", observe_begin):
                    with store._writer():
                        queued = worker.submit(write)
                        self.assertTrue(opening_contender.wait(2))
                        time.sleep(.15)
                    queued.result(timeout=3)
                self.assertEqual(len(timeouts), 1)
                self.assertLess(timeouts[0], 950, "the native busy handler restarted the local writer's wait budget")

    def test_runtime_reuses_committed_connections_per_thread_and_enforces_foreign_keys(self):
        if _needs_mode_isolation():
            self.skipTest("this SQLite build requires close-on-release mode isolation")
        with TemporaryDirectory() as directory:
            store = SqliteRunStore(Path(directory))

            def inspect():
                with store._connection() as db:
                    settings = tuple(db.execute("pragma " + name).fetchone()[0] for name in (
                        "journal_mode", "synchronous", "foreign_keys", "busy_timeout", "cache_size"
                    ))
                    return id(db), settings

            first, settings = inspect()
            self.assertEqual(settings, ("wal", 1, 1, 5000, -32000))
            self.assertEqual(inspect()[0], first)
            with ThreadPoolExecutor(max_workers=1) as workers:
                other, _ = workers.submit(inspect).result()
                self.assertNotEqual(other, first)
            with self.assertRaises(sqlite3.IntegrityError), store._connection() as db:
                db.execute("insert into run_events values ('absent', 1, 'e', '', '', '{}')")
            with store._connection() as db:
                self.assertFalse(db.in_transaction)
                with store._connection() as nested:
                    self.assertIsNot(db, nested)

    def test_cyclic_owner_and_connection_finalization_can_run_in_either_order(self):
        import gc
        import warnings
        import weakref
        from skill2workflow._sqlite_access import SQLiteRuntimeConnections, _RuntimeConnection

        def release_pool(path):
            # Allocate the real SQLite handle first to exercise DB-first cyclic
            # finalization deterministically, regardless of GC timing in other tests.
            db = sqlite3.connect(path, factory=_RuntimeConnection, check_same_thread=False)
            pool = SQLiteRuntimeConnections(path)
            with patch("skill2workflow._sqlite_access.sqlite3.connect", return_value=db), patch(
                    "skill2workflow._sqlite_access._needs_mode_isolation", return_value=False
            ), pool.connection() as opened:
                opened.execute("create table durable (value integer)")
                opened.execute("insert into durable values (7)")
            pool.cycle = pool
            return weakref.ref(db)

        with TemporaryDirectory() as directory:
            path = Path(directory) / "state.sqlite3"
            with warnings.catch_warnings(record=True) as captured:
                warnings.simplefilter("always", ResourceWarning)
                ref = release_pool(path)
                gc.collect()
            self.assertIsNone(ref())
            self.assertFalse(any("unclosed database" in str(warning.message) for warning in captured))
            self.assertFalse(path.with_name(path.name + "-wal").exists())
            from contextlib import closing
            with closing(sqlite3.connect(path)) as reopened:
                self.assertEqual(reopened.execute("select value from durable").fetchall(), [(7,)])

    def test_competing_wal_initializers_can_finish_without_retrying_other_io_errors(self):
        from skill2workflow._sqlite_access import SQLiteRuntimeConnections, _RuntimeConnection
        execute = _RuntimeConnection.execute
        for message in ("database is locked", "disk I/O error"):
            with self.subTest(message=message), TemporaryDirectory() as directory:
                attempts = []
                def racing_open(connection, query, *args, attempts=attempts, message=message):
                    if query.lower() == "pragma journal_mode=wal":
                        attempts.append(query)
                        if len(attempts) == 1:
                            raise sqlite3.OperationalError(message)
                    return execute(connection, query, *args)

                pool = SQLiteRuntimeConnections(Path(directory) / "state.sqlite3")
                with patch.object(_RuntimeConnection, "execute", racing_open), patch(
                    "skill2workflow._sqlite_access._needs_mode_isolation", return_value=False
                ):
                    if message == "database is locked":
                        with pool.connection() as db:
                            self.assertEqual(db.execute("pragma journal_mode").fetchone(), ("wal",))
                            self.assertEqual(db.execute("pragma busy_timeout").fetchone(), (5000,))
                        self.assertEqual(len(attempts), 2)
                    else:
                        with self.assertRaisesRegex(sqlite3.OperationalError, "disk I/O"), pool.connection():
                            pass
                        self.assertEqual(len(attempts), 1)
                pool.close()

    def test_timer_hint_faults_preserve_the_transaction_result_and_return_the_handle(self):
        from skill2workflow._sqlite_access import observe_timer_writes, timer_written
        from skill2workflow.schedules import RecurringScheduleStore

        def read_from_another_writer(store):
            with store._writer() as db:
                return db.execute("select count(*) from row_value").fetchone()[0]

        if _needs_mode_isolation():
            self.skipTest("the mode-isolated pool uses neither native timer side channel")
        cases = [(None, RuntimeError("hint"), False, False), (None, KeyboardInterrupt(), False, False),
                 (ValueError("write failed"), RuntimeError("hint"), False, False),
                 (ValueError("write failed"), KeyboardInterrupt(), True, False),
                 (ValueError("after commit"), RuntimeError("hint"), True, True)]
        for site in (("clock", "marker") if sys.platform == "linux" else ("clock",)):
            for write_error, hint_error, retire, commit_first in cases:
                with self.subTest(site=site, write=write_error, hint=hint_error, retire=retire), TemporaryDirectory() as tmp, ExitStack() as cleanup:
                    store = RecurringScheduleStore(Path(tmp))
                    pool = store._connections
                    cleanup.callback(pool.close)
                    with pool.connection() as db:
                        db.execute("create table row_value(x)")
                    handle = pool._threads.local.handle
                    busy_at_callback = []
                    def failed_hint(*args, busy_at_callback=busy_at_callback, handle=handle, hint_error=hint_error):
                        busy_at_callback.append(handle.in_use)
                        raise hint_error
                    if site == "clock":
                        clock = SimpleNamespace(scheduler=SimpleNamespace(_clock_hint=SimpleNamespace(set=failed_hint)))
                        cleanup.callback(observe_timer_writes(db.file_identity, clock))
                    else:
                        cleanup.enter_context(patch("skill2workflow.persistence._inotify_timer.pulse", failed_hint))
                    caught = None
                    try:
                        with store._writer() as borrowing:
                            borrowing.execute("insert into row_value values (1)")
                            timer_written(borrowing)
                            if commit_first:
                                borrowing.commit()
                                borrowing.execute("insert into row_value values (2)")
                            if retire:
                                pool.close()
                            if write_error:
                                raise write_error
                    except BaseException as error:
                        caught = error
                    expected = write_error or (hint_error if isinstance(hint_error, KeyboardInterrupt) else None)
                    self.assertIs(caught, expected)
                    self.assertEqual(busy_at_callback, [False])
                    if retire:
                        with self.assertRaises(sqlite3.ProgrammingError):
                            borrowing.execute("select 1")
                    with pool.connection() as reused:
                        if not retire:
                            self.assertIs(reused, borrowing)
                    with ThreadPoolExecutor(max_workers=1) as peer:
                        self.assertEqual(peer.submit(read_from_another_writer, store).result(timeout=2),
                                         int(write_error is None or commit_first))

    def test_close_releases_a_handle_retained_by_a_failed_commit_traceback(self):
        from skill2workflow._sqlite_access import SQLiteRuntimeConnections
        with TemporaryDirectory() as directory:
            pool = SQLiteRuntimeConnections(Path(directory) / "state.sqlite3")
            try:
                with pool.connection() as db:
                    db.execute("create table parent(id integer primary key)")
                    db.execute("create table child(pid references parent(id) deferrable initially deferred)")
                    db.execute("insert into child values (1)")
            except sqlite3.IntegrityError as exc:
                failure = exc
            else:
                self.fail("the deferred foreign key must fail at commit")

            self.assertIsNotNone(failure.__traceback__)
            pool.close()
            with self.assertRaises(sqlite3.ProgrammingError):
                db.execute("select 1")
            with pool.connection() as reopened:
                self.assertEqual(reopened.execute("select count(*) from child").fetchone(), (0,))
            pool.close()

    def test_pool_release_closes_idle_connections_on_other_live_threads(self):
        with TemporaryDirectory() as directory, ThreadPoolExecutor(max_workers=1) as worker:
            store = SqliteRunStore(Path(directory))
            def opened():
                with store._connection() as db:
                    return db
            remote = worker.submit(opened).result()
            with store._connection() as active:
                store._runtime.close()
                self.assertEqual(active.execute("select 1").fetchone(), (1,))
                with self.assertRaises(sqlite3.ProgrammingError):
                    remote.execute("select 1")
            with self.assertRaises(sqlite3.ProgrammingError):
                active.execute("select 1")
            self.assertEqual(worker.submit(opened).result().execute("select 1").fetchone(), (1,))

    def test_thread_exit_and_pool_shutdown_close_the_same_native_connection_once(self):
        from skill2workflow._sqlite_access import SQLiteRuntimeConnections, _RuntimeConnection

        with TemporaryDirectory() as directory:
            pool = SQLiteRuntimeConnections(Path(directory) / "state.sqlite3")
            entering, scanned, finish = threading.Event(), threading.Event(), threading.Event()
            connections, attempts = [], []
            close = _RuntimeConnection.close
            handles = pool._threads.handles
            clear = handles.clear

            def pause_native_close(db):
                if not connections or db is not connections[0]:
                    return close(db)
                attempts.append(threading.get_ident())
                if len(attempts) == 1:
                    entering.set()
                    if finish.wait(5):
                        close(db)

            def clear_after_claiming_idle_handles():
                clear()
                scanned.set()

            def open_on_worker():
                with pool.connection() as db:
                    db.execute("select 1").fetchone()
                    connections.append(db)

            with patch("skill2workflow._sqlite_access._needs_mode_isolation", return_value=False), patch.object(
                _RuntimeConnection, "close", pause_native_close
            ), patch.object(handles, "clear", clear_after_claiming_idle_handles), ThreadPoolExecutor(1) as closer:
                worker = threading.Thread(target=open_on_worker)
                worker.start()
                try:
                    self.assertTrue(entering.wait(3))
                    # A different pool may be finalized while this handle is paused.
                    unrelated = sqlite3.connect(Path(directory) / "unrelated.sqlite3", factory=_RuntimeConnection)
                    unrelated.close()
                    with self.assertRaises(sqlite3.ProgrammingError):
                        unrelated.execute("select 1")
                    shutdown = closer.submit(pool.close)
                    self.assertTrue(scanned.wait(3))
                finally:
                    finish.set()
                    worker.join(3)
                shutdown.result(timeout=3)
            self.assertFalse(worker.is_alive())
            self.assertEqual(len(attempts), 1, "thread exit and explicit shutdown both entered native close")
            with self.assertRaises(sqlite3.ProgrammingError):
                connections[0].execute("select 1")

    def test_checkpoints_only_insert_the_new_events_and_keep_repeated_saves_idempotent(self):
        with TemporaryDirectory() as directory:
            store = SqliteRunStore(Path(directory))
            state = {"run_id": "r", "status": "running", "events": [{"type": "first"}]}
            store.save(state)
            with store._connection() as db:
                db.execute("""create trigger immutable_history before delete on run_events
                              begin select raise(abort, 'history was rewritten'); end""")
            state["events"].append({"type": "next"})
            store.save(state)
            store.save(state)
            with store._connection() as db:
                rows = list(db.execute("select sequence, payload_json from run_events order by sequence"))
            self.assertEqual([(n, json.loads(event)) for n, event in rows], list(enumerate(state["events"], 1)))

    def test_descriptive_chain_persists_at_boundaries_with_all_events(self):
        with TemporaryDirectory() as directory:
            executor = LocalExecutor(Path(directory), storage="sqlite")
            steps = "\n".join(f"{i}. Draft note {i}" for i in range(1, 16))
            workflow = compile_ir_to_workflow(parse_skill_text("## Steps\n" + steps))
            with patch.object(executor.store, "save", wraps=executor.store.save) as saved:
                result = executor.run(workflow)
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result, executor.store.load(result["run_id"]))
            self.assertLessEqual(saved.call_count, 5)
            self.assertEqual(set(result["node_results"]), {n["id"] for n in workflow["nodes"] if n["type"] != "failure"})
