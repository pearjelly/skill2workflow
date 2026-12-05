import errno
import hashlib
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import time
from contextlib import closing, nullcontext, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow import backup as backup_module
from skill2workflow.backup import (
    BACKUP_RETENTION_PLAN_SCHEMA_VERSION,
    BACKUP_RETENTION_POLICY_SCHEMA_VERSION,
    BACKUP_LIST_SCHEMA_VERSION,
    BACKUP_SCHEMA_VERSION,
    REMOTE_BACKUP_INVENTORY_SCHEMA_VERSION,
    REMOTE_BACKUP_INVENTORY_PAGE_SCHEMA_VERSION,
    REMOTE_BACKUP_RETENTION_PLAN_SCHEMA_VERSION,
    STATE_LAYOUT_VERSION,
    build_backup_retention_plan,
    build_remote_backup_inventory,
    build_remote_backup_inventory_page,
    build_remote_backup_retention_plan,
    create_state_backup,
    inspect_state_backup_readiness,
    _validate_database,
    _validate_runtime_state,
    _iter_workflow_artifact_records,
    list_state_backups,
    normalize_backup_retention_policy,
    restore_state_backup,
    verify_state_backup,
)
from skill2workflow.artifact_io import MAX_WORKFLOW_ARTIFACT_BYTES
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.schedules import RecurringScheduleDispatcher, RecurringScheduleStore


class StateBackupTests(TestCase):
    def test_local_backup_readiness_text_explains_real_lease_and_preserves_state(self):
        from skill2workflow.cli import main

        with TemporaryDirectory() as tmp:
            state = Path(tmp) / 'private-state-canary'
            _populate_state(state)
            dispatcher = RecurringScheduleDispatcher(state, owner_id='private-owner-canary', lease_seconds=30)
            try:
                self.assertTrue(dispatcher.try_acquire(now_epoch=time.time()))
                for blocked in (True, False):
                    if not blocked:
                        dispatcher.release()
                    before = {p.relative_to(state): p.read_bytes() for p in state.rglob('*')
                              if p.is_file() and not p.name.endswith('-shm')
                              and (not p.name.endswith('-wal') or p.stat().st_size)}
                    output, error = StringIO(), StringIO()
                    with redirect_stdout(output), redirect_stderr(error):
                        status = main(['backup-readiness', '--state-dir', str(state), '--format', 'text'])
                    self.assertEqual(status, 1 if blocked else 0)
                    text = output.getvalue()
                    self.assertEqual(error.getvalue(), '')
                    self.assertTrue(text.startswith('Backup preflight: ' + ('BLOCKED' if blocked else 'READY') + '\n'))
                    self.assertIn('Database boundary: 3', text)
                    self.assertIn('Workflow artifacts checked: 1', text)
                    self.assertIn('not proof of process exit, a writer lock or a clean run audit', text)
                    self.assertIn('No backup was created', text)
                    self.assertIn('Keep the service and other writers stopped', text)
                    if blocked:
                        self.assertIn('wait for the lease to expire', text)
                        self.assertIn('Do not delete or edit the lease', text)
                    else:
                        self.assertIn('Run backup, then backup-verify', text)
                    for canary in (tmp, 'private-state-canary', 'private-owner-canary', 'workflow_backup', 'preserved'):
                        self.assertNotIn(canary, text)
                    after = {p.relative_to(state): p.read_bytes() for p in state.rglob('*')
                             if p.is_file() and not p.name.endswith('-shm')
                             and (not p.name.endswith('-wal') or p.stat().st_size)}
                    self.assertEqual(after, before)
            finally:
                dispatcher.release()

    def test_local_backup_readiness_text_retains_refusal_and_interrupt_exits(self):
        from skill2workflow.cli import main

        with TemporaryDirectory() as tmp:
            state = Path(tmp) / 'missing-state-canary'
            arguments = ['backup-readiness', '--state-dir', str(state), '--format', 'text']
            for failure, status, expected in ((None, 2, 'backup readiness unavailable\n'),
                                              (ValueError('private-error-canary'), 2, 'backup readiness unavailable\n'),
                                              (OSError('private-path-canary'), 2, 'backup readiness unavailable\n'),
                                              (sqlite3.DatabaseError('private-database-canary'), 2, 'backup readiness unavailable\n'),
                                              (KeyboardInterrupt(), 130, 'backup readiness interrupted\n')):
                output, error = StringIO(), StringIO()
                source = (patch.object(backup_module, 'build_state_backup_readiness_report', side_effect=failure)
                          if failure is not None else nullcontext())
                with source, redirect_stdout(output), redirect_stderr(error):
                    self.assertEqual(main(arguments), status)
                self.assertEqual((output.getvalue(), error.getvalue()), ('', expected))
                self.assertFalse(state.exists())

    def test_local_backup_readiness_explicit_json_and_legacy_text_keep_read_only_boundary(self):
        from skill2workflow.cli import main

        with TemporaryDirectory() as tmp:
            state = Path(tmp) / 'state'
            _populate_state(state)
            (state / 'state-layout.json').unlink()
            (state / 'scheduler.sqlite3').unlink()
            before = {p.relative_to(state): p.read_bytes() for p in state.rglob('*') if p.is_file()}
            reports = []
            for extra in ([], ['--format', 'json'], ['--format', 'text']):
                output, error = StringIO(), StringIO()
                with redirect_stdout(output), redirect_stderr(error):
                    self.assertEqual(main(['backup-readiness', '--state-dir', str(state), *extra]), 0)
                self.assertEqual(error.getvalue(), '')
                reports.append(output.getvalue())
            self.assertEqual(reports[0], reports[1])
            self.assertTrue(json.loads(reports[0])['scheduler_database_synthesized'])
            self.assertIn('Legacy state has no scheduler database', reports[2])
            self.assertIn('Upgrade a separate copy before starting the current service', reports[2])
            self.assertEqual({p.relative_to(state): p.read_bytes() for p in state.rglob('*') if p.is_file()}, before)

    def test_local_backup_readiness_checks_real_lease_without_writing_state(self):
        from skill2workflow.backup import build_state_backup_readiness_report
        from skill2workflow.cli import main

        with TemporaryDirectory() as tmp:
            state = Path(tmp) / "private-state"
            _populate_state(state)
            dispatcher = RecurringScheduleDispatcher(state, owner_id="private-lease-owner", lease_seconds=30)
            args = ["backup-readiness", "--state-dir", str(state)]

            def durable_files():
                return {p.relative_to(state): p.read_bytes() for p in state.rglob("*")
                        if p.is_file() and not p.name.endswith("-shm")
                        and (not p.name.endswith("-wal") or p.stat().st_size)}

            try:
                self.assertTrue(dispatcher.try_acquire(now_epoch=time.time()))
                for blocked in (True, False):
                    if not blocked:
                        dispatcher.release()
                    expected = build_state_backup_readiness_report(state)
                    self.assertEqual(expected["active_scheduler_lease"], blocked)
                    before = durable_files()
                    output, error = StringIO(), StringIO()
                    with redirect_stdout(output), redirect_stderr(error):
                        status = main(args)
                    self.assertEqual(status, 1 if blocked else 0)
                    self.assertEqual(error.getvalue(), "")
                    self.assertEqual(json.loads(output.getvalue()), expected)
                    self.assertNotIn("private-lease-owner", output.getvalue())
                    self.assertNotIn(tmp, output.getvalue())
                    self.assertEqual(durable_files(), before)
            finally:
                dispatcher.release()

    def test_local_backup_readiness_refuses_missing_or_damaged_state_and_handles_interrupt(self):
        from skill2workflow.cli import main

        with TemporaryDirectory() as tmp:
            missing = Path(tmp) / "not-initialized"
            state = Path(tmp) / "private-state"
            _populate_state(state)
            artifact = next((state / "workflows").rglob("*.json"))
            artifact.write_text('{"private-workflow-content":true}', encoding="utf-8")
            for path in (missing, state):
                with self.subTest(path=path.name):
                    output, error = StringIO(), StringIO()
                    with redirect_stdout(output), redirect_stderr(error):
                        status = main(["backup-readiness", "--state-dir", str(path)])
                    self.assertEqual((status, output.getvalue(), error.getvalue()),
                                     (2, "", "backup readiness unavailable\n"))
            self.assertFalse(missing.exists())
            output, error = StringIO(), StringIO()
            with patch("skill2workflow.backup.build_state_backup_readiness_report", side_effect=KeyboardInterrupt), \
                    redirect_stdout(output), redirect_stderr(error):
                status = main(["backup-readiness", "--state-dir", str(state)])
            self.assertEqual((status, output.getvalue(), error.getvalue()),
                             (130, "", "backup readiness interrupted\n"))

    def test_restore_refuses_member_or_parent_link_replaced_after_verification(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            _populate_state(source)
            original = backup_module._verify_backup_directory

            for relative in ("runs.sqlite3", "workflows"):
                with self.subTest(relative=relative):
                    backup = root / (relative + "-backup")
                    output = root / (relative + "-restore")
                    moved = root / (relative + "-saved")
                    create_state_backup(source, backup)

                    def verify_then_replace(directory, moved=moved, relative=relative):
                        manifest = original(directory)
                        member = directory / relative
                        member.rename(moved)
                        member.symlink_to(moved, target_is_directory=relative == "workflows")
                        return manifest

                    with patch.object(backup_module, "_verify_backup_directory", side_effect=verify_then_replace):
                        with self.assertRaisesRegex(ValueError, "backup file changed during restore"):
                            restore_state_backup(backup, output)
                    self.assertFalse(output.exists())
                    self.assertEqual(list(root.glob(".*.restore-*")), [])
                    self.assertTrue((backup / relative).is_symlink())
                    self.assertTrue(moved.exists())

    def test_backup_member_open_cannot_block_on_a_fifo_replacement(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            source, backup = root / "source", root / "backup"
            _populate_state(source)
            create_state_backup(source, backup)
            member = backup / "runs.sqlite3"
            replacement = root / "pending"
            os.mkfifo(replacement, mode=0o600)
            original_open, original_path_open = os.open, Path.open
            swaps = []

            def guarded_open(path, flags, *args, **kwargs):
                if Path(path) in (member, Path(member.name)):
                    self.assertTrue(flags & os.O_NONBLOCK)
                    replacement.replace(member)
                    swaps.append(True)
                return original_open(path, flags, *args, **kwargs)

            def guard_path_open(path, *args, **kwargs):
                self.assertNotEqual(path, member, "backup members need descriptor-bound nonblocking opens")
                return original_path_open(path, *args, **kwargs)

            with patch("os.open", guarded_open), patch.object(Path, "open", guard_path_open):
                with self.assertRaisesRegex(ValueError, "backup file changed"):
                    verify_state_backup(backup)
            self.assertEqual(swaps, [True])

    def test_restore_reads_at_most_one_extra_byte_if_a_member_grows_during_copy(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            source, backup, output = root / "source", root / "backup", root / "restore"
            _populate_state(source)
            create_state_backup(source, backup)
            member = backup / "runs.sqlite3"
            length = member.stat().st_size
            original_verify = backup_module._verify_backup_directory
            original_open, original_read = os.open, os.read
            copying = False
            member_fd = None
            lengths = []

            def verify_then_copy(directory):
                nonlocal copying
                manifest = original_verify(directory)
                copying = True
                return manifest

            def record_open(path, flags, *args, **kwargs):
                nonlocal member_fd
                fd = original_open(path, flags, *args, **kwargs)
                if copying and Path(path) in (member, Path(member.name)):
                    member_fd = fd
                return fd

            def grow_before_read(fd, count):
                if fd != member_fd:
                    return original_read(fd, count)
                if not lengths:
                    with member.open("ab") as handle:
                        handle.write(b" " * 4096)
                chunk = original_read(fd, count)
                lengths.append(len(chunk))
                return chunk

            with patch.object(backup_module, "_verify_backup_directory", side_effect=verify_then_copy), \
                    patch("os.open", record_open), patch("os.read", grow_before_read):
                with self.assertRaisesRegex(ValueError, "backup file changed during restore"):
                    restore_state_backup(backup, output)
            self.assertEqual(sum(lengths), length + 1)
            self.assertEqual(member.stat().st_size, length + 4096)
            self.assertFalse(output.exists())
            self.assertEqual(set(root.iterdir()), {source, backup})

    def test_undeclared_tree_entries_are_invalid_without_following_them(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, backup = root / "source", root / "backup"
            _populate_state(source)
            create_state_backup(source, backup)
            extra = backup / "extra"
            for kind in ("directory", "symlink", "fifo"):
                with self.subTest(kind=kind):
                    if kind == "directory":
                        extra.mkdir()
                    elif kind == "symlink":
                        extra.symlink_to(root / "missing")
                    else:
                        os.mkfifo(extra)
                    try:
                        with self.assertRaisesRegex(ValueError, "backup directory contains undeclared or missing files"):
                            verify_state_backup(backup)
                    finally:
                        if kind == "directory":
                            extra.rmdir()
                        else:
                            extra.unlink()
            self.assertEqual(verify_state_backup(backup)["status"], "valid")

    def test_created_backup_report_does_not_reopen_published_manifest(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            source, output = root / "source", root / "backup"
            _populate_state(source)
            read_text = Path.read_text
            original_open = os.open

            def fail_if_published(path, *args, **kwargs):
                if path == output / "manifest.json":
                    raise PermissionError("injected post-publication I/O failure")
                return read_text(path, *args, **kwargs)

            def fail_open_if_published(path, flags, *args, **kwargs):
                if Path(path) == output / "manifest.json":
                    raise PermissionError("injected post-publication I/O failure")
                return original_open(path, flags, *args, **kwargs)

            with patch.object(Path, "read_text", fail_if_published), patch("os.open", fail_open_if_published):
                report = create_state_backup(source, output)

            self.assertEqual(report["status"], "created")
            self.assertEqual({**report, "status": "valid"}, verify_state_backup(output))

    def test_verified_backup_report_is_from_the_manifest_checked_not_a_second_read(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "source", root / "backup"
            _populate_state(source)
            created = create_state_backup(source, output)
            original = backup_module._verify_backup_directory

            def verify_then_change(path):
                verified = original(path)
                (path / "manifest.json").write_text(
                    json.dumps({**verified, "workflow_artifact_count": 999}), encoding="utf-8",
                )
                return verified

            with patch.object(backup_module, "_verify_backup_directory", side_effect=verify_then_change):
                report = verify_state_backup(output)

            self.assertEqual(report, {**created, "status": "valid"})
            with self.assertRaisesRegex(ValueError, "workflow artifact count"):
                verify_state_backup(output)

    def test_backup_manifest_byte_limit_applies_to_create_verify_restore_and_inventory(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, parent = root / "source", root / "backups"
            parent.mkdir(mode=0o700)
            output, restore = parent / "backup", root / "restore"
            _populate_state(source)
            create_state_backup(source, output)
            manifest = output / "manifest.json"
            limit = manifest.stat().st_size

            with patch.object(backup_module, "MAX_BACKUP_MANIFEST_BYTES", limit):
                self.assertEqual(verify_state_backup(output)["status"], "valid")
                with manifest.open("ab") as handle:
                    handle.write(b" ")
                for operation in (
                    lambda: verify_state_backup(output),
                    lambda: restore_state_backup(output, restore),
                ):
                    with self.assertRaisesRegex(ValueError, "backup manifest exceeds"):
                        operation()
                self.assertEqual(list_state_backups(parent)["backups"][0]["status"], "invalid")
                self.assertEqual(
                    build_remote_backup_inventory_page(parent)["backups"][0]["status"], "invalid",
                )
            self.assertFalse(restore.exists())

            with patch.object(backup_module, "MAX_BACKUP_MANIFEST_BYTES", 128):
                with self.assertRaisesRegex(ValueError, "backup manifest exceeds"):
                    create_state_backup(source, parent / "too-large")
            self.assertEqual(list(parent.iterdir()), [output])

    def test_bad_manifest_shape_and_ambiguous_json_do_not_break_inventory(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, parent = root / "source", root / "backups"
            parent.mkdir(mode=0o700)
            _populate_state(source)
            valid, invalid = parent / "valid", parent / "invalid"
            create_state_backup(source, valid)
            create_state_backup(source, invalid)
            path = invalid / "manifest.json"
            raw = path.read_text(encoding="utf-8")
            manifest = json.loads(raw)
            cases = {
                "duplicate root key": raw.replace("{", '{"database_count": 3,', 1),
                "duplicate file key": raw.replace('"kind": "sqlite"', '"kind": "sqlite", "kind": "sqlite"', 1),
                "layout array": json.dumps({**manifest, "state_layout_version": []}),
                "datetime overflow": json.dumps({**manifest, "created_at": "0001-01-01T00:00:00+01:00"}),
                "nested overflow": "[" * 2000 + "0" + "]" * 2000,
                "integer too large": raw.replace('"database_count": 3', '"database_count": ' + "9" * 2000, 1),
            }
            for case, value in cases.items():
                with self.subTest(case=case):
                    path.write_text(value, encoding="utf-8")
                    with self.assertRaises(ValueError):
                        verify_state_backup(invalid)
                    local = list_state_backups(parent)
                    self.assertEqual(
                        {item["name"]: item["status"] for item in local["backups"]},
                        {"valid": "valid", "invalid": "invalid"},
                    )
                    remote = build_remote_backup_inventory_page(parent)
                    self.assertEqual([item["status"] for item in remote["backups"]], ["valid", "invalid"])

    def test_backup_manifest_open_does_not_accept_replaced_file_or_block_on_fifo(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "source", root / "backup"
            _populate_state(source)
            create_state_backup(source, output)
            path = output / "manifest.json"
            raw = path.read_bytes()
            original_open = os.open
            for fifo in (False, True):
                with self.subTest(fifo=fifo):
                    candidate = root / f"candidate-{fifo}"
                    if fifo:
                        os.mkfifo(candidate, mode=0o600)
                    else:
                        candidate.write_bytes(raw)
                        candidate.chmod(0o600)
                    swaps = []

                    def swap_before_open(name, flags, *args, candidate=candidate, swaps=swaps, **kwargs):
                        if Path(name) == path.resolve():
                            self.assertTrue(flags & os.O_NONBLOCK)
                            candidate.replace(path)
                            swaps.append(True)
                        return original_open(name, flags, *args, **kwargs)

                    with patch("os.open", side_effect=swap_before_open):
                        with self.assertRaisesRegex(ValueError, "backup manifest changed"):
                            verify_state_backup(output)
                    self.assertEqual(swaps, [True])
                    path.unlink()
                    path.write_bytes(raw)
                    path.chmod(0o600)

    def test_backup_manifest_growth_is_bounded_during_the_read(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            source, output = root / "source", root / "backup"
            _populate_state(source)
            create_state_backup(source, output)
            path = output / "manifest.json"
            limit = path.stat().st_size
            original_open, original_read = os.open, os.read
            manifest_fd = None
            read_sizes = []

            def record_manifest_fd(name, flags, *args, **kwargs):
                nonlocal manifest_fd
                descriptor = original_open(name, flags, *args, **kwargs)
                if Path(name) == path:
                    manifest_fd = descriptor
                return descriptor

            def grow_before_read(descriptor, count):
                if descriptor != manifest_fd:
                    return original_read(descriptor, count)
                if not read_sizes:
                    with path.open("ab") as handle:
                        handle.write(b" " * 4096)
                data = original_read(descriptor, count)
                read_sizes.append(len(data))
                return data

            with patch.object(backup_module, "MAX_BACKUP_MANIFEST_BYTES", limit), \
                    patch("os.open", record_manifest_fd), patch("os.read", grow_before_read):
                with self.assertRaisesRegex(ValueError, "backup manifest exceeds"):
                    verify_state_backup(output)
            self.assertEqual(sum(read_sizes), limit + 1)

    def test_backup_does_not_replace_destination_created_after_verification(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "source", root / "backup"
            _populate_state(source)
            original = backup_module._verify_backup_directory
            inodes = []

            def verify_then_create(staging):
                result = original(staging)
                output.mkdir()
                inodes.append(output.stat().st_ino)
                return result

            with patch.object(backup_module, "_verify_backup_directory", side_effect=verify_then_create):
                with self.assertRaisesRegex(ValueError, "backup output directory must not already exist"):
                    create_state_backup(source, output)

            self.assertEqual(inodes, [output.stat().st_ino])
            self.assertEqual(list(output.iterdir()), [])
            self.assertEqual(set(root.iterdir()), {source, output})

    def test_restore_does_not_replace_destination_created_after_verification(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, backup, output = root / "source", root / "backup", root / "restore"
            _populate_state(source)
            create_state_backup(source, backup)
            inodes = []

            def verify_then_create(state_dir, **kwargs):
                result = _validate_runtime_state(state_dir, **kwargs)
                if state_dir.name.startswith(".restore.restore-"):
                    output.mkdir()
                    inodes.append(output.stat().st_ino)
                return result

            with patch.object(backup_module, "_validate_runtime_state", side_effect=verify_then_create):
                with self.assertRaisesRegex(ValueError, "restore state directory must not already exist"):
                    restore_state_backup(backup, output)

            self.assertEqual(inodes, [output.stat().st_ino])
            self.assertEqual(list(output.iterdir()), [])
            self.assertEqual(set(root.iterdir()), {source, backup, output})
            self.assertEqual(verify_state_backup(backup)["status"], "valid")

    def test_cli_refuses_unsupported_publication_without_partial_output(self):
        from skill2workflow.cli import main

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "source", root / "backup"
            _populate_state(source)
            stdout, stderr = StringIO(), StringIO()
            with patch(
                "skill2workflow._directory_publish._rename_noreplace",
                side_effect=OSError(errno.EOPNOTSUPP, str(output)),
            ), redirect_stdout(stdout), redirect_stderr(stderr):
                status = main(["backup", "--state-dir", str(source), "--output-dir", str(output)])

            self.assertEqual(status, 1)
            self.assertEqual(stdout.getvalue(), "")
            self.assertEqual(
                stderr.getvalue(),
                "backup output directory requires a local filesystem and platform supporting "
                "atomic directory rename without replacement\n",
            )
            self.assertEqual(list(root.iterdir()), [source])

    def test_backup_never_recreates_database_removed_after_preflight(self):
        from skill2workflow.backup import _require_database_files

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state, backup = root / "state#literal", root / "backup"
            _populate_state(state)
            removed = state / "runs.sqlite3"

            def remove_after_preflight(*args, **kwargs):
                result = _require_database_files(*args, **kwargs)
                removed.unlink()
                return result

            with patch("skill2workflow.backup._require_database_files", side_effect=remove_after_preflight):
                with self.assertRaisesRegex(ValueError, "source SQLite database changed during backup"):
                    create_state_backup(state, backup)
            self.assertFalse(removed.exists())
            self.assertEqual(list(root.iterdir()), [state])

    def test_backup_source_open_does_not_create_database_in_lock_or_copy_race(self):
        for mode in ("rw", "ro"):
            with self.subTest(mode=mode), TemporaryDirectory() as tmp:
                root = Path(tmp)
                state, backup = root / "state#literal", root / "backup"
                _populate_state(state)
                target = state.resolve() / "runs.sqlite3"
                real_connect = sqlite3.connect
                removed = []

                def disappear_during_open(database, *args, mode=mode, real_connect=real_connect, removed=removed, target=target, **kwargs):
                    if str(database) == target.as_uri() + "?mode=" + mode:
                        self.assertTrue(kwargs.get("uri"))
                        target.unlink()
                        removed.append(True)
                    return real_connect(database, *args, **kwargs)

                with patch("skill2workflow.backup.sqlite3.connect", side_effect=disappear_during_open):
                    with self.assertRaises((ValueError, sqlite3.OperationalError)):
                        create_state_backup(state, backup)
                self.assertEqual(removed, [True])
                self.assertFalse(target.exists())
                self.assertEqual(list(root.iterdir()), [state])

    def test_backup_rejects_source_replacement_even_when_database_bytes_match(self):
        from skill2workflow.backup import _backup_database

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state, backup = root / "state", root / "backup"
            _populate_state(state)
            held = state / "previous-runs.sqlite3"

            def replace_before_copy(source_path, destination_path, *args, **kwargs):
                if source_path.name == "runs.sqlite3":
                    source_path.rename(held)
                    shutil.copyfile(held, source_path)
                return _backup_database(source_path, destination_path, *args, **kwargs)

            with patch("skill2workflow.backup._backup_database", side_effect=replace_before_copy):
                with self.assertRaisesRegex(ValueError, "source SQLite database changed during backup"):
                    create_state_backup(state, backup)
            self.assertEqual((state / "runs.sqlite3").read_bytes(), held.read_bytes())
            self.assertEqual(list(root.iterdir()), [state])

    def test_backup_refuses_legacy_scheduler_appearing_during_copy(self):
        from skill2workflow.backup import _backup_database

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state, backup = root / "state", root / "backup"
            _populate_state(state)
            (state / "state-layout.json").unlink()
            scheduler = state / "scheduler.sqlite3"
            saved = state / "previous-scheduler.sqlite3"
            scheduler.rename(saved)

            def recreate_during_copy(source_path, destination_path, *args, **kwargs):
                if source_path.name == "control.sqlite3":
                    shutil.copyfile(saved, scheduler)
                return _backup_database(source_path, destination_path, *args, **kwargs)

            with patch("skill2workflow.backup._backup_database", side_effect=recreate_during_copy):
                with self.assertRaisesRegex(ValueError, "source SQLite database changed during backup"):
                    create_state_backup(state, backup)
            self.assertEqual(scheduler.read_bytes(), saved.read_bytes())
            self.assertEqual(list(root.iterdir()), [state])

    def test_backup_refuses_source_layout_change_during_copy(self):
        from skill2workflow.backup import _backup_database
        from skill2workflow.state_layout import write_state_layout_marker

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state, backup = root / "state", root / "backup"
            _populate_state(state)
            (state / "state-layout.json").unlink()

            def mark_during_copy(source_path, destination_path, *args, **kwargs):
                if source_path.name == "control.sqlite3":
                    write_state_layout_marker(state)
                return _backup_database(source_path, destination_path, *args, **kwargs)

            with patch("skill2workflow.backup._backup_database", side_effect=mark_during_copy):
                with self.assertRaisesRegex(ValueError, "source state layout changed during backup"):
                    create_state_backup(state, backup)
            self.assertTrue((state / "state-layout.json").is_file())
            self.assertEqual(list(root.iterdir()), [state])

    def test_backup_verification_opens_every_database_read_only(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state?literal"
            backup = root / "backup#literal"
            _populate_state(state)
            create_state_backup(state, backup)
            files_before = {p.relative_to(backup): p.read_bytes() for p in backup.rglob("*") if p.is_file()}
            real_connect = sqlite3.connect
            observed = []

            def readonly_only(database, *args, **kwargs):
                self.assertTrue(kwargs.get("uri"), str(database))
                self.assertTrue(str(database).endswith("?mode=ro"), str(database))
                connection = real_connect(database, *args, **kwargs)
                with self.assertRaises(sqlite3.OperationalError):
                    connection.execute("create table readonly_probe (value integer)")
                observed.append(str(database))
                return connection

            with patch("skill2workflow.backup.sqlite3.connect", side_effect=readonly_only):
                self.assertEqual(verify_state_backup(backup)["status"], "valid")
                inventory = list_state_backups(root)
                self.assertEqual(next(item for item in inventory["backups"] if item["name"] == backup.name)["status"], "valid")
            self.assertGreaterEqual(len(observed), 6)
            self.assertEqual(files_before, {p.relative_to(backup): p.read_bytes() for p in backup.rglob("*") if p.is_file()})

    def test_removed_database_is_not_recreated_during_backup_state_validation(self):
        for missing in ("control.sqlite3", "scheduler.sqlite3"):
            with self.subTest(missing=missing), TemporaryDirectory() as tmp:
                state = Path(tmp) / "state#literal"
                _populate_state(state)
                target = state / missing

                def remove_after_validation(path, name, target=target):
                    _validate_database(path, name)
                    if name == "scheduler.sqlite3":
                        target.unlink()

                with patch("skill2workflow.backup._validate_database", side_effect=remove_after_validation):
                    with self.assertRaises(sqlite3.OperationalError):
                        _validate_runtime_state(state)
                self.assertFalse(target.exists())

    def test_cli_backup_verification_reports_database_disappearance_without_recreating_or_leaking_path(self):
        from skill2workflow.cli import main
        with TemporaryDirectory(prefix="private-parent-canary-") as tmp:
            root = Path(tmp)
            state, backup = root / "state", root / "backup"
            _populate_state(state)
            create_state_backup(state, backup)
            target = backup / "control.sqlite3"

            def remove_after_validation(path, name):
                _validate_database(path, name)
                if name == "scheduler.sqlite3":
                    target.unlink()

            stdout, stderr = StringIO(), StringIO()
            with patch("skill2workflow.backup._validate_database", side_effect=remove_after_validation), \
                    redirect_stdout(stdout), redirect_stderr(stderr):
                status = main(["backup-verify", "--backup-dir", str(backup)])
            self.assertEqual(status, 1)
            self.assertEqual(stdout.getvalue(), "")
            self.assertEqual(stderr.getvalue(), "state backup operation failed\n")
            self.assertNotIn(tmp, stderr.getvalue())
            self.assertFalse(target.exists())

    def test_backup_inventory_marks_disappeared_database_invalid_without_recreating_it(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state, parent = root / "state", root / "backups"
            parent.mkdir(mode=0o700)
            _populate_state(state)
            backup = parent / "backup#literal"
            create_state_backup(state, backup)
            target = backup / "scheduler.sqlite3"

            def remove_after_validation(path, name):
                _validate_database(path, name)
                if name == "scheduler.sqlite3":
                    target.unlink()

            with patch("skill2workflow.backup._validate_database", side_effect=remove_after_validation):
                inventory = list_state_backups(parent)
            self.assertEqual(inventory["backups"][0]["status"], "invalid")
            self.assertFalse(target.exists())

    def test_backup_and_restore_treat_uri_characters_in_paths_as_literal(self):
        for suffix in ("?private", "#fragment", "%25", " space 中文"):
            with self.subTest(suffix=suffix), TemporaryDirectory() as tmp:
                root = Path(tmp)
                state_dir = root / ("state" + suffix)
                backup_dir = root / ("backup" + suffix)
                restored_dir = root / ("restored" + suffix)
                expected = _populate_state(state_dir)
                self.assertEqual(inspect_state_backup_readiness(state_dir)["status"], "ready")
                create_state_backup(state_dir, backup_dir)
                self.assertEqual(verify_state_backup(backup_dir)["status"], "valid")
                restore_state_backup(backup_dir, restored_dir)
                self.assertEqual(LocalControlPlane(restored_dir, storage="sqlite").get_workflow(
                    "workflow_backup", "0.1.0"), expected["workflow"])
                self.assertEqual(set(root.iterdir()), {state_dir, backup_dir, restored_dir})

    def test_workflow_artifact_registry_streams_without_fetchall(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow())
            RecurringScheduleStore(state_dir)

            with closing(sqlite3.connect(state_dir / "control.sqlite3")) as raw:
                connection = _NoArtifactFetchAllConnection(raw)
                with raw:
                    records = list(_iter_workflow_artifact_records(connection))

            backup_dir = root / "backup"
            restored_dir = root / "restored"
            with patch(
                "skill2workflow.backup._workflow_artifact_records",
                side_effect=AssertionError("compatibility materialization path used"),
            ):
                readiness = inspect_state_backup_readiness(state_dir)
                create_state_backup(state_dir, backup_dir)
                verify_state_backup(backup_dir)
                restore_state_backup(backup_dir, restored_dir)

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0][0], "workflows/workflow_backup/0.1.0.json")
        self.assertEqual(readiness["workflow_artifact_count"], 1)

    def test_backup_preserves_and_validates_cancellation_ledger(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_waiting_workflow())
            waiting = control.run_published_workflow("workflow_cancel_backup", "0.1.0")
            control.cancel_published_run(waiting["run_id"])
            RecurringScheduleStore(state_dir)
            backup_dir = root / "backup"
            restored_dir = root / "restored"

            create_state_backup(state_dir, backup_dir)
            restore_state_backup(backup_dir, restored_dir)
            with closing(sqlite3.connect(restored_dir / "runs.sqlite3")) as connection, connection:
                cancellation = connection.execute(
                    "select run_id, status from run_cancellations"
                ).fetchone()

        self.assertEqual(cancellation[0], waiting["run_id"])
        self.assertIn(cancellation[1], {"requested", "applied"})

    def test_backup_preserves_a_claimed_but_unsaved_waiting_decision(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            control = LocalControlPlane(state, storage="sqlite")
            control.publish_workflow(_waiting_workflow())
            waiting = control.run_published_workflow("workflow_cancel_backup", "0.1.0")
            run_id = waiting["run_id"]
            store = control.executor.store
            store.claim_execution(run_id, "old-owner", "waiting-ticket", expected_state=waiting)
            RecurringScheduleStore(state)
            create_state_backup(state, root / "backup")
            restore_state_backup(root / "backup", root / "restored")
            successor = LocalControlPlane(root / "restored", storage="sqlite", execution_owner="successor")
            self.assertEqual(successor.recover_interrupted_runs_batch(max_items=10), ([], 1))
            self.assertEqual(successor.get_run(run_id), waiting)
            self.assertEqual(successor.list_audit_events(run_id=run_id, event_type="run_resumed"), [])
            rejected = successor.resume_published_run(run_id, approved=False,
                                                      expected_waiting_sequence=len(waiting["events"]))
            self.assertEqual(rejected["status"], "failed")

            with store._connection() as connection:
                connection.execute("update run_events set node_id = ? where run_id = ? and sequence = ?",
                                   ("different-node", run_id, len(waiting["events"])))
            with self.assertRaisesRegex(ValueError, "SQLite run execution ledger is invalid"):
                create_state_backup(state, root / "invalid-backup")
            self.assertFalse((root / "invalid-backup").exists())

    def test_backup_round_trip_preserves_trigger_idempotency_replay_safety(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow())
            request = {
                "workflow_id": "workflow_backup",
                "version": "0.1.0",
                "source": "backup-test",
                "idempotency_key": "backup-event-001",
                "input": {"private_case": "must-not-be-in-ledger"},
            }
            first = control.trigger_workflow(request)
            RecurringScheduleStore(state_dir)
            backup_dir = root / "backup"
            restored_dir = root / "restored"
            create_state_backup(state_dir, backup_dir)
            restore_state_backup(backup_dir, restored_dir)
            restored = LocalControlPlane(restored_dir, storage="sqlite")
            replay = restored.trigger_workflow(request)
            with closing(sqlite3.connect(restored_dir / "control.sqlite3")) as connection:
                ledger = connection.execute(
                    "select status, response_json from trigger_idempotency"
                ).fetchall()

        self.assertEqual(replay, first)
        self.assertEqual(ledger[0][0], "completed")
        self.assertNotIn("must-not-be-in-ledger", json.dumps(ledger))

    def test_backup_rejects_malformed_optional_cancellation_ledger(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            _populate_state(state_dir)
            with closing(sqlite3.connect(state_dir / "runs.sqlite3")) as connection, connection:
                connection.execute("drop table run_cancellations")
                connection.execute("create table run_cancellations (run_id text)")
                connection.commit()

            with self.assertRaisesRegex(ValueError, "run_cancellations"):
                inspect_state_backup_readiness(state_dir)

    def test_backup_rejects_malformed_optional_trigger_idempotency_ledger(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            _populate_state(state_dir)
            with closing(sqlite3.connect(state_dir / "control.sqlite3")) as connection, connection:
                connection.execute("drop table trigger_idempotency")
                connection.execute("create table trigger_idempotency (workflow_id text)")
                connection.commit()

            with self.assertRaisesRegex(ValueError, "trigger_idempotency"):
                inspect_state_backup_readiness(state_dir)

    def test_real_process_smoke_restores_snapshot_and_starts_service(self):
        with TemporaryDirectory() as tmp:
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/backup_restore_smoke.py",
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
        self.assertTrue(evidence["checks"]["active_lease_blocked"])
        self.assertTrue(evidence["checks"]["verified_before_restore"])
        self.assertTrue(evidence["checks"]["point_in_time_snapshot"])
        self.assertTrue(evidence["checks"]["restore_run_audit_guard_passed"])
        self.assertTrue(evidence["checks"]["restored_offline_audit_clean"])
        self.assertTrue(evidence["checks"]["restored_service_ready"])
        self.assertTrue(evidence["checks"]["restored_go_live_audit_clean"])
        self.assertTrue(evidence["checks"]["held_service_reports_dispatch_disabled"])
        self.assertTrue(evidence["checks"]["held_service_preserves_due_dispatch"])
        self.assertTrue(evidence["checks"]["restarted_service_dispatches_due_once"])
        self.assertTrue(evidence["checks"]["enabled_process_refuses_edited_hold_config"])
        self.assertTrue(evidence["checks"]["tampering_rejected"])
        self.assertTrue(evidence["checks"]["credentials_excluded"])

    def test_round_trip_preserves_control_runs_schedules_and_workflow_artifacts(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            expected = _populate_state(state_dir)
            backup_dir = root / "backup"
            restored_dir = root / "restored"

            created = create_state_backup(state_dir, backup_dir)
            verified = verify_state_backup(backup_dir)
            restored = restore_state_backup(backup_dir, restored_dir)

            control = LocalControlPlane(restored_dir, storage="sqlite")
            recurring = RecurringScheduleStore(restored_dir)
            restored_workflow = control.get_workflow("workflow_backup", "0.1.0")
            restored_run_ids = sorted(run["run_id"] for run in control.list_runs())
            restored_dispatches = recurring.list_dispatches("schedule_backup")

        self.assertEqual(created["schema_version"], BACKUP_SCHEMA_VERSION)
        self.assertEqual(created["state_layout_version"], STATE_LAYOUT_VERSION)
        self.assertEqual(created["status"], "created")
        self.assertEqual(verified["status"], "valid")
        self.assertEqual(restored["status"], "restored")
        self.assertEqual(restored_workflow, expected["workflow"])
        self.assertEqual(restored_run_ids, expected["run_ids"])
        self.assertEqual(len(restored_dispatches), 1)
        self.assertEqual(restored_dispatches[0]["status"], "completed")

    def test_backup_refuses_active_lease_or_output_inside_state(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            _populate_state(state_dir)
            dispatcher = RecurringScheduleDispatcher(
                state_dir,
                owner_id="active-service",
                lease_seconds=30,
            )
            self.assertTrue(dispatcher.try_acquire(now_epoch=time.time()))
            try:
                with self.assertRaisesRegex(ValueError, "active scheduler lease"):
                    create_state_backup(state_dir, root / "active-backup")
            finally:
                dispatcher.release()

            with self.assertRaisesRegex(ValueError, "outside the state directory"):
                create_state_backup(state_dir, state_dir / "backup")

        self.assertFalse((root / "active-backup").exists())

    def test_backup_excludes_credentials_tokens_and_unreferenced_files(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            _populate_state(state_dir)
            (state_dir / "ingress.token").write_text("must-not-be-backed-up", encoding="utf-8")
            credential_dir = state_dir / "credentials"
            credential_dir.mkdir()
            (credential_dir / "provider-key").write_text("must-not-be-backed-up", encoding="utf-8")
            (state_dir / "unrelated.txt").write_text("not-runtime-state", encoding="utf-8")
            backup_dir = root / "backup"

            create_state_backup(state_dir, backup_dir)
            manifest = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
            paths = {entry["path"] for entry in manifest["files"]}
            serialized = json.dumps(manifest)

        self.assertNotIn("ingress.token", paths)
        self.assertFalse(any(path.startswith("credentials/") for path in paths))
        self.assertNotIn("unrelated.txt", paths)
        self.assertNotIn("must-not-be-backed-up", serialized)
        self.assertEqual(
            {"control.sqlite3", "runs.sqlite3", "scheduler.sqlite3"},
            {path for path in paths if path.endswith(".sqlite3")},
        )

    def test_tampering_is_rejected_before_restore_creates_destination(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            _populate_state(state_dir)
            backup_dir = root / "backup"
            restored_dir = root / "restored"
            create_state_backup(state_dir, backup_dir)
            with (backup_dir / "runs.sqlite3").open("ab") as handle:
                handle.write(b"tampered")

            with self.assertRaisesRegex(ValueError, "size|checksum"):
                verify_state_backup(backup_dir)
            with self.assertRaisesRegex(ValueError, "size|checksum"):
                restore_state_backup(backup_dir, restored_dir)

        self.assertFalse(restored_dir.exists())

    def test_rehashed_workflow_tampering_still_conflicts_with_control_checksum(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            _populate_state(state_dir)
            backup_dir = root / "backup"
            create_state_backup(state_dir, backup_dir)
            manifest_path = backup_dir / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            workflow_entry = next(
                entry for entry in manifest["files"] if entry["kind"] == "workflow_artifact"
            )
            workflow_path = backup_dir / workflow_entry["path"]
            workflow = json.loads(workflow_path.read_text(encoding="utf-8"))
            workflow["workflow"]["name"] = "tampered but rehashed"
            workflow_path.write_text(json.dumps(workflow), encoding="utf-8")
            workflow_entry["size_bytes"] = workflow_path.stat().st_size
            workflow_entry["sha256"] = hashlib.sha256(workflow_path.read_bytes()).hexdigest()
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "workflow artifact checksum"):
                verify_state_backup(backup_dir)

    def test_backup_preflight_rejects_oversized_workflow_artifact_before_json_decode(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            _populate_state(state_dir)
            artifact_path = state_dir / "workflows" / "workflow_backup" / "0.1.0.json"
            artifact_path.write_bytes(b" " * (MAX_WORKFLOW_ARTIFACT_BYTES + 1))

            with self.assertRaisesRegex(
                ValueError,
                f"workflow artifact exceeds {MAX_WORKFLOW_ARTIFACT_BYTES} bytes",
            ):
                inspect_state_backup_readiness(state_dir)

    def test_restore_rejects_existing_destination_and_unsafe_manifest_path(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            _populate_state(state_dir)
            backup_dir = root / "backup"
            create_state_backup(state_dir, backup_dir)
            existing = root / "existing"
            existing.mkdir()

            with self.assertRaisesRegex(ValueError, "must not already exist"):
                restore_state_backup(backup_dir, existing)

            manifest_path = backup_dir / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["files"][0]["path"] = "../escape.sqlite3"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unsafe backup path"):
                verify_state_backup(backup_dir)

    def test_manifest_requires_the_current_sqlite_state_layout(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            _populate_state(state_dir)
            backup_dir = root / "backup"
            create_state_backup(state_dir, backup_dir)
            manifest_path = backup_dir / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

            self.assertEqual(manifest["state_layout_version"], STATE_LAYOUT_VERSION)
            manifest["state_layout_version"] = "unsupported-layout"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "state_layout_version"):
                verify_state_backup(backup_dir)

    def test_manifest_cannot_claim_synthesized_scheduler_for_current_layout(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            _populate_state(state_dir)
            backup_dir = root / "backup"
            create_state_backup(state_dir, backup_dir)
            manifest_path = backup_dir / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["scheduler_database_synthesized"] = True
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "synthesized scheduler"):
                verify_state_backup(backup_dir)

    def test_restore_rechecks_each_copied_file_and_remains_atomic_on_race(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            _populate_state(state_dir)
            backup_dir = root / "backup"
            restored_dir = root / "restored"
            create_state_backup(state_dir, backup_dir)
            original_copy = backup_module._copy_backup_member

            def copy_then_tamper(backup, relative, size, destination):
                original_copy(backup, relative, size, destination)
                if destination.name == "runs.sqlite3":
                    with destination.open("r+b") as handle:
                        handle.write(b"!")

            with patch.object(backup_module, "_copy_backup_member", side_effect=copy_then_tamper):
                with self.assertRaisesRegex(ValueError, "changed during restore"):
                    restore_state_backup(backup_dir, restored_dir)

            self.assertFalse(restored_dir.exists())
            self.assertEqual(list(root.glob(".restored.restore-*")), [])

    def test_backup_is_owner_only_and_clears_expired_lease_from_snapshot(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            _populate_state(state_dir)
            expired = RecurringScheduleDispatcher(
                state_dir,
                owner_id="expired-owner",
                lease_seconds=2,
            )
            self.assertTrue(expired.try_acquire(now_epoch=1))
            backup_dir = root / "backup"
            restored_dir = root / "restored"

            create_state_backup(state_dir, backup_dir, now_epoch=10)
            restore_state_backup(backup_dir, restored_dir)
            replacement = RecurringScheduleDispatcher(
                restored_dir,
                owner_id="replacement-owner",
                lease_seconds=2,
            )
            acquired = replacement.try_acquire(now_epoch=10)
            file_modes = {
                stat.S_IMODE(path.stat().st_mode)
                for path in backup_dir.rglob("*")
                if path.is_file()
            }
            replacement.release()

        self.assertTrue(acquired)
        self.assertEqual(file_modes, {0o600})

    def test_verify_rejects_overexposed_backup_subdirectory(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            _populate_state(state_dir)
            backup_dir = root / "backup"
            create_state_backup(state_dir, backup_dir)
            (backup_dir / "workflows").chmod(0o755)

            with self.assertRaisesRegex(ValueError, "group or others"):
                verify_state_backup(backup_dir)

    def test_backup_list_is_bounded_and_reports_integrity_without_paths(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            parent = root / "backups"
            parent.mkdir()
            parent.chmod(0o700)
            _populate_state(state_dir)
            for name, timestamp in (
                ("backup_old", "2026-08-14T00:00:01+00:00"),
                ("backup_middle", "2026-08-14T00:00:02+00:00"),
                ("backup_new", "2026-08-14T00:00:03+00:00"),
            ):
                backup_dir = parent / name
                create_state_backup(state_dir, backup_dir)
                manifest_path = backup_dir / "manifest.json"
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                manifest["created_at"] = timestamp
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                manifest_path.chmod(0o600)

            result = list_state_backups(parent, limit=2)

        self.assertEqual(result["schema_version"], BACKUP_LIST_SCHEMA_VERSION)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["total"], 3)
        self.assertEqual(result["window"], {"max_items": 2, "returned": 2, "truncated": True})
        self.assertEqual([item["name"] for item in result["backups"]], ["backup_middle", "backup_new"])
        self.assertTrue(all(item["status"] == "valid" for item in result["backups"]))
        self.assertTrue(all("path" not in item for item in result["backups"]))

    def test_backup_list_reports_invalid_selected_sets_and_rejects_bad_limits(self):
        with TemporaryDirectory() as tmp:
            parent = Path(tmp) / "backups"
            parent.mkdir()
            parent.chmod(0o700)
            invalid = parent / "broken"
            invalid.mkdir()
            invalid.chmod(0o700)
            manifest = invalid / "manifest.json"
            manifest.write_text("{}", encoding="utf-8")
            manifest.chmod(0o600)

            result = list_state_backups(parent, limit=1)
            for limit in (0, -1, 1001, True, "2"):
                with self.assertRaisesRegex(ValueError, "backup list limit"):
                    list_state_backups(parent, limit=limit)

        self.assertEqual(result["total"], 1)
        self.assertEqual(result["backups"][0]["status"], "invalid")
        self.assertEqual(result["backups"][0]["name"], "broken")

    def test_backup_inventory_can_stop_after_over_budget_scan(self):
        with TemporaryDirectory() as tmp:
            parent = Path(tmp) / "backups"
            parent.mkdir()
            parent.chmod(0o700)
            for index in range(1002):
                child = parent / f"backup-{index:04d}"
                child.mkdir()
                child.chmod(0o700)

            with patch(
                "skill2workflow.backup._verify_backup_directory",
                side_effect=ValueError("synthetic invalid backup"),
            ):
                result = list_state_backups(parent, limit=1000, scan_limit=1000)

        self.assertEqual(result["total"], 1001)
        self.assertEqual(
            result["window"],
            {"max_items": 1000, "returned": 1000, "truncated": True},
        )

    def test_backup_retention_plan_passes_the_fixed_scan_guard(self):
        with TemporaryDirectory() as tmp:
            parent = Path(tmp) / "backups"
            parent.mkdir()
            parent.chmod(0o700)
            policy = {
                "schema_version": BACKUP_RETENTION_POLICY_SCHEMA_VERSION,
                "retention": {
                    "expire_before": "2026-08-14T00:00:03Z",
                    "minimum_keep": 1,
                },
            }
            with patch(
                "skill2workflow.backup.list_state_backups",
                wraps=list_state_backups,
            ) as inventory:
                result = build_backup_retention_plan(parent, policy, limit=7)

        inventory.assert_called_once_with(parent, limit=7, scan_limit=7)
        self.assertEqual(result["status"], "ready")

    def test_remote_backup_inventory_redacts_names_and_orders_newest_first(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            parent = root / "backups"
            parent.mkdir()
            parent.chmod(0o700)
            _populate_state(state_dir)
            for name, timestamp in (
                ("customer-private-old", "2026-08-14T00:00:01+00:00"),
                ("customer-private-new", "2026-08-14T00:00:03+00:00"),
            ):
                backup_dir = parent / name
                create_state_backup(state_dir, backup_dir)
                manifest_path = backup_dir / "manifest.json"
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                manifest["created_at"] = timestamp
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                manifest_path.chmod(0o600)

            result = build_remote_backup_inventory(parent, max_items=2)

        self.assertEqual(result["schema_version"], REMOTE_BACKUP_INVENTORY_SCHEMA_VERSION)
        self.assertEqual(result["total"], 2)
        self.assertEqual(result["window"], {"max_items": 2, "returned": 2, "truncated": False})
        self.assertEqual(
            [entry["created_at"] for entry in result["backups"]],
            ["2026-08-14T00:00:03+00:00", "2026-08-14T00:00:01+00:00"],
        )
        serialized = json.dumps(result, ensure_ascii=False)
        self.assertNotIn("customer-private-old", serialized)
        self.assertNotIn("customer-private-new", serialized)
        for limit in (0, 101, True, "2"):
            with self.assertRaises(ValueError):
                build_remote_backup_inventory(parent, max_items=limit)

    def test_remote_backup_inventory_page_redacts_names_and_pages(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            parent = root / "backups"
            parent.mkdir()
            parent.chmod(0o700)
            _populate_state(state_dir)
            for name, timestamp in (
                ("customer-private-old", "2026-08-14T00:00:01+00:00"),
                ("customer-private-middle", "2026-08-14T00:00:02+00:00"),
                ("customer-private-new", "2026-08-14T00:00:03+00:00"),
            ):
                backup_dir = parent / name
                create_state_backup(state_dir, backup_dir)
                manifest_path = backup_dir / "manifest.json"
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                manifest["created_at"] = timestamp
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                manifest_path.chmod(0o600)

            first = build_remote_backup_inventory_page(parent, max_items=2)
            second = build_remote_backup_inventory_page(
                parent,
                max_items=2,
                cursor=first["window"]["next_cursor"],
            )

        self.assertEqual(first["schema_version"], REMOTE_BACKUP_INVENTORY_PAGE_SCHEMA_VERSION)
        self.assertEqual(first["total"], 3)
        self.assertEqual(first["window"]["returned"], 2)
        self.assertTrue(first["window"]["has_more"])
        self.assertEqual(second["window"]["returned"], 1)
        self.assertFalse(second["window"]["has_more"])
        self.assertEqual(
            [entry["created_at"] for entry in first["backups"] + second["backups"]],
            [
                "2026-08-14T00:00:03+00:00",
                "2026-08-14T00:00:02+00:00",
                "2026-08-14T00:00:01+00:00",
            ],
        )
        serialized = json.dumps({"first": first, "second": second}, ensure_ascii=False)
        self.assertNotIn("customer-private", serialized)
        self.assertNotIn("customer-private", first["window"]["next_cursor"])
        for limit in (0, 101, True, "2"):
            with self.assertRaises(ValueError):
                build_remote_backup_inventory_page(parent, max_items=limit)
        with self.assertRaises(ValueError):
            build_remote_backup_inventory_page(parent, cursor="not-a-valid-cursor")

    def test_backup_retention_plan_preserves_minimum_and_invalid_sets(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            parent = root / "backups"
            parent.mkdir()
            parent.chmod(0o700)
            _populate_state(state_dir)
            for name, timestamp in (
                ("backup_old", "2026-08-14T00:00:01+00:00"),
                ("backup_middle", "2026-08-14T00:00:02+00:00"),
                ("backup_recent", "2026-08-14T00:00:03+00:00"),
                ("backup_new", "2026-08-14T00:00:04+00:00"),
            ):
                backup_dir = parent / name
                create_state_backup(state_dir, backup_dir)
                manifest_path = backup_dir / "manifest.json"
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                manifest["created_at"] = timestamp
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                manifest_path.chmod(0o600)
            invalid = parent / "broken"
            invalid.mkdir()
            invalid.chmod(0o700)
            (invalid / "manifest.json").write_text("{}", encoding="utf-8")
            (invalid / "manifest.json").chmod(0o600)

            result = build_backup_retention_plan(
                parent,
                {
                    "schema_version": BACKUP_RETENTION_POLICY_SCHEMA_VERSION,
                    "retention": {
                        "expire_before": "2026-08-14T00:00:03Z",
                        "minimum_keep": 2,
                    },
                },
            )

        self.assertEqual(result["schema_version"], BACKUP_RETENTION_PLAN_SCHEMA_VERSION)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["blocking_reasons"], [])
        self.assertEqual(result["summary"]["valid_backups"], 4)
        self.assertEqual(result["summary"]["invalid_backups"], 1)
        self.assertEqual(result["summary"]["eligible_backups"], 2)
        self.assertEqual(
            [item["name"] for item in result["candidates"]],
            ["backup_old", "backup_middle"],
        )
        preserved = {item["name"]: item["reason"] for item in result["preserved"]}
        self.assertEqual(preserved["backup_recent"], "minimum_keep")
        self.assertEqual(preserved["backup_new"], "minimum_keep")
        self.assertEqual(preserved["broken"], "invalid_backup")

    def test_backup_retention_plan_blocks_truncated_inventory_and_rejects_policy_shape(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            parent = root / "backups"
            parent.mkdir()
            parent.chmod(0o700)
            _populate_state(state_dir)
            for name in ("backup_old", "backup_new"):
                create_state_backup(state_dir, parent / name)
            policy = {
                "schema_version": BACKUP_RETENTION_POLICY_SCHEMA_VERSION,
                "retention": {
                    "expire_before": "2026-08-14T00:00:03Z",
                    "minimum_keep": 1,
                },
            }
            result = build_backup_retention_plan(parent, policy, limit=1)
            self.assertEqual(result["status"], "blocked")
            self.assertEqual(result["blocking_reasons"], ["inventory_truncated"])
            self.assertIsNone(result["summary"]["eligible_backups"])
            self.assertEqual(result["candidates"], [])

            for invalid_policy in (
                {},
                {
                    "schema_version": BACKUP_RETENTION_POLICY_SCHEMA_VERSION,
                    "retention": {
                        "expire_before": "2026-08-14T00:00:03Z",
                        "minimum_keep": 0,
                    },
                },
                {
                    "schema_version": BACKUP_RETENTION_POLICY_SCHEMA_VERSION,
                    "retention": {
                        "expire_before": "2026-08-14T00:00:03",
                        "minimum_keep": 1,
                    },
                },
            ):
                with self.assertRaisesRegex(ValueError, "backup retention"):
                    normalize_backup_retention_policy(invalid_policy)

    def test_remote_backup_retention_plan_is_aggregate_and_redacted(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            parent = root / "backups"
            parent.mkdir()
            parent.chmod(0o700)
            _populate_state(state_dir)
            for name, timestamp in (
                ("private-old", "2026-08-14T00:00:01+00:00"),
                ("private-new", "2026-08-14T00:00:04+00:00"),
            ):
                backup_dir = parent / name
                create_state_backup(state_dir, backup_dir)
                manifest_path = backup_dir / "manifest.json"
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                manifest["created_at"] = timestamp
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                manifest_path.chmod(0o600)
            policy = {
                "schema_version": BACKUP_RETENTION_POLICY_SCHEMA_VERSION,
                "retention": {
                    "expire_before": "2026-08-14T00:00:03Z",
                    "minimum_keep": 1,
                },
            }
            result = build_remote_backup_retention_plan(parent, policy)

        self.assertEqual(result["schema_version"], REMOTE_BACKUP_RETENTION_PLAN_SCHEMA_VERSION)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["summary"]["eligible_backups"], 1)
        self.assertEqual(result["summary"]["preserved_backups"], 1)
        self.assertNotIn("candidates", result)
        self.assertNotIn("preserved", result)
        self.assertNotIn("private-old", json.dumps(result))
        self.assertNotIn("private-new", json.dumps(result))


class _NoArtifactFetchAllCursor:
    def __init__(self, cursor):
        self._cursor = cursor

    def __iter__(self):
        return iter(self._cursor)

    def fetchall(self):
        raise AssertionError("workflow artifact rows must be streamed")

    def __getattr__(self, name):
        return getattr(self._cursor, name)


class _NoArtifactFetchAllConnection:
    def __init__(self, connection):
        self._connection = connection

    def execute(self, query, parameters=()):
        cursor = self._connection.execute(query, parameters)
        normalized = " ".join(str(query).lower().split())
        if "select artifact, checksum from workflow_versions" in normalized:
            return _NoArtifactFetchAllCursor(cursor)
        return cursor


def _populate_state(state_dir: Path):
    control = LocalControlPlane(state_dir, storage="sqlite")
    workflow = _workflow()
    control.publish_workflow(workflow)
    first = control.trigger_workflow(
        {
            "workflow_id": "workflow_backup",
            "version": "0.1.0",
            "source": "backup-test",
            "idempotency_key": "before-backup",
            "input": {"record": "preserved"},
        }
    )
    RecurringScheduleStore(state_dir).add(
        {
            "schema_version": "skill2workflow-schedule-0.2.0",
            "schedule": {
                "id": "schedule_backup",
                "workflow_id": "workflow_backup",
                "version": "0.1.0",
                "starts_at": "2026-08-11T00:00:00+00:00",
                "interval_seconds": 3600,
                "missed_run_policy": "latest",
            },
            "trigger": {"input": {}},
        }
    )
    dispatcher = RecurringScheduleDispatcher(
        state_dir,
        owner_id="backup-test-owner",
        lease_seconds=30,
    )
    dispatcher.try_acquire(now_epoch=100)
    second = dispatcher.dispatch_due("2026-08-11T00:00:00+00:00", now_epoch=101)
    dispatcher.release()
    published_workflow = control.get_workflow("workflow_backup", "0.1.0")
    return {
        "workflow": published_workflow,
        "run_ids": sorted([first["run_id"], second["runs"][0]["run_id"]]),
    }


def _workflow():
    return {
        "schema_version": "0.1.0",
        "workflow": {
            "id": "workflow_backup",
            "name": "Backup round trip",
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


def _waiting_workflow():
    return {
        "schema_version": "0.1.0",
        "workflow": {
            "id": "workflow_cancel_backup",
            "name": "Cancellation backup",
            "version": "0.1.0",
            "status": "draft",
        },
        "entry": "start",
        "nodes": [
            {"id": "start", "title": "start", "type": "start", "on_success": "review"},
            {
                "id": "review", "title": "review",
                "type": "human_gate",
                "connector": {"id": "manual", "kind": "manual"},
                "on_success": "end",
                "on_failure": "failure",
            },
            {"id": "failure", "title": "failure", "type": "failure"},
            {"id": "end", "title": "end", "type": "end"},
        ],
        "edges": [
            {"id": "edge_start_review", "from": "start", "to": "review", "label": "next"},
            {"id": "edge_review_end", "from": "review", "to": "end", "label": "approved"},
            {"id": "edge_review_failure", "from": "review", "to": "failure", "label": "rejected"},
        ],
    }
    _ = build_backup_retention_plan,
