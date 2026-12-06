import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.backup import create_state_backup, verify_state_backup
from skill2workflow.schedules import RecurringScheduleStore
from skill2workflow.storage import SqliteRunStore, _upsert_sqlite_state
from tests.test_approval_review import _invoke
from tests.test_run_audit_pages import _fixture


def _restore(backup, destination):
    return ['restore', '--backup-dir', str(backup), '--state-dir', str(destination)]


class GuardedRestoreAuditTests(TestCase):
    def test_guard_finds_gap_after_normal_scan_budget_and_leaves_no_destination(self):
        with TemporaryDirectory(prefix='private-restore-guard-') as tmp:
            root = Path(tmp)
            config, control, seed, events = _fixture(root)
            RecurringScheduleStore(config.state_dir)
            ids = [f'run_z_{index:04d}' for index in range(3199)]
            gap = 'run_zzz_late_gap'
            with control.executor.store._connection() as connection:
                connection.execute('begin immediate')
                for run_id in [*ids, gap]:
                    _upsert_sqlite_state(connection, {**seed, 'run_id': run_id})
            control.store.append_audit_batch([{**event, 'run_id': run_id} for run_id in ids for event in events])
            backup = root / 'backup'
            destination = root / 'restore-target'
            create_state_backup(config.state_dir, backup)
            self.assertEqual(verify_state_backup(backup)['status'], 'valid')
            main_files = ['state.sqlite3', 'manifest.json']
            before = {name: (backup / name).read_bytes() for name in main_files}

            with patch.object(SqliteRunStore, '_read_run_audit_page', wraps=SqliteRunStore._read_run_audit_page) as read:
                code, output, errors = _invoke(_restore(backup, destination) + ['--require-clean-run-audit'])
                self.assertEqual(read.call_count, 101)
            self.assertEqual((code, output), (1, ''))
            self.assertIn('run audit differences', errors)
            self.assertNotIn(gap, errors)
            self.assertNotIn(tmp, errors)
            self.assertFalse(destination.exists())
            self.assertFalse(list(root.glob('.restore-target.restore-*')))
            self.assertEqual({name: (backup / name).read_bytes() for name in main_files}, before)
            self.assertEqual(_invoke(_restore(backup, destination))[0], 0)
            self.assertTrue(destination.is_dir())

    def test_guard_accepts_clean_snapshot_and_returns_existing_restore_report(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config, _, _, _ = _fixture(root)
            RecurringScheduleStore(config.state_dir)
            backup, destination = root / 'backup', root / 'guarded'
            create_state_backup(config.state_dir, backup)
            with patch('skill2workflow.storage._decode_sqlite_run_state', side_effect=AssertionError('must not load state')):
                code, output, errors = _invoke(_restore(backup, destination) + ['--require-clean-run-audit'])
            self.assertEqual((code, errors), (0, ''))
            report = json.loads(output)
            plain = json.loads(_invoke(_restore(backup, root / 'unguarded'))[1])
            self.assertEqual(report, plain)
            self.assertTrue(destination.is_dir())

    def test_guard_does_not_initialize_missing_projections_or_leave_an_interrupted_stage(self):
        with TemporaryDirectory(prefix='private-guard-refusal-') as tmp:
            root = Path(tmp)
            config, control, _, _ = _fixture(root)
            RecurringScheduleStore(config.state_dir)
            backup, destination = root / 'backup', root / 'guarded'
            create_state_backup(config.state_dir, backup)
            args = _restore(backup, destination) + ['--require-clean-run-audit']
            with patch('skill2workflow.run_audit_scan.check_clean_offline_run_audit', side_effect=KeyboardInterrupt):
                code, output, errors = _invoke(args)
            self.assertEqual((code, output), (130, ''))
            self.assertIn('restore interrupted', errors)
            self.assertFalse(destination.exists())
            self.assertFalse(list(root.glob('.guarded.restore-*')))

            from skill2workflow.persistence import snapshot_shapes
            with control.executor.store._connection() as connection:
                snapshot_shapes.discard(connection)
                connection.execute('drop table run_summaries')
            missing = root / 'missing-projection'
            create_state_backup(config.state_dir, missing)
            self.assertEqual(verify_state_backup(missing)['status'], 'valid')
            code, output, errors = _invoke(_restore(missing, destination) + ['--require-clean-run-audit'])
            self.assertEqual((code, output), (1, ''))
            self.assertIn('run audit check unavailable', errors)
            self.assertNotIn(tmp, errors)
            self.assertFalse(destination.exists())
            self.assertFalse(list(root.glob('.guarded.restore-*')))
