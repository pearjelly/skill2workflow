"""Exercise publication evidence through the offline SQLite boundaries."""
import hashlib
import json
from contextlib import closing

from scripts.skill2workflow_testing.service import linear_workflow
from skill2workflow.backup import create_state_backup, inspect_state_backup_readiness, restore_state_backup, verify_state_backup
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.persistence.json_exchange import export_json, import_json
from skill2workflow.schedules import RecurringScheduleStore
from skill2workflow.state_layout import SPLIT_STATE_LAYOUT_VERSION, write_state_layout_marker
from tests.support.state import StateWorkspaceTestCase


class BackupArtifactIntegrityTests(StateWorkspaceTestCase):
    def workspace(self, root, split):
        if split:
            write_state_layout_marker(root, layout=SPLIT_STATE_LAYOUT_VERSION)
        with closing(LocalControlPlane(root)) as control:
            record = control.publish_workflow(linear_workflow("workflow_archive", "Archive"))
        RecurringScheduleStore(root)
        return record

    def test_archive_and_runtime_require_the_same_unique_document(self):
        for split in (False, True):
            with self.subTest(split=split):
                parent = self.root / str(split)
                source, archive = parent / "source", parent / "archive"
                record = self.workspace(source, split)
                create_state_backup(source, archive)
                for root in (source, archive):
                    path = root / record["artifact"]
                    raw = path.read_bytes().replace(b"{", b'{"workflow": null,', 1)
                    path.write_bytes(raw)
                manifest_path = archive / "manifest.json"
                manifest = json.loads(manifest_path.read_bytes())
                member = next(item for item in manifest["files"] if item["kind"] == "workflow_artifact")
                member.update(size_bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
                manifest_path.write_text(json.dumps(manifest))
                with closing(LocalControlPlane(source)) as control:
                    self.assertEqual(control.inspect_workflow_artifacts()["summary"]["invalid_json"], 1)
                for operation, args in ((inspect_state_backup_readiness, (source,)), (verify_state_backup, (archive,)),
                                        (restore_state_backup, (archive, parent / "restored")), (create_state_backup, (source, parent / "new"))):
                    with self.subTest(operation=operation.__name__):
                        with self.assertRaisesRegex(ValueError, "workflow artifact"):
                            operation(*args)
                        self.assertFalse((parent / "new").exists() or (parent / "restored").exists())

    def test_all_registrations_of_a_shared_file_survive_portable_roundtrip(self):
        source, exchange, destination = (self.root / name for name in ("source", "export", "restored"))
        record = self.workspace(source, False)
        with closing(LocalControlPlane(source)) as control:
            index = control.store.load_index()
            secondary = {**record, "workflow_id": "workflow_alias"}
            index["workflow_alias@0.1.0"] = secondary
            control.store.save_index(index)
        self.assertEqual(inspect_state_backup_readiness(source)["workflow_artifact_count"], 1)
        export_json(source, exchange)
        import_json(exchange, destination)
        with closing(LocalControlPlane(destination)) as control:
            self.assertEqual(control.store.load_index(), index)
            self.assertEqual(control.inspect_workflow_artifacts()["summary"]["healthy"], 2)

    def test_catalog_cannot_discard_a_disagreeing_registration(self):
        for split in (False, True):
            with self.subTest(split=split):
                source = self.root / str(split)
                record = self.workspace(source, split)
                with closing(LocalControlPlane(source)) as control:
                    index = control.store.load_index()
                    index["workflow_second@0.1.0"] = {**record, "workflow_id": "workflow_second", "checksum": "0" * 64}
                    control.store.save_index(index)
                    self.assertEqual(control.inspect_workflow_artifacts()["summary"]["checksum_mismatch"], 1)
                with self.assertRaisesRegex(ValueError, "workflow artifact checksum"):
                    inspect_state_backup_readiness(source)

    def test_verified_backup_seals_workspace_bytes_as_they_leave_the_source(self):
        from skill2workflow.backup import _create_state_backup
        for split in (False, True):
            with self.subTest(split=split):
                parent = self.root / str(split)
                source, archive = parent / "state", parent / "archive"
                self.workspace(source, split)
                (source / "connectors.json").write_bytes(b"[]\n")

                def after_capture(parent=parent):
                    stage, = parent.glob(".archive.tmp-*")
                    (stage / "connectors.json").write_bytes(b"[{}]")

                with self.assertRaisesRegex(ValueError, "checksum mismatch|size mismatch"):
                    _create_state_backup(source, archive, include_workspace_files=True, capture_locked=after_capture)
                self.assertFalse(archive.exists())
                self.assertEqual((source / "connectors.json").read_bytes(), b"[]\n")
