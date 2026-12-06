from tests.support.sqlite import StreamingConnection, before_query
from tests.support.legacy_json import JsonRunStore, JsonControlStore
import os
import sqlite3
import threading
from contextlib import closing, contextmanager
from pathlib import Path
from tests.support.state import StateWorkspaceTestCase
from unittest.mock import patch

from skill2workflow.sqlite_lock_probe import _wal_writer
from skill2workflow.storage import (
    MAX_AUDIT_EVENT_BYTES,
    MAX_JSON_CONTROL_INDEX_BYTES,
    MAX_JSON_RUN_STATE_BYTES,
    MAX_SQLITE_TRIGGER_RESPONSE_BYTES,
    MAX_SQLITE_WORKFLOW_RECORD_BYTES,
    MAX_SQLITE_RUN_STATE_BYTES,
    SqliteControlStore,
    SqliteRunStore,
    _iter_foreign_active_execution_rows,
    _iter_interrupted_run_rows,
    _iter_workflow_records_for_id,
    _select_trigger_idempotency_row,
)


def _commit_alias_cutover(_connection, root):
    SqliteControlStore(root).save_index({
        "wf@2.0.0": {"workflow_id": "wf", "version": "2.0.0", "status": "published",
                     "aliases": ["production"]},
        "wf@production": {"workflow_id": "wf", "version": "production", "status": "published"},
    })


def _registry_record():
    return {
        "workflow_id": "workflow_registry", "name": "registry", "version": "1.0.0",
        "status": "published", "checksum": "abc", "artifact": "workflows/workflow_registry/1.0.0.json",
        "published_at": "2026-08-17T00:00:00Z",
    }


def _run_state(run_id, status, *, workflow="workflow_storage", node="end", events=()):
    return {
        "run_id": run_id, "workflow_id": workflow, "workflow_version": "0.1.0",
        "status": status, "current_node": node, "events": list(events),
    }


class StorageTests(StateWorkspaceTestCase):
    def test_run_windows_project_sql_rows_once_and_redact_replaced_readers(self):
        from skill2workflow import executor

        runtime = executor.LocalExecutor(self.root)
        self.addCleanup(runtime.store._runtime.close)
        state = _run_state("run_compact", "completed", events=[{"type": "node_completed"}])
        state["context"] = {"private": "raw"}
        runtime.store.save(state)
        expected = runtime.store.list_bounded(1)
        with patch.object(executor, "_summarize_run", wraps=executor._summarize_run) as project:
            self.assertEqual(runtime.list_runs(1), expected)
            self.assertEqual(runtime.snapshot_window(1)["items"], expected)
            self.assertEqual(runtime.run_page(1)["items"], expected)
            self.assertEqual(project.call_count, 0)

        # Injected readers can return full states. They keep the same disclosure boundary.
        with patch.object(runtime.store, "list_bounded", return_value=[state]), patch.object(
            runtime.store, "snapshot_window", return_value={"items": [state], "total": 1, "status_counts": {}, "secret": 1}
        ), patch.object(runtime.store, "run_page", return_value={"items": [state], "has_more": False}):
            self.assertEqual(runtime.list_runs(1), expected)
            self.assertEqual(runtime.snapshot_window(1), {"items": expected, "total": 1, "status_counts": {}})
            self.assertEqual(runtime.run_page(1), {"items": expected, "has_more": False})

        class LegacySummaryStore(SqliteRunStore):
            @staticmethod
            def _bounded_run_summary_rows(connection, limit, *, expected_total=None):
                return [state]

        replacement = LegacySummaryStore(self.root, _runtime=runtime.store._runtime)
        runtime.store = replacement
        self.assertEqual(runtime.list_runs(1), expected)
        self.assertEqual(runtime.snapshot_window(1)["items"], expected)

    def test_ticket_claim_and_cancellation_admit_the_run_and_its_ledger_in_one_read(self):
        store = SqliteRunStore(self.root)
        run_id = "run_ledger"
        state = _run_state(run_id, "waiting")
        store.save(state)
        for ledger, action in (
            ("run_executions", lambda: store.claim_execution(run_id, "owner", "ticket", expected_state=state)),
            ("run_cancellations", lambda: store.request_cancellation(run_id)),
        ):
            with self.subTest(ledger=ledger):
                statements = []
                with store._connection() as connection:
                    connection.set_trace_callback(statements.append)
                try:
                    action()
                finally:
                    connection.set_trace_callback(None)
                admission = [sql.lower() for sql in statements if sql.strip().lower().startswith("select")
                             and ("from runs " in sql.lower() or "from " + ledger + " " in sql.lower())]
                self.assertEqual(len(admission), 1, admission)
                self.assertIn("join " + ledger, admission[0])
        self.assertEqual(store.load(run_id)["status"], "cancelled")

    def test_complete_run_listing_keeps_only_current_checkpoint_and_rejects_corruption(self):
        import weakref
        from skill2workflow import storage
        from skill2workflow.executor import LocalExecutor

        class TrackedState(dict):
            pass

        executor = LocalExecutor(self.root)
        ids = [f"run_{i}" for i in range(8)]
        for run_id in reversed(ids):
            executor.store.save(_run_state(run_id, "completed"))
        live, peak = weakref.WeakValueDictionary(), []
        decode = storage._checkpoint_from_row
        def observed(*args, **kwargs):
            state = TrackedState(decode(*args, **kwargs))
            live[state["run_id"]] = state
            peak.append(len(live))
            return state

        with patch.object(storage, "_checkpoint_from_row", side_effect=observed):
            summaries = executor.list_runs()
        self.assertEqual([row["run_id"] for row in summaries], ids)
        self.assertLessEqual(max(peak), 2)
        with executor.store._writer() as db:
            db.execute("update runs set state_json='broken' where run_id=?", (ids[-1],))
        with self.assertRaisesRegex(ValueError, "run state is not valid JSON"):
            executor.list_runs()

    def test_legacy_detail_tail_preserves_index_coercion_while_cursor_pages_require_typed_events(self):
        from tests.support.storage_layout import split_layout
        split_layout(self.root)
        store = SqliteRunStore(self.root)
        self.addCleanup(store._runtime.close)
        rid = "run_legacy"
        events = [{"node_id": 7, "timestamp": None}, {"type": "step", "node_id": "end"}]
        store.save(_run_state(rid, "completed", events=events))
        self.assertEqual(store.get_run_detail_projection(rid, 2)["events"], events)
        self.assertEqual(store.read_event_window(rid, limit=1)[-1], [(2, events[1])])
        with self.assertRaisesRegex(ValueError, "^run event page unavailable$"):
            store.read_event_window(rid, limit=2)

    def test_registry_snapshot_keeps_counts_workflows_and_audit_at_one_commit(self):
        root = self.root / "state"
        writer = SqliteControlStore(root)
        def publish(version):
            writer.publish_workflow_record({**_registry_record(), "version": version}, topology=(2, 1),
                                           audit_event={"type": "workflow_published", "workflow_version": version})
        publish("1")
        reader = SqliteControlStore(root, read_only=True)
        between_reads = before_query(reader._connection, "select record_json from workflow_versions", lambda: publish("2"))
        with patch.object(reader, "_connection", between_reads):
            window = reader.snapshot_window(10)
        self.assertEqual(window["workflow_total"], 1)
        self.assertEqual(window["workflow_status_counts"], {"published": 1})
        self.assertEqual([r["version"] for r in window["workflows"]], ["1"])
        self.assertEqual((window["audit_total"], [e["workflow_version"] for e in window["audit_events"]]), (1, ["1"]))
        self.assertEqual(reader.snapshot_window(10)["workflow_total"], 2)

    def test_sqlite_alias_index_backfills_once_and_preserves_exact_and_ambiguous_resolution(self):
        root = self.root
        store = SqliteControlStore(root)
        records = {
            "wf@1.0.0": {"workflow_id": "wf", "version": "1.0.0", "status": "published",
                         "aliases": ["production"]},
            "wf@2.0.0": {"workflow_id": "wf", "version": "2.0.0", "status": "published",
                         "aliases": ["production", "1.0.0", "testing"]},
        }
        store.save_index(records)
        with store._connection() as connection:
            connection.execute("drop table if exists workflow_alias_index")
        readonly = SqliteControlStore(root, read_only=True)
        self.assertEqual(readonly.resolve_workflow_version("wf", "testing"), "2.0.0")
        with store._connection() as connection:
            self.assertIsNone(connection.execute(
                "select 1 from sqlite_master where name = 'workflow_alias_index'"
            ).fetchone())
        with patch("skill2workflow.storage._sync_workflow_alias_index",
                   side_effect=ValueError("alias backfill interrupted")):
            with self.assertRaisesRegex(ValueError, "alias backfill interrupted"):
                SqliteControlStore(root)
        with store._connection() as connection:
            self.assertIsNone(connection.execute(
                "select 1 from sqlite_master where name = 'workflow_alias_index'"
            ).fetchone())
        upgraded = SqliteControlStore(root)
        self.assertEqual(upgraded.load_index(), records)
        with patch("skill2workflow.storage._decode_sqlite_workflow_record",
                   side_effect=AssertionError("alias index rebuilt again")):
            SqliteControlStore(root)
            self.assertEqual(upgraded.resolve_workflow_version("wf", "1.0.0"), "1.0.0")
        self.assertEqual(upgraded.resolve_workflow_version("wf", "testing"), "2.0.0")
        with self.assertRaisesRegex(ValueError, "workflow alias is ambiguous"):
            upgraded.resolve_workflow_version("wf", "production")
        with upgraded._connection() as connection:
            connection.execute(
                "update workflow_alias_index set record_key = 'wf@1.0.0' where alias = 'testing'"
            )
        with self.assertRaisesRegex(ValueError, "SQLite workflow alias projection is inconsistent"):
            upgraded.resolve_workflow_version("wf", "testing")

    def test_sqlite_exact_precedence_and_alias_lookup_use_one_read_snapshot(self):
        root = self.root
        writer = SqliteControlStore(root)
        writer.save_index({
            "wf@1.0.0": {"workflow_id": "wf", "version": "1.0.0", "status": "published",
                         "aliases": ["production"]},
        })
        reader = SqliteControlStore(root, read_only=True)
        original, changed = reader._connection, []

        @contextmanager
        def connection_with_cutover():
            with original() as connection:
                def cutover(sql):
                    if "from workflow_alias_index a" not in sql or changed:
                        return
                    commit(root)
                    changed.append(True)
                connection.set_trace_callback(cutover)
                yield connection

        with _wal_writer(writer.db_path, _commit_alias_cutover) as commit:
            with patch.object(reader, "_connection", side_effect=connection_with_cutover):
                self.assertEqual(reader.resolve_workflow_version("wf", "production"), "1.0.0")
            self.assertEqual(changed, [True])
            self.assertEqual(reader.resolve_workflow_version("wf", "production"), "production")
    def test_sqlite_deadline_projection_backfills_once_and_follows_state_transitions(self):
        root = self.root
        store = SqliteRunStore(root)
        now = "2026-08-13T00:00:00.000001+00:00"
        # Equal instant across offsets; the future run differs by a microsecond.
        waiting = {"run_id": "run_due", "status": "waiting",
                   "execution": {"workflow_deadline_at": "2026-08-13T08:00:00.000001+08:00"}}
        store.save(waiting)
        store.save({"run_id": "run_later", "status": "waiting",
                    "execution": {"workflow_deadline_at": "2026-08-13T00:00:00.000002+00:00"}})
        store.save({"run_id": "run_failed", "status": "failed", "error_code": "workflow_timeout"})
        with store._connection() as connection:
            connection.execute("drop table if exists run_deadline_index")
        with patch("skill2workflow.storage._sync_workflow_deadline_index",
                   side_effect=ValueError("projection backfill interrupted")):
            with self.assertRaisesRegex(ValueError, "projection backfill interrupted"):
                SqliteRunStore(root)
        with store._connection() as connection:
            self.assertIsNone(connection.execute(
                "select 1 from sqlite_master where name = 'run_deadline_index'"
            ).fetchone())
        upgraded = SqliteRunStore(root)
        self.assertEqual(upgraded.load("run_due"), waiting)
        with patch("skill2workflow.storage._decode_sqlite_run_state",
                   side_effect=AssertionError("projection was backfilled again")):
            SqliteRunStore(root)
        self.assertEqual(upgraded.workflow_timeout_page(10, ""), (["run_failed"], ""))
        expired, = upgraded.expire_waiting_workflow_deadlines(now, limit=1)
        self.assertEqual(expired["run_id"], "run_due")
        self.assertEqual(upgraded.load("run_later")["status"], "waiting")
        self.assertEqual(upgraded.workflow_timeout_page(10, ""), (["run_due", "run_failed"], ""))
        with upgraded._connection() as connection:
            connection.execute("update run_deadline_index set deadline_us = -1 where run_id = 'run_later'")
        self.assertEqual(upgraded.expire_waiting_workflow_deadlines(now), [])
        with patch("skill2workflow.storage._decode_sqlite_run_state",
                   side_effect=AssertionError("future deadline decoded again")):
            self.assertEqual(upgraded.expire_waiting_workflow_deadlines(now), [])
        upgraded.save(dict(upgraded.load("run_later"), status="cancelled"))
        with upgraded._connection() as connection:
            indexed = connection.execute("select run_id from run_deadline_index order by run_id").fetchall()
        self.assertEqual(indexed, [("run_due",), ("run_failed",)])

    def test_oversized_trigger_receipts_are_rejected_before_python_decoding(self):
        store = SqliteControlStore(self.root / 'sqlite')
        store.claim_trigger_idempotency('workflow', 'production', 'key', 'fingerprint')
        for content in ('x' * (MAX_SQLITE_TRIGGER_RESPONSE_BYTES + 1),
                        '界' * (MAX_SQLITE_TRIGGER_RESPONSE_BYTES // 3 + 1),
                        '{}\x00' + 'x' * MAX_SQLITE_TRIGGER_RESPONSE_BYTES,
                        b'x' * (MAX_SQLITE_TRIGGER_RESPONSE_BYTES + 1)):
            with self.subTest(prefix=repr(content[:4])):
                with store._connection() as connection:
                    connection.execute(
                        "update trigger_idempotency set status = 'completed', response_json = ?",
                        (content,),
                    )
                    projected = _select_trigger_idempotency_row(
                        connection, 'workflow', 'production', 'key'
                    )
                    self.assertIsNone(projected[2])
                    self.assertTrue(projected[3])
                for read in (
                    lambda: store.lookup_trigger_idempotency('workflow', 'production', 'key'),
                    lambda: store.claim_trigger_idempotency('workflow', 'production', 'key', 'fingerprint'),
                ):
                    with patch('skill2workflow.storage._decode_sqlite_trigger_response') as decode:
                        with self.assertRaisesRegex(ValueError, 'SQLite trigger response exceeds'):
                            read()
                        decode.assert_not_called()
                with store._connection() as connection:
                    self.assertEqual(connection.execute(
                        'select status, response_json from trigger_idempotency'
                    ).fetchone(), ('completed', content))

    def test_trigger_receipt_at_byte_limit_remains_readable(self):
        store = SqliteControlStore(self.root / 'sqlite')
        store.claim_trigger_idempotency('workflow', 'production', 'key', 'fingerprint')
        prefix, suffix = '{"data":"', '"}'
        content = prefix + 'x' * (MAX_SQLITE_TRIGGER_RESPONSE_BYTES - len(prefix) - len(suffix)) + suffix
        with store._connection() as connection:
            connection.execute(
                "update trigger_idempotency set status = 'completed', response_json = ?", (content,)
            )
        self.assertEqual(store.lookup_trigger_idempotency('workflow', 'production', 'key')['response_json'], content)
        self.assertEqual(store.claim_trigger_idempotency('workflow', 'production', 'key', 'fingerprint')['response_json'], content)

    def test_trigger_idempotency_lookup_never_recreates_removed_database(self):
        root = self.root / 'literal ? # percent%'
        store = SqliteControlStore(root)
        store.db_path.unlink()
        with self.assertRaises(sqlite3.OperationalError):
            store.lookup_trigger_idempotency('workflow', 'production', 'key')
        self.assertFalse(store.db_path.exists())

    def test_trigger_idempotency_lookup_is_read_only_and_does_not_claim(self):
        root = self.root / 'literal ? # percent%'
        store = SqliteControlStore(root)
        self.assertIsNone(store.lookup_trigger_idempotency('workflow', 'production', 'key'))
        with closing(sqlite3.connect(root / 'state.sqlite3')) as connection:
            self.assertEqual(connection.execute('select count(*) from trigger_idempotency').fetchone()[0], 0)
        store.claim_trigger_idempotency('workflow', 'production', 'key', 'fingerprint')
        with closing(sqlite3.connect(root / 'state.sqlite3')) as connection:
            before = connection.execute('select * from trigger_idempotency').fetchone()
        found = store.lookup_trigger_idempotency('workflow', 'production', 'key')
        with closing(sqlite3.connect(root / 'state.sqlite3')) as connection:
            after = connection.execute('select * from trigger_idempotency').fetchone()
        self.assertEqual(found, {'status': 'pending', 'request_fingerprint': 'fingerprint', 'response_json': ''})
        self.assertEqual(after, before)

    def test_sqlite_trigger_response_rejects_oversized_write_before_commit(self):
        store = SqliteControlStore(self.root / "sqlite")
        store.claim_trigger_idempotency(
            "workflow_storage", "1.0.0", "event-001", "fingerprint-001"
        )
        oversized = {"run_id": "x" * MAX_SQLITE_TRIGGER_RESPONSE_BYTES}

        with self.assertRaisesRegex(
            ValueError,
            f"SQLite trigger response exceeds {MAX_SQLITE_TRIGGER_RESPONSE_BYTES} bytes",
        ):
            store.complete_trigger_idempotency(
                "workflow_storage",
                "1.0.0",
                "event-001",
                "fingerprint-001",
                oversized,
            )

        with closing(sqlite3.connect(self.root / "sqlite" / "state.sqlite3")) as connection:
            row = connection.execute(
                "select status, response_json from trigger_idempotency"
            ).fetchone()
        self.assertEqual(row, ("pending", ""))

    def test_sqlite_readers_reject_damaged_documents(self):
        runs = SqliteRunStore(self.root)
        runs.save({"run_id": "run_fixture", "status": "completed", "events": []})
        control = SqliteControlStore(self.root)
        control.save_index({"workflow_registry@1.0.0": _registry_record()})
        key = ("workflow_storage", "1.0.0", "fixture", "fingerprint")
        control.claim_trigger_idempotency(*key)
        readers = (
            ("run state", MAX_SQLITE_RUN_STATE_BYTES, "update runs set state_json = ?", lambda: runs.load("run_fixture")),
            ("workflow record", MAX_SQLITE_WORKFLOW_RECORD_BYTES, "update workflow_versions set record_json = ?", control.load_index),
            ("trigger response", MAX_SQLITE_TRIGGER_RESPONSE_BYTES,
             "update trigger_idempotency set status = 'completed', response_json = ?",
             lambda: control.claim_trigger_idempotency(*key)),
        )
        for kind, limit, update, read in readers:
            for payload, problem in (("x" * (limit + 1), f"exceeds {limit} bytes"),
                                     ("not-json", "is not valid JSON"), ("[]", "must be an object")):
                with self.subTest(document=kind, defect=problem):
                    with control._connection() as db:
                        db.execute(update, (payload,))
                    with self.assertRaisesRegex(ValueError, f"SQLite {kind} {problem}"):
                        read()

    def test_audit_event_writes_reject_oversized_payloads_before_commit(self):
        event = {
            "type": "connector_failed",
            "workflow_id": "workflow_storage",
            "payload": "x" * MAX_AUDIT_EVENT_BYTES,
        }
        json_store = JsonControlStore(self.root / "json")
        sqlite_store = SqliteControlStore(self.root / "sqlite")
        for store in (json_store, sqlite_store):
            with self.assertRaisesRegex(
                ValueError,
                f"audit event exceeds {MAX_AUDIT_EVENT_BYTES} bytes",
            ):
                store.append_audit(event)
        self.assertFalse((self.root / "json" / "audit.log.jsonl").exists())
        self.assertEqual(sqlite_store.list_audit_events(), [])

    def test_audit_event_batch_validates_before_partial_write(self):
        valid = {"type": "run_started", "run_id": "run_batch"}
        oversized = {
            "type": "connector_failed",
            "payload": "x" * MAX_AUDIT_EVENT_BYTES,
        }
        json_store = JsonControlStore(self.root / "json")
        sqlite_store = SqliteControlStore(self.root / "sqlite")
        for store in (json_store, sqlite_store):
            with self.assertRaisesRegex(ValueError, "audit event exceeds"):
                store.append_audit_batch([valid, oversized])
        self.assertEqual(json_store.list_audit_events(), [])
        self.assertEqual(sqlite_store.list_audit_events(), [])

    def test_json_audit_read_rejects_oversized_event_before_decode(self):
        path = self.root / "json" / "audit.log.jsonl"
        path.parent.mkdir(parents=True)
        path.write_bytes(
            b'{"type":"oversized","payload":"'
            + b"x" * MAX_AUDIT_EVENT_BYTES
            + b'"}\n'
        )
        store = JsonControlStore(self.root / "json")
        with self.assertRaisesRegex(
            ValueError,
            f"audit event exceeds {MAX_AUDIT_EVENT_BYTES} bytes",
        ):
            store.list_audit_events()

    def test_sqlite_audit_read_rejects_oversized_event_before_decode(self):
        store = SqliteControlStore(self.root / "sqlite")
        store.append_audit({"type": "run_started", "run_id": "run_read"})
        with store._connection() as connection:
            connection.execute(
                "update audit_events set payload_json = ? where sequence = 1",
                ("x" * (MAX_AUDIT_EVENT_BYTES + 1),),
            )
        with self.assertRaisesRegex(
            ValueError,
            f"audit event exceeds {MAX_AUDIT_EVENT_BYTES} bytes",
        ):
            store.list_audit_events()

    def test_json_run_state_save_rejects_oversized_payload(self):
        store = JsonRunStore(self.root / "json")
        with self.assertRaisesRegex(
            ValueError,
            f"JSON run state exceeds {MAX_JSON_RUN_STATE_BYTES} bytes",
        ):
            store.save(
                {
                    "run_id": "run_oversized_state",
                    "payload": "x" * MAX_JSON_RUN_STATE_BYTES,
                }
            )
        self.assertFalse(
            (self.root / "json" / "runs" / "run_oversized_state.json").exists()
        )

    def test_legacy_json_reads_bound_size_and_detect_link_replacement(self):
        root = self.root
        run = JsonRunStore(root)
        index = JsonControlStore(root)
        documents = (
            (root / "runs/run_fixture.json", "JSON run state", MAX_JSON_RUN_STATE_BYTES, lambda: run.load("run_fixture")),
            (root / "workflows/index.json", "workflow index", MAX_JSON_CONTROL_INDEX_BYTES, index.load_index),
        )
        for path, label, limit, read in documents:
            with self.subTest(document=label):
                too_large = f"{label} exceeds {limit} bytes"
                path.write_bytes(b"x" * (limit + 1))
                with patch("skill2workflow.security.safe_io.os.open") as opened, self.assertRaisesRegex(ValueError, too_large):
                    read()
                opened.assert_not_called()

                path.write_text("{}", encoding="utf-8")
                with patch("skill2workflow.security.safe_io.os.read", return_value=b"x" * (limit + 1)):
                    with self.assertRaisesRegex(ValueError, too_large):
                        read()

                path.unlink()
                replacement = path.with_name("replacement.json")
                replacement.write_text("{}", encoding="utf-8")
                path.symlink_to(replacement)
                with self.assertRaisesRegex(ValueError, "regular non-symlink"):
                    read()

                path.unlink()
                path.write_text("{}", encoding="utf-8")
                real_open = os.open

                def replace_then_open(candidate, *args, path=path, replacement=replacement, real_open=real_open, **kwargs):
                    if Path(candidate) == path and replacement.exists():
                        replacement.replace(path)
                    return real_open(candidate, *args, **kwargs)

                with patch("skill2workflow.security.safe_io.os.open", side_effect=replace_then_open):
                    with self.assertRaisesRegex(ValueError, f"{label} changed while being read"):
                        read()

    def test_sqlite_run_state_save_rejects_oversized_payload(self):
        store = SqliteRunStore(self.root / "sqlite")
        with self.assertRaisesRegex(
            ValueError,
            f"SQLite run state exceeds {MAX_SQLITE_RUN_STATE_BYTES} bytes",
        ):
            store.save(
                {
                    "run_id": "run_oversized_sqlite_state",
                    "payload": "x" * MAX_SQLITE_RUN_STATE_BYTES,
                }
            )
        self.assertEqual(store.count(), 0)

    def test_json_control_index_save_rejects_oversized_payload(self):
        store = JsonControlStore(self.root / "json")
        with self.assertRaisesRegex(
            ValueError,
            f"workflow index exceeds {MAX_JSON_CONTROL_INDEX_BYTES} bytes",
        ):
            store.save_index(
                {
                    "workflow@1.0.0": {
                        "workflow_id": "workflow",
                        "version": "1.0.0",
                        "description": "x" * MAX_JSON_CONTROL_INDEX_BYTES,
                    }
                }
            )
        self.assertFalse(
            (self.root / "json" / "workflows" / "index.json").exists()
        )

    def test_sqlite_workflow_index_rejects_oversized_records_atomically(self):
        store = SqliteControlStore(self.root)
        record = _registry_record()
        oversized = dict(record, version="2.0.0", description="x" * MAX_SQLITE_WORKFLOW_RECORD_BYTES)
        for existing in ({}, {"workflow_registry@1.0.0": record}):
            with self.subTest(existing_records=len(existing)):
                store.save_index(existing)
                with self.assertRaisesRegex(ValueError, f"SQLite workflow record exceeds {MAX_SQLITE_WORKFLOW_RECORD_BYTES} bytes"):
                    store.save_index({**existing, "workflow_registry@2.0.0": oversized})
                self.assertEqual(store.load_index(), existing)

    def test_interrupted_execution_rows_stream_without_fetchall(self):
        store = SqliteRunStore(self.root / "sqlite")
        store.start_execution(
            _run_state("run_stream_interrupted", "running", node='node'),
            owner_id="owner-a",
            execution_id="execution-a",
        )

        with closing(sqlite3.connect(store.db_path)) as raw:
            connection = StreamingConnection(raw, "select e.run_id, r.state_json from run_executions")
            with raw:
                rows = list(_iter_foreign_active_execution_rows(connection, "owner-b"))

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "run_stream_interrupted")

    def test_workflow_records_for_id_stream_without_fetchall(self):
        store = SqliteControlStore(self.root / "control")
        with store._connection() as connection:
            connection.execute(
                """
                insert into workflow_versions (
                    record_key, workflow_id, name, version, status, checksum,
                    artifact, published_at, deprecated_at, record_json
                ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "workflow_stream@1.0.0",
                    "workflow_stream",
                    "stream",
                    "1.0.0",
                    "published",
                    "checksum",
                    "workflows/workflow_stream/1.0.0.json",
                    "2026-08-14T00:00:00Z",
                    "",
                    '{"workflow_id":"workflow_stream","version":"1.0.0"}',
                ),
            )
        with closing(sqlite3.connect(store.db_path)) as raw:
            connection = StreamingConnection(raw, "select record_key, record_json from workflow_versions")
            with raw:
                rows = list(_iter_workflow_records_for_id(connection, "workflow_stream"))

        self.assertEqual(rows[0][0], "workflow_stream@1.0.0")

    def test_interrupted_run_states_stream_without_fetchall(self):
        store = SqliteRunStore(self.root / "sqlite")
        store.save(
            _run_state("run_stream_interrupted_state", "interrupted",
                node='node', events=[{'type': 'run_interrupted'}])
        )
        with closing(sqlite3.connect(store.db_path)) as raw:
            connection = StreamingConnection(raw, "select state_json from runs where status = 'interrupted'")
            with raw:
                rows = list(_iter_interrupted_run_rows(connection))

        self.assertEqual(len(rows), 1)

    def test_run_count_does_not_load_all_states(self):
        stores = [JsonRunStore(self.root / "json"), SqliteRunStore(self.root / "sqlite")]
        for store in stores:
            store.save(
                {
                    "run_id": "run_count",
                    "workflow_id": "workflow_storage",
                    "workflow_version": "0.1.0",
                    "status": "completed",
                    "events": [],
                }
            )
            original_list = store.list
            store.list = lambda: (_ for _ in ()).throw(
                AssertionError("unbounded run read")
            )
            try:
                self.assertEqual(store.count(), 1)
            finally:
                store.list = original_list

    def test_run_windows_are_bounded_and_ordered_by_latest_state_timestamp(self):
        states = [
            {
                "run_id": "run_zeta",
                "status": "completed",
                "events": [{"type": "run_completed", "timestamp": "2026-08-14T00:00:02Z"}],
            },
            {
                "run_id": "run_alpha",
                "status": "failed",
                "events": [{"type": "run_failed", "timestamp": "2026-08-14T00:00:03Z"}],
            },
            {
                "run_id": "run_middle",
                "status": "waiting",
                "events": [{"type": "run_waiting", "timestamp": "2026-08-14T00:00:01Z"}],
            },
        ]

        json_store = JsonRunStore(self.root / "json")
        sqlite_store = SqliteRunStore(self.root / "sqlite")
        for state in states:
            json_store.save(state)
            sqlite_store.save(state)
        with sqlite_store._connection() as connection:
            for state in states:
                timestamp = next(iter(state["events"]))["timestamp"]
                connection.execute(
                    "update runs set updated_at = ? where run_id = ?",
                    (timestamp, state["run_id"]),
                )

        json_window = json_store.snapshot_window(2)
        json_list = json_store.list_bounded(2)
        sqlite_window = sqlite_store.snapshot_window(2)
        sqlite_list = sqlite_store.list_bounded(2)

        expected = ["run_zeta", "run_alpha"]
        self.assertEqual([item["run_id"] for item in json_window["items"]], expected)
        self.assertEqual([item["run_id"] for item in json_list], expected)
        self.assertEqual([item["run_id"] for item in sqlite_window["items"]], expected)
        self.assertEqual([item["run_id"] for item in sqlite_list], expected)
        self.assertEqual(json_window["total"], 3)
        self.assertEqual(sqlite_window["total"], 3)

    def test_run_list_window_rejects_invalid_limits(self):
        stores = [JsonRunStore(self.root / "json"), SqliteRunStore(self.root / "sqlite")]
        for store in stores:
            for limit in (0, -1, 1001, True, "2"):
                with self.assertRaisesRegex(ValueError, "run list limit"):
                    store.list_bounded(limit)

    def test_sqlite_bounded_run_reads_use_compact_summary_projection(self):
        state_dir = self.root
        store = SqliteRunStore(state_dir)
        store.save(
            {
                "run_id": "run_compact_summary",
                "workflow_id": "workflow_storage",
                "workflow_version": "1.0.0",
                "status": "completed",
                "current_node": "end",
                "context": {"large": "payload"},
                "node_results": {"start": {"status": "completed"}},
                "events": [
                    {"type": "run_started", "timestamp": "2026-08-14T00:00:00Z"},
                    {"type": "run_completed", "timestamp": "2026-08-14T00:00:01Z"},
                ],
            }
        )
        with store._connection() as connection:
            connection.execute(
                "update runs set state_json = ? where run_id = ?",
                ("not-json", "run_compact_summary"),
            )

        bounded = store.list_bounded(1)[0]
        window = store.snapshot_window(1)["items"][0]
        page = store.run_page(1)["items"][0]

        for summary in (bounded, window, page):
            self.assertEqual(summary["run_id"], "run_compact_summary")
            self.assertEqual(summary["event_count"], 2)
            self.assertEqual(summary["node_result_count"], 1)
            self.assertNotIn("context", summary)

    def test_audit_tail_limit_filters_before_bounding_for_json_and_sqlite(self):
        events = [
            {
                "type": event_type,
                "workflow_id": "workflow_audit" if index < 4 else "workflow_other",
                "workflow_version": "0.1.0",
                "run_id": "run_audit",
                "timestamp": f"2026-08-14T00:00:{index:02d}Z",
            }
            for index, event_type in enumerate(
                ("run_started", "connector_started", "connector_failed", "run_completed", "run_started")
            )
        ]

        state_dir = self.root
        json_store = JsonControlStore(state_dir / "json")
        sqlite_store = SqliteControlStore(state_dir / "sqlite")
        for event in events:
            json_store.append_audit(event)
            sqlite_store.append_audit(event)

        json_tail = json_store.list_audit_events(
            workflow_id="workflow_audit", limit=2
        )
        sqlite_tail = sqlite_store.list_audit_events(
            workflow_id="workflow_audit", limit=2
        )

        expected = ["connector_failed", "run_completed"]
        self.assertEqual([event["type"] for event in json_tail], expected)
        self.assertEqual([event["type"] for event in sqlite_tail], expected)

    def test_audit_tail_limit_rejects_non_positive_or_oversized_values(self):
        store = SqliteControlStore(self.root)
        for limit in (0, -1, 1001, True, "2"):
            with self.assertRaisesRegex(ValueError, "audit event limit"):
                store.list_audit_events(limit=limit)

    def test_sqlite_run_page_filters_and_returns_stable_cursor_window(self):
        store = SqliteRunStore(self.root)
        for index, status in enumerate(("completed", "failed", "failed")):
            store.save(
                _run_state(f"run_page_{index}", status, workflow='workflow_page' if index < 2 else 'workflow_other')
            )
        page = store.run_page(
            1,
            status="failed",
            workflow_id="workflow_page",
        )

        self.assertEqual(page["total"], 1)
        self.assertEqual(page["status_counts"], {"failed": 1})
        self.assertFalse(page["has_more"])
        self.assertEqual([item["run_id"] for item in page["items"]], ["run_page_1"])
        self.assertEqual(page["next_cursor"], None)

    def test_sqlite_run_page_cursor_continues_without_loading_all_runs(self):
        store = SqliteRunStore(self.root)
        for index in range(3):
            store.save(
                _run_state(f"run_cursor_{index}", "failed", workflow='workflow_cursor')
            )
        first = store.run_page(2, workflow_id="workflow_cursor")
        cursor = first["next_cursor"]
        second = store.run_page(
            2,
            workflow_id="workflow_cursor",
            before_updated_at=cursor["updated_at"],
            before_run_id=cursor["run_id"],
        )

        self.assertEqual(first["total"], 3)
        self.assertTrue(first["has_more"])
        self.assertEqual([item["run_id"] for item in first["items"]], ["run_cursor_1", "run_cursor_2"])
        self.assertEqual([item["run_id"] for item in second["items"]], ["run_cursor_0"])
        self.assertFalse(second["has_more"])

    def test_sqlite_audit_page_filters_and_continues_with_sequence_cursor(self):
        store = SqliteControlStore(self.root)
        for index, event_type in enumerate(("run_started", "connector_failed", "run_completed"), 1):
            store.append_audit(
                {
                    "type": event_type,
                    "workflow_id": "workflow_audit_page",
                    "workflow_version": "0.1.0",
                    "run_id": "run_audit_page",
                    "timestamp": f"2026-08-17T00:00:0{index}Z",
                    "error": "private provider detail" if event_type == "connector_failed" else "",
                }
            )
        first = store.audit_page(2, workflow_id="workflow_audit_page")
        second = store.audit_page(
            2,
            before_sequence=first["next_cursor"],
            workflow_id="workflow_audit_page",
        )
        failed = store.audit_page(2, event_type="connector_failed")

        self.assertEqual(first["total"], 3)
        self.assertTrue(first["has_more"])
        self.assertEqual([item["sequence"] for item in first["items"]], [2, 3])
        self.assertEqual([item["sequence"] for item in second["items"]], [1])
        self.assertFalse(second["has_more"])
        self.assertEqual(failed["total"], 1)
        self.assertEqual(failed["items"][0]["event"]["type"], "connector_failed")

    def test_sqlite_idempotent_audit_repair_is_atomic_across_concurrent_retries(self):
        state_dir = self.root
        stores = [SqliteControlStore(state_dir) for _ in range(2)]
        event = {
            "type": "run_cancel_requested",
            "run_id": "run_atomic_repair",
            "workflow_id": "workflow_storage",
            "workflow_version": "0.1.0",
            "timestamp": "2026-08-14T00:00:00Z",
        }
        threads = [
            threading.Thread(
                target=store.append_audit_batch_if_missing,
                args=([event],),
            )
            for store in stores
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=2)
        persisted = stores[0].list_audit_events()
        integrity = stores[0].verify_audit_integrity()

        self.assertEqual(len(persisted), 1)
        self.assertEqual(persisted[0], event)
        self.assertEqual(integrity["status"], "valid")

    def test_sqlite_stores_close_operation_connections(self):
        fd_dir = _fd_dir()
        if fd_dir is None:
            self.skipTest("open file descriptor directory is unavailable")

        state_dir = self.root
        run_store = SqliteRunStore(state_dir)
        control_store = SqliteControlStore(state_dir)
        baseline = len(os.listdir(fd_dir))

        for index in range(20):
            run_id = f"run_{index}"
            run_store.save(
                _run_state(run_id, "completed",
                    events=[{'type': 'run_completed', 'node_id': 'end', 'timestamp': f'2026-07-07T00:00:{index:02d}Z'}])
            )
            run_store.load(run_id)
            run_store.list()
            control_store.save_index(
                {
                    f"workflow_storage@{index}": {
                        "workflow_id": "workflow_storage",
                        "name": "storage",
                        "version": str(index),
                        "status": "published",
                        "checksum": "abc",
                        "artifact": f"workflows/workflow_storage/{index}.json",
                        "published_at": "2026-07-07T00:00:00Z",
                        "deprecated_at": "",
                    }
                }
            )
            control_store.load_index()
            control_store.append_audit(
                {
                    "type": "workflow_published",
                    "workflow_id": "workflow_storage",
                    "workflow_version": str(index),
                    "timestamp": "2026-07-07T00:00:00Z",
                }
            )
            control_store.list_audit_events()

        after = len(os.listdir(fd_dir))

        self.assertLessEqual(after - baseline, 2)


def _fd_dir():
    for path in ("/proc/self/fd", "/dev/fd"):
        if os.path.isdir(path):
            return path
    return None
