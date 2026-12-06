import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.backup import create_state_backup, restore_state_backup, verify_state_backup
from skill2workflow.backup import _backup_database, _validate_runtime_state
from skill2workflow._directory_publish import publish_directory
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.migration import _merge_split_state, inspect_state_upgrade, upgrade_state
from skill2workflow.state_layout import (
    CURRENT_STATE_LAYOUT_VERSION,
    LEGACY_STATE_LAYOUT_VERSION,
    SPLIT_STATE_LAYOUT_VERSION,
    MAX_STATE_LAYOUT_MARKER_BYTES,
    STATE_LAYOUT_MARKER,
    ensure_service_state_layout,
    inspect_state_layout,
    write_state_layout_marker,
    mark_service_state_initialized,
    validate_current_state_marker,
)

from tests.support.file_races import mutate_on_open


class StateMigrationTests(TestCase):
    def test_upgrade_preserves_one_shot_state_and_connector_inventory_bytes(self):
        self._assert_workspace_files_preserved()

    def test_upgrade_preserves_workspace_files_without_directory_descriptors(self):
        with patch("skill2workflow.persistence.json_exchange._DIRECTORY_FDS", False):
            self._assert_workspace_files_preserved()

    def _assert_workspace_files_preserved(self):
        from skill2workflow.schedules import LocalScheduleRunner

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output, backup = root / "old", root / "new", root / "backup"
            _populate_state(source, split=True)
            runner = LocalScheduleRunner(source, storage="sqlite")
            for key, when, enabled in (("done", "2000", True), ("later", "2099", True), ("off", "2000", False)):
                runner.add_schedule({"schedule": {"id": key, "workflow_id": "workflow_upgrade", "version": "0.1.0",
                                                  "run_at": when + "-01-01T00:00:00Z", "enabled": enabled}})
            runner.run_due("2001-01-01T00:00:00Z")
            inventory = [{"id": "fixture_inventory"}]
            (source / "connectors.json").write_text(json.dumps(inventory, indent=4) + "\n")
            (source / "schedules" / "unrelated.txt").write_text("unrelated")
            members = [Path("connectors.json"), *(path.relative_to(source) for path in (source / "schedules").glob("*.json"))]
            expected = {name: (source / name).read_bytes() for name in members}
            self.assertEqual(upgrade_state(source, output, backup)["status"], "upgraded")
            for name, raw in expected.items():
                with self.subTest(name=name):
                    self.assertEqual((output / name).read_bytes(), raw)
                    self.assertEqual((source / name).read_bytes(), raw)
                    self.assertEqual((output / name).stat().st_mode & 0o777, 0o600)
                    self.assertFalse((backup / name).exists())
            self.assertEqual(verify_state_backup(backup)["status"], "valid")
            self.assertFalse((output / "schedules" / "unrelated.txt").exists())
            upgraded = LocalScheduleRunner(output, storage="sqlite")
            self.assertEqual(upgraded.store.list_schedules(), runner.store.list_schedules())
            self.assertEqual(upgraded.control_plane.list_connectors(), inventory)
            self.assertEqual([doc["schedule"]["id"] for doc in upgraded.list_due_schedules("2100-01-01T00:00:00Z")],
                             ["later"])

    def test_upgrade_rejects_unsafe_workspace_files(self):
        from skill2workflow.schedules import MAX_SCHEDULE_FILE_BYTES

        for kind in ("linked directory", "invalid linked file", "dangling", "directory target", "replaced id", "oversized",
                     "linked inventory", "non-UTF8 inventory", "overflow inventory", "NaN inventory"):
            with self.subTest(kind=kind), TemporaryDirectory() as tmp:
                root = Path(tmp)
                source, output = root / "old", root / "new"
                _populate_state(source, split=True)
                directory, external = source / "schedules", root / "external"
                external.mkdir()
                if kind == "linked inventory":
                    (external / "inventory").write_text("[]")
                    (source / "connectors.json").symlink_to(external / "inventory")
                elif kind == "non-UTF8 inventory":
                    (source / "connectors.json").write_bytes("[]".encode("utf-16"))
                elif kind in ("overflow inventory", "NaN inventory"):
                    (source / "connectors.json").write_text("[1e400]" if kind == "overflow inventory" else "[NaN]")
                elif kind == "linked directory":
                    directory.symlink_to(external, target_is_directory=True)
                else:
                    directory.mkdir(exist_ok=True)
                    path = directory / "planned.json"
                    if kind == "dangling":
                        path.symlink_to(external / "missing")
                    elif kind == "directory target":
                        path.symlink_to(external, target_is_directory=True)
                    elif kind == "invalid linked file":
                        (external / "fixture").write_text("private")
                        path.symlink_to(external / "fixture")
                    elif kind == "oversized":
                        with path.open("wb") as stream:
                            stream.truncate(MAX_SCHEDULE_FILE_BYTES + 1)
                    else:
                        path.write_text(json.dumps({"schedule": {"id": "other", "workflow_id": "workflow_upgrade",
                                                                "version": "0.1.0", "run_at": "2099-01-01T00:00:00Z"}}))
                with self.assertRaises(ValueError):
                    upgrade_state(source, output, root / "backup")
                self.assertFalse(output.exists())

    def test_upgrade_materializes_linked_one_shot_without_rewriting_old_target(self):
        from skill2workflow.persistence.json_exchange import export_json, import_json
        from skill2workflow.schedules import LocalScheduleRunner

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "old", root / "new"
            _populate_state(source, split=True)
            runner = LocalScheduleRunner(source, storage="sqlite")
            link, target = source / "schedules" / "once.json", root / "original-target"
            target.touch(mode=0o600)
            link.symlink_to(os.path.relpath(target, link.parent))
            runner.add_schedule({"schedule": {"id": "once", "workflow_id": "workflow_upgrade", "version": "0.1.0",
                                              "run_at": "2000-01-01T00:00:00Z"}})
            original = target.read_bytes()
            self.assertEqual(runner.get_schedule("once")["schedule"]["status"], "pending")
            upgrade_state(source, output, root / "backup")
            copied = output / "schedules" / "once.json"
            self.assertFalse(copied.is_symlink())
            self.assertFalse(copied.samefile(target))
            self.assertEqual(copied.stat().st_mode & 0o777, 0o600)
            self.assertEqual(copied.read_bytes(), original)
            new_runner = LocalScheduleRunner(output, storage="sqlite")
            new_runner.run_due("2001-01-01T00:00:00Z")
            self.assertEqual(new_runner.get_schedule("once")["schedule"]["status"], "completed")
            self.assertTrue(link.is_symlink())
            self.assertEqual(target.read_bytes(), original)

            # File links are a local schedule compatibility rule. JSON interchange
            # still denies linked files during both legacy import and export.
            copied.unlink()
            copied.symlink_to(target)
            for operation, state, destination in ((import_json, source, root / "import"),
                                                   (export_json, output, root / "export")):
                with self.subTest(operation=operation.__name__), self.assertRaisesRegex(ValueError, "non-symlink"):
                    operation(state, destination)
                self.assertFalse(destination.exists())

    def test_upgrade_rejects_a_schedule_link_switched_mid_read(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "old", root / "new"
            _populate_state(source, split=True)
            schedule_dir = source / "schedules"
            schedule_dir.mkdir()
            link, target, replacement = schedule_dir / "once.json", root / "first", root / "second"
            target.write_text(json.dumps({"schedule": {"id": "once", "workflow_id": "workflow_upgrade",
                                                      "version": "0.1.0", "run_at": "2099-01-01T00:00:00Z"}}))
            replacement.write_bytes(target.read_bytes())
            link.symlink_to(target)
            observed = target.stat()
            read = os.read

            def switch_target(fd, size):
                data = read(fd, size)
                if data and os.path.samestat(os.fstat(fd), observed):
                    link.unlink()
                    link.symlink_to(replacement)
                return data

            with patch("skill2workflow.security.safe_io.os.read", switch_target):
                with self.assertRaisesRegex(ValueError, "schedule file changed while being read"):
                    upgrade_state(source, output, root / "backup")
            self.assertTrue(link.samefile(replacement))
            self.assertFalse(output.exists())

    def test_upgrade_excludes_scheduler_writers_while_reading_one_shot_files(self):
        from skill2workflow.persistence import json_exchange
        from skill2workflow.schedules import LocalScheduleRunner

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "old"
            _populate_state(source, split=True)
            LocalScheduleRunner(source, storage="sqlite").add_schedule({
                "schedule": {"id": "once", "workflow_id": "workflow_upgrade", "version": "0.1.0",
                             "run_at": "2099-01-01T00:00:00Z"},
            })
            read = json_exchange.read_stable_regular_file
            blocked = []

            def attempt_concurrent_writer(path, **options):
                if options["label"] == "schedule file":
                    with closing(sqlite3.connect(source / "scheduler.sqlite3", timeout=0)) as writer:
                        with self.assertRaisesRegex(sqlite3.OperationalError, "database is locked"):
                            writer.execute("begin immediate")
                        blocked.append(True)
                return read(path, **options)

            with patch.object(json_exchange, "read_stable_regular_file", attempt_concurrent_writer):
                upgrade_state(source, root / "new", root / "backup")
            self.assertTrue(blocked)

    def test_upgrade_does_not_replace_destination_created_after_verification(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output, backup = root / "legacy", root / "upgraded", root / "backup"
            _populate_state(source, split=True)
            (source / STATE_LAYOUT_MARKER).unlink()
            before = _database_bytes(source)
            inodes = []

            def concurrent_publish(stage, destination, label):
                validate.assert_called_once_with(stage, expected_layout=CURRENT_STATE_LAYOUT_VERSION)
                output.mkdir()
                inodes.append(output.stat().st_ino)
                publish_directory(stage, destination, label)

            with patch("skill2workflow.migration._validate_runtime_state", wraps=_validate_runtime_state) as validate, \
                    patch("skill2workflow.migration.publish_directory", concurrent_publish):
                with self.assertRaisesRegex(ValueError, "upgrade output directory must not already exist"):
                    upgrade_state(source, output, backup)

            self.assertEqual(inodes, [output.stat().st_ino])
            self.assertEqual(list(output.iterdir()), [])
            self.assertEqual(set(root.iterdir()), {source, output, backup})
            self.assertEqual(_database_bytes(source), before)
            self.assertFalse((source / STATE_LAYOUT_MARKER).exists())
            self.assertEqual(verify_state_backup(backup)["status"], "valid")

    def test_fresh_sqlite_state_is_explicitly_versioned(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            LocalControlPlane(state_dir, storage="sqlite")

            marker = json.loads((state_dir / STATE_LAYOUT_MARKER).read_text(encoding="utf-8"))
            state_mode = state_dir.stat().st_mode & 0o777

        self.assertEqual(marker["state_layout_version"], CURRENT_STATE_LAYOUT_VERSION)
        self.assertEqual(state_mode, 0o700)

    def test_database_seen_during_initialization_uses_the_published_marker(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            database = root / "control.sqlite3"
            exists = Path.exists

            def exists_while_initializing(path):
                if path == database and not exists(database):
                    write_state_layout_marker(root)
                    database.touch()
                return exists(path)

            with patch.object(Path, "exists", exists_while_initializing):
                self.assertEqual(inspect_state_layout(root), CURRENT_STATE_LAYOUT_VERSION)

    def test_concurrent_fresh_sqlite_initialization_never_reads_partial_marker(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            failures = []

            def initialize():
                try:
                    LocalControlPlane(state_dir, storage="sqlite")
                except BaseException as error:
                    failures.append(error)

            threads = [threading.Thread(target=initialize) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=5)

            self.assertFalse(any(thread.is_alive() for thread in threads))
            marker = validate_current_state_marker(state_dir)

        self.assertEqual(failures, [])
        self.assertEqual(marker["state_layout_version"], CURRENT_STATE_LAYOUT_VERSION)

    def test_runtime_rejects_legacy_and_future_state_without_mutating_it(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy = root / "legacy"
            _populate_state(legacy, split=True)
            (legacy / STATE_LAYOUT_MARKER).unlink()
            before = _database_bytes(legacy)

            with self.assertRaisesRegex(ValueError, "state-upgrade"):
                LocalControlPlane(legacy, storage="sqlite")
            self.assertEqual(_database_bytes(legacy), before)

            future = root / "future"
            _populate_state(future)
            marker_path = future / STATE_LAYOUT_MARKER
            marker = json.loads(marker_path.read_text(encoding="utf-8"))
            marker["state_layout_version"] = "skill2workflow-sqlite-layout-99.0.0"
            marker_path.write_text(json.dumps(marker), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unsupported state layout"):
                LocalControlPlane(future, storage="sqlite")
            marker["state_layout_version"] = CURRENT_STATE_LAYOUT_VERSION
            ambiguous = '{"service_initialized":true,' + json.dumps(marker)[1:]
            marker_path.write_text(ambiguous, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "duplicate"):
                mark_service_state_initialized(future)
            self.assertEqual(marker_path.read_text(), ambiguous)

    def test_inspect_and_upgrade_copy_legacy_state_with_required_backup(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "legacy"
            expected = _populate_state(source, split=True)
            (source / STATE_LAYOUT_MARKER).unlink()
            before = _database_bytes(source)
            output = root / "upgraded"
            backup = root / "pre-upgrade-backup"

            plan = inspect_state_upgrade(source)
            with patch("skill2workflow.backup._backup_database", wraps=_backup_database) as copy_database:
                result = upgrade_state(source, output, backup)

            self.assertEqual([call.args[0].parent for call in copy_database.call_args_list], [source.resolve()] * 3)
            self.assertEqual(plan["status"], "upgrade_required")
            self.assertEqual(plan["source_layout_version"], LEGACY_STATE_LAYOUT_VERSION)
            self.assertEqual(plan["target_layout_version"], CURRENT_STATE_LAYOUT_VERSION)
            self.assertEqual(result["status"], "upgraded")
            self.assertEqual(_database_bytes(source), before)
            self.assertFalse((source / STATE_LAYOUT_MARKER).exists())
            self.assertTrue((output / STATE_LAYOUT_MARKER).is_file())
            self.assertEqual(verify_state_backup(backup)["status"], "valid")
            self.assertEqual(
                verify_state_backup(backup)["state_layout_version"],
                LEGACY_STATE_LAYOUT_VERSION,
            )
            restored = LocalControlPlane(output, storage="sqlite")
            self.assertEqual(restored.get_workflow("workflow_upgrade", "0.1.0"), expected)
            self.assertEqual(len(restored.list_runs()), 1)

    def test_upgrade_refuses_current_state_existing_outputs_and_active_lease(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            current = root / "current"
            _populate_state(current)
            with self.assertRaisesRegex(ValueError, "already current"):
                upgrade_state(current, root / "unused", root / "unused-backup")

            legacy = root / "legacy"
            _populate_state(legacy, split=True)
            (legacy / STATE_LAYOUT_MARKER).unlink()
            existing = root / "existing"
            existing.mkdir()
            with self.assertRaisesRegex(ValueError, "must not already exist"):
                upgrade_state(legacy, existing, root / "backup-a")
            with self.assertRaisesRegex(ValueError, "must not already exist"):
                upgrade_state(legacy, root / "output-a", existing)

            with closing(sqlite3.connect(legacy / "scheduler.sqlite3")) as connection, connection:
                connection.execute(
                    "insert into scheduler_leases (lease_name, owner_id, expires_at) values (?, ?, ?)",
                    ("recurring-dispatcher", "active", 4_000_000_000),
                )
                connection.commit()
            with self.assertRaisesRegex(ValueError, "active scheduler lease"):
                inspect_state_upgrade(legacy)
            with self.assertRaisesRegex(ValueError, "active scheduler lease"):
                upgrade_state(legacy, root / "output-b", root / "backup-b")

        self.assertFalse((root / "output-b").exists())
        self.assertFalse((root / "backup-b").exists())

    def test_preflight_rejects_incomplete_or_incompatible_legacy_state(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            incomplete = root / "incomplete"
            _populate_state(incomplete, split=True)
            (incomplete / STATE_LAYOUT_MARKER).unlink()
            (incomplete / "control.sqlite3").unlink()
            with self.assertRaisesRegex(ValueError, "SQLite database is missing"):
                inspect_state_upgrade(incomplete)

            incompatible = root / "incompatible"
            _populate_state(incompatible, split=True)
            (incompatible / STATE_LAYOUT_MARKER).unlink()
            with closing(sqlite3.connect(incompatible / "runs.sqlite3")) as connection, connection:
                connection.execute("alter table runs add column unexpected text")
                connection.commit()
            with self.assertRaisesRegex(ValueError, "incompatible layout"):
                inspect_state_upgrade(incompatible)

    def test_legacy_scheduler_synthesis_supports_literal_uri_characters(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "legacy?state"
            _populate_state(source, split=True)
            (source / STATE_LAYOUT_MARKER).unlink()
            (source / "scheduler.sqlite3").unlink()
            backup = root / "backup#snapshot"
            created = create_state_backup(source, backup)
            self.assertTrue(created["scheduler_database_synthesized"])
            self.assertEqual(verify_state_backup(backup)["status"], "valid")
            self.assertEqual(set(root.iterdir()), {source, backup})

    def test_upgrade_synthesizes_scheduler_for_released_legacy_two_database_state(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "legacy-v0.1.0"
            expected = _populate_state(source, split=True)
            (source / STATE_LAYOUT_MARKER).unlink()
            (source / "scheduler.sqlite3").unlink()
            output = root / "upgraded"
            backup = root / "pre-upgrade-backup"

            plan = inspect_state_upgrade(source)
            result = upgrade_state(source, output, backup)
            manifest = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))

            self.assertTrue(plan["scheduler_database_synthesized"])
            self.assertTrue(result["scheduler_database_synthesized"])
            self.assertTrue(manifest["scheduler_database_synthesized"])
            self.assertFalse((source / "scheduler.sqlite3").exists())
            self.assertTrue((output / "state.sqlite3").is_file())
            restored = LocalControlPlane(output, storage="sqlite")
            self.assertEqual(restored.get_workflow("workflow_upgrade", "0.1.0"), expected)
            from skill2workflow.schedules import RecurringScheduleStore

            self.assertEqual(RecurringScheduleStore(output).list(), [])

    def test_current_marker_must_remain_owner_only(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            _populate_state(state_dir)
            (state_dir / STATE_LAYOUT_MARKER).chmod(0o644)

            with self.assertRaisesRegex(ValueError, "group or others"):
                LocalControlPlane(state_dir, storage="sqlite")

    def test_marker_read_is_descriptor_bound_against_path_replacement(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            _populate_state(state_dir)
            marker_path = state_dir / STATE_LAYOUT_MARKER
            replacement = root / "replacement.json"
            replacement.write_bytes(marker_path.read_bytes())
            replacement.chmod(0o600)
            def swap_to_symlink():
                marker_path.unlink()
                marker_path.symlink_to(replacement)

            with mutate_on_open(marker_path, swap_to_symlink):
                with self.assertRaisesRegex(ValueError, "opened safely"):
                    validate_current_state_marker(state_dir)

    def test_marker_read_rejects_regular_file_identity_replacement(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            _populate_state(state_dir)
            marker_path = state_dir / STATE_LAYOUT_MARKER
            replacement = root / "replacement.json"
            replacement.write_bytes(marker_path.read_bytes())
            replacement.chmod(0o600)
            with mutate_on_open(marker_path, lambda: replacement.replace(marker_path)):
                with self.assertRaisesRegex(ValueError, "opened safely"):
                    validate_current_state_marker(state_dir)

    def test_marker_read_rejects_oversized_document_before_json_decode(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            _populate_state(state_dir)
            marker_path = state_dir / STATE_LAYOUT_MARKER
            marker_path.write_bytes(b" " * (MAX_STATE_LAYOUT_MARKER_BYTES + 1))
            marker_path.chmod(0o600)

            with self.assertRaisesRegex(ValueError, "size limit"):
                validate_current_state_marker(state_dir)

    def test_service_layout_preflight_rejects_partial_marked_state(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            _populate_state(state_dir)
            mark_service_state_initialized(state_dir)
            (state_dir / "state.sqlite3").unlink()

            with self.assertRaisesRegex(ValueError, "incomplete current state"):
                ensure_service_state_layout(state_dir)

    def test_upgrade_failure_leaves_source_and_destination_atomic_with_backup(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "legacy"
            _populate_state(source, split=True)
            (source / STATE_LAYOUT_MARKER).unlink()
            before = _database_bytes(source)
            output = root / "upgraded"
            backup = root / "pre-upgrade-backup"

            with patch(
                "skill2workflow.migration.write_state_layout_marker",
                side_effect=OSError("injected failure"),
            ):
                with self.assertRaisesRegex(OSError, "injected failure"):
                    upgrade_state(source, output, backup)
            self.assertEqual(_database_bytes(source), before)
            self.assertFalse(output.exists())
            self.assertTrue(backup.exists())

    def test_upgrade_verifies_merged_database_and_artifact_before_publishing(self):
        for corruption in ("audit", "artifact"):
            with self.subTest(corruption=corruption), TemporaryDirectory() as tmp:
                root = Path(tmp)
                source, output, backup = (root / name for name in ("legacy", "new", "rollback"))
                _populate_state(source, split=True)
                before = _database_bytes(source)

                def corrupt_merged_state(split, merged, corruption=corruption):
                    _merge_split_state(split, merged)
                    with closing(sqlite3.connect(merged / "state.sqlite3")) as db, db:
                        if corruption == "audit":
                            db.execute("update audit_events set digest = ''")
                        else:
                            artifact = db.execute("select artifact from workflow_versions").fetchone()[0]
                            (merged / artifact).write_text("{}")

                error = "audit integrity" if corruption == "audit" else "artifact checksum"
                with patch("skill2workflow.migration._merge_split_state", side_effect=corrupt_merged_state):
                    with self.assertRaisesRegex(ValueError, error):
                        upgrade_state(source, output, backup)

                self.assertFalse(output.exists())
                self.assertEqual(_database_bytes(source), before)
                self.assertEqual(verify_state_backup(backup)["status"], "valid")

    def test_upgrade_rechecks_source_layout_at_backup_boundary(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "legacy"
            _populate_state(source, split=True)
            (source / STATE_LAYOUT_MARKER).unlink()
            output = root / "upgraded"
            backup = root / "pre-upgrade-backup"

            with patch(
                "skill2workflow.migration._create_state_backup",
                return_value={"state_layout_version": CURRENT_STATE_LAYOUT_VERSION},
            ):
                with self.assertRaisesRegex(ValueError, "source layout changed"):
                    upgrade_state(source, output, backup)

            self.assertFalse(output.exists())

    def test_post_commit_cleanup_failure_does_not_turn_published_upgrade_into_failure(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "legacy"
            _populate_state(source, split=True)
            (source / STATE_LAYOUT_MARKER).unlink()
            output = root / "upgraded"
            backup = root / "pre-upgrade-backup"
            real_rmtree = shutil.rmtree

            def fail_only_after_publish(path, *args, **kwargs):
                candidate = Path(path)
                if output.exists() and candidate.name.startswith(".upgraded.upgrade-"):
                    raise OSError("post-commit cleanup unavailable")
                return real_rmtree(path, *args, **kwargs)

            with patch(
                "skill2workflow._directory_publish.shutil.rmtree",
                side_effect=fail_only_after_publish,
            ):
                result = upgrade_state(source, output, backup)

            self.assertEqual(result["status"], "upgraded")
            self.assertTrue(output.is_dir())
            self.assertEqual(
                len(LocalControlPlane(output, storage="sqlite").list_runs()),
                1,
            )

    def test_backup_round_trip_preserves_current_or_legacy_layout_identity(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            current = root / "current"
            _populate_state(current)
            current_backup = root / "current-backup"
            current_restored = root / "current-restored"
            current_created = create_state_backup(current, current_backup)
            restore_state_backup(current_backup, current_restored)

            legacy = root / "legacy"
            _populate_state(legacy, split=True)
            (legacy / STATE_LAYOUT_MARKER).unlink()
            legacy_backup = root / "legacy-backup"
            legacy_restored = root / "legacy-restored"
            legacy_created = create_state_backup(legacy, legacy_backup)
            restore_state_backup(legacy_backup, legacy_restored)
            self.assertEqual(
                current_created["state_layout_version"], CURRENT_STATE_LAYOUT_VERSION
            )
            self.assertTrue((current_restored / STATE_LAYOUT_MARKER).is_file())
            self.assertEqual(
                legacy_created["state_layout_version"], LEGACY_STATE_LAYOUT_VERSION
            )
            self.assertFalse((legacy_restored / STATE_LAYOUT_MARKER).exists())

    def test_real_process_upgrade_smoke_proves_service_and_rollback_boundary(self):
        with TemporaryDirectory() as tmp:
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/state_upgrade_smoke.py",
                    "--work-dir",
                    str(Path(tmp) / "smoke"),
                ],
                cwd=str(Path(__file__).resolve().parents[1]),
                check=False,
                capture_output=True,
                text=True,
                timeout=20,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        evidence = json.loads(result.stdout)
        self.assertEqual(evidence["status"], "passed")
        self.assertTrue(evidence["checks"]["preflight_detected_legacy"])
        self.assertTrue(evidence["checks"]["preupgrade_backup_verified"])
        self.assertTrue(evidence["checks"]["legacy_scheduler_synthesized"])
        self.assertTrue(evidence["checks"]["source_unchanged"])
        self.assertTrue(evidence["checks"]["upgraded_service_ready"])
        self.assertTrue(evidence["checks"]["upgraded_service_trigger"])
        self.assertTrue(evidence["checks"]["future_layout_rejected"])


def _populate_state(state_dir: Path, *, split: bool = False):
    if split:
        write_state_layout_marker(state_dir, layout=SPLIT_STATE_LAYOUT_VERSION)
    control = LocalControlPlane(state_dir, storage="sqlite")
    workflow = {
        "schema_version": "0.1.0",
        "workflow": {
            "id": "workflow_upgrade",
            "name": "Upgrade state",
            "version": "0.1.0",
            "status": "draft",
        },
        "entry": "start",
        "nodes": [
            {"id": "start", "type": "start", "title": "Start", "on_success": "end"},
            {"id": "end", "type": "end", "title": "End"},
        ],
        "edges": [
            {"id": "edge_start_end", "from": "start", "to": "end", "label": "next"}
        ],
    }
    control.publish_workflow(workflow)
    control.trigger_workflow(
        {
            "workflow_id": "workflow_upgrade",
            "version": "0.1.0",
            "source": "upgrade-test",
            "idempotency_key": "before-upgrade",
            "input": {"record": "preserved"},
        }
    )
    from skill2workflow.schedules import RecurringScheduleStore

    RecurringScheduleStore(state_dir)
    return control.get_workflow("workflow_upgrade", "0.1.0")


def _database_bytes(state_dir: Path):
    return {
        name: (state_dir / name).read_bytes()
        for name in ("control.sqlite3", "runs.sqlite3", "scheduler.sqlite3")
    }
