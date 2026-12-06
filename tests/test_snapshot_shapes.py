import json
import sqlite3
from contextlib import closing, contextmanager
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.dashboard import build_control_snapshot_from_control
from skill2workflow.storage import SqliteRunStore
from tests.test_dashboard import _workflow


class SnapshotShapeTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.control = LocalControlPlane(self.root, storage="sqlite")
        self.addCleanup(self.control.close)
        self.store = self.control.executor.store
        self.dsl = _workflow(version="1.0.0", node_title="Start")
        self.db = sqlite3.connect(self.store.db_path)
        self.addCleanup(self.db.close)
        self.db.execute("pragma foreign_keys=on")

    def run_id(self, identifier):
        return self.control.executor.run(self.dsl, assigned_run_id=identifier)["run_id"]

    def snapshot(self):
        page = build_control_snapshot_from_control(self.control, max_items=100)
        return page["runs"]

    def test_shared_shapes_match_raw_rows_and_have_private_mutable_output(self):
        first, second = (self.run_id(key) for key in ("run_a", "run_b"))
        self.assertEqual(
            self.db.execute("select count(*),count(distinct shape_id) from run_snapshot_rows").fetchone(),
            (2, 1),
        )
        rows = self.snapshot()
        self.assertEqual(rows, self.store.snapshot_runs(100)["items"])
        rows[0]["node_overlays"]["start"]["status"] = "modified"
        self.assertNotEqual(rows[1]["node_overlays"]["start"]["status"], "modified")
        with self.db:
            self.db.execute(
                "update run_summaries set snapshot_errors_json=? where run_id=?",
                (json.dumps({"start": "changed"}), first),
            )
        self.assertEqual(
            {r["run_id"]: r["node_overlays"]["start"]["error"] for r in self.snapshot()},
            {first: "changed", second: ""},
        )
        self.assertEqual(self.db.execute("select count(*) from run_snapshot_shapes").fetchone(), (2,))
        with self.db:
            self.db.execute("delete from runs where run_id=?", (first,))
        self.assertEqual(
            self.db.execute(
                "select count(*) from run_snapshot_shapes where snapshot_errors_json like '%changed%'"
            ).fetchone(),
            (0,),
        )
        with self.db:
            self.db.execute("delete from runs where run_id=?", (second,))
        self.assertEqual(self.db.execute("select count(*) from run_snapshot_shapes").fetchone(), (0,))

    def test_inline_window_decodes_each_repeated_definition_once(self):
        from skill2workflow import storage
        ids = [self.run_id(f"run_{i}") for i in range(8)]
        with self.db:
            self.db.executemany("update run_summaries set snapshot_errors_json=? where run_id=?",
                                [(json.dumps({"start": str(i % 2)}), run_id) for i, run_id in enumerate(ids)])
            self.db.execute("update runs set updated_at='2026-12-01'")
        with patch.object(storage, "_snapshot_overlay", wraps=storage._snapshot_overlay) as decode:
            items = self.store.snapshot_runs(8)["items"]
        self.assertEqual([(item["run_id"], item["node_overlays"]["start"]["error"]) for item in items],
                         [(run_id, str(i % 2)) for i, run_id in enumerate(ids)])
        self.assertEqual(decode.call_count, 2)

    def test_inline_window_reports_the_first_invalid_projection_in_output_order(self):
        ids = [self.run_id(key) for key in ("run_first", "run_second")]
        with self.db:
            self.db.executemany("update run_summaries set snapshot_errors_json=? where run_id=?",
                                [("[", ids[0]), ("[1,", ids[1])])
            self.db.execute("update runs set updated_at='2026-12-01'")
        for limit in (None, 2):
            with self.subTest(limit=limit), self.assertRaises(json.JSONDecodeError) as caught:
                self.store.snapshot_runs(limit)
            self.assertEqual(caught.exception.pos, 1)

    def test_normalized_projection_preserves_original_utf8_and_number_encoding(self):
        from skill2workflow.storage import _upsert_sqlite_summary

        node = 'step-"\\' + "".join(map(chr, range(32))) + "\u2028\U0001f600"
        state = self.control.executor.run(self.dsl, assigned_run_id="run_codec")
        state.update(workflow={"nodes": [{"id": node}]}, current_node=node, events=[], node_results={
            node: {"status": "completed", "execution": "enforced", "attempts": 2**100, "error": "raw failure"},
        })
        expected = {"node_ids": [node], "node_overlays": {node: {
            "current": True, "status": "completed", "result_status": "completed", "execution": "enforced",
            "attempts": 2**100, "has_error": True,
        }}}
        with self.db:
            _upsert_sqlite_summary(self.db, state)
        query = "select detail_projection_json,snapshot_errors_json from run_summaries where run_id='run_codec'"
        stored = self.db.execute(query).fetchone()
        self.assertEqual(stored, (json.dumps(expected, ensure_ascii=False, separators=(",", ":")),
                                  json.dumps({node: "raw failure"})))
        state["workflow"]["nodes"] = [{"id": chr(0xd800)}]
        with self.assertRaises(UnicodeEncodeError), self.db:
            _upsert_sqlite_summary(self.db, state)
        self.assertEqual(self.db.execute(query).fetchone(), stored)

    def test_rolled_back_updates_and_authoritative_run_order(self):
        ids = [self.run_id(key) for key in ("run_a", "run_b")]
        before = self.snapshot()
        with self.assertRaises(RuntimeError):
            with self.db:
                self.db.execute(
                    "update run_summaries set current_node='uncommitted' where run_id=?", (ids[0],)
                )
                self.assertEqual(self.snapshot(), before)
                raise RuntimeError("rollback")
        self.assertEqual(self.snapshot(), before)
        with self.db:
            self.db.execute("update runs set updated_at='2050-01-01 00:00:00' where run_id=?", (ids[0],))
        self.assertEqual([r["run_id"] for r in self.snapshot()], list(reversed(ids)))

    def test_old_read_only_state_opens_without_catalog_and_writable_reopen_backfills(self):
        self.run_id("run_old")
        before = self.snapshot()
        with self.db:
            triggers = list(
                self.db.execute(
                    "select name from sqlite_schema where type='trigger' and name like 'snapshot_shape_%'"
                )
            )
            for (name,) in triggers:
                self.db.execute(f"drop trigger {name}")
            self.db.execute("drop table run_snapshot_rows")
            self.db.execute("drop table run_snapshot_shapes")
        old = SqliteRunStore(self.root, read_only=True)
        self.assertEqual(old.snapshot_runs(100)["items"], before)
        self.assertEqual(
            self.db.execute("select count(*) from sqlite_schema where name='run_snapshot_shapes'").fetchone(),
            (0,),
        )
        with closing(LocalControlPlane(self.root, storage="sqlite")) as upgraded:
            self.assertEqual(build_control_snapshot_from_control(upgraded, max_items=100)["runs"], before)
            self.assertEqual(self.db.execute("select count(*) from run_snapshot_rows").fetchone(), (1,))

    def test_catalog_cannot_return_a_stale_row_after_derived_evidence_is_changed(self):
        self.run_id("run_guard")
        before = self.snapshot()
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            self.db.execute("update run_snapshot_shapes set current_node='stale'")
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            self.db.execute("update run_snapshot_rows set updated_at='wrong'")
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            self.db.execute("delete from run_snapshot_rows")
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            self.db.execute("""insert or replace into run_snapshot_rows
                select run_id,updated_at,null from run_snapshot_rows""")
        self.assertEqual(self.snapshot(), before)

    def test_high_cardinality_and_oversized_shapes_use_the_authoritative_rows(self):
        ids = [self.run_id(f"run_{i:03d}") for i in range(70)]
        with self.db:
            self.db.executemany(
                "update run_summaries set current_node=? where run_id=?", [(key, key) for key in ids]
            )
            raw = json.dumps({"start": "oversized-" + "x" * 20000})
            self.db.execute("update run_summaries set snapshot_errors_json=? where run_id=?", (raw, ids[0]))
        self.assertLessEqual(self.db.execute("select count(*) from run_snapshot_shapes").fetchone()[0], 64)
        self.assertIsNone(
            self.db.execute("select shape_id from run_snapshot_rows where run_id=?", (ids[0],)).fetchone()[0]
        )
        self.assertEqual(
            self.db.execute(
                "select count(*) from run_snapshot_shapes where snapshot_errors_json=?", (raw,)
            ).fetchone(),
            (0,),
        )
        self.assertEqual(self.snapshot(), self.store.snapshot_runs(100)["items"])

    def test_structured_legacy_error_values_are_private_within_and_across_pages(self):
        self.run_id("run_a")
        self.run_id("run_b")
        with self.db:
            self.db.execute(
                "update run_summaries set snapshot_errors_json=?", (json.dumps({"start": {"nested": [1]}}),)
            )
        for limit in (None, 10, 100):
            with self.subTest(limit=limit):
                for _ in range(3):
                    first, second = build_control_snapshot_from_control(self.control, max_items=limit)["runs"]
                    first["node_overlays"]["start"]["error"]["nested"].append(2)
                    self.assertEqual(second["node_overlays"]["start"]["error"], {"nested": [1]})

    def test_external_commit_between_control_and_shape_reads_stays_in_the_pinned_snapshot(self):
        from skill2workflow.sqlite_lock_probe import _wal_writer
        from tests.test_dashboard import _commit_snapshot_node

        run_id = self.run_id("run_pin")
        control_rows = self.control.store.snapshot_window
        for isolated in (False, True):
            with (
                self.subTest(isolated=isolated),
                patch("skill2workflow._sqlite_access._needs_mode_isolation", return_value=isolated),
                _wal_writer(self.store.db_path, _commit_snapshot_node) as commit,
            ):
                self.assertEqual(commit(run_id, "before"), 1)

                def commit_after_control(limit):
                    result = control_rows(limit)
                    with self.control.store._connection() as reader:
                        self.assertTrue(reader.in_transaction)
                        self.assertEqual(commit(run_id, "after"), 1)
                    return result

                with patch.object(self.control.store, "snapshot_window", side_effect=commit_after_control):
                    self.assertEqual(self.snapshot()[0]["current_node"], "before")
                self.assertEqual(self.snapshot()[0]["current_node"], "after")

    def test_crashing_writer_cannot_publish_an_uncommitted_shape(self):
        import subprocess
        import sys
        from skill2workflow.persistence import snapshot_shapes

        self.run_id("run_crash")
        before = self.snapshot()
        program = """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute("begin immediate")
db.execute("update run_summaries set current_node='uncommitted-shape'")
assert db.execute("select count(*) from run_snapshot_shapes where current_node='uncommitted-shape'").fetchone() == (1,)
os._exit(0)
"""
        subprocess.run([sys.executable, "-c", program, str(self.store.db_path)], check=True, timeout=10)
        self.assertEqual(self.snapshot(), before)
        self.assertTrue(snapshot_shapes.validate(self.db))

    def test_replacing_an_existing_source_row_updates_the_directory(self):
        self.run_id("run_replace")
        with self.db:
            self.db.execute("""insert or replace into run_summaries
                select run_id,workflow_id,workflow_version,status,'replacement',event_count,node_result_count,
                       updated_at,detail_projection_json,snapshot_errors_json from run_summaries""")
        self.assertEqual(self.snapshot()[0]["current_node"], "replacement")
        self.assertEqual(self.db.execute("select count(*) from run_snapshot_shapes").fetchone(), (1,))

    def test_committed_window_reads_a_covering_index_without_reading_full_states(self):
        self.run_id("run_first")
        self.run_id("run_second")
        open_connection = self.control.store._runtime.connection
        statements = []

        @contextmanager
        def traced_connection():
            with open_connection() as db:
                db.set_trace_callback(statements.append)
                try:
                    yield db
                finally:
                    db.set_trace_callback(None)

        for isolated in (False, True):
            with self.subTest(isolated=isolated), patch(
                "skill2workflow._sqlite_access._needs_mode_isolation", return_value=isolated
            ):
                self.snapshot()
                with self.db:
                    self.db.execute("update runs set updated_at=? where run_id='run_first'", (f"2050-01-0{1 + isolated}",))
                statements.clear()
                with patch.object(self.control.store._runtime, "connection", new=traced_connection):
                    self.assertEqual(len(self.snapshot()), 2)
                directory_from = "from run_snapshot_rows w" if isolated else "from run_snapshot_rows "
                (sql,) = (s for s in statements if directory_from in s and "order by" in s)
                plan = self.db.execute("explain query plan " + sql).fetchall()
                self.assertTrue(any("COVERING INDEX snapshot_shape_order" in row[-1] for row in plan))
                source_queries = [s for s in statements if "run_summaries" in s]
                # Isolated Apple connections recheck the two bounded windows on each new handle.
                self.assertEqual(len(source_queries), 2 if isolated else 0)
                self.assertTrue(all("limit 100" in s for s in source_queries))
                self.assertFalse(any("state_json" in s for s in statements))
                self.assertEqual(
                    [s.lower() for s in statements if s.lower() in {"begin", "rollback"}], ["begin", "rollback"]
                )

    def _damage_old_binding(self, *, remove=False):
        from skill2workflow.persistence import snapshot_shapes

        keys = [self.run_id(f"run_{i:02d}") for i in range(36)]
        first = keys[0]
        self.db.execute("update run_summaries set current_node='older' where run_id=?", (first,))
        name = "snapshot_shape_check_delete" if remove else "snapshot_shape_check_update"
        (ddl,) = self.db.execute("select sql from sqlite_schema where name=?", (name,)).fetchone()
        with self.db:
            self.db.execute(f"drop trigger {name}")
            if remove:
                self.db.execute("delete from run_snapshot_rows where run_id=?", (first,))
            else:
                self.db.execute(
                    """update run_snapshot_rows set shape_id=(
                    select shape_id from run_snapshot_rows where run_id=?) where run_id=?""",
                    (keys[-1], first),
                )
            self.db.execute(ddl)
        with self.assertRaisesRegex(ValueError, "snapshot projection"):
            snapshot_shapes.validate(self.db)
        return keys

    def test_unexamined_history_is_checked_before_deletions_bring_it_into_a_window(self):
        keys = self._damage_old_binding()

        def window():
            return build_control_snapshot_from_control(self.control, max_items=32)["runs"]

        self.assertEqual([row["run_id"] for row in window()], keys[-32:])
        with self.db:
            self.db.executemany("delete from runs where run_id=?", [(key,) for key in keys[-6:]])
        with self.assertRaisesRegex(ValueError, "snapshot projection"):
            window()

    def test_an_older_missing_binding_is_rebuilt_when_its_run_moves_into_a_verified_window(self):
        keys = self._damage_old_binding(remove=True)

        def window():
            return build_control_snapshot_from_control(self.control, max_items=32)["runs"]

        self.assertEqual([row["run_id"] for row in window()], keys[-32:])
        with self.db:
            self.db.execute("update runs set updated_at='2099-01-01' where run_id=?", (keys[0],))
        newest = window()[-1]
        self.assertEqual((newest["run_id"], newest["current_node"]), (keys[0], "older"))

    def test_a_newer_connection_cannot_certify_an_older_pinned_reader(self):
        from concurrent.futures import ThreadPoolExecutor

        keys = self._damage_old_binding()
        with patch("skill2workflow._sqlite_access._needs_mode_isolation", return_value=False):
            with self.control.store.dashboard_snapshot() as (reader, clean_changes):
                self.control.store.snapshot_window(100)
                with self.db:
                    self.db.execute(
                        "update run_summaries set current_node='fixed' where run_id=?", (keys[0],)
                    )
                with ThreadPoolExecutor(max_workers=1) as worker:
                    current = worker.submit(self.snapshot).result(timeout=10)
                self.assertEqual(current[0]["current_node"], "fixed")
                with self.assertRaisesRegex(ValueError, "snapshot projection"):
                    self.store.snapshot_runs(100, connection=reader, clean_changes=clean_changes)

    def test_unprojected_source_in_new_window_uses_remaining_authoritative_rows(self):
        keys = [self.run_id(f"run_{i:02d}") for i in range(36)]
        with self.db:
            self.db.execute("delete from run_summaries where run_id=?", (keys[-1],))
        expected = self.store.snapshot_runs(32)["items"]
        self.assertEqual(len(expected), 32)
        self.assertEqual(build_control_snapshot_from_control(self.control, max_items=32)["runs"], expected)
        self.assertNotIn(keys[-1], [row["run_id"] for row in expected])
