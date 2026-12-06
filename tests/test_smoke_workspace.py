import io
import json
import os
import stat
import subprocess
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from functools import partial
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from scripts import package_smoke
from scripts.skill2workflow_testing import quickstart_smoke
from scripts.skill2workflow_testing import _smoke_workspace as guard


ROOT = Path(__file__).resolve().parents[1]


class SmokeWorkspaceRegressionTests(TestCase):
    def test_service_boundary_evidence_preserves_bytes_and_records_failed_cycles(self):
        from scripts import service_boundary_smoke as drill
        from skill2workflow.control_plane import LocalControlPlane
        from skill2workflow.service import load_service_config

        def cycle(work, exit_code, config_path, port, key):
            config = load_service_config(config_path)
            self.assertEqual((config.host, config.port), ('127.0.0.1', port))
            self.assertEqual(config.state_dir, work.resolve() / 'state')
            self.assertEqual(config.auth_token_file.read_text(), drill.AUTH_TOKEN)
            control = LocalControlPlane(config.state_dir, storage='sqlite')
            run = control.run_published_workflow('workflow_service_boundary', '0.1.0')
            return run, exit_code

        with tempfile.TemporaryDirectory() as temporary:
            for exit_code in (0, 1):
                work = Path(temporary) / f'cycle-{exit_code}'
                stdout, stderr = io.StringIO(), io.StringIO()
                with self.subTest(exit_code=exit_code), patch.object(
                    drill, '_service_cycle', side_effect=partial(cycle, work, exit_code),
                ) as send:
                    with redirect_stdout(stdout), redirect_stderr(stderr):
                        self.assertEqual(drill.main(['--work-dir', str(work)]), exit_code)
                    self.assertEqual([call.args[-1] for call in send.call_args_list], ['restart-cycle-1', 'restart-cycle-2'])
                    receipt = {
                        'schema_version': 'skill2workflow-service-boundary-evidence-0.1.0',
                        'status': 'passed' if exit_code == 0 else 'failed',
                        'checks': {'health': True, 'readiness': True, 'graceful_sigterm': exit_code == 0,
                                   'sqlite_restart_continuity': True},
                        'cycles': 2, 'persisted_run_count': 2,
                    }
                    artifact = work / 'service-boundary-smoke.json'
                    expected = json.dumps(receipt, indent=2)
                    self.assertEqual(artifact.read_bytes(), expected.encode())
                    self.assertEqual(stdout.getvalue(), expected + '\n')
                    self.assertEqual(stderr.getvalue(), '')
                    reference = work / 'reference'
                    reference.touch()
                    self.assertEqual(stat.S_IMODE(artifact.stat().st_mode), stat.S_IMODE(reference.stat().st_mode))

    def test_existing_unmarked_data_is_never_reset(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / 'private-path-canary'
            work.mkdir()
            artifact = work / 'unrelated-data'
            artifact.write_text('private-value-canary')
            for module in (quickstart_smoke, package_smoke):
                with self.subTest(module=module.__name__), patch('shutil.rmtree') as remove:
                    with self.assertRaises(ValueError):
                        module._reset_work_dir(ROOT, work)
                    remove.assert_not_called()
                self.assertEqual(artifact.read_text(), 'private-value-canary')

    def test_home_and_repository_ancestors_are_refused_before_removal(self):
        for module in (quickstart_smoke, package_smoke):
            for work in (Path.home(), ROOT.parent, ROOT.parent.parent, Path(ROOT.anchor), ROOT):
                with self.subTest(module=module.__name__, path=str(work)), \
                     patch('shutil.rmtree') as remove:
                    with self.assertRaises(ValueError):
                        module._reset_work_dir(ROOT, work)
                    remove.assert_not_called()

    def test_quickstart_does_not_resolve_away_a_symlink_before_admission(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / 'private-target-canary'
            target.mkdir()
            artifact = target / 'unrelated-data'
            artifact.write_text('keep')
            link = Path(temporary) / 'work'
            try:
                link.symlink_to(target, target_is_directory=True)
            except (NotImplementedError, OSError):
                self.skipTest('symlinks unavailable')
            for reset in (True, False):
                with self.subTest(reset=reset), \
                     patch.object(quickstart_smoke, '_package_process_groups_available', return_value=True), \
                     patch('shutil.rmtree') as remove, \
                     patch.object(quickstart_smoke, '_run_package_qualification', side_effect=RuntimeError('must not launch')) as launch:
                    with self.assertRaises(ValueError):
                        quickstart_smoke.run_quickstart_smoke(ROOT, link, reset=reset)
                remove.assert_not_called()
                launch.assert_not_called()
                self.assertEqual(artifact.read_text(), 'keep')

    def test_package_does_not_resolve_away_a_symlink_before_admission(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / 'target'
            target.mkdir()
            (target / 'unrelated-data').write_text('keep')
            link = Path(temporary) / 'work'
            try:
                link.symlink_to(target, target_is_directory=True)
            except (NotImplementedError, OSError):
                self.skipTest('symlinks unavailable')
            for reset in (True, False):
                with self.subTest(reset=reset), patch('shutil.rmtree') as remove, \
                     patch.object(package_smoke.venv, 'EnvBuilder', side_effect=RuntimeError('must not build')) as build:
                    with self.assertRaises(ValueError):
                        package_smoke.run_package_smoke(ROOT, link, reset=reset)
                remove.assert_not_called()
                build.assert_not_called()
                self.assertEqual((target / 'unrelated-data').read_text(), 'keep')

    def test_no_reset_does_not_bypass_unmarked_directory_admission(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / 'work'
            work.mkdir()
            (work / 'unrelated-data').write_text('keep')
            with patch.object(quickstart_smoke, '_package_process_groups_available', return_value=True), \
                 patch.object(quickstart_smoke, '_run_package_qualification') as launch, \
                 patch.object(package_smoke.venv, 'EnvBuilder') as build:
                for run in (quickstart_smoke.run_quickstart_smoke, package_smoke.run_package_smoke):
                    with self.subTest(run=run.__name__), self.assertRaises(ValueError):
                        run(ROOT, work, reset=False)
                launch.assert_not_called()
                build.assert_not_called()
            self.assertEqual((work / 'unrelated-data').read_text(), 'keep')

    def test_new_and_empty_directories_receive_private_kind_specific_markers(self):
        for kind in guard.WORKSPACE_MARKERS:
            for exists in (True, False):
                with self.subTest(kind=kind, exists=exists), tempfile.TemporaryDirectory() as temporary:
                    work = Path(temporary) / 'work'
                    if exists:
                        work.mkdir()
                    result = guard.prepare_smoke_workspace(ROOT, work, kind=kind, reset=False)
                    name, value = guard.WORKSPACE_MARKERS[kind]
                    self.assertEqual(result, work.resolve())
                    self.assertEqual((result / name).read_bytes(), value)
                    if os.name == 'posix':
                        self.assertEqual(stat.S_IMODE(result.stat().st_mode), 0o700)
                        self.assertEqual(stat.S_IMODE((result / name).stat().st_mode), 0o600)

    def test_owned_reset_removes_artifacts_but_no_reset_retains_them(self):
        for kind in guard.WORKSPACE_MARKERS:
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as temporary:
                work = guard.prepare_smoke_workspace(ROOT, Path(temporary) / 'work', kind=kind, reset=True)
                artifact = work / 'synthetic-artifact'
                artifact.write_text('keep')
                self.assertEqual(guard.prepare_smoke_workspace(ROOT, work, kind=kind, reset=False), work)
                self.assertEqual(artifact.read_text(), 'keep')
                guard.prepare_smoke_workspace(ROOT, work, kind=kind, reset=True)
                self.assertFalse(artifact.exists())
                name, value = guard.WORKSPACE_MARKERS[kind]
                self.assertEqual((work / name).read_bytes(), value)

    def test_wrong_kind_wrong_value_and_oversized_markers_are_refused(self):
        for content in (b'private-value-canary', b'x' * 10000, guard.WORKSPACE_MARKERS['package'][1]):
            with self.subTest(size=len(content)), tempfile.TemporaryDirectory() as temporary:
                work = Path(temporary) / 'work'
                work.mkdir()
                marker = work / guard.WORKSPACE_MARKERS['quickstart'][0]
                marker.write_bytes(content)
                with patch('shutil.rmtree') as remove:
                    with self.assertRaises(ValueError) as error:
                        guard.prepare_smoke_workspace(ROOT, work, kind='quickstart', reset=True)
                    remove.assert_not_called()
                self.assertNotIn('private-value-canary', str(error.exception))
                self.assertEqual(marker.read_bytes(), content)

    def test_marker_symlinks_and_special_files_are_not_followed_or_read(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / 'work'
            work.mkdir()
            marker = work / guard.WORKSPACE_MARKERS['quickstart'][0]
            target = Path(temporary) / 'other-marker'
            target.write_bytes(guard.WORKSPACE_MARKERS['quickstart'][1])
            try:
                marker.symlink_to(target)
            except (NotImplementedError, OSError):
                self.skipTest('symlinks unavailable')
            with self.assertRaises(ValueError):
                guard.prepare_smoke_workspace(ROOT, work, kind='quickstart', reset=True)
            marker.unlink()
            if hasattr(os, 'mkfifo'):
                os.mkfifo(marker)
                with self.assertRaises(ValueError):
                    guard.prepare_smoke_workspace(ROOT, work, kind='quickstart', reset=True)
            self.assertEqual(target.read_bytes(), guard.WORKSPACE_MARKERS['quickstart'][1])

    def test_changed_directory_identity_is_not_removed(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = guard.prepare_smoke_workspace(ROOT, Path(temporary) / 'work', kind='quickstart', reset=True)
            moved = Path(temporary) / 'moved'
            real_same = guard._same_directory
            def replace(path, expected):
                path.rename(moved)
                path.mkdir()
                (path / 'unrelated-data').write_text('keep')
                return real_same(path, expected)
            with patch.object(guard, '_same_directory', side_effect=replace), patch('shutil.rmtree') as remove:
                with self.assertRaises(ValueError):
                    guard.prepare_smoke_workspace(ROOT, work, kind='quickstart', reset=True)
                remove.assert_not_called()
            self.assertTrue(moved.is_dir())
            self.assertEqual((work / 'unrelated-data').read_text(), 'keep')

    def test_plain_file_and_dangling_target_link_are_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / 'work'
            work.write_text('keep')
            with self.assertRaises(ValueError):
                guard.prepare_smoke_workspace(ROOT, work, kind='quickstart', reset=True)
            work.unlink()
            try:
                work.symlink_to(Path(temporary) / 'missing', target_is_directory=True)
            except (NotImplementedError, OSError):
                self.skipTest('symlinks unavailable')
            with self.assertRaises(ValueError):
                guard.prepare_smoke_workspace(ROOT, work, kind='quickstart', reset=True)
            self.assertFalse((Path(temporary) / 'missing').exists())

    def test_standalone_package_guard_does_not_import_source_runtime_modules(self):
        code = ('import json,sys;sys.path.insert(0,sys.argv[1]);import package_smoke;'
                'print(json.dumps([name for name in sys.modules if name=="skill2workflow" or name.startswith("skill2workflow.")]))')
        result = subprocess.run([sys.executable, '-I', '-c', code, str(ROOT / 'scripts')],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), '[]')

    def test_script_refusals_are_concise_and_leave_unmarked_data_untouched(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / 'private-path-canary'
            work.mkdir()
            (work / 'unrelated-data').write_text('private-value-canary')
            for script in ('package_smoke.py', 'quickstart_smoke.py'):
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
            self.assertEqual((work / 'unrelated-data').read_text(), 'private-value-canary')
