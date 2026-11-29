import sqlite3
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow import _sqlite_access as access
from skill2workflow.go_live import assess_go_live
from skill2workflow.service import RuntimeService, load_service_config
from skill2workflow.service_bootstrap import initialize_service_workspace
from tests.test_service import _approval_workflow


def _database(path):
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("create table counter (value integer not null)")
        connection.execute("insert into counter values (0)")


class SQLiteModeIsolationTests(TestCase):
    def test_only_the_verified_apple_source_enables_the_default_policy(self):
        detector = access._needs_mode_isolation.__wrapped__
        with patch.object(access.sys, "platform", "linux"), patch.object(access.sqlite3, "connect") as connect:
            self.assertFalse(detector())
            connect.assert_not_called()
        with patch.object(access.sys, "platform", "darwin"), patch.object(
            access.sqlite3, "sqlite_version_info", (3, 54, 0),
        ), patch.object(access.sqlite3, "connect") as connect:
            connection = connect.return_value
            fetchone = connection.execute.return_value.fetchone
            fetchone.return_value = ("different source",)
            self.assertFalse(detector())
            fetchone.return_value = (access._AFFECTED_SOURCE_ID,)
            self.assertTrue(detector())
            self.assertEqual([call.args for call in connect.call_args_list], [(":memory:",), (":memory:",)])
            self.assertEqual(connection.close.call_count, 2)

    def test_opposite_modes_wait_same_mode_and_other_databases_can_overlap(self):
        with TemporaryDirectory() as temporary, patch.object(access, "_needs_mode_isolation", return_value=True):
            database = Path(temporary) / "shared.sqlite3"
            other = database.with_name("other.sqlite3")
            _database(database)
            _database(other)
            gate = access._gate_for(database)
            writer_open, release_writer, later_reader_open = (threading.Event() for _ in range(3))

            def read(path, opened=None):
                with access.sqlite_connection(path, mode="ro") as connection:
                    if opened is not None:
                        opened.set()
                    return connection.execute("select value from counter").fetchone()[0]

            def write():
                with access.sqlite_connection(database, mode="rw") as connection:
                    writer_open.set()
                    if not release_writer.wait(5):
                        raise RuntimeError("test writer was not released")
                    connection.execute("update counter set value=1")

            def wait_for_queue(size):
                with gate._condition:
                    self.assertTrue(gate._condition.wait_for(lambda: len(gate._pending) == size, 2))

            with ThreadPoolExecutor(max_workers=3) as workers:
                try:
                    with access.sqlite_connection(database, mode="ro"):
                        self.assertEqual(workers.submit(read, database).result(2), 0)
                        writer = workers.submit(write)
                        wait_for_queue(1)
                        late_reader = workers.submit(read, database, later_reader_open)
                        wait_for_queue(2)
                        self.assertFalse(writer_open.is_set())
                        self.assertFalse(later_reader_open.is_set())
                        with access.sqlite_connection(other) as unrelated:
                            unrelated.execute("update counter set value=7")
                    self.assertTrue(writer_open.wait(2))
                    self.assertFalse(later_reader_open.is_set())
                    release_writer.set()
                    writer.result(2)
                    self.assertEqual(late_reader.result(2), 1)
                finally:
                    release_writer.set()

    def test_nested_mode_and_failed_open_preserve_admission_and_read_only(self):
        with TemporaryDirectory() as temporary, patch.object(access, "_needs_mode_isolation", return_value=True):
            database = Path(temporary) / "state.sqlite3"
            missing = database.with_name("missing.sqlite3")
            _database(database)
            with access.sqlite_connection(database, mode="ro"):
                with access.sqlite_connection(database, mode="ro") as read:
                    self.assertEqual(read.execute("select value from counter").fetchone(), (0,))
                    with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
                        read.execute("update counter set value=1")
                with self.assertRaisesRegex(sqlite3.OperationalError, "nested SQLite connection mode"):
                    with access.sqlite_connection(database, mode="rw"):
                        self.fail("conflicting nested mode entered")
                with ThreadPoolExecutor(max_workers=1) as worker:
                    def time_out():
                        with access.sqlite_connection(database, mode="rw", timeout=0):
                            self.fail("conflicting mode entered")
                    with self.assertRaisesRegex(sqlite3.OperationalError, "mode wait timed out"):
                        worker.submit(time_out).result(2)
            with self.assertRaisesRegex(RuntimeError, "roll back"):
                with access.sqlite_connection(database, mode="rw") as write:
                    write.execute("update counter set value=2")
                    raise RuntimeError("roll back")
            with access.sqlite_connection(database, mode="ro") as read:
                self.assertEqual(read.execute("select value from counter").fetchone(), (0,))
            for mode in ("ro", "rw"):
                with self.assertRaises(sqlite3.OperationalError):
                    with access.sqlite_connection(missing, mode=mode):
                        self.fail("existing-only mode created a database")
            self.assertFalse(missing.exists())
            with access.sqlite_connection(missing) as write:
                write.execute("create table example (value integer)")
            self.assertTrue(missing.is_file())

    def test_unaffected_profile_keeps_existing_connection_behavior(self):
        with TemporaryDirectory() as temporary, patch.object(access, "_needs_mode_isolation", return_value=False), patch.object(
            access, "_gate_for", side_effect=AssertionError("unaffected profile should not use a gate"),
        ):
            database = Path(temporary) / "state.sqlite3"
            _database(database)
            with access.sqlite_connection(database, mode="ro") as first:
                with access.sqlite_connection(database, mode="rw") as second:
                    self.assertEqual(first.execute("select value from counter").fetchone(), (0,))
                    self.assertEqual(second.execute("select value from counter").fetchone(), (0,))

    def test_guarded_mixed_threads_preserve_committed_count_and_integrity(self):
        with TemporaryDirectory() as temporary, patch.object(access, "_needs_mode_isolation", return_value=True):
            database = Path(temporary) / "counter.sqlite3"
            _database(database)
            ready = threading.Barrier(4)

            def run(mode):
                ready.wait(3)
                for _ in range(50):
                    with access.sqlite_connection(database, mode=mode) as connection:
                        if mode == "ro":
                            connection.execute("select value from counter").fetchone()
                        else:
                            connection.execute("begin immediate")
                            connection.execute("update counter set value=value+1")

            with ThreadPoolExecutor(max_workers=4) as workers:
                for task in [workers.submit(run, mode) for mode in ("ro", "rw", "ro", "rw")]:
                    task.result(8)
            with access.sqlite_connection(database, mode="ro") as connection:
                self.assertEqual(connection.execute("pragma integrity_check").fetchone(), ("ok",))
                self.assertEqual(connection.execute("select value from counter").fetchone(), (100,))

    def test_live_metrics_and_go_live_remain_ready_during_run_writes(self):
        with patch.object(access, "_needs_mode_isolation", return_value=True):
            self._exercise_live_mixed_workload()

    def _exercise_live_mixed_workload(self):
        with TemporaryDirectory() as temporary:
            token = "synthetic-mode-isolation-token-0123456789"
            initialized = initialize_service_workspace(Path(temporary) / "workspace", port=0, token_factory=lambda: token)
            config_file = Path(initialized["config_file"])
            token_file = Path(initialized["token_file"])
            runtime = RuntimeService(load_service_config(config_file))
            runtime.control_plane.publish_workflow(_approval_workflow())
            origin = "http://127.0.0.1:{}".format(runtime.server_address[1])
            ready = threading.Event()
            concurrent = threading.Barrier(3)
            server = threading.Thread(target=runtime.serve, kwargs={"ready_callback": lambda _: ready.set()}, daemon=True)

            def metrics():
                concurrent.wait(3)
                for _ in range(16):
                    request = urllib.request.Request(origin + "/metrics", headers={"Authorization": "Bearer " + token})
                    with urllib.request.urlopen(request, timeout=3) as response:
                        self.assertIn(b"skill2workflow_service_ready 1\n", response.read())

            def readiness():
                concurrent.wait(3)
                for _ in range(8):
                    result = assess_go_live(config_file, origin, token_file)
                    self.assertEqual(result["status"], "ready", result)

            def writes():
                concurrent.wait(3)
                for _ in range(12):
                    state = runtime.control_plane.run_published_workflow("workflow_service_approval", "0.1.0")
                    self.assertEqual(state["status"], "waiting")

            server.start()
            try:
                self.assertTrue(ready.wait(3))
                with ThreadPoolExecutor(max_workers=3) as workers:
                    for task in [workers.submit(operation) for operation in (metrics, readiness, writes)]:
                        task.result(8)
                self.assertFalse(runtime.scheduler._last_error)
            finally:
                runtime.begin_shutdown()
                server.join(5)
            self.assertFalse(server.is_alive())
            self.assertEqual(len(runtime.control_plane.list_runs()), 12)
