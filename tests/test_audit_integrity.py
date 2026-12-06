import json
import sqlite3
from scripts.skill2workflow_testing.service import linear_workflow
from tests.support.sqlite import StreamingConnection
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from skill2workflow.backup import create_state_backup, restore_state_backup
from tests.support.cli import invoke_cli
from tests.support.audit import AuditWorkspaceCase
from tests.support.state import published_control
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.schedules import RecurringScheduleStore
from skill2workflow.storage import (
    _append_audit_connection,
    _audit_page_from_connection,
    _rebuild_audit_integrity_connection,
    _verify_audit_integrity_connection,
    verify_audit_integrity,
)


def _seal_batches(test, db, count):
    from skill2workflow.retention import _prune_run_audit
    for batch in range(count):
        run_id = f"run_{batch}"
        for kind in ("run_started", "run_completed"):
            _append_audit_connection(db, {"run_id": run_id, "type": kind})
        test.assertEqual(_prune_run_audit(db, "?", [run_id], "1" * 64), 2)


class AuditIntegrityTests(AuditWorkspaceCase):
    def published(self, state=None):
        return published_control(state or self.state, _workflow())

    def test_retained_chain_verification_streams_receipts_without_per_batch_queries(self):
        from tests.support.storage_layout import split_layout

        for split in (False, True):
            with self.subTest(split=split), TemporaryDirectory() as tmp:
                state = Path(tmp) / "state"
                if split:
                    split_layout(state)
                with closing(LocalControlPlane(state)) as control, closing(sqlite3.connect(control.store.db_path)) as db:
                    _seal_batches(self, db, 12)
                    db.commit()
                    statements = []
                    db.set_trace_callback(statements.append)
                    valid = _verify_audit_integrity_connection(db)
                    db.set_trace_callback(None)
                    self.assertEqual((valid["status"], valid["event_count"]), ("valid", 12))
                    link_reads = [q for q in statements if "from audit_retention_links" in q.lower()]
                    self.assertLessEqual(len(link_reads), 2, link_reads)
                    self.assertFalse(any("count(*) from audit_events" in q.lower() for q in statements))
                    # An untouched late batch must still be inspected. Its malformed commitment
                    # takes priority over an earlier invalid event, with the full source count.
                    db.execute("update audit_events set digest='broken' where sequence=3")
                    db.execute("update audit_retention_links set receipt=3 where sequence=34")
                    invalid = _verify_audit_integrity_connection(db)
                    self.assertEqual((invalid["reason"], invalid["first_invalid_sequence"], invalid["event_count"]),
                                     ("digest_mismatch", 0, 12))

    def test_audit_verification_uses_one_snapshot_across_concurrent_append(self):
        for caller_transaction in (False, True):
            with self.subTest(caller_transaction=caller_transaction), TemporaryDirectory() as tmp:
                state = Path(tmp) / "state"
                control = self.published(state)
                database = state / "state.sqlite3"
                with closing(sqlite3.connect(database)) as setup:
                    self.assertEqual(setup.execute("pragma journal_mode=wal").fetchone()[0], "wal")
                before = control.verify_audit_integrity()
                calls = []

                def append(calls=calls, database=database):
                    with closing(sqlite3.connect(database)) as writer, writer:
                        _append_audit_connection(writer, {"type":"concurrent_event", "timestamp":"2026-01-01T00:00:00Z"})
                    calls.append(True)

                with closing(sqlite3.connect(database)) as reader:
                    if caller_transaction:
                        reader.execute("begin")
                    result = _verify_audit_integrity_connection(_AfterReadConnection(reader, append))
                    self.assertEqual(reader.in_transaction, caller_transaction)
                    if caller_transaction:
                        reader.rollback()
                after = control.verify_audit_integrity()
                self.assertEqual(calls, [True])
                self.assertEqual(result, before)
                self.assertEqual(after["event_count"], before["event_count"] + 1)
                self.assertNotEqual(after["head_digest"], before["head_digest"])

    def test_audit_verification_releases_only_its_own_transaction_on_failure(self):
        for caller_transaction in (False, True):
            with self.subTest(caller_transaction=caller_transaction), TemporaryDirectory() as tmp:
                state = Path(tmp) / "state"
                self.published(state)
                with closing(sqlite3.connect(state / "state.sqlite3")) as reader:
                    if caller_transaction:
                        reader.execute("begin")
                    with self.assertRaisesRegex(RuntimeError, "synthetic read failure"):
                        _verify_audit_integrity_connection(_AfterReadConnection(
                            reader, lambda: (_ for _ in ()).throw(RuntimeError("synthetic read failure"))))
                    self.assertEqual(reader.in_transaction, caller_transaction)
                    if caller_transaction:
                        reader.rollback()

    def test_audit_verification_retains_caller_uncommitted_writes(self):
        control = self.published()
        before = control.verify_audit_integrity()
        with closing(sqlite3.connect(control.store.db_path)) as writer:
            writer.execute("begin immediate")
            _append_audit_connection(writer, {"type":"uncommitted_event"})
            result = _verify_audit_integrity_connection(writer)
            self.assertTrue(writer.in_transaction)
            self.assertEqual(result["status"], "valid")
            self.assertEqual(result["event_count"], before["event_count"] + 1)
            writer.rollback()
        self.assertEqual(control.verify_audit_integrity(), before)

    def test_audit_page_count_and_rows_share_snapshot_during_concurrent_append(self):
        control = self.published()
        database = control.store.db_path
        with closing(sqlite3.connect(database)) as setup:
            self.assertEqual(setup.execute("pragma journal_mode=wal").fetchone()[0], "wal")
        expected = control.audit_page(10)

        def append():
            with closing(sqlite3.connect(database)) as writer, writer:
                _append_audit_connection(writer, {"type":"concurrent_event"})

        with closing(sqlite3.connect(database)) as reader:
            page = _audit_page_from_connection(_AfterReadConnection(reader, append, count=True), 10)
            self.assertFalse(reader.in_transaction)
        self.assertEqual(page, expected)
        self.assertEqual(control.audit_page(10)["total"], expected["total"] + 1)

    def test_readonly_audit_verification_releases_snapshot_without_writing(self):
        control = self.published()
        database = control.store.db_path
        before = database.read_bytes()
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as reader:
            result = _verify_audit_integrity_connection(reader)
            self.assertEqual(result["status"], "valid")
            self.assertFalse(reader.in_transaction)
            with self.assertRaises(sqlite3.OperationalError):
                reader.execute("create table readonly_canary (value integer)")
        self.assertEqual(database.read_bytes(), before)

    def test_readonly_audit_verification_treats_uri_characters_as_literal_path(self):
        for suffix in ("?private", "#fragment", "%25", " space 中文"):
            with self.subTest(suffix=suffix), TemporaryDirectory() as tmp:
                root = Path(tmp)
                control = self.published(root / "state")
                database = root / ("audit" + suffix + ".sqlite3")
                with control.store._connection() as source, closing(sqlite3.connect(database)) as target:
                    source.backup(target)
                result = verify_audit_integrity(database)
                self.assertEqual(result["status"], "valid")
                self.assertFalse((root / "audit").exists())

    def test_missing_literal_path_never_opens_or_creates_uri_truncated_database(self):
        for suffix in ("?private", "#fragment", "%25"):
            with self.subTest(suffix=suffix), TemporaryDirectory() as tmp:
                root = Path(tmp)
                control = self.published(root / "state")
                decoy = root / "audit"
                with control.store._connection() as source, closing(sqlite3.connect(decoy)) as target:
                    source.backup(target)
                before = decoy.read_bytes()
                missing = root / ("audit" + suffix)
                with self.assertRaises(sqlite3.OperationalError):
                    verify_audit_integrity(missing)
                self.assertFalse(missing.exists())
                self.assertEqual(decoy.read_bytes(), before)
                self.assertEqual(set(root.iterdir()), {root / "state", decoy})

    def test_sqlite_audit_chain_is_valid_and_detects_payload_tampering(self):
        control = self.published()
        control.run_published_workflow("workflow_audit_integrity", "0.1.0")

        valid = control.verify_audit_integrity()
        with closing(sqlite3.connect(control.store.db_path)) as connection, connection:
            payload = json.loads(
                connection.execute(
                    "select payload_json from audit_events where sequence = 2"
                ).fetchone()[0]
            )
            payload["tampered"] = True
            connection.execute(
                "update audit_events set payload_json = ? where sequence = 2",
                (json.dumps(payload),),
            )
        invalid = LocalControlPlane(self.state, storage="sqlite").verify_audit_integrity()

        self.assertEqual(valid["status"], "valid")
        self.assertEqual(valid["algorithm"], "sha256-chain-v1")
        self.assertEqual(valid["event_count"], 4)
        self.assertEqual(len(valid["head_digest"]), 64)
        self.assertEqual(invalid["status"], "invalid")
        self.assertEqual(invalid["first_invalid_sequence"], 2)
        self.assertEqual(invalid["reason"], "digest_mismatch")
        self.assertNotIn("tampered", json.dumps(invalid))

    def test_audit_chain_survives_verified_backup_restore(self):
        control = self.published()
        control.run_published_workflow("workflow_audit_integrity", "0.1.0")
        RecurringScheduleStore(self.state)
        backup_dir = self.root / "backup"
        restored_dir = self.root / "restored"

        create_state_backup(self.state, backup_dir)
        restore_state_backup(backup_dir, restored_dir)
        result = LocalControlPlane(restored_dir, storage="sqlite").verify_audit_integrity()

        self.assertEqual(result["status"], "valid")
        self.assertEqual(result["event_count"], 4)

    def test_opening_legacy_sqlite_audit_rows_adds_integrity_columns(self):
        control = self.published()
        with closing(sqlite3.connect(control.store.db_path)) as connection, connection:
            rows = connection.execute(
                """
                select sequence, event_type, workflow_id, workflow_version,
                       run_id, timestamp, payload_json
                from audit_events order by sequence
                """
            ).fetchall()
            connection.execute("alter table audit_events rename to audit_events_current")
            connection.execute(
                """
                create table audit_events (
                    sequence integer primary key autoincrement,
                    event_type text not null,
                    workflow_id text not null,
                    workflow_version text not null,
                    run_id text not null,
                    timestamp text not null,
                    payload_json text not null
                )
                """
            )
            connection.executemany(
                "insert into audit_events values (?, ?, ?, ?, ?, ?, ?)", rows
            )
            connection.execute("drop table audit_events_current")
        migrated = LocalControlPlane(self.state, storage="sqlite")
        result = migrated.verify_audit_integrity()
        with closing(sqlite3.connect(control.store.db_path)) as connection:
            columns = {
                row[1]
                for row in connection.execute("pragma table_info(audit_events)").fetchall()
            }

        self.assertEqual(result["status"], "valid")
        self.assertEqual(result["event_count"], 1)
        self.assertIn("prev_digest", columns)
        self.assertIn("digest", columns)

    def test_audit_verify_cli_is_compact_and_fails_closed(self):
        control = self.published()
        output = invoke_cli("audit-verify", "--state-dir", control.store.db_path.parent, "--storage", "sqlite").checked_stdout(self)
        self.assertEqual(json.loads(output)["status"], "valid")
        self.assertNotIn("workflow_audit_integrity", output)

    def test_backup_rejects_a_tampered_current_audit_chain(self):
        control = self.published()
        RecurringScheduleStore(self.state)
        with closing(sqlite3.connect(control.store.db_path)) as connection, connection:
            connection.execute(
                "update audit_events set payload_json = ? where sequence = 1",
                (json.dumps({"type": "tampered"}),),
            )

        with self.assertRaisesRegex(ValueError, "audit integrity"):
            create_state_backup(self.state, self.root / "backup")

    def test_audit_verification_detects_denormalized_column_tampering(self):
        control = self.published()
        with closing(sqlite3.connect(control.store.db_path)) as connection, connection:
            connection.execute(
                "update audit_events set event_type = 'tampered' where sequence = 1"
            )
        result = LocalControlPlane(self.state, storage="sqlite").verify_audit_integrity()

        self.assertEqual(result["status"], "invalid")
        self.assertEqual(result["reason"], "column_mismatch")

    def test_audit_chain_verification_and_rebuild_stream_event_rows(self):
        control = self.published()

        with closing(sqlite3.connect(control.store.db_path)) as raw:
            connection = StreamingConnection(raw, "from audit_events order by sequence")
            with raw:
                _rebuild_audit_integrity_connection(connection)
                result = _verify_audit_integrity_connection(connection)

        self.assertEqual(result["status"], "valid")
        self.assertEqual(result["event_count"], 1)


class _AfterReadConnection:
    def __init__(self, connection, callback, *, count=False):
        self._connection = connection
        self._callback = callback
        self.match = "select count(*) from audit_events" if count else "select 1 from sqlite_schema"

    def execute(self, query, parameters=()):
        cursor = self._connection.execute(query, parameters)
        if query.lower().startswith(self.match):
            self._callback()
        return cursor

    def __getattr__(self, name):
        return getattr(self._connection, name)


def _workflow():
    return linear_workflow('workflow_audit_integrity', 'Audit integrity')
