import contextlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch

from scripts.skill2workflow_testing import quickstart_smoke as smoke


ROOT = Path(__file__).resolve().parents[1]
POSIX_GROUPS = os.name == 'posix' and callable(getattr(os, 'killpg', None))


@skipUnless(POSIX_GROUPS, 'requires owned POSIX process groups')
class QuickstartPackageDiagnosticTests(TestCase):
    def test_real_stalled_packager_records_its_stage_before_timeout_only_when_opted_in(self):
        real_launch = subprocess.Popen
        code = ('import sys,time;from pathlib import Path;sys.path.insert(0, sys.argv.pop(1));'
                'from scripts import package_smoke as p;'
                'p._create_package_venvs=lambda *args: time.sleep(30);sys.exit(p.main(sys.argv[1:]))')
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for enabled in (False, True):
                diagnostic = root / 'diagnostic' if enabled else None
                flags = []
                def start(command, *, flags=flags, **kwargs):
                    flags.extend(command[2:])
                    return real_launch([sys.executable, '-c', code, str(ROOT), *command[2:]], **kwargs)
                with self.subTest(enabled=enabled), patch.object(smoke.subprocess, 'Popen', side_effect=start), \
                        patch.object(smoke, 'PACKAGE_QUALIFICATION_TIMEOUT_SECONDS', 1):
                    with self.assertRaisesRegex(RuntimeError, '^quickstart wheel qualification timed out$'):
                        smoke._run_package_qualification(ROOT, root / ('package-' + str(enabled)), diagnostic_dir=diagnostic)
                    self.assertEqual('--stage-progress' in flags, enabled)
                    if enabled:
                        lines = (diagnostic / 'stderr.log').read_text().splitlines()
                        self.assertEqual(len(lines), 2)
                        for line, stage in zip(lines, ('workspace', 'environments'), strict=False):
                            self.assertRegex(line, r'^package-stage [0-9]+ms ' + stage + '$')
                        self.assertEqual(json.loads((diagnostic / 'summary.json').read_text())['status'], 'timed_out')
                    else:
                        self.assertFalse((root / 'diagnostic').exists())

    def launch(self, program, observed):
        real_popen = subprocess.Popen

        def start(command, **kwargs):
            child = real_popen([sys.executable, '-c', program], **kwargs)
            observed.append(child)
            return child

        return start

    def test_real_simultaneous_streams_are_private_bounded_and_not_forwarded(self):
        for code in (0, 7):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as temporary:
                diagnostic = Path(temporary) / 'diagnostics'
                observed = []
                # More than a pipe buffer on each stream proves stderr is drained
                # while stdout remains open. The raw log deliberately is not UTF-8.
                program = ('import sys;sys.stderr.buffer.write(b"private-canary\\xff"*8192);'
                           'sys.stderr.flush();sys.stdout.write("synthetic-report\\n"*8192);'
                           'sys.stdout.flush();sys.exit(' + str(code) + ')')
                stdout, stderr = io.StringIO(), io.StringIO()
                with patch.object(smoke.subprocess, 'Popen', side_effect=self.launch(program, observed)), \
                     patch.object(smoke, 'PACKAGE_STDERR_MAX_BYTES', 32, create=True), \
                     contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    result = smoke._run_package_qualification(ROOT, Path(temporary) / 'package',
                                                              diagnostic_dir=diagnostic)
                report = json.loads((diagnostic / 'summary.json').read_text())
                self.assertEqual(result.returncode, code)
                self.assertEqual(result.stdout, 'synthetic-report\n' * 8192)
                self.assertEqual(result.stderr, '')
                self.assertEqual(stdout.getvalue() + stderr.getvalue(), '')
                self.assertEqual((diagnostic / 'stderr.log').read_bytes(), (b'private-canary\xff' * 3)[:32])
                self.assertEqual(report, {
                    'schema_version': 'skill2workflow-quickstart-package-diagnostics-0.1.0',
                    'status': 'passed' if code == 0 else 'failed', 'returncode': code,
                    'stderr_bytes': 32, 'stderr_truncated': True, 'capture_error': False,
                })
                self.assertNotIn('private-canary', json.dumps(report))
                self.assertEqual(stat.S_IMODE(diagnostic.stat().st_mode), 0o700)
                for name in ('stderr.log', 'summary.json'):
                    self.assertEqual(stat.S_IMODE((diagnostic / name).stat().st_mode), 0o600)
                self.assertTrue(observed[0].stdout.closed)
                self.assertTrue(observed[0].stderr.closed)

    def test_timeout_keeps_partial_stderr_and_reaps_child(self):
        with tempfile.TemporaryDirectory() as temporary:
            diagnostic = Path(temporary) / 'diagnostics'
            observed = []
            program = 'import sys,time;print("private-canary",file=sys.stderr,flush=True);time.sleep(30)'
            with patch.object(smoke.subprocess, 'Popen', side_effect=self.launch(program, observed)), \
                 patch.object(smoke, 'PACKAGE_QUALIFICATION_TIMEOUT_SECONDS', .2):
                with self.assertRaisesRegex(RuntimeError, '^quickstart wheel qualification timed out$'):
                    smoke._run_package_qualification(ROOT, Path(temporary) / 'package',
                                                     diagnostic_dir=diagnostic)
            report = json.loads((diagnostic / 'summary.json').read_text())
            self.assertEqual(report['status'], 'timed_out')
            self.assertIsNone(report['returncode'])
            self.assertFalse(report['capture_error'])
            self.assertIn(b'private-canary', (diagnostic / 'stderr.log').read_bytes())
            self.assertIsNotNone(observed[0].returncode)
            self.assertTrue(observed[0].stdout.closed)
            self.assertTrue(observed[0].stderr.closed)

    def test_existing_directory_and_symlink_are_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            existing = root / 'existing'
            existing.mkdir()
            evidence = existing / 'stderr.log'
            evidence.write_bytes(b'preserve')
            link = root / 'link'
            link.symlink_to(existing, target_is_directory=True)
            for diagnostic in (existing, link):
                with self.subTest(kind=diagnostic.name), patch.object(smoke.subprocess, 'Popen') as launch:
                    with self.assertRaisesRegex(RuntimeError, '^quickstart package diagnostics could not be created$'):
                        smoke._run_package_qualification(ROOT, root / 'package', diagnostic_dir=diagnostic)
                launch.assert_not_called()
                self.assertEqual(evidence.read_bytes(), b'preserve')

    def test_capture_write_failure_cannot_pass_or_leak_child_values(self):
        with tempfile.TemporaryDirectory() as temporary:
            diagnostic = Path(temporary) / 'diagnostics'
            observed = []
            real_write = os.write
            failed = []

            def write(descriptor, data):
                if data.startswith(b'private-canary'):
                    failed.append(True)
                    raise OSError('private-path-canary')
                return real_write(descriptor, data)

            stdout, stderr = io.StringIO(), io.StringIO()
            program = 'import sys,time;print("private-canary",file=sys.stderr,flush=True);time.sleep(30)'
            with patch.object(smoke.subprocess, 'Popen', side_effect=self.launch(program, observed)), \
                 patch.object(smoke.os, 'write', side_effect=write), \
                 contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                with self.assertRaisesRegex(RuntimeError, '^quickstart package diagnostic capture failed$'):
                    smoke._run_package_qualification(ROOT, Path(temporary) / 'package',
                                                     diagnostic_dir=diagnostic)
            self.assertTrue(failed)
            report = json.loads((diagnostic / 'summary.json').read_text())
            self.assertEqual(report['status'], 'failed')
            self.assertTrue(report['capture_error'])
            self.assertIsNotNone(observed[0].returncode)
            self.assertNotIn('private-', json.dumps(report) + stdout.getvalue() + stderr.getvalue())

    def test_launch_failure_has_fixed_message_and_private_failed_summary(self):
        with tempfile.TemporaryDirectory() as temporary:
            diagnostic = Path(temporary) / 'diagnostics'
            with patch.object(smoke.subprocess, 'Popen', side_effect=OSError('private-path-canary')):
                with self.assertRaisesRegex(RuntimeError, '^quickstart wheel qualification could not start$'):
                    smoke._run_package_qualification(ROOT, Path(temporary) / 'package',
                                                     diagnostic_dir=diagnostic)
            report = json.loads((diagnostic / 'summary.json').read_text())
            self.assertEqual(report['status'], 'failed')
            self.assertIsNone(report['returncode'])
            self.assertEqual(report['stderr_bytes'], 0)
            self.assertNotIn('private-path-canary', json.dumps(report))

    def test_nonzero_never_starts_later_journey_and_retains_diagnostics_under_lease(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / 'drill'
            observed = []
            program = 'import sys;print("private-canary",file=sys.stderr);sys.exit(7)'
            with patch.object(smoke.subprocess, 'Popen', side_effect=self.launch(program, observed)), \
                 patch.object(smoke, '_run_json') as later:
                with self.assertRaisesRegex(RuntimeError, '^quickstart wheel qualification failed$'):
                    smoke.run_quickstart_smoke(ROOT, work, package_diagnostics=True)
            later.assert_not_called()
            self.assertFalse((work / 'isolated-user').exists())
            report = json.loads((work / 'package-diagnostics/summary.json').read_text())
            self.assertEqual(report['returncode'], 7)
            self.assertEqual(report['status'], 'failed')
            self.assertTrue((work / '.skill2workflow-quickstart-smoke').is_file())

    def test_cli_opt_in_is_forwarded_without_changing_result(self):
        for enabled in (False, True):
            output = io.StringIO()
            arguments = ['--repo-root', str(ROOT), '--work-dir', '/unused/diagnostic-drill', '--no-reset']
            if enabled:
                arguments.append('--package-diagnostics')
            with self.subTest(enabled=enabled), patch.object(smoke, 'run_quickstart_smoke',
                                                           return_value={'status': 'passed'}) as run, \
                 contextlib.redirect_stdout(output):
                self.assertEqual(smoke.main(arguments), 0)
            self.assertEqual(json.loads(output.getvalue()), {'status': 'passed'})
            self.assertEqual(run.call_args.kwargs.get('package_diagnostics', False), enabled)
            self.assertEqual(run.call_args.kwargs['reset'], False)

    def test_expired_budget_creates_no_capture_or_child(self):
        with tempfile.TemporaryDirectory() as temporary:
            diagnostic = Path(temporary) / 'diagnostics'
            with patch.object(smoke.time, 'monotonic', side_effect=[0, smoke.PACKAGE_QUALIFICATION_TIMEOUT_SECONDS + 1]), \
                 patch.object(smoke.subprocess, 'Popen') as launch:
                with self.assertRaisesRegex(RuntimeError, '^quickstart wheel qualification timed out$'):
                    smoke._run_package_qualification(ROOT, Path(temporary) / 'package',
                                                     diagnostic_dir=diagnostic)
            launch.assert_not_called()
            self.assertFalse(diagnostic.exists())

    def test_partial_write_records_actual_bytes_and_never_inherits_log_descriptor(self):
        with tempfile.TemporaryDirectory() as temporary:
            diagnostic = Path(temporary) / 'diagnostics'
            capture = smoke._PackageDiagnostics(diagnostic)
            self.assertFalse(os.get_inheritable(capture.descriptor))
            real_write = os.write
            calls = []

            def write(descriptor, data):
                if descriptor == capture.descriptor:
                    calls.append(True)
                    if len(calls) == 1:
                        return real_write(descriptor, data[:3])
                    raise OSError('private-path-canary')
                return real_write(descriptor, data)

            with patch.object(smoke.os, 'write', side_effect=write):
                with self.assertRaisesRegex(RuntimeError, '^quickstart package diagnostic capture failed$'):
                    capture.record(b'private-canary')
            with self.assertRaisesRegex(RuntimeError, '^quickstart package diagnostic capture failed$'):
                capture.finish('passed', 0)
            report = json.loads((diagnostic / 'summary.json').read_text())
            self.assertEqual(report['status'], 'failed')
            self.assertTrue(report['capture_error'])
            self.assertEqual(report['stderr_bytes'], 3)
            self.assertEqual((diagnostic / 'stderr.log').read_bytes(), b'pri')

    def test_summary_creation_failure_cannot_qualify_or_overwrite_existing_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            diagnostic = Path(temporary) / 'diagnostics'
            observed = []
            program = 'print("synthetic-report")'
            real_finish = smoke._PackageDiagnostics.finish

            def finish(capture, status, code):
                (capture.directory / 'summary.json').write_bytes(b'preserve')
                return real_finish(capture, status, code)

            with patch.object(smoke.subprocess, 'Popen', side_effect=self.launch(program, observed)), \
                 patch.object(smoke._PackageDiagnostics, 'finish', finish):
                with self.assertRaisesRegex(RuntimeError, '^quickstart package diagnostic capture failed$'):
                    smoke._run_package_qualification(ROOT, Path(temporary) / 'package', diagnostic_dir=diagnostic)
            self.assertEqual((diagnostic / 'summary.json').read_bytes(), b'preserve')
            self.assertEqual(observed[0].returncode, 0)

    def test_interruption_and_unconfirmed_cleanup_survive_summary_failures(self):
        for failure, status in ((KeyboardInterrupt(), 'interrupted'),
                                (smoke._PackageCleanupError(), 'cleanup_unconfirmed')):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as temporary:
                diagnostic = Path(temporary) / 'diagnostics'
                with patch.object(smoke, '_run_package_process', side_effect=failure):
                    with self.assertRaises(type(failure)):
                        smoke._run_package_qualification(ROOT, Path(temporary) / 'package', diagnostic_dir=diagnostic)
                self.assertEqual(json.loads((diagnostic / 'summary.json').read_text())['status'], status)
            with self.subTest(summary_failed=status), tempfile.TemporaryDirectory() as temporary:
                real_finish = smoke._PackageDiagnostics.finish

                def failed_finish(capture, outcome, code, real_finish=real_finish):
                    real_finish(capture, outcome, code)
                    raise RuntimeError('capture failed')

                with patch.object(smoke, '_run_package_process', side_effect=failure), \
                     patch.object(smoke._PackageDiagnostics, 'finish', failed_finish):
                    with self.assertRaises(type(failure)):
                        smoke._run_package_qualification(ROOT, Path(temporary) / 'package',
                                                         diagnostic_dir=Path(temporary) / 'diagnostics')

    def test_capture_setup_time_is_not_a_fresh_package_budget(self):
        with tempfile.TemporaryDirectory() as temporary:
            diagnostic = Path(temporary) / 'diagnostics'
            with patch.object(smoke.time, 'monotonic', side_effect=[0, 0, smoke.PACKAGE_QUALIFICATION_TIMEOUT_SECONDS + 1]), \
                 patch.object(smoke.subprocess, 'Popen') as launch:
                with self.assertRaisesRegex(RuntimeError, '^quickstart wheel qualification timed out$'):
                    smoke._run_package_qualification(ROOT, Path(temporary) / 'package', diagnostic_dir=diagnostic)
            launch.assert_not_called()
            self.assertEqual(json.loads((diagnostic / 'summary.json').read_text())['status'], 'timed_out')

    def test_diagnostic_mode_preserves_stdout_utf8_and_byte_refusals(self):
        for data, reason in ((b'x' * 33, 'report exceeds byte limit'), (b'\xff', 'report is not UTF-8')):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as temporary:
                diagnostic = Path(temporary) / 'diagnostics'
                observed = []
                program = ('import sys,time;sys.stdout.buffer.write(' + repr(data) + ');sys.stdout.flush()'
                           + (';time.sleep(30)' if len(data) > 32 else ''))
                try:
                    with patch.object(smoke.subprocess, 'Popen', side_effect=self.launch(program, observed)), \
                         patch.object(smoke, 'PACKAGE_REPORT_MAX_BYTES', 32):
                        with self.assertRaisesRegex(RuntimeError, '^quickstart wheel qualification ' + reason + '$'):
                            smoke._run_package_qualification(ROOT, Path(temporary) / 'package', diagnostic_dir=diagnostic)
                    self.assertEqual(json.loads((diagnostic / 'summary.json').read_text())['status'], 'failed')
                    self.assertIsNotNone(observed[0].returncode)
                finally:
                    for process in observed:
                        if process.poll() is None:
                            process.kill()
                        process.wait(timeout=3)
                        for stream in (process.stdout, process.stderr):
                            if stream:
                                stream.close()

    def test_private_capture_is_explicit_in_user_and_contributor_guides(self):
        guide = ' '.join((ROOT / 'docs/quickstart.md').read_text().split())
        for phrase in ('--package-diagnostics', 'package-diagnostics/', 'stderr.log',
                       'summary.json', 'not redacted', '1 MiB', '0600', '0700',
                       'temporary', 'all 22', 'stderr_truncated', 'capture_error'):
            self.assertTrue(phrase in guide, 'missing private diagnostic guidance: ' + phrase)
        contributing = (ROOT / 'CONTRIBUTING.md').read_text()
        self.assertIn('--package-diagnostics', contributing)
        self.assertIn('not redacted', contributing)
