import contextlib
import io
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from scripts.skill2workflow_testing import quickstart_smoke as smoke


ROOT = Path(__file__).resolve().parents[1]
POSIX_GROUPS = os.name == 'posix' and callable(getattr(os, 'killpg', None))
LISTENER = '''import pathlib,socket,sys
server=socket.socket();server.bind(('127.0.0.1',0));server.listen();server.settimeout(5)
pathlib.Path(sys.argv[1]).write_text(str(server.getsockname()[1]))
try:
    connection,_=server.accept();connection.settimeout(2)
    with connection:
        if connection.recv(16)==b'probe':
            connection.sendall(b'owned-listener')
            connection.recv(16)
finally:
    server.close()
'''


@skipUnless(POSIX_GROUPS, 'requires owned POSIX process groups')
class QuickstartSupervisionTests(TestCase):
    def test_default_package_deadlines_and_report_bound_are_fixed(self):
        self.assertEqual(smoke.PACKAGE_QUALIFICATION_TIMEOUT_SECONDS, 180)
        self.assertEqual(smoke.PACKAGE_PROCESS_REAP_TIMEOUT_SECONDS, 5)
        self.assertEqual(smoke.PACKAGE_REPORT_MAX_BYTES, 1024 * 1024)

    def test_unavailable_supervision_refuses_before_reset_or_launch(self):
        with patch.object(smoke, '_package_process_groups_available', return_value=False), \
             patch.object(smoke, '_reset_work_dir') as reset, \
             patch.object(smoke.subprocess, 'Popen') as launch:
            with self.assertRaisesRegex(RuntimeError, '^quickstart wheel qualification process supervision unavailable$'):
                smoke.run_quickstart_smoke(ROOT, ROOT.parent / 'unused-quickstart-drill')
        reset.assert_not_called()
        launch.assert_not_called()

    def test_expired_budget_launches_no_child(self):
        with patch.object(smoke.time, 'monotonic', side_effect=[0, smoke.PACKAGE_QUALIFICATION_TIMEOUT_SECONDS + 1]), \
             patch.object(smoke.subprocess, 'Popen') as launch:
            with self.assertRaisesRegex(RuntimeError, '^quickstart wheel qualification timed out$'):
                smoke._run_package_qualification(ROOT, ROOT.parent / 'unused-package-drill')
        launch.assert_not_called()

    def test_process_creation_consumes_the_existing_budget(self):
        process = Mock(pid=12345, returncode=None)
        clock = [0]
        def launch(*args, **kwargs):
            clock[0] = smoke.PACKAGE_QUALIFICATION_TIMEOUT_SECONDS + 1
            return process
        def reap(**kwargs):
            process.returncode = -9
            return -9
        process.wait.side_effect = reap
        with patch.object(smoke.time, 'monotonic', side_effect=lambda: clock[0]), \
             patch.object(smoke.subprocess, 'Popen', side_effect=launch), \
             patch.object(smoke.selectors, 'DefaultSelector') as selector, \
             patch.object(smoke.os, 'killpg') as stop:
            with self.assertRaisesRegex(RuntimeError, '^quickstart wheel qualification timed out$'):
                smoke._run_package_qualification(ROOT, ROOT.parent / 'unused-package-drill')
        selector.return_value.select.assert_not_called()
        stop.assert_called_once_with(12345, signal.SIGKILL)
        process.wait.assert_called_once_with(timeout=5)
        process.stdout.close.assert_called_once_with()

    def test_unconfirmed_cleanup_preserves_artifacts_and_stops_the_journey(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / 'drill'
            def fail(root, package_work):
                package_work.mkdir()
                (package_work / 'synthetic-artifact').write_text('keep')
                raise smoke._PackageCleanupError()
            with patch.object(smoke, '_run_package_qualification', side_effect=fail), \
                 patch.object(smoke, '_run_json') as next_command:
                with self.assertRaises(smoke._PackageCleanupError):
                    smoke.run_quickstart_smoke(ROOT, work)
            next_command.assert_not_called()
            self.assertEqual((work / 'package/synthetic-artifact').read_text(), 'keep')
            self.assertFalse((work / 'isolated-user').exists())

    def test_group_stop_failure_is_fixed_and_does_not_claim_reaping(self):
        process = Mock(pid=12345, returncode=None)
        with patch.object(smoke.os, 'killpg', side_effect=PermissionError('private-canary')) as stop:
            with self.assertRaisesRegex(smoke._PackageCleanupError,
                                        '^quickstart wheel qualification cleanup could not be confirmed$'):
                smoke._stop_package_process(process)
        stop.assert_called_once_with(12345, signal.SIGKILL)
        process.wait.assert_not_called()
        process.poll.assert_not_called()

    def test_reap_failure_is_fixed_and_uses_the_five_second_bound(self):
        for failure in (subprocess.TimeoutExpired(['private-canary'], 5), KeyboardInterrupt()):
            with self.subTest(failure=type(failure).__name__):
                process = Mock(pid=12345, returncode=None)
                process.wait.side_effect = failure
                with patch.object(smoke.os, 'killpg') as stop:
                    with self.assertRaisesRegex(smoke._PackageCleanupError,
                                                '^quickstart wheel qualification cleanup could not be confirmed$'):
                        smoke._stop_package_process(process)
                stop.assert_called_once_with(12345, signal.SIGKILL)
                process.wait.assert_called_once_with(timeout=5)

    def test_invalid_or_reaped_leader_is_never_signaled(self):
        for pid, returncode in ((0, None), (1, None), (-9, None), (True, None), (12345, 0)):
            process = Mock(pid=pid, returncode=returncode)
            with self.subTest(pid=pid, returncode=returncode), patch.object(smoke.os, 'killpg') as stop:
                with self.assertRaises(smoke._PackageCleanupError):
                    smoke._stop_package_process(process)
            stop.assert_not_called()
            process.wait.assert_not_called()

    def test_late_zero_exit_is_not_accepted_or_signaled_after_reaping(self):
        process = Mock(pid=12345, returncode=None)
        def reap(**kwargs):
            process.returncode = 0
            return 0
        process.wait.side_effect = reap
        with patch.object(smoke.time, 'monotonic', side_effect=[0, 0, .1, .2, smoke.PACKAGE_QUALIFICATION_TIMEOUT_SECONDS + 1]), \
             patch.object(smoke.subprocess, 'Popen', return_value=process), \
             patch.object(smoke.selectors, 'DefaultSelector'), \
             patch.object(smoke.os, 'read', return_value=b''), \
             patch.object(smoke.os, 'killpg') as stop:
            with self.assertRaises(smoke._PackageCleanupError):
                smoke._run_package_qualification(ROOT, ROOT.parent / 'unused-package-drill')
        stop.assert_not_called()
        process.stdout.close.assert_called_once_with()

    def test_success_and_nonzero_keep_stdout_but_discard_child_stderr(self):
        real_popen = subprocess.Popen
        for code in (0, 7):
            def launch(command, *, code=code, **kwargs):
                return real_popen([sys.executable, '-c',
                                  'import sys;print("synthetic-report");print("private-canary",file=sys.stderr);sys.exit(' + str(code) + ')'],
                                 **kwargs)
            output, error = io.StringIO(), io.StringIO()
            with self.subTest(code=code), patch.object(smoke.subprocess, 'Popen', side_effect=launch), \
                 contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
                result = smoke._run_package_qualification(ROOT, ROOT.parent / 'unused-package-drill')
            self.assertEqual(result.returncode, code)
            self.assertEqual(result.stdout, 'synthetic-report\n')
            self.assertEqual(result.stderr, '')
            self.assertEqual(output.getvalue() + error.getvalue(), '')

    def test_report_overflow_and_invalid_utf8_fail_without_child_values(self):
        real_popen = subprocess.Popen
        for payload, message in ((b'x' * 33, 'report exceeds byte limit'), (b'\xff', 'report is not UTF-8')):
            observed = []
            def launch(command, *, observed=observed, payload=payload, **kwargs):
                # Keep the overflow leader alive until the supervisor stops it.
                # A just-exited group may legitimately reject killpg on macOS;
                # that separate fail-closed path is covered by the stop tests.
                program = ('import sys,time;sys.stdout.buffer.write(' + repr(payload) +
                           ');sys.stdout.flush()' + (';time.sleep(30)' if len(payload) > 32 else ''))
                process = real_popen([sys.executable, '-c',
                                      program], **kwargs)
                observed.append(process)
                return process
            try:
                with self.subTest(message=message), patch.object(smoke, 'PACKAGE_REPORT_MAX_BYTES', 32), \
                     patch.object(smoke.subprocess, 'Popen', side_effect=launch):
                    with self.assertRaisesRegex(RuntimeError, '^quickstart wheel qualification ' + message + '$'):
                        smoke._run_package_qualification(ROOT, ROOT.parent / 'unused-package-drill')
                self.assertIsNotNone(observed[0].returncode)
                self.assertTrue(observed[0].stdout.closed)
            finally:
                # Do not let an earlier assertion/stop failure leak a fixture or
                # emit a delayed ResourceWarning into a different test's stderr.
                for process in observed:
                    if process.poll() is None:
                        process.kill()
                    process.wait(timeout=3)
                    process.stdout.close()

    def listener_launch(self, ready, *, parent_exits=False):
        observed = []
        real_popen = subprocess.Popen
        if parent_exits:
            parent = 'import subprocess,sys; subprocess.Popen([sys.executable,"-c",sys.argv[1],sys.argv[2]])'
        else:
            parent = ('import subprocess,sys,time; subprocess.Popen([sys.executable,"-c",sys.argv[1],sys.argv[2]],'
                      'stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);time.sleep(30)')

        def launch(command, **kwargs):
            observed.append(dict(kwargs))
            # Isolate even the old implementation so the reproduction never
            # signals the test runner's process group during its own cleanup.
            kwargs['start_new_session'] = True
            process = real_popen([sys.executable, '-c', parent, LISTENER, str(ready)], **kwargs)
            observed[-1]['process'] = process
            deadline = time.monotonic() + 3
            while not ready.exists() and time.monotonic() < deadline:
                time.sleep(.01)
            if not ready.exists():
                process.kill()
                process.wait(timeout=3)
                raise AssertionError('owned listener did not start')
            return process

        return launch, observed

    def assert_listener_stopped(self, ready):
        connection = None
        try:
            try:
                connection = socket.create_connection(('127.0.0.1', int(ready.read_text())), timeout=.3)
                connection.sendall(b'probe')
                alive = connection.recv(64) == b'owned-listener'
            except OSError:
                alive = False
            self.assertFalse(alive, 'timed-out package left an owned listener alive')
        finally:
            if connection is not None:
                with contextlib.suppress(OSError):
                    connection.sendall(b'stop')
                connection.close()

    def cleanup_reproduction(self, observed):
        for entry in observed:
            process = entry['process']
            if process.poll() is None:
                process.kill()
            process.wait(timeout=3)
            for stream in (process.stdout, process.stderr):
                if stream:
                    stream.close()

    def test_package_timeout_cannot_leave_same_group_listener_running(self):
        with tempfile.TemporaryDirectory() as temporary:
            ready = Path(temporary) / 'port'
            launch, observed = self.listener_launch(ready)
            try:
                with patch.object(smoke.subprocess, 'Popen', side_effect=launch), \
                     patch.object(smoke, 'PACKAGE_QUALIFICATION_TIMEOUT_SECONDS', .15):
                    with self.assertRaises((RuntimeError, subprocess.TimeoutExpired)):
                        smoke.run_quickstart_smoke(ROOT, Path(temporary) / 'drill')
                self.assert_listener_stopped(ready)
                self.assertTrue(observed[0].get('start_new_session'))
                self.assertIsNotNone(observed[0]['process'].returncode)
            finally:
                self.cleanup_reproduction(observed)

    def test_exited_parent_with_inherited_pipe_does_not_escape_timeout_cleanup(self):
        with tempfile.TemporaryDirectory() as temporary:
            ready = Path(temporary) / 'port'
            launch, observed = self.listener_launch(ready, parent_exits=True)
            try:
                with patch.object(smoke.subprocess, 'Popen', side_effect=launch), \
                     patch.object(smoke, 'PACKAGE_QUALIFICATION_TIMEOUT_SECONDS', .15):
                    with self.assertRaisesRegex(RuntimeError, '^quickstart wheel qualification timed out$'):
                        smoke._run_package_qualification(ROOT, Path(temporary) / 'package')
                self.assert_listener_stopped(ready)
            finally:
                self.cleanup_reproduction(observed)

    def test_interruption_stops_owned_group_before_propagating(self):
        with tempfile.TemporaryDirectory() as temporary:
            ready = Path(temporary) / 'port'
            launch, observed = self.listener_launch(ready)
            try:
                with patch.object(smoke.subprocess, 'Popen', side_effect=launch), \
                     patch.object(smoke.selectors, 'DefaultSelector', side_effect=KeyboardInterrupt, create=True):
                    with self.assertRaises(KeyboardInterrupt):
                        smoke._run_package_qualification(ROOT, Path(temporary) / 'package')
                self.assert_listener_stopped(ready)
            finally:
                self.cleanup_reproduction(observed)

    def test_private_capture_retains_owned_descendant_cleanup(self):
        for parent_exits in (False, True):
            with self.subTest(parent_exits=parent_exits), tempfile.TemporaryDirectory() as temporary:
                ready = Path(temporary) / 'port'
                diagnostic = Path(temporary) / 'diagnostics'
                launch, observed = self.listener_launch(ready, parent_exits=parent_exits)
                try:
                    with patch.object(smoke.subprocess, 'Popen', side_effect=launch), \
                         patch.object(smoke, 'PACKAGE_QUALIFICATION_TIMEOUT_SECONDS', .15):
                        with self.assertRaisesRegex(RuntimeError, '^quickstart wheel qualification timed out$'):
                            smoke._run_package_qualification(ROOT, Path(temporary) / 'package', diagnostic_dir=diagnostic)
                    self.assert_listener_stopped(ready)
                    self.assertIsNotNone(observed[0]['process'].returncode)
                    self.assertTrue(observed[0]['process'].stdout.closed)
                    self.assertTrue(observed[0]['process'].stderr.closed)
                finally:
                    self.cleanup_reproduction(observed)
