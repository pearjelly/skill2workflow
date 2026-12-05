import io
import json
import os
import stat
import subprocess
import sys
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from scripts.skill2workflow_testing import _smoke_workspace as guard
from scripts import production_baseline_smoke as baseline


KIND = 'production-baseline'
REPORT = 'production-baseline-evidence.json'
HOLDER = '''import pathlib,sys,time
from unittest.mock import patch
sys.path.insert(0,sys.argv[1]); sys.path.append(sys.argv[2])
from scripts.skill2workflow_testing import _smoke_workspace
from scripts import production_baseline_smoke as baseline
work,signals=map(pathlib.Path,sys.argv[3:5])
child=work/'package'
def hold(phase):
    (signals/(phase+'-ready')).touch()
    deadline=time.monotonic()+8
    while not (signals/(phase+'-continue')).exists():
        if time.monotonic()>=deadline: raise RuntimeError('synthetic holder timed out')
        time.sleep(.01)
def run(*args):
    child.mkdir()
    (child/'active-data').write_text('keep until check completes')
    (work/'live-canary').write_text('keep until report is published')
    hold('check')
    return 0
original=baseline._write_evidence
def publish(path,evidence):
    if child.exists(): raise AssertionError('child cleanup must precede evidence')
    hold('publish')
    original(path,evidence)
with patch.object(baseline,'_suite',return_value=[('package_smoke',['synthetic'],child)]), patch.object(baseline,'_write_evidence',side_effect=publish):
    result=baseline.run_baseline(work,command_runner=run)
if result['status']!='passed': raise AssertionError('holder did not pass')
'''


def _legacy_workspace(work):
    work.mkdir(mode=0o755)
    marker = work / baseline.WORK_DIR_MARKER
    marker.write_bytes(b'skill2workflow production baseline work directory\n')
    marker.chmod(0o600)
    return marker


def _invoke(work):
    output, errors = io.StringIO(), io.StringIO()
    # Even before the fix, never let an admission regression run real checks.
    with patch.object(baseline, '_suite', return_value=[('unit_tests', ['synthetic'], None)]) as suite, \
         patch.object(baseline, '_run_command', return_value=(0, False)) as run, \
         redirect_stdout(output), redirect_stderr(errors):
        status = baseline.main(['--work-dir', str(work), '--progress', '--unit-test-diagnostics'])
    return status, output.getvalue(), errors.getvalue(), suite.call_count, run.call_count


@skipUnless(os.name == 'posix', 'production baseline workspace qualification requires POSIX')
class ProductionBaselineWorkspaceTests(TestCase):
    def test_target_and_marker_symlinks_refuse_without_resetting_existing_evidence(self):
        for marker_link in (False, True):
            with self.subTest(marker_link=marker_link), TemporaryDirectory() as directory:
                parent = Path(directory)
                work = parent / 'private-evidence-path'
                marker = _legacy_workspace(work)
                canary = work / 'existing-evidence'
                canary.write_text('keep')
                alias = parent / 'alias'
                if marker_link:
                    marker.rename(alias)
                    marker.symlink_to(alias)
                else:
                    alias.symlink_to(work, target_is_directory=True)
                result = _invoke(work if marker_link else alias)
                self.assertTrue(canary.is_file(), 'a symbolic link caused an evidence reset')
                self.assertEqual(canary.read_text(), 'keep')
                expected = ('non-empty smoke work_dir requires its matching safety marker' if marker_link
                            else 'smoke work_dir must not be a symlink')
                self.assertEqual(result, (1, '', expected + '\n', 0, 0))
                self.assertFalse((work / REPORT).exists())
                self.assertFalse((work / guard.WORKSPACE_LOCK_NAME).exists())

    def test_cross_process_lease_covers_live_checks_cleanup_and_report_publication(self):
        with TemporaryDirectory() as directory:
            parent = Path(directory)
            work = parent / 'evidence'
            package_parent = Path(guard.__file__).resolve().parent.parent
            process = subprocess.Popen(
                [sys.executable, '-I', '-c', HOLDER, str(package_parent), str(baseline.ROOT), str(work), str(parent)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            try:
                for phase in ('check', 'publish'):
                    ready = parent / (phase + '-ready')
                    deadline = time.monotonic() + 5
                    while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
                        time.sleep(.01)
                    self.assertTrue(ready.exists(), 'owned baseline did not reach ' + phase)
                    self.assertIsNone(process.poll())
                    result = _invoke(work)
                    self.assertTrue((work / 'live-canary').is_file(), 'contender reset active evidence')
                    self.assertEqual(result, (1, '', 'smoke work_dir is already in use\n', 0, 0))
                    self.assertEqual((work / 'package/active-data').exists(), phase == 'check')
                    self.assertFalse((work / REPORT).exists())
                    (parent / (phase + '-continue')).touch()
            finally:
                for phase in ('check', 'publish'):
                    (parent / (phase + '-continue')).touch()
                try:
                    output, errors = process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate(timeout=3)
                    self.fail('owned baseline fixture did not stop')
            self.assertEqual((process.returncode, output, errors), (0, '', ''))
            self.assertEqual(json.loads((work / REPORT).read_text())['status'], 'passed')
            with guard.smoke_workspace_session(baseline.ROOT, work, kind=KIND, reset=False):
                self.assertTrue((work / 'live-canary').is_file())

    def test_legacy_marker_bytes_and_directory_inode_survive_reuse(self):
        with TemporaryDirectory() as directory:
            work = Path(directory) / 'evidence'
            marker = _legacy_workspace(work)
            before = tuple(path.stat().st_ino for path in (work, marker))
            (work / 'old-report').write_text('disposable evidence')

            def run(*args):
                self.assertEqual(stat.S_IMODE(work.stat().st_mode), 0o700)
                return 0

            self.assertEqual(baseline.run_baseline(work, command_runner=run)['passed_count'], 19)
            self.assertEqual(tuple(path.stat().st_ino for path in (work, marker)), before)
            self.assertFalse((work / 'old-report').exists())
            self.assertEqual(marker.read_bytes(), b'skill2workflow production baseline work directory\n')
            self.assertEqual(guard.WORKSPACE_MARKERS[KIND], (marker.name, marker.read_bytes()))
            lock = work / guard.WORKSPACE_LOCK_NAME
            self.assertEqual(stat.S_IMODE(lock.stat().st_mode), 0o600)
            inode = lock.stat().st_ino
            baseline.run_baseline(work, command_runner=run)
            self.assertEqual(lock.stat().st_ino, inode)

    def test_unconfirmed_lease_release_cannot_emit_passing_stdout(self):
        with TemporaryDirectory() as directory:
            work = Path(directory) / 'evidence'
            change_lock = guard._change_lock

            def refuse_release(descriptor, backend, *, release=False):
                if release:
                    raise OSError('private-error-canary')
                return change_lock(descriptor, backend)

            with patch.object(guard, '_change_lock', side_effect=refuse_release):
                result = _invoke(work)
            self.assertEqual(result[:2], (1, ''))
            self.assertTrue(result[2].endswith('smoke workspace lock release could not be confirmed\n'))
            self.assertNotIn('private-error-canary', result[2])
            self.assertEqual(result[3:], (1, 1))
            with guard.smoke_workspace_session(baseline.ROOT, work, kind=KIND, reset=False):
                self.assertTrue((work / REPORT).exists())
