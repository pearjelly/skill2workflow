"""The SQLite snapshot directory is derived from the run ledger across offline operations."""
from contextlib import closing
from hashlib import sha256
import json
import sqlite3
from unittest.mock import patch

from scripts.skill2workflow_testing.service import approval_workflow, linear_workflow
from skill2workflow.backup import create_state_backup, restore_state_backup, verify_state_backup
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.dashboard import build_control_snapshot, build_local_run_page
from skill2workflow.migration import upgrade_state
from skill2workflow.persistence import snapshot_shapes
from skill2workflow.retention import apply_state_retention
from skill2workflow.schedules import RecurringScheduleStore
from skill2workflow.state_layout import SPLIT_STATE_LAYOUT_VERSION, UNIFIED_DATABASE, write_state_layout_marker
from tests.support.sqlite import state_database
from tests.support.state import StateWorkspaceTestCase


def _seed(root, split=False):
    if split:
        write_state_layout_marker(root, layout=SPLIT_STATE_LAYOUT_VERSION)
    with closing(LocalControlPlane(root, storage="sqlite")) as control:
        completed = linear_workflow("workflow_complete", "Complete the run")
        waiting = approval_workflow("workflow_wait", "Await a decision")
        result = []
        for workflow in (completed, waiting):
            control.publish_workflow(workflow)
            run = control.run_published_workflow(workflow["workflow"]["id"], workflow["workflow"]["version"])
            result.append(run["run_id"])
    RecurringScheduleStore(root)
    return result


def _remove_directory(db):
    # Emulate a published historical database that predates the SQLite-only projection.
    triggers = db.execute("""select name from sqlite_schema where type='trigger'
                             and (instr(sql,'run_snapshot_shapes') or instr(sql,'run_snapshot_rows'))""").fetchall()
    for name, in triggers:
        db.execute('drop trigger "' + name.replace('"', '""') + '"')
    db.execute("drop table if exists run_snapshot_rows")
    db.execute("drop table if exists run_snapshot_shapes")


def _directory_ids(root):
    with state_database(root, "runs.sqlite3") as db:
        rows = list(db.execute("select run_id,shape_id from run_snapshot_rows"))
        shapes = {shape_id for shape_id, in db.execute("select shape_id from run_snapshot_shapes")}
    return {run_id for run_id, _ in rows}, shapes == {shape_id for _, shape_id in rows}


class SnapshotBackupTests(StateWorkspaceTestCase):
    def test_restore_and_upgrade_rebuild_pre_directory_state(self):
        for split in (False, True):
            with self.subTest(split=split):
                root = self.root / str(split)
                state, backup, output = root / "original", root / "backup", root / "restored"
                ids = _seed(state, split)
                snapshot = build_control_snapshot(state, max_items=1)
                first_page = build_local_run_page(state, max_items=1)
                with state_database(state, "runs.sqlite3") as db:
                    _remove_directory(db)
                if split:
                    self.assertEqual(upgrade_state(state, output, backup)["status"], "upgraded")
                else:
                    self.assertEqual(create_state_backup(state, backup)["status"], "created")
                    self.assertEqual(restore_state_backup(backup, output)["status"], "restored")
                self.assertEqual(verify_state_backup(backup)["status"], "valid")
                self.assertEqual(build_control_snapshot(output, max_items=1), snapshot)
                self.assertEqual(build_local_run_page(output, max_items=1), first_page)
                self.assertEqual(_directory_ids(output), (set(ids), True))
                with state_database(state, "runs.sqlite3") as db:
                    self.assertIsNone(db.execute("select 1 from sqlite_schema where name='run_snapshot_rows'").fetchone())

    def test_rehashed_false_projection_cannot_be_verified_or_restored(self):
        state, backup = self.root / "state", self.root / "backup"
        _seed(state)
        with patch.object(snapshot_shapes, "validate", wraps=snapshot_shapes.validate) as check:
            create_state_backup(state, backup)
        check.assert_called_once()
        database = backup / UNIFIED_DATABASE
        with closing(sqlite3.connect(database)) as db, db:
            # Simulate damaged content while keeping the shipped table, triggers, indexes and manifest consistent.
            guards = list(db.execute("select name,sql from sqlite_schema where type='trigger' and tbl_name='run_snapshot_shapes'"))
            for name, _ in guards:
                db.execute('drop trigger "' + name.replace('"', '""') + '"')
            db.execute("update run_snapshot_shapes set event_count=event_count+1")
            for _, ddl in guards:
                db.execute(ddl)
        manifest_path = backup / "manifest.json"
        manifest = json.loads(manifest_path.read_bytes())
        member = next(row for row in manifest["files"] if row["path"] == UNIFIED_DATABASE)
        member.update(size_bytes=database.stat().st_size, sha256=sha256(database.read_bytes()).hexdigest())
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "^SQLite snapshot projection is inconsistent$"):
            verify_state_backup(backup)
        with self.assertRaisesRegex(ValueError, "^SQLite snapshot projection is inconsistent$"):
            restore_state_backup(backup, self.root / "restored")
        self.assertFalse((self.root / "restored").exists())

    def test_retention_discards_unreferenced_shapes(self):
        state, retained = self.root / "state", self.root / "retained"
        completed, waiting = _seed(state)
        policy = {"schema_version": "skill2workflow-retention-policy-0.1.0",
                  "retention": {"delete_before": "2099-01-01T00:00:00Z", "terminal_run_statuses": ["completed", "failed"],
                                "terminal_dispatch_statuses": ["completed", "failed", "skipped", "uncertain"]}}
        result = apply_state_retention(state, retained, policy)
        self.assertEqual(result["deleted_terminal_runs"], 1)
        self.assertEqual(_directory_ids(retained), ({waiting}, True))
        self.assertEqual(_directory_ids(state), ({waiting, completed}, True))
        self.assertEqual([row["run_id"] for row in build_control_snapshot(retained, max_items=1)["runs"]], [waiting])

    def test_partial_projection_refused_before_publishing_backup(self):
        state = self.root / "state"
        _seed(state)
        for ddl in ("create table run_snapshot_shapes (shape_id integer primary key)",
                    "create trigger snapshot_shape_orphan after insert on runs begin select 1; end"):
            with self.subTest(ddl=ddl):
                with state_database(state, "runs.sqlite3") as db:
                    _remove_directory(db)
                    db.execute(ddl)
                with self.assertRaisesRegex(ValueError, "^SQLite snapshot projection is inconsistent$"):
                    create_state_backup(state, self.root / "incomplete")
                self.assertFalse((self.root / "incomplete").exists())
