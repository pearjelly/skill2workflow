import contextlib
import io
import json
import os
import stat
import sys
import unittest
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts import production_baseline_smoke as baseline


def _suite(failing=False):
    class Fixture(unittest.TestCase):
        def test_result(self):
            if failing:
                self.fail('private-diagnostic-value-canary')
    return unittest.TestSuite([Fixture('test_result')])


class BaselineUnitDiagnosticsTests(TestCase):
    def test_hard_exit_preserves_last_started_case_without_a_verdict(self):
        code = '''import os, sys, unittest
from pathlib import Path
from scripts._unit_test_diagnostics import run_suite
class Cases(unittest.TestCase):
    def test_one(self): pass
    def test_two(self): os._exit(23)
run_suite(Path(sys.argv[1]), suite=unittest.defaultTestLoader.loadTestsFromTestCase(Cases))
'''
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / 'diagnostics'
            child = subprocess.run([sys.executable, '-c', code, str(root)], cwd=baseline.ROOT,
                                   capture_output=True, timeout=10)
            self.assertEqual(child.returncode, 23)
            self.assertEqual(child.stdout + child.stderr, b'')
            self.assertFalse((root / 'summary.json').exists())
            checkpoint = json.loads((root / 'progress.json').read_bytes())
            self.assertEqual(checkpoint['phase'], 'in_test')
            self.assertEqual(checkpoint['case'], '__main__.Cases.test_two')
            self.assertEqual((checkpoint['started'], checkpoint['finished']), (2, 1))
            self.assertEqual(checkpoint['slowest_finished'][0]['case'], '__main__.Cases.test_one')
            self.assertNotIn('status', checkpoint)
            if os.name == 'posix':
                self.assertEqual(stat.S_IMODE((root / 'progress.json').stat().st_mode), 0o600)

    def test_progress_covers_discovery_and_between_cases_without_collecting_case_values(self):
        from scripts import _unit_test_diagnostics as diagnostic
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / 'diagnostics'
            observed = []
            def observe():
                observed.append(json.loads((root / 'progress.json').read_bytes()))
            class Cases(unittest.TestCase):
                def id(self): return 'private-value-canary'
                def test_one(self): observe()
                @classmethod
                def tearDownClass(cls): observe()
            def discover():
                observe()
                return unittest.TestSuite(Cases('test_one') for _ in range(8))
            with patch.object(diagnostic, '_discover_tests', side_effect=discover):
                summary = diagnostic.run_suite(root)
            self.assertEqual(summary['status'], 'passed')
            self.assertNotIn('slowest_finished', summary)
            self.assertEqual(observed[0]['phase'], 'discovering')
            self.assertEqual(observed[-1]['phase'], 'between_tests')
            self.assertEqual(observed[-1]['finished'], 8)
            self.assertEqual(len(observed[-1]['slowest_finished']), 3)
            times = [item['duration_ms'] for item in observed[-1]['slowest_finished']]
            self.assertEqual(times, sorted(times, reverse=True))
            self.assertNotIn('private-value-canary', json.dumps(observed))
            self.assertEqual({p.name for p in root.iterdir()}, {'progress.json', 'failures.log', 'summary.json'})

    def test_progress_replace_error_keeps_previous_snapshot_and_fails_the_check(self):
        from scripts import _unit_test_diagnostics as diagnostic
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / 'diagnostics'
            replace = os.replace
            def fail_after_first(source, destination):
                if Path(destination).exists():
                    raise OSError('private-replace-canary')
                replace(source, destination)
            with patch.object(diagnostic.os, 'replace', side_effect=fail_after_first):
                report = diagnostic.run_suite(root, suite=_suite())
            self.assertEqual(report['tests_run'], 1)
            self.assertTrue(report['tests_successful'])
            self.assertTrue(report['capture_error'])
            self.assertEqual(report['status'], 'failed')
            self.assertEqual(json.loads((root / 'progress.json').read_bytes())['phase'], 'discovering')
            self.assertFalse((root / 'progress.tmp').exists())
            self.assertNotIn('private-', json.dumps(report))

    def test_failed_package_diagnostics_are_retained_privately_with_fixed_file_bounds(self):
        from scripts import _unit_test_diagnostics as diagnostic
        self.assertTrue(hasattr(diagnostic, 'retain_quickstart_package_diagnostics'))
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'source'
            source.mkdir()
            (source / 'summary.json').write_bytes(b'{"status":"failed"}\n')
            (source / 'stderr.log').write_bytes(b'private-package-canary')
            real_mkdtemp = diagnostic.tempfile.mkdtemp
            with patch.object(diagnostic.tempfile, 'mkdtemp', side_effect=lambda **options:
                              real_mkdtemp(dir=root, **options)):
                retained = diagnostic.retain_quickstart_package_diagnostics(source)
                self.assertEqual((retained / 'stderr.log').read_bytes(), b'private-package-canary')
                self.assertEqual((retained / 'summary.json').read_bytes(), b'{"status":"failed"}\n')
                self.assertEqual(set(path.name for path in retained.iterdir()), {'stderr.log', 'summary.json'})
                if os.name == 'posix':
                    self.assertEqual(stat.S_IMODE(retained.stat().st_mode), 0o700)
                    self.assertTrue(all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in retained.iterdir()))
                (source / 'stderr.log').write_bytes(b'x' * (1024 * 1024 + 1))
                with self.assertRaises(ValueError):
                    diagnostic.retain_quickstart_package_diagnostics(source)
                (source / 'stderr.log').unlink()
                (source / 'stderr.log').symlink_to(retained / 'stderr.log')
                with self.assertRaises((OSError, ValueError)):
                    diagnostic.retain_quickstart_package_diagnostics(source)

    def test_real_quickstart_test_preserves_failed_child_logs_before_temporary_cleanup(self):
        from scripts import _unit_test_diagnostics as diagnostic
        from tests.e2e.test_installed_quickstart import InstalledQuickstartTests
        self.assertTrue(hasattr(diagnostic, 'retain_quickstart_package_diagnostics'))
        for retention_fails in (False, True):
            with self.subTest(retention_fails=retention_fails), TemporaryDirectory() as temporary:
                observed = {}
                retained = Path(temporary) / 'retained'

                def fail(command, *, observed=observed, **options):
                    observed['command'] = command
                    work = Path(command[command.index('--work-dir') + 1])
                    directory = work / 'package-diagnostics'
                    directory.mkdir(parents=True)
                    (directory / 'summary.json').write_text('{"status":"failed"}')
                    (directory / 'stderr.log').write_text('private-package-canary')
                    observed['work'] = work
                    return subprocess.CompletedProcess(command, 1, '', 'quickstart wheel qualification failed\n')

                def retain(source, observed=observed, retained=retained, retention_fails=retention_fails):
                    self.assertTrue(source.is_dir(), 'temporary diagnostics were already removed')
                    observed['raw'] = (source / 'stderr.log').read_text()
                    if retention_fails:
                        raise OSError('private-retention-error-canary')
                    return retained

                case = InstalledQuickstartTests('test_real_process_quickstart_smoke_proves_installed_user_journey')
                with patch('tests.e2e.test_installed_quickstart.subprocess.run', side_effect=fail), \
                     patch.object(diagnostic, 'retain_quickstart_package_diagnostics', side_effect=retain) as capture:
                    with self.assertRaises(AssertionError) as error:
                        case.test_real_process_quickstart_smoke_proves_installed_user_journey()
                self.assertIn('--package-diagnostics', observed['command'])
                self.assertEqual(observed['raw'], 'private-package-canary')
                capture.assert_called_once()
                self.assertFalse(observed['work'].exists())
                self.assertNotIn('private-package-canary', str(error.exception))
                self.assertNotIn('private-retention-error-canary', str(error.exception))
                self.assertIn('retention failed' if retention_fails else str(retained), str(error.exception))

    def test_successful_real_quickstart_test_does_not_retain_child_logs(self):
        from scripts import _unit_test_diagnostics as diagnostic
        from tests.e2e.test_installed_quickstart import InstalledQuickstartTests
        self.assertTrue(hasattr(diagnostic, 'retain_quickstart_package_diagnostics'))
        observed = {}
        checks = ('custom_input_waiting', 'invalid_input_no_workspace', 'network_prefix_refused',
                  'custom_input_approved_http', 'custom_input_compact_result', 'quickstart_preview_no_workspace',
                  'required_mapping_no_workspace', 'custom_input_rejected_without_http', 'unconfigured_action_refused',
                  'reviewed_first_run')

        def success(command, **options):
            observed['command'] = command
            observed['work'] = Path(command[command.index('--work-dir') + 1])
            return subprocess.CompletedProcess(command, 0, json.dumps({
                'status': 'passed', 'checks': {check: True for check in checks}}), '')

        with patch('tests.e2e.test_installed_quickstart.subprocess.run', side_effect=success), \
             patch.object(diagnostic, 'retain_quickstart_package_diagnostics') as capture:
            InstalledQuickstartTests('test_real_process_quickstart_smoke_proves_installed_user_journey').test_real_process_quickstart_smoke_proves_installed_user_journey()
        self.assertIn('--package-diagnostics', observed['command'])
        self.assertFalse(observed['work'].exists())
        capture.assert_not_called()

    @unittest.skipUnless(os.name == 'posix', 'baseline supervision is qualified on POSIX')
    def test_real_failure_remains_private_and_is_not_cleaned_or_reported_as_passed(self):
        code = '''import sys,unittest
from pathlib import Path
from scripts import _unit_test_diagnostics as d
def fail():
 print('private-child-stdout-canary')
 raise AssertionError('private-real-failure-canary')
suite=unittest.TestSuite([unittest.FunctionTestCase(fail)])
report=d.run_suite(Path(sys.argv[1]),suite=suite)
raise SystemExit(0 if report['status']=='passed' else 1)
'''
        with TemporaryDirectory(prefix='private-path-canary-') as temporary:
            root = Path(temporary) / 'baseline'
            diagnostic = root / 'unit-test-diagnostics'
            command = [sys.executable, '-c', code, str(diagnostic)]
            output, errors, progress = io.StringIO(), io.StringIO(), io.StringIO()
            with patch.object(baseline, '_suite', return_value=[('unit_tests', command, None)]), \
                 contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                report = baseline.run_baseline(root, unit_test_diagnostics=True, progress_stream=progress)
            self.assertEqual(report['status'], 'failed')
            self.assertEqual(report['checks'][0]['exit_code'], 1)
            self.assertFalse(report['checks'][0]['timed_out'])
            self.assertIn('private-real-failure-canary', (diagnostic / 'failures.log').read_text())
            self.assertFalse(json.loads((diagnostic / 'summary.json').read_text())['tests_successful'])
            public = json.dumps(report) + progress.getvalue() + output.getvalue() + errors.getvalue()
            self.assertNotIn('private-', public)
            self.assertEqual(output.getvalue() + errors.getvalue(), '')

    def test_success_retains_empty_private_log_and_native_warning_policy(self):
        from scripts import _unit_test_diagnostics as diagnostic
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / 'diagnostics'
            original = unittest.TextTestRunner
            with patch.object(diagnostic.unittest, 'TextTestRunner', wraps=original) as runner:
                report = diagnostic.run_suite(root, suite=_suite())
            self.assertEqual(report['status'], 'passed')
            self.assertTrue(report['tests_successful'])
            self.assertFalse(report['capture_error'])
            self.assertEqual((root / 'failures.log').read_bytes(), b'')
            self.assertEqual(runner.call_args.kwargs['warnings'], None if diagnostic.sys.warnoptions else 'default')

    def test_summary_write_failure_cannot_emit_a_successful_worker_report(self):
        from scripts import _unit_test_diagnostics as diagnostic
        original = diagnostic._private_descriptor
        def open_file(path):
            if path.name == 'summary.json':
                raise OSError('private-summary-canary')
            return original(path)
        with TemporaryDirectory() as temporary:
            output, errors = io.StringIO(), io.StringIO()
            with patch.object(diagnostic, '_discover_tests', return_value=_suite()), \
                 patch.object(diagnostic, '_private_descriptor', side_effect=open_file), \
                 contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                status = diagnostic.main(['--output-dir', str(Path(temporary) / 'diagnostics')])
            self.assertEqual(status, 1)
            self.assertEqual(output.getvalue(), '')
            self.assertEqual(errors.getvalue(), 'unit test diagnostics could not be completed\n')

    def test_option_changes_only_the_unit_command_and_keeps_19_checks_and_budgets(self):
        root = Path('/synthetic/private-baseline')
        default = baseline._suite(root)
        diagnostic = baseline._suite(root, unit_test_diagnostics=True)
        self.assertEqual(len(default), 19)
        self.assertEqual(default[1:], diagnostic[1:])
        self.assertEqual(default[0][0], diagnostic[0][0])
        self.assertEqual(default[0][1][1:], ['scripts/test_suite.py', '--workers', '4'])
        self.assertEqual(diagnostic[0][1][1:], ['scripts/_unit_test_diagnostics.py',
                         '--output-dir', str(root / 'unit-test-diagnostics')])
        self.assertIsNone(diagnostic[0][2])
        with TemporaryDirectory() as temporary, \
             patch.object(baseline, '_run_command', return_value=(0, False)) as run:
            report = baseline.run_baseline(Path(temporary) / 'baseline', unit_test_diagnostics=True)
        self.assertEqual(report['passed_count'], 19)
        self.assertEqual(run.call_args_list[0].kwargs['timeout_seconds'], 240)
        self.assertTrue(all(call.kwargs['timeout_seconds'] == 180 for call in run.call_args_list[1:]))
        self.assertTrue(all('suite_deadline' in call.kwargs for call in run.call_args_list))

    def test_cli_option_does_not_change_default_report_or_forward_private_failures(self):
        real = baseline.run_baseline
        reports = []
        with TemporaryDirectory() as temporary:
            for enabled in (False, True):
                output, errors = io.StringIO(), io.StringIO()
                arguments = ['--work-dir', str(Path(temporary) / str(enabled))]
                if enabled:
                    arguments.append('--unit-test-diagnostics')
                outcomes = iter([1] + [0] * 18)
                with patch.object(baseline, 'run_baseline', side_effect=lambda root, *, outcomes=outcomes, **options:
                                  real(root, command_runner=lambda *args: next(outcomes), **options)), \
                     contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                    self.assertEqual(baseline.main(arguments), 1)
                reports.append(output.getvalue())
                self.assertEqual(errors.getvalue(), '')
        self.assertEqual(reports[0], reports[1])
        self.assertEqual(json.loads(reports[1])['passed_count'], 18)
        self.assertNotIn('unit-test-diagnostics', reports[1])

    def test_private_log_captures_failure_error_subtest_and_unexpected_success(self):
        from scripts import _unit_test_diagnostics as diagnostic

        class Fixture(unittest.TestCase):
            def test_fail(self): self.fail('private-diagnostic-value-canary')
            def test_error(self): raise ValueError('private-diagnostic-value-canary')
            def test_subtests(self):
                for value in (1, 2):
                    with self.subTest(value=value):
                        self.fail("private-subtest-canary")

            @unittest.expectedFailure
            def test_expected(self): self.fail('expected')
            @unittest.expectedFailure
            def test_unexpected(self): pass
            @unittest.skip('fixture')
            def test_skip(self): pass
            def test_pass(self): pass

        with TemporaryDirectory() as temporary:
            root = Path(temporary) / 'diagnostics'
            suite = unittest.defaultTestLoader.loadTestsFromTestCase(Fixture)
            report = diagnostic.run_suite(root, suite=suite)
            log = (root / 'failures.log').read_text(encoding='utf-8')
            self.assertEqual(report['tests_run'], 7)
            self.assertEqual(report['failures'], 3)
            self.assertEqual(report['errors'], 1)
            self.assertEqual(report['expected_failures'], 1)
            self.assertEqual(report['unexpected_successes'], 1)
            self.assertEqual(report['skipped'], 1)
            self.assertFalse(report['tests_successful'])
            self.assertEqual(report['status'], 'failed')
            self.assertFalse(report['capture_error'])
            for kind in ('FAIL ', 'ERROR ', 'SUBTEST ', 'UNEXPECTED_SUCCESS '):
                self.assertIn(kind, log)
            self.assertIn('private-diagnostic-value-canary', log)
            self.assertNotIn('private-', json.dumps(report))
            self.assertEqual(json.loads((root / 'summary.json').read_text()), report)
            if os.name == 'posix':
                self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o700)
                for name in ('failures.log', 'summary.json'):
                    self.assertEqual(stat.S_IMODE((root / name).stat().st_mode), 0o600)

    def test_log_is_byte_bounded_valid_utf8_and_does_not_skip_later_tests(self):
        from scripts import _unit_test_diagnostics as diagnostic

        class Huge(unittest.TestCase):
            def test_result(self): self.fail('中' * diagnostic.MAX_FAILURE_LOG_BYTES)

        with TemporaryDirectory() as temporary:
            root = Path(temporary) / 'diagnostics'
            suite = unittest.TestSuite([Huge('test_result'), *_suite()])
            report = diagnostic.run_suite(root, suite=suite)
            data = (root / 'failures.log').read_bytes()
            data.decode('utf-8')
            self.assertLessEqual(len(data), diagnostic.MAX_FAILURE_LOG_BYTES)
            self.assertEqual(report['failure_log_bytes'], len(data))
            self.assertEqual(report['tests_run'], 2)
            self.assertEqual(report['failures'], 1)
            self.assertTrue(report['truncated'])
            self.assertFalse(report['capture_error'])

    def test_output_refuses_existing_directory_and_symlink_before_running_tests(self):
        from scripts import _unit_test_diagnostics as diagnostic
        with TemporaryDirectory() as temporary:
            target = Path(temporary) / 'owned'
            target.mkdir()
            (target / 'keep').write_text('keep')
            candidates = [target]
            link = Path(temporary) / 'link'
            try:
                link.symlink_to(target, target_is_directory=True)
                candidates.append(link)
            except (OSError, NotImplementedError):
                pass
            for candidate in candidates:
                with self.subTest(path=str(candidate)), patch.object(diagnostic.unittest, 'TextTestRunner') as runner:
                    with self.assertRaisesRegex(ValueError, 'diagnostic output directory must be new'):
                        diagnostic.run_suite(candidate, suite=_suite())
                    runner.assert_not_called()
            self.assertEqual((target / 'keep').read_text(), 'keep')

    def test_capture_write_failure_is_visible_without_losing_test_failure_count(self):
        from scripts import _unit_test_diagnostics as diagnostic
        with TemporaryDirectory() as temporary, \
             patch.object(diagnostic.os, 'write', side_effect=OSError('private-write-canary')):
            report = diagnostic.run_suite(Path(temporary) / 'diagnostics', suite=_suite(True))
        self.assertEqual(report['tests_run'], 1)
        self.assertEqual(report['failures'], 1)
        self.assertTrue(report['capture_error'])
        self.assertEqual(report['status'], 'failed')
        self.assertNotIn('private-', json.dumps(report))

    def test_partial_writes_preserve_complete_log_and_zero_write_does_not_loop(self):
        from scripts import _unit_test_diagnostics as diagnostic
        original = os.write
        def short_write(descriptor, data): return original(descriptor, data[:7])
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / 'diagnostics'
            with patch.object(diagnostic.os, 'write', side_effect=short_write):
                report = diagnostic.run_suite(root, suite=_suite(True))
            log = (root / 'failures.log').read_bytes()
            self.assertIn(b'private-diagnostic-value-canary', log)
            self.assertEqual(report['failure_log_bytes'], len(log))
            self.assertFalse(report['capture_error'])
            with patch.object(diagnostic.os, 'write', return_value=0):
                report = diagnostic.run_suite(Path(temporary) / 'zero', suite=_suite(True))
            self.assertTrue(report['capture_error'])

    def test_worker_main_emits_only_summary_and_refuses_reuse_without_private_error_text(self):
        from scripts import _unit_test_diagnostics as diagnostic
        with TemporaryDirectory(prefix='private-path-canary-') as temporary:
            root = Path(temporary) / 'diagnostics'
            output, errors = io.StringIO(), io.StringIO()
            with patch.object(diagnostic, '_discover_tests', return_value=_suite(True)), \
                 contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                self.assertEqual(diagnostic.main(['--output-dir', str(root)]), 1)
            self.assertEqual(json.loads(output.getvalue())['failures'], 1)
            self.assertNotIn('private-', output.getvalue() + errors.getvalue())
            output, errors = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                self.assertEqual(diagnostic.main(['--output-dir', str(root)]), 1)
            self.assertEqual(output.getvalue(), '')
            self.assertNotIn('private-', errors.getvalue())

    def test_nonboolean_option_is_refused_before_creating_a_baseline_workspace(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / 'baseline'
            with self.assertRaisesRegex(ValueError, 'unit_test_diagnostics must be a boolean'):
                baseline.run_baseline(root, unit_test_diagnostics='true')
            self.assertFalse(root.exists())
