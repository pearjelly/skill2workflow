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
