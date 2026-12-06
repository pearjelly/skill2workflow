import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow._sqlite_access import _needs_mode_isolation
from skill2workflow.compiler import compile_ir_to_workflow
from skill2workflow.executor import LocalExecutor
from skill2workflow.parser import parse_skill_text
from skill2workflow.storage import SqliteRunStore


class SQLiteRuntimeTests(TestCase):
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
