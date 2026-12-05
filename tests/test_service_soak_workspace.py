import threading
import subprocess
import sys
import io
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts.skill2workflow_testing import _smoke_workspace as guard
from scripts import service_soak_smoke as soak


class ServiceSoakWorkspaceTests(TestCase):
    def test_linked_marker_does_not_authorize_reset(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            work = root / 'work'
            work.mkdir()
            marker = root / 'marker'
            marker.write_text('skill2workflow service soak work directory\n')
            (work / soak.WORK_DIR_MARKER).symlink_to(marker)
            canary = work / 'existing-evidence'
            canary.write_text('keep')
            with self.assertRaises(ValueError):
                soak.run_soak(work, cycles=1, triggers_per_cycle=1)
            self.assertEqual(canary.read_text(), 'keep')

    def test_other_process_refuses_busy_directory_without_starting_service(self):
        with TemporaryDirectory() as directory:
            work = Path(directory) / 'work'
            with guard.smoke_workspace_session(soak.ROOT, work, kind='service-soak', reset=True):
                canary = work / 'active-evidence'
                canary.write_text('keep')
                result = subprocess.run([sys.executable, str(soak.ROOT / 'scripts/service_soak_smoke.py'),
                                         '--work-dir', str(work), '--cycles', '1', '--triggers-per-cycle', '1'],
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (1, '', 'smoke work_dir is already in use\n'))
                self.assertEqual(canary.read_text(), 'keep')

    def test_unconfirmed_release_does_not_print_success(self):
        with TemporaryDirectory() as directory:
            work = Path(directory) / 'work'
            original = guard._change_lock
            output, errors = io.StringIO(), io.StringIO()

            def fail_release(descriptor, backend, *, release=False):
                if release:
                    raise OSError('private-error-canary')
                return original(descriptor, backend)

            with patch.object(guard, '_change_lock', side_effect=fail_release), \
                    patch.object(soak, '_run_soak_in_workspace', return_value={'status': 'passed'}), \
                    redirect_stdout(output), redirect_stderr(errors):
                self.assertEqual(soak.main(['--work-dir', str(work)]), 1)
            self.assertEqual(output.getvalue(), '')
            self.assertEqual(errors.getvalue(), 'smoke workspace lock release could not be confirmed\n')
            with guard.smoke_workspace_session(soak.ROOT, work, kind='service-soak', reset=False):
                pass

    def test_symlink_target_cannot_reset_existing_evidence(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            work = root / 'work'
            work.mkdir()
            (work / soak.WORK_DIR_MARKER).write_text('skill2workflow service soak work directory\n')
            canary = work / 'existing-evidence'
            canary.write_text('keep')
            link = root / 'alias'
            link.symlink_to(work, target_is_directory=True)
            with patch.object(soak, '_available_port', side_effect=RuntimeError('unexpected launch')):
                with self.assertRaisesRegex(ValueError, 'symlink'):
                    soak.run_soak(link, cycles=1, triggers_per_cycle=1)
            self.assertEqual(canary.read_text(), 'keep')

    def test_busy_lease_prevents_reset_and_legacy_marker_remains_compatible(self):
        with TemporaryDirectory() as directory:
            work = Path(directory) / 'work'
            work.mkdir()
            marker = work / soak.WORK_DIR_MARKER
            marker.write_text('skill2workflow service soak work directory\n')
            canary = work / 'active-evidence'
            canary.write_text('keep')
            with guard.smoke_workspace_session(soak.ROOT, work, kind='service-soak', reset=False):
                with patch.object(soak, '_available_port', side_effect=RuntimeError('unexpected launch')):
                    with self.assertRaisesRegex(RuntimeError, 'already in use'):
                        soak.run_soak(work, cycles=1, triggers_per_cycle=1)
                self.assertEqual(canary.read_text(), 'keep')
            self.assertEqual(marker.read_text(), 'skill2workflow service soak work directory\n')

    def test_lock_covers_work_until_the_result_is_returned(self):
        with TemporaryDirectory() as directory:
            work = Path(directory) / 'work'
            started, release = threading.Event(), threading.Event()
            outcomes = []

            def body(*args, **kwargs):
                started.set()
                if not release.wait(5):
                    raise RuntimeError('fixture timed out')
                return {'status': 'passed'}

            def run():
                try:
                    outcomes.append(soak.run_soak(work, cycles=1, triggers_per_cycle=1))
                except Exception as error:
                    outcomes.append(error)

            with patch.object(soak, '_run_soak_in_workspace', side_effect=body, create=True), \
                    patch.object(soak, '_available_port', side_effect=RuntimeError('unexpected launch')):
                thread = threading.Thread(target=run)
                thread.start()
                try:
                    self.assertTrue(started.wait(3))
                    with self.assertRaisesRegex(RuntimeError, 'already in use'):
                        with guard.smoke_workspace_session(soak.ROOT, work, kind='service-soak', reset=False):
                            pass
                finally:
                    release.set()
                    thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertEqual(outcomes, [{'status': 'passed'}])
