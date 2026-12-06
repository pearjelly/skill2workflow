from contextlib import closing, redirect_stdout
from io import StringIO
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from skill2workflow.cli import main
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.schedules import LocalScheduleStore, RecurringScheduleStore
from tests.test_service import _approval_workflow


class StateExchangeTests(TestCase):
    def test_cli_roundtrip_preserves_receipts_audit_chain_and_run_documents(self):
        with TemporaryDirectory() as tmp:
            source, exchange, restored = [Path(tmp)/n for n in ("source", "json", "restored")]
            control = LocalControlPlane(source, storage="sqlite")
            RecurringScheduleStore(source)
            with closing(sqlite3.connect(control.store.db_path)) as db, db:
                db.execute("drop table recurring_schedule_tombstones")
                db.execute("""create table recurring_schedule_tombstones(
                    deleted_at text not null, schedule_id text primary key)""")
                db.execute("insert into recurring_schedule_tombstones values('2026-01-18T10:00:00Z','retired')")
            schedule = LocalScheduleStore(source).save({"schedule": {"id": "once", "workflow_id": "review",
                                                         "version": "1", "run_at": "2027-01-01T12:00:00Z"}})
            control.publish_workflow(_approval_workflow())
            trigger = {"workflow_id": "workflow_service_approval", "version": "0.1.0", "idempotency_key": "test"}
            expected = control.trigger_workflow(trigger)
            integrity = control.verify_audit_integrity()
            with redirect_stdout(StringIO()):
                self.assertEqual(main(["state", "export-json", "--state-dir", str(source), "--output-dir", str(exchange)]), 0)
                self.assertEqual(main(["state", "import-json", "--state-dir", str(exchange), "--output-dir", str(restored)]), 0)
            reopened = LocalControlPlane(restored, storage="sqlite")
            self.assertEqual(LocalScheduleStore(restored).get_schedule("once"), schedule)
            self.assertEqual(reopened.trigger_workflow(trigger), expected)
            self.assertEqual(reopened.verify_audit_integrity(), integrity)
            self.assertEqual(reopened.get_run(expected["run_id"]), control.get_run(expected["run_id"]))
            self.assertEqual(reopened.inspect_workflow_artifacts()["status"], "clean")
            with closing(sqlite3.connect(reopened.store.db_path)) as db:
                self.assertEqual(db.execute("select schedule_id,deleted_at from recurring_schedule_tombstones").fetchone(),
                                 ("retired", "2026-01-18T10:00:00Z"))
                self.assertEqual(db.execute("select node_count,edge_count from workflow_topology_counts").fetchall(),
                                 [(4, 3)])
                self.assertFalse(db.execute("select name from sqlite_sequence group by name having count(*)>1").fetchall())
            self.assertFalse(list(exchange.rglob("*.sqlite3")))
            encoded = exchange / "state.jsonl"
            from skill2workflow.persistence import snapshot_shapes
            with encoded.open() as handle:
                self.assertTrue(snapshot_shapes.TABLES.isdisjoint(json.loads(handle.readline())[1]))
            with closing(sqlite3.connect(reopened.store.db_path)) as db:
                self.assertTrue(snapshot_shapes.validate(db))
            encoded.write_bytes(encoded.read_bytes().replace(b'"test"', b'"lost"'))
            from skill2workflow.persistence.json_exchange import import_json
            rejected = restored.parent / "rejected"
            with self.assertRaises(ValueError):
                import_json(exchange, rejected)
            self.assertFalse(rejected.exists())

    def test_legacy_document_directory_imports_to_a_new_workspace(self):
        from skill2workflow.persistence.json_exchange import import_json
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy, out = root/"legacy", root/"current"
            (legacy/"runs").mkdir(parents=True)
            current = LocalControlPlane(root/"factory", storage="sqlite")
            state = current.executor.run(_approval_workflow())
            raw = json.dumps(state).encode()
            original = legacy/"runs"/(state["run_id"] + ".json")
            original.write_bytes(raw)
            for selector in ("sqlite", "json"):
                with self.assertRaisesRegex(ValueError, "state import-json"):
                    LocalControlPlane(legacy, storage=selector)
            import_json(legacy, out)
            self.assertEqual(LocalControlPlane(out, storage="sqlite").get_run(state["run_id"]), state)
            self.assertEqual(original.read_bytes(), raw)
            self.assertFalse(list(legacy.glob("*.sqlite3")))
