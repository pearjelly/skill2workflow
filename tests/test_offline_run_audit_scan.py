import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.backup import create_state_backup, restore_state_backup, verify_state_backup
from skill2workflow.schedules import RecurringScheduleStore
from tests.test_approval_review import _invoke
from tests.test_http_json_admission import _runtime
from tests.test_run_audit_pages import _fixture


def _command(path):
    return ['audit-consistency', '--storage', 'sqlite', '--state-dir', str(path), '--scan']


class OfflineRunAuditScanTests(TestCase):
    def test_restored_copy_is_scanned_without_starting_service_or_changing_database_bytes(self):
        with TemporaryDirectory(prefix='private-restored-audit-') as tmp:
            root = Path(tmp)
            config, control, seed, _ = _fixture(root)
            RecurringScheduleStore(config.state_dir)
            gap = 'run_zz_offline_gap'
            control.executor.store.save({**seed, 'run_id': gap})
            backup, restored = root / 'backup', root / 'restored'
            create_state_backup(config.state_dir, backup)
            self.assertEqual(verify_state_backup(backup)['status'], 'valid')
            restore_state_backup(backup, restored)
            files = ['runs.sqlite3', 'control.sqlite3', 'scheduler.sqlite3', 'state-layout.json']
            before = {name: (restored / name).read_bytes() for name in files}

            with patch('skill2workflow.cli.LocalControlPlane', side_effect=AssertionError('must not initialize')), \
                    patch('skill2workflow.storage._decode_sqlite_run_state', side_effect=AssertionError('must not load state')), \
                    patch('urllib.request.build_opener', side_effect=AssertionError('must not use network')):
                args = _command(restored) + ['--max-items', '1']
                code, output, errors = _invoke(args + ['--max-pages', '1'])
                self.assertEqual((code, errors), (3, ''))
                prefix = json.loads(output)
                self.assertEqual((prefix['status'], prefix['summary']['checked_runs']), ('incomplete', 1))
                code, output, errors = _invoke(args + ['--cursor', prefix['window']['next_cursor']])
                self.assertEqual((code, errors), (1, ''))
                suffix = json.loads(output)
                self.assertEqual((suffix['status'], suffix['summary']['checked_runs']), ('attention', 1))
                self.assertEqual(suffix['first_attention_run_id'], gap)

                code, output, errors = _invoke(args)
                self.assertEqual((code, errors), (1, ''))
                whole = json.loads(output)
                self.assertEqual(whole['schema_version'], 'skill2workflow-run-audit-scan-0.1.0')
                self.assertEqual(whole['summary']['checked_runs'], 2)
                self.assertEqual(whole['summary']['attention_runs'], 1)
                self.assertEqual(whole['first_attention_run_id'], gap)
                self.assertNotIn(tmp, output)
            self.assertEqual({name: (restored / name).read_bytes() for name in files}, before)

    def test_missing_state_is_not_created_and_live_scheduler_is_refused(self):
        with TemporaryDirectory(prefix='private-offline-audit-') as tmp:
            root = Path(tmp)
            absent = root / 'missing-state'
            code, output, errors = _invoke(_command(absent))
            self.assertEqual((code, output), (1, ''))
            self.assertIn('offline run audit scan unavailable', errors)
            self.assertNotIn(tmp, errors)
            self.assertFalse(absent.exists())
            config, _, _, _ = _fixture(root)
            with _runtime(config):
                code, output, errors = _invoke(_command(config.state_dir))
                self.assertEqual((code, output), (1, ''))
                self.assertIn('active scheduler lease', errors)
                self.assertNotIn(tmp, errors)

    def test_a_commit_during_scan_invalidates_progress_even_without_an_active_lease_at_end(self):
        from skill2workflow import run_audit_scan

        with TemporaryDirectory(prefix='private-changing-audit-') as tmp:
            config, _, _, _ = _fixture(Path(tmp))
            scheduler = RecurringScheduleStore(config.state_dir).db_path
            read = run_audit_scan.build_run_audit_page

            def write_during_scan(*args, **kwargs):
                page = read(*args, **kwargs)
                result = subprocess.run([sys.executable, '-I', '-c',
                    'import sqlite3,sys; db=sqlite3.connect(sys.argv[1]); '
                    'db.execute("create table synthetic_scan_write (n integer)"); db.commit(); db.close()',
                    str(scheduler)], capture_output=True, timeout=6)
                self.assertEqual(result.returncode, 0)
                return page

            with patch('skill2workflow.run_audit_scan.build_run_audit_page', side_effect=write_during_scan):
                code, output, errors = _invoke(_command(config.state_dir))
            self.assertEqual((code, output), (1, ''))
            self.assertIn('state changed during scan', errors)
            self.assertNotIn(tmp, errors)

    def test_replaced_marker_is_not_accepted_even_with_the_same_contents(self):
        from skill2workflow import run_audit_scan

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config, _, _, _ = _fixture(root)
            RecurringScheduleStore(config.state_dir)
            marker = config.state_dir / 'state-layout.json'
            read = run_audit_scan.build_run_audit_page

            def replace_after_read(*args, **kwargs):
                page = read(*args, **kwargs)
                original = marker.rename(root / 'original-marker')
                marker.write_bytes(original.read_bytes())
                marker.chmod(0o600)
                return page

            with patch('skill2workflow.run_audit_scan.build_run_audit_page', side_effect=replace_after_read):
                code, output, errors = _invoke(_command(config.state_dir))
            self.assertEqual((code, output), (1, ''))
            self.assertIn('state changed during scan', errors)
