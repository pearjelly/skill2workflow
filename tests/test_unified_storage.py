import sqlite3
import json
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.backup import create_state_backup, restore_state_backup, verify_state_backup
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.migration import upgrade_state
from skill2workflow.schedules import RecurringScheduleStore
from skill2workflow.state_layout import inspect_state_layout
from tests.test_backup import _populate_state


class UnifiedStorageTests(TestCase):
    def test_whole_empty_dictionary_transitions_replay_as_one_change(self):
        from skill2workflow.storage import SqliteRunStore

        with TemporaryDirectory() as root:
            store = SqliteRunStore(Path(root))
            initial = {"run_id": "maps", "events": [], "private": {"nested": {}}}
            expanded = {**initial, "private": {"nested": {str(i): [False, i, {"é": None}] for i in range(50)}}}
            for state in (initial, expanded, initial):
                store.save(state)
            with store._connection() as db:
                deltas = [json.loads(row[0]) for row in db.execute(
                    "select changes_json from run_checkpoint_changes where revision > 1 order by revision"
                )]
            self.assertEqual(deltas, [[[["private", "nested"], [value]]]
                                      for value in (expanded["private"]["nested"], {})])
            store._runtime.close()
            reopened = SqliteRunStore(Path(root), read_only=True)
            for revision, state in enumerate((initial, expanded, initial), 1):
                self.assertEqual(reopened.replay_run("maps", revision=revision), state)

    def test_small_delta_over_private_input_preserves_exact_size_admission_and_history(self):
        from skill2workflow import storage

        with TemporaryDirectory() as root:
            store = storage.SqliteRunStore(Path(root))
            self.addCleanup(store._runtime.close)
            state = {"run_id": "bounded", "events": [], "context": {"private": "é" * 2048},
                     "result": [True, -0.0]}
            store.save(state)
            altered = {**state, "result": [1, 0.0]}
            limit = len(json.dumps(altered, sort_keys=True, ensure_ascii=False).encode())
            with patch.object(storage, "MAX_SQLITE_RUN_STATE_BYTES", limit - 1):
                with self.assertRaisesRegex(ValueError, "exceeds .* bytes"):
                    store.save(altered)
            with patch.object(storage, "MAX_SQLITE_RUN_STATE_BYTES", limit):
                store.save(altered)
            codec = storage._run_checkpoint
            with patch.object(codec, "_checkpoint_json", wraps=codec._checkpoint_json) as encode:
                store.save(altered)
            self.assertFalse(any(isinstance(arg, dict) and "context" in arg
                                 for (arg,), _ in encode.call_args_list))
            for invalid in ({("invalid",): 3}, {"nested": object()}):
                with self.assertRaisesRegex(ValueError, "not JSON serializable"):
                    store.save({**state, "context": invalid})
            with store._connection() as db:
                rows = list(db.execute("select changes_json from run_checkpoint_changes order by revision"))
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[-1][0], '[[["result"],[[1,0.0]]]]')
            self.assertEqual(json.dumps(store.replay_run("bounded", revision=1), sort_keys=True),
                             json.dumps(state, sort_keys=True))
            self.assertEqual(json.dumps(store.load("bounded"), sort_keys=True), json.dumps(altered, sort_keys=True))

    def test_failed_event_batch_rolls_back_and_retries_with_the_same_index_and_json(self):
        from skill2workflow.storage import SqliteRunStore

        ordinary = {"type": "node_started", "node_id": 'ü"\\\n', "execution": "descriptive", "timestamp": "2026"}
        unusual = [{**ordinary, "execution": None}, {**ordinary, "attempt": 2}, {"type": "paused"},
                   {**ordinary, "type": {"nested": ["é", False]}}, {**ordinary, "node_id": None}]
        initial = {"run_id": "run_json", "status": "running", "events": [ordinary, *unusual]}
        completed = {**initial, "status": "completed", "events": initial["events"] + [ordinary] * 132}
        with TemporaryDirectory() as root:
            store = SqliteRunStore(Path(root))
            store.save(initial)
            with store._connection() as db:
                db.execute("create table test_owner(id references runs(run_id) deferrable initially deferred)")
                db.execute("""create trigger fail_commit after insert on run_events when new.sequence = 130
                              begin insert into test_owner values ('missing'); end""")
            with self.assertRaises(sqlite3.IntegrityError):
                store.save(completed, append_events=True)
            self.assertEqual(store.replay_run("run_json"), initial)
            with store._connection() as db:
                self.assertEqual(db.execute("select count(*) from run_events").fetchone(), (len(initial["events"]),))
                db.execute("drop trigger fail_commit")
            store.save(completed, append_events=True)
            store.save(completed)  # Verify the complete immutable prefix on an unfenced retry.
            with store._connection() as db:
                rows = db.execute("""select sequence,event_type,node_id,timestamp,payload_json from run_events
                                     order by sequence""").fetchall()
            def column(event, key, default):
                value = event.get(key)
                return default if value is None else str(value)
            self.assertEqual(rows, [(i, column(e, "type", "event"), column(e, "node_id", ""),
                                     column(e, "timestamp", ""), json.dumps(e, ensure_ascii=False, sort_keys=True))
                                    for i, e in enumerate(completed["events"], 1)])
            store._runtime.close()
            reopened = SqliteRunStore(Path(root), read_only=True)
            self.assertEqual(reopened.replay_run("run_json", revision=1), initial)
            self.assertEqual(reopened.load("run_json"), completed)

    def test_approval_execution_replays_after_dropping_all_materialized_run_projections(self):
        from tests.test_service import _approval_workflow
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            control = LocalControlPlane(root, storage="sqlite")
            record = control.publish_workflow(_approval_workflow())
            waiting = control.run_published_workflow(record["workflow_id"], record["version"])
            run_id = waiting["run_id"]
            store = control.executor.store
            with store._connection() as db:
                waiting_revision, = db.execute("select max(revision) from run_checkpoint_changes where run_id=?", (run_id,)).fetchone()
            def discard():
                with closing(sqlite3.connect(store.db_path)) as db, db:
                    db.execute("delete from run_summaries")
                    db.execute("delete from run_deadline_index")
                    db.execute("update runs set state_json='',status='',current_node='',workflow_id='',workflow_version=''")
            discard()
            self.assertEqual(store.rebuild_run_projections(run_id), waiting)
            terminal = control.resume_published_run(run_id, approved=True)
            audit = control.store.verify_audit_integrity()
            discard()
            control.close()
            with closing(LocalControlPlane(root, storage="sqlite")) as reopened:
                self.assertEqual(reopened.get_run(run_id), terminal)
                self.assertEqual(reopened.executor.store.replay_run(run_id, revision=waiting_revision), waiting)
                self.assertEqual(reopened.list_runs()[0]["status"], "completed")
                self.assertEqual(reopened.store.verify_audit_integrity(), audit)
                self.assertEqual(reopened.inspect_run_audit(run_id=run_id)["status"], "clean")

    def test_readers_reconstruct_only_an_explicitly_discarded_checkpoint(self):
        from skill2workflow.storage import SqliteRunStore, read_existing_run_state
        from tests.test_service import _approval_workflow

        with TemporaryDirectory() as tmp, closing(LocalControlPlane(Path(tmp))) as control:
            record = control.publish_workflow(_approval_workflow())
            waiting = control.run_published_workflow(record["workflow_id"], record["version"])
            run_id = waiting["run_id"]
            store = SqliteRunStore(Path(tmp), read_only=True)
            with control.executor.store._connection() as db:
                db.execute("update runs set state_json='' where run_id=?", (run_id,))
            for selector in ("sqlite", "json"):
                with self.subTest(selector=selector):
                    self.assertEqual(read_existing_run_state(Path(tmp), selector, run_id, reject_duplicates=True), waiting)
            self.assertEqual(store.list(), [waiting])
            review = store.get_approval_effects_projection(run_id, 1, include_input=True)
            self.assertEqual((review["workflow"], review["saved_input"]), (waiting["workflow"], waiting["context"].get("input", {})))

            with control.executor.store._connection() as db:
                self.assertEqual(db.execute("select state_json from runs where run_id=?", (run_id,)).fetchone(), ("",))
                db.execute("update runs set state_json='broken' where run_id=?", (run_id,))
            with self.assertRaises(ValueError):
                read_existing_run_state(Path(tmp), "sqlite", run_id)
            with control.executor.store._connection() as db:
                db.execute("update runs set state_json='' where run_id=?", (run_id,))
                db.execute("delete from run_events where run_id=? and sequence=1", (run_id,))
            with self.assertRaises(ValueError):
                read_existing_run_state(Path(tmp), "sqlite", run_id)

    def test_replacing_committed_event_history_is_rejected_without_partial_projection_writes(self):
        from skill2workflow.storage import SqliteRunStore
        with TemporaryDirectory() as tmp:
            store = SqliteRunStore(Path(tmp))
            original = {"run_id": "r", "workflow": {}, "status": "running", "events": [{"type": "first"}]}
            store.save(original)
            with self.assertRaisesRegex(ValueError, "history"):
                store.save({**original, "status": "completed", "events": [{"type": "replacement"}]})
            self.assertEqual(store.load("r"), original)

    def test_replay_spans_anchor_boundaries_and_retains_only_new_private_values_between_anchors(self):
        from skill2workflow.storage import SqliteRunStore
        with TemporaryDirectory() as tmp:
            store = SqliteRunStore(Path(tmp))
            seed = {"run_id": "run_many", "workflow": {}, "context": {"input": "immutable input canary"}}
            for revision in range(1, 67):
                state = {**seed, "progress": revision, "events": [{"step": i} for i in range(revision)]}
                store.save(state)
            with store._connection() as db:
                anchors = db.execute("select revision from run_checkpoint_changes where changes_json like '%immutable input canary%' order by revision")
                self.assertEqual(list(anchors), [(1,), (33,), (65,)])
                self.assertNotIn("immutable input canary", db.execute("select state_json from runs").fetchone()[0])
            for revision in (1, 2, 32, 33, 34, 65, 66):
                restored = store.replay_run(seed["run_id"], revision=revision)
                self.assertEqual((restored["progress"], restored["context"], len(restored["events"])),
                                 (revision, seed["context"], revision))
            with store._connection() as db:
                db.execute("update runs set state_json=''")
                db.execute("delete from run_checkpoint_changes where revision=2")
            with self.assertRaisesRegex(ValueError, "incomplete"):
                store.load(seed["run_id"])
            with store._connection() as db:
                db.execute("delete from run_checkpoint_changes where revision=65")
            with self.assertRaisesRegex(ValueError, "anchor"):
                store.replay_run(seed["run_id"])

    def test_writable_open_upgrades_previous_unified_checkpoint_and_rejects_divergent_cached_state(self):
        from skill2workflow.storage import SqliteRunStore
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = SqliteRunStore(root)
            state = {"run_id": "run_historical", "workflow": {"nodes": []}, "context": {"input": "old"},
                     "events": [{"type": "initial"}], "status": "waiting"}
            store.save(state)
            fields = {k: v for k, v in state.items() if k not in ("workflow", "events")}
            with store._connection() as db:
                db.execute("drop table run_checkpoint_changes")
                db.execute("update runs set state_json=?", (json.dumps(["s2w-checkpoint-1", 1, fields]),))
                db.execute("update run_events set payload_json=?", (json.dumps(state["events"][0], indent=2),))
            self.assertEqual(SqliteRunStore(root, read_only=True).load(state["run_id"]), state)
            upgraded = SqliteRunStore(root)
            self.assertEqual(upgraded.replay_run(state["run_id"], revision=1), state)
            upgraded.save(state)
            with upgraded._connection() as db:
                db.execute("update runs set state_json=?", (json.dumps({**state, "status": "completed"}),))
            with self.assertRaisesRegex(ValueError, "disagrees"):
                upgraded.load(state["run_id"])
            self.assertEqual(upgraded.rebuild_run_projections(state["run_id"]), state)

    def test_cold_read_uses_shared_workflow_and_durable_event_rows(self):
        from skill2workflow.storage import SqliteRunStore, read_existing_run_state
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = SqliteRunStore(root)
            workflow = {"description": "immutable DSL canary", "nodes": []}
            event = {"type": "started", "note": "durable event canary"}
            states = [{"run_id": name, "workflow": workflow, "events": [event], "status": "running"}
                      for name in ("run_one", "run_two")]
            for state in states:
                store.save(state)
            with closing(sqlite3.connect(store.db_path)) as db, db:
                documents = db.execute("select state_json from runs").fetchall()
                self.assertFalse(any("canary" in checkpoint for (checkpoint,) in documents))
                self.assertEqual(db.execute("select count(*) from run_workflow_documents").fetchone(), (1,))
            self.assertEqual(read_existing_run_state(root, "sqlite", "run_one"), states[0])
            cold = SqliteRunStore(root, read_only=True)
            self.assertEqual(cold.list(), states)
            with closing(sqlite3.connect(store.db_path)) as db, db:
                db.execute("delete from run_events where run_id='run_two'")
            with self.assertRaisesRegex(ValueError, "checkpoint"):
                cold.load("run_two")

    def test_audit_batch_reads_the_durable_head_once_and_keeps_duplicate_repairs_idempotent(self):
        with TemporaryDirectory() as tmp:
            store = LocalControlPlane(Path(tmp), storage="sqlite").store
            first, second = ({"type": action, "run_id": "run_batched"} for action in ("started", "ended"))
            queries = []
            with store._connection() as db, store.join_checkpoint(db):
                db.set_trace_callback(queries.append)
                try:
                    store.append_audit_batch_if_missing([first, first, second])
                finally:
                    db.set_trace_callback(None)
            self.assertEqual(sum("select digest from audit_events" in sql for sql in queries), 1)
            self.assertFalse(any("last_insert_rowid" in sql for sql in queries))
            self.assertEqual(store.list_audit_events(), [first, second])
            self.assertEqual(store.verify_audit_integrity()["status"], "valid")

    def test_existing_audit_batch_checks_each_indexed_scope_once_without_a_writer(self):
        from contextlib import ExitStack
        from tests.support.storage_layout import split_layout

        for split in (False, True):
            with self.subTest(split=split), TemporaryDirectory() as tmp, ExitStack() as stack:
                root = Path(tmp)
                if split:
                    split_layout(root)
                control = stack.enter_context(closing(LocalControlPlane(root)))
                store = control.store
                events = [{"run_id": "run_batch", "type": "node_completed", "node_id": f"n{i}"} for i in range(32)]
                with patch("skill2workflow.storage.current_identity", return_value={"actor_id": "first"}):
                    store.append_audit_batch(events)
                with store._connection() as db, store.join_checkpoint(db):
                    reads = []
                    db.set_trace_callback(reads.append)
                    try:
                        control._append_missing_audit_events(list(reversed(events)))
                    finally:
                        db.set_trace_callback(None)
                self.assertEqual(sum("from audit_events" in sql.lower() for sql in reads), 1)
                self.assertFalse(any("begin immediate" in sql.lower() for sql in reads))
                self.assertEqual(store.verify_audit_integrity()["status"], "valid")

    def test_audit_batch_checks_corrupt_attribution_at_its_original_request_position(self):
        with TemporaryDirectory() as tmp, closing(LocalControlPlane(Path(tmp))) as control:
            first = {"run_id": "r", "type": "audit", "value": 1}
            control.store.append_audit_batch([first, {**first, "value": 2}])
            with control.store._connection() as db:
                db.execute("update audit_events set payload_json=? where sequence=2", ('{"actor_id":',))
            self.assertEqual(control._missing_audit_events([first, first]), [])
            absent = {**first, "value": True}
            invalid = {**first, "value": object()}
            for events, message in (([absent, invalid], "not valid JSON"), ([invalid, absent], "not JSON serializable")):
                with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                    control._missing_audit_events(events)

    def test_concurrent_lifecycle_repair_retains_one_historical_timestamp(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from skill2workflow.storage import SqliteControlStore

        with TemporaryDirectory() as tmp:
            stores = [SqliteControlStore(Path(tmp)) for _ in range(2)]
            admitted = Barrier(2)
            write = SqliteControlStore._write_audit_batch

            def race(store, events, **options):
                admitted.wait(timeout=5)  # Both readers have observed the missing interruption.
                return write(store, events, **options)

            with patch.object(SqliteControlStore, "_write_audit_batch", race), ThreadPoolExecutor(2) as workers:
                repairs = [workers.submit(store.append_lifecycle_if_missing, [{"run_id": "run_repair", "type": "run_interrupted",
                           "timestamp": f"2026-08-14T00:00:0{index}Z"}]) for index, store in enumerate(stores)]
                self.assertEqual(sorted(reply.result() for reply in repairs), [0, 1])
            self.assertEqual(len(stores[0].list_audit_events(run_id="run_repair")), 1)
            self.assertEqual(stores[0].verify_audit_integrity()["status"], "valid")

    def test_audit_attribution_is_sealed_and_repair_is_independent_of_caller(self):
        with TemporaryDirectory() as tmp:
            store = LocalControlPlane(Path(tmp), storage="sqlite").store
            event = {"type": "run_failed", "run_id": "run_attributed", "reason": "input"}
            identity = {"actor_id": "member-1", "tenant_id": "acme", "trace_id": "abc"}
            with patch("skill2workflow.storage.current_identity", return_value=identity):
                store.append_audit_batch_if_missing([event])
            with patch("skill2workflow.storage.current_identity", return_value={"actor_id": "retry"}):
                self.assertTrue(store.audit_event_exists(event))
                store.append_audit_batch_if_missing([event])
            self.assertEqual(store.list_audit_events(), [{**event, **identity}])
            self.assertEqual(store.verify_audit_integrity()["status"], "valid")
            with closing(sqlite3.connect(store.db_path)) as db, db:
                db.execute("update audit_events set payload_json = replace(payload_json,'member-1','member-2')")
            self.assertEqual(store.verify_audit_integrity()["status"], "invalid")

    def test_online_retention_preserves_lease_protected_data_and_hash_chain(self):
        from skill2workflow.retention import apply_online_retention
        from skill2workflow.schedules import RecurringScheduleDispatcher
        from tests.test_retention import _populate_retention_state, _policy
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            _populate_retention_state(root)
            owner = RecurringScheduleDispatcher(root)
            self.assertTrue(owner.try_acquire())
            report = apply_online_retention(root, _policy())
            self.assertEqual(report["deleted_terminal_runs"], 1)
            self.assertEqual(report["deleted_run_audit_events"], 1)
            self.assertTrue(owner.has_current_lease())
            control = LocalControlPlane(root, storage="sqlite")
            self.assertEqual(control.get_run("run_old_waiting_private")["status"], "waiting")
            self.assertFalse(control.list_audit_events(run_id="run_old_completed_private"))
            self.assertEqual(control.store.verify_audit_integrity()["status"], "valid")
            self.assertEqual(apply_online_retention(root, _policy())["deleted_terminal_runs"], 0)
            snapshot = Path(tmp) / "backup"
            create_state_backup(root, snapshot, online=True)
            self.assertEqual(verify_state_backup(snapshot)["status"], "valid")
            with closing(sqlite3.connect(control.store.db_path)) as db, db:
                db.execute("delete from audit_retention_links")
            self.assertEqual(control.store.verify_audit_integrity()["status"], "invalid")

    def test_failed_terminal_audit_rolls_back_terminal_checkpoint_and_receipt(self):
        from skill2workflow.storage import _append_audit_connection
        from tests.test_service import _approval_workflow
        with TemporaryDirectory() as tmp:
            control = LocalControlPlane(Path(tmp), storage="sqlite")
            control.publish_workflow(_approval_workflow())
            def fail_waiting(db, event, previous_digest=None):
                if event.get("type") == "run_waiting":
                    raise OSError("injected audit failure")
                return _append_audit_connection(db, event, previous_digest)
            request = {"workflow_id": "workflow_service_approval", "version": "0.1.0", "idempotency_key": "ticket1"}
            with patch("skill2workflow.storage._append_audit_connection", side_effect=fail_waiting):
                with self.assertRaises(OSError):
                    control.trigger_workflow(request)
            run, = control.list_runs()
            self.assertEqual(run["status"], "running")
            self.assertFalse(any(e["type"] == "human_gate_waiting" for e in control.get_run(run["run_id"])["events"]))
            self.assertEqual(control.store.lookup_trigger_idempotency("workflow_service_approval","0.1.0","ticket1")["status"],
                             "unresolved")
            self.assertEqual(control.store.verify_audit_integrity()["status"], "valid")

    def test_upgrade_matches_named_columns_in_a_reordered_split_table(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "split"
            _populate_state(source)
            retired = ("retired_fixture", "2025-01-02T03:04:05Z")
            with closing(sqlite3.connect(source / "scheduler.sqlite3")) as db, db:
                db.execute("drop table recurring_schedule_tombstones")
                db.execute("""create table recurring_schedule_tombstones(
                    deleted_at text not null, schedule_id text primary key)""")
                db.execute("insert into recurring_schedule_tombstones(schedule_id,deleted_at) values(?,?)", retired)
            upgrade_state(source, root / "unified", root / "rollback")
            with closing(sqlite3.connect(root / "unified" / "state.sqlite3")) as db:
                self.assertEqual(db.execute("select schedule_id,deleted_at from recurring_schedule_tombstones").fetchone(), retired)

    def test_versioned_three_database_upgrade_roundtrip(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "split"
            _populate_state(source)
            # Exercise the historical journal format and its byte-level rollback.
            for path in source.glob("*.sqlite3"):
                with closing(sqlite3.connect(path)) as db:
                    db.execute("pragma journal_mode=delete")
            original = {p.relative_to(source): p.read_bytes() for p in source.rglob("*") if p.is_file()}
            state = root / "unified"
            upgrade_state(source, state, root / "rollback")
            self.assertEqual({p.relative_to(source): p.read_bytes() for p in source.rglob("*") if p.is_file()}, original)
            self.assertEqual(inspect_state_layout(state), "skill2workflow-sqlite-layout-0.2.0")
            control = LocalControlPlane(state, storage="sqlite")
            scheduler = RecurringScheduleStore(state)
            self.assertEqual({p.name for p in state.glob("*.sqlite3")}, {"state.sqlite3"})
            self.assertEqual(control.executor.store.db_path, scheduler.db_path)
            self.assertEqual(control.store.db_path, scheduler.db_path)
            with closing(sqlite3.connect(scheduler.db_path)) as migrated:
                for name in ("runs", "control", "scheduler"):
                    with closing(sqlite3.connect(source / (name + ".sqlite3"))) as old:
                        for (table,) in old.execute("select name from sqlite_schema where type='table' and name not like 'sqlite_%'"):
                            projection = "*"
                            if table == "runs":
                                from skill2workflow.storage import SqliteRunStore
                                legacy = SqliteRunStore(source, read_only=True)
                                for (run_id,) in old.execute("select run_id from runs"):
                                    self.assertEqual(legacy.load(run_id), control.get_run(run_id))
                                projection = "run_id,workflow_id,workflow_version,status,current_node,updated_at"
                            sql = 'select ' + projection + ' from "' + table + '"'
                            if table in {"run_snapshot_shapes", "run_snapshot_rows"}:
                                from skill2workflow.persistence import snapshot_shapes
                                fields = ",".join("s." + field for field in snapshot_shapes.FIELDS)
                                sql = "select " + fields + " from run_snapshot_shapes s"
                                if table == "run_snapshot_rows":
                                    sql = ("select w.run_id,w.updated_at," + fields + " from run_snapshot_rows w "
                                           "left join run_snapshot_shapes s using(shape_id)")
                            self.assertCountEqual(old.execute(sql).fetchall(), migrated.execute(sql).fetchall(), table)
                self.assertEqual(migrated.execute("pragma foreign_key_check").fetchall(), [])
            self.assertEqual(control.store.verify_audit_integrity()["status"], "valid")
            snapshot = root / "snapshot"
            from skill2workflow.schedules import RecurringScheduleDispatcher
            owner = RecurringScheduleDispatcher(state)
            self.assertTrue(owner.try_acquire())
            with self.assertRaisesRegex(ValueError, "active scheduler lease"):
                create_state_backup(state, snapshot)
            report = create_state_backup(state, snapshot, online=True)
            self.assertTrue(owner.has_current_lease())
            self.assertEqual(report["database_count"], 1)
            self.assertEqual(verify_state_backup(snapshot)["status"], "valid")
            restore_state_backup(snapshot, root / "restored")
            restored = LocalControlPlane(root / "restored", storage="sqlite")
            self.assertEqual(restored.list_audit_events(), control.list_audit_events())
