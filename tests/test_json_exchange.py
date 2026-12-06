from contextlib import closing, redirect_stdout
from io import StringIO
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.cli import main
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.schedules import LocalScheduleRunner, LocalScheduleStore, RecurringScheduleStore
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

    def test_export_keeps_one_shot_schedule_and_execution_at_the_same_checkpoint(self):
        from skill2workflow.persistence import json_exchange
        with TemporaryDirectory() as tmp:
            source, exchange, restored = (Path(tmp) / name for name in ("source", "exchange", "restored"))
            runner = LocalScheduleRunner(source)
            runner.control_plane.publish_workflow(_approval_workflow())
            due = "2027-01-01T12:00:00Z"
            schedule = runner.add_schedule({"schedule": {"id": "once", "workflow_id": "workflow_service_approval",
                                                         "version": "0.1.0", "run_at": due}})
            tables = json_exchange._tables

            def dispatch_after_database_snapshot(db):
                # The export is enumerating its sealed database. Commit real work on the live source.
                self.assertEqual(runner.run_due(due)["count"], 1)
                return tables(db)

            with patch.object(json_exchange, "_tables", dispatch_after_database_snapshot):
                json_exchange.export_json(source, exchange)
            self.assertEqual(runner.get_schedule("once")["schedule"]["status"], "completed")
            json_exchange.import_json(exchange, restored)
            reopened = LocalScheduleRunner(restored)
            self.assertEqual(reopened.control_plane.list_runs(), [])
            self.assertEqual(reopened.get_schedule("once"), schedule)
            self.assertEqual(reopened.run_due(due)["count"], 1)
            self.assertEqual(len(reopened.control_plane.list_runs()), 1)

    def test_export_refuses_a_linked_schedule_without_installing_a_partial_exchange(self):
        from skill2workflow.persistence import json_exchange
        with TemporaryDirectory() as tmp:
            source, output = Path(tmp) / "source", Path(tmp) / "export"
            runner = LocalScheduleRunner(source)
            schedule = runner.add_schedule({"schedule": {"id": "once", "workflow_id": "review",
                                                         "version": "1", "run_at": "2027-01-01T12:00:00Z"}})
            path = source / "schedules" / "once.json"
            target = Path(tmp) / "linked.json"
            path.rename(target)
            path.symlink_to(target)
            self.assertEqual(runner.get_schedule("once"), schedule)
            with self.assertRaises((ValueError, OSError)):
                json_exchange.export_json(source, output)
            self.assertFalse(output.exists())
            self.assertTrue(path.is_symlink())
            self.assertEqual(json.loads(target.read_bytes()), schedule)

    def test_legacy_audit_import_streams_bounded_transactions_and_preserves_source(self):
        from skill2workflow.api.identity import bound_identity
        from skill2workflow.persistence.json_exchange import import_json

        with TemporaryDirectory() as tmp:
            source, target = Path(tmp)/"legacy", Path(tmp)/"restored"
            source.mkdir()
            audit = source/"audit.log.jsonl"
            raw = b"".join(json.dumps({"type": "observed", "index": i}).encode() + b"\r\n" for i in range(257))
            audit.write_bytes(raw)
            heads = []
            connect = sqlite3.connect

            def traced(*args, **kwargs):
                db = connect(*args, **kwargs)
                db.set_trace_callback(lambda statement: heads.append(1) if statement.startswith(
                    "select digest from audit_events order by sequence desc limit 1") else None)
                return db

            with patch.object(sqlite3, "connect", traced), bound_identity(actor_id="import-operator"):
                import_json(source, target)
            self.assertGreater(len(heads), 1)
            self.assertLess(len(heads), 10)
            with closing(LocalControlPlane(target)) as restored:
                self.assertEqual(restored.verify_audit_integrity()["event_count"], 257)
                events = restored.store.list_audit_events(limit=257)
                self.assertEqual([e["index"] for e in events], list(range(257)))
                self.assertTrue(all(e["actor_id"] == "import-operator" for e in events))
            self.assertEqual(audit.read_bytes(), raw)
            self.assertEqual(list(source.iterdir()), [audit])

    def test_rejected_legacy_audit_after_a_batch_keeps_the_first_error_and_source(self):
        from skill2workflow.persistence.json_exchange import import_json

        with TemporaryDirectory() as tmp:
            source, target = Path(tmp)/"legacy", Path(tmp)/"restored"
            source.mkdir()
            audit = source/"audit.log.jsonl"
            raw = b'{"type":"old"}\n' * 128 + b'{"type":"bad","value":"\\udc00"}\n{'
            audit.write_bytes(raw)
            with self.assertRaisesRegex(ValueError, "audit event is not JSON serializable"):
                import_json(source, target)
            self.assertEqual(audit.read_bytes(), raw)
            self.assertFalse(target.exists())
            self.assertEqual(list(Path(tmp).iterdir()), [source])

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
            shown = StringIO()
            with redirect_stdout(shown):
                self.assertEqual(main(["show", state["run_id"], "--storage", "json", "--state-dir", str(legacy)]), 0)
            self.assertEqual(json.loads(shown.getvalue()), state)
            self.assertEqual(sorted(path.name for path in legacy.iterdir()), ["runs"])
            for selector in ("sqlite", "json"):
                with self.assertRaisesRegex(ValueError, "state import-json"):
                    LocalControlPlane(legacy, storage=selector)
            import_json(legacy, out)
            self.assertEqual(LocalControlPlane(out, storage="sqlite").get_run(state["run_id"]), state)
            (out / "runs").mkdir()
            (out / "runs" / original.name).write_text(json.dumps({**state, "status": "failed"}), encoding="utf-8")
            shown = StringIO()
            with redirect_stdout(shown):
                self.assertEqual(main(["show", state["run_id"], "--storage", "json", "--state-dir", str(out)]), 0)
            self.assertEqual(json.loads(shown.getvalue()), state)
            self.assertEqual(original.read_bytes(), raw)
            self.assertFalse(list(legacy.glob("*.sqlite3")))
