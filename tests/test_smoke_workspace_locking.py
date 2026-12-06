import os
import errno
import stat
import tempfile
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch
from types import SimpleNamespace

from scripts import package_smoke
from scripts.skill2workflow_testing import quickstart_smoke
from scripts.skill2workflow_testing import _smoke_workspace as guard

from tests.support.smoke_workspace import assert_busy_cli, holding_workspace


ROOT = Path(__file__).resolve().parents[1]


@skipUnless(os.name == 'posix', 'real process locking qualified on POSIX')
class SmokeWorkspaceLockingTests(TestCase):
    def test_same_process_and_separate_guard_copy_cannot_bypass_active_lease(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / 'work'
            with guard.smoke_workspace_session(ROOT, work, kind='package', reset=True):
                (work / 'canary').write_text('keep')
                for session in (guard.smoke_workspace_session, package_smoke.wheel_build.smoke_workspace_session):
                    with self.subTest(session=session.__module__):
                        with self.assertRaisesRegex(RuntimeError, '^smoke work_dir is already in use$'):
                            with session(ROOT, work, kind='package', reset=True):
                                self.fail('entered a busy workspace')
                self.assertEqual((work / 'canary').read_text(), 'keep')

    def test_reset_preserves_directory_marker_and_lock_inodes(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = guard.prepare_smoke_workspace(ROOT, Path(temporary) / 'work', kind='quickstart', reset=True)
            marker = work / guard.WORKSPACE_MARKERS['quickstart'][0]
            lock = work / guard.WORKSPACE_LOCK_NAME
            before = [path.stat().st_ino for path in (work, marker, lock)]
            (work / 'nested').mkdir()
            (work / 'nested/data').write_text('owned-artifact')
            with guard.smoke_workspace_session(ROOT, work, kind='quickstart', reset=True):
                self.assertFalse((work / 'nested').exists())
                self.assertEqual([path.stat().st_ino for path in (work, marker, lock)], before)
            self.assertTrue(lock.is_file())
            self.assertEqual(lock.read_bytes(), b'1')
            self.assertEqual(stat.S_IMODE(lock.stat().st_mode), 0o600)

    def test_body_exception_releases_lease_before_retry(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / 'work'
            with self.assertRaisesRegex(ValueError, '^fixture-failure$'):
                with guard.smoke_workspace_session(ROOT, work, kind='quickstart', reset=True):
                    raise ValueError('fixture-failure')
            with guard.smoke_workspace_session(ROOT, work, kind='quickstart', reset=False):
                pass

    def test_normal_and_forced_holder_exit_release_os_lease(self):
        for forced in (False, True):
            with self.subTest(forced=forced), tempfile.TemporaryDirectory() as temporary:
                with holding_workspace(self, temporary, "quickstart", terminate=forced) as work:
                    pass
                with guard.smoke_workspace_session(ROOT, work, kind="quickstart", reset=False):
                    self.assertEqual((work / "live-canary").read_text(), "keep")

    def test_cli_busy_refusal_has_no_traceback_or_artifact_mutation(self):
        for kind in ("quickstart", "package"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as temporary:
                with holding_workspace(self, temporary, kind) as work:
                    assert_busy_cli(self, kind + "_smoke.py", work)

    def test_symlink_fifo_directory_and_hardlinked_locks_are_refused(self):
        for kind in ('symlink', 'fifo', 'directory', 'hardlink'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as temporary:
                work = guard.prepare_smoke_workspace(ROOT, Path(temporary) / 'work', kind='package', reset=True)
                (work / 'canary').write_text('keep')
                lock = work / guard.WORKSPACE_LOCK_NAME
                lock.unlink()
                outside = Path(temporary) / 'outside'
                outside.write_bytes(b'1')
                if kind == "symlink":
                    lock.symlink_to(outside)
                elif kind == "fifo":
                    os.mkfifo(lock)
                elif kind == "directory":
                    lock.mkdir()
                else:
                    os.link(outside, lock)
                with self.assertRaises(ValueError):
                    with guard.smoke_workspace_session(ROOT, work, kind='package', reset=True):
                        self.fail('invalid lock accepted')
                self.assertEqual((work / 'canary').read_text(), 'keep')
                self.assertEqual(outside.read_bytes(), b'1')

    def test_missing_lock_backend_refuses_before_workspace_mutation(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / 'work'
            with patch.object(guard, '_locking_backend', side_effect=RuntimeError('smoke workspace locking unavailable')):
                with self.assertRaisesRegex(RuntimeError, '^smoke workspace locking unavailable$'):
                    guard.prepare_smoke_workspace(ROOT, work, kind='package', reset=True)
            self.assertFalse(work.exists())

    def test_acquisition_failure_closes_descriptor_and_keeps_data(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = guard.prepare_smoke_workspace(ROOT, Path(temporary) / 'work', kind='package', reset=True)
            (work / 'canary').write_text('keep')
            descriptors, real_open = [], guard._open_lock
            def observe(path):
                result = real_open(path)
                descriptors.append(result[0])
                return result
            with patch.object(guard, '_open_lock', side_effect=observe), \
                 patch.object(guard, '_change_lock', side_effect=OSError(errno.EIO, 'private-canary')):
                with self.assertRaisesRegex(RuntimeError, '^smoke workspace locking unavailable$'):
                    with guard.smoke_workspace_session(ROOT, work, kind='package', reset=True):
                        self.fail('failed acquisition entered workspace')
            for descriptor in descriptors:
                with self.assertRaises(OSError):
                    os.fstat(descriptor)
            self.assertEqual((work / 'canary').read_text(), 'keep')

    def test_release_failure_closes_descriptor_and_is_fixed(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / 'work'
            real_change, real_open = guard._change_lock, guard._open_lock
            descriptors = []
            def observe(path):
                result = real_open(path)
                descriptors.append(result[0])
                return result
            def fail_release(descriptor, backend, *, release=False):
                if release:
                    raise OSError("private-canary")
                return real_change(descriptor, backend, release=release)
            with patch.object(guard, '_open_lock', side_effect=observe), \
                 patch.object(guard, '_change_lock', side_effect=fail_release):
                with self.assertRaisesRegex(RuntimeError, '^smoke workspace lock release could not be confirmed$'):
                    with guard.smoke_workspace_session(ROOT, work, kind="package", reset=True):
                        pass
            for descriptor in descriptors:
                with self.assertRaises(OSError):
                    os.fstat(descriptor)
            with guard.smoke_workspace_session(ROOT, work, kind="package", reset=False):
                pass

    def test_windows_dispatch_uses_nonblocking_one_byte_range_at_offset_zero(self):
        from unittest.mock import Mock
        api = SimpleNamespace(LK_NBLCK=2, LK_UNLCK=0, locking=Mock())
        with patch.object(guard.os, 'lseek') as seek:
            guard._change_lock(123, ('windows', api))
            guard._change_lock(123, ('windows', api), release=True)
        self.assertEqual([call.args for call in seek.call_args_list], [(123, 0, os.SEEK_SET)] * 2)
        self.assertEqual([call.args for call in api.locking.call_args_list], [(123, 2, 1), (123, 0, 1)])

    def test_live_entrypoint_rejects_second_run_before_reset_or_build(self):
        class Reached(Exception):
            pass

        for kind in ('quickstart', 'package'):
            for reset in (True, False):
                with self.subTest(kind=kind, reset=reset), tempfile.TemporaryDirectory() as temporary:
                    with holding_workspace(self, temporary, kind) as work:
                        if kind == 'quickstart':
                            with patch.object(quickstart_smoke, '_package_process_groups_available', return_value=True), \
                                 patch.object(quickstart_smoke, '_run_package_qualification', side_effect=Reached) as launch:
                                with self.assertRaisesRegex(RuntimeError, '^smoke work_dir is already in use$'):
                                    quickstart_smoke.run_quickstart_smoke(ROOT, work, reset=reset)
                        else:
                            with patch.object(package_smoke.venv, 'EnvBuilder', side_effect=Reached) as launch:
                                with self.assertRaisesRegex(RuntimeError, '^smoke work_dir is already in use$'):
                                    package_smoke.run_package_smoke(ROOT, work, reset=reset)
                        launch.assert_not_called()
                        self.assertEqual((work / 'live-canary').read_text(), 'keep')
