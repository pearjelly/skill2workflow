import os
import stat
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts.skill2workflow_testing import _smoke_workspace as guard


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/interrupted_recovery_smoke.py'
KIND = 'interrupted-recovery'
MARKER = '.skill2workflow-interrupted-recovery-smoke'
PROBE = '''import pathlib,runpy,sys,time
from unittest.mock import patch
script,work,mode=pathlib.Path(sys.argv[1]),pathlib.Path(sys.argv[2]),sys.argv[3]
sys.path.insert(0,str(script.parent))
namespace=runpy.run_path(str(script))
if mode=='release-error':
    from contextlib import contextmanager
    globals_=namespace['main'].__globals__
    original=globals_['smoke_workspace_session']
    @contextmanager
    def failing_release(*args,**kwargs):
        with original(*args,**kwargs) as admitted: yield admitted
        raise RuntimeError('synthetic release failure')
    globals_['smoke_workspace_session']=failing_release
    globals_['_run_recovery_smoke']=lambda work: {'status':'passed','checks':{}}
class Finished(Exception): pass
def stop_before_provider(self):
    self.server.server_close()
    if mode=='hold':
        (work/'ingress.token').write_text('private-token-canary')
        (work/'service.json').write_text('private-config-canary')
        pathlib.Path(sys.argv[4]).write_text('ready')
        deadline=time.monotonic()+10
        while not pathlib.Path(sys.argv[5]).exists() and time.monotonic()<deadline: time.sleep(.01)
        if not pathlib.Path(sys.argv[5]).exists(): raise AssertionError('synthetic holder timed out')
    raise Finished()
namespace['_Provider'].start=stop_before_provider
try:
    if mode=='forbidden':
        with patch.object(pathlib.Path,'mkdir',side_effect=AssertionError('must not create directories')):
            status=namespace['main'](['--work-dir',str(work)])
    else: status=namespace['main'](['--work-dir',str(work)])
except Finished:
    print('synthetic body reached')
    status=0
sys.exit(status)
'''


def _probe(work, mode='abort'):
    return subprocess.run([sys.executable, '-I', '-c', PROBE, str(SCRIPT), str(work), mode],
                          capture_output=True, text=True, timeout=10)


class InterruptedWorkspaceTests(TestCase):
    def test_unconfirmed_release_cannot_print_a_passing_result(self):
        with TemporaryDirectory() as directory:
            work = Path(directory) / 'work'
            result = _probe(work, 'release-error')
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, '')
            self.assertIn('synthetic release failure', result.stderr)
            self.assertTrue((work / MARKER).is_file())
            with guard.smoke_workspace_session(ROOT, work, kind=KIND, reset=False):
                pass

    def test_unmarked_directory_and_target_symlink_refuse_before_overwriting(self):
        with TemporaryDirectory() as directory:
            work = Path(directory) / 'private-path-canary'
            work.mkdir()
            (work / 'ingress.token').write_text('private-token-canary')
            (work / 'service.json').write_text('private-config-canary')
            link = Path(directory) / 'alias'
            targets = [work]
            try:
                link.symlink_to(work, target_is_directory=True)
            except (NotImplementedError, OSError):
                pass
            else:
                targets.append(link)
            for target in targets:
                with self.subTest(symlink=target == link):
                    result = _probe(target)
                    self.assertEqual((work / 'ingress.token').read_text(), 'private-token-canary')
                    self.assertEqual((work / 'service.json').read_text(), 'private-config-canary')
                    self.assertEqual(result.returncode, 1)
                    self.assertEqual(result.stdout, '')
                    self.assertNotIn('Traceback', result.stderr)
                    self.assertNotIn('private-', result.stderr)
                    self.assertEqual(sorted(path.name for path in work.iterdir()), ['ingress.token', 'service.json'])

    def test_roots_home_and_repository_refuse_before_directory_creation(self):
        for work in (Path(ROOT.anchor), Path.home(), ROOT, ROOT.parent, ROOT / 'unsafe-recovery-smoke'):
            with self.subTest(work=work):
                result = _probe(work, 'forbidden')
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, '')
                self.assertNotIn('Traceback', result.stderr)
                self.assertNotIn('must not create directories', result.stderr)

    def test_new_and_owned_directories_are_private_resettable_and_reusable_after_failure(self):
        with TemporaryDirectory() as directory:
            work = Path(directory) / 'work'
            first = _probe(work)
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(first.stdout, 'synthetic body reached\n')
            self.assertTrue((work / MARKER).is_file(), 'recovery entrypoint did not establish workspace ownership')
            self.assertEqual((work / MARKER).read_bytes(), b'skill2workflow-interrupted-recovery-smoke-v1\n')
            if os.name == 'posix':
                self.assertEqual(stat.S_IMODE(work.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE((work / MARKER).stat().st_mode), 0o600)
            # Use the imported (including installed) guard after the script's
            # exceptional body exit; the original lock must already be released.
            with guard.smoke_workspace_session(ROOT, work, kind=KIND, reset=False):
                (work / 'old-artifact').write_text('owned')
            marker_inode = (work / MARKER).stat().st_ino
            second = _probe(work)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertFalse((work / 'old-artifact').exists())
            self.assertEqual((work / MARKER).stat().st_ino, marker_inode)

    def test_live_script_lease_rejects_a_second_runner_without_writing(self):
        with TemporaryDirectory() as directory:
            parent = Path(directory)
            work, ready, stop = parent / 'work', parent / 'ready', parent / 'stop'
            process = subprocess.Popen([sys.executable, '-I', '-c', PROBE, str(SCRIPT), str(work),
                                        'hold', str(ready), str(stop)],
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                deadline = time.monotonic() + 5
                while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertTrue(ready.exists(), 'synthetic recovery holder did not start')
                result = _probe(work)
                self.assertEqual((work / 'ingress.token').read_text(), 'private-token-canary')
                self.assertEqual((work / 'service.json').read_text(), 'private-config-canary')
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, '')
                self.assertEqual(result.stderr, 'smoke work_dir is already in use\n')
            finally:
                stop.write_text('stop')
                try:
                    output, error = process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate(timeout=3)
                    raise
            self.assertEqual(process.returncode, 0, output + error)
            with guard.smoke_workspace_session(ROOT, work, kind=KIND, reset=False):
                self.assertEqual((work / 'service.json').read_text(), 'private-config-canary')
