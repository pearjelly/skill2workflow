import json
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.backup import create_state_backup, restore_state_backup, verify_state_backup
from skill2workflow.schedules import RecurringScheduleStore
from tests.test_approval_review import _invoke
from tests.test_http_json_admission import _runtime
from tests.test_run_audit_pages import _fixture


def _advance_schedule_revision(db):
    return db.execute("update schedule_changes set revision=revision+1 where singleton=1").rowcount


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
            files = ['state.sqlite3', 'state-layout.json']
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

    def test_live_and_stopped_scans_observe_only_their_physical_databases(self):
        from skill2workflow.state_layout import CURRENT_STATE_LAYOUT_VERSION, SPLIT_STATE_LAYOUT_VERSION
        for layout in (CURRENT_STATE_LAYOUT_VERSION, SPLIT_STATE_LAYOUT_VERSION):
            with self.subTest(layout=layout), TemporaryDirectory() as tmp:
                self.check_scheduler_commit(Path(tmp), layout)

    def check_scheduler_commit(self, root, layout):
        from skill2workflow import run_audit_scan
        from skill2workflow.control_plane import LocalControlPlane
        from skill2workflow.sqlite_lock_probe import _wal_writer
        from skill2workflow.state_layout import CURRENT_STATE_LAYOUT_VERSION, write_state_layout_marker

        state = root / "state"
        write_state_layout_marker(state, layout=layout)
        _, control, _, _ = _fixture(root)
        control.close()
        scheduler = RecurringScheduleStore(state)
        scheduler._connections.close()
        identity = state.stat()
        with _wal_writer(scheduler.db_path, _advance_schedule_revision) as commit:
            read = LocalControlPlane._compare_run_audit
            def commit_after_read(*args, **kwargs):
                result = read(*args, **kwargs)
                self.assertEqual(commit(), 1)
                return result

            with patch.object(LocalControlPlane, "_compare_run_audit", side_effect=commit_after_read) as pages:
                self.assertEqual(_invoke(_command(state)), (1, "", "offline run audit state changed during scan; "
                                                            "stop writers and restart the scan\n"))
                expected = identity.st_dev, identity.st_ino
                if layout == CURRENT_STATE_LAYOUT_VERSION:
                    with self.assertRaisesRegex(ValueError, "^live run audit state changed during scan$"):
                        run_audit_scan.scan_live_run_audit(state, expected_identity=expected)
                else:
                    self.assertEqual(run_audit_scan.scan_live_run_audit(state, expected_identity=expected),
                                     {"status": "clean", "checked_runs": 1, "attention_runs": 0})
                self.assertEqual(pages.call_count, 2)

    def test_layout_cutover_during_admission_never_certifies_the_previous_database(self):
        from skill2workflow import run_audit_scan
        from skill2workflow.control_plane import LocalControlPlane
        from skill2workflow.state_layout import SPLIT_STATE_LAYOUT_VERSION, write_state_layout_marker

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config, control, seed, _ = _fixture(root)
            state = config.state_dir
            control.executor.store.save({**seed, "run_id": "run_unified_gap"})
            control.close()
            RecurringScheduleStore(state)._connections.close()
            marker = state / "state-layout.json"
            unified = marker.replace(root / "unified-marker")
            write_state_layout_marker(state, layout=SPLIT_STATE_LAYOUT_VERSION)
            with closing(LocalControlPlane(state)):
                RecurringScheduleStore(state)._connections.close()
            self.assertEqual(run_audit_scan.scan_offline_run_audit(state)["status"], "clean")
            identify = run_audit_scan._identity

            def switch_before_identity(path, mode):
                if unified.exists():
                    unified.replace(marker)
                return identify(path, mode)

            with patch.object(run_audit_scan, "_identity", side_effect=switch_before_identity):
                code, output, errors = _invoke(_command(state))
            self.assertEqual((code, output), (1, ""))
            self.assertIn("state changed during scan", errors)
            self.assertEqual(run_audit_scan.scan_offline_run_audit(state)["status"], "attention")

            # Editing the marker in place between pinned reads preserves its inode.
            # The returned report must still describe the configured database.
            page = run_audit_scan.build_run_audit_page
            def switch_during_read(*args, **kwargs):
                result = page(*args, **kwargs)
                contents = json.loads(marker.read_bytes())
                contents["state_layout_version"] = SPLIT_STATE_LAYOUT_VERSION
                marker.write_text(json.dumps(contents), encoding="utf-8")
                return result

            with patch.object(run_audit_scan, "build_run_audit_page", side_effect=switch_during_read):
                code, output, errors = _invoke(_command(state))
            self.assertEqual((code, output), (1, ""))
            self.assertIn("state changed during scan", errors)
            self.assertEqual(run_audit_scan.scan_offline_run_audit(state)["status"], "clean")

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
