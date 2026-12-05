import tempfile
import subprocess
import sys
import os
import time
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch

from scripts.skill2workflow_testing import demo, authoring_delivery_smoke
from scripts.skill2workflow_testing import _smoke_workspace as guard


ROOT = Path(__file__).resolve().parents[1]
PACKAGE_PARENT = ROOT / "src"
HOLDER = '''import pathlib,sys,time
from unittest.mock import patch
sys.path.insert(0,sys.argv[1]);sys.path.append(sys.argv[2])
from scripts.skill2workflow_testing import demo,authoring_delivery_smoke
kind,root,work,ready,stop=sys.argv[3],pathlib.Path(sys.argv[2]),pathlib.Path(sys.argv[4]),pathlib.Path(sys.argv[5]),pathlib.Path(sys.argv[6])
class Finished(Exception): pass
def hold(*args,**kwargs):
    (work/'live-canary').write_text('keep');ready.write_text('ready')
    deadline=time.monotonic()+10
    while not stop.exists() and time.monotonic()<deadline: time.sleep(.01)
    raise Finished()
try:
    if kind=='demo':
        with patch.object(demo,'parse_skill_file',side_effect=hold): demo.run_demo_bootstrap(root,work)
    else:
        with patch.object(authoring_delivery_smoke,'create_authoring_artifacts',side_effect=hold):
            authoring_delivery_smoke.run_authoring_delivery_smoke(work,repo_root=root)
except Finished: pass
'''


class OnboardingWorkspaceSafetyTests(TestCase):
    def test_owned_authoring_directory_can_be_reset_and_repeated(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / 'authoring-delivery'
            first = authoring_delivery_smoke.run_authoring_delivery_smoke(work, repo_root=ROOT)
            (work / 'old-artifact').write_text('owned')
            second = authoring_delivery_smoke.run_authoring_delivery_smoke(work, repo_root=ROOT)
            self.assertEqual(first['status'], 'passed')
            self.assertEqual(second['status'], 'passed')
            self.assertTrue(all(second['checks'].values()))
            self.assertFalse((work / 'old-artifact').exists())
            self.assertEqual(second['initial_run_status'], 'waiting')
            self.assertEqual(second['rejected_final_run_status'], 'failed')

    def test_busy_in_process_directories_reject_before_workflow_processing(self):
        with tempfile.TemporaryDirectory() as temporary:
            for kind in ('demo', 'authoring-delivery'):
                work = Path(temporary) / kind
                with self.subTest(kind=kind), guard.smoke_workspace_session(ROOT, work, kind=kind, reset=True):
                    with patch.object(demo, 'parse_skill_file') as parse, \
                         patch.object(authoring_delivery_smoke, 'create_authoring_artifacts') as create:
                        for reset in (True, False):
                            with self.assertRaisesRegex(RuntimeError, '^smoke work_dir is already in use$'):
                                if kind == "demo":
                                    demo.run_demo_bootstrap(ROOT, work, reset=reset)
                                else:
                                    authoring_delivery_smoke.run_authoring_delivery_smoke(
                                        work, reset=reset, repo_root=ROOT
                                    )
                        parse.assert_not_called()
                        create.assert_not_called()

    def test_script_refusals_are_concise_and_preserve_unrelated_data(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / 'private-path-canary'
            work.mkdir()
            artifact = work / 'unrelated-data'
            artifact.write_text('private-value-canary')
            for script in ('demo_bootstrap.py', 'authoring_delivery_smoke.py'):
                for extra in ([], ['--no-reset']):
                    with self.subTest(script=script, extra=extra):
                        result = subprocess.run([sys.executable, str(ROOT / 'scripts' / script),
                                                 '--work-dir', str(work)] + extra,
                                                capture_output=True, text=True, timeout=10)
                        self.assertEqual(result.returncode, 1)
                        self.assertEqual(result.stdout, '')
                        self.assertNotIn('Traceback', result.stderr)
                        self.assertNotIn('private-path-canary', result.stderr)
                        self.assertNotIn('private-value-canary', result.stderr)
            self.assertEqual(artifact.read_text(), 'private-value-canary')

    def test_existing_unmarked_data_is_refused_before_reset_or_any_directory_write(self):
        class Reached(Exception):
            pass

        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / 'private-path-canary'
            work.mkdir()
            artifact = work / 'unrelated-data'
            artifact.write_text('private-value-canary')
            for kind in ('demo', 'authoring-delivery'):
                for reset in (True, False):
                    with self.subTest(kind=kind, reset=reset), patch('shutil.rmtree') as remove, \
                         patch.object(Path, 'mkdir', side_effect=Reached) as create:
                        with self.assertRaises(ValueError):
                            if kind == 'demo':
                                demo.run_demo_bootstrap(ROOT, work, reset=reset)
                            else:
                                authoring_delivery_smoke.run_authoring_delivery_smoke(work, reset=reset, repo_root=ROOT)
                        remove.assert_not_called()
                        create.assert_not_called()
                    self.assertEqual(artifact.read_text(), 'private-value-canary')

    def test_home_and_repository_paths_are_never_removed(self):
        for work in (Path.home(), ROOT, ROOT.parent, ROOT / 'unsafe-demo'):
            for kind in ('demo', 'authoring-delivery'):
                with self.subTest(kind=kind, path=str(work)), patch('shutil.rmtree') as remove:
                    with self.assertRaises(ValueError):
                        if kind == 'demo':
                            demo._reset_work_dir(ROOT, work)
                        else:
                            authoring_delivery_smoke._reset_work_dir(work, repo_root=ROOT)
                    remove.assert_not_called()

    def test_target_symlink_is_refused_before_resolving_or_writing(self):
        class Reached(Exception):
            pass

        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / 'target'
            target.mkdir()
            (target / 'unrelated-data').write_text('keep')
            link = Path(temporary) / 'work'
            try:
                link.symlink_to(target, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest('symlinks unavailable')
            for kind in ('demo', 'authoring-delivery'):
                for reset in (True, False):
                    with self.subTest(kind=kind, reset=reset), patch('shutil.rmtree') as remove, \
                         patch.object(Path, 'mkdir', side_effect=Reached) as create:
                        with self.assertRaises(ValueError):
                            if kind == "demo":
                                demo.run_demo_bootstrap(ROOT, link, reset=reset)
                            else:
                                authoring_delivery_smoke.run_authoring_delivery_smoke(link, reset=reset, repo_root=ROOT)
                        remove.assert_not_called()
                        create.assert_not_called()
                    self.assertEqual((target / 'unrelated-data').read_text(), 'keep')


@skipUnless(os.name == 'posix', 'real process locking qualified on POSIX')
class OnboardingWorkspaceConcurrencyTests(TestCase):
    def test_running_onboarding_entrypoints_hold_lease_until_processing_finishes(self):
        for kind, script in (('demo', 'demo_bootstrap.py'), ('authoring-delivery', 'authoring_delivery_smoke.py')):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as temporary:
                directory = Path(temporary)
                work, ready, stop = directory / 'work', directory / 'ready', directory / 'stop'
                process = subprocess.Popen([sys.executable, '-I', '-c', HOLDER,
                                            str(PACKAGE_PARENT), str(ROOT), kind,
                                            str(work), str(ready), str(stop)],
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                try:
                    deadline = time.monotonic() + 5
                    while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
                        time.sleep(.01)
                    self.assertTrue(ready.exists(), 'owned onboarding fixture did not start')
                    for extra in ([], ['--no-reset']):
                        result = subprocess.run([sys.executable, str(ROOT / 'scripts' / script),
                                                 '--work-dir', str(work)] + extra,
                                                capture_output=True, text=True, timeout=10)
                        self.assertEqual(result.returncode, 1)
                        self.assertEqual(result.stdout, '')
                        self.assertEqual(result.stderr, 'smoke work_dir is already in use\n')
                        self.assertEqual((work / 'live-canary').read_text(), 'keep')
                finally:
                    stop.write_text('stop')
                    try:
                        output, error = process.communicate(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.communicate(timeout=3)
                        raise
                self.assertEqual(process.returncode, 0, output + error)
                with guard.smoke_workspace_session(ROOT, work, kind=kind, reset=False):
                    self.assertEqual((work / 'live-canary').read_text(), 'keep')
